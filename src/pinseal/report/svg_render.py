"""纯 Python 高精度分层封装 SVG 与多 Unit 原理图符号 SVG 渲染器（Phase 5）。

坐标系红线（PROJECT_STATE Phase 5）：
- ``FootprintGeom`` 与 ``SymbolGeom`` 均为 **Y-up**（``+Y`` 向上，Pin 1 在左上 ``(-X, +Y)``）；
- 浏览器 SVG 画布为 **Y-down**（``+Y`` 向下）；
- 本模块对全部几何坐标显式执行 ``svg_y = -geom_y`` 映射（绝不对整张 SVG 施加
  ``scale(1, -1)`` 导致文字镜像倒置），确保 SVG 中 Pin 1 位于**左上角**、引脚按
  **JEDEC 逆时针（CCW）** 排列，与嘉立创真机渲染截图 100% 同构。
- 全部文本均经 ``html.escape(..., quote=True)`` 转义，防特殊引脚名（如 ``I/O``、``<``、``&``）破坏 SVG DOM。
"""

from __future__ import annotations

import html

from pinseal.eda.emitter_symbol import layout_unit_local
from pinseal.models import FootprintGeom, SymbolGeom

FP_SCALE = 24.0   # 封装缩放：24 px / mm（大尺度避免浏览器极小字号与细线舍入畸变）
SYM_SCALE = 2.4   # 符号缩放：2.4 px / canvas_unit
PIN1_MARKER_RADIUS_MM = 0.40

_ELEC_COLOR: dict[str, str] = {
    "POWER_IN": "#dc2626",
    "POWER_OUT": "#ea580c",
    "GND": "#0d9488",
    "CLOCK": "#7c3aed",
    "BOOT_STRAP": "#d97706",
    "ANALOG": "#0284c7",
    "INPUT": "#2563eb",
    "OUTPUT": "#16a34a",
    "BIDIR": "#334155",
    "PASSIVE": "#64748b",
    "NC": "#94a3b8",
}


def _esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def _fmt(v: float) -> str:
    return f"{v:.2f}"


def _poly_points_svg(points_mm: list[tuple[float, float]], *, closed: bool) -> str:
    pts = list(points_mm)
    if closed and len(pts) >= 2 and pts[0] != pts[-1]:
        pts.append(pts[0])
    return " ".join(f"{_fmt(x * FP_SCALE)},{_fmt(-y * FP_SCALE)}" for x, y in pts)


