"""历史盘漏斗：白名单三层漏斗扫描、定时调度、实时进度与作业历史。

页面只写本地配置与扫描任务：
* 配置保存在本地数据库（``settings.funnel``），保存前校验 Cron / 时间范围 / 大小范围；
* 手动扫描调用 ``scanner.start_scan_job``，扫描在独立 worker 进程执行；
* 运行中的任务用 ``st.fragment(run_every="1s")`` 轮询 ``scan_jobs``，不阻塞页面；
* 候选统一进入人工复核台，原盘文件只读、只复制、不移动。
"""

from __future__ import annotations

import glob
import importlib
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from app.constants import JOB_STATUS_LABELS, SCENARIOS, SUPPORTED_EXTENSIONS
from app.errors import MaterialHubError, ScannerError, ValidationError
from app.services import review as review_service
from app.services.settings import get_funnel_settings, save_funnel_settings
from app.ui.components import (
    callout,
    empty_state,
    esc,
    flash,
    go_to,
    metric_cards,
    mobile_cards_html,
    page_header,
    pill,
    section_title,
    status_pill_for_job,
)
from app.utils import (
    is_subpath,
    iso_date,
    lines_from_textarea,
    now_dt,
    weekday_cn,
)

# --------------------------------------------------------------------------- #
# 常量与样式
# --------------------------------------------------------------------------- #
ACTIVE_STATUSES: tuple[str, ...] = ("queued", "running", "cancel_requested")
TERMINAL_STATUSES: tuple[str, ...] = ("completed", "failed", "cancelled")
SCOPE_LABELS: dict[str, str] = {"incremental": "增量", "full": "全量"}
HEARTBEAT_LABELS: dict[str, str] = {
    "running": "运行中",
    "disabled": "已停用",
    "error": "异常",
    "stopped": "已停止",
    "idle": "空闲",
}

CRON_PRESETS: list[tuple[str, str, str]] = [
    ("weekly_sun_22", "每周日 22:00（0 22 * * 0）", "0 22 * * 0"),
    ("monthly_first_22", "每月 1 日 22:00（0 22 1 * *）", "0 22 1 * *"),
    ("daily_22", "每天 22:00（0 22 * * *）", "0 22 * * *"),
    ("custom", "自定义 Cron 表达式…", ""),
]
PRESET_CRON: dict[str, str] = {k: v for k, _label, v in CRON_PRESETS if v}
PRESET_LABEL: dict[str, str] = {k: label for k, label, _v in CRON_PRESETS}

#: 保存成功 / 还原后需要清除的配置控件 key，用于重新从数据库加载归一化后的值。
CONFIG_WIDGET_KEYS: tuple[str, ...] = (
    "funnel_cfg_whitelist",
    "funnel_cfg_blacklist",
    "funnel_cfg_extensions",
    "funnel_cfg_min_kb",
    "funnel_cfg_max_mb",
    "funnel_cfg_after",
    "funnel_cfg_before",
    "funnel_cfg_schedule_enabled",
    "funnel_cfg_schedule_preset",
    "funnel_cfg_schedule_cron",
    "funnel_cfg_schedule_scope",
    "funnel_cfg_ai_max",
    "funnel_cfg_copy_other",
    "funnel_cfg_scenarios",
    "funnel_cfg_keywords",
    "funnel_cfg_strong_keywords",
    "funnel_cfg_skip_dirs",
)

FUNNEL_CSS = r"""
.st-key-funnel_how, .st-key-funnel_safety, .st-key-funnel_config,
.st-key-funnel_run, .st-key-funnel_runtime, .st-key-funnel_live,
.st-key-funnel_result {
  background: var(--sc-sheet);
  border: 1px solid var(--sc-line);
  border-radius: 3px 13px 3px 3px;
  box-shadow: var(--sc-shadow);
  padding: 1.15rem 1.3rem 1.0rem 1.3rem;
}
.st-key-funnel_config [data-testid="stExpander"] { background: transparent; }
.st-key-funnel_config .stButton > button { min-height: 2.35rem; }
.fn-stage-card { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.fn-stage { border: 1px solid var(--sc-line); border-radius: 2px 10px 2px 2px; padding: 11px 12px; background: var(--sc-sheet-2); }
.fn-stat-grid { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 8px; margin: 8px 0 4px 0; }
.fn-stat { border: 1px solid var(--sc-line-soft); border-left: 2px solid var(--sc-line-strong); background: var(--sc-sheet-2); border-radius: 1px; padding: 8px 10px 7px 10px; }
.fn-stat .k { font-size: .78rem; color: var(--sc-muted); line-height: 1.4; }
.fn-stat .v { font-size: 1.14rem; font-weight: 800; color: var(--sc-ink); font-family: "Bahnschrift", "Microsoft YaHei UI", sans-serif; line-height: 1.25; margin-top: 2px; }
.fn-stat.warn .v { color: var(--sc-amber); }
.fn-stat.bad .v { color: var(--sc-red); }
.fn-stat.good .v { color: var(--sc-teal); }
@media (max-width: 1100px) {
  .fn-stage-card { grid-template-columns: 1fr; }
  .fn-stat-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
"""


def _inject_css() -> None:
    st.markdown(f"<style>{FUNNEL_CSS}</style>", unsafe_allow_html=True)


# --------------------------------------------------------------------------- #
# 小工具：模块加载、时间与数值格式化
# --------------------------------------------------------------------------- #
def _load_module(name: str) -> tuple[Any, str]:
    """延迟导入服务模块；缺失或导入失败时返回 (None, 错误文本)，页面不崩溃。"""
    try:
        return importlib.import_module(name), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def _error_count(stats: dict[str, Any]) -> int:
    """错误计数：scanner 的 errors 已包含遍历错误；两者取大避免重复计数。"""
    return max(_as_int(stats.get("errors")), _as_int(stats.get("walk_errors")))


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _fmt_time(value: Any, pattern: str = "%Y-%m-%d %H:%M") -> str:
    dt = _parse_dt(value)
    if dt is not None:
        return dt.strftime(pattern)
    text = str(value or "").strip()
    return text[:16] if text else "—"


def _fmt_next_run(value: Any) -> str:
    dt = _parse_dt(value)
    if dt is None:
        return "—"
    return f"{dt.strftime('%Y-%m-%d %H:%M')}（周{weekday_cn(dt)}）"


def _job_elapsed(job: Any) -> str:
    start = _parse_dt(getattr(job, "started_at", None)) or _parse_dt(getattr(job, "created_at", None))
    if start is None:
        return ""
    end = _parse_dt(getattr(job, "finished_at", None)) or now_dt()
    try:
        seconds = max(0, int((end - start).total_seconds()))
    except TypeError:
        return ""
    if seconds < 60:
        return f"{seconds} 秒"
    if seconds < 3600:
        return f"{seconds // 60} 分 {seconds % 60:02d} 秒"
    return f"{seconds // 3600} 小时 {(seconds % 3600) // 60} 分"


def _duration_text(stats: dict[str, Any], job: Any = None) -> str:
    ms = _as_int(stats.get("duration_ms")) if isinstance(stats, dict) else 0
    if ms <= 0 and job is not None:
        start = _parse_dt(getattr(job, "started_at", None))
        end = _parse_dt(getattr(job, "finished_at", None))
        if start is not None and end is not None:
            try:
                ms = max(0, int((end - start).total_seconds() * 1000))
            except TypeError:
                ms = 0
    if ms <= 0:
        return "—"
    if ms < 1000:
        return f"{ms} ms"
    sec = ms / 1000.0
    if sec < 60:
        return f"{sec:.1f} 秒"
    minutes, rem = divmod(int(round(sec)), 60)
    return f"{minutes} 分 {rem:02d} 秒"


def _trigger_label(job: Any) -> str:
    by = str(getattr(job, "triggered_by", "") or "").strip().lower()
    mode = str(getattr(job, "mode", "") or "").strip()
    if mode == "scheduled" or by in ("scheduler", "schedule", "scheduled"):
        return "定时调度"
    if by == "ui":
        return "界面手动"
    if mode == "manual":
        return "手动"
    return {
        "demo": "演示数据",
        "cli": "命令行",
        "test": "测试",
        "system": "系统",
    }.get(by, "手动" if by else "—")


# --------------------------------------------------------------------------- #
# 路径检查
# --------------------------------------------------------------------------- #
def _entry_problem(entry: str) -> str:
    text = str(entry or "").strip()
    if not text:
        return ""
    expanded = os.path.expandvars(os.path.expanduser(text))
    if any(ch in expanded for ch in "*?["):
        try:
            matches = glob.glob(expanded, recursive=True)
        except Exception as exc:  # noqa: BLE001
            return f"通配符无法解析：{exc}"
        return "" if matches else "通配符未匹配到任何路径"
    try:
        p = Path(expanded)
        if not p.exists():
            return "路径不存在"
        if not (p.is_file() or p.is_dir()):
            return "不是文件或文件夹"
    except OSError as exc:
        return f"无法访问：{exc}"
    return ""


