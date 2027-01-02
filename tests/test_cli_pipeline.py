"""Phase 4 端到端 CLI 测试：`build-from-ir` / `build` / `verify` 与退出码 0/2/3 硬契约。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import (
    dim,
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
from pinseal.models import ChipSpecIR

runner = CliRunner()


def _ir_hash_for(chip: ChipSpecIR, *, layers: int | None = None) -> str:
    """按 CLI 规范化口径计算 ChipSpecIR 绑定 SHA-256（供 --resolve 测试夹具使用）。"""
    normed = cli_mod.normalize_rule_pin_refs(cli_mod.normalize_chip_pin_conventions(chip))
    if layers is not None:
        normed = cli_mod._sync_layer_policy(normed, layers)
    return cli_mod.compute_chip_ir_sha256(normed)


def _resolve_payload_for(
    chip: ChipSpecIR,
    adjudications: list[dict],
    *,
    layers: int = 2,
    channel_b_mode: str = "offline_ir",
    truth_path: Path | None = None,
    truth_table: dict | None = None,
    verified_pins: int | None = None,
    total_pins: int | None = None,
    coverage: float | None = None,
    degraded: bool = False,
    sidecar_required: bool = False,
    ingest_metrics: dict | None = None,
    manual_epad_fill: dict | None = None,
) -> dict:
    """构造含完整三审 P1/P2-1 上下文摘要与 context_sha256 的 --resolve 夹具 JSON。"""
    ir_hash = _ir_hash_for(chip, layers=layers)
    if truth_table is not None:
        truth_hash = cli_mod.compute_truth_table_sha256(truth_table)
    elif truth_path is not None:
        truth_hash = cli_mod.compute_truth_table_sha256(cli_mod.load_ground_truth(truth_path))
    else:
        truth_hash = None
    ing_hash = cli_mod.compute_ingest_audit_sha256(cli_mod.extract_ingest_audit(ingest_metrics))
    man_hash = cli_mod.compute_manual_epad_sha256(cli_mod.extract_manual_epad_audit(manual_epad_fill))
    ctx = cli_mod.ResolveContext(
        board_layers=layers,  # type: ignore[arg-type]
        channel_b_mode=channel_b_mode,
        channel_b_verified_pins=verified_pins,
        channel_b_total_pins=total_pins,
        channel_b_coverage=coverage,
        channel_b_degraded=degraded,
        truth_table_sha256=truth_hash,
        sidecar_required=sidecar_required,
        ingest_metrics_sha256=ing_hash,
        manual_epad_fill_sha256=man_hash,
    )
    return {
        "ir_sha256": ir_hash,
        "context": ctx.to_dict(),
        "context_sha256": cli_mod.compute_context_sha256(ir_hash, ctx),
        "adjudications": adjudications,
    }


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
            "--truth", str(truth), "--resolve", str(resolved_file),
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
        resolve_file.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "2",
                "chosen_value": "GPIO_MADE_UP",
                "reviewer_note": "任意填写一个不在候选值内的垃圾值",
            }],
            layers=2,
            truth_path=truth,
        ), ensure_ascii=False), encoding="utf-8")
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
        resolve_file.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "2",
                "chosen_value": "PA2_MANUAL",
                "reviewer_note": "",
                "allow_custom": True,
            }],
            layers=2,
            truth_path=truth,
        ), ensure_ascii=False), encoding="utf-8")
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
        resolve_file.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "2",
                "chosen_value": "PA2_BOARD_REV2",
                "reviewer_note": "两通道皆错：实为板卡自定义网络 PA2_BOARD_REV2，工程师李四签字",
                "allow_custom": True,
            }],
            layers=2,
            truth_path=truth,
        ), ensure_ascii=False), encoding="utf-8")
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
        resolve_file.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "2",
                "chosen_value": "gnd",
                "reviewer_note": "试图把普通 IO 改成电源保留名，必须被拒绝",
                "allow_custom": True,
            }],
            layers=2,
            truth_path=truth,
        ), ensure_ascii=False), encoding="utf-8")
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
        resolve_file.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "2",
                "chosen_value": "VDDX",
                "reviewer_note": "误把普通 IO 改成电源前缀命名，复验必须硬熔断拦截",
                "allow_custom": True,
            }],
            layers=2,
            truth_path=truth,
        ), ensure_ascii=False), encoding="utf-8")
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
            "build-from-ir", "--ir", str(ir), "--out", str(out), "--truth", str(truth), "--layers", "2",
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
            "ir_sha256": pending["ir_sha256"],
            "context": pending["context"],
            "context_sha256": pending["context_sha256"],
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
            "ir_sha256": pending["ir_sha256"],
            "context": pending["context"],
            "context_sha256": pending["context_sha256"],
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

        # 1b. P2 零回退：仅配 PINSEAL_VLM_MODEL（不配 VLM_API_KEY）也不得复用文本主 Key → CONFIG_ERROR
        out_model_only = tmp_path / "vlm_model_only"
        monkeypatch.setenv("PINSEAL_VLM_MODEL", "mock-vlm")
        res_model_only = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "STM32G431CBT6",
            "--package", "LQFP-48", "--out", str(out_model_only), "--use-vlm",
        ])
        assert res_model_only.exit_code == 1, res_model_only.output
        assert "CONFIG_ERROR" in res_model_only.output
        assert "零回退" in res_model_only.output
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)

        # 2. 完整配置 PINSEAL_VLM_API_KEY + PINSEAL_VLM_MODEL 后走 vlm_coarse 且 --out 无 _locate_pages 残留
        monkeypatch.setenv("PINSEAL_VLM_API_KEY", "test-mock-key")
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


class TestPhase2EpadResolvePipeline:
    """阶段二：L2 EPAD 人工补填 --resolve 闭环（含全量重算重校验、看板标注与全套负向拒绝）。"""

    def _make_qfn56_epad_null_ir(self, tmp_path: Path) -> Path:
        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        return _write_ir(tmp_path / "esp32_epad_null.json", chip)

    def test_epad_l2_pause_then_resolve_reruns_geometry_and_annotates_report(self, tmp_path):
        ir = self._make_qfn56_epad_null_ir(tmp_path)
        out_pause = tmp_path / "l2_pause"
        res1 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out_pause), "--layers", "2",
        ])
        assert res1.exit_code == 3, res1.output
        d1 = json.loads(res1.output)
        assert d1["status"] == "REVIEW_REQUIRED"
        assert _has_dirty_eda_files(out_pause) == []

        pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
        assert "epad_x" in pending["instructions"] and "source" in pending["instructions"]
        epad_item = next(a for a in pending["adjudications"] if a["pin_or_field"] == "EPAD_DIMS")
        assert epad_item["epad_x"] is None and epad_item["epad_y"] is None
        assert epad_item["reviewer"] == "" and epad_item["source"] == ""

        # 填合法 EPAD 4.0×4.0 + 签字 + 来源 → --resolve 放行，全量重算钢网/过孔并落盘 .eprj3
        epad_item["epad_x"] = 4.0
        epad_item["epad_y"] = 4.0
        epad_item["reviewer"] = "Engineer_Li"
        epad_item["source"] = "查 Figure 7-1 人工量取"
        resolve_file = tmp_path / "epad_resolve.json"
        resolve_file.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")

        out_ok = tmp_path / "l2_resolved"
        res2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--resolve", str(resolve_file),
            "--out", str(out_ok), "--layers", "2",
        ])
        assert res2.exit_code == 0, res2.output
        d2 = json.loads(res2.output)
        assert d2["status"] == "PASSED"
        assert Path(d2["eprj3"]).is_file()
        assert d2["manual_epad_fill"]["reviewer"] == "Engineer_Li"
        assert d2["manual_epad_fill"]["source"] == "查 Figure 7-1 人工量取"

        # chip_spec_ir.json 与 rules_manifest.json 均反映重算后的 EPAD + 3×3 钢网 + 过孔
        saved_ir = json.loads((out_ok / "chip_spec_ir.json").read_text(encoding="utf-8"))
        assert saved_ir["package"]["epad_x"]["nom_mm"] == pytest.approx(4.0)
        assert saved_ir["package"]["epad_y"]["nom_mm"] == pytest.approx(4.0)
        manifest = json.loads((out_ok / "rules_manifest.json").read_text(encoding="utf-8"))
        stencil_entry = next(t for t in manifest["tier2_geometry"] if t["kind"] == "STENCIL_APERTURES")
        assert stencil_entry["count"] == 9  # 4×4 mm EPAD -> 3×3 分块钢网

        # 看板明确标注“人工补填”及来源与签字，且绘制真实 57 号 EPAD 焊盘
        html_text = Path(d2["audit_report"]).read_text(encoding="utf-8")
        assert "人工补填" in html_text
        assert "查 Figure 7-1 人工量取" in html_text
        assert "Engineer_Li" in html_text
        assert 'data-pad="57"' in html_text

    @pytest.mark.parametrize(
        "payload",
        [
            {"pin_or_field": "EPAD_DIMS", "epad_x": 0, "epad_y": 4.0, "reviewer": "Li", "source": "查图"},
            {"pin_or_field": "EPAD_DIMS", "epad_x": -2.0, "epad_y": 4.0, "reviewer": "Li", "source": "查图"},
            {"pin_or_field": "EPAD_DIMS", "epad_x": 7.5, "epad_y": 4.0, "reviewer": "Li", "source": "查图"},
            {"pin_or_field": "EPAD_DIMS", "epad_x": 4.0, "epad_y": 4.0, "reviewer": "", "source": "查图"},
            {"pin_or_field": "EPAD_DIMS", "epad_x": 4.0, "epad_y": 4.0, "reviewer": "Li", "source": ""},
        ],
    )
    def test_epad_resolve_negative_inputs_refused_zero_dirty_files(self, tmp_path, payload):
        """CLI 负向测试：0/负数/超本体/缺签字/缺来源全部拒绝，维持 Exit 3 且零脏 .eprj3。"""
        ir = self._make_qfn56_epad_null_ir(tmp_path)
        chip = ChipSpecIR.model_validate_json(ir.read_text(encoding="utf-8"))
        resolve_file = tmp_path / "bad_resolve.json"
        resolve_file.write_text(json.dumps(_resolve_payload_for(
            chip, [payload], layers=2,
        ), ensure_ascii=False), encoding="utf-8")
        out = tmp_path / "bad_out"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--resolve", str(resolve_file),
            "--out", str(out), "--layers", "2",
        ])
        assert res.exit_code == 3, res.output
        assert _has_dirty_eda_files(out) == []
        rep = json.loads((out / "verification_report.json").read_text(encoding="utf-8"))
        assert any(i["code"] == "ADJUDICATION_REJECTED" for i in rep["issues"])

    def test_epad_resolve_recheck_still_halts_on_v4_clearance_violation(self, tmp_path):
        """放行后全量重跑几何与 V1–V5 校验：6.0×6.0 < 7.0 本体但撞 V4 间隙 < 0.20mm → 仍 L1 Exit 2 拦截。"""
        ir = self._make_qfn56_epad_null_ir(tmp_path)
        chip = ChipSpecIR.model_validate_json(ir.read_text(encoding="utf-8"))
        resolve_file = tmp_path / "too_close_resolve.json"
        resolve_file.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "EPAD_DIMS",
                "epad_x": 6.0,
                "epad_y": 6.0,
                "reviewer": "Li",
                "source": "刻意测试过大 EPAD 触发 V4 间隙检查",
            }],
            layers=2,
        ), ensure_ascii=False), encoding="utf-8")
        out = tmp_path / "recheck_halt"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--resolve", str(resolve_file),
            "--out", str(out), "--layers", "2",
        ])
        assert res.exit_code == 2, res.output
        assert _has_dirty_eda_files(out) == []
        d = json.loads(res.output)
        assert d["status"] == "HARD_HALTED"
        assert any(e["code"] == "V4_PACKAGE_DIM_INCONSISTENT" for e in d["errors"])

    def test_epad_resolve_forced_on_non_l2_projects_rejected(self, tmp_path):
        """非 L2 状态（已通过工程 / L1 熔断工程）强行传 EPAD --resolve → Exit 2 拒绝且零脏文件。"""
        # 1. 正常 PASSED 的 QFN-56 工程强行 --resolve → Exit 2 拒绝
        chip_ok = make_chip(make_qfn56())
        ir_ok = _write_ir(tmp_path / "ok_qfn.json", chip_ok)
        resolve_ok = tmp_path / "forced_resolve_ok.json"
        resolve_ok.write_text(json.dumps(_resolve_payload_for(
            chip_ok,
            [{
                "pin_or_field": "EPAD_DIMS",
                "epad_x": 4.0,
                "epad_y": 4.0,
                "reviewer": "Li",
                "source": "尝试对非 L2 强行注入",
            }],
            layers=2,
        ), ensure_ascii=False), encoding="utf-8")
        out_ok = tmp_path / "non_l2_passed"
        res_ok = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir_ok), "--resolve", str(resolve_ok),
            "--out", str(out_ok), "--layers", "2",
        ])
        assert res_ok.exit_code == 2, res_ok.output
        assert _has_dirty_eda_files(out_ok) == []
        assert any(e["code"] == "ADJUDICATION_NON_L2_REJECTED" for e in json.loads(res_ok.output)["errors"])

        # 2. L1 熔断（缺外围脚）工程强行 --resolve → Exit 2 拒绝
        chip_l1 = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip_l1 = chip_l1.model_copy(update={
            "pin_table": chip_l1.pin_table.model_copy(
                update={"pins": [p for p in chip_l1.pin_table.pins if p.number != "12"]}
            ),
        })
        ir_l1 = _write_ir(tmp_path / "l1_qfn.json", chip_l1)
        resolve_l1 = tmp_path / "forced_resolve_l1.json"
        resolve_l1.write_text(json.dumps(_resolve_payload_for(
            chip_l1,
            [{
                "pin_or_field": "EPAD_DIMS",
                "epad_x": 4.0,
                "epad_y": 4.0,
                "reviewer": "Li",
                "source": "尝试对 L1 强行注入",
            }],
            layers=2,
        ), ensure_ascii=False), encoding="utf-8")
        out_l1 = tmp_path / "non_l2_l1"
        res_l1 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir_l1), "--resolve", str(resolve_l1),
            "--out", str(out_l1), "--layers", "2",
        ])
        assert res_l1.exit_code == 2, res_l1.output
        assert _has_dirty_eda_files(out_l1) == []
        assert any(e["code"] == "ADJUDICATION_NON_L2_REJECTED" for e in json.loads(res_l1.output)["errors"])

    @requires_lceda
    def test_epad_resolve_real_lceda_format_validate_passes(self, tmp_path):
        """真机门禁：L2 EPAD 补填 4.0×4.0 放行生成 .eprj3 并通过 lceda-pro format validate（0 ERROR）。"""
        ir = self._make_qfn56_epad_null_ir(tmp_path)
        chip = ChipSpecIR.model_validate_json(ir.read_text(encoding="utf-8"))
        resolve_file = tmp_path / "epad_real_resolve.json"
        resolve_file.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "EPAD_DIMS",
                "epad_x": 4.0,
                "epad_y": 4.0,
                "reviewer": "Engineer_Li",
                "source": "查 ESP32-S3 Datasheet v2.2 Figure 7-1 人工量取",
            }],
            layers=2,
        ), ensure_ascii=False), encoding="utf-8")
        out = tmp_path / "real_epad_resolved"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--resolve", str(resolve_file),
            "--out", str(out), "--layers", "2", "--validate",
        ])
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["format_validate"]["cli_available"] is True
        assert data["format_validate"]["passed"] is True
        assert "人工补填" in Path(data["audit_report"]).read_text(encoding="utf-8")

    # ---- 独立审查 P1#1 / P1#2 / P1#3 / P2#6 / P3#8 / P3#9 回归测试 ----

    @pytest.mark.parametrize(
        "raw_resolve",
        [
            '{"ir_sha256":"' + "0" * 64 + '","adjudications":[{"pin_or_field":"EPAD_DIMS","epad_x":true,"epad_y":4.0,"reviewer":"Li","source":"S"}]}',
            '{"ir_sha256":"' + "0" * 64 + '","adjudications":[{"pin_or_field":"EPAD_DIMS","epad_x":"4.0","epad_y":4.0,"reviewer":"Li","source":"S"}]}',
        ],
    )
    def test_p1_1_cli_rejects_bool_and_string_epad_at_parse_time_exit_2(self, tmp_path, raw_resolve):
        """P1#1：CLI 解析期拒绝 JSON true 与字符串数字 "4.0"，返回 Exit 2 且零脏文件。"""
        ir = self._make_qfn56_epad_null_ir(tmp_path)
        rf = tmp_path / "bad_type.json"
        rf.write_text(raw_resolve, encoding="utf-8")
        out = tmp_path / "bad_type_out"
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--resolve", str(rf), "--out", str(out), "--layers", "2",
        ])
        assert res.exit_code == 2, res.output
        assert _has_dirty_eda_files(out) == []

    def test_p1_2_cli_ep_alias_full_l2_to_exit_0_and_coexistence_halts(self, tmp_path):
        """P1#2：EP 别名 QFN-56 经 L2 暂停 → 合法补填 → Exit 0；57+EP 共存仍 L1 Exit 2。"""
        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        ep_pins = [p.model_copy(update={"number": "EP"}) if p.number == "57" else p for p in chip.pin_table.pins]
        chip_ep = chip.model_copy(update={"pin_table": chip.pin_table.model_copy(update={"pins": ep_pins})})
        ir_ep = _write_ir(tmp_path / "ep_alias.json", chip_ep)

        out_pause = tmp_path / "ep_pause"
        r1 = runner.invoke(app, ["build-from-ir", "--ir", str(ir_ep), "--out", str(out_pause), "--layers", "2"])
        assert r1.exit_code == 3, r1.output
        pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
        pending["adjudications"][0].update({
            "epad_x": 4.0, "epad_y": 4.0, "reviewer": "Li", "source": "查 Figure 7-1 人工量取",
        })
        rf = tmp_path / "ep_resolve.json"
        rf.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")

        out_ok = tmp_path / "ep_ok"
        r2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir_ep), "--resolve", str(rf), "--out", str(out_ok), "--layers", "2",
        ])
        assert r2.exit_code == 0, r2.output
        assert Path(json.loads(r2.output)["eprj3"]).is_file()

        # 57 + EP 共存攻击组合 → L1 Exit 2
        coexist_pins = [*chip.pin_table.pins, chip.pin_table.pins[-1].model_copy(update={"number": "EP"})]
        chip_bad = chip.model_copy(update={"pin_table": chip.pin_table.model_copy(update={"pins": coexist_pins})})
        ir_bad = _write_ir(tmp_path / "coexist.json", chip_bad)
        out_bad = tmp_path / "coexist_out"
        r_bad = runner.invoke(app, ["build-from-ir", "--ir", str(ir_bad), "--out", str(out_bad), "--layers", "2"])
        assert r_bad.exit_code == 2, r_bad.output
        assert _has_dirty_eda_files(out_bad) == []

    def test_p1_3_ir_sha256_integrity_blocks_legacy_and_three_tamper_vectors(self, tmp_path):
        """P1#3：无哈希旧格式明确拒绝；篡改本体/删规则/改引脚名三向量全部 IR_INTEGRITY_MISMATCH Exit 2 清脏。"""
        ir = self._make_qfn56_epad_null_ir(tmp_path)
        out_pause = tmp_path / "p1_3_pause"
        r1 = runner.invoke(app, ["build-from-ir", "--ir", str(ir), "--out", str(out_pause), "--layers", "2"])
        assert r1.exit_code == 3, r1.output
        pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
        assert len(pending["ir_sha256"]) == 64
        pending["adjudications"][0].update({
            "epad_x": 4.0, "epad_y": 4.0, "reviewer": "Li", "source": "查 Figure 7-1 人工量取",
        })
        valid_resolve = tmp_path / "valid_resolve.json"
        valid_resolve.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")

        # 1a. 旧格式无哈希字典 + 1b. 旧格式裸数组 → 明确拒绝 Exit 2（预置脏 .eprj3 必须被清）
        for idx, legacy_payload in enumerate([
            {"adjudications": pending["adjudications"]},
            pending["adjudications"],
        ]):
            legacy_file = tmp_path / f"legacy_{idx}.json"
            legacy_file.write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")
            out_leg = tmp_path / f"legacy_out_{idx}"
            out_leg.mkdir()
            (out_leg / "stale.eprj3").write_text("stale", encoding="utf-8")
            rl = runner.invoke(app, [
                "build-from-ir", "--ir", str(ir), "--resolve", str(legacy_file), "--out", str(out_leg), "--layers", "2",
            ])
            assert rl.exit_code == 2, rl.output
            dl = json.loads(rl.output)
            assert any(e["code"] == "IR_INTEGRITY_MISMATCH" and "旧格式" in e["message"] for e in dl["errors"])
            assert _has_dirty_eda_files(out_leg) == []

        # 2. 三大篡改向量：篡改本体 / 删规则 / 改引脚名
        base_dict = json.loads((out_pause / "chip_spec_ir.json").read_text(encoding="utf-8"))

        tamper_body = json.loads(json.dumps(base_dict))
        tamper_body["package"]["body_x"]["nom_mm"] = 7.05
        tamper_body["package"]["body_x"]["max_mm"] = 7.15

        tamper_rules = json.loads(json.dumps(base_dict))
        tamper_rules["rules"]["diff_pair_rules"] = []

        tamper_pin = json.loads(json.dumps(base_dict))
        tamper_pin["pin_table"]["pins"][1]["name"] = "TAMPERED_IO"

        for name, mutated in [("body", tamper_body), ("rules", tamper_rules), ("pin", tamper_pin)]:
            t_ir = tmp_path / f"tamper_{name}.json"
            t_ir.write_text(json.dumps(mutated, ensure_ascii=False), encoding="utf-8")
            out_t = tmp_path / f"tamper_out_{name}"
            out_t.mkdir()
            (out_t / "stale.eprj3").write_text("stale", encoding="utf-8")
            rt = runner.invoke(app, [
                "build-from-ir", "--ir", str(t_ir), "--resolve", str(valid_resolve),
                "--out", str(out_t), "--layers", "2",
            ])
            assert rt.exit_code == 2, f"{name}: {rt.output}"
            dt = json.loads(rt.output)
            assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in dt["errors"])
            assert _has_dirty_eda_files(out_t) == []

    def test_p2_6_vlm_coarse_l1_precedes_adjudications(self, monkeypatch, tmp_path):
        """P2#6：vlm_coarse 总脚数 L1 必须前置到 apply_adjudications 之前，阻止 L1 下放行 EPAD 补填。"""
        pdf = make_synthetic_datasheet(tmp_path / "esp32_vlm.pdf", filler_pages=2)
        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "mock-llm")
        # P2 零回退：--use-vlm 必须显式配置 VLM 独立 API Key（仅配模型名不再复用主 Key）
        monkeypatch.setenv("PINSEAL_VLM_API_KEY", "test-mock-key")
        monkeypatch.setenv("PINSEAL_VLM_MODEL", "mock-vlm")

        from pinseal.ingest.pdf_locator import locate_datasheet_pages
        from pinseal.verifier.truth_adapters import TruthPin

        located_summary = locate_datasheet_pages(pdf, package_hint="QFN-56").summary()
        expected_ingest = {
            "models": ["mock-llm", "mock-vlm"],
            "located": located_summary,
            "llm_calls": 4,
            "prompt_tokens": 480,
            "completion_tokens": 320,
            "total_tokens": 800,
        }
        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        resolve_file = tmp_path / "vlm_l1_resolve.json"
        resolve_file.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "EPAD_DIMS", "epad_x": 4.0, "epad_y": 4.0,
                "reviewer": "Li", "source": "查图",
            }],
            layers=2,
            channel_b_mode="vlm_coarse",
            truth_table={"1": TruthPin(number="1", name="VBAT", alt_functions=frozenset())},
            sidecar_required=True,
            ingest_metrics=expected_ingest,
        ), ensure_ascii=False), encoding="utf-8")

        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="mock-llm")
        # VLM 报总脚数 48 ≠ 57 → 必须先触发 L1 V1_PIN_COUNT_MISMATCH，从而拒绝 EPAD 裁决！
        mock_vlm, _ = _make_mock_client([json.dumps({
            "total_pin_count": 48, "pins_per_side": [12, 12, 12, 12],
            "pin1_corner": "top-left", "power_gnd_pins": {"1": "VBAT"},
        })], model="mock-vlm")
        monkeypatch.setattr(
            cli_mod, "OpenAICompatibleClient",
            lambda cfg: mock_vlm if cfg.model == "mock-vlm" else mock_a,
        )
        out = tmp_path / "vlm_l1_out"
        res = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--use-vlm", "--resolve", str(resolve_file), "--out", str(out), "--layers", "2",
        ])
        assert res.exit_code == 2, res.output
        data = json.loads(res.output)
        err_codes = {e["code"] for e in data["errors"]}
        assert "V1_PIN_COUNT_MISMATCH" in err_codes
        assert "ADJUDICATION_NON_L2_REJECTED" in err_codes
        assert _has_dirty_eda_files(out) == []

    def test_p2_6_and_p3_8_and_p3_9_multistep_sidecar_preserves_epad_online_context_and_symbol(
        self, monkeypatch, tmp_path,
    ):
        """P2#6 + P3#8 + P3#9：分步裁决持久化 manual_epad_fill 与在线上下文，preview_symbol 反映 resolved_chip。"""
        import fitz

        pdf = tmp_path / "esp32_vec_online.pdf"
        doc = fitz.open()
        p1 = doc.new_page()
        p1.insert_text((40, 40), "Pin definitions QFN-56\n1 VBAT Power\n2 P2 IO\n", fontsize=9)
        p2 = doc.new_page()
        prose = (
            "7 Packaging\nRecommended land pattern for QFN-56 (7x7 mm) Package.\n"
            "Figure 7-1. QFN56 (7x7 mm) Package outline.\n"
        ) + ("Packaging mechanical outline notes without numeric values. " * 12)
        p2.insert_text((40, 40), prose, fontsize=9)
        for k in range(1050):
            sh = p2.new_shape()
            sh.draw_rect(fitz.Rect(40 + (k % 50) * 8, 280 + (k // 50) * 8, 45 + (k % 50) * 8, 285 + (k // 50) * 8))
            sh.finish(color=(0, 0, 0), width=0.4)
            sh.commit()
        doc.save(pdf)
        doc.close()

        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "deepseek-v4.1-flash-1214-cheap")
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)

        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        truth_map = {p.number: p.name for p in chip.pin_table.pins}
        truth_map["2"] = "GPIO2_TRUTH"
        truth_file = write_truth_json(tmp_path / "esp32_truth.json", truth_map)

        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="deepseek-v4.1-flash-1214-cheap")
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mock_a)

        # Step 1：在线 build 停在 L2（同时有 V4_EPAD_DIMS_MISSING + V3_IO_NAME_DIFF），保存 IR + 旁车在线上下文
        out1 = tmp_path / "step1_online_l2"
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--truth", str(truth_file), "--out", str(out1), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        assert (out1 / "chip_spec_ir.json").is_file()
        assert (out1 / "chip_spec_ir.meta.json").is_file()
        p1_pending = json.loads((out1 / "pending_review.json").read_text(encoding="utf-8"))

        # Step 2：分步裁决 A —— 先仅补填 EPAD 4.0×4.0（仍剩脚 2 V3_IO_NAME_DIFF → 停 L2 并写更新旁车）
        epad_only = {
            "ir_sha256": p1_pending["ir_sha256"],
            "context": p1_pending["context"],
            "context_sha256": p1_pending["context_sha256"],
            "adjudications": [{
                "pin_or_field": "EPAD_DIMS",
                "epad_x": 4.0,
                "epad_y": 4.0,
                "reviewer": "Engineer_Zhou",
                "source": "查 Figure 7-1 人工量取",
            }],
        }
        rf1 = tmp_path / "step2_epad_only.json"
        rf1.write_text(json.dumps(epad_only, ensure_ascii=False), encoding="utf-8")
        out2 = tmp_path / "step2_after_epad"
        r2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out1 / "chip_spec_ir.json"),
            "--truth", str(truth_file), "--resolve", str(rf1), "--out", str(out2), "--layers", "2",
        ])
        assert r2.exit_code == 3, r2.output
        p2_pending = json.loads((out2 / "pending_review.json").read_text(encoding="utf-8"))
        assert p2_pending["ir_sha256"] != p1_pending["ir_sha256"]

        # P3#9：先仅改引脚名（EPAD 仍待补填）停在 L2 时，preview_symbol 必须已反映新引脚名 GPIO2_TRUTH
        pin_only = {
            "ir_sha256": p1_pending["ir_sha256"],
            "context": p1_pending["context"],
            "context_sha256": p1_pending["context_sha256"],
            "adjudications": [{
                "pin_or_field": "2",
                "chosen_value": "GPIO2_TRUTH",
                "reviewer_note": "核对原厂引脚表确认",
            }],
        }
        rf_pin_preview = tmp_path / "pin_preview.json"
        rf_pin_preview.write_text(json.dumps(pin_only, ensure_ascii=False), encoding="utf-8")
        out_sym = tmp_path / "step2_pin_preview"
        r_sym = runner.invoke(app, [
            "build-from-ir", "--ir", str(out1 / "chip_spec_ir.json"),
            "--truth", str(truth_file), "--resolve", str(rf_pin_preview), "--out", str(out_sym), "--layers", "2",
        ])
        assert r_sym.exit_code == 3, r_sym.output
        sym_html = (out_sym / "audit_report.html").read_text(encoding="utf-8")
        assert ">GPIO2_TRUTH<" in sym_html

        # Step 3：分步裁决 B —— 对 Step 2 产物签字放行脚 2 → 最终 Exit 0，必须保留 manual_epad_fill 与在线上下文！
        pin_step3 = {
            "ir_sha256": p2_pending["ir_sha256"],
            "context": p2_pending["context"],
            "context_sha256": p2_pending["context_sha256"],
            "adjudications": [{
                "pin_or_field": "2",
                "chosen_value": "GPIO2_TRUTH",
                "reviewer_note": "核对原厂引脚表确认",
            }],
        }
        rf2 = tmp_path / "step3_pin_resolve.json"
        rf2.write_text(json.dumps(pin_step3, ensure_ascii=False), encoding="utf-8")
        out3 = tmp_path / "step3_final"
        r3 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out2 / "chip_spec_ir.json"),
            "--truth", str(truth_file), "--resolve", str(rf2), "--out", str(out3), "--layers", "2",
        ])
        assert r3.exit_code == 0, r3.output
        d3 = json.loads(r3.output)
        assert d3["status"] == "PASSED"
        assert d3["manual_epad_fill"]["reviewer"] == "Engineer_Zhou"
        assert d3["manual_epad_fill"]["source"] == "查 Figure 7-1 人工量取"
        assert d3["channel_b_mode"] == "ground_truth"
        assert d3["channel_b_coverage"] == 1.0
        assert d3["ingest"]["models"] == ["deepseek-v4.1-flash-1214-cheap"]
        assert 2 in d3["ingest"]["located"]["vector_only_package_pages"]

        final_html = Path(d3["audit_report"]).read_text(encoding="utf-8")
        assert "人工补填" in final_html
        assert "Engineer_Zhou" in final_html
        assert "查 Figure 7-1 人工量取" in final_html
        assert "deepseek-v4.1-flash-1214-cheap" in final_html
        assert "vector-only" in final_html
        assert "离线 IR（未走 LLM 提取）" not in final_html

    # ---- 复审 P1（旁车上下文双向校验 + truth 快照无损续跑）& P2（--layers 默认值 + 显式不同层拒判 + DimensionRange CLI）----

    def _make_full_pin_table_pdf(self, pdf_path: Path, chip: ChipSpecIR) -> Path:
        """构造包含芯片全部引脚的确定性可解析 PDF，供 deterministic_table 覆盖率 1.0 在线测试使用。"""
        import fitz

        doc = fitz.open()
        pins = chip.pin_table.pins
        # 每页排 25 行，确保所有 57 脚可被 extract_pins_deterministic 100% 确定性解析
        chunk = 25
        for start in range(0, len(pins), chunk):
            page = doc.new_page()
            lines = ["Pin definitions QFN-56", "Pin Name Type Description"]
            for p in pins[start:start + chunk]:
                lines.append(f"{p.number} {p.name} {p.electrical_type} Signal")
            page.insert_text((40, 40), "\n".join(lines), fontsize=8)
        pkg_page = doc.new_page()
        pkg_page.insert_text(
            (40, 40),
            "7 Packaging\nRecommended land pattern for QFN-56 (7x7 mm) Package.\n"
            "Figure 7-1. QFN56 (7x7 mm) Package outline.\n",
            fontsize=9,
        )
        doc.save(pdf_path)
        doc.close()
        return pdf_path

    def test_rereview_p1_sidecar_deleted_tampered_and_copied_alone_all_halt_exit_2(
        self, monkeypatch, tmp_path,
    ):
        """复审 P1：删旁车 / 改旁车 mode 为 offline_ir / 只拷 IR+pending 到他处，三者全部 IR_INTEGRITY_MISMATCH Exit 2 清脏。"""
        import shutil

        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        pdf = self._make_full_pin_table_pdf(tmp_path / "det_full.pdf", chip)

        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "mock-llm")
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)
        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="mock-llm")
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mock_a)

        out_pause = tmp_path / "online_det_pause"
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--out", str(out_pause), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        assert (out_pause / "chip_spec_ir.meta.json").is_file()
        assert (out_pause / "chip_spec_ir.truth.json").is_file()

        pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
        assert pending["context"]["channel_b_mode"] == "deterministic_table"
        assert pending["context"]["channel_b_coverage"] == 1.0
        assert pending["context"]["truth_table_sha256"] is not None
        assert pending["context"]["sidecar_required"] is True
        pending["adjudications"][0].update({
            "epad_x": 4.0, "epad_y": 4.0, "reviewer": "Li", "source": "查 Figure 7-1 人工量取",
        })

        # 向量 1：只拷 IR + pending 到他处（无旁车）→ Exit 2 + IR_INTEGRITY_MISMATCH + 清脏
        copied_dir = tmp_path / "copied_only_ir_pending"
        copied_dir.mkdir()
        shutil.copy2(out_pause / "chip_spec_ir.json", copied_dir / "chip_spec_ir.json")
        (copied_dir / "pending_review.json").write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
        out_v1 = tmp_path / "out_v1_copied"
        out_v1.mkdir()
        (out_v1 / "stale.eprj3").write_text("stale", encoding="utf-8")
        rv1 = runner.invoke(app, [
            "build-from-ir", "--ir", str(copied_dir / "chip_spec_ir.json"),
            "--resolve", str(copied_dir / "pending_review.json"), "--out", str(out_v1),
        ])
        assert rv1.exit_code == 2, rv1.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(rv1.output)["errors"])
        assert _has_dirty_eda_files(out_v1) == []

        # 向量 2：改旁车 channel_b_mode 为 offline_ir → Exit 2 + IR_INTEGRITY_MISMATCH + 清脏
        tamper_dir = tmp_path / "tamper_meta_dir"
        shutil.copytree(out_pause, tamper_dir)
        (tamper_dir / "pending_review.json").write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
        meta = json.loads((tamper_dir / "chip_spec_ir.meta.json").read_text(encoding="utf-8"))
        meta["channel_b_mode"] = "offline_ir"
        (tamper_dir / "chip_spec_ir.meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        out_v2 = tmp_path / "out_v2_tampered_mode"
        out_v2.mkdir()
        (out_v2 / "stale.eprj3").write_text("stale", encoding="utf-8")
        rv2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(tamper_dir / "chip_spec_ir.json"),
            "--resolve", str(tamper_dir / "pending_review.json"), "--out", str(out_v2),
        ])
        assert rv2.exit_code == 2, rv2.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(rv2.output)["errors"])
        assert _has_dirty_eda_files(out_v2) == []

        # 向量 3：原地删除旁车 meta.json → Exit 2 + IR_INTEGRITY_MISMATCH + 清脏
        del_dir = tmp_path / "del_meta_dir"
        shutil.copytree(out_pause, del_dir)
        (del_dir / "pending_review.json").write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
        (del_dir / "chip_spec_ir.meta.json").unlink()
        out_v3 = tmp_path / "out_v3_deleted_meta"
        out_v3.mkdir()
        (out_v3 / "stale.eprj3").write_text("stale", encoding="utf-8")
        rv3 = runner.invoke(app, [
            "build-from-ir", "--ir", str(del_dir / "chip_spec_ir.json"),
            "--resolve", str(del_dir / "pending_review.json"), "--out", str(out_v3),
        ])
        assert rv3.exit_code == 2, rv3.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(rv3.output)["errors"])
        assert _has_dirty_eda_files(out_v3) == []

        # 额外向量 4：篡改 truth.json 快照内容 → Exit 2 + IR_INTEGRITY_MISMATCH
        t_snap_dir = tmp_path / "tamper_truth_snap"
        shutil.copytree(out_pause, t_snap_dir)
        (t_snap_dir / "pending_review.json").write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
        snap = json.loads((t_snap_dir / "chip_spec_ir.truth.json").read_text(encoding="utf-8"))
        snap["pins"][0]["name"] = "EVIL_PIN"
        (t_snap_dir / "chip_spec_ir.truth.json").write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
        out_v4 = tmp_path / "out_v4_tamper_truth"
        rv4 = runner.invoke(app, [
            "build-from-ir", "--ir", str(t_snap_dir / "chip_spec_ir.json"),
            "--resolve", str(t_snap_dir / "pending_review.json"), "--out", str(out_v4),
        ])
        assert rv4.exit_code == 2, rv4.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(rv4.output)["errors"])
        assert _has_dirty_eda_files(out_v4) == []

    def test_rereview_p1_deterministic_table_online_pause_resumes_without_truth_keeping_coverage_1(
        self, monkeypatch, tmp_path,
    ):
        """复审 P1：deterministic_table 在线暂停 → build-from-ir --resolve 无 --truth 续跑补填 → Exit 0 且覆盖率保持 1.0。"""
        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        pdf = self._make_full_pin_table_pdf(tmp_path / "det_resume.pdf", chip)

        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "mock-llm")
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)
        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="mock-llm")
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mock_a)

        out_pause = tmp_path / "det_pause"
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--out", str(out_pause), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        d1 = json.loads(r1.output)
        assert d1["channel_b_mode"] == "deterministic_table"
        assert d1["channel_b_coverage"] == 1.0
        assert d1["channel_b_degraded"] is False

        pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
        pending["adjudications"][0].update({
            "epad_x": 4.0, "epad_y": 4.0, "reviewer": "Engineer_Li", "source": "查 Figure 7-1 人工量取",
        })
        rf = tmp_path / "det_resolve.json"
        rf.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")

        # 刻意不传 --truth 且不传 --layers，验证只读 truth 快照无损复验且不凭空追加 V3_CHANNEL_B_DEGRADED
        out_ok = tmp_path / "det_resolved"
        r2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out_pause / "chip_spec_ir.json"),
            "--resolve", str(rf), "--out", str(out_ok),
        ])
        assert r2.exit_code == 0, r2.output
        d2 = json.loads(r2.output)
        assert d2["status"] == "PASSED"
        assert d2["channel_b_mode"] == "deterministic_table"
        assert d2["channel_b_coverage"] == 1.0
        assert d2["channel_b_degraded"] is False
        assert Path(d2["eprj3"]).is_file()
        assert not _report_has_code(out_ok, "V3_CHANNEL_B_DEGRADED")

    def test_rereview_p1_cross_model_online_pause_resumes_without_truth_keeping_coverage_1(
        self, monkeypatch, tmp_path,
    ):
        """复审 P1：cross_model 在线暂停落盘只读 truth_table 快照 → 无 --truth 续跑补填 → Exit 0 且覆盖率保持 1.0。"""
        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        pdf = self._make_full_pin_table_pdf(tmp_path / "cross_model.pdf", chip)

        monkeypatch.setenv("PINSEAL_API_KEY", "test-key-a")
        monkeypatch.setenv("PINSEAL_MODEL", "mock-llm-a")
        monkeypatch.setenv("PINSEAL_CHANNEL_B_API_KEY", "test-key-b")
        monkeypatch.setenv("PINSEAL_CHANNEL_B_MODEL", "mock-llm-b")
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)

        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="mock-llm-a")
        mock_b, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
        ], model="mock-llm-b")
        monkeypatch.setattr(
            cli_mod, "OpenAICompatibleClient",
            lambda cfg: mock_b if cfg.model == "mock-llm-b" else mock_a,
        )

        out_pause = tmp_path / "cm_pause"
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--out", str(out_pause), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        assert (out_pause / "chip_spec_ir.truth.json").is_file()
        pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
        assert pending["context"]["channel_b_mode"] == "cross_model"
        assert pending["context"]["channel_b_coverage"] == 1.0
        assert pending["context"]["truth_table_sha256"] is not None

        pending["adjudications"][0].update({
            "epad_x": 4.0, "epad_y": 4.0, "reviewer": "Engineer_Li", "source": "查 Figure 7-1 人工量取",
        })
        rf = tmp_path / "cm_resolve.json"
        rf.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")

        out_ok = tmp_path / "cm_resolved"
        r2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out_pause / "chip_spec_ir.json"),
            "--resolve", str(rf), "--out", str(out_ok),
        ])
        assert r2.exit_code == 0, r2.output
        d2 = json.loads(r2.output)
        assert d2["status"] == "PASSED"
        assert d2["channel_b_mode"] == "cross_model"
        assert d2["channel_b_coverage"] == 1.0
        assert d2["channel_b_degraded"] is False
        assert not _report_has_code(out_ok, "V3_CHANNEL_B_DEGRADED")

    def test_rereview_p1_single_channel_unverified_epad_only_stays_exit_3_then_ack_passes_keeping_degraded(
        self, monkeypatch, tmp_path,
    ):
        """复审 P1：single_channel_unverified 暂停 → 仅补 EPAD 不签 ACK 必须仍 Exit 3，签 ACK 后 Exit 0 且降级标注保留。"""
        import fitz

        # 构造无确定性引脚表格的 PDF，触发 single_channel_unverified（coverage=0.0, degraded=True）
        pdf = tmp_path / "single_channel.pdf"
        doc = fitz.open()
        p1 = doc.new_page()
        p1.insert_text((40, 40), "Pinout diagram only (no parseable tabular text rows)\n", fontsize=9)
        p2 = doc.new_page()
        p2.insert_text((40, 40), "Package outline QFN-56 (7x7 mm)\n", fontsize=9)
        doc.save(pdf)
        doc.close()

        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})

        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "mock-llm")
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)
        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="mock-llm")
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mock_a)

        out1 = tmp_path / "sc_pause"
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--out", str(out1), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        d1 = json.loads(r1.output)
        assert d1["channel_b_mode"] == "single_channel_unverified"
        assert d1["channel_b_coverage"] == 0.0
        assert d1["channel_b_degraded"] is True
        review_codes = {i["code"] for i in d1["review_items"]}
        assert {"V3_CHANNEL_B_DEGRADED", "V4_EPAD_DIMS_MISSING"}.issubset(review_codes)

        p1_data = json.loads((out1 / "pending_review.json").read_text(encoding="utf-8"))

        # 仅补 EPAD 不签 ACK_CHANNEL_B_DEGRADED → 必须仍 Exit 3，零脏文件
        epad_only = {
            "ir_sha256": p1_data["ir_sha256"],
            "context": p1_data["context"],
            "context_sha256": p1_data["context_sha256"],
            "adjudications": [{
                "pin_or_field": "EPAD_DIMS",
                "epad_x": 4.0,
                "epad_y": 4.0,
                "reviewer": "Engineer_Li",
                "source": "查 Figure 7-1 人工量取",
            }],
        }
        rf_epad = tmp_path / "sc_epad_only.json"
        rf_epad.write_text(json.dumps(epad_only, ensure_ascii=False), encoding="utf-8")
        out2 = tmp_path / "sc_after_epad_no_ack"
        r2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out1 / "chip_spec_ir.json"),
            "--resolve", str(rf_epad), "--out", str(out2),
        ])
        assert r2.exit_code == 3, r2.output
        d2 = json.loads(r2.output)
        assert d2["channel_b_mode"] == "single_channel_unverified"
        assert d2["channel_b_degraded"] is True
        assert any(i["code"] == "V3_CHANNEL_B_DEGRADED" for i in d2["review_items"])
        assert _has_dirty_eda_files(out2) == []

        # 签 ACK_CHANNEL_B_DEGRADED 后 → Exit 0，且降级标注与人工补填审计双保留
        p2_data = json.loads((out2 / "pending_review.json").read_text(encoding="utf-8"))
        ack_payload = {
            "ir_sha256": p2_data["ir_sha256"],
            "context": p2_data["context"],
            "context_sha256": p2_data["context_sha256"],
            "adjudications": [{
                "pin_or_field": "CHANNEL_B_COVERAGE",
                "chosen_value": "ACK_CHANNEL_B_DEGRADED",
                "reviewer_note": "确认单通道未验证降级放行",
            }],
        }
        rf_ack = tmp_path / "sc_ack.json"
        rf_ack.write_text(json.dumps(ack_payload, ensure_ascii=False), encoding="utf-8")
        out3 = tmp_path / "sc_final_ok"
        r3 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out2 / "chip_spec_ir.json"),
            "--resolve", str(rf_ack), "--out", str(out3),
        ])
        assert r3.exit_code == 0, r3.output
        d3 = json.loads(r3.output)
        assert d3["status"] == "PASSED"
        assert d3["channel_b_mode"] == "single_channel_unverified"
        assert d3["channel_b_coverage"] == 0.0
        assert d3["channel_b_degraded"] is True
        assert d3["manual_epad_fill"]["reviewer"] == "Engineer_Li"
        assert Path(d3["eprj3"]).is_file()
        saved_rep = json.loads((out3 / "verification_report.json").read_text(encoding="utf-8"))
        assert saved_rep["channel_b_degraded"] is True

    def test_rereview_p2_layers_default_inherits_ir_and_explicit_mismatch_not_misreported_as_tamper(
        self, tmp_path,
    ):
        """复审 P2：Step 2a --layers 2 暂停（原 IR 为 4L）→ Step 2b 省略 --layers 正常续跑；显式传不同 --layers 报 RESOLVE_LAYERS_MISMATCH（不误报篡改）。"""
        # 1. 原 IR 含 4 层热过孔配置（如 ESP32-S3 case02 spec_ir）
        chip_4l = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip_4l = chip_4l.model_copy(
            update={"rules": make_rules(thermal_via_rule=make_thermal_rule(board_layers=4))},
        )
        ir_4l = _write_ir(tmp_path / "esp32_4l_raw.json", chip_4l)

        # Step 2a：显式 --layers 2 暂停
        out_pause = tmp_path / "step2a_2l_pause"
        r1 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir_4l), "--out", str(out_pause), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
        assert pending["context"]["board_layers"] == 2
        pending["adjudications"][0].update({
            "epad_x": 4.0, "epad_y": 4.0, "reviewer": "Engineer_Li", "source": "查 Figure 7-1 人工量取",
        })
        rf = tmp_path / "step2b_resolve.json"
        rf.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")

        # Step 2b：省略 --layers → 自动沿用 IR 自身的 2 层板并正常 Exit 0！
        out_ok = tmp_path / "step2b_omit_layers_ok"
        r2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out_pause / "chip_spec_ir.json"),
            "--resolve", str(rf), "--out", str(out_ok),
        ])
        assert r2.exit_code == 0, r2.output
        d2 = json.loads(r2.output)
        assert d2["status"] == "PASSED"
        manifest = json.loads(Path(d2["manifest"]).read_text(encoding="utf-8"))
        t2_vias = next(e for e in manifest["tier2_geometry"] if e["kind"] == "THERMAL_VIAS")
        assert t2_vias["board_layers"] == 2

        # Step 2c：显式传入不同 --layers 4 → 明确拒绝 RESOLVE_LAYERS_MISMATCH（Exit 2），绝不误报 IR_INTEGRITY_MISMATCH！
        out_diff = tmp_path / "step2c_diff_layers"
        out_diff.mkdir()
        (out_diff / "stale.eprj3").write_text("stale", encoding="utf-8")
        r3 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out_pause / "chip_spec_ir.json"),
            "--resolve", str(rf), "--out", str(out_diff), "--layers", "4",
        ])
        assert r3.exit_code == 2, r3.output
        d3 = json.loads(r3.output)
        err_codes = {e["code"] for e in d3["errors"]}
        assert "RESOLVE_LAYERS_MISMATCH" in err_codes
        assert "IR_INTEGRITY_MISMATCH" not in err_codes
        assert _has_dirty_eda_files(out_diff) == []

        # 2. 无热过孔配置的 IR 省略 --layers 时默认 4 层板（L2 pending_review.context.board_layers == 4）
        chip_no_tv = make_chip(make_lqfp48())
        ir_no_tv = _write_ir(tmp_path / "lqfp_no_tv.json", chip_no_tv)
        truth_no_tv = write_truth_json(tmp_path / "truth_no_tv.json", {"1": "VBAT", "2": "PA0_ALT"})
        out_default4 = tmp_path / "default_4l_pause"
        r4 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir_no_tv), "--truth", str(truth_no_tv), "--out", str(out_default4),
        ])
        assert r4.exit_code == 3, r4.output
        pending_4l = json.loads((out_default4 / "pending_review.json").read_text(encoding="utf-8"))
        assert pending_4l["context"]["board_layers"] == 4

    def test_rereview_p2_cli_rejects_dimension_range_max_7_05_and_6_5(self, tmp_path):
        """复审 P2 CLI 端到端：DimensionRange max_mm=7.05 与 6.5 两向量均绝不 Exit 0 且零脏文件。"""
        ir = self._make_qfn56_epad_null_ir(tmp_path)
        chip = ChipSpecIR.model_validate_json(ir.read_text(encoding="utf-8"))

        # 向量 1：max_mm=7.05 (>= body.min_mm=6.9) → ADJUDICATION_REJECTED Exit 3，零脏文件
        rf_705 = tmp_path / "resolve_705.json"
        rf_705.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "EPAD_DIMS",
                "epad_x": {"min_mm": 3.9, "nom_mm": 4.0, "max_mm": 7.05},
                "epad_y": {"min_mm": 3.9, "nom_mm": 4.0, "max_mm": 4.1},
                "reviewer": "Li",
                "source": "查图",
            }],
            layers=2,
        ), ensure_ascii=False), encoding="utf-8")
        out_705 = tmp_path / "out_705"
        r_705 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--resolve", str(rf_705), "--out", str(out_705),
        ])
        assert r_705.exit_code == 3, r_705.output
        assert _report_has_code(out_705, "ADJUDICATION_REJECTED")
        assert _has_dirty_eda_files(out_705) == []

        # 向量 2：max_mm=6.5 (< body.min_mm=6.9 但 >= QFN limit=6.30) → 复验 _check_v4 L1 Exit 2，零脏文件
        rf_65 = tmp_path / "resolve_65.json"
        rf_65.write_text(json.dumps(_resolve_payload_for(
            chip,
            [{
                "pin_or_field": "EPAD_DIMS",
                "epad_x": {"min_mm": 3.9, "nom_mm": 4.0, "max_mm": 6.5},
                "epad_y": {"min_mm": 3.9, "nom_mm": 4.0, "max_mm": 4.1},
                "reviewer": "Li",
                "source": "查图",
            }],
            layers=2,
        ), ensure_ascii=False), encoding="utf-8")
        out_65 = tmp_path / "out_65"
        r_65 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--resolve", str(rf_65), "--out", str(out_65),
        ])
        assert r_65.exit_code == 2, r_65.output
        assert any(e["code"] == "V4_PACKAGE_DIM_INCONSISTENT" for e in json.loads(r_65.output)["errors"])
        assert _has_dirty_eda_files(out_65) == []

    # ---- 三审打回全量回归：P1-1 无 resolve 旁车强校验 / P1-2 board_layers 核对与零有效命中 /
    #      IR 内嵌 audit_context 锚点与 P1-3 A/B/C 单文件篡改 / P2-1 伪造模型名与签字人拦截 ----

    def test_third_review_p1_1_no_resolve_validates_sidecar_and_never_trusts_corrupt_ingest(
        self, monkeypatch, tmp_path,
    ):
        """三审 P1-1：无 --resolve 路径若存在 .meta.json，必须完整校验 context_sha256/ir_sha256/channel_b_mode/ingest_metrics，失败 Exit 2 清脏且绝不采信损坏旁车。"""
        import shutil

        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        pdf = self._make_full_pin_table_pdf(tmp_path / "p1_1_det.pdf", chip)

        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "real-model-v1")
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)
        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="real-model-v1")
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mock_a)

        out_pause = tmp_path / "p1_1_pause"
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--out", str(out_pause), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output

        def _mut_ctx_hash(meta: dict) -> None:
            meta["context_sha256"] = "0" * 64
            meta["ingest_metrics"]["models"] = ["forged-model-99"]

        def _mut_ir_hash(meta: dict) -> None:
            meta["ir_sha256"] = "f" * 64
            meta["ingest_metrics"]["models"] = ["forged-model-99"]

        def _mut_mode_offline(meta: dict) -> None:
            meta["channel_b_mode"] = "offline_ir"
            meta["ingest_metrics"]["models"] = ["forged-model-99"]

        def _mut_forged_model_only(meta: dict) -> None:
            meta["ingest_metrics"]["models"] = ["forged-model-99"]

        for label, mutator in [
            ("bad_context_sha256", _mut_ctx_hash),
            ("bad_ir_sha256", _mut_ir_hash),
            ("bad_channel_b_mode", _mut_mode_offline),
            ("forged_ingest_model", _mut_forged_model_only),
        ]:
            case_dir = tmp_path / f"p1_1_{label}"
            shutil.copytree(out_pause, case_dir)
            meta_path = case_dir / "chip_spec_ir.meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            mutator(meta)
            meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

            out_run = tmp_path / f"p1_1_out_{label}"
            out_run.mkdir()
            (out_run / "stale.eprj3").write_text("stale", encoding="utf-8")
            res = runner.invoke(app, [
                "build-from-ir", "--ir", str(case_dir / "chip_spec_ir.json"), "--out", str(out_run),
            ])
            assert res.exit_code == 2, f"{label}: {res.output}"
            data = json.loads(res.output)
            assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in data["errors"]), label
            assert _has_dirty_eda_files(out_run) == [], label
            assert "forged-model-99" not in res.output, f"{label} 不得采信损坏旁车的 ingest_metrics"
            assert "forged-model-99" not in (out_run / "audit_report.html").read_text(encoding="utf-8")

    def test_third_review_p1_2_board_layers_check_and_zero_effective_resolve_rejected_exit_2(
        self, tmp_path,
    ):
        """三审 P1-2：--resolve 强制核对 bound_ctx.board_layers == IR thermal_via_rule.board_layers；零有效命中（空或全 UNUSED）拒绝 Exit 2。"""
        # 1. IR thermal_via_rule.board_layers == 4，但 pending_review 声称 board_layers == 2（含合法自算 context_sha256）
        chip_4l = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip_4l = chip_4l.model_copy(
            update={"rules": make_rules(thermal_via_rule=make_thermal_rule(board_layers=4))},
        )
        ir_4l = _write_ir(tmp_path / "ir_4l.json", chip_4l)
        ir_4l_hash = _ir_hash_for(chip_4l, layers=None)
        mismatched_ctx = cli_mod.ResolveContext(
            board_layers=2,
            channel_b_mode="offline_ir",
            channel_b_verified_pins=None,
            channel_b_total_pins=None,
            channel_b_coverage=None,
            channel_b_degraded=False,
            truth_table_sha256=None,
            sidecar_required=False,
            ingest_metrics_sha256=None,
            manual_epad_fill_sha256=None,
        )
        bad_layers_resolve = tmp_path / "bad_layers_ctx.json"
        bad_layers_resolve.write_text(json.dumps({
            "ir_sha256": ir_4l_hash,
            "context": mismatched_ctx.to_dict(),
            "context_sha256": cli_mod.compute_context_sha256(ir_4l_hash, mismatched_ctx),
            "adjudications": [{
                "pin_or_field": "EPAD_DIMS", "epad_x": 4.0, "epad_y": 4.0,
                "reviewer": "Li", "source": "查 Figure 7-1",
            }],
        }, ensure_ascii=False), encoding="utf-8")

        # 无论是否传 --layers 2，均必须报 IR_INTEGRITY_MISMATCH Exit 2 清脏
        for extra_args, tag in [([], "no_layers"), (["--layers", "2"], "with_layers_2")]:
            out_bl = tmp_path / f"out_bl_{tag}"
            out_bl.mkdir()
            (out_bl / "stale.eprj3").write_text("stale", encoding="utf-8")
            res = runner.invoke(app, [
                "build-from-ir", "--ir", str(ir_4l), "--resolve", str(bad_layers_resolve),
                "--out", str(out_bl), *extra_args,
            ])
            assert res.exit_code == 2, f"{tag}: {res.output}"
            assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(res.output)["errors"])
            assert _has_dirty_eda_files(out_bl) == []

        # 2. --resolve 零有效命中（空 adjudications 或全 UNUSED）在 PASSED 与 L2 两种 IR 上均必须拒绝 Exit 2，绝不静默 Exit 0
        chip_ok = make_chip(make_lqfp48())
        ir_ok = _write_ir(tmp_path / "ok_lqfp.json", chip_ok)
        for label, adjs in [
            ("empty_on_passed", []),
            ("all_unused_on_passed", [{"pin_or_field": "999", "chosen_value": "FOO", "reviewer_note": "noop"}]),
        ]:
            rf = tmp_path / f"zero_{label}.json"
            rf.write_text(json.dumps(_resolve_payload_for(chip_ok, adjs, layers=2), ensure_ascii=False), encoding="utf-8")
            out_z = tmp_path / f"out_zero_{label}"
            out_z.mkdir()
            (out_z / "stale.eprj3").write_text("stale", encoding="utf-8")
            rz = runner.invoke(app, [
                "build-from-ir", "--ir", str(ir_ok), "--resolve", str(rf), "--out", str(out_z), "--layers", "2",
            ])
            assert rz.exit_code == 2, f"{label}: {rz.output}"
            assert any(e["code"] == "ADJUDICATION_NO_EFFECTIVE_MATCH" for e in json.loads(rz.output)["errors"])
            assert _has_dirty_eda_files(out_z) == []

        # L2 态下传入空 adjudications 或全 UNUSED 同样拒绝 Exit 2
        ir_l2 = self._make_qfn56_epad_null_ir(tmp_path)
        chip_l2 = ChipSpecIR.model_validate_json(ir_l2.read_text(encoding="utf-8"))
        for label, adjs in [
            ("empty_on_l2", []),
            ("all_unused_on_l2", [{"pin_or_field": "999", "chosen_value": "FOO", "reviewer_note": "noop"}]),
        ]:
            rf = tmp_path / f"zero_{label}.json"
            rf.write_text(json.dumps(_resolve_payload_for(chip_l2, adjs, layers=2), ensure_ascii=False), encoding="utf-8")
            out_z = tmp_path / f"out_zero_{label}"
            rz = runner.invoke(app, [
                "build-from-ir", "--ir", str(ir_l2), "--resolve", str(rf), "--out", str(out_z), "--layers", "2",
            ])
            assert rz.exit_code == 2, f"{label}: {rz.output}"
            assert any(e["code"] == "ADJUDICATION_NO_EFFECTIVE_MATCH" for e in json.loads(rz.output)["errors"])
            assert _has_dirty_eda_files(out_z) == []

    def test_third_review_p1_3_ir_embedded_audit_anchor_blocks_single_file_tamper_a_b_c(
        self, monkeypatch, tmp_path,
    ):
        """三审 P1-3（单文件版 A/B/C）：上下文锚点嵌入 chip_spec_ir.json，删旁车 / 只改 pending 重算哈希 / 只改旁车重算哈希三类单文件篡改全部 Exit 2。"""
        import shutil

        import fitz

        # 构造 single_channel_unverified 在线 L2 暂停（EPAD 缺失 + 通道 B 0 覆盖）
        pdf = tmp_path / "p1_3_sc.pdf"
        doc = fitz.open()
        p1 = doc.new_page()
        p1.insert_text((40, 40), "Pinout diagram only (no parseable rows)\n", fontsize=9)
        p2 = doc.new_page()
        p2.insert_text((40, 40), "Package outline QFN-56 (7x7 mm)\n", fontsize=9)
        doc.save(pdf)
        doc.close()

        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "real-online-model")
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)
        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="real-online-model")
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mock_a)

        out_pause = tmp_path / "p1_3_pause"
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--out", str(out_pause), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output

        # 核验 chip_spec_ir.json 内嵌 audit_context 锚点完整落盘
        paused_ir = json.loads((out_pause / "chip_spec_ir.json").read_text(encoding="utf-8"))
        assert paused_ir["audit_context"] is not None
        assert paused_ir["audit_context"]["channel_b_mode"] == "single_channel_unverified"
        assert paused_ir["audit_context"]["channel_b_coverage"] == 0.0
        assert paused_ir["audit_context"]["channel_b_degraded"] is True
        assert paused_ir["audit_context"]["ingest_summary"]["models"] == ["real-online-model"]

        base_pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
        valid_adjs = [{
            "pin_or_field": "EPAD_DIMS", "epad_x": 4.0, "epad_y": 4.0,
            "reviewer": "Li", "source": "查 Figure 7-1 人工量取",
        }]

        # 向量 A（单文件删旁车）：删 .meta.json，--resolve 与无 --resolve 均必须 Exit 2
        dir_a = tmp_path / "vec_a_del_meta"
        shutil.copytree(out_pause, dir_a)
        (dir_a / "chip_spec_ir.meta.json").unlink()
        pa = json.loads(json.dumps(base_pending))
        pa["adjudications"] = valid_adjs
        (dir_a / "pending_review.json").write_text(json.dumps(pa, ensure_ascii=False), encoding="utf-8")
        out_a = tmp_path / "out_vec_a"
        ra = runner.invoke(app, [
            "build-from-ir", "--ir", str(dir_a / "chip_spec_ir.json"),
            "--resolve", str(dir_a / "pending_review.json"), "--out", str(out_a),
        ])
        assert ra.exit_code == 2, ra.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(ra.output)["errors"])
        assert _has_dirty_eda_files(out_a) == []
        # 无 --resolve 时同样因 IR 内嵌 audit_context 要求旁车而拦截 Exit 2
        out_a_nores = tmp_path / "out_vec_a_nores"
        ra2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(dir_a / "chip_spec_ir.json"), "--out", str(out_a_nores),
        ])
        assert ra2.exit_code == 2, ra2.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(ra2.output)["errors"])

        # 向量 B（只改 pending_review.json 并重算 context_sha256，企图伪造 offline_ir 绕过 single_channel_unverified！）
        dir_b = tmp_path / "vec_b_forge_pending"
        shutil.copytree(out_pause, dir_b)
        forged_ctx = cli_mod.ResolveContext(
            board_layers=2,
            channel_b_mode="offline_ir",
            channel_b_verified_pins=None,
            channel_b_total_pins=None,
            channel_b_coverage=None,
            channel_b_degraded=False,
            truth_table_sha256=None,
            sidecar_required=False,
            ingest_metrics_sha256=None,
            manual_epad_fill_sha256=None,
        )
        forged_pending = {
            "part_number": base_pending["part_number"],
            "ir_sha256": base_pending["ir_sha256"],
            "context": forged_ctx.to_dict(),
            "context_sha256": cli_mod.compute_context_sha256(base_pending["ir_sha256"], forged_ctx),
            "adjudications": valid_adjs,
        }
        (dir_b / "pending_review.json").write_text(json.dumps(forged_pending, ensure_ascii=False), encoding="utf-8")
        out_b = tmp_path / "out_vec_b"
        rb = runner.invoke(app, [
            "build-from-ir", "--ir", str(dir_b / "chip_spec_ir.json"),
            "--resolve", str(dir_b / "pending_review.json"), "--out", str(out_b),
        ])
        assert rb.exit_code == 2, rb.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(rb.output)["errors"])
        assert _has_dirty_eda_files(out_b) == []
        # 即使攻击者同时删掉旁车再只改 pending 重算哈希，IR 内嵌 audit_context 锚点依然独立拦截 Exit 2！
        (dir_b / "chip_spec_ir.meta.json").unlink()
        out_b2 = tmp_path / "out_vec_b_no_meta"
        rb2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(dir_b / "chip_spec_ir.json"),
            "--resolve", str(dir_b / "pending_review.json"), "--out", str(out_b2),
        ])
        assert rb2.exit_code == 2, rb2.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(rb2.output)["errors"])
        assert _has_dirty_eda_files(out_b2) == []

        # 向量 C（只改旁车 .meta.json 并重算旁车自身 context_sha256，企图伪造模型名与 offline_ir）
        dir_c = tmp_path / "vec_c_forge_sidecar"
        shutil.copytree(out_pause, dir_c)
        pc = json.loads(json.dumps(base_pending))
        pc["adjudications"] = valid_adjs
        (dir_c / "pending_review.json").write_text(json.dumps(pc, ensure_ascii=False), encoding="utf-8")
        sc = json.loads((dir_c / "chip_spec_ir.meta.json").read_text(encoding="utf-8"))
        sc["ingest_metrics"]["models"] = ["forged-model-x"]
        sc_ing_hash = cli_mod.compute_ingest_audit_sha256(cli_mod.extract_ingest_audit(sc["ingest_metrics"]))
        sc["ingest_metrics_sha256"] = sc_ing_hash
        sc_ctx, err = cli_mod._parse_resolve_context(sc)
        assert err is None and sc_ctx is not None
        sc["context_sha256"] = cli_mod.compute_context_sha256(sc["ir_sha256"], sc_ctx)
        (dir_c / "chip_spec_ir.meta.json").write_text(json.dumps(sc, ensure_ascii=False), encoding="utf-8")
        out_c = tmp_path / "out_vec_c"
        rc = runner.invoke(app, [
            "build-from-ir", "--ir", str(dir_c / "chip_spec_ir.json"),
            "--resolve", str(dir_c / "pending_review.json"), "--out", str(out_c),
        ])
        assert rc.exit_code == 2, rc.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(rc.output)["errors"])
        assert "forged-model-x" not in rc.output
        assert _has_dirty_eda_files(out_c) == []

    def test_third_review_p2_1_forged_model_name_and_forged_reviewer_in_sidecar_blocked(
        self, monkeypatch, tmp_path,
    ):
        """三审 P2-1：ingest_metrics 与 manual_epad_fill 纳入上下文哈希，伪造模型名或人工签字人一律 IR_INTEGRITY_MISMATCH Exit 2。"""
        import shutil

        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        truth_map = {p.number: p.name for p in chip.pin_table.pins}
        truth_map["2"] = "GPIO2_TRUTH"
        truth_file = write_truth_json(tmp_path / "p2_1_truth.json", truth_map)
        pdf = self._make_full_pin_table_pdf(tmp_path / "p2_1.pdf", chip)

        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "genuine-model")
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)
        mock_a, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="genuine-model")
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mock_a)

        # Step 1：在线 L2 暂停（EPAD 缺失 + 脚 2 拼写差异）
        out1 = tmp_path / "p2_1_step1"
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--truth", str(truth_file), "--out", str(out1), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        p1 = json.loads((out1 / "pending_review.json").read_text(encoding="utf-8"))
        assert p1["context"]["ingest_metrics_sha256"] is not None
        assert p1["context"]["manual_epad_fill_sha256"] is None

        # Step 2：仅补填 EPAD，暂停落盘 manual_epad_fill（签字人 Genuine_Zhou）并纳入 manual_epad_fill_sha256 + IR.audit_context
        rf1 = tmp_path / "p2_1_epad.json"
        rf1.write_text(json.dumps({
            "ir_sha256": p1["ir_sha256"],
            "context": p1["context"],
            "context_sha256": p1["context_sha256"],
            "adjudications": [{
                "pin_or_field": "EPAD_DIMS", "epad_x": 4.0, "epad_y": 4.0,
                "reviewer": "Genuine_Zhou", "source": "查 Figure 7-1 人工量取",
            }],
        }, ensure_ascii=False), encoding="utf-8")
        out2 = tmp_path / "p2_1_step2"
        r2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out1 / "chip_spec_ir.json"),
            "--resolve", str(rf1), "--out", str(out2),
        ])
        assert r2.exit_code == 3, r2.output
        p2 = json.loads((out2 / "pending_review.json").read_text(encoding="utf-8"))
        assert p2["context"]["manual_epad_fill_sha256"] is not None
        ir2 = json.loads((out2 / "chip_spec_ir.json").read_text(encoding="utf-8"))
        assert ir2["audit_context"]["manual_epad_fill"]["reviewer"] == "Genuine_Zhou"

        pin_resolve_payload = {
            "ir_sha256": p2["ir_sha256"],
            "context": p2["context"],
            "context_sha256": p2["context_sha256"],
            "adjudications": [{
                "pin_or_field": "2", "chosen_value": "GPIO2_TRUTH", "reviewer_note": "确认",
            }],
        }

        # 伪造 1：篡改旁车 manual_epad_fill.reviewer 为 Forged_Boss → 拦截 Exit 2 且绝不泄露伪造签字人
        dir_rev = tmp_path / "forge_reviewer"
        shutil.copytree(out2, dir_rev)
        meta_rev = json.loads((dir_rev / "chip_spec_ir.meta.json").read_text(encoding="utf-8"))
        meta_rev["manual_epad_fill"]["reviewer"] = "Forged_Boss"
        (dir_rev / "chip_spec_ir.meta.json").write_text(json.dumps(meta_rev, ensure_ascii=False), encoding="utf-8")
        rf_rev = tmp_path / "rf_rev.json"
        rf_rev.write_text(json.dumps(pin_resolve_payload, ensure_ascii=False), encoding="utf-8")
        out_rev = tmp_path / "out_forge_rev"
        r_rev = runner.invoke(app, [
            "build-from-ir", "--ir", str(dir_rev / "chip_spec_ir.json"),
            "--resolve", str(rf_rev), "--out", str(out_rev),
        ])
        assert r_rev.exit_code == 2, r_rev.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(r_rev.output)["errors"])
        assert "Forged_Boss" not in r_rev.output
        assert "Forged_Boss" not in (out_rev / "audit_report.html").read_text(encoding="utf-8")
        assert _has_dirty_eda_files(out_rev) == []

        # 伪造 2：篡改旁车 ingest_metrics.models 为 ["Forged_Model_GPT99"] → 拦截 Exit 2 且绝不泄露伪造模型名
        dir_mod = tmp_path / "forge_model"
        shutil.copytree(out2, dir_mod)
        meta_mod = json.loads((dir_mod / "chip_spec_ir.meta.json").read_text(encoding="utf-8"))
        meta_mod["ingest_metrics"]["models"] = ["Forged_Model_GPT99"]
        (dir_mod / "chip_spec_ir.meta.json").write_text(json.dumps(meta_mod, ensure_ascii=False), encoding="utf-8")
        out_mod = tmp_path / "out_forge_mod"
        r_mod = runner.invoke(app, [
            "build-from-ir", "--ir", str(dir_mod / "chip_spec_ir.json"),
            "--resolve", str(rf_rev), "--out", str(out_mod),
        ])
        assert r_mod.exit_code == 2, r_mod.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(r_mod.output)["errors"])
        assert "Forged_Model_GPT99" not in r_mod.output
        assert "Forged_Model_GPT99" not in (out_mod / "audit_report.html").read_text(encoding="utf-8")
        assert _has_dirty_eda_files(out_mod) == []

    @pytest.mark.parametrize("forged_sidecar_required", [False, True])
    def test_fourth_review_forged_sidecar_on_offline_ir_without_audit_context_blocked_zero_leak(
        self, tmp_path, forged_sidecar_required,
    ):
        """四审项 1：离线 IR（audit_context=None）+ 新建伪造旁车（含 sidecar_required=false 与 true 变体，哈希按公开算法填对），无 --resolve 必须 Exit 2 清脏且零泄露。"""
        chip = make_chip(make_qfn56())
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})
        assert chip.audit_context is None

        work_dir = tmp_path / f"forged_sc_{forged_sidecar_required}"
        work_dir.mkdir()
        ir_path = _write_ir(work_dir / "chip_spec_ir.json", chip)
        ir_hash = _ir_hash_for(chip, layers=None)

        forged_ingest = {
            "channel_b_mode": "offline_ir",
            "models": ["Forged_Super_LLM_9000"],
            "located": {
                "pinout_pages": [1],
                "package_pages": [2],
                "rule_pages": [3],
                "vector_only_package_pages": [77],
            },
            "llm_calls": 3,
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
        }
        forged_manual = {
            "epad_x_mm": 4.0,
            "epad_y_mm": 4.0,
            "reviewer": "Forged_Chief_Reviewer",
            "source": "Forged_Drawing_Source",
            "reviewer_note": "forged note",
        }
        forged_ctx = cli_mod.ResolveContext(
            board_layers=2,
            channel_b_mode="offline_ir",
            channel_b_verified_pins=None,
            channel_b_total_pins=None,
            channel_b_coverage=None,
            channel_b_degraded=False,
            truth_table_sha256=None,
            sidecar_required=forged_sidecar_required,
            ingest_metrics_sha256=cli_mod.compute_ingest_audit_sha256(
                cli_mod.extract_ingest_audit(forged_ingest),
            ),
            manual_epad_fill_sha256=cli_mod.compute_manual_epad_sha256(
                cli_mod.extract_manual_epad_audit(forged_manual),
            ),
        )
        forged_meta = {
            "ir_sha256": ir_hash,
            **forged_ctx.to_dict(),
            "context_sha256": cli_mod.compute_context_sha256(ir_hash, forged_ctx),
            "ingest_metrics": forged_ingest,
            "manual_epad_fill": forged_manual,
        }
        (work_dir / "chip_spec_ir.meta.json").write_text(
            json.dumps(forged_meta, ensure_ascii=False, indent=2), encoding="utf-8",
        )

        out_dir = tmp_path / f"out_forged_{forged_sidecar_required}"
        out_dir.mkdir()
        (out_dir / "stale.eprj3").write_text("stale", encoding="utf-8")

        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir_path), "--out", str(out_dir),
        ])
        assert res.exit_code == 2, res.output
        data = json.loads(res.output)
        assert data["status"] == "HARD_HALTED"
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in data["errors"])
        assert _has_dirty_eda_files(out_dir) == []
        # 旁车内容零泄露到 CLI JSON / audit_report.html / verification_report.json / 输出 IR
        assert not (out_dir / "chip_spec_ir.json").exists()
        html_text = (out_dir / "audit_report.html").read_text(encoding="utf-8")
        rep_text = (out_dir / "verification_report.json").read_text(encoding="utf-8")
        for secret in ("Forged_Super_LLM_9000", "Forged_Chief_Reviewer", "Forged_Drawing_Source"):
            assert secret not in res.output
            assert secret not in html_text
            assert secret not in rep_text

    def test_fourth_review_forged_sidecar_inconsistent_with_should_write_sidecar_blocked(
        self, tmp_path,
    ):
        """四审项 1 补充：即使 IR 带离线 audit_context，若新建旁车声明 sidecar_required=True 但与 _should_write_sidecar=False 矛盾，仍须 Exit 2 拦截。"""
        ir_null = self._make_qfn56_epad_null_ir(tmp_path)
        pause_dir = tmp_path / "offline_pause_with_anchor"
        r1 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir_null), "--out", str(pause_dir), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        assert not (pause_dir / "chip_spec_ir.meta.json").exists()

        paused_ir_path = pause_dir / "chip_spec_ir.json"
        paused_chip = ChipSpecIR.model_validate_json(paused_ir_path.read_text(encoding="utf-8"))
        assert paused_chip.audit_context is not None
        ir_hash = cli_mod.compute_chip_ir_sha256(paused_chip)

        fake_ctx = cli_mod.ResolveContext(
            board_layers=2,
            channel_b_mode="offline_ir",
            channel_b_verified_pins=None,
            channel_b_total_pins=None,
            channel_b_coverage=None,
            channel_b_degraded=False,
            truth_table_sha256=None,
            sidecar_required=True,  # 与 _should_write_sidecar(offline_ir, None, None)=False 矛盾
            ingest_metrics_sha256=None,
            manual_epad_fill_sha256=None,
        )
        fake_meta = {
            "ir_sha256": ir_hash,
            **fake_ctx.to_dict(),
            "context_sha256": cli_mod.compute_context_sha256(ir_hash, fake_ctx),
        }
        (pause_dir / "chip_spec_ir.meta.json").write_text(
            json.dumps(fake_meta, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        out_dir = tmp_path / "out_fake_should_write"
        out_dir.mkdir()
        (out_dir / "stale.eprj3").write_text("stale", encoding="utf-8")
        res = runner.invoke(app, [
            "build-from-ir", "--ir", str(paused_ir_path), "--out", str(out_dir),
        ])
        assert res.exit_code == 2, res.output
        assert any(e["code"] == "IR_INTEGRITY_MISMATCH" for e in json.loads(res.output)["errors"])
        assert _has_dirty_eda_files(out_dir) == []
        assert not (out_dir / "chip_spec_ir.json").exists()


# ---------------------------------------------------------------- 五审整改：vlm_evidence PNG 复核 + 在线 --resolve vlm_ocr_sha256 校验


def _make_vector_only_datasheet(pdf_path: Path) -> Path:
    """构造 p.1 引脚表 + p.2 高矢量无文字机械图的合成 datasheet（触发 VLM+OCR 对账通道）。"""
    import fitz

    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((40, 40), "Pin definitions QFN-56\n1 VBAT Power\n2 P2 IO\n", fontsize=9)
    p2 = doc.new_page()
    prose = (
        "7 Packaging\nRecommended land pattern for QFN-56 (7x7 mm) Package.\n"
        "Figure 7-1. QFN56 (7x7 mm) Package outline.\n"
    ) + ("Packaging mechanical outline notes without numeric values. " * 12)
    p2.insert_text((40, 40), prose, fontsize=9)
    for k in range(1050):
        sh = p2.new_shape()
        sh.draw_rect(fitz.Rect(40 + (k % 50) * 8, 280 + (k // 50) * 8, 45 + (k % 50) * 8, 285 + (k // 50) * 8))
        sh.finish(color=(0, 0, 0), width=0.4)
        sh.commit()
    doc.save(pdf_path)
    doc.close()
    return pdf_path


def _mocked_online_build_env(monkeypatch, chip):
    """构造确定性在线提取 mock（pin/package/rules 三连响应），返回客户端工厂。"""

    def _mk():
        return _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ], model="deepseek-v4.1-flash-1214-cheap")[0]

    return _mk


class TestVlmOcrEvidenceIntegrity:
    """验收向量 4：篡改 vlm_evidence PNG 后 build-from-ir Exit 2；在线 --resolve 补 vlm_ocr_sha256 校验。"""

    def test_tampered_vlm_evidence_png_blocks_build_from_ir(self, monkeypatch, tmp_path):
        import shutil

        pdf = _make_vector_only_datasheet(tmp_path / "esp32_vec.pdf")
        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "deepseek-v4.1-flash-1214-cheap")
        monkeypatch.delenv("PINSEAL_VLM_API_KEY", raising=False)
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)

        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        mk = _mocked_online_build_env(monkeypatch, chip)
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mk())

        out1 = tmp_path / "pause"
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--out", str(out1), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        evidence = out1 / "vlm_evidence"
        assert evidence.is_dir()
        pngs = sorted(evidence.glob("*.png"))
        assert pngs, "矢量页渲染证据（vlm_evidence PNG）必须已落盘"
        # 暂停 IR 内嵌 VLM+OCR 审计与渲染图哈希
        paused_ir = json.loads((out1 / "chip_spec_ir.json").read_text(encoding="utf-8"))
        rendered = paused_ir["audit_context"]["vlm_ocr_audit"]["rendered_images"]
        assert rendered and all(r["sha256"] for r in rendered)

        # 对照：证据未篡改 → PNG 复核通过 → 照常 L2 Exit 3
        ctrl_out = tmp_path / "ctrl"
        r_ctrl = runner.invoke(app, [
            "build-from-ir", "--ir", str(out1 / "chip_spec_ir.json"),
            "--out", str(ctrl_out), "--layers", "2",
        ])
        assert r_ctrl.exit_code == 3, r_ctrl.output
        assert "IR_INTEGRITY_MISMATCH" not in r_ctrl.output

        # 篡改任一 vlm_evidence PNG → build-from-ir Exit 2（IR_INTEGRITY_MISMATCH，零脏文件）
        tampered = tmp_path / "tampered"
        shutil.copytree(out1, tampered)
        target = min(tampered.glob("vlm_evidence/*.png"))
        target.write_bytes(target.read_bytes() + b"\x00TAMPERED")
        r_tam = runner.invoke(app, [
            "build-from-ir", "--ir", str(tampered / "chip_spec_ir.json"),
            "--out", str(tmp_path / "tam_out"), "--layers", "2",
        ])
        assert r_tam.exit_code == 2, r_tam.output
        assert "IR_INTEGRITY_MISMATCH" in r_tam.output
        assert "vlm_evidence 渲染图哈希不匹配" in r_tam.output
        assert _has_dirty_eda_files(tmp_path / "tam_out") == []

        # 删除渲染图同样拦截（证据链破坏）
        deleted = tmp_path / "deleted"
        shutil.copytree(out1, deleted)
        min(deleted.glob("vlm_evidence/*.png")).unlink()
        r_del = runner.invoke(app, [
            "build-from-ir", "--ir", str(deleted / "chip_spec_ir.json"),
            "--out", str(tmp_path / "del_out"), "--layers", "2",
        ])
        assert r_del.exit_code == 2, r_del.output
        assert "vlm_evidence 渲染图缺失" in r_del.output

        # 删除整个 vlm_evidence/ 目录（证据链破坏）→ fail-closed Exit 2（复测整改：不再放行）
        wiped = tmp_path / "wiped"
        shutil.copytree(out1, wiped)
        shutil.rmtree(wiped / "vlm_evidence")
        r_wipe = runner.invoke(app, [
            "build-from-ir", "--ir", str(wiped / "chip_spec_ir.json"),
            "--out", str(tmp_path / "wipe_out"), "--layers", "2",
        ])
        assert r_wipe.exit_code == 2, r_wipe.output
        assert "IR_INTEGRITY_MISMATCH" in r_wipe.output
        assert "证据目录缺失" in r_wipe.output
        assert _has_dirty_eda_files(tmp_path / "wipe_out") == []

        # 多步 --resolve 换目录续跑：落盘时同步携带已验 PNG，证据复核不误杀
        out2 = tmp_path / "step2"
        r_step2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out1 / "chip_spec_ir.json"),
            "--resolve", str(out1 / "pending_review.json"),
            "--out", str(out2), "--layers", "2",
        ])
        assert r_step2.exit_code == 3, r_step2.output  # 未签字 → 仍停 L2（证据已随迁）
        step2_evidence = sorted((out2 / "vlm_evidence").glob("*.png"))
        assert step2_evidence, "多步 --resolve 落盘必须同步携带 vlm_evidence PNG"
        # 换目录后的下游 IR 证据复核通过（无 IR_INTEGRITY_MISMATCH）
        assert "IR_INTEGRITY_MISMATCH" not in r_step2.output
        out3 = tmp_path / "step3_check"
        r_step3 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out2 / "chip_spec_ir.json"),
            "--out", str(out3), "--layers", "2",
        ])
        assert r_step3.exit_code == 3, r_step3.output
        assert "IR_INTEGRITY_MISMATCH" not in r_step3.output

    def test_online_resolve_vlm_ocr_sha256_drift_blocked(self, monkeypatch, tmp_path):
        """在线 build --resolve：上下文绑定的 vlm_ocr_sha256 与实时对账审计哈希不一致 → Exit 2。"""
        pdf = _make_vector_only_datasheet(tmp_path / "esp32_vec2.pdf")
        monkeypatch.setenv("PINSEAL_API_KEY", "test-key")
        monkeypatch.setenv("PINSEAL_MODEL", "deepseek-v4.1-flash-1214-cheap")
        monkeypatch.delenv("PINSEAL_VLM_API_KEY", raising=False)
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_CHANNEL_B_MODEL", raising=False)

        chip = make_chip(make_qfn56(epad_x=None, epad_y=None))
        mk = _mocked_online_build_env(monkeypatch, chip)

        out1 = tmp_path / "pause"
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mk())
        r1 = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--out", str(out1), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        pending = json.loads((out1 / "pending_review.json").read_text(encoding="utf-8"))
        assert "vlm_ocr_sha256" in pending["context"], "在线暂停必须绑定 VLM+OCR 审计哈希"

        # 对照：正确 vlm_ocr_sha256 → 完整性校验通过（不签 EPAD 仍停 L2，Exit 3）
        out_ok = tmp_path / "resolve_ok"
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mk())
        r_ok = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--resolve", str(out1 / "pending_review.json"),
            "--out", str(out_ok), "--layers", "2",
        ])
        assert r_ok.exit_code == 3, r_ok.output
        assert "IR_INTEGRITY_MISMATCH" not in r_ok.output

        # 篡改 vlm_ocr_sha256 并重签 context_sha256 → 实时审计哈希不匹配 → Exit 2
        drifted = json.loads(json.dumps(pending))
        drifted["context"]["vlm_ocr_sha256"] = "f" * 64
        parsed_ctx, ctx_err = cli_mod._parse_resolve_context(drifted["context"])
        assert ctx_err is None and parsed_ctx is not None
        drifted["context_sha256"] = cli_mod.compute_context_sha256(drifted["ir_sha256"], parsed_ctx)
        rf = tmp_path / "drifted_resolve.json"
        rf.write_text(json.dumps(drifted, ensure_ascii=False), encoding="utf-8")
        out_bad = tmp_path / "resolve_drift"
        monkeypatch.setattr(cli_mod, "OpenAICompatibleClient", lambda cfg: mk())
        r_bad = runner.invoke(app, [
            "build", "--pdf", str(pdf), "--chip", "ESP32-S3", "--package", "QFN-56",
            "--resolve", str(rf), "--out", str(out_bad), "--layers", "2",
        ])
        assert r_bad.exit_code == 2, r_bad.output
        assert "IR_INTEGRITY_MISMATCH" in r_bad.output
        assert "vlm_ocr_sha256" in r_bad.output
        assert _has_dirty_eda_files(out_bad) == []


