"""纯 Python 数据手册风格分层封装 SVG 与多 Unit 原理图符号 SVG 渲染器。

浅色工程风改版（2026-12-30，表现层改版任务）：
- 封装图按数据手册工程绘制规范呈现：浅灰本体 + 左上倒角 + 橙色 Pin1 实心三角、
  金色焊盘（真实求解坐标，绝不示意性等距排布）、灰 EPAD、蓝灰半透明钢网开窗、
  白底灰圈散热过孔、底部单条尺寸线（中央白底数值）与灰小字参数行。
- 图层组（``data-layer``）：``body`` / ``pads`` / ``stencil`` / ``vias`` / ``keepout`` /
  ``dims``，与看板图层开关一一对应（禁布区默认隐藏）。
- 熔断高亮：冲突焊盘红色描边 + 引出线 + 等宽红标（如 ``PIN 12 / DUPLICATED``）；
  几何类熔断高亮最小间隙焊盘对并标注实测值。

坐标系红线（PROJECT_STATE Phase 5，继续遵守）：
- ``FootprintGeom`` 与 ``SymbolGeom`` 均为 **Y-up**（``+Y`` 向上，Pin 1 在左上 ``(-X, +Y)``）；
- 浏览器 SVG 画布为 **Y-down**；本模块对全部几何坐标显式执行 ``svg_y = -geom_y`` 映射
  （绝不对整张 SVG 施加 ``scale(1, -1)`` 导致文字镜像倒置）。
- 全部文本均经 ``html.escape(..., quote=True)`` 转义，防特殊引脚名（如 ``I/O``、``<``、``&``）破坏 SVG DOM。
"""

from __future__ import annotations

import html

from pinseal.eda.emitter_symbol import layout_unit_local
from pinseal.models import (
    FootprintGeom,
    PackageDimsIR,
    SymbolGeom,
    is_dim_missing_or_nonpositive,
)

FP_SCALE = 24.0   # 封装缩放：24 px / mm（大尺度避免浏览器极小字号与细线舍入畸变）
SYM_SCALE = 2.4   # 符号缩放：2.4 px / canvas_unit
PIN1_MARKER_RADIUS_MM = 0.40

# 浅色工程风设计令牌（与 audit_report.html.j2 :root 保持一致）
INK_BODY = "#3c424a"       # 本体描边 / 结构件深灰
PAD_GOLD = "#c9a35c"       # 焊盘金
PAD_GOLD_EDGE = "#a07f3d"  # 焊盘描边
EPAD_GRAY = "#e4e7ea"      # EPAD 灰
STENCIL_BLUE = "#a8c2d6"   # 钢网开窗蓝灰（半透明）
VIA_RING = "#8a9099"       # 散热过孔灰圈
NUM_GRAY = "#8a9099"       # 脚号灰
TXT_DARK = "#17191d"       # 主文字
ERR_RED = "#d64541"        # 熔断红
ACCENT_ORANGE = "#e8730c"  # Pin1 三角 / 唯一强调色
KEEP_DASH = "#d64541"      # 禁布区红虚线


def _esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def _fmt(v: float) -> str:
    return f"{v:.2f}"


def _poly_points_svg(points_mm: list[tuple[float, float]], *, closed: bool) -> str:
    pts = list(points_mm)
    if closed and len(pts) >= 2 and pts[0] != pts[-1]:
        pts.append(pts[0])
    return " ".join(f"{_fmt(x * FP_SCALE)},{_fmt(-y * FP_SCALE)}" for x, y in pts)


def _side_groups(
    fp: FootprintGeom,
    package: PackageDimsIR | None,
) -> dict[str, list]:
    """按 JEDEC 逆时针语义把外围焊盘分成 LEFT/BOTTOM/RIGHT/TOP 四组（EPAD 除外）。

    优先使用封装 IR 的 ``pins_per_side``（左/下/右/上真实脚数）做几何配对，
    无 ``pins_per_side`` 时不分组（返回空表，不画脚号）。
    """
    if package is None or package.pins_per_side is None:
        return {}
    n_left, n_bottom, n_right, n_top = package.pins_per_side
    outer = [p for p in fp.pads if not p.is_exposed_pad]
    if len(outer) != package.pin_count:
        return {}
    by_x = sorted(outer, key=lambda p: p.center_x_mm)
    left = sorted(by_x[:n_left], key=lambda p: -p.center_y_mm) if n_left else []
    right = sorted(by_x[len(outer) - n_right:], key=lambda p: p.center_y_mm) if n_right else []
    middle = by_x[n_left:len(outer) - n_right] if n_right else by_x[n_left:]
    by_y = sorted(middle, key=lambda p: -p.center_y_mm)
    top = sorted(by_y[:n_top], key=lambda p: -p.center_x_mm) if n_top else []
    bottom = sorted(by_y[n_top:], key=lambda p: p.center_x_mm) if n_bottom else []
    return {"LEFT": left, "BOTTOM": bottom, "RIGHT": right, "TOP": top}


