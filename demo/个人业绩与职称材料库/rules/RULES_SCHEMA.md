# 师材 · 职称评审条件规则文件格式（RULES_SCHEMA）

> ## ⚠️ 重要声明：示例规则不是官方政策
>
> 本目录下的 `lecturer_criteria.yaml`（讲师）与 `associate_professor_criteria.yaml`（副教授）是**功能演示用的示例模板**：
>
> - 它们是项目组为了演示“达标差距体检”功能而编写的**非官方示例**，**不是**任何学校、地区或主管部门发布的真实职称评审条件；
> - 文件中的年限、篇数、学时、项目数、荣誉数等**全部是演示参数**，不得作为真实申报依据；
> - 正式申报时，请以学校当年正式发布的职称评审文件为准，把真实条件写入自己的规则文件，并在系统中保存/选择自己的规则；
> - 体检结果只表示“当前已归档材料相对于该规则文本的差距”，**不构成评审结论**，也不替代学校人事部门的正式审核。材料是否有效、级别如何认定，以学校审核为准。
>
> 示例规则 YAML 中均带有 `is_example: true`、`disclaimer` 与 `source_note`；系统在体检报告、Excel 台账、Word 述职初稿和导出包结果中都会显著标注“示例规则 · 非官方政策”。

规则文件为 UTF-8 编码的 YAML（`.yaml` / `.yml`），放在材料库的 `rules/` 目录或项目的 `rules_default/` 目录中。
`ensure_library()` 首次初始化时会把 `rules_default/` 中的 `*.yaml` 与 `*.md` 复制到材料库 `rules/`。之后在系统中编辑并“保存规则”时，会写入材料库 `rules/` 目录（**保存会按规范化字段重写 YAML，原文件里的注释不会保留**，建议保留副本）。

- 规则加载：`app.services.rules.load_rule(rule_path, lib=None) -> dict`（先校验，再返回补全默认值的规范化字典）
- 规则校验：`app.services.rules.validate_rule(data) -> dict`（不合法抛 `RuleError`，信息带字段定位）
- 规则保存：`app.services.rules.save_rule(path, data) -> Path`（校验 → 原子写盘）
- 规则发现：`list_rule_files(lib=None)`、`rule_summaries(lib=None)`
- 体检入口：`evaluate_title_report(lib, rule_path, materials=None, profile=None, as_of=None) -> dict`

---

## 1. 顶层字段

| 字段 | 必填 | 类型 | 说明 |
| --- | --- | --- | --- |
| `schema_version` | 否（默认 1） | 整数 | 目前仅支持 `1`。 |
| `id` | 是 | 字符串 | 规则稳定标识，小写字母开头，仅含小写字母、数字、`_`、`-`，2–64 位；同一目录建议唯一。 |
| `name` | 是 | 字符串 | 规则显示名（≤120 字）。职称申报包目录名使用该字段：`职称申报包_{name}`（做文件名安全过滤）。 |
| `version` | 否 | 字符串 | 规则版本，默认 `"1.0"`。 |
| `updated_at` | 否 | 字符串 | 更新日期（建议 `YYYY-MM-DD`，仅展示）。 |
| `target_title` | 否 | 字符串 | 拟申报职称，如“讲师”“副教授”；用于体检报告与述职初稿。 |
| `current_title` | 否 | 字符串 | 现任职称，如“助教”“讲师”。 |
| `is_example` | 否 | 布尔 | 是否示例模板。`true` 时**必须**填写 `disclaimer` 和 `source_note`，且 `disclaimer` 必须含“示例/非官方/演示”字样；系统据此在导出件中加显著提示。 |
| `description` | 否 | 字符串 | 规则用途说明，1–2 句。 |
| `disclaimer` | 示例规则必填 | 字符串 | 免责声明。示例规则必须明确写出“示例模板 · 非官方政策”。 |
| `source_note` | 示例规则必填 | 字符串 | 模板来源说明；示例规则必须说明是项目组演示模板、未引用真实学校政策。 |
| `as_of` | 否 | 日期 | 规则默认统计截止日（`YYYY-MM-DD`）；留空则用体检当天的日期。`evaluate_title_report(..., as_of=...)` 显式传参优先。 |
| `scope` | 否 | 映射 | 规则级默认统计范围，见下节。省略时默认 `since: appointment`、`until: as_of`。 |
| `groups` | 否 | 列表 | 条件分组（用于界面/Excel 分组显示），每项 `{id, title, description?}`；`id` 规则同规则 id。条件里引用未声明的分组时，会自动补入该分组。 |
| `criteria` | 是 | 列表 | 评审条件列表，至少 1 条，见第 3 节。 |

