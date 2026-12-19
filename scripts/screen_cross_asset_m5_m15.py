"""Triagem Cross-Asset Somente-Leitura ex-Holdout em M5 e M15 (`WIN$` × `WDO$`).

Ciclo 73 — Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1:
- 100% SOMENTE LEITURA sobre `data/parquet/m1/WIN$/` e `data/parquet/m1/WDO$/` via DuckDB
  (`memory_limit='1GB'`, `threads=2`, teto RAM RSS <= 2,5 GB via `hardware_budget`).
- Proteção estrita de Holdout (fail-closed): carrega `governance/policies/holdout_policy.yaml` em
  runtime e exclui todas as faixas seladas de Holdout/Embargo (`2026-01-07..2026-03-13` e
  `>= 2026-11-19`) diretamente na cláusula `WHERE` do DuckDB (`0` barras de Holdout acessadas).
- Quarentena fail-closed (`block_sessions_with_gaps=true`): exclui explicitamente os 3 pregões
  com lacunas diagnosticados no Ciclo 72 (`2024-09-27`, `2025-06-03`, `2025-08-21`).
- Avalia APENAS sinais analíticos estritamente causais (`t-1`) baseados em retornos logarítmicos
  intradiários e spread residual padronizado em M5 e M15 nos horários de maior liquidez
  (`09:00–11:00` BRT no `WDO$`; `10:00–11:00` BRT no `WIN$`), sem jamais usar preços retroativos
  brutos (`adjusted_continuous`) para cálculo de tick ou slippage.
- Aplica penalidade conservadora explícita de custos/slippage em bps (`1x`, `+25%`, `2x`), teste
  de permutação por blocos (`seed=42`), estabilidade anual (`2022–2026 ex-Holdout`) e bloqueio
  explícito de `WDO.costs_validated=false` (veredito permanente `AGUARDAR`, `orders_enabled=false`,
  `entry_permitted=false`).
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
DEFAULT_OUT_JSON = REPO_ROOT / "data" / "mt5_m1_cross_asset_screen_m5_m15_seed42.json"
DEFAULT_OUT_MD = REPO_ROOT / "docs" / "RELATORIO_TRIAGEM_CROSS_ASSET_M5_M15_EX_HOLDOUT.md"

DUCKDB_MEMORY_LIMIT = "1GB"
DUCKDB_THREADS = 2
PRUMO_SEED = 42

QUARANTINED_GAP_SESSIONS: tuple[str, ...] = ("2024-09-27", "2025-06-03", "2025-08-21")

# Parâmetros fixos pré-especificados (sem busca em grade / sem p-hacking)
CAUSAL_LOOKBACK_SESSIONS = 20
ZSCORE_ENTRY_THRESHOLD = 1.5
MIN_CAUSAL_OBS = 40
EVAL_START_YEAR = 2022

# Penalidades conservadoras analíticas em bps (invariantes de escala; jamais calculadas sobre preços retroativos)
CONSERVATIVE_COST_BPS: dict[str, dict[str, Any]] = {
    "WIN$": {
        "base_1x_bps": 1.50,
        "stress_25pct_bps": 1.875,
        "stress_2x_bps": 3.00,
        "costs_validated": True,
        "basis_note": (
            "Proxy conservador em bps calibrado pela fricção validada Inter WIN (R$ 2,60 = 13 pts; "
            "~1,00 bps a 130k pts e ~1,30 bps a 100k pts -> adotado piso conservador de 1,50 bps)."
        ),
    },
    "WDO$": {
        "base_1x_bps": 2.50,
        "stress_25pct_bps": 3.125,
        "stress_2x_bps": 5.00,
        "costs_validated": False,
        "basis_note": (
            "Proxy conservador em bps para sensibilidade analítica (R$ 12,30 = 1,23 pts; ~2,46 bps a 5.000 pts -> "
            "adotado 2,50 bps). WDO.costs_validated=false mantém bloqueio fail-closed obrigatório."
        ),
    },
    "SPREAD_WIN_WDO": {
        "base_1x_bps": 4.00,
        "stress_25pct_bps": 5.00,
        "stress_2x_bps": 8.00,
        "costs_validated": False,
        "basis_note": (
            "Soma conservadora das 2 pontas (WIN$ 1,50 bps + WDO$ 2,50 bps = 4,00 bps base; "
            "5,00 bps com +25%; 8,00 bps em estresse 2x). Bloqueado por WDO.costs_validated=false."
        ),
    },
}

SCREENING_CANDIDATES: tuple[dict[str, Any], ...] = (
    {
        "candidate_id": "SCR-WIN-XASSET-M5-1000-1100-v1",
        "timeframe": "M5",
        "tf_minutes": 5,
        "target_asset": "WIN$",
        "reference_asset": "WDO$",
        "execution_mode": "single_leg_target",
        "cost_profile": "WIN$",
        "window_brt": ("10:00", "11:00"),
        "min_minute_of_day": 600,
        "max_minute_of_day": 655,  # último bucket M5 iniciando até 10:55 (fecha 11:00)
        "description": "Divergência/reversão de curto prazo em WIN$ vs WDO$ (M5, 10:00-11:00 BRT, |z| >= 1,5)",
    },
    {
        "candidate_id": "SCR-WIN-XASSET-M15-1000-1100-v1",
        "timeframe": "M15",
        "tf_minutes": 15,
        "target_asset": "WIN$",
        "reference_asset": "WDO$",
        "execution_mode": "single_leg_target",
        "cost_profile": "WIN$",
        "window_brt": ("10:00", "11:00"),
        "min_minute_of_day": 600,
        "max_minute_of_day": 645,  # buckets 10:00, 10:15, 10:30, 10:45
        "description": "Divergência/reversão de curto prazo em WIN$ vs WDO$ (M15, 10:00-11:00 BRT, |z| >= 1,5)",
    },
    {
        "candidate_id": "SCR-WDO-XASSET-M5-0900-1100-v1",
        "timeframe": "M5",
        "tf_minutes": 5,
        "target_asset": "WDO$",
        "reference_asset": "WIN$",
        "execution_mode": "single_leg_target",
        "cost_profile": "WDO$",
        "window_brt": ("09:00", "11:00"),
        "min_minute_of_day": 540,
        "max_minute_of_day": 655,
        "description": "Divergência/reversão de curto prazo em WDO$ vs WIN$ (M5, 09:00-11:00 BRT, |z| >= 1,5; WDO bloqueado)",
    },
    {
        "candidate_id": "SCR-WDO-XASSET-M15-0900-1100-v1",
        "timeframe": "M15",
        "tf_minutes": 15,
        "target_asset": "WDO$",
        "reference_asset": "WIN$",
        "execution_mode": "single_leg_target",
        "cost_profile": "WDO$",
        "window_brt": ("09:00", "11:00"),
        "min_minute_of_day": 540,
        "max_minute_of_day": 645,
        "description": "Divergência/reversão de curto prazo em WDO$ vs WIN$ (M15, 09:00-11:00 BRT, |z| >= 1,5; WDO bloqueado)",
    },
    {
        "candidate_id": "SCR-SPREAD-WINWDO-M5-1000-1100-v1",
        "timeframe": "M5",
        "tf_minutes": 5,
        "target_asset": "WIN$",
        "reference_asset": "WDO$",
        "execution_mode": "beta_hedged_spread",
        "cost_profile": "SPREAD_WIN_WDO",
        "window_brt": ("10:00", "11:00"),
        "min_minute_of_day": 600,
        "max_minute_of_day": 655,
        "description": "Reversão do spread residual beta-neutro WIN$ - beta*WDO$ (M5, 10:00-11:00 BRT, |z| >= 1,5; WDO bloqueado)",
    },
    {
        "candidate_id": "SCR-SPREAD-WINWDO-M15-1000-1100-v1",
        "timeframe": "M15",
        "tf_minutes": 15,
        "target_asset": "WIN$",
        "reference_asset": "WDO$",
        "execution_mode": "beta_hedged_spread",
        "cost_profile": "SPREAD_WIN_WDO",
        "window_brt": ("10:00", "11:00"),
        "min_minute_of_day": 600,
        "max_minute_of_day": 645,
        "description": "Reversão do spread residual beta-neutro WIN$ - beta*WDO$ (M15, 10:00-11:00 BRT, |z| >= 1,5; WDO bloqueado)",
    },
)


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


def _fetch_paired_tf_returns_by_session(
    con: duckdb.DuckDBPyConnection,
    win_glob: str,
    wdo_glob: str,
    tf_minutes: int,
    allowed_dates_sql: str,
) -> dict[str, list[tuple[int, int, float, float]]]:
    """Extrai retornos logarítmicos intradia pareados WIN$/WDO$ por sessão (sem Holdout nem dias em quarentena).

    Retorna `day_iso -> [(tf_bucket, minute_of_day, r_win, r_wdo), ...]` estritamente ordenado.
    """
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
            WHERE {allowed_dates_sql.replace('session_date', 'CAST(datetime - INTERVAL 3 HOUR AS DATE)')}
              AND (
                  EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                  + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
              ) BETWEEN 540 AND 1105
            GROUP BY 1, 2
        ),
        wdo_tf AS (
            SELECT
                CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date,
                CAST(FLOOR((
                    EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                    + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
                    - 540
                ) / {tf_minutes}) AS INTEGER) AS tf_bucket,
                ARG_MAX(close, datetime) AS close_tf
            FROM read_parquet('{wdo_glob}', hive_partitioning=true)
            WHERE {allowed_dates_sql.replace('session_date', 'CAST(datetime - INTERVAL 3 HOUR AS DATE)')}
              AND (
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
            FROM win_tf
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
            FROM wdo_tf
        )
        SELECT
            CAST(w.session_date AS VARCHAR) AS day_iso,
            w.tf_bucket,
            540 + w.tf_bucket * {tf_minutes} AS minute_of_day,
            w.r_win,
            d.r_wdo
        FROM win_ret w
        INNER JOIN wdo_ret d
            ON w.session_date = d.session_date
           AND w.tf_bucket = d.tf_bucket
        WHERE w.r_win IS NOT NULL AND d.r_wdo IS NOT NULL
        ORDER BY w.session_date, w.tf_bucket
        """
    ).fetchall()

    by_session: dict[str, list[tuple[int, int, float, float]]] = defaultdict(list)
    for r in rows:
        by_session[str(r[0])].append((int(r[1]), int(r[2]), float(r[3]), float(r[4])))
    return dict(by_session)


