"""几何中间表示（Phase 1 数据契约）。

单位约定（与 PROJECT_STATE 3.2 终审裁决一致）：
- PCB / 封装域几何一律 **毫米（mm）**，字段名以 ``_mm`` 结尾；落盘 `.epcb2` 时由 Phase 3
  发射器统一转 mil（``1 mm = 1000 / 25.4 mil``）。
- 符号域坐标使用嘉立创画布单位（``1 canvas unit = 10 mil``），字段名以 ``_canvas`` 结尾。
- 所有 BaseModel 均为 ``extra="forbid"``：未知字段一律拒绝，防止上游拼错字段名。
- 校验哲学（Phase 1 强模型裁决）：模型只做**纯局部物理校验**（尺寸正负、孔环 > 孔径等）；
  跨图元/跨模型的不变量（如焊盘总数、引脚分配一致性）交给 Phase 2 `verifier`，
  保证埋雷反例可被构造为数据、由校验器产出问题报告而非解析期崩溃。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# 嘉立创塞孔工艺模式（方案 4.3 / PROJECT_STATE 3.1 第 6 条）
ViaInPadMode = Literal["resin_plugged_6l", "web_placed_or_tented_2l4l", "none"]
BoardLayers = Literal[2, 4, 6]

PolylineLayer = Literal["TOP_SILK", "COURTYARD", "ASSEMBLY", "OUTLINE", "DOCUMENT"]
SymbolSide = Literal["LEFT", "RIGHT", "TOP", "BOTTOM"]


class PinsealModel(BaseModel):
    """全项目模型基类：统一 ``extra="forbid"``（未知字段一律拒绝）与
    ``allow_inf_nan=False``（NaN/Inf 浮点一律拒绝，防 JSON 往返产生非法数值）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class PadGeom(PinsealModel):
    """单个焊盘几何（毫米，封装局部坐标系，原点 = 封装中心，Y-up）。"""

    number: str = Field(description="焊盘编号，如 \"1\"、\"17\"、\"EP\"、BGA \"A1\"")
    center_x_mm: float = Field(description="焊盘中心 X（mm，有符号，封装局部坐标系）")
    center_y_mm: float = Field(description="焊盘中心 Y（mm，有符号，封装局部坐标系）")
    width_mm: float = Field(gt=0, description="焊盘宽（mm，X 方向）")
    height_mm: float = Field(gt=0, description="焊盘高（mm，Y 方向）")
    shape: Literal["RECT", "OVAL", "ELLIPSE", "POLYGON"] = "RECT"
    radius_mm: float = Field(default=0.0, ge=0, description="RECT 圆角半径（mm，0=直角）")
    rotation_deg: float = Field(default=0.0, description="旋转角（度，逆时针为正）")
    layer: Literal["TOP", "BOTTOM"] = "TOP"
    net: str | None = Field(default=None, description="所属网络名；无网络为 None")
    is_exposed_pad: bool = Field(
        default=False,
        description="是否散热焊盘（EPAD）；Phase 3 发射器据此落负助焊扩展 + Layer 7 分块钢网")


class PolylineGeom(PinsealModel):
    """折线 / 多边形轮廓（丝印、Courtyard、板框、装配层图形，毫米）。"""

    layer: PolylineLayer
    width_mm: float = Field(gt=0, description="线宽（mm）")
    points_mm: list[tuple[float, float]] = Field(
        description="顶点序列（mm，封装局部坐标系）；closed=True 时自动闭合")
    closed: bool = Field(default=True, description="是否闭合多边形（False = 开放折线）")


class StencilAperture(PinsealModel):
    """钢网开窗（IPC-7525 分块窗口的单个矩形，毫米，封装局部坐标系）。

    ``area_ratio`` / ``aspect_ratio`` 由 Phase 2 ``stencil_thermal.py`` 按
    面积比 >= 0.66、宽高比 >= 1.50 的双重验收公式回填（任一不达标即 ERROR 熔断）。
    """

    center_x_mm: float = Field(description="开窗中心 X（mm，有符号）")
    center_y_mm: float = Field(description="开窗中心 Y（mm，有符号）")
    width_mm: float = Field(gt=0, description="开窗宽（mm，X 方向）")
    height_mm: float = Field(gt=0, description="开窗高（mm，Y 方向）")
    rotation_deg: float = Field(default=0.0, description="旋转角（度）")
    area_mm2: float | None = Field(default=None, description="开窗面积（mm²，Phase 2 回填）")
    area_ratio: float | None = Field(
        default=None, description="面积比 a·b / (2(a+b)T)，IPC-7525 要求 >= 0.66")
    aspect_ratio: float | None = Field(
        default=None, description="宽高比 min(a,b)/T，IPC-7525 要求 >= 1.50")


class ThermalViaGeom(PinsealModel):
    """散热过孔（毫米，封装局部坐标系）。"""

    center_x_mm: float = Field(description="孔中心 X（mm，有符号）")
    center_y_mm: float = Field(description="孔中心 Y（mm，有符号）")
    drill_mm: float = Field(gt=0, description="钻孔直径（mm；嘉立创推荐 ≥0.30 避开小孔费）")
    pad_mm: float = Field(gt=0, description="孔环外径（mm；推荐 ≥ drill_mm + 0.15）")
    net: str | None = Field(default=None, description="所属网络（通常与散热盘同网）")

    @model_validator(mode="after")
    def _check_annular(self) -> ThermalViaGeom:
        if self.pad_mm <= self.drill_mm:
            raise ValueError(
                f"pad_mm({self.pad_mm}) 必须严格 > drill_mm({self.drill_mm})")
        return self


# 方案 3.2 蓝图中的历史命名别名（保留兼容）
ThermalVia = ThermalViaGeom


