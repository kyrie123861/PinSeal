"""Phase 2 验收测试：V1~V5 交叉校验、三级分级熔断、--resolve 裁决放行闭环。"""

from __future__ import annotations

from conftest import (
    make_chip,
    make_lqfp48,
    make_pin,
    make_pins,
    make_qfn56,
    write_truth_json,
)

from pinseal.models import (
    AdjudicationItem,
    ChipSpecIR,
    FootprintGeom,
    PinTableIR,
    StencilAperture,
    ThermalViaGeom,
)
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.verifier import cross_check, load_truth_cubemx_xml, load_truth_json


def _good_truth_names(count: int = 48) -> dict[str, str]:
    names = {"1": "VBAT"}
    for i in range(2, count + 1):
        names[str(i)] = f"P{i}"
    return names


# ---------------------------------------------------------------- 通过基线

def test_all_clear_chip_passes_exit_0():
    chip = make_chip(make_lqfp48())
    report = cross_check(chip)
    assert report.passed and report.exit_code == 0 and not report.hard_halted


def test_full_pipeline_with_truth_and_footprint_passes():
    import tempfile
    from pathlib import Path

    chip = make_chip(make_lqfp48())
    fp = solve_footprint(make_lqfp48())
    with tempfile.TemporaryDirectory() as tmp:
        truth = load_truth_json(write_truth_json(
            Path(tmp) / "truth.json", _good_truth_names()))
        report = cross_check(chip, footprint=fp, truth=truth)
    assert report.passed and report.exit_code == 0


# ---------------------------------------------------------------- L1 硬熔断

def test_v1_count_mismatch_hard_halts():
    chip = make_chip(make_lqfp48(), pins=make_pins(47))  # 缺 1 脚
    report = cross_check(chip)
    codes = {i.code for i in report.issues}
    assert "V1_PIN_COUNT_MISMATCH" in codes
    assert report.hard_halted and report.exit_code == 2


def test_v2_duplicate_pins_hard_halts():
    pins = make_pins(48)
    pins[1] = make_pin("1", "PA0_DUP")  # 重脚
    chip = make_chip(make_lqfp48(), pins=pins)
    report = cross_check(chip)
    assert "V2_PIN_MISSING_OR_DUPLICATE" in {i.code for i in report.issues}
    assert report.exit_code == 2


def test_v3_power_truth_conflict_hard_halts():
    chip = make_chip(make_lqfp48())
    chip.pin_table.pins[0] = make_pin("1", "VDD", electrical_type="POWER_IN",
                                      bank="POWER")
    truth = {str(i): type("T", (), {"number": str(i), "name": f"P{i}",
                                    "alt_functions": frozenset()})()
             for i in range(1, 49)}
    truth["1"] = type("T", (), {"number": "1", "name": "VBAT",
                                "alt_functions": frozenset()})()
    # 转为标准 TruthPin 形态
    from pinseal.verifier.truth_adapters import TruthPin
    truth_table = {n: TruthPin(number=n, name=t.name,
                               alt_functions=frozenset()) for n, t in truth.items()}
    report = cross_check(chip, truth=truth_table)
    assert "V3_POWER_OR_TRUTH_CONFLICT" in {i.code for i in report.issues}
    assert report.exit_code == 2


def test_v4_dim_inconsistent_hard_halts():
    pkg = make_lqfp48(pins_per_side=(24, 0, 24, 0))  # (24-1)*0.5=11.5 ≥ body 7.0
    chip = make_chip(pkg)
    report = cross_check(chip)
    assert "V4_PACKAGE_DIM_INCONSISTENT" in {i.code for i in report.issues}
    assert report.exit_code == 2


def test_v4_epad_too_big_hard_halts():
    from conftest import dim
    pkg = make_qfn56(epad_x=dim(6.4, 6.5, 6.6), epad_y=dim(6.4, 6.5, 6.6))
    chip = make_chip(pkg)
    report = cross_check(chip)
    assert "V4_PACKAGE_DIM_INCONSISTENT" in {i.code for i in report.issues}


def test_v5_solder_bridge_error_hard_halts():
    fp = solve_footprint(make_lqfp48())
    fp.calc_trace["pad_gap_mm"] = 0.08  # 埋雷：阻焊桥 < 0.10mm
    report = cross_check(make_chip(make_lqfp48()), footprint=fp)
    assert "V5_IPC_PROCESS_VIOLATION" in {i.code for i in report.issues}
    assert report.exit_code == 2


