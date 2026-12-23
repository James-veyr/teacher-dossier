"""材料底库：检索、查看、修订元数据、解除封存、回收站删除。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from app.constants import CATEGORIES, CATEGORY_BY_CODE, DEFAULT_SCENARIOS, SCENARIOS
from app.errors import MaterialHubError
from app.models import Material, MaterialPayload
from app.services import archive as archive_service
from app.services.events import log_event
from app.services.materials import filter_materials, get_material, list_materials
from app.ui.components import (
    callout,
    empty_state,
    esc,
    format_cn_datetime,
    go_to,
    human_size,
    mobile_cards_html,
    page_header,
    pill,
    section_title,
    source_label,
)
from app.utils import (
    format_cn_datetime,
    iso_date,
    lines_from_textarea,
    normalize_title,
    today,
)


def _open_path(path: Path, *, select: bool = False) -> None:
    try:
        if select and path.exists():
            subprocess.Popen(["explorer", f"/select,{path}"])
        elif path.exists():
            os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception as exc:  # noqa: BLE001
        st.warning(f"无法打开：{exc}")


def _materials_dataframe(items: list[Material]) -> pd.DataFrame:
    rows = []
    for m in items:
        cat = CATEGORY_BY_CODE.get(m.category)
        period = "—"
        if m.start_date or m.end_date:
            period = f"{m.start_date or '—'} ~ {m.end_date or '—'}"
        score = "" if m.score_or_amount is None else f"{m.score_or_amount:g} {m.amount_unit}".strip()
        rows.append(
            {
                "材料名称": m.title,
                "类别": f"{m.category} / {cat.name}" if cat else m.category,
                "认定日期": m.effective_date or "待补",
                "起止周期": period,
                "适用场景": " / ".join(m.scenarios),
                "量化指标": score,
                "年度封存": "已封存" if m.is_annual_claimed else "可申报",
            }
        )
    return pd.DataFrame(rows)


def _render_edit_form(lib, m: Material) -> None:
    current_fields = m.fields if isinstance(m.fields, dict) else {}
    cat_index = [c.code for c in CATEGORIES].index(m.category) if m.category in CATEGORY_BY_CODE else 11
    score_text = "" if m.score_or_amount is None else f"{m.score_or_amount:g}"
    with st.expander("修订材料信息（分类 / 名称 / 日期变更会自动迁移归档文件）", expanded=False):
        with st.form(f"library_edit_{m.id}", clear_on_submit=False):
            c1, c2 = st.columns([1.0, 1.6])
            with c1:
                category = st.selectbox(
                    "归档类别",
                    options=[c.code for c in CATEGORIES],
                    index=cat_index,
                    format_func=lambda c: f"{c} / {CATEGORY_BY_CODE[c].name}",
                    key=f"lib_{m.id}_category",
                )
                scenarios = st.multiselect(
                    "适用场景",
                    options=list(SCENARIOS),
                    default=[s for s in m.scenarios if s in SCENARIOS],
                    key=f"lib_{m.id}_scenarios",
                )
                project_group = st.text_input("关联项目组", value=m.project_group, key=f"lib_{m.id}_group")
            with c2:
                title = st.text_input("规范材料名称（不带日期前缀）", value=m.title, key=f"lib_{m.id}_title")
                subject = st.text_input("材料主体姓名", value=m.subject_name, key=f"lib_{m.id}_subject")
                tags_text = st.text_input("标签（逗号分隔）", value=", ".join(m.tags), key=f"lib_{m.id}_tags")
            d1, d2, d3 = st.columns(3)
            with d1:
                effective = st.text_input("认定日期（必填）", value=m.effective_date or "", placeholder="YYYY-MM-DD", key=f"lib_{m.id}_eff")
            with d2:
                start = st.text_input("开始日期", value=m.start_date or "", placeholder="YYYY-MM-DD", key=f"lib_{m.id}_start")
            with d3:
                end = st.text_input("结束日期", value=m.end_date or "", placeholder="YYYY-MM-DD", key=f"lib_{m.id}_end")
            s1, s2, s3 = st.columns([0.8, 0.8, 1.8])
            with s1:
                score = st.text_input("量化指标", value=score_text, placeholder="可留空", key=f"lib_{m.id}_score")
            with s2:
                unit = st.text_input("单位", value=m.amount_unit, placeholder="学时 / 课时 / 万元", key=f"lib_{m.id}_unit")
            with s3:
                pass
            fields_text = st.text_area(
                "结构化字段（JSON）",
                value=json.dumps(current_fields, ensure_ascii=False, indent=2),
                height=160,
                key=f"lib_{m.id}_fields",
            )
            notes = st.text_area("备注", value=m.notes, height=68, key=f"lib_{m.id}_notes")
            submitted = st.form_submit_button("保存修订", type="primary", use_container_width=True, key=f"lib_{m.id}_save")
        if submitted:
            try:
                fields_obj = json.loads(fields_text.strip() or "{}")
                if not isinstance(fields_obj, dict):
                    raise ValueError("结构化字段必须是 JSON 对象")
                score_val = None
                if score.strip():
                    score_val = float(score.strip())
                    if score_val < 0:
                        raise ValueError("量化指标不能为负数")
                payload = MaterialPayload(
                    category=category,
                    title=title,
                    effective_date=effective.strip() or None,
                    start_date=start.strip() or None,
                    end_date=end.strip() or None,
                    project_group=project_group.strip(),
                    scenarios=scenarios,
                    score_or_amount=score_val,
                    amount_unit=unit.strip(),
                    fields=fields_obj,
                    notes=notes.strip(),
                    tags=lines_from_textarea(tags_text),
                    ownership="own",
                    subject_name=subject.strip(),
                    ownership_evidence=m.ownership_evidence,
                    confidence=m.confidence,
                )
                updated = archive_service.update_material(lib, m.id, payload)
                st.session_state["_sc_flashes"] = [
                    {
                        "kind": "success",
                        "title": f"已保存修订：{updated.title}",
                        "detail": f"标准文件名：{updated.standard_name}；总台账已同步。",
                    }
                ]
                st.rerun()
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                st.session_state["_sc_flashes"] = [
                    {"kind": "error", "title": "修订未保存", "detail": f"请检查字段格式：{exc}"}
                ]
                st.rerun()
            except MaterialHubError as exc:
                st.session_state["_sc_flashes"] = [{"kind": "error", "title": "修订未保存", "detail": str(exc)}]
                st.rerun()


def _bulk_payload(m: Material, **overrides: Any) -> MaterialPayload:
    """Keep every existing field intact while changing one bulk attribute."""
    data: dict[str, Any] = {
        "category": m.category,
        "title": m.title,
        "effective_date": m.effective_date or "",
        "start_date": m.start_date,
        "end_date": m.end_date,
        "project_group": m.project_group,
        "scenarios": list(m.scenarios),
        "score_or_amount": m.score_or_amount,
        "amount_unit": m.amount_unit,
        "fields": dict(m.fields or {}),
        "notes": m.notes,
        "tags": list(m.tags or []),
        "ownership": m.ownership or "own",
        "subject_name": m.subject_name,
        "ownership_evidence": m.ownership_evidence,
        "confidence": m.confidence,
    }
    data.update(overrides)
    return MaterialPayload(**data)


def _render_bulk_edit(lib, items: list[Material]) -> None:
    """Bulk reclassify / tag / seal from the library instead of 22 one-off forms."""
    if st.session_state.pop("_sc_clear_lib_bulk", False):
        st.session_state.pop("lib_bulk_ids", None)
    ids = [m.id for m in items]
    by_id = {m.id: m for m in items}
    with st.expander(f"批量整理 / 同时处理多份材料（当前筛选 {len(ids)} 份）", expanded=False):
        st.caption("批量操作只改元数据或年度封存，不移动原始扫描件；分类变更会同步迁移标准目录与总台账。")
        selected = st.multiselect(
            "选择要批量整理的材料",
            options=ids,
            format_func=lambda mid: f"{by_id[mid].title}（{by_id[mid].effective_date or '日期待补'}）",
            key="lib_bulk_ids",
            placeholder="勾选一份或多份材料…",
        )
        action = st.selectbox(
            "批量动作",
            options=["追加场景标签", "追加自定义标签", "修改归档类别", "封存年度材料", "解除年度封存"],
            key="lib_bulk_action",
        )
        target_value = ""
        target_category = ""
        claim_label = ""
        if action == "追加场景标签":
            target_value = st.selectbox("要加入的场景", options=list(SCENARIOS), key="lib_bulk_scenario")
        elif action == "追加自定义标签":
            target_value = st.text_input("要加入的标签（逗号或换行分隔）", key="lib_bulk_tag", placeholder="如：2026、教科研")
        elif action == "修改归档类别":
            target_category = st.selectbox(
                "目标归档类别",
                options=[c.code for c in CATEGORIES],
                format_func=lambda code: f"{code} / {CATEGORY_BY_CODE[code].name}",
                key="lib_bulk_category",
            )
        elif action == "封存年度材料":
            claim_label = st.text_input(
                "封存标签（写进材料的「已报」记录）",
                value=f"{today().year}年度业绩已报",
                key="lib_bulk_claim_label",
                help="封存后材料不会进入后续年度申报包；可在下方「解除年度封存」撤销。",
            )
        st.caption("列表只显示当前筛选结果；切换筛选后已选的不可见条目不会包含在本次操作中。")
        if st.button("应用批量操作", key="lib_bulk_apply", type="primary", use_container_width=False, disabled=not selected):
            chosen = [by_id[i] for i in selected if i in by_id]
            try:
                if action == "追加场景标签":
                    for m in chosen:
                        new_scenarios = list(dict.fromkeys([*m.scenarios, target_value]))
                        archive_service.update_material(lib, m.id, _bulk_payload(m, scenarios=new_scenarios))
                    detail = f"已为 {len(chosen)} 份材料追加场景「{target_value}」"
                elif action == "追加自定义标签":
                    new_tags = [t.strip() for t in str(target_value).replace("，", ",").replace("\n", ",").split(",") if t.strip()]
                    if not new_tags:
                        raise ValueError("请至少填写一个标签")
                    for m in chosen:
                        archive_service.update_material(lib, m.id, _bulk_payload(m, tags=list(dict.fromkeys([*m.tags, *new_tags]))))
                    detail = f"已为 {len(chosen)} 份材料追加标签：{'、'.join(new_tags)}"
                elif action == "修改归档类别":
                    changed = 0
                    for m in chosen:
                        if m.category != target_category:
                            archive_service.update_material(lib, m.id, _bulk_payload(m, category=target_category))
                            changed += 1
                    detail = f"已把 {changed} 份材料迁移到「{target_category} / {CATEGORY_BY_CODE[target_category].name}」"
                elif action == "封存年度材料":
                    if not str(claim_label).strip():
                        raise ValueError("封存标签不能为空")
                    result = archive_service.claim_materials(lib, [m.id for m in chosen], str(claim_label).strip())
                    detail = (
                        f"本次新封存 {result.get('newly_claimed', 0)} 份，"
                        f"已封存同标签 {result.get('already_same', 0)} 份，"
                        f"已被其他年度封存 {result.get('locked_other', 0)} 份"
                    )
                else:
                    changed = archive_service.unclaim_materials(lib, [m.id for m in chosen])
                    detail = f"已解除 {changed} 份材料的年度封存；已导出的历史包不受影响"
                st.session_state["_sc_clear_lib_bulk"] = True
                st.session_state["_sc_flashes"] = [{"kind": "success", "title": "批量整理已完成", "detail": detail}]
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.session_state["_sc_flashes"] = [{"kind": "error", "title": "批量整理未完成", "detail": str(exc)}]
                st.rerun()


def _render_detail(lib, m: Material) -> None:
    cat = CATEGORY_BY_CODE.get(m.category)
    path = lib.root / m.stored_path
    left, right = st.columns([0.34, 0.66], gap="large")
    with left:
        preview = lib.previews_dir / f"{m.file_md5}.jpg"
        if preview.exists():
            st.image(str(preview), caption="归档原件首页", width="stretch")
        elif path.exists() and path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            st.image(str(path), caption="归档原件", width="stretch")
        else:
            st.markdown(
                """<div class="sc-empty" style="padding:2rem 1rem;">
                  <div class="emblem">▤</div><h3 style="font-size:.95rem !important;">已归档原件</h3>
                  <p style="font-size:.78rem;">可点击右侧按钮打开本地文件查看。</p>
                </div>""",
                unsafe_allow_html=True,
            )
    with right:
        st.markdown(
            f"""<div class="sc-card" style="padding:17px 18px;">
              <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:12px;">
                <div>
                  <div style="font-size:1.25rem;font-weight:800;color:var(--sc-ink);line-height:1.45;">{esc(m.title)}</div>
                  <div class="sc-card-sub">标准文件名：{esc(m.standard_name)}</div>
                </div>
                {pill(f"{cat.code} / {cat.name}" if cat else m.category, "teal")}
              </div>
              <div style="display:flex;flex-wrap:wrap;gap:6px;margin:11px 0 8px 0;">
                {''.join(pill(s, 'blue' if s == '职称评聘' else 'teal' if s == '年度业绩' else 'slate') for s in m.scenarios)}
                {pill('年度已封存', 'amber') if m.is_annual_claimed else pill('年度可申报', 'slate')}
                {pill('本人', 'teal', dot=True) if m.ownership == 'own' else pill('待确认', 'amber')}
              </div>
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:0 24px;margin-top:6px;">
                <div>
                  <div class="sc-kv"><span class="k">认定日期</span><span class="v">{esc(m.effective_date or '—')}</span></div>
                  <div class="sc-kv"><span class="k">起止周期</span><span class="v">{esc((m.start_date or m.end_date) and f'{m.start_date or "—"} ~ {m.end_date or "—"}' or '—')}</span></div>
                  <div class="sc-kv"><span class="k">量化指标</span><span class="v">{esc('' if m.score_or_amount is None else f'{m.score_or_amount:g} {m.amount_unit}') or '—'}</span></div>
                </div>
                <div>
                  <div class="sc-kv"><span class="k">关联项目组</span><span class="v">{esc(m.project_group or '—')}</span></div>
                  <div class="sc-kv"><span class="k">来源</span><span class="v">{esc(source_label(m.source))}</span></div>
                  <div class="sc-kv"><span class="k">归档时间</span><span class="v">{esc(format_cn_datetime(m.created_at))}</span></div>
                </div>
              </div>
            </div>""",
            unsafe_allow_html=True,
        )
        b1, b2, b3 = st.columns([1.2, 1.3, 1.3])
        with b1:
            if path.exists():
                with open(path, "rb") as fh:
                    data = fh.read()
                st.download_button(
                    "下载原件副本",
                    data=data,
                    file_name=m.standard_name,
                    mime="application/octet-stream",
                    key=f"lib_download_{m.id}",
                    use_container_width=True,
                )
        with b2:
            if st.button("在文件夹中显示", key=f"lib_open_folder_{m.id}", use_container_width=True):
                _open_path(path, select=True)
        with b3:
            if st.button("打开归档文件", key=f"lib_open_{m.id}", use_container_width=True):
                _open_path(path)
        if m.claimed_records:
            st.caption("封存记录：" + "；".join(m.claimed_records))
            if st.button("解除全部年度封存", key=f"lib_unclaim_{m.id}", use_container_width=False):
                n = archive_service.unclaim_materials(lib, [m.id])
                st.session_state["_sc_flashes"] = [
                    {
                        "kind": "info",
                        "title": f"已解除年度封存：{m.title}",
                        "detail": "该材料将重新出现在对应年度区间的可申报列表中；已导出的历史申报包文件不受影响。",
                    }
                ]
                st.rerun()
        fields = m.fields if isinstance(m.fields, dict) else {}
        if fields:
            rows = "".join(
                f'<div class="sc-kv"><span class="k">{esc(k)}</span><span class="v">{esc(v)}</span></div>'
                for k, v in fields.items()
                if v not in (None, "", [])
            )
            st.markdown(f'<div class="sc-card" style="padding:13px 16px;margin-top:10px;"><div class="sc-card-title" style="font-size:.9rem;margin-bottom:7px;">结构化字段</div>{rows}</div>', unsafe_allow_html=True)
        if m.notes:
            st.caption("备注：" + m.notes)
        if m.ownership_evidence:
            with st.expander("归属依据与来源路径", expanded=False):
                st.write(m.ownership_evidence)
                if m.source_path:
                    st.code(m.source_path)
                st.caption(f"原始文件名：{m.original_name} / 文件大小：{human_size(m.file_size)} / MD5：{m.file_md5}")

    _render_edit_form(lib, m)

    with st.expander("移入回收站（从底库与总台账移除）", expanded=False):
        st.caption("会把归档副本移动到 `_回收站`，数据库索引同步移除。扫描原件、收件箱或微信原件不受影响。")
        confirmed = st.checkbox("我已确认要把这份材料移出底库", key=f"lib_delete_confirm_{m.id}")
        if st.button("移入回收站", key=f"lib_delete_{m.id}", disabled=not confirmed, use_container_width=False):
            try:
                dest = archive_service.delete_material(lib, m.id)
                st.session_state["_sc_flashes"] = [
                    {
                        "kind": "info",
                        "title": f"已移入回收站：{m.title}",
                        "detail": f"回收站文件：{dest.name if dest else '原件不存在，仅移除索引'}。总台账已同步。",
                    }
                ]
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.session_state["_sc_flashes"] = [{"kind": "error", "title": "移除失败", "detail": str(exc)}]
                st.rerun()


def render(lib) -> None:
    all_items = list_materials(lib)
    page_header(
        "LIBRARY / 材料底库",
        "一套原件，多个视角",
        "这里是唯一永久底库：12 类标准目录 + 一份 SQLite 索引。修订分类或日期会同步迁移文件名；年度封存只影响年度视图，不影响职称评聘汇总。",
        pill(f"共 {len(all_items)} 份材料", "teal"),
    )
    if not all_items:
        empty_state(
            "▤",
            "材料底库还是空的",
            "从上传第一份材料开始。通过人工复核确认后，原件会按 YYYY-MM-DD_材料名称 规范存入 12 类目录，并自动进入全量总台账。",
        )
        c1, c2, _ = st.columns([1.2, 1.2, 2.4])
        with c1:
            if st.button("上传第一份材料", key="lib_empty_upload", type="primary", use_container_width=True):
                go_to("intake")
        with c2:
            if st.button("查看待复核队列", key="lib_empty_review", use_container_width=True):
                go_to("review")
        return

    f1, f2, f3, f4 = st.columns([1.5, 1.25, 0.95, 0.85])
    with f1:
        query = st.text_input("搜索材料", placeholder="名称、正文提取字段、姓名、标签…", key="lib_search", label_visibility="collapsed")
    with f2:
        cats = st.multiselect(
            "按类别筛选",
            options=[c.code for c in CATEGORIES],
            format_func=lambda c: f"{c} / {CATEGORY_BY_CODE[c].short_name}",
            key="lib_filter_categories",
            placeholder="全部 12 类",
            label_visibility="collapsed",
        )
    with f3:
        scenario = st.selectbox(
            "按场景筛选",
            options=["全部场景", *SCENARIOS],
            key="lib_filter_scenario",
            label_visibility="collapsed",
        )
    with f4:
        claimed_only = st.checkbox("仅看已封存", key="lib_filter_claimed")
    filtered = filter_materials(
        all_items,
        categories=cats or None,
        scenario=None if scenario == "全部场景" else scenario,
        search=query,
        only_claimed=claimed_only,
    )
    st.caption(f"当前显示 {len(filtered)} / {len(all_items)} 份 / 点击列头可按列排序 / 下方选择条目查看或修订")
    if not filtered:
        callout("没有符合条件的材料", "试试更换关键词、清空类别或场景筛选。", tone="plain")
    else:
        _render_bulk_edit(lib, filtered)
        df = _materials_dataframe(filtered)
        with st.container(key="sc_table_library"):
            st.dataframe(
                df,
                hide_index=True,
                width="stretch",
                height=min(430, max(108, 36 * len(df) + 42)),
                column_config={
                    "材料名称": st.column_config.TextColumn(width="large"),
                    "类别": st.column_config.TextColumn(width="medium"),
                    "适用场景": st.column_config.TextColumn(width="medium"),
                    "年度封存": st.column_config.TextColumn(width="small"),
                },
            )
        st.markdown(
            mobile_cards_html(
                (
                    m.title,
                    (
                        ("类别", f"{m.category} / {CATEGORY_BY_CODE[m.category].name}" if m.category in CATEGORY_BY_CODE else m.category),
                        ("认定日期", m.effective_date or "待补"),
                        ("场景", " / ".join(m.scenarios)),
                        ("量化指标", "" if m.score_or_amount is None else f"{m.score_or_amount:g} {m.amount_unit}".strip()),
                        ("年度封存", "已封存" if m.is_annual_claimed else "可申报"),
                    ),
                )
                for m in filtered
            ),
            unsafe_allow_html=True,
        )
        ids = [m.id for m in filtered]
        if st.session_state.get("lib_selected") not in ids:
            st.session_state["lib_selected"] = ids[0]
        selected_id = st.selectbox(
            "选择要查看或修订的材料",
            options=ids,
            format_func=lambda mid: next(
                (f"{m.category} / {m.title}（{m.effective_date or '日期待补'}）" for m in filtered if m.id == mid),
                str(mid),
            ),
            key="lib_selected",
        )
        selected = get_material(lib, selected_id)
        if selected:
            st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
            section_title("材料详情", "原件只保存一份；字段修订会立即反映到总台账")
            _render_detail(lib, selected)
