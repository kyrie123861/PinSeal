"""Phase 2 验收测试：V1~V5 交叉校验、三级分级熔断、--resolve 裁决放行闭环。"""

from __future__ import annotations

import pytest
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
    DimensionRange,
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
                                 pin_or_field="12", chosen_value="P12",
                                 reviewer_note="审查员张三：以通道 B 表格文本为准")])
        assert report.exit_code == 0 and report.passed
        assert not report.needs_review
        downgraded = [i for i in report.issues if i.subject == "12"]
        assert downgraded and downgraded[0].severity == "INFO"
        assert "已人工裁决放行" in (downgraded[0].detail or "")
        assert "张三" in (downgraded[0].detail or "")
    finally:
        tmp.cleanup()


def test_v3_io_diff_records_candidates():
    """四审 #8：V3_IO_NAME_DIFF 必须记录双通道候选值 candidates（通道A提取名, 通道B真值名）。"""
    chip, truth, tmp = _chip_with_io_diff()
    try:
        report = cross_check(chip, truth=truth)
        issues = [i for i in report.issues if i.code == "V3_IO_NAME_DIFF"]
        assert len(issues) == 1
        assert issues[0].candidates == ["PA11_X", "P12"]
    finally:
        tmp.cleanup()


def test_adjudication_outside_candidates_rejected():
    """四审 #8：chosen_value 不在候选值白名单且未 allow_custom → 拒绝放行，问题保持 Exit 3。"""
    chip, truth, tmp = _chip_with_io_diff()
    try:
        report = cross_check(chip, truth=truth,
                             adjudications=[AdjudicationItem(
                                 pin_or_field="12", chosen_value="GPIO_MADE_UP",
                                 reviewer_note="白名单外的垃圾值必须被拒")])
        assert report.exit_code == 3 and report.needs_review
        assert any(i.code == "ADJUDICATION_REJECTED" for i in report.issues)
        diff = [i for i in report.issues if i.code == "V3_IO_NAME_DIFF"]
        assert diff and diff[0].severity == "REVIEW_REQUIRED", "被拒绝的裁决绝不降级原问题"
    finally:
        tmp.cleanup()


def test_adjudication_allow_custom_without_note_rejected():
    """四审 #8：allow_custom=True 但 reviewer_note 为空 → 拒绝放行。"""
    chip, truth, tmp = _chip_with_io_diff()
    try:
        report = cross_check(chip, truth=truth,
                             adjudications=[AdjudicationItem(
                                 pin_or_field="12", chosen_value="PA11_MANUAL",
                                 reviewer_note="", allow_custom=True)])
        assert report.exit_code == 3
        assert any(i.code == "ADJUDICATION_REJECTED" for i in report.issues)
    finally:
        tmp.cleanup()


def test_adjudication_allow_custom_accepts_third_value():
    """四审 #8：双通道皆错时 allow_custom=True + 非空备注的合法第三值可放行并留痕。"""
    chip, truth, tmp = _chip_with_io_diff()
    try:
        report = cross_check(chip, truth=truth,
                             adjudications=[AdjudicationItem(
                                 pin_or_field="12", chosen_value="PA11_BOARD_REV2",
                                 reviewer_note="两通道皆错，工程师签字采用板卡自定义网络",
                                 allow_custom=True)])
        assert report.exit_code == 0 and report.passed
        downgraded = [i for i in report.issues if i.subject == "12"]
        assert downgraded and downgraded[0].severity == "INFO"
        assert "已人工裁决放行" in (downgraded[0].detail or "")
        assert "自定义" in (downgraded[0].detail or "")
    finally:
        tmp.cleanup()


def test_adjudication_reserved_power_name_rejected():
    """四审 #8：allow_custom 自定义值撞电源/地保留名（大小写不敏感）→ 拒绝放行。"""
    chip, truth, tmp = _chip_with_io_diff()
    try:
        report = cross_check(chip, truth=truth,
                             adjudications=[AdjudicationItem(
                                 pin_or_field="12", chosen_value="gnd",
                                 reviewer_note="试图改成电源保留名", allow_custom=True)])
        assert report.exit_code == 3
        assert any(i.code == "ADJUDICATION_REJECTED" for i in report.issues)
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


# ---------------------------------------------------------------- 四审 #7 通道 B 覆盖率门禁
# 用户拍板：CHANNEL_B_COVERAGE_MIN = 1.0（逐脚全覆盖才算双通道达标）；
# ground_truth / cross_model / deterministic_table 同一门槛；vlm_coarse 豁免覆盖率但
# 必须标注"结构粗检"；覆盖不足默认 L2 REVIEW_REQUIRED（Exit 3）；--resolve 签字值必须
# 精确等于 ACK_CHANNEL_B_DEGRADED；签字后 Exit 0 但报告保留 degraded 标注与覆盖率；
# 离线 build-from-ir（offline_ir）豁免门禁。

from pinseal.verifier.cross_check import (
    CHANNEL_B_ACK_VALUE,
    CHANNEL_B_COVERAGE_MIN,
)
from pinseal.verifier.truth_adapters import TruthPin


def _truth_table_1_to(count: int) -> dict[str, TruthPin]:
    table = {
        str(i): TruthPin(number=str(i), name=f"P{i}", alt_functions=frozenset())
        for i in range(1, count + 1)
    }
    if "1" in table:
        table["1"] = TruthPin(number="1", name="VBAT", alt_functions=frozenset())
    return table


