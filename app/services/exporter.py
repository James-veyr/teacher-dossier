"""年度业绩包 / 职称申报包一键导出（Excel + Word + 佐证副本 + ZIP）。

对外入口
--------
* ``export_annual(lib, *, period_label, start_date, end_date, material_ids,
  claim_after_export=True, use_ai=False, ai_settings=None, ai_client=None) -> dict``
* ``export_title(lib, *, rule_path, materials=None, profile=None, use_ai=False,
  ai_settings=None, ai_client=None, as_of=None) -> dict``

约定
----
* 所有导出先在 ``99_一键导出申报包/.build-*`` 临时目录构建，成功后整体重命名为正式目录
  （重名自动追加 ``_2``、``_3``……，**不覆盖**已有历史包）；失败会清理临时目录，不会留下半成品。
* 年度包成功后默认调用 ``archive.claim_materials(..., claim_label=f"{period_label}已报")`` 封存；
  职称包**不读取也不修改**年度封存状态（``claimed_records`` 仅在台账中展示）。
* 所有写入 Excel 的文本均经 ``office_utils.set_value``（强制文本类型，防止公式注入）；
  下载/打开类超链接均指向本包内的相对路径副本。
"""

from __future__ import annotations

import math
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import quote

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.config import Library
from app.constants import (
    ANNUAL_CLAIM_SUFFIX,
    ANNUAL_SCENARIO,
    CATEGORIES,
    CATEGORY_BY_CODE,
    FORM_ITEM_TITLES,
    TITLE_SCENARIO,
)
from app.errors import ExportError, MaterialHubError, ValidationError
from app.models import Material, material_period_overlaps
from app.services import archive as archive_service
from app.services import rules as rules_engine
from app.services import summary as summary_service
from app.services.events import log_event
from app.services.office_utils import (
    AMBER,
    AMBER_SOFT,
    CELL_BORDER,
    CENTER,
    FONT_CN,
    LEFT,
    MUTED,
    RED,
    RED_SOFT,
    ROW_ALT,
    SLATE,
    TEAL,
    TEAL_DARK,
    TEAL_PALE,
    TEAL_SOFT,
    WHITE,
    add_hyperlink,
    add_title,
    default_page_setup,
    set_value,
    style_data_cell,
    style_header_row,
    style_status_cell,
)
from app.utils import (
    format_cn_datetime,
    is_subpath,
    iso_date,
    now_iso,
    parse_date,
    safe_dir_name,
    safe_filename,
    split_ext,
)

# --------------------------------------------------------------------------- #
# 常量与文案
# --------------------------------------------------------------------------- #

ANNUAL_EVIDENCE_SUFFIX = "佐证材料打包"
TITLE_EVIDENCE_DIRNAME = "12类佐证材料"
TITLE_WORKBOOK_NAME = "职称申报总台账.xlsx"
TITLE_DOCX_NAME = "本人述职_AI初稿.docx"

MATERIAL_DETAIL_HEADERS = [
    "序号",
    "类别编号",
    "材料类别",
    "材料名称",
    "认定日期",
    "起止周期",
    "量化指标",
    "项目组",
    "适用场景",
    "已申报记录",
    "原始文件名",
    "归档相对路径",
    "佐证副本",
    "备注",
]

MATRIX_HEADERS = ["序号", "评聘表栏目", "对应底库类别", "材料数", "对照状态", "佐证材料清单（按认定日期）"]
CRITERIA_HEADERS = ["序号", "条件（分组 / 类型 / 性质）", "要求", "当前值", "状态", "差距", "判定说明", "证据数", "主要佐证材料"]
CATEGORY_HEADERS_ANNUAL = ["类别编号", "材料类别", "材料数", "占比", "对应评聘表栏目", "主要材料"]
CATEGORY_HEADERS_TITLE = ["类别编号", "材料类别", "材料数", "占比", "其中已封存年度材料", "对应评聘表栏目", "主要材料"]

MAX_LIST_LINES_23 = 15
MAX_EVIDENCE_TITLES = 5
MAX_NOTE_CHARS = 300


# --------------------------------------------------------------------------- #
# 校验收敛
# --------------------------------------------------------------------------- #


def _validate_period_label(period_label: Any) -> str:
    raw = str(period_label if period_label is not None else "").strip()
    if not raw:
        raise ValidationError("申报周期名称（period_label）不能为空，例如“2026年度业绩”")
    safe = safe_dir_name(raw, max_len=50, default="")
    if not safe:
        raise ValidationError("申报周期名称无效，请填写如“2026年度业绩”的名称")
    if safe != raw:
        raise ValidationError(
            "申报周期名称不能包含文件名不允许的字符（如 / \\ : * ? \" < > |）、首尾空白或英文句点，且不超过 50 个字符；请简化后再导出"
        )
    return raw


def _annual_file_prefix(label: str) -> str:
    """年度包内文件/子目录前缀：period_label 末尾的“业绩”只保留在包目录与封存标签里，避免“业绩业绩”。

    例：period_label="2026年度业绩" → "2026年度"；"2026年度" → "2026年度"；
    "2025-2026学年业绩" → "2025-2026学年"。
    """
    prefix = label[:-2] if label.endswith("业绩") else label
    prefix = prefix.strip()
    if not prefix:
        raise ValidationError("申报周期名称不能仅为“业绩”，请填写如“2026年度业绩”的名称")
    return prefix


def _validate_date_range(start_date: Any, end_date: Any) -> tuple[str, str]:
    start = iso_date(start_date)
    end = iso_date(end_date)
    if not start:
        raise ValidationError("开始日期格式应为 YYYY-MM-DD")
    if not end:
        raise ValidationError("结束日期格式应为 YYYY-MM-DD")
    if start > end:
        raise ValidationError("结束日期不能早于开始日期")
    return start, end


def _stored_abs_path(lib: Library, material: Material) -> Path:
    raw = Path(str(material.stored_path or ""))
    candidate = raw if raw.is_absolute() else (lib.root / raw)
    try:
        return candidate.resolve()
    except OSError:
        return candidate


def _ensure_source_files(lib: Library, materials: Sequence[Material]) -> None:
    """确认每份材料的归档原件存在且在材料库目录内（只读，不移动原件）。"""
    missing: list[str] = []
    outside: list[str] = []
    for material in materials:
        path = _stored_abs_path(lib, material)
        if not is_subpath(path, lib.root):
            outside.append(f"#{material.id}《{material.title}》：{material.stored_path or '（路径为空）'}")
            continue
        if not path.is_file():
            missing.append(f"#{material.id}《{material.title}》：{material.stored_path or '（路径为空）'}")
    if outside:
        raise ExportError(
            "以下材料的归档路径不在材料库目录内，出于安全考虑拒绝打包：\n"
            + "\n".join(outside[:10])
            + (f"\n…共 {len(outside)} 项" if len(outside) > 10 else "")
        )
    if missing:
        raise ExportError(
            "以下材料的归档原件不存在，无法生成完整的佐证副本，请先修复材料或取消勾选后重试：\n"
            + "\n".join(missing[:10])
            + (f"\n…共 {len(missing)} 项" if len(missing) > 10 else "")
        )


