"""嘉立创 EDA 4.1.140 原生格式发射器与 CLI 桥接（Phase 3）。"""

from pinseal.eda.emitter_device import (
    build_device_attributes,
    emit_device_doc,
    format_tier3_note,
    tier3_attributes_from,
)
from pinseal.eda.emitter_footprint import emit_footprint_doc
from pinseal.eda.emitter_symbol import emit_symbol_doc
from pinseal.eda.lceda_cli import (
    FormatValidateResult,
    HeadlessDrcResult,
    format_validate,
    run_headless_drc,
    validate_format,
)
from pinseal.eda.project_builder import (
    BuildResult,
    ProjectPaths,
    ProjectUuids,
    build_project,
)
from pinseal.eda.record_writer import RecordStreamWriter
from pinseal.eda.rule_injector import (
    RuleInjectResult,
    ecfg_differential_pair_rows,
    inject_pcb_rules,
    net_for_pin,
    resolve_pad_nets,
)

__all__ = [
    "BuildResult",
    "FormatValidateResult",
    "HeadlessDrcResult",
    "ProjectPaths",
    "ProjectUuids",
    "RecordStreamWriter",
    "RuleInjectResult",
    "build_device_attributes",
    "build_project",
    "ecfg_differential_pair_rows",
    "emit_device_doc",
    "emit_footprint_doc",
    "emit_symbol_doc",
    "format_tier3_note",
    "format_validate",
    "inject_pcb_rules",
    "net_for_pin",
    "resolve_pad_nets",
    "run_headless_drc",
    "tier3_attributes_from",
    "validate_format",
]
