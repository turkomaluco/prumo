"""Testes v0.8.1 / Manifesto v3.1 (Ciclo 54): CPCV com train_idx, DSR cumulativo, permutação por blocos,
execução conservadora sem preenchimento por toque, estresse 3 cenários, decisão WDO, drift fail-closed,
controles humanos, livro de evidências com holdout e calibração sintética multi-seed (3 regimes).
"""
from __future__ import annotations

import json
import random
from datetime import date
from pathlib import Path

import pytest

from prumo_engine import (
    b3_calendar,
    broker_costs,
    drift_monitor,
    execution_model,
    research_ledger,
    risk_controls,
    validation,
)

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"


def test_cpcv_uses_train_idx_dsr_cumulative_history_and_block_permutation() -> None:
    rng = random.Random(42)
    n = 72
    winner = [0.005 + rng.gauss(0.0, 0.0018) for _ in range(n)]
    losers = [[-0.003 + rng.gauss(0.0, 0.003) for _ in range(n)] for _ in range(3)]
    matrix = [[winner[t], losers[0][t], losers[1][t], losers[2][t]] for t in range(n)]

    # 1. CPCV com matriz seleciona estritamente em train_idx e avalia OOS em test_idx
    cpcv_mat = validation.evaluate_cpcv(winner, n_groups=6, n_test_groups=2, purge=2, embargo=2, returns_matrix=matrix)
    assert cpcv_mat["train_used_per_split"] is True
    assert cpcv_mat["train_selection_mode"] == "matrix_best_in_sample"
    assert cpcv_mat["positive_path_rate"] == 1.0
    assert all(c == 0 for c in cpcv_mat["selected_candidates"])

    # 2. CPCV 1D em série negativa: train_idx veta deploy (inactive_train_paths == n_paths)
    bad_series = [-0.004 + rng.gauss(0.0, 0.001) for _ in range(n)]
    cpcv_bad = validation.evaluate_cpcv(bad_series, n_groups=6, n_test_groups=2, purge=1, embargo=1)
    assert cpcv_bad["train_used_per_split"] is True
    assert cpcv_bad["inactive_train_paths"] == cpcv_bad["n_paths"]
    assert cpcv_bad["positive_path_rate"] == 0.0

    # 3. DSR com histórico cumulativo vs. fallback conservador + nota semântica explícita
    dsr_small = validation.deflated_sharpe_ratio(winner, n_trials=4, trial_sharpes_history=[0.1, 0.2])
    assert dsr_small["dispersion_source"] == "conservative_fallback_small_history"
    assert dsr_small["trial_sr_std_used"] >= validation.DSR_CONSERVATIVE_FALLBACK_STD
    assert "NÃO uma probabilidade direta de lucro futuro" in dsr_small["interpretation_note"]

    dsr_hist = validation.deflated_sharpe_ratio(
        winner,
        n_trials=4,
        trial_sharpes_history=[-0.12, 0.05, 0.18, -0.04, 0.22, 0.09, -0.08, 0.14],
    )
    assert dsr_hist["dispersion_source"] == "cumulative_trial_history"
    assert dsr_hist["n_trials"] == 8
    assert dsr_hist["trial_history_count"] == 8

    # 4. Permutação por blocos temporais preserva agrupamento de volatilidade e é determinística (seed=42)
    bp1 = validation.evaluate_block_permutation_test(winner, block_size=5, n_permutations=200, seed=42)
    bp2 = validation.evaluate_block_permutation_test(winner, block_size=5, n_permutations=200, seed=42)
    assert bp1 == bp2
    assert bp1["method"] == "temporal_block_permutation"
    assert bp1["block_size"] == 5
    assert bp1["passed"] is True
    assert bp1["orders_enabled"] is False


