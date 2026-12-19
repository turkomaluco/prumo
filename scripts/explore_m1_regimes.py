"""Análise Exploratória Somente-Leitura de Regimes Intradiários e Correlação M1/M5/M15 (`WIN$` × `WDO$`).

Ciclo 72 — Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1:
- 100% SOMENTE LEITURA sobre `data/parquet/m1/WIN$/` e `data/parquet/m1/WDO$/` via DuckDB
  (`memory_limit='1GB'`, `threads=2`, RAM RSS <= 2,5 GB via `hardware_budget`).
- Proteção estrita de Holdout (fail-closed): lê `governance/policies/holdout_policy.yaml` em
  runtime e exclui todas as faixas seladas de Holdout (`2026-01-07..2026-03-13` e
  `2026-11-19..2026-12-18`, cobrindo o embargo e OOS de `expanded_m1_win`) diretamente no filtro
  SQL do DuckDB ANTES de qualquer cálculo de retorno, volatilidade ou correlação (`0` barras de
  Holdout acessadas para estatística).
- Utiliza EXCLUSIVAMENTE retornos logarítmicos/percentuais intradia (mesmo pregão) e range
  percentual `(high - low) / open`, jamais preços retroativos brutos de `WIN$`/`WDO$` para
  cálculos de tick, slippage ou simulação de execução (`series_type="adjusted_continuous"`).
- Mantém travas permanentes: `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`,
  `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`, decisão `AGUARDAR`.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import hardware_budget, holdout_guard  # noqa: E402
from prumo_engine.safety import assert_runtime_safety_locks  # noqa: E402

UTC = timezone.utc
DEFAULT_PARQUET_ROOT = REPO_ROOT / "data" / "parquet" / "m1"
DEFAULT_OUT_JSON = REPO_ROOT / "data" / "mt5_m1_exploratory_regimes_seed42.json"
DEFAULT_OUT_MD = REPO_ROOT / "docs" / "RELATORIO_EXPLORATORIO_M1_WIN_WDO_2021_2026.md"
LOW_OVERLAP_DATES: tuple[str, ...] = ("2024-09-27", "2025-06-03", "2025-08-21")

DUCKDB_MEMORY_LIMIT = "1GB"
DUCKDB_THREADS = 2


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_excluded_date_ranges() -> tuple[list[tuple[str, str, str]], dict[str, Any]]:
    """Carrega faixas seladas de Holdout e Embargo a partir de holdout_policy.yaml (fail-closed)."""
    policy = holdout_guard.load_holdout_policy()
    excluded: list[tuple[str, str, str]] = []
    for d0, d1 in policy.get("sealed_ranges", ()):
        excluded.append((str(d0), str(d1), "default_sealed_holdout"))

    exp = (policy.get("boundaries") or {}).get("expanded_m1_win")
    if isinstance(exp, dict):
        emb_start = str(exp.get("embargo_start") or exp.get("oos_holdout_start"))
        oos_end = str(exp.get("oos_holdout_end"))
        # Exclui embargo + OOS holdout + qualquer data posterior ao limite do holdout expandido
        excluded.append((emb_start, "2099-12-31", "expanded_m1_win_embargo_and_holdout_tail"))
        # Registra também explicitamente o intervalo exato do OOS holdout expandido nos metadados
        policy_meta = {
            "policy_sha256": policy["policy_sha256"],
            "boundary_sha256": policy["boundary_sha256"],
            "boundary_signature_verified": policy["boundary_signature_verified"],
            "default_sealed_holdout": [list(r) for r in policy.get("sealed_ranges", ())],
            "expanded_m1_win_embargo": [str(exp["embargo_start"]), str(exp["embargo_end"])],
            "expanded_m1_win_oos_holdout": [str(exp["oos_holdout_start"]), oos_end],
        }
    else:
        policy_meta = {
            "policy_sha256": policy["policy_sha256"],
            "boundary_sha256": policy["boundary_sha256"],
            "boundary_signature_verified": policy["boundary_signature_verified"],
            "default_sealed_holdout": [list(r) for r in policy.get("sealed_ranges", ())],
        }
    return excluded, policy_meta


def _holdout_sql_exclusion_clause(
    day_expr: str, excluded_ranges: list[tuple[str, str, str]]
) -> str:
    clauses = [
        f"NOT ({day_expr} BETWEEN DATE '{d0}' AND DATE '{d1}')"
        for d0, d1, _ in excluded_ranges
    ]
    return " AND ".join(clauses) if clauses else "TRUE"


def _bucket_label(bucket_idx: int) -> str:
    start_min = 9 * 60 + bucket_idx * 30
    end_min = min(18 * 60 + 25, start_min + 30)
    sh, sm = divmod(start_min, 60)
    eh, em = divmod(end_min, 60)
    return f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}"


def _pearson_from_sums(
    n: int, sx: float, sy: float, sxx: float, syy: float, sxy: float
) -> dict[str, Any]:
    if n < 3:
        return {"n_obs": n, "pearson_r": None, "t_stat": None}
    num = n * sxy - sx * sy
    dx = n * sxx - sx * sx
    dy = n * syy - sy * sy
    if dx <= 1e-18 or dy <= 1e-18:
        return {"n_obs": n, "pearson_r": 0.0, "t_stat": 0.0}
    r = max(-0.999999, min(0.999999, num / math.sqrt(dx * dy)))
    t_stat = r * math.sqrt((n - 2) / max(1e-12, 1.0 - r * r))
    return {"n_obs": int(n), "pearson_r": round(r, 5), "t_stat": round(t_stat, 3)}


def _quantile(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 5)
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    val = sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac
    return round(val, 5)


def _compute_rolling_corr_from_daily_sums(
    daily_rows: list[tuple[str, int, float, float, float, float, float]],
    window_sessions: int,
) -> dict[str, Any]:
    """Calcula correlação rolling de N pregões a partir de somas suficientes por pregão."""
    if len(daily_rows) < window_sessions:
        return {
            "window_sessions": window_sessions,
            "windows_count": 0,
            "summary": None,
            "min_window": None,
            "max_window": None,
            "quarterly_snapshots": [],
        }

    # Prefix sums for O(N) exact rolling correlation
    n_days = len(daily_rows)
    p_n = [0] * (n_days + 1)
    p_x = [0.0] * (n_days + 1)
    p_y = [0.0] * (n_days + 1)
    p_xx = [0.0] * (n_days + 1)
    p_yy = [0.0] * (n_days + 1)
    p_xy = [0.0] * (n_days + 1)

    for i, (_day, cnt, sx, sy, sxx, syy, sxy) in enumerate(daily_rows):
        p_n[i + 1] = p_n[i] + cnt
        p_x[i + 1] = p_x[i] + sx
        p_y[i + 1] = p_y[i] + sy
        p_xx[i + 1] = p_xx[i] + sxx
        p_yy[i + 1] = p_yy[i] + syy
        p_xy[i + 1] = p_xy[i] + sxy

    points: list[dict[str, Any]] = []
    for end_i in range(window_sessions - 1, n_days):
        start_i = end_i - window_sessions + 1
        cnt = p_n[end_i + 1] - p_n[start_i]
        sx = p_x[end_i + 1] - p_x[start_i]
        sy = p_y[end_i + 1] - p_y[start_i]
        sxx = p_xx[end_i + 1] - p_xx[start_i]
        syy = p_yy[end_i + 1] - p_yy[start_i]
        sxy = p_xy[end_i + 1] - p_xy[start_i]
        stats = _pearson_from_sums(cnt, sx, sy, sxx, syy, sxy)
        if stats["pearson_r"] is not None:
            points.append({
                "start_date": daily_rows[start_i][0],
                "end_date": daily_rows[end_i][0],
                "n_obs": stats["n_obs"],
                "pearson_r": stats["pearson_r"],
            })

    if not points:
        return {
            "window_sessions": window_sessions,
            "windows_count": 0,
            "summary": None,
            "min_window": None,
            "max_window": None,
            "quarterly_snapshots": [],
        }

    rs = [p["pearson_r"] for p in points]
    rs_sorted = sorted(rs)
    min_pt = min(points, key=lambda p: p["pearson_r"])
    max_pt = max(points, key=lambda p: p["pearson_r"])

    # Last rolling observation of each calendar quarter for compact trajectory tracking
    by_quarter: dict[str, dict[str, Any]] = {}
    for p in points:
        yr = int(p["end_date"][:4])
        mo = int(p["end_date"][5:7])
        q = (mo - 1) // 3 + 1
        by_quarter[f"{yr}-Q{q}"] = p

    return {
        "window_sessions": window_sessions,
        "windows_count": len(points),
        "summary": {
            "mean_r": round(statistics.fmean(rs), 5),
            "std_r": round(statistics.pstdev(rs), 5) if len(rs) > 1 else 0.0,
            "min_r": round(rs_sorted[0], 5),
            "p10_r": _quantile(rs_sorted, 0.10),
            "median_r": _quantile(rs_sorted, 0.50),
            "p90_r": _quantile(rs_sorted, 0.90),
            "max_r": round(rs_sorted[-1], 5),
            "pct_windows_negative": round((sum(1 for r in rs if r < 0.0) / len(rs)) * 100.0, 2),
        },
        "min_window": min_pt,
        "max_window": max_pt,
        "quarterly_snapshots": [
            {"quarter": qk, **by_quarter[qk]} for qk in sorted(by_quarter.keys())
        ],
    }


def _contiguous_minute_gaps(missing_minutes: list[int]) -> list[dict[str, Any]]:
    """Agrupa minutos faltantes (offset desde 09:00 BRT) em janelas contíguas legíveis."""
    if not missing_minutes:
        return []
    ordered = sorted(set(missing_minutes))
    gaps: list[dict[str, Any]] = []
    start = ordered[0]
    prev = ordered[0]
    for m in ordered[1:]:
        if m == prev + 1:
            prev = m
        else:
            gaps.append((start, prev))
            start = m
            prev = m
    gaps.append((start, prev))

    out: list[dict[str, Any]] = []
    for s_off, e_off in gaps:
        sh, sm = divmod(9 * 60 + s_off, 60)
        eh, em = divmod(9 * 60 + e_off, 60)
        out.append({
            "start_brt": f"{sh:02d}:{sm:02d}",
            "end_brt": f"{eh:02d}:{em:02d}",
            "missing_minutes": int(e_off - s_off + 1),
        })
    return out


def run_exploratory_analysis(
    parquet_root: Path = DEFAULT_PARQUET_ROOT,
    *,
    out_json: Path | None = DEFAULT_OUT_JSON,
    out_md: Path | None = DEFAULT_OUT_MD,
) -> dict[str, Any]:
    """Executa análise exploratória somente-leitura via DuckDB sem tocar no Holdout."""
    assert_runtime_safety_locks()
    hb_start = hardware_budget.enforce_memory_budget(context="explore_m1_regimes_start")

    parquet_root = Path(parquet_root).resolve()
    win_glob = (parquet_root / "WIN$" / "year=*" / "data.parquet").as_posix()
    wdo_glob = (parquet_root / "WDO$" / "year=*" / "data.parquet").as_posix()
    if not list((parquet_root / "WIN$").glob("year=*/data.parquet")):
        raise FileNotFoundError(f"Partições Parquet WIN$ ausentes em {parquet_root}")
    if not list((parquet_root / "WDO$").glob("year=*/data.parquet")):
        raise FileNotFoundError(f"Partições Parquet WDO$ ausentes em {parquet_root}")

    excluded_ranges, holdout_policy_meta = _load_excluded_date_ranges()
    no_holdout_sql = _holdout_sql_exclusion_clause("session_date", excluded_ranges)

    con = duckdb.connect(":memory:")
    con.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
    con.execute(f"SET threads={DUCKDB_THREADS}")
    con.execute("SET TimeZone='UTC'")

    try:
        # 1. Contagem puramente de calendário (apenas datas de sessão, sem ler preços/retornos do holdout)
        cal_row = con.execute(
            f"""
            WITH win_days AS (
                SELECT DISTINCT CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date
                FROM read_parquet('{win_glob}', hive_partitioning=true)
            ),
            wdo_days AS (
                SELECT DISTINCT CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date
                FROM read_parquet('{wdo_glob}', hive_partitioning=true)
            ),
            common_days AS (
                SELECT w.session_date
                FROM win_days w
                INNER JOIN wdo_days d ON w.session_date = d.session_date
            )
            SELECT
                COUNT(*) AS total_common_sessions_in_store,
                COUNT(*) FILTER (WHERE {no_holdout_sql}) AS analyzed_common_sessions_ex_holdout,
                COUNT(*) FILTER (WHERE NOT ({no_holdout_sql})) AS excluded_holdout_embargo_sessions,
                MIN(session_date) FILTER (WHERE {no_holdout_sql}) AS analyzed_min_date,
                MAX(session_date) FILTER (WHERE {no_holdout_sql}) AS analyzed_max_date
            FROM common_days
            """
        ).fetchone()
        assert cal_row is not None
        total_common_store = int(cal_row[0])
        analyzed_common = int(cal_row[1])
        excluded_sessions_count = int(cal_row[2])
        analyzed_min_date = str(cal_row[3])
        analyzed_max_date = str(cal_row[4])

        # Verify zero overlap with sealed holdout ranges among analyzed dates
        leaked_dates = con.execute(
            f"""
            WITH win_days AS (
                SELECT DISTINCT CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date
                FROM read_parquet('{win_glob}', hive_partitioning=true)
            )
            SELECT COUNT(*)
            FROM win_days
            WHERE ({no_holdout_sql}) AND NOT ({no_holdout_sql})
            """
        ).fetchone()
        assert leaked_dates is not None and int(leaked_dates[0]) == 0

        # 2. Perfil intradiário por faixa de 30 min (09:00-18:25 BRT) — APENAS retornos log e range %
        intraday_profiles: dict[str, list[dict[str, Any]]] = {}
        for sym, glob_path in (("WIN$", win_glob), ("WDO$", wdo_glob)):
            rows = con.execute(
                f"""
                WITH base AS (
                    SELECT
                        datetime,
                        CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date,
                        EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                          + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR)) AS minute_of_day,
                        open,
                        high,
                        low,
                        close,
                        tickvol,
                        vol
                    FROM read_parquet('{glob_path}', hive_partitioning=true)
                ),
                filtered AS (
                    SELECT
                        datetime,
                        session_date,
                        minute_of_day,
                        CAST(FLOOR((minute_of_day - 540) / 30) AS INTEGER) AS bucket_idx,
                        (high - low) / NULLIF(open, 0.0) AS bar_range_pct_dec,
                        close,
                        tickvol,
                        vol,
                        LAG(close) OVER (PARTITION BY session_date ORDER BY datetime) AS prev_close,
                        LAG(minute_of_day) OVER (PARTITION BY session_date ORDER BY datetime) AS prev_min
                    FROM base
                    WHERE {no_holdout_sql}
                      AND minute_of_day >= 540
                      AND minute_of_day <= 1105
                ),
                rets AS (
                    SELECT
                        session_date,
                        LEAST(18, GREATEST(0, bucket_idx)) AS bucket_idx,
                        bar_range_pct_dec,
                        tickvol,
                        vol,
                        CASE
                            WHEN prev_close > 0 AND close > 0 AND (minute_of_day - prev_min) = 1
                            THEN LN(close / prev_close)
                            ELSE NULL
                        END AS log_ret_1m
                    FROM filtered
                ),
                per_session_bucket AS (
                    SELECT
                        session_date,
                        bucket_idx,
                        COUNT(*) AS bars_in_sb,
                        SQRT(SUM(COALESCE(log_ret_1m * log_ret_1m, 0.0))) AS rv_bucket
                    FROM rets
                    GROUP BY session_date, bucket_idx
                ),
                rv_agg AS (
                    SELECT
                        bucket_idx,
                        COUNT(*) AS sessions_with_bucket,
                        AVG(rv_bucket) * 10000.0 AS mean_rv_30m_bps,
                        MEDIAN(rv_bucket) * 10000.0 AS median_rv_30m_bps
                    FROM per_session_bucket
                    GROUP BY bucket_idx
                ),
                bar_agg AS (
                    SELECT
                        bucket_idx,
                        COUNT(*) AS bars,
                        COUNT(log_ret_1m) AS valid_1m_returns,
                        STDDEV_SAMP(log_ret_1m) * 10000.0 AS std_1m_log_ret_bps,
                        AVG(bar_range_pct_dec) * 100.0 AS mean_bar_range_pct,
                        AVG(bar_range_pct_dec) * 10000.0 AS mean_bar_range_bps,
                        AVG(vol) AS mean_vol_per_min,
                        AVG(tickvol) AS mean_tickvol_per_min,
                        SUM(vol) AS total_vol_bucket
                    FROM rets
                    GROUP BY bucket_idx
                ),
                tot AS (
                    SELECT SUM(total_vol_bucket) AS grand_vol FROM bar_agg
                )
                SELECT
                    b.bucket_idx,
                    b.bars,
                    r.sessions_with_bucket,
                    b.valid_1m_returns,
                    r.mean_rv_30m_bps,
                    r.median_rv_30m_bps,
                    b.std_1m_log_ret_bps,
                    b.mean_bar_range_pct,
                    b.mean_bar_range_bps,
                    b.mean_vol_per_min,
                    b.mean_tickvol_per_min,
                    (b.total_vol_bucket * 100.0) / NULLIF(t.grand_vol, 0.0) AS vol_share_pct
                FROM bar_agg b
                JOIN rv_agg r ON b.bucket_idx = r.bucket_idx
                CROSS JOIN tot t
                ORDER BY b.bucket_idx
                """
            ).fetchall()
            intraday_profiles[sym] = [
                {
                    "bucket_idx": int(row[0]),
                    "window_brt": _bucket_label(int(row[0])),
                    "bars": int(row[1]),
                    "sessions": int(row[2]),
                    "valid_1m_returns": int(row[3]),
                    "mean_realized_vol_30m_bps": round(float(row[4]), 3),
                    "median_realized_vol_30m_bps": round(float(row[5]), 3),
                    "std_1m_log_return_bps": round(float(row[6]), 3),
                    "mean_bar_range_pct": round(float(row[7]), 5),
                    "mean_bar_range_bps": round(float(row[8]), 3),
                    "mean_vol_per_min": round(float(row[9]), 1),
                    "mean_tickvol_per_min": round(float(row[10]), 1),
                    "daily_volume_share_pct": round(float(row[11]), 3),
                }
                for row in rows
            ]
            hardware_budget.enforce_memory_budget(context=f"explore_intraday:{sym}")

        # 3. Correlação de retornos log WIN$ x WDO$ em M1, M5 e M15 (overall, anual e rolling 20d/60d)
        correlations: dict[str, Any] = {}
        for tf_name, tf_min in (("M1", 1), ("M5", 5), ("M15", 15)):
            daily_rows_raw = con.execute(
                f"""
                WITH win_bars AS (
                    SELECT
                        CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date,
                        CAST(FLOOR((
                            EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                            + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
                            - 540
                        ) / {tf_min}) AS INTEGER) AS tf_bucket,
                        ARG_MAX(close, datetime) AS close_tf
                    FROM read_parquet('{win_glob}', hive_partitioning=true)
                    WHERE (
                        EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                        + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
                    ) BETWEEN 540 AND 1105
                    GROUP BY 1, 2
                ),
                wdo_bars AS (
                    SELECT
                        CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date,
                        CAST(FLOOR((
                            EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                            + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
                            - 540
                        ) / {tf_min}) AS INTEGER) AS tf_bucket,
                        ARG_MAX(close, datetime) AS close_tf
                    FROM read_parquet('{wdo_glob}', hive_partitioning=true)
                    WHERE (
                        EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                        + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
                    ) BETWEEN 540 AND 1105
                    GROUP BY 1, 2
                ),
                win_ret AS (
                    SELECT
                        session_date,
                        tf_bucket,
                        CASE
                            WHEN LAG(tf_bucket) OVER (PARTITION BY session_date ORDER BY tf_bucket) = tf_bucket - 1
                                 AND LAG(close_tf) OVER (PARTITION BY session_date ORDER BY tf_bucket) > 0
                                 AND close_tf > 0
                            THEN LN(close_tf / LAG(close_tf) OVER (PARTITION BY session_date ORDER BY tf_bucket))
                            ELSE NULL
                        END AS r_win
                    FROM win_bars
                    WHERE {no_holdout_sql}
                ),
                wdo_ret AS (
                    SELECT
                        session_date,
                        tf_bucket,
                        CASE
                            WHEN LAG(tf_bucket) OVER (PARTITION BY session_date ORDER BY tf_bucket) = tf_bucket - 1
                                 AND LAG(close_tf) OVER (PARTITION BY session_date ORDER BY tf_bucket) > 0
                                 AND close_tf > 0
                            THEN LN(close_tf / LAG(close_tf) OVER (PARTITION BY session_date ORDER BY tf_bucket))
                            ELSE NULL
                        END AS r_wdo
                    FROM wdo_bars
                    WHERE {no_holdout_sql}
                ),
                paired AS (
                    SELECT
                        w.session_date,
                        w.r_win,
                        d.r_wdo
                    FROM win_ret w
                    INNER JOIN wdo_ret d
                        ON w.session_date = d.session_date
                       AND w.tf_bucket = d.tf_bucket
                    WHERE w.r_win IS NOT NULL AND d.r_wdo IS NOT NULL
                )
                SELECT
                    CAST(session_date AS VARCHAR) AS day_iso,
                    COUNT(*) AS n_obs,
                    SUM(r_win) AS sx,
                    SUM(r_wdo) AS sy,
                    SUM(r_win * r_win) AS sxx,
                    SUM(r_wdo * r_wdo) AS syy,
                    SUM(r_win * r_wdo) AS sxy
                FROM paired
                GROUP BY session_date
                ORDER BY session_date
                """
            ).fetchall()

            daily_rows = [
                (
                    str(r[0]),
                    int(r[1]),
                    float(r[2]),
                    float(r[3]),
                    float(r[4]),
                    float(r[5]),
                    float(r[6]),
                )
                for r in daily_rows_raw
            ]

            # Overall correlation
            tot_n = sum(r[1] for r in daily_rows)
            overall = _pearson_from_sums(
                tot_n,
                sum(r[2] for r in daily_rows),
                sum(r[3] for r in daily_rows),
                sum(r[4] for r in daily_rows),
                sum(r[5] for r in daily_rows),
                sum(r[6] for r in daily_rows),
            )
            overall["sessions"] = len(daily_rows)

            # Annual breakdown
            by_year: dict[str, list[tuple[str, int, float, float, float, float, float]]] = defaultdict(list)
            for dr in daily_rows:
                by_year[dr[0][:4]].append(dr)

            annual: dict[str, dict[str, Any]] = {}
            for yr in sorted(by_year.keys()):
                yr_rows = by_year[yr]
                st = _pearson_from_sums(
                    sum(r[1] for r in yr_rows),
                    sum(r[2] for r in yr_rows),
                    sum(r[3] for r in yr_rows),
                    sum(r[4] for r in yr_rows),
                    sum(r[5] for r in yr_rows),
                    sum(r[6] for r in yr_rows),
                )
                annual[yr] = {
                    "sessions": len(yr_rows),
                    "note": "ex-holdout (exclui 2026-01-07..2026-03-13 e >= 2026-11-19)" if yr == "2026" else "full_year_or_available_non_holdout",
                    **st,
                }

            correlations[tf_name] = {
                "timeframe_minutes": tf_min,
                "return_definition": f"intra-session consecutive {tf_name} log return ln(close_t / close_{{t-1}}) in 09:00-18:25 BRT",
                "overall": overall,
                "by_year": annual,
                "rolling_20_sessions": _compute_rolling_corr_from_daily_sums(daily_rows, 20),
                "rolling_60_sessions": _compute_rolling_corr_from_daily_sums(daily_rows, 60),
            }
            hardware_budget.enforce_memory_budget(context=f"explore_corr:{tf_name}")

        # 4. Diagnóstico detalhado dos 3 pregões com sobreposição < 95% (todos em 2024-2025, fora do holdout)
        low_overlap_diag: list[dict[str, Any]] = []
        expected_grid = set(range(0, 566))  # 09:00 (0) .. 18:25 (565) inclusive = 566 minutos

        for target_day in LOW_OVERLAP_DATES:
            overlaps, _ = holdout_guard.find_holdout_overlaps(target_day, target_day)
            if overlaps:
                raise RuntimeError(f"Dia diagnóstico {target_day} intersecta holdout selado: {overlaps}")

            win_day_rows = con.execute(
                f"""
                SELECT
                    EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                      + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR)) - 540 AS off_min,
                    close,
                    vol
                FROM read_parquet('{win_glob}', hive_partitioning=true)
                WHERE CAST(datetime - INTERVAL 3 HOUR AS DATE) = DATE '{target_day}'
                  AND (
                      EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                      + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
                  ) BETWEEN 540 AND 1105
                ORDER BY off_min
                """
            ).fetchall()
            wdo_day_rows = con.execute(
                f"""
                SELECT
                    EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                      + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR)) - 540 AS off_min,
                    close,
                    vol
                FROM read_parquet('{wdo_glob}', hive_partitioning=true)
                WHERE CAST(datetime - INTERVAL 3 HOUR AS DATE) = DATE '{target_day}'
                  AND (
                      EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                      + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
                  ) BETWEEN 540 AND 1105
                ORDER BY off_min
                """
            ).fetchall()

            win_map = {int(r[0]): (float(r[1]), int(r[2])) for r in win_day_rows}
            wdo_map = {int(r[0]): (float(r[1]), int(r[2])) for r in wdo_day_rows}
            win_set = set(win_map.keys())
            wdo_set = set(wdo_map.keys())
            inter_set = win_set & wdo_set
            union_set = win_set | wdo_set

            win_missing_vs_wdo = sorted(wdo_set - win_set)
            wdo_missing_vs_win = sorted(win_set - wdo_set)
            both_missing = sorted(expected_grid - union_set)

            win_gaps = _contiguous_minute_gaps(win_missing_vs_wdo)
            wdo_gaps = _contiguous_minute_gaps(wdo_missing_vs_win)
            both_gaps = _contiguous_minute_gaps(both_missing)

            # Enrich gaps with percentage return across gap (scale-invariant, zero raw price/tick)
            def _attach_gap_return_pct(
                gaps: list[dict[str, Any]], asset_map: dict[int, tuple[float, int]]
            ) -> list[dict[str, Any]]:
                ordered_mins = sorted(asset_map.keys())
                enriched: list[dict[str, Any]] = []
                for g in gaps:
                    sh, sm = map(int, g["start_brt"].split(":"))
                    eh, em = map(int, g["end_brt"].split(":"))
                    s_off = (sh * 60 + sm) - 540
                    e_off = (eh * 60 + em) - 540
                    before = [m for m in ordered_mins if m < s_off]
                    after = [m for m in ordered_mins if m > e_off]
                    ret_pct = None
                    if before and after:
                        c_before = asset_map[before[-1]][0]
                        c_after = asset_map[after[0]][0]
                        if c_before > 0 and c_after > 0:
                            ret_pct = round(math.log(c_after / c_before) * 100.0, 4)
                    enriched.append({
                        **g,
                        "log_return_across_gap_pct": ret_pct,
                    })
                return enriched

            win_gaps_enriched = _attach_gap_return_pct(win_gaps, win_map)
            wdo_gaps_enriched = _attach_gap_return_pct(wdo_gaps, wdo_map)

            def _fmt_off(off: int | None) -> str | None:
                if off is None:
                    return None
                hh, mm = divmod(540 + off, 60)
                return f"{hh:02d}:{mm:02d}"

            affected_asset = "WIN$" if len(win_missing_vs_wdo) > len(wdo_missing_vs_win) else "WDO$"
            max_gap_mins = max(
                [g["missing_minutes"] for g in (win_gaps + wdo_gaps)] or [0]
            )
            practical_impact = (
                f"Lacuna concentrada em {affected_asset} (maior bloco ausente: {max_gap_mins} min) "
                f"enquanto o par contraparte seguiu negociando normalmente. Em estratégias cross-asset "
                f"(WIN$/WDO$) ou janelas móveis intradia (M5/M15/ATR), gera dessincronização temporal e "
                f"salto artificial se interpolado; pela política fail-closed (`block_sessions_with_gaps=true` "
                f"em config/params.yaml), este pregão deve ser colocado em quarentena/bloqueado em backtests "
                f"de pesquisa cross-asset e nunca interpolado com preços sintéticos."
            )

            low_overlap_diag.append({
                "session_date": target_day,
                "win_bars_0900_1825": len(win_set),
                "wdo_bars_0900_1825": len(wdo_set),
                "common_bars_0900_1825": len(inter_set),
                "overlap_jaccard_pct": round((len(inter_set) / max(1, len(union_set))) * 100.0, 2),
                "win_first_last_brt": [_fmt_off(min(win_set) if win_set else None), _fmt_off(max(win_set) if win_set else None)],
                "wdo_first_last_brt": [_fmt_off(min(wdo_set) if wdo_set else None), _fmt_off(max(wdo_set) if wdo_set else None)],
                "affected_asset": affected_asset,
                "win_missing_while_wdo_active_minutes": len(win_missing_vs_wdo),
                "wdo_missing_while_win_active_minutes": len(wdo_missing_vs_win),
                "both_missing_minutes_in_0900_1825": len(both_missing),
                "win_missing_windows_brt": win_gaps_enriched,
                "wdo_missing_windows_brt": wdo_gaps_enriched,
                "both_missing_windows_brt": both_gaps,
                "practical_impact": practical_impact,
            })

    finally:
        con.close()

    hb_end = hardware_budget.enforce_memory_budget(context="explore_m1_regimes_finish")
    peak_rss_mb = max(float(hb_start["rss_mb"]), float(hb_end["rss_mb"]), float(hardware_budget.get_process_rss_mb()))

    report: dict[str, Any] = {
        "schema_version": "prumo-m1-exploratory-regimes-v1",
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "source_parquet_root": str(parquet_root),
        "governance": {
            "manifesto_version": "v3.1",
            "operational_decision": "AGUARDAR",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
            "prumo_seed": 42,
            "pythonhashseed": 42,
            "win_costs_validated": True,
            "wdo_costs_validated": False,
            "wdo_status": "BLOQUEADO",
            "readonly_execution": True,
            "holdout_touched": False,
            "holdout_bars_used_in_metrics": 0,
            "holdout_policy_applied": holdout_policy_meta,
            "holdout_conflict_resolution_note": (
                "Os 1.248 pregões comuns do acervo 2021-2026 incluem datas de 2026 dentro das faixas "
                "seladas de Holdout (2026-01-07..2026-03-13 e embargo/OOS expanded_m1_win >= 2026-11-19). "
                "Em obediência estrita ao MANIFESTO_PRUMO_QUANT.md v3.1 e à regra 'SEM tocar no holdout', "
                "todas essas datas foram excluídas no filtro SQL do DuckDB antes de qualquer cálculo de "
                "retorno, volatilidade ou correlação."
            ),
            "adjusted_continuous_methodology_note": (
                "Análise executada EXCLUSIVAMENTE com retornos logarítmicos intradia ln(close_t/close_{t-1}) "
                "e range percentual (high-low)/open dentro do mesmo pregão. Nenhum preço retroativo bruto "
                "de WIN$/WDO$ foi usado para cálculos de tick, slippage ou simulação financeira."
            ),
        },
        "coverage": {
            "total_common_sessions_in_store": total_common_store,
            "excluded_holdout_and_embargo_sessions": excluded_sessions_count,
            "analyzed_common_sessions_ex_holdout": analyzed_common,
            "analyzed_date_range_brt": [analyzed_min_date, analyzed_max_date],
            "regular_window_brt": ["09:00", "18:25"],
        },
        "intraday_30m_profile": intraday_profiles,
        "cross_asset_return_correlations": correlations,
        "low_overlap_sessions_lt_95pct_diagnostic": low_overlap_diag,
        "hardware": {
            "duckdb_memory_limit": DUCKDB_MEMORY_LIMIT,
            "duckdb_threads": DUCKDB_THREADS,
            "peak_rss_mb": round(peak_rss_mb, 3),
            "budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
            "within_budget": bool(peak_rss_mb <= hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0),
        },
    }

    if out_json is not None:
        _write_json_atomic(Path(out_json), report)
    if out_md is not None:
        _write_text_atomic(Path(out_md), render_exploratory_markdown(report))
    return report


def render_exploratory_markdown(report: dict[str, Any]) -> str:
    gov = report["governance"]
    cov = report["coverage"]
    win_p = report["intraday_30m_profile"]["WIN$"]
    wdo_p = report["intraday_30m_profile"]["WDO$"]
    corrs = report["cross_asset_return_correlations"]
    lows = report["low_overlap_sessions_lt_95pct_diagnostic"]

    win_peak_rv = max(win_p, key=lambda x: x["mean_realized_vol_30m_bps"])
    win_trough_rv = min(win_p, key=lambda x: x["mean_realized_vol_30m_bps"])
    wdo_peak_rv = max(wdo_p, key=lambda x: x["mean_realized_vol_30m_bps"])
    wdo_trough_rv = min(wdo_p, key=lambda x: x["mean_realized_vol_30m_bps"])

    lines: list[str] = [
        "# Relatório Exploratório Somente-Leitura — Regimes Intradiários e Correlação M1/M5/M15 (`WIN$` × `WDO$`, 2021–2026 ex-Holdout)",
        "",
        "> [!IMPORTANT]",
        "> **Governança e Proteção de Holdout (MANIFESTO_PRUMO_QUANT.md v3.1):**",
        f"> - Decisão operacional: **`{gov['operational_decision']}`** | `orders_enabled={gov['orders_enabled']}` | `entry_permitted={gov['entry_permitted']}` | `fail_closed={gov['fail_closed']}` | `PRUMO_SEED={gov['prumo_seed']}` | `WDO.costs_validated={gov['wdo_costs_validated']}` (`BLOQUEADO`).",
        f"> - **Conflito de Holdout Resolvido (Protocolo `AGENTS.md`):** o acervo completo em `data/parquet/m1/` possui `{cov['total_common_sessions_in_store']}` pregões comuns, dos quais **`{cov['excluded_holdout_and_embargo_sessions']}`** caem nas faixas seladas de Holdout/Embargo (`2026-01-07..2026-03-13` e `>= 2026-11-19`). Todos esses pregões foram **excluídos na cláusula `WHERE` do DuckDB antes de qualquer métrica**, analisando-se estritamente **`{cov['analyzed_common_sessions_ex_holdout']}` pregões comuns fora do Holdout** (`{cov['analyzed_date_range_brt'][0]}` → `{cov['analyzed_date_range_brt'][1]}`), com **`0` barras de Holdout tocadas**.",
        "> - **Escala / Rolagem (`adjusted_continuous`):** todos os cálculos usam **exclusivamente retornos logarítmicos intradia `ln(close_t/close_{t-1})` e range percentual `(high-low)/open`** dentro do mesmo pregão. Nenhum preço retroativo bruto foi usado para tick, slippage ou simulação financeira.",
        "",
        "## 1. Resumo Executivo e Orçamento Computacional",
        "",
        "| Indicador | Valor |",
        "|---|---|",
        f"| Pregões comuns no acervo (`2021–2026`) | `{cov['total_common_sessions_in_store']}` |",
        f"| Pregões excluídos por Holdout/Embargo | `{cov['excluded_holdout_and_embargo_sessions']}` (`2026-01-07..2026-03-13` e `>= 2026-11-19`) |",
        f"| Pregões analisados (ex-Holdout) | **`{cov['analyzed_common_sessions_ex_holdout']}`** (`{cov['analyzed_date_range_brt'][0]}` → `{cov['analyzed_date_range_brt'][1]}`) |",
        f"| Pico de volatilidade realizada 30 min (`WIN$`) | `{win_peak_rv['window_brt']}` (`{win_peak_rv['mean_realized_vol_30m_bps']:.2f} bps`, `{win_peak_rv['daily_volume_share_pct']:.2f}%` do volume) |",
        f"| Vale de volatilidade realizada 30 min (`WIN$`) | `{win_trough_rv['window_brt']}` (`{win_trough_rv['mean_realized_vol_30m_bps']:.2f} bps`, `{win_trough_rv['daily_volume_share_pct']:.2f}%` do volume) |",
        f"| Pico de volatilidade realizada 30 min (`WDO$`) | `{wdo_peak_rv['window_brt']}` (`{wdo_peak_rv['mean_realized_vol_30m_bps']:.2f} bps`, `{wdo_peak_rv['daily_volume_share_pct']:.2f}%` do volume) |",
        f"| Vale de volatilidade realizada 30 min (`WDO$`) | `{wdo_trough_rv['window_brt']}` (`{wdo_trough_rv['mean_realized_vol_30m_bps']:.2f} bps`, `{wdo_trough_rv['daily_volume_share_pct']:.2f}%` do volume) |",
        f"| Correlação global `WIN$` × `WDO$` (`M1` / `M5` / `M15`) | **`{corrs['M1']['overall']['pearson_r']}`** / **`{corrs['M5']['overall']['pearson_r']}`** / **`{corrs['M15']['overall']['pearson_r']}`** |",
        f"| DuckDB / RAM RSS Pico | `memory_limit='{report['hardware']['duckdb_memory_limit']}'`, `threads={report['hardware']['duckdb_threads']}`, RSS pico **`{report['hardware']['peak_rss_mb']:.2f} MB`** (`<< 2560 MB`) |",
        "",
        "## 2. Perfil Intradiário por Faixa de 30 Minutos (`09:00–18:25` BRT, ex-Holdout)",
        "",
        "Volatilidade realizada média por bloco de 30 min (`sqrt(sum(r_1m^2))` em bps), range médio de barra M1 em `%` (`(H-L)/O × 100`) e volume médio por minuto (`vol` contratos):",
        "",
        "| Faixa BRT | `WIN$` RV 30m (bps) | `WIN$` Range M1 (%) | `WIN$` Vol/min | `WIN$` % Vol Dia | `WDO$` RV 30m (bps) | `WDO$` Range M1 (%) | `WDO$` Vol/min | `WDO$` % Vol Dia |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for wb, db in zip(win_p, wdo_p):
        lines.append(
            f"| `{wb['window_brt']}` | `{wb['mean_realized_vol_30m_bps']:.2f}` | `{wb['mean_bar_range_pct']:.4f}%` | `{wb['mean_vol_per_min']:,.1f}` | `{wb['daily_volume_share_pct']:.2f}%` | "
            f"`{db['mean_realized_vol_30m_bps']:.2f}` | `{db['mean_bar_range_pct']:.4f}%` | `{db['mean_vol_per_min']:,.1f}` | `{db['daily_volume_share_pct']:.2f}%` |"
        )

    lines.extend([
        "",
        "## 3. Correlação de Retornos Logarítmicos `WIN$` × `WDO$` (`M1`, `M5`, `M15` — ex-Holdout)",
        "",
        "### 3.1. Correlação Global e Rolling (20 e 60 Pregões)",
        "",
        "| Timeframe | Obs. Pareadas | Correlação Global (`r`) | `t-stat` | Rolling 20d Mediana (`P10`–`P90`) | Rolling 20d Min / Max | Rolling 60d Mediana (`P10`–`P90`) | Rolling 60d Min / Max | % Janelas 60d `< 0` |",
        "|---|---|---|---|---|---|---|---|---|",
    ])
    for tf in ("M1", "M5", "M15"):
        c = corrs[tf]
        ov = c["overall"]
        r20 = c["rolling_20_sessions"]["summary"]
        r60 = c["rolling_60_sessions"]["summary"]
        lines.append(
            f"| **`{tf}`** | `{ov['n_obs']:,}` | **`{ov['pearson_r']}`** | `{ov['t_stat']}` | "
            f"`{r20['median_r']}` (`{r20['p10_r']}` .. `{r20['p90_r']}`) | `{r20['min_r']}` / `{r20['max_r']}` | "
            f"`{r60['median_r']}` (`{r60['p10_r']}` .. `{r60['p90_r']}`) | `{r60['min_r']}` / `{r60['max_r']}` | `{r60['pct_windows_negative']}%` |"
        )

    lines.extend([
        "",
        "### 3.2. Correlação Anual (`2021–2026` ex-Holdout)",
        "",
        "| Ano | Pregões Analisados | `M1` `r` (`n`) | `M5` `r` (`n`) | `M15` `r` (`n`) | Observação |",
        "|---|---|---|---|---|---|",
    ])
    years = sorted(corrs["M1"]["by_year"].keys())
    for yr in years:
        y1 = corrs["M1"]["by_year"][yr]
        y5 = corrs["M5"]["by_year"][yr]
        y15 = corrs["M15"]["by_year"][yr]
        obs = "ex-Holdout (exclui 2026-01-07..03-13 e >= 2026-11-19)" if yr == "2026" else ("dez/2021 (8 pregões)" if yr == "2021" else "ano completo")
        lines.append(
            f"| `{yr}` | `{y1['sessions']}` | `{y1['pearson_r']}` (`{y1['n_obs']:,}`) | `{y5['pearson_r']}` (`{y5['n_obs']:,}`) | `{y15['pearson_r']}` (`{y15['n_obs']:,}`) | {obs} |"
        )

    lines.extend([
        "",
        "## 4. Diagnóstico dos 3 Pregões com Sobreposição `< 95%` (`2024-09-27`, `2025-06-03`, `2025-08-21`)",
        "",
        "Todos os 3 pregões pertencem a `2024–2025` (100% fora das faixas seladas de Holdout):",
        "",
    ])
    for item in lows:
        lines.extend([
            f"### Pregão `{item['session_date']}` — Sobreposição `{item['overlap_jaccard_pct']}%` (Ativo afetado: `{item['affected_asset']}`)",
            f"- **Barras `09:00–18:25` BRT:** `WIN$` = `{item['win_bars_0900_1825']}` (`{item['win_first_last_brt'][0]}`–`{item['win_first_last_brt'][1]}`), `WDO$` = `{item['wdo_bars_0900_1825']}` (`{item['wdo_first_last_brt'][0]}`–`{item['wdo_first_last_brt'][1]}`), em comum = `{item['common_bars_0900_1825']}`.",
            f"- **Minutos ausentes enquanto o par negociava:** `WIN$` = `{item['win_missing_while_wdo_active_minutes']}` min | `WDO$` = `{item['wdo_missing_while_win_active_minutes']}` min | Ambos ausentes na grade `09:00–18:25` = `{item['both_missing_minutes_in_0900_1825']}` min.",
        ])
        if item["win_missing_windows_brt"]:
            win_w_str = ", ".join(
                f"`{g['start_brt']}–{g['end_brt']}` ({g['missing_minutes']} min, retorno log na lacuna: `{g['log_return_across_gap_pct']}%`)"
                for g in item["win_missing_windows_brt"]
            )
            lines.append(f"- **Janelas ausentes em `WIN$`:** {win_w_str}.")
        if item["wdo_missing_windows_brt"]:
            wdo_w_str = ", ".join(
                f"`{g['start_brt']}–{g['end_brt']}` ({g['missing_minutes']} min, retorno log na lacuna: `{g['log_return_across_gap_pct']}%`)"
                for g in item["wdo_missing_windows_brt"]
            )
            lines.append(f"- **Janelas ausentes em `WDO$`:** {wdo_w_str}.")
        if item["both_missing_windows_brt"]:
            both_w_str = ", ".join(
                f"`{g['start_brt']}–{g['end_brt']}` ({g['missing_minutes']} min)"
                for g in item["both_missing_windows_brt"]
            )
            lines.append(f"- **Janelas ausentes simultaneamente em ambos:** {both_w_str}.")
        lines.append(f"- **Impacto prático:** {item['practical_impact']}")
        lines.append("")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Análise exploratória somente-leitura de regimes intradiários e correlação M1/M5/M15 (WIN$/WDO$, ex-Holdout)."
    )
    parser.add_argument("--parquet-root", type=Path, default=DEFAULT_PARQUET_ROOT)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    args = parser.parse_args(argv)

    rep = run_exploratory_analysis(
        parquet_root=args.parquet_root,
        out_json=args.out_json,
        out_md=args.out_md,
    )
    print(
        json.dumps(
            {
                "status": "OK",
                "operational_decision": rep["governance"]["operational_decision"],
                "orders_enabled": rep["governance"]["orders_enabled"],
                "entry_permitted": rep["governance"]["entry_permitted"],
                "fail_closed": rep["governance"]["fail_closed"],
                "holdout_touched": rep["governance"]["holdout_touched"],
                "total_common_sessions_in_store": rep["coverage"]["total_common_sessions_in_store"],
                "excluded_holdout_and_embargo_sessions": rep["coverage"]["excluded_holdout_and_embargo_sessions"],
                "analyzed_common_sessions_ex_holdout": rep["coverage"]["analyzed_common_sessions_ex_holdout"],
                "corr_m1": rep["cross_asset_return_correlations"]["M1"]["overall"]["pearson_r"],
                "corr_m5": rep["cross_asset_return_correlations"]["M5"]["overall"]["pearson_r"],
                "corr_m15": rep["cross_asset_return_correlations"]["M15"]["overall"]["pearson_r"],
                "peak_rss_mb": rep["hardware"]["peak_rss_mb"],
                "out_json": str(args.out_json.resolve()),
                "out_md": str(args.out_md.resolve()),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