def _pin_label_positions(side: str, pad) -> tuple[float, float, str]:
    """返回脚号文本的 SVG 锚点 (x, y) 与 text-anchor（放在焊盘外侧）。"""
    cx = pad.center_x_mm * FP_SCALE
    cy = -pad.center_y_mm * FP_SCALE
    hw = pad.width_mm * FP_SCALE / 2.0
    hh = pad.height_mm * FP_SCALE / 2.0
    if side == "LEFT":
        return cx - hw - 5.0, cy, "end"
    if side == "RIGHT":
        return cx + hw + 5.0, cy, "start"
    if side == "TOP":
        return cx, cy - hh - 5.0, "middle"
    return cx, cy + hh + 11.0, "middle"


def _keepout_rect(fp: FootprintGeom, chip_rules) -> list[str]:
    """禁布区红色虚线框：按锚点引脚焊盘外接盒 + clearance（全部来自真实规则参数）。

    说明：REGION 的板级落盘坐标以板原点为中心（Phase 3 已知限制），封装级只能
    按「锚点焊盘外扩 clearance」忠实呈现约束范围；锚点在封装中找不到时不画（绝不编造）。
    """
    items: list[str] = []
    if chip_rules is None:
        return items
    for rule in getattr(chip_rules, "keepout_rules", []) or []:
        anchors = [str(a).strip() for a in (rule.anchor_pins or [])]
        pads = [p for p in fp.pads if p.number.strip() in anchors]
        if not pads or rule.clearance_mm <= 0:
            continue
        x1 = min(p.center_x_mm - p.width_mm / 2 for p in pads) - rule.clearance_mm
        x2 = max(p.center_x_mm + p.width_mm / 2 for p in pads) + rule.clearance_mm
        y1 = min(p.center_y_mm - p.height_mm / 2 for p in pads) - rule.clearance_mm
        y2 = max(p.center_y_mm + p.height_mm / 2 for p in pads) + rule.clearance_mm
        rx, ry = x1 * FP_SCALE, -y2 * FP_SCALE
        rw, rh = (x2 - x1) * FP_SCALE, (y2 - y1) * FP_SCALE
        items.append(
            f'<rect x="{_fmt(rx)}" y="{_fmt(ry)}" width="{_fmt(rw)}" height="{_fmt(rh)}" '
            f'fill="none" stroke="{KEEP_DASH}" stroke-width="1.4" stroke-dasharray="6 4">'
            f"<title>{_esc(rule.zone_name)} · 净空 {rule.clearance_mm:.2f} mm "
            f"（锚点 {_esc(','.join(anchors))} · p.{rule.evidence_page}）</title></rect>"
        )
    return items


