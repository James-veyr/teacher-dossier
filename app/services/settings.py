"""本地配置、服务凭据与 AI 配置。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import yaml

from app.config import Library
from app.constants import (
    DEFAULT_FUNNEL_KEYWORDS,
    DEFAULT_SKIP_DIRS,
    DEFAULT_STRONG_KEYWORDS,
    SCENARIOS,
    SUPPORTED_EXTENSIONS,
    TIMEZONE_NAME,
)
from app.db import connect, session
from app.errors import ValidationError
from app.utils import deep_merge, iso_date, json_dumps, json_loads, lines_from_textarea, now_iso


PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "dashscope": {
        "label": "通义千问 · 阿里云百炼",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "text_model": "qwen-plus",
        "vision_model": "qwen-vl-max",
        "env_key": "DASHSCOPE_API_KEY",
    },
    "zhipu": {
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "text_model": "glm-4-flash",
        "vision_model": "glm-4v-flash",
        "env_key": "ZHIPUAI_API_KEY",
    },
    "deepseek": {
        "label": "DeepSeek（文本模型）",
        "base_url": "https://api.deepseek.com/v1",
        "text_model": "deepseek-chat",
        "vision_model": "",
        "env_key": "DEEPSEEK_API_KEY",
    },
    "custom": {
        "label": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "text_model": "",
        "vision_model": "",
        "env_key": "MATERIAL_HUB_AI_KEY",
    },
}

DEFAULT_AI_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "provider": "dashscope",
    "base_url": "",
    "text_model": "",
    # None 表示“跟随服务商预置”；显式保存空字符串表示用户选择仅文本模式。
    "vision_model": None,
    "timeout_seconds": 90,
    "max_retries": 1,
}

DEFAULT_FUNNEL_SETTINGS: dict[str, Any] = {
    "whitelist": [],
    "blacklist": [],
    "extensions": [ext for ext in SUPPORTED_EXTENSIONS],
    "min_size_kb": 30,
    "max_size_mb": 100,
    "modified_after": None,
    "modified_before": None,
    "skip_dirs": list(DEFAULT_SKIP_DIRS),
    "keywords": list(DEFAULT_FUNNEL_KEYWORDS),
    "strong_keywords": list(DEFAULT_STRONG_KEYWORDS),
    "schedule_enabled": False,
    "schedule_cron": "0 22 * * 0",
    "schedule_scope": "incremental",
    "scan_scenarios": ["年度业绩", "职称评聘"],
    "max_ai_candidates": 60,
    "copy_other_to_quarantine": False,
}

DEFAULT_WATCHER_SETTINGS: dict[str, Any] = {"enabled": True}

DEFAULT_WECOM_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "corp_id": "",
    "agent_id": "",
    "callback_url": "http://127.0.0.1:8787/api/wecom/callback",
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "ai": DEFAULT_AI_SETTINGS,
    "funnel": DEFAULT_FUNNEL_SETTINGS,
    "watcher": DEFAULT_WATCHER_SETTINGS,
    "wecom": DEFAULT_WECOM_SETTINGS,
}


@dataclass
class AISettings:
    enabled: bool
    provider: str
    base_url: str
    text_model: str
    vision_model: str
    timeout_seconds: int
    max_retries: int
    api_key: str = ""
    api_key_source: str = "none"

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.api_key and self.base_url and self.text_model)


def load_secrets(lib: Library) -> dict[str, Any]:
    path = lib.secrets_path
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def save_secrets(lib: Library, data: dict[str, Any]) -> None:
    lib.config_dir.mkdir(parents=True, exist_ok=True)
    path = lib.secrets_path
    payload = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    path.write_text("# 本地凭据文件，请勿提交到版本库或随材料库一起同步到网盘。\n" + payload, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def set_secret(lib: Library, section: str, key: str, value: str | None) -> None:
    if value is None or value == "":
        return
    secrets = load_secrets(lib)
    sec = secrets.setdefault(section, {})
    if not isinstance(sec, dict):
        sec = {}
        secrets[section] = sec
    sec[key] = value
    save_secrets(lib, secrets)


def get_setting(lib: Library, key: str, default: Any = None) -> Any:
    with session(lib) as con:
        row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    value = json_loads(row["value"], default)
    return value


def set_setting(lib: Library, key: str, value: Any) -> None:
    with session(lib) as con:
        con.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, json_dumps(value), now_iso()),
        )


def get_all_settings(lib: Library) -> dict[str, Any]:
    with session(lib) as con:
        rows = con.execute("SELECT key, value FROM settings").fetchall()
    data = {r["key"]: json_loads(r["value"], {}) for r in rows}
    return deep_merge(DEFAULT_SETTINGS, data)


def seed_default_settings(lib: Library) -> None:
    existing = get_all_settings(lib)
    for key, default in DEFAULT_SETTINGS.items():
        if key not in existing:
            set_setting(lib, key, default)
        else:
            merged = deep_merge(default, existing[key]) if isinstance(existing[key], dict) else existing[key]
            if merged != existing[key]:
                set_setting(lib, key, merged)


def _resolve_ai_key(lib: Library, provider: str) -> tuple[str, str]:
    preset = PROVIDER_PRESETS.get(provider, {})
    env_name = preset.get("env_key", "MATERIAL_HUB_AI_KEY")
    env_val = os.environ.get(env_name, "").strip()
    if env_val:
        return env_val, f"环境变量 {env_name}"
    secrets = load_secrets(lib)
    keys = secrets.get("ai_keys") or {}
    if isinstance(keys, dict) and keys.get(provider):
        return str(keys[provider]), "本地加密凭据文件"
    return "", "none"


def get_ai_settings(lib: Library) -> AISettings:
    raw = get_setting(lib, "ai", {})
    raw = deep_merge(DEFAULT_AI_SETTINGS, raw if isinstance(raw, dict) else {})
    provider = str(raw.get("provider") or "dashscope")
    preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["custom"])
    api_key, source = _resolve_ai_key(lib, provider)
    return AISettings(
        enabled=bool(raw.get("enabled")),
        provider=provider,
        base_url=str(raw.get("base_url") or preset["base_url"]).strip().rstrip("/"),
        text_model=str(raw.get("text_model") or preset["text_model"]).strip(),
        vision_model=str(raw.get("vision_model") if raw.get("vision_model") is not None else preset["vision_model"]).strip(),
        timeout_seconds=max(10, min(300, int(raw.get("timeout_seconds") or 90))),
        max_retries=max(0, min(3, int(raw.get("max_retries") or 0))),
        api_key=api_key,
        api_key_source=source,
    )


def save_ai_settings(lib: Library, data: dict[str, Any], api_key: str | None = None) -> AISettings:
    provider = str(data.get("provider") or "dashscope")
    if provider not in PROVIDER_PRESETS:
        raise ValidationError("未知的模型服务商")
    base_url = str(data.get("base_url") or "").strip().rstrip("/")
    text_model = str(data.get("text_model") or "").strip()
    vision_model = str(data.get("vision_model") or "").strip()
    enabled = bool(data.get("enabled"))
    if enabled:
        if not base_url.startswith(("http://", "https://")):
            raise ValidationError("启用大模型前，请填写以 http:// 或 https:// 开头的 API Base URL")
        if not text_model:
            raise ValidationError("启用大模型前，请填写文本模型名称")
    try:
        timeout_seconds = max(10, min(300, int(data.get("timeout_seconds") or 90)))
        max_retries = max(0, min(3, int(data.get("max_retries") or 0)))
    except (TypeError, ValueError) as exc:
        raise ValidationError("超时时间或重试次数格式不正确") from exc
    payload = {
        "enabled": enabled,
        "provider": provider,
        "base_url": base_url,
        "text_model": text_model,
        "vision_model": vision_model,
        "timeout_seconds": timeout_seconds,
        "max_retries": max_retries,
    }
    set_setting(lib, "ai", payload)
    if api_key is not None and api_key.strip():
        secrets = load_secrets(lib)
        keys = secrets.get("ai_keys")
        if not isinstance(keys, dict):
            keys = {}
        keys[provider] = api_key.strip()
        secrets["ai_keys"] = keys
        save_secrets(lib, secrets)
    return get_ai_settings(lib)


def clear_ai_key(lib: Library, provider: str) -> None:
    secrets = load_secrets(lib)
    keys = secrets.get("ai_keys")
    if isinstance(keys, dict) and provider in keys:
        del keys[provider]
        secrets["ai_keys"] = keys
        save_secrets(lib, secrets)


def _normalize_path_list(value: Any) -> list[str]:
    if isinstance(value, str):
        items = lines_from_textarea(value)
    elif isinstance(value, (list, tuple, set)):
        items = []
        for item in value:
            items.extend(lines_from_textarea(str(item)))
    else:
        items = []
    return list(dict.fromkeys(item.strip() for item in items if item.strip()))


def _normalize_keyword_list(value: Any) -> list[str]:
    if isinstance(value, str):
        items = lines_from_textarea(value)
    elif isinstance(value, (list, tuple, set)):
        items = []
        for item in value:
            items.extend(lines_from_textarea(str(item)))
    else:
        items = []
    return list(dict.fromkeys(item.strip() for item in items if item.strip()))


def get_funnel_settings(lib: Library) -> dict[str, Any]:
    raw = get_setting(lib, "funnel", {})
    data = deep_merge(DEFAULT_FUNNEL_SETTINGS, raw if isinstance(raw, dict) else {})
    data["whitelist"] = _normalize_path_list(data.get("whitelist"))
    data["blacklist"] = _normalize_path_list(data.get("blacklist"))
    data["keywords"] = _normalize_keyword_list(data.get("keywords")) or list(DEFAULT_FUNNEL_KEYWORDS)
    data["strong_keywords"] = _normalize_keyword_list(data.get("strong_keywords")) or list(DEFAULT_STRONG_KEYWORDS)
    data["skip_dirs"] = _normalize_keyword_list(data.get("skip_dirs")) or list(DEFAULT_SKIP_DIRS)
    return data


def save_funnel_settings(lib: Library, data: dict[str, Any]) -> dict[str, Any]:
    merged = deep_merge(DEFAULT_FUNNEL_SETTINGS, data if isinstance(data, dict) else {})
    whitelist = _normalize_path_list(merged.get("whitelist"))
    blacklist = _normalize_path_list(merged.get("blacklist"))
    merged["whitelist"] = whitelist
    merged["blacklist"] = blacklist
    merged["keywords"] = _normalize_keyword_list(merged.get("keywords")) or list(DEFAULT_FUNNEL_KEYWORDS)
    merged["strong_keywords"] = _normalize_keyword_list(merged.get("strong_keywords")) or list(DEFAULT_STRONG_KEYWORDS)
    merged["skip_dirs"] = _normalize_keyword_list(merged.get("skip_dirs")) or list(DEFAULT_SKIP_DIRS)

    exts = merged.get("extensions") or list(SUPPORTED_EXTENSIONS)
    if isinstance(exts, str):
        exts = [x.strip() for x in exts.replace("，", ",").split(",") if x.strip()]
    normalized_exts: list[str] = []
    for ext in exts:
        val = str(ext).strip().lower()
        if not val:
            continue
        if not val.startswith("."):
            val = "." + val
        if val in SUPPORTED_EXTENSIONS and val not in normalized_exts:
            normalized_exts.append(val)
    if not normalized_exts:
        raise ValidationError("至少保留一种可解析的文件格式（PDF/图片/DOCX/XLSX/TXT）")
    merged["extensions"] = normalized_exts

    try:
        min_kb = max(0, int(merged.get("min_size_kb", 30)))
        max_mb = max(1, int(merged.get("max_size_mb", 100)))
    except (TypeError, ValueError) as exc:
        raise ValidationError("文件大小限制必须为整数") from exc
    if min_kb > max_mb * 1024:
        raise ValidationError("最小文件大小不能大于最大文件大小")
    merged["min_size_kb"] = min_kb
    merged["max_size_mb"] = max_mb

    for date_key in ("modified_after", "modified_before"):
        val = merged.get(date_key)
        if val:
            normalized = iso_date(val)
            if not normalized:
                raise ValidationError("时间范围格式应为 YYYY-MM-DD")
            merged[date_key] = normalized
        else:
            merged[date_key] = None

    scenarios = merged.get("scan_scenarios") or ["年度业绩", "职称评聘"]
    normalized_scenarios = [s for s in SCENARIOS if s in scenarios]
    if not normalized_scenarios:
        normalized_scenarios = ["年度业绩", "职称评聘"]
    merged["scan_scenarios"] = normalized_scenarios
    merged["schedule_enabled"] = bool(merged.get("schedule_enabled"))
    merged["schedule_scope"] = "full" if merged.get("schedule_scope") == "full" else "incremental"
    merged["schedule_cron"] = str(merged.get("schedule_cron") or "0 22 * * 0").strip()
    merged["max_ai_candidates"] = max(0, min(500, int(merged.get("max_ai_candidates") or 60)))
    merged["copy_other_to_quarantine"] = bool(merged.get("copy_other_to_quarantine"))
    set_setting(lib, "funnel", merged)
    return merged


def get_watcher_settings(lib: Library) -> dict[str, Any]:
    raw = get_setting(lib, "watcher", {})
    return deep_merge(DEFAULT_WATCHER_SETTINGS, raw if isinstance(raw, dict) else {})


def set_watcher_enabled(lib: Library, enabled: bool) -> None:
    set_setting(lib, "watcher", {"enabled": bool(enabled)})


def get_wecom_config(lib: Library) -> dict[str, Any]:
    raw = get_setting(lib, "wecom", {})
    data = deep_merge(DEFAULT_WECOM_SETTINGS, raw if isinstance(raw, dict) else {})
    secrets = load_secrets(lib)
    sec = secrets.get("wecom") if isinstance(secrets.get("wecom"), dict) else {}
    data["token"] = os.environ.get("WECOM_TOKEN", str(sec.get("token") or ""))
    data["encoding_aes_key"] = os.environ.get("WECOM_AES_KEY", str(sec.get("encoding_aes_key") or ""))
    data["corp_secret"] = os.environ.get("WECOM_CORP_SECRET", str(sec.get("corp_secret") or ""))
    data["enabled"] = bool(data.get("enabled"))
    return data


def save_wecom_config(
    lib: Library,
    data: dict[str, Any],
    *,
    token: str | None = None,
    encoding_aes_key: str | None = None,
    corp_secret: str | None = None,
) -> dict[str, Any]:
    payload = deep_merge(DEFAULT_WECOM_SETTINGS, data if isinstance(data, dict) else {})
    clean = {
        "enabled": bool(payload.get("enabled")),
        "corp_id": str(payload.get("corp_id") or "").strip(),
        "agent_id": str(payload.get("agent_id") or "").strip(),
        "callback_url": str(payload.get("callback_url") or "").strip(),
    }
    set_setting(lib, "wecom", clean)
    secrets = load_secrets(lib)
    sec = secrets.get("wecom")
    if not isinstance(sec, dict):
        sec = {}
    for key, value in (
        ("token", token),
        ("encoding_aes_key", encoding_aes_key),
        ("corp_secret", corp_secret),
    ):
        if value is not None and value.strip():
            sec[key] = value.strip()
    secrets["wecom"] = sec
    save_secrets(lib, secrets)
    return get_wecom_config(lib)


def storage_settings() -> dict[str, str]:
    return {"timezone": TIMEZONE_NAME}
