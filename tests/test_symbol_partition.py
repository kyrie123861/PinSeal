"""Phase 2 验收测试：符号多 Unit 拆分守恒与 10 画布单位网格布局。"""

from __future__ import annotations

import pytest
from conftest import make_chip, make_lqfp48, make_pin, make_qfn56

from pinseal.solvers.symbol_partition import build_symbol_layout


def test_conservation_full_lqfp48():
    chip = make_chip(make_lqfp48())
    symbol = build_symbol_layout(chip.pin_table, part_number=chip.part_number)
    assert symbol.total_pins == len(chip.pin_table.pins) == 48
    assert {p.number for p in chip.pin_table.pins} == {
        pin.number for unit in symbol.units for pin in unit.pins}


def test_conservation_qfn56_with_epad():
    chip = make_chip(make_qfn56())
    symbol = build_symbol_layout(chip.pin_table, part_number=chip.part_number)
    assert symbol.total_pins == 57
    numbers = [pin.number for unit in symbol.units for pin in unit.pins]
    assert sorted(numbers, key=lambda s: (len(s), s)) == \
        sorted(chip.pin_table.pins and [p.number for p in chip.pin_table.pins],
               key=lambda s: (len(s), s))


def test_all_coordinates_on_10_unit_grid():
    chip = make_chip(make_lqfp48())
    symbol = build_symbol_layout(chip.pin_table)
    for unit in symbol.units:
        for pin in unit.pins:
            for v in (pin.x_canvas, pin.y_canvas, pin.length_canvas,
                      unit.origin_x_canvas, unit.origin_y_canvas,
                      unit.width_canvas, unit.height_canvas):
                assert v % 10 == 0, f"{v} 未对齐 10 单位网格"


def test_no_overlapping_pin_positions():
    chip = make_chip(make_qfn56())
    symbol = build_symbol_layout(chip.pin_table)
    seen: list[tuple[float, float]] = []
    for unit in symbol.units:
        for pin in unit.pins:
            assert (pin.x_canvas, pin.y_canvas) not in seen, \
                f"引脚 {pin.number} 坐标重叠 {(pin.x_canvas, pin.y_canvas)}"
            seen.append((pin.x_canvas, pin.y_canvas))


def test_max_pins_per_unit_enforced():
    chip = make_chip(make_lqfp48())
    symbol = build_symbol_layout(chip.pin_table, max_pins_per_unit=12)
    assert all(len(u.pins) <= 12 for u in symbol.units)
    assert symbol.total_pins == 48
    # 48 pins / 12 = 至少 4 个 Unit
    assert len(symbol.units) >= 4


def test_split_bank_unit_names_get_suffix():
    pins = [make_pin(str(i), f"P{i}", bank="PORTA") for i in range(1, 25)]
    chip = make_chip(make_lqfp48(), pins=pins)
    symbol = build_symbol_layout(chip.pin_table, max_pins_per_unit=10)
    names = [u.unit_name for u in symbol.units]
    assert all(n.startswith("PORTA") for n in names)
    assert "PORTA_1" in names and "PORTA_3" in names


def test_single_unit_small_chip():
    pins = [make_pin(str(i), f"P{i}", bank="PORTA") for i in range(1, 9)]
    chip = make_chip(make_lqfp48(), pins=pins)
    symbol = build_symbol_layout(chip.pin_table)
    assert len(symbol.units) == 1
    unit = symbol.units[0]
    assert len(unit.pins) == 8
    # 单 Unit 语义排布：编号守恒（1..8 无缺失无重复，弱断言 or 兜底已移除）
    assert sorted(p.number for p in unit.pins) == [str(i) for i in range(1, 9)]
    assert symbol.total_pins == 8


def test_left_right_alternating_placement():
    pins = [make_pin(str(i), f"P{i}", bank="PORTA") for i in range(1, 7)]
    chip = make_chip(make_lqfp48(), pins=pins)
    symbol = build_symbol_layout(chip.pin_table)
    unit = symbol.units[0]
    lefts = [p for p in unit.pins if p.side == "LEFT"]
    rights = [p for p in unit.pins if p.side == "RIGHT"]
    assert [p.number for p in lefts] == ["1", "3", "5"]
    assert [p.number for p in rights] == ["2", "4", "6"]
    # 左列自上而下
    ys = [p.y_canvas for p in lefts]
    assert ys == sorted(ys, reverse=True)