def render_footprint_svg(fp: FootprintGeom) -> str:
    """将 FootprintGeom 渲染为可分层开关的嵌入式 SVG（Y-up → SVG Y-down，零外链）。"""
    xs: list[float] = [-fp.courtyard_x_mm, fp.courtyard_x_mm]
    ys: list[float] = [-fp.courtyard_y_mm, fp.courtyard_y_mm]
    for pad in fp.pads:
        xs.extend((pad.center_x_mm - pad.width_mm / 2.0, pad.center_x_mm + pad.width_mm / 2.0))
        ys.extend((pad.center_y_mm - pad.height_mm / 2.0, pad.center_y_mm + pad.height_mm / 2.0))
    if fp.pin1_marker_mm is not None:
        mx, my = fp.pin1_marker_mm
        xs.extend((mx - PIN1_MARKER_RADIUS_MM, mx + PIN1_MARKER_RADIUS_MM))
        ys.extend((my - PIN1_MARKER_RADIUS_MM, my + PIN1_MARKER_RADIUS_MM))

    # 四周留出足够标注空间（供 Z_max / G_min / X_max / Gap 双行标尺线，防小封装左右裁断）
    margin_mm = max(2.4, max(max(abs(v) for v in xs), max(abs(v) for v in ys)) * 0.38)
    raw_min_x = (min(xs) - margin_mm) * FP_SCALE
    raw_max_x = (max(xs) + margin_mm) * FP_SCALE
    raw_w = raw_max_x - raw_min_x
    min_vb_w = 360.0
    if raw_w < min_vb_w:
        center_x = (raw_min_x + raw_max_x) / 2.0
        vb_w = min_vb_w
        vb_min_x = center_x - vb_w / 2.0
    else:
        vb_w = raw_w
        vb_min_x = raw_min_x

    top_margin_px = margin_mm * FP_SCALE
    bottom_margin_px = max(margin_mm * FP_SCALE, 68.0)
    vb_min_y = -max(ys) * FP_SCALE - top_margin_px
    vb_h = (max(ys) - min(ys)) * FP_SCALE + top_margin_px + bottom_margin_px

    parts: list[str] = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" class="pinseal-svg fp-svg" '
            f'viewBox="{_fmt(vb_min_x)} {_fmt(vb_min_y)} {_fmt(vb_w)} {_fmt(vb_h)}" '
            f'role="img" aria-label="{_esc(fp.package_name)} footprint">'
        ),
        (
            f'<rect x="{_fmt(vb_min_x)}" y="{_fmt(vb_min_y)}" width="{_fmt(vb_w)}" '
            f'height="{_fmt(vb_h)}" fill="#0b1120"/>'
        ),
    ]

    # 原点十字参考线
    axis_len = max(vb_w, vb_h) * 0.08
    parts.append(
        '<g class="fp-layer" data-layer="origin" opacity="0.35">'
        f'<line x1="{_fmt(-axis_len)}" y1="0" x2="{_fmt(axis_len)}" y2="0" '
        'stroke="#64748b" stroke-width="0.9" stroke-dasharray="3 3"/>'
        f'<line x1="0" y1="{_fmt(-axis_len)}" x2="0" y2="{_fmt(axis_len)}" '
        'stroke="#64748b" stroke-width="0.9" stroke-dasharray="3 3"/>'
        "</g>"
    )

    # Layer 1: Solder Mask（阻焊开窗，微绿外扩 +0.05mm，支持旋转焊盘）
    sm_items: list[str] = []
    sm_exp = 0.05
    for pad in fp.pads:
        w = (pad.width_mm + 2 * sm_exp) * FP_SCALE
        h = (pad.height_mm + 2 * sm_exp) * FP_SCALE
        x = (pad.center_x_mm - pad.width_mm / 2.0 - sm_exp) * FP_SCALE
        y = -(pad.center_y_mm + pad.height_mm / 2.0 + sm_exp) * FP_SCALE
        cx = pad.center_x_mm * FP_SCALE
        cy = -pad.center_y_mm * FP_SCALE
        rot_attr = (
            f' transform="rotate({_fmt(-pad.rotation_deg)} {_fmt(cx)} {_fmt(cy)})"'
            if pad.rotation_deg % 360 != 0
            else ""
        )
        sm_items.append(
            f'<rect x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'rx="1.2"{rot_attr} fill="#22c55e" fill-opacity="0.22" stroke="#22c55e" '
            'stroke-opacity="0.55" stroke-width="0.7"/>'
        )
    parts.append(f'<g class="fp-layer" data-layer="soldermask">{"".join(sm_items)}</g>')

    # Layer 2: Copper Pads（顶层焊盘红 + 编号，支持旋转焊盘）
    pad_items: list[str] = []
    for pad in fp.pads:
        w = pad.width_mm * FP_SCALE
        h = pad.height_mm * FP_SCALE
        x = (pad.center_x_mm - pad.width_mm / 2.0) * FP_SCALE
        y = -(pad.center_y_mm + pad.height_mm / 2.0) * FP_SCALE
        cx = pad.center_x_mm * FP_SCALE
        cy = -pad.center_y_mm * FP_SCALE
        fill = "#b91c1c" if pad.is_exposed_pad else "#ef4444"
        stroke = "#fca5a5" if pad.is_exposed_pad else "#fecaca"
        rx = min(pad.radius_mm * FP_SCALE, min(w, h) / 2.0)
        rot_attr = (
            f' transform="rotate({_fmt(-pad.rotation_deg)} {_fmt(cx)} {_fmt(cy)})"'
            if pad.rotation_deg % 360 != 0
            else ""
        )
        pad_items.append(
            f'<rect class="pad-rect" data-pad="{_esc(pad.number)}" '
            f'x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'rx="{_fmt(rx)}"{rot_attr} fill="{fill}" fill-opacity="0.9" stroke="{stroke}" stroke-width="0.7">'
            f'<title>Pad {_esc(pad.number)} ({pad.center_x_mm:.2f}, {pad.center_y_mm:.2f}) mm '
            f'[{pad.width_mm:.2f}x{pad.height_mm:.2f} mm]</title></rect>'
        )
        font_sz = max(3.6, min(10.0, min(w, h) * (0.42 if pad.is_exposed_pad else 0.72)))
        pad_items.append(
            f'<text x="{_fmt(cx)}" y="{_fmt(cy)}" fill="#fff" font-size="{_fmt(font_sz)}" '
            'font-family="ui-monospace,Consolas,monospace" text-anchor="middle" '
            f'dominant-baseline="central" pointer-events="none">{_esc(pad.number)}</text>'
        )
    parts.append(f'<g class="fp-layer" data-layer="pads">{"".join(pad_items)}</g>')

    # Layer 3: IPC-7525 Stencil Windowpane（Layer 7 钢网分块青色网格）
    st_items: list[str] = []
    for idx, ap in enumerate(fp.stencil_apertures, start=1):
        w = ap.width_mm * FP_SCALE
        h = ap.height_mm * FP_SCALE
        x = (ap.center_x_mm - ap.width_mm / 2.0) * FP_SCALE
        y = -(ap.center_y_mm + ap.height_mm / 2.0) * FP_SCALE
        ar_txt = f" AR={ap.area_ratio:.2f}" if ap.area_ratio is not None else ""
        st_items.append(
            f'<rect x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            'fill="#06b6d4" fill-opacity="0.42" stroke="#67e8f9" stroke-width="1.1">'
            f'<title>Stencil #{idx} ({ap.width_mm:.3f}x{ap.height_mm:.3f} mm){ar_txt}</title></rect>'
        )
    parts.append(f'<g class="fp-layer" data-layer="stencil">{"".join(st_items)}</g>')

    # Layer 4: Thermal Vias（金色孔环 + 深色钻孔）
    via_items: list[str] = []
    for idx, via in enumerate(fp.thermal_vias, start=1):
        cx = via.center_x_mm * FP_SCALE
        cy = -via.center_y_mm * FP_SCALE
        r_pad = (via.pad_mm / 2.0) * FP_SCALE
        r_drill = (via.drill_mm / 2.0) * FP_SCALE
        via_items.append(
            f'<circle cx="{_fmt(cx)}" cy="{_fmt(cy)}" r="{_fmt(r_pad)}" '
            'fill="#f59e0b" stroke="#fef3c7" stroke-width="0.7">'
            f'<title>Thermal Via #{idx} drill={via.drill_mm:.2f}mm pad={via.pad_mm:.2f}mm</title></circle>'
            f'<circle cx="{_fmt(cx)}" cy="{_fmt(cy)}" r="{_fmt(r_drill)}" fill="#0b1120"/>'
        )
    parts.append(f'<g class="fp-layer" data-layer="vias">{"".join(via_items)}</g>')

    # Layer 5: Silkscreen & Pin 1 Marker（收敛屏显线宽至 1.2~1.8px，防止遮盖外圈 Courtyard）
    silk_items: list[str] = []
    for poly in fp.silkscreen:
        pts_str = _poly_points_svg(poly.points_mm, closed=poly.closed)
        sw = min(1.8, max(1.2, poly.width_mm * FP_SCALE * 0.45))
        silk_items.append(
            f'<polyline points="{pts_str}" fill="none" stroke="#facc15" '
            f'stroke-width="{_fmt(sw)}" stroke-linejoin="round"/>'
        )
    if fp.pin1_marker_mm is not None:
        mx, my = fp.pin1_marker_mm
        r = PIN1_MARKER_RADIUS_MM
        tri = [(mx - r, my - r), (mx - r, my + r), (mx + r, my)]
        tri_pts = _poly_points_svg(tri, closed=True)
        silk_items.append(
            f'<polygon class="pin1-marker" data-x="{_fmt(mx * FP_SCALE)}" '
            f'data-y="{_fmt(-my * FP_SCALE)}" points="{tri_pts}" '
            'fill="#facc15" fill-opacity="0.35" stroke="#facc15" stroke-width="1.5">'
            '<title>Pin 1 Polarity Marker</title></polygon>'
        )
    parts.append(f'<g class="fp-layer" data-layer="silkscreen">{"".join(silk_items)}</g>')

    # Layer 6: Courtyard（绘制于 silkscreen 之上，确保黄丝印与灰虚线外框同时清晰可辨）
    court_pts = (
        _poly_points_svg(fp.courtyard.points_mm, closed=fp.courtyard.closed)
        if fp.courtyard is not None
        else _poly_points_svg(
            [(-fp.courtyard_x_mm, fp.courtyard_y_mm),
             (fp.courtyard_x_mm, fp.courtyard_y_mm),
             (fp.courtyard_x_mm, -fp.courtyard_y_mm),
             (-fp.courtyard_x_mm, -fp.courtyard_y_mm)],
            closed=True,
        )
    )
    parts.append(
        '<g class="fp-layer" data-layer="courtyard">'
        f'<polyline points="{court_pts}" fill="none" stroke="#cbd5e1" '
        'stroke-width="1.3" stroke-dasharray="5 3"/>'
        "</g>"
    )

    # Layer 7: IPC 尺寸标尺线（Z_max 置顶，G_min 与 X_max/Gap 分两行居中排版防裁断）
    dim_items: list[str] = []
    z_max = fp.calc_trace.get("Z_max_mm")
    g_min = fp.calc_trace.get("G_min_mm")
    x_max = fp.calc_trace.get("X_max_mm")
    pad_gap = fp.calc_trace.get("pad_gap_mm")
    if isinstance(z_max, (int, float)):
        zx1 = -(z_max / 2.0) * FP_SCALE
        zx2 = (z_max / 2.0) * FP_SCALE
        zy = -max(ys) * FP_SCALE - top_margin_px * 0.45
        dim_items.append(
            f'<line x1="{_fmt(zx1)}" y1="{_fmt(zy)}" x2="{_fmt(zx2)}" y2="{_fmt(zy)}" '
            'stroke="#38bdf8" stroke-width="1.2"/>'
            f'<line x1="{_fmt(zx1)}" y1="{_fmt(zy - 4)}" x2="{_fmt(zx1)}" y2="{_fmt(zy + 4)}" '
            'stroke="#38bdf8" stroke-width="1.2"/>'
            f'<line x1="{_fmt(zx2)}" y1="{_fmt(zy - 4)}" x2="{_fmt(zx2)}" y2="{_fmt(zy + 4)}" '
            'stroke="#38bdf8" stroke-width="1.2"/>'
            f'<text x="0" y="{_fmt(zy - 6)}" fill="#7dd3fc" font-size="9.5" '
            'font-family="ui-monospace,Consolas,monospace" text-anchor="middle">'
            f'Zmax = {z_max:.3f} mm</text>'
        )
    if isinstance(g_min, (int, float)):
        gx1 = -(g_min / 2.0) * FP_SCALE
        gx2 = (g_min / 2.0) * FP_SCALE
        gy = -min(ys) * FP_SCALE + bottom_margin_px * 0.34
        line2_parts: list[str] = []
        if isinstance(x_max, (int, float)):
            line2_parts.append(f"Xmax = {x_max:.3f} mm")
        if isinstance(pad_gap, (int, float)):
            line2_parts.append(f"Gap = {pad_gap:.3f} mm")
        line2_svg = (
            f'<text x="0" y="{_fmt(gy + 25)}" fill="#c4b5fd" font-size="9.0" '
            'font-family="ui-monospace,Consolas,monospace" text-anchor="middle">'
            f'{" | ".join(line2_parts)}</text>'
            if line2_parts
            else ""
        )
        dim_items.append(
            f'<line x1="{_fmt(gx1)}" y1="{_fmt(gy)}" x2="{_fmt(gx2)}" y2="{_fmt(gy)}" '
            'stroke="#a78bfa" stroke-width="1.2"/>'
            f'<line x1="{_fmt(gx1)}" y1="{_fmt(gy - 4)}" x2="{_fmt(gx1)}" y2="{_fmt(gy + 4)}" '
            'stroke="#a78bfa" stroke-width="1.2"/>'
            f'<line x1="{_fmt(gx2)}" y1="{_fmt(gy - 4)}" x2="{_fmt(gx2)}" y2="{_fmt(gy + 4)}" '
            'stroke="#a78bfa" stroke-width="1.2"/>'
            f'<text x="0" y="{_fmt(gy + 13)}" fill="#c4b5fd" font-size="9.5" '
            'font-family="ui-monospace,Consolas,monospace" text-anchor="middle">'
            f'Gmin = {g_min:.3f} mm</text>'
            f"{line2_svg}"
        )
    parts.append(f'<g class="fp-layer" data-layer="dimensions">{"".join(dim_items)}</g>')
    parts.append("</svg>")
    return "".join(parts)


