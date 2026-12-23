"""职称评审条件规则引擎：YAML 加载/校验/保存、达标体检、23 项评聘表栏目对照。

规则文件（YAML）的完整字段说明见项目根目录 ``rules_default/RULES_SCHEMA.md``。
本模块只做“体检”和证据归集，不判定任何真实评审结果；示例规则均为非官方模板。
"""

from __future__ import annotations

import copy
import math
import os
import re
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

from app.config import DEFAULT_RULES_DIR, Library
from app.constants import (
    CATEGORY_BY_CODE,
    FORM_ITEM_CATEGORIES,
    FORM_ITEM_TITLES,
    SCENARIOS,
    TITLE_SCENARIO,
)
from app.errors import MaterialHubError, RuleError, ValidationError
from app.models import Material, material_period_overlaps
from app.utils import iso_date, now_iso, parse_date, today_iso

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

RULE_SCHEMA_VERSION = 1
RULE_TYPES: tuple[str, ...] = ("tenure", "count", "sum", "duration", "distinct_years")
RULE_TYPE_LABELS: dict[str, str] = {
    "tenure": "任现职年限",
    "count": "数量计数",
    "sum": "数值汇总",
    "duration": "时长累计",
    "distinct_years": "不同年度数",
}
STATUSES: tuple[str, ...] = ("met", "in_progress", "gap", "unknown")
STATUS_LABELS: dict[str, str] = {
    "met": "已达标",
    "in_progress": "进行中",
    "gap": "有缺口",
    "unknown": "待补充",
}
SEVERITY_LABELS: dict[str, str] = {"hard": "硬性条件", "soft": "参考条件"}

_MAX_EVIDENCE = 500
_MAX_FILTER_DEPTH = 6

_TOP_KEYS = {
    "schema_version",
    "id",
    "name",
    "version",
    "updated_at",
    "target_title",
    "current_title",
    "is_example",
    "description",
    "disclaimer",
    "source_note",
    "as_of",
    "scope",
    "groups",
    "criteria",
}
_CRITERION_KEYS = {
    "id",
    "title",
    "type",
    "target",
    "unit",
    "severity",
    "group",
    "description",
    "filters",
    "scope",
    "value_fields",
    "dedupe_by",
    "year_fields",
    "year_pick",
    "merge_overlaps",
    "as_of",
}
_SCOPE_KEYS = {"since", "until", "categories", "scenarios"}
_GROUP_KEYS = {"id", "title", "description"}
_FILTER_KEYS = {
    "categories",
    "exclude_categories",
    "field_equals",
    "field_contains",
    "field_matches",
    "field_present",
    "field_absent",
    "title_any",
    "title_none",
    "text_any",
    "text_none",
    "tags_any",
    "tags_all",
    "tags_none",
    "any_of",
    "all_of",
    "score_min",
    "score_max",
    "amount_unit_in",
    "include_ids",
    "exclude_ids",
}
_MATERIAL_ATTRS = {
    "id",
    "title",
    "original_name",
    "standard_name",
    "category",
    "effective_date",
    "start_date",
    "end_date",
    "project_group",
    "scenarios",
    "claimed_records",
    "score_or_amount",
    "amount_unit",
    "subject_name",
    "notes",
    "tags",
    "source",
    "stored_path",
    "ownership",
    "is_annual_claimed",
    "filename",
}
_ID_RE = re.compile(r"^[a-z][a-z0-9_\-]{0,63}$")
_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]*(\.[A-Za-z0-9_\-\u4e00-\u9fff]+)*$")
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


# --------------------------------------------------------------------------- #
# 小工具：数值、日期、字段读取
# --------------------------------------------------------------------------- #


def _fmt_num(value: Any) -> str:
    """把数值格式化为简洁文本（整数不带 .0）。"""
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return "—"
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _round2(value: float) -> float:
    return round(float(value) + 1e-9, 2)


def _floor2(value: float) -> float:
    """向下保留两位（用于年限/时长，避免“差一天却四舍五入成已满年”）。"""
    return math.floor(float(value) * 100 + 1e-7) / 100


def _period_text(start: Any, end: Any) -> str:
    s = iso_date(start) or (str(start) if start else "")
    e = iso_date(end) or (str(end) if end else "")
    if s and e and s != e:
        return f"{s} ~ {e}"
    return s or e or "—"


def _add_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:  # 2 月 29 日
        return value.replace(year=value.year + years, day=28)


def years_between(start: date, end: date) -> float:
    """按周年计算两个日期之间的年数，满周年当天即为整数，零头向下保留两位。

    例：2022-09-01 至 2024-09-01 → 2.0；2022-09-01 至 2024-08-31 → 1.99（不提前显示为满 2 年）。
    """
    if end < start:
        return 0.0
    full = end.year - start.year - (1 if (end.month, end.day) < (start.month, start.day) else 0)
    anchor = _add_years(start, full)
    next_anchor = _add_years(start, full + 1)
    span = (next_anchor - anchor).days
    frac = (end - anchor).days / span if span else 0.0
    return _floor2(full + frac)


def _expected_tenure_date(appointment: date, target: float) -> str:
    if abs(target - round(target)) < 1e-9:
        return _add_years(appointment, int(round(target))).isoformat()
    return (appointment + timedelta(days=round(target * 365.25))).isoformat()


def _inclusive_days(start: date, end: date) -> int:
    return (end - start).days + 1


def _get_path(material: Any, path: str) -> Any:
    """读取材料字段；``fields.xxx`` 读取扩展字段，其余读取材料顶层属性。"""
    parts = str(path).split(".")
    if parts[0] == "fields":
        current: Any = getattr(material, "fields", None) or {}
        for part in parts[1:]:
            if isinstance(current, Mapping):
                if part not in current:
                    return None
                current = current[part]
            elif isinstance(current, (list, tuple)) and part.isdigit():
                idx = int(part)
                if idx >= len(current):
                    return None
                current = current[idx]
            else:
                return None
        return current
    if len(parts) == 1 and parts[0] in _MATERIAL_ATTRS:
        return getattr(material, parts[0], None)
    if len(parts) == 1:
        return getattr(material, parts[0], None)
    current = getattr(material, parts[0], None)
    for part in parts[1:]:
        if isinstance(current, Mapping):
            current = current.get(part)
        else:
            return None
    return current


def _iter_texts(value: Any) -> Iterable[str]:
    if value is None:
        return
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield str(k)
            yield from _iter_texts(v)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _iter_texts(item)
    elif isinstance(value, bool):
        return
    else:
        text = str(value).strip()
        if text:
            yield text


def _haystack(material: Any) -> str:
    parts: list[str] = [
        str(getattr(material, "title", "") or ""),
        str(getattr(material, "original_name", "") or ""),
        str(getattr(material, "standard_name", "") or ""),
        str(getattr(material, "subject_name", "") or ""),
        str(getattr(material, "notes", "") or ""),
        str(getattr(material, "project_group", "") or ""),
    ]
    parts.extend(str(t) for t in (getattr(material, "tags", None) or []))
    parts.extend(_iter_texts(getattr(material, "fields", None) or {}))
    return "\n".join(parts).casefold()


def _value_present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    return True


def _scalar_equal(actual: Any, expected: Any) -> bool:
    if actual is None:
        return expected is None or str(expected).strip() == ""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return bool(actual) == bool(expected)
    a_text = str(actual).strip().casefold()
    e_text = str(expected).strip().casefold()
    if a_text == e_text:
        return True
    try:
        return abs(float(actual) - float(expected)) < 1e-9
    except (TypeError, ValueError):
        return False


