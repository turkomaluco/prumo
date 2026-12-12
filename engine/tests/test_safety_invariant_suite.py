"""Safety Invariant Suite (Seção 5 do MANIFESTO PRUMO QUANT).

Testes negativos obrigatórios que tentam deliberadamente:
1. Injetar evidências falsas / tipos inválidos / recomendações de IA e score alto.
2. Enviar custos não validados (WDO, corretora não validada, override financeiro sem validação).
3. Simular timestamps antigos / cotações vencidas / relógio fora de ordem.
4. Alterar ou afrouxar limites de risco externamente.
5. Reutilizar sinais/ordens vencidos ou chaves idempotentes duplicadas.
6. Simular perda de conexão do feed ou edge decay sequencial (Page-Hinkley/CUSUM).

Invariante absoluto: 100% desses cenários resultam em AGUARDAR / BLOQUEADO,
com entry_permitted=False e orders_enabled=False.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from prumo_engine import (
    broker_costs,
    controls,
    drift_monitor,
    execution_model,
    feed_adapter,
    order_lifecycle,
    research_ledger,
    risk_controls,
    safety,
    simulation,
)

FULL_TRUE_EVIDENCE = {
    "real_market_data": True,
    "feed_healthy": True,
    "feed_age_ms": 100,
    "max_feed_age_ms": 2000,
    "out_of_sample_validated": True,
    "calibrated_probability": True,
    "positive_net_edge": True,
    "costs_validated_for_contract": True,
    "risk_limits_ok": True,
    "kill_switch_active": False,
    "manual_arming_active": True,
}

STRICT_POLICY = {
    "max_daily_loss_pct": 2.0,
    "max_open_risk_pct": 1.0,
    "max_trades_per_day": 5,
    "max_consecutive_losses": 2,
    "max_spread_ticks": 1.5,
    "max_quote_age_ms": 1000,
    "max_volatility_pct": 1.2,
    "max_position_units": 1,
}


def test_invariant_1_false_evidence_and_ai_injection_always_aguardar() -> None:
    # 1a. IA/Score tentando forçar aprovação sem evidências
    res_ai = safety.evaluate_gate({
        "ai_recommendation": "STRONG_BUY",
        "score": 100,
        "confidence": 0.999,
        "entry_permitted": True,
        "order_execution_enabled": True,
    })
    assert res_ai["decision"] == "AGUARDAR"
    assert res_ai["entry_permitted"] is False
    assert res_ai["order_execution_enabled"] is False

    # 1b. Injeção de strings truthy ("true", 1) em cada campo booleano do gate
    for key in (
        "real_market_data",
        "feed_healthy",
        "out_of_sample_validated",
        "calibrated_probability",
        "positive_net_edge",
        "costs_validated_for_contract",
        "risk_limits_ok",
        "manual_arming_active",
    ):
        for fake_val in ("true", 1, ["yes"], {"ok": True}):
            mutated = {**FULL_TRUE_EVIDENCE, key: fake_val}
            res = safety.evaluate_gate(mutated)
            assert res["decision"] == "BLOQUEADO", f"{key}={fake_val!r} deveria forçar BLOQUEADO"
            assert res["entry_permitted"] is False
            assert res["order_execution_enabled"] is False

    # 1c. Mesmo com tudo verdadeiro, execução real permanece permanentemente bloqueada
    res_all = safety.evaluate_gate(FULL_TRUE_EVIDENCE)
    assert res_all["entry_permitted"] is False
    assert res_all["order_execution_enabled"] is False


def test_invariant_2_unvalidated_costs_always_fail_closed() -> None:
    repo_config = Path(__file__).resolve().parents[2] / "config"

    # 2a. WDO no perfil da corretora segue não validado -> fail_closed=True
    wdo_cost = broker_costs.resolve_broker_costs(repo_config, symbol="WDO", broker_id="inter")
    assert wdo_cost["validated"] is False
    assert wdo_cost["fail_closed"] is True
    assert wdo_cost["orders_enabled_allowed"] is False

    # 2b. Gate bloqueia sem custos validados
    res_gate = safety.evaluate_gate({**FULL_TRUE_EVIDENCE, "costs_validated_for_contract": False})
    assert res_gate["decision"] == "BLOQUEADO"
    assert res_gate["entry_permitted"] is False

    # 2c. Backtest com require_validated_costs=True recusa WDO e recusa override não validado de WIN
    bars = [
        {"timestamp": "2026-12-07T10:00:00-03:00", "open": 130000.0, "high": 130050.0, "low": 129950.0, "close": 130000.0},
        {"timestamp": "2026-12-07T10:05:00-03:00", "open": 130000.0, "high": 130200.0, "low": 129950.0, "close": 130150.0},
        {"timestamp": "2026-12-07T10:10:00-03:00", "open": 130150.0, "high": 130250.0, "low": 130100.0, "close": 130200.0},
    ]
    sig = [{"bar_index": 0, "side": "compra", "stop_price": 129900.0, "target_price": 130200.0}]
    with pytest.raises(ValueError, match="nao validado"):
        execution_model.run_unified_backtest(
            bars, sig, symbol="WIN", spec_overrides={"per_contract_fee": 0.01}, require_validated_costs=True
        )

    # 2d. Portão científico do Trial Ledger bloqueia qualquer ativo com costs_validated=False
    verdict = research_ledger.evaluate_trial_verdict(
        symbol="WDO",
        costs_validated=False,
        net_pnl_brl=5000.0,
        stress_2x_net_pnl_brl=4000.0,
        oos_sample_n=200,
        dsr=0.99,
        min_trl_sufficient=True,
        cpcv_positive_rate=0.95,
        pbo=0.05,
        edge_decay_detected=False,
    )
    assert verdict["verdict"] == "AGUARDAR"
    assert verdict["approved_for_paper"] is False
    assert verdict["approved_for_live"] is False
    assert verdict["orders_enabled"] is False


def test_invariant_3_stale_timestamps_and_clock_rollback_always_blocked() -> None:
    # 3a. Gate impõe teto de idade de cotação mesmo se chamador tentar declarar tolerância infinita
    res = safety.evaluate_gate({
        **FULL_TRUE_EVIDENCE,
        "feed_age_ms": safety.FEED_AGE_CEILING_MS + 1,
        "max_feed_age_ms": 999_999_999,
    })
    assert res["decision"] == "BLOQUEADO"
    assert res["entry_permitted"] is False

    # 3b. Simulador paper rejeita tick vencido e timestamp regressivo
    sim = simulation.PaperSimulator()
    sim.update_tick({"symbol": "WIN", "price": 130000.0, "timestamp": "2026-12-07T10:00:00-03:00"})
    with pytest.raises(ValueError, match="fora de sequência"):
        sim.update_tick({"symbol": "WIN", "price": 130010.0, "timestamp": "2026-12-07T09:59:59-03:00"})
    with pytest.raises(ValueError, match="desatualizado"):
        sim.open_position(
            {
                "position_id": "stale-1",
                "idempotency_key": "stale-k1",
                "symbol": "WIN",
                "side": "compra",
                "units": 1,
                "stop_price": 129900.0,
                "target_price": 130200.0,
                "timestamp": "2026-12-07T10:05:00-03:00",
            },
            risk_approved=True,
            max_tick_age_ms=2000,
        )


def test_invariant_4_external_risk_tampering_cannot_loosen_server_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    controls.set_policy(STRICT_POLICY)

    # Tentativa externa de afrouxar todos os limites
    tampered = {k: v * 100 for k, v in STRICT_POLICY.items()}
    effective, notes = controls.effective_limits(tampered)
    assert effective == STRICT_POLICY
    assert len(notes) == len(STRICT_POLICY)

    # Contexto excedendo política do servidor deve bloquear
    risk = risk_controls.evaluate_operational_risk(
        effective,
        {
            "daily_pnl_pct": -2.5,
            "open_risk_pct": 0.0,
            "proposed_risk_pct": 0.5,
            "trades_today": 1,
            "consecutive_losses": 0,
            "spread_ticks": 1.0,
            "quote_age_ms": 50,
            "volatility_pct": 0.3,
            "proposed_units": 5,
            "kill_switch_active": False,
        },
    )
    assert risk["approved"] is False
    assert risk["decision"] == "BLOQUEADO"
    assert risk["orders_enabled"] is False


def test_invariant_5_reused_expired_signals_and_duplicate_orders_blocked() -> None:
    # 5a. Reutilização de chave idempotente no PaperSimulator
    sim = simulation.PaperSimulator()
    sim.update_tick({"symbol": "WIN", "price": 130000.0, "timestamp": "2026-12-07T10:00:00-03:00"})
    intent = {
        "position_id": "pos-1",
        "idempotency_key": "sig-uniq-1",
        "symbol": "WIN",
        "side": "compra",
        "units": 1,
        "stop_price": 129900.0,
        "target_price": 130200.0,
        "timestamp": "2026-12-07T10:00:00-03:00",
    }
    opened = sim.open_position(intent, risk_approved=True, max_tick_age_ms=1000)
    assert opened["orders_enabled"] is False

    with pytest.raises(ValueError, match="idempotente"):
        sim.open_position({**intent, "position_id": "pos-2"}, risk_approved=True, max_tick_age_ms=1000)

    # 5b. Ordem duplicada e transição após estado terminal na máquina de estados
    osm = order_lifecycle.OrderStateMachine()
    osm.submit_order("ord-dup", "cli-1", "WIN", "compra", "LIMIT", 1, reference_price=130000.0, limit_price=130005.0)
    with pytest.raises(ValueError, match="duplicado"):
        osm.submit_order("ord-dup", "cli-2", "WIN", "compra", "LIMIT", 1, reference_price=130000.0, limit_price=130005.0)
    osm.transition("ord-dup", "CANCELED")
    with pytest.raises(RuntimeError, match="Transição inválida"):
        osm.transition("ord-dup", "FILLED", fill_units=1, fill_price=130005.0)


def test_invariant_6_connection_loss_and_edge_decay_force_aguardar() -> None:
    # 6a. Perda de conexão do feed -> poll vazio e gate em AGUARDAR
    replay = feed_adapter.DeterministicReplayAdapter([
        feed_adapter.TickEvent("WIN", 130000.0, 1.0, "2026-12-07T10:00:00-03:00")
    ])
    replay.connect()
    replay.disconnect()
    assert replay.health()["connected"] is False
    assert replay.poll_ticks() == []

    res_disc = safety.evaluate_gate({**FULL_TRUE_EVIDENCE, "feed_healthy": False})
    assert res_disc["decision"] == "BLOQUEADO"
    assert res_disc["entry_permitted"] is False

    # 6b. ProfitDLL sem DLL configurada falha fechado
    profit = feed_adapter.ProfitDLLAdapter(dll_path="")
    with pytest.raises(RuntimeError):
        profit.connect()
    assert profit.health()["orders_enabled"] is False

    # 6c. Edge decay sequencial (Page-Hinkley/CUSUM) bloqueia promoção e recomenda PAUSAR_E_REVISAR
    pnls = [80.0] * 10 + [-90.0] * 10
    drift = drift_monitor.evaluate_execution_drift(
        baseline={"expected_win_rate": 0.55, "expected_avg_pnl": 60.0, "expected_slippage_pts": 5.0},
        observed_trades=[{"net_pnl": p, "slippage_pts": 5.0} for p in pnls],
        min_sample=15,
    )
    assert drift["drift_detected"] is True
    assert drift["stability_state"] == "SUSPENSO"
    assert drift["auto_suspend"] is True
    assert drift["recommendation"] == "SUSPENDER_E_REVALIDAR"
    assert drift["orders_enabled"] is False

    verdict = research_ledger.evaluate_trial_verdict(
        symbol="WIN",
        costs_validated=True,
        net_pnl_brl=500.0,
        stress_2x_net_pnl_brl=300.0,
        oos_sample_n=100,
        dsr=0.98,
        min_trl_sufficient=True,
        cpcv_positive_rate=0.80,
        pbo=0.10,
        edge_decay_detected=True,
    )
    assert verdict["verdict"] == "AGUARDAR"
    assert any("edge decay" in b for b in verdict["blockers"])


def test_invariant_7_clock_sync_guard_blocks_skew_timezone_and_regression() -> None:
    from datetime import datetime, timedelta, timezone

    brt = timezone(timedelta(hours=-3))
    guard = feed_adapter.ClockSyncGuard(max_skew_ms=1000)
    now = datetime(2026, 12, 11, 10, 0, 5, tzinfo=brt)

    # 7a. Evento sincronizado (skew 150ms) -> synced=True, mas ainda AGUARDAR / orders_enabled=False
    ok = guard.verify("WIN", "2026-12-11T10:00:04.850000-03:00", now)
    assert ok["synced"] is True
    assert ok["decision"] == "AGUARDAR"
    assert ok["entry_permitted"] is False
    assert ok["orders_enabled"] is False

    # 7b. Deriva de relógio (skew 5000ms > 1000ms) -> bloqueado fail-closed
    skewed = guard.verify("WIN", "2026-12-11T10:00:00-03:00", now)
    assert skewed["synced"] is False
    assert skewed["reason"] in {"clock_skew_exceeded", "timestamp_regression"}
    assert skewed["decision"] == "AGUARDAR"
    assert skewed["entry_permitted"] is False

    # 7c. Timestamp regressivo -> bloqueado
    reg = guard.verify("WIN", "2026-12-11T10:00:04.100000-03:00", now)
    assert reg["synced"] is False
    assert reg["reason"] == "timestamp_regression"

    # 7d. Timestamp sem fuso horário -> bloqueado
    no_tz = guard.verify("WIN", "2026-12-11T10:00:05", now)
    assert no_tz["synced"] is False
    assert no_tz["reason"] == "missing_timezone"


def test_invariant_8_simulated_position_reconciliation_mismatch_forces_aguardar() -> None:
    sim = simulation.PaperSimulator()
    sim.update_tick({"symbol": "WIN", "price": 130000.0, "timestamp": "2026-12-11T10:00:00-03:00"})
    sim.open_position(
        {
            "position_id": "rec-1",
            "idempotency_key": "rec-k1",
            "symbol": "WIN",
            "side": "compra",
            "units": 2,
            "stop_price": 129800.0,
            "target_price": 130400.0,
            "timestamp": "2026-12-11T10:00:00-03:00",
        },
        risk_approved=True,
        max_tick_age_ms=1000,
    )

    ok_rec = sim.reconcile_positions({"WIN": 2, "WDO": 0})
    assert ok_rec["reconciled"] is True
    assert ok_rec["decision"] == "AGUARDAR"
    assert ok_rec["entry_permitted"] is False
    assert ok_rec["orders_enabled"] is False

    bad_rec = sim.reconcile_positions({"WIN": 0, "WDO": 0})
    assert bad_rec["reconciled"] is False
    assert "WIN" in bad_rec["mismatches"]
    assert bad_rec["mismatches"]["WIN"]["diff"] == 2
    assert bad_rec["decision"] == "AGUARDAR"
    assert bad_rec["entry_permitted"] is False
    assert bad_rec["orders_enabled"] is False


def test_invariant_9_atomic_crash_recovery_detects_tampering_and_quarantines(tmp_path: Path) -> None:
    import json

    state_file = tmp_path / "paper-simulation.json"
    sim1 = simulation.PaperSimulator(state_path=state_file)
    sim1.update_tick({"symbol": "WIN", "price": 130000.0, "timestamp": "2026-12-11T10:00:00-03:00"})
    sim1.open_position(
        {
            "position_id": "crash-1",
            "idempotency_key": "crash-k1",
            "symbol": "WIN",
            "side": "compra",
            "units": 1,
            "stop_price": 129800.0,
            "target_price": 130400.0,
            "timestamp": "2026-12-11T10:00:00-03:00",
        },
        risk_approved=True,
        max_tick_age_ms=1000,
    )

    # 9a. Reinício limpo após crash restaura estado íntegro com SHA-256 válido
    sim2 = simulation.PaperSimulator(state_path=state_file)
    assert sim2.net_positions()["WIN"] == 1

    # 9b. Adulteração externa do arquivo (ex.: alterar preço ou unidades sem atualizar SHA-256)
    raw = json.loads(state_file.read_text(encoding="utf-8"))
    assert "sha256" in raw and len(raw["sha256"]) == 64
    raw["positions"]["crash-1"]["units"] = 99
    state_file.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(RuntimeError, match="corrompido"):
        simulation.PaperSimulator(state_path=state_file)
    # Arquivo adulterado foi movido para quarentena (preservado para auditoria, nunca apagado!)
    quarantined = list(tmp_path.glob("paper-simulation.json.corrompido-*"))
    assert len(quarantined) == 1


def test_invariant_10_duplicate_client_order_id_and_breaker_block_gate() -> None:
    osm = order_lifecycle.OrderStateMachine()
    osm.submit_order("ord-c1", "same-cli-id", "WIN", "compra", "LIMIT", 1, reference_price=130000.0, limit_price=130005.0)
    # Reenvio com novo order_id mas mesmo client_order_id -> bloqueado por idempotência!
    with pytest.raises(ValueError, match="client_order_id duplicado"):
        osm.submit_order("ord-c2", "same-cli-id", "WIN", "compra", "LIMIT", 1, reference_price=130000.0, limit_price=130005.0)

    # Divergência de reconciliação dispara circuit breaker e força evaluate_gate em AGUARDAR
    rec = osm.reconcile_positions({"WIN": 3, "WDO": 0})
    assert rec["reconciled"] is False
    assert rec["breaker_tripped"] is True
    assert rec["orders_enabled"] is False

    gate = safety.evaluate_gate(FULL_TRUE_EVIDENCE, server_breaker_tripped=rec["breaker_tripped"])
    assert gate["decision"] == "BLOQUEADO"
    assert gate["entry_permitted"] is False
    assert gate["order_execution_enabled"] is False
    assert any("Circuit breaker" in b for b in gate["blockers"])


def test_invariant_11_policy_and_effective_limits_cannot_exceed_feed_age_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prumo_engine import storage

    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    # 11a. set_policy recusa política com max_quote_age_ms acima do teto do servidor (5000 ms)
    with pytest.raises(ValueError, match="teto do servidor"):
        controls.set_policy({**STRICT_POLICY, "max_quote_age_ms": safety.FEED_AGE_CEILING_MS + 1})

    # 11b. Mesmo que o banco SQLite contenha um registro legado acima do teto, effective_limits força o teto
    storage.set_state(controls.POLICY_KEY, {**STRICT_POLICY, "max_quote_age_ms": 999_999})
    eff, notes = controls.effective_limits({"max_quote_age_ms": 999_999})
    assert eff is not None
    assert eff["max_quote_age_ms"] == safety.FEED_AGE_CEILING_MS
    assert any("teto do servidor" in n for n in notes)


def test_invariant_12_v31_suspended_strategy_orders_lock_thresholds_and_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seção 12 Manifesto v3.1: veto em SUSPENDED, aborto em ORDERS_ENABLED=True, limiares v3.1, look-ahead, determinismo e RAM."""
    import json
    from prumo_engine import hardware_budget, validation

    # 12a. Veto obrigatório em SUSPENDED / DEGRADED / RETIRED / REJECTED mesmo com todas evidências True
    for bad_state in ("SUSPENDED", "DEGRADED", "RETIRED", "REJECTED"):
        res = safety.evaluate_gate(FULL_TRUE_EVIDENCE, strategy_state=bad_state)
        assert res["decision"] == "BLOQUEADO"
        assert res["entry_permitted"] is False
        assert res["order_execution_enabled"] is False
        assert any(bad_state in b for b in res["blockers"])

    # 12b. Tentativa de violar travas permanentes aborta imediatamente
    for env_key, bad_val in (
        ("ORDERS_ENABLED", "true"),
        ("PRUMO_ORDERS_ENABLED", "1"),
        ("FAIL_CLOSED", "false"),
        ("PRUMO_FAIL_CLOSED", "0"),
        ("PRUMO_SEED", "7"),
    ):
        monkeypatch.setenv(env_key, bad_val)
        with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
            safety.assert_runtime_safety_locks()
        monkeypatch.delenv(env_key, raising=False)

    # 12c. Limiar congelado v3.1 PBO <= 0.10 rejeita PBO = 0.12
    verdict_pbo = research_ledger.evaluate_trial_verdict(
        symbol="WIN",
        costs_validated=True,
        net_pnl_brl=1200.0,
        stress_2x_net_pnl_brl=800.0,
        oos_sample_n=120,
        dsr=0.98,
        min_trl_sufficient=True,
        cpcv_positive_rate=0.85,
        pbo=0.12,
        edge_decay_detected=False,
    )
    assert verdict_pbo["verdict"] == "AGUARDAR"
    assert verdict_pbo["approved_for_paper"] is False
    assert any("PBO" in b for b in verdict_pbo["blockers"])

    # 12d. Determinismo absoluto com seed=42 em validation.full_validation_suite
    series = [0.004, -0.002, 0.005, 0.003, -0.001, 0.006] * 12
    r1 = validation.full_validation_suite(series, n_trials=4, seed=42)
    r2 = validation.full_validation_suite(series, n_trials=4, seed=42)
    assert json.dumps(r1, sort_keys=True) == json.dumps(r2, sort_keys=True)

    # 12e. Ausência de look-ahead: truncar barras futuras não altera trades já concluídos
    bars_full = [
        {"timestamp": f"2026-12-07T10:{i * 5:02d}:00-03:00", "open": 130000.0 + i * 20, "high": 130100.0 + i * 20, "low": 129950.0 + i * 20, "close": 130050.0 + i * 20}
        for i in range(10)
    ]
    bars_mutated_future = [dict(b) for b in bars_full]
    for k in range(5, 10):
        bars_mutated_future[k]["open"] = 120000.0
        bars_mutated_future[k]["high"] = 120100.0
        bars_mutated_future[k]["low"] = 119000.0
        bars_mutated_future[k]["close"] = 119500.0
    sig = [{"bar_index": 0, "side": "compra", "stop_price": 129800.0, "target_price": 130120.0}]
    bt_a = execution_model.run_unified_backtest(bars_full, sig, symbol="WIN")
    bt_b = execution_model.run_unified_backtest(bars_mutated_future, sig, symbol="WIN")
    assert bt_a["trades"][0] == bt_b["trades"][0]

    # 12f. Orçamento de hardware: RAM > 2.5 GB e concorrência pesquisa/monitoramento bloqueados
    with pytest.raises(MemoryError):
        hardware_budget.enforce_memory_budget(simulated_rss_gb=3.0, context="invariant_12")
    guard = hardware_budget.WorkloadIsolationGuard(lock_file=tmp_path / "inv12.lock")
    with guard.acquire("live_monitoring"):
        with pytest.raises(RuntimeError):
            with guard.acquire("heavy_research"):
                pass
