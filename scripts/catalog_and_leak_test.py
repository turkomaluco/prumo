"""Catalogo SQLite de particoes Parquet (SHA-256 + contagem bid>=ask) e teste anti-vazamento por permutacao.

Conformidade constitucional (MANIFESTO_PRUMO_QUANT.md v3.1):
- Somente leitura sobre os arquivos Parquet em `data/` (jamais apaga ou altera dados historicos).
- Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true,
  PRUMO_ORDERS_ENABLED=false, entry_permitted=false, decisao operacional AGUARDAR.
- WDO / SINACOR sinalizado e bloqueado para pesquisa/validacao (costs_validated=false).
- Orcamento de memoria v3.1: DuckDB <= 1GB (teto <= 2.5GB) e threads <= 2.
- Teste anti-vazamento combina:
  (1) Invariancia causal por truncamento temporal (Secao 12.3 do Manifesto: truncar o futuro
      nao pode alterar nenhuma feature/decisao em instantes anteriores),
  (2) Controle negativo por permutacao em blocos temporais (`seed=42`, `prumo_engine.validation`)
      sobre retornos reais de uma particao WIN elegivel, e
  (3) Controle positivo sintetico (look-ahead deliberado) provando que o detector captura vazamento.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import statistics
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
import pyarrow.parquet as pq  # noqa: E402

from prumo_engine import hardware_budget, policy_loader, safety, validation  # noqa: E402

SCHEMA_VERSION = "prumo-parquet-catalog-leak-test-v1"
HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming


def sha256_file_stream(path: Path, chunk_bytes: int = HASH_CHUNK_BYTES) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_bytes)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _sql_quote_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "''")


def _quote_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _infer_symbol_and_wdo_block(rel_path: str, full_path: str = "") -> tuple[str, bool]:
    for target in (rel_path.upper(), full_path.upper()):
        if re.search(r"(^|[\\/_\-])WDO", target):
            return "WDO", True
    for target in (rel_path.upper(), full_path.upper()):
        if re.search(r"(^|[\\/_\-])WIN", target):
            return "WIN", False
    return "OTHER", False


def _init_catalog_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS catalog_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            schema_version TEXT NOT NULL,
            scanned_root TEXT NOT NULL,
            started_at_utc TEXT NOT NULL,
            finished_at_utc TEXT,
            parquet_count INTEGER NOT NULL DEFAULT 0,
            total_rows INTEGER NOT NULL DEFAULT 0,
            total_crossed_active INTEGER NOT NULL DEFAULT 0,
            total_crossed_raw INTEGER NOT NULL DEFAULT 0,
            wdo_blocked_partitions INTEGER NOT NULL DEFAULT 0,
            seed INTEGER NOT NULL DEFAULT 42,
            fail_closed INTEGER NOT NULL DEFAULT 1,
            orders_enabled INTEGER NOT NULL DEFAULT 0,
            operational_decision TEXT NOT NULL DEFAULT 'AGUARDAR',
            policy_sha256 TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS parquet_partitions (
            partition_path TEXT PRIMARY KEY,
            rel_path TEXT NOT NULL,
            symbol TEXT NOT NULL,
            wdo_blocked INTEGER NOT NULL,
            costs_validated INTEGER NOT NULL,
            status TEXT NOT NULL,
            file_size_bytes INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            row_count INTEGER NOT NULL,
            num_row_groups INTEGER NOT NULL,
            columns_json TEXT NOT NULL,
            has_bid_ask INTEGER NOT NULL,
            crossed_bid_ge_ask_active INTEGER NOT NULL,
            crossed_bid_ge_ask_raw INTEGER NOT NULL,
            null_bid_or_ask_rows INTEGER NOT NULL,
            ts_column TEXT,
            min_ts TEXT,
            max_ts TEXT,
            error_detail TEXT,
            last_audited_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS leak_tests (
            test_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL REFERENCES catalog_runs(run_id),
            source_partition TEXT NOT NULL,
            source_sha256 TEXT NOT NULL,
            n_observations INTEGER NOT NULL,
            n_permutations INTEGER NOT NULL,
            block_size INTEGER NOT NULL,
            seed INTEGER NOT NULL,
            causal_truncation_passed INTEGER NOT NULL,
            causal_max_abs_diff REAL NOT NULL,
            causal_perm_p_value REAL NOT NULL,
            causal_obs_score REAL NOT NULL,
            synthetic_leak_detected INTEGER NOT NULL,
            synthetic_leak_p_value REAL NOT NULL,
            passed INTEGER NOT NULL,
            details_json TEXT NOT NULL,
            recorded_at_utc TEXT NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def _inspect_parquet_partition(
    con: duckdb.DuckDBPyConnection,
    pq_path: Path,
    root_dir: Path,
) -> dict[str, Any]:
    now_utc = datetime.now(timezone.utc).isoformat()
    resolved = pq_path.resolve()
    try:
        rel_path = str(resolved.relative_to(root_dir.resolve())).replace("\\", "/")
    except ValueError:
        rel_path = pq_path.name

    symbol, wdo_blocked = _infer_symbol_and_wdo_block(rel_path, str(resolved))
    costs_validated = (symbol == "WIN") and (not wdo_blocked)
    file_size = resolved.stat().st_size
    file_sha = sha256_file_stream(resolved)

    try:
        pf = pq.ParquetFile(resolved)
        meta = pf.metadata
        row_count = int(meta.num_rows)
        num_row_groups = int(meta.num_row_groups)
        columns = list(pf.schema_arrow.names)
    except Exception as exc:
        return {
            "partition_path": str(resolved),
            "rel_path": rel_path,
            "symbol": symbol,
            "wdo_blocked": wdo_blocked,
            "costs_validated": costs_validated,
            "status": "CORRUPT_PARQUET",
            "file_size_bytes": file_size,
            "sha256": file_sha,
            "row_count": 0,
            "num_row_groups": 0,
            "columns": [],
            "has_bid_ask": False,
            "crossed_bid_ge_ask_active": 0,
            "crossed_bid_ge_ask_raw": 0,
            "null_bid_or_ask_rows": 0,
            "ts_column": None,
            "min_ts": None,
            "max_ts": None,
            "error_detail": str(exc),
            "last_audited_at_utc": now_utc,
        }

    col_lookup = {c.lower(): c for c in columns}
    bid_col = col_lookup.get("bid")
    ask_col = col_lookup.get("ask")
    has_bid_ask = bool(bid_col and ask_col)

    ts_col = None
    for cand in ("timestamp_brt", "datetime", "time_msc", "time", "timestamp", "date", "data"):
        if cand in col_lookup:
            ts_col = col_lookup[cand]
            break

    crossed_active = 0
    crossed_raw = 0
    null_ba = 0
    min_ts = None
    max_ts = None
    error_detail = None

    quoted_pq = _sql_quote_path(resolved)
    try:
        if has_bid_ask:
            qb = _quote_ident(bid_col)  # type: ignore[arg-type]
            qa = _quote_ident(ask_col)  # type: ignore[arg-type]
            row = con.execute(
                f"SELECT "
                f"SUM(CASE WHEN {qb} IS NOT NULL AND {qa} IS NOT NULL AND {qb} > 0 AND {qa} > 0 AND {qb} >= {qa} THEN 1 ELSE 0 END), "
                f"SUM(CASE WHEN {qb} IS NOT NULL AND {qa} IS NOT NULL AND {qb} >= {qa} THEN 1 ELSE 0 END), "
                f"SUM(CASE WHEN {qb} IS NULL OR {qa} IS NULL THEN 1 ELSE 0 END) "
                f"FROM read_parquet('{quoted_pq}');"
            ).fetchone()
            crossed_active = int(row[0] or 0)
            crossed_raw = int(row[1] or 0)
            null_ba = int(row[2] or 0)

        if ts_col is not None and row_count > 0:
            qt = _quote_ident(ts_col)
            ts_row = con.execute(
                f"SELECT CAST(MIN({qt}) AS VARCHAR), CAST(MAX({qt}) AS VARCHAR) FROM read_parquet('{quoted_pq}');"
            ).fetchone()
            min_ts = ts_row[0]
            max_ts = ts_row[1]
    except Exception as exc:
        error_detail = str(exc)

    if error_detail is not None:
        status = "AUDIT_ERROR"
    elif wdo_blocked:
        status = "BLOCKED_WDO_SINACOR"
    elif has_bid_ask and crossed_active > 0:
        status = "CROSSES_DETECTED"
    else:
        status = "CATALOGED_OK"

    return {
        "partition_path": str(resolved),
        "rel_path": rel_path,
        "symbol": symbol,
        "wdo_blocked": wdo_blocked,
        "costs_validated": costs_validated,
        "status": status,
        "file_size_bytes": file_size,
        "sha256": file_sha,
        "row_count": row_count,
        "num_row_groups": num_row_groups,
        "columns": columns,
        "has_bid_ask": has_bid_ask,
        "crossed_bid_ge_ask_active": crossed_active,
        "crossed_bid_ge_ask_raw": crossed_raw,
        "null_bid_or_ask_rows": null_ba,
        "ts_column": ts_col,
        "min_ts": min_ts,
        "max_ts": max_ts,
        "error_detail": error_detail,
        "last_audited_at_utc": now_utc,
    }


def _causal_ewma_signal(returns: list[float], window: int = 10) -> list[float]:
    """Sinal estritamente causal (usa somente retornos ate t-1 para prever t)."""
    n = len(returns)
    signals = [0.0] * n
    alpha = 2.0 / (window + 1.0)
    ema = 0.0
    for i in range(1, n):
        ema = alpha * returns[i - 1] + (1.0 - alpha) * ema
        signals[i] = 1.0 if ema > 0.0 else (-1.0 if ema < 0.0 else 0.0)
    return signals


def _pearson_corr(xs: list[float], ys: list[float]) -> float:
    n = min(len(xs), len(ys))
    if n < 3:
        return 0.0
    mx = statistics.fmean(xs[:n])
    my = statistics.fmean(ys[:n])
    num = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    den_x = sum((xs[i] - mx) ** 2 for i in range(n))
    den_y = sum((ys[i] - my) ** 2 for i in range(n))
    denom = math.sqrt(den_x * den_y)
    return (num / denom) if denom > 1e-12 else 0.0


def _signal_target_permutation_test(
    signals: list[float],
    target_returns: list[float],
    *,
    block_size: int = 5,
    n_permutations: int = 200,
    seed: int = 42,
) -> dict[str, Any]:
    """Permuta blocos do alvo `target_returns` mantendo `signals` fixos (seed=42) para testar vazamento."""
    n = min(len(signals), len(target_returns))
    sig = signals[:n]
    tgt = target_returns[:n]
    obs_corr = _pearson_corr(sig, tgt)
    b = max(1, min(n // 2, int(block_size)))
    blocks = [tgt[i : i + b] for i in range(0, n, b)]
    rng = random.Random(seed)
    ge = 0
    null_corrs: list[float] = []
    iters = max(50, int(n_permutations))
    for _ in range(iters):
        order = list(range(len(blocks)))
        rng.shuffle(order)
        perm_tgt = [v for idx in order for v in blocks[idx]]
        c = _pearson_corr(sig, perm_tgt)
        null_corrs.append(c)
        if abs(c) >= abs(obs_corr):
            ge += 1
    p_val = (ge + 1) / (iters + 1)
    return {
        "observed_corr": round(obs_corr, 6),
        "null_mean_corr": round(statistics.fmean(null_corrs), 6),
        "p_value_two_sided": round(p_val, 4),
        "n_permutations": iters,
        "block_size": b,
        "seed": seed,
    }


def run_anti_leak_permutation_test(
    prices: list[float],
    *,
    source_partition: str,
    source_sha256: str,
    block_size: int = 5,
    n_permutations: int = 200,
    seed: int = 42,
) -> dict[str, Any]:
    """Executa teste anti-vazamento (truncamento causal + permutacao temporal + controle sintetico)."""
    if int(seed) != 42:
        raise ValueError(f"BLOQUEADO (fail-closed): seed={seed} viola PRUMO_SEED=42.")

    clean_prices = [float(p) for p in prices if math.isfinite(float(p)) and float(p) > 0.0]
    returns = [
        (clean_prices[i] - clean_prices[i - 1]) / clean_prices[i - 1]
        for i in range(1, len(clean_prices))
    ]
    if len(returns) < 30:
        return {
            "source_partition": source_partition,
            "source_sha256": source_sha256,
            "n_observations": len(returns),
            "n_permutations": int(n_permutations),
            "block_size": int(block_size),
            "seed": 42,
            "causal_truncation_passed": False,
            "causal_max_abs_diff": float("inf"),
            "causal_perm_p_value": 1.0,
            "causal_obs_score": 0.0,
            "synthetic_leak_detected": False,
            "synthetic_leak_p_value": 1.0,
            "passed": False,
            "reason": "INSUFFICIENT_OBSERVATIONS",
        }

    # 1. Teste de invariancia causal por truncamento temporal (Manifesto Secao 12.3)
    full_sig = _causal_ewma_signal(returns)
    cut = len(returns) // 2
    trunc_sig = _causal_ewma_signal(returns[:cut])
    max_diff = max(abs(full_sig[i] - trunc_sig[i]) for i in range(cut))
    causal_trunc_ok = max_diff == 0.0

    # 2. Teste de permutacao em blocos (sinal causal vs alvo + core validation.evaluate_block_permutation_test)
    causal_perm = _signal_target_permutation_test(
        full_sig[1:],
        returns[1:],
        block_size=block_size,
        n_permutations=n_permutations,
        seed=42,
    )
    strat_returns = [full_sig[i] * returns[i] for i in range(1, len(returns))]
    core_block_perm = validation.evaluate_block_permutation_test(
        strat_returns,
        block_size=block_size,
        n_permutations=n_permutations,
        seed=42,
    )

    # 3. Controle positivo sintetico (injecao deliberada de look-ahead t+0 no sinal deve ser capturada)
    leaky_sig = list(returns)
    leaky_perm = _signal_target_permutation_test(
        leaky_sig[1:],
        returns[1:],
        block_size=block_size,
        n_permutations=n_permutations,
        seed=42,
    )
    synthetic_leak_detected = (
        leaky_perm["observed_corr"] > 0.80 and leaky_perm["p_value_two_sided"] <= 0.05
    )

    # 4. Verifica se o sinal causal apresenta suspeita extrema de vazamento (|corr| > 0.50)
    no_extreme_leak_in_causal = abs(causal_perm["observed_corr"]) < 0.50

    passed = bool(causal_trunc_ok and synthetic_leak_detected and no_extreme_leak_in_causal)
    return {
        "source_partition": source_partition,
        "source_sha256": source_sha256,
        "n_observations": len(returns),
        "n_permutations": int(n_permutations),
        "block_size": int(block_size),
        "seed": 42,
        "causal_truncation_passed": causal_trunc_ok,
        "causal_max_abs_diff": float(max_diff),
        "causal_perm_p_value": float(causal_perm["p_value_two_sided"]),
        "causal_obs_score": float(causal_perm["observed_corr"]),
        "synthetic_leak_detected": synthetic_leak_detected,
        "synthetic_leak_p_value": float(leaky_perm["p_value_two_sided"]),
        "passed": passed,
        "details": {
            "causal_signal_permutation": causal_perm,
            "core_block_permutation": core_block_perm,
            "synthetic_lookahead_control": leaky_perm,
        },
    }


def _extract_prices_for_leak_test(
    con: duckdb.DuckDBPyConnection,
    partition_info: dict[str, Any],
    max_rows: int = 2000,
) -> list[float]:
    cols = {c.lower(): c for c in partition_info["columns"]}
    price_col = None
    for cand in ("close", "last", "bid", "ask"):
        if cand in cols:
            price_col = cols[cand]
            break
    if price_col is None:
        return []
    qp = _quote_ident(price_col)
    quoted_path = _sql_quote_path(Path(partition_info["partition_path"]))
    rows = con.execute(
        f"SELECT CAST({qp} AS DOUBLE) FROM read_parquet('{quoted_path}') "
        f"WHERE {qp} IS NOT NULL AND {qp} > 0 LIMIT {int(max_rows)};"
    ).fetchall()
    return [float(r[0]) for r in rows if r[0] is not None and math.isfinite(float(r[0])) and float(r[0]) > 0.0]


def catalog_and_run_leak_test(
    *,
    data_dir: Path,
    db_path: Path,
    max_files: int | None = None,
    leak_test_max_rows: int = 2000,
    n_permutations: int = 200,
    block_size: int = 5,
    threads: int = 2,
) -> dict[str, Any]:
    """Cataloga particoes Parquet em SQLite (com SHA-256 e crosses bid>=ask) e roda teste anti-vazamento."""
    locks = safety.assert_runtime_safety_locks()
    policy = policy_loader.load_validation_thresholds()
    hb = policy["hardware_budget"]
    duckdb_mem = str(hb["duckdb_memory_limit"])
    eff_threads = hardware_budget.clamp_workers(int(threads))
    hardware_budget.enforce_memory_budget(context="catalog_and_leak_test_pre")

    if not data_dir.exists():
        raise FileNotFoundError(f"BLOQUEADO (fail-closed): diretorio de dados ausente: {data_dir}")

    parquet_files = sorted(data_dir.rglob("*.parquet"))
    if max_files is not None and max_files > 0:
        parquet_files = parquet_files[: int(max_files)]

    started_at = datetime.now(timezone.utc).isoformat()
    db_conn = _init_catalog_db(db_path)
    con = duckdb.connect(database=":memory:")
    try:
        con.execute(f"SET memory_limit='{duckdb_mem}';")
        con.execute(f"SET threads={eff_threads};")
        con.execute("SET preserve_insertion_order=false;")

        cur = db_conn.execute(
            """
            INSERT INTO catalog_runs (
                schema_version, scanned_root, started_at_utc, seed, fail_closed,
                orders_enabled, operational_decision, policy_sha256
            ) VALUES (?, ?, ?, 42, 1, 0, 'AGUARDAR', ?);
            """,
            (SCHEMA_VERSION, str(data_dir.resolve()), started_at, policy["_sha256"]),
        )
        run_id = int(cur.lastrowid)

        records: list[dict[str, Any]] = []
        total_rows = 0
        total_crossed_active = 0
        total_crossed_raw = 0
        wdo_blocked_count = 0
        corrupt_count = 0

        for pq_file in parquet_files:
            info = _inspect_parquet_partition(con, pq_file, data_dir)
            records.append(info)
            total_rows += info["row_count"]
            total_crossed_active += info["crossed_bid_ge_ask_active"]
            total_crossed_raw += info["crossed_bid_ge_ask_raw"]
            if info["wdo_blocked"]:
                wdo_blocked_count += 1
            if info["status"] in {"CORRUPT_PARQUET", "AUDIT_ERROR"}:
                corrupt_count += 1

            db_conn.execute(
                """
                INSERT INTO parquet_partitions (
                    partition_path, rel_path, symbol, wdo_blocked, costs_validated, status,
                    file_size_bytes, sha256, row_count, num_row_groups, columns_json,
                    has_bid_ask, crossed_bid_ge_ask_active, crossed_bid_ge_ask_raw,
                    null_bid_or_ask_rows, ts_column, min_ts, max_ts, error_detail, last_audited_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(partition_path) DO UPDATE SET
                    rel_path=excluded.rel_path,
                    symbol=excluded.symbol,
                    wdo_blocked=excluded.wdo_blocked,
                    costs_validated=excluded.costs_validated,
                    status=excluded.status,
                    file_size_bytes=excluded.file_size_bytes,
                    sha256=excluded.sha256,
                    row_count=excluded.row_count,
                    num_row_groups=excluded.num_row_groups,
                    columns_json=excluded.columns_json,
                    has_bid_ask=excluded.has_bid_ask,
                    crossed_bid_ge_ask_active=excluded.crossed_bid_ge_ask_active,
                    crossed_bid_ge_ask_raw=excluded.crossed_bid_ge_ask_raw,
                    null_bid_or_ask_rows=excluded.null_bid_or_ask_rows,
                    ts_column=excluded.ts_column,
                    min_ts=excluded.min_ts,
                    max_ts=excluded.max_ts,
                    error_detail=excluded.error_detail,
                    last_audited_at_utc=excluded.last_audited_at_utc;
                """,
                (
                    info["partition_path"],
                    info["rel_path"],
                    info["symbol"],
                    1 if info["wdo_blocked"] else 0,
                    1 if info["costs_validated"] else 0,
                    info["status"],
                    info["file_size_bytes"],
                    info["sha256"],
                    info["row_count"],
                    info["num_row_groups"],
                    json.dumps(info["columns"], ensure_ascii=False),
                    1 if info["has_bid_ask"] else 0,
                    info["crossed_bid_ge_ask_active"],
                    info["crossed_bid_ge_ask_raw"],
                    info["null_bid_or_ask_rows"],
                    info["ts_column"],
                    info["min_ts"],
                    info["max_ts"],
                    info["error_detail"],
                    info["last_audited_at_utc"],
                ),
            )

        # Seleciona primeira particao WIN elegivel (nao-WDO, nao corrompida, >= 35 linhas) para teste anti-vazamento
        leak_result: dict[str, Any] | None = None
        win_candidates = [
            r
            for r in records
            if r["symbol"] == "WIN"
            and not r["wdo_blocked"]
            and r["status"] not in {"CORRUPT_PARQUET", "AUDIT_ERROR"}
            and r["row_count"] >= 35
        ]
        # Prioriza particao com coluna 'close' ou 'last'
        win_candidates.sort(
            key=lambda r: (
                0 if any(c.lower() == "close" for c in r["columns"]) else (1 if any(c.lower() == "last" for c in r["columns"]) else 2),
                r["rel_path"],
            )
        )
        for cand in win_candidates:
            prices = _extract_prices_for_leak_test(con, cand, max_rows=leak_test_max_rows)
            if len(prices) >= 35:
                leak_result = run_anti_leak_permutation_test(
                    prices,
                    source_partition=cand["rel_path"],
                    source_sha256=cand["sha256"],
                    block_size=block_size,
                    n_permutations=n_permutations,
                    seed=42,
                )
                db_conn.execute(
                    """
                    INSERT INTO leak_tests (
                        run_id, source_partition, source_sha256, n_observations, n_permutations,
                        block_size, seed, causal_truncation_passed, causal_max_abs_diff,
                        causal_perm_p_value, causal_obs_score, synthetic_leak_detected,
                        synthetic_leak_p_value, passed, details_json, recorded_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        run_id,
                        leak_result["source_partition"],
                        leak_result["source_sha256"],
                        leak_result["n_observations"],
                        leak_result["n_permutations"],
                        leak_result["block_size"],
                        leak_result["seed"],
                        1 if leak_result["causal_truncation_passed"] else 0,
                        leak_result["causal_max_abs_diff"],
                        leak_result["causal_perm_p_value"],
                        leak_result["causal_obs_score"],
                        1 if leak_result["synthetic_leak_detected"] else 0,
                        leak_result["synthetic_leak_p_value"],
                        1 if leak_result["passed"] else 0,
                        json.dumps(leak_result.get("details", {}), ensure_ascii=False),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                break

        finished_at = datetime.now(timezone.utc).isoformat()
        db_conn.execute(
            """
            UPDATE catalog_runs
            SET finished_at_utc=?, parquet_count=?, total_rows=?,
                total_crossed_active=?, total_crossed_raw=?, wdo_blocked_partitions=?
            WHERE run_id=?;
            """,
            (
                finished_at,
                len(records),
                total_rows,
                total_crossed_active,
                total_crossed_raw,
                wdo_blocked_count,
                run_id,
            ),
        )
        db_conn.commit()
    finally:
        con.close()
        db_conn.close()

    hw_post = hardware_budget.enforce_memory_budget(context="catalog_and_leak_test_post")
    partitions_with_crosses = [
        {
            "rel_path": r["rel_path"],
            "symbol": r["symbol"],
            "wdo_blocked": r["wdo_blocked"],
            "row_count": r["row_count"],
            "crossed_bid_ge_ask_active": r["crossed_bid_ge_ask_active"],
            "crossed_bid_ge_ask_raw": r["crossed_bid_ge_ask_raw"],
            "sha256": r["sha256"],
        }
        for r in records
        if r["crossed_bid_ge_ask_active"] > 0 or r["crossed_bid_ge_ask_raw"] > 0
    ]

    overall_ok = (corrupt_count == 0) and (leak_result is None or bool(leak_result["passed"]))
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "PASS" if overall_ok else "FAIL_CLOSED",
        "run_id": run_id,
        "scanned_root": str(data_dir.resolve()),
        "sqlite_catalog": str(db_path.resolve()),
        "summary": {
            "parquet_partitions": len(records),
            "total_rows": total_rows,
            "partitions_with_bid_ask": sum(1 for r in records if r["has_bid_ask"]),
            "total_crossed_bid_ge_ask_active": total_crossed_active,
            "total_crossed_bid_ge_ask_raw": total_crossed_raw,
            "wdo_blocked_partitions": wdo_blocked_count,
            "corrupt_partitions": corrupt_count,
        },
        "partitions_with_crosses": partitions_with_crosses,
        "leak_test": leak_result,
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
        "hardware": {
            "duckdb_memory_limit": duckdb_mem,
            "duckdb_threads": eff_threads,
            "rss_mb": hw_post["rss_mb"],
            "max_ram_gb": hw_post["max_ram_gb"],
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Cataloga particoes Parquet em SQLite (SHA-256 + contagem de crosses bid>=ask) "
            "e executa teste anti-vazamento por permutacao (seed=42, fail_closed=true)."
        )
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=REPO_ROOT / "data",
        help="Diretorio raiz com arquivos .parquet (padrao: data/).",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=REPO_ROOT / "artifacts" / "parquet_catalog_seed42.sqlite3",
        help="Caminho do catalogo SQLite (padrao: artifacts/parquet_catalog_seed42.sqlite3).",
    )
    parser.add_argument("--out-json", type=Path, default=None, help="Opcional: grava relatorio JSON.")
    parser.add_argument("--max-files", type=int, default=None, help="Opcional: limita quantidade de Parquets.")
    parser.add_argument("--leak-max-rows", type=int, default=2000, help="Amostra maxima para o teste anti-vazamento.")
    parser.add_argument("--n-permutations", type=int, default=200, help="Numero de permutacoes em blocos.")
    parser.add_argument("--block-size", type=int, default=5, help="Tamanho dos blocos temporais na permutacao.")
    parser.add_argument("--threads", type=int, default=2, help="Threads DuckDB (teto v3.1 <= 2).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = catalog_and_run_leak_test(
            data_dir=args.data_dir,
            db_path=args.db,
            max_files=args.max_files,
            leak_test_max_rows=args.leak_max_rows,
            n_permutations=args.n_permutations,
            block_size=args.block_size,
            threads=args.threads,
        )
        if args.out_json is not None:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            tmp = args.out_json.with_suffix(args.out_json.suffix + ".tmp")
            tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, args.out_json)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["status"] == "PASS" else 2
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
