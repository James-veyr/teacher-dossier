"""本地收件箱：``00_待分类收件箱`` 的文件处理、watchdog 监听与轮询兜底。

职责：
* ``process_inbox_file``：仅处理收件箱目录内的文件；按“同路径 + 同 size + 同 mtime_ns”
  幂等跳过；调用 ``review.create_inbox_review`` 生成待复核项（source_type='inbox' 或 'wecom'）；
  写入 ``inbox_seen``、审计事件与 ``runtime_heartbeats(service='inbox')``；
* ``sweep_inbox``：同步扫描收件箱顶层文件并逐个处理（启动时 sweep / UI「立即扫描收件箱」）；
* ``InboxWatcher``：watchdog 监听新文件/修改/改名 + 启动时 sweep + 轮询兜底；
  文件需在 ``stability_seconds`` 内保持 size 与 mtime_ns 不变才处理（防抖/防半成品）；
* ``start_inbox_watcher`` / ``stop_inbox_watcher`` / ``is_inbox_watcher_running`` /
  ``get_inbox_watcher_info``：进程内单例（幂等）。

不移动、不修改收件箱原件：``review.create_inbox_review`` 只会复制到 ``_staging`` 再识别。
"""

from __future__ import annotations

import logging
import os
import stat as stat_module
import threading
import time
from pathlib import Path
from typing import Any, Callable

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from app.config import Library
from app.constants import SUPPORTED_EXTENSIONS
from app.db import session
from app.services import review as review_service
from app.services.events import log_event
from app.utils import (
    hash_file,
    normalize_path_key,
    now_iso,
)

logger = logging.getLogger(__name__)

_IGNORED_SUFFIXES = (".tmp", ".part", ".crdownload", ".download")
_ALLOWED_SOURCE_TYPES = ("inbox", "wecom")

# 进程内 watcher 单例
_watcher_lock = threading.RLock()
_watcher: "InboxWatcher | None" = None

# 同一路径的 process_inbox_file 串行锁（防止 watcher 与企微/手动同时处理同一文件）
_path_locks_guard = threading.Lock()
_path_locks: dict[str, threading.Lock] = {}


def _path_lock(path_key: str) -> threading.Lock:
    with _path_locks_guard:
        lock = _path_locks.get(path_key)
        if lock is None:
            lock = threading.Lock()
            _path_locks[path_key] = lock
        return lock


# --------------------------------------------------------------------------- #
# 路径/文件名工具
# --------------------------------------------------------------------------- #
def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path))).replace("\\", "/")


def _path_within(child_norm: str, root_norm: str) -> bool:
    if not child_norm or not root_norm:
        return False
    return child_norm == root_norm or child_norm.startswith(root_norm.rstrip("/") + "/")


def _inside_inbox(lib: Library, path: Path) -> bool:
    try:
        inbox_norm = _norm(lib.inbox_dir.resolve())
        path_norm = _norm(path.resolve())
    except OSError:
        return False
    return _path_within(path_norm, inbox_norm) and path_norm != inbox_norm


def _ignore_name(name: str) -> bool:
    """忽略隐藏文件、Office 临时文件与下载中的半成品。"""
    low = name.casefold()
    if name.startswith(".") or name.startswith("~$"):
        return True
    return any(low.endswith(suffix) for suffix in _IGNORED_SUFFIXES)


def _safe_source_type(source_type: Any) -> str:
    value = str(source_type or "inbox").strip().lower()
    return value if value in _ALLOWED_SOURCE_TYPES else "inbox"


# --------------------------------------------------------------------------- #
# inbox_seen / 心跳 / 审计
# --------------------------------------------------------------------------- #
def _write_inbox_seen(
    lib: Library,
    p: Path,
    *,
    file_md5: str,
    review_id: int | None,
    status: str,
    size: int,
    mtime_ns: int,
) -> None:
    now = now_iso()
    with session(lib) as con:
        con.execute(
            "INSERT INTO inbox_seen(path_key, path, file_md5, size, mtime_ns, review_id, status, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(path_key) DO UPDATE SET path=excluded.path, file_md5=excluded.file_md5, "
            "size=excluded.size, mtime_ns=excluded.mtime_ns, "
            "review_id=COALESCE(excluded.review_id, inbox_seen.review_id), "
            "status=excluded.status, updated_at=excluded.updated_at",
            (
                normalize_path_key(p),
                str(p),
                file_md5 or "",
                int(size),
                int(mtime_ns),
                int(review_id) if review_id is not None else None,
                str(status or "")[:60],
                now,
            ),
        )


