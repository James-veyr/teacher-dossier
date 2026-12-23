"""人工复核台：逐项核对 AI 建议，确认归档 / 隔离 / 拒绝；支持批量确认与隔离恢复。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from app.constants import (
    CATEGORIES,
    CATEGORY_BY_CODE,
    CATEGORY_CODES,
    OWNERSHIP_LABELS,
    REVIEW_STATUS_LABELS,
    SCENARIOS,
)
from app.errors import MaterialHubError
from app.models import MaterialPayload, ReviewItem
from app.services import archive as archive_service
from app.services import review as review_service
from app.services.materials import list_materials
from app.services.profiles import get_active_profile
from app.ui.components import (
    callout,
    empty_state,
    esc,
    format_cn_datetime,
    go_to,
    human_size,
    ownership_pill,
    page_header,
    pill,
    review_source_pill,
    source_label,
)
from app.utils import format_cn_datetime as fmt_time, iso_date, lines_from_textarea, normalize_title

OWNER_CODES = ["own", "other", "uncertain"]
CAT_OPTIONS = list(CATEGORY_CODES)


def _confidence_tone(value: float) -> str:
    if value >= 0.8:
        return "teal"
    if value >= 0.55:
        return "amber"
    return "slate"


def _queue_label(item: ReviewItem) -> str:
    cat = CATEGORY_BY_CODE.get(item.hint_category)
    name = str(item.proposal.get("title") or item.original_name or "未命名材料").strip()
    if len(name) > 34:
        name = name[:32] + "…"
    return f"{name}  /  {cat.short_name if cat else '待分类'}  /  置信度 {item.confidence:.0%}"


def _bulk_section(lib, own_pending: list[ReviewItem]) -> None:
    if not own_pending:
        return
    if st.session_state.pop("_sc_clear_bulk", False):
        st.session_state.pop("review_bulk_select", None)
    with st.popover(f"批量确认 / {len(own_pending)} 条 AI 已明确判定为本人", use_container_width=False):
        st.caption(
            "批量操作只处理 AI 明确判定为「本人」且已有规范名称、认定日期的记录；待确认、非本人及字段缺失的条目会保留在队列中，请逐条复核。"
        )
        selected = st.multiselect(
            "勾选要按 AI 建议确认归档的材料",
            options=[it.id for it in own_pending],
            format_func=lambda rid: next((_queue_label(it) for it in own_pending if it.id == rid), str(rid)),
            key="review_bulk_select",
            placeholder="选择一个或多个条目…",
        )
        b1, b2 = st.columns([1.5, 2.5])
        with b1:
            clicked = st.button(
                f"确认所选并归档（{len(selected)}）",
                key="review_bulk_btn",
                type="primary",
                disabled=not selected,
                use_container_width=True,
            )
        with b2:
            st.caption("确认后按建议复制到 12 类底库，并更新总台账；不会移动任何原始扫描文件。")
        if clicked and selected:
            result = archive_service.archive_recommended_bulk(lib, selected)
            archived = result.get("archived", [])
            skipped = result.get("skipped", [])
            title = f"批量归档完成：成功 {len(archived)} 份，跳过 {len(skipped)} 份"
            if skipped:
                detail = "；".join(f"{s.get('name', '')}：{s.get('reason', '')}" for s in skipped[:5])
                if len(skipped) > 5:
                    detail += f" 等 {len(skipped)} 份"
                st.session_state["_sc_flashes"] = [
                    {"kind": "warning" if archived else "error", "title": title, "detail": detail}
                ]
            else:
                st.session_state["_sc_flashes"] = [{"kind": "success", "title": title}]
            st.session_state["_sc_clear_bulk"] = True
            st.rerun()


def _render_detail(lib, item: ReviewItem) -> None:
    p = item.proposal
    cat = CATEGORY_BY_CODE.get(item.hint_category) or CATEGORY_BY_CODE.get("12")
    title = normalize_title(str(p.get("title") or ""), item.original_name)
    engine = "大模型" if p.get("parser", {}).get("engine") == "llm" else "本地规则"
    st.markdown(
        f"""<div style="display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
          {review_source_pill(item)} {ownership_pill(item.ownership)} {pill(f"置信度 {item.confidence:.0%}", _confidence_tone(item.confidence))}
          {pill(f"AI 引擎：{engine}", "slate")}
        </div>
        <h2 style="font-family:var(--sc-display);font-size:1.55rem;line-height:1.45;font-weight:700;color:var(--sc-ink);letter-spacing:.01em;word-break:break-word;margin:0;">{esc(title)}</h2>
        <div class="sc-card-sub" style="margin-bottom:12px;">原始文件名：{esc(item.original_name)} / {human_size(item.file_size)} / 记录 #{item.id}</div>""",
        unsafe_allow_html=True,
    )

    preview_left, info_right = st.columns([0.72, 1.28], gap="medium")
    with preview_left:
        preview = (lib.root / item.preview_path) if item.preview_path else None
        if preview and preview.exists():
            st.image(str(preview), caption="首页预览", width="stretch")
        else:
            st.markdown(
                """<div class="sc-empty" style="padding:1.9rem .8rem;">
                  <div class="emblem">▤</div>
                  <h3 style="font-size:.92rem !important;">该格式暂无页面缩略图</h3>
                  <p style="font-size:.78rem;">DOCX / XLSX / TXT 已提取正文，可在下方「识别依据」查看。</p>
                </div>""",
                unsafe_allow_html=True,
            )
    with info_right:
        selected_cat = f"{cat.code} / {cat.name}"
        st.markdown(
            f"""<div class="sc-card" style="padding:14px 15px;margin-bottom:10px;">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px;">
                <h3 class="sc-card-title">AI 建议摘要</h3>
                <span class="sc-pill {_confidence_tone(item.confidence)}">建议类别：{esc(selected_cat)}</span>
              </div>
              <div class="sc-kv"><span class="k">建议名称</span><span class="v">{esc(title)}</span></div>
              <div class="sc-kv"><span class="k">认定日期</span><span class="v">{esc(p.get('effective_date') or '未识别 / 请填写')}</span></div>
              <div class="sc-kv"><span class="k">主体归属</span><span class="v">{esc(OWNERSHIP_LABELS.get(item.ownership, item.ownership))}{(' / ' + esc(item.subject_name)) if item.subject_name else ''}</span></div>
              <div class="sc-kv"><span class="k">适用场景</span><span class="v">{esc(' / '.join(p.get('scenarios') or []))}</span></div>
            </div>
            <div class="sc-callout warning" style="margin-top:0;padding:10px 12px;">
              <div class="ico">!</div>
              <div><strong style="margin-bottom:2px;">归属依据</strong>{esc(p.get('ownership_evidence') or '未提供')}</div>
            </div>""",
            unsafe_allow_html=True,
        )
        with st.expander("查看识别理由、正文摘录与解析信息", expanded=False):
            st.markdown("**判断理由**")
            st.write(str(p.get("reasoning") or "—"))
            st.markdown("**解析信息**")
            parser = p.get("parser") or {}
            bits = [
                f"文本来源：{parser.get('text_source') or '—'}",
                f"OCR：{'是' if parser.get('ocr_used') else '否'}",
                f"页数：{parser.get('pages') or '—'}",
            ]
            if parser.get("ai_error"):
                bits.append(f"大模型降级：{parser.get('ai_error')}")
            st.caption(" / ".join(bits))
            if parser.get("warnings"):
                for warn in parser["warnings"][:6]:
                    st.caption("⚠ " + str(warn))
            st.markdown("**正文摘录（OCR / 文本抽取，不可信数据仅供核对）**")
            st.text(str(p.get("source_excerpt") or "（无正文摘录）")[:1200])
            if item.source_path:
                st.caption(f"历史原件路径：{item.source_path}")

    # ---------------- 人工修订表单 ----------------
    cat_index = CAT_OPTIONS.index(cat.code) if cat.code in CAT_OPTIONS else 11
    owner_index = OWNER_CODES.index(item.ownership) if item.ownership in OWNER_CODES else 2
    current_fields = p.get("fields") if isinstance(p.get("fields"), dict) else {}
    field_hint = "、".join(f"{k}={v}" for k, v in cat.field_keys.items())
    score_text = ""
    if p.get("score_or_amount") is not None:
        try:
            score_text = f"{float(p['score_or_amount']):g}"
        except (TypeError, ValueError):
            score_text = ""

    with st.form(f"review_form_{item.id}", clear_on_submit=False):
        st.markdown('<h2 id="review-human-edit" class="sc-card-title" style="margin-bottom:8px;">人工核对与修订</h2>', unsafe_allow_html=True)
        f1, f2 = st.columns([1.0, 1.45])
        with f1:
            category = st.selectbox(
                "归档类别",
                options=CAT_OPTIONS,
                index=cat_index,
                format_func=lambda c: f"{c} / {CATEGORY_BY_CODE[c].name}",
                key=f"rv_{item.id}_category",
            )
            ownership = st.radio(
                "主体归属判定",
                options=OWNER_CODES,
                index=owner_index,
                format_func=lambda c: OWNERSHIP_LABELS.get(c, c),
                horizontal=True,
                key=f"rv_{item.id}_owner",
                help="必须选择「本人」才能确认归档；其他/待确认可使用下方按钮隔离或拒绝。",
            )
            scenarios = st.multiselect(
                "适用场景",
                options=list(SCENARIOS),
                default=[s for s in (p.get("scenarios") or []) if s in SCENARIOS] or list(SCENARIOS[:2]),
                key=f"rv_{item.id}_scenarios",
            )
        with f2:
            title_input = st.text_input(
                "规范材料名称（不带日期前缀与扩展名）",
                value=title,
                key=f"rv_{item.id}_title",
                help="最终文件名会自动生成为 YYYY-MM-DD_材料名称.扩展名。",
            )
            subject_name = st.text_input(
                "材料主体姓名",
                value=item.subject_name or str(p.get("subject_name") or ""),
                key=f"rv_{item.id}_subject",
            )
            project_group = st.text_input(
                "关联项目组（可选）",
                value=str(p.get("project_group") or ""),
                key=f"rv_{item.id}_group",
                help="同一课题的合同、到款、结题等材料填写同一组标识，方便职称全周期聚合。",
            )

        d1, d2, d3 = st.columns(3)
        with d1:
            effective_input = st.text_input(
                "认定日期（必填）",
                value=str(p.get("effective_date") or ""),
                placeholder="YYYY-MM-DD",
                key=f"rv_{item.id}_eff",
            )
        with d2:
            start_input = st.text_input(
                "开始日期（跨期材料）",
                value=str(p.get("start_date") or ""),
                placeholder="YYYY-MM-DD",
                key=f"rv_{item.id}_start",
            )
        with d3:
            end_input = st.text_input(
                "结束日期（跨期材料）",
                value=str(p.get("end_date") or ""),
                placeholder="YYYY-MM-DD",
                key=f"rv_{item.id}_end",
            )

        q1, q2, q3 = st.columns([0.8, 0.8, 2.1])
        with q1:
            score_input = st.text_input(
                "量化指标",
                value=score_text,
                placeholder="如 108 或 20",
                key=f"rv_{item.id}_score",
            )
        with q2:
            unit_input = st.text_input(
                "单位",
                value=str(p.get("amount_unit") or ""),
                placeholder="学时 / 课时 / 万元",
                key=f"rv_{item.id}_unit",
            )
        with q3:
            tags_input = st.text_input(
                "标签（逗号分隔，可选）",
                value=", ".join(str(t) for t in (p.get("tags") or [])),
                key=f"rv_{item.id}_tags",
            )

        evidence_input = st.text_area(
            "归属判断依据（可修订）",
            value=str(p.get("ownership_evidence") or ""),
            height=68,
            key=f"rv_{item.id}_evidence",
        )
        fields_input = st.text_area(
            "结构化字段（JSON，可修改）",
            value=json.dumps(current_fields, ensure_ascii=False, indent=2),
            height=160,
            key=f"rv_{item.id}_fields",
            help=f"当前类别的建议键：{field_hint}。也可添加其他键值对；规则体检会按这些字段筛选。",
        )
        notes_input = st.text_input(
            "复核备注（可选）",
            value=str(p.get("notes") or ""),
            key=f"rv_{item.id}_notes",
        )
        st.caption(
            "提示：确认归档会把暂存/扫描原件 **复制** 到标准底库并重命名；扫描原件、收件箱原件均不会被移动。"
        )
        st.markdown('<span id="review-actions-anchor"></span>', unsafe_allow_html=True)
        b1, b2, b3 = st.columns([1.4, 1.0, 0.8])
        with b1:
            confirm_clicked = st.form_submit_button(
                "确认归档", type="primary", use_container_width=True, key=f"rv_{item.id}_confirm"
            )
        with b2:
            quarantine_clicked = st.form_submit_button(
                "移入隔离区", use_container_width=True, key=f"rv_{item.id}_quarantine"
            )
        with b3:
            reject_clicked = st.form_submit_button(
                "拒绝/忽略", use_container_width=True, key=f"rv_{item.id}_reject"
            )

    if confirm_clicked:
        if ownership != "own":
            st.session_state["_sc_flashes"] = [
                {
                    "kind": "error",
                    "title": "暂不能确认归档",
                    "detail": "请先在「主体归属判定」中选择「本人」。若材料确定为他人或归属不明，请使用「移入隔离区」或「拒绝/忽略」。",
                }
            ]
            st.rerun()
        try:
            fields_obj = json.loads(fields_input.strip() or "{}")
            if not isinstance(fields_obj, dict):
                raise ValueError("扩展字段必须是一个 JSON 对象（{...}）")
        except (ValueError, TypeError) as exc:
            st.session_state["_sc_flashes"] = [
                {"kind": "error", "title": "结构化字段格式有误", "detail": str(exc)}
            ]
            st.rerun()
        try:
            score_val = None
            if str(score_input or "").strip():
                score_val = float(str(score_input).strip())
                if score_val < 0:
                    raise ValueError
        except ValueError:
            st.session_state["_sc_flashes"] = [
                {"kind": "error", "title": "量化指标格式有误", "detail": "量化指标应为不小于 0 的数字，或留空。"}
            ]
            st.rerun()
        overrides = {
            "category": category,
            "title": title_input,
            "effective_date": effective_input.strip() or None,
            "start_date": start_input.strip() or None,
            "end_date": end_input.strip() or None,
            "project_group": project_group.strip(),
            "scenarios": scenarios,
            "score_or_amount": score_val,
            "amount_unit": unit_input.strip(),
            "fields": fields_obj,
            "notes": notes_input.strip(),
            "tags": lines_from_textarea(tags_input),
        }
        try:
            payload = MaterialPayload.from_proposal(item.proposal, ownership="own", overrides=overrides)
            payload.subject_name = subject_name.strip() or (get_active_profile(lib).name)
            payload.ownership_evidence = evidence_input.strip()
            material = archive_service.archive_review(lib, item.id, payload)
            st.session_state["_sc_flashes"] = [
                {
                    "kind": "success",
                    "title": f"已确认归档：{material.title}",
                    "detail": f"已复制到「{CATEGORY_BY_CODE[material.category].dirname}」，标准文件名：{material.standard_name}。总台账已同步。",
                }
            ]
            st.session_state["_sc_clear_bulk"] = True
            st.rerun()
        except MaterialHubError as exc:
            st.session_state["_sc_flashes"] = [
                {"kind": "error", "title": "归档未完成", "detail": str(exc)}
            ]
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.session_state["_sc_flashes"] = [
                {"kind": "error", "title": "归档出现异常", "detail": f"{type(exc).__name__}: {exc}"}
            ]
            st.rerun()
    elif quarantine_clicked:
        try:
            dest = archive_service.quarantine_review(lib, item.id, reason=evidence_input.strip() or "人工判定：非本人或暂不归档")
            st.session_state["_sc_flashes"] = [
                {
                    "kind": "warning",
                    "title": f"已移入隔离区：{item.original_name}",
                    "detail": f"隔离副本：{dest.name}。原扫描文件未移动；可随时在页面底部「隔离区」恢复复核。",
                }
            ]
            st.session_state["_sc_clear_bulk"] = True
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.session_state["_sc_flashes"] = [
                {"kind": "error", "title": "隔离失败", "detail": str(exc)}
            ]
            st.rerun()
    elif reject_clicked:
        try:
            archive_service.reject_review(lib, item.id, reason=notes_input.strip() or "人工复核后未纳入底库")
            st.session_state["_sc_flashes"] = [
                {"kind": "info", "title": f"已拒绝：{item.original_name}", "detail": "未写入个人底库；原始扫描文件保持不动。"}
            ]
            st.session_state["_sc_clear_bulk"] = True
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.session_state["_sc_flashes"] = [
                {"kind": "error", "title": "操作失败", "detail": str(exc)}
            ]
            st.rerun()


