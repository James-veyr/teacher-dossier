"""画像与规则：目标申报人画像、评审规则编辑、存储与备份。"""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import streamlit as st
import yaml

from app.bootstrap import DEFAULT_EXCLUDED_NAMES
from app.config import DEFAULT_RULES_DIR
from app.errors import MaterialHubError
from app.services.events import log_event
from app.services.profiles import (
    activate_profile,
    delete_profile,
    get_active_profile,
    list_profiles,
    profile_completeness,
    profile_to_form_data,
    save_profile,
)
from app.ui.components import (
    callout,
    empty_state,
    esc,
    metric_cards,
    page_header,
    pill,
    section_title,
)
from app.utils import (
    format_cn_datetime,
    human_size,
    is_subpath,
    lines_from_textarea,
)

MONO = "font-family:Consolas,'Microsoft YaHei UI',monospace;"


# --------------------------------------------------------------------------- #
# 通用小工具
# --------------------------------------------------------------------------- #
def _set_flash(kind: str, title: str, detail: str | None = None) -> None:
    """排入一条跨 rerun 的提示（由 main.render_flashes 统一展示）。"""
    st.session_state["_sc_flashes"] = [
        {"kind": kind, "title": title, "detail": detail, "message": title}
    ]


def _rules_module():
    """按需加载规则服务；规则模块异常不影响画像 / 存储部分。"""
    try:
        from app.services import rules as mod

        return mod
    except Exception:  # noqa: BLE001
        return None


def _split_names(text: str | None) -> list[str]:
    """把换行 / 逗号 / 顿号 / 分号分隔的姓名文本拆成去重列表。"""
    normalized = (text or "").replace("、", "\n").replace("；", "\n").replace(";", "\n")
    return lines_from_textarea(normalized)


def _rev_token(profile: Any) -> str:
    raw = str(getattr(profile, "updated_at", "") or "")
    token = "".join(ch for ch in raw if ch.isalnum())
    return token[-20:] or "0"


def _profile_option(profile: Any) -> str:
    name = getattr(profile, "display_name", "") or "未命名画像"
    bits: list[str] = []
    label = str(getattr(profile, "label", "") or "").strip()
    if getattr(profile, "name", "") and label and label != name:
        if name in label:
            name = label  # 显示名已包含姓名时不再重复，如「演示画像 / 林书言」
        else:
            bits.append(label)
    if getattr(profile, "is_active", False):
        bits.append("当前生效")
    if not getattr(profile, "name", ""):
        bits.append("未填姓名")
    return name + (f" / {' / '.join(bits)}" if bits else "")


def _rule_option(summary: dict[str, Any]) -> str:
    filename = summary.get("filename") or Path(str(summary.get("path") or "")).name
    name = summary.get("name") or Path(str(summary.get("path") or "")).stem
    marks: list[str] = []
    if summary.get("is_example"):
        marks.append("示例模板")
    if not summary.get("valid", True):
        marks.append("校验未通过")
    target = str(summary.get("target_title") or "").strip()
    head = f"{name} / {target}" if target else str(name)
    tail = f"（{' / '.join(marks)}）" if marks else ""
    return f"{head}｜{filename}{tail}"


def _rule_save_target(lib, path: Path) -> Path:
    """规则保存目标：材料库 rules/ 内原文件；项目 rules_default 模板则写入材料库同名文件。"""
    try:
        resolved = path.resolve()
        if resolved.is_relative_to(lib.rules_dir.resolve()):
            return resolved
        return (lib.rules_dir.resolve() / path.name)
    except Exception:  # noqa: BLE001
        return lib.rules_dir / path.name


def _open_path(path: Path, *, select: bool = False) -> bool:
    """在资源管理器中打开目录 / 定位文件；失败只提示、不抛异常。"""
    try:
        target = Path(path)
        if select and target.exists():
            subprocess.Popen(["explorer", f"/select,{target}"], close_fds=True)
            return True
        if not target.exists():
            target = target.parent
        while not target.exists() and target != target.parent:
            target = target.parent
        if not target.exists():
            st.warning(f"路径不存在：{path}")
            return False
        if hasattr(os, "startfile"):
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target)], close_fds=True)
        return True
    except Exception as exc:  # noqa: BLE001
        st.warning(f"无法打开路径：{exc}")
        return False


def _find_baidunetdisk() -> Path | None:
    """只在常见安装位置定位百度网盘客户端；找不到返回 None，不启动任何程序。"""
    candidates: list[Path] = []
    which = shutil.which("BaiduNetdisk") or shutil.which("BaiduNetdisk.exe")
    if which:
        candidates.append(Path(which))
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_name, "").strip()
        if not base:
            continue
        candidates.extend(
            [
                Path(base) / "BaiduNetdisk" / "BaiduNetdisk.exe",
                Path(base) / "baidu" / "BaiduNetdisk" / "BaiduNetdisk.exe",
            ]
        )
    # 官方客户端也常安装在非系统盘（本次交付机器即 D:\Program Files(x86)\BaiduNetdisk）。
    for drive in ("D:\\", "E:\\"):
        for folder in ("Program Files (x86)", "Program Files(x86)", "Program Files"):
            candidates.append(Path(drive) / folder / "BaiduNetdisk" / "BaiduNetdisk.exe")
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _dir_size(path: Path) -> tuple[int, int]:
    """使用 os.walk 统计目录占用字节数与文件数；不可读文件自动跳过。"""
    total = 0
    files = 0
    try:
        for root_dir, _dirs, filenames in os.walk(path):
            for filename in filenames:
                try:
                    total += os.path.getsize(os.path.join(root_dir, filename))
                    files += 1
                except OSError:
                    continue
    except OSError:
        pass
    return total, files


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _db_size(lib) -> int:
    db_path = lib.db_path
    return sum(_file_size(Path(str(db_path) + suffix)) for suffix in ("", "-wal", "-shm"))


