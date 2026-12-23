"""智能归档：拖拽上传、自动识别、高置信非本人自动隔离。"""

from __future__ import annotations

import time
from pathlib import Path

import streamlit as st

from app.constants import CATEGORY_BY_CODE, MAX_UPLOAD_SIZE_MB, SUPPORTED_EXTENSIONS
from app.services import review as review_service
from app.services.ocr import ocr_status
from app.services.profiles import get_active_profile
from app.services.settings import get_ai_settings
from app.ui.components import (
    callout,
    esc,
    go_to,
    page_header,
    pill,
    section_title,
    source_label,
)


UPLOAD_TYPES = ["pdf", "jpg", "jpeg", "png", "bmp", "tif", "tiff", "webp", "docx", "xlsx", "xlsm", "txt", "md"]


def _render_last_results() -> None:
    results = st.session_state.pop("_last_upload_results", None)
    if not results:
        return
    for r in results:
        name = r.get("filename", "")
        status = r.get("status")
        if status == "created":
            cat = CATEGORY_BY_CODE.get(r.get("category", ""))
            target = f"{cat.code} / {cat.name}" if cat else "待分类"
            st.success(
                f"《{name}》已识别，进入人工复核台（记录 #{r.get('review_id')}）。"
                f"建议归入 **{target}**，置信度 {float(r.get('confidence', 0)):.0%}；请核对后确认归档。"
            )
        elif status == "quarantined":
            st.warning(f"《{name}》{r.get('message') or '已自动移入隔离区。'}")
        elif status in ("duplicate_archived", "duplicate_pending"):
            st.info(f"《{name}》{r.get('message') or '内容重复，已跳过。'}")
        else:
            st.error(f"《{name}》处理失败：{r.get('message') or '未知错误'}")


