"""Phase 3 嘉立创 EDA 4.1.140 原生格式发射器单测（离线，零 CLI 依赖）。

红线来源：docs/lceda_4.1.140_spike_findings.md（Phase 0.5 真机双验证）与
docs/lceda_4.1.140_schemas/（字段级 schema）。数值断言误差 < 1e-3 mil（<< 0.02 mm 门禁）。
"""

from __future__ import annotations

import json
import re

import pytest

from pinseal.eda.record_writer import RecordStreamWriter
from pinseal.eda.units import (
    mil_to_mm,
    mm_to_mil,
    mm_to_sch_canvas,
    new_hex16,
    new_hex32,
    regular_deg,
    round_mil,
)

# ---------------------------------------------------------------- units


class TestUnits:
    def test_mm_to_mil_exact(self):
        # 1 mm = 1000/25.4 mil ≈ 39.37007874（PROJECT_STATE 3.2 终审口径）
        assert mm_to_mil(1.0) == pytest.approx(39.37007874015748, abs=1e-9)
        assert mm_to_mil(0.4) == pytest.approx(15.748031496062992, abs=1e-9)

    def test_mil_to_mm_roundtrip(self):
        assert mil_to_mm(mm_to_mil(7.0)) == pytest.approx(7.0, abs=1e-12)

    def test_mm_to_sch_canvas(self):
        # 符号域：1 canvas unit = 10 mil -> 1 mm = 100/25.4 unit ≈ 3.937
        assert mm_to_sch_canvas(1.0) == pytest.approx(100.0 / 25.4, abs=1e-12)

    def test_round_mil_4_decimals(self):
        assert round_mil(15.748031496062992) == 15.748
        assert round_mil(-154.7244094488189) == -154.7244

    def test_regular_deg_normalizes(self):
        assert regular_deg(-180) == 180.0
        assert regular_deg(540) == 180.0
        assert regular_deg(0) == 0.0
        assert regular_deg(270) == 270.0

    def test_hex16_hex32_format_and_uniqueness(self):
        ids = {new_hex16() for _ in range(50)}
        assert len(ids) == 50
        for v in ids:
            assert re.fullmatch(r"[0-9a-f]{16}", v)
        u32 = {new_hex32() for _ in range(50)}
        assert len(u32) == 50
        for v in u32:
            assert re.fullmatch(r"[0-9a-f]{32}", v)


# ---------------------------------------------------------------- record writer


class TestRecordWriter:
    def test_row_line_format_and_monotonic_tickets(self):
        w = RecordStreamWriter()
        w.row("META", {"title": "x"}, row_id="META")
        w.row("PART", {"BBOX": [1, 2, 3, 4]}, row_id="aa00000000000001")
        w.row("PIN", {"x": -30})
        lines = w.text().split("\n")
        assert len(lines) == 3
        # 除最后一行外每行末尾带 |；最后一行不带
        assert lines[0].endswith("|") and lines[1].endswith("|")
        assert not lines[2].endswith("|")
        # 行格式 {"type":..,"ticket":N,"id":".."}||{body}
        head, body = lines[0][:-1].split("||", 1)
        h = json.loads(head)
        assert h["type"] == "META" and h["ticket"] == 1 and h["id"] == "META"
        assert json.loads(body) == {"title": "x"}
        # ticket 单调递增
        assert json.loads(lines[1][:-1].split("||", 1)[0])["ticket"] == 2
        assert json.loads(lines[2].split("||", 1)[0])["ticket"] == 3

    def test_writer_pure_lf_and_explicit_body_separators(self):
        w = RecordStreamWriter()
        w.row("CANVAS", {"originX": 0, "originY": 0})
        text = w.text()
        assert "\r" not in text
        # body 紧凑分隔符（无空格），与真机口径一致
        assert '{"originX":0,"originY":0}' in text

    def test_dochead_has_no_id_field(self):
        w = RecordStreamWriter()
        w.dochead("SYMBOL", "a1b2c3d4e5f60718", 1797000000000)
        head_json, body_json = w.text().split("||", 1)
        head = json.loads(head_json)
        assert head["type"] == "DOCHEAD"
        assert head["ticket"] == 1
        assert "id" not in head
        body = json.loads(body_json.rstrip("|"))
        assert body["docType"] == "SYMBOL"
        assert body["uuid"] == "a1b2c3d4e5f60718"
        assert body["editVersion"] == "4.1.140"

    def test_array_row_id_serialized_compact(self):
        w = RecordStreamWriter()
        w.row("NET", {"netType": None}, row_id=["NET", "USB_DP"])
        head = json.loads(w.text().split("||", 1)[0])
        # id 是 JSON 数组串（键式 id），紧凑无空格
        assert head["id"] == '["NET","USB_DP"]'

    def test_explicit_ticket_passthrough(self):
        w = RecordStreamWriter()
        w.row("DOCHEAD", {"docType": "PCB"}, ticket=7)
        head = json.loads(w.text().split("||", 1)[0])
        assert head["ticket"] == 7


# ---------------------------------------------------------------- 共享工具与夹具

from conftest import (
    build_case1,
    build_case2,
    make_chip,
    make_footprint_with_stencil,
    make_lqfp48,
    make_qfn56,
    make_rules,
    make_thermal_rule,
)

