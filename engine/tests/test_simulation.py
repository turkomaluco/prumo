import pytest
from prumo_engine.simulation import PaperSimulator


def sim_with_tick():
    sim = PaperSimulator()
    sim.update_tick({"symbol": "WIN", "price": 128000, "timestamp": "2026-12-01T10:00:00.000-03:00"})
    return sim


def intent(**overrides):
    base = {"position_id": "paper-1", "idempotency_key": "idem-1", "symbol": "WIN",
            "side": "compra", "units": 1, "stop_price": 127900,
            "target_price": 128200, "timestamp": "2026-12-01T10:00:00.000-03:00",
            "entry_cost": 1.5}
    return {**base, **overrides}


def test_simulated_position_opens_and_closes_net_of_costs():
    sim = sim_with_tick()
    opened = sim.open_position(intent(), risk_approved=True)
    assert opened["mode"] == "PAPER" and opened["orders_enabled"] is False
    closed = sim.close_position("paper-1", 128100, "2026-12-01T10:01:00-03:00", exit_cost=1.5)
    assert closed["gross_pnl"] == 100
    assert closed["net_pnl"] == 97
    assert sim.status()["closed_positions"] == 1


def test_simulation_cannot_open_without_risk_approval():
    with pytest.raises(PermissionError):
        sim_with_tick().open_position(intent(), risk_approved=False)


def test_duplicate_idempotency_key_is_rejected():
    sim = sim_with_tick()
    sim.open_position(intent(), risk_approved=True)
    with pytest.raises(ValueError, match="duplicada"):
        sim.open_position(intent(position_id="paper-2"), risk_approved=True)


def test_stale_or_out_of_order_tick_is_rejected():
    sim = sim_with_tick()
    with pytest.raises(ValueError, match="sequência"):
        sim.update_tick({"symbol": "WIN", "price": 128001, "timestamp": "2026-12-01T09:59:59-03:00"})


def test_stop_target_geometry_is_validated():
    with pytest.raises(ValueError, match="stop"):
        sim_with_tick().open_position(intent(stop_price=128100), risk_approved=True)


def test_only_win_and_wdo_are_accepted():
    sim = PaperSimulator()
    with pytest.raises(ValueError, match="WIN ou WDO"):
        sim.update_tick({"symbol": "PETR4", "price": 30, "timestamp": "2026-12-01T10:00:00-03:00"})


def test_new_tick_automatically_triggers_stop_and_records_gap_fill():
    sim = sim_with_tick()
    sim.open_position(intent(exit_cost=2.0), risk_approved=True)
    result = sim.update_tick({"symbol": "WIN", "price": 127850,
                              "timestamp": "2026-12-01T10:01:00-03:00"})
    assert len(result["triggered_closes"]) == 1
    closed = result["triggered_closes"][0]
    assert closed["close_reason"] == "stop"
    assert closed["exit_price"] == 127850
    assert closed["net_pnl"] == -153.5
    assert sim.status()["open_positions"] == []


def test_timestamp_without_timezone_is_rejected():
    sim = PaperSimulator()
    with pytest.raises(ValueError, match="fuso"):
        sim.update_tick({"symbol": "WIN", "price": 128000, "timestamp": "2026-12-01T10:00:00"})


def test_open_paper_position_and_idempotency_survive_service_restart(tmp_path):
    state = tmp_path / "paper-simulation.json"
    first = PaperSimulator(state_path=state)
    first.update_tick({"symbol": "WDO", "price": 6000.0,
                       "timestamp": "2026-12-01T10:00:00-03:00"})
    paper_intent = {"position_id": "persist-1", "idempotency_key": "persist-key-1",
                    "symbol": "WDO", "side": "venda", "units": 1,
                    "stop_price": 6010, "target_price": 5980,
                    "timestamp": "2026-12-01T10:00:00-03:00"}
    first.open_position(paper_intent, risk_approved=True)

    restarted = PaperSimulator(state_path=state)
    assert len(restarted.status()["open_positions"]) == 1
    with pytest.raises(ValueError, match="duplicada"):
        restarted.open_position({**paper_intent, "position_id": "persist-2"}, risk_approved=True)


def test_corrupt_paper_state_fails_closed_instead_of_resetting(tmp_path):
    state = tmp_path / "paper-simulation.json"
    state.write_text("{invalid", encoding="utf-8")
    with pytest.raises(RuntimeError, match="simulação bloqueada"):
        PaperSimulator(state_path=state)


def test_short_target_is_triggered_by_next_tick():
    sim = PaperSimulator()
    sim.update_tick({"symbol": "WDO", "price": 6000,
                     "timestamp": "2026-12-01T10:00:00-03:00"})
    sim.open_position({"position_id": "short-1", "idempotency_key": "short-key",
                       "symbol": "WDO", "side": "venda", "units": 2,
                       "stop_price": 6010, "target_price": 5980,
                       "timestamp": "2026-12-01T10:00:00-03:00"}, risk_approved=True)
    result = sim.update_tick({"symbol": "WDO", "price": 5975,
                              "timestamp": "2026-12-01T10:01:00-03:00"})
    assert result["triggered_closes"][0]["close_reason"] == "target"
    assert result["triggered_closes"][0]["gross_pnl"] == 50


def test_close_timestamp_before_open_is_rejected_without_losing_position():
    sim = sim_with_tick()
    sim.open_position(intent(), risk_approved=True)
    with pytest.raises(ValueError, match="anterior à abertura"):
        sim.close_position("paper-1", 128050, "2026-12-01T09:59:00-03:00")
    assert len(sim.status()["open_positions"]) == 1


def test_open_intent_timestamp_cannot_precede_entry_tick():
    sim = sim_with_tick()
    with pytest.raises(ValueError, match="anterior ao tick"):
        sim.open_position(intent(timestamp="2026-12-01T09:59:00-03:00"), risk_approved=True)


def test_close_timestamp_requires_timezone():
    sim = sim_with_tick()
    sim.open_position(intent(), risk_approved=True)
    with pytest.raises(ValueError, match="fuso"):
        sim.close_position("paper-1", 128050, "2026-12-01T10:01:00")
    assert len(sim.status()["open_positions"]) == 1
