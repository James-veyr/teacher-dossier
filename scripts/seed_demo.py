"""生成「师材」演示材料库与历史盘扫描样本。

全部人物、单位、文章、证书、合同与图片均为虚构，仅用于功能演示。
用法：
  .venv\\Scripts\\python.exe scripts\\seed_demo.py --reset
  .venv\\Scripts\\python.exe scripts\\seed_demo.py --no-scan --reset
"""

from __future__ import annotations

import argparse
import io
import random
import shutil
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.bootstrap import ensure_library
from app.config import Library
from app.models import MaterialPayload
from app.services import archive, profiles, review, settings
from app.services.ledger import rebuild_ledger
from app.utils import json_dumps, now_iso

DEMO_NAME = "林书言"
DEMO_SCHOOL = "浙江工商职业技术学院"
DEMO_DEPT = "数字商务学院"
DEMO_EXCLUDES = ["沈知远", "顾清和", "陆嘉禾"]


# ---------------------------------------------------------------------------
# 文档生成器（合成、无真实个人数据）
# ---------------------------------------------------------------------------
def make_pdf(title: str, lines: list[str], *, kind: str = "certificate", pad_to: int = 0) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    if kind == "certificate":
        page.draw_rect(pymupdf.Rect(0, 0, 595, 842), color=None, fill=(0.995, 0.988, 0.955))
        page.draw_rect(pymupdf.Rect(28, 28, 567, 814), color=(0.80, 0.62, 0.30), width=2.2)
        page.draw_rect(pymupdf.Rect(37, 37, 558, 805), color=(0.88, 0.78, 0.52), width=0.8)
        page.draw_line(pymupdf.Point(150, 145), pymupdf.Point(445, 145), color=(0.78, 0.60, 0.28), width=1.0)
        title_color = (0.08, 0.30, 0.29)
        top = 70
    else:
        page.draw_rect(pymupdf.Rect(0, 0, 595, 842), color=None, fill=(0.99, 0.995, 0.992))
        page.draw_rect(pymupdf.Rect(0, 0, 595, 86), color=None, fill=(0.06, 0.30, 0.29))
        page.insert_textbox(
            pymupdf.Rect(44, 22, 551, 66),
            "浙江工商职业技术学院 · 教学科研材料",
            fontname="china-s",
            fontsize=13,
            color=(0.93, 0.97, 0.96),
            align=0,
        )
        title_color = (0.07, 0.23, 0.22)
        top = 118

    font = pymupdf.Font("china-s")
    page.insert_font(fontname="china-s", fontbuffer=font.buffer)
    # 标题自动缩放以适应宽度
    title_size = 25 if kind == "certificate" else 20
    while title_size > 12:
        rc = page.insert_textbox(
            pymupdf.Rect(55, top, 540, top + 75),
            title,
            fontname="china-s",
            fontsize=title_size,
            color=title_color,
            align=1,
            lineheight=1.25,
        )
        if rc >= 0:
            break
        title_size -= 2
    body_top = top + 92
    body = "\n".join(lines)
    size = 13.5 if kind == "certificate" else 11.5
    while size > 9:
        rc = page.insert_textbox(
            pymupdf.Rect(70, body_top, 525, 748),
            body,
            fontname="china-s",
            fontsize=size,
            color=(0.18, 0.20, 0.20),
            lineheight=1.75,
            align=0,
        )
        if rc >= 0:
            break
        size -= 0.8
    page.insert_textbox(
        pymupdf.Rect(70, 786, 525, 806),
        "DEMO · 演示数据，人物与材料均为虚构，仅用于功能测试",
        fontname="china-s",
        fontsize=7,
        color=(0.52, 0.56, 0.55),
        align=1,
    )
    if kind == "certificate":
        page.draw_circle(pymupdf.Point(454, 704), 40, color=(0.76, 0.20, 0.17), width=2.2)
        page.draw_circle(pymupdf.Point(454, 704), 33, color=(0.76, 0.20, 0.17), width=0.8)
        page.insert_textbox(
            pymupdf.Rect(420, 688, 488, 720),
            "演示专用章",
            fontname="china-s",
            fontsize=9.5,
            color=(0.76, 0.20, 0.17),
            align=1,
        )
    data = doc.tobytes(deflate=True)
    doc.close()
    if pad_to and len(data) < pad_to:
        data += b"\n%" + b"DEMO-PADDING-" * ((pad_to - len(data)) // 13 + 2)
    return data


def make_docx(title: str, lines: list[str], *, table: list[list[str]] | None = None) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    doc = Document()
    section = doc.sections[0]
    section.top_margin = Pt(48)
    section.bottom_margin = Pt(48)

    def set_font(run, name: str = "微软雅黑", size: float = 11, bold: bool = False, color: str | None = None):
        run.font.name = name
        run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
        run.font.size = Pt(size)
        run.bold = bold
        if color:
            run.font.color.rgb = RGBColor.from_string(color)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(title)
    set_font(r, "微软雅黑", 18, True, "0F4F4A")
    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r2 = p2.add_run(f"{DEMO_SCHOOL} · {DEMO_DEPT}")
    set_font(r2, "微软雅黑", 9.5, False, "64748B")
    for line in lines:
        para = doc.add_paragraph()
        para.paragraph_format.space_after = Pt(5)
        para.paragraph_format.line_spacing = 1.45
        r = para.add_run(line)
        set_font(r, "微软雅黑", 11)
    if table:
        tb = doc.add_table(rows=0, cols=len(table[0]))
        tb.style = "Table Grid"
        for row in table:
            cells = tb.add_row().cells
            for i, value in enumerate(row):
                cells[i].text = ""
                rr = cells[i].paragraphs[0].add_run(str(value))
                set_font(rr, "微软雅黑", 9.5)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fr = footer.add_run("DEMO · 演示数据，人物与材料均为虚构，仅用于功能测试")
    set_font(fr, "微软雅黑", 7.5, False, "94A3B8")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_xlsx(title: str, rows: list[list[Any]], *, headers: list[str]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "到款凭证"
    ws.merge_cells("A1:E1")
    ws["A1"] = title
    ws["A1"].font = Font(name="微软雅黑", size=16, bold=True, color="FFFFFF")
    ws["A1"].fill = PatternFill("solid", fgColor="0F4F4A")
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 32
    for c, h in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=c, value=h)
        cell.font = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0F766E")
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r_idx, row in enumerate(rows, start=4):
        for c_idx, val in enumerate(row, start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            cell.font = Font(name="微软雅黑", size=10)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = Border(
                left=Side(style="thin", color="D7E1DF"),
                right=Side(style="thin", color="D7E1DF"),
                top=Side(style="thin", color="D7E1DF"),
                bottom=Side(style="thin", color="D7E1DF"),
            )
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 34
    ws.column_dimensions["C"].width = 18
    ws.column_dimensions["D"].width = 16
    ws.column_dimensions["E"].width = 24
    ws["A12"] = "DEMO · 演示数据，人物与材料均为虚构，仅用于功能测试"
    ws["A12"].font = Font(name="微软雅黑", size=8, color="728580")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_image(title: str, lines: list[str], *, width: int = 1280, height: int = 880) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    font_regular = r"C:\Windows\Fonts\msyh.ttc"
    font_bold = r"C:\Windows\Fonts\msyhbd.ttc"
    title_font = ImageFont.truetype(font_bold, 46)
    body_font = ImageFont.truetype(font_regular, 30)
    small_font = ImageFont.truetype(font_regular, 19)

    # 温暖的证纸张底色 + 细边框
    img = Image.new("RGB", (width, height), (254, 249, 236))
    draw = ImageDraw.Draw(img)
    for y in range(height):
        k = y / max(1, height - 1)
        draw.line([(0, y), (width, y)], fill=(int(254 - 5 * k), int(249 - 7 * k), int(236 - 9 * k)))
    draw.rectangle([34, 34, width - 35, height - 35], outline=(194, 151, 80), width=4)
    draw.rectangle([46, 46, width - 47, height - 47], outline=(218, 188, 131), width=2)
    draw.line([(width // 2 - 180, 156), (width // 2 + 180, 156)], fill=(194, 151, 80), width=3)

    def center_text(y: int, text: str, font: Any, fill: tuple[int, int, int]):
        bbox = draw.textbbox((0, 0), text, font=font)
        draw.text(((width - (bbox[2] - bbox[0])) / 2, y), text, font=font, fill=fill)

    center_text(92, title, title_font, (22, 82, 76))
    y = 202
    for line in lines:
        if not line.strip():
            y += 18
            continue
        # 字符级折行，适配中文说明
        max_width = width - 190
        current = ""
        for ch in line:
            bbox = draw.textbbox((0, 0), current + ch, font=body_font)
            if bbox[2] - bbox[0] > max_width:
                draw.text((96, y), current, font=body_font, fill=(42, 48, 47))
                y += 52
                current = ch
            else:
                current += ch
        if current:
            draw.text((96, y), current, font=body_font, fill=(42, 48, 47))
            y += 58
    # 演示印章
    cx, cy, r = width - 160, height - 145, 76
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(184, 48, 40), width=4)
    draw.ellipse([cx - r + 10, cy - r + 10, cx + r - 10, cy + r - 10], outline=(184, 48, 40), width=2)
    seal_font = ImageFont.truetype(font_bold, 20)
    center_text(height - 150, "演示专用章", seal_font, (184, 48, 40))
    draw.text((60, height - 46), "DEMO · 演示数据，人物与材料均为虚构，仅用于功能测试", font=small_font, fill=(130, 138, 136))

    # 轻微噪点让图片更接近真实扫描并确保 > 30KB
    rng = random.Random(20261222)
    pixels = img.load()
    for _ in range(18000):
        x, y = rng.randrange(width), rng.randrange(height)
        rr, gg, bb = pixels[x, y]
        delta = rng.choice([-6, -4, 4, 6])
        pixels[x, y] = (max(0, min(255, rr + delta)), max(0, min(255, gg + delta)), max(0, min(255, bb + delta)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90, optimize=True)
    return buf.getvalue()


def make_txt(lines: list[str]) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# 演示材料数据
# ---------------------------------------------------------------------------
def archived_cases() -> list[dict[str, Any]]:
    """返回已归档演示材料列表（由脚本覆盖为确定的、与规则匹配的字段）。"""
    cases: list[dict[str, Any]] = []

    def add(
        filename: str,
        data: bytes,
        *,
        category: str,
        title: str,
        effective_date: str,
        fields: dict[str, Any],
        scenarios: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        score: float | None = None,
        unit: str = "",
        project_group: str = "",
        tags: list[str] | None = None,
        notes: str = "",
    ):
        cases.append(
            {
                "filename": filename,
                "data": data,
                "category": category,
                "title": title,
                "effective_date": effective_date,
                "start_date": start_date,
                "end_date": end_date,
                "fields": fields,
                "scenarios": scenarios or ["年度业绩", "职称评聘"],
                "score": score,
                "unit": unit,
                "project_group": project_group,
                "tags": tags or [],
                "notes": notes,
            }
        )

    # 01 基础资历与证书
    add(
        "2020-06-30_高校教师资格证书.pdf",
        make_pdf(
            "高等学校教师资格证书",
            [
                "持 证 人：林书言",
                "性    别：女        出生年月：1994年8月",
                "资格种类：高等学校教师资格",
                "任教学科：电子商务",
                "发证机关：浙江省教育厅",
                "证书编号：2020330004100321（演示）",
                "发证日期：2020年6月30日",
            ],
        ),
        category="01",
        title="高校教师资格证书",
        effective_date="2020-06-30",
        fields={
            "certificate_name": "高等学校教师资格证书",
            "issuing_org": "浙江省教育厅",
            "level": "高等学校教师资格",
            "major_or_degree": "电子商务",
            "certificate_no": "2020330004100321（演示）",
        },
        scenarios=["职称评聘"],
        tags=["资质", "教师资格"],
    )
    add(
        "2019-06-20_硕士研究生学历学位证书.pdf",
        make_pdf(
            "硕士研究生学历学位证书",
            [
                "学生姓名：林书言",
                "培养单位：浙江工商大学",
                "专    业：企业管理",
                "学    位：管理学硕士",
                "学    制：三年",
                "毕业日期：2019年6月20日",
                "证书编号：1035312019004128（演示）",
            ],
        ),
        category="01",
        title="硕士研究生学历学位证书",
        effective_date="2019-06-20",
        fields={
            "certificate_name": "硕士研究生学历学位证书",
            "issuing_org": "浙江工商大学",
            "level": "硕士研究生",
            "major_or_degree": "管理学硕士",
            "certificate_no": "1035312019004128（演示）",
        },
        scenarios=["职称评聘"],
        tags=["学历学位"],
    )
    add(
        "2024-11-15_双师型教师认定证书.pdf",
        make_pdf(
            "双师型教师认定证书",
            [
                "经学校认定，林书言 老师符合“双师型”教师认定条件。",
                "认定级别：中级（双师型）",
                "认定时间：2024年11月15日",
                "发证单位：浙江工商职业技术学院",
                "证书编号：SS2024-0186（演示）",
                "有效期限：2024年11月15日至2027年11月14日",
            ],
        ),
        category="01",
        title="双师型教师认定证书",
        effective_date="2024-11-15",
        fields={
            "certificate_name": "双师型教师认定证书",
            "level": "双师型",
            "issuing_org": "浙江工商职业技术学院",
            "certificate_no": "SS2024-0186（演示）",
            "valid_until": "2027-11-14",
        },
        scenarios=["职称评聘"],
        tags=["双师型", "资质"],
    )

    # 02 继续教育与培训
    add(
        "2025-12-20_2025年度继续教育学习证明.pdf",
        make_pdf(
            "2025年度继续教育学习证明",
            [
                "学 员：林书言",
                "组织单位：浙江工商职业技术学院",
                "培训项目：2025年度教师继续教育网络研修",
                "课程类型：专业课程",
                "学习时间：2025年1月1日至2025年12月20日",
                "学习学时：108学时",
                "学习情况：成绩合格",
                "证明单位：浙江工商职业技术学院教师教学发展中心",
                "出具日期：2025年12月20日",
            ],
            kind="doc",
        ),
        category="02",
        title="2025年度继续教育学习证明",
        effective_date="2025-12-20",
        start_date="2025-01-01",
        end_date="2025-12-20",
        fields={
            "project_name": "2025年度教师继续教育网络研修",
            "organizer": "浙江工商职业技术学院教师教学发展中心",
            "course_type": "专业课程",
            "hours": 108,
            "training_result": "合格",
        },
        score=108,
        unit="学时",
        tags=["继续教育"],
    )
    add(
        "2026-11-30_2026年度继续教育学习证明.pdf",
        make_pdf(
            "2026年度继续教育学习证明",
            [
                "学 员：林书言",
                "组织单位：浙江工商职业技术学院",
                "培训项目：2026年度教师继续教育网络研修",
                "课程类型：专业课程",
                "学习时间：2026年1月1日至2026年11月30日",
                "学习学时：126学时",
                "学习情况：成绩合格",
                "证明单位：浙江工商职业技术学院教师教学发展中心",
                "出具日期：2026年11月30日",
            ],
            kind="doc",
        ),
        category="02",
        title="2026年度继续教育学习证明",
        effective_date="2026-11-30",
        start_date="2026-01-01",
        end_date="2026-11-30",
        fields={
            "project_name": "2026年度教师继续教育网络研修",
            "organizer": "浙江工商职业技术学院教师教学发展中心",
            "course_type": "专业课程",
            "hours": 126,
            "training_result": "合格",
        },
        score=126,
        unit="学时",
        tags=["继续教育"],
    )

    # 03 教学工作与课时
    add(
        "2026-01-20_2025-2026学年第一学期教学工作任务书.docx",
        make_docx(
            "2025-2026学年第一学期教学工作任务书",
            [
                "任课教师：林书言",
                "学年：2025-2026学年        学期：第一学期",
                "承担课程：跨境电子商务实务",
                "授课班级：2024级跨境电子商务1班、2班",
                "班级人数：46人",
                "总课时：192课时",
                "教学业绩考核等级：优秀",
                "考核单位：浙江工商职业技术学院数字商务学院",
                "认定日期：2026年1月20日",
            ],
            table=[["项目", "内容", "认定结果"], ["授课任务", "跨境电子商务实务", "192课时"], ["教学业绩考核", "课堂教学质量与工作量综合评价", "优秀"]],
        ),
        category="03",
        title="2025-2026学年第一学期教学工作任务书",
        effective_date="2026-01-20",
        start_date="2025-09-01",
        end_date="2026-01-20",
        fields={
            "academic_year": "2025-2026学年",
            "semester": "第一学期",
            "course_name": "跨境电子商务实务",
            "class_size": 46,
            "total_hours": 192,
            "performance_level": "优秀",
        },
        score=192,
        unit="课时",
        tags=["教学工作"],
    )
    add(
        "2026-11-25_2026-2027学年第一学期教学工作任务书.docx",
        make_docx(
            "2026-2027学年第一学期教学工作任务书",
            [
                "任课教师：林书言",
                "学年：2026-2027学年        学期：第一学期",
                "承担课程：直播电商运营",
                "授课班级：2025级电子商务1班",
                "班级人数：42人",
                "总课时：144课时",
                "教学业绩考核等级：良好",
                "考核单位：浙江工商职业技术学院数字商务学院",
                "认定日期：2026年11月25日",
            ],
            table=[["项目", "内容", "认定结果"], ["授课任务", "直播电商运营", "144课时"], ["教学业绩考核", "课堂教学质量与工作量综合评价", "良好"]],
        ),
        category="03",
        title="2026-2027学年第一学期教学工作任务书",
        effective_date="2026-11-25",
        start_date="2026-09-01",
        end_date="2027-01-15",
        fields={
            "academic_year": "2026-2027学年",
            "semester": "第一学期",
            "course_name": "直播电商运营",
            "class_size": 42,
            "total_hours": 144,
            "performance_level": "良好",
        },
        score=144,
        unit="课时",
        tags=["教学工作"],
    )

    # 04 教改与团队建设
    add(
        "2025-12-30_数智化课程改革研究项目结题证书.pdf",
        make_pdf(
            "教改项目结题证书",
            [
                "项目名称：数智化背景下跨境电子商务课程改革研究",
                "项目级别：市厅级",
                "项目主持人：林书言",
                "项目经费：2.0万元",
                "项目周期：2024年5月1日至2025年12月30日",
                "结题结论：通过结题验收",
                "认定时间：2025年12月30日",
                "组织单位：浙江工商职业技术学院",
            ],
        ),
        category="04",
        title="数智化课程改革研究项目结题证书",
        effective_date="2025-12-30",
        start_date="2024-05-01",
        end_date="2025-12-30",
        fields={
            "project_name": "数智化背景下跨境电子商务课程改革研究",
            "level": "市厅级",
            "role": "主持",
            "completion_status": "结题",
            "funding_wan": 2.0,
        },
        score=2.0,
        unit="万元",
        project_group="PG-JG-2024-01",
        tags=["教改", "项目"],
    )
    add(
        "2026-10-20_校级教学创新团队立项通知.docx",
        make_docx(
            "关于公布2026年校级教学创新团队立项名单的通知",
            [
                "各二级学院：",
                "经个人申报、学院推荐、专家评审，决定立项建设“数字商务教学创新团队”等团队。",
                "团队名称：数字商务教学创新团队",
                "项目级别：校级",
                "建设周期：2026年10月1日至2029年9月30日",
                "团队负责人：其他成员（演示）",
                "主要参与人：林书言",
                "项目状态：在研",
                "认定时间：2026年10月20日",
            ],
            table=[["团队名称", "级别", "建设周期", "林书言角色"], ["数字商务教学创新团队", "校级", "2026.10—2029.09", "参与"]],
        ),
        category="04",
        title="校级教学创新团队立项通知",
        effective_date="2026-10-20",
        start_date="2026-10-01",
        end_date="2029-09-30",
        fields={
            "project_name": "数字商务教学创新团队",
            "level": "校级",
            "role": "参与",
            "completion_status": "在研",
        },
        project_group="PG-TD-2026-02",
        tags=["教改", "团队"],
    )

    # 05 科研项目与横向
    add(
        "2025-09-10_横向技术开发合同_智慧仓储数据分析系统.pdf",
        make_pdf(
            "技术开发（委托）合同",
            [
                "合同名称：智慧仓储数据分析系统开发",
                "委托单位：宁波甬链供应链管理有限公司（演示）",
                "受托单位：浙江工商职业技术学院",
                "项目负责人：林书言",
                "项目类型：横向",
                "合同金额：人民币12.0万元",
                "项目周期：2025年9月10日至2026年9月30日",
                "合同状态：在研",
                "签订日期：2025年9月10日",
            ],
            kind="doc",
        ),
        category="05",
        title="智慧仓储数据分析系统开发横向技术开发合同",
        effective_date="2025-09-10",
        start_date="2025-09-10",
        end_date="2026-09-30",
        fields={
            "project_name": "智慧仓储数据分析系统开发",
            "client_or_funder": "宁波甬链供应链管理有限公司（演示）",
            "level": "横向",
            "role": "主持",
            "amount_wan": 12.0,
            "completion_status": "在研",
        },
        score=12.0,
        unit="万元",
        project_group="PG-KY-2025-03",
        tags=["横向项目", "项目"],
        notes="该横向合同跨 2025—2026 年，已纳入 2025 年度申报并封存，用于演示跨年防重复申报。",
    )
    add(
        "2026-11-18_横向项目到款凭证_智慧仓储数据分析系统.xlsx",
        make_xlsx(
            "横向科研项目到款凭证",
            [
                ["到款日期", "2026年11月18日", "12.0", "6.0", "本条为演示数据"],
                ["付款单位", "宁波甬链供应链管理有限公司（演示）", "", "", ""],
                ["项目名称", "智慧仓储数据分析系统开发", "", "", ""],
                ["项目负责人", "林书言", "", "", ""],
                ["到款金额", "人民币陆万元整（¥60,000.00）", "", "", ""],
                ["项目类型", "横向", "", "", ""],
            ],
            headers=["凭证字段", "内容", "合同金额（万元）", "本次到款（万元）", "备注"],
        ),
        category="05",
        title="智慧仓储数据分析系统横向项目到款凭证",
        effective_date="2026-11-18",
        start_date="2026-11-18",
        end_date="2026-11-18",
        fields={
            "project_name": "智慧仓储数据分析系统开发",
            "client_or_funder": "宁波甬链供应链管理有限公司（演示）",
            "level": "横向",
            "role": "主持",
            "amount_wan": 6.0,
            "completion_status": "在研",
        },
        score=6.0,
        unit="万元",
        project_group="PG-KY-2025-03",
        tags=["横向项目", "到款"],
    )

    # 06 论文与著作教材
    add(
        "2026-03-15_跨境电商直播对消费者购买意愿的影响研究_第一作者.pdf",
        make_pdf(
            "跨境电商直播对消费者购买意愿的影响研究",
            [
                "作    者：林书言（第一作者）",
                "作者排序：1/2",
                "期刊名称：商业经济研究",
                "期刊级别：核心期刊",
                "发表时间：2026年3月15日",
                "卷期页码：2026年第6期，第112—116页",
                "摘要：基于 SOR 理论，实证分析跨境直播场景中主播专业性、互动性与消费者信任对购买意愿的作用机制。",
                "检索证明：已被中国知网（CNKI）收录。",
                "DOI：10.0000/demo.2026.06.018（演示）",
            ],
            kind="doc",
        ),
        category="06",
        title="跨境电商直播对消费者购买意愿的影响研究",
        effective_date="2026-03-15",
        fields={
            "title": "跨境电商直播对消费者购买意愿的影响研究",
            "journal_or_publisher": "商业经济研究",
            "level": "核心期刊",
            "author_rank": "第一作者",
            "author_order": "1/2",
            "publication_date": "2026-03-15",
        },
        project_group="PG-LW-2026-01",
        tags=["核心期刊", "论文"],
    )
    add(
        "2025-05-20_高职院校数字商务人才培养路径研究_第一作者.pdf",
        make_pdf(
            "高职院校数字商务人才培养路径研究",
            [
                "作    者：林书言（第一作者）",
                "作者排序：1/2",
                "期刊名称：教育与职业",
                "期刊级别：普通期刊",
                "发表时间：2025年5月20日",
                "卷期页码：2025年第10期，第58—62页",
                "摘要：从产教融合、课程重构与师资建设三个维度，分析高职数字商务人才培养的实践路径。",
            ],
            kind="doc",
        ),
        category="06",
        title="高职院校数字商务人才培养路径研究",
        effective_date="2025-05-20",
        fields={
            "title": "高职院校数字商务人才培养路径研究",
            "journal_or_publisher": "教育与职业",
            "level": "普通期刊",
            "author_rank": "第一作者",
            "author_order": "1/2",
            "publication_date": "2025-05-20",
        },
        project_group="PG-LW-2025-02",
        tags=["论文"],
    )
    add(
        "2025-08-01_跨境电子商务实务_规划教材参编证明.pdf",
        make_pdf(
            "教材参编证明",
            [
                "教材名称：跨境电子商务实务（规划教材）",
                "主    编：其他作者（演示）",
                "参编人员：林书言",
                "作者排序：3/5",
                "出 版 社：高等教育出版社",
                "出版时间：2025年8月1日",
                "ISBN：978-7-04-000000-0（演示）",
                "参编字数：约4.2万字",
            ],
            kind="doc",
        ),
        category="06",
        title="跨境电子商务实务规划教材参编证明",
        effective_date="2025-08-01",
        fields={
            "title": "跨境电子商务实务",
            "journal_or_publisher": "高等教育出版社",
            "level": "规划教材",
            "author_rank": "参编",
            "author_order": "3/5",
            "issn_isbn": "978-7-04-000000-0（演示）",
        },
        scenarios=["职称评聘"],
        project_group="PG-JC-2025-03",
        tags=["教材"],
    )

    # 07 专利软著与标准
    add(
        "2026-08-12_跨境电商选品辅助系统软件著作权证书.pdf",
        make_pdf(
            "计算机软件著作权登记证书",
            [
                "软件名称：跨境电商选品辅助系统 V1.0",
                "著作权人：林书言",
                "开发完成日期：2026年5月18日",
                "首次发表日期：2026年6月2日",
                "权利取得方式：原始取得",
                "权利范围：全部权利",
                "登记号：2026SR0456123（演示）",
                "证书编号：软著登字第2026000001号（演示）",
                "批准日期：2026年8月12日",
            ],
        ),
        category="07",
        title="跨境电商选品辅助系统软件著作权证书",
        effective_date="2026-08-12",
        fields={
            "achievement_name": "跨境电商选品辅助系统 V1.0",
            "certificate_no": "2026SR0456123（演示）",
            "level": "软件著作权",
            "inventor_rank": "第一发明人",
            "status": "已登记",
            "approved_date": "2026-08-12",
        },
        tags=["软件著作权"],
    )

    # 08 个人获奖与荣誉
    add(
        "2026-04-25_校级教学能力比赛二等奖证书.pdf",
        make_pdf(
            "荣誉证书",
            [
                "林书言 老师：",
                "在2026年校级教学能力比赛中，凭借《跨境电商直播运营》教学作品荣获二等奖。",
                "获奖级别：校级",
                "获奖等级：二等奖",
                "获奖时间：2026年4月25日",
                "授奖单位：浙江工商职业技术学院",
                "特发此证，以资鼓励。",
            ],
        ),
        category="08",
        title="校级教学能力比赛二等奖证书",
        effective_date="2026-04-25",
        fields={
            "award_name": "2026年校级教学能力比赛",
            "award_level": "校级",
            "award_grade": "二等奖",
            "issuing_org": "浙江工商职业技术学院",
            "ranking": "1/1",
            "award_date": "2026-04-25",
        },
        tags=["获奖", "教学能力比赛"],
    )
    add(
        "2025-09-10_校级优秀教师荣誉证书.pdf",
        make_pdf(
            "荣誉证书",
            [
                "林书言 老师：",
                "荣获2025年度校级“优秀教师”荣誉称号。",
                "荣誉级别：校级",
                "获奖时间：2025年9月10日",
                "授奖单位：浙江工商职业技术学院",
            ],
        ),
        category="08",
        title="2025年度校级优秀教师荣誉证书",
        effective_date="2025-09-10",
        fields={
            "award_name": "2025年度校级优秀教师",
            "award_level": "校级",
            "award_grade": "荣誉",
            "issuing_org": "浙江工商职业技术学院",
            "ranking": "1/1",
            "award_date": "2025-09-10",
        },
        tags=["荣誉", "优秀教师"],
    )

    # 10 学生工作与思政
    add(
        "2024-09-01_班主任聘书_2024级跨境电子商务1班.pdf",
        make_pdf(
            "班主任聘书",
            [
                "兹聘任 林书言 老师为2024级跨境电子商务1班班主任。",
                "聘期：2024年9月1日至2026年8月31日",
                "所带班级：2024级跨境电子商务1班",
                "班级人数：45人",
                "工作成果：所带班级获评2025年度校级先进班集体",
                "聘任单位：浙江工商职业技术学院数字商务学院",
                "聘任日期：2024年9月1日",
            ],
        ),
        category="10",
        title="班主任聘书（2024级跨境电子商务1班）",
        effective_date="2024-09-01",
        start_date="2024-09-01",
        end_date="2026-08-31",
        fields={
            "position": "班主任",
            "class_or_group": "2024级跨境电子商务1班",
            "outcome": "获评2025年度校级先进班集体",
            "student_count": 45,
        },
        project_group="PG-BZR-2024-01",
        tags=["班主任", "学生工作"],
    )

    # 11 社会服务与培训
    add(
        "2026-07-15_社区数字技能公益培训证明.docx",
        make_docx(
            "社区数字技能公益培训证明",
            [
                "培训名称：“数字助老·乐享生活”社区数字技能公益培训",
                "主讲教师：林书言",
                "服务形式：公益培训",
                "服务地点：宁波市鄞州区钟公庙街道（演示）",
                "承担任务：主讲短视频电商入门与智能购物应用课程",
                "服务时间：2026年7月5日至2026年7月15日",
                "服务课时：12学时",
                "服务人次：60人次",
                "证明单位：宁波市鄞州区钟公庙街道社区教育中心（演示）",
                "出具日期：2026年7月15日",
            ],
        ),
        category="11",
        title="社区数字技能公益培训证明",
        effective_date="2026-07-15",
        start_date="2026-07-05",
        end_date="2026-07-15",
        fields={
            "service_form": "公益培训",
            "location": "宁波市鄞州区钟公庙街道（演示）",
            "task": "主讲短视频电商入门与智能购物应用课程",
            "hours": 12,
            "beneficiaries": 60,
        },
        score=12,
        unit="学时",
        tags=["社会服务", "公益培训"],
    )

    # 12 年度考核与述职
    for year, level in [(2023, "优秀"), (2024, "合格"), (2025, "优秀")]:
        add(
            f"{year}-12-30_{year}年度考核登记表.pdf",
            make_pdf(
                f"{year}年度考核登记表",
                [
                    f"考核年度：{year}年度",
                    "姓    名：林书言",
                    "工作单位：浙江工商职业技术学院",
                    "岗位类别：专业技术岗位（专任教师）",
                    f"考核等次：{level}",
                    "考核结果：经个人总结、民主测评、单位考核领导小组审定。",
                    "考核意见：该同志认真履行岗位职责，教学科研工作成效明显。",
                    "考核单位：浙江工商职业技术学院",
                    f"考核日期：{year}年12月30日",
                ],
                kind="doc" if year == 2025 else "certificate",
            ),
            category="12",
            title=f"{year}年度考核登记表",
            effective_date=f"{year}-12-30",
            fields={
                "assessment_year": str(year),
                "employer": "浙江工商职业技术学院",
                "assessment_level": level,
                "report_type": "年度考核表",
                "review_comment": "认真履行岗位职责，教学科研工作成效明显。",
            },
            tags=["年度考核"],
        )
    return cases


def seed_materials(lib: Library, profile_id: int) -> dict[str, int]:
    """通过正常上传 → 复核 → 归档流水线写入演示材料。"""
    ids: dict[str, int] = {}
    cases = archived_cases()
    for case in cases:
        res = review.submit_upload(lib, case["filename"], case["data"], use_ai=False)
        if res.get("status") != "created":
            raise RuntimeError(f"演示材料未能进入复核台：{case['filename']} -> {res}")
        item = res["review"]
        overrides = {
            "category": case["category"],
            "title": case["title"],
            "effective_date": case["effective_date"],
            "start_date": case["start_date"],
            "end_date": case["end_date"],
            "project_group": case["project_group"],
            "scenarios": case["scenarios"],
            "score_or_amount": case["score"],
            "amount_unit": case["unit"],
            "fields": case["fields"],
            "notes": case["notes"],
            "tags": case["tags"],
        }
        payload = MaterialPayload.from_proposal(item.proposal, ownership="own", overrides=overrides)
        payload.subject_name = DEMO_NAME
        payload.ownership_evidence = f"演示材料：正文明确标注 {DEMO_NAME}，主体归属本人。"
        payload.confidence = 0.96
        material = archive.archive_review(lib, item.id, payload)
        ids[case["filename"]] = material.id
    return ids


def seed_history(history_dir: Path) -> None:
    history_dir.mkdir(parents=True, exist_ok=True)
    (history_dir / "教务材料").mkdir(parents=True, exist_ok=True)
    (history_dir / "微信接收").mkdir(parents=True, exist_ok=True)
    (history_dir / "同事范本").mkdir(parents=True, exist_ok=True)
    (history_dir / "公共模板").mkdir(parents=True, exist_ok=True)

    award_pdf = make_pdf(
        "荣誉证书",
        [
            "林书言 老师：",
            "指导学生在2026年浙江省职业院校技能大赛“电子商务”赛项中荣获二等奖。",
            "获奖级别：省级",
            "获奖等级：二等奖",
            "参赛学生：陈一诺、周子涵（演示）",
            "指导排名：1/2",
            "获奖时间：2026年5月20日",
            "特发此证，以资鼓励。",
        ],
        pad_to=42000,
    )
    (history_dir / "教务材料" / "2026-05-20_指导学生技能大赛获奖证书.pdf").write_bytes(award_pdf)

    blind_img = make_image(
        "2026年暑期教师企业实践培训结业证书",
        [
            "林书言 老师：",
            "于2026年7月1日至2026年7月15日参加“数字商务教师企业实践研修班”，完成规定课程，成绩合格，准予结业。",
            "培训学时：40学时",
            "组织单位：浙江工商职业技术学院",
            "结业日期：2026年7月15日",
        ],
    )
    (history_dir / "微信接收" / "微信图片_20260701001.jpg").write_bytes(blind_img)

    other_pdf = make_pdf(
        "荣誉证书",
        [
            "沈知远 老师：",
            "在2026年校级教学能力比赛中荣获一等奖。",
            "获奖时间：2026年3月12日",
            "授奖单位：浙江工商职业技术学院",
        ],
        pad_to=41000,
    )
    (history_dir / "同事范本" / "2026-03-12_沈知远教学能力比赛获奖证书.pdf").write_bytes(other_pdf)

    (history_dir / "公共模板" / "通用证明模板.txt").write_text(
        "兹证明×××同志在我单位从事××工作，特此证明。\n（公共模板，不应纳入本人材料库）\n",
        encoding="utf-8",
    )
    (history_dir / "教务材料" / "教务随手记.txt").write_text(
        "本周会议安排：周一下午三点，地点行政楼第二会议室；请带好笔记本。\n", encoding="utf-8"
    )


def configure_demo(lib: Library, history_dir: Path) -> None:
    settings.save_funnel_settings(
        lib,
        {
            **settings.get_funnel_settings(lib),
            "whitelist": [str(history_dir)],
            "blacklist": [str(history_dir / "公共模板")],
            "extensions": list(settings.SUPPORTED_EXTENSIONS),
            "min_size_kb": 30,
            "max_size_mb": 100,
            "schedule_enabled": False,
            "schedule_cron": "0 22 * * 0",
            "schedule_scope": "incremental",
            "scan_scenarios": ["年度业绩", "职称评聘"],
            "max_ai_candidates": 60,
            "copy_other_to_quarantine": True,
        },
    )
    settings.set_watcher_enabled(lib, True)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成师材演示材料库")
    parser.add_argument("--home", default=str(PROJECT_ROOT / "demo" / "个人业绩与职称材料库"))
    parser.add_argument("--config-dir", default=str(PROJECT_ROOT / "demo" / "config"))
    parser.add_argument("--history-dir", default=str(PROJECT_ROOT / "demo" / "历史盘样本"))
    parser.add_argument("--reset", action="store_true", help="清空并重建演示目录（只允许 demo 路径）")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-scan", action="store_true", help="只建演示底库，不运行首次历史盘扫描")
    args = parser.parse_args()

    root = Path(args.home).resolve()
    cfg = Path(args.config_dir).resolve()
    history_dir = Path(args.history_dir).resolve()
    if args.reset:
        for target in (root, cfg, history_dir):
            if target.exists():
                if "demo" not in {p.lower() for p in target.parts} and not args.force:
                    raise SystemExit(f"拒绝删除非 demo 目录：{target}（如确需删除请加 --force）")
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "app.yaml").write_text(
        "# 演示环境配置（人物与材料均为虚构）\n"
        f"library_root: '{root}'\n",
        encoding="utf-8",
    )

    lib = Library(root=root, config_dir=cfg)
    ensure_library(lib)
    # 清理初始化时可能创建的空总台账，等待归档后自动重建
    active = profiles.get_active_profile(lib)
    profile = profiles.save_profile(
        lib,
        {
            "label": "演示画像 · 林书言",
            "name": DEMO_NAME,
            "aliases": ["林老师"],
            "department": DEMO_DEPT,
            "school": DEMO_SCHOOL,
            "exclude_names": DEMO_EXCLUDES,
            "current_title": "助教",
            "target_title": "讲师",
            "appointment_date": "2022-09-01",
        },
        profile_id=active.id,
        make_active=True,
    )
    print(f"演示画像：{profile.name}（{profile.school} / {profile.department}）")
    started = time.time()
    ids = seed_materials(lib, profile.id)
    print(f"已生成并归档 {len(ids)} 份演示材料（{time.time() - started:.1f}s）")
    # 演示跨年防重复：将 2025 年申报的横向合同封存，但保留 2025—2026 跨年周期
    for fname, mid in ids.items():
        if fname.startswith("2025-09-10_横向技术开发合同"):
            archive.claim_materials(lib, [mid], "2025年度业绩已报")
            break
    seed_history(history_dir)
    configure_demo(lib, history_dir)

    if not args.no_scan:
        try:
            from app.services import scanner

            job = scanner.start_scan_job(lib, mode="manual", scope="full", triggered_by="demo")
            deadline = time.time() + 240
            while time.time() < deadline:
                current = scanner.get_job(lib, job.id)
                if current is None or current.status in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.8)
            current = scanner.get_job(lib, job.id)
            if current:
                print(f"首次历史盘扫描：job #{current.id} {current.status}，stats={json_dumps(current.stats)}")
                if current.error:
                    print("扫描错误：", current.error)
        except Exception as exc:  # noqa: BLE001
            print(f"[提示] 未完成首次扫描（可稍后在界面点击）：{type(exc).__name__}: {exc}")

    rebuild_ledger(lib)
    print(f"演示材料库：{root}")
    print(f"历史盘样本：{history_dir}")
    print("运行演示：.\\scripts\\run_demo.ps1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
