"""运行配置路径解析。

约定：
* MATERIAL_HUB_HOME 覆盖材料库根目录；
* MATERIAL_HUB_CONFIG_DIR 覆盖非敏感/敏感本地配置目录；
* 默认从 config/app.yaml 读取 library_root，否则使用 D:\\个人业绩与职称材料库。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LIBRARY_ROOT = Path(r"D:\个人业绩与职称材料库")
DEFAULT_CONFIG_DIR = PROJECT_ROOT / "config"
DEFAULT_RULES_DIR = PROJECT_ROOT / "rules_default"


def get_config_dir() -> Path:
    value = os.environ.get("MATERIAL_HUB_CONFIG_DIR", "").strip()
    return Path(value).expanduser().resolve() if value else DEFAULT_CONFIG_DIR


def read_app_config() -> dict[str, Any]:
    path = get_config_dir() / "app.yaml"
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def resolve_library_root() -> Path:
    env_value = os.environ.get("MATERIAL_HUB_HOME", "").strip()
    if env_value:
        return Path(env_value).expanduser().resolve()
    configured = read_app_config().get("library_root")
    if isinstance(configured, str) and configured.strip():
        return Path(configured).expanduser().resolve()
    return DEFAULT_LIBRARY_ROOT


def ensure_app_config_file() -> Path:
    """首次运行时落盘默认配置，不覆盖用户已有配置。"""
    cfg_dir = get_config_dir()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    path = cfg_dir / "app.yaml"
    if not path.exists():
        payload = {
            "app_name": "师材 · 高校教师材料智能管理系统",
            "library_root": str(DEFAULT_LIBRARY_ROOT),
        }
        path.write_text(
            "# 师材本地配置。修改 library_root 后重启应用即可切换材料库。\n"
            + yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
    return path


class Library:
    """材料库句柄：只描述路径，不隐式进行数据库写入。"""

    def __init__(self, root: str | Path | None = None, config_dir: str | Path | None = None):
        self.root = Path(root).expanduser().resolve() if root else resolve_library_root()
        self.config_dir = (
            Path(config_dir).expanduser().resolve() if config_dir else get_config_dir()
        )

    # ---- 标准目录 ----
    @property
    def db_path(self) -> Path:
        return self.root / "materials_index.db"

    @property
    def ledger_path(self) -> Path:
        return self.root / "全量业绩总台账(自动同步).xlsx"

    @property
    def inbox_dir(self) -> Path:
        return self.root / "00_待分类收件箱"

    @property
    def exports_dir(self) -> Path:
        return self.root / "99_一键导出申报包"

    @property
    def quarantine_dir(self) -> Path:
        return self.root / "_隔离区_非本人或待确认材料"

    @property
    def staging_dir(self) -> Path:
        return self.root / "_staging"

    @property
    def cache_dir(self) -> Path:
        return self.root / "_cache"

    @property
    def previews_dir(self) -> Path:
        return self.cache_dir / "previews"

    @property
    def rules_dir(self) -> Path:
        return self.root / "rules"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def recycle_bin_dir(self) -> Path:
        return self.root / "_回收站"

    @property
    def secrets_path(self) -> Path:
        return self.config_dir / "secrets.yaml"

    def category_dir(self, code: str) -> Path:
        from app.constants import CATEGORY_BY_CODE

        return self.root / CATEGORY_BY_CODE[code].dirname

    def describe(self) -> dict[str, str]:
        return {
            "root": str(self.root),
            "config_dir": str(self.config_dir),
            "db_path": str(self.db_path),
            "ledger_path": str(self.ledger_path),
        }
