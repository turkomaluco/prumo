"""Testes do armazenamento Parquet/DuckDB (8 GB RAM), qualidade por pregão, regras intradiárias B3 e guardiões de feed."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from prumo_engine import execution_model, feed_adapter, market_store, safety


def test_session_quality_blocks_anomalous_days_and_parquet_query_filters(tmp_path: Path) -> None:
    csv_path = tmp_path / "win_1m_sample.csv"
    lines = ["timestamp,open,high,low,close,volume"]
    # Pregão 1 (2026-11-03): 40 barras limpas
    t0 = datetime(2026, 11, 3, 9, 0, tzinfo=timezone(timedelta(hours=-3)))
    px = 130000.0
    for i in range(40):
        ts = (t0 + timedelta(minutes=i)).isoformat()
        lines.append(f"{ts},{px},{px + 20},{px - 20},{px + 5},1000")
        px += 5.0

    # Pregão 2 (2026-11-04): salto intradiário anômalo de 2500 pts -> deve ser BLOQUEADO
    t1 = datetime(2026, 11, 4, 9, 0, tzinfo=timezone(timedelta(hours=-3)))
    px = 130500.0
    for i in range(40):
        ts = (t1 + timedelta(minutes=i)).isoformat()
        if i == 20:
            px += 2500.0
        lines.append(f"{ts},{px},{px + 20},{px - 20},{px + 5},1000")
        px += 5.0

    # Pregão 3 (2026-11-05): apenas 10 barras (< min_bars_per_session=30) -> BLOQUEADO
    t2 = datetime(2026, 11, 5, 9, 0, tzinfo=timezone(timedelta(hours=-3)))
    for i in range(10):
        ts = (t2 + timedelta(minutes=i)).isoformat()
        lines.append(f"{ts},131000,131020,130980,131005,1000")

    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    bars, manifest = market_store.evaluate_session_quality(csv_path, "WIN", min_bars_per_session=30)
    assert manifest["orders_enabled"] is False
    assert manifest["total_sessions"] == 3
    assert manifest["clean_sessions_count"] == 1
    assert manifest["blocked_sessions_count"] == 2
    assert set(manifest["blocked_sessions"]) == {"2026-11-04", "2026-11-05"}
    assert len(bars) == 90

    if market_store.duckdb_available():
        store_root = tmp_path / "parquet_store"
        ing = market_store.ingest_csv_to_partitioned_parquet(csv_path, "WIN", store_root, min_bars_per_session=30)
        assert ing["parquet_partitions_count"] == 1
        assert ing["clean_sessions_count"] == 1
        assert ing["orders_enabled"] is False

        clean_only = market_store.query_clean_bars(store_root, "WIN", exclude_blocked_sessions=True)
        assert len(clean_only) == 40
        assert all(b["timestamp"].startswith("2026-11-03") for b in clean_only)

        all_rows = market_store.query_clean_bars(store_root, "WIN", exclude_blocked_sessions=False)
        assert len(all_rows) == 90


def test_execution_model_intraday_flat_daily_stop_and_loss_streak() -> None:
    # Testa zeragem compulsória antes de 18:10 BRT e trava de perdas consecutivas no mesmo pregão
    bars = [
        {"timestamp": "2026-11-03T10:00:00-03:00", "open": 130000, "high": 130020, "low": 129980, "close": 130000, "volatility_pct": 0.0},
        {"timestamp": "2026-11-03T10:05:00-03:00", "open": 130000, "high": 130010, "low": 129850, "close": 129880, "volatility_pct": 0.0},
        {"timestamp": "2026-11-03T10:10:00-03:00", "open": 129880, "high": 129900, "low": 129700, "close": 129720, "volatility_pct": 0.0},
        {"timestamp": "2026-11-03T10:15:00-03:00", "open": 129720, "high": 129750, "low": 129500, "close": 129520, "volatility_pct": 0.0},
        {"timestamp": "2026-11-03T18:05:00-03:00", "open": 129520, "high": 129560, "low": 129500, "close": 129540, "volatility_pct": 0.0},
        {"timestamp": "2026-11-03T18:10:00-03:00", "open": 129540, "high": 129560, "low": 129520, "close": 129550, "volatility_pct": 0.0},
        {"timestamp": "2026-11-04T09:05:00-03:00", "open": 131000, "high": 131050, "low": 130950, "close": 131020, "volatility_pct": 0.0},
    ]
    # 1º sinal gera perda (stop 129900), 2º sinal deve ser bloqueado por max_consecutive_losses_per_day=1
    signals = [
        {"bar_index": 0, "side": "compra", "stop_price": 129900, "target_price": 130300},
        {"bar_index": 2, "side": "compra", "stop_price": 129600, "target_price": 130000},
    ]
    res = execution_model.run_unified_backtest(
        bars,
        signals,
        symbol="WIN",
        spread_ticks=0.0,
        max_hold_bars=10,
        force_intraday_flat=True,
        flat_hhmm="18:10",
        max_consecutive_losses_per_day=1,
    )
    assert res["trades_count"] == 1
    assert res["orders_enabled"] is False

    # Testa zeragem compulsória às 18:10 sem carregar para o pregão seguinte (04/11)
    sig_late = [{"bar_index": 3, "side": "compra", "stop_price": 129000, "target_price": 132000}]
    res_flat = execution_model.run_unified_backtest(
        bars,
        sig_late,
        symbol="WIN",
        spread_ticks=0.0,
        max_hold_bars=10,
        force_intraday_flat=True,
        flat_hhmm="18:10",
    )
    assert res_flat["trades_count"] == 1
    assert res_flat["trades"][0]["exit_time"] == "2026-11-03T18:10:00-03:00"
    assert res_flat["trades"][0]["exit_reason"] == "intraday_flat"


def test_stage4_feed_guardians_and_stage5_gate_drift_integrity() -> None:
    # FeedWatchdog
    wd = feed_adapter.FeedWatchdog(max_silence_ms=3000)
    assert wd.check(1000)["healthy"] is False
    wd.record_heartbeat(10_000)
    assert wd.check(12_500)["healthy"] is True
    assert wd.check(14_000)["healthy"] is False
    assert wd.check(9_000)["reason"] == "clock_skew_negative"

    # StaleDataDetector
    sd = feed_adapter.StaleDataDetector(max_age_ms=2000, max_future_skew_ms=500)
    now = datetime(2026, 12, 11, 10, 0, 5, tzinfo=timezone.utc)
    assert sd.evaluate("2026-12-11T10:00:04+00:00", now)["fresh"] is True
    assert sd.evaluate("2026-12-11T10:00:00+00:00", now)["reason"] == "stale_quote"
    assert sd.evaluate("2026-12-11T10:00:08+00:00", now)["reason"] == "clock_skew_future"
    assert sd.evaluate("2026-12-11T10:00:04", now)["reason"] == "missing_timezone"

    # ReconnectManager sem duplicação
    rm = feed_adapter.ReconnectManager(base_backoff_s=1.0, max_backoff_s=8.0)
    assert rm.next_backoff_seconds() == 1.0
    assert rm.next_backoff_seconds() == 2.0
    rm.mark_connected()
    assert rm.next_backoff_seconds() == 1.0
    assert rm.accept_event("WIN|2026-12-11T10:00:01Z|seq1") is True
    assert rm.accept_event("WIN|2026-12-11T10:00:01Z|seq1") is False

    # Estágio 5: evaluate_gate bloqueia em drift_clear=False, server_drift_detected=True ou data_integrity_ok=False
    full_ev = {
        "real_market_data": True,
        "feed_healthy": True,
        "feed_age_ms": 100,
        "out_of_sample_validated": True,
        "calibrated_probability": True,
        "positive_net_edge": True,
        "costs_validated_for_contract": True,
        "risk_limits_ok": True,
        "kill_switch_active": False,
        "manual_arming_active": True,
    }
    r_drift = safety.evaluate_gate({**full_ev, "drift_clear": False})
    assert r_drift["decision"] == "BLOQUEADO" and r_drift["entry_permitted"] is False
    r_srv_drift = safety.evaluate_gate(full_ev, server_drift_detected=True)
    assert r_srv_drift["decision"] == "BLOQUEADO" and r_srv_drift["entry_permitted"] is False
    r_int = safety.evaluate_gate({**full_ev, "data_integrity_ok": False})
    assert r_int["decision"] == "BLOQUEADO" and r_int["entry_permitted"] is False
