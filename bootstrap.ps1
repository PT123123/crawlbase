# crawlbase — Windows / PowerShell 引导脚本
#
#   .\bootstrap.ps1          装「轻量四档」（1 / 2 / 4 / 5），并下好 Chromium
#   .\bootstrap.ps1 -Full    再加上第三档（patchright / nodriver / seleniumbase）
#   .\bootstrap.ps1 -Mirror  用国内镜像加速 pip 与浏览器下载
#   .\bootstrap.ps1 -NoBrowsers  只装 Python 包，不下载浏览器
#
# 产出：仓库根目录下的 .venv（不碰你的全局 Python 环境）

[CmdletBinding()]
param(
    [switch]$Full,
    [switch]$Mirror,
    [switch]$NoBrowsers
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Definition
Set-Location $Root

function Write-Step($msg) { Write-Host "`n=== $msg ===" -ForegroundColor Cyan }

# ---------- 1. 找 Python ----------
Write-Step "检查 Python"
$Py = $null
foreach ($cand in @("py -3.13", "py -3.12", "py -3.11", "python", "python3")) {
    $exe, $rest = $cand.Split(" ", 2)
    if (Get-Command $exe -ErrorAction SilentlyContinue) {
        try {
            $ver = & $exe $rest -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($ver -and [version]$ver -ge [version]"3.10") { $Py = $cand; break }
        } catch { }
    }
}
if (-not $Py) {
    throw "需要 Python 3.10+。装完后重开一个终端再试。"
}
Write-Host "使用：$Py（版本 $(& $Py.Split(' ')[0] $Py.Split(' ')[1] -V 2>&1)）"

# ---------- 2. 建 venv ----------
$Venv = Join-Path $Root ".venv"
$VenvPy = Join-Path $Venv "Scripts\python.exe"
if (Test-Path $VenvPy) {
    Write-Step "复用已有的 .venv"
} else {
    Write-Step "创建 .venv"
    $parts = $Py.Split(" ")
    if ($parts.Length -gt 1) { & $parts[0] $parts[1] -m venv $Venv } else { & $Py -m venv $Venv }
}
& $VenvPy -m pip install --upgrade pip --quiet

# ---------- 3. 装依赖 ----------
$PipArgs = @()
if ($Mirror) { $PipArgs += @("-i", "https://pypi.tuna.tsinghua.edu.cn/simple") }

$Tiers = @("tier5_protocol", "tier2_real_browser_cdp", "tier4_standard_automation", "tier1_os_sim", "harvest")
if ($Full) { $Tiers += "tier3_stealth_browser" }

foreach ($t in $Tiers) {
    Write-Step "安装 $t"
    & $VenvPy -m pip install @PipArgs -r (Join-Path $Root "$t\requirements.txt")
    if ($LASTEXITCODE -ne 0) { Write-Warning "$t 安装有失败项，继续。" }
}

# ---------- 4. 下载浏览器 ----------
if (-not $NoBrowsers) {
    if ($Mirror) {
        $env:PLAYWRIGHT_DOWNLOAD_HOST = "https://cdn.npmmirror.com/binaries/playwright"
    }
    Write-Step "下载 Playwright Chromium"
    & $VenvPy -m playwright install chromium
    if ($Full) {
        Write-Step "下载 Patchright Chromium"
        & $VenvPy -m patchright install chromium
    }
}

# ---------- 5. 自检 ----------
Write-Step "自检"
& $VenvPy (Join-Path $Root "selftest.py")

Write-Host "`n完成。用这个解释器调用各档：" -ForegroundColor Green
Write-Host "  .\.venv\Scripts\python.exe bridge.py --doctor"
Write-Host "  .\.venv\Scripts\python.exe bridge.py 5 fetch --param url=https://example.com"
Write-Host "`n第三档未装的话，用 -Full 再跑一次即可。" -ForegroundColor DarkGray
