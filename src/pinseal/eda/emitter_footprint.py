"""FOOTPRINT 文档发射器（Phase 3）：FootprintGeom → `.epcb2` 内嵌 FOOTPRINT 文档行流。

格式红线（全部照抄 Phase 0.5 真机验证模板）：
- 坐标/尺寸一律 **mil**（``mm_to_mil``，写盘 4 位小数圆整），Y-up；
- SMD 焊盘 ``hole`` 零对象 / ``layerId: 1`` / ``plated: true`` / ``groupId: 0``（数字）；
- EPAD 负助焊扩展（自动锡膏收缩至 0）+ **layerId 7** 分块钢网 ``FILL``
  （``path`` 嵌套二维数组，``"R"`` 锚点 = 左上角 min-x / max-y，``h`` 向 -y）；
- ``VIA`` 无 layerId 字段（``holeDiameter`` + ``viaDiameter`` + ``viaType: "NORMAL"``）；
- 丝印 layerId 3 / Courtyard layerId 48 / 装配 9 / 文档 13 / 板框 11（BOARD_OUTLINE）。
"""

from __future__ import annotations

from pinseal.eda.record_writer import (
    RecordStreamWriter,
    active_layer_row,
    canvas_pcb_row,
    layer_rows,
    meta_row,
)
from pinseal.eda.units import mm_to_mil, new_hex16, round_mil
from pinseal.models import FootprintGeom, PadGeom

# PolylineGeom 几何层 → 嘉立创 LayerId
POLY_LAYER_ID: dict[str, int] = {
    "TOP_SILK": 3, "COURTYARD": 48, "ASSEMBLY": 9, "OUTLINE": 11, "DOCUMENT": 13,
}
SILK_LINE_WIDTH_MIL = 6.0  # 丝印/Courtyard 线宽（探针真机值）


def _pad_body(pad: PadGeom, z: int) -> dict:
    w_mil = round_mil(mm_to_mil(pad.width_mm))
    h_mil = round_mil(mm_to_mil(pad.height_mm))
    is_epad = pad.is_exposed_pad
    # EPAD：负扩展使自动锡膏层收缩至 0，配合 Layer 7 手绘分块钢网（探针真机验证）
    paste_exp = round_mil(-max(w_mil, h_mil) / 2.0) if is_epad else None
    return {
        "groupId": 0, "netName": pad.net or "", "layerId": 1 if pad.layer == "TOP" else 2,
        "num": pad.number,
        "centerX": round_mil(mm_to_mil(pad.center_x_mm)),
        "centerY": round_mil(mm_to_mil(pad.center_y_mm)),
        "padAngle": round_mil(pad.rotation_deg, 2),
        "hole": {"holeType": "ROUND", "width": 0, "height": 0},
        "defaultPad": {"padType": pad.shape, "width": w_mil, "height": h_mil,
                       "radius": round_mil(mm_to_mil(pad.radius_mm))},
        "specialPad": [],
        "padOffsetX": 0, "padOffsetY": 0, "relativeAngle": 0,
        "plated": True, "padType": "NORMAL",
        "topSolderExpansion": None, "bottomSolderExpansion": None,
        "topPasteExpansion": paste_exp, "bottomPasteExpansion": paste_exp,
        "connectMode": None, "spokeSpace": None, "spokeWidth": None, "spokeAngle": None,
        "padLen": 0, "locked": False, "zIndex": z,
    }


def _poly_body(layer_id: int, path: list, z: int, *, width_mil: float = SILK_LINE_WIDTH_MIL,
               poly_type: str = "NORMAL") -> dict:
    return {
        "groupId": 0, "netName": "", "layerId": layer_id, "width": width_mil,
        "path": path, "locked": False, "zIndex": z, "polyType": poly_type,
    }


def _poly_path(points_mm: list[tuple[float, float]], *, closed: bool = True) -> list:
    """构造 TPcbPoly.path：``[x0, y0, "L", x1, y1, ...]``（单位 mil，按 closed 决定是否闭合）。

    真机实证红线：缺 ``"L"`` 指令会导致丝印/Courtyard 完全隐身或三角扭曲成巨弧。
    """
    if not points_mm:
        return []
    pts = list(points_mm)
    if closed and len(pts) >= 2 and pts[0] != pts[-1]:
        pts.append(pts[0])
    x0, y0 = pts[0]
    path: list = [round_mil(mm_to_mil(x0)), round_mil(mm_to_mil(y0))]
    if len(pts) > 1:
        path.append("L")
        for x, y in pts[1:]:
            path.extend((round_mil(mm_to_mil(x)), round_mil(mm_to_mil(y))))
    return path


