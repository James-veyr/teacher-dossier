"""历史盘漏斗扫描、定时调度与后台运行时测试。

全部使用 tests/conftest.py 的临时材料库 ``lib``；扫描目录位于同一 tmp_path 下，
不接触正式材料库、不访问外网。除显式标注的盲盒图片 OCR 用例外，OCR 均为本地真实
RapidOCR；AI 调用通过 monkeypatch 替换为进程内假实现。
"""

from __future__ import annotations

import builtins
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from apscheduler.triggers.cron import CronTrigger

from app.config import PROJECT_ROOT
from app.constants import TIMEZONE_NAME
from app.db import session
from app.errors import ScannerError, ValidationError
from app.models import MaterialPayload
from app.services import (
    ai as ai_service,
    archive,
    events,
    inbox,
    ocr as ocr_service,
    profiles,
    review,
    runtime,
    scanner,
    scheduler,
    settings,
)
from app.utils import TZ, hash_file

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# --------------------------------------------------------------------------- #
# 夹具 / 工具
# --------------------------------------------------------------------------- #
def _stop_background() -> None:
    for fn in (runtime.shutdown_runtime, scheduler.stop_scheduler, inbox.stop_inbox_watcher):
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass


@pytest.fixture(autouse=True)
def _clean_background():
    _stop_background()
    yield
    _stop_background()


def _use_profile(lib, name: str = "张三", excludes: tuple[str, ...] = ("沈知远", "顾清和", "陆嘉禾")):
    active = profiles.get_active_profile(lib)
    return profiles.save_profile(
        lib,
        {"label": "测试画像", "name": name, "exclude_names": list(excludes)},
        profile_id=active.id,
        make_active=True,
    )


def _configure(lib, whitelist, **overrides):
    """保存 funnel 配置：默认放开大小/时间限制，whitelist 接受单路径或路径列表。"""
    if isinstance(whitelist, (str, Path)):
        whitelist = [str(whitelist)]
    cfg = {
        "whitelist": [str(x) for x in whitelist],
        "blacklist": [],
        "min_size_kb": 0,
        "max_size_mb": 10,
        "copy_other_to_quarantine": False,
        "max_ai_candidates": 60,
        "schedule_enabled": False,
    }
    cfg.update(overrides)
    return settings.save_funnel_settings(lib, cfg)


