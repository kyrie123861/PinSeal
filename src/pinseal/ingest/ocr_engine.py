"""本地 OCR 数字提取路（完全独立于 VLM，互不喂结果）。

支持优先级（自动探测本机可用引擎）：
1. PaddleOCR（``paddleocr``）
2. Tesseract（``pytesseract`` 或系统 ``tesseract`` CLI）
3. RapidOCR（``rapidocr_onnxruntime``）

安全与零容错策略：
- 本机均未安装时**诚实返回** ``available=False, engine="unavailable"``（绝不伪造数字或绕过对账），
  三方对账据此 fail-closed 降级回 L2 黄屏人工确认；
- 同时解析英文小数点（``4.000``）与 TI 等原厂图常见的欧洲逗号小数（``2,70±0,10``）。
"""

from __future__ import annotations

import logging
import math
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pinseal.ingest.vector_render import RenderedPageImage
from pinseal.models import OcrTokenRecord

_LOG = logging.getLogger(__name__)

# 匹配带小数点或欧洲逗号小数的数字（如 4.000 / 3.95 / 2,70 / 0,10 / 4.0 / 7）
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:[.,]\d{1,4})?)(?![A-Za-z0-9])")


@dataclass
class OcrResult:
    """本地 OCR 路完整返回体（可安全写入 audit_context）。"""

    engine: str
    available: bool
    tokens: list[OcrTokenRecord] = field(default_factory=list)
    raw_text: str = ""
    error: str = ""

    def numeric_values(self) -> list[float]:
        """返回全部成功解析的浮点数值列表。"""
        vals: list[float] = []
        for tok in self.tokens:
            if tok.numeric_value is not None and math.isfinite(tok.numeric_value):
                vals.append(float(tok.numeric_value))
        return vals


def extract_numeric_strings(text: str) -> list[tuple[str, float]]:
    """从 OCR 文本中提取全部数字串及其浮点值（兼容 ``4.000`` 与 ``2,70``）。"""
    out: list[tuple[str, float]] = []
    # 将 2,70±0,10 / ± 视作分隔符，避免黏连丢数字
    normalized = text.replace("±", " ").replace("+/-", " ").replace("×", " ").replace("x", " ")
    for m in _NUMBER_RE.finditer(normalized):
        raw_tok = m.group(1)
        val_str = raw_tok.replace(",", ".")
        try:
            val = float(val_str)
        except ValueError:
            continue
        if math.isfinite(val):
            out.append((raw_tok, val))
    return out


def _bbox_from_quad(quad: Any) -> tuple[float, float, float, float] | None:
    try:
        xs = [float(pt[0]) for pt in quad]
        ys = [float(pt[1]) for pt in quad]
        return (round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1))
    except (TypeError, ValueError, IndexError):
        return None


def _append_digit_tokens(
    target: list[OcrTokenRecord],
    *,
    page_number: int,
    image_kind: str,
    text: str,
    bbox_px: tuple[float, float, float, float] | None,
    confidence: float | None,
) -> None:
    nums = extract_numeric_strings(text)
    if not nums:
        return
    conf = (
        round(max(0.0, min(1.0, float(confidence))), 4)
        if confidence is not None and math.isfinite(float(confidence))
        else None
    )
    for raw_tok, val in nums:
        target.append(OcrTokenRecord(
            page_number=page_number,
            image_kind=image_kind,  # type: ignore[arg-type]
            text=raw_tok,
            numeric_value=val,
            bbox_px=bbox_px,
            confidence=conf,
        ))


def _run_paddleocr(images: list[RenderedPageImage]) -> OcrResult | None:
    try:
        from paddleocr import PaddleOCR  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        ocr = PaddleOCR(use_angle_cls=True, lang="en", show_log=False)
        tokens: list[OcrTokenRecord] = []
        raw_lines: list[str] = []
        for item in images:
            res = ocr.ocr(str(item.path), cls=True)
            for page_block in res or []:
                for entry in page_block or []:
                    if not entry or len(entry) < 2:
                        continue
                    bbox = _bbox_from_quad(entry[0])
                    text_val, conf = entry[1][0], entry[1][1]
                    text_s = str(text_val).strip()
                    if text_s:
                        raw_lines.append(f"[p{item.record.page_number}:{item.record.kind}] {text_s}")
                        _append_digit_tokens(
                            tokens,
                            page_number=item.record.page_number,
                            image_kind=item.record.kind,
                            text=text_s,
                            bbox_px=bbox,
                            confidence=float(conf) if conf is not None else None,
                        )
        return OcrResult(
            engine="paddleocr",
            available=True,
            tokens=tokens,
            raw_text="\n".join(raw_lines)[:8000],
        )
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("PaddleOCR 执行失败: %s", exc)
        return OcrResult(engine="paddleocr", available=False, error=f"PaddleOCR 执行失败: {exc}")