def _prepare_annual_materials(
    lib: Library, material_ids: Any, start_date: str, end_date: str
) -> tuple[list[Material], list[Material]]:
    """校验年度选择并返回 (输入顺序去重后的材料, 证据副本顺序的材料)。"""
    if material_ids is None:
        raise ValidationError("请至少选择一份材料后再导出年度材料包")
    if isinstance(material_ids, (str, bytes, int)):
        raise ValidationError("material_ids 应为材料 ID 列表")
    try:
        raw_ids = list(material_ids)
    except TypeError as exc:
        raise ValidationError("material_ids 应为材料 ID 列表") from exc
    if not raw_ids:
        raise ValidationError("请至少选择一份材料后再导出年度材料包")

    materials = rules_engine.resolve_materials(lib, raw_ids)
    if not materials:
        raise ValidationError("所选材料不存在或已从底库移除，请刷新后重新选择")

    problems: list[str] = []
    for material in materials:
        reasons: list[str] = []
        if ANNUAL_SCENARIO not in material.scenarios:
            reasons.append(f"未标记“{ANNUAL_SCENARIO}”适用场景")
        if not material_period_overlaps(material, start_date, end_date):
            reasons.append(f"认定周期不在 {start_date} 至 {end_date} 统计区间内（或无有效日期）")
        if material.is_annual_claimed:
            records = "、".join(str(x) for x in material.claimed_records if str(x).strip())
            reasons.append(f"已封存（已申报记录：{records or '已报'}）")
        if reasons:
            problems.append(f"#{material.id}《{material.title}》：{'；'.join(reasons)}")
    if problems:
        raise ValidationError(
            "以下选中材料不符合年度导出条件（须为未封存的“年度业绩”材料，且认定周期与统计区间有交集）：\n"
            + "\n".join(problems[:12])
            + (f"\n…共 {len(problems)} 项" if len(problems) > 12 else "")
        )
    ordered = summary_service.sort_materials_for_export(materials)
    _ensure_source_files(lib, ordered)
    return materials, ordered


# --------------------------------------------------------------------------- #
# 副本计划 / 复制 / ZIP / 发布
# --------------------------------------------------------------------------- #


def _plan_copies(lib: Library, materials: Sequence[Material], evidence_dirname: str) -> list[dict[str, Any]]:
    """生成全局序号重命名副本计划；顺序 = 类别 → 认定日期 → id（与明细/台账序号一致）。"""
    ordered = summary_service.sort_materials_for_export(materials)
    width = max(2, len(str(len(ordered))))
    plan: list[dict[str, Any]] = []
    for seq, material in enumerate(ordered, start=1):
        cat = CATEGORY_BY_CODE.get(str(material.category))
        if cat is None:
            raise ExportError(f"材料 #{material.id}《{material.title}》的类别 {material.category!r} 不在 12 类标准底库中，无法分类打包")
        source = _stored_abs_path(lib, material)
        suffix = Path(str(material.stored_path or "")).suffix or Path(str(material.original_name or "")).suffix
        suffix = suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix or "") else ""
        title_part = safe_filename(material.title or "", max_len=56, default="未命名材料")
        filename = f"{seq:0{width}d}_{title_part}{suffix}"
        rel_path = f"{evidence_dirname}/{cat.dirname}/{filename}"
        plan.append(
            {
                "seq": seq,
                "material_id": material.id,
                "title": material.title,
                "category": material.category,
                "category_name": f"{cat.code} {cat.name}",
                "category_dir": cat.dirname,
                "filename": filename,
                "rel_path": rel_path,
                "source_path": source,
                "size": material.file_size,
                "material": material,
            }
        )
    return plan


def _copy_evidence(build_dir: Path, plan: Sequence[dict[str, Any]], evidence_dirname: str) -> None:
    evidence_dir = build_dir / evidence_dirname
    evidence_dir.mkdir(parents=True, exist_ok=True)
    for cat in CATEGORIES:
        (evidence_dir / cat.dirname).mkdir(parents=True, exist_ok=True)
    for item in plan:
        target = evidence_dir / item["category_dir"] / item["filename"]
        source = item["source_path"]
        try:
            shutil.copy2(source, target)
        except OSError as exc:
            raise ExportError(f"复制佐证材料失败：#{item['material_id']}《{item['title']}》：{exc}") from exc
        try:
            copied_size = target.stat().st_size
        except OSError as exc:
            raise ExportError(f"复制后无法读取佐证副本：{target.name}：{exc}") from exc
        if not source.is_file() or copied_size != source.stat().st_size:
            raise ExportError(f"复制校验失败：#{item['material_id']}《{item['title']}》副本与原件大小不一致")
        item["copied_size"] = copied_size


def _write_zip(source_dir: Path, zip_path: Path, arcroot: str) -> None:
    """把整个导出目录写入 ZIP（含顶层目录与空分类目录条目）。"""
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        zf.writestr(arcroot + "/", b"")
        for dirpath, dirnames, filenames in os.walk(source_dir):
            dirnames.sort()
            filenames.sort()
            current = Path(dirpath)
            rel = current.relative_to(source_dir).as_posix()
            if rel != ".":
                zf.writestr(f"{arcroot}/{rel}/", b"")
            for name in filenames:
                full = current / name
                arcname = f"{arcroot}/{name}" if rel == "." else f"{arcroot}/{rel}/{name}"
                zf.write(full, arcname)


def _unique_export_names(exports_dir: Path, base_name: str) -> tuple[str, Path, Path, int]:
    for i in range(1, 10000):
        name = base_name if i == 1 else f"{base_name}_{i}"
        dir_path = exports_dir / name
        zip_path = exports_dir / f"{name}.zip"
        if not dir_path.exists() and not zip_path.exists():
            return name, dir_path, zip_path, i
    raise ExportError("导出目录重名过多（同名目录/压缩包已达上限），请先清理历史导出包")


def _publish_package(
    exports_dir: Path, build_dir: Path, base_name: str
) -> tuple[str, Path, Path, int]:
    """把临时构建目录发布为唯一正式目录，并生成同级 ZIP；不覆盖已有旧包。"""
    for _ in range(1000):
        name, final_dir, final_zip, version = _unique_export_names(exports_dir, base_name)
        try:
            os.rename(build_dir, final_dir)
        except FileExistsError:
            continue
        except OSError as exc:
            if final_dir.exists():
                continue
            raise ExportError(f"无法创建导出目录 {final_dir.name}：{exc}") from exc
        tmp_zip = exports_dir / f".zip-{uuid.uuid4().hex}.tmp"
        try:
            _write_zip(final_dir, tmp_zip, final_dir.name)
            if final_zip.exists():
                raise FileExistsError(str(final_zip))
            os.rename(tmp_zip, final_zip)
            return name, final_dir, final_zip, version
        except FileExistsError:
            # 极小概率：zip 名被其他进程抢占，退回 rebuild 并重新选名
            try:
                tmp_zip.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                os.rename(final_dir, build_dir)
            except OSError as exc:
                raise ExportError("压缩包目标已存在且无法回退重建，请重试") from exc
            continue
        except Exception:
            try:
                tmp_zip.unlink(missing_ok=True)
            except OSError:
                pass
            shutil.rmtree(final_dir, ignore_errors=True)
            raise
    raise ExportError("导出目录重名过多（同名目录/压缩包已达上限），请先清理历史导出包")


# --------------------------------------------------------------------------- #
# Excel 通用小工具
# --------------------------------------------------------------------------- #


def _font(size: float = 9.5, *, bold: bool = False, color: str = SLATE, name: str = FONT_CN) -> Font:
    return Font(name=name, size=size, bold=bold, color=color)


def _merged_row(
    ws: Any,
    row: int,
    col1: int,
    col2: int,
    value: Any,
    *,
    fill: str | None = None,
    font: Font | None = None,
    align: Alignment = LEFT,
    height: float | None = None,
) -> int:
    for col in range(col1, col2 + 1):
        cell = ws.cell(row=row, column=col)
        cell.border = CELL_BORDER
        if fill:
            cell.fill = PatternFill("solid", fgColor=fill)
        if font is not None:
            cell.font = font
        cell.alignment = align
    cell = ws.cell(row=row, column=col1)
    set_value(cell, value)
    if col2 > col1:
        ws.merge_cells(start_row=row, start_column=col1, end_row=row, end_column=col2)
    if height:
        ws.row_dimensions[row].height = height
    return row + 1