def _standalone_heartbeat_detail(
    lib: Library, *, last_result: str = "", last_path: str = "", last_error: str = ""
) -> dict[str, Any]:
    return {
        "watch_dir": str(lib.inbox_dir),
        "poll_interval": None,
        "stability_seconds": None,
        "pending": 0,
        "processed": 0,
        "last_result": last_result,
        "last_path": last_path,
        "last_error": last_error,
        "watcher_running": False,
    }


def _refresh_inbox_heartbeat(
    lib: Library, *, last_result: str = "", last_path: str = "", last_error: str = ""
) -> None:
    """处理完一个文件后刷新 inbox 心跳（有 watcher 时同步其计数与阈值）。"""
    from app.services.runtime import write_heartbeat

    with _watcher_lock:
        w = _watcher
    if (
        w is not None
        and w.running
        and normalize_path_key(w.lib.root) == normalize_path_key(lib.root)
    ):
        w.note_result(last_result=last_result, last_path=last_path, last_error=last_error)
        w.publish_heartbeat("running")
        return
    detail = _standalone_heartbeat_detail(
        lib, last_result=last_result, last_path=last_path, last_error=last_error
    )
    # 没有 watcher 在跑时（例如独立进程里的企微服务直接调用），记为 idle，
    # 避免把 heartbeat.status 误当成监听线程在线。
    write_heartbeat(lib, "inbox", "idle", detail)


def _audit_inbox(
    lib: Library,
    p: Path,
    *,
    source_type: str,
    status: str,
    review_id: int | None,
    message: str,
    file_md5: str = "",
) -> None:
    prefix = "企业微信" if source_type == "wecom" else "收件箱"
    if status == "created":
        title = f"{prefix}收到新文件：{p.name}"
        detail = f"{message or '已进入人工复核台等待确认。'}"
        log_event(lib, source_type, title, detail, entity_type="review", entity_id=review_id or "")
    elif status == "quarantined":
        log_event(
            lib,
            "quarantine",
            f"{prefix}文件已隔离：{p.name}",
            message or "识别为非本人材料，已移入隔离区，未写入个人底库。",
            entity_type="review",
            entity_id=review_id or "",
        )
    elif status in ("duplicate_archived", "duplicate_pending"):
        log_event(
            lib,
            source_type,
            f"{prefix}重复文件已跳过：{p.name}",
            message or status,
            entity_type="review",
            entity_id=review_id or "",
        )
    elif status in ("skipped_unsupported", "error"):
        log_event(
            lib,
            "warning",
            f"{prefix}文件未处理：{p.name}",
            message or status,
            entity_type="inbox_seen",
            entity_id=normalize_path_key(p),
        )
    elif status == "skipped_outside":
        log_event(lib, "warning", f"已拒绝处理收件箱之外的路径：{p.name}", str(p), entity_type="inbox_seen", entity_id="")
    del file_md5


# --------------------------------------------------------------------------- #
# 单文件处理
# --------------------------------------------------------------------------- #
def _error_result(
    lib: Library,
    p: Path,
    message: str,
    *,
    source_type: str,
    status: str = "error",
    file_md5: str = "",
) -> dict[str, Any]:
    _refresh_inbox_heartbeat(lib, last_result=status, last_path=str(p), last_error=message)
    try:
        _audit_inbox(lib, p, source_type=source_type, status=status, review_id=None, message=message)
    except Exception:  # noqa: BLE001
        logger.debug("写收件箱审计失败", exc_info=True)
    return {
        "status": status,
        "path": str(p),
        "message": message,
        "review_id": None,
        "review": None,
        "file_md5": file_md5,
        "source_type": source_type,
    }


