param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8787
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "未找到 .venv。请先运行 .\scripts\setup.ps1。" }
$env:PYTHONIOENCODING = "utf-8"
Write-Host "正在启动企业微信回调服务：http://${BindHost}:${Port}/api/wecom/callback" -ForegroundColor Cyan
Write-Host "本机服务仅监听回环地址；公网回调请使用 cpolar/frp 等内网穿透，并在企微后台配置同一 URL。" -ForegroundColor DarkGray
& $Python -X utf8 -m app.services.wecom_server --host $BindHost --port $Port
