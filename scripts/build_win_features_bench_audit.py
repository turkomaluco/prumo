"""Auditoria somente-leitura de features causais e benchmark placeholder em WIN@D M1 (2022-2024).

Conformidade constitucional estrita (MANIFESTO_PRUMO_QUANT.md v3.1):
- 100% SOMENTE LEITURA sobre `data/parquet/m1/WIN@D_2022_2024/` via DuckDB streaming
  (`memory_limit='1GB'`, `threads=2`, teto `max_ram_gb_per_process=2.50 GB`).
- Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true,
  PRUMO_ORDERS_ENABLED=false, entry_permitted=false, status AGUARDAR, WDO/SINACOR bloqueado.
- Verificacao fail-closed de fronteira de Holdout (`governance/policies/holdout_policy.yaml`):
  bloqueia imediatamente qualquer intersecao com faixas seladas.
- Benchmark CDI / drawdown explicitamente rotulado como `UNVALIDATED_PLACEHOLDER` ate
  conciliacao formal por nota SINACOR e serie CDI auditada (jamais aprova ou promove estrategia).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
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

from prumo_engine import hardware_budget, holdout_guard, policy_loader, safety  # noqa: E402

SCHEMA_VERSION = "prumo-win-features-bench-audit-v1"
HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming
BENCHMARK_PLACEHOLDER_STATUS = "UNVALIDATED_PLACEHOLDER"
QUARANTINED_GAP_DATES: tuple[str, ...] = ("2024-09-27",)

_MEM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(MB|MIB|GB|GIB)\s*$", re.IGNORECASE)
_WDO_RE = re.compile(r"(^|[\\/_\-])(WDO|DOL)", re.IGNORECASE)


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


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def _quantile_sorted(vals: list[float], q: float) -> float | None:
    if not vals:
        return None
    idx = min(len(vals) - 1, max(0, int(round(q * (len(vals) - 1)))))
    return round(vals[idx], 6)


def _summarize_distribution(vals: list[float]) -> dict[str, Any]:
    clean = sorted(float(v) for v in vals if math.isfinite(float(v)))
    if not clean:
        return {"n": 0, "mean": None, "std": None, "p05": None, "p50": None, "p95": None, "min": None, "max": None}
    mean_v = statistics.fmean(clean)
    std_v = statistics.stdev(clean) if len(clean) >= 2 else 0.0
    return {
        "n": len(clean),
        "mean": round(mean_v, 6),
        "std": round(std_v, 6),
        "p05": _quantile_sorted(clean, 0.05),
        "p50": _quantile_sorted(clean, 0.50),
        "p95": _quantile_sorted(clean, 0.95),
        "min": round(clean[0], 6),
        "max": round(clean[-1], 6),
    }


def _lag1_autocorr(vals: list[float]) -> float | None:
    clean = [float(v) for v in vals if math.isfinite(float(v))]
    if len(clean) < 4:
        return None
    x = clean[:-1]
    y = clean[1:]
    mx = statistics.fmean(x)
    my = statistics.fmean(y)
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    den_x = sum((a - mx) ** 2 for a in x)
    den_y = sum((b - my) ** 2 for b in y)
    denom = math.sqrt(den_x * den_y)
    return round(num / denom, 6) if denom > 1e-12 else 0.0


def run_win_features_bench_audit(
    *,
    data_dir: Path = REPO_ROOT / "data" / "parquet" / "m1" / "WIN@D_2022_2024",
    out_json: Path = REPO_ROOT / "artifacts" / "win_features_bench_audit_seed42.json",
    memory_limit: str | None = None,
    threads: int = 2,
) -> dict[str, Any]:
    """Executa auditoria somente-leitura de features causais e benchmark UNVALIDATED_PLACEHOLDER."""
    locks = safety.assert_runtime_safety_locks()
    policy = policy_loader.load_validation_thresholds()
    hp = holdout_guard.load_holdout_policy()
    hb = policy["hardware_budget"]

    policy_cap_gb = float(hb["max_ram_gb_per_process"])
    eff_mem = str(hb["duckdb_memory_limit"]) if not memory_limit else memory_limit.strip().upper()
    eff_mem_gb = _parse_memory_limit_gb(eff_mem)
    if eff_mem_gb > policy_cap_gb:
        raise ValueError(
            f"BLOQUEADO (conflito constitucional v3.1 Secao 11): memory_limit={eff_mem!r} ({eff_mem_gb:.2f} GB) "
            f"> max_ram_gb_per_process={policy_cap_gb:.2f} GB."
        )
    eff_threads = hardware_budget.clamp_workers(int(threads))
    hw_pre = hardware_budget.enforce_memory_budget(context="win_features_bench_audit_pre")

    if _WDO_RE.search(data_dir.name.upper()) or _WDO_RE.search(str(data_dir).upper()):
        raise ValueError(f"BLOQUEADO (fail-closed): diretorio WDO/SINACOR proibido (validated=false): {data_dir}")
    if not data_dir.is_dir():
        raise FileNotFoundError(f"BLOQUEADO (fail-closed): diretorio Parquet ausente: {data_dir}")

    parquets = sorted(data_dir.rglob("*.parquet"))
    if not parquets:
        raise FileNotFoundError(f"BLOQUEADO (fail-closed): nenhum arquivo .parquet encontrado em {data_dir}")

    source_partitions = [
        {
            "rel_path": str(p.relative_to(data_dir)).replace("\\", "/"),
            "size_bytes": p.stat().st_size,
            "sha256": sha256_file_stream(p),
        }
        for p in parquets
    ]

    glob_pattern = str((data_dir.resolve() / "**" / "*.parquet")).replace("'", "''")
    gap_sql_list = ", ".join(f"DATE '{d}'" for d in QUARANTINED_GAP_DATES)

    con = duckdb.connect(database=":memory:")
    try:
        con.execute(f"SET memory_limit='{eff_mem}';")
        con.execute(f"SET threads={eff_threads};")
        con.execute("SET preserve_insertion_order=false;")
        con.execute("SET TimeZone='UTC';")

        con.execute(
            f"""
            CREATE TEMP VIEW m1_brt AS
            SELECT
                (CAST(datetime AT TIME ZONE 'UTC' AS TIMESTAMP) - INTERVAL 3 HOUR) AS dt_brt,
                CAST((CAST(datetime AT TIME ZONE 'UTC' AS TIMESTAMP) - INTERVAL 3 HOUR) AS DATE) AS sess_day,
                EXTRACT(HOUR FROM (CAST(datetime AT TIME ZONE 'UTC' AS TIMESTAMP) - INTERVAL 3 HOUR)) * 60
                    + EXTRACT(MINUTE FROM (CAST(datetime AT TIME ZONE 'UTC' AS TIMESTAMP) - INTERVAL 3 HOUR)) AS mod_brt,
                CAST(open AS DOUBLE) AS open,
                CAST(high AS DOUBLE) AS high,
                CAST(low AS DOUBLE) AS low,
                CAST(close AS DOUBLE) AS close,
                CAST(vol AS BIGINT) AS vol,
                CAST(tickvol AS BIGINT) AS tickvol
            FROM read_parquet('{glob_pattern}');
            """
        )

        # 1) Higiene e checagem fail-closed contra Holdout selado
        hygiene_row = con.execute(
            """
            SELECT
                COUNT(*) AS total_rows,
                COUNT(DISTINCT dt_brt) AS distinct_ts,
                COUNT(DISTINCT sess_day) AS total_sessions,
                CAST(MIN(sess_day) AS VARCHAR) AS min_day,
                CAST(MAX(sess_day) AS VARCHAR) AS max_day,
                SUM(CASE WHEN high < GREATEST(open, close) OR low > LEAST(open, close) OR high < low THEN 1 ELSE 0 END) AS bad_ohlc,
                SUM(CASE WHEN ABS(close / 5.0 - ROUND(close / 5.0)) > 1e-6 THEN 1 ELSE 0 END) AS off_tick_close,
                SUM(CASE WHEN sess_day >= DATE '2026-01-05' THEN 1 ELSE 0 END) AS holdout_overlap_rows
            FROM m1_brt;
            """
        ).fetchone()

        total_rows = int(hygiene_row[0] or 0)
        distinct_ts = int(hygiene_row[1] or 0)
        total_sessions = int(hygiene_row[2] or 0)
        min_day = str(hygiene_row[3])
        max_day = str(hygiene_row[4])
        bad_ohlc = int(hygiene_row[5] or 0)
        off_tick = int(hygiene_row[6] or 0)
        holdout_overlap = int(hygiene_row[7] or 0)

        if holdout_overlap > 0:
            raise PermissionError(
                f"BLOQUEADO (fail-closed Holdout): {holdout_overlap} linhas sobrepoem faixa de Embargo/Holdout selado."
            )
        if total_rows <= 0 or (total_rows - distinct_ts) > 0 or bad_ohlc > 0:
            raise ValueError(
                f"BLOQUEADO (fail-closed higiene M1): rows={total_rows}, dups={total_rows - distinct_ts}, bad_ohlc={bad_ohlc}"
            )

        # 2) Features descritivas causais por pregao (excluindo pregao de gap 2024-09-27)
        session_rows = con.execute(
            f"""
            WITH clean AS (
                SELECT * FROM m1_brt
                WHERE sess_day NOT IN ({gap_sql_list})
                  AND mod_brt BETWEEN 540 AND 1104
            ),
            m1_ret AS (
                SELECT
                    sess_day,
                    dt_brt,
                    mod_brt,
                    open, high, low, close, vol,
                    LN(close / LAG(close) OVER (PARTITION BY sess_day ORDER BY dt_brt)) AS log_ret
                FROM clean
            ),
            sess_agg AS (
                SELECT
                    sess_day,
                    COUNT(*) AS bars_m1,
                    arg_min(open, dt_brt) AS sess_open,
                    MAX(high) AS sess_high,
                    MIN(low) AS sess_low,
                    arg_max(close, dt_brt) AS sess_close,
                    SUM(vol) AS sess_vol,
                    SQRT(COALESCE(SUM(log_ret * log_ret), 0.0)) AS realized_vol_intraday,
                    MAX(CASE WHEN mod_brt BETWEEN 540 AND 569 THEN high ELSE NULL END)
                        - MIN(CASE WHEN mod_brt BETWEEN 540 AND 569 THEN low ELSE NULL END) AS or30_range_pts
                FROM m1_ret
                GROUP BY sess_day
            )
            SELECT
                CAST(sess_day AS VARCHAR) AS day_str,
                bars_m1,
                sess_open,
                sess_high,
                sess_low,
                sess_close,
                sess_vol,
                realized_vol_intraday,
                or30_range_pts,
                LN(sess_close / NULLIF(sess_open, 0.0)) AS intraday_log_ret
            FROM sess_agg
            ORDER BY sess_day ASC;
            """
        ).fetchall()
    finally:
        con.close()

    intraday_rets: list[float] = []
    realized_vols: list[float] = []
    or30_pts_list: list[float] = []
    or30_pct_list: list[float] = []
    overnight_gaps_pts: list[float] = []
    sess_vols: list[float] = []
    close_to_close_rets: list[float] = []

    prev_close: float | None = None
    equity_curve = 1.0
    peak_equity = 1.0
    max_buy_hold_dd = 0.0

    for row in session_rows:
        s_open = float(row[2])
        s_close = float(row[5])
        s_vol = float(row[6] or 0.0)
        rv = float(row[7] or 0.0)
        or30 = float(row[8]) if row[8] is not None else None
        iret = float(row[9]) if row[9] is not None else None

        sess_vols.append(s_vol)
        realized_vols.append(rv)
        if iret is not None and math.isfinite(iret):
            intraday_rets.append(iret)
        if or30 is not None and math.isfinite(or30) and s_open > 0:
            or30_pts_list.append(or30)
            or30_pct_list.append((or30 / s_open) * 100.0)
        if prev_close is not None and prev_close > 0:
            overnight_gaps_pts.append(s_open - prev_close)
            c2c = (s_close - prev_close) / prev_close
            close_to_close_rets.append(c2c)
            equity_curve *= (1.0 + c2c)
            peak_equity = max(peak_equity, equity_curve)
            dd = (peak_equity - equity_curve) / peak_equity if peak_equity > 0 else 0.0
            max_buy_hold_dd = max(max_buy_hold_dd, dd)
        prev_close = s_close

    # Secao Benchmark CDI / Drawdown EXPLICITAMENTE marcada como UNVALIDATED_PLACEHOLDER
    benchmark_placeholder = {
        "benchmark_status": BENCHMARK_PLACEHOLDER_STATUS,
        "sinacor_reconciled": False,
        "wdo_costs_validated": False,
        "usable_for_strategy_promotion": False,
        "cdi_benchmark": {
            "status": BENCHMARK_PLACEHOLDER_STATUS,
            "source": None,
            "annual_rate_pct": None,
            "daily_rate_pct": None,
            "note": (
                "UNVALIDATED_PLACEHOLDER: taxa CDI oficial (BCB serie 12) e custos reais de oportunidade/margem "
                "ainda nao foram conciliados contra notas SINACOR e margem B3 do periodo; proibido usar como "
                "criterio de aprovacao ou promocao."
            ),
        },
        "drawdown_reference": {
            "status": BENCHMARK_PLACEHOLDER_STATUS,
            "underlying_continuous_close_to_close_max_dd_pct": round(max_buy_hold_dd * 100.0, 4),
            "note": (
                "UNVALIDATED_PLACEHOLDER: drawdown meramente descritivo da serie continua WIN@D ajustada por "
                "diferenca (sem alavancagem, sem custos/slippage e sem reconciliacao SINACOR)."
            ),
        },
    }

    hw_post = hardware_budget.enforce_memory_budget(context="win_features_bench_audit_post")

    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "PASS_AUDIT_ONLY",
        "source_dir": str(data_dir.resolve()),
        "source_partitions": source_partitions,
        "holdout_check": {
            "boundary_sha256": hp.get("boundary_sha256") or hp.get("_sha256"),
            "min_session_brt": min_day,
            "max_session_brt": max_day,
            "holdout_overlap_rows": holdout_overlap,
            "ex_holdout_confirmed": True,
        },
        "hygiene": {
            "total_m1_rows": total_rows,
            "distinct_timestamps": distinct_ts,
            "duplicates": total_rows - distinct_ts,
            "total_sessions": total_sessions,
            "quarantined_gap_dates": list(QUARANTINED_GAP_DATES),
            "eligible_sessions_audited": len(session_rows),
            "bad_ohlc_rows": bad_ohlc,
            "off_tick_5pt_close_rows": off_tick,
        },
        "causal_feature_diagnostics": {
            "intraday_log_return": {
                **_summarize_distribution(intraday_rets),
                "lag1_autocorr": _lag1_autocorr(intraday_rets),
            },
            "intraday_realized_vol": _summarize_distribution(realized_vols),
            "opening_range_30m_pts": _summarize_distribution(or30_pts_list),
            "opening_range_30m_pct": _summarize_distribution(or30_pct_list),
            "overnight_gap_pts": _summarize_distribution(overnight_gaps_pts),
            "session_volume_contracts": _summarize_distribution(sess_vols),
        },
        "benchmark_and_drawdown": benchmark_placeholder,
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
            "strategy_promoted": False,
            "benchmark_status": BENCHMARK_PLACEHOLDER_STATUS,
        },
        "hardware": {
            "pre_rss_mb": hw_pre["rss_mb"],
            "post_rss_mb": hw_post["rss_mb"],
            "max_ram_gb": hw_post["max_ram_gb"],
            "within_budget": hw_post["within_budget"],
        },
    }

    _atomic_write_json(out_json, report)
    report["output_json"] = str(out_json.resolve())
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Auditoria somente-leitura de features causais em WIN@D M1 (2022-2024) "
            "com benchmark CDI/drawdown explicitamente marcado como UNVALIDATED_PLACEHOLDER."
        )
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=REPO_ROOT / "data" / "parquet" / "m1" / "WIN@D_2022_2024",
        help="Diretorio Parquet M1 WIN@D (padrao: data/parquet/m1/WIN@D_2022_2024).",
    )
    parser.add_argument(
        "--out-json",
        type=Path,
        default=REPO_ROOT / "artifacts" / "win_features_bench_audit_seed42.json",
        help="Caminho atomico do relatorio JSON.",
    )
    parser.add_argument("--memory-limit", default="1GB", help="Limite DuckDB (padrao 1GB; teto <= 2.5GB).")
    parser.add_argument("--threads", type=int, default=2, help="Threads DuckDB (<= 2).")
    args = parser.parse_args(argv)
    try:
        report = run_win_features_bench_audit(
            data_dir=args.data_dir,
            out_json=args.out_json,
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
                    "benchmark_status": BENCHMARK_PLACEHOLDER_STATUS,
                    "governance": {
                        "prumo_seed": 42,
                        "fail_closed": True,
                        "orders_enabled": False,
                        "entry_permitted": False,
                        "operational_decision": "AGUARDAR",
                        "wdo_costs_validated": False,
                    },
                },
                indent=2,
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