def test_conservative_limit_fill_three_stress_scenarios_b3_calendar_and_wdo_decision(tmp_path: Path) -> None:
    # 1. Ordem limitada/alvo NÃO preenche apenas por toque de preço (exige rompimento >= 1 tick)
    bars_touch_only = [
        {"timestamp": "2026-12-07T10:00:00-03:00", "open": 130000.0, "high": 130010.0, "low": 129990.0, "close": 130000.0, "volatility_pct": 0.0},
        {"timestamp": "2026-12-07T10:05:00-03:00", "open": 130000.0, "high": 130100.0, "low": 129990.0, "close": 130020.0, "volatility_pct": 0.0},
        {"timestamp": "2026-12-07T10:10:00-03:00", "open": 130020.0, "high": 130040.0, "low": 130010.0, "close": 130030.0, "volatility_pct": 0.0},
    ]
    sig = [{"bar_index": 0, "side": "compra", "stop_price": 129900.0, "target_price": 130100.0}]
    bt_cons = execution_model.run_unified_backtest(
        bars_touch_only, sig, symbol="WIN", spread_ticks=0.0, max_hold_bars=2, conservative_limit_fill=True
    )
    bt_touch = execution_model.run_unified_backtest(
        bars_touch_only, sig, symbol="WIN", spread_ticks=0.0, max_hold_bars=2, conservative_limit_fill=False
    )
    assert bt_cons["conservative_limit_fill"] is True
    assert bt_cons["trades"][0]["exit_reason"] == "timeout"  # mero toque em 130100 NÃO preencheu!
    assert bt_touch["trades"][0]["exit_reason"] == "target"

    # 2. Estresse 3 cenários (base 1.0x, adverso 1.25x, severo 2.0x)
    bars_strong = [
        {"timestamp": "2026-12-07T10:00:00-03:00", "open": 130000.0, "high": 130020.0, "low": 129980.0, "close": 130000.0},
        {"timestamp": "2026-12-07T10:05:00-03:00", "open": 130000.0, "high": 130450.0, "low": 129990.0, "close": 130400.0},
        {"timestamp": "2026-12-07T10:10:00-03:00", "open": 130400.0, "high": 130500.0, "low": 130350.0, "close": 130450.0},
    ]
    sig_strong = [{"bar_index": 0, "side": "compra", "stop_price": 129800.0, "target_price": 130400.0}]
    stress = execution_model.evaluate_cost_stress_scenarios(
        bars_strong, sig_strong, symbol="WIN", require_validated_costs=True
    )
    assert stress["orders_enabled"] is False
    assert stress["cost_model_version"] == execution_model.COST_MODEL_VERSION
    assert stress["scenarios"]["base"]["net_pnl_brl"] >= stress["scenarios"]["adverso"]["net_pnl_brl"]
    assert stress["scenarios"]["adverso"]["net_pnl_brl"] >= stress["scenarios"]["severo"]["net_pnl_brl"]
    assert stress["survives_base"] is True and stress["survives_adverso"] is True

    # 3. Regras distintas de calendário B3 WIN vs WDO
    win_info = b3_calendar.active_b3_contract("WIN", ref_date=date(2026, 4, 15))
    wdo_info = b3_calendar.active_b3_contract("WDO", ref_date=date(2026, 4, 1))
    assert win_info["point_value_brl"] == 0.20 and win_info["tick_size"] == 5.0
    assert win_info["expiry_date"] == "2026-04-15"  # quarta-feira mais próxima do dia 15 em mês par
    assert wdo_info["point_value_brl"] == 10.00 and wdo_info["tick_size"] == 0.5
    assert wdo_info["expiry_date"] == "2026-04-01"  # 1º dia útil do mês

    # 4. Decisão explícita do WDO: manter bloqueado (estado atual), descartar e liberar apenas se validado
    wdo_keep = broker_costs.evaluate_wdo_readiness_decision(REPO_CONFIG)
    assert wdo_keep["wdo_decision"] == "MANTER_BLOQUEADO"
    assert wdo_keep["costs_validated"] is False
    assert wdo_keep["orders_enabled"] is False

    wdo_disc = broker_costs.evaluate_wdo_readiness_decision(REPO_CONFIG, discard_requested=True)
    assert wdo_disc["wdo_decision"] == "DESCARTAR"
    assert wdo_disc["orders_enabled"] is False

    # Simula perfil auditado em diretório temporário (sem alterar config real do repo!)
    cfg_copy = tmp_path / "cfg"
    cfg_copy.mkdir()
    for fname in ("contract-specs.json", "broker-cost-profiles.json"):
        raw = json.loads((REPO_CONFIG / fname).read_text(encoding="utf-8"))
        if fname == "broker-cost-profiles.json":
            raw["brokers"]["inter"]["contracts"]["WDO"]["validated"] = True
        (cfg_copy / fname).write_text(json.dumps(raw), encoding="utf-8")
    wdo_paper = broker_costs.evaluate_wdo_readiness_decision(cfg_copy)
    assert wdo_paper["wdo_decision"] == "LIBERAR_PESQUISA_PAPER"
    assert wdo_paper["orders_enabled"] is False
    assert wdo_paper["entry_permitted"] is False