def render(lib) -> None:
    profile = get_active_profile(lib)
    ai = get_ai_settings(lib)
    ocr = ocr_status()
    pending = review_service.review_counts(lib).get("pending", 0)
    page_header(
        "COLLECTION / 智能归档",
        "上传材料，交给「师材」先整理一遍",
        "单份或多份拖入即可。系统先做内容查重，再读取正文、做本机文字识别或可选的大模型提取；所有结果先进入人工复核台，确认后才归档。",
        pill(f"待复核 {pending} 条", "amber" if pending else "teal"),
    )

    _render_last_results()
    if not profile.is_configured:
        callout(
            "尚未设置本人姓名",
            "未填写姓名时，系统无法自动验证主体归属，识别结果将保守标记为「待确认」。建议先到「画像与规则」完成画像，再批量上传。",
            tone="warning",
            icon="!",
        )

    st.markdown(
        """<div class="sc-steps">
          <div class="sc-step"><span class="sc-step-num">1</span><span class="sc-step-label">选择或拖入材料</span></div>
          <div class="sc-step"><span class="sc-step-num">2</span><span class="sc-step-label">内容查重与本地解析 / 文字识别</span></div>
          <div class="sc-step"><span class="sc-step-num">3</span><span class="sc-step-label">主体归属与字段建议</span></div>
          <div class="sc-step"><span class="sc-step-num">4</span><span class="sc-step-label">人工复核确认归档</span></div>
        </div>""",
        unsafe_allow_html=True,
    )

    section_title("上传材料", f"支持 PDF、图片、DOCX、XLSX 与 TXT；单文件不超过 {MAX_UPLOAD_SIZE_MB} MB")
    left, right = st.columns([1.55, 1], gap="large")
    with left:
        uploaded = st.file_uploader(
            "将材料拖到这里，或点击选择文件",
            type=UPLOAD_TYPES,
            accept_multiple_files=True,
            key="intake_uploader",
            help="材料原件只保存在本机。上传文件会先写入 _staging 暂存区，确认归档后复制到 12 类标准底库。",
        )
        ai_ready = bool(ai.enabled and ai.configured)
        use_ai_default = ai_ready
        use_ai = st.checkbox(
            "使用大模型增强识别（分类、主体归属、字段与日期提取）",
            value=use_ai_default,
            disabled=not ai_ready,
            key="intake_use_ai",
            help="关闭或未配置时使用本地规则 + OCR，完全离线可用。启用后会把正文/页面图像发送给已配置的大模型接口。",
        )
        if not ai_ready:
            st.caption("当前为本地规则模式。到「AI 与系统」配置并启用大模型后，可提升复杂证书与表格的字段提取效果。")
        elif not profile.is_configured:
            st.caption("大模型已启用，但建议先完善本人画像后再识别，归属判断会更可靠。")

        if uploaded:
            total_mb = sum(getattr(f, "size", 0) for f in uploaded) / 1024 / 1024
            st.caption(f"已选择 {len(uploaded)} 个文件，共 {total_mb:.1f} MB。识别完成后统一进入人工复核台。")
        clicked = st.button(
            "开始识别并进入复核台",
            key="intake_submit_btn",
            type="primary",
            use_container_width=True,
            disabled=not uploaded,
        )
        if clicked and uploaded:
            progress = st.progress(0.0, text="准备识别…")
            status_line = st.empty()
            summaries: list[dict] = []
            ok = 0
            created_id: int | None = None
            for idx, f in enumerate(uploaded):
                fname = f.name
                status_line.caption(f"正在识别第 {idx + 1} / {len(uploaded)} 个：{fname}")
                try:
                    data = f.getvalue()
                    res = review_service.submit_upload(lib, fname, data, use_ai=bool(use_ai))
                    item = res.get("review")
                    summaries.append(
                        {
                            "filename": fname,
                            "status": res.get("status", "error"),
                            "message": res.get("message", ""),
                            "review_id": res.get("review_id") or getattr(item, "id", None),
                            "category": getattr(item, "hint_category", "") or "",
                            "confidence": getattr(item, "confidence", 0.0) or 0.0,
                        }
                    )
                    if res.get("status") == "created":
                        ok += 1
                        if created_id is None:
                            created_id = int(res.get("review_id"))
                except Exception as exc:  # noqa: BLE001
                    summaries.append({"filename": fname, "status": "error", "message": str(exc)})
                progress.progress((idx + 1) / len(uploaded), text=f"已处理 {idx + 1} / {len(uploaded)}")
                time.sleep(0.05)
            status_line.empty()
            progress.empty()
            st.session_state["_last_upload_results"] = summaries
            if created_id is not None:
                st.session_state["review_selected"] = created_id
            created_n = sum(1 for s in summaries if s["status"] == "created")
            quarantine_n = sum(1 for s in summaries if s["status"] == "quarantined")
            dup_n = sum(1 for s in summaries if s["status"].startswith("duplicate"))
            error_n = sum(1 for s in summaries if s["status"] == "error")
            parts = [f"进入复核台 {created_n} 份"]
            if quarantine_n:
                parts.append(f"自动隔离 {quarantine_n} 份")
            if dup_n:
                parts.append(f"重复跳过 {dup_n} 份")
            if error_n:
                parts.append(f"失败 {error_n} 份")
            st.session_state["_sc_flashes"] = [
                {
                    "kind": "error" if error_n and not created_n else "success",
                    "title": "识别任务处理完成",
                    "detail": "；".join(parts) + "。请在「人工复核台」核对 AI 建议后确认归档。",
                }
            ]
            st.rerun()

        st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
        callout(
            "为什么还有人工复核这一步？",
            "证书上的姓名、级别、日期可能被公章或手写体影响；系统坚持「AI 只建议，人工来确认」。明确属于他人的材料会自动进入隔离区，待确认材料可在复核台微调。",
            tone="plain",
            icon="i",
        )

    with right:
        engine_label = "大模型 + 本地 OCR" if ai_ready else "本地规则 + 本地 OCR"
        engine_tone = "teal" if ai_ready else "slate"
        ocr_label = "本机文字识别可用" if ocr["available"] else "文字识别组件未安装"
        st.markdown(
            f"""<div class="sc-card" style="margin-bottom:12px;">
              <div class="sc-kicker">识别引擎</div>
              <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px;">
                <div class="sc-card-title">{esc(engine_label)}</div>
                {pill("已就绪" if ai_ready else "离线可用", engine_tone, dot=True)}
              </div>
              <div class="sc-kv"><span class="k">文本 / 表格解析</span><span class="v">本地 PDF / Word / Excel</span></div>
              <div class="sc-kv"><span class="k">扫描件文字识别</span><span class="v">{esc(ocr_label)}</span></div>
              <div class="sc-kv"><span class="k">大模型服务</span><span class="v">{esc(ai.provider if ai_ready else '未启用 / 离线')}</span></div>
              <div class="sc-kv"><span class="k">隐私边界</span><span class="v">原件只存本机</span></div>
            </div>
            <div class="sc-card">
              <div class="sc-kicker">支持的格式</div>
              <div style="display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 12px 0;">
                {''.join(pill(label, tone) for label, tone in [('PDF', 'red'), ('JPG / PNG', 'teal'), ('DOCX', 'blue'), ('XLSX', 'teal'), ('TXT / MD', 'slate')])}
              </div>
              <div class="sc-card-sub">
                扫描版 PDF 会自动渲染首页并 OCR；只有弱文字或盲盒图片才走 OCR 初筛。<br/>
                旧版 <b>.doc / .xls</b> 建议用 Office 另存为 DOCX / XLSX 后再上传。
              </div>
            </div>""",
            unsafe_allow_html=True,
        )
        if pending:
            if st.button(f"查看人工复核台（{pending} 条待确认）", key="intake_go_review", type="primary", use_container_width=True):
                go_to("review")
        else:
            if st.button("查看人工复核台", key="intake_go_review", use_container_width=True):
                go_to("review")

    recent = review_service.list_reviews(lib, status="pending", limit=5)
    if recent:
        section_title("最近进入复核台的材料", "确认归属与关键字段后，系统会复制到标准底库并同步总台账")
        rows = []
        for it in recent:
            cat = CATEGORY_BY_CODE.get(it.hint_category)
            rows.append(
                f"""<div class="sc-list-row">
                  <span class="sc-cat-tag">{esc(it.hint_category or '—')}</span>
                  <div class="sc-list-main">
                    <div class="sc-list-title">{esc(it.original_name)}</div>
                    <div class="sc-list-meta"><span>{esc(source_label(it.source_type))}</span><span class="sc-sep">/</span><span>{esc(cat.name if cat else '待分类')}</span></div>
                  </div>
                  <div class="sc-list-side"><strong>{it.confidence:.0%}</strong>{pill('待复核', 'amber')}</div>
                </div>"""
            )
        st.markdown(
            '<div class="sc-card"><div class="sc-card-head"><div><div class="sc-card-title">待确认的材料</div>'
            '<div class="sc-card-sub">按进入复核台的先后顺序排列。</div></div></div>'
            f'<div class="sc-list">{"".join(rows)}</div></div>',
            unsafe_allow_html=True,
        )