def _write(path: Path, text: str = "", *, mtime: datetime | None = None, pad: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8") + b" " * pad
    path.write_bytes(data)
    if mtime is not None:
        ts = mtime.timestamp()
        os.utime(path, (ts, ts))
    return path


def _run(lib, scope: str = "incremental", **kwargs):
    job = scanner.create_scan_job(lib, scope=scope, triggered_by="test", **kwargs)
    return scanner.run_scan_job(lib, job.id)


def _reviews(lib):
    return review.list_reviews(lib, status=None)


def _scanned_map(lib) -> dict[str, dict]:
    with session(lib) as con:
        rows = con.execute("SELECT * FROM scanned_files").fetchall()
    return {str(r["path"]): dict(r) for r in rows}


def _heartbeat(lib, service: str):
    return runtime.get_heartbeat(lib, service)


def _count_materials(lib) -> int:
    with session(lib) as con:
        return int(con.execute("SELECT COUNT(*) FROM materials").fetchone()[0])


# --------------------------------------------------------------------------- #
# 1) 路径白/黑名单、默认跳过目录、材料库内部目录
# --------------------------------------------------------------------------- #
def test_path_rules_whitelist_blacklist_skip_dirs_and_library_internals(lib, tmp_path):
    _use_profile(lib)
    work = tmp_path / "work"
    a = _write(work / "ok" / "张三_2024年度考核登记表.txt", "张三 2024年度考核登记表 2024年12月31日 优秀")
    b = _write(work / "sub" / "张三_继续教育证明.txt", "张三 继续教育 培训证书 40学时 2024年6月30日")
    # 以下文件全部不应进入 scanned_files
    _write(work / "black_dir" / "张三_职称证书.txt", "张三 职称证书 2024年6月30日")
    extra_black_file = _write(work / "张三_skip_by_file.txt", "张三 职称证书 2024年6月30日")
    glob_black = _write(work / "范本_张三_职称.txt", "张三 职称证书 2024年6月30日")
    _write(work / "node_modules" / "张三_项目.txt", "张三 项目 2024年")
    _write(work / "venv" / "张三_论文.txt", "张三 论文 2024年")
    _write(work / ".git" / "张三_证书.txt", "张三 证书 2024年")
    _write(work / "~$张三_职称.docx", "临时文件")
    _write(work / "张三_证书.tmp", "半成品")
    # 材料库内部：收件箱与底库目录即使命中关键词也不能被历史盘扫描
    inbox_file = _write(lib.inbox_dir / "张三_收件箱证书.txt", "张三 职称证书 2024年6月30日")
    lib_archive = _write(lib.category_dir("08") / "2024-06-30_张三_底库荣誉.txt", "张三 荣誉证书")

    _configure(
        lib,
        [str(tmp_path)],  # 白名单覆盖整个 tmp_path（lib 嵌套其中，应被自动剪枝）
        blacklist=[str(work / "black_dir"), str(extra_black_file), str(work / "范本*")],
    )
    job = _run(lib)

    assert job.status == "completed", job.error
    assert job.mode == "manual" and job.scope == "incremental" and job.triggered_by == "test"
    assert job.progress == 1.0 and job.stage == "已完成" and job.finished_at
    assert job.started_at and job.error == ""
    assert scanner.count_running(lib) == 0

    stats = job.stats
    assert stats["scanned"] == 2
    assert stats["eligible"] == 2
    assert stats["filename_hits"] == 2
    assert stats["ocr_attempted"] == 0
    assert stats["candidates"] == 2
    assert stats["analyzed"] == 2
    assert stats["review_created"] == 2
    assert stats["errors"] == 0
    assert stats["warnings"] == []

    rows = _scanned_map(lib)
    assert set(rows) == {str(a), str(b)}
    assert rows[str(a)]["decision"] == "review"
    assert rows[str(b)]["decision"] == "review"

    reviews = _reviews(lib)
    assert {r.original_name for r in reviews} == {a.name, b.name}
    for r in reviews:
        assert r.status == "pending"
        assert r.source_type == "scan"
        assert r.source_ref == str(job.id)
        assert Path(r.source_path).is_absolute()
        assert r.source_path in {str(a), str(b)}
        assert r.staging_path == ""  # 扫描候选直接引用原件，不复制进 staging
        assert r.ownership == "own"
    assert _count_materials(lib) == 0
    # 原件保持不变（只读扫描）
    assert a.exists() and b.exists()
    assert inbox_file.exists() and lib_archive.exists()

    # 审计：开始 + 完成
    evs = events.list_events(lib, limit=50)
    assert any(e["kind"] == "scan" and "开始历史盘扫描" in e["title"] for e in evs)
    assert any(e["kind"] == "scan" and "历史盘扫描完成" in e["title"] for e in evs)


def test_empty_whitelist_completes_with_warning(lib, tmp_path):
    _use_profile(lib)
    _configure(lib, [])
    job = _run(lib)
    assert job.status == "completed"
    assert job.stats["scanned"] == 0 and job.stats["candidates"] == 0
    assert job.stats["warnings"], "空 whitelist 应提示未配置白名单"
    assert "白名单" in job.stats["warnings"][0]
    assert _reviews(lib) == []


# --------------------------------------------------------------------------- #
# 2) 格式 / 大小 / 修改时间过滤
# --------------------------------------------------------------------------- #
def test_filter_by_extension_size_and_modified_time(lib, tmp_path):
    _use_profile(lib)
    work = tmp_path / "filter_work"
    in_range = datetime(2024, 6, 15, 12, 0, tzinfo=TZ)
    too_old = datetime(2024, 5, 31, 12, 0, tzinfo=TZ)
    too_new = datetime(2024, 7, 2, 12, 0, tzinfo=TZ)

    ok = _write(work / "张三_2024年度考核登记表.txt", "张三 2024年度考核登记表 2024年12月31日 合格", mtime=in_range, pad=2048)
    ext_bad = _write(work / "张三_旧版证书.doc", "张三 证书", mtime=in_range, pad=2048)
    small = _write(work / "张三_太小.txt", "张三 年度考核 2024", mtime=in_range, pad=100)
    big = _write(work / "张三_太大.txt", "张三 年度考核 2024", mtime=in_range, pad=1024 * 1024)
    old = _write(work / "张三_太旧.txt", "张三 年度考核 2024", mtime=too_old, pad=2048)
    new = _write(work / "张三_太新.txt", "张三 年度考核 2024", mtime=too_new, pad=2048)

    _configure(
        lib,
        [str(work)],
        min_size_kb=1,
        max_size_mb=1,
        modified_after="2024-06-01",
        modified_before="2024-07-01",
    )
    job = _run(lib)

    assert job.status == "completed", job.error
    stats = job.stats
    assert stats["scanned"] == 6
    assert stats["eligible"] == 1
    assert stats["skipped_filtered"] == 5
    assert stats["filename_hits"] == 1
    assert stats["ocr_attempted"] == 0 and stats["ocr_hits"] == 0
    assert stats["candidates"] == 1
    assert stats["review_created"] == 1
    assert stats["errors"] == 0

    rows = _scanned_map(lib)
    assert rows[str(ok)]["decision"] == "review"
    for p in (ext_bad, small, big, old, new):
        assert rows[str(p)]["decision"] == "filtered", p.name
        assert rows[str(p)]["reason"]
    assert "扩展名" in rows[str(ext_bad)]["reason"]
    assert "KB" in rows[str(small)]["reason"] or "下限" in rows[str(small)]["reason"]
    assert "MB" in rows[str(big)]["reason"] or "上限" in rows[str(big)]["reason"]
    assert "早于" in rows[str(old)]["reason"]
    assert "晚于" in rows[str(new)]["reason"]
    assert {r.original_name for r in _reviews(lib)} == {ok.name}


# --------------------------------------------------------------------------- #
# 3) 增量 / 全量 / 已归档 / 已拒绝 / MD5 去重 / 只复制归档
# --------------------------------------------------------------------------- #
def test_incremental_full_rescan_archive_reject_and_md5_dedupe(lib, tmp_path):
    _use_profile(lib)
    work = tmp_path / "inc_work"
    a = _write(work / "张三_2024-06-30_年度考核登记表.txt", "张三 2024年度考核登记表 2024年12月31日 优秀")
    b = _write(work / "普通通知.txt", "这是一份普通通知，没有命中关键词。")

    _configure(lib, [str(work)])

    # ---- 第 1 次增量：A 文件名命中、B 首页文字未命中 ----
    job1 = _run(lib)
    assert job1.status == "completed", job1.error
    st = job1.stats
    assert (st["scanned"], st["eligible"], st["filename_hits"], st["ocr_attempted"], st["ocr_hits"]) == (2, 2, 1, 1, 0)
    assert (st["candidates"], st["analyzed"], st["review_created"], st["skipped_no_match"]) == (1, 1, 1, 1)
    assert st["errors"] == 0
    rows = _scanned_map(lib)
    assert rows[str(a)]["decision"] == "review"
    assert rows[str(b)]["decision"] == "no_match"
    reviews = _reviews(lib)
    assert [r.original_name for r in reviews] == [a.name]

    # ---- 第 2 次增量：同路径同 size+mtime → 全部 skipped_unchanged ----
    job2 = _run(lib)
    assert job2.status == "completed"
    st = job2.stats
    assert st["scanned"] == 2 and st["skipped_unchanged"] == 2
    assert st["eligible"] == 0 and st["ocr_attempted"] == 0 and st["candidates"] == 0
    assert st["review_created"] == 0
    assert len(_reviews(lib)) == 1

    # ---- 修改 B（内容 + mtime）：下一次增量只重新评估 B ----
    b_text = "继续教育 培训证书 特发此证 40学时 2024年6月30日"
    _write(b, b_text, mtime=datetime.now(TZ) + timedelta(seconds=30))
    job3 = _run(lib)
    st = job3.stats
    assert st["scanned"] == 2 and st["skipped_unchanged"] == 1
    assert st["eligible"] == 1 and st["ocr_attempted"] == 1 and st["ocr_hits"] >= 1
    assert st["filename_hits"] == 0 and st["candidates"] == 1 and st["review_created"] == 1
    assert st["errors"] == 0
    reviews = _reviews(lib)
    assert {r.original_name for r in reviews} == {a.name, b.name}
    b_review = next(r for r in reviews if r.original_name == b.name)
    assert b_review.ownership == "uncertain"  # 无明确姓名 → 待人工确认

    # ---- 全量重扫：不按 unchanged 跳过，但待复核 MD5 不重复入队 ----
    job4 = _run(lib, scope="full")
    st = job4.stats
    assert st["scanned"] == 2
    assert st["skipped_unchanged"] == 0
    assert st["eligible"] == 2
    assert st["skipped_duplicate"] == 2
    assert st["candidates"] == 0 and st["review_created"] == 0 and st["ocr_attempted"] == 0
    assert len(_reviews(lib)) == 2
    rows = _scanned_map(lib)
    assert rows[str(a)]["decision"] == "review"
    assert rows[str(b)]["decision"] == "review"
    # 全量重扫不会重复创建 review
    assert len(_reviews(lib)) == 2

    # ---- 人工确认归档 A：复制进底库、原件仍在、scanned_files 标记 archived ----
    a_review = next(r for r in _reviews(lib) if r.original_name == a.name and r.status == "pending")
    a_before = a.read_bytes()
    material = archive.archive_review(
        lib, a_review.id, MaterialPayload.from_proposal(a_review.proposal, ownership="own")
    )
    stored = lib.root / material.stored_path
    assert stored.exists() and stored.read_bytes() == a_before
    assert a.exists() and a.read_bytes() == a_before  # 原件绝不移动/修改
    assert material.source == "scan" and Path(material.source_path) == a
    assert _scanned_map(lib)[str(a)]["decision"] == "archived"

    # ---- 人工拒绝 B ----
    b_review = next(r for r in _reviews(lib) if r.original_name == b.name and r.status == "pending")
    archive.reject_review(lib, b_review.id, "测试拒绝")
    assert _scanned_map(lib)[str(b)]["decision"] == "rejected"

    # ---- 新增与 A 同 MD5 的副本：全量重扫对已归档/已拒绝路径不重复入队，对副本按 MD5 跳过 ----
    c = _write(work / "副本" / "张三_考核_副本.txt", "张三 2024年度考核登记表 2024年12月31日 优秀")
    assert hash_file(c) == hash_file(a)
    job5 = _run(lib, scope="full")
    st = job5.stats
    assert st["scanned"] == 3
    assert st["eligible"] == 1  # 仅副本进入规则过滤；已归档/已拒绝路径在保护检查即跳过
    assert st["skipped_protected"] == 2
    assert st["skipped_archived"] == 1 and st["skipped_rejected"] == 1
    assert st["skipped_duplicate"] == 1
    assert st["candidates"] == 0 and st["review_created"] == 0
    rows = _scanned_map(lib)
    assert rows[str(c)]["decision"] == "duplicate"
    assert "MD5" in rows[str(c)]["reason"]
    assert rows[str(a)]["decision"] == "archived"
    assert rows[str(b)]["decision"] == "rejected"
    assert len(_reviews(lib)) == 2

    # 全量扫描也绝不把已拒绝/已归档文件重新入队（哪怕内容又变了）
    _write(b, "张三 继续教育 新内容 2024年6月30日", mtime=datetime.now(TZ) + timedelta(seconds=60))
    job6 = _run(lib, scope="full")
    st = job6.stats
    assert st["skipped_archived"] == 1 and st["skipped_rejected"] == 1
    assert st["review_created"] == 0
    assert _scanned_map(lib)[str(b)]["decision"] == "rejected"

    # 任务列表 / job_to_dict / 日志路径
    jobs = scanner.list_jobs(lib)
    assert [j.id for j in jobs] == [6, 5, 4, 3, 2, 1]
    assert [j.id for j in scanner.list_jobs(lib, limit=2)] == [6, 5]
    assert all(j.status == "completed" for j in scanner.list_jobs(lib, limit=10, status="completed"))
    assert scanner.list_jobs(lib, limit=10, status="failed") == []
    assert scanner.get_job(lib, 999999) is None
    d = scanner.job_to_dict(job1)
    assert d["status_label"] == "已完成" and d["progress_percent"] == 100.0
    assert d["stats"]["scanned"] == 2
    assert scanner.scan_log_path(lib, 7) == lib.logs_dir / "scan_job_7.log"


def test_same_content_in_one_job_deduped_by_md5(lib, tmp_path):
    _use_profile(lib)
    work = tmp_path / "dup_work"
    a = _write(work / "a_张三_年度考核表.txt", "张三 年度考核登记表 2024年12月31日")
    b = _write(work / "b_张三_年度考核表_副本.txt", "张三 年度考核登记表 2024年12月31日")
    assert hash_file(a) == hash_file(b)
    _configure(lib, [str(work)])
    job = _run(lib)
    st = job.stats
    assert st["scanned"] == 2 and st["eligible"] == 2
    assert st["filename_hits"] == 1 and st["candidates"] == 1
    assert st["skipped_duplicate"] == 1 and st["review_created"] == 1
    assert st["errors"] == 0
    rows = _scanned_map(lib)
    assert rows[str(a)]["decision"] == "review"
    assert rows[str(b)]["decision"] == "duplicate"
    assert "本次任务" in rows[str(b)]["reason"]
    assert len(_reviews(lib)) == 1


# --------------------------------------------------------------------------- #
# 4) 盲盒图片 OCR 命中 / 文本 PDF 首页强特征词
# --------------------------------------------------------------------------- #
def _chinese_font_path() -> Path | None:
    for name in ("simhei.ttf", "msyh.ttc", "simsun.ttc", "Deng.ttf"):
        p = Path(r"C:\Windows\Fonts") / name
        if p.exists():
            return p
    return None


def _make_certificate_image(path: Path) -> None:
    if not ocr_service.ocr_available():
        pytest.skip("rapidocr-onnxruntime 不可用，跳过真实 OCR 用例")
    font_path = _chinese_font_path()
    if font_path is None:
        pytest.skip("系统缺少中文字体，无法生成 OCR 测试图片")
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1000, 700), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(font_path), 52)
    draw.text((70, 90), "荣誉证书", fill="black", font=font)
    draw.text((70, 220), "兹授予张三同志优秀教师荣誉称号", fill="black", font=font)
    draw.text((70, 340), "特发此证", fill="black", font=font)
    draw.text((70, 460), "二〇二四年九月", fill="black", font=font)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    img.close()


