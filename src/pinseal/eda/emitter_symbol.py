"""SYMBOL 文档发射器（Phase 3）：SymbolGeom → `.esch2` 内嵌 SYMBOL 文档行流。

多部件语义与实机渲染口径（PROJECT_STATE 3.2 强模型真机截图终审）：
- 一份 SYMBOL 文档里的**每个 PART 行 = 该符号的一个部件**（Phase 2 的每个 Unit 一个 PART）；
- 每个 ``PART`` 均以独立局部坐标系归零（减去 ``unit.origin_x_canvas/origin_y_canvas``），
  防止与 ``SCH_PAGE`` 上 ``COMPONENT`` 偏移双重叠加造成漂移碰撞；
- ``TSchPin`` 写盘 ``rotation`` 即引脚杆从连接点 ``(x, y)`` 指向本体的方向：
  LEFT ``0``、RIGHT ``180``、BOTTOM ``90``、TOP ``270``（直接取 ``regular_deg(pin.rotation_deg)``，
  **严禁**再加 180°）；
- ``Pin Type`` 属性设 ``valueVisible=False``（避免满屏杂乱字样），``Pin Number`` 置引脚外侧上方，
  ``Pin Name`` 置本体矩形内侧（左侧 ``LEFT_BOTTOM``、右侧 ``RIGHT_BOTTOM``），本体宽度保底 80 单位防撞字。
"""

from __future__ import annotations

from dataclasses import dataclass

from pinseal.eda.record_writer import RecordStreamWriter, canvas_sch_row, meta_row
from pinseal.eda.units import new_hex16, regular_deg
from pinseal.models import SymbolGeom, SymbolPinGeom, SymbolUnitGeom

# Pin Type 属性为编辑器显示口径（format validate 不校验取值；未映射类型回落 Undefined）
PIN_TYPE_MAP: dict[str, str] = {
    "POWER_IN": "Power", "POWER_OUT": "Power", "GND": "Ground",
    "INPUT": "Input", "OUTPUT": "Output", "BIDIR": "Bidirectional",
    "PASSIVE": "Passive", "NC": "Not Connected", "ANALOG": "Passive",
    "BOOT_STRAP": "Input", "CLOCK": "Input",
}

MIN_BODY_WIDTH_CANVAS = 80.0   # 本体最小宽度（防左右 Pin Name 对撞）
MIN_BODY_HEIGHT_CANVAS = 20.0
BODY_Y_PAD_CANVAS = 10.0       # 上下最外引脚到本体边留白


@dataclass(frozen=True)
class LocalPinLayout:
    """归零到 PART 局部坐标后的引脚落位。"""

    pin: SymbolPinGeom
    x: float
    y: float
    rotation: float


@dataclass(frozen=True)
class LocalUnitLayout:
    """单个 PART 归零后的局部几何（本体矩形 + 全部引脚 + BBOX）。"""

    body_left: float
    body_bottom: float
    body_right: float
    body_top: float
    bbox: tuple[float, float, float, float]
    pins: list[LocalPinLayout]


def _sch_attr_body(
    part_id: str,
    parent_id: str,
    z: int,
    key: str,
    value: str,
    *,
    x: float | None,
    y: float | None,
    value_visible: bool,
    align: str = "LEFT_BOTTOM",
) -> dict:
    """ATTR 行载荷（照抄探针已真机验证的模板形状）。"""
    return {
        "partId": part_id, "groupId": "", "locked": False, "zIndex": z,
        "parentId": parent_id, "key": key, "value": value,
        "keyVisible": False, "valueVisible": value_visible,
        "x": x, "y": y, "rotation": 0,
        "color": None, "fillColor": None, "fontFamily": None, "fontSize": None,
        "strikeout": False, "underline": False, "italic": False, "fontWeight": False,
        "align": align, "version": "2.0", "yAxisDirection": "up",
    }


