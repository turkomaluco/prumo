"""Campanha Científica 6 (Ciclo D) — Hipóteses Estruturais Diárias sobre Dados Públicos Oficiais B3 (`seed = 42`).

Utiliza exclusivamente dados públicos oficiais coletados a custo zero (`data/b3_public/`: ajustes diários,
contratos em aberto `OpnIntrst`, curva oficial `DI1` da B3 `SPRD` e `PTAX`/`CDI`/`SELIC` do BCB)
cruzados com a execução intradiária real B3 (`data/parquet_store/{WIN,WDO}`) em causalidade estrita:
- Sinais computados somente com dados oficiais publicados ao final do pregão `D`.
- Execução exclusivamente no pregão seguinte `D+1` (entrada na abertura do `D+1` e encerramento até
  a zeragem compulsória B3 `18:10`/`18:15` BRT), descontando custos reais B3, latência (`80 ms`,
  conforme `config/params.yaml`), slippage 1x/2x/3x e daily stop (`R$ 75`).
- Trial Ledger cumulativo sem reset: `PRIOR_WIN_TRIALS = 50 -> 58`, `PRIOR_WDO_TRIALS = 12 -> 14`.
- Travas invioláveis: `seed=42`, `fail_closed=true`, `orders_enabled=false`, `WDO` bloqueado (`costs_validated=false`).
"""
from __future__ import annotations

import json
import math
import os
import random
import subprocess
import sys
from datetime import date, datetime, timezone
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
    b3_calendar,
    b3_public_collector,
    broker_costs,
    drift_monitor,
    execution_model,
    market_store,
    research_ledger,
    validation,
)

SEED = 42
INITIAL_CAPITAL_BRL = 1000.0
DAILY_MAX_LOSS_BRL = 75.0
MAX_CONSECUTIVE_LOSSES_DAY = 4  # conforme config/params.yaml
LATENCY_MS = 80.0               # conforme config/params.yaml
PRIOR_WIN_TRIALS = 50           # 42 (C1-C4) + 8 (C5) — cumulativo sem reset
PRIOR_WDO_TRIALS = 12           # 8 (C1-C4) + 4 (C5) — controles fail-closed


def _git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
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