class TestEpadZeroL2Channel:
    """复测整改 1：EPAD 零值/半零保留 L2 通道——build-from-ir Exit 3 产 pending → 补填 4.0×4.0 → Exit 0。"""

    @pytest.mark.parametrize("epad", [dim(0, 0, 0), dim(0, 4, 4.05)], ids=["all_zero", "half_zero"])
    def test_epad_zero_pause_then_manual_resolve_exit0(self, tmp_path, epad):
        chip = make_chip(make_qfn56(epad_x=epad, epad_y=epad))
        ir = _write_ir(tmp_path / "epad_zero.json", chip)

        # Step 1：离线 build-from-ir → L2 Exit 3 产 pending_review.json（绝不 L1、绝不 0×0 假焊盘）
        out1 = tmp_path / "pause"
        r1 = runner.invoke(app, [
            "build-from-ir", "--ir", str(ir), "--out", str(out1), "--layers", "2",
        ])
        assert r1.exit_code == 3, r1.output
        assert "IR_INTEGRITY_MISMATCH" not in r1.output
        assert (out1 / "pending_review.json").is_file()
        paused = json.loads((out1 / "chip_spec_ir.json").read_text(encoding="utf-8"))
        assert paused["package"]["epad_x"] == {"min_mm": epad.min_mm, "nom_mm": epad.nom_mm, "max_mm": epad.max_mm}
        # 黄牌/SVG 显示"待人工补填"，绝不显示 0.00 × 0.00
        html1 = (out1 / "audit_report.html").read_text(encoding="utf-8")
        assert "EPAD 尺寸待人工补填" in html1
        assert "0.00 × 0.00" not in html1

        # Step 2：人工补填 4.0×4.0 签字放行 → Exit 0
        payload = _resolve_payload_for(chip, [{
            "pin_or_field": "EPAD_DIMS", "epad_x": 4.0, "epad_y": 4.0,
            "reviewer": "李四", "source": "查 Figure 7-1 人工量取",
        }], layers=2)
        rf = tmp_path / "resolved.json"
        rf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        out2 = tmp_path / "resolved"
        r2 = runner.invoke(app, [
            "build-from-ir", "--ir", str(out1 / "chip_spec_ir.json"),
            "--resolve", str(rf), "--out", str(out2), "--layers", "2",
        ])
        assert r2.exit_code == 0, r2.output
        data2 = json.loads(r2.output)
        assert data2["status"] == "PASSED"
        assert data2["manual_epad_fill"]["reviewer"] == "李四"
        assert (out2 / "STM32G431CBT6.eprj3").is_file() or any(
            p.suffix == ".eprj3" for p in out2.rglob("*")
        )
        html2 = (out2 / "audit_report.html").read_text(encoding="utf-8")
        assert "人工补填" in html2 and "李四" in html2
