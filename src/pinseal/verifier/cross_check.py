"""零容错交叉验证与三级分级熔断引擎（100% 确定性，方案 §3.1 Stage 3）。

规则与档位（PROJECT_STATE 3.1 第 4 条 / Phase 2 清单）：
- **L1 硬熔断**（``ERROR``，Exit Code 2，不可绕过）：V1_PIN_COUNT_MISMATCH、
  V2_PIN_MISSING_OR_DUPLICATE、V3_POWER_OR_TRUTH_CONFLICT、V4_PACKAGE_DIM_INCONSISTENT、
  V5_IPC_PROCESS_VIOLATION（阻焊桥 < 0.10 mm 或钢网面积比 < 0.66 / 宽高比 < 1.50 /
  覆盖率超 [0.50, 0.75]）；
- **L2 软熔断**（``REVIEW_REQUIRED``，Exit Code 3）：V3_IO_NAME_DIFF（普通 IO 拼写差异），
  传入 ``adjudications`` 人工签字后降级放行（Exit Code 0）；
- **L3 警告**（``WARNING`` / ``INFO``，Exit Code 0）：阻焊桥 0.10~0.15 mm 警戒、
  2/4 层板盘中孔工艺/费用警示、复用功能集合差异、未使用的裁决项。
"""

from __future__ import annotations

import math
import re

from pinseal.models import (
    AdjudicationItem,
    CheckIssue,
    ChipSpecIR,
    FootprintGeom,
    PinSpec,
    VerificationReport,
)
from pinseal.solvers.stencil_thermal import (
    AREA_RATIO_MIN,
    ASPECT_RATIO_MIN,
    COVERAGE_MAX,
    COVERAGE_MIN,
)
from pinseal.verifier.truth_adapters import TruthPin, TruthTable

# 电源/地命名模式（V3 升档判定）
_POWER_NAME_RE = re.compile(
    r"^(V ?DD|V ?SS|VCC|VEE|GND|AGND|DGND|AVSS|DVSS|PGND|SGND|VBAT|VDDA|VSSA"
    r"|VREF|VCAP|AVDD|DVDD|VBUS|VIN|VOUT)",
    re.IGNORECASE,
)
_POWER_TYPES = frozenset({"POWER_IN", "POWER_OUT", "GND"})

SOLDER_BRIDGE_ERROR_MM = 0.10   # 阻焊桥 < 0.10mm → L1 ERROR
SOLDER_BRIDGE_WARN_MM = 0.15    # 0.10~0.15mm → L3 WARNING
EPAD_PAD_CLEARANCE_MIN_MM = 0.20  # EPAD 与外围焊盘最小间隙（方案 Phase 2 V4）


def _is_power_pin(pin: PinSpec) -> bool:
    return pin.electrical_type in _POWER_TYPES or bool(_POWER_NAME_RE.match(pin.name))


def _is_power_truth(truth_pin: TruthPin) -> bool:
    return bool(_POWER_NAME_RE.match(truth_pin.name))


def _add(report: VerificationReport, **kwargs) -> None:
    report.add_issue(CheckIssue(**kwargs))