def render_symbol_svgs(symbol: SymbolGeom) -> list[dict]:
    """将 SymbolGeom 的每个 Unit 渲染为独立嵌入式 SVG（与 EasyEDA Pro PART 同构，Y-up → Y-down）。"""
    rendered_units: list[dict] = []
    for unit in symbol.units:
        layout = layout_unit_local(unit)
        min_x, min_y, max_x, max_y = layout.bbox
        pad_x = 42.0
        pad_y = 26.0
        vb_min_x = (min_x - pad_x) * SYM_SCALE
        vb_min_y = -(max_y + pad_y) * SYM_SCALE
        vb_w = (max_x - min_x + 2.0 * pad_x) * SYM_SCALE
        vb_h = (max_y - min_y + 2.0 * pad_y) * SYM_SCALE

        bx = layout.body_left * SYM_SCALE
        by = -layout.body_top * SYM_SCALE
        bw = (layout.body_right - layout.body_left) * SYM_SCALE
        bh = (layout.body_top - layout.body_bottom) * SYM_SCALE

        parts: list[str] = [
            (
                f'<svg xmlns="http://www.w3.org/2000/svg" class="pinseal-svg sym-svg" '
                f'viewBox="{_fmt(vb_min_x)} {_fmt(vb_min_y)} {_fmt(vb_w)} {_fmt(vb_h)}" '
                f'role="img" aria-label="{_esc(symbol.part_number)} Unit {unit.unit_number} {_esc(unit.unit_name)}">'
            ),
            (
                f'<rect x="{_fmt(vb_min_x)}" y="{_fmt(vb_min_y)}" width="{_fmt(vb_w)}" '
                f'height="{_fmt(vb_h)}" fill="#ffffff"/>'
            ),
            (
                f'<rect x="{_fmt(bx)}" y="{_fmt(by)}" width="{_fmt(bw)}" height="{_fmt(bh)}" '
                'fill="#fefce8" stroke="#b91c1c" stroke-width="2.0" rx="2"/>'
            ),
            (
                f'<text x="{_fmt(bx)}" y="{_fmt(by - 8)}" fill="#1d4ed8" font-size="11" '
                'font-weight="700" font-family="ui-monospace,Consolas,monospace">'
                f'U1.{unit.unit_number} · {_esc(unit.unit_name)} ({len(unit.pins)} pins)</text>'
            ),
        ]

        for lp in layout.pins:
            p = lp.pin
            x1 = lp.x * SYM_SCALE
            y1 = -lp.y * SYM_SCALE
            length = p.length_canvas * SYM_SCALE
            if p.side == "LEFT":
                x2, y2 = x1 + length, y1
                name_x, name_anchor = x2 + 6.0, "start"
                num_x, num_anchor = x2 - 4.0, "end"
            elif p.side == "RIGHT":
                x2, y2 = x1 - length, y1
                name_x, name_anchor = x2 - 6.0, "end"
                num_x, num_anchor = x2 + 4.0, "start"
            elif p.side == "TOP":
                x2, y2 = x1, y1 + length
                name_x, name_anchor = x1, "middle"
                num_x, num_anchor = x1 + 6.0, "start"
            else:
                x2, y2 = x1, y1 - length
                name_x, name_anchor = x1, "middle"
                num_x, num_anchor = x1 + 6.0, "start"

            color = _ELEC_COLOR.get(p.electrical_type, "#334155")
            parts.append(
                f'<g class="sym-pin" data-pin="{_esc(p.number)}">'
                f'<line x1="{_fmt(x1)}" y1="{_fmt(y1)}" x2="{_fmt(x2)}" y2="{_fmt(y2)}" '
                f'stroke="{color}" stroke-width="1.8"/>'
                f'<circle cx="{_fmt(x1)}" cy="{_fmt(y1)}" r="2.6" fill="#fff" '
                f'stroke="{color}" stroke-width="1.4"/>'
                f'<text x="{_fmt(num_x)}" y="{_fmt(y1 - 4.5)}" fill="#475569" font-size="9" '
                f'font-family="ui-monospace,Consolas,monospace" text-anchor="{num_anchor}">'
                f'{_esc(p.number)}</text>'
                f'<text x="{_fmt(name_x)}" y="{_fmt(y1 + 3.2)}" fill="#0f172a" font-size="9.5" '
                f'font-weight="600" font-family="ui-monospace,Consolas,monospace" '
                f'text-anchor="{name_anchor}">{_esc(p.name)}</text>'
                f'<title>Pin {_esc(p.number)}: {_esc(p.name)} ({_esc(p.electrical_type)})</title>'
                "</g>"
            )

        parts.append("</svg>")
        rendered_units.append({
            "unit_number": unit.unit_number,
            "unit_name": unit.unit_name,
            "pin_count": len(unit.pins),
            "svg": "".join(parts),
        })
    return rendered_units
