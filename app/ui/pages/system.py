"""AI 与系统：大模型配置、系统诊断、备份安全与关于。"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import streamlit as st

from app import __app_name__, __version__
from app.bootstrap import DEFAULT_EXCLUDED_NAMES
from app.errors import MaterialHubError
from app.services import settings as settings_service
from app.services.events import list_events, log_event
from app.services.ledger import rebuild_ledger
from app.services.materials import material_stats
from app.services.ocr import ocr_status
from app.services.review import review_counts
from app.ui.components import (
    callout,
    esc,
    human_size,
    list_audit_html,
    metric_cards,
    page_header,
    pill,
    section_title,
)
from app.utils import format_cn_datetime, is_subpath, now_dt, now_iso

MONO = "font-family:Consolas,'Microsoft YaHei UI',monospace;"


# --------------------------------------------------------------------------- #
# 通用小工具
# --------------------------------------------------------------------------- #
def _set_flash(kind: str, title: str, detail: str | None = None) -> None:
    """排入一条跨 rerun 的提示（由 main.render_flashes 统一展示）。"""
    st.session_state["_sc_flashes"] = [
        {"kind": kind, "title": title, "detail": detail, "message": title}
    ]


def _load_ai(lib) -> tuple[Any, str]:
    try:
        return settings_service.get_ai_settings(lib), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def _test_ai_connection(settings_obj: Any) -> tuple[bool, str]:
    """兼容 test_ai_connection 位于 app.services.settings 或 app.services.ai 两种落点。"""
    fn = getattr(settings_service, "test_ai_connection", None)
    if not callable(fn):
        try:
            from app.services.ai import test_ai_connection as ai_test  # type: ignore[no-redef]

            fn = ai_test
        except Exception:  # noqa: BLE001
            fn = None
    if not callable(fn):
        return False, "当前环境缺少连接测试函数（app.services.ai.test_ai_connection）"
    try:
        result = fn(settings_obj)
    except Exception as exc:  # noqa: BLE001
        return False, f"连接测试异常：{type(exc).__name__}: {exc}"
    if isinstance(result, tuple) and len(result) == 2:
        return bool(result[0]), str(result[1])
    if isinstance(result, dict):
        return bool(result.get("ok")), str(result.get("message") or result.get("detail") or "")
    return False, f"连接测试返回格式异常：{result!r}"


def _provider_key_state(lib, provider: str, ai: Any, presets: dict[str, Any]) -> dict[str, Any]:
    """返回指定服务商的密钥状态（不暴露明文），优先级：环境变量 > 本地凭据文件。"""
    preset = presets.get(provider, {})
    env_name = str(preset.get("env_key") or "")
    env_val = os.environ.get(env_name, "").strip() if env_name else ""
    local_key = ""
    try:
        secrets = settings_service.load_secrets(lib)
        keys = secrets.get("ai_keys") if isinstance(secrets, dict) else {}
        if isinstance(keys, dict):
            local_key = str(keys.get(provider) or "").strip()
    except Exception:  # noqa: BLE001
        local_key = ""
    if not local_key and ai is not None and ai.provider == provider and getattr(ai, "api_key", ""):
        if "环境" not in str(getattr(ai, "api_key_source", "") or ""):
            local_key = str(ai.api_key)
    key = ""
    source = "none"
    if env_val:
        key, source = env_val, f"环境变量 {env_name}"
    elif local_key:
        key, source = local_key, "本地凭据文件"
    return {
        "env_name": env_name,
        "env_set": bool(env_val),
        "has_local": bool(local_key),
        "key": key,
        "source": source,
    }


def _saved_key_label(ai: Any) -> str:
    """当前生效配置的 API Key 来源文案（永不返回明文）。"""
    if not getattr(ai, "api_key", ""):
        return "未配置（本地规则模式）"
    source = str(getattr(ai, "api_key_source", "") or "")
    if source.startswith("环境变量"):
        return f"已配置 / {source}"
    if "本地" in source:
        return "已配置 / 本地凭据文件（config/secrets.yaml）"
    return "已配置"


def _build_test_settings(provider: str, data: dict[str, Any], typed_key: str, key_state: dict[str, Any]) -> Any:
    api_key = typed_key or str(key_state.get("key") or "")
    if typed_key:
        source = "本次输入（未保存）"
    elif key_state.get("env_set"):
        source = f"环境变量 {key_state.get('env_name', '')}"
    elif key_state.get("has_local"):
        source = "本地凭据文件"
    else:
        source = "none"
    return SimpleNamespace(
        enabled=True,
        provider=provider,
        base_url=str(data.get("base_url") or "").strip().rstrip("/"),
        text_model=str(data.get("text_model") or "").strip(),
        vision_model=str(data.get("vision_model") or "").strip(),
        timeout_seconds=max(10, min(300, int(data.get("timeout_seconds") or 90))),
        max_retries=max(0, min(3, int(data.get("max_retries") or 0))),
        api_key=api_key,
        api_key_source=source,
    )


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=now_dt().tzinfo)
    return dt


def _age_text(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    if sec < 60:
        return f"{int(sec)} 秒前"
    if sec < 3600:
        return f"{int(sec // 60)} 分钟前"
    if sec < 86400:
        return f"{int(sec // 3600)} 小时前"
    return f"{int(sec // 86400)} 天前"


def _hb_age(hb: Any) -> float | None:
    if not isinstance(hb, dict):
        return None
    dt = _parse_dt(hb.get("updated_at"))
    if dt is None:
        return None
    try:
        return max(0.0, (now_dt() - dt).total_seconds())
    except Exception:  # noqa: BLE001
        return None


def _relative_time(value: Any) -> str:
    dt = _parse_dt(value)
    if dt is None:
        return "—"
    delta = max(0.0, (now_dt() - dt).total_seconds())
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{int(delta // 60)} 分钟前"
    if delta < 86400:
        return f"{int(delta // 3600)} 小时前"
    return dt.strftime("%m-%d %H:%M")


def _fmt_dt(value: Any) -> str:
    if not value:
        return "—"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    try:
        return format_cn_datetime(str(value))
    except Exception:  # noqa: BLE001
        return str(value)


def _hb_html(hb: Any, stale_after: float) -> str:
    """心跳状态的一行说明（含 > 阈值过期判断）。"""
    if not isinstance(hb, dict) or not hb:
        return '<span style="color:var(--sc-muted);">暂无心跳记录（服务可能尚未启动）</span>'
    status = str(hb.get("status") or "unknown")
    age = _hb_age(hb)
    if age is None:
        return f'<span style="color:var(--sc-muted);">心跳时间无法解析 / 状态 {esc(status)}</span>'
    if age <= stale_after:
        color = "var(--sc-teal)" if status == "running" else "var(--sc-amber)"
        return f'<span style="color:{color};">●</span> 心跳 {esc(_age_text(age))} / 状态 {esc(status)}'
    return (
        f'<span style="color:var(--sc-amber);">●</span> 心跳已过期（{esc(_age_text(age))}，阈值 {int(round(stale_after))} 秒）'
        f" / 状态 {esc(status)}"
    )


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


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _db_size(lib) -> int:
    db_path = lib.db_path
    return sum(_file_size(Path(str(db_path) + suffix)) for suffix in ("", "-wal", "-shm"))


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001
        return False


def _pkg_version(*names: str) -> str:
    for name in names:
        try:
            return importlib.metadata.version(name)
        except Exception:  # noqa: BLE001
            continue
    return ""


def _dependency_statuses() -> list[dict[str, Any]]:
    try:
        ocr_info = ocr_status()
    except Exception as exc:  # noqa: BLE001
        ocr_info = {"available": False, "engine": f"状态读取失败：{exc}", "loaded": False}
    specs: list[dict[str, Any]] = [
        {
            "name": "PyMuPDF",
            "purpose": "PDF 文本提取与扫描件首页渲染",
            "tag": "PDF",
            "modules": ["fitz", "pymupdf"],
            "packages": ["PyMuPDF", "pymupdf"],
            "required": True,
        },
        {
            "name": "python-docx",
            "purpose": "DOCX 正文读取与 Word 申报文稿导出",
            "tag": "DOC",
            "modules": ["docx"],
            "packages": ["python-docx"],
            "required": True,
        },
        {
            "name": "openpyxl",
            "purpose": "Excel 读取、总台账与申报表导出",
            "tag": "XLS",
            "modules": ["openpyxl"],
            "packages": ["openpyxl"],
            "required": True,
        },
        {
            "name": "PyYAML",
            "purpose": "画像、评审规则与本地配置读写",
            "tag": "YML",
            "modules": ["yaml"],
            "packages": ["PyYAML"],
            "required": True,
        },
        {
            "name": "RapidOCR",
            "purpose": "本地 OCR（扫描件 / 盲盒图片）；缺失时自动跳过",
            "tag": "OCR",
            "modules": ["rapidocr_onnxruntime"],
            "packages": ["rapidocr-onnxruntime"],
            "required": False,
            "available": bool(ocr_info.get("available")),
            "extra": "",
        },
        {
            "name": "watchdog",
            "purpose": "本地收件箱文件监听",
            "tag": "FS",
            "modules": ["watchdog"],
            "packages": ["watchdog"],
            "required": False,
        },
        {
            "name": "APScheduler",
            "purpose": "历史盘漏斗定时扫描",
            "tag": "CRON",
            "modules": ["apscheduler"],
            "packages": ["APScheduler"],
            "required": False,
        },
        {
            "name": "FastAPI",
            "purpose": "企业微信回调服务（独立进程，可选）",
            "tag": "API",
            "modules": ["fastapi"],
            "packages": ["fastapi"],
            "required": False,
        },
    ]
    statuses: list[dict[str, Any]] = []
    for spec in specs:
        available = spec.get("available")
        if available is None:
            available = any(_module_available(m) for m in spec["modules"])
        statuses.append(
            {
                "name": spec["name"],
                "purpose": spec["purpose"],
                "tag": spec["tag"],
                "required": spec["required"],
                "available": bool(available),
                "version": _pkg_version(*spec["packages"]),
                "extra": spec.get("extra", ""),
            }
        )
    return statuses


def _get_runtime(lib) -> tuple[dict[str, Any], str]:
    """优先取 app.services.runtime.get_runtime_status；兼容 settings 落点与心跳表回退。"""
    errors: list[str] = []
    for module_name in ("app.services.runtime", "app.services.settings"):
        try:
            mod = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{module_name}: {type(exc).__name__}: {exc}")
            continue
        fn = getattr(mod, "get_runtime_status", None)
        if not callable(fn):
            continue
        try:
            data = fn(lib)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{module_name}.get_runtime_status: {type(exc).__name__}: {exc}")
            continue
        if isinstance(data, dict):
            return data, ""
        errors.append(f"{module_name}.get_runtime_status 返回类型异常")

    heartbeats: dict[str, dict[str, Any]] = {}
    try:
        from app.db import session

        with session(lib) as con:
            rows = con.execute(
                "SELECT service, status, detail, pid, updated_at FROM runtime_heartbeats"
            ).fetchall()
        heartbeats = {str(r["service"]): dict(r) for r in rows}
    except Exception:  # noqa: BLE001
        heartbeats = {}
    fallback: dict[str, Any] = {
        "time": now_iso(),
        "enabled": True,
        "disabled_by_env": False,
        "started": False,
        "started_at": None,
        "scheduler": {
            "running": False,
            "online": False,
            "enabled": False,
            "cron": "",
            "scope": "incremental",
            "valid": False,
            "error": "",
            "next_run": None,
            "heartbeat": heartbeats.get("scheduler"),
        },
        "inbox": {
            "running": False,
            "enabled": True,
            "watch_dir": str(lib.inbox_dir),
            "heartbeat": heartbeats.get("inbox"),
        },
        "wecom": {
            "configured": False,
            "notify_ready": False,
            "running": False,
            "heartbeat": heartbeats.get("wecom"),
        },
        "heartbeats": heartbeats,
        "errors": [],
        "stale_after_seconds": 120,
    }
    return fallback, "；".join(errors) or "未找到 get_runtime_status"


# --------------------------------------------------------------------------- #
# 页面入口
# --------------------------------------------------------------------------- #
def render(lib) -> None:
    ai, ai_error = _load_ai(lib)
    meta_parts: list[str] = []
    if ai is None:
        meta_parts.append(pill("AI 配置读取失败", "red"))
    elif ai.enabled and ai.configured:
        meta_parts.append(pill("大模型增强 / 已就绪", "teal", dot=True))
    elif ai.enabled:
        meta_parts.append(pill("大模型已启用 / 配置待补全", "amber", dot=True))
    else:
        meta_parts.append(pill("本地规则模式 / 离线可用", "slate", dot=True))
    meta_parts.append(pill(f"师材 v{__version__}", "slate"))

    page_header(
        "SYSTEM / AI 与系统",
        "AI 增强与系统运行状态",
        "本地优先：不配置大模型也能完整使用本地规则与本地 OCR；启用 AI 后仅将待识别材料的文本 / 首页图像发送至您所配置的模型接口，调用失败自动回退本地规则。",
        " ".join(meta_parts),
    )

    # 带 key 的 tabs：切换分区触发 rerun 并记住当前分区；按钮操作后的 rerun 不会跳回第一个标签页。
    tab_ai, tab_diag, tab_security, tab_about = st.tabs(
        ["AI 配置", "系统诊断", "备份与安全", "关于"],
        key="system_tabs",
        on_change="rerun",
    )
    with tab_ai:
        _render_ai_tab(lib, ai, ai_error)
    with tab_diag:
        _render_diagnostics_tab(lib)
    with tab_security:
        _render_security_tab(lib, ai)
    with tab_about:
        _render_about_tab(lib)


# --------------------------------------------------------------------------- #
# 1) AI 配置
# --------------------------------------------------------------------------- #
def _render_ai_tab(lib, ai: Any, ai_error: str = "") -> None:
    section_title(
        "AI 增强配置",
        "可选增强：未启用、未配置或调用失败时，系统自动回退本地规则 + 本地 OCR，不影响上传、复核与归档",
    )
    if ai is None:
        callout("读取 AI 配置失败", esc(ai_error or "未知错误"), tone="error", icon="!")
        return
    presets = dict(getattr(settings_service, "PROVIDER_PRESETS", {}) or {})
    if not presets:
        callout("缺少服务商预置", "未找到 PROVIDER_PRESETS，无法渲染 AI 配置表单。", tone="error", icon="!")
        return
    provider_keys = list(presets.keys())
    ss = st.session_state
    default_provider = ai.provider if ai.provider in presets else provider_keys[0]
    if ss.get("ai_provider_cfg") not in presets:
        ss["ai_provider_cfg"] = default_provider

    nonce = int(ss.get("_system_ai_nonce", 0) or 0)
    # 保存 / 清除成功后 nonce 会 +1；在控件实例化之前清理旧一轮表单状态（含旧 API Key 输入）。
    for key in [
        k
        for k in list(ss.keys())
        if isinstance(k, str) and k.startswith("ai_form_") and not k.startswith(f"ai_form_{nonce}_")
    ]:
        try:
            del ss[key]
        except KeyError:
            pass

    left, right = st.columns([1.35, 1], gap="large")
    with left:
        provider = st.selectbox(
            "模型服务商",
            options=provider_keys,
            format_func=lambda p: f"{presets[p].get('label', p)}（{p}）",
            key="ai_provider_cfg",
            help="选择预置服务商可自动带出 Base URL 与模型名；自定义接口须兼容 OpenAI Chat Completions 协议。",
        )
        preset = presets.get(provider, {})
        prefix = f"ai_form_{nonce}_{provider}"
        saved_is_current = ai.provider == provider
        key_state = _provider_key_state(lib, provider, ai, presets)
        # 从未保存过 AI 配置时，视觉模型也按服务商预置带出（get_ai_settings 的默认空串会覆盖预置值）。
        try:
            ai_never_saved = settings_service.get_setting(lib, "ai", None) is None
        except Exception:  # noqa: BLE001
            ai_never_saved = False
        init_vision = ai.vision_model if saved_is_current else str(preset.get("vision_model") or "")
        if saved_is_current and ai_never_saved:
            init_vision = str(preset.get("vision_model") or "")

        enabled = st.toggle(
            "启用大模型增强",
            value=bool(ai.enabled),
            key=f"{prefix}_enabled",
            help="关闭后全部识别走本地规则 + 本地 OCR；已保存的 API Key 与模型配置会保留，不会被删除。",
        )
        base_url = st.text_input(
            "API Base URL",
            value=ai.base_url if saved_is_current else str(preset.get("base_url") or ""),
            placeholder="https://…/v1",
            key=f"{prefix}_base_url",
            help="OpenAI 兼容接口根地址，例如 https://dashscope.aliyuncs.com/compatible-mode/v1；末尾不需要 /chat/completions。",
        )
        m1, m2 = st.columns(2, gap="medium")
        with m1:
            text_model = st.text_input(
                "文本模型",
                value=ai.text_model if saved_is_current else str(preset.get("text_model") or ""),
                placeholder="例如 qwen-plus / deepseek-chat",
                key=f"{prefix}_text_model",
                help="用于电子版 PDF / DOCX / XLSX / TXT 提取文字后的识别；填写服务商控制台中的模型 ID。",
            )
        with m2:
            vision_model = st.text_input(
                "视觉模型（可留空）",
                value=init_vision,
                placeholder="例如 qwen-vl-max / glm-4v-flash",
                key=f"{prefix}_vision_model",
                help="用于扫描件 / 图片的多模态识别；留空时图片先走本地 OCR，再用文本模型识别文字。",
            )
        n1, n2 = st.columns(2, gap="medium")
        with n1:
            timeout_seconds = st.number_input(
                "请求超时（秒）",
                min_value=10,
                max_value=300,
                step=5,
                value=int(ai.timeout_seconds if saved_is_current else 90),
                key=f"{prefix}_timeout",
                help="单次模型调用超时；超时后自动回退本地规则 + OCR。范围 10–300 秒。",
            )
        with n2:
            max_retries = st.number_input(
                "失败重试次数",
                min_value=0,
                max_value=3,
                step=1,
                value=int(ai.max_retries if saved_is_current else 1),
                key=f"{prefix}_retries",
                help="网络错误 / 限流时最多重试的次数；范围 0–3。重试仍失败会自动回退本地规则。",
            )

        st.markdown("<div style='height:2px'></div>", unsafe_allow_html=True)
        key_bits: list[str] = []
        if key_state["env_set"]:
            key_bits.append(f"环境变量 {key_state['env_name']} 已设置")
        if key_state["has_local"]:
            key_bits.append("本地凭据文件已保存")
        if key_bits:
            st.caption(
                "API Key 状态：" + "；".join(key_bits) + "。出于安全考虑不显示明文，输入框留空表示继续使用已保存的密钥。"
            )
        else:
            st.caption(
                "API Key 状态：当前服务商尚未配置。可在此粘贴，保存后写入材料库之外的 config/secrets.yaml；也可改用环境变量。"
            )
        api_key_input = st.text_input(
            "API Key（留空表示不修改）",
            value="",
            type="password",
            placeholder="粘贴 API Key；已保存的密钥不会显示",
            key=f"{prefix}_api_key",
            help=f"环境变量 {preset.get('env_key', '')} 优先于本地凭据文件；密钥只保存在本机，不随材料库同步。",
        )
        st.caption("保存后即生效；点击「测试连接」使用当前表单（含尚未保存的输入）发送一次最小化请求，不会保存配置，也不会上传材料。")

        b1, b2 = st.columns([1.05, 1.2], gap="medium")
        with b1:
            save_clicked = st.button("保存 AI 配置", key="system_ai_save_btn", type="primary", use_container_width=True)
        with b2:
            test_clicked = st.button(
                "测试连接（不保存）",
                key="system_ai_test_btn",
                use_container_width=True,
                help="使用当前表单中的 Base URL、模型与 API Key 发送一次最小化文本请求；不会保存配置，也不会上传任何材料。",
            )

        typed_key = (api_key_input or "").strip()
        save_data = {
            "enabled": bool(enabled),
            "provider": provider,
            "base_url": (base_url or "").strip(),
            "text_model": (text_model or "").strip(),
            "vision_model": (vision_model or "").strip(),
            "timeout_seconds": int(timeout_seconds),
            "max_retries": int(max_retries),
        }

        if test_clicked:
            draft = _build_test_settings(provider, save_data, typed_key, key_state)
            if not draft.api_key:
                st.warning("尚未配置 API Key：请先在输入框粘贴 API Key（或先保存密钥）后再测试连接。")
            elif not str(draft.base_url).startswith(("http://", "https://")):
                st.warning("测试前请填写以 http:// 或 https:// 开头的 API Base URL。")
            elif not str(draft.text_model).strip():
                st.warning("测试前请填写文本模型名称。")
            else:
                with st.spinner("正在发送最小化测试请求（不会上传材料）…"):
                    ok, message = _test_ai_connection(draft)
                if ok:
                    st.success(f"连接成功：{message}")
                else:
                    st.error(f"连接失败：{message}")
                st.caption(
                    "以上仅测试当前表单，尚未保存。"
                    + (
                        f"当前使用的密钥来源：{draft.api_key_source}。"
                        if getattr(draft, "api_key_source", "") not in ("", "none")
                        else ""
                    )
                )

        if save_clicked:
            try:
                saved = settings_service.save_ai_settings(lib, save_data, api_key=typed_key or None)
            except MaterialHubError as exc:
                st.error(f"保存失败，未写入：{exc}")
            except Exception as exc:  # noqa: BLE001
                st.error(f"保存失败，未写入：{type(exc).__name__}: {exc}")
            else:
                key_note = "，并已更新 API Key" if typed_key else ""
                log_event(
                    lib,
                    "ai",
                    "更新 AI 配置",
                    f"{saved.provider} / enabled={saved.enabled} / 文本模型={saved.text_model or '—'}{key_note}",
                )
                ss["_system_ai_nonce"] = nonce + 1
                if saved.configured:
                    detail = (
                        f"当前生效：{presets.get(saved.provider, {}).get('label', saved.provider)} / 文本模型 {saved.text_model}。"
                        "后续识别会使用大模型增强；调用失败自动回退本地规则。"
                    )
                elif saved.enabled:
                    detail = "配置已保存，但仍缺少 API Key / Base URL / 文本模型之一，实际识别仍按本地规则运行；请补全后重新保存。"
                else:
                    detail = "大模型增强当前处于关闭状态，全部识别继续使用本地规则 + 本地 OCR；配置与密钥已保留。"
                _set_flash("success", "AI 配置已保存", detail)
                st.rerun()

        with st.expander("清除当前服务商已保存的 API Key（二次确认）", expanded=False):
            local_saved = bool(key_state["has_local"])
            if local_saved:
                st.caption("仅清除材料库之外 config/secrets.yaml 中该服务商的密钥，不会删除其他服务商密钥、模型配置或环境变量。")
            else:
                st.caption(
                    f"本地凭据文件中没有「{presets.get(provider, {}).get('label', provider)}」的 API Key，无需清除。"
                )
            if key_state["env_set"]:
                st.caption(f"注意：环境变量 {key_state['env_name']} 已设置且优先级更高；如需彻底停用，请同时移除该环境变量。")
            clear_confirmed = st.checkbox(
                "我确认清除该服务商已保存的 API Key（二次确认）",
                key=f"system_ai_clear_confirm_{provider}_{nonce}",
            )
            if st.button(
                "清除已保存密钥",
                key=f"system_ai_clear_btn_{provider}_{nonce}",
                disabled=not (clear_confirmed and local_saved),
                use_container_width=False,
            ):
                try:
                    settings_service.clear_ai_key(lib, provider)
                except Exception as exc:  # noqa: BLE001
                    st.error(f"清除失败：{exc}")
                else:
                    log_event(lib, "ai", "清除已保存 API Key", f"{provider}")
                    ss["_system_ai_nonce"] = nonce + 1
                    _set_flash(
                        "info",
                        "已清除已保存的 API Key",
                        f"已移除「{presets.get(provider, {}).get('label', provider)}」的本机密钥。"
                        + (
                            "环境变量中的密钥仍然有效。"
                            if key_state["env_set"]
                            else "若模型配置仍启用且没有其他密钥，识别会自动回退本地规则。"
                        ),
                    )
                    st.rerun()

    with right:
        if ai.enabled and ai.configured:
            status_title = "大模型增强已启用"
            status_detail = (
                "文本类材料走文本模型；扫描件 / 图片在配置了视觉模型时走多模态，否则先本地 OCR 再交给文本模型。"
                "调用失败自动回退本地规则。"
            )
            status_pill = pill("已就绪", "teal", dot=True)
        elif ai.enabled:
            status_title = "已启用，但配置尚不完整"
            status_detail = "缺少 API Key、Base URL 或文本模型之一，实际识别仍按本地规则运行；补全并保存后生效。"
            status_pill = pill("待补全", "amber", dot=True)
        else:
            status_title = "本地规则模式"
            status_detail = "未启用大模型增强：全部识别使用本地规则与本地 OCR，完全离线可用，不产生任何 API 费用。"
            status_pill = pill("离线可用", "slate", dot=True)
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">当前生效状态（已保存）</div>
  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;">
    <div class="sc-card-title">{esc(status_title)}</div>{status_pill}
  </div>
  <div class="sc-card-text" style="margin-top:8px;">{esc(status_detail)}</div>
  <div class="sc-kv" style="margin-top:7px;"><span class="k">服务商</span><span class="v">{esc(str(presets.get(ai.provider, {}).get('label', ai.provider)))}</span></div>
  <div class="sc-kv"><span class="k">文本模型</span><span class="v">{esc(ai.text_model or '—')}</span></div>
  <div class="sc-kv"><span class="k">视觉模型</span><span class="v">{esc(ai.vision_model or '未配置（图片走本地 OCR）')}</span></div>
  <div class="sc-kv"><span class="k">API Key</span><span class="v">{esc(_saved_key_label(ai))}</span></div>
  <div class="sc-kv"><span class="k">超时 / 重试</span><span class="v">{int(ai.timeout_seconds)} 秒 / 最多 {int(ai.max_retries)} 次</span></div>
</div>""",
            unsafe_allow_html=True,
        )
        st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
        st.markdown(
            """<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">模型名怎么填</div>
  <div class="sc-card-text" style="line-height:1.85;">
    模型名填服务商控制台中的<strong>模型 ID</strong>，不是显示名：<br/>
    <span class="sc-dot" aria-hidden="true">■</span>通义千问：<code>qwen-plus</code>（文本）/ <code>qwen-vl-max</code>（视觉）<br/>
    <span class="sc-dot" aria-hidden="true">■</span>智谱 GLM：<code>glm-4-flash</code>（文本）/ <code>glm-4v-flash</code>（视觉）<br/>
    <span class="sc-dot" aria-hidden="true">■</span>DeepSeek：<code>deepseek-chat</code>（仅文本，视觉模型留空）<br/>
    <span class="sc-dot" aria-hidden="true">■</span>自定义：填写兼容 OpenAI <code>/chat/completions</code> 的任意模型 ID；Base URL 写接口根地址，末尾无需带 <code>/chat/completions</code>。<br/>
    视觉模型留空不影响使用：图片 / 扫描件会先用本地 OCR 提取文字，再交给文本模型。
  </div>
</div>""",
            unsafe_allow_html=True,
        )
        st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
        callout(
            "费用与隐私边界",
            "启用后，待识别材料的正文文本或首页图像会发送至您所配置的模型服务商；原件始终只保存在本机。"
            "API 调用按服务商标价计费，由您与服务商结算，建议先用低成本模型小批量试用。"
            "敏感材料可随时关闭大模型增强，完整回退本地规则 + OCR。",
            tone="plain",
            icon="i",
        )
        callout(
            "失败自动回退，AI 只作建议",
            "未配置、超时、限流、返回内容无法解析时，系统自动回退本地规则 + 本地 OCR，不阻断上传与归档。"
            "AI 的识别结果始终只是建议，需要在「人工复核」确认后才写入底库。",
            tone="info",
            icon="i",
        )