def emit_footprint_doc(
    w: RecordStreamWriter,
    fp: FootprintGeom,
    *,
    footprint_uuid: str,
    update_time: int,
    title: str | None = None,
    net_by_pad_number: dict[str, str] | None = None,
) -> dict[str, str]:
    """写出一个 FOOTPRINT 文档，返回 {焊盘号: 图元 id}（PAD_NET 引用需要）。

    ``net_by_pad_number``：按焊盘号覆盖 ``netName``（差分/EPAD 网络，
    PAD_NET 映射必须与之同网，避免同封装间距误报）。
    """
    w.dochead("FOOTPRINT", footprint_uuid, update_time)
    meta_row(w, {"title": title or fp.package_name,
                 "description": "PinSeal IPC-7351B/7525 generated footprint",
                 "tags": ["PinSeal"], "source": ""})
    canvas_pcb_row(w)
    layer_rows(w)
    active_layer_row(w)

    pad_ids: dict[str, str] = {}
    epad_net = ""
    z = 1
    for pad in fp.pads:
        # 三审加固：重复焊盘号检测（重复 id 会导致真机 DUPLICATE_ID / PAD_NET 串线）
        if pad.number in pad_ids:
            raise ValueError(f"封装 {fp.package_name} 存在重复焊盘号：{pad.number!r}")
        pad_id = new_hex16()
        pad_ids[pad.number] = pad_id
        body = _pad_body(pad, z)
        if net_by_pad_number and pad.number in net_by_pad_number:
            body["netName"] = net_by_pad_number[pad.number]
        if pad.is_exposed_pad and body["netName"]:
            epad_net = body["netName"]
        w.row("PAD", body, row_id=pad_id)
        z += 1

    # Layer 7 分块钢网（IPC-7525 windowpane）：FILL.path 必须嵌套二维数组
    for ap in fp.stencil_apertures:
        min_x = round_mil(mm_to_mil(ap.center_x_mm - ap.width_mm / 2.0))
        max_y = round_mil(mm_to_mil(ap.center_y_mm + ap.height_mm / 2.0))
        w_mil = round_mil(mm_to_mil(ap.width_mm))
        h_mil = round_mil(mm_to_mil(ap.height_mm))
        w.row("FILL", {
            "groupId": 0, "netName": "", "layerId": 7,
            "width": 1, "fillStyle": "SOLID",
            "path": [["R", min_x, max_y, w_mil, h_mil, 0, 0]],
            "locked": False, "zIndex": z,
            "isBridgingCopper": False, "networkList": [], "refs": [],
        }, row_id=new_hex16())
        z += 1

    # 散热过孔（无 layerId 字段；netName 优先取 via.net，未设时跟随 EPAD 同网防同封装间距误报）
    for via in fp.thermal_vias:
        w.row("VIA", {
            "groupId": 0, "netName": via.net or epad_net, "ruleName": "",
            "centerX": round_mil(mm_to_mil(via.center_x_mm)),
            "centerY": round_mil(mm_to_mil(via.center_y_mm)),
            "holeDiameter": round_mil(mm_to_mil(via.drill_mm)),
            "viaDiameter": round_mil(mm_to_mil(via.pad_mm)),
            "viaType": "NORMAL",
            "topSolderExpansion": None, "bottomSolderExpansion": None,
            "locked": False, "zIndex": z,
        }, row_id=new_hex16())
        z += 1

    # 丝印折线（几何层映射）；Pin 1 标识为丝印层小三角
    for poly in fp.silkscreen:
        layer_id = POLY_LAYER_ID[poly.layer]
        w.row("POLY", _poly_body(layer_id, _poly_path(poly.points_mm, closed=poly.closed), z,
                                 width_mil=round_mil(mm_to_mil(poly.width_mm)),
                                 poly_type="BOARD_OUTLINE" if layer_id == 11 else "NORMAL"),
              row_id=new_hex16())
        z += 1

    if fp.pin1_marker_mm is not None:
        mx, my = fp.pin1_marker_mm
        r_mm = 0.40  # 标识三角半径（mm，仅由 _poly_path 换算一次 mil，严禁双重换算）
        tri = [(mx - r_mm, my - r_mm), (mx - r_mm, my + r_mm), (mx + r_mm, my)]
        w.row("POLY", _poly_body(3, _poly_path(tri, closed=True), z),
              row_id=new_hex16())
        z += 1

    # Courtyard（显式折线优先，否则按半宽合成矩形；带 "L" 线段指令闭合 POLY）
    if fp.courtyard is not None:
        court_path = _poly_path(fp.courtyard.points_mm, closed=fp.courtyard.closed)
    else:
        hx, hy = fp.courtyard_x_mm, fp.courtyard_y_mm
        court_path = _poly_path([(-hx, hy), (hx, hy), (hx, -hy), (-hx, -hy)], closed=True)
    w.row("POLY", _poly_body(48, court_path, z), row_id=new_hex16())
    z += 1

    return pad_ids
