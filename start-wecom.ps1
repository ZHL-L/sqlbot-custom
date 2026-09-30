param(
    [string]$PythonPath = 'D:\minaconda\envs\sqlbot1\python.exe',
    [switch]$CheckConfig,
    [switch]$CheckMcp,
    [switch]$CheckIdentity,
    [switch]$CheckAccess,
    [string]$CallbackUserId
)
$ErrorActionPreference = 'Stop'
if (([int]$CheckConfig.IsPresent + [int]$CheckMcp.IsPresent + [int]$CheckIdentity.IsPresent + [int]$CheckAccess.IsPresent) -gt 1) { throw 'Run checks separately.' }
if ($CheckIdentity.IsPresent -ne [bool]$CallbackUserId) { throw 'Use CheckIdentity together with CallbackUserId.' }
if (-not (Test-Path -LiteralPath $PythonPath)) { throw "Python interpreter not found: $PythonPath" }
$botArgs = @('-X', 'utf8', '-m', 'integrations.wecom')
if ($CheckConfig) { $botArgs += '--check-config' }
if ($CheckMcp) { $botArgs += '--check-mcp' }
if ($CheckAccess) { $botArgs += '--check-access' }
if ($CheckIdentity) { $botArgs += @('--check-identity', '--callback-userid', $CallbackUserId) }
Push-Location $PSScriptRoot
try {
    & $PythonPath @botArgs
    $botExitCode = $LASTEXITCODE
} finally { Pop-Location }
exit $botExitCode