def _section_bar(ws: Any, row: int, text: str, ncols: int) -> int:
    return _merged_row(
        ws,
        row,
        1,
        ncols,
        text,
        fill=TEAL_SOFT,
        font=_font(10.5, bold=True, color=TEAL_DARK),
        align=Alignment(horizontal="left", vertical="center", indent=1),
        height=24,
    )


def _kv_rows(
    ws: Any,
    start_row: int,
    pairs: Sequence[Sequence[Any]],
    ncols: int,
    *,
    label_cols: int = 1,
) -> int:
    row = start_row
    value_cols = ncols - label_cols
    for pair in pairs:
        label = pair[0] if len(pair) > 0 else ""
        value = pair[1] if len(pair) > 1 else ""
        for col in range(1, label_cols + 1):
            cell = ws.cell(row=row, column=col)
            cell.fill = PatternFill("solid", fgColor=TEAL_PALE)
            cell.border = CELL_BORDER
            cell.font = _font(9.5, bold=True, color=TEAL_DARK)
            cell.alignment = CENTER
        set_value(ws.cell(row=row, column=1), label)
        if label_cols > 1:
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=label_cols)
        for col in range(label_cols + 1, ncols + 1):
            cell = ws.cell(row=row, column=col)
            cell.border = CELL_BORDER
            cell.fill = PatternFill("solid", fgColor=WHITE)
            cell.font = _font(9.5, color=SLATE)
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
        set_value(ws.cell(row=row, column=label_cols + 1), value)
        if value_cols > 1:
            ws.merge_cells(
                start_row=row, start_column=label_cols + 1, end_row=row, end_column=ncols
            )
        ws.row_dimensions[row].height = 24
        row += 1
    return row


def _notice_row(ws: Any, row: int, text: str, ncols: int, *, height: float = 46) -> int:
    return _merged_row(
        ws,
        row,
        1,
        ncols,
        text,
        fill=AMBER_SOFT,
        font=_font(9.3, bold=True, color="92400E"),
        align=Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1),
        height=height,
    )


def _kpi_cards(ws: Any, row: int, cards: Sequence[tuple[str, Any]]) -> int:
    for col, (label, value) in enumerate(cards, start=1):
        label_cell = ws.cell(row=row, column=col)
        value_cell = ws.cell(row=row + 1, column=col)
        set_value(label_cell, label)
        label_cell.font = _font(9.2, bold=True, color=WHITE)
        label_cell.fill = PatternFill("solid", fgColor=TEAL_DARK)
        label_cell.alignment = CENTER
        label_cell.border = CELL_BORDER
        set_value(value_cell, value)
        value_cell.font = _font(14, bold=True, color=TEAL_DARK)
        value_cell.fill = PatternFill("solid", fgColor=TEAL_PALE)
        value_cell.alignment = CENTER
        value_cell.border = CELL_BORDER
    ws.row_dimensions[row].height = 22
    ws.row_dimensions[row + 1].height = 30
    return row + 2


def _set_widths(ws: Any, widths: Mapping[str, float]) -> None:
    for column, width in widths.items():
        ws.column_dimensions[column].width = width


def _save_workbook(wb: Workbook, path: Path) -> None:
    try:
        wb.save(path)
    except PermissionError as exc:
        raise ExportError("写入 Excel 台账失败：文件可能正被占用，请关闭后重试") from exc
    except OSError as exc:
        raise ExportError(f"写入 Excel 台账失败：{exc}") from exc


def _form_items_text(code: str) -> str:
    cat = CATEGORY_BY_CODE.get(code)
    if cat is None:
        return "—"
    return "、".join(f"{i}.{FORM_ITEM_TITLES.get(i, '')}" for i in cat.form_items)


def _category_rows(plan: Sequence[dict[str, Any]], *, include_claimed: bool = False) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    total = len(plan)
    for cat in CATEGORIES:
        items = [item["material"] for item in plan if item["category"] == cat.code]
        titles = "、".join(m.title for m in items[:4])
        if len(items) > 4:
            titles += f" 等 {len(items)} 份"
        rows.append(
            {
                "code": cat.code,
                "name": cat.name,
                "count": len(items),
                "ratio": f"{(len(items) / total * 100):.1f}%" if total else "0.0%",
                "claimed": sum(1 for m in items if m.is_annual_claimed),
                "form_items": _form_items_text(cat.code),
                "titles": titles or "—",
            }
        )
    return rows


def _write_category_table(
    ws: Any,
    start_row: int,
    plan: Sequence[dict[str, Any]],
    *,
    include_claimed: bool = False,
) -> int:
    headers = CATEGORY_HEADERS_TITLE if include_claimed else CATEGORY_HEADERS_ANNUAL
    ncols = len(headers)
    style_header_row(ws, start_row, headers)
    row = start_row + 1
    for idx, item in enumerate(_category_rows(plan, include_claimed=include_claimed), start=1):
        values: list[Any] = [item["code"], item["name"], item["count"], item["ratio"]]
        if include_claimed:
            values.append(item["claimed"])
        values.extend([item["form_items"], item["titles"]])
        center_cols = (1, 3, 4, 5) if include_claimed else (1, 3, 4)
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col)
            set_value(cell, value)
            style_data_cell(
                cell,
                row_index=idx,
                align=CENTER if col in center_cols else LEFT,
            )
        ws.row_dimensions[row].height = 30
        row += 1
    total = len(plan)
    total_values: list[Any] = ["合计", "全部类别", total, "100.0%" if total else "0.0%"]
    if include_claimed:
        total_values.append(sum(1 for item in plan if item["material"].is_annual_claimed))
    total_values.extend(["", ""])
    for col in range(1, ncols + 1):
        cell = ws.cell(row=row, column=col)
        set_value(cell, total_values[col - 1] if col - 1 < len(total_values) else "")
        cell.font = _font(9.5, bold=True, color=TEAL_DARK)
        cell.fill = PatternFill("solid", fgColor=TEAL_SOFT)
        cell.border = CELL_BORDER
        cell.alignment = CENTER if col != 2 else LEFT
    ws.row_dimensions[row].height = 26
    return row + 1


def _write_material_detail_sheet(
    ws: Any,
    plan: Sequence[dict[str, Any]],
    *,
    title: str,
    subtitle: str,
) -> None:
    ncols = len(MATERIAL_DETAIL_HEADERS)
    add_title(ws, title, subtitle, ncols)
    style_header_row(ws, 4, MATERIAL_DETAIL_HEADERS)
    center_cols = {1, 2, 5, 6, 10, 13}
    for i, item in enumerate(plan, start=1):
        material: Material = item["material"]
        row = 4 + i
        values: list[Any] = [
            item["seq"],
            material.category,
            CATEGORY_BY_CODE[material.category].name,
            None,
            material.effective_date or "—",
            summary_service._period_text(material),
            summary_service._score_text(material) or "—",
            material.project_group or "—",
            "、".join(material.scenarios) or "—",
            "、".join(material.claimed_records) or "—",
            material.original_name or "—",
            material.stored_path or "—",
            None,
            (material.notes or "").strip()[:MAX_NOTE_CHARS] or "—",
        ]
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col)
            if col not in (4, 13):
                set_value(cell, value)
            style_data_cell(cell, row_index=i, align=CENTER if col in center_cols else LEFT)
        # 相对超链接：指向本包内副本，整个文件夹移动/解压后仍可用。
        target_uri = quote(item["rel_path"], safe="/")
        name_cell = ws.cell(row=row, column=4)
        add_hyperlink(name_cell, target_uri, material.title)
        name_cell.alignment = LEFT
        copy_cell = ws.cell(row=row, column=13)
        add_hyperlink(copy_cell, target_uri, "打开副本")
        copy_cell.alignment = CENTER
        ws.row_dimensions[row].height = 30
    last_row = 4 + len(plan)
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:N{max(4, last_row)}"
    ws.print_title_rows = "1:4"
    _set_widths(
        ws,
        {
            "A": 6,
            "B": 8,
            "C": 16,
            "D": 32,
            "E": 12,
            "F": 20,
            "G": 13,
            "H": 14,
            "I": 15,
            "J": 18,
            "K": 26,
            "L": 34,
            "M": 11,
            "N": 28,
        },
    )
    default_page_setup(ws, landscape=True)


