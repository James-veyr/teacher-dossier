# 企业微信联动、本地收件箱与百度网盘备份

## 1. 本地收件箱（推荐：零运维、零封号风险）

这是默认即可使用的微信文件传递方式，也是当前唯一不依赖外部账号/内网穿透的方案。

### 使用步骤

1. 启动「师材」主程序（`启动师材.bat` 或 `scripts/start.ps1`）。默认会启动收件箱 watcher。
2. 在手机微信把要归档的文件发给“文件传输助手”，在电脑微信中保存到：
   `D:\个人业绩与职称材料库\00_待分类收件箱\`
   （若修改了材料库路径，以实际路径为准；页面「收件箱与微信」可一键打开该目录）。
3. 收件箱页刷新状态：watchdog 会等待文件写入稳定（大小与修改时间不再变化）后自动处理；
   也可以点击「立即检查收件箱」强制 sweep。
4. 文件会先复制到 `_staging` 快照，再解析/OCR/归属判定，随后出现在「人工复核台」，来源显示「本地收件箱」。
5. 在复核台确认归属、分类与日期后，系统复制到 12 类标准底库；**收件箱里的原始文件不会被移动或删除**。

### 支持与限制

- 支持 `.pdf`、`.jpg/.jpeg/.png/.bmp/.tif/.tiff/.webp`、`.docx`、`.xlsx/.xlsm`、`.txt/.md`。
- 旧版 `.doc/.xls` 请先在 Word/Excel 中另存为 `.docx/.xlsx`。
- 同一路径且 size/mtime 未变的文件不会重复处理；相同 MD5 已在底库或待复核时自动去重。
- 可以通过 `MATERIAL_HUB_HOME` 或 `config/app.yaml` 调整材料库根目录。
- 关闭主程序后 watcher 停止；下次启动时会 sweep 收件箱中尚未处理过的文件。

## 2. 企业微信自建应用 + 微信插件（可选）

> 该通道需要您自行注册企业微信、创建自建应用并具备可被公网访问的 HTTPS 回调地址。
> 仓库已提供协议实现、配置页与测试，但**没有在本次开发中连接真实企业微信账号做线上联调**；
> 请按以下步骤完成部署并先用测试应用验证。

### 2.1 企业微信侧

1. 注册企业微信（可用个人主体），在管理后台「应用管理」创建自建应用，例如「师材归档助手」。
2. 记录 `corp_id`、应用 `agent_id`、应用 `corp_secret`；在「我的企业 → 微信插件」中启用微信插件并扫码关注，
   这样可直接在个人微信中给应用发图片/文件。
3. 在应用「接收消息 → 设置 API 接收」中获取或自定义 `Token`、`EncodingAESKey`（43 位），
   将回调 URL 暂设为占位 HTTPS 地址（下一步用内网穿透后回填）。
4. 配置可信 IP（若后台要求），允许运行 Uvicorn 的出口 IP。

### 2.2 本机启动回调服务

```powershell
cd <项目根目录>
.\scripts\start_wecom.ps1                        # 默认 127.0.0.1:8787
# 等价于：
.\.venv\Scripts\python.exe -m app.services.wecom_server --host 127.0.0.1 --port 8787
```

在「收件箱与微信 → 企业微信自动回调」填写：

- `corp_id`、`agent_id`、`corp_secret`、`token`、`encoding_aes_key`；
- 启用开关（启用前请保存完整）；
- 回调地址：填穿透后的公网地址，例如 `https://your-tunnel.example.com/api/wecom/callback`
  （本机回调路径固定为 `/api/wecom/callback`；主程序页面只是展示，企业微信实际请求的是公网映射到 8787 的地址）。

保存后，密钥仅写入 `config/secrets.yaml`（或 `MATERIAL_HUB_CONFIG_DIR` 指向的目录），不进入材料库，
界面只显示“已配置”，不回显明文。

### 2.3 内网穿透

任选一种工具，把本机 8787 映射到一个 HTTPS 域名，例如：

```text
cpolar http 8787
# 或 frp: local_port = 8787, custom_domains = your-domain.example.com
```

