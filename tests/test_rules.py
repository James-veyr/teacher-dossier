"""规则引擎 tests：默认示例规则、YAML 校验/保存、五类条件求值、filters/scope、23 项对照。"""

from __future__ import annotations

import copy
import hashlib

import pytest
import yaml

from app.bootstrap import ensure_library
from app.config import DEFAULT_RULES_DIR, Library
from app.constants import CATEGORIES, CATEGORY_BY_CODE, FORM_ITEM_CATEGORIES, FORM_ITEM_TITLES
from app.db import session
from app.errors import RuleError, ValidationError
from app.models import Material
from app.services import rules
from app.services.materials import get_material
from app.services.profiles import get_active_profile, save_profile
from app.utils import json_dumps, now_iso

DEFAULT_FILES = ("lecturer_criteria.yaml", "associate_professor_criteria.yaml")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


@pytest.fixture()
def lib(tmp_path):
    return ensure_library(Library(root=tmp_path / "lib", config_dir=tmp_path / "config"))


def make_profile(lib, **overrides):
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


def make_material(
    mid: int,
    category: str,
    title: str,
    effective_date: str = "2024-06-01",
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    fields: dict | None = None,
    project_group: str = "",
    score: float | None = None,
    amount_unit: str = "",
    tags: list[str] | None = None,
    scenarios: tuple[str, ...] = ("年度业绩", "职称评聘"),
    notes: str = "",
) -> Material:
    return Material(
        id=mid,
        file_md5=f"md5-{mid}",
        original_name=f"{title}.pdf",
        title=title,
        standard_name=f"{effective_date}_{title}.pdf",
        stored_path=f"{CATEGORY_BY_CODE[category].dirname}/{effective_date}_{title}.pdf",
        category=category,
        effective_date=effective_date,
        start_date=start_date,
        end_date=end_date,
        project_group=project_group,
        scenarios=list(scenarios),
        claimed_records=[],
        score_or_amount=score,
        amount_unit=amount_unit,
        fields=dict(fields or {}),
        subject_name="张老师",
        ownership="own",
        ownership_evidence="",
        confidence=0.9,
        source="test",
        source_path="",
        notes=notes,
        tags=list(tags or []),
        file_size=123,
        created_at="",
        updated_at="",
    )


def make_rule(criteria: list[dict], **extra) -> dict:
    data = {"schema_version": 1, "id": "test_rule", "name": "测试规则", "criteria": criteria}
    data.update(extra)
    return rules.validate_rule(data)


def base_payload() -> dict:
    return {
        "schema_version": 1,
        "id": "test_rule",
        "name": "测试规则",
        "criteria": [
            {
                "id": "papers",
                "title": "论文",
                "type": "count",
                "target": 1,
                "unit": "篇",
                "filters": {"categories": ["06"]},
            }
        ],
    }


def insert_material(lib, *, category: str, title: str, effective_date: str, scenarios=("职称评聘",), fields=None, score=None, unit="", project_group="", claimed=()):
    """直接写一份真实文件并插入 materials 表（只用于验证 lib 选择器/默认画像等集成路径）。"""
    now = now_iso()
    content = f"%PDF-1.4 rules-test {title} {effective_date}".encode("utf-8")
    file_md5 = hashlib.md5(content).hexdigest()
    cat_dir = lib.category_dir(category)
    cat_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{effective_date}_{title}.pdf"
    path = cat_dir / fname
    path.write_bytes(content)
    with session(lib) as con:
        cur = con.execute(
            "INSERT INTO materials(file_md5, original_name, title, standard_name, stored_path, category, "
            "effective_date, start_date, end_date, project_group, scenarios, claimed_records, score_or_amount, "
            "amount_unit, fields, subject_name, ownership, ownership_evidence, confidence, source, source_path, "
            "notes, tags, file_size, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, '张老师', 'own', '', 0.9, 'test', '', '', '[]', ?, ?, ?)",
            (
                file_md5,
                fname,
                title,
                fname,
                path.relative_to(lib.root).as_posix(),
                category,
                effective_date,
                project_group,
                json_dumps(list(scenarios)),
                json_dumps(list(claimed)),
                score,
                unit,
                json_dumps(fields or {}),
                len(content),
                now,
                now,
            ),
        )
        material_id = int(cur.lastrowid)
    material = get_material(lib, material_id)
    assert material is not None
    return material


# --------------------------------------------------------------------------- #
# 1. 默认示例规则
# --------------------------------------------------------------------------- #


def test_default_rules_are_examples_and_cover_all_types_and_fields():
    summaries = rules.rule_summaries()
    valid_names = {s["filename"] for s in summaries if s["valid"]}
    assert set(DEFAULT_FILES) <= valid_names
    assert (DEFAULT_RULES_DIR / "RULES_SCHEMA.md").is_file()
    schema_text = (DEFAULT_RULES_DIR / "RULES_SCHEMA.md").read_text(encoding="utf-8")
    assert "非官方" in schema_text
    for type_name in rules.RULE_TYPES:
        assert type_name in schema_text

    for filename in DEFAULT_FILES:
        rule = rules.load_rule(filename)
        assert rule["is_example"] is True
        assert "非官方" in rule["disclaimer"]
        assert rule["source_note"]
        assert rule["target_title"] and rule["current_title"]
        assert rule["scope"] == {"since": "appointment", "until": "as_of", "categories": [], "scenarios": []}
        assert len(rule["criteria"]) >= 10
        ids = [c["id"] for c in rule["criteria"]]
        assert len(ids) == len(set(ids))
        assert {c["type"] for c in rule["criteria"]} == set(rules.RULE_TYPES)
        # 每条条件都带完整 scope（继承规则级），并且至少一条带 filters
        assert all(c["scope"]["since"] == "appointment" and c["scope"]["until"] == "as_of" for c in rule["criteria"])
        assert any(c["filters"] for c in rule["criteria"])
        assert any(c["severity"] == "soft" for c in rule["criteria"])
        assert any(c["severity"] == "hard" for c in rule["criteria"])
        # 示例覆盖的字段命名与 analyzer 输出一致
        dumped = yaml.safe_dump(rule["criteria"], allow_unicode=True)
        for key in ("fields.author_rank", "fields.level", "fields.position", "fields.assessment_level"):
            assert key in dumped, f"{filename} 未覆盖 {key}"
        # 未引用真实学校
        assert "示例职业技术大学" not in dumped

    assoc_dump = yaml.safe_dump(rules.load_rule("associate_professor_criteria").get("criteria"), allow_unicode=True)
    assert "fields.course_type" in assoc_dump
    lecturer_dump = yaml.safe_dump(rules.load_rule("lecturer_criteria").get("criteria"), allow_unicode=True)
    assert "fields.assessment_year" in lecturer_dump
    # 默认规则摘要字段齐全
    summary = next(s for s in summaries if s["filename"] == "lecturer_criteria.yaml")
    for key in ("id", "name", "version", "target_title", "is_example", "disclaimer", "criteria_count", "path", "valid"):
        assert key in summary
    assert summary["valid"] is True and summary["is_example"] is True
    assert summary["criteria_count"] == len(rules.load_rule("lecturer_criteria.yaml")["criteria"])


def test_validate_rule_fills_defaults_and_does_not_mutate_input():
    data = base_payload()
    snapshot = copy.deepcopy(data)
    rule = rules.validate_rule(data)
    assert data == snapshot  # 不修改入参
    assert rule["schema_version"] == 1
    assert rule["scope"] == {"since": "appointment", "until": "as_of", "categories": [], "scenarios": []}
    assert rule["groups"] == []
    c = rule["criteria"][0]
    assert c["severity"] == "hard"
    assert c["dedupe_by"] == "project_group"
    assert c["value_fields"] == []
    assert c["year_fields"] == []
    assert c["year_pick"] == "first"
    assert c["merge_overlaps"] is True
    assert c["as_of"] is None
    assert c["scope"] == rule["scope"]
    assert c["filters"] == {"categories": ["06"]}
    assert c["target"] == 1 and isinstance(c["target"], int)

    # sum 的默认 value_fields；distinct_years 的默认 year_fields；未声明的 group 自动补入
    r2 = rules.validate_rule(
        {
            "id": "r2",
            "name": "规则二",
            "criteria": [
                {"id": "s1", "title": "学时", "type": "sum", "target": 10, "unit": "学时"},
                {"id": "y1", "title": "年度", "type": "distinct_years", "target": 2, "group": "custom_group"},
            ],
        }
    )
    assert r2["criteria"][0]["value_fields"] == ["score_or_amount"]
    assert r2["criteria"][1]["year_fields"] == ["effective_date", "start_date", "end_date"]
    assert any(g["id"] == "custom_group" for g in r2["groups"])


