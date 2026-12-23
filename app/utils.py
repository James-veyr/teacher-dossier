"""通用纯函数工具。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from app.constants import TIMEZONE_NAME

TZ = ZoneInfo(TIMEZONE_NAME)

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE = re.compile(r"\s+")
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def now_dt() -> datetime:
    return datetime.now(TZ)


def now_iso() -> str:
    return now_dt().isoformat(timespec="seconds")


def today() -> date:
    return now_dt().date()


def today_iso() -> str:
    return today().isoformat()


def json_dumps(value: Any, *, indent: int | None = None) -> str:
    return json.dumps(value, ensure_ascii=False, indent=indent, default=str)


def json_loads(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def json_list(value: Any) -> list[str]:
    data = json_loads(value, [])
    if isinstance(data, list):
        return [str(x) for x in data if x is not None and str(x).strip()]
    return []


def json_dict(value: Any) -> dict[str, Any]:
    data = json_loads(value, {})
    return data if isinstance(data, dict) else {}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归合并字典，override 优先，返回新对象。"""
    result: dict[str, Any] = {}
    for key, val in base.items():
        result[key] = deep_merge(val, {}) if isinstance(val, dict) else val
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], val)
        else:
            result[key] = val
    return result


def clean_text(value: Any) -> str:
    """压缩空白并去除不可见控制字符。"""
    if value is None:
        return ""
    text = str(value).replace("\u3000", " ").replace("\xa0", " ")
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    return text.strip()


def strip_date_prefix(title: str) -> str:
    text = str(title or "").strip()
    text = re.sub(
        r"^(?:19|20)\d{2}[-_.年](?:0?[1-9]|1[0-2])[-_.月](?:0?[1-9]|[12]\d|3[01])日?(?!\d)[-_ .]*",
        "",
        text,
    )
    text = re.sub(r"^(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)[-_ .]*", "", text)
    return text.strip(" _-.") or str(title or "").strip()


def safe_filename(text: str, *, max_len: int = 100, default: str = "未命名材料") -> str:
    """生成可安全落盘的 Windows 文件/目录名（不含扩展名或含扩展名均可）。"""
    value = clean_text(text).replace("\n", " ").replace("\t", " ")
    value = _INVALID_FILENAME_CHARS.sub("_", value)
    value = _WHITESPACE.sub(" ", value).strip(" .")
    if not value:
        value = default
    if value.upper() in _WINDOWS_RESERVED:
        value = f"_{value}"
    # 不允许以点开头生成隐藏文件（除调用方明确之外），避免 Windows 尾点问题
    value = value.lstrip(".")
    if len(value) > max_len:
        value = value[:max_len].rstrip(" .")
        if not value:
            value = default
    return value


def safe_dir_name(text: str, *, max_len: int = 60, default: str = "未命名") -> str:
    return safe_filename(text, max_len=max_len, default=default)


def split_ext(filename: str) -> tuple[str, str]:
    name = Path(str(filename).replace("\\", "/")).name
    suffix = Path(name).suffix.lower()
    if suffix in {".jpeg", ".jpg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".pdf", ".docx", ".xlsx", ".xlsm", ".txt", ".md"}:
        return name[: -len(suffix)], suffix
    # 未知后缀（如 .tar.gz 不展开）只移除最后一个后缀
    p = Path(name)
    return (p.stem, p.suffix.lower()) if p.suffix else (name, "")


def normalize_title(title: str, original_name: str = "", *, max_len: int = 100) -> str:
    value = clean_text(title).replace("\n", " ").strip()
    value = strip_date_prefix(value)
    if not value:
        value = strip_date_prefix(Path(original_name).stem)
    # 去掉误带的扩展名，避免最终文件成为 xxx.pdf.pdf
    _, ext = split_ext(value)
    if ext and value.lower().endswith(ext):
        value = value[: -len(ext)]
    value = safe_filename(value, max_len=max_len, default="未命名材料")
    return value


def archive_filename(effective_date: str, title: str, original_name: str) -> str:
    """生成 YYYY-MM-DD_标准标题.ext 格式的归档文件名。"""
    _, ext = split_ext(original_name)
    ext = ext or ".bin"
    clean_title = normalize_title(title, original_name, max_len=84)
    return f"{effective_date}_{clean_title}{ext}"


def hash_file(path: str | Path, *, chunksize: int = 1024 * 1024) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunksize)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def hash_bytes(data: bytes) -> str:
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


def unique_path(directory: Path, filename: str) -> Path:
    """若目标存在则追加 _2、_3…，不覆盖任何已有文件。"""
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem, suffix = split_ext(filename)
    for i in range(2, 10000):
        candidate = directory / f"{stem}_{i}{suffix}"
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"无法为 {filename} 找到可用的唯一文件名")


def atomic_write_text(path: str | Path, text: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def atomic_write_bytes(path: str | Path, data: bytes) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d", "%Y年%m月%d日"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    # 容忍 ISO 时间
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def iso_date(value: Any) -> str | None:
    parsed = parse_date(value)
    return parsed.isoformat() if parsed else None


def ensure_date_order(start: str | None, end: str | None, *, what: str = "起止日期") -> None:
    from app.errors import ValidationError

    s, e = parse_date(start), parse_date(end)
    if s and e and s > e:
        raise ValidationError(f"{what}的结束日期不能早于开始日期")


def human_size(size: int | float | None) -> str:
    n = float(size or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def lines_from_textarea(value: str | None) -> list[str]:
    if not value:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for line in str(value).replace("\r", "\n").split("\n"):
        for piece in re.split(r"[,，;；]", line) if "," in line or "，" in line or "；" in line else [line]:
            item = piece.strip()
            if item and item not in seen:
                seen.add(item)
                result.append(item)
    return result


def unique_preserve(items: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def excerpt(text: str, length: int = 1200) -> str:
    value = clean_text(text)
    return value if len(value) <= length else value[:length] + " …"


def normalize_path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path))).replace("\\", "/")


def is_subpath(child: str | Path, parent: str | Path) -> bool:
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except (ValueError, OSError):
        return False


def weekday_cn(value: date | datetime) -> str:
    return "一二三四五六日"[value.weekday()]


def format_cn_datetime(value: str | None) -> str:
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(value)
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return value
