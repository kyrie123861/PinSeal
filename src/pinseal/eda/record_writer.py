"""`.esch2` / `.epcb2` / `.ecfg` 容器行流写入器（Phase 3）。

行格式红线（Phase 0.5 真机实测，docs/lceda_4.1.140_spike_findings.md §二）：
- 每行 ``{"type":"T","ticket":N,"id":"…"}||{body}``；body 紧凑 JSON（``separators=(',',':')``）；
- **纯 LF** 换行（禁止 CRLF）；
- **除最后一行外每行末尾带 ``|``**，最后一行不带（末行多 ``|`` 会报 ``DATA_NOT_JSON``）；
- ``ticket`` 单调递增；``DOCHEAD`` 无 ``id``；
- ``DEVICE`` / ``CONFIG`` / ``SCH`` 文档不写 ``CANVAS``（由发射器保证，本模块提供文档类型注记）。
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

EDIT_VERSION = "4.1.140"

# 不允许携带 CANVAS 行的文档类型（方案 2.2 第 3 条红线）
NO_CANVAS_DOC_TYPES = frozenset({"DEVICE", "CONFIG", "SCH"})


def dump_row_id(row_id: str | list | tuple | None) -> str | None:
    """行 id 归一化：JSON 数组式 id（键式 id）序列化为紧凑 JSON 串。"""
    if row_id is None:
        return None
    if isinstance(row_id, (list, tuple)):
        return json.dumps(list(row_id), ensure_ascii=False, separators=(",", ":"))
    return row_id


class RecordStreamWriter:
    """容器行流：纯 LF、除末行外每行尾 ``|``、ticket 单调递增。"""

    def __init__(self, *, edit_version: str = EDIT_VERSION) -> None:
        self._edit_version = edit_version
        self._ticket = 0
        self._lines: list[str] = []
        self._doc_types: list[str] = []

    # -- ticket ---------------------------------------------------------------

    def next_ticket(self) -> int:
        self._ticket += 1
        return self._ticket

    @property
    def row_count(self) -> int:
        return len(self._lines)

    # -- 行 ------------------------------------------------------------------

    def row(
        self,
        row_type: str,
        body: Mapping,
        row_id: str | list | tuple | None = None,
        *,
        ticket: int | None = None,
    ) -> None:
        head: dict = {"type": row_type, "ticket": ticket or self.next_ticket()}
        rid = dump_row_id(row_id)
        if rid is not None:
            head["id"] = rid
        body_json = json.dumps(dict(body), ensure_ascii=False, separators=(",", ":"))
        self._lines.append(f"{json.dumps(head, ensure_ascii=False)}||{body_json}|")

    def dochead(self, doc_type: str, uuid: str, update_time: int) -> None:
        """文档首行（无 id）。``client`` 16-hex 客户端标识照真机口径。"""
        self.row(
            "DOCHEAD",
            {
                "docType": doc_type,
                "client": "0f1e2d3c4b5a6978",
                "uuid": uuid,
                "updateTime": update_time,
                "version": str(update_time),
                "editVersion": self._edit_version,
                "user": {},
            },
            ticket=self.next_ticket(),
        )
        self._doc_types.append(doc_type)

    # -- 文档级注记（发射器守卫用） ------------------------------------------

    def canvas_forbidden(self) -> bool:
        """当前文档是否禁止写 CANVAS（DEVICE/CONFIG/SCH 红线）。"""
        return bool(self._doc_types) and self._doc_types[-1] in NO_CANVAS_DOC_TYPES

    # -- 输出 ----------------------------------------------------------------

    def text(self) -> str:
        """合并为容器文件文本：join 后剥掉末行多余的 ``|``（实测合法写法）。"""
        return "\n".join(self._lines).rstrip("|")

    def write_to(self, path: Path) -> Path:
        """写盘：UTF-8、纯 LF（显式 ``newline="\\n"``），原子替换（临时文件 + os.replace），
        杜绝进程中断留下半截容器文件。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp~")
        tmp.write_text(self.text(), encoding="utf-8", newline="\n")
        os.replace(tmp, path)
        return path


# ---------------------------------------------------------------- 共享行模板

