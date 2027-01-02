"""配套设计指南 PDF 挂载、来源哈希溯源、冲突检测、无覆盖合并与通道差异比对模块。

核心不变量：
1. 每条提取自设计指南或主手册的规则均携带：``source_file``（文件名）、
   ``evidence_page``（页码）、``quote_sha256``（规范化原文片段 SHA-256）、``source_kind``。
2. 指南规则与主手册规则发生数值/约束冲突时，**严禁静默覆盖**——保留主手册规则，
   按索引跳过冲突项（绝不连带丢弃同类别其他规则），并输出 ``RuleConflictRecord``
   （含精确 ``rule_index`` 与规则载荷）供校验器产出 L2 ``REVIEW_REQUIRED``（Exit 3 黄屏）
   与 ``--resolve`` 精确回写。
3. 指南 PDF 文件执行 ``%PDF-`` 魔数预检，SHA-256（64 位小写 hex）进入审计链。
4. 通道 B 单边差异产出独立 ``conflict_kind="channel_diff"`` → ``V3_RULE_CHANNEL_DIFF``。
"""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path

from pinseal.ingest.pdf_locator import LocatedDatasheet, LocatedPage, assert_pdf_magic
from pinseal.ingest.vector_render import compute_file_sha256
from pinseal.models import (
    ConflictKind,
    DesignGuideRecord,
    DesignRulesIR,
    RuleConflictRecord,
    RuleSourceKind,
)

_NUM_TOL = 1e-3
MAX_LAYOUT_GUIDELINES_PER_GUIDE = 12


def compute_quote_sha256(quote: str) -> str | None:
    """对规范化后的原文片段计算 SHA-256（64 位小写 hex）；空 quote 返回 None 不生成伪哈希。"""
    norm = re.sub(r"\s+", " ", (quote or "").strip())
    if not norm:
        return None
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def build_design_guide_record(
    pdf_path: Path,
    located: LocatedDatasheet,
) -> DesignGuideRecord:
    """校验 `%PDF-` 魔数后构造设计指南审计记录（含 64 位 SHA-256 与文件大小）。"""
    p = Path(pdf_path)
    assert_pdf_magic(p)
    return DesignGuideRecord(
        filename=p.name,
        path=str(p.resolve()).replace("\\", "/"),
        sha256=compute_file_sha256(p),
        size_bytes=p.stat().st_size,
        total_pages=located.total_pages,
        located_pages=[pg.page_number for pg in located.rule_pages],
    )


def tag_rules_provenance(
    rules: DesignRulesIR,
    *,
    source_file: str,
    source_kind: RuleSourceKind,
    pages: list[LocatedPage] | None = None,
) -> DesignRulesIR:
    """为规则集中每条规则补齐来源文件名、来源类型与原文片段 SHA-256。"""
    del pages
    clean_name = Path(source_file).name if source_file else ""

    def _updates(quote: str) -> dict:
        return {
            "source_file": clean_name or None,
            "source_kind": source_kind,
            "quote_sha256": compute_quote_sha256(quote),
        }

    return DesignRulesIR(
        decoupling_rules=[
            r.model_copy(update=_updates(r.quote)) for r in rules.decoupling_rules
        ],
        diff_pair_rules=[
            r.model_copy(update=_updates(r.quote)) for r in rules.diff_pair_rules
        ],
        power_track_rules=[
            r.model_copy(update=_updates(r.quote)) for r in rules.power_track_rules
        ],
        thermal_via_rule=(
            rules.thermal_via_rule.model_copy(update=_updates(rules.thermal_via_rule.quote))
            if rules.thermal_via_rule is not None
            else None
        ),
        keepout_rules=[
            r.model_copy(update=_updates(r.quote)) for r in rules.keepout_rules
        ],
        strapping_rules=[
            r.model_copy(update=_updates(r.quote)) for r in rules.strapping_rules
        ],
        layout_guidelines=[
            r.model_copy(update=_updates(r.quote)) for r in rules.layout_guidelines
        ],
    )


def _norm_key(val: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (val or "").lower())


def _num_differs(a: float | None, b: float | None) -> bool:
    if a is None and b is None:
        return False
    if a is None or b is None:
        return True
    return not math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=_NUM_TOL)


