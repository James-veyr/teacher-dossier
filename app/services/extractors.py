"""多格式文档解析、预览生成与首页快速文字提取。"""

from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from app.constants import (
    DOCX_EXTENSIONS,
    IMAGE_EXTENSIONS,
    PDF_EXTENSIONS,
    SUPPORTED_EXTENSIONS,
    TEXT_EXTENSIONS,
    XLSX_EXTENSIONS,
)
from app.services import ocr as ocr_service
from app.utils import atomic_write_bytes, clean_text

MAX_TEXT_CHARS = 30000
MAX_PDF_PAGES = 6
MAX_AI_IMAGES = 2
OCR_TEXT_THRESHOLD = 30


@dataclass
class DocumentContent:
    path: str
    filename: str
    ext: str
    kind: str
    text: str = ""
    source_text: str = ""
    ocr_text: str = ""
    pages: int = 0
    images: list[bytes] = field(default_factory=list)
    image_mime: str = "image/jpeg"
    preview_path: str = ""
    text_source: str = "none"
    ocr_used: bool = False
    warnings: list[str] = field(default_factory=list)
    file_size: int = 0
    modified_at: str = ""

    @property
    def combined_text(self) -> str:
        if self.source_text and self.ocr_text and self.ocr_text not in self.source_text:
            return (self.source_text + "\n" + self.ocr_text).strip()
        return self.text or self.source_text or self.ocr_text


def file_kind(path: str | Path) -> str:
    ext = Path(path).suffix.lower()
    if ext in PDF_EXTENSIONS:
        return "pdf"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in DOCX_EXTENSIONS:
        return "docx"
    if ext in XLSX_EXTENSIONS:
        return "xlsx"
    if ext in TEXT_EXTENSIONS:
        return "text"
    return "unsupported"


def _fit_dimensions(width: int, height: int, max_side: int) -> tuple[int, int]:
    if max(width, height) <= max_side:
        return width, height
    ratio = max_side / float(max(width, height))
    return max(1, int(width * ratio)), max(1, int(height * ratio))


