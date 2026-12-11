#!/usr/bin/env bash
set -euo pipefail

# Uso: bash scripts/cloud-run.sh /caminho/para/WIN_M5.csv WIN 72
CSV_PATH="${1:-}"
SYMBOL="${2:-WIN}"
HOURS="${3:-72}"

if [[ -z "$CSV_PATH" || ! -f "$CSV_PATH" ]]; then
  echo "Erro: informe o caminho de um CSV OHLCV válido como 1o argumento."
  echo "Exemplo: bash scripts/cloud-run.sh ./dados/WIN_M5.csv WIN 72"
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

python3 -m venv engine/.venv
./engine/.venv/bin/python -m pip install --upgrade pip
./engine/.venv/bin/python -m pip install -e "./engine[ai,test]"

mkdir -p logs
LOG_FILE="logs/prumo-cloud-${SYMBOL}-$(date -u +%Y%m%dT%H%M%SZ).log"

export PRUMO_SEED=42
export PYTHONHASHSEED=42
export PRUMO_FAIL_CLOSED=true
export PRUMO_ORDERS_ENABLED=false

nohup ./engine/.venv/bin/python -m prumo_engine.batch_research   --csv "$CSV_PATH"   --symbol "$SYMBOL"   --hours "$HOURS"   --ai-audit > "$LOG_FILE" 2>&1 &

PID=$!
echo "Prumo Cloud Runner iniciado (PID=$PID, duracao=${HOURS}h)."
echo "Acompanhe com: tail -f $LOG_FILE"
