"""信息中间表示 IR（Phase 1 数据契约，严格对齐方案 §4.1）。

约定：
- 所有模型 ``extra="forbid"``（未知字段拒绝，防 LLM 提取幻觉字段）。
- 所有物理量字段显式带单位后缀（``_mm`` / ``_ohm`` / ``_a`` 等）。
- 所有提取结果强制携带溯源字段 ``evidence_page: int >= 1``（+ 引文/置信度），
  供零容错交叉验证与审查报告回链 PDF 原文。
- 单位裁决（PROJECT_STATE 3.2）：本层一律 **毫米**；`.epcb2` 盘上规则值 ``1 unit = 1 mil``，
  由 Phase 3 发射器统一换算。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    model_validator,
)

StrictNumber = StrictFloat | StrictInt

# ---------------------------------------------------------------- 基础范围

ElectricalType = Literal[
    "POWER_IN", "POWER_OUT", "GND", "INPUT", "OUTPUT", "BIDIR",
    "PASSIVE", "NC", "ANALOG", "BOOT_STRAP", "CLOCK",
]
PackageFamily = Literal["LQFP", "QFN", "SOIC", "DFN", "HTSSOP", "BGA"]
DensityLevel = Literal["A", "B", "C"]
ProhibitType = Literal["COPPER", "TRACK", "VIA", "COMPONENT"]


class DimensionRange(BaseModel):
    """三值尺寸区间（毫米）：`0 <= min_mm <= nom_mm <= max_mm`。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    min_mm: StrictNumber = Field(ge=0, description="最小值（mm）")
    nom_mm: StrictNumber = Field(description="标称值（mm）")
    max_mm: StrictNumber = Field(description="最大值（mm）")

    @model_validator(mode="after")
    def _check_order(self) -> DimensionRange:
        if not (0.0 <= self.min_mm <= self.nom_mm <= self.max_mm):
            raise ValueError(
                f"尺寸区间非法：要求 0 <= min({self.min_mm}) <= nom({self.nom_mm}) "
                f"<= max({self.max_mm})（单位 mm）"
            )
        return self

    @property
    def tolerance_mm(self) -> float:
        """总公差带宽（max - min，mm；只读派生）。"""
        return float(self.max_mm - self.min_mm)


def is_dim_missing_or_nonpositive(dim: DimensionRange | None) -> bool:
    """P1-1 统一判定：尺寸缺失（``None``）或 ``min/nom/max`` 任一 ``<= 0`` 视为无效。

    零值/半零（如 ``0/7/7.05``）与全零（``0/0/0``）一律按缺失处理：
    EPAD 类字段路由 VLM 矢量页补齐或 L2 人工补填；非 EPAD 类字段（本体/跨距/引脚）
    无人工裁决通道，一律 L1 Exit 2，绝不放行 0 尺寸算出幽灵焊盘。
    """
    if dim is None:
        return True
    return (
        float(dim.min_mm) <= 0.0
        or float(dim.nom_mm) <= 0.0
        or float(dim.max_mm) <= 0.0
    )


