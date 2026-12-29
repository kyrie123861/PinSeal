"""单文件零外链交互式 HTML 审查报告生成器（Phase 5）。

特性（PROJECT_STATE Phase 5）：
- 100% 单文件自包含，零外部 CDN/字体/CSS/JS 引用，断网离线打开零报错；
- 支持 **PASSED / REVIEW_REQUIRED / HARD_HALTED** 全状态渲染（L1/L2 熔断时同样产出红牌/黄牌报告，
  同时严守不落盘脏 `.eprj3` 红线）；
- 使用 Jinja2 ``autoescape=True`` 防止特殊字符破坏 DOM/SVG。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from pinseal.models import ChipSpecIR, FootprintGeom, SymbolGeom, VerificationReport
from pinseal.report.svg_render import render_footprint_svg, render_symbol_svgs
from pinseal.verifier.truth_adapters import TruthTable

_TEMPLATE_DIR = Path(__file__).parent / "templates"

_ENV = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml", "j2"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _pin_sort_key(pin_num: str) -> tuple[int, int | str]:
    s = pin_num.strip()
    return (0, int(s)) if s.isdigit() else (1, s)


def _format_issue_text(item: dict[str, Any]) -> str:
    base = f"[{item['code']}] {item['message']}"
    detail = (item.get("detail") or "").strip()
    return f"{base} {detail}" if detail else base


def _pin_audit_rows(
    chip: ChipSpecIR,
    report: VerificationReport,
    truth: TruthTable | None,
) -> list[dict[str, Any]]:
    issues_by_pin: dict[str, list[dict[str, Any]]] = {}
    v2_missing_candidates: set[str] = set()
    for issue in report.issues:
        if issue.subject:
            for token in issue.subject.split(","):
                t = token.strip()
                if t:
                    issues_by_pin.setdefault(t, []).append({
                        "severity": issue.severity,
                        "code": issue.code,
                        "message": issue.message,
                        "detail": issue.detail or "",
                    })
                    if issue.code in ("V2_PIN_MISSING_OR_DUPLICATE", "V3_RULE_PIN_UNKNOWN"):
                        v2_missing_candidates.add(t)

    present_numbers: set[str] = set()
    rows: list[dict[str, Any]] = []
    for pin in chip.pin_table.pins:
        pnum = pin.number.strip()
        present_numbers.add(pnum)
        truth_pin = truth.get(pnum) if truth else None
        pin_issues = issues_by_pin.get(pnum, [])
        if any(i["severity"] == "ERROR" for i in pin_issues):
            status = "ERROR"
        elif any(i["severity"] == "REVIEW_REQUIRED" for i in pin_issues):
            status = "REVIEW"
        elif any(i["severity"] == "WARNING" for i in pin_issues):
            status = "WARNING"
        elif any(
            i["severity"] == "INFO" and "已人工裁决放行" in f"{i['message']} {i['detail']}"
            for i in pin_issues
        ):
            status = "RESOLVED"
        else:
            status = "OK"

        is_power = pin.electrical_type in ("POWER_IN", "POWER_OUT", "GND")
        is_special = pin.electrical_type in ("BOOT_STRAP", "CLOCK") or bool(pin.strapping_note)
        rows.append({
            "number": pnum,
            "name": pin.name,
            "electrical_type": pin.electrical_type,
            "bank": pin.bank,
            "truth_name": truth_pin.name if truth_pin is not None else "—",
            "status": status,
            "issues_text": "; ".join(_format_issue_text(i) for i in pin_issues),
            "alt_functions": ", ".join(pin.alt_functions) if pin.alt_functions else "—",
            "evidence_page": pin.evidence_page,
            "is_power": is_power,
            "is_special": is_special,
            "has_conflict": status in ("ERROR", "REVIEW"),
        })

    # 将真值表或 V2/V3 报错涉及、但缺失于 pin_table.pins 的脚号补入核对表（确保“仅看冲突”可见）
    missing_nums: set[str] = set(v2_missing_candidates) - present_numbers
    if truth is not None:
        missing_nums.update(set(truth.keys()) - present_numbers)

    for mnum in sorted(missing_nums, key=_pin_sort_key):
        truth_pin = truth.get(mnum) if truth else None
        pin_issues = issues_by_pin.get(mnum, [])
        issues_text = (
            "; ".join(_format_issue_text(i) for i in pin_issues)
            if pin_issues
            else "[V2_PIN_MISSING_OR_DUPLICATE] 该脚存在于真值表但缺失于提取引脚清单"
        )
        rows.append({
            "number": mnum,
            "name": "<MISSING>",
            "electrical_type": "—",
            "bank": "—",
            "truth_name": truth_pin.name if truth_pin is not None else "—",
            "status": "ERROR",
            "issues_text": issues_text,
            "alt_functions": "—",
            "evidence_page": None,
            "is_power": False,
            "is_special": False,
            "has_conflict": True,
        })

    return rows


def _rules_sections(chip: ChipSpecIR, manifest: dict | None, footprint: FootprintGeom | None) -> dict[str, Any]:
    if manifest is not None:
        return {
            "tier1": manifest.get("tier1_native_drc", []),
            "tier2": manifest.get("tier2_geometry", []),
            "tier3": manifest.get("tier3_metadata_audit", []),
            "notes": manifest.get("notes", []),
        }
    rules = chip.rules
    tier1 = [
        *[{"kind": "TRACK", "name": f"{r.net_pattern}_TRACK", "net": r.net_pattern,
           "min_width_mm": r.min_width_mm, "default_width_mm": r.default_width_mm,
           "max_current_a": r.max_current_a, "evidence_page": r.evidence_page, "quote": r.quote}
          for r in rules.power_track_rules],
        *[{"kind": "DIFFER_ENTAIL", "name": r.pair_name, "pair": r.pair_name,
           "impedance_ohm": r.impedance_ohm, "trace_width_mm": r.trace_width_mm,
           "spacing_mm": r.spacing_mm, "max_skew_mm": r.max_skew_mm,
           "pos_net": r.pos_pin, "neg_net": r.neg_pin,
           "evidence_page": r.evidence_page, "quote": r.quote}
          for r in rules.diff_pair_rules],
        *[{"kind": "REGION_PROHIBIT", "zone_name": r.zone_name, "clearance_mm": r.clearance_mm,
           "prohibit_types": r.prohibit_types, "anchor_pins": r.anchor_pins,
           "evidence_page": r.evidence_page, "quote": r.quote}
          for r in rules.keepout_rules],
    ]
    tier2 = (
        [
            {"kind": "STENCIL_APERTURES", "count": len(footprint.stencil_apertures),
             "summary": dict(footprint.stencil_summary)},
            {"kind": "THERMAL_VIAS", "count": len(footprint.thermal_vias),
             "mode": footprint.via_in_pad_mode, "board_layers": footprint.board_layers},
        ]
        if footprint is not None
        else []
    )
    tier3 = [
        *[{"kind": "DECOUPLING", "target_pins": r.target_pins, "cap_value": r.cap_value,
           "max_distance_mm": r.max_distance_mm, "evidence_page": r.evidence_page}
          for r in rules.decoupling_rules],
        *[{"kind": "STRAPPING", "pin_number": r.pin_number, "pin_name": r.pin_name,
           "default_state": r.default_state, "pull_resistor_ohm": r.pull_resistor_ohm,
           "evidence_page": r.evidence_page}
          for r in rules.strapping_rules],
    ]
    return {
        "tier1": tier1,
        "tier2": tier2,
        "tier3": tier3,
        "notes": [
            (
                "Tier 1 规则直写 .epcb2/.ecfg 进入嘉立创原生 DRC；Tier 2 几何实体落盘；"
                "Tier 3（去耦距离/Strapping）写双端 DEVICE 元属性与原理图注释，由 pinseal verify 补充审计。"
            ),
        ],
    }


def render_audit_report_html(
    chip: ChipSpecIR,
    report: VerificationReport,
    *,
    footprint: FootprintGeom | None = None,
    symbol: SymbolGeom | None = None,
    truth: TruthTable | None = None,
    manifest: dict | None = None,
    format_validate_summary: dict | None = None,
    channel_b_mode: str = "offline_ir",
    board_layers: int = 4,
    ingest_metrics: dict | None = None,
) -> str:
    """渲染单文件自包含交互式 HTML 审查报告字符串（零外链）。"""
    fp_svg = Markup(render_footprint_svg(footprint)) if footprint is not None else None
    sym_units = (
        [{**item, "svg": Markup(item["svg"])} for item in render_symbol_svgs(symbol)]
        if symbol is not None
        else []
    )

    if report.hard_halted:
        gate_state = "HARD_HALTED"
        gate_label = "L1 硬熔断 · 禁止落盘 .eprj3 (Exit Code 2)"
    elif report.needs_review:
        gate_state = "REVIEW_REQUIRED"
        gate_label = "L2 软熔断 · 待人工签字裁决 (Exit Code 3)"
    else:
        gate_state = "PASSED"
        gate_label = "零容错校验通过 · 工程已放行 (Exit Code 0)"

    counts = {
        "ERROR": sum(1 for i in report.issues if i.severity == "ERROR"),
        "REVIEW_REQUIRED": sum(1 for i in report.issues if i.severity == "REVIEW_REQUIRED"),
        "WARNING": sum(1 for i in report.issues if i.severity == "WARNING"),
        "INFO": sum(1 for i in report.issues if i.severity == "INFO"),
    }

    template = _ENV.get_template("audit_report.html.j2")
    return template.render(
        chip=chip,
        report=report,
        gate_state=gate_state,
        gate_label=gate_label,
        counts=counts,
        footprint=footprint,
        footprint_svg=fp_svg,
        symbol_units=sym_units,
        pin_rows=_pin_audit_rows(chip, report, truth),
        rules_sections=_rules_sections(chip, manifest, footprint),
        format_validate=format_validate_summary,
        channel_b_mode=channel_b_mode,
        board_layers=board_layers,
        ingest_metrics=ingest_metrics,
    )


def write_audit_report_html(
    out_path: Path,
    chip: ChipSpecIR,
    report: VerificationReport,
    **kwargs: Any,
) -> Path:
    """生成并写出单文件自包含 `audit_report.html`（UTF-8 纯 LF）。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    html_text = render_audit_report_html(chip, report, **kwargs)
    out_path.write_text(html_text, encoding="utf-8", newline="\n")
    return out_path


def render_validation_halt_html(
    report: VerificationReport,
    *,
    code: str = "IR_VALIDATION_ERROR",
) -> str:
    """渲染输入 Schema / 解析阶段即触发 L1 硬熔断的红牌审查看板（100% 零外链）。"""
    template = _ENV.get_template("validation_halt_report.html.j2")
    return template.render(
        report=report,
        code=code,
        gate_label="L1 硬熔断 · 输入 Schema / 提取校验失败 (Exit Code 2)",
    )


def write_validation_halt_html(
    out_path: Path,
    report: VerificationReport,
    *,
    code: str = "IR_VALIDATION_ERROR",
) -> Path:
    """写出 Schema 校验失败路径的红牌 `audit_report.html`（UTF-8 纯 LF，零脏工程文件）。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    html_text = render_validation_halt_html(report, code=code)
    out_path.write_text(html_text, encoding="utf-8", newline="\n")
    return out_path