def test_channel_b_coverage_min_is_full_coverage():
    """用户拍板常量：门槛必须为 1.0（逐脚全覆盖），ACK 签字串必须精确匹配。"""
    assert CHANNEL_B_COVERAGE_MIN == 1.0
    assert CHANNEL_B_ACK_VALUE == "ACK_CHANNEL_B_DEGRADED"


def test_channel_b_partial_coverage_triggers_l2_review():
    """确定性通道 B 只覆盖 24/48 脚 → V3_CHANNEL_B_DEGRADED L2 Exit 3 + 覆盖率落报告。"""
    chip = make_chip(make_lqfp48())
    truth = _truth_table_1_to(24)
    report = cross_check(chip, truth=truth, channel_b_mode="deterministic_table")
    gate = [i for i in report.issues if i.code == "V3_CHANNEL_B_DEGRADED"]
    assert gate, "覆盖率不足必须产出通道 B 降级问题"
    assert gate[0].severity == "REVIEW_REQUIRED"
    assert gate[0].candidates == [CHANNEL_B_ACK_VALUE]
    assert gate[0].subject == "CHANNEL_B_COVERAGE"
    assert report.needs_review and report.exit_code == 3
    assert report.channel_b_verified_pins == 24
    assert report.channel_b_total_pins == 48
    assert report.channel_b_coverage == 0.5
    assert report.channel_b_degraded is True
    assert "24/48" in (gate[0].detail or "")


def test_channel_b_full_coverage_passes_gate():
    """通道 B 覆盖 48/48 → 不触发降级门禁，覆盖率 1.0 落报告。"""
    chip = make_chip(make_lqfp48())
    truth = _truth_table_1_to(48)
    truth["1"] = TruthPin(number="1", name="VBAT", alt_functions=frozenset())
    report = cross_check(chip, truth=truth, channel_b_mode="ground_truth")
    assert not any(i.code == "V3_CHANNEL_B_DEGRADED" for i in report.issues)
    assert report.channel_b_coverage == 1.0
    assert report.channel_b_degraded is False
    assert report.passed and report.exit_code == 0


def test_channel_b_empty_truth_gated_mode_zero_coverage_halts():
    """门禁模式但通道 B 零产出（truth=None）→ 覆盖率 0.0，绝不静默 Exit 0（四审 #7 根因）。"""
    chip = make_chip(make_lqfp48())
    report = cross_check(chip, truth=None, channel_b_mode="deterministic_table")
    assert any(i.code == "V3_CHANNEL_B_DEGRADED" for i in report.issues)
    assert report.channel_b_coverage == 0.0
    assert report.needs_review and report.exit_code == 3


def test_channel_b_vlm_coarse_exempt_but_labeled_structural_check():
    """vlm_coarse 豁免覆盖率门禁，但必须产出"结构粗检"标注（INFO，不阻断）。"""
    chip = make_chip(make_lqfp48())
    truth = _truth_table_1_to(2)  # VLM 只回电源/地脚，绝不能因此触发覆盖率门禁
    report = cross_check(chip, truth=truth, channel_b_mode="vlm_coarse")
    assert not any(i.code == "V3_CHANNEL_B_DEGRADED" for i in report.issues)
    note = [i for i in report.issues if i.code == "V3_CHANNEL_B_VLM_COARSE"]
    assert note and note[0].severity == "INFO"
    assert "结构粗检" in note[0].message
    assert report.passed and report.exit_code == 0


def test_channel_b_offline_ir_exempt():
    """offline_ir（离线 build-from-ir）豁免覆盖率门禁，不产出降级问题。"""
    chip = make_chip(make_lqfp48())
    truth = _truth_table_1_to(24)
    report = cross_check(chip, truth=truth, channel_b_mode="offline_ir")
    assert not any(i.code == "V3_CHANNEL_B_DEGRADED" for i in report.issues)
    assert report.channel_b_coverage is None
    assert report.passed


def test_channel_b_none_mode_no_gate():
    """缺省 mode（离线求解器直接调 cross_check 的旧路径）不做任何通道 B 门禁。"""
    chip = make_chip(make_lqfp48())
    truth = _truth_table_1_to(24)
    report = cross_check(chip, truth=truth)
    assert not any(i.code == "V3_CHANNEL_B_DEGRADED" for i in report.issues)
    assert report.passed and report.exit_code == 0


def test_ack_exact_value_releases_coverage_gate_but_keeps_degraded_marker():
    """签字值精确等于 ACK_CHANNEL_B_DEGRADED → 降级 INFO Exit 0，但 degraded 标注与覆盖率保留。"""
    chip = make_chip(make_lqfp48())
    truth = _truth_table_1_to(24)
    report = cross_check(chip, truth=truth, channel_b_mode="deterministic_table",
                         adjudications=[AdjudicationItem(
                             pin_or_field="CHANNEL_B_COVERAGE",
                             chosen_value=CHANNEL_B_ACK_VALUE,
                             reviewer_note="已知离线复现仅核结构，接受降级放行")])
    gate = [i for i in report.issues if i.code == "V3_CHANNEL_B_DEGRADED"]
    assert gate and gate[0].severity == "INFO", "签字放行后原问题降级 INFO"
    assert "已人工裁决放行" in (gate[0].detail or "")
    assert report.passed and report.exit_code == 0
    # 降级标注与覆盖率永不消失（绝不把覆盖率不足伪装成双通道达标）
    assert report.channel_b_degraded is True
    assert report.channel_b_coverage == 0.5


