$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$awftPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$awftRunner = Join-Path $PSScriptRoot 'auto_update_2026.py'
Set-Location -LiteralPath $PSScriptRoot
& $awftPython -u $awftRunner --scheduled
exit $LASTEXITCODE