def test_blind_image_ocr_hit_creates_review(lib, tmp_path):
    """文件名是 IMG_xxx 盲盒，文件名不命中；靠真实 RapidOCR 首页强特征词入池并主体判定为本人。"""
    _use_profile(lib)
    work = tmp_path / "ocr_work"
    img = work / "IMG_20240901_0001.png"
    _make_certificate_image(img)
    assert img.stat().st_size >= 30 * 1024, "生成图片应达到默认 30KB 下限"

    _configure(lib, [str(work)], min_size_kb=30)
    job = _run(lib)
    assert job.status == "completed", job.error
    st = job.stats
    assert st["scanned"] == 1 and st["eligible"] == 1
    assert st["filename_hits"] == 0
    assert st["ocr_attempted"] == 1 and st["ocr_hits"] == 1
    assert st["ocr_errors"] == 0
    assert st["candidates"] == 1 and st["analyzed"] == 1 and st["review_created"] == 1
    assert st["errors"] == 0

    reviews = _reviews(lib)
    assert len(reviews) == 1
    r = reviews[0]
    assert r.original_name == img.name
    assert r.source_type == "scan" and r.source_ref == str(job.id)
    assert r.status == "pending" and r.ownership == "own"
    assert r.subject_name == "张三"
    assert "荣誉证书" in str(r.proposal.get("source_excerpt") or "") or "特发此证" in str(
        r.proposal.get("source_excerpt") or ""
    )
    assert img.exists()  # 不移动原件
    assert _scanned_map(lib)[str(img)]["decision"] == "review"
    assert _count_materials(lib) == 0


def test_text_pdf_first_page_strong_keywords_hit(lib, tmp_path):
    """通用文件名 文档.pdf：电子版 PDF 首页文字命中强特征词 → 候选，无需 OCR。"""
    _use_profile(lib)
    pymupdf = pytest.importorskip("pymupdf")
    work = tmp_path / "pdf_work"
    pdf = work / "文档.pdf"
    work.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    lines = [
        "荣誉证书",
        "兹授予张三同志优秀教师荣誉称号。",
        "张三同志在2024年度教育教学工作中成绩突出，特发此证。",
        "希望珍惜荣誉，再接再厉，继续发挥模范带头作用。",
        "2024年9月30日",
        "浙江工商职业技术学院",
    ]
    y = 80
    for idx, line in enumerate(lines):
        page.insert_text((60, y), line, fontname="china-s", fontsize=24 if idx == 0 else 13)
        y += 46
    doc.save(str(pdf))
    doc.close()

    _configure(lib, [str(work)])
    job = _run(lib)
    assert job.status == "completed", job.error
    st = job.stats
    assert st["scanned"] == 1 and st["eligible"] == 1
    assert st["filename_hits"] == 0
    assert st["ocr_attempted"] == 1 and st["ocr_hits"] == 1
    assert st["candidates"] == 1 and st["review_created"] == 1 and st["errors"] == 0
    r = _reviews(lib)[0]
    assert r.original_name == pdf.name
    assert r.ownership == "own" and r.subject_name == "张三"
    assert pdf.exists()