def test_drift_fail_closed_persistence_human_controls_and_holdout_evidence_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))

    # 1. Detectores Page-Hinkley/CUSUM fail-closed em NaN/None e com persistência de alerta
    bad_seq = drift_monitor.detect_sequential_edge_decay([10.0, float("nan"), 12.0], expected_avg_pnl=10.0, min_samples=10)
    assert bad_seq["decay_detected"] is True
    assert bad_seq["invalid_data_detected"] is True
    assert bad_seq["orders_enabled"] is False

    persisted_seq = drift_monitor.detect_sequential_edge_decay(
        [100.0] * 15, expected_avg_pnl=90.0, min_samples=10, previous_alert_active=True
    )
    assert persisted_seq["decay_detected"] is True
    assert persisted_seq["alert_persisted"] is True

    persisted_drift = drift_monitor.evaluate_execution_drift(
        baseline={"expected_win_rate": 0.55, "expected_avg_pnl": 50.0, "expected_slippage_pts": 5.0},
        observed_trades=[{"net_pnl": 60.0, "slippage_pts": 5.0}] * 20,
        min_samples=15,
        previous_alert_active=True,
    )
    assert persisted_drift["drift_detected"] is True
    assert persisted_drift["stability_state"] == "SUSPENSO"
    assert persisted_drift["alert_persisted"] is True

    # 2. Controles humanos explícitos forçam AGUARDAR quando qualquer limite é violado
    h_ok = risk_controls.evaluate_human_safety_controls(
        max_daily_loss_brl=150.0,
        max_weekly_loss_brl=450.0,
        max_contracts_win=2,
        max_contracts_wdo=0,
        manual_kill_switch=False,
        daily_pnl_brl=-50.0,
        weekly_pnl_brl=-100.0,
        proposed_contracts_win=1,
        proposed_contracts_wdo=0,
    )
    assert h_ok["within_human_limits"] is True
    assert h_ok["decision"] == "AGUARDAR"
    assert h_ok["orders_enabled"] is False

    h_trip = risk_controls.evaluate_human_safety_controls(
        max_daily_loss_brl=150.0,
        max_weekly_loss_brl=450.0,
        max_contracts_win=2,
        max_contracts_wdo=0,
        manual_kill_switch=True,
        daily_pnl_brl=-200.0,
        weekly_pnl_brl=-500.0,
        proposed_contracts_win=3,
        proposed_contracts_wdo=1,
    )
    assert h_trip["within_human_limits"] is False
    assert h_trip["decision"] == "AGUARDAR"
    assert len(h_trip["blockers"]) == 5

    # 3. Livro de evidências imutável: holdout overlap bloqueia e separa trials totais vs modelo de custo vigente
    hyp = research_ledger.register_hypothesis({
        "hypothesis_id": "HYP-WIN-EVID-001-v1",
        "symbol": "WIN",
        "signal_family": "MICRO",
        "timeframe": "5m",
        "economic_rationale": "Fluxo de abertura com absorção verificável no livro de ofertas B3 sob custos reais.",
        "expected_horizon_bars": 12,
        "pre_cost_edge_claim": "Assimetria líquida positiva após 1 tick de slippage.",
        "cost_profile_broker": "inter",
        "dataset_sha256": "b" * 64,
        "seed": 42,
        "parameter_bounds": {"k": [1, 2]},
    })
    # Trial 1 (modelo legado, rejeitado)
    research_ledger.record_trial({
        "hypothesis_id": hyp["hypothesis_id"],
        "costs_validated": True,
        "gross_pnl_brl": 50.0,
        "total_fees_brl": 10.0,
        "net_pnl_brl": -20.0,
        "sharpe": -0.05,
        "cost_model_version": "legacy-v1",
        "window_start": "2026-03-01",
        "window_end": "2026-08-31",
        "holdout_start": "2026-10-01",
        "holdout_end": "2026-12-09",
    })
    # Trial 2 (modelo vigente, métricas fortes MAS sobrepõe holdout -> FORÇADO AGUARDAR!)
    t_overlap = research_ledger.record_trial({
        "hypothesis_id": hyp["hypothesis_id"],
        "costs_validated": True,
        "gross_pnl_brl": 1500.0,
        "total_fees_brl": 30.0,
        "net_pnl_brl": 1470.0,
        "stress_2x_net_pnl_brl": 900.0,
        "trades_count": 80,
        "oos_sample_n": 80,
        "sharpe": 0.40,
        "psr": 0.99,
        "dsr": 0.98,
        "min_trl": 40,
        "min_trl_sufficient": True,
        "cpcv_positive_rate": 0.90,
        "pbo": 0.04,
        "edge_decay_detected": False,
        "cost_model_version": execution_model.COST_MODEL_VERSION,
        "window_start": "2026-08-01",
        "window_end": "2026-10-15",  # sobrepõe holdout 2026-10-01..2026-12-09!
        "holdout_start": "2026-10-01",
        "holdout_end": "2026-12-09",
    })
    assert t_overlap["holdout_overlap_detected"] is True
    assert t_overlap["verdict"] == "AGUARDAR"
    assert t_overlap["approved_for_paper"] is False
    assert any("holdout" in b.lower() for b in t_overlap["blockers"])

    summary = research_ledger.trial_counts_summary(symbol="WIN", cost_model_version=execution_model.COST_MODEL_VERSION)
    assert summary["total_trials_all_models"] == 2
    assert summary["trials_current_cost_model"] == 1
    assert summary["rejected_trials_count"] == 2
    assert summary["holdout_overlap_violations"] == 1
    assert len(summary["sharpe_history_all_models"]) == 2
    assert research_ledger.verify_ledger_chain()["valid"] is True


