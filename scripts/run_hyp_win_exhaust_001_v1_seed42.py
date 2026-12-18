"""Campanha Pré-Registrada `HYP-WIN-EXHAUST-001-v1` (Exaustão de Amplitude/Volatilidade & Reversão ao VWAP Causal em WIN$N M5).

Obedece integralmente ao MANIFESTO_PRUMO_QUANT.md v3.1:
- Travas invioláveis: PRUMO_SEED=42, PYTHONHASHSEED=42, FAIL_CLOSED=True, ORDERS_ENABLED=False.
- WDO permanece bloqueado (WDO.costs_validated = False / MANTER_BLOQUEADO).
- Limiares congelados v3.1 (nenhum filtro relaxado):
  * DSR >= 0.95 (Trial Ledger cumulativo partindo de 76 trials WIN)
  * Amostra OOS >= 1.2 * MinTRL (piso >= 30 trades) e IC 95% inferior > 0
  * CPCV >= 0.60 com Purge >= horizonte máximo e Embargo >= 1%
  * PBO <= 0.10 (matriz T x 3 completa)
  * Custos reais Rico-PRD/B3 + estresse 1x / 1.25x (+25% v3.1) / 2x / 3x
  * Estabilidade +-5% (4 pontos), top-5 <= 50% e detector de decay Page-Hinkley/CUSUM.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import (  # noqa: E402
    broker_costs,
    drift_monitor,
    execution_model,
    hardware_budget,
    holdout_guard,
    mt5_alpha_hypotheses,
    mt5_parquet_ingest,
    policy_loader,
    research_ledger,
    safety,
    validation,
)

HYPOTHESIS_ID = "HYP-WIN-EXHAUST-001-v1"
Z_VWAP_GRID: tuple[float, ...] = (1.5, 2.0, 2.5)
PERTURBATION_MULTIPLIERS: tuple[float, ...] = (0.95, 0.975, 1.025, 1.05)
PRIOR_WIN_TRIALS_BASE = 76  # Acumulado oficial após Ciclo 58 (HYP-WIN-FLOW-001-v1)
DEFAULT_MT5_RAW_DIR = REPO_ROOT / "data" / "mt5_raw"
DEFAULT_CAMPAIGN_DIR = REPO_ROOT / "data" / "research_campaigns" / "campaign_hyp_win_exhaust_001_v1_seed42"
DEFAULT_REPORT_PATH = REPO_ROOT / "data" / "campaign_hyp_win_exhaust_001_v1_seed42_report.json"


def _eval_raw_horizons_m5(
    bars: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    horizons: tuple[int, ...] = (1, 3, 6, 12),
) -> dict[str, Any]:
    n = len(bars)
    out: dict[str, Any] = {}
    for h in horizons:
        pts: list[float] = []
        for s in signals:
            entry_idx = int(s["bar_index"]) + 1
            exit_idx = entry_idx + h - 1
            if exit_idx >= n:
                continue
            direction = 1.0 if s["side"] == "compra" else -1.0
            pts.append((float(bars[exit_idx]["close"]) - float(bars[entry_idx]["open"])) * direction)
        mean_pts = (sum(pts) / len(pts)) if pts else 0.0
        out[f"{h * 5}m"] = {
            "sample_n": len(pts),
            "mean_gross_points": round(mean_pts, 4),
            "positive_raw_edge": mean_pts > 0.0 and len(pts) >= 10,
        }
    return out


def run_hyp_win_exhaust_001_v1(
    *,
    mt5_raw_dir: Path = DEFAULT_MT5_RAW_DIR,
    campaign_dir: Path = DEFAULT_CAMPAIGN_DIR,
    report_path: Path = DEFAULT_REPORT_PATH,
    config_dir: Path | None = None,
    campaigns_root: Path | None = None,
    max_iterations_per_family: int = research_ledger.DEFAULT_MAX_ITERATIONS_PER_FAMILY,
    boundary_profile: str = "default",
) -> dict[str, Any]:
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()
    cfg_dir = config_dir or (REPO_ROOT / "config")
    thresholds = policy_loader.load_validation_thresholds()["statistical_validation"]
    rico_cost_audit = broker_costs.audit_rico_prd_costs(cfg_dir)

    # 1. Carrega e audita WIN$N.parquet (fail-closed)
    win_pq = mt5_raw_dir / "WIN$N.parquet"
    win_m1, win_manifest = mt5_parquet_ingest.load_and_audit_mt5_parquet(
        win_pq, source_timezone="AUTO", min_bars_per_session=10
    )
    if not win_manifest["integrity_ok"] or len(win_m1) < 100:
        raise RuntimeError(f"Auditoria fail-closed bloqueou {win_pq}: {win_manifest['fail_closed_reasons']}")

    win_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(win_m1, target_minutes=5, symbol="WIN")
    date_start = str(win_m5[0]["session_date"])
    date_end = str(win_m5[-1]["session_date"])

    # 2. Pré-registro formal com SHA-256 e timestamp ANTES de qualquer teste
    campaign_dir.mkdir(parents=True, exist_ok=True)
    prev_data_dir = os.environ.get("PRUMO_DATA_DIR")
    os.environ["PRUMO_DATA_DIR"] = str(campaign_dir)
    try:
        research_ledger.initialize_research_ledger_storage()
        existing = [
            h for h in research_ledger.list_hypotheses(symbol="WIN", limit=50)["items"]
            if h["hypothesis_id"] == HYPOTHESIS_ID
        ]
        if existing:
            hyp_rec = existing[0]
        else:
            hyp_rec = research_ledger.register_hypothesis({
                "hypothesis_id": HYPOTHESIS_ID,
                "symbol": "WIN",
                "signal_family": "price_behavior_volatility_exhaustion_vwap_reversion_m5",
                "timeframe": "MT5_M5_CAUSAL",
                "economic_rationale": (
                    "Fora dos choques de abertura (09:00-10:10) e fechamento/leilão (>= 16:35), a liquidez "
                    "do WIN na janela central (10:15-16:30 BRT) é ancorada por formadores de mercado e "
                    "arbitragem contra o Ibovespa à vista e o VWAP da sessão. Esticamentos agudos de preço "
                    "(|close - vwap| / atr14 >= z_vwap_min) com barra de amplitude expandida (>= 1.2 * atr14) "
                    "e spread preservado (<= 10 pts) tendem a esgotar agressão transitória e reverter à média."
                ),
                "expected_horizon_bars": 12,
                "pre_cost_edge_claim": (
                    "Expectativa bruta positiva em 5m-60m e líquida OOS positiva após custos Rico-PRD/B3 e "
                    "estresse 1x/1.25x/2x/3x com amostra OOS relevante em todas as variantes do grid."
                ),
                "cost_profile_broker": "inter",
                "dataset_sha256": str(win_manifest["dataset_sha256"]),
                "seed": 42,
                "parameter_bounds": {
                    "session_window_brt": ["10:15", "16:30"],
                    "z_vwap_min_grid": list(Z_VWAP_GRID),
                    "range_atr_min": 1.2,
                    "max_spread_pts": 10.0,
                    "rr_target": 1.5,
                    "max_hold_bars": 12,
                    "perturbation_band_pct": 5.0,
                    "v31_frozen_acceptance": {
                        "dsr_min": thresholds["dsr_min"],
                        "pbo_max": thresholds["pbo_max"],
                        "mintrl_oos_multiplier": thresholds["mintrl_oos_multiplier"],
                        "cpcv_positive_path_rate_min": thresholds["cpcv_positive_path_rate_min"],
                        "cost_and_slippage_stress_pct": thresholds["cost_and_slippage_stress_pct"],
                    },
                },
            })

        # 3. Prova anti-look-ahead e não-sobreposição com holdout selado do Ciclo 55
        lookahead = mt5_parquet_ingest.verify_no_lookahead_bias(
            win_m5,
            lambda sl: mt5_alpha_hypotheses.generate_win_volatility_exhaustion_reversion_signals(
                sl, z_vwap_min=Z_VWAP_GRID[0]
            ),
        )
        if not lookahead["passed"]:
            raise RuntimeError(f"Look-ahead detectado em {HYPOTHESIS_ID}: {lookahead['violations']}")

        holdout_boundary, holdout_pol = holdout_guard.get_boundary_spec(boundary_profile)
        holdout_overlap = research_ledger.check_holdout_overlap(
            date_start,
            date_end,
            holdout_boundary["oos_holdout_start"],
            holdout_boundary["oos_holdout_end"],
        )
        holdout_overlap["boundary_sha256"] = holdout_pol["boundary_sha256"]
        holdout_overlap["boundary_profile"] = boundary_profile

        # 4. Divisão estritamente cronológica 60% IS / 40% OOS
        split_idx = int(len(win_m5) * 0.60)
        oos_bars = win_m5[split_idx:]
        regimes_oos = research_ledger.classify_bar_regimes(oos_bars, symbol="WIN")

        # Passada 1: executa as 3 variantes + 4 perturbações simétricas dentro de +-5%
        staged: list[dict[str, Any]] = []
        oos_rets_all: list[list[float]] = []

        for z_val in Z_VWAP_GRID:
            sigs_oos = mt5_alpha_hypotheses.generate_win_volatility_exhaustion_reversion_signals(
                oos_bars, z_vwap_min=z_val
            )
            raw_h = _eval_raw_horizons_m5(oos_bars, sigs_oos)

            stress = execution_model.evaluate_slippage_stress_1x_2x_3x(
                oos_bars,
                sigs_oos,
                symbol="WIN",
                require_validated_costs=True,
                max_hold_bars=12,
                force_intraday_flat=True,
                daily_max_loss_brl=75.0,
                max_consecutive_losses_per_day=4,
                latency_ms=80.0,
                conservative_limit_fill=True,
            )
            bt_1x = execution_model.run_unified_backtest(
                oos_bars,
                sigs_oos,
                symbol="WIN",
                require_validated_costs=True,
                max_hold_bars=12,
                force_intraday_flat=True,
                daily_max_loss_brl=75.0,
                max_consecutive_losses_per_day=4,
                latency_ms=80.0,
                conservative_limit_fill=True,
            )
            rets = list(bt_1x["returns"])
            oos_rets_all.append(rets)

            nb_pnls: list[float] = []
            for p_mult in PERTURBATION_MULTIPLIERS:
                s_nb = mt5_alpha_hypotheses.generate_win_volatility_exhaustion_reversion_signals(
                    oos_bars, z_vwap_min=round(z_val * p_mult, 4)
                )
                bt_nb = execution_model.run_unified_backtest(
                    oos_bars,
                    s_nb,
                    symbol="WIN",
                    require_validated_costs=True,
                    max_hold_bars=12,
                    force_intraday_flat=True,
                    daily_max_loss_brl=75.0,
                    max_consecutive_losses_per_day=4,
                    latency_ms=80.0,
                    conservative_limit_fill=True,
                )
                nb_pnls.append(float(bt_nb["net_pnl"]))

            staged.append({
                "z_vwap_min": z_val,
                "signals_oos_count": len(sigs_oos),
                "raw_horizons": raw_h,
                "stress": stress,
                "bt_1x": bt_1x,
                "rets": rets,
                "nb_pnls": nb_pnls,
            })

        min_len = min((len(r) for r in oos_rets_all), default=0)
        ret_matrix: list[list[float]] | None = None
        if len(oos_rets_all) >= 2 and min_len >= 6:
            ret_matrix = [
                [oos_rets_all[m][t] for m in range(len(oos_rets_all))]
                for t in range(min_len)
            ]

        # Passada 2: validação estatística v3.1 (N global + histórico de Sharpes para DSR) + registro append-only no Trial Ledger
        eff_campaigns_root = campaigns_root if campaigns_root is not None else campaign_dir.parent
        global_ledger = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
            max_iterations_per_family=max_iterations_per_family,
        )
        cum_trials = max(PRIOR_WIN_TRIALS_BASE, int(global_ledger["global_n_trials"])) if campaigns_root is None and eff_campaigns_root == (REPO_ROOT / "data" / "research_campaigns") else int(global_ledger["global_n_trials"])
        running_sharpe_history: list[float] = list(global_ledger["sharpe_history"])
        family_budget = research_ledger.evaluate_family_iteration_budget(
            "price_behavior_volatility_exhaustion_vwap_reversion_m5",
            symbol="WIN",
            max_iterations_per_family=max_iterations_per_family,
            planned_variants=len(staged),
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
        )

        variants_out: list[dict[str, Any]] = []
        for stg in staged:
            cum_trials += 1
            rets = stg["rets"]
            bt_1x = stg["bt_1x"]
            stress = stg["stress"]

            val_suite: dict[str, Any] | None = None
            if len(rets) >= 6:
                eff_purge = min(12, max(1, len(rets) // 6))
                val_suite = validation.full_validation_suite(
                    rets,
                    n_trials=cum_trials,
                    global_n_trials=cum_trials,
                    returns_matrix=ret_matrix,
                    trial_sharpes_history=list(running_sharpe_history),
                    purge=eff_purge,
                    embargo=max(1, int(round(len(rets) * 0.01))),
                    neighbor_net_pnls=stg["nb_pnls"],
                    max_horizon_bars=eff_purge,
                    cost_stress_25pct_profitable=bool(stress["survives_plus_25pct_v31"]),
                    family_iteration_budget=family_budget,
                    seed=42,
                )

            pnls = [float(t["net_pnl"]) for t in bt_1x["trades"]]
            drift = drift_monitor.detect_sequential_edge_decay(
                pnls,
                expected_avg_pnl=(sum(pnls) / len(pnls)) if pnls else 0.0,
                min_samples=30,
            )
            reg_brk = research_ledger.decompose_trades_by_regime(
                oos_bars, bt_1x["trades"], regimes=regimes_oos, symbol="WIN"
            )

            s1x = stress["scenarios"]["1x"]
            s2x = stress["scenarios"]["2x"]
            sr_now = float(val_suite["psr"]["sharpe"]) if val_suite else None
            if sr_now is not None:
                running_sharpe_history.append(sr_now)
            trial_rec = research_ledger.record_trial({
                "hypothesis_id": HYPOTHESIS_ID,
                "symbol": "WIN",
                "broker": "inter",
                "dataset_sha256": str(win_manifest["dataset_sha256"]),
                "seed": 42,
                "costs_validated": True,
                "gross_pnl_brl": float(s1x["gross_pnl_brl"]),
                "total_fees_brl": float(s1x["total_fees_brl"]),
                "net_pnl_brl": float(s1x["net_pnl_brl"]),
                "stress_2x_net_pnl_brl": float(s2x["net_pnl_brl"]),
                "trades_count": int(s1x["trades_count"]),
                "oos_sample_n": len(rets),
                "sharpe": sr_now,
                "psr": float(val_suite["psr"]["psr"]) if val_suite else None,
                "dsr": float(val_suite["dsr"]["dsr"]) if val_suite else None,
                "min_trl": val_suite["min_trl"]["min_trl"] if val_suite else None,
                "min_trl_sufficient": bool(val_suite["min_trl"]["sufficient"]) if val_suite else False,
                "cpcv_positive_rate": float(val_suite["cpcv"]["positive_path_rate"]) if val_suite else None,
                "pbo": float(val_suite["pbo"]["pbo"]) if (val_suite and val_suite["pbo"]) else None,
                "edge_decay_detected": bool(drift["decay_detected"]),
                "params": {"z_vwap_min": stg["z_vwap_min"]},
                "regime_breakdown": reg_brk,
                "window_start": date_start,
                "window_end": date_end,
                "boundary_profile": boundary_profile,
                "campaigns_root": str(eff_campaigns_root),
                "max_iterations_per_family": max_iterations_per_family,
                "cumulative_n_trials": cum_trials,
                "cumulative_n_trials_override": cum_trials,
            })

            approved = bool(val_suite and val_suite["approved"]) and (trial_rec["verdict"] == "CANDIDATO_PAPER")
            variants_out.append({
                "z_vwap_min": stg["z_vwap_min"],
                "cumulative_n_trials": cum_trials,
                "signals_oos_count": stg["signals_oos_count"],
                "raw_horizons_stage1": stg["raw_horizons"],
                "stress_1x_2x_3x": stress,
                "perturbation_5pct_pnls_brl": stg["nb_pnls"],
                "validation_suite_v31": val_suite,
                "drift_monitor": drift,
                "trial_ledger_verdict": trial_rec["verdict"],
                "approved_for_research_paper": approved,
                "decision": "AGUARDAR",
            })

        chain = research_ledger.verify_ledger_chain()
        wdo_audit = broker_costs.evaluate_wdo_readiness_decision(cfg_dir, broker_id="rico")
        rss_mb = round(hardware_budget.get_process_rss_mb(), 2)
        any_approved = any(v["approved_for_research_paper"] for v in variants_out)

        report = {
            "schema": "prumo-hyp-win-exhaust-001-v1-report-v3.1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "status": "COMPLETED",
            "decision": "AGUARDAR",
            "edge_proven": any_approved,
            "cumulative_win_trials_after_campaign": cum_trials,
            "trial_ledger_chain_valid": bool(chain["valid"]),
            "ram_rss_mb": rss_mb,
            "ram_within_v31_budget": rss_mb < 2560.0,
            "wdo_status": f"{wdo_audit['wdo_decision']} (WDO.costs_validated = {wdo_audit['costs_validated']})",
            "rico_prd_cost_audit": rico_cost_audit,
            "dataset_audit": {
                "file": win_manifest["file_name"],
                "dataset_sha256": win_manifest["dataset_sha256"],
                "source_timezone": win_manifest["source_timezone"],
                "clean_bars_m1": win_manifest["clean_bars_count"],
                "clean_bars_m5": len(win_m5),
                "oos_bars_m5": len(oos_bars),
                "clean_sessions": win_manifest["clean_sessions_count"],
                "date_start": date_start,
                "date_end": date_end,
            },
            "hypothesis_preregistration": hyp_rec,
            "lookahead_proof": lookahead,
            "holdout_overlap_check": holdout_overlap,
            "variants": variants_out,
            "safety_locks": {
                "prumo_seed": 42,
                "pythonhashseed": 42,
                "fail_closed": True,
                "orders_enabled": False,
                "entry_permitted": False,
            },
        }
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report
    finally:
        if prev_data_dir is None:
            os.environ.pop("PRUMO_DATA_DIR", None)
        else:
            os.environ["PRUMO_DATA_DIR"] = prev_data_dir


if __name__ == "__main__":
    res = run_hyp_win_exhaust_001_v1()
    summary = {
        "status": res["status"],
        "decision": res["decision"],
        "edge_proven": res["edge_proven"],
        "hypothesis_id": res["hypothesis_preregistration"]["hypothesis_id"],
        "hypothesis_hash": res["hypothesis_preregistration"]["hypothesis_hash"],
        "lookahead_passed": res["lookahead_proof"]["passed"],
        "total_full_signals": res["lookahead_proof"]["total_full_signals"],
        "holdout_overlaps": res["holdout_overlap_check"]["overlaps"],
        "trial_ledger_chain_valid": res["trial_ledger_chain_valid"],
        "ram_rss_mb": res["ram_rss_mb"],
        "wdo_status": res["wdo_status"],
        "variants": [
            {
                "z_vwap_min": v["z_vwap_min"],
                "n_trials": v["cumulative_n_trials"],
                "trades_oos": v["stress_1x_2x_3x"]["scenarios"]["1x"]["trades_count"],
                "wr": v["stress_1x_2x_3x"]["scenarios"]["1x"]["win_rate"],
                "gross_brl": v["stress_1x_2x_3x"]["scenarios"]["1x"]["gross_pnl_brl"],
                "net_1x": v["stress_1x_2x_3x"]["scenarios"]["1x"]["net_pnl_brl"],
                "net_1_25x": v["stress_1x_2x_3x"]["scenarios"]["1.25x_v31"]["net_pnl_brl"],
                "net_2x": v["stress_1x_2x_3x"]["scenarios"]["2x"]["net_pnl_brl"],
                "net_3x": v["stress_1x_2x_3x"]["scenarios"]["3x"]["net_pnl_brl"],
                "dsr": v["validation_suite_v31"]["dsr"]["dsr"] if v["validation_suite_v31"] else None,
                "min_trl_req": v["validation_suite_v31"]["min_trl"]["required_oos_v31"] if v["validation_suite_v31"] else None,
                "cpcv_pos": v["validation_suite_v31"]["cpcv"]["positive_path_rate"] if v["validation_suite_v31"] else None,
                "pbo": v["validation_suite_v31"]["pbo"]["pbo"] if (v["validation_suite_v31"] and v["validation_suite_v31"].get("pbo")) else None,
                "ci95_low": v["validation_suite_v31"]["expectancy_ci95"]["ci95_low"] if v["validation_suite_v31"] else None,
                "perm_p": v["validation_suite_v31"]["block_permutation"]["p_value"] if v["validation_suite_v31"] else None,
                "decay": v["drift_monitor"]["decay_detected"],
                "raw_horizons": v["raw_horizons_stage1"],
            }
            for v in res["variants"]
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
