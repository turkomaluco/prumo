"""Triagem Somente-Leitura de Momentum/Continuação no WIN$ ex-Holdout (M5 e M15, Horizontes 1/2/3 Barras).

Ciclo 74 — Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1:
- 100% SOMENTE LEITURA sobre `data/parquet/m1/WIN$/` via DuckDB
  (`memory_limit='1GB'`, `threads=2`, RAM RSS <= 2,5 GB via `hardware_budget`).
- Proteção estrita de Holdout (fail-closed): carrega `governance/policies/holdout_policy.yaml` em
  runtime e exclui todas as faixas seladas de Holdout/Embargo (`2026-01-07..2026-03-13` e
  `>= 2026-11-19`) diretamente na cláusula `WHERE` do DuckDB (`0` barras de Holdout acessadas).
- Quarentena fail-closed (`block_sessions_with_gaps=true`): exclui explicitamente os 3 pregões
  com lacunas diagnosticados no Ciclo 72 (`2024-09-27`, `2025-06-03`, `2025-08-21`).
- Avalia sinais estritamente causais (`t-1`) de continuação/momentum em M5 e M15 na janela
  `10:00–11:00` BRT (e comparação direta com `09:00–10:00` BRT) nos horizontes `1`, `2` e `3` barras
  (sem sobreposição de posições e sem atravessar fechamento/overnight), exclusivamente em retornos
  logarítmicos / bps (jamais preços retroativos brutos de `WIN$` para cálculo de tick ou slippage).
- Aplica penalidades conservadoras explícitas em bps (`1x=1,50`, `+25%=1,875`, `2x=3,00`), teste de
  permutação por blocos (`seed=42`) com correção de multiplicidade (Bonferroni sobre 12 células),
  estabilidade anual (`2022–2026 ex-Holdout`) e mantém travas permanentes (`AGUARDAR`,
  `orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `WDO.costs_validated=false`).
"""
from __future__ import annotations

import argparse
import hashlib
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
DEFAULT_OUT_JSON = REPO_ROOT / "data" / "mt5_m1_win_momentum_screen_ex_holdout_seed42.json"
DEFAULT_OUT_MD = REPO_ROOT / "docs" / "RELATORIO_TRIAGEM_WIN_MOMENTUM_M5_M15_EX_HOLDOUT.md"

DUCKDB_MEMORY_LIMIT = "1GB"
DUCKDB_THREADS = 2
PRUMO_SEED = 42

QUARANTINED_GAP_SESSIONS: tuple[str, ...] = ("2024-09-27", "2025-06-03", "2025-08-21")

# Parâmetros fixos pré-especificados (sem busca em grade)
CAUSAL_LOOKBACK_SESSIONS = 20
ZSCORE_IMPULSE_THRESHOLD = 1.5
MIN_CAUSAL_OBS = 40
EVAL_START_YEAR = 2022

# Penalidade conservadora analítica em bps para WIN (invariante de escala; jamais sobre preço retroativo)
WIN_CONSERVATIVE_COST_BPS: dict[str, Any] = {
    "base_1x_bps": 1.50,
    "stress_25pct_bps": 1.875,
    "stress_2x_bps": 3.00,
    "costs_validated": True,
    "basis_note": (
        "Proxy conservador em bps calibrado pela fricção validada Inter WIN (R$ 2,60 = 13 pts; "
        "~1,00 bps a 130k pts e ~1,30 bps a 100k pts -> adotado piso conservador de 1,50 bps). "
        "Nenhum preço retroativo bruto de WIN$ (adjusted_continuous) foi usado para tick ou slippage."
    ),
}