class PinSpec(BaseModel):
    """单引脚规格（含溯源证据）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    number: str = Field(description="引脚编号，如 \"1\"、\"48\"、\"EP\"/\"57\"、BGA \"A1\"")
    name: str = Field(description="主引脚名，如 \"PA11\"、\"VDD_1\"、\"EPAD_GND\"")
    alt_functions: list[str] = Field(
        default_factory=list, description="复用功能，如 [\"USB_DM\", \"TIM1_CH4\", \"CAN_RX\"]")
    electrical_type: ElectricalType
    bank: str = Field(description="逻辑分组，如 \"POWER\"、\"SYSTEM\"、\"PORTA\"、\"USB\"、\"RF\"")
    voltage_domain: str | None = Field(
        default=None, description="电源域，如 \"VDD_3V3\"、\"VDDA\"、\"VBUS_5V\"")
    five_volt_tolerant: bool | None = Field(default=None, description="是否 5V 容忍")
    strapping_note: str | None = Field(
        default=None, description="Strapping 说明，如 \"BOOT0: pull-down 10k for normal flash boot\"")
    evidence_page: int = Field(ge=1, description="证据页码（PDF 第几页，>=1）")
    evidence_quote: str = Field(default="", description="原文片段引用")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="提取置信度 0.0~1.0")


class PackageDimsIR(BaseModel):
    """封装机械尺寸 IR（全部毫米，出自数据手册机械图页）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    package_name: str = Field(description="如 \"LQFP-48_7x7mm_P0.5mm\"")
    family: PackageFamily
    pin_count: int = Field(ge=1, description="外围引脚数（不含 EPAD）")
    has_exposed_pad: bool = Field(default=False, description="是否有散热焊盘（EPAD）")
    epad_pin_number: str | None = Field(
        default=None, description="EPAD 引脚号；has_exposed_pad=True 时缺省自动取 str(pin_count+1)")
    pitch_mm: StrictNumber = Field(
        gt=0, description="引脚中心距 e（mm；Strict 类型拒绝 bool/字符串数字，如 true/\"0.4\"）")
    body_x: DimensionRange = Field(description="本体宽 D1/D（mm）")
    body_y: DimensionRange = Field(description="本体长 E1/E（mm）")
    span_x: DimensionRange = Field(description="引脚外端距 D（mm；QFN 等无引脚封装等于 body_x）")
    span_y: DimensionRange = Field(description="引脚外端距 E（mm；QFN 等于 body_y）")
    lead_width: DimensionRange = Field(description="引脚宽 b（mm）")
    lead_length: DimensionRange = Field(description="引脚接触长度 L（mm）")
    epad_x: DimensionRange | None = Field(default=None, description="EPAD 宽（mm）")
    epad_y: DimensionRange | None = Field(default=None, description="EPAD 长（mm）")
    pins_per_side: tuple[int, int, int, int] | None = Field(
        default=None,
        description="左/下/右/上四边引脚数，之和必须等于 pin_count；SOIC 等双边封装为 (N/2, 0, N/2, 0)")
    density_level: DensityLevel = Field(default="B", description="IPC 密度等级（默认 B=Nominal）")
    evidence_page: int = Field(ge=1, description="证据页码（机械图页，>=1）")

    @model_validator(mode="after")
    def _check_consistency(self) -> PackageDimsIR:
        if self.pins_per_side is not None:
            if any(n < 0 for n in self.pins_per_side):
                raise ValueError(
                    f"pins_per_side 每边引脚数必须 >= 0，得到 {self.pins_per_side}")
            total = sum(self.pins_per_side)
            if total != self.pin_count:
                raise ValueError(
                    f"pins_per_side 四边之和 {total} 必须等于 pin_count {self.pin_count}")
        if self.has_exposed_pad:
            # 阶段一 B 方案：拆开“有没有 EPAD”与“尺寸是否已知”——允许 epad_x / epad_y
            # 为 None 合法进入 cross_check 触发 L2 V4_EPAD_DIMS_MISSING（绝不逼模型改填 false）。
            if self.epad_pin_number is None:
                # 合理默认：EPAD 编号 = 外围引脚数 + 1（如 QFN-56 -> "57"）
                object.__setattr__(
                    self, "epad_pin_number", str(self.pin_count + 1))
        else:
            if self.epad_x is not None or self.epad_y is not None:
                raise ValueError("has_exposed_pad=False 时不应提供 epad_x / epad_y")
            if self.epad_pin_number is not None:
                raise ValueError("has_exposed_pad=False 时不应提供 epad_pin_number")
        return self


# ---------------------------------------------------------------- 设计规则

