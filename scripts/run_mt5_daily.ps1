$ErrorActionPreference = "Stop"
Set-Location C:\Projetos\prumo

$mt5Py = "C:\Projetos\prumo\.venv-mt5\Scripts\python.exe"
$env:PRUMO_ORDERS_ENABLED = "false"
$env:PRUMO_FAIL_CLOSED   = "true"
$env:PRUMO_SEED           = "42"
$env:PYTHONHASHSEED       = "42"
$env:PRUMO_MT5_SYMBOL     = "WING27"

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
    }
}

if (Test-Path $lockPath) {
    Write-Output "LOCK_PRESENT_SKIP"
    exit 0
}
New-Item -ItemType File -Path $lockPath | Out-Null

try {
    if (-not (Test-Path $mt5Py)) {
        throw "FAIL_CLOSED_MISSING_MT5_VENV: $mt5Py"
    }

    $mt5Proc = Get-Process -Name "terminal64" -ErrorAction SilentlyContinue
    if (-not $mt5Proc) {
        throw "FAIL_CLOSED_MT5_NOT_RUNNING: terminal64.exe nao encontrado na sessao."
    }

    $targetDays = @()
    if ($env:PRUMO_TARGET_DAY) {
        $targetDays += $env:PRUMO_TARGET_DAY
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

    ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 prumo-oci "set -euo pipefail; mkdir -p $remoteDir; df -h /dev/mapper/ocivolume-root | tail -n 1" | Tee-Object -FilePath $logFile -Append

    foreach ($day in $targetDays) {
        $ymd = $day -replace "-", ""
        $expectedCsv = Join-Path $outDir ("WING27_M1_" + $ymd + ".csv")
        if ((Test-Path $expectedCsv) -and (-not $env:PRUMO_TARGET_DAY)) {
            Add-Content -Path $logFile -Value "SKIP_EXISTS: $day" -Encoding ASCII
            continue
        }

        $env:PRUMO_TARGET_DAY = $day
        $outTmp = [System.IO.Path]::GetTempFileName()
        $errTmp = [System.IO.Path]::GetTempFileName()
        $proc = Start-Process -FilePath $mt5Py -ArgumentList "C:\Projetos\prumo\scripts\mt5_daily_collect.py" -NoNewWindow -Wait -PassThru -RedirectStandardOutput $outTmp -RedirectStandardError $errTmp
        $pyExit = $proc.ExitCode
        $outLines = if (Test-Path $outTmp) { Get-Content -Path $outTmp } else { @() }
        $errText  = if (Test-Path $errTmp) { Get-Content -Path $errTmp -Raw } else { "" }
        Remove-Item $outTmp, $errTmp -Force -ErrorAction SilentlyContinue

        if ($pyExit -ne 0) {
            $errOneLine = ($errText -replace "[\r\n]+", " | ").Trim()
            Add-Content -Path $logFile -Value "PY_EXIT_${pyExit}_SKIP: $day | $errOneLine" -Encoding ASCII
            continue
        }

        $lastLine = ($outLines | Select-Object -Last 1)
        if (-not $lastLine -or ($lastLine -notmatch '"bars"')) {
            Add-Content -Path $logFile -Value "NO_BARS_OR_HOLIDAY_SKIP: $day ($lastLine)" -Encoding ASCII
            continue
        }

        Add-Content -Path $logFile -Value $lastLine -Encoding ASCII
        $man = $lastLine | ConvertFrom-Json
        if ([int]$man.bars -le 0) {
            Add-Content -Path $logFile -Value "ZERO_BARS_SKIP: $day" -Encoding ASCII
            continue
        }

        $csv = $man.csv_path
        $json = $csv -replace "\.csv$", "_manifest.json"
        scp -o BatchMode=yes -o ConnectTimeout=15 $csv $json "prumo-oci:$remoteDir/"
        if ($LASTEXITCODE -ne 0) { throw "SCP_FAILED: $csv" }
        $leaf = Split-Path $csv -Leaf
        $sha = $man.sha256
        $remoteCmd = "set -euo pipefail; printf '%s  %s/%s\n' '$sha' '$remoteDir' '$leaf' | sha256sum -c -"
        ssh -o BatchMode=yes -o ConnectTimeout=15 prumo-oci $remoteCmd | Tee-Object -FilePath $logFile -Append
        if ($LASTEXITCODE -ne 0) { throw "SHA256_VERIFY_FAILED: $leaf" }
    }
    Remove-Item Env:PRUMO_TARGET_DAY -ErrorAction SilentlyContinue
}
catch {
    Remove-Item Env:PRUMO_TARGET_DAY -ErrorAction SilentlyContinue
    Send-PrumoAlert -Message $_.Exception.Message
    throw
}
finally {
    Remove-Item $lockPath -Force -ErrorAction SilentlyContinue
}