"""领域数据对象。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.constants import DEFAULT_SCENARIOS
from app.utils import json_dict, json_list, json_loads, normalize_title, now_iso, parse_date


@dataclass
class Profile:
    id: int
    label: str
    name: str
    aliases: list[str] = field(default_factory=list)
    department: str = ""
    school: str = ""
    exclude_names: list[str] = field(default_factory=list)
    current_title: str = ""
    target_title: str = ""
    appointment_date: str | None = None
    is_active: bool = False
    created_at: str = ""
    updated_at: str = ""

    @property
    def display_name(self) -> str:
        return self.name or self.label or "未命名画像"

    @property
    def all_names(self) -> list[str]:
        return [n for n in [self.name, *self.aliases] if str(n).strip()]

    @property
    def is_configured(self) -> bool:
        return bool(self.name.strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "name": self.name,
            "aliases": self.aliases,
            "department": self.department,
            "school": self.school,
            "exclude_names": self.exclude_names,
            "current_title": self.current_title,
            "target_title": self.target_title,
            "appointment_date": self.appointment_date,
            "is_active": self.is_active,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_row(cls, row: Any) -> "Profile":
        return cls(
            id=int(row["id"]),
            label=row["label"] or "",
            name=row["name"] or "",
            aliases=json_list(row["aliases"]),
            department=row["department"] or "",
            school=row["school"] or "",
            exclude_names=json_list(row["exclude_names"]),
            current_title=row["current_title"] or "",
            target_title=row["target_title"] or "",
            appointment_date=row["appointment_date"],
            is_active=bool(row["is_active"]),
            created_at=row["created_at"] or "",
            updated_at=row["updated_at"] or "",
        )


@dataclass
class Material:
    id: int
    file_md5: str
    original_name: str
    title: str
    standard_name: str
    stored_path: str
    category: str
    effective_date: str | None
    start_date: str | None
    end_date: str | None
    project_group: str
    scenarios: list[str]
    claimed_records: list[str]
    score_or_amount: float | None
    amount_unit: str
    fields: dict[str, Any]
    subject_name: str
    ownership: str
    ownership_evidence: str
    confidence: float
    source: str
    source_path: str
    notes: str
    tags: list[str]
    file_size: int
    created_at: str
    updated_at: str

    @property
    def filename(self) -> str:
        return self.standard_name or self.title

    @property
    def is_annual_claimed(self) -> bool:
        return any("已报" in str(x) for x in self.claimed_records)

    @property
    def period_start(self) -> str | None:
        return self.start_date or self.effective_date

    @property
    def period_end(self) -> str | None:
        return self.end_date or self.effective_date or self.start_date

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "file_md5": self.file_md5,
            "original_name": self.original_name,
            "title": self.title,
            "standard_name": self.standard_name,
            "stored_path": self.stored_path,
            "category": self.category,
            "effective_date": self.effective_date,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "project_group": self.project_group,
            "scenarios": self.scenarios,
            "claimed_records": self.claimed_records,
            "score_or_amount": self.score_or_amount,
            "amount_unit": self.amount_unit,
            "fields": self.fields,
            "subject_name": self.subject_name,
            "ownership": self.ownership,
            "ownership_evidence": self.ownership_evidence,
            "confidence": self.confidence,
            "source": self.source,
            "source_path": self.source_path,
            "notes": self.notes,
            "tags": self.tags,
            "file_size": self.file_size,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_row(cls, row: Any) -> "Material":
        return cls(
            id=int(row["id"]),
            file_md5=row["file_md5"],
            original_name=row["original_name"] or "",
            title=row["title"] or "",
            standard_name=row["standard_name"] or "",
            stored_path=row["stored_path"] or "",
            category=row["category"] or "",
            effective_date=row["effective_date"],
            start_date=row["start_date"],
            end_date=row["end_date"],
            project_group=row["project_group"] or "",
            scenarios=json_list(row["scenarios"]),
            claimed_records=json_list(row["claimed_records"]),
            score_or_amount=row["score_or_amount"],
            amount_unit=row["amount_unit"] or "",
            fields=json_dict(row["fields"]),
            subject_name=row["subject_name"] or "",
            ownership=row["ownership"] or "own",
            ownership_evidence=row["ownership_evidence"] or "",
            confidence=float(row["confidence"] or 0.0),
            source=row["source"] or "",
            source_path=row["source_path"] or "",
            notes=row["notes"] or "",
            tags=json_list(row["tags"]),
            file_size=int(row["file_size"] or 0),
            created_at=row["created_at"] or "",
            updated_at=row["updated_at"] or "",
        )


@dataclass
class ReviewItem:
    id: int
    file_md5: str
    original_name: str
    proposal: dict[str, Any]
    source_type: str
    source_ref: str
    source_path: str
    staging_path: str
    preview_path: str
    ownership: str
    subject_name: str
    confidence: float
    hint_category: str
    status: str
    reason: str
    archived_material_id: int | None
    quarantine_path: str
    created_at: str
    updated_at: str
    file_size: int

    @classmethod
    def from_row(cls, row: Any) -> "ReviewItem":
        return cls(
            id=int(row["id"]),
            file_md5=row["file_md5"],
            original_name=row["original_name"] or "",
            proposal=json_dict(row["proposal"]),
            source_type=row["source_type"] or "",
            source_ref=row["source_ref"] or "",
            source_path=row["source_path"] or "",
            staging_path=row["staging_path"] or "",
            preview_path=row["preview_path"] or "",
            ownership=row["ownership"] or "uncertain",
            subject_name=row["subject_name"] or "",
            confidence=float(row["confidence"] or 0.0),
            hint_category=row["hint_category"] or "",
            status=row["status"] or "pending",
            reason=row["reason"] or "",
            archived_material_id=row["archived_material_id"],
            quarantine_path=row["quarantine_path"] or "",
            created_at=row["created_at"] or "",
            updated_at=row["updated_at"] or "",
            file_size=int(row["file_size"] or 0),
        )


@dataclass
class ScanJob:
    id: int
    mode: str
    scope: str
    status: str
    stage: str
    progress: float
    stats: dict[str, Any]
    error: str
    triggered_by: str
    pid: int | None
    created_at: str
    started_at: str | None
    finished_at: str | None
    updated_at: str

    @classmethod
    def from_row(cls, row: Any) -> "ScanJob":
        return cls(
            id=int(row["id"]),
            mode=row["mode"] or "manual",
            scope=row["scope"] or "incremental",
            status=row["status"] or "queued",
            stage=row["stage"] or "",
            progress=float(row["progress"] or 0.0),
            stats=json_dict(row["stats"]),
            error=row["error"] or "",
            triggered_by=row["triggered_by"] or "",
            pid=row["pid"],
            created_at=row["created_at"] or "",
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            updated_at=row["updated_at"] or "",
        )


@dataclass
class MaterialPayload:
    """人工复核后确认归档、或编辑已归档材料时使用的字段。"""

    category: str
    title: str
    effective_date: str | None
    start_date: str | None = None
    end_date: str | None = None
    project_group: str = ""
    scenarios: list[str] = field(default_factory=lambda: list(DEFAULT_SCENARIOS))
    score_or_amount: float | None = None
    amount_unit: str = ""
    fields: dict[str, Any] = field(default_factory=dict)
    notes: str = ""
    tags: list[str] = field(default_factory=list)
    ownership: str = "own"
    subject_name: str = ""
    ownership_evidence: str = ""
    confidence: float = 0.0

    @classmethod
    def from_proposal(
        cls,
        proposal: dict[str, Any],
        *,
        ownership: str = "own",
        overrides: dict[str, Any] | None = None,
    ) -> "MaterialPayload":
        data = dict(proposal or {})
        if overrides:
            data.update(overrides)
        return cls(
            category=str(data.get("category") or "12"),
            title=normalize_title(
                str(data.get("title") or ""),
                str(data.get("original_name") or ""),
            ),
            effective_date=data.get("effective_date"),
            start_date=data.get("start_date"),
            end_date=data.get("end_date"),
            project_group=str(data.get("project_group") or "").strip(),
            scenarios=[str(s) for s in (data.get("scenarios") or list(DEFAULT_SCENARIOS))],
            score_or_amount=_float_or_none(data.get("score_or_amount")),
            amount_unit=str(data.get("amount_unit") or "").strip(),
            fields=dict(data.get("fields") or {}) if isinstance(data.get("fields"), dict) else {},
            notes=str(data.get("notes") or "").strip(),
            tags=[str(t) for t in (data.get("tags") or [])],
            ownership=ownership or str(data.get("ownership") or "own"),
            subject_name=str(data.get("subject_name") or "").strip(),
            ownership_evidence=str(data.get("ownership_evidence") or "").strip(),
            confidence=float(data.get("confidence") or 0.0),
        )


class ArchiveDecision(MaterialPayload):
    """语义别名：归档时可直接使用 MaterialPayload。"""


def _float_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def material_period_overlaps(material: Material, start: str | None, end: str | None) -> bool:
    """判断材料认定周期与查询区间是否有交集（端点均含）。"""
    s = parse_date(start)
    e = parse_date(end)
    ms = parse_date(material.period_start)
    me = parse_date(material.period_end)
    if ms is None and me is None:
        return False
    if ms is None:
        ms = me
    if me is None:
        me = ms
    if s and me and me < s:
        return False
    if e and ms and ms > e:
        return False
    return True


def material_year(material: Material) -> int | None:
    d = parse_date(material.effective_date or material.start_date)
    return d.year if d else None
