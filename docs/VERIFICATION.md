# 师材 · 验证报告

> 验证日期：2026-12-22（Asia/Shanghai）
> 环境：Windows 11，Python 3.12.14（项目 `.venv`），Streamlit 1.69.0，PyMuPDF 2.3，
> RapidOCR 1.4.4 / onnxruntime 1.32.0，openpyxl 3.1.5，python-docx 1.2.0。
> 所有验证使用临时/演示库或 `demo/` 副本，未用真实个人材料，未调用真实企业微信/AI 外网接口。

## 0. 界面重设计验证（frontend-design）

2026-12-22 晚，按已安装的 `frontend-design` 技能重做了整套界面：**「一卷在手」私人材料案卷**——
墨蓝布面书脊、冷灰绿案桌、宣白案卷纸、华文中宋卷首、行楷立卷人签名与朱砂「在案 / 待核」印章。
设计计划、色彩/字体/布局 token、与通用 AI 默认样式的对照及二次自检修改见 [`DESIGN.md`](DESIGN.md)。

- 用真实 Chrome 在 1500 / 1280 / 1024 / 820 / 430 px 宽度巡检工作台，`scrollWidth == innerWidth`，无横向溢出；
  820px 起页面列改为单列堆叠，430px 自动收起书脊并显示左上角展开按钮（`initial_sidebar_state="auto"`）。
- 全页（10 个主页面 + 设置 3 tab + 系统 4 tab + 收件箱 2 tab + 职称 3 视图）渲染无 `pageerror`、
  无 `</div>` / `<div class=` 泄漏；改用语义化 `h1/h2` 后返回按钮、表单与键盘可达性正常。
- 重设计后重新跑通演示链路：人工复核确认学生竞赛获奖证书（13/14 → 14/14）→ 年度导出 11 份并封存
  → 职称导出 23 份、23/23 项对照 → 年度/职称回执与 ZIP 生成；导出文件与内容结构（既有测试断言）未变。
- 同步清理了装饰性英文全大写 eyebrow / kicker、`·` 元信息串与 `→` 按钮后缀；原生控件主题改为
  朱砂 `primaryColor` + 案桌/宣白底；`docs/VERIFICATION.md` 末尾截图已全部用新界面重拍。
- 重设计过程中发现并修正：深色回执里 `.sc-pill.slate` 被后置样式覆盖成白底白字；移动端展开按钮因 header
  高度为 0 被裁切；`system.py` 文案批量替换时一处 f-string 引号破损（巡检立即发现，已修复并复测）。

## 1. 自动化测试

### 最终结果

| 命令 | 结果 |
| --- | --- |
| `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_tests.ps1`（Windows PowerShell 5.1 实际 .bat 路径） | **124 passed, 1 warning in 26.14s** |
| `.venv\Scripts\python.exe -X utf8 -m pytest -o addopts="" -q --no-header -p no:cacheprovider`（重设计后最终复跑） | **124 passed, 1 warning in 26.14s** |

唯一 warning 来自 FastAPI/Starlette `TestClient` 对 `httpx` 的第三方 `StarletteDeprecationWarning`，不是本项目代码问题。
完整输出见 [`artifacts/pytest_report.txt`](../artifacts/pytest_report.txt)（最终运行后写入）。

### 用例分布（124 条）

