"""Phase 0.5 真机 `.eprj3` 格式与 GUI 可行性探针（Spike）。

生成一个最小但覆盖 5 类高风险图元的探针工程，并可选地用本机
`lceda-pro` CLI 做离线 `format validate` + 真机 headless 会话校验。

用法（Phase 0.5 验收命令）:
    python scripts/spike_eprj3_probe.py --out tmp/spike_probe --verify-cli

覆盖的高风险图元（方案 2.2 红线逐条落实）:
  1. 极简 4 脚 SYMBOL + DEVICE + SCH_PAGE（P1.esch2）;
  2. 极简 QFN-16 封装：SMD PAD ×16 + 中央 EPAD + layerId 7 的 2x2 分块钢网 FILL
     + 1 颗散热 VIA + Layer 3 丝印 POLY + Layer 48 Courtyard POLY;
  3. ERuleType.DIFFER_ENTAIL RULE + RULE_SELECTOR + DIFFERENTIAL_PAIR + NET 差分对;
  4. ERuleType.TRACK RULE + RULE_SELECTOR;
  5. TPcbRegion 禁布区（regionType PROHIBIT, width > 0）。

注意：本脚本属 Phase 0.5 探针，**不是** Phase 3 的通用发射器；
结构允许硬编码，所有「实测发现的格式红线」沉淀到 docs/lceda_4.1.140_spike_findings.md。
"""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------- 常量与 uuid

CLIENT = "0f1e2d3c4b5a6978"          # 16-hex 客户端标识
OWNER = "11223344556677889900112233445566"  # 32-hex 工程所有者
SYM_UUID = "a1b2c3d4e5f60718"        # SYMBOL 文档 uuid
FP_UUID = "b2c3d4e5f6071829"         # FOOTPRINT 文档 uuid
DEV_UUID = "c3d4e5f60718293a"        # DEVICE 文档 uuid
SCH_UUID = "d4e5f6071829a34b"        # SCH 文档 uuid（.ecfg）
SHEET_UUID = "e5f6071829a34b5c"      # SCH_PAGE 文档 uuid（P1）
PCB_UUID = "f6071829a34b5c6d"        # PCB 主文档 uuid
BOARD_UUID = "0718293a4b5c6d7e"      # 板子 uuid

PART_ID = "aa00000000000010"
COMP_SCH_ID = "cc00000000000001"
COMP_PCB_ID = "cc00000000000003"
REGION_ID = "dd00000000000001"
BOARD_POLY_ID = "dd00000000000002"
VIA_ID = "aa00000000000021"
SILK_POLY_ID = "aa00000000000031"
COURTYARD_POLY_ID = "aa00000000000032"

EDIT_VERSION = "4.1.140"
BASE_TIME = 1797000000000  # 探针固定时间戳（ms）

MM = 1000.0 / 25.4  # 1 mm 的 mil 数 ≈ 39.37

# QFN-16 几何（mil；PCB/封装域坐标与尺寸一律 mil，Y-up）
BODY = 3.0 * MM          # 3 mm  body   ≈ 118.11
PITCH = 0.5 * MM         # 0.5 mm pitch ≈ 19.685
PAD_L = 0.8 * MM         # 焊盘外延长度 ≈ 31.5
PAD_W = 0.25 * MM        # 焊盘宽度     ≈ 9.84
PAD_TUCK = 0.15 * MM     # 焊盘内缘收进本体量 ≈ 5.91（避免焊盘悬在体外）
EPAD = 1.2 * MM          # 中央散热焊盘 ≈ 47.24
COURT = 2.0 * MM         # Courtyard 半宽 ≈ 78.74

# 2x2 分块钢网窗口（IPC-7525 windowpane）：18x18 mil，中心 4 mil 筋位
WIN = 18.0
WIN_HALF = 20.0  # 窗口外沿半径（含筋位）

TRACK_RULE_NAME = "probeTrack"
DIFF_RULE_NAME = "probeDiffPair"
DIFF_PAIR_NAME = "USB_DIFF"


# ---------------------------------------------------------------- 行格式写入器

class ContainerWriter:
    """`.esch2` / `.epcb2` 容器行流：纯 LF；除最后一行外每行末尾带 `|`。"""

    def __init__(self) -> None:
        self._ticket = 0
        self._lines: list[str] = []

    def next_ticket(self) -> int:
        self._ticket += 1
        return self._ticket

    def row(self, row_type: str, body: dict, row_id: str | None = None,
            ticket: int | None = None) -> None:
        head: dict = {"type": row_type, "ticket": ticket or self.next_ticket()}
        if row_id is not None:
            head["id"] = row_id
        self._lines.append(f"{json.dumps(head, ensure_ascii=False)}||"
                           f"{json.dumps(body, ensure_ascii=False, separators=(',', ':'))}|")

    def dochead(self, doc_type: str, uuid: str, update_time: int) -> None:
        body = {
            "docType": doc_type,
            "client": CLIENT,
            "uuid": uuid,
            "updateTime": update_time,
            "version": str(update_time),
            "editVersion": EDIT_VERSION,
            "user": {},
        }
        self.row("DOCHEAD", body, ticket=self.next_ticket())

    def text(self) -> str:
        # 红线：除最后一行外每行末尾带 `|`，最后一行不带
        return "\n".join(self._lines).rstrip("|")


def meta_row(w: ContainerWriter, body: dict) -> None:
    w.row("META", body, row_id="META")


def canvas_sch(w: ContainerWriter) -> None:
    # 简化版 CANVAS（SCH_PAGE / SYMBOL）：本地格式带 yAxisDirection:"up"
    w.row("CANVAS", {"originX": 0, "originY": 0, "yAxisDirection": "up"},
          row_id="CANVAS")