顶层不允许出现未知字段（防止拼写错误悄悄失效），未知字段会报 `RuleError` 并列出可用字段。

---

## 2. `scope`：统计范围

`scope` 决定一条条件在哪些材料、哪段时间里统计；规则级 `scope` 是默认值，条件级 `scope` 只需写要覆盖的键（与规则级合并）。

| 字段 | 取值 | 默认 | 说明 |
| --- | --- | --- | --- |
| `since` | `appointment` / `all` / `YYYY-MM-DD` | `appointment` | `appointment` = 画像中的“现职称聘任日期”当天起；`all` = 不设起始日；日期 = 从该日起。 |
| `until` | `as_of` / `YYYY-MM-DD` | `as_of` | `as_of` = 体检统计截止日（`evaluate_title_report(..., as_of=...)`，否则规则 `as_of`，否则今天）；也可写固定日期。 |
| `categories` | 类别编号列表，如 `["06"]` | `[]`（不限） | 只统计这些 12 类底库类别。 |
| `scenarios` | 场景列表，如 `["职称评聘"]` | `[]`（不限） | 只统计带有所列场景标签之一的材料（可选值：`年度业绩`、`职称评聘`、`聘期考核`）。 |

**材料是否在范围内**：除类别/场景外，用材料的认定周期（`start_date`/`end_date`，缺省回退 `effective_date`）与 `[since, until]` 做**交集判断，端点包含**。没有任何日期的材料在限定了起止的 scope 下不会命中（当 `since: all` 且 `until: as_of` 时同样要求材料至少有一个日期且不晚于截止日）。

> 注意：`since: appointment` 依赖画像的 `appointment_date`。若画像未填写，则**所有依赖该 scope 的非 tenure 条件都会判为 `unknown`** 并提示“缺少现职称聘任日期”；`tenure` 类型也同样是 `unknown`。这时请先在“画像与规则”里补全“现职称聘任日期”。如果某条条件确实不依赖任现职时间，可在该条件内写 `scope: {since: all}`（或规则级改成 `since: all`）。

`tenure`（任现职年限）类型不使用材料 scope，仅使用画像的 `appointment_date` 与统计截止日（或该条件的 `as_of`）。

---

## 3. `criteria`：评审条件

