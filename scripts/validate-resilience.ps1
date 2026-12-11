param(
  [Parameter(Mandatory=$true)]
  [ValidateSet(1,24,72)]
  [int]$Hours,
  [Parameter(Mandatory=$true)]
  [string]$AppPath,
  [string]$LogPath = '.\prumo-resilience-log.csv',
  [int]$RestartIntervalHours = 6
)
$ErrorActionPreference = 'Stop'
$Base = 'http://127.0.0.1:18741'
$Duration = [TimeSpan]::FromHours($Hours)
$StartedAt = Get-Date
$EndAt = $StartedAt + $Duration
$Samples = [System.Collections.Generic.List[object]]::new()

function Test-EngineHealth {
  try {
    $r = Invoke-RestMethod -Uri "$Base/health" -TimeoutSec 2
    return ($r.status -eq 'ok')
  } catch { return $false }
}
function Test-EngineAuth {
  # Exercita o caminho AUTENTICADO com o token lido do disco (como a UI faz): /health sozinho não pega token
  # obsoleto após reinício do sidecar, e valida as travas permanentes do MANIFESTO PRUMO QUANT.
  try {
    $dir = if ($env:PRUMO_DATA_DIR) { $env:PRUMO_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'Prumo' }
    $token = (Get-Content (Join-Path $dir 'session.token') -Raw -ErrorAction Stop).Trim()
    $hdr = @{ Authorization = "Bearer $token" }
    $r = Invoke-RestMethod -Uri "$Base/api/v1/system/status" -Headers $hdr -TimeoutSec 3
    if ($r.order_execution -ne 'disabled') { return $false }
    $gov = Invoke-RestMethod -Uri "$Base/api/v1/governance/summary" -Headers $hdr -TimeoutSec 3
    return (
      $gov.authority -eq 'python_only' -and
      $gov.orders_enabled -eq $false -and
      $gov.entry_permitted -eq $false -and
      $gov.safety_locks.seed -eq 42 -and
      $gov.safety_locks.fail_closed -eq $true -and
      $gov.safety_locks.default_decision -eq 'AGUARDAR' -and
      $gov.b3_cost_audit.all_contract_specs_match_official_b3 -eq $true
    )
  } catch { return $false }
}
function Get-EngineProcess {
  $procs = Get-CimInstance Win32_Process -Filter "Name='prumo-engine.exe'"
  return @($procs | Where-Object { $_.ParentProcessId -eq $script:App.Id })
}
function Wait-Engine([bool]$Expected, [int]$TimeoutSeconds) {
  $until = (Get-Date).AddSeconds($TimeoutSeconds)
  do {
    $healthy = Test-EngineHealth
    if ($healthy -eq $Expected) { return $true }
    Start-Sleep -Seconds 2
  } while ((Get-Date) -lt $until)
  return $false
}

if (-not (Test-Path $AppPath)) { throw "Executável Prumo não encontrado: $AppPath" }
if (Test-Path $LogPath) { Remove-Item $LogPath -Force }
$script:App = Start-Process -FilePath (Resolve-Path $AppPath) -PassThru
Write-Host "Prumo iniciado. Teste de $Hours hora(s), até $EndAt." -ForegroundColor Cyan

try {
  if (-not (Wait-Engine $true 120)) { throw 'Engine não ficou saudável em até 120 segundos.' }
  $nextRestart = (Get-Date).AddHours($RestartIntervalHours)
  while ((Get-Date) -lt $EndAt) {
    if ($script:App.HasExited) { throw 'Aplicativo Prumo encerrou inesperadamente.' }
    if (-not (Test-EngineHealth)) { throw 'Engine perdeu saúde fora de uma janela de reinício controlado.' }
    if (-not (Test-EngineAuth)) { throw 'Engine saudável, mas a chamada autenticada com o token em disco falhou (token obsoleto?).' }

    $engine = Get-EngineProcess
    $engineMemory = 0
    $enginePid = $null
    if ($engine.Count -gt 0) {
      $enginePid = [int]$engine[0].ProcessId
      $p = Get-Process -Id $enginePid -ErrorAction SilentlyContinue
      if ($p) { $engineMemory = [math]::Round($p.WorkingSet64 / 1MB, 2) }
    }
    $appProcess = Get-Process -Id $script:App.Id -ErrorAction SilentlyContinue
    $appMemory = if ($appProcess) { [math]::Round($appProcess.WorkingSet64 / 1MB, 2) } else { 0 }
    $Samples.Add([pscustomobject]@{
      timestamp = (Get-Date).ToString('o'); engine_pid = $enginePid
      engine_memory_mb = $engineMemory; app_memory_mb = $appMemory
      engine_healthy = (Test-EngineHealth); engine_auth_ok = (Test-EngineAuth)
    })

    if ((Get-Date) -ge $nextRestart) {
      if ($engine.Count -eq 0) { throw 'Não foi possível localizar o processo sidecar filho para teste de crash.' }
      $oldPid = [int]$engine[0].ProcessId
      Write-Host "Simulando falha do sidecar PID $oldPid..." -ForegroundColor Yellow
      Stop-Process -Id $oldPid -Force
      Start-Sleep -Seconds 2
      if (-not (Wait-Engine $false 15)) { throw 'Engine não caiu após encerrar o sidecar; verifique porta/processo.' }
      if (-not (Wait-Engine $true 90)) { throw 'Supervisor Tauri não recuperou o Engine em até 90 segundos.' }
      $newEngine = Get-EngineProcess
      if ($newEngine.Count -eq 0 -or [int]$newEngine[0].ProcessId -eq $oldPid) {
        throw 'Engine respondeu, mas não foi possível confirmar um novo processo sidecar.'
      }
      $authUntil = (Get-Date).AddSeconds(30); while (-not (Test-EngineAuth) -and (Get-Date) -lt $authUntil) { Start-Sleep -Seconds 1 }
      if (-not (Test-EngineAuth)) { throw 'Após o reinício, a chamada autenticada falhou: token da UI obsoleto.' }
      Write-Host "Supervisor recuperou o Engine. Novo PID: $($newEngine[0].ProcessId)" -ForegroundColor Green
      $nextRestart = (Get-Date).AddHours($RestartIntervalHours)
    }
    Start-Sleep -Seconds 60
  }

  $Samples | Export-Csv -Path $LogPath -NoTypeInformation -Encoding UTF8
  Write-Host "Teste de $Hours hora(s) concluído. Log: $LogPath" -ForegroundColor Green
}
finally {
  $childPids = @(Get-EngineProcess | ForEach-Object { [int]$_.ProcessId })
  if (-not $script:App.HasExited) { Stop-Process -Id $script:App.Id -Force }
  Start-Sleep -Seconds 5
  $orphanPids = @($childPids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
  if ($orphanPids.Count -gt 0) {
    $orphanPids | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }
    Write-Warning 'Sidecar órfão detectado após encerrar o app; foi encerrado e o teste deve ser considerado reprovado.'
  }
}
