"""Phase 2 测试共享夹具：真实封装手算真值（STM32G431 LQFP-48 / ESP32-S3 QFN-56）。"""

from __future__ import annotations

from pathlib import Path

from pinseal.models import (
    ChipSpecIR,
    DimensionRange,
    FootprintGeom,
    PackageDimsIR,
    PinSpec,
    PinTableIR,
    StencilAperture,
)
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.solvers.stencil_thermal import solve_stencil

# 手算真值（B 档，F=0.10 / P=0.05）：
# LQFP-48  gull-wing B: Z=9.515331 G=6.193769 X=0.28  pad_len=1.660781 span=7.854550 gap=0.22
# QFN-56   no-lead  B:  Z=7.729130 G=6.084669 X=0.22  pad_len=0.822230 span=6.906900 gap=0.18
# 4x4 EPAD 3x3 钢网:    a=1.032796  coverage=0.60  aspect=8.6066  area_ratio=2.1516  web=±0.641398


def dim(min_mm: float, nom_mm: float, max_mm: float) -> DimensionRange:
    return DimensionRange(min_mm=min_mm, nom_mm=nom_mm, max_mm=max_mm)


def make_pin(number: str, name: str, **overrides) -> PinSpec:
    base = {
        "number": number, "name": name, "alt_functions": [],
        "electrical_type": "BIDIR", "bank": "PORTA", "evidence_page": 12,
    }
    base.update(overrides)
    return PinSpec(**base)


def make_lqfp48(**overrides) -> PackageDimsIR:
    """STM32G431CBT6 (LQFP-48, 7x7mm, 0.5mm pitch)。"""
    base = {
        "package_name": "LQFP-48_7x7mm_P0.5mm", "family": "LQFP",
        "pin_count": 48, "has_exposed_pad": False, "pitch_mm": 0.5,
        "body_x": dim(6.9, 7.0, 7.1), "body_y": dim(6.9, 7.0, 7.1),
        "span_x": dim(8.4, 8.6, 8.8), "span_y": dim(8.4, 8.6, 8.8),
        "lead_width": dim(0.17, 0.22, 0.27), "lead_length": dim(0.45, 0.6, 0.75),
        "pins_per_side": (12, 12, 12, 12), "evidence_page": 38,
    }
    base.update(overrides)
    return PackageDimsIR(**base)


def make_qfn56(**overrides) -> PackageDimsIR:
    """ESP32-S3 (QFN-56, 7x7mm, 0.4mm pitch, 4x4mm EPAD)。"""
    base = {
        "package_name": "QFN-56_7x7mm_P0.4mm", "family": "QFN",
        "pin_count": 56, "has_exposed_pad": True, "epad_pin_number": "57",
        "pitch_mm": 0.4,
        "body_x": dim(6.9, 7.0, 7.1), "body_y": dim(6.9, 7.0, 7.1),
        "span_x": dim(6.9, 7.0, 7.1), "span_y": dim(6.9, 7.0, 7.1),
        "lead_width": dim(0.15, 0.2, 0.25), "lead_length": dim(0.3, 0.35, 0.4),
        "epad_x": dim(3.9, 4.0, 4.1), "epad_y": dim(3.9, 4.0, 4.1),
        "pins_per_side": (14, 14, 14, 14), "evidence_page": 35,
    }
    base.update(overrides)
    return PackageDimsIR(**base)


def make_pins(count: int, power_first: bool = True) -> list[PinSpec]:
    pins: list[PinSpec] = []
    for i in range(1, count + 1):
        if i == 1 and power_first:
            pins.append(make_pin("1", "VBAT", electrical_type="POWER_IN", bank="POWER"))
            continue
        pins.append(make_pin(str(i), f"P{i}", bank=f"PORT{(i - 2) // 12}"))
    return pins


def make_chip(package: PackageDimsIR, pins: list[PinSpec] | None = None) -> ChipSpecIR:
    table_pins = pins if pins is not None else make_pins(package.pin_count)
    # 带 EPAD 的封装：补第 N+1 脚（如 QFN-56 → "57"），总脚数 = 外围 + 1
    if package.has_exposed_pad and package.epad_pin_number and \
            package.epad_pin_number not in {p.number for p in table_pins}:
        table_pins = [*table_pins, make_pin(
            package.epad_pin_number, "EPAD_GND", electrical_type="GND", bank="POWER")]
    return ChipSpecIR(
        part_number="STM32G431CBT6" if package.family == "LQFP" else "ESP32-S3",
        package=package,
        pin_table=PinTableIR(pin_count_total=package.pin_count + (1 if package.has_exposed_pad else 0),
                             pins=table_pins),
    )


def make_footprint_with_stencil(package: PackageDimsIR,
                                stencil_pad_mm: tuple[float, float] | None = None,
                                ) -> FootprintGeom:
    """解出封装几何；stencil_pad_mm 给定时为 EPAD 挂 3x3 钢网（带完整指标）。"""
    footprint = solve_footprint(package)
    if stencil_pad_mm is None:
        return footprint
    if package.epad_x is None or package.epad_y is None:
        raise ValueError("该封装没有 EPAD，无法挂钢网")
    stencil = solve_stencil(stencil_pad_mm[0], stencil_pad_mm[1])
    footprint.stencil_apertures = stencil.apertures
    footprint.stencil_summary = stencil.summary
    return footprint


def write_truth_json(path: Path, names: dict[str, str]) -> Path:
    """写一份轻量 JSON 真值表（number -> name 映射）。"""
    rows = ",".join(
        f'{{"number":"{number}","name":"{name}","alt_functions":[]}}'
        for number, name in names.items())
    path.write_text('{"part_number": "STM32G431CBT6", "pins": [' + rows + ']}',
                    encoding="utf-8", newline="\n")
    return path


def make_bad_stencil_aperture() -> StencilAperture:
    return StencilAperture(center_x_mm=0, center_y_mm=0, width_mm=1.0,
                           height_mm=1.0, area_mm2=1.0, area_ratio=0.50,
                           aspect_ratio=8.0)
