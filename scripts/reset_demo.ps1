$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "未找到 .venv。请先运行 .\scripts\setup.ps1。" }
& $Python -X utf8 scripts\seed_demo.py --reset
