"""Phase 0 验收测试：lceda-pro 探测与 `pinseal doctor` 命令。"""

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pinseal.cli import app
from pinseal.eda import lceda_cli
from pinseal.eda.lceda_cli import detect_lceda_executable, get_version_info

runner = CliRunner()


def _has_lceda() -> bool:
    try:
        detect_lceda_executable()
    except FileNotFoundError:
        return False
    return True


requires_lceda = pytest.mark.skipif(
    not _has_lceda(),
    reason="本机未安装嘉立创 EDA 专业版 lceda-pro，跳过真机探测测试",
)


@requires_lceda
def test_detect_lceda_executable_returns_existing_file():
    """本机实测：应能按 环境变量/PATH/常见路径 顺序找到真实 lceda-pro.exe。"""
    exe = detect_lceda_executable()
    assert exe.is_file(), f"探测到的 lceda-pro 不存在: {exe}"


def test_detect_lceda_executable_respects_env_override(tmp_path, monkeypatch):
    """LCEDA_PRO_EXE 环境变量应优先于 PATH 与内置候选路径。"""
    fake = tmp_path / "fake-lceda-pro.exe"
    fake.write_bytes(b"")
    monkeypatch.setenv("LCEDA_PRO_EXE", str(fake))
    assert detect_lceda_executable() == fake


def test_detect_lceda_executable_raises_when_env_missing(tmp_path, monkeypatch):
    """环境变量指向不存在文件时应抛 FileNotFoundError，而不是静默回退。"""
    monkeypatch.setenv("LCEDA_PRO_EXE", str(tmp_path / "no-such.exe"))
    with pytest.raises(FileNotFoundError):
        detect_lceda_executable()


def test_get_version_info_handles_timeout(monkeypatch):
    """subprocess 超时应被捕获并返回 version=None，而不是向上抛异常。"""

    def _raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="lceda-pro", timeout=30)

    monkeypatch.setattr(lceda_cli.subprocess, "run", _raise_timeout)
    info = get_version_info(Path("D:/Develop/Lceda-pro/lceda-pro.exe"))
    assert info["version"] is None
    assert info["returncode"] is None
    assert "超时" in info.get("error", "")


def test_get_version_info_keeps_stderr_on_failure(monkeypatch):
    """returncode != 0 时应保留截断后的 stderr 便于排查。"""

    def _fake_run(*args, **kwargs):
        result = subprocess.CompletedProcess(
            args=args[0] if args else ["lceda-pro"], returncode=3
        )
        result.stdout = ""
        result.stderr = "boom: sandbox denied"
        return result

    monkeypatch.setattr(lceda_cli.subprocess, "run", _fake_run)
    info = get_version_info(Path("D:/Develop/Lceda-pro/lceda-pro.exe"))
    assert info["returncode"] == 3
    assert info["version"] is None
    assert "sandbox denied" in info.get("stderr_excerpt", "")


def test_doctor_offline_without_lceda_returns_valid_json(monkeypatch):
    """无嘉立创客户端的 Linux/CI 环境下，`pinseal doctor` 仍应以 exit 0 输出合法 JSON。"""
    monkeypatch.delenv("LCEDA_PRO_EXE", raising=False)
    monkeypatch.setattr(lceda_cli, "_COMMON_INSTALL_PATHS", ())
    monkeypatch.setattr(lceda_cli.shutil, "which", lambda _name: None)

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)

    assert report["python"], "缺少 Python 版本"
    assert report["dependencies"]["typer"], "typer 版本缺失"
    assert report["dependencies"]["pyyaml"], "pyyaml 版本缺失"
    assert report["lceda"]["executable"] is None
    assert report["lceda"].get("error"), report["lceda"]


@requires_lceda
def test_doctor_outputs_valid_json():
    """本机实测：`pinseal doctor` 应以 exit code 0 输出可解析的 JSON 环境报告并探测到真实版本。"""
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)

    assert report["python"], "缺少 Python 版本"
    assert report["dependencies"]["typer"], "typer 版本缺失"
    assert report["dependencies"]["pyyaml"], "pyyaml 版本缺失"
    assert report["lceda"], "lceda 探测结果缺失"

    assert report["lceda"].get("executable"), report["lceda"]
    assert report["lceda"].get("returncode") == 0, report["lceda"]
    assert report["lceda"].get("version"), report["lceda"]
