"""已归档材料查询与统计。"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

from app.config import Library
from app.constants import (
    ANNUAL_SCENARIO,
    CATEGORIES,
    CATEGORY_BY_CODE,
    TITLE_SCENARIO,
)
from app.db import session
from app.models import Material, material_period_overlaps


def list_materials(lib: Library) -> list[Material]:
    with session(lib) as con:
        rows = con.execute(
            "SELECT * FROM materials ORDER BY CASE WHEN effective_date IS NULL THEN 1 ELSE 0 END, "
            "effective_date DESC, id DESC"
        ).fetchall()
    return [Material.from_row(r) for r in rows]


def get_material(lib: Library, material_id: int) -> Material | None:
    with session(lib) as con:
        row = con.execute("SELECT * FROM materials WHERE id = ?", (int(material_id),)).fetchone()
    return Material.from_row(row) if row else None


def get_material_by_md5(lib: Library, file_md5: str) -> Material | None:
    with session(lib) as con:
        row = con.execute("SELECT * FROM materials WHERE file_md5 = ?", (file_md5,)).fetchone()
    return Material.from_row(row) if row else None


def get_materials_by_ids(lib: Library, ids: Iterable[int]) -> list[Material]:
    ids = [int(i) for i in ids]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    with session(lib) as con:
        rows = con.execute(f"SELECT * FROM materials WHERE id IN ({placeholders})", ids).fetchall()
    by_id = {m.id: m for m in (Material.from_row(r) for r in rows)}
    return [by_id[i] for i in ids if i in by_id]


def filter_materials(
    materials: Iterable[Material],
    *,
    category: str | None = None,
    categories: Iterable[str] | None = None,
    scenario: str | None = None,
    search: str = "",
    include_locked: bool = True,
    only_claimed: bool = False,
    start_date: str | None = None,
    end_date: str | None = None,
) -> list[Material]:
    cat_set = set(categories or ([category] if category else []))
    query = (search or "").strip().lower()
    out: list[Material] = []
    for m in materials:
        if cat_set and m.category not in cat_set:
            continue
        if scenario and scenario not in m.scenarios:
            continue
        if only_claimed and not m.is_annual_claimed:
            continue
        if not include_locked and m.is_annual_claimed:
            continue
        if start_date or end_date:
            if not material_period_overlaps(m, start_date, end_date):
                continue
        if query:
            hay = " ".join(
                [
                    m.title,
                    m.original_name,
                    m.standard_name,
                    m.subject_name,
                    m.notes,
                    m.project_group,
                    " ".join(m.tags),
                    " ".join(str(v) for v in m.fields.values()),
                ]
            ).lower()
            if query not in hay:
                continue
        out.append(m)
    return out


def annual_view(lib: Library, start_date: str, end_date: str) -> dict[str, Any]:
    """返回年度业绩视图中可申报与已锁定（封存）的分组。"""
    all_items = list_materials(lib)
    matched = [
        m
        for m in all_items
        if ANNUAL_SCENARIO in m.scenarios and material_period_overlaps(m, start_date, end_date)
    ]
    eligible = [m for m in matched if not m.is_annual_claimed]
    locked = [m for m in matched if m.is_annual_claimed]
    return {"matched": matched, "eligible": eligible, "locked": locked}


def title_materials(
    lib: Library,
    *,
    since_date: str | None = None,
    include_all_period: bool = False,
) -> list[Material]:
    """职称评聘材料：忽略年度防呆锁，仅按职称场景与（可选）任职周期筛选。"""
    materials = [m for m in list_materials(lib) if TITLE_SCENARIO in m.scenarios]
    if since_date and not include_all_period:
        materials = [m for m in materials if material_period_overlaps(m, since_date, None)]
    return materials


def material_stats(lib: Library) -> dict[str, Any]:
    materials = list_materials(lib)
    counts = Counter(m.category for m in materials)
    categories_covered = sum(1 for c in CATEGORIES if counts.get(c.code, 0) > 0)
    scenarios = Counter(s for m in materials for s in m.scenarios)
    sources = Counter(m.source for m in materials)
    total_size = sum(m.file_size for m in materials)
    return {
        "total": len(materials),
        "categories_covered": categories_covered,
        "category_counts": {c.code: counts.get(c.code, 0) for c in CATEGORIES},
        "scenario_counts": dict(scenarios),
        "source_counts": dict(sources),
        "total_size": total_size,
        "annual_claimed": sum(1 for m in materials if m.is_annual_claimed),
        "unclaimed": sum(1 for m in materials if not m.is_annual_claimed),
    }


def category_label(code: str) -> str:
    cat = CATEGORY_BY_CODE.get(code)
    return f"{cat.code} {cat.name}" if cat else code
