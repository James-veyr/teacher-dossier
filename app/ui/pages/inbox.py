"""收件箱与微信：本地收件箱（推荐零运维）与企业微信自动回调（可选）。

本地收件箱：
* 显示收件箱目录、watcher 运行 / 心跳 / 启用状态与文件列表；
* 「立即检查收件箱」调用 ``inbox.sweep_inbox``，逐项展示结果；
* 只读展示最近来自 inbox / wecom 的人工复核记录；
* 「打开收件箱文件夹」仅做本地容错打开。

企业微信：
* 配置只保存本机（settings + secrets.yaml），密钥字段为 password 型、永不回显；
* 展示回调 URL、cpolar / frp 穿透说明、启动命令与回调验证说明；
* 通过 runtime 心跳显示回调服务在线状态；页面不向企业微信发起任何网络请求。
"""

from __future__ import annotations

import base64
import importlib
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pandas as pd
import streamlit as st

from app.config import PROJECT_ROOT
from app.constants import (
    CATEGORY_BY_CODE,
    OWNERSHIP_LABELS,
    REVIEW_STATUS_LABELS,
    SUPPORTED_EXTENSIONS,
)
from app.services import review as review_service
from app.services.settings import (
    get_wecom_config,
    get_watcher_settings,
    save_wecom_config,
    set_watcher_enabled,
)
from app.ui.components import (
    callout,
    empty_state,
    esc,
    flash,
    go_to,
    human_size,
    metric_cards,
    page_header,
    pill,
    section_title,
    source_label,
)
from app.utils import now_dt

# --------------------------------------------------------------------------- #
# 常量与样式
# --------------------------------------------------------------------------- #
TAB_LOCAL = "本地收件箱 / 推荐零运维"
TAB_WECOM = "企业微信自动回调 / 可选"
TAB_LABELS: list[str] = [TAB_LOCAL, TAB_WECOM]
INBOX_TAB_KEY = "inbox_tab"

WECOM_WIDGET_KEYS: tuple[str, ...] = (
    "wecom_enabled",
    "wecom_corp_id",
    "wecom_agent_id",
    "wecom_callback_url",
    "wecom_token",
    "wecom_aes",
    "wecom_secret",
)

WECOM_LOCAL_BASE = "http://127.0.0.1:8787"
WECOM_CALLBACK_PATH = "/api/wecom/callback"
WECOM_HEALTH_PATH = "/healthz"
START_WECOM_SCRIPT = r".\scripts\start_wecom.ps1"
START_WECOM_PYTHON = "python -m app.services.wecom_server --host 127.0.0.1 --port 8787"

STATUS_TONES: dict[str, str] = {
    "pending": "amber",
    "archived": "teal",
    "rejected": "slate",
    "quarantined": "red",
}

#: process_inbox_file / sweep_inbox 返回的 status → (中文标签, 色调)
INBOX_STATUS_META: dict[str, tuple[str, str]] = {
    "created": ("已进入复核台", "teal"),
    "quarantined": ("已自动隔离", "amber"),
    "duplicate_archived": ("重复 / 已归档", "slate"),
    "duplicate_pending": ("重复 / 待复核", "slate"),
    "skipped_unchanged": ("未变化 / 跳过", "slate"),
    "skipped_unsupported": ("格式不支持", "amber"),
    "skipped_ignored": ("临时 / 隐藏文件", "slate"),
    "skipped_outside": ("不在收件箱", "slate"),
    "error": ("处理失败", "red"),
}

#: inbox_seen.status → 文件列表展示
SEEN_STATUS_LABELS: dict[str, str] = {
    "created": "已进入复核台",
    "quarantined": "已自动隔离",
    "duplicate_archived": "重复 / 已归档",
    "duplicate_pending": "重复 / 待复核",
    "skipped_unsupported": "格式不支持",
    "error": "处理失败",
}

HEARTBEAT_LABELS: dict[str, str] = {
    "running": "运行中",
    "idle": "空闲",
    "disabled": "已停用",
    "error": "异常",
    "stopped": "已停止",
}

INBOX_CSS = r"""
.st-key-inbox_local_status, .st-key-inbox_sweep_result,
.st-key-wecom_config, .st-key-wecom_status {
  background: var(--sc-sheet);
  border: 1px solid var(--sc-line);
  border-radius: 3px 13px 3px 3px;
  box-shadow: var(--sc-shadow);
  padding: 1.15rem 1.3rem 1.0rem 1.3rem;
}
.inbox-code {
  display: block;
  font-family: Consolas, "Cascadia Code", "Courier New", monospace;
  background: var(--sc-sheet-2);
  border: 1px solid var(--sc-line);
  border-radius: 2px;
  padding: 8px 10px;
  font-size: .79rem;
  line-height: 1.65;
  color: var(--sc-ink);
  white-space: pre-wrap;
  word-break: break-all;
  margin: 4px 0;
}
.inbox-step {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  padding: 9px 0;
  border-bottom: 1px dashed var(--sc-line-soft);
}
.inbox-step:last-child { border-bottom: none; padding-bottom: 2px; }
.inbox-step .num {
  flex: 0 0 24px;
  width: 24px;
  height: 24px;
  border-radius: 1px;
  border: 1px solid var(--sc-ink);
  background: var(--sc-sheet);
  color: var(--sc-ink);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: .78rem;
  font-weight: 600;
  font-family: var(--sc-num);
  margin-top: 1px;
}
.inbox-step .body { min-width: 0; flex: 1; color: var(--sc-text); font-size: .82rem; line-height: 1.72; }
.inbox-step .body b { color: var(--sc-ink); }
.inbox-step .body code, .inbox-help code {
  font-family: Consolas, "Cascadia Code", "Courier New", monospace;
  font-size: .78rem;
  background: var(--sc-sheet-2);
  border-radius: 2px;
  padding: 1px 5px;
}
.inbox-help { margin: 0; padding-left: 1.15rem; color: var(--sc-text); font-size: .8rem; line-height: 1.82; }
.inbox-help li { margin-bottom: 2px; }
.inbox-help li::marker { color: var(--sc-teal); }
@media (max-width: 1100px) {
  .inbox-step .body { font-size: .8rem; }
}
"""


def _inject_css() -> None:
    st.markdown(f"<style>{INBOX_CSS}</style>", unsafe_allow_html=True)


# --------------------------------------------------------------------------- #
# 通用小工具
# --------------------------------------------------------------------------- #
def _load_module(name: str) -> tuple[Any, str]:
    try:
        return importlib.import_module(name), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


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


def _age_text(value: Any) -> str:
    dt = _parse_dt(value)
    if dt is None:
        return ""
    try:
        seconds = max(0, int((now_dt() - dt).total_seconds()))
    except TypeError:
        return ""
    if seconds < 60:
        return f"{seconds} 秒前"
    if seconds < 3600:
        return f"{seconds // 60} 分钟前"
    if seconds < 86400:
        return f"{seconds // 3600} 小时前"
    return f"{seconds // 86400} 天前"


def _code_block(text: str) -> str:
    return f'<div class="inbox-code">{esc(text)}</div>'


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


def _get_runtime_status(runtime_svc: Any, lib: Any) -> tuple[dict[str, Any], str]:
    if runtime_svc is None:
        return {}, "运行时服务模块尚未就绪"
    try:
        data = runtime_svc.get_runtime_status(lib)
        return (data if isinstance(data, dict) else {}), ""
    except Exception as exc:  # noqa: BLE001
        return {}, f"{type(exc).__name__}: {exc}"


