"""Phase 4 数据手册定位与异构双通道提取引擎（PDF → ChipSpecIR + TruthTable）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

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
from pinseal.ingest.extract_rules import extract_design_rules
from pinseal.ingest.llm_client import (
    LLMCallMetrics,
    LLMConfig,
    LLMResponse,
    MissingApiKeyError,
    OpenAICompatibleClient,
)
from pinseal.ingest.pdf_locator import (
    LocatedDatasheet,
    LocatedPage,
    format_pages_for_prompt,
    locate_datasheet_pages,
)
from pinseal.models import ChipSpecIR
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
    """完整 PDF 提取聚合结果（含通道 B 模式、覆盖率、页码定位摘要与 Token 统计）。"""

    chip: ChipSpecIR
    truth_table: TruthTable | None
    channel_b_mode: ChannelBMode
    located: LocatedDatasheet
    metrics: list[LLMCallMetrics] = field(default_factory=list)
    vlm_coarse: VlmCoarsePinCheck | None = None
    channel_b_verified_pins: int | None = None
    channel_b_total_pins: int | None = None
    channel_b_coverage: float | None = None

    def metrics_summary(self) -> dict:
        from pinseal.models.verification import (
            CHANNEL_B_COVERAGE_MIN,
            CHANNEL_B_EXEMPT_MODES,
        )
        return {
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
    image_dir: Path | None = None,
) -> IngestResult:
    """Stage 1 + Stage 2 完整串联：PDF 定向定位 → 异构双通道提取 → ChipSpecIR。"""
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
    rules_ir, rules_metrics = extract_design_rules(
        located.rule_pages,
        client,
        chip_name=chip_name,
        package_name=package_name,
        pin_table=pin_res.pin_table,
    )

    all_metrics = [*pin_res.metrics, pkg_metrics]
    if rules_metrics is not None:
        all_metrics.append(rules_metrics)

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
    )


__all__ = [
    "ChannelBMode",
    "IngestResult",
    "LLMCallMetrics",
    "LLMConfig",
    "LLMResponse",
    "LocatedDatasheet",
    "LocatedPage",
    "MissingApiKeyError",
    "OpenAICompatibleClient",
    "PinExtractionResult",
    "VlmCoarsePinCheck",
    "extract_chip_spec_from_pdf",
    "extract_design_rules",
    "extract_package_dims",
    "extract_pins_channel_a",
    "extract_pins_channel_b_cross_model",
    "extract_pins_channel_b_vlm_coarse",
    "extract_pins_deterministic",
    "extract_pins_dual_channel",
    "format_pages_for_prompt",
    "load_ground_truth",
    "locate_datasheet_pages",
    "normalize_chip_pin_conventions",
    "normalize_rule_pin_refs",
]
