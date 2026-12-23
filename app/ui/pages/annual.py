"""年度业绩视图：自由区间、防重复封存、一键导出年度材料包。"""

from __future__ import annotations

import hashlib
import os
import subprocess
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

from app.constants import CATEGORY_BY_CODE
from app.errors import MaterialHubError
from app.services.materials import annual_view
from app.services.profiles import get_active_profile
from app.services.settings import get_ai_settings
from app.ui.components import (
    callout,
    empty_state,
    esc,
    go_to,
    human_size,
    metric_cards,
    mobile_cards_html,
    page_header,
    pill,
    section_title,
)
from app.utils import now_dt, today

PRESETS = ["自然年", "学年", "自定义区间"]


def _query_text(name: str) -> str:
    try:
        value = st.query_params.get(name, "")
        if isinstance(value, list):
            value = value[0] if value else ""
        return str(value or "")
    except Exception:
        return ""


def _sync_query_text(name: str, value: str) -> None:
    try:
        if _query_text(name) != str(value):
            st.query_params[name] = str(value)
    except Exception:
        pass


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


def _year_options() -> list[int]:
    current = today().year
    return list(range(current + 1, current - 7, -1))


def _period_controls() -> tuple[str, str, str, str] | None:
    """返回 (preset, start, end, label)；若日期无效则返回 None。"""
    current = today().year
    if "annual_preset" not in st.session_state and _query_text("annual_preset") in PRESETS:
        st.session_state["annual_preset"] = _query_text("annual_preset")
    pre = st.radio("统计口径", PRESETS, horizontal=True, key="annual_preset", label_visibility="collapsed")
    _sync_query_text("annual_preset", pre)
    if pre == "自然年":
        c1, c2 = st.columns([1.1, 3.1])
        with c1:
            years = _year_options()
            idx = years.index(current) if current in years else 0
            if "annual_year" not in st.session_state:
                try:
                    q_year = int(_query_text("annual_year"))
                    if q_year in years:
                        st.session_state["annual_year"] = q_year
                except ValueError:
                    pass
            year = st.selectbox("统计年度", options=years, index=idx, key="annual_year", format_func=lambda y: f"{y} 年")
            _sync_query_text("annual_year", str(year))
        start = f"{year:04d}-01-01"
        end = f"{year:04d}-12-31"
        label = f"{year}年度业绩"
        with c2:
            st.caption(f"自然年口径：{start} 至 {end}（两端均包含）。如学校按其他周期截稿，请切换「自定义区间」。")
    elif pre == "学年":
        c1, c2 = st.columns([1.1, 3.1])
        with c1:
            options = _year_options()
            default_start = current if today().month >= 8 else current - 1
            idx = options.index(default_start) if default_start in options else 0
            if "annual_academic_year" not in st.session_state:
                try:
                    q_sy = int(_query_text("annual_academic_year"))
                    if q_sy in options:
                        st.session_state["annual_academic_year"] = q_sy
                except ValueError:
                    pass
            sy = st.selectbox(
                "起始学年",
                options=options,
                index=idx,
                key="annual_academic_year",
                format_func=lambda y: f"{y}–{y + 1} 学年",
            )
            _sync_query_text("annual_academic_year", str(sy))
        start = f"{sy:04d}-09-01"
        end = f"{sy + 1:04d}-08-31"
        label = f"{sy}-{sy + 1}学年业绩"
        with c2:
            st.caption(f"学年口径：{start} 至 {end}（按 9 月 1 日—次年 8 月 31 日；可在自定义区间中调整）。")
    else:
        c1, c2, c3 = st.columns([0.9, 0.9, 1.8])
        with c1:
            if "annual_custom_start" not in st.session_state:
                try:
                    st.session_state["annual_custom_start"] = date.fromisoformat(_query_text("annual_custom_start"))
                except ValueError:
                    pass
            start_date = st.date_input(
                "开始日期",
                value=date(current, 1, 1),
                key="annual_custom_start",
                format="YYYY-MM-DD",
            )
        with c2:
            if "annual_custom_end" not in st.session_state:
                try:
                    st.session_state["annual_custom_end"] = date.fromisoformat(_query_text("annual_custom_end"))
                except ValueError:
                    pass
            end_date = st.date_input(
                "结束日期",
                value=date(current, 12, 31),
                key="annual_custom_end",
                format="YYYY-MM-DD",
            )
        with c3:
            if "annual_custom_label" not in st.session_state and _query_text("annual_custom_label"):
                st.session_state["annual_custom_label"] = _query_text("annual_custom_label")
            label_input = st.text_input(
                "本次申报周期名称（用于文件夹与文件名）",
                value=f"{current}年度业绩",
                key="annual_custom_label",
                help="例如：2026年度业绩、2025-2026学年业绩、2026年职称预申报业绩。不要包含 / \\ : * ? 等字符。",
            )
        start, end = start_date.isoformat(), end_date.isoformat()
        label = label_input.strip()
        _sync_query_text("annual_custom_start", start)
        _sync_query_text("annual_custom_end", end)
        _sync_query_text("annual_custom_label", label)
        if date.fromisoformat(start) > date.fromisoformat(end):
            callout("起止日期顺序不正确", "结束日期不能早于开始日期，请重新选择统计周期。", tone="error", icon="!")
            return None
        if not label:
            callout("请填写申报周期名称", "这个名称会用于导出文件夹和汇总表文件名，例如「2026年度业绩」。", tone="warning", icon="!")
            return None
        from app.utils import safe_filename

        clean_label = safe_filename(label, max_len=50, default="年度业绩")
        if clean_label != label:
            callout("周期名称包含不可用字符", f"请使用简洁的名称，例如「{clean_label}」。", tone="warning", icon="!")
            return None
    return pre, start, end, label


