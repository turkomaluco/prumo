"""Campanha Científica 4 (Ciclo 24) — Teste Pré-Registrado do Momentum Intradiário 60m no WIN (`seed = 42`).

Origem científica: O diagnóstico empírico de Estágio 1 (Ciclo 23) sobre 97.204 barras limpas de 1m do WIN
detectou autocorrelação positiva estatisticamente expressiva no horizonte de 60 minutos (`r = +0,04202`,
`t = +11,628`, `0,889x` fricção B3). Esta campanha pré-registra uma única hipótese econômica (grade 2×2
restrita, `PRIOR_WIN_TRIALS = 38 -> 42`) e submete-a rigorosamente aos 5 Estágios do Manifesto — incluindo
penalidade de latência (`150 ms`), estresse 1x/2x/3x, zeragem compulsória B3 (`18:10`), DSR cumulativo
(`n_trials = 42`), MinTRL, CPCV, PBO, concentração de lucro, estabilidade paramétrica e Page-Hinkley/CUSUM.
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import (
    broker_costs,
    drift_monitor,
    execution_model,
    informative_signals,
    market_store,
    research_ledger,
    validation,
)

SEED = 42
INITIAL_CAPITAL_BRL = 1000.0
DAILY_MAX_LOSS_BRL = 75.0
MAX_CONSECUTIVE_LOSSES_DAY = 3
PRIOR_WIN_TRIALS = 38  # 12 (C3) + 16 (C5) + 10 (C10) — Trial Ledger cumulativo sem reset!


def _git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return "unknown"


def _daily_returns(trades: list[dict[str, Any]], sessions: list[str]) -> list[float]:
    pnl_by_day: dict[str, float] = {d: 0.0 for d in sessions}
    for tr in trades:
        day = str(tr.get("entry_time", ""))[:10]
        if day in pnl_by_day:
            pnl_by_day[day] += float(tr.get("net_pnl", 0.0))
    return [round(pnl_by_day[d] / INITIAL_CAPITAL_BRL, 8) for d in sessions]


def main() -> int:
    os.environ["PYTHONHASHSEED"] = str(SEED)
    os.environ["PRUMO_SEED"] = str(SEED)
    random.seed(SEED)

    pq_root = ROOT / "data" / "parquet_store"
    campaign_db_dir = ROOT / "data" / "research_campaigns" / "campaign_20261211_win60m_momentum"
    campaign_db_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PRUMO_DATA_DIR"] = str(campaign_db_dir)
    research_ledger.initialize_research_ledger_storage()

    win_1m = market_store.query_clean_bars(pq_root, "WIN")
    win_manifest = json.loads((pq_root / "WIN" / "quality_manifest.json").read_text(encoding="utf-8"))
    win_15m = research_ledger.resample_ohlcv_by_session(win_1m, timeframe_minutes=15, symbol="WIN")
    win_regimes = research_ledger.classify_bar_regimes(win_15m, symbol="WIN")
    win_cost = broker_costs.resolve_broker_costs(ROOT / "config", symbol="WIN", broker_id="inter")

    hyp_id = "hyp-win-60m-intraday-momentum-15m-20261211"
    existing = research_ledger.get_hypothesis(hyp_id)
    hyp = existing if existing is not None else research_ledger.register_hypothesis({
        "hypothesis_id": hyp_id,
        "symbol": "WIN",
        "signal_family": "INTRADAY_60M_INSTITUTIONAL_MOMENTUM",
        "timeframe": "15m",
        "economic_rationale": (
            "Ordens institucionais de grande porte no Ibovespa/WIN são fatiadas via VWAP/TWAP ao longo de "
            "janelas de 1 a 3 horas entre 10:00 e 15:30 BRT, gerando persistência direcional observada no "
            "diagnóstico empírico de Estágio 1 (autocorrelação 60m r=+0,042, t=+11,63)."
        ),
        "expected_horizon_bars": 8,
        "pre_cost_edge_claim": "Retorno bruto >= 25 pts em 60 min superando fricção mínima de 13 pts",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_manifest["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"min_move_atr": [1.0, 1.4], "payoff_r": [1.8, 2.4]},
    })

    all_sessions = sorted({str(b["timestamp"])[:10] for b in win_15m if len(str(b.get("timestamp", ""))) >= 10})
    split_idx = int(len(all_sessions) * 0.60)
    is_set = set(all_sessions[:split_idx])
    oos_sessions = all_sessions[split_idx:]
    oos_set = set(oos_sessions)

    spec_overrides = {
        "per_contract_fee": float(win_cost["per_contract_fee"]),
        "margin_per_contract": float(win_cost["margin_per_contract"]),
        "validated": bool(win_cost["validated"]),
    }

    variant_results: list[dict[str, Any]] = []
    daily_cols_oos: list[list[float]] = []

    for min_move in (1.0, 1.4):
        for payoff in (1.8, 2.4):
            vname = f"mom60m_atr{min_move}_r{payoff}"
            sigs = informative_signals.generate_intraday_60m_momentum_signals(
                win_15m, min_move_atr=min_move, payoff_r=payoff
            )
            raw_h = research_ledger.evaluate_raw_signal_horizons(
                bars=win_15m, signals=sigs, bar_minutes=15, horizons_minutes=(15, 60), point_value_brl=0.20
            )
            bt_1x = execution_model.run_unified_backtest(
                bars=win_15m, signals=sigs, symbol="WIN", spec_overrides=spec_overrides,
                units=1, spread_ticks=1.0, max_hold_bars=12, force_intraday_flat=True,
                daily_max_loss_brl=DAILY_MAX_LOSS_BRL, max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
                latency_ms=150.0,
            )
            bt_2x = execution_model.run_unified_backtest(
                bars=win_15m, signals=sigs, symbol="WIN", spec_overrides=spec_overrides,
                units=1, spread_ticks=2.0, max_hold_bars=12, force_intraday_flat=True,
                daily_max_loss_brl=DAILY_MAX_LOSS_BRL, max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
                latency_ms=150.0,
            )
            bt_3x = execution_model.run_unified_backtest(
                bars=win_15m, signals=sigs, symbol="WIN", spec_overrides=spec_overrides,
                units=1, spread_ticks=3.0, max_hold_bars=12, force_intraday_flat=True,
                daily_max_loss_brl=DAILY_MAX_LOSS_BRL, max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
                latency_ms=150.0,
            )

            is_trades = [t for t in bt_1x["trades"] if str(t.get("entry_time", ""))[:10] in is_set]
            oos_trades = [t for t in bt_1x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]
            oos_2x = [t for t in bt_2x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]
            oos_3x = [t for t in bt_3x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]

            daily_cols_oos.append(_daily_returns(oos_trades, oos_sessions))
            variant_results.append({
                "name": vname,
                "params": {"min_move_atr": min_move, "payoff_r": payoff, "latency_ms": 150.0},
                "raw_horizons": raw_h,
                "signals_count": len(sigs),
                "is_trades_count": len(is_trades),
                "is_net_pnl_brl": round(sum(float(t["net_pnl"]) for t in is_trades), 2),
                "oos_trades_count": len(oos_trades),
                "oos_gross_pnl_brl": round(sum(float(t["gross_pnl"]) for t in oos_trades), 2),
                "oos_fees_brl": round(sum(float(t["fees"]) for t in oos_trades), 2),
                "oos_net_pnl_1x_brl": round(sum(float(t["net_pnl"]) for t in oos_trades), 2),
                "oos_net_pnl_2x_brl": round(sum(float(t["net_pnl"]) for t in oos_2x), 2),
                "oos_net_pnl_3x_brl": round(sum(float(t["net_pnl"]) for t in oos_3x), 2),
                "is_trades": is_trades,
                "oos_trades": oos_trades,
            })

    best_idx = max(range(len(variant_results)), key=lambda i: (variant_results[i]["is_net_pnl_brl"], variant_results[i]["is_trades_count"]))
    best = variant_results[best_idx]
    cum_trials = PRIOR_WIN_TRIALS + len(variant_results)

    neighbor_nets = [float(v["oos_net_pnl_1x_brl"]) for v in variant_results]
    param_stab = validation.evaluate_parametric_stability(neighbor_nets)
    profit_conc = validation.evaluate_profit_concentration([float(t["net_pnl"]) / INITIAL_CAPITAL_BRL for t in best["oos_trades"]])

    t_rows = len(oos_sessions)
    returns_matrix = [[daily_cols_oos[m][t] for m in range(len(variant_results))] for t in range(t_rows)]
    val_suite = validation.full_validation_suite(
        daily_cols_oos[best_idx],
        n_trials=cum_trials,
        returns_matrix=returns_matrix,
        neighbor_net_pnls=neighbor_nets,
    )

    is_avg = (best["is_net_pnl_brl"] / best["is_trades_count"]) if best["is_trades_count"] else 0.0
    is_wr = (sum(1 for t in best["is_trades"] if float(t["net_pnl"]) > 0) / best["is_trades_count"]) if best["is_trades_count"] else 0.5
    drift_res = drift_monitor.evaluate_execution_drift(
        baseline={"expected_win_rate": is_wr, "expected_avg_pnl": is_avg, "expected_slippage_pts": 5.0},
        observed_trades=[{"net_pnl": float(t["net_pnl"]), "slippage_pts": float(t.get("slippage_in_pts", 5.0))} for t in best["oos_trades"]],
        min_sample=10,
    )
    reg_breakdown = research_ledger.decompose_trades_by_regime(bars=win_15m, trades=best["oos_trades"], regimes=win_regimes, symbol="WIN")

    trial = research_ledger.record_trial({
        "hypothesis_id": hyp["hypothesis_id"],
        "symbol": "WIN",
        "seed": SEED,
        "params": best["params"],
        "cumulative_n_trials": cum_trials,
        "gross_pnl_brl": best["oos_gross_pnl_brl"],
        "total_fees_brl": best["oos_fees_brl"],
        "net_pnl_brl": best["oos_net_pnl_1x_brl"],
        "stress_2x_net_pnl_brl": best["oos_net_pnl_2x_brl"],
        "trades_count": best["oos_trades_count"],
        "oos_sample_n": best["oos_trades_count"],
        "dsr": float(val_suite["dsr"]["dsr"]),
        "min_trl": val_suite["min_trl"]["min_trl"],
        "min_trl_sufficient": bool(val_suite["min_trl"]["sufficient"]),
        "cpcv_positive_rate": float(val_suite["cpcv"]["positive_path_rate"]),
        "pbo": float(val_suite["pbo"]["pbo"]) if val_suite.get("pbo") else None,
        "costs_validated": bool(win_cost["validated"]),
        "edge_decay_detected": bool(drift_res["drift_detected"]),
        "regime_breakdown": reg_breakdown,
        "dataset_sha256": win_manifest["dataset_sha256"],
    })
    chain_ok = research_ledger.verify_ledger_chain()

    blockers = list(trial["blockers"])
    if not profit_conc["passed"]:
        blockers.append(f"Concentração de lucro reprovada ({profit_conc['reason']})")
    if not param_stab["passed"]:
        blockers.append(f"Estabilidade paramétrica reprovada ({param_stab['reason']}, pos_ratio={param_stab['positive_ratio']})")

    report = {
        "campaign_id": "campaign_20261211_win60m_momentum_seed42",
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": SEED,
        "git_commit": _git_head(),
        "prior_win_trials": PRIOR_WIN_TRIALS,
        "final_cumulative_win_trials": cum_trials,
        "ledger_chain_valid": chain_ok["valid"],
        "selected_in_sample_variant": best["name"],
        "stage1_raw_horizons": best["raw_horizons"],
        "stage1_oos_financials": {
            "oos_trades_count": best["oos_trades_count"],
            "gross_pnl_brl": best["oos_gross_pnl_brl"],
            "fees_brl": best["oos_fees_brl"],
            "net_pnl_1x_brl": best["oos_net_pnl_1x_brl"],
            "net_pnl_2x_brl": best["oos_net_pnl_2x_brl"],
            "net_pnl_3x_brl": best["oos_net_pnl_3x_brl"],
        },
        "stage2_statistics": {
            "dsr": val_suite["dsr"]["dsr"],
            "min_trl_required": val_suite["min_trl"]["min_trl"],
            "min_trl_sufficient": val_suite["min_trl"]["sufficient"],
            "cpcv_positive_rate": val_suite["cpcv"]["positive_path_rate"],
            "pbo": val_suite["pbo"]["pbo"] if val_suite.get("pbo") else None,
            "profit_concentration": profit_conc,
            "parametric_stability": param_stab,
        },
        "stage3_regimes": reg_breakdown,
        "stage4_drift": {"drift_detected": drift_res["drift_detected"], "alerts": drift_res.get("alerts", [])},
        "stage5_verdict": {
            "verdict": "AGUARDAR" if blockers else trial["verdict"],
            "approved_for_paper": False if blockers else bool(trial["approved_for_paper"]),
            "approved_for_live": False,
            "orders_enabled": False,
            "blockers": blockers,
            "trial_id": trial["trial_id"],
            "trial_chain_hash": trial["chain_hash"],
        },
        "variants_overview": [
            {
                "name": v["name"],
                "signals_count": v["signals_count"],
                "is_net_pnl_brl": v["is_net_pnl_brl"],
                "oos_trades_count": v["oos_trades_count"],
                "oos_net_pnl_1x_brl": v["oos_net_pnl_1x_brl"],
                "oos_net_pnl_2x_brl": v["oos_net_pnl_2x_brl"],
            }
            for v in variant_results
        ],
    }

    out = ROOT / "data" / "campaign_20261211_win60m_momentum_seed42_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"=== CAMPANHA CICLO 24 (WIN 60M MOMENTUM — TRIALS {PRIOR_WIN_TRIALS} -> {cum_trials}) ===")
    print(
        f"Candidato IS: {best['name']} | OOS n={best['oos_trades_count']} | "
        f"Net1x(lat150ms)=R${best['oos_net_pnl_1x_brl']:.2f} | Net2x=R${best['oos_net_pnl_2x_brl']:.2f} | "
        f"DSR={val_suite['dsr']['dsr']:.4f} | CPCV+={val_suite['cpcv']['positive_path_rate']:.4f} | "
        f"PBO={val_suite['pbo']['pbo']} | ConcOK={profit_conc['passed']} | StabOK={param_stab['passed']} | "
        f"ChainOK={chain_ok['valid']} | Veredito={report['stage5_verdict']['verdict']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