# --------------------------------------------------------------------------- #
# 2) 系统诊断
# --------------------------------------------------------------------------- #
def _render_diagnostics_tab(lib) -> None:
    section_title("系统诊断", "只读检查本地依赖、数据库、总台账与后台运行时；异常只提示，不阻断使用")
    diag_errors: list[str] = []
    try:
        stats = material_stats(lib)
    except Exception as exc:  # noqa: BLE001
        stats = {"total": 0, "categories_covered": 0, "total_size": 0}
        diag_errors.append(f"材料统计失败：{type(exc).__name__}: {exc}")
    try:
        counts = review_counts(lib)
    except Exception as exc:  # noqa: BLE001
        counts = {"pending": 0, "quarantined": 0, "pending_by_source": {}}
        diag_errors.append(f"复核统计失败：{type(exc).__name__}: {exc}")
    try:
        events = list_events(lib, limit=8)
    except Exception as exc:  # noqa: BLE001
        events = []
        diag_errors.append(f"审计读取失败：{type(exc).__name__}: {exc}")

    db_bytes = _db_size(lib)
    latest = events[0] if events else None
    latest_time = _relative_time(latest.get("created_at")) if latest else "—"
    latest_title = str(latest.get("title") or "") if latest else ""
    latest_title_short = latest_title if len(latest_title) <= 30 else latest_title[:30] + "…"
    pending_by_source = counts.get("pending_by_source") if isinstance(counts.get("pending_by_source"), dict) else {}

    metric_cards(
        [
            {
                "label": "已归档材料",
                "value": int(stats.get("total") or 0),
                "suffix": "份",
                "foot": f"覆盖 {int(stats.get('categories_covered') or 0)}/12 类 / {human_size(stats.get('total_size') or 0)}",
                "icon": "▤",
                "tone": "",
            },
            {
                "label": "待人工复核",
                "value": int(counts.get("pending") or 0),
                "suffix": "条",
                "foot": f"历史盘候选 {int(pending_by_source.get('scan', 0) or 0)} 条 / 已隔离 {int(counts.get('quarantined') or 0)} 条",
                "icon": "◎",
                "tone": "amber" if counts.get("pending") else "teal",
            },
            {
                "label": "数据库大小",
                "value": human_size(db_bytes),
                "foot": "materials_index.db / 含 WAL / SHM",
                "icon": "◫",
                "tone": "blue",
            },
            {
                "label": "最近审计",
                "value": latest_time,
                "foot": latest_title_short or "暂无审计记录",
                "icon": "◷",
                "tone": "slate",
            },
        ]
    )

    if diag_errors:
        callout(
            "部分诊断数据读取失败",
            "<br/>".join(esc(e) for e in diag_errors),
            tone="warning",
            icon="!",
        )

    runtime, runtime_error = _get_runtime(lib)
    stale_after = float(runtime.get("stale_after_seconds") or 120) if isinstance(runtime, dict) else 120.0
    disabled_by_env = bool(runtime.get("disabled_by_env"))
    started = bool(runtime.get("started"))

    if runtime.get("errors"):
        callout(
            "后台运行时启动告警",
            "<br/>".join(esc(str(e)) for e in (runtime.get("errors") or [])),
            tone="warning",
            icon="!",
        )
    if disabled_by_env:
        callout(
            "后台运行时已由环境变量关闭",
            "检测到 MATERIAL_HUB_DISABLE_RUNTIME=1：定时调度与收件箱监听未启动（测试 / 无后台模式）。"
            "不影响手动上传、扫描、归档与重建总台账。",
            tone="plain",
            icon="i",
        )
    if runtime_error:
        callout("运行时状态读取失败", esc(runtime_error) + " 以下为心跳表的保守回退视图。", tone="warning", icon="!")

    ledger_exists = bool(lib.ledger_path.is_file())
    ledger_text = "<span style='color:var(--sc-amber);font-weight:650;'>未生成</span> / 建议点击下方「重建全量总台账」"
    if ledger_exists:
        try:
            stt = lib.ledger_path.stat()
            ledger_text = (
                f"<span style='color:var(--sc-teal);font-weight:650;'>已生成</span> / {esc(human_size(stt.st_size))}"
                f" / {esc(datetime.fromtimestamp(stt.st_mtime).strftime('%Y-%m-%d %H:%M'))}"
            )
        except OSError:
            ledger_text = "<span style='color:var(--sc-teal);font-weight:650;'>已生成</span>"

    left, right = st.columns([1.25, 1], gap="large")
    with left:
        audit_html = list_audit_html(events, limit=6)
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:8px 12px;">
    <div><div class="sc-kicker">本地库</div><div class="sc-card-title">数据与最近审计</div></div>
    {pill("只读诊断", "slate")}
  </div>
  <div style="margin-top:8px;">
    <div class="sc-kv"><span class="k">材料库根目录</span><span class="v" style="{MONO}font-size:.78rem;font-weight:500;">{esc(str(lib.root))}</span></div>
    <div class="sc-kv"><span class="k">SQLite 索引</span><span class="v" style="{MONO}font-size:.78rem;font-weight:500;">{esc(lib.db_path.name)} / {esc(human_size(db_bytes))}</span></div>
    <div class="sc-kv"><span class="k">全量总台账</span><span class="v">{ledger_text}</span></div>
    <div class="sc-kv"><span class="k">最近审计</span><span class="v">{esc(latest_time)}{(' / ' + esc(latest_title_short)) if latest_title_short else ''}</span></div>
  </div>
  <div style="border-top:1px solid var(--sc-line-soft);margin:9px 0 4px 0;padding-top:7px;">
    <div class="sc-card-sub" style="margin-bottom:4px;">最近 6 条操作记录</div>
    {audit_html}
  </div>
