"""可复用 UI 小组件与交互辅助。"""

from __future__ import annotations

import html
import json
import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import streamlit as st

from app.constants import (
    CATEGORIES,
    CATEGORY_BY_CODE,
    OWNERSHIP_LABELS,
    SCENARIOS,
    format_category,
)
from app.models import Material, ReviewItem
from app.utils import format_cn_datetime, human_size, now_dt, parse_date

REVIEW_SOURCE_LABELS = {
    "upload": "本地上传",
    "inbox": "本地收件箱",
    "wecom": "企业微信",
    "scan": "历史盘扫描",
}

FOLIO_LABELS: dict[str, tuple[str, str]] = {
    "WORKBENCH": ("00", "工作台"),
    "COLLECTION": ("01", "智能归档"),
    "REVIEW DESK": ("02", "人工复核"),
    "ANNUAL VIEW": ("03", "年度业绩"),
    "TITLE REVIEW": ("04", "职称评聘"),
    "LIBRARY": ("05", "材料底库"),
    "SCAN FUNNEL": ("06", "历史盘漏斗"),
    "INBOX & WECOM": ("07", "收件箱与微信"),
    "SETTINGS": ("08", "画像与规则"),
    "SYSTEM": ("09", "AI 与系统"),
}


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def page_header(eyebrow: str, title: str, subtitle: str = "", meta_html: str = "") -> None:
    """Render a卷首-style page masthead.

    The incoming eyebrow still carries the historical page token (e.g.
    ``ANNUAL VIEW · 年度业绩``) so pages call this helper unchanged; only the
    Chinese title and a numbered folio are displayed.
    """
    eyebrow_parts = eyebrow.replace("·", "/").split("/")
    token = eyebrow_parts[0].strip().upper()
    fallback_label = eyebrow_parts[-1].strip()
    folio_no, folio_label = FOLIO_LABELS.get(token, ("", fallback_label))
    no_html = f'<span class="sc-folio-no">{esc(folio_no)}</span>' if folio_no else ""
    meta = f'<div class="sc-head-meta">{meta_html}</div>' if meta_html else ""
    st.markdown(
        f"""
        <header class="sc-page-head">
          <div class="sc-page-headmain">
            <div class="sc-folio">{no_html}<span class="sc-folio-label">{esc(folio_label)}</span></div>
            <h1 class="sc-title">{esc(title)}</h1>
            {f'<p class="sc-subtitle">{esc(subtitle)}</p>' if subtitle else ''}
          </div>
          {meta}
        </header>
        <div class="sc-head-rule" aria-hidden="true"></div>
        """,
        unsafe_allow_html=True,
    )


def section_title(title: str, subtitle: str = "", right_html: str = "") -> None:
    right = f'<div class="sc-section-right">{right_html}</div>' if right_html else ""
    sub = f'<div class="sc-section-sub">{esc(subtitle)}</div>' if subtitle else ""
    st.markdown(
        f'<div class="sc-section-head"><div class="sc-section-main"><h2 class="sc-section-title">{esc(title)}</h2>{sub}</div>{right}</div>',
        unsafe_allow_html=True,
    )


def pill(text: str, tone: str = "neutral", dot: bool = False) -> str:
    dot_html = '<span class="dot"></span>' if dot else ""
    return f'<span class="sc-pill {esc(tone)}">{dot_html}{esc(text)}</span>'


def callout(title: str, body: str, *, tone: str = "info", icon: str = "i") -> None:
    icons = {"info": "i", "warning": "!", "error": "!", "plain": "i"}
    shown_icon = icon if icon and icon != "·" else icons.get(tone, "i")
    st.markdown(
        f"""<div class="sc-callout {esc(tone)}">
          <div class="ico">{esc(shown_icon)}</div>
          <div><strong>{esc(title)}</strong>{body}</div>
        </div>""",
        unsafe_allow_html=True,
    )


def metric_cards(items: Iterable[dict[str, Any]], *, five: bool = False) -> None:
    """One unified ledger register rather than four detached KPI cards."""
    cards: list[str] = []
    for item in items:
        tone = esc(item.get("tone") or "ink")
        value = esc(item.get("value", "—"))
        suffix = item.get("suffix", "")
        suffix_html = f"<small>{esc(suffix)}</small>" if suffix else ""
        foot = item.get("foot", "")
        cards.append(
            f"""<div class="sc-metric" data-tone="{tone}">
              <div class="sc-metric-label">{esc(item.get('label', ''))}</div>
              <div class="sc-metric-value">{value}{suffix_html}</div>
              <div class="sc-metric-foot">{esc(foot)}</div>
            </div>"""
        )
    cls = "sc-metrics sc-metrics--5" if five else "sc-metrics"
    st.markdown(f'<div class="{cls}">{"".join(cards)}</div>', unsafe_allow_html=True)


