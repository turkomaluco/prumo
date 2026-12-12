param(
  [switch]$WithAI,  # IA (langgraph/litellm) vem desligada por padrão: reduz tamanho e superfície de ataque.
  [switch]$Offline  # Pula pip install quando as dependências já estão instaladas em engine/.venv.
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root 'engine/.venv/Scripts/python.exe'
if (-not (Test-Path $Python)) { throw 'Execute primeiro .\scripts\install.ps1' }
if (-not $Offline) {
  $extras = if ($WithAI) { 'ai,analytics,package' } else { 'analytics,package' }
  & $Python -m pip install -e "./engine[$extras]"
  & $Python -m pip install pyinstaller tzdata
}
New-Item -ItemType Directory -Force -Path 'src-tauri/binaries' | Out-Null
$args = @('--noconfirm','--clean','--onefile','--name','prumo-engine','--paths','engine',
  '--add-data','config/original-parameters.json;config','--add-data','config/original-parameters.sha256;config','--add-data','config/news-sources.json;config','--add-data','config/contract-specs.json;config','--add-data','config/broker-cost-profiles.json;config','--add-data','config/params.yaml;config','--add-data','governance/policies/validation_thresholds.yaml;governance/policies',
  '--exclude-module','duckdb','--exclude-module','pyarrow','--exclude-module','numpy','--exclude-module','pandas','--exclude-module','scipy','--exclude-module','pytest',
  '--hidden-import','tzdata','--collect-data','tzdata')   # sem tzdata o zoneinfo falha no Windows; sem pacotes analíticos pesados mantém sidecar leve (~12 MB) para Celeron/8GB RAM
if ($WithAI) { $args += @('--collect-all','langgraph','--collect-all','litellm') }
& $Python -m PyInstaller @args engine/run_engine.py
$Target = 'src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe'
Copy-Item 'dist/prumo-engine.exe' $Target -Force
$hash = (Get-FileHash $Target -Algorithm SHA256).Hash.ToLower()
"$hash  prumo-engine-x86_64-pc-windows-msvc.exe" | Set-Content -Encoding ascii "$Target.sha256"
# Smoke test: o executável precisa subir, responder /health e confirmar travas do Manifesto em /api/v1/governance/summary.
$env:PRUMO_DATA_DIR = Join-Path $env:TEMP 'prumo-smoke'; $env:PRUMO_LOCAL_TOKEN = 'smoke'
$p = Start-Process -FilePath $Target -ArgumentList '--port','18799' -PassThru -WindowStyle Hidden
try {
  $ok = $false
  1..40 | ForEach-Object { if (-not $ok) { Start-Sleep -Milliseconds 500; try { $ok = (Invoke-RestMethod http://127.0.0.1:18799/health).status -eq 'ok' } catch {} } }
  if (-not $ok) { throw 'Smoke test falhou: o sidecar não respondeu /health (verifique tzdata/dependências).' }
  $gov = Invoke-RestMethod -Uri 'http://127.0.0.1:18799/api/v1/governance/summary' -Headers @{ Authorization = 'Bearer smoke' } -TimeoutSec 5
  if ($gov.authority -ne 'python_only' -or $gov.orders_enabled -ne $false -or $gov.entry_permitted -ne $false -or $gov.safety_locks.seed -ne 42 -or $gov.safety_locks.fail_closed -ne $true -or $gov.safety_locks.default_decision -ne 'AGUARDAR') {
    throw 'Smoke test falhou: travas do MANIFESTO PRUMO QUANT violadas no sidecar compilado.'
  }
} finally { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
Write-Host "Sidecar criado e verificado: $Target (SHA-256 em $Target.sha256)" -ForegroundColor Green
