"""PinSeal 数据契约包（Phase 1）：IR / 几何 / 三级熔断验证报告。

公开 API 一览（全部 ``extra="forbid"``）：
- IR：``DimensionRange`` ``PinSpec`` ``PinTableIR`` ``PackageDimsIR`` ``DesignRulesIR``
  （含 6 类规则模型）``ChipSpecIR``
- 几何：``PadGeom`` ``PolylineGeom`` ``StencilAperture`` ``ThermalViaGeom``（别名
  ``ThermalVia``）``FootprintGeom`` ``SymbolPinGeom`` ``SymbolUnitGeom`` ``SymbolGeom``
- 验证：``Severity`` ``CheckIssue`` ``VerificationReport`` ``AdjudicationItem``
"""

from pinseal.models.geometry import (
    BoardLayers,
    FootprintGeom,
    PadGeom,
    PolylineGeom,
    StencilAperture,
    SymbolGeom,
    SymbolPinGeom,
    SymbolSide,
    SymbolUnitGeom,
    ThermalVia,
    ThermalViaGeom,
    ViaInPadMode,
)
from pinseal.models.ir import (
    AuditContextIR,
    ChipSpecIR,
    DecouplingRule,
    DesignRulesIR,
    DiffPairRule,
    DimensionRange,
    ElectricalType,
    IngestMetricsAudit,
    KeepoutRule,
    ManualEpadFillAudit,
    PackageDimsIR,
    PackageFamily,
    PinSpec,
    PinTableIR,
    PowerTrackRule,
    StrappingRule,
    ThermalViaRule,
)
from pinseal.models.verification import (
    AdjudicationItem,
    CheckIssue,
    Severity,
    VerificationReport,
)

__all__ = [
    "AdjudicationItem",
    "AuditContextIR",
    "BoardLayers",
    "CheckIssue",
    "ChipSpecIR",
    "DecouplingRule",
    "DesignRulesIR",
    "DiffPairRule",
    "DimensionRange",
    "ElectricalType",
    "FootprintGeom",
    "IngestMetricsAudit",
    "KeepoutRule",
    "ManualEpadFillAudit",
    "PackageDimsIR",
    "PackageFamily",
    "PadGeom",
    "PinSpec",
    "PinTableIR",
    "PolylineGeom",
    "PowerTrackRule",
    "Severity",
    "StencilAperture",
    "StrappingRule",
    "SymbolGeom",
    "SymbolPinGeom",
    "SymbolSide",
    "SymbolUnitGeom",
    "ThermalVia",
    "ThermalViaGeom",
    "ThermalViaRule",
    "VerificationReport",
    "ViaInPadMode",
]
