# SQLBot Windows 本地开发环境准备脚本。
# PostgreSQL 与 Conda 环境由开发者预先安装；本脚本安装项目依赖和隔离的 Node.js 20。

param(
    [string]$PythonPath = $env:SQLBOT_PYTHON,
    [switch]$RefreshDependencies
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$toolsPath = Join-Path $root '.tools'
$nodePath = Join-Path $toolsPath 'node20'

if (-not $PythonPath) {
    $pythonCandidates = @(
        $(if ($env:CONDA_PREFIX) { Join-Path $env:CONDA_PREFIX 'python.exe' }),
        (Join-Path $root '.tools\python311\python.exe'),
        'D:\minaconda\envs\sqlbot1\python.exe'
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
    $PythonPath = $pythonCandidates | Select-Object -First 1
}

if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath)) {
    throw '未找到 Python 解释器。请先创建 Python 3.11 Conda 环境，或通过 -PythonPath / SQLBOT_PYTHON 指定。'
}

$pythonVersion = (& $PythonPath -c "import sys; print(sys.version_info.major, sys.version_info.minor, sep='.')").Trim()
if ($pythonVersion -ne '3.11') {
    throw "SQLBot 需要 Python 3.11，当前版本为 $pythonVersion：$PythonPath"
}

Write-Host '=== 准备 SQLBot 本地开发环境 ===' -ForegroundColor Cyan
Write-Host "Python：$PythonPath ($pythonVersion)" -ForegroundColor DarkGray

$dependencyState = (& $PythonPath -c "import importlib.util; names=('fastapi_mcp','sqlbot_xpack','uvicorn'); print('ready' if all(importlib.util.find_spec(name) for name in names) else 'missing')" 2>$null).Trim()
$pythonDependenciesReady = $dependencyState -eq 'ready'

if ($RefreshDependencies -or -not $pythonDependenciesReady) {
    Write-Host '[1/3] 安装 Python 依赖 ...'
    & $PythonPath -m pip install uv
    if ($LASTEXITCODE -ne 0) {
        throw 'uv 安装失败。'
    }

    $scriptsPath = (& $PythonPath -c "import sysconfig; print(sysconfig.get_path('scripts'))").Trim()
    $uvPath = Join-Path $scriptsPath 'uv.exe'
    if (-not (Test-Path -LiteralPath $uvPath)) {
        throw "未找到 uv：$uvPath"
    }

    $xpackWheel = Get-ChildItem (Join-Path $root 'wheels') -Filter 'sqlbot_xpack-*-cp311-*-win_amd64.whl' -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($xpackWheel) {
        & $uvPath pip install --python $PythonPath --link-mode copy --no-deps $xpackWheel.FullName
        if ($LASTEXITCODE -ne 0) {
            throw '本地 sqlbot-xpack wheel 安装失败。'
        }
    }

    & $uvPath pip install --python $PythonPath --link-mode copy -e "$(Join-Path $root 'backend')[cpu]"
    if ($LASTEXITCODE -ne 0) {
        throw 'SQLBot Python 依赖安装失败。'
    }
} else {
    Write-Host '[1/3] Python 依赖已存在' -ForegroundColor Green
}

$nodeReady = $false
if (Test-Path -LiteralPath (Join-Path $nodePath 'node.exe')) {
    $installedNodeVersion = (& (Join-Path $nodePath 'node.exe') --version).Trim()
    $nodeReady = $installedNodeVersion -match '^v20\.'
}

if (-not $nodeReady) {
    Write-Host '[2/3] 下载项目专用 Node.js 20 ...'
    New-Item -ItemType Directory -Force -Path $toolsPath | Out-Null

    $releases = Invoke-RestMethod -Uri 'https://nodejs.org/dist/index.json'
    $release = $releases |
        Where-Object { $_.version -like 'v20.*' -and $_.files -contains 'win-x64-zip' } |
        Select-Object -First 1
    if (-not $release) {
        throw '未找到 Node.js 20 Windows x64 发行包。'
    }

    $archiveName = "node-$($release.version)-win-x64.zip"
    $archivePath = Join-Path $toolsPath $archiveName
    $expandedPath = Join-Path $toolsPath "node-$($release.version)-win-x64"
    Invoke-WebRequest -Uri "https://nodejs.org/dist/$($release.version)/$archiveName" -OutFile $archivePath
    Expand-Archive -LiteralPath $archivePath -DestinationPath $toolsPath -Force

    if (Test-Path -LiteralPath $nodePath) {
        $resolvedNodePath = (Resolve-Path -LiteralPath $nodePath).Path
        if (-not $resolvedNodePath.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "拒绝删除工作区外目录：$resolvedNodePath"
        }
        Remove-Item -LiteralPath $resolvedNodePath -Recurse -Force
    }

    Move-Item -LiteralPath $expandedPath -Destination $nodePath
    Remove-Item -LiteralPath $archivePath -Force
    $installedNodeVersion = (& (Join-Path $nodePath 'node.exe') --version).Trim()
    Write-Host "      Node.js $installedNodeVersion 已安装到 $nodePath" -ForegroundColor Green
} else {
    Write-Host "[2/3] 项目 Node.js $installedNodeVersion 已存在" -ForegroundColor Green
}

Write-Host '[3/3] 安装前端与 g2-ssr 依赖 ...'
$env:Path = "$nodePath;$env:Path"

$frontendVite = Join-Path $root 'frontend\node_modules\vite\bin\vite.js'
if ($RefreshDependencies -or -not (Test-Path -LiteralPath $frontendVite)) {
    Push-Location (Join-Path $root 'frontend')
    try {
        npm.cmd install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) {
            throw '前端依赖安装失败。'
        }
    } finally {
        Pop-Location
    }
} else {
    Write-Host '      前端依赖已存在' -ForegroundColor Green
}

$g2Module = Join-Path $root 'g2-ssr\node_modules\@antv\g2-ssr'
if ($RefreshDependencies -or -not (Test-Path -LiteralPath $g2Module)) {
    Push-Location (Join-Path $root 'g2-ssr')
    try {
        npm.cmd install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) {
            throw 'g2-ssr 依赖安装失败。'
        }
    } finally {
        Pop-Location
    }
} else {
    Write-Host '      检查现有 g2-ssr 渲染依赖'
}

Push-Location (Join-Path $root 'g2-ssr')
try {
    & node -e "try { require('canvas').createCanvas(1, 1) } catch { process.exit(1) }"
    if ($LASTEXITCODE -ne 0) {
        Write-Host '      正在修复 canvas 原生组件 ...'
        npm.cmd rebuild canvas --foreground-scripts
        if ($LASTEXITCODE -ne 0) { throw 'canvas 原生组件修复失败。' }
    }
    & node -e "require('@antv/g2-ssr')"
    if ($LASTEXITCODE -ne 0) { throw 'g2-ssr 渲染依赖加载失败。' }
} finally {
    Pop-Location
}

Write-Host ''
Write-Host '本地依赖准备完成。现在运行：' -ForegroundColor Cyan
Write-Host '  .\start-local.ps1'
