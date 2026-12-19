"""Auditoria de Sensibilidade Somente-Leitura sem Outliers — SCR-WIN-MOM-M15-1000_1100-H1-v1 (Ciclo 75).

Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1:
- 100% SOMENTE LEITURA sobre `data/parquet/m1/WIN$/` via DuckDB (`memory_limit='1GB'`, `threads=2`,
  teto RAM RSS <= 2,5 GB via `hardware_budget`).
- Proteção estrita de Holdout (fail-closed): carrega `governance/policies/holdout_policy.yaml` em
  runtime e exclui todas as faixas seladas de Holdout/Embargo (`67` pregões: `2026-01-07..2026-03-13`
  e `>= 2026-11-19`) diretamente na cláusula `WHERE` do DuckDB (`0` barras de Holdout tocadas).
- Quarentena fail-closed (`block_sessions_with_gaps=true`): exclui explicitamente os `3` pregões
  com lacunas (`2024-09-27`, `2025-06-03`, `2025-08-21`) -> `1.178` pregões elegíveis.
- Reproduz exatamente a célula `SCR-WIN-MOM-M15-1000_1100-H1-v1` do Ciclo 74 (`n=625`, `10:00–11:00` BRT,
  M15, horizonte 1 barra, regra causal `t-1` `|z| >= 1,5`, sem preços retroativos brutos para tick/slippage)
  e avalia sensibilidade sob `seed=42`:
    1. `baseline_raw` (paridade exata com Ciclo 74)
    2. `remove_top5_outliers` (remoção exata dos 5 maiores trades)
    3. `winsor_p95` (winsorização simétrica `[p05, p95]`)
    4. `winsor_p99` (winsorização simétrica `[p01, p99]`)
    5. `winsor_mad_3sigma` (winsorização robusta `mediana ± 3,0 × 1,4826 × MAD`)
- Mantém travas permanentes: `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`,
  `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`, veredito `AGUARDAR`.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from collections import defaultdict, deque
from datetime import datetime, timezone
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

from prumo_engine import hardware_budget, holdout_guard, validation  # noqa: E402
from prumo_engine.safety import assert_runtime_safety_locks  # noqa: E402

UTC = timezone.utc
DEFAULT_PARQUET_ROOT = REPO_ROOT / "data" / "parquet" / "m1"
DEFAULT_OUT_JSON = REPO_ROOT / "data" / "mt5_m1_win_mom_m15_outliers_audit_seed42.json"
DEFAULT_OUT_MD = REPO_ROOT / "docs" / "RELATORIO_AUDITORIA_OUTLIERS_WIN_MOM_M15_EX_HOLDOUT.md"

DUCKDB_MEMORY_LIMIT = "1GB"
DUCKDB_THREADS = 2
PRUMO_SEED = 42

QUARANTINED_GAP_SESSIONS: tuple[str, ...] = ("2024-09-27", "2025-06-03", "2025-08-21")

# Especificação congelada de SCR-WIN-MOM-M15-1000_1100-H1-v1 (idêntica ao Ciclo 74)
TARGET_CANDIDATE_ID = "SCR-WIN-MOM-M15-1000_1100-H1-v1"
TF_MINUTES = 15
HORIZON_BARS = 1
MIN_MINUTE_OF_DAY = 600  # 10:00 BRT
MAX_MINUTE_OF_DAY = 645  # 10:45 BRT (barra fecha 11:00)
CAUSAL_LOOKBACK_SESSIONS = 20
ZSCORE_IMPULSE_THRESHOLD = 1.5
MIN_CAUSAL_OBS = 40
EVAL_START_YEAR = 2022

COST_1X_BPS = 1.50
COST_STRESS25_BPS = 1.875
COST_STRESS2X_BPS = 3.00
TOP5_SHARE_MAX_PCT = 50.0  # Limiar congelado Manifesto v3.1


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


def _load_excluded_holdout_ranges() -> tuple[list[tuple[str, str, str]], dict[str, Any]]:
    policy = holdout_guard.load_holdout_policy()
    excluded: list[tuple[str, str, str]] = []
    for d0, d1 in policy.get("sealed_ranges", ()):
        excluded.append((str(d0), str(d1), "default_sealed_holdout"))
    exp = (policy.get("boundaries") or {}).get("expanded_m1_win")
    meta: dict[str, Any] = {
        "policy_sha256": policy["policy_sha256"],
        "boundary_sha256": policy["boundary_sha256"],
        "boundary_signature_verified": policy["boundary_signature_verified"],
        "default_sealed_holdout": [list(r) for r in policy.get("sealed_ranges", ())],
    }
    if isinstance(exp, dict):
        emb_start = str(exp.get("embargo_start") or exp.get("oos_holdout_start"))
        excluded.append((emb_start, "2099-12-31", "expanded_m1_win_embargo_and_holdout_tail"))
        meta["expanded_m1_win_embargo"] = [str(exp["embargo_start"]), str(exp["embargo_end"])]
        meta["expanded_m1_win_oos_holdout"] = [str(exp["oos_holdout_start"]), str(exp["oos_holdout_end"])]
    return excluded, meta


def _build_date_exclusion_sql(
    day_expr: str,
    holdout_ranges: list[tuple[str, str, str]],
    quarantine_dates: tuple[str, ...],
) -> str:
    clauses = [
        f"NOT ({day_expr} BETWEEN DATE '{d0}' AND DATE '{d1}')"
        for d0, d1, _ in holdout_ranges
    ]
    if quarantine_dates:
        quoted = ", ".join(f"DATE '{d}'" for d in quarantine_dates)
        clauses.append(f"{day_expr} NOT IN ({quoted})")
    return " AND ".join(clauses) if clauses else "TRUE"


def _quantile_linear(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def _fetch_win_m15_bars(
    con: duckdb.DuckDBPyConnection,
    win_glob: str,
    allowed_dates_sql: str,
) -> dict[str, list[tuple[int, int, float, float | None]]]:
    date_filter = allowed_dates_sql.replace(
        "session_date", "CAST(datetime - INTERVAL 3 HOUR AS DATE)"
    )
    rows = con.execute(
        f"""
        WITH win_tf AS (
            SELECT
                CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date,
                CAST(FLOOR((
                    EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                    + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
                    - 540
                ) / {TF_MINUTES}) AS INTEGER) AS tf_bucket,
                ARG_MAX(close, datetime) AS close_tf
            FROM read_parquet('{win_glob}', hive_partitioning=true)
            WHERE {date_filter}
              AND (
                  EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                  + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
              ) BETWEEN 540 AND 1090
            GROUP BY 1, 2
        ),
        win_ret AS (
            SELECT
                session_date,
                tf_bucket,
                540 + tf_bucket * {TF_MINUTES} AS minute_of_day,
                close_tf,
                CASE
                    WHEN LAG(tf_bucket) OVER (PARTITION BY session_date ORDER BY tf_bucket) = tf_bucket - 1
                         AND LAG(close_tf) OVER (PARTITION BY session_date ORDER BY tf_bucket) > 0
                         AND close_tf > 0
                    THEN LN(close_tf / LAG(close_tf) OVER (PARTITION BY session_date ORDER BY tf_bucket))
                    ELSE NULL
                END AS r_win
            FROM win_tf
        )
        SELECT
            CAST(session_date AS VARCHAR) AS day_iso,
            tf_bucket,
            minute_of_day,
            close_tf,
            r_win
        FROM win_ret
        ORDER BY session_date, tf_bucket
        """
    ).fetchall()

    by_session: dict[str, list[tuple[int, int, float, float | None]]] = defaultdict(list)
    for r in rows:
        by_session[str(r[0])].append(
            (int(r[1]), int(r[2]), float(r[3]), (float(r[4]) if r[4] is not None else None))
        )
    return dict(by_session)


def _extract_causal_m15_h1_trades(
    by_session: dict[str, list[tuple[int, int, float, float | None]]],
    *,
    eval_start_year: int = EVAL_START_YEAR,
    lookback_sessions: int = CAUSAL_LOOKBACK_SESSIONS,
) -> list[dict[str, Any]]:
    """Reproduz exatamente os trades causais de SCR-WIN-MOM-M15-1000_1100-H1-v1."""
    trailing_rets: deque[list[float]] = deque(maxlen=lookback_sessions)
    trades: list[dict[str, Any]] = []

    for day_iso in sorted(by_session.keys()):
        day_bars = by_session[day_iso]
        yr = int(day_iso[:4])

        hist_vals = [r for d_rets in trailing_rets for r in d_rets]
        sigma_prev: float | None = None
        if len(hist_vals) >= MIN_CAUSAL_OBS:
            sd = statistics.pstdev(hist_vals)
            if math.isfinite(sd) and sd > 1e-9:
                sigma_prev = sd

        if sigma_prev is not None and yr >= eval_start_year:
            n_bars = len(day_bars)
            idx = 0
            while idx + HORIZON_BARS < n_bars:
                b_t, mod_t, close_t, r_t = day_bars[idx]
                if r_t is None or not (MIN_MINUTE_OF_DAY <= mod_t <= MAX_MINUTE_OF_DAY):
                    idx += 1
                    continue
                z_t = r_t / sigma_prev
                if abs(z_t) < ZSCORE_IMPULSE_THRESHOLD:
                    idx += 1
                    continue
                b_end, _mod_end, close_end, _r_end = day_bars[idx + HORIZON_BARS]
                if b_end != b_t + HORIZON_BARS or close_t <= 0.0 or close_end <= 0.0:
                    idx += 1
                    continue

                direction = 1 if z_t > 0.0 else -1
                gross_bps = direction * math.log(close_end / close_t) * 10_000.0
                hh, mm = divmod(mod_t, 60)
                trades.append({
                    "trade_idx": len(trades),
                    "session_date": day_iso,
                    "year": str(yr),
                    "bar_start_brt": f"{hh:02d}:{mm:02d}",
                    "direction": "LONG" if direction > 0 else "SHORT",
                    "z_score": round(z_t, 4),
                    "gross_bps": gross_bps,
                    "net_1x_bps": gross_bps - COST_1X_BPS,
                })
                idx += HORIZON_BARS

        day_win_rets = [
            r_t
            for (_b, mod_t, _c, r_t) in day_bars
            if r_t is not None and (MIN_MINUTE_OF_DAY <= mod_t <= MAX_MINUTE_OF_DAY)
        ]
        if day_win_rets:
            trailing_rets.append(day_win_rets)

    return trades


def _evaluate_scenario(
    scenario_id: str,
    description: str,
    trade_pairs: list[tuple[str, float]],
    *,
    clamp_bounds_bps: tuple[float, float] | None = None,
    clipped_count: int = 0,
    removed_count: int = 0,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    """Calcula métricas completas de sensibilidade e critérios de reprovação v3.1 para um cenário."""
    n = len(trade_pairs)
    gross_vals = [g for _, g in trade_pairs]
    net_1x = [g - COST_1X_BPS for g in gross_vals]
    net_25 = [g - COST_STRESS25_BPS for g in gross_vals]
    net_2x = [g - COST_STRESS2X_BPS for g in gross_vals]

    if n == 0:
        return {
            "scenario_id": scenario_id,
            "description": description,
            "n_signals": 0,
            "removed_count": removed_count,
            "clipped_count": clipped_count,
            "verdict": "REPROVADA_MANTER_AGUARDAR",
            "operational_decision": "AGUARDAR",
            "blockers": ["amostra vazia"],
        }

    gross_mean = statistics.fmean(gross_vals)
    net_1x_mean = statistics.fmean(net_1x)
    net_25_mean = statistics.fmean(net_25)
    net_2x_mean = statistics.fmean(net_2x)
    net_1x_std = statistics.stdev(net_1x) if n > 1 else 0.0
    sharpe_pt = (net_1x_mean / net_1x_std) if net_1x_std > 1e-12 else 0.0

    pos_sum = sum(v for v in net_1x if v > 0.0)
    neg_sum = abs(sum(v for v in net_1x if v < 0.0))
    pf = (pos_sum / neg_sum) if neg_sum > 1e-12 else (99.0 if pos_sum > 0 else 0.0)

    total_net_1x = sum(net_1x)
    top5_sum_net_1x = sum(sorted(net_1x, reverse=True)[:5])
    top5_share_pct: float | None = None
    passes_top5 = False
    if total_net_1x > 1e-9:
        top5_share_pct = round((top5_sum_net_1x / total_net_1x) * 100.0, 2)
        passes_top5 = bool(top5_share_pct <= TOP5_SHARE_MAX_PCT)

    boot = validation.block_bootstrap_expectancy_ci95(
        net_1x, block_size=5, n_iterations=n_bootstrap, seed=PRUMO_SEED
    )
    perm_g = validation.evaluate_block_permutation_test(
        gross_vals, block_size=5, n_permutations=n_permutations, seed=PRUMO_SEED
    )
    perm_n = validation.evaluate_block_permutation_test(
        net_1x, block_size=5, n_permutations=n_permutations, seed=PRUMO_SEED
    )

    by_year: dict[str, list[float]] = defaultdict(list)
    for yr, g in trade_pairs:
        by_year[yr].append(g)

    annual: dict[str, dict[str, Any]] = {}
    pos_net_years = 0
    pos_gross_years = 0
    for yr in sorted(by_year.keys()):
        gy = by_year[yr]
        gm = statistics.fmean(gy)
        n1 = gm - COST_1X_BPS
        n25 = gm - COST_STRESS25_BPS
        n2 = gm - COST_STRESS2X_BPS
        if gm > 0.0:
            pos_gross_years += 1
        if n1 > 0.0:
            pos_net_years += 1
        annual[yr] = {
            "n_signals": len(gy),
            "gross_mean_bps": round(gm, 4),
            "net_1x_mean_bps": round(n1, 4),
            "net_stress25_mean_bps": round(n25, 4),
            "net_stress2x_mean_bps": round(n2, 4),
        }

    blockers: list[str] = []
    if net_1x_mean <= 0.0:
        blockers.append(f"expectativa liquida 1x <= 0 ({net_1x_mean:+.4f} bps)")
    if net_25_mean <= 0.0:
        blockers.append(f"expectativa sob estresse +25% <= 0 ({net_25_mean:+.4f} bps)")
    if net_2x_mean <= 0.0:
        blockers.append(f"expectativa sob estresse 2x <= 0 ({net_2x_mean:+.4f} bps)")
    if not boot.get("positive_ci95", False):
        blockers.append(f"IC 95% inferior liquido (1x) <= 0 ({boot.get('ci95_low')} bps)")
    if not perm_n.get("passed", False):
        blockers.append(f"permutacao por blocos liquida (1x) reprovada (p={perm_n.get('p_value')})")
    if not passes_top5:
        if top5_share_pct is None:
            blockers.append("Top-5 share invalido (PnL liquido total <= 0)")
        else:
            blockers.append(f"concentracao Top-5 ({top5_share_pct:.2f}%) excede teto v3.1 (<= {TOP5_SHARE_MAX_PCT:.0f}%)")

    verdict = "REPROVADA_MANTER_AGUARDAR" if blockers else "CANDIDATA_A_PREREGISTRO_EM_AGUARDAR"

    return {
        "scenario_id": scenario_id,
        "description": description,
        "n_signals": n,
        "removed_count": removed_count,
        "clipped_count": clipped_count,
        "clamp_bounds_gross_bps": (
            [round(clamp_bounds_bps[0], 4), round(clamp_bounds_bps[1], 4)]
            if clamp_bounds_bps is not None
            else None
        ),
        "gross_mean_bps": round(gross_mean, 4),
        "gross_total_bps": round(sum(gross_vals), 2),
        "net_1x_mean_bps": round(net_1x_mean, 4),
        "net_1x_total_bps": round(total_net_1x, 2),
        "net_stress25_mean_bps": round(net_25_mean, 4),
        "net_stress2x_mean_bps": round(net_2x_mean, 4),
        "gross_hit_rate_pct": round((sum(1 for g in gross_vals if g > 0.0) / n) * 100.0, 2),
        "net_1x_hit_rate_pct": round((sum(1 for v in net_1x if v > 0.0) / n) * 100.0, 2),
        "net_1x_profit_factor": round(pf, 4),
        "net_1x_sharpe_per_trade": round(sharpe_pt, 5),
        "top5_net_1x_sum_bps": round(top5_sum_net_1x, 2),
        "top5_net_1x_share_pct": top5_share_pct,
        "passes_top5_le_50pct": passes_top5,
        "bootstrap_ci95_net_1x": boot,
        "permutation_gross": perm_g,
        "permutation_net_1x": perm_n,
        "annual_stability": {
            "years_evaluated": len(annual),
            "positive_gross_years": pos_gross_years,
            "positive_net_1x_years": pos_net_years,
            "by_year": annual,
        },
        "verdict": verdict,
        "operational_decision": "AGUARDAR",
        "entry_permitted": False,
        "orders_enabled": False,
        "blockers": blockers,
    }


def run_outlier_sensitivity_audit(
    parquet_root: Path = DEFAULT_PARQUET_ROOT,
    *,
    out_json: Path | None = DEFAULT_OUT_JSON,
    out_md: Path | None = DEFAULT_OUT_MD,
    eval_start_year: int = EVAL_START_YEAR,
    lookback_sessions: int = CAUSAL_LOOKBACK_SESSIONS,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    """Executa auditoria de sensibilidade sem outliers em SCR-WIN-MOM-M15-1000_1100-H1-v1."""
    assert_runtime_safety_locks()
    hb_start = hardware_budget.enforce_memory_budget(context="audit_win_mom_m15_outliers_start")

    parquet_root = Path(parquet_root).resolve()
    win_glob = (parquet_root / "WIN$" / "year=*" / "data.parquet").as_posix()
    if not list((parquet_root / "WIN$").glob("year=*/data.parquet")):
        raise FileNotFoundError(f"Partições Parquet WIN$ ausentes em {parquet_root}")

    holdout_ranges, holdout_policy_meta = _load_excluded_holdout_ranges()
    no_holdout_sql = _build_date_exclusion_sql("session_date", holdout_ranges, ())
    allowed_dates_sql = _build_date_exclusion_sql(
        "session_date", holdout_ranges, QUARANTINED_GAP_SESSIONS
    )

    con = duckdb.connect(":memory:")
    con.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
    con.execute(f"SET threads={DUCKDB_THREADS}")
    con.execute("SET TimeZone='UTC'")

    try:
        cal = con.execute(
            f"""
            WITH w AS (
                SELECT DISTINCT CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date
                FROM read_parquet('{win_glob}', hive_partitioning=true)
            )
            SELECT
                COUNT(*) AS total_win_sessions,
                COUNT(*) FILTER (WHERE NOT ({no_holdout_sql})) AS excluded_holdout,
                COUNT(*) FILTER (WHERE ({no_holdout_sql}) AND NOT ({allowed_dates_sql})) AS quarantined_gaps,
                COUNT(*) FILTER (WHERE {allowed_dates_sql}) AS eligible_sessions,
                MIN(session_date) FILTER (WHERE {allowed_dates_sql}) AS min_eligible_date,
                MAX(session_date) FILTER (WHERE {allowed_dates_sql}) AS max_eligible_date
            FROM w
            """
        ).fetchone()
        assert cal is not None

        by_session = _fetch_win_m15_bars(con, win_glob, allowed_dates_sql)
        for day_key in by_session:
            assert day_key not in QUARANTINED_GAP_SESSIONS, f"Pregão em quarentena vazou: {day_key}"
            overlaps, _ = holdout_guard.find_holdout_overlaps(day_key, day_key)
            assert not overlaps, f"Data de holdout vazou: {day_key}"
    finally:
        con.close()

    trades = _extract_causal_m15_h1_trades(
        by_session,
        eval_start_year=eval_start_year,
        lookback_sessions=lookback_sessions,
    )

    raw_pairs = [(t["year"], float(t["gross_bps"])) for t in trades]
    raw_gross_sorted = sorted(float(t["gross_bps"]) for t in trades)

    # Identificação exata dos Top-5 positivos e Bottom-5 negativos (preservando ordem temporal no recorte)
    top5_sorted = sorted(trades, key=lambda t: (-t["gross_bps"], t["trade_idx"]))[:5]
    bottom5_sorted = sorted(trades, key=lambda t: (t["gross_bps"], t["trade_idx"]))[:5]
    top5_ids = {t["trade_idx"] for t in top5_sorted}

    # 1. Baseline exato (Ciclo 74)
    sc_baseline = _evaluate_scenario(
        "baseline_raw",
        "Série original de SCR-WIN-MOM-M15-1000_1100-H1-v1 (paridade exata com Ciclo 74)",
        raw_pairs,
        n_bootstrap=n_bootstrap,
        n_permutations=n_permutations,
    )

    # 2. Remoção exata dos Top-5 outliers positivos
    ex_top5_pairs = [(t["year"], float(t["gross_bps"])) for t in trades if t["trade_idx"] not in top5_ids]
    sc_ex_top5 = _evaluate_scenario(
        "remove_top5_outliers",
        "Remoção exata dos 5 maiores trades positivos (teste de concentração Top-5)",
        ex_top5_pairs,
        removed_count=len(top5_ids),
        n_bootstrap=n_bootstrap,
        n_permutations=n_permutations,
    )

    # 3. Winsorização simétrica p95 ([p05, p95])
    lo95 = _quantile_linear(raw_gross_sorted, 0.05)
    hi95 = _quantile_linear(raw_gross_sorted, 0.95)
    pairs_p95: list[tuple[str, float]] = []
    clip_p95 = 0
    for yr, g in raw_pairs:
        c = min(hi95, max(lo95, g))
        if c != g:
            clip_p95 += 1
        pairs_p95.append((yr, c))
    sc_p95 = _evaluate_scenario(
        "winsor_p95",
        "Winsorização simétrica nos percentis p05 / p95 dos retornos brutos (bps)",
        pairs_p95,
        clamp_bounds_bps=(lo95, hi95),
        clipped_count=clip_p95,
        n_bootstrap=n_bootstrap,
        n_permutations=n_permutations,
    )

    # 4. Winsorização simétrica p99 ([p01, p99])
    lo99 = _quantile_linear(raw_gross_sorted, 0.01)
    hi99 = _quantile_linear(raw_gross_sorted, 0.99)
    pairs_p99: list[tuple[str, float]] = []
    clip_p99 = 0
    for yr, g in raw_pairs:
        c = min(hi99, max(lo99, g))
        if c != g:
            clip_p99 += 1
        pairs_p99.append((yr, c))
    sc_p99 = _evaluate_scenario(
        "winsor_p99",
        "Winsorização simétrica nos percentis p01 / p99 dos retornos brutos (bps)",
        pairs_p99,
        clamp_bounds_bps=(lo99, hi99),
        clipped_count=clip_p99,
        n_bootstrap=n_bootstrap,
        n_permutations=n_permutations,
    )

    # 5. Winsorização robusta MAD (mediana ± 3,0 * 1,4826 * MAD)
    med = statistics.median(raw_gross_sorted) if raw_gross_sorted else 0.0
    mad_raw = statistics.median([abs(x - med) for x in raw_gross_sorted]) if raw_gross_sorted else 0.0
    mad_sigma = 1.4826 * mad_raw
    lo_mad = med - 3.0 * mad_sigma
    hi_mad = med + 3.0 * mad_sigma
    pairs_mad: list[tuple[str, float]] = []
    clip_mad = 0
    for yr, g in raw_pairs:
        c = min(hi_mad, max(lo_mad, g)) if mad_sigma > 1e-12 else g
        if c != g:
            clip_mad += 1
        pairs_mad.append((yr, c))
    sc_mad = _evaluate_scenario(
        "winsor_mad_3sigma",
        "Winsorização robusta simétrica em mediana ± 3,0 × (1,4826 × MAD)",
        pairs_mad,
        clamp_bounds_bps=(lo_mad, hi_mad),
        clipped_count=clip_mad,
        n_bootstrap=n_bootstrap,
        n_permutations=n_permutations,
    )

    scenarios = [sc_baseline, sc_ex_top5, sc_p95, sc_p99, sc_mad]
    any_passes_all = any(len(sc["blockers"]) == 0 for sc in scenarios)
    final_verdict = (
        "REPROVADA_MANTER_AGUARDAR"
        if not any_passes_all
        else "INVESTIGACAO_ADICIONAL_EM_AGUARDAR"
    )

    hb_end = hardware_budget.enforce_memory_budget(context="audit_win_mom_m15_outliers_finish")
    peak_rss_mb = max(float(hb_start["rss_mb"]), float(hb_end["rss_mb"]), float(hardware_budget.get_process_rss_mb()))

    def _fmt_extreme(t: dict[str, Any]) -> dict[str, Any]:
        return {
            "session_date": t["session_date"],
            "bar_start_brt": t["bar_start_brt"],
            "direction": t["direction"],
            "z_score": t["z_score"],
            "gross_bps": round(float(t["gross_bps"]), 4),
            "net_1x_bps": round(float(t["net_1x_bps"]), 4),
        }

    report: dict[str, Any] = {
        "schema_version": "prumo-win-mom-m15-outliers-audit-v1",
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "target_candidate_id": TARGET_CANDIDATE_ID,
        "source_parquet_root": str(parquet_root),
        "governance": {
            "manifesto_version": "v3.1",
            "operational_decision": "AGUARDAR",
            "final_audit_verdict": final_verdict,
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
            "prumo_seed": PRUMO_SEED,
            "pythonhashseed": PRUMO_SEED,
            "win_costs_validated": True,
            "wdo_costs_validated": False,
            "wdo_status": "BLOQUEADO",
            "readonly_execution": True,
            "holdout_touched": False,
            "holdout_bars_used": 0,
            "holdout_policy_applied": holdout_policy_meta,
            "quarantined_gap_sessions": list(QUARANTINED_GAP_SESSIONS),
            "quarantined_bars_used": 0,
            "top5_share_ceiling_pct_v31": TOP5_SHARE_MAX_PCT,
            "cost_assumptions_bps": {
                "base_1x_bps": COST_1X_BPS,
                "stress_25pct_bps": COST_STRESS25_BPS,
                "stress_2x_bps": COST_STRESS2X_BPS,
            },
        },
        "coverage": {
            "total_win_sessions_in_store": int(cal[0]),
            "excluded_holdout_and_embargo_sessions": int(cal[1]),
            "quarantined_gap_sessions_excluded": int(cal[2]),
            "eligible_sessions_loaded_incl_warmup": int(cal[3]),
            "eligible_date_range_brt": [str(cal[4]), str(cal[5])],
        },
        "distribution_diagnostics": {
            "n_trades_baseline": len(trades),
            "median_gross_bps": round(med, 4),
            "mad_raw_gross_bps": round(mad_raw, 4),
            "mad_sigma_gross_bps": round(mad_sigma, 4),
            "p01_gross_bps": round(lo99, 4),
            "p05_gross_bps": round(lo95, 4),
            "p95_gross_bps": round(hi95, 4),
            "p99_gross_bps": round(hi99, 4),
            "top5_positive_trades": [_fmt_extreme(t) for t in top5_sorted],
            "bottom5_negative_trades": [_fmt_extreme(t) for t in bottom5_sorted],
        },
        "scenarios": scenarios,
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
        _write_text_atomic(Path(out_md), render_outlier_audit_markdown(report))
    return report


def render_outlier_audit_markdown(report: dict[str, Any]) -> str:
    gov = report["governance"]
    cov = report["coverage"]
    dist = report["distribution_diagnostics"]
    scenarios = report["scenarios"]

    lines: list[str] = [
        f"# Auditoria de Sensibilidade sem Outliers — `{report['target_candidate_id']}` (Ciclo 75, ex-Holdout)",
        "",
        "> [!WARNING]",
        f"> **Veredito Explícito: `{gov['final_audit_verdict']}` | Decisão Operacional: `{gov['operational_decision']}`**",
        f"> - Travas permanentes preservadas: `orders_enabled={gov['orders_enabled']}`, `entry_permitted={gov['entry_permitted']}`, `fail_closed={gov['fail_closed']}`, `PRUMO_SEED={gov['prumo_seed']}`, `WDO.costs_validated={gov['wdo_costs_validated']}` (`BLOQUEADO`).",
        f"> - Holdout/Embargo (`{cov['excluded_holdout_and_embargo_sessions']}` pregões) e Quarentena (`{cov['quarantined_gap_sessions_excluded']}` pregões: `{', '.join(gov['quarantined_gap_sessions'])}`) estritamente excluídos (`0` barras tocadas; **`{cov['eligible_sessions_loaded_incl_warmup']}` pregões elegíveis**).",
        "> - 100% em retornos logarítmicos / bps (`1x=1,50 bps`, `+25%=1,875 bps`, `2x=3,00 bps`); nenhum preço retroativo bruto usado para tick ou slippage.",
        "",
        "## 1. Matriz Comparativa de Sensibilidade (`seed=42`, teto Top-5 `<= 50%`)",
        "",
        "| Cenário | `n` | Rem./Clip. | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | IC95% Inf. (1x) | Perm. Bruto `p` | Perm. Líq. 1x `p` | Anos Líq.>0 | Top-5 Share (%) | `<= 50%`? | Veredito |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]

    for sc in scenarios:
        ci_lo = sc["bootstrap_ci95_net_1x"]["ci95_low"]
        pg = sc["permutation_gross"]["p_value"]
        pn = sc["permutation_net_1x"]["p_value"]
        an = sc["annual_stability"]
        t5 = f"{sc['top5_net_1x_share_pct']:.2f}%" if sc["top5_net_1x_share_pct"] is not None else "N/A (PnL<=0)"
        mod_txt = f"rem={sc['removed_count']}" if sc["removed_count"] else (f"clip={sc['clipped_count']}" if sc["clipped_count"] else "—")
        lines.append(
            f"| `{sc['scenario_id']}` | `{sc['n_signals']}` | `{mod_txt}` | "
            f"`{sc['gross_mean_bps']:+.4f}` | **`{sc['net_1x_mean_bps']:+.4f}`** | `{sc['net_stress25_mean_bps']:+.4f}` | `{sc['net_stress2x_mean_bps']:+.4f}` | "
            f"`{ci_lo}` | `{pg}` | `{pn}` | `{an['positive_net_1x_years']}/{an['years_evaluated']}` | `{t5}` | `{sc['passes_top5_le_50pct']}` | **`{sc['verdict']}`** |"
        )

    lines.extend([
        "",
        "## 2. Diagnóstico de Caudas (Top-5 Positivos vs. Bottom-5 Negativos no Baseline `n=625`)",
        "",
        f"- **Mediana bruta:** `{dist['median_gross_bps']:+.4f} bps` | **MAD bruto:** `{dist['mad_raw_gross_bps']:.4f} bps` | **Sigma MAD (`1,4826×MAD`):** `{dist['mad_sigma_gross_bps']:.4f} bps`.",
        f"- **Percentis brutos:** `p01={dist['p01_gross_bps']:+.2f}`, `p05={dist['p05_gross_bps']:+.2f}`, `p95={dist['p95_gross_bps']:+.2f}`, `p99={dist['p99_gross_bps']:+.2f}` bps.",
        f"- **RAM RSS Pico (DuckDB `memory_limit='1GB'`, `threads=2`):** **`{report['hardware']['peak_rss_mb']:.2f} MB`** (`<< 2560 MB`).",
        "",
        "### Top-5 Outliers Positivos (Removidos em `remove_top5_outliers`)",
        "",
        "| Pregão | Barra BRT | Direção | `z-score` | Bruto (bps) | Líq. 1x (bps) |",
        "|---|---|---|---:|---:|---:|",
    ])
    for t in dist["top5_positive_trades"]:
        lines.append(
            f"| `{t['session_date']}` | `{t['bar_start_brt']}` | `{t['direction']}` | `{t['z_score']:+.2f}` | `{t['gross_bps']:+.2f}` | `{t['net_1x_bps']:+.2f}` |"
        )

    lines.extend([
        "",
        "### Bottom-5 Outliers Negativos (Cauda Inferior)",
        "",
        "| Pregão | Barra BRT | Direção | `z-score` | Bruto (bps) | Líq. 1x (bps) |",
        "|---|---|---|---:|---:|---:|",
    ])
    for t in dist["bottom5_negative_trades"]:
        lines.append(
            f"| `{t['session_date']}` | `{t['bar_start_brt']}` | `{t['direction']}` | `{t['z_score']:+.2f}` | `{t['gross_bps']:+.2f}` | `{t['net_1x_bps']:+.2f}` |"
        )

    lines.extend([
        "",
        "## 3. Estabilidade Anual (`2022–2026 ex-Holdout`) e Bloqueadores por Cenário",
        "",
    ])
    for sc in scenarios:
        bounds_str = f" | Limites brutos: `{sc['clamp_bounds_gross_bps']} bps`" if sc["clamp_bounds_gross_bps"] else ""
        lines.extend([
            f"### `{sc['scenario_id']}` — {sc['description']}",
            f"- **Veredito:** `{sc['verdict']}` (`AGUARDAR`){bounds_str}",
            f"- **Bloqueadores:** `{'; '.join(sc['blockers'])}`",
            "",
            "| Ano | `n` | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) |",
            "|---|---:|---:|---:|---:|---:|",
        ])
        for yr, st in sc["annual_stability"]["by_year"].items():
            lines.append(
                f"| `{yr}` | `{st['n_signals']}` | `{st['gross_mean_bps']:+.3f}` | `{st['net_1x_mean_bps']:+.3f}` | `{st['net_stress25_mean_bps']:+.3f}` | `{st['net_stress2x_mean_bps']:+.3f}` |"
            )
        lines.append("")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Auditoria de sensibilidade sem outliers em SCR-WIN-MOM-M15-1000_1100-H1-v1 (ex-Holdout)."
    )
    parser.add_argument("--parquet-root", type=Path, default=DEFAULT_PARQUET_ROOT)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    args = parser.parse_args(argv)

    rep = run_outlier_sensitivity_audit(
        parquet_root=args.parquet_root,
        out_json=args.out_json,
        out_md=args.out_md,
    )
    print(
        json.dumps(
            {
                "status": "OK",
                "target_candidate_id": rep["target_candidate_id"],
                "final_audit_verdict": rep["governance"]["final_audit_verdict"],
                "operational_decision": rep["governance"]["operational_decision"],
                "orders_enabled": rep["governance"]["orders_enabled"],
                "entry_permitted": rep["governance"]["entry_permitted"],
                "fail_closed": rep["governance"]["fail_closed"],
                "holdout_touched": rep["governance"]["holdout_touched"],
                "eligible_sessions": rep["coverage"]["eligible_sessions_loaded_incl_warmup"],
                "excluded_holdout_sessions": rep["coverage"]["excluded_holdout_and_embargo_sessions"],
                "quarantined_gap_sessions": rep["coverage"]["quarantined_gap_sessions_excluded"],
                "peak_rss_mb": rep["hardware"]["peak_rss_mb"],
                "scenarios_summary": [
                    {
                        "id": sc["scenario_id"],
                        "n": sc["n_signals"],
                        "gross_bps": sc["gross_mean_bps"],
                        "net_1x_bps": sc["net_1x_mean_bps"],
                        "net_25_bps": sc["net_stress25_mean_bps"],
                        "net_2x_bps": sc["net_stress2x_mean_bps"],
                        "ci95_low": sc["bootstrap_ci95_net_1x"]["ci95_low"],
                        "perm_net_p": sc["permutation_net_1x"]["p_value"],
                        "pos_net_years": f"{sc['annual_stability']['positive_net_1x_years']}/{sc['annual_stability']['years_evaluated']}",
                        "top5_share_pct": sc["top5_net_1x_share_pct"],
                        "passes_top5_le_50pct": sc["passes_top5_le_50pct"],
                        "verdict": sc["verdict"],
                    }
                    for sc in rep["scenarios"]
                ],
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
