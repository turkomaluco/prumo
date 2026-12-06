"""Monitoramento de Drift em Produção (Live/Paper vs. Baseline OOS).

Detecta degradação silenciosa de edge antes de virar prejuízo acumulado:
- Slippage realizado vs. slippage esperado no backtest
- Taxa de acerto (win rate) realizada vs. OOS esperada (teste binomial / z-score)
- Expectativa média realizada vs. OOS esperada
"""
from __future__ import annotations

import math
import statistics
from typing import Any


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
        }

    pnls = [float(t["net_pnl"]) for t in observed_trades if "net_pnl" in t and math.isfinite(float(t["net_pnl"]))]
    slips = [float(t["slippage_pts"]) for t in observed_trades if "slippage_pts" in t and math.isfinite(float(t["slippage_pts"]))]
    if len(pnls) < min_sample:
        raise ValueError("Trades observados sem net_pnl válido suficiente")

    obs_wr = sum(1 for p in pnls if p > 0) / len(pnls)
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
        "alerts": alerts,
        "recommendation": "PAUSAR_E_REVISAR" if drift else "MANTER_OBSERVACAO",
        "orders_enabled": False,
    }
