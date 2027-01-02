"""VLM+OCR 矢量页双路提取、三方对账、故障注入与清单式规则提取单元测试（全离线、零网络）。"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import fitz
import pytest
from conftest import dim, make_chip, make_lqfp48, make_qfn56, make_rules
from pydantic import ValidationError
from test_pdf_locator import _make_mock_client, make_synthetic_datasheet
from typer.testing import CliRunner

from pinseal import cli as cli_mod
from pinseal.cli import app
from pinseal.ingest import (
    CANDIDATE_LABEL,
    OcrResult,
    detect_missing_package_fields,
    extract_missing_dims_with_vlm,
    extract_numeric_strings,
    extract_rules_checklist,
    load_vlm_only_config,
    locate_datasheet_pages,
    ocr_match_tolerance_mm,
    render_vector_page_pair,
    run_local_ocr,
    run_vector_vlm_ocr_fallback,
)
from pinseal.ingest.reconcile_vlm_ocr import (
    _match_value_in_ocr,
    reconcile_vlm_ocr_geometry,
)
from pinseal.ingest.vector_render import compute_file_sha256
from pinseal.models import (
    DecouplingRule,
    DesignRulesIR,
    DiffPairRule,
    DimensionRange,
    OcrTokenRecord,
    PackageDimsIR,
    PinSpec,
    PinTableIR,
    RenderedImageRecord,
    ThermalViaRule,
    VlmExtractedDims,
)
from pinseal.report import render_audit_report_html
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.verifier.cross_check import cross_check

runner = CliRunner()


def _make_bq25895_pkg(*, epad_x=None, epad_y=None) -> PackageDimsIR:
    return PackageDimsIR(
        package_name="WQFN-24_4x4mm_P0.5mm",
        family="QFN",
        pin_count=24,
        has_exposed_pad=True,
        epad_pin_number="25",
        pitch_mm=0.5,
        body_x=DimensionRange(min_mm=3.85, nom_mm=4.0, max_mm=4.15),
        body_y=DimensionRange(min_mm=3.85, nom_mm=4.0, max_mm=4.15),
        span_x=DimensionRange(min_mm=3.85, nom_mm=4.0, max_mm=4.15),
        span_y=DimensionRange(min_mm=3.85, nom_mm=4.0, max_mm=4.15),
        lead_width=DimensionRange(min_mm=0.18, nom_mm=0.25, max_mm=0.30),
        lead_length=DimensionRange(min_mm=0.30, nom_mm=0.40, max_mm=0.50),
        epad_x=epad_x,
        epad_y=epad_y,
        pins_per_side=(6, 6, 6, 6),
        density_level="B",
        evidence_page=62,
    )


def _make_esp32_missing_epad_chip():
    pkg = make_qfn56(epad_x=None, epad_y=None, evidence_page=77)
    return make_chip(pkg)


def _ocr_with_nums(values: list[str], *, page: int = 1) -> OcrResult:
    tokens: list[OcrTokenRecord] = []
    for i, raw in enumerate(values):
        for s, v in extract_numeric_strings(raw):
            tokens.append(OcrTokenRecord(
                page_number=page,
                image_kind="mech_crop",
                text=s,
                numeric_value=v,
                bbox_px=(10.0 + i * 20, 20.0, 40.0 + i * 20, 35.0),
                confidence=0.98,
            ))
    return OcrResult(
        engine="tesseract",
        available=True,
        tokens=tokens,
        raw_text=" ".join(values),
    )


def _make_synth_vector_pdf(path: Path) -> Path:
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((40, 40), "7 Packaging\nFigure 7-1 QFN56\n", fontsize=11)
    for k in range(120):
        sh = p.new_shape()
        x = 60 + (k % 12) * 30
        y = 120 + (k // 12) * 40
        sh.draw_rect(fitz.Rect(x, y, x + 22, y + 28))
        sh.finish(color=(0, 0, 0), width=0.6)
        sh.commit()
    doc.save(path)
    doc.close()
    return path


# ---------------------------------------------------------------- 1. 矢量页渲染与哈希存档


class TestVectorRender:
    def test_renders_full_and_crop_with_sha256(self, tmp_path):
        pdf = _make_synth_vector_pdf(tmp_path / "vec.pdf")
        out_dir = tmp_path / "renders"
        items = render_vector_page_pair(pdf, 1, out_dir, dpi=350)
        assert len(items) == 2
        full, crop = items
        assert full.record.kind == "full_page" and full.record.dpi == 350
        assert crop.record.kind == "mech_crop" and crop.record.dpi >= 350
        assert crop.record.crop_bbox_norm is not None
        for item in items:
            assert item.path.is_file()
            assert re.fullmatch(r"[0-9a-f]{64}", item.record.sha256)
            assert item.record.sha256 == compute_file_sha256(item.path)

    def test_rejects_dpi_out_of_range(self, tmp_path):
        pdf = _make_synth_vector_pdf(tmp_path / "vec.pdf")
        with pytest.raises(ValueError, match="DPI"):
            render_vector_page_pair(pdf, 1, tmp_path / "bad", dpi=150)
        with pytest.raises(ValueError, match="DPI"):
            render_vector_page_pair(pdf, 1, tmp_path / "bad", dpi=600)

    @pytest.mark.skipif(
        not Path("tmp/datasheets/esp32-s3_datasheet_en.pdf").is_file(),
        reason="需要本机真实 esp32-s3_datasheet_en.pdf",
    )
    def test_real_esp32s3_p77_renders_350dpi_pair(self, tmp_path):
        items = render_vector_page_pair(
            Path("tmp/datasheets/esp32-s3_datasheet_en.pdf"), 77, tmp_path / "esp_vec", dpi=350,
        )
        assert [i.record.kind for i in items] == ["full_page", "mech_crop"]
        assert items[0].record.width_px > 2400
        assert items[1].record.crop_bbox_norm is not None


# ---------------------------------------------------------------- 2. 独立 VLM 凭据与触发条件


class TestVlmIsolationAndTrigger:
    def test_vlm_config_never_falls_back_to_text_credentials(self, monkeypatch):
        monkeypatch.setenv("PINSEAL_API_KEY", "sk-text-only-secret")
        monkeypatch.setenv("PINSEAL_MODEL", "deepseek-chat")
        monkeypatch.setenv("PINSEAL_BASE_URL", "https://text.example.invalid/v1")
        monkeypatch.delenv("PINSEAL_VLM_API_KEY", raising=False)
        monkeypatch.delenv("PINSEAL_VLM_MODEL", raising=False)
        monkeypatch.delenv("PINSEAL_VLM_BASE_URL", raising=False)
        assert load_vlm_only_config() is None

        # 仅设 PINSEAL_VLM_MODEL 不设 PINSEAL_VLM_API_KEY 仍不得复用文本 Key
        monkeypatch.setenv("PINSEAL_VLM_MODEL", "qwen-vl-max")
        assert load_vlm_only_config() is None

        monkeypatch.setenv("PINSEAL_VLM_API_KEY", "sk-vlm-only-secret")
        monkeypatch.setenv("PINSEAL_VLM_BASE_URL", "https://vlm.example.invalid/v1")
        cfg = load_vlm_only_config()
        assert cfg is not None
        assert cfg.model == "qwen-vl-max"
        assert cfg.base_url == "https://vlm.example.invalid/v1"
        assert "sk-vlm-only-secret" not in repr(cfg)

    def test_stm32_complete_text_page_never_triggers_vlm(self, tmp_path):
        pdf = _make_synth_vector_pdf(tmp_path / "stm32.pdf")
        lqfp = make_lqfp48()
        assert detect_missing_package_fields(lqfp, []) == []
        assert detect_missing_package_fields(lqfp, [171]) == []
        called = False

        def _fail_ocr(_imgs):
            nonlocal called
            called = True
            raise AssertionError("STM32 不应调用 OCR")

        ev_dir = tmp_path / "should_not_exist"
        rec, metrics = run_vector_vlm_ocr_fallback(
            pdf, lqfp, vector_pages=[], chip_name="STM32G431CBT6",
            package_name="LQFP-48", evidence_dir=ev_dir, ocr_runner=_fail_ocr,
        )
        assert rec.audit.triggered is False
        assert rec.audit.reconcile_status == "not_triggered"
        assert metrics == []
        assert called is False
        assert not ev_dir.exists()

    def test_vlm_and_ocr_run_independently_no_cross_feeding(self, tmp_path):
        pdf = _make_synth_vector_pdf(tmp_path / "esp32.pdf")
        items = render_vector_page_pair(pdf, 1, tmp_path / "imgs", dpi=300)
        vlm_payload = json.dumps({
            "epad_x_mm": {"min_mm": 3.95, "nom_mm": 4.0, "max_mm": 4.05},
            "epad_y_mm": {"min_mm": 3.95, "nom_mm": 4.0, "max_mm": 4.05},
            "evidence_page": 77,
        })
        client_vlm, calls = _make_mock_client([vlm_payload, vlm_payload], model="mock-vlm-independent")
        dims, metrics, err = extract_missing_dims_with_vlm(
            items, client_vlm, chip_name="ESP32-S3", package_name="QFN-56",
            missing_fields=["epad_x", "epad_y"],
        )
        assert err == "" and dims is not None and metrics is not None
        content_blocks = calls.calls[0]["messages"][1]["content"]
        assert isinstance(content_blocks, list)
        # 整页图 + 裁切放大图共 2 张均喂给 VLM
        img_blocks = [b for b in content_blocks if b.get("type") == "image_url"]
        assert len(img_blocks) == 2
        prompt_text = content_blocks[0]["text"]
        assert "OCR" not in prompt_text.upper()
        # P3：VLM Schema 已剔除 raw_json —— 提示词与 JSON Schema 均不得再出现 raw_json
        assert "raw_json" not in prompt_text
        dims_obj, _, _ = extract_missing_dims_with_vlm(
            items, client_vlm, chip_name="ESP32-S3", package_name="QFN-56",
            missing_fields=["epad_x", "epad_y"],
        )
        assert dims_obj is not None
        assert not hasattr(dims_obj, "raw_json")


# ---------------------------------------------------------------- 3. OCR 与数字解析


class TestOcrNumericExtraction:
    def test_parses_dot_and_european_comma_decimals(self):
        nums = extract_numeric_strings("D2=3.950 4.000 4.050  2,70±0,10  4,15")
        vals = [v for _, v in nums]
        assert vals == pytest.approx([3.95, 4.0, 4.05, 2.7, 0.1, 4.15])

    def test_local_ocr_unavailable_fails_closed(self, tmp_path):
        pdf = _make_synth_vector_pdf(tmp_path / "vec.pdf")
        items = render_vector_page_pair(pdf, 1, tmp_path / "imgs", dpi=300)
        res = run_local_ocr(items, preferred="nonexistent_engine")
        # preferred 未知时走 auto；若本机未装任何 OCR 引擎必须诚实返回 unavailable
        if not res.available:
            assert res.engine == "unavailable"
            assert res.tokens == []


# ---------------------------------------------------------------- 4. 三方对账与故障注入


class TestThreeWayReconciliation:
    def test_esp32s3_agreed_auto_fills_vlm_plus_ocr(self, tmp_path):
        pdf = _make_synth_vector_pdf(tmp_path / "esp32.pdf")
        items = render_vector_page_pair(pdf, 1, tmp_path / "imgs", dpi=300)
        pkg = make_qfn56(epad_x=None, epad_y=None, evidence_page=77)
        vlm = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            evidence_page=1,
        )
        ocr = _ocr_with_nums(["D2", "3.950", "4.000", "4.050", "E2", "3.950", "4.000", "4.050"])
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=vlm, vlm_available=True, vlm_model="qwen-vl-max",
            ocr_result=ocr, part_number="ESP32-S3",
        )
        assert rec.auto_applied is True
        assert rec.audit.reconcile_status == "agreed"
        assert rec.audit.source == "vlm+ocr"
        assert rec.package.epad_x is not None and rec.package.epad_x.nom_mm == 4.0
        assert rec.package.epad_y is not None and rec.package.epad_y.nom_mm == 4.0

    def test_bq25895_european_decimal_parsing_and_geometry_gate(self, tmp_path):
        pdf = _make_synth_vector_pdf(tmp_path / "bq.pdf")
        items = render_vector_page_pair(pdf, 1, tmp_path / "imgs", dpi=300)
        pkg = _make_bq25895_pkg()

        # 1) 几何安全尺寸（2,40 ± 0,10）+ 欧洲逗号小数 OCR → 三方一致自动填入 vlm+ocr
        vlm_ok = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=2.30, nom_mm=2.40, max_mm=2.50),
            epad_y_mm=DimensionRange(min_mm=2.30, nom_mm=2.40, max_mm=2.50),
            evidence_page=1,
        )
        ocr_ok = _ocr_with_nums(["2,40±0,10", "2,40±0,10"], page=1)
        rec_ok = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=vlm_ok, vlm_available=True, vlm_model="qwen-vl-max",
            ocr_result=ocr_ok, part_number="BQ25895",
        )
        assert rec_ok.auto_applied is True
        assert rec_ok.audit.source == "vlm+ocr"
        assert rec_ok.package.epad_x is not None and rec_ok.package.epad_x.nom_mm == 2.4

        # 2) TI bq25895.pdf p.63 原图真值（2,70 ± 0,10）：IPC-7351B 默认 B 档下
        #    EPAD 与外围焊盘间隙 0.070mm < 0.20mm → 三方对账诚实拦截为 geometry_conflict 降级黄屏！
        vlm_real = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=2.60, nom_mm=2.70, max_mm=2.80),
            epad_y_mm=DimensionRange(min_mm=2.60, nom_mm=2.70, max_mm=2.80),
            evidence_page=1,
        )
        ocr_real = _ocr_with_nums(["2,70±0,10", "2,70±0,10"], page=1)
        rec_real = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=vlm_real, vlm_available=True, vlm_model="qwen-vl-max",
            ocr_result=ocr_real, part_number="BQ25895",
        )
        assert rec_real.auto_applied is False
        assert rec_real.audit.reconcile_status == "geometry_conflict"
        assert rec_real.audit.source == "vlm_candidate"
        assert rec_real.package.epad_x is None
        assert rec_real.audit.visual_candidate_prefill["epad_x"]["nom_mm"] == 2.7
        assert "0.070mm" in rec_real.audit.summary_reason

    def test_fault_injection_tampered_vlm_reading_downgrades_to_l2(self, tmp_path):
        """故障注入 1：篡改 VLM 读数（4.0 → 4.5）而 OCR 仍为 3.950/4.000/4.050 → 降级 L2 黄屏预填候选。"""
        pdf = _make_synth_vector_pdf(tmp_path / "esp32.pdf")
        items = render_vector_page_pair(pdf, 1, tmp_path / "imgs", dpi=300)
        pkg = make_qfn56(epad_x=None, epad_y=None, evidence_page=77)
        tampered_vlm = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=4.4, nom_mm=4.5, max_mm=4.6),
            epad_y_mm=DimensionRange(min_mm=4.4, nom_mm=4.5, max_mm=4.6),
            evidence_page=1,
        )
        ocr = _ocr_with_nums(["3.950", "4.000", "4.050"])
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=tampered_vlm, vlm_available=True, vlm_model="qwen-vl-max",
            ocr_result=ocr, part_number="ESP32-S3",
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status == "disagreed"
        assert rec.audit.source == "vlm_candidate"
        assert rec.package.epad_x is None and rec.package.epad_y is None
        assert rec.audit.visual_candidate_prefill["candidate_label"] == CANDIDATE_LABEL
        assert rec.audit.visual_candidate_prefill["epad_x"]["nom_mm"] == 4.5

    def test_fault_injection_ocr_digits_missing_downgrades_to_l2(self, tmp_path):
        """故障注入 2：OCR 数字缺失（无 4.000 或 OCR 不可用）→ 降级 L2 黄屏，零绕过。"""
        pdf = _make_synth_vector_pdf(tmp_path / "esp32.pdf")
        items = render_vector_page_pair(pdf, 1, tmp_path / "imgs", dpi=300)
        pkg = make_qfn56(epad_x=None, epad_y=None, evidence_page=77)
        vlm = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            evidence_page=1,
        )
        # 2a. OCR 有其他数字但缺失 EPAD 4.000
        ocr_missing = _ocr_with_nums(["6.950", "7.000", "0.400"])
        rec1 = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=vlm, vlm_available=True, vlm_model="qwen-vl-max",
            ocr_result=ocr_missing, part_number="ESP32-S3",
        )
        assert rec1.auto_applied is False and rec1.audit.reconcile_status == "disagreed"
        assert rec1.package.epad_x is None
        assert rec1.audit.visual_candidate_prefill["candidate_label"] == CANDIDATE_LABEL

        # 2b. OCR 引擎不可用 → 仍 fail-closed 降级 L2 黄屏
        ocr_off = OcrResult(engine="unavailable", available=False, error="not installed")
        rec2 = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=vlm, vlm_available=True, vlm_model="qwen-vl-max",
            ocr_result=ocr_off, part_number="ESP32-S3",
        )
        assert rec2.auto_applied is False and rec2.audit.reconcile_status == "ocr_unavailable"
        assert rec2.package.epad_x is None

    def test_fault_injection_geometry_conflict_blocks_auto_fill(self, tmp_path):
        """故障注入 3：VLM 与 OCR 双双读错为 6.5×6.5（越过 QFN 限位 7.0-2*0.35=6.3）→ 几何冲突拦截。"""
        pdf = _make_synth_vector_pdf(tmp_path / "esp32.pdf")
        items = render_vector_page_pair(pdf, 1, tmp_path / "imgs", dpi=300)
        pkg = make_qfn56(epad_x=None, epad_y=None, evidence_page=77)
        bad_vlm = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=6.4, nom_mm=6.5, max_mm=6.6),
            epad_y_mm=DimensionRange(min_mm=6.4, nom_mm=6.5, max_mm=6.6),
            evidence_page=1,
        )
        bad_ocr = _ocr_with_nums(["6.4", "6.5", "6.6"])
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=bad_vlm, vlm_available=True, vlm_model="qwen-vl-max",
            ocr_result=bad_ocr, part_number="ESP32-S3",
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status == "geometry_conflict"
        assert rec.package.epad_x is None and rec.package.epad_y is None


# ---------------------------------------------------------------- 5. CLI + 审计绑定 + 看板标注


class TestCliAuditAndDashboard:
    def test_cli_l2_prefills_candidate_then_resolve_and_tamper_blocked(self, tmp_path):
        chip = _make_esp32_missing_epad_chip()
        pdf = _make_synth_vector_pdf(tmp_path / "esp32.pdf")
        # 渲染证据直接落入暂停目录 <out>/vlm_evidence（与真实 build 命令 vlm_evidence_dir 布局一致）
        out_pause = tmp_path / "pause"
        items = render_vector_page_pair(pdf, 1, out_pause / "vlm_evidence", dpi=300)
        vlm = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            evidence_page=1,
        )
        ocr_missing = _ocr_with_nums(["7.000"])
        rec = reconcile_vlm_ocr_geometry(
            chip.package, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=vlm, vlm_available=True, vlm_model="mock-vlm-check",
            ocr_result=ocr_missing, part_number="ESP32-S3",
        )
        with pytest.raises(Exception) as exc_info:
            cli_mod._run_verified_build(
                chip,
                out_pause,
                layers_override=2,
                channel_b_mode="offline_ir",
                vlm_ocr_audit=rec.audit,
                from_live_ingest=True,
            )
        assert getattr(exc_info.value, "exit_code", None) == 3
        pending = json.loads((out_pause / "pending_review.json").read_text(encoding="utf-8"))
        epad_item = next(a for a in pending["adjudications"] if a["pin_or_field"] == "EPAD_DIMS")
        assert epad_item["candidate_label"] == CANDIDATE_LABEL
        assert epad_item["epad_x"]["nom_mm"] == 4.0
        assert epad_item["epad_y"]["nom_mm"] == 4.0
        assert epad_item["reviewer"] == ""
        assert "视觉候选·待确认" in epad_item["source"]

        # 未填签字直接回传 --resolve → 不放行
        out_unfilled = tmp_path / "unfilled"
        res_unfilled = runner.invoke(app, [
            "build-from-ir", "--ir", str(out_pause / "chip_spec_ir.json"),
            "--out", str(out_unfilled), "--resolve", str(out_pause / "pending_review.json"),
        ])
        assert res_unfilled.exit_code == 3, res_unfilled.output

        # 篡改旁车 .meta.json 中 vlm_ocr_audit 模型名 → IR_INTEGRITY_MISMATCH Exit 2
        # （证据目录随迁：确保拦截归因于旁车哈希校验，而非证据目录缺失）
        tamper_dir = tmp_path / "tamper"
        tamper_dir.mkdir()
        shutil.copytree(out_pause / "vlm_evidence", tamper_dir / "vlm_evidence")
        (tamper_dir / "chip_spec_ir.json").write_text(
            (out_pause / "chip_spec_ir.json").read_text(encoding="utf-8"), encoding="utf-8",
        )
        meta_data = json.loads((out_pause / "chip_spec_ir.meta.json").read_text(encoding="utf-8"))
        meta_data["vlm_ocr_audit"]["vlm_model"] = "EVIL_TAMPERED_MODEL"
        (tamper_dir / "chip_spec_ir.meta.json").write_text(json.dumps(meta_data), encoding="utf-8")
        res_tamper = runner.invoke(app, [
            "build-from-ir", "--ir", str(tamper_dir / "chip_spec_ir.json"),
            "--out", str(tmp_path / "tamper_out"),
            "--resolve", str(out_pause / "pending_review.json"),
        ])
        assert res_tamper.exit_code == 2, res_tamper.output
        assert "IR_INTEGRITY_MISMATCH" in res_tamper.output

        # 人工签字确认 → Exit 0，最终看板保留签字信息
        epad_item["reviewer"] = "张三"
        resolved_file = tmp_path / "resolved.json"
        resolved_file.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")
        out_ok = tmp_path / "resolved_ok"
        res_ok = runner.invoke(app, [
            "build-from-ir", "--ir", str(out_pause / "chip_spec_ir.json"),
            "--out", str(out_ok), "--resolve", str(resolved_file),
        ])
        assert res_ok.exit_code == 0, res_ok.output
        data_ok = json.loads(res_ok.output)
        assert data_ok["vlm_ocr_summary"]["vlm_model"] == "mock-vlm-check"
        assert "张三" in (out_ok / "audit_report.html").read_text(encoding="utf-8")

    def test_html_report_labels_vlm_plus_ocr_source(self, tmp_path):
        pdf = _make_synth_vector_pdf(tmp_path / "esp32.pdf")
        items = render_vector_page_pair(pdf, 1, tmp_path / "imgs", dpi=300)
        pkg_missing = make_qfn56(epad_x=None, epad_y=None, evidence_page=77)
        vlm = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            evidence_page=1,
        )
        ocr = _ocr_with_nums(["3.950", "4.000", "4.050"])
        rec = reconcile_vlm_ocr_geometry(
            pkg_missing, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=vlm, vlm_available=True, vlm_model="qwen-vl-max",
            ocr_result=ocr, part_number="ESP32-S3",
        )
        chip = make_chip(rec.package)
        rep = cross_check(chip, channel_b_mode="offline_ir")
        html_out = render_audit_report_html(
            chip, rep, vlm_ocr_audit=rec.audit, channel_b_mode="offline_ir",
        )
        assert "vlm+ocr" in html_out
        assert "qwen-vl-max" in html_out


# ---------------------------------------------------------------- 6. 独立清单式规则提取阶段


class TestChecklistRuleExtraction:
    def test_checklist_validates_grounding_and_rejects_bad_rules(self, tmp_path):
        pdf = make_synthetic_datasheet(tmp_path / "esp32.pdf", filler_pages=2)
        loc = locate_datasheet_pages(pdf, package_hint="LQFP-48")
        rule_page_no = loc.rule_pages[0].page_number

        pin_table = PinTableIR(
            pin_count_total=2,
            pins=[
                PinSpec(number="1", name="VDD", electrical_type="POWER_IN", bank="POWER", evidence_page=1),
                PinSpec(number="2", name="PA11", electrical_type="BIDIR", bank="USB", evidence_page=1),
            ],
        )
        mixed_rules = DesignRulesIR(
            decoupling_rules=[
                # 合法：引脚名 VDD 自动归一为 "1"，页码命中规则页
                DecouplingRule(target_pins=["VDD"], cap_value="100nF", max_distance_mm=3.0,
                               evidence_page=rule_page_no, quote="100nF within 3.0mm"),
                # 驳回：引用不存在的引脚
                DecouplingRule(target_pins=["99"], cap_value="1uF", max_distance_mm=2.0,
                               evidence_page=rule_page_no, quote="bad pin"),
            ],
            diff_pair_rules=[
                # 驳回：页码不在规则章节（strict_page_match=True）
                DiffPairRule(pair_name="USB_DIFF", pos_pin="1", neg_pin="2", impedance_ohm=90,
                             trace_width_mm=0.25, spacing_mm=0.15, max_skew_mm=1.0,
                             evidence_page=999, quote="wrong page"),
            ],
            thermal_via_rule=ThermalViaRule(
                drill_mm=0.3, pad_mm=0.55, pitch_mm=1.0, target_net="GND",
                board_layers=4, evidence_page=rule_page_no,
            ),
        )
        client, _ = _make_mock_client([mixed_rules.model_dump_json()])
        grounded, report, metrics = extract_rules_checklist(
            loc.rule_pages, client, chip_name="STM32G431CBT6", package_name="LQFP-48",
            pin_table=pin_table, package=make_lqfp48(), strict_page_match=True,
        )
        assert len(metrics) == 1
        assert len(grounded.decoupling_rules) == 1
        assert grounded.decoupling_rules[0].target_pins == ["1"]
        assert grounded.diff_pair_rules == []
        # LQFP-48 无 EPAD，thermal_via_rule 须被驳回
        assert grounded.thermal_via_rule is None
        assert report.tier3_count == 1
        assert report.tier2_count == 0
        assert report.rejected_total == 3

        # 保持 make_rules 夹具兼容提示
        assert len(make_rules().diff_pair_rules) == 1


# ---------------------------------------------------------------- 7. P1-1 零值/半零矩阵（验收向量 1）


def _rendered(page: int = 77) -> list[RenderedImageRecord]:
    """构造直连 reconcile 用的渲染图存档记录（真实哈希占位）。"""
    return [
        RenderedImageRecord(
            page_number=page, kind="full_page", dpi=350,
            width_px=2970, height_px=4200, sha256="a" * 64,
        ),
        RenderedImageRecord(
            page_number=page, kind="mech_crop", dpi=420,
            width_px=2200, height_px=1800, crop_bbox_norm=(0.05, 0.12, 0.95, 0.88),
            sha256="b" * 64,
        ),
    ]


class TestZeroValueMatrix:
    """验收向量 1：零值/半零/部分缺失全拦截（lead 0/0/0、半零 0/nom/max、body 0/7/7.05、
    epad 0/0/0、pitch True/"0.4"；只缺 lead 不缺 epad、无 EPAD 矢量页能触发 VLM）。"""

    def test_lead_all_zero_blocks_l1_no_ghost_pads(self):
        pkg = make_qfn56(lead_width=dim(0, 0, 0))
        assert detect_missing_package_fields(pkg, [77]) == ["lead_width"]
        assert detect_missing_package_fields(pkg, []) == []  # 无矢量页零触发
        report = cross_check(make_chip(pkg))
        codes = {i.code for i in report.issues}
        assert "V4_PACKAGE_DIM_NONPOSITIVE" in codes
        assert "V4_EPAD_DIMS_MISSING" not in codes  # EPAD 完好不受牵连
        assert report.exit_code == 2  # L1 Exit 2，不发无 resolve 通道的黄屏
        with pytest.raises(ValueError, match="幽灵焊盘"):
            solve_footprint(pkg)

    def test_lead_half_zero_blocks_l1(self):
        pkg = make_qfn56(lead_width=dim(0, 0.2, 0.25))
        assert detect_missing_package_fields(pkg, [77]) == ["lead_width"]
        report = cross_check(make_chip(pkg))
        assert "V4_PACKAGE_DIM_NONPOSITIVE" in {i.code for i in report.issues}
        assert report.exit_code == 2
        with pytest.raises(ValueError, match="幽灵焊盘"):
            solve_footprint(pkg)

    def test_body_half_zero_unresolvable_l1(self):
        pkg = make_qfn56(epad_x=None, epad_y=None, body_x=dim(0, 7, 7.05), evidence_page=77)
        # body 零值 + EPAD 缺失一并检出；unfillable body_x 优先分流 unresolvable_l1
        assert detect_missing_package_fields(pkg, [77]) == ["body_x", "epad_x", "epad_y"]
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["body_x", "epad_x", "epad_y"], vector_pages=[77],
            rendered_images=_rendered(77), vlm_dims=None, vlm_available=False, vlm_model="",
            ocr_result=OcrResult(engine="unavailable", available=False),
            part_number="ESP32-S3",
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status == "unresolvable_l1"
        assert "L1 Exit 2" in rec.audit.summary_reason
        assert "body_x" in rec.audit.summary_reason
        assert rec.package.body_x.nom_mm == 7.0  # 原值保留，绝不落盘改写
        assert rec.package.epad_x is None  # EPAD 候选绝不绕过对账落盘
        report = cross_check(make_chip(pkg))
        assert "V4_PACKAGE_DIM_NONPOSITIVE" in {i.code for i in report.issues}
        assert report.exit_code == 2
        with pytest.raises(ValueError, match="零值/非正值"):
            solve_footprint(pkg)

    def test_epad_all_zero_routes_l2_with_resolve_channel_not_l1(self):
        pkg = make_qfn56(epad_x=dim(0, 0, 0), epad_y=dim(0, 0, 0))
        assert detect_missing_package_fields(pkg, [77]) == ["epad_x", "epad_y"]
        report = cross_check(make_chip(pkg))
        severities = {(i.severity, i.code) for i in report.issues}
        assert ("REVIEW_REQUIRED", "V4_EPAD_DIMS_MISSING") in severities  # EPAD 有 --resolve 通道 → L2
        assert "V4_PACKAGE_DIM_NONPOSITIVE" not in {i.code for i in report.issues}
        assert "V4_PACKAGE_DIM_INCONSISTENT" not in {i.code for i in report.issues}
        assert report.exit_code == 3
        # 复测整改：零值 EPAD 与 None 同口径——不画假焊盘、不抛 L1 ValueError
        fp = solve_footprint(pkg)
        assert not [p for p in fp.pads if p.is_exposed_pad]
        assert len([p for p in fp.pads if not p.is_exposed_pad]) == 56  # 外围焊盘不受牵连

    def test_epad_half_zero_keeps_l2_channel_not_oversize_l1(self):
        """半零 0/6.5/6.5（min=0）：路由 L2 补填通道，绝不因上界校验误升 L1。"""
        pkg = make_qfn56(epad_x=dim(0, 6.5, 6.5), epad_y=dim(0, 6.5, 6.5))
        report = cross_check(make_chip(pkg))
        codes = {i.code for i in report.issues}
        assert "V4_EPAD_DIMS_MISSING" in codes  # L2：有 --resolve 通道
        assert "V4_PACKAGE_DIM_INCONSISTENT" not in codes  # 上界校验在缺失态跳过
        assert report.exit_code == 3

    def test_epad_all_zero_vlm_agreed_auto_fills(self):
        pkg = make_qfn56(epad_x=dim(0, 0, 0), epad_y=dim(0, 0, 0), evidence_page=77)
        vlm = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            evidence_page=77,
        )
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[77],
            rendered_images=_rendered(77), vlm_dims=vlm, vlm_available=True,
            vlm_model="qwen-vl-max",
            ocr_result=_ocr_with_nums(["3.950", "4.000", "4.050"], page=77),
            part_number="ESP32-S3",
        )
        assert rec.auto_applied is True and rec.audit.source == "vlm+ocr"
        assert rec.package.epad_x is not None and rec.package.epad_x.nom_mm == 4.0

    def test_pitch_bool_and_string_rejected_at_parse(self):
        base = dict(make_qfn56().model_dump())
        for bad in (True, "0.4"):
            base["pitch_mm"] = bad
            with pytest.raises(ValidationError):
                PackageDimsIR(**base)
        base["pitch_mm"] = 0.4
        assert PackageDimsIR(**base).pitch_mm == 0.4

    def test_lead_only_missing_no_epad_triggers_vlm_and_auto_fills(self, tmp_path):
        pdf = _make_synth_vector_pdf(tmp_path / "lqfp.pdf")
        pkg = make_lqfp48(lead_width=dim(0, 0, 0))
        assert pkg.has_exposed_pad is False
        assert detect_missing_package_fields(pkg, [1]) == ["lead_width"]
        vlm_payload = json.dumps({
            "lead_width_mm": {"min_mm": 0.15, "nom_mm": 0.2, "max_mm": 0.25},
            "evidence_page": 1,
        })
        client, _ = _make_mock_client([vlm_payload], model="mock-vlm-lead")

        def fake_ocr(_imgs):
            return _ocr_with_nums(["0.150", "0.200", "0.250"])

        rec, metrics = run_vector_vlm_ocr_fallback(
            pdf, pkg, vector_pages=[1], chip_name="STM32G431CBT6",
            package_name="LQFP-48", vlm_dims_client=client,
            evidence_dir=tmp_path / "ev", ocr_runner=fake_ocr,
        )
        assert metrics, "无 EPAD 矢量页只缺 lead 必须真实触发 VLM 调用"
        assert rec.auto_applied is True and rec.audit.source == "vlm+ocr"
        assert rec.package.lead_width.nom_mm == 0.2

    def test_unfill_lead_by_vlm_routes_unresolvable_l1(self):
        """lead 零值且 VLM 未读出（严格 null）→ 无裁决通道 → unresolvable_l1，不发黄屏。"""
        pkg = make_qfn56(epad_x=None, epad_y=None, lead_width=dim(0, 0, 0), evidence_page=77)
        vlm = VlmExtractedDims(evidence_page=77)  # lead_width_mm=null
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["lead_width"], vector_pages=[77],
            rendered_images=_rendered(77), vlm_dims=vlm, vlm_available=True,
            vlm_model="qwen-vl-max",
            ocr_result=_ocr_with_nums(["0.150"], page=77),
            part_number="ESP32-S3",
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status == "unresolvable_l1"
        assert "L1 Exit 2" in rec.audit.summary_reason
        # cross_check 兜底：零 lead 仍为 L1 ERROR
        report = cross_check(make_chip(pkg))
        assert "V4_PACKAGE_DIM_NONPOSITIVE" in {i.code for i in report.issues}
        assert report.exit_code == 2


# ---------------------------------------------------------------- 8. P1-2 洗白 8 向量（验收向量 2）


class TestAntiWhitewashEightVectors:
    """验收向量 2：洗白 8 向量全非 agreed。

    1. 偏移 4.00/4.05/4.10；2. 零公差 4.04×3；3. 引脚号裸整数 2.0×3；
    4. 形位公差 3.90/4.00/4.10；5. 小公差 0.10 吸附 0.05；6. 跨页 p.78 洗白 p.77；
    7. lead 偏移 0.20/0.25/0.30；8. evidence_page=999。
    """

    def _pkg(self) -> PackageDimsIR:
        return make_qfn56(epad_x=None, epad_y=None, evidence_page=77)

    def _reconcile(self, pkg, vlm, ocr, *, rendered_page=77):
        return reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[rendered_page],
            rendered_images=_rendered(rendered_page), vlm_dims=vlm, vlm_available=True,
            vlm_model="qwen-vl-max", ocr_result=ocr, part_number="ESP32-S3",
        )

    def test_1_offset_reading_not_agreed(self):
        vlm = VlmExtractedDims(
            evidence_page=77,
            epad_x_mm=DimensionRange(min_mm=4.00, nom_mm=4.05, max_mm=4.10),
            epad_y_mm=DimensionRange(min_mm=4.00, nom_mm=4.05, max_mm=4.10),
        )
        rec = self._reconcile(
            self._pkg(), vlm,
            _ocr_with_nums(["3.950", "4.000", "4.050"], page=77),
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status != "agreed"
        assert rec.package.epad_x is None and rec.package.epad_y is None

    def test_2_zero_tolerance_not_agreed(self):
        vlm = VlmExtractedDims(
            evidence_page=77,
            epad_x_mm=DimensionRange(min_mm=4.04, nom_mm=4.04, max_mm=4.04),
            epad_y_mm=DimensionRange(min_mm=4.04, nom_mm=4.04, max_mm=4.04),
        )
        rec = self._reconcile(
            self._pkg(), vlm, _ocr_with_nums(["4.04", "4.04", "4.04"], page=77),
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status == "disagreed"
        assert any("零公差" in c.reason for c in rec.audit.checks)

    def test_3_bare_integer_pin_numbers_never_confirm(self):
        """OCR 中的引脚号裸整数（如 "4"）不得印证 4.000mm 读数。"""
        vlm = VlmExtractedDims(
            evidence_page=77,
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.00, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.00, max_mm=4.05),
        )
        # "4" 数值恰为 4.0（引脚号裸整数）；3.950/4.050 与 nom 4.000 差 0.05 超分级容差
        rec = self._reconcile(
            self._pkg(), vlm, _ocr_with_nums(["3.950", "4.050", "4"], page=77),
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status != "agreed"
        assert any("裸整数" in c.reason for c in rec.audit.checks)

    def test_4_form_tolerance_shift_not_agreed(self):
        vlm = VlmExtractedDims(
            evidence_page=77,
            epad_x_mm=DimensionRange(min_mm=3.90, nom_mm=4.00, max_mm=4.10),
            epad_y_mm=DimensionRange(min_mm=3.90, nom_mm=4.00, max_mm=4.10),
        )
        rec = self._reconcile(
            self._pkg(), vlm,
            _ocr_with_nums(["3.950", "4.000", "4.050", "0.05"], page=77),
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status != "agreed"

    def test_5_small_tolerance_absorbed_by_05_blocked(self):
        """半公差 0.10 不得被 0.05 token 吸附（老口径固定 0.05 容差会误判 agreed）。"""
        vlm = VlmExtractedDims(
            evidence_page=77,
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.05, max_mm=4.15),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.05, max_mm=4.15),
        )
        rec = self._reconcile(
            self._pkg(), vlm,
            _ocr_with_nums(["3.950", "4.000", "4.050", "0.05"], page=77),
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status != "agreed"
        assert any("未印证公差边界" in c.reason for c in rec.audit.checks)

    def test_6_cross_page_whitewash_blocked(self):
        """VLM 声称 p.78（未渲染），真实数据在 p.77 → evidence 门禁拦截。"""
        vlm = VlmExtractedDims(
            evidence_page=78,
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
        )
        rec = self._reconcile(
            self._pkg(), vlm,
            _ocr_with_nums(["3.950", "4.000", "4.050"], page=77),
            rendered_page=77,
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status == "disagreed"
        assert "不在渲染页" in rec.audit.summary_reason

    def test_7_lead_offset_not_agreed(self):
        """lead 读数偏移 +0.05（0.20/0.25/0.30 vs 真值 0.150/0.200/0.250）→ 分级容差拦截。"""
        pkg = make_qfn56(epad_x=None, epad_y=None, lead_width=dim(0, 0, 0), evidence_page=77)
        vlm = VlmExtractedDims(
            evidence_page=77,
            lead_width_mm=DimensionRange(min_mm=0.20, nom_mm=0.25, max_mm=0.30),
        )
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["lead_width"], vector_pages=[77],
            rendered_images=_rendered(77), vlm_dims=vlm, vlm_available=True,
            vlm_model="qwen-vl-max",
            ocr_result=_ocr_with_nums(["0.150", "0.200", "0.250"], page=77),
            part_number="ESP32-S3",
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status != "agreed"
        assert rec.package.lead_width.min_mm == 0  # 原零值保留，绝不落盘

    def test_8_evidence_page_999_blocked(self):
        vlm = VlmExtractedDims(
            evidence_page=999,
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
        )
        rec = self._reconcile(
            self._pkg(), vlm,
            _ocr_with_nums(["3.950", "4.000", "4.050"], page=77),
            rendered_page=77,
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status != "agreed"
        assert "999" in rec.audit.summary_reason


# ---------------------------------------------------------------- 9. P1-2 收紧单元（容差分级 / 裸整数 / 半公差邻近）


class TestOcrTighteningUnits:
    def test_tolerance_tiering_boundaries(self):
        assert ocr_match_tolerance_mm(0.4) == 0.005
        assert ocr_match_tolerance_mm(1.0) == 0.005
        assert ocr_match_tolerance_mm(1.001) == 0.01
        assert ocr_match_tolerance_mm(7.0) == 0.01

    def test_small_dim_rejects_006_offset(self):
        """目标 0.5mm 时偏移 0.006 不得命中（老口径 0.05 会放行）。"""
        ocr = _ocr_with_nums(["0.506"])
        assert _match_value_in_ocr(0.5, ocr, page_number=1) == []
        ocr_ok = _ocr_with_nums(["0.504"])
        assert _match_value_in_ocr(0.5, ocr_ok, page_number=1) == ["0.504"]

    def test_large_dim_tolerates_008_offset(self):
        """目标 2.0mm 时偏移 0.008 命中（>1.0mm 档 ±0.01）。"""
        ocr = _ocr_with_nums(["2.008"])
        assert _match_value_in_ocr(2.0, ocr, page_number=1) == ["2.008"]
        ocr_bad = _ocr_with_nums(["2.020"])
        assert _match_value_in_ocr(2.0, ocr_bad, page_number=1) == []

    def test_bare_integer_never_matches_equal_value(self):
        ocr = _ocr_with_nums(["4", "4.000"])
        assert _match_value_in_ocr(4.0, ocr, page_number=1) == ["4.000"]

    def test_cross_page_token_never_matches(self):
        ocr = _ocr_with_nums(["4.000"], page=78)
        assert _match_value_in_ocr(4.0, ocr, page_number=77) == []

    def test_half_tol_requires_proximity_to_nom_token(self):
        """半公差 0.100 与标称 4.000 同文本块 → agreed；远离（跨图洗白）→ 拒绝。"""
        pkg = make_qfn56(epad_x=None, epad_y=None, evidence_page=77)
        vlm = VlmExtractedDims(
            evidence_page=77,
            epad_x_mm=DimensionRange(min_mm=3.90, nom_mm=4.00, max_mm=4.10),
            epad_y_mm=DimensionRange(min_mm=3.90, nom_mm=4.00, max_mm=4.10),
        )
        far_tokens = [
            OcrTokenRecord(page_number=77, image_kind="mech_crop", text="4.000",
                           numeric_value=4.0, bbox_px=(10, 20, 40, 35), confidence=0.99),
            OcrTokenRecord(page_number=77, image_kind="mech_crop", text="0.100",
                           numeric_value=0.1, bbox_px=(5000, 5000, 5040, 5015), confidence=0.99),
        ]
        rec_far = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[77],
            rendered_images=_rendered(77), vlm_dims=vlm, vlm_available=True,
            vlm_model="qwen-vl-max",
            ocr_result=OcrResult(engine="tesseract", available=True,
                                 tokens=far_tokens, raw_text="4.000 0.100"),
            part_number="ESP32-S3",
        )
        assert rec_far.auto_applied is False
        assert rec_far.audit.reconcile_status != "agreed"

        near_tokens = [
            far_tokens[0],
            far_tokens[1].model_copy(update={"bbox_px": (10, 20, 60, 35)}),
        ]
        rec_near = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[77],
            rendered_images=_rendered(77), vlm_dims=vlm, vlm_available=True,
            vlm_model="qwen-vl-max",
            ocr_result=OcrResult(engine="tesseract", available=True,
                                 tokens=near_tokens, raw_text="4.000 0.100"),
            part_number="ESP32-S3",
        )
        assert rec_near.auto_applied is True
        assert rec_near.audit.reconcile_status == "agreed"

    def test_asymmetric_tolerance_band_not_confirmed_by_single_tol_token(self):
        """复测 P3 负例：非对称公差带 2.30/2.40/2.51（lo=0.10 / hi=0.11，diff 0.01 > 1e-6）
        不得被单一公差 token（0,10）印证 → 非 agreed。"""
        pkg = make_qfn56(epad_x=None, epad_y=None, evidence_page=77)
        vlm = VlmExtractedDims(
            evidence_page=77,
            epad_x_mm=DimensionRange(min_mm=2.30, nom_mm=2.40, max_mm=2.51),
            epad_y_mm=DimensionRange(min_mm=2.30, nom_mm=2.40, max_mm=2.51),
        )
        ocr = _ocr_with_nums(["2,40", "0,10"], page=77)  # nom 命中 + 单一公差 token，无 min/max
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[77],
            rendered_images=_rendered(77), vlm_dims=vlm, vlm_available=True,
            vlm_model="qwen-vl-max", ocr_result=ocr, part_number="ESP32-S3",
        )
        assert rec.auto_applied is False
        assert rec.audit.reconcile_status != "agreed"
        assert any("未印证公差边界" in c.reason for c in rec.audit.checks)


# ---------------------------------------------------------------- 10. P3 Schema 剔除 raw_json + P2 L1 红牌补传审计


class TestVlmSchemaAndL1RedCard:
    def test_vlm_schema_has_no_raw_json(self):
        schema = VlmExtractedDims.model_json_schema()
        assert "raw_json" not in json.dumps(schema, ensure_ascii=False)
        with pytest.raises(ValidationError):
            VlmExtractedDims.model_validate({"evidence_page": 1, "raw_json": "{}"})

    def test_l1_red_card_keeps_vlm_ocr_annotation(self, tmp_path):
        """验收向量 4：L1 红牌保留 vlm+ocr 标注（视觉候选不再在红牌上丢失）。"""
        pkg = make_qfn56(epad_x=None, epad_y=None, body_x=dim(0, 7, 7.05), evidence_page=77)
        chip = make_chip(pkg)
        pdf = _make_synth_vector_pdf(tmp_path / "esp32.pdf")
        items = render_vector_page_pair(pdf, 1, tmp_path / "imgs", dpi=300)
        vlm = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            evidence_page=1,
        )
        rec = reconcile_vlm_ocr_geometry(
            chip.package, missing_fields=["epad_x", "epad_y"], vector_pages=[1],
            rendered_images=[i.record for i in items],
            vlm_dims=vlm, vlm_available=True, vlm_model="qwen-vl-max",
            ocr_result=_ocr_with_nums(["7.000"]), part_number="ESP32-S3",
        )
        assert rec.audit.source == "vlm_candidate"
        out = tmp_path / "l1_red"
        with pytest.raises(Exception) as exc_info:
            cli_mod._run_verified_build(
                chip, out, layers_override=2, channel_b_mode="offline_ir",
                vlm_ocr_audit=rec.audit, from_live_ingest=True,
            )
        assert getattr(exc_info.value, "exit_code", None) == 2
        html = (out / "audit_report.html").read_text(encoding="utf-8")
        assert "视觉候选·待确认" in html
        assert "qwen-vl-max" in html


# ---------------------------------------------------------------- 11. P2 渲染截断留痕 + 看板 missing_fields 动态标注


class TestTruncationAndDashboardAnnotation:
    def test_render_truncation_recorded_in_trigger_reason(self):
        """P2：矢量页超出单次渲染上限时，截断页码如实记录在 trigger_reason。"""
        pkg = make_qfn56(epad_x=None, epad_y=None, evidence_page=77)
        vlm = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            evidence_page=77,
        )
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["epad_x", "epad_y"], vector_pages=[77, 78, 79, 80, 81],
            rendered_images=_rendered(77), vlm_dims=vlm, vlm_available=True,
            vlm_model="qwen-vl-max",
            ocr_result=_ocr_with_nums(["3.950", "4.000", "4.050"], page=77),
            part_number="ESP32-S3",
        )
        assert rec.audit.reconcile_status == "agreed"  # 截断不阻断同页证据对账
        assert "渲染截断" in rec.audit.trigger_reason
        assert "[78, 79, 80, 81]" in rec.audit.trigger_reason

    def test_dashboard_annotates_missing_fields_dynamically(self):
        """P2：看板按 missing_fields 动态标注来源——body 零值红标 L1 无裁决通道。"""
        pkg = make_qfn56(epad_x=None, epad_y=None, body_x=dim(0, 7, 7.05), evidence_page=77)
        rec = reconcile_vlm_ocr_geometry(
            pkg, missing_fields=["body_x", "epad_x", "epad_y"], vector_pages=[77],
            rendered_images=_rendered(77), vlm_dims=None, vlm_available=False, vlm_model="",
            ocr_result=OcrResult(engine="unavailable", available=False),
            part_number="ESP32-S3",
        )
        assert rec.audit.reconcile_status == "unresolvable_l1"
        chip = make_chip(pkg)
        html = render_audit_report_html(
            chip, cross_check(chip), vlm_ocr_audit=rec.audit, channel_b_mode="offline_ir",
        )
        # 非 EPAD 缺失字段动态来源行（绝不硬编码单一 EPAD 假设）
        assert "来源 · 本体宽 D" in html
        assert "VLM 补不齐 → L1 Exit 2（无裁决通道）" in html
        # 左栏 unresolvable_l1 专项红标
        assert "FAIL（VLM 补不齐 · 无裁决通道）" in html
        assert "来源 · EPAD 宽 D2" not in html  # EPAD 字段仍由上方专用行动态标注，不重复


# ---------------------------------------------------------------- 12. P0 矢量页 + --use-vlm 防记忆填充回归


class TestVectorPageAntiMemoryFill:
    """P0：机械图为矢量页且 --use-vlm 时，文本通道给出的 EPAD/引脚尺寸一律视为未证。"""

    def test_detect_missing_forces_epad_and_lead_when_use_vlm(self):
        pkg = make_qfn56(
            epad_x=dim(3.95, 4.0, 4.05),
            epad_y=dim(3.95, 4.0, 4.05),
            evidence_page=77,
        )
        # 不带 force_vlm_verify 时维持旧口径
        assert detect_missing_package_fields(pkg, [77]) == []
        # 带 force_vlm_verify=True 且有矢量页时，强制把 EPAD 与引脚尺寸加入待对账列表
        forced = detect_missing_package_fields(pkg, [77], force_vlm_verify=True)
        assert forced == ["lead_width", "lead_length", "epad_x", "epad_y"]
        # 无矢量页（如 STM32 文本页）仍零触发
        assert detect_missing_package_fields(pkg, [], force_vlm_verify=True) == []

    def test_vector_page_text_filled_4mm_triggers_reconcile_and_blocks_memory_green(self, tmp_path):
        import fitz

        pdf_path = tmp_path / "esp32_vec.pdf"
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        page.draw_rect(fitz.Rect(100, 100, 300, 300))
        doc.save(str(pdf_path))
        doc.close()

        # 文本通道“凭记忆”填了 EPAD 4.00
        pkg_mem = make_qfn56(
            epad_x=dim(3.95, 4.0, 4.05),
            epad_y=dim(3.95, 4.0, 4.05),
            evidence_page=1,
        )

        # 场景 A：无 VLM 凭据 → 强制触发对账，清掉文本记忆值（epad=None）→ 降 L2，禁止直通绿屏
        rec_unavail, _ = run_vector_vlm_ocr_fallback(
            pdf_path,
            pkg_mem,
            vector_pages=[1],
            chip_name="ESP32-S3",
            package_name="QFN-56",
            vlm_dims_client=None,
            evidence_dir=tmp_path / "ev_a",
            ocr_runner=lambda _imgs: OcrResult(engine="unavailable", available=False),
            dpi=300,
            force_unverified_vector=True,
        )
        assert rec_unavail.audit.triggered is True
        assert rec_unavail.auto_applied is False
        assert rec_unavail.audit.reconcile_status == "vlm_unavailable"
        assert rec_unavail.package.epad_x is None
        assert rec_unavail.package.epad_y is None

        # 场景 B：VLM + OCR 三方独立印证一致 → 才允许以 vlm+ocr 来源落盘
        vlm_payload = VlmExtractedDims(
            epad_x_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            epad_y_mm=DimensionRange(min_mm=3.95, nom_mm=4.0, max_mm=4.05),
            lead_width_mm=DimensionRange(min_mm=0.15, nom_mm=0.20, max_mm=0.25),
            lead_length_mm=DimensionRange(min_mm=0.30, nom_mm=0.40, max_mm=0.50),
            evidence_page=1,
        )
        vlm_client, _ = _make_mock_client([vlm_payload.model_dump_json()])
        rec_ok, metrics = run_vector_vlm_ocr_fallback(
            pdf_path,
            pkg_mem,
            vector_pages=[1],
            chip_name="ESP32-S3",
            package_name="QFN-56",
            vlm_dims_client=vlm_client,
            evidence_dir=tmp_path / "ev_b",
            ocr_runner=lambda _imgs: _ocr_with_nums(
                ["3.950", "4.000", "4.050", "0.15", "0.20", "0.25", "0.30", "0.40", "0.50"],
                page=1,
            ),
            dpi=300,
            force_unverified_vector=True,
        )
        assert rec_ok.audit.triggered is True
        assert rec_ok.auto_applied is True
        assert rec_ok.audit.reconcile_status == "agreed"
        assert rec_ok.audit.source == "vlm+ocr"
        assert len(metrics) == 1
        assert rec_ok.package.epad_x is not None
        assert rec_ok.package.epad_x.nom_mm == 4.0

    def test_tier2_geometry_readable_in_audit_report(self):
        """小项回归：audit_report.html 中 Tier2 参数可读化，不直接倾倒裸 dict。"""
        pkg = make_qfn56()
        chip = make_chip(pkg)
        report = cross_check(chip)
        manifest = {
            "tier1_native_drc": [],
            "tier2_geometry": [
                {
                    "kind": "STENCIL_APERTURES",
                    "count": 4,
                    "summary": {
                        "coverage_ratio": 0.625,
                        "area_ratio": 0.72,
                        "aspect_ratio": 1.85,
                        "window_w_mm": 1.60,
                        "window_h_mm": 1.60,
                    },
                },
                {
                    "kind": "THERMAL_VIAS",
                    "count": 9,
                    "mode": "via_in_pad",
                    "board_layers": 6,
                },
            ],
            "tier3_metadata_audit": [],
        }
        html = render_audit_report_html(chip, report, manifest=manifest)
        assert "覆盖率 62.5%" in html
        assert "面积比 0.72" in html
        assert "宽高比 1.85" in html
        assert "单格 1.60×1.60mm" in html
        assert "盘中孔" in html
        assert "{'coverage_ratio'" not in html

    def test_vlm_coarse_56_peripheral_plus_epad_57_no_conflict_and_conflict_table_real_values(self, tmp_path):
        """强审①回归：56 外围 + EPAD = 57 不判冲突；真实冲突时冲突表显示双方真实值，禁错显 57 vs 57。"""
        from pinseal.cli import _run_verified_build
        from pinseal.ingest.extract_pins import VlmCoarsePinCheck

        pkg = make_qfn56()  # pin_count=56, has_exposed_pad=True → 57 pins total
        chip = make_chip(pkg)
        assert len(chip.pin_table.pins) == 57

        # 场景 A：VLM 图示识别外围 56 脚，通道 A 含 EPAD 共 57 脚 → 不判 V1_PIN_COUNT_MISMATCH
        out_ok = tmp_path / "vlm_56_ok"
        _run_verified_build(
            chip,
            out_ok,
            layers_override=4,
            density_level="B",
            truth=None,
            adjudication_bundle=None,
            dry_run=True,
            validate=False,
            channel_b_mode="vlm_coarse",
            vlm_coarse=VlmCoarsePinCheck(total_pin_count=56, power_gnd_pins={}),
        )
        ok_html = (out_ok / "audit_report.html").read_text(encoding="utf-8")
        assert "V1_PIN_COUNT_MISMATCH" not in ok_html

        # 场景 B：VLM 识别 52 脚（真冲突）→ 冲突表显示 57 vs 52，绝不能错显 57 vs 57
        import typer

        out_bad = tmp_path / "vlm_52_bad"
        with pytest.raises(typer.Exit) as exc_info:
            _run_verified_build(
                chip,
                out_bad,
                layers_override=4,
                density_level="B",
                truth=None,
                adjudication_bundle=None,
                dry_run=True,
                validate=False,
                channel_b_mode="vlm_coarse",
                vlm_coarse=VlmCoarsePinCheck(total_pin_count=52, power_gnd_pins={}),
            )
        assert exc_info.value.exit_code == 2
        bad_html = (out_bad / "audit_report.html").read_text(encoding="utf-8")
        assert "V1_PIN_COUNT_MISMATCH" in bad_html
        assert "<td>57</td>" in bad_html
        assert "<td>52</td>" in bad_html