# --------------------------------------------------------------------------- #
# 页面入口
# --------------------------------------------------------------------------- #
def render(lib) -> None:
    profiles: list[Any] = []
    active = None
    profile_error = ""
    try:
        profiles = list_profiles(lib)
        active = get_active_profile(lib) if profiles else None
    except Exception as exc:  # noqa: BLE001
        profile_error = f"{type(exc).__name__}: {exc}"

    rules = _rules_module()
    rule_count = 0
    if rules is not None:
        try:
            rule_count = len(rules.rule_summaries(lib))
        except Exception:  # noqa: BLE001
            rule_count = 0

    meta_parts: list[str] = []
    if active is not None:
        meta_parts.append(pill(f"当前画像：{active.display_name}", "teal", dot=True))
    else:
        meta_parts.append(pill("尚未创建画像", "amber"))
    meta_parts.append(pill(f"画像 {len(profiles)} 个", "slate"))
    meta_parts.append(pill(f"规则 {rule_count} 份", "slate"))

    page_header(
        "SETTINGS / 画像与规则",
        "让系统认识你，也让规则说得清",
        "维护目标申报人画像（材料归属与任现职年限的基准）、可配置评审条件规则，以及本地材料库的存储与备份方式。所有设置只保存在本机。",
        " ".join(meta_parts),
    )

    # 来自「职称评聘 → 编辑 / 查看规则」的定位请求：切到「评审规则」标签并选中对应规则文件。
    # 必须在 st.tabs 实例化之前写入标签状态（session key 由带 key 的 tabs 跟踪）；focus 值只消费一次。
    focus_name = st.session_state.pop("settings_rule_focus", None)
    if focus_name:
        st.session_state["settings_tabs"] = "评审规则"
        st.session_state["_settings_rule_focus"] = str(focus_name)

    # 使用带 key 的 tabs（on_change="rerun" 启用状态跟踪）：保存 / 校验 / 确认等 rerun 之后仍停留在当前分区，
    # 不会跳回第一个标签页（默认 tabs 在 rerun 后会回到第一个标签）。
    tab_profile, tab_rules, tab_storage = st.tabs(
        ["申报人画像", "评审规则", "存储与备份"],
        key="settings_tabs",
        on_change="rerun",
    )
    with tab_profile:
        if profile_error:
            callout("画像读取失败", esc(profile_error), tone="error", icon="!")
        elif not profiles or active is None:
            empty_state(
                "◉",
                "尚未创建任何目标申报人画像",
                "请确认材料库已正确初始化（材料库应自动创建 1 个默认画像）。可尝试刷新页面；若仍为空，请检查材料库目录与数据库是否完整。",
            )
        else:
            _render_profile_tab(lib, profiles, active)
    with tab_rules:
        _render_rules_tab(lib)
    with tab_storage:
        _render_storage_tab(lib)


