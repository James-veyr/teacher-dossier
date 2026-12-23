"""人工确认归档、隔离、拒绝、已归档材料修订与年度封存。"""

from __future__ import annotations

import math
import shutil
from pathlib import Path
from typing import Any, Iterable

from app.config import Library
from app.constants import (
    ANNUAL_SCENARIO,
    CATEGORY_BY_CODE,
    DEFAULT_SCENARIOS,
    OWNERSHIP_LABELS,
    SCENARIOS,
)
from app.db import session
from app.errors import (
    DuplicateError,
    NotFoundError,
    OwnershipError,
    ValidationError,
)
from app.models import Material, MaterialPayload, ReviewItem
from app.services.events import log_event
from app.services.ledger import rebuild_ledger
from app.services.materials import get_material, get_material_by_md5
from app.utils import (
    archive_filename,
    ensure_date_order,
    hash_file,
    iso_date,
    json_dumps,
    json_loads,
    normalize_path_key,
    normalize_title,
    now_iso,
    safe_filename,
    unique_preserve,
    unique_path,
)


def _resolve_path(lib: Library, value: str | Path) -> Path:
    p = Path(value)
    return p if p.is_absolute() else lib.root / p


def _validate_payload(payload: MaterialPayload, *, require_own: bool = True) -> MaterialPayload:
    category = str(payload.category or "").strip()
    if category not in CATEGORY_BY_CODE:
        raise ValidationError("材料类别无效，请从 12 类标准底库中选择")

    title = normalize_title(payload.title or "")
    if not title or title in {"未命名材料", "未命名"} and not (payload.title or "").strip():
        raise ValidationError("请填写材料名称后再归档")

    raw_effective = payload.effective_date
    effective = iso_date(raw_effective)
    if not effective:
        raise ValidationError("请填写有效的认定日期（YYYY-MM-DD）后再归档")

    start = iso_date(payload.start_date) if payload.start_date else None
    end = iso_date(payload.end_date) if payload.end_date else None
    if payload.start_date and not start:
        raise ValidationError("开始日期格式应为 YYYY-MM-DD")
    if payload.end_date and not end:
        raise ValidationError("结束日期格式应为 YYYY-MM-DD")
    ensure_date_order(start, end, what="材料起止周期")

    scenarios = [s for s in SCENARIOS if s in set(payload.scenarios or [])]
    if not scenarios:
        scenarios = list(DEFAULT_SCENARIOS)

    ownership = payload.ownership or "own"
    if require_own and ownership != "own":
        if ownership == "other":
            raise OwnershipError("该材料被判定为非本人材料，不能归入个人底库；请使用「移入隔离区」")
        raise OwnershipError("归属尚待确认：请先在人工复核中选择「本人」，再确认归档")

    score = payload.score_or_amount
    if score is not None:
        try:
            score = float(score)
        except (TypeError, ValueError) as exc:
            raise ValidationError("量化指标必须为数字") from exc
        if not math.isfinite(score) or score < 0:
            raise ValidationError("量化指标应为不小于 0 的有限数字")

    fields = payload.fields if isinstance(payload.fields, dict) else {}
    try:
        fields_clean = json_loads(json_dumps(fields), {})
    except (TypeError, ValueError) as exc:
        raise ValidationError("扩展字段必须为可序列化的 JSON 对象") from exc
    if not isinstance(fields_clean, dict):
        raise ValidationError("扩展字段必须为 JSON 对象")

    return MaterialPayload(
        category=category,
        title=title,
        effective_date=effective,
        start_date=start,
        end_date=end,
        project_group=str(payload.project_group or "").strip()[:100],
        scenarios=scenarios,
        score_or_amount=score,
        amount_unit=str(payload.amount_unit or "").strip()[:20],
        fields=fields_clean,
        notes=str(payload.notes or "").strip()[:4000],
        tags=unique_preserve(payload.tags or []),
        ownership=ownership,
        subject_name=str(payload.subject_name or "").strip()[:80],
        ownership_evidence=str(payload.ownership_evidence or "").strip()[:1000],
        confidence=max(0.0, min(1.0, float(payload.confidence or 0.0))),
    )


def _try_rebuild_ledger(lib: Library) -> None:
    try:
        rebuild_ledger(lib)
    except Exception as exc:  # noqa: BLE001 - 主流程已提交，台账错误写入审计，不丢材料
        log_event(
            lib,
            "warning",
            "总台账自动同步失败",
            f"{exc}；请在关闭 Excel 占用后，到「AI 与系统」重建总台账。",
        )


