"""Campanha Multi-Hipótese Pré-Registrada sobre Parquets Reais MT5 Rico-PRD (Rodadas 3, 4 e 5).

Executa 3 hipóteses cientificamente distintas (famílias D, B/F e C) em M5 causal sobre
`data/mt5_raw/*.parquet` (WIN$N, WINZ26, WING27, WDO$N exógeno), obedecendo integralmente ao
MANIFESTO_PRUMO_QUANT.md v3.1:
- PRUMO_SEED=42, PYTHONHASHSEED=42, FAIL_CLOSED=True, ORDERS_ENABLED=False, estado padrão AGUARDAR.
- WDO permanece bloqueado (costs_validated=False) e nunca é operado.
- Pré-registro SHA-256 em SQLite imutável antes do teste + Trial Ledger cumulativo (partindo de 64).
- Prova anti-look-ahead (`verify_no_lookahead_bias`) em todas as 3 famílias.
- Limiares congelados v3.1: DSR >= 0.95, OOS >= 1.2*MinTRL, CPCV >= 0.60 (purge/embargo),
  PBO <= 0.10 (matriz T x M completa), IC 95% inferior > 0, estresse 1x/1.25x/2x/3x e Page-Hinkley.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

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

DEFAULT_MT5_RAW_DIR = REPO_ROOT / "data" / "mt5_raw"
DEFAULT_CAMPAIGN_DIR = REPO_ROOT / "data" / "research_campaigns" / "campaign_mt5_rico_rounds_seed42"
DEFAULT_REPORT_PATH = REPO_ROOT / "data" / "campaign_mt5_rico_rounds_seed42_report.json"
PRIOR_WIN_TRIALS_BASE = 64  # Acumulado oficial após Ciclo 56B (HYP-WIN-MICRO-001-v2)


def _eval_raw_horizons(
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


def _evaluate_hypothesis_grid(
    *,
    hypothesis_id: str,
    signal_family: str,
    economic_rationale: str,
    pre_cost_edge_claim: str,
    dataset_sha256: str,
    bars_full: list[dict[str, Any]],
    date_start: str,
    date_end: str,
    param_name: str,
    param_grid: tuple[float, ...],
    signal_fn_factory: Callable[[float], Callable[[list[dict[str, Any]]], list[dict[str, Any]]]],
    max_hold_bars: int,
    prior_trials_offset: int,
    sharpe_history: list[float],
    campaigns_root: Path,
    max_iterations_per_family: int = research_ledger.DEFAULT_MAX_ITERATIONS_PER_FAMILY,
    boundary_profile: str = "default",
) -> tuple[dict[str, Any], int]:
    """Pré-registra hipótese, prova ausência de look-ahead, avalia grade OOS e registra trials no Ledger."""
    thresholds = policy_loader.load_validation_thresholds()["statistical_validation"]
    existing = [
        h for h in research_ledger.list_hypotheses(symbol="WIN", limit=100)["items"]
        if h["hypothesis_id"] == hypothesis_id
    ]
    if existing:
        hyp_rec = existing[0]
    else:
        hyp_rec = research_ledger.register_hypothesis({
            "hypothesis_id": hypothesis_id,
            "symbol": "WIN",
            "signal_family": signal_family,
            "timeframe": "MT5_M5_CAUSAL",
            "economic_rationale": economic_rationale,
            "expected_horizon_bars": max_hold_bars,
            "pre_cost_edge_claim": pre_cost_edge_claim,
            "cost_profile_broker": "inter",
            "dataset_sha256": dataset_sha256,
            "seed": 42,
            "parameter_bounds": {
                param_name: list(param_grid),
                "max_hold_bars": max_hold_bars,
                "v31_thresholds": {
                    "dsr_min": thresholds["dsr_min"],
                    "pbo_max": thresholds["pbo_max"],
                    "mintrl_oos_multiplier": thresholds["mintrl_oos_multiplier"],
                    "cpcv_positive_path_rate_min": thresholds["cpcv_positive_path_rate_min"],
                },
            },
        })

    # Prova anti-look-ahead (truncamento + mutação futura)
    lookahead = mt5_parquet_ingest.verify_no_lookahead_bias(
        bars_full, signal_fn_factory(param_grid[0])
    )
    if not lookahead["passed"]:
        raise RuntimeError(f"Look-ahead detectado em {hypothesis_id}: {lookahead['violations']}")

    # Holdout e embargo congelados e assinados por SHA-256 (governance/policies/holdout_policy.yaml)
    holdout_boundary, holdout_pol = holdout_guard.get_boundary_spec(boundary_profile)
    holdout_overlap = research_ledger.check_holdout_overlap(
        date_start,
        date_end,
        holdout_boundary["oos_holdout_start"],
        holdout_boundary["oos_holdout_end"],
    )
    holdout_overlap["boundary_sha256"] = holdout_pol["boundary_sha256"]
    holdout_overlap["boundary_profile"] = boundary_profile

    family_budget = research_ledger.evaluate_family_iteration_budget(
        signal_family,
        symbol="WIN",
        max_iterations_per_family=max_iterations_per_family,
        planned_variants=len(param_grid),
        campaigns_root=campaigns_root,
        include_active_db=True,
    )

    # Divisão cronológica 60% IS / 40% OOS
    split_idx = int(len(bars_full) * 0.60)
    oos_bars = bars_full[split_idx:]
    regimes_oos = research_ledger.classify_bar_regimes(oos_bars, symbol="WIN")

    # Passada 1: simula todas as variantes + perturbações +-5% para matriz T x M completa (PBO)
    staged: list[dict[str, Any]] = []
    oos_rets_all: list[list[float]] = []

    for p_val in param_grid:
        sig_fn = signal_fn_factory(p_val)
        sigs_oos = sig_fn(oos_bars)
        raw_h = _eval_raw_horizons(oos_bars, sigs_oos)

        stress = execution_model.evaluate_slippage_stress_1x_2x_3x(
            oos_bars,
            sigs_oos,
            symbol="WIN",
            require_validated_costs=True,
            max_hold_bars=max_hold_bars,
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
            max_hold_bars=max_hold_bars,
            force_intraday_flat=True,
            daily_max_loss_brl=75.0,
            max_consecutive_losses_per_day=4,
            latency_ms=80.0,
            conservative_limit_fill=True,
        )
        rets = list(bt_1x["returns"])
        oos_rets_all.append(rets)

        nb_pnls: list[float] = []
        for mult_p in (0.95, 1.05):
            s_nb = signal_fn_factory(round(p_val * mult_p, 4))(oos_bars)
            bt_nb = execution_model.run_unified_backtest(
                oos_bars,
                s_nb,
                symbol="WIN",
                require_validated_costs=True,
                max_hold_bars=max_hold_bars,
                force_intraday_flat=True,
                daily_max_loss_brl=75.0,
                max_consecutive_losses_per_day=4,
                latency_ms=80.0,
                conservative_limit_fill=True,
            )
            nb_pnls.append(float(bt_nb["net_pnl"]))

        staged.append({
            "param_value": p_val,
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

    # Passada 2: validação estatística v3.1 + registro append-only no Trial Ledger
    variants_out: list[dict[str, Any]] = []
    cum_trials = prior_trials_offset
    for stg in staged:
        cum_trials += 1
        rets = stg["rets"]
        bt_1x = stg["bt_1x"]
        stress = stg["stress"]

        val_suite: dict[str, Any] | None = None
        if len(rets) >= 6:
            val_suite = validation.full_validation_suite(
                rets,
                n_trials=cum_trials,
                global_n_trials=cum_trials,
                returns_matrix=ret_matrix,
                trial_sharpes_history=list(sharpe_history),
                purge=min(max_hold_bars, max(1, len(rets) // 6)),
                embargo=max(1, int(round(len(rets) * 0.01))),
                neighbor_net_pnls=stg["nb_pnls"],
                max_horizon_bars=min(max_hold_bars, max(1, len(rets) // 6)),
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
            sharpe_history.append(sr_now)
        trial_rec = research_ledger.record_trial({
            "hypothesis_id": hypothesis_id,
            "symbol": "WIN",
            "broker": "inter",
            "dataset_sha256": dataset_sha256,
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
            "params": {param_name: stg["param_value"]},
            "regime_breakdown": reg_brk,
            "window_start": date_start,
            "window_end": date_end,
            "boundary_profile": boundary_profile,
            "campaigns_root": str(campaigns_root),
            "max_iterations_per_family": max_iterations_per_family,
            "cumulative_n_trials": cum_trials,
            "cumulative_n_trials_override": cum_trials,
        })

        approved = bool(val_suite and val_suite["approved"]) and (trial_rec["verdict"] == "CANDIDATO_PAPER")
        variants_out.append({
            param_name: stg["param_value"],
            "cumulative_n_trials": cum_trials,
            "raw_horizons_stage1": stg["raw_horizons"],
            "stress_1x_2x_3x": stress,
            "validation_suite_v31": val_suite,
            "drift_monitor": drift,
            "trial_ledger_verdict": trial_rec["verdict"],
            "approved_for_research_paper": approved,
            "decision": "AGUARDAR",
        })

    return {
        "hypothesis": hyp_rec,
        "lookahead_proof": lookahead,
        "holdout_overlap_check": holdout_overlap,
        "oos_bars_count": len(oos_bars),
        "any_approved": any(v["approved_for_research_paper"] for v in variants_out),
        "decision": "AGUARDAR",
        "variants": variants_out,
    }, cum_trials


def run_multi_hypothesis_rounds(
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

    # Carrega e audita Parquets reais MT5 Rico-PRD
    dir_audit = mt5_parquet_ingest.ingest_mt5_raw_directory(
        mt5_raw_dir, config_dir=cfg_dir, source_timezone="AUTO", min_bars_per_session=10
    )
    clean_map = dir_audit.get("clean_bars_by_symbol") or {}
    manifests = {str(m.get("mt5_symbol", "")).upper(): m for m in (dir_audit.get("files_audited") or [])}

    win_cont_m1 = clean_map.get("WIN$N", [])
    wdo_cont_m1 = clean_map.get("WDO$N", [])
    win_front_m1 = clean_map.get("WINZ26", [])
    win_next_m1 = clean_map.get("WING27", [])

    # Reamostragem causal M1 -> M5 dentro de cada pregão B3
    win_cont_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(win_cont_m1, target_minutes=5, symbol="WIN")
    wdo_cont_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(wdo_cont_m1, target_minutes=5, symbol="WDO")
    win_front_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(win_front_m1, target_minutes=5, symbol="WIN")
    win_next_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(win_next_m1, target_minutes=5, symbol="WIN")

    # Alinhamentos estritamente síncronos por timestamp BRT
    win_x_m5, wdo_x_m5 = mt5_parquet_ingest.align_mt5_bar_series(win_cont_m5, wdo_cont_m5)
    front_cal_m5, next_cal_m5 = mt5_parquet_ingest.align_mt5_bar_series(win_front_m5, win_next_m5)
    rollover_audit = mt5_parquet_ingest.audit_mt5_rollover_pair(win_front_m5, win_next_m5, symbol="WIN")

    # Empacota séries pareadas com a barra secundária acoplada para verify_no_lookahead_bias
    paired_cross_bars = [{**wb, "_wdo": db} for wb, db in zip(win_x_m5, wdo_x_m5)]
    paired_cal_bars = [{**fb, "_next": nb} for fb, nb in zip(front_cal_m5, next_cal_m5)]

    campaign_dir.mkdir(parents=True, exist_ok=True)
    prev_data_dir = os.environ.get("PRUMO_DATA_DIR")
    os.environ["PRUMO_DATA_DIR"] = str(campaign_dir)
    try:
        research_ledger.initialize_research_ledger_storage()
        eff_campaigns_root = campaigns_root if campaigns_root is not None else campaign_dir.parent
        global_ledger = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
            max_iterations_per_family=max_iterations_per_family,
        )
        cum_trials = max(PRIOR_WIN_TRIALS_BASE, int(global_ledger["global_n_trials"])) if campaigns_root is None and eff_campaigns_root == (REPO_ROOT / "data" / "research_campaigns") else int(global_ledger["global_n_trials"])
        running_sharpe_history: list[float] = list(global_ledger["sharpe_history"])

        # Rodada 3: HYP-WIN-CROSS-001-v1 (WDO$N -> WIN$N)
        res_cross, cum_trials = _evaluate_hypothesis_grid(
            hypothesis_id="HYP-WIN-CROSS-001-v1",
            signal_family="cross_asset_wdo_shock_to_win_m5",
            economic_rationale=(
                "Choques agudos de fluxo cambial no WDO$N (usado apenas como preditor exógeno, sem operar WDO) "
                "reprecificam risco soberano e ativos domésticos na B3 com defasagem de microestrutura no WIN$N "
                "por correlação negativa estrutural (WDO sobe -> WIN cai)."
            ),
            pre_cost_edge_claim="Expectativa bruta positiva em 5m-60m e líquida OOS após custos/estresse 1x/1.25x/2x/3x.",
            dataset_sha256=str(manifests["WIN$N"]["dataset_sha256"]),
            bars_full=paired_cross_bars,
            date_start=str(win_x_m5[0]["session_date"]),
            date_end=str(win_x_m5[-1]["session_date"]),
            param_name="shock_z_min",
            param_grid=(2.0, 2.5, 3.0),
            signal_fn_factory=lambda z: (
                lambda b_slice: mt5_alpha_hypotheses.generate_win_wdo_cross_shock_signals(
                    b_slice, [x["_wdo"] for x in b_slice], shock_z_min=z
                )
            ),
            max_hold_bars=12,
            prior_trials_offset=cum_trials,
            sharpe_history=running_sharpe_history,
            campaigns_root=eff_campaigns_root,
            max_iterations_per_family=max_iterations_per_family,
            boundary_profile=boundary_profile,
        )

        # Rodada 4: HYP-WIN-CALSPREAD-001-v1 (WING27 - WINZ26 basis)
        res_cal, cum_trials = _evaluate_hypothesis_grid(
            hypothesis_id="HYP-WIN-CALSPREAD-001-v1",
            signal_family="calendar_spread_carry_basis_winz26_wing27_m5",
            economic_rationale=(
                "Desvios intradiários agudos no spread real de vencimentos WING27 - WINZ26 em relação ao carry "
                "móvel causal (30 barras M5) refletem pressão transitória de rolagem institucional na B3, "
                "criando potencial reversão direcional no contrato front-month WINZ26."
            ),
            pre_cost_edge_claim="Reversão de basis real após desvios >= 1.8 desvios-padrão com expectativa líquida positiva OOS.",
            dataset_sha256=str(manifests["WINZ26"]["dataset_sha256"]),
            bars_full=paired_cal_bars,
            date_start=str(front_cal_m5[0]["session_date"]),
            date_end=str(front_cal_m5[-1]["session_date"]),
            param_name="z_threshold",
            param_grid=(1.8, 2.2, 2.6),
            signal_fn_factory=lambda z: (
                lambda b_slice: mt5_alpha_hypotheses.generate_win_calendar_basis_signals(
                    b_slice, [x["_next"] for x in b_slice], z_threshold=z
                )
            ),
            max_hold_bars=12,
            prior_trials_offset=cum_trials,
            sharpe_history=running_sharpe_history,
            campaigns_root=eff_campaigns_root,
            max_iterations_per_family=max_iterations_per_family,
            boundary_profile=boundary_profile,
        )

        # Rodada 5: HYP-WIN-SESS-001-v1 (Abertura Cash Bovespa 10:00 BRT)
        res_sess, cum_trials = _evaluate_hypothesis_grid(
            hypothesis_id="HYP-WIN-SESS-001-v1",
            signal_family="intraday_seasonality_b3_cash_open_10h_m5",
            economic_rationale=(
                "A abertura do mercado à vista B3 às 10:00 BRT após 60 minutos de formação isolada do futuro "
                "dispara fluxos institucionais de arbitragem cesta-futuro e rebalanceamento de ETFs; quando a "
                "primeira hora exibe alta eficiência direcional (>= 0.55), o fluxo institucional tende a estender."
            ),
            pre_cost_edge_claim="Expectativa líquida OOS positiva após custos reais e estresse 1x/1.25x/2x/3x sem look-ahead.",
            dataset_sha256=str(manifests["WIN$N"]["dataset_sha256"]),
            bars_full=win_cont_m5,
            date_start=str(win_cont_m5[0]["session_date"]),
            date_end=str(win_cont_m5[-1]["session_date"]),
            param_name="efficiency_min",
            param_grid=(0.55, 0.65, 0.75),
            signal_fn_factory=lambda eff: (
                lambda b_slice: mt5_alpha_hypotheses.generate_win_cash_open_10h_signals(
                    b_slice, efficiency_min=eff
                )
            ),
            max_hold_bars=78,
            prior_trials_offset=cum_trials,
            sharpe_history=running_sharpe_history,
            campaigns_root=eff_campaigns_root,
            max_iterations_per_family=max_iterations_per_family,
            boundary_profile=boundary_profile,
        )

        chain = research_ledger.verify_ledger_chain()
        wdo_audit = broker_costs.evaluate_wdo_readiness_decision(cfg_dir, broker_id="rico")
        any_approved = any(r["any_approved"] for r in (res_cross, res_cal, res_sess))
        rss_mb = round(hardware_budget.get_process_rss_mb(), 2)

        report = {
            "schema": "prumo-mt5-multi-hypothesis-rounds-v3.1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "status": "COMPLETED",
            "decision": "AGUARDAR",
            "edge_proven": any_approved,
            "cumulative_win_trials_after_rounds": cum_trials,
            "trial_ledger_chain_valid": bool(chain["valid"]),
            "ram_rss_mb": rss_mb,
            "ram_within_v31_budget": rss_mb < 2560.0,
            "wdo_status": f"{wdo_audit['wdo_decision']} (WDO.costs_validated = {wdo_audit['costs_validated']})",
            "rollover_audit_winz26_wing27": rollover_audit,
            "hypotheses": {
                "round3_HYP-WIN-CROSS-001-v1": res_cross,
                "round4_HYP-WIN-CALSPREAD-001-v1": res_cal,
                "round5_HYP-WIN-SESS-001-v1": res_sess,
            },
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
    res = run_multi_hypothesis_rounds()
    print(json.dumps({
        "status": res["status"],
        "decision": res["decision"],
        "edge_proven": res["edge_proven"],
        "cumulative_win_trials_after_rounds": res["cumulative_win_trials_after_rounds"],
        "trial_ledger_chain_valid": res["trial_ledger_chain_valid"],
        "ram_rss_mb": res["ram_rss_mb"],
        "wdo_status": res["wdo_status"],
        "rollover_audit": res["rollover_audit_winz26_wing27"],
    }, ensure_ascii=False, indent=2))