class DecouplingRule(BaseModel):
    """去耦电容约束（Tier 3：元属性 + verify 补充审计）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    target_pins: list[str] = Field(description="需去耦的引脚编号列表")
    cap_value: str = Field(description="电容值（含量级前缀，如 \"100nF\"、\"10uF\"）")
    max_distance_mm: float = Field(gt=0, description="电容距引脚最大欧氏距离（mm）")
    evidence_page: int = Field(ge=1)
    quote: str = Field(default="", description="原文片段")


class DiffPairRule(BaseModel):
    """差分对约束（Tier 1：DIFFER_ENTAIL 原生 DRC）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    pair_name: str = Field(description="差分对名，如 \"USB_DIFF\"")
    pos_pin: str = Field(description="正端引脚编号")
    neg_pin: str = Field(description="负端引脚编号")
    impedance_ohm: float = Field(gt=0, description="目标阻抗（Ω，如 90）")
    trace_width_mm: float = Field(gt=0, description="线宽（mm）")
    spacing_mm: float = Field(gt=0, description="对内间距（mm）")
    max_skew_mm: float = Field(gt=0, description="对内最大长度偏差（mm）")
    evidence_page: int = Field(ge=1)
    quote: str = Field(default="")

    @model_validator(mode="after")
    def _check_pins_distinct(self) -> DiffPairRule:
        """三审加固：差分对正负端引脚不得相同（相同即非差分对，直接拒绝）。"""
        if self.pos_pin.strip() == self.neg_pin.strip():
            raise ValueError(
                f"差分对 {self.pair_name} 的 pos_pin 与 neg_pin 不得相同：{self.pos_pin!r}")
        return self


class PowerTrackRule(BaseModel):
    """电源走线宽度约束（Tier 1：TRACK 原生 DRC）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    net_pattern: str = Field(description="网络名模式，如 \"PWR\"、\"VBUS*\"、\"+5V\"")
    min_width_mm: float = Field(gt=0, description="最小线宽（mm）")
    default_width_mm: float = Field(gt=0, description="默认线宽（mm）")
    max_current_a: float = Field(gt=0, description="承载电流上限（A）")
    evidence_page: int = Field(ge=1)
    quote: str = Field(default="")

    @model_validator(mode="after")
    def _check_widths(self) -> PowerTrackRule:
        if self.default_width_mm < self.min_width_mm:
            raise ValueError(
                f"default_width_mm({self.default_width_mm}) 必须 >= "
                f"min_width_mm({self.min_width_mm})")
        return self


class ThermalViaRule(BaseModel):
    """散热过孔阵规则（Tier 2 几何落盘；含嘉立创 2/4/6 层塞孔工艺感知，方案 4.3）。

    - ``board_layers=6``：可用 ``resin_plugged_6l``（嘉立创免费树脂塞孔盘中孔）；
    - 4 层：盘中孔需额外收费；2 层：不支持免费盘中孔且易漏锡——
      生成器必须以 ``web_placed_or_tented_2l4l``（过孔排在钢网筋位 + 背面盖孔）
      或 ``none`` 兜底，并在报告中显著 WARNING。
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    drill_mm: float = Field(gt=0, description="钻孔直径（mm；推荐 0.30 避开小孔费）")
    pad_mm: float = Field(gt=0, description="孔环外径（mm；推荐 ≥ drill_mm + 0.15）")
    pitch_mm: float = Field(gt=0, description="阵列中心距（mm；推荐 1.00~1.20）")
    target_net: str = Field(description="目标网络（通常 EPAD 网络）")
    board_layers: Literal[2, 4, 6] = Field(default=4, description="板层架构（2/4/6 层）")
    via_in_pad_mode: Literal["resin_plugged_6l", "web_placed_or_tented_2l4l", "none"] = Field(
        default="web_placed_or_tented_2l4l",
        description="盘中孔工艺模式；2/4 层默认筋位+盖孔安全兜底")
    evidence_page: int = Field(ge=1)

    @model_validator(mode="after")
    def _check_thermal_via_dims(self) -> ThermalViaRule:
        if self.pad_mm <= self.drill_mm:
            raise ValueError(
                f"pad_mm({self.pad_mm}) 必须严格 > drill_mm({self.drill_mm})"
                "（推荐孔环 ≥ drill + 0.15mm）")
        return self