def test_v5_stencil_area_ratio_error_hard_halts():
    fp = solve_footprint(make_qfn56())
    fp.stencil_apertures = [StencilAperture(center_x_mm=0, center_y_mm=0,
                                            width_mm=1, height_mm=1,
                                            area_ratio=0.50)]
    report = cross_check(make_chip(make_qfn56()), footprint=fp)
    assert report.exit_code == 2


def test_v5_stencil_coverage_out_of_range_hard_halts():
    fp = solve_footprint(make_qfn56())
    fp.stencil_summary = {"coverage_actual": 0.90}
    report = cross_check(make_chip(make_qfn56()), footprint=fp)
    assert report.exit_code == 2


# ---------------------------------------------------------------- L3 警告

def test_v5_solder_bridge_warning_does_not_block():
    fp = solve_footprint(make_lqfp48())
    fp.calc_trace["pad_gap_mm"] = 0.12  # 0.10~0.15 警戒区间
    report = cross_check(make_chip(make_lqfp48()), footprint=fp)
    assert report.passed and report.exit_code == 0
    assert any(i.code == "V5_SOLDER_BRIDGE_WARNING" for i in report.issues)


def test_via_in_pad_2l4l_warning():
    fp = FootprintGeom(
        package_name="QFN-56_7x7mm_P0.4mm",
        pads=[], courtyard_x_mm=4.2, courtyard_y_mm=4.2,
        thermal_vias=[ThermalViaGeom(center_x_mm=0.64, center_y_mm=0.64,
                                     drill_mm=0.3, pad_mm=0.5, net="GND")],
        board_layers=2, via_in_pad_mode="web_placed_or_tented_2l4l")
    report = cross_check(make_chip(make_lqfp48()), footprint=fp)
    assert report.passed and report.exit_code == 0
    assert any(i.code == "V5_VIA_IN_PAD_PROCESS_WARNING" for i in report.issues)


def test_via_in_pad_6l_free_info():
    fp = FootprintGeom(
        package_name="QFN-56_7x7mm_P0.4mm",
        pads=[], courtyard_x_mm=4.2, courtyard_y_mm=4.2,
        thermal_vias=[ThermalViaGeom(center_x_mm=0.0, center_y_mm=0.0,
                                     drill_mm=0.3, pad_mm=0.5, net="GND")],
        board_layers=6, via_in_pad_mode="resin_plugged_6l")
    report = cross_check(make_chip(make_lqfp48()), footprint=fp)
    assert any(i.code == "V5_VIA_IN_PAD_FREE_6L" for i in report.issues)
    assert report.passed


# ---------------------------------------------------------------- L2 软熔断 + --resolve 闭环

def _chip_with_io_diff() -> tuple:
    chip = make_chip(make_lqfp48())
    chip.pin_table.pins[11] = make_pin("12", "PA11_X")  # 普通 IO 拼写差异
    import tempfile
    from pathlib import Path
    tmp = tempfile.TemporaryDirectory()
    truth = load_truth_json(write_truth_json(
        Path(tmp.name) / "truth.json", _good_truth_names()))
    return chip, truth, tmp


def test_v3_io_name_diff_review_required_exit_3():
    chip, truth, tmp = _chip_with_io_diff()
    try:
        report = cross_check(chip, truth=truth)
        issues = [i for i in report.issues if i.code == "V3_IO_NAME_DIFF"]
        assert len(issues) == 1 and issues[0].subject == "12"
        assert report.needs_review and report.exit_code == 3
        assert not report.passed
    finally:
        tmp.cleanup()


def test_adjudication_resolves_review_and_releases_exit_0():
    chip, truth, tmp = _chip_with_io_diff()
    try:
        report = cross_check(chip, truth=truth,
                             adjudications=[AdjudicationItem(
                                 pin_or_field="12", chosen_value="PA11",
                                 reviewer_note="审查员张三：以通道 B 表格文本为准")])
        assert report.exit_code == 0 and report.passed
        assert not report.needs_review
        downgraded = [i for i in report.issues if i.subject == "12"]
        assert downgraded and downgraded[0].severity == "INFO"
        assert "已人工裁决放行" in (downgraded[0].detail or "")
        assert "张三" in (downgraded[0].detail or "")
    finally:
        tmp.cleanup()


def test_unmatched_adjudication_becomes_info():
    chip = make_chip(make_lqfp48())
    report = cross_check(chip, adjudications=[AdjudicationItem(
        pin_or_field="99", chosen_value="X")])
    assert any(i.code == "ADJUDICATION_UNUSED" for i in report.issues)
    assert report.passed