def _load_pending(lib: Library, review_id: int) -> ReviewItem:
    with session(lib) as con:
        row = con.execute("SELECT * FROM review_items WHERE id = ?", (int(review_id),)).fetchone()
    if row is None:
        raise NotFoundError("待复核记录不存在")
    item = ReviewItem.from_row(row)
    if item.status != "pending":
        raise ValidationError(f"该记录当前状态为「{item.status}」，不能重复处理")
    return item


def _source_path(lib: Library, item: ReviewItem) -> Path:
    if item.staging_path:
        return _resolve_path(lib, item.staging_path)
    if item.source_path:
        return _resolve_path(lib, item.source_path)
    raise ValidationError("找不到待归档的原始文件")


def _cleanup_staging(lib: Library, item: ReviewItem) -> None:
    if not item.staging_path:
        return
    p = _resolve_path(lib, item.staging_path)
    try:
        if p.exists() and p.is_file():
            p.unlink()
    except OSError:
        pass


def _mark_file_state(
    con: Any,
    lib: Library,
    item: ReviewItem,
    *,
    decision: str,
    reason: str = "",
    review_id: int | None = None,
) -> None:
    now = now_iso()
    if item.source_path:
        key = normalize_path_key(_resolve_path(lib, item.source_path))
        con.execute(
            "UPDATE scanned_files SET decision = ?, reason = ?, updated_at = ? WHERE path_key = ?",
            (decision, reason[:500], now, key),
        )
        con.execute(
            "UPDATE inbox_seen SET status = ?, review_id = COALESCE(?, review_id), updated_at = ? "
            "WHERE path_key = ?",
            (decision, review_id, now, key),
        )


def archive_review(lib: Library, review_id: int, payload: MaterialPayload) -> Material:
    """人工确认后，将复核项复制进标准底库并写入索引。不会移动或改动扫描原件。"""
    item = _load_pending(lib, review_id)
    clean = _validate_payload(payload, require_own=True)
    if clean.ownership != "own":
        raise OwnershipError("仅可归档已确认属于本人的材料")

    source = _source_path(lib, item)
    if not source.exists() or not source.is_file():
        raise ValidationError("待归档文件已不存在，请拒绝该记录后重新导入")
    actual_md5 = hash_file(source)
    if actual_md5 != item.file_md5:
        raise ValidationError("文件在识别后发生了变化，请拒绝该记录并重新导入，避免归档内容与识别结果不一致")
    duplicate = get_material_by_md5(lib, actual_md5)
    if duplicate:
        raise DuplicateError("该文件已存在于材料底库，无需重复归档", existing_id=duplicate.id)

    cat_dir = lib.category_dir(clean.category)
    filename = archive_filename(clean.effective_date or "", clean.title, item.original_name)
    target = unique_path(cat_dir, filename)
    rel = target.relative_to(lib.root).as_posix()
    now = now_iso()
    copied = False
    try:
        cat_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied = True
        file_size = target.stat().st_size
        if hash_file(target) != actual_md5:
            raise ValidationError("复制后的文件校验失败，请重试")
        with session(lib) as con:
            cur = con.execute(
                "INSERT INTO materials(file_md5, original_name, title, standard_name, stored_path, category, "
                "effective_date, start_date, end_date, project_group, scenarios, claimed_records, "
                "score_or_amount, amount_unit, fields, subject_name, ownership, ownership_evidence, confidence, "
                "source, source_path, notes, tags, file_size, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, ?, 'own', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    actual_md5,
                    item.original_name,
                    clean.title,
                    target.name,
                    rel,
                    clean.category,
                    clean.effective_date,
                    clean.start_date,
                    clean.end_date,
                    clean.project_group,
                    json_dumps(clean.scenarios),
                    clean.score_or_amount,
                    clean.amount_unit,
                    json_dumps(clean.fields),
                    clean.subject_name,
                    clean.ownership_evidence,
                    clean.confidence,
                    item.source_type,
                    item.source_path,
                    clean.notes,
                    json_dumps(clean.tags),
                    file_size,
                    now,
                    now,
                ),
            )
            material_id = int(cur.lastrowid)
            con.execute(
                "UPDATE review_items SET status='archived', archived_material_id=?, preview_path=preview_path, "
                "ownership='own', subject_name=?, hint_category=?, confidence=?, updated_at=? WHERE id=?",
                (
                    material_id,
                    clean.subject_name,
                    clean.category,
                    clean.confidence,
                    now,
                    item.id,
                ),
            )
            _mark_file_state(con, lib, item, decision="archived", reason="人工确认归档", review_id=item.id)
    except Exception:
        if copied and target.exists():
            try:
                target.unlink()
            except OSError:
                pass
        raise

    _cleanup_staging(lib, item)
    material = get_material(lib, material_id)
    assert material is not None
    log_event(
        lib,
        "archive",
        f"已归档：{clean.title}",
        f"归入「{CATEGORY_BY_CODE[clean.category].dirname}」，标准文件名：{target.name}",
        entity_type="material",
        entity_id=material_id,
    )
    _try_rebuild_ledger(lib)
    return material


