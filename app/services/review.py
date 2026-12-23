"""上传/收件箱/扫描候选进入人工复核台的统一入口。"""

from __future__ import annotations

import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from app.config import Library
from app.constants import MAX_UPLOAD_SIZE_MB, SUPPORTED_EXTENSIONS
from app.db import session
from app.errors import NotFoundError, ValidationError
from app.models import Profile, ReviewItem
from app.services.analyzer import AnalysisResult, analyze_path
from app.services.archive import quarantine_review
from app.services.events import log_event
from app.services.materials import get_material_by_md5
from app.services.settings import AISettings
from app.utils import (
    atomic_write_bytes,
    hash_bytes,
    hash_file,
    json_dumps,
    normalize_path_key,
    now_iso,
    safe_filename,
    unique_path,
)


def get_review(lib: Library, review_id: int) -> ReviewItem | None:
    with session(lib) as con:
        row = con.execute("SELECT * FROM review_items WHERE id = ?", (int(review_id),)).fetchone()
    return ReviewItem.from_row(row) if row else None


def pending_review_by_md5(lib: Library, file_md5: str) -> ReviewItem | None:
    with session(lib) as con:
        row = con.execute(
            "SELECT * FROM review_items WHERE file_md5 = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
            (file_md5,),
        ).fetchone()
    return ReviewItem.from_row(row) if row else None


def list_reviews(
    lib: Library,
    *,
    status: str | None = "pending",
    source_type: str | None = None,
    limit: int | None = None,
) -> list[ReviewItem]:
    sql = "SELECT * FROM review_items WHERE 1=1"
    params: list[Any] = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if source_type:
        sql += " AND source_type = ?"
        params.append(source_type)
    sql += " ORDER BY CASE WHEN status = 'pending' THEN 0 ELSE 1 END, id DESC"
    if limit:
        sql += " LIMIT ?"
        params.append(int(limit))
    with session(lib) as con:
        rows = con.execute(sql, params).fetchall()
    return [ReviewItem.from_row(r) for r in rows]


def review_counts(lib: Library) -> dict[str, Any]:
    with session(lib) as con:
        rows = con.execute(
            "SELECT status, source_type, COUNT(*) AS n FROM review_items GROUP BY status, source_type"
        ).fetchall()
    by_status: dict[str, int] = {}
    pending_by_source: dict[str, int] = {}
    for r in rows:
        status = r["status"]
        by_status[status] = by_status.get(status, 0) + int(r["n"])
        if status == "pending":
            pending_by_source[r["source_type"]] = int(r["n"])
    with session(lib) as con:
        scan_quarantined = int(
            con.execute(
                "SELECT COUNT(*) FROM scanned_files WHERE decision = 'quarantined'"
            ).fetchone()[0]
        )
    review_quarantined = by_status.get("quarantined", 0)
    return {
        "pending": by_status.get("pending", 0),
        "archived": by_status.get("archived", 0),
        "rejected": by_status.get("rejected", 0),
        "quarantined": review_quarantined + scan_quarantined,
        "review_quarantined": review_quarantined,
        "scan_quarantined": scan_quarantined,
        "by_status": by_status,
        "pending_by_source": pending_by_source,
    }