| 测试文件 | 用例数 | 覆盖范围 |
| --- | ---: | --- |
| `tests/test_core_archive_and_ledger.py` | 8 | 初始化/默认种子、画像 CRUD/切换、上传→识别→归档、MD5 去重、缺失日期/归属闸门、自动隔离与恢复、批量仅归档明确本人、封存/解除、改分类迁移重命名、回收站、总台账与超链接、公式/文件名安全 |
| `tests/test_core_analyzer_and_ai.py` | 20 | PDF/DOCX/XLSX 解析、真实 RapidOCR 图片、分类关键词、姓名/排除名单/空格拆名、日期与年度回退、本地字段与学时、JSON/提示注入边界、LLM HTTP Mock、错误脱敏、AI 与本地冲突保守降级、失败回退 |
| `tests/test_rules.py` | 44 | 规则校验/保存/发现、幂等校验、5 种条件类型、全部过滤运算符、去重/相邻区间合并/按周年向下取整、缺日期 unknown、警告、23 项映射、性态与边界 |
| `tests/test_export.py` | 12 | 年度/职称热路径、命名 `file_prefix`、历史版本不覆盖、Excel 5/2 sheet 内容与超链接、Word 表格与章节、ZIP、公式注入、归档缺失/越权/已封存/区间校验、AI 成功/失败/未配置回退、示例规则标注、0 材料职称包 |
| `tests/test_scanner.py` | 26 | 白/黑名单、库内剪枝、默认跳过目录、扩展/大小/时间、MD5（同任务/已归档/历史）、增量/全量、文件名命中、真实 OCR 盲盒、AI 预算/降级、排除名单隔离（复制/丢弃）、不移动原件、取消、并发、孤儿回收、真实 worker 子进程、Cron 周日语义/时区/刷新、runtime 启停/幂等/watcher、收件箱 sweep/watchdog/幂等/自动隔离/错误重试 |
| `tests/test_inbox_wecom.py` | 14 | 企业微信 SHA1 验签、AES-CBC/PKCS#7 协议布局、加解密、XML、文件/图片消息全链路（MockTransport）、主动通知 best-effort、固定 `success` 响应、server `/healthz`/GET/POST/错误分支、心跳、FastAPI TestClient |

### 测试方式与边界

- 临时材料库由 `tests/conftest.py` 创建在 pytest `tmp_path`；不读写 `D:\个人业绩与职称材料库`。
- 默认设置 `MATERIAL_HUB_DISABLE_RUNTIME=1` 防止测试遗留后台服务；相关 runtime 用例自行控制启停。
- 大模型调用用 `httpx.MockTransport` 与 fake 对象，不产生外部费用；企业微信网络调用用 `httpx.MockTransport`，**未连接真实企业微信账号**。
- 真实 OCR 用例会生成中文图片并跑 RapidOCR（当前环境可用，未跳过）。

## 2. 浏览器端到端验证（Playwright + 真实 Chrome）

在 `demo/个人业绩与职称材料库` 的独立副本（`_scratch/e2e_lib`，验证后清理）上运行真实 Streamlit 服务；
除下述操作外无手工改数据库。

| # | 操作 | 实际结果 |
| ---: | --- | --- |
| 1 | 启动带后台运行时的服务，打开工作台 | 无 `pageerror`；显示 22 份归档、10 项可申报、2 条待复核（历史盘候选）、1 份隔离；watcher 运行中心跳更新 |
| 2 | 人工复核 → 选中「指导学生技能大赛获奖证书.pdf」→ 确认归档 | 1 秒内出现「已确认归档」；文件进入 `09_指导学生竞赛/2026-05-20_指导学生技能大赛获奖证书.pdf`；待复核 2 → 1；职称达标 13/14 → **14/14**（硬性 11/11 全达标）；总台账同步 |
| 3 | 年度业绩 2026 → 一键导出年度材料包（默认全选、自动封存） | 1 秒内生成结果卡与成功提示；导出 11 份；写入 11 条 `2026年度业绩已报`，加上原有跨年合同共 12 项已封存；可在申报列表归 0（防重复）；总台账同步 |
| 4 | 核对年度包文件名 | `2026年度业绩包/` 含 `2026年度个人业绩汇总表.xlsx`、`2026年度佐证材料打包/`（12 个子目录、11 个独立序号副本）、`2026年度个人工作总结_AI初稿.docx`；同级 `2026年度业绩包.zip`（220,892 B） |
| 5 | 职称评聘 → 一键导出职称申报包 | 1 秒内生成结果卡并成功提示 23 份；年度封存状态未改变；职称达标仍 14/14；23/23 项评聘栏目覆盖；生成 `职称申报包_讲师评审条件（示例模板）/`（五表 xlsx、12类佐证、述职 docx、zip 263,283 B）；明确显示「示例规则 / 非官方政策」 |
| 6 | 历史盘漏斗 → 立即扫描一遍（增量） | 作业 #2 完成；`scanned=4, eligible=0, skipped_unchanged=2, skipped_archived=1, skipped_quarantined=1, errors=0`；未重复入队/隔离；作业历史保留 #1/#2 |
| 7 | 向 E2E 副本的 `00_待分类收件箱` 投放 txt 证书 | 服务运行中 watcher 在 5 秒内自动处理，生成 `pending`（来源 inbox，本人，分类 08）；收件箱原件保留；在收件箱页与复核台均显示；总待复核 2 |
| 8 | 画像与规则 → 给别名追加「书言」→ 保存当前画像 | 显示「已保存画像：林书言 / 完整度 5/5」；DB 中 `aliases=['林老师','书言']` |
| 9 | 职称评聘 → 编辑 / 查看规则 | 自动切到设置页「评审规则」tabs（`aria-selected=true`）、选中 `lecturer_criteria.yaml` 并出现定位提示 |
| 10 | 打开系统、关于、备份安全、收件箱的企微 tab、23 项对照视图等 | 全部渲染无异常、无 console/page error、无泄漏的 HTML 标签；系统页显示 watcher 心跳在线；企业微信密钥输入框不显示已存明文 |