每条条件是一个映射，允许字段如下（未知字段报错）：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `id` | 是 | 条件唯一标识（同规则 id 规则），2–64 位。报告中的 `criteria[].id`、`blocking_ids` 等引用它。 |
| `title` | 是 | 条件显示名（≤120 字），如“任现职年限”“第一作者论文”。 |
| `type` | 是 | 规则类型：`tenure` / `count` / `sum` / `duration` / `distinct_years`，见第 4 节。 |
| `target` | 是 | 目标值（数字，≥0）。除 `count` 外必须 > 0；`count` 可写 `0` 表示“零违规”检查。 |
| `unit` | 否 | 计量单位。默认：tenure/duration→`年`，count→`项`，distinct_years→`个年度`，sum→`""`（sum 必须自己写，如 `学时`、`课时`）。 |
| `severity` | 否 | `hard`（硬性条件，默认）或 `soft`（参考条件）。**overall 只由 hard 条件决定**；soft 仅展示、不阻塞。 |
| `group` | 否 | 所属分组 id（见 `groups`）。未声明会自动补入分组。 |
| `description` | 否 | 条件说明、口径备注。会出现在报告与 Excel 中。 |
| `filters` | 否 | 材料过滤条件，见第 5 节；省略表示不过滤（scope 内全部材料）。 |
| `scope` | 否 | 覆盖规则级 scope 的对应键（`since`/`until`/`categories`/`scenarios`）。 |
| `as_of` | 否 | 该条件专用统计截止日，仅影响 `tenure` 的年限计算和 `duration` 的“持续中”截止/裁剪；留空用报告 `as_of`。 |
| `value_fields` | 否 | **仅 `sum`** 可用。按顺序取第一个有数值的字段求和，默认 `[score_or_amount]`。常写 `[score_or_amount, fields.hours]`、`[score_or_amount, fields.total_hours]`。 |
| `dedupe_by` | 否 | 去重键：`none`、`material`、`project_group`、`title`。`count` 与 `duration` 默认 `project_group`（`project_group` 为空时回退材料 id）；`sum` 默认 `none`。仅 `count`/`sum`/`duration` 可用。 |
| `year_fields` | 否 | **仅 `distinct_years`** 可用。按顺序取第一个能解析出年份的字段，默认 `[effective_date, start_date, end_date]`。常写 `[fields.assessment_year, effective_date, start_date]` 或 `[fields.academic_year, effective_date]`。 |
| `year_pick` | 否 | **仅 `distinct_years`** 可用。一个字段值里有多个 4 位年份时取哪个：`first`（默认）或 `last`。例如 `2024-2025学年` 取 `first`→2024，取 `last`→2025。 |
| `merge_overlaps` | 否 | **仅 `duration`** 可用，默认 `true`。多个匹配材料的有效时间区间有重叠/相接时合并后再算总天数，避免同一时段重复累计（如两个班的班主任聘期重叠）。设 `false` 则逐项相加。 |

> 条件 `id` 在规则内必须唯一；`criteria` 的顺序即报告/体检表格中的显示顺序。

---

## 4. 五种规则类型与判定口径

状态（`status`）只有四种：

| status | 标签 | 含义 |
| --- | --- | --- |
| `met` | 已达标 | 当前值 ≥ 目标值（`count` 且 target=0 时：未发现任何匹配记录）。 |
| `in_progress` | 进行中 | 已有部分进展（0 < 当前值 < 目标值），且数据完整、没有缺失证据。 |
| `gap` | 有缺口 | 当前值为 0 / 未发现任何匹配材料（target=0 时：发现了违规记录）。 |
| `unknown` | 待补充 | 关键信息不足，无法确定是否达标；例如缺画像聘任日期、材料缺数值/起止日期/年度。`unknown` 时 `value` 可能为 `None`，也可能是“已知部分的合计”（见各类型说明）。 |

数值型 `value` 保留两位小数；其中 `tenure`、`duration` 为**向下保留两位**（`floor`，避免“差一天却四舍五入成已满年”），`count`/`distinct_years` 为整数，`sum` 为四舍五入两位；`progress = min(1, max(0, value / target))`（target=0 时达标为 1，否则 0）；`gap` 是“尚差多少”：一般 `max(0, target - value)`，`unknown` 且 value 为 None 时为 `target`；target=0 且发现违规记录时为违规条数。

### 4.1 `tenure`：任现职年限

- 口径：按画像 `appointment_date` 到统计截止日（该条件 `as_of` > 报告 `as_of`）的**周年**计算：满 1 周年记 1 年，零头按“距下一周年的天数占比”折算并**向下保留两位**。例：2022-09-01 聘任、统计到 2024-09-01 → 2.0 年（达标）；统计到 2024-08-31 → 1.99 年（还差 0.01 年，不提前算达标）。
- 判定：value ≥ target → `met`；否则 `in_progress`（时间会自然累积）；缺聘任日期或聘任日期晚于截止日 → `unknown`。
- `detail`：`appointment_date`、`as_of`、`expected_date`（预计满足日，周年/按天估算，仅供参考）。
- `evidence` 为空（不针对具体材料）。

### 4.2 `count`：数量计数

