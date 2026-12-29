"""Phase 2 验收测试：IPC-7525 分块钢网 + 嘉立创 2/4/6 层盘中孔策略。"""

from __future__ import annotations

import pytest
from conftest import make_qfn56

from pinseal.models import ThermalViaRule
from pinseal.solvers.stencil_thermal import (
    COVERAGE_MAX,
    StencilResult,
    solve_stencil,
    solve_thermal_vias,
)

# ---------------------------------------------------------------- 钢网求解

def test_coverage_max_aligned_to_spec_gate():
    """覆盖率验收上限必须与主方案 §6.1 硬门槛 50%–75% 对齐（H1b）。"""
    assert COVERAGE_MAX == 0.75


def test_solve_stencil_rejects_non_positive_inputs():
    """solve_stencil 必须前置拒绝非正入参（H6③）。"""
    with pytest.raises(ValueError):
        solve_stencil(0.0, 4.0)
    with pytest.raises(ValueError):
        solve_stencil(4.0, -1.0)
    with pytest.raises(ValueError):
        solve_stencil(4.0, 4.0, thickness_mm=0.0)
    with pytest.raises(ValueError):
        solve_stencil(4.0, 4.0, target_coverage=0.0)
    with pytest.raises(ValueError):
        solve_stencil(4.0, 4.0, web_mm=-0.1)


def test_grid2_pad_keeps_min_2x2_windows():
    """Px,Py ≥ 2.2mm 时兜底循环不得退化出 Nx/Ny=1（H6③）。"""
    stencil = solve_stencil(3.0, 3.0)
    assert stencil.summary["Nx"] >= 2 and stencil.summary["Ny"] >= 2

def test_esp32s3_epad_3x3_real_values():
    """4x4mm EPAD → 3x3 钢网：a=1.032796，coverage=0.60，双重验收达标。"""
    stencil = solve_stencil(4.0, 4.0)
    assert len(stencil.apertures) == 9
    assert stencil.summary["Nx"] == 3 and stencil.summary["Ny"] == 3
    ax = stencil.apertures[0].width_mm
    ay = stencil.apertures[0].height_mm
    assert ax == pytest.approx(1.0328, abs=0.02)
    assert ay == pytest.approx(1.0328, abs=0.02)
    assert stencil.coverage_actual == pytest.approx(0.60, abs=0.02)
    assert stencil.summary["area_ratio_min"] >= 0.66
    assert stencil.summary["aspect_ratio_min"] >= 1.50
    # 每颗开窗的指标均回填
    for aperture in stencil.apertures:
        assert aperture.area_mm2 == pytest.approx(ax * ay, abs=0.01)
        assert aperture.area_ratio >= 0.66
        assert aperture.aspect_ratio >= 1.50
    # 布局对称：含中心窗（0,0），中心距 = ax + web ≈ 1.2828
    centers = {(a.center_x_mm, a.center_y_mm) for a in stencil.apertures}
    assert (0.0, 0.0) in centers
    assert any(abs(cx + 1.2828) < 0.02 and abs(cy) < 1e-6 for cx, cy in centers)
    # 筋位线 ±0.6414
    assert len(stencil.web_x_lines_mm) == 2
    assert stencil.web_x_lines_mm[0] == pytest.approx(-0.6414, abs=0.02)
    assert stencil.web_x_lines_mm[1] == pytest.approx(0.6414, abs=0.02)


def test_small_pad_single_window():
    """1.5x1.5mm EPAD：round(1.5/1.2)=1 → 单窗，coverage 公式仍需达标。"""
    stencil = solve_stencil(1.5, 1.5)
    assert len(stencil.apertures) == 1
    assert stencil.summary["Nx"] == 1 and stencil.summary["Ny"] == 1
    assert COVERAGE_OK(stencil.coverage_actual)


def COVERAGE_OK(coverage: float) -> bool:
    return 0.50 <= coverage <= COVERAGE_MAX


def test_impossible_pad_raises():
    """过小 EPAD（0.5mm）无法通过验收 → StencilViolationError（V5 ERROR 源）。"""
    from pinseal.solvers.stencil_thermal import StencilViolationError
    with pytest.raises(StencilViolationError):
        solve_stencil(0.5, 0.5)


# ---------------------------------------------------------------- 过孔阵策略

def _rule(mode: str, layers: int, pitch: float = 1.0) -> ThermalViaRule:
    return ThermalViaRule(drill_mm=0.3, pad_mm=0.5, pitch_mm=pitch,
                          target_net="GND", board_layers=layers,
                          via_in_pad_mode=mode, evidence_page=35)


def test_resin_plugged_6l_uniform_array():
    """6L 免费树脂塞孔：4x4 EPAD、pitch 1.0 → 3x3 均匀阵列（孔缘距盘边 ≥0.45）。"""
    vias = solve_thermal_vias(4.0, 4.0, _rule("resin_plugged_6l", 6))
    assert len(vias) == 9
    centers = {(v.center_x_mm, v.center_y_mm) for v in vias}
    assert (0.0, 0.0) in centers
    for v in vias:
        assert v.drill_mm == 0.3 and v.pad_mm == 0.5 and v.net == "GND"
        # 孔缘不越界：|center| + pad/2 ≤ 2.0 - 0.45
        assert abs(v.center_x_mm) + 0.25 <= 1.55 + 1e-6
        assert abs(v.center_y_mm) + 0.25 <= 1.55 + 1e-6


