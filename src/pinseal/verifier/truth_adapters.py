"""原厂真值锚点加载适配器（通道 B 最高置信度源，方案 §3.1 Stage 2 ①）。

支持两种真值来源（均为纯标准库实现，零 PDF/LLM/网络依赖）：
1. **轻量 JSON 真值表**（`cases/case01.../ground_truth_pins.json`，源自 ST CubeMX，
   标明来源）：``{"part_number": "...", "pins": [{"number","name","alt_functions"}]}``；
2. **STM32CubeMX Pinout XML**（``db/mcu/STM32G431C(6-8-B)Tx.xml``）：容错解析
   ``<Pin>`` 节点的 ``PinNumber`` / ``PinName`` / ``Signal`` 字段。
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TruthPin:
    """真值引脚（名称比较 + 复用功能集合比较）。"""

    number: str
    name: str
    alt_functions: frozenset[str]


TruthTable = dict[str, TruthPin]


def load_truth_json(path: Path) -> TruthTable:
    """加载轻量 JSON 真值表。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    table: TruthTable = {}
    for entry in data.get("pins", []):
        number = str(entry.get("number", "")).strip()
        if not number:
            continue
        table[number] = TruthPin(
            number=number,
            name=str(entry.get("name", "")).strip(),
            alt_functions=frozenset(str(a) for a in entry.get("alt_functions", [])),
        )
    return table


def _local_name(tag: str) -> str:
    """剥离 XML 命名空间前缀（``{http://...}Pin`` → ``Pin``）。"""
    return tag.rsplit("}", 1)[-1]


def load_truth_cubemx_xml(path: Path) -> TruthTable:
    """加载 STM32CubeMX Pinout XML（兼容真实带命名空间属性格式与子元素兜底）。

    真实 ST CubeMX MCU XML 形态（如 ``STM32G431C(6-8-B)Tx.xml``）：
    ``<Pin Name="PA0" Position="10" Type="I/O"><Signal Name="ADC1_IN1"/></Pin>``
    同时兼容历史/测试用子元素形态：
    ``<Pin><PinNumber>10</PinNumber><PinName>PA0</PinName><Signal>ADC1_IN1</Signal></Pin>``
    """
    root = ET.parse(Path(path)).getroot()
    table: TruthTable = {}
    for node in root.iter():
        if _local_name(node.tag) != "Pin":
            continue
        number = (node.attrib.get("Position") or node.attrib.get("PinNumber") or "").strip()
        name = (node.attrib.get("Name") or node.attrib.get("PinName") or "").strip()
        if not number or not name:
            for child in node:
                cname = _local_name(child.tag)
                if cname == "PinNumber" and not number:
                    number = (child.text or "").strip()
                elif cname == "PinName" and not name:
                    name = (child.text or "").strip()
        if not number or not name:
            continue
        alt: set[str] = set()
        for desc in node.iter():
            if _local_name(desc.tag) != "Signal":
                continue
            sig_name = (desc.attrib.get("Name") or desc.text or "").strip()
            if sig_name:
                alt.add(sig_name)
        table[number] = TruthPin(number=number, name=name,
                                 alt_functions=frozenset(alt))
    return table