def test_ack_wrong_value_rejected_stays_exit_3():
    """签字值不是固定字符串（如随意 "yes"）→ 拒绝放行，保持 Exit 3。"""
    chip = make_chip(make_lqfp48())
    truth = _truth_table_1_to(24)
    report = cross_check(chip, truth=truth, channel_b_mode="deterministic_table",
                         adjudications=[AdjudicationItem(
                             pin_or_field="CHANNEL_B_COVERAGE", chosen_value="yes",
                             reviewer_note="随便签一个")])
    gate = [i for i in report.issues if i.code == "V3_CHANNEL_B_DEGRADED"]
    assert gate and gate[0].severity == "REVIEW_REQUIRED"
    assert any(i.code == "ADJUDICATION_REJECTED" for i in report.issues)
    assert report.needs_review and report.exit_code == 3


def test_ack_allow_custom_path_rejected_for_coverage_gate():
    """覆盖率门禁项禁用 allow_custom 自定义第三值——签字值只能是固定 ACK 串。"""
    chip = make_chip(make_lqfp48())
    truth = _truth_table_1_to(24)
    report = cross_check(chip, truth=truth, channel_b_mode="deterministic_table",
                         adjudications=[AdjudicationItem(
                             pin_or_field="CHANNEL_B_COVERAGE",
                             chosen_value="ACK_SOMETHING_ELSE",
                             reviewer_note="试图自定义签字串", allow_custom=True)])
    gate = [i for i in report.issues if i.code == "V3_CHANNEL_B_DEGRADED"]
    assert gate and gate[0].severity == "REVIEW_REQUIRED"
    assert any(i.code == "ADJUDICATION_REJECTED" for i in report.issues)
    assert report.needs_review and report.exit_code == 3


# ---------------------------------------------------------------- 第二轮优化 2 回归

def test_round2_indexed_rail_alias_normalized_as_info():
    """VDD<->VDD_1 / VSS<->VSS_3 / VDD3P3<->VDD3P3_2 / BAT<->BAT_1 → INFO V3_INDEXED_RAIL_NORMALIZED (Exit 0)。"""
    from pinseal.verifier.cross_check import is_indexed_rail_alias

    chip = make_chip(make_lqfp48())
    pairs = [
        ("1", "VDD", "VDD_1", "POWER_IN"),
        ("2", "VSS", "VSS_3", "GND"),
        ("3", "VDD3P3", "VDD3P3_2", "POWER_IN"),
        ("4", "BAT", "BAT_1", "POWER_IN"),
    ]
    new_pins = list(chip.pin_table.pins)
    truth: dict[str, TruthPin] = {}
    for p in new_pins:
        truth[p.number] = TruthPin(number=p.number, name=p.name, alt_functions=frozenset(p.alt_functions))
    for num, ext_name, tru_name, etype in pairs:
        assert is_indexed_rail_alias(ext_name, tru_name) is True
        idx = next(i for i, p in enumerate(new_pins) if p.number == num)
        new_pins[idx] = new_pins[idx].model_copy(update={"name": ext_name, "electrical_type": etype})
        truth[num] = TruthPin(number=num, name=tru_name, alt_functions=frozenset())

    chip2 = chip.model_copy(update={"pin_table": chip.pin_table.model_copy(update={"pins": new_pins})})
    report = cross_check(chip2, truth=truth, channel_b_mode="ground_truth")
    info_codes = [i.code for i in report.issues if i.code == "V3_INDEXED_RAIL_NORMALIZED"]
    assert len(info_codes) == 4
    assert report.passed and report.exit_code == 0


@pytest.mark.parametrize(("ext_name", "tru_name"), [
    ("VDD", "VDDA"),
    ("VDD", "VSS"),
    ("VDD_1", "VDD_2"),
    ("PA0", "VBAT"),
])
def test_round2_real_power_conflicts_still_l1_error(ext_name, tru_name):
    """VDD vs VDDA / VDD vs VSS / VDD_1 vs VDD_2 / PA0 vs VBAT → 仍 100% L1 ERROR (Exit 2)。"""
    from pinseal.verifier.cross_check import is_indexed_rail_alias

    assert is_indexed_rail_alias(ext_name, tru_name) is False
    chip = make_chip(make_lqfp48())
    new_pins = list(chip.pin_table.pins)
    new_pins[0] = new_pins[0].model_copy(update={"name": ext_name, "electrical_type": "POWER_IN"})
    truth = {
        p.number: TruthPin(number=p.number, name=p.name, alt_functions=frozenset(p.alt_functions))
        for p in new_pins
    }
    truth["1"] = TruthPin(number="1", name=tru_name, alt_functions=frozenset())
    chip2 = chip.model_copy(update={"pin_table": chip.pin_table.model_copy(update={"pins": new_pins})})
    report = cross_check(chip2, truth=truth, channel_b_mode="ground_truth")
    assert "V3_POWER_OR_TRUTH_CONFLICT" in {i.code for i in report.issues}
    assert report.hard_halted and report.exit_code == 2


def test_round2_pa0_vs_pa0_wkup1_still_l2_review_required():
    """PA0 vs PA0_WKUP1 非纯数字后缀 → 仍走 L2 REVIEW_REQUIRED (Exit 3)。"""
    from pinseal.verifier.cross_check import is_indexed_rail_alias

    assert is_indexed_rail_alias("PA0", "PA0_WKUP1") is False
    chip = make_chip(make_lqfp48())
    new_pins = list(chip.pin_table.pins)
    new_pins[1] = new_pins[1].model_copy(update={"name": "PA0_WKUP1", "electrical_type": "BIDIR"})
    truth = {
        p.number: TruthPin(number=p.number, name=p.name, alt_functions=frozenset(p.alt_functions))
        for p in new_pins
    }
    truth["2"] = TruthPin(number="2", name="PA0", alt_functions=frozenset())
    chip2 = chip.model_copy(update={"pin_table": chip.pin_table.model_copy(update={"pins": new_pins})})
    report = cross_check(chip2, truth=truth, channel_b_mode="ground_truth")
    assert "V3_IO_NAME_DIFF" in {i.code for i in report.issues}
    assert report.needs_review and report.exit_code == 3