def _run_tesseract(images: list[RenderedPageImage]) -> OcrResult | None:
    tess_exe = shutil.which("tesseract")
    try:
        import pytesseract  # type: ignore[import-not-found]
        from PIL import Image
    except ImportError:
        pytesseract = None  # type: ignore[assignment]
        Image = None  # type: ignore[assignment]

    if pytesseract is not None and Image is not None and (tess_exe or getattr(pytesseract.pytesseract, "tesseract_cmd", "")):
        try:
            tokens: list[OcrTokenRecord] = []
            raw_lines: list[str] = []
            for item in images:
                with Image.open(item.path) as im:
                    data = pytesseract.image_to_data(
                        im, config="--psm 6", output_type=pytesseract.Output.DICT,
                    )
                n = len(data.get("text", []))
                for i in range(n):
                    txt = str(data["text"][i] or "").strip()
                    if not txt:
                        continue
                    try:
                        conf_raw = float(data["conf"][i])
                    except (TypeError, ValueError):
                        conf_raw = -1.0
                    conf = conf_raw / 100.0 if conf_raw >= 0 else None
                    x = float(data["left"][i])
                    y = float(data["top"][i])
                    w = float(data["width"][i])
                    h = float(data["height"][i])
                    raw_lines.append(f"[p{item.record.page_number}:{item.record.kind}] {txt}")
                    _append_digit_tokens(
                        tokens,
                        page_number=item.record.page_number,
                        image_kind=item.record.kind,
                        text=txt,
                        bbox_px=(x, y, x + w, y + h),
                        confidence=conf,
                    )
            return OcrResult(
                engine="tesseract",
                available=True,
                tokens=tokens,
                raw_text="\n".join(raw_lines)[:8000],
            )
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("pytesseract 执行失败: %s", exc)
            return OcrResult(engine="tesseract", available=False, error=f"Tesseract 执行失败: {exc}")

    if not tess_exe:
        return None

    # 直接调用系统 tesseract CLI（TSV 输出带 bbox 与置信度）
    try:
        tokens = []
        raw_lines = []
        for item in images:
            proc = subprocess.run(
                [tess_exe, str(Path(item.path)), "stdout", "--psm", "6", "tsv"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            if proc.returncode != 0:
                return OcrResult(
                    engine="tesseract",
                    available=False,
                    error=f"tesseract 退出码 {proc.returncode}: {proc.stderr[:200]}",
                )
            lines = proc.stdout.splitlines()
            for line in lines[1:]:
                cols = line.split("\t")
                if len(cols) < 12:
                    continue
                txt = cols[11].strip()
                if not txt:
                    continue
                try:
                    x, y, w, h = float(cols[6]), float(cols[7]), float(cols[8]), float(cols[9])
                    conf_raw = float(cols[10])
                except ValueError:
                    continue
                conf = conf_raw / 100.0 if conf_raw >= 0 else None
                raw_lines.append(f"[p{item.record.page_number}:{item.record.kind}] {txt}")
                _append_digit_tokens(
                    tokens,
                    page_number=item.record.page_number,
                    image_kind=item.record.kind,
                    text=txt,
                    bbox_px=(x, y, x + w, y + h),
                    confidence=conf,
                )
        return OcrResult(
            engine="tesseract",
            available=True,
            tokens=tokens,
            raw_text="\n".join(raw_lines)[:8000],
        )
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("tesseract CLI 执行失败: %s", exc)
        return OcrResult(engine="tesseract", available=False, error=f"tesseract CLI 失败: {exc}")


def _run_rapidocr(images: list[RenderedPageImage]) -> OcrResult | None:
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        engine = RapidOCR()
        tokens: list[OcrTokenRecord] = []
        raw_lines: list[str] = []
        for item in images:
            res, _ = engine(str(item.path))
            for entry in res or []:
                if not entry or len(entry) < 3:
                    continue
                bbox = _bbox_from_quad(entry[0])
                text_s = str(entry[1]).strip()
                conf = float(entry[2]) if entry[2] is not None else None
                if text_s:
                    raw_lines.append(f"[p{item.record.page_number}:{item.record.kind}] {text_s}")
                    _append_digit_tokens(
                        tokens,
                        page_number=item.record.page_number,
                        image_kind=item.record.kind,
                        text=text_s,
                        bbox_px=bbox,
                        confidence=conf,
                    )
        return OcrResult(
            engine="rapidocr",
            available=True,
            tokens=tokens,
            raw_text="\n".join(raw_lines)[:8000],
        )
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("RapidOCR 执行失败: %s", exc)
        return OcrResult(engine="rapidocr", available=False, error=f"RapidOCR 执行失败: {exc}")


def run_local_ocr(
    images: list[RenderedPageImage],
    *,
    preferred: str = "auto",
) -> OcrResult:
    """运行本地 OCR 路提取全部数字串及位置（不依赖、不读取 VLM 结果）。"""
    if not images:
        return OcrResult(
            engine="unavailable",
            available=False,
            error="无渲染图可供 OCR 扫描",
        )

    runners = {
        "paddleocr": _run_paddleocr,
        "tesseract": _run_tesseract,
        "rapidocr": _run_rapidocr,
    }
    order = (
        [preferred]
        if preferred in runners
        else ["rapidocr", "paddleocr", "tesseract"]
    )
    last_err = ""
    for name in order:
        res = runners[name](images)
        if res is None:
            continue
        if res.available:
            return res
        last_err = res.error

    return OcrResult(
        engine="unavailable",
        available=False,
        error=last_err or "本机未安装本地 OCR 引擎（支持 PaddleOCR / Tesseract / RapidOCR）",
    )