def _render_quarantine_and_history(lib, counts: dict[str, Any]) -> None:
    quarantined = review_service.list_reviews(lib, status="quarantined", limit=60)
    scan_quarantined = review_service.list_scan_quarantined(lib, limit=60)
    if quarantined or scan_quarantined:
        with st.expander(f"隔离区 / {len(quarantined) + len(scan_quarantined)} 份非本人或待确认材料", expanded=False):
            st.caption(
                "隔离区材料不进入个人底库，也不计入职称/年度视图。自动隔离基于姓名与排除名单；若识别误判，可恢复复核。"
            )
            for q in quarantined:
                c1, c2, c3 = st.columns([3.5, 1.4, 1.05])
                with c1:
                    st.markdown(
                        f"**{esc(q.original_name)}**  \n"
                        f"<span class='sc-card-sub'>{esc(source_label(q.source_type))} / 主体：{esc(q.subject_name or '未知')} / {esc(q.reason or '—')}</span>",
                        unsafe_allow_html=True,
                    )
                with c2:
                    st.caption(f"隔离副本：{q.quarantine_path or '未复制'}")
                with c3:
                    if st.button("恢复复核", key=f"restore_{q.id}", use_container_width=True):
                        try:
                            restored = archive_service.restore_quarantined_review(lib, q.id)
                            st.session_state["review_selected"] = restored.id
                            st.session_state["_sc_flashes"] = [
                                {
                                    "kind": "info",
                                    "title": f"已恢复复核：{q.original_name}",
                                    "detail": "归属已重置为「待确认」，请核对后重新选择本人或隔离。",
                                }
                            ]
                            st.rerun()
                        except Exception as exc:  # noqa: BLE001
                            st.session_state["_sc_flashes"] = [
                                {"kind": "error", "title": "恢复失败", "detail": str(exc)}
                            ]
                            st.rerun()
                st.markdown("<hr style='margin:8px 0;'/>", unsafe_allow_html=True)
            for idx, rec in enumerate(scan_quarantined):
                c1, c2, c3 = st.columns([3.5, 1.4, 1.05])
                with c1:
                    import os as _os
                    original_name = _os.path.basename(str(rec.get("path", "")))
                    st.markdown(
                        f"**{esc(original_name)}**  \n"
                        f"<span class='sc-card-sub'>历史盘扫描自动隔离 / {esc(rec.get('reason', '命中排除名单'))}</span>",
                        unsafe_allow_html=True,
                    )
                with c2:
                    st.caption(f"扫描原件：{rec.get('path', '')}")
                with c3:
                    if st.button("恢复复核", key=f"restore_scan_{idx}_{rec.get('last_job_id', 0)}", use_container_width=True):
                        try:
                            restored_res = review_service.restore_scan_quarantined(lib, str(rec["path_key"]))
                            if restored_res.get("status") == "created":
                                rid = restored_res.get("review_id") or getattr(restored_res.get("review"), "id", None)
                                if rid is not None:
                                    st.session_state["review_selected"] = int(rid)
                                st.session_state["_sc_flashes"] = [
                                    {
                                        "kind": "info",
                                        "title": f"已恢复复核：{original_name}",
                                        "detail": "归属已重置为「待确认」，请核对后重新选择本人或隔离。",
                                    }
                                ]
                            else:
                                st.session_state["_sc_flashes"] = [
                                    {
                                        "kind": "info",
                                        "title": f"无法恢复为新复核项：{original_name}",
                                        "detail": str(restored_res.get("message") or restored_res.get("status") or ""),
                                    }
                                ]
                            st.rerun()
                        except Exception as exc:  # noqa: BLE001
                            st.session_state["_sc_flashes"] = [
                                {"kind": "error", "title": "恢复失败", "detail": str(exc)}
                            ]
                            st.rerun()
                st.markdown("<hr style='margin:8px 0;'/>", unsafe_allow_html=True)

    history = [r for r in review_service.list_reviews(lib, status=None, limit=150) if r.status != "pending"]
    if history:
        with st.expander(f"处理记录 / 最近 {min(len(history), 80)} 条", expanded=False):
            rows = []
            for r in history[:80]:
                rows.append(
                    {
                        "时间": fmt_time(r.updated_at),
                        "原始文件名": r.original_name,
                        "来源": source_label(r.source_type),
                        "状态": REVIEW_STATUS_LABELS.get(r.status, r.status),
                        "说明": r.reason or ("已归档" if r.status == "archived" else ""),
                    }
                )
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=300)


