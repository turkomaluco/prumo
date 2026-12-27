"""Testes completos da v0.7.0: batch_research (cloud runner), auto-resolve, captura 5/15/60m e coletores PTAX/Focus."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from prumo_engine import batch_research, feed_adapter, forward_journal, macro_bcb


def test_batch_research_csv_checkpoint_and_cycle(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    csv_file = tmp_path / "WIN_M5.csv"
    lines = ["timestamp;open;high;low;close;volume"]
    base_dt = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)
    price = 130000.0
    for i in range(650):
        # Cria onda suave para disparar cruzamentos SMA20
        delta = 35.0 if (i // 25) % 2 == 0 else -25.0
        o = price
        c = price + delta
        h = max(o, c) + 20.0
        low_v = min(o, c) - 20.0
        ts = (base_dt + timedelta(minutes=5 * i)).isoformat()
        lines.append(f"{ts};{o:.2f};{h:.2f};{low_v:.2f};{c:.2f};1500")
        price = c
    csv_file.write_text("\n".join(lines), encoding="utf-8")

    bars = batch_research.load_ohlcv_csv(csv_file)
    assert len(bars) == 650

    rep1 = batch_research.run_research_cycle(bars, symbol="WIN", window_bars=300, step_bars=150, max_windows=1)
    assert rep1["windows_processed_now"] == 1
    assert rep1["completed_windows_total"] == 1
    assert rep1["finished_dataset"] is False

    # Segunda chamada retoma do checkpoint exatamente onde parou
    rep2 = batch_research.run_research_cycle(bars, symbol="WIN", window_bars=300, step_bars=150, max_windows=10)
    assert rep2["completed_windows_total"] == 3
    assert rep2["finished_dataset"] is True
    assert rep2["orders_enabled"] is False


def test_forward_journal_auto_resolve_and_reaction_capture(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "fj"))
    rec = forward_journal.record_forward_decision({
        "symbol": "WIN",
        "side": "compra",
        "strategy_id": "trend_pullback",
        "entry_price_ref": 130000.0,
        "stop_price": 129900.0,
        "target_price": 130200.0,
        "expected_cost": 0.5,
        "decision": "CANDIDATO_A_ENTRADA",
    })
    now_utc = datetime.now(timezone.utc) + timedelta(minutes=5)
    bars = [
        {"timestamp": now_utc.isoformat(), "open": 130000.0, "high": 130120.0, "low": 129980.0, "close": 130100.0},
        {"timestamp": (now_utc + timedelta(minutes=5)).isoformat(), "open": 130100.0, "high": 130250.0, "low": 130090.0, "close": 130220.0},
        {"timestamp": (now_utc + timedelta(minutes=15)).isoformat(), "open": 130220.0, "high": 130300.0, "low": 130180.0, "close": 130280.0},
        {"timestamp": (now_utc + timedelta(minutes=60)).isoformat(), "open": 130280.0, "high": 130310.0, "low": 130140.0, "close": 130150.0},
    ]
    resolved = forward_journal.auto_resolve_from_bars(bars, "WIN")
    assert resolved["resolved"] == 1
    assert resolved["details"][0]["decision_id"] == rec["decision_id"]
    assert resolved["details"][0]["outcome"] == "target"

    event_dt = datetime(2026, 4, 10, 14, 0, tzinfo=timezone.utc)  # 11:00 BRT (evita virada de dia em +60m)
    event_bars = [
        {"timestamp": event_dt.isoformat(), "open": 130000.0, "high": 130120.0, "low": 129980.0, "close": 130100.0},
        {"timestamp": (event_dt + timedelta(minutes=5)).isoformat(), "open": 130100.0, "high": 130250.0, "low": 130090.0, "close": 130220.0},
        {"timestamp": (event_dt + timedelta(minutes=15)).isoformat(), "open": 130220.0, "high": 130300.0, "low": 130180.0, "close": 130280.0},
        {"timestamp": (event_dt + timedelta(minutes=60)).isoformat(), "open": 130280.0, "high": 130310.0, "low": 130140.0, "close": 130150.0},
    ]
    cap = forward_journal.capture_event_reactions_from_bars(
        event_uid="bcb-copom-test",
        instrument="WIN",
        scheduled_at=event_dt.isoformat(),
        bars=event_bars,
    )
    assert cap["recorded"] == 3
    summary = forward_journal.summarize_conditional_reactions("WIN")
    assert summary["horizons"]["5"]["count"] == 1
    assert summary["horizons"]["15"]["count"] == 1
    assert summary["horizons"]["60"]["count"] == 1


def test_macro_ptax_and_focus_collectors() -> None:
    fake_ptax = json.dumps({
        "value": [{"dataHoraCotacao": "2026-12-01 13:00:00.0", "cotacaoCompra": 5.812, "cotacaoVenda": 5.813}]
    }).encode("utf-8")
    fake_focus = json.dumps({
        "value": [{"Indicador": "IPCA", "Data": "2026-12-01", "DataReferencia": "12/2026", "Mediana": 0.48, "Media": 0.49, "numeroRespondentes": 110}]
    }).encode("utf-8")

    class _Resp:
        def __init__(self, data: bytes):
            self._data = data
        def read(self, _n: int = -1) -> bytes:
            return self._data
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    with mock.patch("urllib.request.OpenerDirector.open", return_value=_Resp(fake_ptax)):
        ptax = macro_bcb.fetch_ptax_series(date(2026, 12, 1), date(2026, 12, 2))
        assert len(ptax) == 1 and ptax[0]["sell"] == 5.813

    with mock.patch("urllib.request.OpenerDirector.open", return_value=_Resp(fake_focus)):
        focus = macro_bcb.fetch_focus_expectations("IPCA", date(2026, 12, 1), date(2026, 12, 2))
        assert len(focus) == 1 and focus[0]["median"] == 0.48
def test_feed_book_callbacks_and_active_registry() -> None:
    events_seen: list[str] = []
    cb = feed_adapter.ProfitDLLCallbackRegistry()
    cb.on_tick(lambda t: events_seen.append(f"tick:{t.symbol}"))
    cb.on_book(lambda b: events_seen.append(f"book:{b.symbol}:{b.spread}"))

    t_evt = feed_adapter.TickEvent("WIN", 130010.0, 4.0, "2026-12-04T10:00:00-03:00", 130005.0, 130010.0, 1.0)
    b_evt = feed_adapter.BookSnapshot("WIN", "2026-12-04T10:00:00-03:00", ((130005.0, 20.0),), ((130010.0, 15.0),))
    assert b_evt.spread == 5.0
    assert cb.emit_tick(t_evt) == 1
    assert cb.emit_book(b_evt) == 1
    assert events_seen == ["tick:WIN", "book:WIN:5.0"]

    replay = feed_adapter.DeterministicReplayAdapter([t_evt], [b_evt])
    replay.connect()
    replay.subscribe("WIN")
    feed_adapter.set_active_feed_adapter(replay)
    try:
        assert len(replay.poll_ticks()) == 1
        assert len(replay.poll_books()) == 1
        st = feed_adapter.feed_status()
        assert st["active_adapter"] == "deterministic_replay"
    finally:
        feed_adapter.set_active_feed_adapter(None)