def _annual_usage_notes(
    plan: Sequence[dict[str, Any]],
    *,
    file_prefix: str,
    claim_label: str,
    claim_after_export: bool,
) -> list[str]:
    notes = [
        "本表由「师材」依据已归档材料（materials_index.db）自动生成，未虚构材料数据；请本人逐项核对后再提交，材料是否有效以学校审核为准。",
        f"佐证副本位于「{file_prefix}{ANNUAL_EVIDENCE_SUFFIX}/」，按 12 类底库分子目录，文件名以全局序号开头（01_、02_……）；「业绩明细」的序号与副本前缀一致。",
        "点击「材料名称」或「佐证副本」可打开本包内的副本（使用相对链接；请保持 Excel 与佐证材料文件夹在同一目录，移动或解压后仍可用）。",
        "年度防呆锁：已封存（已申报记录含“已报”）的材料不能再次纳入年度包；职称申报包不受此限制。",
        (
            f"本次导出后系统将（已）按「{claim_label}」封存所选 {len(plan)} 份材料；如需调整，请在年度业绩视图中解除封存后再重新导出。"
            if claim_after_export
            else "本次导出未启用“导出后封存”；确认申报后请在年度业绩视图中手动封存，避免重复申报。"
        ),
        "所有单元格文本均按纯文本写入（防止以 = + - @ 开头的文本被 Excel 当作公式执行）；请勿在未核对的情况下直接提交系统生成的内容。",
    ]
    return notes


# --------------------------------------------------------------------------- #
# 年度工作簿
# --------------------------------------------------------------------------- #


def _build_annual_workbook(
    lib: Library,
    plan: Sequence[dict[str, Any]],
    profile: Mapping[str, Any],
    *,
    period_label: str,
    file_prefix: str,
    start_date: str,
    end_date: str,
    generated_at: str,
    claim_after_export: bool,
) -> Workbook:
    total = len(plan)
    by_cat = {cat.code: sum(1 for item in plan if item["category"] == cat.code) for cat in CATEGORIES}
    covered = sum(1 for v in by_cat.values() if v > 0)
    unit_totals: dict[str, float] = {}
    for item in plan:
        material: Material = item["material"]
        if material.score_or_amount is None:
            continue
        unit = str(material.amount_unit or "").strip() or "未标注单位"
        unit_totals[unit] = unit_totals.get(unit, 0.0) + float(material.score_or_amount)

    wb = Workbook()
    wb.properties.title = f"{file_prefix}个人业绩汇总表"
    wb.properties.creator = "师材 · 高校教师材料智能管理系统"
    wb.properties.description = "由本地材料库自动生成；请本人核对后使用。"
    ws = wb.active
    ws.title = "业绩汇总"
    ncols = 6
    subtitle = (
        f"统计区间：{start_date} 至 {end_date} · 共 {total} 份材料 · 覆盖 {covered}/12 类 · "
        f"生成时间 {format_cn_datetime(generated_at)} · 数据来源：已归档材料库（请本人核对）"
    )
    add_title(ws, f"{file_prefix}个人业绩汇总表", subtitle, ncols)
    row = 4
    row = _section_bar(ws, row, "一、基本信息", ncols)
    unit_text = "；".join(
        f"{unit} {math.fsum([v for u, v in unit_totals.items() if u == unit]):g}" for unit in unit_totals
    )
    info_pairs = [
        ("姓名", profile.get("name") or "（未填写）"),
        ("单位", profile.get("school") or "（未填写）"),
        ("部门/学院", profile.get("department") or "（未填写）"),
        ("现任职称", profile.get("current_title") or "（未填写）"),
        ("拟申报职称", profile.get("target_title") or "（未填写）"),
        ("统计区间", f"{start_date} 至 {end_date}"),
        ("材料数量", f"{total} 份（覆盖 {covered}/12 类）"),
        ("量化指标原值合计", unit_text or "—（未填写量化指标）"),
        ("生成时间", format_cn_datetime(generated_at)),
    ]
    row = _kv_rows(ws, row, info_pairs, ncols)
    row += 1
    row = _section_bar(ws, row, "二、业绩分类统计（12 类标准底库）", ncols)
    row = _write_category_table(ws, row, plan, include_claimed=False)
    row += 1
    row = _section_bar(ws, row, "三、使用提示", ncols)
    for idx, note in enumerate(
        _annual_usage_notes(
            plan,
            file_prefix=file_prefix,
            claim_label=f"{period_label}{ANNUAL_CLAIM_SUFFIX}",
            claim_after_export=claim_after_export,
        ),
        start=1,
    ):
        row = _merged_row(
            ws,
            row,
            1,
            ncols,
            f"{idx}. {note}",
            fill=WHITE,
            font=_font(9.2, color=SLATE),
            align=Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1),
            height=32 if len(note) > 55 else 24,
        )
    ws.freeze_panes = "A4"
    _set_widths(ws, {"A": 14, "B": 21, "C": 11, "D": 10, "E": 27, "F": 54})
    default_page_setup(ws, landscape=True)

    detail = wb.create_sheet("业绩明细")
    detail_subtitle = (
        f"共 {total} 份 · 序号与「{file_prefix}{ANNUAL_EVIDENCE_SUFFIX}/」副本文件名前缀一致 · "
        f"材料名称/佐证副本可点击打开副本（相对链接） · 生成时间 {format_cn_datetime(generated_at)}"
    )
    _write_material_detail_sheet(
        detail, plan, title=f"{file_prefix}业绩材料明细", subtitle=detail_subtitle
    )
    return wb


# --------------------------------------------------------------------------- #
# 职称总台账工作簿
# --------------------------------------------------------------------------- #


