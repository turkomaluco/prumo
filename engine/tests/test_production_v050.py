"""Testes completos do Bloco E (v0.5.0): máquina de estados de ordem, circuit breakers, reconciliação, drift e telemetria."""
from __future__ import annotations

from prumo_engine import drift_monitor, order_lifecycle, telemetry


def test_order_lifecycle_partial_fill_and_reconciliation() -> None:
    osm = order_lifecycle.OrderStateMachine()
    o = osm.submit_order("ord-1", "cli-1", "WIN", "compra", "LIMIT", 5, reference_price=130000.0, limit_price=130010.0)
    assert o["state"] == "SENT" and o["orders_enabled"] is False

    o = osm.transition("ord-1", "ACK")
    o = osm.transition("ord-1", "PARTIAL_FILLED", fill_units=2, fill_price=130005.0)
    assert o["filled_units"] == 2 and o["remaining_units"] == 3

    o = osm.transition("ord-1", "FILLED", fill_units=3, fill_price=130010.0)
    assert o["state"] == "FILLED" and o["is_terminal"] is True
    assert o["avg_fill_price"] == 130008.0

    rec_ok = osm.reconcile_positions({"WIN": 5, "WDO": 0})
    assert rec_ok["reconciled"] is True

    # Divergência dispara circuit breaker imediatamente
    rec_bad = osm.reconcile_positions({"WIN": 4, "WDO": 0})
    assert rec_bad["reconciled"] is False and rec_bad["breaker_tripped"] is True


def test_circuit_breakers_price_collar_rejections_and_drawdown() -> None:
    policy = order_lifecycle.CircuitBreakerPolicy(max_rejections_window=2, price_collar_pct=0.01, max_intraday_drawdown_brl=200.0)
    osm = order_lifecycle.OrderStateMachine(policy=policy)

    # Price collar bloqueia ordem 5% fora da referência
    try:
        osm.submit_order("ord-bad", "cli-bad", "WDO", "compra", "LIMIT", 1, reference_price=5800.0, limit_price=6100.0)
        raise AssertionError("Deveria bloquear price collar")
    except ValueError as exc:
        assert "Price collar" in str(exc)

    # Rajada de 2 rejeições aciona circuit breaker
    osm.submit_order("ord-r1", "cli-r1", "WDO", "compra", "LIMIT", 1, reference_price=5800.0, limit_price=5805.0)
    osm.transition("ord-r1", "REJECTED", reason="margin")
    osm.submit_order("ord-r2", "cli-r2", "WDO", "compra", "LIMIT", 1, reference_price=5800.0, limit_price=5805.0)
    osm.transition("ord-r2", "REJECTED", reason="margin")
    assert osm.status()["breaker_tripped"] is True

    # Rearme exige confirmação explícita
    osm.reset_breaker(confirm=True)
    assert osm.status()["breaker_tripped"] is False

    # Drawdown intradiário aciona breaker
    osm.record_intraday_pnl(100.0)
    dd = osm.record_intraday_pnl(-120.0)
    assert dd["breaker_tripped"] is True


def test_drift_monitor_nominal_and_alert() -> None:
    baseline = {"expected_win_rate": 0.50, "expected_avg_pnl": 10.0, "expected_slippage_pts": 5.0}
    nominal_trades = [{"net_pnl": 40.0 if i % 2 == 0 else -20.0, "slippage_pts": 5.0} for i in range(20)]
    res_ok = drift_monitor.evaluate_execution_drift(baseline, nominal_trades, min_sample=15)
    assert res_ok["drift_detected"] is False and res_ok["status"] == "NOMINAL"

    degraded_trades = [{"net_pnl": -35.0 if i % 4 != 0 else 15.0, "slippage_pts": 15.0} for i in range(20)]
    res_bad = drift_monitor.evaluate_execution_drift(baseline, degraded_trades, min_sample=15)
    assert res_bad["drift_detected"] is True
    assert res_bad["status"] == "DRIFT_ALERT"
    assert len(res_bad["alerts"]) >= 2


def test_hotpath_benchmark_speed() -> None:
    bench = telemetry.run_hotpath_benchmark(iterations=300)
    assert bench["iterations"] == 300
    # Caminho crítico em memória deve rodar bem abaixo de 1 ms (1000 us) no p95
    assert bench["stages"]["hotpath_total"]["p95_us"] < 1000.0