# --------------------------------------------------------------------------- #
# 5) 主体隔离：非本人复制隔离 / 丢弃，绝不入底库、绝不移动原件
# --------------------------------------------------------------------------- #
def test_other_owned_copied_to_quarantine_then_never_requeued(lib, tmp_path):
    _use_profile(lib)
    work = tmp_path / "other_work"
    other = _write(work / "沈知远_荣誉证书.txt", "沈知远 荣获 优秀教师 荣誉称号 特发此证 2024年9月30日 一等奖")
    own = _write(work / "张三_与沈知远合作项目.txt", "张三 沈知远 合作项目 2024年6月30日 结题")
    other_before = other.read_bytes()
    other_stat = other.stat()

    _configure(lib, [str(work)], copy_other_to_quarantine=True)
    job = _run(lib)
    assert job.status == "completed", job.error
    st = job.stats
    assert st["scanned"] == 2 and st["candidates"] == 2 and st["analyzed"] == 2
    assert st["review_created"] == 1
    assert st["quarantined"] == 1
    assert st["quarantined_copied"] == 1 and st["quarantined_dropped"] == 0
    assert st["errors"] == 0

    # 他人文件：无 review、无 material；隔离区有副本；原件仍在且字节/mtime 不变
    assert other.exists() and other.read_bytes() == other_before
    assert other.stat().st_mtime_ns == other_stat.st_mtime_ns
    reviews = _reviews(lib)
    assert [r.original_name for r in reviews] == [own.name], "明确属于他人的文件不应生成 review_items"
    assert _count_materials(lib) == 0
    qfiles = [p for p in lib.quarantine_dir.iterdir() if p.is_file()]
    assert [p.name for p in qfiles] == [other.name]
    assert qfiles[0].read_bytes() == other_before
    rows = _scanned_map(lib)
    assert rows[str(other)]["decision"] == "quarantined"
    assert "隔离区" in rows[str(other)]["reason"]
    assert rows[str(own)]["decision"] == "review"
    assert any(e["kind"] == "quarantine" and "扫描隔离" in e["title"] for e in events.list_events(lib, limit=50))

    # 全量重扫：已隔离路径不再入队、隔离区不会多出重复副本
    job2 = _run(lib, scope="full")
    st2 = job2.stats
    assert st2["skipped_protected"] == 1 and st2["skipped_quarantined"] == 1
    assert st2["skipped_duplicate"] == 1  # 本人文件已有 pending review
    assert st2["candidates"] == 0 and st2["review_created"] == 0 and st2["quarantined"] == 0
    assert [p.name for p in lib.quarantine_dir.iterdir() if p.is_file()] == [other.name]
    assert len(_reviews(lib)) == 1
    assert _count_materials(lib) == 0


def test_other_owned_dropped_without_copy_when_disabled(lib, tmp_path):
    _use_profile(lib)
    work = tmp_path / "drop_work"
    other = _write(work / "沈知远_荣誉证书.txt", "沈知远 荣获 优秀教师 荣誉称号 特发此证 2024年9月30日 一等奖")
    before = other.read_bytes()

    _configure(lib, [str(work)], copy_other_to_quarantine=False)
    job = _run(lib)
    assert job.status == "completed", job.error
    st = job.stats
    assert st["quarantined"] == 1
    assert st["quarantined_dropped"] == 1 and st["quarantined_copied"] == 0
    assert st["review_created"] == 0 and st["candidates"] == 1
    assert _reviews(lib) == []
    assert _count_materials(lib) == 0
    # 不复制、不移动原件
    assert other.exists() and other.read_bytes() == before
    assert [p for p in lib.quarantine_dir.iterdir() if p.is_file()] == []
    row = _scanned_map(lib)[str(other)]
    assert row["decision"] == "quarantined"
    assert "未复制" in row["reason"]

    # 全量重扫仍跳过
    job2 = _run(lib, scope="full")
    assert job2.stats["skipped_protected"] == 1 and job2.stats["skipped_quarantined"] == 1
    assert job2.stats["quarantined"] == 0 and _reviews(lib) == []


# --------------------------------------------------------------------------- #
# 6) AI 预算限制与异常降级
# --------------------------------------------------------------------------- #
def _enable_ai(lib, monkeypatch, *, max_ai_candidates: int = 60):
    monkeypatch.delenv("MATERIAL_HUB_AI_KEY", raising=False)
    settings.save_ai_settings(
        lib,
        {
            "enabled": True,
            "provider": "custom",
            "base_url": "https://ai.invalid/v1",
            "text_model": "fake-text",
            "vision_model": "fake-vision",
            "timeout_seconds": 10,
            "max_retries": 0,
        },
        api_key="sk-test-fake",
    )
    assert settings.get_ai_settings(lib).configured


_FAKE_AI_RAW = {
    "category": "12",
    "title": "AI识别年度考核登记表",
    "ownership": "own",
    "subject_name": "张三",
    "ownership_evidence": "AI 命中目标申报人",
    "confidence": 0.93,
    "effective_date": "2024-12-31",
    "fields": {"assessment_year": "2024"},
    "reasoning": "假模型测试返回",
}