- 对 scope + filters 命中的材料按 `dedupe_by` 去重后计数。
- target=0：value=0 → `met`（未发现负面记录，会附带“请确认相关材料已归档”的 warning）；value>0 → `gap`。
- target>0：value ≥ target → `met`；0 < value < target → `in_progress`；value=0 → `gap`。
- `evidence` 含所有命中材料：`role="counted"` 为计入项，`role="duplicate"` 为被去重项（note 写明计入到哪份材料）；`matched_count` = 去重前命中数，`deduped_count` = 去重后条数，`counted_count` = 计入值。

### 4.3 `sum`：数值汇总

- 按 `value_fields` 依次尝试取数值（`score_or_amount` 或 `fields.hours` 等）；字符串会提取其中第一个数字（如 `"32 学时"` → 32）。取第一个非空值计入，不重复相加同一份材料的多个字段。
- 先按 `dedupe_by` 去重（默认 `none`；同一项目合同+到款凭证可能重复计金额时可设 `project_group`）。
- 判定：
  - 有数值材料合计 ≥ target → `met`（即使另有缺数值教材，已达标即达标）；
  - 合计 < target 且**所有**命中材料都缺数值 → `unknown`，`value=null`；
  - 合计 < target 且**部分**材料缺数值 → `unknown`，`value` 为已填数值的合计（`detail.known_total` 同值），`gap = target - value`，提示“合计可能不完整”；
  - 数值完整且 0 < 合计 < target → `in_progress`；合计 = 0 → `gap`。
- `detail`：`value_fields`、`missing_value_ids`、`items`（每份材料用了哪个字段、取到多少）。
- `evidence`：`counted` 含 `value`/`value_field`；`missing_value` 为缺数值材料；`duplicate` 为被去重项。
- 注意：**不会做单位换算**。请用 `filters.categories` / `filters.amount_unit_in` 等把材料限制在同一口径；示例规则按 02 类=学时、03 类=课时分别汇总。

### 4.4 `duration`：时长累计（年）

- 用材料顶层 `start_date` / `end_date` 计算（**不解析** `fields.start_end` 文本；请确保归档时填了起止日期）：
  - 起止都有：区间为 `[start, end]`，按**含首尾**天数计（`end - start + 1` 天），年数 = 天数 / 365，**向下保留两位**（365 天 = 1.00 年、364 天 = 0.99 年，闰年不影响整年聘期的认定）；
  - 只有 `start_date`、没有 `end_date`：视为“持续中”，结束日取统计截止日（`min(scope.until, as_of)`），会记 warning；
  - 只有 `end_date`、缺 `start_date`，或两者都缺：记为缺期限，不参与计算；
  - `end_date` 早于 `start_date`：忽略并 warning。
- 区间先按 scope 的 `[since, until]` 裁剪，再合并：`merge_overlaps: true`（默认）时把重叠/相接的区间合并后求总天数；`false` 时逐项相加。
- 判定：
  - 有有效区间合计 ≥ target → `met`；
  - 合计 < target 且存在缺期限材料或起止日期倒置材料 → `unknown`，`value` 为已有期限的合计（并给出 warning）；若合计已达到 target，则仍判 `met`；
  - 没有缺期限且 0 < 合计 < target → `in_progress`；合计 0 且无有效区间、但有命中材料 → `unknown`；无命中材料 → `gap`。
- `detail`：`items`（每份材料裁剪后起止/天数/年数/是否持续中/是否裁剪）、`merged_intervals`、`total_days`、`missing_period_ids` 等。
- 示例：`2024-09-01 ~ 2025-08-31` 含首尾 365 天 → 1.00 年；两个连续聘期各 1 年 → 2.00 年；同一时段两个聘期重叠 → 1.00 年。

### 4.5 `distinct_years`：不同年度数

- 对 scope + filters 命中的材料，按 `year_fields` 顺序找第一个能解析出年份的字段；从值中提取 4 位年份 `(19|20)xx`，多个时按 `year_pick` 取 `first` 或 `last`；按去重后的年份集合计数。
- 判定：
  - 年份数 ≥ target → `met`；
  - 有命中材料但全部解析不出年份 → `unknown`（value=null）；
  - 年份数 < target 且部分材料解析不出年份 → `unknown`（value=已识别年份数）；
  - 否则 0 < 年份数 < target → `in_progress`；无命中材料 → `gap`。