def _check_v1_v2(chip: ChipSpecIR, report: VerificationReport) -> None:
    table = chip.pin_table
    pkg = chip.package
    expected_total = pkg.pin_count + (1 if pkg.has_exposed_pad else 0)
    if table.count_delta != 0 or len(table.pins) != expected_total or \
            table.pin_count_total != expected_total:
        _add(report, severity="ERROR", code="V1_PIN_COUNT_MISMATCH",
             category="pin_table",
             message=f"引脚总数不符：实际 {len(table.pins)} / 表声明 {table.pin_count_total} "
                     f"vs 封装标称 {expected_total}（外围 {pkg.pin_count}"
                     f"{'+EPAD' if pkg.has_exposed_pad else ''}）",
             subject=chip.part_number or None,
             suggestion="核对封装标称引脚数与提取的引脚清单（含 EPAD 映射）")

    dupes = table.duplicate_numbers
    if dupes:
        _add(report, severity="ERROR", code="V2_PIN_MISSING_OR_DUPLICATE",
             category="pin_table",
             message=f"引脚编号重复：{dupes}",
             subject=",".join(dupes),
             detail=f"出现重复的编号共 {len(dupes)} 个",
             suggestion="去重并补齐缺失引脚后重跑")

    # 非 BGA 封装校验引脚编号连续性（1..pin_count 无缺失 + EPAD 存在）
    if pkg.family != "BGA":
        actual_nums = {p.number.strip() for p in table.pins}
        expected_peripheral = {str(i) for i in range(1, pkg.pin_count + 1)}
        missing = sorted(expected_peripheral - actual_nums, key=int)
        if pkg.has_exposed_pad:
            epad_num = (pkg.epad_pin_number or str(pkg.pin_count + 1)).strip()
            actual_upper = {n.upper() for n in actual_nums}
            if epad_num not in actual_nums and not (actual_upper & {"EP", "EPAD"}):
                missing.append(epad_num)
        if missing:
            preview = missing[:10]
            suffix = f" 等共 {len(missing)} 脚" if len(missing) > 10 else ""
            _add(report, severity="ERROR", code="V2_PIN_MISSING_OR_DUPLICATE",
                 category="pin_table",
                 message=f"引脚编号不连续/缺失：{preview}{suffix}",
                 subject=",".join(preview),
                 detail=f"缺失编号总数 {len(missing)}",
                 suggestion="核对原厂引脚表并补齐缺失脚号")


def _check_v3(chip: ChipSpecIR, report: VerificationReport,
              truth: TruthTable | None) -> None:
    if truth is None:
        return
    # 原厂真值存在而引脚表缺失的脚号（含 BGA 等非连续编号封装）→ V2 L1
    chip_nums = {p.number.strip() for p in chip.pin_table.pins}
    missing_vs_truth = sorted(
        (k for k in truth if k.strip() not in chip_nums),
        key=lambda s: (len(s), s))
    if missing_vs_truth:
        preview = missing_vs_truth[:10]
        _add(report, severity="ERROR", code="V2_PIN_MISSING_OR_DUPLICATE",
             category="pin_table",
             message=f"原厂真值表存在而引脚表缺失的脚号：{preview}"
                     f"{' 等共 ' + str(len(missing_vs_truth)) + ' 脚' if len(missing_vs_truth) > 10 else ''}",
             subject=",".join(preview),
             suggestion="核对原厂引脚表补齐缺失脚号")
    for pin in chip.pin_table.pins:
        truth_pin = truth.get(pin.number.strip())
        if truth_pin is None:
            continue
        if truth_pin.name.strip() != pin.name.strip():
            if _is_power_pin(pin) or _is_power_truth(truth_pin):
                _add(report, severity="ERROR", code="V3_POWER_OR_TRUTH_CONFLICT",
                     category="pin_table",
                     message=f"电源/地或原厂真值冲突：脚 {pin.number} 提取名 "
                             f"\"{pin.name}\" vs 真值 \"{truth_pin.name}\"",
                     subject=pin.number, evidence_page=pin.evidence_page,
                     detail=f"electrical_type={pin.electrical_type}",
                     suggestion=f"采用原厂真值名 \"{truth_pin.name}\"")
            else:
                _add(report, severity="REVIEW_REQUIRED", code="V3_IO_NAME_DIFF",
                     category="pin_table",
                     message=f"普通 IO 引脚名拼写差异：脚 {pin.number} 提取名 "
                             f"\"{pin.name}\" vs 真值 \"{truth_pin.name}\"",
                     subject=pin.number, evidence_page=pin.evidence_page,
                     suggestion=f"采用原厂真值名 \"{truth_pin.name}\"")
        elif frozenset(pin.alt_functions) != truth_pin.alt_functions:
            _add(report, severity="WARNING", code="V3_ALT_FUNCTION_ORDER_DIFF",
                 category="pin_table",
                 message=f"脚 {pin.number} 复用功能集合与真值存在差异（不阻断）",
                 subject=pin.number,
                 detail=f"提取 {sorted(frozenset(pin.alt_functions))} vs "
                        f"真值 {sorted(truth_pin.alt_functions)}")