def process_inbox_file(
    lib: Library,
    path: str | Path,
    *,
    source_type: str = "inbox",
    source_ref: str = "",
    use_ai: bool | None = None,
    auto_quarantine: bool = True,
) -> dict[str, Any]:
    """处理收件箱内的一个文件（幂等）。

    * 收件箱之外的路径直接返回 ``status='skipped_outside'``，不读写数据库；
    * 同路径且 size+mtime_ns 未变 → 返回 ``skipped_unchanged``（带既有 review_id/status）；
    * 支持的格式调用 ``review.create_inbox_review``（source_type 仅接受 inbox/wecom）；
    * 永不因单文件问题抛异常：返回 ``status`` + ``message``，错误也写 inbox_seen/审计/心跳。
    """
    stype = _safe_source_type(source_type)
    try:
        p = Path(path).expanduser().resolve()
    except OSError:
        p = Path(path).absolute()
    base_result: dict[str, Any] = {
        "status": "error",
        "path": str(p),
        "message": "",
        "review_id": None,
        "review": None,
        "file_md5": "",
        "source_type": stype,
    }

    if not _inside_inbox(lib, p):
        return {
            **base_result,
            "status": "skipped_outside",
            "message": "仅处理 00_待分类收件箱 内的文件；已跳过收件箱之外的路径。",
        }
    if _ignore_name(p.name):
        return {**base_result, "status": "skipped_ignored", "message": "临时/隐藏文件已跳过。"}

    key = normalize_path_key(p)
    lock = _path_lock(key)
    with lock:
        try:
            st = p.stat()
        except OSError as exc:
            return _error_result(lib, p, f"无法读取文件信息：{exc}", source_type=stype)
        if not stat_module.S_ISREG(st.st_mode):
            return _error_result(lib, p, "路径不是常规文件，已跳过。", source_type=stype, status="skipped_unsupported")

        try:
            existing = review_service.inbox_seen_for(lib, p)
        except Exception as exc:  # noqa: BLE001
            return _error_result(lib, p, f"读取 inbox_seen 失败：{exc}", source_type=stype)

        if (
            existing is not None
            and int(existing.get("size") or 0) == int(st.st_size)
            and int(existing.get("mtime_ns") or 0) == int(st.st_mtime_ns)
            and str(existing.get("status") or "") != "error"
        ):
            # 说明：上次处理为 error 时允许在文件未变化的情况下重试（与扫描 error 记录可重试一致）；
            # 其它状态（created/archived/duplicate_*/skipped_*）同 size+mtime 一律幂等跳过。
            _refresh_inbox_heartbeat(lib, last_result="skipped_unchanged", last_path=str(p), last_error="")
            return {
                **base_result,
                "status": "skipped_unchanged",
                "message": "文件未变化，已处理过（同路径同 size+mtime 跳过）。",
                "review_id": existing.get("review_id"),
                "file_md5": existing.get("file_md5") or "",
                "existing_status": existing.get("status") or "",
                "existing": True,
            }

        ext = p.suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            message = f"收件箱暂不支持的格式：{ext or '(无扩展名)'}；支持 PDF/图片/DOCX/XLSX/TXT。"
            try:
                _write_inbox_seen(
                    lib, p, file_md5="", review_id=None, status="skipped_unsupported",
                    size=st.st_size, mtime_ns=st.st_mtime_ns,
                )
            except Exception:  # noqa: BLE001
                logger.debug("写 inbox_seen 失败", exc_info=True)
            return _error_result(lib, p, message, source_type=stype, status="skipped_unsupported")

        try:
            file_md5 = hash_file(p)
        except Exception as exc:  # noqa: BLE001
            return _error_result(lib, p, f"计算 MD5 失败：{exc}", source_type=stype)

        try:
            result = review_service.create_inbox_review(
                lib,
                p,
                source_type=stype,
                source_ref=str(source_ref or ""),
                use_ai=use_ai,
                auto_quarantine=bool(auto_quarantine),
            )
        except Exception as exc:  # noqa: BLE001
            message = f"收件箱识别失败：{type(exc).__name__}: {exc}"
            try:
                _write_inbox_seen(
                    lib, p, file_md5=file_md5, review_id=None, status="error",
                    size=st.st_size, mtime_ns=st.st_mtime_ns,
                )
            except Exception:  # noqa: BLE001
                logger.debug("写 inbox_seen 失败", exc_info=True)
            return _error_result(lib, p, message, source_type=stype, status="error", file_md5=file_md5)

        res_status = str(result.get("status") or "error")
        review = result.get("review")
        review_id = result.get("review_id")
        if review_id is None and review is not None:
            review_id = getattr(review, "id", None)
        if res_status not in ("created", "quarantined", "duplicate_archived", "duplicate_pending"):
            res_status = res_status or "error"
        message = str(result.get("message") or "")
        if not message:
            if res_status == "created":
                message = f"已进入人工复核台（待复核项 #{review_id}），请到电脑端确认归档。"
            elif res_status == "quarantined":
                message = "识别到非本人材料，已移入隔离区，未写入个人底库。"
            elif res_status == "duplicate_archived":
                message = "该文件已在材料底库中（MD5 重复），已跳过。"
            elif res_status == "duplicate_pending":
                message = f"该文件已在人工复核台等待确认（#{review_id}），无需重复提交。"

        # inbox_seen 用处理前捕获的 size/mtime 记录，保证幂等判断基于本次实际读取的版本。
        try:
            _write_inbox_seen(
                lib, p, file_md5=file_md5, review_id=review_id, status=res_status,
                size=st.st_size, mtime_ns=st.st_mtime_ns,
            )
        except Exception:  # noqa: BLE001
            logger.debug("写 inbox_seen 失败", exc_info=True)
            return _error_result(
                lib, p, f"写入 inbox_seen 失败（复核项可能已创建，请到复核台查看）：{exc}",
                source_type=stype, status="error", file_md5=file_md5,
            )

        _refresh_inbox_heartbeat(lib, last_result=res_status, last_path=str(p), last_error="")
        try:
            _audit_inbox(
                lib, p, source_type=stype, status=res_status, review_id=review_id,
                message=message, file_md5=file_md5,
            )
        except Exception:  # noqa: BLE001
            logger.debug("写收件箱审计失败", exc_info=True)

        out: dict[str, Any] = {
            **base_result,
            "status": res_status,
            "message": message,
            "review_id": review_id,
            "review": review,
            "file_md5": file_md5,
        }
        for extra_key in ("material_id", "title", "quarantine_path"):
            if extra_key in result:
                out[extra_key] = result[extra_key]
        return out


