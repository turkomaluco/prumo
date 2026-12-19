"""Triagem Somente-Leitura da Hipótese Pré-Registrada HYP-WIN-ORB-VOL-M5-0930-v1 no WIN$ ex-Holdout (Ciclo 76).

Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1:
- 100% SOMENTE LEITURA sobre `data/parquet/m1/WIN$/` via DuckDB (`memory_limit='1GB'`, `threads=2`,
  teto RAM RSS <= 2,5 GB via `hardware_budget`).
- Proteção estrita de Holdout (fail-closed): carrega `governance/policies/holdout_policy.yaml` em
  runtime e exclui os `67` pregões de Holdout/Embargo (`2026-01-07..2026-03-13` e `>= 2026-11-19`)
  diretamente na cláusula `WHERE` do DuckDB (`0` barras de Holdout tocadas).
- Quarentena fail-closed (`block_sessions_with_gaps=true`): exclui explicitamente os `3` pregões
  com lacunas (`2024-09-27`, `2025-06-03`, `2025-08-21`) -> `1.178` pregões elegíveis.
- Regra pré-registrada congelada (zero grid-search, zero preço retroativo bruto para tick/slippage):
    * Faixa de abertura M1 (`09:00–09:30` BRT): `OR_high = max(high)`, `OR_low = min(low)`.
    * Regime de volatilidade realizada causal (`t-1`): `RV_{t-1} > mediana(RV_{t-20..t-1})` calculada
      em retornos log M1 intradia (`09:00–18:25` BRT) sobre os 20 pregões estritamente anteriores.
    * Rompimento direcional em M5 (`09:30–11:00` BRT): cruzamento de fechamento M5 para fora da faixa
      de abertura (`LONG`: `prev_close <= OR_high` e `close > OR_high`; `SHORT`: `prev_close >= OR_low`
      e `close < OR_low`).
    * Confirmação causal de volume intradiário (`t-1`): `vol_m5(t, bucket) > mediana(vol_m5(t-20..t-1, bucket))`
      para a mesma faixa horária M5 nos 20 pregões estritamente anteriores.
    * Horizontes fixos `H1` (5 min) e `H2` (10 min) no mesmo pregão sem sobreposição de posições.
- Critério formal de descarte imediato: se `Top-5 share > 50%`, ou expectativa líquida <= 0 em
  `1x` / `+25%` / `2x`, ou `IC 95% inferior <= 0`, ou permutação líquida sem significância após
  controle de multiplicidade (Bonferroni sobre H1/H2), ou `< 3/5` anos líquidos positivos (`2022–2026`
  ex-Holdout) -> registrar `FAMILIA_ENCERRADA_EM_AGUARDAR` vedando ajustes finos nesta célula.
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
DEFAULT_OUT_JSON = REPO_ROOT / "data" / "hyp_win_orb_vol_m5_0930_v1_ex_holdout_seed42.json"
DEFAULT_OUT_MD = REPO_ROOT / "docs" / "RELATORIO_HYP_WIN_ORB_VOL_M5_0930_V1_EX_HOLDOUT.md"

DUCKDB_MEMORY_LIMIT = "1GB"
DUCKDB_THREADS = 2
PRUMO_SEED = 42

QUARANTINED_GAP_SESSIONS: tuple[str, ...] = ("2024-09-27", "2025-06-03", "2025-08-21")

HYPOTHESIS_ID = "HYP-WIN-ORB-VOL-M5-0930-v1"
TF_MINUTES = 5
OR_START_MOD = 540   # 09:00 BRT
OR_END_MOD = 569     # 09:29 BRT (30 barras M1: 09:00..09:29 -> faixa 09:00-09:30)
ENTRY_START_MOD = 570  # 09:30 BRT (1ª barra M5 pós-OR: 09:30-09:35)
ENTRY_LAST_MOD = 655   # 10:55 BRT (última barra M5 fechando às 11:00)
CAUSAL_LOOKBACK_SESSIONS = 20
EVAL_START_YEAR = 2022
HORIZONS_BARS: tuple[int, ...] = (1, 2)

# Penalidade conservadora WIN em bps (invariante de escala; jamais sobre preço retroativo bruto)
COST_1X_BPS = 1.50
COST_STRESS25_BPS = 1.875
COST_STRESS2X_BPS = 3.00
TOP5_SHARE_MAX_PCT = 50.0
MIN_POSITIVE_YEARS_REQUIRED = 3

PREREGISTERED_SPEC: dict[str, Any] = {
    "hypothesis_id": HYPOTHESIS_ID,
    "instrument": "WIN",
    "data_series": "data/parquet/m1/WIN$ (series_type=adjusted_continuous; retornos log/bps apenas)",
    "family": "B_PRICE_BEHAVIOR_ORB_REGIME",
    "economic_rationale": (
        "Na B3, a janela 09:00-09:30 BRT forma o range inicial de descoberta de preço do WIN antes da "
        "abertura do mercado à vista e do fluxo institucional das 10:00-11:00 BRT. Em regimes de volatilidade "
        "realizada causal elevada (RV_{t-1} acima da mediana móvel de 20 pregões), rompimentos direcionais "
        "em M5 acompanhados por volume intradiário acima da mediana histórica da mesma faixa horária tendem "
        "teoricamente a refletir fluxo informacional/institucional com continuação de curto prazo (H1/H2)."
    ),
    "opening_range_brt": ["09:00", "09:30"],
    "breakout_window_brt": ["09:30", "11:00"],
    "timeframe": "M5",
    "causal_vol_filter": "RV_{t-1} > median(RV_{t-20..t-1}) usando retornos log M1 intradia (09:00-18:25 BRT)",
    "causal_volume_filter": "vol_m5(t, bucket) > median(vol_m5(t-20..t-1, bucket)) mesma faixa horária",
    "breakout_rule": "crossing de fechamento M5: LONG (prev_close <= OR_high e close > OR_high); SHORT (prev_close >= OR_low e close < OR_low)",
    "horizons_bars_m5": list(HORIZONS_BARS),
    "non_overlapping_positions": True,
    "cost_model_bps": {"1x": COST_1X_BPS, "+25%": COST_STRESS25_BPS, "2x": COST_STRESS2X_BPS},
    "immediate_discard_criteria": {
        "max_top5_share_pct": TOP5_SHARE_MAX_PCT,
        "require_net_gt_zero_at": ["1x", "+25%", "2x"],
        "require_ci95_low_gt_zero": True,
        "require_bonferroni_perm_p_le": 0.05,
        "min_positive_net_years_2022_2026": MIN_POSITIVE_YEARS_REQUIRED,
        "discard_status": "FAMILIA_ENCERRADA_EM_AGUARDAR",
    },
    "seed": PRUMO_SEED,
}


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


def _fetch_session_rv_and_or(
    con: duckdb.DuckDBPyConnection,
    win_glob: str,
    allowed_dates_sql: str,
) -> tuple[dict[str, float], dict[str, dict[str, float]]]:
    """Extrai volatilidade realizada diária (em retornos log M1) e faixa de abertura 09:00-09:30 BRT."""
    date_filter = allowed_dates_sql.replace(
        "session_date", "CAST(datetime - INTERVAL 3 HOUR AS DATE)"
    )

    rv_rows = con.execute(
        f"""
        WITH m1 AS (
            SELECT
                datetime,
                CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date,
                EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                  + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR)) AS mod,
                close
            FROM read_parquet('{win_glob}', hive_partitioning=true)
            WHERE {date_filter}
              AND (
                  EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                  + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
              ) BETWEEN 540 AND 1105
        ),
        rets AS (
            SELECT
                session_date,
                CASE
                    WHEN LAG(mod) OVER (PARTITION BY session_date ORDER BY datetime) = mod - 1
                         AND LAG(close) OVER (PARTITION BY session_date ORDER BY datetime) > 0
                         AND close > 0
                    THEN LN(close / LAG(close) OVER (PARTITION BY session_date ORDER BY datetime))
                    ELSE NULL
                END AS r_1m
            FROM m1
        )
        SELECT
            CAST(session_date AS VARCHAR) AS day_iso,
            SQRT(SUM(COALESCE(r_1m * r_1m, 0.0))) AS daily_rv
        FROM rets
        GROUP BY session_date
        ORDER BY session_date
        """
    ).fetchall()
    daily_rv = {str(r[0]): float(r[1]) for r in rv_rows}

    or_rows = con.execute(
        f"""
        SELECT
            CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date,
            COUNT(*) AS or_m1_bars,
            MAX(high) AS or_high,
            MIN(low) AS or_low,
            ARG_MIN(open, datetime) AS or_open,
            ARG_MAX(close, datetime) AS or_close
        FROM read_parquet('{win_glob}', hive_partitioning=true)
        WHERE {date_filter}
          AND (
              EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
              + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
          ) BETWEEN {OR_START_MOD} AND {OR_END_MOD}
        GROUP BY 1
        ORDER BY 1
        """
    ).fetchall()
    opening_ranges: dict[str, dict[str, float]] = {}
    for r in or_rows:
        day_iso = str(r[0])
        m1_cnt = int(r[1])
        or_h = float(r[2])
        or_l = float(r[3])
        or_o = float(r[4])
        or_c = float(r[5])
        if m1_cnt >= 15 and or_h > or_l > 0.0 and or_o > 0.0:
            opening_ranges[day_iso] = {
                "or_m1_bars": m1_cnt,
                "or_high": or_h,
                "or_low": or_l,
                "or_open": or_o,
                "or_close": or_c,
                "or_width_bps": ((or_h - or_l) / or_o) * 10_000.0,
            }
    return daily_rv, opening_ranges


def _fetch_m5_bars_for_orb(
    con: duckdb.DuckDBPyConnection,
    win_glob: str,
    allowed_dates_sql: str,
) -> dict[str, list[tuple[int, int, float, int]]]:
    """Extrai barras M5 (09:30-11:30 BRT) com bucket, minute_of_day, close_m5 e vol_m5."""
    date_filter = allowed_dates_sql.replace(
        "session_date", "CAST(datetime - INTERVAL 3 HOUR AS DATE)"
    )
    rows = con.execute(
        f"""
        SELECT
            CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date,
            CAST(FLOOR((
                EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
                - 540
            ) / {TF_MINUTES}) AS INTEGER) AS m5_bucket,
            ARG_MAX(close, datetime) AS close_m5,
            CAST(SUM(vol) AS BIGINT) AS vol_m5
        FROM read_parquet('{win_glob}', hive_partitioning=true)
        WHERE {date_filter}
          AND (
              EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
              + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
          ) BETWEEN {ENTRY_START_MOD} AND 689
        GROUP BY 1, 2
        ORDER BY 1, 2
        """
    ).fetchall()

    by_session: dict[str, list[tuple[int, int, float, int]]] = defaultdict(list)
    for r in rows:
        b = int(r[1])
        mod = 540 + b * TF_MINUTES
        by_session[str(r[0])].append((b, mod, float(r[2]), int(r[3])))
    return dict(by_session)


def _evaluate_orb_horizon(
    horizon_bars: int,
    sorted_days: list[str],
    daily_rv: dict[str, float],
    opening_ranges: dict[str, dict[str, float]],
    m5_by_session: dict[str, list[tuple[int, int, float, int]]],
    *,
    num_horizons_bonferroni: int,
    eval_start_year: int = EVAL_START_YEAR,
    lookback_sessions: int = CAUSAL_LOOKBACK_SESSIONS,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    """Avalia HYP-WIN-ORB-VOL-M5-0930-v1 para um horizonte fixo (H1 ou H2) estritamente causal."""
    trailing_rv: deque[float] = deque(maxlen=lookback_sessions)
    trailing_vol_by_bucket: dict[int, deque[int]] = defaultdict(
        lambda: deque(maxlen=lookback_sessions)
    )

    trades: list[dict[str, Any]] = []
    sessions_passing_vol_regime = 0
    sessions_evaluated = 0
    breakouts_before_vol_confirm = 0

    for day_iso in sorted_days:
        yr = int(day_iso[:4])
        m5_bars = m5_by_session.get(day_iso, [])
        or_info = opening_ranges.get(day_iso)

        # 1. Filtro causal de volatilidade realizada (t-1): RV_{t-1} > mediana(RV_{t-20..t-1})
        vol_regime_high = False
        if len(trailing_rv) >= lookback_sessions:
            rv_prev = trailing_rv[-1]
            rv_med = statistics.median(trailing_rv)
            vol_regime_high = bool(rv_prev > rv_med)

        if yr >= eval_start_year and len(trailing_rv) >= lookback_sessions and or_info is not None:
            sessions_evaluated += 1
            if vol_regime_high:
                sessions_passing_vol_regime += 1
                or_high = or_info["or_high"]
                or_low = or_info["or_low"]
                prev_close = or_info["or_close"]

                n_m5 = len(m5_bars)
                idx = 0
                while idx + horizon_bars < n_m5:
                    b_t, mod_t, close_t, vol_t = m5_bars[idx]
                    if mod_t > ENTRY_LAST_MOD:
                        break

                    # Rompimento direcional por cruzamento de fechamento M5 para fora da faixa 09:00-09:30
                    direction = 0
                    if prev_close <= or_high and close_t > or_high:
                        direction = 1
                    elif prev_close >= or_low and close_t < or_low:
                        direction = -1

                    if direction == 0:
                        prev_close = close_t
                        idx += 1
                        continue

                    breakouts_before_vol_confirm += 1

                    # Confirmação causal de volume intradiário (mesma faixa M5 nos 20 pregões anteriores)
                    hist_vols = trailing_vol_by_bucket.get(b_t)
                    vol_confirmed = bool(
                        hist_vols is not None
                        and len(hist_vols) >= max(5, lookback_sessions // 2)
                        and vol_t > statistics.median(hist_vols)
                    )
                    if not vol_confirmed:
                        prev_close = close_t
                        idx += 1
                        continue

                    b_end, _mod_end, close_end, _vol_end = m5_bars[idx + horizon_bars]
                    if b_end != b_t + horizon_bars or close_t <= 0.0 or close_end <= 0.0:
                        prev_close = close_t
                        idx += 1
                        continue

                    gross_bps = direction * math.log(close_end / close_t) * 10_000.0
                    hh, mm = divmod(mod_t, 60)
                    trades.append({
                        "session_date": day_iso,
                        "year": str(yr),
                        "bar_start_brt": f"{hh:02d}:{mm:02d}",
                        "direction": "LONG" if direction > 0 else "SHORT",
                        "gross_bps": gross_bps,
                        "net_1x_bps": gross_bps - COST_1X_BPS,
                    })

                    # Sem sobreposição de posição: avança para o fechamento da barra de saída
                    prev_close = close_end
                    idx += horizon_bars

        # 2. Atualiza memórias causais APENAS após o encerramento do pregão corrente
        rv_today = daily_rv.get(day_iso)
        if rv_today is not None and math.isfinite(rv_today) and rv_today > 0.0:
            trailing_rv.append(rv_today)
        for b_t, mod_t, _c, vol_t in m5_bars:
            if ENTRY_START_MOD <= mod_t <= ENTRY_LAST_MOD and vol_t > 0:
                trailing_vol_by_bucket[b_t].append(vol_t)

    # Estatísticas determinísticas (seed=42)
    n = len(trades)
    gross_vals = [float(t["gross_bps"]) for t in trades]
    net_1x = [g - COST_1X_BPS for g in gross_vals]
    net_25 = [g - COST_STRESS25_BPS for g in gross_vals]
    net_2x = [g - COST_STRESS2X_BPS for g in gross_vals]

    if n == 0:
        return {
            "horizon_bars": horizon_bars,
            "horizon_minutes": horizon_bars * TF_MINUTES,
            "n_signals": 0,
            "horizon_decision": "REPROVADA_DESCARTE_IMEDIATO",
            "blockers": ["nenhum sinal gerado"],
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
    top5_sum = sum(sorted(net_1x, reverse=True)[:5])
    top5_share_pct: float | None = None
    passes_top5 = False
    if total_net_1x > 1e-9:
        top5_share_pct = round((top5_sum / total_net_1x) * 100.0, 2)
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
    bonf_g = round(min(1.0, float(perm_g["p_value"]) * num_horizons_bonferroni), 4)
    bonf_n = round(min(1.0, float(perm_n["p_value"]) * num_horizons_bonferroni), 4)

    by_year: dict[str, list[float]] = defaultdict(list)
    for t in trades:
        by_year[t["year"]].append(float(t["gross_bps"]))

    annual: dict[str, dict[str, Any]] = {}
    pos_gross_years = 0
    pos_net_1x_years = 0
    for yr_k in sorted(by_year.keys()):
        gy = by_year[yr_k]
        gm = statistics.fmean(gy)
        n1 = gm - COST_1X_BPS
        n25 = gm - COST_STRESS25_BPS
        n2 = gm - COST_STRESS2X_BPS
        if gm > 0.0:
            pos_gross_years += 1
        if n1 > 0.0:
            pos_net_1x_years += 1
        annual[yr_k] = {
            "n_signals": len(gy),
            "gross_mean_bps": round(gm, 4),
            "net_1x_mean_bps": round(n1, 4),
            "net_stress25_mean_bps": round(n25, 4),
            "net_stress2x_mean_bps": round(n2, 4),
            "gross_hit_rate_pct": round((sum(1 for v in gy if v > 0.0) / len(gy)) * 100.0, 2),
            "net_1x_hit_rate_pct": round((sum(1 for v in gy if (v - COST_1X_BPS) > 0.0) / len(gy)) * 100.0, 2),
        }

    # Critério formal de descarte imediato
    blockers: list[str] = []
    if net_1x_mean <= 0.0:
        blockers.append(f"expectativa liquida 1x <= 0 ({net_1x_mean:+.4f} bps)")
    if net_25_mean <= 0.0:
        blockers.append(f"expectativa sob estresse +25% <= 0 ({net_25_mean:+.4f} bps)")
    if net_2x_mean <= 0.0:
        blockers.append(f"expectativa sob estresse 2x <= 0 ({net_2x_mean:+.4f} bps)")
    if not boot.get("positive_ci95", False):
        blockers.append(f"IC 95% inferior liquido (1x) <= 0 ({boot.get('ci95_low')} bps)")
    if not perm_n.get("passed", False) or bonf_n > 0.05:
        blockers.append(
            f"permutacao liquida sem significancia apos multiplicidade (p={perm_n.get('p_value')}, bonf={bonf_n})"
        )
    if not passes_top5:
        if top5_share_pct is None:
            blockers.append("Top-5 share invalido (PnL liquido total <= 0)")
        else:
            blockers.append(f"Top-5 share ({top5_share_pct:.2f}%) excede teto v3.1 (<= {TOP5_SHARE_MAX_PCT:.0f}%)")
    if pos_net_1x_years < MIN_POSITIVE_YEARS_REQUIRED:
        blockers.append(
            f"anos liquidos positivos insuficientes ({pos_net_1x_years}/{len(annual)} < {MIN_POSITIVE_YEARS_REQUIRED}/5)"
        )

    horizon_decision = (
        "REPROVADA_DESCARTE_IMEDIATO" if blockers else "APROVADA_TRIAGEM_PENDENTE_VALIDACAO_V31"
    )

    return {
        "horizon_bars": horizon_bars,
        "horizon_minutes": horizon_bars * TF_MINUTES,
        "sessions_evaluated": sessions_evaluated,
        "sessions_passing_high_vol_regime": sessions_passing_vol_regime,
        "breakouts_before_volume_confirmation": breakouts_before_vol_confirm,
        "n_signals": n,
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
        "top5_net_1x_sum_bps": round(top5_sum, 2),
        "top5_net_1x_share_pct": top5_share_pct,
        "passes_top5_le_50pct": passes_top5,
        "bootstrap_ci95_net_1x": boot,
        "permutation_gross": perm_g,
        "permutation_net_1x": perm_n,
        "bonferroni_p_gross": bonf_g,
        "bonferroni_p_net_1x": bonf_n,
        "annual_stability": {
            "years_evaluated": len(annual),
            "positive_gross_years": pos_gross_years,
            "positive_net_1x_years": pos_net_1x_years,
            "by_year": annual,
        },
        "horizon_decision": horizon_decision,
        "operational_decision": "AGUARDAR",
        "entry_permitted": False,
        "orders_enabled": False,
        "blockers": blockers,
    }


def run_win_orb_vol_screening(
    parquet_root: Path = DEFAULT_PARQUET_ROOT,
    *,
    out_json: Path | None = DEFAULT_OUT_JSON,
    out_md: Path | None = DEFAULT_OUT_MD,
    eval_start_year: int = EVAL_START_YEAR,
    lookback_sessions: int = CAUSAL_LOOKBACK_SESSIONS,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    """Executa triagem somente leitura da hipótese pré-registrada HYP-WIN-ORB-VOL-M5-0930-v1."""
    assert_runtime_safety_locks()
    hb_start = hardware_budget.enforce_memory_budget(context="screen_win_orb_vol_start")

    parquet_root = Path(parquet_root).resolve()
    win_glob = (parquet_root / "WIN$" / "year=*" / "data.parquet").as_posix()
    if not list((parquet_root / "WIN$").glob("year=*/data.parquet")):
        raise FileNotFoundError(f"Partições Parquet WIN$ ausentes em {parquet_root}")

    holdout_ranges, holdout_policy_meta = _load_excluded_holdout_ranges()
    no_holdout_sql = _build_date_exclusion_sql("session_date", holdout_ranges, ())
    allowed_dates_sql = _build_date_exclusion_sql(
        "session_date", holdout_ranges, QUARANTINED_GAP_SESSIONS
    )

    spec_sha256 = hashlib.sha256(
        json.dumps(PREREGISTERED_SPEC, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()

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

        daily_rv, opening_ranges = _fetch_session_rv_and_or(con, win_glob, allowed_dates_sql)
        m5_by_session = _fetch_m5_bars_for_orb(con, win_glob, allowed_dates_sql)

        all_loaded_days = sorted(set(daily_rv.keys()) | set(opening_ranges.keys()) | set(m5_by_session.keys()))
        for day_key in all_loaded_days:
            assert day_key not in QUARANTINED_GAP_SESSIONS, f"Pregão em quarentena vazou: {day_key}"
            overlaps, _ = holdout_guard.find_holdout_overlaps(day_key, day_key)
            assert not overlaps, f"Data de holdout vazou: {day_key}"
    finally:
        con.close()

    horizons_out: list[dict[str, Any]] = []
    for h in HORIZONS_BARS:
        res = _evaluate_orb_horizon(
            h,
            all_loaded_days,
            daily_rv,
            opening_ranges,
            m5_by_session,
            num_horizons_bonferroni=len(HORIZONS_BARS),
            eval_start_year=eval_start_year,
            lookback_sessions=lookback_sessions,
            n_bootstrap=n_bootstrap,
            n_permutations=n_permutations,
        )
        horizons_out.append(res)
        hardware_budget.enforce_memory_budget(context=f"screen_win_orb_vol_H{h}")

    all_discarded = all(h["horizon_decision"] == "REPROVADA_DESCARTE_IMEDIATO" for h in horizons_out)
    formal_hypothesis_decision = (
        "FAMILIA_ENCERRADA_EM_AGUARDAR"
        if all_discarded
        else "CANDIDATA_A_VALIDACAO_COMPLETA_EM_AGUARDAR"
    )

    hb_end = hardware_budget.enforce_memory_budget(context="screen_win_orb_vol_finish")
    peak_rss_mb = max(float(hb_start["rss_mb"]), float(hb_end["rss_mb"]), float(hardware_budget.get_process_rss_mb()))

    report: dict[str, Any] = {
        "schema_version": "prumo-hyp-win-orb-vol-m5-0930-v1",
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "hypothesis_id": HYPOTHESIS_ID,
        "preregistration_sha256": spec_sha256,
        "preregistered_spec": PREREGISTERED_SPEC,
        "source_parquet_root": str(parquet_root),
        "governance": {
            "manifesto_version": "v3.1",
            "operational_decision": "AGUARDAR",
            "formal_hypothesis_decision": formal_hypothesis_decision,
            "fine_tuning_prohibited_if_closed": all_discarded,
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
        "horizons": horizons_out,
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
        _write_text_atomic(Path(out_md), render_orb_markdown(report))
    return report


def render_orb_markdown(report: dict[str, Any]) -> str:
    gov = report["governance"]
    cov = report["coverage"]
    horizons = report["horizons"]

    lines: list[str] = [
        f"# Relatório de Triagem Pré-Registrada — `{report['hypothesis_id']}` (Ciclo 76, ex-Holdout)",
        "",
        "> [!WARNING]",
        f"> **Decisão Formal da Hipótese: `{gov['formal_hypothesis_decision']}` | Decisão Operacional: `{gov['operational_decision']}`**",
        f"> - Pré-registro `SHA-256`: `{report['preregistration_sha256']}` (zero *grid-search*; vedados ajustes finos em caso de descarte).",
        f"> - Travas permanentes preservadas: `orders_enabled={gov['orders_enabled']}`, `entry_permitted={gov['entry_permitted']}`, `fail_closed={gov['fail_closed']}`, `PRUMO_SEED={gov['prumo_seed']}`, `WDO.costs_validated={gov['wdo_costs_validated']}` (`BLOQUEADO`).",
        f"> - Holdout/Embargo (`{cov['excluded_holdout_and_embargo_sessions']}` pregões) e Quarentena (`{cov['quarantined_gap_sessions_excluded']}` pregões: `{', '.join(gov['quarantined_gap_sessions'])}`) estritamente excluídos (`0` barras tocadas; **`{cov['eligible_sessions_loaded_incl_warmup']}` pregões elegíveis**).",
        "> - 100% em retornos logarítmicos / bps (`1x=1,50 bps`, `+25%=1,875 bps`, `2x=3,00 bps`); nenhum preço retroativo bruto usado para tick ou slippage.",
        "",
        "## 1. Especificação Causal Pré-Registrada e Orçamento Computacional",
        "",
        "| Parâmetro | Especificação |",
        "|---|---|",
        f"| Hipótese | `{report['hypothesis_id']}` |",
        f"| Faixa de Abertura (M1) | `09:00–09:30` BRT (`OR_high`, `OR_low`) |",
        f"| Janela de Rompimento (M5) | `09:30–11:00` BRT (cruzamento de fechamento M5 para fora do OR, posições não sobrepostas) |",
        f"| Filtro Causal de Volatilidade (`t-1`) | `RV_(t-1) > mediana(RV_(t-20..t-1))` em retornos log M1 intradia |",
        f"| Confirmação Causal de Volume (`t-1`) | `vol_m5(t, bucket) > mediana(vol_m5(t-20..t-1, bucket))` mesma faixa horária |",
        f"| Horizontes Fixos | `H1` (`5 min`) e `H2` (`10 min`) no mesmo pregão |",
        f"| DuckDB / RAM RSS Pico | `memory_limit='{report['hardware']['duckdb_memory_limit']}'`, `threads={report['hardware']['duckdb_threads']}`, RSS pico **`{report['hardware']['peak_rss_mb']:.2f} MB`** (`<< 2560 MB`) |",
        "",
        "## 2. Resultado Consolidado (`H1` e `H2`, `seed=42`, Critério de Descarte Imediato)",
        "",
        "| Horizonte | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | IC95% (`[Inf, Sup]`) | Perm. Bruto `p` (Bonf.) | Perm. Líq. 1x `p` (Bonf.) | Anos Líq.>0 | Top-5 Share (%) | Decisão |",
        "|---|---:|---:|---:|---:|---:|---|---|---|---|---:|---|",
    ]

    for h in horizons:
        ci = h["bootstrap_ci95_net_1x"]
        pg = h["permutation_gross"]
        pn = h["permutation_net_1x"]
        an = h["annual_stability"]
        t5 = f"{h['top5_net_1x_share_pct']:.2f}%" if h["top5_net_1x_share_pct"] is not None else "N/A (PnL<=0)"
        lines.append(
            f"| `H{h['horizon_bars']}` (`{h['horizon_minutes']}m`) | `{h['n_signals']}` | "
            f"`{h['gross_mean_bps']:+.4f}` | **`{h['net_1x_mean_bps']:+.4f}`** | `{h['net_stress25_mean_bps']:+.4f}` | `{h['net_stress2x_mean_bps']:+.4f}` | "
            f"`[{ci['ci95_low']}, {ci['ci95_high']}]` | `{pg['p_value']}` (`{h['bonferroni_p_gross']}`) | `{pn['p_value']}` (`{h['bonferroni_p_net_1x']}`) | "
            f"`{an['positive_net_1x_years']}/{an['years_evaluated']}` | `{t5}` | **`{h['horizon_decision']}`** |"
        )

    lines.extend([
        "",
        "## 3. Estabilidade Anual (`2022–2026 ex-Holdout`) e Bloqueadores por Horizonte",
        "",
    ])
    for h in horizons:
        lines.extend([
            f"### Horizonte `H{h['horizon_bars']}` (`{h['horizon_minutes']} min`) — `{h['horizon_decision']}`",
            f"- **Pregões avaliados:** `{h['sessions_evaluated']}` | **Em regime de alta vol causal (`t-1`):** `{h['sessions_passing_high_vol_regime']}` | **Rompimentos antes do filtro de volume:** `{h['breakouts_before_volume_confirmation']}` | **Sinais confirmados:** `{h['n_signals']}`.",
            f"- **Bloqueadores:** `{'; '.join(h['blockers']) if h['blockers'] else 'nenhum na triagem'}`.",
            "",
            "| Ano | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for yr, st in h["annual_stability"]["by_year"].items():
            lines.append(
                f"| `{yr}` | `{st['n_signals']}` | `{st['gross_mean_bps']:+.3f}` | `{st['net_1x_mean_bps']:+.3f}` | `{st['net_stress25_mean_bps']:+.3f}` | `{st['net_stress2x_mean_bps']:+.3f}` | `{st['gross_hit_rate_pct']:.2f}%` | `{st['net_1x_hit_rate_pct']:.2f}%` |"
            )
        lines.append("")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Triagem somente leitura da hipótese HYP-WIN-ORB-VOL-M5-0930-v1 no WIN$ ex-Holdout."
    )
    parser.add_argument("--parquet-root", type=Path, default=DEFAULT_PARQUET_ROOT)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    args = parser.parse_args(argv)

    rep = run_win_orb_vol_screening(
        parquet_root=args.parquet_root,
        out_json=args.out_json,
        out_md=args.out_md,
    )
    print(
        json.dumps(
            {
                "status": "OK",
                "hypothesis_id": rep["hypothesis_id"],
                "preregistration_sha256": rep["preregistration_sha256"],
                "formal_hypothesis_decision": rep["governance"]["formal_hypothesis_decision"],
                "operational_decision": rep["governance"]["operational_decision"],
                "orders_enabled": rep["governance"]["orders_enabled"],
                "entry_permitted": rep["governance"]["entry_permitted"],
                "fail_closed": rep["governance"]["fail_closed"],
                "holdout_touched": rep["governance"]["holdout_touched"],
                "eligible_sessions": rep["coverage"]["eligible_sessions_loaded_incl_warmup"],
                "excluded_holdout_sessions": rep["coverage"]["excluded_holdout_and_embargo_sessions"],
                "quarantined_gap_sessions": rep["coverage"]["quarantined_gap_sessions_excluded"],
                "peak_rss_mb": rep["hardware"]["peak_rss_mb"],
                "horizons_summary": [
                    {
                        "h": h["horizon_bars"],
                        "n": h["n_signals"],
                        "gross_bps": h["gross_mean_bps"],
                        "net_1x_bps": h["net_1x_mean_bps"],
                        "net_25_bps": h["net_stress25_mean_bps"],
                        "net_2x_bps": h["net_stress2x_mean_bps"],
                        "ci95": [
                            h["bootstrap_ci95_net_1x"]["ci95_low"],
                            h["bootstrap_ci95_net_1x"]["ci95_high"],
                        ],
                        "perm_gross_p": h["permutation_gross"]["p_value"],
                        "perm_net_p": h["permutation_net_1x"]["p_value"],
                        "bonf_net_p": h["bonferroni_p_net_1x"],
                        "pos_net_years": f"{h['annual_stability']['positive_net_1x_years']}/{h['annual_stability']['years_evaluated']}",
                        "top5_share_pct": h["top5_net_1x_share_pct"],
                        "decision": h["horizon_decision"],
                    }
                    for h in rep["horizons"]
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