# --------------------------------------------------------------------------- #
# 1) 目标申报人画像
# --------------------------------------------------------------------------- #
def _render_profile_tab(lib, profiles: list[Any], active: Any) -> None:
    section_title(
        "目标申报人画像",
        "多画像按人隔离：姓名、别名与排除名单决定材料归谁；任职信息用于任现职年限与职称评聘",
    )
    ss = st.session_state
    ids = [int(p.id) for p in profiles]
    by_id = {int(p.id): p for p in profiles}

    # 非控件状态：在 widget 实例化之前归一化选择，避免直接改已实例化控件的 key。
    pending = ss.pop("_settings_profile_pending", None)
    if pending in by_id:
        ss["settings_profile_sel"] = int(pending)
    if ss.get("settings_profile_sel") not in by_id:
        ss["settings_profile_sel"] = int(active.id) if int(active.id) in by_id else ids[0]

    sel_col, act_col = st.columns([2.4, 0.86], gap="medium", vertical_alignment="bottom")
    with sel_col:
        selected_id = int(
            st.selectbox(
                "选择要查看 / 编辑的画像",
                options=ids,
                format_func=lambda pid: _profile_option(by_id[pid]),
                key="settings_profile_sel",
                help="下拉切换只改变本页编辑对象，不会改变当前生效画像；要让某画像生效，请点击右侧「设为当前画像」。",
            )
        )
    selected = by_id[selected_id]
    with act_col:
        if selected.is_active:
            st.markdown(
                '<div class="sc-active-flag" role="status"><span class="sc-side-dot" aria-hidden="true"></span>当前生效中</div>',
                unsafe_allow_html=True,
            )
        elif st.button(
            "设为当前画像",
            key="settings_activate_btn",
            type="primary",
            use_container_width=True,
            help="将当前选中的画像设为当前生效画像（以已保存内容为准，不会保存下方未提交的修改）。",
        ):
            try:
                activated = activate_profile(lib, selected.id)
            except MaterialHubError as exc:
                st.error(f"切换失败：{exc}")
            except Exception as exc:  # noqa: BLE001
                st.error(f"切换失败：{type(exc).__name__}: {exc}")
            else:
                log_event(lib, "profile", "切换当前生效画像", f"{activated.display_name}（#{activated.id}）")
                _set_flash(
                    "success",
                    f"已切换当前生效画像：{activated.display_name}",
                    "侧边栏、材料归属判断与任现职年限体检将使用该画像；已归档材料的归属不会被改写。",
                )
                st.rerun()

    missing = profile_completeness(selected)
    total_checks = 5
    ok_checks = max(0, total_checks - len(missing))
    state_pill = pill("当前生效", "teal", dot=True) if selected.is_active else pill("编辑中 / 未生效", "slate")
    icon_cls = "sc-metric-icon" if selected.is_configured else "sc-metric-icon amber"
    st.markdown(
        f"""<div class="sc-card" style="padding:13px 16px;margin:2px 0 10px 0;">
  <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 18px;">
    <div style="display:flex;align-items:center;gap:11px;min-width:0;">
      <span class="{icon_cls}" style="width:38px;height:38px;border-radius:12px;font-size:1rem;">{'✓' if selected.is_configured else '?'}</span>
      <div style="min-width:0;">
        <div style="font-weight:750;color:var(--sc-ink);font-size:1rem;line-height:1.5;">{esc(selected.display_name)} {state_pill}</div>
        <div class="sc-card-sub">{esc(selected.school or '学校未填写')} / {esc(selected.department or '学院未填写')} / 更新于 {esc(format_cn_datetime(selected.updated_at))}</div>
      </div>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:6px;justify-content:flex-end;">
      {pill(f"完整度 {ok_checks}/{total_checks}", "teal" if not missing else "amber")}
      {pill(f"别名 {len(selected.aliases)} 个", "slate")}
      {pill(f"排除名单 {len(selected.exclude_names)} 人", "amber" if selected.exclude_names else "slate")}
    </div>
  </div>
</div>""",
        unsafe_allow_html=True,
    )
    st.caption(
        "完整度 5 项：本人姓名、排除名单、现职称聘任日期、现任职称、拟申报职称；仅表示画像字段齐全程度，不代表评审通过率。"
    )

    other_missing = [m for m in missing if m != "本人姓名"]
    if not selected.name:
        tip = ""
        if selected.id == active.id:
            tip = " 请在下方填写本人真实姓名并点击「保存当前画像」。"
        else:
            tip = f" 当前生效画像是「{esc(active.display_name)}」；请切换到它补填，或保存后点击上方「设为当前画像」。"
        extra = ""
        if other_missing:
            extra = " 另外还缺：" + "、".join(esc(m) for m in other_missing) + "。"
        callout(
            "当前画像尚未填写本人真实姓名",
            "未填写真实姓名时，系统不会自动把任何材料判定为「本人」，AI 与规则建议会保守标记为「待确认」，自动归属校验也不会生效。"
            + tip
            + extra,
            tone="warning",
            icon="!",
        )
    elif other_missing:
        callout(
            "画像还可继续完善",
            "尚缺：" + "、".join(esc(m) for m in other_missing) + "。这些信息用于任现职年限等评审条件的自动计算，不影响已有材料浏览；保存后完整度会刷新。",
            tone="plain",
            icon="·",
        )

    if selected.id != active.id:
        st.caption(
            f"正在编辑「{selected.display_name}」，当前生效画像为「{active.display_name}」。保存只更新该画像，不会自动切换；"
            "要让该画像生效，请点击上方「设为当前画像」。"
        )

    left, right = st.columns([1.62, 1], gap="large")
    with left:
        rev = _rev_token(selected)
        prefix = f"{selected.id}_{rev}"
        data = profile_to_form_data(selected)
        with st.form("settings_profile_form", clear_on_submit=False):
            st.markdown(
                '<div class="sc-kicker" style="margin-bottom:2px;">画像信息</div>',
                unsafe_allow_html=True,
            )
            c1, c2 = st.columns([1, 1.12], gap="medium")
            with c1:
                label = st.text_input(
                    "画像显示名",
                    value=data["label"],
                    placeholder="例如：我的材料库 / 林书言 / 讲师申报",
                    key=f"settings_pf_{prefix}_label",
                    help="仅用于下拉与列表展示，可随时修改；留空时会自动使用本人姓名。",
                )
            with c2:
                name = st.text_input(
                    "本人真实姓名（必须与证书一致）",
                    value=data["name"],
                    placeholder="例如：林书言",
                    key=f"settings_pf_{prefix}_name",
                    help="只有填写本人真实姓名，系统才会自动验证材料归属；请勿用别名代替真实姓名。",
                )
            a1, a2 = st.columns([1, 1], gap="medium")
            with a1:
                aliases_text = st.text_area(
                    "别名 / 曾用名（每行一个，或逗号分隔）",
                    value=data["aliases"],
                    height=88,
                    placeholder="英文名、曾用名、笔名…",
                    key=f"settings_pf_{prefix}_aliases",
                    help="证书 / 论文上出现的其他本人姓名；别名会自动从排除名单中剔除，避免自相矛盾。",
                )
            with a2:
                exclude_text = st.text_area(
                    "排除名单（每行一个，或逗号分隔）",
                    value=data["exclude_names"],
                    height=88,
                    placeholder="同事、范本作者、学生姓名…",
                    key=f"settings_pf_{prefix}_exclude",
                    help="明确排除的姓名会被强隔离：含这些姓名的范本 / 同事材料不会进入本人底库，也不会被自动归档。",
                )
            d1, d2 = st.columns([1, 1], gap="medium")
            with d1:
                department = st.text_input(
                    "所在学院 / 部门",
                    value=data["department"],
                    placeholder="例如：数字商务学院",
                    key=f"settings_pf_{prefix}_department",
                )
            with d2:
                school = st.text_input(
                    "所在学校 / 单位",
                    value=data["school"],
                    placeholder="例如：浙江工商职业技术学院",
                    key=f"settings_pf_{prefix}_school",
                )
            t1, t2 = st.columns([1, 1], gap="medium")
            with t1:
                current_title = st.text_input(
                    "现任职称",
                    value=data["current_title"],
                    placeholder="例如：助教",
                    key=f"settings_pf_{prefix}_current_title",
                )
            with t2:
                target_title = st.text_input(
                    "拟申报职称",
                    value=data["target_title"],
                    placeholder="例如：讲师",
                    key=f"settings_pf_{prefix}_target_title",
                )
            date_col, _date_blank = st.columns([1, 1], gap="medium")
            with date_col:
                appointment_date = st.text_input(
                    "现职称聘任日期",
                    value=data["appointment_date"],
                    placeholder="YYYY-MM-DD，可留空",
                    key=f"settings_pf_{prefix}_appointment",
                    help="用于计算任现职年限；格式 YYYY-MM-DD。可留空，但相关条件会显示「待补充」。",
                )
            st.caption("现职称聘任日期用于任现职年限计算（如 2024-01-01）；留空时依赖任职年限的条件会显示「待补充」。")
            b1, b2 = st.columns([1.05, 1.05], gap="medium")
            with b1:
                save_clicked = st.form_submit_button("保存当前画像", type="primary", use_container_width=True)
            with b2:
                save_as_clicked = st.form_submit_button("另存为新画像", use_container_width=True)
            if selected.is_active:
                st.caption("保存会更新此画像，也就是当前生效画像；下方未保存的修改在你点击「保存当前画像」后才生效。")
            else:
                st.caption("保存只更新当前编辑的画像，不会自动切换；要让它生效，请点击上方「设为当前画像」。")

        if save_clicked or save_as_clicked:
            payload = {
                "label": label,
                "name": name,
                "aliases": _split_names(aliases_text),
                "department": department,
                "school": school,
                "exclude_names": _split_names(exclude_text),
                "current_title": current_title,
                "target_title": target_title,
                "appointment_date": (appointment_date or "").strip() or None,
            }
            try:
                if save_clicked:
                    saved = save_profile(lib, payload, profile_id=selected.id, make_active=False)
                    log_event(lib, "profile", "保存画像", f"{saved.display_name}（#{saved.id}）")
                    saved_missing = profile_completeness(saved)
                    active_note = (
                        "当前生效画像内容已更新。"
                        if saved.is_active
                        else "该画像尚未设为当前生效；如需生效请点击上方「设为当前画像」。"
                    )
                    _set_flash(
                        "success",
                        f"已保存画像：{saved.display_name}",
                        f"完整度 {max(0, 5 - len(saved_missing))}/5。{active_note}",
                    )
                else:
                    copy_payload = dict(payload)
                    copy_payload["name"] = ""
                    base_label = str(payload.get("label") or selected.display_name or "未命名画像").strip() or "未命名画像"
                    existing_labels = {str(p.label or "").strip() for p in profiles}
                    new_label = f"{base_label} / 副本"
                    suffix_i = 2
                    while new_label in existing_labels and suffix_i < 20:
                        new_label = f"{base_label} / 副本{suffix_i}"
                        suffix_i += 1
                    copy_payload["label"] = new_label[:80]
                    created = save_profile(lib, copy_payload)
                    log_event(lib, "profile", "另存为新画像", f"{created.label}（#{created.id}）")
                    ss["_settings_profile_pending"] = created.id
                    _set_flash(
                        "success",
                        f"已另存为新画像：{created.label}",
                        "新画像已创建并自动切换为当前编辑对象；为避免与来源画像混淆，姓名已留空，"
                        "请补填本人真实姓名后保存，再点击「设为当前画像」使其生效。",
                    )
                st.rerun()
            except MaterialHubError as exc:
                st.error(f"保存失败，未写入：{exc}")
            except Exception as exc:  # noqa: BLE001
                st.error(f"保存失败，未写入：{type(exc).__name__}: {exc}")

        with st.expander("删除这个画像（需二次确认）", expanded=False):
            if len(profiles) <= 1:
                st.caption("至少需要保留 1 个画像；当前仅剩这一个，不能删除。")
            else:
                st.caption(
                    f"将删除画像「{selected.display_name}」（{selected.label}）。已归档材料、规则文件不会受影响；"
                    "若删除的是当前生效画像，系统会自动改用其余画像中排在最前的一个。"
                )
                confirmed = st.checkbox(
                    "我确认删除该画像，且了解此操作不可撤销",
                    key=f"settings_delete_confirm_{selected.id}",
                )
                if st.button(
                    "删除该画像",
                    key=f"settings_delete_btn_{selected.id}",
                    disabled=not confirmed,
                    use_container_width=False,
                ):
                    try:
                        was_active = bool(selected.is_active)
                        gone_name = selected.display_name
                        gone_id = selected.id
                        delete_profile(lib, gone_id)
                        log_event(lib, "profile", "删除画像", f"{gone_name}（#{gone_id}）")
                        remaining = [p for p in list_profiles(lib) if int(p.id) != int(gone_id)]
                        if remaining:
                            next_pick = next((p for p in remaining if p.is_active), remaining[0])
                            ss["_settings_profile_pending"] = int(next_pick.id)
                        _set_flash(
                            "info",
                            f"已删除画像：{gone_name}",
                            "已归档材料与评审规则不受影响。"
                            + ("原当前生效画像已删除，系统已自动切换到其他画像。" if was_active else ""),
                        )
                        st.rerun()
                    except MaterialHubError as exc:
                        st.error(f"删除失败：{exc}")
                    except Exception as exc:  # noqa: BLE001
                        st.error(f"删除失败：{type(exc).__name__}: {exc}")

    with right:
        default_pills = "".join(pill(n, "amber") for n in DEFAULT_EXCLUDED_NAMES)
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">为什么需要这些信息</div>
  <div class="sc-card-title">主体归属，从画像开始</div>
  <div class="sc-card-text" style="margin-top:8px;">
    <b>姓名必须是本人真实姓名</b>：证书、论文、项目材料上的姓名与本人姓名 / 别名一致时，系统才会自动判定为本人并走自动归档；未填写时一律保守标记为「待确认」。
  </div>
  <div class="sc-card-text" style="margin-top:6px;">
    <b>排除名单是强隔离</b>：同事、范本作者、学生等姓名一旦列入，相关材料会被判为他人并移入隔离区，不进入你的底库；已预置 3 位排除名单示例，可按需增删。
  </div>
  <div style="display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 2px 0;">{default_pills}</div>
  <div class="sc-card-sub">预置示例来自工作区中的 3 份公示表；它们不是固定规则，可随时在左侧排除名单中修改或删除。</div>
