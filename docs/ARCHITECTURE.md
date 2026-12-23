# 师材 · 实现架构与数据设计

> 本文档说明 `code_artifact.md` 的方案如何落到当前可运行代码。功能使用说明见
> [用户指南](USER_GUIDE.md)，验证记录见 [验证报告](VERIFICATION.md)。

## 1. 总体分层

```text
输入层     Streamlit 上传 / 历史盘扫描 / 00_待分类收件箱 / 企业微信回调
              │
控制层     画像（多 Profile）/ 漏斗配置 / 运行调度 / 评审规则 YAML / AI 配置
              │
处理层     解析提取器 → RapidOCR → 本地规则或大模型 → 主体归属判定 → 人工复核台
              │
数据层     SQLite materials_index.db + 12 类本地底库 + 隔离区 + 全量总台账.xlsx
              │
视图层     年度业绩（自由区间 + 防重复封存） / 职称评聘（全周期 + 达标体检）
              │
导出层     年度申报包 / 职称申报包（Excel + 12 类佐证副本 + Word 初稿 + ZIP）
```

所有模块均为本地 Python 包 `app/`，没有前端构建步骤。Streamlit 仅作为离线管理的本机窗口；
数据不依赖任何远程数据库或账号。

## 2. 代码地图

| 模块 | 职责 |
| --- | --- |
| `app.py` | 启动入口：`streamlit run app.py` 或直接 `python app.py`（自动使用 `.venv` 启动） |
| `app/config.py`、`app/bootstrap.py` | 材料库路径解析、12 类目录初始化、默认画像/规则/总台账种子 |
| `app/constants.py` | 12 类底库、23 项评聘表栏目、场景、关键词、字段约定 |
| `app/db.py`、`app/models.py` | SQLite 结构、连接/事务、领域数据对象 |
| `app/services/profiles.py`、`settings.py` | 多画像 CRUD / 切换；非敏感设置与本地 secrets 分离存储 |
| `app/services/extractors.py`、`ocr.py` | PyMuPDF / python-docx / openpyxl / TXT 解析；扫描 PDF 渲染；RapidOCR 本地 OCR；缩略图 |
| `app/services/ai.py` | OpenAI 兼容的文本/多模态调用；JSON 解析；错误脱敏；连通性测试 |
| `app/services/analyzer.py` | 离线规则分类、姓名主体判定、日期/量化/字段抽取；大模型输出校验与保守融合 |
| `app/services/review.py` | 上传/收件箱/扫描入复核台、MD5 去重、自动隔离、扫描隔离恢复 |
| `app/services/archive.py` | 人工确认复制归档、隔离/拒绝、修订迁移、移入回收站、年度封存/解除 |
| `app/services/ledger.py` | 原子重建 `全量业绩总台账(自动同步).xlsx`，含本地超链接 |
| `app/services/rules.py` | 规则 YAML 校验/保存、14 项示例条件求值、23 项对照矩阵 |
| `app/services/summary.py`、`exporter.py` | 年度总结/述职模板与 AI 润色、Excel/Word/ZIP 原子导出与历史版本 |
| `app/services/scanner.py`、`worker.py` | 三层漏斗、增量状态、隔离、扫描作业；独立 worker 子进程 |
| `app/services/scheduler.py`、`runtime.py` | APScheduler Cron 调度、心跳、后台运行时幂等启停 |
| `app/services/inbox.py` | watchdog 收件箱监听 + 启动 sweep + 轮询兜底；防抖与幂等 |
| `app/services/wecom.py`、`wecom_server.py` | 企业微信 SHA1 验签、AES-CBC 加解密、媒体拉取、回调服务 |
| `app/ui/` | 视觉主题、组件、导航与 10 个功能页面 |

## 3. SQLite 核心数据模型

数据库文件固定为 `<材料库>/materials_index.db`，当前 `PRAGMA user_version = 1`。

| 表 | 关键字段与用途 |
| --- | --- |
| `profiles` | 多申报人画像：姓名、别名、学院/学校、排除名单、现/拟申报职称、聘任日期、是否当前。 |
| `settings` | 非敏感配置（AI 模型/地址、漏斗规则、调度、收件箱开关、企微公开字段）以 JSON 保存。 |
| `materials` | 唯一已归档材料；`file_md5 UNIQUE`；`category`、标题、标准文件名、相对归档路径、认定日/起止日、项目组、场景、`claimed_records`、量化指标、`fields` JSON、归属依据、来源等。 |
| `review_items` | 复核队列与审计：来源（upload/inbox/wecom/scan）、暂存/原始/隔离路径、完整 AI 建议 `proposal` JSON、归属、置信度、状态、归档材料 ID；部分唯一索引保证同 MD5 仅一个 pending。 |
| `scan_jobs` | 扫描作业状态、阶段、进度（0..1）、统计 JSON、错误、触发方式、PID、时间。 |
| `scanned_files` | 按绝对路径规范化 key 记录 MD5、size、mtime_ns、决策（review/archived/rejected/quarantined/filtered/no_match/error）。用于增量与防重复。 |
| `inbox_seen` | 收件箱路径幂等状态（size+mtime+review_id）。 |
| `events` | 最近动态：归档、更新、封存、隔离、扫描、配置等。 |
| `runtime_heartbeats` | `scheduler` / `inbox` / `wecom` 心跳与 PID。 |