</div>""",
            unsafe_allow_html=True,
        )

    with right:
        sched = runtime.get("scheduler") if isinstance(runtime.get("scheduler"), dict) else {}
        inbox = runtime.get("inbox") if isinstance(runtime.get("inbox"), dict) else {}
        wecom = runtime.get("wecom") if isinstance(runtime.get("wecom"), dict) else {}

        if disabled_by_env:
            sched_pill = pill("环境变量已关闭", "slate")
        elif sched.get("running"):
            sched_pill = pill("运行中", "teal", dot=True)
        elif sched.get("enabled") and sched.get("valid"):
            sched_pill = pill("待启动 / 未运行", "amber")
        else:
            sched_pill = pill("未运行", "slate")
        sched_meta: list[str] = [_hb_html(sched.get("heartbeat"), stale_after)]
        if sched.get("error"):
            sched_meta.append(f'<span style="color:var(--sc-red);">配置错误：{esc(str(sched.get("error")))}</span>')
        if sched.get("enabled"):
            next_run = _fmt_dt(sched.get("next_run"))
            scope_text = "全量" if str(sched.get("scope") or "") == "full" else "增量"
            sched_meta.append(
                f"定时 <code>{esc(str(sched.get('cron') or '—'))}</code> / {esc(scope_text)} / 下次触发 {esc(next_run)}"
            )
        else:
            sched_meta.append("未开启定时（可在「历史盘漏斗」页设置 Cron 并启用）")

        if not inbox.get("enabled"):
            inbox_pill = pill("已停用", "slate")
        elif disabled_by_env:
            inbox_pill = pill("环境变量已关闭", "slate")
        elif inbox.get("running"):
            inbox_pill = pill("运行中", "teal", dot=True)
        else:
            inbox_pill = pill("未运行", "amber")
        inbox_meta = [
            _hb_html(inbox.get("heartbeat"), stale_after),
            f"监听目录：<code>{esc(str(inbox.get('watch_dir') or lib.inbox_dir))}</code>",
        ]
        if not inbox.get("enabled"):
            inbox_meta.append("本地收件箱监听已在设置中关闭（可在「收件箱与微信」页开启）")

        if wecom.get("running"):
            wecom_pill = pill("在线", "teal", dot=True)
        elif wecom.get("configured"):
            wecom_pill = pill("未启动", "amber")
        else:
            wecom_pill = pill("未配置", "slate")
        wecom_meta = [_hb_html(wecom.get("heartbeat"), stale_after)]
        if wecom.get("configured"):
            wecom_meta.append(
                "回调配置已齐全" + (" / 可主动发送通知" if wecom.get("notify_ready") else " / 未配置主动通知凭据")
            )
        else:
            wecom_meta.append("企业微信回调未配置（可选；本地收件箱可零运维替代）")
        wecom_meta.append("独立进程：需另行启动 wecom_server，以心跳判断在线")

        def _block(title: str, tagline: str, status_html: str, metas: list[str]) -> str:
            meta_html = "".join(
                f'<div class="sc-list-meta" style="margin-top:4px;line-height:1.6;">{m}</div>' for m in metas
            )
            return (
                '<div style="padding:9px 0;border-bottom:1px solid var(--sc-line-soft);">'
                '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">'
                f'<div style="font-weight:650;color:var(--sc-ink);font-size:.86rem;">{esc(title)} '
                f'<span style="font-weight:500;color:var(--sc-muted);font-size:.78rem;">{esc(tagline)}</span></div>'
                f"{status_html}</div>{meta_html}</div>"
            )

        blocks = (
            _block("定时调度", "APScheduler", sched_pill, sched_meta)
            + _block("本地收件箱监听", "watchdog", inbox_pill, inbox_meta)
            + _block("企业微信回调", "FastAPI / 独立进程", wecom_pill, wecom_meta)
        )
        if started:
            overall_pill = pill("本进程已启动", "teal", dot=True)
        elif disabled_by_env:
            overall_pill = pill("已由环境变量关闭", "slate")
        else:
            overall_pill = pill("本进程未启动", "slate")
        started_line = ""
        if runtime.get("started_at"):
            started_line = (
                "<div class='sc-list-meta' style='margin-top:4px;'>"
                f"启动于 {esc(format_cn_datetime(str(runtime.get('started_at'))))} / "
                f"状态读取于 {esc(format_cn_datetime(str(runtime.get('time') or '')))}</div>"
            )
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;">
    <div><div class="sc-kicker">后台运行时</div><div class="sc-card-title">调度 / 收件箱 / 企微心跳</div></div>
    {overall_pill}
  </div>
  {started_line}
  <div style="margin-top:4px;">{blocks}</div>
  <div class="sc-card-sub" style="margin-top:8px;">心跳超过 {int(round(stale_after))} 秒未更新视为过期。调度器与收件箱监听为本进程线程；企业微信回调由独立进程运行，仅以心跳判断在线。</div>
</div>""",
            unsafe_allow_html=True,
        )
        if not started and not disabled_by_env:
            st.caption("后台运行时尚未在本进程启动；如刚重启服务，请稍候刷新。手动上传、复核、归档与重建总台账不受影响。")

    # ---- 维护操作 ----
    section_title("维护操作", "重建总台账、刷新诊断状态，或在资源管理器中打开关键目录（只影响本机材料库）")
    m1, m2, m3 = st.columns([1.25, 0.95, 1.1], gap="small")
    with m1:
        rebuild_clicked = st.button(
            "重建全量总台账",
            key="system_rebuild_btn",
            type="primary",
            use_container_width=True,
            help="按当前 SQLite 索引重新生成《全量业绩总台账(自动同步).xlsx》；若 Excel 正打开该文件，请先关闭。",
        )
    with m2:
        refresh_clicked = st.button(
            "刷新状态",
            key="system_refresh_btn",
            use_container_width=True,
            help="重新读取配置、数据库与运行时心跳，不重启后台服务。",
        )
    with m3:
        open_lib_clicked = st.button("打开材料库目录", key="system_open_lib_btn", use_container_width=True)
    m4, m5, m6 = st.columns([1.25, 0.95, 1.1], gap="small")
    with m4:
        open_logs_clicked = st.button("打开日志目录", key="system_open_logs_btn", use_container_width=True)
    with m5:
        open_exports_clicked = st.button("打开导出目录", key="system_open_exports_btn", use_container_width=True)
    with m6:
        open_recycle_clicked = st.button("打开回收站", key="system_open_recycle_btn", use_container_width=True)

    if rebuild_clicked:
        try:
            with st.spinner("正在重建全量业绩总台账…"):
                ledger_path = rebuild_ledger(lib)
        except Exception as exc:  # noqa: BLE001
            detail = str(exc) or type(exc).__name__
            if "Excel" not in detail and "占用" not in detail:
                detail += " 请确认材料库目录可写；若总台账正被 Excel 打开，请先关闭后重试。"
            _set_flash("error", "重建全量总台账失败", detail)
            st.rerun()
        else:
            log_event(lib, "maintenance", "手动重建全量总台账", f"已重建 {ledger_path.name}")
            _set_flash(
                "success",
                "已重建全量总台账",
                f"已按当前材料索引重建《{ledger_path.name}》。请稍候让百度网盘完成同步；如曾打开 Excel，请重新打开以查看最新内容。",
            )
            st.rerun()
    if refresh_clicked:
        st.rerun()
    if open_lib_clicked:
        _open_path(lib.root)
    if open_logs_clicked:
        _open_path(lib.logs_dir)
    if open_exports_clicked:
        _open_path(lib.exports_dir)
    if open_recycle_clicked:
        _open_path(lib.recycle_bin_dir)

    # ---- 依赖组件 ----
    deps = _dependency_statuses()
    ok_count = sum(1 for d in deps if d.get("available"))
    missing_required = [d["name"] for d in deps if d.get("required") and not d.get("available")]
    half = (len(deps) + 1) // 2
    groups = [deps[:half], deps[half:]]

    def _dep_row(d: dict[str, Any]) -> str:
        if d.get("available"):
            label, tone = "可用", "teal"
        elif d.get("required"):
            label, tone = "缺失", "red"
        else:
            label, tone = "未安装（可选）", "amber"
        version_text = (
            f' <span style="font-weight:500;color:var(--sc-muted);font-size:.78rem;">v{esc(d.get("version"))}</span>'
            if d.get("version")
            else ""
        )
        extra = f' / {esc(d["extra"])}' if d.get("extra") else ""
        return (
            '<div class="sc-list-row" style="padding:8px 0;">'
            f'<span class="sc-cat-tag" style="width:34px;height:34px;flex:0 0 34px;font-size:.78rem;">{esc(d.get("tag", "·"))}</span>'
            f'<div class="sc-list-main"><div class="sc-list-title" style="font-size:.82rem;">{esc(d.get("name", ""))}{version_text}</div>'
            f'<div class="sc-list-meta">{esc(d.get("purpose", ""))}{extra}</div></div>'
            f'<div class="sc-list-side">{pill(label, tone, dot=bool(d.get("available")))}</div></div>'
        )

    groups_html = "".join('<div>' + "".join(_dep_row(d) for d in group) + "</div>" for group in groups)
    st.markdown(
        f"""<div class="sc-card" style="padding:15px 17px;margin-top:14px;">
  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:8px 12px;">
    <div><div class="sc-kicker">依赖组件</div><div class="sc-card-title">只检测是否安装，不执行网络请求</div></div>
    {pill(f"{ok_count}/{len(deps)} 可用", "teal" if ok_count == len(deps) else "amber")}
  </div>
  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:0 26px;margin-top:6px;">{groups_html}</div>
  <div class="sc-card-sub" style="margin-top:6px;">缺失的可选依赖只影响对应增强功能（如 OCR / 收件箱监听 / 定时扫描 / 企微回调），不会阻断本地规则模式与已有材料浏览。缺少必需依赖时，请重新安装项目 requirements。</div>
</div>""",
        unsafe_allow_html=True,
    )
    if missing_required:
        callout(
            "缺少必需依赖",
            "、".join(esc(n) for n in missing_required) + " 未安装，对应功能可能不可用；请先在项目虚拟环境中安装 requirements。",
            tone="warning",
            icon="!",
        )