def empty_state(icon: str, title: str, text: str) -> None:
    st.markdown(
        f"""<div class="sc-empty">
          <div class="emblem">{esc(icon)}</div>
          <h3>{esc(title)}</h3>
          <p>{esc(text)}</p>
        </div>""",
        unsafe_allow_html=True,
    )


def category_bars_html(stats: dict[str, Any]) -> str:
    counts = stats.get("category_counts", {}) if isinstance(stats, dict) else {}
    max_count = max([1, *[int(v or 0) for v in counts.values()]])
    rows: list[str] = []
    for cat in CATEGORIES:
        n = int(counts.get(cat.code, 0) or 0)
        pct = (n / max_count) * 100 if n else 0
        rows.append(
            f"""<div class="sc-bar-row">
              <div class="sc-bar-code">{cat.code}</div>
              <div class="sc-bar-name" title="{esc(cat.name)}">{esc(cat.short_name)}</div>
              <div class="sc-bar-track"><div class="sc-bar-fill" style="width:{pct:.1f}%"></div></div>
              <div class="sc-bar-count">{n}</div>
            </div>"""
        )
    return f'<div class="sc-bars">{"".join(rows)}</div>'


def category_bars(stats: dict[str, Any], *, max_height: bool = False) -> None:
    st.markdown(category_bars_html(stats), unsafe_allow_html=True)


def flash(message: str, *, kind: str = "success", title: str | None = None, detail: str | None = None) -> None:
    """在当前会话中排入一条跨 rerun 的消息。"""
    queue = st.session_state.setdefault("_sc_flashes", [])
    queue.append(
        {
            "kind": kind,
            "title": title or message,
            "detail": detail,
            "message": message,
        }
    )


def render_flashes() -> None:
    queue = st.session_state.get("_sc_flashes") or []
    if not queue:
        return
    st.session_state["_sc_flashes"] = []
    for item in queue:
        kind = item.get("kind", "success")
        title = item.get("title", "")
        detail = item.get("detail")
        if kind == "error":
            st.error(f"**{title}**" + (f"\n\n{detail}" if detail else ""))
        elif kind == "warning":
            st.warning(f"**{title}**" + (f"\n\n{detail}" if detail else ""))
        elif kind == "info":
            st.info(f"**{title}**" + (f"\n\n{detail}" if detail else ""))
        else:
            st.success(f"**{title}**" + (f"\n\n{detail}" if detail else ""))


def go_to(page: str) -> None:
    st.session_state["_sc_goto"] = page
    st.rerun()