class KeepoutRule(BaseModel):
    """禁布区约束（Tier 1：REGION PROHIBIT 原生 DRC）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    zone_name: str = Field(description="区域名，如 \"RF_ANTENNA_KEEPOUT\"")
    prohibit_types: list[ProhibitType] = Field(
        default_factory=list, description="禁止内容（COPPER/TRACK/VIA/COMPONENT）")
    clearance_mm: float = Field(ge=0, description="相对锚点的净空（mm）")
    anchor_pins: list[str] = Field(default_factory=list, description="锚点引脚编号列表")
    evidence_page: int = Field(ge=1)
    quote: str = Field(default="")


class StrappingRule(BaseModel):
    """Strapping 引脚上下拉约束（Tier 3：元属性 + verify 语义审计）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    pin_number: str = Field(description="引脚编号")
    pin_name: str = Field(description="引脚名，如 \"BOOT0\"")
    default_state: str = Field(description="默认状态描述，如 \"pull-down 10k to GND\"")
    pull_resistor_ohm: float = Field(gt=0, description="上下拉电阻（Ω）")
    evidence_page: int = Field(ge=1)
    quote: str = Field(default="")


class DesignRulesIR(BaseModel):
    """设计规则集合（每条规则强制 evidence_page >= 1 溯源）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    decoupling_rules: list[DecouplingRule] = Field(default_factory=list)
    diff_pair_rules: list[DiffPairRule] = Field(default_factory=list)
    power_track_rules: list[PowerTrackRule] = Field(default_factory=list)
    thermal_via_rule: ThermalViaRule | None = None
    keepout_rules: list[KeepoutRule] = Field(default_factory=list)
    strapping_rules: list[StrappingRule] = Field(default_factory=list)


# ---------------------------------------------------------------- 聚合

class PinTableIR(BaseModel):
    """引脚表 IR（**被动容器**：允许合法构造缺脚/重脚的“坏” IR）。

    ⚠️ 架构裁决（Phase 1 强模型审查）：V1（总数一致）/V2（编号唯一）校验**不在解析期
    拦截**——否则 Phase 2 `verifier/cross_check.py`、Case 4 埋雷反例（缺脚/重脚）与
    Phase 4 坏 LLM 提取结果在进校验器前就会 ``ValidationError`` 崩溃，永远产不出
    ``V1_PIN_COUNT_MISMATCH`` / ``V2_PIN_MISSING_OR_DUPLICATE`` 问题与
    ``VerificationReport(exit_code=2)``。本模型只提供只读辅助属性供 Phase 2 消费。
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    pin_count_total: int = Field(ge=1, description="引脚总数（含 EPAD）")
    pins: list[PinSpec] = Field(description="全部引脚规格")

    @property
    def duplicate_numbers(self) -> list[str]:
        """出现 >= 2 次的引脚编号（strip 后计数，升序去重；V2 校验消费）。"""
        numbers = [p.number.strip() for p in self.pins]
        return sorted({n for n in numbers if numbers.count(n) > 1})

    @property
    def count_delta(self) -> int:
        """实际引脚数 − 标称总数（负 = 缺脚数，正 = 多脚数；V1 校验消费）。"""
        return len(self.pins) - self.pin_count_total


class ManualEpadFillAudit(BaseModel):
    """L2 EPAD 人工补填审计留痕（嵌入 IR 审计段并纳入上下文哈希，防伪造签字人/来源）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    epad_x_mm: StrictNumber = Field(gt=0, description="人工补填 EPAD 宽（mm）")
    epad_y_mm: StrictNumber = Field(gt=0, description="人工补填 EPAD 长（mm）")
    reviewer: str = Field(description="人工裁决签字人")
    source: str = Field(description="数据来源说明")
    reviewer_note: str = Field(default="", description="补充备注")


class IngestMetricsAudit(BaseModel):
    """在线 PDF 提取审计摘要（嵌入 IR 审计段并纳入上下文哈希，防伪造模型名/vector-only 页码）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    models: list[str] = Field(default_factory=list, description="本次提取使用的模型名列表（已排序）")
    vector_only_package_pages: list[StrictInt] = Field(
        default_factory=list, description="检测到的无文字层高矢量机械页码")
    pinout_pages: list[StrictInt] = Field(default_factory=list, description="定位到的引脚定义页码")
    package_pages: list[StrictInt] = Field(default_factory=list, description="定位到的封装机械页码")
    rule_pages: list[StrictInt] = Field(default_factory=list, description="定位到的设计规则页码")
    llm_calls: StrictInt | None = Field(default=None, ge=0, description="LLM 调用次数")
    prompt_tokens: StrictInt | None = Field(default=None, ge=0, description="输入 Token 数")
    completion_tokens: StrictInt | None = Field(default=None, ge=0, description="输出 Token 数")
    total_tokens: StrictInt | None = Field(default=None, ge=0, description="总 Token 数")