# --------------------------------------------------------------------------- #
# 3) 备份与安全
# --------------------------------------------------------------------------- #
def _render_security_tab(lib, ai: Any) -> None:
    section_title("备份与安全", "本地优先：数据默认只留在本机；密钥与材料库分离，备份由您掌控")
    presets = dict(getattr(settings_service, "PROVIDER_PRESETS", {}) or {})
    try:
        secrets_in_library = bool(is_subpath(lib.secrets_path, lib.root))
    except Exception:  # noqa: BLE001
        secrets_in_library = False
    default_pills = "".join(pill(n, "amber") for n in DEFAULT_EXCLUDED_NAMES) or '<span class="sc-card-sub">（未预置）</span>'
    env_lines = "<br/>".join(
        f'<span class="sc-dot" aria-hidden="true">■</span>{esc(str(v.get("label") or k))} → <code>{esc(str(v.get("env_key") or "—"))}</code>'
        for k, v in presets.items()
    ) or "—"

    left, right = st.columns([1.05, 0.95], gap="large")
    with left:
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">本地优先</div>
  <div class="sc-card-title">材料与索引都在本机</div>
  <div class="sc-card-text" style="margin-top:8px;">
    原始文件、SQLite 索引、评审规则、总台账、导出包与日志均保存在材料库根目录；不依赖云端即可完成上传、本地规则 + OCR 识别、人工复核、归档、体检与导出。
  </div>
  <div style="margin-top:8px;">
    <div class="sc-kv"><span class="k">材料库根目录</span><span class="v" style="{MONO}font-size:.78rem;font-weight:500;">{esc(str(lib.root))}</span></div>
    <div class="sc-kv"><span class="k">SQLite 索引</span><span class="v" style="{MONO}font-size:.78rem;font-weight:500;">{esc(str(lib.db_path))}</span></div>
    <div class="sc-kv"><span class="k">总台账</span><span class="v" style="{MONO}font-size:.78rem;font-weight:500;">{esc(str(lib.ledger_path))}</span></div>
  </div>
  <div class="sc-card-sub" style="margin-top:8px;">材料库整目录可打包迁移 / 备份；请勿手工移动或改名 01–12 底库内的归档文件（数据库按相对路径引用）。</div>
