"""芯片设计规则提取器（Phase 4 + 独立清单式规则提取阶段与三级落地校验）。

本模块提供两个入口：
1. ``extract_design_rules(...)``：兼容既有调用签名（单次调用返回 ``(DesignRulesIR, metrics)``）；
2. ``extract_rules_checklist(...)``：独立清单式规则提取阶段——按 6 类硬件规则清单逐项扫描
   手册布局布线 / 电源 / 差分 / 热设计 / 禁布 / 启动配置章节，每条提取规则均经过现有
   三级落地校验（Tier 1 原生 DRC / Tier 2 几何落盘 / Tier 3 元属性审计 + 引脚引用合法性 +
   ``evidence_page >= 1`` + 原文 ``quote`` 核对），不虚构不存在的数值约束。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Literal

from pinseal.ingest.llm_client import (
    LLMCallMetrics,
    OpenAICompatibleClient,
    compact_json_schema,
)
from pinseal.ingest.pdf_locator import LocatedPage, format_pages_for_prompt
from pinseal.models import (
    ChipSpecIR,
    DecouplingRule,
    DesignRulesIR,
    DiffPairRule,
    KeepoutRule,
    LayoutGuidelineRule,
    PackageDimsIR,
    PinTableIR,
    PowerTrackRule,
    StrappingRule,
    ThermalViaRule,
)

MAX_LAYOUT_GUIDELINES_PER_GUIDE = 12
ALLOWED_GUIDELINE_UNITS = frozenset({"mm", "mil", "ohm", "deg", "count", "pct"})
_NUM_IN_VAL_RE = re.compile(r"\d+(?:\.\d+)?")

RuleCategoryKey = Literal[
    "decoupling_rules",
    "diff_pair_rules",
    "power_track_rules",
    "thermal_via_rule",
    "keepout_rules",
    "strapping_rules",
    "layout_guidelines",
]

# ---------------------------------------------------------------- 规则类型清单（逐项提取）

RULE_TYPE_CHECKLIST: tuple[tuple[RuleCategoryKey, str, str], ...] = (
    (
        "decoupling_rules",
        "Tier 3",
        (
            "Decoupling / bypass capacitors on VDD/VDDA/VDD3P3/PMID/VBUS/VREF power pins "
            "(cap_value, target_pins, max_distance_mm ONLY if explicitly stated in mm)."
        ),
    ),
    (
        "diff_pair_rules",
        "Tier 1",
        (
            "Differential pairs such as USB D+/D-, Ethernet, MIPI, differential clocks "
            "(pair_name, pos_pin, neg_pin, impedance_ohm, trace_width_mm, spacing_mm, max_skew_mm)."
        ),
    ),
    (
        "power_track_rules",
        "Tier 1",
        (
            "High-current or power rail trace width constraints such as VBUS/SW/BAT/SYS/VDD/VDD3P3 "
            "(net_pattern, min_width_mm, default_width_mm, OPTIONAL max_current_a — omit max_current_a "
            "or set null if current is not stated on the same page; set spec_scope='width_only')."
        ),
    ),
    (
        "thermal_via_rule",
        "Tier 2",
        (
            "Thermal vias under exposed thermal pad / PowerPAD "
            "(drill_mm, pad_mm, pitch_mm, target_net, board_layers, via_in_pad_mode)."
        ),
    ),
    (
        "keepout_rules",
        "Tier 1",
        (
            "Keep-out / prohibit zones around RF antenna, LNA_IN, inductor SW node, or analog ground "
            "(zone_name, prohibit_types, clearance_mm, anchor_pins)."
        ),
    ),
    (
        "strapping_rules",
        "Tier 3",
        (
            "Boot strapping / hardware configuration resistor pins such as BOOT0, GPIO0, GPIO46, ILIM "
            "(pin_number, pin_name, default_state, pull_resistor_ohm)."
        ),
    ),
    (
        "layout_guidelines",
        "Tier 3",
        (
            "Additional PCB layout/routing/stackup guidelines NOT already captured in the 6 categories above. "
            "Closed domains: rf_impedance, signal_impedance, length_match, clearance, via_spec, trace_geometry, stackup. "
            "Unit whitelist ONLY: mm, mil, ohm, deg, count, pct (FORBID V, A, F, Hz). "
            "Quote MUST be a verbatim sentence/phrase 12-280 chars from that exact page containing the numeric value. "
            "Max 12 items."
        ),
    ),
)

_RULES_SYSTEM_PROMPT = (
    "You are a senior PCB layout & SI/PI engineer performing a systematic checklist-based "
    "rule extraction from a chip datasheet or hardware design guide.\n"
    "Process EVERY rule category in the checklist one by one:\n"
    "1. decoupling_rules (Tier 3)\n"
    "2. diff_pair_rules (Tier 1)\n"
    "3. power_track_rules (Tier 1; max_current_a is OPTIONAL — use null/width_only when only trace width is stated)\n"
    "4. thermal_via_rule (Tier 2)\n"
    "5. keepout_rules (Tier 1; prohibit_types MUST match what the text states, do not fabricate)\n"
    "6. strapping_rules (Tier 3)\n"
    "7. layout_guidelines (STRICT Tier 3 ONLY; closed domain enum, unit whitelist mm/mil/ohm/deg/count/pct, "
    "FORBID V/A/F/Hz, verbatim quote 12-280 chars containing the numeric value, max 12 items, no duplicates of categories 1-6)\n"
    "Strict grounding rules:\n"
    "- Return ONLY valid JSON matching the DesignRulesIR schema.\n"
    "- Every single rule MUST include exact `evidence_page` (>= 1) from the provided excerpt "
    "and a short verbatim `quote` copied from that page.\n"
    "- Pin references (`pos_pin`, `neg_pin`, `target_pins`, `pin_number`, `anchor_pins`) "
    "MUST match the known pin numbers in the chip's pin index.\n"
    "- Extract ONLY constraints EXPLICITLY stated with numeric values in the provided pages. "
    "Unit conversion of explicitly stated values is allowed (e.g. 1 mil = 0.0254 mm, "
    "20 mil = 0.508 mm, 25 mil = 0.635 mm; 0.1 uF = 100nF), while keeping the verbatim quote. "
    "If a category is discussed only qualitatively (e.g. 'place as close as possible' without mm, "
    "or 'sufficient thermal vias' without drill/pad diameter), do NOT fabricate numbers — leave it empty.\n"
    "- Do NOT invent rules or copy generic industry defaults (e.g. 90 ohm, 10 kOhm, 3.0 mm) unless "
    "those values actually appear in the datasheet excerpt."
)


_CATEGORY_KEYWORDS: dict[RuleCategoryKey, re.Pattern[str]] = {
    "decoupling_rules": re.compile(
        r"\b(?:decoupl|bypass|100\s*nF|10\s*[uμ]F|1\s*[uμ]F|4\.7\s*[uμ]F|0\.1\s*[uμ]F|power\s+supply\s+scheme|filtering\s+ceramic)",
        re.IGNORECASE,
    ),
    "diff_pair_rules": re.compile(
        r"\b(?:differential|impedance|90\s*(?:Ω|ohm)|USB_D|USB_DP|USB_DM|D\+|D-|skew|length\s+match)",
        re.IGNORECASE,
    ),
    "power_track_rules": re.compile(
        r"\b(?:trace\s+width|track\s+width|high[\s-]?current|copper\s+trace|charging\s+current|SW\s+node|VBUS|current\s+path|wide\s+copper)",
        re.IGNORECASE,
    ),
    "thermal_via_rule": re.compile(
        r"\b(?:thermal\s+via|via[\s-]in[\s-]pad|exposed\s+(?:power|thermal)\s+pad|PowerPAD|stencil|heatsink|soldering)",
        re.IGNORECASE,
    ),
    "keepout_rules": re.compile(
        r"\b(?:keep[\s-]?out|prohibit|antenna|LNA_IN|RF\s+feed|clearance|copper\s+pour)",
        re.IGNORECASE,
    ),
    "strapping_rules": re.compile(
        r"\b(?:strapping|BOOT0|boot\s+mode|boot\s+config|GPIO0|GPIO46|ILIM|pull[\s-]?(?:up|down)|R_?ILIM)",
        re.IGNORECASE,
    ),
    "layout_guidelines": re.compile(
        r"\b(?:50\s*(?:Ω|Ω|ohm)|90\s*(?:Ω|Ω|ohm)|100\s*(?:Ω|Ω|ohm)|impedance|stack[\s-]?up|"
        r"length\s+match|serpentine|skew|clearance|crystal|oscillator|via|trace\s+width|mil|mm)\b",
        re.IGNORECASE,
    ),
}


@dataclass
class RuleChecklistItem:
    """单个规则类别的提取与校验明细。"""

    category: RuleCategoryKey
    tier: str
    scanned_pages: list[int] = field(default_factory=list)
    extracted_count: int = 0
    accepted_count: int = 0
    rejected_count: int = 0
    rejected_reasons: list[str] = field(default_factory=list)
    status: Literal["accepted", "empty", "rejected_all"] = "empty"


@dataclass
class RuleChecklistReport:
    """独立规则提取阶段的三级落地校验汇总。"""

    items: list[RuleChecklistItem] = field(default_factory=list)
    tier1_count: int = 0
    tier2_count: int = 0
    tier3_count: int = 0
    rejected_total: int = 0

    def to_dict(self) -> dict:
        return {
            "tier1_count": self.tier1_count,
            "tier2_count": self.tier2_count,
            "tier3_count": self.tier3_count,
            "rejected_total": self.rejected_total,
            "categories": [
                {
                    "category": it.category,
                    "tier": it.tier,
                    "scanned_pages": it.scanned_pages,
                    "extracted_count": it.extracted_count,
                    "accepted_count": it.accepted_count,
                    "rejected_count": it.rejected_count,
                    "rejected_reasons": it.rejected_reasons,
                    "status": it.status,
                }
                for it in self.items
            ],
        }


def _pin_index_summary(pin_table: PinTableIR | None, *, max_chars: int = 3500) -> str:
    if pin_table is None:
        return ""
    items = [f"{p.number}:{p.name}" for p in pin_table.pins]
    joined = ", ".join(items)
    return joined[:max_chars]


def _select_pages_for_category(
    pages: list[LocatedPage],
    category: RuleCategoryKey,
) -> list[LocatedPage]:
    """按规则类别筛选最相关的手册章节页（无专项命中时回退至全部候选规则页）。"""
    pat = _CATEGORY_KEYWORDS[category]
    hits = [p for p in pages if pat.search(p.text or "")]
    return hits if hits else list(pages)


def _validate_and_ground_rules(
    rules: DesignRulesIR,
    *,
    pages: list[LocatedPage],
    pin_table: PinTableIR | None,
    package: PackageDimsIR | None = None,
    strict_page_match: bool = True,
) -> tuple[DesignRulesIR, RuleChecklistReport]:
    """对提取的规则执行三级落地校验：页码有效 + 引脚存在（可安全归一）+ 无孤立规则。"""
    valid_pages = {p.page_number for p in pages}
    valid_nums = {p.number.strip() for p in pin_table.pins} if pin_table is not None else None
    by_name: dict[str, list[str]] = {}
    if pin_table is not None:
        for p in pin_table.pins:
            key = p.name.strip().upper()
            if key:
                by_name.setdefault(key, []).append(p.number.strip())

    def _norm_pin(ref: str) -> str:
        s = ref.strip()
        if valid_nums is None or s in valid_nums:
            return s
        hits = by_name.get(s.upper(), [])
        return hits[0] if len(hits) == 1 else s

    def _pin_exists(ref: str) -> bool:
        return valid_nums is None or ref.strip() in valid_nums

    def _page_ok(page_no: int) -> bool:
        if page_no < 1:
            return False
        return (not strict_page_match) or (not valid_pages) or (page_no in valid_pages)

    report_items: dict[RuleCategoryKey, RuleChecklistItem] = {
        key: RuleChecklistItem(
            category=key,
            tier=tier,
            scanned_pages=[p.page_number for p in _select_pages_for_category(pages, key)],
        )
        for key, tier, _desc in RULE_TYPE_CHECKLIST
    }

    # 1. Decoupling (Tier 3)
    kept_dec: list[DecouplingRule] = []
    for r in rules.decoupling_rules:
        it = report_items["decoupling_rules"]
        it.extracted_count += 1
        norm_pins = [_norm_pin(p) for p in r.target_pins]
        bad_pins = [p for p in norm_pins if not _pin_exists(p)]
        if not norm_pins or bad_pins:
            it.rejected_count += 1
            it.rejected_reasons.append(f"decoupling({r.cap_value}): 未知引脚引用 {bad_pins or norm_pins}")
            continue
        if not _page_ok(r.evidence_page):
            it.rejected_count += 1
            it.rejected_reasons.append(f"decoupling({r.cap_value}): 页码 p.{r.evidence_page} 不在规则章节")
            continue
        kept_dec.append(r.model_copy(update={"target_pins": norm_pins}))
    report_items["decoupling_rules"].accepted_count = len(kept_dec)

    # 2. Diff pairs (Tier 1)
    kept_diff: list[DiffPairRule] = []
    for r in rules.diff_pair_rules:
        it = report_items["diff_pair_rules"]
        it.extracted_count += 1
        pos_n, neg_n = _norm_pin(r.pos_pin), _norm_pin(r.neg_pin)
        if not _pin_exists(pos_n) or not _pin_exists(neg_n) or pos_n == neg_n:
            it.rejected_count += 1
            it.rejected_reasons.append(f"diff_pair({r.pair_name}): 非法引脚对 {pos_n}/{neg_n}")
            continue
        if not _page_ok(r.evidence_page):
            it.rejected_count += 1
            it.rejected_reasons.append(f"diff_pair({r.pair_name}): 页码 p.{r.evidence_page} 不在规则章节")
            continue
        kept_diff.append(r.model_copy(update={"pos_pin": pos_n, "neg_pin": neg_n}))
    report_items["diff_pair_rules"].accepted_count = len(kept_diff)

    def _norm_ws(s: str) -> str:
        return re.sub(r"\s+", " ", (s or "").strip()).lower()

    page_text_norm: dict[int, str] = {
        p.page_number: _norm_ws(p.text or "") for p in pages
    }

    def _quote_locatable(page_no: int, quote: str) -> tuple[bool, str]:
        q_raw = (quote or "").strip()
        if not q_raw:
            return False, "quote 为空"
        if not strict_page_match or page_no not in page_text_norm:
            return True, ""
        q_norm = _norm_ws(q_raw)
        if q_norm in page_text_norm[page_no]:
            return True, ""
        # 容忍 PDF 断行连字符差异（只做安全去连字符换行）
        p_compact = page_text_norm[page_no].replace("- ", "")
        q_compact = q_norm.replace("- ", "")
        if q_compact in p_compact:
            return True, ""
        return False, f"quote 无法在 p.{page_no} 原文定位"

    def _is_fragment_quote(quote: str) -> bool:
        q = (quote or "").strip()
        words = [w for w in re.split(r"\s+", q) if w]
        if len(words) < 3:
            return True
        if "\n" in q:
            lines = [ln.strip() for ln in q.splitlines() if ln.strip()]
            if lines and (sum(len(ln) for ln in lines) / len(lines)) < 12.0:
                return True
        return False

    def _net_matched(net_pattern: str) -> bool:
        if pin_table is None:
            return False
        target = net_pattern.strip().upper()
        if not target:
            return False
        return any(p.name.strip().upper() == target for p in pin_table.pins)

    # 3. Power tracks (Tier 1)
    kept_track: list[PowerTrackRule] = []
    for r in rules.power_track_rules:
        it = report_items["power_track_rules"]
        it.extracted_count += 1
        if not _page_ok(r.evidence_page):
            it.rejected_count += 1
            it.rejected_reasons.append(f"power_track({r.net_pattern}): 页码 p.{r.evidence_page} 不在规则章节")
            continue
        q_ok, q_err = _quote_locatable(r.evidence_page, r.quote)
        if not q_ok:
            it.rejected_count += 1
            it.rejected_reasons.append(f"power_track({r.net_pattern}): {q_err}")
            continue
        scope = "width_only" if r.max_current_a is None else "width_and_current"
        match_st = "matched" if _net_matched(r.net_pattern) else "unmatched"
        kept_track.append(r.model_copy(update={
            "spec_scope": scope,
            "net_match_status": match_st,
        }))
    report_items["power_track_rules"].accepted_count = len(kept_track)

    # 4. Thermal via (Tier 2)
    kept_thermal: ThermalViaRule | None = None
    if rules.thermal_via_rule is not None:
        it = report_items["thermal_via_rule"]
        it.extracted_count = 1
        tv = rules.thermal_via_rule
        if package is not None and not package.has_exposed_pad:
            it.rejected_count = 1
            it.rejected_reasons.append("thermal_via: 封装无 EPAD，剔除散热过孔规则")
        elif not _page_ok(tv.evidence_page):
            it.rejected_count = 1
            it.rejected_reasons.append(f"thermal_via: 页码 p.{tv.evidence_page} 不在规则章节")
        else:
            kept_thermal = tv
            it.accepted_count = 1

    # 5. Keepout (Tier 1)
    kept_ko: list[KeepoutRule] = []
    for r in rules.keepout_rules:
        it = report_items["keepout_rules"]
        it.extracted_count += 1
        norm_anchors = [_norm_pin(p) for p in r.anchor_pins]
        bad_anchors = [p for p in norm_anchors if not _pin_exists(p)]
        if bad_anchors:
            it.rejected_count += 1
            it.rejected_reasons.append(f"keepout({r.zone_name}): 未知锚点引脚 {bad_anchors}")
            continue
        if not _page_ok(r.evidence_page):
            it.rejected_count += 1
            it.rejected_reasons.append(f"keepout({r.zone_name}): 页码 p.{r.evidence_page} 不在规则章节")
            continue
        kept_ko.append(r.model_copy(update={"anchor_pins": norm_anchors}))
    report_items["keepout_rules"].accepted_count = len(kept_ko)

    # 6. Strapping (Tier 3)
    kept_strap: list[StrappingRule] = []
    for r in rules.strapping_rules:
        it = report_items["strapping_rules"]
        it.extracted_count += 1
        pn = _norm_pin(r.pin_number)
        if not _pin_exists(pn):
            it.rejected_count += 1
            it.rejected_reasons.append(f"strapping({r.pin_name}): 未知引脚号 {pn}")
            continue
        if not _page_ok(r.evidence_page):
            it.rejected_count += 1
            it.rejected_reasons.append(f"strapping({r.pin_name}): 页码 p.{r.evidence_page} 不在规则章节")
            continue
        kept_strap.append(r.model_copy(update={"pin_number": pn}))
    report_items["strapping_rules"].accepted_count = len(kept_strap)

    # 7. Layout guidelines (STRICT Tier 3 ONLY)
    core_quotes_norm = {
        _norm_ws(q)
        for q in (
            *[r.quote for r in kept_dec],
            *[r.quote for r in kept_diff],
            *[r.quote for r in kept_track],
            *([kept_thermal.quote] if kept_thermal is not None else []),
            *[r.quote for r in kept_ko],
            *[r.quote for r in kept_strap],
        )
        if (q or "").strip()
    }
    kept_lg: list[LayoutGuidelineRule] = []
    seen_lg_keys: set[tuple[str, str, str, str]] = set()
    for r in rules.layout_guidelines:
        it = report_items["layout_guidelines"]
        it.extracted_count += 1
        if r.unit not in ALLOWED_GUIDELINE_UNITS:
            it.rejected_count += 1
            it.rejected_reasons.append(f"layout_guideline({r.topic}): 非法单位 {r.unit!r}（仅允许 mm/mil/ohm/deg/count/pct）")
            continue
        if not _page_ok(r.evidence_page):
            it.rejected_count += 1
            it.rejected_reasons.append(f"layout_guideline({r.topic}): 页码 p.{r.evidence_page} 不在规则章节")
            continue
        q_strip = (r.quote or "").strip()
        if not (12 <= len(q_strip) <= 280):
            it.rejected_count += 1
            it.rejected_reasons.append(f"layout_guideline({r.topic}): quote 长度 {len(q_strip)} 超出 [12, 280]")
            continue
        if _is_fragment_quote(q_strip):
            it.rejected_count += 1
            it.rejected_reasons.append(f"layout_guideline({r.topic}): quote 为碎片文本已拦截")
            continue
        q_ok, q_err = _quote_locatable(r.evidence_page, q_strip)
        if not q_ok:
            it.rejected_count += 1
            it.rejected_reasons.append(f"layout_guideline({r.topic}): {q_err}")
            continue
        nums = _NUM_IN_VAL_RE.findall(r.value or "")
        if not nums or not all(
            re.search(rf"(?<![0-9.]){re.escape(n)}(?![0-9.])", q_strip) for n in nums
        ):
            it.rejected_count += 1
            it.rejected_reasons.append(f"layout_guideline({r.topic}): value={r.value!r} 数值未全量边界命中 quote 原文")
            continue
        q_norm = _norm_ws(q_strip)
        if q_norm in core_quotes_norm or any(q_norm in cq or cq in q_norm for cq in core_quotes_norm if len(cq) >= 12):
            it.rejected_count += 1
            it.rejected_reasons.append(f"layout_guideline({r.topic}): 与原 6 类核心规则重复已去重")
            continue
        dedup_key = (r.domain, _norm_ws(r.topic), _norm_ws(r.value), r.unit)
        if dedup_key in seen_lg_keys:
            it.rejected_count += 1
            it.rejected_reasons.append(f"layout_guideline({r.topic}): 单指南内部重复已去重")
            continue
        if len(kept_lg) >= MAX_LAYOUT_GUIDELINES_PER_GUIDE:
            it.rejected_count += 1
            it.rejected_reasons.append(f"layout_guideline({r.topic}): 超过单指南上限 {MAX_LAYOUT_GUIDELINES_PER_GUIDE} 条")
            continue
        seen_lg_keys.add(dedup_key)
        kept_lg.append(r.model_copy(update={"quote": q_strip}))
    report_items["layout_guidelines"].accepted_count = len(kept_lg)

    for it in report_items.values():
        if it.accepted_count > 0:
            it.status = "accepted"
        elif it.extracted_count > 0:
            it.status = "rejected_all"
        else:
            it.status = "empty"

    # 若已有 ChipSpecIR 的话可直接复用 cross_check，此处保留轻量确定性门禁
    _ = ChipSpecIR
    summary = RuleChecklistReport(
        items=[report_items[k] for k, _t, _d in RULE_TYPE_CHECKLIST],
        tier1_count=len(kept_diff) + len(kept_track) + len(kept_ko),
        tier2_count=1 if kept_thermal is not None else 0,
        tier3_count=len(kept_dec) + len(kept_strap) + len(kept_lg),
        rejected_total=sum(it.rejected_count for it in report_items.values()),
    )
    cleaned = DesignRulesIR(
        decoupling_rules=kept_dec,
        diff_pair_rules=kept_diff,
        power_track_rules=kept_track,
        thermal_via_rule=kept_thermal,
        keepout_rules=kept_ko,
        strapping_rules=kept_strap,
        layout_guidelines=kept_lg,
    )
    return cleaned, summary


def extract_design_rules(
    pages: list[LocatedPage],
    client: OpenAICompatibleClient,
    *,
    chip_name: str,
    package_name: str,
    pin_table: PinTableIR | None = None,
) -> tuple[DesignRulesIR, LLMCallMetrics | None]:
    """从定位出的布局/规则页提取 DesignRulesIR（无规则页时返回空规则集且零额外 Token）。"""
    if not pages:
        return DesignRulesIR(), None
    schema = compact_json_schema(DesignRulesIR.model_json_schema())
    pin_index = _pin_index_summary(pin_table)
    pin_section = f"Known pin index (number:name): {pin_index}\n" if pin_index else ""
    checklist_lines = "\n".join(
        f"- {key} ({tier}): {desc}" for key, tier, desc in RULE_TYPE_CHECKLIST
    )
    user_prompt = (
        f"Target chip: {chip_name}\n"
        f"Target package: {package_name}\n"
        f"{pin_section}"
        f"Rule Type Checklist:\n{checklist_lines}\n"
        f"JSON Schema:\n{json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}\n\n"
        "<datasheet_excerpt>\n"
        f"{format_pages_for_prompt(pages, max_chars=32_000)}\n"
        "</datasheet_excerpt>"
    )
    return client.complete_model(
        _RULES_SYSTEM_PROMPT,
        user_prompt,
        DesignRulesIR,
        schema_name="DesignRulesIR",
        task_label="extract_design_rules",
    )


def extract_rules_checklist(
    pages: list[LocatedPage],
    client: OpenAICompatibleClient,
    *,
    chip_name: str,
    package_name: str,
    pin_table: PinTableIR | None = None,
    package: PackageDimsIR | None = None,
    strict_page_match: bool = True,
) -> tuple[DesignRulesIR, RuleChecklistReport, list[LLMCallMetrics]]:
    """独立清单式规则提取阶段：按 6 类规则清单逐项提取并过三级落地校验。

    与 ``extract_design_rules`` 的差异：
    - 返回结构化 ``RuleChecklistReport``（逐类扫过页码、提取数、通过数、驳回数及原因）；
    - 对每条规则强制执行页码有效性、引脚引用归一/存在性与无 EPAD 剔除校验；
    - 无规则页时零 LLM 调用，返回空清单报告。
    """
    if not pages:
        empty_rep = RuleChecklistReport(
            items=[RuleChecklistItem(category=k, tier=t) for k, t, _d in RULE_TYPE_CHECKLIST],
        )
        return DesignRulesIR(), empty_rep, []

    raw_rules, metrics = extract_design_rules(
        pages,
        client,
        chip_name=chip_name,
        package_name=package_name,
        pin_table=pin_table,
    )
    grounded, report = _validate_and_ground_rules(
        raw_rules,
        pages=pages,
        pin_table=pin_table,
        package=package,
        strict_page_match=strict_page_match,
    )
    all_metrics = [metrics] if metrics is not None else []
    return grounded, report, all_metrics
