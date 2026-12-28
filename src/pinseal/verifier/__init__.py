"""零容错交叉验证包（Phase 2）：V1~V5 校验、三级分级熔断、原厂真值适配。"""

from pinseal.verifier.cross_check import cross_check
from pinseal.verifier.truth_adapters import (
    TruthPin,
    TruthTable,
    load_truth_cubemx_xml,
    load_truth_json,
)

__all__ = [
    "TruthPin",
    "TruthTable",
    "cross_check",
    "load_truth_cubemx_xml",
    "load_truth_json",
]
