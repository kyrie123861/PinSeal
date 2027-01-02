"""规则注入器（Phase 3）：DesignRulesIR → `.epcb2` RULE / RULE_SELECTOR / NET / REGION 行。

规则诚实三档（方案 2.2 第 7 条，绝不虚标）：
- **Tier 1**（原生 DRC 硬执行）：``DIFFER_ENTAIL`` 差分对、``TRACK`` 电源线宽、
  ``REGION PROHIBIT`` 禁布区 —— 本模块直写 `.epcb2`；
- **Tier 2**（物理几何实体）：Layer 7 分块钢网 ``FILL`` 与 ``VIA`` 阵 —— emitter_footprint 落盘；
- **Tier 3**（元属性 + verify 补充审计）：去耦距离 / Strapping —— DEVICE 扩展属性 +
  原理图伴生 ATTR 注释 + ``rules_manifest.json``。

单位红线：盘上 ``TRuleContext`` 数值 = **1 unit = 1 mil**（``unit: "mil"``，严禁再除以 10，
PROJECT_STATE 3.2 强模型真机 DRC 终审口径）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from pinseal.eda.emitter_device import tier3_attributes_from
from pinseal.eda.record_writer import RecordStreamWriter, rule_template_row
from pinseal.eda.units import mm_to_mil, new_hex16, round_mil
from pinseal.models import ChipSpecIR, DesignRulesIR

# RULE_TEMPLATE 名称（2L 为 Phase 0.5 真机验证值；4L/6L 未真机验证，真机门禁一律用 2L）
DEFAULT_RULE_TEMPLATE_BY_LAYERS: dict[int, str] = {
    2: "JLCPCB Capability(Two Layers Board)",
    4: "JLCPCB Capability(Four Layers Board)",
    6: "JLCPCB Capability(Six Layers Board)",
}

REGION_LINE_WIDTH_MIL = 2  # REGION.width 必须严格 > 0，否则解码端静默丢弃（真机红线）


@dataclass
class NetSpec:
    """NET 行规格（差分网络带 differentialName / 极性）。"""

    name: str
    differential_name: str | None = None
    is_positive: bool | None = None


@dataclass
class RuleInjectResult:
    """注入统计（rules_manifest.json 与真机规则读回断言的数据源）。"""

    rule_template_name: str = ""
    track_rules: list[dict] = field(default_factory=list)
    diff_rules: list[dict] = field(default_factory=list)
    regions: list[dict] = field(default_factory=list)
    nets: list[NetSpec] = field(default_factory=list)
    tier3_attributes: dict[str, str] = field(default_factory=dict)


def _sanitize_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.\-]", "_", name)


def net_for_pin(chip: ChipSpecIR, pin_number: str) -> str:
    """引脚编号 → 网络名（取 PinSpec.name）；引脚不存在即抛错（fail loud，绝不静默）。"""
    for pin in chip.pin_table.pins:
        if pin.number == pin_number:
            return pin.name or f"PIN_{pin_number}"
    raise ValueError(f"差分对/规则引用的引脚 {pin_number} 不在 {chip.part_number} 引脚表中")


def resolve_pad_nets(
    chip: ChipSpecIR,
    rules: DesignRulesIR | None = None,
) -> dict[str, str]:
    """纯函数：按 ChipSpecIR + DesignRulesIR 映射焊盘号 → 网络名（差分对引脚 + EPAD）。

    EPAD 网络优先取 ``thermal_via_rule.target_net``（保证过孔与 EPAD 同网，防同封装间距误报），
    否则回落到 EPAD 引脚名称。供 ``project_builder`` 在发封装前一次性调用，避免空跑注入器。
    """
    active_rules = rules if rules is not None else chip.rules
    net_by_pad: dict[str, str] = {}
    for rule in active_rules.diff_pair_rules:
        net_by_pad[rule.pos_pin] = net_for_pin(chip, rule.pos_pin)
        net_by_pad[rule.neg_pin] = net_for_pin(chip, rule.neg_pin)
    epad_number = chip.package.epad_pin_number
    if epad_number:
        thermal = active_rules.thermal_via_rule
        if thermal is not None:
            net_by_pad[epad_number] = thermal.target_net
        else:
            for pin in chip.pin_table.pins:
                if pin.number == epad_number:
                    net_by_pad[epad_number] = pin.name or f"PIN_{epad_number}"
                    break
    return net_by_pad


def inject_pcb_rules(
    w: RecordStreamWriter,
    rules: DesignRulesIR,
    *,
    chip: ChipSpecIR,
    board_layers: int = 2,
    rule_template_name: str | None = None,
    keepout_centers_mil: Sequence[tuple[float, float]] | None = None,
    extra_nets: Iterable[str] | None = None,
) -> RuleInjectResult:
    """向 PCB 主文档写入 RULE_TEMPLATE + Tier 1 规则 + 去重后的 RULE_SELECTOR / NET + REGION。"""
    template = rule_template_name or DEFAULT_RULE_TEMPLATE_BY_LAYERS.get(
        board_layers, DEFAULT_RULE_TEMPLATE_BY_LAYERS[2])
    rule_template_row(w, template)
    result = RuleInjectResult(rule_template_name=template,
                              tier3_attributes=tier3_attributes_from(rules))

    used_rule_ids: set[tuple[str, str]] = set()

    def _unique_rule_name(kind: str, base: str) -> str:
        candidate = base
        suffix = 2
        while (kind, candidate) in used_rule_ids:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used_rule_ids.add((kind, candidate))
        return candidate

    selectors: dict[tuple[str, str], dict] = {}

    def _register_selector(
        sel_type: str, sel_target: str, rule_kind: str, rule_name: str,
        *, parent: str | None = None,
    ) -> None:
        key = (sel_type, sel_target)
        entry = selectors.get(key)
        if entry is None:
            entry = {
                "order": len(selectors) + 1,
                "ruleKeyValue": {rule_kind: rule_name},
                "parent": parent,
            }
            selectors[key] = entry
        else:
            entry["ruleKeyValue"][rule_kind] = rule_name
            if parent is not None:
                entry["parent"] = parent

    # --- Tier 1: 电源线宽 TRACK（1 unit = 1 mil）---
    for rule in rules.power_track_rules:
        name = _unique_rule_name("TRACK", _sanitize_name(f"{rule.net_pattern}_TRACK"))
        min_mil = round_mil(mm_to_mil(rule.min_width_mm))
        def_mil = round_mil(mm_to_mil(rule.default_width_mm))
        # 手册未提取最大线宽时上限跟随默认值（manifest 诚实记录，Phase 4 可补 max）
        w.row("RULE", {
            "ruleState": "NORMAL",
            "ruleContext": {"unit": "mil", "track": {"isOpen": True, "content": [
                {"layerId": 1, "stroMin": min_mil, "stroDef": def_mil,
                 "stroMax": def_mil},
            ]}},
        }, row_id=["RULE", "TRACK", name])
        _register_selector("NET", rule.net_pattern, "TRACK", name)
        target_net = rule.net_pattern.strip().upper()
        net_matched = bool(target_net) and any(
            p.name.strip().upper() == target_net for p in chip.pin_table.pins
        )
        scope = rule.spec_scope or ("width_only" if rule.max_current_a is None else "width_and_current")
        match_status = rule.net_match_status or ("matched" if net_matched else "unmatched")
        result.track_rules.append({
            "name": name, "net": rule.net_pattern, "min_mil": min_mil,
            "def_mil": def_mil, "max_mil": def_mil,
            "max_current_a": rule.max_current_a,
            "spec_scope": scope,
            "net_match_status": match_status,
            "evidence_page": rule.evidence_page, "quote": rule.quote,
            **({"source_file": rule.source_file} if rule.source_file else {}),
            **({"source_kind": rule.source_kind} if rule.source_kind else {}),
            **({"quote_sha256": rule.quote_sha256} if rule.quote_sha256 else {})})

    # --- Tier 1: 差分对 DIFFER_ENTAIL（拼写必须准确）---
    for rule in rules.diff_pair_rules:
        pos_net = net_for_pin(chip, rule.pos_pin)
        neg_net = net_for_pin(chip, rule.neg_pin)
        name = _unique_rule_name("DIFFER_ENTAIL", _sanitize_name(rule.pair_name))
        width_mil = round_mil(mm_to_mil(rule.trace_width_mm))
        spacing_mil = round_mil(mm_to_mil(rule.spacing_mm))
        skew_mil = round_mil(mm_to_mil(rule.max_skew_mm))
        w.row("RULE", {
            "ruleState": "NORMAL",
            "ruleContext": {
                "unit": "mil",
                "stroWidth": {"isOpen": True, "content": [
                    {"layerId": 1, "stroMin": width_mil, "stroDef": width_mil,
                     "stroMax": width_mil}]},
                "spacing": {"isOpen": True, "content": [
                    {"layerId": 1, "spacMin": spacing_mil, "spacDef": spacing_mil}]},
                "differPairLenTolerMax": skew_mil,
                "toleranceUnit": "mil",
            },
        }, row_id=["RULE", "DIFFER_ENTAIL", name])
        _register_selector("DIFF_PAIR", name, "DIFFER_ENTAIL", name, parent=name)
        result.diff_rules.append({
            "name": name, "pair": rule.pair_name, "width_mil": width_mil,
            "spacing_mil": spacing_mil, "tolerance_mil": skew_mil,
            "impedance_ohm": rule.impedance_ohm,
            "pos_net": pos_net, "neg_net": neg_net,
            "pos_pin": rule.pos_pin, "neg_pin": rule.neg_pin,
            "evidence_page": rule.evidence_page, "quote": rule.quote,
            **({"source_file": rule.source_file} if rule.source_file else {}),
            **({"source_kind": rule.source_kind} if rule.source_kind else {}),
            **({"quote_sha256": rule.quote_sha256} if rule.quote_sha256 else {})})

    # --- RULE_SELECTOR（按 selector 键去重并合并 ruleKeyValue，防止 DUPLICATE_ID）---
    # JLCEDA Pro 4.1.148+ 严格 SCHEMA_TYPE：TRuleSelectorWire.parent 声明为非必需数组，
    # 传裸字符串会报 SCHEMA_TYPE；官方明确说明历史 535 条 PCB 选择器均省略 parent，故不写该可选键。
    for (sel_type, sel_target), entry in selectors.items():
        body: dict = {
            "ruleOrder": entry["order"],
            "ruleKeyValue": entry["ruleKeyValue"],
            "copperValue": {},
            "innerPlaneValue": {},
        }
        w.row("RULE_SELECTOR", body, row_id=["RULE_SELECTOR", [sel_type, sel_target]])

    # --- NET（空名网络必存在；按名去重且优先保留差分极性标记）---
    nets_by_name: dict[str, NetSpec] = {"": NetSpec("")}

    def _register_net(spec: NetSpec) -> None:
        existing = nets_by_name.get(spec.name)
        if existing is None or (
            spec.differential_name is not None and existing.differential_name is None
        ):
            nets_by_name[spec.name] = spec

    for diff in result.diff_rules:
        _register_net(NetSpec(diff["pos_net"], diff["pair"], True))
        _register_net(NetSpec(diff["neg_net"], diff["pair"], False))
    for track in result.track_rules:
        _register_net(NetSpec(track["net"]))
    if extra_nets:
        for net_name in extra_nets:
            _register_net(NetSpec(net_name))

    result.nets = list(nets_by_name.values())
    for net in result.nets:
        w.row("NET", {
            "netType": None, "specialColor": None, "retLine": True,
            "differentialName": net.differential_name,
            "isPositiveNet": bool(net.is_positive) if net.differential_name else False,
            "equalLengthGroupName": None,
        }, row_id=["NET", net.name])

    # --- Tier 1: 禁布区 REGION（width > 0 红线；支持非重叠中心偏移）---
    for idx, keepout in enumerate(rules.keepout_rules):
        cx, cy = (
            keepout_centers_mil[idx]
            if keepout_centers_mil is not None and idx < len(keepout_centers_mil)
            else (0.0, 0.0)
        )
        half = mm_to_mil(keepout.clearance_mm)
        path = [["R", round_mil(cx - half), round_mil(cy + half),
                 round_mil(2.0 * half), round_mil(2.0 * half), 0, 0]]
        w.row("REGION", {
            "groupId": 0, "locked": False, "layerId": 1,
            "width": REGION_LINE_WIDTH_MIL,
            "regionType": "PROHIBIT",
            "prohibitType": list(keepout.prohibit_types),
            "path": path, "name": "PROHIBIT",
        }, row_id=new_hex16())
        result.regions.append({
            "zone_name": keepout.zone_name, "clearance_mm": keepout.clearance_mm,
            "prohibit_types": list(keepout.prohibit_types),
            "anchor_pins": list(keepout.anchor_pins),
            "center_mil": [round_mil(cx), round_mil(cy)],
            "evidence_page": keepout.evidence_page, "quote": keepout.quote,
            **({"source_file": keepout.source_file} if keepout.source_file else {}),
            **({"source_kind": keepout.source_kind} if keepout.source_kind else {}),
            **({"quote_sha256": keepout.quote_sha256} if keepout.quote_sha256 else {})})

    return result


def ecfg_differential_pair_rows(w: RecordStreamWriter, *, result: RuleInjectResult) -> int:
    """向 `.ecfg`（SCH 域）写 DIFFERENTIAL_PAIR 行。

    红线：DIFFERENTIAL_PAIR **只允许 SCH 域**（放 PCB 文档报 TYPE_NOT_IN_DOC）。
    """
    for diff in result.diff_rules:
        w.row("DIFFERENTIAL_PAIR", {
            "positiveNet": diff["pos_net"], "negativeNet": diff["neg_net"],
        }, row_id=["DIFFERENTIAL_PAIR", diff["name"]])
    return len(result.diff_rules)
