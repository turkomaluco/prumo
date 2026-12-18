"""Experimento Pareado A/B Pré-Registrado — Filtro de ATR Normalizado Causal (t-1) no WIN.

Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1 e AGENTS.md:
- Travas invioláveis: PRUMO_SEED=42, PYTHONHASHSEED=42, FAIL_CLOSED=True, ORDERS_ENABLED=False,
  estado padrão AGUARDAR, WDO.costs_validated=False.
- Usa EXCLUSIVAMENTE a partição congelada de treino/CPCV (`2026-08-07..2026-11-18` no perfil
  `expanded_m1_win` de `governance/policies/holdout_policy.yaml`, assinado por SHA-256) e apenas
  pregões limpos (`session_blocked = False`), sem jamais ler ou tocar no Embargo ou Holdout selado.
- Experimento pareado com exatamente N = 2 variantes (zero varredura exploratória de parâmetros):
  * Variante A (Baseline): estratégia base causal M5 sem filtro de volatilidade.
  * Variante B (Tratamento): mesma estratégia base bloqueando novas entradas quando o ATR normalizado
    observado estritamente até `t-1` (`atr_norm[t-1]`) superar o percentil pré-definido (`P80`) fixado
    exclusivamente na sub-janela inicial de calibração (dentro do treino/CPCV, separada por embargo interno).
- Conflito constitucional documentado: prevalece `PBO <= 0.10` (Manifesto v3.1 / `validation_thresholds.yaml`)
  sobre qualquer menção a `PBO < 0.40`.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import (
    batch_research,
    broker_costs,
    drift_monitor,
    execution_model,
    hardware_budget,
    holdout_guard,
    mt5_parquet_ingest,
    policy_loader,
    research_ledger,
    safety,
    validation,
    win_m1_mt5_collector,
)

HYPOTHESIS_ID = "HYP-WIN-ATRNORM-001-v1"
SIGNAL_FAMILY = "volatility_filter_atr_normalized_ab_m5"
DEFAULT_ATR_PERIOD = 14
DEFAULT_ATR_PERCENTILE = 0.80  # Percentil pré-registrado único (sem varredura de grade)
DEFAULT_BASE_ATR_STOP_MULT = 1.8
DEFAULT_BASE_PAYOFF_R = 2.0
DEFAULT_MAX_HOLD_BARS_M5 = 20
DEFAULT_BAR_MINUTES = 5


def compute_causal_atr_normalized_series(
    bars: list[dict[str, Any]],
    *,
    atr_period: int = DEFAULT_ATR_PERIOD,
) -> list[float | None]:
    """Calcula série causal `atr_norm[i] = ATR(atr_period)[i] / close[i]` usando apenas barras `<= i`.

    Retorna `None` nas primeiras `atr_period` barras (aquecimento causal).
    """
    period = max(2, int(atr_period))
    n = len(bars)
    if n == 0:
        return []
    out: list[float | None] = [None] * n
    trs: list[float] = [max(0.0, float(bars[0]["high"]) - float(bars[0]["low"]))]
    for i in range(1, n):
        hi = float(bars[i]["high"])
        lo = float(bars[i]["low"])
        prev_c = float(bars[i - 1]["close"])
        trs.append(max(hi - lo, abs(hi - prev_c), abs(lo - prev_c)))
        if i >= period:
            atr_val = sum(trs[i - period + 1 : i + 1]) / float(period)
            close_i = float(bars[i]["close"])
            if close_i > 0.0 and math.isfinite(atr_val):
                out[i] = atr_val / close_i
    return out


def compute_train_atr_percentile_threshold(
    calibration_bars: list[dict[str, Any]],
    *,
    atr_period: int = DEFAULT_ATR_PERIOD,
    percentile: float = DEFAULT_ATR_PERCENTILE,
) -> dict[str, Any]:
    """Fixa o limiar de percentil de `atr_norm` exclusivamente na sub-janela de calibração (sem look-ahead)."""
    if not (0.0 < float(percentile) < 1.0):
        raise ValueError("percentile deve estar estritamente entre 0 e 1")
    series = compute_causal_atr_normalized_series(calibration_bars, atr_period=atr_period)
    valid = sorted(float(v) for v in series if v is not None and math.isfinite(float(v)))
    if len(valid) < 10:
        raise ValueError(f"Amostra insuficiente na janela de calibração para ATR normalizado ({len(valid)} < 10)")
    idx = min(len(valid) - 1, max(0, int(math.ceil(float(percentile) * len(valid))) - 1))
    thr = float(valid[idx])
    return {
        "atr_period": int(atr_period),
        "percentile": float(percentile),
        "calibration_bars_count": len(calibration_bars),
        "valid_atr_samples": len(valid),
        "threshold_atr_norm": round(thr, 8),
        "min_atr_norm": round(valid[0], 8),
        "median_atr_norm": round(valid[len(valid) // 2], 8),
        "max_atr_norm": round(valid[-1], 8),
    }


def generate_win_base_signals_m5(
    bars_m5: list[dict[str, Any]],
    *,
    atr_stop_mult: float = DEFAULT_BASE_ATR_STOP_MULT,
    payoff_r: float = DEFAULT_BASE_PAYOFF_R,
    start_hhmm: str = "09:15",
    end_hhmm: str = "17:30",
) -> list[dict[str, Any]]:
    """Variante A (Baseline): sinais causais SMA20 pullback em janela líquida WIN sem filtro de volatilidade."""
    raw = batch_research.generate_baseline_signals(
        bars_m5, atr_stop_mult=float(atr_stop_mult), payoff_r=float(payoff_r)
    )
    filtered: list[dict[str, Any]] = []
    for sig in raw:
        idx = int(sig["bar_index"])
        ts = str(bars_m5[idx].get("timestamp", ""))
        hhmm = ts[11:16] if len(ts) >= 16 else ""
        if hhmm and not (start_hhmm <= hhmm <= end_hhmm):
            continue
        filtered.append({**sig, "timestamp": ts, "variant": "A_BASELINE"})
    return filtered


def apply_strict_t_minus_1_atr_filter(
    bars_m5: list[dict[str, Any]],
    base_signals: list[dict[str, Any]],
    *,
    atr_norm_threshold: float,
    atr_period: int = DEFAULT_ATR_PERIOD,
) -> tuple[list[dict[str, Any]], int]:
    """Variante B (Tratamento): bloqueia novas entradas quando `atr_norm[t-1] > atr_norm_threshold`.

    Causalidade estrita `t-1`: para um sinal formado na barra `i`, consulta exclusivamente
    `atr_norm[i - 1]` (calculado com barras `<= i - 1`), nunca tocando dados de `>= i`.
    """
    if not math.isfinite(float(atr_norm_threshold)) or float(atr_norm_threshold) <= 0.0:
        raise ValueError("atr_norm_threshold deve ser finito > 0")
    atr_series = compute_causal_atr_normalized_series(bars_m5, atr_period=atr_period)
    kept: list[dict[str, Any]] = []
    blocked_count = 0
    for sig in base_signals:
        idx = int(sig["bar_index"])
        prev_idx = idx - 1
        if prev_idx < 0 or prev_idx >= len(atr_series):
            blocked_count += 1
            continue
        atr_prev = atr_series[prev_idx]
        if atr_prev is None or atr_prev > float(atr_norm_threshold):
            blocked_count += 1
            continue
        kept.append({
            **sig,
            "variant": "B_ATR_NORM_FILTER_T_MINUS_1",
            "atr_norm_t_minus_1": round(float(atr_prev), 8),
        })
    return kept, blocked_count


def generate_win_atr_filtered_signals_m5(
    bars_m5: list[dict[str, Any]],
    *,
    atr_norm_threshold: float,
    atr_period: int = DEFAULT_ATR_PERIOD,
    atr_stop_mult: float = DEFAULT_BASE_ATR_STOP_MULT,
    payoff_r: float = DEFAULT_BASE_PAYOFF_R,
    start_hhmm: str = "09:15",
    end_hhmm: str = "17:30",
) -> list[dict[str, Any]]:
    """Gera sinais da Variante B com causalidade estrita `t-1` (compatível com `verify_no_lookahead_bias`)."""
    base_sigs = generate_win_base_signals_m5(
        bars_m5,
        atr_stop_mult=atr_stop_mult,
        payoff_r=payoff_r,
        start_hhmm=start_hhmm,
        end_hhmm=end_hhmm,
    )
    filtered, _ = apply_strict_t_minus_1_atr_filter(
        bars_m5,
        base_sigs,
        atr_norm_threshold=atr_norm_threshold,
        atr_period=atr_period,
    )
    return filtered


def _session_aligned_returns(
    eval_bars: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    *,
    initial_capital: float = 10_000.0,
) -> tuple[list[str], list[float]]:
    """Alinha retornos líquidos por pregão na janela de avaliação para formar matriz pareada T x 2."""
    days = sorted({str(b.get("timestamp", ""))[:10] for b in eval_bars if len(str(b.get("timestamp", ""))) >= 10})
    pnl_by_day: dict[str, float] = {d: 0.0 for d in days}
    for tr in trades:
        d = str(tr.get("entry_time") or "")[:10]
        if d in pnl_by_day:
            pnl_by_day[d] += float(tr.get("net_pnl", 0.0))
    return days, [round(pnl_by_day[d] / float(initial_capital), 8) for d in days]


def _split_train_cpcv_for_calibration_and_eval(
    bars_m5: list[dict[str, Any]],
    *,
    calibration_ratio: float = 0.50,
    internal_embargo_sessions: int = 1,
) -> dict[str, Any]:
    """Divide a partição de treino/CPCV em calibração + embargo interno + avaliação pareada (sem look-ahead)."""
    days = sorted({str(b.get("timestamp", ""))[:10] for b in bars_m5 if len(str(b.get("timestamp", ""))) >= 10})
    emb = max(1, int(internal_embargo_sessions))
    if len(days) < (emb + 6):
        raise ValueError(f"Pregões insuficientes na partição de treino/CPCV ({len(days)} < {emb + 6})")
    cal_n = max(3, int(round((len(days) - emb) * float(calibration_ratio))))
    if cal_n + emb >= len(days) - 2:
        cal_n = max(3, len(days) - emb - 3)
    cal_days = set(days[:cal_n])
    emb_days = days[cal_n : cal_n + emb]
    eval_days = set(days[cal_n + emb :])

    cal_bars = [b for b in bars_m5 if str(b.get("timestamp", ""))[:10] in cal_days]
    emb_bars = [b for b in bars_m5 if str(b.get("timestamp", ""))[:10] in set(emb_days)]
    eval_bars = [b for b in bars_m5 if str(b.get("timestamp", ""))[:10] in eval_days]
    return {
        "total_clean_sessions": len(days),
        "calibration_sessions": sorted(cal_days),
        "internal_embargo_sessions": emb_days,
        "internal_embargo_bars_m5": len(emb_bars),
        "evaluation_sessions": sorted(eval_days),
        "calibration_bars": cal_bars,
        "evaluation_bars": eval_bars,
    }


def _evaluate_variant_ab(
    *,
    label: str,
    eval_bars: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    perturbation_signals_list: list[list[dict[str, Any]]],
    config_dir: Path,
    broker_id: str,
    max_hold_bars: int,
    initial_capital: float,
) -> dict[str, Any]:
    stress = execution_model.evaluate_slippage_stress_1x_2x_3x(
        eval_bars,
        signals,
        symbol="WIN",
        broker_id=broker_id,
        config_dir=config_dir,
        base_spread_ticks=1.0,
        max_hold_bars=max_hold_bars,
        initial_capital=initial_capital,
        require_validated_costs=True,
        force_intraday_flat=True,
        daily_max_loss_brl=75.0,
        max_consecutive_losses_per_day=4,
        latency_ms=80.0,
        conservative_limit_fill=True,
    )
    bt_1x = execution_model.run_unified_backtest(
        eval_bars,
        signals,
        symbol="WIN",
        broker_id=broker_id,
        config_dir=config_dir,
        spread_ticks=1.0,
        max_hold_bars=max_hold_bars,
        initial_capital=initial_capital,
        require_validated_costs=True,
        force_intraday_flat=True,
        daily_max_loss_brl=75.0,
        max_consecutive_losses_per_day=4,
        latency_ms=80.0,
        conservative_limit_fill=True,
    )
    neighbor_pnls: list[float] = []
    for p_sigs in perturbation_signals_list:
        bt_nb = execution_model.run_unified_backtest(
            eval_bars,
            p_sigs,
            symbol="WIN",
            broker_id=broker_id,
            config_dir=config_dir,
            spread_ticks=1.0,
            max_hold_bars=max_hold_bars,
            initial_capital=initial_capital,
            require_validated_costs=True,
            force_intraday_flat=True,
            daily_max_loss_brl=75.0,
            max_consecutive_losses_per_day=4,
            latency_ms=80.0,
            conservative_limit_fill=True,
        )
        neighbor_pnls.append(float(bt_nb["net_pnl"]))

    eval_days, session_returns = _session_aligned_returns(
        eval_bars, bt_1x["trades"], initial_capital=initial_capital
    )
    trade_pnls = [float(t["net_pnl"]) for t in bt_1x["trades"]]
    drift = drift_monitor.detect_sequential_edge_decay(
        trade_pnls,
        expected_avg_pnl=(sum(trade_pnls) / len(trade_pnls)) if trade_pnls else 0.0,
        min_samples=30,
    )
    return {
        "label": label,
        "signals_count": len(signals),
        "stress_1x_2x_3x": stress,
        "backtest_1x": bt_1x,
        "neighbor_pnls_5pct": neighbor_pnls,
        "eval_days": eval_days,
        "session_returns": session_returns,
        "trade_returns": list(bt_1x["returns"]),
        "drift_monitor": drift,
    }


def run_atr_normalized_ab_experiment(
    *,
    parquet_source: Path | None = None,
    bars_m5_override: list[dict[str, Any]] | None = None,
    campaign_dir: Path,
    campaigns_root: Path | None = None,
    report_path: Path | None = None,
    config_dir: Path | None = None,
    boundary_profile: str = "expanded_m1_win",
    holdout_policy_path: Path | None = None,
    broker_id: str = "inter",
    atr_period: int = DEFAULT_ATR_PERIOD,
    atr_percentile: float = DEFAULT_ATR_PERCENTILE,
    max_hold_bars: int = DEFAULT_MAX_HOLD_BARS_M5,
    max_iterations_per_family: int = research_ledger.DEFAULT_MAX_ITERATIONS_PER_FAMILY,
    initial_capital: float = 10_000.0,
    calibration_ratio: float = 0.50,
    internal_embargo_sessions: int = 1,
) -> dict[str, Any]:
    """Executa o experimento pareado A/B pré-registrado (N = 2 variantes) do ATR normalizado no WIN."""
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="atr_normalized_ab:start")

    repo_root = Path(__file__).resolve().parents[2]
    cfg_dir = config_dir or (repo_root / "config")
    thresholds_full = policy_loader.load_validation_thresholds()
    sv = thresholds_full["statistical_validation"]
    boundary_spec, holdout_pol = holdout_guard.get_boundary_spec(boundary_profile, policy_path=holdout_policy_path)
    wdo_audit = broker_costs.evaluate_wdo_readiness_decision(cfg_dir, broker_id="rico")
    win_cost_audit = broker_costs.audit_win_broker_cost_matrix(cfg_dir)

    # 1. Carrega exclusivamente partição de treino/CPCV limpa (sem tocar em embargo ou Holdout selado)
    if bars_m5_override is not None:
        bars_m5 = list(bars_m5_override)
        days_ov = sorted({str(b.get("timestamp", ""))[:10] for b in bars_m5 if len(str(b.get("timestamp", ""))) >= 10})
        if not days_ov:
            raise ValueError("bars_m5_override sem timestamps válidos")
        holdout_guard_res = holdout_guard.enforce_holdout_read_guard(
            days_ov[0],
            days_ov[-1],
            context="atr_normalized_ab:bars_m5_override",
            boundary_profile=boundary_profile,
            enforce_embargo=True,
            policy_path=holdout_policy_path,
        )
        dataset_sha = hashlib.sha256(
            json.dumps(
                [(b.get("timestamp"), b.get("open"), b.get("high"), b.get("low"), b.get("close")) for b in bars_m5],
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        source_desc = "bars_m5_override"
        clean_m1_count = None
    else:
        pq_src = parquet_source or (repo_root / "data" / "mt5_raw" / "win_m1_partitioned")
        train_start = str(boundary_spec.get("train_cpcv_start") or "2026-08-07")
        train_end = str(boundary_spec["train_cpcv_end"])
        holdout_guard_res = holdout_guard.enforce_holdout_read_guard(
            train_start,
            train_end,
            context="atr_normalized_ab:query_train_cpcv",
            boundary_profile=boundary_profile,
            enforce_embargo=True,
            policy_path=holdout_policy_path,
        )
        raw_m1 = win_m1_mt5_collector.query_clean_win_m1_bars(
            pq_src,
            start_date=train_start,
            end_date=train_end,
            columns=("timestamp_brt", "session_date", "open", "high", "low", "close", "real_volume"),
            exclude_blocked_sessions=True,
            boundary_profile=boundary_profile,
            enforce_embargo=True,
            holdout_policy_path=holdout_policy_path,
        )
        clean_m1_count = len(raw_m1)
        m1_norm = [
            {
                "timestamp": str(r["timestamp_brt"]),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["real_volume"]),
            }
            for r in raw_m1
        ]
        bars_m5 = research_ledger.resample_ohlcv_by_session(m1_norm, DEFAULT_BAR_MINUTES, symbol="WIN")
        dataset_sha = str(boundary_spec.get("dataset_sha256") or hashlib.sha256(str(pq_src).encode("utf-8")).hexdigest())
        source_desc = str(pq_src)

    if len(bars_m5) < 60:
        raise ValueError(f"Barras M5 insuficientes na partição treino/CPCV ({len(bars_m5)} < 60)")

    # 2. Split cronológico dentro do treino/CPCV: calibração (P80 ATR) + embargo interno + avaliação pareada
    split_info = _split_train_cpcv_for_calibration_and_eval(
        bars_m5,
        calibration_ratio=calibration_ratio,
        internal_embargo_sessions=internal_embargo_sessions,
    )
    cal_bars = split_info["calibration_bars"]
    eval_bars = split_info["evaluation_bars"]

    # 3. Fixa percentil pré-registrado (P80) APENAS na sub-janela de calibração
    atr_cal = compute_train_atr_percentile_threshold(
        cal_bars, atr_period=atr_period, percentile=atr_percentile
    )
    atr_thr = float(atr_cal["threshold_atr_norm"])

    # 4. Prova matemática anti-look-ahead (truncamento + mutação futura) em ambas as variantes
    lookahead_a = mt5_parquet_ingest.verify_no_lookahead_bias(
        eval_bars,
        lambda sl: generate_win_base_signals_m5(sl),
    )
    lookahead_b = mt5_parquet_ingest.verify_no_lookahead_bias(
        eval_bars,
        lambda sl: generate_win_atr_filtered_signals_m5(sl, atr_norm_threshold=atr_thr, atr_period=atr_period),
    )
    if not lookahead_a["passed"] or not lookahead_b["passed"]:
        raise RuntimeError(
            f"Falha crítica anti-look-ahead: A={lookahead_a['violations']}, B={lookahead_b['violations']}"
        )

    # 5. Pré-registro formal no Ledger imutável + consolidação global de N e histórico de Sharpes
    campaign_dir.mkdir(parents=True, exist_ok=True)
    eff_campaigns_root = campaigns_root if campaigns_root is not None else campaign_dir.parent
    prev_data_dir = os.environ.get("PRUMO_DATA_DIR")
    os.environ["PRUMO_DATA_DIR"] = str(campaign_dir)
    try:
        research_ledger.initialize_research_ledger_storage()
        global_before = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
            max_iterations_per_family=max_iterations_per_family,
        )
        family_budget = research_ledger.evaluate_family_iteration_budget(
            SIGNAL_FAMILY,
            symbol="WIN",
            max_iterations_per_family=max_iterations_per_family,
            planned_variants=2,
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
        )

        existing = [
            h for h in research_ledger.list_hypotheses(symbol="WIN", limit=100)["items"]
            if h["hypothesis_id"].startswith("HYP-WIN-ATRNORM-001-v")
        ]
        matched = [h for h in existing if h["dataset_sha256"] == dataset_sha]
        if matched:
            hyp_rec = matched[0]
            active_hyp_id = str(hyp_rec["hypothesis_id"])
        else:
            active_hyp_id = f"HYP-WIN-ATRNORM-001-v{len(existing) + 1}"
            hyp_rec = research_ledger.register_hypothesis({
                "hypothesis_id": active_hyp_id,
                "symbol": "WIN",
                "signal_family": SIGNAL_FAMILY,
                "timeframe": "MT5_M5_CAUSAL_TRAIN_CPCV_ONLY",
                "economic_rationale": (
                    "Regimes extremos de volatilidade intradiária no WIN (ATR14 normalizado acima do "
                    "percentil P80 calibrado estritamente na janela de treino e observado até t-1) ampliam "
                    "slippage adverso e violinadas em pullbacks direcionais; bloquear novas entradas acima "
                    "desse limiar causal testa se a expectativa líquida OOS melhora sem data mining."
                ),
                "expected_horizon_bars": max_hold_bars,
                "pre_cost_edge_claim": (
                    "Variante B (filtro ATR normalizado t-1 <= P80) supera Variante A (baseline) em expectativa "
                    "líquida sob custos reais B3/Inter e estresse 1x/1.25x/2x/3x atendendo todos os limiares v3.1."
                ),
                "cost_profile_broker": broker_id,
                "dataset_sha256": dataset_sha,
                "seed": 42,
                "parameter_bounds": {
                    "experiment_design": "paired_AB_N2_no_grid_sweep",
                    "atr_period": atr_period,
                    "atr_percentile_train_only": atr_percentile,
                    "atr_norm_threshold_frozen": atr_thr,
                    "base_atr_stop_mult": DEFAULT_BASE_ATR_STOP_MULT,
                    "base_payoff_r": DEFAULT_BASE_PAYOFF_R,
                    "max_hold_bars_m5": max_hold_bars,
                    "boundary_profile": boundary_profile,
                    "boundary_sha256": holdout_pol["boundary_sha256"],
                    "v31_frozen_thresholds": {
                        "dsr_min": sv["dsr_min"],
                        "pbo_max": sv["pbo_max"],
                        "mintrl_oos_multiplier": sv["mintrl_oos_multiplier"],
                        "cpcv_positive_path_rate_min": sv["cpcv_positive_path_rate_min"],
                        "cost_stress_pct": sv["cost_and_slippage_stress_pct"],
                    },
                },
            })

        constitutional_conflicts = [
            {
                "source": "Solicitação do experimento pareado A/B (item 1)",
                "conflicting_rule": "PBO < 0.40",
                "manifesto_v31_rule": f"PBO <= {float(sv['pbo_max']):.2f} (MANIFESTO_PRUMO_QUANT.md v3.1 / governance/policies/validation_thresholds.yaml)",
                "resolution": "OBEDECIDO_LIMIAR_CONSTITUCIONAL_V31_PBO_LE_0_10",
            }
        ]

        # 6. Gera sinais das Variantes A e B + perturbações +-5% apenas para checagem de estabilidade v3.1
        sigs_a = generate_win_base_signals_m5(eval_bars)
        sigs_b, blocked_by_atr_count = apply_strict_t_minus_1_atr_filter(
            eval_bars, sigs_a, atr_norm_threshold=atr_thr, atr_period=atr_period
        )

        pert_mults = (0.95, 0.975, 1.025, 1.05)
        pert_sigs_a = [
            generate_win_base_signals_m5(eval_bars, atr_stop_mult=round(DEFAULT_BASE_ATR_STOP_MULT * m, 4))
            for m in pert_mults
        ]
        pert_sigs_b = [
            generate_win_atr_filtered_signals_m5(
                eval_bars, atr_norm_threshold=round(atr_thr * m, 8), atr_period=atr_period
            )
            for m in pert_mults
        ]

        eval_a = _evaluate_variant_ab(
            label="A_BASELINE",
            eval_bars=eval_bars,
            signals=sigs_a,
            perturbation_signals_list=pert_sigs_a,
            config_dir=cfg_dir,
            broker_id=broker_id,
            max_hold_bars=max_hold_bars,
            initial_capital=initial_capital,
        )
        eval_b = _evaluate_variant_ab(
            label="B_ATR_NORM_FILTER_T_MINUS_1",
            eval_bars=eval_bars,
            signals=sigs_b,
            perturbation_signals_list=pert_sigs_b,
            config_dir=cfg_dir,
            broker_id=broker_id,
            max_hold_bars=max_hold_bars,
            initial_capital=initial_capital,
        )

        # Matriz pareada T x 2 alinhada por pregão de avaliação para CPCV e PBO
        t_len = min(len(eval_a["session_returns"]), len(eval_b["session_returns"]))
        paired_matrix: list[list[float]] | None = None
        if t_len >= 6:
            paired_matrix = [
                [eval_a["session_returns"][t], eval_b["session_returns"][t]]
                for t in range(t_len)
            ]

        regimes_eval = research_ledger.classify_bar_regimes(eval_bars, symbol="WIN")
        eval_start_day = split_info["evaluation_sessions"][0]
        eval_end_day = split_info["evaluation_sessions"][-1]
        cal_end_day = split_info["calibration_sessions"][-1]

        running_n = int(global_before["global_n_trials"])
        running_sharpes = list(global_before["sharpe_history"])
        variants_report: dict[str, dict[str, Any]] = {}

        for v_key, ev_data, params_dict in (
            ("variant_a_baseline", eval_a, {"variant": "A_BASELINE", "atr_filter": False}),
            (
                "variant_b_atr_norm",
                eval_b,
                {
                    "variant": "B_ATR_NORM_FILTER_T_MINUS_1",
                    "atr_filter": True,
                    "atr_period": atr_period,
                    "atr_percentile_train_only": atr_percentile,
                    "atr_norm_threshold": atr_thr,
                    "signals_blocked_by_atr": blocked_by_atr_count,
                },
            ),
        ):
            running_n += 1
            # Usa retornos por pregão alinhados (T >= 6) para matriz pareada + métrica por trade no ledger
            rets_for_suite = ev_data["session_returns"] if len(ev_data["session_returns"]) >= 6 else ev_data["trade_returns"]
            val_suite: dict[str, Any] | None = None
            if len(rets_for_suite) >= 6:
                eff_purge = min(max_hold_bars, max(1, len(rets_for_suite) // 6))
                val_suite = validation.full_validation_suite(
                    rets_for_suite,
                    n_trials=running_n,
                    global_n_trials=running_n,
                    returns_matrix=paired_matrix,
                    trial_sharpes_history=list(running_sharpes),
                    purge=eff_purge,
                    embargo=max(1, int(math.ceil(len(rets_for_suite) * float(sv["cpcv_embargo_pct_min"])))),
                    neighbor_net_pnls=ev_data["neighbor_pnls_5pct"],
                    max_horizon_bars=eff_purge,
                    cost_stress_25pct_profitable=bool(ev_data["stress_1x_2x_3x"]["survives_plus_25pct_v31"]),
                    family_iteration_budget=family_budget,
                    seed=42,
                )

            sr_val = float(val_suite["psr"]["sharpe"]) if val_suite else None
            if sr_val is not None and math.isfinite(sr_val):
                running_sharpes.append(sr_val)

            reg_brk = research_ledger.decompose_trades_by_regime(
                eval_bars, ev_data["backtest_1x"]["trades"], regimes=regimes_eval, symbol="WIN"
            )
            s1x = ev_data["stress_1x_2x_3x"]["scenarios"]["1x"]
            s2x = ev_data["stress_1x_2x_3x"]["scenarios"]["2x"]

            trial_rec = research_ledger.record_trial({
                "hypothesis_id": active_hyp_id,
                "symbol": "WIN",
                "broker": broker_id,
                "dataset_sha256": dataset_sha,
                "seed": 42,
                "costs_validated": True,
                "gross_pnl_brl": float(s1x["gross_pnl_brl"]),
                "total_fees_brl": float(s1x["total_fees_brl"]),
                "net_pnl_brl": float(s1x["net_pnl_brl"]),
                "stress_2x_net_pnl_brl": float(s2x["net_pnl_brl"]),
                "trades_count": int(s1x["trades_count"]),
                "oos_sample_n": len(rets_for_suite),
                "sharpe": sr_val,
                "psr": float(val_suite["psr"]["psr"]) if val_suite else None,
                "dsr": float(val_suite["dsr"]["dsr"]) if val_suite else None,
                "min_trl": val_suite["min_trl"]["min_trl"] if val_suite else None,
                "min_trl_sufficient": bool(val_suite["min_trl"]["sufficient"]) if val_suite else False,
                "cpcv_positive_rate": float(val_suite["cpcv"]["positive_path_rate"]) if val_suite else None,
                "pbo": float(val_suite["pbo"]["pbo"]) if (val_suite and val_suite["pbo"]) else None,
                "edge_decay_detected": bool(ev_data["drift_monitor"]["decay_detected"]),
                "params": params_dict,
                "regime_breakdown": reg_brk,
                "window_start": eval_start_day,
                "window_end": eval_end_day,
                "boundary_profile": boundary_profile,
                "holdout_policy_path": str(holdout_policy_path) if holdout_policy_path else None,
                "campaigns_root": str(eff_campaigns_root),
                "max_iterations_per_family": max_iterations_per_family,
                "cumulative_n_trials": running_n,
                "cumulative_n_trials_override": running_n,
            })

            passed_all_v31 = bool(
                val_suite
                and val_suite["approved"]
                and ev_data["stress_1x_2x_3x"]["survives_1x"]
                and ev_data["stress_1x_2x_3x"]["survives_plus_25pct_v31"]
                and ev_data["stress_1x_2x_3x"]["survives_2x"]
                and ev_data["stress_1x_2x_3x"]["survives_3x"]
                and not ev_data["drift_monitor"]["decay_detected"]
                and trial_rec["verdict"] == "CANDIDATO_PAPER"
            )
            variants_report[v_key] = {
                "label": ev_data["label"],
                "cumulative_n_trials": running_n,
                "signals_count": ev_data["signals_count"],
                "session_returns_count": len(ev_data["session_returns"]),
                "stress_1x_2x_3x": ev_data["stress_1x_2x_3x"],
                "perturbation_5pct_pnls_brl": ev_data["neighbor_pnls_5pct"],
                "validation_suite_v31": val_suite,
                "drift_monitor": ev_data["drift_monitor"],
                "regime_breakdown": reg_brk,
                "trial_ledger_record": trial_rec,
                "passed_all_criteria": passed_all_v31,
                "decision": "AGUARDAR",
            }

        va = variants_report["variant_a_baseline"]
        vb = variants_report["variant_b_atr_norm"]
        a_net_1x = float(va["stress_1x_2x_3x"]["scenarios"]["1x"]["net_pnl_brl"])
        b_net_1x = float(vb["stress_1x_2x_3x"]["scenarios"]["1x"]["net_pnl_brl"])
        a_net_2x = float(va["stress_1x_2x_3x"]["scenarios"]["2x"]["net_pnl_brl"])
        b_net_2x = float(vb["stress_1x_2x_3x"]["scenarios"]["2x"]["net_pnl_brl"])
        variant_b_replaces_a = bool(vb["passed_all_criteria"] and (b_net_1x > a_net_1x) and (b_net_2x >= a_net_2x))

        global_after = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
            max_iterations_per_family=max_iterations_per_family,
        )
        chain_check = research_ledger.verify_ledger_chain()
        mem_end = hardware_budget.enforce_memory_budget(context="atr_normalized_ab:done")

        report = {
            "schema": "prumo-hyp-win-atrnorm-ab-v3.1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "status": "COMPLETED",
            "hypothesis_id": active_hyp_id,
            "hypothesis_preregistration": hyp_rec,
            "decision": "AGUARDAR",
            "variant_b_replaces_a": variant_b_replaces_a,
            "replacement_verdict": (
                "VARIANTE_B_CANDIDATA_PAPER_AGUARDAR"
                if variant_b_replaces_a
                else "MANTER_AGUARDAR_VARIANTE_B_NAO_SUBSTITUI_A"
            ),
            "constitutional_conflicts_resolved": constitutional_conflicts,
            "dataset_and_boundary": {
                "source": source_desc,
                "dataset_sha256": dataset_sha,
                "boundary_profile": boundary_profile,
                "boundary_sha256": holdout_pol["boundary_sha256"],
                "holdout_guard": holdout_guard_res,
                "holdout_untouched": True,
                "clean_m1_bars_loaded": clean_m1_count,
                "clean_m5_bars_total": len(bars_m5),
                "total_clean_sessions_train_cpcv": split_info["total_clean_sessions"],
                "calibration_window": [split_info["calibration_sessions"][0], cal_end_day],
                "calibration_sessions_count": len(split_info["calibration_sessions"]),
                "internal_embargo_sessions": split_info["internal_embargo_sessions"],
                "internal_embargo_bars_m5": split_info["internal_embargo_bars_m5"],
                "evaluation_window": [eval_start_day, eval_end_day],
                "evaluation_sessions_count": len(split_info["evaluation_sessions"]),
                "atr_calibration": atr_cal,
                "signals_blocked_by_atr_filter": blocked_by_atr_count,
            },
            "lookahead_proof": {
                "variant_a_passed": bool(lookahead_a["passed"]),
                "variant_b_passed": bool(lookahead_b["passed"]),
                "strict_t_minus_1_causality": True,
            },
            "global_trial_ledger": {
                "global_n_before": int(global_before["global_n_trials"]),
                "global_n_after": int(global_after["global_n_trials"]),
                "delta_n_recorded": int(global_after["global_n_trials"]) - int(global_before["global_n_trials"]),
                "sharpe_history_count_before": int(global_before["sharpe_history_count"]),
                "sharpe_history_count_after": int(global_after["sharpe_history_count"]),
                "consolidation_sha256_after": global_after["consolidation_sha256"],
                "local_chain_valid": bool(chain_check["valid"]),
            },
            "family_iteration_budget": family_budget,
            "cost_governance": {
                "broker_used": broker_id,
                "inter_win_validated": win_cost_audit["inter_validated"],
                "rico_win_validated": win_cost_audit["rico_validated"],
                "wdo_status": f"{wdo_audit['wdo_decision']} (WDO.costs_validated = {wdo_audit['costs_validated']})",
            },
            "ab_comparison": {
                "variant_a_net_1x_brl": a_net_1x,
                "variant_b_net_1x_brl": b_net_1x,
                "delta_b_minus_a_1x_brl": round(b_net_1x - a_net_1x, 4),
                "variant_a_net_2x_brl": a_net_2x,
                "variant_b_net_2x_brl": b_net_2x,
                "delta_b_minus_a_2x_brl": round(b_net_2x - a_net_2x, 4),
                "variant_a_net_3x_brl": float(va["stress_1x_2x_3x"]["scenarios"]["3x"]["net_pnl_brl"]),
                "variant_b_net_3x_brl": float(vb["stress_1x_2x_3x"]["scenarios"]["3x"]["net_pnl_brl"]),
                "variant_a_trades": int(va["stress_1x_2x_3x"]["scenarios"]["1x"]["trades_count"]),
                "variant_b_trades": int(vb["stress_1x_2x_3x"]["scenarios"]["1x"]["trades_count"]),
            },
            "variants": variants_report,
            "ram_rss_mb": mem_end["rss_mb"],
            "ram_within_v31_budget": bool(mem_end["within_budget"]),
            "safety_locks": {
                "prumo_seed": 42,
                "pythonhashseed": 42,
                "fail_closed": True,
                "orders_enabled": False,
                "entry_permitted": False,
            },
        }
        if report_path is not None:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report
    finally:
        if prev_data_dir is None:
            os.environ.pop("PRUMO_DATA_DIR", None)
        else:
            os.environ["PRUMO_DATA_DIR"] = prev_data_dir
