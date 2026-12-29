"""PDF 智能定向定位器（Phase 4，纯 PyMuPDF，零 LLM Token 消耗）。

职责（方案 §3.1 Stage 1 & Phase 4 清单）：
- 扫描整份原厂芯片 Datasheet PDF（支持 100–250 页多封装手册），定向抓取 3 类关键页：
  1. ``pinout_pages``：引脚定义表 / Pinout / 复用功能表页（默认配额 16 页 + 续表自动召回）；
  2. ``package_pages``：封装机械尺寸图 / MIN-NOM-MAX 尺寸表 / Land Pattern 页（精准匹配目标封装，
     自动降权竞品/非目标封装页如 UFQFPN48 vs LQFP48）；
  3. ``rule_pages``：布局指南 / 去耦电容 / 电源线宽 / 差分阻抗 / Strapping / 热过孔 / 禁布区页。
- 自动识别并降权目录页（Table of Contents），防止目录页抢占正文页配额；
- 仅对选中的关键页提取纯文本、PyMuPDF ``find_tables()`` 结构化表格及 250–300 DPI PNG 图片；
- 强制执行总字符/Token 预算上限（计入表格文本，按页均衡配额不丢尾部页，3 阶段合计 ≤ 25,000 tokens）。
"""

from __future__ import annotations

import contextlib
import io
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import fitz  # PyMuPDF

_LOG = logging.getLogger(__name__)

# ---------------------------------------------------------------- 关键词打分表

_PINOUT_PATTERNS: tuple[tuple[re.Pattern[str], float, str], ...] = (
    (re.compile(r"\bpin\s+definitions?\b", re.IGNORECASE), 6.0, "pin_definitions"),
    (re.compile(r"\bpin\s+descriptions?\b", re.IGNORECASE), 6.0, "pin_descriptions"),
    (re.compile(r"\bpinout\b|\bpin[\s-]out\b", re.IGNORECASE), 5.0, "pinout"),
    (re.compile(r"\bpin\s+(?:configuration|assignment|functions?|layout)\b", re.IGNORECASE), 5.0, "pin_config"),
    (re.compile(r"\balternate\s+functions?\b", re.IGNORECASE), 4.5, "alt_functions"),
    (re.compile(r"\bpin\s+(?:no\.?|num(?:ber)?|name|#)\b", re.IGNORECASE), 3.0, "pin_header"),
    (re.compile(
        r"(?<![A-Za-z0-9])(?:U?F?QFPN?|L?QFP|W?QFN|SOIC|DFN|HTSSOP|BGA)[\s\-_]?\d+(?![A-Za-z0-9])",
        re.IGNORECASE,
    ), 1.5, "pkg_ref"),
    (re.compile(r"\b(?:VDD|VDDA|VSS|VSSA|GND|VBAT|VBUS|NRST|BOOT0)\b"), 1.5, "power_pins"),
)

_PACKAGE_PATTERNS: tuple[tuple[re.Pattern[str], float, str], ...] = (
    (re.compile(r"\bpackage\s+(?:information|mechanical|dimensions?|outline)\b", re.IGNORECASE), 6.0, "pkg_info"),
    (re.compile(r"\bmechanical\s+(?:data|dimensions?|drawing)\b", re.IGNORECASE), 6.0, "mech_data"),
    (re.compile(r"\brecommended\s+land\s+pattern\b|\bland\s+pattern\b", re.IGNORECASE), 5.0, "land_pattern"),
    (re.compile(r"\bexposed\s+(?:thermal\s+)?pad\b|\bthermal\s+pad\b", re.IGNORECASE), 4.0, "exposed_pad"),
    (re.compile(r"\bMIN\b.{0,30}\bNOM\b.{0,30}\bMAX\b", re.IGNORECASE | re.DOTALL), 5.0, "min_nom_max"),
    (re.compile(r"\b(?:millimeters?|dimensions?\s+in\s+mm)\b", re.IGNORECASE), 2.5, "mm_units"),
    (re.compile(r"\bseating\s+plane\b|\bcoplanarity\b", re.IGNORECASE), 3.0, "seating_plane"),
    (re.compile(r"\b(?:D1|E1|b|e|L)\b.{0,40}\b0\.\d{2}\b"), 2.0, "dim_symbols"),
)

