"""Phase 4 端到端 CLI 测试：`build-from-ir` / `build` / `verify` 与退出码 0/2/3 硬契约。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import (
    make_chip,
    make_lqfp48,
    make_qfn56,
    make_rules,
    make_thermal_rule,
    write_truth_json,
)
from test_pdf_locator import _make_mock_client, make_synthetic_datasheet
from typer.testing import CliRunner

from pinseal import cli as cli_mod
from pinseal.cli import app
from pinseal.eda import lceda_cli
from pinseal.eda.units import mm_to_mil, round_mil

runner = CliRunner()


def _has_dirty_eda_files(out_dir: Path) -> list[Path]:
    return [
        p for p in out_dir.rglob("*")
        if p.is_file() and p.suffix in (".eprj3", ".esch2", ".epcb2", ".ecfg")
    ]


def _report_has_code(out_dir: Path, code: str) -> bool:
    """读取输出目录的 verification_report.json，判断是否包含指定问题码。"""
    report_path = out_dir / "verification_report.json"
    if not report_path.is_file():
        return False
    data = json.loads(report_path.read_text(encoding="utf-8"))
    return any(i.get("code") == code for i in data.get("issues", []))


def _write_ir(path: Path, chip) -> Path:
    path.write_text(chip.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    return path


# ---------------------------------------------------------------- build-from-ir（全离线）


class TestBuildFromIrCli:
    def test_case1_and_case2_pass_exit_0(self, tmp_path):
        # Case 1: LQFP-48
        ir1 = _write_ir(tmp_path / "case1.json", make_chip(make_lqfp48()))
        out1 = tmp_path / "out1"
        res1 = runner.invoke(app, ["build-from-ir", "--ir", str(ir1), "--out", str(out1), "--layers", "2"])
        assert res1.exit_code == 0, res1.output
        data1 = json.loads(res1.output)
        assert data1["status"] == "PASSED" and data1["exit_code"] == 0
        assert Path(data1["eprj3"]).is_file()
        assert (out1 / "verification_report.json").is_file()
        assert (out1 / "chip_spec_ir.json").is_file()

        # Case 2: QFN-56 + EPAD + 全套规则
        chip2 = make_chip(make_qfn56())
        chip2 = chip2.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        ir2 = _write_ir(tmp_path / "case2.json", chip2)
        out2 = tmp_path / "out2"
        res2 = runner.invoke(app, ["build-from-ir", "--ir", str(ir2), "--out", str(out2), "--layers", "4"])
        assert res2.exit_code == 0, res2.output
        data2 = json.loads(res2.output)
        assert Path(data2["eprj3"]).is_file()
        manifest = json.loads(Path(data2["manifest"]).read_text(encoding="utf-8"))
        t2_vias = next(e for e in manifest["tier2_geometry"] if e["kind"] == "THERMAL_VIAS")
        assert t2_vias["board_layers"] == 4 and t2_vias["count"] == 4

    def test_dry_run_writes_no_eprj3(self, tmp_path):
        ir = _write_ir(tmp_path / "case1.json", make_chip(make_lqfp48()))
        out = tmp_path / "dry"
        res = runner.invoke(app, ["build-from-ir", "--ir", str(ir), "--out", str(out), "--dry-run"])
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "DRY_RUN_PASSED"
        assert _has_dirty_eda_files(out) == []

    def test_l1_hard_halt_exit_2_and_zero_dirty_files(self, tmp_path):
        # 构造缺脚 + 重脚的坏 IR（V1/V2 L1 硬熔断）
        chip = make_chip(make_lqfp48())
        bad_pins = chip.pin_table.pins[:-1]  # 缺第 48 脚
        bad_chip = chip.model_copy(update={
            "pin_table": chip.pin_table.model_copy(update={"pins": bad_pins}),
        })
        ir = _write_ir(tmp_path / "bad.json", bad_chip)
        out = tmp_path / "halted"
        res = runner.invoke(app, ["build-from-ir", "--ir", str(ir), "--out", str(out)])
        assert res.exit_code == 2, res.output
        data = json.loads(res.output)
        assert data["status"] == "HARD_HALTED" and data["exit_code"] == 2
        assert any(e["code"] == "V1_PIN_COUNT_MISMATCH" for e in data["errors"])
        # 红线：L1 熔断绝不能产生任何 .eprj3 / .esch2 / .epcb2 / .ecfg 脏文件
        assert _has_dirty_eda_files(out) == []
        assert not (out / "rules_manifest.json").exists()

    def test_l2_soft_halt_exit_3_then_resolve_to_exit_0(self, tmp_path):
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        # 普通 IO 脚 2 名称差异：IR="P2" vs 真值="PA0_ALT" → L2 REVIEW_REQUIRED
        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        out = tmp_path / "review"

        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--truth", str(truth),
        ])
        assert res.exit_code == 3, res.output
        data = json.loads(res.output)
        assert data["status"] == "REVIEW_REQUIRED" and data["exit_code"] == 3
        assert _has_dirty_eda_files(out) == []

        # 读取导出的 pending_review.json，人工签字填写后传 --resolve 放行
        pending_path = Path(data["pending_review_path"])
        assert pending_path.is_file()
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
        assert pending["adjudications"][0]["pin_or_field"] == "2"
        pending["adjudications"][0]["chosen_value"] = "PA0_ALT"
        pending["adjudications"][0]["reviewer_note"] = "工程师人工核对 DS12589 第 34 页确认"
        resolved_file = tmp_path / "adjudications.json"
        resolved_file.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")

        out_ok = tmp_path / "resolved_out"
        res2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out_ok),
            "--truth", str(truth), "--resolve", str(resolved_file), "--layers", "2",
        ])
        assert res2.exit_code == 0, res2.output
        data2 = json.loads(res2.output)
        assert data2["status"] == "PASSED" and Path(data2["eprj3"]).is_file()
        # 验证签字后的引脚名确实回写到了落盘符号 .esch2 中
        esch2_text = (out_ok / "sch" / "Schematic1" / "P1.esch2").read_text(encoding="utf-8")
        assert '"PA0_ALT"' in esch2_text

    def test_l2_blank_chosen_value_pending_review_never_releases(self, tmp_path):
        """回归测试：未填写 chosen_value 的 pending_review.json 原样传 --resolve 绝不可放行落盘。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        out = tmp_path / "review_raw"

        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--truth", str(truth),
        ])
        assert res.exit_code == 3
        pending_path = out / "pending_review.json"
        assert pending_path.is_file()

        # 未填写任何 chosen_value 直接回传 --resolve → 必须继续 Exit Code 3 且 0 脏文件
        out_retry = tmp_path / "review_unfilled"
        res2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out_retry),
            "--truth", str(truth), "--resolve", str(pending_path),
        ])
        assert res2.exit_code == 3, res2.output
        assert json.loads(res2.output)["status"] == "REVIEW_REQUIRED"
        assert _has_dirty_eda_files(out_retry) == []

    # --------------------------------------------- 四审 #6：非空复用目录熔断清理

    def test_l1_halt_purges_preexisting_stale_eda_files(self, tmp_path):
        """四审 #6：非空复用目录预置旧 .eprj3 工程 → L1 熔断 Exit 2 → 历史 EDA 文件全被清除。"""
        chip = make_chip(make_lqfp48())
        ir_ok = _write_ir(tmp_path / "ok.json", chip)
        out = tmp_path / "reuse_l1"
        res0 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir_ok), "--out", str(out), "--layers", "2",
        ])
        assert res0.exit_code == 0, res0.output
        stale = _has_dirty_eda_files(out)
        assert stale, "预置阶段必须已产出旧工程文件"
        assert (out / "rules_manifest.json").is_file()

        # 第二次换缺脚坏 IR（V1 L1 熔断）→ 预置的历史工程文件必须被清空
        bad_pins = chip.pin_table.pins[:-1]
        bad_chip = chip.model_copy(update={
            "pin_table": chip.pin_table.model_copy(update={"pins": bad_pins}),
        })
        ir_bad = _write_ir(tmp_path / "bad.json", bad_chip)
        res = runner.invoke(app, ["build-from-ir", "--ir", str(ir_bad), "--out", str(out)])
        assert res.exit_code == 2, res.output
        assert json.loads(res.output)["status"] == "HARD_HALTED"
        assert _has_dirty_eda_files(out) == [], "熔断后旧 .eprj3/.esch2/.epcb2/.ecfg 必须被清除"
        assert not (out / "rules_manifest.json").exists()
        # 报告类产物保留供排障
        assert (out / "verification_report.json").is_file()
        assert (out / "audit_report.html").is_file()

    def test_l2_halt_purges_preexisting_stale_eda_files(self, tmp_path):
        """四审 #6：非空复用目录 → L2 软熔断 Exit 3 → 历史 EDA 文件清除且 pending_review 导出。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        out = tmp_path / "reuse_l2"
        res0 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--layers", "2",
        ])
        assert res0.exit_code == 0, res0.output

        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--truth", str(truth),
        ])
        assert res.exit_code == 3, res.output
        assert _has_dirty_eda_files(out) == [], "L2 暂停后旧工程文件必须被清除"
        assert not (out / "rules_manifest.json").exists()
        assert (out / "pending_review.json").is_file()
        assert (out / "audit_report.html").is_file()

    def test_validation_halt_purges_preexisting_stale_eda_files(self, tmp_path):
        """四审 #6：Validation 熔断（非法公差 IR）同样清除非空目录中的历史 EDA 工程文件。"""
        chip = make_chip(make_lqfp48())
        ir_ok = _write_ir(tmp_path / "ok.json", chip)
        out = tmp_path / "reuse_val"
        res0 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir_ok), "--out", str(out), "--layers", "2",
        ])
        assert res0.exit_code == 0, res0.output

        raw = json.loads(chip.model_dump_json())
        raw["package"]["body_x"] = {"min_mm": 8.0, "nom_mm": 7.0, "max_mm": 6.0}
        ir_bad = tmp_path / "invalid_tol.json"
        ir_bad.write_text(json.dumps(raw), encoding="utf-8")
        res = runner.invoke(app, ["build-from-ir", "--ir", str(ir_bad), "--out", str(out)])
        assert res.exit_code == 2, res.output
        assert _has_dirty_eda_files(out) == []
        assert not (out / "rules_manifest.json").exists()
        assert (out / "audit_report.html").is_file()

    # --------------------------------- 四审 #8：L2 裁决候选值白名单（防橡皮章）

    def test_pending_review_records_candidates_whitelist(self, tmp_path):
        """四审 #8：pending_review.json 必须显式记录双通道候选值 candidates。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        out = tmp_path / "cand_out"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--truth", str(truth),
        ])
        assert res.exit_code == 3, res.output
        pending = json.loads((out / "pending_review.json").read_text(encoding="utf-8"))
        item = pending["adjudications"][0]
        assert item["pin_or_field"] == "2"
        assert sorted(item["candidates"]) == ["P2", "PA0_ALT"]

    def test_l2_chosen_value_outside_candidates_rejected(self, tmp_path):
        """四审 #8：chosen_value 不在候选值白名单且无 allow_custom → 绝不放行、绝不改名。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        out = tmp_path / "reject_out"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--truth", str(truth),
        ])
        assert res.exit_code == 3, res.output

        resolve_file = tmp_path / "bad_resolve.json"
        resolve_file.write_text(json.dumps({
            "adjudications": [{
                "pin_or_field": "2",
                "chosen_value": "GPIO_MADE_UP",
                "reviewer_note": "任意填写一个不在候选值内的垃圾值",
            }],
        }, ensure_ascii=False), encoding="utf-8")
        out2 = tmp_path / "reject_release"
        res2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out2),
            "--truth", str(truth), "--resolve", str(resolve_file), "--layers", "2",
        ])
        assert res2.exit_code == 3, res2.output
        data2 = json.loads(res2.output)
        assert data2["status"] == "REVIEW_REQUIRED"
        assert any(i["code"] == "ADJUDICATION_REJECTED" for i in data2["review_items"]) or \
            _report_has_code(out2, "ADJUDICATION_REJECTED")
        assert _has_dirty_eda_files(out2) == [], "被拒绝的裁决绝不放行落盘"
        # 引脚名绝不被改写为白名单外的值
        saved_ir = json.loads((out2 / "chip_spec_ir.json").read_text(encoding="utf-8")) \
            if (out2 / "chip_spec_ir.json").is_file() else None
        if saved_ir is not None:
            pin2 = next(p for p in saved_ir["pin_table"]["pins"] if p["number"] == "2")
            assert pin2["name"] == "P2"

    def test_l2_allow_custom_requires_nonempty_note(self, tmp_path):
        """四审 #8：allow_custom=true 但 reviewer_note 为空 → 拒绝放行（Exit 3）。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        resolve_file = tmp_path / "custom_no_note.json"
        resolve_file.write_text(json.dumps({
            "adjudications": [{
                "pin_or_field": "2",
                "chosen_value": "PA2_MANUAL",
                "reviewer_note": "",
                "allow_custom": True,
            }],
        }, ensure_ascii=False), encoding="utf-8")
        out = tmp_path / "custom_no_note_out"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out),
            "--truth", str(truth), "--resolve", str(resolve_file), "--layers", "2",
        ])
        assert res.exit_code == 3, res.output
        assert _report_has_code(out, "ADJUDICATION_REJECTED")
        assert _has_dirty_eda_files(out) == []

    def test_l2_allow_custom_releases_custom_third_value(self, tmp_path):
        """四审 #8：双通道皆错时，allow_custom=true + 非空备注的合法自定义值可放行并改名落盘。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        resolve_file = tmp_path / "custom_ok.json"
        resolve_file.write_text(json.dumps({
            "adjudications": [{
                "pin_or_field": "2",
                "chosen_value": "PA2_BOARD_REV2",
                "reviewer_note": "两通道皆错：实为板卡自定义网络 PA2_BOARD_REV2，工程师李四签字",
                "allow_custom": True,
            }],
        }, ensure_ascii=False), encoding="utf-8")
        out = tmp_path / "custom_ok_out"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out),
            "--truth", str(truth), "--resolve", str(resolve_file), "--layers", "2",
        ])
        assert res.exit_code == 0, res.output
        esch2_text = (out / "sch" / "Schematic1" / "P1.esch2").read_text(encoding="utf-8")
        assert '"PA2_BOARD_REV2"' in esch2_text

    def test_l2_custom_reserved_power_name_rejected(self, tmp_path):
        """四审 #8：allow_custom 自定义值撞电源/地保留名（如 GND）→ 拒绝放行。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        resolve_file = tmp_path / "custom_gnd.json"
        resolve_file.write_text(json.dumps({
            "adjudications": [{
                "pin_or_field": "2",
                "chosen_value": "gnd",
                "reviewer_note": "试图把普通 IO 改成电源保留名，必须被拒绝",
                "allow_custom": True,
            }],
        }, ensure_ascii=False), encoding="utf-8")
        out = tmp_path / "custom_gnd_out"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out),
            "--truth", str(truth), "--resolve", str(resolve_file), "--layers", "2",
        ])
        assert res.exit_code == 3, res.output
        assert _report_has_code(out, "ADJUDICATION_REJECTED")
        assert _has_dirty_eda_files(out) == []

    def test_l2_custom_power_collision_recheck_halts_exit_2(self, tmp_path):
        """四审 #8：白名单漏网的自定义名（如 "VDDX"，电源前缀）经改名后复验被 L1 拦截 Exit 2。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        resolve_file = tmp_path / "custom_vddx.json"
        resolve_file.write_text(json.dumps({
            "adjudications": [{
                "pin_or_field": "2",
                "chosen_value": "VDDX",
                "reviewer_note": "误把普通 IO 改成电源前缀命名，复验必须硬熔断拦截",
                "allow_custom": True,
            }],
        }, ensure_ascii=False), encoding="utf-8")
        out = tmp_path / "custom_vddx_out"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out),
            "--truth", str(truth), "--resolve", str(resolve_file), "--layers", "2",
        ])
        assert res.exit_code == 2, res.output
        data = json.loads(res.output)
        assert data["status"] == "HARD_HALTED"
        assert any(e["code"] == "V3_POWER_OR_TRUTH_CONFLICT" for e in data["errors"])
        assert _has_dirty_eda_files(out) == []

    def test_l2_resolve_with_stale_out_dir_purges_then_passes(self, tmp_path):
        """四审 #6 + #8 组合：L2 --resolve 放行重跑同一非空目录 → 历史脏文件清除且正常落盘。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        truth = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "PA0_ALT"})
        out = tmp_path / "reuse_resolve"
        # ① 预置旧工程（无 truth 直接通过）
        res0 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--layers", "2",
        ])
        assert res0.exit_code == 0, res0.output
        # ② L2 暂停（清空旧工程并导出 pending_review）
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--truth", str(truth),
        ])
        assert res.exit_code == 3, res.output
        # ③ 同目录 --resolve 白名单候选值放行
        pending = json.loads((out / "pending_review.json").read_text(encoding="utf-8"))
        pending["adjudications"][0]["chosen_value"] = "PA0_ALT"
        pending["adjudications"][0]["reviewer_note"] = "核对原厂手册确认 PA0_ALT 为准"
        resolve_file = tmp_path / "adj_ok.json"
        resolve_file.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
        res2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out),
            "--truth", str(truth), "--resolve", str(resolve_file), "--layers", "2",
        ])
        assert res2.exit_code == 0, res2.output
        assert Path(json.loads(res2.output)["eprj3"]).is_file()

    def test_offline_build_from_ir_exempt_but_annotated(self, tmp_path):
        """四审 #7：离线 build-from-ir 豁免覆盖率门禁，但报告必须标注"离线/未经提取验证"。"""
        chip = make_chip(make_lqfp48())
        ir = _write_ir(tmp_path / "case1.json", chip)
        out = tmp_path / "offline_annotated"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--layers", "2",
        ])
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["channel_b_mode"] == "offline_ir"
        assert data["channel_b_coverage"] is None
        assert data["channel_b_degraded"] is False
        saved_report = json.loads(
            (out / "verification_report.json").read_text(encoding="utf-8"))
        note = [i for i in saved_report["issues"] if i["code"] == "CHANNEL_B_OFFLINE"]
        assert note and note[0]["severity"] == "INFO"
        assert "离线" in note[0]["message"] and "未经提取验证" in note[0]["message"]
        # 即便传入部分真值，离线路径也不触发覆盖率门禁（V3 真值比对照常执行）
        truth = write_truth_json(tmp_path / "partial_truth.json",
                                 {"1": "VBAT", "2": "PA0_ALT"})
        out2 = tmp_path / "offline_partial_truth"
        res2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out2),
            "--truth", str(truth), "--layers", "2",
        ])
        assert res2.exit_code == 3, res2.output  # 既有 L2 IO 拼写差异（非覆盖率门禁）
        data2 = json.loads(res2.output)
        assert data2["channel_b_mode"] == "offline_ir"
        assert not any(i["code"] == "V3_CHANNEL_B_DEGRADED"
                       for i in data2["review_items"])

    def test_unknown_rule_pin_halts_exit_2_with_zero_dirty_files(self, tmp_path):
        """回归测试：规则引用不存在引脚须在 cross_check 触发 L1 硬熔断，绝不写出半成品 .esch2。"""
        from pinseal.models import DiffPairRule

        chip = make_chip(make_qfn56())
        bad_rules = make_rules(diff_pair_rules=[DiffPairRule(
            pair_name="USB_DIFF", pos_pin="NO_SUCH_PIN", neg_pin="20",
            impedance_ohm=90, trace_width_mm=0.25, spacing_mm=0.15,
            max_skew_mm=1.0, evidence_page=80,
        )])
        chip = chip.model_copy(update={"rules": bad_rules})
        ir = _write_ir(tmp_path / "bad_rule_pin.json", chip)
        out = tmp_path / "halted_rule_pin"

        res = runner.invoke(app, ["build-from-ir", "--ir", str(ir), "--out", str(out)])
        assert res.exit_code == 2, res.output
        data = json.loads(res.output)
        assert data["status"] == "HARD_HALTED"
        assert any(e["code"] == "V3_RULE_PIN_UNKNOWN" for e in data["errors"])
        assert _has_dirty_eda_files(out) == []

    def test_rule_pin_name_normalized_to_number(self, tmp_path):
        """回归测试：规则误填唯一引脚名（如 P19/P20）自动归一化为引脚号并正常通过。"""
        from pinseal.models import DiffPairRule

        chip = make_chip(make_qfn56())
        named_rules = make_rules(diff_pair_rules=[DiffPairRule(
            pair_name="USB_DIFF", pos_pin="P19", neg_pin="P20",
            impedance_ohm=90, trace_width_mm=0.25, spacing_mm=0.15,
            max_skew_mm=1.0, evidence_page=80,
        )])
        chip = chip.model_copy(update={"rules": named_rules})
        ir = _write_ir(tmp_path / "named_rule_pin.json", chip)
        out = tmp_path / "norm_ok"

        res = runner.invoke(app, ["build-from-ir", "--ir", str(ir), "--out", str(out), "--layers", "2"])
        assert res.exit_code == 0, res.output
        saved_ir = json.loads((out / "chip_spec_ir.json").read_text(encoding="utf-8"))
        diff = saved_ir["rules"]["diff_pair_rules"][0]
        assert diff["pos_pin"] == "19" and diff["neg_pin"] == "20"

    def test_invalid_ir_schema_halts_exit_2_without_traceback(self, tmp_path):
        """回归测试：非法物理公差 JSON（min_mm > max_mm）收敛为结构化 JSON + Exit 2，零脏文件。"""
        raw = json.loads(make_chip(make_lqfp48()).model_dump_json())
        raw["package"]["body_x"] = {"min_mm": 8.0, "nom_mm": 7.0, "max_mm": 6.0}
        ir = tmp_path / "invalid_tol.json"
        ir.write_text(json.dumps(raw), encoding="utf-8")
        out = tmp_path / "invalid_out"

        res = runner.invoke(app, ["build-from-ir", "--ir", str(ir), "--out", str(out)])
        assert res.exit_code == 2, res.output
        data = json.loads(res.output)
        assert data["status"] == "HARD_HALTED" and data["exit_code"] == 2
        assert _has_dirty_eda_files(out) == []

    def test_validate_failure_json_status_consistent_and_keeps_stderr(self, monkeypatch, tmp_path):
        """回归测试：--validate 失败时 JSON 不得自相矛盾报 PASSED，且保留 stderr/error。"""
        from pinseal.eda.lceda_cli import FormatValidateResult

        ir = _write_ir(tmp_path / "case1.json", make_chip(make_lqfp48()))
        out = tmp_path / "val_fail"
        monkeypatch.setattr(cli_mod, "detect_lceda_executable", lambda: Path("fake.exe"))
        monkeypatch.setattr(
            cli_mod,
            "format_validate",
            lambda path, exe=None, timeout=180: FormatValidateResult(
                file_path=str(path), returncode=3, ok_top=False, ok_value=False,
                problems=[], raw={"ok": False, "error": {"code": "FS_ERROR"}},
                summary={}, stderr="FS_ERROR: permission denied",
            ),
        )
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--layers", "2", "--validate",
        ])
        assert res.exit_code == 2, res.output
        data = json.loads(res.output)
        assert data["status"] == "FORMAT_VALIDATE_FAILED"
        assert data["exit_code"] == 2
        first_file = data["format_validate"]["files"][0]
        assert first_file["stderr"] == "FS_ERROR: permission denied"
        assert first_file["error"] == {"code": "FS_ERROR"}
        # 三审 H2b：Exit-2 零脏文件契约——本次生成的 EDA 残件必须被清理，
        # payload 的 eprj3/manifest 指针置空，报告类产物（audit/IR）保留供排障。
        assert _has_dirty_eda_files(out) == [], "校验失败后不得残留 .eprj3/.esch2/.epcb2/.ecfg"
        assert data["eprj3"] == "" and data["manifest"] == ""
        assert Path(data["audit_report"]).is_file()
        assert Path(data["ir_path"]).is_file()

    def test_validate_skipped_without_lceda_reports_skipped_no_cli(self, monkeypatch, tmp_path):
        """三审 H2c：缺客户端显式 --validate 时绝不静默判绿——
        build 返回 PASSED_NO_CLI_VALIDATION_SKIPPED + format_validate.status=SKIPPED_NO_CLI，
        verify 返回 status=SKIPPED_NO_CLI（exit 0，不阻断离线流程但诚实标注）。"""
        def _raise_no_client():
            raise FileNotFoundError("未找到 lceda-pro.exe")

        monkeypatch.setattr(cli_mod, "detect_lceda_executable", _raise_no_client)
        ir = _write_ir(tmp_path / "case1.json", make_chip(make_lqfp48()))
        out = tmp_path / "skip_out"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--layers", "2", "--validate",
        ])
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["status"] == "PASSED_NO_CLI_VALIDATION_SKIPPED"
        assert data["format_validate"]["status"] == "SKIPPED_NO_CLI"
        assert "passed" not in data["format_validate"], "缺客户端不得写 passed=True 混淆视听"
        # 工程仍正常落盘（跳过校验 ≠ 校验失败）
        assert Path(data["eprj3"]).is_file()

        v_res = runner.invoke(app, ["verify", "--eprj3", str(out)])
        assert v_res.exit_code == 0, v_res.output
        v_data = json.loads(v_res.output)
        assert v_data["status"] == "SKIPPED_NO_CLI"
        assert v_data["format_validate"]["status"] == "SKIPPED_NO_CLI"
        assert "passed" not in v_data["format_validate"]


