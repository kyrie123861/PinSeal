"""零容错交叉验证的三级分级熔断契约（Phase 1 数据契约，方案 §4.1 / 3.1 第 4 条）。

状态机（全部由 issues 派生，``@computed_field`` 保证不可能构造出自相矛盾的报告）：
- ``hard_halted``（别名 ``halted``）≡ 任一 ``ERROR``        -> L1 硬熔断，Exit Code 2，不可绕过
- ``needs_review``      ≡ 无 ERROR 且任一 ``REVIEW_REQUIRED`` -> L2 软熔断，Exit Code 3，支持
  ``--resolve adjudications.json`` 人工签字放行
- ``passed``            ≡ 无 ERROR 且无 REVIEW_REQUIRED       -> 正常落盘（WARNING/INFO 不阻断）
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

Severity = Literal["ERROR", "REVIEW_REQUIRED", "WARNING", "INFO"]

# 由 issues 派生的只读键：序列化输出会带上它们，但输入端一律剥除后现算（防伪造注入）
_DERIVED_KEYS = frozenset(
    {"hard_halted", "halted", "needs_review", "passed", "exit_code"})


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
    evidence_page: int | None = Field(
        default=None, ge=1, description="关联的 datasheet 页码（可空）")


class AdjudicationItem(BaseModel):
    """L2 人工裁决记录（``--resolve adjudications.json`` 的单条签字项，方案三级熔断）。

    语义：针对某条 ``REVIEW_REQUIRED`` 问题，人工确认后给出的最终取值；
    Phase 2/4 读取裁决文件后放行落盘，并在报告中记录裁决人与理由（可审计）。
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    pin_or_field: str = Field(
        description="被裁决的引脚编号或字段路径，如 \"12\"、\"USB_DP.name\"、\"epad_x\"")
    chosen_value: str = Field(description="人工确认的最终取值（字符串承载，含单位由字段自解释）")
    reviewer_note: str = Field(default="", description="裁决人 / 理由备注（审计留痕）")


class VerificationReport(BaseModel):
    """校验报告：三级熔断状态全部由 issues 派生，构造后即自洽。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    subject: str = Field(default="", description="报告主体（如芯片型号 / 封装名）")
    issues: list[CheckIssue] = Field(default_factory=list, description="全部问题列表")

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
        """L1 硬熔断：存在任一 ERROR（Exit Code 2，不可绕过）。"""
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
