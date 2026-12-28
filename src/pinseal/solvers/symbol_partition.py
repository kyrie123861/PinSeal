"""符号多 Unit 自动拆分与 10-mil 网格布局（100% 确定性，零 LLM）。方案 §3.1 Stage 4。

策略（对齐方案 Phase 2 第 3 条）：
- 当引脚数 ≤ ``max_pins_per_unit``（默认 36）时：保持**单 Unit**，按电气语义分列排布
  （左侧：``POWER_IN/POWER_OUT`` 置顶 + ``CLOCK/BOOT_STRAP/INPUT``；
   右侧：``OUTPUT/BIDIR/ANALOG/PASSIVE/NC`` + ``GND`` 置底；若全为同侧类型则左右均衡排布）；
- 当引脚数 > ``max_pins_per_unit``（如 48/56/64/100 脚）时：按 ``PinSpec.bank`` 拆分为
  多个语义 Unit（``POWER/SYSTEM`` 优先排在 Unit 1，其余按首次出现顺序）；超限的 bank 按序
  切块并追加 ``_k`` 后缀；
- 全部坐标严格对齐 10 画布单位网格（1 canvas unit = 10 mil，Y-up），零重叠、100% 守恒。
"""

from __future__ import annotations

from pinseal.models import (
    PinSpec,
    PinTableIR,
    SymbolGeom,
    SymbolPinGeom,
    SymbolUnitGeom,
)

PIN_PITCH_CANVAS = 20      # 引脚垂直间距（画布单位）
UNIT_WIDTH_CANVAS = 60     # Unit 外框宽
UNIT_GAP_CANVAS = 100      # 相邻 Unit 水平间距
PIN_X_OFFSET_CANVAS = 30   # 引脚连接点相对 Unit 中心的 |X|
PIN_LENGTH_CANVAS = 10     # 引脚长度
UNIT_MIN_HEIGHT_CANVAS = 20

_LEFT_TYPES = frozenset({"POWER_IN", "POWER_OUT", "CLOCK", "BOOT_STRAP", "INPUT"})
_POWER_BANKS = frozenset({"POWER", "PWR", "SYSTEM", "SYS"})


def _grid(v: float) -> float:
    """对齐 10 画布单位网格。"""
    return round(v / 10) * 10


def _group_by_bank(pins: list[PinSpec]) -> list[tuple[str, list[PinSpec]]]:
    """按 bank 分组：POWER/SYSTEM 优先置前，其余保持首次出现顺序。"""
    order: list[str] = []
    grouped: dict[str, list[PinSpec]] = {}
    for p in pins:
        bank = p.bank or "UNIT"
        if bank not in grouped:
            grouped[bank] = []
            order.append(bank)
        grouped[bank].append(p)
    prioritized = [b for b in order if b.upper() in _POWER_BANKS] + [
        b for b in order if b.upper() not in _POWER_BANKS
    ]
    return [(bank, grouped[bank]) for bank in prioritized]


def _semantic_split(pins: list[PinSpec]) -> tuple[list[PinSpec], list[PinSpec]]:
    """按电气语义划分左右列：电源+输入/时钟/启动在左，输出/双工/模拟+地(置底)在右。

    若全部引脚落在同一侧（如纯 BIDIR 组），自动左右交替均衡排布以保持外框紧凑。
    """
    left_pwr = [p for p in pins if p.electrical_type in ("POWER_IN", "POWER_OUT")]
    left_in = [p for p in pins if p.electrical_type in ("CLOCK", "BOOT_STRAP", "INPUT")]
    right_io = [
        p for p in pins
        if p.electrical_type not in _LEFT_TYPES and p.electrical_type != "GND"
    ]
    right_gnd = [p for p in pins if p.electrical_type == "GND"]

    lefts = left_pwr + left_in
    rights = right_io + right_gnd
    if (not lefts or not rights) and len(pins) > 1:
        # 全部同侧时按交替排布，避免单边过长
        return pins[0::2], pins[1::2]
    return lefts, rights


def build_symbol_layout(pin_table: PinTableIR, part_number: str = "",
                        max_pins_per_unit: int = 36) -> SymbolGeom:
    """把引脚表拆分为单 Unit（≤上限）或多 Unit（>上限）符号布局（100% 守恒 + 网格对齐）。"""
    if max_pins_per_unit < 2:
        raise ValueError("max_pins_per_unit 必须 >= 2（左右两列最少各 1 脚）")

    chunks: list[tuple[str, list[PinSpec]]] = []
    if len(pin_table.pins) <= max_pins_per_unit:
        chunks.append((part_number or "MAIN", list(pin_table.pins)))
    else:
        for bank, bank_pins in _group_by_bank(pin_table.pins):
            pieces = [bank_pins[i:i + max_pins_per_unit]
                      for i in range(0, len(bank_pins), max_pins_per_unit)]
            for k, piece in enumerate(pieces):
                name = bank if len(pieces) == 1 else f"{bank}_{k + 1}"
                chunks.append((name, piece))

    units: list[SymbolUnitGeom] = []
    origin_x = 0.0
    for idx, (unit_name, pins) in enumerate(chunks, start=1):
        lefts, rights = _semantic_split(pins)
        rows = max(len(lefts), len(rights), 1)
        height = _grid(max(rows * PIN_PITCH_CANVAS + UNIT_MIN_HEIGHT_CANVAS,
                           UNIT_MIN_HEIGHT_CANVAS))
        pin_geoms: list[SymbolPinGeom] = []
        for i, p in enumerate(lefts):
            pin_geoms.append(SymbolPinGeom(
                number=p.number, name=p.name, electrical_type=p.electrical_type,
                side="LEFT", x_canvas=_grid(origin_x - PIN_X_OFFSET_CANVAS),
                y_canvas=_grid(height - UNIT_MIN_HEIGHT_CANVAS - i * PIN_PITCH_CANVAS),
                length_canvas=PIN_LENGTH_CANVAS, rotation_deg=0))
        for j, p in enumerate(rights):
            pin_geoms.append(SymbolPinGeom(
                number=p.number, name=p.name, electrical_type=p.electrical_type,
                side="RIGHT", x_canvas=_grid(origin_x + PIN_X_OFFSET_CANVAS),
                y_canvas=_grid(height - UNIT_MIN_HEIGHT_CANVAS - j * PIN_PITCH_CANVAS),
                length_canvas=PIN_LENGTH_CANVAS, rotation_deg=180))
        units.append(SymbolUnitGeom(
            unit_name=unit_name, unit_number=idx, pins=pin_geoms,
            origin_x_canvas=_grid(origin_x), origin_y_canvas=0.0,
            width_canvas=UNIT_WIDTH_CANVAS, height_canvas=height))
        origin_x += UNIT_GAP_CANVAS

    return SymbolGeom(part_number=part_number, units=units)