def test_ai_calls_limited_by_max_ai_candidates(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    work = tmp_path / "ai_work"
    names = ["a_张三_年度考核表.txt", "b_张三_继续教育证明.txt", "c_张三_职称证书.txt"]
    for idx, name in enumerate(names):
        _write(work / name, f"张三 相关证明材料 2024年12月31日 编号{idx}")

    _enable_ai(lib, monkeypatch)
    _configure(lib, [str(work)], max_ai_candidates=1)

    calls: list[str] = []

    def fake_analyze(ai_settings, content, profile, *, client=None):
        calls.append(content.filename)
        return dict(_FAKE_AI_RAW)

    monkeypatch.setattr(ai_service, "analyze_with_ai", fake_analyze)
    job = _run(lib)
    assert job.status == "completed", job.error
    st = job.stats
    assert st["candidates"] == 3 and st["analyzed"] == 3 and st["review_created"] == 3
    assert st["ai_calls"] == 1 and st["ai_ok"] == 1
    assert st["ai_budget_skipped"] == 2 and st["ai_degraded"] == 0
    assert st["errors"] == 0
    assert len(calls) == 1, "超过 max_ai_candidates 的候选不应再调用大模型"
    titles = {r.original_name: r.proposal.get("title") for r in _reviews(lib)}
    assert sum(1 for t in titles.values() if t == "AI识别年度考核登记表") == 1
    assert len(titles) == 3


def test_ai_failure_degrades_to_local_rules(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    work = tmp_path / "ai_fail_work"
    _write(work / "a_张三_年度考核表.txt", "张三 年度考核登记表 2024年12月31日 优秀")
    _write(work / "b_张三_继续教育证明.txt", "张三 继续教育 培训证书 40学时 2024年6月30日")
    _enable_ai(lib, monkeypatch)
    _configure(lib, [str(work)], max_ai_candidates=5)

    calls: list[str] = []

    def broken_analyze(ai_settings, content, profile, *, client=None):
        calls.append(content.filename)
        raise RuntimeError("模拟 AI 超时")

    monkeypatch.setattr(ai_service, "analyze_with_ai", broken_analyze)
    job = _run(lib)
    assert job.status == "completed", job.error
    st = job.stats
    assert st["ai_calls"] == 2 and st["ai_ok"] == 0 and st["ai_degraded"] == 2
    assert st["analyzed"] == 2 and st["review_created"] == 2
    assert st["errors"] == 0
    assert len(calls) == 2
    assert any("降级" in w for w in st["warnings"])
    reviews = _reviews(lib)
    assert len(reviews) == 2
    for r in reviews:
        parser = r.proposal.get("parser") or {}
        assert parser.get("engine") == "local" and parser.get("ai_used") is False
        assert "模拟 AI 超时" in str(parser.get("ai_error") or "")
        assert r.ownership == "own"  # 本地姓名规则仍生效


# --------------------------------------------------------------------------- #
# 7) 取消 / 单文件错误 / 致命错误 / 并发与启动
# --------------------------------------------------------------------------- #
def test_cancel_running_job_stops_before_committing_current_candidate(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    work = tmp_path / "cancel_work"
    _write(work / "a_张三_年度考核登记表.txt", "张三 年度考核登记表 2024年12月31日 优秀")
    _write(work / "b_张三_继续教育证明.txt", "张三 继续教育 培训证书 40学时 2024年6月30日")
    _configure(lib, [str(work)])

    job = scanner.create_scan_job(lib, triggered_by="test")
    original_analyze = scanner.analyze_path
    calls = {"n": 0}

    def cancelling_analyze(*args, **kwargs):
        result = original_analyze(*args, **kwargs)
        calls["n"] += 1
        if calls["n"] == 2:
            scanner.request_cancel(lib, job.id)  # 在第 2 个候选识别期间请求取消
        return result

    monkeypatch.setattr(scanner, "analyze_path", cancelling_analyze)
    final = scanner.run_scan_job(lib, job.id)

    assert final.status == "cancelled"
    assert final.stage == "已取消" and final.finished_at
    assert final.error == ""
    assert final.stats["candidates"] == 2
    assert final.stats["analyzed"] == 2
    assert final.stats["review_created"] == 1
    assert calls["n"] == 2, "取消后不应继续分析后续候选"
    reviews = _reviews(lib)
    assert len(reviews) == 1 and reviews[0].original_name == "a_张三_年度考核登记表.txt"
    assert scanner.count_running(lib) == 0
    # 已取消任务再次调用不重复执行
    again = scanner.run_scan_job(lib, job.id)
    assert again.status == "cancelled" and len(_reviews(lib)) == 1


def test_analysis_error_recorded_and_retried_after_fix(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    work = tmp_path / "err_work"
    a = _write(work / "a_张三_年度考核登记表.txt", "张三 年度考核登记表 2024年12月31日 优秀")
    b = _write(work / "b_张三_继续教育证明.txt", "张三 继续教育 培训证书 40学时 2024年6月30日")
    _configure(lib, [str(work)])

    original_analyze = scanner.analyze_path

    def flaky_analyze(*args, **kwargs):
        path = Path(args[1])
        if path.name == b.name:
            raise RuntimeError("模拟解析失败")
        return original_analyze(*args, **kwargs)

    monkeypatch.setattr(scanner, "analyze_path", flaky_analyze)
    job = _run(lib)
    assert job.status == "completed"  # 单文件错误不使整个任务失败
    assert job.error == ""
    st = job.stats
    assert st["errors"] == 1 and st["analyzed"] == 1 and st["review_created"] == 1
    assert st["error_samples"] and st["error_samples"][0]["path"] == str(b)
    assert "模拟解析失败" in st["error_samples"][0]["error"]
    rows = _scanned_map(lib)
    assert rows[str(b)]["decision"] == "error"
    assert "模拟解析失败" in rows[str(b)]["reason"]
    assert [r.original_name for r in _reviews(lib)] == [a.name]

    # 修复后再次增量：a 未变跳过；error 记录允许重试 → b 成功入复核
    monkeypatch.setattr(scanner, "analyze_path", original_analyze)
    job2 = _run(lib)
    st = job2.stats
    assert st["errors"] == 0
    assert st["skipped_unchanged"] == 1
    assert st["eligible"] == 1 and st["candidates"] == 1 and st["review_created"] == 1
    assert {r.original_name for r in _reviews(lib)} == {a.name, b.name}


def test_fatal_error_marks_job_failed_and_never_stuck_running(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    work = tmp_path / "fatal_work"
    _write(work / "张三_年度考核表.txt", "张三 年度考核登记表 2024年12月31日")
    _configure(lib, [str(work)])
    job = scanner.create_scan_job(lib, triggered_by="test")

    def boom(_lib):
        raise RuntimeError("配置读取炸了")

    monkeypatch.setattr(scanner, "get_funnel_settings", boom)
    final = scanner.run_scan_job(lib, job.id)

    assert final.status == "failed"
    assert final.stage == "失败"
    assert "配置读取炸了" in final.error
    assert final.finished_at
    assert final.stats["errors"] >= 1
    assert scanner.count_running(lib) == 0
    stored = scanner.get_job(lib, job.id)
    assert stored.status == "failed" and stored.finished_at
    # 失败后不占用并发锁：可以立刻创建新任务
    nxt = scanner.create_scan_job(lib, triggered_by="test")
    assert nxt.status == "queued" and nxt.id != job.id
    scanner.request_cancel(lib, nxt.id)


def test_create_job_guards_concurrency_and_request_cancel_queued(lib, tmp_path):
    _use_profile(lib)
    _configure(lib, [str(tmp_path / "nothing")])
    job = scanner.create_scan_job(lib, triggered_by="test")
    assert job.status == "queued" and job.progress == 0.0
    assert scanner.count_running(lib) == 1
    with pytest.raises(ScannerError) as excinfo:
        scanner.create_scan_job(lib)
    assert f"#{job.id}" in str(excinfo.value) and "正在运行或排队" in str(excinfo.value)

    cancelled = scanner.request_cancel(lib, job.id)
    assert cancelled.status == "cancelled" and cancelled.finished_at and cancelled.stage == "已取消"
    assert scanner.count_running(lib) == 0
    # 已取消任务 run 一下只是原样返回，不会执行
    same = scanner.run_scan_job(lib, job.id)
    assert same.status == "cancelled"
    # 取消后允许新任务
    job2 = scanner.create_scan_job(lib, triggered_by="test")
    assert job2.id != job.id and job2.status == "queued"
    scanner.request_cancel(lib, job2.id)
    assert scanner.request_cancel(lib, job2.id).status == "cancelled"  # 幂等

    with pytest.raises(ValidationError):
        scanner.create_scan_job(lib, scope="bogus")
    with pytest.raises(ValidationError):
        scanner.create_scan_job(lib, mode="bogus")
    with pytest.raises(Exception) as missing:
        scanner.request_cancel(lib, 987654)
    assert "不存在" in str(missing.value)


def test_stale_running_job_is_reaped_before_new_job(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    _configure(lib, [str(tmp_path / "nothing")])
    old = scanner.create_scan_job(lib, triggered_by="test")
    with session(lib) as con:
        con.execute("UPDATE scan_jobs SET status='running', pid=424242, started_at=? WHERE id=?", ("2026-01-01T00:00:00+08:00", old.id))
    monkeypatch.setattr(scanner, "_pid_alive", lambda pid: False)
    new = scanner.create_scan_job(lib, triggered_by="test")
    old_now = scanner.get_job(lib, old.id)
    assert old_now.status == "failed" and "已退出" in old_now.error and old_now.finished_at
    assert new.status == "queued" and new.id != old.id
    assert scanner.count_running(lib) == 1
    scanner.request_cancel(lib, new.id)


def test_stale_queued_jobs_are_reaped(lib, tmp_path, monkeypatch):
    """worker 启动后即崩溃（queued 但 pid 已死）/ 父进程在入队后崩溃（无 pid 且超时）都不应永久占锁。"""
    _use_profile(lib)
    _configure(lib, [str(tmp_path / "nothing")])
    monkeypatch.setattr(scanner, "_pid_alive", lambda pid: False)

    # a) queued 但已写 pid 的进程不存在
    old_pid = scanner.create_scan_job(lib, triggered_by="test")
    with session(lib) as con:
        con.execute("UPDATE scan_jobs SET pid=424243 WHERE id=?", (old_pid.id,))
    new1 = scanner.create_scan_job(lib, triggered_by="test")
    got = scanner.get_job(lib, old_pid.id)
    assert got is not None and got.status == "failed" and "已退出" in got.error and got.finished_at
    assert new1.status == "queued" and new1.id != old_pid.id

    # b) queued、无 pid、created_at 已超过 10 分钟（上次启动中断）
    old_time = (datetime.now(TZ) - timedelta(minutes=30)).isoformat(timespec="seconds")
    with session(lib) as con:
        con.execute(
            "UPDATE scan_jobs SET pid=NULL, created_at=?, updated_at=? WHERE id=?",
            (old_time, old_time, new1.id),
        )
    new2 = scanner.create_scan_job(lib, triggered_by="test")
    got2 = scanner.get_job(lib, new1.id)
    assert got2 is not None and got2.status == "failed" and "排队" in got2.error and got2.finished_at
    assert new2.status == "queued" and new2.id != new1.id
    scanner.request_cancel(lib, new2.id)
    assert scanner.count_running(lib) == 0


def test_start_scan_job_spawns_worker_environment_and_log(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    work = tmp_path / "spawn_work"
    _write(work / "张三_年度考核登记表.txt", "张三 年度考核登记表 2024年12月31日 优秀")
    _configure(lib, [str(work)])

    captured: dict = {}

    class FakeProc:
        pid = 424242

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = dict(kwargs)
        return FakeProc()

    real_popen = scanner.subprocess.Popen
    monkeypatch.setattr(scanner.subprocess, "Popen", fake_popen)
    # 假 Popen 的 PID 并非真实进程；避免 queued 任务被“进程已退出”清理误判（真进程由系统保证）。
    monkeypatch.setattr(scanner, "_pid_alive", lambda pid: True)

    job = scanner.start_scan_job(lib, triggered_by="test")
    assert job.status == "queued" and job.pid == 424242
    assert captured["cmd"] == [sys.executable, "-m", "app.worker", "scan", "--job-id", str(job.id)]
    kwargs = captured["kwargs"]
    assert kwargs["cwd"] == str(PROJECT_ROOT)
    env = kwargs["env"]
    assert env["MATERIAL_HUB_HOME"] == str(lib.root)
    assert env["MATERIAL_HUB_CONFIG_DIR"] == str(lib.config_dir)
    assert env["MATERIAL_HUB_DISABLE_RUNTIME"] == "1"
    assert str(PROJECT_ROOT) in env["PYTHONPATH"]
    log_path = scanner.scan_log_path(lib, job.id)
    assert Path(kwargs["stdout"].name) == log_path
    assert log_path.exists()
    assert "启动任务" in log_path.read_text(encoding="utf-8", errors="replace")
    assert scanner.count_running(lib) == 1

    # 已有活动任务（queued）→ start_scan_job 抛 ScannerError
    with pytest.raises(ScannerError) as excinfo:
        scanner.start_scan_job(lib)
    assert f"#{job.id}" in str(excinfo.value)
    assert scanner.count_running(lib) == 1

    # 用同步入口消费掉这个 queued 任务（不依赖假进程真的去跑）
    final = scanner.run_scan_job(lib, job.id)
    assert final.status == "completed" and final.stats["review_created"] == 1
    assert scanner.count_running(lib) == 0
    # 已完成的 job 不可重复执行
    with pytest.raises(ScannerError):
        scanner.run_scan_job(lib, job.id)

    # 回到真 Popen（本测试后续不需要，但保持 monkeypatch 语义清晰）
    monkeypatch.setattr(scanner.subprocess, "Popen", real_popen)


def test_start_scan_job_spawn_failure_marks_failed(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    work = tmp_path / "spawn_fail_work"
    _write(work / "张三_年度考核登记表.txt", "张三 年度考核登记表")
    _configure(lib, [str(work)])

    def broken_popen(*args, **kwargs):
        raise OSError("找不到可执行文件（模拟）")

    monkeypatch.setattr(scanner.subprocess, "Popen", broken_popen)
    with pytest.raises(ScannerError) as excinfo:
        scanner.start_scan_job(lib)
    assert "启动扫描进程失败" in str(excinfo.value)

    job = scanner.list_jobs(lib, limit=1)[0]
    assert job.status == "failed" and job.stage == "失败"
    assert "启动扫描进程失败" in job.error and job.finished_at
    assert scanner.count_running(lib) == 0
    assert scanner.scan_log_path(lib, job.id).exists()
    # 失败不占锁：可以创建新任务
    nxt = scanner.create_scan_job(lib)
    assert nxt.id != job.id and nxt.status == "queued"
    scanner.request_cancel(lib, nxt.id)


def test_start_scan_job_real_worker_process_end_to_end(lib, tmp_path):
    """不 mock：真实启动 ``python -m app.worker scan --job-id``，等待任务完成并核对日志/复核项。"""
    _use_profile(lib)
    work = tmp_path / "worker_work"
    _write(work / "张三_2024-06-30_年度考核登记表.txt", "张三 2024年度考核登记表 2024年12月31日 优秀")
    _configure(lib, [str(work)])

    job = scanner.start_scan_job(lib, triggered_by="test")
    assert job.status == "queued" and job.pid
    deadline = time.monotonic() + 40
    final = job
    while time.monotonic() < deadline:
        current = scanner.get_job(lib, job.id)
        assert current is not None
        final = current
        if final.status in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.1)
    log_path = scanner.scan_log_path(lib, job.id)
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    assert final.status == "completed", f"worker 未成功完成：{final.status} {final.error}\nLOG:\n{log_text}"
    assert final.stats["review_created"] == 1
    assert final.stats["candidates"] == 1
    assert scanner.count_running(lib) == 0
    assert "[scan] worker pid=" in log_text and "status=completed" in log_text
    assert [r.original_name for r in _reviews(lib)] == ["张三_2024-06-30_年度考核登记表.txt"]

    # worker CLI 对不存在任务：退出码 1，输出中文错误，不残留 running 任务
    env = os.environ.copy()
    env.update(
        {
            "MATERIAL_HUB_HOME": str(lib.root),
            "MATERIAL_HUB_CONFIG_DIR": str(lib.config_dir),
            "MATERIAL_HUB_DISABLE_RUNTIME": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    proc = subprocess.run(
        [sys.executable, "-m", "app.worker", "scan", "--job-id", "999999"],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    assert proc.returncode == 1, output
    assert "无法执行" in output and "不存在" in output
    assert scanner.get_job(lib, 999999) is None


# --------------------------------------------------------------------------- #
# 8) 定时调度：Cron 校验、下次运行、时区、到点执行与跳过
# --------------------------------------------------------------------------- #
FIXED_NOW = datetime(2026, 12, 22, 12, 0, tzinfo=TZ)  # 周二


def test_validate_cron_and_next_run_standard_sunday_semantics():
    assert scheduler.validate_cron("0 22 * * 0") == "0 22 * * 0"
    assert scheduler.validate_cron("  30   6 * * 1  ") == "30 6 * * 1"
    assert scheduler.is_valid_cron("0 22 * * 0") is True
    assert scheduler.is_valid_cron("not a cron") is False

    # 标准 cron：0=周日（不是 APScheduler 默认的周一）
    nxt = scheduler.next_run("0 22 * * 0", now=FIXED_NOW)
    assert nxt == datetime(2026, 12, 27, 22, 0, tzinfo=TZ), nxt
    assert nxt.weekday() == 6 and nxt.utcoffset() == timedelta(hours=8)
    # 7 也代表周日
    assert scheduler.next_run("0 22 * * 7", now=FIXED_NOW) == nxt
    # 周一 06:30
    monday = scheduler.next_run("30 6 * * 1", now=FIXED_NOW)
    assert monday == datetime(2026, 12, 28, 6, 30, tzinfo=TZ), monday
    assert monday.weekday() == 0
    # 工作日 1-5（周一至周五）：周二当天 23:00 触发
    workday = scheduler.next_run("0 23 * * 1-5", now=FIXED_NOW)
    assert workday == datetime(2026, 12, 22, 23, 0, tzinfo=TZ), workday
    # 周五~周日 5-7：本周五
    friday = scheduler.next_run("0 20 * * 5-7", now=FIXED_NOW)
    assert friday == datetime(2026, 12, 25, 20, 0, tzinfo=TZ), friday
    # 每 15 分钟
    quarter = scheduler.next_run("*/15 * * * *", now=FIXED_NOW + timedelta(minutes=2))
    assert quarter == datetime(2026, 12, 22, 12, 15, tzinfo=TZ), quarter
    # 每月 1 日 22:00
    monthly = scheduler.next_run("0 22 1 * *", now=FIXED_NOW)
    assert monthly == datetime(2027, 1, 1, 22, 0, tzinfo=TZ), monthly

    for bad in ("", "0 22 * *", "61 22 * * 0", "0 25 * * 0", "0 22 * * 8", "0 22 * * ?", "abc", "* * * * * *"):
        assert scheduler.is_valid_cron(bad) is False, bad
        with pytest.raises(ValidationError):
            scheduler.validate_cron(bad)
        assert scheduler.next_run(bad, now=FIXED_NOW) is None


def test_get_schedule_info_reads_funnel_settings(lib):
    _use_profile(lib)
    _configure(lib, [str(lib.inbox_dir)], schedule_enabled=False, schedule_cron="0 22 * * 0", schedule_scope="incremental")
    info = scheduler.get_schedule_info(lib, now=FIXED_NOW)
    assert info["enabled"] is False and info["valid"] is True and info["error"] == ""
    assert info["cron"] == "0 22 * * 0" and info["scope"] == "incremental"
    assert info["next_run"] == "2026-12-27T22:00:00+08:00"
    assert info["timezone"] == TIMEZONE_NAME == "Asia/Shanghai"

    _configure(lib, [str(lib.inbox_dir)], schedule_enabled=True, schedule_cron="30 6 * * 1", schedule_scope="full")
    info = scheduler.get_schedule_info(lib, now=FIXED_NOW)
    assert info["enabled"] is True and info["cron"] == "30 6 * * 1" and info["scope"] == "full"
    assert info["next_run"] == "2026-12-28T06:30:00+08:00"

    _configure(lib, [str(lib.inbox_dir)], schedule_enabled=True, schedule_cron="not-a-cron")
    info = scheduler.get_schedule_info(lib, now=FIXED_NOW)
    assert info["enabled"] is True and info["valid"] is False
    assert info["error"] and info["next_run"] is None


def test_run_scheduled_scan_creates_scheduled_job_and_skips_when_active(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    work = tmp_path / "sched_work"
    _write(work / "张三_年度考核登记表.txt", "张三 年度考核登记表 2024年12月31日 优秀")
    _configure(lib, [str(work)], schedule_enabled=True, schedule_cron="0 22 * * 0", schedule_scope="full")

    job = scheduler.run_scheduled_scan(lib)
    assert job is not None
    assert job.status == "completed", job.error
    assert job.mode == "scheduled" and job.triggered_by == "scheduler" and job.scope == "full"
    assert job.stats["review_created"] == 1
    hb = _heartbeat(lib, "scheduler")
    assert hb is not None
    assert hb["detail_data"].get("last_result") == "completed"
    assert hb["detail_data"].get("last_job_id") == job.id
    assert hb["detail_data"].get("enabled") is True

    # 已有活动任务（queued）→ 不创建新任务、不执行
    active = scanner.create_scan_job(lib, triggered_by="test")
    before_ids = [j.id for j in scanner.list_jobs(lib, limit=50)]
    skipped = scheduler.run_scheduled_scan(lib)
    assert skipped is None
    assert [j.id for j in scanner.list_jobs(lib, limit=50)] == before_ids
    assert scanner.get_job(lib, active.id).status == "queued"
    assert _heartbeat(lib, "scheduler")["detail_data"].get("last_result") == "skipped_running"
    scanner.request_cancel(lib, active.id)

    # 关闭定时：直接返回 None，不创建任务
    _configure(lib, [str(work)], schedule_enabled=False, schedule_cron="0 22 * * 0")
    count_before = len(scanner.list_jobs(lib, limit=50))
    assert scheduler.run_scheduled_scan(lib) is None
    assert len(scanner.list_jobs(lib, limit=50)) == count_before


def test_scheduler_lifecycle_cron_timezone_refresh_and_disable(lib, tmp_path):
    _use_profile(lib)
    work = tmp_path / "life_work"
    _configure(lib, [str(work)], schedule_enabled=True, schedule_cron="0 22 * * 0", schedule_scope="incremental")

    try:
        sched = scheduler.start_scheduler(lib)
        assert scheduler.is_scheduler_running(lib) is True
        assert scheduler.get_scheduler(lib) is sched
        job = scheduler.get_scheduled_job(lib)
        assert job is not None and job.id == scheduler.SCAN_JOB_ID
        trigger = job.trigger
        assert isinstance(trigger, CronTrigger)
        assert str(trigger.timezone) == "Asia/Shanghai"
        assert trigger.timezone == TZ
        assert job.max_instances == 1
        assert job.next_run_time is not None
        assert job.next_run_time.weekday() == 6  # 周日
        assert (job.next_run_time.hour, job.next_run_time.minute) == (22, 0)
        assert job.next_run_time.utcoffset() == timedelta(hours=8)
        assert {j.id for j in sched.get_jobs()} == {scheduler.SCAN_JOB_ID, scheduler.SYNC_JOB_ID}
        hb = _heartbeat(lib, "scheduler")
        assert hb["status"] == "running"
        assert hb["detail_data"]["timezone"] == TIMEZONE_NAME
        assert hb["detail_data"]["enabled"] is True and hb["detail_data"]["next_run"]

        # 幂等：重复 start 不新增任务
        same = scheduler.start_scheduler(lib)
        assert same is sched
        assert len(sched.get_jobs()) == 2

        # 改 cron / scope 后 refresh 立即生效
        _configure(lib, [str(work)], schedule_enabled=True, schedule_cron="30 6 * * 1", schedule_scope="full")
        info = scheduler.refresh_scheduler(lib)
        assert info["cron"] == "30 6 * * 1" and info["scope"] == "full"
        job = scheduler.get_scheduled_job(lib)
        assert job is not None
        assert job.next_run_time.weekday() == 0  # 周一
        assert (job.next_run_time.hour, job.next_run_time.minute) == (6, 30)
        hb = _heartbeat(lib, "scheduler")
        assert hb["detail_data"]["cron"] == "30 6 * * 1" and hb["detail_data"]["scope"] == "full"

        # 关闭定时：移除扫描 job，调度器线程仍在，心跳 disabled
        _configure(lib, [str(work)], schedule_enabled=False, schedule_cron="30 6 * * 1", schedule_scope="full")
        scheduler.refresh_scheduler(lib)
        assert scheduler.get_scheduled_job(lib) is None
        assert scheduler.is_scheduler_running(lib) is True
        assert _heartbeat(lib, "scheduler")["status"] == "disabled"
    finally:
        scheduler.stop_scheduler()

    assert scheduler.is_scheduler_running(lib) is False
    hb = _heartbeat(lib, "scheduler")
    assert hb is not None and hb["status"] == "stopped"
    assert hb["detail_data"]["scheduler_alive"] is False


# --------------------------------------------------------------------------- #
# 9) runtime：禁用、幂等启动、状态、watcher 开关、关闭
# --------------------------------------------------------------------------- #
def test_runtime_disabled_by_env(lib, monkeypatch):
    monkeypatch.setenv("MATERIAL_HUB_DISABLE_RUNTIME", "1")
    _use_profile(lib)
    _configure(lib, [str(lib.inbox_dir)], schedule_enabled=True, schedule_cron="0 22 * * 0")
    status = runtime.ensure_runtime(lib)
    assert status["enabled"] is False and status["disabled_by_env"] is True
    assert status["started"] is False
    assert status["scheduler"]["running"] is False
    assert status["inbox"]["running"] is False
    assert scheduler.is_scheduler_running(lib) is False
    assert inbox.is_inbox_watcher_running(lib) is False
    assert status["heartbeats"] == {}
    # get_runtime_status 不因禁用/无心跳报错
    status2 = runtime.get_runtime_status(lib)
    assert status2["disabled_by_env"] is True and status2["started"] is False


def test_ensure_runtime_idempotent_status_refresh_and_shutdown(lib, tmp_path, monkeypatch):
    _use_profile(lib)
    work = tmp_path / "rt_work"
    work.mkdir()
    _configure(lib, [str(work)], schedule_enabled=False, schedule_cron="0 22 * * 0", schedule_scope="incremental")
    monkeypatch.delenv("MATERIAL_HUB_DISABLE_RUNTIME", raising=False)

    try:
        status = runtime.ensure_runtime(lib)
        assert status["enabled"] is True and status["disabled_by_env"] is False
        assert status["started"] is True and status["started_at"]
        assert status["library_root"] == str(lib.root)
        assert status["scheduler"]["running"] is True
        assert status["scheduler"]["enabled"] is False  # 默认关闭定时
        assert status["inbox"]["running"] is True
        assert status["inbox"]["enabled"] is True
        assert status["inbox"]["watch_dir"] == str(lib.inbox_dir)
        assert status["wecom"]["configured"] is False and status["wecom"]["heartbeat"] is None
        assert status["scheduler"]["heartbeat"]["status"] == "disabled"
        assert status["inbox"]["heartbeat"]["status"] == "running"
        assert "scheduler" in status["heartbeats"] and "inbox" in status["heartbeats"]

        sched_obj = scheduler.get_scheduler(lib)
        watcher = inbox.get_inbox_watcher()
        # 幂等：不会重启/重复创建
        status2 = runtime.ensure_runtime(lib)
        assert status2["started"] is True
        assert scheduler.get_scheduler(lib) is sched_obj
        assert inbox.get_inbox_watcher() is watcher
        assert len(sched_obj.get_jobs()) == 1  # 仅配置同步任务

        # 打开定时 + 刷新 → next_run 出现在状态里，心跳变 running
        _configure(lib, [str(work)], schedule_enabled=True, schedule_cron="0 22 * * 0", schedule_scope="incremental")
        fresh = scheduler.refresh_scheduler(lib)
        assert fresh["enabled"] is True and fresh["next_run"]
        status3 = runtime.get_runtime_status(lib)
        assert status3["scheduler"]["enabled"] is True
        assert status3["scheduler"]["next_run"] == fresh["next_run"]
        assert status3["scheduler"]["heartbeat"]["status"] == "running"
        assert scheduler.get_scheduled_job(lib) is not None

        # watcher 开关：set_watcher_enabled(False) 后 ensure_runtime → 停 watcher、心跳 disabled、scheduler 不受影响
        settings.set_watcher_enabled(lib, False)
        status4 = runtime.ensure_runtime(lib)
        assert status4["inbox"]["running"] is False
        assert status4["inbox"]["enabled"] is False
        assert status4["inbox"]["heartbeat"]["status"] == "disabled"
        assert status4["scheduler"]["running"] is True
        assert inbox.is_inbox_watcher_running(lib) is False

        # 再打开 → ensure_runtime 重新启动 watcher
        settings.set_watcher_enabled(lib, True)
        status5 = runtime.ensure_runtime(lib)
        assert status5["inbox"]["running"] is True
        assert status5["inbox"]["heartbeat"]["status"] == "running"
        assert status5["scheduler"]["running"] is True
    finally:
        runtime.shutdown_runtime()

    after = runtime.get_runtime_status(lib)
    assert after["started"] is False
    assert after["scheduler"]["running"] is False and after["inbox"]["running"] is False
    assert _heartbeat(lib, "scheduler")["status"] == "stopped"
    assert _heartbeat(lib, "inbox")["status"] == "stopped"
    assert scheduler.is_scheduler_running(lib) is False
    assert inbox.is_inbox_watcher_running(lib) is False