def archive_recommended_bulk(lib: Library, review_ids: Iterable[int]) -> dict[str, Any]:
    """按 AI 建议批量确认已明确判定为“本人”的材料。待确认/非本人项不会自动归档。"""
    archived: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen: set[int] = set()
    for rid in review_ids:
        rid = int(rid)
        if rid in seen:
            continue
        seen.add(rid)
        try:
            item = _load_pending(lib, rid)
        except Exception as exc:  # noqa: BLE001
            skipped.append({"id": rid, "name": f"#{rid}", "reason": str(exc)})
            continue
        if item.ownership != "own":
            label = OWNERSHIP_LABELS.get(item.ownership, item.ownership)
            skipped.append(
                {
                    "id": rid,
                    "name": item.original_name,
                    "reason": f"归属判定为「{label}」，需先进入详情人工确认，不参与批量自动归档",
                }
            )
            continue
        try:
            payload = MaterialPayload.from_proposal(
                item.proposal, ownership="own", overrides={"subject_name": item.subject_name}
            )
            material = archive_review(lib, rid, payload)
            archived.append({"id": rid, "material_id": material.id, "name": material.title})
        except Exception as exc:  # noqa: BLE001
            skipped.append({"id": rid, "name": item.original_name, "reason": str(exc)})
    return {"archived": archived, "skipped": skipped}


def quarantine_review(lib: Library, review_id: int, reason: str = "人工判定：非本人或暂不归档") -> Path:
    """将复核项复制到隔离区，保留原件不动，不进入个人底库与总台账。"""
    item = _load_pending(lib, review_id)
    source = _source_path(lib, item)
    if not source.exists() or not source.is_file():
        raise ValidationError("待隔离文件已不存在")
    lib.quarantine_dir.mkdir(parents=True, exist_ok=True)
    original = safe_filename(item.original_name, max_len=100, default=f"材料_{item.file_md5[:8]}")
    target = unique_path(lib.quarantine_dir, f"{now_iso()[:10]}_{original}")
    shutil.copy2(source, target)
    now = now_iso()
    with session(lib) as con:
        con.execute(
            "UPDATE review_items SET status='quarantined', ownership='other', reason=?, "
            "quarantine_path=?, updated_at=? WHERE id=?",
            (
                (reason or "人工判定：非本人或暂不归档")[:500],
                target.relative_to(lib.root).as_posix(),
                now,
                item.id,
            ),
        )
        _mark_file_state(con, lib, item, decision="quarantined", reason=reason, review_id=item.id)
    _cleanup_staging(lib, item)
    log_event(
        lib,
        "quarantine",
        f"已隔离：{item.original_name}",
        reason,
        entity_type="review",
        entity_id=item.id,
    )
    return target


def restore_quarantined_review(lib: Library, review_id: int) -> ReviewItem:
    """将隔离区材料恢复到人工复核台，用于纠正自动隔离的误判。"""
    with session(lib) as con:
        row = con.execute("SELECT * FROM review_items WHERE id = ?", (int(review_id),)).fetchone()
    if row is None:
        raise NotFoundError("隔离记录不存在")
    item = ReviewItem.from_row(row)
    if item.status != "quarantined":
        raise ValidationError("只有已隔离的记录可以恢复复核")
    source: Path | None = None
    if item.quarantine_path:
        candidate = _resolve_path(lib, item.quarantine_path)
        if candidate.exists():
            source = candidate
    if source is None and item.source_path:
        candidate = _resolve_path(lib, item.source_path)
        if candidate.exists():
            source = candidate
    if source is None:
        raise ValidationError("隔离文件已不存在，无法恢复复核")
    lib.staging_dir.mkdir(parents=True, exist_ok=True)
    staged_name = f"{item.file_md5[:10]}_{safe_filename(item.original_name, max_len=90)}"
    staged = unique_path(lib.staging_dir, staged_name)
    shutil.copy2(source, staged)
    now = now_iso()
    try:
        with session(lib) as con:
            con.execute(
                "UPDATE review_items SET status='pending', ownership='uncertain', staging_path=?, "
                "quarantine_path='', reason='人工从隔离区恢复，请重新确认归属', updated_at=? WHERE id=?",
                (staged.relative_to(lib.root).as_posix(), now, item.id),
            )
    except Exception:
        try:
            staged.unlink()
        except OSError:
            pass
        raise
    if item.quarantine_path:
        qpath = _resolve_path(lib, item.quarantine_path)
        try:
            if qpath.exists() and qpath.is_file():
                qpath.unlink()
        except OSError:
            pass
    log_event(lib, "restore", f"已恢复复核：{item.original_name}", "从隔离区恢复，归属已重置为待确认", entity_type="review", entity_id=item.id)
    with session(lib) as con:
        fresh = con.execute("SELECT * FROM review_items WHERE id = ?", (item.id,)).fetchone()
    assert fresh is not None
    return ReviewItem.from_row(fresh)


