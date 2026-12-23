"""底库初始化、人工复核归档、隔离、修订、封存与总台账。"""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.bootstrap import DEFAULT_EXCLUDED_NAMES, ensure_library
from app.config import Library
from app.errors import OwnershipError, ValidationError
from app.models import MaterialPayload
from app.services import archive, materials, profiles, review
from app.utils import archive_filename, normalize_title, safe_filename


def _upload_txt(lib, name: str, text: str) -> dict:
    return review.submit_upload(lib, name, text.encode("utf-8"), use_ai=False)


def _archive_own(lib, review_id: int, **overrides):
    item = review.get_review(lib, review_id)
    assert item is not None
    base = {
        "category": "08",
        "title": "校级教学能力比赛二等奖证书",
        "effective_date": "2026-04-25",
        "scenarios": ["年度业绩", "职称评聘"],
        "fields": {"award_level": "校级", "award_grade": "二等奖"},
    }
    base.update(overrides)
    payload = MaterialPayload.from_proposal(item.proposal, ownership="own", overrides=base)
    payload.subject_name = "林书言"
    payload.ownership_evidence = "正文命中本人姓名"
    return archive.archive_review(lib, review_id, payload)


def test_bootstrap_layout_and_seed(lib: Library) -> None:
    for name in [
        "00_待分类收件箱",
        "01_基础资历与证书",
        "12_年度考核与述职",
        "99_一键导出申报包",
        "_隔离区_非本人或待确认材料",
        "rules",
        "materials_index.db",
        "全量业绩总台账(自动同步).xlsx",
    ]:
        assert (lib.root / name).exists(), name
    active = profiles.get_active_profile(lib)
    assert active.is_active
    assert active.name == ""  # 正式库不猜测用户姓名，首启由用户填写
    assert active.exclude_names == DEFAULT_EXCLUDED_NAMES
    ensure_library(lib)
    assert len(profiles.list_profiles(lib)) == 1


def test_profile_crud_and_active_switch(lib: Library) -> None:
    first = profiles.get_active_profile(lib)
    saved = profiles.save_profile(
        lib,
        {
            "label": "我的画像",
            "name": "林书言",
            "aliases": "林老师, 书言",
            "department": "数字商务学院",
            "school": "浙江工商职业技术学院",
            "exclude_names": "沈知远\n顾清和；陆嘉禾",
            "current_title": "助教",
            "target_title": "讲师",
            "appointment_date": "2022-09-01",
        },
        profile_id=first.id,
    )
    assert saved.name == "林书言"
    assert saved.aliases == ["林老师", "书言"]
    cleaned = profiles.save_profile(
        lib,
        {**saved.to_dict(), "exclude_names": ["沈知远", "林书言"], "aliases": ["林老师"]},
        profile_id=saved.id,
    )
    assert "林书言" not in cleaned.exclude_names
    copy = profiles.duplicate_profile(lib, saved.id, "第二画像")
    assert copy.id != saved.id and copy.name == ""
    profiles.activate_profile(lib, copy.id)
    assert profiles.get_active_profile(lib).id == copy.id
    profiles.delete_profile(lib, copy.id)
    assert profiles.get_active_profile(lib).id == saved.id


def test_upload_analyze_archive_dedupe_ledger(configured_lib: Library) -> None:
    lib = configured_lib
    text = (
        "荣誉证书\n林书言 老师：\n在2026年校级教学能力比赛中荣获二等奖。\n"
        "获奖级别：校级\n获奖等级：二等奖\n获奖时间：2026-04-25\n授奖单位：浙江工商职业技术学院\n"
    )
    res = _upload_txt(lib, "2026-04-25_校级教学能力比赛二等奖证书.txt", text)
    assert res["status"] == "created"
    item = res["review"]
    assert item.ownership == "own"
    assert item.proposal["category"] == "08"
    assert item.proposal["effective_date"] == "2026-04-25"
    assert item.proposal["fields"].get("award_grade") == "二等奖"
    assert item.proposal["parser"]["engine"] == "local"
    assert (lib.root / item.staging_path).exists()
    assert materials.list_materials(lib) == []

    material = _archive_own(lib, item.id)
    assert material.standard_name.startswith("2026-04-25_")
    assert material.standard_name.endswith(".txt")
    assert material.stored_path.startswith("08_个人获奖与荣誉/")
    assert (lib.root / material.stored_path).exists()
    assert material.file_md5 == item.file_md5
    assert material.subject_name == "林书言"
    assert material.fields["award_grade"] == "二等奖"
    assert not (lib.root / item.staging_path).exists()
    assert review.get_review(lib, item.id).status == "archived"

    wb = load_workbook(lib.ledger_path, data_only=False)
    ws = wb["全量业绩总台账"]
    assert ws.cell(row=5, column=4).value == "校级教学能力比赛二等奖证书"
    assert ws.cell(row=5, column=15).hyperlink is not None
    assert ws.cell(row=5, column=15).hyperlink.target.startswith("file:")
    wb.close()

    dup = _upload_txt(lib, "copy_of_certificate.txt", text)
    assert dup["status"] == "duplicate_archived"
    assert dup["material_id"] == material.id
    assert len(materials.list_materials(lib)) == 1


def test_missing_effective_date_and_ownership_guard(configured_lib: Library) -> None:
    lib = configured_lib
    res = _upload_txt(lib, "荣誉证书.txt", "荣誉证书\n林书言 老师荣获二等奖。\n")
    item = res["review"]
    payload = MaterialPayload.from_proposal(item.proposal, ownership="own")
    payload.effective_date = None
    with pytest.raises(ValidationError):
        archive.archive_review(lib, item.id, payload)
    assert review.get_review(lib, item.id).status == "pending"
    payload2 = MaterialPayload.from_proposal(item.proposal, ownership="uncertain", overrides={"effective_date": "2026-01-01"})
    with pytest.raises(OwnershipError):
        archive.archive_review(lib, item.id, payload2)
    archive.reject_review(lib, item.id, "测试拒绝")
    assert review.get_review(lib, item.id).status == "rejected"
    assert not (lib.root / item.staging_path).exists()
    assert materials.list_materials(lib) == []


