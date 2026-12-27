$ErrorActionPreference = "Stop"
Set-Location C:\Projetos\prumo

$mt5Py = "C:\Projetos\prumo\.venv-mt5\Scripts\python.exe"
if (-not (Test-Path $mt5Py)) {
    throw "FAIL_CLOSED_MISSING_MT5_VENV: $mt5Py"
}

$env:PRUMO_ORDERS_ENABLED = "false"
$env:PRUMO_FAIL_CLOSED   = "true"
$env:PRUMO_SEED           = "42"
$env:PYTHONHASHSEED       = "42"
$env:PRUMO_MT5_SYMBOL     = "WING27"

$lockPath = "C:\Projetos\prumo\artifacts\mt5_daily\.collect.lock"
$logDir   = "C:\Projetos\prumo\artifacts\mt5_daily\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

if (Test-Path $lockPath) {
    Write-Output "LOCK_PRESENT_SKIP"
    exit 0
}
New-Item -ItemType File -Path $lockPath | Out-Null

try {
    $logFile = Join-Path $logDir ("mt5_" + (Get-Date -Format "yyyyMMdd") + ".log")
    $outJson = & $mt5Py C:\Projetos\prumo\scripts\mt5_daily_collect.py 2>&1 | Tee-Object -FilePath $logFile
    $man = ($outJson | Select-Object -Last 1) | ConvertFrom-Json

    $csv = $man.csv_path
    $json = $csv -replace "\.csv$", "_manifest.json"
    $remoteDir = "/home/opc/prumo_dados/incoming/mt5_daily"

    ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 prumo-oci "set -euo pipefail; mkdir -p $remoteDir; df -h /dev/mapper/ocivolume-root | tail -n 1" | Tee-Object -FilePath $logFile -Append
    scp -o BatchMode=yes -o ConnectTimeout=15 $csv $json "prumo-oci:$remoteDir/"
    $leaf = Split-Path $csv -Leaf
    $remoteCmd = "set -euo pipefail; echo '$($man.sha256)  $remoteDir/$leaf' | sha256sum -c -"
    ssh -o BatchMode=yes -o ConnectTimeout=15 prumo-oci $remoteCmd | Tee-Object -FilePath $logFile -Append
}
finally {
    Remove-Item $lockPath -Force -ErrorAction SilentlyContinue
}