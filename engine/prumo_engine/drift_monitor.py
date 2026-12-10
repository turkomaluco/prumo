"""Monitoramento de Drift em Produção (Live/Paper vs. Baseline OOS).

Detecta degradação silenciosa de edge antes de virar prejuízo acumulado:
- Slippage realizado vs. slippage esperado no backtest
- Taxa de acerto (win rate) realizada vs. OOS esperada (teste binomial / z-score)
- Expectativa média realizada vs. OOS esperada
- Detecção sequencial de edge decay via Page-Hinkley e CUSUM unilateral
"""
from __future__ import annotations

import math
import statistics
from typing import Any


def detect_sequential_edge_decay(
    pnls: list[float],
    expected_avg_pnl: float,
    delta: float | None = None,
    ph_threshold: float | None = None,
    cusum_k: float | None = None,
    cusum_h: float | None = None,
    min_observations: int = 10,
) -> dict[str, Any]:
    """Executa detecção sequencial de degradação de edge (Page-Hinkley + CUSUM unilateral).

    Ambos os detectores monitoram quedas persistentes na média do PnL líquido
    trade a trade sem depender de janelas fixas.
    """
    clean_pnls = [float(x) for x in pnls if math.isfinite(float(x))]
    n = len(clean_pnls)
    if n < min_observations:
        return {
            "decay_detected": False,
            "page_hinkley": {"triggered": False, "statistic": 0.0, "threshold": ph_threshold, "trigger_index": None},
            "cusum": {"triggered": False, "statistic": 0.0, "threshold": cusum_h, "trigger_index": None},
            "alerts": [],
        }

    ref_std = statistics.stdev(clean_pnls[:min_observations]) if min_observations >= 2 else 0.0
    if ref_std <= 1e-9:
        ref_std = statistics.stdev(clean_pnls) if n >= 2 else 1.0
    if ref_std <= 1e-9:
        ref_std = max(abs(expected_avg_pnl) * 0.25, 1.0)

    eff_delta = float(delta) if delta is not None else 0.05 * ref_std
    eff_ph_threshold = float(ph_threshold) if ph_threshold is not None else 4.0 * ref_std
    eff_cusum_k = float(cusum_k) if cusum_k is not None else 0.5 * ref_std
    eff_cusum_h = float(cusum_h) if cusum_h is not None else 4.0 * ref_std

    # 1. Page-Hinkley unilateral (queda na média acumulada)
    running_sum = 0.0
    m_t = 0.0
    max_m = 0.0
    max_ph = 0.0
    ph_trigger_idx: int | None = None
    for idx, x in enumerate(clean_pnls, start=1):
        running_sum += x
        mean_t = running_sum / idx
        m_t += (x - mean_t + eff_delta)
        if m_t > max_m:
            max_m = m_t
        ph_stat = max_m - m_t
        if ph_stat > max_ph:
            max_ph = ph_stat
        if idx >= min_observations and ph_stat > eff_ph_threshold and ph_trigger_idx is None:
            ph_trigger_idx = idx - 1

    # 2. CUSUM unilateral inferior (quedas abaixo de expected_avg_pnl - k)
    c_minus = 0.0
    max_cusum = 0.0
    cusum_trigger_idx: int | None = None
    for idx, x in enumerate(clean_pnls):
        c_minus = max(0.0, (expected_avg_pnl - eff_cusum_k) - x + c_minus)
        if c_minus > max_cusum:
            max_cusum = c_minus
        if (idx + 1) >= min_observations and c_minus > eff_cusum_h and cusum_trigger_idx is None:
            cusum_trigger_idx = idx

    ph_triggered = ph_trigger_idx is not None
    cusum_triggered = cusum_trigger_idx is not None
    alerts: list[str] = []
    if ph_triggered:
        alerts.append(
            f"Page-Hinkley detectou queda de regime no trade #{ph_trigger_idx} "
            f"(PH={max_ph:.2f} > {eff_ph_threshold:.2f})"
        )
    if cusum_triggered:
        alerts.append(
            f"CUSUM unilateral detectou degradação de expectativa no trade #{cusum_trigger_idx} "
            f"(C-={max_cusum:.2f} > {eff_cusum_h:.2f})"
        )

    return {
        "decay_detected": ph_triggered or cusum_triggered,
        "page_hinkley": {
            "triggered": ph_triggered,
            "statistic": round(max_ph, 4),
            "threshold": round(eff_ph_threshold, 4),
            "delta": round(eff_delta, 4),
            "trigger_index": ph_trigger_idx,
        },
        "cusum": {
            "triggered": cusum_triggered,
            "statistic": round(max_cusum, 4),
            "threshold": round(eff_cusum_h, 4),
            "k": round(eff_cusum_k, 4),
            "trigger_index": cusum_trigger_idx,
        },
        "alerts": alerts,
    }


