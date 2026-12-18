"""Rodada Científica Pré-Registrada — Coleta MT5 Rico-PRD + Auditoria de Custos + HYP-WIN-MICRO-001-v1.

Obedece integralmente ao MANIFESTO_PRUMO_QUANT.md v3.1 (que prevalece sobre qualquer conflito):
- Travas invioláveis: PRUMO_SEED=42, PYTHONHASHSEED=42, FAIL_CLOSED=True, ORDERS_ENABLED=False.
- Limiares congelados v3.1 (governance/policies/validation_thresholds.yaml):
  * PBO <= 0.10 (prevalece sobre 'PBO < 0.40' do PLANO_ALPHA_PRUMO.md)
  * DSR >= 0.95 com Trial Ledger cumulativo
  * Amostra OOS >= 1.2 * MinTRL (piso >= 30 trades) e IC 95% inferior > 0
  * CPCV >= 0.60 com Purge >= horizonte máximo e Embargo >= 1%
  * Lucratividade líquida após custos reais + estresse +25% (v3.1) e cenários 1x/2x/3x
  * Estabilidade paramétrica 5%, concentração top-5 <= 50% e Page-Hinkley/CUSUM limpo
- Estados canônicos de decisão: AGUARDAR / SINAL_APROVADO / BLOQUEADO (nunca 'EDGE' no núcleo).
- WDO permanece bloqueado (costs_validated = False / MANTER_BLOQUEADO) até nota SINACOR real.
"""
from __future__ import annotations

import argparse
import hashlib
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
    mt5_parquet_ingest,
    policy_loader,
    research_ledger,
    safety,
    validation,
)

HYPOTHESIS_ID = "HYP-WIN-MICRO-001-v1"
DEFAULT_MT5_RAW_DIR = REPO_ROOT / "data" / "mt5_raw"
DEFAULT_CAMPAIGN_DIR = REPO_ROOT / "data" / "research_campaigns" / "campaign_hyp_win_micro_001_v1_seed42"
DEFAULT_REPORT_PATH = REPO_ROOT / "data" / "campaign_hyp_win_micro_001_v1_seed42_report.json"
VOL_MULT_GRID: tuple[float, ...] = (1.5, 2.0)
PRIOR_WIN_TRIALS_FLOOR = 62  # Acumulado oficial até o Ciclo 55 (RELATORIO_EVOLUCAO_PRUMO.md)


def _evaluate_raw_horizons(
    bars: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    horizons: tuple[int, ...] = (1, 3, 6, 12),
) -> dict[str, Any]:
    """Estágio 1: expectativa bruta em pontos por horizonte futuro (sem otimização)."""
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
            delta = (float(bars[exit_idx]["close"]) - float(bars[entry_idx]["open"])) * direction
            pts.append(delta)
        mean_pts = (sum(pts) / len(pts)) if pts else 0.0
        out[f"{h}_bars"] = {
            "sample_n": len(pts),
            "mean_gross_points": round(mean_pts, 4),
            "positive_raw_edge": mean_pts > 0.0 and len(pts) >= 10,
        }
    return out


def _select_primary_win_dataset(dir_audit: dict[str, Any]) -> tuple[str | None, list[dict[str, Any]], dict[str, Any] | None]:
    """Prioriza WIN$N (série contínua), depois WINZ26, WING27 ou qualquer outro WIN limpo."""
    clean_map: dict[str, list[dict[str, Any]]] = dir_audit.get("clean_bars_by_symbol") or {}
    manifests = {
        str(m.get("mt5_symbol", "")).upper(): m
        for m in (dir_audit.get("files_audited") or [])
        if m.get("canonical_symbol") == "WIN" and bool(m.get("integrity_ok"))
    }
    for pref in ("WIN$N", "WINZ26", "WING27"):
        if pref in manifests and pref in clean_map and len(clean_map[pref]) >= 40:
            return pref, clean_map[pref], manifests[pref]
    for sym, m in sorted(manifests.items()):
        if sym in clean_map and len(clean_map[sym]) >= 40:
            return sym, clean_map[sym], m
    return None, [], None