def canvas_pcb(w: ContainerWriter) -> None:
    # 完整版 CANVAS（PCB / FOOTPRINT）：数值口径照抄真机样本（grid/snap 写盘 ×10 口径）
    w.row("CANVAS", {
        "originX": 0, "originY": 0, "unit": "mil",
        "gridXSize": 100, "gridYSize": 100,
        "snapXSize": 0.5, "snapYSize": 0.5,
        "altSnapXSize": 1, "altSnapYSize": 1,
        "gridType": "NONE", "multiGridType": "NONE", "multiGridRatio": 5,
        "highlightValue": 0.5, "layerBrightness": "NORMAL",
    }, row_id="CANVAS")


LAYER_SET = (  # (layerId, layerType, layerName, color) —— 照抄真机封装文档层配置
    (1, "TOP", "Top Layer", "#ff0000"),
    (2, "BOTTOM", "Bottom Layer", "#0000ff"),
    (3, "TOP_SILK", "Top Silkscreen Layer", "#ffcc00"),
    (4, "BOT_SILK", "Bottom Silkscreen Layer", "#66cc33"),
    (7, "TOP_PASTE_MASK", "Top Paste Mask Layer", "#808080"),
    (8, "BOT_PASTE_MASK", "Bottom Paste Mask Layer", "#800000"),
    (5, "TOP_SOLDER_MASK", "Top Solder Mask Layer", "#800080"),
    (6, "BOT_SOLDER_MASK", "Bottom Solder Mask Layer", "#aa00ff"),
    (57, "OTHER", "Ratline Layer", "#6464ff"),
    (11, "OUTLINE", "Board Outline Layer", "#ff00ff"),
    (12, "MULTI", "Multi-Layer", "#ffffff"),
    (13, "DOCUMENT", "Document Layer", "#ffffff"),
    (48, "COMPONENT_SHAPE", "Component Shape Layer", "#ffffff"),
    (9, "TOP_ASSEMBLY", "Top Assembly Layer", "#ffffff"),
)


def layer_rows(w: ContainerWriter) -> None:
    for layer_id, layer_type, layer_name, color in LAYER_SET:
        body = {
            "layerType": layer_type, "layerName": layer_name,
            "use": True, "show": True, "locked": False,
            "activeColor": color, "activateTransparency": 1,
            "inactiveColor": color, "inactiveTransparency": 1,
        }
        w.row("LAYER", body, row_id=json.dumps(["LAYER", layer_id], separators=(",", ":")))


# ---------------------------------------------------------------- 文档构建

def build_symbol_doc(w: ContainerWriter) -> None:
    """极简 4 脚 SYMBOL（docType=2 PART 元件）。"""
    w.dochead("SYMBOL", SYM_UUID, BASE_TIME + 1)
    meta_row(w, {"title": "QFN16_Probe_Sym", "description": "Phase 0.5 探针符号",
                 "tags": ["探针"], "docType": 2, "source": ""})
    canvas_sch(w)
    w.row("PART", {"BBOX": [-30.0, -45.0, 30.0, 45.0], "title": ""}, row_id=PART_ID)

    z = 1
    for key, value in (("Symbol", SYM_UUID), ("Designator", "U?")):
        w.row("ATTR", {
            "partId": PART_ID, "groupId": "", "locked": False, "zIndex": z,
            "parentId": PART_ID, "key": key, "value": value,
            "keyVisible": False, "valueVisible": False,
            "x": None, "y": None, "rotation": 0,
            "color": None, "fillColor": None, "fontFamily": None, "fontSize": None,
            "strikeout": False, "underline": False, "italic": False, "fontWeight": False,
            "align": "LEFT_BOTTOM", "version": "2.0", "yAxisDirection": "up",
        }, row_id=f"bb0000000000000{z}")
        z += 1

    w.row("RECT", {
        "partId": PART_ID, "groupId": "", "locked": False, "zIndex": z,
        "dotX1": -20.0, "dotY1": 40.0, "dotX2": 20.0, "dotY2": -40.0,
        "radiusX": 0, "radiusY": 0, "rotation": 0,
        "strokeColor": None, "strokeStyle": None, "fillColor": None,
        "strokeWidth": None, "fillStyle": None, "yAxisDirection": "up",
    }, row_id="bb00000000000003")
    z += 1

    pin_y = (15.0, 5.0, -5.0, -15.0)
    attr_id = 4
    for idx, y in enumerate(pin_y, start=1):
        pin_id = f"aa0000000000000{idx}"
        w.row("PIN", {
            "partId": PART_ID, "groupId": "", "locked": False, "zIndex": z,
            "display": True, "x": -30.0, "y": y, "length": 10.0, "rotation": 0,
            "color": None, "pinShape": "NONE", "yAxisDirection": "up",
        }, row_id=pin_id)
        z += 1
        for key, value, dx, dy in (
            ("Pin Name", f"P{idx}", 8.0, 1.0),
            ("Pin Number", str(idx), 5.0, 2.0),
            ("Pin Type", "Undefined", -30.0, 0.0),
        ):
            w.row("ATTR", {
                "partId": PART_ID, "groupId": "", "locked": False, "zIndex": z,
                "parentId": pin_id, "key": key, "value": value,
                "keyVisible": False, "valueVisible": True,
                "x": -30.0 + dx, "y": y + dy, "rotation": 0,
                "color": None, "fillColor": None, "fontFamily": None, "fontSize": None,
                "strikeout": False, "underline": False, "italic": False, "fontWeight": False,
                "align": "LEFT_BOTTOM", "version": "2.0", "yAxisDirection": "up",
            }, row_id=f"bb000000000000{attr_id:02d}")
            attr_id += 1
            z += 1