def _numeric_value(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = str(value).strip().replace(",", "").replace("，", "")
    if not text:
        return None
    match = _NUMBER_RE.search(text)
    if not match:
        return None
    try:
        number = float(match.group(0))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _clean_str(value: Any, *, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


# --------------------------------------------------------------------------- #
# 校验与规范化
# --------------------------------------------------------------------------- #


def _fail(message: str) -> None:
    raise RuleError(message)


def _as_list(value: Any, what: str) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    if value is None:
        return []
    return [value]


def _check_path(path: Any, where: str, *, allow_score: bool = False) -> str:
    text = _clean_str(path)
    if not text or not _PATH_RE.match(text):
        _fail(f"{where}：字段路径 {path!r} 不合法（示例：fields.author_rank、title、score_or_amount）")
    parts = text.split(".")
    if parts[0] == "fields":
        if len(parts) < 2:
            _fail(f"{where}：字段路径 {path!r} 不完整，应写成 fields.字段名")
    elif parts[0] not in _MATERIAL_ATTRS:
        _fail(
            f"{where}：字段路径 {path!r} 的顶层名称不在可筛选字段内。"
            f"可用的顶层字段：{', '.join(sorted(_MATERIAL_ATTRS))}；扩展字段请使用 fields.xxx"
        )
    return text


def _normalize_scope(raw: Any, base: Mapping[str, Any], where: str) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        _fail(f"{where}：scope 必须是映射（键值对）")
    unknown = set(raw) - _SCOPE_KEYS
    if unknown:
        _fail(f"{where}：scope 含未知字段 {sorted(unknown)}；可用字段：since、until、categories、scenarios")
    merged = dict(base or {})
    merged.update(raw)
    since = merged.get("since", "appointment")
    if since is None or (isinstance(since, str) and since.strip().lower() == "all"):
        since_value: Any = "all"
    elif isinstance(since, str) and since.strip().lower() == "appointment":
        since_value = "appointment"
    else:
        parsed = iso_date(since)
        if not parsed:
            _fail(f"{where}：scope.since 必须为 appointment、all 或 YYYY-MM-DD 日期，当前为 {since!r}")
        since_value = parsed
    until = merged.get("until", "as_of")
    if until is None or (isinstance(until, str) and until.strip().lower() == "as_of"):
        until_value = "as_of"
    else:
        parsed = iso_date(until)
        if not parsed:
            _fail(f"{where}：scope.until 必须为 as_of 或 YYYY-MM-DD 日期，当前为 {until!r}")
        until_value = parsed
    categories_raw = merged.get("categories") or []
    categories = _as_list(categories_raw, "scope.categories")
    clean_cats: list[str] = []
    for code in categories:
        text = _clean_str(code)
        if text not in CATEGORY_BY_CODE:
            _fail(f"{where}：scope.categories 含无效类别编号 {code!r}（应为 01-12）")
        if text not in clean_cats:
            clean_cats.append(text)
    scenarios_raw = merged.get("scenarios") or []
    scenarios = _as_list(scenarios_raw, "scope.scenarios")
    clean_scenarios: list[str] = []
    for scenario in scenarios:
        text = _clean_str(scenario)
        if text not in SCENARIOS:
            _fail(f"{where}：scope.scenarios 含无效场景 {scenario!r}；可选值：{list(SCENARIOS)}")
        if text not in clean_scenarios:
            clean_scenarios.append(text)
    if (
        since_value not in ("all", "appointment")
        and until_value not in ("as_of",)
        and since_value > until_value
    ):
        _fail(f"{where}：scope.since（{since_value}）不能晚于 scope.until（{until_value}）")
    return {
        "since": since_value,
        "until": until_value,
        "categories": clean_cats,
        "scenarios": clean_scenarios,
    }


def _normalize_string_list(value: Any, where: str, *, allow_scalar: bool = True) -> list[str]:
    if value is None:
        return []
    items = _as_list(value, where) if allow_scalar else list(value)
    out: list[str] = []
    for item in items:
        if item is None or isinstance(item, (Mapping, list, tuple, set)):
            _fail(f"{where}：列表项必须为字符串，当前为 {item!r}")
        text = str(item).strip()
        if not text:
            continue
        if text not in out:
            out.append(text)
    return out


def _normalize_filters(raw: Any, where: str, *, depth: int = 0) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        _fail(f"{where}：filters 必须是映射（键值对）")
    if depth > _MAX_FILTER_DEPTH:
        _fail(f"{where}：filters 的 any_of / all_of 嵌套层数超过 {_MAX_FILTER_DEPTH} 层")
    unknown = set(raw) - _FILTER_KEYS
    if unknown:
        _fail(
            f"{where}：filters 含未知字段 {sorted(unknown)}；可用字段：{', '.join(sorted(_FILTER_KEYS))}"
        )
    out: dict[str, Any] = {}
    sub_where = f"{where}.filters" if where else "filters"
    for key, value in raw.items():
        if value is None:
            continue
        if key in ("categories", "exclude_categories"):
            items = _normalize_string_list(value, f"{sub_where}.{key}")
            for code in items:
                if code not in CATEGORY_BY_CODE:
                    _fail(f"{sub_where}.{key}：无效类别编号 {code!r}（应为 01-12）")
            if items:
                out[key] = items
        elif key in ("field_equals", "field_contains", "field_matches"):
            if not isinstance(value, Mapping) or not value:
                _fail(f"{sub_where}.{key}：必须是“字段路径: 取值”的非空映射")
            mapping: dict[str, Any] = {}
            for field_path, expected in value.items():
                path = _check_path(field_path, f"{sub_where}.{key}")
                if key == "field_equals":
                    if isinstance(expected, Mapping):
                        _fail(f"{sub_where}.{key}.{path}：取值不能是映射，应为标量或列表")
                    mapping[path] = copy.deepcopy(expected) if isinstance(expected, list) else expected
                elif key == "field_contains":
                    tokens = _normalize_string_list(expected, f"{sub_where}.{key}.{path}")
                    if not tokens:
                        _fail(f"{sub_where}.{key}.{path}：至少提供一个非空关键词")
                    mapping[path] = tokens
                else:  # field_matches
                    patterns = _normalize_string_list(expected, f"{sub_where}.{key}.{path}")
                    if not patterns:
                        _fail(f"{sub_where}.{key}.{path}：至少提供一个非空正则表达式")
                    for pattern in patterns:
                        try:
                            re.compile(pattern)
                        except re.error as exc:
                            _fail(f"{sub_where}.{key}.{path}：正则表达式 {pattern!r} 无法编译：{exc}")
                    mapping[path] = patterns
            if mapping:
                out[key] = mapping
        elif key in ("field_present", "field_absent"):
            paths = []
            for field_path in _as_list(value, f"{sub_where}.{key}"):
                paths.append(_check_path(field_path, f"{sub_where}.{key}"))
            if paths:
                out[key] = paths
        elif key in ("title_any", "title_none", "text_any", "text_none", "tags_any", "tags_all", "tags_none", "amount_unit_in"):
            tokens = _normalize_string_list(value, f"{sub_where}.{key}")
            if key == "amount_unit_in":
                out[key] = [t.casefold() for t in tokens]
            elif tokens:
                out[key] = tokens
        elif key in ("score_min", "score_max"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                _fail(f"{sub_where}.{key}：必须为数字")
            out[key] = float(value)
        elif key in ("include_ids", "exclude_ids"):
            try:
                ids = [int(x) for x in _as_list(value, f"{sub_where}.{key}")]
            except (TypeError, ValueError):
                _fail(f"{sub_where}.{key}：必须为材料 ID（整数）列表")
            if ids:
                out[key] = ids
        elif key in ("any_of", "all_of"):
            if not isinstance(value, (list, tuple)) or not value:
                _fail(f"{sub_where}.{key}：必须是非空的过滤条件列表")
            subs: list[dict[str, Any]] = []
            for idx, sub in enumerate(value, start=1):
                if not isinstance(sub, Mapping):
                    _fail(f"{sub_where}.{key}[{idx}]：每一项都必须是映射")
                subs.append(_normalize_filters(sub, f"{sub_where}.{key}[{idx}]", depth=depth + 1))
            if subs:
                out[key] = subs
    if "score_min" in out and "score_max" in out and out["score_min"] > out["score_max"]:
        _fail(f"{sub_where}：score_min 不能大于 score_max")
    return out


def _normalize_target(value: Any, criterion_type: str, where: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(f"{where}：target 必须为数字")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        _fail(f"{where}：target 必须为不小于 0 的有限数字")
    if abs(number - round(number)) < 1e-9:
        number = int(round(number))
    if number == 0 and criterion_type != "count":
        _fail(f"{where}：只有 count 类型允许 target 为 0（用于“零违规”检查）")
    if criterion_type in ("tenure", "duration", "distinct_years") and number <= 0:
        _fail(f"{where}：{criterion_type} 类型的 target 必须大于 0")
    return number


def validate_rule(data: Any) -> dict[str, Any]:
    """校验规则数据并返回补全默认值后的规范化副本；不合法时抛出 RuleError。"""
    if not isinstance(data, Mapping):
        _fail("规则文件顶层必须是 YAML 映射（键值对），不能为空")
    unknown = set(data) - _TOP_KEYS
    if unknown:
        _fail(f"规则顶层含未知字段 {sorted(unknown)}；可用字段：{', '.join(sorted(_TOP_KEYS))}")

    schema_version = data.get("schema_version", RULE_SCHEMA_VERSION)
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        _fail("schema_version 必须为整数 1")
    if schema_version != RULE_SCHEMA_VERSION:
        _fail(f"不支持的 schema_version={schema_version}；当前仅支持 {RULE_SCHEMA_VERSION}")

    rule_id = _clean_str(data.get("id"))
    if not rule_id or not _ID_RE.match(rule_id):
        _fail("id 必填，且只能由小写字母、数字、下划线、连字符组成（以字母开头，2-64 位）")
    name = _clean_str(data.get("name"))
    if not name:
        _fail("name（规则名称）必填")
    if len(name) > 120:
        _fail("name 过长（最多 120 个字符）")

    is_example = data.get("is_example", False)
    if not isinstance(is_example, bool):
        _fail("is_example 必须为 true 或 false")
    disclaimer = _clean_str(data.get("disclaimer"))
    if is_example and not disclaimer:
        _fail("is_example: true 的示例规则必须填写 disclaimer，明确标注“示例 · 非官方政策”")
    if is_example and not any(word in disclaimer for word in ("非官方", "示例", "演示")):
        _fail("示例规则的 disclaimer 必须明确说明“示例/非官方/演示”性质，避免被误当作真实政策")
    source_note = _clean_str(data.get("source_note"))
    if is_example and not source_note:
        _fail("is_example: true 的示例规则必须填写 source_note，说明模板来源（如：项目组编写的演示模板）")

    rule_as_of = data.get("as_of")
    rule_as_of_iso: str | None = None
    if rule_as_of is not None and rule_as_of != "":
        rule_as_of_iso = iso_date(rule_as_of)
        if not rule_as_of_iso:
            _fail("as_of 必须为 YYYY-MM-DD 日期或留空")

    scope = _normalize_scope(
        data.get("scope"),
        {"since": "appointment", "until": "as_of", "categories": [], "scenarios": []},
        "规则",
    )

    groups_raw = data.get("groups")
    groups: list[dict[str, str]] = []
    group_ids: list[str] = []
    if groups_raw is not None:
        if not isinstance(groups_raw, (list, tuple)):
            _fail("groups 必须为列表")
        for idx, item in enumerate(groups_raw, start=1):
            where = f"groups 第 {idx} 项"
            if not isinstance(item, Mapping):
                _fail(f"{where}：必须为映射")
            unknown_group_keys = set(item) - _GROUP_KEYS
            if unknown_group_keys:
                _fail(f"{where}：含未知字段 {sorted(unknown_group_keys)}；可用字段：id、title、description")
            gid = _clean_str(item.get("id"))
            if not gid or not _ID_RE.match(gid):
                _fail(f"{where}：id 必填，且只能由小写字母、数字、下划线、连字符组成")
            if gid in group_ids:
                _fail(f"{where}：id “{gid}” 重复")
            gtitle = _clean_str(item.get("title")) or gid
            group_ids.append(gid)
            groups.append(
                {
                    "id": gid,
                    "title": gtitle[:80],
                    "description": _clean_str(item.get("description"))[:300],
                }
            )

    criteria_raw = data.get("criteria")
    if not isinstance(criteria_raw, (list, tuple)) or not criteria_raw:
        _fail("criteria 必填，且至少包含 1 条评审条件")

    criteria: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, raw in enumerate(criteria_raw, start=1):
        where = f"criteria 第 {idx} 条"
        if not isinstance(raw, Mapping):
            _fail(f"{where}：必须为映射")
        unknown_c = set(raw) - _CRITERION_KEYS
        if unknown_c:
            _fail(
                f"{where}：含未知字段 {sorted(unknown_c)}；可用字段：{', '.join(sorted(_CRITERION_KEYS))}"
            )
        cid = _clean_str(raw.get("id"))
        if not cid or not _ID_RE.match(cid):
            _fail(f"{where}：id 必填，且只能由小写字母、数字、下划线、连字符组成（以字母开头，2-64 位）")
        if cid in seen_ids:
            _fail(f"{where}：id “{cid}” 重复，每条条件的 id 必须唯一")
        seen_ids.add(cid)
        where = f"criteria 第 {idx} 条（{cid}）"

        ctype = _clean_str(raw.get("type"))
        if ctype not in RULE_TYPES:
            _fail(f"{where}：type 必须为 {list(RULE_TYPES)} 之一，当前为 {ctype!r}")
        title = _clean_str(raw.get("title"))
        if not title:
            _fail(f"{where}：title 必填")
        if len(title) > 120:
            _fail(f"{where}：title 过长（最多 120 个字符）")
        if "target" not in raw:
            _fail(f"{where}：target 必填")
        target = _normalize_target(raw.get("target"), ctype, where)

        default_units = {
            "tenure": "年",
            "duration": "年",
            "count": "项",
            "sum": "",
            "distinct_years": "个年度",
        }
        unit = _clean_str(raw.get("unit"), default=default_units[ctype])
        if not unit:
            _fail(f"{where}：unit（计量单位）必填；例如 年、学时、篇、项、个年度")
        if len(unit) > 20:
            _fail(f"{where}：unit 过长（最多 20 个字符）")

        severity = _clean_str(raw.get("severity"), default="hard").lower()
        if severity not in ("hard", "soft"):
            _fail(f"{where}：severity 必须为 hard（硬性条件）或 soft（参考条件）")

        group = _clean_str(raw.get("group"))
        if group and group not in group_ids:
            # 未声明的分组按 id 自动补入，既宽容又不丢分组信息。
            group_ids.append(group)
            groups.append({"id": group, "title": group, "description": ""})

        description = _clean_str(raw.get("description"))
        filters = _normalize_filters(raw.get("filters"), where)
        c_scope = _normalize_scope(raw.get("scope"), scope, where)

        criterion_as_of: str | None = None
        if raw.get("as_of") is not None and raw.get("as_of") != "":
            criterion_as_of = iso_date(raw.get("as_of"))
            if not criterion_as_of:
                _fail(f"{where}：as_of 必须为 YYYY-MM-DD 日期或留空")

        # ---- 类型专属参数 ----
        # 注意：validate_rule 必须幂等（validate_rule(validate_rule(x)) == validate_rule(x)）。
        # 规范化结果会对所有条件补齐 value_fields/year_fields/merge_overlaps/dedupe_by 等默认值，
        # 因此对“不适用类型”仅拒绝非默认值，允许空列表 / 默认值原样通过二次校验。
        value_fields: list[str] = []
        raw_value_fields = raw.get("value_fields")
        if ctype == "sum":
            if raw_value_fields is None:
                value_fields = ["score_or_amount"]
            else:
                if not isinstance(raw_value_fields, (list, tuple)) or not raw_value_fields:
                    _fail(f"{where}：value_fields 必须为非空列表，例如 [score_or_amount, fields.hours]")
                for f in raw_value_fields:
                    value_fields.append(_check_path(f, f"{where}.value_fields"))
        elif raw_value_fields not in (None, [], ()):
            _fail(f"{where}：value_fields 仅适用于 type: sum 的条件")

        dedupe_by = _clean_str(raw.get("dedupe_by"), default="").lower()
        if ctype in ("count", "sum", "duration"):
            if dedupe_by:
                if dedupe_by not in ("none", "material", "project_group", "title"):
                    _fail(f"{where}：dedupe_by 必须为 none、material、project_group、title 之一")
            else:
                dedupe_by = "project_group" if ctype in ("count", "duration") else "none"
        else:
            if dedupe_by and dedupe_by != "none":
                _fail(f"{where}：dedupe_by 仅适用于 count / sum / duration 类型")
            dedupe_by = "none"

        year_fields: list[str] = []
        year_pick = "first"
        if ctype == "distinct_years":
            raw_year_fields = raw.get("year_fields")
            if raw_year_fields is None:
                year_fields = ["effective_date", "start_date", "end_date"]
            else:
                if not isinstance(raw_year_fields, (list, tuple)) or not raw_year_fields:
                    _fail(f"{where}：year_fields 必须为非空列表，例如 [fields.assessment_year, effective_date]")
                for f in raw_year_fields:
                    year_fields.append(_check_path(f, f"{where}.year_fields"))
            raw_pick = raw.get("year_pick", "first")
            if raw_pick not in ("first", "last"):
                _fail(f"{where}：year_pick 必须为 first 或 last")
            year_pick = str(raw_pick)
        else:
            if raw.get("year_fields") not in (None, [], ()) or raw.get("year_pick") not in (None, "first"):
                _fail(f"{where}：year_fields / year_pick 仅适用于 type: distinct_years 的条件")

        merge_overlaps = True
        raw_merge = raw.get("merge_overlaps")
        if raw_merge is not None:
            if ctype != "duration":
                if raw_merge is not True:
                    _fail(f"{where}：merge_overlaps 仅适用于 type: duration 的条件")
            else:
                if not isinstance(raw_merge, bool):
                    _fail(f"{where}：merge_overlaps 必须为 true 或 false")
                merge_overlaps = bool(raw_merge)

        criteria.append(
            {
                "id": cid,
                "title": title,
                "type": ctype,
                "target": target,
                "unit": unit,
                "severity": severity,
                "group": group,
                "description": description,
                "filters": filters,
                "scope": c_scope,
                "value_fields": value_fields,
                "dedupe_by": dedupe_by,
                "year_fields": year_fields,
                "year_pick": year_pick,
                "merge_overlaps": merge_overlaps,
                "as_of": criterion_as_of,
            }
        )

    return {
        "schema_version": RULE_SCHEMA_VERSION,
        "id": rule_id,
        "name": name,
        "version": _clean_str(data.get("version")) or "1.0",
        "updated_at": _clean_str(data.get("updated_at")),
        "target_title": _clean_str(data.get("target_title")),
        "current_title": _clean_str(data.get("current_title")),
        "is_example": is_example,
        "description": _clean_str(data.get("description")),
        "disclaimer": disclaimer,
        "source_note": source_note,
        "as_of": rule_as_of_iso,
        "scope": scope,
        "groups": groups,
        "criteria": criteria,
    }


# --------------------------------------------------------------------------- #
# 规则文件加载 / 保存 / 发现
# --------------------------------------------------------------------------- #


def _read_rule_file(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise RuleError(f"规则文件不存在：{path}") from exc
    except OSError as exc:
        raise RuleError(f"无法读取规则文件 {path}：{exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RuleError(f"规则文件不是合法 YAML（{path.name}）：{exc}") from exc
    if data is None:
        raise RuleError(f"规则文件为空：{path}")
    try:
        return validate_rule(data)
    except RuleError as exc:
        raise RuleError(f"规则校验失败（{path.name}）：{exc}") from exc


def resolve_rule_path(lib: Library | None, rule_path: str | Path) -> Path:
    """把规则名/路径解析为实际文件：支持绝对路径、当前目录、lib.rules_dir、rules_default。"""
    if rule_path is None or str(rule_path).strip() == "":
        raise RuleError("未指定规则文件")
    raw = Path(str(rule_path)).expanduser()
    names = [raw.name]
    if raw.suffix.lower() not in (".yaml", ".yml"):
        names.extend([f"{raw.name}.yaml", f"{raw.name}.yml"])

    candidates: list[Path] = []
    if raw.is_absolute():
        candidates.append(raw)
        if raw.suffix.lower() not in (".yaml", ".yml"):
            candidates.extend([raw.with_name(n) for n in names[1:]])
    else:
        candidates.append(Path.cwd() / raw)
        if raw.suffix.lower() not in (".yaml", ".yml"):
            candidates.extend([Path.cwd() / n for n in names[1:]])
        if lib is not None:
            candidates.extend(lib.rules_dir / n for n in names)
        candidates.append(DEFAULT_RULES_DIR / raw)
        if raw.suffix.lower() not in (".yaml", ".yml"):
            candidates.extend(DEFAULT_RULES_DIR / n for n in names[1:])

    seen: set[str] = set()
    for candidate in candidates:
        key = os.path.normcase(str(candidate))
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            continue
    raise RuleError(f"未找到规则文件：{rule_path}（已尝试当前目录、材料库 rules/ 与项目 rules_default/）")


def load_rule(rule_path: str | Path, *, lib: Library | None = None) -> dict[str, Any]:
    """加载并校验一份 YAML 规则，返回补全默认值后的规范化 dict。"""
    path = resolve_rule_path(lib, rule_path)
    return _read_rule_file(path)


def save_rule(path: str | Path, data: Mapping[str, Any]) -> Path:
    """校验后原子写入 YAML 规则文件（按规范化字段重写，原有注释不保留）。"""
    normalized = validate_rule(data)
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = Path.cwd() / target
    target.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# 师材 · 示例规则（非官方政策，仅用于功能演示；请勿作为真实申报依据）\n"
        if normalized["is_example"]
        else "# 师材 · 自定义职称评审条件规则（请以学校正式文件为准）\n"
    )
    payload = yaml.safe_dump(normalized, allow_unicode=True, sort_keys=False, width=110)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(header)
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return target


def list_rule_files(lib: Library | None = None) -> list[Path]:
    """列出可用规则文件（材料库 rules/ 优先，其后为项目 rules_default/；按文件名去重）。"""
    chosen: dict[str, Path] = {}
    dirs: list[Path] = []
    if lib is not None:
        dirs.append(lib.rules_dir)
    dirs.append(DEFAULT_RULES_DIR)
    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir(), key=lambda p: p.name):
            if path.is_file() and path.suffix.lower() in (".yaml", ".yml"):
                key = path.name.casefold()
                if key not in chosen:
                    chosen[key] = path.resolve()
    return sorted(chosen.values(), key=lambda p: p.name)


def rule_summaries(lib: Library | None = None) -> list[dict[str, Any]]:
    """返回规则摘要列表，供界面下拉框使用；无效规则也会返回 error 字段而不抛出。"""
    result: list[dict[str, Any]] = []
    for path in list_rule_files(lib):
        try:
            rule = _read_rule_file(path)
            result.append(
                {
                    "id": rule["id"],
                    "name": rule["name"],
                    "version": rule["version"],
                    "target_title": rule["target_title"],
                    "current_title": rule["current_title"],
                    "description": rule["description"],
                    "is_example": rule["is_example"],
                    "disclaimer": rule["disclaimer"],
                    "source_note": rule["source_note"],
                    "criteria_count": len(rule["criteria"]),
                    "path": str(path),
                    "filename": path.name,
                    "valid": True,
                    "error": "",
                }
            )
        except RuleError as exc:
            result.append(
                {
                    "id": path.stem,
                    "name": path.stem,
                    "version": "",
                    "target_title": "",
                    "current_title": "",
                    "description": "",
                    "is_example": False,
                    "disclaimer": "",
                    "source_note": "",
                    "criteria_count": 0,
                    "path": str(path),
                    "filename": path.name,
                    "valid": False,
                    "error": str(exc),
                }
            )
    return result


# --------------------------------------------------------------------------- #
# 材料解析
# --------------------------------------------------------------------------- #


def resolve_materials(
    lib: Library | None,
    materials: Any = None,
    *,
    default_title: bool = False,
) -> list[Material]:
    """把 None / 单个 Material / ID 列表 / Material 列表统一解析为去重后的材料列表（保持输入顺序）。

    ``materials is None`` 时：``default_title=True`` 返回职称评聘场景材料，否则返回全部材料。
    """
    from app.services.materials import get_material, list_materials, title_materials

    if materials is None:
        if lib is None:
            raise ValidationError("未提供材料库，无法加载材料")
        return title_materials(lib) if default_title else list_materials(lib)

    if isinstance(materials, (Material, int, str)) or not isinstance(materials, Iterable):
        items: list[Any] = [materials]
    else:
        items = list(materials)

    out: list[Material] = []
    seen: set[int] = set()
    for item in items:
        if isinstance(item, Material):
            material: Material | None = item
        elif isinstance(item, bool):
            raise ValidationError(f"无法识别的材料选择项：{item!r}")
        elif isinstance(item, int):
            material = get_material(lib, item) if lib is not None else None
        elif isinstance(item, str) and item.strip().isdigit():
            material = get_material(lib, int(item.strip())) if lib is not None else None
        elif isinstance(item, Mapping) and "id" in item:
            material = get_material(lib, int(item["id"])) if lib is not None else None
        else:
            raise ValidationError(f"无法识别的材料选择项：{item!r}")
        if material is None:
            raise ValidationError(f"材料 #{item} 不存在或已从底库移除，请刷新后重新选择")
        if material.id in seen:
            continue
        seen.add(material.id)
        out.append(material)
    return out


# --------------------------------------------------------------------------- #
# 规则求值：scope / filters
# --------------------------------------------------------------------------- #


def _profile_dict(lib: Library | None, profile: Any) -> dict[str, Any]:
    if profile is None:
        if lib is not None:
            try:
                from app.services.profiles import get_active_profile

                profile = get_active_profile(lib)
            except MaterialHubError:
                profile = None
    if profile is None:
        raw: dict[str, Any] = {}
    elif hasattr(profile, "to_dict"):
        raw = dict(profile.to_dict())
    elif isinstance(profile, Mapping):
        raw = dict(profile)
    else:
        raise ValidationError("profile 必须为 Profile 对象或映射")
    appointment = raw.get("appointment_date")
    if appointment:
        appointment = iso_date(appointment) or str(appointment)
    else:
        appointment = None
    return {
        "id": raw.get("id"),
        "label": str(raw.get("label") or ""),
        "name": str(raw.get("name") or ""),
        "aliases": list(raw.get("aliases") or []),
        "department": str(raw.get("department") or ""),
        "school": str(raw.get("school") or ""),
        "current_title": str(raw.get("current_title") or ""),
        "target_title": str(raw.get("target_title") or ""),
        "appointment_date": appointment,
        "exclude_names": list(raw.get("exclude_names") or []),
    }


def _resolve_scope(
    scope: Mapping[str, Any], profile: Mapping[str, Any], as_of: date
) -> tuple[dict[str, Any] | None, str]:
    """把 scope 解析为具体日期；返回 (解析结果, 错误说明)。scope.since=appointment 且画像缺日期时返回 (None, 原因)。"""
    since_raw = scope.get("since", "appointment")
    since_date: date | None
    if since_raw in (None, "all"):
        since_date = None
    elif since_raw == "appointment":
        since_date = parse_date(profile.get("appointment_date"))
        if since_date is None:
            return None, "画像未填写“现职称聘任日期”，无法确定“任现职以来”的统计范围"
    else:
        since_date = parse_date(since_raw)
        if since_date is None:
            return None, f"scope.since 日期无效：{since_raw!r}"
    until_raw = scope.get("until", "as_of")
    if until_raw in (None, "as_of"):
        until_date: date | None = as_of
    else:
        until_date = parse_date(until_raw)
        if until_date is None:
            return None, f"scope.until 日期无效：{until_raw!r}"
    return {
        "since": since_date.isoformat() if since_date else None,
        "until": until_date.isoformat() if until_date else None,
        "categories": list(scope.get("categories") or []),
        "scenarios": list(scope.get("scenarios") or []),
        "resolved": True,
    }, ""


def _material_in_scope(material: Material, scope: Mapping[str, Any]) -> bool:
    categories = scope.get("categories") or []
    if categories and material.category not in categories:
        return False
    scenarios = scope.get("scenarios") or []
    if scenarios and not any(s in material.scenarios for s in scenarios):
        return False
    since = scope.get("since")
    until = scope.get("until")
    if since or until:
        return material_period_overlaps(material, since, until)
    return True


def _matches_filters(material: Material, filters: Mapping[str, Any]) -> bool:
    if not filters:
        return True
    for sub in filters.get("any_of", []) or []:
        if _matches_filters(material, sub):
            break
    else:
        if filters.get("any_of"):
            return False
    for sub in filters.get("all_of", []) or []:
        if not _matches_filters(material, sub):
            return False

    categories = filters.get("categories")
    if categories and material.category not in categories:
        return False
    exclude_categories = filters.get("exclude_categories")
    if exclude_categories and material.category in exclude_categories:
        return False
    if "include_ids" in filters and material.id not in set(filters["include_ids"]):
        return False
    if "exclude_ids" in filters and material.id in set(filters["exclude_ids"]):
        return False

    if "score_min" in filters:
        score = material.score_or_amount
        if score is None or float(score) < float(filters["score_min"]):
            return False
    if "score_max" in filters:
        score = material.score_or_amount
        if score is None or float(score) > float(filters["score_max"]):
            return False
    if "amount_unit_in" in filters:
        if str(material.amount_unit or "").strip().casefold() not in set(filters["amount_unit_in"]):
            return False

    for path, expected in (filters.get("field_equals") or {}).items():
        actual = _get_path(material, path)
        options = expected if isinstance(expected, (list, tuple)) else [expected]
        actual_items = actual if isinstance(actual, (list, tuple, set)) else [actual]
        if not any(_scalar_equal(a, e) for a in actual_items for e in options):
            return False

    for path, tokens in (filters.get("field_contains") or {}).items():
        actual = _get_path(material, path)
        actual_texts = [t.casefold() for t in _iter_texts(actual)]
        if not actual_texts:
            return False
        if not any(token.casefold() in text for token in tokens for text in actual_texts):
            return False

    for path, patterns in (filters.get("field_matches") or {}).items():
        actual = _get_path(material, path)
        actual_texts = [t for t in _iter_texts(actual)]
        if not actual_texts:
            return False
        if not any(re.search(p, text, flags=re.IGNORECASE) for p in patterns for text in actual_texts):
            return False

    for path in filters.get("field_present") or []:
        if not _value_present(_get_path(material, path)):
            return False
    for path in filters.get("field_absent") or []:
        if _value_present(_get_path(material, path)):
            return False

    title_cf = (material.title or "").casefold()
    title_any = filters.get("title_any") or []
    if title_any and not any(token.casefold() in title_cf for token in title_any):
        return False
    for token in filters.get("title_none") or []:
        if token.casefold() in title_cf:
            return False

    if filters.get("text_any") or filters.get("text_none"):
        hay = _haystack(material)
        text_any = filters.get("text_any") or []
        if text_any and not any(token.casefold() in hay for token in text_any):
            return False
        for token in filters.get("text_none") or []:
            if token.casefold() in hay:
                return False

    tags_cf = [str(t).casefold() for t in (material.tags or [])]
    tags_any = filters.get("tags_any") or []
    if tags_any and not any(any(token.casefold() in tag for tag in tags_cf) for token in tags_any):
        return False
    for token in filters.get("tags_all") or []:
        if not any(token.casefold() in tag for tag in tags_cf):
            return False
    for token in filters.get("tags_none") or []:
        if any(token.casefold() in tag for tag in tags_cf):
            return False
    return True


def _dedupe_key(material: Material, mode: str) -> tuple[str, Any]:
    if mode == "project_group":
        group = str(material.project_group or "").strip()
        if group:
            return ("project_group", group.casefold())
    elif mode == "title":
        title = re.sub(r"[\s_\-—–·:：,，.。()（）\[\]【】]+", "", str(material.title or "")).casefold()
        if title:
            return ("title", title)
    return ("material", material.id)


def _dedupe(materials: Sequence[Material], mode: str) -> tuple[list[Material], list[tuple[Material, Material]]]:
    """返回 (去重后的材料, [(被去重材料, 首次计入的材料), ...])。"""
    if mode in (None, "", "none", "material"):
        return list(materials), []
    kept: list[Material] = []
    duplicates: list[tuple[Material, Material]] = []
    seen: dict[tuple[str, Any], Material] = {}
    for material in materials:
        key = _dedupe_key(material, mode)
        if key[0] == "material":
            kept.append(material)
            seen[key] = material
            continue
        if key in seen:
            duplicates.append((material, seen[key]))
        else:
            seen[key] = material
            kept.append(material)
    return kept, duplicates


# --------------------------------------------------------------------------- #
# 证据条目
# --------------------------------------------------------------------------- #


def _category_name(code: str) -> str:
    cat = CATEGORY_BY_CODE.get(str(code))
    return f"{cat.code} {cat.name}" if cat else str(code)


def _evidence(
    material: Material,
    *,
    role: str = "counted",
    value: Any = None,
    value_text: str = "",
    note: str = "",
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "material_id": material.id,
        "title": material.title,
        "category": material.category,
        "category_name": _category_name(material.category),
        "effective_date": material.effective_date,
        "start_date": material.start_date,
        "end_date": material.end_date,
        "period": _period_text(material.period_start, material.period_end),
        "value": value,
        "value_text": value_text,
        "role": role,
        "note": note,
    }
    if extra:
        entry.update(extra)
    return entry


def _cap_evidence(entries: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    if len(entries) > _MAX_EVIDENCE:
        return entries[:_MAX_EVIDENCE], True
    return entries, False


def _make_common_entry(criterion: Mapping[str, Any], scope_info: Mapping[str, Any] | None) -> dict[str, Any]:
    target = criterion["target"]
    unit = criterion["unit"]
    return {
        "id": criterion["id"],
        "title": criterion["title"],
        "type": criterion["type"],
        "type_label": RULE_TYPE_LABELS.get(criterion["type"], criterion["type"]),
        "group": criterion["group"],
        "group_title": "",
        "severity": criterion["severity"],
        "severity_label": SEVERITY_LABELS.get(criterion["severity"], criterion["severity"]),
        "description": criterion["description"],
        "target": target,
        "unit": unit,
        "display_target": f"{_fmt_num(target)} {unit}".strip(),
        "value": None,
        "display_value": "—",
        "status": "unknown",
        "status_label": STATUS_LABELS["unknown"],
        "progress": 0.0,
        "gap": target if target is not None else None,
        "summary": "",
        "note": "",
        "evidence": [],
        "evidence_total": 0,
        "evidence_truncated": False,
        "matched_count": 0,
        "deduped_count": 0,
        "counted_count": 0,
        "scope": dict(scope_info) if scope_info else {"resolved": False},
        "filters": copy.deepcopy(dict(criterion["filters"])),
        "warnings": [],
        "detail": {},
    }


def _finalize(
    entry: dict[str, Any],
    *,
    status: str,
    value: Any,
    gap: Any,
    progress: float | None = None,
    summary: str = "",
    note: str = "",
    evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    target = entry["target"]
    unit = entry["unit"]
    entry["status"] = status
    entry["status_label"] = STATUS_LABELS.get(status, status)
    entry["value"] = value
    entry["display_value"] = (
        f"{_fmt_num(value)} {unit}".strip() if value is not None else "—"
    )
    if gap is None:
        if value is None:
            gap = target
        elif target == 0:
            gap = _round2(value) if isinstance(value, (int, float)) else 0
        else:
            gap = _round2(max(0.0, float(target) - float(value)))
    entry["gap"] = gap
    if progress is None:
        if target == 0:
            progress = 1.0 if status == "met" else 0.0
        elif value is None:
            progress = 0.0
        else:
            progress = max(0.0, min(1.0, round(float(value) / float(target), 3)))
    entry["progress"] = progress
    entry["summary"] = summary
    entry["note"] = note
    if evidence is not None:
        entry["evidence_total"] = len(evidence)
        capped, truncated = _cap_evidence(evidence)
        entry["evidence"] = capped
        entry["evidence_truncated"] = truncated
    return entry


def _unknown_entry(
    entry: dict[str, Any], note: str, *, evidence: list[dict[str, Any]] | None = None, **detail: Any
) -> dict[str, Any]:
    entry["warnings"].append(note)
    if detail:
        entry["detail"].update(detail)
    return _finalize(entry, status="unknown", value=None, gap=entry["target"], summary=f"待补充：{note}", note=note, evidence=evidence)


# --------------------------------------------------------------------------- #
# 五类条件的求值
# --------------------------------------------------------------------------- #


def _evaluate_tenure(
    criterion: Mapping[str, Any],
    entry: dict[str, Any],
    profile: Mapping[str, Any],
    as_of: date,
) -> dict[str, Any]:
    appointment = parse_date(profile.get("appointment_date"))
    eff_as_of = parse_date(criterion.get("as_of")) if criterion.get("as_of") else as_of
    assert eff_as_of is not None
    target = float(criterion["target"])
    entry["detail"] = {
        "appointment_date": appointment.isoformat() if appointment else None,
        "as_of": eff_as_of.isoformat(),
        "expected_date": None,
    }
    if appointment is None:
        return _unknown_entry(entry, "画像未填写“现职称聘任日期”，无法计算任现职年限")
    if appointment > eff_as_of:
        entry["detail"]["appointment_date"] = appointment.isoformat()
        return _unknown_entry(
            entry,
            f"现职称聘任日期（{appointment.isoformat()}）晚于统计截止日（{eff_as_of.isoformat()}），请核对画像或统计日期",
        )
    value = years_between(appointment, eff_as_of)
    expected = _expected_tenure_date(appointment, target)
    entry["detail"]["expected_date"] = expected
    gap = max(0.0, _round2(target - value))
    if value + 1e-9 >= target:
        return _finalize(
            entry,
            status="met",
            value=value,
            gap=0,
            summary=f"已达标：任现职 {_fmt_num(value)} 年，要求 {_fmt_num(target)} 年（聘任日期 {appointment.isoformat()}）。",
        )
    return _finalize(
        entry,
        status="in_progress",
        value=value,
        gap=gap,
        summary=(
            f"进行中：任现职 {_fmt_num(value)} 年，要求 {_fmt_num(target)} 年，尚差 {_fmt_num(gap)} 年；"
            f"预计 {expected} 满足年限要求（按周年估算）。"
        ),
        note=f"预计满足日期：{expected}（估算，供参考）",
    )


def _evaluate_count(
    criterion: Mapping[str, Any],
    entry: dict[str, Any],
    filtered: list[Material],
    *,
    as_of: date,
) -> dict[str, Any]:
    target = criterion["target"]
    kept, duplicates = _dedupe(filtered, criterion["dedupe_by"])
    value = len(kept)
    matched_count = len(filtered)
    evidence: list[dict[str, Any]] = [
        _evidence(m, role="counted", value=1, value_text=m.title) for m in kept
    ]
    dup_owner: dict[int, Material] = {}
    for dup, owner in duplicates:
        dup_owner[dup.id] = owner
        evidence.append(
            _evidence(
                dup,
                role="duplicate",
                value=0,
                value_text="",
                note=f"同一去重键，仅计 1 次（已计入 #{owner.id}《{owner.title}》）",
            )
        )
    # 保持证据顺序：先计入项，再被去重项（按过滤顺序稳定）
    order = {m.id: i for i, m in enumerate(filtered)}
    evidence.sort(key=lambda e: order.get(e["material_id"], 0))
    entry.update(
        matched_count=matched_count,
        deduped_count=len(kept),
        counted_count=value,
        detail={"dedupe_by": criterion["dedupe_by"], "duplicate_count": len(duplicates)},
    )
    if target == 0:
        if value == 0:
            entry["warnings"].append("未匹配到相关记录，本项按“未发现负面记录”判定；请确认相关材料已归档。")
            return _finalize(
                entry,
                status="met",
                value=0,
                gap=0,
                summary=f"已达标：未发现相关记录（要求 0 {criterion['unit']}）。",
                evidence=evidence,
            )
        return _finalize(
            entry,
            status="gap",
            value=value,
            gap=value,
            summary=f"有缺口：发现 {value} 条相关记录，要求为 0 {criterion['unit']}。",
            evidence=evidence,
        )
    if value >= target:
        return _finalize(
            entry,
            status="met",
            value=value,
            gap=0,
            summary=f"已达标：当前 {_fmt_num(value)} {criterion['unit']}，要求 {_fmt_num(target)} {criterion['unit']}。",
            evidence=evidence,
        )
    if value > 0:
        return _finalize(
            entry,
            status="in_progress",
            value=value,
            gap=_round2(target - value),
            summary=(
                f"进行中：当前 {_fmt_num(value)} {criterion['unit']}，要求 {_fmt_num(target)} {criterion['unit']}，"
                f"尚差 {_fmt_num(target - value)} {criterion['unit']}。"
            ),
            evidence=evidence,
        )
    return _finalize(
        entry,
        status="gap",
        value=0,
        gap=target,
        summary=f"有缺口：当前 0 {criterion['unit']}，要求 {_fmt_num(target)} {criterion['unit']}。",
        evidence=evidence,
    )


def _evaluate_sum(
    criterion: Mapping[str, Any],
    entry: dict[str, Any],
    filtered: list[Material],
    *,
    as_of: date,
) -> dict[str, Any]:
    target = float(criterion["target"])
    unit = criterion["unit"]
    value_fields = list(criterion["value_fields"] or ["score_or_amount"])
    kept, duplicates = _dedupe(filtered, criterion["dedupe_by"])
    evidence: list[dict[str, Any]] = []
    values: list[float] = []
    missing_ids: list[int] = []
    items: list[dict[str, Any]] = []
    dup_ids = {dup.id for dup, _ in duplicates}
    for material in filtered:
        if material.id in dup_ids and material not in kept:
            evidence.append(
                _evidence(material, role="duplicate", value=None, value_text="", note="同一去重键，仅计 1 次")
            )
            continue
        chosen_field: str | None = None
        numeric: float | None = None
        for field in value_fields:
            candidate = _numeric_value(_get_path(material, field))
            if candidate is not None:
                chosen_field = field
                numeric = candidate
                break
        if numeric is None:
            missing_ids.append(material.id)
            evidence.append(
                _evidence(
                    material,
                    role="missing_value",
                    value=None,
                    value_text="",
                    note=f"未找到可用的数值字段（{', '.join(value_fields)}），未计入合计",
                )
            )
            items.append({"material_id": material.id, "field": None, "value": None})
            continue
        values.append(numeric)
        evidence.append(
            _evidence(
                material,
                role="counted",
                value=numeric,
                value_text=f"{_fmt_num(numeric)} {unit}".strip(),
                note=f"取值字段：{chosen_field}",
                extra={"value_field": chosen_field},
            )
        )
        items.append({"material_id": material.id, "field": chosen_field, "value": numeric})

    total = _round2(sum(values)) if values else 0.0
    entry.update(
        matched_count=len(filtered),
        deduped_count=len(kept),
        counted_count=len(values),
        detail={
            "value_fields": value_fields,
            "dedupe_by": criterion["dedupe_by"],
            "missing_value_ids": missing_ids,
            "items": items,
            "known_total": total if values else None,
        },
    )
    if not kept:
        if target == 0:
            return _finalize(
                entry, status="met", value=0.0, gap=0,
                summary=f"已达标：当前 0 {unit}，要求 0 {unit}。", evidence=evidence,
            )
        return _finalize(
            entry,
            status="gap",
            value=0.0,
            gap=target,
            summary=f"有缺口：当前 0 {unit}，要求 {_fmt_num(target)} {unit}。",
            evidence=evidence,
        )
    if target == 0:
        if not missing_ids and total == 0:
            return _finalize(entry, status="met", value=0.0, gap=0, summary=f"已达标：当前 0 {unit}。", evidence=evidence)
        if missing_ids:
            entry["warnings"].append(f"有 {len(missing_ids)} 份材料缺少可用的数值字段，无法确认合计。")
            return _finalize(
                entry, status="unknown", value=total if values else None, gap=target,
                summary=f"待补充：{len(missing_ids)} 份匹配材料缺少数值，无法确认是否为 0 {unit}。",
                evidence=evidence,
            )
        return _finalize(entry, status="gap", value=total, gap=total, summary=f"有缺口：当前 {_fmt_num(total)} {unit}，要求 0 {unit}。", evidence=evidence)

    if total + 1e-9 >= target:
        return _finalize(
            entry,
            status="met",
            value=total,
            gap=0,
            summary=f"已达标：当前 {_fmt_num(total)} {unit}，要求 {_fmt_num(target)} {unit}。",
            evidence=evidence,
        )
    if missing_ids:
        warning = f"有 {len(missing_ids)} 份匹配材料缺少可用的数值字段，合计可能不完整。"
        entry["warnings"].append(warning)
        return _finalize(
            entry,
            status="unknown",
            value=total if values else None,
            gap=_round2(target - total) if values else target,
            summary=(
                f"待补充：已填写数值的 {len(values)} 份材料合计 {_fmt_num(total)} {unit}，要求 {_fmt_num(target)} {unit}；"
                f"另有 {len(missing_ids)} 份材料缺少数值，无法确认是否达标。"
            ),
            note=warning,
            evidence=evidence,
        )
    if total > 0:
        return _finalize(
            entry,
            status="in_progress",
            value=total,
            gap=_round2(target - total),
            summary=(
                f"进行中：当前 {_fmt_num(total)} {unit}，要求 {_fmt_num(target)} {unit}，尚差 {_fmt_num(target - total)} {unit}。"
            ),
            evidence=evidence,
        )
    return _finalize(
        entry,
        status="gap",
        value=total,
        gap=target,
        summary=f"有缺口：当前 0 {unit}，要求 {_fmt_num(target)} {unit}。",
        evidence=evidence,
    )


def _merge_intervals(intervals: list[tuple[date, date]]) -> list[tuple[date, date]]:
    """合并重叠或首尾相接的区间（含首尾计天，因此 end+1 天 = 下一段 start 视为连续）。"""
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda pair: (pair[0], pair[1]))
    merged: list[list[date]] = [[ordered[0][0], ordered[0][1]]]
    for start, end in ordered[1:]:
        if start <= merged[-1][1] + timedelta(days=1):
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([start, end])
    return [(pair[0], pair[1]) for pair in merged]


def _evaluate_duration(
    criterion: Mapping[str, Any],
    entry: dict[str, Any],
    filtered: list[Material],
    *,
    as_of: date,
    scope: Mapping[str, Any],
) -> dict[str, Any]:
    target = float(criterion["target"])
    unit = criterion["unit"]
    kept, duplicates = _dedupe(filtered, criterion["dedupe_by"])
    dup_ids = {dup.id for dup, _ in duplicates}
    scope_since = parse_date(scope.get("since"))
    scope_until = parse_date(scope.get("until")) or as_of

    evidence: list[dict[str, Any]] = []
    intervals: list[tuple[date, date]] = []
    items: list[dict[str, Any]] = []
    missing_ids: list[int] = []
    invalid_ids: list[int] = []
    ongoing_ids: list[int] = []
    clipped_ids: list[int] = []

    for material in filtered:
        if material.id in dup_ids and material not in kept:
            evidence.append(
                _evidence(material, role="duplicate", value=None, value_text="", note="同一去重键，仅计 1 次")
            )
            items.append({"material_id": material.id, "start": None, "end": None, "days": 0, "years": None})
            continue
        raw_start = parse_date(material.start_date)
        raw_end = parse_date(material.end_date)
        if raw_start is None and raw_end is None:
            missing_ids.append(material.id)
            evidence.append(
                _evidence(
                    material,
                    role="missing_period",
                    value=None,
                    value_text="",
                    note="缺少起止日期（start_date / end_date），无法计算时长",
                )
            )
            items.append({"material_id": material.id, "start": None, "end": None, "days": 0, "years": None})
            continue
        if raw_start is None:
            # 只有结束日期、没有开始日期：无法确定时长，按缺失处理。
            missing_ids.append(material.id)
            evidence.append(
                _evidence(
                    material,
                    role="missing_period",
                    value=None,
                    value_text="",
                    note="只有结束日期、缺少开始日期，无法计算时长",
                )
            )
            items.append({"material_id": material.id, "start": None, "end": raw_end.isoformat() if raw_end else None, "days": 0, "years": None})
            continue
        start = raw_start
        end = raw_end
        ongoing = False
        if end is None:
            # 仅有开始日期：视为“至今/持续中”，计算到统计截止日。
            end = scope_until
            ongoing = True
        if end < start:
            invalid_ids.append(material.id)
            evidence.append(
                _evidence(
                    material,
                    role="invalid_period",
                    value=None,
                    value_text="",
                    note=f"结束日期 {end.isoformat()} 早于开始日期 {start.isoformat()}，已忽略",
                )
            )
            items.append({"material_id": material.id, "start": start.isoformat(), "end": end.isoformat(), "days": 0, "years": None})
            continue
        # 裁剪到 scope 区间内
        clip_start = max(start, scope_since) if scope_since else start
        clip_end = min(end, scope_until) if scope_until else end
        if clip_end < clip_start:
            # 与 scope 无有效交集（理论上已被 scope 过滤排除）
            missing_ids.append(material.id)
            evidence.append(
                _evidence(
                    material, role="outside_scope", value=None, value_text="",
                    note="起止周期与统计范围无有效交集",
                )
            )
            items.append({"material_id": material.id, "start": start.isoformat(), "end": end.isoformat(), "days": 0, "years": None})
            continue
        if clip_start != start or clip_end != end:
            clipped_ids.append(material.id)
        days = _inclusive_days(clip_start, clip_end)
        # 含首尾天数 ÷ 365，向下保留两位：365 天 = 1.00 年、364 天 = 0.99 年，整年聘期不会因闰年误差漏算。
        years = _floor2(days / 365.0)
        intervals.append((clip_start, clip_end))
        if ongoing:
            ongoing_ids.append(material.id)
        evidence.append(
            _evidence(
                material,
                role="counted",
                value=years,
                value_text=f"{_fmt_num(years)} {unit}".strip(),
                note=(
                    f"{clip_start.isoformat()} 至 {clip_end.isoformat()}，共 {days} 天"
                    + ("（仅有开始日期，按持续至统计截止日估算）" if ongoing else "")
                    + ("（已按统计范围裁剪）" if material.id in clipped_ids else "")
                ),
            )
        )
        items.append(
            {
                "material_id": material.id,
                "start": clip_start.isoformat(),
                "end": clip_end.isoformat(),
                "days": days,
                "years": years,
                "ongoing": ongoing,
                "clipped": material.id in clipped_ids,
            }
        )

    merge = bool(criterion["merge_overlaps"])
    if merge:
        merged = _merge_intervals(intervals)
        total_days = sum(_inclusive_days(s, e) for s, e in merged)
        merged_text = [[s.isoformat(), e.isoformat()] for s, e in merged]
    else:
        merged = []
        total_days = sum(_inclusive_days(s, e) for s, e in intervals)
        merged_text = []
    total = _floor2(total_days / 365.0) if intervals else 0.0
    counted = len(intervals)

    entry.update(
        matched_count=len(filtered),
        deduped_count=len(kept),
        counted_count=counted,
        detail={
            "dedupe_by": criterion["dedupe_by"],
            "merge_overlaps": merge,
            "missing_period_ids": missing_ids,
            "invalid_period_ids": invalid_ids,
            "ongoing_ids": ongoing_ids,
            "clipped_ids": clipped_ids,
            "items": items,
            "merged_intervals": merged_text,
            "total_days": total_days,
        },
    )
    if ongoing_ids:
        entry["warnings"].append(
            f"有 {len(ongoing_ids)} 份材料只有开始日期，已按“持续至统计截止日”估算时长；如已结束请补填结束日期。"
        )
    if clipped_ids:
        entry["warnings"].append(f"有 {len(clipped_ids)} 份材料的起止周期超出统计范围，已按统计范围裁剪。")
    if invalid_ids:
        entry["warnings"].append(
            f"有 {len(invalid_ids)} 份材料的起止日期顺序有误（结束日期早于开始日期），已忽略，请核对。"
        )
    if missing_ids:
        entry["warnings"].append(f"有 {len(missing_ids)} 份匹配材料缺少完整的起止日期，时长可能不完整。")

    if not kept:
        return _finalize(
            entry,
            status="gap" if target > 0 else "met",
            value=0.0,
            gap=target,
            summary=f"有缺口：当前 0 {unit}，要求 {_fmt_num(target)} {unit}。",
            evidence=evidence,
        )
    if counted == 0:
        return _finalize(
            entry,
            status="unknown",
            value=None,
            gap=target,
            summary=f"待补充：匹配到 {len(filtered)} 份材料，但均缺少有效起止日期，无法计算累计时长。",
            note="匹配材料缺少有效起止日期",
            evidence=evidence,
        )
    if total + 1e-9 >= target:
        return _finalize(
            entry,
            status="met",
            value=total,
            gap=0,
            summary=(
                f"已达标：累计 {_fmt_num(total)} {unit}（{total_days} 天"
                + ("，重叠时段已合并" if merge else "")
                + f"），要求 {_fmt_num(target)} {unit}。"
            ),
            evidence=evidence,
        )
    if missing_ids or invalid_ids:
        unusable = len(missing_ids) + len(invalid_ids)
        parts: list[str] = []
        if missing_ids:
            parts.append(f"{len(missing_ids)} 份材料缺少完整起止日期")
        if invalid_ids:
            parts.append(f"{len(invalid_ids)} 份材料起止日期顺序有误")
        return _finalize(
            entry,
            status="unknown",
            value=total,
            gap=_round2(target - total),
            summary=(
                f"待补充：已有起止日期的材料累计 {_fmt_num(total)} {unit}，要求 {_fmt_num(target)} {unit}；"
                f"另有 {'、'.join(parts)}，无法确认是否达标。"
            ),
            note=f"有 {unusable} 份匹配材料的起止日期不可用（{'、'.join(parts)}）",
            evidence=evidence,
        )
    return _finalize(
        entry,
        status="in_progress" if total > 0 else "gap",
        value=total,
        gap=_round2(target - total),
        summary=(
            f"进行中：累计 {_fmt_num(total)} {unit}，要求 {_fmt_num(target)} {unit}，"
            f"尚差 {_fmt_num(target - total)} {unit}。"
            if total > 0
            else f"有缺口：当前 0 {unit}，要求 {_fmt_num(target)} {unit}。"
        ),
        evidence=evidence,
    )


def _extract_year(material: Material, fields: Sequence[str], pick: str) -> int | None:
    for field in fields:
        value = _get_path(material, field)
        if value is None or isinstance(value, bool):
            continue
        years = [int(y) for y in _YEAR_RE.findall(str(value))]
        if years:
            return years[-1] if pick == "last" else years[0]
    return None


def _evaluate_distinct_years(
    criterion: Mapping[str, Any],
    entry: dict[str, Any],
    filtered: list[Material],
    *,
    as_of: date,
) -> dict[str, Any]:
    target = criterion["target"]
    unit = criterion["unit"]
    year_fields = list(criterion["year_fields"])
    pick = criterion["year_pick"]
    kept, _ = _dedupe(filtered, criterion["dedupe_by"])
    evidence: list[dict[str, Any]] = []
    years_by_material: list[tuple[Material, int | None]] = []
    missing_year_ids: list[int] = []
    for material in kept:
        year = _extract_year(material, year_fields, pick)
        years_by_material.append((material, year))
        if year is None:
            missing_year_ids.append(material.id)
            evidence.append(
                _evidence(
                    material,
                    role="missing_year",
                    value=None,
                    value_text="",
                    note=f"无法从 {', '.join(year_fields)} 中解析出年份",
                )
            )
        else:
            evidence.append(
                _evidence(
                    material,
                    role="counted",
                    value=year,
                    value_text=f"{year} 年",
                    note=f"取自字段：{_year_field_used(material, year_fields, pick)}",
                )
            )
    years = sorted({year for _, year in years_by_material if year is not None})
    value = len(years)
    entry.update(
        matched_count=len(filtered),
        deduped_count=len(kept),
        counted_count=sum(1 for _, year in years_by_material if year is not None),
        detail={
            "years": years,
            "year_fields": year_fields,
            "year_pick": pick,
            "missing_year_ids": missing_year_ids,
            "items": [{"material_id": m.id, "year": y} for m, y in years_by_material],
        },
    )
    years_text = "、".join(str(y) for y in years) if years else "无"
    if not kept:
        return _finalize(
            entry,
            status="gap",
            value=0,
            gap=target,
            summary=f"有缺口：当前覆盖 0 个年度，要求 {_fmt_num(target)} {unit}。",
            evidence=evidence,
        )
    if not years:
        return _finalize(
            entry,
            status="unknown",
            value=None,
            gap=target,
            summary=f"待补充：匹配到 {len(kept)} 份材料，但均无法解析出年度，无法统计覆盖年度数。",
            note="匹配材料均未包含可解析的年度信息",
            evidence=evidence,
        )
    if value >= target:
        return _finalize(
            entry,
            status="met",
            value=value,
            gap=0,
            summary=f"已达标：已覆盖 {value} 个年度（{years_text}），要求 {_fmt_num(target)} {unit}。",
            evidence=evidence,
        )
    if missing_year_ids:
        entry["warnings"].append(f"有 {len(missing_year_ids)} 份匹配材料无法解析出年度，年度数可能不完整。")
        return _finalize(
            entry,
            status="unknown",
            value=value,
            gap=_round2(target - value),
            summary=(
                f"待补充：已识别 {value} 个年度（{years_text}），要求 {_fmt_num(target)} {unit}；"
                f"另有 {len(missing_year_ids)} 份材料无法解析年度，无法确认是否达标。"
            ),
            note=f"有 {len(missing_year_ids)} 份匹配材料无法解析年度",
            evidence=evidence,
        )
    return _finalize(
        entry,
        status="in_progress" if value > 0 else "gap",
        value=value,
        gap=_round2(target - value),
        summary=(
            f"进行中：已覆盖 {value} 个年度（{years_text}），要求 {_fmt_num(target)} {unit}，"
            f"尚差 {_fmt_num(target - value)} {unit}。"
        ),
        evidence=evidence,
    )


def _year_field_used(material: Material, fields: Sequence[str], pick: str) -> str:
    for field in fields:
        value = _get_path(material, field)
        if value is not None and _YEAR_RE.search(str(value)):
            return field
    return fields[0] if fields else ""


# --------------------------------------------------------------------------- #
# 23 项评聘表栏目对照
# --------------------------------------------------------------------------- #


def _form_23_material_entry(material: Material) -> dict[str, Any]:
    return {
        "material_id": material.id,
        "title": material.title,
        "category": material.category,
        "category_name": _category_name(material.category),
        "effective_date": material.effective_date,
        "period": _period_text(material.period_start, material.period_end),
    }


def build_form_23_matrix(materials: Iterable[Material]) -> list[dict[str, Any]]:
    """按《专业技术职务评聘表》23 项栏目，把材料归集为对照矩阵（始终返回 23 行）。

    每个栏目对应一个或多个 12 类底库类别（见 ``FORM_ITEM_CATEGORIES``）；
    一份材料可能同时出现在多个栏目（例如 01 类同时对应 1、2、14 项）。
    返回行结构::

        {"index": 1, "title": "教育经历", "category_codes": ["01"],
         "category_names": ["01 基础资历与证书"], "count": 1, "covered": True,
         "status": "covered", "status_label": "已归档 1 份",
         "materials": [{"material_id": 3, "title": "...", "category": "01",
                        "category_name": "...", "effective_date": "...", "period": "..."}]}
    """
    material_list = [m for m in (materials or []) if hasattr(m, "category")]
    rows: list[dict[str, Any]] = []
    for index in range(1, 24):
        title = FORM_ITEM_TITLES[index]
        codes = list(FORM_ITEM_CATEGORIES.get(index, ()))
        code_set = set(codes)
        items = [m for m in material_list if str(m.category) in code_set]
        items.sort(key=lambda m: (m.effective_date or "", m.id), reverse=True)
        count = len(items)
        rows.append(
            {
                "index": index,
                "title": title,
                "category_codes": codes,
                "category_names": [_category_name(c) for c in codes],
                "count": count,
                "covered": count > 0,
                "status": "covered" if count > 0 else "missing",
                "status_label": f"已归档 {count} 份" if count > 0 else "暂无归档材料",
                "materials": [_form_23_material_entry(m) for m in items],
            }
        )
    return rows


# --------------------------------------------------------------------------- #
# 主入口：达标体检报告
# --------------------------------------------------------------------------- #


def _format_evidence_for_summary(entry: Mapping[str, Any]) -> None:
    """预留：摘要文本已由各类型求值函数生成，无需额外处理。"""
    return None


def evaluate_title_report(
    lib: Library | None,
    rule_path: str | Path | Mapping[str, Any],
    materials: Any = None,
    profile: Any = None,
    as_of: str | date | None = None,
) -> dict[str, Any]:
    """对职称申报材料执行规则体检，返回规则摘要、每条条件状态与证据、23 项对照矩阵。

    参数
    ----
    lib: 材料库句柄（用于解析规则名/默认材料/默认画像，可为 None，但材料与画像需显式传入）。
    rule_path: 规则文件路径或规则名（如 ``lecturer_criteria.yaml``）；也接受已校验的规则 dict。
    materials: ``None``（取职称评聘场景材料）/ 材料 ID 列表 / Material 列表；输入顺序保留、按 ID 去重。
    profile: Profile 对象或 dict；``None`` 时取材料库当前激活画像。
    as_of: 统计截止日 ``YYYY-MM-DD``；缺省用规则中的 as_of，否则取今天。

    返回结构见 ``RULES_SCHEMA.md`` 的「体检报告结构」一节。状态仅表示“现有归档材料相对于
    本规则（可能是示例模板）的达标情况”，不构成真实评审结论。
    """
    if isinstance(rule_path, Mapping):
        rule = validate_rule(rule_path)
        rule_file_path = ""
    else:
        rule_file = resolve_rule_path(lib, rule_path)
        rule = _read_rule_file(rule_file)
        rule_file_path = str(rule_file)

    profile_dict = _profile_dict(lib, profile)

    # 统计截止日：显式参数 > 规则 as_of > 今天
    if as_of is None or as_of == "":
        as_of_raw: Any = rule.get("as_of") or today_iso()
    else:
        as_of_raw = as_of
    as_of_date = parse_date(as_of_raw)
    if as_of_date is None:
        raise ValidationError("as_of 日期格式应为 YYYY-MM-DD")

    resolved_materials = resolve_materials(lib, materials, default_title=True)

    report_warnings: list[str] = []
    if not profile_dict["name"]:
        report_warnings.append("目标画像尚未填写姓名，请先在「画像与规则」中完善。")
    if not profile_dict["appointment_date"] and any(
        (criterion["scope"].get("since") == "appointment" and criterion["type"] != "tenure")
        or criterion["type"] == "tenure"
        for criterion in rule["criteria"]
    ):
        report_warnings.append(
            "目标画像未填写“现职称聘任日期”，依赖“任现职以来”范围的条件及任现职年限将无法判定（待补充），请在「画像与规则」中完善。"
        )
    if rule["is_example"]:
        report_warnings.append("当前使用示例规则模板（非官方政策），体检结果仅用于功能演示，不得作为真实申报依据。")

    group_map: dict[str, str] = {g["id"]: g["title"] for g in rule["groups"]}
    criteria_out: list[dict[str, Any]] = []
    for criterion in rule["criteria"]:
        entry = _make_common_entry(criterion, None)
        entry["group_title"] = group_map.get(criterion["group"], "其他")
        scope_info, scope_error = _resolve_scope(criterion["scope"], profile_dict, as_of_date)
        if scope_info is None:
            entry["scope"] = {
                "resolved": False,
                "since": None,
                "until": None,
                "categories": list(criterion["scope"].get("categories") or []),
                "scenarios": list(criterion["scope"].get("scenarios") or []),
                "reason": scope_error,
            }
            _unknown_entry(entry, f"{scope_error}，无法判定本项条件")
            criteria_out.append(entry)
            continue
        entry["scope"] = scope_info
        ctype = criterion["type"]
        try:
            if ctype == "tenure":
                entry = _evaluate_tenure(criterion, entry, profile_dict, as_of_date)
            else:
                since = scope_info.get("since")
                until = scope_info.get("until")
                in_scope = [m for m in resolved_materials if _material_in_scope(m, scope_info)]
                filtered = [m for m in in_scope if _matches_filters(m, criterion["filters"])]
                entry["scope"]["candidate_count"] = len(in_scope)
                entry["scope"]["matched_count"] = len(filtered)
                if ctype == "count":
                    entry = _evaluate_count(criterion, entry, filtered, as_of=as_of_date)
                elif ctype == "sum":
                    entry = _evaluate_sum(criterion, entry, filtered, as_of=as_of_date)
                elif ctype == "duration":
                    entry = _evaluate_duration(
                        criterion, entry, filtered, as_of=as_of_date, scope=scope_info
                    )
                elif ctype == "distinct_years":
                    entry = _evaluate_distinct_years(criterion, entry, filtered, as_of=as_of_date)
                else:  # pragma: no cover - 校验已拦截
                    entry = _unknown_entry(entry, f"不支持的规则类型：{ctype}")
        except (ValueError, TypeError, ArithmeticError) as exc:  # 单条条件异常不拖垮整份报告
            entry = _unknown_entry(entry, f"条件求值失败：{exc}")
        criteria_out.append(entry)

    # ---- 汇总 ----
    def _count(items: Sequence[Mapping[str, Any]], status: str) -> int:
        return sum(1 for item in items if item["status"] == status)

    hard = [c for c in criteria_out if c["severity"] == "hard"]
    soft = [c for c in criteria_out if c["severity"] == "soft"]
    base = hard if hard else criteria_out
    if any(c["status"] == "gap" for c in base):
        overall = "gap"
    elif any(c["status"] == "unknown" for c in base):
        overall = "unknown"
    elif any(c["status"] == "in_progress" for c in base):
        overall = "in_progress"
    else:
        overall = "met"

    if hard:
        overall_labels = {
            "met": "硬性条件已全部达标",
            "in_progress": "硬性条件尚有项目进行中",
            "gap": "存在硬性条件缺口",
            "unknown": "部分硬性条件信息不足，待补充核实",
        }
    else:
        overall_labels = {
            "met": "全部条件已达标",
            "in_progress": "尚有条件进行中",
            "gap": "存在条件缺口",
            "unknown": "部分条件信息不足，待补充核实",
        }

    total = len(criteria_out)
    met_count = _count(criteria_out, "met")
    summary: dict[str, Any] = {
        "total": total,
        "met": met_count,
        "in_progress": _count(criteria_out, "in_progress"),
        "gap": _count(criteria_out, "gap"),
        "unknown": _count(criteria_out, "unknown"),
        "hard_total": len(hard),
        "hard_met": _count(hard, "met"),
        "hard_in_progress": _count(hard, "in_progress"),
        "hard_gap": _count(hard, "gap"),
        "hard_unknown": _count(hard, "unknown"),
        "soft_total": len(soft),
        "soft_met": _count(soft, "met"),
        "soft_in_progress": _count(soft, "in_progress"),
        "soft_gap": _count(soft, "gap"),
        "soft_unknown": _count(soft, "unknown"),
        "all_hard_met": (len(hard) == 0) or (_count(hard, "met") == len(hard)),
        "overall": overall,
        "overall_label": overall_labels[overall],
        "completion_rate": round(met_count / total, 3) if total else 0.0,
        "hard_completion_rate": round(_count(hard, "met") / len(hard), 3) if hard else 0.0,
        "blocking_ids": [c["id"] for c in hard if c["status"] != "met"],
        "gap_ids": [c["id"] for c in criteria_out if c["status"] == "gap"],
        "unknown_ids": [c["id"] for c in criteria_out if c["status"] == "unknown"],
    }
    summary["status_counts"] = {s: summary[s] for s in STATUSES}

    # 分组（声明顺序，仅保留实际有条件的组）
    used_group_ids: list[str] = []
    for criterion in rule["criteria"]:
        gid = criterion["group"]
        if gid not in used_group_ids:
            used_group_ids.append(gid)
    all_groups = {g["id"]: g for g in rule["groups"]}
    groups_out = [
        {
            "id": gid,
            "title": all_groups.get(gid, {}).get("title", gid or "其他"),
            "description": all_groups.get(gid, {}).get("description", ""),
            "criteria_ids": [c["id"] for c in criteria_out if c["group"] == gid],
            "met": _count([c for c in criteria_out if c["group"] == gid], "met"),
            "total": sum(1 for c in criteria_out if c["group"] == gid),
        }
        for gid in used_group_ids
    ]

    form_23 = build_form_23_matrix(resolved_materials)
    covered = sum(1 for row in form_23 if row["covered"])

    rule_info = {
        "id": rule["id"],
        "name": rule["name"],
        "version": rule["version"],
        "updated_at": rule["updated_at"],
        "target_title": rule["target_title"],
        "current_title": rule["current_title"],
        "is_example": rule["is_example"],
        "description": rule["description"],
        "disclaimer": rule["disclaimer"],
        "source_note": rule["source_note"],
        "schema_version": rule["schema_version"],
        "path": rule_file_path,
    }

    return {
        "rule": rule_info,
        "profile": profile_dict,
        "as_of": as_of_date.isoformat(),
        "generated_at": now_iso(),
        "material_count": len(resolved_materials),
        "summary": summary,
        "groups": groups_out,
        "criteria": criteria_out,
        "form_23": form_23,
        "form_23_coverage": {
            "covered": covered,
            "total": 23,
            "missing_indexes": [row["index"] for row in form_23 if not row["covered"]],
        },
        "warnings": report_warnings,
    }


__all__ = [
    "RULE_SCHEMA_VERSION",
    "RULE_TYPES",
    "RULE_TYPE_LABELS",
    "STATUSES",
    "STATUS_LABELS",
    "SEVERITY_LABELS",
    "validate_rule",
    "load_rule",
    "save_rule",
    "resolve_rule_path",
    "list_rule_files",
    "rule_summaries",
    "resolve_materials",
    "years_between",
    "build_form_23_matrix",
    "evaluate_title_report",
]