def _fmt_src(source_file: str | None, page: int, fallback: str) -> str:
    fn = (source_file or fallback or "unknown").strip()
    return f"{fn}#p.{page}"


def _fmt_current(val: float | None) -> str:
    return "width_only" if val is None else f"I={val:g}A"


def _pull_polarity(state: str) -> str:
    low = (state or "").lower()
    if "pull-up" in low or "pull up" in low or "high" in low:
        return "up"
    if "pull-down" in low or "pull down" in low or "low" in low:
        return "down"
    return ""


def _detect_rule_conflicts_with_indices(
    main_rules: DesignRulesIR,
    guide_rules: DesignRulesIR,
    *,
    main_source_file: str = "datasheet.pdf",
    guide_source_file: str = "design_guide.pdf",
    conflict_kind: ConflictKind = "source_conflict",
) -> tuple[list[RuleConflictRecord], dict[str, set[int]]]:
    """检测规则冲突并返回 `(冲突记录列表, 各类别中应按索引跳过的指南规则下标集合)`。"""
    conflicts: list[RuleConflictRecord] = []
    skip_indices: dict[str, set[int]] = {
        "decoupling_rules": set(),
        "diff_pair_rules": set(),
        "power_track_rules": set(),
        "thermal_via_rule": set(),
        "keepout_rules": set(),
        "strapping_rules": set(),
    }

    # 1. Decoupling rules (Tier 3)
    for g_idx, gr in enumerate(guide_rules.decoupling_rules):
        g_pins = set(gr.target_pins)
        g_cap = _norm_key(gr.cap_value)
        for m_idx, mr in enumerate(main_rules.decoupling_rules):
            if (
                (g_pins & set(mr.target_pins))
                and _norm_key(mr.cap_value) == g_cap
                and _num_differs(mr.max_distance_mm, gr.max_distance_mm)
            ):
                skip_indices["decoupling_rules"].add(g_idx)
                conflicts.append(RuleConflictRecord(
                    category="decoupling_rules",
                    subject=f"DECOUPLING:{gr.cap_value}",
                    conflict_kind=conflict_kind,
                    main_source=_fmt_src(mr.source_file, mr.evidence_page, main_source_file),
                    main_value=f"{mr.cap_value} <= {mr.max_distance_mm:g}mm",
                    guide_source=_fmt_src(gr.source_file, gr.evidence_page, guide_source_file),
                    guide_value=f"{gr.cap_value} <= {gr.max_distance_mm:g}mm",
                    main_quote_sha256=mr.quote_sha256 or compute_quote_sha256(mr.quote) or "",
                    guide_quote_sha256=gr.quote_sha256 or compute_quote_sha256(gr.quote) or "",
                    evidence_page=gr.evidence_page,
                    rule_index=m_idx,
                    main_rule_payload=mr.model_dump(mode="json"),
                    guide_rule_payload=gr.model_dump(mode="json"),
                ))
                break

    # 2. Differential pairs (Tier 1)
    for g_idx, gr in enumerate(guide_rules.diff_pair_rules):
        g_pair = frozenset((gr.pos_pin.strip(), gr.neg_pin.strip()))
        g_name = _norm_key(gr.pair_name)
        for m_idx, mr in enumerate(main_rules.diff_pair_rules):
            m_pair = frozenset((mr.pos_pin.strip(), mr.neg_pin.strip()))
            if g_pair == m_pair or (g_name and g_name == _norm_key(mr.pair_name)):
                diff_fields = (
                    _num_differs(mr.impedance_ohm, gr.impedance_ohm)
                    or _num_differs(mr.trace_width_mm, gr.trace_width_mm)
                    or _num_differs(mr.spacing_mm, gr.spacing_mm)
                    or _num_differs(mr.max_skew_mm, gr.max_skew_mm)
                )
                if diff_fields:
                    skip_indices["diff_pair_rules"].add(g_idx)
                    conflicts.append(RuleConflictRecord(
                        category="diff_pair_rules",
                        subject=f"DIFF:{gr.pair_name}",
                        conflict_kind=conflict_kind,
                        main_source=_fmt_src(mr.source_file, mr.evidence_page, main_source_file),
                        main_value=(
                            f"Z={mr.impedance_ohm:g}Ω W={mr.trace_width_mm:g}mm "
                            f"S={mr.spacing_mm:g}mm skew<={mr.max_skew_mm:g}mm"
                        ),
                        guide_source=_fmt_src(gr.source_file, gr.evidence_page, guide_source_file),
                        guide_value=(
                            f"Z={gr.impedance_ohm:g}Ω W={gr.trace_width_mm:g}mm "
                            f"S={gr.spacing_mm:g}mm skew<={gr.max_skew_mm:g}mm"
                        ),
                        main_quote_sha256=mr.quote_sha256 or compute_quote_sha256(mr.quote),
                        guide_quote_sha256=gr.quote_sha256 or compute_quote_sha256(gr.quote),
                        evidence_page=gr.evidence_page,
                        rule_index=m_idx,
                        main_rule_payload=mr.model_dump(mode="json"),
                        guide_rule_payload=gr.model_dump(mode="json"),
                    ))
                    break

    # 3. Power track rules (Tier 1)
    for g_idx, gr in enumerate(guide_rules.power_track_rules):
        g_net = _norm_key(gr.net_pattern)
        for m_idx, mr in enumerate(main_rules.power_track_rules):
            if g_net and g_net == _norm_key(mr.net_pattern):
                diff_fields = (
                    _num_differs(mr.min_width_mm, gr.min_width_mm)
                    or _num_differs(mr.default_width_mm, gr.default_width_mm)
                    or _num_differs(mr.max_current_a, gr.max_current_a)
                )
                if diff_fields:
                    skip_indices["power_track_rules"].add(g_idx)
                    conflicts.append(RuleConflictRecord(
                        category="power_track_rules",
                        subject=f"TRACK:{gr.net_pattern}",
                        conflict_kind=conflict_kind,
                        main_source=_fmt_src(mr.source_file, mr.evidence_page, main_source_file),
                        main_value=(
                            f"min={mr.min_width_mm:g}mm def={mr.default_width_mm:g}mm "
                            f"{_fmt_current(mr.max_current_a)}"
                        ),
                        guide_source=_fmt_src(gr.source_file, gr.evidence_page, guide_source_file),
                        guide_value=(
                            f"min={gr.min_width_mm:g}mm def={gr.default_width_mm:g}mm "
                            f"{_fmt_current(gr.max_current_a)}"
                        ),
                        main_quote_sha256=mr.quote_sha256 or compute_quote_sha256(mr.quote),
                        guide_quote_sha256=gr.quote_sha256 or compute_quote_sha256(gr.quote),
                        evidence_page=gr.evidence_page,
                        rule_index=m_idx,
                        main_rule_payload=mr.model_dump(mode="json"),
                        guide_rule_payload=gr.model_dump(mode="json"),
                    ))
                    break

    # 4. Thermal via rule (Tier 2)
    if main_rules.thermal_via_rule is not None and guide_rules.thermal_via_rule is not None:
        mt = main_rules.thermal_via_rule
        gt = guide_rules.thermal_via_rule
        if (
            _num_differs(mt.drill_mm, gt.drill_mm)
            or _num_differs(mt.pad_mm, gt.pad_mm)
            or _num_differs(mt.pitch_mm, gt.pitch_mm)
            or _norm_key(mt.target_net) != _norm_key(gt.target_net)
        ):
            skip_indices["thermal_via_rule"].add(0)
            conflicts.append(RuleConflictRecord(
                category="thermal_via_rule",
                subject="THERMAL_VIA",
                conflict_kind=conflict_kind,
                main_source=_fmt_src(mt.source_file, mt.evidence_page, main_source_file),
                main_value=(
                    f"drill={mt.drill_mm:g}mm pad={mt.pad_mm:g}mm "
                    f"pitch={mt.pitch_mm:g}mm net={mt.target_net}"
                ),
                guide_source=_fmt_src(gt.source_file, gt.evidence_page, guide_source_file),
                guide_value=(
                    f"drill={gt.drill_mm:g}mm pad={gt.pad_mm:g}mm "
                    f"pitch={gt.pitch_mm:g}mm net={gt.target_net}"
                ),
                main_quote_sha256=mt.quote_sha256 or compute_quote_sha256(mt.quote) or "",
                guide_quote_sha256=gt.quote_sha256 or compute_quote_sha256(gt.quote) or "",
                evidence_page=gt.evidence_page,
                rule_index=0,
                main_rule_payload=mt.model_dump(mode="json"),
                guide_rule_payload=gt.model_dump(mode="json"),
            ))

    # 5. Keepout rules (Tier 1)
    for g_idx, gr in enumerate(guide_rules.keepout_rules):
        g_zone = _norm_key(gr.zone_name)
        g_anchors = set(gr.anchor_pins)
        for m_idx, mr in enumerate(main_rules.keepout_rules):
            same_target = (g_zone and g_zone == _norm_key(mr.zone_name)) or bool(
                g_anchors and (g_anchors & set(mr.anchor_pins))
            )
            if same_target and (
                _num_differs(mr.clearance_mm, gr.clearance_mm)
                or set(mr.prohibit_types) != set(gr.prohibit_types)
            ):
                skip_indices["keepout_rules"].add(g_idx)
                conflicts.append(RuleConflictRecord(
                    category="keepout_rules",
                    subject=f"KEEPOUT:{gr.zone_name}",
                    conflict_kind=conflict_kind,
                    main_source=_fmt_src(mr.source_file, mr.evidence_page, main_source_file),
                    main_value=f"clearance={mr.clearance_mm:g}mm {','.join(mr.prohibit_types)}",
                    guide_source=_fmt_src(gr.source_file, gr.evidence_page, guide_source_file),
                    guide_value=f"clearance={gr.clearance_mm:g}mm {','.join(gr.prohibit_types)}",
                    main_quote_sha256=mr.quote_sha256 or compute_quote_sha256(mr.quote) or "",
                    guide_quote_sha256=gr.quote_sha256 or compute_quote_sha256(gr.quote) or "",
                    evidence_page=gr.evidence_page,
                    rule_index=m_idx,
                    main_rule_payload=mr.model_dump(mode="json"),
                    guide_rule_payload=gr.model_dump(mode="json"),
                ))
                break

    # 6. Strapping rules (Tier 3)
    for g_idx, gr in enumerate(guide_rules.strapping_rules):
        for m_idx, mr in enumerate(main_rules.strapping_rules):
            if mr.pin_number.strip() == gr.pin_number.strip():
                mp = _pull_polarity(mr.default_state)
                gp = _pull_polarity(gr.default_state)
                if _num_differs(mr.pull_resistor_ohm, gr.pull_resistor_ohm) or (
                    mp and gp and mp != gp
                ):
                    skip_indices["strapping_rules"].add(g_idx)
                    conflicts.append(RuleConflictRecord(
                        category="strapping_rules",
                        subject=f"STRAP:{gr.pin_name}#{gr.pin_number}",
                        conflict_kind=conflict_kind,
                        main_source=_fmt_src(mr.source_file, mr.evidence_page, main_source_file),
                        main_value=f"{mr.default_state} ({mr.pull_resistor_ohm:g}Ω)",
                        guide_source=_fmt_src(gr.source_file, gr.evidence_page, guide_source_file),
                        guide_value=f"{gr.default_state} ({gr.pull_resistor_ohm:g}Ω)",
                        main_quote_sha256=mr.quote_sha256 or compute_quote_sha256(mr.quote),
                        guide_quote_sha256=gr.quote_sha256 or compute_quote_sha256(gr.quote),
                        evidence_page=gr.evidence_page,
                        rule_index=m_idx,
                        main_rule_payload=mr.model_dump(mode="json"),
                        guide_rule_payload=gr.model_dump(mode="json"),
                    ))
                    break

    return conflicts, skip_indices