def build_device_doc(w: ContainerWriter, update_time: int) -> None:
    """DEVICE 元数据文档（DOCHEAD + META 两行，不写 CANVAS）。"""
    w.dochead("DEVICE", DEV_UUID, update_time)
    meta_row(w, {
        "title": "QFN16_Probe",
        "tags": ["探针"],
        "source": "",
        "images": [],
        "attributes": {
            "Symbol": SYM_UUID,
            "Footprint": FP_UUID,
            "Designator": "U?",
            "Convert to PCB": "yes",
            "Add into BOM": "yes",
            "Name": "QFN16_Probe",
            "Manufacturer Part": "QFN16-PROBE-X",
        },
    })


def build_sch_page_doc(w: ContainerWriter, update_time: int) -> None:
    """SCH_PAGE 主文档（P1）：META + CANVAS + 1 个 COMPONENT。"""
    w.dochead("SCH_PAGE", SHEET_UUID, update_time)
    meta_row(w, {"title": "P1", "schematic": SCH_UUID, "source": "", "zIndex": None})
    canvas_sch(w)
    w.row("COMPONENT", {
        "partId": PART_ID, "x": 1000.0, "y": 1000.0, "rotation": 0, "isMirror": False,
        "attrs": {
            "Footprints": "[]",
            "Devices": "[]",
            "DeviceName": json.dumps(
                {"name": "QFN16_Probe", "uuid": DEV_UUID, "source": ""},
                separators=(",", ":")),
            "FootprintName": None,
        },
        "zIndex": None, "yAxisDirection": "up",
    }, row_id=COMP_SCH_ID)
    # COMPONENT 与 ATTR 同生命周期：伴随位号 ATTR（避免 COMPANION_MISSING）
    w.row("ATTR", {
        "groupId": "", "locked": False, "zIndex": 1,
        "parentId": COMP_SCH_ID, "key": "Designator", "value": "U1",
        "keyVisible": False, "valueVisible": True,
        "x": 1060.0, "y": 1040.0, "rotation": 0,
        "color": None, "fillColor": None, "fontFamily": None, "fontSize": None,
        "strikeout": False, "underline": False, "italic": False, "fontWeight": False,
        "align": "LEFT_BOTTOM", "version": "2.0", "yAxisDirection": "up",
    }, row_id="cc00000000000002")


def _smd_pad(w: ContainerWriter, num: str, cx: float, cy: float,
             width: float, height: float, z: int) -> None:
    w.row("PAD", {
        "groupId": 0, "netName": "", "layerId": 1, "num": num,
        "centerX": cx, "centerY": cy, "padAngle": 0,
        "hole": {"holeType": "ROUND", "width": 0, "height": 0},
        "defaultPad": {"padType": "RECT", "width": width, "height": height, "radius": 0},
        "specialPad": [],
        "padOffsetX": 0, "padOffsetY": 0, "relativeAngle": 0,
        "plated": True, "padType": "NORMAL",
        "topSolderExpansion": None, "bottomSolderExpansion": None,
        "topPasteExpansion": None, "bottomPasteExpansion": None,
        "connectMode": None, "spokeSpace": None, "spokeWidth": None, "spokeAngle": None,
        "padLen": 0, "locked": False, "zIndex": z,
    }, row_id=f"ee000000000000{int(num):02d}")