def _compute_causal_beta_and_resid_std(
    trailing_pairs: deque[list[tuple[float, float]]],
) -> tuple[float, float] | None:
    """Estima beta OLS e desvio-padrão residual estritamente causais sobre pregões anteriores (t-1)."""
    pts: list[tuple[float, float]] = [p for day_pts in trailing_pairs for p in day_pts]
    n = len(pts)
    if n < MIN_CAUSAL_OBS:
        return None
    mx = sum(x for x, _ in pts) / n
    my = sum(y for _, y in pts) / n
    cov = sum((x - mx) * (y - my) for x, y in pts)
    var_x = sum((x - mx) ** 2 for x, _ in pts)
    if var_x <= 1e-18:
        return None
    beta = cov / var_x
    # Clamp beta apenas contra explosões numéricas degeneradas
    beta = max(-3.0, min(3.0, beta))
    resids = [y - beta * x for x, y in pts]
    std_e = statistics.pstdev(resids)
    if not math.isfinite(std_e) or std_e <= 1e-9:
        return None
    return beta, std_e


def _summarize_trade_series(
    gross_bps: list[float],
    cost_1x: float,
    cost_25: float,
    cost_2x: float,
    *,
    seed: int = PRUMO_SEED,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    n = len(gross_bps)
    if n == 0:
        return {
            "n_signals": 0,
            "gross_mean_bps": 0.0,
            "net_1x_mean_bps": 0.0,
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
        }

    net_1x = [g - cost_1x for g in gross_bps]
    net_25 = [g - cost_25 for g in gross_bps]
    net_2x = [g - cost_2x for g in gross_bps]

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
        top5_sum = sum(sorted(net_1x, reverse=True)[:5])
        top5_share = round((top5_sum / total_net) * 100.0, 2)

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
        "permutation_gross": validation.evaluate_block_permutation_test(
            gross_bps, block_size=5, n_permutations=n_permutations, seed=seed
        ),
        "permutation_net_1x": validation.evaluate_block_permutation_test(
            net_1x, block_size=5, n_permutations=n_permutations, seed=seed
        ),
    }