`config/secrets.yaml` 和数据库严格分离：AI API Key、企业微信 Token/AES Key/Secret 只保存于
`MATERIAL_HUB_CONFIG_DIR`（默认项目 `config/`），**不在材料库内**，因此不会随百度网盘同步。

## 4. 核心流程

### 4.1 上传 → 识别 → 人工复核 → 归档

1. `review.submit_upload` 先校验扩展名/大小、计算 MD5，并查重：已归档则直接返回重复，不重复落盘。
2. 原始字节写入 `_staging/`；由 `extractors.extract_content` 生成 `DocumentContent`：正文、OCR 文本、
   页面图像（最多 2 页）、首页缩略图。
3. `analyzer.analyze_content` 先做本地规则基线，再在启用大模型时请求结构化 JSON，最后保守融合：
   - 本地判「非本人」而模型判「本人」→ 降级为 `uncertain`；
   - 本地判「本人」而模型判「非本人」→ 降级为 `uncertain`；
   - 模型失败/超时/JSON 无效 → 自动回退本地规则，并记录 `parser.ai_error`。
   这样不会因为单次模型误判把他人材料归入本人，也不会丢失可用的本地建议。
4. 复核台逐条展示缩略图、原始文件名、建议分类、主体、日期、归属依据、正文摘录、结构化字段。
   人工可以修订任意字段、选择场景；只有显式选「本人」+ 有效日期才能归档。
5. `archive.archive_review` 复制（`shutil.copy2`）到 `<类别目录>/YYYY-MM-DD_标准名称.ext`，
   校验复制后 hash，写入 `materials`，更新复核记录，最后同步总台账。**原始扫描/收件箱文件始终不移动。**
6. 明确属于他人且置信度 ≥ 0.65 的上传/收件箱文件自动复制进 `_隔离区_非本人或待确认材料/`；
   历史盘扫描中由扫描器执行同样隔离，扫描原件保留原位，可恢复复核。

### 4.2 历史盘三层漏斗

| 层 | 执行 | 关键行为 |
| --- | --- | --- |
| 第 1 层 | 文件遍历 + 规则过滤 | 白名单目录、黑名单前缀、默认跳过 `venv/.git/node_modules/__pycache__` 等；格式、30 KB–100 MB、修改日期；MD5 与已归档/待复核/已拒绝/已隔离去重；增量模式跳过同路径同 size+mtime。 |
| 第 2 层 | 零 API 初筛 | 文件名命中职称关键词直接入候选；否则对首页文字提取（扫描件/图片走 RapidOCR）并匹配强特征词（如“特发此证”“学时”“聘任”“结题”）。未命中只记录 `no_match`，不调用大模型。 |
| 第 3 层 | 识别与主体隔离 | 对候选调用与上传相同的 analyzer（可选大模型，受 `max_ai_candidates` 预算限制）；明确非本人只隔离、不写底库；本人/待确认进入 `review_items`（`source_type='scan'`），待人工在复核台确认后才复制。 |

白名单之外不遍历；默认跳过系统/依赖目录；扫描只读原件。取消在任务检查点生效，任务状态最终落在
`cancelled/completed/failed`，不会永久停留在 running。手工触发由 `app.worker scan --job-id` 子进程执行，
所以关闭页面后扫描仍可继续；进度和统计实时写入数据库。

### 4.3 双模式视图与防呆

- **年度业绩**：`materials.annual_view(lib, start, end)` 选中带「年度业绩」且材料周期与 `[start,end]`
  有交集（含端点）的记录；`claimed_records` 中出现“已报”的进入已锁定集合，不参与可申报与导出。
  支持自然年、学年（9.1–次年 8.31）和自定义日期/名称。导出成功后默认写入
  `{period_label}已报`；职称视图完全忽略该锁。
- **职称评聘**：`materials.title_materials` 返回带「职称评聘」的全部材料，年度封存只展示、不屏蔽。
  规则引擎按每条条件的 `scope`（默认任现职以来）、类别/字段筛选、去重与时间计算得出
  `met / in_progress / gap / unknown`，另生成“评聘表 23 项对照”。
