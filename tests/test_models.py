"""Phase 1 验收测试：数据契约（ir / geometry / verification）。

覆盖强模型门禁清单：JSON 往返、JSON Schema 导出、非法公差拦截、extra="forbid"、
pins_per_side 之和校验、EPAD 一致性、evidence_page 溯源、三级熔断状态一致性。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from pinseal.models import (
    AdjudicationItem,
    CheckIssue,
    ChipSpecIR,
    DecouplingRule,
    DesignRulesIR,
    DimensionRange,
    FootprintGeom,
    KeepoutRule,
    PackageDimsIR,
    PadGeom,
    PinSpec,
    PinTableIR,
    PolylineGeom,
    PowerTrackRule,
    StencilAperture,
    StrappingRule,
    SymbolGeom,
    SymbolPinGeom,
    SymbolUnitGeom,
    ThermalVia,
    ThermalViaGeom,
    ThermalViaRule,
    VerificationReport,
)

# ---------------------------------------------------------------- fixtures


def dim(min_mm: float, nom_mm: float, max_mm: float) -> DimensionRange:
    return DimensionRange(min_mm=min_mm, nom_mm=nom_mm, max_mm=max_mm)


def qfn_package(**overrides) -> PackageDimsIR:
    base = {
        "package_name": "QFN-16_3x3mm_P0.5mm",
        "family": "QFN",
        "pin_count": 16,
        "has_exposed_pad": True,
        "pitch_mm": 0.5,
        "body_x": dim(2.9, 3.0, 3.1),
        "body_y": dim(2.9, 3.0, 3.1),
        "span_x": dim(2.9, 3.0, 3.1),
        "span_y": dim(2.9, 3.0, 3.1),
        "lead_width": dim(0.22, 0.25, 0.28),
        "lead_length": dim(0.35, 0.4, 0.45),
        "epad_x": dim(1.15, 1.2, 1.25),
        "epad_y": dim(1.15, 1.2, 1.25),
        "pins_per_side": (4, 4, 4, 4),
        "evidence_page": 23,
    }
    base.update(overrides)
    return PackageDimsIR(**base)


def lqfp_package(**overrides) -> PackageDimsIR:
    base = {
        "package_name": "LQFP-48_7x7mm_P0.5mm",
        "family": "LQFP",
        "pin_count": 48,
        "has_exposed_pad": False,
        "pitch_mm": 0.5,
        "body_x": dim(6.9, 7.0, 7.1),
        "body_y": dim(6.9, 7.0, 7.1),
        "span_x": dim(8.4, 8.6, 8.8),
        "span_y": dim(8.4, 8.6, 8.8),
        "lead_width": dim(0.17, 0.22, 0.27),
        "lead_length": dim(0.45, 0.6, 0.75),
        "pins_per_side": (12, 12, 12, 12),
        "evidence_page": 38,
    }
    base.update(overrides)
    return PackageDimsIR(**base)


def pin(number: str, name: str, **overrides) -> PinSpec:
    base = {
        "number": number,
        "name": name,
        "alt_functions": [],
        "electrical_type": "BIDIR",
        "bank": "PORTA",
        "evidence_page": 12,
    }
    base.update(overrides)
    return PinSpec(**base)


# ---------------------------------------------------------------- DimensionRange

def test_dimension_range_valid_and_tolerance():
    d = dim(2.9, 3.0, 3.1)
    assert d.tolerance_mm == pytest.approx(0.2)


def test_dimension_range_min_gt_max_rejected():
    with pytest.raises(ValidationError):
        dim(3.2, 3.0, 3.1)


def test_dimension_range_negative_rejected():
    with pytest.raises(ValidationError):
        dim(-0.1, 3.0, 3.1)


def test_dimension_range_nom_out_of_order_rejected():
    # nom 不在 [min, max] 区间同样非法
    with pytest.raises(ValidationError):
        dim(2.9, 3.5, 3.1)


def test_dimension_range_extra_field_forbidden():
    with pytest.raises(ValidationError):
        DimensionRange(min_mm=0, nom_mm=1, max_mm=2, unit="mm")


# ---------------------------------------------------------------- PinSpec

def test_pin_spec_valid_and_defaults():
    p = pin("1", "PA0")
    assert p.evidence_page == 12
    assert p.confidence == 1.0
    assert p.voltage_domain is None
    assert p.alt_functions == []


@pytest.mark.parametrize("bad_page", [0, -3])
def test_pin_spec_evidence_page_must_be_positive(bad_page: int):
    with pytest.raises(ValidationError):
        pin("1", "PA0", evidence_page=bad_page)


def test_pin_spec_missing_evidence_page_rejected():
    with pytest.raises(ValidationError):
        PinSpec(number="1", name="PA0", electrical_type="BIDIR", bank="PORTA")


def test_pin_spec_confidence_out_of_range_rejected():
    with pytest.raises(ValidationError):
        pin("1", "PA0", confidence=1.5)


def test_pin_spec_unknown_electrical_type_rejected():
    with pytest.raises(ValidationError):
        pin("1", "PA0", electrical_type="GPIO")


# ---------------------------------------------------------------- PackageDimsIR

def test_package_dims_qfn_epad_pin_number_defaults():
    pkg = qfn_package()
    assert pkg.epad_pin_number == "17"  # str(pin_count + 1)
    assert pkg.density_level == "B"


def test_package_dims_pins_per_side_sum_mismatch_rejected():
    with pytest.raises(ValidationError, match="pins_per_side"):
        qfn_package(pins_per_side=(4, 4, 4, 3))


def test_package_dims_pins_per_side_sum_ok():
    pkg = lqfp_package()
    assert sum(pkg.pins_per_side) == pkg.pin_count == 48


def test_package_dims_epad_missing_dims_allowed_for_l2():
    """阶段一 B 方案：has_exposed_pad=True 允许 epad_x / epad_y 为 None（交由 cross_check 触发 L2）。"""
    pkg = qfn_package(epad_x=None, epad_y=None)
    assert pkg.has_exposed_pad is True
    assert pkg.epad_x is None and pkg.epad_y is None
    assert pkg.epad_pin_number == "17"
    restored = PackageDimsIR.model_validate_json(pkg.model_dump_json())
    assert restored == pkg

    pkg_half = qfn_package(epad_x=None)
    assert pkg_half.has_exposed_pad is True and pkg_half.epad_x is None and pkg_half.epad_y is not None


def test_package_dims_no_epad_but_dims_rejected():
    with pytest.raises(ValidationError):
        qfn_package(has_exposed_pad=False)  # 仍带着 epad_x/epad_y/epad 号派生
    with pytest.raises(ValidationError):
        qfn_package(has_exposed_pad=False, epad_x=None, epad_y=None,
                    epad_pin_number="17")


def test_package_dims_roundtrip():
    pkg = qfn_package()
    restored = PackageDimsIR.model_validate_json(pkg.model_dump_json())
    assert restored == pkg


def test_package_dims_extra_field_forbidden():
    with pytest.raises(ValidationError):
        qfn_package(pitch=0.5)  # 拼错字段名（无单位后缀）应被拒绝


# ---------------------------------------------------------------- PinTableIR / ChipSpecIR

def test_pin_table_allows_fault_injection_for_verifier():
    """架构裁决：缺脚/重脚 IR 必须能合法构造，Phase 2 熔断器据此产出 V1/V2 + exit_code=2。"""
    missing = PinTableIR(pin_count_total=17,
                         pins=[pin(str(i), f"P{i}") for i in range(1, 17)])
    assert missing.count_delta == -1
    assert missing.duplicate_numbers == []

    dup = PinTableIR(pin_count_total=3,
                     pins=[pin("1", "PA0"), pin("1", "PA1"), pin("2", "PA2")])
    assert dup.duplicate_numbers == ["1"]
    assert dup.count_delta == 0


def test_chip_spec_ir_roundtrip_with_rules():
    rules = DesignRulesIR(
        decoupling_rules=[DecouplingRule(
            target_pins=["16"], cap_value="100nF", max_distance_mm=1.5,
            evidence_page=30)],
        diff_pair_rules=[],
        power_track_rules=[],
        thermal_via_rule=ThermalViaRule(
            drill_mm=0.3, pad_mm=0.5, pitch_mm=1.0, target_net="GND",
            board_layers=6, via_in_pad_mode="resin_plugged_6l", evidence_page=31),
        keepout_rules=[KeepoutRule(
            zone_name="RF_KEEPOUT", prohibit_types=["TRACK", "VIA"],
            clearance_mm=1.0, anchor_pins=["9"], evidence_page=32)],
        strapping_rules=[StrappingRule(
            pin_number="7", pin_name="BOOT0", default_state="pull-down 10k",
            pull_resistor_ohm=10_000, evidence_page=14)],
    )
    chip = ChipSpecIR(
        part_number="STM32G431CBT6",
        functional_title="MCU 32-bit 170MHz",
        package=lqfp_package(),
        pin_table=PinTableIR(
            pin_count_total=48,
            pins=[pin(str(i), f"P{i}") for i in range(1, 49)]),
        rules=rules,
    )
    restored = ChipSpecIR.model_validate_json(chip.model_dump_json())
    assert restored == chip
    assert restored.rules.thermal_via_rule.board_layers == 6
    assert restored.rules.strapping_rules[0].pull_resistor_ohm == 10_000


def test_design_rule_evidence_page_enforced():
    with pytest.raises(ValidationError):
        DecouplingRule(target_pins=["16"], cap_value="100nF",
                       max_distance_mm=1.5, evidence_page=0)


def test_thermal_via_bad_process_mode_rejected():
    with pytest.raises(ValidationError):
        ThermalViaRule(drill_mm=0.3, pad_mm=0.5, pitch_mm=1.0, target_net="GND",
                       board_layers=4, via_in_pad_mode="tent_everything",
                       evidence_page=31)


def test_thermal_via_bad_board_layers_rejected():
    with pytest.raises(ValidationError):
        ThermalViaRule(drill_mm=0.3, pad_mm=0.5, pitch_mm=1.0, target_net="GND",
                       board_layers=8, evidence_page=31)


# ---------------------------------------------------------------- geometry

def test_footprint_geom_roundtrip_with_stencil_and_vias():
    fp = FootprintGeom(
        package_name="QFN-16_3x3mm_P0.5mm",
        pads=[PadGeom(number="1", center_x_mm=-1.75, center_y_mm=-0.75,
                      width_mm=0.8, height_mm=0.25),
              PadGeom(number="17", center_x_mm=0.0, center_y_mm=0.0,
                      width_mm=1.2, height_mm=1.2)],
        stencil_apertures=[StencilAperture(center_x_mm=-0.5, center_y_mm=0.5,
                                           width_mm=0.45, height_mm=0.45)],
        thermal_vias=[ThermalVia(center_x_mm=0.0, center_y_mm=0.0,
                                 drill_mm=0.3, pad_mm=0.5, net="GND")],
        courtyard_x_mm=2.0,
        courtyard_y_mm=2.0,
        board_layers=2,
        via_in_pad_mode="web_placed_or_tented_2l4l",
    )
    restored = FootprintGeom.model_validate_json(fp.model_dump_json())
    assert restored == fp
    assert restored.pads[0].center_x_mm < 0  # 有符号坐标


def test_symbol_unit_geom_rejects_zero_size():
    with pytest.raises(ValidationError):
        SymbolUnitGeom(unit_name="PORTA", unit_number=1,
                       width_canvas=0, height_canvas=40)


# ---------------------------------------------------------------- VerificationReport

def _report(*issues: CheckIssue) -> VerificationReport:
    return VerificationReport(subject="QFN-16_3x3mm", issues=list(issues))


def test_report_all_clear_passes_with_exit_0():
    r = _report()
    assert r.passed and not r.hard_halted and not r.needs_review
    assert r.halted is False
    assert r.exit_code == 0


def test_report_warning_only_still_passes():
    r = _report(CheckIssue(severity="WARNING", code="V5_GAP",
                           message="阻焊桥 0.12mm 处于警戒区间"))
    assert r.passed and r.exit_code == 0


def test_report_error_hard_halt_exit_2():
    r = _report(CheckIssue(severity="WARNING", code="V3", message="拼写差异"),
                CheckIssue(severity="ERROR", code="V1_PIN_COUNT",
                           message="引脚总数不符"))
    assert r.hard_halted and r.halted
    assert not r.needs_review and not r.passed
    assert r.exit_code == 2


def test_report_review_required_exit_3():
    r = _report(CheckIssue(severity="REVIEW_REQUIRED", code="V3_SPELLING",
                           message="普通 IO 引脚名拼写差异"))
    assert r.needs_review and not r.hard_halted and not r.passed
    assert r.exit_code == 3


def test_report_error_overrides_review():
    r = _report(CheckIssue(severity="REVIEW_REQUIRED", code="V3", message="拼写差异"),
                CheckIssue(severity="ERROR", code="V5", message="钢网面积比不足"))
    assert r.hard_halted and r.exit_code == 2
    assert not r.needs_review  # L1 优先，不可能同时处于 L2


def test_report_add_issue_updates_derived_state():
    r = _report()
    assert r.passed
    r.add_issue(CheckIssue(severity="REVIEW_REQUIRED", code="V3", message="拼写差异"))
    assert r.needs_review and r.exit_code == 3
    r.add_issue(CheckIssue(severity="ERROR", code="V1", message="缺脚"))
    assert r.hard_halted and r.exit_code == 2


def test_report_json_roundtrip_consistency():
    r = _report(CheckIssue(severity="ERROR", code="V1_PIN_COUNT", message="缺脚",
                           subject="17", evidence_page=12))
    restored = VerificationReport.model_validate_json(r.model_dump_json())
    assert restored == r
    assert restored.exit_code == 2
    # 派生状态不应被 JSON 往返改变
    assert restored.hard_halted == r.hard_halted
    assert restored.needs_review == r.needs_review
    assert restored.passed == r.passed


def test_report_derived_keys_not_injectable():
    """伪造 exit_code/hard_halted 输入必须被剥除：状态只由 issues 现算，不可能自相矛盾。"""
    forged = {"issues": [], "exit_code": 2, "hard_halted": True, "halted": True,
              "needs_review": True, "passed": False}
    r = VerificationReport.model_validate(forged)
    assert r.exit_code == 0 and not r.hard_halted and r.passed
    # 其它未知键依旧被 extra=forbid 拒绝
    with pytest.raises(ValidationError):
        VerificationReport.model_validate({"issues": [], "totally_unknown": 1})


def test_report_unknown_severity_rejected():
    with pytest.raises(ValidationError):
        _report(CheckIssue(severity="FATAL", code="X", message="未知级别"))


# ---------------------------------------------------------------- JSON Schema

def test_model_json_schema_export_strict():
    schema = PackageDimsIR.model_json_schema()
    assert schema["additionalProperties"] is False
    assert "pitch_mm" in schema["properties"]
    chip_schema = ChipSpecIR.model_json_schema()
    assert chip_schema["additionalProperties"] is False
    # 引用链完整：PackageDimsIR 被 $ref 引用且定义存在
    assert "PackageDimsIR" in "".join(chip_schema.get("$defs", {}).keys()) or \
        "PackageDimsIR" in chip_schema.get("title", "")


# ---------------------------------------------------------------- 二审补齐（Phase 2 契约缺口）

def test_pins_per_side_negative_rejected():
    with pytest.raises(ValidationError, match="pins_per_side"):
        lqfp_package(pins_per_side=(-2, 26, 12, 12))


def test_power_track_default_lt_min_rejected():
    with pytest.raises(ValidationError, match="default_width_mm"):
        PowerTrackRule(net_pattern="PWR", min_width_mm=0.5, default_width_mm=0.3,
                       max_current_a=2.0, evidence_page=30)


def test_power_track_default_eq_min_ok():
    rule = PowerTrackRule(net_pattern="PWR", min_width_mm=0.3, default_width_mm=0.3,
                          max_current_a=2.0, evidence_page=30)
    assert rule.default_width_mm == rule.min_width_mm


def test_thermal_via_rule_pad_leq_drill_rejected():
    with pytest.raises(ValidationError, match="pad_mm"):
        ThermalViaRule(drill_mm=0.5, pad_mm=0.5, pitch_mm=1.0, target_net="GND",
                       evidence_page=31)


def test_thermal_via_geom_pad_leq_drill_rejected():
    with pytest.raises(ValidationError, match="pad_mm"):
        ThermalViaGeom(center_x_mm=0, center_y_mm=0, drill_mm=0.4, pad_mm=0.35)


def test_thermal_via_alias_preserved():
    assert ThermalVia is ThermalViaGeom


def test_polyline_geom_roundtrip_and_defaults():
    poly = PolylineGeom(layer="TOP_SILK", width_mm=0.15,
                        points_mm=[(-1.5, 1.5), (1.5, 1.5), (1.5, -1.5)])
    assert poly.closed is True
    restored = PolylineGeom.model_validate_json(poly.model_dump_json())
    assert restored == poly


def test_polyline_geom_zero_width_rejected():
    with pytest.raises(ValidationError):
        PolylineGeom(layer="COURTYARD", width_mm=0, points_mm=[(0, 0), (1, 1)])


def test_padgeom_exposed_pad_flag_and_stencil_metrics():
    pad = PadGeom(number="17", center_x_mm=0, center_y_mm=0,
                  width_mm=1.2, height_mm=1.2, is_exposed_pad=True)
    assert pad.is_exposed_pad and pad.shape == "RECT"
    aperture = StencilAperture(center_x_mm=-0.5, center_y_mm=0.5, width_mm=0.45,
                               height_mm=0.45, area_mm2=0.2025,
                               area_ratio=0.70, aspect_ratio=3.75)
    assert aperture.area_ratio >= 0.66 and aperture.aspect_ratio >= 1.5
    bare = StencilAperture(center_x_mm=0, center_y_mm=0, width_mm=1, height_mm=1)
    assert bare.area_mm2 is None and bare.area_ratio is None


def test_footprint_geom_enriched_fields_roundtrip():
    fp = FootprintGeom(
        package_name="QFN-16_3x3mm_P0.5mm",
        pads=[PadGeom(number="17", center_x_mm=0, center_y_mm=0,
                      width_mm=1.2, height_mm=1.2, is_exposed_pad=True)],
        courtyard_x_mm=2.0, courtyard_y_mm=2.0,
        silkscreen=[PolylineGeom(layer="TOP_SILK", width_mm=0.15,
                                 points_mm=[(-1.5, 1.5), (1.5, 1.5),
                                            (1.5, -1.5), (-1.5, -1.5)])],
        courtyard=PolylineGeom(layer="COURTYARD", width_mm=0.05,
                               points_mm=[(-2.0, 2.0), (2.0, 2.0),
                                          (2.0, -2.0), (-2.0, -2.0)]),
        pin1_marker_mm=(-1.8, 1.8),
        calc_trace={"Z_max_mm": 3.62, "G_min_mm": 0.41, "X_max_mm": 0.25,
                    "C_L_mm": 0.2, "F_mm": 0.1, "P_mm": 0.05},
        stencil_summary={"Nx": 2, "Ny": 2, "coverage_actual": 0.61},
        board_layers=6, via_in_pad_mode="resin_plugged_6l",
    )
    restored = FootprintGeom.model_validate_json(fp.model_dump_json())
    assert restored == fp
    assert restored.calc_trace["Z_max_mm"] == pytest.approx(3.62)
    assert restored.stencil_summary["Nx"] == 2


def test_symbol_geom_pins_total_and_pin_numbers_property():
    unit_pins = [
        SymbolPinGeom(number="1", name="PA0", electrical_type="BIDIR",
                      side="LEFT", x_canvas=-30, y_canvas=15, length_canvas=10),
        SymbolPinGeom(number="2", name="PA1", electrical_type="BIDIR",
                      side="LEFT", x_canvas=-30, y_canvas=5, length_canvas=10),
    ]
    sym = SymbolGeom(part_number="STM32G431CBT6",
                     units=[SymbolUnitGeom(unit_name="PORTA", unit_number=1,
                                           pins=unit_pins, width_canvas=60,
                                           height_canvas=40)])
    assert sym.total_pins == 2
    assert sym.units[0].pin_numbers == ["1", "2"]


def test_symbol_pin_geom_zero_length_rejected():
    with pytest.raises(ValidationError):
        SymbolPinGeom(number="1", name="PA0", electrical_type="BIDIR",
                      side="LEFT", x_canvas=0, y_canvas=0, length_canvas=0)


def test_adjudication_item_roundtrip_and_forbid():
    item = AdjudicationItem(pin_or_field="12", chosen_value="PA11",
                            reviewer_note="VLM 读图歧义，以通道 B 表格文本为准")
    restored = AdjudicationItem.model_validate_json(item.model_dump_json())
    assert restored == item
    with pytest.raises(ValidationError):
        AdjudicationItem(pin_or_field="12", chosen_value="PA11", severity="ERROR")


def test_adjudication_item_epad_extension_roundtrip():
    """阶段二：AdjudicationItem 支持 EPAD 补填 float 与 DimensionRange + 签字与来源往返。"""
    item_float = AdjudicationItem(
        pin_or_field="EPAD_DIMS",
        epad_x=4.0,
        epad_y=4.0,
        reviewer="Alice",
        source="查 Figure 7-1 人工量取",
    )
    assert AdjudicationItem.model_validate_json(item_float.model_dump_json()) == item_float

    item_range = AdjudicationItem(
        pin_or_field="EPAD_DIMS",
        epad_x=dim(3.9, 4.0, 4.1),
        epad_y=dim(3.9, 4.0, 4.1),
        reviewer="Bob",
        source="查 ESP32-S3 Datasheet v2.2 Figure 7-1",
    )
    assert AdjudicationItem.model_validate_json(item_range.model_dump_json()) == item_range


@pytest.mark.parametrize(
    "bad_json",
    [
        '{"pin_or_field":"EPAD_DIMS","epad_x":true,"epad_y":4.0,"reviewer":"A","source":"S"}',
        '{"pin_or_field":"EPAD_DIMS","epad_x":false,"epad_y":4.0,"reviewer":"A","source":"S"}',
        '{"pin_or_field":"EPAD_DIMS","epad_x":"4.0","epad_y":4.0,"reviewer":"A","source":"S"}',
        '{"pin_or_field":"EPAD_DIMS","epad_x":4.0,"epad_y":"4.0","reviewer":"A","source":"S"}',
        '{"pin_or_field":"EPAD_DIMS","epad_x":{"min_mm":true,"nom_mm":4.0,"max_mm":4.1},"epad_y":4.0,"reviewer":"A","source":"S"}',
        '{"pin_or_field":"EPAD_DIMS","epad_x":{"min_mm":"3.9","nom_mm":4.0,"max_mm":4.1},"epad_y":4.0,"reviewer":"A","source":"S"}',
    ],
)
def test_strict_numeric_rejects_bool_and_string_numbers_at_parse_time(bad_json):
    """P1#1：epad_x/y 与 DimensionRange 严格数值类型，解析期拒绝 JSON bool 与字符串数字。"""
    with pytest.raises(ValidationError):
        AdjudicationItem.model_validate_json(bad_json)
    with pytest.raises(ValidationError):
        DimensionRange.model_validate_json('{"min_mm":true,"nom_mm":4.0,"max_mm":4.1}')
    with pytest.raises(ValidationError):
        DimensionRange.model_validate_json('{"min_mm":"3.9","nom_mm":"4.0","max_mm":"4.1"}')


def test_check_issue_category_and_suggestion_defaults():
    plain = CheckIssue(severity="REVIEW_REQUIRED", code="V3_SPELLING", message="拼写差异")
    assert plain.category == "" and plain.suggestion is None
    rich = CheckIssue(severity="REVIEW_REQUIRED", code="V3", message="拼写差异",
                      category="pin_table", suggestion="以通道 B 表格文本为准")
    assert rich.category == "pin_table" and rich.suggestion is not None
