param([int]$Port = 8501, [string]$Database = "")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) { throw "Run python scripts/prepare_workstation.py first." }
$Arguments = @((Join-Path $Root "scripts\workstation.py"), "start", "--port", "$Port")
if ($Database) { $Arguments += @("--database", $Database) }
& $Python @Arguments
exit $LASTEXITCODE
