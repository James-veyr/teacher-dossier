"""导出模块 tests：年度/职称申报包、Excel/Word/ZIP、命名与版本、AI 回退、防公式注入。"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from docx import Document
from openpyxl import load_workbook

from app.bootstrap import ensure_library
from app.config import Library
from app.constants import CATEGORIES, CATEGORY_BY_CODE
from app.db import session
from app.errors import ExportError, RuleError, ValidationError
from app.models import Material
from app.services import archive, exporter, rules, summary
from app.services.events import list_events
from app.services.materials import get_material, list_materials
from app.services.profiles import get_active_profile, save_profile
from app.utils import json_dumps, now_iso, safe_filename


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


@pytest.fixture()
def lib(tmp_path):
    return ensure_library(Library(root=tmp_path / "lib", config_dir=tmp_path / "config"))


@pytest.fixture()
def profile(lib):
    active = get_active_profile(lib)
    return save_profile(
        lib,
        {
            "label": "测试画像",
            "name": "张老师",
            "school": "示例职业技术大学",
            "department": "信息工程学院",
            "current_title": "助教",
            "target_title": "讲师",
            "appointment_date": "2022-09-01",
        },
        profile_id=active.id,
    )


def new_lib(tmp_path: Path, name: str) -> Library:
    return ensure_library(Library(root=tmp_path / f"{name}_lib", config_dir=tmp_path / f"{name}_config"))


def set_profile(lib: Library, **overrides):
    active = get_active_profile(lib)
    data = {
        "label": "测试画像",
        "name": "张老师",
        "school": "示例职业技术大学",
        "department": "信息工程学院",
        "current_title": "助教",
        "target_title": "讲师",
        "appointment_date": "2022-09-01",
    }
    data.update(overrides)
    return save_profile(lib, data, profile_id=active.id)


def add_material(
    lib: Library,
    *,
    category: str,
    title: str,
    effective_date: str,
    start_date: str | None = None,
    end_date: str | None = None,
    fields: dict | None = None,
    project_group: str = "",
    score: float | None = None,
    unit: str = "",
    scenarios: tuple[str, ...] = ("年度业绩", "职称评聘"),
    claimed: tuple[str, ...] = (),
    notes: str = "",
    ext: str = ".pdf",
    stored_path: str | None = None,
    write: bool = True,
    tags: tuple[str, ...] = (),
) -> Material:
    """写入一份真实文件并插入 materials 表，返回 Material。"""
    now = now_iso()
    uid = uuid.uuid4().hex
    content = f"%PDF-1.4 export-test {uid} {title} {effective_date}".encode("utf-8")
    file_md5 = hashlib.md5(content).hexdigest()
    safe_title = safe_filename(title, max_len=60, default="未命名材料")
    original_name = f"{safe_title}{ext}"
    if stored_path is None:
        cat_dir = lib.category_dir(category)
        cat_dir.mkdir(parents=True, exist_ok=True)
        target = cat_dir / f"{effective_date}_{safe_title}_{uid[:6]}{ext}"
        rel_path = target.relative_to(lib.root).as_posix()
    else:
        target = Path(stored_path) if Path(stored_path).is_absolute() else lib.root / stored_path
        target.parent.mkdir(parents=True, exist_ok=True)
        rel_path = target.relative_to(lib.root).as_posix() if target.is_absolute() and str(target).lower().startswith(str(lib.root).lower()) else stored_path
    if write:
        target.write_bytes(content)
    with session(lib) as con:
        cur = con.execute(
            "INSERT INTO materials(file_md5, original_name, title, standard_name, stored_path, category, "
            "effective_date, start_date, end_date, project_group, scenarios, claimed_records, score_or_amount, "
            "amount_unit, fields, subject_name, ownership, ownership_evidence, confidence, source, source_path, "
            "notes, tags, file_size, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '张老师', 'own', '', 0.9, 'test', '', ?, ?, ?, ?, ?)",
            (
                file_md5,
                original_name,
                title,
                target.name,
                rel_path,
                category,
                effective_date,
                start_date,
                end_date,
                project_group,
                json_dumps(list(scenarios)),
                json_dumps(list(claimed)),
                score,
                unit,
                json_dumps(fields or {}),
                notes,
                json_dumps(list(tags)),
                len(content) if write else 0,
                now,
                now,
            ),
        )
        material_id = int(cur.lastrowid)
    material = get_material(lib, material_id)
    assert material is not None
    return material


def seed_title_library(lib: Library) -> dict[str, Material]:
    """覆盖多类别的职称材料（含已封存的“已报”材料、含教材、另有仅年度场景材料不应进入职称包）。"""
    return {
        "cert": add_material(
            lib, category="01", title="双师型教师证书", effective_date="2023-06-01",
            fields={"certificate_name": "双师型教师证书", "level": "双师型", "issuing_org": "示例发证机构"},
        ),
        "edu": add_material(
            lib, category="02", title="专业课程培训", effective_date="2024-07-01",
            start_date="2024-07-01", end_date="2024-07-10",
            score=48, unit="学时", fields={"hours": 48, "course_type": "专业课程", "organizer": "示例培训中心"},
        ),
        "teach": add_material(
            lib, category="03", title="春季学期教学工作量", effective_date="2025-01-10",
            score=120, unit="课时",
            fields={"total_hours": 120, "performance_level": "良好", "academic_year": "2024-2025学年", "course_name": "高等数学"},
        ),
        "project": add_material(
            lib, category="05", title="横向技术服务项目", effective_date="2024-03-01",
            score=10, unit="万元", project_group="PG-abc",
            fields={"role": "主持", "level": "市厅级", "amount_wan": 10},
        ),
        "paper_core": add_material(
            lib, category="06", title="高职数学教学改革论文", effective_date="2024-10-01",
            project_group="PG-paper", claimed=("2025年度已报",),
            fields={"author_rank": "第一作者", "level": "核心期刊", "journal_or_publisher": "教育与职业"},
        ),
        "book": add_material(
            lib, category="06", title="《高职数学》教材", effective_date="2024-11-01",
            project_group="PG-book", fields={"author_rank": "第一作者", "level": "规划教材"},
        ),
        "class_teacher": add_material(
            lib, category="10", title="班主任聘书", effective_date="2024-09-01",
            start_date="2024-09-01", end_date="2025-08-31",
            fields={"position": "班主任", "class_or_group": "2024级1班"},
        ),
        "assess_2024": add_material(
            lib, category="12", title="2024年度考核登记表", effective_date="2025-01-05",
            claimed=("2025年度已报",),
            fields={"assessment_year": "2024", "assessment_level": "优秀"},
        ),
        "assess_2025": add_material(
            lib, category="12", title="2025年度考核登记表", effective_date="2026-01-05",
            fields={"assessment_year": "2025", "assessment_level": "合格"},
        ),
        "paper_other": add_material(
            lib, category="06", title="课程思政教学论文", effective_date="2024-09-01",
            project_group="PG-paper2", fields={"author_rank": "第一作者", "level": "普通期刊"},
        ),
        "annual_only": add_material(
            lib, category="09", title="年度业绩专用竞赛材料", effective_date="2024-12-01",
            scenarios=("年度业绩",),
        ),
    }


def wb_has_formula(wb) -> list[str]:
    hits: list[str] = []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.data_type == "f":
                    hits.append(f"{ws.title}!{cell.coordinate}={cell.value!r}")
    return hits


def dangerous_string_cells(wb):
    """返回（字符串以 = + - @ 开头 且 不是文本类型）的单元格列表。"""
    bad = []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith(("=", "+", "-", "@")):
                    if cell.data_type != "s":
                        bad.append((ws.title, cell.coordinate, cell.value, cell.data_type))
    return bad


def all_doc_text(doc) -> str:
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                parts.append(cell.text)
    return "\n".join(parts)


def find_row(ws, col: int, value: str) -> int | None:
    for row in range(1, ws.max_row + 1):
        if str(ws.cell(row=row, column=col).value or "").strip() == value:
            return row
    return None


def cell_by_prefix(ws, prefix: str):
    for row in ws.iter_rows():
        for cell in row:
            if isinstance(cell.value, str) and cell.value.startswith(prefix):
                return cell
    return None


def dir_snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.md5(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


class FakeAI:
    """测试用 chat 客户端：读取 prompt 里的草稿 JSON，按 mode 返回成功润色 / 报错 / 编造数字。"""

    def __init__(self, mode: str = "success"):
        self.mode = mode
        self.calls: list[dict] = []

    def chat(self, messages, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        user = messages[-1]["content"]
        assert "<<<DRAFT_JSON" in user and "DRAFT_JSON>>>" in user
        draft = json.loads(user.split("<<<DRAFT_JSON", 1)[1].split("DRAFT_JSON>>>", 1)[0])
        sections = draft["sections"]
        if self.mode == "error":
            raise RuntimeError("模拟网络错误")
        if self.mode == "badjson":
            return SimpleNamespace(text="抱歉，我无法返回 JSON。", model="fake", attempts=1)
        if self.mode == "fabricate":
            sections[0]["paragraphs"][0] += " 本人另获 99999 项国际大奖。"
        elif self.mode == "success":
            for sec in sections:
                sec["paragraphs"] = ["【AI润色】" + p for p in sec["paragraphs"]]
        else:  # pragma: no cover
            raise AssertionError(self.mode)
        return SimpleNamespace(
            text=json.dumps({"sections": sections}, ensure_ascii=False),
            model="fake-model",
            attempts=1,
        )


# --------------------------------------------------------------------------- #
# 1. 年度导出：主流程（period_label 带“业绩”后缀）
# --------------------------------------------------------------------------- #


def test_export_annual_happy_path_with_suffix_and_claim(lib, profile):
    a = add_material(lib, category="02", title="专业课程培训", effective_date="2026-03-01", start_date="2026-03-01", end_date="2026-03-10", score=48, unit="学时", fields={"hours": 48, "course_type": "专业课程", "organizer": "示例培训中心"})
    b = add_material(lib, category="03", title="春季学期教学工作", effective_date="2026-04-01", score=120, unit="课时", fields={"total_hours": 120, "performance_level": "良好", "academic_year": "2025-2026学年", "course_name": "高等数学"})
    c = add_material(lib, category="06", title="高职数学教学改革论文", effective_date="2026-05-01", project_group="PG-paper", fields={"author_rank": "第一作者", "level": "核心期刊", "journal_or_publisher": "教育与职业"})
    d = add_material(lib, category="10", title="班主任聘书", effective_date="2026-01-01", start_date="2026-01-01", end_date="2026-08-31", fields={"position": "班主任", "class_or_group": "2025级1班"})
    e = add_material(lib, category="12", title="2025年度考核登记表", effective_date="2026-01-05", fields={"assessment_year": "2025", "assessment_level": "优秀"})
    unselected = add_material(lib, category="06", title="未选中的论文", effective_date="2026-06-01", fields={"author_rank": "第一作者"})

    ids_input = [e.id, a.id, b.id, c.id, d.id, a.id]  # 乱序 + 重复 → 去重且保留输入顺序
    result = exporter.export_annual(
        lib, period_label="2026年度业绩", start_date="2026-01-01", end_date="2026-12-31",
        material_ids=ids_input,
    )

    # ---- 返回结构与命名 ----
    assert result["kind"] == "annual" and result["ok"] is True
    assert result["period_label"] == "2026年度业绩"
    assert result["file_prefix"] == "2026年度"
    assert result["start_date"] == "2026-01-01" and result["end_date"] == "2026-12-31"
    assert result["dir_name"] == "2026年度业绩包" and result["zip_name"] == "2026年度业绩包.zip"
    assert result["version"] == 1
    assert result["rel_dir"] == "99_一键导出申报包/2026年度业绩包"
    assert result["rel_zip"] == "99_一键导出申报包/2026年度业绩包.zip"
    pkg_dir = Path(result["dir"])
    zip_path = Path(result["zip"])
    assert pkg_dir == lib.exports_dir / "2026年度业绩包"
    assert zip_path == lib.exports_dir / "2026年度业绩包.zip"
    assert pkg_dir.is_dir() and zip_path.is_file()
    assert result["excel"] == str(pkg_dir / "2026年度个人业绩汇总表.xlsx")
    assert result["docx"] == str(pkg_dir / "2026年度个人工作总结_AI初稿.docx")
    assert result["evidence_dir"] == str(pkg_dir / "2026年度佐证材料打包")
    for path in (result["excel"], result["docx"], result["evidence_dir"]):
        assert Path(path).exists()
    assert "业绩业绩" not in json.dumps(
        {k: result[k] for k in ("dir_name", "excel", "docx", "evidence_dir", "files", "copies")}, ensure_ascii=False
    )

    # ---- 计数 / 顺序 / 去重 ----
    assert result["count"] == 5
    assert result["material_ids"] == [e.id, a.id, b.id, c.id, d.id]
    assert result["categories"] == {"01": 0, "02": 1, "03": 1, "04": 0, "05": 0, "06": 1, "07": 0, "08": 0, "09": 0, "10": 1, "11": 0, "12": 1}
    copies = result["copies"]
    assert [x["seq"] for x in copies] == [1, 2, 3, 4, 5]
    # 副本按 类别 → 认定日期 → id 排序：02,03,06,10,12
    assert [x["category"] for x in copies] == ["02", "03", "06", "10", "12"]
    assert [x["material_id"] for x in copies] == [a.id, b.id, c.id, d.id, e.id]
    assert copies[0]["filename"].startswith("01_") and copies[0]["filename"].endswith(".pdf")
    assert copies[-1]["filename"].startswith("05_")
    assert copies[0]["rel_path"] == f"2026年度佐证材料打包/{CATEGORY_BY_CODE['02'].dirname}/{copies[0]['filename']}"
    assert result["files"] == ["2026年度个人业绩汇总表.xlsx", "2026年度个人工作总结_AI初稿.docx"] + [x["rel_path"] for x in copies]

    # ---- 佐证副本：12 类目录齐全、复制内容一致、原库未动 ----
    evidence_dir = Path(result["evidence_dir"])
    assert {p.name for p in evidence_dir.iterdir() if p.is_dir()} == {cat.dirname for cat in CATEGORIES}
    for item in copies:
        copied = Path(item["path"])
        assert copied.is_file() and copied == evidence_dir / CATEGORY_BY_CODE[item["category"]].dirname / item["filename"]
        original_path = lib.root / get_material(lib, item["material_id"]).stored_path
        assert copied.read_bytes() == original_path.read_bytes()
        assert item["size"] == copied.stat().st_size
    assert unselected.id not in [x["material_id"] for x in copies]

    # ---- ZIP ----
    import zipfile

    with zipfile.ZipFile(zip_path) as zf:
        assert zf.testzip() is None
        names = zf.namelist()
    root = "2026年度业绩包"
    assert names[0] == root + "/"
    assert f"{root}/2026年度个人业绩汇总表.xlsx" in names
    assert f"{root}/2026年度个人工作总结_AI初稿.docx" in names
    assert f"{root}/2026年度佐证材料打包/" in names
    for cat in CATEGORIES:
        assert f"{root}/2026年度佐证材料打包/{cat.dirname}/" in names
    for item in copies:
        assert f"{root}/{item['rel_path']}" in names
    assert len(names) == len([n for n in names if n.endswith("/")]) + 2 + len(copies)
    # 没有临时构建目录残留
    leftovers = [p.name for p in lib.exports_dir.iterdir() if p.name.startswith((".build-", ".zip-"))]
    assert leftovers == []
    assert {p.name for p in lib.exports_dir.iterdir()} == {"2026年度业绩包", "2026年度业绩包.zip"}

    # ---- 封存 ----
    assert result["claimed"] is True
    assert result["claim"] == {"newly_claimed": 5, "already_same": 0, "locked_other": 0, "missing": 0}
    assert result["claim_label"] == "2026年度业绩已报"
    for material_id in (a.id, b.id, c.id, d.id, e.id):
        assert "2026年度业绩已报" in get_material(lib, material_id).claimed_records
    assert get_material(lib, unselected.id).claimed_records == []

    # ---- 审计事件 ----
    events = list_events(lib, limit=20)
    assert any(e["kind"] == "export" and "2026年度业绩" in e["title"] for e in events)

    # ---- Excel：业绩汇总 ----
    wb = load_workbook(result["excel"])
    assert wb.sheetnames == ["业绩汇总", "业绩明细"]
    assert wb_has_formula(wb) == []
    assert dangerous_string_cells(wb) == []
    ws = wb["业绩汇总"]
    assert ws["A1"].value == "2026年度个人业绩汇总表"
    assert "统计区间：2026-01-01 至 2026-12-31" in ws["A2"].value
    row = find_row(ws, 1, "姓名")
    assert row is not None and ws.cell(row=row, column=2).value == "张老师"
    row = find_row(ws, 1, "材料数量")
    assert row is not None and ws.cell(row=row, column=2).value == "5 份（覆盖 5/12 类）"
    row = find_row(ws, 1, "统计区间")
    assert ws.cell(row=row, column=2).value == "2026-01-01 至 2026-12-31"
    # 分类统计表
    header_row = find_row(ws, 1, "类别编号")
    assert header_row is not None and ws.cell(row=header_row, column=6).value == "主要材料"
    r02 = next(r for r in range(header_row + 1, header_row + 14) if ws.cell(row=r, column=1).value == "02")
    assert ws.cell(row=r02, column=2).value == "继续教育与培训"
    assert ws.cell(row=r02, column=3).value == 1 and ws.cell(row=r02, column=4).value == "20.0%"
    total_row = next(r for r in range(header_row + 1, header_row + 16) if ws.cell(row=r, column=1).value == "合计")
    assert ws.cell(row=total_row, column=3).value == 5 and ws.cell(row=total_row, column=4).value == "100.0%"
    # 使用提示里出现完整封存标签与正确的文件前缀
    all_summary_text = "\n".join(str(c.value) for row_cells in ws.iter_rows() for c in row_cells if c.value is not None)
    assert "2026年度业绩已报" in all_summary_text
    assert "2026年度佐证材料打包/" in all_summary_text
    assert "2026年度业绩佐证材料打包" not in all_summary_text

    # ---- Excel：业绩明细 ----
    ws2 = wb["业绩明细"]
    assert [ws2.cell(row=4, column=c).value for c in range(1, 15)] == exporter.MATERIAL_DETAIL_HEADERS
    assert ws2.max_row == 4 + 5
    covered_paths = set()
    for idx, item in enumerate(copies):
        r = 5 + idx
        assert ws2.cell(row=r, column=1).value == idx + 1
        assert ws2.cell(row=r, column=2).value == item["category"]
        assert ws2.cell(row=r, column=4).value == item["title"]
        assert ws2.cell(row=r, column=13).value == "打开副本"
        for col in (4, 13):
            link = ws2.cell(row=r, column=col).hyperlink
            assert link is not None
            target = unquote(link.target)
            assert target == item["rel_path"]
            assert (Path(result["excel"]).parent / target).is_file()
            covered_paths.add(target)
    assert covered_paths == {x["rel_path"] for x in copies}

    # ---- Word ----
    doc = Document(result["docx"])
    assert doc.paragraphs[0].text == "2026年度个人工作总结"
    assert "统计区间：2026-01-01 至 2026-12-31" in doc.paragraphs[1].text
    assert len(doc.tables) == 3
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert headings[:7] == [
        "一、总体情况", "二、思想政治与师德师风", "三、教学工作与继续教育", "四、教改与科研业绩",
        "五、获奖荣誉与学生工作", "六、社会服务与年度考核", "七、存在不足与下一步计划",
    ]
    assert headings[7] == "附表一：本年度业绩分类统计"
    assert headings[8] == "附表二：本年度业绩材料清单（与佐证副本序号一致）"
    text = all_doc_text(doc)
    for expected in ("张老师", "2026年度", "专业课程培训", "春季学期教学工作", "高职数学教学改革论文", "班主任聘书", "2025年度考核登记表", "继续教育", "未启用 AI", "初稿"):
        assert expected in text, expected
    assert unselected.title not in text
    assert "业绩业绩" not in text
    # 文中的汇总表/佐证目录名也用 file_prefix
    assert "《2026年度个人业绩汇总表.xlsx》" in text
    assert "《2026年度佐证材料打包/》" in text

    # ---- AI 信息（未启用） ----
    assert result["summary"]["source"] == "template"
    assert result["summary"]["ai_requested"] is False and result["summary"]["ai_used"] is False
    assert result["summary"]["fallback_reason"] == ""
    assert result["warnings"] == []


def test_export_annual_file_prefix_variants_and_label_validation(tmp_path):
    # 2025-2026学年业绩 → 目录含“业绩”，文件前缀去掉“业绩”
    lib1 = new_lib(tmp_path, "suffix")
    set_profile(lib1, appointment_date="2022-09-01")
    m1 = add_material(lib1, category="03", title="学年教学工作量", effective_date="2026-01-10", score=60, unit="课时", fields={"total_hours": 60})
    r1 = exporter.export_annual(lib1, period_label="2025-2026学年业绩", start_date="2025-09-01", end_date="2026-08-31", material_ids=[m1.id])
    assert r1["dir_name"] == "2025-2026学年业绩包"
    assert r1["zip_name"] == "2025-2026学年业绩包.zip"
    assert r1["file_prefix"] == "2025-2026学年"
    assert Path(r1["excel"]).name == "2025-2026学年个人业绩汇总表.xlsx"
    assert Path(r1["docx"]).name == "2025-2026学年个人工作总结_AI初稿.docx"
    assert Path(r1["evidence_dir"]).name == "2025-2026学年佐证材料打包"
    assert r1["claim_label"] == "2025-2026学年业绩已报"
    assert "2025-2026学年业绩已报" in get_material(lib1, m1.id).claimed_records
    assert Document(r1["docx"]).paragraphs[0].text == "2025-2026学年个人工作总结"
    assert load_workbook(r1["excel"])["业绩汇总"]["A1"].value == "2025-2026学年个人业绩汇总表"

    # 不带“业绩”后缀 → 原样作为文件前缀
    lib2 = new_lib(tmp_path, "plain")
    set_profile(lib2, appointment_date="2022-09-01")
    m2 = add_material(lib2, category="03", title="年度教学工作量", effective_date="2027-01-10", score=60, unit="课时", fields={"total_hours": 60})
    r2 = exporter.export_annual(lib2, period_label="2027年度", start_date="2027-01-01", end_date="2027-12-31", material_ids=[m2.id], claim_after_export=False)
    assert r2["dir_name"] == "2027年度包" and r2["file_prefix"] == "2027年度"
    assert Path(r2["excel"]).name == "2027年度个人业绩汇总表.xlsx"
    assert Path(r2["evidence_dir"]).name == "2027年度佐证材料打包"
    assert Path(r2["docx"]).name == "2027年度个人工作总结_AI初稿.docx"
    assert r2["claim_label"] == "2027年度已报" and r2["claimed"] is False and r2["claim"] is None
    assert get_material(lib2, m2.id).claimed_records == []

    # 非法 label / 日期
    for bad_label in ("", "   ", "业绩", "2026/2027业绩", "2026年度."):
        with pytest.raises(ValidationError):
            exporter.export_annual(lib2, period_label=bad_label, start_date="2027-01-01", end_date="2027-12-31", material_ids=[m2.id])
    with pytest.raises(ValidationError):
        exporter.export_annual(lib2, period_label="2027年度", start_date="2027-13-40", end_date="2027-12-31", material_ids=[m2.id])
    with pytest.raises(ValidationError):
        exporter.export_annual(lib2, period_label="2027年度", start_date="2027-12-31", end_date="2027-01-01", material_ids=[m2.id])


# --------------------------------------------------------------------------- #
# 2. 年度导出：校验与失败不落盘
# --------------------------------------------------------------------------- #


def test_export_annual_validation_and_no_artifacts(lib, profile, monkeypatch):
    good = add_material(lib, category="06", title="年度论文", effective_date="2026-05-01", fields={"author_rank": "第一作者"})
    title_only = add_material(lib, category="06", title="仅职称论文", effective_date="2026-05-01", scenarios=("职称评聘",), fields={"author_rank": "第一作者"})
    out_of_range = add_material(lib, category="06", title="往年论文", effective_date="2025-05-01", scenarios=("年度业绩",), fields={"author_rank": "第一作者"})
    locked = add_material(lib, category="06", title="已封存论文", effective_date="2026-06-01", claimed=("2025年度已报",), fields={"author_rank": "第一作者"})

    def call(**overrides):
        kwargs = dict(period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31", material_ids=[good.id])
        kwargs.update(overrides)
        return exporter.export_annual(lib, **kwargs)

    with pytest.raises(ValidationError) as ei:
        call(material_ids=[])
    assert "至少选择" in str(ei.value)
    with pytest.raises(ValidationError) as ei:
        call(material_ids=None)
    assert "至少选择" in str(ei.value)
    with pytest.raises(ValidationError) as ei:
        call(material_ids=[good.id, title_only.id])
    assert "年度业绩" in str(ei.value) and str(title_only.id) in str(ei.value)
    with pytest.raises(ValidationError) as ei:
        call(material_ids=[good.id, out_of_range.id])
    assert "统计区间" in str(ei.value)
    with pytest.raises(ValidationError) as ei:
        call(material_ids=[good.id, locked.id])
    assert "封存" in str(ei.value) and "2025年度已报" in str(ei.value)
    with pytest.raises(ValidationError) as ei:
        call(material_ids=[999999])
    assert "不存在" in str(ei.value)
    with pytest.raises(ValidationError):
        call(period_label="")
    with pytest.raises(ValidationError):
        call(period_label="2026/2027")
    with pytest.raises(ValidationError):
        call(start_date="2026-12-31", end_date="2026-01-01")

    # 以上失败均不得留下目录/zip、不得封存
    assert list(lib.exports_dir.iterdir()) == []
    assert get_material(lib, good.id).claimed_records == []
    assert get_material(lib, locked.id).claimed_records == ["2025年度已报"]

    # 归档原件缺失 → ExportError，且不落盘、不封存
    missing = add_material(lib, category="03", title="原件丢失的课时表", effective_date="2026-07-01", write=False)
    # 没有写文件 → 路径不存在
    with pytest.raises(ExportError) as ei:
        call(material_ids=[good.id, missing.id])
    assert "归档原件不存在" in str(ei.value)
    assert list(lib.exports_dir.iterdir()) == []
    assert get_material(lib, good.id).claimed_records == []

    # 归档路径越界 → ExportError（安全性）
    outside_file = lib.root.parent / "outside-secret.pdf"
    outside_file.write_bytes(b"%PDF outside")
    outside = add_material(lib, category="03", title="越界路径材料", effective_date="2026-08-01", stored_path=str(outside_file))
    with pytest.raises(ExportError) as ei:
        call(material_ids=[good.id, outside.id])
    assert "不在材料库目录内" in str(ei.value)
    assert list(lib.exports_dir.iterdir()) == []

    # 构建中途异常 → 清理临时目录，不封存；之后仍可正常导出为 v1
    from app.services import summary as summary_module

    with monkeypatch.context() as mp:
        mp.setattr(summary_module, "render_annual_docx", lambda data: (_ for _ in ()).throw(RuntimeError("模拟渲染失败")))
        with pytest.raises(ExportError) as ei:
            call()
        assert "生成年度申报包失败" in str(ei.value) and "模拟渲染失败" in str(ei.value)
    assert list(lib.exports_dir.iterdir()) == []
    assert get_material(lib, good.id).claimed_records == []

    ok = call(claim_after_export=False)
    assert ok["version"] == 1 and Path(ok["dir"]).is_dir()
    assert "2026年度已报" not in get_material(lib, good.id).claimed_records
    # 目录里没有临时残留
    assert {p.name for p in lib.exports_dir.iterdir()} == {"2026年度包", "2026年度包.zip"}


# --------------------------------------------------------------------------- #
# 3. 年度导出：版本 / 不覆盖 / 自动封存失败
# --------------------------------------------------------------------------- #


def test_export_annual_versions_never_overwrite_and_preexisting_names_are_skipped(lib, profile):
    a = add_material(lib, category="02", title="培训A", effective_date="2026-02-01", score=20, unit="学时", fields={"hours": 20})
    b = add_material(lib, category="03", title="课时B", effective_date="2026-03-01", score=40, unit="课时", fields={"total_hours": 40})
    c = add_material(lib, category="06", title="论文C", effective_date="2026-04-01", fields={"author_rank": "第一作者"})

    # 预先占用 "2026年度包" 与 "2026年度包_3.zip"：不得覆盖
    existing_dir = lib.exports_dir / "2026年度包"
    existing_dir.mkdir(parents=True)
    sentinel = existing_dir / "旧包标记.txt"
    sentinel.write_text("旧包，不可覆盖", encoding="utf-8")
    pre_zip = lib.exports_dir / "2026年度包_3.zip"
    pre_zip.write_bytes(b"old zip sentinel")

    r1 = exporter.export_annual(lib, period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31", material_ids=[a.id, b.id], claim_after_export=False)
    assert r1["dir_name"] == "2026年度包_2" and r1["version"] == 2 and r1["zip_name"] == "2026年度包_2.zip"
    assert sentinel.read_text(encoding="utf-8") == "旧包，不可覆盖"
    assert pre_zip.read_bytes() == b"old zip sentinel"
    assert r1["claim_label"] == "2026年度已报" and r1["claimed"] is False and r1["claim"] is None
    snap1 = dir_snapshot(Path(r1["dir"]))
    zip1_bytes = Path(r1["zip"]).read_bytes()
    assert Path(r1["dir"]).name == "2026年度包_2"

    # 第二次（同选择、未封存）→ _3 被已有 zip 占用，应跳到 _4
    r2 = exporter.export_annual(lib, period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31", material_ids=[a.id, b.id], claim_after_export=False)
    assert r2["dir_name"] == "2026年度包_4" and r2["version"] == 4 and r2["zip_name"] == "2026年度包_4.zip"
    assert pre_zip.read_bytes() == b"old zip sentinel"
    assert sentinel.read_text(encoding="utf-8") == "旧包，不可覆盖"
    assert dir_snapshot(Path(r1["dir"])) == snap1  # 旧包内容逐字节未变
    assert Path(r1["zip"]).read_bytes() == zip1_bytes
    snap2 = dir_snapshot(Path(r2["dir"]))

    # 第三次（加入 c、自动封存）→ 下一个可用名 _5
    r3 = exporter.export_annual(lib, period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31", material_ids=[a.id, b.id, c.id], claim_after_export=True)
    assert r3["dir_name"] == "2026年度包_5" and r3["version"] == 5
    assert r3["claimed"] is True and r3["claim"]["newly_claimed"] == 3
    assert r3["claim_label"] == "2026年度已报"
    for mid in (a.id, b.id, c.id):
        assert "2026年度已报" in get_material(lib, mid).claimed_records
    assert dir_snapshot(Path(r2["dir"])) == snap2
    assert dir_snapshot(Path(r1["dir"])) == snap1

    # 重名目录/旧 zip 都没被覆盖；zip 内顶层目录名与包目录一致
    import zipfile

    with zipfile.ZipFile(r3["zip"]) as zf:
        names = zf.namelist()
        assert names[0] == "2026年度包_5/"
        assert "2026年度包_5/2026年度个人业绩汇总表.xlsx" in names
        assert "2026年度包_5/2026年度个人工作总结_AI初稿.docx" in names
        assert "2026年度包_5/2026年度佐证材料打包/06_论文与著作教材/03_论文C.pdf" in names
        assert zf.testzip() is None
    assert dir_snapshot(Path(r3["dir"])) == dir_snapshot(Path(r3["dir"]))  # sanity

    # 已封存后再选 → ValidationError，不新建目录
    before_names = sorted(p.name for p in lib.exports_dir.iterdir())
    with pytest.raises(ValidationError) as ei:
        exporter.export_annual(lib, period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31", material_ids=[a.id])
    assert "封存" in str(ei.value)
    assert sorted(p.name for p in lib.exports_dir.iterdir()) == before_names


def test_export_annual_claim_failure_keeps_package_and_reports_warning(lib, profile, monkeypatch):
    m = add_material(lib, category="06", title="年度论文", effective_date="2026-05-01", fields={"author_rank": "第一作者"})

    def boom(*args, **kwargs):
        raise RuntimeError("数据库繁忙")

    with monkeypatch.context() as mp:
        mp.setattr(archive, "claim_materials", boom)
        r = exporter.export_annual(lib, period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31", material_ids=[m.id])
    assert r["claimed"] is False and r["claim"] is None
    assert r["claim_label"] == "2026年度已报"
    assert Path(r["dir"]).is_dir() and Path(r["zip"]).is_file()
    assert any("自动封存失败" in w and "数据库繁忙" in w for w in r["warnings"])
    assert get_material(lib, m.id).claimed_records == []
    assert r["version"] == 1

    # 封存恢复后重试 → 新版本 _2 成功封存
    r2 = exporter.export_annual(lib, period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31", material_ids=[m.id])
    assert r2["version"] == 2 and r2["dir_name"] == "2026年度包_2"
    assert r2["claimed"] is True and r2["claim"]["newly_claimed"] == 1
    assert "2026年度已报" in get_material(lib, m.id).claimed_records


# --------------------------------------------------------------------------- #
# 4. 职称导出：主流程
# --------------------------------------------------------------------------- #


def test_export_title_happy_path_ignores_annual_claims_and_builds_all_sheets(lib, profile):
    seed = seed_title_library(lib)
    paper_core = seed["paper_core"]
    assess_2024 = seed["assess_2024"]
    annual_only = seed["annual_only"]
    assert "2025年度已报" in paper_core.claimed_records and "2025年度已报" in assess_2024.claimed_records

    result = exporter.export_title(lib, rule_path="lecturer_criteria.yaml", as_of="2026-12-22")

    # ---- 结构 / 命名 ----
    assert result["kind"] == "title" and result["ok"] is True
    rule = rules.load_rule("lecturer_criteria.yaml")
    assert result["dir_name"] == f"职称申报包_{rule['name']}"
    assert result["zip_name"] == f"职称申报包_{rule['name']}.zip"
    assert result["version"] == 1
    assert result["rel_dir"] == f"99_一键导出申报包/职称申报包_{rule['name']}"
    pkg_dir = Path(result["dir"])
    zip_path = Path(result["zip"])
    assert pkg_dir.is_dir() and zip_path.is_file()
    assert result["excel"] == str(pkg_dir / "职称申报总台账.xlsx")
    assert result["docx"] == str(pkg_dir / "本人述职_AI初稿.docx")
    assert result["evidence_dir"] == str(pkg_dir / "12类佐证材料")
    for path in (result["excel"], result["docx"], result["evidence_dir"]):
        assert Path(path).exists()
    assert result["claimed"] is False and result["claim"] is None and result["claim_label"] == ""

    # ---- 材料范围：默认取全部“职称评聘”场景材料（含已报），不含仅年度场景材料 ----
    assert result["count"] == 10
    assert annual_only.id not in result["material_ids"]
    assert paper_core.id in result["material_ids"] and assess_2024.id in result["material_ids"]
    assert result["categories"]["06"] == 3  # 核心论文 + 教材 + 普通论文
    assert result["categories"]["12"] == 2
    assert sum(result["categories"].values()) == 10
    # 无视年度封存，且不修改 claimed_records
    assert get_material(lib, paper_core.id).claimed_records == ["2025年度已报"]
    assert get_material(lib, assess_2024.id).claimed_records == ["2025年度已报"]
    assert get_material(lib, seed["cert"].id).claimed_records == []

    # ---- 体检报告摘要 ----
    report = result["report"]
    assert report["rule"]["id"] == "lecturer_criteria" and report["rule"]["is_example"] is True
    assert report["rule"]["path"].endswith("lecturer_criteria.yaml")
    assert report["as_of"] == "2026-12-22"
    assert report["material_count"] == 10
    assert report["profile"]["name"] == "张老师"
    s = report["summary"]
    assert (s["total"], s["met"], s["in_progress"], s["gap"], s["unknown"]) == (14, 9, 2, 3, 0)
    assert (s["hard_total"], s["hard_met"], s["hard_in_progress"], s["hard_gap"], s["hard_unknown"]) == (11, 8, 2, 1, 0)
    assert (s["soft_total"], s["soft_met"], s["soft_gap"]) == (3, 1, 2)
    assert s["overall"] == "gap" and s["all_hard_met"] is False
    assert s["gap_ids"] == ["teaching_reform_projects", "honors", "student_competition_awards"]
    assert s["blocking_ids"] == ["continuing_education_hours", "teaching_hours", "teaching_reform_projects"]
    assert s["completion_rate"] == round(9 / 14, 3)
    by_id = {c["id"]: c for c in report["criteria"]}
    assert (by_id["tenure_years"]["status"], by_id["tenure_years"]["value"]) == ("met", 4.3)
    assert by_id["continuing_education_hours"]["status"] == "in_progress" and by_id["continuing_education_hours"]["value"] == 48.0
    assert by_id["papers"]["status"] == "met" and by_id["papers"]["value"] == 2
    assert by_id["research_projects"]["status"] == "met" and by_id["research_projects"]["value"] == 1
    assert by_id["class_teacher_years"]["status"] == "met" and by_id["class_teacher_years"]["value"] == 1.0
    assert by_id["teaching_reform_projects"]["status"] == "gap"
    assert all("示例规则" in w for w in result["warnings"] if "示例" in w)
    assert any("非官方" in w for w in result["warnings"])
    assert result["summary"]["source"] == "template" and result["summary"]["ai_used"] is False
    assert len(report["form_23"]) == 23
    assert report["form_23_coverage"] == {"covered": 13, "total": 23, "missing_indexes": [5, 6, 11, 12, 13, 15, 18, 19, 20, 21]}

    # ---- 副本 ----
    copies = result["copies"]
    assert [x["seq"] for x in copies] == list(range(1, 11))
    assert [x["category"] for x in copies] == ["01", "02", "03", "05", "06", "06", "06", "10", "12", "12"]
    assert {x["material_id"] for x in copies} == set(result["material_ids"])
    evidence_dir = Path(result["evidence_dir"])
    assert {p.name for p in evidence_dir.iterdir() if p.is_dir()} == {cat.dirname for cat in CATEGORIES}
    for item in copies:
        copied = Path(item["path"])
        assert copied.is_file()
        assert copied.read_bytes() == (lib.root / get_material(lib, item["material_id"]).stored_path).read_bytes()
    assert result["files"] == ["职称申报总台账.xlsx", "本人述职_AI初稿.docx"] + [x["rel_path"] for x in copies]
    assert not any("年度业绩专用竞赛材料" in x["filename"] for x in copies)

    # ---- ZIP ----
    import zipfile

    with zipfile.ZipFile(zip_path) as zf:
        assert zf.testzip() is None
        names = zf.namelist()
    root = result["dir_name"]
    assert names[0] == root + "/"
    assert f"{root}/职称申报总台账.xlsx" in names and f"{root}/本人述职_AI初稿.docx" in names
    assert f"{root}/12类佐证材料/" in names
    for item in copies:
        assert f"{root}/{item['rel_path']}" in names
    assert not any("年度业绩专用竞赛材料" in n for n in names)
    assert not any(p.name.startswith((".build-", ".zip-")) for p in lib.exports_dir.iterdir())

    # ---- Excel 23 项对照 ----
    wb = load_workbook(result["excel"])
    assert wb.sheetnames == ["23项对照", "达标体检", "分类统计", "材料台账", "使用说明"]
    assert wb_has_formula(wb) == []
    ws23 = wb["23项对照"]
    assert "23 项栏目对照" in ws23["A1"].value
    assert find_row(ws23, 1, "序号") == 4
    # 从 constants 逐项核对
    from app.constants import FORM_ITEM_TITLES

    for index in range(1, 24):
        r = 4 + index
        assert ws23.cell(row=r, column=1).value == index
        assert ws23.cell(row=r, column=2).value == FORM_ITEM_TITLES[index]
        expected_codes = [c.code for c in CATEGORIES if index in c.form_items]
        assert ws23.cell(row=r, column=3).value == "、".join(f"{c.code} {c.name}" for c in CATEGORIES if c.code in expected_codes)
    # index 1 / 2 / 14（01 类）
    for index in (1, 2, 14):
        r = 4 + index
        assert ws23.cell(row=r, column=4).value == 1
        assert ws23.cell(row=r, column=5).value == "已归档 1 份"
        assert "2023-06-01  双师型教师证书" in ws23.cell(row=r, column=6).value
    # 9 论文 / 10 著作教材（06 类 3 份：核心论文、教材、普通论文，按日期倒序）
    r9 = 4 + 9
    assert ws23.cell(row=r9, column=4).value == 3 and ws23.cell(row=r9, column=5).value == "已归档 3 份"
    list9 = ws23.cell(row=r9, column=6).value
    assert "高职数学教学改革论文" in list9 and "《高职数学》教材" in list9 and "课程思政教学论文" in list9
    assert list9.index("《高职数学》教材") < list9.index("高职数学教学改革论文")  # 2024-11-01 在 2024-10-01 之前
    # 缺失栏目 → 暂无归档材料
    r11 = 4 + 11
    assert ws23.cell(row=r11, column=4).value == 0 and ws23.cell(row=r11, column=5).value == "暂无归档材料"
    assert ws23.cell(row=r11, column=6).value == "—"
    # 第 23 项本人述职 → 关联生成稿
    r23 = 4 + 23
    assert ws23.cell(row=r23, column=2).value == "本人述职"
    assert "另见《本人述职_AI初稿.docx》" in ws23.cell(row=r23, column=6).value
    assert "2024年度考核登记表" in ws23.cell(row=r23, column=6).value

    # ---- Excel 达标体检 ----
    wsc = wb["达标体检"]
    notice_cell = cell_by_prefix(wsc, "⚠ 示例规则 · 非官方政策")
    assert notice_cell is not None and "仅用于演示" in notice_cell.value and "非官方" in notice_cell.value
    # 头部露出规则名、截止日
    assert any("讲师评审条件（示例模板）" in str(c.value) for row_cells in wsc.iter_rows() for c in row_cells if c.value)
    header_row = None
    for r in range(1, wsc.max_row + 1):
        if wsc.cell(row=r, column=1).value == "序号" and str(wsc.cell(row=r, column=2).value).startswith("条件"):
            header_row = r
            break
    assert header_row is not None
    assert [wsc.cell(row=header_row, column=c).value for c in range(1, 10)] == exporter.CRITERIA_HEADERS
    status_labels = []
    for idx, criterion in enumerate(report["criteria"], start=1):
        r = header_row + idx
        assert wsc.cell(row=r, column=1).value == idx
        assert str(wsc.cell(row=r, column=2).value).startswith(criterion["title"])
        assert wsc.cell(row=r, column=3).value == criterion["display_target"]
        assert wsc.cell(row=r, column=4).value == criterion["display_value"]
        assert wsc.cell(row=r, column=5).value == criterion["status_label"]
        status_labels.append(wsc.cell(row=r, column=5).value)
        assert wsc.cell(row=r, column=5).fill.fgColor.rgb is not None
    assert status_labels == [c["status_label"] for c in report["criteria"]]
    # 具体条件定位：论文已达标、继续教育进行中、教改缺口；evidence 列出真实材料（含已报）
    row_papers = next(r for r in range(header_row + 1, header_row + 15) if str(wsc.cell(row=r, column=2).value).startswith("第一作者论文"))
    assert wsc.cell(row=row_papers, column=5).value == "已达标"
    evidence_text = wsc.cell(row=row_papers, column=9).value
    assert "高职数学教学改革论文" in evidence_text and "课程思政教学论文" in evidence_text
    assert "《高职数学》教材" not in evidence_text
    row_edu = next(r for r in range(header_row + 1, header_row + 15) if str(wsc.cell(row=r, column=2).value).startswith("继续教育学时"))
    assert wsc.cell(row=row_edu, column=5).value == "进行中"
    assert wsc.cell(row=row_edu, column=6).value == "42 学时"
    row_reform = next(r for r in range(header_row + 1, header_row + 15) if str(wsc.cell(row=r, column=2).value).startswith("教改与课程建设项目"))
    assert wsc.cell(row=row_reform, column=5).value == "有缺口"
    row_tenure = next(r for r in range(header_row + 1, header_row + 15) if str(wsc.cell(row=r, column=2).value).startswith("任现职年限"))
    assert wsc.cell(row=row_tenure, column=9).value == "—（按画像任职日期计算）"
    # 材料范围：覆盖 7/12 类底库、23 项中覆盖 13 项
    row_scope = find_row(wsc, 1, "材料范围")
    assert row_scope is not None
    scope_text = wsc.cell(row=row_scope, column=3).value
    assert "10 份职称评聘材料" in scope_text and "覆盖 7/12 类底库" in scope_text and "23 项栏目覆盖 13/23 项" in scope_text
    assert any("条件总数 14" in str(c.value) and "已达标 9" in str(c.value) for row_cells in wsc.iter_rows() for c in row_cells if c.value)

    # ---- Excel 分类统计 ----
    wst = wb["分类统计"]
    assert wst["A1"].value == "职称申报材料分类统计"
    r_header = find_row(wst, 1, "类别编号")
    assert [wst.cell(row=r_header, column=c).value for c in range(1, 8)] == exporter.CATEGORY_HEADERS_TITLE
    r06 = next(r for r in range(r_header + 1, r_header + 14) if wst.cell(row=r, column=1).value == "06")
    assert wst.cell(row=r06, column=3).value == 3
    assert wst.cell(row=r06, column=5).value == 1  # 已封存的 06 类材料 1 份，仅展示
    r12 = next(r for r in range(r_header + 1, r_header + 14) if wst.cell(row=r, column=1).value == "12")
    assert wst.cell(row=r12, column=3).value == 2 and wst.cell(row=r12, column=5).value == 1
    r_total = next(r for r in range(r_header + 1, r_header + 16) if wst.cell(row=r, column=1).value == "合计")
    assert wst.cell(row=r_total, column=3).value == 10 and wst.cell(row=r_total, column=5).value == 2

    # ---- Excel 材料台账 ----
    wsl = wb["材料台账"]
    assert [wsl.cell(row=4, column=c).value for c in range(1, 15)] == exporter.MATERIAL_DETAIL_HEADERS
    assert wsl.max_row == 14
    rows_by_title = {wsl.cell(row=r, column=4).value: r for r in range(5, 15)}
    assert set(rows_by_title) == {x["title"] for x in copies}
    r_claimed = rows_by_title["高职数学教学改革论文"]
    assert wsl.cell(row=r_claimed, column=10).value == "2025年度已报"
    r_claimed2 = rows_by_title["2024年度考核登记表"]
    assert wsl.cell(row=r_claimed2, column=10).value == "2025年度已报"
    for r in range(5, 15):
        link = wsl.cell(row=r, column=4).hyperlink
        assert link is not None
        target = unquote(link.target)
        assert target.startswith("12类佐证材料/")
        assert (Path(result["excel"]).parent / target).is_file()

    # ---- Excel 使用说明 ----
    wsg = wb["使用说明"]
    assert wsg["A1"].value == "职称申报总台账 · 使用说明"
    guide_text = "\n".join(str(c.value) for row_cells in wsg.iter_rows() for c in row_cells if c.value is not None)
    assert "非官方" in guide_text and "示例规则" in guide_text
    assert "自定义规则" not in guide_text
    assert "23项对照" in guide_text and "达标体检" in guide_text

    # ---- Word 述职初稿 ----
    doc = Document(result["docx"])
    assert doc.paragraphs[0].text == "本人述职"
    assert "讲师职称申报" in doc.paragraphs[1].text
    notice_ps = [p.text for p in doc.paragraphs if "示例规则 · 非官方政策" in p.text]
    assert notice_ps and "仅用于演示" in notice_ps[0]
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert headings[:9] == [
        "一、个人基本情况", "二、思想政治与师德师风", "三、教学工作与继续教育", "四、教改与科研业绩",
        "五、获奖荣誉、学生工作与社会服务", "六、年度考核情况", "七、对照申报条件的达标情况",
        "八、存在不足与今后努力方向", "九、结语",
    ]
    assert headings[9] == "附表一：申报条件达标体检（依据当前规则）"
    assert headings[10] == "附表二：任现职以来业绩材料清单（与佐证副本序号一致）"
    text = all_doc_text(doc)
    for expected in ("张老师", "讲师评审条件（示例模板）", "非官方政策", "任现职 4.3 年", "教改与课程建设项目", "有缺口", "以上是本人任现职以来的述职情况"):
        assert expected in text, expected
    assert "教改与课程建设项目" in text
    assert annual_only.title not in text
    for item in copies:
        assert item["title"] in text
    # 表格：基本信息 + 体检附表（1 表头 + 14 条）+ 材料清单（1 表头 + 10 条）
    assert len(doc.tables) == 3
    assert len(doc.tables[0].rows) == 11 and doc.tables[0].rows[0].cells[0].text == "姓名"
    assert len(doc.tables[1].rows) == 15 and doc.tables[1].rows[0].cells[0].text == "序号"
    assert len(doc.tables[2].rows) == 11 and doc.tables[2].rows[0].cells[0].text == "序号"
    statuses_in_doc = [doc.tables[1].rows[i + 1].cells[4].text for i in range(14)]
    assert statuses_in_doc == [c["status_label"] for c in report["criteria"]]
    assert doc.tables[1].rows[1].cells[1].text.startswith("任现职年限")

    # ---- 重复导出 → 版本 _2，旧包不变；不触碰 claimed_records ----
    snap = dir_snapshot(pkg_dir)
    zip_bytes = zip_path.read_bytes()
    result2 = exporter.export_title(lib, rule_path="lecturer_criteria.yaml", as_of="2026-12-22")
    assert result2["version"] == 2 and result2["dir_name"] == f"职称申报包_{rule['name']}_2"
    assert dir_snapshot(pkg_dir) == snap and zip_path.read_bytes() == zip_bytes
    assert Path(result2["dir"]).name.endswith("_2")
    assert get_material(lib, paper_core.id).claimed_records == ["2025年度已报"]
    assert get_material(lib, assess_2024.id).claimed_records == ["2025年度已报"]
    events = list_events(lib, limit=20)
    assert any(e["kind"] == "export" and "职称申报包" in e["title"] for e in events)


# --------------------------------------------------------------------------- #
# 5. 职称导出：自定义规则 / 指定材料 / 空材料
# --------------------------------------------------------------------------- #


def test_export_title_custom_rule_explicit_materials_and_versioning(lib, profile):
    seed = seed_title_library(lib)
    custom = {
        "schema_version": 1,
        "id": "my_custom",
        "name": "校内自定义规则（测试）",
        "version": "2026.1",
        "target_title": "讲师",
        "current_title": "助教",
        "is_example": False,
        "description": "测试用自定义规则，非真实政策。",
        "scope": {"since": "appointment", "until": "as_of"},
        "criteria": [
            {
                "id": "papers", "title": "第一作者论文", "type": "count", "target": 1, "unit": "篇",
                "filters": {"categories": ["06"], "title_none": ["教材"], "field_contains": {"fields.author_rank": ["第一作者"]}},
            },
            {
                "id": "projects", "title": "主持项目", "type": "count", "target": 1, "unit": "项",
                "filters": {"categories": ["05"], "field_contains": {"fields.role": ["主持"]}},
            },
        ],
    }
    saved = rules.save_rule(lib.rules_dir / "my_custom.yaml", custom)

    # 指定材料（Material 对象，含已报论文）与自定义规则
    result = exporter.export_title(
        lib, rule_path="my_custom.yaml",
        materials=[seed["paper_core"], seed["paper_other"]], profile=profile, as_of="2026-12-22",
    )
    assert result["dir_name"] == "职称申报包_校内自定义规则（测试）"
    assert result["zip_name"] == "职称申报包_校内自定义规则（测试）.zip"
    assert result["count"] == 2
    assert result["material_ids"] == [seed["paper_core"].id, seed["paper_other"].id]
    assert result["rule"]["id"] == "my_custom" and result["rule"]["is_example"] is False
    assert result["rule"]["path"].endswith("my_custom.yaml")
    assert result["report"]["rule"]["is_example"] is False
    s = result["report"]["summary"]
    assert (s["total"], s["met"], s["gap"], s["in_progress"], s["unknown"]) == (2, 1, 1, 0, 0)
    assert s["overall"] == "gap" and s["gap_ids"] == ["projects"]
    assert result["warnings"] == []  # 非示例规则不应出现“示例规则”警告
    assert result["summary"]["source"] == "template"
    assert result["copies"] and [x["title"] for x in result["copies"]] == ["课程思政教学论文", "高职数学教学改革论文"]
    assert get_material(lib, seed["paper_core"].id).claimed_records == ["2025年度已报"]

    wb = load_workbook(result["excel"])
    assert wb.sheetnames == ["23项对照", "达标体检", "分类统计", "材料台账", "使用说明"]
    wsc = wb["达标体检"]
    all_cell_text = "\n".join(str(c.value) for row_cells in wsc.iter_rows() for c in row_cells if c.value is not None)
    assert "校内自定义规则（测试）" in all_cell_text
    assert "⚠ 示例规则" not in all_cell_text
    assert "自定义规则" in all_cell_text
    # 23 项仅 06 论文栏有材料
    ws23 = wb["23项对照"]
    r9 = 4 + 9
    assert ws23.cell(row=r9, column=4).value == 2
    assert "高职数学教学改革论文" in ws23.cell(row=r9, column=6).value
    wsg = wb["使用说明"]
    guide_text = "\n".join(str(c.value) for row_cells in wsg.iter_rows() for c in row_cells if c.value is not None)
    assert "自定义规则" in guide_text and "非官方" not in guide_text
    doc = Document(result["docx"])
    text = all_doc_text(doc)
    assert "示例规则 · 非官方政策" not in text
    assert "本稿为系统依据已归档材料自动生成的初稿" in text
    assert "教改与课程建设项目" not in text  # 自定义规则没有这条
    assert "主持项目" in text and "有缺口" in text
    # 仅选了 2 份材料：材料清单附表 2 行 + 表头
    assert len(doc.tables) == 3 and len(doc.tables[2].rows) == 3
    assert "高职数学教学改革论文" in text and "课程思政教学论文" in text
    assert "班主任聘书" not in text and "双师型教师证书" not in text

    # 用 ID 列表再次导出 → _2；内容一致但独立目录
    result2 = exporter.export_title(
        lib, rule_path=saved, materials=[seed["paper_core"].id, seed["paper_other"].id], profile=profile, as_of="2026-12-22",
    )
    assert result2["version"] == 2 and result2["dir_name"] == "职称申报包_校内自定义规则（测试）_2"
    assert result2["count"] == 2
    assert Path(result2["dir"]).is_dir() and Path(result["dir"]).is_dir()


def test_export_title_with_no_materials_still_produces_valid_package(tmp_path):
    lib = new_lib(tmp_path, "empty")
    set_profile(lib)
    result = exporter.export_title(lib, rule_path="lecturer_criteria.yaml", as_of="2026-12-22")
    assert result["count"] == 0 and result["material_ids"] == [] and result["copies"] == []
    assert result["dir_name"] == "职称申报包_讲师评审条件（示例模板）"
    pkg = Path(result["dir"])
    assert pkg.is_dir() and Path(result["zip"]).is_file()
    assert (pkg / "职称申报总台账.xlsx").is_file() and (pkg / "本人述职_AI初稿.docx").is_file()
    assert {p.name for p in Path(result["evidence_dir"]).iterdir()} == {cat.dirname for cat in CATEGORIES}
    wb = load_workbook(result["excel"])
    assert wb.sheetnames == ["23项对照", "达标体检", "分类统计", "材料台账", "使用说明"]
    ws23 = wb["23项对照"]
    assert ws23.max_row >= 27
    for index in range(1, 24):
        r = 4 + index
        assert ws23.cell(row=r, column=4).value == 0 and ws23.cell(row=r, column=5).value == "暂无归档材料"
    wsl = wb["材料台账"]
    assert wsl.max_row == 4  # 仅表头
    s = result["report"]["summary"]
    assert s["total"] == 14
    assert result["report"]["material_count"] == 0
    assert s["met"] == 2  # tenure（2022-09-01 → 2026-12-22 满 2 年）+ 年度考核无不合格记录（0 条）
    assert s["overall"] == "gap"
    doc = Document(result["docx"])
    text = all_doc_text(doc)
    assert "纳入统计的职称评聘材料共 0 份" in text
    assert "暂无归档" in text or "暂未归档" in text
    assert len(doc.tables) == 2  # 基本信息 + 体检附表；无材料清单附表
    import zipfile

    with zipfile.ZipFile(result["zip"]) as zf:
        assert zf.testzip() is None
        names = zf.namelist()
    root = result["dir_name"]
    assert f"{root}/职称申报总台账.xlsx" in names and f"{root}/本人述职_AI初稿.docx" in names
    for cat in CATEGORIES:
        assert f"{root}/12类佐证材料/{cat.dirname}/" in names


# --------------------------------------------------------------------------- #
# 6. AI 润色：成功 / 失败回退 / 数字守卫 / 未配置
# --------------------------------------------------------------------------- #


def test_export_annual_ai_success_failure_guard_and_unconfigured(tmp_path):
    lib = new_lib(tmp_path, "ai")
    set_profile(lib)
    a = add_material(lib, category="02", title="专题培训", effective_date="2026-03-01", score=24, unit="学时", fields={"hours": 24, "course_type": "专业课程"})
    b = add_material(lib, category="06", title="教学研究论文", effective_date="2026-04-01", fields={"author_rank": "第一作者", "level": "核心期刊"})
    common = dict(period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31", material_ids=[a.id, b.id], claim_after_export=False, use_ai=True)

    # 1) 成功：AI 返回合法 JSON、段落数一致、无新增数字 → 采用润色稿
    fake_ok = FakeAI("success")
    r1 = exporter.export_annual(
        lib, **common, ai_client=fake_ok,
        ai_settings={"enabled": True, "text_model": "fake-model", "base_url": "http://127.0.0.1:9/v1"},
    )
    assert len(fake_ok.calls) == 1
    assert fake_ok.calls[0]["kwargs"].get("model") == "fake-model"
    assert r1["summary"]["source"] == "ai" and r1["summary"]["ai_used"] is True
    assert r1["summary"]["ai_requested"] is True and r1["summary"]["model"] == "fake-model"
    assert r1["summary"]["fallback_reason"] == "" and r1["summary"]["warnings"] == []
    assert r1["warnings"] == []
    text1 = all_doc_text(Document(r1["docx"]))
    assert "【AI润色】" in text1 and "【AI润色】本年度" in text1
    # 标题/附表仍由模板与数据生成，不受 AI 影响
    assert Document(r1["docx"]).paragraphs[0].text == "2026年度个人工作总结"
    assert len(Document(r1["docx"]).tables) == 3
    assert "张老师" in text1 and "专题培训" in text1

    # 2) AI 调用异常 → 回退模板，导出仍成功
    fake_err = FakeAI("error")
    r2 = exporter.export_annual(lib, **common, ai_client=fake_err)
    assert r2["version"] == 2 and Path(r2["dir"]).is_dir()
    assert r2["summary"]["source"] == "template" and r2["summary"]["ai_used"] is False
    assert r2["summary"]["ai_requested"] is True
    assert "AI 调用失败" in r2["summary"]["fallback_reason"] and "模拟网络错误" in r2["summary"]["fallback_reason"]
    assert any("已回退模板" in w for w in r2["warnings"])
    text2 = all_doc_text(Document(r2["docx"]))
    assert "【AI润色】" not in text2
    assert "未使用 AI" in text2 and "模板初稿" in text2

    # 3) AI 编造草稿里没有的数字 → 数字守卫拦截并回退模板
    fake_bad = FakeAI("fabricate")
    r3 = exporter.export_annual(lib, **common, ai_client=fake_bad)
    assert r3["version"] == 3
    assert r3["summary"]["source"] == "template" and r3["summary"]["ai_used"] is False
    assert "不存在的数字" in r3["summary"]["fallback_reason"] and "99999" in r3["summary"]["fallback_reason"]
    assert any("已回退模板" in w for w in r3["warnings"])
    text3 = all_doc_text(Document(r3["docx"]))
    # 回退说明会透明地写出被拦截的新增数字；正文不得出现 AI 编造的“另获…大奖”或润色前缀
    assert "本人另获" not in text3 and "【AI润色】" not in text3
    assert "99999" in text3  # 仅作为回退原因出现在“文字润色”说明里

    # 4) AI 返回非 JSON → 回退模板
    r4 = exporter.export_annual(lib, **common, ai_client=FakeAI("badjson"))
    assert r4["version"] == 4 and r4["summary"]["source"] == "template"
    assert "无法解析为 JSON" in r4["summary"]["fallback_reason"]

    # 5) 未配置 AI（默认设置 disabled）且没有 ai_client → 直接回退模板，不报错
    r5 = exporter.export_annual(lib, **common)
    assert r5["version"] == 5 and r5["summary"]["source"] == "template"
    assert r5["summary"]["ai_used"] is False and r5["summary"]["ai_requested"] is True
    assert "未启用 AI" in r5["summary"]["fallback_reason"]
    assert r5["warnings"] and "已回退模板" in r5["warnings"][0]
    assert "未使用 AI" in all_doc_text(Document(r5["docx"]))

    # 以上各次均未封存
    assert get_material(lib, a.id).claimed_records == []
    assert get_material(lib, b.id).claimed_records == []


def test_export_title_ai_success_and_unconfigured_fallback(tmp_path):
    lib = new_lib(tmp_path, "title_ai")
    set_profile(lib)
    m1 = add_material(lib, category="02", title="专业课程培训", effective_date="2024-07-01", score=48, unit="学时", fields={"hours": 48, "course_type": "专业课程"})
    m2 = add_material(lib, category="06", title="教学研究论文", effective_date="2024-10-01", fields={"author_rank": "第一作者", "level": "核心期刊"})

    fake = FakeAI("success")
    r = exporter.export_title(
        lib, rule_path="lecturer_criteria.yaml", profile=get_active_profile(lib), as_of="2026-12-22",
        use_ai=True, ai_client=fake, ai_settings={"enabled": True, "text_model": "fake-title-model"},
    )
    assert len(fake.calls) == 1 and fake.calls[0]["kwargs"].get("model") == "fake-title-model"
    assert r["summary"]["source"] == "ai" and r["summary"]["ai_used"] is True
    assert r["summary"]["model"] == "fake-title-model"
    text = all_doc_text(Document(r["docx"]))
    assert "【AI润色】" in text and "本人述职" in text
    assert "非官方政策" in text  # 示例规则提示仍保留（AI 只改段落，章节/提示不动）
    assert r["report"]["material_count"] == 2

    # 未配置 AI → 回退模板
    r2 = exporter.export_title(
        lib, rule_path="lecturer_criteria.yaml", profile=get_active_profile(lib), as_of="2026-12-22", use_ai=True,
    )
    assert r2["version"] == 2
    assert r2["summary"]["source"] == "template" and r2["summary"]["ai_used"] is False
    assert "未启用 AI" in r2["summary"]["fallback_reason"]
    assert "【AI润色】" not in all_doc_text(Document(r2["docx"]))
    assert any("已回退模板" in w for w in r2["warnings"])


# --------------------------------------------------------------------------- #
# 7. 公式注入 / 危险文本按纯文本写入
# --------------------------------------------------------------------------- #


def test_formula_injection_content_is_written_as_text(tmp_path):
    lib = new_lib(tmp_path, "formula")
    set_profile(
        lib,
        name="张老师",
        school="+示例大学",
        department="@SUM(1,2)",
    )
    hostile_title = '=HYPERLINK("http://evil.example","点我")'
    a = add_material(
        lib, category="02", title=hostile_title, effective_date="2026-03-01",
        score=10, unit="学时", project_group="+SUM(A1:A2)", notes="=cmd|' /C calc'!A0",
        fields={"course_type": "=1+1", "hours": 10},
    )
    b = add_material(
        lib, category="06", title="+恶意论文", effective_date="2026-04-01",
        fields={"author_rank": "第一作者", "level": "@SUM(1,2)", "journal_or_publisher": "-2+3"},
        notes="-1+1 备注",
    )
    c = add_material(lib, category="08", title="-1+1 荣誉", effective_date="2026-05-01", fields={"award_level": "=evil"})

    r_annual = exporter.export_annual(
        lib, period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31",
        material_ids=[a.id, b.id, c.id], claim_after_export=False,
    )
    r_title = exporter.export_title(lib, rule_path="lecturer_criteria.yaml", as_of="2026-12-22")

    for result in (r_annual, r_title):
        wb = load_workbook(result["excel"])
        assert wb_has_formula(wb) == [], f"{result['kind']} 出现公式单元格"
        bad = dangerous_string_cells(wb)
        assert bad == [], f"{result['kind']} 危险文本未按文本写入：{bad[:3]}"
        # 重新加载后仍是字符串值
        all_values = [c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None]
        for hostile in (hostile_title, "+恶意论文", "-1+1 荣誉", "=cmd|' /C calc'!A0", "+SUM(A1:A2)"):
            assert hostile in all_values, f"{result['kind']} 缺少原文 {hostile!r}"
        # 不应存在任何 data_type='f' 的单元格
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    assert cell.data_type != "f", f"{ws.title}!{cell.coordinate}: {cell.value!r}"
    # 年度包另有 profile / 字段里的公式样式文本
    annual_values = [
        c.value
        for ws in load_workbook(r_annual["excel"]).worksheets
        for row in ws.iter_rows()
        for c in row
        if c.value is not None
    ]
    for hostile in ("@SUM(1,2)", "+示例大学"):
        assert hostile in annual_values, hostile

    # 年度明细：材料名称超链接显示文本是公式样式，但必须是文本类型；链接目标仍是相对路径
    ws2 = load_workbook(r_annual["excel"])["业绩明细"]
    r0 = 5 + min(range(len(r_annual["copies"])), key=lambda i: r_annual["copies"][i]["material_id"] != a.id)
    cell = ws2.cell(row=r0, column=4)
    assert cell.value == hostile_title and cell.data_type == "s"
    assert cell.hyperlink is not None and unquote(cell.hyperlink.target) == r_annual["copies"][r0 - 5]["rel_path"]
    # 材料名里的特殊字符已安全转义为文件名，副本真实存在
    assert Path(r_annual["copies"][r0 - 5]["path"]).is_file()
    assert "\\" not in r_annual["copies"][r0 - 5]["filename"] and "/" not in r_annual["copies"][r0 - 5]["filename"]
    # 年度的 业绩汇总 页里学校/部门也是文本类型
    ws_sum = load_workbook(r_annual["excel"])["业绩汇总"]
    values = {str(c.value): c for row_cells in ws_sum.iter_rows() for c in row_cells if c.value is not None}
    assert values["+示例大学"].data_type == "s"
    assert values["@SUM(1,2)"].data_type == "s"

    # Word 中按原文写入，不报错；ZIP 可正常打开
    import zipfile

    text_a = all_doc_text(Document(r_annual["docx"]))
    assert "+恶意论文" in text_a and "-1+1 荣誉" in text_a
    assert "=1+1" in text_a and "-2+3" in text_a  # 字段里的公式样式文本在 Word 中按原文展示
    text_t = all_doc_text(Document(r_title["docx"]))
    assert "+恶意论文" in text_t
    for result in (r_annual, r_title):
        with zipfile.ZipFile(result["zip"]) as zf:
            assert zf.testzip() is None
        assert Path(result["zip"]).is_file()


# --------------------------------------------------------------------------- #
# 8. summary 构建器可直接调用
# --------------------------------------------------------------------------- #


def test_summary_builders_and_renderers_directly(lib, profile):
    paper = add_material(lib, category="06", title="教学改革论文", effective_date="2024-10-01", fields={"author_rank": "第一作者", "level": "核心期刊", "journal_or_publisher": "教育与职业"})
    edu = add_material(lib, category="02", title="专业课程培训", effective_date="2024-07-01", start_date="2024-07-01", end_date="2024-07-10", score=48, unit="学时", fields={"hours": 48, "course_type": "专业课程"})
    mats = [paper, edu]
    pv = summary.profile_view(profile)

    adata = summary.build_annual_summary(
        lib, mats, profile, period_label="2026年度", start_date="2026-01-01", end_date="2026-12-31",
        generated_at="2026-12-22T21:00:00+08:00",
    )
    assert adata["kind"] == "annual" and adata["title"] == "2026年度个人工作总结"
    assert len(adata["sections"]) == 7
    assert [s["heading"] for s in adata["sections"]][0] == "一、总体情况"
    atext = summary.sections_to_text(adata["sections"])
    assert "共整理个人业绩材料 2 份" in atext and "教学改革论文" in atext and "专业课程培训" in atext
    assert "未启用 AI" in summary._generation_note(adata["generation"])
    assert adata["generation"]["source"] == "template" and adata["generation"]["ai_used"] is False
    assert len(adata["material_rows"]) == 2 and len(adata["category_rows"]) == 12
    adoc = summary.render_annual_docx(adata)
    assert adoc.paragraphs[0].text == "2026年度个人工作总结"
    assert len(adoc.tables) == 3
    assert "教学改革论文" in all_doc_text(adoc)

    report = rules.evaluate_title_report(lib, "lecturer_criteria.yaml", mats, profile, as_of="2026-12-22")
    tdata = summary.build_title_summary(lib, mats, profile, report, generated_at="2026-12-22T21:00:00+08:00")
    assert tdata["kind"] == "title" and tdata["title"] == "本人述职"
    assert len(tdata["sections"]) == 9
    assert tdata["is_example"] is True and "非官方" in tdata["notice"]
    ttext = summary.sections_to_text(tdata["sections"])
    assert "对照申报条件的达标情况" in ttext and "非官方政策" in ttext and "教学改革论文" in ttext
    assert len(tdata["criteria_rows"]) == len(report["criteria"]) == 14
    assert tdata["report"] is report
    tdoc = summary.render_title_docx(tdata)
    assert tdoc.paragraphs[0].text == "本人述职"
    assert len(tdoc.tables) == 3
    doc_text = all_doc_text(tdoc)
    assert "示例规则 · 非官方政策" in doc_text and "教学改革论文" in doc_text

    # 非法 report / 缺字段 → ValueError
    with pytest.raises(ValueError):
        summary.build_title_summary(lib, mats, profile, {"criteria": []})