TIMEFRAME_WINDOWS: tuple[dict[str, Any], ...] = (
    {
        "timeframe": "M5",
        "tf_minutes": 5,
        "window_id": "1000_1100",
        "window_brt": ("10:00", "11:00"),
        "min_minute_of_day": 600,
        "max_minute_of_day": 655,
        "role": "primary_peak_liquidity_win",
    },
    {
        "timeframe": "M5",
        "tf_minutes": 5,
        "window_id": "0900_1000",
        "window_brt": ("09:00", "10:00"),
        "min_minute_of_day": 540,
        "max_minute_of_day": 595,
        "role": "comparison_opening_hour",
    },
    {
        "timeframe": "M15",
        "tf_minutes": 15,
        "window_id": "1000_1100",
        "window_brt": ("10:00", "11:00"),
        "min_minute_of_day": 600,
        "max_minute_of_day": 645,
        "role": "primary_peak_liquidity_win",
    },
    {
        "timeframe": "M15",
        "tf_minutes": 15,
        "window_id": "0900_1000",
        "window_brt": ("09:00", "10:00"),
        "min_minute_of_day": 540,
        "max_minute_of_day": 585,
        "role": "comparison_opening_hour",
    },
)
HORIZONS_BARS: tuple[int, ...] = (1, 2, 3)


def _build_candidate_specs() -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for tw in TIMEFRAME_WINDOWS:
        for h in HORIZONS_BARS:
            specs.append({
                "candidate_id": f"SCR-WIN-MOM-{tw['timeframe']}-{tw['window_id']}-H{h}-v1",
                "timeframe": tw["timeframe"],
                "tf_minutes": tw["tf_minutes"],
                "window_id": tw["window_id"],
                "window_brt": tw["window_brt"],
                "min_minute_of_day": tw["min_minute_of_day"],
                "max_minute_of_day": tw["max_minute_of_day"],
                "role": tw["role"],
                "horizon_bars": h,
                "horizon_minutes": int(tw["tf_minutes"]) * h,
                "description": (
                    f"Continuação/momentum causal WIN$ ({tw['timeframe']}, {tw['window_brt'][0]}-{tw['window_brt'][1]} BRT, "
                    f"|z| >= {ZSCORE_IMPULSE_THRESHOLD}, horizonte {h} barra(s) = {int(tw['tf_minutes']) * h} min)"
                ),
            })
    return specs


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


def _fetch_win_tf_bars_by_session(
    con: duckdb.DuckDBPyConnection,
    win_glob: str,
    tf_minutes: int,
    allowed_dates_sql: str,
) -> dict[str, list[tuple[int, int, float, float]]]:
    """Extrai barras agregadas M5/M15 do WIN$ com close e retorno log intradia (sem Holdout nem quarentena).

    Retorna `day_iso -> [(tf_bucket, minute_of_day, close_tf, log_ret_1bar), ...]`.
    Apenas fechamentos são usados para calcular razões `ln(close_{t+h} / close_t)` (invariante de escala).
    """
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
                ) / {tf_minutes}) AS INTEGER) AS tf_bucket,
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
                540 + tf_bucket * {tf_minutes} AS minute_of_day,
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


