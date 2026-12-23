"""历史盘三层漏斗扫描。

流程概览：
1. **遍历**：按 ``funnel.whitelist`` 遍历目录/文件（支持通配符），剪枝 ``blacklist``、
   ``skip_dirs`` 以及材料库自身所在目录（避免扫描收件箱/底库/日志等内部目录）。
2. **规则与去重（0 成本）**：格式、大小、修改时间过滤；MD5 与已归档材料/待复核项/
   已处理复核记录/历史扫描状态去重。``scanned_files`` 维护增量状态：
   增量扫描对同路径且 size+mtime_ns 未变的文件直接跳过；全量扫描重新评估所有
   非保护文件（仍会做 MD5 去重，仍跳过已归档/已拒绝/已隔离路径）。
3. **关键词 + 首页 OCR/文字初筛（0 API 成本）**：文件名命中 ``keywords`` 直接入池；
   否则对首页/首表做文字提取（图片/扫描件自动 RapidOCR），命中 ``strong_keywords`` 入池。
4. **主体隔离**：对候选调用 ``analyze_path``。明确 ``other`` 的文件**不建复核项、不写入底库**：
   ``copy_other_to_quarantine=True`` 时复制到隔离区（绝不移动原件），否则仅登记丢弃；
   ``own``/``uncertain`` 通过 ``review.create_review_from_analysis`` 进入人工复核台
   （source_type='scan'、source_ref=job id、source_path=绝对路径、staging_path=''、
   auto_quarantine=False）。AI 调用受 ``max_ai_candidates`` 限制，超出预算的候选改用本地规则；
   AI 调用异常由 analyzer 降级为本地规则并计入 ``ai_degraded``。

公开入口见文件末尾 ``__all__``。
"""

from __future__ import annotations

import fnmatch
import glob
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import PROJECT_ROOT, Library
from app.constants import (
    DEFAULT_SKIP_DIRS,
    JOB_STATUS_LABELS,
    OWNERSHIP_LABELS,
    SUPPORTED_EXTENSIONS,
)
from app.db import session
from app.errors import NotFoundError, ScannerError, ValidationError
from app.models import Profile, ScanJob
from app.services import review as review_service
from app.services.analyzer import AnalysisResult, analyze_path, quick_screen_text
from app.services.events import log_event
from app.services.materials import get_material_by_md5
from app.services.profiles import get_active_profile
from app.services.settings import AISettings, get_ai_settings, get_funnel_settings
from app.utils import (
    TZ,
    hash_file,
    json_dumps,
    normalize_path_key,
    now_dt,
    now_iso,
    parse_date,
    safe_filename,
    unique_path,
)

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #
MODE_MANUAL = "manual"
MODE_SCHEDULED = "scheduled"
MODES = (MODE_MANUAL, MODE_SCHEDULED)
SCOPE_INCREMENTAL = "incremental"
SCOPE_FULL = "full"
SCOPES = (SCOPE_INCREMENTAL, SCOPE_FULL)

#: 进入这些决策的路径视为“已处理完毕”，任何扫描（含全量）都不再重复入队。
PROTECTED_DECISIONS: tuple[str, ...] = ("archived", "rejected", "quarantined")
#: 视为“有活动任务”的状态；“取消请求中”也计入，避免取消尚未落盘时又开新任务。
ACTIVE_STATUSES: tuple[str, ...] = ("queued", "running", "cancel_requested")
TERMINAL_STATUSES: tuple[str, ...] = ("completed", "failed", "cancelled")

STAGE_QUEUED = "排队中"
STAGE_PREP = "准备扫描"
STAGE_ENUM = "遍历目录"
STAGE_SCREEN = "规则过滤与初筛"
STAGE_ANALYZE = "AI 校验与主体隔离"
STAGE_FINAL = "收尾"
STAGE_DONE = "已完成"
STAGE_CANCELLED = "已取消"
STAGE_FAILED = "失败"

_IGNORED_SUFFIXES = (".tmp", ".part", ".crdownload", ".download")
_MAX_WARNINGS = 30
_MAX_ERROR_SAMPLES = 20
#: queued 且没有 pid 的任务超过该秒数仍未被执行 → 视为上次启动中断的孤儿任务。
STALE_QUEUED_SECONDS = 600


# --------------------------------------------------------------------------- #
# 数据结构与统计
# --------------------------------------------------------------------------- #
@dataclass
class _FileEntry:
    path: Path
    size: int
    mtime_ns: int
    mtime: float


@dataclass
class _Candidate:
    entry: _FileEntry
    md5: str
    via: str  # 'filename' | 'ocr'
    terms: list[str] = field(default_factory=list)


@dataclass
class _BlacklistRule:
    kind: str  # 'path' | 'glob' | 'segment'
    value: str


def _empty_stats() -> dict[str, Any]:
    """新建任务的统计初值（所有计数器均为 0，便于 UI 稳定展示）。"""
    return {
        # 漏斗
        "scanned": 0,
        "eligible": 0,
        "filename_hits": 0,
        "ocr_attempted": 0,
        "ocr_hits": 0,
        "ocr_errors": 0,
        "candidates": 0,
        # 第三层
        "analyzed": 0,
        "review_created": 0,
        "quarantined": 0,
        "quarantined_copied": 0,
        "quarantined_dropped": 0,
        "ai_calls": 0,
        "ai_ok": 0,
        "ai_degraded": 0,
        "ai_budget_skipped": 0,
        # 跳过
        "skipped_unchanged": 0,
        "skipped_protected": 0,
        "skipped_archived": 0,
        "skipped_rejected": 0,
        "skipped_quarantined": 0,
        "skipped_filtered": 0,
        "skipped_duplicate": 0,
        "skipped_no_match": 0,
        # 异常与诊断
        "errors": 0,
        "walk_errors": 0,
        "duration_ms": 0,
        "warnings": [],
        "error_samples": [],
    }


def _add_warning(stats: dict[str, Any], message: str) -> None:
    warnings = stats.setdefault("warnings", [])
    if isinstance(warnings, list) and len(warnings) < _MAX_WARNINGS:
        text = str(message).strip()
        if text:
            warnings.append(text[:500])


def _stats_summary(stats: dict[str, Any]) -> str:
    return (
        f"扫描 {int(stats.get('scanned') or 0)} 个文件；符合规则 {int(stats.get('eligible') or 0)} 个；"
        f"入池 {int(stats.get('candidates') or 0)} 个（文件名 {int(stats.get('filename_hits') or 0)}、"
        f"OCR {int(stats.get('ocr_hits') or 0)}）；新建复核 {int(stats.get('review_created') or 0)} 个；"
        f"隔离/丢弃 {int(stats.get('quarantined') or 0)} 个；跳过重复 {int(stats.get('skipped_duplicate') or 0)} 个；"
        f"错误 {int(stats.get('errors') or 0)} 个。"
    )


# --------------------------------------------------------------------------- #
# 路径与过滤工具
# --------------------------------------------------------------------------- #
def _norm_path(path: str | Path) -> str:
    """规范化用于比较的绝对路径（Windows 下小写、统一正斜杠、解析 8.3 短名/符号链接）。

    必须用 realpath 而不是单纯 abspath：Windows 上 ``C:\\Users\\ADMINI~1\\...`` 与
    ``C:\\Users\\Administrator\\...`` 指向同一目录；如果白名单根目录被 resolve 成长路径而
    黑名单仍保留短名，前缀比较会失配（曾导致黑名单目录被扫描）。
    """
    try:
        resolved = os.path.realpath(str(path))
    except OSError:
        resolved = os.path.abspath(str(path))
    return os.path.normcase(resolved).replace("\\", "/")


