"""PinSeal 统一命令行入口（Phase 0 + Phase 4 端到端 CLI）。

子命令：
- ``pinseal doctor``：环境与 lceda-pro 探测自检；
- ``pinseal build``：真实原厂 Datasheet PDF → 定位 → 异构双通道提取 → 三级熔断 → .eprj3 工程；
- ``pinseal build-from-ir``：离线零费用复现模式（ChipSpecIR JSON → 求解 → 三级熔断 → .eprj3 工程）；
- ``pinseal verify``：lceda-pro format validate + Tier 3（去耦距离/Strapping）坐标与元属性补充审计。

退出码硬契约（PROJECT_STATE Phase 4）：
- ``0`` = 全部通过并生成 .eprj3（或 --dry-run 校验通过）；
- ``2`` = L1 硬熔断 / Schema 校验失败 / format validate 失败（严禁残留脏 .eprj3/.esch2/.epcb2 文件）；
- ``3`` = L2 软熔断（导出 pending_review.json，待 --resolve 人工签字放行）。
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
from importlib import metadata
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError

from pinseal.eda.emitter_device import (
    TIER3_DECOUPLING_KEY,
    TIER3_NOTE_KEY,
    TIER3_STRAPPING_KEY,
)
from pinseal.eda.lceda_cli import (
    detect_lceda_executable,
    expected_from_inject,
    format_validate,
    get_version_info,
    run_headless_drc,
)
from pinseal.eda.project_builder import build_project
from pinseal.eda.units import mil_to_mm
from pinseal.ingest import (
    LLMConfig,
    MissingApiKeyError,
    OpenAICompatibleClient,
    VlmCoarsePinCheck,
    extract_chip_spec_from_pdf,
    load_ground_truth,
    normalize_rule_pin_refs,
)
from pinseal.models import (
    AdjudicationItem,
    CheckIssue,
    ChipSpecIR,
    FootprintGeom,
    VerificationReport,
)
from pinseal.models.ir import DensityLevel
from pinseal.report import write_audit_report_html, write_validation_halt_html
from pinseal.security import redact_text
from pinseal.solvers.ipc7351 import solve_footprint
from pinseal.solvers.stencil_thermal import (
    StencilViolationError,
    solve_stencil,
    solve_thermal_vias,
)
from pinseal.solvers.symbol_partition import build_symbol_layout
from pinseal.verifier.cross_check import apply_adjudications, cross_check
from pinseal.verifier.truth_adapters import TruthTable

app = typer.Typer(
    help="PinSeal 芯印：芯片手册零容错建库与规则 Agent",
    no_args_is_help=True,
)

KEY_DEPENDENCIES = (
    "pydantic",
    "pymupdf",
    "jinja2",
    "openai",
    "httpx",
    "jsonschema",
    "typer",
    "pyyaml",
)

BoardLayerOption = Literal[2, 4, 6]


@app.callback()
def main() -> None:
    """PinSeal 根命令（保留 callback 使 typer 保持多命令模式）。"""


# ---------------------------------------------------------------- 辅助函数


def _parse_layers(layers: int) -> BoardLayerOption:
    if layers not in (2, 4, 6):
        raise typer.BadParameter("layers 仅支持 2、4 或 6 层板")
    return layers  # type: ignore[return-value]


def _parse_density(density: str) -> DensityLevel:
    val = density.strip().upper()
    if val not in ("A", "B", "C"):
        raise typer.BadParameter("density 仅支持 A、B 或 C（IPC-7351B 密度等级）")
    return val  # type: ignore[return-value]


def _load_adjudications(path: Path | None) -> list[AdjudicationItem]:
    if path is None:
        return []
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    items = raw.get("adjudications", raw) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise TypeError(f"裁决文件格式非法（需为 JSON 数组或含 adjudications 字段）: {path}")
    result: list[AdjudicationItem] = []
    for entry in items:
        if not isinstance(entry, dict):
            raise TypeError(f"裁决项必须为对象: {entry}")
        # 兼容直接编辑 pending_review.json（忽略辅助提示字段 message/suggestion/candidates）
        cleaned = {
            k: entry[k]
            for k in ("pin_or_field", "chosen_value", "reviewer_note", "allow_custom")
            if k in entry
        }
        result.append(AdjudicationItem.model_validate(cleaned))
    return result


def _write_pending_review(path: Path, report: VerificationReport) -> Path:
    items = [
        {
            "pin_or_field": issue.subject or "",
            "chosen_value": "",
            "reviewer_note": "",
            "allow_custom": False,
            "candidates": list(issue.candidates),
            "code": issue.code,
            "message": issue.message,
            "suggestion": issue.suggestion or "",
        }
        for issue in report.issues
        if issue.severity == "REVIEW_REQUIRED"
    ]
    ack_note = ""
    if any(i["code"] == "V3_CHANNEL_B_DEGRADED" for i in items):
        # 四审 #7（用户拍板）：通道 B 覆盖率降级项的签字值必须精确为固定字符串
        ack_note = (
            "通道 B 覆盖率降级项（CHANNEL_B_COVERAGE）的 chosen_value 必须逐字符填写 "
            "\"ACK_CHANNEL_B_DEGRADED\"——其他任何值一律拒绝，且该项不允许 "
            "allow_custom 自定义第三值；签字放行后报告仍永久保留 degraded 标注与覆盖率数值。"
        )
    payload = {
        "part_number": report.subject,
        "instructions": (
            "填写每条记录的 chosen_value 与 reviewer_note 后，使用 "
            "`--resolve pending_review.json` 重新运行即可签字放行 L2 软熔断。"
            "chosen_value 必须从 candidates 候选值白名单中选取；若双通道皆错需自定义第三值，"
            "须同时置 \"allow_custom\": true 并填写非空 reviewer_note"
            "（禁止电源/地保留名与非法字符，裁决后系统会重跑交叉校验复验）。"
            + ack_note
        ),
        "adjudications": items,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8", newline="\n")
    return path


def _apply_resolved_pin_names(
    chip: ChipSpecIR,
    adjudications: list[AdjudicationItem],
) -> ChipSpecIR:
    """将人工签字裁决的非空引脚名回写到工作副本，确保落盘符号与裁决一致。"""
    if not adjudications:
        return chip
    by_pin = {
        a.pin_or_field.strip(): a.chosen_value.strip()
        for a in adjudications
        if a.pin_or_field.strip() and a.chosen_value.strip()
    }
    if not by_pin:
        return chip
    new_pins = [
        p.model_copy(update={"name": by_pin[p.number]}) if p.number in by_pin else p
        for p in chip.pin_table.pins
    ]
    new_table = chip.pin_table.model_copy(update={"pins": new_pins})
    return chip.model_copy(update={"pin_table": new_table})


def _sync_layer_policy(chip: ChipSpecIR, board_layers: BoardLayerOption) -> ChipSpecIR:
    """按目标板层同步散热过孔工艺策略（6 层免费树脂塞孔，2/4 层筋位+盖孔安全兜底）。"""
    thermal = chip.rules.thermal_via_rule
    if thermal is None:
        return chip
    mode = thermal.via_in_pad_mode
    if mode != "none":
        mode = "resin_plugged_6l" if board_layers == 6 else "web_placed_or_tented_2l4l"
    new_thermal = thermal.model_copy(update={
        "board_layers": board_layers,
        "via_in_pad_mode": mode,
    })
    return chip.model_copy(update={
        "rules": chip.rules.model_copy(update={"thermal_via_rule": new_thermal}),
    })


def _solve_geometry(
    chip: ChipSpecIR,
    *,
    board_layers: BoardLayerOption,
) -> tuple[FootprintGeom | None, list[CheckIssue]]:
    """运行 Stage 4 封装/钢网/散热过孔求解，将工艺违规转为 L1 ERROR 而非未捕获崩溃。"""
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


_STALE_EDA_SUFFIXES = (".eprj3", ".esch2", ".epcb2", ".ecfg")


def _purge_stale_eda_files(out_dir: Path) -> list[str]:
    """四审 #6：熔断时清除输出目录中本次与**历史遗留**的全部 EDA 工程文件。

    零脏文件契约（Exit 2/3）必须在非空复用目录同样成立：递归删除 ``*.eprj3`` /
    ``*.esch2`` / ``*.epcb2`` / ``*.ecfg`` 与 ``rules_manifest.json``；报告类产物
    （``audit_report.html`` / ``verification_report.json`` / ``pending_review.json`` /
    ``chip_spec_ir.json``）保留供排障。返回被删除文件的相对路径列表。
    """
    out_dir = Path(out_dir)
    removed: list[str] = []
    if not out_dir.is_dir():
        return removed
    targets: list[Path] = []
    for suffix in _STALE_EDA_SUFFIXES:
        targets.extend(out_dir.rglob(f"*{suffix}"))
    targets.extend(out_dir.rglob("rules_manifest.json"))
    for p in sorted(set(targets)):
        if not p.is_file():
            continue
        try:
            p.unlink()
            removed.append(p.relative_to(out_dir).as_posix())
        except OSError:
            continue
    return removed


def _format_validation_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts = [
            f"{'.'.join(str(p) for p in err.get('loc', ())) or '<root>'}: {err.get('msg', '')}"
            for err in exc.errors(include_url=False)
        ]
        return "; ".join(parts) if parts else "Schema validation error"
    return redact_text(str(exc))


def _emit_validation_halt(out_dir: Path, message: str, *, code: str = "IR_VALIDATION_ERROR") -> None:
    """将 Schema / 提取解析错误统一收敛为结构化 JSON + 红牌 audit_report.html + Exit Code 2。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # 四审 #6：Validation 熔断同样清空输出目录中历史遗留的 EDA 工程文件
    _purge_stale_eda_files(out_dir)
    report = VerificationReport(
        subject="input",
        issues=[CheckIssue(severity="ERROR", code=code, category="schema", message=message)],
    )
    report_path = out_dir / "verification_report.json"
    report_path.write_text(report.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    audit_html = write_validation_halt_html(out_dir / "audit_report.html", report, code=code)
    typer.echo(json.dumps({
        "status": "HARD_HALTED",
        "exit_code": 2,
        "summary": report.summary(),
        "report_path": str(report_path).replace("\\", "/"),
        "audit_report": str(audit_html).replace("\\", "/"),
        "errors": [i.model_dump() for i in report.issues],
    }, ensure_ascii=False, indent=2))
    raise typer.Exit(code=2)


def _run_verified_build(
    chip: ChipSpecIR,
    out_dir: Path,
    *,
    board_layers: BoardLayerOption = 4,
    density_level: DensityLevel | None = None,
    truth: TruthTable | None = None,
    adjudications: list[AdjudicationItem] | None = None,
    dry_run: bool = False,
    validate: bool = False,
    channel_b_mode: str = "none",
    ingest_metrics: dict | None = None,
    vlm_coarse: VlmCoarsePinCheck | None = None,
) -> None:
    """共享确定性构建管线：规则引脚归一化 → 求解 → V1~V5 交叉校验 → 三级分级熔断 → .eprj3 落盘。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    chip = normalize_rule_pin_refs(chip)
    if density_level is not None and chip.package.density_level != density_level:
        chip = chip.model_copy(
            update={"package": chip.package.model_copy(update={"density_level": density_level})},
        )
    chip = _sync_layer_policy(chip, board_layers)

    footprint, solver_issues = _solve_geometry(chip, board_layers=board_layers)
    # 四审 #8：先产出原始问题清单（V3_IO_NAME_DIFF 携带双通道候选值 candidates），
    # 再对裁决文件执行候选值白名单校验并降级；只有实际放行的裁决项才会用于改名与复验。
    # 四审 #7：channel_b_mode 驱动通道 B 覆盖率门禁（覆盖率由 cross_check 实算落报告）。
    report = cross_check(chip, footprint=footprint, truth=truth,
                         channel_b_mode=channel_b_mode)
    accepted_adjudications: list[AdjudicationItem] = []
    if adjudications:
        accepted_adjudications = apply_adjudications(report, adjudications)
    for issue in solver_issues:
        report.add_issue(issue)
    # 四审 #7：离线 build-from-ir 豁免覆盖率门禁，但必须显式标注"离线/未经提取验证"
    if channel_b_mode == "offline_ir":
        report.add_issue(CheckIssue(
            severity="INFO",
            code="CHANNEL_B_OFFLINE",
            category="channel_b",
            message="离线 build-from-ir 模式（离线/未经提取验证）：数据来自用户提供的 IR，"
                    "未经真实 PDF 双通道提取，不适用通道 B 覆盖率门禁",
            subject="CHANNEL_B_COVERAGE",
        ))

    # 若启用了 VLM 粗粒度核对，追加总脚数核对（不比对普通 IO 拼写防误杀）
    if (
        vlm_coarse is not None
        and vlm_coarse.total_pin_count > 0
        and vlm_coarse.total_pin_count != len(chip.pin_table.pins)
    ):
        report.add_issue(CheckIssue(
            severity="ERROR",
            code="V1_PIN_COUNT_MISMATCH",
            category="pin_table",
            message=(
                f"VLM 粗粒度总脚数核对冲突：通道 A 提取 {len(chip.pin_table.pins)} 脚 "
                f"vs VLM 图示识别 {vlm_coarse.total_pin_count} 脚"
            ),
            subject=chip.part_number,
        ))

    # 四审 #8：签字改名后必须重跑一轮 cross_check 复验——防止裁决把普通 IO 改坏
    # 或撞上电源/地命名（如自定义为 "VDDX" 会触发 V3_POWER_OR_TRUTH_CONFLICT L1）。
    # 复验新引入的 ERROR 并入主报告（hard_halted 由派生状态自动翻转为 Exit 2）。
    if accepted_adjudications:
        renamed_chip = _apply_resolved_pin_names(chip, accepted_adjudications)
        recheck = cross_check(
            renamed_chip, footprint=footprint, truth=truth,
            adjudications=accepted_adjudications,
            channel_b_mode=channel_b_mode,
        )
        for i in recheck.issues:
            if i.severity == "ERROR":
                report.add_issue(i)

    report_path = out_dir / "verification_report.json"
    report_path.write_text(report.model_dump_json(indent=2), encoding="utf-8", newline="\n")

    # 无论通过或 L1/L2 熔断，均尝试生成符号预览以产出交互式审查看板（严禁落盘任何 .eprj3）
    preview_symbol = (
        build_symbol_layout(chip.pin_table, chip.part_number)
        if chip.pin_table.pins
        else None
    )

    # ★ L1 硬熔断：Exit Code 2，严禁写入任何 .eprj3 / .esch2 / .epcb2 文件（允许产出红牌审查报告）
    if report.hard_halted:
        # 四审 #6：非空复用目录同样成立零脏文件契约——清除本次与历史遗留的 EDA 工程文件
        _purge_stale_eda_files(out_dir)
        audit_html = write_audit_report_html(
            out_dir / "audit_report.html",
            chip,
            report,
            footprint=footprint,
            symbol=preview_symbol,
            truth=truth,
            channel_b_mode=channel_b_mode,
            board_layers=board_layers,
            ingest_metrics=ingest_metrics,
            project_generated=False,
        )
        typer.echo(json.dumps({
            "status": "HARD_HALTED",
            "exit_code": 2,
            "summary": report.summary(),
            "channel_b_mode": channel_b_mode,
            "channel_b_coverage": report.channel_b_coverage,
            "channel_b_degraded": report.channel_b_degraded,
            "report_path": str(report_path).replace("\\", "/"),
            "audit_report": str(audit_html).replace("\\", "/"),
            "errors": [i.model_dump() for i in report.issues if i.severity == "ERROR"],
            **({"ingest": ingest_metrics} if ingest_metrics else {}),
        }, ensure_ascii=False, indent=2))
        raise typer.Exit(code=2)

    # ★ L2 软熔断：Exit Code 3，导出 pending_review.json 与黄牌审查报告，暂停落盘 .eprj3
    if report.needs_review:
        # 四审 #6：L2 暂停同样清空输出目录中历史遗留的 EDA 工程文件（--resolve 放行后重写）
        _purge_stale_eda_files(out_dir)
        pending_path = _write_pending_review(out_dir / "pending_review.json", report)
        audit_html = write_audit_report_html(
            out_dir / "audit_report.html",
            chip,
            report,
            footprint=footprint,
            symbol=preview_symbol,
            truth=truth,
            channel_b_mode=channel_b_mode,
            board_layers=board_layers,
            ingest_metrics=ingest_metrics,
            project_generated=False,
        )
        typer.echo(json.dumps({
            "status": "REVIEW_REQUIRED",
            "exit_code": 3,
            "summary": report.summary(),
            "channel_b_mode": channel_b_mode,
            "channel_b_coverage": report.channel_b_coverage,
            "channel_b_degraded": report.channel_b_degraded,
            "report_path": str(report_path).replace("\\", "/"),
            "pending_review_path": str(pending_path).replace("\\", "/"),
            "audit_report": str(audit_html).replace("\\", "/"),
            "review_items": [
                i.model_dump() for i in report.issues if i.severity == "REVIEW_REQUIRED"
            ],
            **({"ingest": ingest_metrics} if ingest_metrics else {}),
        }, ensure_ascii=False, indent=2))
        raise typer.Exit(code=3)

    # 通过闸门：仅应用**白名单放行**的 L2 裁决值（被拒绝项绝不改名）并落盘 IR 快照
    final_chip = _apply_resolved_pin_names(chip, accepted_adjudications)
    ir_out = out_dir / "chip_spec_ir.json"
    ir_out.write_text(final_chip.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    symbol = build_symbol_layout(final_chip.pin_table, final_chip.part_number)

    if dry_run:
        audit_html = write_audit_report_html(
            out_dir / "audit_report.html",
            final_chip,
            report,
            footprint=footprint,
            symbol=symbol,
            truth=truth,
            channel_b_mode=channel_b_mode,
            board_layers=board_layers,
            ingest_metrics=ingest_metrics,
            project_generated=False,
            dry_run=True,
        )
        typer.echo(json.dumps({
            "status": "DRY_RUN_PASSED",
            "exit_code": 0,
            "summary": report.summary(),
            "channel_b_mode": channel_b_mode,
            "channel_b_coverage": report.channel_b_coverage,
            "channel_b_degraded": report.channel_b_degraded,
            "report_path": str(report_path).replace("\\", "/"),
            "ir_path": str(ir_out).replace("\\", "/"),
            "audit_report": str(audit_html).replace("\\", "/"),
            **({"ingest": ingest_metrics} if ingest_metrics else {}),
        }, ensure_ascii=False, indent=2))
        return

    assert footprint is not None
    build_res = build_project(
        final_chip, footprint, symbol, out_dir, board_layers=board_layers,
    )

    validate_summary: dict | None = None
    if validate:
        validate_summary = _run_format_validate_bundle(
            [build_res.paths.esch2, build_res.paths.ecfg, build_res.paths.epcb2],
        )

    validate_failed = validate_summary is not None and validate_summary.get("passed") is False
    validate_skipped = validate_summary is not None and bool(validate_summary.get("skipped"))

    audit_html = write_audit_report_html(
        out_dir / "audit_report.html",
        final_chip,
        report,
        footprint=footprint,
        symbol=symbol,
        truth=truth,
        manifest=build_res.manifest,
        format_validate_summary=validate_summary,
        channel_b_mode=channel_b_mode,
        board_layers=board_layers,
        ingest_metrics=ingest_metrics,
        project_generated=not validate_failed,
    )

    if validate_failed:
        # 三审 H2b + 四审 #6：Exit-2 零脏文件契约——清除本次生成与历史遗留的全部
        # EDA 工程残件，仅保留 audit_report.html / verification_report.json 等报告类产物供排障。
        _purge_stale_eda_files(out_dir)
    payload: dict = {
        "status": (
            "FORMAT_VALIDATE_FAILED" if validate_failed
            else ("PASSED_NO_CLI_VALIDATION_SKIPPED" if validate_skipped else "PASSED")
        ),
        "exit_code": 2 if validate_failed else 0,
        "summary": report.summary(),
        "channel_b_mode": channel_b_mode,
        "channel_b_coverage": report.channel_b_coverage,
        "channel_b_degraded": report.channel_b_degraded,
        "report_path": str(report_path).replace("\\", "/"),
        "ir_path": str(ir_out).replace("\\", "/"),
        "audit_report": str(audit_html).replace("\\", "/"),
        # 校验失败时工程已被清理：置空 eprj3/manifest 指针，绝不指向已删除文件
        "eprj3": "" if validate_failed else str(build_res.paths.eprj3).replace("\\", "/"),
        "manifest": "" if validate_failed else str(build_res.paths.manifest).replace("\\", "/"),
    }
    if ingest_metrics:
        payload["ingest"] = ingest_metrics
    if validate_summary is not None:
        payload["format_validate"] = validate_summary
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    if validate_failed:
        raise typer.Exit(code=2)


# ---------------------------------------------------------------- verify 审计引擎


def _parse_container_rows(path: Path) -> tuple[list[tuple[dict, dict]], list[str]]:
    """解析容器行流并检查纯 LF 与末行无 `|` 红线。"""
    problems: list[str] = []
    raw = path.read_bytes()
    if b"\r" in raw:
        problems.append(f"{path.name} 包含 CRLF（容器红线要求纯 LF）")
    text = raw.decode("utf-8")
    if text.endswith("|"):
        problems.append(f"{path.name} 末行多出尾部 '|'（会触发 DATA_NOT_JSON）")
    rows: list[tuple[dict, dict]] = []
    for line_no, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        head_s, sep, body_s = line.partition("||")
        if not sep:
            problems.append(f"{path.name}:{line_no} 缺少 '||' 分隔符")
            continue
        rows.append((json.loads(head_s), json.loads(body_s.rstrip("|"))))
    return rows, problems


def _extract_device_meta_attrs(rows: list[tuple[dict, dict]]) -> dict[str, str]:
    in_device = False
    for h, b in rows:
        if h.get("type") == "DOCHEAD":
            in_device = b.get("docType") == "DEVICE"
        elif in_device and h.get("type") == "META":
            attrs = b.get("attributes")
            return dict(attrs) if isinstance(attrs, dict) else {}
    return {}


def _run_format_validate_bundle(files: list[Path]) -> dict:
    try:
        exe = detect_lceda_executable()
    except FileNotFoundError as exc:
        # 诚实语义（三审 H2c）：缺客户端绝不写 passed=True 混淆视听，
        # 显式标注 SKIPPED_NO_CLI 由调用方决定状态字段。
        return {
            "cli_available": False,
            "skipped": True,
            "status": "SKIPPED_NO_CLI",
            "warning": redact_text(str(exc)),
            "files": [],
        }

    results: list[dict] = []
    all_passed = True
    for p in files:
        res = format_validate(p, exe=exe)
        all_passed = all_passed and res.passed
        entry: dict = {
            "file": str(p).replace("\\", "/"),
            "passed": res.passed,
            "ok_top": res.ok_top,
            "ok_value": res.ok_value,
            "summary": res.summary,
            "problems": res.problems,
        }
        if res.stderr:
            entry["stderr"] = res.stderr
        if isinstance(res.raw, dict) and res.raw.get("error"):
            entry["error"] = res.raw.get("error")
        results.append(entry)
    return {"cli_available": True, "passed": all_passed, "files": results}


def _transform_pad_mil(
    hx: float,
    hy: float,
    px: float,
    py: float,
    *,
    angle_deg: float = 0.0,
    layer_id: int = 1,
) -> tuple[float, float]:
    """将封装局部焊盘坐标 (px, py) 经底层镜像与二维旋转 (Y-up CCW) 变换至 PCB 绝对坐标（mil）。"""
    lx = -px if layer_id == 2 else px
    ly = py
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    rx = lx * cos_a - ly * sin_a
    ry = lx * sin_a + ly * cos_a
    return (hx + rx, hy + ry)


def _merge_device_tier3_rules(
    key: str,
    pcb_dev_attrs: dict[str, str],
    sch_dev_attrs: dict[str, str],
) -> list[dict]:
    """无 manifest 回落时合并双端 DEVICE 扩展属性，防止单端篡改/缺失导致漏检。"""
    for src in (pcb_dev_attrs, sch_dev_attrs):
        raw = src.get(key)
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
    return []


def _audit_tier3_project(
    esch2_rows: list[tuple[dict, dict]],
    epcb2_rows: list[tuple[dict, dict]],
    manifest: dict | None,
) -> dict:
    """解析 .esch2 / .epcb2 坐标与元属性，执行 Tier 3 去耦距离与 Strapping 补充审计。"""
    sch_dev_attrs = _extract_device_meta_attrs(esch2_rows)
    pcb_dev_attrs = _extract_device_meta_attrs(epcb2_rows)

    # 汇总 Tier 3 规则（优先读 manifest，回落合并双端 DEVICE 扩展属性防单端缺失漏检）
    decoupling_rules: list[dict] = []
    strapping_rules: list[dict] = []
    if manifest and isinstance(manifest.get("tier3_metadata_audit"), list):
        for item in manifest["tier3_metadata_audit"]:
            if item.get("kind") == "DECOUPLING":
                decoupling_rules.append(item)
            elif item.get("kind") == "STRAPPING":
                strapping_rules.append(item)
    else:
        decoupling_rules = _merge_device_tier3_rules(TIER3_DECOUPLING_KEY, pcb_dev_attrs, sch_dev_attrs)
        strapping_rules = _merge_device_tier3_rules(TIER3_STRAPPING_KEY, pcb_dev_attrs, sch_dev_attrs)

    # 1. 元属性落地核对（双端 DEVICE + SCH_PAGE PinSeal.Tier3.Note）
    sch_notes = [
        b.get("value", "")
        for h, b in esch2_rows
        if h.get("type") == "ATTR" and b.get("key") == TIER3_NOTE_KEY
    ]
    metadata_checks = {
        "esch2_device_has_decoupling": (not decoupling_rules) or (TIER3_DECOUPLING_KEY in sch_dev_attrs),
        "epcb2_device_has_decoupling": (not decoupling_rules) or (TIER3_DECOUPLING_KEY in pcb_dev_attrs),
        "esch2_device_has_strapping": (not strapping_rules) or (TIER3_STRAPPING_KEY in sch_dev_attrs),
        "epcb2_device_has_strapping": (not strapping_rules) or (TIER3_STRAPPING_KEY in pcb_dev_attrs),
        "sch_page_has_tier3_note": (not (decoupling_rules or strapping_rules)) or bool(sch_notes),
    }

    # 2. 解析 PCB 封装焊盘局部坐标与全部 COMPONENT（支持旋转 angle 与底层 layerId==2 镜像）
    fp_pads_mil: dict[str, tuple[float, float]] = {}
    in_fp = False
    in_pcb = False
    pcb_components: dict[str, dict] = {}
    pcb_designators: dict[str, str] = {}
    for h, b in epcb2_rows:
        rtype = h.get("type")
        if rtype == "DOCHEAD":
            in_fp = b.get("docType") == "FOOTPRINT"
            in_pcb = b.get("docType") == "PCB"
        elif in_fp and rtype == "PAD":
            fp_pads_mil[str(b.get("num", ""))] = (float(b.get("centerX", 0.0)),
                                                  float(b.get("centerY", 0.0)))
        elif in_pcb and rtype == "COMPONENT":
            pcb_components[str(h.get("id", ""))] = b
        elif in_pcb and rtype == "ATTR" and b.get("key") == "Designator":
            pcb_designators[str(b.get("parentId", ""))] = str(b.get("value", ""))

    host_comp = next(
        (b for cid, b in pcb_components.items() if pcb_designators.get(cid, "").upper().startswith("U")),
        next(iter(pcb_components.values()), None),
    )
    cap_comps = [
        (pcb_designators.get(cid, cid), float(b.get("x", 0.0)), float(b.get("y", 0.0)))
        for cid, b in pcb_components.items()
        if pcb_designators.get(cid, "").upper().startswith("C")
    ]

    decoupling_findings: list[dict] = []
    tier3_failures: list[str] = []
    for rule in decoupling_rules:
        target_pins = [str(p) for p in rule.get("target_pins", [])]
        max_dist = float(rule.get("max_distance_mm", 0.0))
        if not cap_comps or host_comp is None:
            decoupling_findings.append({
                "target_pins": target_pins,
                "cap_value": rule.get("cap_value", ""),
                "max_distance_mm": max_dist,
                "status": "UNPLACED_TARGET",
                "note": "当前为单芯片建库验证工程，尚未放置外部去耦电容 C*；放板后 verify 将自动核算欧氏距离",
            })
            continue

        hx = float(host_comp.get("x", 0.0))
        hy = float(host_comp.get("y", 0.0))
        angle_deg = float(host_comp.get("angle", 0.0))
        layer_id = int(host_comp.get("layerId", 1))

        # 逐目标引脚分别核算最近电容（杜绝多边电源脚被单颗电容“一容顶全片”误判 PASS）
        per_pin: list[dict] = []
        for pin in (target_pins or [""]):
            if pin in fp_pads_mil:
                px, py = fp_pads_mil[pin]
                ax, ay = _transform_pad_mil(hx, hy, px, py, angle_deg=angle_deg, layer_id=layer_id)
            else:
                ax, ay = hx, hy

            best_dist_mm = float("inf")
            best_cap = ""
            for cap_desig, cx, cy in cap_comps:
                d_mm = mil_to_mm(math.hypot(cx - ax, cy - ay))
                if d_mm < best_dist_mm:
                    best_dist_mm = d_mm
                    best_cap = cap_desig

            pin_ok = best_dist_mm <= max_dist
            per_pin.append({
                "pin": pin,
                "nearest_cap": best_cap,
                "measured_distance_mm": round(best_dist_mm, 3),
                "passed": pin_ok,
            })
            if not pin_ok:
                tier3_failures.append(
                    f"TIER3_DECOUPLING_DISTANCE_EXCEEDED: pin={pin} 最近电容 {best_cap} "
                    f"距离 {best_dist_mm:.2f}mm > 上限 {max_dist:.2f}mm"
                )

        worst = max(per_pin, key=lambda item: item["measured_distance_mm"])
        rule_ok = all(item["passed"] for item in per_pin)
        decoupling_findings.append({
            "target_pins": target_pins,
            "cap_value": rule.get("cap_value", ""),
            "max_distance_mm": max_dist,
            "nearest_cap": worst["nearest_cap"],
            "measured_distance_mm": worst["measured_distance_mm"],
            "per_pin": per_pin,
            "status": "PASS" if rule_ok else "FAIL",
        })

    # 3. Strapping 原理图审计（核对 DEVICE/注释落盘及是否放置外部上下拉电阻 R*）
    sch_designators = [
        str(b.get("value", ""))
        for h, b in esch2_rows
        if h.get("type") == "ATTR" and b.get("key") == "Designator"
    ]
    pull_resistors = [d for d in sch_designators if d.upper().startswith("R")]
    strapping_findings: list[dict] = []
    for rule in strapping_rules:
        pin_name = str(rule.get("pin_name", ""))
        pin_num = str(rule.get("pin_number", ""))
        in_note = any(
            pin_name in n or re.search(rf"#{re.escape(str(pin_num))}(?!\d)", n)
            for n in sch_notes
        )
        if not (metadata_checks["esch2_device_has_strapping"] and in_note):
            status = "MISSING_ANNOTATION"
            tier3_failures.append(f"TIER3_STRAPPING_UNANNOTATED: {pin_name}#{pin_num}")
        elif pull_resistors:
            status = "VERIFIED"
        else:
            status = "ANNOTATED_PENDING_BOARD_SCH"
        strapping_findings.append({
            "pin_number": pin_num,
            "pin_name": pin_name,
            "default_state": rule.get("default_state", ""),
            "pull_resistor_ohm": rule.get("pull_resistor_ohm"),
            "status": status,
        })

    if not all(metadata_checks.values()):
        missing_keys = [k for k, ok in metadata_checks.items() if not ok]
        tier3_failures.append(f"TIER3_METADATA_MISSING: {missing_keys}")

    return {
        "passed": len(tier3_failures) == 0,
        "metadata_checks": metadata_checks,
        "decoupling": decoupling_findings,
        "strapping": strapping_findings,
        "failures": tier3_failures,
    }


def _resolve_project_paths(eprj3_or_dir: Path) -> tuple[Path, Path, Path, Path, Path]:
    target = Path(eprj3_or_dir)
    if target.is_file():
        project_dir = target.parent
        eprj3_file = target
    elif target.is_dir():
        project_dir = target
        eprj3_candidates = sorted(project_dir.glob("*.eprj3"))
        if not eprj3_candidates:
            raise FileNotFoundError(f"目录下未找到 .eprj3 工程描述符: {project_dir}")
        eprj3_file = eprj3_candidates[0]
    else:
        raise FileNotFoundError(f"工程路径不存在: {target}")

    esch2 = project_dir / "sch" / "Schematic1" / "P1.esch2"
    ecfg = project_dir / "sch" / "Schematic1" / "Schematic1.ecfg"
    epcb2 = project_dir / "pcb" / "PCB1.epcb2"
    for p in (esch2, ecfg, epcb2):
        if not p.is_file():
            raise FileNotFoundError(f"缺少必需的工程容器文件: {p}")
    return project_dir, eprj3_file, esch2, ecfg, epcb2


def _resolve_vlm_config(cfg_a: LLMConfig) -> LLMConfig:
    """显式传 --use-vlm 时的配置解析：优先 PINSEAL_VLM_*，仅配模型名时复用主 Key，均未配则报错。"""
    vlm_key = os.environ.get("PINSEAL_VLM_API_KEY", "").strip()
    vlm_model = os.environ.get("PINSEAL_VLM_MODEL", "").strip()
    vlm_base = os.environ.get("PINSEAL_VLM_BASE_URL", "").strip() or None
    if not vlm_key and not vlm_model:
        raise MissingApiKeyError(
            "已指定 --use-vlm，但未配置 PINSEAL_VLM_MODEL 或 PINSEAL_VLM_API_KEY 环境变量"
        )
    return LLMConfig(
        api_key=vlm_key or cfg_a.api_key,
        model=vlm_model or cfg_a.model,
        base_url=vlm_base or (None if vlm_key else cfg_a.base_url),
    )


# ---------------------------------------------------------------- CLI 子命令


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


@app.command("build-from-ir")
def build_from_ir(
    ir: Annotated[Path, typer.Option("--ir", help="ChipSpecIR JSON 文件路径")],
    out: Annotated[Path, typer.Option("--out", help="输出工程目录")],
    truth: Annotated[Path | None, typer.Option("--truth", help="可选原厂真值 JSON / CubeMX XML")] = None,
    resolve: Annotated[Path | None, typer.Option("--resolve", help="L2 人工签字裁决文件 adjudications.json")] = None,
    layers: Annotated[int, typer.Option("--layers", help="目标板层数（2 / 4 / 6）")] = 4,
    density: Annotated[str | None, typer.Option("--density", help="覆盖 IPC-7351B 密度等级（A / B / C）")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="仅校验与求解，不生成 .eprj3 文件")] = False,
    validate: Annotated[bool, typer.Option("--validate", help="生成后自动调用 lceda-pro format validate")] = False,
) -> None:
    """离线零费用复现模式：从 ChipSpecIR JSON 直接求解、熔断并生成 .eprj3 工程。"""
    board_layers = _parse_layers(layers)
    density_level = _parse_density(density) if density is not None else None
    try:
        chip = ChipSpecIR.model_validate_json(Path(ir).read_text(encoding="utf-8"))
        truth_table = load_ground_truth(truth) if truth is not None else None
        adjudications = _load_adjudications(resolve)
    except (ValidationError, ValueError, TypeError, json.JSONDecodeError) as exc:
        _emit_validation_halt(out, f"输入 IR 或裁决文件校验失败：{_format_validation_error(exc)}")
        return
    _run_verified_build(
        chip,
        out,
        board_layers=board_layers,
        density_level=density_level,
        truth=truth_table,
        adjudications=adjudications,
        dry_run=dry_run,
        validate=validate,
        # 四审 #7（用户拍板）：离线 build-from-ir 一律豁免通道 B 覆盖率门禁，
        # 并以 CHANNEL_B_OFFLINE INFO 标注"离线/未经提取验证"；--truth 的 V3
        # 真值比对（含电源冲突 L1）不受影响，照常执行。
        channel_b_mode="offline_ir",
    )


@app.command()
def build(
    pdf: Annotated[Path, typer.Option("--pdf", help="原厂芯片 Datasheet PDF 路径")],
    chip: Annotated[str, typer.Option("--chip", help="目标芯片型号，如 STM32G431CBT6")],
    package: Annotated[str, typer.Option("--package", help="封装代号提示，如 LQFP-48 / QFN-56")],
    out: Annotated[Path, typer.Option("--out", help="输出工程目录")],
    truth: Annotated[Path | None, typer.Option("--truth", help="可选原厂真值 JSON / CubeMX XML")] = None,
    resolve: Annotated[Path | None, typer.Option("--resolve", help="L2 人工签字裁决文件 adjudications.json")] = None,
    layers: Annotated[int, typer.Option("--layers", help="目标板层数（2 / 4 / 6）")] = 4,
    density: Annotated[str, typer.Option("--density", help="IPC-7351B 密度等级（A / B / C）")] = "B",
    dry_run: Annotated[bool, typer.Option("--dry-run", help="仅定位/提取/校验，不生成 .eprj3")] = False,
    use_vlm: Annotated[bool, typer.Option("--use-vlm", help="启用 VLM 粗粒度通道 B（需配置 PINSEAL_VLM_*）")] = False,
    validate: Annotated[bool, typer.Option("--validate", help="生成后自动调用 lceda-pro format validate")] = False,
) -> None:
    """端到端建库：Datasheet PDF → 定向定位 → 异构双通道提取 → 三级熔断 → .eprj3 工程。"""
    board_layers = _parse_layers(layers)
    density_level = _parse_density(density)

    try:
        adjudications = _load_adjudications(resolve)
    except (ValidationError, ValueError, TypeError, json.JSONDecodeError) as exc:
        _emit_validation_halt(out, f"裁决文件解析失败：{_format_validation_error(exc)}")
        return

    try:
        cfg_a = LLMConfig.from_env(prefix="PINSEAL_", required=True)
        assert cfg_a is not None
        cfg_vlm = _resolve_vlm_config(cfg_a) if use_vlm else None
    except MissingApiKeyError as exc:
        typer.echo(json.dumps({"status": "CONFIG_ERROR", "error": redact_text(str(exc))},
                              ensure_ascii=False, indent=2), err=True)
        raise typer.Exit(code=1) from exc

    client_a = OpenAICompatibleClient(cfg_a)
    cfg_b = LLMConfig.from_env(prefix="PINSEAL_CHANNEL_B_", required=False)
    client_b = OpenAICompatibleClient(cfg_b) if cfg_b is not None else None
    client_vlm = OpenAICompatibleClient(cfg_vlm) if cfg_vlm is not None else None

    try:
        if use_vlm:
            # 临时目录渲染 VLM 图片，退出自动清理，绝不污染 --out
            with tempfile.TemporaryDirectory(prefix="pinseal_vlm_") as tmp_img_dir:
                ingest_res = extract_chip_spec_from_pdf(
                    pdf,
                    client_a,
                    chip_name=chip,
                    package_name=package,
                    density_level=density_level,
                    truth_path=truth,
                    channel_b_client=client_b,
                    vlm_client=client_vlm,
                    image_dir=Path(tmp_img_dir),
                )
        else:
            ingest_res = extract_chip_spec_from_pdf(
                pdf,
                client_a,
                chip_name=chip,
                package_name=package,
                density_level=density_level,
                truth_path=truth,
                channel_b_client=client_b,
                vlm_client=None,
                image_dir=None,
            )
    except (ValidationError, ValueError, RuntimeError) as exc:
        _emit_validation_halt(
            out,
            f"PDF 提取或 Schema 校验失败：{_format_validation_error(exc)}",
            code="INGEST_EXTRACTION_ERROR",
        )
        return

    _run_verified_build(
        ingest_res.chip,
        out,
        board_layers=board_layers,
        density_level=density_level,
        truth=ingest_res.truth_table,
        adjudications=adjudications,
        dry_run=dry_run,
        validate=validate,
        channel_b_mode=ingest_res.channel_b_mode,
        ingest_metrics=ingest_res.metrics_summary(),
        vlm_coarse=ingest_res.vlm_coarse,
    )


@app.command()
def verify(
    eprj3: Annotated[Path, typer.Option("--eprj3", help=".eprj3 工程目录或 .eprj3 文件路径")],
    rules: Annotated[Path | None, typer.Option("--rules", help="rules_manifest.json 路径（缺省自动探测）")] = None,
    skip_cli: Annotated[bool, typer.Option("--skip-cli", help="跳过 lceda-pro format validate（纯离线 Tier 3 审计）")] = False,
    drc: Annotated[bool, typer.Option("--drc", help="额外运行 lceda-pro headless DRC 复核")] = False,
) -> None:
    """校验生成的 .eprj3 工程：容器卫生 + lceda-pro format validate + Tier 3 补充审计。"""
    try:
        project_dir, eprj3_file, esch2, ecfg, epcb2 = _resolve_project_paths(eprj3)
        manifest_path = rules if rules is not None else (project_dir / "rules_manifest.json")
        manifest = (
            json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest_path.is_file()
            else None
        )
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        typer.echo(json.dumps({
            "status": "FAILED",
            "exit_code": 2,
            "error": redact_text(str(exc)),
        }, ensure_ascii=False, indent=2))
        raise typer.Exit(code=2) from exc

    esch2_rows, sch_hygiene = _parse_container_rows(esch2)
    _, ecfg_hygiene = _parse_container_rows(ecfg)
    epcb2_rows, pcb_hygiene = _parse_container_rows(epcb2)
    hygiene_problems = [*sch_hygiene, *ecfg_hygiene, *pcb_hygiene]

    cli_report = (
        {
            "cli_available": False,
            "skipped": True,
            "status": "SKIPPED_NO_CLI",
            "warning": "显式 --skip-cli：跳过 lceda-pro format validate（纯离线 Tier 3 审计）",
            "files": [],
        }
        if skip_cli
        else _run_format_validate_bundle([esch2, ecfg, epcb2])
    )
    tier3_report = _audit_tier3_project(esch2_rows, epcb2_rows, manifest)

    drc_report: dict | None = None
    if drc and not skip_cli:
        desc = json.loads(eprj3_file.read_text(encoding="utf-8"))
        pcbs = desc.get("profile", {}).get("pcbs", {})
        pcb_uuid = next(iter(pcbs.keys()), "")
        if pcb_uuid:
            drc_res = run_headless_drc(eprj3_file, pcb_uuid=pcb_uuid)
            drc_report = {
                "closed": drc_res.closed,
                "rules_name": drc_res.rules_name,
                "diff_pairs": drc_res.diff_pairs,
                "drc_items": len(drc_res.drc) if isinstance(drc_res.drc, list) else drc_res.drc,
                "readback_problems": drc_res.readback_problems,
            }

    cli_skipped = bool(cli_report.get("skipped")) and cli_report.get("passed") is None
    overall_failed = (
        bool(hygiene_problems)
        or (cli_report.get("passed") is False)
        or (not tier3_report.get("passed"))
        or (drc_report is not None and bool(drc_report.get("readback_problems")))
    )
    output: dict = {
        # 三审 H2c：缺客户端且未显式 --skip-cli 时，诚实输出 SKIPPED_NO_CLI（exit 0
        # 不阻断离线流程），绝不写 passed=True 混淆「已通过真机校验」的事实；
        # 真实失败（hygiene/tier3/CLI/DRC）始终 FAILED 优先。
        "status": (
            "FAILED" if overall_failed
            else ("SKIPPED_NO_CLI" if cli_skipped else "PASSED")
        ),
        "exit_code": 2 if overall_failed else 0,
        "eprj3": str(eprj3_file).replace("\\", "/"),
        "container_hygiene": {"passed": not hygiene_problems, "problems": hygiene_problems},
        "format_validate": cli_report,
        "tier3_audit": tier3_report,
    }
    if drc_report is not None:
        output["headless_drc"] = drc_report
    typer.echo(json.dumps(output, ensure_ascii=False, indent=2))
    if overall_failed:
        raise typer.Exit(code=2)


# 供外部脚本/测试直接复用（避免循环导入）
__all__ = ["app", "expected_from_inject"]


if __name__ == "__main__":  # pragma: no cover
    app()
