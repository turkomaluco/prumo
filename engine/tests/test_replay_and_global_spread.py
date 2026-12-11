"""Testes do Harness de Replay Determinístico (Estágio 4) e Spread com Ativo Global de Referência (Seção 3)."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from prumo_engine import feed_adapter, informative_signals, replay_runner, simulation

BRT = timezone(timedelta(hours=-3))


def test_deterministic_microstructure_replay_enforces_all_stage4_guardians() -> None:
    t0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=BRT)
    events = []

    # 20 eventos saudáveis de forte agressão compradora + book comprador -> gera candidato de compra (sempre AGUARDAR / orders_enabled=False)
    for i in range(20):
        ts_dt = t0 + timedelta(seconds=i)
        ts = ts_dt.isoformat()
        tick = feed_adapter.TickEvent("WIN", 130000.0 + i * 5.0, 25.0, ts, bid=129995.0 + i * 5.0, ask=130000.0 + i * 5.0)
        book = feed_adapter.BookSnapshot(
            "WIN",
            bids=[(129995.0 + i * 5.0, 400.0), (129990.0 + i * 5.0, 300.0)],
            asks=[(130000.0 + i * 5.0, 60.0), (130005.0 + i * 5.0, 50.0)],
            timestamp=ts,
        )
        events.append({"event_id": f"ev-{i}", "tick": tick, "book": book, "local_now": ts_dt})

    # Injeta 1 evento duplicado pós-reconexão -> deve ser descartado por ReconnectManager
    events.append(dict(events[5]))

    # Injeta 1 evento com clock skew de 4 segundos -> bloqueado por ClockSyncGuard
    t_skew = t0 + timedelta(seconds=21)
    events.append({
        "event_id": "ev-skew",
        "tick": feed_adapter.TickEvent("WIN", 130105.0, 10.0, t_skew.isoformat(), bid=130100.0, ask=130105.0),
        "book": None,
        "local_now": t_skew + timedelta(seconds=4),
    })

    # Injeta 1 evento após silêncio de 10 segundos (> max_silence_ms=5000) com book vencido -> watchdog timeout + stale book
    t_gap = t0 + timedelta(seconds=31)
    events.append({
        "event_id": "ev-gap-stale",
        "tick": feed_adapter.TickEvent("WIN", 130110.0, 10.0, t_gap.isoformat(), bid=130105.0, ask=130110.0),
        "book": feed_adapter.BookSnapshot(
            "WIN",
            bids=[(130105.0, 200.0)],
            asks=[(130110.0, 50.0)],
            timestamp=(t_gap - timedelta(seconds=8)).isoformat(),
        ),
        "local_now": t_gap,
    })

    sim = simulation.PaperSimulator()
    res = replay_runner.run_deterministic_microstructure_replay(events, symbol="WIN", paper_sim=sim)

    assert res["decision"] == "AGUARDAR"
    assert res["entry_permitted"] is False
    assert res["orders_enabled"] is False
    assert res["fail_closed"] is True
    assert res["guardians"]["duplicates_dropped"] == 1
    assert res["guardians"]["clock_blocks"] == 1
    assert res["guardians"]["watchdog_timeouts"] == 1
    assert res["guardians"]["stale_book_blocks"] == 1
    assert res["candidate_signals_count"] >= 1
    assert all(c["entry_permitted"] is False and c["orders_enabled"] is False for c in res["candidate_signals"])
    assert res["paper_reconciliation"]["reconciled"] is True
    assert res["paper_reconciliation"]["orders_enabled"] is False


def test_global_reference_spread_signals_causal_and_detects_lag() -> None:
    t0 = datetime(2026, 11, 5, 9, 30, tzinfo=BRT)
    win_bars, spx_bars = [], []
    w_px, s_px = 130000.0, 6000.0

    for i in range(70):
        ts = (t0 + timedelta(minutes=5 * i)).isoformat()
        # Correlação positiva forte durante a janela causal (i < 45)
        r_spx = 0.0012 * math.sin(i * 0.7) + (0.0005 if i % 3 == 0 else -0.0004)
        r_win = 1.1 * r_spx + (0.0001 if i % 2 == 0 else -0.0001)
        # Na barra 45: S&P500 salta +0.8%, mas WIN fica parado -> atraso de convergência -> sinal de compra!
        if i == 45:
            r_spx = 0.0080
            r_win = 0.0000
        nw = w_px * (1.0 + r_win)
        ns = s_px * (1.0 + r_spx)
        win_bars.append({"timestamp": ts, "open": w_px, "high": max(w_px, nw) + 30.0, "low": min(w_px, nw) - 30.0, "close": nw, "volume": 1500.0})
        spx_bars.append({"timestamp": ts, "open": s_px, "high": max(s_px, ns) + 2.0, "low": min(s_px, ns) - 2.0, "close": ns, "volume": 2500.0})
        w_px, s_px = nw, ns

    # Zero look-ahead: alterar barras futuras (>= 50) não muda sinais anteriores
    win_mut = [dict(b) for b in win_bars]
    spx_mut = [dict(b) for b in spx_bars]
    for k in range(50, 70):
        win_mut[k]["close"] *= 0.85
        spx_mut[k]["close"] *= 1.15

    sa = informative_signals.generate_global_reference_spread_signals(win_bars, spx_bars, symbol="WIN", ref_name="SP500", corr_sign=1)
    sb = informative_signals.generate_global_reference_spread_signals(win_mut, spx_mut, symbol="WIN", ref_name="SP500", corr_sign=1)
    assert [s for s in sa if s["bar_index"] < 50] == [s for s in sb if s["bar_index"] < 50]
    assert any(s["bar_index"] == 45 and s["side"] == "compra" for s in sa)
