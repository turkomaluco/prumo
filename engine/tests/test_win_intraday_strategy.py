from __future__ import annotations

import pytest

from prumo_engine.batch_research import (
    apply_intraday_risk_guards,
    generate_win_intraday_signals,
    normalize_bar_volatility_pct,
    resample_ohlcv_bars,
)


def _sample_1m_bars(n: int = 240, start_date: str = "2026-05-04") -> list[dict]:
    bars: list[dict] = []
    price = 180000.0
    for idx in range(n):
        minute_of_day = 9 * 60 + 30 + idx
        hh = (minute_of_day // 60) % 24
        mm = minute_of_day % 60
        day_offset = (minute_of_day // 60) // 24
        day_num = int(start_date[-2:]) + day_offset
        ts = f"{start_date[:8]}{day_num:02d} {hh:02d}:{mm:02d}:00"
        delta = 45.0 if (idx % 17 == 0) else (-12.0 if (idx % 11 == 0) else 6.0)
        o = price
        c = o + delta
        h = max(o, c) + 55.0
        l = min(o, c) - 55.0
        bars.append(
            {
                "timestamp": ts,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": 1200.0 + (idx % 5) * 300.0,
            }
        )
        price = c
    return bars


def test_volatility_pct_is_capped_for_aggregated_bars():
    agg_pct = normalize_bar_volatility_pct(
        180000.0, 181200.0, 179000.0, 180050.0, is_aggregated=True
    )
    assert 0.0 <= agg_pct <= 0.25


def test_resample_ohlcv_bars_5m_and_15m():
    bars_1m = _sample_1m_bars(90)
    bars_5m = resample_ohlcv_bars(bars_1m, 5)
    bars_15m = resample_ohlcv_bars(bars_1m, 15)
    assert len(bars_5m) == 18
    assert len(bars_15m) == 6
    assert bars_5m[0]["open"] == bars_1m[0]["open"]
    assert bars_5m[0]["close"] == bars_1m[4]["close"]


def test_generate_win_intraday_signals_respects_stop_cap_and_windows():
    bars_1m = _sample_1m_bars(420)
    bundle = generate_win_intraday_signals(bars_1m, stop_cap_pts=250.0, payoff_r=1.5)
    for sig in bundle["signals_5m_tarde"]:
        assert "13:00" <= sig["timestamp"][11:16] <= "16:15"
        risk = abs(bundle["bars_5m"][sig["bar_index"]]["close"] - sig["stop_price"])
        assert risk <= 250.0 + 1e-6

    for sig in bundle["signals_15m_manha"]:
        assert "09:30" <= sig["timestamp"][11:16] <= "12:00"
        risk = abs(bundle["bars_15m"][sig["bar_index"]]["close"] - sig["stop_price"])
        assert risk <= 250.0 + 1e-6


def test_apply_intraday_risk_guards_blocks_overnight_overlap_and_daily_loss():
    raw_trades = [
        {"entry_time": "2026-05-04 16:00:00", "exit_time": "2026-05-05 09:05:00", "net_pnl": 100.0},
        {"entry_time": "2026-05-05 10:00:00", "exit_time": "2026-05-05 10:30:00", "net_pnl": -50.0},
        {"entry_time": "2026-05-05 10:15:00", "exit_time": "2026-05-05 11:00:00", "net_pnl": 60.0},
        {"entry_time": "2026-05-05 13:10:00", "exit_time": "2026-05-05 13:40:00", "net_pnl": -40.0},
        {"entry_time": "2026-05-05 14:10:00", "exit_time": "2026-05-05 14:40:00", "net_pnl": 120.0},
    ]
    res = apply_intraday_risk_guards(raw_trades, daily_max_loss_brl=75.0, initial_capital=1000.0)
    assert res["orders_enabled"] is False
    assert res["trades_count"] == 2
    assert res["net_pnl"] == pytest.approx(-90.0)
    assert res["final_equity"] == pytest.approx(910.0)