def _annual_rows(items) -> pd.DataFrame:
    rows = []
    for i, m in enumerate(items, start=1):
        cat = CATEGORY_BY_CODE.get(m.category)
        rows.append(
            {
                "序号": i,
                "材料类别": f"{m.category} / {cat.short_name}" if cat else m.category,
                "材料名称": m.title,
                "认定日期": m.effective_date or "待补",
                "起止周期": (f"{m.start_date or '—'} ~ {m.end_date or '—'}" if (m.start_date or m.end_date) else "—"),
                "量化指标": ("" if m.score_or_amount is None else f"{m.score_or_amount:g} {m.amount_unit}".strip()),
            }
        )
    return pd.DataFrame(rows)


def _export_result_card(lib, signature: str, label: str) -> None:
    stored = st.session_state.get("_annual_export_result") or {}
    if stored.get("signature") != signature:
        return
    result = stored.get("result") or {}
    dir_path = Path(result.get("dir", ""))
    zip_path = Path(result.get("zip", "")) if result.get("zip") else None
    claimed = bool(result.get("claimed"))
    claim_info = result.get("claim") or {}
    ai_summary = result.get("summary") or {}
    ai_source = ai_summary.get("source", "template")
    ai_note = "模板自动起草" if ai_source != "ai" else "大模型润色"
    warnings = result.get("warnings") or []
    warnings_html = "".join(f"<div>{esc(w)}</div>" for w in warnings[:5])
    card_html = f"""<div class="sc-result">
          <div class="sc-result-head">
            <div class="sc-result-copy">
              <div class="sc-result-eyebrow">年度申报包已生成</div>
              <div class="sc-result-title">{esc(label)}，共 {int(result.get('count', 0))} 份佐证材料</div>
              <div class="sc-result-meta">汇总表 / 分类佐证副本 / 个人工作总结初稿（{esc(ai_note)}）/ 版本 v{esc(result.get('version', 1))}</div>
            </div>
            <div class="sc-result-tags">
              {pill('年度已封存' if claimed else '尚未封存', 'amber')}
              {pill(ai_note, 'slate')}
            </div>
          </div>
          <div class="sc-result-path">{esc(str(dir_path))}</div>
          {f'<div class="sc-result-warn">{warnings_html}</div>' if warnings_html else ''}
        </div>"""
    # 避免条件行产生纯空白行：Streamlit Markdown 会把后续缩进的 </div> 误解析成代码块。
    st.markdown("\n".join(line for line in card_html.splitlines() if line.strip()), unsafe_allow_html=True)
    c1, c2, c3 = st.columns([1.05, 1.2, 1.35])
    with c1:
        if st.button("打开申报包目录", key="annual_open_dir", type="primary", use_container_width=True):
            _open_path(dir_path)
    with c2:
        if zip_path and zip_path.exists():
            if st.button("在文件夹中显示压缩包", key="annual_open_zip", use_container_width=True):
                _open_path(zip_path, select=True)
    with c3:
        if claimed:
            n = int(claim_info.get("newly_claimed", 0))
            st.caption(f"已为 {n} 份材料写入「{esc(result.get('claim_label', ''))}」封存记录；已封存成果不会再次出现在后续可申报列表。")
            if st.button("去材料底库解除封存", key="annual_result_unseal", use_container_width=True):
                go_to("library")


