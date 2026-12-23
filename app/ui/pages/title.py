"""职称评聘视图：全周期聚合、规则达标体检、23 项对照与一键导出。"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from app.constants import CATEGORY_BY_CODE
from app.errors import MaterialHubError
from app.services.materials import title_materials
from app.services.profiles import get_active_profile
from app.services.settings import get_ai_settings
from app.ui.components import (
    callout,
    empty_state,
    esc,
    go_to,
    metric_cards,
    mobile_cards_html,
    page_header,
    pill,
    section_title,
)
from app.utils import today

STATUS_TONE = {"met": "teal", "in_progress": "amber", "gap": "red", "unknown": "slate"}
STATUS_LABEL_DEFAULT = {"met": "已达标", "in_progress": "进行中", "gap": "缺口项", "unknown": "待补充"}
VIEW_OPTIONS = ["达标体检", "全周期材料", "23 项评聘表对照"]


def _open_path(path: Path, *, select: bool = False) -> None:
    try:
        if select and path.exists():
            subprocess.Popen(["explorer", f"/select,{path}"])
        elif path.exists():
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            st.warning(f"路径不存在：{path}")
    except Exception as exc:  # noqa: BLE001
        st.warning(f"无法打开：{exc}")


def _rule_tone(status: str) -> str:
    return STATUS_TONE.get(status, "slate")


def _clamp_percent(value: Any) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if num <= 1.0:
        num *= 100.0
    return max(0.0, min(100.0, num))


def _criterion_card(c: dict[str, Any]) -> str:
    status = str(c.get("status") or "unknown")
    severity = c.get("severity_label") or ("硬性" if c.get("severity") == "hard" else "参考" if c.get("severity") == "soft" else "")
    is_soft = c.get("severity") == "soft"
    tone = _rule_tone(status)
    label = c.get("status_label") or STATUS_LABEL_DEFAULT.get(status, status)
    if is_soft and status == "gap":
        tone = "amber"
        label = "参考项未达"
    card_status = "in_progress" if (is_soft and status == "gap") else status
    title = c.get("title") or c.get("id") or "条件"
    desc = c.get("description") or ""
    display_value = c.get("display_value")
    if display_value in (None, ""):
        value = c.get("value")
        target = c.get("target")
        unit = c.get("unit") or ""
        display_value = f"{value if value is not None else '—'} / {target if target is not None else '—'} {unit}".strip()
    progress = _clamp_percent(c.get("progress") or 0)
    bar_cls = "warn" if (status == "in_progress" or (is_soft and status == "gap")) else "gap" if status == "gap" else ""
    summary = c.get("summary") or c.get("note") or ""
    target = c.get("target")
    unit = c.get("unit") or ""
    value_text = ""
    if target is not None and not display_value:
        value_text = f"目标 {target} {unit}".strip()
    notes: list[str] = []
    for candidate in [c.get("note"), *(c.get("warnings") or [])]:
        if candidate and str(candidate).strip() and str(candidate).strip() not in notes:
            notes.append(str(candidate).strip())
    note_html = "".join(f"<div class='sc-card-sub' style='margin-top:4px;'>{esc(n)}</div>" for n in notes[:4])
    evidence = c.get("evidence") or []
    evidence_html = ""
    if evidence:
        rows = []
        for e in evidence[:12]:
            ev_title = e.get("title") or "未命名材料"
            ev_meta = " / ".join(
                str(x)
                for x in [
                    e.get("category_name") or e.get("category"),
                    e.get("effective_date"),
                    e.get("value_text"),
                ]
                if x
            )
            rows.append(
                f"<div style='display:flex;justify-content:space-between;gap:10px;padding:5px 0;border-top:1px solid var(--sc-line-soft);'>"
                f"<span style='color:var(--sc-text);'>{esc(ev_title)}</span><span style='color:var(--sc-muted);font-size:.78rem;text-align:right;'>{esc(ev_meta)}</span></div>"
            )
        evidence_html = (
            f"<details style='margin-top:9px;'><summary style='cursor:pointer;color:var(--sc-teal);font-size:.78rem;font-weight:650;'>"
            f"查看相关佐证材料（{len(evidence)}）</summary><div style='margin-top:3px;'>{''.join(rows)}</div></details>"
        )
    elif status in ("gap", "in_progress"):
        evidence_html = "<div class='sc-card-sub' style='margin-top:7px;'>暂无匹配的佐证材料；可在材料底库核对字段、场景标签和日期。</div>"
    foot_left = f"{c.get('matched_count', len(evidence))} 份匹配" if c.get("matched_count") is not None else f"{len(evidence)} 份匹配"
    foot_right = f"目标：{target} {unit}".strip() if target is not None else ""
    card = f"""<div class="sc-rule-card sc-rule-card--{esc(card_status)}" id="criterion-{esc(c.get('id', ''))}">
      <div class="sc-rule-top">
        <div>
          <div class="sc-rule-title">{esc(title)}</div>
          <div class="sc-rule-desc">{esc(desc)}</div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end;">
          {pill(label, tone, dot=True)}
          {pill(severity, "slate") if severity else ""}
        </div>
      </div>
      <div class="sc-rule-value"><span class="now">{esc(display_value)}</span>{f'<span class="target">{esc(value_text)}</span>' if value_text else ''}</div>
      <div class="sc-rule-progress"><span class="{bar_cls}" style="width:{progress:.1f}%"></span></div>
      <div class="sc-rule-foot"><span>{esc(foot_left)}</span><span>{esc(foot_right)}</span></div>
      {f'<div class="sc-card-sub" style="margin-top:7px;">{esc(summary)}</div>' if summary else ''}
      {note_html}{evidence_html}
    </div>"""
    # 去除条件片段为空时产生的纯空白行，避免 Markdown 将缩进的闭合标签渲染为代码块。
    return "\n".join(line for line in card.splitlines() if line.strip())


def _materials_table(items) -> pd.DataFrame:
    rows = []
    for i, m in enumerate(items, start=1):
        cat = CATEGORY_BY_CODE.get(m.category)
        rows.append(
            {
                "序号": i,
                "类别": f"{m.category} / {cat.short_name}" if cat else m.category,
                "材料名称": m.title,
                "认定日期": m.effective_date or "待补",
                "起止周期": (f"{m.start_date or '—'} ~ {m.end_date or '—'}" if (m.start_date or m.end_date) else "—"),
                "量化指标": ("" if m.score_or_amount is None else f"{m.score_or_amount:g} {m.amount_unit}".strip()),
                "年度封存": "已封存（职称仍纳入）" if m.is_annual_claimed else "未封存",
            }
        )
    return pd.DataFrame(rows)


def _export_card(lib, signature: str, rule: dict[str, Any]) -> None:
    stored = st.session_state.get("_title_export_result") or {}
    if stored.get("signature") != signature:
        return
    result = stored.get("result") or {}
    dir_path = Path(result.get("dir", ""))
    zip_path = Path(result.get("zip", "")) if result.get("zip") else None
    ai_summary = result.get("summary") or {}
    ai_source = ai_summary.get("source", "template")
    ai_label = "大模型润色" if ai_source == "ai" else "模板起草"
    warnings = result.get("warnings") or []
    example = bool((result.get("rule") or rule or {}).get("is_example"))
    warnings_html = "".join(f"<div>{esc(w)}</div>" for w in warnings[:5])
    card_html = f"""<div class="sc-result">
          <div class="sc-result-head">
            <div class="sc-result-copy">
              <div class="sc-result-eyebrow">职称申报包已生成</div>
              <div class="sc-result-title">{esc(rule.get('name', '职称评聘'))}，共 {int(result.get('count', 0))} 份佐证材料</div>
              <div class="sc-result-meta">申报总台账（23项对照 / 达标体检 / 分类统计 / 材料台账）/ 12类佐证副本 / 本人述职初稿（{esc(ai_label)}）</div>
            </div>
            <div class="sc-result-tags">
              {pill('版本 v' + str(result.get('version', 1)), 'slate')}
              {pill('示例规则 / 非官方政策', 'amber') if example else pill('学校规则', 'slate')}
            </div>
          </div>
          <div class="sc-result-path">{esc(str(dir_path))}</div>
          {f'<div class="sc-result-warn">{warnings_html}</div>' if warnings_html else ''}
        </div>"""
    st.markdown("\n".join(line for line in card_html.splitlines() if line.strip()), unsafe_allow_html=True)
    c1, c2, _ = st.columns([1.1, 1.3, 2.5])
    with c1:
        if st.button("打开职称申报包目录", key="title_open_dir", type="primary", use_container_width=True):
            _open_path(dir_path)
    with c2:
        if zip_path and zip_path.exists():
            if st.button("在文件夹中显示压缩包", key="title_open_zip", use_container_width=True):
                _open_path(zip_path, select=True)


def render(lib) -> None:
    from app.services import rules as rules_service

    profile = get_active_profile(lib)
    ai = get_ai_settings(lib)
    summaries = rules_service.rule_summaries(lib)
    page_header(
        "TITLE REVIEW / 职称评聘",
        "对照评聘表，把多年材料一次讲清楚",
        "全周期聚合所有带「职称评聘」标签的材料，自动忽略年度防呆封存；按可配置的评审条件逐项体检，并一键生成评聘表对照台账、12 类佐证副本与本人述职初稿。",
        pill(f"申报人：{profile.display_name}", "teal") if profile.is_configured else pill("画像待完善", "amber"),
    )

    if not summaries:
        callout(
            "尚未发现可用的评审条件规则",
            "请到「画像与规则」检查 rules 目录，或从内置示例模板恢复规则文件。规则只是可配置的参考模板，不会自动替代学校正式评审文件。",
            tone="warning",
            icon="!",
        )
        if st.button("前往画像与规则", key="title_no_rules_settings", type="primary"):
            go_to("settings")
        return

    summary_by_path = {str(s["path"]): s for s in summaries}
    paths = list(summary_by_path.keys())
    if st.session_state.get("title_rule_path") not in paths:
        preferred = next(
            (p for p in paths if "lecturer" in Path(p).name.lower() or summary_by_path[p].get("id") == "lecturer_criteria"),
            paths[0],
        )
        st.session_state["title_rule_path"] = preferred
    c1, c2 = st.columns([2.1, 1.0])
    with c1:
        rule_path = st.selectbox(
            "评审条件规则",
            options=paths,
            format_func=lambda p: f"{summary_by_path[p]['name']} / {summary_by_path[p].get('target_title') or '未指定目标职称'}",
            key="title_rule_path",
        )
    with c2:
        st.markdown("<div style='height:27px'></div>", unsafe_allow_html=True)
        if st.button("编辑 / 查看规则", key="title_edit_rule", use_container_width=True):
            st.session_state["settings_rule_focus"] = Path(rule_path).name
            go_to("settings")
    rule_summary = summary_by_path[rule_path]
    try:
        rule = rules_service.load_rule(rule_path, lib=lib)
    except Exception as exc:  # noqa: BLE001
        callout("规则文件无法加载", f"{exc}。请到「画像与规则」校验或恢复模板。", tone="error", icon="!")
        return

    if rule.get("description"):
        st.caption(str(rule.get("description")))
    if rule.get("is_example") or rule_summary.get("is_example"):
        callout(
            "当前为示例规则 / 非官方政策",
            "这份 YAML 仅用于演示达标体检、缺口分析与导出流程，数值与口径均为示意，不代表任何学校正式评审条件。正式使用前，请依据本校最新文件在「画像与规则」逐条校准。",
            tone="warning",
            icon="!",
        )
    if not profile.appointment_date:
        callout(
            "缺少现职称聘任日期，任现职类条件无法判定",
            "请到「画像与规则」补填聘任日期。系统会将它作为“任现职以来”的起点，用于年限、继续教育学时及业绩统计；未填写时，相关条件会显示为「待补充」。",
            tone="warning",
            icon="!",
        )

    all_title_materials = title_materials(lib)
    report = rules_service.evaluate_title_report(lib, rule_path, materials=None, profile=profile)
    s = report.get("summary") or {}
    criteria = report.get("criteria") or []
    rules_meta = report.get("rule") or rule
    signature = hashlib.md5(f"{rule_path}|{s.get('total', 0)}|{len(all_title_materials)}".encode("utf-8")).hexdigest()[:10]
    _export_card(lib, signature, rules_meta)

    hard_total = int(s.get("hard_total", 0) or 0)
    hard_met = int(s.get("hard_met", 0) or 0)
    soft_total = int(s.get("soft_total", 0) or 0)
    soft_met = int(s.get("soft_met", 0) or 0)
    hard_ok = bool(s.get("all_hard_met")) if hard_total else True
    soft_gap_items = [c for c in criteria if c.get("severity") == "soft" and c.get("status") == "gap"]
    if not hard_total:
        hard_foot, hard_tone = "当前规则未设置硬性条件", "slate"
    elif hard_ok:
        hard_foot, hard_tone = "硬性门槛全部通过，可申报", "teal"
    else:
        hard_foot, hard_tone = f"还有 {hard_total - hard_met} 项硬性条件未达标 / 待补", "red"

    meta_bits = [pill(f"{len(all_title_materials)} 份职称材料", "teal")]
    if hard_total:
        meta_bits.append(
            pill(
                f"硬性条件 {hard_met}/{hard_total} {'已全部达标 · 可申报' if hard_ok else '待达标'}",
                hard_tone,
                dot=True,
            )
        )
    if soft_total:
        meta_bits.append(pill(f"参考条件 {soft_met}/{soft_total}（可选加分）", "amber" if soft_gap_items else "slate"))
    st.markdown(f"<div style='display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px;'>{' '.join(meta_bits)}</div>", unsafe_allow_html=True)
    metric_cards(
        [
            {
                "label": "硬性条件已达标",
                "value": hard_met if hard_total else "—",
                "suffix": f"/ {hard_total} 项" if hard_total else "",
                "foot": hard_foot,
                "icon": "✓",
                "tone": hard_tone,
            },
            {
                "label": "参考条件（可选加分）",
                "value": soft_met if soft_total else "—",
                "suffix": f"/ {soft_total} 项" if soft_total else "",
                "foot": "可选加分，不作为申报的硬性门槛" if soft_total else "当前规则未设置参考条件",
                "icon": "○",
                "tone": "amber" if soft_gap_items else "ink",
            },
            {
                "label": "进行中",
                "value": int(s.get("in_progress", 0)),
                "suffix": "项",
                "foot": "已有部分佐证或时间仍在累积，继续补齐",
                "icon": "◐",
                "tone": "amber",
            },
            {
                "label": "待补充 / 无法判定",
                "value": int(s.get("unknown", 0)),
                "suffix": "项",
                "foot": "画像或材料字段不足；补全后可重新体检",
                "icon": "?",
                "tone": "slate",
            },
        ]
    )
    if soft_gap_items:
        first_soft = soft_gap_items[0]
        first_id = str(first_soft.get("id") or "")
        first_title = first_soft.get("title") or "参考条件"
        link = f"<a href='#criterion-{esc(first_id)}'>查看这一项：{esc(first_title)}</a>" if first_id else ""
        st.markdown(
            "<div class='sc-card-sub' style='margin:4px 0 8px 0;color:var(--sc-text);'>"
            f"<span style='color:var(--sc-ochre);font-weight:600;'>参考条件 {soft_met}/{soft_total}</span> 为可选加分，不构成硬性门槛。{link}</div>",
            unsafe_allow_html=True,
        )
    if s.get("blocking_ids"):
        title_by_id = {str(c.get("id")): str(c.get("title") or c.get("id")) for c in criteria}
        blocking_titles = [title_by_id.get(str(x), str(x)) for x in s.get("blocking_ids") or []]
        st.caption("当前未达标的关键条件：" + "；".join(blocking_titles[:5]) + (" …" if len(blocking_titles) > 5 else ""))

    # 视图切换（而非 tabs，避免交互后跳回第一页）
    if "title_view" not in st.session_state:
        q_view = st.query_params.get("title_view", "")
        if isinstance(q_view, list):
            q_view = q_view[0] if q_view else ""
        if q_view in VIEW_OPTIONS:
            st.session_state["title_view"] = q_view
    view = st.radio("职称视图", VIEW_OPTIONS, horizontal=True, key="title_view", label_visibility="collapsed")
    try:
        if st.query_params.get("title_view") != view:
            st.query_params["title_view"] = view
    except Exception:
        pass
    st.markdown("<div style='height:2px'></div>", unsafe_allow_html=True)

    if view == "达标体检":
        groups = report.get("groups") or []
        group_titles = {g.get("id"): g.get("title") for g in groups}
        if not criteria:
            callout("规则中尚未定义条件", "请编辑规则 YAML 添加要求后重新加载。", tone="plain")
        for g in groups:
            gid = g.get("id")
            items = [c for c in criteria if c.get("group") == gid]
            if not items:
                continue
            section_title(g.get("title") or "评审条件", f"{len(items)} 项条件 / 状态按当前材料自动计算")
            for crit in items:
                st.markdown(_criterion_card(crit), unsafe_allow_html=True)
        # 无分组或分组之外的条件
        grouped_ids = {g.get("id") for g in groups}
        leftovers = [c for c in criteria if c.get("group") not in grouped_ids]
        if leftovers:
            section_title("其他条件", f"{len(leftovers)} 项")
            for crit in leftovers:
                st.markdown(_criterion_card(crit), unsafe_allow_html=True)
        warnings = report.get("warnings") or []
        if warnings:
            with st.expander("体检提示与边界说明", expanded=False):
                for w in warnings:
                    st.write("• " + str(w))
        st.caption("达标体检基于已归档材料的日期、场景与结构化字段自动计算，仅作材料整理参考，最终认定以学校正式评审文件与审核结果为准。")

    elif view == "全周期材料":
        if not all_title_materials:
            empty_state(
                "✦",
                "还没有标记为「职称评聘」的归档材料",
                "上传或收件箱导入材料后，在人工复核表单中勾选「职称评聘」并确认归档，即可进入全周期聚合。",
            )
            c1, c2, _ = st.columns([1.1, 1.1, 2.5])
            with c1:
                if st.button("进入智能归档", key="title_empty_upload", type="primary", use_container_width=True):
                    go_to("intake")
            with c2:
                if st.button("去人工复核", key="title_empty_review", use_container_width=True):
                    go_to("review")
        else:
            st.caption(
                f"共 {len(all_title_materials)} 份材料 / 已自动忽略年度封存限制"
                + (f"（年度已封存 {sum(1 for m in all_title_materials if m.is_annual_claimed)} 份仍纳入）" if any(m.is_annual_claimed for m in all_title_materials) else "")
            )
            with st.container(key="sc_table_title_cycle"):
                st.dataframe(
                    _materials_table(all_title_materials),
                    hide_index=True,
                    width="stretch",
                    height=min(430, max(100, 37 * len(all_title_materials) + 40)),
                    column_config={"材料名称": st.column_config.TextColumn(width="large"), "类别": st.column_config.TextColumn(width="small")},
                )
            st.markdown(
                mobile_cards_html(
                    (
                        m.title,
                        (
                            ("类别", f"{m.category} / {CATEGORY_BY_CODE[m.category].short_name}" if m.category in CATEGORY_BY_CODE else m.category),
                            ("认定日期", m.effective_date or "待补"),
                            ("起止周期", f"{m.start_date or '—'} ~ {m.end_date or '—'}" if (m.start_date or m.end_date) else "—"),
                            ("量化指标", "" if m.score_or_amount is None else f"{m.score_or_amount:g} {m.amount_unit}".strip()),
                            ("年度封存", "已封存（职称仍纳入）" if m.is_annual_claimed else "未封存"),
                        ),
                    )
                    for m in all_title_materials
                ),
                unsafe_allow_html=True,
            )
            callout(
                "全周期聚合不含重复，也不会因年度封存而遗漏",
                "同一份材料只保存在唯一底库。年度业绩封存标记不会屏蔽本视图，也不会影响职称申报包导出。",
                tone="plain",
                icon="i",
            )

    else:
        form23 = report.get("form_23") or rules_service.build_form_23_matrix(all_title_materials)
        rows = []
        for row in form23:
            mats = row.get("materials") or []
            rows.append(
                {
                    "评聘表栏目": f"{int(row.get('index', 0)):02d} / {row.get('title', '')}",
                    "对应底库类别": "、".join(row.get("category_codes") or []) or "—",
                    "材料数": int(row.get("count", 0)),
                    "状态": row.get("status_label") or ("已覆盖" if row.get("covered") else "暂无材料"),
                    "材料清单": "；".join(str(m.get("title", "")) for m in mats[:6]) + ("…" if len(mats) > 6 else ""),
                }
            )
        st.caption("依据《专业技术职务评聘表》23 项栏目与 12 类标准底库的对照关系自动汇总。第 23 项「本人述职」可由系统起草后纳入。")
        with st.container(key="sc_table_title_matrix"):
            st.dataframe(
                pd.DataFrame(rows),
                hide_index=True,
                width="stretch",
                height=min(720, max(180, 37 * len(rows) + 40)),
                column_config={
                    "评聘表栏目": st.column_config.TextColumn(width="medium"),
                    "对应底库类别": st.column_config.TextColumn(width="small"),
                    "材料清单": st.column_config.TextColumn(width="large"),
                },
            )
        st.markdown(
            mobile_cards_html(
                (str(row.get("评聘表栏目") or ""), (
                    ("底库类别", " / ".join(row.get("对应底库类别") or []) or "—"),
                    ("材料", f"{int(row.get('材料数', 0))} 项"),
                    ("状态", row.get("状态") or "—"),
                    ("清单", "；".join(str(m.get("title", "")) for m in (row.get("materials") or [])[:3]) + ("…" if len(row.get("materials") or []) > 3 else "")),
                ))
                for row in form23
            ),
            unsafe_allow_html=True,
        )
        covered = sum(1 for r in form23 if r.get("covered"))
        st.caption(f"已覆盖 {covered} / {len(form23)} 项栏目。未覆盖栏目请在材料底库补录相应类别材料；第 23 项「本人述职」将在导出时自动生成初稿。")

    # ---------------- 一键导出职称申报包 ----------------
    st.markdown("<div style='height:6px'></div>", unsafe_allow_html=True)
    section_title("一键导出职称申报包", "生成可直接填报/打印的合订材料；不改变年度封存状态")
    ai_ready = bool(ai.enabled and ai.configured)
    e1, e2 = st.columns([1.3, 2.4])
    with e1:
        use_ai = st.checkbox(
            "使用大模型润色本人述职初稿（如有配置）",
            value=ai_ready,
            disabled=not ai_ready,
            key="title_use_ai",
            help="将把材料标题、类别、日期与统计摘要发送给已配置的大模型；失败或未配置时自动回退为数据驱动模板。",
        )
    with e2:
        st.caption("导出内容：职称申报总台账.xlsx（23项对照 / 达标体检 / 分类统计 / 材料台账）/ 12类佐证材料/ 本人述职_AI初稿.docx / 完整压缩包")
    export_col1, export_col2 = st.columns([1.7, 2.4])
    with export_col1:
        export_clicked = st.button(
            "一键导出职称申报包",
            key="title_export_btn",
            type="primary",
            use_container_width=True,
            disabled=not all_title_materials,
        )
    with export_col2:
        if not all_title_materials:
            st.caption("暂无可导出的职称材料。请先完成材料归档并勾选「职称评聘」场景。")
        elif rule.get("is_example"):
            st.caption("当前规则为示例模板，导出包将显著标注「示例规则 / 非官方政策」。")
        else:
            st.caption("导出会保留历史版本，不覆盖之前生成的申报包。")
    if export_clicked and all_title_materials:
        from app.services import exporter

        with st.spinner("正在生成职称申报包，请稍候…"):
            try:
                result = exporter.export_title(
                    lib,
                    rule_path=rule_path,
                    profile=profile,
                    materials=None,
                    use_ai=bool(use_ai and ai_ready),
                )
            except MaterialHubError as exc:
                st.session_state["_sc_flashes"] = [
                    {"kind": "error", "title": "职称申报包导出未完成", "detail": str(exc)}
                ]
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.session_state["_sc_flashes"] = [
                    {"kind": "error", "title": "职称申报包导出异常", "detail": f"{type(exc).__name__}: {exc}"}
                ]
                st.rerun()
        st.session_state["_title_export_result"] = {"signature": signature, "result": result}
        st.session_state["_sc_flashes"] = [
            {
                "kind": "success",
                "title": f"已生成职称申报包：{rule.get('name', '')}",
                "detail": f"共 {result.get('count', 0)} 份佐证材料，已复制到独立申报包目录并生成压缩包；年度封存状态未改变。",
            }
        ]
        st.rerun()

    if all_title_materials:
        st.caption(
            "边界提示：达标状态由本地材料与规则自动计算；系统不替代学校审核。请以最新评审文件为准，并在导出后核对台账与原件。"
        )
