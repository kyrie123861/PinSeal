"""`.eprj3` 工程组装器（Phase 3）：ChipSpecIR + FootprintGeom + SymbolGeom → 完整验证工程。

产出（folder 模式，Phase 0.5 真机验证结构）：

    <out_dir>/
    ├── <name>.eprj3               # 工程描述符 JSON（open --path 指向它）
    ├── sch/Schematic1/P1.esch2    # SYMBOL* → DEVICE → SCH_PAGE（多部件 COMPONENT）
    ├── sch/Schematic1/Schematic1.ecfg  # SCH 文档 + DIFFERENTIAL_PAIR（SCH 域红线）
    ├── pcb/PCB1.epcb2             # FOOTPRINT* → DEVICE → PCB（规则/禁布区/板框/元件）
    └── rules_manifest.json        # 规则诚实三档清单（verify 审计与 HTML 报告消费）

红线复核：容器纯 LF；除末行外行尾 ``|``；``DEVICE/CONFIG/SCH`` 不写 ``CANVAS``；
主文档必须最后；PCB COMPONENT 伴随 ATTR（``groupID`` 大写 D）+ PAD_NET；
散热过孔与 EPAD 绑定同一网络（防同封装间距误报，PROJECT_STATE 3.2）。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from pinseal.eda.emitter_device import (
    TIER3_NOTE_KEY,
    build_device_attributes,
    emit_device_doc,
    format_tier3_note,
    tier3_attributes_from,
)
from pinseal.eda.emitter_footprint import emit_footprint_doc
from pinseal.eda.emitter_symbol import emit_symbol_doc, layout_unit_local
from pinseal.eda.record_writer import (
    RecordStreamWriter,
    active_layer_row,
    canvas_pcb_row,
    canvas_sch_row,
    layer_rows,
    meta_row,
    primitive_rows,
)
from pinseal.eda.rule_injector import (
    RuleInjectResult,
    ecfg_differential_pair_rows,
    inject_pcb_rules,
    resolve_pad_nets,
)
from pinseal.eda.units import (
    MM_TO_MIL,
    mm_to_mil,
    new_hex16,
    new_hex32,
    now_ms,
    round_mil,
)
from pinseal.models import (
    ChipSpecIR,
    DesignRulesIR,
    FootprintGeom,
    KeepoutRule,
    SymbolGeom,
)

PIN1_MARKER_RADIUS_MM = 0.40  # 与 emitter_footprint 标识三角半径一致
PCB_LAYOUT_GAP_MM = 3.0       # 封装外包络与禁布区/多禁布区之间的最小间隔（mm）
PCB_BOARD_MARGIN_MM = 3.0     # 板框四周留白（mm）
COMPONENT_UNIQUE_ID = "gge01"  # 原理图多部件与 PCB 侧对齐的共享 Unique ID


def _sanitize_project_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.\-]", "_", name).strip("_")
    return cleaned or "pinseal_project"


@dataclass
class ProjectUuids:
    """一次构建生成的全部文档 uuid（真机核验与测试断言用）。"""

    board: str
    schematic: str
    sheet: str
    pcb: str
    symbol: str
    footprint: str
    device: str


@dataclass
class ProjectPaths:
    project_dir: Path
    eprj3: Path
    esch2: Path
    ecfg: Path
    epcb2: Path
    manifest: Path


@dataclass
class BuildResult:
    paths: ProjectPaths
    uuids: ProjectUuids
    rules: RuleInjectResult
    manifest: dict


def assign_pad_nets(
    chip: ChipSpecIR,
    rules: RuleInjectResult | DesignRulesIR | None = None,
) -> dict[str, str]:
    """焊盘号 → 网络名映射（差分对引脚 + EPAD，兼容直接传入 DesignRulesIR 或 RuleInjectResult）。"""
    if isinstance(rules, RuleInjectResult):
        net_by_pad: dict[str, str] = {}
        for diff in rules.diff_rules:
            net_by_pad[diff["pos_pin"]] = diff["pos_net"]
            net_by_pad[diff["neg_pin"]] = diff["neg_net"]
        epad_number = chip.package.epad_pin_number
        if epad_number:
            thermal = chip.rules.thermal_via_rule
            if thermal is not None:
                net_by_pad[epad_number] = thermal.target_net
            else:
                for pin in chip.pin_table.pins:
                    if pin.number == epad_number:
                        net_by_pad[epad_number] = pin.name or f"PIN_{epad_number}"
                        break
        return net_by_pad
    return resolve_pad_nets(chip, rules)


def _footprint_bounds_mil(fp: FootprintGeom) -> tuple[float, float, float, float]:
    """计算封装含焊盘、丝印、Courtyard 与 Pin 1 标识三角在内的局部外包络（mil）。"""
    xs: list[float] = [-fp.courtyard_x_mm, fp.courtyard_x_mm]
    ys: list[float] = [-fp.courtyard_y_mm, fp.courtyard_y_mm]
    for pad in fp.pads:
        xs.extend((pad.center_x_mm - pad.width_mm / 2.0, pad.center_x_mm + pad.width_mm / 2.0))
        ys.extend((pad.center_y_mm - pad.height_mm / 2.0, pad.center_y_mm + pad.height_mm / 2.0))
    for poly in fp.silkscreen:
        for px, py in poly.points_mm:
            xs.append(px)
            ys.append(py)
    if fp.courtyard is not None:
        for px, py in fp.courtyard.points_mm:
            xs.append(px)
            ys.append(py)
    if fp.pin1_marker_mm is not None:
        mx, my = fp.pin1_marker_mm
        xs.extend((mx - PIN1_MARKER_RADIUS_MM, mx + PIN1_MARKER_RADIUS_MM))
        ys.extend((my - PIN1_MARKER_RADIUS_MM, my + PIN1_MARKER_RADIUS_MM))
    return (mm_to_mil(min(xs)), mm_to_mil(min(ys)), mm_to_mil(max(xs)), mm_to_mil(max(ys)))


def _plan_pcb_layout(
    footprint: FootprintGeom,
    keepout_rules: list[KeepoutRule],
    *,
    board_half_mm: float,
    place_component_mil: tuple[float, float] | None,
) -> tuple[tuple[float, float], list[tuple[float, float]], float]:
    """规划封装坐标、非重叠禁布区中心坐标与自适应板框半宽（单位 mil）。

    规则：
    - 未显式指定 ``place_component_mil`` 时：无禁布区则封装居中 ``(0, 0)``；有禁布区则封装
      居左、禁布区向右错开 ``PCB_LAYOUT_GAP_MM`` 并整体关于板原点居中；
    - 显式指定 ``place_component_mil`` 时：保留封装位置，禁布区依次排在封装右侧避免碰撞；
    - 板框半宽取 ``max(board_half_mm, 全部元素外包络 + PCB_BOARD_MARGIN_MM)``，确保 100% 落在板内。
    """
    fp_min_x, fp_min_y, fp_max_x, fp_max_y = _footprint_bounds_mil(footprint)
    comp_w = fp_max_x - fp_min_x
    gap_mil = mm_to_mil(PCB_LAYOUT_GAP_MM)
    margin_mil = mm_to_mil(PCB_BOARD_MARGIN_MM)
    keepout_widths = [2.0 * mm_to_mil(k.clearance_mm) for k in keepout_rules]

    keepout_centers: list[tuple[float, float]] = []
    if place_component_mil is None:
        if not keepout_widths:
            comp_x, comp_y = 0.0, 0.0
        else:
            total_w = comp_w + sum(gap_mil + w for w in keepout_widths)
            start_x = -total_w / 2.0
            comp_x = round_mil(start_x - fp_min_x)
            comp_y = 0.0
            cur_x = start_x + comp_w
            for w in keepout_widths:
                keepout_centers.append((round_mil(cur_x + gap_mil + w / 2.0), 0.0))
                cur_x += gap_mil + w
    else:
        comp_x, comp_y = place_component_mil
        cur_x = comp_x + fp_max_x
        for w in keepout_widths:
            keepout_centers.append((round_mil(cur_x + gap_mil + w / 2.0), round_mil(comp_y)))
            cur_x += gap_mil + w

    ext_x: list[float] = [comp_x + fp_min_x, comp_x + fp_max_x]
    ext_y: list[float] = [comp_y + fp_min_y, comp_y + fp_max_y]
    for (kx, ky), w in zip(keepout_centers, keepout_widths, strict=True):
        half_k = w / 2.0
        ext_x.extend((kx - half_k, kx + half_k))
        ext_y.extend((ky - half_k, ky + half_k))

    req_half = max(max(abs(x) for x in ext_x), max(abs(y) for y in ext_y)) + margin_mil
    half_b = round_mil(max(board_half_mm * MM_TO_MIL, req_half))
    return (round_mil(comp_x), round_mil(comp_y)), keepout_centers, half_b


def build_rules_manifest(
    chip: ChipSpecIR,
    rules: RuleInjectResult,
    footprint: FootprintGeom,
    *,
    board_layers: int | None = None,
) -> dict:
    """规则诚实三档清单（绝不虚标：Tier 3 明确标注非原生 DRC）。"""
    effective_layers = (
        board_layers
        if board_layers is not None
        else (
            chip.rules.thermal_via_rule.board_layers
            if chip.rules.thermal_via_rule is not None
            else footprint.board_layers
        )
    )
    manifest: dict = {
        "part_number": chip.part_number,
        "package": chip.package.package_name,
        "generated_by": "pinseal Phase 3 emitter (EasyEDA Pro 4.1.140)",
        "tier1_native_drc": [
            *[{"kind": "TRACK", "name": t["name"], "net": t["net"],
               "min_width_mm": round(t["min_mil"] / MM_TO_MIL, 4),
               "default_width_mm": round(t["def_mil"] / MM_TO_MIL, 4),
               "max_current_a": t["max_current_a"],
               "spec_scope": t.get("spec_scope", "width_only" if t["max_current_a"] is None else "width_and_current"),
               "net_match_status": t.get("net_match_status", "matched"),
               "evidence_page": t["evidence_page"], "quote": t["quote"],
               **({"source_file": t["source_file"]} if t.get("source_file") else {}),
               **({"source_kind": t["source_kind"]} if t.get("source_kind") else {}),
               **({"quote_sha256": t["quote_sha256"]} if t.get("quote_sha256") else {})}
              for t in rules.track_rules],
            *[{"kind": "DIFFER_ENTAIL", "name": d["name"], "pair": d["pair"],
               "impedance_ohm": d["impedance_ohm"],
               "trace_width_mm": round(d["width_mil"] / MM_TO_MIL, 4),
               "spacing_mm": round(d["spacing_mil"] / MM_TO_MIL, 4),
               "max_skew_mm": round(d["tolerance_mil"] / MM_TO_MIL, 4),
               "pos_net": d["pos_net"], "neg_net": d["neg_net"],
               "evidence_page": d["evidence_page"], "quote": d["quote"],
               **({"source_file": d["source_file"]} if d.get("source_file") else {}),
               **({"source_kind": d["source_kind"]} if d.get("source_kind") else {}),
               **({"quote_sha256": d["quote_sha256"]} if d.get("quote_sha256") else {})}
              for d in rules.diff_rules],
            *[{"kind": "REGION_PROHIBIT", "zone_name": r["zone_name"],
               "clearance_mm": r["clearance_mm"],
               "prohibit_types": r["prohibit_types"], "anchor_pins": r["anchor_pins"],
               "center_mil": r["center_mil"],
               "evidence_page": r["evidence_page"], "quote": r["quote"],
               **({"source_file": r["source_file"]} if r.get("source_file") else {}),
               **({"source_kind": r["source_kind"]} if r.get("source_kind") else {}),
               **({"quote_sha256": r["quote_sha256"]} if r.get("quote_sha256") else {})}
              for r in rules.regions],
        ],
        "tier2_geometry": [
            {"kind": "STENCIL_APERTURES", "count": len(footprint.stencil_apertures),
             "summary": dict(footprint.stencil_summary)},
            {"kind": "THERMAL_VIAS", "count": len(footprint.thermal_vias),
             "mode": footprint.via_in_pad_mode, "board_layers": effective_layers,
             **(
                 {
                     "evidence_page": chip.rules.thermal_via_rule.evidence_page,
                     **({"quote": chip.rules.thermal_via_rule.quote}
                        if chip.rules.thermal_via_rule.quote else {}),
                     **({"source_file": chip.rules.thermal_via_rule.source_file}
                        if chip.rules.thermal_via_rule.source_file else {}),
                     **({"source_kind": chip.rules.thermal_via_rule.source_kind}
                        if chip.rules.thermal_via_rule.source_kind else {}),
                     **({"quote_sha256": chip.rules.thermal_via_rule.quote_sha256}
                        if chip.rules.thermal_via_rule.quote_sha256 else {}),
                 }
                 if chip.rules.thermal_via_rule is not None
                 else {}
             )},
        ],
        "tier3_metadata_audit": [
            *[{"kind": "DECOUPLING", "target_pins": r.target_pins,
               "cap_value": r.cap_value,
               "max_distance_mm": r.max_distance_mm, "evidence_page": r.evidence_page,
               **({"quote": r.quote} if r.quote else {}),
               **({"source_file": r.source_file} if r.source_file else {}),
               **({"source_kind": r.source_kind} if r.source_kind else {}),
               **({"quote_sha256": r.quote_sha256} if r.quote_sha256 else {})}
              for r in chip.rules.decoupling_rules],
            *[{"kind": "STRAPPING", "pin_number": r.pin_number, "pin_name": r.pin_name,
               "default_state": r.default_state,
               "pull_resistor_ohm": r.pull_resistor_ohm,
               "evidence_page": r.evidence_page,
               **({"quote": r.quote} if r.quote else {}),
               **({"source_file": r.source_file} if r.source_file else {}),
               **({"source_kind": r.source_kind} if r.source_kind else {}),
               **({"quote_sha256": r.quote_sha256} if r.quote_sha256 else {})}
              for r in chip.rules.strapping_rules],
            *[{"kind": "LAYOUT_GUIDELINE", "domain": r.domain, "topic": r.topic,
               "value": r.value, "unit": r.unit,
               "evidence_page": r.evidence_page, "quote": r.quote,
               **({"source_file": r.source_file} if r.source_file else {}),
               **({"source_kind": r.source_kind} if r.source_kind else {}),
               **({"quote_sha256": r.quote_sha256} if r.quote_sha256 else {})}
              for r in chip.rules.layout_guidelines],
        ],
        "notes": [
            ("Tier 3（去耦距离/Strapping）非嘉立创原生 DRC：已写入双端 DEVICE 扩展属性"
             "及原理图 PinSeal.Tier3.Note 注释，由 pinseal verify 做坐标/网表补充审计"),
            ("REGION 禁布区边长 2×clearance_mm，按封装 Courtyard + Pin1 标识外包络向右"
             "非重叠偏移（间隔 3mm）并自适应外扩板框；锚点引脚精确定位在 Phase 4+ 布局阶段实现"),
            ("TRACK 规则上限未从手册提取时跟随默认线宽（stroMax=stroDef），"
             "Phase 4 可补提 max_width 消除"),
            "电源线宽规则 net_pattern 作为精确 NET 名匹配（不支持通配符）",
        ],
    }
    return manifest


def _project_descriptor(chip: ChipSpecIR, uuids: ProjectUuids, ts: int,
                        now_str: str) -> dict:
    profile = {
        "boards": {uuids.board: {"uuid": uuids.board, "title": "Board1", "zIndex": 1}},
        "schematics": {uuids.schematic: {
            "uuid": uuids.schematic, "name": "Schematic1", "board": uuids.board,
            "source": "", "version": str(ts), "updateTime": ts}},
        "sheets": {uuids.sheet: {
            "uuid": uuids.sheet, "title": "P1", "schematic_uuid": uuids.schematic,
            "zIndex": 1, "source": "", "version": str(ts), "updateTime": ts}},
        "pcbs": {uuids.pcb: {
            "uuid": uuids.pcb, "title": "PCB1", "board": uuids.board,
            "parent_uuid": "", "source": "", "version": str(ts), "updateTime": ts}},
        "panels": {}, "blockSymbols": {},
        "owner": {"uuid": uuids.board},
        "simSchematics": {}, "simulations": {},
    }
    return {
        "name": _sanitize_project_name(chip.part_number),
        "owner_uuid": uuids.board,
        "creator_uuid": uuids.board,
        "created_at": now_str,
        "updated_at": now_str,
        "modifier_uuid": uuids.board,
        "content": f"PinSeal generated project for {chip.part_number}",
        "archive": False,
        "cbb_project": 0,
        "thumb": "",
        "ticket": 1,
        "g_ticket": 1,
        "boards": [],
        "block_symbol_attrs_groups": {},
        "default_sheet": uuids.sheet,
        "branch_uuid": "",
        "pcb_count": 1,
        "format": "folder",
        "profile": profile,
        "config": {
            "defaultSheet": uuids.sheet,
            "settings": {"UNIVERSAL": {"dataType": "UNIVERSAL", "data": {
                "allowLibRename": True, "defaultNetName": True,
                "wireMultipleNet": True, "netFlagCrossLayerConnection": True,
                "netLabelCrossPageConnection": True, "busGenerateNetClass": True,
                "relevanceDisplayRow": "SINGLE",
                "relevanceBelongSchPage": "NAME",
                "relevanceLocation": "ZONE",
                "multipartCrossLayer": True,
                "nonElectronicAddIntoBom": False,
                "nonElectronicUpdatePcb": False,
            }}},
        },
    }


def _sch_page_attr(
    comp_id: str,
    key: str,
    value: str,
    *,
    x: float | None,
    y: float | None,
    value_visible: bool,
    align: str = "LEFT_BOTTOM",
    z_index: int = 1,
) -> dict:
    return {
        "groupId": "", "locked": False, "zIndex": z_index,
        "parentId": comp_id, "key": key, "value": value,
        "keyVisible": False, "valueVisible": value_visible,
        "x": x, "y": y, "rotation": 0,
        "color": None, "fillColor": None, "fontFamily": None, "fontSize": None,
        "strikeout": False, "underline": False, "italic": False,
        "fontWeight": False, "align": align, "version": "2.0",
        "yAxisDirection": "up",
    }


def build_project(
    chip: ChipSpecIR,
    footprint: FootprintGeom,
    symbol: SymbolGeom,
    out_dir: Path,
    *,
    board_layers: int = 2,
    board_half_mm: float = 10.0,
    rule_template_name: str | None = None,
    designator: str = "U1",
    place_component_mil: tuple[float, float] | None = None,
    timestamp_ms: int | None = None,
    uuids: ProjectUuids | None = None,
) -> BuildResult:
    """组装完整 `.eprj3` 验证工程目录并写盘（全部容器纯 LF）。"""
    out_dir = Path(out_dir)
    ts = timestamp_ms if timestamp_ms is not None else now_ms()
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    uuids = uuids or ProjectUuids(
        board=new_hex32(), schematic=new_hex16(), sheet=new_hex16(),
        pcb=new_hex16(), symbol=new_hex16(), footprint=new_hex16(),
        device=new_hex16())

    project_name = _sanitize_project_name(chip.part_number)
    sch_dir = out_dir / "sch" / "Schematic1"
    pcb_dir = out_dir / "pcb"
    paths = ProjectPaths(
        project_dir=out_dir,
        eprj3=out_dir / f"{project_name}.eprj3",
        esch2=sch_dir / "P1.esch2",
        ecfg=sch_dir / "Schematic1.ecfg",
        epcb2=pcb_dir / "PCB1.epcb2",
        manifest=out_dir / "rules_manifest.json",
    )

    tier3_attrs = tier3_attributes_from(chip.rules)
    tier3_note = format_tier3_note(chip.rules)
    attributes = build_device_attributes(
        chip, symbol_uuid=uuids.symbol, footprint_uuid=uuids.footprint,
        tier3_attributes=tier3_attrs)

    # --- .esch2：SYMBOL（多 PART）→ DEVICE → SCH_PAGE（多部件 COMPONENT）---
    sch_w = RecordStreamWriter()
    part_ids = emit_symbol_doc(sch_w, symbol, symbol_uuid=uuids.symbol,
                               update_time=ts, title=chip.part_number,
                               designator=designator)
    emit_device_doc(sch_w, device_uuid=uuids.device, title=chip.part_number,
                    attributes=attributes, update_time=ts)
    sch_w.dochead("SCH_PAGE", uuids.sheet, ts)
    meta_row(sch_w, {"title": "P1", "schematic": uuids.schematic,
                     "source": "", "zIndex": None})
    canvas_sch_row(sch_w)
    device_name_json = json.dumps({"name": chip.part_number, "uuid": uuids.device,
                                   "source": ""}, separators=(",", ":"))
    for i, (unit, part_id) in enumerate(zip(symbol.units, part_ids, strict=True)):
        comp_id = new_hex16()
        layout = layout_unit_local(unit)
        comp_x = 1000.0 + 200.0 * i
        comp_y = 1000.0
        sch_w.row("COMPONENT", {
            "partId": part_id, "x": comp_x, "y": comp_y,
            "rotation": 0, "isMirror": False,
            "attrs": {"Footprints": "[]", "Devices": "[]",
                      "DeviceName": device_name_json, "FootprintName": None},
            "zIndex": None, "yAxisDirection": "up",
        }, row_id=comp_id)
        # 位号放在每个组件本体正上方（不与引脚或相邻 Unit 碰撞）
        sch_w.row("ATTR", _sch_page_attr(
            comp_id, "Designator", designator,
            x=comp_x + layout.body_left, y=comp_y + layout.body_top + 6.0,
            value_visible=True, align="LEFT_BOTTOM", z_index=1),
            row_id=new_hex16())
        # 同一多部件器件的各 COMPONENT 共享同一 Unique ID（与 PCB 侧对齐）
        sch_w.row("ATTR", _sch_page_attr(
            comp_id, "Unique ID", COMPONENT_UNIQUE_ID,
            x=None, y=None, value_visible=False, z_index=2),
            row_id=new_hex16())
        # 主部件写入结构化 Tier 3 注释 ATTR（去耦 / Strapping 诚实标注）
        if i == 0 and tier3_note:
            sch_w.row("ATTR", _sch_page_attr(
                comp_id, TIER3_NOTE_KEY, tier3_note,
                x=comp_x + layout.body_left, y=comp_y + layout.body_bottom - 12.0,
                value_visible=True, align="LEFT_TOP", z_index=3),
                row_id=new_hex16())
    # 注意（三审 H2a）：.esch2 不在此处落盘——全部容器先在内存构建完成并
    # 通过 PAD_NET 完整性校验后，再统一写出，杜绝半成品脏文件。

    # --- .epcb2：FOOTPRINT → DEVICE → PCB（自适应布局 + 规则注入 + 板框 + 元件 + PAD_NET）---
    net_by_pad = resolve_pad_nets(chip)
    comp_pos_mil, keepout_centers, half_b = _plan_pcb_layout(
        footprint, chip.rules.keepout_rules,
        board_half_mm=board_half_mm, place_component_mil=place_component_mil)

    pcb_w = RecordStreamWriter()
    pad_ids = emit_footprint_doc(pcb_w, footprint, footprint_uuid=uuids.footprint,
                                 update_time=ts, title=chip.package.package_name,
                                 net_by_pad_number=net_by_pad)
    emit_device_doc(pcb_w, device_uuid=uuids.device, title=chip.part_number,
                    attributes=attributes, update_time=ts)
    pcb_w.dochead("PCB", uuids.pcb, ts)
    meta_row(pcb_w, {"title": "PCB1", "parent": "", "source": "",
                     "board": uuids.board, "zIndex": None})
    primitive_rows(pcb_w)
    canvas_pcb_row(pcb_w)
    layer_rows(pcb_w)
    active_layer_row(pcb_w)
    # 一次性注入 PCB 规则与去重 NET（含 PAD_NET 网络），无哑元空跑
    inject_result = inject_pcb_rules(
        pcb_w, chip.rules, chip=chip,
        board_layers=board_layers,
        rule_template_name=rule_template_name,
        keepout_centers_mil=keepout_centers,
        extra_nets=net_by_pad.values(),
    )

    # --- .ecfg：SCH 文档 + DIFFERENTIAL_PAIR（SCH 域红线）---
    ecfg_w = RecordStreamWriter()
    ecfg_w.dochead("SCH", uuids.schematic, ts)
    meta_row(ecfg_w, {"title": "Schematic1", "source": "", "board": uuids.board,
                      "zIndex": None})
    ecfg_differential_pair_rows(ecfg_w, result=inject_result)

    # 板框（BOARD_OUTLINE POLY，自适应包住封装 + Courtyard + Pin1 + 禁布区）
    pcb_w.row("POLY", {
        "groupId": 0, "netName": "", "layerId": 11, "width": 1,
        "path": [-half_b, half_b, "L", half_b, half_b, half_b, -half_b,
                 -half_b, -half_b, -half_b, half_b],
        "locked": False, "zIndex": 1, "polyType": "BOARD_OUTLINE",
    }, row_id=new_hex16())

    # 放置封装实例 U1（引用内嵌 DEVICE → FOOTPRINT 链，探针真机验证形态）
    comp_pcb_id = new_hex16()
    pcb_w.row("COMPONENT", {
        "partitionId": "", "groupId": 0, "layerId": 1,
        "x": comp_pos_mil[0], "y": comp_pos_mil[1], "angle": 0,
        "attrs": {"Unique ID": COMPONENT_UNIQUE_ID, "Reuse Block": "", "Group ID": "",
                  "Channel ID": "", "DeviceName": device_name_json},
        "locked": False, "zIndex": -1, "specialColor": None,
        "pinSwap": False, "pinSwapInfo": {}, "footprintPrimitives": True,
    }, row_id=comp_pcb_id)
    pcb_w.row("ATTR", {
        "partitionId": "", "groupID": 0, "parentId": comp_pcb_id, "layerId": 3,
        "x": None, "y": None, "key": "Designator", "value": designator,
        "keyVisible": False, "valueVisible": False,
        "fontFamily": "default", "fontSize": 67.5, "strokeWidth": 6,
        "bold": 0, "italic": 0, "origin": "LEFT_BOTTOM", "angle": 0,
        "reverse": False, "expansion": 0, "mirror": False,
        "locked": False, "zIndex": 1, "specialColor": None,
    }, row_id=new_hex16())
    for pad_number, net in sorted(net_by_pad.items(), key=lambda kv: _pad_sort_key(kv[0])):
        pad_elem_id = pad_ids.get(pad_number)
        if pad_elem_id is None:
            raise ValueError(f"PAD_NET 引用了封装中不存在的焊盘号 {pad_number}")
        pcb_w.row("PAD_NET", {
            "partitionId": "", "padNet": net, "padLen": None,
            "propagationDelay": None, "attrsMap": {},
        }, row_id=["PAD_NET", comp_pcb_id, pad_number, pad_elem_id])

    # --- 全部容器内存构建完成（含 PAD_NET 完整性校验），统一原子落盘（三审 H2a）---
    manifest = build_rules_manifest(
        chip, inject_result, footprint, board_layers=board_layers
    )
    sch_w.write_to(paths.esch2)
    ecfg_w.write_to(paths.ecfg)
    pcb_w.write_to(paths.epcb2)
    paths.eprj3.write_text(
        json.dumps(_project_descriptor(chip, uuids, ts, now_str),
                   ensure_ascii=False, indent=2),
        encoding="utf-8", newline="\n")
    paths.manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                              encoding="utf-8", newline="\n")

    return BuildResult(paths=paths, uuids=uuids, rules=inject_result, manifest=manifest)


def _pad_sort_key(number: str) -> tuple:
    return (0, int(number)) if number.isdigit() else (1, number)