# ---------------------------------------------------------------- build（模拟 PDF + mock LLM）


class TestBuildFromPdfCli:
    def test_build_missing_api_key_fails_cleanly(self, monkeypatch, tmp_path):
        monkeypatch.delenv("PINSEAL_API_KEY", raising=False)
        pdf = make_synthetic_datasheet(tmp_path / "stm32.pdf", filler_pages=1)
        res = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "STM32G431CBT6",
            "--package", "LQFP-48", "--out", str(tmp_path / "out"),
        ])
        assert res.exit_code == 1
        assert "PINSEAL_API_KEY" in res.output

    def test_build_end_to_end_with_mocked_llm_pass_and_halt(self, monkeypatch, tmp_path):
        pdf = make_synthetic_datasheet(tmp_path / "stm32.pdf", filler_pages=2)
        base_chip = make_chip(make_lqfp48())
        # 对齐合成 PDF 引脚表：脚 5=VDD、脚 6=VSS
        synced_pins = [
            p.model_copy(update={"name": "VDD", "electrical_type": "POWER_IN", "bank": "POWER"})
            if p.number == "5"
            else p.model_copy(update={"name": "VSS", "electrical_type": "GND", "bank": "POWER"})
            if p.number == "6"
            else p
            for p in base_chip.pin_table.pins
        ]
        chip = base_chip.model_copy(
            update={"pin_table": base_chip.pin_table.model_copy(update={"pins": synced_pins})},
        )

        monkeypatch.setenv("PINSEAL_API_KEY", "test-mock-key")
        monkeypatch.setenv("PINSEAL_MODEL", "mock-llm")
        monkeypatch.delenv("PINSEAL_CHANNEL_B_API_KEY", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)

        # 场景 1：通道 A 全对但确定性通道 B 仅覆盖 6/48 脚 → 四审 #7 覆盖率门禁 L2 Exit 3
        def _fresh_mock() -> None:
            mock, _ = _make_mock_client([
                chip.pin_table.model_dump_json(),
                chip.package.model_dump_json(),
                chip.rules.model_dump_json(),
            ])
            monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mock)

        _fresh_mock()
        out_ok = tmp_path / "pdf_ok"
        res = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "STM32G431CBT6",
            "--package", "LQFP-48", "--out", str(out_ok), "--layers", "2",
        ])
        assert res.exit_code == 3, res.output
        data = json.loads(res.output)
        assert data["status"] == "REVIEW_REQUIRED"
        assert data["channel_b_mode"] == "deterministic_table"
        assert data["ingest"]["total_tokens"] == 600
        assert _has_dirty_eda_files(out_ok) == [], "L2 暂停绝不落盘 .eprj3"
        # 覆盖率数值落 CLI JSON 与报告
        assert data["channel_b_coverage"] is not None and data["channel_b_coverage"] < 1.0
        assert data["channel_b_degraded"] is True
        gate = [i for i in data["review_items"] if i["code"] == "V3_CHANNEL_B_DEGRADED"]
        assert gate and gate[0]["candidates"] == ["ACK_CHANNEL_B_DEGRADED"]
        # pending_review.json 含 ACK 签字项与固定签字串说明
        pending = json.loads((out_ok / "pending_review.json").read_text(encoding="utf-8"))
        cov_items = [a for a in pending["adjudications"]
                     if a["pin_or_field"] == "CHANNEL_B_COVERAGE"]
        assert cov_items and cov_items[0]["candidates"] == ["ACK_CHANNEL_B_DEGRADED"]
        assert "ACK_CHANNEL_B_DEGRADED" in pending["instructions"]

        # 场景 1b：以固定字符串 ACK_CHANNEL_B_DEGRADED 签字 → Exit 0，但 degraded 标注与覆盖率保留
        ack_file = tmp_path / "ack_resolve.json"
        ack_file.write_text(json.dumps({
            "adjudications": [{
                "pin_or_field": "CHANNEL_B_COVERAGE",
                "chosen_value": "ACK_CHANNEL_B_DEGRADED",
                "reviewer_note": "已知离线确定性解析仅覆盖部分引脚，接受降级放行",
            }],
        }, ensure_ascii=False), encoding="utf-8")
        out_ack = tmp_path / "pdf_ack"
        _fresh_mock()
        res_ack = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "STM32G431CBT6",
            "--package", "LQFP-48", "--out", str(out_ack), "--layers", "2",
            "--resolve", str(ack_file),
        ])
        assert res_ack.exit_code == 0, res_ack.output
        data_ack = json.loads(res_ack.output)
        assert data_ack["status"] == "PASSED"
        assert Path(data_ack["eprj3"]).is_file()
        assert data_ack["channel_b_degraded"] is True, "签字放行后降级标注绝不消失"
        assert data_ack["channel_b_coverage"] is not None and data_ack["channel_b_coverage"] < 1.0
        saved_report = json.loads(
            (out_ack / "verification_report.json").read_text(encoding="utf-8"))
        assert saved_report["channel_b_degraded"] is True
        gate_saved = [i for i in saved_report["issues"]
                      if i["code"] == "V3_CHANNEL_B_DEGRADED"]
        assert gate_saved and gate_saved[0]["severity"] == "INFO"
        assert "已人工裁决放行" in (gate_saved[0]["detail"] or "")

        # 场景 1c：签字值不是固定字符串 → 拒绝放行，保持 Exit 3
        bad_ack = tmp_path / "bad_ack.json"
        bad_ack.write_text(json.dumps({
            "adjudications": [{
                "pin_or_field": "CHANNEL_B_COVERAGE",
                "chosen_value": "yes",
                "reviewer_note": "试图随意签字",
            }],
        }, ensure_ascii=False), encoding="utf-8")
        out_bad_ack = tmp_path / "pdf_bad_ack"
        _fresh_mock()
        res_bad = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "STM32G431CBT6",
            "--package", "LQFP-48", "--out", str(out_bad_ack), "--layers", "2",
            "--resolve", str(bad_ack),
        ])
        assert res_bad.exit_code == 3, res_bad.output
        assert _has_dirty_eda_files(out_bad_ack) == []

        # 场景 2：通道 A 把电源脚 1 误识别成 "GND_WRONG"（与确定性表格 "VBAT" 冲突）→ L1 硬熔断 Exit 2
        bad_pins = [
            p.model_copy(update={"name": "GND_WRONG"}) if p.number == "1" else p
            for p in chip.pin_table.pins
        ]
        bad_table = chip.pin_table.model_copy(update={"pins": bad_pins})
        mock_bad, _ = _make_mock_client([
            bad_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ])
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mock_bad)
        out_bad = tmp_path / "pdf_bad"
        res_bad = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "STM32G431CBT6",
            "--package", "LQFP-48", "--out", str(out_bad),
        ])
        assert res_bad.exit_code == 2, res_bad.output
        data_bad = json.loads(res_bad.output)
        assert data_bad["status"] == "HARD_HALTED"
        assert any(e["code"] == "V3_POWER_OR_TRUTH_CONFLICT" for e in data_bad["errors"])
        assert _has_dirty_eda_files(out_bad) == []

    def test_use_vlm_requires_config_and_cleans_temp_images(self, monkeypatch, tmp_path):
        """回归测试：--use-vlm 未配 VLM 变量须报 CONFIG_ERROR 且零临时目录残留；配置后自动清理 PNG。"""
        pdf = make_synthetic_datasheet(tmp_path / "stm32.pdf", filler_pages=2)
        monkeypatch.setenv("PINSEAL_API_KEY", "test-mock-key")
        monkeypatch.setenv("PINSEAL_MODEL", "mock-llm")
        monkeypatch.delenv("PINSEAL_VLM_API_KEY", raising=False)
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_VLM_BASE_URL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_API_KEY", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)

        # 1. 未配 PINSEAL_VLM_* 时显式传 --use-vlm → 报 CONFIG_ERROR（Exit 1）且不创建 _locate_pages
        out_missing = tmp_path / "vlm_missing"
        res_err = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "STM32G431CBT6",
            "--package", "LQFP-48", "--out", str(out_missing), "--use-vlm",
        ])
        assert res_err.exit_code == 1, res_err.output
        assert "CONFIG_ERROR" in res_err.output
        assert not (out_missing / "_locate_pages").exists()

        # 2. 仅配 PINSEAL_VLM_MODEL 时复用主 Key，走 vlm_coarse 且 --out 无 _locate_pages 残留
        monkeypatch.setenv("PINSEAL_VLM_MODEL", "mock-vlm")
        chip = make_chip(make_lqfp48())
        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="mock-llm")
        mock_vlm, _ = _make_mock_client([json.dumps({
            "total_pin_count": 48, "pins_per_side": [12, 12, 12, 12],
            "pin1_corner": "top-left", "power_gnd_pins": {"1": "VBAT"},
        })], model="mock-vlm")

        def _client_factory(cfg):
            return mock_vlm if cfg.model == "mock-vlm" else mock_a

        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", _client_factory)
        out_ok = tmp_path / "vlm_ok"
        res_ok = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "STM32G431CBT6",
            "--package", "LQFP-48", "--out", str(out_ok), "--use-vlm", "--layers", "2",
        ])
        assert res_ok.exit_code == 0, res_ok.output
        data = json.loads(res_ok.output)
        assert data["channel_b_mode"] == "vlm_coarse"
        assert not (out_ok / "_locate_pages").exists()


