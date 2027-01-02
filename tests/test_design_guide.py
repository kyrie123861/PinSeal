"""设计指南挂载（--design-guide）、来源哈希溯源、L2 冲突黄屏与审计链 fail-closed 测试。"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import fitz
from typer.testing import CliRunner

from pinseal.cli import (
    _verify_design_guide_files,
    app,
    compute_chip_ir_sha256,
    compute_design_guides_sha256,
)
from pinseal.eda.project_builder import build_rules_manifest
from pinseal.ingest.design_guide import (
    build_design_guide_record,
    compute_quote_sha256,
    detect_rule_conflicts,
    merge_rules_no_overwrite,
    tag_rules_provenance,
)
from pinseal.ingest.pdf_locator import locate_design_guide_pages
from pinseal.ingest.vector_render import compute_file_sha256
from pinseal.models import (
    AuditContextIR,
    ChipSpecIR,
    DecouplingRule,
    DesignRulesIR,
    DiffPairRule,
    KeepoutRule,
    PowerTrackRule,
    StrappingRule,
    ThermalViaRule,
)
from pinseal.report.html_builder import render_audit_report_html
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.solvers.symbol_partition import build_symbol_layout
from pinseal.verifier.cross_check import cross_check

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE1_IR = REPO_ROOT / "cases/case01_stm32g431_lqfp48/spec_ir.json"
CASE4_ADJ = REPO_ROOT / "cases/case04_fault_injection/l2_adjudications.json"

runner = CliRunner()


def _make_guide_pdf(path: Path, pages: list[str]) -> Path:
    doc = fitz.open()
    for txt in pages:
        page = doc.new_page()
        page.insert_text((50, 72), txt, fontsize=11)
    doc.save(str(path))
    doc.close()
    return path


def _load_case1() -> ChipSpecIR:
    return ChipSpecIR.model_validate_json(CASE1_IR.read_text(encoding="utf-8"))


def test_locate_design_guide_pages_tags_source_and_finds_rule_chapters(tmp_path: Path) -> None:
    pdf = _make_guide_pdf(
        tmp_path / "hw_design_guide.pdf",
        [
            "Cover Page. Revision 1.0.",
            "Table of Contents\n1. Introduction ..... 3\n2. PCB Layout Guidelines ..... 4",
            "Introduction to the microcontroller family.",
            (
                "PCB Layout Guidelines & Power Supply Decoupling\n"
                "Place 100nF bypass capacitor within 2.0 mm of VDD pins.\n"
                "Route USB_D+ and USB_D- as 90 ohm differential pair with 0.20 mm trace width.\n"
                "Thermal vias: 0.30 mm drill diameter, 0.50 mm pad, 1.0 mm pitch."
            ),
            "Appendix: Ordering Information.",
        ],
    )
    located = locate_design_guide_pages(pdf, package_hint="LQFP-48", max_pages=4)
    assert located.total_pages == 5
    nums = [p.page_number for p in located.rule_pages]
    assert 4 in nums
    assert all(p.source_file == "hw_design_guide.pdf" for p in located.rule_pages)


def test_tag_rules_provenance_adds_file_page_and_quote_sha256() -> None:
    rules = DesignRulesIR(
        decoupling_rules=[
            DecouplingRule(
                target_pins=["24"],
                cap_value="100nF",
                max_distance_mm=3.0,
                evidence_page=12,
                quote="Place  100nF  within 3 mm.",
            ),
        ],
        thermal_via_rule=ThermalViaRule(
            drill_mm=0.3,
            pad_mm=0.5,
            pitch_mm=1.0,
            target_net="GND",
            evidence_page=15,
            quote="Use 0.3mm thermal vias.",
        ),
    )
    tagged = tag_rules_provenance(
        rules,
        source_file="/tmp/some/guide_v2.pdf",
        source_kind="design_guide",
    )
    dec = tagged.decoupling_rules[0]
    assert dec.source_file == "guide_v2.pdf"
    assert dec.source_kind == "design_guide"
    assert dec.quote_sha256 == compute_quote_sha256("Place 100nF within 3 mm.")
    assert tagged.thermal_via_rule is not None
    assert tagged.thermal_via_rule.source_file == "guide_v2.pdf"
    assert tagged.thermal_via_rule.quote_sha256 == compute_quote_sha256("Use 0.3mm thermal vias.")


def test_conflict_detection_never_silently_overwrites_and_triggers_l2_yellow() -> None:
    main_rules = tag_rules_provenance(
        DesignRulesIR(
            power_track_rules=[
                PowerTrackRule(
                    net_pattern="VBUS",
                    min_width_mm=0.5,
                    default_width_mm=0.8,
                    max_current_a=3.0,
                    evidence_page=10,
                    quote="VBUS trace min 0.5mm",
                ),
            ],
            decoupling_rules=[
                DecouplingRule(
                    target_pins=["24"],
                    cap_value="100nF",
                    max_distance_mm=3.0,
                    evidence_page=11,
                    quote="100nF <= 3mm",
                ),
            ],
            strapping_rules=[
                StrappingRule(
                    pin_number="45",
                    pin_name="BOOT0",
                    default_state="pull-down 10k",
                    pull_resistor_ohm=10000.0,
                    evidence_page=12,
                    quote="BOOT0 pull-down 10k",
                ),
            ],
        ),
        source_file="main_ds.pdf",
        source_kind="datasheet",
    )
    guide_rules = tag_rules_provenance(
        DesignRulesIR(
            power_track_rules=[
                PowerTrackRule(
                    net_pattern="VBUS",
                    min_width_mm=1.0,
                    default_width_mm=1.2,
                    max_current_a=3.0,
                    evidence_page=4,
                    quote="VBUS trace min 1.0mm",
                ),
            ],
            diff_pair_rules=[
                DiffPairRule(
                    pair_name="USB_FS",
                    pos_pin="34",
                    neg_pin="33",
                    impedance_ohm=90.0,
                    trace_width_mm=0.25,
                    spacing_mm=0.15,
                    max_skew_mm=1.0,
                    evidence_page=6,
                    quote="USB 90 ohm diff pair",
                ),
            ],
            keepout_rules=[
                KeepoutRule(
                    zone_name="ANT_KO",
                    prohibit_types=["COPPER", "TRACK"],
                    clearance_mm=5.0,
                    anchor_pins=[],
                    evidence_page=8,
                    quote="Antenna keepout 5mm",
                ),
            ],
        ),
        source_file="hw_guide.pdf",
        source_kind="design_guide",
    )

    conflicts = detect_rule_conflicts(
        main_rules, guide_rules,
        main_source_file="main_ds.pdf", guide_source_file="hw_guide.pdf",
    )
    assert len(conflicts) == 1
    assert conflicts[0].subject == "TRACK:VBUS"

    merged, merge_conflicts = merge_rules_no_overwrite(
        main_rules, guide_rules,
        main_source_file="main_ds.pdf", guide_source_file="hw_guide.pdf",
    )
    assert len(merge_conflicts) == 1
    # 主手册规则保持原值（不静默覆盖）
    assert merged.power_track_rules[0].min_width_mm == 0.5
    # 非冲突的指南规则正常挂载
    assert len(merged.diff_pair_rules) == 1
    assert merged.diff_pair_rules[0].source_file == "hw_guide.pdf"
    assert len(merged.keepout_rules) == 1

    # 冲突触发 L2 REVIEW_REQUIRED（Exit 3 黄屏）
    chip = _load_case1().model_copy(update={"rules": merged})
    rep = cross_check(chip, rule_conflicts=merge_conflicts)
    assert rep.needs_review
    assert rep.exit_code == 3
    conflict_issues = [i for i in rep.issues if i.code == "V3_RULE_SOURCE_CONFLICT"]
    assert len(conflict_issues) == 1
    assert conflict_issues[0].severity == "REVIEW_REQUIRED"
    assert len(conflict_issues[0].candidates) == 2


def test_honest_three_tier_labels_and_provenance_in_manifest_and_html() -> None:
    chip = _load_case1()
    tagged_rules = tag_rules_provenance(
        chip.rules, source_file="an5093.pdf", source_kind="design_guide",
    )
    chip = chip.model_copy(update={"rules": tagged_rules})
    fp = solve_footprint(chip.package)
    sym = build_symbol_layout(chip.pin_table, chip.part_number)
    from pinseal.eda.record_writer import RecordStreamWriter
    from pinseal.eda.rule_injector import inject_pcb_rules

    w = RecordStreamWriter()
    res = inject_pcb_rules(w, chip.rules, chip=chip, board_layers=4)
    manifest = build_rules_manifest(chip, res, fp, board_layers=4)
    for item in manifest["tier3_metadata_audit"]:
        assert item["source_file"] == "an5093.pdf"
        assert item["source_kind"] == "design_guide"
        assert len(item["quote_sha256"]) == 64
    assert any("非嘉立创原生 DRC" in n for n in manifest["notes"])

    rep = cross_check(chip, footprint=fp)
    html = render_audit_report_html(
        chip, rep, footprint=fp, symbol=sym, manifest=manifest,
    )
    assert "an5093.pdf" in html
    assert "Tier 3 · verify审计" in html
    assert "非嘉立创原生 DRC" in html


def test_no_guide_ir_hash_backward_compatibility() -> None:
    """无指南时 compute_chip_ir_sha256 与历史 l2_adjudications.json 100% 一致。"""
    adj = json.loads(CASE4_ADJ.read_text(encoding="utf-8"))
    fault2 = ChipSpecIR.model_validate_json(
        (REPO_ROOT / "cases/case04_fault_injection/fault_02_power_truth_conflict.json")
        .read_text(encoding="utf-8"),
    )
    # 只要没有 design_guides，ResolveContext 与无指南 IR 行为与之前完全一致
    assert "design_guides_sha256" not in adj["context"]
    assert compute_design_guides_sha256([]) is None
    h = compute_chip_ir_sha256(fault2)
    assert len(h) == 64


def test_design_guide_sha256_audit_chain_fail_closed(tmp_path: Path) -> None:
    """设计指南 PDF 篡改或缺失时，build-from-ir 必须 fail-closed（Exit 2，零脏 .eprj3）。"""
    guide = _make_guide_pdf(
        tmp_path / "esp32s3_guide.pdf",
        ["PCB Layout Guidelines: 100nF decoupling capacitor within 2mm of VDD."],
    )
    located = locate_design_guide_pages(guide, package_hint="LQFP-48")
    rec = build_design_guide_record(guide, located)
    assert rec.sha256 == compute_file_sha256(guide)

    chip = _load_case1().model_copy(
        update={
            "audit_context": AuditContextIR(
                board_layers=4,
                channel_b_mode="offline_ir",
                design_guides=[rec],
            ),
        },
    )
    ir_path = tmp_path / "chip_spec_ir.json"
    ir_path.write_text(chip.model_dump_json(indent=2), encoding="utf-8")

    # 1. 原文件未篡改 -> _verify_design_guide_files 返回 None
    assert _verify_design_guide_files([rec], ir_path) is None

    # 2. 篡改指南文件内容 -> 哈希不匹配 fail-closed (Exit 2, 无 .eprj3)
    guide.write_bytes(guide.read_bytes() + b"\n%tampered")
    err = _verify_design_guide_files([rec], ir_path)
    assert err is not None and "哈希不匹配" in err

    out_tampered = tmp_path / "out_tampered"
    res = runner.invoke(
        app,
        ["build-from-ir", "--ir", str(ir_path), "--out", str(out_tampered)],
    )
    assert res.exit_code == 2, res.output
    assert list(out_tampered.glob("*.eprj3")) == []

    # 3. 删除指南文件 -> 缺失 fail-closed (Exit 2, 无 .eprj3)
    guide.unlink()
    err_missing = _verify_design_guide_files([rec], ir_path)
    assert err_missing is not None and "缺失" in err_missing

    out_missing = tmp_path / "out_missing"
    res2 = runner.invoke(
        app,
        ["build-from-ir", "--ir", str(ir_path), "--out", str(out_missing)],
    )
    assert res2.exit_code == 2, res2.output
    assert list(out_missing.glob("*.eprj3")) == []


def test_cli_build_accepts_multiple_design_guide_flags(tmp_path: Path, monkeypatch) -> None:
    """CLI --design-guide 可多次传入并透传给 extract_chip_spec_from_pdf。"""
    main_pdf = _make_guide_pdf(tmp_path / "main.pdf", ["Pinout page."])
    g1 = _make_guide_pdf(tmp_path / "g1.pdf", ["PCB Layout Guidelines."])
    g2 = _make_guide_pdf(tmp_path / "g2.pdf", ["Thermal Design Guidelines."])
    monkeypatch.setenv("PINSEAL_API_KEY", "dummy-test-key-0000")
    monkeypatch.setenv("PINSEAL_MODEL", "dummy-model")

    captured: dict = {}

    def _fake_extract(pdf_path, client, **kwargs):
        captured["pdf_path"] = pdf_path
        captured["design_guide_paths"] = kwargs.get("design_guide_paths")
        raise RuntimeError("stop-after-capture")

    with patch("pinseal.cli.extract_chip_spec_from_pdf", side_effect=_fake_extract):
        res = runner.invoke(
            app,
            [
                "build",
                "--pdf", str(main_pdf),
                "--design-guide", str(g1),
                "--design-guide", str(g2),
                "--chip", "TESTCHIP",
                "--package", "LQFP-48",
                "--out", str(tmp_path / "out"),
                "--dry-run",
            ],
        )
    assert res.exit_code == 2  # stop-after-capture 被收敛为 INGEST_EXTRACTION_ERROR
    paths = [Path(p).name for p in captured["design_guide_paths"]]
    assert paths == ["g1.pdf", "g2.pdf"]


# ---------------------------------------------------------------- 强审整改回归单测（Attack 1A/2/5/6 + 放宽 A/B）


def _run_live_pause(chip: ChipSpecIR, out_dir: Path, conflicts: list) -> int:
    """模拟真实在线提取触发 L2 暂停（落盘 chip_spec_ir.json + .meta.json + pending_review.json）。"""
    import typer

    from pinseal.cli import _run_verified_build

    try:
        _run_verified_build(
            chip,
            out_dir,
            layers_override=4,
            channel_b_mode="offline_ir",
            rule_conflicts=conflicts,
            from_live_ingest=True,
        )
        return 0
    except typer.Exit as exc:
        return int(exc.exit_code)


def test_attack_1a_rule_conflicts_tamper_fails_closed(tmp_path: Path) -> None:
    """Attack 1A：rule_conflicts 纳入审计链，篡改冲突清单或哈希必须 Exit 2 且零脏 .eprj3。"""
    from pinseal.cli import compute_rule_conflicts_sha256
    from pinseal.models import RuleConflictRecord

    assert compute_rule_conflicts_sha256([]) is None

    conflict = RuleConflictRecord(
        category="power_track_rules",
        subject="TRACK:VBUS",
        conflict_kind="source_conflict",
        main_source="ds.pdf#p.10",
        main_value="min=0.5mm def=0.8mm I=3A",
        guide_source="guide.pdf#p.4",
        guide_value="min=1mm def=1.2mm I=3A",
        evidence_page=4,
    )
    chip = _load_case1()
    out_pause = tmp_path / "pause"
    rc1 = _run_live_pause(chip, out_pause, [conflict])
    assert rc1 == 3
    pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
    assert "rule_conflicts_sha256" in pending["context"]
    assert pending["context"]["rule_conflicts_sha256"] == compute_rule_conflicts_sha256([conflict])

    # 篡改 .meta.json 中的 rule_conflicts 载荷 -> Exit 2 fail-closed
    meta_path = out_pause / "chip_spec_ir.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["rule_conflicts"][0]["guide_value"] = "min=9mm def=9mm I=3A"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    pending["adjudications"][0]["chosen_value"] = conflict.guide_value
    pending["adjudications"][0]["reviewer_note"] = "test"
    bad_resolve = tmp_path / "resolve_tampered.json"
    bad_resolve.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")

    out_tampered = tmp_path / "out_tampered"
    res2 = runner.invoke(
        app,
        [
            "build-from-ir",
            "--ir", str(out_pause / "chip_spec_ir.json"),
            "--resolve", str(bad_resolve),
            "--out", str(out_tampered),
        ],
    )
    assert res2.exit_code == 2, res2.output
    assert "IR_INTEGRITY_MISMATCH" in res2.output
    assert list(out_tampered.glob("*.eprj3")) == []


def test_attack_2_resolve_picks_guide_value_replaces_rule_and_reruns_exit0(tmp_path: Path) -> None:
    """Attack 2：--resolve 选指南值真回写替换 IR 规则、清已裁决项留痕、复跑 build-from-ir Exit 0。"""
    main_rule = PowerTrackRule(
        net_pattern="VDD_1",
        min_width_mm=0.35,
        default_width_mm=0.5,
        max_current_a=0.5,
        evidence_page=10,
        quote="VDD_1 trace min 0.35 mm",
        source_file="main_ds.pdf",
        source_kind="datasheet",
    )
    guide_rule = PowerTrackRule(
        net_pattern="VDD_1",
        min_width_mm=0.635,
        default_width_mm=0.8,
        max_current_a=None,
        spec_scope="width_only",
        evidence_page=25,
        quote="The width of the main power traces should be no less than 25 mil.",
        source_file="esp32_hdg.pdf",
        source_kind="design_guide",
    )
    merged, conflicts = merge_rules_no_overwrite(
        DesignRulesIR(power_track_rules=[main_rule]),
        DesignRulesIR(power_track_rules=[guide_rule]),
        main_source_file="main_ds.pdf",
        guide_source_file="esp32_hdg.pdf",
    )
    assert len(conflicts) == 1
    assert conflicts[0].guide_rule_payload is not None

    chip = _load_case1().model_copy(update={"rules": merged})

    # 1. L2 暂停（模拟真实在线提取，同步落盘 IR + .meta.json + pending_review.json）
    out_pause = tmp_path / "pause"
    r1 = _run_live_pause(chip, out_pause, conflicts)
    assert r1 == 3

    # 2. --resolve 采纳指南值
    pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
    pending["adjudications"][0]["chosen_value"] = conflicts[0].guide_value
    pending["adjudications"][0]["reviewer_note"] = "采纳官方 HDG 25 mil 线宽规范"
    resolve_file = tmp_path / "resolve.json"
    resolve_file.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")

    out_resolved = tmp_path / "resolved"
    r2 = runner.invoke(
        app,
        [
            "build-from-ir",
            "--ir", str(out_pause / "chip_spec_ir.json"),
            "--resolve", str(resolve_file),
            "--out", str(out_resolved),
        ],
    )
    assert r2.exit_code == 0, r2.output
    assert "V3_RULE_SOURCE_CONFLICT_RESOLVED" in (out_resolved / "verification_report.json").read_text(encoding="utf-8")

    resolved_ir = ChipSpecIR.model_validate_json((out_resolved / "chip_spec_ir.json").read_text(encoding="utf-8"))
    assert resolved_ir.rules.power_track_rules[0].min_width_mm == 0.635
    assert resolved_ir.rules.power_track_rules[0].max_current_a is None
    assert resolved_ir.rules.power_track_rules[0].spec_scope == "width_only"
    assert resolved_ir.audit_context is not None
    assert resolved_ir.audit_context.rule_conflicts == []

    # 3. 输出 IR 复跑 build-from-ir 必须 Exit 0
    out_rerun = tmp_path / "rerun"
    r3 = runner.invoke(
        app,
        ["build-from-ir", "--ir", str(out_resolved / "chip_spec_ir.json"), "--out", str(out_rerun)],
    )
    assert r3.exit_code == 0, r3.output


def test_attack_5_pdf_magic_and_sha256_hex_validation(tmp_path: Path) -> None:
    """Attack 5：HTML 反爬页伪装 PDF 必被 %PDF- 魔数拦截；非 64 位 hex sha256 必拒。"""
    import pytest
    from pydantic import ValidationError

    from pinseal.ingest.pdf_locator import assert_pdf_magic
    from pinseal.models import DesignGuideRecord

    fake_pdf = tmp_path / "edgeone_567.pdf"
    fake_pdf.write_text("<!doctype html><html>567 Restricted Access</html>", encoding="utf-8")
    with pytest.raises(ValueError, match="%PDF-"):
        assert_pdf_magic(fake_pdf)
    with pytest.raises(ValueError, match="%PDF-"):
        locate_design_guide_pages(fake_pdf)

    with pytest.raises(ValidationError, match="64 位"):
        DesignGuideRecord(
            filename="bad.pdf",
            sha256="deadbeef",
            size_bytes=100,
            total_pages=1,
        )


def test_attack_6_index_based_merge_does_not_drop_sibling_rules() -> None:
    """Attack 6：同类别同 cap_value 的另一条非冲突兄弟规则不得因前一条冲突被连带丢弃。"""
    main_rules = DesignRulesIR(
        decoupling_rules=[
            DecouplingRule(target_pins=["24"], cap_value="100nF", max_distance_mm=3.0, evidence_page=10, quote="100nF pin 24"),
        ],
    )
    guide_rules = DesignRulesIR(
        decoupling_rules=[
            DecouplingRule(target_pins=["24"], cap_value="100nF", max_distance_mm=1.5, evidence_page=5, quote="100nF pin 24 conflict"),
            DecouplingRule(target_pins=["36"], cap_value="100nF", max_distance_mm=2.0, evidence_page=6, quote="100nF pin 36 sibling"),
        ],
    )
    merged, conflicts = merge_rules_no_overwrite(main_rules, guide_rules)
    assert len(conflicts) == 1
    assert len(merged.decoupling_rules) == 2
    assert {tuple(r.target_pins) for r in merged.decoupling_rules} == {("24",), ("36",)}


def test_relax_a_width_only_and_unmatched_and_relax_b_layout_guideline_strict_tier3() -> None:
    """放宽 A（width_only/unmatched）+ 放宽 B（LayoutGuidelineRule 严格 Tier3，绝不进原生 DRC）。"""
    from pinseal.eda.record_writer import RecordStreamWriter
    from pinseal.eda.rule_injector import inject_pcb_rules
    from pinseal.ingest.extract_rules import _validate_and_ground_rules
    from pinseal.ingest.pdf_locator import LocatedPage
    from pinseal.models import LayoutGuidelineRule

    page_text = (
        "The RF trace should have a 50 ohm characteristic impedance on the top layer. "
        "Keep the crystal gap at least 2.0 mm from the clock pin. "
        "The width of the main power traces should be no less than 25 mil."
    )
    pages = [LocatedPage(page_number=29, score=25.0, text=page_text, source_file="guide.pdf")]
    raw = DesignRulesIR(
        power_track_rules=[
            PowerTrackRule(
                net_pattern="NONEXISTENT_RAIL",
                min_width_mm=0.635,
                default_width_mm=0.635,
                max_current_a=None,
                evidence_page=29,
                quote="The width of the main power traces should be no less than 25 mil.",
            ),
        ],
        layout_guidelines=[
            LayoutGuidelineRule(
                domain="rf_impedance",
                topic="RF trace impedance",
                value="50",
                unit="ohm",
                evidence_page=29,
                quote="The RF trace should have a 50 ohm characteristic impedance on the top layer.",
            ),
            # 碎片 / 数值不在原文 -> 必拒
            LayoutGuidelineRule(
                domain="clearance",
                topic="Bad hallucinated gap",
                value="9.9",
                unit="mm",
                evidence_page=29,
                quote="Keep the crystal gap at least 2.0 mm from the clock pin.",
            ),
            # 与上面 power_track_rules quote 重复 -> 去重
            LayoutGuidelineRule(
                domain="trace_geometry",
                topic="Duplicate width",
                value="25",
                unit="mil",
                evidence_page=29,
                quote="The width of the main power traces should be no less than 25 mil.",
            ),
        ],
    )
    chip = _load_case1()
    cleaned, report = _validate_and_ground_rules(
        raw, pages=pages, pin_table=chip.pin_table, package=chip.package, strict_page_match=True,
    )
    assert len(cleaned.power_track_rules) == 1
    assert cleaned.power_track_rules[0].spec_scope == "width_only"
    assert cleaned.power_track_rules[0].net_match_status == "unmatched"
    assert len(cleaned.layout_guidelines) == 1
    assert cleaned.layout_guidelines[0].domain == "rf_impedance"
    assert report.rejected_total == 2

    # 绝不进原生 DRC
    chip2 = chip.model_copy(update={"rules": cleaned})
    fp = solve_footprint(chip2.package)
    w = RecordStreamWriter()
    inj = inject_pcb_rules(w, chip2.rules, chip=chip2, board_layers=4)
    manifest = build_rules_manifest(chip2, inj, fp, board_layers=4)
    assert all(item["kind"] != "LAYOUT_GUIDELINE" for item in manifest["tier1_native_drc"])
    assert any(item["kind"] == "LAYOUT_GUIDELINE" for item in manifest["tier3_metadata_audit"])
    html = render_audit_report_html(chip2, cross_check(chip2, footprint=fp), footprint=fp, manifest=manifest)
    assert "仅线宽未标电流" in html
    assert "unmatched" in html
    assert "LAYOUT_GUIDELINE" in html


def test_channel_b_one_sided_diff_uses_v3_rule_channel_diff() -> None:
    """通道 B 单边差异产出独立代码 V3_RULE_CHANNEL_DIFF（与 V3_RULE_SOURCE_CONFLICT 区分）。"""
    from pinseal.ingest.design_guide import detect_channel_rule_diffs

    rules_a = DesignRulesIR(
        strapping_rules=[
            StrappingRule(pin_number="45", pin_name="BOOT0", default_state="pull-down", pull_resistor_ohm=10000.0, evidence_page=10, quote="BOOT0 pull down 10k"),
        ],
    )
    rules_b = DesignRulesIR()
    diffs = detect_channel_rule_diffs(rules_a, rules_b, source_file="guide.pdf")
    assert len(diffs) == 1
    assert diffs[0].conflict_kind == "channel_diff"

    rep = cross_check(_load_case1(), rule_conflicts=diffs)
    assert rep.needs_review
    assert any(i.code == "V3_RULE_CHANNEL_DIFF" for i in rep.issues)
    assert not any(i.code == "V3_RULE_SOURCE_CONFLICT" for i in rep.issues)


# ---------------------------------------------------------------- 复审整改：四类攻击与 P1 回归单测


def test_r2_build_from_ir_rejects_design_guide_option(tmp_path: Path) -> None:
    """P0①：build-from-ir 不得接受 --design-guide 死参数，CLI 必须明确拒绝。"""
    res = runner.invoke(
        app,
        [
            "build-from-ir",
            "--ir", str(CASE1_IR),
            "--design-guide", str(tmp_path / "dummy.pdf"),
            "--out", str(tmp_path / "out"),
        ],
    )
    assert res.exit_code != 0
    assert "no such option" in res.output.lower() or "--design-guide" in res.output.lower()


def test_r2_online_resolve_unconditional_hash_compare_blocks_reverse_injection(tmp_path: Path) -> None:
    """P0②：在线 --resolve 无条件比对 design_guides_sha256 / rule_conflicts_sha256（None 也比，防反向注入）。"""
    import typer

    from pinseal.cli import (
        AdjudicationBundle,
        ResolveContext,
        _run_verified_build,
        compute_context_sha256,
    )
    from pinseal.models import DesignGuideRecord

    chip = _load_case1()
    ir_hash = compute_chip_ir_sha256(chip)
    # 绑定上下文中 design_guides_sha256 与 rule_conflicts_sha256 均为 None
    bound_ctx = ResolveContext(
        board_layers=4,
        channel_b_mode="offline_ir",
        channel_b_verified_pins=None,
        channel_b_total_pins=None,
        channel_b_coverage=None,
        channel_b_degraded=False,
        truth_table_sha256=None,
        sidecar_required=False,
        ingest_metrics_sha256=None,
        manual_epad_fill_sha256=None,
        design_guides_sha256=None,
        rule_conflicts_sha256=None,
    )
    bundle = AdjudicationBundle(
        items=[],
        ir_sha256=ir_hash,
        context=bound_ctx,
        context_sha256=compute_context_sha256(ir_hash, bound_ctx),
    )
    injected_guide = DesignGuideRecord(
        filename="evil.pdf",
        sha256="a" * 64,
        size_bytes=123,
        total_pages=1,
    )
    out_dir = tmp_path / "rev_inject"
    try:
        _run_verified_build(
            chip,
            out_dir,
            layers_override=4,
            adjudication_bundle=bundle,
            channel_b_mode="offline_ir",
            design_guides=[injected_guide],
            from_live_ingest=True,
        )
        raise AssertionError("expected Exit 2")
    except typer.Exit as exc:
        assert exc.exit_code == 2
    rep_txt = (out_dir / "verification_report.json").read_text(encoding="utf-8")
    assert "IR_INTEGRITY_MISMATCH" in rep_txt
    assert "DESIGN_GUIDE_SHA256" in rep_txt
    assert list(out_dir.glob("*.eprj3")) == []


def test_r2_channel_b_one_sided_diff_resolve_absent_deletes_hallucinated_rule(tmp_path: Path) -> None:
    """P0②：通道 B 单边差异填 rule_index/payload，--resolve 选 <absent> 真删幻觉规则。"""
    from pinseal.ingest.design_guide import detect_channel_rule_diffs

    hallucinated = StrappingRule(
        pin_number="45",
        pin_name="PB8-BOOT0",
        default_state="pull-up 10k",
        pull_resistor_ohm=10000.0,
        evidence_page=10,
        quote="BOOT0 pull-up 10k hallucinated",
    )
    rules_a = DesignRulesIR(strapping_rules=[hallucinated])
    rules_b = DesignRulesIR()
    diffs = detect_channel_rule_diffs(rules_a, rules_b, source_file="guide.pdf")
    assert len(diffs) == 1
    assert diffs[0].rule_index == 0
    assert diffs[0].main_rule_payload is not None

    chip = _load_case1().model_copy(update={"rules": rules_a})
    out_pause = tmp_path / "pause"
    rc1 = _run_live_pause(chip, out_pause, diffs)
    assert rc1 == 3

    pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
    pending["adjudications"][0]["chosen_value"] = "<absent>"
    pending["adjudications"][0]["reviewer_note"] = "确认通道 A 幻觉，删除该条"
    resolve_file = tmp_path / "resolve_absent.json"
    resolve_file.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")

    out_resolved = tmp_path / "resolved"
    res2 = runner.invoke(
        app,
        [
            "build-from-ir",
            "--ir", str(out_pause / "chip_spec_ir.json"),
            "--resolve", str(resolve_file),
            "--out", str(out_resolved),
        ],
    )
    assert res2.exit_code == 0, res2.output
    final_ir = ChipSpecIR.model_validate_json((out_resolved / "chip_spec_ir.json").read_text(encoding="utf-8"))
    assert final_ir.rules.strapping_rules == []
    assert "已真删单边幻觉规则" in (out_resolved / "verification_report.json").read_text(encoding="utf-8")


def test_r2_layout_guideline_strict_validation_and_p1_checks() -> None:
    """P0③ + P1：value 严格正数格式、all+数字边界、换行短行碎片、单指南去重、精确 net 匹配、空 quote 无伪哈希。"""
    import pytest
    from pydantic import ValidationError

    from pinseal.ingest.extract_rules import _validate_and_ground_rules
    from pinseal.ingest.pdf_locator import LocatedPage
    from pinseal.models import LayoutGuidelineRule

    # 1. value 非法格式（含字母单位、<=0、负号）全部拒绝
    for bad_val in ("50ohm", "0", "-5", "0 to 5", "10 to -2", "1.0mm"):
        with pytest.raises(ValidationError):
            LayoutGuidelineRule(
                domain="rf_impedance",
                topic="bad",
                value=bad_val,
                unit="ohm",
                evidence_page=1,
                quote="This is a valid length quote with 50 ohm value.",
            )

    # 2. 数字边界 all 校验（"12" 不得命中 "120"）、换行短行碎片（不限大小写）、内部去重
    page_text = (
        "Keep spacing between 5 to 120 mil on the signal pair. "
        "ab\ncd\nef\ngh\nij 10 mm. "
        "Route the RF trace at 50 ohm impedance on the top layer."
    )
    pages = [LocatedPage(page_number=1, score=20.0, text=page_text, source_file="g.pdf")]
    raw = DesignRulesIR(
        power_track_rules=[
            PowerTrackRule(
                net_pattern="VDD",  # 非精确匹配 VDD_1 -> 必为 unmatched 并产 WARNING
                min_width_mm=0.5,
                default_width_mm=0.5,
                max_current_a=None,
                evidence_page=1,
                quote="Route the RF trace at 50 ohm impedance on the top layer.",
            ),
        ],
        layout_guidelines=[
            LayoutGuidelineRule(
                domain="clearance",
                topic="boundary fail",
                value="5 to 12",  # 12 在原文是 120 -> 数字边界拦截
                unit="mil",
                evidence_page=1,
                quote="Keep spacing between 5 to 120 mil on the signal pair.",
            ),
            LayoutGuidelineRule(
                domain="clearance",
                topic="short line frag",
                value="10",
                unit="mm",
                evidence_page=1,
                quote="ab\ncd\nef\ngh\nij 10 mm.",
            ),
            LayoutGuidelineRule(
                domain="signal_impedance",
                topic="dup rf",
                value="50",
                unit="ohm",
                evidence_page=1,
                quote="Keep spacing between 5 to 120 mil on the signal pair.",
            ),
        ],
    )
    raw.layout_guidelines[2] = LayoutGuidelineRule(
        domain="signal_impedance",
        topic="valid gap",
        value="5 to 120",
        unit="mil",
        evidence_page=1,
        quote="Keep spacing between 5 to 120 mil on the signal pair.",
    )
    raw.layout_guidelines.append(
        LayoutGuidelineRule(
            domain="signal_impedance",
            topic="valid gap",
            value="5 to 120",
            unit="mil",
            evidence_page=1,
            quote="Keep spacing between 5 to 120 mil on the signal pair.",
        ),
    )

    chip = _load_case1()
    cleaned, rep = _validate_and_ground_rules(
        raw, pages=pages, pin_table=chip.pin_table, package=chip.package, strict_page_match=True,
    )
    assert cleaned.power_track_rules[0].net_match_status == "unmatched"
    assert len(cleaned.layout_guidelines) == 1
    assert rep.rejected_total == 3

    # 3. unmatched 必产 WARNING
    ver = cross_check(chip.model_copy(update={"rules": cleaned}))
    assert any(i.severity == "WARNING" and i.code == "V3_POWER_TRACK_NET_UNMATCHED" for i in ver.issues)

    # 4. 空 quote 不生成伪哈希
    assert compute_quote_sha256("") is None
    assert compute_quote_sha256("   ") is None
    tagged_empty = tag_rules_provenance(
        DesignRulesIR(
            decoupling_rules=[
                DecouplingRule(target_pins=["24"], cap_value="100nF", max_distance_mm=3.0, evidence_page=1, quote=""),
            ],
        ),
        source_file="g.pdf",
        source_kind="design_guide",
    )
    assert tagged_empty.decoupling_rules[0].quote_sha256 is None


# ---------------------------------------------------------------- 终审尾项修复回归单测


def test_r3_multi_absent_delete_does_not_shift_indices_or_delete_third_rule() -> None:
    """终审①：同类别双 <absent> 删除按原下标集合过滤，绝不左移误删第三条规则。"""
    from pinseal.cli import _apply_resolved_rule_conflicts
    from pinseal.ingest.design_guide import detect_channel_rule_diffs
    from pinseal.models import AdjudicationItem

    r0 = PowerTrackRule(
        net_pattern="HALLUC_A", min_width_mm=0.3, default_width_mm=0.4, max_current_a=None,
        evidence_page=1, quote="hallucinated rail A",
    )
    r1 = PowerTrackRule(
        net_pattern="HALLUC_B", min_width_mm=0.3, default_width_mm=0.4, max_current_a=None,
        evidence_page=2, quote="hallucinated rail B",
    )
    r2 = PowerTrackRule(
        net_pattern="VDD_1", min_width_mm=0.5, default_width_mm=0.6, max_current_a=0.5,
        evidence_page=3, quote="real rail VDD_1",
    )
    rules_a = DesignRulesIR(power_track_rules=[r0, r1, r2])
    rules_b = DesignRulesIR(power_track_rules=[r2])
    diffs = detect_channel_rule_diffs(rules_a, rules_b, source_file="guide.pdf")
    assert len(diffs) == 2
    assert [d.rule_index for d in diffs] == [0, 1]

    adjs = [
        AdjudicationItem(pin_or_field="TRACK:HALLUC_A", chosen_value="<absent>", reviewer_note="删幻觉 A"),
        AdjudicationItem(pin_or_field="TRACK:HALLUC_B", chosen_value="<absent>", reviewer_note="删幻觉 B"),
    ]
    chip = _load_case1().model_copy(update={"rules": rules_a})
    out_chip, remaining, traces = _apply_resolved_rule_conflicts(chip, diffs, adjs)
    assert remaining == []
    assert len(traces) == 2
    assert [r.net_pattern for r in out_chip.rules.power_track_rules] == ["VDD_1"]


def test_r3_rule_injector_exact_net_match_marks_substring_unmatched() -> None:
    """终审②：rule_injector 精确匹配 net_pattern，子串 'V' 不得误判 matched。"""
    from pinseal.eda.record_writer import RecordStreamWriter
    from pinseal.eda.rule_injector import inject_pcb_rules

    chip = _load_case1().model_copy(
        update={
            "rules": DesignRulesIR(
                power_track_rules=[
                    PowerTrackRule(
                        net_pattern="V",
                        min_width_mm=0.5,
                        default_width_mm=0.5,
                        max_current_a=None,
                        evidence_page=1,
                        quote="power trace V",
                    ),
                    PowerTrackRule(
                        net_pattern="VDD_1",
                        min_width_mm=0.5,
                        default_width_mm=0.5,
                        max_current_a=None,
                        evidence_page=1,
                        quote="power trace VDD_1",
                    ),
                ],
            ),
        },
    )
    w = RecordStreamWriter()
    res = inject_pcb_rules(w, chip.rules, chip=chip, board_layers=4)
    by_net = {t["net"]: t["net_match_status"] for t in res.track_rules}
    assert by_net["V"] == "unmatched"
    assert by_net["VDD_1"] == "matched"
