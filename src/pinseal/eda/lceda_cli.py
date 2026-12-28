"""lceda-pro.exe 只读探测（Phase 0 最小实现）。

本模块只做可执行文件探测与版本解析，不写任何工程文件。
调用约定遵守方案 2.2 第 8 条红线：
- 必须用 ``subprocess.run([...], capture_output=True, text=True, encoding="utf-8")``，
  严禁 PowerShell 管道拼接抓 stdout；
- 传给 lceda-pro 的路径统一使用正斜杠 ``/``。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

# Windows 常见安装路径（按优先级排列；末位为本机实测路径）
_COMMON_INSTALL_PATHS: tuple[Path, ...] = (
    Path("C:/Program Files/LCEDA/lceda-pro/lceda-pro.exe"),
    Path("C:/Program Files (x86)/LCEDA/lceda-pro/lceda-pro.exe"),
    Path.home() / "AppData/Local/Programs/lceda-pro/lceda-pro.exe",
    Path("D:/Develop/Lceda-pro/lceda-pro.exe"),  # 本机实测路径（嘉立创EDA专业版 4.1.140）
)

# 匹配 4.1.140 / 4.1.140.8cc86230 这类版本号
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:[.\-_][0-9A-Za-z]+)*")

_SUBPROCESS_TIMEOUT_SECONDS = 30


def detect_lceda_executable() -> Path:
    """按 LCEDA_PRO_EXE 环境变量 → PATH → 常见安装路径的顺序探测 lceda-pro.exe。"""
    env_exe = os.environ.get("LCEDA_PRO_EXE")
    if env_exe:
        candidate = Path(env_exe)
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"LCEDA_PRO_EXE 指向的文件不存在: {candidate}")

    which_hit = shutil.which("lceda-pro")
    if which_hit:
        return Path(which_hit)

    for candidate in _COMMON_INSTALL_PATHS:
        if candidate.is_file():
            return candidate

    raise FileNotFoundError(
        "未找到 lceda-pro.exe：请设置环境变量 LCEDA_PRO_EXE 指向嘉立创EDA专业版可执行文件"
    )


def get_version_info(exe: Path | None = None) -> dict:
    """调用 ``lceda-pro --help`` 并解析版本号（捕获 stdout/stderr，不混用 shell）。"""
    if exe is None:
        exe = detect_lceda_executable()

    try:
        completed = subprocess.run(
            [str(exe).replace("\\", "/"), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            check=False,  # 非零退出码由调用方按 dict 结果处理，不抛 CalledProcessError
        )
    except subprocess.TimeoutExpired:
        return {"version": None, "returncode": None, "error": "调用超时（30s）"}

    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    # stdout 优先，stderr 兜底（避免帮助横幅之外的版本串误配）
    match = _VERSION_RE.search(stdout) or _VERSION_RE.search(stderr)
    info: dict = {
        "version": match.group(0) if match else None,
        "returncode": completed.returncode,
    }
    if completed.returncode != 0:
        info["stderr_excerpt"] = stderr.strip()[:500]
    if not match:
        info["hint"] = "未在 --help 输出中匹配到版本号，请人工核对"
    return info