</div>""",
            unsafe_allow_html=True,
        )
        st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
        st.markdown(
            """<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">填写建议</div>
  <div class="sc-list">
    <div class="sc-list-row"><span class="sc-cat-tag">01</span><div class="sc-list-main"><div class="sc-list-title">先填真实姓名与别名</div><div class="sc-list-meta">英文名、曾用名、笔名写入别名；姓名与别名会自动从排除名单中剔除，避免自相矛盾。</div></div></div>
    <div class="sc-list-row"><span class="sc-cat-tag">02</span><div class="sc-list-main"><div class="sc-list-title">再补现任 / 拟申报职称</div><div class="sc-list-meta">与「现职称聘任日期」一起用于任现职年限与职称体检；缺失时相关条件会提示「待补充」。</div></div></div>
    <div class="sc-list-row"><span class="sc-cat-tag">03</span><div class="sc-list-main"><div class="sc-list-title">多人共用一台电脑？</div><div class="sc-list-meta">每位申报人建一个画像，用下拉切换并用「设为当前画像」切换归属基准；材料底库与规则共享同一套。</div></div></div>
  </div>
</div>""",
            unsafe_allow_html=True,
        )


# --------------------------------------------------------------------------- #
# 2) 评审规则
# --------------------------------------------------------------------------- #
def _render_rules_tab(lib) -> None:
    section_title(
        "评审规则",
        "规则只用于「职称评聘」达标体检与申报包导出，不会改动已归档材料；示例模板不是官方政策，请以学校正式文件为准",
    )
    rules = _rules_module()
    if rules is None:
        callout(
            "规则模块暂不可用",
            "未能加载 app.services.rules（规则校验 / 保存模块）。画像与存储设置仍可正常使用；请确认依赖文件完整后刷新页面。",
            tone="error",
            icon="!",
        )
        return

    try:
        summaries = rules.rule_summaries(lib)
    except Exception as exc:  # noqa: BLE001
        callout("读取规则列表失败", esc(f"{type(exc).__name__}: {exc}"), tone="error", icon="!")
        return
    if not summaries:
        empty_state(
            "≡",
            "还没有可用的规则文件",
            "材料库 rules/ 与项目 rules_default/ 目录下都没有 YAML 规则。请先在 rules_default 放置规则模板，并确认材料库目录完整。",
        )
        return

    ss = st.session_state
    paths = [str(s.get("path") or "") for s in summaries if s.get("path")]
    by_path = {str(s.get("path") or ""): s for s in summaries if s.get("path")}
    if not paths:
        callout("规则列表为空", "规则摘要缺少文件路径，无法打开编辑器。", tone="error", icon="!")
        return

    # 处理「职称评聘 → 编辑 / 查看规则」带来的定位：按文件名优先，其次按规则 id / 名称模糊匹配。
    focus_name = str(ss.pop("_settings_rule_focus", "") or "").strip()
    focus_miss = ""
    if focus_name:
        focus_low = focus_name.casefold()
        focus_match = next((p for p in paths if Path(p).name == focus_name), None)
        if focus_match is None:
            focus_match = next(
                (
                    p
                    for p in paths
                    if focus_low == str(by_path[p].get("id") or "").casefold()
                    or focus_low in Path(p).name.casefold()
                    or focus_low in str(by_path[p].get("name") or "").casefold()
                ),
                None,
            )
        if focus_match is not None:
            ss["_settings_rule_pending"] = focus_match
            ss["_settings_rule_focus_hit"] = focus_match
        else:
            focus_miss = focus_name

    pending = ss.pop("_settings_rule_pending", None)
    if pending in by_path:
        ss["settings_rule_sel"] = pending
    if ss.get("settings_rule_sel") not in by_path:
        ss["settings_rule_sel"] = paths[0]

    sel_col, note_col = st.columns([2.5, 0.9], gap="medium", vertical_alignment="bottom")
    with sel_col:
        selected_path_str = st.selectbox(
            "选择要查看 / 编辑的规则文件",
            options=paths,
            format_func=lambda p: _rule_option(by_path[p]),
            key="settings_rule_sel",
            help="材料库 rules/ 优先，其次为项目 rules_default/ 示例模板；未通过校验的规则也会列出并标注原因。",
        )
    with note_col:
        st.caption(f"共 {len(summaries)} 份规则 / 保存在材料库 rules/ 目录")

    focus_hit = str(ss.pop("_settings_rule_focus_hit", "") or "")
    if focus_hit:
        hit_meta = by_path.get(focus_hit, {})
        hit_name = str(hit_meta.get("name") or "")
        callout(
            "已定位到规则文件",
            f"来自「职称评聘 → 编辑 / 查看规则」，已切换到「评审规则」并选中 <code>{esc(Path(focus_hit).name)}</code>"
            + (f"（{esc(hit_name)}）" if hit_name else "")
            + "。",
            tone="info",
            icon="i",
        )
    elif focus_miss:
        st.caption(
            f"未找到规则「{focus_miss}」，已显示当前可用的规则；可在下拉框切换，或确认规则文件是否仍在材料库 rules/ 目录。"
        )

    path = Path(selected_path_str)
    summary = by_path.get(selected_path_str, {})
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except Exception as exc:  # noqa: BLE001
        callout("无法读取规则文件", esc(f"{path}：{exc}"), tone="error", icon="!")
        return

    rule: dict[str, Any] | None = None
    load_error = ""
    try:
        rule = rules.load_rule(path, lib=lib)
    except Exception as exc:  # noqa: BLE001 - RuleError / 文件异常
        load_error = str(exc)

    meta: dict[str, Any] = dict(summary)
    if isinstance(rule, dict):
        meta.update(rule)
    name = str(meta.get("name") or path.stem)
    target_title = str(meta.get("target_title") or "").strip()
    current_title = str(meta.get("current_title") or "").strip()
    version = str(meta.get("version") or "").strip()
    description = str(meta.get("description") or "").strip()
    is_example = bool(meta.get("is_example"))
    disclaimer = str(meta.get("disclaimer") or "").strip()
    source_note = str(meta.get("source_note") or "").strip()
    criteria = rule.get("criteria") if isinstance(rule, dict) else None
    criteria_count = len(criteria) if isinstance(criteria, list) else int(summary.get("criteria_count") or 0)

    tag_parts: list[str] = []
    if is_example:
        tag_parts.append(pill("示例模板 / 非官方政策", "amber", dot=True))
    else:
        tag_parts.append(pill("自定义规则", "teal", dot=True))
    if target_title:
        tag_parts.append(pill(f"拟申报：{target_title}", "blue"))
    if current_title:
        tag_parts.append(pill(f"现任：{current_title}", "slate"))
    if version:
        tag_parts.append(pill(f"版本 {version}", "slate"))

    st.markdown(
        f"""<div class="sc-card" style="padding:15px 17px;margin:2px 0 10px 0;">
  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:10px 16px;">
    <div style="min-width:0;">
      <div class="sc-kicker">规则摘要</div>
      <div style="font-size:1.18rem;font-weight:800;color:var(--sc-ink);line-height:1.45;">{esc(name)}</div>
      <div class="sc-card-sub">{esc(path.name)} / 共 {criteria_count} 条条件 / 保存位置：<span style="{MONO}">{esc(str(path))}</span></div>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:6px;justify-content:flex-end;">{''.join(tag_parts)}</div>
  </div>
  {f'<div class="sc-card-text" style="margin-top:9px;">{esc(description)}</div>' if description else ''}
  {f'<div class="sc-kv" style="margin-top:7px;"><span class="k">来源说明</span><span class="v" style="font-weight:500;">{esc(source_note)}</span></div>' if source_note else ''}
