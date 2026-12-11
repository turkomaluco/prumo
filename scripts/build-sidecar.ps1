param([switch]$WithAI)  # IA (langgraph/litellm) vem desligada por padrão: reduz tamanho e superfície de ataque.
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root 'engine/.venv/Scripts/python.exe'
if (-not (Test-Path $Python)) { throw 'Execute primeiro .\scripts\install.ps1' }
$extras = if ($WithAI) { 'ai,analytics,package' } else { 'analytics,package' }
& $Python -m pip install -e "./engine[$extras]"
& $Python -m pip install pyinstaller tzdata
New-Item -ItemType Directory -Force -Path 'src-tauri/binaries' | Out-Null
$args = @('--noconfirm','--clean','--onefile','--name','prumo-engine','--paths','engine',
  '--add-data','config/original-parameters.json;config','--add-data','config/original-parameters.sha256;config','--add-data','config/news-sources.json;config','--add-data','config/contract-specs.json;config','--add-data','config/broker-cost-profiles.json;config',
  '--hidden-import','tzdata','--collect-data','tzdata')   # sem tzdata o zoneinfo falha no Windows
if ($WithAI) { $args += @('--collect-all','langgraph','--collect-all','litellm') }
& $Python -m PyInstaller @args engine/run_engine.py
$Target = 'src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe'
Copy-Item 'dist/prumo-engine.exe' $Target -Force
$hash = (Get-FileHash $Target -Algorithm SHA256).Hash.ToLower()
"$hash  prumo-engine-x86_64-pc-windows-msvc.exe" | Set-Content -Encoding ascii "$Target.sha256"
# Smoke test: o executável precisa subir e responder /health antes de ser empacotado.
$env:PRUMO_DATA_DIR = Join-Path $env:TEMP 'prumo-smoke'; $env:PRUMO_LOCAL_TOKEN = 'smoke'
$p = Start-Process -FilePath $Target -ArgumentList '--port','18799' -PassThru -WindowStyle Hidden
try {
  $ok = $false
  1..40 | ForEach-Object { if (-not $ok) { Start-Sleep -Milliseconds 500; try { $ok = (Invoke-RestMethod http://127.0.0.1:18799/health).status -eq 'ok' } catch {} } }
  if (-not $ok) { throw 'Smoke test falhou: o sidecar não respondeu /health (verifique tzdata/dependências).' }
} finally { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
Write-Host "Sidecar criado e verificado: $Target (SHA-256 em $Target.sha256)" -ForegroundColor Green
