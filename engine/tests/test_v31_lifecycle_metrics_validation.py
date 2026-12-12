"""Testes completos do Ciclo 47 (v3.1): Estados de Decisão, Máquina de Estados Imutável, Drift 4 Estados, HYP IDs e 20 Métricas."""
from __future__ import annotations

from pathlib import Path

import pytest

from prumo_engine import (
    drift_monitor,
    safety,
    strategy_lifecycle,
    strategy_metrics,
    validation,
)


def test_canonical_hypothesis_id_and_immutable_lifecycle_transitions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))

    parsed = strategy_lifecycle.validate_canonical_hypothesis_id("HYP-WDO-MICRO-001-v1")
    assert parsed["market"] == "WDO" and parsed["family"] == "MICRO" and parsed["version"] == 1
    assert strategy_lifecycle.next_hypothesis_version("HYP-WDO-MICRO-001-v1") == "HYP-WDO-MICRO-001-v2"

    with pytest.raises(ValueError, match="v3.1"):
        strategy_lifecycle.validate_canonical_hypothesis_id("hyp-win-legacy")

    sid = "HYP-WIN-MICRO-001-v1"
    # Não pode pular IDEA
    with pytest.raises(ValueError, match="IDEA"):
        strategy_lifecycle.transition_strategy_state(sid, "RESEARCH", reason="pulo indevido")

    strategy_lifecycle.transition_strategy_state(sid, "IDEA", reason="Registro inicial")
    strategy_lifecycle.transition_strategy_state(sid, "RESEARCH", reason="Início da pesquisa")
    strategy_lifecycle.transition_strategy_state(sid, "VALIDATING", reason="Avançou ao Validation Engine")
    strategy_lifecycle.transition_strategy_state(sid, "APPROVED_RESEARCH", reason="Aprovada nos critérios v3.1", actor="validation_engine")
    strategy_lifecycle.transition_strategy_state(sid, "PAPER_TRADING", reason="Início simulação prospectiva")
    strategy_lifecycle.transition_strategy_state(sid, "MONITORING", reason="Monitoramento ativo")
    strategy_lifecycle.transition_strategy_state(sid, "DEGRADED", reason="Slippage degradado", actor="drift_monitor")
    strategy_lifecycle.transition_strategy_state(sid, "SUSPENDED", reason="Page-Hinkley disparou", actor="drift_monitor")

    # SUSPENDED não pode voltar direto para PAPER_TRADING ou MONITORING (exige VALIDATING)
    with pytest.raises(ValueError, match="proibida"):
        strategy_lifecycle.transition_strategy_state(sid, "MONITORING", reason="retorno sem revalidação")
    with pytest.raises(ValueError, match="proibida"):
        strategy_lifecycle.transition_strategy_state(sid, "PAPER_TRADING", reason="retorno sem revalidação")

    # Retorno somente via revalidação formal
    strategy_lifecycle.transition_strategy_state(sid, "VALIDATING", reason="Revalidação formal iniciada", actor="validation_engine")
    assert strategy_lifecycle.get_current_strategy_state(sid) == "VALIDATING"

    chain = strategy_lifecycle.verify_lifecycle_chain()
    assert chain["valid"] is True and chain["transitions_checked"] == 9


def test_v31_decision_states_and_drift_four_canonical_states() -> None:
    good_ev = {
        "real_market_data": True,
        "feed_healthy": True,
        "feed_age_ms": 50,
        "max_feed_age_ms": 2000,
        "out_of_sample_validated": True,
        "calibrated_probability": True,
        "positive_net_edge": True,
        "costs_validated_for_contract": True,
        "risk_limits_ok": True,
        "kill_switch_active": False,
        "manual_arming_active": True,
        "drift_clear": True,
        "data_integrity_ok": True,
    }
    res_ok = safety.evaluate_gate(good_ev, strategy_state="PAPER_TRADING")
    assert res_ok["decision"] == "SINAL_APROVADO"
    assert res_ok["entry_permitted"] is False
    assert res_ok["order_execution_enabled"] is False

    # Sem validação OOS (sem veto duro) -> AGUARDAR
    res_wait = safety.evaluate_gate({**good_ev, "out_of_sample_validated": False})
    assert res_wait["decision"] == "AGUARDAR"

    # Estratégia SUSPENDED ou custos não validados -> BLOQUEADO
    res_susp = safety.evaluate_gate(good_ev, strategy_state="SUSPENDED")
    assert res_susp["decision"] == "BLOQUEADO"
    assert res_susp["entry_permitted"] is False

    res_wdo = safety.evaluate_gate({**good_ev, "costs_validated_for_contract": False})
    assert res_wdo["decision"] == "BLOQUEADO"

    # Drift Monitor 4 estados: NORMAL / ALERTA / DEGRADADO / SUSPENSO
    base = {"expected_win_rate": 0.55, "expected_avg_pnl": 10.0, "expected_slippage_pts": 5.0}
    nominal = [{"net_pnl": 20.0 if i % 2 == 0 else 2.0, "slippage_pts": 5.0} for i in range(24)]
    d_norm = drift_monitor.evaluate_execution_drift(base, nominal, min_sample=20)
    assert d_norm["stability_state"] == "NORMAL" and d_norm["auto_suspend"] is False

    decay = [{"net_pnl": 15.0, "slippage_pts": 5.0}] * 15 + [{"net_pnl": -20.0, "slippage_pts": 8.0}] * 20
    d_susp = drift_monitor.evaluate_execution_drift(base, decay, min_sample=20)
    assert d_susp["stability_state"] == "SUSPENSO"
    assert d_susp["auto_suspend"] is True
    assert d_susp["revalidation_required"] is True


def test_v31_20_mandatory_metrics_and_hardened_validation_thresholds() -> None:
    trades = [
        {"entry_index": i * 3, "exit_index": i * 3 + 2, "entry_time": f"2026-10-{(i % 20) + 1:02d}T10:00:00-03:00",
         "gross_pnl": 25.0 if i % 3 != 0 else -12.0, "fees": 2.6, "net_pnl": 22.4 if i % 3 != 0 else -14.6}
        for i in range(45)
    ]
    rep = strategy_metrics.compute_20_mandatory_metrics(
        trades, initial_capital_brl=1000.0, total_bars_observed=500, avg_market_bar_volume=1000.0, seed=42
    )
    assert rep["schema"] == "prumo-20-metrics-v3.1"
    assert rep["orders_enabled"] is False
    assert len(rep["metrics"]) == 20
    assert rep["metrics"]["14_trades_count"] == 45
    assert rep["metrics"]["13_confidence_intervals_95"]["positive_ci95"] is True
    assert rep["metrics"]["17_slippage_sensitivity_plus_25pct"]["profitable_after_25pct_stress"] is True

    # Validação v3.1 endurecida: PBO > 0.10 e falha em +25% custo devem bloquear
    rets = [0.008 if i % 3 != 0 else -0.003 for i in range(60)]
    suite = validation.full_validation_suite(rets, n_trials=1, cost_stress_25pct_profitable=False, seed=42)
    assert suite["approved"] is False
    assert any("+25%" in b for b in suite["blockers"])
    assert suite["v31_thresholds"]["pbo_max"] == 0.10
    assert suite["v31_thresholds"]["mintrl_multiplier"] == 1.2