- `detail`：`years`（排序后的年份列表）、`missing_year_ids`、`items`。
- 该类型只数“覆盖了几个不同年度”，不检查是否连续、也不直接检查某年度是否“不合格”。示例规则用两条配合覆盖常见“年度考核”口径：
  1. `distinct_years` + `field_equals: {fields.assessment_level: [优秀, 合格, 良好, 称职]}` 统计合格及以上年度数；
  2. `count` + `field_contains: {fields.assessment_level: [不合格]}` + `target: 0` 检查无不合格记录。
  （真实政策若要求“近 N 年连续合格”“必须优秀”等，请按学校文件另写条件或拆分规则。）

---

## 5. `filters`：材料过滤条件

`filters` 是映射。**不同键之间是“且”（AND）**；同一个键内部按下面说明。`any_of`/`all_of` 可嵌套（最多 6 层）。

| 键 | 取值 | 说明 |
| --- | --- | --- |
| `categories` | `["06"]` | 材料类别属于所列编号之一。 |
| `exclude_categories` | `["06"]` | 排除所列类别。 |
| `field_equals` | `{fields.author_rank: ["第一作者", "独著", "通讯作者"]}` | 每个字段都要等于所给值之一。值为列表时“任一匹配”；标量则精确匹配。比较时去首尾空白、忽略英文大小写；数字按数值比较；列表型字段（如 `tags`）任一元素匹配即可。 |
| `field_contains` | `{fields.position: ["班主任"]}` | 每个字段的文本都要包含所给关键词之一（子串、忽略大小写）。列表型字段任一元素包含即可。**注意**：`"不合格"` 包含 `"合格"`，用“合格”筛等次时请用 `field_equals`。 |
| `field_matches` | `{fields.author_order: ["^\\s*1\\s*(/\\s*\\d+\\s*)?$"]}` | 每个字段的文本都要匹配所给正则之一（`re.search`，忽略大小写）。YAML 双引号内反斜杠要写 `\\`。 |
| `field_present` | `["fields.hours"]` | 每个字段都要有非空值。 |
| `field_absent` | `["fields.assessment_level"]` | 每个字段都必须为空/缺失。 |
| `title_any` | `["论文"]` | 材料名称 `title` 包含任一关键词。 |
| `title_none` | `["教材", "专著"]` | 材料名称不包含任何关键词。 |
| `text_any` / `text_none` | `["班主任"]` | 在 `title`、原始/标准文件名、备注、项目组、标签、`fields` 全部文本中搜索（任一关键词）。 |
| `tags_any` | `["核心"]` | 标签中任一含有关键词（子串）。 |
| `tags_all` | `["第一作者"]` | 标签中每个关键词都能匹配到某个标签。 |
| `tags_none` | `["草稿"]` | 标签中不出现任何关键词。 |
| `amount_unit_in` | `["学时"]` | `amount_unit` 精确等于列表之一（忽略大小写和首尾空白）。 |
| `score_min` / `score_max` | 数字 | `score_or_amount` 必须存在且在闭区间 `[min, max]` 内。 |
| `include_ids` / `exclude_ids` | `[12, 15]` | 只包含 / 排除指定材料 id。 |
| `any_of` | 过滤条件列表 | 任一子条件整体成立即可（子条件内部仍是 AND）。 |
| `all_of` | 过滤条件列表 | 每个子条件都成立。 |

示例：只算“第一作者（含独著/通讯）且非教材专著”的论文：

```yaml
filters:
  categories: ["06"]
  title_none: ["教材", "专著", "著作", "编著", "译著"]
  any_of:
    - field_contains:
        fields.author_rank: ["第一作者", "独著", "通讯作者"]
    - field_matches:
        fields.author_order: ["^\\s*1\\s*(/\\s*\\d+\\s*)?$"]
```

### 5.1 字段路径

