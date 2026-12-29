"""Phase 3 `lceda_cli` 扩展单测：format validate 解析 + headless 会话安全 + 真机门禁。

离线测试通过 monkeypatch 验证解析与会话安全契约（不调真机）；
``TestRealCli`` 组在检测到本机 lceda-pro 时执行真机 `format validate` 与
headless DRC 复核（Phase 3 硬门禁），未检测到时自动跳过保持 CI 全绿。
"""

from __future__ import annotations

import json

import pytest
from conftest import (
    build_case1,
    build_case2,
    make_chip,
    make_footprint_with_stencil,
    make_qfn56,
    make_rules,
    make_thermal_rule,
)

from pinseal.eda import lceda_cli, validate_format
from pinseal.eda.lceda_cli import (
    FormatValidateResult,
    assert_rules_readback,
    expected_from_inject,
    format_validate,
    run_headless_drc,
)
from pinseal.eda.project_builder import build_project
from pinseal.models import PowerTrackRule
from pinseal.solvers.stencil_thermal import solve_stencil, solve_thermal_vias
from pinseal.solvers.symbol_partition import build_symbol_layout

T = 1797000000000


# ---------------------------------------------------------------- 三审 H4：无头会话健壮性（离线）

class TestHeadlessSessionRobustness:
    def test_run_cli_wraps_non_dict_json(self, monkeypatch, tmp_path):
        """stdout 顶层 JSON 非 dict（list/字符串/数字）时安全包装为 _raw，绝不崩下游。"""
        f = tmp_path / "x.exe"
        f.write_bytes(b"")
        for raw in ('["a", "b"]', '"plain"', "42"):
            monkeypatch.setattr(
                lceda_cli.subprocess, "run",
                lambda *a, _raw=raw, **k: _fake_completed(_raw))
            res = lceda_cli.run_cli(f, ["doctor"])
            assert res["rc"] == 0
            assert isinstance(res["json"], dict) and "_raw" in res["json"]

    def test_detect_rejects_cmd_bat_shims_on_windows(self, monkeypatch):
        """Windows 下 PATH 命中 .cmd/.bat 垫片必须拒绝（真机契约仅对 .exe 验证）。"""
        import sys as _sys
        if _sys.platform != "win32":
            pytest.skip("仅 Windows 平台校验 .exe 后缀拒绝逻辑")
        monkeypatch.delenv("LCEDA_PRO_EXE", raising=False)
        monkeypatch.setattr(lceda_cli, "_COMMON_INSTALL_PATHS", ())
        monkeypatch.setattr(lceda_cli.shutil, "which", lambda _n: "C:/fake/lceda-pro.cmd")
        with pytest.raises(FileNotFoundError, match="垫片"):
            lceda_cli.detect_lceda_executable()

    def test_finally_close_failure_does_not_mask_business_error(self, monkeypatch, tmp_path):
        """close_session 抛异常时：closed=False、close_error 记录、主业务异常原样传播。"""
        monkeypatch.setattr(lceda_cli, "open_session", lambda *a, **k: "sess-1")
        monkeypatch.setattr(lceda_cli, "time", type("T", (), {"sleep": staticmethod(lambda s: None)}))

        def _fail_close(*a, **k):
            raise RuntimeError("close timed out")

        monkeypatch.setattr(lceda_cli, "close_session", _fail_close)

        def _fail_invoke(*a, **k):
            raise RuntimeError("PCB 文档未能就绪: injected")

        monkeypatch.setattr(lceda_cli, "invoke_js", _fail_invoke)
        with pytest.raises(RuntimeError, match="未能就绪"):
            run_headless_drc(tmp_path / "p.eprj3", pcb_uuid="abc")
        # open_session 被 mock，主异常必须未被 close 异常覆盖；closed 语义见下一用例

    def test_closed_strictly_requires_rc0_ok_true(self, monkeypatch, tmp_path):
        """closed 严格判定：rc==0 且 JSON dict 且 ok is True，否则 False 并记录 close_error。"""
        monkeypatch.setattr(lceda_cli, "open_session", lambda *a, **k: "sess-1")
        monkeypatch.setattr(lceda_cli, "time", type("T", (), {"sleep": staticmethod(lambda s: None)}))
        monkeypatch.setattr(lceda_cli, "invoke_js", lambda *a, **k: {"value": {"ready": True}})

        cases = [
            ({"rc": 1, "json": {"ok": True}, "stderr": ""}, False),
            ({"rc": 0, "json": {"ok": False}, "stderr": ""}, False),
            ({"rc": 0, "json": "not-a-dict", "stderr": ""}, False),
            ({"rc": 0, "json": None, "stderr": ""}, False),
            ({"rc": 0, "json": {"ok": True}, "stderr": ""}, True),
        ]
        for close_ret, expect_closed in cases:
            monkeypatch.setattr(lceda_cli, "close_session", lambda *a, _r=close_ret, **k: dict(_r))
            res = run_headless_drc(tmp_path / "p.eprj3", pcb_uuid="abc")
            assert res.closed is expect_closed
            assert (res.close_error != "") == (not expect_closed)

    def test_pcb_uuid_injected_as_json_string(self):
        """pcb_uuid 模板注入产出合法 JS 字符串字面量（防引号注入）。"""
        import json as _json
        rendered = lceda_cli._OPEN_DOC_CODE_TEMPLATE.replace(
            "{pcb_uuid}", _json.dumps('weird"uuid'))
        assert 'const pcb = "weird\\"uuid";' in rendered