</div>""",
            unsafe_allow_html=True,
        )
        st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">默认排除名单</div>
  <div class="sc-card-title">先排除他人，再谈自动归属</div>
  <div class="sc-card-text" style="margin-top:8px;">
    首次初始化时，默认画像会预置工作区 3 份公示表中的姓名作为排除名单。名单中的姓名会被强隔离：相关材料不会自动归入本人底库，也不会被自动归档。
  </div>
  <div style="display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 4px 0;">{default_pills}</div>
  <div class="sc-card-sub">排除名单保存在每个画像里（不是规则 YAML）；可在「画像与规则」中按需增删。若您本人姓名恰与示例重名，请务必调整。不同画像可以有不同的排除名单。</div>
</div>""",
            unsafe_allow_html=True,
        )

    with right:
        secret_pill = (
            pill("位于材料库内 / 会被网盘同步", "red", dot=True)
            if secrets_in_library
            else pill("材料库外 / 不随材料库同步", "teal", dot=True)
        )
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:8px 12px;">
    <div><div class="sc-kicker">API Key 存储</div><div class="sc-card-title">密钥与材料库分离</div></div>
    {secret_pill}
  </div>
  <div style="margin-top:8px;">
    <div class="sc-kv"><span class="k">密钥文件</span><span class="v" style="{MONO}font-size:.78rem;font-weight:500;">{esc(str(lib.secrets_path))}</span></div>
    <div class="sc-kv"><span class="k">配置目录</span><span class="v" style="{MONO}font-size:.78rem;font-weight:500;">{esc(str(lib.config_dir))}</span></div>
    <div class="sc-kv"><span class="k">当前状态</span><span class="v">{esc(_saved_key_label(ai) if ai is not None else '配置读取失败')}</span></div>
  </div>
  <div class="sc-card-text" style="margin-top:8px;">
    API Key 默认保存在材料库之外的 <code>config/secrets.yaml</code>，不会随百度网盘同步；也可用环境变量提供（优先级更高）：
  </div>
  <div class="sc-card-sub" style="margin-top:4px;line-height:1.9;">{env_lines}</div>
  <div class="sc-card-sub" style="margin-top:6px;">请勿把 secrets.yaml 复制进材料库、提交到版本库或发给他人。清除路径：「AI 配置 → 清除当前服务商已保存的 API Key」（需二次确认）。</div>
