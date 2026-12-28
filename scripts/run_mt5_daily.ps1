[CmdletBinding()]
param(
    [string]$TargetDay = "",
    [switch]$Force
)

$ErrorActionPreference = "Stop"
Set-Location C:\Projetos\prumo

$mt5Py = "C:\Projetos\prumo\.venv-mt5\Scripts\python.exe"
$env:PRUMO_ORDERS_ENABLED = "false"
$env:PRUMO_FAIL_CLOSED    = "true"
$env:PRUMO_SEED           = "42"
$env:PYTHONHASHSEED       = "42"
$env:PRUMO_MT5_SYMBOL     = "WING27"

if ($env:PRUMO_MT5_SYMBOL -match '^(WDO|DOL)') {
    throw "FAIL_CLOSED_WDO_BLOCKED: contrato WDO/SINACOR bloqueado (validated: false)."
}

$outDir    = "C:\Projetos\prumo\artifacts\mt5_daily"
$logDir    = Join-Path $outDir "logs"
$lockPath  = Join-Path $outDir ".collect.lock"
$remoteDir = "/home/opc/prumo_dados/incoming/mt5_daily"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$logFile = Join-Path $logDir ("mt5_" + (Get-Date -Format "yyyyMMdd") + ".log")

function Send-PrumoAlert {
    param([string]$Message)
    $stamp = Get-Date -Format "yyyyMMdd_HHmmss"
    $alertFile = Join-Path $logDir "ALERTA_FALHA_$stamp.txt"
    $body = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] FALHA COLETA MT5 (AGUARDAR/fail-closed)`n$Message"
    Set-Content -Path $alertFile -Value $body -Encoding ASCII
    Add-Content -Path $logFile -Value $body -Encoding ASCII

    try {
        Add-Type -AssemblyName System.Windows.Forms
        $ni = New-Object System.Windows.Forms.NotifyIcon
        $ni.Icon = [System.Drawing.SystemIcons]::Warning
        $ni.BalloonTipTitle = "Prumo MT5 - Falha na Coleta"
        $ni.BalloonTipText = $Message.Substring(0, [Math]::Min(200, $Message.Length))
        $ni.Visible = $true
        $ni.ShowBalloonTip(8000)
        Start-Sleep -Seconds 2
        $ni.Dispose()
    } catch {
        Add-Content -Path $logFile -Value ("[WARN_NOTIFY_ICON] " + $_.Exception.Message) -Encoding ASCII
    }
}

# Isola dia forcado (parametro -TargetDay tem precedencia sobre env) e limpa env antes do loop
$forcedDay = if (-not [string]::IsNullOrWhiteSpace($TargetDay)) {
    $TargetDay.Trim()
} elseif (-not [string]::IsNullOrWhiteSpace($env:PRUMO_TARGET_DAY)) {
    $env:PRUMO_TARGET_DAY.Trim()
} else {
    ""
}
Remove-Item Env:PRUMO_TARGET_DAY -ErrorAction SilentlyContinue

if ($forcedDay -and ($forcedDay -notmatch '^\d{4}-\d{2}-\d{2}$')) {
    throw "FAIL_CLOSED_INVALID_TARGET_DAY: '$forcedDay' (esperado YYYY-MM-DD)."
}

if (Test-Path $lockPath) {
    Write-Output "LOCK_PRESENT_SKIP"
    exit 0
}
New-Item -ItemType File -Path $lockPath | Out-Null

$targets        = 0
$collected      = 0
$uploaded       = 0
$verified       = 0
$failed         = 0
$skippedExists  = 0
$skippedHoliday = 0
$failedDetails  = @()
$summaryLogged  = $false

try {
    if (-not (Test-Path $mt5Py)) {
        throw "FAIL_CLOSED_MISSING_MT5_VENV: $mt5Py"
    }

    $mt5Proc = Get-Process -Name "terminal64" -ErrorAction SilentlyContinue
    if (-not $mt5Proc) {
        throw "FAIL_CLOSED_MT5_NOT_RUNNING: terminal64.exe nao encontrado na sessao."
    }

    $targetDays = @()
    if ($forcedDay) {
        $targetDays += $forcedDay
    } else {
        $cursor = (Get-Date).Date
        if ((Get-Date).Hour -lt 19) {
            $cursor = $cursor.AddDays(-1)
        }
        for ($i = 0; $i -lt 12 -and $targetDays.Count -lt 7; $i++) {
            $d = $cursor.AddDays(-$i)
            if ($d.DayOfWeek -ne [DayOfWeek]::Saturday -and $d.DayOfWeek -ne [DayOfWeek]::Sunday) {
                $targetDays += $d.ToString("yyyy-MM-dd")
            }
        }
        [array]::Reverse($targetDays)
    }
    $targets = $targetDays.Count

    ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 prumo-oci "set -euo pipefail; mkdir -p $remoteDir; df -h /dev/mapper/ocivolume-root | tail -n 1" | Tee-Object -FilePath $logFile -Append
    if ($LASTEXITCODE -ne 0) {
        throw "FAIL_CLOSED_SSH_PREFLIGHT: exit=$LASTEXITCODE"
    }

    foreach ($day in $targetDays) {
        Remove-Item Env:PRUMO_TARGET_DAY -ErrorAction SilentlyContinue

        $ymd = $day -replace "-", ""
        $expectedCsv = Join-Path $outDir ("WING27_M1_" + $ymd + ".csv")
        if ((Test-Path $expectedCsv) -and (-not $Force.IsPresent) -and (-not $forcedDay)) {
            $skippedExists++
            Add-Content -Path $logFile -Value "SKIP_EXISTS: $day" -Encoding ASCII
            continue
        }

        $outTmp = [System.IO.Path]::GetTempFileName()
        $errTmp = [System.IO.Path]::GetTempFileName()
        $pyExit = -1
        $outLines = @()
        $errText = ""
        $proc = $null

        try {
            $env:PRUMO_TARGET_DAY = $day
            $proc = Start-Process -FilePath $mt5Py -ArgumentList "C:\Projetos\prumo\scripts\mt5_daily_collect.py" -NoNewWindow -Wait -PassThru -RedirectStandardOutput $outTmp -RedirectStandardError $errTmp
            $pyExit = $proc.ExitCode
            $outLines = if (Test-Path $outTmp) { Get-Content -Path $outTmp } else { @() }
            $errText  = if (Test-Path $errTmp) { Get-Content -Path $errTmp -Raw } else { "" }
        }
        finally {
            Remove-Item Env:PRUMO_TARGET_DAY -ErrorAction SilentlyContinue
            if ($null -ne $proc) { $proc.Dispose() }
            Remove-Item $outTmp, $errTmp -Force -ErrorAction SilentlyContinue
        }

        if ($pyExit -ne 0) {
            $failed++
            $failedDetails += "$day (py_exit=$pyExit)"
            $errOneLine = ($errText -replace "[\r\n]+", " | ").Trim()
            Add-Content -Path $logFile -Value "PY_EXIT_${pyExit}_SKIP: $day | $errOneLine" -Encoding ASCII
            continue
        }

        $lastLine = ($outLines | Select-Object -Last 1)
        if (-not $lastLine -or ($lastLine -notmatch '"bars"')) {
            $failed++
            $failedDetails += "$day (invalid_json)"
            Add-Content -Path $logFile -Value "NO_BARS_OR_INVALID_JSON: $day ($lastLine)" -Encoding ASCII
            continue
        }

        Add-Content -Path $logFile -Value $lastLine -Encoding ASCII
        $man = $lastLine | ConvertFrom-Json
        if ($man.status -eq "NON_TRADING_DAY_SKIP") {
            $skippedHoliday++
            Add-Content -Path $logFile -Value "NON_TRADING_DAY_SKIP: $day" -Encoding ASCII
            continue
        }
        if ([int]$man.bars -le 0) {
            $failed++
            $failedDetails += "$day (zero_bars)"
            Add-Content -Path $logFile -Value "ZERO_BARS_FAIL: $day" -Encoding ASCII
            continue
        }

        $collected++
        $csv = $man.csv_path
        $json = $csv -replace "\.csv$", "_manifest.json"
        scp -o BatchMode=yes -o ConnectTimeout=15 $csv $json "prumo-oci:$remoteDir/"
        if ($LASTEXITCODE -ne 0) {
            $failed++
            $failedDetails += "$day (scp_exit=$LASTEXITCODE)"
            throw "SCP_FAILED: $csv (exit=$LASTEXITCODE)"
        }
        $uploaded++

        $leaf = Split-Path $csv -Leaf
        $sha = $man.sha256
        $remoteCmd = "set -euo pipefail; printf '%s  %s/%s\n' '$sha' '$remoteDir' '$leaf' | sha256sum -c -"
        ssh -o BatchMode=yes -o ConnectTimeout=15 prumo-oci $remoteCmd | Tee-Object -FilePath $logFile -Append
        if ($LASTEXITCODE -ne 0) {
            $failed++
            $failedDetails += "$day (sha256_exit=$LASTEXITCODE)"
            throw "SHA256_VERIFY_FAILED: $leaf (exit=$LASTEXITCODE)"
        }
        $verified++
    }

    $summaryLine = "SUMMARY: targets=$targets collected=$collected uploaded=$uploaded verified=$verified failed=$failed skipped_exists=$skippedExists skipped_holiday=$skippedHoliday"
    Add-Content -Path $logFile -Value $summaryLine -Encoding ASCII
    Write-Output $summaryLine
    $summaryLogged = $true

    if ($failed -gt 0) {
        $failStr = ($failedDetails -join ", ")
        throw "FAIL_CLOSED_COLLECTION_ERRORS: $summaryLine | Falhas: $failStr"
    }
    if ($verified -eq 0) {
        if (($targets -gt 0) -and (($skippedExists + $skippedHoliday) -eq $targets)) {
            $okNoNew = "STATUS_OK_NO_NEW_SESSIONS: $summaryLine (todos os $targets dias em SKIP_EXISTS=$skippedExists ou NON_TRADING_DAY_SKIP=$skippedHoliday)"
            Add-Content -Path $logFile -Value $okNoNew -Encoding ASCII
            Write-Output $okNoNew
        } else {
            $failStr = if ($failedDetails.Count -gt 0) { $failedDetails -join ", " } else { "nenhum arquivo novo verificado" }
            throw "FAIL_CLOSED_ZERO_VERIFIED: $summaryLine | Detalhe: $failStr"
        }
    }
}
catch {
    Remove-Item Env:PRUMO_TARGET_DAY -ErrorAction SilentlyContinue
    if (-not $summaryLogged) {
        $summaryLine = "SUMMARY: targets=$targets collected=$collected uploaded=$uploaded verified=$verified failed=$failed skipped_exists=$skippedExists skipped_holiday=$skippedHoliday"
        Add-Content -Path $logFile -Value $summaryLine -Encoding ASCII
    }
    Send-PrumoAlert -Message $_.Exception.Message
    throw
}
finally {
    Remove-Item Env:PRUMO_TARGET_DAY -ErrorAction SilentlyContinue
    Remove-Item $lockPath -Force -ErrorAction SilentlyContinue
}
