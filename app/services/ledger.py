"""全量业绩总台账（自动同步）导出。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.config import Library
from app.constants import (
    ANNUAL_SCENARIO,
    CATEGORIES,
    CATEGORY_BY_CODE,
    OWNERSHIP_LABELS,
    TITLE_SCENARIO,
)
from app.errors import ExportError
from app.services.materials import list_materials
from app.services.office_utils import (
    AMBER,
    AMBER_SOFT,
    CELL_BORDER,
    CENTER,
    FONT_CN,
    LEFT,
    MUTED,
    RIGHT,
    SLATE,
    TEAL,
    TEAL_DARK,
    TEAL_PALE,
    TEAL_SOFT,
    WHITE,
    add_hyperlink,
    add_title,
    auto_width,
    default_page_setup,
    set_value,
    style_data_cell,
    style_header_row,
)
from app.utils import format_cn_datetime, now_iso

LEDGER_HEADERS = [
    "序号",
    "类别编号",
    "材料类别",
    "材料名称",
    "认定日期",
    "起止周期",
    "适用场景",
    "已申报记录",
    "量化指标",
    "关联项目组",
    "主体归属",
    "材料来源",
    "原始文件名",
    "归档相对路径",
    "本地文件",
]


def _period_text(start: str | None, end: str | None) -> str:
    if start and end and start != end:
        return f"{start} ~ {end}"
    return start or end or "—"


def _score_text(score: float | None, unit: str) -> str:
    if score is None:
        return "—"
    number = f"{score:g}"
    return f"{number} {unit}".strip()


def _build_workbook(lib: Library) -> Workbook:
    materials = list_materials(lib)
    wb = Workbook()
    wb.properties.title = "全量业绩总台账（自动同步）"
    wb.properties.creator = "师材 · 高校教师材料智能管理系统"
    wb.properties.description = "由本地材料库自动生成；请勿直接编辑，人工修改应在系统内完成。"
    ws = wb.active
    ws.title = "全量业绩总台账"
    subtitle = (
        f"共 {len(materials)} 份材料 · 数据源 {lib.db_path.name} · 自动同步于 {format_cn_datetime(now_iso())} · "
        "本表由系统自动生成，请勿直接编辑"
    )
    add_title(ws, "全量业绩总台账（自动同步）", subtitle, len(LEDGER_HEADERS))
    header_row = 4
    style_header_row(ws, header_row, LEDGER_HEADERS)
    for idx, m in enumerate(materials, start=1):
        row = header_row + idx
        abs_path = (lib.root / m.stored_path).resolve()
        values: list[object] = [
            idx,
            m.category,
            CATEGORY_BY_CODE.get(m.category).name if m.category in CATEGORY_BY_CODE else m.category,
            m.title,
            m.effective_date or "—",
            _period_text(m.start_date, m.end_date),
            "、".join(m.scenarios) or "—",
            "、".join(m.claimed_records) or "—",
            _score_text(m.score_or_amount, m.amount_unit),
            m.project_group or "—",
            OWNERSHIP_LABELS.get(m.ownership, m.ownership),
            m.source,
            m.original_name,
            m.stored_path,
            "打开文件",
        ]
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col)
            set_value(cell, value)
            style_data_cell(
                cell,
                row_index=idx,
                align=CENTER if col in (1, 2, 5, 6, 11, 12, 15) else LEFT,
            )
        # 材料名称与“本地文件”都附带指向归档文件的本地超链接
        name_cell = ws.cell(row=row, column=4)
        add_hyperlink(name_cell, abs_path.as_uri(), m.title)
        open_cell = ws.cell(row=row, column=15)
        add_hyperlink(open_cell, abs_path.as_uri(), "打开文件")
        # 已报状态以浅琥珀色提示
        if m.is_annual_claimed:
            claim_cell = ws.cell(row=row, column=8)
            claim_cell.fill = PatternFill("solid", fgColor=AMBER_SOFT)
            claim_cell.font = Font(name=FONT_CN, size=9.5, color=AMBER, bold=True)
        ws.row_dimensions[row].height = 28
    if not materials:
        ws.merge_cells(start_row=5, start_column=1, end_row=5, end_column=len(LEDGER_HEADERS))
        cell = ws.cell(row=5, column=1)
        set_value(cell, "暂无已归档材料。请在「智能归档」上传材料，或在「人工复核台」确认归档。")
        cell.font = Font(name=FONT_CN, size=11, color=MUTED)
        cell.alignment = CENTER
        ws.row_dimensions[5].height = 46
    ws.freeze_panes = f"A{header_row + 1}"
    ws.auto_filter.ref = f"A{header_row}:O{max(header_row, header_row + len(materials))}"
    auto_width(ws, min_width=10, max_width=32)
    for col, width in {"A": 8, "B": 9, "C": 17, "D": 34, "E": 13, "F": 22, "H": 22, "J": 18, "K": 10, "L": 11, "M": 30, "N": 38, "O": 13}.items():
        ws.column_dimensions[col].width = width
    default_page_setup(ws)
    ws.print_title_rows = f"1:{header_row}"

    # 分类统计表
    stats = wb.create_sheet("分类统计")
    add_title(stats, "材料分类统计", f"按 12 类标准底库汇总 · 共 {len(materials)} 份", 7)
    style_header_row(stats, 4, ["类别编号", "材料类别", "材料数", "年度业绩", "职称评聘", "聘期考核", "已封存年度材料"])
    for idx, cat in enumerate(CATEGORIES, start=1):
        items = [m for m in materials if m.category == cat.code]
        row = 4 + idx
        vals = [
            cat.code,
            cat.name,
            len(items),
            sum(1 for m in items if ANNUAL_SCENARIO in m.scenarios),
            sum(1 for m in items if TITLE_SCENARIO in m.scenarios),
            sum(1 for m in items if "聘期考核" in m.scenarios),
            sum(1 for m in items if m.is_annual_claimed),
        ]
        for col, v in enumerate(vals, start=1):
            c = stats.cell(row=row, column=col)
            set_value(c, v)
            style_data_cell(c, row_index=idx, align=LEFT if col == 2 else CENTER)
    total_row = 4 + len(CATEGORIES) + 1
    stats.cell(row=total_row, column=1, value="合计")
    stats.merge_cells(start_row=total_row, start_column=1, end_row=total_row, end_column=2)
    totals = [
        len(materials),
        sum(1 for m in materials if ANNUAL_SCENARIO in m.scenarios),
        sum(1 for m in materials if TITLE_SCENARIO in m.scenarios),
        sum(1 for m in materials if "聘期考核" in m.scenarios),
        sum(1 for m in materials if m.is_annual_claimed),
    ]
    for col, v in enumerate(totals, start=3):
        set_value(stats.cell(row=total_row, column=col), v)
    for col in range(1, 8):
        c = stats.cell(row=total_row, column=col)
        c.font = Font(name=FONT_CN, size=10, bold=True, color=TEAL_DARK)
        c.fill = PatternFill("solid", fgColor=TEAL_SOFT)
        c.alignment = CENTER
        c.border = CELL_BORDER
    for col, width in {"A": 10, "B": 24, "C": 11, "D": 13, "E": 13, "F": 13, "G": 19}.items():
        stats.column_dimensions[col].width = width
    stats.freeze_panes = "A5"
    default_page_setup(stats, landscape=False)

    # 使用说明
    guide = wb.create_sheet("使用说明")
    guide.sheet_view.showGridLines = False
    guide.column_dimensions["A"].width = 24
    guide.column_dimensions["B"].width = 86
    guide.merge_cells("A1:B1")
    c = guide["A1"]
    set_value(c, "全量业绩总台账 · 使用说明")
    c.font = Font(name=FONT_CN, size=16, bold=True, color=WHITE)
    c.fill = PatternFill("solid", fgColor=TEAL_DARK)
    c.alignment = Alignment(vertical="center", indent=1)
    guide.row_dimensions[1].height = 36
    guide_rows = [
        ("数据来源", "本表由「师材」根据 materials_index.db 自动生成，包含当前所有已归档材料。"),
        ("自动同步", "每次归档、修订、移除、封存或解除封存后会自动重建；如 Excel 正在占用文件导致同步失败，关闭 Excel 后可在「AI 与系统」页手动重建。"),
        ("文件超链接", "点击材料名称或「打开文件」可打开本地归档原件；归档目录内为唯一永久底库，请勿手工移动或改名。"),
        ("年度防呆锁", "「已申报记录」中出现“已报”表示该成果已纳入某年度申报包，后续年度视图将自动置灰过滤；该锁定不影响职称评聘全周期汇总。"),
        ("口径提示", "材料是否命中年度/职称视图由认定日期、起止周期、适用场景共同决定。请对 AI 提取结果进行人工确认。"),
    ]
    for idx, (k, v) in enumerate(guide_rows, start=3):
        kc, vc = guide.cell(row=idx, column=1), guide.cell(row=idx, column=2)
        set_value(kc, k)
        set_value(vc, v)
        kc.font = Font(name=FONT_CN, size=10, bold=True, color=TEAL_DARK)
        vc.font = Font(name=FONT_CN, size=10, color=SLATE)
        kc.alignment = Alignment(vertical="top", wrap_text=True)
        vc.alignment = Alignment(vertical="top", wrap_text=True)
        kc.fill = PatternFill("solid", fgColor=TEAL_PALE)
        guide.row_dimensions[idx].height = 44
    return wb


def rebuild_ledger(lib: Library) -> Path:
    """原子重建全量业绩总台账，返回台账路径。"""
    lib.root.mkdir(parents=True, exist_ok=True)
    wb = _build_workbook(lib)
    tmp_path: Path | None = None
    try:
        fd, name = tempfile.mkstemp(prefix=".ledger-", suffix=".xlsx", dir=str(lib.root))
        os.close(fd)
        tmp_path = Path(name)
        wb.save(tmp_path)
        os.replace(tmp_path, lib.ledger_path)
    except PermissionError as exc:
        raise ExportError(
            "全量业绩总台账可能正被 Excel 占用，无法写入，请关闭后重试。"
        ) from exc
    except Exception as exc:
        raise ExportError(f"生成全量业绩总台账失败：{exc}") from exc
    finally:
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return lib.ledger_path