- 以 `fields.` 开头：读取材料 `fields` 扩展字段，如 `fields.author_rank`、`fields.author_order`、`fields.level`、`fields.position`、`fields.assessment_level`、`fields.assessment_year`、`fields.course_type`、`fields.performance_level`、`fields.academic_year`、`fields.total_hours`、`fields.hours`、`fields.role`、`fields.completion_status`、`fields.certificate_name` 等；可继续点号取嵌套（`fields.a.b`）。
- 其他顶层字段：`id`、`title`、`original_name`、`standard_name`、`category`、`effective_date`、`start_date`、`end_date`、`project_group`、`scenarios`、`claimed_records`、`score_or_amount`、`amount_unit`、`subject_name`、`notes`、`tags`、`source`、`stored_path`、`ownership`、`is_annual_claimed`、`filename`。
- 字段名与 `app/constants.py` 中各类别的 `field_keys`、`app/services/analyzer.py` 的本地规则/AI 输出字段保持一致（AI 提取有不确定性，缺字段时条件会判为 gap/unknown，请在体检报告中核对证据并补全材料字段）。

---

## 6. 体检报告结构（`evaluate_title_report` 返回值）

```text
{
  "rule": {id, name, version, updated_at, target_title, current_title, is_example,
           description, disclaimer, source_note, schema_version, path},
  "profile": {id, label, name, aliases, department, school, current_title,
              target_title, appointment_date, exclude_names},
  "as_of": "YYYY-MM-DD", "generated_at": "...",
  "material_count": N,
  "summary": {
      total, met, in_progress, gap, unknown,
      hard_total, hard_met, hard_in_progress, hard_gap, hard_unknown,
      soft_total, soft_met, soft_in_progress, soft_gap, soft_unknown,
      all_hard_met, overall: "met"|"in_progress"|"gap"|"unknown", overall_label,
      completion_rate, hard_completion_rate,
      blocking_ids: [硬性且未达标的条件 id], gap_ids, unknown_ids,
      status_counts: {met, in_progress, gap, unknown}
  },
  "groups": [{id, title, description, criteria_ids, met, total}],
  "criteria": [{
      id, title, type, type_label, group, group_title,
      severity, severity_label, description,
      target, unit, display_target,
      value, display_value, status, status_label,
      progress, gap, summary, note,
      evidence: [{material_id, title, category, category_name, effective_date,
                  start_date, end_date, period, value, value_text, role, note, ...}],
      evidence_total, evidence_truncated,
      matched_count, deduped_count, counted_count,
      scope: {resolved, since, until, categories, scenarios, candidate_count?, matched_count?, reason?},
      filters: {...},
      warnings: [...], detail: {...}
  }],
  "form_23": [...23 行...],
  "form_23_coverage": {covered, total: 23, missing_indexes},
  "warnings": [...]
}
```

- `overall` 判定顺序（只看 hard 条件；无 hard 时看全部）：任一 `gap` → `gap`；否则任一 `unknown` → `unknown`；否则任一 `in_progress` → `in_progress`；否则 `met`。soft 条件不影响 `overall`。
- `blocking_ids` = 所有 `severity=hard` 且 `status != met` 的条件 id（按条件顺序）。
- `evidence[].role`：`counted`（计入）、`duplicate`（去重未计）、`missing_value` / `missing_period` / `invalid_period` / `missing_year`（数据不足未计）。
- `evidence` 最多保留 500 条（`evidence_truncated` 标记，`evidence_total` 为完整条数）；`evidence` 条目给的是生成报告那一刻的材料摘要，体积小，便于界面直接展示。
- `form_23` 每行：`{index, title, category_codes, category_names, count, covered, status, status_label, materials}`；`status` 为 `covered`（有材料）/`missing`（暂无）；`materials` 按认定日期倒序。

`build_form_23_matrix(materials)` 单独调用时返回同样的 23 行列表（不依赖 `lib`，不做文件存在性检查）。

---

## 7. 最小可用示例