def list_scan_quarantined(lib: Library, *, limit: int = 50) -> list[dict[str, Any]]:
    """扫描时被主体隔离规则拦下的文件记录（扫描原件未移动，未写入底库）。"""
    with session(lib) as con:
        rows = con.execute(
            "SELECT path_key, path, file_md5, size, last_job_id, reason, updated_at "
            "FROM scanned_files WHERE decision = 'quarantined' ORDER BY updated_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in rows]


def restore_scan_quarantined(lib: Library, path_key: str) -> dict[str, Any]:
    """把扫描隔离的原始文件重新送入人工复核台（用于纠正自动归属误判）。"""
    with session(lib) as con:
        row = con.execute(
            "SELECT * FROM scanned_files WHERE path_key = ?", (path_key,)
        ).fetchone()
    if row is None:
        raise NotFoundError("找不到该扫描隔离记录")
    if str(row["decision"]) != "quarantined":
        raise ValidationError("该扫描记录当前不是已隔离状态")
    source = Path(str(row["path"]))
    if not source.exists() or not source.is_file():
        raise ValidationError("原始扫描文件已不存在，无法恢复复核；请重新投递该文件")
    result = create_review_from_file(
        lib,
        source,
        original_name=source.name,
        source_type="scan",
        source_ref=str(row["last_job_id"] or ""),
        source_path=str(source),
        auto_quarantine=False,
    )
    if result.get("status") == "created":
        with session(lib) as con:
            con.execute(
                "UPDATE scanned_files SET decision='review', reason=?, updated_at=? WHERE path_key=?",
                ("人工从隔离区恢复复核；请重新确认主体归属", now_iso(), path_key),
            )
        review_obj = result.get("review")
        if review_obj is not None:
            with session(lib) as con:
                con.execute(
                    "UPDATE review_items SET ownership='uncertain', reason=?, updated_at=? WHERE id=?",
                    ("从扫描隔离区恢复，请重新确认主体归属", now_iso(), review_obj.id),
                )
            result["review"] = get_review(lib, review_obj.id)
        log_event(
            lib,
            "restore",
            f"已恢复扫描隔离文件复核：{source.name}",
            "原始扫描文件未移动；归属已重置为待确认。",
            entity_type="scan_job",
            entity_id=str(row["last_job_id"] or ""),
        )
    return result


def _duplicate_result(lib: Library, md5: str) -> dict[str, Any] | None:
    material = get_material_by_md5(lib, md5)
    if material:
        return {
            "status": "duplicate_archived",
            "material_id": material.id,
            "title": material.title,
            "message": f"内容与已归档材料《{material.title}》完全相同（MD5 去重），已跳过。",
        }
    pending = pending_review_by_md5(lib, md5)
    if pending:
        return {
            "status": "duplicate_pending",
            "review_id": pending.id,
            "title": pending.original_name,
            "message": f"该文件已在人工复核台等待确认（记录 #{pending.id}），无需重复提交。",
        }
    return None


def _insert_review(
    lib: Library,
    *,
    analysis: AnalysisResult,
    path: Path,
    original_name: str,
    source_type: str,
    source_ref: str = "",
    source_path: str = "",
    staging_path: str = "",
    auto_quarantine: bool = True,
) -> dict[str, Any]:
    md5 = analysis.file_md5
    duplicate = _duplicate_result(lib, md5)
    if duplicate:
        return duplicate
    proposal = dict(analysis.proposal)
    proposal["source_excerpt"] = analysis.text_excerpt
    proposal["original_name"] = original_name
    ownership = str(proposal.get("ownership") or "uncertain")
    subject_name = str(proposal.get("subject_name") or "")
    confidence = float(proposal.get("confidence") or 0.0)
    hint_category = str(proposal.get("category") or "")
    now = now_iso()
    try:
        with session(lib) as con:
            cur = con.execute(
                "INSERT INTO review_items(file_md5, original_name, proposal, source_type, source_ref, "
                "source_path, staging_path, preview_path, ownership, subject_name, confidence, hint_category, "
                "status, file_size, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
                (
                    md5,
                    original_name,
                    json_dumps(proposal),
                    source_type,
                    source_ref,
                    source_path,
                    staging_path,
                    analysis.preview_path,
                    ownership,
                    subject_name,
                    confidence,
                    hint_category,
                    path.stat().st_size if path.exists() else 0,
                    now,
                    now,
                ),
            )
            review_id = int(cur.lastrowid)
    except sqlite3.IntegrityError:
        duplicate = _duplicate_result(lib, md5)
        if duplicate:
            return duplicate
        raise
    item = get_review(lib, review_id)
    assert item is not None
    log_event(
        lib,
        "review_add",
        f"新待复核项：{original_name}",
        f"来源 {source_type}；建议类别 {hint_category or '—'}；归属 {ownership}；置信度 {confidence:.0%}",
        entity_type="review",
        entity_id=review_id,
    )
    # 对高置信度明确属于他人的材料，自动隔离，避免误入个人底库。
    if auto_quarantine and ownership == "other" and confidence >= 0.65:
        dest = quarantine_review(
            lib,
            review_id,
            reason="自动判定为非本人：" + str(proposal.get("ownership_evidence") or "命中排除名单"),
        )
        refreshed = get_review(lib, review_id)
        return {
            "status": "quarantined",
            "review": refreshed,
            "review_id": review_id,
            "quarantine_path": str(dest),
            "message": f"识别到非本人材料（{subject_name or '排除名单人员'}），已自动移入隔离区，未写入个人底库。",
        }
    return {"status": "created", "review": item, "review_id": review_id}


def create_review_from_analysis(
    lib: Library,
    *,
    analysis: AnalysisResult,
    path: str | Path,
    original_name: str | None = None,
    source_type: str = "scan",
    source_ref: str = "",
    source_path: str = "",
    staging_path: str = "",
    auto_quarantine: bool = True,
) -> dict[str, Any]:
    p = Path(path)
    name = safe_filename(original_name or p.name, max_len=160, default="未命名材料")
    return _insert_review(
        lib,
        analysis=analysis,
        path=p,
        original_name=name,
        source_type=source_type,
        source_ref=source_ref,
        source_path=source_path,
        staging_path=staging_path,
        auto_quarantine=auto_quarantine,
    )


def create_review_from_file(
    lib: Library,
    path: str | Path,
    *,
    original_name: str | None = None,
    source_type: str = "upload",
    source_ref: str = "",
    source_path: str = "",
    staging_path: str = "",
    md5: str | None = None,
    profile: Profile | None = None,
    ai_settings: AISettings | None = None,
    use_ai: bool | None = None,
    ai_client: Any = None,
    auto_quarantine: bool = True,
) -> dict[str, Any]:
    p = Path(path)
    name = safe_filename(original_name or p.name, max_len=160, default="未命名材料")
    file_md5 = md5 or hash_file(p)
    duplicate = _duplicate_result(lib, file_md5)
    if duplicate:
        return duplicate
    analysis = analyze_path(
        lib,
        p,
        md5=file_md5,
        original_name=name,
        profile=profile,
        ai_settings=ai_settings,
        use_ai=use_ai,
        ai_client=ai_client,
    )
    return _insert_review(
        lib,
        analysis=analysis,
        path=p,
        original_name=name,
        source_type=source_type,
        source_ref=source_ref,
        source_path=source_path,
        staging_path=staging_path,
        auto_quarantine=auto_quarantine,
    )


def submit_upload(
    lib: Library,
    filename: str,
    data: bytes,
    *,
    source_ref: str = "",
    use_ai: bool | None = None,
    ai_settings: AISettings | None = None,
    ai_client: Any = None,
) -> dict[str, Any]:
    """保存上传文件到暂存区并提交流水线；原件不会被修改。"""
    original = safe_filename(Path(str(filename).replace("\\", "/")).name, max_len=160, default="未命名材料")
    ext = Path(original).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValidationError(
            f"不支持的文件格式：{ext or '无扩展名'}。请上传 PDF、图片、DOCX、XLSX 或 TXT 材料。"
        )
    if not data:
        raise ValidationError("上传文件为空")
    if len(data) > MAX_UPLOAD_SIZE_MB * 1024 * 1024:
        raise ValidationError(f"单个文件超过 {MAX_UPLOAD_SIZE_MB} MB 上限，请压缩后重试")
    md5 = hash_bytes(data)
    duplicate = _duplicate_result(lib, md5)
    if duplicate:
        return duplicate
    lib.staging_dir.mkdir(parents=True, exist_ok=True)
    staged = lib.staging_dir / f"{uuid.uuid4().hex[:12]}_{original}"
    atomic_write_bytes(staged, data)
    staged_rel = staged.relative_to(lib.root).as_posix()
    try:
        result = create_review_from_file(
            lib,
            staged,
            original_name=original,
            source_type="upload",
            source_ref=source_ref,
            staging_path=staged_rel,
            md5=md5,
            use_ai=use_ai,
            ai_settings=ai_settings,
            ai_client=ai_client,
            auto_quarantine=True,
        )
    except Exception:
        try:
            if staged.exists():
                staged.unlink()
        except OSError:
            pass
        raise
    if result.get("status") in ("duplicate_archived", "duplicate_pending"):
        try:
            if staged.exists():
                staged.unlink()
        except OSError:
            pass
    return result


def create_inbox_review(
    lib: Library,
    path: str | Path,
    *,
    source_type: str = "inbox",
    source_ref: str = "",
    use_ai: bool | None = None,
    ai_settings: AISettings | None = None,
    ai_client: Any = None,
    auto_quarantine: bool = True,
) -> dict[str, Any]:
    """收件箱/企微落地文件：先快照到暂存区，再识别并入复核台；移动端原件不被修改。"""
    p = Path(path).resolve()
    if not p.exists() or not p.is_file():
        raise ValidationError("收件箱文件不存在")
    original = safe_filename(p.name, max_len=160, default="未命名材料")
    ext = p.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValidationError(f"收件箱暂不支持的格式：{ext}")
    md5 = hash_file(p)
    duplicate = _duplicate_result(lib, md5)
    if duplicate:
        return duplicate
    lib.staging_dir.mkdir(parents=True, exist_ok=True)
    staged = unique_path(lib.staging_dir, f"{md5[:10]}_{original}")
    shutil.copy2(p, staged)
    try:
        result = create_review_from_file(
            lib,
            staged,
            original_name=original,
            source_type=source_type,
            source_ref=source_ref,
            source_path=str(p),
            staging_path=staged.relative_to(lib.root).as_posix(),
            md5=md5,
            use_ai=use_ai,
            ai_settings=ai_settings,
            ai_client=ai_client,
            auto_quarantine=auto_quarantine,
        )
    except Exception:
        try:
            if staged.exists():
                staged.unlink()
        except OSError:
            pass
        raise
    if result.get("status") in ("duplicate_archived", "duplicate_pending"):
        try:
            if staged.exists():
                staged.unlink()
        except OSError:
            pass
    return result


def mark_inbox_seen(
    lib: Library,
    path: str | Path,
    *,
    file_md5: str = "",
    review_id: int | None = None,
    status: str = "processed",
) -> None:
    p = Path(path).resolve()
    try:
        st = p.stat()
    except OSError:
        size, mtime_ns = 0, 0
    else:
        size, mtime_ns = st.st_size, st.st_mtime_ns
    with session(lib) as con:
        con.execute(
            "INSERT INTO inbox_seen(path_key, path, file_md5, size, mtime_ns, review_id, status, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(path_key) DO UPDATE SET file_md5=excluded.file_md5, size=excluded.size, "
            "mtime_ns=excluded.mtime_ns, review_id=COALESCE(excluded.review_id, inbox_seen.review_id), "
            "status=excluded.status, updated_at=excluded.updated_at",
            (normalize_path_key(p), str(p), file_md5, size, mtime_ns, review_id, status, now_iso()),
        )


def inbox_seen_for(lib: Library, path: str | Path) -> dict[str, Any] | None:
    p = Path(path).resolve()
    with session(lib) as con:
        row = con.execute(
            "SELECT * FROM inbox_seen WHERE path_key = ?", (normalize_path_key(p),)
        ).fetchone()
    return dict(row) if row else None


def list_inbox_reviews(lib: Library, limit: int = 20) -> list[ReviewItem]:
    with session(lib) as con:
        rows = con.execute(
            "SELECT * FROM review_items WHERE source_type IN ('inbox','wecom') ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [ReviewItem.from_row(r) for r in rows]