def _check_v4(chip: ChipSpecIR, report: VerificationReport,
              footprint: FootprintGeom | None = None) -> None:
    pkg = chip.package
    pps = pkg.pins_per_side
    if pps is not None:
        n_left, n_bottom, n_right, n_top = pps
        pitch = pkg.pitch_mm
        max_y_side = max(n_left, n_right)
        max_x_side = max(n_bottom, n_top)
        span_y_req = (max_y_side - 1) * pitch if max_y_side > 1 else 0.0
        span_x_req = (max_x_side - 1) * pitch if max_x_side > 1 else 0.0
        if span_y_req >= pkg.body_y.nom_mm or span_x_req >= pkg.body_x.nom_mm:
            _add(report, severity="ERROR", code="V4_PACKAGE_DIM_INCONSISTENT",
                 category="package",
                 message=f"封装引脚跨距自洽性失败：(N-1)*pitch ≥ 本体尺寸"
                         f"（X={span_x_req:.3f}mm/Y={span_y_req:.3f}mm vs "
                         f"{pkg.body_x.nom_mm}/{pkg.body_y.nom_mm}mm）",
                 subject=pkg.package_name, evidence_page=pkg.evidence_page)
    # EPAD 尺寸自洽：仅 no-lead 家族（QFN/DFN）且该轴两侧均有引脚时，
    # 才按「本体 − 2×引脚长」卡 EPAD 上限；其余家族（HTSSOP/SOIC/LQFP 外伸引脚
    # 带散热盘、DFN 无脚轴）按本体标称卡上限，杜绝误杀。
    if pkg.has_exposed_pad and pkg.epad_x is not None and pkg.epad_y is not None:
        n_left, n_bottom, n_right, n_top = (pkg.pins_per_side or (0, 0, 0, 0))
        nolead = pkg.family in ("QFN", "DFN")
        limit_x = pkg.body_x.nom_mm - (
            2 * pkg.lead_length.nom_mm if nolead and n_left > 0 and n_right > 0 else 0.0)
        limit_y = pkg.body_y.nom_mm - (
            2 * pkg.lead_length.nom_mm if nolead and n_top > 0 and n_bottom > 0 else 0.0)
        if pkg.epad_x.nom_mm >= limit_x or pkg.epad_y.nom_mm >= limit_y:
            _add(report, severity="ERROR", code="V4_PACKAGE_DIM_INCONSISTENT",
                 category="package",
                 message=f"EPAD 尺寸过大：{pkg.epad_x.nom_mm}x{pkg.epad_y.nom_mm}mm "
                         f"未满足 EPAD < 可用区（界限 {limit_x:.2f}x{limit_y:.2f}mm）",
                 subject=pkg.package_name, evidence_page=pkg.evidence_page)

    # 跨距自洽：任一轴 span 标称不得小于本体标称（span >= body）
    for axis, span_d, body_d in (
            ("X", pkg.span_x, pkg.body_x), ("Y", pkg.span_y, pkg.body_y)):
        if span_d is not None and span_d.nom_mm < body_d.nom_mm - 1e-9:
            _add(report, severity="ERROR", code="V4_PACKAGE_DIM_INCONSISTENT",
                 category="package",
                 message=f"封装跨距自洽性失败：{axis} 轴 span 标称 "
                         f"{span_d.nom_mm}mm < 本体标称 {body_d.nom_mm}mm",
                 subject=pkg.package_name, evidence_page=pkg.evidence_page)

    # 若已有求解后的封装几何，进一步校验（H5③）：
    # ① 焊盘编号集合与引脚表 100% 一致；② EPAD 与外围焊盘实际间隙 ≥ 0.20 mm；
    # ③ 外围焊盘两两边到边最小间隙实算（防 calc_trace 谎报）。
    if footprint is not None and footprint.pads:
        pad_nums = {p.number.strip() for p in footprint.pads}
        pin_nums = {p.number.strip() for p in chip.pin_table.pins}
        if pad_nums != pin_nums:
            missing = sorted(pin_nums - pad_nums, key=lambda s: (len(s), s))
            extra = sorted(pad_nums - pin_nums, key=lambda s: (len(s), s))
            _add(report, severity="ERROR", code="V2_PIN_MISSING_OR_DUPLICATE",
                 category="package",
                 message=f"封装焊盘编号集合与引脚表不一致：缺 {missing[:10]}，多 {extra[:10]}",
                 subject=",".join(missing[:5] + extra[:5]) or None,
                 suggestion="核对封装焊盘映射（PAD_NET 源）与引脚表编号")

        epads = [p for p in footprint.pads if p.is_exposed_pad]
        outer_pads = [p for p in footprint.pads if not p.is_exposed_pad]
        if epads and outer_pads:
            min_clearance = float("inf")
            for ep in epads:
                for op in outer_pads:
                    dx = max(0.0, abs(op.center_x_mm - ep.center_x_mm)
                             - (op.width_mm + ep.width_mm) / 2)
                    dy = max(0.0, abs(op.center_y_mm - ep.center_y_mm)
                             - (op.height_mm + ep.height_mm) / 2)
                    min_clearance = min(min_clearance, math.hypot(dx, dy))
            if min_clearance < EPAD_PAD_CLEARANCE_MIN_MM:
                _add(report, severity="ERROR", code="V4_PACKAGE_DIM_INCONSISTENT",
                     category="package",
                     message=f"EPAD 与外围焊盘间隙 {min_clearance:.3f}mm "
                             f"< {EPAD_PAD_CLEARANCE_MIN_MM}mm（短路/桥连高风险）",
                     subject=pkg.package_name, evidence_page=pkg.evidence_page)


