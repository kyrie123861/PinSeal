"""芯片设计规则提取器（Phase 4）：布局/电气约束页 → DesignRulesIR。"""

from __future__ import annotations

import json

from pinseal.ingest.llm_client import (
    LLMCallMetrics,
    OpenAICompatibleClient,
    compact_json_schema,
)
from pinseal.ingest.pdf_locator import LocatedPage, format_pages_for_prompt
from pinseal.models import DesignRulesIR, PinTableIR

_RULES_SYSTEM_PROMPT = (
    "You are a senior PCB layout & SI/PI engineer extracting concrete hardware design rules from a chip datasheet.\n"
    "Rules:\n"
    "1. Return ONLY valid JSON matching the DesignRulesIR schema.\n"
    "2. Extract ONLY explicitly stated constraints: decoupling_rules, diff_pair_rules, "
    "power_track_rules, thermal_via_rule, keepout_rules, strapping_rules.\n"
    "3. Every single rule MUST include `evidence_page` (>= 1) and a short verbatim `quote`.\n"
    "4. Pin references (`pos_pin`, `neg_pin`, `target_pins`, `pin_number`, `anchor_pins`) MUST match the chip's pin numbers.\n"
    "5. Do NOT invent rules that are not present in the provided pages; empty lists are valid."
)


def _pin_index_summary(pin_table: PinTableIR | None, *, max_chars: int = 3000) -> str:
    if pin_table is None:
        return ""
    items = [f"{p.number}:{p.name}" for p in pin_table.pins]
    joined = ", ".join(items)
    return joined[:max_chars]


def extract_design_rules(
    pages: list[LocatedPage],
    client: OpenAICompatibleClient,
    *,
    chip_name: str,
    package_name: str,
    pin_table: PinTableIR | None = None,
) -> tuple[DesignRulesIR, LLMCallMetrics | None]:
    """从定位出的布局/规则页提取 DesignRulesIR（无规则页时返回空规则集且零额外 Token）。"""
    if not pages:
        return DesignRulesIR(), None
    schema = compact_json_schema(DesignRulesIR.model_json_schema())
    pin_index = _pin_index_summary(pin_table)
    pin_section = f"Known pin index (number:name): {pin_index}\n" if pin_index else ""
    user_prompt = (
        f"Target chip: {chip_name}\n"
        f"Target package: {package_name}\n"
        f"{pin_section}"
        f"JSON Schema:\n{json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}\n\n"
        "<datasheet_excerpt>\n"
        f"{format_pages_for_prompt(pages, max_chars=18_000)}\n"
        "</datasheet_excerpt>"
    )
    return client.complete_model(
        _RULES_SYSTEM_PROMPT,
        user_prompt,
        DesignRulesIR,
        schema_name="DesignRulesIR",
        task_label="extract_design_rules",
    )