def sweep_inbox(lib: Library, *, source_type: str = "inbox") -> list[dict[str, Any]]:
    """同步扫描收件箱顶层文件并逐个处理（启动时 sweep / 手动触发）；永不抛异常。"""
    stype = _safe_source_type(source_type)
    inbox = lib.inbox_dir
    results: list[dict[str, Any]] = []
    try:
        inbox.mkdir(parents=True, exist_ok=True)
        entries = sorted(inbox.iterdir(), key=lambda p: p.name.casefold())
    except OSError as exc:
        logger.warning("读取收件箱目录失败：%s", exc)
        return results
    for p in entries:
        try:
            if not p.is_file() or _ignore_name(p.name):
                continue
        except OSError:
            continue
        try:
            result = process_inbox_file(lib, p, source_type=stype)
        except Exception as exc:  # noqa: BLE001 - 单文件异常不影响其它文件
            logger.exception("处理收件箱文件失败：%s", p)
            result = {
                "status": "error",
                "path": str(p),
                "message": f"处理收件箱文件失败：{type(exc).__name__}: {exc}",
                "review_id": None,
                "review": None,
                "file_md5": "",
                "source_type": stype,
            }
        results.append(result)
    return results


# --------------------------------------------------------------------------- #
# watchdog 监听
# --------------------------------------------------------------------------- #
class _InboxEventHandler(FileSystemEventHandler):
    def __init__(self, watcher: "InboxWatcher"):
        super().__init__()
        self._watcher = watcher

    def on_created(self, event: Any) -> None:  # noqa: D401
        self._watcher._on_fs_event(event)

    def on_modified(self, event: Any) -> None:
        self._watcher._on_fs_event(event)

    def on_moved(self, event: Any) -> None:
        self._watcher._on_fs_event(event)

    def on_closed(self, event: Any) -> None:
        self._watcher._on_fs_event(event)

    def on_deleted(self, event: Any) -> None:
        try:
            src = getattr(event, "src_path", "")
            if src:
                self._watcher._remove_pending(Path(str(src)))
        except Exception:  # noqa: BLE001
            pass