def reject_review(lib: Library, review_id: int, reason: str = "人工复核后未纳入底库") -> None:
    item = _load_pending(lib, review_id)
    now = now_iso()
    with session(lib) as con:
        con.execute(
            "UPDATE review_items SET status='rejected', reason=?, updated_at=? WHERE id=?",
            ((reason or "")[:500], now, item.id),
        )
        _mark_file_state(con, lib, item, decision="rejected", reason=reason, review_id=item.id)
    _cleanup_staging(lib, item)
    log_event(
        lib,
        "reject",
        f"已拒绝：{item.original_name}",
        reason,
        entity_type="review",
        entity_id=item.id,
    )


def _build_updated_values(
    existing: Material, clean: MaterialPayload, standard_name: str, stored_path: str, file_size: int
) -> dict[str, Any]:
    return {
        "title": clean.title,
        "standard_name": standard_name,
        "stored_path": stored_path,
        "category": clean.category,
        "effective_date": clean.effective_date,
        "start_date": clean.start_date,
        "end_date": clean.end_date,
        "project_group": clean.project_group,
        "scenarios": json_dumps(clean.scenarios),
        "score_or_amount": clean.score_or_amount,
        "amount_unit": clean.amount_unit,
        "fields": json_dumps(clean.fields),
        "subject_name": clean.subject_name or existing.subject_name,
        "ownership": "own",
        "ownership_evidence": clean.ownership_evidence or existing.ownership_evidence,
        "confidence": clean.confidence if clean.confidence > 0 else existing.confidence,
        "notes": clean.notes,
        "tags": json_dumps(clean.tags),
        "file_size": file_size,
        "updated_at": now_iso(),
    }


def update_material(lib: Library, material_id: int, payload: MaterialPayload) -> Material:
    """修改已归档材料的元数据；若分类/标题/认定日期改变，则同步移动并重命名底库文件。"""
    existing = get_material(lib, material_id)
    if existing is None:
        raise NotFoundError("材料不存在")
    clean = _validate_payload(payload, require_own=True)
    if clean.ownership != "own":
        raise OwnershipError("已归档材料不能改为非本人归属")
    old_path = _resolve_path(lib, existing.stored_path)
    new_filename = archive_filename(clean.effective_date or "", clean.title, existing.original_name)
    new_target_guess = lib.category_dir(clean.category) / new_filename
    old_desired_name = archive_filename(
        existing.effective_date or "", existing.title, existing.original_name
    )
    same_target = (
        clean.category == existing.category
        and new_filename == old_desired_name
        and old_path.parent.resolve() == new_target_guess.parent.resolve()
    )

    moved = False
    new_target: Path | None = None
    try:
        if same_target:
            new_target = old_path
            stored_path = existing.stored_path
            standard_name = existing.standard_name or new_filename
            file_size = existing.file_size
        else:
            if not old_path.exists() or not old_path.is_file():
                raise ValidationError("原归档文件不存在，无法变更归档位置或文件名")
            new_target = unique_path(new_target_guess.parent, new_target_guess.name)
            new_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old_path, new_target)
            moved = True
            stored_path = new_target.relative_to(lib.root).as_posix()
            standard_name = new_target.name
            file_size = new_target.stat().st_size
        values = _build_updated_values(existing, clean, standard_name, stored_path, file_size)
        with session(lib) as con:
            set_clause = ", ".join(f"{key} = ?" for key in values)
            con.execute(
                f"UPDATE materials SET {set_clause} WHERE id = ?",
                [*values.values(), existing.id],
            )
            con.execute(
                "UPDATE review_items SET hint_category=?, updated_at=? WHERE archived_material_id=?",
                (clean.category, now_iso(), existing.id),
            )
    except Exception:
        if moved and new_target and new_target.exists():
            try:
                new_target.unlink()
            except OSError:
                pass
        raise

    if moved and new_target and old_path.exists() and old_path.resolve() != new_target.resolve():
        try:
            old_path.unlink()
        except OSError:
            log_event(
                lib,
                "warning",
                "旧归档副本清理失败",
                f"旧路径仍保留：{existing.stored_path}",
                entity_type="material",
                entity_id=existing.id,
            )
    log_event(
        lib,
        "update",
        f"已更新材料：{clean.title}",
        f"标准文件名：{standard_name}" + ("；已同步迁移底库文件" if moved else ""),
        entity_type="material",
        entity_id=existing.id,
    )
    _try_rebuild_ledger(lib)
    updated = get_material(lib, existing.id)
    assert updated is not None
    return updated