def build_footprint_doc(w: ContainerWriter) -> None:
    """极简 QFN-16 封装：16 SMD + EPAD + Layer7 分块钢网 + 散热 VIA + 丝印 + Courtyard。"""
    w.dochead("FOOTPRINT", FP_UUID, BASE_TIME + 3)
    meta_row(w, {"title": "QFN16_Probe_1", "description": "Phase 0.5 探针封装",
                 "tags": ["探针"], "source": ""})
    canvas_pcb(w)
    layer_rows(w)
    w.row("ACTIVE_LAYER", {"layerId": 1}, row_id="ACTIVE_LAYER")

    z = 1
    half = BODY / 2
    pins: list[tuple[str, float, float, float, float]] = []
    seq = 1
    pad_c = half + PAD_L / 2 - PAD_TUCK   # 焊盘中心距原点：内缘收进本体 0.15mm
    left_x = -pad_c
    right_x = pad_c
    top_y = pad_c
    bot_y = -pad_c
    centers = (-(1.5 * PITCH), -(0.5 * PITCH), 0.5 * PITCH, 1.5 * PITCH)
    for y in reversed(centers):                         # 1-4 左侧，上→下（Y-up 逆时针）
        pins.append((str(seq), left_x, y, PAD_L, PAD_W)); seq += 1
    for x in centers:                                   # 5-8 底侧，左→右
        pins.append((str(seq), x, bot_y, PAD_W, PAD_L)); seq += 1
    for y in centers:                                   # 9-12 右侧，下→上
        pins.append((str(seq), right_x, y, PAD_L, PAD_W)); seq += 1
    for x in reversed(centers):                         # 13-16 顶侧，右→左
        pins.append((str(seq), x, top_y, PAD_W, PAD_L)); seq += 1
    for num, cx, cy, pw, ph in pins:
        _smd_pad(w, num, cx, cy, pw, ph, z)
        z += 1

    # 中央 EPAD（num 17）：分块钢网方案 —— 自动锡膏收缩至 0（负 expansion），Layer 7 手绘窗口
    w.row("PAD", {
        "groupId": 0, "netName": "", "layerId": 1, "num": "17",
        "centerX": 0, "centerY": 0, "padAngle": 0,
        "hole": {"holeType": "ROUND", "width": 0, "height": 0},
        "defaultPad": {"padType": "RECT", "width": EPAD, "height": EPAD, "radius": 0},
        "specialPad": [],
        "padOffsetX": 0, "padOffsetY": 0, "relativeAngle": 0,
        "plated": True, "padType": "NORMAL",
        "topSolderExpansion": None, "bottomSolderExpansion": None,
        "topPasteExpansion": -EPAD / 2, "bottomPasteExpansion": -EPAD / 2,
        "connectMode": None, "spokeSpace": None, "spokeWidth": None, "spokeAngle": None,
        "padLen": 0, "locked": False, "zIndex": z,
    }, row_id="ee00000000000017")
    z += 1

    # Layer 7（TOP_PASTE_MASK）2x2 分块钢网窗口：FILL.path 必须嵌套二维数组 [["R",...]]
    for wx in (-WIN_HALF, WIN_HALF - WIN):        # wx = 窗口 min-x
        for wy in (-WIN_HALF, WIN_HALF - WIN):    # wy = 窗口 min-y
            # "R" 锚点 = 左上角（min-x, max-y）= (wx, wy + WIN)，h 向 -y 延伸
            w.row("FILL", {
                "groupId": 0, "netName": "", "layerId": 7,
                "width": 1, "fillStyle": "SOLID",
                "path": [["R", wx, wy + WIN, WIN, WIN, 0, 0]],
                "locked": False, "zIndex": z,
                "isBridgingCopper": False, "networkList": [], "refs": [],
            }, row_id=f"ff000000000000{z:02d}")
            z += 1

    # 散热过孔 ×1（0.30 mm 孔径方案）
    w.row("VIA", {
        "groupId": 0, "netName": "", "ruleName": "",
        "centerX": 0, "centerY": 0,
        "holeDiameter": 11.811, "viaDiameter": 23.622,
        "viaType": "NORMAL",
        "topSolderExpansion": None, "bottomSolderExpansion": None,
        "locked": False, "zIndex": z,
    }, row_id=VIA_ID)
    z += 1

    # Layer 3 丝印外框
    w.row("POLY", {
        "groupId": 0, "netName": "", "layerId": 3, "width": 6,
        "path": [-half, half, "L", half, half, half, -half, -half, -half, -half, half],
        "locked": False, "zIndex": z, "polyType": "NORMAL",
    }, row_id=SILK_POLY_ID)
    z += 1

    # Layer 48 Courtyard
    w.row("POLY", {
        "groupId": 0, "netName": "", "layerId": 48, "width": 6,
        "path": [-COURT, COURT, "L", COURT, COURT, COURT, -COURT, -COURT, -COURT, -COURT, COURT],
        "locked": False, "zIndex": z, "polyType": "NORMAL",
    }, row_id=COURTYARD_POLY_ID)