from pinseal.eda import (
    BuildResult,
    FormatValidateResult,
    HeadlessDrcResult,
    ProjectPaths,
    ProjectUuids,
    build_project,
    format_validate,
    run_headless_drc,
    validate_format,
)
from pinseal.eda.emitter_device import (
    TIER3_DECOUPLING_KEY,
    TIER3_NOTE_KEY,
    TIER3_STRAPPING_KEY,
    emit_device_doc,
)
from pinseal.eda.emitter_footprint import emit_footprint_doc
from pinseal.eda.emitter_symbol import emit_symbol_doc, layout_unit_local
from pinseal.eda.rule_injector import (
    ecfg_differential_pair_rows,
    inject_pcb_rules,
)
from pinseal.models import (
    DiffPairRule,
    PolylineGeom,
    PowerTrackRule,
)
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.solvers.stencil_thermal import solve_stencil, solve_thermal_vias
from pinseal.solvers.symbol_partition import build_symbol_layout

T = 1797000000000  # 固定时间戳（ms）
SYM_UUID = "a1b2c3d4e5f60718"
FP_UUID = "b2c3d4e5f6071829"
DEV_UUID = "c3d4e5f60718293a"


def parse_rows(text: str) -> list[tuple[dict, dict]]:
    """容器文本 → [(head, body)]（末行剥 `|`）。"""
    rows = []
    for line in text.split("\n"):
        head_json, sep, body_json = line.partition("||")
        head = json.loads(head_json)
        body = json.loads(body_json.rstrip("|")) if sep else {}
        rows.append((head, body))
    return rows


def rows_of_type(text: str, row_type: str) -> list[dict]:
    return [b for h, b in parse_rows(text) if h["type"] == row_type]


def heads_of_type(text: str, row_type: str) -> list[dict]:
    return [h for h, _ in parse_rows(text) if h["type"] == row_type]


# ---------------------------------------------------------------- emitter_symbol


class TestEmitterSymbol:
    def test_multi_part_symbol_structure(self):
        chip = make_chip(make_lqfp48())
        symbol = build_symbol_layout(chip.pin_table, chip.part_number)
        w = RecordStreamWriter()
        part_ids = emit_symbol_doc(w, symbol, symbol_uuid=SYM_UUID, update_time=T)

        # 48 脚 > 36 → 4 bank + POWER 优先 = 5 个 PART（多部件语义，schema 权威）
        assert len(part_ids) == len(symbol.units) == 5
        parts = rows_of_type(w.text(), "PART")
        assert [p["title"] for p in parts] == [u.unit_name for u in symbol.units]
        assert [h["id"] for h, _ in parse_rows(w.text()) if h["type"] == "PART"] == part_ids
        # 48 条 PIN + 每脚 3 条 ATTR（Name/Number/Type）
        pins = rows_of_type(w.text(), "PIN")
        assert len(pins) == 48
        numbers = {a["value"] for a in rows_of_type(w.text(), "ATTR")
                   if a.get("key") == "Pin Number"}
        assert numbers == {str(i) for i in range(1, 49)}
        # 全部 PIN 的 partId 落在 PART 集合内
        assert {p["partId"] for p in pins} == set(part_ids)
        # 每脚 ATTR parentId 指向某条 PIN id
        pin_ids = {h["id"] for h, _ in parse_rows(w.text()) if h["type"] == "PIN"}
        assert {a["parentId"] for a in rows_of_type(w.text(), "ATTR")
                if a.get("key", "").startswith("Pin ")} <= pin_ids

    def test_symbol_rotation_points_into_body_and_normalized_origin(self):
        """实机渲染口径：LEFT=0 / RIGHT=180（不加 180），PART 局部归零，Pin Type 隐藏，文字不重叠。"""
        chip = make_chip(make_lqfp48())
        symbol = build_symbol_layout(chip.pin_table, chip.part_number)
        w = RecordStreamWriter()
        emit_symbol_doc(w, symbol, symbol_uuid=SYM_UUID, update_time=T)
        rows = parse_rows(w.text())
        parts = {h["id"]: b for h, b in rows if h["type"] == "PART"}
        rects_by_part = {b["partId"]: b for h, b in rows if h["type"] == "RECT"}

        # 每个 PART 均归零到局部原点 (0, 0) 附近（不得残留 100*i 偏移），本体宽 >= 80 防对侧撞字
        for part_id, part_body in parts.items():
            bbox = part_body["BBOX"]
            rect = rects_by_part[part_id]
            assert rect["dotX1"] == pytest.approx(-40.0, abs=1e-6)
            assert rect["dotX2"] == pytest.approx(40.0, abs=1e-6)
            assert rect["dotX2"] - rect["dotX1"] >= 80.0
            assert -60.0 <= bbox[0] <= -40.0 and 40.0 <= bbox[2] <= 60.0

        pin_id_to_attrs: dict[str, dict[str, dict]] = {}
        for h, b in rows:
            if h["type"] == "ATTR" and b.get("key", "").startswith("Pin "):
                pin_id_to_attrs.setdefault(b["parentId"], {})[b["key"]] = b

        by_number: dict[str, dict] = {}
        for h, b in rows:
            if h["type"] == "PIN":
                attrs = pin_id_to_attrs[h["id"]]
                by_number[attrs["Pin Number"]["value"]] = b
                rect = rects_by_part[b["partId"]]
                # Pin Type 必须隐藏（避免满屏杂乱字样）
                assert attrs["Pin Type"]["valueVisible"] is False
                # 引脚端点严丝合缝贴合本体矩形边，且名称在内、编号在外
                if b["rotation"] == 0:
                    assert b["x"] + b["length"] == pytest.approx(rect["dotX1"], abs=1e-6)
                    assert rect["dotX1"] < attrs["Pin Name"]["x"] < rect["dotX2"]
                    assert attrs["Pin Name"]["align"] == "LEFT_BOTTOM"
                    assert attrs["Pin Number"]["x"] < rect["dotX1"]
                elif b["rotation"] == 180:
                    assert b["x"] - b["length"] == pytest.approx(rect["dotX2"], abs=1e-6)
                    assert rect["dotX1"] < attrs["Pin Name"]["x"] < rect["dotX2"]
                    assert attrs["Pin Name"]["align"] == "RIGHT_BOTTOM"
                    assert attrs["Pin Number"]["x"] > rect["dotX2"]

        # LEFT 侧 → 写盘 0；RIGHT 侧 → 写盘 180（严禁 +180 翻反）
        assert by_number["2"]["rotation"] == 0
        assert by_number["3"]["rotation"] == 180
        assert by_number["1"]["rotation"] == 0  # POWER 单元单脚在左

    def test_symbol_body_rect_not_inverted(self):
        """单引脚 Unit（POWER）的本体矩形不得倒置（dotX1 必须 < dotX2）。"""
        chip = make_chip(make_lqfp48())
        symbol = build_symbol_layout(chip.pin_table, chip.part_number)
        w = RecordStreamWriter()
        emit_symbol_doc(w, symbol, symbol_uuid=SYM_UUID, update_time=T)
        rects = rows_of_type(w.text(), "RECT")
        assert len(rects) == len(symbol.units)
        for r in rects:
            assert r["dotX1"] < r["dotX2"], f"本体矩形倒置: {r['dotX1']} >= {r['dotX2']}"
            assert r["dotY1"] > r["dotY2"]  # Y-up：顶边在前

    def test_symbol_pin_attr_values(self):
        chip = make_chip(make_lqfp48())
        symbol = build_symbol_layout(chip.pin_table, chip.part_number)
        w = RecordStreamWriter()
        emit_symbol_doc(w, symbol, symbol_uuid=SYM_UUID, update_time=T)
        attrs = {(a["key"], a["parentId"]): a["value"]
                 for a in rows_of_type(w.text(), "ATTR")}
        values = {v for (k, _), v in attrs.items() if k == "Pin Type"}
        # Pin Type 为显示属性：映射到编辑器口径（POWER_IN → "Power"）
        assert "Power" in values
        name_vals = {v for (k, _), v in attrs.items() if k == "Pin Name"}
        assert "VBAT" in name_vals


