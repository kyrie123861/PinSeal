"""IPC-7525 散热盘分块钢网与散热过孔阵求解（100% 确定性，零 LLM）。方案 §4.3。

- 钢网：自动选网格 (Nx, Ny) → 反解开窗 (ax, ay) → IPC-7525 双重公式验收
  （覆盖率 ∈ [0.50, 0.75]、宽高比 ≥ 1.50、面积比 ≥ 0.66），不达标自动缩网格重算；
- 过孔阵（嘉立创 2/4/6 层塞孔工艺感知）：
  * 6L + ``resin_plugged_6l``：EPAD 内均匀阵列（孔缘距盘边 ≥ 0.45 mm，推荐 0.30 mm 孔避开小孔费）；
  * 2L/4L + ``web_placed_or_tented_2l4l``：优先排布在分块钢网**筋位（Web）十字交叉处**
    （避开锡膏窗口中心，防回流漏锡），由 verifier 产出显著 WARNING；
  * ``none``：不打盘中孔，返回空列表。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from pinseal.models import StencilAperture, ThermalViaGeom, ThermalViaRule

# 方案 §4.3 默认参数
STENCIL_THICKNESS_MM = 0.12     # 嘉立创 SMT 常用 0.12mm 激光钢网
TARGET_COVERAGE = 0.60          # 目标覆盖率 C ∈ [0.55, 0.70]
MIN_WEB_MM = 0.25               # 最小筋宽 w_web
EDGE_MARGIN_MM = 0.15           # 边距缩进 m_edge
COVERAGE_MIN = 0.50             # IPC-7525 验收下限（主方案 §6.1 硬门槛）
COVERAGE_MAX = 0.75             # IPC-7525 验收上限（主方案 §6.1 硬门槛 50%–75%）
ASPECT_RATIO_MIN = 1.50         # 宽高比验收下限
AREA_RATIO_MIN = 0.66           # 面积比验收下限

WINDOW_IDEAL_MIN_MM = 0.8       # 单窗理想边长区间
WINDOW_IDEAL_MAX_MM = 1.4
WINDOW_TARGET_MM = 1.2          # 选网格用的理想边长
FORCE_GRID2_PAD_MM = 2.2        # Px,Py ≥ 2.2 强制 Nx,Ny ≥ 2
VIA_EDGE_CLEARANCE_MM = 0.45    # 过孔孔缘距散热盘边 ≥ 0.45 mm


class StencilViolationError(ValueError):
    """所有候选网格均无法通过 IPC-7525 双重验收（调用方转 V5 ERROR 熔断）。"""


@dataclass
class StencilResult:
    """钢网求解结果（开窗 + 筋位线 + 汇总指标）。"""

    apertures: list[StencilAperture] = field(default_factory=list)
    web_x_lines_mm: list[float] = field(default_factory=list)
    web_y_lines_mm: list[float] = field(default_factory=list)
    coverage_actual: float = 0.0
    summary: dict[str, float | int | str] = field(default_factory=dict)


def _pick_grid(pad_x_mm: float, pad_y_mm: float) -> list[tuple[int, int]]:
    """候选网格：理想开窗反推初值，逐轴递减兜底（≥2.2mm 强制 Nx,Ny ≥ 2，绝不退化单窗）。"""
    nx0 = max(1, round(pad_x_mm / WINDOW_TARGET_MM))
    ny0 = max(1, round(pad_y_mm / WINDOW_TARGET_MM))
    min_nx = 2 if pad_x_mm >= FORCE_GRID2_PAD_MM else 1
    min_ny = 2 if pad_y_mm >= FORCE_GRID2_PAD_MM else 1
    nx0 = max(min_nx, nx0)
    ny0 = max(min_ny, ny0)
    candidates: list[tuple[int, int]] = []
    for dx in (0, -1, -2):
        for dy in (0, -1, -2):
            nx, ny = nx0 + dx, ny0 + dy
            if nx >= min_nx and ny >= min_ny:
                candidates.append((nx, ny))
    return candidates


def solve_stencil(pad_x_mm: float, pad_y_mm: float,
                  thickness_mm: float = STENCIL_THICKNESS_MM,
                  target_coverage: float = TARGET_COVERAGE,
                  web_mm: float = MIN_WEB_MM,
                  edge_mm: float = EDGE_MARGIN_MM) -> StencilResult:
    """散热焊盘分块钢网求解（IPC-7525，方案 §4.3 第 1~3 条）。

    任一候选网格均不达标时抛 :class:`StencilViolationError`（→ V5 ERROR 熔断）；
    非正入参（尺寸/厚度/目标覆盖率）直接抛 ``ValueError``。
    """
    if pad_x_mm <= 0 or pad_y_mm <= 0:
        raise ValueError(f"EPAD 尺寸必须为正数：{pad_x_mm}x{pad_y_mm}mm")
    if thickness_mm <= 0:
        raise ValueError(f"钢网厚度必须为正数：{thickness_mm}mm")
    if target_coverage <= 0:
        raise ValueError(f"目标覆盖率必须为正数：{target_coverage}")
    if web_mm < 0 or edge_mm < 0:
        raise ValueError(f"筋宽与边距不可为负：web={web_mm}, edge={edge_mm}")
    area_target = target_coverage * pad_x_mm * pad_y_mm
    last_error = ""
    for nx, ny in _pick_grid(pad_x_mm, pad_y_mm):
        ux = pad_x_mm - 2 * edge_mm - (nx - 1) * web_mm
        uy = pad_y_mm - 2 * edge_mm - (ny - 1) * web_mm
        if ux <= 0 or uy <= 0:
            last_error = f"可用区域为负（Nx={nx}, Ny={ny}）"
            continue
        per_x = ux / nx
        per_y = uy / ny
        k = math.sqrt(area_target / (ux * uy))
        ax = min(per_x, per_x * k)
        ay = min(per_y, per_y * k)
        if ax < WINDOW_IDEAL_MIN_MM or ay < WINDOW_IDEAL_MIN_MM:
            last_error = f"开窗 {ax:.3f}x{ay:.3f} 低于理想下限 {WINDOW_IDEAL_MIN_MM}mm"
            # 仍继续验收（小 EPAD 允许更小开窗，只要公式达标）
        coverage = nx * ny * ax * ay / (pad_x_mm * pad_y_mm)
        aspect = min(ax, ay) / thickness_mm
        area_ratio = ax * ay / (2 * (ax + ay) * thickness_mm)
        if not (COVERAGE_MIN <= coverage <= COVERAGE_MAX):
            last_error = f"覆盖率 {coverage:.3f} 超出 [{COVERAGE_MIN}, {COVERAGE_MAX}]"
            continue
        if aspect < ASPECT_RATIO_MIN:
            last_error = f"宽高比 {aspect:.3f} < {ASPECT_RATIO_MIN}"
            continue
        if area_ratio < AREA_RATIO_MIN:
            last_error = f"面积比 {area_ratio:.3f} < {AREA_RATIO_MIN}"
            continue

        # 对称布局：窗口组居中，记录开窗中心与筋位线
        total_x = nx * ax + (nx - 1) * web_mm
        total_y = ny * ay + (ny - 1) * web_mm
        start_x = -total_x / 2 + ax / 2
        start_y = -total_y / 2 + ay / 2
        step_x = ax + web_mm
        step_y = ay + web_mm
        apertures: list[StencilAperture] = []
        for ix in range(nx):
            for iy in range(ny):
                cx = round(start_x + ix * step_x, 4)
                cy = round(start_y + iy * step_y, 4)
                apertures.append(StencilAperture(
                    center_x_mm=cx, center_y_mm=cy,
                    width_mm=round(ax, 4), height_mm=round(ay, 4),
                    area_mm2=round(ax * ay, 4),
                    area_ratio=round(area_ratio, 4),
                    aspect_ratio=round(aspect, 4)))
        # 筋位线 = 相邻窗口之间的间隙中心：window j 右缘 + web/2
        web_x = [round(start_x + ax / 2 + j * step_x + web_mm / 2, 4)
                 for j in range(nx - 1)]
        web_y = [round(start_y + ay / 2 + j * step_y + web_mm / 2, 4)
                 for j in range(ny - 1)]
        summary: dict[str, float | int | str] = {
            "Nx": nx, "Ny": ny,
            "thickness_mm": round(thickness_mm, 4),
            "target_coverage": round(target_coverage, 4),
            "coverage_actual": round(coverage, 4),
            "aspect_ratio_min": round(aspect, 4),
            "area_ratio_min": round(area_ratio, 4),
            "window_x_mm": round(ax, 4), "window_y_mm": round(ay, 4),
        }
        return StencilResult(apertures=apertures, web_x_lines_mm=web_x,
                             web_y_lines_mm=web_y, coverage_actual=coverage,
                             summary=summary)
    raise StencilViolationError(
        f"IPC-7525 无可用网格：{pad_x_mm}x{pad_y_mm}mm EPAD；最后失败原因：{last_error}")


def _uniform_grid_count(half_free_mm: float, pitch_mm: float) -> int:
    """中心对称均匀阵列的最大格数：每格占 pitch，(n-1)/2 * pitch ≤ half_free。

    支持偶数阵列（如 2.6–3.3 mm 散热盘在 1.0 mm 间距下对称放 2×2）。
    """
    if half_free_mm < 0:
        return 0
    if pitch_mm <= 0:
        return 1
    return int((2 * half_free_mm + 1e-9) / pitch_mm) + 1


def solve_thermal_vias(pad_x_mm: float, pad_y_mm: float, rule: ThermalViaRule,
                       stencil: StencilResult | None = None) -> list[ThermalViaGeom]:
    """散热过孔阵（嘉立创 2/4/6 层塞孔工艺感知，方案 §4.3 第 4 条）。

    - ``resin_plugged_6l``：EPAD 内均匀阵列，孔缘距盘边 ≥ 0.45 mm；
    - ``web_placed_or_tented_2l4l``：排布在钢网筋位十字交叉处（越界坐标向盘内收敛）；
    - ``none``：空列表。
    """
    if rule.via_in_pad_mode == "none":
        return []

    via_pad_half = rule.pad_mm / 2
    max_center_x = pad_x_mm / 2 - VIA_EDGE_CLEARANCE_MM - via_pad_half
    max_center_y = pad_y_mm / 2 - VIA_EDGE_CLEARANCE_MM - via_pad_half
    if max_center_x < 0 or max_center_y < 0:
        # 极小 EPAD 无法满足 0.45mm 边缘留白：若可容纳中心单孔（单边留白 >=0.10mm）则退化单孔，否则不打孔
        if pad_x_mm >= rule.pad_mm + 0.20 and pad_y_mm >= rule.pad_mm + 0.20:
            return [ThermalViaGeom(
                center_x_mm=0.0, center_y_mm=0.0,
                drill_mm=rule.drill_mm, pad_mm=rule.pad_mm, net=rule.target_net)]
        return []

    if rule.via_in_pad_mode == "resin_plugged_6l":
        nx = max(1, _uniform_grid_count(max_center_x, rule.pitch_mm))
        ny = max(1, _uniform_grid_count(max_center_y, rule.pitch_mm))
        xs = [(i - (nx - 1) / 2) * rule.pitch_mm for i in range(nx)]
        ys = [(j - (ny - 1) / 2) * rule.pitch_mm for j in range(ny)]
        centers = [(x, y) for x in xs for y in ys]
    else:  # web_placed_or_tented_2l4l：筋位十字交叉处
        min_spacing = max(rule.pitch_mm, rule.pad_mm + 0.15)
        web_x: list[float] = []
        web_y: list[float] = []
        if stencil is not None:
            # 越出安全区的筋线直接过滤（绝不 clamp——防过孔重叠/侵入锡膏开窗）
            web_x = sorted({v for v in stencil.web_x_lines_mm
                            if abs(v) <= max_center_x + 1e-9})
            web_y = sorted({v for v in stencil.web_y_lines_mm
                            if abs(v) <= max_center_y + 1e-9})
        candidates = [(x, y) for x in web_x for y in web_y]
        centers = []
        for x, y in sorted(candidates):  # 贪心稀疏化：保证两两孔心距 ≥ 最小间距
            if all(math.hypot(x - px, y - py) >= min_spacing - 1e-9 for px, py in centers):
                centers.append((x, y))
        if not centers:
            # 无可用筋位时退化为盘中心单孔（max_center ≥ 0 已保证单孔可容）
            centers = [(0.0, 0.0)]

    vias: list[ThermalViaGeom] = []
    seen: set[tuple[float, float]] = set()
    for cx, cy in centers:
        key = (round(cx, 3), round(cy, 3))
        if key in seen:
            continue
        seen.add(key)
        vias.append(ThermalViaGeom(
            center_x_mm=round(cx, 4), center_y_mm=round(cy, 4),
            drill_mm=rule.drill_mm, pad_mm=rule.pad_mm, net=rule.target_net))
    return vias
