"""Phase 4 单元测试：PDF 定向定位器、LLM 客户端与异构双通道提取器（全离线、零网络）。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import fitz
import pytest
from conftest import (
    make_chip,
    make_lqfp48,
    make_qfn56,
    make_rules,
    make_thermal_rule,
    write_truth_json,
)

from pinseal.ingest import (
    LLMConfig,
    MissingApiKeyError,
    OpenAICompatibleClient,
    extract_chip_spec_from_pdf,
    extract_design_rules,
    extract_package_dims,
    extract_pins_deterministic,
    extract_pins_dual_channel,
    format_pages_for_prompt,
    locate_datasheet_pages,
)

# ---------------------------------------------------------------- 合成测试 PDF 生成器


def _draw_bordered_table(page: fitz.Page, rows: list[list[str]], *, x0: float = 40, y0: float = 90) -> None:
    """在 PyMuPDF 页面上绘制带网格线的真实表格，供 find_tables() 提取。"""
    col_widths = [60, 110, 90, 220]
    row_h = 22
    total_w = sum(col_widths[: len(rows[0])])
    total_h = row_h * len(rows)
    shape = page.new_shape()
    # 横线
    for r in range(len(rows) + 1):
        y = y0 + r * row_h
        shape.draw_line((x0, y), (x0 + total_w, y))
    # 竖线
    cx = x0
    for c in range(len(rows[0]) + 1):
        shape.draw_line((cx, y0), (cx, y0 + total_h))
        if c < len(rows[0]):
            cx += col_widths[c]
    shape.finish(color=(0, 0, 0), width=0.6)
    shape.commit()

    for r_idx, row in enumerate(rows):
        cx = x0
        for c_idx, cell in enumerate(row):
            page.insert_text((cx + 4, y0 + r_idx * row_h + 15), cell, fontsize=9)
            cx += col_widths[c_idx]


def make_synthetic_datasheet(path: Path, *, filler_pages: int = 8) -> Path:
    """动态生成一份含目录页、干扰页、线框引脚表页、机械图尺寸页和布局规则页的模拟手册 PDF。"""
    doc = fitz.open()

    # 第 1 页：封面
    p = doc.new_page()
    p.insert_text((50, 80), "STM32G431CBT6 Datasheet\n32-bit Arm Cortex-M4 MCU\nLQFP-48", fontsize=14)

    # 第 2 页：目录页（含大量关键标题 + 点状引导线，必须被降权不得抢占正文页）
    p = doc.new_page()
    toc_lines = [
        "Table of Contents",
        "1. Pin definitions and pinout ............................. 5",
        "2. Alternate functions .................................... 6",
        "3. Package mechanical data LQFP-48 ........................ 8",
        "4. PCB Layout guidelines & decoupling ..................... 10",
        "5. Differential pair 90 ohm impedance ..................... 11",
        "6. Strapping pins and keep-out zones ...................... 12",
    ]
    p.insert_text((50, 60), "\n".join(toc_lines), fontsize=10)

    # 若干干扰页（模拟 100 页手册中的电气特性/寄存器介绍）
    for i in range(filler_pages):
        p = doc.new_page()
        p.insert_text((50, 60), f"Section {i + 3}: Electrical characteristics and timing diagrams.\n"
                                "Operating temperature -40 to +85 C. Flash memory 128 KB.", fontsize=10)

    # 引脚定义表页（含真实线框表格）
    pin_page_num = len(doc) + 1
    p = doc.new_page()
    p.insert_text((40, 50), "Pin definitions — LQFP-48 Pinout and Alternate functions", fontsize=12)
    _draw_bordered_table(p, [
        ["Pin No.", "Pin Name", "Type", "Alternate functions"],
        ["1", "VBAT", "S", "POWER"],
        ["2", "P2", "I/O", "TIM2-CH1, SPI1-SCK"],
        ["3", "P3", "I/O", "USART1-TX"],
        ["4", "P4", "I/O", "I2C1-SCL"],
        ["5", "VDD", "S", "POWER"],
        ["6", "VSS", "S", "GND"],
    ])

    # 封装机械尺寸页
    pkg_page_num = len(doc) + 1
    p = doc.new_page()
    p.insert_text(
        (40, 50),
        "Package information — LQFP-48 Mechanical data (Dimensions in mm)\n"
        "Recommended land pattern and seating plane.\n"
        "Symbol   MIN    NOM    MAX\n"
        "D        8.40   8.60   8.80\n"
        "D1       6.90   7.00   7.10\n"
        "e        --     0.50   --\n"
        "b        0.17   0.22   0.27\n"
        "L        0.45   0.60   0.75\n",
        fontsize=10,
    )

    # 布局约束规则页
    rule_page_num = len(doc) + 1
    p = doc.new_page()
    p.insert_text(
        (40, 50),
        "PCB Layout guidelines and Power supply scheme\n"
        "- Place 100nF decoupling capacitor within 3.0 mm of VDD pins.\n"
        "- Route USB differential pair at 90 ohm impedance, 0.25mm width, 0.15mm spacing.\n"
        "- VBUS power trace width minimum 0.5mm (default 0.8mm) for 2A.\n"
        "- Keep-out zone around RF antenna: prohibit copper, track, via with 3.0mm clearance.\n"
        "- Strapping pin BOOT0: pull-down 10k resistor to GND.\n",
        fontsize=10,
    )

    doc.save(path)
    doc.close()
    assert pin_page_num < pkg_page_num < rule_page_num
    return path


# ---------------------------------------------------------------- Fake OpenAI SDK


class _FakeCompletions:
    def __init__(self, responses: list[str | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=item))],
            usage=SimpleNamespace(prompt_tokens=120, completion_tokens=80, total_tokens=200),
        )


def _make_mock_client(
    responses: list[str | Exception],
    *,
    model: str = "mock-model-a",
    max_retries: int = 3,
    max_prompt_chars: int = 120_000,
) -> tuple[OpenAICompatibleClient, _FakeCompletions]:
    fake_comp = _FakeCompletions(responses)
    fake_sdk = SimpleNamespace(chat=SimpleNamespace(completions=fake_comp))
    cfg = LLMConfig(api_key="test-not-a-real-key", model=model,
                    max_retries=max_retries, retry_base_delay_s=0.0)
    return OpenAICompatibleClient(cfg, sdk_client=fake_sdk, max_prompt_chars=max_prompt_chars), fake_comp


# ---------------------------------------------------------------- PDF 定位器测试


class TestPdfLocator:
    def test_locates_three_categories_and_discounts_toc(self, tmp_path):
        pdf = make_synthetic_datasheet(tmp_path / "stm32.pdf", filler_pages=8)
        img_dir = tmp_path / "imgs"
        loc = locate_datasheet_pages(pdf, package_hint="LQFP-48", image_dir=img_dir)

        assert loc.total_pages == 13
        # 第 2 页是目录页，绝不能排进正文定位结果首位
        assert 11 in [p.page_number for p in loc.pinout_pages]
        assert 12 in [p.page_number for p in loc.package_pages]
        assert 13 in [p.page_number for p in loc.rule_pages]
        assert loc.pinout_pages[0].page_number != 2
        assert loc.package_pages[0].page_number != 2
        # 表格提取与高分辨率 PNG 渲染生效
        pin_page = next(p for p in loc.pinout_pages if p.page_number == 11)
        assert pin_page.tables, "带框线的引脚表应被 PyMuPDF find_tables() 提取"
        assert 11 in loc.rendered_images and loc.rendered_images[11].is_file()
        assert 12 in loc.rendered_images and loc.rendered_images[12].is_file()
        # 单芯片预算远低于 30,000 input tokens
        assert 0 < loc.estimated_tokens <= 30_000

    def test_enforces_char_budget_on_huge_pdf(self, tmp_path):
        pdf = tmp_path / "huge.pdf"
        doc = fitz.open()
        big_block = ("Pin definitions LQFP-48 alternate functions VDD VSS " * 80) + "\n"
        for i in range(60):
            p = doc.new_page()
            p.insert_text((40, 40), f"Page {i + 1}\n{big_block}", fontsize=8)
        doc.save(pdf)
        doc.close()

        loc = locate_datasheet_pages(pdf, max_total_chars=8_000)
        assert loc.total_pages == 60
        assert loc.total_chars <= 8_500  # 允许每页截断标记少量余量
        assert loc.estimated_tokens <= 3_000
        prompt_text = format_pages_for_prompt(loc.pinout_pages, max_chars=2_000)
        assert len(prompt_text) <= 2_100

    def test_missing_pdf_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            locate_datasheet_pages(tmp_path / "nope.pdf")

    def test_120_page_multi_package_pdf_continuation_and_target_pkg(self, tmp_path):
        """回归测试：120 页多封装手册的 10 页跨页引脚表召回、UFQFPN48 干扰降权与均衡预算。"""
        pdf = tmp_path / "stm32_120p.pdf"
        doc = fitz.open()
        for page_idx in range(1, 121):
            p = doc.new_page()
            if page_idx == 20:
                rows = "\n".join(f"{i} {i} {i} PA{i} I/O" for i in range(1, 6))
                p.insert_text((40, 50), f"Table 12. Pin definitions LQFP48\n{rows}", fontsize=9)
            elif 21 <= page_idx <= 29:
                # 后续 9 页无章节大标题，仅含 (continued) 与引脚行
                base = (page_idx - 20) * 5 + 1
                rows = "\n".join(f"{base + k} {base + k} {base + k} PB{base + k} I/O" for k in range(5))
                p.insert_text((40, 50), f"Table 12. (continued)\n{rows}", fontsize=9)
            elif page_idx == 95:
                # 干扰封装：UFQFPN48 带 exposed thermal pad（基础分高，但不是目标 LQFP-48）
                p.insert_text(
                    (40, 50),
                    "Package information — UFQFPN48 Mechanical data (Dimensions in mm)\n"
                    "Exposed thermal pad and recommended land pattern.\n"
                    "Symbol MIN NOM MAX\nD 6.90 7.00 7.10\n",
                    fontsize=9,
                )
            elif page_idx == 102:
                # 目标封装：LQFP48 无散热盘
                p.insert_text(
                    (40, 50),
                    "Package information — LQFP48 Mechanical data (Dimensions in mm)\n"
                    "Seating plane.\n"
                    "Symbol MIN NOM MAX\nD 8.40 8.60 8.80\nD1 6.90 7.00 7.10\n",
                    fontsize=9,
                )
            else:
                p.insert_text((40, 50), f"Section {page_idx}: Electrical characteristics filler.", fontsize=9)
        doc.save(pdf)
        doc.close()

        loc = locate_datasheet_pages(pdf, package_hint="LQFP-48")
        assert loc.total_pages == 120
        pin_nums = [p.page_number for p in loc.pinout_pages]
        # 全部 10 页跨页引脚表（20..29）均被召回，绝不因 6 页硬截断丢尾页
        assert set(range(20, 30)).issubset(set(pin_nums)), f"跨页引脚表漏页: {pin_nums}"
        # 目标封装 LQFP48（102 页）必须压过带 exposed_pad 的 UFQFPN48（95 页）排第一
        assert loc.package_pages[0].page_number == 102
        # 均衡预算格式器在紧缩预算下仍保留最后一张引脚续表页（PAGE 29）
        prompt = format_pages_for_prompt(loc.pinout_pages, max_chars=2_400)
        assert len(prompt) <= 2_500
        assert "=== PAGE 20 " in prompt and "=== PAGE 29 " in prompt
        assert loc.estimated_tokens <= 25_000

    def test_recalls_vector_only_package_pages_after_anchor(self, tmp_path):
        """回归（优化 3）：GENERIC PACKAGE VIEW 锚点后紧随的纯矢量机械图页（0 文字、>=20 图元）须召回并标标记。"""
        pdf = tmp_path / "vector_pkg.pdf"
        doc = fitz.open()
        # 第 1 页：普通说明
        p1 = doc.new_page()
        p1.insert_text((40, 50), "Overview of charger PMIC.", fontsize=10)
        # 第 2 页：锚点页
        p2 = doc.new_page()
        p2.insert_text((40, 50), "GENERIC PACKAGE VIEW\nWQFN - 0.8 mm max height\n", fontsize=11)
        # 第 3、4 页：纯矢量绘制机械图（0 字符，每页 25 个独立矢量图元）
        for _ in range(2):
            pv = doc.new_page()
            for k in range(25):
                shape = pv.new_shape()
                shape.draw_rect(fitz.Rect(30 + k * 8, 50 + k * 5, 36 + k * 8, 56 + k * 5))
                shape.finish(color=(0, 0, 0), width=0.5)
                shape.commit()
        doc.save(pdf)
        doc.close()

        img_dir = tmp_path / "vec_imgs"
        loc = locate_datasheet_pages(pdf, package_hint="WQFN-24", image_dir=img_dir)
        pkg_nums = [p.page_number for p in loc.package_pages]
        assert 3 in pkg_nums and 4 in pkg_nums, f"矢量机械页漏召回: {pkg_nums}"
        vec_pages = [p for p in loc.package_pages if p.is_vector_or_image_only]
        assert {p.page_number for p in vec_pages} == {3, 4}
        assert loc.summary()["vector_only_package_pages"] == [3, 4]
        assert 3 in loc.rendered_images and 4 in loc.rendered_images

    @pytest.mark.skipif(
        not Path("tmp/datasheets/bq25895.pdf").is_file(),
        reason="需要本机真实 TI bq25895.pdf",
    )
    def test_real_bq25895_recalls_vector_only_pages_62_to_64(self):
        """真实 TI bq25895.pdf：P62-P64 无文字层矢量机械图页须全部召回并标标记。"""
        loc = locate_datasheet_pages(Path("tmp/datasheets/bq25895.pdf"), package_hint="WQFN-24")
        vec_nums = loc.summary()["vector_only_package_pages"]
        assert {62, 63, 64}.issubset(set(vec_nums)), f"bq25895 矢量机械页漏召回: {vec_nums}"
        pkg_nums = [p.page_number for p in loc.package_pages]
        assert {62, 63, 64}.issubset(set(pkg_nums))

    def test_high_vector_package_page_with_prose_detected_as_vector_only(self, tmp_path):
        """阶段一 B 方案：含 800+ 说明文字但无数值表且图元 >=1000 的矢量机械页须标 vector-only。"""
        pdf = tmp_path / "esp32_like_vector.pdf"
        doc = fitz.open()
        p1 = doc.new_page()
        p1.insert_text((40, 50), "Overview of wireless MCU.", fontsize=10)
        p2 = doc.new_page()
        prose = (
            "7 Packaging\n"
            "• For information about tape, reel, and product marking, refer to packaging info.\n"
            "• The pins of the chip are numbered in anti-clockwise order starting from Pin 1.\n"
            "• The recommended land pattern source file (asc) is available for download.\n"
            "• All chip variants have identical land pattern except bigger EPAD in Figure 7-2.\n"
            "Figure 7-1. QFN56 (7x7 mm) Package\n"
        ) + ("Packaging mechanical outline notes without numeric dimensions. " * 8)
        assert 700 <= len(prose) <= 1300
        p2.insert_text((40, 40), prose, fontsize=9)
        for k in range(1050):
            shape = p2.new_shape()
            x = 40 + (k % 50) * 8
            y = 260 + (k // 50) * 8
            shape.draw_rect(fitz.Rect(x, y, x + 5, y + 5))
            shape.finish(color=(0, 0, 0), width=0.4)
            shape.commit()
        doc.save(pdf)
        doc.close()

        loc = locate_datasheet_pages(pdf, package_hint="QFN-56")
        assert 2 in loc.summary()["vector_only_package_pages"]
        p2_obj = next(p for p in loc.package_pages if p.page_number == 2)
        assert p2_obj.is_vector_or_image_only is True

    @pytest.mark.skipif(
        not Path("tmp/datasheets/esp32-s3_datasheet_en.pdf").is_file(),
        reason="需要本机真实 Espressif esp32-s3_datasheet_en.pdf",
    )
    def test_real_esp32s3_p77_detected_as_vector_only(self):
        """真实 ESP32-S3 手册：P77（875 字符 + 37455 矢量图元）须被识别为 vector-only 机械页。"""
        loc = locate_datasheet_pages(
            Path("tmp/datasheets/esp32-s3_datasheet_en.pdf"),
            package_hint="QFN-56",
        )
        vec_nums = loc.summary()["vector_only_package_pages"]
        assert 77 in vec_nums, f"ESP32-S3 P77 未识别为 vector-only: {vec_nums}"
        assert 77 in [p.page_number for p in loc.package_pages]

    @pytest.mark.skipif(
        not Path("tmp/datasheets/stm32g431cb.pdf").is_file(),
        reason="需要本机真实 ST stm32g431cb.pdf",
    )
    def test_real_stm32_p171_numeric_table_not_vector_only(self):
        """真实 STM32G431 手册：P171（纯文本 Table 92 机械表）不得误判为 vector-only。"""
        loc = locate_datasheet_pages(
            Path("tmp/datasheets/stm32g431cb.pdf"),
            package_hint="LQFP-48",
        )
        assert 171 not in loc.summary()["vector_only_package_pages"]

    def test_extract_package_prompt_forbids_false_or_guessing_for_missing_epad(self):
        """阶段一 B 方案：extract_package 提示词 Rule 4/7 明确要求有 EPAD 无尺寸填 true+null，严禁 false 或猜数。"""
        from pinseal.ingest.extract_package import _PACKAGE_SYSTEM_PROMPT

        assert "has_exposed_pad=true" in _PACKAGE_SYSTEM_PROMPT
        assert "epad_x=null" in _PACKAGE_SYSTEM_PROMPT
        assert "epad_y=null" in _PACKAGE_SYSTEM_PROMPT
        assert "NEVER set has_exposed_pad=false" in _PACKAGE_SYSTEM_PROMPT


# ---------------------------------------------------------------- 确定性表格解析测试


class TestDeterministicPinParser:
    def test_extracts_pins_from_bordered_table(self, tmp_path):
        pdf = make_synthetic_datasheet(tmp_path / "stm32.pdf", filler_pages=2)
        loc = locate_datasheet_pages(pdf, package_hint="LQFP-48")
        truth = extract_pins_deterministic(loc.pinout_pages)
        assert truth["1"].name == "VBAT"
        assert truth["2"].name == "P2"
        assert "TIM2-CH1" in truth["2"].alt_functions
        assert truth["5"].name == "VDD"
        assert truth["6"].name == "VSS"

    def test_fallback_text_lines_without_table_borders(self, tmp_path):
        pdf = tmp_path / "plain.pdf"
        doc = fitz.open()
        p = doc.new_page()
        p.insert_text(
            (40, 50),
            "Pin definitions QFN-16\n"
            "1 VBAT Power input\n"
            "2 PA0 GPIO\n"
            "3 PA1 GPIO\n"
            "4 GND Ground\n"
            "EP EPAD_GND Exposed thermal pad\n",
            fontsize=10,
        )
        doc.save(pdf)
        doc.close()

        loc = locate_datasheet_pages(pdf, min_score=1.0)
        truth = extract_pins_deterministic(loc.pinout_pages)
        assert truth["1"].name == "VBAT"
        assert truth["2"].name == "PA0"
        assert truth["4"].name == "GND"
        assert truth["EP"].name == "EPAD_GND"

    def test_multi_package_st_header_column_selection(self, tmp_path):
        """回归测试：ST DS12589 风格多封装并列表头（UFQFPN32 | LQFP48 | LQFP64 | Pin name）精准选列。"""
        from pinseal.ingest.pdf_locator import LocatedPage

        st_table = [
            ["UFQFPN32", "LQFP48", "LQFP64", "Pin name", "Pin type", "Alternate functions"],
            ["1", "1", "1", "VBAT", "S", "POWER"],
            ["-", "2", "2", "PC13", "I/O", "RTC-OUT"],
            ["2", "-", "3", "PC14_ONLY_32_64", "I/O", "OSC32-IN"],
            ["5", "10", "14", "PA0", "I/O", "ADC1-IN1, TIM2-CH1"],
        ]
        page = LocatedPage(page_number=20, score=10.0, text="", tables=[st_table])
        truth = extract_pins_deterministic([page], package_name="LQFP-48")
        assert set(truth.keys()) == {"1", "2", "10"}
        assert truth["1"].name == "VBAT"
        assert truth["2"].name == "PC13"
        assert truth["10"].name == "PA0"
        assert "ADC1-IN1" in truth["10"].alt_functions
        # 带下划线尺寸后缀的标准完整封装名（如 LQFP-48_7x7mm_P0.5mm）同样必须精准归一化命中
        assert extract_pins_deterministic([page], package_name="LQFP-48_7x7mm_P0.5mm") == truth
        # 指定一个表中不存在的封装时返回空表（不误取其他封装列制造全表假冲突）
        assert extract_pins_deterministic([page], package_name="QFN-56") == {}

    def test_multi_package_unmatched_skips_text_fallback(self):
        """P1 回归：页面含未匹配目标封装的多封装表时，禁止回退到首列或纯文本行正则误抓。"""
        from pinseal.ingest.pdf_locator import LocatedPage

        st_table = [
            ["UFQFPN32", "LQFP48", "Pin name", "Pin type"],
            ["1", "1", "VBAT", "S"],
            ["2", "2", "PC13", "I/O"],
        ]
        page = LocatedPage(
            page_number=21,
            score=10.0,
            text="1 1 VBAT S\n2 2 PC13 I/O\n",
            tables=[st_table],
        )
        assert extract_pins_deterministic([page], package_name="QFN-56") == {}

    def test_two_row_merged_header_selects_lqfp48_col3(self):
        """强审②回归：ST 两行合并表头，先查第二行封装子表头选中 LQFP48（第 3 列），再定引脚名/复用列。"""
        from pinseal.ingest.pdf_locator import LocatedPage

        merged_table = [
            ["Pin number", "", "", "", "Pin name", "Pin type", "Alternate functions"],
            ["UFQFPN32", "UFQFPN48", "LQFP48", "LQFP64", "", "", ""],
            ["1", "1", "1", "1", "VBAT", "S", "POWER"],
            ["-", "-", "2", "2", "PC13", "I/O", "RTC_OUT"],
            ["-", "10", "11", "14", "PA1", "I/O", "ADC1_IN2, TIM2_CH2"],
            ["99", "99", "-", "15", "NOT_LQFP48", "I/O", ""],
        ]
        page = LocatedPage(page_number=40, score=10.0, text="", tables=[merged_table])
        truth = extract_pins_deterministic([page], package_name="LQFP-48")
        assert set(truth.keys()) == {"1", "2", "11"}
        assert truth["1"].name == "VBAT"
        assert truth["2"].name == "PC13"
        assert truth["11"].name == "PA1"
        assert "ADC1_IN2" in truth["11"].alt_functions
        # 表中不存在的目标封装必须安全返回空表（不误抓第 0 列）
        assert extract_pins_deterministic([page], package_name="QFN-56") == {}


# ---------------------------------------------------------------- LLM 客户端测试


class TestLLMClient:
    def test_config_from_env_masks_key_and_handles_missing(self, monkeypatch):
        monkeypatch.delenv("PINSEAL_API_KEY", raising=False)
        monkeypatch.delenv("PINSEAL_MODEL", raising=False)
        with pytest.raises(MissingApiKeyError):
            LLMConfig.from_env(prefix="PINSEAL_", required=True)
        assert LLMConfig.from_env(prefix="PINSEAL_CHANNEL_B_", required=False) is None

        monkeypatch.setenv("PINSEAL_API_KEY", "sk-secret-unit-test-token")
        monkeypatch.setenv("PINSEAL_MODEL", "deepseek-chat")
        monkeypatch.setenv("PINSEAL_BASE_URL", "https://api.example.com/v1")
        cfg = LLMConfig.from_env(prefix="PINSEAL_", required=True)
        assert cfg is not None and cfg.model == "deepseek-chat"
        assert "sk-secret-unit-test-token" not in repr(cfg)

    def test_complete_json_schema_fallback_retry_and_metrics(self, tmp_path):
        img = tmp_path / "fig.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        client, calls = _make_mock_client([
            RuntimeError("response_format json_schema is not supported"),
            '```json\n{"ok": true, "pins": 48}\n```',
        ])
        resp = client.complete_json(
            "sys", "user",
            json_schema={"type": "object"},
            image_paths=[img],
            task_label="test",
        )
        assert resp.parsed_json == {"ok": True, "pins": 48}
        assert resp.metrics.attempts == 2
        assert resp.metrics.total_tokens == 200
        assert client.total_tokens == 200
        # 首次尝试 json_schema，二次自动降级 json_object
        assert calls.calls[0]["response_format"]["type"] == "json_schema"
        assert calls.calls[1]["response_format"]["type"] == "json_object"
        # 多模态图片块已 base64 编码
        user_msg = calls.calls[1]["messages"][1]["content"]
        assert isinstance(user_msg, list) and user_msg[1]["type"] == "image_url"

    def test_prompt_over_budget_rejected(self):
        client, _ = _make_mock_client(['{"ok": true}'], max_prompt_chars=50)
        with pytest.raises(ValueError, match="超预算"):
            client.complete_json("sys", "x" * 100)

    def test_complete_model_retries_on_validation_error(self):
        """回归测试：Pydantic ValidationError 纳入 LLM 重试闭环并回传纠错提示。"""
        from pinseal.models import PinTableIR

        chip = make_chip(make_lqfp48())
        # 第 1 次返回非法 PinTableIR（evidence_page=0 违背 ge=1），第 2 次返回合法 JSON
        bad_payload = json.dumps({
            "pin_count_total": 1,
            "pins": [{
                "number": "1", "name": "VBAT", "electrical_type": "POWER_IN",
                "bank": "POWER", "evidence_page": 0,
            }],
        })
        client, calls = _make_mock_client([bad_payload, chip.pin_table.model_dump_json()])
        model, metrics = client.complete_model("sys", "user", PinTableIR, task_label="retry_test")
        assert len(model.pins) == 48
        assert metrics.attempts == 2
        assert len(calls.calls) == 2
        assert "failed schema validation" in calls.calls[1]["messages"][1]["content"]

    def test_bad_request_400_response_format_downgrades_and_remembers(self):
        """回归测试：真实 OpenAI SDK BadRequestError(400) 触发三级平滑降级并记忆能力。"""
        import httpx
        from openai import BadRequestError

        def _make_400(msg: str) -> BadRequestError:
            req = httpx.Request("POST", "https://relay.example.invalid/v1/chat/completions")
            resp = httpx.Response(400, request=req, json={"error": {"message": msg}})
            return BadRequestError(msg, response=resp, body={"error": {"message": msg}})

        client, calls = _make_mock_client(
            [
                _make_400("response_format type json_schema is unavailable for this model on Chat Completions"),
                _make_400("response_format json_object is not supported"),
                '{"ok": true, "mode": "plain_json"}',
                '{"ok": true, "second_call": true}',
            ],
            max_retries=2,
        )
        r1 = client.complete_json("sys", "user", json_schema={"type": "object"}, task_label="t1")
        assert r1.parsed_json == {"ok": True, "mode": "plain_json"}
        assert r1.metrics.attempts == 3
        assert calls.calls[0]["response_format"]["type"] == "json_schema"
        assert calls.calls[1]["response_format"]["type"] == "json_object"
        assert "response_format" not in calls.calls[2]

        # 同一客户端第二次调用直接沿用已降级的 none 模式，不再白打 400
        r2 = client.complete_json("sys", "user2", json_schema={"type": "object"}, task_label="t2")
        assert r2.parsed_json == {"ok": True, "second_call": True}
        assert r2.metrics.attempts == 1
        assert "response_format" not in calls.calls[3]

    def test_unrelated_400_still_fails_immediately_and_redacts_relay_domain(self, monkeypatch):
        """无关 400（如 invalid model）绝不重试，且自动脱敏环境变量中的中转站域名与根域。"""
        import httpx
        from openai import BadRequestError

        monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.private-relay-demo.example/v1")
        req = httpx.Request("POST", "https://api.private-relay-demo.example/v1/chat/completions")
        msg = "Error 524 zone private-relay-demo.example model not found"
        err = BadRequestError(msg, response=httpx.Response(400, request=req), body={"error": {"message": msg}})

        client, calls = _make_mock_client([err, '{"ok": true}'], max_retries=3)
        with pytest.raises(RuntimeError) as exc_info:
            client.complete_json("sys", "user", json_schema={"type": "object"})
        assert len(calls.calls) == 1
        assert "private-relay-demo.example" not in str(exc_info.value)
        assert "[REDACTED_RELAY_DOMAIN]" in str(exc_info.value)


# ---------------------------------------------------------------- 异构双通道提取测试


class TestDualChannelExtractors:
    def test_channel_b_modes_and_independence(self, tmp_path):
        pdf = make_synthetic_datasheet(tmp_path / "stm32.pdf", filler_pages=2)
        loc = locate_datasheet_pages(pdf, package_hint="LQFP-48", image_dir=tmp_path / "imgs")
        chip = make_chip(make_lqfp48())
        pin_json = chip.pin_table.model_dump_json()

        # 1. 默认 deterministic_table 模式（零额外 LLM 调用）
        client_a, comp_a = _make_mock_client([pin_json])
        res_det = extract_pins_dual_channel(
            loc.pinout_pages, client_a, chip_name="STM32G431CBT6", package_name="LQFP-48",
        )
        assert res_det.channel_b_mode == "deterministic_table"
        assert res_det.truth_table is not None and res_det.truth_table["1"].name == "VBAT"
        assert len(comp_a.calls) == 1
        # 四审 #7：覆盖率显式落 PinExtractionResult（det 表 6 脚 ∩ 通道 A 48 脚）
        assert res_det.channel_b_total_pins == 48
        assert res_det.channel_b_verified_pins == 6
        assert res_det.channel_b_coverage == 6 / 48

        # 2. ground_truth 模式（优先于其他通道 B）
        truth_file = write_truth_json(tmp_path / "truth.json", {"1": "VBAT", "2": "P2"})
        client_a2, _ = _make_mock_client([pin_json])
        res_gt = extract_pins_dual_channel(
            loc.pinout_pages, client_a2, chip_name="STM32G431CBT6", package_name="LQFP-48",
            truth_path=truth_file,
        )
        assert res_gt.channel_b_mode == "ground_truth"
        assert res_gt.truth_table is not None and set(res_gt.truth_table) == {"1", "2"}

        # 3. cross_model 模式：通道 B 严禁收到通道 A 的输出（防自证幻觉）
        client_a3, _ = _make_mock_client([pin_json], model="vendor-a")
        client_b, comp_b = _make_mock_client([pin_json], model="vendor-b")
        res_cm = extract_pins_dual_channel(
            loc.pinout_pages, client_a3, chip_name="STM32G431CBT6", package_name="LQFP-48",
            channel_b_client=client_b,
        )
        assert res_cm.channel_b_mode == "cross_model"
        assert len(res_cm.metrics) == 2
        assert res_cm.channel_b_total_pins == 48
        assert res_cm.channel_b_verified_pins == 48
        assert res_cm.channel_b_coverage == 1.0
        # 通道 B prompt 只含 datasheet 页文本，绝不包含通道 A 独有的 JSON 字段值如 "pin_count_total": 48
        b_user_prompt = comp_b.calls[0]["messages"][1]["content"]
        assert '"pin_count_total": 48' not in b_user_prompt

        # 4. vlm_coarse 模式：仅核对总脚数与电源/地脚，不比对普通 IO 拼写防误杀
        client_a4, _ = _make_mock_client([pin_json], model="vendor-a")
        vlm_payload = json.dumps({
            "total_pin_count": 48,
            "pins_per_side": [12, 12, 12, 12],
            "pin1_corner": "top-left",
            "power_gnd_pins": {"1": "VBAT"},
        })
        client_vlm, comp_vlm = _make_mock_client([vlm_payload], model="vlm-b")
        res_vlm = extract_pins_dual_channel(
            loc.pinout_pages, client_a4, chip_name="STM32G431CBT6", package_name="LQFP-48",
            vlm_client=client_vlm,
        )
        assert res_vlm.channel_b_mode == "vlm_coarse"
        assert res_vlm.vlm_coarse is not None and res_vlm.vlm_coarse.total_pin_count == 48
        assert res_vlm.truth_table is not None and list(res_vlm.truth_table.keys()) == ["1"]
        assert isinstance(comp_vlm.calls[0]["messages"][1]["content"], list)

    def test_channel_b_zero_coverage_renames_single_channel_unverified(self, tmp_path):
        """四审 #7：确定性解析零产出（truth=None）→ 模式改名 single_channel_unverified。"""
        pdf = make_synthetic_datasheet(tmp_path / "stm32.pdf", filler_pages=2)
        loc = locate_datasheet_pages(pdf, package_hint="LQFP-48")
        chip = make_chip(make_lqfp48())
        pin_json = chip.pin_table.model_dump_json()
        client_a, _ = _make_mock_client([pin_json])
        # 传无引脚表内容的机械尺寸页 → extract_pins_deterministic 返回 None
        res = extract_pins_dual_channel(
            loc.package_pages, client_a, chip_name="STM32G431CBT6", package_name="LQFP-48",
        )
        assert res.channel_b_mode == "single_channel_unverified"
        assert res.truth_table is None
        assert res.channel_b_total_pins == 48
        assert res.channel_b_verified_pins == 0
        assert res.channel_b_coverage == 0.0

    def test_extract_package_rules_and_full_pdf_ingest(self, tmp_path):
        pdf = make_synthetic_datasheet(tmp_path / "esp32.pdf", filler_pages=2)
        chip = make_chip(make_qfn56())
        chip = chip.model_copy(update={"rules": make_rules(thermal_via_rule=make_thermal_rule())})

        # 空规则页时应直接返回空规则且 0 LLM 调用
        client_empty, comp_empty = _make_mock_client([])
        empty_rules, m_none = extract_design_rules([], client_empty, chip_name="X", package_name="QFN")
        assert empty_rules.diff_pair_rules == [] and m_none is None and len(comp_empty.calls) == 0

        # 端到端 extract_chip_spec_from_pdf（3 次 LLM 调用：pins + package + rules）
        client, _ = _make_mock_client([
            chip.pin_table.model_dump_json(),
            chip.package.model_dump_json(),
            chip.rules.model_dump_json(),
        ])
        ingest = extract_chip_spec_from_pdf(
            pdf, client, chip_name="ESP32-S3", package_name="QFN-56", density_level="B",
        )
        assert ingest.chip.part_number == "ESP32-S3"
        assert ingest.chip.package.family == "QFN"
        assert len(ingest.chip.rules.diff_pair_rules) == 1
        assert ingest.channel_b_mode == "deterministic_table"
        # 四审 #7：覆盖率同步进 IngestResult 与 metrics_summary（QFN-56 + EPAD 共 57 脚）
        assert ingest.channel_b_total_pins == 57
        assert ingest.channel_b_coverage is not None and ingest.channel_b_coverage < 1.0
        summary = ingest.metrics_summary()
        assert summary["llm_calls"] == 3 and summary["total_tokens"] == 600
        assert summary["channel_b_total_pins"] == 57
        assert summary["channel_b_degraded"] is True

        # 单测 extract_package_dims 密度等级覆盖
        client_pkg, _ = _make_mock_client([chip.package.model_dump_json()])
        pkg_c, _ = extract_package_dims(
            ingest.located.package_pages, client_pkg,
            chip_name="ESP32-S3", package_name="QFN-56", density_level="C",
        )
        assert pkg_c.density_level == "C"