</div>""",
        unsafe_allow_html=True,
    )

    if disclaimer:
        callout(
            "免责声明" + (" / 示例模板不是官方政策" if is_example else ""),
            esc(disclaimer).replace("\n", "<br/>"),
            tone="warning" if is_example else "plain",
            icon="!",
        )
    if load_error:
        callout(
            "当前规则未通过校验",
            esc(load_error) + " 你仍可在下方编辑器直接修正 YAML，然后点击「校验并保存」；未通过校验的规则不会用于体检。",
            tone="error",
            icon="!",
        )

    # 速查：规则类型与字段约定
    type_defs = [
        ("tenure", "任现职年限", "按画像「现职称聘任日期」到统计截止日计算，不看材料范围。"),
        ("count", "数量计数", "满足 filters 的材料数；可 target: 0 做「零违规」检查，支持去重。"),
        ("sum", "数值汇总", "按 value_fields 依次取数值求和（学时、课时、金额等）。"),
        ("duration", "时长累计", "按材料起止周期累计年限，默认合并重叠 / 相接区间。"),
        ("distinct_years", "不同年度数", "按 year_fields 取年度并去重计数，支持 year_pick: first | last。"),
    ]
    type_html = "".join(
        '<div style="display:flex;gap:8px;align-items:baseline;padding:5px 0;border-bottom:1px dashed var(--sc-line-soft);">'
        f'{pill(t, "teal")}<div style="font-size:.79rem;line-height:1.55;"><b style="color:var(--sc-ink);">{esc(n)}</b> '
        f'<span style="color:var(--sc-muted);">{esc(d)}</span></div></div>'
        for t, n, d in type_defs
    )
    field_rows = [
        ("必填", "顶层 id / name / criteria；每条条件 id / title / type / target。"),
        ("常用", "unit、severity（hard | soft）、group、description、filters、scope、as_of。"),
        ("scope", "since: appointment | all | YYYY-MM-DD；until: as_of | YYYY-MM-DD；categories、scenarios。"),
        ("filters", "categories、field_equals、field_contains、title_any、tags_any、score_min、any_of / all_of 等；键间 AND，any_of 为任一满足。"),
        ("专属", "sum → value_fields；count / sum / duration → dedupe_by；distinct_years → year_fields / year_pick；duration → merge_overlaps。"),
        ("示例规则", "is_example: true 时必须填写 disclaimer 与 source_note，并明确标注「示例 / 非官方政策」。"),
    ]
    field_html = "".join(
        '<div style="display:flex;gap:8px;align-items:baseline;padding:5px 0;border-bottom:1px dashed var(--sc-line-soft);">'
        f'<span style="flex:0 0 58px;font-size:.78rem;font-weight:700;color:var(--sc-teal);">{esc(k)}</span>'
        f'<span style="font-size:.79rem;color:var(--sc-text);line-height:1.55;">{esc(v)}</span></div>'
        for k, v in field_rows
    )
    st.markdown(
        f"""<div class="sc-card" style="padding:13px 16px 10px 16px;margin-bottom:12px;">
  <div class="sc-kicker">规则类型与字段约定</div>
  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:2px 26px;margin-top:4px;">
    <div><div class="sc-card-title" style="font-size:.9rem;margin-bottom:4px;">五种规则类型</div>{type_html}</div>
    <div><div class="sc-card-title" style="font-size:.9rem;margin-bottom:4px;">字段约定（未知字段会被校验拒绝）</div>{field_html}</div>
  </div>
  <div class="sc-card-sub" style="margin-top:6px;">完整字段表、判定口径与最小示例见下方「查看规则说明（RULES_SCHEMA.md）」。示例规则中的数值均为演示参数，不是任何学校的真实评审条件。</div>
