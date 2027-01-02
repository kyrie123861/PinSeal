"""Phase 4 数据手册定位与异构双通道提取引擎（PDF → ChipSpecIR + TruthTable）。"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pinseal.ingest.design_guide import (
    build_design_guide_record,
    compute_quote_sha256,
    detect_channel_rule_diffs,
    detect_rule_conflicts,
    merge_rules_no_overwrite,
    tag_rules_provenance,
)
from pinseal.ingest.extract_package import extract_package_dims
from pinseal.ingest.extract_pins import (
    ChannelBMode,
    PinExtractionResult,
    VlmCoarsePinCheck,
    extract_pins_channel_a,
    extract_pins_channel_b_cross_model,
    extract_pins_channel_b_vlm_coarse,
    extract_pins_deterministic,
    extract_pins_dual_channel,
    load_ground_truth,
)
from pinseal.ingest.extract_rules import (
    RULE_TYPE_CHECKLIST,
    RuleChecklistItem,
    RuleChecklistReport,
    extract_design_rules,
    extract_rules_checklist,
)
from pinseal.ingest.llm_client import (
    LLMCallMetrics,
    LLMConfig,
    LLMResponse,
    MissingApiKeyError,
    OpenAICompatibleClient,
)
from pinseal.ingest.ocr_engine import OcrResult, extract_numeric_strings, run_local_ocr
from pinseal.ingest.pdf_locator import (
    LocatedDatasheet,
    LocatedPage,
    assert_pdf_magic,
    format_pages_for_prompt,
    locate_datasheet_pages,
    locate_design_guide_pages,
)
from pinseal.ingest.reconcile_vlm_ocr import (
    CANDIDATE_LABEL,
    FIELD_LABELS,
    HALF_TOL_EXACT_ABS_MM,
    HALF_TOL_NEAR_GAP_PX,
    OCR_MATCH_TOL_LARGE_MM,
    OCR_MATCH_TOL_SMALL_MM,
    VLM_FILLABLE_FIELDS,
    ReconcileResult,
    ocr_match_tolerance_mm,
    reconcile_vlm_ocr_geometry,
)
from pinseal.ingest.vector_render import (
    DEFAULT_VECTOR_RENDER_DPI,
    RenderedPageImage,
    render_vector_page_pair,
    render_vector_pages_bundle,
)
from pinseal.ingest.vlm_extract import (
    detect_missing_package_fields,
    extract_missing_dims_with_vlm,
    load_vlm_only_config,
)
from pinseal.models import (
    ChipSpecIR,
    DesignGuideRecord,
    PackageDimsIR,
    RuleConflictRecord,
    VlmOcrAudit,
)
from pinseal.models.ir import DensityLevel
from pinseal.verifier.truth_adapters import TruthTable


def normalize_chip_pin_conventions(chip: ChipSpecIR) -> ChipSpecIR:
    """将唯一无冲突的 EPAD 脚号别名（如 ``EP``/``EPAD``/``PAD``/``TH``/``THERMAL_PAD``）安全归一为期望编号。

    若 ``epad_num`` 已被占用，或存在多个 EPAD 别名（疑似重脚），严禁合并，原样保留交 ``cross_check`` 触发 L1。
    """
    pkg = chip.package
    if not pkg.has_exposed_pad:
        return chip
    from pinseal.verifier.cross_check import EPAD_NUM_ALIASES

    epad_num = (pkg.epad_pin_number or str(pkg.pin_count + 1)).strip()
    existing = {p.number.strip() for p in chip.pin_table.pins}
    if epad_num in existing:
        return chip
    alias_hits = [p.number.strip() for p in chip.pin_table.pins
                  if p.number.strip().upper() in EPAD_NUM_ALIASES]
    if len(alias_hits) != 1:
        return chip
    alias = alias_hits[0]
    new_pins = [
        p.model_copy(update={"number": epad_num}) if p.number.strip() == alias else p
        for p in chip.pin_table.pins
    ]
    return chip.model_copy(update={
        "pin_table": chip.pin_table.model_copy(update={"pins": new_pins}),
    })


def normalize_rule_pin_refs(chip: ChipSpecIR) -> ChipSpecIR:
    """将 DesignRulesIR 中误填为引脚名（且唯一匹配 PinSpec.name）的引用归一化为 PinSpec.number。

    若既不匹配任何 PinSpec.number 也不唯一匹配 PinSpec.name，保留原值交由 cross_check 触发
    L1 ERROR（V3_RULE_PIN_UNKNOWN），绝不静默丢弃或放任后续构建阶段崩溃。
    """
    valid_nums = {p.number.strip() for p in chip.pin_table.pins}
    by_name: dict[str, list[str]] = {}
    for p in chip.pin_table.pins:
        key = p.name.strip().upper()
        if key:
            by_name.setdefault(key, []).append(p.number.strip())

    def _norm(ref: str) -> str:
        s = ref.strip()
        if s in valid_nums:
            return s
        hits = by_name.get(s.upper(), [])
        return hits[0] if len(hits) == 1 else s

    rules = chip.rules
    new_diff = [
        r.model_copy(update={"pos_pin": _norm(r.pos_pin), "neg_pin": _norm(r.neg_pin)})
        for r in rules.diff_pair_rules
    ]
    new_dec = [
        r.model_copy(update={"target_pins": [_norm(p) for p in r.target_pins]})
        for r in rules.decoupling_rules
    ]
    new_ko = [
        r.model_copy(update={"anchor_pins": [_norm(p) for p in r.anchor_pins]})
        for r in rules.keepout_rules
    ]
    new_strap = [
        r.model_copy(update={"pin_number": _norm(r.pin_number)})
        for r in rules.strapping_rules
    ]
    return chip.model_copy(update={
        "rules": rules.model_copy(update={
            "diff_pair_rules": new_diff,
            "decoupling_rules": new_dec,
            "keepout_rules": new_ko,
            "strapping_rules": new_strap,
        }),
    })


@dataclass
class IngestResult:
    """完整 PDF 提取聚合结果（含通道 B 模式、覆盖率、页码定位摘要、VLM+OCR 审计与 Token 统计）。"""

    chip: ChipSpecIR
    truth_table: TruthTable | None
    channel_b_mode: ChannelBMode
    located: LocatedDatasheet
    metrics: list[LLMCallMetrics] = field(default_factory=list)
    vlm_coarse: VlmCoarsePinCheck | None = None
    channel_b_verified_pins: int | None = None
    channel_b_total_pins: int | None = None
    channel_b_coverage: float | None = None
    vlm_ocr_audit: VlmOcrAudit | None = None
    rule_checklist: RuleChecklistReport | None = None
    design_guides: list[DesignGuideRecord] = field(default_factory=list)
    rule_conflicts: list[RuleConflictRecord] = field(default_factory=list)
    guide_checklists: list[dict] = field(default_factory=list)

    def metrics_summary(self) -> dict:
        from pinseal.models.verification import (
            CHANNEL_B_COVERAGE_MIN,
            CHANNEL_B_EXEMPT_MODES,
        )
        summary: dict = {
            "channel_b_mode": self.channel_b_mode,
            "channel_b_verified_pins": self.channel_b_verified_pins,
            "channel_b_total_pins": self.channel_b_total_pins,
            "channel_b_coverage": self.channel_b_coverage,
            "channel_b_coverage_min": CHANNEL_B_COVERAGE_MIN,
            "channel_b_degraded": (
                self.channel_b_mode not in CHANNEL_B_EXEMPT_MODES
                and (self.channel_b_coverage is None
                     or self.channel_b_coverage < CHANNEL_B_COVERAGE_MIN)
            ),
            "located": self.located.summary(),
            "llm_calls": len(self.metrics),
            "prompt_tokens": sum(m.prompt_tokens for m in self.metrics),
            "completion_tokens": sum(m.completion_tokens for m in self.metrics),
            "total_tokens": sum(m.total_tokens for m in self.metrics),
            "elapsed_ms": sum(m.elapsed_ms for m in self.metrics),
            "models": sorted({m.model_name for m in self.metrics}),
        }
        if self.vlm_ocr_audit is not None:
            summary["vlm_ocr"] = {
                "triggered": self.vlm_ocr_audit.triggered,
                "reconcile_status": self.vlm_ocr_audit.reconcile_status,
                "source": self.vlm_ocr_audit.source,
                "vlm_model": self.vlm_ocr_audit.vlm_model,
                "ocr_engine": self.vlm_ocr_audit.ocr_engine,
                "auto_applied": self.vlm_ocr_audit.auto_applied,
                "missing_fields": list(self.vlm_ocr_audit.missing_fields),
                "vector_pages": list(self.vlm_ocr_audit.vector_pages),
                "image_sha256s": [img.sha256 for img in self.vlm_ocr_audit.rendered_images],
            }
        if self.rule_checklist is not None:
            summary["rule_checklist"] = self.rule_checklist.to_dict()
        if self.design_guides:
            summary["design_guides"] = [g.model_dump(mode="json") for g in self.design_guides]
        if self.rule_conflicts:
            summary["rule_conflicts"] = [c.model_dump(mode="json") for c in self.rule_conflicts]
        if self.guide_checklists:
            summary["guide_checklists"] = list(self.guide_checklists)
        return summary


def run_vector_vlm_ocr_fallback(
    pdf_path: Path,
    package_ir: PackageDimsIR,
    *,
    vector_pages: list[int],
    chip_name: str,
    package_name: str,
    vlm_dims_client: OpenAICompatibleClient | None = None,
    evidence_dir: Path | None = None,
    ocr_runner: Callable[[list[RenderedPageImage]], OcrResult] | None = None,
    dpi: int = DEFAULT_VECTOR_RENDER_DPI,
    force_unverified_vector: bool = False,
) -> tuple[ReconcileResult, list[LLMCallMetrics]]:
    """矢量页缺失关键尺寸时触发 VLM + 本地 OCR 双路独立提取与三方对账。

    触发条件（红线 #6 + P0 防记忆填充）：
    - 当 ``vector_pages`` 非空 **且** ``detect_missing_package_fields(...)`` 非空时触发；
    - ``force_unverified_vector=True``（``--use-vlm`` 且存在矢量机械页）时，
      文本通道给出的 EPAD/引脚尺寸一律视为未证并清掉 EPAD 内存值，
      必须经 VLM+OCR 三方对账通过才可落盘，否则降 L2，禁止凭记忆直通绿屏；
    - STM32 等文本页完整的器件直接返回 ``not_triggered``，零渲染、零 VLM/OCR 调用。
    """
    missing_fields = detect_missing_package_fields(
        package_ir, vector_pages, force_vlm_verify=force_unverified_vector,
    )
    if not missing_fields or not vector_pages:
        rec = reconcile_vlm_ocr_geometry(
            package_ir,
            missing_fields=missing_fields,
            vector_pages=vector_pages,
            rendered_images=[],
            vlm_dims=None,
            vlm_available=False,
            vlm_model="",
            ocr_result=OcrResult(engine="unavailable", available=False),
            part_number=chip_name,
        )
        return rec, []

    # P0 防记忆填充：矢量页 + --use-vlm 下，清除文本通道未经证实的 EPAD 尺寸，
    # 确保若 VLM/OCR 对账失败或未启用，绝不会带着文本记忆值直通绿屏。
    working_pkg = package_ir
    if force_unverified_vector and package_ir.has_exposed_pad:
        clear_updates: dict = {}
        if "epad_x" in missing_fields:
            clear_updates["epad_x"] = None
        if "epad_y" in missing_fields:
            clear_updates["epad_y"] = None
        if clear_updates:
            working_pkg = package_ir.model_copy(update=clear_updates)

    run_ocr = ocr_runner or run_local_ocr
    # P1-1：仅当存在 VLM 可读（fillable）的缺失字段时才调用 VLM；
    # body/span 类字段 VLM Schema 不可读，调用了也补不齐（reconcile 会判 unresolvable_l1）。
    fillable_fields = [f for f in missing_fields if f in VLM_FILLABLE_FIELDS]

    def _exec(render_dir: Path) -> tuple[ReconcileResult, list[LLMCallMetrics]]:
        rendered = render_vector_pages_bundle(pdf_path, vector_pages, render_dir, dpi=dpi)
        # 两路严格独立运行，互不喂结果：
        # 1) 本地 OCR 路只扫渲染图
        ocr_result = run_ocr(rendered)
        # 2) VLM 路只看渲染图（整页 + 裁切放大图），绝不接触 OCR 结果
        extra_metrics: list[LLMCallMetrics] = []
        vlm_dims = None
        vlm_available = False
        vlm_model = ""
        vlm_error = ""
        if vlm_dims_client is not None and fillable_fields:
            vlm_model = vlm_dims_client.config.model
            vlm_dims, vlm_m, vlm_error = extract_missing_dims_with_vlm(
                rendered,
                vlm_dims_client,
                chip_name=chip_name,
                package_name=package_name,
                missing_fields=fillable_fields,
                default_page=vector_pages[0],
            )
            if vlm_m is not None:
                extra_metrics.append(vlm_m)
            vlm_available = vlm_dims is not None
        elif vlm_dims_client is not None:
            vlm_error = (
                f"缺失字段 {missing_fields} 均不在 VLM 可读字段集 "
                f"{sorted(VLM_FILLABLE_FIELDS)} 内（本体/跨距类尺寸无 VLM 通道），跳过 VLM 调用"
            )
        else:
            vlm_error = "VLM 独立凭据未配置（需设置 PINSEAL_VLM_API_KEY 与 PINSEAL_VLM_MODEL）"

        rec = reconcile_vlm_ocr_geometry(
            working_pkg,
            missing_fields=missing_fields,
            vector_pages=vector_pages,
            rendered_images=[item.record for item in rendered],
            vlm_dims=vlm_dims,
            vlm_available=vlm_available,
            vlm_model=vlm_model,
            vlm_error=vlm_error,
            ocr_result=ocr_result,
            part_number=chip_name,
        )
        return rec, extra_metrics

    if evidence_dir is not None:
        return _exec(Path(evidence_dir))
    with tempfile.TemporaryDirectory(prefix="pinseal_vec_vlm_") as tmp_dir:
        return _exec(Path(tmp_dir))


def extract_chip_spec_from_pdf(
    pdf_path: Path,
    client: OpenAICompatibleClient,
    *,
    chip_name: str,
    package_name: str,
    density_level: DensityLevel = "B",
    truth_path: Path | None = None,
    channel_b_client: OpenAICompatibleClient | None = None,
    vlm_client: OpenAICompatibleClient | None = None,
    vector_vlm_client: OpenAICompatibleClient | None = None,
    image_dir: Path | None = None,
    vlm_evidence_dir: Path | None = None,
    ocr_runner: Callable[[list[RenderedPageImage]], OcrResult] | None = None,
    vector_render_dpi: int = DEFAULT_VECTOR_RENDER_DPI,
    strict_rule_pages: bool = False,
    design_guide_paths: Sequence[Path] | None = None,
    force_vlm_vector_check: bool = False,
) -> IngestResult:
    """Stage 1 + Stage 2 完整串联：PDF 定向定位 → 双通道提取 → 矢量页 VLM+OCR 三方对账 → 规则清单 → ChipSpecIR。"""
    located = locate_datasheet_pages(
        pdf_path,
        package_hint=package_name,
        image_dir=image_dir,
    )
    pin_res = extract_pins_dual_channel(
        located.pinout_pages,
        client,
        chip_name=chip_name,
        package_name=package_name,
        truth_path=truth_path,
        channel_b_client=channel_b_client,
        vlm_client=vlm_client,
    )
    package_ir, pkg_metrics = extract_package_dims(
        located.package_pages,
        client,
        chip_name=chip_name,
        package_name=package_name,
        density_level=density_level,
        use_images=vlm_client is not None,
    )

    # 触发条件 #6 + P0 防记忆填充：矢量页缺失关键尺寸或 --use-vlm 下强制复核 EPAD/引脚尺寸
    rec_res, vlm_metrics = run_vector_vlm_ocr_fallback(
        pdf_path,
        package_ir,
        vector_pages=located.vector_only_package_pages,
        chip_name=chip_name,
        package_name=package_name,
        vlm_dims_client=vector_vlm_client,
        evidence_dir=vlm_evidence_dir,
        ocr_runner=ocr_runner,
        dpi=vector_render_dpi,
        force_unverified_vector=force_vlm_vector_check,
    )
    package_ir = rec_res.package

    rules_ir, rule_checklist, rules_metrics_list = extract_rules_checklist(
        located.rule_pages,
        client,
        chip_name=chip_name,
        package_name=package_name,
        pin_table=pin_res.pin_table,
        package=package_ir,
        strict_page_match=strict_rule_pages,
    )

    all_metrics = [*pin_res.metrics, pkg_metrics, *vlm_metrics, *rules_metrics_list]
    design_guides: list[DesignGuideRecord] = []
    rule_conflicts: list[RuleConflictRecord] = []
    guide_checklists: list[dict] = []

    if design_guide_paths:
        main_pdf_name = Path(pdf_path).name
        # 挂载设计指南时，为主手册规则补齐来源文件名与原文哈希
        rules_ir = tag_rules_provenance(
            rules_ir,
            source_file=main_pdf_name,
            source_kind="datasheet",
            pages=located.rule_pages,
        )
        for gp in design_guide_paths:
            gp_path = Path(gp)
            guide_loc = locate_design_guide_pages(
                gp_path,
                package_hint=package_name,
            )
            guide_rec = build_design_guide_record(gp_path, guide_loc)
            design_guides.append(guide_rec)
            g_rules, g_chk, g_metrics = extract_rules_checklist(
                guide_loc.rule_pages,
                client,
                chip_name=chip_name,
                package_name=package_name,
                pin_table=pin_res.pin_table,
                package=package_ir,
                strict_page_match=True,
            )
            all_metrics.extend(g_metrics)
            g_rules = tag_rules_provenance(
                g_rules,
                source_file=gp_path.name,
                source_kind="design_guide",
                pages=guide_loc.rule_pages,
            )
            # 若配置了通道 B 客户端，设计指南与主手册同走双通道提取并检测通道间冲突
            if channel_b_client is not None and guide_loc.rule_pages:
                g_rules_b, _g_chk_b, g_metrics_b = extract_rules_checklist(
                    guide_loc.rule_pages,
                    channel_b_client,
                    chip_name=chip_name,
                    package_name=package_name,
                    pin_table=pin_res.pin_table,
                    package=package_ir,
                    strict_page_match=True,
                )
                all_metrics.extend(g_metrics_b)
                g_rules_b = tag_rules_provenance(
                    g_rules_b,
                    source_file=f"{gp_path.name}:channel_b",
                    source_kind="design_guide",
                    pages=guide_loc.rule_pages,
                )
                ch_conflicts = detect_channel_rule_diffs(
                    g_rules,
                    g_rules_b,
                    source_file=gp_path.name,
                )
                rule_conflicts.extend(ch_conflicts)

            guide_checklists.append({
                "filename": gp_path.name,
                "sha256": guide_rec.sha256,
                "located_pages": guide_rec.located_pages,
                "checklist": g_chk.to_dict(),
            })
            rules_ir, src_conflicts = merge_rules_no_overwrite(
                rules_ir,
                g_rules,
                main_source_file=main_pdf_name,
                guide_source_file=gp_path.name,
            )
            rule_conflicts.extend(src_conflicts)

    chip = normalize_rule_pin_refs(normalize_chip_pin_conventions(ChipSpecIR(
        part_number=chip_name,
        package=package_ir,
        pin_table=pin_res.pin_table,
        rules=rules_ir,
    )))
    return IngestResult(
        chip=chip,
        truth_table=pin_res.truth_table,
        channel_b_mode=pin_res.channel_b_mode,
        located=located,
        metrics=all_metrics,
        vlm_coarse=pin_res.vlm_coarse,
        channel_b_verified_pins=pin_res.channel_b_verified_pins,
        channel_b_total_pins=pin_res.channel_b_total_pins,
        channel_b_coverage=pin_res.channel_b_coverage,
        vlm_ocr_audit=rec_res.audit,
        rule_checklist=rule_checklist,
        design_guides=design_guides,
        rule_conflicts=rule_conflicts,
        guide_checklists=guide_checklists,
    )


__all__ = [
    "CANDIDATE_LABEL",
    "DEFAULT_VECTOR_RENDER_DPI",
    "FIELD_LABELS",
    "HALF_TOL_EXACT_ABS_MM",
    "HALF_TOL_NEAR_GAP_PX",
    "OCR_MATCH_TOL_LARGE_MM",
    "OCR_MATCH_TOL_SMALL_MM",
    "RULE_TYPE_CHECKLIST",
    "VLM_FILLABLE_FIELDS",
    "ChannelBMode",
    "IngestResult",
    "LLMCallMetrics",
    "LLMConfig",
    "LLMResponse",
    "LocatedDatasheet",
    "LocatedPage",
    "MissingApiKeyError",
    "OcrResult",
    "OpenAICompatibleClient",
    "PinExtractionResult",
    "ReconcileResult",
    "RenderedPageImage",
    "RuleChecklistItem",
    "RuleChecklistReport",
    "VlmCoarsePinCheck",
    "assert_pdf_magic",
    "build_design_guide_record",
    "compute_quote_sha256",
    "detect_channel_rule_diffs",
    "detect_missing_package_fields",
    "detect_rule_conflicts",
    "extract_chip_spec_from_pdf",
    "extract_design_rules",
    "extract_missing_dims_with_vlm",
    "extract_numeric_strings",
    "extract_package_dims",
    "extract_pins_channel_a",
    "extract_pins_channel_b_cross_model",
    "extract_pins_channel_b_vlm_coarse",
    "extract_pins_deterministic",
    "extract_pins_dual_channel",
    "extract_rules_checklist",
    "format_pages_for_prompt",
    "load_ground_truth",
    "load_vlm_only_config",
    "locate_datasheet_pages",
    "locate_design_guide_pages",
    "merge_rules_no_overwrite",
    "normalize_chip_pin_conventions",
    "normalize_rule_pin_refs",
    "ocr_match_tolerance_mm",
    "reconcile_vlm_ocr_geometry",
    "render_vector_page_pair",
    "render_vector_pages_bundle",
    "run_local_ocr",
    "run_vector_vlm_ocr_fallback",
    "tag_rules_provenance",
]