def detect_rule_conflicts(
    main_rules: DesignRulesIR,
    guide_rules: DesignRulesIR,
    *,
    main_source_file: str = "datasheet.pdf",
    guide_source_file: str = "design_guide.pdf",
) -> list[RuleConflictRecord]:
    """检测主手册与设计指南之间的规则数值/约束冲突（确定性，不静默覆盖）。"""
    conflicts, _skip = _detect_rule_conflicts_with_indices(
        main_rules,
        guide_rules,
        main_source_file=main_source_file,
        guide_source_file=guide_source_file,
        conflict_kind="source_conflict",
    )
    return conflicts


def detect_channel_rule_diffs(
    rules_a: DesignRulesIR,
    rules_b: DesignRulesIR,
    *,
    source_file: str = "design_guide.pdf",
) -> list[RuleConflictRecord]:
    """检测双通道（Channel A vs Channel B）规则差异（含数值冲突与单边差异）。"""
    conflicts, _skip = _detect_rule_conflicts_with_indices(
        rules_a,
        rules_b,
        main_source_file=source_file,
        guide_source_file=f"{source_file}:channel_b",
        conflict_kind="channel_diff",
    )
    # 补充单边差异检查（通道 B 独有或通道 A 独有条目；填充 rule_index 与 payload 供 --resolve 真删/回写）
    def _one_sided(
        cat: str,
        subj: str,
        side_a: str,
        side_b: str,
        page: int,
        qhash_a: str,
        qhash_b: str,
        *,
        rule_index: int | None = None,
        main_payload: dict | None = None,
        guide_payload: dict | None = None,
    ) -> None:
        conflicts.append(RuleConflictRecord(
            category=cat,
            subject=subj,
            conflict_kind="channel_diff",
            main_source=f"{source_file}#p.{page}" if side_a != "<absent>" else f"{source_file}:channel_a",
            main_value=side_a,
            guide_source=f"{source_file}:channel_b#p.{page}" if side_b != "<absent>" else f"{source_file}:channel_b",
            guide_value=side_b,
            main_quote_sha256=qhash_a,
            guide_quote_sha256=qhash_b,
            evidence_page=max(1, page),
            rule_index=rule_index,
            main_rule_payload=main_payload,
            guide_rule_payload=guide_payload,
        ))

    seen_a_nets = {_norm_key(r.net_pattern) for r in rules_a.power_track_rules}
    seen_b_nets = {_norm_key(r.net_pattern) for r in rules_b.power_track_rules}
    for r in rules_b.power_track_rules:
        if _norm_key(r.net_pattern) not in seen_a_nets:
            _one_sided(
                "power_track_rules",
                f"TRACK:{r.net_pattern}",
                "<absent>",
                f"min={r.min_width_mm:g}mm def={r.default_width_mm:g}mm {_fmt_current(r.max_current_a)}",
                r.evidence_page,
                "",
                r.quote_sha256 or compute_quote_sha256(r.quote) or "",
                guide_payload=r.model_dump(mode="json"),
            )
    for idx_a, r in enumerate(rules_a.power_track_rules):
        if _norm_key(r.net_pattern) not in seen_b_nets:
            _one_sided(
                "power_track_rules",
                f"TRACK:{r.net_pattern}",
                f"min={r.min_width_mm:g}mm def={r.default_width_mm:g}mm {_fmt_current(r.max_current_a)}",
                "<absent>",
                r.evidence_page,
                r.quote_sha256 or compute_quote_sha256(r.quote) or "",
                "",
                rule_index=idx_a,
                main_payload=r.model_dump(mode="json"),
            )

    seen_a_strap = {r.pin_number.strip() for r in rules_a.strapping_rules}
    seen_b_strap = {r.pin_number.strip() for r in rules_b.strapping_rules}
    for r in rules_b.strapping_rules:
        if r.pin_number.strip() not in seen_a_strap:
            _one_sided(
                "strapping_rules",
                f"STRAP:{r.pin_name}#{r.pin_number}",
                "<absent>",
                f"{r.default_state} ({r.pull_resistor_ohm:g}Ω)",
                r.evidence_page,
                "",
                r.quote_sha256 or compute_quote_sha256(r.quote) or "",
                guide_payload=r.model_dump(mode="json"),
            )
    for idx_a, r in enumerate(rules_a.strapping_rules):
        if r.pin_number.strip() not in seen_b_strap:
            _one_sided(
                "strapping_rules",
                f"STRAP:{r.pin_name}#{r.pin_number}",
                f"{r.default_state} ({r.pull_resistor_ohm:g}Ω)",
                "<absent>",
                r.evidence_page,
                r.quote_sha256 or compute_quote_sha256(r.quote) or "",
                "",
                rule_index=idx_a,
                main_payload=r.model_dump(mode="json"),
            )
    return conflicts