# ---------------------------------------------------------------- emitter_footprint


class TestEmitterFootprint:
    def test_lqfp48_pad_rows_in_mil(self):
        fp = solve_footprint(make_lqfp48())
        w = RecordStreamWriter()
        pad_ids = emit_footprint_doc(w, fp, footprint_uuid=FP_UUID, update_time=T)
        assert len(pad_ids) == 48
        assert len(set(pad_ids.values())) == 48

        pads = rows_of_type(w.text(), "PAD")
        pad1 = next(p for p in pads if p["num"] == "1")
        # 手算真值锚点（Phase 2）：Pin1 = (-3.93, +2.75) mm（0.01mm 网格圆整后）
        assert fp.pads[0].center_x_mm == pytest.approx(-3.93, abs=1e-9)
        assert pad1["centerX"] == pytest.approx(-154.7244, abs=1e-3)
        assert pad1["centerY"] == pytest.approx(mm_to_mil(fp.pads[0].center_y_mm), abs=1e-3)
        # 左侧焊盘：X 长条（长=pad_len 1.66mm，宽=X_max 0.28mm）
        assert pad1["defaultPad"]["width"] == pytest.approx(65.3543, abs=1e-3)
        assert pad1["defaultPad"]["height"] == pytest.approx(11.0236, abs=1e-3)
        # SMD 红线：零 hole 对象 / layerId 1 / plated true / groupId 数字 0
        assert pad1["hole"] == {"holeType": "ROUND", "width": 0, "height": 0}
        assert pad1["layerId"] == 1 and pad1["plated"] is True
        assert pad1["groupId"] == 0
        assert pad1["topSolderExpansion"] is None  # null = 遵循设计规则

    def test_qfn56_epad_stencil_vias(self):
        fp = make_footprint_with_stencil(make_qfn56(), (4.0, 4.0))
        # web 模式需要钢网筋位信息才落在交叉处（无筋位时退化为中心单孔）
        fp.thermal_vias = solve_thermal_vias(4.0, 4.0, make_thermal_rule(),
                                             stencil=solve_stencil(4.0, 4.0))
        w = RecordStreamWriter()
        pad_ids = emit_footprint_doc(w, fp, footprint_uuid=FP_UUID, update_time=T)

        pads = rows_of_type(w.text(), "PAD")
        epad = next(p for p in pads if p["num"] == "57")
        # EPAD 负助焊扩展：topPasteExpansion = -half（mil），自动锡膏收缩至 0
        assert epad["topPasteExpansion"] == pytest.approx(-78.7402, abs=1e-3)
        assert epad["bottomPasteExpansion"] == pytest.approx(-78.7402, abs=1e-3)
        assert set(pad_ids) >= {"57"}

        # Layer 7 分块钢网：3×3 = 9 条 FILL，path 嵌套二维数组、"R" 锚点 = 左上角
        fills = rows_of_type(w.text(), "FILL")
        assert len(fills) == 9
        assert all(f["layerId"] == 7 for f in fills)
        ap = fp.stencil_apertures[0]
        expect = [["R",
                   round_mil(mm_to_mil(ap.center_x_mm - ap.width_mm / 2)),
                   round_mil(mm_to_mil(ap.center_y_mm + ap.height_mm / 2)),
                   round_mil(mm_to_mil(ap.width_mm)),
                   round_mil(mm_to_mil(ap.height_mm)), 0, 0]]
        assert fills[0]["path"] == expect

        # 散热过孔：web 模式 4 颗，孔径/孔环 mil；当 via.net 为空时自动继承 EPAD 网络防间距误报
        vias = rows_of_type(w.text(), "VIA")
        assert len(vias) == 4
        assert vias[0]["holeDiameter"] == pytest.approx(mm_to_mil(0.30), abs=1e-3)
        assert vias[0]["viaDiameter"] == pytest.approx(mm_to_mil(0.55), abs=1e-3)
        assert vias[0]["viaType"] == "NORMAL"

        fp_unnamed_via = fp.model_copy(deep=True)
        fp_unnamed_via.thermal_vias[0].net = ""
        w2 = RecordStreamWriter()
        emit_footprint_doc(w2, fp_unnamed_via, footprint_uuid=FP_UUID, update_time=T,
                           net_by_pad_number={"57": "EPAD_GND"})
        assert rows_of_type(w2.text(), "VIA")[0]["netName"] == "EPAD_GND"

    def test_silk_courtyard_pin1_marker(self):
        fp = solve_footprint(make_lqfp48())
        w = RecordStreamWriter()
        emit_footprint_doc(w, fp, footprint_uuid=FP_UUID, update_time=T)
        polys = parse_rows(w.text())
        silk = [(h, b) for h, b in polys
                if h["type"] == "POLY" and b["layerId"] == 3]
        courtyard = [(h, b) for h, b in polys
                     if h["type"] == "POLY" and b["layerId"] == 48]
        assert silk and courtyard
        # 每条 POLY 都必须带 "L" 线段指令，且闭合多边形首尾点相同
        for _, b in silk + courtyard:
            path = b["path"]
            assert path[2] == "L", f"TPcbPoly.path 缺少 'L' 指令: {path}"
            assert path[0] == path[-2] and path[1] == path[-1]
        # 单独找出 Pin 1 三角（4 顶点 / 9 元素含 "L"）并校验全部顶点距 marker 中心 <= 0.6mm
        assert fp.pin1_marker_mm is not None
        mx, my = fp.pin1_marker_mm
        mx_mil, my_mil = mm_to_mil(mx), mm_to_mil(my)
        tol_mil = mm_to_mil(0.6)
        triangles = [b for _, b in silk if len(b["path"]) == 9]
        assert len(triangles) == 1, "丝印层应有且仅有 1 条 Pin 1 标识三角（9 元素）"
        tri_path = triangles[0]["path"]
        coords = [tri_path[0], tri_path[1], *tri_path[3:]]
        pts = list(zip(coords[0::2], coords[1::2], strict=True))
        assert len(pts) == 4 and pts[0] == pts[-1]
        for px, py in pts:
            dist = ((px - mx_mil) ** 2 + (py - my_mil) ** 2) ** 0.5
            assert dist <= tol_mil, f"Pin1 三角顶点 ({px}, {py}) 偏离中心过远: {dist} mil"

    def test_open_polyline_respects_closed_false(self):
        fp = solve_footprint(make_lqfp48())
        fp.silkscreen = [PolylineGeom(
            layer="TOP_SILK", width_mm=0.15,
            points_mm=[(-1.0, 2.0), (1.0, 2.0), (1.0, 0.0)], closed=False)]
        fp.pin1_marker_mm = None
        w = RecordStreamWriter()
        emit_footprint_doc(w, fp, footprint_uuid=FP_UUID, update_time=T)
        silk = [b for h, b in parse_rows(w.text())
                if h["type"] == "POLY" and b["layerId"] == 3]
        assert len(silk) == 1
        path = silk[0]["path"]
        assert path[2] == "L"
        assert len(path) == 7  # 3 顶点 + 1 个 "L" 指令，未强行首尾闭合
        assert (path[0], path[1]) != (path[-2], path[-1])


