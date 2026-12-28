"""PinSeal 统一命令行入口。"""

from __future__ import annotations

import json
import sys
from importlib import metadata

import typer

from pinseal.eda.lceda_cli import detect_lceda_executable, get_version_info

app = typer.Typer(
    help="PinSeal 芯印：芯片手册零容错建库与规则 Agent",
    no_args_is_help=True,
)

# 关键依赖版本一览（doctor 报告用，缺失时记为 null）
KEY_DEPENDENCIES = (
    "pydantic",
    "pymupdf",
    "jinja2",
    "openai",
    "httpx",
    "jsonschema",
    "typer",
)


@app.callback()
def main() -> None:
    """PinSeal 根命令（显式 callback 使 typer 保持多命令模式，`pinseal doctor` 才能按子命令调用）。"""


@app.command()
def doctor() -> None:
    """输出环境自检 JSON（Python 版本、lceda-pro 探测结果、关键依赖版本）。"""
    report: dict = {
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "pinseal_version": metadata.version("pinseal"),
        "lceda": {},
        "dependencies": {},
    }
    try:
        exe = detect_lceda_executable()
        report["lceda"] = {"executable": str(exe).replace("\\", "/"), **get_version_info(exe)}
    except FileNotFoundError as exc:
        report["lceda"] = {"executable": None, "error": str(exc)}

    for pkg in KEY_DEPENDENCIES:
        try:
            report["dependencies"][pkg] = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            report["dependencies"][pkg] = None

    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":  # pragma: no cover
    app()