def test_v3_alt_function_set_diff_warning():
    chip = make_chip(make_lqfp48())
    chip.pin_table.pins[11] = make_pin("12", "P12", alt_functions=["TIM1", "DMA"])
    from pinseal.verifier.truth_adapters import TruthPin
    truth = {str(i): TruthPin(number=str(i), name=f"P{i}", alt_functions=frozenset())
             for i in range(1, 49)}
    truth["1"] = TruthPin(number="1", name="VBAT", alt_functions=frozenset())
    truth["12"] = TruthPin(number="12", name="P12",
                           alt_functions=frozenset({"TIM1", "USART2"}))
    report = cross_check(chip, truth=truth)
    assert any(i.code == "V3_ALT_FUNCTION_ORDER_DIFF" for i in report.issues)
    assert report.passed and report.exit_code == 0


def test_no_truth_means_no_v3():
    chip = make_chip(make_lqfp48())
    report = cross_check(chip, truth=None)
    assert not any(i.code.startswith("V3") for i in report.issues)


# ---------------------------------------------------------------- 强模型二审补齐回归

def test_v1_table_vs_package_count_mismatch_hard_halts():
    """pin_count_total 与 pins 均为 46，但封装是 LQFP-48 → 必须触发 V1_PIN_COUNT_MISMATCH。"""
    pkg = make_lqfp48()
    chip = ChipSpecIR(
        part_number="STM32G431CBT6",
        package=pkg,
        pin_table=PinTableIR(pin_count_total=46, pins=make_pins(46)),
    )
    report = cross_check(chip)
    assert "V1_PIN_COUNT_MISMATCH" in {i.code for i in report.issues}
    assert report.hard_halted and report.exit_code == 2


def test_v2_missing_pin_number_gap_hard_halts():
    """总数 48 对得上且无重复，但缺脚 48 多脚 49 → 必须触发 V2_PIN_MISSING_OR_DUPLICATE。"""
    pins = make_pins(48)
    pins[-1] = make_pin("49", "P49")  # 缺 48 脚，多 49 脚
    chip = make_chip(make_lqfp48(), pins=pins)
    report = cross_check(chip)
    assert "V2_PIN_MISSING_OR_DUPLICATE" in {i.code for i in report.issues}
    assert report.hard_halted and report.exit_code == 2


def test_v4_quad_package_dim_inconsistent_no_crash():
    """四方封装触发 V4 跨距超限时不得抛 AttributeError，且精准 L1 熔断。"""
    from conftest import dim
    pkg = make_lqfp48(body_x=dim(4.9, 5.0, 5.1), body_y=dim(4.9, 5.0, 5.1))  # 11*0.5=5.5 >= 5.0
    chip = make_chip(pkg)
    report = cross_check(chip)
    assert "V4_PACKAGE_DIM_INCONSISTENT" in {i.code for i in report.issues}
    assert report.hard_halted and report.exit_code == 2


def test_v4_epad_to_outer_pad_clearance_lt_0_20mm_hard_halts():
    """EPAD 虽未大于 body-2*lead，但求解后距外围焊盘内缘 < 0.20mm → V4 L1 熔断。"""
    from conftest import dim
    # QFN-56 外围焊盘内缘约 ±3.04mm；EPAD 5.8mm → 半宽 2.90mm → 间隙 0.14mm < 0.20mm
    pkg = make_qfn56(epad_x=dim(5.7, 5.8, 5.9), epad_y=dim(5.7, 5.8, 5.9))
    fp = solve_footprint(pkg)
    report = cross_check(make_chip(pkg), footprint=fp)
    assert "V4_PACKAGE_DIM_INCONSISTENT" in {i.code for i in report.issues}
    assert report.exit_code == 2


def test_load_truth_cubemx_xml_real_namespaced_format(tmp_path):
    """兼容真实 ST CubeMX 带命名空间属性格式（Position/Name/Signal@Name）。"""
    xml_path = tmp_path / "STM32G431C(6-8-B)Tx.xml"
    xml_path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Mcu xmlns="http://mcd.rou.st.com/modules.php?name=mcu" RefName="STM32G431CBTx">\n'
        '  <Pin Name="VBAT" Position="1" Type="Power"/>\n'
        '  <Pin Name="PA0" Position="10" Type="I/O">\n'
        '    <Signal Name="ADC1_IN1"/>\n'
        '    <Signal Name="TIM2_CH1"/>\n'
        '  </Pin>\n'
        '</Mcu>\n',
        encoding="utf-8",
    )
    truth = load_truth_cubemx_xml(xml_path)
    assert truth["1"].name == "VBAT"
    assert truth["10"].name == "PA0"
    assert truth["10"].alt_functions == frozenset({"ADC1_IN1", "TIM2_CH1"})