def test_round2_unicode_dash_normalized():
    """D–（U+2013）vs D- → 归一通过且不触发 L2/L1。"""
    from pinseal.verifier.cross_check import normalize_pin_name

    assert normalize_pin_name(" D\u2013 ") == "D-"
    assert normalize_pin_name("D\u2014") == "D-"
    chip = make_chip(make_lqfp48())
    new_pins = list(chip.pin_table.pins)
    new_pins[2] = new_pins[2].model_copy(update={"name": "D\u2013", "electrical_type": "BIDIR"})
    truth = {
        p.number: TruthPin(number=p.number, name=p.name, alt_functions=frozenset(p.alt_functions))
        for p in new_pins
    }
    truth["3"] = TruthPin(number="3", name="D-", alt_functions=frozenset())
    chip2 = chip.model_copy(update={"pin_table": chip.pin_table.model_copy(update={"pins": new_pins})})
    report = cross_check(chip2, truth=truth, channel_b_mode="ground_truth")
    assert report.passed and report.exit_code == 0


def test_round2_epad_ep_alias_normalized_and_duplicate_blocked():
    """QFN-56+EPAD 写 'EP' 对齐 '57' → 归一通过且覆盖率 1.0；同时存在 'EP' 与 '57' → L1 ERROR。"""
    from pinseal.ingest import normalize_chip_pin_conventions

    chip = make_chip(make_qfn56())
    truth = {
        p.number: TruthPin(number=p.number, name=p.name, alt_functions=frozenset(p.alt_functions))
        for p in chip.pin_table.pins
    }
    # 唯一别名 EP → 对齐真值 57
    ep_pins = [p.model_copy(update={"number": "EP"}) if p.number == "57" else p for p in chip.pin_table.pins]
    chip_ep = chip.model_copy(update={"pin_table": chip.pin_table.model_copy(update={"pins": ep_pins})})
    report_ok = cross_check(chip_ep, truth=truth, channel_b_mode="ground_truth")
    assert report_ok.passed and report_ok.exit_code == 0
    assert report_ok.channel_b_coverage == 1.0

    # ingest 归一函数将唯一 EP 归一为 57
    normed = normalize_chip_pin_conventions(chip_ep)
    assert "57" in {p.number for p in normed.pin_table.pins}
    assert "EP" not in {p.number for p in normed.pin_table.pins}

    # 同时存在 EP 与 57（疑似重脚）→ 严禁合并，照常 L1 ERROR
    dup_pins = [*chip.pin_table.pins, chip.pin_table.pins[-1].model_copy(update={"number": "EP"})]
    chip_dup = chip.model_copy(update={"pin_table": chip.pin_table.model_copy(update={"pins": dup_pins})})
    normed_dup = normalize_chip_pin_conventions(chip_dup)
    assert len(normed_dup.pin_table.pins) == len(dup_pins)
    report_dup = cross_check(chip_dup, truth=truth, channel_b_mode="ground_truth")
    assert report_dup.hard_halted and report_dup.exit_code == 2
    assert "V1_PIN_COUNT_MISMATCH" in {i.code for i in report_dup.issues}


# ---------------------------------------------------------------- 阶段一 B 方案：EPAD 语义拆分


def test_phase1_epad_missing_dims_triggers_l2_without_v2_l1_escalation():
    """has_exposed_pad=True 且 epad_x/y=None → 仅触发 L2 V4_EPAD_DIMS_MISSING (Exit 3)，EPAD 脚不误报 L1 V2。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    fp = solve_footprint(pkg)
    # 不画假 EPAD 焊盘
    assert not any(p.is_exposed_pad for p in fp.pads)
    assert len(fp.pads) == 56

    truth = {
        p.number: TruthPin(number=p.number, name=p.name, alt_functions=frozenset(p.alt_functions))
        for p in chip.pin_table.pins
    }
    report = cross_check(chip, footprint=fp, truth=truth, channel_b_mode="ground_truth")
    assert report.exit_code == 3
    assert report.needs_review is True
    assert report.hard_halted is False
    codes = {i.code for i in report.issues}
    assert "V4_EPAD_DIMS_MISSING" in codes
    assert "V2_PIN_MISSING_OR_DUPLICATE" not in codes
    assert "V1_PIN_COUNT_MISMATCH" not in codes
    epad_issue = next(i for i in report.issues if i.code == "V4_EPAD_DIMS_MISSING")
    assert epad_issue.severity == "REVIEW_REQUIRED"
    assert "EPAD 尺寸待人工补填" in epad_issue.message


def test_phase1_epad_missing_dims_with_ep_alias_stays_l2():
    """EPAD 引脚编号为别名 'EP' 且尺寸为 None 时，同样仅走 L2 Exit 3，不误报 L1 V2。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    ep_pins = [p.model_copy(update={"number": "EP"}) if p.number == "57" else p for p in chip.pin_table.pins]
    chip_ep = chip.model_copy(update={"pin_table": chip.pin_table.model_copy(update={"pins": ep_pins})})
    fp = solve_footprint(pkg)
    report = cross_check(chip_ep, footprint=fp)
    assert report.exit_code == 3
    assert report.needs_review is True and report.hard_halted is False
    assert "V4_EPAD_DIMS_MISSING" in {i.code for i in report.issues}
    assert "V2_PIN_MISSING_OR_DUPLICATE" not in {i.code for i in report.issues}


