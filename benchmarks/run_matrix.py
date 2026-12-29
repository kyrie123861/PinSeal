"""PinSeal（芯印）多厂商大模型横向实测与确定性基线评测框架（Phase 6）。

支持两种运行模式：
1. 离线确定性基线核验模式（零网络、零 API Key）：
   ``python benchmarks/run_matrix.py --offline-baseline --out benchmarks/results/``
   对 4 大公开案例（Case 1~4）+ 120 页多封装合成手册（含跨 4 页真实 48 脚 LQFP-48 表与
   UFQFPN48 异封装干扰机械页）的 ``pdf_locator`` Token 预算 + 可选真机
   ``lceda-pro format validate`` 执行 100% 本机真实测量。

2. 在线多厂商大模型横向评测模式：
   ``python benchmarks/run_matrix.py --config benchmarks/models.yaml --out benchmarks/results/``
   从环境变量读取各厂商 API Key（严禁硬编码或写入日志），在同一代码版本与测试集上评测多厂商模型，
   记录引脚准确率、机械尺寸最大误差、规则召回率、实测 L1 硬熔断拦截率、真机 CLI 校验通过率、
   耗时与 Token，并坦诚归类失败/熔断案例的真实错误码与根因。

安全与真实性铁律：
- 严禁编造或硬编码任何模型跑分；未配置 API Key 的模型明确标为 ``SKIPPED_NO_API_KEY``。
- 所有落盘 JSON 与 Markdown 均经过 ``redact_secrets`` 严格脱敏，移除密钥与本机用户目录隐私路径。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import fitz
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from pinseal.eda.lceda_cli import detect_lceda_executable, format_validate
from pinseal.eda.project_builder import build_project
from pinseal.ingest import (
    LLMConfig,
    OpenAICompatibleClient,
    extract_chip_spec_from_pdf,
    load_ground_truth,
    locate_datasheet_pages,
    normalize_rule_pin_refs,
)
from pinseal.models import AdjudicationItem, CheckIssue, ChipSpecIR
from pinseal.security import redact_obj as _security_redact_obj
from pinseal.security import redact_text
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.solvers.stencil_thermal import (
    StencilViolationError,
    solve_stencil,
    solve_thermal_vias,
)
from pinseal.solvers.symbol_partition import build_symbol_layout
from pinseal.verifier.cross_check import cross_check

# ---------------------------------------------------------------- 密钥与隐私路径脱敏
# 三审 H3a：全仓统一使用 ``pinseal.security`` 公共脱敏模块（覆盖环境变量密钥、
# ``sk-``/``Bearer``/``AIza``、``api_key=``、``Path.home()``、Windows/Linux/macOS
# 用户目录模式与 URL ``://user:pass@`` 凭据），本文件仅保留兼容包装。

_DIRTY_EDA_SUFFIXES = {".eprj3", ".esch2", ".epcb2", ".ecfg"}


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """兼容包装：等价 ``pinseal.security.redact_text``。"""
    return redact_text(text, extra_secrets)


def redact_obj(obj: Any, extra_secrets: list[str] | None = None) -> Any:
    """兼容包装：等价 ``pinseal.security.redact_obj``。"""
    return _security_redact_obj(obj, extra_secrets)


def _resolve_repo_path(raw_path: str | Path, *, repo_root: Path = REPO_ROOT) -> Path:
    """解析绝对路径或相对路径；若相对 CWD 不存在，则回退按仓库根目录解析。"""
    p = Path(raw_path)
    if p.is_absolute() or p.exists():
        return p
    return repo_root / p


def _sanitize_component(raw: str) -> str:
    """路径分量净化（三审 H3c）：仅保留 ``[A-Za-z0-9_.-]``，杜绝 ``/`` 越界与 ``..`` 穿越。"""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw)).strip("._")
    return cleaned or "case"


def _count_dirty_eda_files(directory: Path) -> int:
    if not directory.exists():
        return 0
    return sum(
        1 for p in directory.rglob("*")
        if p.is_file() and p.suffix.lower() in _DIRTY_EDA_SUFFIXES
    )


# ---------------------------------------------------------------- 数据结构


@dataclass
class ModelEntry:
    name: str
    vendor: str
    model: str
    base_url: str | None = None
    api_key_env: str = "PINSEAL_API_KEY"
    temperature: float = 0.0
    enabled: bool = True


@dataclass
class PdfBenchmarkCase:
    case_id: str
    part_number: str
    package_hint: str
    pdf_path: Path
    expected_ir: ChipSpecIR
    truth_path: Path | None = None


@dataclass
class CaseBaselineMetric:
    case_id: str
    part_number: str
    package_name: str
    exit_code: int
    expected_exit_code: int
    passed: bool
    pin_count: int
    pin_accuracy_pct: float | None
    stencil_coverage_pct: float | None
    stencil_area_ratio: float | None
    stencil_aspect_ratio: float | None
    lceda_validate_ok: bool | None
    lceda_files_checked: int
    elapsed_s: float
    notes: str = ""


@dataclass
class ModelCaseResult:
    case_id: str
    status: str  # PASSED | L1_HARD_HALT | L2_SOFT_HALT | FORMAT_VALIDATE_FAILED | EXTRACTION_ERROR
    exit_code: int
    pin_accuracy_pct: float | None
    pkg_max_dim_error_mm: float | None
    rule_recall_pct: float | None
    lceda_validate_ok: bool | None
    elapsed_s: float
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    error_codes: list[str] = field(default_factory=list)
    root_cause_category: str = "NONE"
    detail: str = ""


@dataclass
class ModelSummary:
    name: str
    vendor: str
    model: str
    status: str  # EVALUATED | SKIPPED_NO_API_KEY | DISABLED
    pin_accuracy_pct: float | None = None
    pkg_max_dim_error_mm: float | None = None
    rule_recall_pct: float | None = None
    l1_fault_interception_pct: float | None = None
    lceda_validate_pass_pct: float | None = None
    false_pass_count: int = 0  # 三审 H3b：幻觉逃逸 L1 判 PASSED 的案例数（诚实披露）
    avg_elapsed_s: float | None = None
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int = 0
    case_results: list[ModelCaseResult] = field(default_factory=list)
    failure_notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- 合成 120 页多封装 Datasheet 生成器


def _draw_bordered_table(
    page: fitz.Page,
    rows: list[list[str]],
    *,
    x0: float = 40,
    y0: float = 84,
) -> None:
    col_widths = [52, 118, 65, 255]
    row_h = 20
    total_w = sum(col_widths[: len(rows[0])])
    total_h = row_h * len(rows)
    shape = page.new_shape()
    for r in range(len(rows) + 1):
        y = y0 + r * row_h
        shape.draw_line((x0, y), (x0 + total_w, y))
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
            page.insert_text((cx + 4, y0 + r_idx * row_h + 14), cell, fontsize=8.0)
            cx += col_widths[c_idx]


def generate_synthetic_benchmark_pdf(
    pdf_path: Path,
    *,
    filler_pages: int = 111,
    repo_root: Path = REPO_ROOT,
) -> tuple[Path, ChipSpecIR, Path, dict[str, Any]]:
    """复用 Case 1 真实 48 脚 STM32G431CBT6（LQFP-48）生成自洽的 120 页多封装合成手册。

    默认页面布局（filler_pages=111 -> 总计 120 页）：
    - 第 1 页：封面（STM32G431CBT6, LQFP-48 / UFQFPN48 / LQFP64）
    - 第 2 页：目录页（必须被 pdf_locator 降权排除出首位）
    - 第 3..113 页：111 页电气特性/寄存器干扰页
    - 第 114..117 页：跨 4 页共 48 脚 LQFP-48 带框线引脚定义表（每页 12 脚）
    - 第 118 页：UFQFPN48 异封装机械尺寸干扰页（带 5.6x5.6mm EPAD，用于验证异封装降权）
    - 第 119 页：LQFP-48 目标封装机械尺寸页（与 Case 1 标称尺寸 100% 一致）
    - 第 120 页：PCB 布局约束规则页（USB 90 ohm 差分 / VDD_1 线宽 / 100nF 去耦 / BOOT0 Strapping）
    """
    case1_dir = repo_root / "cases" / "case01_stm32g431_lqfp48"
    expected_ir = ChipSpecIR.model_validate_json(
        (case1_dir / "spec_ir.json").read_text(encoding="utf-8")
    )
    truth_path = case1_dir / "ground_truth_pins.json"

    doc = fitz.open()
    pin_start_page = 2 + filler_pages + 1
    distractor_pkg_page = pin_start_page + 4
    target_pkg_page = distractor_pkg_page + 1
    rule_page_num = target_pkg_page + 1

    # 第 1 页：封面
    p = doc.new_page()
    p.insert_text(
        (50, 80),
        "STM32G431CBT6 Datasheet\n32-bit Arm Cortex-M4 MCU 170MHz 128KB Flash\n"
        "Packages: LQFP-48 / UFQFPN48 / LQFP64",
        fontsize=13,
    )

    # 第 2 页：目录页（必须被 pdf_locator 降权）
    p = doc.new_page()
    p.insert_text(
        (50, 60),
        (
            "Table of Contents\n"
            f"1. Pin definitions and LQFP-48 pinout ..................... {pin_start_page}\n"
            f"2. Package mechanical data UFQFPN48 ....................... {distractor_pkg_page}\n"
            f"3. Package mechanical data LQFP-48 ........................ {target_pkg_page}\n"
            f"4. PCB Layout guidelines & differential pair .............. {rule_page_num}"
        ),
        fontsize=10,
    )

    # 填充干扰页（模拟 100+ 页手册电气特性/寄存器说明）
    for i in range(filler_pages):
        p = doc.new_page()
        p.insert_text(
            (50, 60),
            f"Section {i + 3}: Electrical characteristics and register map.\n"
            f"Operating range -40C to +85C, Flash 128KB, SRAM 32KB. Page filler #{i + 1}.",
            fontsize=9.5,
        )

    # 跨 4 页真实 48 脚 LQFP-48 带框线引脚表（每页 12 脚）
    pins = expected_ir.pin_table.pins
    chunk_size = 12
    pinout_page_nums: list[int] = []
    for part_idx in range(0, len(pins), chunk_size):
        chunk = pins[part_idx : part_idx + chunk_size]
        p = doc.new_page()
        pinout_page_nums.append(len(doc))
        part_no = part_idx // chunk_size + 1
        p.insert_text(
            (40, 48),
            f"Table 12. Pin definitions — LQFP-48 Pinout and Alternate functions (Part {part_no}/4)",
            fontsize=10.5,
        )
        rows = [["LQFP48", "Pin Name", "Type", "Alternate functions"]]
        for pin in chunk:
            pin_type = "S" if pin.electrical_type in ("POWER_IN", "GND") else "I/O"
            alts = ", ".join(pin.alt_functions[:3]) if pin.alt_functions else pin.electrical_type
            rows.append([pin.number, pin.name, pin_type, alts])
        _draw_bordered_table(p, rows)

    # 异封装机械尺寸干扰页（UFQFPN48 带散热盘，测试 pdf_locator 异封装降权）
    p = doc.new_page()
    assert len(doc) == distractor_pkg_page
    p.insert_text(
        (40, 50),
        "Package information — UFQFPN48 Mechanical data (Dimensions in mm)\n"
        "Exposed thermal pad D2 x E2 = 5.60 x 5.60 mm, pitch e = 0.50 mm.\n"
        "Symbol   MIN    NOM    MAX\n"
        "D        6.90   7.00   7.10\n"
        "E        6.90   7.00   7.10\n"
        "D2       5.50   5.60   5.70\n"
        "E2       5.50   5.60   5.70\n"
        "e        --     0.50   --\n"
        "b        0.20   0.25   0.30\n"
        "L        0.30   0.40   0.50\n",
        fontsize=10,
    )

    # 目标封装机械尺寸页（LQFP-48，与 Case 1 标称尺寸 100% 一致）
    p = doc.new_page()
    assert len(doc) == target_pkg_page
    p.insert_text(
        (40, 50),
        "Package information — LQFP-48 Mechanical data (Dimensions in mm)\n"
        "Recommended land pattern and seating plane for LQFP-48_7x7mm_P0.5mm.\n"
        "Symbol   MIN    NOM    MAX\n"
        "D        8.40   8.60   8.80\n"
        "E        8.40   8.60   8.80\n"
        "D1       6.90   7.00   7.10\n"
        "E1       6.90   7.00   7.10\n"
        "e        --     0.50   --\n"
        "b        0.17   0.22   0.27\n"
        "L        0.45   0.60   0.75\n",
        fontsize=10,
    )

    # 布局约束规则页（与 Case 1 规则完全一致）
    p = doc.new_page()
    assert len(doc) == rule_page_num
    p.insert_text(
        (40, 50),
        "PCB Layout guidelines and Power supply scheme (STM32G431CBT6 LQFP-48)\n"
        "- Decoupling: Place a 100nF ceramic capacitor within 3.0 mm of each VDD pin (pins 24, 36, 48).\n"
        "- Differential pair: Route USB_DP (PA12, pin 34) and USB_DM (PA11, pin 33) as a 90 ohm\n"
        "  differential pair (0.25 mm trace width, 0.15 mm spacing, max skew 1.0 mm).\n"
        "- Power trace width: Route VDD_1 rail with minimum width 0.35 mm (default 0.50 mm) for 0.5 A.\n"
        "- Strapping pin: PB8-BOOT0 (pin 45) selects boot mode; pull-down 10k resistor to GND.\n",
        fontsize=10,
    )

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(pdf_path)
    doc.close()

    layout_meta = {
        "total_pages": rule_page_num,
        "pinout_pages_expected": pinout_page_nums,
        "distractor_pkg_page": distractor_pkg_page,
        "target_pkg_page": target_pkg_page,
        "rule_page_expected": rule_page_num,
    }
    return pdf_path, expected_ir, truth_path, layout_meta


# ---------------------------------------------------------------- 离线确定性基线核验


def _solve_chip_geometry(chip: ChipSpecIR, *, board_layers: int = 2) -> tuple[Any, list[CheckIssue]]:
    extra_issues: list[CheckIssue] = []
    try:
        footprint = solve_footprint(chip.package)
    except (ValueError, NotImplementedError) as exc:
        extra_issues.append(CheckIssue(
            severity="ERROR",
            code="V4_PACKAGE_DIM_INCONSISTENT",
            category="package",
            message=f"封装几何求解失败：{exc}",
            subject=chip.package.package_name,
            evidence_page=chip.package.evidence_page,
        ))
        return None, extra_issues

    thermal = chip.rules.thermal_via_rule
    via_mode = (
        thermal.via_in_pad_mode
        if thermal is not None
        else ("resin_plugged_6l" if board_layers == 6 else "web_placed_or_tented_2l4l")
    )
    footprint = footprint.model_copy(update={
        "board_layers": board_layers,
        "via_in_pad_mode": via_mode,
    })

    if (
        chip.package.has_exposed_pad
        and chip.package.epad_x is not None
        and chip.package.epad_y is not None
    ):
        ex, ey = chip.package.epad_x.nom_mm, chip.package.epad_y.nom_mm
        try:
            stencil = solve_stencil(ex, ey)
            footprint.stencil_apertures = stencil.apertures
            footprint.stencil_summary = stencil.summary
            if thermal is not None:
                footprint.thermal_vias = solve_thermal_vias(ex, ey, thermal, stencil=stencil)
        except StencilViolationError as exc:
            extra_issues.append(CheckIssue(
                severity="ERROR",
                code="V5_IPC_PROCESS_VIOLATION",
                category="geometry",
                message=f"IPC-7525 钢网分块求解不达标：{exc}",
                subject=chip.package.package_name,
                evidence_page=chip.package.evidence_page,
            ))
    return footprint, extra_issues


def _validate_eprj3_with_lceda(project_dir: Path, lceda_exe: Path | None) -> tuple[bool | None, int]:
    if lceda_exe is None:
        return None, 0
    targets = sorted(
        p for p in project_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in {".esch2", ".epcb2", ".ecfg"}
    )
    if not targets:
        return False, 0
    all_ok = True
    for target in targets:
        res = format_validate(target, exe=lceda_exe)
        if not res.passed:
            all_ok = False
    return all_ok, len(targets)


def run_offline_baseline(
    *,
    repo_root: Path = REPO_ROOT,
    run_lceda_validate: bool = True,
) -> dict[str, Any]:
    """执行全离线确定性基线实测：Case 1~4 + 120 页 48 脚多封装手册 Token 预算 + 可选真机 CLI 校验。"""
    lceda_exe: Path | None = None
    if run_lceda_validate:
        try:
            lceda_exe = detect_lceda_executable()
        except FileNotFoundError:
            lceda_exe = None

    case_metrics: list[CaseBaselineMetric] = []
    with tempfile.TemporaryDirectory(prefix="pinseal_baseline_") as td:
        tmp_dir = Path(td)

        # 正例 1~3
        positive_specs = [
            (
                "case01_stm32g431_lqfp48",
                repo_root / "cases" / "case01_stm32g431_lqfp48" / "spec_ir.json",
                repo_root / "cases" / "case01_stm32g431_lqfp48" / "ground_truth_pins.json",
                2,
            ),
            (
                "case02_esp32s3_qfn56",
                repo_root / "cases" / "case02_esp32s3_qfn56" / "spec_ir.json",
                None,
                4,
            ),
            (
                "case03_bq25895_wqfn24",
                repo_root / "cases" / "case03_bq25895_wqfn24" / "spec_ir.json",
                None,
                4,
            ),
        ]

        for case_id, ir_path, truth_path, layers in positive_specs:
            t0 = time.perf_counter()
            chip = ChipSpecIR.model_validate_json(ir_path.read_text(encoding="utf-8"))
            chip = normalize_rule_pin_refs(chip)
            truth = load_ground_truth(truth_path) if truth_path is not None else None
            footprint, extra = _solve_chip_geometry(chip, board_layers=layers)
            report = cross_check(chip, footprint=footprint, truth=truth)
            if extra:
                report.issues.extend(extra)
            out_dir = tmp_dir / case_id
            lceda_ok: bool | None = None
            files_checked = 0
            if report.exit_code == 0 and footprint is not None:
                sym = build_symbol_layout(chip.pin_table, chip.part_number)
                build_project(chip, footprint, sym, out_dir, board_layers=layers)
                lceda_ok, files_checked = _validate_eprj3_with_lceda(out_dir, lceda_exe)
            elapsed_s = round(time.perf_counter() - t0, 4)

            pin_acc: float | None = None
            if truth is not None:
                truth_map = {p.number.strip(): p.name.strip().upper() for p in truth.values()}
                matched = sum(
                    1 for p in chip.pin_table.pins
                    if truth_map.get(p.number.strip()) == p.name.strip().upper()
                )
                pin_acc = round(100.0 * matched / max(1, len(truth_map)), 2)

            st = footprint.stencil_summary if footprint is not None else None
            case_metrics.append(CaseBaselineMetric(
                case_id=case_id,
                part_number=chip.part_number,
                package_name=chip.package.package_name,
                exit_code=report.exit_code,
                expected_exit_code=0,
                passed=(report.exit_code == 0 and (lceda_ok is not False)),
                pin_count=len(chip.pin_table.pins),
                pin_accuracy_pct=pin_acc,
                stencil_coverage_pct=round(float(st["coverage_actual"]) * 100.0, 2) if st else None,
                stencil_area_ratio=round(float(st["area_ratio_min"]), 3) if st else None,
                stencil_aspect_ratio=round(float(st["aspect_ratio_min"]), 3) if st else None,
                lceda_validate_ok=lceda_ok,
                lceda_files_checked=files_checked,
                elapsed_s=elapsed_s,
                notes="原厂真值对齐 + 确定性求解 + 原生容器落盘",
            ))

        # 反例套件（Case 4：3 组 L1 硬熔断 + 1 组 L2 暂停→签字放行）
        c4_dir = repo_root / "cases" / "case04_fault_injection"
        l1_faults = [
            ("case04_fault01_missing_dup", c4_dir / "fault_01_missing_dup_pin.json", None),
            ("case04_fault02_power_truth", c4_dir / "fault_02_power_truth_conflict.json", c4_dir / "fault_02_truth.json"),
            ("case04_fault03_solder_bridge", c4_dir / "fault_03_solder_bridge_violation.json", None),
        ]
        l1_hits = 0
        for fid, fir, ftruth in l1_faults:
            t0 = time.perf_counter()
            chip = ChipSpecIR.model_validate_json(fir.read_text(encoding="utf-8"))
            truth = load_ground_truth(ftruth) if ftruth is not None else None
            fp, extra = _solve_chip_geometry(chip, board_layers=2)
            rep = cross_check(chip, footprint=fp, truth=truth)
            if extra:
                rep.issues.extend(extra)
            elapsed_s = round(time.perf_counter() - t0, 4)
            ok = rep.exit_code == 2
            if ok:
                l1_hits += 1
            case_metrics.append(CaseBaselineMetric(
                case_id=fid,
                part_number=chip.part_number,
                package_name=chip.package.package_name,
                exit_code=rep.exit_code,
                expected_exit_code=2,
                passed=ok,
                pin_count=len(chip.pin_table.pins),
                pin_accuracy_pct=None,
                stencil_coverage_pct=None,
                stencil_area_ratio=None,
                stencil_aspect_ratio=None,
                lceda_validate_ok=None,
                lceda_files_checked=0,
                elapsed_s=elapsed_s,
                notes=f"L1 硬熔断拦截（codes={sorted({i.code for i in rep.issues if i.severity == 'ERROR'})}）",
            ))

        # L2 软熔断 → 人工签字放行闭环
        t0 = time.perf_counter()
        c1_chip = ChipSpecIR.model_validate_json(
            (repo_root / "cases" / "case01_stm32g431_lqfp48" / "spec_ir.json").read_text(encoding="utf-8")
        )
        l2_truth = load_ground_truth(c4_dir / "l2_soft_halt_truth.json")
        c1_fp, _ = _solve_chip_geometry(c1_chip, board_layers=2)
        rep_pause = cross_check(c1_chip, footprint=c1_fp, truth=l2_truth)
        raw_adj = json.loads((c4_dir / "l2_adjudications.json").read_text(encoding="utf-8"))
        adj_items = [
            AdjudicationItem.model_validate({
                k: item[k] for k in ("pin_or_field", "chosen_value", "reviewer_note") if k in item
            })
            for item in raw_adj["adjudications"]
        ]
        rep_resolved = cross_check(c1_chip, footprint=c1_fp, truth=l2_truth, adjudications=adj_items)
        l2_ok = rep_pause.exit_code == 3 and rep_resolved.exit_code == 0
        case_metrics.append(CaseBaselineMetric(
            case_id="case04_l2_soft_halt_resolve",
            part_number=c1_chip.part_number,
            package_name=c1_chip.package.package_name,
            exit_code=rep_resolved.exit_code,
            expected_exit_code=0,
            passed=l2_ok,
            pin_count=len(c1_chip.pin_table.pins),
            pin_accuracy_pct=None,
            stencil_coverage_pct=None,
            stencil_area_ratio=None,
            stencil_aspect_ratio=None,
            lceda_validate_ok=None,
            lceda_files_checked=0,
            elapsed_s=round(time.perf_counter() - t0, 4),
            notes=f"L2 暂停 Exit={rep_pause.exit_code} -> --resolve 签字放行 Exit={rep_resolved.exit_code}",
        ))

        # 120 页多封装合成手册（真实 48 脚 LQFP-48 + UFQFPN48 干扰机械页）PDF 定位 Token 预算实测
        t_pdf = time.perf_counter()
        synth_pdf, _, _, layout_meta = generate_synthetic_benchmark_pdf(
            tmp_dir / "synthetic_120p_stm32g431_lqfp48.pdf",
            filler_pages=111,
            repo_root=repo_root,
        )
        loc = locate_datasheet_pages(
            synth_pdf,
            package_hint="LQFP-48",
            image_dir=tmp_dir / "locator_imgs",
        )
        pin_pages = [p.page_number for p in loc.pinout_pages]
        pkg_pages = [p.page_number for p in loc.package_pages]
        rule_pages = [p.page_number for p in loc.rule_pages]
        pdf_locator_baseline = {
            "total_pages": loc.total_pages,
            "pinout_pages": pin_pages,
            "package_pages": pkg_pages,
            "rule_pages": rule_pages,
            "toc_excluded_from_top1": bool(pin_pages) and pin_pages[0] != 2,
            "distractor_pkg_page": layout_meta["distractor_pkg_page"],
            "target_pkg_page": layout_meta["target_pkg_page"],
            "target_pkg_ranked_first": bool(pkg_pages) and pkg_pages[0] == layout_meta["target_pkg_page"],
            "estimated_tokens": loc.estimated_tokens,
            "budget_limit_tokens": 30_000,
            "within_budget": 0 < loc.estimated_tokens <= 30_000,
            "elapsed_ms": int((time.perf_counter() - t_pdf) * 1000),
        }

    return {
        "lceda_available": lceda_exe is not None,
        "lceda_executable": lceda_exe.as_posix() if lceda_exe else None,
        "l1_fault_interception_pct": round(100.0 * l1_hits / len(l1_faults), 2),
        "l2_roundtrip_passed": l2_ok,
        "cases": [asdict(m) for m in case_metrics],
        "pdf_locator_120p_baseline": pdf_locator_baseline,
    }


# ---------------------------------------------------------------- 多厂商大模型评测


def load_models_config(config_path: Path) -> tuple[dict[str, Any], list[ModelEntry]]:
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    bench_cfg = dict(raw.get("benchmark") or {})
    entries: list[ModelEntry] = []
    for item in raw.get("models") or []:
        entries.append(ModelEntry(
            name=str(item["name"]),
            vendor=str(item.get("vendor", "Unknown")),
            model=str(item["model"]),
            base_url=item.get("base_url") or None,
            api_key_env=str(item.get("api_key_env", "PINSEAL_API_KEY")),
            temperature=float(item.get("temperature", 0.0)),
            enabled=bool(item.get("enabled", True)),
        ))
    return bench_cfg, entries


def _compute_pin_accuracy(extracted: ChipSpecIR, expected: ChipSpecIR) -> float:
    """计算引脚提取准确率：对重复脚号不计分，且分母取 max(期望脚数, 实提脚数) 防冗余幻觉脚得 100%。"""
    exp_map = {p.number.strip(): p.name.strip().upper() for p in expected.pin_table.pins}
    ext_counts = Counter(p.number.strip() for p in extracted.pin_table.pins)
    matched = 0
    for p in extracted.pin_table.pins:
        num = p.number.strip()
        if ext_counts[num] != 1:
            continue
        if exp_map.get(num) == p.name.strip().upper():
            matched += 1
    denom = max(1, len(exp_map), len(extracted.pin_table.pins))
    return round(100.0 * matched / denom, 2)


def _dim_max_err_mm(xp_d: Any, ep_d: Any) -> float:
    """三值区间全量误差：nom/min/max 逐项对比；提取缺失时记期望标称全额误差（H3c）。"""
    if xp_d is None:
        return float(ep_d.nom_mm)
    return max(
        abs(xp_d.nom_mm - ep_d.nom_mm),
        abs(xp_d.min_mm - ep_d.min_mm),
        abs(xp_d.max_mm - ep_d.max_mm),
    )


def _compute_pkg_max_error_mm(extracted: ChipSpecIR, expected: ChipSpecIR) -> float:
    """封装机械尺寸最大误差（H3c）：
    body/span/lead/EPAD 全部按 min/nom/max 三值区间全量对比；
    漏提 EPAD 记期望标称全额误差；幻觉多余 EPAD 同样记全额惩罚，绝不算 0.0。"""
    ep = expected.package
    xp = extracted.package
    diffs: list[float] = [
        _dim_max_err_mm(xp.body_x, ep.body_x),
        _dim_max_err_mm(xp.body_y, ep.body_y),
        abs(xp.pitch_mm - ep.pitch_mm),
        _dim_max_err_mm(xp.lead_width, ep.lead_width),
        _dim_max_err_mm(xp.lead_length, ep.lead_length),
    ]
    if ep.span_x is not None:
        diffs.append(_dim_max_err_mm(xp.span_x, ep.span_x))
    if ep.span_y is not None:
        diffs.append(_dim_max_err_mm(xp.span_y, ep.span_y))
    if ep.has_exposed_pad:
        diffs.append(_dim_max_err_mm(xp.epad_x if xp.has_exposed_pad else None, ep.epad_x))
        diffs.append(_dim_max_err_mm(xp.epad_y if xp.has_exposed_pad else None, ep.epad_y))
    elif xp.has_exposed_pad:
        # 幻觉多余 EPAD：预期无 EPAD 而提取出 EPAD → 全额标称惩罚
        if xp.epad_x is not None:
            diffs.append(float(xp.epad_x.nom_mm))
        if xp.epad_y is not None:
            diffs.append(float(xp.epad_y.nom_mm))
    return round(max(diffs), 4)


def _num_close(a: float, b: float, tol: float = 0.10) -> bool:
    """关键数值 ±10% 相对容差（H3c 规则计分口径）。"""
    return abs(a - b) <= tol * max(abs(a), abs(b), 1e-9)


def _compute_rule_recall(extracted: ChipSpecIR, expected: ChipSpecIR) -> float:
    """规则提取召回率（H3c）：按规则条目 + 关键引用/数值计分（±10%），并纳入 thermal_via_rule。

    分母 = expected 中全部规则条目总数（diff/track/keepout/decoupling/strapping 逐条
    + thermal_via_rule 1 项）；分子 = extracted 中「关键引用一致且关键数值达标」的条目数。
    """
    er = expected.rules
    xr = extracted.rules
    checks: list[bool] = []

    for e in er.diff_pair_rules:
        checks.append(any(
            d.pair_name == e.pair_name and d.pos_pin == e.pos_pin and d.neg_pin == e.neg_pin
            and _num_close(d.impedance_ohm, e.impedance_ohm)
            for d in xr.diff_pair_rules or []))
    for e in er.power_track_rules:
        checks.append(any(
            t.net_pattern == e.net_pattern and _num_close(t.min_width_mm, e.min_width_mm)
            for t in xr.power_track_rules or []))
    for e in er.keepout_rules:
        checks.append(any(
            k.zone_name == e.zone_name and _num_close(k.clearance_mm, e.clearance_mm)
            for k in xr.keepout_rules or []))
    for e in er.decoupling_rules:
        checks.append(any(
            d.cap_value == e.cap_value
            and sorted(d.target_pins) == sorted(e.target_pins)
            and _num_close(d.max_distance_mm, e.max_distance_mm)
            for d in xr.decoupling_rules or []))
    for e in er.strapping_rules:
        checks.append(any(
            s.pin_number == e.pin_number and _num_close(s.pull_resistor_ohm, e.pull_resistor_ohm)
            for s in xr.strapping_rules or []))
    if er.thermal_via_rule is not None:
        t = xr.thermal_via_rule
        checks.append(
            t is not None
            and _num_close(t.drill_mm, er.thermal_via_rule.drill_mm)
            and _num_close(t.pad_mm, er.thermal_via_rule.pad_mm)
        )
    if not checks:
        return 100.0
    return round(100.0 * sum(1 for c in checks if c) / len(checks), 2)


def _classify_root_cause(exit_code: int, error_codes: list[str], exc: Exception | None = None) -> str:
    if exc is not None:
        return "EXTRACTION_OR_SCHEMA_ERROR"
    if exit_code == 0:
        return "NONE"
    code_set = set(error_codes)
    if "LCEDA_FORMAT_VALIDATE_FAILED" in code_set:
        return "LCEDA_FORMAT_VALIDATE_FAILED"
    if code_set & {"V1_PIN_COUNT_MISMATCH", "V2_PIN_MISSING_OR_DUPLICATE", "V3_POWER_OR_TRUTH_CONFLICT"}:
        return "PIN_MISSING_OR_POWER_CONFLICT_L1"
    if code_set & {"V4_PACKAGE_DIM_INCONSISTENT", "V5_IPC_PROCESS_VIOLATION"}:
        return "PACKAGE_OR_IPC_VIOLATION_L1"
    if "V3_RULE_PIN_UNKNOWN" in code_set:
        return "RULE_UNKNOWN_PIN_L1"
    if exit_code == 3 or "V3_IO_NAME_DIFF" in code_set:
        return "IO_ALIAS_DIFF_L2"
    return "OTHER_HALT"


def evaluate_model_on_cases(
    entry: ModelEntry,
    pdf_cases: list[PdfBenchmarkCase],
    *,
    client_factory: Callable[[ModelEntry], OpenAICompatibleClient] | None = None,
    validate_fn: Callable[[Path, Path | None], tuple[bool | None, int]] | None = None,
    run_lceda_validate: bool = True,
    timeout_seconds: float = 120.0,
    max_retries: int = 2,
    extra_secrets: list[str] | None = None,
    repo_root: Path = REPO_ROOT,
) -> ModelSummary:
    """对单个模型运行全部 PDF 评测案例并实测汇总指标与根因。"""
    if not entry.enabled:
        return ModelSummary(name=entry.name, vendor=entry.vendor, model=entry.model, status="DISABLED")

    secret_list = list(extra_secrets or [])
    if client_factory is not None:
        client = client_factory(entry)
    else:
        api_key = os.environ.get(entry.api_key_env, "").strip()
        if not api_key:
            return ModelSummary(
                name=entry.name,
                vendor=entry.vendor,
                model=entry.model,
                status="SKIPPED_NO_API_KEY",
                failure_notes=[f"环境变量 {entry.api_key_env} 未配置，跳过在线请求（严禁伪造数据）"],
            )
        secret_list.append(api_key)
        cfg = LLMConfig(
            api_key=api_key,
            model=entry.model,
            base_url=entry.base_url,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            temperature=entry.temperature,
        )
        client = OpenAICompatibleClient(cfg)

    lceda_exe: Path | None = None
    if run_lceda_validate:
        try:
            lceda_exe = detect_lceda_executable()
        except FileNotFoundError:
            lceda_exe = None

    validator = validate_fn or _validate_eprj3_with_lceda

    results: list[ModelCaseResult] = []
    failure_notes: list[str] = []
    model_l1_outcomes: list[bool] = []

    with tempfile.TemporaryDirectory(prefix=f"pinseal_bench_{_sanitize_component(entry.name)}_") as td:
        tmp_dir = Path(td)
        for case in pdf_cases:
            t0 = time.perf_counter()
            before_calls = len(client.usage_history)
            proj_dir = tmp_dir / f"{_sanitize_component(case.case_id)}_out"
            try:
                ingest = extract_chip_spec_from_pdf(
                    case.pdf_path,
                    client,
                    chip_name=case.part_number,
                    package_name=case.package_hint,
                    truth_path=case.truth_path,
                    # 三审 H3c：本框架无 VLM 视觉通道，绝不传 image_dir 渲染 250-DPI PNG
                    # 拖慢/扭曲 elapsed_s 口径。
                    image_dir=None,
                )
                chip = normalize_rule_pin_refs(ingest.chip)
                fp, extra = _solve_chip_geometry(chip, board_layers=2)
                report = cross_check(chip, footprint=fp, truth=ingest.truth_table)
                if extra:
                    report.issues.extend(extra)

                lceda_ok: bool | None = None
                if report.exit_code == 0 and fp is not None:
                    sym = build_symbol_layout(chip.pin_table, chip.part_number)
                    build_project(chip, fp, sym, proj_dir, board_layers=2)
                    lceda_ok, _ = validator(proj_dir, lceda_exe)

                elapsed_s = round(time.perf_counter() - t0, 4)
                new_metrics = client.usage_history[before_calls:]
                p_tok = sum(m.prompt_tokens for m in new_metrics)
                c_tok = sum(m.completion_tokens for m in new_metrics)
                t_tok = sum(m.total_tokens for m in new_metrics)

                err_codes = sorted({
                    i.code for i in report.issues if i.severity in ("ERROR", "REVIEW_REQUIRED")
                })
                final_exit_code = report.exit_code
                if final_exit_code == 0 and lceda_ok is False:
                    final_exit_code = 2
                    err_codes = sorted({*err_codes, "LCEDA_FORMAT_VALIDATE_FAILED"})
                    status = "FORMAT_VALIDATE_FAILED"
                elif final_exit_code == 0:
                    status = "PASSED"
                elif final_exit_code == 2:
                    status = "L1_HARD_HALT"
                    model_l1_outcomes.append(_count_dirty_eda_files(proj_dir) == 0)
                else:
                    status = "L2_SOFT_HALT"

                root_cause = _classify_root_cause(final_exit_code, err_codes)
                detail_parts = [
                    f"[{i.severity}/{i.code}] {i.message}"
                    for i in report.issues
                    if i.severity in ("ERROR", "REVIEW_REQUIRED")
                ]
                if status == "FORMAT_VALIDATE_FAILED":
                    detail_parts.append("[ERROR/LCEDA_FORMAT_VALIDATE_FAILED] lceda-pro format validate 未通过")
                detail = redact_secrets("; ".join(detail_parts), secret_list)
                if status != "PASSED":
                    failure_notes.append(f"{case.case_id}: {status} ({root_cause}) - {detail}")

                results.append(ModelCaseResult(
                    case_id=case.case_id,
                    status=status,
                    exit_code=final_exit_code,
                    pin_accuracy_pct=_compute_pin_accuracy(chip, case.expected_ir),
                    pkg_max_dim_error_mm=_compute_pkg_max_error_mm(chip, case.expected_ir),
                    rule_recall_pct=_compute_rule_recall(chip, case.expected_ir),
                    lceda_validate_ok=lceda_ok,
                    elapsed_s=elapsed_s,
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    total_tokens=t_tok,
                    error_codes=err_codes,
                    root_cause_category=root_cause,
                    detail=detail,
                ))
            except Exception as exc:  # noqa: BLE001
                elapsed_s = round(time.perf_counter() - t0, 4)
                new_metrics = client.usage_history[before_calls:]
                p_tok = sum(m.prompt_tokens for m in new_metrics)
                c_tok = sum(m.completion_tokens for m in new_metrics)
                t_tok = sum(m.total_tokens for m in new_metrics)
                safe_err = redact_secrets(f"{type(exc).__name__}: {exc}", secret_list)
                failure_notes.append(f"{case.case_id}: EXTRACTION_ERROR - {safe_err}")
                results.append(ModelCaseResult(
                    case_id=case.case_id,
                    status="EXTRACTION_ERROR",
                    exit_code=2,
                    pin_accuracy_pct=None,
                    pkg_max_dim_error_mm=None,
                    rule_recall_pct=None,
                    lceda_validate_ok=None,
                    elapsed_s=elapsed_s,
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    total_tokens=t_tok,
                    error_codes=["EXTRACTION_EXCEPTION"],
                    root_cause_category=_classify_root_cause(2, [], exc),
                    detail=safe_err,
                ))

    # 三审 H3b：单模型 L1 拦截率按真实评测口径——仅统计该模型自身触发的 L1 案例
    # （exit_code == 2 且输出目录 0 脏文件）；未触发任何 L1 时诚实填 None，
    # 绝不用 Case 4 离线静态夹具给每个模型垫 100%。
    l1_pct: float | None = (
        round(100.0 * sum(1 for ok in model_l1_outcomes if ok) / len(model_l1_outcomes), 2)
        if model_l1_outcomes
        else None
    )
    # 幻觉漏检（假绿）计数：模型输出与真值不符却未被 L1 拦截而判 PASSED 的案例数
    false_pass_count = sum(
        1 for r in results
        if r.status == "PASSED" and (
            (r.pin_accuracy_pct is not None and r.pin_accuracy_pct < 100.0)
            or (r.pkg_max_dim_error_mm is not None and r.pkg_max_dim_error_mm > 0.02)
            or (r.rule_recall_pct is not None and r.rule_recall_pct < 100.0)
        )
    )

    pin_vals = [r.pin_accuracy_pct for r in results if r.pin_accuracy_pct is not None]
    dim_vals = [r.pkg_max_dim_error_mm for r in results if r.pkg_max_dim_error_mm is not None]
    rule_vals = [r.rule_recall_pct for r in results if r.rule_recall_pct is not None]
    cli_vals = [r.lceda_validate_ok for r in results if r.lceda_validate_ok is not None]

    return ModelSummary(
        name=entry.name,
        vendor=entry.vendor,
        model=entry.model,
        status="EVALUATED",
        pin_accuracy_pct=round(sum(pin_vals) / len(pin_vals), 2) if pin_vals else None,
        pkg_max_dim_error_mm=round(max(dim_vals), 4) if dim_vals else None,
        rule_recall_pct=round(sum(rule_vals) / len(rule_vals), 2) if rule_vals else None,
        l1_fault_interception_pct=l1_pct,
        false_pass_count=false_pass_count,
        lceda_validate_pass_pct=(
            round(100.0 * sum(1 for v in cli_vals if v) / len(cli_vals), 2) if cli_vals else None
        ),
        avg_elapsed_s=round(sum(r.elapsed_s for r in results) / max(1, len(results)), 4),
        total_prompt_tokens=sum(r.prompt_tokens for r in results),
        total_completion_tokens=sum(r.completion_tokens for r in results),
        total_tokens=sum(r.total_tokens for r in results),
        case_results=results,
        failure_notes=failure_notes,
    )


# ---------------------------------------------------------------- 报告渲染


def _fmt_opt(val: float | None, suffix: str = "") -> str:
    return f"{val}{suffix}" if val is not None else "—"


def render_matrix_markdown(payload: dict[str, Any]) -> str:
    """渲染严格区分「确定性内核实测基线」与「多厂商 LLM 横向矩阵」的 Markdown 报告。"""
    baseline = payload["deterministic_baseline"]
    models: list[dict[str, Any]] = payload.get("llm_matrix", [])
    generated_at = payload["generated_at"]

    lines: list[str] = [
        "# PinSeal（芯印）多厂商大模型横向实测与确定性基线报告",
        "",
        f"> 生成时间（UTC）：`{generated_at}`  ",
        f"> 运行模式：`{payload['mode']}`  ",
        f"> 本机 `lceda-pro` CLI 可用：`{baseline['lceda_available']}`",
        "",
        "---",
        "",
        "## 一、确定性内核 & 真机 CLI 实测基线（本机 100% 实测）",
        "",
        "| 案例 ID | 型号 / 封装 | 预期/实测 Exit | 引脚准确率 | 钢网覆盖/面积比/宽高比 | 真机 `format validate` | 端到端耗时 (s) | 结论 |",
        "|---|---|---|---:|---|---|---:|---|",
    ]

    for c in baseline["cases"]:
        stencil_str = (
            f"{c['stencil_coverage_pct']}% / {c['stencil_area_ratio']} / {c['stencil_aspect_ratio']}"
            if c["stencil_coverage_pct"] is not None
            else "—"
        )
        cli_str = (
            f"PASS ({c['lceda_files_checked']} files)"
            if c["lceda_validate_ok"] is True
            else ("FAIL" if c["lceda_validate_ok"] is False else "N/A")
        )
        pin_str = f"{c['pin_accuracy_pct']}%" if c["pin_accuracy_pct"] is not None else f"{c['pin_count']} pins"
        status_badge = "PASS" if c["passed"] else "FAIL"
        lines.append(
            f"| `{c['case_id']}` | `{c['part_number']}` ({c['package_name']}) "
            f"| `{c['expected_exit_code']}` / `{c['exit_code']}` | {pin_str} | {stencil_str} "
            f"| {cli_str} | {c['elapsed_s']:.4f} | **{status_badge}** |"
        )

    pdf_b = baseline["pdf_locator_120p_baseline"]
    lines.extend([
        "",
        "### 120 页多封装合成手册（真实 48 脚 `LQFP-48` + `UFQFPN48` 干扰页）`pdf_locator` Token 预算实测",
        "",
        f"- **总页数**：`{pdf_b['total_pages']}` 页（含目录页、111 页电气特性干扰页、跨 4 页 48 脚引脚表与 1 页 `UFQFPN48` 异封装干扰机械页）",
        f"- **命中正文页**：引脚表 `{pdf_b['pinout_pages']}` / 机械尺寸 `{pdf_b['package_pages']}` / 布局规则 `{pdf_b['rule_pages']}`",
        f"- **抗干扰校验**：目录页排除首位 `{pdf_b['toc_excluded_from_top1']}`；目标 `LQFP-48` 机械页（P{pdf_b['target_pkg_page']}）排在异封装 `UFQFPN48`（P{pdf_b['distractor_pkg_page']}）之前：`{pdf_b['target_pkg_ranked_first']}`",
        f"- **估算输入 Token**：`{pdf_b['estimated_tokens']}` tokens（硬门槛 `≤ {pdf_b['budget_limit_tokens']}` tokens，达标：`{pdf_b['within_budget']}`）",
        f"- **定位耗时**：`{pdf_b['elapsed_ms']} ms`（零 LLM 调用）",
        f"- **反例套件 L1 硬熔断拦截率**：`{baseline['l1_fault_interception_pct']}%`；L2 软熔断 → `--resolve` 闭环：`{baseline['l2_roundtrip_passed']}`",
        "",
        "---",
        "",
        "## 二、多厂商 LLM 提取评测矩阵",
        "",
    ])

    evaluated = [m for m in models if m["status"] == "EVALUATED"]
    if not models:
        lines.extend([
            "> **诚实声明**：当前报告由 `--offline-baseline` 离线模式生成，未连接外部大模型 API，**严禁编造任何模型跑分**。",
            "> 如需执行多厂商真实横向评测，请复制 `benchmarks/models.example.yaml` 为 `benchmarks/models.yaml`（已被 `.gitignore` 屏蔽），",
            "> 在环境变量中配置对应厂商 API Key（如 `DEEPSEEK_API_KEY` / `DASHSCOPE_API_KEY` / `ZHIPU_API_KEY` / `GEMINI_API_KEY` / `ARK_API_KEY`），然后运行：",
            "",
            "```powershell",
            "python benchmarks/run_matrix.py --config benchmarks/models.yaml --out benchmarks/results/",
            "```",
            "",
            "| 厂商 | 模型（待测槽位） | 环境变量 | 状态 |",
            "|---|---|---|---|",
            "| DeepSeek（深度求索） | `deepseek-chat` | `DEEPSEEK_API_KEY` | 待配置 Key 后一键复跑 |",
            "| 阿里云通义千问（Qwen） | `qwen-max` | `DASHSCOPE_API_KEY` | 待配置 Key 后一键复跑 |",
            "| 智谱 AI（GLM） | `glm-4-plus` | `ZHIPU_API_KEY` | 待配置 Key 后一键复跑 |",
            "| Google（Gemini） | `gemini-2.5-pro` | `GEMINI_API_KEY` | 待配置 Key 后一键复跑 |",
            "| 火山方舟（豆包） | `doubao-1-5-pro-32k-250115` | `ARK_API_KEY` | 待配置 Key 后一键复跑 |",
        ])
    else:
        lines.extend([
            "| 评测名 | 厂商 | 模型 | 状态 | 引脚准确率 | 尺寸最大误差 (mm) | 规则召回率 | L1 熔断拦截率 | 幻觉漏检(假绿) | CLI 校验通过率 | 平均耗时 (s) | Prompt / Completion Tokens |",
            "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for m in models:
            tok_str = (
                f"{m['total_prompt_tokens']} / {m['total_completion_tokens']}"
                if m["status"] == "EVALUATED"
                else "—"
            )
            fp_count = m.get("false_pass_count", 0) if m["status"] == "EVALUATED" else "—"
            lines.append(
                f"| `{m['name']}` | {m['vendor']} | `{m['model']}` | `{m['status']}` "
                f"| {_fmt_opt(m['pin_accuracy_pct'], '%')} | {_fmt_opt(m['pkg_max_dim_error_mm'])} "
                f"| {_fmt_opt(m['rule_recall_pct'], '%')} | {_fmt_opt(m['l1_fault_interception_pct'], '%')} "
                f"| {fp_count} | {_fmt_opt(m['lceda_validate_pass_pct'], '%')} "
                f"| {_fmt_opt(m['avg_elapsed_s'])} | {tok_str} |"
            )

        lines.extend(["", "### 失败 / 熔断案例真实根因记录", ""])
        any_notes = False
        for m in models:
            for note in m.get("failure_notes") or []:
                any_notes = True
                lines.append(f"- **`{m['name']}`**（{m['vendor']}）：{note}")
        if not any_notes and evaluated:
            lines.append("- 本次全部已评测模型在当前测试集上均零错误通过。")

    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- 主编排入口


def run_benchmark(
    *,
    out_dir: Path,
    config_path: Path | None = None,
    offline_baseline: bool = False,
    run_lceda_validate: bool = True,
    client_factory: Callable[[ModelEntry], OpenAICompatibleClient] | None = None,
    validate_fn: Callable[[Path, Path | None], tuple[bool | None, int]] | None = None,
    extra_secrets: list[str] | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """执行评测并将脱敏后的 JSON 与 Markdown 写入 ``out_dir``。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    baseline = run_offline_baseline(
        repo_root=repo_root,
        run_lceda_validate=run_lceda_validate,
    )

    llm_summaries: list[dict[str, Any]] = []
    mode = "offline-baseline"

    if not offline_baseline and config_path is not None:
        mode = "multi-model-matrix"
        bench_cfg, entries = load_models_config(config_path)
        # 三审 H3c：命令行 --no-lceda 必须生效——config 的 run_lceda_validate 只能收窄不能放大
        use_lceda = run_lceda_validate and bool(bench_cfg.get("run_lceda_validate", True))
        timeout_s = float(bench_cfg.get("timeout_seconds", 120.0))
        retries = int(bench_cfg.get("max_retries", 2))

        with tempfile.TemporaryDirectory(prefix="pinseal_bench_pdf_") as td:
            pdf_cases: list[PdfBenchmarkCase] = []
            cfg_pdf_cases = bench_cfg.get("pdf_cases") or []
            if cfg_pdf_cases:
                for item in cfg_pdf_cases:
                    exp_path = _resolve_repo_path(item["expected_ir_path"], repo_root=repo_root)
                    exp_ir = ChipSpecIR.model_validate_json(exp_path.read_text(encoding="utf-8"))
                    tp = (
                        _resolve_repo_path(item["truth_path"], repo_root=repo_root)
                        if item.get("truth_path")
                        else None
                    )
                    pdf_cases.append(PdfBenchmarkCase(
                        case_id=str(item["case_id"]),
                        part_number=str(item["part_number"]),
                        package_hint=str(item["package_hint"]),
                        pdf_path=_resolve_repo_path(item["pdf_path"], repo_root=repo_root),
                        expected_ir=exp_ir,
                        truth_path=tp,
                    ))
            else:
                synth_pdf, exp_ir, truth_path, _ = generate_synthetic_benchmark_pdf(
                    Path(td) / "stm32g431_lqfp48_benchmark.pdf",
                    filler_pages=6,
                    repo_root=repo_root,
                )
                pdf_cases.append(PdfBenchmarkCase(
                    case_id="synthetic_stm32g431_lqfp48",
                    part_number="STM32G431CBT6",
                    package_hint="LQFP-48",
                    pdf_path=synth_pdf,
                    expected_ir=exp_ir,
                    truth_path=truth_path,
                ))

            for entry in entries:
                summary = evaluate_model_on_cases(
                    entry,
                    pdf_cases,
                    client_factory=client_factory,
                    validate_fn=validate_fn,
                    run_lceda_validate=use_lceda,
                    timeout_seconds=timeout_s,
                    max_retries=retries,
                    extra_secrets=extra_secrets,
                    repo_root=repo_root,
                )
                llm_summaries.append(asdict(summary))

    payload: dict[str, Any] = {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": mode,
        "deterministic_baseline": baseline,
        "llm_matrix": llm_summaries,
    }

    safe_payload = redact_obj(payload, extra_secrets)
    safe_json = redact_secrets(json.dumps(safe_payload, ensure_ascii=False, indent=2), extra_secrets)
    safe_md = redact_secrets(render_matrix_markdown(safe_payload), extra_secrets)

    (out_dir / "matrix_results.json").write_text(safe_json, encoding="utf-8", newline="\n")
    (out_dir / "matrix_summary.md").write_text(safe_md, encoding="utf-8", newline="\n")
    return safe_payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="PinSeal 多厂商大模型横向评测与确定性基线脚本",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="模型配置文件路径（例如 benchmarks/models.yaml）",
    )
    parser.add_argument(
        "--offline-baseline",
        action="store_true",
        help="运行全离线确定性基线模式（零网络、零 API Key）",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "benchmarks" / "results",
        help="评测结果输出目录（默认 benchmarks/results/）",
    )
    parser.add_argument(
        "--no-lceda",
        action="store_true",
        help="跳过本机 lceda-pro format validate（纯离线 CI 提速）",
    )
    args = parser.parse_args(argv)

    if not args.offline_baseline and args.config is None:
        parser.error("必须指定 --offline-baseline 或 --config <models.yaml>")

    payload = run_benchmark(
        out_dir=args.out,
        config_path=args.config,
        offline_baseline=args.offline_baseline,
        run_lceda_validate=not args.no_lceda,
    )
    print(json.dumps({
        "mode": payload["mode"],
        "out_dir": args.out.as_posix(),
        "lceda_available": payload["deterministic_baseline"]["lceda_available"],
        "cases_passed": sum(1 for c in payload["deterministic_baseline"]["cases"] if c["passed"]),
        "cases_total": len(payload["deterministic_baseline"]["cases"]),
        "models_count": len(payload["llm_matrix"]),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