def _evaluate_candidate(
    spec: dict[str, Any],
    by_session: dict[str, list[tuple[int, int, float, float]]],
    *,
    eval_start_year: int = EVAL_START_YEAR,
    lookback_sessions: int = CAUSAL_LOOKBACK_SESSIONS,
    z_threshold: float = ZSCORE_ENTRY_THRESHOLD,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    """Executa triagem causal (`t-1`) para um candidato cross-asset sem vazamento temporal."""
    target_is_win = spec["target_asset"] == "WIN$"
    is_spread = spec["execution_mode"] == "beta_hedged_spread"
    min_mod = int(spec["min_minute_of_day"])
    max_mod = int(spec["max_minute_of_day"])

    cost_cfg = CONSERVATIVE_COST_BPS[spec["cost_profile"]]
    c1 = float(cost_cfg["base_1x_bps"])
    c25 = float(cost_cfg["stress_25pct_bps"])
    c2 = float(cost_cfg["stress_2x_bps"])

    # Fila causal de pares (r_ref, r_target) de pregões estritamente anteriores
    trailing: deque[list[tuple[float, float]]] = deque(maxlen=lookback_sessions)
    gross_all: list[float] = []
    by_year_gross: dict[str, list[float]] = defaultdict(list)
    active_sessions: set[str] = set()
    betas_used: list[float] = []

    for day_iso in sorted(by_session.keys()):
        day_bars = by_session[day_iso]
        yr = int(day_iso[:4])

        # Estima parâmetros causais APENAS com pregões estritamente anteriores (zero look-ahead)
        est = _compute_causal_beta_and_resid_std(trailing)
        if est is not None and yr >= eval_start_year:
            beta_prev, std_prev = est
            betas_used.append(beta_prev)
            n_bars = len(day_bars)
            for idx in range(n_bars - 1):
                b_t, mod_t, rw_t, rd_t = day_bars[idx]
                b_next, _mod_n, rw_next, rd_next = day_bars[idx + 1]
                # Exige barra t+1 imediatamente consecutiva no mesmo pregão
                if b_next != b_t + 1:
                    continue
                if not (min_mod <= mod_t <= max_mod):
                    continue

                r_tgt_t, r_ref_t = (rw_t, rd_t) if target_is_win else (rd_t, rw_t)
                r_tgt_n, r_ref_n = (rw_next, rd_next) if target_is_win else (rd_next, rw_next)

                resid_t = r_tgt_t - beta_prev * r_ref_t
                z_t = resid_t / std_prev
                if abs(z_t) < z_threshold:
                    continue

                direction = -1.0 if z_t > 0.0 else 1.0
                if is_spread:
                    # Retorno da carteira residual normalizada pela soma de exposições (1 + |beta|)
                    scale = 1.0 + abs(beta_prev)
                    fwd_ret_dec = direction * ((r_tgt_n - beta_prev * r_ref_n) / scale)
                else:
                    fwd_ret_dec = direction * r_tgt_n

                ret_bps = fwd_ret_dec * 10_000.0
                gross_all.append(ret_bps)
                by_year_gross[str(yr)].append(ret_bps)
                active_sessions.add(day_iso)

        # Só adiciona os pares deste pregão à fila causal APÓS encerrar o pregão
        day_pairs: list[tuple[float, float]] = []
        for _b, mod_t, rw_t, rd_t in day_bars:
            if min_mod <= mod_t <= max_mod:
                r_tgt_t, r_ref_t = (rw_t, rd_t) if target_is_win else (rd_t, rw_t)
                day_pairs.append((r_ref_t, r_tgt_t))
        if day_pairs:
            trailing.append(day_pairs)

    overall_stats = _summarize_trade_series(
        gross_all, c1, c25, c2, seed=PRUMO_SEED, n_bootstrap=n_bootstrap, n_permutations=n_permutations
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

    # Diagnóstico de barreiras fail-closed
    blockers: list[str] = []
    if not cost_cfg["costs_validated"]:
        blockers.append("WDO.costs_validated=false (BLOQUEADO ate auditoria por nota SINACOR real)")
    blockers.append("series_type=adjusted_continuous (requer revisao com serie nao ajustada/contratos individuais para slippage real)")
    if overall_stats["net_1x_mean_bps"] <= 0.0:
        blockers.append(f"expectativa liquida 1x nao positiva ({overall_stats['net_1x_mean_bps']} bps)")
    if overall_stats["net_stress25_mean_bps"] <= 0.0:
        blockers.append(f"expectativa sob estresse +25% nao positiva ({overall_stats['net_stress25_mean_bps']} bps)")
    if not overall_stats["bootstrap_ci95_net_1x"].get("positive_ci95", False):
        blockers.append("IC 95% inferior liquido (1x) <= 0")
    if not overall_stats["permutation_net_1x"].get("passed", False):
        blockers.append(
            f"permutacao por blocos liquida (1x) reprovada (p={overall_stats['permutation_net_1x'].get('p_value')})"
        )

    # Qualquer triagem exploratória permanece SEMPRE em AGUARDAR (ou BLOQUEADO para WDO)
    candidate_gate = "BLOQUEADO" if not cost_cfg["costs_validated"] else "AGUARDAR"

    return {
        "candidate_id": spec["candidate_id"],
        "description": spec["description"],
        "timeframe": spec["timeframe"],
        "target_asset": spec["target_asset"],
        "reference_asset": spec["reference_asset"],
        "execution_mode": spec["execution_mode"],
        "window_brt": list(spec["window_brt"]),
        "causal_params": {
            "lookback_sessions": lookback_sessions,
            "zscore_entry_threshold": z_threshold,
            "mean_causal_beta_used": round(statistics.fmean(betas_used), 4) if betas_used else None,
            "active_sessions": len(active_sessions),
        },
        "cost_penalty_bps": {
            "profile": spec["cost_profile"],
            "costs_validated": bool(cost_cfg["costs_validated"]),
            "base_1x_bps": c1,
            "stress_25pct_bps": c25,
            "stress_2x_bps": c2,
            "basis_note": cost_cfg["basis_note"],
        },
        "overall": overall_stats,
        "annual_stability": {
            "years_evaluated": len(annual_stats),
            "positive_gross_years": pos_gross_years,
            "positive_net_1x_years": pos_net_1x_years,
            "by_year": annual_stats,
        },
        "screening_gate_decision": candidate_gate,
        "operational_decision": "AGUARDAR",
        "entry_permitted": False,
        "orders_enabled": False,
        "blockers": blockers,
    }


def run_cross_asset_screening(
    parquet_root: Path = DEFAULT_PARQUET_ROOT,
    *,
    out_json: Path | None = DEFAULT_OUT_JSON,
    out_md: Path | None = DEFAULT_OUT_MD,
    eval_start_year: int = EVAL_START_YEAR,
    lookback_sessions: int = CAUSAL_LOOKBACK_SESSIONS,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    """Executa triagem cross-asset somente leitura M5/M15 ex-Holdout e ex-quarentena."""
    assert_runtime_safety_locks()
    hb_start = hardware_budget.enforce_memory_budget(context="screen_cross_asset_start")

    parquet_root = Path(parquet_root).resolve()
    win_glob = (parquet_root / "WIN$" / "year=*" / "data.parquet").as_posix()
    wdo_glob = (parquet_root / "WDO$" / "year=*" / "data.parquet").as_posix()
    if not list((parquet_root / "WIN$").glob("year=*/data.parquet")):
        raise FileNotFoundError(f"Partições Parquet WIN$ ausentes em {parquet_root}")
    if not list((parquet_root / "WDO$").glob("year=*/data.parquet")):
        raise FileNotFoundError(f"Partições Parquet WDO$ ausentes em {parquet_root}")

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
        # Contagem de calendário pura (sem ler preços/retornos do holdout)
        cal = con.execute(
            f"""
            WITH w AS (
                SELECT DISTINCT CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date
                FROM read_parquet('{win_glob}', hive_partitioning=true)
            ),
            d AS (
                SELECT DISTINCT CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date
                FROM read_parquet('{wdo_glob}', hive_partitioning=true)
            ),
            common AS (
                SELECT w.session_date FROM w INNER JOIN d ON w.session_date = d.session_date
            )
            SELECT
                COUNT(*) AS total_common,
                COUNT(*) FILTER (WHERE NOT ({no_holdout_sql})) AS excluded_holdout,
                COUNT(*) FILTER (WHERE ({no_holdout_sql}) AND NOT ({allowed_dates_sql})) AS quarantined_gaps,
                COUNT(*) FILTER (WHERE {allowed_dates_sql}) AS eligible_sessions,
                MIN(session_date) FILTER (WHERE {allowed_dates_sql}) AS min_eligible_date,
                MAX(session_date) FILTER (WHERE {allowed_dates_sql}) AS max_eligible_date
            FROM common
            """
        ).fetchone()
        assert cal is not None

        tf_cache: dict[int, dict[str, list[tuple[int, int, float, float]]]] = {}
        for tf_m in (5, 15):
            tf_cache[tf_m] = _fetch_paired_tf_returns_by_session(
                con, win_glob, wdo_glob, tf_m, allowed_dates_sql
            )
            # Garantia explícita: zero datas de quarentena ou holdout na memória Python
            for day_key in tf_cache[tf_m]:
                assert day_key not in QUARANTINED_GAP_SESSIONS, f"Pregão em quarentena vazou: {day_key}"
                overlaps, _ = holdout_guard.find_holdout_overlaps(day_key, day_key)
                assert not overlaps, f"Data de holdout vazou: {day_key}"
            hardware_budget.enforce_memory_budget(context=f"screen_fetch_M{tf_m}")
    finally:
        con.close()

    candidates_out: list[dict[str, Any]] = []
    for spec in SCREENING_CANDIDATES:
        res = _evaluate_candidate(
            spec,
            tf_cache[int(spec["tf_minutes"])],
            eval_start_year=eval_start_year,
            lookback_sessions=lookback_sessions,
            n_bootstrap=n_bootstrap,
            n_permutations=n_permutations,
        )
        candidates_out.append(res)
        hardware_budget.enforce_memory_budget(context=f"screen_eval:{spec['candidate_id']}")

    hb_end = hardware_budget.enforce_memory_budget(context="screen_cross_asset_finish")
    peak_rss_mb = max(float(hb_start["rss_mb"]), float(hb_end["rss_mb"]), float(hardware_budget.get_process_rss_mb()))

    spec_digest = hashlib.sha256(
        json.dumps(SCREENING_CANDIDATES, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()

    report: dict[str, Any] = {
        "schema_version": "prumo-cross-asset-screen-m5-m15-v1",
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
            "rollover_and_cost_notice": (
                "Triagem analítica 100% em retornos logarítmicos/bps (sem uso de preços retroativos brutos "
                "para tick/slippage). Penalidade conservadora de custos/slippage aplicada em bps. "
                "WDO.costs_validated=false bloqueia qualquer promoção acima de AGUARDAR."
            ),
        },
        "coverage": {
            "total_common_sessions_in_store": int(cal[0]),
            "excluded_holdout_and_embargo_sessions": int(cal[1]),
            "quarantined_gap_sessions_excluded": int(cal[2]),
            "eligible_sessions_loaded_incl_warmup": int(cal[3]),
            "eligible_date_range_brt": [str(cal[4]), str(cal[5])],
            "causal_warmup_sessions": lookback_sessions,
            "evaluation_start_year": eval_start_year,
        },
        "conservative_cost_assumptions_bps": CONSERVATIVE_COST_BPS,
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
        _write_text_atomic(Path(out_md), render_screening_markdown(report))
    return report


def render_screening_markdown(report: dict[str, Any]) -> str:
    gov = report["governance"]
    cov = report["coverage"]
    cands = report["candidates"]

    lines: list[str] = [
        "# Relatório de Triagem Cross-Asset Somente-Leitura (`WIN$` × `WDO$`, M5 e M15, 2022–2026 ex-Holdout)",
        "",
        "> [!WARNING]",
        "> **Governança, Travas Permanentes e Bloqueio de `WDO` (MANIFESTO_PRUMO_QUANT.md v3.1):**",
        f"> - Decisão operacional: **`{gov['operational_decision']}`** | `orders_enabled={gov['orders_enabled']}` | `entry_permitted={gov['entry_permitted']}` | `fail_closed={gov['fail_closed']}` | `PRUMO_SEED={gov['prumo_seed']}`.",
        f"> - **`WDO.costs_validated={gov['wdo_costs_validated']}` (`BLOQUEADO`):** bloqueia qualquer promoção acima de `AGUARDAR` para sinais no `WDO$` ou no spread `WIN$/WDO$` até auditoria por nota SINACOR real.",
        f"> - **Holdout & Quarentena:** `{cov['excluded_holdout_and_embargo_sessions']}` pregões de Holdout/Embargo (`2026-01-07..2026-03-13` e `>= 2026-11-19`) e `{cov['quarantined_gap_sessions_excluded']}` pregões com lacuna (`{', '.join(gov['quarantined_gap_sessions'])}`) excluídos antes de qualquer cálculo (`0` barras tocadas).",
        "> - **Escala / Rolagem (`adjusted_continuous`):** todos os sinais, retornos e penalidades de custos estão expressos **exclusivamente em retornos logarítmicos / bps**; nenhum preço retroativo bruto foi usado para tick ou slippage.",
        "",
        "## 1. Cobertura, Metodologia Causal e Orçamento Computacional",
        "",
        "| Parâmetro | Valor |",
        "|---|---|",
        f"| Pregões comuns no acervo (`data/parquet/m1/`) | `{cov['total_common_sessions_in_store']}` |",
        f"| Excluídos por Holdout/Embargo | `{cov['excluded_holdout_and_embargo_sessions']}` |",
        f"| Excluídos por Quarentena Fail-Closed (`block_sessions_with_gaps`) | `{cov['quarantined_gap_sessions_excluded']}` (`{', '.join(gov['quarantined_gap_sessions'])}`) |",
        f"| Pregões elegíveis carregados (incl. warm-up dez/2021) | **`{cov['eligible_sessions_loaded_incl_warmup']}`** (`{cov['eligible_date_range_brt'][0]}` → `{cov['eligible_date_range_brt'][1]}`) |",
        f"| Regra causal (`t-1`) pré-especificada (zero grid-search) | Resíduo `e_t = r_alvo,t - beta_(t-1)*r_ref,t` (janela móvel `{CAUSAL_LOOKBACK_SESSIONS}` pregões anteriores); reversão se `|z_t| >= {ZSCORE_ENTRY_THRESHOLD}` avaliada em `t+1` no mesmo pregão |",
        f"| DuckDB / RAM RSS Pico | `memory_limit='{report['hardware']['duckdb_memory_limit']}'`, `threads={report['hardware']['duckdb_threads']}`, RSS pico **`{report['hardware']['peak_rss_mb']:.2f} MB`** (`<< 2560 MB`) |",
        "",
        "## 2. Resultado Consolidado da Triagem (Bruto vs. Custos Conservadores em bps e Permutação `seed=42`)",
        "",
        "| Candidato | Janela BRT | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | IC95% Inf. (1x) | Perm. Bruto `p` | Perm. Líq. 1x `p` | Anos Líq.>0 | Gate |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    for c in cands:
        ov = c["overall"]
        ci = ov["bootstrap_ci95_net_1x"]
        pg = ov["permutation_gross"]
        pn = ov["permutation_net_1x"]
        an = c["annual_stability"]
        lines.append(
            f"| `{c['candidate_id']}` | `{c['window_brt'][0]}–{c['window_brt'][1]}` | `{ov['n_signals']:,}` | "
            f"`{ov['gross_mean_bps']:+.3f}` | **`{ov['net_1x_mean_bps']:+.3f}`** | `{ov['net_stress25_mean_bps']:+.3f}` | `{ov['net_stress2x_mean_bps']:+.3f}` | "
            f"`{ci['ci95_low']}` | `{pg['p_value']}` | `{pn['p_value']}` | `{an['positive_net_1x_years']}/{an['years_evaluated']}` | **`{c['screening_gate_decision']}`** |"
        )

    lines.extend([
        "",
        "## 3. Estabilidade Temporal Anual (`2022–2026 ex-Holdout`)",
        "",
    ])
    for c in cands:
        lines.extend([
            f"### `{c['candidate_id']}` — {c['description']}",
            f"- **Custos conservadores aplicados (`{c['cost_penalty_bps']['profile']}`, `validated={c['cost_penalty_bps']['costs_validated']}`):** `1x = {c['cost_penalty_bps']['base_1x_bps']} bps`, `+25% = {c['cost_penalty_bps']['stress_25pct_bps']} bps`, `2x = {c['cost_penalty_bps']['stress_2x_bps']} bps`.",
            f"- **Beta causal médio (`t-1`):** `{c['causal_params']['mean_causal_beta_used']}` | **Bloqueadores:** `{'; '.join(c['blockers'])}`.",
            "",
            "| Ano | Sinais | Bruto Médio (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |",
            "|---|---|---|---|---|---|---|---|",
        ])
        for yr, st in c["annual_stability"]["by_year"].items():
            lines.append(
                f"| `{yr}` | `{st['n_signals']}` | `{st['gross_mean_bps']:+.3f}` | `{st['net_1x_mean_bps']:+.3f}` | `{st['net_stress25_mean_bps']:+.3f}` | `{st['net_stress2x_mean_bps']:+.3f}` | `{st['gross_hit_rate_pct']:.2f}%` | `{st['net_1x_hit_rate_pct']:.2f}%` |"
            )
        lines.append("")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Triagem cross-asset somente leitura em M5/M15 (WIN$/WDO$, 2022-2026 ex-Holdout)."
    )
    parser.add_argument("--parquet-root", type=Path, default=DEFAULT_PARQUET_ROOT)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    args = parser.parse_args(argv)

    rep = run_cross_asset_screening(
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
                "wdo_costs_validated": rep["governance"]["wdo_costs_validated"],
                "eligible_sessions": rep["coverage"]["eligible_sessions_loaded_incl_warmup"],
                "excluded_holdout_sessions": rep["coverage"]["excluded_holdout_and_embargo_sessions"],
                "quarantined_gap_sessions": rep["coverage"]["quarantined_gap_sessions_excluded"],
                "candidates_summary": [
                    {
                        "id": c["candidate_id"],
                        "n": c["overall"]["n_signals"],
                        "gross_bps": c["overall"]["gross_mean_bps"],
                        "net_1x_bps": c["overall"]["net_1x_mean_bps"],
                        "net_25_bps": c["overall"]["net_stress25_mean_bps"],
                        "perm_gross_p": c["overall"]["permutation_gross"]["p_value"],
                        "perm_net_p": c["overall"]["permutation_net_1x"]["p_value"],
                        "pos_net_years": f"{c['annual_stability']['positive_net_1x_years']}/{c['annual_stability']['years_evaluated']}",
                        "gate": c["screening_gate_decision"],
                    }
                    for c in rep["candidates"]
                ],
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
