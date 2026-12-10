import os
import pytest
from prumo_engine.execution_model import (
    compute_trade_pnl,
    load_contract_specs,
    run_unified_backtest,
)


def _bars(base: float, b1_hi: float, b1_lo: float, b2_open: float, b2_hi: float, b2_lo: float):
    return [
        {"timestamp": "2026-12-07T10:00:00-03:00", "open": base, "high": base + 10.0, "low": base - 10.0, "close": base, "volatility_pct": 0.0},
        {"timestamp": "2026-12-07T10:05:00-03:00", "open": base, "high": b1_hi, "low": b1_lo, "close": b1_lo if b1_lo < base else b1_hi, "volatility_pct": 0.0},
        {"timestamp": "2026-12-07T10:10:00-03:00", "open": b2_open, "high": b2_hi, "low": b2_lo, "close": b2_open, "volatility_pct": 0.0},
    ]


@pytest.mark.parametrize(
    "symbol,base,stop_off,target_off,gap_open",
    [
        ("WIN", 130000.0, -100.0, 200.0, 129700.0),
        ("WDO", 5500.0, -5.0, 10.0, 5485.0),
    ],
)
def test_etapa1_win_loss_and_stop_gap_on_open(symbol, base, stop_off, target_off, gap_open):
    assert os.environ.get("PRUMO_SEED") == "42"
    assert os.environ.get("PRUMO_FAIL_CLOSED") == "true"
    assert os.environ.get("PRUMO_ORDERS_ENABLED") == "false"

    spec = load_contract_specs()[symbol]
    sig = [{"bar_index": 0, "side": "compra", "stop_price": base + stop_off, "target_price": base + target_off}]
    safe_lo = base + (stop_off * 0.5)

    exp_win_net = compute_trade_pnl(spec, "compra", 1, base, base + target_off)["net_pnl"]
    exp_loss_net = compute_trade_pnl(spec, "compra", 1, base, base + stop_off)["net_pnl"]
    exp_gap_net = compute_trade_pnl(spec, "compra", 1, base, gap_open)["net_pnl"]

    bt_win = run_unified_backtest(
        _bars(base, base + target_off, safe_lo, base + target_off, base + target_off + 5.0, base + target_off - 5.0),
        sig,
        symbol=symbol,
        units=1,
        spread_ticks=0.0,
        max_hold_bars=2,
    )
    assert bt_win["orders_enabled"] is False
    assert bt_win["trades"][0]["exit_reason"] == "target"
    assert bt_win["trades"][0]["net_pnl"] == pytest.approx(exp_win_net, abs=1e-4)

    bt_loss = run_unified_backtest(
        _bars(base, base + 5.0, base + stop_off, base + stop_off, base + 5.0, base + stop_off),
        sig,
        symbol=symbol,
        units=1,
        spread_ticks=0.0,
        max_hold_bars=2,
    )
    assert bt_loss["trades"][0]["exit_reason"] == "stop"
    assert bt_loss["trades"][0]["exit_price"] == pytest.approx(base + stop_off, abs=1e-4)
    assert bt_loss["trades"][0]["net_pnl"] == pytest.approx(exp_loss_net, abs=1e-4)

    bt_gap = run_unified_backtest(
        _bars(base, base + 5.0, safe_lo, gap_open, gap_open + 5.0, gap_open - 5.0),
        sig,
        symbol=symbol,
        units=1,
        spread_ticks=0.0,
        max_hold_bars=2,
    )
    assert bt_gap["trades"][0]["exit_reason"] == "stop_gap"
    assert bt_gap["trades"][0]["exit_price"] == pytest.approx(gap_open, abs=1e-4)
    assert bt_gap["trades"][0]["net_pnl"] == pytest.approx(exp_gap_net, abs=1e-4)


def test_etapa1_blocks_unvalidated_costs_when_required():
    wdo_spec = load_contract_specs()["WDO"]
    assert wdo_spec.validated is False
    with pytest.raises(ValueError):
        run_unified_backtest(
            _bars(5500.0, 5505.0, 5495.0, 5502.0, 5505.0, 5498.0),
            [{"bar_index": 0, "side": "compra", "stop_price": 5495.0, "target_price": 5510.0}],
            symbol="WDO",
            units=1,
            spread_ticks=0.0,
            max_hold_bars=2,
            require_validated_costs=True,
        )

def test_etapa1_round_turn_fees_and_adverse_slippage():
    assert os.environ.get("PRUMO_SEED") == "42"
    assert os.environ.get("PRUMO_FAIL_CLOSED") == "true"
    assert os.environ.get("PRUMO_ORDERS_ENABLED") == "false"

    base = 130000.0
    sig = [{"bar_index": 0, "side": "compra", "stop_price": base - 100.0, "target_price": base + 200.0}]
    bars = _bars(base, base + 200.0, base - 50.0, base + 200.0, base + 205.0, base + 195.0)

    zero_cost = run_unified_backtest(
        bars,
        sig,
        symbol="WIN",
        spec_overrides={"per_contract_fee": 0.0, "validated": True},
        units=2,
        spread_ticks=0.0,
        max_hold_bars=2,
    )
    with_friction = run_unified_backtest(
        bars,
        sig,
        symbol="WIN",
        spec_overrides={"per_contract_fee": 0.30, "validated": True},
        units=2,
        spread_ticks=1.0,
        max_hold_bars=2,
    )

    assert zero_cost["orders_enabled"] is False
    assert with_friction["orders_enabled"] is False
    assert with_friction["trades"][0]["fees"] == pytest.approx(2.0 * 0.30 * 2, abs=1e-4)
    assert with_friction["trades"][0]["slippage_in_pts"] > 0.0
    assert with_friction["trades"][0]["net_pnl"] < zero_cost["trades"][0]["net_pnl"]