# ---------------------------------------------------------------- emitter_device


class TestEmitterDevice:
    def test_device_doc_two_rows_no_canvas(self):
        w = RecordStreamWriter()
        emit_device_doc(w, device_uuid=DEV_UUID, title="ESP32-S3",
                        attributes={"Symbol": SYM_UUID, "Footprint": FP_UUID},
                        update_time=T)
        rows = parse_rows(w.text())
        assert [h["type"] for h, _ in rows] == ["DOCHEAD", "META"]
        assert not any(h["type"] == "CANVAS" for h, _ in rows)  # DEVICE 红线
        meta = rows[1][1]
        assert meta["title"] == "ESP32-S3"
        assert meta["attributes"]["Symbol"] == SYM_UUID


# ---------------------------------------------------------------- rule_injector


class TestRuleInjector:
    def test_track_rule_mil_one_to_one(self):
        chip = make_chip(make_qfn56())
        w = RecordStreamWriter()
        inject_pcb_rules(w, make_rules(), chip=chip, board_layers=2)
        rules = {h["id"]: b for h, b in parse_rows(w.text()) if h["type"] == "RULE"}
        track = rules['["RULE","TRACK","VBUS_TRACK"]']
        ctx = track["ruleContext"]
        assert ctx["unit"] == "mil"
        content = ctx["track"]["content"][0]
        # 0.5mm → 19.6850 mil；0.8mm → 31.4961 mil；盘上 1 unit = 1 mil（严禁 ÷10）
        assert content["stroMin"] == pytest.approx(19.685, abs=1e-3)
        assert content["stroDef"] == pytest.approx(31.4961, abs=1e-3)
        # RULE_TEMPLATE 单例行
        assert any(b.get("name") == "JLCPCB Capability(Two Layers Board)"
                   for b in rows_of_type(w.text(), "RULE_TEMPLATE"))

    def test_differ_entail_spelling_and_values(self):
        chip = make_chip(make_qfn56())
        w = RecordStreamWriter()
        inject_pcb_rules(w, make_rules(), chip=chip, board_layers=2)
        rules = {h["id"]: b for h, b in parse_rows(w.text()) if h["type"] == "RULE"}
        diff = rules['["RULE","DIFFER_ENTAIL","USB_DIFF"]']
        ctx = diff["ruleContext"]
        assert ctx["unit"] == "mil"
        assert ctx["stroWidth"]["content"][0]["stroDef"] == pytest.approx(9.8425, abs=1e-3)
        assert ctx["spacing"]["content"][0]["spacDef"] == pytest.approx(5.9055, abs=1e-3)
        assert ctx["differPairLenTolerMax"] == pytest.approx(39.3701, abs=1e-3)
        assert ctx["toleranceUnit"] == "mil"

    def test_rule_selectors_ids_and_parent(self):
        chip = make_chip(make_qfn56())
        w = RecordStreamWriter()
        inject_pcb_rules(w, make_rules(), chip=chip, board_layers=2)
        sels = {h["id"]: b for h, b in parse_rows(w.text())
                if h["type"] == "RULE_SELECTOR"}
        track_sel = sels['["RULE_SELECTOR",["NET","VBUS"]]']
        assert track_sel["ruleKeyValue"] == {"TRACK": "VBUS_TRACK"}
        diff_sel = sels['["RULE_SELECTOR",["DIFF_PAIR","USB_DIFF"]]']
        assert diff_sel["ruleKeyValue"] == {"DIFFER_ENTAIL": "USB_DIFF"}
        assert "parent" not in diff_sel  # 4.1.148+ SCHEMA_TYPE 兼容：省略非必需 parent 键

    def test_net_rows_differential_flags(self):
        chip = make_chip(make_qfn56())
        w = RecordStreamWriter()
        inject_pcb_rules(w, make_rules(), chip=chip, board_layers=2)
        nets = {h["id"]: b for h, b in parse_rows(w.text()) if h["type"] == "NET"}
        assert '["NET",""]' in nets  # 空名网络必须存在
        p19 = nets['["NET","P19"]']
        p20 = nets['["NET","P20"]']
        assert p19["differentialName"] == "USB_DIFF" and p19["isPositiveNet"] is True
        assert p20["differentialName"] == "USB_DIFF" and p20["isPositiveNet"] is False
        assert nets['["NET","VBUS"]']["differentialName"] is None

    def test_region_prohibit_positive_width(self):
        chip = make_chip(make_qfn56())
        w = RecordStreamWriter()
        inject_pcb_rules(w, make_rules(), chip=chip, board_layers=2)
        regions = rows_of_type(w.text(), "REGION")
        assert len(regions) == 1
        r = regions[0]
        assert r["regionType"] == "PROHIBIT"
        assert r["width"] == 2 and r["width"] > 0  # 静默丢弃红线
        assert r["prohibitType"] == ["TRACK", "VIA"]
        # clearance 3mm → 以板原点为中心 6×6mm 区域；"R" 锚点 = 左上角 (min-x, max-y)
        half = mm_to_mil(3.0)
        assert r["path"] == [["R", pytest.approx(-half, abs=1e-3),
                             pytest.approx(half, abs=1e-3),
                             pytest.approx(2 * half, abs=1e-3),
                             pytest.approx(2 * half, abs=1e-3), 0, 0]]

    def test_differential_pair_rows_go_to_ecfg(self):
        chip = make_chip(make_qfn56())
        pcb_w = RecordStreamWriter()
        inject_pcb_rules(pcb_w, make_rules(), chip=chip, board_layers=2)
        # DIFFERENTIAL_PAIR 绝不出现在 PCB 域（TYPE_NOT_IN_DOC 红线）
        assert not rows_of_type(pcb_w.text(), "DIFFERENTIAL_PAIR")
        ecfg_w = RecordStreamWriter()
        n = ecfg_differential_pair_rows(ecfg_w, result=inject_pcb_rules(
            RecordStreamWriter(), make_rules(), chip=chip, board_layers=2))
        assert n == 1
        pairs = {h["id"]: b for h, b in parse_rows(ecfg_w.text())
                 if h["type"] == "DIFFERENTIAL_PAIR"}
        assert pairs['["DIFFERENTIAL_PAIR","USB_DIFF"]'] == {
            "positiveNet": "P19", "negativeNet": "P20"}

    def test_diff_pair_unknown_pin_fails_loud(self):
        chip = make_chip(make_qfn56())
        rules = make_rules(diff_pair_rules=[DiffPairRule(
            pair_name="USB_DIFF", pos_pin="999", neg_pin="20", impedance_ohm=90,
            trace_width_mm=0.25, spacing_mm=0.15, max_skew_mm=1.0, evidence_page=80)])
        w = RecordStreamWriter()
        with pytest.raises(ValueError, match="999"):
            inject_pcb_rules(w, rules, chip=chip, board_layers=2)

    def test_tier3_attributes_and_inject_result(self):
        chip = make_chip(make_qfn56())
        w = RecordStreamWriter()
        result = inject_pcb_rules(w, make_rules(), chip=chip, board_layers=2)
        assert "PinSeal.Tier3.Decoupling" in result.tier3_attributes
        decoupling = json.loads(result.tier3_attributes["PinSeal.Tier3.Decoupling"])
        assert decoupling[0]["cap_value"] == "100nF"
        assert decoupling[0]["evidence_page"] == 20
        strapping = json.loads(result.tier3_attributes["PinSeal.Tier3.Strapping"])
        assert strapping[0]["pin_name"] == "IO0"
        assert result.track_rules[0]["name"] == "VBUS_TRACK"
        assert result.diff_rules[0]["pair"] == "USB_DIFF"

    def test_duplicate_nets_and_selectors_deduplicated(self):
        """重复网络名（同网多条规则 / 电源规则撞差分网 / GND 撞散热过孔）不得产出重复 ID。"""
        chip = make_chip(make_qfn56())
        rules = make_rules(
            power_track_rules=[
                PowerTrackRule(net_pattern="GND", min_width_mm=0.4, default_width_mm=0.6,
                               max_current_a=2.0, evidence_page=60),
                PowerTrackRule(net_pattern="GND", min_width_mm=0.5, default_width_mm=0.8,
                               max_current_a=3.0, evidence_page=61),
                PowerTrackRule(net_pattern="P19", min_width_mm=0.25, default_width_mm=0.25,
                               max_current_a=0.5, evidence_page=62),
            ],
            thermal_via_rule=make_thermal_rule(),
        )
        w = RecordStreamWriter()
        inject_pcb_rules(w, rules, chip=chip, board_layers=2, extra_nets=["GND", "P19", "P20"])
        rows = parse_rows(w.text())
        for row_type in ("NET", "RULE", "RULE_SELECTOR"):
            ids = [h["id"] for h, _ in rows if h["type"] == row_type]
            assert len(ids) == len(set(ids)), f"{row_type} 出现重复 id: {ids}"
        # 差分网 P19 在去重后保留差分极性标记
        nets = {h["id"]: b for h, b in rows if h["type"] == "NET"}
        assert nets['["NET","P19"]']["differentialName"] == "USB_DIFF"
        assert nets['["NET","P19"]']["isPositiveNet"] is True
        assert '["NET","GND"]' in nets


