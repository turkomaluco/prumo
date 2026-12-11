$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root 'engine/.venv/Scripts/python.exe'
if (-not (Test-Path $Python)) { throw 'Execute primeiro .\scripts\install.ps1' }

$env:PRUMO_ENGINE_PORT = '18741'
$env:PRUMO_SEED = '42'
$env:PYTHONHASHSEED = '42'
$env:PRUMO_FAIL_CLOSED = 'true'
$env:PRUMO_ORDERS_ENABLED = 'false'
$Engine = Start-Process -FilePath $Python -ArgumentList '-m','prumo_engine' -WorkingDirectory (Join-Path $Root 'engine') -PassThru -WindowStyle Hidden
try {
  Start-Sleep -Seconds 2
  Write-Host 'Prumo Engine local iniciado. Interface desktop em inicialização...' -ForegroundColor Cyan
  npm run desktop:dev
}
finally {
  if ($Engine -and -not $Engine.HasExited) { Stop-Process -Id $Engine.Id -Force }
}