# ---------------------------------------------------------------- 强模型三审 H5 回归

def test_v5_resin_mode_on_2_or_4_layer_board_hard_halts():
    """2/4 层板误配 resin_plugged_6l 工艺模式 → 必须 L1 熔断，绝不静默 Exit 0（H5①）。"""
    fp = FootprintGeom(
        package_name="QFN-56_7x7mm_P0.4mm",
        pads=[], courtyard_x_mm=4.2, courtyard_y_mm=4.2,
        thermal_vias=[ThermalViaGeom(center_x_mm=0.0, center_y_mm=0.0,
                                     drill_mm=0.3, pad_mm=0.5, net="GND")],
        board_layers=2, via_in_pad_mode="resin_plugged_6l")
    report = cross_check(make_chip(make_qfn56()), footprint=fp)
    assert "V5_IPC_PROCESS_VIOLATION" in {i.code for i in report.issues}
    assert report.hard_halted and report.exit_code == 2


def test_v4_htssop_epad_not_falsely_blocked():
    """HTSSOP（外伸引脚）带大散热盘不得被 body−2×lead 误杀（H5②）。"""
    from conftest import dim
    pkg = make_lqfp48(
        package_name="HTSSOP-16_PWP", family="HTSSOP", pin_count=16,
        pitch_mm=0.65, pins_per_side=(0, 8, 0, 8),
        has_exposed_pad=True, epad_pin_number="17",
        body_x=dim(6.4, 6.5, 6.6), body_y=dim(4.3, 4.4, 4.5),
        span_x=dim(8.2, 8.5, 8.8), span_y=dim(4.3, 4.4, 4.5),
        lead_width=dim(0.19, 0.22, 0.25), lead_length=dim(0.7, 0.8, 0.9),
        epad_x=dim(5.5, 5.6, 5.7), epad_y=dim(2.3, 2.4, 2.5),
    )
    report = cross_check(make_chip(pkg))
    assert not report.hard_halted, [i.message for i in report.issues if i.severity == "ERROR"]


def test_v4_dfn_no_lead_axis_epad_not_falsely_blocked():
    """DFN 上下无脚轴（Y）不得扣 2×lead：EPAD_y 逼近本体时不得误杀（H5②）。"""
    from conftest import dim
    pkg = make_lqfp48(
        package_name="DFN-16_3x4mm", family="DFN", pin_count=16,
        pitch_mm=0.5, pins_per_side=(8, 0, 8, 0),
        has_exposed_pad=True, epad_pin_number="17",
        body_x=dim(2.9, 3.0, 3.1), body_y=dim(3.9, 4.0, 4.1),
        span_x=dim(3.4, 3.5, 3.6), span_y=dim(3.9, 4.0, 4.1),
        lead_width=dim(0.20, 0.23, 0.26), lead_length=dim(0.35, 0.4, 0.45),
        epad_x=dim(1.9, 2.0, 2.1), epad_y=dim(3.7, 3.8, 3.9),
    )
    report = cross_check(make_chip(pkg))
    v4 = [i for i in report.issues if i.code == "V4_PACKAGE_DIM_INCONSISTENT"]
    assert not v4, [i.message for i in v4]


def test_v4_span_smaller_than_body_hard_halts():
    """跨距小于本体（span < body）→ 封装自洽性失败 V4 L1 熔断（H5②）。"""
    from conftest import dim
    pkg = make_lqfp48(span_x=dim(6.5, 6.6, 6.7), span_y=dim(6.5, 6.6, 6.7))
    chip = make_chip(pkg)
    report = cross_check(chip)
    assert "V4_PACKAGE_DIM_INCONSISTENT" in {i.code for i in report.issues}
    assert report.exit_code == 2


def test_v2_footprint_pad_numbers_mismatch_hard_halts():
    """封装焊盘编号集合与引脚表不一致（LQFP-48 chip + QFN-56 fp）→ V2 L1 熔断（H5③）。"""
    chip = make_chip(make_lqfp48())
    fp = solve_footprint(make_qfn56())
    report = cross_check(chip, footprint=fp)
    codes = {i.code for i in report.issues}
    assert "V2_PIN_MISSING_OR_DUPLICATE" in codes
    assert report.exit_code == 2