def _open_folder(path: Path) -> tuple[bool, str]:
    """容错打开本地文件夹；失败时返回错误文本，由页面提示手动复制路径。"""
    try:
        if not path.exists():
            return False, f"目录不存在：{path}"
        if os.name == "nt":
            starter = getattr(os, "startfile", None)
            if callable(starter):
                try:
                    starter(str(path))  # type: ignore[attr-defined]
                    return True, ""
                except Exception:  # noqa: BLE001 - 回退 explorer
                    pass
            subprocess.Popen(["explorer", str(path)])
            return True, ""
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
            return True, ""
        subprocess.Popen(["xdg-open", str(path)])
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


# --------------------------------------------------------------------------- #
# 收件箱文件扫描（只读）
# --------------------------------------------------------------------------- #
def _is_ignored_name(name: str) -> bool:
    lower = name.casefold()
    if name.startswith(".") or name.startswith("~$"):
        return True
    return lower.endswith((".tmp", ".part", ".crdownload", ".download"))


def _scan_inbox_files(lib: Any) -> list[dict[str, Any]]:
    """列出收件箱顶层可读文件及其 inbox_seen 状态；只读、不修改任何文件。"""
    items: list[dict[str, Any]] = []
    try:
        entries = sorted(lib.inbox_dir.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return items
    for p in entries:
        try:
            if not p.is_file():
                continue
            stt = p.stat()
        except OSError:
            continue
        if _is_ignored_name(p.name):
            continue
        ext = p.suffix.lower()
        seen: dict[str, Any] | None = None
        try:
            seen = review_service.inbox_seen_for(lib, p)
        except Exception:  # noqa: BLE001
            seen = None
        items.append(
            {
                "name": p.name,
                "path": str(p),
                "size": int(stt.st_size),
                "mtime": float(stt.st_mtime),
                "ext": ext,
                "supported": ext in SUPPORTED_EXTENSIONS,
                "seen_status": str((seen or {}).get("status") or ""),
                "review_id": (seen or {}).get("review_id"),
            }
        )
    return items


# --------------------------------------------------------------------------- #
# 本地收件箱 tab
# --------------------------------------------------------------------------- #
def _render_sweep_results(lib: Any) -> None:
    results = st.session_state.get("_inbox_sweep_results")
    if results is None:
        return
    results = list(results) if isinstance(results, (list, tuple)) else []
    swept_at = st.session_state.get("_inbox_sweep_at") or ""
    with st.container(key="inbox_sweep_result"):
        st.markdown(
            '<div class="sc-kicker">最近一次手动检查</div>'
            f'<div class="sc-card-title">收件箱检查结果 <span class="sc-card-sub" style="font-weight:400;">{esc(_fmt_time(swept_at, "%Y-%m-%d %H:%M:%S")) if swept_at else ""}</span></div>',
            unsafe_allow_html=True,
        )
        if not results:
            st.markdown(
                _info_html(
                    "没有需要处理的文件",
                    "收件箱里目前没有可处理的新文件（临时 / 隐藏文件会被忽略）。把文件拖入收件箱后再点一次「立即检查收件箱」，或启用自动监听。",
                ),
                unsafe_allow_html=True,
            )
            return
        counts = Counter(str(r.get("status") or "unknown") for r in results)
        parts: list[str] = []
        for key, label in (
            ("created", "进入复核台"),
            ("quarantined", "自动隔离"),
            ("duplicate_archived", "重复已归档"),
            ("duplicate_pending", "重复待复核"),
            ("skipped_unchanged", "未变化跳过"),
            ("skipped_unsupported", "格式不支持"),
            ("skipped_ignored", "临时文件跳过"),
            ("skipped_outside", "不在收件箱"),
            ("error", "失败"),
        ):
            if counts.get(key):
                parts.append(f"{label} {counts[key]} 个")
        summary = f"共检查 {len(results)} 个文件：" + "，".join(parts) + "。"
        tone = "error" if counts.get("error") and not (counts.get("created") or counts.get("quarantined")) else (
            "success" if counts.get("created") or counts.get("quarantined") else "info"
        )
        if tone == "error":
            callout("收件箱检查完成（有失败项）", esc(summary), tone="warning", icon="!")
        elif counts.get("error"):
            callout("收件箱检查完成", esc(summary), tone="warning", icon="!")
        else:
            callout("收件箱检查完成", esc(summary), tone="info" if tone == "info" else "plain", icon="i")

        rows_html: list[str] = []
        for r in results[:40]:
            status = str(r.get("status") or "unknown")
            label, pill_tone = INBOX_STATUS_META.get(status, (status or "未知", "slate"))
            name = Path(str(r.get("path") or "")).name or "未知文件"
            message = str(r.get("message") or "")
            rid = r.get("review_id")
            if rid:
                prefix = f"复核记录 #{rid}"
                message = message if message.startswith(prefix) else (f"{prefix} / {message}" if message else prefix)
            elif status == "created":
                message = message or "已生成待复核项，请到人工复核台确认。"
            rows_html.append(
                f"""<div class="sc-list-row">
                  <div class="sc-list-main">
                    <div class="sc-list-title" title="{esc(name)}">{esc(name)}</div>
                    <div class="sc-list-meta">{esc(message or "—")}</div>
                  </div>
                  <div class="sc-list-side">{pill(label, pill_tone)}</div>
                </div>"""
            )
        st.markdown(f'<div class="sc-list">{"".join(rows_html)}</div>', unsafe_allow_html=True)

        new_ids: list[int] = []
        for r in results:
            if r.get("status") == "created" and r.get("review_id") is not None:
                try:
                    new_ids.append(int(r["review_id"]))
                except (TypeError, ValueError):
                    continue
        if new_ids:
            b1, b2 = st.columns([1.4, 2.6], gap="small")
            with b1:
                if st.button(
                    f"去人工复核台核对（{len(new_ids)} 条新记录）",
                    key="inbox_sweep_go_review",
                    type="primary",
                    use_container_width=True,
                ):
                    st.session_state["review_selected"] = new_ids[0]
                    go_to("review")
            with b2:
                st.caption("复核记录需人工确认归属与字段后才会写入标准底库；收件箱原件仍留在原处。")


def _render_file_list(lib: Any, files: list[dict[str, Any]]) -> None:
    if not files:
        return
    supported = [f for f in files if f["supported"]]
    unsupported = [f for f in files if not f["supported"]]
    with st.expander(
        f"收件箱内文件 / {len(files)} 个（可处理 {len(supported)} 个）",
        expanded=False,
    ):
        rows = []
        for f in files:
            if not f["supported"]:
                state = "不支持的格式 / 不会读取"
            elif f["seen_status"]:
                state = SEEN_STATUS_LABELS.get(f["seen_status"], f["seen_status"])
            else:
                state = "待处理"
            try:
                mtime_text = datetime.fromtimestamp(f["mtime"]).strftime("%Y-%m-%d %H:%M")
            except (OverflowError, OSError, ValueError):
                mtime_text = "—"
            rows.append(
                {
                    "文件名": f["name"],
                    "大小": human_size(f["size"]),
                    "修改时间": mtime_text,
                    "处理状态": state,
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=min(360, 44 + 34 * len(rows)))
        note_bits = ["同一路径且大小 / 修改时间未变化的文件不会重复处理（幂等）。"]
        if unsupported:
            note_bits.append(f"另有 {len(unsupported)} 个不支持的文件保留原处、不会被读取。")
        note_bits.append("旧版 .doc / .xls 请先另存为 DOCX / XLSX。")
        st.caption(" ".join(note_bits))


def _render_local_tab(lib: Any, ctx: dict[str, Any]) -> None:
    inbox_mod = ctx["inbox_mod"]
    inbox_err = ctx["inbox_err"]
    runtime_svc = ctx["runtime_svc"]
    files = ctx["inbox_files"]
    supported = [f for f in files if f["supported"]]
    total_size = sum(int(f["size"]) for f in supported)
    reviews = ctx["reviews"]
    n_inbox = sum(1 for r in reviews if r.source_type == "inbox")
    n_wecom = sum(1 for r in reviews if r.source_type == "wecom")
    pending_here = ctx["pending_here"]
    total_pending = ctx["total_pending"]
    watcher_enabled = ctx["watcher_enabled"]
    watcher_running = ctx["watcher_running"]
    inbox_hb = ctx["inbox_hb"]
    watcher_info = ctx["watcher_info"]
    disabled_by_env = ctx["disabled_by_env"]
    inbox_dir: Path = lib.inbox_dir

    # 处理失败（error）的文件在未变化时允许重试，因此不计入「已处理」。
    seen_count = sum(1 for f in supported if f["seen_status"] and f["seen_status"] != "error")
    hb_status = str(inbox_hb.get("status") or "") if isinstance(inbox_hb, dict) else ""
    hb_time = _fmt_time(inbox_hb.get("updated_at"), "%m-%d %H:%M:%S") if inbox_hb else "尚无心跳"
    hb_age = _age_text(inbox_hb.get("updated_at")) if inbox_hb else ""
    hb_text = f"{hb_time}（{hb_age}）" if hb_age else hb_time
    pending_watcher = _as_int(watcher_info.get("pending"))
    last_error = str(watcher_info.get("last_error") or "")

    metric_cards(
        [
            {
                "label": "收件箱内文件",
                "value": len(supported),
                "suffix": "份",
                "foot": (
                    f"共 {human_size(total_size)} / 已处理 {seen_count} 份 / 待处理 {len(supported) - seen_count} 份"
                    if supported
                    else "收件箱为空，可直接拖入文件"
                ),
                "icon": "✉",
                "tone": "amber" if supported else "",
            },
            {
                "label": "收件箱自动监听",
                "value": "运行中" if watcher_running else ("已停用" if not watcher_enabled else "未运行"),
                "foot": (
                    f"心跳 {_fmt_time(inbox_hb.get('updated_at'), '%H:%M:%S')}"
                    if watcher_running and inbox_hb
                    else (
                        "已在下方停用自动监听 / 仍可手动检查"
                        if not watcher_enabled
                        else ("已启用 / 后台运行时被环境变量关闭" if disabled_by_env else "已启用但监听进程未在线 / 查看下方提示")
                    )
                ),
                "icon": "◉",
                "tone": "teal" if watcher_running else "slate",
            },
            {
                "label": "最近收件复核",
                "value": len(reviews),
                "suffix": "条",
                "foot": f"本地收件箱 {n_inbox} 条 / 企业微信 {n_wecom} 条",
                "icon": "◎",
                "tone": "blue",
            },
            {
                "label": "收件通道待复核",
                "value": pending_here,
                "suffix": "条",
                "foot": f"人工确认后才写入底库 / 全部来源待复核 {total_pending} 条",
                "icon": "!",
                "tone": "amber" if pending_here else "",
            },
        ]
    )
    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
    section_title(
        "本地收件箱",
        "把文件放进 00_待分类收件箱：系统只复制、不改动原件；自动监听与手动检查共用同一套幂等处理。",
    )

    if inbox_mod is None:
        callout(
            "收件箱服务尚未就绪",
            esc(f"无法导入收件箱模块（{inbox_err}）。页面仍可查看目录说明，但暂时无法自动或手动检查收件箱。"),
            tone="warning",
            icon="!",
        )

    left, right = st.columns([1.42, 1.0], gap="large")
    with left:
        sweep_clicked = False
        open_clicked = False
        toggle_value = watcher_enabled
        with st.container(key="inbox_local_status"):
            st.markdown(
                '<div class="sc-kicker">本地收件箱</div>'
                '<div class="sc-card-title">收件箱目录与监听状态</div>'
                '<div class="sc-card-sub" style="margin:2px 0 7px 0;">手机微信「文件传输助手」收到的文件，或任何手动整理的材料，都可以直接拖进这个文件夹。</div>'
                '<div class="sc-card-sub" style="margin:0 0 2px 0;">收件箱目录</div>'
                + _code_block(str(inbox_dir)),
                unsafe_allow_html=True,
            )

            enabled_pill = pill("已启用", "teal") if watcher_enabled else pill("已停用", "slate")
            if watcher_running:
                running_pill = pill("运行中", "teal", dot=True)
            elif not watcher_enabled:
                running_pill = pill("已停用", "slate")
            else:
                running_pill = pill("未运行", "amber")
            hb_label = HEARTBEAT_LABELS.get(hb_status, hb_status) if hb_status else ""
            kv_rows = [
                f'<div class="sc-kv"><span class="k">启用状态</span><span class="v">{enabled_pill}</span></div>',
                f'<div class="sc-kv"><span class="k">监听进程</span><span class="v">{running_pill}</span></div>',
                f'<div class="sc-kv"><span class="k">最近心跳</span><span class="v">{esc(hb_text)}{f" / {esc(hb_label)}" if hb_label else ""}</span></div>',
                f'<div class="sc-kv"><span class="k">监听队列</span><span class="v">{pending_watcher} 个待稳定文件</span></div>',
                f'<div class="sc-kv"><span class="k">已登记处理</span><span class="v">{seen_count} 份（当前仍在收件箱）</span></div>',
            ]
            st.markdown("".join(kv_rows), unsafe_allow_html=True)

            if disabled_by_env:
                st.markdown(
                    _info_html(
                        "后台运行时已停用",
                        "环境变量 MATERIAL_HUB_DISABLE_RUNTIME=1 已关闭自动监听；「立即检查收件箱」仍可手动处理，结果不受影响。",
                    ),
                    unsafe_allow_html=True,
                )
            elif watcher_enabled and not watcher_running:
                st.markdown(
                    _warn_html(
                        "自动监听当前未运行",
                        "可切换下方「启用自动监听」开关重新启动运行时，或先用「立即检查收件箱」手动处理。"
                        + (f"最近错误：{last_error}" if last_error else ""),
                    ),
                    unsafe_allow_html=True,
                )
            elif not watcher_enabled:
                st.markdown(
                    _info_html(
                        "自动监听已停用",
                        "收件箱中的新文件不会自动处理；仍可随时点击「立即检查收件箱」手动检查。",
                    ),
                    unsafe_allow_html=True,
                )
            if last_error and not (watcher_enabled and not watcher_running):
                st.caption(f"最近一次监听错误：{last_error}")

            toggle_value = st.toggle(
                "启用自动监听（新文件写入稳定后自动识别）",
                value=watcher_enabled,
                key="inbox_watcher_enabled",
                help="切换后会立即保存并刷新后台运行时。关闭只影响自动监听，不影响手动检查。",
            )
            b1, b2 = st.columns(2, gap="small")
            with b1:
                sweep_clicked = st.button(
                    "立即检查收件箱",
                    key="inbox_sweep_btn",
                    type="primary",
                    use_container_width=True,
                    disabled=(inbox_mod is None),
                )
            with b2:
                open_clicked = st.button("打开收件箱文件夹", key="inbox_open_folder_btn", use_container_width=True)
            st.caption("「立即检查收件箱」只处理收件箱顶层文件；支持 PDF / 图片 / DOCX / XLSX / TXT，处理结果会在下方逐项列出。")

        # ----- 处理交互 -----
        if toggle_value != watcher_enabled:
            try:
                set_watcher_enabled(lib, bool(toggle_value))
            except Exception as exc:  # noqa: BLE001
                flash(str(exc), kind="error", title="自动监听开关未保存", detail=f"{type(exc).__name__}: {exc}")
                st.rerun()
            runtime_note = ""
            if runtime_svc is not None:
                try:
                    runtime_svc.ensure_runtime(lib)
                except Exception as exc:  # noqa: BLE001
                    runtime_note = f"运行时刷新失败：{type(exc).__name__}: {exc}"
            if disabled_by_env:
                detail = "设置已保存；后台运行时被环境变量 MATERIAL_HUB_DISABLE_RUNTIME=1 关闭，在正常启动应用后会生效。"
            elif toggle_value:
                detail = "自动监听已启用，后台 watcher 正在启动（稍候刷新即可看到心跳）。" + (
                    f" {runtime_note}" if runtime_note else ""
                )
            else:
                detail = "自动监听已停用；收件箱中的文件仍可通过「立即检查收件箱」手动处理。" + (
                    f" {runtime_note}" if runtime_note else ""
                )
            flash(
                "自动监听已启用" if toggle_value else "自动监听已停用",
                kind="success" if not runtime_note else "warning",
                title="自动监听已启用" if toggle_value else "自动监听已停用",
                detail=detail,
            )
            st.rerun()

        if open_clicked:
            ok, err = _open_folder(inbox_dir)
            if not ok:
                st.warning(f"无法自动打开收件箱文件夹：{err}。请手动复制路径：{inbox_dir}")

        if sweep_clicked and inbox_mod is not None:
            try:
                with st.spinner("正在检查收件箱并识别新文件…"):
                    results = inbox_mod.sweep_inbox(lib) or []
            except Exception as exc:  # noqa: BLE001
                flash(
                    f"{type(exc).__name__}: {exc}",
                    kind="error",
                    title="检查收件箱失败",
                    detail=f"{type(exc).__name__}: {exc}。收件箱中的文件不会被改动，可稍后重试。",
                )
                st.rerun()
            else:
                results = list(results)
                st.session_state["_inbox_sweep_results"] = results
                st.session_state["_inbox_sweep_at"] = now_dt().isoformat(timespec="seconds")
                counts = Counter(str(r.get("status") or "unknown") for r in results)
                if not results:
                    summary = "收件箱里目前没有待处理的新文件。"
                else:
                    bits: list[str] = []
                    for key, label in (
                        ("created", "进入复核台"),
                        ("quarantined", "自动隔离"),
                        ("duplicate_archived", "重复已归档"),
                        ("duplicate_pending", "重复待复核"),
                        ("skipped_unchanged", "未变化跳过"),
                        ("skipped_unsupported", "格式不支持"),
                        ("error", "失败"),
                    ):
                        if counts.get(key):
                            bits.append(f"{label} {counts[key]} 个")
                    summary = f"共检查 {len(results)} 个文件：" + "，".join(bits) + "。"
                error_n = counts.get("error", 0)
                has_new = bool(counts.get("created") or counts.get("quarantined"))
                flash(
                    "收件箱检查完成",
                    kind="warning" if error_n else ("success" if has_new else "info"),
                    title="收件箱检查完成（有失败项）" if error_n else "收件箱检查完成",
                    detail=summary + ("" if not results else " 逐项结果见下方「收件箱检查结果」。"),
                )
                st.rerun()

    with right:
        st.markdown(
            f"""
            <div class="sc-card">
              <div class="sc-kicker">投递方法</div>
              <div class="sc-card-title">三步投递，原件不动</div>
              <div class="sc-card-sub" style="margin:4px 0 4px 0;">零运维、不依赖公网或企业微信；适合手机收文件后随手整理。</div>
              <div class="inbox-step"><span class="num">1</span><div class="body"><b>把材料放进收件箱。</b>手机微信「文件传输助手」接收后拖入上方目录，或直接复制 / 拖拽 PDF、图片、DOCX、XLSX、TXT 文件。</div></div>
              <div class="inbox-step"><span class="num">2</span><div class="body"><b>自动监听或手动检查。</b>开启自动监听后，新文件写完并稳定即处理；也可以随时点击「立即检查收件箱」。</div></div>
              <div class="inbox-step"><span class="num">3</span><div class="body"><b>去人工复核台确认。</b>系统先算 MD5 去重，再复制到暂存区解析 / OCR；结果进入人工复核台，确认后才写入 12 类标准底库。</div></div>
              <div style="display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 8px 0;">
                {pill("PDF", "red")}{pill("JPG / PNG / BMP / TIFF / WEBP", "teal")}{pill("DOCX", "blue")}{pill("XLSX / XLSM", "teal")}{pill("TXT / MD", "slate")}
              </div>
              <ul class="inbox-help">
                <li><b>不移动原件：</b>收件箱里的文件保留在原处；底库保存的是副本，您可稍后自行整理收件箱。</li>
                <li><b>幂等防重复：</b>同一路径且大小 / 修改时间未变的文件只处理一次；内容相同（MD5）已归档或待复核会自动跳过。</li>
                <li><b>只处理顶层文件：</b>临时文件（<code>~$</code>、<code>.tmp</code>、<code>.part</code>）与隐藏文件会被忽略；旧版 <code>.doc / .xls</code> 请先另存为 DOCX / XLSX。</li>
              </ul>
            </div>
            """,
            unsafe_allow_html=True,
        )

    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
    _render_sweep_results(lib)
    _render_file_list(lib, files)


# --------------------------------------------------------------------------- #
# 企业微信 tab
# --------------------------------------------------------------------------- #
def _is_loopback_url(url: str) -> bool:
    text = str(url or "").strip()
    if not text:
        return False
    try:
        host = (urlparse(text).hostname or "").strip().lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def _wecom_config_problems(cfg: dict[str, Any], *, enabled: bool, wecom_mod: Any) -> list[str]:
    """保存前的本地校验（与 wecom.validate_wecom_config 对齐，不发起任何网络请求）。"""
    errors: list[str] = []
    url = str(cfg.get("callback_url") or "").strip()
    if url and not url.lower().startswith(("http://", "https://")):
        errors.append("回调 URL 需以 http:// 或 https:// 开头")
    if not enabled:
        return list(dict.fromkeys(errors))
    if not url:
        errors.append("缺少公网回调 URL")
    validator = getattr(wecom_mod, "validate_wecom_config", None) if wecom_mod is not None else None
    if callable(validator):
        try:
            errors.extend([str(e) for e in (validator(cfg, require_notify=True) or [])])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"企业微信配置校验失败：{type(exc).__name__}: {exc}")
    else:
        if not str(cfg.get("corp_id") or "").strip():
            errors.append("缺少企业 ID（corp_id）")
        if not str(cfg.get("token") or "").strip():
            errors.append("缺少回调 Token")
        aes = str(cfg.get("encoding_aes_key") or "").strip()
        if not aes:
            errors.append("缺少 EncodingAESKey（43 位）")
        else:
            try:
                raw = base64.b64decode(aes + "=", validate=True)
                if len(aes) != 43 or len(raw) != 32:
                    raise ValueError("bad key length")
            except Exception:  # noqa: BLE001
                errors.append("EncodingAESKey 需为 43 位 Base64 字符（解码后 32 字节）")
        if not str(cfg.get("corp_secret") or "").strip():
            errors.append("缺少应用 Secret（corp_secret）")
        if not str(cfg.get("agent_id") or "").strip():
            errors.append("缺少应用 AgentID（agent_id）")
    return list(dict.fromkeys(errors))


def _wecom_steps_html() -> str:
    return f"""
    <div class="sc-card" style="margin-bottom:12px;">
      <div class="sc-kicker">四步接入企业微信</div>
      <div class="sc-card-title">还没有启用企业微信自动回调</div>
      <div class="sc-card-sub" style="margin:4px 0 6px 0;">本地收件箱不需要任何配置；只有当您希望“在微信里直接发文件给师材”时，才需要完成下面四步。回调服务独立运行，未启动不会影响本地收件箱与其他功能。</div>
      <div class="inbox-step"><span class="num">1</span><div class="body"><b>创建自建应用。</b>企业微信管理后台 → 应用管理 → 自建 → 创建应用，记录 <b>CorpID</b>（我的企业）、<b>AgentID</b> 与 <b>CorpSecret</b>；在「我的企业 → 微信插件」中启用，成员就能在微信里直接给应用发图片 / PDF / 文件。</div></div>
      <div class="inbox-step"><span class="num">2</span><div class="body"><b>内网穿透到本机 8787。</b>用 cpolar / frp 把公网 HTTPS 地址映射到本机 <code>http://127.0.0.1:8787</code>，再把公网地址加上 <code>/api/wecom/callback</code> 填入下方「公网回调 URL」（例如 <code>https://你的域名/api/wecom/callback</code>）。</div></div>
      <div class="inbox-step"><span class="num">3</span><div class="body"><b>配置接收消息 API。</b>在自建应用的「接收消息 → 设置 API 接收」中填写与下方一致的 URL、Token、EncodingAESKey。点保存时企业微信会立即发起 GET 验证，因此请先完成第 4 步、让回调服务在线。</div></div>
      <div class="inbox-step"><span class="num">4</span><div class="body"><b>启动回调服务并测试。</b>在项目根目录运行 {_code_block(START_WECOM_SCRIPT)} 或 {_code_block(START_WECOM_PYTHON)} 看到「回调服务在线」后，用微信给应用发 PDF / 图片 / 文件；文件会进入收件箱与人工复核台，系统不会移动或修改原始文件。</div></div>
      <div class="sc-card-sub" style="margin-top:8px;">本页面只保存本地配置，<b>不会</b>主动连接企业微信或向任何外部地址发请求；只有您启动回调服务并完成穿透后，企业微信才会主动请求您配置的公网回调 URL。</div>
    </div>
    """


def _wecom_commands_html(lib: Any) -> str:
    script_path = PROJECT_ROOT / "scripts" / "start_wecom.ps1"
    log_path = lib.logs_dir / "wecom_server.log"
    script_note = "" if script_path.exists() else '<div class="sc-card-sub" style="margin:-1px 0 4px 0;">未找到 scripts/start_wecom.ps1，请直接使用下方方式二。</div>'
    return f"""
    <div class="sc-card" style="margin-top:12px;">
      <div class="sc-kicker">启动回调服务</div>
      <div class="sc-card-title">启动回调服务（独立进程）</div>
      <div class="sc-card-sub" style="margin:4px 0 8px 0;">在项目根目录执行（任选其一）。服务只监听 <code>127.0.0.1:8787</code>；公网访问请通过 cpolar / frp 穿透，切勿直接把 8787 暴露到公网。</div>
      <div class="sc-card-sub" style="margin:3px 0 1px 0;">方式一 / PowerShell 脚本（推荐）</div>
      {_code_block(START_WECOM_SCRIPT)}{script_note}
      <div class="sc-card-sub" style="margin:8px 0 1px 0;">方式二 / 直接运行 Python 模块</div>
      {_code_block(START_WECOM_PYTHON)}
      <div class="sc-card-sub" style="margin-top:8px;line-height:1.8;">
        回调路径：<code>/api/wecom/callback</code> / 健康检查：<code>/healthz</code><br/>
        日志文件：{esc(str(log_path))}
      </div>
      <div style="border-top:1px dashed var(--sc-line);margin-top:10px;padding-top:8px;">
        <div class="sc-card-sub" style="line-height:1.8;">
          <b style="color:var(--sc-ink);">验证说明：</b>企业微信保存「接收消息 → 设置 API 接收」时会向回调 URL 发起 GET 校验（携带 <code>msg_signature</code> / <code>timestamp</code> / <code>nonce</code> / <code>echostr</code>），回调服务校验签名并解密后原样返回 <code>echostr</code>。请确认：① 公网 URL 经 cpolar / frp 已穿透到本机 <code>127.0.0.1:8787</code>；② 回调服务在线且路径以 <code>/api/wecom/callback</code> 结尾；③ 下方 Token / EncodingAESKey / CorpID 与企微后台一致。
        </div>
      </div>
    </div>
    """


def _render_wecom_tab(lib: Any, ctx: dict[str, Any]) -> None:
    if st.session_state.pop("_wecom_reload", False):
        for key in WECOM_WIDGET_KEYS:
            st.session_state.pop(key, None)

    cfg = ctx["wecom_cfg"]
    rt = ctx["runtime"]
    wecom_mod = ctx["wecom_mod"]
    wecom_server_mod = ctx["wecom_server_mod"]
    wecom_block = rt.get("wecom") if isinstance(rt.get("wecom"), dict) else {}
    wecom_hb = ctx["wecom_hb"]
    wecom_online = ctx["wecom_online"]
    notify_ready = bool(wecom_block.get("notify_ready"))
    enabled_saved = bool(cfg.get("enabled"))
    callback_saved = str(cfg.get("callback_url") or "").strip()
    disabled_by_env = ctx["disabled_by_env"]

    token_saved = bool(str(cfg.get("token") or "").strip())
    aes_saved = bool(str(cfg.get("encoding_aes_key") or "").strip())
    secret_saved = bool(str(cfg.get("corp_secret") or "").strip())

    # 已保存配置的完整度（不要求 enabled，供步骤 / 状态卡展示）
    saved_errors = _wecom_config_problems(cfg, enabled=True, wecom_mod=wecom_mod)
    wecom_ready = enabled_saved and not saved_errors

    if wecom_ready:
        if wecom_online:
            callout(
                "企业微信回调已就绪，服务在线",
                "配置已启用且校验通过，回调服务心跳正常。可以到企业微信后台保存「接收消息 API」完成 URL 验证，或直接用微信给应用发送图片 / PDF / 文件测试；处理结果会进入人工复核台。",
                tone="info",
                icon="✓",
            )
        else:
            callout(
                "企业微信配置已就绪，等待启动回调服务",
                "配置已启用且校验通过，但尚未检测到回调服务心跳。请在右侧按命令启动独立进程（或点击「启动回调服务」），心跳出现后再到企业微信后台保存或发送消息测试。未启动不会影响本地收件箱。",
                tone="plain",
                icon="i",
            )
        if _is_loopback_url(callback_saved):
            st.markdown(
                _warn_html(
                    "回调 URL 仍指向本机回环地址",
                    "企业微信服务器无法访问 127.0.0.1 / localhost。请把 cpolar / frp 映射得到的公网 HTTPS 地址填入「公网回调 URL」并重新保存（路径仍以 /api/wecom/callback 结尾）。",
                ),
                unsafe_allow_html=True,
            )
    else:
        if enabled_saved and saved_errors:
            st.markdown(
                _warn_html(
                    "企业微信已标记启用，但配置尚未通过校验",
                    "；".join(saved_errors) + "。请先补全并保存下方配置；未通过校验前回调服务会拒绝请求。",
                ),
                unsafe_allow_html=True,
            )
        st.markdown(_wecom_steps_html(), unsafe_allow_html=True)

    left, right = st.columns([1.37, 1.0], gap="large")
    with left:
        with st.container(key="wecom_config"):
            st.markdown(
                '<div class="sc-kicker">企业微信配置</div>'
                '<div class="sc-card-title">企业微信回调配置</div>'
                '<div class="sc-card-sub" style="margin:2px 0 6px 0;">只保存到本机数据库与 <code>config/secrets.yaml</code>；密钥不回显、不发送到任何地方。</div>',
                unsafe_allow_html=True,
            )
            enabled_input = st.toggle(
                "启用企业微信自动回调",
                value=enabled_saved,
                key="wecom_enabled",
                help="启用并通过校验后，回调服务收到企业微信消息才会下载素材并送入人工复核台；关闭时服务不会处理消息。",
            )
            c1, c2 = st.columns([1.45, 1.0], gap="medium")
            with c1:
                corp_input = st.text_input(
                    "企业 ID（CorpID）",
                    value=str(cfg.get("corp_id") or ""),
                    key="wecom_corp_id",
                    placeholder="wwxxxxxxxxxxxxxxxx",
                    help="企业微信管理后台「我的企业 → 企业信息」中的企业 ID。",
                )
            with c2:
                agent_input = st.text_input(
                    "应用 AgentID",
                    value=str(cfg.get("agent_id") or ""),
                    key="wecom_agent_id",
                    placeholder="例如 1000002",
                    help="自建应用的 AgentId（应用管理 → 自建应用）。用于发送处理结果通知。",
                )
            callback_input = st.text_input(
                "公网回调 URL",
                value=callback_saved,
                key="wecom_callback_url",
                placeholder="https://<cpolar 或 frp 公网地址>/api/wecom/callback",
                help="企业微信回调必须公网可达：用 cpolar / frp 把公网 HTTPS 地址穿透到本机 127.0.0.1:8787，并在后面加上 /api/wecom/callback。",
            )
            st.caption("回调 URL 路径应为 `/api/wecom/callback`；本机回调服务仅监听 `127.0.0.1:8787`。")
            token_input = st.text_input(
                "回调 Token",
                value="",
                type="password",
                key="wecom_token",
                placeholder="已保存（留空不改）" if token_saved else "请输入企业微信后台的 Token",
                help="企业微信「接收消息 API」配置中的 Token；保存后不回显，留空保存会保留原值。",
            )
            aes_input = st.text_input(
                "EncodingAESKey（43 位）",
                value="",
                type="password",
                key="wecom_aes",
                placeholder="已保存（留空不改）" if aes_saved else "请输入 43 位 EncodingAESKey",
                help="企业微信「接收消息 API」配置中的 EncodingAESKey（43 位）；保存后不回显，留空保存会保留原值。",
            )
            secret_input = st.text_input(
                "应用 Secret（CorpSecret）",
                value="",
                type="password",
                key="wecom_secret",
                placeholder="已保存（留空不改）" if secret_saved else "请输入自建应用的 CorpSecret",
                help="用于获取 access_token、下载素材与发送结果通知；保存后不回显，留空保存会保留原值。",
            )
            secret_pills = (
                pill("Token 已保存" if token_saved else "Token 未配置", "teal" if token_saved else "amber")
                + " "
                + pill("EncodingAESKey 已保存" if aes_saved else "EncodingAESKey 未配置", "teal" if aes_saved else "amber")
                + " "
                + pill("CorpSecret 已保存" if secret_saved else "CorpSecret 未配置", "teal" if secret_saved else "amber")
            )
            st.markdown(
                f'<div style="display:flex;flex-wrap:wrap;gap:6px;margin:2px 0 5px 0;">{secret_pills}</div>'
                '<div class="sc-card-sub">已保存的密钥不会在页面回显；留空保存将保留原值，填入新值会覆盖。替换密钥或 CorpID 后请重启回调服务。</div>',
                unsafe_allow_html=True,
            )
            if enabled_input and _is_loopback_url(callback_input):
                st.markdown(
                    _warn_html(
                        "回调 URL 指向本机回环地址",
                        "企业微信服务器无法访问 127.0.0.1 / localhost；请填写 cpolar / frp 映射后的公网 HTTPS 地址（仍以 /api/wecom/callback 结尾）。",
                    ),
                    unsafe_allow_html=True,
                )
            save_wecom_clicked = st.button(
                "保存企业微信配置",
                key="wecom_save_btn",
                type="primary",
                use_container_width=True,
            )

        if save_wecom_clicked:
            corp = corp_input.strip()
            agent = agent_input.strip()
            cb_url = callback_input.strip()
            tok = token_input.strip()
            aes_key = aes_input.strip()
            corp_secret = secret_input.strip()
            eff = {
                "enabled": bool(enabled_input),
                "corp_id": corp,
                "agent_id": agent,
                "callback_url": cb_url,
                "token": tok or str(cfg.get("token") or "").strip(),
                "encoding_aes_key": aes_key or str(cfg.get("encoding_aes_key") or "").strip(),
                "corp_secret": corp_secret or str(cfg.get("corp_secret") or "").strip(),
            }
            problems = _wecom_config_problems(eff, enabled=bool(enabled_input), wecom_mod=wecom_mod)
            if problems:
                flash(
                    "；".join(problems),
                    kind="error",
                    title="企业微信配置未保存：请先修正以下问题",
                    detail="；".join(problems) + "。已保存的旧配置仍然生效；密钥不会被清空。",
                )
                st.rerun()
            try:
                save_wecom_config(
                    lib,
                    {
                        "enabled": bool(enabled_input),
                        "corp_id": corp,
                        "agent_id": agent,
                        "callback_url": cb_url,
                    },
                    token=tok or None,
                    encoding_aes_key=aes_key or None,
                    corp_secret=corp_secret or None,
                )
            except Exception as exc:  # noqa: BLE001
                flash(
                    f"{type(exc).__name__}: {exc}",
                    kind="error",
                    title="企业微信配置保存失败",
                    detail=f"{type(exc).__name__}: {exc}。未写入配置，已保存的旧配置仍然生效。",
                )
                st.rerun()

            detail_bits: list[str] = []
            if enabled_input:
                detail_bits.append("已启用企业微信自动回调")
                if wecom_online:
                    detail_bits.append("回调服务心跳在线，可到企业微信后台完成 URL 验证或直接发送文件测试")
                else:
                    detail_bits.append("尚未检测到回调服务心跳，请按右侧命令启动回调服务")
                if _is_loopback_url(cb_url):
                    detail_bits.append("注意：回调 URL 仍指向本机回环地址，公网无法访问")
            else:
                detail_bits.append("当前未启用；可随时回来开启，或先用本地收件箱")
            flash(
                "企业微信配置已保存",
                kind="success",
                title="企业微信配置已保存",
                detail="；".join(detail_bits) + "。",
            )
            st.session_state["_wecom_reload"] = True
            st.session_state["_inbox_want_tab"] = TAB_WECOM
            st.rerun()

    with right:
        with st.container(key="wecom_status"):
            st.markdown(
                '<div class="sc-kicker">回调状态</div>'
                '<div class="sc-card-title">回调服务状态</div>',
                unsafe_allow_html=True,
            )
            online_pill = pill("在线", "teal", dot=True) if wecom_online else pill("离线", "slate")
            if wecom_ready:
                cfg_pill = pill("已启用 / 配置完整", "teal")
            elif enabled_saved:
                cfg_pill = pill("已启用 / 配置有缺项", "amber")
            else:
                cfg_pill = pill("未启用", "slate")
            if notify_ready and enabled_saved:
                notify_pill = pill("就绪", "teal")
            elif notify_ready:
                notify_pill = pill("参数已备 / 未启用", "slate")
            else:
                notify_pill = pill("未就绪", "slate")
            hb_status = str(wecom_hb.get("status") or "") if isinstance(wecom_hb, dict) else ""
            if wecom_hb:
                hb_time = _fmt_time(wecom_hb.get("updated_at"), "%Y-%m-%d %H:%M:%S")
                hb_age = _age_text(wecom_hb.get("updated_at"))
                hb_value = f"{hb_time}（{hb_age}）" if hb_age else hb_time
                hb_extra = f" / {HEARTBEAT_LABELS.get(hb_status, hb_status)}" if hb_status else ""
            else:
                hb_value = "尚无心跳记录"
                hb_extra = ""
            saved_cb = callback_saved or "—"
            kv = [
                f'<div class="sc-kv"><span class="k">回调服务</span><span class="v">{online_pill}</span></div>',
                f'<div class="sc-kv"><span class="k">当前配置</span><span class="v">{cfg_pill}</span></div>',
                f'<div class="sc-kv"><span class="k">最近心跳</span><span class="v">{esc(hb_value)}{esc(hb_extra)}</span></div>',
                f'<div class="sc-kv"><span class="k">主动通知</span><span class="v">{notify_pill}</span></div>',
                f'<div class="sc-kv"><span class="k">本地回调</span><span class="v"><code style="font-size:.78rem;">{esc(WECOM_LOCAL_BASE + WECOM_CALLBACK_PATH)}</code></span></div>',
                f'<div class="sc-kv"><span class="k">健康检查</span><span class="v"><code style="font-size:.78rem;">{esc(WECOM_LOCAL_BASE + WECOM_HEALTH_PATH)}</code></span></div>',
            ]
            st.markdown("".join(kv), unsafe_allow_html=True)
            st.markdown('<div class="sc-card-sub" style="margin-top:6px;">当前保存的回调 URL</div>' + _code_block(saved_cb), unsafe_allow_html=True)
            if wecom_online and not wecom_ready:
                st.markdown(
                    _warn_html(
                        "回调服务在线，但配置未启用或不完整",
                        "心跳只能说明进程在跑；请补全配置并启用保存，否则企微消息会被拒绝或无法下载素材。",
                    ),
                    unsafe_allow_html=True,
                )
            elif not wecom_online:
                st.markdown(
                    _info_html(
                        "尚未检测到回调服务心跳",
                        "这是正常状态：回调服务是独立进程，需要时手动启动。未启动不会影响本地收件箱、扫描与复核。",
                    ),
                    unsafe_allow_html=True,
                )
            if disabled_by_env:
                st.caption("提示：MATERIAL_HUB_DISABLE_RUNTIME=1 只停用调度器与收件箱监听；企业微信回调服务是独立进程，不受此变量影响。")

            start_fn = getattr(wecom_server_mod, "start_wecom_server", None) if wecom_server_mod is not None else None
            start_clicked = False
            sc1, sc2 = st.columns([1.35, 0.9], gap="small")
            with sc1:
                if wecom_ready and not wecom_online and callable(start_fn):
                    start_clicked = st.button(
                        "启动回调服务（本机 8787）",
                        key="wecom_start_btn",
                        type="primary",
                        use_container_width=True,
                        help="以独立子进程启动 app.services.wecom_server，仅监听 127.0.0.1:8787；日志写入材料库 logs/wecom_server.log。",
                    )
                elif wecom_online:
                    st.caption("回调服务心跳在线，无需重复启动。")
                else:
                    st.caption("完成配置、启用并保存后，可在此一键启动回调服务。")
            with sc2:
                refresh_clicked = st.button("刷新状态", key="wecom_refresh_btn", use_container_width=True)

            if start_clicked and callable(start_fn):
                try:
                    proc = start_fn(lib)
                except Exception as exc:  # noqa: BLE001
                    flash(
                        f"{type(exc).__name__}: {exc}",
                        kind="error",
                        title="启动回调服务失败",
                        detail=f"{type(exc).__name__}: {exc}。可改用右侧命令在终端中启动，或查看 logs/wecom_server.log。",
                    )
                    st.rerun()
                else:
                    pid = getattr(proc, "pid", None)
                    flash(
                        "已启动回调服务",
                        kind="success",
                        title="回调服务已在后台启动",
                        detail=(
                            f"进程 PID：{pid or '—'}；日志：{lib.logs_dir / 'wecom_server.log'}。"
                            "通常 1–2 秒后心跳上线，请稍后点击「刷新状态」。"
                        ),
                    )
                    st.rerun()
            if refresh_clicked:
                st.rerun()

        st.markdown(_wecom_commands_html(lib), unsafe_allow_html=True)


# --------------------------------------------------------------------------- #
# 最近收件箱 / 企微复核记录
# --------------------------------------------------------------------------- #
def _record_row_html(r: Any) -> str:
    cat = CATEGORY_BY_CODE.get(r.hint_category)
    status = str(r.status or "pending")
    status_label = REVIEW_STATUS_LABELS.get(status, status)
    status_tone = STATUS_TONES.get(status, "slate")
    src_label = source_label(r.source_type)
    src_tone = "teal" if r.source_type == "inbox" else ("blue" if r.source_type == "wecom" else "slate")
    owner = OWNERSHIP_LABELS.get(r.ownership, r.ownership or "—")
    meta_bits = [f"归属：{owner}"]
    if cat:
        meta_bits.append(cat.short_name)
    if r.confidence:
        meta_bits.append(f"置信度 {float(r.confidence or 0):.0%}")
    meta_bits.append(_fmt_time(r.updated_at or r.created_at, "%m-%d %H:%M"))
    meta_html = '<span class="sc-sep">/</span>'.join(f"<span>{esc(bit)}</span>" for bit in meta_bits)
    title = r.original_name or "未命名材料"
    extra = ""
    if status == "quarantined" and r.reason:
        extra = f'<div class="sc-list-meta" style="margin-top:2px;">隔离原因：{esc(str(r.reason)[:90])}</div>'
    return f"""<div class="sc-list-row">
      <span class="sc-cat-tag">{esc(r.hint_category or '—')}</span>
      <div class="sc-list-main">
        <div class="sc-list-title" title="{esc(title)}">{esc(title)}</div>
        <div class="sc-list-meta">{meta_html}</div>{extra}
      </div>
      <div class="sc-list-side">{pill(src_label, src_tone)}<div style="height:4px"></div>{pill(status_label, status_tone)}</div>
    </div>"""


def _render_recent_records(lib: Any, ctx: dict[str, Any]) -> None:
    reviews = ctx["reviews"]
    pending_here = ctx["pending_here"]
    total_pending = ctx["total_pending"]

    status_counts = Counter(str(r.status or "") for r in reviews)
    right_html = " ".join(
        [
            pill(f"待复核 {pending_here}", "amber" if pending_here else "slate"),
            pill(f"已归档 {status_counts.get('archived', 0)}", "teal"),
            pill(f"已拒绝 {status_counts.get('rejected', 0)}", "slate"),
            pill(f"已隔离 {status_counts.get('quarantined', 0)}", "red" if status_counts.get("quarantined") else "slate"),
        ]
    )
    section_title(
        "最近收件箱与企微复核记录",
        "来自本地收件箱与企业微信的最近记录；最终去向以人工复核结果为准。",
        right_html,
    )

    if not reviews:
        empty_state(
            "✉",
            "还没有收件记录",
            "把文件拖入收件箱文件夹并点击「立即检查收件箱」，或从企业微信发送文件；处理后会出现在这里并进入人工复核台。",
        )
        return

    shown = reviews[:8]
    st.markdown(
        '<div class="sc-card" style="padding:14px 16px 10px 16px;">'
        + f'<div class="sc-list">{"".join(_record_row_html(r) for r in shown)}</div>'
        + (
            f'<div class="sc-card-sub" style="margin-top:8px;">仅展示最近 {len(shown)} 条，共加载 {len(reviews)} 条；完整列表见下方。</div>'
            if len(reviews) > len(shown)
            else ""
        )
        + "</div>",
        unsafe_allow_html=True,
    )

    if len(reviews) > len(shown):
        with st.expander(f"查看全部收件复核记录（{len(reviews)} 条）", expanded=False):
            rows: list[dict[str, Any]] = []
            for r in reviews:
                cat = CATEGORY_BY_CODE.get(r.hint_category)
                st_label = REVIEW_STATUS_LABELS.get(r.status, r.status)
                owner = OWNERSHIP_LABELS.get(r.ownership, r.ownership)
                rows.append(
                    {
                        "时间": _fmt_time(r.updated_at or r.created_at),
                        "原始文件名": r.original_name,
                        "来源": source_label(r.source_type),
                        "归属": owner,
                        "状态": st_label,
                        "建议类别": cat.name if cat else "待分类",
                        "置信度": f"{float(r.confidence or 0):.0%}",
                        "说明": r.reason or (f"建议归入 {cat.code}" if cat else ""),
                    }
                )
            st.dataframe(
                pd.DataFrame(rows),
                hide_index=True,
                width="stretch",
                height=min(420, 44 + 34 * len(rows)),
            )

    b1, b2, _ = st.columns([1.35, 1.0, 2.3], gap="small")
    with b1:
        if st.button(
            f"去人工复核台处理（{pending_here} 条待确认）" if pending_here else "进入人工复核台",
            key="inbox_go_review",
            type="primary" if pending_here else "secondary",
            use_container_width=True,
        ):
            try:
                target = next((r for r in reviews if r.status == "pending"), None)
                if target is not None:
                    st.session_state["review_selected"] = target.id
            except Exception:  # noqa: BLE001
                pass
            go_to("review")
    with b2:
        if pending_here:
            st.caption("待复核的收件材料可在复核台逐条核对归属与字段；确认后才写入标准底库。")
        else:
            st.caption(f"收件通道当前没有待确认记录；全部来源待复核 {total_pending} 条。")


# --------------------------------------------------------------------------- #
# 页面入口
# --------------------------------------------------------------------------- #
def render(lib: Any) -> None:
    _inject_css()
    runtime_svc, _rt_err = _load_module("app.services.runtime")
    inbox_mod, inbox_err = _load_module("app.services.inbox")
    wecom_mod, _wecom_err = _load_module("app.services.wecom")
    wecom_server_mod, _ws_err = _load_module("app.services.wecom_server")

    want_tab = st.session_state.pop("_inbox_want_tab", None)
    if want_tab in TAB_LABELS:
        st.session_state[INBOX_TAB_KEY] = want_tab

    watcher_enabled = bool(get_watcher_settings(lib).get("enabled", True))
    runtime_status, runtime_err = _get_runtime_status(runtime_svc, lib)
    rt = runtime_status if isinstance(runtime_status, dict) else {}
    heartbeats = rt.get("heartbeats") if isinstance(rt.get("heartbeats"), dict) else {}
    disabled_by_env = bool(rt.get("disabled_by_env"))

    inbox_block = rt.get("inbox") if isinstance(rt.get("inbox"), dict) else {}
    inbox_hb = inbox_block.get("heartbeat") or heartbeats.get("inbox") or {}
    if not isinstance(inbox_hb, dict):
        inbox_hb = {}
    watcher_info: dict[str, Any] = {}
    if inbox_mod is not None:
        try:
            watcher_info = inbox_mod.get_inbox_watcher_info(lib) or {}
        except Exception:  # noqa: BLE001
            watcher_info = {}
    watcher_running = bool(inbox_block.get("running") or watcher_info.get("running"))

    inbox_files = _scan_inbox_files(lib)
    reviews: list[Any] = []
    try:
        reviews = review_service.list_inbox_reviews(lib, limit=50) or []
    except Exception:  # noqa: BLE001
        reviews = []
    counts: dict[str, Any] = {}
    try:
        counts = review_service.review_counts(lib) or {}
    except Exception:  # noqa: BLE001
        counts = {}
    pending_by_source = counts.get("pending_by_source") if isinstance(counts.get("pending_by_source"), dict) else {}
    pending_inbox = _as_int(pending_by_source.get("inbox"))
    pending_wecom = _as_int(pending_by_source.get("wecom"))
    pending_here = pending_inbox + pending_wecom
    total_pending = _as_int(counts.get("pending"))

    wecom_cfg = get_wecom_config(lib)
    wecom_block = rt.get("wecom") if isinstance(rt.get("wecom"), dict) else {}
    wecom_hb = wecom_block.get("heartbeat") or heartbeats.get("wecom") or {}
    if not isinstance(wecom_hb, dict):
        wecom_hb = {}
    wecom_online = bool(wecom_block.get("running"))

    meta_html = (
        pill("收件箱监听中", "teal", dot=True) if watcher_running else pill("收件箱监听未运行", "slate")
    )
    if bool(wecom_cfg.get("enabled")) or wecom_online:
        meta_html += " " + (pill("企微回调在线", "teal", dot=True) if wecom_online else pill("企微回调离线", "slate"))
    meta_html += " " + pill(f"待复核 {total_pending} 条", "amber" if total_pending else "slate")

    page_header(
        "INBOX & WECOM / 收件箱与微信",
        "在电脑上收材料，回到同一个收件箱",
        "本地收件箱零运维、推荐优先：先把手机微信里的文件传到电脑，再拖入收件箱文件夹。企业微信自动回调可选，需可公网访问的回调地址。两条通道都只做「复制 + 识别」，原件留在原处，最终都要在人工复核台确认后才归档。",
        meta_html,
    )

    if inbox_mod is None:
        callout(
            "收件箱服务尚未就绪",
            esc(f"无法导入收件箱模块（{inbox_err}）。本地收件箱的监听与手动检查暂不可用，本地发送 / 查看说明仍可浏览。"),
            tone="warning",
            icon="!",
        )

    ctx: dict[str, Any] = {
        "runtime_svc": runtime_svc,
        "inbox_mod": inbox_mod,
        "inbox_err": inbox_err,
        "wecom_mod": wecom_mod,
        "wecom_server_mod": wecom_server_mod,
        "runtime": rt,
        "runtime_err": runtime_err,
        "heartbeats": heartbeats,
        "inbox_hb": inbox_hb,
        "inbox_block": inbox_block,
        "watcher_info": watcher_info,
        "watcher_running": watcher_running,
        "watcher_enabled": watcher_enabled,
        "disabled_by_env": disabled_by_env,
        "inbox_files": inbox_files,
        "reviews": reviews,
        "pending_inbox": pending_inbox,
        "pending_wecom": pending_wecom,
        "pending_here": pending_here,
        "total_pending": total_pending,
        "wecom_cfg": wecom_cfg,
        "wecom_hb": wecom_hb,
        "wecom_online": wecom_online,
    }

    tab_local, tab_wecom = st.tabs(TAB_LABELS, key=INBOX_TAB_KEY, default=TAB_LOCAL, on_change="rerun")
    with tab_local:
        _render_local_tab(lib, ctx)
    with tab_wecom:
        _render_wecom_tab(lib, ctx)

    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
    _render_recent_records(lib, ctx)