def test_bank_order_preserved_when_multi_unit():
    """超过 max_pins_per_unit 时按 bank 拆分，且 POWER/SYSTEM 优先 Unit 1。"""
    pins = [make_pin("1", "PA0", bank="PORTA"),
            make_pin("2", "PB0", bank="PORTB"),
            make_pin("3", "VDD", electrical_type="POWER_IN", bank="POWER"),
            make_pin("4", "PA1", bank="PORTA"),
            make_pin("5", "PC0", bank="PORTC")]
    chip = make_chip(make_lqfp48(), pins=pins)
    symbol = build_symbol_layout(chip.pin_table, max_pins_per_unit=4)
    names = [u.unit_name for u in symbol.units]
    assert names == ["POWER", "PORTA", "PORTB", "PORTC"]


def test_small_chip_stays_single_unit_with_semantic_sides():
    """引脚数 <= max_pins_per_unit（如 24 脚 PMIC）保持单 Unit，并按电气语义分列。"""
    pins = [
        make_pin("1", "VIN", electrical_type="POWER_IN", bank="POWER"),
        make_pin("2", "EN", electrical_type="INPUT", bank="CTRL"),
        make_pin("3", "SW", electrical_type="OUTPUT", bank="POWER"),
        make_pin("4", "GND", electrical_type="GND", bank="POWER"),
    ]
    chip = make_chip(make_lqfp48(), pins=pins)
    symbol = build_symbol_layout(chip.pin_table, part_number="BQ25895",
                                 max_pins_per_unit=36)
    assert len(symbol.units) == 1
    unit = symbol.units[0]
    left_nums = [p.number for p in unit.pins if p.side == "LEFT"]
    right_nums = [p.number for p in unit.pins if p.side == "RIGHT"]
    assert left_nums == ["1", "2"]   # POWER_IN 置顶 + INPUT
    assert right_nums == ["3", "4"]  # OUTPUT + GND 置底


def test_invalid_max_pins_per_unit_rejected():
    chip = make_chip(make_lqfp48())
    with pytest.raises(ValueError):
        build_symbol_layout(chip.pin_table, max_pins_per_unit=1)


@pytest.mark.parametrize("pin_count", [100, 144])
def test_hundred_and_144_pin_multi_unit_partition_and_non_overlap(pin_count: int):
    """四审 #9：100 脚与 144 脚百脚级芯片语义多 Unit 拆分、100% 守恒、10-mil 网格与零重叠回归。"""
    from pinseal.models import PinTableIR

    pins = []
    # 电源/地/系统 + 多个 GPIO Bank（每 Bank 16 脚）
    for i in range(1, pin_count + 1):
        if i <= 12:
            etype = "POWER_IN" if i % 2 == 1 else "GND"
            bank = "POWER"
            name = f"VDD_{i}" if etype == "POWER_IN" else f"VSS_{i}"
        elif i <= 20:
            etype = "CLOCK" if i % 2 == 0 else "BOOT_STRAP"
            bank = "SYSTEM"
            name = f"SYS_{i}"
        else:
            port_idx = (i - 21) // 16
            bank = f"PORT{chr(ord('A') + port_idx)}"
            etype = "BIDIR"
            name = f"P{chr(ord('A') + port_idx)}{(i - 21) % 16}"
        pins.append(make_pin(str(i), name, electrical_type=etype, bank=bank))

    table = PinTableIR(pin_count_total=pin_count, pins=pins)
    symbol = build_symbol_layout(table, part_number=f"MCU_{pin_count}PIN", max_pins_per_unit=36)

    assert symbol.total_pins == pin_count
    assert len(symbol.units) >= 4
    assert symbol.units[0].unit_name == "POWER"
    assert all(len(u.pins) <= 36 for u in symbol.units)

    # 引脚 100% 守恒且零坐标重叠、全部对齐 10 画布单位网格
    seen_nums: set[str] = set()
    seen_coords: set[tuple[float, float]] = set()
    for unit in symbol.units:
        assert unit.origin_x_canvas % 10 == 0 and unit.origin_y_canvas % 10 == 0
        assert unit.width_canvas % 10 == 0 and unit.height_canvas % 10 == 0
        for pin in unit.pins:
            assert pin.number not in seen_nums
            seen_nums.add(pin.number)
            coord = (pin.x_canvas, pin.y_canvas)
            assert coord not in seen_coords, f"百脚符号引脚坐标重叠: {coord}"
            seen_coords.add(coord)
            assert pin.x_canvas % 10 == 0 and pin.y_canvas % 10 == 0
    assert seen_nums == {str(i) for i in range(1, pin_count + 1)}

    # 相邻 Unit 外框水平间隔严格无重叠
    for prev, nxt in zip(symbol.units, symbol.units[1:], strict=False):
        prev_right = prev.origin_x_canvas + prev.width_canvas / 2
        nxt_left = nxt.origin_x_canvas - nxt.width_canvas / 2
        assert nxt_left > prev_right, f"Unit 外框重叠: {prev.unit_name} vs {nxt.unit_name}"
