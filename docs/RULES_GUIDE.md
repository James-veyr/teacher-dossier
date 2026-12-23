# 评审条件规则 · 简明编写指南

> 完整字段、运算符、边界判定和 JSON 输出见项目
> [`rules_default/RULES_SCHEMA.md`](../rules_default/RULES_SCHEMA.md)（初始化后会复制到材料库 `rules/RULES_SCHEMA.md`）。
> **随附的 `lecturer_criteria.yaml` 与 `associate_professor_criteria.yaml` 全部是示例模板，不是官方政策。**

## 1. 我该改哪个文件？

- 运行时规则位于材料库 `<材料库>/rules/*.yaml`，界面「画像与规则 → 评审规则」可直接选择并编辑。
- 示例模板位于项目 `rules_default/`，仅用于首次初始化/恢复。
- 建议复制一份示例为新文件，例如 `my_school_lecturer_2026.yaml`，修改 `id/name/is_example` 后再选中使用：
  不要直接依赖示例的数值。把 `is_example` 改为 `false` 并填好 `disclaimer`、`source_note`（可为空）即可去掉
  “示例规则 · 非官方政策”的提示，但请确保内容确实来自学校正式文件。

## 2. 最小可用结构

```yaml
schema_version: 1
id: my_school_lecturer_2026
name: 我校 2026 年讲师评审条件
version: "2026.1"
target_title: 讲师
current_title: 助教
is_example: false
description: 依据我校 2026 年职称评审文件整理。
scope:
  since: appointment
  until: as_of
groups:
  - { id: basic, title: 基本条件 }
criteria:
  - id: tenure_years
    title: 任现职年限
    type: tenure
    target: 2
    unit: 年
    group: basic
    severity: hard
    description: 任现职满 2 年。
  - id: papers
    title: 第一作者论文
    type: count
    target: 1
    unit: 篇
    group: basic
    severity: hard
    dedupe_by: project_group
    filters:
      categories: ["06"]
      title_none: ["教材", "专著", "著作", "编著", "译著"]
      any_of:
        - field_contains: { fields.author_rank: ["第一作者", "独著", "通讯作者"] }
        - field_matches: { fields.author_order: ["^\\s*1\\s*(/\\s*\\d+\\s*)?$"] }
```

## 3. 可用的 5 种条件类型

| type | 统计内容 | 典型用途 |
| --- | --- | --- |
| `tenure` | 画像聘任日期到统计日的任现职年限 | 任现职年限 |
| `count` | 命中并去重后的材料数量；`target: 0` 表示零违规检查 | 论文篇数、项目数、证书项数、荣誉数、负面记录检查 |
| `sum` | 对数值字段求和（`value_fields` 按顺序取第一个数值） | 继续教育学时、教学课时、经费 |
| `duration` | 按材料顶层 `start_date`/`end_date` 合并重叠/相邻区间后计算年限 | 班主任年限、项目周期 |
| `distinct_years` | 从 `year_fields` 取年份并统计不同年度数 | 年度考核合格年度、教学业绩考核年度 |

状态：`met`（已达标）、`in_progress`（进行中）、`gap`（缺口）、`unknown`（待补充/无法判定）。
`severity` 若为 `soft`（参考条件），只展示、不阻塞 `overall` 与 `all_hard_met`。

## 4. 常用 filters

规则文件中的键都是相对于材料对象（`fields.*` 访问结构化字段）：

| filter | 例子 | 含义 |
| --- | --- | --- |
| `categories` / `exclude_categories` | `["02"]` | 按 12 类底库类别限定/排除 |
| `any_of` / `all_of` | 见上 | 组合多组条件（OR / AND） |
| `field_equals` / `field_contains` / `field_matches` | `{fields.performance_level: ["优秀","良好"]}` | 等值 / 包含任一子串 / 正则匹配 |
| `field_present` / `field_absent` | `["fields.author_rank"]` | 字段有非空值 / 缺省 |
| `title_any` / `title_none` / `text_any` / `text_none` | `["教材"]` | 标题或正文包含/排除 |
| `tags_any` / `tags_all` / `tags_none` | `["重点"]` | 标签 |
| `score_min` / `score_max` / `amount_unit_in` | `1.5` / `["学时"]` | 量化值与单位 |
| `include_ids` / `exclude_ids` | `[1, 2]` | 调试/精确指定材料 |

默认 `scope.since: appointment`（画像聘任日期起）、`until: as_of`（体检当天）；缺聘任日期时相关条件
会显示「待补充」并在报告中提示。确实不依赖任现职时间的条件（如教师资格、学历）可写 `scope: {since: all}`。

`count`/`duration` 默认按 `project_group` 去重（同一课题的合同+到款+结题只计一项；空组回退材料自身）；
`sum` 默认不去重，可用 `dedupe_by: project_group` 避免合同与到款重复计金额。**不同单位的数值不会自动换算**，
请用类别或 `amount_unit_in` 分组。

## 5. 如何填写材料结构化字段

人工复核台可以自由编辑 `fields` JSON。建议使用系统内置约定，便于规则直接筛选：

- 论文：`author_rank`（第一作者/独著/通讯作者）、`author_order`（`1/2`）、`level`（核心期刊/普通期刊）、`journal_or_publisher`
- 项目：`role`（主持/参与）、`level`（国家级/省部级/市厅级/校级/横向）、`completion_status`、`project_group`（顶层列）
- 续教：`hours`、`course_type`（专业课程/公需课程）、以及与顶层 `score_or_amount/amount_unit` 同时填写
- 教学：`academic_year`、`total_hours`、`performance_level`（优秀/良好/合格）
- 学生工作：`position`（班主任/辅导员/…），并填顶层 `start_date`/`end_date`（duration 只读顶层日期）
- 年度考核：`assessment_year`（如 `2025`）、`assessment_level`（优秀/合格/不合格）
- 资质：`certificate_name`、`level`（双师型）、`major_or_degree`
- 获奖/竞赛：`award_level`、`award_grade`、`ranking`

## 6. 修改与验证

1. 在「画像与规则 → 评审规则」选择规则 → 编辑 YAML → 点「校验并保存」；
2. 校验错误会指出字段路径且不会写入；可点「恢复示例模板」重置；
3. 到「职称评聘」查看各条件当前值、目标、相关佐证以及“待补充”的字段缺口；
4. 修改后建议导出一次，检查 Excel「达标体检」与 Word 述职中引用的规则版本和免责声明；
5. 规则引擎有完整测试集（`tests/test_rules.py`），但测试通过只验证程序逻辑，不代表规则数值符合任何学校政策。

## 7. 重要边界

- 不自动抓取学校文件、不内嵌任何真实学校政策；政策文本由用户维护。
- 体检只基于已归档材料的日期、场景和结构化字段；材料未归档或字段缺失会显示缺口/待补充，而不是自动补造。
- 同一年度/项目是否可重复计算不同学校口径不同，请在规则中通过去重、筛选与 scope 明确。
- 最终认定以学校正式文件和审核结果为准；本系统的“已达标/缺口”不是评审结论。
