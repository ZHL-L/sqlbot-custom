param([string]$PythonPath = 'D:\minaconda\envs\sqlbot1\python.exe')
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $PythonPath)) { throw "Python interpreter not found: $PythonPath" }
& $PythonPath -c "import mcp, dotenv, websockets, aiohttp, cryptography, certifi, typing_extensions"
if ($LASTEXITCODE -ne 0) { throw 'Run setup-local.ps1 first to install SQLBot dependencies.' }
# Keep optional SDK packages in this workspace, without changing the SQLBot Conda packages.
& $PythonPath -m pip install --target (Join-Path $PSScriptRoot '.tools\wecom-sdk') --upgrade --no-deps 'wecom-aibot-python-sdk==1.0.1' 'pyee==13.0.0'
if ($LASTEXITCODE -ne 0) { throw 'WeCom SDK installation failed.' }
$config = Join-Path $PSScriptRoot '.env.wecom'
if (-not (Test-Path -LiteralPath $config)) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot '.env.wecom.example') -Destination $config
}
Write-Host "Dependencies ready. Fill credentials and allowed member userids in $config"
