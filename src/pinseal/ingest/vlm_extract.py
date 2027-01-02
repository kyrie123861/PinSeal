"""VLM 视觉提取路（仅针对缺失关键尺寸的矢量机械页，凭据严格独立于文本通道）。

硬约束：
- 凭据**只**从 ``PINSEAL_VLM_API_KEY`` / ``PINSEAL_VLM_BASE_URL`` / ``PINSEAL_VLM_MODEL``
  读取，**严禁**回退复用文本提取凭据（``PINSEAL_API_KEY`` / ``PINSEAL_BASE_URL`` / ``PINSEAL_MODEL``）；
- Prompt 只询问缺失字段（EPAD 长宽、引脚尺寸），严格 JSON 输出；读不到的字段必须填 ``null``，不许猜测；
- 与本地 OCR 路完全独立，**严禁**将 OCR 输出喂给 VLM。
"""

from __future__ import annotations

import json
import os

from pydantic import ValidationError

from pinseal.ingest.llm_client import (
    LLMCallMetrics,
    LLMConfig,
    OpenAICompatibleClient,
    compact_json_schema,
)
from pinseal.ingest.vector_render import RenderedPageImage
from pinseal.models import (
    PackageDimsIR,
    VlmExtractedDims,
    is_dim_missing_or_nonpositive,
)
from pinseal.security import redact_text

_VLM_DIMS_SYSTEM_PROMPT = (
    "You are an IPC-7351B mechanical drawing reader inspecting high-resolution chip package drawings.\n"
    "Rules:\n"
    "1. Return ONLY valid JSON matching the requested schema.\n"
    "2. Read ONLY the requested missing dimensions from the attached full-page and zoomed crop images.\n"
    "3. Convert European comma decimals (e.g., 2,70 ± 0,10) into standard dot floats (min=2.60, nom=2.70, max=2.80).\n"
    "4. If a drawing page specifies a DIFFERENT package variant (e.g., 'Only for ESP32-S3FH4R2'), "
    "do NOT mix its numbers with the target package.\n"
    "5. If ANY requested field is NOT clearly and unambiguously readable in the images, set it to null. "
    "NEVER guess, estimate, or infer from generic package families.\n"
    "6. Record the exact `evidence_page` (>=1) where the dimensions were read."
)


def load_vlm_only_config() -> LLMConfig | None:
    """严格仅从 ``PINSEAL_VLM_*`` 读取 VLM 独立凭据（零回退至文本通道凭据）。"""
    api_key = os.environ.get("PINSEAL_VLM_API_KEY", "").strip()
    model = os.environ.get("PINSEAL_VLM_MODEL", "").strip()
    base_url = os.environ.get("PINSEAL_VLM_BASE_URL", "").strip() or None
    if not api_key or not model:
        return None
    return LLMConfig(
        api_key=api_key,
        model=model,
        base_url=base_url,
    )


def detect_missing_package_fields(
    pkg: PackageDimsIR,
    vector_pages: list[int],
    *,
    force_vlm_verify: bool = False,
) -> list[str]:
    """判定是否满足 VLM 矢量页触发条件，返回缺失或未证实的关键尺寸字段列表。

    P1-1 扩展：通过 ``is_dim_missing_or_nonpositive`` 统一判定覆盖
    ``body_x/body_y/span_x/span_y/lead_width/lead_length`` 全字段
    （None 或 min/nom/max 任一 <=0 视为缺失，如零值 ``0/0/0``、半零 ``0/nom/max``），
    有 EPAD 时追加 ``epad_x/epad_y``；
    P0 防记忆填充：当 ``force_vlm_verify=True``（即 ``--use-vlm`` 且存在矢量页）时，
    文本通道给出的 EPAD/引脚尺寸一律视为未证，强制加入待对账列表，
    必须经 VLM+OCR 对账或降 L2，禁止凭记忆直通绿屏。
    触发红线：仅当存在矢量机械页（``vector_pages`` 非空）**且**存在缺失/未证字段时触发；
    STM32 等文本页完整（``vector_pages=[]``）的器件返回 ``[]``，绝不触发 VLM。
    """
    if not vector_pages:
        return []
    missing: list[str] = []
    for fname, dim in (
        ("body_x", pkg.body_x),
        ("body_y", pkg.body_y),
        ("span_x", pkg.span_x),
        ("span_y", pkg.span_y),
        ("lead_width", pkg.lead_width),
        ("lead_length", pkg.lead_length),
    ):
        if is_dim_missing_or_nonpositive(dim) or (
            force_vlm_verify and fname in ("lead_width", "lead_length")
        ):
            missing.append(fname)
    if pkg.has_exposed_pad:
        if is_dim_missing_or_nonpositive(pkg.epad_x) or force_vlm_verify:
            missing.append("epad_x")
        if is_dim_missing_or_nonpositive(pkg.epad_y) or force_vlm_verify:
            missing.append("epad_y")
    return missing


def extract_missing_dims_with_vlm(
    images: list[RenderedPageImage],
    vlm_client: OpenAICompatibleClient,
    *,
    chip_name: str,
    package_name: str,
    missing_fields: list[str],
    default_page: int = 1,
) -> tuple[VlmExtractedDims | None, LLMCallMetrics | None, str]:
    """向 VLM 同时发送整页图与裁切放大图，仅询问缺失尺寸（严格 JSON，读不到填 null）。

    返回 ``(VlmExtractedDims | None, metrics | None, error_message)``；
    异常消息一律经 ``redact_text`` 脱敏，绝不泄露凭据。
    """
    if not images:
        return None, None, "无渲染图可供 VLM 读取"
    if not missing_fields:
        return None, None, "无缺失关键字段，跳过 VLM 调用"

    schema = compact_json_schema(VlmExtractedDims.model_json_schema())
    # 只询问缺失字段及可选引脚尺寸交叉复核项
    requested = list(dict.fromkeys([*missing_fields, "lead_width_mm", "lead_length_mm"]))
    pages_desc = sorted({item.record.page_number for item in images})
    user_prompt = (
        f"Target chip: {chip_name}\n"
        f"Target package: {package_name}\n"
        f"Attached images contain full-page and zoomed mechanical drawing crops for PDF page(s): {pages_desc}.\n"
        f"Missing fields to read (mm): {missing_fields}\n"
        f"Requested fields: {requested} (plus `evidence_page` and short `notes`).\n"
        "Set any field that is NOT clearly readable to null. Do NOT guess.\n"
        f"JSON Schema:\n{json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}"
    )

    image_paths = [item.path for item in images]
    try:
        resp = vlm_client.complete_json(
            _VLM_DIMS_SYSTEM_PROMPT,
            user_prompt,
            json_schema=schema,
            schema_name="VlmExtractedDims",
            image_paths=image_paths,
            task_label="extract_vector_dims_vlm",
        )
        payload = dict(resp.parsed_json) if isinstance(resp.parsed_json, dict) else {}
        if "evidence_page" not in payload or not payload["evidence_page"]:
            payload["evidence_page"] = pages_desc[0] if pages_desc else default_page
        # P3：VLM Schema 已剔除 raw_json 字段（extra="forbid"），VLM 返回的任何
        # raw_json/多余键在此直接 ValidationError 拒绝，原始返回不再留痕落盘。
        parsed = VlmExtractedDims.model_validate(payload)
        return parsed, resp.metrics, ""
    except (ValidationError, RuntimeError, ValueError, OSError) as exc:
        safe_err = redact_text(
            f"VLM 矢量图提取失败（model={vlm_client.config.model}）: {exc}",
            extra_secrets=[vlm_client.config.api_key],
        )
        return None, None, safe_err
