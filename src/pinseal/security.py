"""密钥与隐私路径脱敏公共模块（三审 H3a，全仓统一口径）。

覆盖模式（严格超集，宁可错杀不可漏放）：
- 当前进程环境变量中疑似密钥的非空值（``*API_KEY`` / ``*SECRET`` / ``*TOKEN`` / ``*PASSWORD``）；
- 显式传入的密钥明文（``extra_secrets``）；
- ``sk-...`` / ``Bearer ...`` / ``AIza...``（OpenAI 兼容 / Gemini 常见密钥前缀）；
- ``api_key=...`` / ``access_token: ...`` 等键值形态；
- 本机用户主目录双形态（``Path.home().as_posix()`` 与原生字符串）→ ``[USER_HOME]``；
- Windows/Linux/macOS 用户目录模式（``C:/Users/<name>``、``/home/<name>``、``/Users/<name>``）；
- URL 凭据形态（``scheme://user:pass@host``）→ 凭据段替换为 ``[REDACTED]@``。

所有落盘 JSON/Markdown、CLI stdout、异常消息在离开进程前必须经过本模块。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

# 静态正则兜底（顺序无关，均独立匹配）
REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_\-\.]{6,}\b"), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"\bAIza[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (
        re.compile(
            r"(?i)(api[_-]?key|access[_-]?token|secret[_-]?key|authorization)\s*([:=])\s*"
            r"[\"']?[A-Za-z0-9_\-\.]{6,}[\"']?"
        ),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"[A-Za-z]:[/\\]Users[/\\][^/\\\s\"'<>|]+"), "[USER_HOME]"),
    (re.compile(r"/home/[^/\s\"'<>|]+"), "[USER_HOME]"),
    (re.compile(r"/Users/[^/\s\"'<>|]+"), "[USER_HOME]"),
    (
        re.compile(r"(\w+://)[^\s/@/:]+:[^\s/@]+@"),
        r"\1[REDACTED]@",
    ),
)

_ENV_SECRET_NAME_RE = re.compile(r"(?i)(API_KEY|SECRET|TOKEN|PASSWORD)$")


def collect_env_secrets() -> list[str]:
    """收集当前进程环境变量中疑似密钥的非空值（长度 ≥ 6 才收集，防误伤 ``true``/``1``）。"""
    secrets: list[str] = []
    for k, v in os.environ.items():
        if _ENV_SECRET_NAME_RE.search(k) and len(v.strip()) >= 6:
            secrets.append(v.strip())
    return secrets


def redact_text(text: str, extra_secrets: list[str] | None = None) -> str:
    """对任意文本执行密钥与用户目录隐私路径脱敏（三审 H3a 全仓统一入口）。"""
    cleaned = text
    # 1. 本机用户主目录（双形态，长串优先替换防部分前缀残留）
    home = Path.home()
    for home_variant in sorted({home.as_posix(), str(home)}, key=len, reverse=True):
        if home_variant:
            cleaned = cleaned.replace(home_variant, "[USER_HOME]")
    # 2. 环境变量密钥 + 显式传入密钥明文
    candidates = list(collect_env_secrets())
    if extra_secrets:
        candidates.extend(s.strip() for s in extra_secrets if s and len(s.strip()) >= 6)
    for secret in sorted(set(candidates), key=len, reverse=True):
        cleaned = cleaned.replace(secret, "[REDACTED]")
    # 3. 正则兜底
    for pattern, repl in REDACT_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def redact_obj(obj: Any, extra_secrets: list[str] | None = None) -> Any:
    """递归脱敏 dict/list/str 结构中的潜在密钥与隐私路径。"""
    if isinstance(obj, str):
        return redact_text(obj, extra_secrets)
    if isinstance(obj, dict):
        return {k: redact_obj(v, extra_secrets) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_obj(v, extra_secrets) for v in obj]
    return obj