def render(lib) -> None:
    profile = get_active_profile(lib)
    ai = get_ai_settings(lib)
    page_header(
        "ANNUAL VIEW / 年度业绩",
        "年度业绩，按自己的周期来整理",
        "灵活选择自然年、学年或学校提前截稿口径。已封存的成果会被自动过滤，避免跨年重复申报；选定成果后一键生成汇总表、佐证材料包和工作总结初稿。",
    )
    period = _period_controls()
    if period is None:
        return
    preset, start, end, label = period
    signature = hashlib.md5(f"{preset}|{start}|{end}|{label}".encode("utf-8")).hexdigest()[:12]
    st.markdown(
        f"<div style='display:flex;gap:6px;flex-wrap:wrap;margin:-2px 0 12px 0;'>{pill(preset, 'slate')} {pill(f'{start} → {end}', 'slate')} {pill(label, 'teal')}</div>",
        unsafe_allow_html=True,
    )

    view = annual_view(lib, start, end)
    eligible = view["eligible"]
    locked = view["locked"]
    matched = view["matched"]
    categories = len({m.category for m in matched})

    _export_result_card(lib, signature, label)

    metric_cards(
        [
            {
                "label": "可申报成果",
                "value": len(eligible),
                "suffix": "项",
                "foot": f"位于 {start} 至 {end} 的「年度业绩」材料",
                "icon": "▦",
                "tone": "",
            },
            {
                "label": "本周期命中",
                "value": len(matched),
                "suffix": "项",
                "foot": f"覆盖 {categories} / 12 个材料类别",
                "icon": "◈",
                "tone": "blue",
            },
            {
                "label": "年度已封存",
                "value": len(locked),
                "suffix": "项",
                "foot": "不重复纳入年度申报包；职称评聘仍纳入",
                "icon": "◆",
                "tone": "amber",
            },
            {
                "label": "当前申报人",
                "value": esc(profile.name or "待完善"),
                "suffix": "",
                "foot": f"{profile.school or '未填写单位'} / {profile.department or '未填写学院'}",
                "icon": "人",
                "tone": "slate",
            },
        ]
    )

    if locked:
        callout(
            f"本周期有 {len(locked)} 项成果已被封存",
            "它们不会出现在下方可申报列表，也不能再次纳入新的年度申报包，防止重复申报；如确需调整，请到「材料底库」解除对应材料的年度封存。",
            tone="warning",
            icon="!",
        )

    section_title("可申报成果", "默认全选；可按需取消不想纳入本次申报包的条目")
    if not eligible:
        empty_state(
            "▦",
            f"{label} 暂无可申报成果",
            "请确认材料已经人工确认归档、勾选「年度业绩」场景，并且认定日期或起止周期与当前统计区间有交集。若材料此前已封存，请先在材料底库解除封存。",
        )
        c1, c2, c3, _ = st.columns([1.1, 1.05, 1.0, 2.2])
        with c1:
            if st.button("进入智能归档", key="annual_empty_upload", type="primary", use_container_width=True):
                go_to("intake")
        with c2:
            if st.button("打开材料底库", key="annual_empty_library", use_container_width=True):
                go_to("library")
        with c3:
            if st.button("去人工复核", key="annual_empty_review", use_container_width=True):
                go_to("review")
    else:
        with st.container(key="sc_table_annual"):
            st.dataframe(
                _annual_rows(eligible),
                hide_index=True,
                width="stretch",
                height=min(400, max(90, 37 * len(eligible) + 40)),
                column_config={
                    "材料名称": st.column_config.TextColumn(width="large"),
                    "材料类别": st.column_config.TextColumn(width="medium"),
                    "起止周期": st.column_config.TextColumn(width="medium"),
                },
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
                    ),
                )
                for m in eligible
            ),
            unsafe_allow_html=True,
        )
        valid_ids = [m.id for m in eligible]
        sel_key = f"annual_select_{signature}"
        # 在控件创建之前修正失效选择（已归档/已封存/被移除的 id）。
        if sel_key in st.session_state and isinstance(st.session_state.get(sel_key), list):
            current_sel = [int(x) for x in st.session_state[sel_key] if int(x) in set(valid_ids)]
            if current_sel != st.session_state[sel_key]:
                st.session_state[sel_key] = current_sel
        selected_ids = st.multiselect(
            "选择纳入本次申报包的成果",
            options=valid_ids,
            default=valid_ids,
            format_func=lambda mid: next(
                (f"{m.effective_date or '日期待补'} / {m.title}" for m in eligible if m.id == mid), str(mid)
            ),
            key=sel_key,
            help="默认全选当前可申报成果。取消勾选的材料不会进入汇总表、佐证材料与总结初稿。",
        )
        st.caption(f"已选择 {len(selected_ids)} / {len(eligible)} 项。导出后会复制原件到独立的申报包目录，不会移动底库原件。")

        st.markdown("<div style='height:4px'></div>", unsafe_allow_html=True)
        ai_ready = bool(ai.enabled and ai.configured)
        opt1, opt2 = st.columns([1.1, 1.8])
        with opt1:
            claim_after = st.checkbox(
                "导出成功后封存所选材料（可选）",
                value=False,
                key="annual_claim_after",
                help=f"勾选后才会写入「{label}已报」标记，防止后续年度重复申报；不影响职称评聘全周期汇总。如只想先导出查看，请保持不勾选。",
            )
        with opt2:
            use_ai = st.checkbox(
                "使用大模型润色工作总结（如有配置；失败自动回退模板）",
                value=ai_ready,
                disabled=not ai_ready,
                key="annual_use_ai",
                help="将把本期材料统计摘要（非原件）发送给已配置的大模型；无论是否启用，都会生成可编辑的 Word 初稿。",
            )
        if not ai_ready:
            st.caption("当前为模板起草模式。到「AI 与系统」配置大模型后，可用模型润色工作总结语言。")
        if claim_after and selected_ids:
            names = "、".join(m.title for m in eligible if m.id in set(selected_ids))
            st.markdown(
                "<div class='sc-callout warning'><div class='ico'>!</div><div><strong>将同时封存所选材料</strong>"
                f"共 {len(selected_ids)} 项，封存后不会出现在后续年度申报包；如确需调整，可到「材料底库」解除。<br/>"
                f"<span class='sc-card-sub'>{esc(names[:220])}{'…' if len(names) > 220 else ''}</span></div></div>",
                unsafe_allow_html=True,
            )
        b1, b2 = st.columns([1.55, 2.5])
        with b1:
            export_clicked = st.button(
                "导出并封存所选材料" if claim_after else "一键导出年度材料包",
                key="annual_export_btn",
                type="primary",
                use_container_width=True,
                disabled=not selected_ids,
            )
        with b2:
            st.caption("生成：个人业绩汇总表.xlsx / 佐证材料打包/ / 个人工作总结_AI初稿.docx / 完整 zip")
        if export_clicked and selected_ids:
            from app.services import exporter

            with st.spinner("正在生成年度申报包，请稍候…"):
                try:
                    result = exporter.export_annual(
                        lib,
                        period_label=label,
                        start_date=start,
                        end_date=end,
                        material_ids=selected_ids,
                        claim_after_export=bool(claim_after),
                        use_ai=bool(use_ai and ai_ready),
                    )
                except MaterialHubError as exc:
                    st.session_state["_sc_flashes"] = [
                        {"kind": "error", "title": "年度材料包导出未完成", "detail": str(exc)}
                    ]
                    st.rerun()
                except Exception as exc:  # noqa: BLE001
                    st.session_state["_sc_flashes"] = [
                        {"kind": "error", "title": "年度材料包导出异常", "detail": f"{type(exc).__name__}: {exc}"}
                    ]
                    st.rerun()
            st.session_state["_annual_export_result"] = {"signature": signature, "result": result}
            claimed = bool(result.get("claimed"))
            st.session_state["_sc_flashes"] = [
                {
                    "kind": "success",
                    "title": f"已生成「{label}」年度材料包",
                    "detail": (
                        f"共 {result.get('count', 0)} 份材料，已复制到独立申报包目录"
                        + ("；所选成果已封存为已申报，不会重复申报。" if claimed else "；本次未封存，仍可再次导出。")
                    ),
                }
            ]
            st.rerun()

    if locked:
        with st.expander(f"查看本周期已封存材料（{len(locked)} 项）", expanded=False):
            with st.container(key="sc_table_annual_locked"):
                st.dataframe(
                    _annual_rows(locked),
                    hide_index=True,
                    width="stretch",
                    height=min(330, max(90, 37 * len(locked) + 40)),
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
                        ),
                    )
                    for m in locked
                ),
                unsafe_allow_html=True,
            )
            st.caption("年度封存不会影响「职称评聘」视图：职称申报仍会汇总全部符合场景的材料。")
            if st.button("去材料底库管理封存", key="annual_locked_go_library", use_container_width=False):
                go_to("library")

    if matched:
        with st.expander("本周期材料的认定口径说明", expanded=False):
            st.markdown(
                "- 只要材料带 **年度业绩** 场景，且认定日期或起止周期与统计区间有交集，即命中本周期。\n"
                "- 跨年项目（如 2025-09 至 2026-08）在两个年度视图中都可能出现；同一件成果封存后不会重复纳入新的年度申报包。\n"
                "- 每年是否需要重复报送请以学校通知为准；如确需重复使用，可先解除封存，再重新导出。\n"
                "- 认证日期与字段来自 AI 建议 + 人工确认，导出前请核对明细。"
            )
