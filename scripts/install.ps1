$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host '== Prumo: verificando ferramentas ==' -ForegroundColor Cyan
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw 'Instale Node.js LTS antes de continuar.' }
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw 'npm não encontrado.' }
if (-not (Get-Command py -ErrorAction SilentlyContinue)) { throw 'Instale Python 3.11 ou superior.' }

Write-Host '== Instalando dependências da interface ==' -ForegroundColor Cyan
npm install

Write-Host '== Criando ambiente Python ==' -ForegroundColor Cyan
if (-not (Test-Path 'engine/.venv')) { py -3 -m venv engine/.venv }
& 'engine/.venv/Scripts/python.exe' -m pip install --upgrade pip
& 'engine/.venv/Scripts/python.exe' -m pip install -e './engine[test]'

Write-Host '== Prumo preparado para desenvolvimento ==' -ForegroundColor Green
Write-Host 'Para iniciar: .\scripts\dev.ps1'
