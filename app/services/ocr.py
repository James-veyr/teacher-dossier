"""本地免费 OCR（RapidOCR / onnxruntime）封装。"""

from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image


@dataclass
class OCRResult:
    text: str = ""
    available: bool = True
    error: str = ""
    duration: float = 0.0

    @property
    def ok(self) -> bool:
        return self.available and not self.error


_engine: Any = None
_engine_lock = threading.Lock()
_infer_lock = threading.Lock()


def ocr_available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return True
    except Exception:
        return False


def get_engine() -> Any:
    """懒加载 OCR 引擎；首次加载可能需要几秒。"""
    global _engine
    if _engine is not None:
        return _engine
    with _engine_lock:
        if _engine is None:
            from rapidocr_onnxruntime import RapidOCR

            _engine = RapidOCR()
    return _engine


def _prepare_numpy(image: Image.Image) -> Any:
    import numpy as np

    img = image.convert("RGB")
    max_side = 2200
    if max(img.size) > max_side:
        ratio = max_side / float(max(img.size))
        img = img.resize((max(1, int(img.width * ratio)), max(1, int(img.height * ratio))))
    rgb = np.array(img)
    return rgb[:, :, ::-1]  # RapidOCR 依 OpenCV 惯例接收 BGR


def ocr_image(image: str | Path | bytes | Image.Image, *, min_confidence: float = 0.35) -> OCRResult:
    """对单张图片执行 OCR。失败时返回带 error 的结果，不向调用方抛异常。"""
    started = time.perf_counter()
    if not ocr_available():
        return OCRResult(available=False, error="未安装 rapidocr-onnxruntime，本地 OCR 不可用", duration=0.0)
    pil: Image.Image | None = None
    try:
        if isinstance(image, Image.Image):
            pil = image
        elif isinstance(image, (bytes, bytearray)):
            pil = Image.open(io.BytesIO(image))
        else:
            pil = Image.open(str(image))
        pil.load()
        arr = _prepare_numpy(pil)
        with _infer_lock:
            engine = get_engine()
            result, _elapse = engine(arr)
        lines: list[str] = []
        if result:
            for row in result:
                try:
                    text = str(row[1]).strip()
                    score = float(row[2]) if len(row) > 2 else 1.0
                except (IndexError, TypeError, ValueError):
                    continue
                if text and score >= min_confidence:
                    lines.append(text)
        return OCRResult(text="\n".join(lines).strip(), available=True, duration=time.perf_counter() - started)
    except Exception as exc:  # noqa: BLE001 - OCR 作为增强能力，失败不能中断主流程
        return OCRResult(
            available=True,
            error=f"OCR 识别失败：{exc}",
            duration=time.perf_counter() - started,
        )
    finally:
        if pil is not None:
            try:
                pil.close()
            except Exception:
                pass


def ocr_status() -> dict[str, Any]:
    installed = ocr_available()
    loaded = _engine is not None
    return {
        "available": installed,
        "loaded": loaded,
        "engine": "RapidOCR (ONNX Runtime, 本地 CPU)" if installed else "未安装",
    }