@pytest.mark.parametrize(
    "mutate,needle",
    [
        (lambda d: d.pop("criteria"), "criteria"),
        (lambda d: d.__setitem__("criteria", []), "criteria"),
        (lambda d: d["criteria"].append(copy.deepcopy(d["criteria"][0])), "重复"),
        (lambda d: d["criteria"][0].__setitem__("type", "magic"), "type"),
        (lambda d: d["criteria"][0].__setitem__("target", -1), "target"),
        (lambda d: d["criteria"][0].update({"type": "tenure", "target": 0, "unit": "年"}), "target"),
        (lambda d: d["criteria"][0].__setitem__("target", "2"), "target"),
        (lambda d: d["criteria"][0]["filters"].__setitem__("title_like", ["论文"]), "未知字段"),
        (lambda d: d["criteria"][0].update({"filters": {"field_matches": {"fields.author_rank": ["("]}}}), "正则"),
        (lambda d: d["criteria"][0].update({"filters": {"categories": ["99"]}}), "类别"),
        (lambda d: d["criteria"][0].__setitem__("weight", 3), "未知字段"),
        (lambda d: d.__setitem__("author", "某学校"), "未知字段"),
        (lambda d: d.__setitem__("scope", {"from": "2024-01-01"}), "scope"),
        (lambda d: d.__setitem__("scope", {"since": "yesterday"}), "scope.since"),
        (lambda d: d.__setitem__("scope", {"until": "tomorrow"}), "scope.until"),
        (lambda d: d.__setitem__("scope", {"since": "2025-01-01", "until": "2024-01-01"}), "不能晚于"),
        (lambda d: d["criteria"][0].__setitem__("value_fields", ["score_or_amount"]), "value_fields"),
        (lambda d: d["criteria"][0].__setitem__("year_fields", ["effective_date"]), "year_fields"),
        (lambda d: d["criteria"][0].__setitem__("merge_overlaps", False), "merge_overlaps"),
        (lambda d: d["criteria"][0].update({"type": "tenure", "target": 2, "dedupe_by": "project_group"}), "dedupe_by"),
        (lambda d: d["criteria"][0].update({"type": "tenure", "target": 2, "filters": {"fields.author_rank": "x"}}), "filters"),
        (lambda d: d["criteria"][0]["filters"].update({"field_equals": {"author_rank": "第一作者"}}), "字段路径"),
        (lambda d: d["criteria"][0].update({"filters": {"field_equals": {"fields.author_rank": {"x": 1}}}}), "取值不能是映射"),
        (lambda d: d.update({"is_example": True}), "disclaimer"),
        (
            lambda d: d.update({"is_example": True, "disclaimer": "仅供参考", "source_note": "测试"}),
            "示例",
        ),
        (
            lambda d: d.update({"is_example": True, "disclaimer": "非官方示例模板", "source_note": ""}),
            "source_note",
        ),
        (lambda d: d["criteria"][0].__setitem__("severity", "medium"), "severity"),
        (lambda d: d["criteria"][0].__setitem__("unit", ""), "unit"),
        (lambda d: d.__setitem__("schema_version", 2), "schema_version"),
    ],
)
def test_validate_rule_rejects_invalid_configuration(mutate, needle):
    data = base_payload()
    mutate(data)
    with pytest.raises(RuleError) as excinfo:
        rules.validate_rule(data)
    assert needle in str(excinfo.value), str(excinfo.value)


def test_validate_rule_accepts_valid_complex_filters_and_condition_scope():
    data = base_payload()
    data["criteria"][0].update(
        {
            "filters": {
                "categories": ["06"],
                "title_none": ["教材"],
                "any_of": [
                    {"field_contains": {"fields.author_rank": ["第一作者", "独著"]}},
                    {"field_matches": {"fields.author_order": [r"^\s*1\s*(/\s*\d+\s*)?$"]}},
                ],
                "all_of": [{"field_present": ["fields.level"]}, {"field_absent": ["fields.notes"]}],
                "tags_any": ["重点"],
                "score_min": 0,
                "score_max": 100,
                "exclude_ids": [1, 2],
            },
            "scope": {"since": "2024-01-01", "scenarios": ["职称评聘"], "categories": ["06"]},
        }
    )
    rule = rules.validate_rule(data)
    c = rule["criteria"][0]
    assert c["scope"]["since"] == "2024-01-01"
    assert c["scope"]["until"] == "as_of"  # 继承规则级
    assert c["scope"]["scenarios"] == ["职称评聘"]
    assert c["filters"]["any_of"][1]["field_matches"]["fields.author_order"] == [r"^\s*1\s*(/\s*\d+\s*)?$"]


# --------------------------------------------------------------------------- #
# 2. 保存 / 加载 / 发现
# --------------------------------------------------------------------------- #


def test_save_load_roundtrip_and_discovery(tmp_path, lib):
    lecturer = rules.load_rule("lecturer_criteria")
    assert rules.load_rule("lecturer_criteria.yaml") == lecturer
    assert rules.resolve_rule_path(lib, "lecturer_criteria").is_file()

    # 自定义规则保存 → 重新加载应完全一致
    custom = copy.deepcopy(lecturer)
    custom.update(
        {
            "id": "my_school_lecturer",
            "name": "我的校内讲师条件",
            "is_example": False,
            "disclaimer": "",
            "source_note": "",
        }
    )
    custom["scope"]["since"] = "2024-01-01"
    saved = rules.save_rule(tmp_path / "rules_out" / "my_school_lecturer.yaml", custom)
    assert saved.is_file() and saved.parent == tmp_path / "rules_out"
    header = saved.read_text(encoding="utf-8").splitlines()[0]
    assert "非官方" not in header
    loaded = rules.load_rule(saved)
    assert loaded == rules.validate_rule(custom)
    assert loaded["scope"]["since"] == "2024-01-01"
    # YAML 本身可被 safe_load
    assert yaml.safe_load(saved.read_text(encoding="utf-8"))["id"] == "my_school_lecturer"

    # 示例规则保存 → 头部带非官方提示
    lib_rule_path = rules.save_rule(lib.rules_dir / "lecturer_copy.yaml", lecturer)
    assert "非官方" in lib_rule_path.read_text(encoding="utf-8").splitlines()[0]
    assert rules.load_rule("lecturer_copy", lib=lib) == lecturer
    assert any(p.name == "lecturer_copy.yaml" for p in rules.list_rule_files(lib))
    copy_summary = next(s for s in rules.rule_summaries(lib) if s["filename"] == "lecturer_copy.yaml")
    assert copy_summary["id"] == "lecturer_criteria" and copy_summary["valid"] is True
    assert copy_summary["name"] == lecturer["name"]

    # 非法内容保存 → 抛错且不覆盖已有文件
    before = lib_rule_path.read_text(encoding="utf-8")
    bad = copy.deepcopy(custom)
    bad["criteria"] = []
    with pytest.raises(RuleError):
        rules.save_rule(lib_rule_path, bad)
    assert lib_rule_path.read_text(encoding="utf-8") == before

    # 损坏的 YAML 文件：rule_summaries 以 valid=False 返回 error；load_rule 抛 RuleError
    broken = lib.rules_dir / "broken.yaml"
    broken.write_text("id: [unclosed\n", encoding="utf-8")
    summary = next(s for s in rules.rule_summaries(lib) if s["filename"] == "broken.yaml")
    assert summary["valid"] is False and summary["error"]
    with pytest.raises(RuleError):
        rules.load_rule("broken.yaml", lib=lib)

    # 找不到文件 → RuleError
    with pytest.raises(RuleError) as excinfo:
        rules.load_rule("no_such_rule.yaml", lib=lib)
    assert "未找到规则文件" in str(excinfo.value)

    # 空 YAML / 非映射 → RuleError
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(RuleError):
        rules.load_rule(empty)
    listy = tmp_path / "list.yaml"
    listy.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(RuleError):
        rules.load_rule(listy)