# 照抄真机封装/PCB 文档层配置（LayerId, LayerType, LayerName, 颜色）
LAYER_SET: tuple[tuple[int, str, str, str], ...] = (
    (1, "TOP", "Top Layer", "#ff0000"),
    (2, "BOTTOM", "Bottom Layer", "#0000ff"),
    (3, "TOP_SILK", "Top Silkscreen Layer", "#ffcc00"),
    (4, "BOT_SILK", "Bottom Silkscreen Layer", "#66cc33"),
    (7, "TOP_PASTE_MASK", "Top Paste Mask Layer", "#808080"),
    (8, "BOT_PASTE_MASK", "Bottom Paste Mask Layer", "#800000"),
    (5, "TOP_SOLDER_MASK", "Top Solder Mask Layer", "#800080"),
    (6, "BOT_SOLDER_MASK", "Bottom Solder Mask Layer", "#aa00ff"),
    (57, "OTHER", "Ratline Layer", "#6464ff"),
    (11, "OUTLINE", "Board Outline Layer", "#ff00ff"),
    (12, "MULTI", "Multi-Layer", "#ffffff"),
    (13, "DOCUMENT", "Document Layer", "#ffffff"),
    (48, "COMPONENT_SHAPE", "Component Shape Layer", "#ffffff"),
    (9, "TOP_ASSEMBLY", "Top Assembly Layer", "#ffffff"),
)

# PCB 主文档 PRIMITIVE 可见性行的 14 个名称（照抄真机）
PRIMITIVE_NAMES: tuple[str, ...] = (
    "ALL", "COMPONENT", "PROPERTY", "TRACK", "FPC_STIFFENER", "TESTPOINT",
    "PAD", "VIA", "SUTUREHOLE", "TEXT", "IMAGE", "PICTURE", "DIMENSION",
    "BOARDOUTLINE",
)


def meta_row(w: RecordStreamWriter, body: Mapping) -> None:
    w.row("META", body, row_id="META")


def canvas_sch_row(w: RecordStreamWriter) -> None:
    """简化 CANVAS（SYMBOL / SCH_PAGE 专用，Y-up）。"""
    if w.canvas_forbidden():
        raise ValueError(f"文档 {w._doc_types[-1]} 禁止写 CANVAS（DEVICE/CONFIG/SCH 红线）")
    w.row("CANVAS", {"originX": 0, "originY": 0, "yAxisDirection": "up"}, row_id="CANVAS")


def canvas_pcb_row(w: RecordStreamWriter) -> None:
    """完整 CANVAS（PCB / FOOTPRINT 专用；grid/snap 写盘 ×10 口径照抄真机）。"""
    if w.canvas_forbidden():
        raise ValueError(f"文档 {w._doc_types[-1]} 禁止写 CANVAS（DEVICE/CONFIG/SCH 红线）")
    w.row("CANVAS", {
        "originX": 0, "originY": 0, "unit": "mil",
        "gridXSize": 100, "gridYSize": 100,
        "snapXSize": 0.5, "snapYSize": 0.5,
        "altSnapXSize": 1, "altSnapYSize": 1,
        "gridType": "NONE", "multiGridType": "NONE", "multiGridRatio": 5,
        "highlightValue": 0.5, "layerBrightness": "NORMAL",
    }, row_id="CANVAS")


def layer_rows(w: RecordStreamWriter) -> None:
    for layer_id, layer_type, layer_name, color in LAYER_SET:
        w.row("LAYER", {
            "layerType": layer_type, "layerName": layer_name,
            "use": True, "show": True, "locked": False,
            "activeColor": color, "activateTransparency": 1,
            "inactiveColor": color, "inactiveTransparency": 1,
        }, row_id=["LAYER", layer_id])


def primitive_rows(w: RecordStreamWriter) -> None:
    # JLCEDA Pro 4.1.148+ 严格 SCHEMA_TYPE：transparency(number)/viewMode(EPrimitiveViewMode)
    # 均为非必需非空字段，不可写 null；省略即可兼容 4.1.140 与 4.1.148+。
    for name in PRIMITIVE_NAMES:
        w.row("PRIMITIVE", {"display": True, "pick": True},
              row_id=["PRIMITIVE", name])


def active_layer_row(w: RecordStreamWriter, layer_id: int = 1) -> None:
    w.row("ACTIVE_LAYER", {"layerId": layer_id}, row_id="ACTIVE_LAYER")


def rule_template_row(w: RecordStreamWriter, name: str) -> None:
    w.row("RULE_TEMPLATE", {"name": name}, row_id="RULE_TEMPLATE")