def _fake_completed(raw: str):
    completed = lceda_cli.subprocess.CompletedProcess(args=["x"], returncode=0)
    completed.stdout = raw
    completed.stderr = ""
    return completed


# ---------------------------------------------------------------- 离线：解析契约


class TestFormatValidateParsing:
    def test_pass_when_top_and_value_ok(self, monkeypatch, tmp_path):
        f = tmp_path / "a.epcb2"
        f.write_text("x", encoding="utf-8")
        summary = {"error": 0, "warning": 0, "info": 1}
        monkeypatch.setattr(lceda_cli, "run_cli", lambda exe, args, timeout=120: {
            "rc": 0, "json": {"ok": True, "value": {
                "ok": True, "problems": [], "summary": summary}},
            "stderr": ""})
        res = format_validate(f, exe="unused.exe")
        assert isinstance(res, FormatValidateResult)
        assert res.passed and res.ok_top and res.ok_value
        assert res.problems == [] and res.summary == summary
        assert validate_format is format_validate

    def test_problems_field_takes_priority_over_errors(self, monkeypatch, tmp_path):
        f = tmp_path / "a.epcb2"
        f.write_text("x", encoding="utf-8")
        probs = [{"severity": "ERROR", "code": "DUPLICATE_ID"}]
        monkeypatch.setattr(lceda_cli, "run_cli", lambda exe, args, timeout=120: {
            "rc": 0, "json": {"ok": True, "value": {
                "ok": False, "problems": probs, "errors": [{"code": "OLD"}],
                "summary": {"error": 1}}},
            "stderr": ""})
        res = format_validate(f, exe="unused.exe")
        assert not res.passed and res.problems == probs and res.summary == {"error": 1}

    def test_fail_when_value_not_ok(self, monkeypatch, tmp_path):
        f = tmp_path / "a.epcb2"
        f.write_text("x", encoding="utf-8")
        problems = [{"severity": "ERROR", "type": "DATA_NOT_JSON", "line": 3,
                     "message": "bad json"}]
        monkeypatch.setattr(lceda_cli, "run_cli", lambda exe, args, timeout=120: {
            "rc": 0, "json": {"ok": True, "value": {"ok": False, "errors": problems}},
            "stderr": ""})
        res = format_validate(f, exe="unused.exe")
        # 顶层 ok=true 但 value.ok=false 仍判 FAIL（双检红线）
        assert not res.passed and res.ok_top and not res.ok_value
        assert res.problems == problems

    def test_fail_when_raw_non_json(self, monkeypatch, tmp_path):
        f = tmp_path / "a.epcb2"
        f.write_text("x", encoding="utf-8")
        monkeypatch.setattr(lceda_cli, "run_cli", lambda exe, args, timeout=120: {
            "rc": 1, "json": {"_raw": "boom"}, "stderr": "crash"})
        res = format_validate(f, exe="unused.exe")
        assert not res.passed and not res.ok_top and not res.ok_value
        assert res.stderr == "crash"

    def test_file_path_forwarded_posix(self, monkeypatch, tmp_path):
        f = tmp_path / "sub dir" / "a.epcb2"
        f.parent.mkdir()
        f.write_text("x", encoding="utf-8")
        seen: dict = {}

        def fake_run(exe, args, timeout=120):
            seen["args"] = args
            return {"rc": 0, "json": {"ok": True, "value": {"ok": True}}, "stderr": ""}

        monkeypatch.setattr(lceda_cli, "run_cli", fake_run)
        format_validate(f, exe="unused.exe")
        assert seen["args"][:3] == ["format", "validate", "--file"]
        assert "\\" not in seen["args"][3]  # 路径统一正斜杠（红线）