# --------------------------------------------------------------------------- #
# 3. tenure / 状态汇总
# --------------------------------------------------------------------------- #


def test_tenure_anniversary_and_unknown_cases():
    rule = make_rule([{"id": "tenure", "title": "任现职年限", "type": "tenure", "target": 2, "unit": "年"}])
    profile = {"name": "张老师", "appointment_date": "2022-09-01"}
    rep = rules.evaluate_title_report(None, rule, [], profile, as_of="2024-09-01")
    c = rep["criteria"][0]
    assert c["status"] == "met" and c["status_label"] == "已达标"
    assert c["value"] == 2.0 and c["gap"] == 0 and c["progress"] == 1.0
    assert c["detail"]["appointment_date"] == "2022-09-01"
    assert c["detail"]["expected_date"] == "2024-09-01"
    assert "2 年" in c["summary"]
    assert rep["summary"]["overall"] == "met" and rep["summary"]["all_hard_met"] is True

    # 差一天不算满 2 年（不因四舍五入提前达标）
    rep = rules.evaluate_title_report(None, rule, [], profile, as_of="2024-08-31")
    c = rep["criteria"][0]
    assert c["status"] == "in_progress" and c["value"] == 1.99 and c["gap"] == 0.01
    assert c["detail"]["expected_date"] == "2024-09-01"
    assert rep["summary"]["overall"] == "in_progress"
    assert rep["summary"]["all_hard_met"] is False

    # 缺聘任日期 → unknown，不编造年限
    rep = rules.evaluate_title_report(None, rule, [], {"name": "张老师"}, as_of="2024-09-01")
    c = rep["criteria"][0]
    assert c["status"] == "unknown" and c["value"] is None and c["gap"] == 2
    assert c["evidence"] == [] and "聘任日期" in c["note"]
    assert rep["summary"]["unknown"] == 1 and rep["summary"]["overall"] == "unknown"

    # 聘任日期晚于截止日 → unknown
    rep = rules.evaluate_title_report(
        None, rule, [], {"name": "张老师", "appointment_date": "2025-01-01"}, as_of="2024-09-01"
    )
    assert rep["criteria"][0]["status"] == "unknown"

    # 条件级 as_of 覆盖报告 as_of；规则级 as_of 作为默认
    rule_as_of = make_rule(
        [{"id": "tenure", "title": "任现职年限", "type": "tenure", "target": 2, "unit": "年", "as_of": "2024-09-01"}]
    )
    rep = rules.evaluate_title_report(None, rule_as_of, [], profile, as_of="2024-08-01")
    assert rep["criteria"][0]["status"] == "met" and rep["as_of"] == "2024-08-01"
    rule_default_as_of = make_rule(
        [{"id": "tenure", "title": "任现职年限", "type": "tenure", "target": 2, "unit": "年"}],
        as_of="2024-09-01",
    )
    rep = rules.evaluate_title_report(None, rule_default_as_of, [], profile)
    assert rep["as_of"] == "2024-09-01" and rep["criteria"][0]["status"] == "met"

    # 非法 as_of 参数
    with pytest.raises(ValidationError):
        rules.evaluate_title_report(None, rule, [], profile, as_of="not-a-date")


def test_summary_overall_priority_and_soft_conditions_ignored():
    mats = [
        make_material(1, "06", "论文", "2024-05-01", fields={"author_rank": "第一作者"}),
        make_material(2, "08", "获奖", "2024-06-01"),
    ]
    profile = {"name": "张老师", "appointment_date": "2022-09-01"}
    base = [
        {"id": "h_papers", "title": "论文", "type": "count", "target": 1, "unit": "篇", "severity": "hard", "filters": {"categories": ["06"]}},
        {"id": "h_honors", "title": "荣誉", "type": "count", "target": 1, "unit": "项", "severity": "hard", "filters": {"categories": ["08"]}},
        {"id": "s_gap", "title": "参考缺口", "type": "count", "target": 3, "unit": "项", "severity": "soft", "filters": {"categories": ["09"]}},
        {"id": "s_met", "title": "参考达标", "type": "count", "target": 1, "unit": "篇", "severity": "soft", "filters": {"categories": ["06"]}},
    ]

    rep = rules.evaluate_title_report(None, make_rule(base), mats, profile, as_of="2026-12-22")
    s = rep["summary"]
    assert s["overall"] == "met" and s["all_hard_met"] is True
    assert s["hard_total"] == 2 and s["hard_met"] == 2
    assert s["soft_total"] == 2 and s["soft_met"] == 1 and s["soft_gap"] == 1
    assert s["total"] == 4 and s["met"] == 3 and s["gap"] == 1
    assert s["blocking_ids"] == [] and s["gap_ids"] == ["s_gap"] and s["unknown_ids"] == []
    assert s["completion_rate"] == 0.75 and s["hard_completion_rate"] == 1.0
    assert s["status_counts"] == {"met": 3, "in_progress": 0, "gap": 1, "unknown": 0}
    assert s["overall_label"] == "硬性条件已全部达标"
    for c in rep["criteria"]:
        assert c["status_label"] == rules.STATUS_LABELS[c["status"]]
        assert 0.0 <= c["progress"] <= 1.0
        assert c["gap"] >= 0

    # 有硬性 in_progress → overall in_progress
    rep = rules.evaluate_title_report(
        None,
        make_rule(base + [{"id": "h_progress", "title": "论文3", "type": "count", "target": 3, "unit": "篇", "severity": "hard", "filters": {"categories": ["06"]}}]),
        mats,
        profile,
        as_of="2026-12-22",
    )
    s = rep["summary"]
    assert s["overall"] == "in_progress" and s["in_progress"] == 1
    assert s["blocking_ids"] == ["h_progress"]
    progress = next(c for c in rep["criteria"] if c["id"] == "h_progress")
    assert progress["value"] == 1 and progress["gap"] == 2 and progress["progress"] == 0.333

    # 有硬性 unknown → overall unknown
    rep = rules.evaluate_title_report(
        None,
        # 规则级 scope since: all，让其他计数条件不依赖聘任日期；仅 tenure 因缺 appointment_date 而 unknown
        make_rule(
            base + [{"id": "h_unknown", "title": "任现职", "type": "tenure", "target": 2, "unit": "年", "severity": "hard"}],
            scope={"since": "all"},
        ),
        mats,
        {"name": "张老师"},
        as_of="2026-12-22",
    )
    s = rep["summary"]
    assert s["overall"] == "unknown" and s["unknown"] == 1
    assert "h_unknown" in s["blocking_ids"] and "h_unknown" in s["unknown_ids"]

    # gap 优先于 unknown：scope 无法解析的条件 unknown，另有 gap 条件 → overall gap
    rep = rules.evaluate_title_report(
        None,
        make_rule(
            [
                {"id": "need_appt", "title": "任现职以来论文", "type": "count", "target": 1, "unit": "篇", "filters": {"categories": ["06"]}},
                {"id": "definite_gap", "title": "项目", "type": "count", "target": 1, "unit": "项", "scope": {"since": "all"}, "filters": {"categories": ["05"]}},
            ]
        ),
        mats,
        {"name": "张老师"},
        as_of="2026-12-22",
    )
    s = rep["summary"]
    assert s["unknown"] == 1 and s["gap"] == 1
    assert s["overall"] == "gap" and s["overall_label"] == "存在硬性条件缺口"
    unknown_c = next(c for c in rep["criteria"] if c["id"] == "need_appt")
    assert unknown_c["status"] == "unknown" and "聘任日期" in unknown_c["note"] and unknown_c["evidence"] == []

    # 仅 soft 条件时，overall 回退为按全部条件判定
    rep = rules.evaluate_title_report(
        None,
        make_rule([{"id": "s_gap", "title": "参考缺口", "type": "count", "target": 1, "unit": "项", "severity": "soft", "filters": {"categories": ["09"]}}]),
        mats,
        profile,
        as_of="2026-12-22",
    )
    assert rep["summary"]["overall"] == "gap" and rep["summary"]["hard_total"] == 0


# --------------------------------------------------------------------------- #
# 4. count / filters / dedupe
# --------------------------------------------------------------------------- #