class FootprintGeom(PinsealModel):
    """封装几何聚合（Phase 2 IPC 求解器的输出契约，Phase 3 发射器的输入契约）。

    塞孔工艺字段（方案 4.3）：
    - ``board_layers=6`` 时 ``via_in_pad_mode="resin_plugged_6l"``（嘉立创免费盘中孔）；
    - 2/4 层板必须用 ``"web_placed_or_tented_2l4l"``（过孔排在钢网筋位 + 背面绿油盖孔）
      或 ``"none"``（不打盘中孔）。

    IPC 计算单（``calc_trace``）：Phase 2 记录 Z_max / G_min / X_max / C_L / C_S / C_W /
    F / P 等中间量（键如 ``"Z_max_mm"``），供 Phase 5 HTML 审查报告展示计算过程。
    """

    package_name: str = Field(description="封装名，如 \"QFN-16_3x3mm_P0.5mm\"")
    pads: list[PadGeom] = Field(default_factory=list, description="全部焊盘（含 EPAD）")
    stencil_apertures: list[StencilAperture] = Field(
        default_factory=list, description="Layer 7 分块钢网开窗（IPC-7525 windowpane）")
    thermal_vias: list[ThermalViaGeom] = Field(
        default_factory=list, description="散热过孔阵列")
    courtyard_x_mm: float = Field(gt=0, description="Courtyard 半宽 X（mm）")
    courtyard_y_mm: float = Field(gt=0, description="Courtyard 半宽 Y（mm）")
    silkscreen: list[PolylineGeom] = Field(
        default_factory=list, description="丝印图形（Layer 3 等价物，几何层 TOP_SILK）")
    courtyard: PolylineGeom | None = Field(
        default=None, description="Courtyard 轮廓折线（几何层 COURTYARD；外扩尺寸仍见 *_x/_y_mm）")
    pin1_marker_mm: tuple[float, float] | None = Field(
        default=None, description="Pin 1 标识圆心（mm，封装局部坐标系）")
    calc_trace: dict[str, float | str] = Field(
        default_factory=dict,
        description="IPC-7351B/7525 计算过程留痕，键如 \"Z_max_mm\"/\"G_min_mm\"/"
                    "\"X_max_mm\"/\"C_L_mm\"/\"C_S_mm\"/\"C_W_mm\"/\"F_mm\"/\"P_mm\"")
    stencil_summary: dict[str, float | int | str] = Field(
        default_factory=dict,
        description="钢网汇总（如 coverage_actual、Nx、Ny、aspect_ratio_min、area_ratio_min）")
    board_layers: BoardLayers = Field(default=4, description="板层 architecture（2/4/6）")
    via_in_pad_mode: ViaInPadMode = Field(
        default="web_placed_or_tented_2l4l",
        description="盘中孔工艺模式；2/4 层默认筋位+盖孔（安全兜底）")


class SymbolPinGeom(PinsealModel):
    """符号内单个引脚的几何落位（符号域：1 canvas unit = 10 mil，Y-up）。"""

    number: str = Field(description="引脚编号（对应 PinSpec.number）")
    name: str = Field(description="引脚名（对应 PinSpec.name）")
    electrical_type: str = Field(description="电气类型（ElectricalType 字符串取值）")
    side: SymbolSide = Field(description="落在符号外框的哪一边（逆时针编号起点=左侧）")
    x_canvas: float = Field(description="引脚位置 X（画布单位，有符号）")
    y_canvas: float = Field(description="引脚位置 Y（画布单位，有符号）")
    length_canvas: float = Field(gt=0, description="引脚长度（画布单位，>0）")
    rotation_deg: float = Field(default=0.0, description="旋转角（度；0/90/180/270）")


class SymbolUnitGeom(PinsealModel):
    """符号多 Unit 拆分的几何与分组（符号域：1 canvas unit = 10 mil，Y-up）。

    ``pin_numbers`` 为只读派生属性（= ``[p.number for p in pins]``），保持与 Phase 1
    早版 API 的兼容；Phase 2 ``symbol_partition.py`` 必须保证
    ``sum(len(u.pins) for u in symbol.units) == len(pin_table.pins)``（由 verifier 复核）。
    """

    unit_name: str = Field(description="Unit 名称，如 \"POWER\"、\"PORTA\"、\"ANALOG\"")
    unit_number: int = Field(ge=1, description="Unit 序号（从 1 开始）")
    pins: list[SymbolPinGeom] = Field(
        default_factory=list, description="归入本 Unit 的引脚（含完整坐标）")
    origin_x_canvas: float = Field(default=0.0, description="Unit 摆放原点 X（画布单位）")
    origin_y_canvas: float = Field(default=0.0, description="Unit 摆放原点 Y（画布单位）")
    width_canvas: float = Field(gt=0, description="Unit 外框宽（画布单位）")
    height_canvas: float = Field(gt=0, description="Unit 外框高（画布单位）")

    @property
    def pin_numbers(self) -> list[str]:
        """本 Unit 引脚编号列表（只读派生，兼容 Phase 1 早版 API）。"""
        return [p.number for p in self.pins]


class SymbolGeom(PinsealModel):
    """完整符号几何（多 Unit 聚合；Phase 2 ``symbol_partition.py`` 的输出契约）。"""

    part_number: str = Field(description="所属芯片型号（对应 ChipSpecIR.part_number）")
    units: list[SymbolUnitGeom] = Field(description="全部 Unit（含每个引脚的落位坐标）")

    @property
    def total_pins(self) -> int:
        """全部 Unit 引脚数之和（Phase 2 需满足 == len(pin_table.pins)，由 verifier 复核）。"""
        return sum(len(u.pins) for u in self.units)
