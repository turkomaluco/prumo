#!/usr/bin/env bash
# PRUMO QUANT — Rotina Pos-Fechamento B3 para VM prumo-oci (Oracle Linux 9.8 / .venv312)
# Conformidade MANIFESTO_PRUMO_QUANT.md v3.1:
# - Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true,
#   PRUMO_ORDERS_ENABLED=false, status AGUARDAR, WDO/SINACOR bloqueado (validated: false).
# - Isolamento de carga (Secao 11): flock exclusivo, DuckDB memory_limit='1GB' (<= 2.5GB), threads=2.
# - Indexacao append-only por pregao B3 com SHA-256; somente leitura nos arquivos brutos.
# - Este script NAO ativa nem altera timers systemd e NAO envia ordens reais.

set -euo pipefail

# 1) Carrega ambiente padrao da VM prumo-oci (~/.venv312 e variaveis congeladas)
ENV_FILE="${PRUMO_ENV_FILE:-$HOME/prumo_env.sh}"
if [[ ! -f "$ENV_FILE" ]]; then
  echo "BLOQUEADO (fail-closed): arquivo de ambiente ausente: $ENV_FILE" >&2
  exit 2
fi
# shellcheck source=/dev/null
source "$ENV_FILE"

# 2) Validacao fail-closed das travas permanentes do Manifesto v3.1
export PRUMO_SEED="${PRUMO_SEED:-42}"
export PYTHONHASHSEED="${PYTHONHASHSEED:-42}"
export PRUMO_FAIL_CLOSED="${PRUMO_FAIL_CLOSED:-true}"
export PRUMO_ORDERS_ENABLED="${PRUMO_ORDERS_ENABLED:-false}"

if [[ "$PRUMO_SEED" != "42" || "$PYTHONHASHSEED" != "42" ]]; then
  echo "BLOQUEADO (fail-closed): PRUMO_SEED/PYTHONHASHSEED violam 42" >&2
  exit 2
fi
if [[ "${PRUMO_FAIL_CLOSED,,}" != "true" || "${PRUMO_ORDERS_ENABLED,,}" != "false" ]]; then
  echo "BLOQUEADO (fail-closed): travas PRUMO_FAIL_CLOSED=true / PRUMO_ORDERS_ENABLED=false violadas" >&2
  exit 2
fi

PRUMO_REPO="${PRUMO_REPO:-$HOME/prumo}"
PRUMO_PYTHON="${PRUMO_PYTHON:-$HOME/.venv312/bin/python}"
PRUMO_DATA_ROOT="${PRUMO_DATA_ROOT:-/home/opc/prumo_dados}"
DUCKDB_MEM="${PRUMO_DUCKDB_MEMORY_LIMIT:-1GB}"
DUCKDB_THREADS="${PRUMO_DUCKDB_THREADS:-2}"

if [[ ! -d "$PRUMO_REPO" ]]; then
  echo "BLOQUEADO (fail-closed): PRUMO_REPO ausente: $PRUMO_REPO" >&2
  exit 2
fi
if [[ ! -x "$PRUMO_PYTHON" ]]; then
  echo "BLOQUEADO (fail-closed): interpretador .venv312 ausente/nao executavel: $PRUMO_PYTHON" >&2
  exit 2
fi

# 3) Parse de argumentos (padrao seguro: pregao corrente em America/Sao_Paulo)
SESSION_DATE="$(TZ=America/Sao_Paulo date +%Y-%m-%d)"
DRY_RUN="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --session)
      SESSION_DATE="${2:-}"
      shift 2
      ;;
    --dry-run)
      DRY_RUN="true"
      shift
      ;;
    *)
      echo "BLOQUEADO (fail-closed): argumento desconhecido: $1" >&2
      exit 2
      ;;
  esac
done