def _min_outer_pad_gap_mm(outer_pads: list) -> float | None:
    """实算外围焊盘同排（中心同行/同列）相邻对的边到边最小间隙（mm）。

    仅比较中心严格同行/同列的焊盘对——这是阻焊桥的物理场景；跨侧对角对
    （如 WQFN 转角焊盘）的矩形近似会产生伪小间隙，不构成真实桥连，故排除。
    不足 2 颗时返回 None。防止 ``calc_trace["pad_gap_mm"]`` 被上游篡改/漏填时 V5 漏检（H5③）。
    """
    if len(outer_pads) < 2:
        return None
    best = float("inf")
    for i in range(len(outer_pads)):
        a = outer_pads[i]
        for j in range(i + 1, len(outer_pads)):
            b = outer_pads[j]
            dx_c = abs(b.center_x_mm - a.center_x_mm)
            dy_c = abs(b.center_y_mm - a.center_y_mm)
            if dx_c > 1e-6 and dy_c > 1e-6:
                continue  # 跨侧/对角焊盘对：非同排，跳过（矩形近似伪影）
            dx = max(0.0, dx_c - (a.width_mm + b.width_mm) / 2)
            dy = max(0.0, dy_c - (a.height_mm + b.height_mm) / 2)
            best = min(best, math.hypot(dx, dy))
    return None if best == float("inf") else round(best, 4)


