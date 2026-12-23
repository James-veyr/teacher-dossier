"""材料库初始化与首次运行种子。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from app.config import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_LIBRARY_ROOT,
    DEFAULT_RULES_DIR,
    Library,
    ensure_app_config_file,
    resolve_library_root,
)
from app.constants import CATEGORIES, SCENARIOS
from app.db import init_db, session
from app.services.events import log_event
from app.services.ledger import rebuild_ledger
from app.services.profiles import list_profiles
from app.services.settings import seed_default_settings
from app.utils import json_dumps, now_iso

# 来自方案中的明确排除示例，同时覆盖工作区内三位同事的公示表。
# 用户可在「画像与规则」页面增删。
DEFAULT_EXCLUDED_NAMES = ["沈知远", "顾清和", "陆嘉禾"]


def standard_directories(lib: Library) -> list[Path]:
    dirs = [
        lib.inbox_dir,
        lib.exports_dir,
        lib.quarantine_dir,
        lib.staging_dir,
        lib.cache_dir,
        lib.previews_dir,
        lib.rules_dir,
        lib.logs_dir,
        lib.recycle_bin_dir,
    ]
    dirs.extend(lib.category_dir(c.code) for c in CATEGORIES)
    return dirs


def _seed_profile(lib: Library) -> None:
    if list_profiles(lib):
        return
    now = now_iso()
    with session(lib) as con:
        con.execute(
            "INSERT INTO profiles(label, name, aliases, department, school, exclude_names, current_title, "
            "target_title, appointment_date, is_active, created_at, updated_at) "
            "VALUES (?, '', '[]', '', '', ?, '', '', NULL, 1, ?, ?)",
            ("我的材料库", json_dumps(DEFAULT_EXCLUDED_NAMES), now, now),
        )
    log_event(lib, "init", "已初始化材料库", f"材料库路径：{lib.root}")


def _seed_rules(lib: Library) -> list[str]:
    copied: list[str] = []
    lib.rules_dir.mkdir(parents=True, exist_ok=True)
    if not DEFAULT_RULES_DIR.exists():
        return copied
    for src in sorted(DEFAULT_RULES_DIR.iterdir()):
        if not src.is_file() or src.suffix.lower() not in (".yaml", ".yml", ".md"):
            continue
        dst = lib.rules_dir / src.name
        if not dst.exists():
            shutil.copy2(src, dst)
            copied.append(src.name)
    return copied


def ensure_library(lib: Library | None = None, *, rebuild_if_missing: bool = True) -> Library:
    """幂等初始化目录、数据库、默认画像、规则与总台账。"""
    lib = lib or Library(resolve_library_root())
    try:
        lib.root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"无法创建材料库目录 {lib.root}：{exc}") from exc
    for d in standard_directories(lib):
        d.mkdir(parents=True, exist_ok=True)
    init_db(lib)
    seed_default_settings(lib)
    _seed_profile(lib)
    _seed_rules(lib)
    if rebuild_if_missing:
        try:
            if not lib.ledger_path.exists():
                rebuild_ledger(lib)
            else:
                with session(lib) as con:
                    if int(con.execute("SELECT COUNT(*) FROM materials").fetchone()[0]) == 0:
                        rebuild_ledger(lib)
        except Exception as exc:  # noqa: BLE001 - 首次打开时台账被 Excel 占用不应阻断启动
            log_event(lib, "warning", "启动时同步总台账失败", str(exc))
    return lib


def initialize_new_library(root: str | Path, *, config_dir: str | Path | None = None) -> Library:
    """显式创建独立材料库（用于测试、演示或迁移）。"""
    lib = Library(root=root, config_dir=config_dir or DEFAULT_CONFIG_DIR)
    ensure_library(lib)
    return lib


def ensure_default_config() -> Path:
    return ensure_app_config_file()


def library_info(lib: Library) -> dict[str, Any]:
    return {
        "root": str(lib.root),
        "default_root": str(DEFAULT_LIBRARY_ROOT),
        "categories": [(c.code, c.dirname) for c in CATEGORIES],
        "scenarios": list(SCENARIOS),
    }