### 运行时/服务验证（独立于页面）

- `runtime.ensure_runtime` 启动 APScheduler + InboxWatcher：scheduler/inbox 状态 `running=True`；关闭时 `started=False`、`running=False`；
- 投放测试证书到收件箱 2 秒内被 watcher 处理为 `pending`，`inbox_seen` 记录写入；
- 历史盘首次全量：`scanned=4, eligible=3, filename_hits=2, ocr_attempted=1, ocr_hits=1, candidates=3, review_created=2, quarantined=1`；排除姓名 PDF 隔离、盲盒 JPG 经 RapidOCR 命中、未达大小阈值 txt 跳过；
- 企微回调服务 `create_app`/TestClient 健康检查与签名加解密用例见测试 14 条；**未开真实公网回调**。

### 导出产物内容抽检

对 `artifacts/example_exports/` 中实际导出文件（及临时副本）用 openpyxl/python-docx 重新打开：

- 年度汇总表：`业绩汇总`（分类统计与量化原值汇总）和 `业绩明细`（行数=材料数、相对超链接、序号与副本一致）；
- 年度工作总结：7 个正文章节 + 附表，约 50 段、3 张表；明确标注“初稿请本人核实修改”；
- 职称总台账：5 个 sheet `23项对照`、`达标体检`、`分类统计`、`材料台账`、`使用说明`；示例规则提示出现在体检页、使用说明与 Word 中；
- 述职初稿：9 章 + 附表，含规则版本/非官方声明、个人基本情况、达标情况与材料清单；
- 证副本：文件可读、文件名含全局序号与标准日期前缀；压缩包可解压且内容与目录一致；
- 公式注入测试：以 `= + - @` 开头的文本重载后仍为字符串而非公式（`test_export.py` 覆盖）。

## 3. 关键缺陷修复记录

验证过程中真实发现并修复的问题（均已进入最终测试）：

1. 年度文件名曾出现 `2026年度业绩个人业绩汇总表.xlsx`（“业绩业绩”）；改为 `file_prefix` 前缀（2026年度…），目录仍为 `2026年度业绩包`。
2. 年度/职称结果卡与条件卡在条件文本为空时产生空白行，Streamlit Markdown 把缩进的 `</div>` 误渲染成代码块；统一压缩空白行并加入页面 `leaks` 检查。
3. 规则引擎 `title_any/text_any/tags_any` 曾错误按 AND 处理，改为 OR；`duration` 相邻区间未合并 → 已合并；`tenure/duration` 按周年向下保留两位，避免差一天四舍五入到达标；规则校验幂等化。
4. `validate_rule` 不幂等导致“校验再保存”二次校验失败；已修复并测试。
5. Windows PowerShell 5.1 会把无 BOM UTF-8 的 `.ps1` 中文字符串解析失败；所有脚本转为 UTF-8 BOM，并用 PS5.1 实际跑通 `run_tests.ps1`（124 passed）。
6. 设置页 tabs 在保存/校验 rerun 后跳回第一项；改用带 key/on_change 的 tabs，并实现从职称页跨页定位规则。
7. 测试发现 `review_counts` 未计入扫描隔离；补充 `list_scan_quarantined`/`restore_scan_quarantined`，首页/复核页隔离数与恢复入口完整。
8. `settings.DEFAULT_AI_SETTINGS.vision_model` 采用 `None` 表示跟随服务商预置，修复首次打开系统页视觉模型显示“未配置”的体验问题。
9. 界面重设计：深色导出回执中 `slate` 胶囊被后置 `.sc-pill.slate` 的浅底覆盖（白底白字）；`initial_sidebar_state="auto"` 下移动端展开按钮又受隐藏 header 影响被裁切。两处均已在最终截图中复验正常。