class RenderedImageRecord(BaseModel):
    """矢量机械图渲染图存档记录（含 SHA-256 哈希，零像素内嵌）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    page_number: StrictInt = Field(ge=1, description="源 PDF 页码（1-indexed）")
    kind: Literal["full_page", "mech_crop"] = Field(description="整页图或机械图区域裁切放大图")
    dpi: StrictInt = Field(ge=72, description="渲染 DPI（矢量页标准 300~400 DPI）")
    width_px: StrictInt = Field(ge=1, description="渲染图像宽度（px）")
    height_px: StrictInt = Field(ge=1, description="渲染图像高度（px）")
    crop_bbox_norm: tuple[float, float, float, float] | None = Field(
        default=None, description="归一化裁切框 (x0, y0, x1, y1)，整页图为 None")
    sha256: str = Field(description="渲染 PNG 文件 SHA-256（64 位小写 hex）")


class OcrTokenRecord(BaseModel):
    """本地 OCR 路提取的单条数字/文本令牌及其像素位置。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    page_number: StrictInt = Field(ge=1)
    image_kind: Literal["full_page", "mech_crop"]
    text: str = Field(description="OCR 原始文本")
    numeric_value: float | None = Field(default=None, description="解析出的浮点数值（无则 None）")
    bbox_px: tuple[float, float, float, float] | None = Field(
        default=None, description="像素边界框 (x0, y0, x1, y1)")
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class VlmExtractedDims(BaseModel):
    """VLM 路针对缺失字段的严格 JSON 提取结果（读不到填 null，严禁猜测）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    epad_x_mm: DimensionRange | None = Field(default=None, description="EPAD 宽 D2（mm）")
    epad_y_mm: DimensionRange | None = Field(default=None, description="EPAD 长 E2（mm）")
    lead_width_mm: DimensionRange | None = Field(default=None, description="引脚宽 b（mm）")
    lead_length_mm: DimensionRange | None = Field(default=None, description="引脚长 L（mm）")
    pitch_mm: StrictNumber | None = Field(default=None, gt=0, description="引脚中心距 e（mm）")
    evidence_page: StrictInt = Field(ge=1, description="证据页码（>=1）")
    notes: str = Field(default="", description="VLM 说明备注")


class VlmOcrCheckItem(BaseModel):
    """三方对账逐字段核对记录。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    field: str = Field(description="核对字段名，如 epad_x / epad_y / lead_width / lead_length")
    vlm_nom_mm: float | None = Field(default=None, description="VLM 读数标称值（mm）")
    ocr_matched: StrictBool = Field(description="本地 OCR 数字是否印证该读数")
    ocr_matched_tokens: list[str] = Field(default_factory=list, description="命中的 OCR 原始数字串")
    geometry_ok: StrictBool = Field(description="是否通过几何约束（本体/QFN 限位/脚距/间隙）")
    reason: str = Field(default="", description="核对说明")


