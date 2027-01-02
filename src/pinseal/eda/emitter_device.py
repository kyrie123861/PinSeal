"""DEVICE 文档发射器（Phase 3）：ChipSpecIR + 符号/封装 uuid → DEVICE 元数据行流。

红线：DEVICE 文档**只有 DOCHEAD + META 两行**，**绝不写 CANVAS**（方案 2.2 第 3 条）；
同一 DEVICE uuid 在 `.esch2` 与 `.epcb2` 中成对内嵌（探针真机验证形态）。
Tier 3 规则（去耦距离 / Strapping）作为结构化扩展属性写入 ``attributes``
（诚实声明：非原生 DRC，由 pinseal verify 做补充审计，见 rules_manifest.json）。
"""

from __future__ import annotations

import json

from pinseal.eda.record_writer import RecordStreamWriter, meta_row
from pinseal.models import ChipSpecIR, DesignRulesIR

# Tier 3 元属性键（结构化 JSON 字符串，供 verify 审计与 HTML 报告消费）
TIER3_DECOUPLING_KEY = "PinSeal.Tier3.Decoupling"
TIER3_STRAPPING_KEY = "PinSeal.Tier3.Strapping"
TIER3_LAYOUT_GUIDELINES_KEY = "PinSeal.Tier3.LayoutGuidelines"
TIER3_NOTE_KEY = "PinSeal.Tier3.Note"


def build_device_attributes(
    chip: ChipSpecIR,
    *,
    symbol_uuid: str,
    footprint_uuid: str,
    tier3_attributes: dict[str, str] | None = None,
    designator: str = "U?",
) -> dict[str, str]:
    """组装 DEVICE attributes（全部字符串值，照抄探针真机键集 + Tier 3 扩展）。"""
    attributes: dict[str, str] = {
        "Symbol": symbol_uuid,
        "Footprint": footprint_uuid,
        "Designator": designator,
        "Convert to PCB": "yes",
        "Add into BOM": "yes",
        "Name": chip.part_number,
        "Manufacturer Part": chip.part_number,
    }
    if tier3_attributes:
        attributes.update(tier3_attributes)
    return {k: str(v) for k, v in attributes.items()}


def emit_device_doc(
    w: RecordStreamWriter,
    *,
    device_uuid: str,
    title: str,
    attributes: dict[str, str],
    update_time: int,
    tags: list[str] | None = None,
) -> None:
    """写出一个 DEVICE 文档（DOCHEAD + META，无 CANVAS）。"""
    w.dochead("DEVICE", device_uuid, update_time)
    meta_row(w, {
        "title": title,
        "tags": list(tags or ["PinSeal"]),
        "source": "",
        "images": [],
        "attributes": {k: str(v) for k, v in attributes.items()},
    })


def _prov_fields(rule: object) -> dict[str, str]:
    out: dict[str, str] = {}
    for k in ("source_file", "source_kind", "quote_sha256"):
        v = getattr(rule, k, None)
        if v:
            out[k] = str(v)
    return out


def tier3_attributes_from(rules: DesignRulesIR) -> dict[str, str]:
    """从 DesignRulesIR 提取 Tier 3 结构化元属性（去耦 / Strapping，含 PDF 页码与来源哈希溯源）。"""
    out: dict[str, str] = {}
    if rules.decoupling_rules:
        out[TIER3_DECOUPLING_KEY] = json.dumps(
            [{"target_pins": r.target_pins, "cap_value": r.cap_value,
              "max_distance_mm": r.max_distance_mm, "evidence_page": r.evidence_page,
              **_prov_fields(r)}
             for r in rules.decoupling_rules],
            ensure_ascii=False, separators=(",", ":"))
    if rules.strapping_rules:
        out[TIER3_STRAPPING_KEY] = json.dumps(
            [{"pin_number": r.pin_number, "pin_name": r.pin_name,
              "default_state": r.default_state, "pull_resistor_ohm": r.pull_resistor_ohm,
              "evidence_page": r.evidence_page, "quote": r.quote,
              **_prov_fields(r)}
             for r in rules.strapping_rules],
            ensure_ascii=False, separators=(",", ":"))
    if rules.layout_guidelines:
        out[TIER3_LAYOUT_GUIDELINES_KEY] = json.dumps(
            [{"domain": r.domain, "topic": r.topic, "value": r.value, "unit": r.unit,
              "evidence_page": r.evidence_page, "quote": r.quote,
              **_prov_fields(r)}
             for r in rules.layout_guidelines],
            ensure_ascii=False, separators=(",", ":"))
    return out


def _fmt_source_ref(rule: object) -> str:
    sf = getattr(rule, "source_file", None)
    qh = getattr(rule, "quote_sha256", None)
    page = getattr(rule, "evidence_page", "")
    parts = [f"p.{page}"]
    if sf:
        parts.insert(0, str(sf))
    if qh:
        parts.append(f"sha={str(qh)[:8]}")
    return " ".join(parts)


def format_tier3_note(rules: DesignRulesIR) -> str | None:
    """将 Tier 3 规则格式化为原理图可读注释（无 Tier 3 规则时返回 None）。"""
    parts: list[str] = []
    for r in rules.decoupling_rules:
        pins = ",".join(r.target_pins)
        parts.append(
            f"Decoupling[{pins}]: {r.cap_value} <= {r.max_distance_mm}mm ({_fmt_source_ref(r)})")
    for r in rules.strapping_rules:
        pull = f" {int(r.pull_resistor_ohm)}ohm" if r.pull_resistor_ohm is not None else ""
        parts.append(
            f"Strapping[{r.pin_name}#{r.pin_number}]: {r.default_state}{pull} "
            f"({_fmt_source_ref(r)})")
    return " | ".join(parts) if parts else None
