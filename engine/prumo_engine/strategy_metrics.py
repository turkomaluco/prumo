"""Relatório Padronizado das 20 Métricas Obrigatórias por Estratégia (Manifesto v3.1, Seção 4.1).

Calcula exclusivamente no núcleo Python todas as 20 métricas padronizadas exigidas:
1. Expectativa líquida por operação        11. Sortino Ratio
2. Resultado líquido acumulado             12. Distribuição dos retornos (assimetria e curtose)
3. Taxa de acerto                          13. Intervalos de confiança (IC 95% bootstrap em blocos)
4. Ganho médio                             14. Número de operações
5. Perda média                             15. Tempo de exposição
6. Profit Factor líquido                   16. Custos totais
7. Drawdown máximo                         17. Sensibilidade ao slippage (+25% custo/slippage)
8. Drawdown médio                          18. Desempenho por período e regime
9. Sequência máxima de perdas              19. Capacidade estimada de execução
10. Sharpe Ratio                           20. Risco de deterioração (Drift Monitor)

Nenhuma métrica isolada autoriza promoção (`orders_enabled = False`, `fail_closed = True`).
"""
from __future__ import annotations

import math
from typing import Any

from .validation import block_bootstrap_expectancy_ci95, return_moments


def compute_20_mandatory_metrics(
    trades: list[dict[str, Any]],
    *,
    initial_capital_brl: float = 1000.0,
    total_bars_observed: int = 0,
    regime_breakdown: dict[str, Any] | None = None,
    drift_report: dict[str, Any] | None = None,
    avg_market_bar_volume: float = 0.0,
    max_volume_participation_pct: float = 5.0,
    seed: int = 42,
) -> dict[str, Any]:
    """Gera o contrato padronizado v3.1 com todas as 20 métricas obrigatórias."""
    n = len(trades)
    net_pnls = [float(t.get("net_pnl", 0.0)) for t in trades]
    fees = [float(t.get("fees", 0.0)) for t in trades]
    gross_pnls = [float(t.get("gross_pnl", p + f)) for t, p, f in zip(trades, net_pnls, fees)]
    bars_held = [max(1, int(t.get("bars_held", int(t.get("exit_index", 0)) - int(t.get("entry_index", 0)) + 1))) for t in trades]

    # 1-6: Expectativa, acumulado, acerto, ganho médio, perda média, PF líquido
    cumulative_net = sum(net_pnls)
    expectancy = (cumulative_net / n) if n > 0 else 0.0
    wins = [p for p in net_pnls if p > 0]
    losses = [p for p in net_pnls if p <= 0]
    win_rate = (len(wins) / n) if n > 0 else 0.0
    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(losses) / len(losses)) if losses else 0.0
    sum_wins = sum(wins)
    sum_losses_abs = abs(sum(losses))
    profit_factor = (sum_wins / sum_losses_abs) if sum_losses_abs > 1e-12 else (99.0 if sum_wins > 0 else 0.0)

    # 7-9: Drawdown máximo, drawdown médio e sequência máxima de perdas
    equity = float(initial_capital_brl)
    peak = equity
    dd_brl_list: list[float] = []
    dd_pct_list: list[float] = []
    max_dd_brl = 0.0
    max_dd_pct = 0.0
    cur_streak = 0
    max_loss_streak = 0
    for p in net_pnls:
        equity += p
        if equity > peak:
            peak = equity
        dd_brl = max(0.0, peak - equity)
        dd_pct = (dd_brl / peak) * 100.0 if peak > 0 else 0.0
        dd_brl_list.append(dd_brl)
        dd_pct_list.append(dd_pct)
        if dd_brl > max_dd_brl:
            max_dd_brl = dd_brl
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
        if p <= 0:
            cur_streak += 1
            if cur_streak > max_loss_streak:
                max_loss_streak = cur_streak
        else:
            cur_streak = 0
    avg_dd_brl = (sum(dd_brl_list) / len(dd_brl_list)) if dd_brl_list else 0.0
    avg_dd_pct = (sum(dd_pct_list) / len(dd_pct_list)) if dd_pct_list else 0.0

    # 10-12: Sharpe, Sortino, assimetria e curtose
    rets = [p / max(1.0, initial_capital_brl) for p in net_pnls]
    if len(rets) >= 3:
        mom = return_moments(rets)
        sharpe = float(mom["sharpe"])
        skew = float(mom["skew"])
        kurt = float(mom["kurtosis"])
        mean_r = float(mom["mean"])
        downside_sq = sum(r * r for r in rets if r < 0.0) / len(rets)
        downside_dev = math.sqrt(downside_sq)
        sortino = (mean_r / downside_dev) if downside_dev > 1e-12 else 0.0
    else:
        sharpe, sortino, skew, kurt = 0.0, 0.0, 0.0, 3.0

    # 13: Intervalos de confiança 95% (bootstrap em blocos determinístico seed=42)
    ci95 = block_bootstrap_expectancy_ci95(net_pnls, block_size=5, n_iterations=1000, seed=seed)

    # 14-16: Número de operações, tempo de exposição e custos totais
    total_bars_in_mkt = sum(bars_held)
    exposure_ratio = (
        min(1.0, total_bars_in_mkt / total_bars_observed)
        if total_bars_observed > 0
        else (1.0 if n > 0 else 0.0)
    )
    avg_bars_held = (total_bars_in_mkt / n) if n > 0 else 0.0
    # Custo implícito total = taxas explícitas + atrito de slippage estimado (diferença bruto - líquido)
    total_fees_brl = sum(fees)
    total_implicit_friction_brl = sum(max(0.0, g - p) for g, p in zip(gross_pnls, net_pnls))
    total_costs_brl = max(total_fees_brl, total_implicit_friction_brl)

    # 17: Sensibilidade ao slippage (+25% sobre custos e slippage totais — v3.1 Seção 8)
    extra_25pct_cost = total_costs_brl * 0.25
    net_after_plus_25pct = cumulative_net - extra_25pct_cost

    # 18: Desempenho por período e regime
    by_month: dict[str, dict[str, Any]] = {}
    for t, p in zip(trades, net_pnls):
        ym = str(t.get("entry_time", ""))[:7] or "unknown"
        bucket = by_month.setdefault(ym, {"trades": 0, "net_pnl_brl": 0.0})
        bucket["trades"] += 1
        bucket["net_pnl_brl"] = round(bucket["net_pnl_brl"] + p, 2)

    # 19: Capacidade estimada de execução (contratos sem exceder participação máxima no volume médio)
    if avg_market_bar_volume > 0:
        est_capacity_contracts = max(1, int(math.floor(avg_market_bar_volume * (max_volume_participation_pct / 100.0))))
    else:
        est_capacity_contracts = 1

    # 20: Risco de deterioração (Drift Monitor)
    d_rep = drift_report or {}
    deterioration = {
        "stability_state": d_rep.get("stability_state", "NORMAL" if not d_rep.get("drift_detected") else "SUSPENSO"),
        "drift_detected": bool(d_rep.get("drift_detected", False)),
        "auto_suspend": bool(d_rep.get("auto_suspend", False)),
        "alerts_count": len(d_rep.get("alerts") or []),
    }

    return {
        "schema": "prumo-20-metrics-v3.1",
        "seed": seed,
        "orders_enabled": False,
        "fail_closed": True,
        "metrics": {
            "01_net_expectancy_per_trade_brl": round(expectancy, 4),
            "02_cumulative_net_pnl_brl": round(cumulative_net, 2),
            "03_win_rate": round(win_rate, 4),
            "04_avg_win_brl": round(avg_win, 2),
            "05_avg_loss_brl": round(avg_loss, 2),
            "06_net_profit_factor": round(profit_factor, 4),
            "07_max_drawdown": {"brl": round(max_dd_brl, 2), "pct": round(max_dd_pct, 4)},
            "08_avg_drawdown": {"brl": round(avg_dd_brl, 2), "pct": round(avg_dd_pct, 4)},
            "09_max_consecutive_losses": int(max_loss_streak),
            "10_sharpe_ratio": round(sharpe, 4),
            "11_sortino_ratio": round(sortino, 4),
            "12_return_distribution": {"skewness": round(skew, 4), "kurtosis": round(kurt, 4)},
            "13_confidence_intervals_95": ci95,
            "14_trades_count": n,
            "15_exposure_time": {
                "exposure_ratio": round(exposure_ratio, 4),
                "total_bars_in_market": total_bars_in_mkt,
                "avg_bars_held": round(avg_bars_held, 2),
            },
            "16_total_costs_brl": round(total_costs_brl, 2),
            "17_slippage_sensitivity_plus_25pct": {
                "extra_cost_25pct_brl": round(extra_25pct_cost, 2),
                "net_pnl_after_25pct_stress_brl": round(net_after_plus_25pct, 2),
                "profitable_after_25pct_stress": net_after_plus_25pct > 0.0 and n > 0,
            },
            "18_performance_by_period_and_regime": {
                "by_month": by_month,
                "by_regime": regime_breakdown or {},
            },
            "19_estimated_execution_capacity_contracts": est_capacity_contracts,
            "20_deterioration_risk": deterioration,
        },
    }