</div>""",
        unsafe_allow_html=True,
    )

    target = _rule_save_target(lib, path)
    try:
        in_library = path.resolve() == target.resolve()
    except OSError:
        in_library = False
    epoch = int(ss.get(f"_settings_rule_epoch_{path.name}", 0) or 0)
    editor_key = f"settings_rule_editor_{path.name}_{epoch}"

    editor_text = st.text_area(
        "规则 YAML 内容（可直接编辑；保存时先完整校验，遇到未知字段会报错）",
        value=raw_text,
        height=500,
        key=editor_key,
        help="等价于编辑材料库 rules/ 下的 YAML 文件。保存会按规范化字段重写文件；如当前是项目 rules_default 模板，保存会写入材料库 rules/ 同名文件，不会改动项目模板。",
    )
    st.caption(
        "保存会先校验全部字段，再按规范化字段重写 YAML（原有注释不会保留）；如希望保留注释，请先自行备份原文件。"
        + (
            f" 当前选中的是项目 rules_default 模板；保存时会写入材料库 rules/{path.name}，不会修改项目模板。"
            if not in_library
            else ""
        )
    )

    save_col, _save_blank = st.columns([1.25, 3.75], gap="medium")
    with save_col:
        save_clicked = st.button("校验并保存", key="settings_rule_save_btn", type="primary", use_container_width=True)

    if save_clicked:
        # 注意：这里在控件实例化之后，只读取编辑器返回值并显示行内错误，不改任何控件 key。
        parsed: Any = None
        parse_error = ""
        try:
            parsed = yaml.safe_load(editor_text)
        except yaml.YAMLError as exc:
            parse_error = f"YAML 语法错误：{exc}"
        except Exception as exc:  # noqa: BLE001
            parse_error = f"YAML 解析失败：{exc}"
        if parse_error:
            st.error(f"未保存（校验未通过）：{parse_error}")
        elif parsed is None:
            st.error("未保存（校验未通过）：规则内容为空，至少需要 id、name 与 criteria。")
        elif not isinstance(parsed, dict):
            st.error("未保存（校验未通过）：规则文件顶层必须是 YAML 映射（键值对）。")
        else:
            try:
                normalized = rules.validate_rule(parsed)
            except MaterialHubError as exc:
                st.error(f"未保存（校验未通过）：{exc}")
            except Exception as exc:  # noqa: BLE001
                st.error(f"未保存（校验未通过）：{type(exc).__name__}: {exc}")
            else:
                try:
                    # 传入 validate_rule 规范化后的结果；save_rule 会再次校验并原子写盘。
                    saved_path = rules.save_rule(target, normalized)
                except MaterialHubError as exc:
                    st.error(f"保存失败，未写入：{exc}")
                except Exception as exc:  # noqa: BLE001
                    st.error(f"保存失败，未写入：{type(exc).__name__}: {exc}")
                else:
                    log_event(
                        lib,
                        "rules",
                        "保存评审规则",
                        f"{normalized.get('name') or saved_path.name} → {saved_path.name}（{len(normalized.get('criteria') or [])} 条条件）",
                    )
                    ss[f"_settings_rule_epoch_{path.name}"] = epoch + 1
                    if target.resolve() != path.resolve():
                        ss[f"_settings_rule_epoch_{target.name}"] = epoch + 1
                        ss["_settings_rule_pending"] = str(target.resolve())
                    _set_flash(
                        "success",
                        f"规则已保存：{normalized.get('name') or saved_path.name}",
                        f"已通过校验并写入 {saved_path}（{len(normalized.get('criteria') or [])} 条条件）。"
                        "请到「职称评聘」页查看最新达标体检结果；示例规则仅用于演示，不是官方政策。",
                    )
                    st.rerun()

    # 恢复示例模板（二次确认）
    template = DEFAULT_RULES_DIR / path.name
    with st.expander("恢复示例模板（用 rules_default 同名文件覆盖当前规则，需二次确认）", expanded=False):
        if not template.is_file():
            st.caption(
                f"rules_default 中没有与当前规则同名的示例模板（{path.name}），无法恢复。"
                "当前可能是自定义规则，请自行保留备份。"
            )
        else:
            st.caption(
                f"将用项目示例模板 `{template}` 覆盖 `{target}`。当前文件中的修改会被丢弃，且操作不可撤销；"
                "示例模板仅用于功能演示，不是官方评审政策。"
            )
            restore_confirmed = st.checkbox(
                "我确认用示例模板覆盖当前规则文件（二次确认）",
                key=f"settings_rule_restore_confirm_{path.name}",
            )
            if st.button(
                "恢复示例模板",
                key=f"settings_rule_restore_btn_{path.name}",
                disabled=not restore_confirmed,
                use_container_width=False,
            ):
                try:
                    rules.load_rule(template, lib=lib)  # 先确认模板本身可加载，避免恢复出坏规则
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(template, target)
                except Exception as exc:  # noqa: BLE001
                    st.error(f"恢复失败：{exc}")
                else:
                    log_event(lib, "rules", "恢复示例模板", f"{template.name} → {target.name}")
                    ss[f"_settings_rule_epoch_{path.name}"] = epoch + 1
                    if target.resolve() != path.resolve():
                        ss[f"_settings_rule_epoch_{target.name}"] = epoch + 1
                        ss["_settings_rule_pending"] = str(target.resolve())
                    _set_flash(
                        "info",
                        "已恢复示例模板",
                        f"已用 rules_default/{template.name} 覆盖 {target}。提醒：示例模板仅用于功能演示，不是官方评审政策。",
                    )
                    st.rerun()

    # 规则说明（RULES_SCHEMA.md）
    schema_text = ""
    schema_path: Path | None = None
    for candidate in (lib.rules_dir / "RULES_SCHEMA.md", DEFAULT_RULES_DIR / "RULES_SCHEMA.md"):
        try:
            if candidate.is_file():
                schema_text = candidate.read_text(encoding="utf-8")
                schema_path = candidate
                break
        except OSError:
            continue

    with st.expander("查看规则说明（RULES_SCHEMA.md / 完整字段与判定口径）", expanded=False):
        if schema_text:
            st.caption(f"来源：{schema_path}")
            with st.container(height=440, border=False):
                st.markdown(schema_text)
        else:
            st.caption("未找到 RULES_SCHEMA.md；它通常位于材料库 rules/ 或项目 rules_default/ 目录。")


# --------------------------------------------------------------------------- #
# 3) 存储与备份
# --------------------------------------------------------------------------- #
def _render_storage_tab(lib) -> None:
    section_title(
        "存储与备份",
        "本地优先：原件、索引、规则与总台账都在材料库目录中；用百度网盘「同步空间 / 自动备份」绑定根目录即可无感备份",
    )
    root = Path(lib.root)
    total_bytes, total_files = _dir_size(root)
    db_bytes = _db_size(lib)
    ledger_exists = bool(lib.ledger_path.is_file())
    ledger_size = _file_size(lib.ledger_path)
    ledger_mtime = ""
    try:
        if ledger_exists:
            ledger_mtime = datetime.fromtimestamp(lib.ledger_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        ledger_mtime = ""

    disk_total = disk_free = 0
    try:
        usage = shutil.disk_usage(root if root.exists() else root.parent)
        disk_total, disk_free = int(usage.total), int(usage.free)
    except OSError:
        disk_total, disk_free = 0, 0
    disk_foot = "无法读取磁盘信息"
    if disk_total:
        used_pct = max(0.0, min(100.0, (disk_total - disk_free) / disk_total * 100))
        disk_foot = f"总容量 {human_size(disk_total)} / 已用 {used_pct:.0f}%"

    metric_cards(
        [
            {
                "label": "材料库总占用",
                "value": human_size(total_bytes),
                "foot": f"{total_files} 个文件 / 含底库、索引、导出、日志与缓存",
                "icon": "▤",
                "tone": "",
            },
            {
                "label": "SQLite 索引",
                "value": human_size(db_bytes),
                "foot": "materials_index.db（含 WAL / SHM 文件）",
                "icon": "◫",
                "tone": "blue",
            },
            {
                "label": "全量总台账",
                "value": "已生成" if ledger_exists else "未生成",
                "foot": (
                    f"{human_size(ledger_size)}" + (f" / 更新于 {ledger_mtime}" if ledger_mtime else "")
                    if ledger_exists
                    else "可在「AI 与系统」点击「重建全量总台账」"
                ),
                "icon": "▦",
                "tone": "teal" if ledger_exists else "amber",
            },
            {
                "label": "所在磁盘可用",
                "value": human_size(disk_free) if disk_total else "—",
                "foot": disk_foot,
                "icon": "◔",
                "tone": "slate",
            },
        ]
    )

    rows = [
        ("材料库根目录", str(root)),
        ("总台账（自动同步）", str(lib.ledger_path)),
        ("SQLite 索引", str(lib.db_path)),
        ("规则目录", str(lib.rules_dir)),
        ("导出目录", str(lib.exports_dir)),
        ("日志目录", str(lib.logs_dir)),
        ("配置目录", str(lib.config_dir)),
        ("API Key 文件", str(lib.secrets_path)),
    ]
    kv_html = "".join(
        f'<div class="sc-kv"><span class="k">{esc(k)}</span>'
        f'<span class="v" style="{MONO}font-size:.78rem;font-weight:500;">{esc(v)}</span></div>'
        for k, v in rows
    )
    secrets_in_library = False
    try:
        secrets_in_library = bool(is_subpath(lib.secrets_path, root))
    except Exception:  # noqa: BLE001
        secrets_in_library = False

    left, right = st.columns([1.18, 0.82], gap="large")
    with left:
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:8px 12px;">
    <div><div class="sc-kicker">关键路径</div><div class="sc-card-title">材料库在哪里</div></div>
    {pill(f"{total_files} 个文件 / {human_size(total_bytes)}", "teal")}
  </div>
  <div style="margin-top:8px;">{kv_html}</div>
</div>""",
            unsafe_allow_html=True,
        )
        st.caption("路径过长时自动换行显示；点击下方按钮可在资源管理器中打开对应目录 / 定位总台账。")
        b1, b2, b3 = st.columns(3, gap="small")
        with b1:
            if st.button("打开材料库目录", key="settings_open_root_btn", use_container_width=True):
                _open_path(root)
        with b2:
            if st.button("打开规则目录", key="settings_open_rules_btn", use_container_width=True):
                _open_path(lib.rules_dir)
        with b3:
            if st.button(
                "打开总台账位置",
                key="settings_open_ledger_btn",
                use_container_width=True,
                help="总台账已生成时在资源管理器中选中该文件；未生成时打开材料库根目录。",
            ):
                _open_path(lib.ledger_path, select=True)

    with right:
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">百度网盘无感备份</div>
  <div class="sc-card-title">绑定根目录，自动增量备份</div>
  <div class="sc-card-text" style="margin-top:8px;line-height:1.85;">
    ① 安装并登录官方百度网盘 PC 客户端。<br/>
    ② 打开「同步空间」或「自动备份」，选择本机文件夹并绑定材料库根目录。<br/>
    ③ 之后新增 / 修订的材料与总台账会自动同步；导出包较大时可在确认已备份后定期清理（99_一键导出申报包）。
  </div>
  <div class="sc-kv" style="margin-top:8px;"><span class="k">需要绑定的根目录</span><span class="v" style="{MONO}font-size:.78rem;">{esc(str(root))}</span></div>
  <div class="sc-card-sub" style="margin-top:8px;">绑定「根目录」即可同时覆盖 12 类底库、数据库、总台账与规则，无需单独绑定子目录。同步前请先关闭正在写入的 Excel 与导出任务。</div>