def _write_23_sheet(ws: Any, report: Mapping[str, Any], *, generated_at: str) -> None:
    rows = report.get("form_23") or []
    coverage = report.get("form_23_coverage") or {}
    total = int(report.get("material_count") or 0)
    covered = int(coverage.get("covered") or sum(1 for r in rows if r.get("covered")))
    ncols = len(MATRIX_HEADERS)
    add_title(
        ws,
        "《专业技术职务评聘表》23 项栏目对照",
        f"共 {total} 份材料 · 覆盖 {covered}/23 项栏目 · 生成时间 {format_cn_datetime(generated_at)} · "
        "一份材料可同时对应多个栏目；栏目按系统内置 23 项评聘表设计归集，仅作归档对照",
        ncols,
    )
    style_header_row(ws, 4, MATRIX_HEADERS)
    row = 5
    for idx, item in enumerate(rows, start=1):
        lines: list[str] = []
        materials = item.get("materials") or []
        for m in materials[:MAX_LIST_LINES_23]:
            lines.append(f"{m.get('effective_date') or '日期未填'}  {m.get('title') or ''}")
        if len(materials) > MAX_LIST_LINES_23:
            lines.append(f"……其余 {len(materials) - MAX_LIST_LINES_23} 份见「材料台账」")
        if item.get("index") == 23:
            lines.append("（另见《本人述职_AI初稿.docx》：系统初稿，请本人核实修改）")
        list_text = "\n".join(lines) if lines else "—"
        status_text = f"已归档 {item.get('count', 0)} 份" if item.get("covered") else "暂无归档材料"
        values: list[Any] = [
            item.get("index"),
            item.get("title"),
            "、".join(item.get("category_names") or []),
            item.get("count", 0),
            status_text,
            list_text,
        ]
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col)
            set_value(cell, value)
            style_data_cell(
                cell,
                row_index=idx,
                align=CENTER if col in (1, 4, 5) else LEFT,
            )
        status_cell = ws.cell(row=row, column=5)
        if item.get("covered"):
            status_cell.fill = PatternFill("solid", fgColor=TEAL_SOFT)
            status_cell.font = _font(9.2, bold=True, color=TEAL_DARK)
        else:
            status_cell.fill = PatternFill("solid", fgColor="F1F5F9")
            status_cell.font = _font(9.2, bold=True, color=MUTED)
        status_cell.alignment = CENTER
        status_cell.border = CELL_BORDER
        line_count = max(1, len(lines))
        ws.row_dimensions[row].height = min(170, max(28, 16 + 13.5 * line_count))
        row += 1
    last_table_row = row - 1
    row += 1
    note = (
        "说明：23 项栏目与 12 类标准底库的对应关系来自系统内置设计（例如 01 类同时对应第 1、2、14 项），"
        "并非任何学校正式评聘表的法定栏目口径；各栏目材料数之和可能大于材料总数（同一材料可归入多个栏目）。"
        "「暂无归档材料」仅表示材料库中尚无该类归档，不代表不符合条件，请本人核实。"
    )
    _merged_row(
        ws,
        row,
        1,
        ncols,
        note,
        fill=TEAL_PALE,
        font=_font(9, color=SLATE),
        align=Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1),
        height=42,
    )
    ws.freeze_panes = "A5"
    ws.auto_filter.ref = f"A4:F{max(4, last_table_row)}"
    ws.print_title_rows = "1:4"
    _set_widths(ws, {"A": 6, "B": 21, "C": 25, "D": 8, "E": 14, "F": 78})
    default_page_setup(ws, landscape=True)


def _evidence_titles(entry: Mapping[str, Any]) -> str:
    evidence = list(entry.get("evidence") or [])
    counted = [e for e in evidence if e.get("role") == "counted"]
    if counted:
        # 达标即全部计入；未达标时只展示前 5 个计入项，其余以数量概括。
        shown = counted[:MAX_EVIDENCE_TITLES]
        lines = [f"#{e.get('material_id')} {e.get('title')}" for e in shown]
        if len(counted) > MAX_EVIDENCE_TITLES:
            lines.append(f"……等 {len(counted)} 项")
        return "\n".join(lines)
    others = [e for e in evidence if e.get("role") != "duplicate"]
    shown = others[:3]
    lines = [f"#{e.get('material_id')} {e.get('title')}" for e in shown]
    if len(others) > 3:
        lines.append(f"……等 {len(others)} 项（数据不足）")
    return "\n".join(lines)


def _criteria_row_values(entry: Mapping[str, Any], index: int) -> list[Any]:
    target = entry.get("target")
    value = entry.get("value")
    unit = str(entry.get("unit") or "")
    gap = entry.get("gap")
    gap_text = "—"
    if isinstance(gap, (int, float)) and gap > 0:
        gap_text = f"{rules_engine._fmt_num(gap)} {unit}".strip()
    condition = f"{entry.get('title') or ''}\n{entry.get('group_title') or '其他'} · {entry.get('severity_label') or ''} · {entry.get('type_label') or ''}"
    summary_text = str(entry.get("summary") or entry.get("note") or "")
    note = str(entry.get("note") or "")
    if note and note not in summary_text:
        summary_text = (summary_text + " " + note).strip()
    evidence_total = entry.get("evidence_total") or 0
    evidence_text = _evidence_titles(entry)
    if not evidence_text:
        evidence_text = "—（按画像任职日期计算）" if entry.get("type") == "tenure" else "—"
    return [
        index,
        condition,
        entry.get("display_target") or f"{rules_engine._fmt_num(target)} {unit}".strip(),
        entry.get("display_value") or "—",
        entry.get("status_label") or "",
        gap_text,
        summary_text,
        evidence_total if evidence_total else "—",
        evidence_text,
    ]


def _write_criteria_sheet(
    ws: Any, report: Mapping[str, Any], *, generated_at: str, covered_categories: int = 0
) -> None:
    rule = report.get("rule") or {}
    summary = report.get("summary") or {}
    profile = report.get("profile") or {}
    criteria = list(report.get("criteria") or [])
    is_example = bool(rule.get("is_example"))
    as_of = str(report.get("as_of") or "")
    ncols = len(CRITERIA_HEADERS)
    form23_covered = int((report.get("form_23_coverage") or {}).get("covered") or 0)

    subtitle = (
        f"规则：{rule.get('name', '')}（版本 {rule.get('version', '') or '未注明'}） · "
        f"拟申报职称：{profile.get('target_title') or rule.get('target_title') or '未填写'} · "
        f"统计截止日：{as_of} · 生成时间 {format_cn_datetime(generated_at)}"
    )
    add_title(ws, "职称申报达标体检", subtitle, ncols)
    row = 4
    if is_example:
        notice = (
            "⚠ 示例规则 · 非官方政策："
            + str(rule.get("disclaimer") or "").replace("\n", " ")
            + " 本页体检结果仅用于演示，不构成真实评审结论；正式申报请以学校当年正式发布的评审文件为准。"
        )
        row = _notice_row(ws, row, notice, ncols, height=56)
    else:
        row = _merged_row(
            ws, row, 1, ncols,
            "提示：体检结果仅表示当前已归档材料相对本规则的差距，不构成真实评审结论；材料有效性、级别认定以学校审核为准。",
            fill=TEAL_PALE, font=_font(9, color=SLATE),
            align=Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1), height=24,
        )
    row += 1
    row = _section_bar(ws, row, "一、规则与总体结论", ncols)
    kv = [
        ("规则名称", f"{rule.get('name', '')}（版本 {rule.get('version', '') or '未注明'}）"
                    + ("  ·  示例模板（非官方政策，仅用于功能演示）" if is_example else "  ·  自定义规则")),
        ("适用申报", f"拟申报职称：{profile.get('target_title') or rule.get('target_title') or '未填写'}"
                    f" · 现任职称：{profile.get('current_title') or rule.get('current_title') or '未填写'}"
                    f" · 现职称聘任日期：{profile.get('appointment_date') or '未填写'}"),
        ("统计截止日", as_of),
        ("材料范围", f"{int(report.get('material_count') or 0)} 份职称评聘材料 · 覆盖 "
                    f"{int(covered_categories)}/12 类底库 · "
                    f"23 项栏目覆盖 {form23_covered}/23 项"),
        ("总体结论", f"{summary.get('overall_label', '')}——硬性条件 {summary.get('hard_met', 0)}/{summary.get('hard_total', 0)} 项已达标，"
                    f"参考条件 {summary.get('soft_met', 0)}/{summary.get('soft_total', 0)} 项已达标；"
                    "结论仅由硬性条件决定（任一 gap → 有缺口；否则任一 unknown → 待补充；否则任一 in_progress → 进行中）。"),
    ]
    row = _kv_rows(ws, row, kv, ncols, label_cols=2)
    row += 1
    ribbon = (
        f"条件总数 {summary.get('total', 0)}　｜　已达标 {summary.get('met', 0)}　｜　"
        f"进行中 {summary.get('in_progress', 0)}　｜　有缺口 {summary.get('gap', 0)}　｜　"
        f"待补充 {summary.get('unknown', 0)}　｜　硬性条件达标 {summary.get('hard_met', 0)}/{summary.get('hard_total', 0)}　｜　"
        f"参考条件达标 {summary.get('soft_met', 0)}/{summary.get('soft_total', 0)}"
    )
    row = _merged_row(
        ws,
        row,
        1,
        ncols,
        ribbon,
        fill=TEAL_SOFT,
        font=_font(10.5, bold=True, color=TEAL_DARK),
        align=Alignment(horizontal="center", vertical="center", wrap_text=True),
        height=28,
    )
    row += 1
    row = _section_bar(ws, row, "二、条件逐项体检（判定说明与证据均来自已归档材料元数据）", ncols)
    header_row = row
    style_header_row(ws, header_row, CRITERIA_HEADERS)
    row = header_row + 1
    for idx, entry in enumerate(criteria, start=1):
        values = _criteria_row_values(entry, idx)
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col)
            set_value(cell, value)
            if col == 5:
                style_status_cell(cell, str(entry.get("status") or "unknown"))
            else:
                style_data_cell(
                    cell,
                    row_index=idx,
                    align=CENTER if col in (1, 3, 4, 6, 8) else LEFT,
                )
        summary_text = str(values[6])
        evidence_text = str(values[8])
        est_lines = max(
            math.ceil(len(summary_text) / 34),
            len(evidence_text.split("\n")),
            len(str(values[1]).split("\n")),
            1,
        )
        ws.row_dimensions[row].height = min(150, max(32, 14 + 13.5 * est_lines))
        row += 1
    last_table_row = row - 1
    row += 1
    legends = [
        "状态含义：已达标 = 当前值 ≥ 目标；进行中 = 已有部分进展；有缺口 = 当前无进展/无匹配材料，或零容忍项发现违规记录；待补充 = 关键信息不足（如缺画像任职日期、缺材料数值/起止日期/年度），不等于不达标。",
        "gap（差距）为“尚差多少”：一般 = max(0, 目标 − 当前值)；待补充且无已知数值时显示目标值；target=0 的零违规项发现记录时显示记录数。",
        "参考条件（soft）不参与总体结论；总体结论只由硬性条件（hard）决定：任一 gap → 有缺口；否则任一 unknown → 待补充；否则任一 in_progress → 进行中；否则已达标。",
        "证据材料：仅统计通过 scope 与 filters 的材料；去重项、缺数值/缺起止日期/缺年度的材料以“数据不足”列示，不参与计入；完整 evidence 见体检报告（evaluate_title_report 返回值）。",
    ]
    for legend in legends:
        row = _merged_row(
            ws, row, 1, ncols, legend, fill=WHITE, font=_font(8.8, color=SLATE),
            align=Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1),
            height=30,
        )
    if is_example:
        row = _notice_row(ws, row, "再次提示：本页所依据的规则是系统示例模板，非官方政策、非真实评审条件，仅用于演示；请勿据此判断真实申报资格。", ncols, height=26)
    ws.freeze_panes = f"A{header_row + 1}"
    ws.auto_filter.ref = f"A{header_row}:I{max(header_row, last_table_row)}"
    ws.print_title_rows = f"1:{header_row}"
    _set_widths(ws, {"A": 5, "B": 24, "C": 11, "D": 11, "E": 9, "F": 8, "G": 48, "H": 7, "I": 40})
    default_page_setup(ws, landscape=True)