class InboxWatcher:
    """收件箱监听器：watchdog Observer + 管理线程（启动 sweep / 去抖 / 轮询兜底）。"""

    def __init__(
        self,
        lib: Library,
        *,
        poll_interval: float = 5.0,
        stability_seconds: float = 0.6,
        tick_interval: float = 0.15,
        heartbeat_interval: float = 5.0,
        use_observer: bool = True,
        processor: Callable[[Path], Any] | None = None,
    ):
        self.lib = lib
        self.poll_interval = max(0.05, float(poll_interval))
        self.stability_seconds = max(0.0, float(stability_seconds))
        self.tick_interval = max(0.03, min(1.0, float(tick_interval)))
        self.heartbeat_interval = max(0.5, float(heartbeat_interval))
        self.use_observer = bool(use_observer)
        self._processor = processor

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._observer: Any = None
        self._lock = threading.RLock()
        self._pending: dict[str, dict[str, Any]] = {}
        self._handled: dict[str, tuple[int, int]] = {}
        self._processing = False
        self._processed = 0
        self._last_result = ""
        self._last_path = ""
        self._last_error = ""
        self._started_at = ""
        self._pid: int | None = None

    # ---- 状态 ---------------------------------------------------------- #
    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive() and not self._stop_event.is_set())

    def _observer_alive(self) -> bool:
        obs = self._observer
        try:
            return bool(obs is not None and obs.is_alive())
        except Exception:  # noqa: BLE001
            return False

    def heartbeat_detail(self) -> dict[str, Any]:
        with self._lock:
            pending = len(self._pending)
        return {
            "watch_dir": str(self.lib.inbox_dir),
            "poll_interval": self.poll_interval,
            "stability_seconds": self.stability_seconds,
            "pending": pending,
            "processed": self._processed,
            "last_result": self._last_result,
            "last_path": self._last_path,
            "last_error": self._last_error,
            "watcher_running": self.running,
            "observer_running": self._observer_alive(),
        }

    def info(self) -> dict[str, Any]:
        detail = self.heartbeat_detail()
        return {
            "running": self.running,
            "lib_root": str(self.lib.root),
            "watch_dir": str(self.lib.inbox_dir),
            "pid": self._pid,
            "started_at": self._started_at or None,
            "poll_interval": self.poll_interval,
            "stability_seconds": self.stability_seconds,
            "pending": detail["pending"],
            "processed": self._processed,
            "last_result": self._last_result,
            "last_path": self._last_path,
            "last_error": self._last_error,
            "observer_running": detail["observer_running"],
        }

    def note_result(self, *, last_result: str = "", last_path: str = "", last_error: str = "") -> None:
        with self._lock:
            self._last_result = str(last_result or "")
            self._last_path = str(last_path or "")
            self._last_error = str(last_error or "")

    def publish_heartbeat(self, status: str = "running") -> None:
        from app.services.runtime import write_heartbeat

        detail = self.heartbeat_detail()
        write_heartbeat(self.lib, "inbox", status, detail)

    # ---- 事件与去抖 ----------------------------------------------------- #
    def _on_fs_event(self, event: Any) -> None:
        try:
            if getattr(event, "is_directory", False):
                return
            path_value = getattr(event, "dest_path", "") or getattr(event, "src_path", "")
            if path_value:
                self._enqueue(Path(str(path_value)), refresh=True)
        except Exception:  # noqa: BLE001 - 事件回调不能抛
            logger.debug("处理 watchdog 事件失败", exc_info=True)

    def _remove_pending(self, p: Path) -> None:
        try:
            key = normalize_path_key(p)
        except OSError:
            return
        with self._lock:
            self._pending.pop(key, None)

    def _enqueue(self, path_or_str: Path | str, *, refresh: bool) -> None:
        try:
            p = Path(path_or_str)
            if not _inside_inbox(self.lib, p) or _ignore_name(p.name):
                return
            st = p.stat()
            if not stat_module.S_ISREG(st.st_mode):
                return
        except OSError:
            return
        key = normalize_path_key(p)
        sig = (int(st.st_size), int(st.st_mtime_ns))
        now = time.monotonic()
        with self._lock:
            if self._handled.get(key) == sig:
                return
            entry = self._pending.get(key)
            if entry is None:
                self._pending[key] = {"path": p, "sig": sig, "changed_at": now}
            elif refresh:
                entry["path"] = p
                if entry["sig"] != sig:
                    entry["sig"] = sig
                entry["changed_at"] = now  # 每次新事件顺延防抖窗口

    def _sweep(self) -> None:
        """扫描收件箱顶层，发现未登记/变化文件则入待处理队列（只加不刷新防抖时间）。"""
        inbox = self.lib.inbox_dir
        try:
            inbox.mkdir(parents=True, exist_ok=True)
            entries = sorted(inbox.iterdir(), key=lambda p: p.name.casefold())
        except OSError as exc:
            self._last_error = f"读取收件箱目录失败：{exc}"
            return
        for p in entries:
            try:
                if not p.is_file() or _ignore_name(p.name):
                    continue
            except OSError:
                continue
            self._enqueue(p, refresh=False)

    def _take_ready(self) -> list[tuple[str, Path, tuple[int, int]]]:
        """取出已稳定的文件（size+mtime_ns 在防抖窗口内未变化）。"""
        ready: list[tuple[str, Path, tuple[int, int]]] = []
        now = time.monotonic()
        with self._lock:
            for key, entry in list(self._pending.items()):
                p: Path = entry["path"]
                try:
                    st = p.stat()
                except OSError:
                    self._pending.pop(key, None)
                    continue
                if not stat_module.S_ISREG(st.st_mode):
                    self._pending.pop(key, None)
                    continue
                sig = (int(st.st_size), int(st.st_mtime_ns))
                if sig != entry["sig"]:
                    entry["sig"] = sig
                    entry["changed_at"] = now
                    continue
                if self._handled.get(key) == sig:
                    self._pending.pop(key, None)
                    continue
                if (now - float(entry["changed_at"])) >= self.stability_seconds:
                    self._pending.pop(key, None)
                    ready.append((key, p, sig))
        return ready

    # ---- 处理 ----------------------------------------------------------- #
    def _process_path(self, p: Path) -> Any:
        if self._processor is not None:
            return self._processor(p)
        return process_inbox_file(self.lib, p, source_type="inbox")

    def _process_ready(self) -> None:
        for key, p, sig in self._take_ready():
            self._processing = True
            result: Any = None
            error = ""
            try:
                result = self._process_path(p)
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
                logger.exception("收件箱文件处理异常：%s", p)
            finally:
                with self._lock:
                    self._handled[key] = sig
                    self._processed += 1
                    if isinstance(result, dict):
                        self._last_result = str(result.get("status") or "")
                        self._last_path = str(result.get("path") or p)
                        if error or self._last_result == "error":
                            self._last_error = str(result.get("message") or error)
                        else:
                            self._last_error = ""
                    else:
                        self._last_result = "error" if error else "ok"
                        self._last_path = str(p)
                        self._last_error = error
                    self._processing = False
            try:
                # 若处理期间已收到 stop()，收尾心跳应为 stopped（避免停止后又被写回 running）。
                self.publish_heartbeat("stopped" if self._stop_event.is_set() else "running")
            except Exception:  # noqa: BLE001
                logger.debug("发布收件箱心跳失败", exc_info=True)

    def _run(self) -> None:
        last_sweep = 0.0
        last_hb = 0.0
        try:
            # 启动时先 sweep 一遍（文件可能是在应用未运行时投递的）
            self._sweep()
            last_sweep = time.monotonic()
            while not self._stop_event.is_set():
                now = time.monotonic()
                if (now - last_sweep) >= self.poll_interval:
                    last_sweep = now
                    self._sweep()
                self._process_ready()
                if self._stop_event.is_set():
                    break
                now = time.monotonic()
                if (now - last_hb) >= self.heartbeat_interval:
                    last_hb = now
                    self.publish_heartbeat("running")
                self._stop_event.wait(self.tick_interval)
        except Exception as exc:  # noqa: BLE001
            logger.exception("收件箱监听线程异常退出")
            self._last_error = f"监听线程异常：{type(exc).__name__}: {exc}"
            try:
                self.publish_heartbeat("error")
            except Exception:  # noqa: BLE001
                pass

    # ---- 生命周期 ------------------------------------------------------- #
    def start(self) -> "InboxWatcher":
        """启动监听（幂等）；先启动 watchdog，再启动管理线程执行启动 sweep。"""
        if self.running:
            return self
        inbox = self.lib.inbox_dir
        inbox.mkdir(parents=True, exist_ok=True)
        self._stop_event.clear()
        self._started_at = now_iso()
        self._pid = os.getpid()
        if self.use_observer:
            try:
                observer = Observer()
                observer.daemon = True
                observer.schedule(_InboxEventHandler(self), str(inbox), recursive=False)
                observer.start()
                self._observer = observer
            except Exception as exc:  # noqa: BLE001 - watchdog 失败时仍有轮询兜底
                logger.exception("watchdog 启动失败，改用轮询兜底")
                self._observer = None
                self._last_error = f"watchdog 启动失败（已启用轮询兜底）：{exc}"
        self._thread = threading.Thread(
            target=self._run, name=f"inbox-watcher-{self._pid}", daemon=True
        )
        self._thread.start()
        try:
            self.publish_heartbeat("running")
        except Exception:  # noqa: BLE001
            logger.debug("发布收件箱心跳失败", exc_info=True)
        return self

    def stop(self, timeout: float = 5.0) -> None:
        """停止管理线程与 watchdog，写 stopped 心跳；幂等。"""
        self._stop_event.set()
        observer = self._observer
        self._observer = None
        if observer is not None:
            try:
                observer.stop()
                observer.join(timeout=min(2.0, max(0.1, timeout)))
            except Exception:  # noqa: BLE001
                logger.debug("停止 watchdog observer 失败", exc_info=True)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=max(0.1, timeout))
            except Exception:  # noqa: BLE001
                logger.debug("等待收件箱监听线程退出失败", exc_info=True)
        self._thread = None
        try:
            from app.services.runtime import write_heartbeat

            detail = self.heartbeat_detail()
            detail["watcher_running"] = False
            write_heartbeat(self.lib, "inbox", "stopped", detail)
        except Exception:  # noqa: BLE001
            logger.debug("写收件箱 stopped 心跳失败", exc_info=True)

    def wait_until_idle(self, timeout: float = 10.0) -> bool:
        """等待当前待处理队列清空且不在处理中（测试/诊断用）。"""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            with self._lock:
                idle = not self._pending and not self._processing
            if idle:
                return True
            time.sleep(0.05)
        return False