def localize_shell(page_title: str = "师材") -> None:
    """Set the Chinese document language and localize Streamlit's own shell labels.

    Streamlit owns the ``<html lang>`` attribute and several built-in aria-labels.
    This tiny zero-height component mutates its parent document (same-origin) and
    keeps watching for controls created by later reruns. It is presentation-only
    and never touches application data.
    """
    script = """
<script>
(function () {
  let doc;
  try { doc = window.parent.document; } catch (e) { return; }
  if (!doc) { return; }
  doc.documentElement.lang = "zh-CN";
  doc.documentElement.setAttribute("lang", "zh-CN");
  try { doc.title = __SC_TITLE__; } catch (e) {}

  const exact = {
    "Expand sidebar": "展开卷目",
    "Collapse sidebar": "收起卷目",
    "Open": "打开",
    "Close": "关闭",
    "Clear all": "清空全部",
    "Clear": "清空",
    "Search": "搜索",
    "Upload": "上传",
    "Show password": "显示密码",
    "Hide password": "隐藏密码",
    "Download as CSV": "下载为 CSV",
    "Show/hide columns": "显示或隐藏列",
    "Fullscreen": "全屏",
    "Close fullscreen": "退出全屏",
    "Decrement": "减少",
    "Increment": "增加",
    "No results": "没有结果",
    "Copy": "复制",
    "Copied": "已复制"
  };
  function localizeValue(value) {
    if (!value) { return value; }
    if (Object.prototype.hasOwnProperty.call(exact, value)) { return exact[value]; }
    if (value.indexOf("Remove ") === 0) { return "移除 " + value.slice(7); }
    if (value.indexOf("Help for ") === 0) { return value.slice(9) + " 帮助"; }
    if (value.indexOf("Fullscreen: ") === 0) { return "全屏：" + value.slice(12); }
    return value;
  }
  function localize() {
    try {
      doc.querySelectorAll("[aria-label]").forEach(function (el) {
        const next = localizeValue(el.getAttribute("aria-label"));
        if (next && next !== el.getAttribute("aria-label")) { el.setAttribute("aria-label", next); }
      });
      doc.querySelectorAll("[title]").forEach(function (el) {
        const next = localizeValue(el.getAttribute("title"));
        if (next && next !== el.getAttribute("title")) { el.setAttribute("title", next); }
      });
      doc.querySelectorAll('[data-testid="stSkipToContent"]').forEach(function (el) {
        if (el.textContent !== "跳到主要内容") { el.textContent = "跳到主要内容"; }
      });
      doc.querySelectorAll('[data-testid="stFileUploader"]').forEach(function (root) {
        try {
          root.querySelectorAll("p").forEach(function (node) {
            if ((node.textContent || "").trim() === "Upload") { node.textContent = "上传"; }
          });
          root.querySelectorAll("span").forEach(function (node) {
            if (node.children.length !== 0) { return; }
            const before = node.textContent || "";
            if (before.indexOf("MB per file") === -1) { return; }
            node.textContent = before
              .replace(/200MB per file/gi, "每个文件不超过 100 MB")
              .replace(/100MB per file/gi, "每个文件不超过 100 MB");
          });
        } catch (e) {}
      });
    } catch (e) {}
  }
  localize();
  try {
    const observer = new MutationObserver(function () {
      if (window.__scLocaleScheduled) { return; }
      window.__scLocaleScheduled = true;
      window.setTimeout(function () { window.__scLocaleScheduled = false; localize(); }, 120);
    });
    observer.observe(doc.body, { childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ["aria-label", "title"] });
  } catch (e) {}
})();
</script>
""".replace("__SC_TITLE__", json.dumps(page_title, ensure_ascii=False))
    try:
        # st.iframe keeps same-origin access so the tiny script can update
        # <html lang>, document.title and Streamlit's built-in aria labels.
        st.iframe(script, height=1, tab_index=-1, alt="界面本地化脚本")
    except Exception:  # pragma: no cover - defensive for minimal unit environments
        return


def nav_button(label: str, page: str, *, key: str, primary: bool = False) -> None:
    if st.button(label, key=key, type="primary" if primary else "secondary"):
        go_to(page)


def safe_date_text(value: str | None, fallback: str = "—") -> str:
    if not value:
        return fallback
    d = parse_date(value)
    return d.isoformat() if d else str(value)


def display_date(value: str | None) -> str:
    d = parse_date(value)
    return d.strftime("%Y.%m.%d") if d else "日期待补"


def category_tag(code: str) -> str:
    cat = CATEGORY_BY_CODE.get(code)
    return f'<span class="sc-cat-tag">{esc(code)}</span>' if cat else '<span class="sc-cat-tag">—</span>'


def material_rows_html(materials: list[Material], *, limit: int = 6, show_empty: bool = True) -> str:
    if not materials:
        if show_empty:
            return '<div class="sc-list-meta">还没有归档材料。</div>'
        return ""
    rows: list[str] = []
    for m in materials[:limit]:
        cat = CATEGORY_BY_CODE.get(m.category)
        label = cat.short_name if cat else m.category
        score = ""
        if m.score_or_amount is not None:
            score = f"{m.score_or_amount:g} {m.amount_unit}".strip()
        meta_bits = [label]
        if score:
            meta_bits.append(score)
        if m.is_annual_claimed:
            meta_bits.append("年度已封存")
        meta_html = '<span class="sc-sep">/</span>'.join(f"<span>{esc(bit)}</span>" for bit in meta_bits)
        rows.append(
            f"""<div class="sc-list-row">
              {category_tag(m.category)}
              <div class="sc-list-main">
                <div class="sc-list-title" title="{esc(m.title)}">{esc(m.title)}</div>
                <div class="sc-list-meta">{meta_html}</div>
              </div>
              <div class="sc-list-side"><strong>{esc(m.subject_name or '待确认')}</strong><span class="sc-list-date">{esc(display_date(m.effective_date))}</span></div>
            </div>"""
        )
    return f'<div class="sc-list">{"".join(rows)}</div>'