</div>""",
            unsafe_allow_html=True,
        )
        if secrets_in_library:
            callout(
                "检测到密钥文件位于材料库内",
                f"当前密钥文件 <code>{esc(str(lib.secrets_path))}</code> 在材料库目录中，会被百度网盘一并同步。"
                "请将配置目录移出材料库（设置环境变量 <code>MATERIAL_HUB_CONFIG_DIR</code> 后重启），再到「AI 配置」重新保存 API Key。",
                tone="error",
                icon="!",
            )
        st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
        st.markdown(
            """<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">备份与迁移</div>
  <div class="sc-card-title">三件值得定期做的事</div>
  <div class="sc-list" style="margin-top:6px;">
    <div class="sc-list-row"><span class="sc-cat-tag">01</span><div class="sc-list-main"><div class="sc-list-title">用百度网盘同步空间 / 自动备份绑定材料库根目录</div><div class="sc-list-meta">整目录同步即可覆盖 12 类底库、SQLite 索引、总台账、规则与导出包；也可用移动硬盘定期整目录复制。</div></div></div>
    <div class="sc-list-row"><span class="sc-cat-tag">02</span><div class="sc-list-main"><div class="sc-list-title">关闭 Excel 后再重建总台账</div><div class="sc-list-meta">Excel 打开《全量业绩总台账(自动同步).xlsx》时会锁定文件，导致自动 / 手动重建失败；关闭后在「系统诊断」重建即可。</div></div></div>
    <div class="sc-list-row"><span class="sc-cat-tag">03</span><div class="sc-list-main"><div class="sc-list-title">换机 / 迁移：复制整个材料库目录</div><div class="sc-list-meta">复制材料库后，修改 config/app.yaml 的 library_root 或设置环境变量 MATERIAL_HUB_HOME 指向新路径；config/ 目录另行备份（含密钥，注意保密）。</div></div></div>
  </div>