def render(lib) -> None:
    pending = review_service.list_reviews(lib, status="pending", limit=200)
    counts = review_service.review_counts(lib)
    page_header(
        "REVIEW DESK / 人工复核台",
        "AI 只提建议，最后一步由您确认",
        "核对缩略图、归属、分类与认定日期。确认归档后才写入标准底库并同步总台账；所有自动识别结果都可能出错，请以原件为准。",
        pill(f"待复核 {len(pending)} 条", "amber" if pending else "teal")
        + " "
        + (pill(f"隔离区 {counts.get('quarantined', 0)} 条", "red") if counts.get("quarantined") else ""),
    )
    if pending:
        st.markdown(
            '<div class="sc-jump-row"><a class="sc-jump-link" href="#review-human-edit">跳到核对与确认 ↓</a></div>',
            unsafe_allow_html=True,
        )

    preset = st.session_state.pop("review_preset_id", None)
    if preset is not None:
        st.session_state["review_selected"] = preset

    if not pending:
        empty_state(
            "✓",
            "复核台已清空",
            "所有识别结果都已处理完毕。您可以进入「智能归档」继续上传材料、把文件投递到本地收件箱，或配置历史盘漏斗扫描。",
        )
        c1, c2, c3, _ = st.columns([1.1, 1.1, 1.25, 2.2])
        with c1:
            if st.button("进入智能归档", key="review_empty_intake", type="primary", use_container_width=True):
                go_to("intake")
        with c2:
            if st.button("打开收件箱", key="review_empty_inbox", use_container_width=True):
                go_to("inbox")
        with c3:
            if st.button("配置历史盘漏斗", key="review_empty_funnel", use_container_width=True):
                go_to("funnel")
    else:
        own_pending = [it for it in pending if it.ownership == "own"]
        _bulk_section(lib, own_pending)

        # 保证当前选中值在待复核集合中；在 radio 创建之前设置。
        pending_ids = [it.id for it in pending]
        if st.session_state.get("review_selected") not in pending_ids:
            st.session_state["review_selected"] = pending_ids[0]

        left, right = st.columns([0.37, 0.63], gap="large")
        with left:
            st.markdown('<h2 class="sc-sr-only">待复核队列</h2>', unsafe_allow_html=True)
            query = st.text_input(
                "搜索待复核材料",
                placeholder="按文件名、建议标题、姓名或类别搜索…",
                key="review_search",
                label_visibility="collapsed",
            ).strip().lower()
            filtered = []
            for it in pending:
                cat = CATEGORY_BY_CODE.get(it.hint_category)
                hay = " ".join(
                    [
                        it.original_name,
                        it.subject_name,
                        str(it.proposal.get("title") or ""),
                        cat.name if cat else "",
                        source_label(it.source_type),
                    ]
                ).lower()
                if not query or query in hay:
                    filtered.append(it)
            if not filtered:
                st.info("没有匹配的待复核条目，请调整搜索词。")
                selected_item = None
            else:
                filtered_ids = [it.id for it in filtered]
                if st.session_state.get("review_selected") not in filtered_ids:
                    st.session_state["review_selected"] = filtered_ids[0]
                selected_id = st.radio(
                    "待复核队列",
                    options=filtered_ids,
                    format_func=lambda rid: _queue_label(next(it for it in filtered if it.id == rid)),
                    key="review_selected",
                    label_visibility="collapsed",
                )
                selected_item = next((it for it in filtered if it.id == selected_id), None)
                st.caption(f"显示 {len(filtered)} / {len(pending)} 条 / 按最新进入顺序排列")
                if selected_item is None:
                    selected_item = filtered[0]
        with right:
            if filtered:
                _render_detail(lib, selected_item)  # type: ignore[arg-type]
            else:
                callout("没有可显示的条目", "请清空搜索条件后重试。", tone="plain")

    st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
    _render_quarantine_and_history(lib, counts)