</div>""",
            unsafe_allow_html=True,
        )
        baidu = _find_baidunetdisk()
        if baidu is not None:
            if st.button("打开百度网盘", key="settings_open_baidu_btn", use_container_width=True):
                _open_path(baidu)
            st.caption(f"已在本机定位到百度网盘客户端：{baidu.name}。若未登录，请先在客户端完成登录后再绑定根目录。")
        else:
            st.caption("未在常见安装位置找到百度网盘客户端；请手动打开百度网盘，并按上方步骤绑定材料库根目录。")

    st.markdown("<div style='height:2px'></div>", unsafe_allow_html=True)
    if secrets_in_library:
        callout(
            "API Key 不应放进材料库",
            f"检测到密钥文件位于材料库内：<code>{esc(str(lib.secrets_path))}</code>，它会被百度网盘一并同步。"
            "请将配置目录移出材料库（设置环境变量 <code>MATERIAL_HUB_CONFIG_DIR</code>，或修改 config/app.yaml 后重启），"
            "再回到「AI 与系统 → AI 配置」重新保存 API Key。",
            tone="error",
            icon="!",
        )
    else:
        callout(
            "API Key 不随材料库同步",
            f"API Key 只保存在材料库之外的 <code>{esc(str(lib.secrets_path))}</code>（当前配置目录 "
            f"<code>{esc(str(lib.config_dir))}</code>，可用环境变量 <code>MATERIAL_HUB_CONFIG_DIR</code> 覆盖）。"
            "请勿把 <code>config/secrets.yaml</code> 复制进材料库，也不要提交到版本库或发给他人；需要清除时，"
            "到「AI 与系统 → AI 配置」点击「清除已保存密钥」。",
            tone="plain",
            icon="i",
        )
    callout(
        "打开 Excel 可能锁定总台账",
        "Windows 上用 Excel 打开《全量业绩总台账(自动同步).xlsx》时会独占文件，此时归档、修订或封存触发的自动重建会失败（不影响材料归档）。"
        "请先关闭 Excel，再到「AI 与系统」点击「重建全量总台账」。",
        tone="warning",
        icon="!",
    )
    callout(
        "本地优先的数据边界",
        "材料原件、SQLite 索引、规则、总台账与导出包都保存在本机材料库。只有在「AI 与系统」启用大模型后，待识别材料的文本或首页图像才会发送至所配置的模型接口；"
        "其余功能完全本地运行。百度网盘同步由您本机安装的客户端完成，同步到哪个账号由您控制。",
        tone="info",
        icon="i",
    )
