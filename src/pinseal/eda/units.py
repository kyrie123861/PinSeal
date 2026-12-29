"""嘉立创 EDA 4.1.140 三套单位体系与 id 生成（Phase 3 发射器基础）。

单位终审口径（PROJECT_STATE 3.2 / docs/lceda_4.1.140_spike_findings.md §七）：
- ``FOOTPRINT`` / ``PCB`` 图元坐标与尺寸 = **mil**（即使 ``CANVAS.unit`` 写 ``"mm"``）；
- ``.epcb2`` 盘上 ``TRuleContext`` 长度数值 = **1 unit = 1 mil**（``unit: "mil"``，严禁再除以 10；
  已由强模型 15 mil vs 25 mil 真机 DRC 实测定案）；
- ``SYMBOL`` / ``SCH_PAGE`` 坐标 = 画布单位（1 unit = 10 mil = 0.01 inch），Y-up。
"""

from __future__ import annotations

import time
import uuid

# 1 mm 的 mil 数（精确换算系数，勿用 39.37 近似）
MM_TO_MIL = 1000.0 / 25.4
# 1 mm 的符号画布单位数（1 canvas unit = 10 mil）
MM_TO_CANVAS = 100.0 / 25.4


def mm_to_mil(mm: float) -> float:
    """毫米 → mil（PCB/封装域图元与盘上规则数值通用，1:1 写入）。"""
    return mm * MM_TO_MIL


def mil_to_mm(mil: float) -> float:
    """mil → 毫米。"""
    return mil / MM_TO_MIL


def mm_to_sch_canvas(mm: float) -> float:
    """毫米 → 符号画布单位（1 unit = 10 mil = 0.01 inch）。"""
    return mm * MM_TO_CANVAS


def round_mil(v: float, ndigits: int = 4) -> float:
    """写盘前 mil 数值圆整（方案 4.2：保留 4 位小数）。"""
    return round(v, ndigits)


def regular_deg(deg: float) -> float:
    """角度归一化到 ``[0, 360)``（TSchPin 实机口径：0=向右/LEFT、180=向左/RIGHT、90=向上/BOTTOM、270=向下/TOP）。"""
    return float(deg % 360.0)


def new_hex16() -> str:
    """图元 id：16 位小写十六进制（现行写盘端口径）。"""
    return uuid.uuid4().hex[:16]


def new_hex32() -> str:
    """工程 owner 等场景：32 位小写十六进制。"""
    return uuid.uuid4().hex


def now_ms() -> int:
    """当前时间戳（毫秒，DOCHEAD.updateTime / 工程描述符 updateTime 口径）。"""
    return int(time.time() * 1000)