def test_count_with_filters_dedupe_and_evidence():
    mats = [
        make_material(1, "06", "深度学习论文A", "2024-03-01", fields={"author_rank": "第一作者", "level": "核心期刊"}, project_group="PG-A"),
        make_material(2, "06", "深度学习论文A检索证明", "2024-04-01", fields={"author_rank": "第一作者", "level": "核心期刊"}, project_group="PG-A"),
        make_material(3, "06", "课程思政论文B", "2024-05-01", fields={"author_order": "1/3", "level": "普通期刊"}, project_group=""),
        make_material(4, "06", "第二作者论文C", "2024-06-01", fields={"author_rank": "第二作者", "author_order": "2/3", "level": "核心期刊"}, project_group="PG-C"),
        make_material(5, "06", "《高职数学》教材", "2024-07-01", fields={"author_rank": "第一作者", "level": "规划教材"}, project_group="PG-D"),
        make_material(6, "05", "横向课题", "2024-08-01", fields={"role": "主持"}, project_group="PG-P"),
        make_material(7, "06", "旧论文", "2021-01-01", fields={"author_rank": "第一作者"}, project_group="PG-OLD"),
    ]
    first_author_filters = {
        "categories": ["06"],
        "title_none": ["教材", "专著", "著作", "编著", "译著"],
        "any_of": [
            {"field_contains": {"fields.author_rank": ["第一作者", "独著", "通讯作者"]}},
            {"field_matches": {"fields.author_order": [r"^\s*1\s*(/\s*\d+\s*)?$"]}},
        ],
    }
    rule = make_rule(
        [
            {"id": "papers", "title": "第一作者论文", "type": "count", "target": 2, "unit": "篇", "filters": first_author_filters},
            {"id": "papers3", "title": "三篇", "type": "count", "target": 3, "unit": "篇", "filters": first_author_filters},
            {"id": "host_projects", "title": "主持项目", "type": "count", "target": 1, "unit": "项", "filters": {"categories": ["05"], "any_of": [{"field_contains": {"fields.role": ["主持"]}}, {"field_contains": {"fields.role": ["负责人"]}}]}},
            {"id": "core_papers", "title": "核心论文（不限作者）", "type": "count", "target": 2, "unit": "篇", "filters": {"categories": ["06"], "title_none": ["教材"], "field_contains": {"fields.level": ["核心", "CSSCI"]}}},
            {"id": "all_papers", "title": "不限作者论文", "type": "count", "target": 2, "unit": "篇", "filters": {"categories": ["06"], "title_none": ["教材"]}},
            {"id": "first_only", "title": "仅第一作者/独著", "type": "count", "target": 2, "unit": "篇", "filters": {"categories": ["06"], "field_equals": {"fields.author_rank": ["第一作者", "独著"]}}},
            {"id": "tags", "title": "带标签论文", "type": "count", "target": 1, "unit": "篇", "filters": {"tags_any": ["重点"], "tags_all": ["论文"], "tags_none": ["草稿"]}},
        ]
    )
    profile = {"name": "张老师", "appointment_date": "2022-09-01"}
    rep = rules.evaluate_title_report(None, rule, mats, profile, as_of="2026-12-22")
    by_id = {c["id"]: c for c in rep["criteria"]}

    papers = by_id["papers"]
    assert papers["status"] == "met" and papers["value"] == 2 and papers["gap"] == 0
    assert papers["matched_count"] == 3 and papers["deduped_count"] == 2 and papers["counted_count"] == 2
    roles = {e["material_id"]: e["role"] for e in papers["evidence"]}
    assert roles == {1: "counted", 2: "duplicate", 3: "counted"}  # 5 教材、4 第二作者、7 旧论文均被过滤
    ev2 = next(e for e in papers["evidence"] if e["material_id"] == 2)
    assert "仅计 1 次" in ev2["note"] and "#1" in ev2["note"]
    assert papers["evidence_total"] == 3 and papers["evidence_truncated"] is False
    assert papers["detail"]["dedupe_by"] == "project_group"

    assert by_id["papers3"]["status"] == "in_progress" and by_id["papers3"]["value"] == 2 and by_id["papers3"]["gap"] == 1
    assert by_id["papers3"]["progress"] == 0.667
    assert by_id["host_projects"]["status"] == "met" and by_id["host_projects"]["value"] == 1
    # 核心论文：m1、m2（同组 PG-A 去重为 1）+ m4（第二作者也计入，不限作者）；m3 为普通期刊
    assert by_id["core_papers"]["status"] == "met" and by_id["core_papers"]["value"] == 2
    assert by_id["core_papers"]["matched_count"] == 3 and by_id["core_papers"]["deduped_count"] == 2
    assert by_id["all_papers"]["status"] == "met" and by_id["all_papers"]["value"] == 3
    # 仅作者排名精确为第一作者/独著：m1、m2（同组去重为 1）+ m5 教材（未排除教材）；m3 无排名、m7 旧论文不在 scope
    assert by_id["first_only"]["status"] == "met" and by_id["first_only"]["value"] == 2
    # 标签筛选：m3 带「重点」「论文」；在本次数据里未给标签 → 0 项 gap
    assert by_id["tags"]["status"] == "gap" and by_id["tags"]["value"] == 0 and by_id["tags"]["gap"] == 1

    # 零容忍 count（target=0）：无匹配 → met 并附提示；有违规 → gap，gap=违规条数
    zero_rule = make_rule(
        [
            {"id": "no_fail", "title": "无不合格记录", "type": "count", "target": 0, "unit": "次", "filters": {"categories": ["12"], "field_contains": {"fields.assessment_level": ["不合格"]}}},
        ]
    )
    rep0 = rules.evaluate_title_report(None, zero_rule, mats, profile, as_of="2026-12-22")
    c0 = rep0["criteria"][0]
    assert c0["status"] == "met" and c0["value"] == 0 and c0["gap"] == 0
    assert any("未匹配到相关记录" in w for w in c0["warnings"])
    assert rep0["summary"]["overall"] == "met"

    bad = make_material(99, "12", "2024年度考核登记表", "2025-01-01", fields={"assessment_year": "2024", "assessment_level": "不合格"})
    rep_bad = rules.evaluate_title_report(None, zero_rule, [bad], profile, as_of="2026-12-22")
    c_bad = rep_bad["criteria"][0]
    assert c_bad["status"] == "gap" and c_bad["value"] == 1 and c_bad["gap"] == 1
    assert rep_bad["summary"]["overall"] == "gap"


def test_filter_semantics_matrix():
    mats = [
        make_material(1, "06", "论文A：课程思政研究", "2024-03-01", fields={"author_rank": "第一作者", "level": "核心期刊"}, tags=["重点", "论文"], notes="课程思政", score=2.0, amount_unit="篇"),
        make_material(2, "06", "论文B", "2024-04-01", fields={"author_rank": "第二作者", "level": "普通期刊"}, tags=["论文", "草稿"], score=1.0, amount_unit="篇"),
        make_material(3, "06", "教材C", "2024-05-01", fields={"author_rank": "第一作者", "level": "规划教材"}),
        make_material(4, "08", "教学获奖D", "2024-06-01", fields={"award_level": "省部级"}, tags=["教学"], notes="教学能力比赛"),
    ]
    cases = [
        ({"categories": ["06"], "exclude_categories": ["06"]}, 0),
        ({"title_any": ["论文"]}, 2),
        ({"categories": ["06"], "title_none": ["教材"]}, 2),
        ({"text_any": ["课程思政"]}, 1),
        ({"categories": ["08"], "text_none": ["教学能力"]}, 0),
        ({"tags_any": ["重点", "教学"]}, 2),
        ({"tags_all": ["论文", "重点"]}, 1),
        ({"categories": ["06"], "tags_none": ["草稿"]}, 2),
        ({"field_equals": {"fields.level": ["核心期刊", "规划教材"]}}, 2),
        ({"field_contains": {"fields.level": ["核心"]}}, 1),
        ({"field_matches": {"fields.author_rank": ["^第.作者$"]}}, 3),
        ({"field_present": ["fields.level"]}, 3),
        ({"categories": ["08"], "field_absent": ["fields.level"]}, 1),
        ({"score_min": 1.5}, 1),
        ({"score_max": 1.0}, 1),
        ({"score_min": 1.0, "score_max": 2.0}, 2),
        ({"amount_unit_in": ["篇"]}, 2),
        ({"include_ids": [2, 4]}, 2),
        ({"exclude_ids": [1, 4]}, 2),
        ({"all_of": [{"field_equals": {"fields.level": ["核心期刊"]}}, {"tags_any": ["重点"]}]}, 1),
        ({"any_of": [{"title_any": ["教材"]}, {"field_equals": {"fields.author_rank": ["第二作者"]}}]}, 2),
    ]
    criteria = [
        {"id": f"f{idx}", "title": f"筛选{idx}", "type": "count", "target": expected, "unit": "项", "filters": filters}
        for idx, (filters, expected) in enumerate(cases, start=1)
    ]
    # target=0 的 count 是允许的零容忍检查，这里期望值 0 时会得 met；其他按 target=expected
    rep = rules.evaluate_title_report(
        None, make_rule(criteria), mats, {"name": "张老师", "appointment_date": "2022-09-01"}, as_of="2026-12-22"
    )
    for idx, (filters, expected) in enumerate(cases, start=1):
        c = next(x for x in rep["criteria"] if x["id"] == f"f{idx}")
        assert c["value"] == expected, f"filters={filters!r} expected={expected} got={c['value']} ({c['status']})"
        assert c["status"] == "met", f"filters={filters!r} got status {c['status']}"
    # 未知 filter 键在加载阶段已被拦截（见 validation 测试）；filters 原样回显
    assert rep["criteria"][0]["filters"] == cases[0][0]