def build_pcb_doc(w: ContainerWriter, update_time: int) -> None:
    """PCB 主文档：PRIMITIVE + CANVAS + LAYER + 规则/差分对/禁布区 + 板框。"""
    w.dochead("PCB", PCB_UUID, update_time)
    meta_row(w, {"title": "PCB1", "parent": "", "source": "",
                 "board": BOARD_UUID, "zIndex": None})

    for name in ("ALL", "COMPONENT", "PROPERTY", "TRACK", "FPC_STIFFENER", "TESTPOINT",
                 "PAD", "VIA", "SUTUREHOLE", "TEXT", "IMAGE", "PICTURE", "DIMENSION",
                 "BOARDOUTLINE"):
        w.row("PRIMITIVE", {"display": True, "pick": True},
              row_id=json.dumps(["PRIMITIVE", name], separators=(",", ":")))

    canvas_pcb(w)
    layer_rows(w)
    w.row("ACTIVE_LAYER", {"layerId": 1}, row_id="ACTIVE_LAYER")
    w.row("RULE_TEMPLATE", {"name": "JLCPCB Capability(Two Layers Board)"},
          row_id="RULE_TEMPLATE")

    # --- 规则（数值口径探针假设：1 rule unit = 1 mil；unit 字段仅显示口径，待 GUI 裁决） ---
    w.row("RULE", {
        "ruleState": "NORMAL",
        "ruleContext": {
            "unit": "mil",
            "track": {"isOpen": True, "content": [
                {"layerId": 1, "stroMin": 20, "stroDef": 30, "stroMax": 100},
            ]},
        },
    }, row_id=json.dumps(["RULE", "TRACK", TRACK_RULE_NAME], separators=(",", ":")))

    w.row("RULE", {
        "ruleState": "NORMAL",
        "ruleContext": {
            "unit": "mil",
            "stroWidth": {"isOpen": True, "content": [
                {"layerId": 1, "stroMin": 20, "stroDef": 30, "stroMax": 100},
            ]},
            "spacing": {"isOpen": True, "content": [
                {"layerId": 1, "spacMin": 6, "spacDef": 6},
            ]},
            "differPairLenTolerMax": 400,
            "toleranceUnit": "mil",
        },
    }, row_id=json.dumps(["RULE", "DIFFER_ENTAIL", DIFF_RULE_NAME], separators=(",", ":")))

    # --- 规则选择器（ruleSelect 只进 id，不进载荷） ---
    w.row("RULE_SELECTOR", {
        "ruleOrder": 1,
        "ruleKeyValue": {"TRACK": TRACK_RULE_NAME},
        "copperValue": {},
        "innerPlaneValue": {},
    }, row_id=json.dumps(["RULE_SELECTOR", ["NET", "PWR"]], separators=(",", ":")))

    w.row("RULE_SELECTOR", {
        "ruleOrder": 2,
        "ruleKeyValue": {"DIFFER_ENTAIL": DIFF_RULE_NAME},
        "copperValue": {},
        "innerPlaneValue": {},
    }, row_id=json.dumps(["RULE_SELECTOR", ["DIFF_PAIR", DIFF_PAIR_NAME]],
                         separators=(",", ":")))

    # --- 网络与差分对（注意：DIFFERENTIAL_PAIR 记录属于 SCH 域，见 build_ecfg）---
    w.row("NET", {"netType": None, "specialColor": None, "retLine": True,
                  "differentialName": None, "isPositiveNet": False,
                  "equalLengthGroupName": None},
          row_id=json.dumps(["NET", ""], separators=(",", ":")))
    w.row("NET", {"netType": None, "specialColor": None, "retLine": True,
                  "differentialName": DIFF_PAIR_NAME, "isPositiveNet": True,
                  "equalLengthGroupName": None},
          row_id=json.dumps(["NET", "USB_DP"], separators=(",", ":")))
    w.row("NET", {"netType": None, "specialColor": None, "retLine": True,
                  "differentialName": DIFF_PAIR_NAME, "isPositiveNet": False,
                  "equalLengthGroupName": None},
          row_id=json.dumps(["NET", "USB_DM"], separators=(",", ":")))
    w.row("NET", {"netType": None, "specialColor": None, "retLine": True,
                  "differentialName": None, "isPositiveNet": False,
                  "equalLengthGroupName": None},
          row_id=json.dumps(["NET", "PWR"], separators=(",", ":")))

    # --- 禁布区 REGION：width 必须严格 > 0，否则静默丢弃 ---
    w.row("REGION", {
        "groupId": 0, "locked": False, "layerId": 1,
        "width": 2,
        "regionType": "PROHIBIT",
        "prohibitType": ["TRACK", "VIA"],
        "path": [["R", -100.0, 100.0, 200.0, 200.0, 0, 0]],
        "name": "PROHIBIT",
    }, row_id=REGION_ID)

    # --- 板框（BOARD_OUTLINE POLY，20.32 x 20.32 mm）---
    half_b = 10.0 * MM
    w.row("POLY", {
        "groupId": 0, "netName": "", "layerId": 11, "width": 1,
        "path": [-half_b, half_b, "L", half_b, half_b, half_b, -half_b,
                 -half_b, -half_b, -half_b, half_b],
        "locked": False, "zIndex": 1, "polyType": "BOARD_OUTLINE",
    }, row_id=BOARD_POLY_ID)

    # --- 放置 QFN-16 封装实例 U1（x=-220 避开中央禁布区；引用内嵌 DEVICE→FOOTPRINT 链）---
    w.row("COMPONENT", {
        "partitionId": "", "groupId": 0, "layerId": 1,
        "x": -220.0, "y": 0.0, "angle": 0,
        "attrs": {
            "Unique ID": "gge01", "Reuse Block": "", "Group ID": "", "Channel ID": "",
            "DeviceName": json.dumps(
                {"name": "QFN16_Probe", "source": "", "uuid": DEV_UUID},
                separators=(",", ":")),
        },
        "locked": False, "zIndex": -1, "specialColor": None,
        "pinSwap": False, "pinSwapInfo": {}, "footprintPrimitives": True,
    }, row_id=COMP_PCB_ID)
    # PCB 伴随 ATTR（位号；同生命周期，字段形状照抄真机 TMPcbComponent.ATTR）
    w.row("ATTR", {
        "partitionId": "", "groupID": 0, "parentId": COMP_PCB_ID, "layerId": 3,
        "x": None, "y": None, "key": "Designator", "value": "U1",
        "keyVisible": False, "valueVisible": False,
        "fontFamily": "default", "fontSize": 67.5, "strokeWidth": 6,
        "bold": 0, "italic": 0, "origin": "LEFT_BOTTOM", "angle": 0,
        "reverse": False, "expansion": 0, "mirror": False,
        "locked": False, "zIndex": 1, "specialColor": None,
    }, row_id="cc00000000000004")
    # PAD_NET 焊盘网络映射（id = ["PAD_NET", 元件 id, 焊盘号, 封装内 PAD 图元 id]）
    for pad_num, net in (("1", "USB_DP"), ("2", "USB_DM"), ("5", "PWR"), ("17", "PWR")):
        pad_elem_id = f"ee000000000000{int(pad_num):02d}"
        w.row("PAD_NET", {
            "partitionId": "", "padNet": net, "padLen": None,
            "propagationDelay": None, "attrsMap": {},
        }, row_id=json.dumps(["PAD_NET", COMP_PCB_ID, pad_num, pad_elem_id],
                             separators=(",", ":")))


def build_esch2() -> str:
    w = ContainerWriter()
    build_symbol_doc(w)
    build_device_doc(w, BASE_TIME + 2)
    build_sch_page_doc(w, BASE_TIME + 4)
    return w.text()


def build_epcb2() -> str:
    w = ContainerWriter()
    build_footprint_doc(w)
    build_device_doc(w, BASE_TIME + 5)
    build_pcb_doc(w, BASE_TIME + 6)
    return w.text()


def build_ecfg() -> str:
    # SCH 文档（.ecfg）：DOCHEAD + META + 差分对记录（DIFFERENTIAL_PAIR 属 SCH 域）
    w = ContainerWriter()
    w.dochead("SCH", SCH_UUID, BASE_TIME + 7)
    meta_row(w, {"title": "Schematic1", "source": "",
                 "board": BOARD_UUID, "zIndex": None})
    w.row("DIFFERENTIAL_PAIR", {
        "positiveNet": "USB_DP", "negativeNet": "USB_DM",
    }, row_id=json.dumps(["DIFFERENTIAL_PAIR", DIFF_PAIR_NAME], separators=(",", ":")))
    return w.text()


