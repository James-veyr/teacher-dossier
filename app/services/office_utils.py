"""Excel / Word 排版公共工具。"""

from __future__ import annotations

import re
from typing import Any, Iterable

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

TEAL = "0F766E"
TEAL_DARK = "0B4F4A"
TEAL_SOFT = "DFF1EE"
TEAL_PALE = "F1F8F6"
AMBER = "D97706"
AMBER_SOFT = "FEF3C7"
SLATE = "334155"
MUTED = "64748B"
BORDER = "D7E1DF"
WHITE = "FFFFFF"
ROW_ALT = "F8FBFA"
RED = "B91C1C"
RED_SOFT = "FEE2E2"

FONT_CN = "微软雅黑"
SANS_FONT = "Aptos"
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

THIN_SIDE = Side(style="thin", color=BORDER)
MEDIUM_TEAL = Side(style="medium", color=TEAL)
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)
RIGHT = Alignment(horizontal="right", vertical="center")


def clean_excel_text(value: Any) -> str:
    if value is None:
        return ""
    text = _ILLEGAL_XML.sub("", str(value)).replace("\r\n", "\n").replace("\r", "\n")
    return text[:32000]


def set_value(cell: Any, value: Any, *, force_text: bool = False) -> None:
    """写入单元格并防止以 = + - @ 开头的文本被当作公式执行。"""
    if value is None:
        cell.value = None
        return
    if isinstance(value, bool):
        cell.value = value
        return
    if isinstance(value, (int, float)) and not force_text:
        cell.value = value
        return
    text = clean_excel_text(value)
    cell.value = text
    cell.data_type = "s"


def display_width(text: str) -> int:
    width = 0
    for ch in str(text or ""):
        width += 2 if ord(ch) > 127 else 1
    return width


def auto_width(ws: Worksheet, *, min_width: int = 10, max_width: int = 38) -> None:
    widths: dict[int, int] = {}
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is None:
                continue
            if cell.column_letter == "A" and cell.row == 1:
                continue  # 合并标题不参与
            for line in str(cell.value).split("\n"):
                widths[cell.column] = max(widths.get(cell.column, 0), display_width(line))
    for col_idx, width in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = max(
            min_width, min(max_width, width + 2.5)
        )


def add_title(
    ws: Worksheet,
    title: str,
    subtitle: str,
    ncols: int,
    *,
    height: int = 34,
) -> int:
    """写入两行标题，返回第一个数据表头应处的行号（1-based）。"""
    ncols = max(1, ncols)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    c1 = ws.cell(row=1, column=1)
    set_value(c1, title)
    c1.font = Font(name=FONT_CN, size=17, bold=True, color=WHITE)
    c1.fill = PatternFill("solid", fgColor=TEAL_DARK)
    c1.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = height
    c2 = ws.cell(row=2, column=1)
    set_value(c2, subtitle)
    c2.font = Font(name=FONT_CN, size=9, color=MUTED)
    c2.fill = PatternFill("solid", fgColor=TEAL_PALE)
    c2.alignment = Alignment(horizontal="left", vertical="center", indent=1, wrap_text=True)
    ws.row_dimensions[2].height = 26
    return 4


def style_header_row(ws: Worksheet, row: int, headers: Iterable[str], *, start_col: int = 1) -> None:
    for offset, label in enumerate(headers):
        cell = ws.cell(row=row, column=start_col + offset)
        set_value(cell, label)
        cell.font = Font(name=FONT_CN, size=10, bold=True, color=WHITE)
        cell.fill = PatternFill("solid", fgColor=TEAL)
        cell.alignment = CENTER
        cell.border = Border(left=THIN_SIDE, right=THIN_SIDE, top=MEDIUM_TEAL, bottom=MEDIUM_TEAL)
    ws.row_dimensions[row].height = 30


def style_data_cell(
    cell: Any,
    *,
    row_index: int,
    align: Alignment = LEFT,
    bold: bool = False,
    color: str = SLATE,
) -> None:
    cell.font = Font(name=FONT_CN, size=9.5, bold=bold, color=color)
    cell.alignment = align
    cell.border = CELL_BORDER
    cell.fill = PatternFill("solid", fgColor=ROW_ALT if row_index % 2 == 0 else WHITE)


def add_hyperlink(cell: Any, target: str, display: str, *, color: str = TEAL, underline: bool = True) -> None:
    set_value(cell, display)
    cell.hyperlink = target
    cell.font = Font(name=FONT_CN, size=9.5, color=color, underline="single" if underline else None)


def style_status_cell(cell: Any, status: str) -> None:
    mapping = {
        "achieved": (TEAL_SOFT, TEAL_DARK),
        "met": (TEAL_SOFT, TEAL_DARK),
        "in_progress": (AMBER_SOFT, "92400E"),
        "gap": (RED_SOFT, RED),
        "unknown": ("E2E8F0", "475569"),
    }
    bg, fg = mapping.get(status, ("E2E8F0", "475569"))
    cell.fill = PatternFill("solid", fgColor=bg)
    cell.font = Font(name=FONT_CN, size=9.5, bold=True, color=fg)
    cell.alignment = CENTER
    cell.border = CELL_BORDER


def default_page_setup(ws: Worksheet, *, landscape: bool = True) -> None:
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.oddFooter.center.text = "师材 · 高校教师材料智能管理系统"
    ws.oddFooter.center.size = 8
    ws.oddFooter.center.color = MUTED