def test_web_mode_places_at_web_crossings():
    """2/4 层筋位模式：过孔落在钢网筋位十字交叉处（±0.6414），避开锡膏窗口中心。"""
    stencil = solve_stencil(4.0, 4.0)
    vias = solve_thermal_vias(4.0, 4.0, _rule("web_placed_or_tented_2l4l", 4),
                              stencil=stencil)
    assert len(vias) == 4
    for v in vias:
        assert abs(abs(v.center_x_mm) - 0.6414) < 0.02
        assert abs(abs(v.center_y_mm) - 0.6414) < 0.02


def test_none_mode_empty():
    vias = solve_thermal_vias(4.0, 4.0, _rule("none", 2), stencil=None)
    assert vias == []


def test_resin_mode_needs_no_stencil():
    vias = solve_thermal_vias(4.0, 4.0, _rule("resin_plugged_6l", 6), stencil=None)
    assert len(vias) == 9


def test_even_via_grid_supported_symmetric_2x2():
    """2.6–3.3mm 散热盘 pitch 1.0 应能对称放 2×2=4 孔（H6①，旧公式强制奇数退化 1×1）。"""
    vias = solve_thermal_vias(2.6, 2.6, _rule("resin_plugged_6l", 6, pitch=1.0))
    assert len(vias) == 4
    centers = {(v.center_x_mm, v.center_y_mm) for v in vias}
    assert (0.0, 0.0) not in centers  # 偶数阵列不含中心孔
    for v in vias:
        # 孔缘不越界：max_center = 2.6/2 - 0.45 - 0.25 = 0.6
        assert abs(v.center_x_mm) <= 0.6 + 1e-6
        assert abs(v.center_y_mm) <= 0.6 + 1e-6


def test_web_mode_filters_out_of_range_webs_and_min_spacing():
    """筋位模式越界筋线必须过滤（非 clamp），且相邻孔心距 ≥ max(pitch, pad+0.15)（H6②）。"""
    # 2.0x2.0 EPAD：max_center = 1.0 - 0.45 - 0.25 = 0.3；4x4 钢网筋线 ±0.6414 全部越界
    stencil_4x4 = solve_stencil(4.0, 4.0)
    vias = solve_thermal_vias(2.0, 2.0, _rule("web_placed_or_tented_2l4l", 2),
                              stencil=stencil_4x4)
    assert len(vias) == 1
    assert vias[0].center_x_mm == 0.0 and vias[0].center_y_mm == 0.0

    # 密集筋线：交叉点两两孔心距 < min_spacing 时必须贪心稀疏化，不产生重叠孔
    dense = StencilResult(
        apertures=[],
        web_x_lines_mm=[-0.30, -0.20, 0.20, 0.30],
        web_y_lines_mm=[-0.30, 0.30],
        coverage_actual=0.6, summary={})
    vias_dense = solve_thermal_vias(4.0, 4.0, _rule("web_placed_or_tented_2l4l", 2, pitch=1.0),
                                    stencil=dense)
    pts = [(v.center_x_mm, v.center_y_mm) for v in vias_dense]
    assert pts, "无可用筋位时应退化中心单孔"
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            d = ((pts[i][0] - pts[j][0]) ** 2 + (pts[i][1] - pts[j][1]) ** 2) ** 0.5
            assert d >= 1.0 - 1e-6, f"孔心距 {d:.3f} < pitch 1.0：{pts[i]} vs {pts[j]}"


def test_qfn56_epad_matches_rule_geometry():
    """封装解出的 EPAD 尺寸与规则输入一致性（4x4mm 标称）。"""
    pkg = make_qfn56()
    assert pkg.epad_x is not None and pkg.epad_x.nom_mm == pytest.approx(4.0)


def test_tiny_epad_vias_no_inverted_bounds():
    """极小 EPAD（max_center < 0）：可容单孔时居中单孔，过小时返回空列表不越界。"""
    # 1.2x1.2mm EPAD, pad_mm=0.5: max_center = 0.6 - 0.45 - 0.25 = -0.10 < 0，但 >= 0.70 → 退化单孔
    vias_single = solve_thermal_vias(
        1.2, 1.2, _rule("web_placed_or_tented_2l4l", 4), stencil=None)
    assert len(vias_single) == 1
    assert vias_single[0].center_x_mm == 0.0 and vias_single[0].center_y_mm == 0.0

    # 0.6x0.6mm EPAD, pad_mm=0.5 (< 0.70) → 放不下安全孔环，返回空列表
    vias_empty = solve_thermal_vias(0.6, 0.6, _rule("resin_plugged_6l", 6))
    assert vias_empty == []
