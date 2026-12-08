# Stop the background services started by start-local.ps1.
# ASCII keeps this script compatible with Windows PowerShell 5.1.
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$StopPostgres,
    [string]$PostgresHome = $env:SQLBOT_PG_HOME,
    [ValidateRange(1, 65535)][int]$FrontendPort = 16173
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$pythonPaths = @(
    $env:SQLBOT_PYTHON,
    $(if ($env:CONDA_PREFIX) { Join-Path $env:CONDA_PREFIX 'python.exe' }),
    'D:\minaconda\envs\sqlbot1\python.exe',
    (Join-Path $root 'backend\.venv\Scripts\python.exe'),
    (Join-Path $root '.venv\Scripts\python.exe')
) | Where-Object { $_ }

$services = @(
    @{ Name = 'frontend'; Port = $FrontendPort; Pattern = [regex]::Escape((Join-Path $root 'frontend\node_modules\vite\bin\vite.js')); Python = $false },
    @{ Name = 'mcp'; Port = 8001; Pattern = '\buvicorn\s+main:mcp_app\s.*--port\s+8001\b'; Python = $true },
    @{ Name = 'backend'; Port = 8000; Pattern = '\buvicorn\s+main:app\s.*--port\s+8000\b'; Python = $true },
    @{ Name = 'g2-ssr'; Port = 3000; Pattern = [regex]::Escape((Join-Path $root 'g2-ssr\app.js')); Python = $false }
)

# Fail on inspection errors instead of reporting inaccessible processes as stopped.
$listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop)
$targets = @()
foreach ($service in $services) {
    $servicePids = @($listeners | Where-Object { $_.LocalPort -eq $service.Port } |
        Select-Object -ExpandProperty OwningProcess -Unique)
    if (-not $servicePids.Count) {
        Write-Host "$($service.Name): already stopped"
        continue
    }
    foreach ($servicePid in $servicePids) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $servicePid" -ErrorAction Stop
        if (-not $process) { continue }
        $matches = $process.CommandLine -match $service.Pattern
        if ($service.Python) {
            $matches = $matches -and ($pythonPaths -contains $process.ExecutablePath)
        } else {
            $matches = $matches -and ($process.Name -eq 'node.exe')
        }
        if (-not $matches) {
            throw "Port $($service.Port) is occupied by an unrecognized process (PID $servicePid). Nothing has been stopped."
        }
        $targets += @{ Name = $service.Name; Pid = $servicePid }
    }
}

foreach ($target in $targets) {
    if ($PSCmdlet.ShouldProcess("$($target.Name) (PID $($target.Pid))", 'Stop SQLBot development service')) {
        Stop-Process -Id $target.Pid -Force -ErrorAction Stop
        Write-Host "$($target.Name): stopped"
    }
}

if ($StopPostgres) {
    # 定位 PostgreSQL 的 bin 与 data 目录，兼容独立安装版与 Conda 版两种布局。
    $pgHome = if ($PostgresHome) { $PostgresHome } else { $null }
    $pgBin = $null
    $pgData = $null
    $homeCandidates = @()
    if ($pgHome) {
        $homeCandidates += $pgHome
    } else {
        $homeCandidates += (Join-Path $root '.tools\pgsql')
        $homeCandidates += (Join-Path $root '.tools\pgsql\Library')
        $homeCandidates += 'D:\pgsql'
    }
    foreach ($cand in $homeCandidates) {
        foreach ($binRel in @('bin', 'Library\bin')) {
            $binPath = Join-Path $cand $binRel
            if (Test-Path -LiteralPath (Join-Path $binPath 'pg_ctl.exe')) { $pgBin = $binPath; break }
        }
        if ($pgBin) {
            foreach ($dataRel in @('Library\data', 'data')) {
                $dataPath = Join-Path $cand $dataRel
                if (Test-Path -LiteralPath (Join-Path $dataPath 'PG_VERSION')) { $pgData = $dataPath; break }
            }
            if ($pgData) { break }
            $pgBin = $null
        }
    }
    if (-not $pgBin -or -not $pgData) {
        throw 'pg_ctl / data directory not found. Specify -PostgresHome or SQLBOT_PG_HOME.'
    }
    $pgCtl = Join-Path $pgBin 'pg_ctl.exe'
    if ($PSCmdlet.ShouldProcess($pgData, 'Gracefully stop PostgreSQL (fast mode)')) {
        & $pgCtl -D $pgData status
        $pgStatus = $LASTEXITCODE
        if ($pgStatus -eq 0) {
            & $pgCtl -D $pgData -m fast -w stop
            if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL stop failed. See output above.' }
        } elseif ($pgStatus -eq 3) {
            Write-Host 'PostgreSQL: already stopped'
        } else {
            throw 'Cannot determine PostgreSQL status. See output above.'
        }
    }
} else {
    Write-Host 'PostgreSQL remains running. Use -StopPostgres to stop it too.'
}
Write-Host 'If the WeCom bridge is running in another terminal, press Ctrl+C there to stop it.'
