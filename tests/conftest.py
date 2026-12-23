"""公共测试夹具。所有测试使用临时材料库，不接触正式材料库与真实网络。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.bootstrap import ensure_library
from app.config import Library
from app.services import profiles


@pytest.fixture()
def lib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Library:
    root = tmp_path / "library"
    cfg = tmp_path / "config"
    monkeypatch.setenv("MATERIAL_HUB_HOME", str(root))
    monkeypatch.setenv("MATERIAL_HUB_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("MATERIAL_HUB_DISABLE_RUNTIME", "1")
    library = Library(root=root, config_dir=cfg)
    ensure_library(library)
    return library


@pytest.fixture()
def configured_lib(lib: Library) -> Library:
    active = profiles.get_active_profile(lib)
    profiles.save_profile(
        lib,
        {
            "label": "测试画像",
            "name": "林书言",
            "aliases": ["林老师"],
            "department": "数字商务学院",
            "school": "浙江工商职业技术学院",
            "exclude_names": ["沈知远", "顾清和", "陆嘉禾"],
            "current_title": "助教",
            "target_title": "讲师",
            "appointment_date": "2022-09-01",
        },
        profile_id=active.id,
        make_active=True,
    )
    return lib