## 4. 最终截图

全部位于 [`artifacts/screenshots/`](../artifacts/screenshots/)：

| 文件 | 内容 |
| --- | --- |
| `00_production_first_run.png` | 默认正式库（D:\）首次启动：墨蓝书脊、案卷封面、待立卷印章、三步引导 |
| `01_dashboard.png` | 演示版工作台：封面与在案/待核印章、总账条、最近入档、十二类底库、案卷记录、继续整理 |
| `02_intake.png` | 智能归档上传页：步骤带、上传区与识别引擎纸页 |
| `03_review.png` | 人工复核台：待复核卷目、缩略图、AI 建议摘要与修订表单 |
| `04_annual.png` | 年度业绩（导出前 10 项可申报 / 1 项已封存、总账条、可申报清单） |
| `05_title.png` | 职称评聘初始体检（13/14，示例规则提示、缺口项、条件色线） |
| `05b_title_23_matrix.png` | 23 项评聘表对照 |
| `06_library.png` | 材料底库列表与详情 |
| `07_funnel.png` | 历史盘漏斗：总账条、三层漏斗、安全边界、漏斗配置 |
| `08_inbox.png` | 本地收件箱（watcher 正在运行与心跳） |
| `08b_inbox_wecom.png` | 企业微信自动回调配置与四步引导 |
| `09_settings.png` | 申报人画像设置：纸签与画像表单 |
| `09b_settings_rules.png` | 评审规则编辑、示例声明与规则类型速查 |
| `09c_settings_storage.png` | 存储路径与百度网盘备份引导（已定位本机客户端） |
| `10_system.png` | AI 配置与当前生效状态 |
| `10b_system_diagnostics.png` | 系统诊断与运行时心跳 |
| `11_annual_export_result.png` | 年度导出成功：深墨蓝回执、11 份、已封存、印章标签与实际路径 |
| `12_title_export_result.png` | 职称导出成功：23 份、14/14、示例规则 / 非官方政策标注 |
| `13_mobile_home.png` | 430px 移动宽度：书脊自动收起、左上角展开按钮、封面与总账条单列 |

截图巡检脚本：[`scripts/capture_screenshots.py`](../scripts/capture_screenshots.py)（只读渲染；结果检查无缺字/无泄漏 HTML）。

## 5. 示例导出物

[`artifacts/example_exports/`](../artifacts/example_exports/) 保留了一套由演示库实际导出的文件
（人物与材料均为虚构）：

- `2026年度业绩包/` 与 `2026年度业绩包.zip`（11 份佐证）
- `职称申报包_讲师评审条件（示例模板）/` 与同名 ZIP（23 份佐证）

> 该示例使用归档学生竞赛候选后的演示库（职称 14/14 达标）；`demo/` 本身已重置为初始状态
> （2 条待复核，供您亲自体验复核→达标→导出）。

## 6. 尚未“在线”验证 / 需要人工确认的外部环节

| 项目 | 已完成的验证 | 未完成/需人工确认 |
| --- | --- | --- |
| 大模型服务 | OpenAI 兼容请求结构、视觉 data URL、鉴权/限流/超时异常、脱敏、JSON 解析、安全融合、降级回退（Mock/单元测试） | 没有真实 API Key，未对通义/智谱/DeepSeek 发起计费调用；各账号可用模型名与额度需您配置后点「测试连接」确认 |
| 企业微信 | SHA1 签名、AES-CBC 布局、加解密、XML、文件/图片处理、主动消息（Mock）、FastAPI 回调/健康/心跳 | 未注册真实企业微信主体、未配置可信 IP / 公网 HTTPS / cpolar/frp，未完成真实微信消息联调 |
| 百度网盘 | 本地库目录自包含、路径/引导/安全提示、与客户端同步要求文档化 | 未控制您的百度账号；需在官方 PC 客户端手动绑定根目录（见 WECOM_AND_BACKUP.md） |
| 真实个人材料 | 用三位同事的 PDF 仅验证了姓名/排除规则思路并已列入默认排除名单，**未入库、未上传**；其余均为虚构演示数据 | 请填写真实本人画像；如您愿意，可先拿 1–2 份真材料在复核台试跑 |
| 旧版 Office | 明确提示并提供转换指引 | `.doc/.xls` 不解析，需人工另存为 `.docx/.xlsx` |
| AI 润色后的文稿 | 模板完整生成 + Mock 成功/失败/数字守卫测试 | 真实模型的文风与语义需有 Key 后人工抽检（提示已要求不改表格/不编造） |