def _inside_library(entry: str, lib_root: Path) -> bool:
    expanded = os.path.expandvars(os.path.expanduser(str(entry or "").strip()))
    if any(ch in expanded for ch in "*?["):
        return False
    try:
        return is_subpath(Path(expanded), lib_root)
    except Exception:  # noqa: BLE001
        return False


def _inspect_entries(
    entries: list[str], *, lib_root: Path | None = None, whitelist: bool = True
) -> list[tuple[str, str]]:
    """返回 ``[(原始条目, 问题说明)]``；问题说明为空串表示可用。"""
    results: list[tuple[str, str]] = []
    for entry in entries:
        problem = _entry_problem(entry)
        if not problem and whitelist and lib_root is not None and _inside_library(entry, lib_root):
            problem = "位于材料库内部，扫描时会自动跳过"
        results.append((entry, problem))
    return results


# --------------------------------------------------------------------------- #
# HTML 小组件
# --------------------------------------------------------------------------- #
def _warn_html(title: str, body: str) -> str:
    return (
        '<div class="sc-callout warning" style="padding:8px 11px;margin:.25rem 0 .6rem 0;'
        'border-radius:11px;font-size:.78rem;line-height:1.65;">'
        '<div class="ico" style="width:22px;height:22px;font-size:.78rem;border-radius:7px;">!</div>'
        f'<div><strong style="font-size:.79rem;">{esc(title)}</strong>{esc(body)}</div></div>'
    )


def _info_html(title: str, body: str) -> str:
    return (
        '<div class="sc-callout plain" style="padding:8px 11px;margin:.25rem 0 .6rem 0;'
        'border-radius:11px;font-size:.78rem;line-height:1.65;">'
        '<div class="ico" style="width:22px;height:22px;font-size:.78rem;border-radius:7px;">i</div>'
        f'<div><strong style="font-size:.79rem;">{esc(title)}</strong>{esc(body)}</div></div>'
    )


def _stat_grid_html(items: list[tuple[str, Any, str]]) -> str:
    cells: list[str] = []
    for label, value, tone in items:
        cls = f"fn-stat {tone}".strip()
        cells.append(
            f'<div class="{cls}"><div class="k">{esc(label)}</div><div class="v">{esc(value)}</div></div>'
        )
    return f'<div class="fn-stat-grid">{"".join(cells)}</div>'


def _stats_detail_text(stats: dict[str, Any], job: Any = None) -> str:
    bits = [
        f"文件名命中 {_as_int(stats.get('filename_hits'))}",
        f"OCR 尝试 {_as_int(stats.get('ocr_attempted'))} / 命中 {_as_int(stats.get('ocr_hits'))}",
        f"跳过未变 {_as_int(stats.get('skipped_unchanged'))}",
        f"跳过重复 {_as_int(stats.get('skipped_duplicate'))}",
        f"跳过过滤 {_as_int(stats.get('skipped_filtered'))}",
        f"跳过无命中 {_as_int(stats.get('skipped_no_match'))}",
        f"AI 调用 {_as_int(stats.get('ai_calls'))} / 降级 {_as_int(stats.get('ai_degraded'))}",
        f"耗时 {_duration_text(stats, job)}",
    ]
    return " / ".join(bits)


# --------------------------------------------------------------------------- #
# Cron / 调度 / 运行时适配
# --------------------------------------------------------------------------- #
def _validate_cron_expr(scheduler: Any, expr: str) -> tuple[bool, str, str]:
    """校验 Cron，返回 ``(是否有效, 规范化表达式, 错误文本)``。"""
    text = (expr or "").strip()
    if not text:
        return False, "", "Cron 表达式不能为空，请填写 5 段表达式（分 时 日 月 周）"
    if scheduler is None:
        return False, text, "定时调度服务尚未就绪，无法校验 Cron 表达式"
    try:
        normalized = scheduler.validate_cron(text)
    except ValidationError as exc:
        return False, text, str(exc)
    except Exception as exc:  # noqa: BLE001
        return False, text, f"{type(exc).__name__}: {exc}"
    normalized = " ".join(str(normalized or text).split())
    return True, normalized, ""


def _next_run_dt(scheduler: Any, expr: str) -> datetime | None:
    if scheduler is None or not expr:
        return None
    try:
        nxt = scheduler.next_run(expr)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(nxt, datetime):
        return nxt
    return _parse_dt(nxt)


def _preset_for_cron(cron: Any) -> str:
    norm = " ".join(str(cron or "").split())
    for key, value in PRESET_CRON.items():
        if value == norm:
            return key
    return "custom"


