$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "未找到 .venv。请先运行 .\scripts\setup.ps1 -Dev。" }
$env:PYTHONIOENCODING = "utf-8"
$env:MATERIAL_HUB_DISABLE_RUNTIME = "1"
& $Python -X utf8 -m pytest @args
exit $LASTEXITCODE
