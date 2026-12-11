"""Harness de Replay Determinístico Fiel ao Fluxo (Estágio 4 do MANIFESTO PRUMO QUANT).

Conecta em um único pipeline auditável e com memória constante (8 GB RAM):
- `DeterministicReplayAdapter` / eventos `TickEvent` e `BookSnapshot`;
- Todos os guardiões obrigatórios do Estágio 4 (`FeedWatchdog`, `StaleDataDetector`,
  `ClockSyncGuard`, `ReconnectManager` sem duplicação de eventos);
- `RollingMicrostructureEngine` (OBI, OFI, CVD e absorção passiva);
- `PaperSimulator` opcional com reconciliação de posições simuladas ao final do replay.

Nunca autoriza ordens reais (`orders_enabled = False`, `entry_permitted = False`, `decision = "AGUARDAR"`).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .feed_adapter import (
    BookSnapshot,
    ClockSyncGuard,
    FeedWatchdog,
    ReconnectManager,
    StaleDataDetector,
    TickEvent,
)
from .microstructure import RollingMicrostructureEngine
from .simulation import PaperSimulator


def _parse_iso_utc(ts: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)


def run_deterministic_microstructure_replay(
    events: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    window_ticks: int = 100,
    max_silence_ms: int = 5_000,
    max_quote_age_ms: int = 2_000,
    max_clock_skew_ms: int = 1_000,
    max_spread_ticks: float = 2.0,
    min_ticks: int = 15,
    paper_sim: PaperSimulator | None = None,
) -> dict[str, Any]:
    """Executa replay determinístico de fluxo tick + book L2 aplicando todos os guardiões do Estágio 4.

    Cada item de `events` deve conter:
    - `event_id`: identificador único para deduplicação pós-reconexão
    - `tick`: instância `TickEvent`
    - `book`: instância `BookSnapshot | None`
    - `local_now`: `datetime` com fuso horário simulando o relógio local no recebimento (opcional; padrão = timestamp do tick)
    """
    sym = symbol.upper()
    engine = RollingMicrostructureEngine(window_ticks=window_ticks)
    watchdog = FeedWatchdog(max_silence_ms=max_silence_ms)
    stale_det = StaleDataDetector(max_age_ms=max_quote_age_ms)
    clock_guard = ClockSyncGuard(max_skew_ms=max_clock_skew_ms)
    reconnect_mgr = ReconnectManager(dedup_window=max(1000, window_ticks * 10))

    processed = 0
    duplicates_dropped = 0
    clock_blocks = 0
    watchdog_timeouts = 0
    stale_book_blocks = 0
    candidate_signals: list[dict[str, Any]] = []
    first_epoch_ms: int | None = None

    for idx, item in enumerate(events):
        ev_id = str(item.get("event_id") or f"ev-{idx}")
        if not reconnect_mgr.accept_event(ev_id):
            duplicates_dropped += 1
            continue

        tick: TickEvent = item["tick"]
        if tick.symbol.upper() != sym:
            continue

        book: BookSnapshot | None = item.get("book")
        tick_utc = _parse_iso_utc(tick.timestamp)
        local_now: datetime | None = item.get("local_now") or tick_utc
        if tick_utc is None or local_now is None:
            clock_blocks += 1
            continue

        clk = clock_guard.verify(sym, tick.timestamp, local_now)
        if not clk["synced"]:
            clock_blocks += 1
            continue

        epoch_ms = int(round(local_now.astimezone(timezone.utc).timestamp() * 1000.0))
        if first_epoch_ms is None:
            first_epoch_ms = epoch_ms
        rel_ms = max(0, epoch_ms - first_epoch_ms)

        if processed > 0:
            wd = watchdog.check(rel_ms)
            if not wd["healthy"]:
                watchdog_timeouts += 1
        watchdog.record_heartbeat(rel_ms)

        engine.on_tick(tick)
        if paper_sim is not None:
            try:
                paper_sim.update_tick({"symbol": sym, "price": tick.price, "timestamp": tick.timestamp})
            except ValueError:
                pass

        processed += 1

        if book is not None:
            eval_res = engine.evaluate_signal(
                sym,
                book,
                reference_now=local_now,
                stale_detector=stale_det,
                max_spread_ticks=max_spread_ticks,
                min_ticks=min_ticks,
            )
            if any("desatualizado" in b for b in eval_res["blockers"]):
                stale_book_blocks += 1
            if eval_res["signal"] != "AGUARDAR":
                candidate_signals.append({
                    "event_id": ev_id,
                    "timestamp": tick.timestamp,
                    "signal": eval_res["signal"],
                    "rationale": eval_res["rationale"],
                    "obi_depth": eval_res["book"]["obi_depth"] if eval_res["book"] else None,
                    "ofi": eval_res["flow"]["ofi"],
                    "entry_permitted": False,
                    "orders_enabled": False,
                })

    reconciliation = paper_sim.reconcile_positions(paper_sim.net_positions()) if paper_sim is not None else None
    return {
        "symbol": sym,
        "decision": "AGUARDAR",
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
        "events_received": len(events),
        "events_processed": processed,
        "guardians": {
            "duplicates_dropped": duplicates_dropped,
            "clock_blocks": clock_blocks,
            "watchdog_timeouts": watchdog_timeouts,
            "stale_book_blocks": stale_book_blocks,
            "reconnect_status": reconnect_mgr.status(),
        },
        "final_flow": engine.flow_snapshot(sym),
        "candidate_signals_count": len(candidate_signals),
        "candidate_signals": candidate_signals,
        "paper_reconciliation": reconciliation,
    }