def test_other_material_quarantined_and_restored(configured_lib: Library) -> None:
    lib = configured_lib
    res = _upload_txt(lib, "2026-03-12_沈知远教学能力比赛获奖证书.txt", "荣誉证书\n沈知远 老师荣获一等奖。\n获奖时间：2026-03-12\n")
    assert res["status"] == "quarantined"
    review_id = res["review_id"]
    assert materials.list_materials(lib) == []
    qitem = review.get_review(lib, review_id)
    assert qitem.status == "quarantined" and qitem.ownership == "other"
    assert qitem.quarantine_path and (lib.root / qitem.quarantine_path).exists()
    assert not (lib.root / qitem.staging_path).exists()
    assert list(lib.quarantine_dir.glob("*.txt"))
    restored = archive.restore_quarantined_review(lib, review_id)
    assert restored.status == "pending" and restored.ownership == "uncertain"
    qpath = lib.root / qitem.quarantine_path
    assert not qpath.exists()
    payload = MaterialPayload.from_proposal(
        restored.proposal,
        ownership="own",
        overrides={"category": "01", "title": "误隔离恢复测试材料", "effective_date": "2026-01-01"},
    )
    m = archive.archive_review(lib, review_id, payload)
    assert m.category == "01"


def test_bulk_archive_only_explicit_own(configured_lib: Library) -> None:
    lib = configured_lib
    r1 = _upload_txt(lib, "2026-01-10_教学获奖证书.txt", "林书言 老师荣获2026年教学比赛二等奖。\n获奖时间：2026-01-10\n")
    r2 = _upload_txt(lib, "2026-01-11_优秀教师荣誉证书.txt", "林书言 老师获评优秀教师。\n获奖时间：2026-01-11\n")
    r3 = _upload_txt(lib, "无姓名证书.txt", "荣誉证书\n某老师荣获二等奖。\n")
    assert r3["status"] == "created" and r3["review"].ownership == "uncertain"
    result = archive.archive_recommended_bulk(lib, [r1["review_id"], r2["review_id"], r3["review_id"], 99999])
    assert len(result["archived"]) == 2
    skipped = {s["id"]: s for s in result["skipped"]}
    assert r3["review_id"] in skipped
    assert 99999 in skipped
    assert review.get_review(lib, r3["review_id"]).status == "pending"


def test_claim_update_relocate_delete_and_ledger(configured_lib: Library) -> None:
    lib = configured_lib
    res = _upload_txt(
        lib,
        "2026-04-25_校级教学能力比赛二等奖证书.txt",
        "荣誉证书\n林书言 老师荣获二等奖。\n获奖时间：2026-04-25\n",
    )
    m = _archive_own(lib, res["review_id"])
    old_path = lib.root / m.stored_path
    assert old_path.exists()

    view = materials.annual_view(lib, "2026-01-01", "2026-12-31")
    assert [x.id for x in view["eligible"]] == [m.id]
    claim = archive.claim_materials(lib, [m.id], "2026年度业绩已报")
    assert claim["newly_claimed"] == 1
    view2 = materials.annual_view(lib, "2026-01-01", "2026-12-31")
    assert view2["eligible"] == [] and [x.id for x in view2["locked"]] == [m.id]
    assert archive.claim_materials(lib, [m.id], "2026年度业绩已报")["already_same"] == 1
    assert [x.id for x in materials.title_materials(lib)] == [m.id]
    assert archive.unclaim_materials(lib, [m.id]) == 1
    assert materials.annual_view(lib, "2026-01-01", "2026-12-31")["eligible"][0].id == m.id

    payload = MaterialPayload(
        category="03",
        title="课堂教学工作量及教学业绩证明",
        effective_date="2026-04-26",
        start_date="2026-02-01",
        end_date="2026-06-30",
        scenarios=["年度业绩", "职称评聘"],
        score_or_amount=96,
        amount_unit="课时",
        fields={"performance_level": "优秀"},
        notes="修订测试",
        tags=["教学"],
        ownership="own",
        subject_name="林书言",
        ownership_evidence="人工确认",
        confidence=0.95,
    )
    updated = archive.update_material(lib, m.id, payload)
    new_path = lib.root / updated.stored_path
    assert updated.category == "03"
    assert new_path.exists() and new_path.name.startswith("2026-04-26_")
    assert not old_path.exists()
    assert updated.standard_name == new_path.name
    assert updated.file_md5 == m.file_md5
    assert updated.notes == "修订测试"

    recycled = archive.delete_material(lib, m.id)
    assert recycled is not None and recycled.exists() and recycled.parent == lib.recycle_bin_dir
    assert not new_path.exists()
    assert materials.get_material(lib, m.id) is None
    wb = load_workbook(lib.ledger_path)
    assert wb["全量业绩总台账"].max_row == 5
    wb.close()


def test_filename_helpers_safety() -> None:
    assert archive_filename("2026-04-25", "  校级:比赛/证书?  ", "a.pdf") == "2026-04-25_校级_比赛_证书_.pdf"
    assert normalize_title("2026-04-25_证书.pdf", "x.txt") == "证书"
    assert safe_filename("CON") == "_CON"
    assert "/" not in safe_filename("a/b\\c:d*e?f")
    assert safe_filename("  ", default="x") == "x"
    assert normalize_title("2026年4月25日 科研获奖", "") == "科研获奖"
