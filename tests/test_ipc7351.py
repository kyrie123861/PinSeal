"""Phase 2 验收测试：IPC-7351B 焊盘求解（真实封装手算真值，误差 < 0.02mm）。"""

from __future__ import annotations

import math

import pytest
from conftest import dim, make_footprint_with_stencil, make_lqfp48, make_qfn56

from pinseal.models import PackageDimsIR
from pinseal.solvers.ipc7351 import (
    FAB_TOLERANCE_MM,
    PLACEMENT_TOLERANCE_MM,
    jdec_values,
    solve_axis,
    solve_footprint,
)

ABS = 0.02  # 强模型门禁：焊盘尺寸/坐标误差 < 0.02 mm
RSS_ABS = 1e-4  # 未圆整 RSS 公式手算真值（三审 H1a：收紧至 1e-4）
GRID_ABS = 0.005 + 1e-9  # 0.01mm 圆整网格理论最大偏差 0.005mm（三审 H1a）


# ---------------------------------------------------------------- 单轴 RSS 公式

def test_axis_rss_formula_matches_hand_calc_lqfp48():
    """LQFP-48 B 档手算：RSS=sqrt(0.4^2+0.1^2+0.05^2)=0.415331（未圆整，abs=1e-4）。"""
    jv = jdec_values(make_lqfp48())
    axis = solve_axis(make_lqfp48().span_x, make_lqfp48().lead_length,
                      make_lqfp48().lead_width, jv,
                      FAB_TOLERANCE_MM, PLACEMENT_TOLERANCE_MM)
    assert axis.z_max_mm == pytest.approx(8.4 + 2 * 0.35 + math.sqrt(0.1725), abs=RSS_ABS)
    assert axis.g_min_mm == pytest.approx(7.9 - 0.7 - math.sqrt(1.0125), abs=RSS_ABS)
    assert axis.x_max_mm == pytest.approx(0.17 - 0.04 + 0.15, abs=RSS_ABS)
    assert axis.pad_len_mm == pytest.approx(1.660781, abs=RSS_ABS)
    assert axis.pad_center_span_mm == pytest.approx(7.854550, abs=RSS_ABS)
    assert axis.c_l_mm == pytest.approx(0.4, abs=RSS_ABS)
    assert axis.c_s_mm == pytest.approx(1.0, abs=RSS_ABS)
    assert axis.c_w_mm == pytest.approx(0.10, abs=RSS_ABS)


def test_axis_rss_formula_matches_hand_calc_qfn56():
    """QFN-56 no-lead B 档手算（span=body → C_L=0.2）：Z=7.729130, G=6.084669（abs=1e-4）。"""
    pkg = make_qfn56()
    jv = jdec_values(pkg)
    axis = solve_axis(pkg.span_x, pkg.lead_length, pkg.lead_width, jv,
                      FAB_TOLERANCE_MM, PLACEMENT_TOLERANCE_MM)
    assert axis.c_l_mm == pytest.approx(0.2, abs=RSS_ABS)
    assert axis.z_max_mm == pytest.approx(6.9 + 0.6 + math.sqrt(0.0525), abs=RSS_ABS)
    assert axis.g_min_mm == pytest.approx(6.5 - math.sqrt(0.1725), abs=RSS_ABS)
    assert axis.pad_len_mm == pytest.approx(0.822230, abs=RSS_ABS)
    assert axis.pad_center_span_mm == pytest.approx(6.906900, abs=RSS_ABS)
    assert axis.x_max_mm == pytest.approx(0.22, abs=RSS_ABS)


def test_rounded_pads_within_0_005mm_grid_error():
    """三审 H1a：圆整后焊盘与未圆整 RSS 公式值偏差 ≤ 0.005mm（0.01mm 网格理论最大值），
    远优于 ≤ 0.02mm 门禁。"""
    for pkg in (make_lqfp48(), make_qfn56()):
        jv = jdec_values(pkg)
        ax = solve_axis(pkg.span_x, pkg.lead_length, pkg.lead_width, jv,
                        FAB_TOLERANCE_MM, PLACEMENT_TOLERANCE_MM)
        ay = solve_axis(pkg.span_y, pkg.lead_length, pkg.lead_width, jv,
                        FAB_TOLERANCE_MM, PLACEMENT_TOLERANCE_MM)
        fp = solve_footprint(pkg)
        left = min(fp.pads, key=lambda p: p.center_x_mm)   # 左列焊盘（X 向长 = pad_len_x）
        assert abs(left.width_mm - ax.pad_len_mm) <= GRID_ABS
        assert abs(left.height_mm - ax.x_max_mm) <= GRID_ABS
        bottom = min(fp.pads, key=lambda p: p.center_y_mm)  # 底行焊盘（Y 向长 = pad_len_y）
        assert abs(bottom.width_mm - ay.x_max_mm) <= GRID_ABS
        assert abs(bottom.height_mm - ay.pad_len_mm) <= GRID_ABS