def render_footprint_svg(
    fp: FootprintGeom,
    *,
    package: PackageDimsIR | None = None,
    part_number: str = "",
    conflicts: list[dict] | None = None,
    gap_highlight: dict | None = None,
    chip_rules=None,
    manual_epad_filled: bool = False,
    epad_source_label: str = "",
) -> str:
    """将 FootprintGeom 渲染为数据手册风格分层 SVG（Y-up → SVG Y-down，零外链）。

    - ``package``：封装 IR（本体尺寸 / 脚距 / EPAD / 家族），缺省时不画本体与脚号（仅几何）；
    - ``conflicts``：``[{"number": "12", "tag": "DUPLICATED"}]``，冲突焊盘红框 + 红标；
    - ``gap_highlight``：``{"pair": ("n1", "n2"), "value_mm": 0.06}``，间隙熔断高亮。
    """
    conflicts = conflicts or []
    conflict_by_num = {str(c.get("number", "")).strip(): c for c in conflicts}

    xs: list[float] = []
    ys: list[float] = []
    body_x_mm = body_y_mm = 0.0
    if package is not None:
        body_x_mm = package.body_x.nom_mm
        body_y_mm = package.body_y.nom_mm
        xs += [-body_x_mm / 2, body_x_mm / 2]
        ys += [-body_y_mm / 2, body_y_mm / 2]
    else:
        for poly in fp.silkscreen:
            for px, py in poly.points_mm:
                xs.extend((px, -px))
                ys.extend((py, -py))
    for pad in fp.pads:
        xs.extend((pad.center_x_mm - pad.width_mm / 2.0, pad.center_x_mm + pad.width_mm / 2.0))
        ys.extend((pad.center_y_mm - pad.height_mm / 2.0, pad.center_y_mm + pad.height_mm / 2.0))
    if not xs or not ys:
        return '<svg xmlns="http://www.w3.org/2000/svg" class="pinseal-svg fp-svg" viewBox="0 0 360 240"></svg>'

    span_x = max(abs(v) for v in xs)
    span_y = max(abs(v) for v in ys)
    margin_mm = max(2.2, max(span_x, span_y) * 0.30)
    raw_min_x = (-span_x - margin_mm) * FP_SCALE
    raw_max_x = (span_x + margin_mm) * FP_SCALE
    raw_w = raw_max_x - raw_min_x
    min_vb_w = 360.0
    if raw_w < min_vb_w:
        vb_w = min_vb_w
        vb_min_x = -(vb_w / 2.0)
    else:
        vb_w = raw_w
        vb_min_x = raw_min_x

    top_margin_px = margin_mm * FP_SCALE
    bottom_margin_px = max(top_margin_px, 76.0)
    vb_min_y = -span_y * FP_SCALE - top_margin_px
    vb_h = 2 * span_y * FP_SCALE + top_margin_px + bottom_margin_px

    parts: list[str] = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" class="pinseal-svg fp-svg" '
            f'viewBox="{_fmt(vb_min_x)} {_fmt(vb_min_y)} {_fmt(vb_w)} {_fmt(vb_h)}" '
            f'role="img" aria-label="{_esc(fp.package_name)} footprint">'
        ),
        (
            f'<rect x="{_fmt(vb_min_x)}" y="{_fmt(vb_min_y)}" width="{_fmt(vb_w)}" '
            f'height="{_fmt(vb_h)}" fill="#ffffff"/>'
        ),
    ]

    # ------------------------------------------------ 本体层（body）：浅灰填充 + 左上倒角 + Pin1 三角
    body_items: list[str] = []
    body_label_items: list[str] = []  # 本体中央文字：单独一组置顶绘制，避免被 EPAD/钢网盖住
    if package is not None:
        bx0, bx1 = -body_x_mm / 2 * FP_SCALE, body_x_mm / 2 * FP_SCALE
        by0, by1 = -body_y_mm / 2 * FP_SCALE, body_y_mm / 2 * FP_SCALE
        cham = min(max(0.13 * min(body_x_mm, body_y_mm), 0.6), 1.1) * FP_SCALE
        body_path = (
            f"M {_fmt(bx0 + cham)},{_fmt(by0)} L {_fmt(bx1)},{_fmt(by0)} "
            f"L {_fmt(bx1)},{_fmt(by1)} L {_fmt(bx0)},{_fmt(by1)} "
            f"L {_fmt(bx0)},{_fmt(by0 + cham)} Z"
        )
        body_items.append(
            f'<path d="{body_path}" fill="#f7f8f9" stroke="{INK_BODY}" '
            'stroke-width="1.5" stroke-linejoin="miter"/>'
        )
        # Pin 1 橙色实心三角（倒角内侧，唯一强调色用途之一）
        tri = (
            f"{_fmt(bx0 + 0.30 * cham)},{_fmt(by0 + 1.15 * cham)} "
            f"{_fmt(bx0 + 1.15 * cham)},{_fmt(by0 + 0.30 * cham)} "
            f"{_fmt(bx0 + 1.15 * cham)},{_fmt(by0 + 1.15 * cham)}"
        )
        body_items.append(
            f'<polygon class="pin1-marker" data-x="{_fmt(bx0 + 0.7 * cham)}" '
            f'data-y="{_fmt(by0 + 0.7 * cham)}" points="{tri}" fill="{ACCENT_ORANGE}">'
            "<title>Pin 1 极性标记</title></polygon>"
        )
        if part_number:
            body_w_px = bx1 - bx0
            part_fs = min(13.0, max(8.0, (body_w_px - 10.0) / max(len(part_number) * 0.65, 1.0)))
            pkg_fs = min(9.5, max(7.0, (body_w_px - 10.0) / max(len(fp.package_name) * 0.62, 1.0)))
            # 白底衬：实体白底 + 细边框垫在两行文字下方，保证 EPAD/钢网/过孔之上清晰可读
            part_w = len(part_number) * 0.65 * part_fs
            pkg_w = len(fp.package_name) * 0.62 * pkg_fs
            plate_w = min(max(part_w, pkg_w) + 16.0, body_w_px - 8.0)
            cy_center = by0 + (by1 - by0) / 2
            body_label_items.append(
                f'<rect class="body-label-plate" x="{_fmt(-plate_w / 2)}" '
                f'y="{_fmt(cy_center - 15.5)}" width="{_fmt(plate_w)}" height="38" '
                'fill="#ffffff" stroke="#e3e5e8" stroke-width="0.8"/>'
            )
            body_label_items.append(
                f'<text x="0" y="{_fmt(cy_center - 2.0)}" fill="{TXT_DARK}" '
                f'font-size="{_fmt(part_fs)}" font-weight="700" '
                'font-family="ui-monospace,Consolas,monospace" '
                f'text-anchor="middle" dominant-baseline="central">{_esc(part_number)}</text>'
            )
            body_label_items.append(
                f'<text x="0" y="{_fmt(cy_center + 14.0)}" fill="{NUM_GRAY}" '
                f'font-size="{_fmt(pkg_fs)}" font-family="ui-monospace,Consolas,monospace" '
                f'text-anchor="middle" dominant-baseline="central">{_esc(fp.package_name)}</text>'
            )
            # 复测整改：零值/缺失 EPAD 与 None 同口径——不画假 EPAD 矩形，
            # 在本体内用橙色提示字明确标出待人工补填（绝不显示 0.00 × 0.00）
            if package.has_exposed_pad and (
                is_dim_missing_or_nonpositive(package.epad_x)
                or is_dim_missing_or_nonpositive(package.epad_y)
            ):
                # 不画假 EPAD 矩形，仅在本体内用橙色提示字明确标出待人工补填
                body_label_items.append(
                    f'<text class="epad-pending-note" x="0" y="{_fmt(cy_center + 32.0)}" '
                    f'fill="{ACCENT_ORANGE}" font-size="8.5" font-weight="700" '
                    'font-family="ui-monospace,Consolas,monospace" '
                    'text-anchor="middle" dominant-baseline="central">EPAD 尺寸待人工补填</text>'
                )
    else:
        # 兜底（仅测试直调路径）：以真实求解的 Pin1 标记位画三角
        if fp.pin1_marker_mm is not None:
            mx, my = fp.pin1_marker_mm
            r = PIN1_MARKER_RADIUS_MM
            tri = [(mx - r, my - r), (mx - r, my + r), (mx + r, my)]
            body_items.append(
                f'<polygon class="pin1-marker" data-x="{_fmt(mx * FP_SCALE)}" '
                f'data-y="{_fmt(-my * FP_SCALE)}" points="{_poly_points_svg(tri, closed=True)}" '
                f'fill="{ACCENT_ORANGE}"><title>Pin 1 极性标记</title></polygon>'
            )
    parts.append(f'<g class="fp-layer" data-layer="body">{"".join(body_items)}</g>')

    # ------------------------------------------------ 焊盘层（pads）：金色真实坐标 + 冲突红框
    pad_items: list[str] = []
    for pad in fp.pads:
        w = pad.width_mm * FP_SCALE
        h = pad.height_mm * FP_SCALE
        x = (pad.center_x_mm - pad.width_mm / 2.0) * FP_SCALE
        y = -(pad.center_y_mm + pad.height_mm / 2.0) * FP_SCALE
        cx = pad.center_x_mm * FP_SCALE
        cy = -pad.center_y_mm * FP_SCALE
        rx = min(pad.radius_mm * FP_SCALE, min(w, h) / 2.0)
        rot_attr = (
            f' transform="rotate({_fmt(-pad.rotation_deg)} {_fmt(cx)} {_fmt(cy)})"'
            if pad.rotation_deg % 360 != 0
            else ""
        )
        fill = EPAD_GRAY if pad.is_exposed_pad else PAD_GOLD
        stroke = "#9aa1a9" if pad.is_exposed_pad else PAD_GOLD_EDGE
        cnum = conflict_by_num.get(pad.number.strip())
        hl = (
            f' data-conflict="{_esc(cnum.get("tag", ""))}"'
            if cnum is not None
            else ""
        )
        pad_items.append(
            f'<rect class="pad-rect" data-pad="{_esc(pad.number)}"{hl} '
            f'x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'rx="{_fmt(rx)}"{rot_attr} fill="{fill}" stroke="{stroke}" stroke-width="0.7">'
            f"<title>脚 {_esc(pad.number)} ({pad.center_x_mm:.2f}, {pad.center_y_mm:.2f}) mm "
            f"[{pad.width_mm:.2f}×{pad.height_mm:.2f} mm]</title></rect>"
        )
    parts.append(f'<g class="fp-layer" data-layer="pads">{"".join(pad_items)}</g>')

    # ------------------------------------------------ 钢网层（stencil）：蓝灰半透明分块开窗
    st_items: list[str] = []
    for idx, ap in enumerate(fp.stencil_apertures, start=1):
        w = ap.width_mm * FP_SCALE
        h = ap.height_mm * FP_SCALE
        x = (ap.center_x_mm - ap.width_mm / 2.0) * FP_SCALE
        y = -(ap.center_y_mm + ap.height_mm / 2.0) * FP_SCALE
        st_items.append(
            f'<rect x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" height="{_fmt(h)}" '
            f'fill="{STENCIL_BLUE}" fill-opacity="0.55" stroke="{STENCIL_BLUE}" stroke-width="0.8">'
            f"<title>钢网 #{idx} ({ap.width_mm:.3f}×{ap.height_mm:.3f} mm)"
            + (f" AR={ap.area_ratio:.2f}</title>" if ap.area_ratio is not None else "</title>")
            + "</rect>"
        )
    parts.append(f'<g class="fp-layer" data-layer="stencil">{"".join(st_items)}</g>')

    # ------------------------------------------------ 过孔层（vias）：白底灰圈
    via_items: list[str] = []
    for idx, via in enumerate(fp.thermal_vias, start=1):
        cx = via.center_x_mm * FP_SCALE
        cy = -via.center_y_mm * FP_SCALE
        r_pad = (via.pad_mm / 2.0) * FP_SCALE
        r_drill = (via.drill_mm / 2.0) * FP_SCALE
        via_items.append(
            f'<circle cx="{_fmt(cx)}" cy="{_fmt(cy)}" r="{_fmt(r_pad)}" '
            f'fill="#ffffff" stroke="{VIA_RING}" stroke-width="1.0">'
            f"<title>散热过孔 #{idx} 钻 {via.drill_mm:.2f} mm 盘 {via.pad_mm:.2f} mm</title></circle>"
            f'<circle cx="{_fmt(cx)}" cy="{_fmt(cy)}" r="{_fmt(r_drill)}" '
            f'fill="#ffffff" stroke="{VIA_RING}" stroke-width="0.8"/>'
        )
    parts.append(f'<g class="fp-layer" data-layer="vias">{"".join(via_items)}</g>')

    # ------------------------------------------------ 禁布区层（keepout）：红虚线框（默认隐藏，JS 开关显示）
    keepout_html = "".join(_keepout_rect(fp, chip_rules))
    parts.append(
        f'<g class="fp-layer" data-layer="keepout" style="display:none">{keepout_html}</g>'
    )

    # ------------------------------------------------ 冲突高亮：红描边框 + 引出线 + 等宽红标
    hl_items: list[str] = []
    vb_max_x = vb_min_x + vb_w
    vb_max_y = vb_min_y + vb_h
    for pad in fp.pads:
        cnum = conflict_by_num.get(pad.number.strip())
        if cnum is None:
            continue
        x = (pad.center_x_mm - pad.width_mm / 2.0) * FP_SCALE
        y = -(pad.center_y_mm + pad.height_mm / 2.0) * FP_SCALE
        w = pad.width_mm * FP_SCALE
        h = pad.height_mm * FP_SCALE
        cx = pad.center_x_mm * FP_SCALE
        cy = -pad.center_y_mm * FP_SCALE
        rot_attr = (
            f' transform="rotate({_fmt(-pad.rotation_deg)} {_fmt(cx)} {_fmt(cy)})"'
            if pad.rotation_deg % 360 != 0
            else ""
        )
        raw_label = f'PIN {pad.number} / {cnum.get("tag", "CONFLICT")}'
        label = _esc(raw_label)
        label_w = max(64.0, len(raw_label) * 6.4 + 10.0)
        # 按焊盘所处象限向内侧摆放并钳位在 viewBox 内，避免右侧裁剪与压住倒角
        if cx > 0:
            lx = cx - w / 2 - 8.0 - label_w
            ax = x
        else:
            lx = cx + w / 2 + 8.0
            ax = x + w
        ly = (y - 12.0) if (cy > 0 and abs(cy) > abs(cx)) else (y + h + 12.0)
        lx = max(vb_min_x + 6.0, min(lx, vb_max_x - label_w - 6.0))
        ly = max(vb_min_y + 12.0, min(ly, vb_max_y - 12.0))
        box_attach_x = lx + label_w if (lx + label_w / 2.0) < cx else lx
        ay = y if ly < cy else (y + h)
        hl_items.append(
            f'<rect x="{_fmt(x - 1.8)}" y="{_fmt(y - 1.8)}" width="{_fmt(w + 3.6)}" '
            f'height="{_fmt(h + 3.6)}"{rot_attr} fill="none" stroke="{ERR_RED}" stroke-width="2.0"/>'
            f'<line x1="{_fmt(ax)}" y1="{_fmt(ay)}" '
            f'x2="{_fmt(box_attach_x)}" y2="{_fmt(ly)}" stroke="{ERR_RED}" stroke-width="1.0"/>'
            f'<rect x="{_fmt(lx)}" y="{_fmt(ly - 8.0)}" width="{_fmt(label_w)}" height="15" '
            f'fill="#ffffff" stroke="{ERR_RED}" stroke-width="0.8"/>'
            f'<text x="{_fmt(lx + 5.0)}" y="{_fmt(ly + 3.0)}" fill="{ERR_RED}" font-size="10.5" '
            'font-weight="700" font-family="ui-monospace,Consolas,monospace" '
            f'>{label}</text>'
        )
    if gap_highlight is not None:
        pair = gap_highlight.get("pair") or ()
        pads_pair = [p for p in fp.pads if p.number.strip() in {str(n).strip() for n in pair}]
        val = gap_highlight.get("value_mm")
        if len(pads_pair) == 2 and isinstance(val, (int, float)):
            for pad in pads_pair:
                x = (pad.center_x_mm - pad.width_mm / 2.0) * FP_SCALE
                y = -(pad.center_y_mm + pad.height_mm / 2.0) * FP_SCALE
                w = pad.width_mm * FP_SCALE
                h = pad.height_mm * FP_SCALE
                hl_items.append(
                    f'<rect x="{_fmt(x - 1.8)}" y="{_fmt(y - 1.8)}" width="{_fmt(w + 3.6)}" '
                    f'height="{_fmt(h + 3.6)}" fill="none" stroke="{ERR_RED}" stroke-width="2.0"/>'
                )
            p_x0 = min((p.center_x_mm - p.width_mm / 2.0) * FP_SCALE for p in pads_pair)
            p_x1 = max((p.center_x_mm + p.width_mm / 2.0) * FP_SCALE for p in pads_pair)
            p_y0 = min(-(p.center_y_mm + p.height_mm / 2.0) * FP_SCALE for p in pads_pair)
            p_y1 = max(-(p.center_y_mm - p.height_mm / 2.0) * FP_SCALE for p in pads_pair)
            mid_x = (p_x0 + p_x1) / 2.0
            mid_y = (p_y0 + p_y1) / 2.0
            label = f"间隙 {val:.2f} mm"
            label_w = max(58.0, len(label) * 7.2 + 10.0)
            same_col = abs(pads_pair[0].center_x_mm - pads_pair[1].center_x_mm) <= 1e-6
            if same_col:
                # 左右侧纵向相邻对：向内侧引出，避免盖住相邻焊盘与脚号
                if mid_x < 0:
                    lx = min(p_x1 + 10.0, vb_max_x - label_w - 6.0)
                    leader = (p_x1 + 1.8, mid_y, lx, mid_y)
                else:
                    lx = max(vb_min_x + 6.0, p_x0 - 10.0 - label_w)
                    leader = (p_x0 - 1.8, mid_y, lx + label_w, mid_y)
                ly = max(vb_min_y + 12.0, min(mid_y, vb_max_y - 12.0))
            else:
                # 上下侧横向相邻对：向内侧引出
                lx = max(vb_min_x + 6.0, min(mid_x - label_w / 2.0, vb_max_x - label_w - 6.0))
                if mid_y < 0:
                    ly = min(p_y1 + 14.0, vb_max_y - 12.0)
                    leader = (mid_x, p_y1 + 1.8, lx + label_w / 2.0, ly - 8.0)
                else:
                    ly = max(vb_min_y + 12.0, p_y0 - 14.0)
                    leader = (mid_x, p_y0 - 1.8, lx + label_w / 2.0, ly + 7.0)
            hl_items.append(
                f'<line x1="{_fmt(leader[0])}" y1="{_fmt(leader[1])}" '
                f'x2="{_fmt(leader[2])}" y2="{_fmt(leader[3])}" stroke="{ERR_RED}" stroke-width="1.0"/>'
                f'<rect x="{_fmt(lx)}" y="{_fmt(ly - 8.0)}" '
                f'width="{_fmt(label_w)}" height="15" fill="#ffffff" '
                f'stroke="{ERR_RED}" stroke-width="0.8"/>'
                f'<text x="{_fmt(lx + label_w / 2.0)}" y="{_fmt(ly + 3.0)}" fill="{ERR_RED}" font-size="10.5" '
                'font-weight="700" font-family="ui-monospace,Consolas,monospace" '
                f'text-anchor="middle">{_esc(label)}</text>'
            )
    if hl_items:
        parts.append(f'<g class="fp-layer" data-layer="conflicts">{"".join(hl_items)}</g>')

    # ------------------------------------------------ 脚号标注：只标每边首尾（灰等宽，熔断脚红色加粗）
    num_items: list[str] = []
    groups = _side_groups(fp, package)
    for side, pads in groups.items():
        if not pads:
            continue
        ends = [pads[0]] if len(pads) == 1 else [pads[0], pads[-1]]
        for pad in ends:
            lx, ly, anchor = _pin_label_positions(side, pad)
            cnum = conflict_by_num.get(pad.number.strip())
            color = ERR_RED if cnum is not None else NUM_GRAY
            weight = ' font-weight="700"' if cnum is not None else ""
            num_items.append(
                f'<text x="{_fmt(lx)}" y="{_fmt(ly)}" fill="{color}"{weight} font-size="10.5" '
                'font-family="ui-monospace,Consolas,monospace" '
                f'text-anchor="{anchor}" dominant-baseline="central">{_esc(pad.number)}</text>'
            )
    parts.append(f'<g class="fp-layer" data-layer="pin-numbers">{"".join(num_items)}</g>')

    # ------------------------------------------------ 标注层（dims）：底部单条尺寸线 + 参数行
    dim_items: list[str] = []
    if package is not None:
        dy = span_y * FP_SCALE + max(30.0, top_margin_px * 0.42)
        dx0, dx1 = -body_x_mm / 2 * FP_SCALE, body_x_mm / 2 * FP_SCALE
        dim_items.append(
            f'<line x1="{_fmt(dx0)}" y1="{_fmt(dy)}" x2="{_fmt(dx1)}" y2="{_fmt(dy)}" '
            f'stroke="{INK_BODY}" stroke-width="1.0"/>'
            f'<line x1="{_fmt(dx0)}" y1="{_fmt(dy - 5)}" x2="{_fmt(dx0)}" y2="{_fmt(dy + 5)}" '
            f'stroke="{INK_BODY}" stroke-width="1.0"/>'
            f'<line x1="{_fmt(dx1)}" y1="{_fmt(dy - 5)}" x2="{_fmt(dx1)}" y2="{_fmt(dy + 5)}" '
            f'stroke="{INK_BODY}" stroke-width="1.0"/>'
            # 小箭头（指向两端）
            f'<polygon points="{_fmt(dx0)},{_fmt(dy)} {_fmt(dx0 + 6)},{_fmt(dy - 2.6)} '
            f'{_fmt(dx0 + 6)},{_fmt(dy + 2.6)}" fill="{INK_BODY}"/>'
            f'<polygon points="{_fmt(dx1)},{_fmt(dy)} {_fmt(dx1 - 6)},{_fmt(dy - 2.6)} '
            f'{_fmt(dx1 - 6)},{_fmt(dy + 2.6)}" fill="{INK_BODY}"/>'
        )
        body_txt = f"{package.body_x.nom_mm:.2f} × {package.body_y.nom_mm:.2f}"
        tw = len(body_txt) * 7.2 + 12.0
        if tw <= (dx1 - dx0) - 16.0:
            dim_items.append(
                f'<rect x="{_fmt(-tw / 2)}" y="{_fmt(dy - 9)}" width="{_fmt(tw)}" height="16" '
                'fill="#ffffff"/>'
                f'<text x="0" y="{_fmt(dy + 3.5)}" fill="{TXT_DARK}" font-size="11.5" '
                'font-weight="600" font-family="ui-monospace,Consolas,monospace" '
                f'text-anchor="middle">{_esc(body_txt)}</text>'
            )
            meta_y = dy + 21.0
        else:
            # 窄封装（如 4mm QFN / SOIC）：文字放在尺寸线下方避免遮挡两端箭头
            dim_items.append(
                f'<text x="0" y="{_fmt(dy + 14.0)}" fill="{TXT_DARK}" font-size="11.0" '
                'font-weight="600" font-family="ui-monospace,Consolas,monospace" '
                f'text-anchor="middle">{_esc(body_txt)}</text>'
            )
            meta_y = dy + 28.0
        meta = f"PITCH {package.pitch_mm:.2f}"
        # 复测整改：零值/缺失 EPAD 与 None 同口径——meta 走"待人工补填"分支，绝不显示 0.00 × 0.00
        if (
            package.has_exposed_pad
            and not is_dim_missing_or_nonpositive(package.epad_x)
            and not is_dim_missing_or_nonpositive(package.epad_y)
        ):
            meta += f" · EPAD {package.epad_x.nom_mm:.2f} × {package.epad_y.nom_mm:.2f}"
            if manual_epad_filled:
                meta += "（人工补填）"
            elif epad_source_label:
                meta += f"（{epad_source_label}）"
        elif package.has_exposed_pad:
            if epad_source_label:
                meta += f" · EPAD {epad_source_label}"
            else:
                meta += " · EPAD 尺寸待人工补填"
        dim_items.append(
            f'<text x="0" y="{_fmt(meta_y)}" fill="{NUM_GRAY}" font-size="9.5" '
            'font-family="ui-monospace,Consolas,monospace" '
            f'text-anchor="middle">{_esc(meta)}</text>'
        )
    parts.append(f'<g class="fp-layer" data-layer="dims">{"".join(dim_items)}</g>')
    # 本体中央文字置顶重绘（与本体同属 body 图层开关，但绘制在最上层防止被 EPAD/钢网盖住）
    if body_label_items:
        parts.append(f'<g class="fp-layer" data-layer="body">{"".join(body_label_items)}</g>')
    parts.append("</svg>")
    return "".join(parts)


