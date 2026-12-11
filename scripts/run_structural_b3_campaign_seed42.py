"""Campanha Científica 3 (Ciclo 10) — Rebalanceamento de Fechamento & Rolagem/Vencimento B3 (Parquet/DuckDB).

Cumpre integralmente o MANIFESTO PRUMO QUANT:
- Leitura exclusiva dos pregões limpos no Parquet particionado (`data/parquet_store/`) via DuckDB (<= 1 GB RAM).
- Pré-registro SHA-256 obrigatório com justificativa econômica causal explícita.
- Trial Ledger cumulativo sem reset (`PRIOR_WIN_TRIALS = 28`, `PRIOR_WDO_TRIALS = 4`).
- Estágio 1: Filtro rápido de sinal bruto (5, 15 e 60 min) + custos reais Inter + slippage 1x/2x/3x +
  zeragem compulsória B3 (18:10 WIN / 18:15 WDO) + daily stop R$ 75 + trava de 3 perdas seguidas.
- Estágio 2: DSR cumulativo, MinTRL dominante + piso OOS >= 30, CPCV >= 0,60, PBO < 0,40,
  concentração de lucro (`evaluate_profit_concentration`) e estabilidade paramétrica (`evaluate_parametric_stability`).
- Estágios 3–5: OOS cronológico 60/40, 4 dimensões de regime B3, Page-Hinkley/CUSUM e decisão determinística `AGUARDAR`.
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
PRIOR_WIN_TRIALS = 28  # 12 (Ciclo 3) + 16 (Ciclo 5) — nunca zeramos o Trial Ledger!
PRIOR_WDO_TRIALS = 4   # 4 (Ciclo 3)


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


def _run_family(
    *,
    bars: list[dict[str, Any]],
    bar_minutes: int,
    symbol: str,
    point_value_brl: float,
    cost_cfg: dict[str, Any],
    variants: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
    regimes: list[dict[str, str]],
    hypothesis_id: str,
    dataset_sha256: str,
    cumulative_offset: int,
    max_hold_bars: int,
) -> tuple[dict[str, Any], int]:
    all_sessions = sorted({str(b["timestamp"])[:10] for b in bars if len(str(b.get("timestamp", ""))) >= 10})
    split_idx = int(len(all_sessions) * 0.60)
    is_set = set(all_sessions[:split_idx])
    oos_sessions = all_sessions[split_idx:]
    oos_set = set(oos_sessions)

    spec_overrides = {
        "per_contract_fee": float(cost_cfg["per_contract_fee"]),
        "margin_per_contract": float(cost_cfg["margin_per_contract"]),
        "validated": bool(cost_cfg["validated"]),
    }

    variant_results: list[dict[str, Any]] = []
    daily_cols_oos: list[list[float]] = []

    for var_name, params, signals in variants:
        raw_h = research_ledger.evaluate_raw_signal_horizons(
            bars=bars,
            signals=signals,
            bar_minutes=bar_minutes,
            horizons_minutes=(5, 15, 60),
            point_value_brl=point_value_brl,
        )
        bt_1x = execution_model.run_unified_backtest(
            bars=bars,
            signals=signals,
            symbol=symbol,
            spec_overrides=spec_overrides,
            units=1,
            spread_ticks=1.0,
            max_hold_bars=max_hold_bars,
            force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL,
            max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
        )
        bt_2x = execution_model.run_unified_backtest(
            bars=bars,
            signals=signals,
            symbol=symbol,
            spec_overrides=spec_overrides,
            units=1,
            spread_ticks=2.0,
            max_hold_bars=max_hold_bars,
            force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL,
            max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
        )
        bt_3x = execution_model.run_unified_backtest(
            bars=bars,
            signals=signals,
            symbol=symbol,
            spec_overrides=spec_overrides,
            units=1,
            spread_ticks=3.0,
            max_hold_bars=max_hold_bars,
            force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL,
            max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
        )

        is_trades = [t for t in bt_1x["trades"] if str(t.get("entry_time", ""))[:10] in is_set]
        oos_trades = [t for t in bt_1x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]
        oos_2x = [t for t in bt_2x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]
        oos_3x = [t for t in bt_3x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]

        daily_cols_oos.append(_daily_returns(oos_trades, oos_sessions))
        variant_results.append({
            "name": var_name,
            "params": params,
            "raw_horizons": raw_h,
            "signals_count": len(signals),
            "is_trades_count": len(is_trades),
            "is_net_pnl_brl": round(sum(float(t["net_pnl"]) for t in is_trades), 2),
            "oos_trades_count": len(oos_trades),
            "oos_gross_pnl_brl": round(sum(float(t["gross_pnl"]) for t in oos_trades), 2),
            "oos_fees_brl": round(sum(float(t["fees"]) for t in oos_trades), 2),
            "oos_net_pnl_1x_brl": round(sum(float(t["net_pnl"]) for t in oos_trades), 2),
            "oos_net_pnl_2x_brl": round(sum(float(t["net_pnl"]) for t in oos_2x), 2),
            "oos_net_pnl_3x_brl": round(sum(float(t["net_pnl"]) for t in oos_3x), 2),
            "oos_trades": oos_trades,
            "is_trades": is_trades,
        })

    # Seleção do melhor candidato estritamente IN-SAMPLE (nunca espia OOS)
    best_idx = max(
        range(len(variant_results)),
        key=lambda i: (variant_results[i]["is_net_pnl_brl"], variant_results[i]["is_trades_count"]),
    )
    best = variant_results[best_idx]
    cumulative_n_trials = cumulative_offset + len(variant_results)

    # Estabilidade paramétrica sob vizinhança da grade pré-registrada (OOS líquido)
    neighbor_oos_nets = [float(v["oos_net_pnl_1x_brl"]) for v in variant_results]
    param_stab = validation.evaluate_parametric_stability(neighbor_oos_nets)

    oos_trade_returns = [float(t["net_pnl"]) / INITIAL_CAPITAL_BRL for t in best["oos_trades"]]
    profit_conc = validation.evaluate_profit_concentration(oos_trade_returns)

    t_rows = len(oos_sessions)
    returns_matrix = [[daily_cols_oos[m][t] for m in range(len(variant_results))] for t in range(t_rows)]
    best_oos_daily = daily_cols_oos[best_idx]

    val_suite = None
    if len(best_oos_daily) >= 12 and any(abs(x) > 1e-12 for x in best_oos_daily):
        val_suite = validation.full_validation_suite(
            best_oos_daily,
            n_trials=cumulative_n_trials,
            returns_matrix=returns_matrix if len(variant_results) >= 2 else None,
            neighbor_net_pnls=neighbor_oos_nets,
        )

    is_avg = (best["is_net_pnl_brl"] / best["is_trades_count"]) if best["is_trades_count"] else 0.0
    is_wr = (
        sum(1 for t in best["is_trades"] if float(t["net_pnl"]) > 0) / best["is_trades_count"]
        if best["is_trades_count"]
        else 0.5
    )
    drift_res = drift_monitor.evaluate_execution_drift(
        baseline={"expected_win_rate": is_wr, "expected_avg_pnl": is_avg, "expected_slippage_pts": 5.0 if symbol == "WIN" else 0.5},
        observed_trades=[
            {"net_pnl": float(t["net_pnl"]), "slippage_pts": float(t.get("slippage_in_pts", 5.0))}
            for t in best["oos_trades"]
        ],
        min_sample=10,
    )
    reg_breakdown = research_ledger.decompose_trades_by_regime(
        bars=bars, trades=best["oos_trades"], regimes=regimes, symbol=symbol
    )

    dsr_val = float(val_suite["dsr"]["dsr"]) if val_suite else 0.0
    cpcv_pos = float(val_suite["cpcv"]["positive_path_rate"]) if val_suite else 0.0
    pbo_val = float(val_suite["pbo"]["pbo"]) if (val_suite and val_suite.get("pbo")) else None
    min_trl_ok = bool(val_suite["min_trl"]["sufficient"]) if val_suite else False
    min_trl_n = val_suite["min_trl"]["min_trl"] if val_suite else None

    trial_record = research_ledger.record_trial({
        "hypothesis_id": hypothesis_id,
        "symbol": symbol,
        "seed": SEED,
        "parameters": {
            "selected_variant": best["name"],
            **best["params"],
            "grid_size": len(variant_results),
            "parametric_stability_passed": param_stab["passed"],
            "profit_concentration_passed": profit_conc["passed"],
        },
        "cumulative_n_trials": cumulative_n_trials,
        "gross_pnl_brl": best["oos_gross_pnl_brl"],
        "total_fees_brl": best["oos_fees_brl"],
        "net_pnl_brl": best["oos_net_pnl_1x_brl"],
        "stress_2x_net_pnl_brl": best["oos_net_pnl_2x_brl"],
        "stress_3x_net_pnl_brl": best["oos_net_pnl_3x_brl"],
        "oos_sample_n": best["oos_trades_count"],
        "dsr": dsr_val,
        "min_trl_required": min_trl_n,
        "min_trl_sufficient": min_trl_ok,
        "cpcv_positive_rate": cpcv_pos,
        "pbo": pbo_val,
        "costs_validated": bool(cost_cfg["validated"]),
        "edge_decay_detected": bool(drift_res["drift_detected"]),
        "regime_breakdown": reg_breakdown,
        "dataset_sha256": dataset_sha256,
        "git_commit": _git_head(),
        "notes": "Campanha Ciclo 10 sobre Parquet limpo (Fechamento/Rolagem B3 + Estabilidade Paramétrica).",
    })

    blockers = list(trial_record["blockers"])
    if not profit_conc["passed"]:
        blockers.append(f"Concentração de lucro reprovada ({profit_conc['reason']})")
    if not param_stab["passed"]:
        blockers.append(f"Estabilidade paramétrica reprovada ({param_stab['reason']}, pos_ratio={param_stab['positive_ratio']})")

    summary = {
        "hypothesis_id": hypothesis_id,
        "symbol": symbol,
        "bar_minutes": bar_minutes,
        "cumulative_n_trials": cumulative_n_trials,
        "costs_validated": bool(cost_cfg["validated"]),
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
            "dsr": dsr_val,
            "min_trl_required": min_trl_n,
            "min_trl_sufficient": min_trl_ok,
            "cpcv_positive_rate": cpcv_pos,
            "pbo": pbo_val,
            "profit_concentration": profit_conc,
            "parametric_stability": param_stab,
        },
        "stage3_regimes": reg_breakdown,
        "stage4_drift": {
            "drift_detected": bool(drift_res["drift_detected"]),
            "alerts": drift_res.get("alerts", []),
        },
        "stage5_verdict": {
            "verdict": "AGUARDAR" if blockers else trial_record["verdict"],
            "approved_for_paper": False if blockers else bool(trial_record["approved_for_paper"]),
            "approved_for_live": False,
            "orders_enabled": False,
            "blockers": blockers,
            "trial_id": trial_record["trial_id"],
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
    return summary, cumulative_n_trials


def main() -> int:
    os.environ["PYTHONHASHSEED"] = str(SEED)
    os.environ["PRUMO_SEED"] = str(SEED)
    random.seed(SEED)

    pq_root = ROOT / "data" / "parquet_store"
    campaign_db_dir = ROOT / "data" / "research_campaigns" / "campaign_20261211_structural_b3"
    campaign_db_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PRUMO_DATA_DIR"] = str(campaign_db_dir)
    research_ledger.initialize_research_ledger_storage()

    def _preregister(payload: dict[str, Any]) -> dict[str, Any]:
        existing = research_ledger.get_hypothesis(payload["hypothesis_id"])
        return existing if existing is not None else research_ledger.register_hypothesis(payload)

    # Leitura seletiva via DuckDB/Parquet apenas de pregões limpos (<= 1 GB RAM)
    win_1m = market_store.query_clean_bars(pq_root, "WIN")
    wdo_1m = market_store.query_clean_bars(pq_root, "WDO")
    win_manifest = json.loads((pq_root / "WIN" / "quality_manifest.json").read_text(encoding="utf-8"))
    wdo_manifest = json.loads((pq_root / "WDO" / "quality_manifest.json").read_text(encoding="utf-8"))

    win_5m = research_ledger.resample_ohlcv_by_session(win_1m, timeframe_minutes=5, symbol="WIN")
    wdo_5m = research_ledger.resample_ohlcv_by_session(wdo_1m, timeframe_minutes=5, symbol="WDO")
    win_5m_regimes = research_ledger.classify_bar_regimes(win_5m, symbol="WIN")
    wdo_5m_regimes = research_ledger.classify_bar_regimes(wdo_5m, symbol="WDO")

    win_cost = broker_costs.resolve_broker_costs(ROOT / "config", symbol="WIN", broker_id="inter")
    wdo_cost = broker_costs.resolve_broker_costs(ROOT / "config", symbol="WDO", broker_id="inter")

    results: list[dict[str, Any]] = []
    cum_win = PRIOR_WIN_TRIALS
    cum_wdo = PRIOR_WDO_TRIALS

    # --- Hipótese 1: WIN 5m Rebalanceamento de Fechamento Institucional (16:30-17:45 BRT) ---
    h1 = _preregister({
        "hypothesis_id": "hyp-win-closing-rebalance-5m-20261211",
        "symbol": "WIN",
        "signal_family": "CLOSING_AUCTION_REBALANCE_5M",
        "timeframe": "5m",
        "economic_rationale": (
            "Fundos de ações, ETFs e mesas de derivativos rebalanceiam exposição de fechamento entre 16:30 e 17:45 BRT "
            "antes do call de fechamento da B3; quando o deslocamento intradiário ultrapassa múltiplos de ATR com pico de volume, "
            "a absorção ou continuidade desse fluxo compulsório pode gerar assimetria curta antes da zeragem de 18:10."
        ),
        "expected_horizon_bars": 8,
        "pre_cost_edge_claim": "Retorno bruto >= 25 pts em 15-60 min na janela de fechamento",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_manifest["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"mode": ["reversion", "continuation"], "min_day_disp_atr": [1.8, 2.2, 2.6]},
    })
    h1_variants = []
    for mode in ("reversion", "continuation"):
        for disp in (1.8, 2.2, 2.6):
            sigs = informative_signals.generate_closing_rebalance_signals(
                win_5m, symbol="WIN", mode=mode, min_day_disp_atr=disp, vol_mult=1.15
            )
            h1_variants.append((f"close_{mode}_disp{disp}", {"mode": mode, "min_day_disp_atr": disp}, sigs))
    r1, cum_win = _run_family(
        bars=win_5m,
        bar_minutes=5,
        symbol="WIN",
        point_value_brl=0.20,
        cost_cfg=win_cost,
        variants=h1_variants,
        regimes=win_5m_regimes,
        hypothesis_id=h1["hypothesis_id"],
        dataset_sha256=win_manifest["dataset_sha256"],
        cumulative_offset=cum_win,
        max_hold_bars=12,
    )
    results.append(r1)

    # --- Hipótese 2: WIN 5m Janela de Rolagem/Vencimento B3 (NEAR_EXPIRY) ---
    h2 = _preregister({
        "hypothesis_id": "hyp-win-b3-rollover-expiry-5m-20261211",
        "symbol": "WIN",
        "signal_family": "B3_ROLLOVER_EXPIRY_WINDOW_5M",
        "timeframe": "5m",
        "economic_rationale": (
            "Na janela próxima ao vencimento bimestral oficial do WIN (quarta-feira mais próxima do dia 15 em meses pares), "
            "gestores institucionais rolam posições entre vencimentos na manhã líquida (09:30-12:30 BRT), criando pressão "
            "estrutural de liquidez mensurável em rompimentos com volume."
        ),
        "expected_horizon_bars": 10,
        "pre_cost_edge_claim": "Retorno bruto >= 30 pts em 15-60 min em dias de vencimento WIN",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_manifest["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"mode": ["momentum", "reversion"], "lookback": [5, 8]},
    })
    h2_variants = []
    for mode in ("momentum", "reversion"):
        for lb in (5, 8):
            sigs = informative_signals.generate_b3_rollover_window_signals(
                win_5m, symbol="WIN", mode=mode, lookback=lb, vol_mult=1.2
            )
            h2_variants.append((f"roll_win_{mode}_lb{lb}", {"mode": mode, "lookback": lb}, sigs))
    r2, cum_win = _run_family(
        bars=win_5m,
        bar_minutes=5,
        symbol="WIN",
        point_value_brl=0.20,
        cost_cfg=win_cost,
        variants=h2_variants,
        regimes=win_5m_regimes,
        hypothesis_id=h2["hypothesis_id"],
        dataset_sha256=win_manifest["dataset_sha256"],
        cumulative_offset=cum_win,
        max_hold_bars=18,
    )
    results.append(r2)

    # --- Hipótese 3: WDO 5m Rolagem Mensal B3 (1º dia útil — Controle Fail-Closed) ---
    h3 = _preregister({
        "hypothesis_id": "hyp-wdo-b3-rollover-failclosed-5m-20261211",
        "symbol": "WDO",
        "signal_family": "B3_WDO_ROLLOVER_EXPIRY_5M",
        "timeframe": "5m",
        "economic_rationale": (
            "No vencimento mensal oficial do WDO (1º dia útil do mês, PTAX/casado), bancos e tesourarias executam "
            "rolagem cambial concentrada na manhã; hipótese mantida como controle fail-closed enquanto costs_validated=false."
        ),
        "expected_horizon_bars": 10,
        "pre_cost_edge_claim": "Retorno bruto >= 3.0 pts em 15-60 min em dias de rolagem WDO (bloqueado fail-closed)",
        "cost_profile_broker": "inter",
        "dataset_sha256": wdo_manifest["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"mode": ["momentum", "reversion"], "lookback": [5, 8]},
    })
    h3_variants = []
    for mode in ("momentum", "reversion"):
        for lb in (5, 8):
            sigs = informative_signals.generate_b3_rollover_window_signals(
                wdo_5m, symbol="WDO", mode=mode, lookback=lb, vol_mult=1.2, stop_cap_pts=25.0
            )
            h3_variants.append((f"roll_wdo_{mode}_lb{lb}", {"mode": mode, "lookback": lb}, sigs))
    r3, cum_wdo = _run_family(
        bars=wdo_5m,
        bar_minutes=5,
        symbol="WDO",
        point_value_brl=10.0,
        cost_cfg=wdo_cost,
        variants=h3_variants,
        regimes=wdo_5m_regimes,
        hypothesis_id=h3["hypothesis_id"],
        dataset_sha256=wdo_manifest["dataset_sha256"],
        cumulative_offset=cum_wdo,
        max_hold_bars=18,
    )
    results.append(r3)

    report = {
        "campaign_id": "campaign_20261211_structural_b3_seed42",
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": SEED,
        "git_commit": _git_head(),
        "fail_closed": True,
        "orders_enabled": False,
        "prior_win_trials": PRIOR_WIN_TRIALS,
        "final_cumulative_win_trials": cum_win,
        "prior_wdo_trials": PRIOR_WDO_TRIALS,
        "final_cumulative_wdo_trials": cum_wdo,
        "global_decision": "AGUARDAR" if all(r["stage5_verdict"]["verdict"] == "AGUARDAR" for r in results) else "CANDIDATO_PAPER",
        "approved_for_paper_count": sum(1 for r in results if r["stage5_verdict"]["approved_for_paper"]),
        "approved_for_live_count": 0,
        "hypotheses_results": results,
    }
    out_path = ROOT / "data" / "campaign_20261211_structural_b3_seed42_report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"=== CAMPANHA CICLO 10 (FECHAMENTO & ROLAGEM B3 — SEED={SEED}) ===")
    print(f"WIN trials cumulativos: {PRIOR_WIN_TRIALS} -> {cum_win} | WDO: {PRIOR_WDO_TRIALS} -> {cum_wdo}")
    for r in results:
        fin = r["stage1_oos_financials"]
        st2 = r["stage2_statistics"]
        st5 = r["stage5_verdict"]
        print(
            f"- {r['hypothesis_id']} [{r['symbol']}] ({r['selected_in_sample_variant']}): "
            f"OOS n={fin['oos_trades_count']} | Net1x=R${fin['net_pnl_1x_brl']:.2f} | Net2x=R${fin['net_pnl_2x_brl']:.2f} | "
            f"DSR={st2['dsr']:.4f} | ConcOK={st2['profit_concentration']['passed']} | "
            f"StabOK={st2['parametric_stability']['passed']} | Veredito={st5['verdict']}"
        )
    print(f"Decisão global: {report['global_decision']} | Relatório: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
