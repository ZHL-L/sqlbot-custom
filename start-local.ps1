# SQLBot 本地开发一键启动脚本（Windows / PowerShell）
# 依赖：PostgreSQL 17 + pgvector、Python 3.11 环境、frontend\node_modules

param(
    [switch]$RestartBackend,
    [string]$PythonPath = $env:SQLBOT_PYTHON,
    [string]$PostgresHome = $env:SQLBOT_PG_HOME
)

$root = $PSScriptRoot
$pgHome = if ($PostgresHome) { $PostgresHome } else { 'D:\pgsql' }
$logs = Join-Path $root 'logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null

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

function Test-Port([int]$port) {
    return [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

Write-Host '=== SQLBot 本地环境启动 ===' -ForegroundColor Cyan
Write-Host "Python：$PythonPath" -ForegroundColor DarkGray

# 1) PostgreSQL
if (Test-Port 5432) {
    Write-Host '[1/3] PostgreSQL 已在运行 (127.0.0.1:5432)' -ForegroundColor Green
} else {
    Write-Host '[1/3] 启动 PostgreSQL ...'
    Start-Process -FilePath "$pgHome\bin\pg_ctl.exe" `
        -ArgumentList @('-D', "$pgHome\data", '-l', "$pgHome\logs\postgres.log", '-w', 'start') `
        -WindowStyle Hidden
    for ($i = 0; $i -lt 30 -and -not (Test-Port 5432); $i++) { Start-Sleep -Seconds 1 }
    if (Test-Port 5432) {
        Write-Host '      PostgreSQL 已就绪' -ForegroundColor Green
    } else {
        Write-Host "      PostgreSQL 启动失败，请查看 $pgHome\logs\postgres.log" -ForegroundColor Red
    }
}

# 2) 后端 (FastAPI :8000)
if ($RestartBackend -and (Test-Port 8000)) {
    $listenerPids = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction Stop |
        Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($listenerPid in $listenerPids) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $listenerPid"
        if (-not $process -or $process.CommandLine -notmatch 'uvicorn\s+main:app') {
            throw "端口 8000 不是由本项目 uvicorn main:app 占用，已拒绝终止进程 $listenerPid"
        }
        Stop-Process -Id $listenerPid -Force
    }
    for ($i = 0; $i -lt 15 -and (Test-Port 8000); $i++) { Start-Sleep -Milliseconds 500 }
}

if (Test-Port 8000) {
    Write-Host '[2/3] 后端已在运行 (http://localhost:8000)' -ForegroundColor Green
} else {
    Write-Host '[2/3] 启动后端（首次加载约 1 分钟）...'
    Start-Process -FilePath $PythonPath `
        -ArgumentList @('-u', '-m', 'uvicorn', 'main:app', '--host', '0.0.0.0', '--port', '8000', '--workers', '1') `
        -WorkingDirectory (Join-Path $root 'backend') `
        -RedirectStandardOutput "$logs\backend_out.log" `
        -RedirectStandardError "$logs\backend_err.log" `
        -WindowStyle Hidden
    for ($i = 0; $i -lt 150 -and -not (Test-Port 8000); $i++) { Start-Sleep -Seconds 1 }
    if (Test-Port 8000) {
        Write-Host '      后端已就绪' -ForegroundColor Green
    } else {
        Write-Host "      后端启动失败，请查看 $logs\backend_err.log" -ForegroundColor Red
    }
}

# 3) 前端开发服务器 (Vite :5173)
if (Test-Port 5173) {
    Write-Host '[3/3] 前端 dev server 已在运行 (http://localhost:5173)' -ForegroundColor Green
} else {
    Write-Host '[3/3] 启动前端 dev server ...'
    Start-Process -FilePath (Join-Path $root 'frontend\node_modules\.bin\vite.cmd') `
        -ArgumentList @('--host', '0.0.0.0', '--port', '5173') `
        -WorkingDirectory (Join-Path $root 'frontend') `
        -RedirectStandardOutput "$logs\frontend_out.log" `
        -RedirectStandardError "$logs\frontend_err.log" `
        -WindowStyle Hidden
    for ($i = 0; $i -lt 60 -and -not (Test-Port 5173); $i++) { Start-Sleep -Seconds 1 }
    if (Test-Port 5173) {
        Write-Host '      前端已就绪' -ForegroundColor Green
    } else {
        Write-Host "      前端启动失败，请查看 $logs\frontend_err.log" -ForegroundColor Red
    }
}

Write-Host ''
Write-Host '访问地址：' -ForegroundColor Cyan
Write-Host '  http://localhost:8000   一体化入口（后端托管前端构建产物）'
Write-Host '  http://localhost:5173   前端开发模式（热更新）'
Write-Host '  账号 admin / SQLBot@123456'
Write-Host '  后端卡住时可使用：.\start-local.ps1 -RestartBackend'
