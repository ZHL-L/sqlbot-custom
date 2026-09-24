# SQLBot 本地开发一键启动脚本（Windows / PowerShell）
# 依赖：PostgreSQL 17 + pgvector、Python 3.11 Conda 环境、Node.js 20、前端依赖

param(
    [switch]$RestartBackend,
    [switch]$RestartAll,
    [string]$PythonPath = $env:SQLBOT_PYTHON,
    [string]$NodePath = $env:SQLBOT_NODE,
    [string]$PostgresHome = $env:SQLBOT_PG_HOME
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$pgHome = if ($PostgresHome) { $PostgresHome } else { 'D:\pgsql' }
$logs = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null

function Test-Port {
    param([int]$Port)
    return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Wait-Port {
    param(
        [int]$Port,
        [int]$TimeoutSeconds
    )

    for ($i = 0; $i -lt ($TimeoutSeconds * 2); $i++) {
        if (Test-Port $Port) {
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Stop-ProjectService {
    param(
        [int]$Port,
        [string]$CommandPattern
    )

    $listenerPids = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($listenerPid in $listenerPids) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $listenerPid"
        if (-not $process -or $process.CommandLine -notmatch $CommandPattern) {
            throw "端口 $Port 不是由本项目服务占用，已拒绝终止进程 $listenerPid"
        }
        Stop-Process -Id $listenerPid -Force
    }

    for ($i = 0; $i -lt 20 -and (Test-Port $Port); $i++) {
        Start-Sleep -Milliseconds 250
    }
}

function Start-LoggedService {
    param(
        [string]$Step,
        [string]$Name,
        [int]$Port,
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$WorkingDirectory,
        [int]$TimeoutSeconds = 60
    )

    if (Test-Port $Port) {
        Write-Host "[$Step] $Name 已在运行 (127.0.0.1:$Port)" -ForegroundColor Green
        return
    }

    Write-Host "[$Step] 启动 $Name ..."
    $logPrefix = $Name.ToLowerInvariant().Replace(' ', '-').Replace('/', '-')
    Start-Process -FilePath $FilePath `
        -ArgumentList $Arguments `
        -WorkingDirectory $WorkingDirectory `
        -RedirectStandardOutput (Join-Path $logs "${logPrefix}_out.log") `
        -RedirectStandardError (Join-Path $logs "${logPrefix}_err.log") `
        -WindowStyle Hidden

    if (Wait-Port -Port $Port -TimeoutSeconds $TimeoutSeconds) {
        Write-Host "      $Name 已就绪" -ForegroundColor Green
    } else {
        throw "$Name 启动失败，请查看 $logs\${logPrefix}_err.log"
    }
}

if (-not $PythonPath) {
    $pythonCandidates = @(
        $(if ($env:CONDA_PREFIX) { Join-Path $env:CONDA_PREFIX 'python.exe' }),
        'D:\minaconda\envs\sqlbot1\python.exe',
        (Join-Path $root 'backend\.venv\Scripts\python.exe')
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
    $PythonPath = $pythonCandidates | Select-Object -First 1
}

if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath)) {
    throw '未找到 Python 解释器。请激活 Conda 环境，或通过 -PythonPath / SQLBOT_PYTHON 指定 Python 3.11。'
}

$pythonVersion = (& $PythonPath -c "import sys; print(sys.version_info.major, sys.version_info.minor, sep='.')").Trim()
if ($pythonVersion -ne '3.11') {
    throw "SQLBot 需要 Python 3.11，当前解释器版本为 $pythonVersion：$PythonPath"
}

if (-not $NodePath) {
    $nodeCandidates = @(
        (Join-Path $root '.tools\node20\node.exe'),
        $(if (Get-Command node -ErrorAction SilentlyContinue) { (Get-Command node).Source })
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) }
    $NodePath = $nodeCandidates | Select-Object -First 1
}

if (-not $NodePath -or -not (Test-Path -LiteralPath $NodePath)) {
    throw '未找到兼容的 Node.js。请先运行 .\setup-local.ps1，或通过 -NodePath / SQLBOT_NODE 指定 Node.js 20。'
}

$nodeVersion = (& $NodePath --version).Trim()
$nodeMajor = [int]($nodeVersion.TrimStart('v').Split('.')[0])
if ($nodeMajor -ne 20) {
    throw "g2-ssr 本地环境需要 Node.js 20，当前版本为 $nodeVersion：$NodePath"
}

$viteEntry = Join-Path $root 'frontend\node_modules\vite\bin\vite.js'
$g2Entry = Join-Path $root 'g2-ssr\app.js'
if (-not (Test-Path -LiteralPath $viteEntry)) {
    throw '缺少前端依赖。请先运行 .\setup-local.ps1。'
}
if (-not (Test-Path -LiteralPath (Join-Path $root 'g2-ssr\node_modules\@antv\g2-ssr'))) {
    throw '缺少 g2-ssr 依赖。请先运行 .\setup-local.ps1。'
}
if (-not (Test-Path -LiteralPath (Join-Path $pgHome 'bin\pg_ctl.exe'))) {
    throw "未找到 PostgreSQL：$pgHome\bin\pg_ctl.exe"
}

# 避免操作系统中的同名变量覆盖 SQLBot 日志格式。
$env:LOG_FORMAT = '%(asctime)s - %(name)s - %(levelname)s:%(lineno)d - %(message)s'
$env:PYTHONUNBUFFERED = '1'
$env:MCP_IMAGE_HOST = 'http://localhost:3000'
$env:SERVER_IMAGE_HOST = 'http://localhost:8001/images/'

Push-Location (Join-Path $root 'backend')
try {
    $dependencyState = (& $PythonPath -c "import importlib.util; names=('fastapi_mcp','sqlbot_xpack','uvicorn'); print('ready' if all(importlib.util.find_spec(name) for name in names) else 'missing')" 2>$null).Trim()
    if ($dependencyState -ne 'ready') {
        throw 'Python 依赖检查失败。请先运行 .\setup-local.ps1。'
    }
} finally {
    Pop-Location
}

if ($RestartAll) {
    Stop-ProjectService -Port 3000 -CommandPattern 'node(.exe)?.*app\.js'
    Stop-ProjectService -Port 8000 -CommandPattern 'uvicorn.*main:app'
    Stop-ProjectService -Port 8001 -CommandPattern 'uvicorn.*main:mcp_app'
    Stop-ProjectService -Port 5173 -CommandPattern 'node(.exe)?.*vite'
} elseif ($RestartBackend) {
    Stop-ProjectService -Port 8000 -CommandPattern 'uvicorn.*main:app'
    Stop-ProjectService -Port 8001 -CommandPattern 'uvicorn.*main:mcp_app'
}

Write-Host '=== SQLBot 本地开发环境 ===' -ForegroundColor Cyan
Write-Host "Python：$PythonPath ($pythonVersion)" -ForegroundColor DarkGray
Write-Host "Node：  $NodePath ($nodeVersion)" -ForegroundColor DarkGray

# 1) PostgreSQL
if (Test-Port 5432) {
    Write-Host '[1/5] PostgreSQL 已在运行 (127.0.0.1:5432)' -ForegroundColor Green
} else {
    Write-Host '[1/5] 启动 PostgreSQL ...'
    Start-Process -FilePath (Join-Path $pgHome 'bin\pg_ctl.exe') `
        -ArgumentList @('-D', (Join-Path $pgHome 'data'), '-l', (Join-Path $pgHome 'logs\postgres.log'), '-w', 'start') `
        -WindowStyle Hidden
    if (Wait-Port -Port 5432 -TimeoutSeconds 30) {
        Write-Host '      PostgreSQL 已就绪' -ForegroundColor Green
    } else {
        throw "PostgreSQL 启动失败，请查看 $pgHome\logs\postgres.log"
    }
}

# 2) 图表渲染服务
Start-LoggedService `
    -Step '2/5' `
    -Name 'g2-ssr' `
    -Port 3000 `
    -FilePath $NodePath `
    -Arguments @($g2Entry) `
    -WorkingDirectory (Join-Path $root 'g2-ssr')

# 3) Web API
Start-LoggedService `
    -Step '3/5' `
    -Name 'backend' `
    -Port 8000 `
    -FilePath $PythonPath `
    -Arguments @('-u', '-m', 'uvicorn', 'main:app', '--host', '0.0.0.0', '--port', '8000', '--workers', '1') `
    -WorkingDirectory (Join-Path $root 'backend') `
    -TimeoutSeconds 150

# 4) MCP Server
Start-LoggedService `
    -Step '4/5' `
    -Name 'mcp' `
    -Port 8001 `
    -FilePath $PythonPath `
    -Arguments @('-u', '-m', 'uvicorn', 'main:mcp_app', '--host', '0.0.0.0', '--port', '8001', '--workers', '1') `
    -WorkingDirectory (Join-Path $root 'backend') `
    -TimeoutSeconds 150

# 5) 前端开发服务器
Start-LoggedService `
    -Step '5/5' `
    -Name 'frontend' `
    -Port 5173 `
    -FilePath $NodePath `
    -Arguments @($viteEntry, '--host', '0.0.0.0', '--port', '5173') `
    -WorkingDirectory (Join-Path $root 'frontend')

Write-Host ''
Write-Host '服务地址：' -ForegroundColor Cyan
Write-Host '  http://localhost:5173              前端开发模式（热更新）'
Write-Host '  http://localhost:8000              SQLBot 一体化入口'
Write-Host '  http://localhost:8000/docs         Web API 文档'
Write-Host '  http://localhost:8001/mcp          MCP SSE 服务'
Write-Host '  http://localhost:3000              g2-ssr 图表渲染服务'
Write-Host '  账号 admin / SQLBot@123456'
Write-Host ''
Write-Host '重新启动后端与 MCP：.\start-local.ps1 -RestartBackend'
Write-Host '重新启动所有开发服务：.\start-local.ps1 -RestartAll'
