"""历史盘漏斗的定时调度（APScheduler BackgroundScheduler）。

* 读取 ``funnel`` 配置的 ``schedule_enabled`` / ``schedule_cron`` / ``schedule_scope``；
* 标准 5 段 crontab 语义（**周日=0/7**，周一=1 … 周六=6），时区固定 ``Asia/Shanghai``；
* ``CronTrigger`` 使用 Asia/Shanghai 时区；到点后若没有活动扫描任务，则创建
  ``mode='scheduled'``、``triggered_by='scheduler'`` 的 job 并**同步执行**（在调度线程内跑
  ``run_scan_job``，不额外拉起子进程）；有活动任务则跳过并写审计/心跳；
* 调度器一旦启动会每 20 秒同步一次配置（UI 保存后也可调用 ``refresh_scheduler(lib)`` 立即生效）；
* 每次同步、触发、结束都写 ``runtime_heartbeats(service='scheduler')``。

说明：APScheduler 的 ``CronTrigger`` 默认把数字 ``0`` 当作周一，与标准 crontab（0=周日）
不一致，因此本模块先把星期字段按标准 cron 语义求值，再转换成 APScheduler 的星期集合。
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import Library
from app.constants import TIMEZONE_NAME
from app.errors import ScannerError, ValidationError
from app.services.events import log_event
from app.services.settings import get_funnel_settings
from app.utils import TZ, normalize_path_key, now_dt, now_iso

logger = logging.getLogger(__name__)

SCAN_JOB_ID = "funnel_scan"
SYNC_JOB_ID = "funnel_schedule_sync"
SYNC_INTERVAL_SECONDS = 20
MISFIRE_GRACE_SECONDS = 3600

_lock = threading.RLock()
_state: dict[str, Any] = {
    "scheduler": None,
    "lib": None,
    "root": None,
    "applied_sig": None,
    "last_scan": {"last_result": "", "last_job_id": None, "last_triggered_at": ""},
}

_STD_WEEKDAY_NAMES: dict[str, int] = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
    # 常见全称一并接受
    "sunday": 0,
    "monday": 1,
    "tuesday": 2,
    "wednesday": 3,
    "thursday": 4,
    "friday": 5,
    "saturday": 6,
}


# --------------------------------------------------------------------------- #
# Cron 解析（标准 5 段；周日=0/7）
# --------------------------------------------------------------------------- #
def _split_cron(expr: Any) -> list[str]:
    text = str(expr if expr is not None else "").strip()
    if not text:
        raise ValidationError("Cron 表达式不能为空，应为 5 段：分 时 日 月 周（如 0 22 * * 0）")
    fields = text.split()
    if len(fields) != 5:
        raise ValidationError(
            f"Cron 表达式需为 5 段（分 时 日 月 周），例如：0 22 * * 0；当前为 {len(fields)} 段"
        )
    return fields


def _parse_std_weekday(token: str) -> int:
    """把标准 cron 星期值转成 0=周日 … 6=周六。"""
    raw = str(token or "").strip().lower()
    if raw in _STD_WEEKDAY_NAMES:
        return _STD_WEEKDAY_NAMES[raw]
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValidationError(f"Cron 星期字段无法识别：{token!r}（可用 0-7 / sun-sat）") from exc
    if value < 0 or value > 7:
        raise ValidationError(f"Cron 星期取值应在 0-7 之间：{token!r}")
    return 0 if value == 7 else value


def _standard_dow_allowed(field: str) -> set[int]:
    """按标准 crontab 语义展开星期字段，返回 {0..6}（0=周日）。"""
    allowed: set[int] = set()
    for token in str(field or "").split(","):
        token = token.strip()
        if not token:
            raise ValidationError(f"Cron 星期字段格式不正确：{field!r}")
        base = token
        step = 1
        if "/" in token:
            base, step_text = token.split("/", 1)
            base = base.strip()
            try:
                step = int(step_text.strip())
            except ValueError as exc:
                raise ValidationError(f"Cron 步长必须为正整数：{token!r}") from exc
            if step <= 0:
                raise ValidationError(f"Cron 步长必须为正整数：{token!r}")
        if base == "*":
            start, end = 0, 6
        elif "-" in base:
            left, right = base.split("-", 1)
            start = _parse_std_weekday(left)
            end = _parse_std_weekday(right)
        else:
            start = _parse_std_weekday(base)
            # 标准 cron 中 "1/2" 表示从周一起每隔 2 天（周一、周三、周五、周日）
            end = 6 if step > 1 else start
        count = (end - start) % 7 + 1
        for offset in range(0, count, step):
            allowed.add((start + offset) % 7)
    if not allowed:
        raise ValidationError(f"Cron 星期字段没有有效取值：{field!r}")
    return allowed


def _apscheduler_dow(field: str) -> str:
    """标准星期字段 → APScheduler 的 day_of_week 表达式（APScheduler 中 0=周一、6=周日）。"""
    allowed = _standard_dow_allowed(field)
    if allowed == set(range(7)):
        return "*"
    # 标准 0(日)→APS 6；标准 1(一)→APS 0；…；标准 6(六)→APS 5
    aps_days = sorted((day + 6) % 7 for day in allowed)
    return ",".join(str(d) for d in aps_days)


def _build_trigger(expr: Any) -> CronTrigger:
    fields = _split_cron(expr)
    dow = _apscheduler_dow(fields[4])
    try:
        return CronTrigger(
            minute=fields[0],
            hour=fields[1],
            day=fields[2],
            month=fields[3],
            day_of_week=dow,
            timezone=TZ,
        )
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001 - APScheduler 抛 ValueError 等
        raise ValidationError(f"Cron 表达式无效：{exc}") from exc


def validate_cron(expr: str) -> str:
    """校验 5 段标准 crontab 表达式；合法返回规范化表达式，非法抛 ``ValidationError``。"""
    fields = _split_cron(expr)
    _build_trigger(" ".join(fields))  # 其余字段交给 CronTrigger 严格校验
    return " ".join(fields)


def is_valid_cron(expr: str) -> bool:
    try:
        validate_cron(expr)
        return True
    except ValidationError:
        return False


def next_run(expr: str, *, now: datetime | None = None) -> datetime | None:
    """计算下一次触发时间（Asia/Shanghai 的 aware datetime）；表达式非法返回 None。"""
    try:
        trigger = _build_trigger(expr)
    except ValidationError:
        return None
    base = now if now is not None else now_dt()
    if base.tzinfo is None:
        base = base.replace(tzinfo=TZ)
    else:
        base = base.astimezone(TZ)
    try:
        fire = trigger.get_next_fire_time(None, base)
    except Exception:  # noqa: BLE001
        return None
    if fire is None:
        return None
    return fire.astimezone(TZ)


def get_schedule_info(lib: Library, *, now: datetime | None = None) -> dict[str, Any]:
    """读取 funnel 配置并给出调度信息（不要求调度器已启动）。"""
    funnel = get_funnel_settings(lib)
    enabled = bool(funnel.get("schedule_enabled"))
    cron_raw = str(funnel.get("schedule_cron") or "0 22 * * 0").strip()
    scope = "full" if funnel.get("schedule_scope") == "full" else "incremental"
    valid = True
    error = ""
    normalized = cron_raw
    nxt: datetime | None = None
    try:
        normalized = validate_cron(cron_raw)
        nxt = next_run(normalized, now=now)
    except ValidationError as exc:
        valid = False
        error = str(exc)
    return {
        "enabled": enabled,
        "cron": normalized,
        "scope": scope,
        "valid": valid,
        "error": error,
        "next_run": nxt.isoformat() if nxt else None,
        "timezone": TIMEZONE_NAME,
    }


# --------------------------------------------------------------------------- #
# 心跳辅助
# --------------------------------------------------------------------------- #
def _heartbeat_status(info: dict[str, Any]) -> tuple[str, str]:
    if info.get("enabled") and not info.get("valid"):
        return "error", str(info.get("error") or "Cron 表达式无效")
    if info.get("enabled"):
        return "running", ""
    return "disabled", ""


def _heartbeat_detail(lib: Library, info: dict[str, Any]) -> dict[str, Any]:
    next_run_value = info.get("next_run")
    try:
        sched = _state.get("scheduler")
        if sched is not None and sched.running:
            job = sched.get_job(SCAN_JOB_ID)
            if job is not None and getattr(job, "next_run_time", None) is not None:
                next_run_value = job.next_run_time.isoformat()
    except Exception:  # noqa: BLE001
        pass
    last_scan = dict(_state.get("last_scan") or {})
    detail = {
        "scheduler_alive": bool(_state.get("scheduler") is not None and _state["scheduler"].running),
        "enabled": bool(info.get("enabled")),
        "cron": info.get("cron") or "",
        "scope": info.get("scope") or "incremental",
        "valid": bool(info.get("valid")),
        "error": info.get("error") or "",
        "next_run": next_run_value,
        "timezone": TIMEZONE_NAME,
        "job_id": SCAN_JOB_ID,
    }
    detail.update(last_scan)
    return detail


def _write_scheduler_heartbeat(lib: Library, info: dict[str, Any] | None = None) -> None:
    from app.services.runtime import write_heartbeat

    if info is None:
        try:
            info = get_schedule_info(lib)
        except Exception:  # noqa: BLE001
            info = {
                "enabled": False,
                "cron": "",
                "scope": "incremental",
                "valid": False,
                "error": "读取定时配置失败",
                "next_run": None,
            }
    status, error = _heartbeat_status(info)
    detail = _heartbeat_detail(lib, info)
    if error:
        detail["error"] = error
    write_heartbeat(lib, "scheduler", status, detail)


# --------------------------------------------------------------------------- #
# 调度器生命周期
# --------------------------------------------------------------------------- #
def _schedule_job(lib: Library, info: dict[str, Any]) -> None:
    """按 info 增删/更新 APScheduler 里的定时扫描任务（调用方需持锁且调度器已启动）。"""
    sched: BackgroundScheduler | None = _state.get("scheduler")
    if sched is None or not sched.running:
        return
    sig = (bool(info.get("enabled")), info.get("cron"), info.get("scope"), bool(info.get("valid")))
    if sig == _state.get("applied_sig"):
        return
    previous = _state.get("applied_sig")
    _state["applied_sig"] = sig
    enabled = bool(info.get("enabled"))
    valid = bool(info.get("valid"))
    if enabled and valid:
        trigger = _build_trigger(info["cron"])
        sched.add_job(
            _run_scheduled_scan_job,
            trigger=trigger,
            args=[lib],
            id=SCAN_JOB_ID,
            name="历史盘定时扫描",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=MISFIRE_GRACE_SECONDS,
        )
        if previous is not None and previous != sig:
            log_event(
                lib,
                "scan",
                "定时扫描配置已更新",
                f"Cron：{info['cron']}；范围：{'全量' if info['scope'] == 'full' else '增量'}；"
                f"下次运行：{info.get('next_run') or '—'}（{TIMEZONE_NAME}）",
                entity_type="scheduler",
                entity_id=SCAN_JOB_ID,
            )
    else:
        try:
            if sched.get_job(SCAN_JOB_ID) is not None:
                sched.remove_job(SCAN_JOB_ID)
        except Exception:  # noqa: BLE001
            logger.debug("移除定时扫描任务失败", exc_info=True)
        if enabled and not valid:
            if previous is None or previous != sig:
                log_event(
                    lib,
                    "warning",
                    "定时扫描配置无效，未启用",
                    str(info.get("error") or ""),
                    entity_type="scheduler",
                    entity_id=SCAN_JOB_ID,
                )
        elif previous is not None and previous != sig and previous[0]:
            log_event(lib, "scan", "定时扫描已关闭", "funnel.schedule_enabled=false", entity_type="scheduler")


def _sync_schedule(lib: Library, *, force: bool = False) -> dict[str, Any]:
    """"同步配置 → 必要时重挂 job → 刷新心跳"；调用方需持锁。"""
    info = get_schedule_info(lib)
    if force:
        _state["applied_sig"] = None
    _schedule_job(lib, info)
    _write_scheduler_heartbeat(lib, info)
    return info


def _sync_tick(lib: Library) -> None:
    """APScheduler 周期任务：每 20 秒重新读取 funnel 配置并刷新心跳。"""
    try:
        with _lock:
            sched = _state.get("scheduler")
            if sched is None or not sched.running:
                return
            if _state.get("lib") is not None and normalize_path_key(_state["lib"].root) != normalize_path_key(lib.root):
                return
            _sync_schedule(lib)
    except Exception as exc:  # noqa: BLE001
        logger.exception("同步定时扫描配置失败")
        try:
            from app.services.runtime import write_heartbeat

            write_heartbeat(lib, "scheduler", "error", {"error": f"同步定时配置失败：{type(exc).__name__}: {exc}"})
        except Exception:  # noqa: BLE001
            pass


def start_scheduler(lib: Library) -> BackgroundScheduler:
    """启动（或复用）当前进程的 BackgroundScheduler，并应用 funnel 定时配置。幂等。"""
    with _lock:
        sched: BackgroundScheduler | None = _state.get("scheduler")
        root = normalize_path_key(lib.root)
        if sched is not None and sched.running:
            if _state.get("root") == root:
                # 幂等复用：仅当配置签名变化时才重挂 job（避免 Streamlit 每次 rerun 都重置下次运行时间）。
                _sync_schedule(lib)
                return sched
            # 切换了材料库：先停旧库调度器
            _stop_locked()

        new_sched = BackgroundScheduler(
            timezone=TZ,
            daemon=True,
            job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": MISFIRE_GRACE_SECONDS},
        )
        new_sched.start()
        _state["scheduler"] = new_sched
        _state["lib"] = lib
        _state["root"] = root
        _state["applied_sig"] = None
        _state["last_scan"] = {"last_result": "", "last_job_id": None, "last_triggered_at": ""}
        new_sched.add_job(
            _sync_tick,
            trigger="interval",
            seconds=SYNC_INTERVAL_SECONDS,
            args=[lib],
            id=SYNC_JOB_ID,
            name="漏斗调度配置同步",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=SYNC_INTERVAL_SECONDS,
            next_run_time=now_dt() + timedelta(seconds=SYNC_INTERVAL_SECONDS),
        )
        try:
            _sync_schedule(lib, force=True)
        except Exception as exc:  # noqa: BLE001
            logger.exception("初始化定时调度配置失败")
            try:
                from app.services.runtime import write_heartbeat

                write_heartbeat(lib, "scheduler", "error", {"error": f"初始化定时配置失败：{exc}"})
            except Exception:  # noqa: BLE001
                pass
        return new_sched


def refresh_scheduler(lib: Library) -> dict[str, Any]:
    """配置保存后立即重新应用（未启动调度器时安全 no-op，返回当前 schedule info）。"""
    with _lock:
        sched = _state.get("scheduler")
        if (
            sched is None
            or not sched.running
            or _state.get("root") != normalize_path_key(lib.root)
        ):
            return get_schedule_info(lib)
        try:
            return _sync_schedule(lib, force=True)
        except Exception as exc:  # noqa: BLE001
            logger.exception("刷新定时调度配置失败")
            try:
                from app.services.runtime import write_heartbeat

                write_heartbeat(lib, "scheduler", "error", {"error": f"刷新定时配置失败：{exc}"})
            except Exception:  # noqa: BLE001
                pass
            return get_schedule_info(lib)


def _stop_locked() -> None:
    sched: BackgroundScheduler | None = _state.get("scheduler")
    lib: Library | None = _state.get("lib")
    last_scan = dict(_state.get("last_scan") or {})
    _state["scheduler"] = None
    _state["lib"] = None
    _state["root"] = None
    _state["applied_sig"] = None
    _state["last_scan"] = {"last_result": "", "last_job_id": None, "last_triggered_at": ""}
    if sched is not None:
        try:
            sched.shutdown(wait=False)
        except Exception:  # noqa: BLE001 - SchedulerNotRunning 等
            logger.debug("关闭调度器时出现非致命异常", exc_info=True)
    if lib is not None:
        try:
            from app.services.runtime import write_heartbeat

            detail = {"scheduler_alive": False, "enabled": False, "cron": "", "scope": "incremental", "valid": False, "error": ""}
            detail.update(last_scan)
            write_heartbeat(lib, "scheduler", "stopped", detail)
        except Exception:  # noqa: BLE001
            pass


def stop_scheduler() -> None:
    """停止当前进程的调度器并写 stopped 心跳（幂等；仅用于关闭/测试清理）。"""
    with _lock:
        _stop_locked()


def is_scheduler_running(lib: Library | None = None) -> bool:
    with _lock:
        sched: BackgroundScheduler | None = _state.get("scheduler")
        if sched is None or not sched.running:
            return False
        if lib is None:
            return True
        return _state.get("root") == normalize_path_key(lib.root)


def get_scheduler(lib: Library | None = None) -> BackgroundScheduler | None:
    """返回当前 BackgroundScheduler（测试/诊断用）；传 lib 时校验材料库一致。"""
    with _lock:
        sched: BackgroundScheduler | None = _state.get("scheduler")
        if sched is None or not sched.running:
            return None
        if lib is not None and _state.get("root") != normalize_path_key(lib.root):
            return None
        return sched


def get_scheduled_job(lib: Library) -> Any:
    """返回 APScheduler 中的定时扫描 job（诊断/测试用；未启动或未启用返回 None）。"""
    sched = get_scheduler(lib)
    if sched is None:
        return None
    try:
        return sched.get_job(SCAN_JOB_ID)
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
# 到点执行
# --------------------------------------------------------------------------- #
def _record_last(*, result: str, job_id: int | None) -> None:
    with _lock:
        last = _state.setdefault("last_scan", {})
        last["last_result"] = result
        last["last_job_id"] = job_id
        last["last_triggered_at"] = now_iso()


def run_scheduled_scan(lib: Library) -> Any:
    """定时触发入口：无活动任务时创建 scheduled job 并同步执行；否则跳过。

    返回最终 ``ScanJob``；因无任务/配置无效/已有活动任务而跳过时返回 ``None``。
    不抛业务异常（异常由 ``_run_scheduled_scan_job`` 兜底记录）。
    """
    from app.services import scanner

    info = get_schedule_info(lib)
    if not info.get("enabled"):
        _record_last(result="disabled", job_id=None)
        _write_scheduler_heartbeat(lib, info)
        return None
    if not info.get("valid"):
        _record_last(result="invalid_cron", job_id=None)
        log_event(
            lib,
            "warning",
            "定时扫描未执行：Cron 配置无效",
            str(info.get("error") or ""),
            entity_type="scheduler",
            entity_id=SCAN_JOB_ID,
        )
        _write_scheduler_heartbeat(lib, info)
        return None

    # 有活动任务（queued/running/cancel_requested）时跳过；create_scan_job 内部还会做原子防并发。
    try:
        running = scanner.count_running(lib)
    except Exception as exc:  # noqa: BLE001
        logger.exception("定时扫描检查活动任务失败")
        log_event(lib, "warning", "定时扫描未执行", f"检查活动任务失败：{exc}", entity_type="scheduler")
        _record_last(result="error", job_id=None)
        _write_scheduler_heartbeat(lib, info)
        return None

    if running > 0:
        _record_last(result="skipped_running", job_id=None)
        log_event(
            lib,
            "scan",
            "定时扫描已跳过",
            f"当前有 {running} 个扫描任务正在运行或排队，本次定时触发不重复执行。",
            entity_type="scheduler",
        )
        _write_scheduler_heartbeat(lib, info)
        return None

    try:
        job = scanner.create_scan_job(
            lib,
            mode=scanner.MODE_SCHEDULED,
            scope=info.get("scope") or "incremental",
            triggered_by="scheduler",
        )
    except ScannerError as exc:
        _record_last(result="skipped_running", job_id=None)
        log_event(lib, "scan", "定时扫描已跳过", str(exc), entity_type="scheduler")
        _write_scheduler_heartbeat(lib, info)
        return None

    _record_last(result="running", job_id=job.id)
    log_event(
        lib,
        "scan",
        f"定时扫描开始（任务 #{job.id}）",
        f"Cron：{info['cron']}；范围：{'全量' if info['scope'] == 'full' else '增量'}；时区：{TIMEZONE_NAME}",
        entity_type="scan_job",
        entity_id=job.id,
    )
    _write_scheduler_heartbeat(lib, info)
    try:
        final = scanner.run_scan_job(lib, job.id)
    except Exception as exc:  # noqa: BLE001 - run_scan_job 正常不抛；双保险
        logger.exception("定时扫描任务 #%s 执行异常", job.id)
        try:
            final = scanner.get_job(lib, job.id)
        except Exception:  # noqa: BLE001
            final = None
        _record_last(result="error", job_id=job.id)
        log_event(lib, "warning", f"定时扫描异常（任务 #{job.id}）", f"{type(exc).__name__}: {exc}", entity_type="scan_job", entity_id=job.id)
        _write_scheduler_heartbeat(lib, info)
        return final

    result = final.status if final is not None else "error"
    _record_last(result=result, job_id=job.id)
    log_event(
        lib,
        "scan",
        f"定时扫描结束（任务 #{job.id}）",
        f"状态：{result}；{scanner._stats_summary(final.stats) if final is not None else ''}",
        entity_type="scan_job",
        entity_id=job.id,
    )
    _write_scheduler_heartbeat(lib, info)
    return final


def _run_scheduled_scan_job(lib: Library) -> None:
    """APScheduler 到点回调（异常一律兜底，避免污染调度器线程）。"""
    try:
        run_scheduled_scan(lib)
    except Exception as exc:  # noqa: BLE001
        logger.exception("定时扫描回调异常")
        try:
            _record_last(result="error", job_id=None)
            _write_scheduler_heartbeat(lib)
            log_event(lib, "warning", "定时扫描回调异常", f"{type(exc).__name__}: {exc}", entity_type="scheduler")
        except Exception:  # noqa: BLE001
            pass


__all__ = [
    "SCAN_JOB_ID",
    "SYNC_INTERVAL_SECONDS",
    "validate_cron",
    "is_valid_cron",
    "next_run",
    "get_schedule_info",
    "start_scheduler",
    "stop_scheduler",
    "refresh_scheduler",
    "is_scheduler_running",
    "get_scheduler",
    "get_scheduled_job",
    "run_scheduled_scan",
]