class VlmOcrAudit(BaseModel):
    """矢量页 VLM+OCR 双路提取与三方对账审计留痕（嵌入 audit_context 并绑定哈希）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    triggered: StrictBool = Field(description="本轮是否触发 VLM+OCR 矢量页提取通道")
    trigger_reason: str = Field(default="", description="触发或跳过原因")
    vector_pages: list[StrictInt] = Field(default_factory=list, description="参与渲染的矢量页码")
    missing_fields: list[str] = Field(default_factory=list, description="触发时缺失的关键字段")
    rendered_images: list[RenderedImageRecord] = Field(
        default_factory=list, description="渲染图元信息与 SHA-256 哈希清单")
    vlm_model: str = Field(default="", description="VLM 模型名（仅读自 PINSEAL_VLM_MODEL）")
    vlm_available: StrictBool = Field(default=False, description="VLM 独立凭据是否就绪且调用成功")
    vlm_readings: VlmExtractedDims | None = Field(default=None, description="VLM 原始读数")
    ocr_engine: str = Field(default="unavailable", description="本地 OCR 引擎标识")
    ocr_available: StrictBool = Field(default=False, description="本地 OCR 引擎是否可用")
    ocr_raw_tokens: list[OcrTokenRecord] = Field(
        default_factory=list, description="本地 OCR 识别的数字令牌与位置")
    ocr_raw_text: str = Field(default="", description="本地 OCR 原始文本摘要（截断存档）")
    reconcile_status: Literal[
        "agreed",
        "disagreed",
        "vlm_unavailable",
        "ocr_unavailable",
        "geometry_conflict",
        "not_triggered",
        "unresolvable_l1",
    ] = Field(
        default="not_triggered",
        description="三方对账结论（unresolvable_l1 = 非 EPAD 零值尺寸 VLM 补不齐，无人工裁决通道，一律 L1 Exit 2）")
    source: Literal["vlm+ocr", "vlm_candidate", "none"] = Field(
        default="none", description="提取来源标识（vlm+ocr 自动填入 / vlm_candidate 视觉候选待确认）")
    checks: list[VlmOcrCheckItem] = Field(default_factory=list, description="逐字段对账结果")
    summary_reason: str = Field(default="", description="对账结果摘要")
    auto_applied: StrictBool = Field(default=False, description="是否因三方一致自动填入 IR")
    visual_candidate_prefill: dict[str, Any] = Field(
        default_factory=dict, description="降级黄屏时供 pending 预填的 VLM 候选值")


class AuditContextIR(BaseModel):
    """L2 暂停/落盘时嵌入 ChipSpecIR 的审计上下文锚点（三审 P1-3 上下文锚点嵌入 IR + P2-1）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    board_layers: Literal[2, 4, 6] = Field(description="暂停/构建时生效的目标板层数（2/4/6）")
    channel_b_mode: str = Field(description="通道 B 校验模式")
    channel_b_verified_pins: StrictInt | None = Field(
        default=None, ge=0, description="通道 B 覆盖引脚数")
    channel_b_total_pins: StrictInt | None = Field(
        default=None, ge=0, description="通道 A 引脚总数")
    channel_b_coverage: StrictNumber | None = Field(
        default=None, ge=0.0, le=1.0, description="通道 B 覆盖率")
    channel_b_degraded: StrictBool = Field(
        default=False, description="通道 B 覆盖率是否处于降级状态")
    truth_table_sha256: str | None = Field(
        default=None, description="绑定的真值表快照 SHA-256（无真值表时为 None）")
    ingest_summary: IngestMetricsAudit | None = Field(
        default=None, description="在线提取审计摘要（离线模式为 None）")
    manual_epad_fill: ManualEpadFillAudit | None = Field(
        default=None, description="前序或本轮人工补填 EPAD 审计留痕")
    vlm_ocr_audit: VlmOcrAudit | None = Field(
        default=None, description="矢量页 VLM+OCR 双路提取与三方对账审计留痕")


class ChipSpecIR(BaseModel):
    """一颗芯片的完整 IR 聚合（端到端流水线的顶层契约）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    part_number: str = Field(description="芯片完整型号，如 \"STM32G431CBT6\"")
    functional_title: str | None = Field(
        default=None, description="功能描述，如 \"MCU 32-bit 170MHz\"")
    package: PackageDimsIR
    pin_table: PinTableIR
    rules: DesignRulesIR = Field(default_factory=DesignRulesIR)
    audit_context: AuditContextIR | None = Field(
        default=None,
        description="L2 暂停或落盘时嵌入的审计上下文锚点（缺省 None，与既有离线 IR 兼容）",
    )