def render_symbol_svgs(symbol: SymbolGeom) -> list[dict]:
    """将 SymbolGeom 的每个 Unit 渲染为独立嵌入式 SVG（工程浅色风，Y-up → Y-down）。"""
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
                f'fill="#f7f8f9" stroke="{INK_BODY}" stroke-width="1.5"/>'
            ),
            (
                f'<text x="{_fmt(bx)}" y="{_fmt(by - 8)}" fill="{NUM_GRAY}" font-size="10" '
                'font-family="ui-monospace,Consolas,monospace">'
                f'U1.{unit.unit_number} · {_esc(unit.unit_name)} ({len(unit.pins)})</text>'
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

            is_gnd = p.electrical_type == "GND"
            is_pwr = p.electrical_type in ("POWER_IN", "POWER_OUT")
            color = "#b3261e" if is_gnd else ("#1e7a46" if is_pwr else "#4a5058")
            parts.append(
                f'<g class="sym-pin" data-pin="{_esc(p.number)}">'
                f'<line x1="{_fmt(x1)}" y1="{_fmt(y1)}" x2="{_fmt(x2)}" y2="{_fmt(y2)}" '
                f'stroke="{color}" stroke-width="1.5"/>'
                f'<circle cx="{_fmt(x1)}" cy="{_fmt(y1)}" r="2.4" fill="#ffffff" '
                f'stroke="{color}" stroke-width="1.2"/>'
                f'<text x="{_fmt(num_x)}" y="{_fmt(y1 - 4.5)}" fill="{NUM_GRAY}" font-size="9" '
                f'font-family="ui-monospace,Consolas,monospace" text-anchor="{num_anchor}">'
                f"{_esc(p.number)}</text>"
                f'<text x="{_fmt(name_x)}" y="{_fmt(y1 + 3.2)}" fill="{TXT_DARK}" font-size="9.5" '
                f'font-family="ui-monospace,Consolas,monospace" '
                f'text-anchor="{name_anchor}">{_esc(p.name)}</text>'
                f"<title>脚 {_esc(p.number)}: {_esc(p.name)} ({_esc(p.electrical_type)})</title>"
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
