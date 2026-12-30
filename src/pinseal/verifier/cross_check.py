"""零容错交叉验证与三级分级熔断引擎（100% 确定性，方案 §3.1 Stage 3）。

规则与档位（PROJECT_STATE 3.1 第 4 条 / Phase 2 清单）：
- **L1 硬熔断**（``ERROR``，Exit Code 2，不可绕过）：V1_PIN_COUNT_MISMATCH、
  V2_PIN_MISSING_OR_DUPLICATE、V3_POWER_OR_TRUTH_CONFLICT、V4_PACKAGE_DIM_INCONSISTENT、
  V5_IPC_PROCESS_VIOLATION（阻焊桥 < 0.10 mm 或钢网面积比 < 0.66 / 宽高比 < 1.50 /
  覆盖率超 [0.50, 0.75]）；
- **L2 软熔断**（``REVIEW_REQUIRED``，Exit Code 3）：V3_IO_NAME_DIFF（普通 IO 拼写差异，
  记录双通道候选值 ``candidates`` 白名单），传入 ``adjudications`` 人工签字后降级放行
  （Exit Code 0）；``chosen_value`` 必须命中候选值白名单，自定义第三值须显式
  ``allow_custom=True`` + 非空 ``reviewer_note`` 且通过保留名/字符集校验（四审 #8）；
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
from pinseal.models.verification import (
    CHANNEL_B_ACK_VALUE,
    CHANNEL_B_COVERAGE_MIN,
    CHANNEL_B_EXEMPT_MODES,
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
_UNICODE_DASH_RE = re.compile(r"[\u2010-\u2015\u2212]")
_INDEXED_RAIL_RE = re.compile(r"^([A-Z0-9][A-Z0-9_/\+\-]*?)_(\d+)$")
EPAD_NUM_ALIASES = frozenset({"EP", "EPAD", "PAD", "TH", "THERMAL_PAD"})


def normalize_pin_name(name: str) -> str:
    """引脚名最小安全归一：去首尾空白，将 Unicode 破折号（U+2010~2015, U+2212）统一为 ASCII '-'。"""
    return _UNICODE_DASH_RE.sub("-", name.strip())


def is_indexed_rail_alias(extracted: str, truth: str) -> bool:
    """判断两个引脚名是否仅为「基根完全相同 + 单侧纯数字序号后缀」（如 ``VDD`` ↔ ``VDD_1``）。

    安全边界（严格防止误放行真故障）：
    - 两侧先经 ``normalize_pin_name(...).upper()``；
    - 仅当**恰好一侧**为 ``BASE``、另一侧为 ``BASE_<正整数>``（``len(BASE) >= 2``），
      且两侧 ``BASE`` 逐字符相等时返回 ``True``；
    - ``VDD`` vs ``VDDA``、``VDD`` vs ``VSS``、``VDD_1`` vs ``VDD_2``、
      ``PA0`` vs ``PA1``、``PA0`` vs ``PA0_WKUP1`` 均严格返回 ``False``。
    """
    a = normalize_pin_name(extracted).upper()
    b = normalize_pin_name(truth).upper()
    if not a or not b or a == b:
        return False
    ma = _INDEXED_RAIL_RE.match(a)
    mb = _INDEXED_RAIL_RE.match(b)
    if (ma is None) == (mb is None):
        # 两侧都无后缀或两侧都带数字后缀（如 VDD_1 vs VDD_2）→ 绝不合并
        return False
    if ma is not None:
        base, plain = ma.group(1), b
    else:
        assert mb is not None
        base, plain = mb.group(1), a
    return len(base) >= 2 and base == plain


def _resolve_unique_epad_alias(pin_nums: set[str], epad_num: str) -> str | None:
    """当 ``epad_num`` 尚未被占用且集合中恰好有 1 个 EPAD 别名时返回该别名；否则返回 None。"""
    if epad_num in pin_nums:
        return None
    hits = [n for n in pin_nums if n.strip().upper() in EPAD_NUM_ALIASES]
    return hits[0] if len(hits) == 1 else None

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
            if epad_num not in actual_nums and not (actual_upper & EPAD_NUM_ALIASES):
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
    pkg = chip.package
    epad_num = (pkg.epad_pin_number or str(pkg.pin_count + 1)).strip() if pkg.has_exposed_pad else ""
    chip_nums = {p.number.strip() for p in chip.pin_table.pins}
    truth_nums = {k.strip() for k in truth}

    # 仅在 has_exposed_pad 且无重复占用时建立单向 EPAD 别名映射（EP <-> 25）
    chip_epad_alias = _resolve_unique_epad_alias(chip_nums, epad_num) if epad_num else None
    truth_epad_alias = _resolve_unique_epad_alias(truth_nums, epad_num) if epad_num else None

    def _canon_num(num: str) -> str:
        s = num.strip()
        if epad_num and s in (chip_epad_alias, truth_epad_alias):
            return epad_num
        return s

    chip_canon_nums = {_canon_num(n) for n in chip_nums}
    truth_by_canon: dict[str, TruthPin] = {}
    for k, tp in truth.items():
        truth_by_canon.setdefault(_canon_num(k), tp)

    # 原厂真值存在而引脚表缺失的脚号（含 BGA 等非连续编号封装）→ V2 L1
    missing_vs_truth = sorted(
        (k for k in truth if _canon_num(k) not in chip_canon_nums),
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
        truth_pin = truth.get(pin.number.strip()) or truth_by_canon.get(_canon_num(pin.number))
        if truth_pin is None:
            continue
        ext_name = normalize_pin_name(pin.name)
        tru_name = normalize_pin_name(truth_pin.name)
        if ext_name != tru_name:
            if is_indexed_rail_alias(ext_name, tru_name):
                _add(report, severity="INFO", code="V3_INDEXED_RAIL_NORMALIZED",
                     category="pin_table",
                     message=f"同名电源/信号纯序号后缀安全归一：脚 {pin.number} "
                             f"提取名 \"{pin.name}\" ↔ 真值 \"{truth_pin.name}\"",
                     subject=pin.number, evidence_page=pin.evidence_page,
                     detail="基根逐字符一致且仅单侧带纯数字后缀，已安全归一放行")
            elif _is_power_pin(pin) or _is_power_truth(truth_pin):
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
                     candidates=[pin.name.strip(), truth_pin.name.strip()],
                     suggestion=f"采用原厂真值名 \"{truth_pin.name}\"")
        elif frozenset(pin.alt_functions) != truth_pin.alt_functions:
            _add(report, severity="WARNING", code="V3_ALT_FUNCTION_ORDER_DIFF",
                 category="pin_table",
                 message=f"脚 {pin.number} 复用功能集合与真值存在差异（不阻断）",
                 subject=pin.number,
                 detail=f"提取 {sorted(frozenset(pin.alt_functions))} vs "
                        f"真值 {sorted(truth_pin.alt_functions)}")


def _check_channel_b_coverage(chip: ChipSpecIR, report: VerificationReport,
                              truth: TruthTable | None, mode: str) -> None:
    """四审 #7：通道 B 覆盖率门禁（用户拍板 CHANNEL_B_COVERAGE_MIN = 1.0 逐脚全覆盖）。

    - 受门槛模式（ground_truth / cross_model / deterministic_table / single_channel_unverified）：
      覆盖率 = |通道 B 编号 ∩ 通道 A 编号| / |通道 A 去重编号|；< 1.0（含通道 B 零产出）
      即追加 ``V3_CHANNEL_B_DEGRADED`` REVIEW_REQUIRED（L2 Exit 3），绝不静默 Exit 0 冒充
      双通道通过；``candidates`` 固定为 ``[ACK_CHANNEL_B_DEGRADED]``。
    - vlm_coarse：豁免引脚覆盖率，但必须落一条"结构粗检"INFO 标注。
    - offline_ir / none("")：豁免（离线复现 / 未声明通道 B），覆盖率字段记 None。
    """
    report.channel_b_mode = mode
    if mode == "vlm_coarse":
        _add(
            report,
            severity="INFO",
            code="V3_CHANNEL_B_VLM_COARSE",
            category="channel_b",
            message="通道 B 为 VLM 视觉结构粗检（仅核总脚数/四边分布/Pin1/电源地），"
                    "未逐脚核对引脚名，豁免引脚覆盖率门槛——结构粗检",
            subject="CHANNEL_B_COVERAGE",
        )
    elif mode in CHANNEL_B_EXEMPT_MODES:
        # offline_ir / none("")：豁免门禁，覆盖率字段保持 None（离线/未经提取验证语义由 CLI 标注）
        pass
    else:
        # 受门槛模式（ground_truth / cross_model / deterministic_table /
        # single_channel_unverified）以及一切未显式声明豁免的模式（防御性默认从严）：
        # 覆盖率 = |通道 B 编号 ∩ 通道 A 编号| / |通道 A 去重编号|；< 1.0（含通道 B 零产出）
        # 即追加 V3_CHANNEL_B_DEGRADED REVIEW_REQUIRED（L2 Exit 3），绝不静默 Exit 0 冒充
        # 双通道通过；candidates 固定为 [ACK_CHANNEL_B_DEGRADED]。
        pin_nums = {p.number.strip() for p in chip.pin_table.pins}
        truth_nums = {k.strip() for k in truth} if truth else set()
        if chip.package.has_exposed_pad:
            epad_num = (chip.package.epad_pin_number or str(chip.package.pin_count + 1)).strip()
            chip_alias = _resolve_unique_epad_alias(pin_nums, epad_num)
            truth_alias = _resolve_unique_epad_alias(truth_nums, epad_num)
            canon_pins = {epad_num if n == chip_alias else n for n in pin_nums}
            canon_truth = {epad_num if n == truth_alias else n for n in truth_nums}
        else:
            canon_pins = pin_nums
            canon_truth = truth_nums
        total = len(pin_nums)
        verified = len(canon_pins & canon_truth) if truth else 0
        coverage = (verified / total) if total > 0 else 0.0
        report.channel_b_verified_pins = verified
        report.channel_b_total_pins = total
        report.channel_b_coverage = round(coverage, 4)
        if coverage < CHANNEL_B_COVERAGE_MIN:
            _add(
                report,
                severity="REVIEW_REQUIRED",
                code="V3_CHANNEL_B_DEGRADED",
                category="channel_b",
                message=(
                    f"通道 B 覆盖率 {coverage:.1%}（{verified}/{total} 脚）低于逐脚全覆盖门槛 "
                    f"{CHANNEL_B_COVERAGE_MIN:.0%}，双通道零容错未达标（L2 人工签字放行）"
                ),
                subject="CHANNEL_B_COVERAGE",
                detail=(
                    f"channel_b_mode={mode}；verified/total={verified}/{total}；"
                    f"门槛={CHANNEL_B_COVERAGE_MIN}；签字值必须精确填写 "
                    f"\"{CHANNEL_B_ACK_VALUE}\"（其他任何值一律拒绝，allow_custom 对本项无效）"
                ),
                candidates=[CHANNEL_B_ACK_VALUE],
                suggestion=(
                    f"补齐通道 B（原厂真值 / 跨模型 / 确定性表格逐脚覆盖）后重跑；"
                    f"确认接受降级时在 pending_review.json 填 chosen_value="
                    f"\"{CHANNEL_B_ACK_VALUE}\""
                ),
            )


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


# 四审 #8：L2 裁决候选值白名单——自定义第三值的合法字符集与电源/地保留名黑名单
_CUSTOM_PIN_NAME_RE = re.compile(r"^[A-Za-z0-9_+#./-]{1,40}$")
_RESERVED_PIN_NAMES = frozenset({
    "GND", "VSS", "VDD", "VCC", "VEE", "AGND", "DGND", "AVSS", "DVSS",
    "PGND", "SGND", "VBAT", "VDDA", "VSSA", "VREF", "VCAP", "AVDD",
    "DVDD", "VBUS", "VIN", "VOUT", "NC",
})


def adjudication_reject_reason(item: AdjudicationItem,
                               candidates: list[str],
                               *,
                               exact_match_only: str | None = None) -> str | None:
    """L2 裁决候选值白名单校验（单一事实源，供裁决降级与 CLI 复验共用）。

    返回 ``None`` 表示放行；否则返回拒绝原因字符串。规则（四审 #8）：
    ① ``chosen_value``（strip 后）命中候选值白名单 → 放行；
    ② 未命中时必须显式 ``allow_custom=True`` 且 ``reviewer_note`` 非空，且
       自定义值不得为电源/地保留名（大小写不敏感）、不得含非法字符（仅允许
       ``A-Za-z0-9_+#./-``，长度 1~40）；否则拒绝并保持 ``REVIEW_REQUIRED``。
    四审 #7（用户拍板）：``exact_match_only`` 传入固定签字串（通道 B 覆盖率降级项为
    ``ACK_CHANNEL_B_DEGRADED``）时启用**精确匹配模式**——``chosen_value`` 必须逐字符
    等于该串，``allow_custom`` 自定义路径对这类问题完全无效。
    """
    chosen = item.chosen_value.strip()
    if exact_match_only is not None:
        if chosen == exact_match_only:
            return None
        return (f"该项为固定签字串校验：chosen_value 必须逐字符等于 "
                f"\"{exact_match_only}\"（当前 \"{chosen}\"），allow_custom 自定义路径无效")
    cand = {c.strip() for c in (candidates or []) if c and c.strip()}
    if cand and chosen in cand:
        return None
    if not item.allow_custom:
        return (f"chosen_value \"{chosen}\" 不在双通道候选值 "
                f"{sorted(cand) if cand else '<empty>'} 内，且未显式 allow_custom=true"
                "（防橡皮章裁决：若双通道皆错需自定义第三值，请置 allow_custom=true"
                " 并填写非空 reviewer_note）")
    if not item.reviewer_note.strip():
        return "allow_custom=true 必须同时提供非空 reviewer_note 审计留痕，当前为空"
    if chosen.upper() in _RESERVED_PIN_NAMES:
        return f"禁止将普通 IO 裁决为电源/地保留名 \"{chosen}\"（保留名集合 {_RESERVED_PIN_NAMES}）"
    if not _CUSTOM_PIN_NAME_RE.match(chosen):
        return (f"自定义引脚名 \"{chosen}\" 含非法字符或超长"
                "（仅允许 A-Za-z0-9_+#./-，长度 1~40）")
    return None


def apply_adjudications(report: VerificationReport,
                        adjudications: list[AdjudicationItem] | None) -> list[AdjudicationItem]:
    """L2 → 放行：仅当 pin_or_field 与 chosen_value 均非空、**chosen_value 命中该问题
    双通道候选值白名单**（或显式 ``allow_custom=True`` 且备注非空且通过保留名/字符集校验）
    且命中 subject 时降级为 INFO。

    返回**实际放行**的裁决项列表（四审 #8）——CLI 据此把签字值回写到引脚名，
    并对改名后的芯片重跑一轮 ``cross_check`` 复验；被拒绝的裁决项绝不放行、绝不改名。
    """
    accepted: list[AdjudicationItem] = []
    if not adjudications:
        return accepted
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
        reason = adjudication_reject_reason(
            hit, issue.candidates,
            exact_match_only=(CHANNEL_B_ACK_VALUE if issue.code == "V3_CHANNEL_B_DEGRADED"
                              else None),
        )
        if reason is not None:
            _add(report, severity="INFO", code="ADJUDICATION_REJECTED",
                 category="adjudication",
                 message=f"裁决被拒绝且绝不放行（候选值白名单校验失败）：{reason}",
                 subject=issue.subject,
                 detail=f"候选值白名单：{issue.candidates or '<empty>'}；"
                        f"chosen_value=\"{hit.chosen_value.strip()}\"；"
                        f"allow_custom={hit.allow_custom}")
            continue
        issue.severity = "INFO"
        chosen = hit.chosen_value.strip()
        cand = {c.strip() for c in issue.candidates if c and c.strip()}
        origin = "候选值白名单命中" if chosen in cand else "自定义第三值（allow_custom）"
        issue.detail = ((issue.detail or "") +
                        f"［已人工裁决放行（{origin}） → {chosen}；{hit.reviewer_note}］")
        accepted.append(hit)
    for unused in remaining:
        _add(report, severity="INFO", code="ADJUDICATION_UNUSED",
             category="adjudication",
             message=f"裁决项未命中任何待裁决问题（可能问题已消失或字段不符）："
                     f"{unused.pin_or_field} → {unused.chosen_value}",
             subject=unused.pin_or_field)
    return accepted


def cross_check(chip: ChipSpecIR,
                footprint: FootprintGeom | None = None,
                truth: TruthTable | None = None,
                adjudications: list[AdjudicationItem] | None = None,
                *,
                channel_b_mode: str = "none",
                ) -> VerificationReport:
    """对一颗芯片的 IR 做全部交叉校验并产出三级分级熔断报告。

    顺序：V1/V2 → V3（真值 + 规则引脚引用）→ 通道 B 覆盖率门禁（四审 #7，mode 详见
    ``_check_channel_b_coverage``）→ V4（封装自洽）→ V5（IPC 工艺）→ L2 裁决降级。
    报告状态（passed/needs_review/hard_halted/exit_code）全部由 issues 派生。
    """
    report = VerificationReport(subject=chip.part_number)
    _check_v1_v2(chip, report)
    _check_v3(chip, report, truth)
    _check_rule_pin_refs(chip, report)
    _check_channel_b_coverage(chip, report, truth, channel_b_mode)
    _check_v4(chip, report, footprint)
    _check_v5(chip, report, footprint)
    apply_adjudications(report, adjudications)
    return report
