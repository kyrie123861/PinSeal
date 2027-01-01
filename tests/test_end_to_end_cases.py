"""Phase 5 端到端测试：单文件 SVG/HTML 审查看板 + 4 大公开测试案例 + SKILL.md 完整性校验。"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from conftest import make_chip, make_lqfp48
from typer.testing import CliRunner

from pinseal.cli import app
from pinseal.eda import lceda_cli
from pinseal.models import (
    CheckIssue,
    ChipSpecIR,
    DesignRulesIR,
    DimensionRange,
    KeepoutRule,
    PackageDimsIR,
    VerificationReport,
)
from pinseal.report import (
    render_audit_report_html,
    render_footprint_svg,
    render_symbol_svgs,
)
from pinseal.report.html_builder import min_gap_pair, render_validation_halt_html
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.solvers.stencil_thermal import solve_stencil
from pinseal.solvers.symbol_partition import build_symbol_layout

ROOT = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT / "cases"
SKILL_DIR = ROOT / "skill"
runner = CliRunner()


def _dirty_eda_files(out_dir: Path) -> list[Path]:
    return [
        p for p in out_dir.rglob("*")
        if p.is_file() and p.suffix in (".eprj3", ".esch2", ".epcb2", ".ecfg")
    ]


def _assert_zero_external_links(html_text: str) -> None:
    # 剥离 W3C SVG 标准 XML 命名空间声明（非外链请求），严禁任何外部 HTTP/HTTPS 资源
    cleaned = html_text.replace('xmlns="http://www.w3.org/2000/svg"', "")
    assert "http://" not in cleaned.lower()
    assert "https://" not in cleaned.lower()


# ---------------------------------------------------------------- SVG & HTML 渲染红线


class TestSvgAndHtmlReport:
    def test_footprint_svg_y_up_to_y_down_ccw_and_valid_xml(self):
        """红线：FootprintGeom 为 Y-up，SVG 须显式做 svg_y = -geom_y 使 Pin 1 仍在左上且文字不倒置。"""
        fp = solve_footprint(make_lqfp48())
        svg = render_footprint_svg(fp)
        # 绝不能使用 scale(1,-1) 翻转整张 SVG 导致文字倒置
        assert "scale(1,-1)" not in svg and "scale(1, -1)" not in svg

        root = ET.fromstring(svg)
        ns = {"s": "http://www.w3.org/2000/svg"}
        pads: dict[str, tuple[float, float]] = {}
        for rect in root.findall(".//s:rect[@data-pad]", ns):
            num = rect.attrib["data-pad"]
            cx = float(rect.attrib["x"]) + float(rect.attrib["width"]) / 2.0
            cy = float(rect.attrib["y"]) + float(rect.attrib["height"]) / 2.0
            pads[num] = (cx, cy)

        # SVG Y-down 中：Pin 1 在左上 (x<0, y<0)，Pin 12 在左下 (x<0, y>0)，
        # Pin 25 在右下 (x>0, y>0)，Pin 37 在右上 (x>0, y<0)
        assert pads["1"][0] < 0 and pads["1"][1] < 0
        assert pads["12"][0] < 0 and pads["12"][1] > 0
        assert pads["25"][0] > 0 and pads["25"][1] > 0
        assert pads["37"][0] > 0 and pads["37"][1] < 0

        marker = root.find(".//s:polygon[@class='pin1-marker']", ns)
        assert marker is not None
        assert float(marker.attrib["data-x"]) < 0 and float(marker.attrib["data-y"]) < 0

    def test_symbol_svg_and_html_escape_special_pin_names(self):
        """特殊引脚名（含 <, >, &, 引号）必须安全转义，保证 SVG 为合法 XML 且 HTML 零外链。"""
        chip = make_chip(make_lqfp48())
        special_pins = [
            p.model_copy(update={"name": 'I/O<1>&"TX"'}) if p.number == "2" else p
            for p in chip.pin_table.pins
        ]
        chip = chip.model_copy(
            update={"pin_table": chip.pin_table.model_copy(update={"pins": special_pins})},
        )
        fp = solve_footprint(chip.package)
        sym = build_symbol_layout(chip.pin_table, chip.part_number)

        unit_svgs = render_symbol_svgs(sym)
        assert len(unit_svgs) == len(sym.units)
        for item in unit_svgs:
            # 每张符号 SVG 必须是严格合法的 XML（未转义的 <1> 会直接抛 ParseError）
            ET.fromstring(item["svg"])

        html_text = render_audit_report_html(
            chip, VerificationReport(subject=chip.part_number), footprint=fp, symbol=sym,
        )
        _assert_zero_external_links(html_text)
        assert "I/O&lt;1&gt;&amp;&quot;TX&quot;" in html_text or "I/O&lt;1&gt;&amp;&#34;TX&#34;" in html_text

    def test_footprint_svg_small_package_viewbox_layer_order_and_rotated_pad(self):
        """回归（Item 2）：小封装 viewBox 防裁断、钢网绘于焊盘上层、禁布区默认隐藏、旋转焊盘带 rotate()。"""
        # 1. Case 03 小封装（4×4 mm）viewBox 宽度保底 >= 360px 且两行底部标尺不溢出
        c3 = ChipSpecIR.model_validate_json(
            (CASES_DIR / "case03_bq25895_wqfn24" / "spec_ir.json").read_text(encoding="utf-8"),
        )
        fp3 = solve_footprint(c3.package)
        svg3 = render_footprint_svg(fp3)
        root3 = ET.fromstring(svg3)
        vb = [float(x) for x in root3.attrib["viewBox"].split()]
        assert vb[2] >= 360.0

        # 2. 钢网开窗图层必须绘制于焊盘图层之后（上层），蓝灰开窗叠加金色焊盘清晰可辨；
        #    禁布区图层默认隐藏（inline display:none，图层开关打开才显示）
        idx_pads = svg3.index('data-layer="pads"')
        idx_stencil = svg3.index('data-layer="stencil"')
        assert idx_stencil > idx_pads
        assert 'data-layer="keepout" style="display:none"' in svg3

        # 3. 旋转焊盘（rotation_deg != 0）必须在焊盘与阻焊 <rect> 施加 transform="rotate(...)"
        rot_pads = [
            p.model_copy(update={"rotation_deg": 45.0}) if p.number == "1" else p
            for p in fp3.pads
        ]
        fp_rot = fp3.model_copy(update={"pads": rot_pads})
        svg_rot = render_footprint_svg(fp_rot)
        ET.fromstring(svg_rot)
        assert 'transform="rotate(-45.00 ' in svg_rot

    def test_footprint_svg_conflict_highlight_and_gap_pair(self):
        """改版回归：冲突焊盘红框 + `PIN n / TAG` 等宽红标；间隙焊盘对实算标注真实数值。"""
        pkg = make_lqfp48()
        fp = solve_footprint(pkg)
        svg = render_footprint_svg(
            fp, package=pkg, part_number="STM32G431CBT6",
            conflicts=[{"number": "1", "tag": "DUPLICATED"}],
        )
        ET.fromstring(svg)
        assert "PIN 1 / DUPLICATED" in svg
        assert 'data-conflict="DUPLICATED"' in svg
        # 间隙焊盘对与最小间隙值来自真实求解几何（与 cross_check V5 同口径），可作高亮输入
        pair = min_gap_pair(fp)
        assert pair is not None
        (n1, n2), gap = pair
        assert gap > 0 and {n1, n2} <= {p.number.strip() for p in fp.pads}
        svg_gap = render_footprint_svg(
            fp, package=pkg, gap_highlight={"pair": pair[0], "value_mm": gap},
        )
        ET.fromstring(svg_gap)
        assert f"间隙 {gap:.2f} mm" in svg_gap

    def test_degraded_channel_b_line_rendered_when_signed_off(self):
        """改版回归：降级通过（通道 B 覆盖不足经 --resolve 签字）必须在结论行下方明示覆盖率。"""
        chip = make_chip(make_lqfp48())
        report = VerificationReport(
            subject=chip.part_number,
            channel_b_mode="ground_truth",
            channel_b_verified_pins=47,
            channel_b_total_pins=48,
            channel_b_coverage=47 / 48,
        )
        assert report.channel_b_degraded is True
        html_text = render_audit_report_html(
            chip, report, footprint=solve_footprint(chip.package),
        )
        assert "降级通过" in html_text
        assert "97.9%" in html_text
        assert "已人工签字放行" in html_text

    def test_footprint_svg_two_sided_package_and_keepout_xml_escape(self):
        """回归：双列封装（SOIC/DFN 空顶底边）不抛 IndexError，右侧冲突标签不溢出 viewBox，禁布区锚点安全转义。"""
        pkg = PackageDimsIR(
            family="SOIC",
            package_name="SOIC-8_3.9x4.9mm_P1.27mm",
            pin_count=8,
            pins_per_side=(4, 0, 4, 0),
            pitch_mm=1.27,
            body_x=DimensionRange(min_mm=3.8, nom_mm=3.9, max_mm=4.0),
            body_y=DimensionRange(min_mm=4.8, nom_mm=4.9, max_mm=5.0),
            span_x=DimensionRange(min_mm=5.8, nom_mm=6.0, max_mm=6.2),
            span_y=DimensionRange(min_mm=4.8, nom_mm=4.9, max_mm=5.0),
            lead_width=DimensionRange(min_mm=0.31, nom_mm=0.41, max_mm=0.51),
            lead_length=DimensionRange(min_mm=0.40, nom_mm=0.835, max_mm=1.27),
            evidence_page=1,
        )
        fp = solve_footprint(pkg)
        # 构造含 XML 特殊字符的锚点焊盘与禁布区，验证严格 XML 转义
        special_pads = [
            p.model_copy(update={"number": "A&<1>"}) if p.number == "1" else p
            for p in fp.pads
        ]
        fp_special = fp.model_copy(update={"pads": special_pads})
        rules = DesignRulesIR(
            keepout_rules=[
                KeepoutRule(
                    zone_name="RF<Keep>&Out",
                    clearance_mm=0.5,
                    prohibit_types=["COPPER"],
                    anchor_pins=["A&<1>"],
                    evidence_page=2,
                ),
            ],
        )
        svg = render_footprint_svg(
            fp_special,
            package=pkg,
            part_number="SOIC8-TEST",
            conflicts=[{"number": "8", "tag": "CONFLICT"}],
            chip_rules=rules,
        )
        root = ET.fromstring(svg)
        ns = {"s": "http://www.w3.org/2000/svg"}
        vb = [float(v) for v in root.attrib["viewBox"].split()]
        vb_min_x, vb_max_x = vb[0], vb[0] + vb[2]
        assert "PIN 8 / CONFLICT" in svg
        # 右侧脚 8 的红标白底矩形必须完整留在 viewBox 内
        conf_g = root.find(".//s:g[@data-layer='conflicts']", ns)
        assert conf_g is not None
        label_rects = [r for r in conf_g.findall("s:rect", ns) if r.attrib.get("fill") == "#ffffff"]
        assert len(label_rects) == 1
        rx = float(label_rects[0].attrib["x"])
        rw = float(label_rects[0].attrib["width"])
        assert rx >= vb_min_x and (rx + rw) <= vb_max_x

    def test_format_validate_failed_and_dry_run_report_consistency(self):
        """回归：format_validate 失败时必须展示红牌拦截 EXIT 2（绝不误报建库完成/演练模式）；dry-run 工程行不标红。"""
        chip = make_chip(make_lqfp48())
        fp = solve_footprint(chip.package)
        report = VerificationReport(subject=chip.part_number)

        fv_fail = {
            "cli_available": True,
            "passed": False,
            "files": [{"file": "PCB1.epcb2", "passed": False, "summary": {}}],
        }
        html_fail = render_audit_report_html(
            chip, report, footprint=fp, format_validate_summary=fv_fail, project_generated=False,
        )
        assert "badge-HARD_HALTED" in html_fail
        assert "EXIT 2 · HALTED" in html_fail
        assert "已拦截，未生成工程" in html_fail
        assert "FORMAT_VALIDATE_FAILED" in html_fail
        assert "建库完成" not in html_fail
        assert "演练模式（--dry-run）" not in html_fail
        assert '<span class="check-val">0 ERR</span>' not in html_fail
        assert '<span class="check-val">FAIL</span>' in html_fail
        assert "lceda-pro validate: FAIL (CLI ERROR)" in html_fail

        html_dry = render_audit_report_html(
            chip, report, footprint=fp, project_generated=False, dry_run=True,
        )
        assert "badge-PASSED" in html_dry
        assert "演练通过" in html_dry
        assert "演练跳过" in html_dry
        assert "EXIT 0 · 演练模式（--dry-run）" in html_dry
        assert "check-row st-off" in html_dry

    def test_sidebar_checks_and_conflict_rows_for_l2_and_diff_name_dupes(self):
        """回归：L2 IO 差异在左栏点亮 review；异名重复脚同时展示双名；Schema 熔断保留 subject 与 pre-wrap。"""
        chip = make_chip(make_lqfp48())
        # 脚 12 重复出现且两个条目名称不同
        dup_pins = list(chip.pin_table.pins)
        dup_pins[-1] = dup_pins[11].model_copy(update={"name": "ALT_DUP"})
        chip_dup = chip.model_copy(
            update={"pin_table": chip.pin_table.model_copy(update={"pins": dup_pins})},
        )
        rep_dup = VerificationReport(
            subject=chip_dup.part_number,
            issues=[
                CheckIssue(
                    severity="ERROR",
                    code="V2_PIN_MISSING_OR_DUPLICATE",
                    category="pin_table",
                    message="引脚编号重复：['12']",
                    subject="12",
                ),
            ],
        )
        html_dup = render_audit_report_html(chip_dup, rep_dup, footprint=solve_footprint(chip.package))
        assert f"{dup_pins[11].name} / ALT_DUP" in html_dup

        # offline_ir 下存在 L2 V3_IO_NAME_DIFF 时，左栏双通道一致必须标为 review 而非未执行
        rep_l2 = VerificationReport(
            subject=chip.part_number,
            channel_b_mode="offline_ir",
            issues=[
                CheckIssue(
                    severity="REVIEW_REQUIRED",
                    code="V3_IO_NAME_DIFF",
                    category="pin_table",
                    message='普通 IO 引脚名拼写差异：脚 10 提取名 "PA0" vs 真值 "PA0_WKUP"',
                    subject="10",
                    candidates=["PA0", "PA0_WKUP"],
                ),
            ],
        )
        html_l2 = render_audit_report_html(chip, rep_l2, footprint=solve_footprint(chip.package))
        assert "1 DIFF" in html_l2
        assert "st-review" in html_l2

        # Schema 熔断模板保留 subject 与多行 pre-wrap 样式
        halt_rep = VerificationReport(
            subject="bad_ir.json",
            issues=[
                CheckIssue(
                    severity="ERROR",
                    code="IR_VALIDATION_ERROR",
                    category="schema",
                    message="line1\n  line2",
                ),
            ],
        )
        halt_html = render_validation_halt_html(halt_rep)
        assert "bad_ir.json" in halt_html
        assert 'class="msg"' in halt_html
        assert "white-space: pre-wrap" in halt_html


class TestPublicCasePinoutAuthenticity:
    """回归（Item 1）：公开正例引脚表防幻觉/防虚构校验（逐脚核对原厂手册）。"""

    @pytest.mark.parametrize("case_name", [
        "case01_stm32g431_lqfp48",
        "case02_esp32s3_qfn56",
        "case03_bq25895_wqfn24",
    ])
    def test_no_duplicate_signal_pin_names_in_positive_cases(self, case_name: str):
        chip = ChipSpecIR.model_validate_json(
            (CASES_DIR / case_name / "spec_ir.json").read_text(encoding="utf-8"),
        )
        non_pwr_names = [
            p.name for p in chip.pin_table.pins
            if p.electrical_type not in ("POWER_IN", "POWER_OUT", "GND")
        ]
        assert len(non_pwr_names) == len(set(non_pwr_names)), (
            f"{case_name} 存在重复非电源/地引脚名"
        )

    def test_esp32s3_authentic_pinout_no_hallucinated_gpios(self):
        chip = ChipSpecIR.model_validate_json(
            (CASES_DIR / "case02_esp32s3_qfn56" / "spec_ir.json").read_text(encoding="utf-8"),
        )
        by_num = {p.number: p.name for p in chip.pin_table.pins}
        all_names = set(by_num.values())
        # 真实 ESP32-S3 无 GPIO22..25，且不存在 GPIO49+
        for n in (*range(22, 26), *range(49, 60)):
            assert f"GPIO{n}" not in all_names, f"ESP32-S3 出现虚构引脚 GPIO{n}"
        # 核对官方 ESP32-S3 Datasheet v2.2 Table 2-1 关键脚位
        assert by_num["1"] == "LNA_IN"
        assert by_num["25"] == "GPIO19"
        assert by_num["26"] == "GPIO20"
        assert by_num["29"] == "VDD_SPI"
        assert by_num["44"] == "MTCK"
        assert by_num["49"] == "U0TXD"
        assert by_num["50"] == "U0RXD"
        assert by_num["53"] == "XTAL_N"
        assert by_num["54"] == "XTAL_P"
        assert by_num["57"] == "GND"
        usb = chip.rules.diff_pair_rules[0]
        assert (usb.pos_pin, usb.neg_pin) == ("26", "25")

    def test_stm32g431_and_bq25895_authentic_key_pins(self):
        c1 = ChipSpecIR.model_validate_json(
            (CASES_DIR / "case01_stm32g431_lqfp48" / "spec_ir.json").read_text(encoding="utf-8"),
        )
        p1 = {p.number: p.name for p in c1.pin_table.pins}
        assert p1["1"] == "VBAT"
        assert p1["22"] == "PB10"
        assert p1["33"] == "PA11"
        assert p1["34"] == "PA12"
        assert p1["45"] == "PB8-BOOT0"

        c3 = ChipSpecIR.model_validate_json(
            (CASES_DIR / "case03_bq25895_wqfn24" / "spec_ir.json").read_text(encoding="utf-8"),
        )
        p3 = {p.number: p.name for p in c3.pin_table.pins}
        assert p3["1"] == "VBUS"
        assert p3["2"] == "D+"
        assert p3["3"] == "D-"
        assert p3["24"] == "DSEL"
        assert p3["25"] == "PowerPAD"


# ---------------------------------------------------------------- 4 大公开案例全离线端到端回归


class TestPublicCasesOffline:
    @pytest.mark.parametrize("case_name", [
        "case01_stm32g431_lqfp48",
        "case02_esp32s3_qfn56",
        "case03_bq25895_wqfn24",
    ])
    def test_positive_cases_quant_assertions_and_html(self, case_name: str, tmp_path: Path):
        cdir = CASES_DIR / case_name
        spec_path = cdir / "spec_ir.json"
        expected = json.loads((cdir / "expected.json").read_text(encoding="utf-8"))
        truth_path = cdir / "ground_truth_pins.json"
        out = tmp_path / case_name

        args = ["build-from-ir", "--ir", str(spec_path), "--out", str(out), "--layers", "2"]
        if truth_path.is_file():
            args.extend(["--truth", str(truth_path)])

        res = runner.invoke(app, args)
        assert res.exit_code == expected["exit_code"], res.output
        data = json.loads(res.output)
        assert data["status"] == "PASSED"
        assert Path(data["eprj3"]).is_file()

        # 校验单文件交互式 HTML 审查看板（零外链、含嵌入式 SVG）
        html_path = Path(data["audit_report"])
        assert html_path.is_file()
        html_text = html_path.read_text(encoding="utf-8")
        _assert_zero_external_links(html_text)
        assert "<svg " in html_text and "badge-PASSED" in html_text

        # 硬核量化指标断言（IPC-7351B 误差 <= 0.02mm、IPC-7525 钢网达标、Unit 数准确）
        chip = ChipSpecIR.model_validate_json(spec_path.read_text(encoding="utf-8"))
        assert len(chip.pin_table.pins) == expected["pin_count"]

        fp = solve_footprint(chip.package)
        tol = expected["tol_mm"]
        assert fp.calc_trace["Z_max_mm"] == pytest.approx(expected["z_max_mm"], abs=tol)
        assert fp.calc_trace["G_min_mm"] == pytest.approx(expected["g_min_mm"], abs=tol)
        assert fp.calc_trace["X_max_mm"] == pytest.approx(expected["x_max_mm"], abs=tol)
        assert fp.calc_trace["pad_gap_mm"] == pytest.approx(expected["pad_gap_mm"], abs=tol)

        sym = build_symbol_layout(chip.pin_table, chip.part_number)
        assert len(sym.units) == expected["symbol_units"]

        if "stencil_count" in expected:
            assert chip.package.epad_x is not None and chip.package.epad_y is not None
            st = solve_stencil(chip.package.epad_x.nom_mm, chip.package.epad_y.nom_mm)
            assert len(st.apertures) == expected["stencil_count"]
            cov_lo, cov_hi = expected["stencil_coverage_range"]
            assert cov_lo <= float(st.summary["coverage_actual"]) <= cov_hi
            assert float(st.summary["area_ratio_min"]) >= expected["stencil_area_ratio_min"]
            assert float(st.summary["aspect_ratio_min"]) >= expected["stencil_aspect_ratio_min"]

            manifest = json.loads((out / "rules_manifest.json").read_text(encoding="utf-8"))
            vias_entry = next(e for e in manifest["tier2_geometry"] if e["kind"] == "THERMAL_VIAS")
            assert vias_entry["count"] == expected["thermal_vias_2l4l_count"]

        # 离线 verify 审计通过
        v_res = runner.invoke(app, ["verify", "--eprj3", str(out), "--skip-cli"])
        assert v_res.exit_code == 0, v_res.output
        assert json.loads(v_res.output)["tier3_audit"]["passed"] is True

    def test_case04_fault_injection_100pct_hard_halt_and_l2_closed_loop(self, tmp_path: Path):
        cdir = CASES_DIR / "case04_fault_injection"
        expected = json.loads((cdir / "expected.json").read_text(encoding="utf-8"))

        # 1. 全部 3 组 L1 埋雷反例：100% Exit Code 2、0 脏 EDA 文件、产出红牌 audit_report.html
        for fault in expected["faults"]:
            out = tmp_path / fault["name"]
            args = ["build-from-ir", "--ir", str(cdir / fault["ir"]), "--out", str(out)]
            if fault.get("truth"):
                args.extend(["--truth", str(cdir / fault["truth"])])
            res = runner.invoke(app, args)
            assert res.exit_code == fault["exit_code"] == 2, f"{fault['name']}: {res.output}"
            data = json.loads(res.output)
            assert data["status"] == "HARD_HALTED"
            error_codes = {e["code"] for e in data["errors"]}
            for req_code in fault["required_error_codes"]:
                assert req_code in error_codes, f"{fault['name']} 缺少 {req_code}: {error_codes}"
            assert len(_dirty_eda_files(out)) == fault["dirty_eda_files"] == 0
            # 红牌熔断审查看板必须存在且零外链
            html_path = Path(data["audit_report"])
            assert html_path.is_file()
            html_text = html_path.read_text(encoding="utf-8")
            _assert_zero_external_links(html_text)
            assert 'id="halt-alert"' in html_text and "badge-HARD_HALTED" in html_text
            if fault["name"] == "fault_01_missing_dup_pin":
                # 回归（Item 3①）：缺第 48 脚必须以 <MISSING> ERROR 行补入双通道引脚核对表
                assert "&lt;MISSING&gt;" in html_text
                assert 'data-conflict="1"' in html_text

        # 2. L2 软熔断闭环：Exit 3（黄牌报告 + pending_review.json + 0 脏文件）→ --resolve → Exit 0
        l2 = expected["l2_closed_loop"]
        base_ir = (cdir / l2["base_ir"]).resolve()
        truth_file = cdir / l2["truth"]
        resolve_file = cdir / l2["resolve"]

        out_l2 = tmp_path / "l2_pause"
        r_pause = runner.invoke(app, [
            "build-from-ir", "--ir", str(base_ir), "--truth", str(truth_file),
            "--out", str(out_l2), "--layers", "2",
        ])
        assert r_pause.exit_code == l2["initial_exit_code"] == 3, r_pause.output
        assert _dirty_eda_files(out_l2) == []
        d_pause = json.loads(r_pause.output)
        assert Path(d_pause["pending_review_path"]).is_file()
        assert 'id="review-alert"' in Path(d_pause["audit_report"]).read_text(encoding="utf-8")

        out_ok = tmp_path / "l2_resolved"
        r_ok = runner.invoke(app, [
            "build-from-ir", "--ir", str(base_ir), "--truth", str(truth_file),
            "--resolve", str(resolve_file), "--out", str(out_ok), "--layers", "2",
        ])
        assert r_ok.exit_code == l2["resolved_exit_code"] == 0, r_ok.output
        d_ok = json.loads(r_ok.output)
        assert Path(d_ok["eprj3"]).is_file()
        # 回归（Item 3②）：L2 --resolve 放行后引脚核对表必须展示签字备注与 RESOLVED 标签
        resolved_html = Path(d_ok["audit_report"]).read_text(encoding="utf-8")
        assert "已人工裁决放行" in resolved_html
        assert "DS12589 Table 12" in resolved_html
        assert "pill-RESOLVED" in resolved_html

    def test_schema_validation_halt_emits_red_audit_report_and_no_dirty_files(self, tmp_path: Path):
        """回归（Item 3③）：非法 IR（min_mm > max_mm 等 Schema 校验熔断）同样产出红牌 audit_report.html。"""
        bad_ir = tmp_path / "bad_schema.json"
        bad_ir.write_text('{"part_number": "BAD", "package": {"body_x": {"min_mm": 9.0, "nom_mm": 7.0, "max_mm": 5.0}}}',
                          encoding="utf-8")
        out = tmp_path / "bad_out"
        res = runner.invoke(app, ["build-from-ir", "--ir", str(bad_ir), "--out", str(out)])
        assert res.exit_code == 2, res.output
        data = json.loads(res.output)
        assert data["status"] == "HARD_HALTED"
        assert _dirty_eda_files(out) == []
        html_path = Path(data["audit_report"])
        assert html_path.is_file()
        html_text = html_path.read_text(encoding="utf-8")
        _assert_zero_external_links(html_text)
        assert 'id="halt-alert"' in html_text and "badge-HARD_HALTED" in html_text

    def test_epad_missing_dims_l2_yellow_report_no_fake_epad_and_vector_note(self, tmp_path: Path):
        """阶段一 B 方案：has_exposed_pad=True 且尺寸 None → L2 黄牌看板、明确写待人工补填、不画假 EPAD、标注 vector-only。"""
        from pinseal.models import ChipSpecIR
        from pinseal.report import render_audit_report_html
        from pinseal.solvers.ipc7351 import solve_footprint
        from pinseal.verifier.cross_check import cross_check

        raw = json.loads((CASES_DIR / "case02_esp32s3_qfn56" / "spec_ir.json").read_text(encoding="utf-8"))
        raw["package"]["epad_x"] = None
        raw["package"]["epad_y"] = None
        ir_path = tmp_path / "esp32_epad_null.json"
        ir_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")

        out = tmp_path / "l2_epad_null"
        res = runner.invoke(
            app,
            [
                "build-from-ir", "--ir", str(ir_path),
                "--truth", str(CASES_DIR / "case02_esp32s3_qfn56" / "ground_truth_pins.json"),
                "--out", str(out), "--layers", "2",
            ],
        )
        assert res.exit_code == 3, res.output
        data = json.loads(res.output)
        assert data["status"] == "REVIEW_REQUIRED"
        assert _dirty_eda_files(out) == []
        html_text = Path(data["audit_report"]).read_text(encoding="utf-8")
        _assert_zero_external_links(html_text)
        assert 'data-state="REVIEW_REQUIRED"' in html_text
        assert "EXIT 3 · REVIEW" in html_text
        assert "EPAD 尺寸待人工补填" in html_text
        assert "V4_EPAD_DIMS_MISSING" in html_text
        assert 'class="check-row st-review"' in html_text
        assert "待人工补填" in html_text
        # 绝不画假 EPAD 焊盘矩形（#e4e7ea 为 EPAD_GRAY，57 号焊盘不得出现）
        assert 'data-pad="57"' not in html_text
        assert 'fill="#e4e7ea"' not in html_text

        # 带 ingest_metrics.located.vector_only_package_pages=[77, 78] 时看板显式标注 vector-only 页码
        chip = ChipSpecIR.model_validate(raw)
        fp = solve_footprint(chip.package)
        rep = cross_check(chip, footprint=fp)
        html_vec = render_audit_report_html(
            chip, rep, footprint=fp,
            ingest_metrics={
                "models": ["deepseek-v4.1-flash-1214-cheap"],
                "located": {"vector_only_package_pages": [77, 78]},
            },
        )
        assert "vector-only" in html_vec and "p.77, 78" in html_vec
        assert "EPAD 尺寸待人工补填" in html_vec
        assert 'data-pad="57"' not in html_vec

    def test_redundant_gitkeep_files_removed(self):
        """回归（Item 4②）：已有真实文件的目录不得残留冗余 .gitkeep。"""
        assert not (CASES_DIR / ".gitkeep").exists()
        assert not (SKILL_DIR / "references" / ".gitkeep").exists()
        assert not (ROOT / "src" / "pinseal" / "report" / "templates" / ".gitkeep").exists()


# ---------------------------------------------------------------- SKILL.md 与参考手册检查


class TestSkillPackage:
    def test_skill_frontmatter_and_references_complete(self):
        skill_md = SKILL_DIR / "SKILL.md"
        assert skill_md.is_file()
        text = skill_md.read_text(encoding="utf-8")
        assert re.match(r"^---\s*\nname:\s*pinseal\s*\ndescription:", text)
        assert "Exit Code 2" in text and "Exit Code 3" in text

        gotchas = (SKILL_DIR / "references" / "easyeda-format-gotchas.md").read_text(encoding="utf-8")
        assert "1 unit = 1 mil" in gotchas and "DIFFER_ENTAIL" in gotchas
        ipc = (SKILL_DIR / "references" / "ipc7351-7525-cheatsheet.md").read_text(encoding="utf-8")
        assert "0.66" in ipc and "1.50" in ipc
        tax = (SKILL_DIR / "references" / "chip-rule-taxonomy.md").read_text(encoding="utf-8")
        assert "Tier 1" in tax and "Tier 2" in tax and "Tier 3" in tax


# ---------------------------------------------------------------- 真机 CLI 门禁（Cases 1~3）


def _detect() -> str | None:
    try:
        return str(lceda_cli.detect_lceda_executable())
    except FileNotFoundError:
        return None


requires_lceda = pytest.mark.skipif(
    _detect() is None, reason="未找到 lceda-pro.exe（真机门禁在本机执行）")


class TestPublicCasesRealCli:
    @requires_lceda
    @pytest.mark.parametrize("case_name", [
        "case01_stm32g431_lqfp48",
        "case02_esp32s3_qfn56",
        "case03_bq25895_wqfn24",
    ])
    def test_positive_cases_pass_real_format_validate_and_verify(self, case_name: str, tmp_path: Path):
        """真机硬门禁：Case 1 / 2 / 3 生成工程全部通过 lceda-pro format validate（0 ERROR）与 verify。"""
        cdir = CASES_DIR / case_name
        out = tmp_path / f"real_{case_name}"
        args = [
            "build-from-ir", "--ir", str(cdir / "spec_ir.json"),
            "--out", str(out), "--layers", "2", "--validate",
        ]
        if (cdir / "ground_truth_pins.json").is_file():
            args.extend(["--truth", str(cdir / "ground_truth_pins.json")])

        res = runner.invoke(app, args)
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["format_validate"]["cli_available"] is True
        assert data["format_validate"]["passed"] is True
        assert "lceda-pro validate: PASS (0 ERROR)" in Path(data["audit_report"]).read_text(encoding="utf-8")

        v_res = runner.invoke(app, ["verify", "--eprj3", str(out)])
        assert v_res.exit_code == 0, v_res.output
        v_data = json.loads(v_res.output)
        assert v_data["status"] == "PASSED" and v_data["format_validate"]["passed"] is True
