"""单文件零外链交互式 HTML 审查报告生成器（浅色工程风改版）。

特性（PROJECT_STATE Phase 5 + 2026-12-30 表现层改版）：
- 100% 单文件自包含，零外部 CDN/字体/CSS/JS 引用，断网离线打开零报错；
- 支持 **PASSED / REVIEW_REQUIRED / HARD_HALTED** 全状态渲染（L1/L2 熔断时同样产出
  红牌/黄牌报告，同时严守不落盘脏 ``.eprj3`` 红线）；
- 三栏工程骨架（校验通道 / 结论+封装图 / 参数+冲突明细+日志）的数据全部由真实
  IR / VerificationReport / FootprintGeom / format_validate 摘要派生，缺数据的项
  显示"未执行"或直接不显示，绝不编造；
- 使用 Jinja2 ``autoescape=True`` 防止特殊字符破坏 DOM/SVG。
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape

from pinseal.models import (
    ChipSpecIR,
    FootprintGeom,
    SymbolGeom,
    VerificationReport,
    is_dim_missing_or_nonpositive,
)
from pinseal.report.svg_render import render_footprint_svg, render_symbol_svgs
from pinseal.solvers.stencil_thermal import (
    AREA_RATIO_MIN,
    ASPECT_RATIO_MIN,
    COVERAGE_MAX,
    COVERAGE_MIN,
)
from pinseal.verifier.cross_check import SOLDER_BRIDGE_ERROR_MM, SOLDER_BRIDGE_WARN_MM
from pinseal.verifier.truth_adapters import TruthTable

_TEMPLATE_DIR = Path(__file__).parent / "templates"

# P2：看板按 missing_fields 动态标注来源使用的字段中文名（与
# pinseal.ingest.reconcile_vlm_ocr.FIELD_LABELS 保持一致；本地定义避免 report → ingest 依赖）
_VLM_FIELD_LABELS: dict[str, str] = {
    "epad_x": "EPAD 宽 D2",
    "epad_y": "EPAD 长 E2",
    "lead_width": "引脚宽 b",
    "lead_length": "引脚长 L",
    "body_x": "本体宽 D",
    "body_y": "本体长 E",
    "span_x": "跨距 X",
    "span_y": "跨距 Y",
}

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
    def _r_prov(r: object) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k in ("source_file", "source_kind", "quote_sha256"):
            v = getattr(r, k, None)
            if v:
                out[k] = v
        return out

    rules = chip.rules
    tier1 = [
        *[{"kind": "TRACK", "name": f"{r.net_pattern}_TRACK", "net": r.net_pattern,
           "min_width_mm": r.min_width_mm, "default_width_mm": r.default_width_mm,
           "max_current_a": r.max_current_a,
           "spec_scope": r.spec_scope or ("width_only" if r.max_current_a is None else "width_and_current"),
           "net_match_status": r.net_match_status or "matched",
           "evidence_page": r.evidence_page, "quote": r.quote,
           **_r_prov(r)}
          for r in rules.power_track_rules],
        *[{"kind": "DIFFER_ENTAIL", "name": r.pair_name, "pair": r.pair_name,
           "impedance_ohm": r.impedance_ohm, "trace_width_mm": r.trace_width_mm,
           "spacing_mm": r.spacing_mm, "max_skew_mm": r.max_skew_mm,
           "pos_net": r.pos_pin, "neg_net": r.neg_pin,
           "evidence_page": r.evidence_page, "quote": r.quote, **_r_prov(r)}
          for r in rules.diff_pair_rules],
        *[{"kind": "REGION_PROHIBIT", "zone_name": r.zone_name, "clearance_mm": r.clearance_mm,
           "prohibit_types": r.prohibit_types, "anchor_pins": r.anchor_pins,
           "evidence_page": r.evidence_page, "quote": r.quote, **_r_prov(r)}
          for r in rules.keepout_rules],
    ]
    tier2 = (
        [
            {"kind": "STENCIL_APERTURES", "count": len(footprint.stencil_apertures),
             "summary": dict(footprint.stencil_summary)},
            {"kind": "THERMAL_VIAS", "count": len(footprint.thermal_vias),
             "mode": footprint.via_in_pad_mode, "board_layers": footprint.board_layers,
             **(
                 {"evidence_page": rules.thermal_via_rule.evidence_page,
                  "quote": rules.thermal_via_rule.quote,
                  **_r_prov(rules.thermal_via_rule)}
                 if rules.thermal_via_rule is not None
                 else {}
             )},
        ]
        if footprint is not None
        else []
    )
    tier3 = [
        *[{"kind": "DECOUPLING", "target_pins": r.target_pins, "cap_value": r.cap_value,
           "max_distance_mm": r.max_distance_mm, "evidence_page": r.evidence_page,
           "quote": r.quote, **_r_prov(r)}
          for r in rules.decoupling_rules],
        *[{"kind": "STRAPPING", "pin_number": r.pin_number, "pin_name": r.pin_name,
           "default_state": r.default_state, "pull_resistor_ohm": r.pull_resistor_ohm,
           "evidence_page": r.evidence_page, "quote": r.quote, **_r_prov(r)}
          for r in rules.strapping_rules],
        *[{"kind": "LAYOUT_GUIDELINE", "domain": r.domain, "topic": r.topic,
           "value": r.value, "unit": r.unit,
           "evidence_page": r.evidence_page, "quote": r.quote, **_r_prov(r)}
          for r in rules.layout_guidelines],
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


# ---------------------------------------------------------------- 浅色工程风上下文派生


def _err_codes(report: VerificationReport, *prefixes: str) -> set[str]:
    """收集指定前缀的 ERROR 问题码。"""
    return {
        i.code for i in report.issues
        if i.severity == "ERROR" and i.code.startswith(tuple(prefixes))
    }


def min_gap_pair(fp: FootprintGeom) -> tuple[tuple[str, str], float] | None:
    """实算外围焊盘同排（中心同行/同列）相邻对的边到边最小间隙（与 cross_check V5 同口径）。

    仅比较中心严格同行/同列的焊盘对（跨侧对角对为矩形近似伪影，排除）。
    返回 ``(("脚号1", "脚号2"), 间隙mm)``；不足 2 颗时返回 None。
    """
    outer = [p for p in fp.pads if not p.is_exposed_pad]
    if len(outer) < 2:
        return None
    best = (float("inf"), None, None)
    for i in range(len(outer)):
        a = outer[i]
        for j in range(i + 1, len(outer)):
            b = outer[j]
            dx_c = abs(b.center_x_mm - a.center_x_mm)
            dy_c = abs(b.center_y_mm - a.center_y_mm)
            if dx_c > 1e-6 and dy_c > 1e-6:
                continue
            dx = max(0.0, dx_c - (a.width_mm + b.width_mm) / 2)
            dy = max(0.0, dy_c - (a.height_mm + b.height_mm) / 2)
            gap = math.hypot(dx, dy)
            if gap < best[0]:
                best = (gap, a.number.strip(), b.number.strip())
    if best[1] is None:
        return None
    return ((best[1], best[2]), round(best[0], 4))


def _extract_manual_epad_info(
    report: VerificationReport,
    manual_epad_info: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """提取 EPAD 人工补填审计信息（显式传入优先，否则从已放行的 V4_EPAD_DIMS_MISSING INFO 解析）。"""
    if manual_epad_info:
        return manual_epad_info
    for issue in report.issues:
        if issue.code in ("V4_EPAD_DIMS_MISSING", "V4_EPAD_MANUAL_FILL_CARRIED") and issue.severity == "INFO":
            detail = issue.detail or ""
            if "已人工补填放行" in detail:
                m_rev = re.search(r"签字：([^；］]+)", detail)
                m_src = re.search(r"来源：([^；］]+)", detail)
                return {
                    "reviewer": m_rev.group(1).strip() if m_rev else "",
                    "source": m_src.group(1).strip() if m_src else "",
                }
    return None


def _sidebar_checks(
    chip: ChipSpecIR,
    report: VerificationReport,
    footprint: FootprintGeom | None,
    truth: TruthTable | None,
    *,
    manual_epad_info: dict[str, Any] | None = None,
    vlm_ocr_audit: Any = None,
) -> list[dict[str, str]]:
    """左栏「校验通道」行：状态灯 + 检查名 + 等宽数值。缺数据的检查显示"未执行"，绝不冒充通过。"""
    checks: list[dict[str, str]] = []
    v1v2_err = _err_codes(report, "V1_", "V2_")

    # 引脚完整性
    expected_total = chip.package.pin_count + (1 if chip.package.has_exposed_pad else 0)
    checks.append({
        "label": "引脚完整性",
        "value": f"{len(chip.pin_table.pins)}/{expected_total}",
        "status": "fail" if v1v2_err else "ok",
    })

    # 双通道一致（覆盖率 / L2 普通 IO 拼写差异；offline_ir 豁免模式无差异时显示"未执行"）
    io_diff_reviews = [
        i for i in report.issues
        if i.code == "V3_IO_NAME_DIFF" and i.severity == "REVIEW_REQUIRED"
    ]
    if report.channel_b_coverage is not None:
        cov = report.channel_b_coverage
        degraded_issue = any(
            i.code == "V3_CHANNEL_B_DEGRADED" and i.severity == "REVIEW_REQUIRED"
            for i in report.issues
        )
        if degraded_issue or io_diff_reviews:
            status = "review"
        elif report.channel_b_degraded:
            status = "warn"
        else:
            status = "ok"
        checks.append({
            "label": "双通道一致",
            "value": f"{cov:.2f}",
            "status": status,
        })
    elif io_diff_reviews:
        checks.append({
            "label": "双通道一致",
            "value": f"{len(io_diff_reviews)} DIFF",
            "status": "review",
        })
    elif report.channel_b_mode == "vlm_coarse":
        checks.append({"label": "双通道一致", "value": "粗检", "status": "off"})
    else:
        checks.append({"label": "双通道一致", "value": "未执行", "status": "off"})

    # 电源极性（V3 电源/真值冲突核对仅在提供真值表时执行）
    v3_err = _err_codes(report, "V3_")
    if truth is not None:
        power_err = "V3_POWER_OR_TRUTH_CONFLICT" in v3_err
        checks.append({
            "label": "电源极性",
            "value": "FAIL" if power_err else "PASS",
            "status": "fail" if power_err else "ok",
        })
    else:
        checks.append({"label": "电源极性", "value": "未执行", "status": "off"})

    # 焊盘间隙（IPC 求解后实算，与 cross_check V5 同口径取最保守值；几何未求解 = 未执行）
    if footprint is not None:
        reported_gap = footprint.calc_trace.get("pad_gap_mm")
        pair_res = min_gap_pair(footprint)
        measured_gap = pair_res[1] if pair_res is not None else None
        gap_candidates = [
            g for g in (reported_gap, measured_gap)
            if isinstance(g, (int, float)) and not isinstance(g, bool)
        ]
        if gap_candidates:
            actual_gap = min(gap_candidates)
            if actual_gap < SOLDER_BRIDGE_ERROR_MM:
                status = "fail"
            elif actual_gap <= SOLDER_BRIDGE_WARN_MM:
                status = "warn"
            else:
                status = "ok"
            checks.append({"label": "焊盘间隙", "value": f"{actual_gap:.2f}", "status": status})
        else:
            checks.append({"label": "焊盘间隙", "value": "—", "status": "ok"})
    else:
        checks.append({"label": "焊盘间隙", "value": "未执行", "status": "off"})

    # 钢网覆盖（无散热盘封装无钢网，整行不显示；按 IPC-7525 门槛独立归因）
    if footprint is not None:
        cov = footprint.stencil_summary.get("coverage_actual")
        if isinstance(cov, (int, float)):
            stencil_fail = not (COVERAGE_MIN <= cov <= COVERAGE_MAX) or any(
                (ap.area_ratio is not None and ap.area_ratio < AREA_RATIO_MIN)
                or (ap.aspect_ratio is not None and ap.aspect_ratio < ASPECT_RATIO_MIN)
                for ap in footprint.stencil_apertures
            )
            checks.append({
                "label": "钢网覆盖",
                "value": f"{cov:.2f}",
                "status": "fail" if stencil_fail else "ok",
            })

    # 其余 L1/L2 专项拦截：仅在触发时追加，避免正常通过时冗余，同时杜绝“左侧全绿但整页红牌/黄牌”
    if "V3_RULE_PIN_UNKNOWN" in v3_err:
        checks.append({"label": "规则引脚", "value": "FAIL", "status": "fail"})
    if _err_codes(report, "V4_"):
        checks.append({"label": "封装自洽", "value": "FAIL", "status": "fail"})
    # P2：看板按 missing_fields 动态标注来源——非 EPAD 零值尺寸 VLM 补不齐（unresolvable_l1）专项红标
    if (
        vlm_ocr_audit is not None
        and getattr(vlm_ocr_audit, "reconcile_status", "") == "unresolvable_l1"
    ):
        checks.append({
            "label": "封装尺寸",
            "value": "FAIL（VLM 补不齐 · 无裁决通道）",
            "status": "fail",
        })
    if "IR_INTEGRITY_MISMATCH" in _err_codes(report, "IR_"):
        checks.append({"label": "IR 完整性", "value": "FAIL", "status": "fail"})
    if _err_codes(report, "RESOLVE_"):
        checks.append({"label": "续跑参数", "value": "FAIL", "status": "fail"})
    if _err_codes(report, "ADJUDICATION_"):
        checks.append({"label": "裁决门禁", "value": "FAIL", "status": "fail"})
    if any(
        i.severity == "REVIEW_REQUIRED" and i.code == "V4_EPAD_DIMS_MISSING"
        for i in report.issues
    ):
        if vlm_ocr_audit is not None and getattr(vlm_ocr_audit, "source", "") == "vlm_candidate":
            checks.append({"label": "EPAD 尺寸", "value": "视觉候选·待确认", "status": "review"})
        else:
            checks.append({"label": "EPAD 尺寸", "value": "待人工补填", "status": "review"})
    elif manual_epad_info is not None:
        checks.append({"label": "EPAD 尺寸", "value": "人工补填", "status": "warn"})
    elif (
        vlm_ocr_audit is not None
        and getattr(vlm_ocr_audit, "auto_applied", False)
        and getattr(vlm_ocr_audit, "source", "") == "vlm+ocr"
    ):
        checks.append({"label": "EPAD 来源", "value": "vlm+ocr", "status": "ok"})
    if any(
        i.severity == "ERROR" and i.code == "V5_IPC_PROCESS_VIOLATION"
        and any(k in (i.message or "") for k in ("G_min", "树脂塞孔", "resin_plugged_6l"))
        for i in report.issues
    ):
        checks.append({"label": "工艺约束", "value": "FAIL", "status": "fail"})
    # 「规则召回」：报告上下文无逐报告数据源（仅 benchmarks 横测矩阵有），诚实不显示。
    return checks


def _format_validate_error_count(format_validate: dict) -> int:
    return sum(
        int((f.get("summary") or {}).get("error") or 0)
        for f in format_validate.get("files", [])
    )


def _sidebar_outputs(
    report: VerificationReport,
    format_validate: dict | None,
    project_generated: bool,
    *,
    dry_run: bool = False,
    validate_failed: bool = False,
) -> list[dict[str, str]]:
    """左栏「输出」行：嘉立创工程 / 真机校验 / 退出码。"""
    if project_generated:
        proj_val, proj_status = ".eprj3", "ok"
    elif dry_run and not (report.hard_halted or report.needs_review or validate_failed):
        proj_val, proj_status = "演练跳过", "off"
    else:
        proj_val, proj_status = "未生成", "fail"
    outputs: list[dict[str, str]] = [{
        "label": "嘉立创工程",
        "value": proj_val,
        "status": proj_status,
    }]
    if format_validate is None or not format_validate.get("cli_available"):
        outputs.append({"label": "真机校验", "value": "未执行", "status": "off"})
    elif format_validate.get("passed"):
        outputs.append({"label": "真机校验", "value": "0 ERR", "status": "ok"})
    else:
        n_err = _format_validate_error_count(format_validate)
        outputs.append({
            "label": "真机校验",
            "value": f"{n_err} ERR" if n_err > 0 else "FAIL",
            "status": "fail",
        })
    code = 2 if (report.hard_halted or validate_failed) else report.exit_code
    outputs.append({
        "label": "退出码",
        "value": str(code),
        "status": "ok" if code == 0 else ("review" if code == 3 else "fail"),
    })
    return outputs


def _param_rows(
    chip: ChipSpecIR,
    footprint: FootprintGeom | None,
    ingest_metrics: dict | None,
    *,
    manual_epad_info: dict[str, Any] | None = None,
    vlm_ocr_audit: Any = None,
) -> list[dict[str, str]]:
    """右栏「封装参数」键值行（全部来自真实 IR / 求解结果）。"""
    pkg = chip.package
    rows: list[dict[str, str]] = [
        {"label": "封装", "value": pkg.package_name},
        {"label": "脚距", "value": f"{pkg.pitch_mm:.2f} mm"},
    ]
    if footprint is not None:
        x_max = footprint.calc_trace.get("X_max_mm")
        pad_len = footprint.calc_trace.get("pad_len_mm")
        if isinstance(x_max, (int, float)) and isinstance(pad_len, (int, float)):
            rows.append({"label": "焊盘", "value": f"{x_max:.2f} × {pad_len:.2f} mm"})
    vlm_auto = (
        vlm_ocr_audit is not None
        and getattr(vlm_ocr_audit, "auto_applied", False)
        and getattr(vlm_ocr_audit, "source", "") == "vlm+ocr"
    )
    # 复测整改：零值/缺失 EPAD 与 None 同口径——黄牌显示待人工补填，绝不显示 0.00 × 0.00
    if (
        pkg.has_exposed_pad
        and not is_dim_missing_or_nonpositive(pkg.epad_x)
        and not is_dim_missing_or_nonpositive(pkg.epad_y)
    ):
        val = f"{pkg.epad_x.nom_mm:.2f} × {pkg.epad_y.nom_mm:.2f} mm"
        if manual_epad_info is not None:
            val += "（人工补填）"
        elif vlm_auto:
            val += "（vlm+ocr）"
        rows.append({"label": "EPAD", "value": val})
        if manual_epad_info is not None:
            src = str(manual_epad_info.get("source") or "").strip()
            rev = str(manual_epad_info.get("reviewer") or "").strip()
            src_txt = f"{src}（签字：{rev}）" if (src and rev) else (src or rev or "人工补填")
            rows.append({"label": "EPAD 来源", "value": src_txt})
        elif vlm_auto:
            v_model = str(getattr(vlm_ocr_audit, "vlm_model", "") or "—")
            o_eng = str(getattr(vlm_ocr_audit, "ocr_engine", "") or "—")
            imgs = list(getattr(vlm_ocr_audit, "rendered_images", None) or [])
            short_h = imgs[0].sha256[:12] if imgs else ""
            rows.append({
                "label": "EPAD 来源",
                "value": f"vlm+ocr（{v_model} + {o_eng}{' · ' + short_h if short_h else ''}）",
            })
        else:
            rows.append({"label": "EPAD 来源", "value": "文本提取"})
    elif pkg.has_exposed_pad:
        prefill = getattr(vlm_ocr_audit, "visual_candidate_prefill", None) if vlm_ocr_audit is not None else None
        if isinstance(prefill, dict) and prefill.get("epad_x") and prefill.get("epad_y"):
            ex_d = prefill["epad_x"]
            ey_d = prefill["epad_y"]
            ex_nom = ex_d.get("nom_mm") if isinstance(ex_d, dict) else ex_d
            ey_nom = ey_d.get("nom_mm") if isinstance(ey_d, dict) else ey_d
            _pf_model = str(prefill.get("vlm_model") or "").strip()
            _pf_txt = f"视觉候选·待确认：{ex_nom} × {ey_nom} mm"
            if _pf_model:
                _pf_txt += f"（VLM={_pf_model}）"
            rows.append({
                "label": "EPAD",
                "value": _pf_txt,
            })
        else:
            rows.append({
                "label": "EPAD",
                "value": "EPAD 尺寸待人工补填",
            })
    # P2：看板按 missing_fields 动态标注来源（EPAD 字段已由上方 EPAD/EPAD 来源行覆盖，
    # 此处动态覆盖 lead/body/span 类缺失字段，绝不硬编码单一 EPAD 假设）
    _missing_src_fields = list(getattr(vlm_ocr_audit, "missing_fields", None) or [])
    if _missing_src_fields:
        _prefill = getattr(vlm_ocr_audit, "visual_candidate_prefill", None)
        _prefill = _prefill if isinstance(_prefill, dict) else {}
        _auto_applied = (
            getattr(vlm_ocr_audit, "auto_applied", False)
            and getattr(vlm_ocr_audit, "source", "") == "vlm+ocr"
        )
        _unresolvable = getattr(vlm_ocr_audit, "reconcile_status", "") == "unresolvable_l1"
        for _fname in _missing_src_fields:
            if _fname in ("epad_x", "epad_y"):
                continue  # EPAD 来源已由上方专用行动态标注
            _flabel = _VLM_FIELD_LABELS.get(_fname, _fname)
            if _auto_applied:
                _src_val = "vlm+ocr 自动填入"
            elif _unresolvable:
                _src_val = "VLM 补不齐 → L1 Exit 2（无裁决通道）"
            elif isinstance(_prefill.get(_fname), dict):
                _nom = _prefill[_fname].get("nom_mm")
                _src_val = f"视觉候选·待确认（nom {_nom} mm）"
            else:
                _src_val = "待人工补填/审查"
            rows.append({"label": f"来源 · {_flabel}", "value": _src_val})
    tol_x = pkg.body_x.tolerance_mm / 2.0
    tol_y = pkg.body_y.tolerance_mm / 2.0
    tol_txt = f"±{tol_x:.2f} mm" if abs(tol_x - tol_y) < 1e-9 else f"X ±{tol_x:.2f} / Y ±{tol_y:.2f}"
    rows.append({"label": "尺寸误差", "value": tol_txt})
    models = (ingest_metrics or {}).get("models") or []
    rows.append({
        "label": "提取模型",
        "value": ", ".join(str(m) for m in models) if models else "离线 IR（未走 LLM 提取）",
    })
    return rows


def _conflict_rows(
    chip: ChipSpecIR,
    report: VerificationReport,
    truth: TruthTable | None,
    footprint: FootprintGeom | None,
    *,
    format_validate: dict | None = None,
    validate_failed: bool = False,
) -> list[dict[str, str]]:
    """右栏「冲突明细」行：冲突引脚 / 通道A值 / 手册真值 / 手册页 / 熔断级别。"""
    pins_by_num: dict[str, list] = {}
    for p in chip.pin_table.pins:
        pins_by_num.setdefault(p.number.strip(), []).append(p)
    gap_pair = min_gap_pair(footprint) if footprint is not None else None
    expected_total = chip.package.pin_count + (1 if chip.package.has_exposed_pad else 0)

    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    blocking = [i for i in report.issues if i.severity in ("ERROR", "REVIEW_REQUIRED")]
    for issue in blocking:
        subjects = [t.strip() for t in (issue.subject or "").split(",") if t.strip()]
        level_short = "L1" if issue.severity == "ERROR" else "L2"
        code = issue.code
        is_gap_issue = code == "V5_IPC_PROCESS_VIOLATION" and (
            "间隙" in (issue.message or "") or "阻焊桥" in (issue.message or "")
        )
        pin_subjects = [s for s in subjects if s.isdigit() or s in pins_by_num]
        if pin_subjects:
            for subj in pin_subjects:
                key = (subj, issue.code)
                if key in seen:
                    continue
                seen.add(key)
                pin_list = pins_by_num.get(subj, [])
                first_pin = pin_list[0] if pin_list else None
                if issue.code == "V2_PIN_MISSING_OR_DUPLICATE" and len(pin_list) > 1:
                    uniq_names = list(dict.fromkeys(p.name for p in pin_list))
                    a_value = (
                        f"{uniq_names[0]} ×{len(pin_list)}"
                        if len(uniq_names) == 1
                        else " / ".join(uniq_names)
                    )
                elif pin_list:
                    a_value = first_pin.name if first_pin else subj
                elif issue.code == "V3_RULE_PIN_UNKNOWN":
                    a_value = "规则引用"
                else:
                    a_value = "缺失"
                truth_pin = truth.get(subj) if truth else None
                rows.append({
                    "pin": subj,
                    "a_value": a_value,
                    "truth": truth_pin.name if truth_pin is not None else "—",
                    "page": str(
                        issue.evidence_page or (first_pin.evidence_page if first_pin else "") or "—"
                    ),
                    "level": level_short,
                    "code": code,
                    "title": issue.message,
                })
        elif is_gap_issue and gap_pair is not None:
            rows.append({
                "pin": "–".join(gap_pair[0]),
                "a_value": f"{gap_pair[1]:.2f} mm",
                "truth": f"≥ {SOLDER_BRIDGE_ERROR_MM:.2f} mm",
                "page": str(issue.evidence_page or "—"),
                "level": level_short,
                "code": code,
                "title": issue.message,
            })
        elif code == "V3_CHANNEL_B_DEGRADED":
            cov = report.channel_b_coverage
            rows.append({
                "pin": "通道B",
                "a_value": f"{cov * 100:.1f}%" if cov is not None else "缺失",
                "truth": "100%",
                "page": str(issue.evidence_page or "—"),
                "level": level_short,
                "code": code,
                "title": issue.message,
            })
        elif code == "V4_EPAD_DIMS_MISSING":
            epad_num = (chip.package.epad_pin_number or str(chip.package.pin_count + 1)).strip()
            rows.append({
                "pin": f"EPAD#{epad_num}",
                "a_value": "EPAD 尺寸待人工补填",
                "truth": "查机械图补填",
                "page": str(issue.evidence_page or chip.package.evidence_page or "—"),
                "level": level_short,
                "code": code,
                "title": issue.message,
            })
        elif code == "V1_PIN_COUNT_MISMATCH":
            a_disp = str(len(chip.pin_table.pins))
            truth_disp = str(expected_total)
            m_vlm = re.search(
                r"提取\s*(\d+)\s*脚.*?vs\s*VLM[^\d]*(\d+)",
                issue.message or "",
            )
            if m_vlm:
                a_disp = m_vlm.group(1)
                truth_disp = m_vlm.group(2)
            else:
                m_vs = re.search(r"vs[^\d]*(\d+)", issue.message or "")
                if m_vs:
                    truth_disp = m_vs.group(1)
            rows.append({
                "pin": "总脚数",
                "a_value": a_disp,
                "truth": truth_disp,
                "page": str(issue.evidence_page or "—"),
                "level": level_short,
                "code": code,
                "title": issue.message,
            })
        else:
            rows.append({
                "pin": (issue.subject or issue.category or "—")[:12],
                "a_value": issue.category or "—",
                "truth": "—",
                "page": str(issue.evidence_page or "—"),
                "level": level_short,
                "code": code,
                "title": issue.message,
            })
    if validate_failed and format_validate is not None:
        n_err = _format_validate_error_count(format_validate)
        rows.append({
            "pin": "真机校验",
            "a_value": f"{n_err} ERR" if n_err > 0 else "FAIL",
            "truth": "0 ERR",
            "page": "—",
            "level": "L1",
            "code": "FORMAT_VALIDATE_FAILED",
            "title": "lceda-pro format validate 未通过，已清理脏工程并退出",
        })
    return rows


def _log_lines(
    chip: ChipSpecIR,
    report: VerificationReport,
    footprint: FootprintGeom | None,
    format_validate: dict | None,
    project_generated: bool,
    *,
    ingest_metrics: dict | None = None,
    manual_epad_info: dict[str, Any] | None = None,
    dry_run: bool = False,
    validate_failed: bool = False,
) -> list[dict[str, str]]:
    """右栏「运行日志」：等宽小字，[OK] 绿 / [!!] 红（警告橙）。全部来自真实运行数据。"""
    logs: list[dict[str, str]] = []
    pkg = chip.package
    logs.append({"cls": "ok", "text": f"IR 解析 · {chip.part_number}（{pkg.family} · {pkg.density_level}）"})
    models = (ingest_metrics or {}).get("models") or []
    if models:
        logs.append({"cls": "ok", "text": f"提取模型 · {', '.join(str(m) for m in models)}"})
    vec_pages = (ingest_metrics or {}).get("located", {}).get("vector_only_package_pages") or []
    if vec_pages and not any(i.code == "INGEST_VECTOR_ONLY_PACKAGE_PAGES" for i in report.issues):
        pages_str = ", ".join(str(p) for p in vec_pages)
        logs.append({
            "cls": "warn",
            "text": f"矢量机械页（vector-only）· p.{pages_str}（文本层无尺寸数值）",
        })
    if (
        manual_epad_info is not None
        and not is_dim_missing_or_nonpositive(pkg.epad_x)
        and not is_dim_missing_or_nonpositive(pkg.epad_y)
    ):
        src = str(manual_epad_info.get("source") or "").strip()
        rev = str(manual_epad_info.get("reviewer") or "").strip()
        logs.append({
            "cls": "warn",
            "text": (
                f"EPAD 人工补填 · {pkg.epad_x.nom_mm:.2f}×{pkg.epad_y.nom_mm:.2f} mm"
                f"（签字：{rev or '—'} · 来源：{src or '—'}）"
            ),
        })
    logs.append({
        "cls": "ok",
        "text": f"引脚 {len(chip.pin_table.pins)} 脚 · 封装标称 "
                f"{pkg.pin_count}{' +EPAD' if pkg.has_exposed_pad else ''}",
    })
    if footprint is not None:
        ct = footprint.calc_trace
        z, g, x = ct.get("Z_max_mm"), ct.get("G_min_mm"), ct.get("X_max_mm")
        gap = ct.get("pad_gap_mm")
        if all(isinstance(v, (int, float)) for v in (z, g, x, gap)):
            logs.append({
                "cls": "ok",
                "text": f"IPC-7351B 求解 · Z {z:.2f} / G {g:.2f} / X {x:.2f} / gap {gap:.2f}",
            })
        cov = footprint.stencil_summary.get("coverage_actual")
        if isinstance(cov, (int, float)):
            nx, ny = footprint.stencil_summary.get("Nx"), footprint.stencil_summary.get("Ny")
            grid = f"{nx}×{ny}" if nx and ny else ""
            logs.append({
                "cls": "ok",
                "text": f"钢网 {grid + ' · ' if grid else ''}覆盖 {cov:.2f} · "
                        f"过孔 {len(footprint.thermal_vias)}",
            })
    for issue in report.issues:
        if issue.severity == "INFO":
            logs.append({"cls": "ok", "text": f"{issue.code} {issue.message}"})
        elif issue.severity == "ERROR":
            logs.append({"cls": "err", "text": f"{issue.code} {issue.message}"})
        else:
            logs.append({"cls": "warn", "text": f"{issue.code} {issue.message}"})
    if format_validate is not None and format_validate.get("cli_available"):
        if format_validate.get("passed"):
            logs.append({"cls": "ok", "text": "lceda-pro validate: PASS (0 ERROR)"})
        else:
            n_err = _format_validate_error_count(format_validate)
            detail = f"{n_err} ERROR" if n_err > 0 else "CLI ERROR"
            logs.append({"cls": "err", "text": f"lceda-pro validate: FAIL ({detail})"})
    code = 2 if (report.hard_halted or validate_failed) else report.exit_code
    if code == 0:
        if dry_run or not project_generated:
            logs.append({"cls": "ok", "text": "EXIT 0 · 演练模式（--dry-run）"})
        else:
            logs.append({"cls": "ok", "text": "EXIT 0 · 工程已生成"})
    elif code == 3:
        logs.append({"cls": "warn", "text": "EXIT 3 · 已暂停，待人工裁决"})
    elif validate_failed and not report.hard_halted:
        logs.append({"cls": "err", "text": "EXIT 2 · 真机校验失败，工程已清理"})
    else:
        logs.append({"cls": "err", "text": "EXIT 2 · 已拦截，未生成工程"})
    return logs


def _svg_conflicts(
    chip: ChipSpecIR,
    report: VerificationReport,
    footprint: FootprintGeom | None,
) -> tuple[list[dict[str, str]], dict | None]:
    """封装图冲突高亮数据：``[{"number", "tag"}]`` + 间隙焊盘对。仅高亮真实存在的焊盘。

    标签取值（全部由真实数据判定）：引脚表重复 → DUPLICATED；焊盘存在但引脚表缺失 →
    MISSING；规则引用未知脚 → UNKNOWN；电源/真值冲突 → CONFLICT。
    """
    if footprint is None:
        return [], None
    tag_map = {
        "V3_POWER_OR_TRUTH_CONFLICT": "CONFLICT",
        "V3_RULE_PIN_UNKNOWN": "UNKNOWN",
        "V3_IO_NAME_DIFF": "IO_DIFF",
    }
    present = {p.number.strip() for p in footprint.pads}
    pin_counts: dict[str, int] = {}
    for p in chip.pin_table.pins:
        n = p.number.strip()
        pin_counts[n] = pin_counts.get(n, 0) + 1

    def _tag(num: str, code: str) -> str:
        if pin_counts.get(num, 0) > 1:
            return "DUPLICATED"
        if num not in pin_counts:
            return "UNKNOWN" if code == "V3_RULE_PIN_UNKNOWN" else "MISSING"
        return tag_map.get(code, "CONFLICT")

    conflicts: list[dict[str, str]] = []
    seen: set[str] = set()
    for issue in report.issues:
        if issue.severity not in ("ERROR", "REVIEW_REQUIRED") or not issue.subject:
            continue
        for tok in issue.subject.split(","):
            t = tok.strip()
            if t and t in present and t not in seen:
                seen.add(t)
                conflicts.append({"number": t, "tag": _tag(t, issue.code)})
    gap_pair = min_gap_pair(footprint)
    gap_hl: dict | None = None
    v5_gap_err = any(
        i.severity == "ERROR" and i.code == "V5_IPC_PROCESS_VIOLATION"
        and ("间隙" in (i.message or "") or "阻焊桥" in (i.message or ""))
        for i in report.issues
    )
    if v5_gap_err and gap_pair is not None:
        gap_hl = {"pair": gap_pair[0], "value_mm": gap_pair[1]}
    return conflicts, gap_hl


def _conclusion(
    chip: ChipSpecIR,
    report: VerificationReport,
    gate_state: str,
    footprint: FootprintGeom | None,
    truth: TruthTable | None,
    *,
    dry_run: bool = False,
    validate_failed: bool = False,
) -> dict[str, Any]:
    """结论行：状态灯 + 大标题 + 等宽状态码 + 一行说明（冲突词红色加粗）。"""
    pkg = chip.package
    expected_total = pkg.pin_count + (1 if pkg.has_exposed_pad else 0)
    degraded: Markup | None = None
    if report.channel_b_degraded and report.channel_b_coverage is not None:
        cov_pct = report.channel_b_coverage * 100
        resolved = gate_state == "PASSED"
        tail = " · 已人工签字放行，降级标注保留" if resolved else " · 双通道未达标，待人工签字"
        degraded = Markup(
            f"降级通过：通道 B 覆盖率 {cov_pct:.1f}%"
            f"（{int(report.channel_b_verified_pins or 0)}/{int(report.channel_b_total_pins or 0)} 脚）"
            f"＜ 100% 门槛{escape(tail)}"
        )
    elif report.channel_b_degraded:
        degraded = Markup("降级：通道 B 逐脚覆盖率数据缺失 · 双通道未达标")

    if gate_state == "PASSED":
        title = f"{chip.part_number} 演练通过" if dry_run else f"{chip.part_number} 建库完成"
        suffix = " · 演练模式（未落盘工程）" if dry_run else ""
        return {
            "state": "ok",
            "title": title,
            "code": "EXIT 0 · PASSED",
            "note": Markup(
                "引脚 {n}/{m} 零冲突 · IPC 求解通过{suf}"
            ).format(
                n=escape(str(len(chip.pin_table.pins))),
                m=escape(str(expected_total)),
                suf=escape(suffix),
            ),
            "degraded": degraded,
        }

    blocking = [i for i in report.issues if i.severity in ("ERROR", "REVIEW_REQUIRED")]
    pin_map = {p.number.strip(): p for p in chip.pin_table.pins}
    _MEASURED_RE = re.compile(r"\d+(?:\.\d+)?mm")
    pieces: list[Markup] = []
    for issue in blocking[:2]:
        subj = (issue.subject or "").split(",")[0].strip()
        msg = issue.message
        if "：" in msg:
            head, _tail = msg.split("：", 1)
            short = head if len(head) >= 4 else msg
        else:
            short = msg
        if len(short) > 46:
            short = short[:44] + "…"
        if subj and (subj in pin_map or subj.isdigit()):
            pieces.append(Markup("脚 {s} {m}").format(
                s=Markup(f"<strong class=\"hl-err\">{escape(subj)}</strong>"),
                m=escape(short),
            ))
        else:
            # 非引脚主体（几何/工艺类）：加粗消息中的实测数值（如 0.06mm），不加粗主体名
            segs = _MEASURED_RE.split(short)
            matches = _MEASURED_RE.findall(short)
            buf: Markup = escape(segs[0]) if segs else Markup("")
            for mval, seg in zip(matches, segs[1:]):
                buf += Markup(f"<strong class=\"hl-err\">{escape(mval)}</strong>")
                buf += escape(seg)
            pieces.append(buf)
    if len(blocking) > 2:
        pieces.append(Markup("等 {k} 条拦截").format(k=escape(str(len(blocking)))))
    if gate_state == "HARD_HALTED":
        if validate_failed and not pieces:
            note = Markup("lceda-pro format validate 真机校验未通过，已清理脏工程")
        else:
            note = Markup(" · ").join(pieces) if pieces else Markup("L1 硬熔断")
        return {
            "state": "fail",
            "title": "已拦截，未生成工程",
            "code": "EXIT 2 · HALTED",
            "note": note,
            "degraded": degraded,
        }
    return {
        "state": "review",
        "title": "待人工裁决",
        "code": "EXIT 3 · REVIEW",
        "note": Markup(" · ").join(pieces) if pieces else Markup("L2 软熔断"),
        "degraded": degraded,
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
    manual_epad_info: dict[str, Any] | None = None,
    vlm_ocr_audit: Any = None,
    project_generated: bool | None = None,
    dry_run: bool = False,
) -> str:
    """渲染单文件自包含交互式 HTML 审查报告字符串（零外链，浅色工程风）。"""
    validate_failed = (
        format_validate_summary is not None and format_validate_summary.get("passed") is False
    )
    if project_generated is None:
        # 未显式声明时按熔断/校验/演练状态保守推断：熔断路径绝不落盘工程
        project_generated = not (
            report.hard_halted or report.needs_review or validate_failed or dry_run
        )

    resolved_manual_epad = _extract_manual_epad_info(report, manual_epad_info)
    resolved_vlm_ocr = (
        vlm_ocr_audit
        if vlm_ocr_audit is not None
        else (chip.audit_context.vlm_ocr_audit if chip.audit_context is not None else None)
    )
    conflicts, gap_hl = _svg_conflicts(chip, report, footprint)
    epad_src_label = ""
    if resolved_vlm_ocr is not None and resolved_manual_epad is None:
        if (
            getattr(resolved_vlm_ocr, "auto_applied", False)
            and getattr(resolved_vlm_ocr, "source", "") == "vlm+ocr"
        ):
            epad_src_label = "vlm+ocr"
        elif getattr(resolved_vlm_ocr, "source", "") == "vlm_candidate":
            epad_src_label = "视觉候选·待确认"
    fp_svg = Markup(render_footprint_svg(
        footprint,
        package=chip.package,
        part_number=chip.part_number,
        conflicts=conflicts,
        gap_highlight=gap_hl,
        chip_rules=chip.rules,
        manual_epad_filled=(resolved_manual_epad is not None),
        epad_source_label=epad_src_label,
    )) if footprint is not None else None
    sym_units = (
        [{**item, "svg": Markup(item["svg"])} for item in render_symbol_svgs(symbol)]
        if symbol is not None
        else []
    )

    if report.hard_halted or validate_failed:
        gate_state = "HARD_HALTED"
    elif report.needs_review:
        gate_state = "REVIEW_REQUIRED"
    else:
        gate_state = "PASSED"

    template = _ENV.get_template("audit_report.html.j2")
    return template.render(
        chip=chip,
        report=report,
        gate_state=gate_state,
        footprint=footprint,
        footprint_svg=fp_svg,
        symbol_units=sym_units,
        pin_rows=_pin_audit_rows(chip, report, truth),
        rules_sections=_rules_sections(chip, manifest, footprint),
        board_layers=board_layers,
        conclusion=_conclusion(
            chip, report, gate_state, footprint, truth,
            dry_run=dry_run, validate_failed=validate_failed,
        ),
        checks=_sidebar_checks(
            chip, report, footprint, truth,
            manual_epad_info=resolved_manual_epad,
            vlm_ocr_audit=resolved_vlm_ocr,
        ),
        outputs=_sidebar_outputs(
            report, format_validate_summary, project_generated,
            dry_run=dry_run, validate_failed=validate_failed,
        ),
        params=_param_rows(
            chip, footprint, ingest_metrics,
            manual_epad_info=resolved_manual_epad,
            vlm_ocr_audit=resolved_vlm_ocr,
        ),
        conflicts=_conflict_rows(
            chip, report, truth, footprint,
            format_validate=format_validate_summary, validate_failed=validate_failed,
        ),
        logs=_log_lines(
            chip, report, footprint, format_validate_summary, project_generated,
            ingest_metrics=ingest_metrics, manual_epad_info=resolved_manual_epad,
            dry_run=dry_run, validate_failed=validate_failed,
        ),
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