# ---------------------------------------------------------------- 完整封装几何

def test_lqfp48_footprint_geometry_real_values():
    fp = solve_footprint(make_lqfp48())
    pads = {p.number: p for p in fp.pads}
    assert len(pads) == 48
    # 焊盘尺寸（0.01mm 网格圆整后）
    assert pads["1"].width_mm == pytest.approx(1.66, abs=ABS)
    assert pads["1"].height_mm == pytest.approx(0.28, abs=ABS)
    # JEDEC CCW：Pin1 左侧最上方（x=负，y=+2.75）
    assert pads["1"].center_x_mm == pytest.approx(-3.93, abs=ABS)
    assert pads["1"].center_y_mm == pytest.approx(2.75, abs=ABS)
    # 左侧最后一脚 pin12 y=-2.75；pin13 跳到底侧最左（x=-2.75, y=-3.93）
    assert pads["12"].center_y_mm == pytest.approx(-2.75, abs=ABS)
    assert pads["13"].center_x_mm == pytest.approx(-2.75, abs=ABS)
    assert pads["13"].center_y_mm == pytest.approx(-3.93, abs=ABS)
    # 右侧从下往上：pin25 (x=+3.93, y=-2.75)；顶侧从右到左：pin37 (x=+2.75, y=+3.93)
    assert pads["25"].center_x_mm == pytest.approx(3.93, abs=ABS)
    assert pads["25"].center_y_mm == pytest.approx(-2.75, abs=ABS)
    assert pads["37"].center_x_mm == pytest.approx(2.75, abs=ABS)
    assert pads["37"].center_y_mm == pytest.approx(3.93, abs=ABS)
    assert pads["48"].center_x_mm == pytest.approx(-2.75, abs=ABS)
    # calc_trace 全量留痕
    for key in ("Z_max_mm", "G_min_mm", "X_max_mm", "C_L_mm", "C_S_mm",
                "C_W_mm", "F_mm", "P_mm", "pad_gap_mm"):
        assert key in fp.calc_trace, f"calc_trace 缺少 {key}"
    assert fp.calc_trace["pad_gap_mm"] == pytest.approx(0.22, abs=ABS)
    # 丝印避让 ≥ 0.20mm：丝印半宽 ≥ 焊盘外缘(Z/2) + 0.20
    assert fp.silkscreen[0].points_mm[0][0] == pytest.approx(4.9577, abs=0.01)
    assert fp.courtyard_x_mm == pytest.approx((9.515331 + 0.5) / 2, abs=ABS)
    assert fp.pin1_marker_mm is not None and fp.pin1_marker_mm[0] < 0


def test_qfn56_footprint_geometry_real_values():
    fp = solve_footprint(make_qfn56())
    pads = {p.number: p for p in fp.pads}
    assert len(pads) == 57  # 56 外围 + EPAD
    assert pads["1"].center_y_mm == pytest.approx(2.6, abs=ABS)   # (14-1)/2*0.4
    assert pads["14"].center_y_mm == pytest.approx(-2.6, abs=ABS)
    assert pads["57"].center_x_mm == pytest.approx(0.0, abs=ABS)
    assert pads["57"].width_mm == pytest.approx(4.0, abs=ABS)
    assert pads["57"].is_exposed_pad is True
    assert fp.calc_trace["pad_gap_mm"] == pytest.approx(0.18, abs=ABS)
    # 强模型门禁：ESP32-S3 阻焊桥 ≥ 0.16mm
    assert fp.calc_trace["pad_gap_mm"] >= 0.16
    assert fp.pin1_marker_mm is not None