def _summarize_trade_series(
    gross_bps: list[float],
    *,
    num_cells_bonferroni: int,
    seed: int = PRUMO_SEED,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    c1 = float(WIN_CONSERVATIVE_COST_BPS["base_1x_bps"])
    c25 = float(WIN_CONSERVATIVE_COST_BPS["stress_25pct_bps"])
    c2 = float(WIN_CONSERVATIVE_COST_BPS["stress_2x_bps"])

    n = len(gross_bps)
    if n == 0:
        return {
            "n_signals": 0,
            "gross_mean_bps": 0.0,
            "gross_total_bps": 0.0,
            "net_1x_mean_bps": 0.0,
            "net_1x_total_bps": 0.0,
            "net_stress25_mean_bps": 0.0,
            "net_stress2x_mean_bps": 0.0,
            "gross_hit_rate_pct": 0.0,
            "net_1x_hit_rate_pct": 0.0,
            "net_1x_profit_factor": 0.0,
            "net_1x_sharpe_per_trade": 0.0,
            "top5_net_1x_share_pct": None,
            "bootstrap_ci95_net_1x": validation.block_bootstrap_expectancy_ci95([], seed=seed),
            "permutation_gross": validation.evaluate_block_permutation_test([], seed=seed),
            "permutation_net_1x": validation.evaluate_block_permutation_test([], seed=seed),
            "bonferroni_p_gross": 1.0,
            "bonferroni_p_net_1x": 1.0,
        }

    net_1x = [g - c1 for g in gross_bps]
    net_25 = [g - c25 for g in gross_bps]
    net_2x = [g - c2 for g in gross_bps]

    gross_mean = statistics.fmean(gross_bps)
    net_1x_mean = statistics.fmean(net_1x)
    net_25_mean = statistics.fmean(net_25)
    net_2x_mean = statistics.fmean(net_2x)
    net_1x_std = statistics.stdev(net_1x) if n > 1 else 0.0
    sharpe_pt = (net_1x_mean / net_1x_std) if net_1x_std > 1e-12 else 0.0

    pos_sum = sum(v for v in net_1x if v > 0.0)
    neg_sum = abs(sum(v for v in net_1x if v < 0.0))
    pf = (pos_sum / neg_sum) if neg_sum > 1e-12 else (99.0 if pos_sum > 0 else 0.0)

    total_net = sum(net_1x)
    top5_share: float | None = None
    if total_net > 1e-9:
        top5_share = round((sum(sorted(net_1x, reverse=True)[:5]) / total_net) * 100.0, 2)

    perm_g = validation.evaluate_block_permutation_test(
        gross_bps, block_size=5, n_permutations=n_permutations, seed=seed
    )
    perm_n = validation.evaluate_block_permutation_test(
        net_1x, block_size=5, n_permutations=n_permutations, seed=seed
    )
    bonf_g = round(min(1.0, float(perm_g["p_value"]) * num_cells_bonferroni), 4)
    bonf_n = round(min(1.0, float(perm_n["p_value"]) * num_cells_bonferroni), 4)

    return {
        "n_signals": n,
        "gross_mean_bps": round(gross_mean, 4),
        "gross_total_bps": round(sum(gross_bps), 2),
        "net_1x_mean_bps": round(net_1x_mean, 4),
        "net_1x_total_bps": round(total_net, 2),
        "net_stress25_mean_bps": round(net_25_mean, 4),
        "net_stress2x_mean_bps": round(net_2x_mean, 4),
        "gross_hit_rate_pct": round((sum(1 for g in gross_bps if g > 0.0) / n) * 100.0, 2),
        "net_1x_hit_rate_pct": round((sum(1 for v in net_1x if v > 0.0) / n) * 100.0, 2),
        "net_1x_profit_factor": round(pf, 4),
        "net_1x_sharpe_per_trade": round(sharpe_pt, 5),
        "top5_net_1x_share_pct": top5_share,
        "bootstrap_ci95_net_1x": validation.block_bootstrap_expectancy_ci95(
            net_1x, block_size=5, n_iterations=n_bootstrap, seed=seed
        ),
        "permutation_gross": perm_g,
        "permutation_net_1x": perm_n,
        "bonferroni_p_gross": bonf_g,
        "bonferroni_p_net_1x": bonf_n,
    }


def _evaluate_momentum_candidate(
    spec: dict[str, Any],
    by_session: dict[str, list[tuple[int, int, float, float | None]]],
    *,
    num_cells_bonferroni: int,
    eval_start_year: int = EVAL_START_YEAR,
    lookback_sessions: int = CAUSAL_LOOKBACK_SESSIONS,
    z_threshold: float = ZSCORE_IMPULSE_THRESHOLD,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    """Avalia continuação/momentum causal (`t-1`) sem sobreposição de posições e sem vazamento."""
    min_mod = int(spec["min_minute_of_day"])
    max_mod = int(spec["max_minute_of_day"])
    horizon = int(spec["horizon_bars"])
    c1 = float(WIN_CONSERVATIVE_COST_BPS["base_1x_bps"])
    c25 = float(WIN_CONSERVATIVE_COST_BPS["stress_25pct_bps"])
    c2 = float(WIN_CONSERVATIVE_COST_BPS["stress_2x_bps"])

    trailing_rets: deque[list[float]] = deque(maxlen=lookback_sessions)
    gross_all: list[float] = []
    by_year_gross: dict[str, list[float]] = defaultdict(list)
    active_sessions: set[str] = set()
    sigmas_used: list[float] = []

    for day_iso in sorted(by_session.keys()):
        day_bars = by_session[day_iso]
        yr = int(day_iso[:4])

        # Estima desvio-padrão causal APENAS sobre pregões estritamente anteriores
        hist_vals = [r for d_rets in trailing_rets for r in d_rets]
        sigma_prev: float | None = None
        if len(hist_vals) >= MIN_CAUSAL_OBS:
            sd = statistics.pstdev(hist_vals)
            if math.isfinite(sd) and sd > 1e-9:
                sigma_prev = sd

        if sigma_prev is not None and yr >= eval_start_year:
            sigmas_used.append(sigma_prev * 10_000.0)
            n_bars = len(day_bars)
            idx = 0
            while idx + horizon < n_bars:
                b_t, mod_t, close_t, r_t = day_bars[idx]
                if r_t is None or not (min_mod <= mod_t <= max_mod):
                    idx += 1
                    continue

                z_t = r_t / sigma_prev
                if abs(z_t) < z_threshold:
                    idx += 1
                    continue

                b_end, _mod_end, close_end, _r_end = day_bars[idx + horizon]
                # Exige barras consecutivas até t+h (zero lacunas internas no horizonte)
                if b_end != b_t + horizon or close_t <= 0.0 or close_end <= 0.0:
                    idx += 1
                    continue

                direction = 1.0 if z_t > 0.0 else -1.0
                fwd_bps = direction * math.log(close_end / close_t) * 10_000.0
                gross_all.append(fwd_bps)
                by_year_gross[str(yr)].append(fwd_bps)
                active_sessions.add(day_iso)

                # Sem sobreposição de posição: avança para o fechamento da barra de saída t+h
                idx += horizon

        # Só atualiza fila causal APÓS encerrar o pregão
        day_win_rets = [
            r_t
            for (_b, mod_t, _c, r_t) in day_bars
            if r_t is not None and (min_mod <= mod_t <= max_mod)
        ]
        if day_win_rets:
            trailing_rets.append(day_win_rets)

    overall_stats = _summarize_trade_series(
        gross_all,
        num_cells_bonferroni=num_cells_bonferroni,
        seed=PRUMO_SEED,
        n_bootstrap=n_bootstrap,
        n_permutations=n_permutations,
    )

    annual_stats: dict[str, dict[str, Any]] = {}
    pos_gross_years = 0
    pos_net_1x_years = 0
    for yr_key in sorted(by_year_gross.keys()):
        g_yr = by_year_gross[yr_key]
        n_yr = len(g_yr)
        gm = statistics.fmean(g_yr) if n_yr else 0.0
        n1 = gm - c1
        n25 = gm - c25
        n2 = gm - c2
        if gm > 0.0:
            pos_gross_years += 1
        if n1 > 0.0:
            pos_net_1x_years += 1
        annual_stats[yr_key] = {
            "n_signals": n_yr,
            "gross_mean_bps": round(gm, 4),
            "net_1x_mean_bps": round(n1, 4),
            "net_stress25_mean_bps": round(n25, 4),
            "net_stress2x_mean_bps": round(n2, 4),
            "gross_hit_rate_pct": round((sum(1 for v in g_yr if v > 0.0) / max(1, n_yr)) * 100.0, 2),
            "net_1x_hit_rate_pct": round((sum(1 for v in g_yr if (v - c1) > 0.0) / max(1, n_yr)) * 100.0, 2),
        }

    blockers: list[str] = [
        "triagem_exploratoria_somente_leitura (exige pre-registro formal + CPCV/PBO/DSR/MinTRL + serie nao ajustada)"
    ]
    if overall_stats["net_1x_mean_bps"] <= 0.0:
        blockers.append(f"expectativa liquida 1x nao positiva ({overall_stats['net_1x_mean_bps']} bps)")
    if overall_stats["net_stress25_mean_bps"] <= 0.0:
        blockers.append(f"expectativa sob estresse +25% nao positiva ({overall_stats['net_stress25_mean_bps']} bps)")
    if not overall_stats["bootstrap_ci95_net_1x"].get("positive_ci95", False):
        blockers.append("IC 95% inferior liquido (1x) <= 0")
    if not overall_stats["permutation_net_1x"].get("passed", False):
        blockers.append(
            f"permutacao por blocos liquida (1x) reprovada (p={overall_stats['permutation_net_1x'].get('p_value')}, bonf={overall_stats['bonferroni_p_net_1x']})"
        )
    elif overall_stats["bonferroni_p_net_1x"] > 0.05:
        blockers.append(
            f"p-valor ajustado por Bonferroni > 0.05 (bonf_p={overall_stats['bonferroni_p_net_1x']})"
        )

    return {
        **spec,
        "window_brt": list(spec["window_brt"]),
        "causal_params": {
            "lookback_sessions": lookback_sessions,
            "zscore_impulse_threshold": z_threshold,
            "non_overlapping_positions": True,
            "mean_causal_bar_sigma_bps": round(statistics.fmean(sigmas_used), 3) if sigmas_used else None,
            "active_sessions": len(active_sessions),
        },
        "cost_penalty_bps": dict(WIN_CONSERVATIVE_COST_BPS),
        "overall": overall_stats,
        "annual_stability": {
            "years_evaluated": len(annual_stats),
            "positive_gross_years": pos_gross_years,
            "positive_net_1x_years": pos_net_1x_years,
            "by_year": annual_stats,
        },
        "screening_gate_decision": "AGUARDAR",
        "operational_decision": "AGUARDAR",
        "entry_permitted": False,
        "orders_enabled": False,
        "blockers": blockers,
    }


def run_win_momentum_screening(
    parquet_root: Path = DEFAULT_PARQUET_ROOT,
    *,
    out_json: Path | None = DEFAULT_OUT_JSON,
    out_md: Path | None = DEFAULT_OUT_MD,
    eval_start_year: int = EVAL_START_YEAR,
    lookback_sessions: int = CAUSAL_LOOKBACK_SESSIONS,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    """Executa triagem somente leitura de momentum/continuação no WIN$ ex-Holdout e ex-quarentena."""
    assert_runtime_safety_locks()
    hb_start = hardware_budget.enforce_memory_budget(context="screen_win_momentum_start")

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

        tf_cache: dict[int, dict[str, list[tuple[int, int, float, float | None]]]] = {}
        for tf_m in (5, 15):
            tf_cache[tf_m] = _fetch_win_tf_bars_by_session(
                con, win_glob, tf_m, allowed_dates_sql
            )
            for day_key in tf_cache[tf_m]:
                assert day_key not in QUARANTINED_GAP_SESSIONS, f"Pregão em quarentena vazou: {day_key}"
                overlaps, _ = holdout_guard.find_holdout_overlaps(day_key, day_key)
                assert not overlaps, f"Data de holdout vazou: {day_key}"
            hardware_budget.enforce_memory_budget(context=f"screen_win_mom_fetch_M{tf_m}")
    finally:
        con.close()

    specs = _build_candidate_specs()
    num_cells = len(specs)
    candidates_out: list[dict[str, Any]] = []
    for spec in specs:
        res = _evaluate_momentum_candidate(
            spec,
            tf_cache[int(spec["tf_minutes"])],
            num_cells_bonferroni=num_cells,
            eval_start_year=eval_start_year,
            lookback_sessions=lookback_sessions,
            n_bootstrap=n_bootstrap,
            n_permutations=n_permutations,
        )
        candidates_out.append(res)
        hardware_budget.enforce_memory_budget(context=f"screen_win_mom_eval:{spec['candidate_id']}")

    hb_end = hardware_budget.enforce_memory_budget(context="screen_win_momentum_finish")
    peak_rss_mb = max(float(hb_start["rss_mb"]), float(hb_end["rss_mb"]), float(hardware_budget.get_process_rss_mb()))

    spec_digest = hashlib.sha256(
        json.dumps(specs, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()

    report: dict[str, Any] = {
        "schema_version": "prumo-win-momentum-screen-ex-holdout-v1",
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "spec_sha256": spec_digest,
        "source_parquet_root": str(parquet_root),
        "governance": {
            "manifesto_version": "v3.1",
            "operational_decision": "AGUARDAR",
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
            "multiplicity_cells_tested": num_cells,
            "rollover_and_cost_notice": (
                "Triagem analítica 100% em retornos logarítmicos/bps (sem uso de preços retroativos "
                "brutos de WIN$ para tick/slippage). Mesmo se algum candidato apresentar sinal bruto "
                "ou líquido positivo nesta triagem, a decisão permanece AGUARDAR até pré-registro "
                "formal, reconciliação com série não ajustada/contratos individuais e validação v3.1 "
                "(DSR >= 0,95 com Trial Ledger completo, PBO <= 0,10, CPCV >= 0,60, OOS >= 1,2x MinTRL)."
            ),
        },
        "coverage": {
            "total_win_sessions_in_store": int(cal[0]),
            "excluded_holdout_and_embargo_sessions": int(cal[1]),
            "quarantined_gap_sessions_excluded": int(cal[2]),
            "eligible_sessions_loaded_incl_warmup": int(cal[3]),
            "eligible_date_range_brt": [str(cal[4]), str(cal[5])],
            "causal_warmup_sessions": lookback_sessions,
            "evaluation_start_year": eval_start_year,
        },
        "conservative_cost_assumptions_bps": WIN_CONSERVATIVE_COST_BPS,
        "candidates": candidates_out,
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
        _write_text_atomic(Path(out_md), render_win_momentum_markdown(report))
    return report


def render_win_momentum_markdown(report: dict[str, Any]) -> str:
    gov = report["governance"]
    cov = report["coverage"]
    cands = report["candidates"]

    lines: list[str] = [
        "# Relatório de Triagem Somente-Leitura — Momentum/Continuação no `WIN$` (`M5` e `M15`, Horizontes 1/2/3 Barras, 2022–2026 ex-Holdout)",
        "",
        "> [!IMPORTANT]",
        "> **Governança, Proteção de Holdout e Escala (`MANIFESTO_PRUMO_QUANT.md` v3.1):**",
        f"> - Decisão operacional: **`{gov['operational_decision']}`** | `orders_enabled={gov['orders_enabled']}` | `entry_permitted={gov['entry_permitted']}` | `fail_closed={gov['fail_closed']}` | `PRUMO_SEED={gov['prumo_seed']}` | `WDO.costs_validated={gov['wdo_costs_validated']}` (`BLOQUEADO`).",
        f"> - **Holdout & Quarentena:** `{cov['excluded_holdout_and_embargo_sessions']}` pregões de Holdout/Embargo (`2026-01-07..2026-03-13` e `>= 2026-11-19`) e `{cov['quarantined_gap_sessions_excluded']}` pregões com lacuna (`{', '.join(gov['quarantined_gap_sessions'])}`) excluídos antes de qualquer cálculo (`0` barras tocadas).",
        "> - **Escala (`adjusted_continuous`):** 100% em retornos logarítmicos / bps (zero preço retroativo bruto para tick/slippage); penalidade conservadora `1x=1,50 bps`, `+25%=1,875 bps`, `2x=3,00 bps` e correção de multiplicidade (Bonferroni sobre `12` células).",
        "",
        "## 1. Cobertura e Orçamento Computacional",
        "",
        "| Parâmetro | Valor |",
        "|---|---|",
        f"| Pregões `WIN$` no acervo (`data/parquet/m1/WIN$/`) | `{cov['total_win_sessions_in_store']}` |",
        f"| Excluídos por Holdout/Embargo | `{cov['excluded_holdout_and_embargo_sessions']}` |",
        f"| Excluídos por Quarentena Fail-Closed (`block_sessions_with_gaps`) | `{cov['quarantined_gap_sessions_excluded']}` (`{', '.join(gov['quarantined_gap_sessions'])}`) |",
        f"| Pregões elegíveis (incl. warm-up dez/2021) | **`{cov['eligible_sessions_loaded_incl_warmup']}`** (`{cov['eligible_date_range_brt'][0]}` → `{cov['eligible_date_range_brt'][1]}`) |",
        f"| Regra causal (`t-1`) sem sobreposição de posições | Impulso `|r_t / sigma_(t-1)| >= {ZSCORE_IMPULSE_THRESHOLD}` (`sigma` em `{CAUSAL_LOOKBACK_SESSIONS}` pregões anteriores), seguindo `sign(r_t)` por `h ∈ {{1, 2, 3}}` barras consecutivas no mesmo pregão |",
        f"| DuckDB / RAM RSS Pico | `memory_limit='{report['hardware']['duckdb_memory_limit']}'`, `threads={report['hardware']['duckdb_threads']}`, RSS pico **`{report['hardware']['peak_rss_mb']:.2f} MB`** (`<< 2560 MB`) |",
        "",
        "## 2. Matriz Consolidada (`10:00–11:00` BRT vs. `09:00–10:00` BRT | `M5` e `M15` | `H1/H2/H3`)",
        "",
        "| Candidato | Janela BRT | `h` (min) | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | IC95% Inf. (1x) | Perm. Bruto `p` (Bonf.) | Perm. Líq. 1x `p` (Bonf.) | Anos Líq.>0 | Gate |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|---|---:|---|",
    ]

    for c in cands:
        ov = c["overall"]
        ci = ov["bootstrap_ci95_net_1x"]
        pg = ov["permutation_gross"]
        pn = ov["permutation_net_1x"]
        an = c["annual_stability"]
        lines.append(
            f"| `{c['candidate_id']}` | `{c['window_brt'][0]}–{c['window_brt'][1]}` | `{c['horizon_bars']}` (`{c['horizon_minutes']}m`) | `{ov['n_signals']:,}` | "
            f"`{ov['gross_mean_bps']:+.3f}` | **`{ov['net_1x_mean_bps']:+.3f}`** | `{ov['net_stress25_mean_bps']:+.3f}` | `{ov['net_stress2x_mean_bps']:+.3f}` | "
            f"`{ci['ci95_low']}` | `{pg['p_value']}` (`{ov['bonferroni_p_gross']}`) | `{pn['p_value']}` (`{ov['bonferroni_p_net_1x']}`) | `{an['positive_net_1x_years']}/{an['years_evaluated']}` | **`{c['screening_gate_decision']}`** |"
        )

    lines.extend([
        "",
        "## 3. Estabilidade Temporal Anual (`2022–2026 ex-Holdout`) por Candidato",
        "",
    ])
    for c in cands:
        lines.extend([
            f"### `{c['candidate_id']}` — {c['description']}",
            f"- **Sigma causal médio (`t-1`):** `{c['causal_params']['mean_causal_bar_sigma_bps']} bps` | **Top-5 share (líq. 1x):** `{c['overall']['top5_net_1x_share_pct']}` | **PF líq. 1x:** `{c['overall']['net_1x_profit_factor']}`.",
            "",
            "| Ano | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for yr, st in c["annual_stability"]["by_year"].items():
            lines.append(
                f"| `{yr}` | `{st['n_signals']}` | `{st['gross_mean_bps']:+.3f}` | `{st['net_1x_mean_bps']:+.3f}` | `{st['net_stress25_mean_bps']:+.3f}` | `{st['net_stress2x_mean_bps']:+.3f}` | `{st['gross_hit_rate_pct']:.2f}%` | `{st['net_1x_hit_rate_pct']:.2f}%` |"
            )
        lines.append("")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Triagem somente leitura de momentum/continuação no WIN$ ex-Holdout (M5/M15, H1/H2/H3)."
    )
    parser.add_argument("--parquet-root", type=Path, default=DEFAULT_PARQUET_ROOT)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    args = parser.parse_args(argv)

    rep = run_win_momentum_screening(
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
                "eligible_sessions": rep["coverage"]["eligible_sessions_loaded_incl_warmup"],
                "excluded_holdout_sessions": rep["coverage"]["excluded_holdout_and_embargo_sessions"],
                "quarantined_gap_sessions": rep["coverage"]["quarantined_gap_sessions_excluded"],
                "peak_rss_mb": rep["hardware"]["peak_rss_mb"],
                "candidates_summary": [
                    {
                        "id": c["candidate_id"],
                        "n": c["overall"]["n_signals"],
                        "gross_bps": c["overall"]["gross_mean_bps"],
                        "net_1x_bps": c["overall"]["net_1x_mean_bps"],
                        "net_25_bps": c["overall"]["net_stress25_mean_bps"],
                        "ci95_low": c["overall"]["bootstrap_ci95_net_1x"]["ci95_low"],
                        "perm_gross_p": c["overall"]["permutation_gross"]["p_value"],
                        "perm_net_p": c["overall"]["permutation_net_1x"]["p_value"],
                        "bonf_net_p": c["overall"]["bonferroni_p_net_1x"],
                        "pos_net_years": f"{c['annual_stability']['positive_net_1x_years']}/{c['annual_stability']['years_evaluated']}",
                        "gate": c["screening_gate_decision"],
                    }
                    for c in rep["candidates"]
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