def build_daily_b3_features(
    deriv_rows: list[dict[str, Any]],
    bcb_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Constrói tabela diária oficial B3+BCB (DI1 curto/longo, OI total, ajuste líder, PTAX)."""
    by_day_deriv: dict[str, list[dict[str, Any]]] = {}
    for r in deriv_rows:
        d = str(r["trade_date"])[:10]
        by_day_deriv.setdefault(d, []).append(r)

    ptax_by_day: dict[str, float] = {}
    cdi_by_day: dict[str, float] = {}
    for r in bcb_rows:
        d = str(r["trade_date"])[:10]
        ser = str(r["series"]).upper()
        if ser == "PTAX":
            ptax_by_day[d] = float(r["value"])
        elif ser == "CDI":
            cdi_by_day[d] = float(r["value"])

    features: dict[str, dict[str, Any]] = {}
    sorted_days = sorted(by_day_deriv.keys())

    for d in sorted_days:
        rows = by_day_deriv[d]
        win_rows = [r for r in rows if r["root_symbol"] == "WIN" and (r.get("settlement_price") or r.get("close_price"))]
        ind_rows = [r for r in rows if r["root_symbol"] == "IND"]
        wdo_rows = [r for r in rows if r["root_symbol"] == "WDO" and (r.get("settlement_price") or r.get("close_price"))]
        dol_rows = [r for r in rows if r["root_symbol"] == "DOL"]
        di1_rows = [r for r in rows if r["root_symbol"] == "DI1" and r.get("settlement_rate_pct") is not None]

        # Contrato líder pelo maior volume de negócios + open interest
        win_lead = max(win_rows, key=lambda r: (int(r.get("trades_qty") or 0), int(r.get("open_interest") or 0))) if win_rows else None
        wdo_lead = max(wdo_rows, key=lambda r: (int(r.get("trades_qty") or 0), int(r.get("open_interest") or 0))) if wdo_rows else None

        win_total_oi = sum(int(r.get("open_interest") or 0) for r in win_rows) + 5 * sum(int(r.get("open_interest") or 0) for r in ind_rows)
        wdo_total_oi = sum(int(r.get("open_interest") or 0) for r in wdo_rows) + 5 * sum(int(r.get("open_interest") or 0) for r in dol_rows)

        # Curva oficial DI1: curto = DI1*27 (ano +1), longo = DI1*30/31 (ano +4/+5)
        di_short_cands = [float(r["settlement_rate_pct"]) for r in di1_rows if str(r["ticker"]).endswith("27") and int(r.get("open_interest") or 0) > 10000]
        di_belly_cands = [float(r["settlement_rate_pct"]) for r in di1_rows if str(r["ticker"]).endswith(("28", "29")) and int(r.get("open_interest") or 0) > 10000]
        di_long_cands = [float(r["settlement_rate_pct"]) for r in di1_rows if str(r["ticker"]).endswith(("30", "31", "32")) and int(r.get("open_interest") or 0) > 10000]

        di_short = sum(di_short_cands) / len(di_short_cands) if di_short_cands else None
        di_belly = sum(di_belly_cands) / len(di_belly_cands) if di_belly_cands else None
        di_long = sum(di_long_cands) / len(di_long_cands) if di_long_cands else None
        di_slope_bps = round((di_long - di_short) * 100.0, 2) if (di_long is not None and di_short is not None) else None

        features[d] = {
            "trade_date": d,
            "win_lead_ticker": win_lead["ticker"] if win_lead else None,
            "win_settlement": float(win_lead["settlement_price"] or win_lead["close_price"]) if win_lead else None,
            "win_total_oi": win_total_oi,
            "wdo_lead_ticker": wdo_lead["ticker"] if wdo_lead else None,
            "wdo_settlement": float(wdo_lead["settlement_price"] or wdo_lead["close_price"]) if wdo_lead else None,
            "wdo_total_oi": wdo_total_oi,
            "di_short_pct": di_short,
            "di_belly_pct": di_belly,
            "di_long_pct": di_long,
            "di_slope_bps": di_slope_bps,
            "ptax": ptax_by_day.get(d),
            "cdi": cdi_by_day.get(d),
        }

    # Calcula variações diárias causais (D vs D-1)
    for idx in range(1, len(sorted_days)):
        d_prev = sorted_days[idx - 1]
        d_cur = sorted_days[idx]
        p = features[d_prev]
        c = features[d_cur]

        if c["di_belly_pct"] is not None and p["di_belly_pct"] is not None:
            c["d_di_belly_bps"] = (c["di_belly_pct"] - p["di_belly_pct"]) * 100.0
        else:
            c["d_di_belly_bps"] = None

        if c["di_slope_bps"] is not None and p["di_slope_bps"] is not None:
            c["d_di_slope_bps"] = c["di_slope_bps"] - p["di_slope_bps"]
        else:
            c["d_di_slope_bps"] = None

        if c["win_total_oi"] > 0 and p["win_total_oi"] > 0:
            c["win_oi_pct_chg"] = (c["win_total_oi"] - p["win_total_oi"]) / p["win_total_oi"]
        else:
            c["win_oi_pct_chg"] = None

        if c["win_settlement"] and p["win_settlement"]:
            c["win_settle_ret"] = (c["win_settlement"] - p["win_settlement"]) / p["win_settlement"]
        else:
            c["win_settle_ret"] = None

        if c["wdo_total_oi"] > 0 and p["wdo_total_oi"] > 0:
            c["wdo_oi_pct_chg"] = (c["wdo_total_oi"] - p["wdo_total_oi"]) / p["wdo_total_oi"]
        else:
            c["wdo_oi_pct_chg"] = None

        if c["ptax"] and p["ptax"]:
            c["ptax_ret"] = (c["ptax"] - p["ptax"]) / p["ptax"]
        else:
            c["ptax_ret"] = None

    return features


def _session_index_map(bars_15m: list[dict[str, Any]]) -> tuple[list[str], dict[str, list[int]], list[float]]:
    sessions: list[str] = []
    by_day: dict[str, list[int]] = {}
    for idx, b in enumerate(bars_15m):
        d = str(b["timestamp"])[:10]
        if d not in by_day:
            sessions.append(d)
            by_day[d] = []
        by_day[d].append(idx)

    # ATR causal de 14 barras (15m)
    trs = [0.0]
    for i in range(1, len(bars_15m)):
        hi, lo, pc = float(bars_15m[i]["high"]), float(bars_15m[i]["low"]), float(bars_15m[i - 1]["close"])
        trs.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))
    return sessions, by_day, trs


def _make_next_day_open_signal(
    bars_15m: list[dict[str, Any]],
    trs: list[float],
    first_idx_d_plus_1: int,
    side: str,
    symbol: str,
    reason: str,
    payoff_r: float = 1.8,
) -> dict[str, Any] | None:
    """Emite sinal no último índice disponível antes da execução no D+1 (index = first_idx_d_plus_1 - 1),
    pois `run_unified_backtest` executa na abertura da barra `index + 1` (= abertura 09:00 do D+1!)."""
    sig_idx = first_idx_d_plus_1 - 1
    if sig_idx < 20 or first_idx_d_plus_1 >= len(bars_15m):
        return None
    atr = sum(trs[sig_idx - 14 : sig_idx]) / 14.0
    tick = 5.0 if symbol == "WIN" else 0.5
    min_r = 120.0 if symbol == "WIN" else 12.0
    max_r = 600.0 if symbol == "WIN" else 45.0
    risk = max(min_r, min(max_r, round((atr * 2.5) / tick) * tick))
    ref_px = float(bars_15m[sig_idx]["close"])
    side_pt = "compra" if side in {"buy", "compra"} else "venda"
    return {
        "bar_index": sig_idx,
        "side": side_pt,
        "stop_price": ref_px - risk if side_pt == "compra" else ref_px + risk,
        "target_price": ref_px + risk * payoff_r if side_pt == "compra" else ref_px - risk * payoff_r,
        "reason": reason,
    }


def gen_h1_di1_shock_signals(
    bars_15m: list[dict[str, Any]],
    feats: dict[str, dict[str, Any]],
    *,
    shock_bps: float,
) -> list[dict[str, Any]]:
    """H1: Choque oficial na curva DI1 (belly 2-3 anos) no fechamento D -> posicionamento inverso no WIN em D+1."""
    sessions, by_day, trs = _session_index_map(bars_15m)
    sigs: list[dict[str, Any]] = []
    for k in range(1, len(sessions)):
        d_prev = sessions[k - 1]
        d_cur = sessions[k]
        f = feats.get(d_prev)
        if not f or f.get("d_di_belly_bps") is None:
            continue
        dbps = float(f["d_di_belly_bps"])
        if abs(dbps) < shock_bps:
            continue
        # Juros sobem fortemente (+bps) -> pressão de desconto sobre ações (sell WIN); juros caem -> buy WIN
        side = "sell" if dbps > 0 else "buy"
        sig = _make_next_day_open_signal(
            bars_15m, trs, by_day[d_cur][0], side, "WIN", f"DI1 belly shock {dbps:+.1f} bps em {d_prev}"
        )
        if sig:
            sigs.append(sig)
    return sigs


def gen_h2_oi_settlement_signals(
    bars_15m: list[dict[str, Any]],
    feats: dict[str, dict[str, Any]],
    *,
    oi_z_thresh: float,
) -> list[dict[str, Any]]:
    """H2: Expansão anormal de contratos em aberto (WIN+IND) + direção do ajuste oficial D -> continuação D+1."""
    sessions, by_day, trs = _session_index_map(bars_15m)
    sigs: list[dict[str, Any]] = []
    oi_hist: list[float] = []
    for k in range(1, len(sessions)):
        d_prev = sessions[k - 1]
        d_cur = sessions[k]
        f = feats.get(d_prev)
        if not f or f.get("win_oi_pct_chg") is None or f.get("win_settle_ret") is None:
            continue
        oi_chg = float(f["win_oi_pct_chg"])
        s_ret = float(f["win_settle_ret"])
        if len(oi_hist) >= 15:
            win = oi_hist[-15:]
            mu = sum(win) / len(win)
            sd = math.sqrt(sum((x - mu) ** 2 for x in win) / max(1, len(win) - 1))
            z = (oi_chg - mu) / sd if sd > 1e-9 else 0.0
            if z >= oi_z_thresh and abs(s_ret) >= 0.002:
                side = "buy" if s_ret > 0 else "sell"
                sig = _make_next_day_open_signal(
                    bars_15m, trs, by_day[d_cur][0], side, "WIN", f"OI expansion z={z:.2f}, settle={s_ret*100:+.2f}% em {d_prev}"
                )
                if sig:
                    sigs.append(sig)
        oi_hist.append(oi_chg)
    return sigs


def gen_h3_b3_rollover_signals(
    bars_15m: list[dict[str, Any]],
    feats: dict[str, dict[str, Any]],
    *,
    follow_direction: bool,
) -> list[dict[str, Any]]:
    """H3: Janela oficial de vencimento/rolagem WIN (`b3_calendar.is_near_expiry`, window_days=3)."""
    sessions, by_day, trs = _session_index_map(bars_15m)
    sigs: list[dict[str, Any]] = []
    for k in range(1, len(sessions)):
        d_prev = sessions[k - 1]
        d_cur = sessions[k]
        if not b3_calendar.is_near_expiry(date.fromisoformat(d_cur), symbol="WIN", window_days=3):
            continue
        f = feats.get(d_prev)
        if not f or f.get("win_settle_ret") is None:
            continue
        s_ret = float(f["win_settle_ret"])
        if abs(s_ret) < 0.001:
            continue
        if follow_direction:
            side = "buy" if s_ret > 0 else "sell"
        else:
            side = "sell" if s_ret > 0 else "buy"
        sig = _make_next_day_open_signal(
            bars_15m, trs, by_day[d_cur][0], side, "WIN", f"Rollover B3 WIN {d_cur} (prev settle={s_ret*100:+.2f}%)"
        )
        if sig:
            sigs.append(sig)
    return sigs


def gen_h4_ptax_di1_composite_signals(
    bars_15m: list[dict[str, Any]],
    feats: dict[str, dict[str, Any]],
    *,
    z_thresh: float,
    symbol: str = "WIN",
) -> list[dict[str, Any]]:
    """H4 (WIN) / H5 (WDO controle fail-closed): Composto soberano oficial (ΔPTAX + ΔDI1 belly) no fechamento D."""
    sessions, by_day, trs = _session_index_map(bars_15m)
    sigs: list[dict[str, Any]] = []
    comp_hist: list[float] = []
    for k in range(1, len(sessions)):
        d_prev = sessions[k - 1]
        d_cur = sessions[k]
        f = feats.get(d_prev)
        if not f or f.get("ptax_ret") is None or f.get("d_di_belly_bps") is None:
            continue
        # Risk-off soberano positivo quando PTAX sobe e DI1 sobe
        comp = float(f["ptax_ret"]) * 100.0 + float(f["d_di_belly_bps"]) / 10.0
        if len(comp_hist) >= 15:
            win = comp_hist[-15:]
            mu = sum(win) / len(win)
            sd = math.sqrt(sum((x - mu) ** 2 for x in win) / max(1, len(win) - 1))
            z = (comp - mu) / sd if sd > 1e-9 else 0.0
            if abs(z) >= z_thresh:
                if symbol == "WIN":
                    side = "sell" if z > 0 else "buy"
                else:
                    side = "buy" if z > 0 else "sell"
                sig = _make_next_day_open_signal(
                    bars_15m, trs, by_day[d_cur][0], side, symbol, f"PTAX+DI1 sovereign risk z={z:+.2f} em {d_prev}"
                )
                if sig:
                    sigs.append(sig)
        comp_hist.append(comp)
    return sigs


def evaluate_hypothesis(
    *,
    hyp_cfg: dict[str, Any],
    bars: list[dict[str, Any]],
    regimes: list[dict[str, Any]],
    cost_profile: dict[str, Any],
    dataset_sha256: str,
    prior_trials: int,
    variant_specs: list[tuple[str, dict[str, Any], list[dict[str, Any]]]],
) -> tuple[dict[str, Any], int]:
    sym = hyp_cfg["symbol"]
    pv = 0.20 if sym == "WIN" else 10.0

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
            bars=bars, signals=sigs, bar_minutes=15, horizons_minutes=(15, 60), point_value_brl=pv
        )
        bt_1x = execution_model.run_unified_backtest(
            bars=bars, signals=sigs, symbol=sym, spec_overrides=spec_overrides,
            units=1, spread_ticks=1.0, max_hold_bars=36, force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL, max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
            latency_ms=LATENCY_MS,
        )
        bt_2x = execution_model.run_unified_backtest(
            bars=bars, signals=sigs, symbol=sym, spec_overrides=spec_overrides,
            units=1, spread_ticks=2.0, max_hold_bars=36, force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL, max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
            latency_ms=LATENCY_MS,
        )
        bt_3x = execution_model.run_unified_backtest(
            bars=bars, signals=sigs, symbol=sym, spec_overrides=spec_overrides,
            units=1, spread_ticks=3.0, max_hold_bars=36, force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL, max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
            latency_ms=LATENCY_MS,
        )
        is_trades = [t for t in bt_1x["trades"] if str(t.get("entry_time", ""))[:10] in is_set]
        oos_trades = [t for t in bt_1x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]
        oos_2x = [t for t in bt_2x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]
        oos_3x = [t for t in bt_3x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]

        daily_cols_oos.append(_daily_returns(oos_trades, oos_sessions))
        variants_out.append({
            "name": vname,
            "params": {**vparams, "latency_ms": LATENCY_MS},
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
    if not bool(cost_profile["validated"]) and not any("Custos" in b for b in blockers):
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
    b3_pub_root = ROOT / "data" / "b3_public"
    pq_root = ROOT / "data" / "parquet_store"

    b3_manifest = json.loads((b3_pub_root / "b3_public_manifest_seed42.json").read_text(encoding="utf-8"))
    deriv_rows = b3_public_collector.query_b3_public_derivatives(b3_pub_root)
    bcb_rows = b3_public_collector.query_bcb_public_macro(b3_pub_root)
    feats = build_daily_b3_features(deriv_rows, bcb_rows)

    campaign_db_dir = ROOT / "data" / "research_campaigns" / "campaign_20261211_b3_public_daily_v2"
    campaign_db_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PRUMO_DATA_DIR"] = str(campaign_db_dir)
    research_ledger.initialize_research_ledger_storage()

    win_1m = market_store.query_clean_bars(pq_root, "WIN")
    wdo_1m = market_store.query_clean_bars(pq_root, "WDO")
    win_15m = research_ledger.resample_ohlcv_by_session(win_1m, timeframe_minutes=15, symbol="WIN")
    wdo_15m = research_ledger.resample_ohlcv_by_session(wdo_1m, timeframe_minutes=15, symbol="WDO")
    win_reg = research_ledger.classify_bar_regimes(win_15m, symbol="WIN")
    wdo_reg = research_ledger.classify_bar_regimes(wdo_15m, symbol="WDO")

    win_cost = broker_costs.resolve_broker_costs(ROOT / "config", symbol="WIN", broker_id="inter")
    wdo_cost = broker_costs.resolve_broker_costs(ROOT / "config", symbol="WDO", broker_id="inter")

    ds_sha = str(b3_manifest["dataset_sha256"])
    results: list[dict[str, Any]] = []
    cum_win = PRIOR_WIN_TRIALS
    cum_wdo = PRIOR_WDO_TRIALS

    # H1: DI1 Curve Shock -> WIN D+1
    res_h1, cum_win = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-win-b3-public-di1-shock-20261211",
            "symbol": "WIN",
            "signal_family": "B3_PUBLIC_DI1_CURVE_SHOCK",
            "timeframe": "1D->15m",
            "economic_rationale": (
                "Choques oficiais na curva de juros futuros DI1 (vértices 2-3 anos, ajuste oficial B3 SPRD) "
                "alteram imediatamente a taxa de desconto do Ibovespa; fundos institucionais e previdência "
                "rebalanceiam alocação no WIN na abertura do pregão seguinte (D+1)."
            ),
            "expected_horizon_bars": 20,
            "pre_cost_edge_claim": "Retorno D+1 no WIN pós-choque DI1 > 13 pts (fricção mínima B3)",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"shock_bps": [8.0, 14.0]},
        },
        bars=win_15m, regimes=win_reg, cost_profile=win_cost, dataset_sha256=ds_sha, prior_trials=cum_win,
        variant_specs=[
            (f"di1_shock_{bps}bps", {"shock_bps": bps}, gen_h1_di1_shock_signals(win_15m, feats, shock_bps=bps))
            for bps in (8.0, 14.0)
        ],
    )
    results.append(res_h1)

    # H2: Open Interest + Settlement Pressure -> WIN D+1
    res_h2, cum_win = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-win-b3-public-oi-settlement-20261211",
            "symbol": "WIN",
            "signal_family": "B3_PUBLIC_OPEN_INTEREST_PRESSURE",
            "timeframe": "1D->15m",
            "economic_rationale": (
                "Expansão anômala nos contratos em aberto oficiais B3 (OpnIntrst agregado WIN+IND) "
                "acompanhada de ajuste direcional sinaliza abertura de novas posições institucionais "
                "(não apenas cobertura de vendidos), gerando inércia de fluxo na sessão D+1."
            ),
            "expected_horizon_bars": 20,
            "pre_cost_edge_claim": "Continuidade D+1 pós-expansão OI+ajuste > 13 pts",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"oi_z_thresh": [1.0, 1.5]},
        },
        bars=win_15m, regimes=win_reg, cost_profile=win_cost, dataset_sha256=ds_sha, prior_trials=cum_win,
        variant_specs=[
            (f"oi_settle_z{z}", {"oi_z_thresh": z}, gen_h2_oi_settlement_signals(win_15m, feats, oi_z_thresh=z))
            for z in (1.0, 1.5)
        ],
    )
    results.append(res_h2)

    # H3: Official B3 Rollover/Expiry Window -> WIN D+1
    res_h3, cum_win = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-win-b3-public-rollover-expiry-20261211",
            "symbol": "WIN",
            "signal_family": "B3_OFFICIAL_ROLLOVER_EXPIRY",
            "timeframe": "1D->15m",
            "economic_rationale": (
                "Na janela oficial de vencimento bimestral do WIN (quarta-feira mais próxima do dia 15 "
                "dos meses pares, b3_calendar.py), mesas institucionais e ETFs executam rolagem compulsória "
                "de contratos, gerando pressão temporária de preço e distorção de ajuste."
            ),
            "expected_horizon_bars": 20,
            "pre_cost_edge_claim": "Efeito direcional ou reversão na janela de rolagem B3 > 13 pts",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"follow_direction": [True, False]},
        },
        bars=win_15m, regimes=win_reg, cost_profile=win_cost, dataset_sha256=ds_sha, prior_trials=cum_win,
        variant_specs=[
            ("rollover_follow", {"follow_direction": True}, gen_h3_b3_rollover_signals(win_15m, feats, follow_direction=True)),
            ("rollover_fade", {"follow_direction": False}, gen_h3_b3_rollover_signals(win_15m, feats, follow_direction=False)),
        ],
    )
    results.append(res_h3)

    # H4: PTAX + DI1 Sovereign Risk Composite -> WIN D+1
    res_h4, cum_win = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-win-b3-public-ptax-di1-sovereign-20261211",
            "symbol": "WIN",
            "signal_family": "B3_BCB_SOVEREIGN_RISK_COMPOSITE",
            "timeframe": "1D->15m",
            "economic_rationale": (
                "Choque conjunto de câmbio oficial PTAX (BCB) e taxa DI1 (B3) no fechamento D reflete "
                "reprecificação de risco soberano/fiscal brasileiro, transmitindo-se à abertura do WIN em D+1."
            ),
            "expected_horizon_bars": 20,
            "pre_cost_edge_claim": "Transmissão D+1 de choque soberano PTAX+DI1 > 13 pts",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"z_thresh": [1.0, 1.5]},
        },
        bars=win_15m, regimes=win_reg, cost_profile=win_cost, dataset_sha256=ds_sha, prior_trials=cum_win,
        variant_specs=[
            (f"ptax_di1_z{z}", {"z_thresh": z}, gen_h4_ptax_di1_composite_signals(win_15m, feats, z_thresh=z, symbol="WIN"))
            for z in (1.0, 1.5)
        ],
    )
    results.append(res_h4)

    # H5: WDO Fail-Closed Control (costs_validated = false)
    res_h5, cum_wdo = evaluate_hypothesis(
        hyp_cfg={
            "hypothesis_id": "hyp-wdo-b3-public-ptax-di1-control-20261211",
            "symbol": "WDO",
            "signal_family": "B3_BCB_SOVEREIGN_RISK_COMPOSITE",
            "timeframe": "1D->15m",
            "economic_rationale": (
                "Controle fail-closed (costs_validated=false): avalia resposta do WDO em D+1 a choques "
                "oficiais de PTAX e curva DI1, permanecendo obrigatoriamente bloqueado até auditoria SINACOR."
            ),
            "expected_horizon_bars": 20,
            "pre_cost_edge_claim": "Diagnóstico fail-closed WDO (bloqueado sem custos validados)",
            "cost_profile_broker": "inter",
            "parameter_bounds": {"z_thresh": [1.0, 1.5]},
        },
        bars=wdo_15m, regimes=wdo_reg, cost_profile=wdo_cost, dataset_sha256=ds_sha, prior_trials=cum_wdo,
        variant_specs=[
            (f"wdo_ptax_di1_z{z}", {"z_thresh": z}, gen_h4_ptax_di1_composite_signals(wdo_15m, feats, z_thresh=z, symbol="WDO"))
            for z in (1.0, 1.5)
        ],
    )
    results.append(res_h5)

    chain_ok = research_ledger.verify_ledger_chain()
    approved_paper = sum(1 for r in results if r["approved_for_paper"])

    report = {
        "campaign_id": "campaign_b3_public_daily_seed42",
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": SEED,
        "git_commit": _git_head(),
        "fail_closed": True,
        "orders_enabled": False,
        "entry_permitted": False,
        "b3_public_dataset_sha256": ds_sha,
        "b3_public_clean_sessions": b3_manifest["clean_sessions_count"],
        "prior_win_trials": PRIOR_WIN_TRIALS,
        "final_cumulative_win_trials": cum_win,
        "prior_wdo_trials": PRIOR_WDO_TRIALS,
        "final_cumulative_wdo_trials": cum_wdo,
        "ledger_chain_valid": chain_ok["valid"],
        "approved_for_paper_count": approved_paper,
        "approved_for_live_count": 0,
        "overall_decision": "CANDIDATO_PAPER" if approved_paper > 0 else "AGUARDAR",
        "hypotheses": results,
    }

    out_path = ROOT / "data" / "campaign_b3_public_daily_seed42_report.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"=== CAMPANHA 6 (CICLO D): DADOS PÚBLICOS ESTRUTURAIS B3 (seed={SEED}) ===")
    print(f"B3 Public Sessions: {b3_manifest['clean_sessions_count']} | Trial Ledger: WIN {PRIOR_WIN_TRIALS}->{cum_win} | WDO {PRIOR_WDO_TRIALS}->{cum_wdo} | Chain OK: {chain_ok['valid']}")
    for r in results:
        fin = r["stage1_oos_financials"]
        st2 = r["stage2_statistics"]
        print(
            f"- {r['hypothesis_id']} [{r['symbol']}] ({r['selected_in_sample_variant']}): "
            f"OOS trades={fin['oos_trades_count']}, gross=R${fin['gross_pnl_brl']:.2f}, "
            f"net1x=R${fin['net_pnl_1x_brl']:.2f}, net2x=R${fin['net_pnl_2x_brl']:.2f}, "
            f"DSR={st2['dsr']:.4f}, CPCV={st2['cpcv_positive_rate']:.2f}, "
            f"MinTRL_ok={st2['min_trl_sufficient']} -> {r['decision']} (blockers={len(r['blockers'])})"
        )
    print(f"Decisao consolidada: {report['overall_decision']} (relatorio: {out_path})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
