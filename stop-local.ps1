# Stop the background services started by start-local.ps1.
# ASCII keeps this script compatible with Windows PowerShell 5.1.
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$StopPostgres,
    [string]$PostgresHome = $env:SQLBOT_PG_HOME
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
    @{ Name = 'frontend'; Port = 5173; Pattern = [regex]::Escape((Join-Path $root 'frontend\node_modules\vite\bin\vite.js')); Python = $false },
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
    $pgHome = if ($PostgresHome) { $PostgresHome } else { 'D:\pgsql' }
    $pgCtl = Join-Path $pgHome 'bin\pg_ctl.exe'
    $pgData = Join-Path $pgHome 'data'
    if (-not (Test-Path -LiteralPath $pgCtl)) { throw "pg_ctl not found: $pgCtl" }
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