def _write_usage_sheet(
    ws: Any,
    *,
    is_example: bool,
    rule: Mapping[str, Any],
    generation: Mapping[str, Any] | None,
    plan_len: int,
    generated_at: str,
    as_of: str,
) -> None:
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 92
    ws.merge_cells("A1:B1")
    cell = ws["A1"]
    set_value(cell, "职称申报总台账 · 使用说明")
    cell.font = _font(16, bold=True, color=WHITE, name=FONT_CN)
    cell.fill = PatternFill("solid", fgColor=TEAL_DARK)
    cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 36
    gen_note = summary_service._generation_note(generation)
    rows: list[tuple[str, str]] = [
        ("数据来源", f"本工作簿由「师材」依据已归档的职称评聘材料（materials_index.db）自动生成，共 {plan_len} 份，统计截止日 {as_of}，生成时间 {format_cn_datetime(generated_at)}；未虚构材料数据。"),
        ("规则性质", (f"当前规则《{rule.get('name', '')}》（版本 {rule.get('version', '') or '未注明'}）为示例模板 · 非官方政策：{str(rule.get('disclaimer') or '').replace(chr(10), ' ')}" if is_example else f"当前规则《{rule.get('name', '')}》（版本 {rule.get('version', '') or '未注明'}）为自定义规则；请以学校正式文件为依据核对口径。")),
        ("工作表导览", "「23项对照」按评聘表 23 项栏目归集材料；「达标体检」逐条列示条件、当前值、状态、差距与佐证；「分类统计」按 12 类底库汇总；「材料台账」为全部材料明细与副本链接；本页为说明。"),
        ("达标体检口径", "状态仅表示当前已归档材料相对本规则的差距，不构成真实评审结论。已达标 = 当前值≥目标；进行中 = 已有部分进展；有缺口 = 当前无进展/无匹配材料或零违规项发现记录；待补充 = 关键信息不足（不等于不达标）。参考条件不参与总体结论，总体结论只由硬性条件决定。"),
        ("23 项对照", "23 项栏目与 12 类底库的对应关系为系统内置设计（如 01 类同时对应第 1、2、14 项），仅作归档对照，并非任何学校正式评聘表的法定栏目口径；一份材料可对应多个栏目。"),
        ("分类与副本", f"「{TITLE_EVIDENCE_DIRNAME}/」按 12 类底库建子目录，副本按全局序号重命名（01_标题.ext、02_…）；序号与「材料台账」一一对应，点击材料名称/佐证副本可打开本包内副本（相对链接，移动或解压后仍可用）。"),
        ("年度防呆锁", "职称申报包不看、不改年度“已报”封存状态；「材料台账」中的“已申报记录”仅作展示，已封存材料同样纳入本包。"),
        ("AI 与初稿", gen_note + " Word 文稿与 Excel 中所有数字、日期、材料名均来自归档材料与体检报告；通用表述请本人核实修改。"),
        ("导出目录与历史", "本包为独立快照，重名时自动使用 _2、_3… 新目录，不覆盖旧包；请本人核对后按学校要求裁剪、调整版式再提交。"),
        ("重要提醒", "体检结果、23项对照、分类统计均不替代学校人事部门的正式审核；材料级别、排名、有效性等认定以学校口径为准。提交前请逐项核对原件与副本是否一致。"),
    ]
    if is_example:
        rows.insert(
            2,
            ("⚠ 示例规则声明", "本工作簿据以体检的规则是项目组编写的功能演示模板，不是官方政策；文中年限、篇数、学时、项目数等均为演示参数，不得作为真实申报依据。正式申报请以学校当年正式发布的职称评审文件为准。"),
        )
    row = 3
    for key, value in rows:
        kc, vc = ws.cell(row=row, column=1), ws.cell(row=row, column=2)
        set_value(kc, key)
        set_value(vc, value)
        kc.font = _font(10, bold=True, color=TEAL_DARK)
        vc.font = _font(9.8, color=SLATE)
        kc.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True, indent=1)
        vc.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True, indent=1)
        kc.fill = PatternFill("solid", fgColor=AMBER_SOFT if key.startswith("⚠") else TEAL_PALE)
        vc.fill = PatternFill("solid", fgColor=AMBER_SOFT if key.startswith("⚠") else WHITE)
        kc.border = CELL_BORDER
        vc.border = CELL_BORDER
        ws.row_dimensions[row].height = max(38, min(96, 18 + 15 * math.ceil(len(value) / 46)))
        row += 1
    default_page_setup(ws, landscape=False)