# --------------------------------------------------------------------------- #
# 5. sum
# --------------------------------------------------------------------------- #


def test_sum_value_fields_missing_values_and_unit_filter():
    mats = [
        make_material(1, "02", "公需课培训", "2024-03-01", score=30, amount_unit="学时", fields={"hours": 30, "course_type": "公需课程"}),
        make_material(2, "02", "专业课培训", "2024-04-01", score=None, fields={"hours": "24 学时", "course_type": "专业课程"}),
        make_material(3, "02", "无学时证明", "2024-05-01", fields={"course_type": "专业课程"}),
        make_material(4, "03", "课时表", "2024-06-01", score=60, amount_unit="课时", fields={"total_hours": 60}),
        make_material(5, "02", "旧培训", "2021-06-01", score=100, amount_unit="学时", fields={"hours": 100}),
    ]
    rule = make_rule(
        [
            {"id": "edu", "title": "继续教育学时", "type": "sum", "target": 90, "unit": "学时", "filters": {"categories": ["02"]}, "value_fields": ["score_or_amount", "fields.hours"]},
            {"id": "edu_low", "title": "继续教育（低目标）", "type": "sum", "target": 50, "unit": "学时", "filters": {"categories": ["02"]}, "value_fields": ["score_or_amount", "fields.hours"]},
            {"id": "edu_all", "title": "继续教育（全部周期）", "type": "sum", "target": 100, "unit": "学时", "scope": {"since": "all"}, "filters": {"categories": ["02"]}, "value_fields": ["score_or_amount", "fields.hours"]},
            {"id": "edu_pro", "title": "专业课程学时", "type": "sum", "target": 20, "unit": "学时", "filters": {"categories": ["02"], "field_contains": {"fields.course_type": ["专业课程", "专业课"]}}, "value_fields": ["score_or_amount", "fields.hours"]},
            {"id": "teach", "title": "教学课时", "type": "sum", "target": 120, "unit": "课时", "filters": {"categories": ["03"]}, "value_fields": ["score_or_amount", "fields.total_hours"]},
            {"id": "only_score", "title": "仅 score_or_amount", "type": "sum", "target": 100, "unit": "学时", "filters": {"categories": ["02"]}, "value_fields": ["score_or_amount"]},
            {"id": "unit_filter", "title": "按单位筛选", "type": "sum", "target": 10, "unit": "学时", "filters": {"categories": ["02"], "amount_unit_in": ["学时"]}, "value_fields": ["score_or_amount", "fields.hours"]},
            {"id": "all_missing", "title": "全部缺数值", "type": "sum", "target": 10, "unit": "学时", "filters": {"include_ids": [3]}, "value_fields": ["score_or_amount", "fields.hours"]},
        ]
    )
    rep = rules.evaluate_title_report(None, rule, mats, {"name": "张老师", "appointment_date": "2022-09-01"}, as_of="2026-12-22")
    by_id = {c["id"]: c for c in rep["criteria"]}

    edu = by_id["edu"]
    assert edu["status"] == "unknown" and edu["value"] == 54.0 and edu["gap"] == 36.0
    assert edu["matched_count"] == 3 and edu["counted_count"] == 2
    assert edu["detail"]["missing_value_ids"] == [3]
    assert edu["detail"]["known_total"] == 54.0
    assert any("合计可能不完整" in w for w in edu["warnings"])
    assert "待补充" in edu["summary"] and "54 学时" in edu["summary"] and "90 学时" in edu["summary"]
    roles = {e["material_id"]: e["role"] for e in edu["evidence"]}
    assert roles == {1: "counted", 2: "counted", 3: "missing_value"}
    ev2 = next(e for e in edu["evidence"] if e["material_id"] == 2)
    assert ev2["value_field"] == "fields.hours" and ev2["value"] == 24.0

    assert by_id["edu_low"]["status"] == "met" and by_id["edu_low"]["value"] == 54.0 and by_id["edu_low"]["gap"] == 0
    assert by_id["edu_all"]["status"] == "met" and by_id["edu_all"]["value"] == 154.0  # 30+24+100；旧培训在 since=all 时计入
    assert by_id["edu_pro"]["status"] == "met" and by_id["edu_pro"]["value"] == 24.0
    assert by_id["edu_pro"]["counted_count"] == 1 and by_id["edu_pro"]["matched_count"] == 2
    assert by_id["teach"]["status"] == "in_progress" and by_id["teach"]["value"] == 60.0 and by_id["teach"]["gap"] == 60.0
    assert by_id["only_score"]["status"] == "unknown" and by_id["only_score"]["value"] == 30.0
    assert by_id["only_score"]["detail"]["missing_value_ids"] == [2, 3]
    assert by_id["unit_filter"]["status"] == "met" and by_id["unit_filter"]["value"] == 30.0 and by_id["unit_filter"]["counted_count"] == 1
    all_missing = by_id["all_missing"]
    assert all_missing["status"] == "unknown" and all_missing["value"] is None and all_missing["gap"] == 10
    assert all_missing["counted_count"] == 0 and all_missing["detail"]["missing_value_ids"] == [3]

    # sum 的去重：同一 project_group 的两份到款凭证只计一次
    dedupe_rule = make_rule(
        [
            {"id": "funds", "title": "到款合计", "type": "sum", "target": 20, "unit": "万元", "dedupe_by": "project_group", "value_fields": ["score_or_amount"], "filters": {"categories": ["05"]}},
        ]
    )
    fund_mats = [
        make_material(21, "05", "项目合同", "2024-01-01", score=10, amount_unit="万元", project_group="PG-1"),
        make_material(22, "05", "到款凭证", "2024-02-01", score=10, amount_unit="万元", project_group="PG-1"),
        make_material(23, "05", "第二项目", "2024-03-01", score=15, amount_unit="万元", project_group="PG-2"),
    ]
    rep_f = rules.evaluate_title_report(None, dedupe_rule, fund_mats, {"name": "张老师", "appointment_date": "2022-09-01"}, as_of="2026-12-22")
    cf = rep_f["criteria"][0]
    assert cf["status"] == "met" and cf["value"] == 25.0
    assert cf["matched_count"] == 3 and cf["deduped_count"] == 2 and cf["counted_count"] == 2
    assert {e["material_id"]: e["role"] for e in cf["evidence"]} == {21: "counted", 22: "duplicate", 23: "counted"}


# --------------------------------------------------------------------------- #
# 6. duration
# --------------------------------------------------------------------------- #