def mobile_cards_html(items: Iterable[tuple[str, Iterable[tuple[str, Any]]]]) -> str:
    """Small-screen rendering of a data table: one card per row, never clipped."""
    cards: list[str] = []
    for title, fields in items:
        meta = "".join(
            f"<span><b>{esc(label)}</b> {esc(value)}</span>"
            for label, value in fields
            if value not in (None, "", "—")
        )
        cards.append(
            f'<div class="sc-mobile-card"><div class="sc-mobile-title">{esc(title)}</div>'
            f'<div class="sc-mobile-meta">{meta}</div></div>'
        )
    return f'<div class="sc-mobile-list">{"".join(cards)}</div>'


def source_label(source_type: str) -> str:
    return REVIEW_SOURCE_LABELS.get(source_type, source_type or "未知来源")


def ownership_pill(owner: str) -> str:
    tone = {"own": "teal", "other": "red", "uncertain": "amber"}.get(owner, "slate")
    return pill(OWNERSHIP_LABELS.get(owner, owner), tone, dot=True)


def review_source_pill(item: ReviewItem) -> str:
    tone = {"upload": "blue", "inbox": "teal", "wecom": "teal", "scan": "amber"}.get(item.source_type, "slate")
    return pill(source_label(item.source_type), tone)


def humanize_event_detail(text: Any) -> str:
    """Translate historical audit-log enumerations into teacher-facing Chinese."""
    s = str(text or "")
    s = re.sub(r"来源\s+(upload|scan|inbox|wecom)\b", lambda m: "来源 " + source_label(m.group(1)), s)
    s = re.sub(r"归属\s+(own|other|uncertain)\b", lambda m: "归属 " + OWNERSHIP_LABELS.get(m.group(1), m.group(1)), s)

    def _category(match: re.Match[str]) -> str:
        code = match.group(1)
        cat = CATEGORY_BY_CODE.get(code)
        return f"建议类别 {code} / {cat.short_name}" if cat else match.group(0)

    s = re.sub(r"建议类别\s+(\d{2})\b", _category, s)
    for old, new in (
        ("模式：manual", "模式：手动"),
        ("模式：scheduled", "模式：定时"),
        ("触发：demo", "触发：演示数据"),
        ("触发：ui", "触发：界面手动"),
    ):
        s = s.replace(old, new)
    return s


def list_audit_html(events: list[dict[str, Any]], *, limit: int = 8) -> str:
    if not events:
        return '<div class="sc-list-meta">还没有操作记录。</div>'
    rows = []
    for ev in events[:limit]:
        t = ev.get("created_at", "")
        display = "刚刚"
        try:
            dt = datetime.fromisoformat(t)
            delta = (now_dt() - dt).total_seconds()
            if delta < 60:
                display = "刚刚"
            elif delta < 3600:
                display = f"{int(delta // 60)} 分钟前"
            elif delta < 86400:
                display = f"{int(delta // 3600)} 小时前"
            else:
                display = dt.strftime("%m-%d %H:%M")
        except (ValueError, TypeError):
            display = t[:16]
        rows.append(
            f'<tr><td><span class="sc-dot" aria-hidden="true">■</span>{esc(ev.get("title", ""))}'
            + (f'<div class="sc-list-meta">{esc(humanize_event_detail(ev.get("detail", "")))}</div>' if ev.get("detail") else "")
            + f'</td><td class="time">{esc(display)}</td></tr>'
        )
    return f'<table class="sc-mini-audit"><tbody>{"".join(rows)}</tbody></table>'


def status_pill_for_job(status: str) -> str:
    labels = {
        "queued": ("排队中", "slate"),
        "running": ("扫描中", "teal"),
        "completed": ("已完成", "teal"),
        "failed": ("失败", "red"),
        "cancel_requested": ("正在取消", "amber"),
        "cancelled": ("已取消", "slate"),
    }
    text, tone = labels.get(status, (status, "slate"))
    return pill(text, tone, dot=status == "running")


def greeting() -> str:
    h = now_dt().hour
    if h < 6:
        return "夜深了"
    if h < 12:
        return "上午好"
    if h < 14:
        return "中午好"
    if h < 18:
        return "下午好"
    return "晚上好"


def join_scenarios(scenarios: Iterable[str]) -> str:
    return " / ".join(s for s in SCENARIOS if s in set(scenarios)) or "—"


def json_text(obj: Any) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, indent=2)


def parse_float_text(value: str, *, label: str = "数值") -> float | None:
    from app.errors import ValidationError

    text = (value or "").strip()
    if not text or text in ("—", "-"):
        return None
    try:
        num = float(text)
    except ValueError as exc:
        raise ValidationError(f"{label}应为数字，可留空") from exc
    if num < 0:
        raise ValidationError(f"{label}不能为负数")
    return num
