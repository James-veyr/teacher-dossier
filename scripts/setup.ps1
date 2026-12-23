param(
    [switch]$Dev
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    Write-Host "正在创建项目虚拟环境 .venv ..." -ForegroundColor Cyan
    $BasePython = (Get-Command python -ErrorAction SilentlyContinue).Source
    $PyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($BasePython) {
        & $BasePython -m venv .venv
    } elseif ($PyLauncher) {
        & $PyLauncher.Source -3 -m venv .venv
    } else {
        throw "未找到 Python 3.10–3.12。请先安装 Python 并勾选 Add python.exe to PATH。"
    }
    if ($LASTEXITCODE -ne 0) { throw "创建虚拟环境失败。请安装 Python 3.10–3.12 后重试。" }
}
$Requirements = if ($Dev) { "requirements-dev.txt" } else { "requirements.txt" }
Write-Host "正在安装依赖：$Requirements" -ForegroundColor Cyan
& $Python -m pip install --upgrade pip
& $Python -m pip install -r $Requirements
if ($LASTEXITCODE -ne 0) { throw "依赖安装失败，请检查网络或 pip 源。" }
Write-Host "环境准备完成。" -ForegroundColor Green