def test_duration_merges_overlaps_clips_scope_and_handles_missing():
    mats = [
        make_material(1, "10", "班主任聘书（2023-2024）", "2023-09-01", start_date="2023-09-01", end_date="2024-08-31", fields={"position": "班主任"}, project_group="PG-T1"),
        make_material(2, "10", "班主任聘书（2024-2025）", "2024-09-01", start_date="2024-09-01", end_date="2025-08-31", fields={"position": "班主任"}, project_group="PG-T2"),
        make_material(3, "10", "班主任考核表", "2023-12-01", start_date="2023-09-01", end_date="2024-08-31", fields={"position": "班主任"}, project_group="PG-T3"),
        make_material(4, "10", "社团指导教师聘书", "2023-09-01", start_date="2023-09-01", end_date="2024-08-31", fields={"position": "社团指导教师"}),
        make_material(5, "10", "班主任材料无日期", "2024-01-01", fields={"position": "班主任"}),
        make_material(6, "10", "长期班主任（仅开始）", "2024-01-01", start_date="2024-03-01", end_date=None, fields={"position": "班主任"}),
        make_material(7, "10", "旧班主任", "2020-09-01", start_date="2020-09-01", end_date="2021-08-31", fields={"position": "班主任"}),
        make_material(8, "10", "日期倒置的班主任材料", "2024-06-01", start_date="2024-06-01", end_date="2024-05-01", fields={"position": "班主任"}),
    ]
    base_filter = {"categories": ["10"], "any_of": [{"field_contains": {"fields.position": ["班主任"]}}, {"title_any": ["班主任"]}]}
    rule = make_rule(
        [
            {"id": "all_duration", "title": "班主任年限（合并重叠）", "type": "duration", "target": 2, "unit": "年", "filters": base_filter},
            {"id": "overlap_merge", "title": "三份重叠材料（合并）", "type": "duration", "target": 2, "unit": "年", "merge_overlaps": True, "filters": {"include_ids": [1, 2, 3]}},
            {"id": "no_merge", "title": "三份材料（不合并）", "type": "duration", "target": 3, "unit": "年", "merge_overlaps": False, "filters": {"include_ids": [1, 2, 3]}},
            {"id": "clip", "title": "裁剪到 2024 年", "type": "duration", "target": 1, "unit": "年", "scope": {"since": "2024-01-01"}, "filters": {"include_ids": [1]}},
            {"id": "only_missing", "title": "仅缺日期材料", "type": "duration", "target": 0.5, "unit": "年", "filters": {"include_ids": [5]}},
            {"id": "ongoing", "title": "仅开始日期（持续中）", "type": "duration", "target": 2, "unit": "年", "filters": {"include_ids": [6]}},
            {"id": "invalid", "title": "日期倒置", "type": "duration", "target": 1.5, "unit": "年", "filters": {"include_ids": [1, 8]}},
            {"id": "none", "title": "无匹配材料", "type": "duration", "target": 1, "unit": "年", "filters": {"categories": ["09"]}},
        ]
    )
    rep = rules.evaluate_title_report(None, rule, mats, {"name": "张老师", "appointment_date": "2022-09-01"}, as_of="2025-09-01")
    by_id = {c["id"]: c for c in rep["criteria"]}

    # 全部匹配：m1,m2,m3,m5,m6,m8（m4 社团、m7 旧聘期被过滤）
    d = by_id["all_duration"]
    assert d["matched_count"] == 6 and d["counted_count"] == 4
    # 合并区间：m1+m2+m3 为 2023-09-01..2025-08-31；m6 继续到 2025-09-01；共 732 天 → 2.00 年
    assert d["value"] == 2.0 and d["status"] == "met", (d["value"], d["status"], d["summary"])
    assert d["detail"]["total_days"] == 732
    assert d["detail"]["missing_period_ids"] == [5]
    assert d["detail"]["invalid_period_ids"] == [8]
    assert d["detail"]["ongoing_ids"] == [6]
    roles = {e["material_id"]: e["role"] for e in d["evidence"]}
    assert roles[1] == "counted" and roles[5] == "missing_period" and roles[8] == "invalid_period"
    assert any("持续至统计截止日" in w for w in d["warnings"])
    assert any("起止日期" in w for w in d["warnings"])

    # 合并：1+2+3 → 2023-09-01..2025-08-31，共 731 天 → 2.00 年
    m = by_id["overlap_merge"]
    assert m["status"] == "met" and m["value"] == 2.0
    assert m["detail"]["total_days"] == 731
    assert m["detail"]["merged_intervals"] == [["2023-09-01", "2025-08-31"]]
    # 不合并：366 + 365 + 366 = 1097 天 → 3.00 年
    nm = by_id["no_merge"]
    assert nm["status"] == "met" and nm["value"] == 3.0
    assert nm["detail"]["total_days"] == 1097
    assert nm["detail"]["merged_intervals"] == []

    # scope 裁剪：2024-01-01..2024-08-31 = 244 天 → 0.66 年，未达 1 年 → in_progress（并有裁剪 warning）
    clip = by_id["clip"]
    assert clip["status"] == "in_progress" and clip["value"] == 0.66 and clip["gap"] == 0.34
    assert clip["detail"]["total_days"] == 244
    assert clip["detail"]["clipped_ids"] == [1]
    assert any("裁剪" in w for w in clip["warnings"])

    only_missing = by_id["only_missing"]
    assert only_missing["status"] == "unknown" and only_missing["value"] is None and only_missing["gap"] == 0.5

    ongoing = by_id["ongoing"]
    # 2024-03-01 至 2025-09-01（持续至 as_of）共 550 天 → 1.50 年，未满 2 年
    assert ongoing["status"] == "in_progress" and ongoing["value"] == 1.5 and ongoing["gap"] == 0.5
    assert ongoing["detail"]["total_days"] == 550
    assert any("只有开始日期" in w for w in ongoing["warnings"])

    # 有效 1 年 + 日期倒置材料，未达 1.5 年 → 不能确认是否达标 → unknown，value=1.0、gap=0.5
    inv = by_id["invalid"]
    assert inv["status"] == "unknown" and inv["value"] == 1.0 and inv["gap"] == 0.5
    assert inv["detail"]["invalid_period_ids"] == [8]
    assert any("起止日期顺序有误" in w for w in inv["warnings"])

    none = by_id["none"]
    assert none["status"] == "gap" and none["value"] == 0.0 and none["gap"] == 1


# --------------------------------------------------------------------------- #
# 7. distinct_years
# --------------------------------------------------------------------------- #