def build_project_json(now: str, ts: int) -> str:
    profile = {
        "boards": {BOARD_UUID: {"uuid": BOARD_UUID, "title": "Board1", "zIndex": 1}},
        "schematics": {SCH_UUID: {"uuid": SCH_UUID, "name": "Schematic1",
                                  "board": BOARD_UUID, "source": "",
                                  "version": str(ts), "updateTime": ts}},
        "sheets": {SHEET_UUID: {"uuid": SHEET_UUID, "title": "P1",
                                "schematic_uuid": SCH_UUID, "zIndex": 1,
                                "source": "", "version": str(ts), "updateTime": ts}},
        "pcbs": {PCB_UUID: {"uuid": PCB_UUID, "title": "PCB1", "board": BOARD_UUID,
                            "parent_uuid": "", "source": "",
                            "version": str(ts), "updateTime": ts}},
        "panels": {},
        "blockSymbols": {},
        "owner": {"uuid": OWNER},
        "simSchematics": {},
        "simulations": {},
    }
    project = {
        "name": "spike_probe",
        "owner_uuid": OWNER,
        "creator_uuid": OWNER,
        "created_at": now,
        "updated_at": now,
        "modifier_uuid": OWNER,
        "content": "Phase 0.5 format spike probe",
        "archive": False,
        "cbb_project": 0,
        "thumb": "",
        "ticket": 1,
        "g_ticket": 1,
        "boards": [],
        "block_symbol_attrs_groups": {},
        "default_sheet": SHEET_UUID,
        "branch_uuid": "",
        "pcb_count": 1,
        "format": "folder",
        "profile": profile,
        "config": {
            "defaultSheet": SHEET_UUID,
            "settings": {
                "UNIVERSAL": {
                    "dataType": "UNIVERSAL",
                    "data": {
                        "allowLibRename": True, "defaultNetName": True,
                        "wireMultipleNet": True, "netFlagCrossLayerConnection": True,
                        "netLabelCrossPageConnection": True, "busGenerateNetClass": True,
                        "relevanceDisplayRow": "SINGLE",
                        "relevanceBelongSchPage": "NAME",
                        "relevanceLocation": "ZONE",
                        "multipartCrossLayer": True,
                        "nonElectronicAddIntoBom": False,
                        "nonElectronicUpdatePcb": False,
                    },
                },
            },
        },
    }
    return json.dumps(project, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 生成与 CLI 校验

def generate(out_dir: Path) -> dict:
    ts = BASE_TIME
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    sch_dir = out_dir / "sch" / "Schematic1"
    pcb_dir = out_dir / "pcb"
    sch_dir.mkdir(parents=True, exist_ok=True)
    pcb_dir.mkdir(parents=True, exist_ok=True)

    paths = {
        "eprj3": out_dir / "spike_probe.eprj3",
        "esch2": sch_dir / "P1.esch2",
        "ecfg": sch_dir / "Schematic1.ecfg",
        "epcb2": pcb_dir / "PCB1.epcb2",
    }
    paths["eprj3"].write_text(build_project_json(now, ts), encoding="utf-8", newline="\n")
    paths["esch2"].write_text(build_esch2(), encoding="utf-8", newline="\n")
    paths["ecfg"].write_text(build_ecfg(), encoding="utf-8", newline="\n")
    paths["epcb2"].write_text(build_epcb2(), encoding="utf-8", newline="\n")
    return paths


def detect_exe() -> Path:
    """复用 pinseal 包内的探测逻辑（LCEDA_PRO_EXE → PATH → 常见路径），不重复硬编码。"""
    try:
        from pinseal.eda.lceda_cli import detect_lceda_executable
    except ImportError as exc:
        raise SystemExit(
            f"pinseal 包不可用（请先 `pip install -e \".[dev]\"`）：{exc}"
        ) from exc
    return detect_lceda_executable()


def run_cli(exe: Path, args: list[str], timeout: int = 120) -> dict:
    """调用 lceda-pro 子命令并解析 JSON stdout（禁止 PowerShell 管道拼接）。"""
    completed = subprocess.run(
        [str(exe).replace("\\", "/"), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False,
    )
    out = (completed.stdout or "").strip()
    parsed: dict = {}
    if out:
        try:
            parsed = json.loads(out)
        except json.JSONDecodeError:
            parsed = {"_raw": out[:2000]}
    return {"rc": completed.returncode, "json": parsed,
            "stderr": (completed.stderr or "").strip()[:1500]}


def validate_file(exe: Path, path: Path) -> dict:
    result = run_cli(exe, ["format", "validate", "--file", str(path).replace("\\", "/")])
    doc = result["json"]
    ok_top = bool(doc.get("ok"))
    value = doc.get("value") if isinstance(doc.get("value"), dict) else {}
    ok_value = bool(value.get("ok"))
    errors = value.get("errors") or value.get("messages") or []
    return {"path": str(path), "rc": result["rc"], "ok_top": ok_top,
            "ok_value": ok_value, "value": value, "errors": errors,
            "stderr": result["stderr"], "raw": doc}


# 真机会话核验（实测契约：invoke --code 传 JS 源码，在编辑器命令空间执行）。
# 两段式：第一段打开 PCB 并等待就绪（先短等再 15 次 × 1.5s 轮询，兼查 getAllPcbsInfo），
# 第二段跑 DRC/规则/差分对核验并输出整板 + 封装局部两张截图。
OPEN_DOC_CODE_TEMPLATE = (
    'const pcb = "{pcb_uuid}"; '
    "let opened = null, ready = null, pcbs = null; "
    "for (let attempt = 0; attempt < 15; attempt++) { "
    "try { opened = await eda.dmt_EditorControl.openDocument(pcb); } catch(e) { opened = String(e); } "
    "try { ready = await eda.dmt_EditorControl.waitForDocumentReady(pcb); } catch(e) { ready = String(e); } "
    "if (ready === true) { "
    "try { pcbs = await eda.dmt_Pcb.getAllPcbsInfo(); } catch(e) { pcbs = String(e); } "
    "if (Array.isArray(pcbs) && pcbs.length > 0) break; "
    "} "
    "await new Promise(r => setTimeout(r, 1500)); "
    "} "
    "return {opened, ready, pcbs};"
)


def build_open_doc_code() -> str:
    return OPEN_DOC_CODE_TEMPLATE.replace("{pcb_uuid}", PCB_UUID)


def build_drc_probe_code() -> str:
    # 返回 {drc, rulesName, pairs, cfg, zoom, img, zoomFp, imgFp}：
    # img = 整板截图（板框+禁布区+QFN），imgFp = 放大到封装局部的截图
    return (
        'let drc = null; try { drc = await eda.pcb_Drc.check(true, false, true); } catch(e) { drc = String(e); } '
        'let rulesName = null; try { rulesName = await eda.pcb_Drc.getCurrentRuleConfigurationName(); } catch(e) { rulesName = String(e); } '
        'let pairs = null; try { pairs = await eda.pcb_Drc.getAllDifferentialPairs(); } catch(e) { pairs = String(e); } '
        'let cfg = null; try { cfg = await eda.pcb_Drc.getCurrentRuleConfiguration(); } catch(e) { cfg = String(e); } '
        'async function snap() { '
        'const b = await eda.dmt_EditorControl.getCurrentRenderedAreaImage(); '
        'const buf = await b.arrayBuffer(); const bytes = new Uint8Array(buf); let bin = ""; '
        'for (let i = 0; i < bytes.length; i += 0x8000) { bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000)); } '
        'return {mime: b.type, size: b.size, b64: btoa(bin)}; } '
        'let zoom = null; try { zoom = await eda.dmt_EditorControl.zoomToAllPrimitives(); } catch(e) { zoom = String(e); } '
        'let img = null; try { img = await snap(); } catch(e) { img = String(e); } '
        'let zoomFp = null; '
        'try { zoomFp = await eda.dmt_EditorControl.zoomToRegion(-320, -120, -120, 120); } catch(e1) { '
        'try { zoomFp = await eda.dmt_EditorControl.zoomToRegion({left: -320, bottom: -120, right: -120, top: 120}); } catch(e2) { zoomFp = String(e1) + " / " + String(e2); } } '
        'let imgFp = null; try { imgFp = await snap(); } catch(e) { imgFp = String(e); } '
        'return {drc, rulesName, pairs, cfg, zoom, img, zoomFp, imgFp};'
    )


def _dig(d: object, *keys: str):
    """按键路径安全取值，缺键返回 None。"""
    for k in keys:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def _num_ok(v: object, expect: float) -> bool:
    try:
        return v is not None and abs(float(v) - expect) < 1e-6
    except (TypeError, ValueError):
        return False


def assert_rule_readback(cfg: object) -> list[str]:
    """显式断言 getCurrentRuleConfiguration() 逐值读回探针规则（强模型门禁项）。"""
    problems: list[str] = []
    track = _dig(cfg, "config", "Physics", "Track", TRACK_RULE_NAME, "form", "data", "1")
    if not (_num_ok(_dig(track, "minValue"), 20) and _num_ok(_dig(track, "defaultValue"), 30)
            and _num_ok(_dig(track, "maxValue"), 100)):
        problems.append(f"probeTrack 读回不符: {track}")

    diff_form = _dig(cfg, "config", "Physics", "Differential Pair",
                     DIFF_RULE_NAME, "form")
    diff_stro = _dig(diff_form, "strokeWidthTables", "data", "1")
    if not (_num_ok(_dig(diff_stro, "minValue"), 20)
            and _num_ok(_dig(diff_stro, "defaultValue"), 30)
            and _num_ok(_dig(diff_stro, "maxValue"), 100)):
        problems.append(f"probeDiffPair 线宽读回不符: {diff_stro}")
    if not _num_ok(_dig(diff_form, "diffPairSpacingTables", "data", "1", "minValue"), 6):
        problems.append(f"probeDiffPair 间距读回不符: "
                        f"{_dig(diff_form, 'diffPairSpacingTables')}")
    if not _num_ok(_dig(diff_form, "differentailPairLenTolerMax"), 400):
        problems.append(f"probeDiffPair 容差读回不符: "
                        f"{_dig(diff_form, 'differentailPairLenTolerMax')}")
    return problems


def verify_cli(paths: dict, exe: Path) -> int:
    """离线 format validate + 真机 headless 会话校验。返回进程退出码。"""
    failures = 0

    print("=" * 30, "STEP 1: format validate")
    for key in ("esch2", "ecfg", "epcb2"):
        res = validate_file(exe, paths[key])
        status = "PASS" if (res["ok_top"] and res["ok_value"]) else "FAIL"
        if status == "FAIL":
            failures += 1
        print(f"[{status}] {res['path']} rc={res['rc']} ok={res['ok_top']} value.ok={res['ok_value']}")
        if status == "FAIL":
            print(json.dumps(res["raw"], ensure_ascii=False)[:3000])
        elif res["value"]:
            print("   value:", json.dumps(res["value"], ensure_ascii=False)[:400])

    print("=" * 30, "STEP 2: headless open + DRC + 规则真机核验")
    # 实测坑：open 必须用绝对路径（正斜杠），相对路径下文档树无法就绪
    eprj3_abs = str(paths["eprj3"].resolve()).replace("\\", "/")
    open_res = run_cli(exe, ["open", "--path", eprj3_abs, "--mode", "offline"], timeout=300)
    if not (isinstance(open_res["json"].get("value"), dict) and open_res["json"]["value"].get("sessionId")):
        open_res = run_cli(exe, ["open", "--path", eprj3_abs], timeout=300)
    print("open:", json.dumps(open_res["json"], ensure_ascii=False)[:800])
    session_id = None
    value = open_res["json"].get("value")
    if isinstance(value, dict):
        session_id = value.get("sessionId") or value.get("session") or value.get("id")

    if not session_id:
        print("[FAIL] 未解析到 sessionId，无法完成真机核验")
        return 2

    # 第一段：打开 PCB 文档并等待就绪。实测坑：open 返回后编辑器文档树仍需就绪时间，
    # 立即调用会静默失败 —— 先短等 1s，再由 JS 侧最多 15 次 × 1.5s 轮询（兼查 getAllPcbsInfo）
    time.sleep(1.0)
    inv_open = run_cli(exe, ["invoke", "--session", str(session_id),
                             "--extUuid", "eda",
                             "--name", "eda.dmt_EditorControl.openDocument",
                             "--code", build_open_doc_code()], timeout=300)
    v_open = inv_open["json"].get("value") if isinstance(inv_open["json"].get("value"), dict) else {}
    print(f"  openDocument: {json.dumps(v_open, ensure_ascii=False)[:300]}")
    if v_open.get("ready") is not True:
        print("[FAIL] PCB 文档未能就绪:", json.dumps(inv_open["json"], ensure_ascii=False)[:1500])
        run_cli(exe, ["session", "close", "--session", str(session_id), "--destroy"],
                timeout=120)
        return 2

    inv = run_cli(exe, ["invoke", "--session", str(session_id),
                        "--extUuid", "eda", "--name", "eda.pcb_Drc.check",
                        "--code", build_drc_probe_code()], timeout=300)
    v = inv["json"].get("value") if isinstance(inv["json"].get("value"), dict) else {}
    if not inv["json"].get("ok"):
        print("[FAIL] invoke 失败:", json.dumps(inv["json"], ensure_ascii=False)[:2000],
              inv["stderr"])
        failures += 1
    else:
        pairs = v.get("pairs")
        rules_name = v.get("rulesName")
        drc = v.get("drc")
        print(f"  rulesName     = {rules_name}  (期望含 RULE_TEMPLATE 名)")
        print(f"  diffPairs     = {json.dumps(pairs, ensure_ascii=False)}")
        print("  drc 明细（预期内伪影：EPAD↔盘中孔间距、无连接、网表差异）:")
        print(f"    {json.dumps(drc, ensure_ascii=False)[:500]}")

        if pairs != [{"name": DIFF_PAIR_NAME, "positiveNet": "USB_DP",
                      "negativeNet": "USB_DM"}]:
            print(f"[FAIL] 差分对真机读回不符: {pairs}")
            failures += 1
        if not (isinstance(rules_name, str) and "JLCPCB" in rules_name):
            print(f"[FAIL] RULE_TEMPLATE 未生效: {rules_name}")
            failures += 1
        if not isinstance(drc, list):
            print(f"[FAIL] DRC 未成功执行: {drc}")
            failures += 1

        # 规则逐值读回断言（probeTrack 20/30/100、probeDiffPair 20/30/100 + 6mil 间距 + 400 容差）
        cfg = v.get("cfg")
        rule_problems = assert_rule_readback(cfg)
        for problem in rule_problems:
            print(f"[FAIL] {problem}")
            failures += 1
        if not rule_problems:
            print("  [PASS] 规则逐值读回断言通过（probeTrack 20/30/100、probeDiffPair 20/30/100 + 6/400）")

        img = v.get("img")
        if isinstance(img, dict) and img.get("b64"):
            png_path = paths["eprj3"].parent / "drc_evidence.png"
            png_path.write_bytes(base64.b64decode(img["b64"]))
            print(f"  [PASS] 整板画布证据已保存: {png_path} ({img.get('size')} bytes)")
        else:
            print(f"  [FAIL] 整板截图未取得: {img}")
            failures += 1

        img_fp = v.get("imgFp")
        if isinstance(img_fp, dict) and img_fp.get("b64"):
            fp_path = paths["eprj3"].parent / "footprint_evidence.png"
            fp_path.write_bytes(base64.b64decode(img_fp["b64"]))
            print(f"  [PASS] 封装局部证据已保存: {fp_path} ({img_fp.get('size')} bytes)")
        else:
            print(f"  [WARN] 封装局部截图未取得（zoomToRegion 可能不支持该签名）: "
                  f"{str(img_fp)[:200]}")

    close = run_cli(exe, ["session", "close", "--session", str(session_id), "--destroy"],
                    timeout=120)
    print("session close:", json.dumps(close["json"], ensure_ascii=False)[:300])

    print("=" * 30, f"RESULT: {'PASS' if failures == 0 else f'{failures} check(s) FAILED'}")
    return 0 if failures == 0 else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 0.5 .eprj3 格式探针")
    parser.add_argument("--out", default="tmp/spike_probe", help="探针工程输出目录")
    parser.add_argument("--verify-cli", action="store_true", help="调用 lceda-pro 校验")
    args = parser.parse_args()

    out_dir = Path(args.out)
    paths = generate(out_dir)
    print("已生成探针工程:")
    for key, path in paths.items():
        print(f"  {key}: {path} ({path.stat().st_size} bytes)")

    if not args.verify_cli:
        return 0
    return verify_cli(paths, detect_exe())


if __name__ == "__main__":
    sys.exit(main())
