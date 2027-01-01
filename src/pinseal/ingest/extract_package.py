"""封装机械尺寸提取器（Phase 4）：定位出的机械图页 → PackageDimsIR。"""

from __future__ import annotations

import json
import logging

from pinseal.ingest.llm_client import (
    LLMCallMetrics,
    OpenAICompatibleClient,
    compact_json_schema,
)
from pinseal.ingest.pdf_locator import LocatedPage, format_pages_for_prompt
from pinseal.models import PackageDimsIR
from pinseal.models.ir import DensityLevel

_LOG = logging.getLogger(__name__)

_PACKAGE_SYSTEM_PROMPT = (
    "You are an IPC-7351B packaging engineer extracting package mechanical dimensions in millimeters (mm).\n"
    "Rules:\n"
    "1. Return ONLY valid JSON matching the PackageDimsIR schema.\n"
    "2. All dimensions MUST be in millimeters (mm) with 0 <= min_mm <= nom_mm <= max_mm.\n"
    "3. For QFN/DFN (no-lead packages), span_x equals body_x and span_y equals body_y.\n"
    "4. If the package has an exposed thermal pad (EPAD), set has_exposed_pad=true; provide epad_x & epad_y ONLY when numeric EPAD dimensions are explicitly stated in the excerpt, otherwise set epad_x=null and epad_y=null.\n"
    "5. Provide pins_per_side as [left, bottom, right, top] summing to pin_count (SOIC/HTSSOP: [N/2, 0, N/2, 0]).\n"
    "6. Always record the exact `evidence_page` (>= 1) from the datasheet.\n"
    "7. NEVER set has_exposed_pad=false to work around missing EPAD dimensions, and NEVER guess missing EPAD dimensions when the excerpt has no numeric mechanical drawing — always keep has_exposed_pad=true with epad_x=null and epad_y=null for human L2 review."
)


def extract_package_dims(
    pages: list[LocatedPage],
    client: OpenAICompatibleClient,
    *,
    chip_name: str,
    package_name: str,
    density_level: DensityLevel = "B",
    use_images: bool = False,
) -> tuple[PackageDimsIR, LLMCallMetrics]:
    """从定位出的机械尺寸页提取 PackageDimsIR（严格 Pydantic v2 校验）。"""
    if not pages:
        raise ValueError("未定位到任何封装机械尺寸页（package_pages 为空），无法提取 PackageDimsIR")
    vec_pages = [p.page_number for p in pages if p.is_vector_or_image_only]
    if vec_pages and not use_images:
        _LOG.warning(
            "检测到无文字层矢量机械图页 %s，但未启用 VLM（use_images=False）；建议启用 --use-vlm 视觉读图，严禁猜填 EPAD 尺寸。",
            vec_pages,
        )
    schema = compact_json_schema(PackageDimsIR.model_json_schema())
    user_prompt = (
        f"Target chip: {chip_name}\n"
        f"Target package: {package_name}\n"
        f"Preferred IPC density_level: {density_level}\n"
        f"JSON Schema:\n{json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}\n\n"
        "<datasheet_excerpt>\n"
        f"{format_pages_for_prompt(pages, max_chars=18_000)}\n"
        "</datasheet_excerpt>"
    )
    images = (
        [p.image_path for p in pages if p.image_path is not None and p.image_path.is_file()][:2]
        if use_images
        else None
    )
    pkg, metrics = client.complete_model(
        _PACKAGE_SYSTEM_PROMPT,
        user_prompt,
        PackageDimsIR,
        schema_name="PackageDimsIR",
        image_paths=images or None,
        task_label="extract_package_dims",
    )
    if pkg.density_level != density_level:
        pkg = pkg.model_copy(update={"density_level": density_level})
    return pkg, metrics
