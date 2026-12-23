"""目标申报人画像管理（多 Profile）。"""

from __future__ import annotations

from typing import Any

from app.config import Library
from app.db import session
from app.errors import NotFoundError, ValidationError
from app.models import Profile
from app.utils import iso_date, json_dumps, lines_from_textarea, now_iso, unique_preserve


def _normalize_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return lines_from_textarea(value)
    if isinstance(value, (list, tuple, set)):
        pieces: list[str] = []
        for item in value:
            pieces.extend(lines_from_textarea(str(item)))
        return unique_preserve(pieces)
    return []


def list_profiles(lib: Library) -> list[Profile]:
    with session(lib) as con:
        rows = con.execute(
            "SELECT * FROM profiles ORDER BY is_active DESC, id ASC"
        ).fetchall()
    return [Profile.from_row(r) for r in rows]


def get_profile(lib: Library, profile_id: int) -> Profile | None:
    with session(lib) as con:
        row = con.execute("SELECT * FROM profiles WHERE id = ?", (int(profile_id),)).fetchone()
    return Profile.from_row(row) if row else None


def get_active_profile(lib: Library) -> Profile:
    with session(lib) as con:
        row = con.execute(
            "SELECT * FROM profiles WHERE is_active = 1 ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            row = con.execute("SELECT * FROM profiles ORDER BY id LIMIT 1").fetchone()
        if row is None:
            raise NotFoundError("尚未创建任何目标申报人画像")
        profile = Profile.from_row(row)
        if not profile.is_active:
            con.execute("UPDATE profiles SET is_active = 1 WHERE id = ?", (profile.id,))
            profile.is_active = True
    return profile


def _clean_fields(data: dict[str, Any]) -> dict[str, Any]:
    name = str(data.get("name") or "").strip()
    aliases = _normalize_list(data.get("aliases"))
    if name:
        aliases = [a for a in aliases if a != name]
    exclude_names = _normalize_list(data.get("exclude_names"))
    # 排除名单不应包含本人姓名或别名，否会造成自相矛盾。
    own_names = set([name, *aliases]) - {""}
    exclude_names = [n for n in exclude_names if n not in own_names]
    appointment = iso_date(data.get("appointment_date"))
    if data.get("appointment_date") and appointment is None:
        raise ValidationError("任职日期格式应为 YYYY-MM-DD")
    label = str(data.get("label") or "").strip() or name or "未命名画像"
    return {
        "label": label[:80],
        "name": name[:50],
        "aliases": aliases,
        "department": str(data.get("department") or "").strip()[:100],
        "school": str(data.get("school") or "").strip()[:120],
        "exclude_names": exclude_names,
        "current_title": str(data.get("current_title") or "").strip()[:60],
        "target_title": str(data.get("target_title") or "").strip()[:60],
        "appointment_date": appointment,
    }


def save_profile(
    lib: Library,
    data: dict[str, Any],
    *,
    profile_id: int | None = None,
    make_active: bool = False,
) -> Profile:
    fields = _clean_fields(data)
    now = now_iso()
    with session(lib) as con:
        if profile_id is None:
            count = int(con.execute("SELECT COUNT(*) FROM profiles").fetchone()[0])
            active = 1 if (count == 0 or make_active) else 0
            if active:
                con.execute("UPDATE profiles SET is_active = 0")
            cur = con.execute(
                "INSERT INTO profiles(label, name, aliases, department, school, exclude_names, "
                "current_title, target_title, appointment_date, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    fields["label"],
                    fields["name"],
                    json_dumps(fields["aliases"]),
                    fields["department"],
                    fields["school"],
                    json_dumps(fields["exclude_names"]),
                    fields["current_title"],
                    fields["target_title"],
                    fields["appointment_date"],
                    active,
                    now,
                    now,
                ),
            )
            new_id = int(cur.lastrowid)
        else:
            existing = con.execute("SELECT * FROM profiles WHERE id = ?", (int(profile_id),)).fetchone()
            if existing is None:
                raise NotFoundError("画像不存在")
            new_id = int(profile_id)
            con.execute(
                "UPDATE profiles SET label=?, name=?, aliases=?, department=?, school=?, "
                "exclude_names=?, current_title=?, target_title=?, appointment_date=?, updated_at=? "
                "WHERE id=?",
                (
                    fields["label"],
                    fields["name"],
                    json_dumps(fields["aliases"]),
                    fields["department"],
                    fields["school"],
                    json_dumps(fields["exclude_names"]),
                    fields["current_title"],
                    fields["target_title"],
                    fields["appointment_date"],
                    now,
                    new_id,
                ),
            )
            if make_active:
                con.execute("UPDATE profiles SET is_active = CASE WHEN id = ? THEN 1 ELSE 0 END", (new_id,))
        row = con.execute("SELECT * FROM profiles WHERE id = ?", (new_id,)).fetchone()
    return Profile.from_row(row)


def activate_profile(lib: Library, profile_id: int) -> Profile:
    with session(lib) as con:
        exists = con.execute("SELECT id FROM profiles WHERE id = ?", (int(profile_id),)).fetchone()
        if exists is None:
            raise NotFoundError("画像不存在")
        con.execute("UPDATE profiles SET is_active = CASE WHEN id = ? THEN 1 ELSE 0 END", (int(profile_id),))
        row = con.execute("SELECT * FROM profiles WHERE id = ?", (int(profile_id),)).fetchone()
    return Profile.from_row(row)


def delete_profile(lib: Library, profile_id: int) -> None:
    with session(lib) as con:
        rows = con.execute("SELECT id, is_active FROM profiles ORDER BY id").fetchall()
        if len(rows) <= 1:
            raise ValidationError("至少需要保留一个目标画像，不能删除最后一个画像")
        target = next((r for r in rows if int(r["id"]) == int(profile_id)), None)
        if target is None:
            raise NotFoundError("画像不存在")
        con.execute("DELETE FROM profiles WHERE id = ?", (int(profile_id),))
        if target["is_active"]:
            fallback = next((r for r in rows if int(r["id"]) != int(profile_id)), None)
            if fallback:
                con.execute("UPDATE profiles SET is_active = 1 WHERE id = ?", (int(fallback["id"]),))


def duplicate_profile(lib: Library, profile_id: int, new_label: str | None = None) -> Profile:
    source = get_profile(lib, profile_id)
    if source is None:
        raise NotFoundError("画像不存在")
    data = source.to_dict()
    data["label"] = new_label or f"{source.display_name} · 副本"
    data["name"] = ""
    return save_profile(lib, data, make_active=False)


def profile_to_form_data(profile: Profile) -> dict[str, Any]:
    return {
        "label": profile.label,
        "name": profile.name,
        "aliases": "\n".join(profile.aliases),
        "department": profile.department,
        "school": profile.school,
        "exclude_names": "\n".join(profile.exclude_names),
        "current_title": profile.current_title,
        "target_title": profile.target_title,
        "appointment_date": profile.appointment_date or "",
    }


def profile_completeness(profile: Profile) -> list[str]:
    missing: list[str] = []
    if not profile.name:
        missing.append("本人姓名")
    if not profile.exclude_names:
        missing.append("明确排除的同事/范本姓名（建议至少填写）")
    if not profile.appointment_date:
        missing.append("现职称聘任日期（用于任现职年限体检）")
    if not profile.current_title:
        missing.append("现任职称")
    if not profile.target_title:
        missing.append("拟申报职称")
    return missing