def test_v5_actual_pad_gap_smaller_than_reported_hard_halts():
    """calc_trace 谎报 pad_gap=0.30 但实算焊盘间隙 0.05 → 实算值触发 V5 L1（H5③）。"""
    fp = solve_footprint(make_lqfp48())
    fp.calc_trace["pad_gap_mm"] = 0.30  # 篡改报告值
    # 直接构造：把每颗焊盘宽/高各增大 0.14mm（同侧相邻间隙 0.22 → 0.08）
    from pinseal.models import PadGeom
    fp.pads = [PadGeom(
        number=p.number, center_x_mm=p.center_x_mm, center_y_mm=p.center_y_mm,
        width_mm=p.width_mm + 0.14, height_mm=p.height_mm + 0.14,
        is_exposed_pad=p.is_exposed_pad) for p in fp.pads]
    report = cross_check(make_chip(make_lqfp48()), footprint=fp)
    assert "V5_IPC_PROCESS_VIOLATION" in {i.code for i in report.issues}
    assert report.exit_code == 2


def test_v5_g_min_le_zero_hard_halts():
    """G_min ≤ 0（两排焊盘内缘交叠）→ V5 L1 熔断（H5③）。"""
    fp = solve_footprint(make_lqfp48())
    fp.calc_trace["G_min_mm"] = -0.05
    report = cross_check(make_chip(make_lqfp48()), footprint=fp)
    assert "V5_IPC_PROCESS_VIOLATION" in {i.code for i in report.issues}
    assert report.exit_code == 2


def test_v5_stencil_aspect_ratio_lt_1_5_hard_halts():
    """钢网开窗宽高比 < 1.50 → V5 L1 熔断（H5③ 回归补齐）。"""
    fp = solve_footprint(make_qfn56())
    fp.stencil_apertures = [StencilAperture(center_x_mm=0, center_y_mm=0,
                                            width_mm=1, height_mm=1,
                                            area_ratio=2.0, aspect_ratio=1.40)]
    report = cross_check(make_chip(make_qfn56()), footprint=fp)
    assert report.exit_code == 2


def test_power_name_recognition_expanded_vcc_pgnd():
    """VCC/PGND 等电源命名必须命中电源判定（升级 L1 而非 L2）（H5④）。"""
    chip = make_chip(make_lqfp48())
    chip.pin_table.pins[9] = make_pin("10", "VCC_1")  # 普通类型但名字是电源域
    from pinseal.verifier.truth_adapters import TruthPin
    truth = {str(i): TruthPin(number=str(i), name=f"P{i}", alt_functions=frozenset())
             for i in range(1, 49)}
    truth["1"] = TruthPin(number="1", name="VBAT", alt_functions=frozenset())
    report = cross_check(chip, truth=truth)
    diff = [i for i in report.issues if i.subject == "10"]
    assert diff and diff[0].severity == "ERROR"
    assert diff[0].code == "V3_POWER_OR_TRUTH_CONFLICT"


def test_bga_truth_has_missing_pins_hard_halts():
    """真值表存在而引脚表缺失的脚号（BGA 场景）→ V2 L1 熔断（H5④）。"""
    pkg = make_lqfp48(family="BGA")
    chip = make_chip(pkg)
    from pinseal.verifier.truth_adapters import TruthPin
    truth = {str(i): TruthPin(number=str(i), name=f"P{i}", alt_functions=frozenset())
             for i in range(1, 50)}  # 真值 1..49，芯片只有 1..48
    report = cross_check(chip, truth=truth)
    assert "V2_PIN_MISSING_OR_DUPLICATE" in {i.code for i in report.issues}
    assert report.exit_code == 2


def test_v3_rule_pin_unknown_hard_halts():
    """规则引用引脚表中不存在的引脚号 → V3_RULE_PIN_UNKNOWN L1 熔断（回归补齐）。"""
    from conftest import make_rules
    chip = make_chip(make_lqfp48())
    chip = chip.model_copy(update={"rules": make_rules()})
    chip.rules.diff_pair_rules[0].pos_pin = "999"
    report = cross_check(chip)
    assert "V3_RULE_PIN_UNKNOWN" in {i.code for i in report.issues}
    assert report.exit_code == 2
