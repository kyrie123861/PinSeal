"""确定性数学求解器包（Phase 2）：IPC-7351B / IPC-7525 / 符号拆 Unit。

全部为纯 Python 确定性实现，**零 LLM 参与**；输出 Phase 1 数据契约模型。
"""

from pinseal.solvers.ipc7351 import (
    FAB_TOLERANCE_MM,
    PLACEMENT_TOLERANCE_MM,
    AxisSolve,
    JEDECValues,
    jdec_values,
    solve_axis,
    solve_footprint,
)
from pinseal.solvers.stencil_thermal import (
    AREA_RATIO_MIN,
    ASPECT_RATIO_MIN,
    COVERAGE_MAX,
    COVERAGE_MIN,
    STENCIL_THICKNESS_MM,
    StencilResult,
    StencilViolationError,
    solve_stencil,
    solve_thermal_vias,
)
from pinseal.solvers.symbol_partition import build_symbol_layout

__all__ = [
    "AREA_RATIO_MIN",
    "ASPECT_RATIO_MIN",
    "COVERAGE_MAX",
    "COVERAGE_MIN",
    "FAB_TOLERANCE_MM",
    "PLACEMENT_TOLERANCE_MM",
    "STENCIL_THICKNESS_MM",
    "AxisSolve",
    "JEDECValues",
    "StencilResult",
    "StencilViolationError",
    "build_symbol_layout",
    "jdec_values",
    "solve_axis",
    "solve_footprint",
    "solve_stencil",
    "solve_thermal_vias",
]