if [[ ! "$SESSION_DATE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
  echo "BLOQUEADO (fail-closed): --session deve seguir YYYY-MM-DD (recebido: $SESSION_DATE)" >&2
  exit 2
fi

# 4) Diretorios de indice, logs e lock exclusivo (Secao 11 — isolamento de carga)
INDEX_DIR="$PRUMO_DATA_ROOT/post_close_index"
LOG_DIR="$PRUMO_DATA_ROOT/logs"
CATALOG_DIR="$PRUMO_DATA_ROOT/catalog"
LOCK_FILE="$INDEX_DIR/.post_close_timer.lock"
INDEX_JSONL="$INDEX_DIR/sessions_sha256_index.jsonl"
INCOMING_DIR="$PRUMO_DATA_ROOT/incoming/mt5_daily"
PARQUET_DIR="$PRUMO_DATA_ROOT/parquet"

mkdir -p "$INDEX_DIR" "$LOG_DIR" "$CATALOG_DIR"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "BLOQUEADO (isolamento de carga v3.1): outra instancia pos-fechamento ja esta ativa ($LOCK_FILE)" >&2
  exit 3
fi

RUN_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
SESSION_COMPACT="${SESSION_DATE//-/}"
SESSION_REPORT="$INDEX_DIR/session_${SESSION_COMPACT}_audit_seed42.json"

if [[ "$DRY_RUN" == "true" ]]; then
  "$PRUMO_PYTHON" - "$SESSION_DATE" "$RUN_UTC" "$PRUMO_REPO" "$PRUMO_DATA_ROOT" "$DUCKDB_MEM" "$DUCKDB_THREADS" <<'PY'
import json, sys
session_date, run_utc, repo, data_root, mem, threads = sys.argv[1:7]
print(json.dumps({
    "mode": "DRY_RUN",
    "session_date_brt": session_date,
    "run_utc": run_utc,
    "prumo_repo": repo,
    "prumo_data_root": data_root,
    "duckdb_memory_limit": mem,
    "duckdb_threads": int(threads),
    "operational_decision": "AGUARDAR",
    "orders_enabled": False,
    "fail_closed": True,
    "wdo_costs_validated": False,
    "prumo_seed": 42,
}, indent=2, ensure_ascii=False))
PY
  exit 0
fi

cd "$PRUMO_REPO"

# 5) Indexacao SHA-256 dos artefatos WIN do pregao (WDO explicitamente bloqueado/excluido)
"$PRUMO_PYTHON" - "$SESSION_DATE" "$SESSION_COMPACT" "$RUN_UTC" "$INCOMING_DIR" "$PARQUET_DIR" "$SESSION_REPORT" "$INDEX_JSONL" <<'PY'
import hashlib, json, os, re, sys
from pathlib import Path

session_date, ymd, run_utc, incoming_dir_s, parquet_dir_s, report_path_s, index_jsonl_s = sys.argv[1:8]
incoming_dir = Path(incoming_dir_s)
parquet_dir = Path(parquet_dir_s)
report_path = Path(report_path_s)
index_jsonl = Path(index_jsonl_s)

wdo_re = re.compile(r"(^|[/_-])(WDO|DOL)", re.IGNORECASE)
win_re = re.compile(r"(^|[/_-])WIN", re.IGNORECASE)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


matched_win = []
blocked_wdo = []

if incoming_dir.is_dir():
    for p in sorted(incoming_dir.iterdir()):
        if not p.is_file():
            continue
        if ymd not in p.name and session_date not in p.name:
            continue
        if wdo_re.search(p.name):
            blocked_wdo.append(p.name)
            continue
        if win_re.search(p.name):
            matched_win.append({
                "file": p.name,
                "path": str(p.resolve()),
                "size_bytes": p.stat().st_size,
                "sha256": sha256_file(p),
            })

payload = {
    "schema_version": "prumo-oci-post-close-session-v1",
    "session_date_brt": session_date,
    "run_utc": run_utc,
    "status": "INDEXED" if matched_win else "NO_WIN_SESSION_FILES",
    "matched_win_files": matched_win,
    "blocked_wdo_files": blocked_wdo,
    "parquet_root_present": parquet_dir.is_dir(),
    "governance": {
        "prumo_seed": 42,
        "pythonhashseed": 42,
        "fail_closed": True,
        "orders_enabled": False,
        "entry_permitted": False,
        "operational_decision": "AGUARDAR",
        "wdo_costs_validated": False,
    },
}

tmp_report = report_path.with_suffix(report_path.suffix + ".tmp")
tmp_report.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
os.replace(tmp_report, report_path)

report_sha = sha256_file(report_path)
index_entry = {
    "session_date_brt": session_date,
    "run_utc": run_utc,
    "status": payload["status"],
    "win_files_count": len(matched_win),
    "blocked_wdo_count": len(blocked_wdo),
    "session_report_path": str(report_path.resolve()),
    "session_report_sha256": report_sha,
    "operational_decision": "AGUARDAR",
    "orders_enabled": False,
    "fail_closed": True,
}
with index_jsonl.open("a", encoding="utf-8", newline="\n") as fh:
    fh.write(json.dumps(index_entry, sort_keys=True, ensure_ascii=False) + "\n")
    fh.flush()
    os.fsync(fh.fileno())

print(json.dumps(index_entry, indent=2, ensure_ascii=False))
PY

# 6) Atualiza catalogo SQLite somente-leitura caso existam Parquets no diretorio de dados
if [[ -d "$PARQUET_DIR" ]] && find "$PARQUET_DIR" -maxdepth 4 -name '*.parquet' -print -quit | grep -q .; then
  "$PRUMO_PYTHON" "$PRUMO_REPO/scripts/catalog_and_leak_test.py" \
    --data-dir "$PARQUET_DIR" \
    --db "$CATALOG_DIR/parquet_catalog_oci_seed42.sqlite3" \
    --out-json "$CATALOG_DIR/parquet_catalog_oci_last_seed42.json" \
    --threads "$DUCKDB_THREADS" > "$LOG_DIR/post_close_catalog_${SESSION_COMPACT}.log" 2>&1
fi
