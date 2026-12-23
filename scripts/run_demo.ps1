param(
    [int]$Port = 8502,
    [switch]$NoBrowser
)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    throw "未找到 .venv。请先运行 .\scripts\setup.ps1 安装依赖。"
}
if (-not (Test-Path (Join-Path $ProjectRoot "demo\个人业绩与职称材料库\materials_index.db"))) {
    Write-Host "未找到演示库，正在生成..." -ForegroundColor Yellow
    & $Python -X utf8 scripts\seed_demo.py --reset
}
$BaseUrl = "http://127.0.0.1:$Port"

# Double-clicking the launcher while the demo is already up should simply open it.
$existing = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    $healthy = $false
    try {
        $health = Invoke-WebRequest -UseBasicParsing "$BaseUrl/_stcore/health" -TimeoutSec 2
        $healthy = ($health.StatusCode -eq 200)
    } catch {}
    if ($healthy) {
        Write-Host "演示版已在运行：$BaseUrl" -ForegroundColor Cyan
        if (-not $NoBrowser) { Start-Process $BaseUrl }
        exit 0
    }
    throw "端口 $Port 已被其他程序占用。请换一个端口：.\scripts\run_demo.ps1 -Port 8504"
}

$env:MATERIAL_HUB_HOME = Join-Path $ProjectRoot "demo\个人业绩与职称材料库"
$env:MATERIAL_HUB_CONFIG_DIR = Join-Path $ProjectRoot "demo\config"
$env:PYTHONIOENCODING = "utf-8"
# Headless mode avoids Streamlit's first-run email prompt in a fresh environment;
# when a browser is wanted we poll /_stcore/health and open it once the app is ready.
$AppArgs = @(
    "-m", "streamlit", "run", "app.py",
    "--server.port", "$Port",
    "--browser.gatherUsageStats", "false",
    "--server.headless", "true"
)
if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        param($u)
        for ($i = 0; $i -lt 40; $i++) {
            try {
                $r = Invoke-WebRequest -UseBasicParsing "$u/_stcore/health" -TimeoutSec 1
                if ($r.StatusCode -eq 200) { Start-Process $u; break }
            } catch {}
            Start-Sleep -Milliseconds 500
        }
    } -ArgumentList $BaseUrl | Out-Null
}
Write-Host "正在启动「师材」演示版... 浏览器访问 $BaseUrl" -ForegroundColor Cyan
Write-Host "演示库：$env:MATERIAL_HUB_HOME（人物与材料均为虚构）" -ForegroundColor DarkGray
& $Python @AppArgs
