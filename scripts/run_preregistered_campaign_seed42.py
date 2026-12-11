"""Campanha científica pré-registrada e determinística alinhada aos 5 Estágios do MANIFESTO PRUMO QUANT.

Executa sobre OHLCV completo real (`WINFUT_1min.csv` e `WDOFUT_1min.csv`, 100.000 barras cada),
reamostrado causalmente por pregão B3 (5m e 15m) sem cruzar fronteiras de dias:
- Estágio 1: Filtro rápido de sinal bruto por horizonte (5/15/60m), custos reais Inter (WIN) / fail-closed (WDO),
  estresse de slippage em múltiplos inteiros de tick (1x, 2x=+1 tick/lado, 3x=+2 ticks/lado) e travas intradiárias.
- Estágio 2: Validação estatística interna (DSR com n_trials cumulativo do Trial Ledger, MinTRL dominante,
  CPCV com purge/embargo, PBO em matriz T x M real e estabilidade paramétrica da vizinhança).
- Estágio 3: Isolamento OOS cronológico (60% IS / 40% OOS) e quebra por 4 regimes (volatilidade, tendência/range,
  janela do pregão e proximidade de vencimento B3).
- Estágio 4: Vigilância sequencial de edge decay (Page-Hinkley + CUSUM unilateral).
- Estágio 5: Registro imutável no Trial Ledger (`AGUARDAR` caso falhe qualquer critério).

Nunca força resultados positivos. `seed=42`, `fail_closed=true`, `orders_enabled=false`.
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

from prumo_engine import batch_research, broker_costs, drift_monitor, execution_model, research_ledger, validation

SEED = 42
INITIAL_CAPITAL_BRL = 1000.0
DAILY_MAX_LOSS_BRL = 75.0


def _git_head() -> str:
    try:
        out = subprocess.check_output(
            ["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip()
    except Exception:
        return "unknown"


def _daily_returns_from_trades(
    trades: list[dict[str, Any]],
    all_sessions: list[str],
    capital_brl: float = INITIAL_CAPITAL_BRL,
) -> list[float]:
    pnl_by_day: dict[str, float] = {d: 0.0 for d in all_sessions}
    for tr in trades:
        day = str(tr.get("entry_time", ""))[:10]
        if day in pnl_by_day:
            pnl_by_day[day] += float(tr.get("net_pnl", 0.0))
    return [round(pnl_by_day[d] / capital_brl, 8) for d in all_sessions]


def _filter_intraday_trades(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    guarded = batch_research.apply_intraday_risk_guards(
        trades,
        daily_max_loss_brl=DAILY_MAX_LOSS_BRL,
        initial_capital=INITIAL_CAPITAL_BRL,
        allow_overlap=False,
        allow_overnight=False,
    )
    return list(guarded["trades"])


def _evaluate_grid(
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
    max_hold_bars: int = 36,
) -> dict[str, Any]:
    all_sessions = sorted({str(b["timestamp"])[:10] for b in bars if len(str(b.get("timestamp", ""))) >= 10})
    split_idx = int(len(all_sessions) * 0.60)
    is_sessions = set(all_sessions[:split_idx])
    oos_sessions = all_sessions[split_idx:]
    oos_set = set(oos_sessions)

    spec_overrides = {
        "per_contract_fee": float(cost_cfg["per_contract_fee"]),
        "margin_per_contract": float(cost_cfg["margin_per_contract"]),
        "validated": bool(cost_cfg["validated"]),
    }

    # Estresse de slippage adverso em múltiplos inteiros de tick:
    # spread_ticks=1.0 (base), 3.0 (+1 tick cheio por lado = estresse 2x), 5.0 (+2 ticks cheios por lado = estresse 3x)
    variant_results: list[dict[str, Any]] = []
    daily_cols_full: list[list[float]] = []
    daily_cols_oos: list[list[float]] = []

    for var_name, params, signals in variants:
        raw_horizons = research_ledger.evaluate_raw_signal_horizons(
            bars=bars,
            signals=signals,
            bar_minutes=bar_minutes,
            horizons_minutes=(bar_minutes, 15, 60) if bar_minutes == 5 else (15, 30, 60),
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
            initial_capital=INITIAL_CAPITAL_BRL,
        )
        bt_2x = execution_model.run_unified_backtest(
            bars=bars,
            signals=signals,
            symbol=symbol,
            spec_overrides=spec_overrides,
            units=1,
            spread_ticks=3.0,
            max_hold_bars=max_hold_bars,
            initial_capital=INITIAL_CAPITAL_BRL,
        )
        bt_3x = execution_model.run_unified_backtest(
            bars=bars,
            signals=signals,
            symbol=symbol,
            spec_overrides=spec_overrides,
            units=1,
            spread_ticks=5.0,
            max_hold_bars=max_hold_bars,
            initial_capital=INITIAL_CAPITAL_BRL,
        )

        tr_1x = _filter_intraday_trades(bt_1x["trades"])
        tr_2x = _filter_intraday_trades(bt_2x["trades"])
        tr_3x = _filter_intraday_trades(bt_3x["trades"])

        tr_is_1x = [t for t in tr_1x if str(t.get("entry_time", ""))[:10] in is_sessions]
        tr_oos_1x = [t for t in tr_1x if str(t.get("entry_time", ""))[:10] in oos_set]
        tr_oos_2x = [t for t in tr_2x if str(t.get("entry_time", ""))[:10] in oos_set]
        tr_oos_3x = [t for t in tr_3x if str(t.get("entry_time", ""))[:10] in oos_set]

        d_full = _daily_returns_from_trades(tr_1x, all_sessions)
        d_oos = _daily_returns_from_trades(tr_oos_1x, oos_sessions)
        daily_cols_full.append(d_full)
        daily_cols_oos.append(d_oos)

        variant_results.append({
            "name": var_name,
            "params": params,
            "raw_horizons_stage1": raw_horizons["horizons"],
            "is_net_pnl_brl": round(sum(t["net_pnl"] for t in tr_is_1x), 2),
            "full_1x": {
                "trades": len(tr_1x),
                "gross_pnl_brl": round(sum(t["gross_pnl"] for t in tr_1x), 2),
                "fees_brl": round(sum(t["fees"] for t in tr_1x), 2),
                "net_pnl_brl": round(sum(t["net_pnl"] for t in tr_1x), 2),
            },
            "full_2x_net_pnl_brl": round(sum(t["net_pnl"] for t in tr_2x), 2),
            "full_3x_net_pnl_brl": round(sum(t["net_pnl"] for t in tr_3x), 2),
            "oos_1x": {
                "trades": len(tr_oos_1x),
                "gross_pnl_brl": round(sum(t["gross_pnl"] for t in tr_oos_1x), 2),
                "fees_brl": round(sum(t["fees"] for t in tr_oos_1x), 2),
                "net_pnl_brl": round(sum(t["net_pnl"] for t in tr_oos_1x), 2),
            },
            "oos_2x_net_pnl_brl": round(sum(t["net_pnl"] for t in tr_oos_2x), 2),
            "oos_3x_net_pnl_brl": round(sum(t["net_pnl"] for t in tr_oos_3x), 2),
            "trades_full_1x": tr_1x,
            "trades_oos_1x": tr_oos_1x,
        })

    # Seleção estritamente IN-SAMPLE (nunca olha o OOS para escolher o candidato)
    best_is_idx = max(range(len(variant_results)), key=lambda idx: variant_results[idx]["is_net_pnl_brl"])
    chosen = variant_results[best_is_idx]

    # Estabilidade paramétrica na vizinhança (quantas variantes permanecem líquidas > 0 no OOS)
    pos_oos_variants = sum(1 for v in variant_results if v["oos_1x"]["net_pnl_brl"] > 0.0)
    param_stability_rate = round(pos_oos_variants / max(1, len(variant_results)), 4)

    # Matrizes T x M
    mat_full_txm = [[daily_cols_full[m][t] for m in range(len(variants))] for t in range(len(all_sessions))]
    mat_oos_txm = [[daily_cols_oos[m][t] for m in range(len(variants))] for t in range(len(oos_sessions))]

    # Contabilização CUMULATIVA honesta de tentativas no Trial Ledger
    prior_trials = research_ledger.cumulative_trial_count(symbol=symbol)
    cum_trials = prior_trials + len(variants)

    oos_rets = daily_cols_oos[best_is_idx]
    val_oos: dict[str, Any] | None = None
    if len(oos_rets) >= 8 and any(r != 0.0 for r in oos_rets):
        val_oos = validation.full_validation_suite(
            returns=oos_rets,
            n_trials=cum_trials,
            benchmark_sr=0.0,
            returns_matrix=mat_oos_txm if len(mat_oos_txm) >= 8 else None,
            cpcv_groups=6,
            cpcv_test_groups=2,
            purge=1,
            embargo=1,
        )

    full_rets = daily_cols_full[best_is_idx]
    val_full: dict[str, Any] | None = None
    if len(full_rets) >= 8 and any(r != 0.0 for r in full_rets):
        val_full = validation.full_validation_suite(
            returns=full_rets,
            n_trials=cum_trials,
            benchmark_sr=0.0,
            returns_matrix=mat_full_txm if len(mat_full_txm) >= 8 else None,
            cpcv_groups=6,
            cpcv_test_groups=2,
            purge=1,
            embargo=1,
        )

    is_pnls = [t["net_pnl"] for t in chosen["trades_full_1x"] if str(t.get("entry_time", ""))[:10] in is_sessions]
    exp_avg_pnl = (sum(is_pnls) / len(is_pnls)) if is_pnls else 0.0
    oos_pnls = [t["net_pnl"] for t in chosen["trades_oos_1x"]]
    decay = drift_monitor.detect_sequential_edge_decay(
        pnls=oos_pnls,
        expected_avg_pnl=exp_avg_pnl,
        min_observations=10,
    )

    regime_oos = research_ledger.decompose_trades_by_regime(bars, chosen["trades_oos_1x"], regimes=regimes, symbol=symbol)
    regime_full = research_ledger.decompose_trades_by_regime(bars, chosen["trades_full_1x"], regimes=regimes, symbol=symbol)

    ledger_entry = research_ledger.record_trial({
        "hypothesis_id": hypothesis_id,
        "symbol": symbol,
        "broker": str(cost_cfg["broker"]),
        "dataset_sha256": dataset_sha256,
        "seed": SEED,
        "cumulative_n_trials": cum_trials,
        "costs_validated": bool(cost_cfg["validated"]),
        "gross_pnl_brl": chosen["oos_1x"]["gross_pnl_brl"],
        "total_fees_brl": chosen["oos_1x"]["fees_brl"],
        "net_pnl_brl": chosen["oos_1x"]["net_pnl_brl"],
        "stress_2x_net_pnl_brl": chosen["oos_2x_net_pnl_brl"],
        "trades_count": chosen["oos_1x"]["trades"],
        "oos_sample_n": len(oos_sessions),
        "sharpe": val_oos["psr"]["sharpe"] if val_oos else None,
        "psr": val_oos["psr"]["psr"] if val_oos else None,
        "dsr": val_oos["dsr"]["dsr"] if val_oos else None,
        "min_trl": val_oos["min_trl"]["min_trl"] if val_oos else None,
        "min_trl_sufficient": bool(val_oos["min_trl"]["sufficient"]) if val_oos else False,
        "cpcv_positive_rate": val_oos["cpcv"]["positive_path_rate"] if val_oos else None,
        "pbo": val_oos["pbo"]["pbo"] if (val_oos and val_oos["pbo"]) else None,
        "edge_decay_detected": bool(decay["decay_detected"]),
        "regime_breakdown": regime_oos,
        "params": {**chosen["params"], "param_stability_oos_rate": param_stability_rate},
    })

    return {
        "hypothesis_id": hypothesis_id,
        "symbol": symbol,
        "broker": cost_cfg["broker"],
        "costs_validated": bool(cost_cfg["validated"]),
        "sessions_total": len(all_sessions),
        "sessions_is": len(is_sessions),
        "sessions_oos": len(oos_sessions),
        "cumulative_n_trials": cum_trials,
        "param_stability_oos_rate": param_stability_rate,
        "selected_in_sample": {
            "name": chosen["name"],
            "params": chosen["params"],
            "raw_horizons_stage1": chosen["raw_horizons_stage1"],
            "is_net_pnl_brl": chosen["is_net_pnl_brl"],
            "full_1x": chosen["full_1x"],
            "full_2x_net_pnl_brl": chosen["full_2x_net_pnl_brl"],
            "full_3x_net_pnl_brl": chosen["full_3x_net_pnl_brl"],
            "oos_1x": chosen["oos_1x"],
            "oos_2x_net_pnl_brl": chosen["oos_2x_net_pnl_brl"],
            "oos_3x_net_pnl_brl": chosen["oos_3x_net_pnl_brl"],
        },
        "validation_oos": val_oos,
        "validation_full": val_full,
        "sequential_edge_decay_oos": decay,
        "regime_breakdown_oos": regime_oos,
        "regime_breakdown_full": regime_full,
        "ledger_verdict": ledger_entry,
        "orders_enabled": False,
    }


def main() -> None:
    random.seed(SEED)
    campaign_db_dir = ROOT / "data" / "research_campaigns" / "campaign_20261211_ohlcv_seed42_db"
    campaign_db_dir.mkdir(parents=True, exist_ok=True)
    db_file = campaign_db_dir / "prumo.sqlite3"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_file) + suffix)
        if p.exists():
            p.unlink()
    os.environ["PRUMO_DATA_DIR"] = str(campaign_db_dir)

    win_1m_csv = ROOT / "data" / "WINFUT_1min.csv"
    wdo_1m_csv = ROOT / "data" / "WDOFUT_1min.csv"
    config_dir = ROOT / "config"
    manifesto_sha = research_ledger.sha256_file(ROOT / "MANIFESTO_PRUMO_QUANT.md")

    win_hygiene = research_ledger.audit_csv_hygiene(win_1m_csv, "WIN")
    wdo_hygiene = research_ledger.audit_csv_hygiene(wdo_1m_csv, "WDO")

    win_1m = batch_research.load_ohlcv_csv(win_1m_csv)
    wdo_1m = batch_research.load_ohlcv_csv(wdo_1m_csv)

    # Reamostragem causal alinhada a cada pregão regular da B3 (zero vazamento entre dias)
    win_5m = research_ledger.resample_ohlcv_by_session(win_1m, 5, symbol="WIN")
    win_15m = research_ledger.resample_ohlcv_by_session(win_1m, 15, symbol="WIN")
    wdo_5m = research_ledger.resample_ohlcv_by_session(wdo_1m, 5, symbol="WDO")

    win_regimes_5m = research_ledger.classify_bar_regimes(win_5m, symbol="WIN")
    win_regimes_15m = research_ledger.classify_bar_regimes(win_15m, symbol="WIN")
    wdo_regimes_5m = research_ledger.classify_bar_regimes(wdo_5m, symbol="WDO")

    win_cost = broker_costs.resolve_broker_costs(config_dir, symbol="WIN", broker_id="inter")
    wdo_cost = broker_costs.resolve_broker_costs(config_dir, symbol="WDO", broker_id="inter")

    # Pré-registro formal com justificativa econômica causal ANTES dos backtests
    h1 = research_ledger.register_hypothesis({
        "hypothesis_id": "hyp-win-ohlcv-orb15-vwap-be1r-20261211",
        "symbol": "WIN",
        "signal_family": "ORB15_VWAP_VOL_BE1R",
        "timeframe": "5m_from_1m_ohlcv",
        "economic_rationale": "Fluxo institucional na abertura B3 (09:00-09:15) cria desequilíbrio de liquidez pós-leilão; rompimento confirmado por VWAP e volume financeiro acima da média captura continuação direcional com proteção causal em 1R.",
        "expected_horizon_bars": 36,
        "pre_cost_edge_claim": "Assimetria direcional bruta positiva nos horizontes 15m e 60m superando fricção de 1 tick + R$ 0,60 round-turn.",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_hygiene["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"payoff_r": [2.0, 3.0], "vol_mult": [1.1, 1.2], "cutoff_hhmm": [1200]},
    })

    h2 = research_ledger.register_hypothesis({
        "hypothesis_id": "hyp-win-ohlcv-tarde-meanrev-5m-20261211",
        "symbol": "WIN",
        "signal_family": "WIN_5M_TARDE_MEANREV",
        "timeframe": "5m_from_1m_ohlcv",
        "economic_rationale": "No pregão da tarde (13:00-16:15 BRT), menor fluxo direcional institucional favorece absorção por formadores de mercado em desvios extremos de Z-score (>= 2.0 sigma) com candle de rejeição.",
        "expected_horizon_bars": 20,
        "pre_cost_edge_claim": "Retorno bruto positivo em 15m-60m após exaustão intradiária com stop limitado a 250 pts.",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_hygiene["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"z_thresh": [2.0, 2.2], "payoff_r": [1.5, 2.0], "stop_cap_pts": [250.0]},
    })

    h3 = research_ledger.register_hypothesis({
        "hypothesis_id": "hyp-win-ohlcv-manha-pullback-15m-20261211",
        "symbol": "WIN",
        "signal_family": "WIN_15M_MANHA_PULLBACK",
        "timeframe": "15m_from_1m_ohlcv",
        "economic_rationale": "Rebalanceamento de carteiras e fluxo de abertura na manhã (09:30-12:00 BRT) sustenta tendências de 15m; pullbacks rasos à EMA9 contra realizações pontuais oferecem entrada líquida com menor giro.",
        "expected_horizon_bars": 12,
        "pre_cost_edge_claim": "Retorno bruto direcional positivo em 15m-60m na manhã com baixa diluição por custos.",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_hygiene["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"slope_thresh": [0.6, 0.8], "payoff_r": [1.5, 2.0], "stop_cap_pts": [250.0]},
    })

    h4 = research_ledger.register_hypothesis({
        "hypothesis_id": "hyp-wdo-ohlcv-orb15-failclosed-20261211",
        "symbol": "WDO",
        "signal_family": "ORB15_VWAP_VOL_BE1R",
        "timeframe": "5m_from_1m_ohlcv",
        "economic_rationale": "Controle científico fail-closed em WDO (OHLCV completo): avalia comportamento pré-custo de rompimento de abertura com VWAP/volume mantendo bloqueio obrigatório enquanto costs_validated=false.",
        "expected_horizon_bars": 36,
        "pre_cost_edge_claim": "Controle negativo/fail-closed: sem auditoria tarifária validada de WDO, o portão deve manter AGUARDAR.",
        "cost_profile_broker": "inter",
        "dataset_sha256": wdo_hygiene["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"payoff_r": [2.0, 3.0], "vol_mult": [1.1, 1.2], "min_stop_pts": [3.0]},
    })

    # H1: WIN 5m OHLCV ORB15 + VWAP + Vol + BE1R (4 variantes -> n_trials=4)
    h1_variants = []
    for payoff_r in (2.0, 3.0):
        for vol_mult in (1.1, 1.2):
            raw_sigs = batch_research.generate_orb15_vwap_signals(
                win_5m,
                cutoff_hhmm=1200,
                payoff_r=payoff_r,
                vol_mult=vol_mult,
                min_rng_pct=0.0015,
                max_rng_pct=0.0080,
                min_stop_pts=15.0,
            )
            adapted = execution_model.adapt_orb15_signals_for_backtest(win_5m, raw_sigs, tick_size=5.0)
            h1_variants.append((f"orb15_r{payoff_r}_v{vol_mult}", {"payoff_r": payoff_r, "vol_mult": vol_mult}, adapted))
    res_h1 = _evaluate_grid(
        bars=win_5m,
        bar_minutes=5,
        symbol="WIN",
        point_value_brl=0.20,
        cost_cfg=win_cost,
        variants=h1_variants,
        regimes=win_regimes_5m,
        hypothesis_id=h1["hypothesis_id"],
        dataset_sha256=win_hygiene["dataset_sha256"],
        max_hold_bars=36,
    )

    # H2: WIN 5m OHLCV Tarde Mean-Reversion (4 variantes -> n_trials cumulativo=8)
    h2_variants = []
    for z_thr in (2.0, 2.2):
        for payoff_r in (1.5, 2.0):
            sigs = batch_research._signals_tarde_meanrev_5m(
                win_5m,
                z_thresh=z_thr,
                stop_atr=1.5,
                payoff_r=payoff_r,
                stop_cap_pts=250.0,
            )
            h2_variants.append((f"tarde_z{z_thr}_r{payoff_r}", {"z_thresh": z_thr, "payoff_r": payoff_r}, sigs))
    res_h2 = _evaluate_grid(
        bars=win_5m,
        bar_minutes=5,
        symbol="WIN",
        point_value_brl=0.20,
        cost_cfg=win_cost,
        variants=h2_variants,
        regimes=win_regimes_5m,
        hypothesis_id=h2["hypothesis_id"],
        dataset_sha256=win_hygiene["dataset_sha256"],
        max_hold_bars=20,
    )

    # H3: WIN 15m OHLCV Manhã Pullback (4 variantes -> n_trials cumulativo=12)
    h3_variants = []
    for slope_thr in (0.6, 0.8):
        for payoff_r in (1.5, 2.0):
            sigs = batch_research._signals_manha_pullback_15m(
                win_15m,
                stop_atr=1.5,
                payoff_r=payoff_r,
                stop_cap_pts=250.0,
                slope_thresh=slope_thr,
            )
            h3_variants.append((f"manha15m_s{slope_thr}_r{payoff_r}", {"slope_thresh": slope_thr, "payoff_r": payoff_r}, sigs))
    res_h3 = _evaluate_grid(
        bars=win_15m,
        bar_minutes=15,
        symbol="WIN",
        point_value_brl=0.20,
        cost_cfg=win_cost,
        variants=h3_variants,
        regimes=win_regimes_15m,
        hypothesis_id=h3["hypothesis_id"],
        dataset_sha256=win_hygiene["dataset_sha256"],
        max_hold_bars=12,
    )

    # H4: WDO 5m OHLCV ORB15 controle fail-closed (4 variantes -> n_trials WDO=4)
    h4_variants = []
    for payoff_r in (2.0, 3.0):
        for vol_mult in (1.1, 1.2):
            raw_sigs = batch_research.generate_orb15_vwap_signals(
                wdo_5m,
                cutoff_hhmm=1200,
                payoff_r=payoff_r,
                vol_mult=vol_mult,
                min_rng_pct=0.0010,
                max_rng_pct=0.0100,
                min_stop_pts=3.0,
            )
            adapted = execution_model.adapt_orb15_signals_for_backtest(wdo_5m, raw_sigs, tick_size=0.5)
            h4_variants.append((f"wdo_orb15_r{payoff_r}_v{vol_mult}", {"payoff_r": payoff_r, "vol_mult": vol_mult}, adapted))
    res_h4 = _evaluate_grid(
        bars=wdo_5m,
        bar_minutes=5,
        symbol="WDO",
        point_value_brl=10.0,
        cost_cfg=wdo_cost,
        variants=h4_variants,
        regimes=wdo_regimes_5m,
        hypothesis_id=h4["hypothesis_id"],
        dataset_sha256=wdo_hygiene["dataset_sha256"],
        max_hold_bars=36,
    )

    experiments = [res_h1, res_h2, res_h3, res_h4]
    any_approved = any(exp["ledger_verdict"]["approved_for_paper"] for exp in experiments)
    ledger_snapshot = research_ledger.list_trials(limit=100)

    report = {
        "campaign_id": "campaign_20261211_ohlcv_seed42",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": _git_head(),
        "manifesto_sha256": manifesto_sha,
        "seed": SEED,
        "fail_closed": True,
        "orders_enabled": False,
        "any_approved_for_paper": any_approved,
        "any_approved_for_live": False,
        "decision_global": "CANDIDATO_PAPER" if any_approved else "AGUARDAR",
        "data_hygiene": {
            "WIN_1m": win_hygiene,
            "WDO_1m": wdo_hygiene,
            "resampled_bars": {
                "WIN_5m": len(win_5m),
                "WIN_15m": len(win_15m),
                "WDO_5m": len(wdo_5m),
            },
        },
        "cost_profiles": {
            "WIN": win_cost,
            "WDO": wdo_cost,
        },
        "experiments": experiments,
        "trial_ledger_summary": {
            "total_records": ledger_snapshot["total_trials"],
            "cumulative_win_trials": research_ledger.cumulative_trial_count(symbol="WIN"),
            "cumulative_wdo_trials": research_ledger.cumulative_trial_count(symbol="WDO"),
            "verdicts": [
                {
                    "trial_id": item["trial_id"],
                    "hypothesis_id": item["hypothesis_id"],
                    "symbol": item["symbol"],
                    "cumulative_n_trials": item["cumulative_n_trials"],
                    "trades_oos": item["trades_count"],
                    "gross_pnl_brl": item["gross_pnl_brl"],
                    "total_fees_brl": item["total_fees_brl"],
                    "net_pnl_brl": item["net_pnl_brl"],
                    "stress_2x_net_pnl_brl": item["stress_2x_net_pnl_brl"],
                    "dsr": item["dsr"],
                    "min_trl": item["min_trl"],
                    "cpcv_positive_rate": item["cpcv_positive_rate"],
                    "pbo": item["pbo"],
                    "edge_decay_detected": item["edge_decay_detected"],
                    "verdict": item["verdict"],
                    "blockers": item["blockers"],
                }
                for item in ledger_snapshot["items"]
            ],
        },
    }

    out_path = ROOT / "data" / "campaign_20261211_ohlcv_seed42_report.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(json.dumps({
        "out_path": str(out_path),
        "git_commit": report["git_commit"],
        "manifesto_sha256": manifesto_sha,
        "decision_global": report["decision_global"],
        "orders_enabled": report["orders_enabled"],
        "resampled_bars": report["data_hygiene"]["resampled_bars"],
        "win_1m_hygiene": {k: win_hygiene[k] for k in ("valid_unique_bars", "total_sessions", "first_session", "last_session", "ohlc_violations", "intraday_jumps_count", "session_gaps_count", "hygiene_ok")},
        "wdo_1m_hygiene": {k: wdo_hygiene[k] for k in ("valid_unique_bars", "total_sessions", "first_session", "last_session", "ohlc_violations", "intraday_jumps_count", "session_gaps_count", "hygiene_ok")},
        "summary": report["trial_ledger_summary"],
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