# ---------------------------------------------------------------- 离线：读回断言


def make_cfg(track=(19.685, 31.4961, 31.4961), diff_w=(9.8425, 9.8425, 9.8425),
             spacing=5.9055, tolerance=39.3701):
    return {"config": {"Physics": {
        "Track": {"VBUS_TRACK": {"form": {"data": {"1": {
            "minValue": track[0], "defaultValue": track[1], "maxValue": track[2]}}}}},
        "Differential Pair": {"USB_DIFF": {"form": {
            "strokeWidthTables": {"data": {"1": {
                "minValue": diff_w[0], "defaultValue": diff_w[1],
                "maxValue": diff_w[2]}}},
            "diffPairSpacingTables": {"data": {"1": {"minValue": spacing}}},
            "differentailPairLenTolerMax": tolerance}}}}}}


class TestRulesReadback:
    def test_expected_from_inject(self, tmp_path):
        result = build_case2(tmp_path)
        expected = expected_from_inject(result.rules)
        kinds = {e["kind"] for e in expected}
        assert kinds == {"TRACK", "DIFFER_ENTAIL"}
        diff = next(e for e in expected if e["kind"] == "DIFFER_ENTAIL")
        assert diff["name"] == "USB_DIFF"
        assert diff["spacing"] == pytest.approx(5.9055, abs=1e-3)

    def test_readback_pass(self):
        expected = [
            {"kind": "TRACK", "name": "VBUS_TRACK",
             "min": 19.685, "def": 31.4961, "max": 31.4961},
            {"kind": "DIFFER_ENTAIL", "name": "USB_DIFF",
             "width_min": 9.8425, "width_def": 9.8425, "width_max": 9.8425,
             "spacing": 5.9055, "tolerance": 39.3701},
        ]
        assert assert_rules_readback(make_cfg(), expected) == []

    def test_readback_detects_wrong_value(self):
        expected = [{"kind": "TRACK", "name": "VBUS_TRACK",
                     "min": 19.685, "def": 31.4961, "max": 31.4961}]
        problems = assert_rules_readback(make_cfg(track=(10, 20, 30)), expected)
        assert len(problems) == 1 and "VBUS_TRACK" in problems[0]

    def test_readback_detects_missing_rule(self):
        expected = [{"kind": "DIFFER_ENTAIL", "name": "NOPE",
                     "width_min": 1, "width_def": 1, "width_max": 1,
                     "spacing": 1, "tolerance": 1}]
        problems = assert_rules_readback(make_cfg(), expected)
        assert problems and "NOPE" in problems[0]


# ---------------------------------------------------------------- 离线：会话安全


class TestSessionSafety:
    def test_close_called_when_invoke_fails(self, monkeypatch, tmp_path):
        closed: list[str] = []
        monkeypatch.setattr(lceda_cli, "open_session",
                            lambda path, exe=None, timeout=300: "sess-1")
        monkeypatch.setattr(lceda_cli, "close_session",
                            lambda sid, exe=None, timeout=120: closed.append(sid))

        def boom(*a, **k):
            raise RuntimeError("invoke failed")

        monkeypatch.setattr(lceda_cli, "invoke_js", boom)
        with pytest.raises(RuntimeError):
            run_headless_drc(tmp_path / "p.eprj3", pcb_uuid="abc",
                             expected_rules=[], exe="x.exe")
        assert closed == ["sess-1"]  # finally 强制 --destroy

    def test_close_called_when_open_doc_not_ready(self, monkeypatch, tmp_path):
        closed: list[str] = []
        monkeypatch.setattr(lceda_cli, "open_session",
                            lambda path, exe=None, timeout=300: "sess-2")
        monkeypatch.setattr(lceda_cli, "close_session",
                            lambda sid, exe=None, timeout=120: closed.append(sid))
        monkeypatch.setattr(lceda_cli, "invoke_js", lambda *a, **k: {"value": {
            "opened": None, "ready": False, "pcbs": []}})
        with pytest.raises(RuntimeError, match="就绪"):
            run_headless_drc(tmp_path / "p.eprj3", pcb_uuid="abc",
                             expected_rules=[], exe="x.exe")
        assert closed == ["sess-2"]

    def test_no_session_no_close_call(self, monkeypatch, tmp_path):
        closed: list[str] = []
        monkeypatch.setattr(lceda_cli, "close_session",
                            lambda sid, exe=None, timeout=120: closed.append(sid))

        def fail_open(*a, **k):
            raise RuntimeError("no session id")

        monkeypatch.setattr(lceda_cli, "open_session", fail_open)
        with pytest.raises(RuntimeError):
            run_headless_drc(tmp_path / "p.eprj3", pcb_uuid="abc",
                             expected_rules=[], exe="x.exe")
        assert closed == []


