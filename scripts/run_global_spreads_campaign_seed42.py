"""Campanha Científica 5 (Ciclo 40) — Spreads Intermercado Reais com Ativos Globais (`seed = 42`).

Aplica estritamente as Seções 3, 4 e 5 do MANIFESTO PRUMO QUANT sobre dados reais imutáveis:
- Alvos B3: `data/parquet_store/{WIN,WDO}` (173 pregões limpos WIN, 175 pregões limpos WDO, `2026-03-20..2026-12-04`)
- Referências globais gratuitas (`data/global_ref/`, coletadas no Ciclo 39 com SHA-256):
  - `ES_F_60m.csv` (E-mini S&P 500 Futures, 23h/dia, barras `:00` BRT)
  - `DXY_60m.csv` (US Dollar Index, 23h/dia, barras `:00` BRT)
  - `USDBRL_60m.csv` (Spot USD/BRL, barras `:00` BRT)
- Causalidade temporal estrita (ZERO look-ahead):
  - Nas hipóteses 60m, o sinal na barra `i` (ex.: `10:00` BRT = fechamento às `11:00`) usa apenas
    barras globais de mesmo fechamento `<= 11:00`, e a execução ocorre somente na barra seguinte `i+1`
    com latência (`150 ms`) e slippage 1x/2x/3x.
  - Na hipótese overnight (`H4`), o retorno global `ES_F - DXY` é medido estritamente até a barra
    `07:00` BRT (fechada às `08:00` BRT, 1 hora ANTES da abertura B3 às `09:00` BRT).
- Trial Ledger cumulativo sem reset: `PRIOR_WIN_TRIALS = 42 -> 50`, `PRIOR_WDO_TRIALS = 8 -> 12`.
- Travas invioláveis: `seed=42`, `fail_closed=true`, `orders_enabled=false`, `WDO` bloqueado (`costs_validated=false`).
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import random
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

os.environ["PYTHONHASHSEED"] = "42"
os.environ["PRUMO_SEED"] = "42"
os.environ["PRUMO_FAIL_CLOSED"] = "true"
os.environ["PRUMO_ORDERS_ENABLED"] = "false"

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
PRIOR_WIN_TRIALS = 42  # 12 (C3) + 16 (C5) + 10 (C10) + 4 (C24) — Trial Ledger cumulativo
PRIOR_WDO_TRIALS = 8   # 4 (C3) + 4 (C10) — controles fail-closed cumulativos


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


def _load_global_csv(fname: str) -> tuple[list[dict[str, Any]], str]:
    path = ROOT / "data" / "global_ref" / fname
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    bars: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            bars.append({
                "timestamp": row["timestamp_brt"],
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row["volume"]),
            })
    return bars, digest


def _daily_returns(trades: list[dict[str, Any]], sessions: list[str]) -> list[float]:
    pnl_by_day: dict[str, float] = {d: 0.0 for d in sessions}
    for tr in trades:
        day = str(tr.get("entry_time", ""))[:10]
        if day in pnl_by_day:
            pnl_by_day[day] += float(tr.get("net_pnl", 0.0))
    return [round(pnl_by_day[d] / INITIAL_CAPITAL_BRL, 8) for d in sessions]


def generate_overnight_global_open_signals(
    win_15m: list[dict[str, Any]],
    esf_60m: list[dict[str, Any]],
    dxy_60m: list[dict[str, Any]],
    *,
    min_z: float = 1.0,
    stop_atr: float = 1.5,
    payoff_r: float = 1.8,
) -> list[dict[str, Any]]:
    """Hipótese H4: Choque global overnight (18:00 D-1 até 08:00 D, fechado 1h ANTES da B3 abrir)
    versus reação da primeira barra 15m do WIN (09:00-09:15 BRT). 100% causal, zero look-ahead.
    """
    esf_by_day: dict[str, dict[str, float]] = {}
    for b in esf_60m:
        day = b["timestamp"][:10]
        hh = b["timestamp"][11:16]
        esf_by_day.setdefault(day, {})[hh] = b["close"]

    dxy_by_day: dict[str, dict[str, float]] = {}
    for b in dxy_60m:
        day = b["timestamp"][:10]
        hh = b["timestamp"][11:16]
        dxy_by_day.setdefault(day, {})[hh] = b["close"]

    # Agrupa barras 15m do WIN por pregão
    sessions: list[str] = []
    day_bars: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for idx, b in enumerate(win_15m):
        d = str(b["timestamp"])[:10]
        if d not in day_bars:
            sessions.append(d)
            day_bars[d] = []
        day_bars[d].append((idx, b))

    # Calcula ATR causal em 15m
    trs = [0.0]
    for i in range(1, len(win_15m)):
        hi, lo, pc = float(win_15m[i]["high"]), float(win_15m[i]["low"]), float(win_15m[i - 1]["close"])
        trs.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))

    past_composites: list[float] = []
    signals: list[dict[str, Any]] = []

    for s_idx in range(1, len(sessions)):
        prev_day = sessions[s_idx - 1]
        cur_day = sessions[s_idx]

        # Último fechamento ES_F / DXY antes das 18:00 D-1 e fechamento da barra 07:00 D (conhecido às 08:00 D!)
        es_prev = esf_by_day.get(prev_day, {}).get("17:00")
        es_preopen = esf_by_day.get(cur_day, {}).get("07:00")
        dx_prev = dxy_by_day.get(prev_day, {}).get("17:00")
        dx_preopen = dxy_by_day.get(cur_day, {}).get("07:00")
        if not all(v and v > 0 for v in (es_prev, es_preopen, dx_prev, dx_preopen)):
            continue

        r_es = (es_preopen - es_prev) / es_prev
        r_dx = (dx_preopen - dx_prev) / dx_prev
        composite = r_es - r_dx  # risco-global pró-Brasil positivo quando ES sobe e DXY cai

        if len(past_composites) >= 20:
            win_hist = past_composites[-20:]
            mu = sum(win_hist) / len(win_hist)
            sd = math.sqrt(sum((x - mu) ** 2 for x in win_hist) / max(1, len(win_hist) - 1))
            z = (composite - mu) / sd if sd > 1e-9 else 0.0

            # Avalia na primeira barra 15m fechada do dia (09:00-09:15) -> entra na abertura de 09:15
            cur_list = day_bars[cur_day]
            if len(cur_list) >= 4:
                bar_idx, b0 = cur_list[0]
                if bar_idx >= 20 and bar_idx + 1 < len(win_15m):
                    prev_win_close = float(day_bars[prev_day][-1][1]["close"])
                    win_open_ret = (float(b0["close"]) - prev_win_close) / max(1e-9, prev_win_close)
                    # Só entra se o choque global for forte (|z| >= min_z) e o WIN ainda não precificou tudo na mesma direção
                    atr = sum(trs[bar_idx - 14 : bar_idx]) / 14.0
                    risk = max(30.0, min(250.0, round((atr * stop_atr) / 5.0) * 5.0))
                    close_px = float(b0["close"])
                    if z >= min_z and win_open_ret < composite * 0.5:
                        signals.append({
                            "index": bar_idx,
                            "side": "buy",
                            "stop_price": close_px - risk,
                            "target_price": close_px + risk * payoff_r,
                            "reason": f"Overnight global risk-on (z={z:.2f}, ES={r_es*100:.2f}%, DXY={r_dx*100:.2f}%) com atraso no WIN",
                        })
                    elif z <= -min_z and win_open_ret > composite * 0.5:
                        signals.append({
                            "index": bar_idx,
                            "side": "sell",
                            "stop_price": close_px + risk,
                            "target_price": close_px - risk * payoff_r,
                            "reason": f"Overnight global risk-off (z={z:.2f}, ES={r_es*100:.2f}%, DXY={r_dx*100:.2f}%) com atraso no WIN",
                        })

        past_composites.append(composite)

    return signals


def evaluate_hypothesis(
    *,
    hyp_cfg: dict[str, Any],
    bars: list[dict[str, Any]],
    regimes: list[dict[str, Any]],
    bar_minutes: int,
    cost_profile: dict[str, Any],
    dataset_sha256: str,
    prior_trials: int,
    variant_specs: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
) -> tuple[dict[str, Any], int]:
    sym = hyp_cfg["symbol"]
    pv = 0.20 if sym == "WIN" else 10.0
    max_hold = 6 if bar_minutes == 60 else 12

    existing = research_ledger.get_hypothesis(hyp_cfg["hypothesis_id"])
    hyp = existing if existing is not None else research_ledger.register_hypothesis({
        **hyp_cfg,
        "dataset_sha256": dataset_sha256,
        "seed": SEED,
    })

    all_sessions = sorted({str(b["timestamp"])[:10] for b in bars if len(str(b.get("timestamp", ""))) >= 10})
    split_idx = int(len(all_sessions) * 0.60)
    is_set = set(all_sessions[:split_idx])
    oos_sessions = all_sessions[split_idx:]
    oos_set = set(oos_sessions)

    spec_overrides = {
        "per_contract_fee": float(cost_profile["per_contract_fee"]),
        "margin_per_contract": float(cost_profile["margin_per_contract"]),
        "validated": bool(cost_profile["validated"]),
    }

    variants_out: list[dict[str, Any]] = []
    daily_cols_oos: list[list[float]] = []

    for vname, vparams, sigs in variant_specs:
        raw_h = research_ledger.evaluate_raw_signal_horizons(
            bars=bars,
            signals=sigs,
            bar_minutes=bar_minutes,
            horizons_minutes=(60,) if bar_minutes == 60 else (15, 60),
            point_value_brl=pv,
        )
        bt_1x = execution_model.run_unified_backtest(
            bars=bars, signals=sigs, symbol=sym, spec_overrides=spec_overrides,
            units=1, spread_ticks=1.0, max_hold_bars=max_hold, force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL, max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
            latency_ms=150.0,
        )
        bt_2x = execution_model.run_unified_backtest(
            bars=bars, signals=sigs, symbol=sym, spec_overrides=spec_overrides,
            units=1, spread_ticks=2.0, max_hold_bars=max_hold, force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL, max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
            latency_ms=150.0,
        )
        bt_3x = execution_model.run_unified_backtest(
            bars=bars, signals=sigs, symbol=sym, spec_overrides=spec_overrides,
            units=1, spread_ticks=3.0, max_hold_bars=max_hold, force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL, max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
            latency_ms=150.0,
        )
        is_trades = [t for t in bt_1x["trades"] if str(t.get("entry_time", ""))[:10] in is_set]
        oos_trades = [t for t in bt_1x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]
        oos_2x = [t for t in bt_2x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]
        oos_3x = [t for t in bt_3x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]

        daily_cols_oos.append(_daily_returns(oos_trades, oos_sessions))
        variants_out.append({
            "name": vname,
            "params": {**vparams, "latency_ms": 150.0},
            "signals_count": len(sigs),
            "raw_horizons": raw_h,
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

    best_idx = max(
        range(len(variants_out)),
        key=lambda i: (variants_out[i]["is_net_pnl_brl"], variants_out[i]["is_trades_count"]),
    )
    best = variants_out[best_idx]
    new_cum_trials = prior_trials + len(variants_out)

    neighbor_nets = [float(v["oos_net_pnl_1x_brl"]) for v in variants_out]
    param_stab = validation.evaluate_parametric_stability(neighbor_nets)
    profit_conc = validation.evaluate_profit_concentration(
        [float(t["net_pnl"]) / INITIAL_CAPITAL_BRL for t in best["oos_trades"]]
    )

    t_rows = len(oos_sessions)
    returns_matrix = [[daily_cols_oos[m][t] for m in range(len(variants_out))] for t in range(t_rows)]
    val_suite = validation.full_validation_suite(
        daily_cols_oos[best_idx],
        n_trials=new_cum_trials,
        returns_matrix=returns_matrix,
        neighbor_net_pnls=neighbor_nets,
    )

    is_avg = (best["is_net_pnl_brl"] / best["is_trades_count"]) if best["is_trades_count"] else 0.0
    is_wr_raw = (
        sum(1 for t in best["is_trades"] if float(t["net_pnl"]) > 0) / best["is_trades_count"]
        if best["is_trades_count"] else 0.5
    )
    is_wr = min(0.95, max(0.05, is_wr_raw))
    drift_res = drift_monitor.evaluate_execution_drift(
        baseline={
            "expected_win_rate": is_wr,
            "expected_avg_pnl": is_avg,
            "expected_slippage_pts": 5.0 if sym == "WIN" else 0.5,
        },
        observed_trades=[
            {"net_pnl": float(t["net_pnl"]), "slippage_pts": float(t.get("slippage_in_pts", 5.0 if sym == "WIN" else 0.5))}
            for t in best["oos_trades"]
        ],
        min_sample=10,
    )
    reg_breakdown = research_ledger.decompose_trades_by_regime(
        bars=bars, trades=best["oos_trades"], regimes=regimes, symbol=sym
    )

    trial = research_ledger.record_trial({
        "hypothesis_id": hyp["hypothesis_id"],
        "symbol": sym,
        "seed": SEED,
        "params": best["params"],
        "cumulative_n_trials": new_cum_trials,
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
        "costs_validated": bool(cost_profile["validated"]),
        "edge_decay_detected": bool(drift_res["drift_detected"]),
        "regime_breakdown": reg_breakdown,
        "dataset_sha256": dataset_sha256,
    })

    blockers = list(trial["blockers"])
    if not profit_conc["passed"]:
        blockers.append(f"Concentração de lucro reprovada ({profit_conc['reason']})")
    if not param_stab["passed"]:
        blockers.append(f"Estabilidade paramétrica reprovada ({param_stab['reason']}, pos_ratio={param_stab['positive_ratio']})")
    if not bool(cost_profile["validated"]):
        if not any("Custos" in b for b in blockers):
            blockers.append("Custos do contrato não validados (fail_closed)")

    approved_paper = len(blockers) == 0 and bool(trial["approved_for_paper"])
    result = {
        "hypothesis_id": hyp["hypothesis_id"],
        "hypothesis_sha256": hyp["hypothesis_hash"],
        "symbol": sym,
        "costs_validated": bool(cost_profile["validated"]),
        "selected_in_sample_variant": best["name"],
        "cumulative_n_trials": new_cum_trials,
        "stage1_raw_horizons": best["raw_horizons"],
        "stage1_is_financials": {
            "is_trades_count": best["is_trades_count"],
            "is_net_pnl_brl": best["is_net_pnl_brl"],
        },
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
        "stage4_drift": drift_res,
        "approved_for_paper": approved_paper,
        "approved_for_live": False,
        "decision": "CANDIDATO_PAPER" if approved_paper else "AGUARDAR",
        "entry_permitted": False,
        "orders_enabled": False,
        "blockers": blockers,
    }
    return result, new_cum_trials


def main() -> int:
    random.seed(SEED)
    pq_root = ROOT / "data" / "parquet_store"
    campaign_db_dir = ROOT / "data" / "research_campaigns" / "campaign_20261211_global_spreads_seed42"
    campaign_db_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PRUMO_DATA_DIR"] = str(campaign_db_dir)
    research_ledger.initialize_research_ledger_storage()

    win_1m = market_store.query_clean_bars(pq_root, "WIN")
    wdo_1m = market_store.query_clean_bars(pq_root, "WDO")
    win_manifest = json.loads((pq_root / "WIN" / "quality_manifest.json").read_text(encoding="utf-8"))
    wdo_manifest = json.loads((pq_root / "WDO" / "quality_manifest.json").read_text(encoding="utf-8"))

    win_60m = research_ledger.resample_ohlcv_by_session(win_1m, timeframe_minutes=60, symbol="WIN")
    win_15m = research_ledger.resample_ohlcv_by_session(win_1m, timeframe_minutes=15, symbol="WIN")
    wdo_60m = research_ledger.resample_ohlcv_by_session(wdo_1m, timeframe_minutes=60, symbol="WDO")

    win_reg_60 = research_ledger.classify_bar_regimes(win_60m, symbol="WIN")
    win_reg_15 = research_ledger.classify_bar_regimes(win_15m, symbol="WIN")
    wdo_reg_60 = research_ledger.classify_bar_regimes(wdo_60m, symbol="WDO")

    esf_60m, esf_sha = _load_global_csv("ES_F_60m.csv")
    dxy_60m, dxy_sha = _load_global_csv("DXY_60m.csv")
    brl_60m, brl_sha = _load_global_csv("USDBRL_60m.csv")

    win_cost = broker_costs.resolve_broker_costs(ROOT / "config", symbol="WIN", broker_id="inter")
    wdo_cost = broker_costs.resolve_broker_costs(ROOT / "config", symbol="WDO", broker_id="inter")

    results: list[dict[str, Any]] = []
    cum_win = PRIOR_WIN_TRIALS
    cum_wdo = PRIOR_WDO_TRIALS

    # H1: WIN vs ES=F (60m)
    res_h1, cum_win = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-win-global-spread-esf-60m-20261211",
            "symbol": "WIN",
            "signal_family": "GLOBAL_REFERENCE_SPREAD_ESF",
            "timeframe": "60m",
            "economic_rationale": (
                "Arbitragem estatística causal entre E-mini S&P 500 (ES=F) e WIN em barras de 60m: "
                "choques de apetite global a risco reprecificam o ES=F primeiro e mesas institucionais "
                "fecham o descolamento residual no mini-índice brasileiro."
            ),
            "expected_horizon_bars": 4,
            "pre_cost_edge_claim": "Convergência residual WIN vs ES=F > 13 pts (fricção mínima B3)",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"z_thresh": [1.8, 2.2], "window": [30]},
        },
        bars=win_60m,
        regimes=win_reg_60,
        bar_minutes=60,
        cost_profile=win_cost,
        dataset_sha256=f"{win_manifest['dataset_sha256'][:32]}:{esf_sha[:32]}",
        prior_trials=cum_win,
        variant_specs=[
            (
                f"win_esf_z{z}",
                {"ref": "ES=F", "corr_sign": 1, "window": 30, "z_thresh": z},
                informative_signals.generate_global_reference_spread_signals(
                    win_60m, esf_60m, symbol="WIN", ref_name="ES_F", corr_sign=1, window=30, z_thresh=z, cooldown_bars=2
                ),
            )
            for z in (1.8, 2.2)
        ],
    )
    results.append(res_h1)

    # H2: WIN vs DXY (60m, inverso)
    res_h2, cum_win = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-win-global-spread-dxy-60m-20261211",
            "symbol": "WIN",
            "signal_family": "GLOBAL_REFERENCE_SPREAD_DXY",
            "timeframe": "60m",
            "economic_rationale": (
                "Correlação negativa estrutural entre índice dólar global (DXY) e ações brasileiras (WIN): "
                "choques no DXY não imediatamente transmitidos ao WIN geram fluxo macro de reequilíbrio."
            ),
            "expected_horizon_bars": 4,
            "pre_cost_edge_claim": "Convergência inversa WIN vs DXY > 13 pts",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"z_thresh": [1.8, 2.2], "window": [30]},
        },
        bars=win_60m,
        regimes=win_reg_60,
        bar_minutes=60,
        cost_profile=win_cost,
        dataset_sha256=f"{win_manifest['dataset_sha256'][:32]}:{dxy_sha[:32]}",
        prior_trials=cum_win,
        variant_specs=[
            (
                f"win_dxy_z{z}",
                {"ref": "DXY", "corr_sign": -1, "window": 30, "z_thresh": z},
                informative_signals.generate_global_reference_spread_signals(
                    win_60m, dxy_60m, symbol="WIN", ref_name="DXY", corr_sign=-1, window=30, z_thresh=z, cooldown_bars=2
                ),
            )
            for z in (1.8, 2.2)
        ],
    )
    results.append(res_h2)

    # H3: WIN vs USDBRL (60m, inverso)
    res_h3, cum_win = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-win-global-spread-usdbrl-60m-20261211",
            "symbol": "WIN",
            "signal_family": "GLOBAL_REFERENCE_SPREAD_USDBRL",
            "timeframe": "60m",
            "economic_rationale": (
                "WIN e câmbio spot USD/BRL compartilham o prêmio de risco soberano brasileiro: "
                "descolamentos intradiários 60m acionam arbitragem cruzada entre mesas de câmbio e bolsa."
            ),
            "expected_horizon_bars": 4,
            "pre_cost_edge_claim": "Convergência inversa WIN vs USDBRL > 13 pts",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"z_thresh": [1.8, 2.2], "window": [30]},
        },
        bars=win_60m,
        regimes=win_reg_60,
        bar_minutes=60,
        cost_profile=win_cost,
        dataset_sha256=f"{win_manifest['dataset_sha256'][:32]}:{brl_sha[:32]}",
        prior_trials=cum_win,
        variant_specs=[
            (
                f"win_usdbrl_z{z}",
                {"ref": "USDBRL", "corr_sign": -1, "window": 30, "z_thresh": z},
                informative_signals.generate_global_reference_spread_signals(
                    win_60m, brl_60m, symbol="WIN", ref_name="USDBRL", corr_sign=-1, window=30, z_thresh=z, cooldown_bars=2
                ),
            )
            for z in (1.8, 2.2)
        ],
    )
    results.append(res_h3)

    # H4: WIN Overnight Global Composite (ES=F - DXY fechado às 08:00 BRT -> entrada 09:15 BRT)
    res_h4, cum_win = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-win-overnight-global-lead-15m-20261211",
            "symbol": "WIN",
            "signal_family": "GLOBAL_OVERNIGHT_LEAD_REBALANCE",
            "timeframe": "15m",
            "economic_rationale": (
                "Entre o fechamento B3 (18:00 D-1) e 08:00 BRT D, ES=F e DXY absorvem choques globais "
                "com 1h de antecedência em relação à abertura B3; quando a primeira barra 15m do WIN "
                "sub-reage ao choque global, o ajuste institucional ocorre na janela matinal."
            ),
            "expected_horizon_bars": 8,
            "pre_cost_edge_claim": "Ajuste matinal pós-choque global > 13 pts",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"min_z": [1.0, 1.5]},
        },
        bars=win_15m,
        regimes=win_reg_15,
        bar_minutes=15,
        cost_profile=win_cost,
        dataset_sha256=f"{win_manifest['dataset_sha256'][:20]}:{esf_sha[:20]}:{dxy_sha[:20]}",
        prior_trials=cum_win,
        variant_specs=[
            (
                f"win_overnight_z{mz}",
                {"ref": "ES_F-DXY", "min_z": mz},
                generate_overnight_global_open_signals(win_15m, esf_60m, dxy_60m, min_z=mz),
            )
            for mz in (1.0, 1.5)
        ],
    )
    results.append(res_h4)

    # H5 (WDO Fail-Closed Control): WDO vs DXY (60m, positivo)
    res_h5, cum_wdo = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-wdo-global-spread-dxy-60m-20261211",
            "symbol": "WDO",
            "signal_family": "GLOBAL_REFERENCE_SPREAD_DXY",
            "timeframe": "60m",
            "economic_rationale": (
                "Controle fail-closed (costs_validated=false): WDO precifica BRL/USD frente ao dólar "
                "global (DXY); testado para diagnóstico científico mantendo bloqueio obrigatório."
            ),
            "expected_horizon_bars": 4,
            "pre_cost_edge_claim": "Diagnóstico fail-closed WDO vs DXY (bloqueado sem nota SINACOR)",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"z_thresh": [1.8, 2.2], "window": [30]},
        },
        bars=wdo_60m,
        regimes=wdo_reg_60,
        bar_minutes=60,
        cost_profile=wdo_cost,
        dataset_sha256=f"{wdo_manifest['dataset_sha256'][:32]}:{dxy_sha[:32]}",
        prior_trials=cum_wdo,
        variant_specs=[
            (
                f"wdo_dxy_z{z}",
                {"ref": "DXY", "corr_sign": 1, "window": 30, "z_thresh": z},
                informative_signals.generate_global_reference_spread_signals(
                    wdo_60m, dxy_60m, symbol="WDO", ref_name="DXY", corr_sign=1, window=30, z_thresh=z, cooldown_bars=2
                ),
            )
            for z in (1.8, 2.2)
        ],
    )
    results.append(res_h5)

    # H6 (WDO Fail-Closed Control): WDO vs USDBRL (60m, positivo)
    res_h6, cum_wdo = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-wdo-global-spread-usdbrl-60m-20261211",
            "symbol": "WDO",
            "signal_family": "GLOBAL_REFERENCE_SPREAD_USDBRL",
            "timeframe": "60m",
            "economic_rationale": (
                "Controle fail-closed (costs_validated=false): convergência de base spot USD/BRL vs "
                "futuro WDO em barras 60m; bloqueado até auditoria SINACOR real do WDO."
            ),
            "expected_horizon_bars": 4,
            "pre_cost_edge_claim": "Diagnóstico fail-closed WDO vs USDBRL (bloqueado sem nota SINACOR)",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"z_thresh": [1.8, 2.2], "window": [30]},
        },
        bars=wdo_60m,
        regimes=wdo_reg_60,
        bar_minutes=60,
        cost_profile=wdo_cost,
        dataset_sha256=f"{wdo_manifest['dataset_sha256'][:32]}:{brl_sha[:32]}",
        prior_trials=cum_wdo,
        variant_specs=[
            (
                f"wdo_usdbrl_z{z}",
                {"ref": "USDBRL", "corr_sign": 1, "window": 30, "z_thresh": z},
                informative_signals.generate_global_reference_spread_signals(
                    wdo_60m, brl_60m, symbol="WDO", ref_name="USDBRL", corr_sign=1, window=30, z_thresh=z, cooldown_bars=2
                ),
            )
            for z in (1.8, 2.2)
        ],
    )
    results.append(res_h6)

    chain_ok = research_ledger.verify_ledger_chain()
    approved_paper_count = sum(1 for r in results if r["approved_for_paper"])

    report = {
        "campaign_id": "campaign_20261211_global_spreads_seed42",
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": SEED,
        "git_commit": _git_head(),
        "fail_closed": True,
        "orders_enabled": False,
        "entry_permitted": False,
        "prior_win_trials": PRIOR_WIN_TRIALS,
        "final_cumulative_win_trials": cum_win,
        "prior_wdo_trials": PRIOR_WDO_TRIALS,
        "final_cumulative_wdo_trials": cum_wdo,
        "ledger_chain_valid": chain_ok["valid"],
        "approved_for_paper_count": approved_paper_count,
        "approved_for_live_count": 0,
        "overall_decision": "CANDIDATO_PAPER" if approved_paper_count > 0 else "AGUARDAR",
        "global_ref_sha256": {"ES_F_60m": esf_sha, "DXY_60m": dxy_sha, "USDBRL_60m": brl_sha},
        "hypotheses": results,
    }

    out_path = ROOT / "data" / "campaign_20261211_global_spreads_seed42_report.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"=== CAMPANHA 5: SPREADS INTERMERCADO GLOBAIS (seed={SEED}) ===")
    print(f"Trial Ledger: WIN {PRIOR_WIN_TRIALS}->{cum_win} | WDO {PRIOR_WDO_TRIALS}->{cum_wdo} | Chain OK: {chain_ok['valid']}")
    for r in results:
        fin = r["stage1_oos_financials"]
        st2 = r["stage2_statistics"]
        print(
            f"- {r['hypothesis_id']} [{r['symbol']}] ({r['selected_in_sample_variant']}): "
            f"OOS trades={fin['oos_trades_count']}, gross=R${fin['gross_pnl_brl']:.2f}, "
            f"net1x=R${fin['net_pnl_1x_brl']:.2f}, net2x=R${fin['net_pnl_2x_brl']:.2f}, "
            f"DSR={st2['dsr']:.4f}, CPCV={st2['cpcv_positive_rate']:.2f}, "
            f"MinTRL_ok={st2['min_trl_sufficient']} -> {r['decision']} "
            f"(blockers={len(r['blockers'])})"
        )
    print(f"Decisao consolidada: {report['overall_decision']} (relatorio: {out_path})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
