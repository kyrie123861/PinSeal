"""零容错交叉验证的三级分级熔断契约（Phase 1 数据契约，方案 §4.1 / 3.1 第 4 条）。

状态机（全部由 issues 派生，``@computed_field`` 保证不可能构造出自相矛盾的报告）：
- ``hard_halted``（别名 ``halted``）≡ 任一 ``ERROR``        -> L1 硬熔断，Exit Code 2，不支持 ``--resolve`` 放行
- ``needs_review``      ≡ 无 ERROR 且任一 ``REVIEW_REQUIRED`` -> L2 软熔断，Exit Code 3，支持
  ``--resolve adjudications.json`` 人工签字放行
- ``passed``            ≡ 无 ERROR 且无 REVIEW_REQUIRED       -> 正常落盘（WARNING/INFO 不阻断）
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    computed_field,
    model_validator,
)

from pinseal.models.ir import DimensionRange

StrictNumber = StrictFloat | StrictInt

Severity = Literal["ERROR", "REVIEW_REQUIRED", "WARNING", "INFO"]

# 由 issues 派生的只读键：序列化输出会带上它们，但输入端一律剥除后现算（防伪造注入）
_DERIVED_KEYS = frozenset(
    {"hard_halted", "halted", "needs_review", "passed", "exit_code", "channel_b_degraded"})

# ---------------------------------------------------------------- 四审 #7 通道 B 覆盖率门禁
# 用户拍板（2026-12-30）：逐脚全覆盖（1.0）才算双通道达标；ground_truth / cross_model /
# deterministic_table 同一门槛；vlm_coarse 豁免引脚覆盖率但必须标注"结构粗检"；
# 覆盖不足默认 L2 REVIEW_REQUIRED（Exit 3）；--resolve 签字值必须精确等于
# ACK_CHANNEL_B_DEGRADED；签字后 Exit 0 但报告永久保留 degraded 标注与覆盖率；
# 离线 build-from-ir（offline_ir）豁免门禁但标注"离线/未经提取验证"。
CHANNEL_B_COVERAGE_MIN: float = 1.0
CHANNEL_B_ACK_VALUE: str = "ACK_CHANNEL_B_DEGRADED"
EPAD_DIMS_SUBJECT: str = "EPAD_DIMS"
# 受门槛约束的通道 B 模式（含 0 产出改名的 single_channel_unverified，杜绝改名绕过门禁）
CHANNEL_B_GATED_MODES = frozenset(
    {"ground_truth", "cross_model", "deterministic_table", "single_channel_unverified"})
# 豁免模式：vlm_coarse（结构粗检）与 offline_ir（离线复现）以及未声明通道 B 的 none/""
CHANNEL_B_EXEMPT_MODES = frozenset({"vlm_coarse", "offline_ir", "none", ""})


class CheckIssue(BaseModel):
    """单条校验问题（定位到具体对象，可携带证据页码与修复建议）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    severity: Severity = Field(description="问题级别（决定熔断档位）")
    code: str = Field(description="机器可读规则号，如 \"V1_PIN_COUNT\"、\"V5_SOLDER_BRIDGE\"")
    message: str = Field(description="人类可读描述（中文）")
    category: str = Field(
        default="", description="问题分类，如 \"pin_table\"/\"package\"/\"rules\"/\"geometry\"")
    subject: str | None = Field(
        default=None, description="问题主体定位，如引脚编号 \"17\"、规则名 \"USB_DIFF\"、位号 \"U1\"")
    detail: str | None = Field(default=None, description="补充细节（如期望值 vs 实际值）")
    suggestion: str | None = Field(
        default=None, description="修复建议（L2 问题据此生成待裁决项的默认选项）")
    candidates: list[str] = Field(
        default_factory=list,
        description="L2 待裁决项的双通道候选值白名单（如 [通道A提取名, 通道B真值名]）；"
                    "`--resolve` 裁决的 chosen_value 必须命中其一，否则须显式 allow_custom 放行（四审 #8）")
    evidence_page: int | None = Field(
        default=None, ge=1, description="关联的 datasheet 页码（可空）")