# ---------------------------------------------------------------- 真机门禁


def _detect() -> str | None:
    try:
        return str(lceda_cli.detect_lceda_executable())
    except FileNotFoundError:
        return None


LCEDA_EXE = _detect()
requires_lceda = pytest.mark.skipif(
    LCEDA_EXE is None, reason="未找到 lceda-pro.exe（真机门禁在本机执行）")


class TestRealCli:
    @requires_lceda
    def test_format_validate_case1_case2_zero_error(self, tmp_path):
        """硬门禁：两套夹具工程 6 个容器文件 value.ok == true（0 ERROR）。"""
        checked: list[str] = []
        for build in (build_case1, build_case2):
            result = build(tmp_path)
            for path in (result.paths.esch2, result.paths.ecfg,
                         result.paths.epcb2):
                res = format_validate(path, exe=LCEDA_EXE)
                assert res.passed, (
                    f"{path} 未通过 format validate: "
                    f"{json.dumps(res.raw, ensure_ascii=False)[:2000]}")
                assert res.summary.get("error", 0) == 0
                checked.append(str(path))
        assert len(checked) == 6

    @requires_lceda
    def test_format_validate_duplicate_net_rules_zero_error(self, tmp_path):
        """真机回归：多规则引用同一网络（含 GND 撞散热过孔、电源撞差分）0 DUPLICATE_ID。"""
        chip = make_chip(make_qfn56())
        rules = make_rules(
            power_track_rules=[
                PowerTrackRule(net_pattern="GND", min_width_mm=0.4, default_width_mm=0.6,
                               max_current_a=2.0, evidence_page=60),
                PowerTrackRule(net_pattern="GND", min_width_mm=0.5, default_width_mm=0.8,
                               max_current_a=3.0, evidence_page=61),
                PowerTrackRule(net_pattern="P19", min_width_mm=0.25, default_width_mm=0.25,
                               max_current_a=0.5, evidence_page=62),
            ],
            thermal_via_rule=make_thermal_rule(),
        )
        chip = chip.model_copy(update={"rules": rules})
        symbol = build_symbol_layout(chip.pin_table, chip.part_number)
        stencil = solve_stencil(4.0, 4.0)
        footprint = make_footprint_with_stencil(make_qfn56(), (4.0, 4.0))
        footprint.thermal_vias = solve_thermal_vias(4.0, 4.0, make_thermal_rule(),
                                                    stencil=stencil)
        result = build_project(chip, footprint, symbol, tmp_path / "dup_nets", board_layers=2)
        for path in (result.paths.esch2, result.paths.ecfg, result.paths.epcb2):
            res = format_validate(path, exe=LCEDA_EXE)
            assert res.passed, (
                f"{path} 未通过 format validate: "
                f"{json.dumps(res.raw, ensure_ascii=False)[:2000]}")
            assert res.summary.get("error", 0) == 0

    @requires_lceda
    def test_headless_drc_case2_rules_readback(self, tmp_path):
        """真机 headless：差分对读回 + 注入规则逐值读回零偏差 + 会话关闭。"""
        result = build_case2(tmp_path)
        expected = expected_from_inject(result.rules)
        drc = run_headless_drc(result.paths.eprj3, pcb_uuid=result.uuids.pcb,
                               expected_rules=expected, exe=LCEDA_EXE)
        assert drc.closed, "会话未正常关闭（必须 --destroy）"
        assert drc.readback_problems == [], drc.readback_problems
        assert drc.diff_pairs == [{"name": "USB_DIFF", "positiveNet": "P19",
                                   "negativeNet": "P20"}]
        assert isinstance(drc.drc, list), f"DRC 未成功执行: {drc.drc}"
        assert isinstance(drc.rules_name, str) and "JLCPCB" in drc.rules_name