def test_distinct_years_parsing_fallback_and_missing_years():
    mats = [
        make_material(1, "12", "2022年度考核登记表", "2023-01-10", fields={"assessment_year": "2022", "assessment_level": "合格"}),
        make_material(2, "12", "2023年度考核登记表", "2024-01-10", fields={"assessment_year": "2023年度", "assessment_level": "优秀"}),
        make_material(3, "12", "2024年度考核登记表", "2025-01-10", fields={"assessment_year": "2024", "assessment_level": "合格"}),
        make_material(4, "12", "2023年度考核登记表（副本）", "2024-02-10", fields={"assessment_year": "2023", "assessment_level": "优秀"}),
        make_material(5, "12", "未填年度的考核表", "2024-06-01", fields={"assessment_level": "合格"}),
        make_material(6, "12", "2024年度考核登记表（不合格）", "2025-02-10", fields={"assessment_year": "2024", "assessment_level": "不合格"}),
        make_material(7, "03", "2024-2025学年教学业绩", "2025-03-01", fields={"academic_year": "2024-2025学年", "performance_level": "优秀"}),
        make_material(8, "03", "2023-2024学年教学业绩", "2024-03-01", fields={"academic_year": "2023-2024学年", "performance_level": "良好"}),
    ]
    base_filters = {"categories": ["12"], "field_equals": {"fields.assessment_level": ["优秀", "合格", "良好", "称职"]}}
    year_fields = ["fields.assessment_year", "effective_date", "start_date"]
    rule = make_rule(
        [
            {"id": "years3", "title": "考核合格年度数", "type": "distinct_years", "target": 3, "unit": "个年度", "filters": base_filters, "year_fields": year_fields},
            {"id": "years4", "title": "考核合格年度数（4）", "type": "distinct_years", "target": 4, "unit": "个年度", "filters": base_filters, "year_fields": year_fields},
            {"id": "strict_year_fields", "title": "严格只读 assessment_year", "type": "distinct_years", "target": 4, "unit": "个年度", "filters": base_filters, "year_fields": ["fields.assessment_year"]},
            {"id": "strict_met", "title": "严格只读 assessment_year（3）", "type": "distinct_years", "target": 3, "unit": "个年度", "filters": base_filters, "year_fields": ["fields.assessment_year"]},
            {"id": "all_missing_year", "title": "仅未填年度材料", "type": "distinct_years", "target": 1, "unit": "个年度", "filters": {"include_ids": [5]}, "year_fields": ["fields.assessment_year"]},
            {"id": "academic_first", "title": "学年取起始年", "type": "distinct_years", "target": 2, "unit": "个年度", "filters": {"categories": ["03"]}, "year_fields": ["fields.academic_year"], "year_pick": "first"},
            {"id": "academic_last", "title": "学年取结束年", "type": "distinct_years", "target": 2, "unit": "个年度", "filters": {"categories": ["03"]}, "year_fields": ["fields.academic_year"], "year_pick": "last"},
            {"id": "no_match", "title": "无匹配", "type": "distinct_years", "target": 2, "unit": "个年度", "filters": {"categories": ["09"]}},
        ]
    )
    rep = rules.evaluate_title_report(None, rule, mats, {"name": "张老师", "appointment_date": "2022-09-01"}, as_of="2026-12-22")
    by_id = {c["id"]: c for c in rep["criteria"]}

    # m1 2022、m2 2023、m3 2024、m4 2023、m5 缺 assessment_year 回退 effective_date(2024)；m6 不合格被过滤
    y3 = by_id["years3"]
    assert y3["status"] == "met" and y3["value"] == 3
    assert y3["detail"]["years"] == [2022, 2023, 2024]
    assert y3["matched_count"] == 5 and y3["detail"]["missing_year_ids"] == []
    assert {e["material_id"]: e["role"] for e in y3["evidence"]} == {1: "counted", 2: "counted", 3: "counted", 4: "counted", 5: "counted"}

    y4 = by_id["years4"]
    assert y4["status"] == "in_progress" and y4["value"] == 3 and y4["gap"] == 1
    assert "2022、2023、2024" in y4["summary"]

    # 只读 fields.assessment_year：m5 无年份 → unknown，value=3
    strict = by_id["strict_year_fields"]
    assert strict["status"] == "unknown" and strict["value"] == 3 and strict["gap"] == 1
    assert strict["detail"]["missing_year_ids"] == [5]
    assert any("无法解析出年度" in w for w in strict["warnings"])
    assert {e["material_id"]: e["role"] for e in strict["evidence"]}[5] == "missing_year"

    # 已达到目标时，即使另有缺年度材料也判 met（与 sum/duration 口径一致）
    strict_met = by_id["strict_met"]
    assert strict_met["status"] == "met" and strict_met["value"] == 3

    all_missing = by_id["all_missing_year"]
    assert all_missing["status"] == "unknown" and all_missing["value"] is None and all_missing["gap"] == 1
    assert all_missing["detail"]["years"] == [] and all_missing["detail"]["missing_year_ids"] == [5]

    first = by_id["academic_first"]
    last = by_id["academic_last"]
    assert first["status"] == "met" and first["value"] == 2 and first["detail"]["years"] == [2023, 2024]
    assert last["status"] == "met" and last["value"] == 2 and last["detail"]["years"] == [2024, 2025]

    no_match = by_id["no_match"]
    assert no_match["status"] == "gap" and no_match["value"] == 0 and no_match["gap"] == 2


# --------------------------------------------------------------------------- #
# 8. scope
# --------------------------------------------------------------------------- #


def test_scope_period_category_scenario_and_overrides():
    mats = [
        make_material(1, "06", "2021旧论文", "2021-06-01", scenarios=("年度业绩", "职称评聘"), fields={"author_rank": "第一作者"}),
        make_material(2, "06", "2023论文", "2023-06-01", scenarios=("年度业绩",), fields={"author_rank": "第一作者"}),
        make_material(3, "06", "2024论文", "2024-06-01", scenarios=("职称评聘",), fields={"author_rank": "第一作者"}),
        make_material(4, "08", "2024获奖", "2024-07-01", scenarios=("职称评聘",)),
        make_material(5, "06", "跨期项目论文", "2022-01-01", start_date="2022-01-01", end_date="2025-12-31", scenarios=("职称评聘",), fields={"author_rank": "第一作者"}),
    ]
    rule = make_rule(
        [
            {"id": "apers", "title": "任现职以来论文", "type": "count", "target": 3, "unit": "篇", "filters": {"categories": ["06"]}},
            {"id": "scen", "title": "仅职称评聘场景论文", "type": "count", "target": 2, "unit": "篇", "scope": {"scenarios": ["职称评聘"]}, "filters": {"categories": ["06"]}},
            {"id": "all", "title": "全部论文", "type": "count", "target": 4, "unit": "篇", "scope": {"since": "all"}, "filters": {"categories": ["06"]}},
            {"id": "fixed", "title": "2023 年内有交集的论文", "type": "count", "target": 2, "unit": "篇", "scope": {"since": "2023-01-01", "until": "2023-12-31"}, "filters": {"categories": ["06"]}},
            {"id": "cats", "title": "仅获奖", "type": "count", "target": 1, "unit": "项", "scope": {"categories": ["08"]}, "filters": {}},
        ]
    )
    profile = {"name": "张老师", "appointment_date": "2022-09-01"}
    rep = rules.evaluate_title_report(None, rule, mats, profile, as_of="2025-12-31")
    by_id = {c["id"]: c for c in rep["criteria"]}

    apers = by_id["apers"]
    assert apers["status"] == "met" and apers["value"] == 3  # m2,m3,m5（m1 旧、m4 非论文）
    assert apers["matched_count"] == 3
    assert apers["scope"]["since"] == "2022-09-01" and apers["scope"]["until"] == "2025-12-31"
    assert apers["scope"]["candidate_count"] == 4  # m2,m3,m4,m5 在 scope 内（含非论文）
    assert apers["scope"]["matched_count"] == 3

    scen = by_id["scen"]
    assert scen["status"] == "met" and scen["value"] == 2  # m3,m5；m2 无职称评聘场景
    assert scen["scope"]["since"] == "2022-09-01"  # 条件 scope 与规则级合并
    assert scen["scope"]["scenarios"] == ["职称评聘"]

    allc = by_id["all"]
    assert allc["status"] == "met" and allc["value"] == 4  # m1,m2,m3,m5
    assert allc["scope"]["since"] is None

    fixed = by_id["fixed"]
    assert fixed["status"] == "met" and fixed["value"] == 2  # m2 + 跨期 m5
    assert fixed["scope"]["since"] == "2023-01-01" and fixed["scope"]["until"] == "2023-12-31"

    cats = by_id["cats"]
    assert cats["status"] == "met" and cats["value"] == 1
    assert cats["scope"]["categories"] == ["08"]

    # 条件 scope 的 categories 生效，且与 filters 同时作用（m4 获奖在 scope 内，但 filters categories 06 将其排除）
    both = make_rule(
        [{"id": "c", "title": "交集", "type": "count", "target": 1, "unit": "篇", "scope": {"categories": ["06"]}, "filters": {"categories": ["08"]}}]
    )
    rep_both = rules.evaluate_title_report(None, both, mats, profile, as_of="2025-12-31")
    assert rep_both["criteria"][0]["value"] == 0 and rep_both["criteria"][0]["status"] == "gap"


def test_missing_appointment_marks_scoped_conditions_unknown_but_all_scope_still_works():
    rule = rules.load_rule("lecturer_criteria.yaml")
    mats = [make_material(1, "06", "论文", "2024-05-01", fields={"author_rank": "第一作者"})]
    rep = rules.evaluate_title_report(None, rule, mats, {"name": "张老师"}, as_of="2026-12-22")
    s = rep["summary"]
    assert s["unknown"] == s["total"] == 14 and s["met"] == 0
    assert s["overall"] == "unknown"
    assert all(c["status"] == "unknown" and c["value"] is None for c in rep["criteria"])
    assert all("聘任日期" in c["note"] for c in rep["criteria"])
    assert all(c["evidence"] == [] for c in rep["criteria"])
    assert any("聘任日期" in w for w in rep["warnings"])

    # 显式 scope since: all 的条件不依赖聘任日期，仍可正常判定
    r = make_rule(
        [
            {"id": "all_papers", "title": "全部论文", "type": "count", "target": 1, "unit": "篇", "scope": {"since": "all"}, "filters": {"categories": ["06"]}},
        ]
    )
    rep2 = rules.evaluate_title_report(None, r, mats, {"name": "张老师"}, as_of="2026-12-22")
    c = rep2["criteria"][0]
    assert c["status"] == "met" and c["value"] == 1
    assert rep2["summary"]["overall"] == "met"