# --------------------------------------------------------------------------- #
# 模块级 watcher 单例 API
# --------------------------------------------------------------------------- #
def start_inbox_watcher(lib: Library, **kwargs: Any) -> InboxWatcher:
    """启动（或复用）收件箱监听器；同一材料库重复调用幂等。"""
    global _watcher
    with _watcher_lock:
        existing = _watcher
        if existing is not None and existing.running:
            if normalize_path_key(existing.lib.root) == normalize_path_key(lib.root):
                return existing
            _watcher = None
            try:
                existing.stop()
            except Exception:  # noqa: BLE001
                logger.debug("停止旧收件箱监听器失败", exc_info=True)
        watcher = InboxWatcher(lib, **kwargs)
        watcher.start()
        _watcher = watcher
        return watcher


def stop_inbox_watcher() -> None:
    """停止当前进程的收件箱监听器（幂等，供关闭/测试清理）。"""
    global _watcher
    with _watcher_lock:
        watcher = _watcher
        _watcher = None
    if watcher is not None:
        try:
            watcher.stop()
        except Exception:  # noqa: BLE001
            logger.exception("停止收件箱监听器失败")


def get_inbox_watcher() -> InboxWatcher | None:
    with _watcher_lock:
        return _watcher


def is_inbox_watcher_running(lib: Library | None = None) -> bool:
    with _watcher_lock:
        watcher = _watcher
    if watcher is None or not watcher.running:
        return False
    if lib is not None and normalize_path_key(watcher.lib.root) != normalize_path_key(lib.root):
        return False
    return True