# ---------------------------------------------------------------- verify（Tier 3 审计 + 真机 CLI）


def _append_pcb_cap(epcb2: Path, *, cap_desig: str, x_mil: float, y_mil: float) -> None:
    """在 .epcb2 末尾注入一颗外部电容 COMPONENT + Designator ATTR，测试 verify 欧氏距离审计。"""
    text = epcb2.read_text(encoding="utf-8")
    comp_id = "ca00000000000001"
    attr_id = "ca00000000000002"
    comp_line = (
        f'{{"type":"COMPONENT","ticket":9990,"id":"{comp_id}"}}||'
        f'{{"partitionId":"","groupId":0,"layerId":1,"x":{round_mil(x_mil)},"y":{round_mil(y_mil)},'
        '"angle":0,"attrs":{"Unique ID":"gge99"},"locked":false,"zIndex":1}'
    )
    attr_line = (
        f'{{"type":"ATTR","ticket":9991,"id":"{attr_id}"}}||'
        f'{{"partitionId":"","groupID":0,"parentId":"{comp_id}","layerId":3,'
        f'"x":null,"y":null,"key":"Designator","value":"{cap_desig}"}}'
    )
    epcb2.write_text(f"{text}|\n{comp_line}|\n{attr_line}", encoding="utf-8", newline="\n")