def _check_v5(chip: ChipSpecIR, report: VerificationReport,
              footprint: FootprintGeom | None) -> None:
    if footprint is None:
        return
    # 阻焊桥/焊盘间隙：calc_trace 报告值与几何实算值取最小（最保守），防谎报漏检
    reported_gap = footprint.calc_trace.get("pad_gap_mm")
    actual_gap = _min_outer_pad_gap_mm(
        [p for p in footprint.pads if not p.is_exposed_pad]) if footprint.pads else None
    gap_candidates = [g for g in (reported_gap, actual_gap)
                      if isinstance(g, (int, float)) and not isinstance(g, bool)]
    gap = min(gap_candidates) if gap_candidates else None
    if gap is not None:
        if gap < SOLDER_BRIDGE_ERROR_MM:
            _add(report, severity="ERROR", code="V5_IPC_PROCESS_VIOLATION",
                 category="geometry",
                 message=f"阻焊桥/焊盘间隙 {gap}mm < {SOLDER_BRIDGE_ERROR_MM}mm，"
                         "制板/贴片连锡高风险（L1 熔断）",
                 subject=footprint.package_name,
                 suggestion="改用更小密度档（C=Least）或向厂商确认扩展工艺")
        elif gap <= SOLDER_BRIDGE_WARN_MM:
            _add(report, severity="WARNING", code="V5_SOLDER_BRIDGE_WARNING",
                 category="geometry",
                 message=f"阻焊桥 {gap}mm 处于 {SOLDER_BRIDGE_ERROR_MM}~"
                         f"{SOLDER_BRIDGE_WARN_MM}mm 警戒区间（不阻断，建议复核）",
                 subject=footprint.package_name)

    for aperture in footprint.stencil_apertures:
        if aperture.area_ratio is not None and aperture.area_ratio < AREA_RATIO_MIN:
            _add(report, severity="ERROR", code="V5_IPC_PROCESS_VIOLATION",
                 category="geometry",
                 message=f"钢网开窗面积比 {aperture.area_ratio} < {AREA_RATIO_MIN}"
                         "（回流焊自校正能力不足）",
                 subject=footprint.package_name)
        if aperture.aspect_ratio is not None and aperture.aspect_ratio < ASPECT_RATIO_MIN:
            _add(report, severity="ERROR", code="V5_IPC_PROCESS_VIOLATION",
                 category="geometry",
                 message=f"钢网开窗宽高比 {aperture.aspect_ratio} < {ASPECT_RATIO_MIN}"
                 "（锡膏释放不畅）",
                 subject=footprint.package_name)
    coverage = footprint.stencil_summary.get("coverage_actual")
    if isinstance(coverage, (int, float)) and not (COVERAGE_MIN <= coverage <= COVERAGE_MAX):
        _add(report, severity="ERROR", code="V5_IPC_PROCESS_VIOLATION",
             category="geometry",
             message=f"钢网覆盖率 {coverage} 超出 [{COVERAGE_MIN}, {COVERAGE_MAX}]",
             subject=footprint.package_name)

    # G_min ≤ 0：两排焊盘内缘交叠（IPC 求解失效）→ V5 L1（H5③）
    g_min = footprint.calc_trace.get("G_min_mm")
    if isinstance(g_min, (int, float)) and not isinstance(g_min, bool) and g_min <= 0:
        _add(report, severity="ERROR", code="V5_IPC_PROCESS_VIOLATION",
             category="geometry",
             message=f"IPC 求解 G_min = {g_min}mm ≤ 0（两排焊盘内缘交叠，无法制造）",
             subject=footprint.package_name,
             suggestion="核对封装 span/lead_length 公差与密度档选择")

    # 嘉立创盘中孔工艺感知（3.1 第 6 条；H5①：2/4L 误配 resin 模式直接 L1，绝不静默放行）
    if footprint.via_in_pad_mode == "resin_plugged_6l" and \
            footprint.board_layers in (2, 4):
        _add(report, severity="ERROR", code="V5_IPC_PROCESS_VIOLATION",
             category="geometry",
             message=f"{footprint.board_layers} 层板不支持免费树脂塞孔盘中孔"
                     "（嘉立创仅 6 层及以上免费树脂塞孔）；误配 resin_plugged_6l 工艺模式",
             subject=footprint.package_name,
             suggestion='改为 via_in_pad_mode="web_placed_or_tented_2l4l" 或 "none"')
    elif footprint.thermal_vias:
        if footprint.via_in_pad_mode == "web_placed_or_tented_2l4l" and \
                footprint.board_layers in (2, 4):
            _add(report, severity="WARNING", code="V5_VIA_IN_PAD_PROCESS_WARNING",
                 category="geometry",
                 message=f"{footprint.board_layers} 层板不支持免费盘中孔：过孔已排布在"
                         "钢网筋位十字交叉处并建议背面绿油盖孔，否则回流焊存在漏锡/"
                         "虚焊风险；4 层板树脂塞孔需额外费用（不阻断）",
                 subject=footprint.package_name)
        elif footprint.via_in_pad_mode == "resin_plugged_6l" and \
                footprint.board_layers >= 6:
            _add(report, severity="INFO", code="V5_VIA_IN_PAD_FREE_6L",
                 category="geometry",
                 message="6 层板嘉立创免费树脂塞孔盘中孔工艺，可直接量产（信息项）",
                 subject=footprint.package_name)


