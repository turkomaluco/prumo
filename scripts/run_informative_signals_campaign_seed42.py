"""Campanha Científica 2 (Ciclo 5) — Fontes de Sinal Informativas Causais via Parquet/DuckDB (8 GB RAM).

Cumpre item por item o MANIFESTO PRUMO QUANT:
- Ingestão de CSVs brutos imutáveis em Parquet particionado (`year/month`) com DuckDB (`memory_limit='1GB'`, `threads=2`)
  e bloqueio automático de pregões defeituosos (`market_store.py`).
- Pré-registro SHA-256 obrigatório com justificativa econômica causal explícita (quem está do outro lado,
  fricção explorada e motivo de persistência).
- Estágio 1: Filtro rápido de sinal bruto nos horizontes 1, 5, 15 e 60 minutos + custos reais Inter +
  slippage adverso 1x/2x/3x + zeragem compulsória B3 (18:10 WIN) + daily stop R$ 75 + trava de 3 perdas seguidas.
- Estágio 2: DSR contabilizando `n_trials` CUMULATIVO desde o Ciclo 3 (`PRIOR_WIN_TRIALS = 12` + novas grades),
  MinTRL dominante + piso OOS >= 30, CPCV com purge/embargo >= 0,60, PBO (T x M) < 0,40 e estabilidade paramétrica.
- Estágio 3: OOS cronológico 60/40 e quebra em 4 dimensões de regime (volatilidade, tendência/range, janela, vencimento B3).
- Estágio 4: Vigilância sequencial de edge decay (Page-Hinkley + CUSUM unilateral).
- Estágio 5: Registro imutável no Trial Ledger (`AGUARDAR` se qualquer critério falhar; `orders_enabled=False`).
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
# Tentativas WIN já consumidas na campanha OHLCV do Ciclo 3 (nunca zeramos o Trial Ledger!)
PRIOR_WIN_TRIALS = 12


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


def _daily_returns_from_trades(
    trades: list[dict[str, Any]],
    sessions: list[str],
    capital_brl: float = INITIAL_CAPITAL_BRL,
) -> list[float]:
    pnl_by_day: dict[str, float] = {d: 0.0 for d in sessions}
    for tr in trades:
        day = str(tr.get("entry_time", ""))[:10]
        if day in pnl_by_day:
            pnl_by_day[day] += float(tr.get("net_pnl", 0.0))
    return [round(pnl_by_day[d] / capital_brl, 8) for d in sessions]


def _run_family_pipeline(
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

    horizons = (1, 5, 15, 60) if bar_minutes == 1 else (5, 15, 60)
    variant_results: list[dict[str, Any]] = []
    daily_cols_oos: list[list[float]] = []

    for var_name, params, signals in variants:
        raw_h = research_ledger.evaluate_raw_signal_horizons(
            bars=bars,
            signals=signals,
            bar_minutes=bar_minutes,
            horizons_minutes=horizons,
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
            spread_ticks=3.0,
            max_hold_bars=max_hold_bars,
            initial_capital=INITIAL_CAPITAL_BRL,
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
            spread_ticks=5.0,
            max_hold_bars=max_hold_bars,
            initial_capital=INITIAL_CAPITAL_BRL,
            force_intraday_flat=True,
            daily_max_loss_brl=DAILY_MAX_LOSS_BRL,
            max_consecutive_losses_per_day=MAX_CONSECUTIVE_LOSSES_DAY,
        )

        tr_1x = bt_1x["trades"]
        tr_is_1x = [t for t in tr_1x if str(t.get("entry_time", ""))[:10] in is_set]
        tr_oos_1x = [t for t in tr_1x if str(t.get("entry_time", ""))[:10] in oos_set]
        tr_oos_2x = [t for t in bt_2x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]
        tr_oos_3x = [t for t in bt_3x["trades"] if str(t.get("entry_time", ""))[:10] in oos_set]

        d_oos = _daily_returns_from_trades(tr_oos_1x, oos_sessions)
        daily_cols_oos.append(d_oos)

        variant_results.append({
            "name": var_name,
            "params": params,
            "signals_count": len(signals),
            "stage1_raw_horizons": raw_h["horizons"],
            "is_net_pnl_brl": round(sum(t["net_pnl"] for t in tr_is_1x), 2),
            "oos_1x": {
                "trades": len(tr_oos_1x),
                "gross_pnl_brl": round(sum(t["gross_pnl"] for t in tr_oos_1x), 2),
                "fees_brl": round(sum(t["fees"] for t in tr_oos_1x), 2),
                "net_pnl_brl": round(sum(t["net_pnl"] for t in tr_oos_1x), 2),
            },
            "oos_2x_net_pnl_brl": round(sum(t["net_pnl"] for t in tr_oos_2x), 2),
            "oos_3x_net_pnl_brl": round(sum(t["net_pnl"] for t in tr_oos_3x), 2),
            "trades_is_1x": tr_is_1x,
            "trades_oos_1x": tr_oos_1x,
        })

    # Escolha estritamente IN-SAMPLE
    best_is_idx = max(range(len(variant_results)), key=lambda idx: variant_results[idx]["is_net_pnl_brl"])
    chosen = variant_results[best_is_idx]
    pos_oos_variants = sum(1 for v in variant_results if v["oos_1x"]["net_pnl_brl"] > 0.0)
    param_stability = round(pos_oos_variants / max(1, len(variant_results)), 4)

    new_cum_trials = cumulative_offset + len(variants)
    mat_oos_txm = [[daily_cols_oos[m][t] for m in range(len(variants))] for t in range(len(oos_sessions))]
    oos_rets = daily_cols_oos[best_is_idx]

    val_oos: dict[str, Any] | None = None
    if len(oos_rets) >= 8 and any(r != 0.0 for r in oos_rets):
        val_oos = validation.full_validation_suite(
            returns=oos_rets,
            n_trials=new_cum_trials,
            benchmark_sr=0.0,
            returns_matrix=mat_oos_txm if len(mat_oos_txm) >= 8 else None,
            cpcv_groups=6,
            cpcv_test_groups=2,
            purge=1,
            embargo=1,
        )

    is_pnls = [t["net_pnl"] for t in chosen["trades_is_1x"]]
    exp_avg_pnl = (sum(is_pnls) / len(is_pnls)) if is_pnls else 0.0
    oos_pnls = [t["net_pnl"] for t in chosen["trades_oos_1x"]]
    decay = drift_monitor.detect_sequential_edge_decay(pnls=oos_pnls, expected_avg_pnl=exp_avg_pnl, min_observations=10)

    regime_oos = research_ledger.decompose_trades_by_regime(bars, chosen["trades_oos_1x"], regimes=regimes, symbol=symbol)

    ledger_entry = research_ledger.record_trial({
        "hypothesis_id": hypothesis_id,
        "symbol": symbol,
        "broker": str(cost_cfg["broker"]),
        "dataset_sha256": dataset_sha256,
        "seed": SEED,
        "cumulative_n_trials": new_cum_trials,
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
        "params": {**chosen["params"], "param_stability_oos_rate": param_stability},
    })

    return {
        "hypothesis_id": hypothesis_id,
        "symbol": symbol,
        "bar_minutes": bar_minutes,
        "sessions_total": len(all_sessions),
        "sessions_is": len(is_set),
        "sessions_oos": len(oos_sessions),
        "cumulative_n_trials": new_cum_trials,
        "param_stability_oos_rate": param_stability,
        "selected_in_sample": {
            "name": chosen["name"],
            "params": chosen["params"],
            "signals_count": chosen["signals_count"],
            "stage1_raw_horizons": chosen["stage1_raw_horizons"],
            "is_net_pnl_brl": chosen["is_net_pnl_brl"],
            "oos_1x": chosen["oos_1x"],
            "oos_2x_net_pnl_brl": chosen["oos_2x_net_pnl_brl"],
            "oos_3x_net_pnl_brl": chosen["oos_3x_net_pnl_brl"],
        },
        "validation_oos": val_oos,
        "sequential_edge_decay_oos": decay,
        "regime_breakdown_oos": regime_oos,
        "ledger_verdict": ledger_entry,
        "orders_enabled": False,
    }, new_cum_trials


def main() -> None:
    random.seed(SEED)
    store_root = ROOT / "data" / "parquet_store"
    db_dir = ROOT / "data" / "research_campaigns" / "campaign_20261211_informative_seed42_db"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_file = db_dir / "prumo.sqlite3"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_file) + suffix)
        if p.exists():
            p.unlink()
    os.environ["PRUMO_DATA_DIR"] = str(db_dir)

    manifesto_sha = research_ledger.sha256_file(ROOT / "MANIFESTO_PRUMO_QUANT.md")
    win_csv = ROOT / "data" / "WINFUT_1min.csv"
    wdo_csv = ROOT / "data" / "WDOFUT_1min.csv"

    # Ingestão em Parquet particionado via DuckDB (memory_limit='1GB', threads=2) com bloqueio de pregões defeituosos
    win_ing = market_store.ingest_csv_to_partitioned_parquet(win_csv, "WIN", store_root, min_bars_per_session=30)
    wdo_ing = market_store.ingest_csv_to_partitioned_parquet(wdo_csv, "WDO", store_root, min_bars_per_session=30)

    win_1m_clean = market_store.query_clean_bars(store_root, "WIN", exclude_blocked_sessions=True)
    wdo_1m_clean = market_store.query_clean_bars(store_root, "WDO", exclude_blocked_sessions=True)

    win_5m_clean = research_ledger.resample_ohlcv_by_session(win_1m_clean, 5, symbol="WIN")
    wdo_5m_clean = research_ledger.resample_ohlcv_by_session(wdo_1m_clean, 5, symbol="WDO")

    win_regimes_1m = research_ledger.classify_bar_regimes(win_1m_clean, symbol="WIN")
    win_regimes_5m = research_ledger.classify_bar_regimes(win_5m_clean, symbol="WIN")

    win_cost = broker_costs.resolve_broker_costs(ROOT / "config", symbol="WIN", broker_id="inter")

    # Pré-registro formal com mecanismo econômico causal (Seção 3 do Manifesto)
    h5 = research_ledger.register_hypothesis({
        "hypothesis_id": "hyp-win-wdo-lead-1m-20261211",
        "symbol": "WIN",
        "signal_family": "CROSS_ASSET_WDO_LEAD_WIN_1M",
        "timeframe": "1m_parquet_clean",
        "economic_rationale": "Tesourarias e estrangeiros reprecificam choques de juros/risco-Brasil primeiro no WDO; o WIN reage com defasagem de minutos por arbitragem de carteira à vista/ETF, gerando resposta inversa previsível quando o choque cambial ocorre com volume acima da média.",
        "expected_horizon_bars": 15,
        "pre_cost_edge_claim": "Choque >= 2.0 sigma em 3m no WDO com volume gera retorno bruto inverso positivo no WIN nos horizontes 1m, 5m e 15m.",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_ing["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"z_thresh": [2.2, 2.8], "payoff_r": [1.5, 2.0], "lookback": [3]},
    })

    h6 = research_ledger.register_hypothesis({
        "hypothesis_id": "hyp-win-wdo-lead-5m-20261211",
        "symbol": "WIN",
        "signal_family": "CROSS_ASSET_WDO_LEAD_WIN_5M",
        "timeframe": "5m_parquet_clean",
        "economic_rationale": "Em barras de 5m, o ruído microestrutural é menor e movimentos cambiais sustentados com alto volume no WDO refletem realocação institucional real de risco-Brasil, conduzindo ajuste inverso no WIN sem giro excessivo.",
        "expected_horizon_bars": 12,
        "pre_cost_edge_claim": "Choque >= 1.8-2.2 sigma em 5m no WDO gera retorno líquido positivo no WIN superando custos Inter e estresse 2x.",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_ing["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"z_thresh": [1.8, 2.2], "payoff_r": [1.5, 2.0], "lookback": [2]},
    })

    h7 = research_ledger.register_hypothesis({
        "hypothesis_id": "hyp-win-volume-absorption-5m-20261211",
        "symbol": "WIN",
        "signal_family": "VOLUME_ABSORPTION_CLIMAX_5M",
        "timeframe": "5m_parquet_clean",
        "economic_rationale": "Liquidez passiva institucional (ordens iceberg/formadores de mercado) absorve fluxo agressor de varejo/stops em clímax de volume >= 2.2x média, produzindo pavios de rejeição >= 55% seguidos de reversão de curto prazo.",
        "expected_horizon_bars": 12,
        "pre_cost_edge_claim": "Rejeições com clímax de volume exibem retorno bruto positivo em 5m/15m após exaustão de liquidez agressora.",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_ing["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"vol_mult": [2.2, 2.8], "payoff_r": [1.5, 2.0], "min_wick_ratio": [0.55]},
    })

    h8 = research_ledger.register_hypothesis({
        "hypothesis_id": "hyp-win-opening-auction-gap-5m-20261211",
        "symbol": "WIN",
        "signal_family": "OPENING_AUCTION_GAP_5M",
        "timeframe": "5m_parquet_clean",
        "economic_rationale": "Ordens acumuladas no leilão de abertura B3 geram desequilíbrio transitório (gap moderado 0.25%-1.50%) sobre livro raso nos primeiros minutos; excluindo dias de vencimento/rolagem B3, a perda/rompimento da 1ª barra sinaliza absorção (fade) ou continuidade institucional.",
        "expected_horizon_bars": 18,
        "pre_cost_edge_claim": "Desequilíbrios de leilão fora de vencimento B3 geram assimetria bruta em 15m e 60m.",
        "cost_profile_broker": "inter",
        "dataset_sha256": win_ing["dataset_sha256"],
        "seed": SEED,
        "parameter_bounds": {"mode": ["fade", "continuation"], "payoff_r": [1.5, 2.2]},
    })

    cum = PRIOR_WIN_TRIALS

    # H5: WIN x WDO Lead-Lag 1m (4 variantes -> cum=16)
    h5_vars = []
    for z_thr in (2.2, 2.8):
        for payoff_r in (1.5, 2.0):
            sigs = informative_signals.generate_wdo_lead_win_signals(
                win_1m_clean, wdo_1m_clean, lookback=3, vol_window=20, z_thresh=z_thr, payoff_r=payoff_r, cooldown_bars=15
            )
            h5_vars.append((f"wdo_lead_1m_z{z_thr}_r{payoff_r}", {"z_thresh": z_thr, "payoff_r": payoff_r}, sigs))
    res_h5, cum = _run_family_pipeline(
        bars=win_1m_clean, bar_minutes=1, symbol="WIN", point_value_brl=0.20, cost_cfg=win_cost,
        variants=h5_vars, regimes=win_regimes_1m, hypothesis_id=h5["hypothesis_id"],
        dataset_sha256=win_ing["dataset_sha256"], cumulative_offset=cum, max_hold_bars=30,
    )

    # H6: WIN x WDO Lead-Lag 5m (4 variantes -> cum=20)
    h6_vars = []
    for z_thr in (1.8, 2.2):
        for payoff_r in (1.5, 2.0):
            sigs = informative_signals.generate_wdo_lead_win_signals(
                win_5m_clean, wdo_5m_clean, lookback=2, vol_window=20, z_thresh=z_thr, payoff_r=payoff_r, cooldown_bars=6
            )
            h6_vars.append((f"wdo_lead_5m_z{z_thr}_r{payoff_r}", {"z_thresh": z_thr, "payoff_r": payoff_r}, sigs))
    res_h6, cum = _run_family_pipeline(
        bars=win_5m_clean, bar_minutes=5, symbol="WIN", point_value_brl=0.20, cost_cfg=win_cost,
        variants=h6_vars, regimes=win_regimes_5m, hypothesis_id=h6["hypothesis_id"],
        dataset_sha256=win_ing["dataset_sha256"], cumulative_offset=cum, max_hold_bars=18,
    )

    # H7: Absorção de Volume + Pavio 5m (4 variantes -> cum=24)
    h7_vars = []
    for vol_m in (2.2, 2.8):
        for payoff_r in (1.5, 2.0):
            sigs = informative_signals.generate_volume_absorption_signals(
                win_5m_clean, vol_window=20, vol_mult=vol_m, min_wick_ratio=0.55, payoff_r=payoff_r, cooldown_bars=6
            )
            h7_vars.append((f"vol_abs_5m_v{vol_m}_r{payoff_r}", {"vol_mult": vol_m, "payoff_r": payoff_r}, sigs))
    res_h7, cum = _run_family_pipeline(
        bars=win_5m_clean, bar_minutes=5, symbol="WIN", point_value_brl=0.20, cost_cfg=win_cost,
        variants=h7_vars, regimes=win_regimes_5m, hypothesis_id=h7["hypothesis_id"],
        dataset_sha256=win_ing["dataset_sha256"], cumulative_offset=cum, max_hold_bars=18,
    )

    # H8: Leilão / Gap de Abertura B3 com filtro de vencimento (4 variantes -> cum=28)
    h8_vars = []
    for mode in ("fade", "continuation"):
        for payoff_r in (1.5, 2.2):
            sigs = informative_signals.generate_opening_auction_gap_signals(
                win_5m_clean, symbol="WIN", mode=mode, payoff_r=payoff_r, exclude_near_expiry=True
            )
            h8_vars.append((f"auction_{mode}_r{payoff_r}", {"mode": mode, "payoff_r": payoff_r}, sigs))
    res_h8, cum = _run_family_pipeline(
        bars=win_5m_clean, bar_minutes=5, symbol="WIN", point_value_brl=0.20, cost_cfg=win_cost,
        variants=h8_vars, regimes=win_regimes_5m, hypothesis_id=h8["hypothesis_id"],
        dataset_sha256=win_ing["dataset_sha256"], cumulative_offset=cum, max_hold_bars=24,
    )

    experiments = [res_h5, res_h6, res_h7, res_h8]
    any_approved = any(e["ledger_verdict"]["approved_for_paper"] for e in experiments)
    ledger_snap = research_ledger.list_trials(limit=100)

    report = {
        "campaign_id": "campaign_20261211_informative_parquet_seed42",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": _git_head(),
        "manifesto_sha256": manifesto_sha,
        "seed": SEED,
        "fail_closed": True,
        "orders_enabled": False,
        "any_approved_for_paper": any_approved,
        "any_approved_for_live": False,
        "decision_global": "CANDIDATO_PAPER" if any_approved else "AGUARDAR",
        "parquet_ingestion": {
            "WIN": win_ing,
            "WDO": wdo_ing,
            "clean_bars_loaded": {
                "WIN_1m": len(win_1m_clean),
                "WDO_1m": len(wdo_1m_clean),
                "WIN_5m": len(win_5m_clean),
                "WDO_5m": len(wdo_5m_clean),
            },
        },
        "experiments": experiments,
        "trial_ledger_summary": {
            "prior_win_trials": PRIOR_WIN_TRIALS,
            "cumulative_win_trials_after": cum,
            "verdicts": [
                {
                    "trial_id": item["trial_id"],
                    "hypothesis_id": item["hypothesis_id"],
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
                for item in ledger_snap["items"]
            ],
        },
    }

    out_path = ROOT / "data" / "campaign_20261211_informative_parquet_seed42_report.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(json.dumps({
        "out_path": str(out_path),
        "decision_global": report["decision_global"],
        "orders_enabled": report["orders_enabled"],
        "parquet_win": {k: win_ing[k] for k in ("parquet_partitions_count", "total_valid_bars", "clean_sessions_count", "blocked_sessions_count")},
        "parquet_wdo": {k: wdo_ing[k] for k in ("parquet_partitions_count", "total_valid_bars", "clean_sessions_count", "blocked_sessions_count")},
        "stage1_summary": {
            e["hypothesis_id"]: e["selected_in_sample"]["stage1_raw_horizons"]
            for e in experiments
        },
        "verdicts": report["trial_ledger_summary"]["verdicts"],
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