def _build_title_workbook(
    report: Mapping[str, Any],
    plan: Sequence[dict[str, Any]],
    *,
    rule: Mapping[str, Any],
    generation: Mapping[str, Any] | None,
    generated_at: str,
) -> Workbook:
    wb = Workbook()
    wb.properties.title = "职称申报总台账"
    wb.properties.creator = "师材 · 高校教师材料智能管理系统"
    wb.properties.description = "依据已归档材料与当前规则自动生成；请本人核对后使用。"
    is_example = bool(rule.get("is_example"))

    ws23 = wb.active
    ws23.title = "23项对照"
    _write_23_sheet(ws23, report, generated_at=generated_at)

    wscheck = wb.create_sheet("达标体检")
    covered_categories = len({item["category"] for item in plan})
    _write_criteria_sheet(
        wscheck, report, generated_at=generated_at, covered_categories=covered_categories
    )

    wscat = wb.create_sheet("分类统计")
    ncols = len(CATEGORY_HEADERS_TITLE)
    total = len(plan)
    covered = sum(1 for c in CATEGORIES if any(item["category"] == c.code for item in plan))
    add_title(
        wscat,
        "职称申报材料分类统计",
        f"按 12 类标准底库汇总 · 共 {total} 份 · 覆盖 {covered}/12 类 · 生成时间 {format_cn_datetime(generated_at)} · "
        "“其中已封存年度材料”仅作展示，不影响职称申报统计",
        ncols,
    )
    _write_category_table(wscat, 4, plan, include_claimed=True)
    _set_widths(wscat, {"A": 9, "B": 22, "C": 10, "D": 9, "E": 15, "F": 27, "G": 54})
    wscat.freeze_panes = "A5"
    default_page_setup(wscat, landscape=True)

    wsledger = wb.create_sheet("材料台账")
    ledger_subtitle = (
        f"共 {total} 份 · 职称申报无视年度“已报”防呆锁（“已申报记录”仅作展示） · "
        f"序号与「{TITLE_EVIDENCE_DIRNAME}/」副本前缀一致 · 材料名称/佐证副本可点击打开副本 · "
        f"生成时间 {format_cn_datetime(generated_at)}"
    )
    _write_material_detail_sheet(
        wsledger, plan, title="职称申报材料台账", subtitle=ledger_subtitle
    )

    wsguide = wb.create_sheet("使用说明")
    _write_usage_sheet(
        wsguide,
        is_example=is_example,
        rule=rule,
        generation=generation,
        plan_len=total,
        generated_at=generated_at,
        as_of=str(report.get("as_of") or ""),
    )
    return wb


# --------------------------------------------------------------------------- #
# 公共 API：年度导出
# --------------------------------------------------------------------------- #


def _active_profile_or_none(lib: Library) -> Any:
    try:
        from app.services.profiles import get_active_profile

        return get_active_profile(lib)
    except MaterialHubError:
        return None
    except Exception:  # noqa: BLE001 - 画像读取异常不应阻断导出（用空画像）
        return None


def _log_export(lib: Library, title: str, detail: str, entity_id: str) -> None:
    try:
        log_event(lib, "export", title, detail, entity_type="export", entity_id=entity_id)
    except Exception:  # noqa: BLE001 - 审计日志失败不影响导出结果
        pass


def export_annual(
    lib: Library,
    *,
    period_label: str,
    start_date: str,
    end_date: str,
    material_ids: Iterable[int],
    claim_after_export: bool = True,
    use_ai: bool = False,
    ai_settings: Any = None,
    ai_client: Any = None,
) -> dict[str, Any]:
    """导出年度业绩申报包（Excel 汇总表 + 佐证副本 + 工作总结 docx + ZIP）。

    成功返回字典（键稳定）：kind, ok, period_label, file_prefix, start_date, end_date, dir, zip,
    excel, docx, evidence_dir, dir_name, zip_name, rel_dir, rel_zip, version, count, material_ids,
    categories, copies, files, claimed, claim, claim_label, warnings, summary, generated_at。

    命名规则（period_label 可带“业绩”后缀，例如“2026年度业绩”“2025-2026学年业绩”）：
    - 包目录 / ZIP：``{period_label}包``、``{period_label}包.zip``（如 2026年度业绩包）；
    - 包内文件 / 子目录前缀 ``file_prefix``：去掉 period_label 末尾的“业绩”二字
      （2026年度业绩 → 2026年度；2026年度 → 2026年度），即
      ``{file_prefix}个人业绩汇总表.xlsx``、``{file_prefix}佐证材料打包/``、
      ``{file_prefix}个人工作总结_AI初稿.docx``，避免出现“业绩业绩”；
    - 封存标签 ``claim_label`` 始终为 ``{period_label}已报``（如 2026年度业绩已报）。

    - 校验：所选材料必须存在、属于“年度业绩”场景、与 [start_date, end_date] 有交集且未封存；
      归档原件缺失时抛 ExportError。任一失败都不会留下半成品、也不会封存材料。
    - 同目录重名时自动使用 `{period_label}包_2`、`_3`……，ZIP 同名追加 `.zip`，不覆盖旧包。
    - `claim_after_export=True` 时成功导出后调用
      `archive.claim_materials(lib, ids, claim_label=f"{period_label}已报")`；封存失败不回滚已导出包，
      会在 warnings 中说明，`claimed=False`、`claim=None`。
    """
    label = _validate_period_label(period_label)
    file_prefix = _annual_file_prefix(label)
    start, end = _validate_date_range(start_date, end_date)
    materials, ordered = _prepare_annual_materials(lib, material_ids, start, end)
    profile_obj = _active_profile_or_none(lib)
    profile = summary_service.profile_view(profile_obj)
    generated_at = now_iso()
    exports_dir = lib.exports_dir
    exports_dir.mkdir(parents=True, exist_ok=True)

    evidence_dirname = f"{file_prefix}{ANNUAL_EVIDENCE_SUFFIX}"
    xlsx_name = f"{file_prefix}个人业绩汇总表.xlsx"
    docx_name = f"{file_prefix}个人工作总结_AI初稿.docx"
    base_name = f"{label}包"
    claim_label = f"{label}{ANNUAL_CLAIM_SUFFIX}"

    tmp_dir = Path(tempfile.mkdtemp(prefix=".build-annual-", dir=str(exports_dir)))
    try:
        plan = _plan_copies(lib, ordered, evidence_dirname)
        _copy_evidence(tmp_dir, plan, evidence_dirname)

        wb = _build_annual_workbook(
            lib,
            plan,
            profile,
            period_label=label,
            file_prefix=file_prefix,
            start_date=start,
            end_date=end,
            generated_at=generated_at,
            claim_after_export=bool(claim_after_export),
        )
        _save_workbook(wb, tmp_dir / xlsx_name)

        sdata = summary_service.build_annual_summary(
            lib,
            ordered,
            profile_obj,
            period_label=file_prefix,
            start_date=start,
            end_date=end,
            use_ai=bool(use_ai),
            ai_settings=ai_settings,
            ai_client=ai_client,
            generated_at=generated_at,
        )
        doc = summary_service.render_annual_docx(sdata)
        try:
            doc.save(tmp_dir / docx_name)
        except OSError as exc:
            raise ExportError(f"写入 Word 工作总结失败：{exc}") from exc

        final_name, final_dir, final_zip, version = _publish_package(exports_dir, tmp_dir, base_name)
    except MaterialHubError:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    except PermissionError as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise ExportError("导出失败：目标文件可能正被 Excel/Word 占用，请关闭后重试") from exc
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise ExportError(f"生成年度申报包失败：{type(exc).__name__}: {exc}") from exc

    # ---- 成功后封存 ----
    warnings: list[str] = list((sdata.get("generation") or {}).get("warnings") or [])
    claimed = False
    claim_result: dict[str, Any] | None = None
    if claim_after_export:
        try:
            claim_result = archive_service.claim_materials(
                lib, [m.id for m in materials], claim_label=claim_label
            )
            claimed = True
        except Exception as exc:  # noqa: BLE001 - 包已生成，封存失败只记录并提示
            warning = f"导出包已生成，但自动封存失败（{type(exc).__name__}: {exc}）；请在年度业绩视图中手动封存。"
            warnings.append(warning)

    _log_export(
        lib,
        f"已导出年度申报包：{label}",
        f"目录：{final_dir.relative_to(lib.root).as_posix()}；共 {len(ordered)} 份；压缩包：{final_zip.name}"
        + (f"；已按「{claim_label}」封存" if claimed else "；未封存"),
        final_name,
    )

    copies = [
        {
            "seq": item["seq"],
            "material_id": item["material_id"],
            "title": item["title"],
            "category": item["category"],
            "category_name": item["category_name"],
            "filename": item["filename"],
            "rel_path": item["rel_path"],
            "path": str(final_dir / item["rel_path"]),
            "size": item.get("copied_size", item["size"]),
        }
        for item in plan
    ]
    categories = {cat.code: sum(1 for item in plan if item["category"] == cat.code) for cat in CATEGORIES}
    files = [xlsx_name, docx_name] + [item["rel_path"] for item in plan]

    return {
        "kind": "annual",
        "ok": True,
        "period_label": label,
        "file_prefix": file_prefix,
        "start_date": start,
        "end_date": end,
        "dir": str(final_dir),
        "zip": str(final_zip),
        "excel": str(final_dir / xlsx_name),
        "docx": str(final_dir / docx_name),
        "evidence_dir": str(final_dir / evidence_dirname),
        "dir_name": final_name,
        "zip_name": final_zip.name,
        "rel_dir": final_dir.relative_to(lib.root).as_posix(),
        "rel_zip": final_zip.relative_to(lib.root).as_posix(),
        "version": version,
        "count": len(ordered),
        "material_ids": [m.id for m in materials],
        "categories": categories,
        "copies": copies,
        "files": files,
        "claimed": claimed,
        "claim": claim_result,
        "claim_label": claim_label,
        "warnings": warnings,
        "summary": sdata.get("generation") or {},
        "generated_at": generated_at,
    }