def test_phase1_epad_missing_dims_peripheral_pin_missing_still_l1():
    """EPAD 尺寸缺失时若同时缺少真实外围脚，仍 100% 触发 L1 Exit 2（绝不削弱安全底线）。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    # 删掉外围第 12 脚
    bad_pins = [p for p in chip.pin_table.pins if p.number != "12"]
    bad_chip = chip.model_copy(update={
        "pin_table": chip.pin_table.model_copy(update={"pins": bad_pins}),
    })
    fp = solve_footprint(pkg)
    report = cross_check(bad_chip, footprint=fp)
    assert report.exit_code == 2
    assert report.hard_halted is True
    codes = {i.code for i in report.issues if i.severity == "ERROR"}
    assert "V1_PIN_COUNT_MISMATCH" in codes
    assert "V2_PIN_MISSING_OR_DUPLICATE" in codes


# ---------------------------------------------------------------- 阶段二：EPAD --resolve 补填校验与非 L2 拒绝


def test_phase2_epad_adjudication_valid_releases_l2_with_audit_trail():
    """合法 EPAD 补填（>0、不超本体、含签字与来源）降级 V4_EPAD_DIMS_MISSING 为 INFO 并留痕。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    fp = solve_footprint(pkg)
    adj = AdjudicationItem(
        pin_or_field="EPAD_DIMS",
        epad_x=4.0,
        epad_y=4.0,
        reviewer="Engineer_Zhang",
        source="查 Figure 7-1 人工量取",
    )
    report = cross_check(chip, footprint=fp, adjudications=[adj])
    assert report.passed and report.exit_code == 0
    issue = next(i for i in report.issues if i.code == "V4_EPAD_DIMS_MISSING")
    assert issue.severity == "INFO"
    assert "已人工补填放行" in (issue.detail or "")
    assert "Engineer_Zhang" in (issue.detail or "")
    assert "查 Figure 7-1 人工量取" in (issue.detail or "")