def test_multiseed_synthetic_regimes_funnel_calibration() -> None:
    """Calibração leve em 5 seeds (a partir de seed=42) para 3 regimes: ruído puro, edge fraca e edge forte."""
    seeds = (42, 43, 44, 45, 46)
    n_obs = 60

    approvals = {"pure_noise": 0, "weak_edge": 0, "strong_edge": 0}

    for s in seeds:
        rng = random.Random(s)

        # Regime 1: Ruído puro (média 0)
        noise = [rng.gauss(0.0, 0.01) for _ in range(n_obs)]
        mat_noise = [[noise[t]] + [rng.gauss(0.0, 0.01) for _ in range(3)] for t in range(n_obs)]
        r_noise = validation.full_validation_suite(
            noise,
            n_trials=8,
            returns_matrix=mat_noise,
            neighbor_net_pnls=[sum(noise) * k for k in (0.8, 0.9, 1.0, 1.1, 1.2)],
            cost_stress_25pct_profitable=False,
            seed=s,
        )
        assert r_noise["orders_enabled"] is False
        if r_noise["approved"]:
            approvals["pure_noise"] += 1

        # Regime 2: Edge fraca (abaixo do corte v3.1 de DSR / MinTRL / IC 95%)
        weak = [0.0003 + rng.gauss(0.0, 0.01) for _ in range(n_obs)]
        mat_weak = [[weak[t]] + [rng.gauss(0.0, 0.01) for _ in range(3)] for t in range(n_obs)]
        r_weak = validation.full_validation_suite(
            weak,
            n_trials=8,
            returns_matrix=mat_weak,
            neighbor_net_pnls=[15.0, -10.0, 5.0, -12.0, 8.0],
            cost_stress_25pct_profitable=False,
            seed=s,
        )
        assert r_weak["orders_enabled"] is False
        if r_weak["approved"]:
            approvals["weak_edge"] += 1

        # Regime 3: Edge forte (acima de todos os limiares v3.1, estável e lucrativa sob +25% custos)
        strong = [0.006 + rng.gauss(0.0, 0.0018) for _ in range(n_obs)]
        mat_strong = [[strong[t]] + [rng.gauss(0.0, 0.005) for _ in range(3)] for t in range(n_obs)]
        r_strong = validation.full_validation_suite(
            strong,
            n_trials=4,
            returns_matrix=mat_strong,
            neighbor_net_pnls=[520.0, 505.0, 535.0, 515.0, 525.0],
            cost_stress_25pct_profitable=True,
            seed=s,
        )
        assert r_strong["orders_enabled"] is False
        assert r_strong["block_permutation"]["passed"] is True
        if r_strong["approved"]:
            approvals["strong_edge"] += 1

    assert approvals["pure_noise"] == 0
    assert approvals["weak_edge"] == 0
    assert approvals["strong_edge"] == len(seeds)
