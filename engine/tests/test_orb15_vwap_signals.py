from prumo_engine.batch_research import generate_orb15_vwap_signals


def test_generate_orb15_vwap_signals_buy_and_max_one_per_day():
    bars = [
        {"timestamp": "2025-06-02T09:00:00-03:00", "open": 130000.0, "high": 130300.0, "low": 129900.0, "close": 130200.0, "volume": 100.0},
        {"timestamp": "2025-06-02T09:05:00-03:00", "open": 130200.0, "high": 130400.0, "low": 130000.0, "close": 130350.0, "volume": 100.0},
        {"timestamp": "2025-06-02T09:10:00-03:00", "open": 130350.0, "high": 130500.0, "low": 130100.0, "close": 130400.0, "volume": 100.0},
        {"timestamp": "2025-06-02T09:15:00-03:00", "open": 130400.0, "high": 130550.0, "low": 130250.0, "close": 130300.0, "volume": 100.0},
        {"timestamp": "2025-06-02T09:20:00-03:00", "open": 130300.0, "high": 130450.0, "low": 130150.0, "close": 130250.0, "volume": 100.0},
        {"timestamp": "2025-06-02T09:25:00-03:00", "open": 130250.0, "high": 130900.0, "low": 130200.0, "close": 130800.0, "volume": 300.0},
        {"timestamp": "2025-06-02T09:30:00-03:00", "open": 130800.0, "high": 131200.0, "low": 130700.0, "close": 131100.0, "volume": 350.0},
    ]
    sigs = generate_orb15_vwap_signals(bars)
    assert len(sigs) == 1
    assert sigs[0]["side"] == "BUY"
    assert sigs[0]["candidate"] == "CUT1200_R30_V12_MAX08"
    assert sigs[0]["breakeven_r"] == 1.0