def _check_rule_pin_refs(chip: ChipSpecIR, report: VerificationReport) -> None:
    """校验 DesignRulesIR 中所有引脚引用均存在于 pin_table（防止 build_project 半成品脏文件崩溃）。"""
    valid_nums = {p.number.strip() for p in chip.pin_table.pins}
    rules = chip.rules

    def _report_missing(pin_ref: str, rule_desc: str, evidence_page: int) -> None:
        _add(
            report,
            severity="ERROR",
            code="V3_RULE_PIN_UNKNOWN",
            category="rules",
            message=f"设计规则 {rule_desc} 引用了引脚表中不存在的引脚 \"{pin_ref}\"",
            subject=pin_ref,
            evidence_page=evidence_page,
            suggestion="核对引脚编号或将引脚名修正为对应 PinSpec.number",
        )

    for diff in rules.diff_pair_rules:
        for role, ref in (("pos_pin", diff.pos_pin), ("neg_pin", diff.neg_pin)):
            if ref.strip() not in valid_nums:
                _report_missing(ref, f"差分对 {diff.pair_name}.{role}", diff.evidence_page)

    for dec in rules.decoupling_rules:
        for ref in dec.target_pins:
            if ref.strip() not in valid_nums:
                _report_missing(ref, f"去耦规则({dec.cap_value})", dec.evidence_page)

    for ko in rules.keepout_rules:
        for ref in ko.anchor_pins:
            if ref.strip() not in valid_nums:
                _report_missing(ref, f"禁布区 {ko.zone_name}", ko.evidence_page)

    for strap in rules.strapping_rules:
        if strap.pin_number.strip() not in valid_nums:
            _report_missing(strap.pin_number, f"Strapping {strap.pin_name}", strap.evidence_page)


def _apply_adjudications(report: VerificationReport,
                         adjudications: list[AdjudicationItem] | None) -> None:
    """L2 → 放行：仅当 pin_or_field 与 chosen_value 均非空且命中 subject 时降级为 INFO。"""
    if not adjudications:
        return
    valid_items: list[AdjudicationItem] = []
    for item in adjudications:
        if not item.pin_or_field.strip() or not item.chosen_value.strip():
            _add(
                report,
                severity="INFO",
                code="ADJUDICATION_INCOMPLETE",
                category="adjudication",
                message=(
                    f"裁决项未填写有效 chosen_value，已忽略且不放行："
                    f"{item.pin_or_field or '<empty>'}"
                ),
                subject=item.pin_or_field or None,
            )
            continue
        valid_items.append(item)

    remaining = list(valid_items)
    for issue in report.issues:
        if issue.severity != "REVIEW_REQUIRED":
            continue
        hit = next((a for a in remaining if a.pin_or_field.strip() == issue.subject), None)
        if hit is None:
            continue
        remaining.remove(hit)
        issue.severity = "INFO"
        issue.detail = ((issue.detail or "") +
                        f"［已人工裁决放行 → {hit.chosen_value.strip()}；{hit.reviewer_note}］")
    for unused in remaining:
        _add(report, severity="INFO", code="ADJUDICATION_UNUSED",
             category="adjudication",
             message=f"裁决项未命中任何待裁决问题（可能问题已消失或字段不符）："
                     f"{unused.pin_or_field} → {unused.chosen_value}",
             subject=unused.pin_or_field)


def cross_check(chip: ChipSpecIR,
                footprint: FootprintGeom | None = None,
                truth: TruthTable | None = None,
                adjudications: list[AdjudicationItem] | None = None,
                ) -> VerificationReport:
    """对一颗芯片的 IR 做全部交叉校验并产出三级分级熔断报告。

    顺序：V1/V2 → V3（真值 + 规则引脚引用）→ V4（封装自洽）→ V5（IPC 工艺）→ L2 裁决降级。
    报告状态（passed/needs_review/hard_halted/exit_code）全部由 issues 派生。
    """
    report = VerificationReport(subject=chip.part_number)
    _check_v1_v2(chip, report)
    _check_v3(chip, report, truth)
    _check_rule_pin_refs(chip, report)
    _check_v4(chip, report, footprint)
    _check_v5(chip, report, footprint)
    _apply_adjudications(report, adjudications)
    return report