def delete_material(lib: Library, material_id: int) -> Path | None:
    """将材料从索引移除并移入回收站，保持底库与总台账一致。"""
    existing = get_material(lib, material_id)
    if existing is None:
        raise NotFoundError("材料不存在")
    old_path = _resolve_path(lib, existing.stored_path)
    recycle_target: Path | None = None
    if old_path.exists() and old_path.is_file():
        lib.recycle_bin_dir.mkdir(parents=True, exist_ok=True)
        stamp = now_iso().replace("-", "").replace(":", "").replace("T", "_")[:15]
        recycle_target = unique_path(lib.recycle_bin_dir, f"{stamp}_{safe_filename(old_path.name, max_len=120)}")
        shutil.move(str(old_path), str(recycle_target))
    try:
        with session(lib) as con:
            con.execute("DELETE FROM materials WHERE id = ?", (existing.id,))
    except Exception:
        if recycle_target and recycle_target.exists() and not old_path.exists():
            old_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(recycle_target), str(old_path))
        raise
    log_event(
        lib,
        "delete",
        f"已移入回收站：{existing.title}",
        str(recycle_target or "文件已不在底库中，仅移除索引"),
        entity_type="material",
        entity_id=existing.id,
    )
    _try_rebuild_ledger(lib)
    return recycle_target


def claim_materials(lib: Library, material_ids: Iterable[int], claim_label: str) -> dict[str, int]:
    """封存年度申报状态，返回本次新增封存/已存在/已封存其他周期/不存在数量。"""
    label = str(claim_label or "").strip()
    if not label:
        raise ValidationError("封存标签不能为空")
    result = {"newly_claimed": 0, "already_same": 0, "locked_other": 0, "missing": 0}
    ids = [int(i) for i in dict.fromkeys(material_ids)]
    if not ids:
        return result
    now = now_iso()
    with session(lib) as con:
        for mid in ids:
            row = con.execute("SELECT * FROM materials WHERE id = ?", (mid,)).fetchone()
            if row is None:
                result["missing"] += 1
                continue
            m = Material.from_row(row)
            records = list(m.claimed_records)
            if label in records:
                result["already_same"] += 1
                continue
            if any("已报" in str(x) for x in records):
                result["locked_other"] += 1
                continue
            records.append(label)
            con.execute(
                "UPDATE materials SET claimed_records = ?, updated_at = ? WHERE id = ?",
                (json_dumps(records), now, mid),
            )
            result["newly_claimed"] += 1
    if result["newly_claimed"]:
        log_event(
            lib,
            "claim",
            f"已封存 {result['newly_claimed']} 份年度材料",
            f"封存标签：{label}",
        )
        _try_rebuild_ledger(lib)
    return result


def unclaim_materials(
    lib: Library, material_ids: Iterable[int], claim_label: str | None = None
) -> int:
    """解除年度封存。claim_label 为空时解除所有“已报”记录；不影响职称评聘标签。"""
    ids = [int(i) for i in dict.fromkeys(material_ids)]
    changed = 0
    now = now_iso()
    with session(lib) as con:
        for mid in ids:
            row = con.execute("SELECT claimed_records FROM materials WHERE id = ?", (mid,)).fetchone()
            if row is None:
                continue
            records = [str(x) for x in (json_loads_list(row["claimed_records"]))]
            if claim_label:
                new_records = [x for x in records if x != claim_label]
            else:
                new_records = [x for x in records if "已报" not in x]
            if new_records != records:
                con.execute(
                    "UPDATE materials SET claimed_records = ?, updated_at = ? WHERE id = ?",
                    (json_dumps(new_records), now, mid),
                )
                changed += 1
    if changed:
        log_event(lib, "unclaim", f"已解除 {changed} 份材料的年度封存", claim_label or "全部年度封存")
        _try_rebuild_ledger(lib)
    return changed


def json_loads_list(value: Any) -> list[str]:
    from app.utils import json_list

    return json_list(value)