def _to_jpeg(image: Image.Image, *, max_side: int = 1600, quality: int = 82) -> bytes:
    img = image.convert("RGB")
    img = img.resize(_fit_dimensions(img.width, img.height, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def _save_preview(image: Image.Image, previews_dir: Path, md5: str) -> str:
    previews_dir.mkdir(parents=True, exist_ok=True)
    target = previews_dir / f"{md5}.jpg"
    if target.exists() and target.stat().st_size > 200:
        return str(target)
    img = image.convert("RGB")
    img.thumbnail((640, 880), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80, optimize=True)
    atomic_write_bytes(target, buf.getvalue())
    return str(target)


def _ocr_image(image: Image.Image) -> tuple[str, list[str]]:
    result = ocr_service.ocr_image(image)
    if not result.available:
        return "", [result.error or "本地 OCR 不可用"]
    if result.error:
        return "", [result.error]
    return result.text, []


def _extract_pdf(path: Path, md5: str, previews_dir: Path, *, max_pages: int, do_ocr: bool, prepare_images: bool) -> DocumentContent:
    import pymupdf

    content = DocumentContent(
        path=str(path),
        filename=path.name,
        ext=path.suffix.lower(),
        kind="pdf",
        file_size=path.stat().st_size,
        modified_at=path.stat().st_mtime_ns.__str__(),
    )
    doc = None
    try:
        doc = pymupdf.open(str(path))
        if doc.needs_pass:
            content.warnings.append("PDF 已加密，无法读取正文")
            return content
        content.pages = int(doc.page_count)
        page_limit = max(1, min(max_pages, content.pages))
        texts: list[str] = []
        for i in range(page_limit):
            try:
                texts.append(doc.load_page(i).get_text("text") or "")
            except Exception as exc:  # noqa: BLE001
                content.warnings.append(f"读取第 {i + 1} 页失败：{exc}")
        raw = "\n\n".join(texts)
        content.source_text = clean_text(raw)[:MAX_TEXT_CHARS]
        content.text_source = "pdf_text" if content.source_text else "none"

        # 总是生成首页缩略图（复核台视觉辅助）
        try:
            first = doc.load_page(0)
            pix = first.get_pixmap(matrix=pymupdf.Matrix(1.3, 1.3), alpha=False)
            preview_img = Image.open(io.BytesIO(pix.tobytes("png")))
            preview_img.load()
            content.preview_path = _save_preview(preview_img, previews_dir, md5)
        except Exception as exc:  # noqa: BLE001
            content.warnings.append(f"生成 PDF 缩略图失败：{exc}")
            preview_img = None

        scanned_like = len(content.source_text) < OCR_TEXT_THRESHOLD
        if scanned_like:
            # 扫描版 PDF：渲染首页/次页，OCR 首页，并将页面图像交给多模态模型
            render_pages = page_limit if prepare_images else 1
            for i in range(min(render_pages, MAX_AI_IMAGES)):
                try:
                    pix = doc.load_page(i).get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False)
                    img = Image.open(io.BytesIO(pix.tobytes("png")))
                    img.load()
                    if i == 0:
                        ocr_img = img.copy()
                    if prepare_images:
                        content.images.append(_to_jpeg(img, max_side=1500, quality=80))
                    img.close()
                except Exception as exc:  # noqa: BLE001
                    content.warnings.append(f"渲染第 {i + 1} 页失败：{exc}")
            if do_ocr:
                ocr_img = Image.open(io.BytesIO(content.images[0])) if content.images else (preview_img.copy() if preview_img is not None else None)
                if ocr_img is not None:
                    try:
                        text, warnings = _ocr_image(ocr_img)
                        content.ocr_text = text[:MAX_TEXT_CHARS]
                        content.warnings.extend(warnings)
                        content.ocr_used = bool(text)
                    finally:
                        ocr_img.close()
        content.text = content.combined_text[:MAX_TEXT_CHARS]
        if content.ocr_used and content.source_text:
            content.text_source = "pdf_text+ocr"
        elif content.ocr_used:
            content.text_source = "ocr"
        return content
    except Exception as exc:  # noqa: BLE001
        content.warnings.append(f"PDF 解析失败：{exc}")
        return content
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass


def _extract_image(path: Path, md5: str, previews_dir: Path, *, do_ocr: bool, prepare_images: bool) -> DocumentContent:
    content = DocumentContent(
        path=str(path),
        filename=path.name,
        ext=path.suffix.lower(),
        kind="image",
        file_size=path.stat().st_size,
        modified_at=str(path.stat().st_mtime_ns),
    )
    try:
        with Image.open(path) as img:
            img.load()
            content.pages = 1
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            content.preview_path = _save_preview(img, previews_dir, md5)
            if prepare_images:
                content.images.append(_to_jpeg(img, max_side=1600, quality=82))
            if do_ocr:
                ocr_img = Image.open(io.BytesIO(content.images[0])) if content.images else img.copy()
                try:
                    text, warnings = _ocr_image(ocr_img)
                    content.ocr_text = text[:MAX_TEXT_CHARS]
                    content.warnings.extend(warnings)
                    content.ocr_used = bool(text)
                    content.text_source = "ocr" if text else "none"
                finally:
                    ocr_img.close()
        content.text = content.ocr_text
        return content
    except Exception as exc:  # noqa: BLE001
        content.warnings.append(f"图片解析失败：{exc}")
        return content


def _extract_docx(path: Path) -> DocumentContent:
    content = DocumentContent(
        path=str(path),
        filename=path.name,
        ext=path.suffix.lower(),
        kind="docx",
        file_size=path.stat().st_size,
        modified_at=str(path.stat().st_mtime_ns),
    )
    try:
        from docx import Document

        doc = Document(str(path))
        lines: list[str] = []
        for p in doc.paragraphs:
            text = clean_text(p.text)
            if text:
                lines.append(text)
        for table in doc.tables:
            for row in table.rows:
                cells = [clean_text(c.text) for c in row.cells]
                if any(cells):
                    lines.append(" | ".join(cells))
        # 头部/页脚常含单位、日期等信息
        for section in doc.sections:
            for attr in ("header", "footer"):
                try:
                    part = getattr(section, attr)
                    for p in part.paragraphs:
                        text = clean_text(p.text)
                        if text and text not in lines:
                            lines.append(text)
                except Exception:
                    pass
        content.source_text = clean_text("\n".join(lines))[:MAX_TEXT_CHARS]
        content.text = content.source_text
        content.text_source = "docx" if content.source_text else "none"
    except Exception as exc:  # noqa: BLE001
        content.warnings.append(f"DOCX 解析失败：{exc}")
    return content


def _extract_xlsx(path: Path) -> DocumentContent:
    content = DocumentContent(
        path=str(path),
        filename=path.name,
        ext=path.suffix.lower(),
        kind="xlsx",
        file_size=path.stat().st_size,
        modified_at=str(path.stat().st_mtime_ns),
    )
    try:
        from openpyxl import load_workbook

        wb = load_workbook(str(path), read_only=True, data_only=True)
        lines: list[str] = []
        try:
            for ws in wb.worksheets:
                lines.append(f"[工作表] {ws.title}")
                for r_idx, row in enumerate(ws.iter_rows(max_row=350, max_col=30, values_only=True)):
                    vals = [clean_text(v) for v in row if v is not None and clean_text(v)]
                    if vals:
                        lines.append(" | ".join(vals))
                if len(lines) > 1500:
                    break
        finally:
            wb.close()
        content.source_text = clean_text("\n".join(lines))[:MAX_TEXT_CHARS]
        content.text = content.source_text
        content.text_source = "xlsx" if content.source_text else "none"
    except Exception as exc:  # noqa: BLE001
        content.warnings.append(f"XLSX 解析失败：{exc}")
    return content


def _extract_text_file(path: Path) -> DocumentContent:
    content = DocumentContent(
        path=str(path),
        filename=path.name,
        ext=path.suffix.lower(),
        kind="text",
        file_size=path.stat().st_size,
        modified_at=str(path.stat().st_mtime_ns),
    )
    raw = path.read_bytes()
    text = ""
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeError:
            continue
    content.source_text = clean_text(text)[:MAX_TEXT_CHARS]
    content.text = content.source_text
    content.text_source = "text" if content.source_text else "none"
    return content


def extract_content(
    path: str | Path,
    *,
    md5: str,
    previews_dir: str | Path,
    max_pages: int = MAX_PDF_PAGES,
    do_ocr: bool = True,
    prepare_images: bool = True,
    allow_unsupported: bool = False,
) -> DocumentContent:
    """解析文件为正文、首页图像、缩略图与 OCR 文本。"""
    p = Path(path)
    previews = Path(previews_dir)
    content = DocumentContent(
        path=str(p),
        filename=p.name,
        ext=p.suffix.lower(),
        kind=file_kind(p),
        file_size=p.stat().st_size if p.exists() else 0,
        modified_at=str(p.stat().st_mtime_ns) if p.exists() else "",
    )
    if not p.exists() or not p.is_file():
        content.warnings.append("文件不存在")
        return content
    if p.suffix.lower() not in SUPPORTED_EXTENSIONS:
        content.warnings.append(
            f"暂不支持直接解析 {p.suffix.lower() or '无扩展名'} 格式，建议转换为 PDF/DOCX 后导入"
        )
        return content
    if content.kind == "pdf":
        content = _extract_pdf(
            p, md5, previews, max_pages=max_pages, do_ocr=do_ocr, prepare_images=prepare_images
        )
    elif content.kind == "image":
        content = _extract_image(p, md5, previews, do_ocr=do_ocr, prepare_images=prepare_images)
    elif content.kind == "docx":
        content = _extract_docx(p)
    elif content.kind == "xlsx":
        content = _extract_xlsx(p)
    elif content.kind == "text":
        content = _extract_text_file(p)
    content.text = content.combined_text[:MAX_TEXT_CHARS]
    return content


def extract_first_page_text(path: str | Path, *, do_ocr: bool = True, max_pages: int = 1) -> tuple[str, list[str]]:
    """漏斗第二层：只取首页/首表文字；扫描版或图片自动 OCR。"""
    p = Path(path)
    warnings: list[str] = []
    if not p.exists() or not p.is_file():
        return "", ["文件不存在"]
    kind = file_kind(p)
    try:
        if kind == "pdf":
            import pymupdf

            doc = pymupdf.open(str(p))
            try:
                if doc.needs_pass:
                    return "", ["PDF 已加密"]
                pages = min(max_pages, int(doc.page_count))
                text = clean_text("\n".join(doc.load_page(i).get_text("text") or "" for i in range(pages)))
                if len(text) >= 40 or not do_ocr:
                    return text, warnings
                if pages <= 0:
                    return "", warnings
                pix = doc.load_page(0).get_pixmap(matrix=pymupdf.Matrix(1.4, 1.4), alpha=False)
                img = Image.open(io.BytesIO(pix.tobytes("png")))
                img.load()
                try:
                    ocr_text, ocr_warnings = _ocr_image(img)
                finally:
                    img.close()
                return ocr_text or text, warnings + ocr_warnings
            finally:
                doc.close()
        if kind == "image":
            text, ow = _ocr_image(Image.open(p))
            return text, warnings + ow
        if kind == "docx":
            content = _extract_docx(p)
            return content.source_text, content.warnings
        if kind == "xlsx":
            content = _extract_xlsx(p)
            return content.source_text, content.warnings
        if kind == "text":
            content = _extract_text_file(p)
            return content.source_text, content.warnings
        return "", [f"不支持的格式：{p.suffix.lower()}"]
    except Exception as exc:  # noqa: BLE001
        return "", [f"读取首页文字失败：{exc}"]
