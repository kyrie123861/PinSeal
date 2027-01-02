"""VLM 读数 + 本地 OCR 数字 + 几何约束三方对账引擎（100% 确定性，零绕过）。

硬约束：
- **仅当** VLM 读数完整、OCR 数字独立印证、几何约束全部通过（复用现有 ``_check_v4`` /
  ``solve_footprint`` / 严格 ``epad.max_mm < body.min_mm`` 与 QFN/DFN 可用限位校验）时，
  才自动填入 missing 字段并标注来源 ``"vlm+ocr"``；
- **任一**缺失/不一致/冲突/引擎不可用 → 绝不绕过对账直接落盘！保持原 IR 缺失态
  （触发 L2 黄屏 Exit 3），并将 VLM 候选值写入 ``visual_candidate_prefill`` 标注
  ``"视觉候选·待确认"``，供人工确认后走现有 ``--resolve`` 审计链。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from pinseal.ingest.ocr_engine import OcrResult
from pinseal.models import (
    ChipSpecIR,
    DimensionRange,
    OcrTokenRecord,
    PackageDimsIR,
    PinSpec,
    PinTableIR,
    RenderedImageRecord,
    VlmExtractedDims,
    VlmOcrAudit,
    VlmOcrCheckItem,
    is_dim_missing_or_nonpositive,
)
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.verifier.cross_check import EPAD_PAD_CLEARANCE_MIN_MM, _check_v4

# P1-2 容差分级：目标值 <= 1.0 mm 用 ±0.005 mm，> 1.0 mm 用 ±0.01 mm（废弃固定 0.05）。
OCR_MATCH_TOL_SMALL_MM = 0.005
OCR_MATCH_TOL_LARGE_MM = 0.01
# 半公差匹配（如 2,70±0,10 的 0,10）必须逐字符级命中：abs 差 <= 1e-6 mm，杜绝小公差被大容差吸附。
HALF_TOL_EXACT_ABS_MM = 1e-6
# 半公差 token 必须与标称 token 同文本块（bbox 相交）或邻近（间隙 <= 150px），杜绝跨图/跨表洗白。
HALF_TOL_NEAR_GAP_PX = 150.0

CANDIDATE_LABEL = "视觉候选·待确认"

# P1-1：VLM Schema 可读（可自动补齐）的关键尺寸字段全集；
# body_x/body_y/span_x/span_y 不在其中——非 EPAD 零值尺寸 VLM 补不齐一律 L1 Exit 2。
VLM_FILLABLE_FIELDS = frozenset({"epad_x", "epad_y", "lead_width", "lead_length"})

# 看板/审计用字段中文名
FIELD_LABELS: dict[str, str] = {
    "epad_x": "EPAD 宽 D2",
    "epad_y": "EPAD 长 E2",
    "lead_width": "引脚宽 b",
    "lead_length": "引脚长 L",
    "body_x": "本体宽 D",
    "body_y": "本体长 E",
    "span_x": "跨距 X",
    "span_y": "跨距 Y",
}


def ocr_match_tolerance_mm(target_mm: float) -> float:
    """P1-2 容差分级：目标值 ``<= 1.0 mm`` 用 0.005，``> 1.0 mm`` 用 0.01。"""
    return OCR_MATCH_TOL_SMALL_MM if target_mm <= 1.0 else OCR_MATCH_TOL_LARGE_MM


@dataclass
class ReconcileResult:
    """三方对账输出结果（updated_package 与 audit）。"""

    package: PackageDimsIR
    audit: VlmOcrAudit
    auto_applied: bool


def _is_decimal_token(tok: OcrTokenRecord) -> bool:
    """P1-2：只接受带小数点/逗号的 token，剔除裸整数（引脚号/页码等，如 "2"、"400"）。"""
    return "." in tok.text or "," in tok.text


def _iter_matching_tokens(
    target_mm: float,
    ocr_result: OcrResult,
    *,
    page_number: int | None = None,
) -> list[OcrTokenRecord]:
    """在 OCR 数字令牌中找出与 ``target_mm`` 容差分级内命中、同页、带小数点的 token 记录。

    - ``page_number`` 给定时仅匹配该页 token（杜绝跨页洗白）；
    - 裸整数 token 一律剔除（引脚号/页码不得印证尺寸读数）；
    - 容差按 ``ocr_match_tolerance_mm(target_mm)`` 分级（<=1.0mm→0.005，>1.0mm→0.01）。
    """
    tol = ocr_match_tolerance_mm(target_mm)
    hits: list[OcrTokenRecord] = []
    for tok in ocr_result.tokens:
        if tok.numeric_value is None or not math.isfinite(float(tok.numeric_value)):
            continue
        if page_number is not None and tok.page_number != page_number:
            continue
        if not _is_decimal_token(tok):
            continue
        if abs(float(tok.numeric_value) - target_mm) <= tol + 1e-9:
            hits.append(tok)
    return hits


def _match_value_in_ocr(
    target_mm: float,
    ocr_result: OcrResult,
    *,
    page_number: int | None = None,
) -> list[str]:
    """在 OCR 原始数字令牌中查找与 ``target_mm`` 容差分级内匹配的串（同页、带小数点）。"""
    return list(dict.fromkeys(
        tok.text for tok in _iter_matching_tokens(target_mm, ocr_result, page_number=page_number)
    ))


def _bboxes_near(
    a: tuple[float, float, float, float] | None,
    b: tuple[float, float, float, float] | None,
) -> bool:
    """两 token 边界框是否同文本块（相交/贴合）或邻近（间隙 <= ``HALF_TOL_NEAR_GAP_PX`` px）。"""
    if a is None or b is None:
        return False
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    gap_x = max(bx0 - ax1, ax0 - bx1, 0.0)
    gap_y = max(by0 - ay1, ay0 - by1, 0.0)
    if gap_x <= 0 and gap_y <= 0:
        return True
    return math.hypot(gap_x, gap_y) <= HALF_TOL_NEAR_GAP_PX


def _match_exact_near(
    target_mm: float,
    ocr_result: OcrResult,
    *,
    page_number: int | None,
    near_bboxes: list[tuple[float, float, float, float] | None],
) -> list[str]:
    """半公差精确匹配：abs 差 <= 1e-6，且 token 必须与任一标称命中 token 同文本块/邻近。"""
    hits: list[str] = []
    for tok in ocr_result.tokens:
        if tok.numeric_value is None or not math.isfinite(float(tok.numeric_value)):
            continue
        if page_number is not None and tok.page_number != page_number:
            continue
        if not _is_decimal_token(tok):
            continue
        if abs(float(tok.numeric_value) - target_mm) > HALF_TOL_EXACT_ABS_MM:
            continue
        if not any(_bboxes_near(tok.bbox_px, nb) for nb in near_bboxes):
            continue
        hits.append(tok.text)
    return list(dict.fromkeys(hits))


def _check_dim_range_ocr(
    dim: DimensionRange,
    ocr_result: OcrResult,
    *,
    page_number: int | None = None,
) -> tuple[bool, list[str], str]:
    """检查 DimensionRange 是否得到同页 OCR 数字印证（P1-2 收紧口径）。

    兼容两类原厂机械图写法：
    - 表格型（如 ESP32-S3 p.77: ``3.950 / 4.000 / 4.050``）：OCR 需命中标称值，若 min!=max 需同时印证 min/max 或半公差；
    - 对称公差型（如 BQ25895 p.63: ``2,70 ± 0,10``）：OCR 需命中 ``2.70`` 且同文本块/邻近精确命中半公差 ``0.10``（abs 差 <= 1e-6）。

    P1-2 收紧：
    - 零公差维度（min==max，如 4.04/4.04/4.04）不得自动 agreed，一律降级 L2；
    - 容差分级（<=1.0mm→0.005 / >1.0mm→0.01），废弃固定 0.05；
    - 裸整数 token（引脚号/页码）一律不参与印证。
    """
    if dim.max_mm - dim.min_mm <= 1e-6:
        return False, [], (
            f"零公差维度（min=max=nom={dim.nom_mm:.3f}）不得自动 agreed，降级 L2 人工确认"
            "（真实机械图必带公差带，等值三元组视为 VLM 编造）"
        )

    nom_tokens = _iter_matching_tokens(dim.nom_mm, ocr_result, page_number=page_number)
    if not nom_tokens:
        tol = ocr_match_tolerance_mm(dim.nom_mm)
        return False, [], (
            f"OCR 数字中未命中标称值 {dim.nom_mm:.3f} mm（同页容差分级 ±{tol:.3f} mm，裸整数已剔除）"
        )

    all_hits = [tok.text for tok in nom_tokens]
    if dim.max_mm - dim.min_mm > 1e-6:
        min_tokens = _iter_matching_tokens(dim.min_mm, ocr_result, page_number=page_number)
        max_tokens = _iter_matching_tokens(dim.max_mm, ocr_result, page_number=page_number)
        half_tol_lo = dim.nom_mm - dim.min_mm
        half_tol_hi = dim.max_mm - dim.nom_mm
        if min_tokens and max_tokens:
            all_hits.extend(tok.text for tok in min_tokens)
            all_hits.extend(tok.text for tok in max_tokens)
            return True, list(dict.fromkeys(all_hits)), "OCR 命中 min/nom/max 三值"
        if abs(half_tol_lo - half_tol_hi) <= HALF_TOL_EXACT_ABS_MM:
            # P1-2/复测 P3 收紧：半公差仅接受严格对称（|lo-hi| <= 1e-6），非对称公差带
            # （如 ±0.10/-0.11）必须由 min/max 三值印证，不得被单一公差 token 吸附。
            tol_tokens = _match_exact_near(
                min(half_tol_lo, half_tol_hi),
                ocr_result,
                page_number=page_number,
                near_bboxes=[tok.bbox_px for tok in nom_tokens],
            )
            if tol_tokens:
                all_hits.extend(tol_tokens)
                return True, list(dict.fromkeys(all_hits)), (
                    "OCR 命中标称值与 ±公差值（半公差同文本块/邻近，abs 差 <= 1e-6）"
                )
        return (
            False,
            list(dict.fromkeys(all_hits)),
            (f"OCR 仅命中标称 {dim.nom_mm:.3f}，未印证公差边界 "
             f"{dim.min_mm:.3f}/{dim.max_mm:.3f}（半公差需同文本块/邻近且 abs 差 <= 1e-6）"),
        )
    return True, list(dict.fromkeys(all_hits)), "OCR 命中标称值"


def _check_geometry_constraints(
    candidate_pkg: PackageDimsIR,
    *,
    part_number: str = "CANDIDATE",
) -> tuple[bool, str]:
    """复用现有几何校验（``_check_v4`` + ``solve_footprint`` + 严格上界）核对候选封装。"""
    # 0. P1-1 双保险非正值门禁：候选封装任一关键尺寸零值/非正值一律拒绝，消灭幽灵焊盘
    nonpos = [
        f"{FIELD_LABELS.get(fname, fname)}（{dim.min_mm}/{dim.nom_mm}/{dim.max_mm}）"
        for fname, dim in (
            ("body_x", candidate_pkg.body_x),
            ("body_y", candidate_pkg.body_y),
            ("span_x", candidate_pkg.span_x),
            ("span_y", candidate_pkg.span_y),
            ("lead_width", candidate_pkg.lead_width),
            ("lead_length", candidate_pkg.lead_length),
        )
        if is_dim_missing_or_nonpositive(dim)
    ]
    if nonpos:
        return False, f"候选封装关键尺寸零值/非正值，拒绝求解幽灵焊盘：{'；'.join(nonpos)}"
    if not (candidate_pkg.pitch_mm > 0):
        return False, f"候选封装 pitch_mm 非法（需严格 > 0 mm）：{candidate_pkg.pitch_mm}"

    # 1. 严格 EPAD < 本体最小边界（与 validate_epad_adjudication 同口径）
    if candidate_pkg.has_exposed_pad:
        if candidate_pkg.epad_x is None or candidate_pkg.epad_y is None:
            return False, "候选封装缺少 EPAD 长宽"
        rx, ry = candidate_pkg.epad_x, candidate_pkg.epad_y
        if is_dim_missing_or_nonpositive(rx):
            return False, f"EPAD 宽非法（需严格 > 0 mm）：{rx.min_mm}/{rx.nom_mm}/{rx.max_mm}"
        if is_dim_missing_or_nonpositive(ry):
            return False, f"EPAD 长非法（需严格 > 0 mm）：{ry.min_mm}/{ry.nom_mm}/{ry.max_mm}"
        if rx.nom_mm >= candidate_pkg.body_x.min_mm or rx.max_mm >= candidate_pkg.body_x.min_mm:
            return (
                False,
                f"EPAD 宽 max={rx.max_mm:.2f} mm 未严格小于本体 min={candidate_pkg.body_x.min_mm:.2f} mm",
            )
        if ry.nom_mm >= candidate_pkg.body_y.min_mm or ry.max_mm >= candidate_pkg.body_y.min_mm:
            return (
                False,
                f"EPAD 长 max={ry.max_mm:.2f} mm 未严格小于本体 min={candidate_pkg.body_y.min_mm:.2f} mm",
            )

    # 2. 求解封装几何（捕捉引脚跨距/参数异常）
    try:
        fp = solve_footprint(candidate_pkg)
    except (ValueError, NotImplementedError) as exc:
        return False, f"封装几何求解失败：{exc}"

    # 3. 构造最小匹配引脚表，复用 cross_check._check_v4 全量验证 QFN/DFN 可用限位、脚距自洽与 EPAD 间隙
    synth_pins = [
        PinSpec(
            number=str(i),
            name=f"P{i}",
            electrical_type="BIDIR",
            bank="IO",
            evidence_page=candidate_pkg.evidence_page,
        )
        for i in range(1, candidate_pkg.pin_count + 1)
    ]
    if candidate_pkg.has_exposed_pad:
        epad_num = (candidate_pkg.epad_pin_number or str(candidate_pkg.pin_count + 1)).strip()
        synth_pins.append(PinSpec(
            number=epad_num,
            name="EPAD",
            electrical_type="GND",
            bank="POWER",
            evidence_page=candidate_pkg.evidence_page,
        ))
    synth_chip = ChipSpecIR(
        part_number=part_number,
        package=candidate_pkg,
        pin_table=PinTableIR(pin_count_total=len(synth_pins), pins=synth_pins),
    )

    from pinseal.models import VerificationReport

    rep = VerificationReport(subject=part_number)
    _check_v4(synth_chip, rep, fp)
    errs = [i.message for i in rep.issues if i.severity == "ERROR"]
    if errs:
        return False, "；".join(errs)

    # 4. 显式双核 EPAD 到外围焊盘最小间隙（>= EPAD_PAD_CLEARANCE_MIN_MM）
    epads = [p for p in fp.pads if p.is_exposed_pad]
    outer = [p for p in fp.pads if not p.is_exposed_pad]
    if epads and outer:
        min_clr = float("inf")
        for ep in epads:
            for op in outer:
                dx = max(0.0, abs(op.center_x_mm - ep.center_x_mm) - (op.width_mm + ep.width_mm) / 2)
                dy = max(0.0, abs(op.center_y_mm - ep.center_y_mm) - (op.height_mm + ep.height_mm) / 2)
                min_clr = min(min_clr, math.hypot(dx, dy))
        if min_clr < EPAD_PAD_CLEARANCE_MIN_MM:
            return (
                False,
                f"EPAD 与外围焊盘间隙 {min_clr:.3f}mm < {EPAD_PAD_CLEARANCE_MIN_MM:.2f}mm",
            )

    return True, "几何约束全部通过（本体/QFN限位/脚距/EPAD间隙）"


def _build_candidate_prefill(
    vlm_dims: VlmExtractedDims | None,
    *,
    vlm_model: str,
    rendered_images: list[RenderedImageRecord],
    reason: str,
) -> dict:
    if vlm_dims is None:
        return {}
    prefill: dict = {
        "candidate_label": CANDIDATE_LABEL,
        "vlm_model": vlm_model,
        "evidence_page": vlm_dims.evidence_page,
        "image_sha256s": [img.sha256 for img in rendered_images],
        "reason": reason,
    }
    if vlm_dims.epad_x_mm is not None:
        prefill["epad_x"] = vlm_dims.epad_x_mm.model_dump(mode="json")
    if vlm_dims.epad_y_mm is not None:
        prefill["epad_y"] = vlm_dims.epad_y_mm.model_dump(mode="json")
    if vlm_dims.lead_width_mm is not None:
        prefill["lead_width"] = vlm_dims.lead_width_mm.model_dump(mode="json")
    if vlm_dims.lead_length_mm is not None:
        prefill["lead_length"] = vlm_dims.lead_length_mm.model_dump(mode="json")
    return prefill


def _build_unresolvable_result(
    pkg: PackageDimsIR,
    *,
    missing_fields: list[str],
    vector_pages: list[int],
    rendered_images: list[RenderedImageRecord],
    vlm_dims: VlmExtractedDims | None,
    vlm_available: bool,
    vlm_model: str,
    vlm_error: str,
    ocr_result: OcrResult,
    l1_fields: list[str],
    trigger_reason: str,
) -> ReconcileResult:
    """P1-1：非 EPAD 零值尺寸 VLM 补不齐 → 一律 L1 Exit 2，不发无 resolve 通道的黄屏。

    ``l1_fields`` 为本轮无法经 VLM 补齐且无人工裁决通道（``--resolve`` 仅支持
    ``EPAD_DIMS``）的字段：body/span 类字段 VLM Schema 根本不可读，lead 类字段
    VLM 未读出时同样补不齐——两者都不允许以 L2 黄屏收场。
    """
    reason = (
        f"缺失字段 {l1_fields} 为非 EPAD 尺寸且本轮无法由 VLM 补齐"
        "（本体/跨距类字段 VLM Schema 不可读；引脚类字段 VLM 未读出即补不齐），"
        "--resolve 仅支持 EPAD_DIMS 补填（无人工裁决通道）→ 不发黄屏，一律 L1 Exit 2"
        + (f"；{vlm_error}" if vlm_error else "")
    )
    prefill = _build_candidate_prefill(
        vlm_dims, vlm_model=vlm_model, rendered_images=rendered_images, reason=reason,
    )
    return ReconcileResult(
        package=pkg,  # 严禁绕过对账落盘任何 VLM 读数！
        audit=VlmOcrAudit(
            triggered=True,
            trigger_reason=trigger_reason,
            vector_pages=list(vector_pages),
            missing_fields=list(missing_fields),
            rendered_images=list(rendered_images),
            vlm_model=vlm_model,
            vlm_available=vlm_available,
            vlm_readings=vlm_dims,
            ocr_engine=ocr_result.engine,
            ocr_available=ocr_result.available,
            ocr_raw_tokens=list(ocr_result.tokens[:200]),
            ocr_raw_text=ocr_result.raw_text[:4000],
            reconcile_status="unresolvable_l1",
            source="vlm_candidate" if prefill else "none",
            summary_reason=reason,
            auto_applied=False,
            visual_candidate_prefill=prefill,
        ),
        auto_applied=False,
    )


def reconcile_vlm_ocr_geometry(
    pkg: PackageDimsIR,
    *,
    missing_fields: list[str],
    vector_pages: list[int],
    rendered_images: list[RenderedImageRecord],
    vlm_dims: VlmExtractedDims | None,
    vlm_available: bool,
    vlm_model: str,
    vlm_error: str = "",
    ocr_result: OcrResult,
    part_number: str = "",
) -> ReconcileResult:
    """执行 VLM 读数 + 本地 OCR 数字 + 几何约束三方对账（P1-1 / P1-2 收紧口径）。"""
    if not missing_fields or not vector_pages:
        return ReconcileResult(
            package=pkg,
            audit=VlmOcrAudit(
                triggered=False,
                trigger_reason="文本提取关键尺寸完整或无矢量机械图页，不触发 VLM",
                vector_pages=list(vector_pages),
                missing_fields=list(missing_fields),
                reconcile_status="not_triggered",
                source="none",
                auto_applied=False,
            ),
            auto_applied=False,
        )

    # P2：渲染截断（max_pages 上限）如实记录在 trigger_reason
    rendered_pages = sorted({img.page_number for img in rendered_images})
    truncated_pages = [p for p in vector_pages if p not in set(rendered_pages)]
    trunc_note = (
        f"；渲染截断：矢量页 {truncated_pages} 超出单次渲染页数上限未参与本轮 VLM/OCR"
        if truncated_pages
        else ""
    )
    trigger_reason = f"矢量页 {vector_pages} 且文本提取缺失 {missing_fields}{trunc_note}"

    # P1-1 第一道分流：body/span 类非 EPAD 字段 VLM Schema 不可读 → 无论 VLM 是否可用
    # 都补不齐且无人工裁决通道，一律 L1 Exit 2，绝不发黄屏。
    unfillable = [f for f in missing_fields if f not in VLM_FILLABLE_FIELDS]
    if unfillable:
        return _build_unresolvable_result(
            pkg,
            missing_fields=missing_fields,
            vector_pages=vector_pages,
            rendered_images=rendered_images,
            vlm_dims=vlm_dims,
            vlm_available=vlm_available,
            vlm_model=vlm_model,
            vlm_error=vlm_error,
            ocr_result=ocr_result,
            l1_fields=unfillable,
            trigger_reason=trigger_reason,
        )

    # 1. VLM 不可用或未读出全部缺失字段 → L2 黄屏（若读出部分值仍保留候选供参考）
    if not vlm_available or vlm_dims is None:
        reason = vlm_error or "VLM 独立凭据未配置（需设置 PINSEAL_VLM_API_KEY 与 PINSEAL_VLM_MODEL）"
        return ReconcileResult(
            package=pkg,
            audit=VlmOcrAudit(
                triggered=True,
                trigger_reason=trigger_reason,
                vector_pages=list(vector_pages),
                missing_fields=list(missing_fields),
                rendered_images=list(rendered_images),
                vlm_model=vlm_model,
                vlm_available=False,
                vlm_readings=vlm_dims,
                ocr_engine=ocr_result.engine,
                ocr_available=ocr_result.available,
                ocr_raw_tokens=list(ocr_result.tokens[:200]),
                ocr_raw_text=ocr_result.raw_text[:4000],
                reconcile_status="vlm_unavailable",
                source="none",
                summary_reason=reason,
                auto_applied=False,
            ),
            auto_applied=False,
        )

    field_to_dim: dict[str, DimensionRange | None] = {
        "epad_x": vlm_dims.epad_x_mm,
        "epad_y": vlm_dims.epad_y_mm,
        "lead_width": vlm_dims.lead_width_mm,
        "lead_length": vlm_dims.lead_length_mm,
    }
    updates: dict = {}
    missing_from_vlm: list[str] = []
    for fname in missing_fields:
        dim = field_to_dim.get(fname)
        if dim is None:
            missing_from_vlm.append(fname)
        else:
            updates[fname] = dim

    # P1-1 第二道分流：lead 类非 EPAD 字段 VLM 未读出（严格 null）→ 补不齐 → L1 Exit 2
    l1_lead_fields = [f for f in missing_from_vlm if f not in ("epad_x", "epad_y")]
    if l1_lead_fields:
        return _build_unresolvable_result(
            pkg,
            missing_fields=missing_fields,
            vector_pages=vector_pages,
            rendered_images=rendered_images,
            vlm_dims=vlm_dims,
            vlm_available=vlm_available,
            vlm_model=vlm_model,
            vlm_error=f"VLM 未读出缺失字段 {l1_lead_fields}（严格 null，禁止猜测）",
            ocr_result=ocr_result,
            l1_fields=l1_lead_fields,
            trigger_reason=trigger_reason,
        )

    if missing_from_vlm:
        reason = f"VLM 未读出缺失字段 {missing_from_vlm}（严格 null，禁止猜测），降级 L2 人工确认"
        prefill = _build_candidate_prefill(
            vlm_dims, vlm_model=vlm_model, rendered_images=rendered_images, reason=reason,
        )
        return ReconcileResult(
            package=pkg,
            audit=VlmOcrAudit(
                triggered=True,
                trigger_reason=trigger_reason,
                vector_pages=list(vector_pages),
                missing_fields=list(missing_fields),
                rendered_images=list(rendered_images),
                vlm_model=vlm_model,
                vlm_available=True,
                vlm_readings=vlm_dims,
                ocr_engine=ocr_result.engine,
                ocr_available=ocr_result.available,
                ocr_raw_tokens=list(ocr_result.tokens[:200]),
                ocr_raw_text=ocr_result.raw_text[:4000],
                reconcile_status="disagreed",
                source="vlm_candidate" if prefill else "none",
                summary_reason=reason,
                auto_applied=False,
                visual_candidate_prefill=prefill,
            ),
            auto_applied=False,
        )

    # P1-2 evidence 门禁：VLM 证据页必须在渲染页内（拦截 evidence_page=999 / 跨页 p.78 洗白 p.77）
    evidence_page_ok = vlm_dims.evidence_page in set(rendered_pages)

    # 2. 组装候选封装并跑几何约束（复用现有 _check_v4 + solve_footprint + 非正值双保险）
    candidate_pkg = pkg.model_copy(update={**updates, "evidence_page": vlm_dims.evidence_page})
    geom_ok, geom_reason = _check_geometry_constraints(
        candidate_pkg, part_number=part_number or "CANDIDATE",
    )

    # 3. 逐字段检查本地 OCR 数字印证（限定 evidence_page 同页 token，杜绝跨页洗白）
    checks: list[VlmOcrCheckItem] = []
    ocr_all_ok = ocr_result.available
    for fname in missing_fields:
        dim = field_to_dim[fname]
        assert dim is not None
        if not ocr_result.available:
            checks.append(VlmOcrCheckItem(
                field=fname,
                vlm_nom_mm=float(dim.nom_mm),
                ocr_matched=False,
                ocr_matched_tokens=[],
                geometry_ok=geom_ok,
                reason=ocr_result.error or "本地 OCR 引擎不可用",
            ))
            ocr_all_ok = False
        elif not evidence_page_ok:
            checks.append(VlmOcrCheckItem(
                field=fname,
                vlm_nom_mm=float(dim.nom_mm),
                ocr_matched=False,
                ocr_matched_tokens=[],
                geometry_ok=geom_ok,
                reason=(
                    f"VLM evidence_page={vlm_dims.evidence_page} 不在渲染页 {rendered_pages} 内"
                    "（跨页洗白拦截），OCR 拒绝对账"
                ),
            ))
            ocr_all_ok = False
        else:
            ok, matched_tokens, ocr_msg = _check_dim_range_ocr(
                dim, ocr_result, page_number=vlm_dims.evidence_page,
            )
            checks.append(VlmOcrCheckItem(
                field=fname,
                vlm_nom_mm=float(dim.nom_mm),
                ocr_matched=ok,
                ocr_matched_tokens=matched_tokens,
                geometry_ok=geom_ok,
                reason=ocr_msg,
            ))
            if not ok:
                ocr_all_ok = False

    # 4. 决策：三方全一致 → 自动填入（vlm+ocr）；任一失败 → 降级 L2 黄屏预填 VLM 候选
    status: Literal[
        "agreed", "disagreed", "vlm_unavailable", "ocr_unavailable",
        "geometry_conflict", "not_triggered", "unresolvable_l1",
    ]
    if ocr_all_ok and geom_ok and evidence_page_ok:
        status = "agreed"
        summary = (
            f"三方对账一致（VLM={vlm_model} + OCR={ocr_result.engine} + 几何约束通过），"
            f"自动填入 {missing_fields}，来源标注 vlm+ocr"
        )
        return ReconcileResult(
            package=candidate_pkg,
            audit=VlmOcrAudit(
                triggered=True,
                trigger_reason=trigger_reason,
                vector_pages=list(vector_pages),
                missing_fields=list(missing_fields),
                rendered_images=list(rendered_images),
                vlm_model=vlm_model,
                vlm_available=True,
                vlm_readings=vlm_dims,
                ocr_engine=ocr_result.engine,
                ocr_available=True,
                ocr_raw_tokens=list(ocr_result.tokens[:200]),
                ocr_raw_text=ocr_result.raw_text[:4000],
                reconcile_status=status,
                source="vlm+ocr",
                checks=checks,
                summary_reason=summary,
                auto_applied=True,
            ),
            auto_applied=True,
        )

    if not evidence_page_ok:
        status = "disagreed"
        summary = (
            f"三方对账拒绝（VLM evidence_page={vlm_dims.evidence_page} 不在渲染页 "
            f"{rendered_pages} 内，跨页洗白拦截）；已降级 L2 黄屏并预填 VLM 候选值待人工确认"
        )
    elif not geom_ok:
        status = "geometry_conflict"
        summary = f"三方对账失败（几何约束冲突）：{geom_reason}；已降级 L2 黄屏待人工确认"
    elif not ocr_result.available:
        status = "ocr_unavailable"
        summary = (
            f"三方对账未完成（本地 OCR 不可用：{ocr_result.error}）；"
            "已降级 L2 黄屏并预填 VLM 候选值待人工确认"
        )
    else:
        bad_fields = [c.field for c in checks if not c.ocr_matched]
        summary = (
            f"三方对账不一致（OCR 未印证 VLM 字段 {bad_fields}）；"
            "已降级 L2 黄屏并预填 VLM 候选值待人工确认"
        )
        status = "disagreed"

    prefill = _build_candidate_prefill(
        vlm_dims, vlm_model=vlm_model, rendered_images=rendered_images, reason=summary,
    )
    return ReconcileResult(
        package=pkg,  # 严禁绕过对账直接落盘 VLM 读数！
        audit=VlmOcrAudit(
            triggered=True,
            trigger_reason=trigger_reason,
            vector_pages=list(vector_pages),
            missing_fields=list(missing_fields),
            rendered_images=list(rendered_images),
            vlm_model=vlm_model,
            vlm_available=True,
            vlm_readings=vlm_dims,
            ocr_engine=ocr_result.engine,
            ocr_available=ocr_result.available,
            ocr_raw_tokens=list(ocr_result.tokens[:200]),
            ocr_raw_text=ocr_result.raw_text[:4000],
            reconcile_status=status,
            source="vlm_candidate",
            checks=checks,
            summary_reason=summary,
            auto_applied=False,
            visual_candidate_prefill=prefill,
        ),
        auto_applied=False,
    )
