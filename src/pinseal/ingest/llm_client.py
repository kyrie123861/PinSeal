"""统一 OpenAI-compatible 多厂商大模型客户端（Phase 4）。

安全红线（PROJECT_STATE 3.1 第 7 条 / Phase 4 清单）：
- 严禁在源码、测试或日志中硬编码任何 API Key；
- 统一从环境变量读取：
  - 主通道（Channel A）：``PINSEAL_API_KEY`` / ``PINSEAL_BASE_URL`` / ``PINSEAL_MODEL``；
  - 可选跨厂商异构通道（Channel B）：``PINSEAL_CHANNEL_B_API_KEY`` / ``PINSEAL_CHANNEL_B_BASE_URL`` / ``PINSEAL_CHANNEL_B_MODEL``；
  - 可选视觉粗粒度复核（VLM）：``PINSEAL_VLM_API_KEY`` / ``PINSEAL_VLM_BASE_URL`` / ``PINSEAL_VLM_MODEL``；
- 支持文本 + base64 PNG 多模态输入、JSON Schema 严格约束（不支持的厂商自动回退 ``json_object``）、
  指数退避重试（最多 3 次）以及完整 ``model_name / prompt_tokens / completion_tokens / elapsed_ms`` 统计。
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from openai import APIConnectionError, APIError, APITimeoutError, OpenAI, RateLimitError
from pydantic import BaseModel, ValidationError

from pinseal.security import redact_text

_ModelT = TypeVar("_ModelT", bound=BaseModel)

_RETRIABLE_ERRORS = (
    APIError,
    APIConnectionError,
    APITimeoutError,
    RateLimitError,
    ValidationError,
    json.JSONDecodeError,
    KeyError,
    IndexError,
    ValueError,
    RuntimeError,
    OSError,
)


def _is_retriable(exc: Exception) -> bool:
    """三审加固：仅重试 429/408/5xx/超时/网络错误与内容级解析错误；401/403/404 不重试。"""
    if isinstance(exc, (RateLimitError, APITimeoutError, APIConnectionError,
                        ValidationError, json.JSONDecodeError, KeyError, IndexError,
                        ValueError, OSError)):
        return True
    if isinstance(exc, APIError):
        status = getattr(exc, "status_code", None)
        if isinstance(status, int):
            return status == 408 or status >= 500
        return True  # 无状态码的 APIError（SDK 兼容层）保守重试
    return isinstance(exc, RuntimeError)


_RF_UNSUPPORTED_HINTS = ("response_format", "json_schema", "json_object", "structured output")


def _is_response_format_unsupported(exc: Exception) -> bool:
    """识别中转/厂商对 ``response_format``（``json_schema`` / ``json_object``）的不支持报错。

    实测（2026-12-30 中转 DeepSeek）：OpenAI SDK 抛出 ``BadRequestError(400)``，原先因
    ``_is_retriable`` 先于降级分支拦截 400 导致 ``json_schema -> json_object`` 降级死代码。
    本函数仅对 400/422（或非 APIError 测试桩）且消息明确提及 response_format/json_schema/
    json_object 时返回 True，401/403/404 与无关 400 仍立即失败不重试。
    """
    if isinstance(exc, APIError):
        status = getattr(exc, "status_code", None)
        if isinstance(status, int) and status not in (400, 422):
            return False
    msg = str(exc).lower()
    return any(hint in msg for hint in _RF_UNSUPPORTED_HINTS)

DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_MAX_PROMPT_CHARS = 120_000  # 防止把 200 页 PDF 全文塞进单次 Prompt

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def compact_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """精简内嵌进 user_prompt 的 JSON Schema：递归移除冗余 ``title`` 与长 ``description``。

    绝不修改 Pydantic 校验模型本身及 ``response_format`` 约束；仅保留类型、``enum``、
    ``required``、``minimum``/``maximum``、``additionalProperties``、``$defs``、``properties`` 等核心结构。
    """
    drop_keys = {"title", "description", "examples"}

    def _shrink(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: _shrink(v)
                for k, v in node.items()
                if k not in drop_keys
            }
        if isinstance(node, list):
            return [_shrink(item) for item in node]
        return node

    return _shrink(schema)


class MissingApiKeyError(RuntimeError):
    """未配置大模型 API Key 时抛出（离线模式 build-from-ir / verify 绝不触发）。"""


@dataclass(frozen=True)
class LLMConfig:
    """OpenAI-compatible 端点配置（``repr`` 中绝不打印明文 ``api_key``）。"""

    api_key: str = field(repr=False)
    model: str = DEFAULT_MODEL
    base_url: str | None = None
    timeout_seconds: float = 120.0
    max_retries: int = 3
    retry_base_delay_s: float = 0.5
    temperature: float = 0.0

    @classmethod
    def from_env(cls, *, prefix: str = "PINSEAL_", required: bool = True) -> LLMConfig | None:
        """从环境变量加载配置；``required=False`` 且未配置模型/Key 时返回 ``None``。"""
        api_key = os.environ.get(f"{prefix}API_KEY", "").strip()
        model = os.environ.get(f"{prefix}MODEL", "").strip()
        base_url = os.environ.get(f"{prefix}BASE_URL", "").strip() or None

        if not required and (not api_key or not model):
            return None
        if not api_key:
            raise MissingApiKeyError(
                f"未检测到环境变量 {prefix}API_KEY：请配置后再执行真实 PDF 提取，"
                "或使用离线模式 `pinseal build-from-ir`"
            )
        return cls(
            api_key=api_key,
            model=model or DEFAULT_MODEL,
            base_url=base_url,
        )


@dataclass
class LLMCallMetrics:
    """单次 LLM 调用的成本与性能指标（零密钥信息，可安全落盘日志）。"""

    model_name: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    elapsed_ms: int = 0
    attempts: int = 1
    task_label: str = ""


@dataclass
class LLMResponse:
    """结构化调用返回体。"""

    content: str
    parsed_json: dict[str, Any] | list[Any]
    metrics: LLMCallMetrics
    response_model: str = ""  # 服务端返回的模型标识（探针核对配置一致性用）


def _strip_code_fence(text: str) -> str:
    m = _FENCE_RE.match(text)
    return m.group(1) if m else text.strip()


def _extract_json_payload(text: str) -> dict[str, Any] | list[Any]:
    cleaned = _strip_code_fence(text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        # 容错（三审加固改用 raw_decode）：部分兼容接口会在 JSON 前后附带说明文字，
        # 从第一个 { / [ 起做前缀解析，避免尾随说明文字破坏 json.loads。
        start_obj = cleaned.find("{")
        start_arr = cleaned.find("[")
        starts = [i for i in (start_obj, start_arr) if i >= 0]
        if not starts:
            raise
        start = min(starts)
        try:
            value, _end = json.JSONDecoder().raw_decode(cleaned[start:])
            return value
        except json.JSONDecodeError:
            end = max(cleaned.rfind("}"), cleaned.rfind("]"))
            if end <= start:
                raise
            return json.loads(cleaned[start:end + 1])


def _encode_image_data_url(image_path: Path) -> str:
    raw = Path(image_path).read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    suffix = image_path.suffix.lower().lstrip(".")
    mime = "image/jpeg" if suffix in ("jpg", "jpeg") else "image/png"
    return f"data:{mime};base64,{b64}"


class OpenAICompatibleClient:
    """统一 OpenAI-compatible 客户端（支持多厂商切换、多模态与 Token 审计）。"""

    def __init__(
        self,
        config: LLMConfig,
        *,
        sdk_client: Any | None = None,
        max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
    ) -> None:
        self.config = config
        self._max_prompt_chars = max_prompt_chars
        self._sdk = sdk_client
        self.usage_history: list[LLMCallMetrics] = []
        # 缓存当前客户端已协商的 response_format 能力等级（json_schema -> json_object -> none），
        # 同一客户端后续调用直接沿用已降级模式，避免每次都多打一轮 400 往返。
        self._rf_capability: str = "json_schema"

    def _get_sdk(self) -> Any:
        if self._sdk is None:
            kwargs: dict[str, Any] = {
                "api_key": self.config.api_key,
                "timeout": self.config.timeout_seconds,
                # 三审加固：禁用 SDK 内部重试，避免与外层重试闭环叠加放大耗时/费用
                "max_retries": 0,
            }
            if self.config.base_url:
                kwargs["base_url"] = self.config.base_url
            self._sdk = OpenAI(**kwargs)
        return self._sdk

    @property
    def total_prompt_tokens(self) -> int:
        return sum(m.prompt_tokens for m in self.usage_history)

    @property
    def total_completion_tokens(self) -> int:
        return sum(m.completion_tokens for m in self.usage_history)

    @property
    def total_tokens(self) -> int:
        return sum(m.total_tokens for m in self.usage_history)

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "pinseal_output",
        image_paths: list[Path] | None = None,
        task_label: str = "",
    ) -> LLMResponse:
        """发送结构化 JSON 请求（带多模态图片、Schema 降级与指数退避重试）。"""
        if len(system_prompt) + len(user_prompt) > self._max_prompt_chars:
            raise ValueError(
                f"Prompt 长度超预算（{len(system_prompt) + len(user_prompt)} > "
                f"{self._max_prompt_chars} 字符），请先经 pdf_locator 定向裁剪关键页"
            )

        user_content: Any
        if image_paths:
            blocks: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
            for img in image_paths:
                blocks.append({
                    "type": "image_url",
                    "image_url": {"url": _encode_image_data_url(img)},
                })
            user_content = blocks
        else:
            user_content = user_prompt

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]

        sdk = self._get_sdk()
        last_error: Exception | None = None
        if json_schema is not None:
            rf_mode = self._rf_capability
        else:
            rf_mode = "none" if self._rf_capability == "none" else "json_object"
        max_attempts = max(1, self.config.max_retries)
        non_downgrade_failures = 0
        attempts_used = 0
        t0 = time.perf_counter()

        while non_downgrade_failures < max_attempts:
            attempts_used += 1
            req_kwargs: dict[str, Any] = {
                "model": self.config.model,
                "messages": messages,
                "temperature": self.config.temperature,
            }
            if rf_mode == "json_schema" and json_schema is not None:
                req_kwargs["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema_name,
                        "schema": json_schema,
                        "strict": False,
                    },
                }
            elif rf_mode == "json_object":
                req_kwargs["response_format"] = {"type": "json_object"}
            # rf_mode == "none" 时省略 response_format，由提示词 + _extract_json_payload + Pydantic 校验兜底

            try:
                completion = sdk.chat.completions.create(**req_kwargs)
                raw_content = completion.choices[0].message.content or ""
                parsed = _extract_json_payload(raw_content)
                usage = getattr(completion, "usage", None)
                prompt_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
                comp_tok = int(getattr(usage, "completion_tokens", 0) or 0)
                total_tok = int(getattr(usage, "total_tokens", 0) or (prompt_tok + comp_tok))
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                metrics = LLMCallMetrics(
                    model_name=self.config.model,
                    prompt_tokens=prompt_tok,
                    completion_tokens=comp_tok,
                    total_tokens=total_tok,
                    elapsed_ms=elapsed_ms,
                    attempts=attempts_used,
                    task_label=task_label,
                )
                self.usage_history.append(metrics)
                resp_model = str(getattr(completion, "model", "") or "")
                return LLMResponse(content=raw_content, parsed_json=parsed,
                                   metrics=metrics, response_model=resp_model)
            except Exception as exc:
                # 优先检查 response_format 不支持（含真实 400 BadRequestError）：三级平滑降级
                # json_schema -> json_object -> none，并记忆到客户端实例，不消耗常规失败配额。
                if _is_response_format_unsupported(exc) and rf_mode != "none":
                    next_mode = "json_object" if rf_mode == "json_schema" else "none"
                    rf_mode = next_mode
                    self._rf_capability = next_mode
                    last_error = exc
                    continue

                if not _is_retriable(exc):
                    # 三审加固：401/403/404 与无关 400 等不可重试错误立即失败（消息先脱敏，防上游回显密钥）
                    raise RuntimeError(
                        redact_text(
                            f"LLM 调用失败（不可重试错误，model={self.config.model}）: {exc}",
                            extra_secrets=[self.config.api_key],
                        )
                    ) from exc
                last_error = exc
                non_downgrade_failures += 1
                if non_downgrade_failures < max_attempts:
                    delay = self.config.retry_base_delay_s * (2 ** (non_downgrade_failures - 1))
                    if delay > 0:
                        time.sleep(delay)

        raise RuntimeError(
            redact_text(
                f"LLM 调用失败（model={self.config.model}, "
                f"attempts={attempts_used}）: {last_error}",
                extra_secrets=[self.config.api_key],
            )
        ) from last_error

    def complete_model(
        self,
        system_prompt: str,
        user_prompt: str,
        model_cls: type[_ModelT],
        *,
        schema_name: str | None = None,
        image_paths: list[Path] | None = None,
        task_label: str = "",
    ) -> tuple[_ModelT, LLMCallMetrics]:
        """结构化提取并校验 Pydantic 模型：将 ValidationError 纳入重试闭环，自动回传纠错提示。"""
        schema = model_cls.model_json_schema()
        sname = schema_name or model_cls.__name__
        last_error: Exception | None = None
        prompt = user_prompt
        total_prompt_tok = 0
        total_comp_tok = 0
        total_tok = 0
        t0 = time.perf_counter()

        for attempt in range(1, max(1, self.config.max_retries) + 1):
            try:
                resp = self.complete_json(
                    system_prompt,
                    prompt,
                    json_schema=schema,
                    schema_name=sname,
                    image_paths=image_paths,
                    task_label=task_label,
                )
                total_prompt_tok += resp.metrics.prompt_tokens
                total_comp_tok += resp.metrics.completion_tokens
                total_tok += resp.metrics.total_tokens
                validated = model_cls.model_validate(resp.parsed_json)
                merged = LLMCallMetrics(
                    model_name=self.config.model,
                    prompt_tokens=total_prompt_tok,
                    completion_tokens=total_comp_tok,
                    total_tokens=total_tok,
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                    attempts=attempt,
                    task_label=task_label,
                )
                return validated, merged
            except ValidationError as exc:
                last_error = exc
                if attempt < self.config.max_retries:
                    err_hint = redact_text(str(exc)[:600], extra_secrets=[self.config.api_key])
                    prompt = (
                        f"{user_prompt}\n\n"
                        f"[Previous output failed schema validation; fix all errors and return valid JSON]\n"
                        f"{err_hint}"
                    )
                    delay = self.config.retry_base_delay_s * (2 ** (attempt - 1))
                    if delay > 0:
                        time.sleep(delay)

        raise RuntimeError(
            redact_text(
                f"LLM 输出未能通过 {model_cls.__name__} Schema 校验"
                f"（model={self.config.model}, attempts={self.config.max_retries}）: {last_error}",
                extra_secrets=[self.config.api_key],
            )
        ) from last_error
