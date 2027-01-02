"""矢量机械图高分辨率渲染器（300~400 DPI 整页图 + 机械图区域裁切放大图 + SHA-256 存档）。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import fitz  # PyMuPDF

from pinseal.models import RenderedImageRecord

DEFAULT_VECTOR_RENDER_DPI = 350
MIN_VECTOR_RENDER_DPI = 300
MAX_VECTOR_RENDER_DPI = 400
MAX_CROP_RENDER_DPI = 450


@dataclass(frozen=True)
class RenderedPageImage:
    """落盘渲染图与其存档元信息（路径 + SHA-256 哈希）。"""

    path: Path
    record: RenderedImageRecord


def compute_file_sha256(path: Path) -> str:
    """计算任意本地文件的 SHA-256（64 位小写 hex）。"""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _detect_mech_crop_rect(page: fitz.Page) -> fitz.Rect:
    """基于矢量图元密集区域自动定位机械图/尺寸表裁切框（剔除页眉/页脚正文）。

    策略：
    - 收集有效矢量图元矩形（过滤极细页边全宽分割线与整页外边框）；
    - 按纵坐标做带状统计，仅保留含密集线条/表格的包围盒并留少量安全边距；
    - 无矢量图元时保守回退到页面中部主体区域 ``[0.05, 0.12, 0.95, 0.88]``。
    """
    rect = page.rect
    pw, ph = float(rect.width), float(rect.height)
    if pw <= 0 or ph <= 0:
        return rect

    drawings = page.get_drawings() or []
    x0s: list[float] = []
    y0s: list[float] = []
    x1s: list[float] = []
    y1s: list[float] = []
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        rw = float(r.width)
        rh = float(r.height)
        # 跳过几乎覆盖整页的外框线，避免裁切退化为整页
        if rw > pw * 0.96 and rh > ph * 0.96:
            continue
        # 跳过页眉/页脚装饰线
        if float(r.y1) < ph * 0.06 or float(r.y0) > ph * 0.94:
            continue
        if rw <= 0.1 and rh <= 0.1:
            continue
        x0s.append(max(0.0, float(r.x0)))
        y0s.append(max(0.0, float(r.y0)))
        x1s.append(min(pw, float(r.x1)))
        y1s.append(min(ph, float(r.y1)))

    if not x0s:
        return fitz.Rect(pw * 0.05, ph * 0.12, pw * 0.95, ph * 0.88)

    # 使用 2% ~ 98% 分位点排除个别离群标注线，聚焦机械图与尺寸表核心区
    x0s.sort()
    y0s.sort()
    x1s.sort()
    y1s.sort()
    n = len(x0s)
    lo = max(0, int(n * 0.01))
    hi = min(n - 1, int(n * 0.99))
    bx0, by0, bx1, by1 = x0s[lo], y0s[lo], x1s[hi], y1s[hi]

    # 确保有合理面积与外扩边距（四周 3%）
    pad_x = max(8.0, pw * 0.025)
    pad_y = max(8.0, ph * 0.025)
    crop = fitz.Rect(
        max(0.0, bx0 - pad_x),
        max(0.0, by0 - pad_y),
        min(pw, bx1 + pad_x),
        min(ph, by1 + pad_y),
    )
    if crop.width < pw * 0.18 or crop.height < ph * 0.15:
        return fitz.Rect(pw * 0.05, ph * 0.12, pw * 0.95, ph * 0.88)
    return crop


def _norm_bbox(crop: fitz.Rect, page_rect: fitz.Rect) -> tuple[float, float, float, float]:
    pw = max(1e-6, float(page_rect.width))
    ph = max(1e-6, float(page_rect.height))
    return (
        round(max(0.0, min(1.0, float(crop.x0) / pw)), 4),
        round(max(0.0, min(1.0, float(crop.y0) / ph)), 4),
        round(max(0.0, min(1.0, float(crop.x1) / pw)), 4),
        round(max(0.0, min(1.0, float(crop.y1) / ph)), 4),
    )


def render_vector_page_pair(
    pdf_path: Path,
    page_number: int,
    out_dir: Path,
    *,
    dpi: int = DEFAULT_VECTOR_RENDER_DPI,
) -> list[RenderedPageImage]:
    """以 300~400 DPI 渲染矢量机械页：返回 ``[整页图, 机械图区域裁切放大图]`` 并存档 SHA-256。"""
    if not (MIN_VECTOR_RENDER_DPI <= dpi <= MAX_VECTOR_RENDER_DPI):
        raise ValueError(
            f"矢量机械页渲染 DPI 必须在 [{MIN_VECTOR_RENDER_DPI}, {MAX_VECTOR_RENDER_DPI}] 之间，得到 {dpi}"
        )
    pdf_path = Path(pdf_path)
    out_dir = Path(out_dir)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Datasheet PDF 不存在: {pdf_path}")
    out_dir.mkdir(parents=True, exist_ok=True)

    results: list[RenderedPageImage] = []
    with fitz.open(pdf_path) as doc:
        if not (1 <= page_number <= len(doc)):
            raise ValueError(f"页码越界: {page_number}（总页数 {len(doc)}）")
        page = doc[page_number - 1]

        # 1. 整页高清图（300~400 DPI）
        full_pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
        full_path = out_dir / f"page_{page_number:03d}_full.png"
        full_pix.save(str(full_path))
        results.append(RenderedPageImage(
            path=full_path,
            record=RenderedImageRecord(
                page_number=page_number,
                kind="full_page",
                dpi=dpi,
                width_px=int(full_pix.width),
                height_px=int(full_pix.height),
                crop_bbox_norm=None,
                sha256=compute_file_sha256(full_path),
            ),
        ))

        # 2. 机械图区域裁切放大图（提高 DPI 放大细小尺寸标注如 3.950 / 0.400 / 2,70±0,10）
        crop_rect = _detect_mech_crop_rect(page)
        crop_dpi = min(MAX_CROP_RENDER_DPI, max(dpi, round(dpi * 1.2)))
        crop_pix = page.get_pixmap(
            dpi=crop_dpi, clip=crop_rect, colorspace=fitz.csRGB, alpha=False,
        )
        crop_path = out_dir / f"page_{page_number:03d}_mech_crop.png"
        crop_pix.save(str(crop_path))
        results.append(RenderedPageImage(
            path=crop_path,
            record=RenderedImageRecord(
                page_number=page_number,
                kind="mech_crop",
                dpi=crop_dpi,
                width_px=int(crop_pix.width),
                height_px=int(crop_pix.height),
                crop_bbox_norm=_norm_bbox(crop_rect, page.rect),
                sha256=compute_file_sha256(crop_path),
            ),
        ))

    return results


def render_vector_pages_bundle(
    pdf_path: Path,
    vector_pages: list[int],
    out_dir: Path,
    *,
    dpi: int = DEFAULT_VECTOR_RENDER_DPI,
    max_pages: int = 3,
) -> list[RenderedPageImage]:
    """批量渲染定位出的矢量机械图页（去重保序，默认最多 3 页控制 VLM 载荷与成本）。"""
    seen: set[int] = set()
    ordered: list[int] = []
    for pn in vector_pages:
        if pn >= 1 and pn not in seen:
            seen.add(pn)
            ordered.append(pn)
    rendered: list[RenderedPageImage] = []
    for pn in ordered[:max_pages]:
        rendered.extend(render_vector_page_pair(pdf_path, pn, out_dir, dpi=dpi))
    return rendered