def evaluate_execution_drift(
    baseline: dict[str, Any],
    observed_trades: list[dict[str, Any]],
    min_sample: int = 15,
) -> dict[str, Any]:
    """Compara trades recentes (paper/live) contra métricas aprovadas na validação OOS.

    baseline: {expected_win_rate, expected_avg_pnl, expected_slippage_pts}
    observed_trades: lista de {net_pnl, slippage_pts?}
    """
    if not isinstance(baseline, dict):
        raise ValueError("baseline deve ser objeto")
    exp_wr = float(baseline.get("expected_win_rate", 0.5))
    exp_pnl = float(baseline.get("expected_avg_pnl", 0.0))
    exp_slip = float(baseline.get("expected_slippage_pts", 0.0))
    if not (0.0 < exp_wr < 1.0) or not math.isfinite(exp_pnl) or not math.isfinite(exp_slip) or exp_slip < 0:
        raise ValueError("Parâmetros de baseline inválidos")

    n = len(observed_trades)
    if n < min_sample:
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "drift_detected": False,
            "sample_size": n,
            "min_sample": min_sample,
            "alerts": [],
            "recommendation": "AGUARDAR_AMOSTRA",
            "orders_enabled": False,
        }

    pnls = [float(t["net_pnl"]) for t in observed_trades if "net_pnl" in t and math.isfinite(float(t["net_pnl"]))]
    slips = [float(t["slippage_pts"]) for t in observed_trades if "slippage_pts" in t and math.isfinite(float(t["slippage_pts"]))]
    if len(pnls) < min_sample:
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "drift_detected": False,
            "sample_size": len(pnls),
            "min_sample": min_sample,
            "alerts": [],
            "recommendation": "AGUARDAR_AMOSTRA",
            "orders_enabled": False,
        }

    wins = sum(1 for p in pnls if p > 0)
    obs_wr = wins / len(pnls)
    obs_avg_pnl = statistics.fmean(pnls)
    obs_std_pnl = statistics.stdev(pnls) if len(pnls) >= 2 else 0.0
    obs_avg_slip = statistics.fmean(slips) if slips else 0.0

    alerts: list[str] = []

    # 1. Queda estatisticamente relevante no Win Rate (z <= -1.96)
    wr_se = math.sqrt((exp_wr * (1.0 - exp_wr)) / len(pnls))
    wr_z = (obs_wr - exp_wr) / max(1e-9, wr_se)
    if wr_z <= -1.96:
        alerts.append(f"Drift de taxa de acerto: observado {obs_wr*100:.1f}% vs esperado {exp_wr*100:.1f}% (z={wr_z:.2f})")

    # 2. Degradação na expectativa média (z <= -1.96)
    if obs_std_pnl > 1e-9:
        pnl_se = obs_std_pnl / math.sqrt(len(pnls))
        pnl_z = (obs_avg_pnl - exp_pnl) / pnl_se
        if pnl_z <= -1.96:
            alerts.append(f"Drift de expectativa líquida: R$ {obs_avg_pnl:.2f} vs esperado R$ {exp_pnl:.2f} (z={pnl_z:.2f})")
    else:
        pnl_z = 0.0

    # 3. Slippage realizado 50% acima do modelado
    if slips and exp_slip > 0 and obs_avg_slip > exp_slip * 1.5:
        alerts.append(f"Slippage acima do modelo: {obs_avg_slip:.2f} pts vs {exp_slip:.2f} pts esperados")

    # 4. Detecção sequencial de edge decay (Page-Hinkley + CUSUM unilateral)
    sequential = detect_sequential_edge_decay(
        pnls=pnls,
        expected_avg_pnl=exp_pnl,
        min_observations=min(10, min_sample),
    )
    alerts.extend(sequential["alerts"])

    drift = len(alerts) > 0
    return {
        "status": "DRIFT_ALERT" if drift else "NOMINAL",
        "drift_detected": drift,
        "sample_size": len(pnls),
        "observed": {
            "win_rate": round(obs_wr, 4),
            "avg_net_pnl": round(obs_avg_pnl, 4),
            "avg_slippage_pts": round(obs_avg_slip, 4),
        },
        "baseline": {
            "expected_win_rate": exp_wr,
            "expected_avg_pnl": exp_pnl,
            "expected_slippage_pts": exp_slip,
        },
        "z_scores": {
            "win_rate_z": round(wr_z, 4),
            "expectancy_z": round(pnl_z, 4),
        },
        "sequential_decay": sequential,
        "alerts": alerts,
        "recommendation": "PAUSAR_E_REVISAR" if drift else "MANTER_OBSERVACAO",
        "orders_enabled": False,
    }