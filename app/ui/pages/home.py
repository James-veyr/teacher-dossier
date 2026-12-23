"""工作台：案卷封面、总账、最近入档、分类柜与继续整理入口。"""

from __future__ import annotations

from app.constants import CATEGORY_BY_CODE
from app.services.events import list_events
from app.services.materials import (
    annual_view,
    list_materials,
    material_stats,
    title_materials,
)
from app.services.profiles import get_active_profile, profile_completeness
from app.services.review import list_reviews, review_counts
from app.services.settings import get_ai_settings
from app.ui.components import (
    callout,
    category_bars_html,
    esc,
    go_to,
    greeting,
    human_size,
    list_audit_html,
    material_rows_html,
    metric_cards,
    pill,
    section_title,
)
from app.utils import now_dt, today
import streamlit as st


def _onboarding(lib) -> None:
    """空库时的三步引导。编号对应真实先后顺序，不是装饰。"""
    section_title("从第一份材料开始", "三步，把散落的证书、课表与项目材料收进案卷。")
    cols = st.columns(3, gap="medium")
    steps = [
        ("01", "填写本人画像", "姓名、别名与排除名单是判断归属的依据。", "填写画像", "settings", False),
        ("02", "上传或从收件箱投递", "支持 PDF、图片、DOCX、XLSX 与 TXT；识别后先由你确认。", "上传第一份材料", "intake", True),
        ("03", "按年度或职称导出", "同一套原件生成年度业绩包或职称申报包。", "查看年度业绩", "annual", False),
    ]
    for col, (num, title, desc, label, page, primary) in zip(cols, steps):
        with col:
            st.markdown(
                f"""<div class="sc-card sc-onboard-card">
                  <div class="sc-onboard-num">{num}</div>
                  <div class="sc-onboard-title">{esc(title)}</div>
                  <p class="sc-onboard-text">{esc(desc)}</p>
                </div>""",
                unsafe_allow_html=True,
            )
            if st.button(label, key=f"home_step_{page}", type="primary" if primary else "secondary", use_container_width=True):
                go_to(page)


def _cover(profile, stats: dict, counts: dict, ai, dt) -> None:
    """案卷封面：全页唯一的“重”视觉，其余版面都退到纸页层面。"""
    weekdays = "一二三四五六日"
    greeting_text = f"{greeting()}，{profile.name}" if profile.name else f"{greeting()}，欢迎使用师材"
    signature = profile.name or "待题名"
    org_parts = [p for p in (profile.school, profile.department) if p]
    org = " / ".join(org_parts) if org_parts else "尚未填写单位与学院"
    pending = int(counts.get("pending", 0) or 0)
    if pending:
        seal_big, seal_small, seal_small_cls = "待核", f"{pending} 条", " sc-stamp-big--small"
    elif stats.get("total"):
        seal_big, seal_small, seal_small_cls = "在案", f"{stats['total']} 卷", ""
    else:
        seal_big, seal_small, seal_small_cls = "待入卷", "新案卷", " sc-stamp-big--small"
    ai_mode = "大模型增强" if (ai and ai.enabled and ai.configured) else "本地规则"
    st.markdown(
        f"""<section class="sc-cover" aria-label="个人材料案卷封面">
          <div class="sc-cover-top">
            <span class="sc-cover-greeting">{esc(greeting_text)}</span>
            <span class="sc-cover-date">{dt.year}年{dt.month}月{dt.day}日　周{weekdays[dt.weekday()]}<span class="sc-cover-mode">{esc(ai_mode)}</span></span>
          </div>
          <div class="sc-cover-body">
            <div class="sc-cover-copy">
              <div class="sc-cover-type">高校教师个人材料案卷</div>
              <h1 class="sc-cover-title">把多年的材料，<br/>收成一册。</h1>
              <p class="sc-cover-lead">证书、课表、项目与学时，都在这一册里归位。<br/>年度业绩与职称评聘，从同一套原件出发，不再来回翻抽屉。</p>
              <div class="sc-cover-byline">
                <span class="sc-cover-sign-label">立卷人</span>
                <span class="sc-cover-sign">{esc(signature)}</span>
                <span class="sc-cover-org">{esc(org)}</span>
              </div>
            </div>
            <div class="sc-cover-seal">
              <div class="sc-stamp" aria-hidden="true">
                <span class="sc-stamp-mark">师材</span>
                <span class="sc-stamp-big{seal_small_cls}">{esc(seal_big)}</span>
                <span class="sc-stamp-mark">{esc(seal_small)}</span>
              </div>
              <div class="sc-cover-seal-note">年度业绩与职称评聘<br/>共用这一套原件</div>
            </div>
          </div>
        </section>""",
        unsafe_allow_html=True,
    )