def get_inbox_watcher_info(lib: Library | None = None) -> dict[str, Any]:
    """返回 watcher 运行信息；未运行/不同材料库时也返回结构完整的 dict（running=False）。"""
    with _watcher_lock:
        watcher = _watcher
    if watcher is not None and watcher.running:
        if lib is None or normalize_path_key(watcher.lib.root) == normalize_path_key(lib.root):
            return watcher.info()
    return {
        "running": False,
        "lib_root": str(lib.root) if lib is not None else (str(watcher.lib.root) if watcher else ""),
        "watch_dir": str(lib.inbox_dir) if lib is not None else "",
        "pid": None,
        "started_at": None,
        "poll_interval": None,
        "stability_seconds": None,
        "pending": 0,
        "processed": 0,
        "last_result": "",
        "last_path": "",
        "last_error": "",
        "observer_running": False,
    }


# 兼容简写：`inbox.start(lib)` / `inbox.stop()`（与 InboxWatcher.start/stop 对应）。
start = start_inbox_watcher
stop = stop_inbox_watcher


__all__ = [
    "process_inbox_file",
    "sweep_inbox",
    "InboxWatcher",
    "start_inbox_watcher",
    "stop_inbox_watcher",
    "start",
    "stop",
    "is_inbox_watcher_running",
    "get_inbox_watcher",
    "get_inbox_watcher_info",
]
