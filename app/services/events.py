"""审计与最近动态。"""

from __future__ import annotations

from typing import Any

from app.config import Library
from app.db import session
from app.utils import now_iso


def log_event(
    lib: Library,
    kind: str,
    title: str,
    detail: str = "",
    *,
    entity_type: str = "",
    entity_id: str | int = "",
) -> None:
    try:
        with session(lib) as con:
            con.execute(
                "INSERT INTO events(kind, title, detail, entity_type, entity_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (kind, title[:200], detail[:2000], entity_type, str(entity_id), now_iso()),
            )
    except Exception:
        # 审计日志失败不应破坏主流程。
        pass


def list_events(lib: Library, limit: int = 20) -> list[dict[str, Any]]:
    with session(lib) as con:
        rows = con.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
        ).fetchall()
    return [dict(row) for row in rows]


def clear_events(lib: Library) -> None:
    with session(lib) as con:
        con.execute("DELETE FROM events")