# ---------------------------------------------------------------- project_builder


class TestProjectBuilder:
    def test_files_exist_and_no_crlf(self, tmp_path):
        result = build_case1(tmp_path)
        for path in (result.paths.eprj3, result.paths.esch2, result.paths.ecfg,
                     result.paths.epcb2):
            assert path.is_file()
            raw = path.read_bytes()
            assert b"\r" not in raw, f"{path.name} 含 CR（容器红线：纯 LF）"
        # 末行不带 |（红线）
        for path in (result.paths.esch2, result.paths.ecfg, result.paths.epcb2):
            assert not path.read_text(encoding="utf-8").endswith("|")

    def test_doc_embed_order(self, tmp_path):
        result = build_case1(tmp_path)
        sch_docs = [b["docType"] for h, b in parse_rows(
            result.paths.esch2.read_text(encoding="utf-8"))
            if h["type"] == "DOCHEAD"]
        assert sch_docs == ["SYMBOL", "DEVICE", "SCH_PAGE"]  # 主文档必须在最后
        pcb_docs = [b["docType"] for h, b in parse_rows(
            result.paths.epcb2.read_text(encoding="utf-8")) if h["type"] == "DOCHEAD"]
        assert pcb_docs == ["FOOTPRINT", "DEVICE", "PCB"]

    def test_device_docs_have_no_canvas(self, tmp_path):
        result = build_case1(tmp_path)
        for text in (result.paths.esch2.read_text(encoding="utf-8"),
                     result.paths.epcb2.read_text(encoding="utf-8")):
            saw_device = False
            for h, b in parse_rows(text):
                if h["type"] == "DOCHEAD":
                    saw_device = b["docType"] == "DEVICE"
                elif saw_device and h["type"] == "CANVAS":
                    raise AssertionError("DEVICE 文档携带 CANVAS（红线）")

    def test_esch2_component_per_part_with_designator(self, tmp_path):
        chip = make_chip(make_lqfp48())
        symbol = build_symbol_layout(chip.pin_table, chip.part_number)
        result = build_case1(tmp_path)
        text = result.paths.esch2.read_text(encoding="utf-8")
        rows = parse_rows(text)
        comps = [(h["id"], b) for h, b in rows if h["type"] == "COMPONENT"]
        parts = rows_of_type(text, "PART")
        assert len(comps) == len(parts) == 5  # 多部件语义：每 Unit 一条 COMPONENT
        comp_by_id = dict(comps)
        designators = [b for h, b in rows
                       if h["type"] == "ATTR" and b.get("key") == "Designator"
                       and b.get("parentId") in comp_by_id]
        assert len(designators) == 5
        assert {d["value"] for d in designators} == {"U1"}  # 多部件共用位号
        # 位号位于每个组件本体正上方，与归零后的局部边界一致
        layouts = [layout_unit_local(u) for u in symbol.units]
        for (cid, comp), layout in zip(comps, layouts, strict=True):
            desig = next(d for d in designators if d["parentId"] == cid)
            assert desig["x"] == pytest.approx(comp["x"] + layout.body_left, abs=1e-6)
            assert desig["y"] > comp["y"] + layout.body_top
            dev = json.loads(comp["attrs"]["DeviceName"])
            assert dev["uuid"] == result.uuids.device
        # 同一多部件器件各 COMPONENT 共享同一 Unique ID，与 PCB 侧对齐
        unique_ids = [b for h, b in rows
                      if h["type"] == "ATTR" and b.get("key") == "Unique ID"
                      and b.get("parentId") in comp_by_id]
        assert len(unique_ids) == 5
        pcb_comp = rows_of_type(result.paths.epcb2.read_text(encoding="utf-8"), "COMPONENT")[0]
        assert {u["value"] for u in unique_ids} == {pcb_comp["attrs"]["Unique ID"]}

    def test_epcb2_component_and_pad_nets(self, tmp_path):
        result = build_case2(tmp_path)
        text = result.paths.epcb2.read_text(encoding="utf-8")
        comp = rows_of_type(text, "COMPONENT")
        assert len(comp) == 1
        comp_id = next(h["id"] for h, _ in parse_rows(text)
                       if h["type"] == "COMPONENT")
        # 伴随 ATTR（COMPANION_MISSING 红线），PCB 域用历史拼写 groupID（大写 D）
        desig = [b for h, b in parse_rows(text)
                 if h["type"] == "ATTR" and b.get("parentId") == comp_id]
        assert len(desig) == 1 and desig[0]["groupID"] == 0
        assert desig[0]["value"] == "U1"
        # PAD_NET：差分 19/20 + EPAD 57（id = ["PAD_NET", 元件id, 焊盘号, 封装PAD图元id]）
        pad_nets = {h["id"]: b for h, b in parse_rows(text)
                    if h["type"] == "PAD_NET"}
        by_num = {json.loads(pid)[2]: b for pid, b in pad_nets.items()}
        assert by_num["19"]["padNet"] == "P19"
        assert by_num["20"]["padNet"] == "P20"
        assert by_num["57"]["padNet"] == "GND"
        assert all(json.loads(pid)[1] == comp_id for pid in pad_nets)

    def test_differential_pair_in_ecfg_only(self, tmp_path):
        result = build_case2(tmp_path)
        ecfg_pairs = rows_of_type(
            result.paths.ecfg.read_text(encoding="utf-8"), "DIFFERENTIAL_PAIR")
        assert len(ecfg_pairs) == 1
        assert ecfg_pairs[0] == {"positiveNet": "P19", "negativeNet": "P20"}
        assert not rows_of_type(
            result.paths.epcb2.read_text(encoding="utf-8"), "DIFFERENTIAL_PAIR")
        # .ecfg 无 CANVAS（SCH 红线）
        assert not any(h["type"] == "CANVAS" for h, _ in parse_rows(
            result.paths.ecfg.read_text(encoding="utf-8")))

    def test_project_descriptor_references(self, tmp_path):
        result = build_case1(tmp_path)
        desc = json.loads(result.paths.eprj3.read_text(encoding="utf-8"))
        assert desc["name"] == "STM32G431CBT6"
        assert desc["format"] == "folder"
        assert desc["default_sheet"] == result.uuids.sheet
        assert result.uuids.schematic in desc["profile"]["schematics"]
        assert result.uuids.pcb in desc["profile"]["pcbs"]
        assert result.uuids.board in desc["profile"]["boards"]
        # 容器 DOCHEAD uuid 与描述符一致
        esch2 = result.paths.esch2.read_text(encoding="utf-8")
        doc_uuids = [b["uuid"] for h, b in parse_rows(esch2)
                     if h["type"] == "DOCHEAD"]
        assert result.uuids.symbol in doc_uuids
        assert result.uuids.device in doc_uuids
        assert result.uuids.sheet in doc_uuids

    def test_rules_manifest_three_tiers(self, tmp_path):
        build_case2(tmp_path)
        manifest = json.loads(
            (tmp_path / "case02" / "rules_manifest.json").read_text(encoding="utf-8"))
        t1 = manifest["tier1_native_drc"]
        kinds = {e["kind"] for e in t1}
        assert kinds == {"TRACK", "DIFFER_ENTAIL", "REGION_PROHIBIT"}
        track = next(e for e in t1 if e["kind"] == "TRACK")
        assert track["min_width_mm"] == 0.5 and track["evidence_page"] == 60
        diff = next(e for e in t1 if e["kind"] == "DIFFER_ENTAIL")
        assert diff["impedance_ohm"] == 90
        t2 = manifest["tier2_geometry"]
        assert {e["kind"] for e in t2} == {"STENCIL_APERTURES", "THERMAL_VIAS"}
        stencil = next(e for e in t2 if e["kind"] == "STENCIL_APERTURES")
        assert stencil["count"] == 9
        vias = next(e for e in t2 if e["kind"] == "THERMAL_VIAS")
        assert vias["count"] == 4 and vias["mode"] == "web_placed_or_tented_2l4l"
        assert vias["board_layers"] == 2
        t3 = manifest["tier3_metadata_audit"]
        assert {e["kind"] for e in t3} == {"DECOUPLING", "STRAPPING"}
        # 诚实声明：Tier 3 非原生 DRC
        assert any("非" in n and "verify" in n for n in manifest["notes"])

    def test_tier3_attributes_land_in_both_devices_and_sch_page(self, tmp_path):
        """回归测试：双端 DEVICE META 与 SCH_PAGE 注释均真实落盘 Tier 3 元数据。"""
        result = build_case2(tmp_path)
        for path in (result.paths.esch2, result.paths.epcb2):
            rows = parse_rows(path.read_text(encoding="utf-8"))
            device_metas = []
            in_device = False
            for h, b in rows:
                if h["type"] == "DOCHEAD":
                    in_device = b["docType"] == "DEVICE"
                elif in_device and h["type"] == "META":
                    device_metas.append(b)
            assert len(device_metas) == 1
            attrs = device_metas[0]["attributes"]
            assert TIER3_DECOUPLING_KEY in attrs and TIER3_STRAPPING_KEY in attrs
            dec = json.loads(attrs[TIER3_DECOUPLING_KEY])
            strap = json.loads(attrs[TIER3_STRAPPING_KEY])
            assert dec[0]["cap_value"] == "100nF" and dec[0]["evidence_page"] == 20
            assert strap[0]["pin_name"] == "IO0" and strap[0]["evidence_page"] == 15

        sch_rows = parse_rows(result.paths.esch2.read_text(encoding="utf-8"))
        notes = [b for h, b in sch_rows
                 if h["type"] == "ATTR" and b.get("key") == TIER3_NOTE_KEY]
        assert len(notes) == 1
        assert notes[0]["valueVisible"] is True
        assert "100nF" in notes[0]["value"] and "IO0" in notes[0]["value"]

    def test_pcb_layout_inside_board_and_no_keepout_overlap(self, tmp_path):
        """回归测试：封装（含 Courtyard 与 Pin1 三角）与禁布区 100% 落在板内且互不重叠。"""
        for builder, pkg_fn in ((build_case1, make_lqfp48), (build_case2, make_qfn56)):
            result = builder(tmp_path)
            fp = solve_footprint(pkg_fn())
            text = result.paths.epcb2.read_text(encoding="utf-8")
            rows = parse_rows(text)
            outline = next(b for h, b in rows
                           if h["type"] == "POLY" and b.get("polyType") == "BOARD_OUTLINE")
            coords = [outline["path"][0], outline["path"][1], *outline["path"][3:]]
            board_min_x = min(coords[0::2])
            board_max_x = max(coords[0::2])
            board_min_y = min(coords[1::2])
            board_max_y = max(coords[1::2])

            comp = rows_of_type(text, "COMPONENT")[0]
            cx, cy = comp["x"], comp["y"]
            # 封装全包络（Courtyard + Pin1 三角半径 0.40mm）
            xs = [-fp.courtyard_x_mm, fp.courtyard_x_mm]
            ys = [-fp.courtyard_y_mm, fp.courtyard_y_mm]
            if fp.pin1_marker_mm is not None:
                mx, my = fp.pin1_marker_mm
                xs.extend((mx - 0.40, mx + 0.40))
                ys.extend((my - 0.40, my + 0.40))
            c_min_x = cx + mm_to_mil(min(xs))
            c_max_x = cx + mm_to_mil(max(xs))
            c_min_y = cy + mm_to_mil(min(ys))
            c_max_y = cy + mm_to_mil(max(ys))

            assert board_min_x < c_min_x and c_max_x < board_max_x
            assert board_min_y < c_min_y and c_max_y < board_max_y

            for region in rows_of_type(text, "REGION"):
                _, rx, ry_top, rw, rh, _, _ = region["path"][0]
                r_min_x, r_max_x = rx, rx + rw
                r_min_y, r_max_y = ry_top - rh, ry_top
                assert board_min_x < r_min_x and r_max_x < board_max_x
                assert board_min_y < r_min_y and r_max_y < board_max_y
                # 互不重叠（X 或 Y 轴严格分离）
                separated = (
                    c_max_x < r_min_x or r_max_x < c_min_x
                    or c_max_y < r_min_y or r_max_y < c_min_y
                )
                assert separated, f"封装 [{c_min_x},{c_max_x}] 与禁布区 [{r_min_x},{r_max_x}] 重叠"

    def test_build_project_injects_rules_once(self, monkeypatch, tmp_path):
        """回归测试：project_builder 只调用一次 inject_pcb_rules（消除哑元空跑）。"""
        import pinseal.eda.project_builder as pb

        calls = 0
        orig = pb.inject_pcb_rules

        def spy(*args, **kwargs):
            nonlocal calls
            calls += 1
            return orig(*args, **kwargs)

        monkeypatch.setattr(pb, "inject_pcb_rules", spy)
        build_case2(tmp_path)
        assert calls == 1

    def test_eda_public_exports(self):
        """回归测试：pinseal.eda 导出全部 Phase 3 公开符号与 validate_format 别名。"""
        assert validate_format is format_validate
        for obj in (BuildResult, ProjectPaths, ProjectUuids, build_project,
                    FormatValidateResult, HeadlessDrcResult, run_headless_drc):
            assert obj is not None