```yaml
schema_version: 1
id: my_school_lecturer
name: 本校讲师评审条件（2026 版）
version: "2026.1"
target_title: 讲师
current_title: 助教
is_example: false

scope:
  since: appointment
  until: as_of

groups:
  - id: basic
    title: 基本条件

criteria:
  - id: tenure_years
    title: 任现职年限
    type: tenure
    target: 2
    unit: 年
    severity: hard
    group: basic
    description: 任现职以来满 2 年。

  - id: papers
    title: 第一作者论文
    type: count
    target: 1
    unit: 篇
    severity: hard
    group: basic
    dedupe_by: project_group
    filters:
      categories: ["06"]
      title_none: ["教材", "专著", "著作"]
      any_of:
        - field_contains: {fields.author_rank: ["第一作者", "独著", "通讯作者"]}
        - field_matches: {fields.author_order: ["^\\s*1\\s*(/\\s*\\d+\\s*)?$"]}

  - id: student_work_years
    title: 班主任工作年限
    type: duration
    target: 1
    unit: 年
    severity: soft
    group: basic
    merge_overlaps: true
    filters:
      categories: ["10"]
      any_of:
        - field_contains: {fields.position: ["班主任"]}
        - title_any: ["班主任"]

  - id: annual_assessment_years
    title: 年度考核合格年度数
    type: distinct_years
    target: 2
    unit: 个年度
    severity: hard
    group: basic
    filters:
      categories: ["12"]
      field_equals:
        fields.assessment_level: ["优秀", "合格", "良好", "称职"]
    year_fields: ["fields.assessment_year", "effective_date", "start_date"]
    year_pick: first
```

> 上例仅为格式演示；请按学校正式文件替换内容。`is_example: false` 时 `disclaimer` / `source_note` 可不填，但仍建议填写来源与口径说明，便于日后核对。

---

## 8. 写法提示与已知边界

- **先看材料字段再定规则**：在「材料台账 / 材料详情」里确认 AI/人工填写的是 `fields.author_rank` 还是 `fields.author_order`、`fields.level` 的实际用词（如“核心期刊”“北大核心”“CSSCI”）。过滤词越具体，体检越可靠；宁可把条件写成 `unknown`，也不要因为过滤词写错而误判 gap/met。
- **去重口径**：01/02/03/08/09/10/11 类同一事项可能有多份材料（如证书+聘书+考核表），`count`/`duration` 默认按 `project_group` 去重（空则视为不同材料），并按需求设 `dedupe_by: title` 或 `none`；`sum` 默认不去重，请按需设置。多个文件之间没有 `project_group` 时，请归档时填写或在规则里换 `dedupe_by`。
- **`fields.level`、`fields.author_rank` 等是自由文本**：示例模板只覆盖常见写法；真实规则可选择 `field_contains` 多个同义词（任一命中）。
- **`filters.field_equals` 的“任一”语义**：如 `fields.assessment_level: ["优秀", "合格"]` 表示“优秀或合格”，不是“同时是优秀且合格”。
- **`duration` 只认顶层起止日期**；`fields.start_end` 这种文本不会自动解析。仅有开始日期的材料按“持续至统计截止日”估算并给出 warning；请补齐 `end_date` 以获得准确结果。
- **`tenure` 的年限按周年**，不是简单的“天数÷365”；“任现职满 2 年”在聘任两周年的当天即达标，差一天为 1.99 年。`duration` 则按含首尾天数÷365 向下保留两位折算（因此 9 月 1 日至次年 8 月 31 日恰为 1.00 年，364 天为 0.99 年）。
- **不编造**：体检只依据归档材料元数据；`unknown` 不等于不达标，`gap` 也不等于最终评审不通过。请结合学校对期刊级别、项目排名、成果认定等的正式口径人工复核。
- **规则文件可由系统保存**：`save_rule()` 会先校验再原子写入，重写后的 YAML 不再保留原注释；若你手工维护带注释的规则，请另存副本或在外部编辑器中修改，不要直接在系统里覆盖原稿。
- **示例规则免责声明**：`is_example: true` 的规则会在导出的 Excel（达标体检页顶部）、Word（标题下与说明区）、`export_title` 返回的 `warnings` 和 `report.warnings` 中出现“示例/非官方”的提示；请勿移除示例规则中的 `disclaimer`、`source_note` 或 `is_example` 后再把它当作真实政策使用。