最终在企微后台和页面填写的 URL 都应是公网 HTTPS 地址，并指向本机 8787 的 `/api/wecom/callback`。
不要把 8787 无认证地暴露给非企微来源；服务本身会做签名校验。

### 2.4 协议处理

- `GET /api/wecom/callback`：对 `msg_signature`（或兼容 `signature`）、`timestamp`、`nonce`、`echostr`
  做 SHA1 排序签名校验，AES-CBC/PKCS#7 解密后返回明文（企业微信保存回调配置时调用）。
- `POST /api/wecom/callback`：解析外层 XML 的 `<Encrypt>`，验签解密内层消息；支持 `image`、`file` 消息：
  1. 先用 `corp_id + corp_secret` 获取 `access_token`（缓存）；
  2. 用 `MediaId` 下载媒体文件，保存到 `00_待分类收件箱/`（文件名安全化）；
  3. 触发与本地收件箱相同的处理流程，生成 `source_type='wecom'` 的待复核项；
  4. 最佳努力调用主动消息接口回复“已收到，已进入人工复核台”。
  - 为避免企业微信 5 秒超时，媒体下载/识别在响应后后台任务执行；回调只负责验签、入队。失败会写日志/心跳。
- 回调响应固定为纯文本 `success`，不返回被动加密回复；归档结果通过 `message/send` 主动通知用户（best effort：
  缺少 `corp_secret`/`agent_id` 或发送失败不会影响文件进入复核台）。
- `GET /healthz`：只返回健康 JSON，不触发外网请求。
- 服务运行期间每 20 秒及启动/退出时写 `runtime_heartbeats(service='wecom')`，主程序「AI 与系统」可看在线状态。

### 2.5 排错

- 页面显示“未配置/未启用”：检查 `corp_id`、`agent_id`、`corp_secret`、`token`、`encoding_aes_key` 是否完整。
- 回调超时/签名失败：核对 `Token`、`EncodingAESKey`、`corp_id` 是否与企微后台完全一致；
  穿透 URL 路径必须是 `/api/wecom/callback`（注意多余斜杠/大小写）。
- 收到消息但无材料：查看 `materials_index.db` 的 `review_items`、`logs/wecom_server.log`、
  `00_待分类收件箱` 是否出现下载文件；媒体类型必须为图片或文件。
- 企业微信后台设置/权限与 IP 白名单会因主体类型不同而变化，请以企业微信后台当前界面为准。

## 3. 百度网盘无感备份（官方 PC 客户端）

本项目不调用非官方网盘 API，也不保存百度账号。推荐使用官方客户端内置同步：

1. 安装并登录 **百度网盘 PC 客户端**（本机已安装于 `D:\Program Files(x86)\BaiduNetdisk`）。
2. 在客户端打开「同步空间」或「自动备份」；如为个人空间，可使用「同步空间」功能。
3. 选择本地同步目录为材料库根目录，默认：`D:\个人业绩与职称材料库`（以 `config/app.yaml` 或界面显示为准）。
4. 建议选择「单向备份/仅上传本地变更」或「双向同步」前先明确规则：本系统只改本机材料库；
   如果多台电脑同时编辑，需要避免 SQLite 并发同步冲突。**不要在多台机器同时运行同一材料库。**
5. 确认规则目录 `rules/`、`materials_index.db`、`全量业绩总台账(自动同步).xlsx` 与 12 类材料目录都在同步范围。
6. 在「AI 与系统 → 备份与安全」可以查看材料库路径；不要把项目 `config/`（含 `secrets.yaml`）放进同步目录。

### 注意事项

- **正在被 Excel 打开的总台账可能被锁定**，自动同步会失败但不会丢失材料。关闭 Excel 后，
  在「AI 与系统」点击「重建全量总台账」即可恢复。
- SQLite 使用 WAL 模式（`materials_index.db-wal`/`-shm` 在运行时出现属正常）。网盘正在上传时可能短暂锁定文件；
  如需最稳妥的离线备份，先关闭本程序，待同步完成后再用另一台电脑打开。
- 本程序没有自动配置您的百度网盘账号或同步任务；首次需要在官方客户端内手动选择根目录（见上）。
- 密钥/Token 在项目 `config/secrets.yaml`，不在同步目录，也不应复制到网盘。