@pytest.mark.parametrize(
    ("kwargs", "reason_kw"),
    [
        ({"epad_x": 0.0, "epad_y": 4.0, "reviewer": "A", "source": "查图"}, "> 0"),
        ({"epad_x": 4.0, "epad_y": 0.0, "reviewer": "A", "source": "查图"}, "> 0"),
        ({"epad_x": -1.5, "epad_y": 4.0, "reviewer": "A", "source": "查图"}, "> 0"),
        ({"epad_x": 4.0, "epad_y": -0.2, "reviewer": "A", "source": "查图"}, "> 0"),
        ({"epad_x": 7.0, "epad_y": 4.0, "reviewer": "A", "source": "查图"}, "本体"),
        ({"epad_x": 7.5, "epad_y": 4.0, "reviewer": "A", "source": "查图"}, "本体"),
        ({"epad_x": 4.0, "epad_y": 7.2, "reviewer": "A", "source": "查图"}, "本体"),
        ({"epad_x": None, "epad_y": 4.0, "reviewer": "A", "source": "查图"}, "epad_x"),
        ({"epad_x": 4.0, "epad_y": None, "reviewer": "A", "source": "查图"}, "epad_y"),
        ({"epad_x": 4.0, "epad_y": 4.0, "reviewer": "", "source": "查图"}, "签字"),
        ({"epad_x": 4.0, "epad_y": 4.0, "reviewer": "   ", "source": "查图"}, "签字"),
        ({"epad_x": 4.0, "epad_y": 4.0, "reviewer": "A", "source": ""}, "来源"),
        ({"epad_x": 4.0, "epad_y": 4.0, "reviewer": "A", "source": "   "}, "来源"),
        ({"epad_x": DimensionRange(min_mm=0.0, nom_mm=4.0, max_mm=4.1), "epad_y": 4.0, "reviewer": "A", "source": "查图"}, "> 0"),
        ({"epad_x": DimensionRange(min_mm=3.9, nom_mm=4.0, max_mm=7.5), "epad_y": 4.0, "reviewer": "A", "source": "查图"}, "本体"),
    ],
)
def test_phase2_epad_adjudication_invalid_inputs_rejected(kwargs, reason_kw):
    """负向测试：0 / 负数 / 超本体 / 缺补填值 / 缺签字 / 缺来源全部拒绝且维持 L2 Exit 3。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    fp = solve_footprint(pkg)
    adj = AdjudicationItem(pin_or_field="EPAD_DIMS", **kwargs)
    report = cross_check(chip, footprint=fp, adjudications=[adj])
    assert report.needs_review and report.exit_code == 3
    rej = [i for i in report.issues if i.code == "ADJUDICATION_REJECTED"]
    assert rej and reason_kw in rej[0].message


def test_phase2_epad_adjudication_on_non_l2_states_rejected():
    """负向测试：非 L2 状态（正常通过的芯片 / 无 EPAD 芯片 / L1 硬熔断芯片）强行 resolve 全部拒绝。"""
    adj = AdjudicationItem(
        pin_or_field="EPAD_DIMS",
        epad_x=4.0,
        epad_y=4.0,
        reviewer="Alice",
        source="查 Figure 7-1 人工量取",
    )
    # 1. 无 EPAD 封装（LQFP-48，非 L2）强行 EPAD resolve → ERROR ADJUDICATION_NON_L2_REJECTED (Exit 2)
    chip_lqfp = make_chip(make_lqfp48())
    rep_lqfp = cross_check(chip_lqfp, footprint=solve_footprint(chip_lqfp.package), adjudications=[adj])
    assert rep_lqfp.hard_halted and rep_lqfp.exit_code == 2
    assert "ADJUDICATION_NON_L2_REJECTED" in {i.code for i in rep_lqfp.issues}

    # 2. 已有合法 EPAD 尺寸的 QFN-56（PASSED，非 L2）强行 EPAD resolve → Exit 2 拒绝篡改
    chip_qfn_ok = make_chip(make_qfn56())
    rep_qfn_ok = cross_check(chip_qfn_ok, footprint=solve_footprint(chip_qfn_ok.package), adjudications=[adj])
    assert rep_qfn_ok.hard_halted and rep_qfn_ok.exit_code == 2
    assert "ADJUDICATION_NON_L2_REJECTED" in {i.code for i in rep_qfn_ok.issues}

    # 3. L1 硬熔断（外围缺脚 + EPAD 缺失）强行 resolve → 仍 L1 Exit 2 且拒绝放行
    pkg_null = make_qfn56(epad_x=None, epad_y=None)
    chip_l1 = make_chip(pkg_null)
    bad_pins = [p for p in chip_l1.pin_table.pins if p.number != "12"]
    chip_l1 = chip_l1.model_copy(update={
        "pin_table": chip_l1.pin_table.model_copy(update={"pins": bad_pins}),
    })
    rep_l1 = cross_check(chip_l1, footprint=solve_footprint(pkg_null), adjudications=[adj])
    assert rep_l1.hard_halted and rep_l1.exit_code == 2
    assert "ADJUDICATION_NON_L2_REJECTED" in {i.code for i in rep_l1.issues}


# ---------------------------------------------------------------- 独立审查 P1#2 / P2#4 / P2#5 / P2#6 / P3#7


def test_p1_2_unique_ep_alias_passes_both_l2_and_resolved_rerun_while_coexistence_halts():
    """P1#2：唯一 EP 别名贯穿 L2 暂停与重跑两段均不误报 V2；57+EP 共存与 EP+EPAD 双别名仍 L1 Exit 2。"""
    pkg_resolved = make_qfn56(epad_x=DimensionRange(min_mm=4.0, nom_mm=4.0, max_mm=4.0),
                              epad_y=DimensionRange(min_mm=4.0, nom_mm=4.0, max_mm=4.0))
    chip_base = make_chip(pkg_resolved)
    ep_pins = [p.model_copy(update={"number": "EP"}) if p.number == "57" else p for p in chip_base.pin_table.pins]
    chip_ep = chip_base.model_copy(update={"pin_table": chip_base.pin_table.model_copy(update={"pins": ep_pins})})
    fp_resolved = solve_footprint(pkg_resolved)
    rep_ok = cross_check(chip_ep, footprint=fp_resolved)
    assert rep_ok.passed and rep_ok.exit_code == 0

    # 攻击组合 1：57 + EP 共存 → 仍 L1 Exit 2
    coexist_pins = [*chip_base.pin_table.pins, chip_base.pin_table.pins[-1].model_copy(update={"number": "EP"})]
    chip_coexist = chip_base.model_copy(update={
        "pin_table": chip_base.pin_table.model_copy(update={"pins": coexist_pins}),
    })
    rep_coexist = cross_check(chip_coexist, footprint=fp_resolved)
    assert rep_coexist.hard_halted and rep_coexist.exit_code == 2

    # 攻击组合 2：EP + EPAD 双别名共存 → 仍 L1 Exit 2
    dual_alias_pins = [*ep_pins, chip_base.pin_table.pins[-1].model_copy(update={"number": "EPAD"})]
    chip_dual = chip_base.model_copy(update={
        "pin_table": chip_base.pin_table.model_copy(update={"pins": dual_alias_pins}),
    })
    rep_dual = cross_check(chip_dual, footprint=fp_resolved)
    assert rep_dual.hard_halted and rep_dual.exit_code == 2


@pytest.mark.parametrize(
    ("reviewer", "source", "kw"),
    [
        ("\u200b", "查 Figure 7-1 人工量取", "零宽"),
        ("\u200c\ufeff\u2060", "查 Figure 7-1 人工量取", "零宽"),
        ("\u2800\u3000", "查 Figure 7-1 人工量取", "零宽"),
        ("Alice", "\u200b\u200d", "零宽"),
        ("Alice", "\ufeff \u00a0", "零宽"),
        ("A" * 41, "查 Figure 7-1 人工量取", "上限"),
        ("Alice", "S" * 201, "上限"),
    ],
)
def test_p2_4_reviewer_source_length_and_invisible_chars_rejected(reviewer, source, kw):
    """P2#4：reviewer ≤40、source ≤200，拒绝零宽/不可见字符构成的伪非空。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    adj = AdjudicationItem(pin_or_field="EPAD_DIMS", epad_x=4.0, epad_y=4.0, reviewer=reviewer, source=source)
    rep = cross_check(chip, footprint=solve_footprint(pkg), adjudications=[adj])
    assert rep.needs_review and rep.exit_code == 3
    rej = [i for i in rep.issues if i.code == "ADJUDICATION_REJECTED"]
    assert rej and kw in rej[0].message


def test_p2_5_dimension_range_max_equal_body_max_rejected():
    """P2#5：DimensionRange 上界 max_mm 必须严格小于 body.max_mm，判等拒绝。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)  # body_x/y = 6.9 / 7.0 / 7.1
    chip = make_chip(pkg)
    for bad_x, bad_y in [
        (DimensionRange(min_mm=3.9, nom_mm=4.0, max_mm=7.1), 4.0),
        (4.0, DimensionRange(min_mm=3.9, nom_mm=4.0, max_mm=7.1)),
    ]:
        adj = AdjudicationItem(
            pin_or_field="EPAD_DIMS", epad_x=bad_x, epad_y=bad_y,
            reviewer="Alice", source="查 Figure 7-1",
        )
        rep = cross_check(chip, footprint=solve_footprint(pkg), adjudications=[adj])
        assert rep.needs_review and rep.exit_code == 3
        rej = [i for i in rep.issues if i.code == "ADJUDICATION_REJECTED"]
        assert rej and "严格小于" in rej[0].message