def test_two_row_soic_style_numbering():
    """双列封装：左侧 1..N/2 上→下，右侧 N/2+1..N 下→上；丝印/Courtyard/Pin1 标不压焊盘。"""
    pkg = make_lqfp48(
        package_name="SOIC-16", family="SOIC", pin_count=16,
        pitch_mm=1.27, pins_per_side=(8, 0, 8, 0),
        body_x=dim(7.4, 7.5, 7.6), body_y=dim(9.8, 9.9, 10.0),
        span_x=dim(10.1, 10.4, 10.7), span_y=dim(9.8, 9.9, 10.0),
        lead_width=dim(0.31, 0.41, 0.51), lead_length=dim(0.55, 0.7, 0.85),
    )
    fp = solve_footprint(pkg)
    pads = {p.number: p for p in fp.pads}
    assert len(pads) == 16
    assert pads["1"].center_x_mm < 0 and pads["1"].center_y_mm > 0
    assert pads["8"].center_y_mm < 0                       # 左侧最后一脚在下方
    assert pads["9"].center_x_mm > 0 and pads["9"].center_y_mm < 0  # 右侧从下往上
    assert pads["16"].center_y_mm > 0
    # 丝印与 Courtyard 完整包住所有焊盘，绝不切穿顶底侧焊盘
    max_pad_y = max(abs(p.center_y_mm) + p.height_mm / 2 for p in fp.pads)
    silk_y = max(abs(y) for _, y in fp.silkscreen[0].points_mm)
    assert silk_y >= max_pad_y + 0.19
    assert fp.courtyard_y_mm >= max_pad_y + 0.24
    # Pin 1 极性标严格位于丝印与所有焊盘外侧
    assert fp.pin1_marker_mm is not None
    mx, my = fp.pin1_marker_mm
    for p in fp.pads:
        in_x = abs(mx - p.center_x_mm) < p.width_mm / 2
        in_y = abs(my - p.center_y_mm) < p.height_mm / 2
        assert not (in_x and in_y), f"Pin1 标识与焊盘 {p.number} 重叠"


def test_qfn56_footprint_with_stencil_attached():
    fp = make_footprint_with_stencil(make_qfn56(), (4.0, 4.0))
    assert len(fp.stencil_apertures) == 9
    assert fp.stencil_summary["Nx"] == 3 and fp.stencil_summary["Ny"] == 3
    assert len(fp.calc_trace) >= 8


def test_bga_not_implemented():
    pkg = make_lqfp48(family="BGA")
    with pytest.raises(NotImplementedError):
        solve_footprint(pkg)


def test_missing_pins_per_side_rejected():
    pkg: PackageDimsIR = make_lqfp48(pins_per_side=None)
    with pytest.raises(ValueError, match="pins_per_side"):
        solve_footprint(pkg)


def test_pads_on_0_01mm_grid():
    fp = solve_footprint(make_qfn56())
    for pad in fp.pads:
        for v in (pad.center_x_mm, pad.center_y_mm, pad.width_mm, pad.height_mm):
            assert abs(v * 100 - round(v * 100)) < 1e-6


