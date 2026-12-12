"""CLI do Coletor Público Oficial B3 & BCB (Custo Zero, Sem Corretora, seed=42).

Coleta ajustes diários, contratos em aberto (`OpnIntrst`), OHLC e curva DI1 oficiais da B3
(`SPRD{YYMMDD}.zip`) + PTAX/CDI/SELIC oficiais do BCB SGS para todos os pregões oficiais B3 na
janela configurada, audita cada pregão com higiene fail-closed e compacta em Parquet particionado
ZSTD sob DuckDB (`memory_limit='1GB'`, `threads=2`) em `data/b3_public/`.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from typing import Any

os.environ["PRUMO_SEED"] = "42"
os.environ["PYTHONHASHSEED"] = "42"
os.environ["PRUMO_FAIL_CLOSED"] = "true"
os.environ["PRUMO_ORDERS_ENABLED"] = "false"

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import b3_calendar, b3_public_collector, hardware_budget


def _trading_days(start: date, end: date) -> list[date]:
    days: list[date] = []
    cur = start
    while cur <= end:
        if b3_calendar.is_b3_business_day(cur):
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _fetch_one_day(day: date) -> tuple[str, dict[str, Any], str | None, str | None]:
    iso = day.isoformat()
    try:
        raw, sha = b3_public_collector.fetch_b3_sprd_day(day, timeout=25.0)
        parsed = b3_public_collector.parse_b3_sprd_zip_bytes(raw, expected_trade_date=iso)
        audit = b3_public_collector.audit_b3_session_rows(iso, parsed)
        return iso, audit, sha, None
    except Exception as exc:
        return iso, {
            "trade_date": iso,
            "clean": False,
            "reasons": [f"fetch_error({type(exc).__name__})"],
            "valid_rows": [],
        }, None, str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="Coleta pública oficial B3 (SPRD) e BCB (PTAX/CDI/SELIC) em Parquet ZSTD.")
    parser.add_argument("--start-date", default="2026-03-16", help="Data inicial YYYY-MM-DD (padrão: 2026-03-16)")
    parser.add_argument("--end-date", default="2026-12-09", help="Data final YYYY-MM-DD (padrão: 2026-12-09)")
    parser.add_argument("--store-root", default=str(REPO_ROOT / "data" / "b3_public"))
    parser.add_argument("--workers", type=int, default=2, help="Threads HTTP paralelas limitadas ao orçamento v3.1 (máx: 2)")
    args = parser.parse_args()

    d0 = date.fromisoformat(args.start_date)
    d1 = date.fromisoformat(args.end_date)
    days = _trading_days(d0, d1)
    t0 = time.perf_counter()

    session_audits: dict[str, dict[str, Any]] = {}
    raw_hashes: dict[str, str] = {}
    clean_rows: list[dict[str, Any]] = []

    eff_workers = hardware_budget.clamp_workers(args.workers)
    hardware_budget.enforce_memory_budget(context="fetch_b3_public_derivatives")
    print(f"Coletando B3 SPRD oficial para {len(days)} dias úteis ({d0} -> {d1}) com workers={eff_workers}...")
    with ThreadPoolExecutor(max_workers=eff_workers) as ex:
        futs = {ex.submit(_fetch_one_day, d): d for d in days}
        done = 0
        for fut in as_completed(futs):
            iso, audit, sha, err = fut.result()
            done += 1
            if sha:
                raw_hashes[f"B3_SPRD_{iso}"] = sha
            session_audits[iso] = {k: v for k, v in audit.items() if k != "valid_rows"}
            if audit.get("clean"):
                clean_rows.extend(audit.get("valid_rows", []))
            if done % 30 == 0 or done == len(days):
                clean_cnt = sum(1 for a in session_audits.values() if a.get("clean"))
                print(f"  progresso: {done}/{len(days)} dias | limpos={clean_cnt} | erros/bloqueados={done - clean_cnt}")

    # Ordena determinísticamente antes de compactar
    clean_rows.sort(key=lambda r: (str(r["trade_date"]), str(r["ticker"])))

    # Séries públicas oficiais BCB (PTAX, CDI, SELIC)
    bcb_rows: list[dict[str, Any]] = []
    for series_name in ("PTAX", "CDI", "SELIC"):
        try:
            s_rows, s_sha = b3_public_collector.fetch_bcb_sgs_series(series_name, d0, d1)
            bcb_rows.extend(s_rows)
            raw_hashes[f"BCB_{series_name}"] = s_sha
            print(f"  [OK] BCB {series_name}: {len(s_rows)} observações (sha256={s_sha[:12]})")
        except Exception as exc:
            print(f"  [WARN] BCB {series_name}: {exc}")

    manifest = b3_public_collector.compact_b3_public_to_parquet(
        store_root=Path(args.store_root),
        clean_derivative_rows=clean_rows,
        bcb_rows=bcb_rows,
        session_audits=session_audits,
        raw_hashes=raw_hashes,
        duckdb_memory_limit="1GB",
    )
    elapsed = round(time.perf_counter() - t0, 2)
    print(
        f"CONCLUÍDO em {elapsed}s | sessões limpas={manifest['clean_sessions_count']} | "
        f"bloqueadas={manifest['blocked_sessions_count']} | linhas derivativos={manifest['derivative_rows_count']} | "
        f"linhas BCB={manifest['bcb_macro_rows_count']} | formato={manifest['storage_format']} | "
        f"dataset_sha256={manifest['dataset_sha256'][:16]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