def _path_within(child_norm: str, root_norm: str) -> bool:
    if not child_norm or not root_norm:
        return False
    if child_norm == root_norm:
        return True
    base = root_norm.rstrip("/") + "/"
    return child_norm.startswith(base)


def _ignore_filename(name: str) -> bool:
    """忽略 Office 临时文件、隐藏文件与下载中的半成品。"""
    low = name.casefold()
    if name.startswith(".") or name.startswith("~$"):
        return True
    return any(low.endswith(suffix) for suffix in _IGNORED_SUFFIXES)


def _clean_path_entry(raw: Any) -> str:
    text = str(raw or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    text = os.path.expandvars(os.path.expanduser(text))
    return text


def _has_glob(text: str) -> bool:
    return any(ch in text for ch in "*?[")


def _compile_blacklist(entries: Any) -> list[_BlacklistRule]:
    rules: list[_BlacklistRule] = []
    for raw in entries or []:
        text = _clean_path_entry(raw)
        if not text:
            continue
        # 已真实存在的路径即使含 [ 等字符也按字面量处理（Windows 合法文件名），避免误当通配符。
        if _has_glob(text) and not os.path.exists(text):
            if not os.path.isabs(text):
                text = os.path.abspath(text)
            rules.append(_BlacklistRule("glob", _norm_path(text)))
            continue
        # 只写了一个目录/文件名（没有路径分隔符、没有盘符）时按“任意层级同名项”排除，方便手填。
        if (
            "/" not in text
            and "\\" not in text
            and ":" not in text
            and not os.path.isabs(text)
        ):
            rules.append(_BlacklistRule("segment", os.path.normcase(text).strip()))
            continue
        p = Path(text)
        if not p.is_absolute():
            p = Path.cwd() / p
        rules.append(_BlacklistRule("path", _norm_path(p)))
    return rules


def _is_blacklisted(norm_path: str, rules: list[_BlacklistRule]) -> bool:
    if not rules:
        return False
    parts = norm_path.split("/")
    for rule in rules:
        if rule.kind == "segment":
            if rule.value and rule.value in parts:
                return True
        elif rule.kind == "glob":
            if fnmatch.fnmatchcase(norm_path, rule.value):
                return True
        else:
            if _path_within(norm_path, rule.value):
                return True
    return False


def _compile_filters(funnel: dict[str, Any]) -> tuple[set[str], int, int, Any, Any]:
    raw_exts = funnel.get("extensions") or list(SUPPORTED_EXTENSIONS)
    exts: set[str] = set()
    for ext in raw_exts:
        val = str(ext).strip().lower()
        if not val:
            continue
        if not val.startswith("."):
            val = "." + val
        exts.add(val)
    try:
        min_bytes = int(float(funnel.get("min_size_kb") or 0) * 1024)
    except (TypeError, ValueError):
        min_bytes = 0
    try:
        max_bytes = int(float(funnel.get("max_size_mb") or 100) * 1024 * 1024)
    except (TypeError, ValueError):
        max_bytes = 100 * 1024 * 1024
    after = parse_date(funnel.get("modified_after")) if funnel.get("modified_after") else None
    before = parse_date(funnel.get("modified_before")) if funnel.get("modified_before") else None
    return exts, min_bytes, max_bytes, after, before


def _check_rules(
    entry: _FileEntry,
    exts: set[str],
    min_bytes: int,
    max_bytes: int,
    after: Any,
    before: Any,
) -> tuple[bool, str]:
    ext = entry.path.suffix.lower()
    if ext not in exts:
        return False, f"扩展名 {ext or '(无扩展名)'} 不在允许范围"
    if entry.size < min_bytes:
        return False, f"文件小于 {round(min_bytes / 1024, 2)} KB 下限（实际 {entry.size} B）"
    if entry.size > max_bytes:
        return False, f"文件大于 {round(max_bytes / (1024 * 1024), 2)} MB 上限（实际 {entry.size} B）"
    try:
        local_date = datetime.fromtimestamp(entry.mtime, TZ).date()
    except (OverflowError, OSError, ValueError):
        return False, "文件修改时间无法解析"
    if after is not None and local_date < after:
        return False, f"修改日期 {local_date.isoformat()} 早于 {after.isoformat()}"
    if before is not None and local_date > before:
        return False, f"修改日期 {local_date.isoformat()} 晚于 {before.isoformat()}"
    return True, ""


def _match_keywords(text: str, keywords: list[str]) -> list[str]:
    """忽略空白与大小写做关键词命中，返回命中的原始关键词（保持配置顺序）。"""
    hay = re.sub(r"\s+", "", str(text or "")).casefold()
    if not hay:
        return []
    hits: list[str] = []
    for kw in keywords:
        needle = re.sub(r"\s+", "", str(kw)).casefold()
        if needle and needle in hay and kw not in hits:
            hits.append(kw)
    return hits


# --------------------------------------------------------------------------- #
# 数据库小工具
# --------------------------------------------------------------------------- #
def _get_scanned_row(lib: Library, path_key: str) -> Any:
    with session(lib) as con:
        return con.execute("SELECT * FROM scanned_files WHERE path_key = ?", (path_key,)).fetchone()


def _upsert_scanned(
    lib: Library,
    entry: _FileEntry,
    *,
    file_md5: str,
    job_id: int,
    decision: str,
    reason: str = "",
) -> None:
    """登记扫描状态；已归档/已拒绝/已隔离的既有决策不会被覆盖。"""
    now = now_iso()
    with session(lib) as con:
        con.execute(
            "INSERT INTO scanned_files(path_key, path, file_md5, size, mtime_ns, last_job_id, decision, reason, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(path_key) DO UPDATE SET path=excluded.path, file_md5=excluded.file_md5, "
            "size=excluded.size, mtime_ns=excluded.mtime_ns, last_job_id=excluded.last_job_id, "
            "decision=excluded.decision, reason=excluded.reason, updated_at=excluded.updated_at "
            "WHERE scanned_files.decision NOT IN ('archived', 'rejected', 'quarantined')",
            (
                normalize_path_key(entry.path),
                str(entry.path),
                file_md5 or "",
                int(entry.size),
                int(entry.mtime_ns),
                int(job_id),
                decision,
                (reason or "")[:500],
                now,
            ),
        )


def _record_error(
    lib: Library,
    job_id: int,
    tracker: "_JobTracker",
    entry: _FileEntry | None,
    *,
    md5: str = "",
    message: str,
) -> None:
    stats = tracker.stats
    stats["errors"] = int(stats.get("errors") or 0) + 1
    samples = stats.setdefault("error_samples", [])
    if isinstance(samples, list) and len(samples) < _MAX_ERROR_SAMPLES:
        samples.append({"path": str(entry.path) if entry is not None else "", "error": str(message)[:400]})
    if entry is not None:
        try:
            _upsert_scanned(lib, entry, file_md5=md5, job_id=job_id, decision="error", reason=str(message))
        except Exception:  # noqa: BLE001 - 记录失败不应中断整个任务
            logger.debug("登记扫描错误状态失败", exc_info=True)


# --------------------------------------------------------------------------- #
# 进度跟踪
# --------------------------------------------------------------------------- #
class _JobTracker:
    """在内存中累计进度/统计，按节流频率写回 ``scan_jobs``（阶段边界强制刷盘）。"""

    FLUSH_INTERVAL = 0.25

    def __init__(self, lib: Library, job_id: int):
        self.lib = lib
        self.job_id = int(job_id)
        self.stats: dict[str, Any] = _empty_stats()
        self.progress: float = 0.0
        self.stage: str = STAGE_PREP
        self._last_flush = 0.0
        self._started_monotonic = time.monotonic()

    def set(self, *, stage: str | None = None, progress: float | None = None) -> None:
        if stage is not None:
            self.stage = stage
        if progress is not None:
            self.progress = max(0.0, min(1.0, float(progress)))

    def flush(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_flush) < self.FLUSH_INTERVAL:
            return
        self._last_flush = now
        try:
            with session(self.lib) as con:
                con.execute(
                    "UPDATE scan_jobs SET stage = ?, progress = ?, stats = ?, updated_at = ? "
                    "WHERE id = ? AND status IN ('running', 'cancel_requested')",
                    (
                        self.stage,
                        round(float(self.progress), 4),
                        json_dumps(self.stats),
                        now_iso(),
                        self.job_id,
                    ),
                )
        except Exception:  # noqa: BLE001 - 进度刷盘失败不应中断扫描
            logger.debug("刷新扫描任务进度失败", exc_info=True)

    def finish(
        self,
        status: str,
        *,
        stage: str,
        progress: float | None = None,
        error: str = "",
    ) -> bool:
        """写入终态；若首次写库失败会短暂重试一次，绝不留下永久 running。"""
        self.stage = stage
        if progress is not None:
            self.progress = max(0.0, min(1.0, float(progress)))
        self.stats["duration_ms"] = int((time.monotonic() - self._started_monotonic) * 1000)
        now = now_iso()
        last_exc: Exception | None = None
        for _ in range(2):
            try:
                with session(self.lib) as con:
                    con.execute(
                        "UPDATE scan_jobs SET status = ?, stage = ?, progress = ?, stats = ?, error = ?, "
                        "finished_at = ?, updated_at = ? WHERE id = ?",
                        (
                            status,
                            stage,
                            round(float(self.progress), 4),
                            json_dumps(self.stats),
                            (error or "")[:2000],
                            now,
                            now,
                            self.job_id,
                        ),
                    )
                return True
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                time.sleep(0.05)
        logger.error("扫描任务 #%s 终态写入失败：%s", self.job_id, last_exc)
        return False


def _force_not_running(lib: Library, job_id: int) -> None:
    """最后一道保险：若任务仍处于 running/cancel_requested，强制置 failed。"""
    now = now_iso()
    with session(lib) as con:
        con.execute(
            "UPDATE scan_jobs SET status = 'failed', stage = ?, "
            "error = CASE WHEN error = '' THEN ? ELSE error END, "
            "finished_at = COALESCE(finished_at, ?), updated_at = ? "
            "WHERE id = ? AND status IN ('running', 'cancel_requested')",
            (STAGE_FAILED, "扫描任务异常中断，未正常收尾", now, now, int(job_id)),
        )


def _is_cancel_requested(lib: Library, job_id: int) -> bool:
    try:
        with session(lib) as con:
            row = con.execute("SELECT status FROM scan_jobs WHERE id = ?", (int(job_id),)).fetchone()
    except Exception:  # noqa: BLE001
        return False
    return bool(row) and str(row["status"]) == "cancel_requested"


# --------------------------------------------------------------------------- #
# 枚举（遍历目录 + 路径级规则）
# --------------------------------------------------------------------------- #
def _expand_whitelist(lib: Library, funnel: dict[str, Any], stats: dict[str, Any]) -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()
    lib_norm = _norm_path(lib.root)
    for raw in funnel.get("whitelist") or []:
        text = _clean_path_entry(raw)
        if not text:
            continue
        candidates: list[Path] = []
        # 已存在的字面路径优先（含 [ 的目录名很常见，不应误当通配符）。
        if _has_glob(text) and not os.path.exists(text):
            pattern = text if os.path.isabs(text) else os.path.abspath(text)
            try:
                matches = sorted(glob.glob(pattern, recursive=True))
            except Exception as exc:  # noqa: BLE001
                stats["walk_errors"] = int(stats.get("walk_errors") or 0) + 1
                _add_warning(stats, f"白名单通配符解析失败：{text}（{exc}）")
                continue
            if not matches:
                _add_warning(stats, f"白名单通配符未匹配到任何路径：{text}")
                continue
            candidates = [Path(m) for m in matches]
        else:
            candidates = [Path(text)]
        for cand in candidates:
            try:
                p = cand.expanduser().resolve(strict=False)
            except OSError:
                p = cand.absolute()
            pnorm = _norm_path(p)
            if pnorm in seen:
                continue
            seen.add(pnorm)
            if _path_within(pnorm, lib_norm):
                _add_warning(stats, f"白名单路径位于材料库内部，已跳过：{p}")
                continue
            if not p.exists():
                _add_warning(stats, f"白名单路径不存在或不可访问：{p}")
                continue
            roots.append(p)
    return roots


def _enumerate_entries(
    lib: Library,
    funnel: dict[str, Any],
    stats: dict[str, Any],
    tracker: _JobTracker,
) -> list[_FileEntry]:
    """遍历白名单 → 产出所有待评估的常规文件（已剪枝黑名单/跳过目录/库内部）。"""
    entries: list[_FileEntry] = []
    seen_keys: set[str] = set()
    lib_norm = _norm_path(lib.root)
    blacklist = _compile_blacklist(funnel.get("blacklist"))
    skip_dirs = {
        str(x).strip().strip("/\\").casefold()
        for x in (funnel.get("skip_dirs") or DEFAULT_SKIP_DIRS)
        if str(x).strip()
    }
    roots = _expand_whitelist(lib, funnel, stats)

    def add_file(p: Path) -> None:
        name = p.name
        if _ignore_filename(name):
            return
        try:
            pk = normalize_path_key(p)
        except OSError:
            return
        if pk in seen_keys:
            return
        pnorm = _norm_path(p)
        if _path_within(pnorm, lib_norm) or _is_blacklisted(pnorm, blacklist):
            return
        try:
            st = p.stat()
        except OSError as exc:
            stats["walk_errors"] = int(stats.get("walk_errors") or 0) + 1
            stats["errors"] = int(stats.get("errors") or 0) + 1
            _add_warning(stats, f"无法读取文件信息：{p}（{exc}）")
            return
        if not os.path.isfile(p):
            return
        seen_keys.add(pk)
        entries.append(
            _FileEntry(
                path=p,
                size=int(st.st_size),
                mtime_ns=int(st.st_mtime_ns),
                mtime=float(st.st_mtime),
            )
        )
        stats["scanned"] = len(entries)
        tracker.flush()

    for root in roots:
        root_norm = _norm_path(root)
        if _path_within(root_norm, lib_norm):
            continue
        try:
            is_file = root.is_file()
            is_dir = root.is_dir()
        except OSError:
            is_file, is_dir = False, False
        if is_file:
            add_file(root)
            continue
        if not is_dir:
            _add_warning(stats, f"白名单路径不是文件或目录：{root}")
            continue

        def _on_walk_error(exc: OSError) -> None:
            stats["walk_errors"] = int(stats.get("walk_errors") or 0) + 1
            stats["errors"] = int(stats.get("errors") or 0) + 1
            _add_warning(stats, f"无法遍历目录：{getattr(exc, 'filename', '') or exc}（{exc}）")

        try:
            walker = os.walk(root, topdown=True, onerror=_on_walk_error, followlinks=False)
            for dirpath, dirnames, filenames in walker:
                cur = Path(dirpath)
                cur_norm = _norm_path(cur)
                if _path_within(cur_norm, lib_norm) or _is_blacklisted(cur_norm, blacklist):
                    dirnames[:] = []
                    continue
                kept: list[str] = []
                for d in sorted(dirnames):
                    if d.casefold() in skip_dirs:
                        continue
                    child_norm = _norm_path(cur / d)
                    if _path_within(child_norm, lib_norm) or _is_blacklisted(child_norm, blacklist):
                        continue
                    kept.append(d)
                dirnames[:] = kept
                for fname in sorted(filenames):
                    add_file(cur / fname)
        except OSError as exc:
            stats["walk_errors"] = int(stats.get("walk_errors") or 0) + 1
            stats["errors"] = int(stats.get("errors") or 0) + 1
            _add_warning(stats, f"遍历目录失败：{root}（{exc}）")
    return entries


# --------------------------------------------------------------------------- #
# MD5 去重
# --------------------------------------------------------------------------- #
def _find_duplicate(lib: Library, md5: str, path_key: str, seen_md5: dict[str, str]) -> str:
    """返回重复原因；无重复返回空串。"""
    if md5 in seen_md5:
        return f"与本次任务已入池文件内容相同：{seen_md5[md5]}"
    material = get_material_by_md5(lib, md5)
    if material is not None:
        return f"与已归档材料《{material.title}》内容相同（MD5 去重）"
    pending = review_service.pending_review_by_md5(lib, md5)
    if pending is not None:
        return f"与人工复核台待确认项 #{pending.id} 内容相同（MD5 去重）"
    with session(lib) as con:
        row = con.execute(
            "SELECT id, status FROM review_items WHERE file_md5 = ? AND status IN ('archived', 'rejected', 'quarantined') "
            "ORDER BY id DESC LIMIT 1",
            (md5,),
        ).fetchone()
        if row is not None:
            return f"该内容在人工复核台已有处理记录（#{row['id']} {row['status']}），不重复入队"
        row = con.execute(
            "SELECT path, decision FROM scanned_files WHERE file_md5 = ? AND path_key <> ? "
            "AND decision IN ('archived', 'rejected', 'quarantined', 'review') "
            "ORDER BY updated_at DESC, path_key LIMIT 1",
            (md5, path_key),
        ).fetchone()
        if row is not None:
            return f"与已登记文件（{row['decision']}）内容相同：{row['path']}"
    return ""


# --------------------------------------------------------------------------- #
# 第二层：规则过滤 + 文件名 / 首页 OCR 初筛
# --------------------------------------------------------------------------- #
def _screen_entries(
    lib: Library,
    job_id: int,
    tracker: _JobTracker,
    entries: list[_FileEntry],
    funnel: dict[str, Any],
    scope: str,
) -> tuple[list[_Candidate], bool]:
    """对枚举结果应用增量/过滤/去重/关键词+OCR；返回 (候选列表, 是否被取消)。"""
    stats = tracker.stats
    exts, min_bytes, max_bytes, after, before = _compile_filters(funnel)
    keywords = [str(k).strip() for k in (funnel.get("keywords") or []) if str(k).strip()]
    strong_keywords = [str(k).strip() for k in (funnel.get("strong_keywords") or []) if str(k).strip()]
    candidates: list[_Candidate] = []
    seen_md5: dict[str, str] = {}
    total = max(1, len(entries))

    for idx, entry in enumerate(entries):
        if _is_cancel_requested(lib, job_id):
            stats["candidates"] = len(candidates)
            return candidates, True
        tracker.set(stage=STAGE_SCREEN, progress=0.10 + 0.48 * (idx / total))
        pk = normalize_path_key(entry.path)
        prev = _get_scanned_row(lib, pk)
        prev_decision = str(prev["decision"]) if prev is not None else ""
        unchanged = bool(
            prev is not None
            and int(prev["size"] or 0) == entry.size
            and int(prev["mtime_ns"] or 0) == entry.mtime_ns
        )

        # 已归档/已拒绝/已隔离：任何扫描模式都不再重复入队（即使路径内容已变化）。
        if prev_decision in PROTECTED_DECISIONS:
            stats["skipped_protected"] = int(stats.get("skipped_protected") or 0) + 1
            breakdown = f"skipped_{prev_decision}"
            stats[breakdown] = int(stats.get(breakdown) or 0) + 1
            tracker.flush()
            continue

        # 增量：同路径且 size+mtime_ns 未变直接跳过；错误记录允许重试。
        if scope != SCOPE_FULL and prev is not None and unchanged and prev_decision != "error":
            stats["skipped_unchanged"] = int(stats.get("skipped_unchanged") or 0) + 1
            tracker.flush()
            continue

        ok, why = _check_rules(entry, exts, min_bytes, max_bytes, after, before)
        if not ok:
            stats["skipped_filtered"] = int(stats.get("skipped_filtered") or 0) + 1
            try:
                _upsert_scanned(lib, entry, file_md5="", job_id=job_id, decision="filtered", reason=why)
            except Exception:  # noqa: BLE001
                logger.debug("记录过滤状态失败", exc_info=True)
            tracker.flush()
            continue

        stats["eligible"] = int(stats.get("eligible") or 0) + 1
        try:
            md5 = hash_file(entry.path)
        except Exception as exc:  # noqa: BLE001
            _record_error(lib, job_id, tracker, entry, message=f"计算 MD5 失败：{exc}")
            tracker.flush()
            continue

        duplicate_reason = _find_duplicate(lib, md5, pk, seen_md5)
        if duplicate_reason:
            stats["skipped_duplicate"] = int(stats.get("skipped_duplicate") or 0) + 1
            decision = "duplicate"
            if prev_decision == "review" and review_service.pending_review_by_md5(lib, md5) is not None:
                decision = "review"
            try:
                _upsert_scanned(
                    lib, entry, file_md5=md5, job_id=job_id, decision=decision, reason=duplicate_reason
                )
            except Exception:  # noqa: BLE001
                logger.debug("记录重复状态失败", exc_info=True)
            tracker.flush()
            continue

        name_hits = _match_keywords(entry.path.name, keywords)
        if name_hits:
            via = "filename"
            terms = name_hits
            stats["filename_hits"] = int(stats.get("filename_hits") or 0) + 1
        else:
            stats["ocr_attempted"] = int(stats.get("ocr_attempted") or 0) + 1
            try:
                text, warnings = quick_screen_text(entry.path, do_ocr=True)
            except Exception as exc:  # noqa: BLE001
                _record_error(lib, job_id, tracker, entry, md5=md5, message=f"首页文字提取/OCR 失败：{exc}")
                tracker.flush()
                continue
            warning_texts = [str(w) for w in (warnings or []) if str(w).strip()]
            if warning_texts:
                stats["ocr_errors"] = int(stats.get("ocr_errors") or 0) + 1
                _add_warning(stats, f"{entry.path.name}: {'；'.join(warning_texts)}")
            hit_terms = _match_keywords(text or "", strong_keywords)
            if hit_terms:
                via = "ocr"
                terms = hit_terms
                stats["ocr_hits"] = int(stats.get("ocr_hits") or 0) + 1
            else:
                stats["skipped_no_match"] = int(stats.get("skipped_no_match") or 0) + 1
                reason = "文件名未命中关键词，首页文字/OCR 未命中强特征词"
                if warning_texts:
                    reason += "（" + "；".join(warning_texts)[:160] + "）"
                try:
                    _upsert_scanned(lib, entry, file_md5=md5, job_id=job_id, decision="no_match", reason=reason)
                except Exception:  # noqa: BLE001
                    logger.debug("记录未命中状态失败", exc_info=True)
                tracker.flush()
                continue

        candidates.append(_Candidate(entry=entry, md5=md5, via=via, terms=list(terms)))
        seen_md5[md5] = str(entry.path)
        stats["candidates"] = len(candidates)
        tracker.flush()

    stats["candidates"] = len(candidates)
    return candidates, False


# --------------------------------------------------------------------------- #
# 第三层：AI 校验 + 主体隔离 + 复核入库
# --------------------------------------------------------------------------- #
def _quarantine_path(lib: Library, target: Path) -> str:
    try:
        return target.resolve().relative_to(lib.root.resolve()).as_posix()
    except (ValueError, OSError):
        return str(target)


def _commit_candidate(
    lib: Library,
    job_id: int,
    tracker: _JobTracker,
    cand: _Candidate,
    analysis: AnalysisResult,
    funnel: dict[str, Any],
) -> None:
    """根据分析结果的归属决定隔离/丢弃或生成 scan 来源待复核项。"""
    stats = tracker.stats
    proposal = analysis.proposal if isinstance(analysis.proposal, dict) else {}
    owner = str(proposal.get("ownership") or "uncertain").strip() or "uncertain"
    subject = str(proposal.get("subject_name") or "").strip()
    evidence = str(proposal.get("ownership_evidence") or "").strip()
    entry = cand.entry
    pk = normalize_path_key(entry.path)

    if owner == "other":
        reason = f"判定为非本人（{subject or '排除名单人员'}）：{evidence or '命中排除名单'}"
        if bool(funnel.get("copy_other_to_quarantine")):
            target: Path | None = None
            try:
                lib.quarantine_dir.mkdir(parents=True, exist_ok=True)
                safe_name = safe_filename(
                    entry.path.name, max_len=120, default=f"材料_{cand.md5[:8]}"
                )
                target = unique_path(lib.quarantine_dir, safe_name)
                shutil.copy2(entry.path, target)
                if target.stat().st_size != entry.size or hash_file(target) != cand.md5:
                    raise OSError("隔离副本与原文件校验不一致（文件可能在扫描期间被修改）")
            except Exception:
                if target is not None:
                    try:
                        if target.exists():
                            target.unlink()
                    except OSError:
                        pass
                raise
            stats["quarantined"] = int(stats.get("quarantined") or 0) + 1
            stats["quarantined_copied"] = int(stats.get("quarantined_copied") or 0) + 1
            reason += f"；已复制到隔离区：{_quarantine_path(lib, target)}（未入底库）"
        else:
            stats["quarantined"] = int(stats.get("quarantined") or 0) + 1
            stats["quarantined_dropped"] = int(stats.get("quarantined_dropped") or 0) + 1
            reason += "；未复制到隔离区（copy_other_to_quarantine=false），仅登记丢弃（未入底库）"
        _upsert_scanned(
            lib, entry, file_md5=cand.md5, job_id=job_id, decision="quarantined", reason=reason
        )
        log_event(
            lib,
            "quarantine",
            f"扫描隔离：{entry.path.name}",
            reason,
            entity_type="scan_job",
            entity_id=job_id,
        )
        return

    # 本人或待确认：进入人工复核台（auto_quarantine=False，由人工确认是否归档）。
    result = review_service.create_review_from_analysis(
        lib,
        analysis=analysis,
        path=entry.path,
        original_name=entry.path.name,
        source_type="scan",
        source_ref=str(job_id),
        source_path=str(entry.path),
        staging_path="",
        auto_quarantine=False,
    )
    status = str(result.get("status") or "")
    if status == "created":
        review = result.get("review")
        review_id = result.get("review_id")
        if review_id is None and review is not None:
            review_id = getattr(review, "id", None)
        stats["review_created"] = int(stats.get("review_created") or 0) + 1
        owner_label = OWNERSHIP_LABELS.get(owner, owner)
        _upsert_scanned(
            lib,
            entry,
            file_md5=cand.md5,
            job_id=job_id,
            decision="review",
            reason=f"进入人工复核台 #{review_id}（{owner_label}；{cand.via} 命中：{'、'.join(cand.terms[:4])}）",
        )
    elif status in ("duplicate_archived", "duplicate_pending"):
        stats["skipped_duplicate"] = int(stats.get("skipped_duplicate") or 0) + 1
        prev = _get_scanned_row(lib, pk)
        decision = "review" if (prev is not None and str(prev["decision"]) == "review") else "duplicate"
        _upsert_scanned(
            lib,
            entry,
            file_md5=cand.md5,
            job_id=job_id,
            decision=decision,
            reason=str(result.get("message") or status),
        )
    elif status == "quarantined":
        # auto_quarantine=False 时理论上不会走到这里；防御性兼容。
        stats["quarantined"] = int(stats.get("quarantined") or 0) + 1
        if result.get("quarantine_path"):
            stats["quarantined_copied"] = int(stats.get("quarantined_copied") or 0) + 1
        else:
            stats["quarantined_dropped"] = int(stats.get("quarantined_dropped") or 0) + 1
        _upsert_scanned(
            lib,
            entry,
            file_md5=cand.md5,
            job_id=job_id,
            decision="quarantined",
            reason=str(result.get("message") or "已隔离"),
        )
    else:
        raise RuntimeError(f"复核入库返回未知状态：{status!r}")


def _analyze_candidates(
    lib: Library,
    job_id: int,
    tracker: _JobTracker,
    candidates: list[_Candidate],
    funnel: dict[str, Any],
    profile: Profile,
    ai_settings: AISettings,
    ai_available: bool,
) -> bool:
    """第三层：逐个候选识别、归属校验与落库；返回是否被取消。"""
    stats = tracker.stats
    total = max(1, len(candidates))
    try:
        max_ai_candidates = max(0, int(funnel.get("max_ai_candidates") or 0))
    except (TypeError, ValueError):
        max_ai_candidates = 60

    for idx, cand in enumerate(candidates):
        if _is_cancel_requested(lib, job_id):
            return True
        tracker.set(stage=STAGE_ANALYZE, progress=0.60 + 0.36 * (idx / total))

        use_ai = False
        if ai_available:
            if int(stats.get("ai_calls") or 0) < max_ai_candidates:
                use_ai = True
                stats["ai_calls"] = int(stats.get("ai_calls") or 0) + 1
            else:
                stats["ai_budget_skipped"] = int(stats.get("ai_budget_skipped") or 0) + 1

        try:
            analysis = analyze_path(
                lib,
                cand.entry.path,
                md5=cand.md5,
                original_name=cand.entry.path.name,
                profile=profile,
                use_ai=use_ai,
                ai_settings=ai_settings,
            )
        except Exception as exc:  # noqa: BLE001
            _record_error(lib, job_id, tracker, cand.entry, md5=cand.md5, message=f"识别失败：{exc}")
            tracker.flush()
            continue

        stats["analyzed"] = int(stats.get("analyzed") or 0) + 1
        parser = analysis.proposal.get("parser") if isinstance(analysis.proposal, dict) else None
        if isinstance(parser, dict):
            if parser.get("ai_used"):
                stats["ai_ok"] = int(stats.get("ai_ok") or 0) + 1
            if parser.get("ai_error"):
                stats["ai_degraded"] = int(stats.get("ai_degraded") or 0) + 1
                _add_warning(stats, f"{cand.entry.path.name}: 大模型失败已降级本地规则（{str(parser.get('ai_error'))[:160]}）")

        if _is_cancel_requested(lib, job_id):
            # 取消请求已到：当前候选的识别结果不再落入复核台/隔离区。
            tracker.flush()
            return True

        try:
            _commit_candidate(lib, job_id, tracker, cand, analysis, funnel)
        except Exception as exc:  # noqa: BLE001
            _record_error(lib, job_id, tracker, cand.entry, md5=cand.md5, message=f"写入复核/隔离结果失败：{exc}")
        tracker.flush()

    return False


# --------------------------------------------------------------------------- #
# 任务执行
# --------------------------------------------------------------------------- #
def _finish_cancelled(lib: Library, job_id: int, tracker: _JobTracker) -> ScanJob:
    tracker.finish("cancelled", stage=STAGE_CANCELLED, error="")
    log_event(
        lib,
        "scan",
        f"历史盘扫描已取消（任务 #{job_id}）",
        _stats_summary(tracker.stats),
        entity_type="scan_job",
        entity_id=job_id,
    )
    current = get_job(lib, job_id)
    if current is None:
        raise NotFoundError(f"扫描任务 #{job_id} 不存在")
    return current


def _execute_scan(lib: Library, job_id: int, tracker: _JobTracker, *, scope: str) -> ScanJob:
    stats = tracker.stats
    tracker.set(stage=STAGE_PREP, progress=0.02)
    tracker.flush(force=True)

    funnel = get_funnel_settings(lib)
    profile = get_active_profile(lib)
    ai_settings = get_ai_settings(lib)
    ai_available = bool(ai_settings.enabled and ai_settings.configured)

    whitelist = [str(x).strip() for x in (funnel.get("whitelist") or []) if str(x).strip()]
    if not whitelist:
        _add_warning(stats, "未配置白名单目录，本次未扫描任何文件。")
        log_event(
            lib,
            "warning",
            f"历史盘扫描未配置白名单（任务 #{job_id}）",
            "请先在「历史盘漏斗」设置中填写白名单目录后再扫描。",
            entity_type="scan_job",
            entity_id=job_id,
        )

    tracker.set(stage=STAGE_ENUM, progress=0.04)
    tracker.flush(force=True)
    entries = _enumerate_entries(lib, funnel, stats, tracker)
    stats["scanned"] = len(entries)
    tracker.flush(force=True)

    candidates, cancelled = _screen_entries(lib, job_id, tracker, entries, funnel, scope)
    if cancelled:
        return _finish_cancelled(lib, job_id, tracker)
    stats["candidates"] = len(candidates)

    tracker.set(stage=STAGE_ANALYZE, progress=0.60)
    tracker.flush(force=True)
    if candidates:
        cancelled = _analyze_candidates(
            lib, job_id, tracker, candidates, funnel, profile, ai_settings, ai_available
        )
        if cancelled:
            return _finish_cancelled(lib, job_id, tracker)
    # 最后一个候选处理完后、收尾前也可能刚收到取消请求：同样以 cancelled 收尾。
    if _is_cancel_requested(lib, job_id):
        return _finish_cancelled(lib, job_id, tracker)

    tracker.set(stage=STAGE_FINAL, progress=0.98)
    tracker.flush(force=True)
    tracker.finish("completed", stage=STAGE_DONE, progress=1.0, error="")
    log_event(
        lib,
        "scan",
        f"历史盘扫描完成（任务 #{job_id}）",
        _stats_summary(stats),
        entity_type="scan_job",
        entity_id=job_id,
    )
    current = get_job(lib, job_id)
    if current is None:
        raise NotFoundError(f"扫描任务 #{job_id} 不存在")
    return current


# --------------------------------------------------------------------------- #
# 公开 API
# --------------------------------------------------------------------------- #
def get_job(lib: Library, job_id: int) -> ScanJob | None:
    """读取单个扫描任务；不存在返回 None。"""
    with session(lib) as con:
        row = con.execute("SELECT * FROM scan_jobs WHERE id = ?", (int(job_id),)).fetchone()
    return ScanJob.from_row(row) if row else None


def list_jobs(lib: Library, limit: int = 20, status: str | None = None) -> list[ScanJob]:
    """最近扫描任务（新→旧）；status 可选过滤（含 cancel_requested 等原始状态值）。"""
    try:
        lim = max(1, min(500, int(limit)))
    except (TypeError, ValueError):
        lim = 20
    sql = "SELECT * FROM scan_jobs"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(str(status))
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(lim)
    with session(lib) as con:
        rows = con.execute(sql, params).fetchall()
    return [ScanJob.from_row(r) for r in rows]


def count_running(lib: Library) -> int:
    """活动任务数：queued + running + cancel_requested（防并发判断用）。"""
    placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    with session(lib) as con:
        row = con.execute(
            f"SELECT COUNT(*) AS n FROM scan_jobs WHERE status IN ({placeholders})", ACTIVE_STATUSES
        ).fetchone()
    return int(row["n"] or 0) if row else 0


def job_to_dict(job: ScanJob) -> dict[str, Any]:
    """把 ScanJob 转为可直接 JSON 化/展示的字典（附加中文状态与百分比）。"""
    return {
        "id": job.id,
        "mode": job.mode,
        "scope": job.scope,
        "status": job.status,
        "status_label": JOB_STATUS_LABELS.get(job.status, job.status),
        "stage": job.stage,
        "progress": job.progress,
        "progress_percent": round(float(job.progress or 0.0) * 100, 1),
        "stats": dict(job.stats or {}),
        "error": job.error,
        "triggered_by": job.triggered_by,
        "pid": job.pid,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "updated_at": job.updated_at,
    }


def scan_log_path(lib: Library, job_id: int) -> Path:
    """扫描 worker 的标准输出/错误日志路径：``<lib>/logs/scan_job_<id>.log``。"""
    return lib.logs_dir / f"scan_job_{int(job_id)}.log"


def _pid_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        import psutil  # type: ignore

        return bool(psutil.pid_exists(pid))
    except Exception:  # noqa: BLE001
        pass
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
    except Exception:  # noqa: BLE001
        return False


def _job_age_seconds(value: Any) -> float | None:
    """created_at/updated_at（ISO 文本）距今秒数；无法解析返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    try:
        return max(0.0, (now_dt() - dt).total_seconds())
    except Exception:  # noqa: BLE001
        return None


def _reap_stale_jobs(lib: Library, *, exclude_job_id: int | None = None) -> list[int]:
    """清理孤儿任务并标记 failed，避免永久占用“防并发”锁。

    * running / cancel_requested：有 pid 但进程已不存在 → failed；
    * queued：已写 pid 但进程已不存在 → failed；或没有 pid 且排队超过 10 分钟 → failed。
    """
    try:
        with session(lib) as con:
            rows = con.execute(
                "SELECT id, pid, status, created_at FROM scan_jobs "
                "WHERE status IN ('running', 'cancel_requested', 'queued')"
            ).fetchall()
    except Exception:  # noqa: BLE001
        return []
    reaped: list[int] = []
    for row in rows:
        jid = int(row["id"])
        if exclude_job_id is not None and jid == int(exclude_job_id):
            continue
        status = str(row["status"] or "")
        pid = row["pid"]
        if status == "queued":
            if pid is not None and int(pid or 0) > 0:
                if _pid_alive(int(pid)):
                    continue
                reason = f"扫描进程（PID {pid}）已退出但任务仍为排队状态，已自动标记失败。"
            else:
                age = _job_age_seconds(row["created_at"])
                if age is None or age < STALE_QUEUED_SECONDS:
                    continue
                reason = (
                    f"任务排队超过 {STALE_QUEUED_SECONDS // 60} 分钟仍未被 worker 领取，已自动标记失败。"
                )
            where = "status = 'queued'"
        else:
            if pid is None or int(pid or 0) <= 0:
                continue
            if _pid_alive(int(pid)):
                continue
            reason = f"扫描进程（PID {pid}）已退出但任务未正常收尾，已自动标记失败。"
            where = "status IN ('running', 'cancel_requested')"
        now = now_iso()
        try:
            with session(lib) as con:
                cur = con.execute(
                    "UPDATE scan_jobs SET status = 'failed', stage = ?, error = ?, finished_at = ?, updated_at = ? "
                    f"WHERE id = ? AND {where}",
                    (STAGE_FAILED, reason, now, now, jid),
                )
            if cur.rowcount:
                reaped.append(jid)
                log_event(
                    lib,
                    "warning",
                    f"扫描任务 #{jid} 异常中断，已自动收尾",
                    reason,
                    entity_type="scan_job",
                    entity_id=jid,
                )
        except Exception:  # noqa: BLE001
            logger.debug("清理孤儿扫描任务失败：%s", jid, exc_info=True)
    return reaped


def create_scan_job(
    lib: Library,
    *,
    mode: str = MODE_MANUAL,
    scope: str = SCOPE_INCREMENTAL,
    triggered_by: str = "ui",
) -> ScanJob:
    """仅创建 queued 任务（不启动进程）；已有活动任务时抛 ScannerError。

    供 scheduler 同步执行与测试使用；UI 一般直接调用 ``start_scan_job``。
    """
    mode = str(mode or MODE_MANUAL).strip() or MODE_MANUAL
    scope = str(scope or SCOPE_INCREMENTAL).strip() or SCOPE_INCREMENTAL
    if mode not in MODES:
        raise ValidationError(f"未知的扫描模式：{mode}")
    if scope not in SCOPES:
        raise ValidationError(f"未知的扫描范围：{scope}（应为 incremental 或 full）")
    _reap_stale_jobs(lib)
    now = now_iso()
    try:
        with session(lib) as con:
            con.execute("BEGIN IMMEDIATE")
            active = con.execute(
                "SELECT id, status FROM scan_jobs WHERE status IN ('queued', 'running', 'cancel_requested') "
                "ORDER BY id LIMIT 1"
            ).fetchone()
            if active is not None:
                raise ScannerError(
                    f"已有扫描任务 #{active['id']} 正在运行或排队，请等待完成或先取消。"
                )
            cur = con.execute(
                "INSERT INTO scan_jobs(mode, scope, status, stage, progress, stats, error, triggered_by, created_at, updated_at) "
                "VALUES (?, ?, 'queued', ?, 0, ?, '', ?, ?, ?)",
                (
                    mode,
                    scope,
                    STAGE_QUEUED,
                    json_dumps(_empty_stats()),
                    str(triggered_by or "")[:60],
                    now,
                    now,
                ),
            )
            job_id = int(cur.lastrowid)
    except ScannerError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ScannerError(f"创建扫描任务失败：{exc}") from exc
    job = get_job(lib, job_id)
    if job is None:  # pragma: no cover - 插入后立即查询理论不会为空
        raise ScannerError("扫描任务创建后无法读取，请检查材料库数据库")
    return job


def start_scan_job(
    lib: Library,
    mode: str = MODE_MANUAL,
    scope: str = SCOPE_INCREMENTAL,
    triggered_by: str = "ui",
) -> ScanJob:
    """创建 queued 任务并以 ``sys.executable -m app.worker scan --job-id ID`` 后台执行。

    环境变量会传递 ``MATERIAL_HUB_HOME`` / ``MATERIAL_HUB_CONFIG_DIR``，日志写
    ``<lib>/logs/scan_job_<id>.log``。已有活动任务时抛 ``ScannerError``；
    worker 进程启动失败会把任务标记 failed 并抛 ``ScannerError``。
    """
    job = create_scan_job(lib, mode=mode, scope=scope, triggered_by=triggered_by)
    log_path = scan_log_path(lib, job.id)
    env = os.environ.copy()
    env["MATERIAL_HUB_HOME"] = str(lib.root)
    env["MATERIAL_HUB_CONFIG_DIR"] = str(lib.config_dir)
    env["MATERIAL_HUB_DISABLE_RUNTIME"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        str(PROJECT_ROOT) + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
    )
    cmd = [sys.executable, "-m", "app.worker", "scan", "--job-id", str(job.id)]
    creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0

    proc: Any = None
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "ab") as log_file:
            header = (
                f"[{now_iso()}] [scan] 启动任务 #{job.id} | mode={job.mode} scope={job.scope} "
                f"triggered_by={job.triggered_by} | home={lib.root}\n"
            )
            log_file.write(header.encode("utf-8"))
            log_file.flush()
            proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
    except Exception as exc:  # noqa: BLE001
        message = f"启动扫描进程失败：{type(exc).__name__}: {exc}"
        now = now_iso()
        try:
            with session(lib) as con:
                con.execute(
                    "UPDATE scan_jobs SET status = 'failed', stage = ?, error = ?, finished_at = ?, updated_at = ? "
                    "WHERE id = ? AND status = 'queued'",
                    (STAGE_FAILED, message[:2000], now, now, job.id),
                )
        except Exception:  # noqa: BLE001
            logger.exception("标记扫描启动失败状态时出错")
        log_event(lib, "warning", f"历史盘扫描启动失败（任务 #{job.id}）", message, entity_type="scan_job", entity_id=job.id)
        raise ScannerError(message) from exc

    pid = getattr(proc, "pid", None)
    try:
        with session(lib) as con:
            con.execute(
                "UPDATE scan_jobs SET pid = ?, updated_at = ? WHERE id = ?",
                (int(pid) if pid is not None else None, now_iso(), job.id),
            )
    except Exception:  # noqa: BLE001
        logger.debug("回写扫描任务 PID 失败", exc_info=True)
    log_event(
        lib,
        "scan",
        f"已启动历史盘扫描（任务 #{job.id}）",
        f"范围：{'全量' if job.scope == 'full' else '增量'}；触发：{job.triggered_by}；PID：{pid}；日志：{log_path}",
        entity_type="scan_job",
        entity_id=job.id,
    )
    refreshed = get_job(lib, job.id)
    return refreshed or job


def run_scan_job(lib: Library, job_id: int) -> ScanJob:
    """worker 同步执行入口：把 queued 任务领为 running 并跑完三层漏斗。

    * 任务不存在：``NotFoundError``；
    * 任务已 cancelled：原样返回（取消与 worker 启动竞争时的正常路径）；
    * 任务 running / completed / failed：``ScannerError``（不重复执行）；
    * 任务执行期间的异常不会抛出，而是写入 ``status='failed'``、``error`` 并返回，
      最外层 finally 保证不会永久停留在 running。
    """
    job = get_job(lib, job_id)
    if job is None:
        raise NotFoundError(f"扫描任务 #{job_id} 不存在")
    if job.status == "cancelled":
        return job
    if job.status not in ("queued",):
        label = JOB_STATUS_LABELS.get(job.status, job.status)
        raise ScannerError(f"扫描任务 #{job_id} 当前状态为「{label}」，不能重复执行。")

    now = now_iso()
    with session(lib) as con:
        cur = con.execute(
            "UPDATE scan_jobs SET status = 'running', stage = ?, progress = 0, stats = ?, error = '', "
            "started_at = ?, updated_at = ?, pid = ? WHERE id = ? AND status = 'queued'",
            (_empty_stats_json(), STAGE_PREP, now, now, os.getpid(), int(job_id)),
        )
        claimed = cur.rowcount == 1
    if not claimed:
        current = get_job(lib, job_id)
        if current is None:
            raise NotFoundError(f"扫描任务 #{job_id} 不存在")
        if current.status == "cancelled":
            return current
        label = JOB_STATUS_LABELS.get(current.status, current.status)
        raise ScannerError(f"扫描任务 #{job_id} 当前状态为「{label}」，不能重复执行。")

    tracker = _JobTracker(lib, int(job_id))
    tracker.stats = _empty_stats()
    try:
        # 防止手工构造的并发任务 / 上次遗留的孤儿 running 任务阻塞或并发执行。
        _reap_stale_jobs(lib, exclude_job_id=int(job_id))
        with session(lib) as con:
            other = con.execute(
                "SELECT id FROM scan_jobs WHERE id <> ? AND status IN ('running', 'cancel_requested') "
                "ORDER BY id LIMIT 1",
                (int(job_id),),
            ).fetchone()
        if other is not None:
            message = f"检测到其他扫描任务 #{other['id']} 正在运行，本次不并发执行。"
            tracker.finish("failed", stage=STAGE_FAILED, error=message)
            log_event(lib, "warning", f"历史盘扫描未执行（任务 #{job_id}）", message, entity_type="scan_job", entity_id=job_id)
            return get_job(lib, job_id) or job

        log_event(
            lib,
            "scan",
            f"开始历史盘扫描（任务 #{job_id}）",
            f"范围：{'全量' if job.scope == 'full' else '增量'}；模式：{job.mode}；触发：{job.triggered_by}",
            entity_type="scan_job",
            entity_id=job_id,
        )
        return _execute_scan(lib, int(job_id), tracker, scope=job.scope)
    except Exception as exc:  # noqa: BLE001 - 任务内异常落库，不向 worker 抛
        error_msg = f"{type(exc).__name__}: {exc}"
        logger.exception("扫描任务 #%s 执行失败", job_id)
        try:
            tracker.stats["errors"] = int(tracker.stats.get("errors") or 0) + 1
            tracker.stats["fatal_error"] = error_msg[:600]
            samples = tracker.stats.setdefault("error_samples", [])
            if isinstance(samples, list) and len(samples) < _MAX_ERROR_SAMPLES:
                samples.append({"path": "", "error": error_msg[:400]})
        except Exception:  # noqa: BLE001
            pass
        try:
            tracker.finish("failed", stage=STAGE_FAILED, error=error_msg)
        except Exception:  # noqa: BLE001
            logger.exception("写入扫描失败终态时出错")
        try:
            log_event(
                lib,
                "warning",
                f"历史盘扫描失败（任务 #{job_id}）",
                error_msg + "\n" + traceback.format_exc(limit=4)[-700:],
                entity_type="scan_job",
                entity_id=job_id,
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            current = get_job(lib, job_id)
        except Exception:  # noqa: BLE001
            current = None
        return current or job
    finally:
        # 最后保险：任何未预期路径（含终态写入失败）都不能让任务永久 running。
        try:
            _force_not_running(lib, int(job_id))
        except Exception:  # noqa: BLE001
            logger.exception("扫描任务 #%s 的 finally 兜底收尾失败", job_id)


def _empty_stats_json() -> str:
    return json_dumps(_empty_stats())


def request_cancel(lib: Library, job_id: int) -> ScanJob:
    """请求取消任务：queued → cancelled；running → cancel_requested（worker 在边界收尾）。

    已处于终态的任务原样返回；不存在抛 NotFoundError。
    """
    job = get_job(lib, job_id)
    if job is None:
        raise NotFoundError(f"扫描任务 #{job_id} 不存在")
    now = now_iso()
    changed_to = ""
    with session(lib) as con:
        cur = con.execute(
            "UPDATE scan_jobs SET status = 'cancelled', stage = ?, finished_at = ?, updated_at = ? "
            "WHERE id = ? AND status = 'queued'",
            (STAGE_CANCELLED, now, now, int(job_id)),
        )
        if cur.rowcount:
            changed_to = "cancelled"
        else:
            cur = con.execute(
                "UPDATE scan_jobs SET status = 'cancel_requested', updated_at = ? "
                "WHERE id = ? AND status = 'running'",
                (now, int(job_id)),
            )
            if cur.rowcount:
                changed_to = "cancel_requested"
    refreshed = get_job(lib, job_id)
    assert refreshed is not None
    if changed_to == "cancelled":
        log_event(lib, "scan", f"已取消排队中的扫描任务 #{job_id}", "任务尚未开始执行。", entity_type="scan_job", entity_id=job_id)
    elif changed_to == "cancel_requested":
        log_event(lib, "scan", f"已请求取消扫描任务 #{job_id}", "worker 会在当前文件/候选处理边界停止并标记 cancelled。", entity_type="scan_job", entity_id=job_id)
    return refreshed


__all__ = [
    "MODE_MANUAL",
    "MODE_SCHEDULED",
    "SCOPE_INCREMENTAL",
    "SCOPE_FULL",
    "STAGE_QUEUED",
    "STAGE_PREP",
    "STAGE_ENUM",
    "STAGE_SCREEN",
    "STAGE_ANALYZE",
    "STAGE_FINAL",
    "STAGE_DONE",
    "STAGE_CANCELLED",
    "STAGE_FAILED",
    "create_scan_job",
    "start_scan_job",
    "run_scan_job",
    "get_job",
    "list_jobs",
    "count_running",
    "request_cancel",
    "scan_log_path",
    "job_to_dict",
]