_RULE_PATTERNS: tuple[tuple[re.Pattern[str], float, str], ...] = (
    (re.compile(r"\b(?:pcb\s+)?layout\s+guidelines?\b|\blayout\s+considerations?\b", re.IGNORECASE), 6.0, "layout_guide"),
    (re.compile(r"\bdecoupling\b|\bbypass\s+capacitor\b", re.IGNORECASE), 5.0, "decoupling"),
    (re.compile(r"\bpower\s+supply\s+scheme\b|\bpower\s+distribution\b", re.IGNORECASE), 4.5, "power_scheme"),
    (re.compile(r"\bdifferential\s+pair\b|\b90\s*(?:Ω|ohm)\b|\bimpedance\b", re.IGNORECASE), 5.0, "diff_pair"),
    (re.compile(r"\bstrapping\s+pins?\b|\bboot\s+mode\b|\bBOOT0\b", re.IGNORECASE), 5.0, "strapping"),
    (re.compile(r"\bthermal\s+vias?\b|\bvia[\s-]in[\s-]pad\b|\bstencil\b", re.IGNORECASE), 4.5, "thermal_via"),
    (re.compile(r"\bkeep[\s-]?out\b|\bantenna\s+keep\b|\bprohibit\b", re.IGNORECASE), 5.0, "keepout"),
    (re.compile(r"\b(?:trace|track)\s+width\b|\bhigh[\s-]?current\b", re.IGNORECASE), 4.0, "track_width"),
    (re.compile(r"\b100\s*nF\b|\b0\.1\s*[uμ]F\b", re.IGNORECASE), 2.0, "cap_value"),
)

_TOC_HEADER_RE = re.compile(r"\btable\s+of\s+contents\b|^\s*contents\s*$", re.IGNORECASE | re.MULTILINE)
_DOT_LEADER_RE = re.compile(r"\.{5,}\s*\d+")
_PIN_ROW_LINE_RE = re.compile(
    r"^\s*(?:(?:\d{1,3}|-|—)\s+){1,4}[A-Z][A-Z0-9_/\-\+]{1,20}\b",
    re.MULTILINE,
)
_CONTINUED_RE = re.compile(r"\(\s*continued\s*\)|\btable\s+\d+.*continued\b|\bcont\.\s*\)", re.IGNORECASE)
_ANY_PKG_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(U?F?QFPN?|L?QFP|W?QFN|DFN|SOIC|HTSSOP|TSSOP|WLCSP|TFBGA|UFBGA|BGA)[\s\-_]*(\d+)(?![A-Za-z0-9])",
    re.IGNORECASE,
)

DEFAULT_MAX_TOTAL_CHARS = 96_000  # ≈ 24,000 tokens（安全低于单芯片 30,000 input tokens 红线）


@dataclass
class LocatedPage:
    """单页定位结果（1-indexed 页码 + 打分 + 文本 + 结构化表格 + 可选高分辨率 PNG）。"""

    page_number: int
    score: float
    matched_keywords: list[str] = field(default_factory=list)
    text: str = ""
    tables: list[list[list[str]]] = field(default_factory=list)
    image_path: Path | None = None


