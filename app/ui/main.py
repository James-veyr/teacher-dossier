"""Streamlit 应用主入口：主题、侧边栏、导航与页面分发。"""

from __future__ import annotations

import importlib
import os
import traceback
from pathlib import Path

import streamlit as st

from app import __app_name__, __version__
from app.bootstrap import ensure_library
from app.config import Library, get_config_dir, resolve_library_root
from app.services.events import log_event
from app.services.materials import material_stats
from app.services.profiles import get_active_profile, list_profiles
from app.services.review import review_counts
from app.services.settings import get_ai_settings
from app.ui.components import esc, go_to, localize_shell
from app.ui.navigation import NAV_GROUPS, NAV_ICONS, NAV_ITEMS, NAV_KEYS, NAV_LABELS, nav_option
from app.ui.theme import inject_theme

PAGE_MODULES = {
    "home": "app.ui.pages.home",
    "intake": "app.ui.pages.intake",
    "review": "app.ui.pages.review",
    "annual": "app.ui.pages.annual",
    "title": "app.ui.pages.title",
    "library": "app.ui.pages.library",
    "funnel": "app.ui.pages.funnel",
    "inbox": "app.ui.pages.inbox",
    "settings": "app.ui.pages.settings",
    "system": "app.ui.pages.system",
}

NAV_GROUP_STATE_KEYS: tuple[str, ...] = tuple(f"nav_group_{idx}" for idx, _group in enumerate(NAV_GROUPS))


def _on_nav_group_change(group_key: str) -> None:
    """Keep the three grouped radios mutually exclusive and sync the active page."""
    picked = st.session_state.get(group_key)
    if picked not in NAV_KEYS:
        return
    st.session_state["nav_page"] = picked
    for other in NAV_GROUP_STATE_KEYS:
        if other != group_key:
            st.session_state[other] = None


@st.cache_resource(show_spinner=False)
def _load_library(root: str, config_dir: str) -> Library:
    lib = Library(root=root, config_dir=config_dir)
    return ensure_library(lib)


def _start_runtime(lib: Library) -> None:
    if os.environ.get("MATERIAL_HUB_DISABLE_RUNTIME", "").strip() == "1":
        return
    try:
        from app.services.runtime import ensure_runtime

        ensure_runtime(lib)
    except Exception:
        # 运行时服务不是渲染页面的前置条件；异常会显示在「AI 与系统」诊断中。
        log_event(lib, "warning", "后台运行时启动失败", traceback.format_exc(limit=3)[-800:])


def _render_sidebar(lib: Library) -> str:
    try:
        profiles = list_profiles(lib)
        active = get_active_profile(lib)
    except Exception:
        profiles, active = [], None
    try:
        counts = review_counts(lib)
    except Exception:
        counts = {"pending": 0}
    try:
        ai = get_ai_settings(lib)
    except Exception:
        ai = None
    try:
        material_total = int(material_stats(lib).get("total", 0) or 0)
    except Exception:
        material_total = 0

    with st.sidebar:
        st.markdown(
            """<div class="sc-brand">
              <div class="sc-brand-seal" aria-hidden="true"><span>师</span><span>材</span></div>
              <div class="sc-brand-copy">
                <div class="sc-brand-name">师材</div>
                <div class="sc-brand-sub">教师个人材料案卷</div>
              </div>
            </div>""",
            unsafe_allow_html=True,
        )
        if active is not None:
            configured = active.is_configured
            name = active.display_name
            dot_cls = "" if configured else " off"
            if counts.get("pending", 0):
                pending_badge = f'<span class="sc-side-stamp sc-side-stamp--todo">待核 {counts["pending"]}</span>'
            elif not configured:
                pending_badge = '<span class="sc-side-stamp sc-side-stamp--todo">待完善</span>'
            elif material_total == 0:
                pending_badge = '<span class="sc-side-stamp sc-side-stamp--todo">待入卷</span>'
            else:
                pending_badge = '<span class="sc-side-stamp sc-side-stamp--ok">在案</span>'
            st.markdown(
                f"""<div class="sc-side-card">
                  <div class="sc-side-label">立卷人</div>
                  <div class="sc-side-name"><span class="sc-side-person"><span class="sc-side-dot{dot_cls}"></span>{esc(name)}</span>{pending_badge}</div>
                  <div class="sc-side-meta">{esc(active.school or '尚未填写单位')}<br/>{esc(active.department or '尚未填写学院')}</div>
                </div>""",
                unsafe_allow_html=True,
            )

        st.markdown('<div class="sc-nav-label">卷目</div>', unsafe_allow_html=True)
        for idx, (group_label, keys) in enumerate(NAV_GROUPS):
            group_key = NAV_GROUP_STATE_KEYS[idx]
            st.radio(
                group_label,
                options=list(keys),
                format_func=nav_option,
                key=group_key,
                index=None,
                on_change=_on_nav_group_change,
                args=(group_key,),
                label_visibility="visible",
            )

        ai_text = "大模型增强" if (ai and ai.enabled and ai.configured) else "本地规则，可离线使用"
        ai_dot = "" if (ai and ai.enabled and ai.configured) else " off"
        st.markdown(
            f"""<div class="sc-side-engine">
              <div class="sc-side-label">识别方式</div>
              <div class="sc-side-engine-row"><span class="sc-side-dot{ai_dot}"></span><span>{esc(ai_text)}</span></div>
              <div class="sc-side-meta">原件只在本机。启用大模型时，仅发送待识别的文字与页面。</div>
            </div>
            <div class="sc-side-foot">
              师材 v{__version__}　/　本地优先<br/>
              本地文件　/　本地索引　/　随时可迁移
            </div>""",
            unsafe_allow_html=True,
        )

    return st.session_state.get("nav_page", "home")