class TestVerifyCli:
    def test_verify_offline_tier3_audit_and_decoupling_distance(self, tmp_path):
        chip = make_chip(make_qfn56())
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        ir = _write_ir(tmp_path / "case2.json", chip)
        out = tmp_path / "proj"
        res = runner.invoke(app, ["build-from-ir", "--ir", str(ir), "--out", str(out), "--layers", "2"])
        assert res.exit_code == 0, res.output

        # 1. 单芯片库工程（未放外部去耦电容）：离线 verify 退出 0，诚实标 SKIPPED_NO_CLI + UNPLACED_TARGET
        v1 = runner.invoke(app, ["verify", "--eprj3", str(out), "--skip-cli"])
        assert v1.exit_code == 0, v1.output
        d1 = json.loads(v1.output)
        assert d1["status"] == "SKIPPED_NO_CLI"
        assert d1["format_validate"]["status"] == "SKIPPED_NO_CLI"
        assert d1["tier3_audit"]["passed"] is True
        assert d1["tier3_audit"]["decoupling"][0]["status"] == "UNPLACED_TARGET"
        assert d1["tier3_audit"]["strapping"][0]["status"] == "ANNOTATED_PENDING_BOARD_SCH"

        # 读取 U1 实际位置
        epcb2 = out / "pcb" / "PCB1.epcb2"
        lines = epcb2.read_text(encoding="utf-8").split("\n")
        u1 = next(
            json.loads(line.split("||", 1)[1].rstrip("|"))
            for line in lines
            if json.loads(line.split("||", 1)[0]).get("type") == "COMPONENT"
        )
        # 2. 在 U1 附近放一颗很远的电容 C1（距引脚 > 15mm > 3mm 上限）→ 必须审计 FAIL（Exit 2）
        _append_pcb_cap(epcb2, cap_desig="C1",
                        x_mil=u1["x"] + mm_to_mil(20.0), y_mil=u1["y"])
        v_far = runner.invoke(app, ["verify", "--eprj3", str(out), "--skip-cli"])
        assert v_far.exit_code == 2, v_far.output
        d_far = json.loads(v_far.output)
        assert d_far["tier3_audit"]["decoupling"][0]["status"] == "FAIL"
        assert any("TIER3_DECOUPLING_DISTANCE_EXCEEDED" in f
                   for f in d_far["tier3_audit"]["failures"])

        # 3. 另建一份工程并在引脚 19/20 紧邻处放电容 C1（<= 3mm）→ 审计 PASS（Exit 0）
        out_near = tmp_path / "proj_near"
        runner.invoke(app, ["build-from-ir", "--ir", str(ir), "--out", str(out_near), "--layers", "2"])
        epcb2_near = out_near / "pcb" / "PCB1.epcb2"
        lines_n = epcb2_near.read_text(encoding="utf-8").split("\n")
        u1_n = next(
            json.loads(line.split("||", 1)[1].rstrip("|"))
            for line in lines_n
            if json.loads(line.split("||", 1)[0]).get("type") == "COMPONENT"
        )
        pad19 = next(
            json.loads(line.split("||", 1)[1].rstrip("|"))
            for line in lines_n
            if json.loads(line.split("||", 1)[0]).get("type") == "PAD"
            and json.loads(line.split("||", 1)[1].rstrip("|")).get("num") == "19"
        )
        _append_pcb_cap(
            epcb2_near, cap_desig="C1",
            x_mil=u1_n["x"] + pad19["centerX"] + mm_to_mil(1.5),
            y_mil=u1_n["y"] + pad19["centerY"],
        )
        v_near = runner.invoke(app, ["verify", "--eprj3", str(out_near), "--skip-cli"])
        assert v_near.exit_code == 0, v_near.output
        d_near = json.loads(v_near.output)
        assert d_near["tier3_audit"]["decoupling"][0]["status"] == "PASS"
        assert d_near["tier3_audit"]["decoupling"][0]["measured_distance_mm"] <= 3.0

    def test_verify_multi_pin_opposite_sides_and_rotated_host_ic(self, tmp_path):
        """回归测试：多边电源脚必须逐脚达标（禁止一容顶全片），且 U1 旋转 90° 后按旋转坐标核算。"""
        from pinseal.models import DecouplingRule

        chip = make_chip(make_qfn56())
        # 脚 7（QFN-56 左侧）与脚 35（QFN-56 右侧），相距 ~7mm，单颗电容无法同时满足 <= 3.0mm
        rules = make_rules(
            decoupling_rules=[DecouplingRule(
                target_pins=["7", "35"], cap_value="100nF",
                max_distance_mm=3.0, evidence_page=20,
            )],
            thermal_via_rule=make_thermal_rule(),
        )
        chip = chip.model_copy(update={"rules": rules})
        ir = _write_ir(tmp_path / "multi_dec.json", chip)
        out = tmp_path / "proj_multi"
        assert runner.invoke(app, ["build-from-ir", "--ir", str(ir), "--out", str(out), "--layers", "2"]).exit_code == 0

        epcb2 = out / "pcb" / "PCB1.epcb2"
        lines = epcb2.read_text(encoding="utf-8").split("\n")
        u1 = next(
            json.loads(line.split("||", 1)[1].rstrip("|"))
            for line in lines
            if json.loads(line.split("||", 1)[0]).get("type") == "COMPONENT"
        )
        pads = {
            json.loads(line.split("||", 1)[1].rstrip("|"))["num"]: json.loads(line.split("||", 1)[1].rstrip("|"))
            for line in lines
            if json.loads(line.split("||", 1)[0]).get("type") == "PAD"
        }

        # 1. 仅在左侧脚 7 紧邻放 1 颗电容 C1 → 右侧脚 35 裸奔，必须 FAIL（Exit 2）
        _append_pcb_cap(
            epcb2, cap_desig="C1",
            x_mil=u1["x"] + pads["7"]["centerX"] - mm_to_mil(1.0),
            y_mil=u1["y"] + pads["7"]["centerY"],
        )
        v_one = runner.invoke(app, ["verify", "--eprj3", str(out), "--skip-cli"])
        assert v_one.exit_code == 2, v_one.output
        d_one = json.loads(v_one.output)
        assert d_one["tier3_audit"]["decoupling"][0]["status"] == "FAIL"
        by_pin = {p["pin"]: p for p in d_one["tier3_audit"]["decoupling"][0]["per_pin"]}
        assert by_pin["7"]["passed"] is True and by_pin["35"]["passed"] is False

        # 2. 在右侧脚 35 补放第 2 颗电容 C2 → 两脚均达标，PASS（Exit 0）
        text = epcb2.read_text(encoding="utf-8")
        c2_id, a2_id = "ca00000000000003", "ca00000000000004"
        c2_x = round_mil(u1["x"] + pads["35"]["centerX"] + mm_to_mil(1.0))
        c2_y = round_mil(u1["y"] + pads["35"]["centerY"])
        c2_line = (
            f'{{"type":"COMPONENT","ticket":9992,"id":"{c2_id}"}}||'
            f'{{"partitionId":"","groupId":0,"layerId":1,"x":{c2_x},"y":{c2_y},'
            '"angle":0,"attrs":{"Unique ID":"gge98"},"locked":false,"zIndex":1}'
        )
        a2_line = (
            f'{{"type":"ATTR","ticket":9993,"id":"{a2_id}"}}||'
            f'{{"partitionId":"","groupID":0,"parentId":"{c2_id}","layerId":3,'
            '"x":null,"y":null,"key":"Designator","value":"C2"}'
        )
        epcb2.write_text(f"{text}|\n{c2_line}|\n{a2_line}", encoding="utf-8", newline="\n")
        v_both = runner.invoke(app, ["verify", "--eprj3", str(out), "--skip-cli"])
        assert v_both.exit_code == 0, v_both.output
        assert json.loads(v_both.output)["tier3_audit"]["decoupling"][0]["status"] == "PASS"

        # 3. 将 U1 旋转 90° 后原左右电容偏离旋转后（底/顶）焊盘 > 3mm → 必须 FAIL（Exit 2）
        rotated_lines: list[str] = []
        for line in epcb2.read_text(encoding="utf-8").split("\n"):
            head_s, sep, body_s = line.partition("||")
            if sep and json.loads(head_s).get("type") == "COMPONENT":
                body = json.loads(body_s.rstrip("|"))
                if body.get("attrs", {}).get("Unique ID") == "gge01":
                    body["angle"] = 90
                    trail = "|" if body_s.endswith("|") else ""
                    line = f"{head_s}||{json.dumps(body, separators=(',', ':'))}{trail}"
            rotated_lines.append(line)
        epcb2.write_text("\n".join(rotated_lines), encoding="utf-8", newline="\n")
        v_rot = runner.invoke(app, ["verify", "--eprj3", str(out), "--skip-cli"])
        assert v_rot.exit_code == 2, v_rot.output
        assert json.loads(v_rot.output)["tier3_audit"]["decoupling"][0]["status"] == "FAIL"

        # 4. 删除 manifest 且篡改剥离 .epcb2 的 DEVICE 去耦属性（仅留 .esch2）→ 双端合并检出缺失
        (out / "rules_manifest.json").unlink()
        tampered_lines: list[str] = []
        in_dev = False
        for line in epcb2.read_text(encoding="utf-8").split("\n"):
            head_s, sep, body_s = line.partition("||")
            if sep:
                h = json.loads(head_s)
                b = json.loads(body_s.rstrip("|"))
                if h.get("type") == "DOCHEAD":
                    in_dev = b.get("docType") == "DEVICE"
                elif in_dev and h.get("type") == "META":
                    b.get("attributes", {}).pop("PinSeal.Tier3.Decoupling", None)
                    trail = "|" if body_s.endswith("|") else ""
                    line = f"{head_s}||{json.dumps(b, ensure_ascii=False, separators=(',', ':'))}{trail}"
            tampered_lines.append(line)
        epcb2.write_text("\n".join(tampered_lines), encoding="utf-8", newline="\n")
        v_tamper = runner.invoke(app, ["verify", "--eprj3", str(out), "--skip-cli"])
        assert v_tamper.exit_code == 2, v_tamper.output
        d_tamper = json.loads(v_tamper.output)
        assert d_tamper["tier3_audit"]["metadata_checks"]["epcb2_device_has_decoupling"] is False


def _detect() -> str | None:
    try:
        return str(lceda_cli.detect_lceda_executable())
    except FileNotFoundError:
        return None


requires_lceda = pytest.mark.skipif(
    _detect() is None, reason="未找到 lceda-pro.exe（真机门禁在本机执行）")


class TestRealCliVerify:
    @requires_lceda
    def test_build_from_ir_and_real_verify_cli(self, tmp_path):
        """真机门禁：pinseal build-from-ir → pinseal verify（真实 lceda-pro format validate + Tier 3）。"""
        chip = make_chip(make_qfn56())
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        ir = _write_ir(tmp_path / "case2.json", chip)
        out = tmp_path / "real_case2"

        b_res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--layers", "2", "--validate",
        ])
        assert b_res.exit_code == 0, b_res.output
        b_data = json.loads(b_res.output)
        assert b_data["format_validate"]["passed"] is True

        v_res = runner.invoke(app, ["verify", "--eprj3", str(out)])
        assert v_res.exit_code == 0, v_res.output
        v_data = json.loads(v_res.output)
        assert v_data["status"] == "PASSED"
        assert v_data["format_validate"]["cli_available"] is True
        assert v_data["format_validate"]["passed"] is True
        assert v_data["tier3_audit"]["passed"] is True