def _rotation_for_pin(pin: SymbolPinGeom) -> float:
    """实机渲染终审口径：LEFT=0 / RIGHT=180 / BOTTOM=90 / TOP=270（直接取模型角，不加 180）。"""
    side_rot = {"LEFT": 0.0, "RIGHT": 180.0, "BOTTOM": 90.0, "TOP": 270.0}
    if pin.side in side_rot:
        return side_rot[pin.side]
    return regular_deg(pin.rotation_deg)


def layout_unit_local(unit: SymbolUnitGeom) -> LocalUnitLayout:
    """将 SymbolUnitGeom 归零到 PART 局部原点 ``(0, 0)`` 并计算本体矩形与引脚坐标。"""
    ox, oy = unit.origin_x_canvas, unit.origin_y_canvas
    raw = [(p, p.x_canvas - ox, p.y_canvas - oy, _rotation_for_pin(p)) for p in unit.pins]

    left_items = [item for item in raw if item[0].side == "LEFT"]
    right_items = [item for item in raw if item[0].side == "RIGHT"]
    top_items = [item for item in raw if item[0].side == "TOP"]
    bottom_items = [item for item in raw if item[0].side == "BOTTOM"]

    half_min = MIN_BODY_WIDTH_CANVAS / 2.0
    if left_items and right_items:
        body_left = min(lx + p.length_canvas for p, lx, _, _ in left_items)
        body_right = max(lx - p.length_canvas for p, lx, _, _ in right_items)
        expand = max(0.0, (MIN_BODY_WIDTH_CANVAS - (body_right - body_left)) / 2.0)
        body_left -= expand
        body_right += expand
        # 归中到 x=0 附近（对称排布时本身即关于 0 对称）
        mid_x = (body_left + body_right) / 2.0
        body_left -= mid_x
        body_right -= mid_x
    else:
        body_left = -half_min
        body_right = half_min

    if raw:
        ys = [ly for _, _, ly, _ in raw]
        body_bottom = min(ys) - BODY_Y_PAD_CANVAS
        body_top = max(ys) + BODY_Y_PAD_CANVAS
    else:
        body_bottom = 0.0
        body_top = MIN_BODY_HEIGHT_CANVAS

    if top_items:
        body_top = max(body_top, max(ly - p.length_canvas for p, _, ly, _ in top_items))
    if bottom_items:
        body_bottom = min(body_bottom, min(ly + p.length_canvas for p, _, ly, _ in bottom_items))
    if body_top - body_bottom < MIN_BODY_HEIGHT_CANVAS:
        pad = (MIN_BODY_HEIGHT_CANVAS - (body_top - body_bottom)) / 2.0
        body_bottom -= pad
        body_top += pad

    # 保证每根引脚端点严丝合缝贴在本体对应边上
    local_pins: list[LocalPinLayout] = []
    for p, lx, ly, rot in raw:
        if p.side == "LEFT":
            px, py = body_left - p.length_canvas, ly
        elif p.side == "RIGHT":
            px, py = body_right + p.length_canvas, ly
        elif p.side == "TOP":
            px, py = lx, body_top + p.length_canvas
        elif p.side == "BOTTOM":
            px, py = lx, body_bottom - p.length_canvas
        else:
            px, py = lx, ly
        local_pins.append(LocalPinLayout(pin=p, x=px, y=py, rotation=rot))

    all_xs = [body_left, body_right, *(lp.x for lp in local_pins)]
    all_ys = [body_bottom, body_top, *(lp.y for lp in local_pins)]
    bbox = (min(all_xs), min(all_ys), max(all_xs), max(all_ys))
    return LocalUnitLayout(
        body_left=body_left,
        body_bottom=body_bottom,
        body_right=body_right,
        body_top=body_top,
        bbox=bbox,
        pins=local_pins,
    )


