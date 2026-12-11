$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$env:PYTHONUTF8 = '1'
$checkFlags = @('--check', '--check-context', '--check-ui', '--check-vrm-ui',
    '--check-pet-size-ui', '--smoke-desktop', '--smoke')
if ($args -contains '--check-install') {
    uv run --offline --no-sync --locked python scripts/pet.py @args
} elseif ($args | Where-Object { $_ -in $checkFlags }) {
    uv run --locked python scripts/pet.py @args
} else {
    uv run --locked boxagent @args
}
exit $LASTEXITCODE
