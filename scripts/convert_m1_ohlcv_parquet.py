"""Conversor DuckDB em streaming de CSV MT5 M1 OHLCV (familia WIN) para Parquet ZSTD particionado por ano.

Conformidade constitucional (MANIFESTO_PRUMO_QUANT.md v3.1):
- Somente leitura sobre o CSV bruto (jamais apaga ou altera dados originais).
- Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true,
  PRUMO_ORDERS_ENABLED=false, entry_permitted=false, decisao AGUARDAR, WDO/SINACOR bloqueado.
- Orcamento de memoria v3.1: DuckDB memory_limit='1GB' (teto <= 2.5GB) e threads <= 2.
- Schema alinhado ao padrao canonico M1 (`data/parquet/m1/WIN$/year=YYYY/data.parquet`):
  datetime (UTC, convertido de America/Sao_Paulo UTC-03:00), open, high, low, close,
  tickvol, vol, spread, symbol, series_type.
- Fail-closed contra duplicatas de timestamp, OHLC invalido, volume negativo e contratos WDO.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import duckdb  # noqa: E402

from prumo_engine import hardware_budget, policy_loader, safety  # noqa: E402

SCHEMA_VERSION = "prumo-mt5-m1-duckdb-zstd-v1"
HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming
_MEM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(MB|MIB|GB|GIB)\s*$", re.IGNORECASE)


def sha256_file_stream(path: Path, chunk_bytes: int = HASH_CHUNK_BYTES) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_bytes)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_memory_limit_gb(spec: str) -> float:
    m = _MEM_RE.match(spec or "")
    if not m:
        raise ValueError(f"memory_limit invalido: {spec!r}")
    val = float(m.group(1))
    unit = m.group(2).upper()
    if val <= 0.0:
        raise ValueError(f"memory_limit deve ser positivo: {spec!r}")
    return (val / 1024.0) if unit in {"MB", "MIB"} else val


def _validate_symbol_fail_closed(symbol: str) -> str:
    clean = (symbol or "").strip().upper()
    if not clean:
        raise ValueError("BLOQUEADO (fail-closed): symbol vazio.")
    if clean.startswith("WDO") or clean.startswith("DOL"):
        raise ValueError(f"BLOQUEADO (fail-closed): {clean} bloqueado por politica v3.1 (WDO/SINACOR validated=false).")
    if not clean.startswith("WIN"):
        raise ValueError(f"BLOQUEADO (fail-closed): apenas contratos familia WIN permitidos (recebido: {clean!r}).")
    return clean


def _sql_quote(text: str) -> str:
    return text.replace("'", "''")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def convert_mt5_m1_csv_duckdb(
    *,
    input_csv: Path,
    out_dir: Path,
    audit_json_path: Path | None = None,
    symbol: str = "WIN@D",
    series_type: str = "difference_adjusted_continuous",
    memory_limit: str | None = None,
    threads: int = 2,
) -> dict[str, Any]:
    """Converte CSV MT5 M1 OHLCV da familia WIN para Parquet ZSTD particionado por ano via DuckDB."""
    locks = safety.assert_runtime_safety_locks()
    policy = policy_loader.load_validation_thresholds()
    hb = policy["hardware_budget"]
    policy_cap_gb = float(hb["max_ram_gb_per_process"])
    eff_mem = str(hb["duckdb_memory_limit"]) if not memory_limit else memory_limit.strip().upper()
    eff_mem_gb = _parse_memory_limit_gb(eff_mem)
    if eff_mem_gb > policy_cap_gb:
        raise ValueError(
            f"BLOQUEADO (conflito constitucional v3.1): memory_limit={eff_mem!r} ({eff_mem_gb:.2f} GB) "
            f"> max_ram_gb_per_process={policy_cap_gb:.2f} GB."
        )
    eff_threads = hardware_budget.clamp_workers(int(threads))
    clean_symbol = _validate_symbol_fail_closed(symbol)
    hardware_budget.enforce_memory_budget(context="convert_m1_ohlcv_pre")

    if not input_csv.is_file():
        raise FileNotFoundError(f"BLOQUEADO (fail-closed): CSV de origem nao encontrado: {input_csv}")

    source_sha = sha256_file_stream(input_csv)
    audit_path = audit_json_path or (out_dir / f"{clean_symbol.replace('$', 'S')}_m1_audit_seed42.json")

    con = duckdb.connect(database=":memory:")
    try:
        con.execute(f"SET memory_limit='{eff_mem}';")
        con.execute(f"SET threads={eff_threads};")
        con.execute("SET preserve_insertion_order=false;")
        con.execute("SET TimeZone='UTC';")

        csv_q = _sql_quote(str(input_csv.resolve()))
        sym_q = _sql_quote(clean_symbol)
        st_q = _sql_quote(series_type)

        con.execute(f"CREATE TEMP VIEW raw_m1 AS SELECT * FROM read_csv_auto('{csv_q}', header=true);")
        cols = [str(r[0]) for r in con.execute("DESCRIBE raw_m1;").fetchall()]
        required = {"<DATE>", "<TIME>", "<OPEN>", "<HIGH>", "<LOW>", "<CLOSE>", "<TICKVOL>", "<VOL>", "<SPREAD>"}
        missing = sorted(required - set(cols))
        if missing:
            raise ValueError(f"BLOQUEADO (fail-closed): colunas MT5 M1 obrigatorias ausentes: {missing}")

        # BRT (America/Sao_Paulo, fixo UTC-03:00 em 2021-2026) -> UTC (+3h), alinhado ao schema de WIN$/year=YYYY
        con.execute(
            f"""
            CREATE TEMP VIEW norm_m1 AS
            SELECT
                CAST(
                    (strptime(REPLACE(CAST("<DATE>" AS VARCHAR), '.', '-') || ' ' || CAST("<TIME>" AS VARCHAR), '%Y-%m-%d %H:%M:%S') + INTERVAL 3 HOUR)
                    AS TIMESTAMPTZ
                ) AS datetime,
                EXTRACT(YEAR FROM strptime(REPLACE(CAST("<DATE>" AS VARCHAR), '.', '-') || ' ' || CAST("<TIME>" AS VARCHAR), '%Y-%m-%d %H:%M:%S'))::INTEGER AS brt_year,
                CAST("<OPEN>" AS DOUBLE) AS open,
                CAST("<HIGH>" AS DOUBLE) AS high,
                CAST("<LOW>" AS DOUBLE) AS low,
                CAST("<CLOSE>" AS DOUBLE) AS close,
                CAST("<TICKVOL>" AS BIGINT) AS tickvol,
                CAST("<VOL>" AS BIGINT) AS vol,
                CAST("<SPREAD>" AS INTEGER) AS spread,
                CAST('{sym_q}' AS VARCHAR) AS symbol,
                CAST('{st_q}' AS VARCHAR) AS series_type
            FROM raw_m1;
            """
        )

        qa = con.execute(
            """
            SELECT
                COUNT(*) AS total_rows,
                COUNT(DISTINCT datetime) AS distinct_ts,
                SUM(CASE WHEN datetime IS NULL OR open IS NULL OR high IS NULL OR low IS NULL OR close IS NULL THEN 1 ELSE 0 END) AS null_rows,
                SUM(CASE WHEN high < GREATEST(open, close) OR low > LEAST(open, close) OR high < low THEN 1 ELSE 0 END) AS bad_ohlc,
                SUM(CASE WHEN tickvol < 0 OR vol < 0 THEN 1 ELSE 0 END) AS neg_vol,
                SUM(CASE WHEN ABS(close / 5.0 - ROUND(close / 5.0)) > 1e-6 THEN 1 ELSE 0 END) AS off_tick_close,
                CAST(MIN(datetime) AS VARCHAR) AS min_utc,
                CAST(MAX(datetime) AS VARCHAR) AS max_utc
            FROM norm_m1;
            """
        ).fetchone()

        total_rows, distinct_ts, null_rows, bad_ohlc, neg_vol, off_tick_close, min_utc, max_utc = (
            int(qa[0]),
            int(qa[1]),
            int(qa[2] or 0),
            int(qa[3] or 0),
            int(qa[4] or 0),
            int(qa[5] or 0),
            qa[6],
            qa[7],
        )
        duplicates = total_rows - distinct_ts
        if total_rows <= 0 or duplicates > 0 or null_rows > 0 or bad_ohlc > 0 or neg_vol > 0:
            raise ValueError(
                f"BLOQUEADO (fail-closed higiene OHLCV): total_rows={total_rows}, duplicates={duplicates}, "
                f"null_rows={null_rows}, bad_ohlc={bad_ohlc}, neg_vol={neg_vol}"
            )

        years = [int(r[0]) for r in con.execute("SELECT DISTINCT brt_year FROM norm_m1 ORDER BY 1;").fetchall()]
        out_dir.mkdir(parents=True, exist_ok=True)
        partitions: list[dict[str, Any]] = []

        for yr in years:
            part_dir = out_dir / f"year={yr}"
            part_dir.mkdir(parents=True, exist_ok=True)
            final_pq = part_dir / "data.parquet"
            tmp_pq = part_dir / "data.parquet.tmp"
            if tmp_pq.exists():
                tmp_pq.unlink()
            tmp_q = _sql_quote(str(tmp_pq.resolve()))
            con.execute(
                f"""
                COPY (
                    SELECT datetime, open, high, low, close, tickvol, vol, spread, symbol, series_type
                    FROM norm_m1
                    WHERE brt_year = {yr}
                    ORDER BY datetime ASC
                ) TO '{tmp_q}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000);
                """
            )
            os.replace(tmp_pq, final_pq)
            yr_stats = con.execute(
                f"""
                SELECT COUNT(*), CAST(MIN(datetime) AS VARCHAR), CAST(MAX(datetime) AS VARCHAR)
                FROM read_parquet('{_sql_quote(str(final_pq.resolve()))}');
                """
            ).fetchone()
            partitions.append(
                {
                    "year": yr,
                    "path": str(final_pq.resolve()),
                    "rel_path": f"year={yr}/data.parquet",
                    "rows": int(yr_stats[0]),
                    "min_datetime_utc": yr_stats[1],
                    "max_datetime_utc": yr_stats[2],
                    "size_bytes": final_pq.stat().st_size,
                    "sha256": sha256_file_stream(final_pq),
                    "compression": "ZSTD",
                }
            )
    finally:
        con.close()

    hw_post = hardware_budget.enforce_memory_budget(context="convert_m1_ohlcv_post")
    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "PASS",
        "symbol": clean_symbol,
        "series_type": series_type,
        "source_csv": str(input_csv.resolve()),
        "source_sha256": source_sha,
        "output_dir": str(out_dir.resolve()),
        "compression": "ZSTD",
        "schema_columns": ["datetime", "open", "high", "low", "close", "tickvol", "vol", "spread", "symbol", "series_type"],
        "timezone_conversion": {
            "source_tz": "America/Sao_Paulo (UTC-03:00 fixed, no DST 2021-2026)",
            "stored_tz": "UTC",
        },
        "hygiene": {
            "total_rows": total_rows,
            "distinct_timestamps": distinct_ts,
            "duplicates": duplicates,
            "null_rows": null_rows,
            "bad_ohlc_rows": bad_ohlc,
            "negative_volume_rows": neg_vol,
            "off_tick_5pt_close_rows": off_tick_close,
            "min_datetime_utc": min_utc,
            "max_datetime_utc": max_utc,
        },
        "partitions": partitions,
        "duckdb": {
            "version": duckdb.__version__,
            "memory_limit": eff_mem,
            "memory_limit_gb": round(eff_mem_gb, 4),
            "policy_max_ram_gb": policy_cap_gb,
            "threads": eff_threads,
        },
        "governance": {
            "policy_sha256": policy["_sha256"],
            "prumo_seed": locks["seed"],
            "pythonhashseed": 42,
            "fail_closed": True,
            "orders_enabled": False,
            "entry_permitted": False,
            "operational_decision": "AGUARDAR",
            "wdo_costs_validated": False,
        },
        "hardware": hw_post,
    }
    _atomic_write_json(audit_path, report)
    report["audit_json"] = str(audit_path.resolve())
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Converte CSV MT5 M1 OHLCV (familia WIN) para Parquet ZSTD particionado por ano via DuckDB."
    )
    parser.add_argument("--input", required=True, type=Path, help="CSV MT5 M1 de origem.")
    parser.add_argument("--out-dir", required=True, type=Path, help="Diretorio isolado de saida (year=YYYY/data.parquet).")
    parser.add_argument("--audit-json", type=Path, default=None, help="JSON de auditoria SHA-256.")
    parser.add_argument("--symbol", default="WIN@D", help="Simbolo familia WIN (WDO bloqueado fail-closed).")
    parser.add_argument("--series-type", default="difference_adjusted_continuous", help="Tipo da serie continua.")
    parser.add_argument("--memory-limit", default="1GB", help="Limite DuckDB (padrao 1GB; teto v3.1 <= 2.5GB).")
    parser.add_argument("--threads", type=int, default=2, help="Threads DuckDB (<= 2).")
    args = parser.parse_args(argv)
    try:
        report = convert_mt5_m1_csv_duckdb(
            input_csv=args.input,
            out_dir=args.out_dir,
            audit_json_path=args.audit_json,
            symbol=args.symbol,
            series_type=args.series_type,
            memory_limit=args.memory_limit,
            threads=args.threads,
        )
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "status": "BLOQUEADO",
                    "error": str(exc),
                    "operational_decision": "AGUARDAR",
                    "orders_enabled": False,
                    "fail_closed": True,
                    "seed": 42,
                },
                indent=2,
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
