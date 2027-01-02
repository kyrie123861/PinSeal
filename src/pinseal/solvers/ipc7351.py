"""IPC-7351B 焊盘求解器（100% 确定性，零 LLM 参与）。方案 §4.2。

坐标系：封装局部坐标，原点 = 封装中心，Y-up（Phase 0.5 真机实证），单位 mm；
落盘 `.epcb2` 时由 Phase 3 发射器统一换算 mil。

JEDEC 逆时针（CCW）引脚顺序（Pin 1 = 左侧最上方）：
左侧 `+Y → -Y`（上→下）→ 底侧 `-X → +X`（左→右）→ 右侧 `-Y → +Y`（下→上）→ 顶侧 `+X → -X`（右→左）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from pinseal.models import (
    DimensionRange,
    FootprintGeom,
    PackageDimsIR,
    PadGeom,
    PolylineGeom,
    is_dim_missing_or_nonpositive,
)

# 可配置公差参数（方案 §4.2 第 1 条）
FAB_TOLERANCE_MM = 0.10       # PCB 制造公差 F
PLACEMENT_TOLERANCE_MM = 0.05  # 贴片机贴装精度 P
GRID_MM = 0.01                 # 焊盘圆整网格（写盘时 Phase 3 转 mil 保留 4 位小数）
SILK_CLEARANCE_MM = 0.20       # 丝印框自动避让焊盘间距（Phase 2 清单）
PIN1_MARKER_OFFSET_MM = 0.30   # Pin 1 极性标位于丝印框外侧左上角，确保不压焊盘
SILK_LINE_WIDTH_MM = 0.15
COURTYARD_LINE_WIDTH_MM = 0.05

GULLWING_PITCH_MAX_MM = 0.625


@dataclass(frozen=True)
class JEDECValues:
    """焊脚延伸目标（IPC-7351B，mm）。"""

    key: str
    toe_mm: float       # J_t
    heel_mm: float      # J_h
    side_mm: float      # J_s
    courtyard_excess_mm: float


# (家族键, 密度等级) -> 焊脚延伸表（方案 §4.2 第 2 条，逐值照抄）
_JEDEC_TABLE: dict[tuple[str, str], JEDECValues] = {
    ("gullwing_le_0.625", "A"): JEDECValues("gullwing_le_0.625", 0.55, 0.45, 0.01, 0.50),
    ("gullwing_le_0.625", "B"): JEDECValues("gullwing_le_0.625", 0.35, 0.35, -0.02, 0.25),
    ("gullwing_le_0.625", "C"): JEDECValues("gullwing_le_0.625", 0.15, 0.25, -0.04, 0.10),
    ("gullwing_gt_0.625", "B"): JEDECValues("gullwing_gt_0.625", 0.35, 0.35, 0.03, 0.25),
    ("nolead", "A"): JEDECValues("nolead", 0.40, 0.00, -0.04, 0.50),
    ("nolead", "B"): JEDECValues("nolead", 0.30, 0.00, -0.04, 0.25),
    ("nolead", "C"): JEDECValues("nolead", 0.20, 0.00, -0.04, 0.10),
}


def _family_key(package: PackageDimsIR) -> str:
    if package.family in ("QFN", "DFN"):
        return "nolead"
    if package.family in ("LQFP", "SOIC", "HTSSOP"):
        if package.pitch_mm <= GULLWING_PITCH_MAX_MM:
            return "gullwing_le_0.625"
        return "gullwing_gt_0.625"
    raise NotImplementedError(
        f"封装家族 {package.family} 的 IPC-7351B 焊脚表未实现"
        "（当前支持 LQFP/QFN/SOIC/DFN/HTSSOP，BGA 见后续阶段）")


def jdec_values(package: PackageDimsIR) -> JEDECValues:
    """按家族 + 密度等级查焊脚延伸表；gullwing_gt_0.625 仅有 B 档（缺档回退 B）。"""
    key = _family_key(package)
    level = package.density_level
    row = _JEDEC_TABLE.get((key, level)) or _JEDEC_TABLE[(key, "B")]
    return row


@dataclass(frozen=True)
class AxisSolve:
    """单轴 RSS 求解结果（方案 §4.2 第 3 条公式）。"""

    z_max_mm: float
    g_min_mm: float
    x_max_mm: float
    c_l_mm: float
    c_s_mm: float
    c_w_mm: float
    pad_len_mm: float
    pad_center_span_mm: float


def solve_axis(span: DimensionRange, lead_length: DimensionRange,
               lead_width: DimensionRange, jv: JEDECValues,
               f_mm: float = FAB_TOLERANCE_MM,
               p_mm: float = PLACEMENT_TOLERANCE_MM) -> AxisSolve:
    """单轴焊盘尺寸与中心距（RSS 统计公差方程，纯确定性）。"""
    c_l = span.max_mm - span.min_mm
    s_max = span.max_mm - 2 * lead_length.min_mm
    s_min = span.min_mm - 2 * lead_length.max_mm
    c_s = s_max - s_min
    w_min = lead_width.min_mm
    c_w = lead_width.max_mm - w_min

    def _rss(c: float) -> float:
        return math.sqrt(c * c + f_mm * f_mm + p_mm * p_mm)

    z_max = span.min_mm + 2 * jv.toe_mm + _rss(c_l)
    g_min = s_max - 2 * jv.heel_mm - _rss(c_s)
    x_max = w_min + 2 * jv.side_mm + _rss(c_w)
    pad_len = (z_max - g_min) / 2
    pad_center_span = (z_max + g_min) / 2
    return AxisSolve(z_max_mm=z_max, g_min_mm=g_min, x_max_mm=x_max, c_l_mm=c_l,
                     c_s_mm=c_s, c_w_mm=c_w, pad_len_mm=pad_len,
                     pad_center_span_mm=pad_center_span)


def _g(v: float) -> float:
    """焊盘圆整网格 0.01 mm。"""
    return round(v / GRID_MM) * GRID_MM


def solve_footprint(package: PackageDimsIR,
                    f_mm: float = FAB_TOLERANCE_MM,
                    p_mm: float = PLACEMENT_TOLERANCE_MM) -> FootprintGeom:
    """由 `PackageDimsIR` 确定性求解完整封装几何（焊盘 + 丝印 + Courtyard + 极性标）。

    - 焊盘尺寸/坐标全部圆整到 0.01 mm 网格；
    - JEDEC 逆时针编号（Pin 1 左侧最上方）；
    - 丝印框自动避让焊盘 ≥ 0.20 mm；附 Pin 1 极性标与 IPC Courtyard；
    - Z_max/G_min/X_max/C_L/C_S/C_W/F/P 与 pad_gap 全部写入 ``calc_trace`` 供 HTML 报告。
    """
    if package.family == "BGA":
        raise NotImplementedError("BGA 焊盘求解在当前阶段未实现")
    if package.pins_per_side is None:
        raise ValueError("pins_per_side 缺失，无法确定焊盘分布（先由提取阶段补全）")

    # P1-1 入口兜底（第三道门禁）：任一关键尺寸零值/非正值一律拒绝求解，
    # 消灭零引脚/零本体算出幽灵焊盘（前两道为 reconcile 几何门禁与 cross_check._check_v4）。
    nonpos = [
        fname for fname, dim in (
            ("body_x", package.body_x), ("body_y", package.body_y),
            ("span_x", package.span_x), ("span_y", package.span_y),
            ("lead_width", package.lead_width), ("lead_length", package.lead_length),
        ) if is_dim_missing_or_nonpositive(dim)
    ]
    if nonpos:
        raise ValueError(
            f"封装关键尺寸零值/非正值（{', '.join(nonpos)}），拒绝求解幽灵焊盘"
            "（须经 --use-vlm 矢量页读数或人工补齐后再求解）"
        )
    if not (package.pitch_mm > 0):
        raise ValueError(f"pitch_mm 非法（需严格 > 0 mm）：{package.pitch_mm}")
    # 复测整改：零值/缺失 EPAD 不在此抛 ValueError——与 None 同口径（不画假焊盘、不抛 L1），
    # 由 cross_check.V4_EPAD_DIMS_MISSING 统一路由 L2 --resolve 人工补填通道。
    # 非 EPAD 关键尺寸（body/span/lead）零值仍拒绝求解幽灵焊盘（L1 双保险不变）。

    jv = jdec_values(package)
    ax = solve_axis(package.span_x, package.lead_length, package.lead_width, jv, f_mm, p_mm)
    ay = solve_axis(package.span_y, package.lead_length, package.lead_width, jv, f_mm, p_mm)
    n_left, n_bottom, n_right, n_top = package.pins_per_side
    pitch = package.pitch_mm

    pads: list[PadGeom] = []
    pad_len_x = _g(ax.pad_len_mm)
    pad_w_x = _g(ax.x_max_mm)
    pad_len_y = _g(ay.pad_len_mm)
    pad_w_y = _g(ay.x_max_mm)
    cx = _g(ax.pad_center_span_mm / 2)   # 左/右焊盘行中心 |X|
    cy = _g(ay.pad_center_span_mm / 2)   # 底/顶焊盘行中心 |Y|

    # 左侧 1..nL：+Y → -Y（上→下）
    for i in range(n_left):
        pads.append(PadGeom(
            number=str(len(pads) + 1), center_x_mm=-cx,
            center_y_mm=_g(((n_left - 1) / 2 - i) * pitch),
            width_mm=pad_len_x, height_mm=pad_w_x))
    # 底侧：-X → +X（左→右）
    for i in range(n_bottom):
        pads.append(PadGeom(
            number=str(len(pads) + 1),
            center_x_mm=_g((i - (n_bottom - 1) / 2) * pitch), center_y_mm=-cy,
            width_mm=pad_w_y, height_mm=pad_len_y))
    # 右侧：-Y → +Y（下→上）
    for i in range(n_right):
        pads.append(PadGeom(
            number=str(len(pads) + 1), center_x_mm=cx,
            center_y_mm=_g((i - (n_right - 1) / 2) * pitch),
            width_mm=pad_len_x, height_mm=pad_w_x))
    # 顶侧：+X → -X（右→左）
    for i in range(n_top):
        pads.append(PadGeom(
            number=str(len(pads) + 1),
            center_x_mm=_g(((n_top - 1) / 2 - i) * pitch), center_y_mm=cy,
            width_mm=pad_w_y, height_mm=pad_len_y))

    # EPAD（散热盘）：尺寸取标称值（IPC 无引脚封装散热盘 B 档零延伸惯例）。
    # 零值/缺失（None 或 min/nom/max 任一 <=0）与 None 同口径：一律不生成焊盘（不画假 EPAD），
    # 留待 cross_check.V4_EPAD_DIMS_MISSING L2 人工补填后重解。
    if (
        package.has_exposed_pad
        and not is_dim_missing_or_nonpositive(package.epad_x)
        and not is_dim_missing_or_nonpositive(package.epad_y)
    ):
        pads.append(PadGeom(
            number=package.epad_pin_number or str(package.pin_count + 1),
            center_x_mm=0.0, center_y_mm=0.0,
            width_mm=_g(package.epad_x.nom_mm), height_mm=_g(package.epad_y.nom_mm),
            is_exposed_pad=True))

    # 丝印框与 Courtyard：取全部焊盘外包络与本体最大尺寸的较大值，防止双列封装顶/底切穿焊盘
    max_pad_x = max((abs(p.center_x_mm) + p.width_mm / 2 for p in pads), default=0.0)
    max_pad_y = max((abs(p.center_y_mm) + p.height_mm / 2 for p in pads), default=0.0)
    env_x = max(max_pad_x, package.body_x.max_mm / 2)
    env_y = max(max_pad_y, package.body_y.max_mm / 2)

    silk_x = _g(env_x + SILK_CLEARANCE_MM)
    silk_y = _g(env_y + SILK_CLEARANCE_MM)
    silkscreen = PolylineGeom(
        layer="TOP_SILK", width_mm=SILK_LINE_WIDTH_MM,
        points_mm=[(silk_x, silk_y), (-silk_x, silk_y), (-silk_x, -silk_y), (silk_x, -silk_y)])
    courtyard_x = _g(env_x + jv.courtyard_excess_mm)
    courtyard_y = _g(env_y + jv.courtyard_excess_mm)
    courtyard = PolylineGeom(
        layer="COURTYARD", width_mm=COURTYARD_LINE_WIDTH_MM,
        points_mm=[(courtyard_x, courtyard_y), (-courtyard_x, courtyard_y),
                   (-courtyard_x, -courtyard_y), (courtyard_x, -courtyard_y)])
    # Pin 1 极性标置于丝印外侧左上角，保证双列/四方均不与焊盘重叠
    pin1_marker_mm = (-_g(silk_x + PIN1_MARKER_OFFSET_MM), _g(silk_y))

    calc_trace: dict[str, float | str] = {
        "family": jv.key,
        "density_level": package.density_level,
        "F_mm": round(f_mm, 4), "P_mm": round(p_mm, 4),
        "Z_max_mm": round(ax.z_max_mm, 4), "G_min_mm": round(ax.g_min_mm, 4),
        "X_max_mm": round(ax.x_max_mm, 4),
        "C_L_mm": round(ax.c_l_mm, 4), "C_S_mm": round(ax.c_s_mm, 4),
        "C_W_mm": round(ax.c_w_mm, 4),
        "pad_len_mm": round(ax.pad_len_mm, 4),
        "pad_center_span_mm": round(ax.pad_center_span_mm, 4),
        # 嘉立创工艺安全兜底（V5）：相邻焊盘边到边间隙 = pitch - pad_width
        "pad_gap_mm": round(pitch - ax.x_max_mm, 4),
    }

    return FootprintGeom(
        package_name=package.package_name,
        pads=pads,
        silkscreen=[silkscreen],
        courtyard=courtyard,
        courtyard_x_mm=courtyard_x, courtyard_y_mm=courtyard_y,
        pin1_marker_mm=pin1_marker_mm,
        calc_trace=calc_trace,
    )