def test_p2_6_mixed_adjudication_batch_blocks_all_no_partial_downgrade():
    """P2#6：混合提交（一条合法 + 一条非法）必须整批阻断，严禁部分降级。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    truth = {
        p.number: TruthPin(number=p.number, name=p.name, alt_functions=frozenset(p.alt_functions))
        for p in chip.pin_table.pins
    }
    truth["2"] = TruthPin(number="2", name="PA2_ALT", alt_functions=frozenset())

    # 1. 引脚裁决合法 + EPAD 裁决缺来源非法 → 两条 REVIEW_REQUIRED 必须都保持未降级！
    rep1 = cross_check(
        chip,
        footprint=solve_footprint(pkg),
        truth=truth,
        adjudications=[
            AdjudicationItem(pin_or_field="2", chosen_value="PA2_ALT", reviewer_note="核对确认"),
            AdjudicationItem(pin_or_field="EPAD_DIMS", epad_x=4.0, epad_y=4.0, reviewer="A", source=""),
        ],
    )
    assert rep1.needs_review and rep1.exit_code == 3
    still_review = {i.code for i in rep1.issues if i.severity == "REVIEW_REQUIRED"}
    assert still_review == {"V3_IO_NAME_DIFF", "V4_EPAD_DIMS_MISSING"}
    assert any(i.code == "ADJUDICATION_BATCH_ABORTED" for i in rep1.issues)

    # 2. EPAD 裁决合法 + 引脚裁决白名单外非法 → 两条 REVIEW_REQUIRED 必须都保持未降级！
    rep2 = cross_check(
        chip,
        footprint=solve_footprint(pkg),
        truth=truth,
        adjudications=[
            AdjudicationItem(pin_or_field="EPAD_DIMS", epad_x=4.0, epad_y=4.0, reviewer="A", source="查图"),
            AdjudicationItem(pin_or_field="2", chosen_value="BOGUS_NAME", reviewer_note="错"),
        ],
    )
    assert rep2.needs_review and rep2.exit_code == 3
    still_review2 = {i.code for i in rep2.issues if i.severity == "REVIEW_REQUIRED"}
    assert still_review2 == {"V3_IO_NAME_DIFF", "V4_EPAD_DIMS_MISSING"}
    assert any(i.code == "ADJUDICATION_BATCH_ABORTED" for i in rep2.issues)


@pytest.mark.parametrize("bad_field", ["epad_dims", "epad_x", "12", "EPAD", ""])
def test_p3_7_is_epad_adjudication_item_exact_field_match_only(bad_field):
    """P3#7：pin_or_field 必须精确等于 EPAD_DIMS；携带 epad_x/y 但字段名不对直接拒绝。"""
    from pinseal.verifier.cross_check import is_epad_adjudication_item

    adj = AdjudicationItem(
        pin_or_field=bad_field, epad_x=4.0, epad_y=4.0,
        reviewer="Alice", source="查 Figure 7-1",
    )
    assert is_epad_adjudication_item(adj) is False

    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    rep = cross_check(chip, footprint=solve_footprint(pkg), adjudications=[adj])
    assert rep.needs_review and rep.exit_code == 3
    assert any(i.code == "ADJUDICATION_REJECTED" and "EPAD_DIMS" in i.message for i in rep.issues)


# ---------------------------------------------------------------- 复审 P2 回归测试