def render(lib) -> None:
    profile = get_active_profile(lib)
    stats = material_stats(lib)
    counts = review_counts(lib)
    recent = list_materials(lib)
    year = today().year
    annual = annual_view(lib, f"{year}-01-01", f"{year}-12-31")
    title_items = title_materials(lib)
    ai = get_ai_settings(lib)
    missing = profile_completeness(profile)
    dt = now_dt()

    _cover(profile, stats, counts, ai, dt)

    if not profile.name:
        callout(
            "还差一个立卷人姓名",
            "填写姓名、别名与聘任日期，系统才能把材料准确归到本人名下。未填写前，识别结果只会保守标记为「待确认」，不会自动归档。",
            tone="warning",
            icon="!",
        )
        c1, c2, _ = st.columns([1.05, 1.35, 2.8])
        with c1:
            if st.button("完善本人画像", key="home_profile_btn", type="primary", use_container_width=True):
                go_to("settings")
        with c2:
            if st.button("查看预置排除名单", key="home_rules_btn", use_container_width=True):
                go_to("settings")
        st.markdown("<div style='height:4px'></div>", unsafe_allow_html=True)
    elif missing:
        callout(
            "画像还可继续补全",
            "尚缺：" + "、".join(missing) + "。这些信息用于任现职年限等评审条件，不影响已入档材料的浏览。",
            tone="plain",
        )

    metric_cards(
        [
            {
                "label": "已归档材料",
                "value": stats["total"],
                "suffix": "份",
                "foot": f"覆盖 {stats['categories_covered']}/12 类，共 {human_size(stats['total_size'])}",
                "tone": "ink",
            },
            {
                "label": f"{year} 年度可申报",
                "value": len(annual["eligible"]),
                "suffix": "项",
                "foot": f"另有 {len(annual['locked'])} 项已封存，不重复申报",
                "tone": "amber" if annual["eligible"] else "ink",
            },
            {
                "label": "待人工复核",
                "value": counts.get("pending", 0),
                "suffix": "条",
                "foot": f"其中来自历史盘 {counts.get('pending_by_source', {}).get('scan', 0)} 条",
                "tone": "amber" if counts.get("pending") else "ink",
            },
            {
                "label": "职称评聘候选",
                "value": len(title_items),
                "suffix": "份",
                "foot": f"另有 {counts.get('quarantined', 0)} 份已隔离的非本人或待确认材料",
                "tone": "blue",
            },
        ]
    )

    if not recent:
        st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
        _onboarding(lib)
        return

    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
    left, right = st.columns([1.58, 1], gap="large")
    with left:
        st.markdown(
            f"""<div class="sc-card">
              <div class="sc-card-head">
                <div><h2 class="sc-card-title">最近入档</h2><div class="sc-card-sub">按认定日期倒序。每一份都先经过你确认才会进来。</div></div>
                {pill(f"共 {stats['total']} 份", "teal")}
              </div>
              {material_rows_html(recent, limit=6)}
            </div>""",
            unsafe_allow_html=True,
        )
        b1, b2, _ = st.columns([1.05, 1.25, 2.7])
        with b1:
            if st.button("打开材料底库", key="home_library_btn", use_container_width=True):
                go_to("library")
        with b2:
            if st.button(
                "进入智能归档",
                key="home_intake_btn",
                type="secondary" if counts.get("pending") else "primary",
                use_container_width=True,
            ):
                go_to("intake")
    with right:
        st.markdown(
            f"""<div class="sc-card">
              <div class="sc-card-head">
                <div><h2 class="sc-card-title">十二类底库</h2><div class="sc-card-sub">标准分类，一类的存放位置固定不变。</div></div>
                {pill(f"已覆盖 {stats['categories_covered']}/12", "amber")}
              </div>
              {category_bars_html(stats)}
            </div>""",
            unsafe_allow_html=True,
        )

    st.markdown("<div style='height:6px'></div>", unsafe_allow_html=True)
    c1, c2 = st.columns([1.58, 1], gap="large")
    with c1:
        pending_items = list_reviews(lib, status="pending", limit=4)
        if pending_items:
            rows = []
            for it in pending_items:
                cat = CATEGORY_BY_CODE.get(it.hint_category)
                rows.append(
                    f"""<div class="sc-list-row">
                      <span class="sc-cat-tag">{esc(it.hint_category or '—')}</span>
                      <div class="sc-list-main">
                        <div class="sc-list-title">{esc(it.original_name)}</div>
                        <div class="sc-list-meta"><span>{esc(cat.name if cat else '待分类')}</span><span class="sc-sep">/</span><span>建议置信度 {it.confidence:.0%}</span></div>
                      </div>
                      <div class="sc-list-side">{pill('待确认' if it.ownership == 'uncertain' else '待复核', 'amber')}</div>
                    </div>"""
                )
            body = f'<div class="sc-list">{"".join(rows)}</div>'
        else:
            body = '<p class="sc-list-quiet">复核台已清空，没有等待确认的材料。</p>'
        st.markdown(
            f"""<div class="sc-card">
              <div class="sc-card-head">
                <div><h2 class="sc-card-title">待人工复核</h2><div class="sc-card-sub">识别结果只是建议，确认之后才写进底库。</div></div>
                {pill(f"{counts.get('pending', 0)} 条", 'amber' if counts.get('pending') else 'teal')}
              </div>
              {body}
            </div>""",
            unsafe_allow_html=True,
        )
        if pending_items and st.button("去人工复核台", key="home_review_btn", type="primary", use_container_width=True):
            go_to("review")
    with c2:
        events = list_events(lib, limit=5)
        st.markdown(
            """<div class="sc-card">
              <div class="sc-card-head">
                <div><h2 class="sc-card-title">案卷记录</h2><div class="sc-card-sub">谁在什么时候做了什么。</div></div>
              </div>
              """ + list_audit_html(events, limit=5) + "</div>",
            unsafe_allow_html=True,
        )

    st.markdown("<div style='height:6px'></div>", unsafe_allow_html=True)
    section_title("继续整理", "下一步最常用的三个入口")
    qcols = st.columns(3, gap="medium")
    actions = [
        ("年", "年度业绩", f"{year} 年 · {len(annual['eligible'])} 项可申报，可打包导出", "查看年度业绩", "annual", False),
        ("聘", "职称评聘", f"全周期 {len(title_items)} 份材料，按规则逐项核对", "查看职称评聘", "title", False),
        ("寻", "历史盘漏斗", "白名单内存量材料只复制、不移动", "查看历史盘漏斗", "funnel", False),
    ]
    for col, (mark, label, desc, button_label, page, primary) in zip(qcols, actions):
        with col:
            st.markdown(
                f"""<div class="sc-quick-card">
                  <div class="sc-quick-mark" aria-hidden="true">{esc(mark)}</div>
                  <div class="sc-quick-copy">
                    <div class="sc-quick-title">{esc(label)}</div>
                    <div class="sc-quick-desc">{esc(desc)}</div>
                  </div>
                </div>""",
                unsafe_allow_html=True,
            )
            if st.button(button_label, key=f"home_quick_{page}", type="primary" if primary else "secondary", use_container_width=True):
                go_to(page)
