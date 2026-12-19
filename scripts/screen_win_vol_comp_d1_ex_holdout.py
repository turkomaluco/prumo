"""Triagem Somente-Leitura da Hipótese Pré-Registrada HYP-WIN-VOL-COMP-D1-v1 no WIN$ Diário ex-Holdout (Ciclo 78).

Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1:
- 100% SOMENTE LEITURA sobre `data/parquet/m1/WIN$/` via DuckDB (`memory_limit='1GB'`, `threads=2`,
  teto RAM RSS <= 2,5 GB via `hardware_budget`).
- Proteção estrita de Holdout (fail-closed): carrega `governance/policies/holdout_policy.yaml` em
  runtime e exclui os `67` pregões de Holdout/Embargo (`2026-01-07..2026-03-13` e `>= 2026-11-19`)
  diretamente na cláusula `WHERE` do DuckDB (`0` barras de Holdout tocadas).
- Quarentena fail-closed (`block_sessions_with_gaps=true`): exclui explicitamente os `3` pregões
  com lacunas (`2024-09-27`, `2025-06-03`, `2025-08-21`) -> `1.178` pregões elegíveis.
- Agregação diária regular estrita (`09:00–18:25` BRT, descartando qualquer barra pós-fechamento como
  `2026-12-18 18:31` BRT) e proteção contra saltos sobre fronteiras de Holdout/quarentena (`t -> t+1`
  apenas quando nenhum pregão excluído existe entre `t` e `t+1`).
- Regra causal congelada (zero grid-search, zero preço retroativo bruto para tick/slippage):
    * Compressão de volatilidade no dia `t`: `range_pct_t = (high_t - low_t) / open_t < P25(range_pct_{t-20..t-1})`.
    * Direção definida no fechamento do dia `t`: `sign(ln(close_t / open_t))`.
    * Entrada teórica na abertura do pregão `t+1` e saída no fechamento regular do mesmo pregão `t+1`
      (sem overnight e sem sobreposição de posições): `R_gross = dir_t * ln(close_{t+1} / open_{t+1}) * 10.000 bps`.
- Critério formal de descarte imediato: se `N < 100`, ou `Top-5 share > 50%`, ou expectativa líquida <= 0
  em `1x` / `+25%` / `2x`, ou `IC 95% inferior <= 0`, ou permutação líquida `p >= 0,05`, ou `< 3/5` anos
  líquidos positivos (`2022–2026` ex-Holdout) -> registrar `FAMILIA_ENCERRADA_EM_AGUARDAR` vedando
  ajustes finos nesta célula.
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
DEFAULT_OUT_JSON = REPO_ROOT / "data" / "hyp_win_vol_comp_d1_v1_ex_holdout_seed42.json"
DEFAULT_OUT_MD = REPO_ROOT / "docs" / "RELATORIO_HYP_WIN_VOL_COMP_D1_V1_EX_HOLDOUT.md"

DUCKDB_MEMORY_LIMIT = "1GB"
DUCKDB_THREADS = 2
PRUMO_SEED = 42

QUARANTINED_GAP_SESSIONS: tuple[str, ...] = ("2024-09-27", "2025-06-03", "2025-08-21")

HYPOTHESIS_ID = "HYP-WIN-VOL-COMP-D1-v1"
REGULAR_START_MOD = 540   # 09:00 BRT
REGULAR_END_MOD = 1105    # 18:25 BRT (exclui qualquer barra pós-fechamento como 18:31 BRT)
CAUSAL_LOOKBACK_SESSIONS = 20
RANGE_PERCENTILE_THRESHOLD = 0.25
EVAL_START_YEAR = 2022

COST_1X_BPS = 1.50
COST_STRESS25_BPS = 1.875
COST_STRESS2X_BPS = 3.00
TOP5_SHARE_MAX_PCT = 50.0
MIN_SIGNALS_REQUIRED = 100
MIN_POSITIVE_YEARS_REQUIRED = 3

PREREGISTERED_SPEC: dict[str, Any] = {
    "hypothesis_id": HYPOTHESIS_ID,
    "instrument": "WIN",
    "data_series": "data/parquet/m1/WIN$ agregado D1 regular 09:00-18:25 BRT (series_type=adjusted_continuous; retornos log/bps apenas)",
    "family": "B_F_VOLATILITY_COMPRESSION_EXPANSION_D1",
    "economic_rationale": (
        "Compressões extremas de amplitude intradiária (range percentual abaixo do percentil 25 causal "
        "dos últimos 20 pregões) refletem equilíbrio temporário de fluxo/incerteza pré-evento. Em escala "
        "diária (D1), a expansão subsequente no pregão t+1 (abertura -> fechamento regular, sem risco "
        "overnight) tem amplitude substancialmente maior em relação à fricção de execução (1,50 bps) do que "
        "horizontes M5/M15, testando se há persistência direcional do fechamento do dia comprimido."
    ),
    "regular_session_brt": ["09:00", "18:25"],
    "post_close_excluded": True,
    "compression_rule": "range_pct_t = (high_t - low_t) / open_t < P25(range_pct_{t-20..t-1})",
    "direction_rule": "sign(ln(close_t / open_t))",
    "holding_rule": "entrada teorica na abertura regular de t+1 e saida no fechamento regular de t+1 (sem overnight, sem sobreposicao, sem cruzar lacunas de holdout/quarentena)",
    "cost_model_bps": {"1x": COST_1X_BPS, "+25%": COST_STRESS25_BPS, "2x": COST_STRESS2X_BPS},
    "immediate_discard_criteria": {
        "min_signals_n": MIN_SIGNALS_REQUIRED,
        "max_top5_share_pct": TOP5_SHARE_MAX_PCT,
        "require_net_gt_zero_at": ["1x", "+25%", "2x"],
        "require_ci95_low_gt_zero": True,
        "require_perm_net_p_lt": 0.05,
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


def _has_excluded_day_between(
    day_a: str,
    day_b: str,
    excluded_calendar_days: set[str],
) -> bool:
    """Impede que t -> t+1 salte sobre uma faixa excluída de Holdout ou pregão em quarentena."""
    return any(day_a < ex < day_b for ex in excluded_calendar_days)


def run_win_vol_comp_d1_screening(
    parquet_root: Path = DEFAULT_PARQUET_ROOT,
    *,
    out_json: Path | None = DEFAULT_OUT_JSON,
    out_md: Path | None = DEFAULT_OUT_MD,
    eval_start_year: int = EVAL_START_YEAR,
    lookback_sessions: int = CAUSAL_LOOKBACK_SESSIONS,
    n_bootstrap: int = 500,
    n_permutations: int = 300,
) -> dict[str, Any]:
    """Executa triagem somente leitura de HYP-WIN-VOL-COMP-D1-v1 no WIN$ D1 ex-Holdout."""
    assert_runtime_safety_locks()
    hb_start = hardware_budget.enforce_memory_budget(context="screen_win_vol_comp_d1_start")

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
        # 1. Contagem de calendário pura (sem ler OHLC/retornos do holdout)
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

        # Datas excluídas (apenas strings de calendário, zero preços) para evitar saltos t -> t+1 através de lacunas
        excl_rows = con.execute(
            f"""
            WITH w AS (
                SELECT DISTINCT CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date
                FROM read_parquet('{win_glob}', hive_partitioning=true)
            )
            SELECT CAST(session_date AS VARCHAR)
            FROM w
            WHERE NOT ({allowed_dates_sql})
            """
        ).fetchall()
        excluded_calendar_days = {str(r[0]) for r in excl_rows}

        # Contagem de barras pós-fechamento (> 18:25 BRT) descartadas nas datas elegíveis
        date_filter_raw = allowed_dates_sql.replace(
            "session_date", "CAST(datetime - INTERVAL 3 HOUR AS DATE)"
        )
        post_close_row = con.execute(
            f"""
            SELECT COUNT(*)
            FROM read_parquet('{win_glob}', hive_partitioning=true)
            WHERE {date_filter_raw}
              AND (
                  EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                  + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
              ) > {REGULAR_END_MOD}
            """
        ).fetchone()
        post_close_discarded_eligible = int(post_close_row[0]) if post_close_row else 0

        # 2. Agregação diária estritamente regular (09:00-18:25 BRT) APENAS sobre datas elegíveis
        d1_rows = con.execute(
            f"""
            SELECT
                CAST(datetime - INTERVAL 3 HOUR AS DATE) AS session_date,
                COUNT(*) AS m1_bars,
                ARG_MIN(open, datetime) AS day_open,
                MAX(high) AS day_high,
                MIN(low) AS day_low,
                ARG_MAX(close, datetime) AS day_close
            FROM read_parquet('{win_glob}', hive_partitioning=true)
            WHERE {date_filter_raw}
              AND (
                  EXTRACT(HOUR FROM (datetime - INTERVAL 3 HOUR)) * 60
                  + EXTRACT(MINUTE FROM (datetime - INTERVAL 3 HOUR))
              ) BETWEEN {REGULAR_START_MOD} AND {REGULAR_END_MOD}
            GROUP BY 1
            ORDER BY 1
            """
        ).fetchall()
    finally:
        con.close()

    daily_bars: list[dict[str, Any]] = []
    for r in d1_rows:
        day_iso = str(r[0])
        assert day_iso not in QUARANTINED_GAP_SESSIONS, f"Pregão em quarentena vazou: {day_iso}"
        overlaps, _ = holdout_guard.find_holdout_overlaps(day_iso, day_iso)
        assert not overlaps, f"Data de holdout vazou: {day_iso}"
        o, h, lo, c = float(r[2]), float(r[3]), float(r[4]), float(r[5])
        if o <= 0.0 or h < lo or c <= 0.0:
            continue
        daily_bars.append({
            "session_date": day_iso,
            "year": str(day_iso[:4]),
            "m1_bars": int(r[1]),
            "range_pct": (h - lo) / o,
            "intraday_log_ret": math.log(c / o),
        })

    # 3. Avaliação estritamente causal da regra congelada HYP-WIN-VOL-COMP-D1-v1
    trailing_ranges: deque[float] = deque(maxlen=lookback_sessions)
    trades: list[dict[str, Any]] = []
    compressed_days_count = 0
    skipped_boundary_transitions = 0
    zero_direction_skipped = 0

    for i in range(len(daily_bars) - 1):
        bar_t = daily_bars[i]
        bar_next = daily_bars[i + 1]
        day_t = bar_t["session_date"]
        day_next = bar_next["session_date"]
        yr_next = int(bar_next["year"])

        # Avalia se t está comprimido frente ao percentil 25 causal dos 20 pregões anteriores (t-20..t-1)
        if len(trailing_ranges) >= lookback_sessions and yr_next >= eval_start_year:
            p25_prev = _quantile_linear(sorted(trailing_ranges), RANGE_PERCENTILE_THRESHOLD)
            if bar_t["range_pct"] < p25_prev:
                compressed_days_count += 1
                if _has_excluded_day_between(day_t, day_next, excluded_calendar_days):
                    skipped_boundary_transitions += 1
                elif abs(bar_t["intraday_log_ret"]) <= 1e-12:
                    zero_direction_skipped += 1
                else:
                    direction = 1 if bar_t["intraday_log_ret"] > 0.0 else -1
                    gross_bps = direction * bar_next["intraday_log_ret"] * 10_000.0
                    trades.append({
                        "signal_date_t": day_t,
                        "trade_date_t1": day_next,
                        "year": bar_next["year"],
                        "direction": "LONG" if direction > 0 else "SHORT",
                        "range_pct_t_bps": round(bar_t["range_pct"] * 10_000.0, 2),
                        "p25_prev_bps": round(p25_prev * 10_000.0, 2),
                        "gross_bps": gross_bps,
                        "net_1x_bps": gross_bps - COST_1X_BPS,
                    })

        # Atualiza janela causal APÓS avaliar o pregão t
        trailing_ranges.append(bar_t["range_pct"])

    # 4. Métricas determinísticas (seed=42) e critério formal de descarte imediato
    n = len(trades)
    gross_vals = [float(t["gross_bps"]) for t in trades]
    net_1x = [g - COST_1X_BPS for g in gross_vals]
    net_25 = [g - COST_STRESS25_BPS for g in gross_vals]
    net_2x = [g - COST_STRESS2X_BPS for g in gross_vals]

    if n > 0:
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
    else:
        gross_mean = net_1x_mean = net_25_mean = net_2x_mean = sharpe_pt = pf = total_net_1x = top5_sum = 0.0
        top5_share_pct = None
        passes_top5 = False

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
    if n < MIN_SIGNALS_REQUIRED:
        blockers.append(f"amostra insuficiente (N={n} < {MIN_SIGNALS_REQUIRED})")
    if net_1x_mean <= 0.0:
        blockers.append(f"expectativa liquida 1x <= 0 ({net_1x_mean:+.4f} bps)")
    if net_25_mean <= 0.0:
        blockers.append(f"expectativa sob estresse +25% <= 0 ({net_25_mean:+.4f} bps)")
    if net_2x_mean <= 0.0:
        blockers.append(f"expectativa sob estresse 2x <= 0 ({net_2x_mean:+.4f} bps)")
    if not boot.get("positive_ci95", False):
        blockers.append(f"IC 95% inferior liquido (1x) <= 0 ({boot.get('ci95_low')} bps)")
    if float(perm_n.get("p_value", 1.0)) >= 0.05 or not perm_n.get("passed", False):
        blockers.append(f"permutacao liquida sem significancia (p={perm_n.get('p_value')} >= 0.05)")
    if not passes_top5:
        if top5_share_pct is None:
            blockers.append("Top-5 share invalido (PnL liquido total <= 0)")
        else:
            blockers.append(f"Top-5 share ({top5_share_pct:.2f}%) excede teto v3.1 (<= {TOP5_SHARE_MAX_PCT:.0f}%)")
    if pos_net_1x_years < MIN_POSITIVE_YEARS_REQUIRED:
        blockers.append(
            f"anos liquidos positivos insuficientes ({pos_net_1x_years}/{len(annual)} < {MIN_POSITIVE_YEARS_REQUIRED}/5)"
        )

    discarded = len(blockers) > 0
    formal_hypothesis_decision = (
        "FAMILIA_ENCERRADA_EM_AGUARDAR"
        if discarded
        else "CANDIDATA_A_VALIDACAO_V31_EM_AGUARDAR"
    )

    hb_end = hardware_budget.enforce_memory_budget(context="screen_win_vol_comp_d1_finish")
    peak_rss_mb = max(float(hb_start["rss_mb"]), float(hb_end["rss_mb"]), float(hardware_budget.get_process_rss_mb()))

    report: dict[str, Any] = {
        "schema_version": "prumo-hyp-win-vol-comp-d1-v1",
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "hypothesis_id": HYPOTHESIS_ID,
        "preregistration_sha256": spec_sha256,
        "preregistered_spec": PREREGISTERED_SPEC,
        "source_parquet_root": str(parquet_root),
        "governance": {
            "manifesto_version": "v3.1",
            "operational_decision": "AGUARDAR",
            "formal_hypothesis_decision": formal_hypothesis_decision,
            "fine_tuning_prohibited_if_closed": discarded,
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
            "post_close_bars_discarded_in_eligible": post_close_discarded_eligible,
            "compressed_signal_days_detected": compressed_days_count,
            "skipped_boundary_transitions_across_excluded_dates": skipped_boundary_transitions,
            "zero_direction_days_skipped": zero_direction_skipped,
        },
        "results": {
            "n_signals": n,
            "gross_mean_bps": round(gross_mean, 4),
            "gross_total_bps": round(sum(gross_vals), 2),
            "net_1x_mean_bps": round(net_1x_mean, 4),
            "net_1x_total_bps": round(total_net_1x, 2),
            "net_stress25_mean_bps": round(net_25_mean, 4),
            "net_stress2x_mean_bps": round(net_2x_mean, 4),
            "gross_hit_rate_pct": round((sum(1 for g in gross_vals if g > 0.0) / max(1, n)) * 100.0, 2),
            "net_1x_hit_rate_pct": round((sum(1 for v in net_1x if v > 0.0) / max(1, n)) * 100.0, 2),
            "net_1x_profit_factor": round(pf, 4),
            "net_1x_sharpe_per_trade": round(sharpe_pt, 5),
            "top5_net_1x_sum_bps": round(top5_sum, 2),
            "top5_net_1x_share_pct": top5_share_pct,
            "passes_top5_le_50pct": passes_top5,
            "bootstrap_ci95_net_1x": boot,
            "permutation_gross": perm_g,
            "permutation_net_1x": perm_n,
            "annual_stability": {
                "years_evaluated": len(annual),
                "positive_gross_years": pos_gross_years,
                "positive_net_1x_years": pos_net_1x_years,
                "by_year": annual,
            },
            "blockers": blockers,
        },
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
        _write_text_atomic(Path(out_md), render_vol_comp_d1_markdown(report))
    return report


def render_vol_comp_d1_markdown(report: dict[str, Any]) -> str:
    gov = report["governance"]
    cov = report["coverage"]
    res = report["results"]
    ci = res["bootstrap_ci95_net_1x"]
    pg = res["permutation_gross"]
    pn = res["permutation_net_1x"]
    an = res["annual_stability"]
    t5 = f"{res['top5_net_1x_share_pct']:.2f}%" if res["top5_net_1x_share_pct"] is not None else "N/A (PnL<=0)"

    lines: list[str] = [
        f"# Relatório de Triagem Pré-Registrada — `{report['hypothesis_id']}` (Ciclo 78, D1 ex-Holdout)",
        "",
        "> [!WARNING]",
        f"> **Decisão Formal da Hipótese: `{gov['formal_hypothesis_decision']}` | Decisão Operacional: `{gov['operational_decision']}`**",
        f"> - Pré-registro `SHA-256`: `{report['preregistration_sha256']}` (zero *grid-search*; vedados ajustes finos em caso de descarte).",
        f"> - Travas permanentes preservadas: `orders_enabled={gov['orders_enabled']}`, `entry_permitted={gov['entry_permitted']}`, `fail_closed={gov['fail_closed']}`, `PRUMO_SEED={gov['prumo_seed']}`, `WDO.costs_validated={gov['wdo_costs_validated']}` (`BLOQUEADO`).",
        f"> - Holdout/Embargo (`{cov['excluded_holdout_and_embargo_sessions']}` pregões) e Quarentena (`{cov['quarantined_gap_sessions_excluded']}` pregões: `{', '.join(gov['quarantined_gap_sessions'])}`) estritamente excluídos (`0` barras tocadas; **`{cov['eligible_sessions_loaded_incl_warmup']}` pregões elegíveis**; `{cov['skipped_boundary_transitions_across_excluded_dates']}` transições em fronteira de exclusão puladas).",
        "> - Agregação diária regular (`09:00–18:25` BRT, descartando barras pós-fechamento) e cálculos 100% em retornos logarítmicos / bps (`1x=1,50 bps`, `+25%=1,875 bps`, `2x=3,00 bps`).",
        "",
        "## 1. Resumo Consolidado (`seed=42`, Critério de Descarte Imediato)",
        "",
        "| Métrica | Resultado | Critério Pré-Registrado |",
        "|---|---:|---|",
        f"| Sinais (`N`) | **`{res['n_signals']}`** | `>= 100` |",
        f"| Expectativa Bruta (bps) | `{res['gross_mean_bps']:+.4f}` | `> 0` |",
        f"| Expectativa Líq. `1x` (`-1,50 bps`) | **`{res['net_1x_mean_bps']:+.4f}`** | `> 0` |",
        f"| Expectativa Líq. `+25%` (`-1,875 bps`) | `{res['net_stress25_mean_bps']:+.4f}` | `> 0` |",
        f"| Expectativa Líq. `2x` (`-3,00 bps`) | `{res['net_stress2x_mean_bps']:+.4f}` | `> 0` |",
        f"| IC 95% Líq. `1x` (`[Inf, Sup]`) | `[{ci['ci95_low']}, {ci['ci95_high']}]` | `Inf > 0` |",
        f"| Permutação Bruto `p` / Líq. `1x` `p` | `{pg['p_value']}` / **`{pn['p_value']}`** | `p_liq < 0,05` |",
        f"| Anos Líq. `1x > 0` (`2022–2026 ex-Holdout`) | **`{an['positive_net_1x_years']}/{an['years_evaluated']}`** | `>= 3/5` |",
        f"| Top-5 Share Líq. `1x` | **`{t5}`** (`passes={res['passes_top5_le_50pct']}`) | `<= 50%` |",
        f"| Acerto Bruto / Líq. `1x` / PF Líq. `1x` | `{res['gross_hit_rate_pct']:.2f}%` / `{res['net_1x_hit_rate_pct']:.2f}%` / `{res['net_1x_profit_factor']}` | — |",
        f"| DuckDB / RAM RSS Pico | `memory_limit='{report['hardware']['duckdb_memory_limit']}'`, `threads={report['hardware']['duckdb_threads']}`, **`{report['hardware']['peak_rss_mb']:.2f} MB`** | `<= 2560 MB` |",
        "",
        f"**Bloqueadores:** `{'; '.join(res['blockers']) if res['blockers'] else 'nenhum na triagem (pendente validação completa v3.1)'}`",
        "",
        "## 2. Estabilidade Anual (`2022–2026 ex-Holdout`)",
        "",
        "| Ano | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for yr, st in an["by_year"].items():
        lines.append(
            f"| `{yr}` | `{st['n_signals']}` | `{st['gross_mean_bps']:+.3f}` | `{st['net_1x_mean_bps']:+.3f}` | `{st['net_stress25_mean_bps']:+.3f}` | `{st['net_stress2x_mean_bps']:+.3f}` | `{st['gross_hit_rate_pct']:.2f}%` | `{st['net_1x_hit_rate_pct']:.2f}%` |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Triagem somente leitura da hipótese HYP-WIN-VOL-COMP-D1-v1 no WIN$ D1 ex-Holdout."
    )
    parser.add_argument("--parquet-root", type=Path, default=DEFAULT_PARQUET_ROOT)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    parser.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    args = parser.parse_args(argv)

    rep = run_win_vol_comp_d1_screening(
        parquet_root=args.parquet_root,
        out_json=args.out_json,
        out_md=args.out_md,
    )
    r = rep["results"]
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
                "skipped_boundary_transitions": rep["coverage"]["skipped_boundary_transitions_across_excluded_dates"],
                "n_signals": r["n_signals"],
                "gross_bps": r["gross_mean_bps"],
                "net_1x_bps": r["net_1x_mean_bps"],
                "net_25_bps": r["net_stress25_mean_bps"],
                "net_2x_bps": r["net_stress2x_mean_bps"],
                "ci95": [r["bootstrap_ci95_net_1x"]["ci95_low"], r["bootstrap_ci95_net_1x"]["ci95_high"]],
                "perm_gross_p": r["permutation_gross"]["p_value"],
                "perm_net_p": r["permutation_net_1x"]["p_value"],
                "pos_net_years": f"{r['annual_stability']['positive_net_1x_years']}/{r['annual_stability']['years_evaluated']}",
                "top5_share_pct": r["top5_net_1x_share_pct"],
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