def merge_rules_no_overwrite(
    main_rules: DesignRulesIR,
    guide_rules: DesignRulesIR,
    *,
    main_source_file: str = "datasheet.pdf",
    guide_source_file: str = "design_guide.pdf",
) -> tuple[DesignRulesIR, list[RuleConflictRecord]]:
    """合并主手册与设计指南规则：按索引跳过冲突项，绝不静默覆盖或连带丢弃同类别兄弟规则。"""
    conflicts, skip_indices = _detect_rule_conflicts_with_indices(
        main_rules,
        guide_rules,
        main_source_file=main_source_file,
        guide_source_file=guide_source_file,
        conflict_kind="source_conflict",
    )

    dec_out = list(main_rules.decoupling_rules)
    for g_idx, gr in enumerate(guide_rules.decoupling_rules):
        if g_idx in skip_indices["decoupling_rules"]:
            continue
        dup = any(
            set(mr.target_pins) == set(gr.target_pins)
            and _norm_key(mr.cap_value) == _norm_key(gr.cap_value)
            and not _num_differs(mr.max_distance_mm, gr.max_distance_mm)
            for mr in dec_out
        )
        if not dup:
            dec_out.append(gr)

    diff_out = list(main_rules.diff_pair_rules)
    for g_idx, gr in enumerate(guide_rules.diff_pair_rules):
        if g_idx in skip_indices["diff_pair_rules"]:
            continue
        g_pair = frozenset((gr.pos_pin.strip(), gr.neg_pin.strip()))
        dup = any(
            frozenset((mr.pos_pin.strip(), mr.neg_pin.strip())) == g_pair
            and not _num_differs(mr.impedance_ohm, gr.impedance_ohm)
            and not _num_differs(mr.trace_width_mm, gr.trace_width_mm)
            and not _num_differs(mr.spacing_mm, gr.spacing_mm)
            for mr in diff_out
        )
        if not dup:
            diff_out.append(gr)

    track_out = list(main_rules.power_track_rules)
    for g_idx, gr in enumerate(guide_rules.power_track_rules):
        if g_idx in skip_indices["power_track_rules"]:
            continue
        dup = any(
            _norm_key(mr.net_pattern) == _norm_key(gr.net_pattern)
            and not _num_differs(mr.min_width_mm, gr.min_width_mm)
            and not _num_differs(mr.default_width_mm, gr.default_width_mm)
            and not _num_differs(mr.max_current_a, gr.max_current_a)
            for mr in track_out
        )
        if not dup:
            track_out.append(gr)

    thermal_out = main_rules.thermal_via_rule
    if thermal_out is None and guide_rules.thermal_via_rule is not None:
        thermal_out = guide_rules.thermal_via_rule

    ko_out = list(main_rules.keepout_rules)
    for g_idx, gr in enumerate(guide_rules.keepout_rules):
        if g_idx in skip_indices["keepout_rules"]:
            continue
        dup = any(
            _norm_key(mr.zone_name) == _norm_key(gr.zone_name)
            and not _num_differs(mr.clearance_mm, gr.clearance_mm)
            and set(mr.prohibit_types) == set(gr.prohibit_types)
            for mr in ko_out
        )
        if not dup:
            ko_out.append(gr)

    strap_out = list(main_rules.strapping_rules)
    for g_idx, gr in enumerate(guide_rules.strapping_rules):
        if g_idx in skip_indices["strapping_rules"]:
            continue
        dup = any(
            mr.pin_number.strip() == gr.pin_number.strip()
            and not _num_differs(mr.pull_resistor_ohm, gr.pull_resistor_ohm)
            for mr in strap_out
        )
        if not dup:
            strap_out.append(gr)

    lg_out = list(main_rules.layout_guidelines)
    for gr in guide_rules.layout_guidelines:
        dup = any(
            mr.domain == gr.domain
            and _norm_key(mr.topic) == _norm_key(gr.topic)
            and _norm_key(mr.value) == _norm_key(gr.value)
            and mr.unit == gr.unit
            for mr in lg_out
        )
        if not dup:
            lg_out.append(gr)

    merged = DesignRulesIR(
        decoupling_rules=dec_out,
        diff_pair_rules=diff_out,
        power_track_rules=track_out,
        thermal_via_rule=thermal_out,
        keepout_rules=ko_out,
        strapping_rules=strap_out,
        layout_guidelines=lg_out,
    )
    return merged, conflicts