</div>""",
            unsafe_allow_html=True,
        )

    st.markdown("<div style='height:2px'></div>", unsafe_allow_html=True)
    callout(
        "AI 是唯一可能离开本机的材料内容出口",
        "只有在大模型增强启用且调用成功时，待识别材料的正文文本或首页图像会发送至您配置的模型服务商。"
        "API Key、材料原件、索引与总台账不会随模型调用上传。建议敏感材料保持本地规则模式；"
        "百度网盘同步属于您自行开启的备份行为。",
        tone="info",
        icon="i",
    )
    callout(
        "示例规则不是官方政策",
        "系统内置的讲师 / 副教授规则模板仅用于演示「达标差距体检」功能，其中的年限、篇数、学时、项目数为演示参数。"
        "正式申报前请依据学校当年正式评审文件维护自己的规则；体检结果只表示已归档材料相对规则文本的差距，不构成评审结论。",
        tone="warning",
        icon="!",
    )


# --------------------------------------------------------------------------- #
# 4) 关于
# --------------------------------------------------------------------------- #
def _render_about_tab(lib) -> None:
    section_title("关于师材", "一套原件，两个申报视图，所有判断由你确认。")
    ai_about, _ai_about_err = _load_ai(lib)
    if ai_about is not None and ai_about.enabled and ai_about.configured:
        model_state = "已启用（可随时关闭）"
    elif ai_about is not None and ai_about.enabled:
        model_state = "已启用 / 配置待补全（当前回退本地规则）"
    else:
        model_state = "默认关闭 / 本地规则 + 本地 OCR"
    st.markdown(
        f"""<div class="sc-card sc-card--teal" style="padding:1.5rem 1.7rem; margin-top:2px;">
  <div class="sc-kicker">关于</div>
  <div style="font-family:var(--sc-display);font-size:2rem;font-weight:700;letter-spacing:.03em;line-height:1.4;color:#fff;margin-bottom:8px;">{esc(__app_name__)}</div>
  <div class="sc-card-text" style="max-width:780px;color:rgba(255,255,255,.86);">
    面向高校教师的本地材料底库：一份原件同时服务「年度业绩」与「职称评聘」。覆盖上传、收件箱、企业微信与历史盘漏斗采集，AI 只给建议，人工确认后才归档。
  </div>
  <div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:12px;">
    {pill('版本 v' + str(__version__), 'slate')}
    <span class="sc-pill slate">本地优先</span>
    <span class="sc-pill slate">人工确认</span>
    <span class="sc-pill slate">原件只读不变</span>
  </div>