class AdjudicationItem(BaseModel):
    """L2 人工裁决记录（``--resolve adjudications.json`` 的单条签字项，方案三级熔断）。

    语义：针对某条 ``REVIEW_REQUIRED`` 问题，人工确认后给出的最终取值；
    Phase 2/4 读取裁决文件后放行落盘，并在报告中记录裁决人与理由（可审计）。
    阶段二扩展：针对 ``V4_EPAD_DIMS_MISSING``（``pin_or_field="EPAD_DIMS"``），可人工补填
    ``epad_x`` / ``epad_y``（mm），必须同时提供签字 ``reviewer`` 与数据来源说明 ``source``。
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    pin_or_field: str = Field(
        description="被裁决的引脚编号或字段路径，如 \"12\"、\"CHANNEL_B_COVERAGE\"、\"EPAD_DIMS\"")
    chosen_value: str = Field(
        default="",
        description="人工确认的最终取值（引脚名或固定签字串；EPAD_DIMS 补填可留空或填摘要）")
    reviewer_note: str = Field(default="", description="裁决人 / 理由备注（审计留痕）")
    allow_custom: bool = Field(
        default=False,
        description="chosen_value 不在候选值白名单内时的显式自定义开关：必须同时提供非空 "
                    "reviewer_note 方可放行第三值，且禁止电源/地保留名与非法字符（四审 #8 防橡皮章裁决）")
    epad_x: StrictNumber | DimensionRange | None = Field(
        default=None,
        description="阶段二 L2 人工补填 EPAD 宽（mm；严格数值 int/float 或 min/nom/max DimensionRange）")
    epad_y: StrictNumber | DimensionRange | None = Field(
        default=None,
        description="阶段二 L2 人工补填 EPAD 长（mm；严格数值 int/float 或 min/nom/max DimensionRange）")
    reviewer: str = Field(
        default="",
        description="人工裁决签字人（EPAD 补填必填，如工程师姓名/工号）")
    source: str = Field(
        default="",
        description="人工补填数据来源说明（EPAD 补填必填，如 \"查 Figure 7-1 人工量取\"）")


class VerificationReport(BaseModel):
    """校验报告：三级熔断状态全部由 issues 派生，构造后即自洽。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    subject: str = Field(default="", description="报告主体（如芯片型号 / 封装名）")
    issues: list[CheckIssue] = Field(default_factory=list, description="全部问题列表")
    # 四审 #7：通道 B 覆盖率显式落报告（None = 该模式不产出逐脚覆盖率，如 vlm_coarse/offline_ir）
    channel_b_mode: str = Field(
        default="", description="通道 B 模式（ground_truth/cross_model/deterministic_table/"
                                "vlm_coarse/single_channel_unverified/offline_ir）")
    channel_b_verified_pins: int | None = Field(
        default=None, ge=0, description="通道 B 覆盖到的引脚编号数（与通道 A 编号交集）")
    channel_b_total_pins: int | None = Field(
        default=None, ge=0, description="通道 A 提取的引脚编号总数（去重）")
    channel_b_coverage: float | None = Field(
        default=None, ge=0.0, le=1.0, description="通道 B 引脚覆盖率 verified/total")

    @model_validator(mode="wrap")
    @classmethod
    def _strip_derived_keys(cls, values: Any, handler: Any) -> VerificationReport:
        # model_dump_json() 会把 computed_field 一并写出；回读时先剥除这些派生键，
        # 再按 extra="forbid" 严格校验 —— 派生状态只可能由 issues 现算，注入无效。
        if isinstance(values, dict):
            values = {k: v for k, v in values.items() if k not in _DERIVED_KEYS}
        return handler(values)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def hard_halted(self) -> bool:
        """L1 硬熔断：存在任一 ERROR（Exit Code 2，不支持 --resolve 放行）。"""
        return any(i.severity == "ERROR" for i in self.issues)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def halted(self) -> bool:
        """``hard_halted`` 的语义别名。"""
        return self.hard_halted

    @computed_field  # type: ignore[prop-decorator]
    @property
    def needs_review(self) -> bool:
        """L2 软熔断：无 ERROR 但存在 REVIEW_REQUIRED（Exit Code 3，可人工放行）。"""
        return not self.hard_halted and any(
            i.severity == "REVIEW_REQUIRED" for i in self.issues)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def passed(self) -> bool:
        """通过闸门：无 ERROR 且无 REVIEW_REQUIRED（WARNING/INFO 不阻断）。"""
        return not self.hard_halted and not self.needs_review

    @computed_field  # type: ignore[prop-decorator]
    @property
    def exit_code(self) -> int:
        """CLI 约定退出码：0 通过 / 2 L1 硬熔断 / 3 L2 软熔断。"""
        if self.hard_halted:
            return 2
        if self.needs_review:
            return 3
        return 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def channel_b_degraded(self) -> bool:
        """四审 #7：通道 B 覆盖率不足（受门槛模式且 < CHANNEL_B_COVERAGE_MIN）。

        由 ``channel_b_mode`` + ``channel_b_coverage`` 派生，与 L2 裁决放行无关——
        人工签字（ACK_CHANNEL_B_DEGRADED）只放行退出码，**永不抹除降级标注**。
        """
        if self.channel_b_mode not in CHANNEL_B_GATED_MODES:
            return False
        return self.channel_b_coverage is None or \
            self.channel_b_coverage < CHANNEL_B_COVERAGE_MIN

    def add_issue(self, issue: CheckIssue) -> None:
        """追加一条问题（派生状态随之自动更新）。"""
        self.issues.append(issue)

    def summary(self) -> str:
        """一行摘要（审查报告 / CLI 输出用）。"""
        counts = {"ERROR": 0, "REVIEW_REQUIRED": 0, "WARNING": 0, "INFO": 0}
        for i in self.issues:
            counts[i.severity] += 1
        state = ("HARD_HALT" if self.hard_halted
                 else "NEEDS_REVIEW" if self.needs_review else "PASS")
        return (
            f"[{state}] {self.subject or '-'}: "
            f"ERROR={counts['ERROR']} REVIEW={counts['REVIEW_REQUIRED']} "
            f"WARNING={counts['WARNING']} INFO={counts['INFO']} exit={self.exit_code}"
        )