## 7. 复现命令

```powershell
cd <项目根目录>

# 自动化测试（PS5.1）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_tests.ps1

# 重建并启动演示版（8502，后台运行时开启）
.\scripts\reset_demo.ps1
.\scripts\run_demo.ps1 -NoBrowser

# 另开终端：只读巡检并重拍最终截图（需 8502 在运行）
.\.venv\Scripts\python.exe -X utf8 .\scripts\capture_screenshots.py
```

> 浏览器端到端操作（复核→年度导出→职称导出→投递收件箱）会修改材料库；本次在独立副本上完成，
> 并在示例导出后把演示库重置回初始状态。若需复现全链路，请在副本或重置后的演示库上执行。

## 8. Impeccable 设计评审后的优化复核（2026-12-23）

- 评审：`/impeccable` 双评估（设计评审 + 检测器/浏览器证据），初始 **24/40（Acceptable）**，
  25 项发现（P0 0 / P1 6 / P2 16 / P3 3）。快照：`.impeccable/critique/2026-12-23T07-29-27Z__app-ui.md`。
  本轮按用户选择执行 **P1 + P2（F1–F22）**，保留「一卷在手」案卷视觉，仅做精修；P3（F23–F25）留待下一轮。
- 自动化：`.venv\Scripts\python.exe -m pytest -q` → **124 passed**。
- 浏览器：10 个页面逐页加载，无 `pageerror`、无控制台错误、无「页面暂时无法显示」；
  `html lang=zh-CN`，每页标题正确，10 卷目分三组，刷新后保留 `?page=`（年度/职称视图也会写入 query）。
- 重点复核：主页 6 个主操作按钮键盘焦点均为 2px 朱砂 outline、按钮高度 44px；当前主操作仅 1 个；
  title 首屏为「硬性条件 11/11 已全部达标 · 可申报」，参考条件 2/3 单列且缺口为琥珀；年度封存默认不勾选；
  年度/材料底库/职称/漏斗四类窄屏表格改卡片；390px 复核页有吸底操作条（高约 59px）和跳转链接；
  材料底库批量追加标签在演示副本上端到端通过（22 份、无报错）；帮助图标/移除标签不少于 24×24。
- `impeccable detect`（改后）：源码 14 个文件 = 10 条，均为已豁免的 `side-tab`（9）/ 格纸底（1）；
  桌面 6 页 = 77 条（64 warning + 13 advisory；此前 11 次渲染扫描为 549 条），移动 4 页 = 45 条；
  **`low-contrast`、`undersized-ui-text`、`tiny-text` 均为 0**；其余为 intentionally 的 `side-tab`、纸纹/格纸/硬边影、
  `hover-layout-shift`（Skip link）与 `cramped-padding`（2–3，主内容页）。
- 截图：`scripts/capture_screenshots.py` 已按新文案/选择器更新并重拍 16 张（`artifacts/screenshots/`，
  `capture_report.json` 的 missing/leaks 全为空）。旧的 `00_production_first_run.png` 未重拍：当前正式库已有画像，
  不再是最初空库状态。
- 范围边界：本轮未重新执行真实导出/确认/删除流程（回执图沿用之前的真实导出）；未做真实屏幕阅读器或 axe 扫描；
  设置/系统页保留既有 tabs 分区，没有继续扩成更多页面；F16 的主因（漏斗 5,604px → 3,541px）已解决。
- 发布整理（2026-12-23）：移除根目录真实 PDF 并加入 `.gitignore`；`app/bootstrap.py`、`scripts/seed_demo.py`、测试、README / 用户指南与 `code_artifact.md` 中的示例姓名统一替换为虚构姓名并重置演示库；补上 MIT `LICENSE`，README 重写为发布版。修复 `run_demo.ps1` / `start.ps1`：始终 `--server.headless true` 避免 Streamlit 首次邮箱提示阻塞，健康检查通过后自动开浏览器，重复启动幂等；`启动演示版.bat` 实测可启动并访问 8502。替换 `st.components.v1.html` 为 `st.iframe`，移除弃用告警。