def _render_page(lib: Library, page: str) -> None:
    module_name = PAGE_MODULES.get(page)
    if not module_name:
        st.error("页面不存在")
        return
    try:
        module = importlib.import_module(module_name)
        module.render(lib)
    except Exception as exc:  # noqa: BLE001
        log_event(lib, "error", "页面渲染异常", f"{page}: {type(exc).__name__}: {exc}")
        st.markdown(
            '<div class="sc-callout error"><div class="ico">!</div><div><strong>页面暂时无法显示</strong>'
            "这是一个本地应用，详细错误已记录。请尝试刷新页面；若持续出现，请查看下方错误详情或系统诊断。</div></div>",
            unsafe_allow_html=True,
        )
        with st.expander("查看错误详情"):
            st.code("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)), language="text")


def _render_usage_help() -> None:
    """Task-based in-app help entry instead of leaving the guide only in the repo."""
    guide = Path(__file__).resolve().parents[2] / "docs" / "USER_GUIDE.md"
    with st.expander("使用说明与常见问题", expanded=False):
        st.markdown(
            "- **第一次使用**：先在「画像与规则」填好本人姓名与排除名单，再到「智能归档」上传材料。\n"
            "- **确认归档**：所有上传先进入「人工复核」；核对原件、类别与日期，确认后才会写入底库。\n"
            "- **年度业绩**：选好区间与材料，导出前按需勾选是否封存；封存项可在「材料底库」解除。\n"
            "- **职称评聘**：先看硬性条件是否达标，再补参考条件与佐证；示例规则不是学校正式政策。\n"
            "- **备份与隐私**：原件与索引都在本机；备份目录与 AI 密钥设置见「AI 与系统」。"
        )
        if guide.exists():
            st.download_button(
                "下载完整使用说明（Markdown）",
                data=guide.read_bytes(),
                file_name="师材_使用说明.md",
                mime="text/markdown",
                key="download_user_guide",
                use_container_width=False,
            )
        else:
            st.caption(f"完整说明文件位置：{guide}")


def run() -> None:
    st.set_page_config(
        page_title="师材 · 高校教师材料智能管理系统",
        page_icon="🗂️",
        layout="wide",
        initial_sidebar_state="auto",
    )
    inject_theme()

    root = str(resolve_library_root())
    config_dir = str(get_config_dir())
    try:
        lib = _load_library(root, config_dir)
    except Exception as exc:  # noqa: BLE001
        st.error(f"材料库初始化失败：{exc}")
        st.caption(f"材料库路径：{root}")
        if st.button("重试"):
            st.cache_resource.clear()
            st.rerun()
        return

    _start_runtime(lib)

    ss = st.session_state
    if "_sc_goto" in ss:
        target = ss.pop("_sc_goto")
        if target in NAV_KEYS:
            ss["nav_page"] = target
    if ss.get("nav_page") not in NAV_KEYS:
        query_page = ""
        try:
            value = st.query_params.get("page", "")
            query_page = value if isinstance(value, str) else (value[0] if value else "")
        except Exception:
            query_page = ""
        ss["nav_page"] = query_page if query_page in NAV_KEYS else "home"

    # Normalize each group's selection to the active page before widgets are built.
    # This also covers jumps from buttons (go_to) and direct URL entry.
    _active = ss.get("nav_page", "home")
    for idx, (_group_label, keys) in enumerate(NAV_GROUPS):
        group_key = NAV_GROUP_STATE_KEYS[idx]
        want = _active if _active in keys else None
        if ss.get(group_key) != want:
            ss[group_key] = want

    page = _render_sidebar(lib)
    # Keep the addressed page in the URL so reload, Back/Forward and shared links work.
    try:
        query_value = st.query_params.get("page", "")
        if isinstance(query_value, list):
            query_value = query_value[0] if query_value else ""
        if query_value != page:
            st.query_params["page"] = page
    except Exception:
        pass
    localize_shell(f"{NAV_LABELS.get(page, '师材')} · 师材")
    # 跨 rerun 的提示消息统一在内容区顶部显示
    from app.ui.components import render_flashes

    render_flashes()
    _render_page(lib, page)
    _render_usage_help()
    st.markdown(
        '<div class="sc-footnote"><span>师材</span>　把多年的材料，收成一册。'
        "　/　材料原件只读不变，归档判断由你确认。</div>",
        unsafe_allow_html=True,
    )