def test_htssop16_hand_calc_and_footprint_geometry():
    """四审 #9：HTSSOP-16 (pitch=0.65mm > 0.625, gullwing_gt_0.625 B档, 带 EPAD) 独立手算回归。"""
    pkg = PackageDimsIR(
        package_name="HTSSOP-16_4.4x5.0mm_P0.65mm",
        family="HTSSOP",
        pin_count=16,
        has_exposed_pad=True,
        epad_pin_number="17",
        pitch_mm=0.65,
        body_x=dim(4.3, 4.4, 4.5),
        body_y=dim(4.9, 5.0, 5.1),
        span_x=dim(6.2, 6.4, 6.6),
        span_y=dim(4.9, 5.0, 5.1),
        lead_width=dim(0.19, 0.24, 0.30),
        lead_length=dim(0.45, 0.60, 0.75),
        epad_x=dim(2.9, 3.0, 3.1),
        epad_y=dim(2.9, 3.0, 3.1),
        pins_per_side=(8, 0, 8, 0),
        density_level="B",
        evidence_page=1,
    )
    jv = jdec_values(pkg)
    assert jv.key == "gullwing_gt_0.625"
    ax = solve_axis(pkg.span_x, pkg.lead_length, pkg.lead_width, jv,
                    FAB_TOLERANCE_MM, PLACEMENT_TOLERANCE_MM)
    exp_z = 6.2 + 2 * 0.35 + math.sqrt(0.4**2 + 0.1**2 + 0.05**2)
    exp_g = (6.6 - 2 * 0.45) - 2 * 0.35 - math.sqrt(1.0**2 + 0.1**2 + 0.05**2)
    exp_x = 0.19 + 2 * 0.03 + math.sqrt(0.11**2 + 0.1**2 + 0.05**2)
    assert ax.z_max_mm == pytest.approx(exp_z, abs=RSS_ABS)
    assert ax.g_min_mm == pytest.approx(exp_g, abs=RSS_ABS)
    assert ax.x_max_mm == pytest.approx(exp_x, abs=RSS_ABS)
    assert ax.pad_len_mm == pytest.approx((exp_z - exp_g) / 2, abs=RSS_ABS)

    fp = solve_footprint(pkg)
    pads = {p.number: p for p in fp.pads}
    assert len(pads) == 17
    assert abs(pads["1"].width_mm - ax.pad_len_mm) <= GRID_ABS
    assert abs(pads["1"].height_mm - ax.x_max_mm) <= GRID_ABS
    assert pads["1"].center_x_mm < 0 and pads["1"].center_y_mm > 0
    assert pads["9"].center_x_mm > 0 and pads["9"].center_y_mm < 0
    assert pads["17"].is_exposed_pad is True
    assert pads["17"].width_mm == pytest.approx(3.0, abs=GRID_ABS)
    assert pads["17"].height_mm == pytest.approx(3.0, abs=GRID_ABS)


def test_dfn10_hand_calc_and_footprint_geometry():
    """四审 #9：DFN-10 (pitch=0.50mm, nolead B档, 双边引脚+长方形 EPAD) 独立手算回归。"""
    pkg = PackageDimsIR(
        package_name="DFN-10_3x3mm_P0.5mm",
        family="DFN",
        pin_count=10,
        has_exposed_pad=True,
        epad_pin_number="11",
        pitch_mm=0.50,
        body_x=dim(2.9, 3.0, 3.1),
        body_y=dim(2.9, 3.0, 3.1),
        span_x=dim(2.9, 3.0, 3.1),
        span_y=dim(2.9, 3.0, 3.1),
        lead_width=dim(0.20, 0.25, 0.30),
        lead_length=dim(0.30, 0.40, 0.50),
        epad_x=dim(1.5, 1.6, 1.7),
        epad_y=dim(2.2, 2.3, 2.4),
        pins_per_side=(5, 0, 5, 0),
        density_level="B",
        evidence_page=1,
    )
    jv = jdec_values(pkg)
    assert jv.key == "nolead"
    ax = solve_axis(pkg.span_x, pkg.lead_length, pkg.lead_width, jv,
                    FAB_TOLERANCE_MM, PLACEMENT_TOLERANCE_MM)
    exp_z = 2.9 + 2 * 0.30 + math.sqrt(0.2**2 + 0.1**2 + 0.05**2)
    exp_g = (3.1 - 2 * 0.30) - math.sqrt(0.6**2 + 0.1**2 + 0.05**2)
    exp_x = 0.20 + 2 * (-0.04) + math.sqrt(0.1**2 + 0.1**2 + 0.05**2)
    assert ax.z_max_mm == pytest.approx(exp_z, abs=RSS_ABS)
    assert ax.g_min_mm == pytest.approx(exp_g, abs=RSS_ABS)
    assert ax.x_max_mm == pytest.approx(exp_x, abs=RSS_ABS)
    assert ax.pad_len_mm == pytest.approx((exp_z - exp_g) / 2, abs=RSS_ABS)

    fp = solve_footprint(pkg)
    pads = {p.number: p for p in fp.pads}
    assert len(pads) == 11
    assert abs(pads["1"].width_mm - ax.pad_len_mm) <= GRID_ABS
    assert abs(pads["1"].height_mm - ax.x_max_mm) <= GRID_ABS
    assert pads["1"].center_x_mm < 0 and pads["1"].center_y_mm > 0
    assert pads["6"].center_x_mm > 0 and pads["6"].center_y_mm < 0
    assert pads["11"].is_exposed_pad is True
    assert pads["11"].width_mm == pytest.approx(1.6, abs=GRID_ABS)
    assert pads["11"].height_mm == pytest.approx(2.3, abs=GRID_ABS)