# --------------------------------------------------------------------------- #
# 9. 23 项对照 / 报告结构 / 材料选择器
# --------------------------------------------------------------------------- #


def test_build_form_23_matrix_maps_all_items_and_categories():
    mats = [
        make_material(1, "01", "教师资格证书", "2023-01-01"),
        make_material(2, "06", "论文B", "2024-04-01"),
        make_material(3, "06", "论文A", "2024-05-01"),
        make_material(4, "08", "获奖", "2024-06-01"),
        make_material(5, "12", "2024年度考核表", "2025-01-01"),
    ]
    matrix = rules.build_form_23_matrix(mats)
    assert len(matrix) == 23
    assert [r["index"] for r in matrix] == list(range(1, 24))
    assert [r["title"] for r in matrix] == [FORM_ITEM_TITLES[i] for i in range(1, 24)]
    by = {r["index"]: r for r in matrix}

    for i in (1, 2, 14):  # 01 类 → 教育、工作、资质证书
        assert by[i]["covered"] is True and by[i]["status"] == "covered"
        assert [m["material_id"] for m in by[i]["materials"]] == [1]
    for i in (9, 10):  # 06 类 → 论文、著作教材；按认定日期倒序
        assert [m["material_id"] for m in by[i]["materials"]] == [3, 2]
        assert by[i]["count"] == 2 and by[i]["status_label"] == "已归档 2 份"
    for i in (5, 6, 15):  # 08 类 → 获奖、荣誉、奖惩
        assert [m["material_id"] for m in by[i]["materials"]] == [4]
    for i in (22, 23):  # 12 类 → 考核情况、本人述职
        assert [m["material_id"] for m in by[i]["materials"]] == [5]

    missing = by[19]  # 团队业绩 → 04 类；本测试数据没有 04 类材料
    assert missing["covered"] is False and missing["count"] == 0 and missing["materials"] == []
    assert missing["status"] == "missing" and missing["status_label"] == "暂无归档材料"
    assert missing["category_codes"] == ["04"]
    assert missing["category_names"] == ["04 教改与团队建设"]

    # 每行映射与 constants 一致；同一材料可出现在多个栏目
    for row in matrix:
        expected = [c.code for c in CATEGORIES if row["index"] in c.form_items]
        assert row["category_codes"] == expected
        assert row["category_codes"] == list(FORM_ITEM_CATEGORIES[row["index"]])
        assert row["count"] == len(row["materials"]) == sum(1 for m in mats if m.category in expected)
        for m in row["materials"]:
            assert set(m) == {"material_id", "title", "category", "category_name", "effective_date", "period"}
    # 空列表也返回 23 行
    empty = rules.build_form_23_matrix([])
    assert len(empty) == 23 and all(r["status"] == "missing" and r["count"] == 0 for r in empty)


def test_evaluate_report_shape_with_library_defaults_and_selectors(lib):
    profile = make_profile(lib)
    m_paper = insert_material(
        lib, category="06", title="高职数学教学改革论文", effective_date="2024-10-01",
        fields={"author_rank": "第一作者", "level": "核心期刊"}, project_group="PG-paper",
    )
    m_edu = insert_material(
        lib, category="02", title="专业课程培训", effective_date="2024-07-01",
        fields={"course_type": "专业课程", "hours": 48}, score=48, unit="学时",
    )
    m_old = insert_material(lib, category="06", title="已报论文", effective_date="2024-01-01", claimed=("2025年度已报",), fields={"author_rank": "第一作者"})

    # materials=None → 取全部职称评聘场景材料（包含已报）；profile=None → 取当前激活画像
    rep = rules.evaluate_title_report(lib, "lecturer_criteria.yaml", None, None, as_of="2026-12-22")
    assert rep["material_count"] == 3
    assert rep["profile"]["name"] == "张老师" and rep["profile"]["id"] == profile.id
    assert rep["as_of"] == "2026-12-22"
    assert rep["rule"]["id"] == "lecturer_criteria" and rep["rule"]["is_example"] is True
    assert rep["rule"]["path"].endswith("lecturer_criteria.yaml")
    assert "非官方" in rep["rule"]["disclaimer"]
    assert rep["generated_at"]
    assert any("示例规则" in w for w in rep["warnings"])

    expected_ids = [c["id"] for c in rules.load_rule("lecturer_criteria.yaml")["criteria"]]
    assert [c["id"] for c in rep["criteria"]] == expected_ids
    assert rep["summary"]["total"] == len(expected_ids) == 14
    s = rep["summary"]
    assert s["met"] + s["in_progress"] + s["gap"] + s["unknown"] == s["total"]
    assert s["hard_total"] + s["soft_total"] == s["total"]
    assert [g["id"] for g in rep["groups"]] == ["basic", "teaching", "research", "students", "reference"]
    assert sum(g["total"] for g in rep["groups"]) == s["total"]
    assert all(g["criteria_ids"] for g in rep["groups"])

    by_id = {c["id"]: c for c in rep["criteria"]}
    papers = by_id["papers"]
    # 在 scope 内的第一作者论文：m_paper + m_old（已报不参与职称过滤）；同一 project_group 不重复
    assert papers["status"] == "met" and papers["value"] == 2
    assert {e["material_id"] for e in papers["evidence"]} == {m_paper.id, m_old.id}
    for e in papers["evidence"]:
        for key in ("material_id", "title", "category", "category_name", "effective_date", "period", "value", "value_text", "role", "note"):
            assert key in e
    assert by_id["continuing_education_hours"]["status"] == "in_progress"
    assert by_id["continuing_education_hours"]["value"] == 48.0
    assert by_id["continuing_education_hours"]["target"] == 90
    assert by_id["continuing_education_hours"]["unit"] == "学时"
    assert by_id["tenure_years"]["status"] == "met"  # 2022-09-01 → 2026-12-22
    assert by_id["tenure_years"]["unit"] == "年"
    # 报告含 23 项矩阵与覆盖统计
    assert len(rep["form_23"]) == 23
    assert rep["form_23_coverage"]["total"] == 23
    assert rep["form_23_coverage"]["covered"] == sum(1 for r in rep["form_23"] if r["covered"])
    assert any(r["material_id"] == m_paper.id for r in rep["form_23"][8]["materials"])  # 论文
    assert any(r["material_id"] == m_edu.id for r in rep["form_23"][2]["materials"])  # 继续教育
    assert any(r["material_id"] == m_old.id for r in rep["form_23"][8]["materials"])

    # 传材料 ID 列表 / Material 列表 / 顺序保留、去重
    rep_ids = rules.evaluate_title_report(lib, "lecturer_criteria.yaml", [m_paper.id, m_edu.id, m_paper.id], profile, as_of="2026-12-22")
    assert rep_ids["material_count"] == 2
    rep_objs = rules.evaluate_title_report(lib, "lecturer_criteria.yaml", [m_edu, m_paper], profile, as_of="2026-12-22")
    assert rep_objs["material_count"] == 2
    assert {e["material_id"] for e in next(c for c in rep_objs["criteria"] if c["id"] == "papers")["evidence"]} == {m_paper.id}

    # 不存在的 ID / 不支持的选择项 → ValidationError
    with pytest.raises(ValidationError):
        rules.evaluate_title_report(lib, "lecturer_criteria.yaml", [99999], profile, as_of="2026-12-22")
    with pytest.raises(ValidationError):
        rules.evaluate_title_report(lib, "lecturer_criteria.yaml", [object()], profile, as_of="2026-12-22")

    # 传入已校验 rule dict 也可（不依赖 lib 规则文件）
    rule_dict = rules.load_rule("lecturer_criteria.yaml")
    rep_dict = rules.evaluate_title_report(None, rule_dict, [m_paper, m_edu], profile, as_of="2026-12-22")
    assert rep_dict["material_count"] == 2 and rep_dict["rule"]["path"] == ""
    # 传入 JSON 格式 profile dict 也可
    rep_map = rules.evaluate_title_report(None, rule_dict, [m_paper], dict(profile.to_dict()), as_of="2026-12-22")
    assert rep_map["profile"]["name"] == "张老师" and rep_map["summary"]["total"] == 14