@dataclass
class LocatedDatasheet:
    """整份 PDF 定位结果（已按预算裁剪，total_chars 含文本与表格序列化开销）。"""

    pdf_path: Path
    total_pages: int
    pinout_pages: list[LocatedPage] = field(default_factory=list)
    package_pages: list[LocatedPage] = field(default_factory=list)
    rule_pages: list[LocatedPage] = field(default_factory=list)
    rendered_images: dict[int, Path] = field(default_factory=dict)
    total_chars: int = 0

    @property
    def estimated_tokens(self) -> int:
        """粗略输入 Token 估算（/4 基线，供单芯片 ≤ 30k tokens 预算审计）。"""
        return max(1, self.total_chars // 4) if self.total_chars > 0 else 0

    def summary(self) -> dict:
        return {
            "pdf_path": str(self.pdf_path).replace("\\", "/"),
            "total_pages": self.total_pages,
            "pinout_pages": [p.page_number for p in self.pinout_pages],
            "package_pages": [p.page_number for p in self.package_pages],
            "rule_pages": [p.page_number for p in self.rule_pages],
            "rendered_images": {str(k): str(v).replace("\\", "/")
                                for k, v in self.rendered_images.items()},
            "total_chars": self.total_chars,
            "estimated_tokens": self.estimated_tokens,
        }


def _is_toc_page(text: str) -> bool:
    if _TOC_HEADER_RE.search(text):
        return True
    return len(_DOT_LEADER_RE.findall(text)) >= 5


def _parse_package_hint(hint: str) -> tuple[str, str] | None:
    """从 ``LQFP-48_7x7mm`` / ``LQFP48`` / ``QFN-56`` 中解析 ``(FAMILY, COUNT)``。"""
    if not hint:
        return None
    m = _ANY_PKG_TOKEN_RE.search(hint)
    if not m:
        return None
    return (m.group(1).upper(), m.group(2))


def _page_pkg_tokens(text: str) -> set[tuple[str, str]]:
    return {(m.group(1).upper(), m.group(2)) for m in _ANY_PKG_TOKEN_RE.finditer(text)}


def _score_page(
    text: str,
    patterns: tuple[tuple[re.Pattern[str], float, str], ...],
    *,
    package_hint: str = "",
    category: str = "rule",
) -> tuple[float, list[str]]:
    score = 0.0
    matched: list[str] = []
    for regex, weight, label in patterns:
        if regex.search(text):
            score += weight
            matched.append(label)

    if category == "pinout":
        pin_lines = len(_PIN_ROW_LINE_RE.findall(text))
        if pin_lines >= 4:
            score += min(6.0, pin_lines * 0.4)
            matched.append(f"pin_rows:{pin_lines}")

    target_pkg = _parse_package_hint(package_hint)
    if target_pkg is not None and score >= 2.0:
        found_pkgs = _page_pkg_tokens(text)
        if target_pkg in found_pkgs:
            if category == "package":
                # 机械页强优先目标封装（压过带 exposed_pad 的非目标封装如 UFQFPN48）
                score += 12.0
                matched.append("target_package_match")
            elif category == "pinout":
                score += 4.0
                matched.append("target_package_match")
            else:
                score += 2.0
                matched.append("target_package_match")
        elif category == "package" and found_pkgs:
            # 机械页明确标出了其他封装型号而未提目标封装：显著降权防止错抓
            score *= 0.35
            matched.append("other_package_discounted")

    if _is_toc_page(text):
        score *= 0.15
        matched.append("toc_discounted")

    return round(score, 3), matched


def _extract_tables_safe(page: fitz.Page) -> list[list[list[str]]]:
    """用 PyMuPDF find_tables() 提取结构化二维表（吞掉 PyMuPDF 1.28+ 首次调用向 stdout 打印的推广提示）。"""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            finder = page.find_tables()
    except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
        _LOG.debug("PyMuPDF find_tables() 跳过页 %s: %s", page.number + 1, exc)
        return []
    tables: list[list[list[str]]] = []
    for tbl in getattr(finder, "tables", []):
        try:
            raw_rows = tbl.extract()
        except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
            _LOG.debug("PyMuPDF table.extract() 跳过异常表: %s", exc)
            continue
        cleaned_rows: list[list[str]] = []
        for row in raw_rows or []:
            cleaned = [
                re.sub(r"\s+", " ", str(cell)).strip() if cell is not None else ""
                for cell in row
            ]
            if any(cleaned):
                cleaned_rows.append(cleaned)
        if cleaned_rows:
            tables.append(cleaned_rows)
    return tables


def _select_top_k(
    scored: list[tuple[int, float, list[str]]],
    *,
    top_k: int,
    min_score: float,
) -> list[tuple[int, float, list[str]]]:
    candidates = [item for item in scored if item[1] >= min_score]
    candidates.sort(key=lambda item: (-item[1], item[0]))
    chosen = candidates[:top_k]
    chosen.sort(key=lambda item: item[0])
    return chosen


def _recall_pinout_continuations(
    pinout_sel: list[tuple[int, float, list[str]]],
    page_texts: dict[int, str],
    pkg_score_by_page: dict[int, float],
    *,
    total_pages: int,
    max_pinout_pages: int,
) -> list[tuple[int, float, list[str]]]:
    """对已命中引脚表页之后的连续续表页做保底召回（适配 ST 等 10~15 页跨页引脚表）。"""
    if not pinout_sel or len(pinout_sel) >= max_pinout_pages:
        return pinout_sel

    selected: dict[int, tuple[int, float, list[str]]] = {item[0]: item for item in pinout_sel}
    seeds = sorted(selected.keys())
    for seed in seeds:
        nxt = seed + 1
        while nxt <= total_pages and len(selected) < max_pinout_pages:
            if nxt in selected:
                nxt += 1
                continue
            txt = page_texts.get(nxt, "")
            if _is_toc_page(txt):
                break
            # 若明确进入封装机械尺寸章节则停止续表延伸
            if pkg_score_by_page.get(nxt, 0.0) >= 10.0:
                break
            pin_lines = len(_PIN_ROW_LINE_RE.findall(txt))
            has_cont = bool(_CONTINUED_RE.search(txt))
            if has_cont or pin_lines >= 4:
                tags = ["continuation_recall"]
                if has_cont:
                    tags.append("continued_marker")
                if pin_lines >= 4:
                    tags.append(f"pin_rows:{pin_lines}")
                selected[nxt] = (nxt, round(max(4.0, pin_lines * 0.4), 3), tags)
                nxt += 1
            else:
                break

    return [selected[p] for p in sorted(selected)]


def _serialize_tables(tables: list[list[list[str]]]) -> str:
    if not tables:
        return ""
    lines: list[str] = ["[EXTRACTED TABLES]"]
    for t_idx, table in enumerate(tables, start=1):
        lines.append(f"-- Table {t_idx} --")
        for row in table:
            lines.append(" | ".join(row))
    return "\n".join(lines)


def _page_prompt_body(page: LocatedPage) -> str:
    """生成单页 Prompt 文本：有完整结构化表格时仅附简短页眉摘要，避免原文与表格双重计费。"""
    tbl_text = _serialize_tables(page.tables)
    total_tbl_rows = sum(len(t) for t in page.tables)
    if tbl_text and total_tbl_rows >= 3:
        # 保留前几行标题/注释上下文（≤600 chars）+ 完整结构化表格，消除冗余文本膨胀
        preamble = page.text.strip()[:600]
        return f"{preamble}\n\n{tbl_text}" if preamble else tbl_text
    raw = page.text.strip()
    if tbl_text:
        return f"{raw}\n\n{tbl_text}" if raw else tbl_text
    return raw


def _enforce_char_budget(
    pages_by_num: dict[int, LocatedPage],
    max_total_chars: int,
) -> int:
    """按页均衡统计（含表格序列化）并裁剪超预算原始文本，保证总字符严格受控。"""
    if not pages_by_num:
        return 0
    total = sum(len(_page_prompt_body(p)) for p in pages_by_num.values())
    if total <= max_total_chars:
        return total

    per_page_cap = max(400, max_total_chars // len(pages_by_num))
    for page in pages_by_num.values():
        tbl_len = len(_serialize_tables(page.tables))
        text_cap = max(200, per_page_cap - tbl_len)
        if len(page.text) > text_cap:
            page.text = page.text[:text_cap] + "\n...[truncated by token budget]"
    return sum(len(_page_prompt_body(p)) for p in pages_by_num.values())


def locate_datasheet_pages(
    pdf_path: Path,
    *,
    package_hint: str = "",
    max_pinout_pages: int = 16,
    max_package_pages: int = 4,
    max_rule_pages: int = 6,
    min_score: float = 4.0,
    max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
    image_dir: Path | None = None,
    render_dpi: int = 250,
    max_render_pages_per_kind: int = 2,
) -> LocatedDatasheet:
    """定向扫描原厂 Datasheet PDF，定位 3 类关键页并提取文本/表格/可选 PNG。"""
    pdf_path = Path(pdf_path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Datasheet PDF 不存在: {pdf_path}")

    pinout_scores: list[tuple[int, float, list[str]]] = []
    package_scores: list[tuple[int, float, list[str]]] = []
    rule_scores: list[tuple[int, float, list[str]]] = []
    pkg_score_by_page: dict[int, float] = {}

    with fitz.open(pdf_path) as doc:
        total_pages = len(doc)
        page_texts: dict[int, str] = {}
        for idx in range(total_pages):
            page_num = idx + 1
            text = doc[idx].get_text("text") or ""
            page_texts[page_num] = text

            ps, pm = _score_page(text, _PINOUT_PATTERNS, package_hint=package_hint, category="pinout")
            ks, km = _score_page(text, _PACKAGE_PATTERNS, package_hint=package_hint, category="package")
            rs, rm = _score_page(text, _RULE_PATTERNS, package_hint=package_hint, category="rule")
            pinout_scores.append((page_num, ps, pm))
            package_scores.append((page_num, ks, km))
            rule_scores.append((page_num, rs, rm))
            pkg_score_by_page[page_num] = ks

        pinout_sel = _select_top_k(pinout_scores, top_k=max_pinout_pages, min_score=min_score)
        pinout_sel = _recall_pinout_continuations(
            pinout_sel, page_texts, pkg_score_by_page,
            total_pages=total_pages, max_pinout_pages=max_pinout_pages,
        )
        package_sel = _select_top_k(package_scores, top_k=max_package_pages, min_score=min_score)
        # 若已精准命中目标封装机械页，剔除明确标注为其他封装型号的干扰页（防混入异封装 EPAD/尺寸）
        if any("target_package_match" in kws for _, _, kws in package_sel):
            package_sel = [
                item for item in package_sel if "other_package_discounted" not in item[2]
            ]
        rule_sel = _select_top_k(rule_scores, top_k=max_rule_pages, min_score=min_score)

        # 去重提取表格，避免同一页在两类命中时重复解析
        needed_nums = {p for p, _, _ in (*pinout_sel, *package_sel, *rule_sel)}
        tables_cache: dict[int, list[list[list[str]]]] = {}
        for page_num in sorted(needed_nums):
            tables_cache[page_num] = _extract_tables_safe(doc[page_num - 1])

        # 可选渲染高分辨率 PNG（优先取分数最高的机械图与引脚图页）
        rendered: dict[int, Path] = {}
        if image_dir is not None:
            image_dir = Path(image_dir)
            image_dir.mkdir(parents=True, exist_ok=True)
            top_pkg_nums = [
                p for p, _, _ in sorted(package_sel, key=lambda x: -x[1])[:max_render_pages_per_kind]
            ]
            top_pin_nums = [
                p for p, _, _ in sorted(pinout_sel, key=lambda x: -x[1])[:max_render_pages_per_kind]
            ]
            for page_num in dict.fromkeys((*top_pkg_nums, *top_pin_nums)):
                pix = doc[page_num - 1].get_pixmap(dpi=render_dpi)
                out_png = image_dir / f"page_{page_num:03d}.png"
                pix.save(str(out_png))
                rendered[page_num] = out_png

    unique_pages: dict[int, LocatedPage] = {
        page_num: LocatedPage(
            page_number=page_num,
            score=0.0,
            text=page_texts[page_num],
            tables=tables_cache[page_num],
            image_path=rendered.get(page_num),
        )
        for page_num in sorted(needed_nums)
    }
    total_chars = _enforce_char_budget(unique_pages, max_total_chars)

    def _materialize(sel: list[tuple[int, float, list[str]]]) -> list[LocatedPage]:
        items: list[LocatedPage] = []
        for page_num, score, kws in sel:
            base = unique_pages[page_num]
            items.append(LocatedPage(
                page_number=page_num,
                score=score,
                matched_keywords=list(kws),
                text=base.text,
                tables=base.tables,
                image_path=base.image_path,
            ))
        return items

    return LocatedDatasheet(
        pdf_path=pdf_path,
        total_pages=total_pages,
        pinout_pages=_materialize(pinout_sel),
        package_pages=_materialize(package_sel),
        rule_pages=_materialize(rule_sel),
        rendered_images=rendered,
        total_chars=total_chars,
    )


def format_pages_for_prompt(pages: list[LocatedPage], *, max_chars: int = 32_000) -> str:
    """将定位页格式化为紧凑 Prompt 片段（按页均衡配额，避免贪心截断丢弃末尾续表页）。"""
    if not pages:
        return ""

    raw_chunks = [
        f"=== PAGE {p.page_number} (score={p.score}) ===\n{_page_prompt_body(p)}\n"
        for p in pages
    ]
    if sum(len(c) for c in raw_chunks) <= max_chars:
        return "\n".join(raw_chunks)

    # 两轮均衡分配：短页取满实际长度，剩余配额均分给长页，确保首尾每页均保留
    n = len(raw_chunks)
    sep_overhead = max(0, n - 1)
    budget = max(0, max_chars - sep_overhead)
    caps = [0] * n
    remaining_idxs = list(range(n))
    while remaining_idxs and budget > 0:
        share = max(1, budget // len(remaining_idxs))
        still_long: list[int] = []
        progressed = False
        for i in remaining_idxs:
            need = len(raw_chunks[i]) - caps[i]
            if need <= share:
                caps[i] = len(raw_chunks[i])
                budget -= need
                progressed = True
            else:
                still_long.append(i)
        if not progressed:
            per = max(1, budget // len(still_long))
            for i in still_long:
                caps[i] += per
            break
        remaining_idxs = still_long

    out_chunks: list[str] = []
    marker = "\n...[truncated]\n"
    for chunk, cap in zip(raw_chunks, caps, strict=True):
        if len(chunk) <= cap:
            out_chunks.append(chunk)
        elif cap > len(marker) + 16:
            out_chunks.append(chunk[: cap - len(marker)] + marker)
        else:
            out_chunks.append(chunk[:cap])
    return "\n".join(out_chunks)