def test_rereview_p2_dimension_range_upper_bound_rejects_7_05_and_6_5():
    """复审 P2：epad max_mm 必须严格 < body.min_mm（7.05/6.9 拒绝），且 QFN/DFN _check_v4 校验 max_mm < limit（6.5 拒绝）。"""
    pkg_null = make_qfn56(epad_x=None, epad_y=None)  # body_x/y=(6.9, 7.0, 7.1), lead_length=(0.3, 0.35, 0.4), limit=6.30
    chip_null = make_chip(pkg_null)

    # 1. max_mm=7.05（> body.min_mm=6.9 且 < body.max_mm=7.1）与 max_mm=6.9（== body.min_mm）→ validate_epad_adjudication 拒绝
    for bad_max in (7.05, 6.9):
        for ex, ey in [
            (DimensionRange(min_mm=3.9, nom_mm=4.0, max_mm=bad_max), 4.0),
            (4.0, DimensionRange(min_mm=3.9, nom_mm=4.0, max_mm=bad_max)),
        ]:
            adj = AdjudicationItem(
                pin_or_field="EPAD_DIMS", epad_x=ex, epad_y=ey,
                reviewer="Engineer_Li", source="查 Figure 7-1 人工量取",
            )
            rep = cross_check(chip_null, footprint=solve_footprint(pkg_null), adjudications=[adj])
            assert rep.needs_review and rep.exit_code == 3
            rej = [i for i in rep.issues if i.code == "ADJUDICATION_REJECTED"]
            assert rej and "body_" in rej[0].message and "min_mm" in rej[0].message

    # 2. max_mm=6.5（< body.min_mm=6.9 但 >= QFN 可用区 limit=6.30/6.20）→ _check_v4 必须报 L1 V4_PACKAGE_DIM_INCONSISTENT
    for axis_kwargs in [
        {"epad_x": DimensionRange(min_mm=3.9, nom_mm=4.0, max_mm=6.5),
         "epad_y": DimensionRange(min_mm=3.9, nom_mm=4.0, max_mm=4.1)},
        {"epad_x": DimensionRange(min_mm=3.9, nom_mm=4.0, max_mm=4.1),
         "epad_y": DimensionRange(min_mm=3.9, nom_mm=4.0, max_mm=6.5)},
    ]:
        pkg_65 = make_qfn56(**axis_kwargs)
        rep_65 = cross_check(make_chip(pkg_65), footprint=solve_footprint(pkg_65))
        assert rep_65.hard_halted and rep_65.exit_code == 2
        assert any(i.code == "V4_PACKAGE_DIM_INCONSISTENT" for i in rep_65.issues)

    # 3. DFN 同样在有脚轴校验 epad.max_mm < limit_x
    from conftest import dim
    dfn_bad = make_lqfp48(
        package_name="DFN-16_3x4mm", family="DFN", pin_count=16,
        pitch_mm=0.5, pins_per_side=(8, 0, 8, 0),
        has_exposed_pad=True, epad_pin_number="17",
        body_x=dim(2.9, 3.0, 3.1), body_y=dim(3.9, 4.0, 4.1),
        span_x=dim(3.4, 3.5, 3.6), span_y=dim(3.9, 4.0, 4.1),
        lead_width=dim(0.20, 0.23, 0.26), lead_length=dim(0.35, 0.4, 0.45),
        epad_x=dim(1.9, 2.0, 2.3), epad_y=dim(3.7, 3.8, 3.9),  # limit_x = 3.0 - 0.8 = 2.2 < 2.3
    )
    rep_dfn = cross_check(make_chip(dfn_bad))
    assert rep_dfn.hard_halted and rep_dfn.exit_code == 2
    assert any(i.code == "V4_PACKAGE_DIM_INCONSISTENT" for i in rep_dfn.issues)


@pytest.mark.parametrize(
    "bad_text",
    [
        "\u034f",         # Mn: COMBINING GRAPHEME JOINER
        "\ufe0e\ufe0f",   # Mn: VARIATION SELECTOR-15/16
        "\u17b4\u17b5",   # Mn: KHMER VOWEL INHERENT AQ/AA
        "\u20dd",         # Me: COMBINING ENCLOSING CIRCLE
        "A\u0000\nB",     # Cc: NUL + LF embedded
        "\nEngineer",     # Cc: leading LF (checked before strip)
        "Source\r",       # Cc: trailing CR (checked before strip)
        "A\tB",           # Cc: embedded TAB
    ],
)
def test_rereview_p2_mn_me_and_cc_control_chars_rejected(bad_text):
    """复审 P2：_visible_chars 排除 Mn/Me；reviewer/source 任一位置含 Cc 控制符整串拒绝。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    fp = solve_footprint(pkg)

    # reviewer 载体
    rep_rev = cross_check(
        chip, footprint=fp,
        adjudications=[AdjudicationItem(
            pin_or_field="EPAD_DIMS", epad_x=4.0, epad_y=4.0,
            reviewer=bad_text, source="查 Figure 7-1 人工量取",
        )],
    )
    assert rep_rev.needs_review and rep_rev.exit_code == 3
    assert any(i.code == "ADJUDICATION_REJECTED" for i in rep_rev.issues)

    # source 载体
    rep_src = cross_check(
        chip, footprint=fp,
        adjudications=[AdjudicationItem(
            pin_or_field="EPAD_DIMS", epad_x=4.0, epad_y=4.0,
            reviewer="Engineer_Li", source=bad_text,
        )],
    )
    assert rep_src.needs_review and rep_src.exit_code == 3
    assert any(i.code == "ADJUDICATION_REJECTED" for i in rep_src.issues)


@pytest.mark.parametrize(
    ("reviewer", "source"),
    [
        ("张工", "查 ESP32-S3 Datasheet v2.2 Figure 7-1 人工量取（第 77 页）"),
        ("Engineer_Li", "Measured from QFN-56 mechanical drawing Fig. 7-1 (4.0x4.0 mm)"),
        ("张工 / Wang_HW-01", "Espressif ESP32-S3 v2.2 p.77-78: EPAD 4.00 ± 0.10 mm"),
    ],
)
def test_rereview_p2_normal_zh_en_reviewer_and_source_accepted(reviewer, source):
    """复审 P2 正向测试：正常中英文签字与来源说明完全不受 Mn/Me/Cc 过滤影响。"""
    pkg = make_qfn56(epad_x=None, epad_y=None)
    chip = make_chip(pkg)
    adj = AdjudicationItem(
        pin_or_field="EPAD_DIMS", epad_x=4.0, epad_y=4.0,
        reviewer=reviewer, source=source,
    )
    rep = cross_check(chip, footprint=solve_footprint(pkg), adjudications=[adj])
    assert rep.passed and rep.exit_code == 0
    issue = next(i for i in rep.issues if i.code == "V4_EPAD_DIMS_MISSING")
    assert issue.severity == "INFO" and reviewer in (issue.detail or "") and source in (issue.detail or "")