def _get_schedule_info(lib: Any, scheduler: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    """读取已保存的调度信息；调度模块不可用时从配置兜底（并声明校验失败）。"""
    if scheduler is not None:
        getter = getattr(scheduler, "get_schedule_info", None)
        if callable(getter):
            try:
                info = getter(lib)
                if isinstance(info, dict):
                    return info
            except Exception:  # noqa: BLE001
                pass
    info: dict[str, Any] = {
        "enabled": bool(cfg.get("schedule_enabled")),
        "cron": str(cfg.get("schedule_cron") or ""),
        "scope": "full" if cfg.get("schedule_scope") == "full" else "incremental",
        "valid": False,
        "error": "",
        "next_run": None,
        "timezone": "Asia/Shanghai",
    }
    if scheduler is None:
        info["error"] = "定时调度服务尚未就绪"
        return info
    ok, normalized, err = _validate_cron_expr(scheduler, info["cron"])
    info["valid"] = ok
    if ok:
        info["cron"] = normalized
        nxt = _next_run_dt(scheduler, normalized)
        if nxt is not None:
            info["next_run"] = nxt.isoformat()
    else:
        info["error"] = err
    return info


def _get_runtime_status(runtime_svc: Any, lib: Any) -> tuple[dict[str, Any], str]:
    if runtime_svc is None:
        return {}, "运行时服务模块尚未就绪"
    try:
        data = runtime_svc.get_runtime_status(lib)
        return (data if isinstance(data, dict) else {}), ""
    except Exception as exc:  # noqa: BLE001
        return {}, f"{type(exc).__name__}: {exc}"


def _go_review_scan(lib: Any) -> None:
    """跳到人工复核台；若存在历史盘候选，优先选中最新一条 scan 候选。"""
    try:
        items = review_service.list_reviews(lib, status="pending", source_type="scan", limit=1)
        if items:
            st.session_state["review_selected"] = items[0].id
    except Exception:  # noqa: BLE001
        pass
    go_to("review")


# --------------------------------------------------------------------------- #
# 说明 / 安全卡片
# --------------------------------------------------------------------------- #
def _render_safety(lib: Any, scan_pending: int, total_pending: int) -> None:
    section_title(
        "三层漏斗与安全边界",
        "先便宜后昂贵：规则、去重与本地 OCR 在前，AI 只校验少量候选；原盘只读，候选最终由人工确认。",
    )
    left, right = st.columns([1.55, 1.0], gap="large")
    with left:
        with st.container(key="funnel_how"):
            st.markdown(
                f"""
                <div class="sc-kicker">三层漏斗</div>
                <div class="sc-card-title">先便宜后昂贵，把 AI 留到最后一步</div>
                <div class="sc-card-sub" style="margin:4px 0 12px 0;">每次扫描都按同一顺序推进，每一步的统计都写入「作业历史」。</div>
                <div class="fn-stage-card">
                  <div class="fn-stage">
                    <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;">
                      <span class="sc-step-num">1</span>
                      <span style="font-weight:700;color:var(--sc-ink);font-size:.86rem;">规则与去重</span>
                    </div>
                    <div class="sc-card-sub">白名单内遍历；按格式、大小、修改时间过滤；MD5 去重；默认跳过系统与依赖目录。</div>
                    <div style="margin-top:8px;">{pill("0 API 成本", "teal")}</div>
                  </div>
                  <div class="fn-stage">
                    <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;">
                      <span class="sc-step-num">2</span>
                      <span style="font-weight:700;color:var(--sc-ink);font-size:.86rem;">关键词 + 本地 OCR</span>
                    </div>
                    <div class="sc-card-sub">文件名命中关键词即入池；微信图片、IMG_xxx 等盲盒文件用本地 OCR 读首页，命中强特征词才入池。</div>
                    <div style="margin-top:8px;">{pill("0 API 成本", "teal")}</div>
                  </div>
                  <div class="fn-stage">
                    <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;">
                      <span class="sc-step-num">3</span>
                      <span style="font-weight:700;color:var(--sc-ink);font-size:.86rem;">AI 校验与主体隔离</span>
                    </div>
                    <div class="sc-card-sub">只对候选池调用大模型校验归属与预分类；明确非本人自动隔离；本人 / 待确认进入人工复核台。</div>
                    <div style="margin-top:8px;">{pill("只复制 / 不移动", "amber")}</div>
                  </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
    with right:
        with st.container(key="funnel_safety"):
            st.markdown(
                f"""
                <div class="sc-kicker">安全边界</div>
                <div class="sc-card-title">只读历史盘，不替您做不可逆的操作</div>
                <div style="display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 4px 0;">
                  {pill("只复制不移动", "teal")}{pill("白名单外不访问", "teal")}
            {pill("自动隔离非本人", "amber")}{pill("默认跳过系统/依赖目录", "slate")}
                </div>
                <div class="sc-kv"><span class="k">原始文件</span><span class="v">留在原位置，不改名、不删除</span></div>
                <div class="sc-kv"><span class="k">访问范围</span><span class="v">仅白名单目录 / 文件 / 通配符</span></div>
                <div class="sc-kv"><span class="k">跳过目录</span><span class="v">.git、node_modules、venv、__pycache__ 等</span></div>
                <div class="sc-kv"><span class="k">非本人材料</span><span class="v">不写入个人底库；可选复制到隔离区</span></div>
                <div class="sc-kv"><span class="k">候选去向</span><span class="v">人工复核台，确认后才归档</span></div>
                """,
                unsafe_allow_html=True,
            )
            if scan_pending:
                st.markdown(
                    f'<div class="sc-card-sub" style="margin:8px 0 8px 0;">当前有 <b style="color:var(--sc-amber);">{scan_pending}</b> 条历史盘候选等待人工确认（全部来源待复核 {total_pending} 条）。</div>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f'<div class="sc-card-sub" style="margin:8px 0 8px 0;">当前没有等待确认的历史盘候选（全部来源待复核 {total_pending} 条）。</div>',
                    unsafe_allow_html=True,
                )
            if st.button(
                f"去人工复核台 / 历史盘候选 {scan_pending} 条" if scan_pending else "进入人工复核台",
                key="funnel_go_review",
                type="primary" if scan_pending else "secondary",
                use_container_width=True,
            ):
                _go_review_scan(lib)


# --------------------------------------------------------------------------- #
# 配置表单
# --------------------------------------------------------------------------- #
def _cron_preview_html(
    *, ok: bool, normalized: str, error: str, enabled: bool, nxt: datetime | None
) -> str:
    if not ok:
        return _warn_html(
            "Cron 表达式未通过校验",
            f"{error or '请检查表达式'}。保存时也会再次校验，校验失败不会写入配置。",
        )
    bits = [
        '<span class="sc-pill teal" style="vertical-align:middle;">Cron 有效</span>',
        f'<span class="sc-card-sub" style="margin-left:8px;vertical-align:middle;">将保存为 <code style="font-size:.78rem;padding:1px 5px;">{esc(normalized)}</code></span>',
    ]
    if nxt is not None:
        label = "下次触发" if enabled else "启用后首次触发"
        bits.append(
            f'<span class="sc-card-sub" style="margin-left:8px;vertical-align:middle;">{esc(label)}：'
            f'<b style="color:var(--sc-ink);">{esc(_fmt_next_run(nxt))}</b>（Asia/Shanghai）</span>'
        )
    return f'<div style="margin:.15rem 0 .55rem 0;line-height:1.9;">{"".join(bits)}</div>'


def _render_config(lib: Any, saved_cfg: dict[str, Any], scheduler: Any) -> None:
    """渲染配置表单并处理保存（校验失败不写库）。"""
    section_title(
        "漏斗配置",
        "配置保存在本地数据库；保存后立即刷新定时调度，正在运行的任务不受影响。",
    )
    saved_whitelist = list(saved_cfg.get("whitelist") or [])
    saved_blacklist = list(saved_cfg.get("blacklist") or [])
    saved_cron_norm = " ".join(str(saved_cfg.get("schedule_cron") or "").split())
    default_preset = _preset_for_cron(saved_cron_norm)
    preset_keys = [key for key, _label, _value in CRON_PRESETS]
    preset_index = preset_keys.index(default_preset) if default_preset in preset_keys else preset_keys.index("custom")
    saved_exts = [e for e in (saved_cfg.get("extensions") or []) if e in SUPPORTED_EXTENSIONS] or list(SUPPORTED_EXTENSIONS)
    saved_scenarios = [s for s in (saved_cfg.get("scan_scenarios") or []) if s in SCENARIOS] or list(SCENARIOS[:2])

    with st.container(key="funnel_config"):
        # ---------- 黑白名单 ----------
        c_wl, c_bl = st.columns(2, gap="medium")
        with c_wl:
            whitelist_text = st.text_area(
                "白名单目录 / 文件（每行一个）",
                value="\n".join(saved_whitelist),
                key="funnel_cfg_whitelist",
                height=122,
                placeholder="D:\\个人工作\\\nD:\\微信接收\\",
                help="只读遍历这里列出的目录、单个文件或通配符（如 D:\\资料\\**\\*.pdf）。白名单之外的路径不会被访问。",
            )
            wl_lines = lines_from_textarea(whitelist_text)
            if not wl_lines:
                st.markdown(
                    _warn_html(
                        "尚未填写白名单",
                        "空白名单可以保存，但扫描不会访问任何路径、也不会有结果。请至少填写一个需要查找材料的目录。",
                    ),
                    unsafe_allow_html=True,
                )
            else:
                wl_problems = [(e, p) for e, p in _inspect_entries(wl_lines, lib_root=lib.root, whitelist=True) if p]
                if wl_problems:
                    body = "；".join(f"{e}（{p}）" for e, p in wl_problems)
                    st.markdown(
                        _warn_html(
                            f"{len(wl_problems)} 个白名单路径需检查",
                            f"{body}。不存在或位于材料库内部的路径会在扫描时自动跳过。",
                        ),
                        unsafe_allow_html=True,
                    )
                else:
                    st.caption(f"已填写 {len(wl_lines)} 个白名单路径，当前均可访问。")
        with c_bl:
            blacklist_text = st.text_area(
                "黑名单目录（每行一个，优先级高于白名单）",
                value="\n".join(saved_blacklist),
                key="funnel_cfg_blacklist",
                height=122,
                placeholder="D:\\同事评聘范本\\\nD:\\公共资料\\",
                help="命中的目录 / 文件及其子目录会被剪枝跳过，即使同时位于白名单内；支持通配符。",
            )
            bl_lines = lines_from_textarea(blacklist_text)
            if bl_lines:
                bl_problems = [(e, p) for e, p in _inspect_entries(bl_lines, whitelist=False) if p]
                if bl_problems:
                    body = "；".join(f"{e}（{p}）" for e, p in bl_problems)
                    st.markdown(
                        _warn_html(
                            "黑名单路径提示",
                            f"{body}。不存在或未匹配的条目不影响扫描，仅作提醒。",
                        ),
                        unsafe_allow_html=True,
                    )
                else:
                    st.caption(f"已填写 {len(bl_lines)} 个黑名单路径。")
            else:
                st.caption("未设置黑名单；白名单内命中「跳过目录」的文件夹仍会被剪枝。")

        # ---------- 格式 / 大小 / 时间 ----------
        st.markdown('<hr style="margin:.85rem 0 .65rem 0;"/>', unsafe_allow_html=True)
        st.markdown(
            '<div class="sc-card-title" style="font-size:.95rem;margin-bottom:4px;">格式、大小与修改时间</div>'
            '<div class="sc-card-sub" style="margin-bottom:6px;">三层漏斗的第一层：不满足以下条件的文件不会被读取或分析。</div>',
            unsafe_allow_html=True,
        )
        extensions = st.multiselect(
            "允许的文件格式",
            options=list(SUPPORTED_EXTENSIONS),
            default=saved_exts,
            format_func=lambda ext: ext.lstrip(".").upper(),
            key="funnel_cfg_extensions",
            help="至少保留一种；PDF / 图片 / DOCX / XLSX / TXT 均由本地解析器处理。",
        )
        s1, s2, s3, s4 = st.columns([1.0, 1.0, 1.25, 1.25], gap="medium")
        with s1:
            min_kb_value = st.number_input(
                "最小文件大小（KB）",
                min_value=0,
                value=int(saved_cfg.get("min_size_kb") or 0),
                step=10,
                key="funnel_cfg_min_kb",
                help="默认 30 KB；小于该大小的文件视为系统图标 / 缓存 / 空文件，直接跳过。",
            )
        with s2:
            max_mb_value = st.number_input(
                "最大文件大小（MB）",
                min_value=1,
                value=int(saved_cfg.get("max_size_mb") or 100),
                step=10,
                key="funnel_cfg_max_mb",
                help="默认 100 MB；超过该大小的文件不读取，避免历史盘中的视频 / 镜像文件拖慢扫描。",
            )
        with s3:
            after_text = st.text_input(
                "修改时间不早于",
                value=str(saved_cfg.get("modified_after") or ""),
                key="funnel_cfg_after",
                placeholder="YYYY-MM-DD，留空不限",
                help="按文件最后修改时间过滤；留空表示不设下限。",
            )
        with s4:
            before_text = st.text_input(
                "修改时间不晚于",
                value=str(saved_cfg.get("modified_before") or ""),
                key="funnel_cfg_before",
                placeholder="YYYY-MM-DD，留空不限",
                help="按文件最后修改时间过滤；留空表示不设上限。",
            )
        st.caption("大小范围默认 30 KB – 100 MB；修改时间留空表示不限，格式为 YYYY-MM-DD。")

        # ---------- 定时调度 ----------
        st.markdown('<hr style="margin:.85rem 0 .65rem 0;"/>', unsafe_allow_html=True)
        st.markdown(
            '<div class="sc-card-title" style="font-size:.95rem;margin-bottom:2px;">定时自动扫描</div>'
            '<div class="sc-card-sub" style="margin-bottom:6px;">由后台调度器按 Asia/Shanghai 时区触发；到点时若已有扫描任务在运行，本次触发会跳过，不会并发扫描。</div>',
            unsafe_allow_html=True,
        )
        sched_on = st.toggle(
            "启用定时自动扫描",
            value=bool(saved_cfg.get("schedule_enabled")),
            key="funnel_cfg_schedule_enabled",
            help="启用后，后台调度器会按下方 Cron 自动创建并执行扫描任务；关闭后仍可手动扫描。",
        )
        pc1, pc2 = st.columns([1.45, 1.0], gap="medium")
        with pc1:
            preset_key = st.selectbox(
                "执行频率",
                options=preset_keys,
                index=preset_index,
                format_func=lambda key: PRESET_LABEL.get(key, key),
                key="funnel_cfg_schedule_preset",
                help="选择常用频率，或在「自定义」中填写 5 段 Cron 表达式（分 时 日 月 周）。",
            )
        with pc2:
            schedule_scope = st.radio(
                "定时任务范围",
                options=["incremental", "full"],
                index=1 if saved_cfg.get("schedule_scope") == "full" else 0,
                format_func=lambda value: "增量（推荐）" if value == "incremental" else "全量重扫",
                horizontal=True,
                key="funnel_cfg_schedule_scope",
                help="增量：只扫描上次之后新增 / 变化的文件；全量：重新评估所有非保护文件。",
            )
        custom_cron = ""
        if preset_key == "custom":
            custom_cron = st.text_input(
                "自定义 Cron 表达式（5 段：分 时 日 月 周）",
                value=str(saved_cfg.get("schedule_cron") or "") if default_preset == "custom" else "",
                key="funnel_cfg_schedule_cron",
                placeholder="例如 0 22 * * 0 或 30 8 * * 1-5",
                help="标准 5 段 crontab：分 时 日 月 周。例如 30 8 * * 1-5 表示工作日 08:30；0 22 * * 0 表示每周日 22:00。",
            )
            effective_cron = (custom_cron or "").strip()
        else:
            effective_cron = PRESET_CRON.get(preset_key, "")

        cron_ok, cron_norm, cron_err = _validate_cron_expr(scheduler, effective_cron)
        cron_next = _next_run_dt(scheduler, cron_norm) if cron_ok else None
        st.markdown(
            _cron_preview_html(
                ok=cron_ok,
                normalized=cron_norm,
                error=cron_err,
                enabled=bool(sched_on),
                nxt=cron_next,
            ),
            unsafe_allow_html=True,
        )
        if preset_key != "custom" and effective_cron:
            st.caption(f"当前预设：{PRESET_LABEL.get(preset_key, preset_key)}；无需手动填写表达式。")

        # ---------- 高级选项 ----------
        with st.expander("高级选项 / AI 候选上限 / 隔离策略 / 关键词 / 跳过目录", expanded=False):
            a1, a2 = st.columns([1.0, 1.55], gap="medium")
            with a1:
                max_ai_value = st.number_input(
                    "AI 候选上限（份）",
                    min_value=0,
                    max_value=500,
                    value=int(saved_cfg.get("max_ai_candidates") or 60),
                    step=5,
                    key="funnel_cfg_ai_max",
                    help="只有候选池里的文件才会调用大模型；超出上限的候选自动回退本地规则。0 表示完全不调用大模型。",
                )
            with a2:
                copy_other = st.checkbox(
                    "明确属于他人的文件：复制到隔离区（仅复制，不移动原件）",
                    value=bool(saved_cfg.get("copy_other_to_quarantine")),
                    key="funnel_cfg_copy_other",
                    help="不勾选时只登记丢弃，不在隔离区保留副本；无论是否勾选，都不会写入个人底库，也不会移动原文件。",
                )
            scenarios = st.multiselect(
                "扫描命中后建议的适用场景",
                options=list(SCENARIOS),
                default=saved_scenarios,
                key="funnel_cfg_scenarios",
                help="写入扫描候选的默认场景标签，复核时可再调整；留空保存时恢复默认（年度业绩 / 职称评聘）。",
            )
            kw1, kw2 = st.columns(2, gap="medium")
            with kw1:
                keywords_text = st.text_area(
                    "文件名关键词（每行一个）",
                    value="\n".join(saved_cfg.get("keywords") or []),
                    key="funnel_cfg_keywords",
                    height=128,
                    help="文件名命中任意一个关键词即进入候选池；留空保存时恢复默认关键词。",
                )
            with kw2:
                strong_text = st.text_area(
                    "OCR 强特征词（每行一个）",
                    value="\n".join(saved_cfg.get("strong_keywords") or []),
                    key="funnel_cfg_strong_keywords",
                    height=128,
                    help="盲盒图片 / 扫描件首页 OCR 命中任意强特征词才进入候选池；留空保存时恢复默认。",
                )
            skip_text = st.text_area(
                "默认跳过的目录名（每行一个）",
                value="\n".join(saved_cfg.get("skip_dirs") or []),
                key="funnel_cfg_skip_dirs",
                height=94,
                help="按目录名匹配（不区分大小写），如 .git、node_modules、venv；留空保存时恢复默认。",
            )
            st.caption("关键词 / 强特征词 / 跳过目录也可写在一行并用逗号分隔；系统会去重并忽略空项。")

        # ---------- 保存 / 还原 ----------
        st.markdown('<hr style="margin:.85rem 0 .55rem 0;"/>', unsafe_allow_html=True)
        b1, b2, b3 = st.columns([1.05, 0.95, 2.6], gap="small")
        with b1:
            save_clicked = st.button("保存配置", key="funnel_cfg_save", type="primary", use_container_width=True)
        with b2:
            reset_clicked = st.button("还原已保存", key="funnel_cfg_reset", use_container_width=True)
        with b3:
            st.caption("保存时校验 Cron、时间范围与格式；校验失败不会写入任何配置。保存成功后立即刷新定时调度。")

    # ---------- 还原 ----------
    if reset_clicked:
        st.session_state["_funnel_reload"] = True
        flash(
            "已还原为上次保存的配置",
            kind="info",
            title="已还原为已保存配置",
            detail="未保存的修改已丢弃，表单已按数据库中的配置重新加载。",
        )
        st.rerun()

    # ---------- 保存 ----------
    if save_clicked:
        errors: list[str] = []
        ok_cron, normalized_cron, cron_error = _validate_cron_expr(scheduler, effective_cron)
        if not ok_cron:
            errors.append(f"Cron 表达式无效：{cron_error}")
        after_iso: str | None = None
        before_iso: str | None = None
        if after_text.strip():
            after_iso = iso_date(after_text.strip())
            if not after_iso:
                errors.append("「修改时间不早于」格式应为 YYYY-MM-DD")
        if before_text.strip():
            before_iso = iso_date(before_text.strip())
            if not before_iso:
                errors.append("「修改时间不晚于」格式应为 YYYY-MM-DD")
        if after_iso and before_iso and after_iso > before_iso:
            errors.append("修改时间范围的开始日期不能晚于结束日期")
        if not extensions:
            errors.append("至少保留一种可解析的文件格式")
        try:
            min_kb_i = int(min_kb_value)
            max_mb_i = int(max_mb_value)
        except (TypeError, ValueError):
            min_kb_i, max_mb_i = 0, 0
            errors.append("文件大小限制必须为整数")
        if min_kb_i > max_mb_i * 1024:
            errors.append("最小文件大小不能大于最大文件大小")
        if errors:
            flash(
                "；".join(errors),
                kind="error",
                title="配置未保存：请先修正以下问题",
                detail="；".join(errors) + "。未写入任何配置，已保存的旧配置仍然生效。",
            )
            st.rerun()

        payload: dict[str, Any] = {
            "whitelist": list(wl_lines),
            "blacklist": list(bl_lines),
            "extensions": list(extensions),
            "min_size_kb": min_kb_i,
            "max_size_mb": max_mb_i,
            "modified_after": after_iso,
            "modified_before": before_iso,
            "skip_dirs": lines_from_textarea(skip_text),
            "keywords": lines_from_textarea(keywords_text),
            "strong_keywords": lines_from_textarea(strong_text),
            "schedule_enabled": bool(sched_on),
            "schedule_cron": normalized_cron,
            "schedule_scope": "full" if schedule_scope == "full" else "incremental",
            "scan_scenarios": list(scenarios),
            "max_ai_candidates": int(max_ai_value),
            "copy_other_to_quarantine": bool(copy_other),
        }
        try:
            saved = save_funnel_settings(lib, payload)
        except ValidationError as exc:
            flash(
                str(exc),
                kind="error",
                title="配置未保存",
                detail=f"{exc}。未写入任何配置，已保存的旧配置仍然生效。",
            )
            st.rerun()
        except MaterialHubError as exc:
            flash(
                str(exc),
                kind="error",
                title="配置未保存",
                detail=f"{exc}。未写入任何配置，已保存的旧配置仍然生效。",
            )
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            flash(
                f"{type(exc).__name__}: {exc}",
                kind="error",
                title="配置保存失败",
                detail=f"{type(exc).__name__}: {exc}。未写入任何配置，已保存的旧配置仍然生效。",
            )
            st.rerun()

        # 立即让调度器重新加载；未启动时 refresh_scheduler 为安全 no-op。
        sched_info: dict[str, Any] = {}
        refresh_error = ""
        if scheduler is not None:
            try:
                sched_info = scheduler.refresh_scheduler(lib) or {}
            except Exception as exc:  # noqa: BLE001
                refresh_error = f"{type(exc).__name__}: {exc}"

        bits: list[str] = []
        if saved.get("schedule_enabled"):
            nxt_text = _fmt_next_run(sched_info.get("next_run")) if isinstance(sched_info, dict) and sched_info.get("next_run") else ""
            if nxt_text:
                bits.append(f"定时扫描已启用，下次触发：{nxt_text}")
            else:
                bits.append("定时扫描已启用（暂未算出下次触发时间，请检查 Cron）")
        else:
            bits.append("定时扫描未启用，可随时手动扫描")
        wl_after = [
            (e, p) for e, p in _inspect_entries(list(saved.get("whitelist") or []), lib_root=lib.root, whitelist=True) if p
        ]
        if wl_after:
            bits.append(f"注意：{len(wl_after)} 个白名单路径当前存在问题，扫描时会自动跳过")
        if refresh_error:
            bits.append(f"调度刷新失败：{refresh_error}")
        flash("配置已保存并生效", kind="success", title="漏斗配置已保存", detail="；".join(bits) + "。")
        st.session_state["_funnel_reload"] = True
        st.rerun()


# --------------------------------------------------------------------------- #
# 运行时与调度卡片
# --------------------------------------------------------------------------- #
def _render_runtime_panel(
    lib: Any,
    runtime: dict[str, Any],
    read_err: str,
    schedule_info: dict[str, Any],
    runtime_svc: Any,
) -> None:
    rt = runtime if isinstance(runtime, dict) else {}
    sched_block = rt.get("scheduler") if isinstance(rt.get("scheduler"), dict) else {}
    hb_all = rt.get("heartbeats") if isinstance(rt.get("heartbeats"), dict) else {}
    sched_hb = sched_block.get("heartbeat") or hb_all.get("scheduler") or {}
    if not isinstance(sched_hb, dict):
        sched_hb = {}
    sched_online = bool(sched_block.get("online") or sched_block.get("running"))
    inbox_block = rt.get("inbox") if isinstance(rt.get("inbox"), dict) else {}
    inbox_running = bool(inbox_block.get("running"))
    inbox_enabled = bool(inbox_block.get("enabled", True))
    wecom_block = rt.get("wecom") if isinstance(rt.get("wecom"), dict) else {}
    wecom_online = bool(wecom_block.get("running"))
    disabled_by_env = bool(rt.get("disabled_by_env"))
    enabled = bool(schedule_info.get("enabled"))
    valid = bool(schedule_info.get("valid"))
    cron = str(schedule_info.get("cron") or "—")
    scope_label = SCOPE_LABELS.get(str(schedule_info.get("scope") or "incremental"), "增量")
    next_run_text = _fmt_next_run(schedule_info.get("next_run")) if schedule_info.get("next_run") else "—"
    hb_time = _fmt_time(sched_hb.get("updated_at"), "%m-%d %H:%M:%S") if sched_hb else "尚无心跳"
    hb_status = str(sched_hb.get("status") or "")
    hb_suffix = f"（{esc(HEARTBEAT_LABELS.get(hb_status, hb_status))}）" if hb_status else ""
    read_time = _fmt_time(rt.get("time"), "%H:%M:%S") if rt.get("time") else "—"

    auto_pill = pill("已启用", "teal", dot=True) if enabled else pill("未启用", "slate")
    if enabled and not valid:
        auto_pill += " " + pill("Cron 无效", "red")
    sched_pill = pill("在线", "teal", dot=True) if sched_online else pill("未在线", "amber" if enabled else "slate")
    if inbox_running:
        inbox_pill = pill("运行中", "teal", dot=True)
    elif not inbox_enabled:
        inbox_pill = pill("已停用", "slate")
    else:
        inbox_pill = pill("未运行", "slate")
    wecom_pill = pill("在线", "teal", dot=True) if wecom_online else pill("离线", "slate")

    st.markdown(
        f"""
        <div class="sc-kicker">运行时与调度</div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;">
          <div class="sc-card-title">后台调度与心跳</div>
          {sched_pill}
        </div>
        <div class="sc-kv"><span class="k">自动扫描</span><span class="v">{auto_pill}</span></div>
            <div class="sc-kv"><span class="k">当前规则</span><span class="v"><code style="font-size:.78rem;padding:1px 5px;">{esc(cron)}</code> / {esc(scope_label)}</span></div>
        <div class="sc-kv"><span class="k">下次触发</span><span class="v">{esc(next_run_text)}</span></div>
        <div class="sc-kv"><span class="k">调度器心跳</span><span class="v">{esc(hb_time)}{hb_suffix}</span></div>
        <div class="sc-kv"><span class="k">收件箱监听</span><span class="v">{inbox_pill}</span></div>
        <div class="sc-kv"><span class="k">企业微信回调</span><span class="v">{wecom_pill}</span></div>
        <div class="sc-card-sub" style="margin-top:6px;">状态读取于 {esc(read_time)}；后台运行时由应用自动托管（幂等启动）。</div>
        """,
        unsafe_allow_html=True,
    )

    if read_err or runtime_svc is None:
        st.markdown(
            _warn_html(
                "运行时状态暂不可用",
                f"{read_err or '运行时模块尚未就绪'}；以上调度信息来自本地配置，手动扫描与配置保存不受影响。",
            ),
            unsafe_allow_html=True,
        )
    if disabled_by_env:
        st.markdown(
            _info_html(
                "后台运行时已停用",
                "环境变量 MATERIAL_HUB_DISABLE_RUNTIME=1 已关闭后台调度与收件箱监听；手动扫描与页面配置仍可使用。",
            ),
            unsafe_allow_html=True,
        )
    if enabled and not valid:
        st.markdown(
            _warn_html(
                "定时规则无效",
                f"{schedule_info.get('error') or 'Cron 表达式未通过校验'}。定时任务不会触发，请在下方重新设置并保存。",
            ),
            unsafe_allow_html=True,
        )
    if enabled and not sched_online and not disabled_by_env:
        st.markdown(
            _warn_html(
                "定时调度尚未在线",
                "已保存的定时规则处于启用状态，但调度器当前未在线；保存一次配置或刷新页面会重新尝试启动运行时。",
            ),
            unsafe_allow_html=True,
        )
    if not inbox_running and inbox_enabled and not disabled_by_env:
        st.caption("提示：本地收件箱监听当前未运行，可到「收件箱与微信」重新启用自动监听。")
    errs = rt.get("errors") if isinstance(rt.get("errors"), list) else []
    if errs:
        st.markdown(
            _warn_html("最近一次运行时启动告警", "；".join(str(e) for e in errs[:2])[:360]),
            unsafe_allow_html=True,
        )


# --------------------------------------------------------------------------- #
# 运行中任务：1 秒自动刷新
# --------------------------------------------------------------------------- #
@st.fragment(run_every="1s")
def _live_job_fragment(lib: Any, job_id: int) -> None:
    scanner, err = _load_module("app.services.scanner")
    if scanner is None:
        st.markdown(_warn_html("扫描服务尚未就绪", f"无法读取任务进度：{err}"), unsafe_allow_html=True)
        return
    try:
        job = scanner.get_job(lib, int(job_id))
    except Exception as exc:  # noqa: BLE001
        st.markdown(_warn_html("读取任务进度失败", f"{type(exc).__name__}: {exc}"), unsafe_allow_html=True)
        return
    if job is None:
        st.markdown(
            _warn_html("扫描任务不存在", f"任务 #{job_id} 可能已被清理，请刷新页面或重新发起扫描。"),
            unsafe_allow_html=True,
        )
        return
    if job.status in TERMINAL_STATUSES:
        # 任务结束：整页刷新一次，让卡片切换为「最近一次扫描结果」并更新历史与待复核计数。
        st.rerun(scope="app")
        return
    _render_live_job(lib, job, scanner)


def _render_live_job(lib: Any, job: Any, scanner: Any) -> None:
    stats = job.stats if isinstance(job.stats, dict) else {}
    stage = str(job.stage or JOB_STATUS_LABELS.get(job.status, job.status))
    progress = max(0.0, min(1.0, float(job.progress or 0.0)))
    pct = int(round(progress * 100))
    elapsed = _job_elapsed(job)
    elapsed_html = f" / 已运行 {esc(elapsed)}" if elapsed else ""
    with st.container(key="funnel_live"):
        st.markdown(
            f"""
            <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;">
              <div>
                <div class="sc-kicker">扫描进行中</div>
                <div class="sc-card-title">任务 #{job.id} / {esc(SCOPE_LABELS.get(job.scope, job.scope or '—'))}扫描
                  <span class="sc-card-sub" style="font-weight:400;">（{esc(_trigger_label(job))}）</span>
                </div>
                <div class="sc-card-sub">当前阶段：<b style="color:var(--sc-teal);">{esc(stage)}</b>{elapsed_html} / 页面每秒自动刷新</div>
              </div>
              <div>{status_pill_for_job(job.status)}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.progress(progress, text=f"{stage} / {pct}%")
        st.markdown(
            _stat_grid_html(
                [
                    ("已扫描", _as_int(stats.get("scanned")), ""),
                    ("符合规则", _as_int(stats.get("eligible")), ""),
                    ("候选入池", _as_int(stats.get("candidates")), "warn" if _as_int(stats.get("candidates")) else ""),
                    ("已入复核", _as_int(stats.get("review_created")), "good" if _as_int(stats.get("review_created")) else ""),
                    ("已隔离 / 丢弃", _as_int(stats.get("quarantined")), "bad" if _as_int(stats.get("quarantined")) else ""),
                    ("错误", _error_count(stats), "bad" if _error_count(stats) else ""),
                ]
            ),
            unsafe_allow_html=True,
        )
        st.markdown(
            f'<div class="sc-card-sub" style="margin-top:2px;">{esc(_stats_detail_text(stats, job))}</div>',
            unsafe_allow_html=True,
        )
        c1, c2, _ = st.columns([0.9, 3.2, 1.3], gap="small")
        with c1:
            cancel_clicked = st.button(
                "取消扫描",
                key=f"funnel_cancel_{job.id}",
                use_container_width=True,
                disabled=(job.status == "cancel_requested"),
            )
        with c2:
            if job.status == "cancel_requested":
                st.caption("已请求取消，正在等待当前文件 / 候选处理结束；不会中断正在写入的数据库事务。")
            elif job.status == "queued":
                st.caption("任务已排队，后台扫描进程正在启动；页面每秒自动刷新。")
            else:
                st.caption("取消会在当前文件 / 候选处理边界生效；已完成的部分不会回滚，原盘文件不受影响。")
        if cancel_clicked:
            try:
                scanner.request_cancel(lib, int(job.id))
            except Exception as exc:  # noqa: BLE001
                st.warning(f"取消请求未生效：{exc}")
            else:
                st.session_state["_funnel_watch_job"] = int(job.id)
                st.rerun(scope="app")


# --------------------------------------------------------------------------- #
# 最近一次扫描结果 / 历史详情
# --------------------------------------------------------------------------- #
def _render_last_result(lib: Any, job: Any, scanner: Any, scan_pending: int) -> None:
    stats = job.stats if isinstance(job.stats, dict) else {}
    status = str(job.status or "")
    status_label = JOB_STATUS_LABELS.get(status, status or "—")
    scanned = _as_int(stats.get("scanned"))
    eligible = _as_int(stats.get("eligible"))
    candidates = _as_int(stats.get("candidates"))
    created = _as_int(stats.get("review_created"))
    quarantined = _as_int(stats.get("quarantined"))
    when = _fmt_time(job.finished_at or job.updated_at or job.created_at)

    st.markdown(
        f"""
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;">
          <div>
            <div class="sc-kicker">最近一次扫描</div>
            <div class="sc-card-title">任务 #{job.id}
              <span class="sc-card-sub" style="font-weight:400;">{esc(SCOPE_LABELS.get(job.scope, job.scope or '—'))}扫描 / {esc(_trigger_label(job))} / {esc(when)}</span>
            </div>
          </div>
          <div>{status_pill_for_job(status)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if status == "failed":
        st.markdown(
            '<div class="sc-callout error" style="padding:9px 12px;margin:.35rem 0 .55rem 0;border-radius:11px;font-size:.8rem;line-height:1.65;">'
            '<div class="ico" style="width:23px;height:23px;font-size:.78rem;border-radius:8px;">!</div>'
            f'<div><strong style="font-size:.83rem;">扫描失败</strong>{esc(job.error or "未记录错误详情，请查看作业日志。")}</div></div>',
            unsafe_allow_html=True,
        )
    elif status == "cancelled":
        st.markdown(
            _info_html(
                "扫描已取消",
                "已完成部分的结果与复核记录保留；未处理的文件会在下次增量扫描时继续，原盘文件不受影响。",
            ),
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            f'<div class="sc-card-sub" style="margin:4px 0 2px 0;font-size:.86rem;color:var(--sc-text);">'
            f"扫描完成：共扫描 <b>{scanned}</b> 个文件，符合规则 <b>{eligible}</b> 个，候选入池 <b>{candidates}</b> 个，"
            f"新建复核 <b>{created}</b> 条，隔离 / 丢弃 <b>{quarantined}</b> 份。</div>",
            unsafe_allow_html=True,
        )

    st.markdown(
        _stat_grid_html(
            [
                ("已扫描", scanned, ""),
                ("符合规则", eligible, ""),
                ("候选入池", candidates, "warn" if candidates else ""),
                ("已入复核", created, "good" if created else ""),
                ("已隔离 / 丢弃", quarantined, "bad" if quarantined else ""),
                ("错误", _error_count(stats), "bad" if _error_count(stats) else ""),
            ]
        ),
        unsafe_allow_html=True,
    )
    st.markdown(
        f'<div class="sc-card-sub" style="margin-top:2px;">{esc(_stats_detail_text(stats, job))}</div>',
        unsafe_allow_html=True,
    )

    warnings = stats.get("warnings")
    if isinstance(warnings, list) and warnings:
        shown = "；".join(str(w) for w in warnings[:4])
        if len(warnings) > 4:
            shown += f"；… 共 {len(warnings)} 条"
        st.markdown(_warn_html(f"任务提示（{len(warnings)} 条）", shown), unsafe_allow_html=True)

    samples = stats.get("error_samples")
    if isinstance(samples, list) and samples:
        with st.expander(f"错误样例（{len(samples)} 条）", expanded=False):
            st.json(samples, expanded=False)

    c1, c2, _ = st.columns([1.3, 1.0, 2.2], gap="small")
    with c1:
        label = f"去人工复核台（{scan_pending} 条历史盘候选）" if scan_pending else "进入人工复核台"
        if st.button(
            label,
            key=f"funnel_result_review_{job.id}",
            type="primary" if (scan_pending or created) else "secondary",
            use_container_width=True,
        ):
            _go_review_scan(lib)
    with c2:
        if created:
            st.caption(f"本次新增 {created} 条复核记录，确认后才归档。")
        elif status == "completed":
            st.caption("本次没有新增复核记录。")

    if scanner is not None:
        try:
            log_path = scanner.scan_log_path(lib, job.id)
            if log_path and Path(log_path).exists():
                with st.expander("查看扫描日志位置", expanded=False):
                    st.code(str(log_path))
        except Exception:  # noqa: BLE001
            pass


def _render_job_detail(lib: Any, job: Any, scanner: Any) -> None:
    stats = job.stats if isinstance(job.stats, dict) else {}
    status = str(job.status or "")
    st.markdown(
        f'<div class="sc-card-sub" style="margin-bottom:4px;">任务 #{job.id} / {esc(JOB_STATUS_LABELS.get(status, status or "—"))} / 阶段：{esc(str(job.stage or "—"))} / 触发：{esc(_trigger_label(job))}</div>',
        unsafe_allow_html=True,
    )
    if job.error:
        st.markdown(
            '<div class="sc-callout error" style="padding:8px 11px;margin:.2rem 0 .55rem 0;border-radius:11px;font-size:.78rem;line-height:1.6;">'
            '<div class="ico" style="width:22px;height:22px;font-size:.78rem;border-radius:7px;">!</div>'
            f'<div><strong style="font-size:.8rem;">任务错误</strong>{esc(job.error)}</div></div>',
            unsafe_allow_html=True,
        )
    st.markdown(
        _stat_grid_html(
            [
                ("已扫描", _as_int(stats.get("scanned")), ""),
                ("符合规则", _as_int(stats.get("eligible")), ""),
                ("文件名命中", _as_int(stats.get("filename_hits")), ""),
                ("OCR 尝试", _as_int(stats.get("ocr_attempted")), ""),
                ("OCR 命中", _as_int(stats.get("ocr_hits")), ""),
                ("候选入池", _as_int(stats.get("candidates")), "warn" if _as_int(stats.get("candidates")) else ""),
                ("已分析", _as_int(stats.get("analyzed")), ""),
                ("已入复核", _as_int(stats.get("review_created")), "good" if _as_int(stats.get("review_created")) else ""),
                ("已隔离 / 丢弃", _as_int(stats.get("quarantined")), "bad" if _as_int(stats.get("quarantined")) else ""),
                ("跳过未变化", _as_int(stats.get("skipped_unchanged")), ""),
                ("跳过受保护", _as_int(stats.get("skipped_protected")), ""),
                ("跳过过滤", _as_int(stats.get("skipped_filtered")), ""),
                ("跳过重复", _as_int(stats.get("skipped_duplicate")), ""),
                ("跳过无命中", _as_int(stats.get("skipped_no_match")), ""),
                ("AI 调用", _as_int(stats.get("ai_calls")), ""),
                ("AI 降级", _as_int(stats.get("ai_degraded")), "warn" if _as_int(stats.get("ai_degraded")) else ""),
                ("错误", _error_count(stats), "bad" if _error_count(stats) else ""),
                ("遍历错误", _as_int(stats.get("walk_errors")), ""),
                ("耗时", _duration_text(stats, job), ""),
            ]
        ),
        unsafe_allow_html=True,
    )
    warnings = stats.get("warnings")
    if isinstance(warnings, list) and warnings:
        body = "；".join(str(w) for w in warnings[:8])
        if len(warnings) > 8:
            body += f"；… 共 {len(warnings)} 条"
        st.markdown(_warn_html(f"任务提示（{len(warnings)} 条）", body), unsafe_allow_html=True)
    samples = stats.get("error_samples")
    if isinstance(samples, list) and samples:
        st.markdown('<div class="sc-card-sub" style="margin-top:6px;">错误样例</div>', unsafe_allow_html=True)
        st.json(samples, expanded=False)
    meta_bits = [
        f"开始：{_fmt_time(job.started_at, '%Y-%m-%d %H:%M:%S')}",
        f"结束：{_fmt_time(job.finished_at, '%Y-%m-%d %H:%M:%S')}",
        f"PID：{job.pid if job.pid else '—'}",
    ]
    st.caption(" / ".join(meta_bits))
    if scanner is not None:
        try:
            log_path = scanner.scan_log_path(lib, job.id)
            if log_path and Path(log_path).exists():
                with st.expander("查看扫描日志位置", expanded=False):
                    st.code(str(log_path))
        except Exception:  # noqa: BLE001
            pass
    st.markdown('<div class="sc-card-sub" style="margin-top:6px;">原始 stats（JSON）</div>', unsafe_allow_html=True)
    st.json(stats, expanded=False)


# --------------------------------------------------------------------------- #
# 页面入口
# --------------------------------------------------------------------------- #
def render(lib: Any) -> None:
    _inject_css()
    scanner, scanner_err = _load_module("app.services.scanner")
    scheduler, _scheduler_err = _load_module("app.services.scheduler")
    runtime_svc, _runtime_err = _load_module("app.services.runtime")

    if st.session_state.pop("_funnel_reload", False):
        for key in CONFIG_WIDGET_KEYS:
            st.session_state.pop(key, None)

    saved_cfg = get_funnel_settings(lib)
    saved_whitelist = list(saved_cfg.get("whitelist") or [])
    counts = review_service.review_counts(lib)
    scan_pending = _as_int((counts.get("pending_by_source") or {}).get("scan"))
    total_pending = _as_int(counts.get("pending"))

    jobs: list[Any] = []
    jobs_err = ""
    if scanner is not None:
        try:
            jobs = scanner.list_jobs(lib, limit=12) or []
        except Exception as exc:  # noqa: BLE001
            jobs_err = f"{type(exc).__name__}: {exc}"
    running_count = 0
    if scanner is not None:
        try:
            running_count = _as_int(scanner.count_running(lib))
        except Exception:  # noqa: BLE001
            running_count = sum(1 for j in jobs if getattr(j, "status", "") in ACTIVE_STATUSES)
    active_job = next((j for j in jobs if getattr(j, "status", "") in ACTIVE_STATUSES), None)
    if active_job is None and running_count > 0 and scanner is not None:
        for status_name in ("running", "cancel_requested", "queued"):
            try:
                found = scanner.list_jobs(lib, limit=1, status=status_name) or []
            except Exception:  # noqa: BLE001
                found = []
            if found:
                active_job = found[0]
                break
    latest_job = jobs[0] if jobs else None

    schedule_info = _get_schedule_info(lib, scheduler, saved_cfg)
    runtime_status, runtime_read_err = _get_runtime_status(runtime_svc, lib)
    sched_on = bool(schedule_info.get("enabled"))
    sched_valid = bool(schedule_info.get("valid"))

    header_meta = (
        (pill("自动扫描 已启用", "teal", dot=True) if sched_on else pill("自动扫描 未启用", "slate"))
        + " "
        + pill(f"历史盘候选 {scan_pending} 条", "amber" if scan_pending else "slate")
    )
    if active_job is not None:
        header_meta += " " + pill(f"扫描中 / 任务 #{active_job.id}", "amber", dot=True)
    page_header(
        "SCAN FUNNEL / 历史盘漏斗",
        "让历史盘里的材料，自己浮出来",
        "只在您授权的白名单目录中只读遍历：先用规则、内容查重与本地文字识别做零成本筛选，再让 AI 只校验少量候选；"
        "候选统一进入人工复核台，确认后才复制归档。原文件永远留在原处。",
        header_meta,
    )

    if scanner is None:
        callout(
            "扫描服务尚未就绪",
            esc(f"无法导入扫描模块（{scanner_err}）。配置与说明仍可查看，但暂时无法开始扫描或读取作业历史。"),
            tone="warning",
            icon="!",
        )
    if sched_on and not sched_valid:
        callout(
            "已保存的定时规则无效",
            esc(
                f"{schedule_info.get('error') or 'Cron 表达式未通过校验'}。定时任务不会触发；请在下方重新设置 Cron 并保存。"
            ),
            tone="warning",
            icon="!",
        )

    # ---------- 概览指标 ----------
    saved_wl_checks = _inspect_entries(saved_whitelist, lib_root=lib.root, whitelist=True)
    wl_bad = sum(1 for _e, problem in saved_wl_checks if problem)
    wl_ok = len(saved_wl_checks) - wl_bad

    if latest_job is None:
        latest_value, latest_foot, latest_tone = "—", "尚无扫描记录", "slate"
    else:
        latest_status = str(latest_job.status or "")
        latest_value = JOB_STATUS_LABELS.get(latest_status, latest_status or "—")
        l_stats = latest_job.stats if isinstance(latest_job.stats, dict) else {}
        latest_foot = (
            f"{_fmt_time(latest_job.created_at, '%m-%d %H:%M')} / 扫描 {_as_int(l_stats.get('scanned'))}"
            f" / 候选 {_as_int(l_stats.get('candidates'))} / 复核 {_as_int(l_stats.get('review_created'))}"
        )
        latest_tone = (
            "red" if latest_status == "failed" else ("amber" if latest_status in ACTIVE_STATUSES else ("slate" if latest_status == "cancelled" else ""))
        )

    if sched_on:
        if sched_valid and schedule_info.get("next_run"):
            sched_foot = f"下次触发 {_fmt_next_run(schedule_info.get('next_run'))}"
        elif not sched_valid:
            sched_foot = "Cron 无效 / 请检查下方定时配置"
        else:
            sched_foot = "已启用，等待调度器计算下次触发时间"
        sched_tone = "teal" if sched_valid else "amber"
    else:
        sched_foot = f"当前规则 {schedule_info.get('cron') or '—'} / 未启用"
        sched_tone = "slate"

    if not saved_whitelist:
        wl_foot = "尚未配置 / 扫描不会访问任何目录"
        wl_tone = "amber"
    else:
        wl_foot = f"可用 {wl_ok} 个" + (f" / 需检查 {wl_bad} 个" if wl_bad else "")
        wl_tone = "amber" if wl_bad else ""

    metric_cards(
        [
            {
                "label": "待复核 / 历史盘候选",
                "value": scan_pending,
                "suffix": "条",
                "foot": f"全部来源待复核 {total_pending} 条",
                "icon": "◎",
                "tone": "amber" if scan_pending else "",
            },
            {
                "label": "定时自动扫描",
                "value": "已启用" if sched_on else "未启用",
                "foot": sched_foot,
                "icon": "◷",
                "tone": sched_tone,
            },
            {
                "label": "最近一次扫描",
                "value": latest_value,
                "foot": latest_foot,
                "icon": "⌕",
                "tone": latest_tone,
            },
            {
                "label": "白名单目录",
                "value": len(saved_whitelist),
                "suffix": "个",
                "foot": wl_foot,
                "icon": "▤",
                "tone": wl_tone,
            },
        ]
    )

    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
    st.markdown(
        '<div class="sc-callout plain" style="margin-top:6px;margin-bottom:10px;">'
        '<div class="ico">i</div><div><strong>原盘只读 · 只复制不移动 · 白名单外不访问</strong>'
        '先便宜后昂贵：规则过滤与本地 OCR 在前，AI 只校验少量候选；候选最终都要在人工复核台确认后才归档。'
        f'当前历史盘候选 {scan_pending} 条（全部来源待复核 {total_pending} 条）。</div></div>',
        unsafe_allow_html=True,
    )
    with st.expander("三层漏斗与安全边界｜先便宜后昂贵，原盘只读", expanded=False):
        _render_safety(lib, scan_pending, total_pending)

    # ---------- 配置 ----------
    st.markdown("<div style='height:4px'></div>", unsafe_allow_html=True)
    with st.expander("扫描设置｜白名单、定时与过滤条件", expanded=not bool(saved_whitelist)):
        _render_config(lib, saved_cfg, scheduler)

    # ---------- 立即扫描 + 运行时 ----------
    section_title(
        "立即扫描与运行时",
        "手动触发一次三层漏斗扫描；运行中的任务会自动刷新进度，完成后仍可在此查看结果。",
    )
    saved_wl_problems = [(e, p) for e, p in saved_wl_checks if p]
    live_wl_text = st.session_state.get("funnel_cfg_whitelist", "\n".join(saved_whitelist))
    live_wl = lines_from_textarea(live_wl_text)

    run_col, rt_col = st.columns([1.22, 1.0], gap="large")
    with run_col:
        with st.container(key="funnel_run"):
            st.markdown(
                '<div class="sc-kicker">手动运行</div>'
                '<div class="sc-card-title">立即扫描一遍</div>'
                '<div class="sc-card-sub" style="margin-bottom:8px;">按已保存的白名单与过滤条件执行一次三层漏斗；扫描作业在独立进程中运行，不阻塞页面。</div>',
                unsafe_allow_html=True,
            )
            run_scope = st.radio(
                "本次扫描范围",
                options=["incremental", "full"],
                index=1 if st.session_state.get("funnel_run_scope", "incremental") == "full" else 0,
                format_func=lambda value: "增量扫描（推荐）" if value == "incremental" else "全量重扫",
                horizontal=True,
                key="funnel_run_scope",
                help="增量：跳过上次扫描后未变化的文件；全量：重新评估所有非保护文件（已归档 / 已拒绝 / 已隔离仍不重复入队）。",
            )
            st.caption(
                "增量只处理新增或修改过的文件；全量会重新遍历白名单内全部文件，但不会重复入队已归档 / 已拒绝 / 已隔离的路径。"
                "调整格式 / 大小 / 时间 / 关键词等过滤条件后，如需重新评估旧的未命中文件，请选择「全量重扫」。"
            )

            start_disabled = False
            if scanner is None:
                start_disabled = True
                st.markdown(_warn_html("扫描服务尚未就绪", f"无法读取扫描模块：{scanner_err}"), unsafe_allow_html=True)
            elif active_job is not None:
                start_disabled = True
                st.markdown(
                    _warn_html(
                        "已有扫描任务在运行",
                        f"任务 #{active_job.id} 当前状态：{JOB_STATUS_LABELS.get(active_job.status, active_job.status)}。"
                        "请等待完成或先取消，避免重复扫描。",
                    ),
                    unsafe_allow_html=True,
                )
            elif not saved_whitelist:
                start_disabled = True
                st.markdown(
                    _warn_html(
                        "尚未保存白名单目录",
                        "空白名单可以保存，但扫描不会访问任何路径、也不会有结果。请先在上方白名单中填写目录并点击「保存配置」。",
                    ),
                    unsafe_allow_html=True,
                )
            else:
                if live_wl != saved_whitelist:
                    st.caption("提示：白名单有未保存的修改；本次扫描仍使用已保存的白名单，保存后新配置才会生效。")
                if saved_wl_problems:
                    st.markdown(
                        _warn_html(
                            "已保存的白名单存在不可用路径",
                            f"{len(saved_wl_problems)} 个白名单条目当前不存在、未匹配通配符或位于材料库内部；扫描时会自动跳过。",
                        ),
                        unsafe_allow_html=True,
                    )
            start_clicked = st.button(
                "立即扫描一遍",
                key="funnel_start_btn",
                type="primary",
                use_container_width=True,
                disabled=start_disabled,
            )
            if not start_disabled:
                st.caption(f"本次范围：{SCOPE_LABELS.get(run_scope, run_scope)}扫描；启动后可随时取消，原盘文件只读不改。")
            if start_clicked and not start_disabled and scanner is not None:
                try:
                    job = scanner.start_scan_job(lib, mode="manual", scope=run_scope, triggered_by="ui")
                except ScannerError as exc:
                    flash(
                        str(exc),
                        kind="warning",
                        title="暂时无法开始扫描",
                        detail=f"{exc}。如已有任务在运行，请等待完成或取消后再试；若刚修改过白名单，请先保存配置。",
                    )
                    st.rerun()
                except MaterialHubError as exc:
                    flash(str(exc), kind="error", title="无法开始扫描", detail=str(exc))
                    st.rerun()
                except Exception as exc:  # noqa: BLE001
                    flash(
                        f"{type(exc).__name__}: {exc}",
                        kind="error",
                        title="无法开始扫描",
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                    st.rerun()
                else:
                    st.session_state["_funnel_watch_job"] = int(job.id)
                    flash(
                        f"扫描任务 #{job.id} 已启动（{SCOPE_LABELS.get(run_scope, run_scope)}）。页面会自动刷新进度，可随时取消。",
                        kind="success",
                        title="已开始扫描",
                        detail=(
                            f"扫描任务 #{job.id} 已启动（{SCOPE_LABELS.get(run_scope, run_scope)}扫描）。"
                            "页面会自动刷新进度，可随时取消；原盘文件只读不改。"
                        ),
                    )
                    st.rerun()

    with rt_col:
        with st.container(key="funnel_runtime"):
            _render_runtime_panel(lib, runtime_status, runtime_read_err, schedule_info, runtime_svc)

    # ---------- 运行中实时进度 / 最近一次结果 ----------
    st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
    if active_job is not None:
        _live_job_fragment(lib, int(active_job.id))
    elif latest_job is not None:
        with st.container(key="funnel_result"):
            _render_last_result(lib, latest_job, scanner, scan_pending)
    else:
        st.caption("还没有扫描记录。配置白名单并保存后，点击上方「立即扫描一遍」开始第一次扫描。")

    # ---------- 作业历史 ----------
    section_title(
        "作业历史",
        "最近 12 次扫描任务；表格展示关键计数，展开任意任务可查看完整统计、告警与错误样例。",
    )
    if scanner is None:
        st.markdown(_warn_html("扫描服务尚未就绪", f"无法读取作业历史：{scanner_err}"), unsafe_allow_html=True)
    elif jobs_err:
        st.markdown(_warn_html("读取作业历史失败", jobs_err), unsafe_allow_html=True)
    elif not jobs:
        empty_state(
            "⌕",
            "还没有扫描作业",
            "配置白名单并保存后，点击「立即扫描一遍」；也可以启用定时调度，让系统在固定时间自动执行。",
        )
    else:
        rows: list[dict[str, Any]] = []
        for job in jobs:
            stt = job.stats if isinstance(job.stats, dict) else {}
            rows.append(
                {
                    "时间": _fmt_time(job.created_at, "%m-%d %H:%M"),
                    "触发": _trigger_label(job),
                    "范围": SCOPE_LABELS.get(job.scope, job.scope or "—"),
                    "状态": JOB_STATUS_LABELS.get(job.status, job.status),
                    "扫描": _as_int(stt.get("scanned")),
                    "候选": _as_int(stt.get("candidates")),
                    "复核": _as_int(stt.get("review_created")),
                    "隔离": _as_int(stt.get("quarantined")),
                    "错误": _error_count(stt),
                    "耗时": _duration_text(stt, job),
                }
            )
        df = pd.DataFrame(rows)
        with st.container(key="sc_table_funnel"):
            st.dataframe(df, hide_index=True, width="stretch", height=min(430, 44 + 36 * len(rows)))
        st.markdown(
            mobile_cards_html(
                (
                    f"{row['时间']} · {row['触发']} / {row['范围']}",
                    (
                        ("状态", row["状态"]),
                        ("扫描", row["扫描"]),
                        ("候选", row["候选"]),
                        ("复核", row["复核"]),
                        ("隔离", row["隔离"]),
                        ("错误", row["错误"]),
                        ("耗时", row["耗时"]),
                    ),
                )
                for row in rows
            ),
            unsafe_allow_html=True,
        )
        for job in jobs:
            stt = job.stats if isinstance(job.stats, dict) else {}
            status_label = JOB_STATUS_LABELS.get(job.status, job.status)
            title_line = (
                f"#{job.id} / {_fmt_time(job.created_at, '%m-%d %H:%M')} / {status_label}"
                f" / 扫描 {_as_int(stt.get('scanned'))} / 候选 {_as_int(stt.get('candidates'))}"
                f" / 复核 {_as_int(stt.get('review_created'))} / 隔离 {_as_int(stt.get('quarantined'))}"
            )
            if stt.get("errors") or stt.get("walk_errors"):
                title_line += f" / 错误 {_error_count(stt)}"
            with st.expander(title_line, expanded=False):
                _render_job_detail(lib, job, scanner)
