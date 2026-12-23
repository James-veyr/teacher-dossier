"""后台运行时编排：心跳记录、定时调度与收件箱监听的幂等启停。

设计约定：
* ``runtime_heartbeats`` 表的 ``service`` 取值固定为 ``scheduler`` / ``inbox`` / ``wecom``；
* ``detail`` 存 JSON 文本，读取时额外给出解析后的 ``detail_data``；
* ``MATERIAL_HUB_DISABLE_RUNTIME=1`` 时 ``ensure_runtime`` 不启动任何后台组件（测试/AppTest 用）；
* 本模块不启动企业微信 HTTP 服务，它由 ``app.services.wecom_server`` 独立进程运行，
  仅通过心跳在 ``get_runtime_status`` 中展示其在线状态。
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime
from typing import Any

from app.config import Library
from app.db import session
from app.utils import json_dumps, json_loads, normalize_path_key, now_dt, now_iso

logger = logging.getLogger(__name__)

RUNTIME_DISABLE_ENV = "MATERIAL_HUB_DISABLE_RUNTIME"
HEARTBEAT_STALE_SECONDS = 120
HEARTBEAT_SERVICES = ("scheduler", "inbox", "wecom")

_TRUTHY = {"1", "true", "yes", "on"}

_runtime_lock = threading.RLock()
_active_root: str | None = None
_started_at: str | None = None
_last_start_errors: list[str] = []


# --------------------------------------------------------------------------- #
# 心跳
# --------------------------------------------------------------------------- #
def runtime_disabled() -> bool:
    """环境变量是否显式关闭后台运行时（测试/AppTest 使用）。"""
    return os.environ.get(RUNTIME_DISABLE_ENV, "").strip().lower() in _TRUTHY


def write_heartbeat(
    lib: Library,
    service: str,
    status: str,
    detail: Any = None,
    *,
    pid: int | None = None,
) -> bool:
    """写入/刷新一个服务心跳；失败不抛异常（心跳不能影响主流程）。"""
    if isinstance(detail, str):
        detail_text = detail
    elif detail is None:
        detail_text = json_dumps({})
    else:
        detail_text = json_dumps(detail)
    try:
        with session(lib) as con:
            con.execute(
                "INSERT INTO runtime_heartbeats(service, status, detail, pid, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(service) DO UPDATE SET status=excluded.status, detail=excluded.detail, "
                "pid=excluded.pid, updated_at=excluded.updated_at",
                (
                    str(service)[:40],
                    str(status)[:40],
                    detail_text[:4000],
                    int(pid) if pid is not None else os.getpid(),
                    now_iso(),
                ),
            )
        return True
    except Exception:  # noqa: BLE001 - 心跳必须 best effort
        logger.debug("写运行时心跳失败：%s", service, exc_info=True)
        return False


def _heartbeat_dict(row: Any) -> dict[str, Any]:
    data = dict(row)
    detail = data.get("detail") or ""
    parsed = json_loads(detail, None)
    data["detail_data"] = parsed if parsed is not None else detail
    return data


def get_heartbeat(lib: Library, service: str) -> dict[str, Any] | None:
    with session(lib) as con:
        row = con.execute(
            "SELECT service, status, detail, pid, updated_at FROM runtime_heartbeats WHERE service = ?",
            (str(service),),
        ).fetchone()
    return _heartbeat_dict(row) if row else None


def read_heartbeats(lib: Library) -> dict[str, dict[str, Any]]:
    """读取全部服务心跳，返回 ``{service: row}``。"""
    with session(lib) as con:
        rows = con.execute(
            "SELECT service, status, detail, pid, updated_at FROM runtime_heartbeats"
        ).fetchall()
    return {str(r["service"]): _heartbeat_dict(r) for r in rows}


def heartbeat_age_seconds(row: dict[str, Any] | None, *, now: datetime | None = None) -> float | None:
    """心跳距今秒数；无法解析时返回 None。"""
    if not row:
        return None
    value = str(row.get("updated_at") or "")
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=now_dt().tzinfo)
    return max(0.0, ((now or now_dt()) - dt).total_seconds())


def heartbeat_is_fresh(row: dict[str, Any] | None, *, max_age: float = HEARTBEAT_STALE_SECONDS) -> bool:
    age = heartbeat_age_seconds(row)
    return age is not None and age <= max_age


# --------------------------------------------------------------------------- #
# 运行时启停
# --------------------------------------------------------------------------- #
def _shutdown_locked() -> None:
    global _active_root, _started_at, _last_start_errors
    try:
        from app.services import scheduler as scheduler_service

        scheduler_service.stop_scheduler()
    except Exception:  # noqa: BLE001
        logger.exception("停止定时调度器失败")
    try:
        from app.services import inbox as inbox_service

        inbox_service.stop_inbox_watcher()
    except Exception:  # noqa: BLE001
        logger.exception("停止收件箱监听失败")
    _active_root = None
    _started_at = None
    _last_start_errors = []


def ensure_runtime(lib: Library) -> dict[str, Any]:
    """幂等启动 scheduler + inbox watcher，返回运行时状态。

    * 同一材料库重复调用不会重复创建调度器/监听线程；
    * 切换材料库时先停止旧库的后台组件再启动新库；
    * ``MATERIAL_HUB_DISABLE_RUNTIME=1`` 时直接返回（不启动任何东西）；
    * 单个组件启动失败不影响另一个组件，错误写入心跳与状态中的 ``errors``。
    """
    if runtime_disabled():
        return get_runtime_status(lib)

    global _active_root, _started_at, _last_start_errors
    from app.utils import normalize_path_key as _npk

    root = _npk(lib.root)
    with _runtime_lock:
        if _active_root is not None and _active_root != root:
            _shutdown_locked()
        errors: list[str] = []
        if _active_root != root:
            _active_root = root
            _started_at = now_iso()

        # 1) APScheduler 定时调度器
        try:
            from app.services import scheduler as scheduler_service

            scheduler_service.start_scheduler(lib)
        except Exception as exc:  # noqa: BLE001
            message = f"scheduler: {type(exc).__name__}: {exc}"
            errors.append(message)
            logger.exception("启动定时调度器失败")
            write_heartbeat(lib, "scheduler", "error", {"error": str(exc)})

        # 2) 收件箱 watcher（受 watcher.enabled 开关控制）
        try:
            from app.services import inbox as inbox_service
            from app.services.settings import get_watcher_settings

            watcher_enabled = bool(get_watcher_settings(lib).get("enabled", True))
            if watcher_enabled:
                inbox_service.start_inbox_watcher(lib)
            else:
                if inbox_service.is_inbox_watcher_running(lib):
                    inbox_service.stop_inbox_watcher()
                write_heartbeat(lib, "inbox", "disabled", {"reason": "watcher.enabled=false"})
        except Exception as exc:  # noqa: BLE001
            message = f"inbox: {type(exc).__name__}: {exc}"
            errors.append(message)
            logger.exception("启动收件箱监听失败")
            write_heartbeat(lib, "inbox", "error", {"error": str(exc)})

        _last_start_errors = errors
    return get_runtime_status(lib)


def shutdown_runtime(*, lib: Library | None = None) -> None:
    """停止本进程启动的 scheduler 与 inbox watcher（幂等）。"""
    del lib  # 当前进程只维护一套运行时；保留参数便于将来多库扩展
    with _runtime_lock:
        _shutdown_locked()


def is_runtime_started(lib: Library | None = None) -> bool:
    if runtime_disabled() or _active_root is None:
        return False
    if lib is None:
        return True
    return _active_root == normalize_path_key(lib.root)


def get_runtime_status(lib: Library) -> dict[str, Any]:
    """汇总运行时状态：组件是否存活 + 数据库心跳 + 定时配置 + 企微配置概况。"""
    from app.utils import normalize_path_key as _npk

    root = _npk(lib.root)
    disabled = runtime_disabled()

    try:
        heartbeats = read_heartbeats(lib)
    except Exception:  # noqa: BLE001 - 数据库未初始化时状态查询不应抛异常
        heartbeats = {}

    # 调度信息（即使 APscheduler 未启动也能展示配置与下次运行时间）
    schedule_info: dict[str, Any] = {
        "enabled": False,
        "cron": "",
        "scope": "incremental",
        "valid": False,
        "error": "",
        "next_run": None,
        "timezone": "Asia/Shanghai",
    }
    try:
        from app.services import scheduler as scheduler_service

        schedule_info = scheduler_service.get_schedule_info(lib)
    except Exception as exc:  # noqa: BLE001
        schedule_info["error"] = f"读取定时配置失败：{exc}"

    sched_running = False
    try:
        from app.services import scheduler as scheduler_service

        sched_running = scheduler_service.is_scheduler_running(lib)
    except Exception:  # noqa: BLE001
        sched_running = False

    # 收件箱 watcher
    inbox_running = False
    inbox_info: dict[str, Any] = {}
    try:
        from app.services import inbox as inbox_service

        inbox_info = inbox_service.get_inbox_watcher_info(lib) or {}
        inbox_running = bool(inbox_info.get("running"))
    except Exception:  # noqa: BLE001
        inbox_info = {}

    watcher_enabled = True
    try:
        from app.services.settings import get_watcher_settings

        watcher_enabled = bool(get_watcher_settings(lib).get("enabled", True))
    except Exception:  # noqa: BLE001
        watcher_enabled = True

    # 企业微信配置（回调服务独立进程，仅展示心跳与配置是否齐全）
    wecom_configured = False
    wecom_notify_ready = False
    try:
        from app.services.settings import get_wecom_config

        wecom_cfg = get_wecom_config(lib)
        wecom_configured = bool(
            str(wecom_cfg.get("corp_id") or "").strip()
            and str(wecom_cfg.get("token") or "").strip()
            and str(wecom_cfg.get("encoding_aes_key") or "").strip()
        )
        wecom_notify_ready = bool(
            wecom_configured
            and str(wecom_cfg.get("corp_secret") or "").strip()
            and str(wecom_cfg.get("agent_id") or "").strip()
        )
    except Exception:  # noqa: BLE001
        pass

    wecom_hb = heartbeats.get("wecom")
    wecom_online = bool(
        wecom_hb
        and str(wecom_hb.get("status") or "") == "running"
        and heartbeat_is_fresh(wecom_hb)
    )

    started = (not disabled) and _active_root == root
    started_at = _started_at if started else None

    scheduler_block: dict[str, Any] = dict(schedule_info)
    scheduler_block.update(
        {
            "running": bool(sched_running),
            "heartbeat": heartbeats.get("scheduler"),
            "online": bool(sched_running),
        }
    )
    inbox_block: dict[str, Any] = {
        "running": bool(inbox_running),
        "enabled": watcher_enabled,
        "watch_dir": str(lib.inbox_dir),
        "pid": inbox_info.get("pid"),
        "started_at": inbox_info.get("started_at"),
        "heartbeat": heartbeats.get("inbox"),
    }
    wecom_block: dict[str, Any] = {
        "configured": wecom_configured,
        "notify_ready": wecom_notify_ready,
        "running": wecom_online,
        "heartbeat": wecom_hb,
    }

    return {
        "time": now_iso(),
        "enabled": not disabled,
        "disabled_by_env": disabled,
        "started": started,
        "started_at": started_at,
        "library_root": str(lib.root),
        "scheduler": scheduler_block,
        "inbox": inbox_block,
        "wecom": wecom_block,
        "heartbeats": heartbeats,
        "errors": list(_last_start_errors),
        "stale_after_seconds": HEARTBEAT_STALE_SECONDS,
    }