</div>""",
        unsafe_allow_html=True,
    )

    c1, c2 = st.columns([1.12, 1], gap="large")
    with c1:
        steps = [
            ("01", "完善画像与规则", "在「画像与规则」填写本人真实姓名、别名、排除名单、现任 / 拟申报职称与聘任日期；按学校正式文件维护评审规则（示例模板不是官方政策）。"),
            ("02", "放入材料", "通过「智能归档」上传，或投递到本地收件箱 / 企业微信 / 历史盘漏斗；系统先做 MD5 去重、本地解析、OCR 与可选的大模型识别。"),
            ("03", "人工复核后归档", "在「人工复核」核对归属、分类、日期与字段，确认后原件进入 12 类底库并同步全量总台账；明确属于他人的材料隔离或丢弃。"),
            ("04", "查看、体检与导出", "「年度业绩」按区间切片并封存防重；「职称评聘」按规则做达标差距体检；一键导出申报包（xlsx / docx / 佐证副本 / zip），并按需重建总台账。"),
        ]
        rows = "".join(
            f'<div class="sc-list-row"><span class="sc-cat-tag">{esc(num)}</span>'
            f'<div class="sc-list-main"><div class="sc-list-title">{esc(title)}</div>'
            f'<div class="sc-list-meta" style="display:block;line-height:1.7;">{esc(desc)}</div></div></div>'
            for num, title, desc in steps
        )
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">使用要点</div>
  <div class="sc-card-title">从一份材料到一份申报包</div>
  <div class="sc-list" style="margin-top:6px;">{rows}</div>
</div>""",
            unsafe_allow_html=True,
        )

    with c2:
        py_version = sys.version.split()[0]
        try:
            st_version = st.__version__
        except Exception:  # noqa: BLE001
            st_version = "—"
        st.markdown(
            f"""<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">版本与环境</div>
  <div class="sc-card-title">师材 v{esc(__version__)}</div>
  <div style="margin-top:8px;">
    <div class="sc-kv"><span class="k">应用</span><span class="v">{esc(__app_name__)}</span></div>
    <div class="sc-kv"><span class="k">数据存储</span><span class="v">本地 SQLite + 材料库文件夹</span></div>
    <div class="sc-kv"><span class="k">运行环境</span><span class="v">Python {esc(py_version)} / Streamlit {esc(str(st_version))}</span></div>
    <div class="sc-kv"><span class="k">规则引擎</span><span class="v">YAML 可配置 / schema_version 1</span></div>
    <div class="sc-kv"><span class="k">模型调用</span><span class="v">{esc(model_state)}</span></div>
    <div class="sc-kv"><span class="k">材料库根目录</span><span class="v" style="{MONO}font-size:.78rem;font-weight:500;">{esc(str(lib.root))}</span></div>
  </div>
  <div class="sc-card-sub" style="margin-top:8px;">设计原则：本地优先、人工确认、原件只读不变。历史盘漏斗只复制、不移动原件；所有规则与示例均可自行替换。</div>
</div>""",
            unsafe_allow_html=True,
        )
        st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
        st.markdown(
            """<div class="sc-card" style="padding:15px 17px;">
  <div class="sc-kicker">边界与免责声明</div>
  <div class="sc-card-title">工具负责整理，判断仍在你</div>
  <div class="sc-list" style="margin-top:6px;">
    <div class="sc-list-row"><span class="sc-cat-tag">!</span><div class="sc-list-main"><div class="sc-list-title">示例规则不是官方政策</div><div class="sc-list-meta" style="display:block;line-height:1.7;">内置讲师 / 副教授规则仅用于演示规则引擎，数值为演示参数；正式申报请以学校当年正式文件为准并替换规则。体检结果不构成评审结论，也不替代学校人事部门的正式审核。</div></div></div>
    <div class="sc-list-row"><span class="sc-cat-tag">!</span><div class="sc-list-main"><div class="sc-list-title">AI 与 OCR 只提供建议</div><div class="sc-list-meta" style="display:block;line-height:1.7;">识别结果可能有误或遗漏，归档前请在「人工复核」核对归属、类别、日期与字段；AI 输出不直接入库。</div></div></div>
    <div class="sc-list-row"><span class="sc-cat-tag">!</span><div class="sc-list-main"><div class="sc-list-title">数据与备份由您掌控</div><div class="sc-list-meta" style="display:block;line-height:1.7;">材料原件与索引保存在本机；备份、迁移与百度网盘同步请按「备份与安全」建议自行管理，敏感材料请保持本地规则模式。</div></div></div>
  </div>
</div>""",
            unsafe_allow_html=True,
        )

    st.caption(f"师材 v{__version__} / 本地文件 / 本地索引 / 随时可迁移")
