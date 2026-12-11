"""Testes unitários, negativos, fail-closed e de ruído nulo (seed=42) para o motor de microestrutura L2/fluxo."""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from prumo_engine import feed_adapter, microstructure

UTC = timezone.utc


def _book(
    ts: str,
    symbol: str = "WIN",
    bids=((130000.0, 100.0), (129995.0, 120.0), (129990.0, 80.0)),
    asks=((130005.0, 30.0), (130010.0, 20.0), (130015.0, 25.0)),
) -> feed_adapter.BookSnapshot:
    return feed_adapter.BookSnapshot(symbol=symbol, timestamp=ts, bids=bids, asks=asks, source="replay")


def test_book_imbalance_and_lee_ready_aggression_and_absorption() -> None:
    now = datetime(2026, 12, 11, 13, 0, 10, tzinfo=UTC)
    bk = _book("2026-12-11T13:00:09+00:00")
    bm = microstructure.compute_book_imbalance(bk, levels=3)
    assert bm["valid"] is True
    assert bm["spread_ticks"] == 1.0
    assert bm["obi_depth"] > 0.55
    assert bm["orders_enabled"] is False

    # Absorção passiva compradora: muita agressão vendedora (hits no bid), mas preço fica estável
    eng = microstructure.RollingMicrostructureEngine(window_ticks=50)
    for i in range(20):
        ts = (now - timedelta(seconds=20 - i)).isoformat()
        eng.on_tick(feed_adapter.TickEvent("WIN", 130000.0, 15.0, ts, bid=130000.0, ask=130005.0))
    snap = eng.flow_snapshot("WIN")
    assert snap["ofi"] == -1.0
    assert snap["absorption_detected"] is True
    assert snap["absorption_side"] == "compra"

    ev = eng.evaluate_signal("WIN", bk, reference_now=now)
    assert ev["signal"] == "COMPRA_CANDIDATO"
    assert ev["entry_permitted"] is False
    assert ev["orders_enabled"] is False


def test_microstructure_fail_closed_on_stale_crossed_wide_spread_or_missing_book() -> None:
    now = datetime(2026, 12, 11, 13, 0, 30, tzinfo=UTC)
    eng = microstructure.RollingMicrostructureEngine(window_ticks=50)
    for i in range(20):
        eng.on_tick(feed_adapter.TickEvent("WIN", 130005.0, 10.0, now.isoformat(), bid=130000.0, ask=130005.0))

    # 1. Book ausente -> AGUARDAR
    r_none = eng.evaluate_signal("WIN", None, reference_now=now)
    assert r_none["signal"] == "AGUARDAR" and r_none["orders_enabled"] is False

    # 2. Book vencido (10s antigo > 2s) -> AGUARDAR
    stale_bk = _book("2026-12-11T13:00:20+00:00")
    r_stale = eng.evaluate_signal("WIN", stale_bk, reference_now=now)
    assert r_stale["signal"] == "AGUARDAR" and any("desatualizado" in b for b in r_stale["blockers"])

    # 3. Book cruzado (bid >= ask) -> AGUARDAR
    crossed_bk = _book(now.isoformat(), bids=((130010.0, 50.0),), asks=((130005.0, 50.0),))
    r_cross = eng.evaluate_signal("WIN", crossed_bk, reference_now=now)
    assert r_cross["signal"] == "AGUARDAR" and any("inválido" in b for b in r_cross["blockers"])

    # 4. Spread aberto (5 ticks > max 2 ticks) -> AGUARDAR
    wide_bk = _book(now.isoformat(), bids=((130000.0, 100.0),), asks=((130025.0, 20.0),))
    r_wide = eng.evaluate_signal("WIN", wide_bk, reference_now=now, max_spread_ticks=2.0)
    assert r_wide["signal"] == "AGUARDAR" and any("Spread acima" in b for b in r_wide["blockers"])


def test_microstructure_balanced_null_noise_stays_aguardar() -> None:
    rng = random.Random(42)
    now = datetime(2026, 12, 11, 13, 5, 0, tzinfo=UTC)
    eng = microstructure.RollingMicrostructureEngine(window_ticks=60)
    balanced_bk = _book(
        now.isoformat(),
        bids=((130000.0, 50.0), (129995.0, 50.0)),
        asks=((130005.0, 50.0), (130010.0, 50.0)),
    )
    aguardar_count = 0
    for i in range(60):
        px = 130005.0 if (i % 2 == 0) else 130000.0
        eng.on_tick(feed_adapter.TickEvent("WIN", px, 10.0 + rng.uniform(0, 1), now.isoformat(), bid=130000.0, ask=130005.0))
        res = eng.evaluate_signal("WIN", balanced_bk, reference_now=now)
        if res["signal"] == "AGUARDAR":
            aguardar_count += 1
        assert res["entry_permitted"] is False and res["orders_enabled"] is False
    assert aguardar_count == 60