def run_mt5_alpha_round(
    *,
    mt5_raw_dir: Path = DEFAULT_MT5_RAW_DIR,
    campaign_dir: Path = DEFAULT_CAMPAIGN_DIR,
    report_path: Path = DEFAULT_REPORT_PATH,
    source_timezone: str = "AUTO",
    min_bars_per_session: int = 10,
    config_dir: Path | None = None,
    campaigns_root: Path | None = None,
    max_iterations_per_family: int = research_ledger.DEFAULT_MAX_ITERATIONS_PER_FAMILY,
    boundary_profile: str = "default",
) -> dict[str, Any]:
    """Executa a rodada completa de auditoria MT5 + custos Rico-PRD + hipótese pré-registrada WIN."""
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()
    cfg_dir = config_dir or (REPO_ROOT / "config")
    thresholds = policy_loader.load_validation_thresholds()

    # 1. Auditoria de Custos Reais Rico-PRD (WIN e WDO fail-closed)
    rico_cost_audit = broker_costs.audit_rico_prd_costs(cfg_dir)

    # 2. Ingestão e Auditoria de data/mt5_raw/*.parquet (fail-closed)
    dir_audit = mt5_parquet_ingest.ingest_mt5_raw_directory(
        mt5_raw_dir,
        config_dir=cfg_dir,
        source_timezone=source_timezone,
        min_bars_per_session=min_bars_per_session,
    )

    # 3. Registro formal prévio da hipótese no Trial Ledger imutável (antes de qualquer teste)
    campaign_dir.mkdir(parents=True, exist_ok=True)
    prev_data_dir = os.environ.get("PRUMO_DATA_DIR")
    os.environ["PRUMO_DATA_DIR"] = str(campaign_dir)
    try:
        win_sym, win_bars, win_manifest = _select_primary_win_dataset(dir_audit)
        dataset_sha = (
            str(win_manifest["dataset_sha256"])
            if win_manifest is not None
            else hashlib.sha256(f"MISSING_MT5_RAW|{mt5_raw_dir}".encode("utf-8")).hexdigest()
        )

        # Limpa cache interno do schema se diretório de teste for novo
        research_ledger.initialize_research_ledger_storage()
        existing_all = [
            h for h in research_ledger.list_hypotheses(symbol="WIN", limit=50)["items"]
            if h["hypothesis_id"].startswith("HYP-WIN-MICRO-001-v")
        ]
        matched_same_dataset = [h for h in existing_all if h["dataset_sha256"] == dataset_sha]
        if matched_same_dataset:
            hyp_record = matched_same_dataset[0]
            active_hypothesis_id = str(hyp_record["hypothesis_id"])
        else:
            next_v = len(existing_all) + 1
            active_hypothesis_id = f"HYP-WIN-MICRO-001-v{next_v}"
            hyp_record = research_ledger.register_hypothesis({
                "hypothesis_id": active_hypothesis_id,
                "symbol": "WIN",
                "signal_family": "microstructure_absorption_wick_volume",
                "timeframe": "MT5_INTRADAY",
                "economic_rationale": (
                    "Varreduras agressivas de liquidez no WIN durante janelas regulares (09:15-16:45 BRT) "
                    "que deixam pavio de rejeição >= 55% sob burst de volume >= 1.5x mediana causal sinalizam "
                    "absorção passiva temporária e reversão de curto horizonte após esgotamento do agressor."
                ),
                "expected_horizon_bars": 12,
                "pre_cost_edge_claim": (
                    "Expectativa bruta positiva em horizontes curtos (1-12 barras) e líquida positiva OOS após "
                    "custos reais B3/Rico-PRD e estresse 1x/1.25x/2x/3x sem look-ahead."
                ),
                "cost_profile_broker": "inter",
                "dataset_sha256": dataset_sha,
                "seed": 42,
                "parameter_bounds": {
                    "lookback": 20,
                    "vol_mult_grid": list(VOL_MULT_GRID),
                    "wick_ratio_min": 0.55,
                    "range_mult_min": 1.2,
                    "rr_target": 1.5,
                    "max_hold_bars": 12,
                    "acceptance_policy_v31": {
                        "dsr_min": thresholds["statistical_validation"]["dsr_min"],
                        "pbo_max": thresholds["statistical_validation"]["pbo_max"],
                        "mintrl_oos_multiplier": thresholds["statistical_validation"]["mintrl_oos_multiplier"],
                        "cpcv_positive_path_rate_min": thresholds["statistical_validation"]["cpcv_positive_path_rate_min"],
                        "cost_stress_pct_v31": thresholds["statistical_validation"]["cost_and_slippage_stress_pct"],
                        "slippage_stress_grid": [1.0, 2.0, 3.0],
                    },
                },
            })

        constitutional_conflicts = [
            {
                "source": "PLANO_ALPHA_PRUMO.md (Seção 1)",
                "conflicting_rule": "PBO < 0.40",
                "manifesto_v31_rule": "PBO <= 0.10 (governance/policies/validation_thresholds.yaml)",
                "resolution": "INTERROMPIDO_E_SOBRESCRITO_PELO_MANIFESTO_V31",
            },
            {
                "source": "PLANO_ALPHA_PRUMO.md (Seções 2.3 e 2.4)",
                "conflicting_rule": "Status de decisão 'EDGE' ou 'AGUARDAR'",
                "manifesto_v31_rule": "Estados canônicos exclusivos: AGUARDAR / SINAL_APROVADO / BLOQUEADO (Seção 2)",
                "resolution": "MANTIDOS_ESTADOS_CANONICOS_V31_NO_MOTOR",
            },
        ]

        # Fail-closed imediato se não houver Parquet MT5 real de WIN disponível
        if win_sym is None or win_manifest is None or len(win_bars) < 40:
            chain_check = research_ledger.verify_ledger_chain()
            report = {
                "schema": "prumo-mt5-alpha-round-report-v3.1",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "status": "FAIL_CLOSED_MISSING_MT5_PARQUET",
                "decision": "AGUARDAR",
                "data_gate_decision": "BLOQUEADO",
                "edge_proven": False,
                "wdo_status": "MANTER_BLOQUEADO (WDO.costs_validated = False)",
                "constitutional_conflicts_resolved": constitutional_conflicts,
                "safety_locks": {
                    "prumo_seed": 42,
                    "pythonhashseed": 42,
                    "fail_closed": True,
                    "orders_enabled": False,
                    "entry_permitted": False,
                },
                "rico_prd_cost_audit": rico_cost_audit,
                "mt5_directory_audit": {
                    k: v for k, v in dir_audit.items() if k != "clean_bars_by_symbol"
                },
                "hypothesis_preregistration": hyp_record,
                "trial_ledger_chain_valid": bool(chain_check["valid"]),
                "trials_evaluated": [],
                "next_action_required": (
                    "Coletar arquivos Parquet reais do MT5 Rico-PRD (WINZ26, WING27, WDOF27, WIN$N, WDO$N) "
                    "em data/mt5_raw/ via ambiente .venv-mt5 e reexecutar scripts/run_mt5_alpha_round_seed42.py."
                ),
            }
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            return report

        # 4. Prova anti-look-ahead antes da avaliação estatística
        lookahead_proof = mt5_parquet_ingest.verify_no_lookahead_bias(
            win_bars,
            lambda b_slice: mt5_parquet_ingest.generate_mt5_microstructure_absorption_signals(
                b_slice, symbol="WIN", vol_mult=VOL_MULT_GRID[0]
            ),
        )
        if not lookahead_proof["passed"]:
            raise RuntimeError(f"Falha crítica de look-ahead bias: {lookahead_proof['violations']}")

        # 5. Divisão estritamente cronológica 60% IS / 40% OOS
        split_idx = int(len(win_bars) * 0.60)
        oos_bars = win_bars[split_idx:]
        regimes_oos = research_ledger.classify_bar_regimes(oos_bars, symbol="WIN")

        # Passada 1: executa backtest e perturbações +-5% de todas as variantes para compor matriz T x M completa (PBO)
        staged_variants: list[dict[str, Any]] = []
        oos_returns_by_variant: list[list[float]] = []

        for vol_mult in VOL_MULT_GRID:
            sigs_oos = mt5_parquet_ingest.generate_mt5_microstructure_absorption_signals(
                oos_bars, symbol="WIN", vol_mult=vol_mult
            )
            raw_horizons = _evaluate_raw_horizons(oos_bars, sigs_oos)

            stress_res = execution_model.evaluate_slippage_stress_1x_2x_3x(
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
            oos_rets = list(bt_1x["returns"])
            oos_returns_by_variant.append(oos_rets)

            # Perturbação paramétrica +-5% exigida pela v3.1
            neighbor_pnls: list[float] = []
            for mult_p in (0.95, 1.05):
                s_nb = mt5_parquet_ingest.generate_mt5_microstructure_absorption_signals(
                    oos_bars, symbol="WIN", vol_mult=round(vol_mult * mult_p, 4)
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
                neighbor_pnls.append(float(bt_nb["net_pnl"]))

            staged_variants.append({
                "vol_mult": vol_mult,
                "raw_horizons": raw_horizons,
                "stress_res": stress_res,
                "bt_1x": bt_1x,
                "oos_rets": oos_rets,
                "neighbor_pnls": neighbor_pnls,
            })

        min_len = min((len(r) for r in oos_returns_by_variant), default=0)
        full_ret_matrix: list[list[float]] | None = None
        if len(oos_returns_by_variant) >= 2 and min_len >= 6:
            full_ret_matrix = [
                [oos_returns_by_variant[m][t] for m in range(len(oos_returns_by_variant))]
                for t in range(min_len)
            ]

        # Passada 2: validação estatística v3.1 (com N global unificado + histórico de Sharpes para DSR) e registro no Ledger
        eff_campaigns_root = campaigns_root if campaigns_root is not None else campaign_dir.parent
        global_ledger = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
            max_iterations_per_family=max_iterations_per_family,
        )
        prior_global_n = max(PRIOR_WIN_TRIALS_FLOOR, int(global_ledger["global_n_trials"])) if campaigns_root is None and eff_campaigns_root == (REPO_ROOT / "data" / "research_campaigns") else int(global_ledger["global_n_trials"])
        running_sharpe_history: list[float] = list(global_ledger["sharpe_history"])
        family_budget = research_ledger.evaluate_family_iteration_budget(
            "microstructure_absorption_wick_volume",
            symbol="WIN",
            max_iterations_per_family=max_iterations_per_family,
            planned_variants=len(staged_variants),
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
        )

        trials_results: list[dict[str, Any]] = []
        for variant_idx, stg in enumerate(staged_variants, start=1):
            vol_mult = stg["vol_mult"]
            raw_horizons = stg["raw_horizons"]
            stress_res = stg["stress_res"]
            bt_1x = stg["bt_1x"]
            oos_rets = stg["oos_rets"]
            neighbor_pnls = stg["neighbor_pnls"]

            cum_n_trials = prior_global_n + variant_idx
            val_suite: dict[str, Any] | None = None
            if len(oos_rets) >= 6:
                val_suite = validation.full_validation_suite(
                    oos_rets,
                    n_trials=cum_n_trials,
                    global_n_trials=cum_n_trials,
                    returns_matrix=full_ret_matrix,
                    trial_sharpes_history=list(running_sharpe_history),
                    purge=12,
                    embargo=max(1, int(round(len(oos_rets) * 0.01))),
                    neighbor_net_pnls=neighbor_pnls,
                    max_horizon_bars=12,
                    cost_stress_25pct_profitable=bool(stress_res["survives_plus_25pct_v31"]),
                    family_iteration_budget=family_budget,
                    seed=42,
                )

            trade_pnls = [float(t["net_pnl"]) for t in bt_1x["trades"]]
            drift_res = drift_monitor.detect_sequential_edge_decay(
                trade_pnls,
                expected_avg_pnl=(sum(trade_pnls) / len(trade_pnls)) if trade_pnls else 0.0,
                min_samples=30,
            )
            regime_brk = research_ledger.decompose_trades_by_regime(
                oos_bars, bt_1x["trades"], regimes=regimes_oos, symbol="WIN"
            )

            s1x = stress_res["scenarios"]["1x"]
            s2x = stress_res["scenarios"]["2x"]
            dsr_val = float(val_suite["dsr"]["dsr"]) if val_suite else None
            min_trl_val = val_suite["min_trl"]["min_trl"] if val_suite else None
            min_trl_ok = bool(val_suite["min_trl"]["sufficient"]) if val_suite else False
            cpcv_rate = float(val_suite["cpcv"]["positive_path_rate"]) if val_suite else None
            pbo_val = float(val_suite["pbo"]["pbo"]) if (val_suite and val_suite["pbo"]) else None
            sharpe_val = float(val_suite["psr"]["sharpe"]) if val_suite else None
            psr_val = float(val_suite["psr"]["psr"]) if val_suite else None
            if sharpe_val is not None:
                running_sharpe_history.append(sharpe_val)

            trial_rec = research_ledger.record_trial({
                "hypothesis_id": active_hypothesis_id,
                "symbol": "WIN",
                "broker": "inter",
                "dataset_sha256": dataset_sha,
                "seed": 42,
                "costs_validated": True,
                "gross_pnl_brl": float(s1x["gross_pnl_brl"]),
                "total_fees_brl": float(s1x["total_fees_brl"]),
                "net_pnl_brl": float(s1x["net_pnl_brl"]),
                "stress_2x_net_pnl_brl": float(s2x["net_pnl_brl"]),
                "trades_count": int(s1x["trades_count"]),
                "oos_sample_n": len(oos_rets),
                "sharpe": sharpe_val,
                "psr": psr_val,
                "dsr": dsr_val,
                "min_trl": min_trl_val,
                "min_trl_sufficient": min_trl_ok,
                "cpcv_positive_rate": cpcv_rate,
                "pbo": pbo_val,
                "edge_decay_detected": bool(drift_res["decay_detected"]),
                "params": {"vol_mult": vol_mult, "mt5_symbol": win_sym},
                "regime_breakdown": regime_brk,
                "window_start": str(win_manifest["date_start"] or ""),
                "window_end": str(win_manifest["date_end"] or ""),
                "boundary_profile": boundary_profile,
                "campaigns_root": str(eff_campaigns_root),
                "max_iterations_per_family": max_iterations_per_family,
                "cumulative_n_trials": cum_n_trials,
                "cumulative_n_trials_override": cum_n_trials,
            })

            suite_approved = bool(val_suite and val_suite["approved"]) and (trial_rec["verdict"] == "CANDIDATO_PAPER")
            trials_results.append({
                "vol_mult": vol_mult,
                "mt5_symbol": win_sym,
                "raw_horizons_stage1": raw_horizons,
                "stress_1x_2x_3x": stress_res,
                "validation_suite_v31": val_suite,
                "drift_monitor": drift_res,
                "trial_ledger_record": trial_rec,
                "approved_for_research_paper": suite_approved,
                "decision": "AGUARDAR",
            })

        any_approved = any(t["approved_for_research_paper"] for t in trials_results)
        chain_check = research_ledger.verify_ledger_chain()
        holdout_boundary, holdout_pol = holdout_guard.get_boundary_spec(boundary_profile)
        holdout_check = research_ledger.check_holdout_overlap(
            win_manifest["date_start"],
            win_manifest["date_end"],
            holdout_boundary["oos_holdout_start"],
            holdout_boundary["oos_holdout_end"],
        )
        holdout_check["boundary_sha256"] = holdout_pol["boundary_sha256"]
        holdout_check["boundary_profile"] = boundary_profile
        report = {
            "schema": "prumo-mt5-alpha-round-report-v3.1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "status": "COMPLETED",
            "primary_win_symbol": win_sym,
            "decision": "AGUARDAR",
            "edge_proven": any_approved,
            "global_trial_ledger_before": {
                "global_n_trials": global_ledger["global_n_trials"],
                "sharpe_history_count": global_ledger["sharpe_history_count"],
                "databases_count": global_ledger["databases_count"],
                "consolidation_sha256": global_ledger["consolidation_sha256"],
            },
            "family_iteration_budget": family_budget,
            "wdo_status": "MANTER_BLOQUEADO (WDO.costs_validated = False)",
            "sealed_holdout_overlap_check": holdout_check,
            "constitutional_conflicts_resolved": constitutional_conflicts,
            "safety_locks": {
                "prumo_seed": 42,
                "pythonhashseed": 42,
                "fail_closed": True,
                "orders_enabled": False,
                "entry_permitted": False,
            },
            "lookahead_proof": lookahead_proof,
            "rico_prd_cost_audit": rico_cost_audit,
            "mt5_directory_audit": {
                k: v for k, v in dir_audit.items() if k != "clean_bars_by_symbol"
            },
            "hypothesis_preregistration": hyp_record,
            "trial_ledger_chain_valid": bool(chain_check["valid"]),
            "trials_evaluated": trials_results,
        }
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report
    finally:
        if prev_data_dir is None:
            os.environ.pop("PRUMO_DATA_DIR", None)
        else:
            os.environ["PRUMO_DATA_DIR"] = prev_data_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Rodada MT5 Rico-PRD + Auditoria de Custos + HYP-WIN-MICRO-001-v1")
    parser.add_argument("--mt5-dir", type=Path, default=DEFAULT_MT5_RAW_DIR)
    parser.add_argument("--campaign-dir", type=Path, default=DEFAULT_CAMPAIGN_DIR)
    parser.add_argument("--report-path", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument("--source-tz", type=str, default="AUTO")
    args = parser.parse_args()

    res = run_mt5_alpha_round(
        mt5_raw_dir=args.mt5_dir,
        campaign_dir=args.campaign_dir,
        report_path=args.report_path,
        source_timezone=args.source_tz,
    )
    print(json.dumps({
        "status": res["status"],
        "decision": res["decision"],
        "edge_proven": res["edge_proven"],
        "wdo_status": res["wdo_status"],
        "hypothesis_id": res["hypothesis_preregistration"]["hypothesis_id"],
        "hypothesis_hash": res["hypothesis_preregistration"]["hypothesis_hash"],
        "trial_ledger_chain_valid": res["trial_ledger_chain_valid"],
        "report_path": str(args.report_path),
        "orders_enabled": False,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