# --------------------------------------------------------------------------- #
# 公共 API：职称申报导出
# --------------------------------------------------------------------------- #


def export_title(
    lib: Library,
    *,
    rule_path: str | Path | Mapping[str, Any],
    materials: Any = None,
    profile: Any = None,
    use_ai: bool = False,
    ai_settings: Any = None,
    ai_client: Any = None,
    as_of: str | date | None = None,
) -> dict[str, Any]:
    """导出职称申报包（职称申报总台账.xlsx + 12 类佐证材料 + 本人述职 docx + ZIP）。

    ``materials`` 为 None 时取全部带“职称评聘”场景的材料；也可传 ID 列表 / Material 列表。
    **不读取也不修改年度 claimed_records**（已封存材料照常纳入，仅在台账中展示）。
    成功返回键：kind, ok, rule, report, profile, dir, zip, excel, docx, evidence_dir, dir_name,
    zip_name, rel_dir, rel_zip, version, count, material_ids, categories, copies, files,
    claimed(恒为 False), claim(恒为 None), claim_label(""), warnings, summary, generated_at。
    """
    if isinstance(rule_path, Mapping):
        rule = rules_engine.validate_rule(rule_path)
        rule_arg: Any = rule
    else:
        resolved = rules_engine.resolve_rule_path(lib, rule_path)
        rule = rules_engine.load_rule(resolved, lib=lib)
        rule_arg = str(resolved)

    if profile is None:
        profile_obj: Any = _active_profile_or_none(lib)
    else:
        profile_obj = profile
    prof = summary_service.profile_view(profile_obj)

    original = rules_engine.resolve_materials(lib, materials, default_title=True)
    ordered = summary_service.sort_materials_for_export(original)
    _ensure_source_files(lib, ordered)

    report = rules_engine.evaluate_title_report(lib, rule_arg, ordered, prof, as_of=as_of)
    generated_at = now_iso()
    exports_dir = lib.exports_dir
    exports_dir.mkdir(parents=True, exist_ok=True)
    evidence_dirname = TITLE_EVIDENCE_DIRNAME
    base_name = f"职称申报包_{safe_dir_name(rule['name'], max_len=60, default='未命名规则')}"

    tmp_dir = Path(tempfile.mkdtemp(prefix=".build-title-", dir=str(exports_dir)))
    try:
        plan = _plan_copies(lib, ordered, evidence_dirname)
        _copy_evidence(tmp_dir, plan, evidence_dirname)

        sdata = summary_service.build_title_summary(
            lib,
            ordered,
            prof,
            report,
            use_ai=bool(use_ai),
            ai_settings=ai_settings,
            ai_client=ai_client,
            generated_at=generated_at,
        )
        generation = sdata.get("generation") or {}
        wb = _build_title_workbook(
            report, plan, rule=rule, generation=generation, generated_at=generated_at
        )
        _save_workbook(wb, tmp_dir / TITLE_WORKBOOK_NAME)

        doc = summary_service.render_title_docx(sdata)
        try:
            doc.save(tmp_dir / TITLE_DOCX_NAME)
        except OSError as exc:
            raise ExportError(f"写入 Word 述职初稿失败：{exc}") from exc

        final_name, final_dir, final_zip, version = _publish_package(exports_dir, tmp_dir, base_name)
    except MaterialHubError:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    except PermissionError as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise ExportError("导出失败：目标文件可能正被 Excel/Word 占用，请关闭后重试") from exc
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise ExportError(f"生成职称申报包失败：{type(exc).__name__}: {exc}") from exc

    warnings: list[str] = list(report.get("warnings") or [])
    for warning in generation.get("warnings") or []:
        if warning not in warnings:
            warnings.append(warning)

    _log_export(
        lib,
        f"已导出职称申报包：{rule['name']}",
        f"目录：{final_dir.relative_to(lib.root).as_posix()}；共 {len(ordered)} 份；压缩包：{final_zip.name}；"
        f"规则版本 {rule.get('version') or '未注明'}；未改动年度封存状态",
        final_name,
    )

    copies = [
        {
            "seq": item["seq"],
            "material_id": item["material_id"],
            "title": item["title"],
            "category": item["category"],
            "category_name": item["category_name"],
            "filename": item["filename"],
            "rel_path": item["rel_path"],
            "path": str(final_dir / item["rel_path"]),
            "size": item.get("copied_size", item["size"]),
        }
        for item in plan
    ]
    categories = {cat.code: sum(1 for item in plan if item["category"] == cat.code) for cat in CATEGORIES}
    files = [TITLE_WORKBOOK_NAME, TITLE_DOCX_NAME] + [item["rel_path"] for item in plan]

    return {
        "kind": "title",
        "ok": True,
        "rule": report["rule"],
        "report": report,
        "profile": prof,
        "dir": str(final_dir),
        "zip": str(final_zip),
        "excel": str(final_dir / TITLE_WORKBOOK_NAME),
        "docx": str(final_dir / TITLE_DOCX_NAME),
        "evidence_dir": str(final_dir / evidence_dirname),
        "dir_name": final_name,
        "zip_name": final_zip.name,
        "rel_dir": final_dir.relative_to(lib.root).as_posix(),
        "rel_zip": final_zip.relative_to(lib.root).as_posix(),
        "version": version,
        "count": len(ordered),
        "material_ids": [m.id for m in original],
        "categories": categories,
        "copies": copies,
        "files": files,
        "claimed": False,
        "claim": None,
        "claim_label": "",
        "warnings": warnings,
        "summary": generation,
        "generated_at": generated_at,
    }


__all__ = [
    "export_annual",
    "export_title",
    "MATERIAL_DETAIL_HEADERS",
]
