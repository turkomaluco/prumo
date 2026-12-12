from __future__ import annotations

from prumo_engine.drift_monitor import detect_sequential_edge_decay, evaluate_execution_drift


def test_sequential_edge_decay_nominal_series_stays_clear() -> None:
    pnls = [120.0, 95.0, 140.0, 110.0, 130.0, 105.0, 125.0, 115.0, 135.0, 100.0, 120.0, 110.0]
    res = detect_sequential_edge_decay(pnls=pnls, expected_avg_pnl=115.0, min_observations=10)
    assert res["decay_detected"] is False
    assert res["page_hinkley"]["triggered"] is False
    assert res["cusum"]["triggered"] is False
    assert res["alerts"] == []


def test_sequential_edge_decay_detects_regime_drop_and_blocks_orders() -> None:
    healthy = [110.0, 120.0, 105.0, 115.0, 125.0, 110.0, 118.0, 112.0, 122.0, 108.0]
    degraded = [-85.0, -95.0, -110.0, -90.0, -120.0, -100.0, -115.0, -105.0]
    trades = [{"net_pnl": p, "slippage_pts": 1.0} for p in (healthy + degraded)]

    report = evaluate_execution_drift(
        baseline={
            "expected_win_rate": 0.55,
            "expected_avg_pnl": 110.0,
            "expected_slippage_pts": 1.0,
        },
        observed_trades=trades,
        min_sample=15,
    )
    assert report["status"] == "DRIFT_ALERT"
    assert report["stability_state"] == "SUSPENSO"
    assert report["auto_suspend"] is True
    assert report["revalidation_required"] is True
    assert report["drift_detected"] is True
    assert report["orders_enabled"] is False
    assert report["recommendation"] == "SUSPENDER_E_REVALIDAR"
    assert report["sequential_decay"]["decay_detected"] is True
    assert report["sequential_decay"]["page_hinkley"]["triggered"] is True
    assert report["sequential_decay"]["cusum"]["triggered"] is True