- **唯一底库**：视图只读同一份 `materials`；不存在按年度/职称复制的第二套材料目录。

### 4.4 导出

- 年度包：`99_一键导出申报包/{period_label}包/`，包含
  `{file_prefix}个人业绩汇总表.xlsx`、`{file_prefix}佐证材料打包/`（12 类子目录 + 全局序号文件名）、
  `{file_prefix}个人工作总结_AI初稿.docx`，以及同级 ZIP。`file_prefix` 为 `period_label` 去掉末尾“业绩”，
  例如 `2026年度业绩` → 目录 `2026年度业绩包`、文件 `2026年度个人业绩汇总表.xlsx`。
- 职称包：`99_一键导出申报包/职称申报包_{规则名}/`，包含
  `职称申报总台账.xlsx`（23项对照 / 达标体检 / 分类统计 / 材料台账 / 使用说明）、
  `12类佐证材料/`、`本人述职_AI初稿.docx`、ZIP。
- 导出先在临时目录构建，成功后原子发布；重名自动 `_2`、`_3`…，旧版本保留，不覆盖。
- 文档数据全部来自已归档材料；“模板起草”和“大模型润色”均不会编造材料来源。示例规则在 Excel、Word、
  页面结果中显著标注「示例规则 · 非官方政策」。
- Excel 文本通过安全写入，避免以 `= + - @` 开头的文件名被当公式执行；超链接指向导出的佐证副本或本地归档原件。

### 4.5 后台运行时

- `runtime.ensure_runtime(lib)` 在 Streamlit 进程内幂等启动 APScheduler 与收件箱 watcher（环境变量
  `MATERIAL_HUB_DISABLE_RUNTIME=1` 可禁用，供测试/自动化使用）。
- 调度器每 20 秒同步数据库配置；按 `schedule_cron`（Asia/Shanghai）到点触发扫描，若已有活动任务则跳过。
  界面保存调度后会调用 `refresh_scheduler` 立即生效。
- 收件箱 watcher 使用 watchdog 监听，防抖等待文件大小/mtime 稳定；启动时先 sweep 现有文件；
  轮询兜底防止网络盘/事件丢失。收件箱原始文件保留，处理快照在 `_staging`，复核后归档。
- 企业微信 HTTP 服务独立运行于 127.0.0.1:8787（`scripts/start_wecom.ps1`），通过 `runtime_heartbeats`
  在系统页显示在线状态。公网入口需自行用 cpolar/frp 等映射并保证签名校验。

## 5. 主体隔离与安全边界

- **路径隔离**：白名单 + 黑名单（目录前缀、规范化路径）；自动忽略材料库自身、隔离区、暂存区与导出区；
  默认跳过系统/依赖目录；不跟随目录联接。漏斗配置由用户在本机主动设置。
- **主体隔离**：姓名/别名/排除名单 + 正文/OCR/文件名 + 可选模型证据；保守降级策略见 4.1；
  非本人/待确认材料不进入 12 类底库、总台账与任何申报视图。
- **人工闸门**：任何识别结果都不会直接写入永久底库；必须人工在复核台确认归属与字段。
- **公式注入防护**：导出 Excel 文本强制文本类型；Word 为纯文本内容。
- **密钥保护**：不写入材料库/数据库/日志；API 错误信息会遮掉 `sk-` 等密钥片段；界面不回显已存密钥。
- **非安全哈希说明**：MD5 仅用于内容去重（`usedforsecurity=False`），不作为完整性或身份安全依据。
- **隐私外发**：未启用 AI 时完全离线（RapidOCR 本地运行）；启用后仅向用户配置的接口发送待识别
  材料的正文/首页图像或总结摘要，不主动上传其他材料。使用前请确认单位与模型服务商的数据合规要求。

## 6. 边界与设计取舍

- 不把真实学校评审政策写入默认规则：随附 YAML 明确为示例模板，须用户按本校文件校准。
- 百度网盘同步依赖官方 PC 客户端账号与设置，程序只提供目录/引导/检查，不模拟登录或调用非官方 API。
- 旧版 `.doc/.xls` 不做二进制逆向解析，需在 Office 中另存为 `.docx/.xlsx`；本机 Office 可用时人工转换。
- 不进行多用户并发/服务端权限控制：这是单机 Local-First 工具，Streamlit 默认仅在本机使用。
  若把界面暴露到公网，请自行在反向代理增加认证与 TLS。
- 不自动删除扫描原件或收件箱原始文件；“移入回收站”只移动由系统管理的归档副本。