def _pin_label_specs(
    lp: LocalPinLayout, layout: LocalUnitLayout,
) -> tuple[tuple[str, str, float | None, float | None, str, bool], ...]:
    """返回引脚 3 条伴生 ATTR 规格：(key, value, x, y, align, value_visible)。"""
    p = lp.pin
    pin_type = PIN_TYPE_MAP.get(p.electrical_type, "Undefined")
    if p.side == "LEFT":
        return (
            ("Pin Name", p.name, layout.body_left + 3.0, lp.y - 2.5, "LEFT_BOTTOM", True),
            ("Pin Number", p.number, layout.body_left - 2.0, lp.y + 1.5, "RIGHT_BOTTOM", True),
            ("Pin Type", pin_type, None, None, "LEFT_BOTTOM", False),
        )
    if p.side == "RIGHT":
        return (
            ("Pin Name", p.name, layout.body_right - 3.0, lp.y - 2.5, "RIGHT_BOTTOM", True),
            ("Pin Number", p.number, layout.body_right + 2.0, lp.y + 1.5, "LEFT_BOTTOM", True),
            ("Pin Type", pin_type, None, None, "LEFT_BOTTOM", False),
        )
    if p.side == "TOP":
        return (
            ("Pin Name", p.name, lp.x, layout.body_top - 4.0, "CENTER_TOP", True),
            ("Pin Number", p.number, lp.x + 2.0, layout.body_top + 2.0, "LEFT_BOTTOM", True),
            ("Pin Type", pin_type, None, None, "LEFT_BOTTOM", False),
        )
    return (
        ("Pin Name", p.name, lp.x, layout.body_bottom + 4.0, "CENTER_BOTTOM", True),
        ("Pin Number", p.number, lp.x + 2.0, layout.body_bottom - 2.0, "LEFT_TOP", True),
        ("Pin Type", pin_type, None, None, "LEFT_BOTTOM", False),
    )


def emit_symbol_doc(
    w: RecordStreamWriter,
    symbol: SymbolGeom,
    *,
    symbol_uuid: str,
    update_time: int,
    title: str | None = None,
    designator: str = "U?",
) -> list[str]:
    """写出一个 SYMBOL 文档（每个 Unit 一个 PART），返回 PART id 列表（顺序 = units）。"""
    w.dochead("SYMBOL", symbol_uuid, update_time)
    meta_row(w, {
        "title": title or symbol.part_number or "PinSeal Symbol",
        "description": f"PinSeal generated symbol ({len(symbol.units)} part(s))",
        "tags": ["PinSeal"], "docType": 2, "source": "",
    })
    canvas_sch_row(w)

    part_ids: list[str] = []
    z = 1
    for unit in symbol.units:
        part_id = new_hex16()
        part_ids.append(part_id)
        layout = layout_unit_local(unit)
        min_x, min_y, max_x, max_y = layout.bbox
        w.row("PART", {"BBOX": [min_x, min_y, max_x, max_y],
                       "title": unit.unit_name}, row_id=part_id)

        for key, value in (("Symbol", symbol_uuid), ("Designator", designator)):
            w.row("ATTR", _sch_attr_body(
                part_id, part_id, z, key, value, x=None, y=None, value_visible=False),
                row_id=new_hex16())
            z += 1

        w.row("RECT", {
            "partId": part_id, "groupId": "", "locked": False, "zIndex": z,
            "dotX1": layout.body_left, "dotY1": layout.body_top,
            "dotX2": layout.body_right, "dotY2": layout.body_bottom,
            "radiusX": 0, "radiusY": 0, "rotation": 0,
            "strokeColor": None, "strokeStyle": None, "fillColor": None,
            "strokeWidth": None, "fillStyle": None, "yAxisDirection": "up",
        }, row_id=new_hex16())
        z += 1

        for lp in layout.pins:
            pin_id = new_hex16()
            w.row("PIN", {
                "partId": part_id, "groupId": "", "locked": False, "zIndex": z,
                "display": True, "x": lp.x, "y": lp.y,
                "length": lp.pin.length_canvas, "rotation": lp.rotation,
                "color": None, "pinShape": "NONE", "yAxisDirection": "up",
            }, row_id=pin_id)
            z += 1
            for key, value, ax, ay, align, visible in _pin_label_specs(lp, layout):
                w.row("ATTR", _sch_attr_body(
                    part_id, pin_id, z, key, str(value),
                    x=ax, y=ay, value_visible=visible, align=align),
                    row_id=new_hex16())
                z += 1

    return part_ids
