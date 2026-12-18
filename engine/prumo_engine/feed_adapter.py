"""Contrato unificado de feed de mercado (Ticks + Book) para Replay e ProfitDLL (Windows).

- DeterministicReplayAdapter: alimenta o mesmo motor em backtest/replay sem latência de rede.
- ProfitDLLAdapter: pronto para plugar `profitdll-wrapper` + DLL proprietária da Nelogica
  quando o usuário confirmar contrato e instalar a DLL no Windows. Falha fechado (fail-closed)
  se a DLL não estiver configurada. Nunca envia ordens reais.
- Registro de adaptador ativo thread-safe para sincronizar /api/v1/feed/status e o Desk.
"""
from __future__ import annotations

import os
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class TickEvent:
    symbol: str
    price: float
    volume: float
    timestamp: str
    bid: float | None = None
    ask: float | None = None
    spread_ticks: float | None = None
    source: str = "replay"


@dataclass(frozen=True)
class BookSnapshot:
    symbol: str
    timestamp: str
    bids: tuple[tuple[float, float], ...]  # (preço, quantidade)
    asks: tuple[tuple[float, float], ...]
    source: str = "replay"

    @property
    def best_bid(self) -> float | None:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> float | None:
        return self.asks[0][0] if self.asks else None

    @property
    def spread(self) -> float | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return round(self.best_ask - self.best_bid, 8)


class ProfitDLLCallbackRegistry:
    """Registro de callbacks isolado para eventos da ProfitDLL (ticks, book, estado/ordens observadas)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tick_handlers: list[Callable[[TickEvent], None]] = []
        self._book_handlers: list[Callable[[BookSnapshot], None]] = []
        self._status_handlers: list[Callable[[dict[str, Any]], None]] = []

    def on_tick(self, fn: Callable[[TickEvent], None]) -> None:
        with self._lock:
            self._tick_handlers.append(fn)

    def on_book(self, fn: Callable[[BookSnapshot], None]) -> None:
        with self._lock:
            self._book_handlers.append(fn)

    def on_status(self, fn: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            self._status_handlers.append(fn)

    def emit_tick(self, tick: TickEvent) -> int:
        with self._lock:
            handlers = list(self._tick_handlers)
        for h in handlers:
            h(tick)
        return len(handlers)

    def emit_book(self, book: BookSnapshot) -> int:
        with self._lock:
            handlers = list(self._book_handlers)
        for h in handlers:
            h(book)
        return len(handlers)

    def emit_status(self, payload: dict[str, Any]) -> int:
        with self._lock:
            handlers = list(self._status_handlers)
        for h in handlers:
            h(payload)
        return len(handlers)


class MarketFeedAdapter(ABC):
    @abstractmethod
    def connect(self) -> bool:
        ...

    @abstractmethod
    def disconnect(self) -> None:
        ...

    @abstractmethod
    def subscribe(self, symbol: str) -> None:
        ...

    @abstractmethod
    def poll_ticks(self, max_items: int = 256) -> list[TickEvent]:
        ...

    @abstractmethod
    def health(self) -> dict[str, Any]:
        ...


class DeterministicReplayAdapter(MarketFeedAdapter):
    """Adaptador em memória de altíssima velocidade para replay e validação determinística."""

    def __init__(self, ticks: list[TickEvent] | None = None, books: list[BookSnapshot] | None = None) -> None:
        self._lock = threading.Lock()
        self._connected = False
        self._subscriptions: set[str] = set()
        self._queue: deque[TickEvent] = deque(ticks or [])
        self._book_queue: deque[BookSnapshot] = deque(books or [])
        self._last_tick_at: str | None = None

    def push(self, tick: TickEvent) -> None:
        with self._lock:
            self._queue.append(tick)

    def push_book(self, book: BookSnapshot) -> None:
        with self._lock:
            self._book_queue.append(book)

    def connect(self) -> bool:
        with self._lock:
            self._connected = True
        return True

    def disconnect(self) -> None:
        with self._lock:
            self._connected = False

    def subscribe(self, symbol: str) -> None:
        sym = symbol.upper()
        if sym not in {"WIN", "WDO"}:
            raise ValueError("Símbolo deve ser WIN ou WDO")
        with self._lock:
            self._subscriptions.add(sym)

    def poll_ticks(self, max_items: int = 256) -> list[TickEvent]:
        limit = max(1, int(max_items))
        with self._lock:
            if not self._connected:
                return []
            out: list[TickEvent] = []
            while self._queue and len(out) < limit:
                item = self._queue.popleft()
                if not self._subscriptions or item.symbol in self._subscriptions:
                    self._last_tick_at = item.timestamp
                    out.append(item)
            return out

    def poll_books(self, max_items: int = 64) -> list[BookSnapshot]:
        limit = max(1, int(max_items))
        with self._lock:
            if not self._connected:
                return []
            out: list[BookSnapshot] = []
            while self._book_queue and len(out) < limit:
                item = self._book_queue.popleft()
                if not self._subscriptions or item.symbol in self._subscriptions:
                    out.append(item)
            return out

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "adapter": "deterministic_replay",
                "connected": self._connected,
                "subscriptions": sorted(self._subscriptions),
                "queued_ticks": len(self._queue),
                "queued_books": len(self._book_queue),
                "last_tick_at": self._last_tick_at,
                "real_market_data": False,
                "orders_enabled": False,
            }


class ProfitDLLAdapter(MarketFeedAdapter):
    """Stub seguro para integração futura com `profitdll-wrapper` (Windows + DLL Nelogica)."""

    def __init__(self, dll_path: str | None = None, callbacks: ProfitDLLCallbackRegistry | None = None) -> None:
        self._dll_path = dll_path or os.getenv("PRUMO_PROFIT_DLL_PATH", "")
        self._callbacks = callbacks or ProfitDLLCallbackRegistry()
        self._connected = False
        self._subscriptions: set[str] = set()

    @property
    def callbacks(self) -> ProfitDLLCallbackRegistry:
        return self._callbacks

    def _dll_available(self) -> bool:
        return bool(self._dll_path) and Path(self._dll_path).is_file()

    def connect(self) -> bool:
        if os.name != "nt":
            raise RuntimeError("ProfitDLL requer ambiente Windows")
        if not self._dll_available():
            raise RuntimeError("PRUMO_PROFIT_DLL_PATH não configurado ou DLL da Nelogica não encontrada")
        # Conexão real será delegada ao `profitdll-wrapper` quando instalado e contratado.
        raise RuntimeError("profitdll-wrapper não instalado no ambiente Python; mantendo modo observador fail-closed")

    def disconnect(self) -> None:
        self._connected = False

    def subscribe(self, symbol: str) -> None:
        sym = symbol.upper()
        if sym not in {"WIN", "WDO"}:
            raise ValueError("Símbolo deve ser WIN ou WDO")
        self._subscriptions.add(sym)

    def poll_ticks(self, max_items: int = 256) -> list[TickEvent]:
        return []

    def health(self) -> dict[str, Any]:
        return {
            "adapter": "profitdll_windows",
            "platform_supported": os.name == "nt",
            "dll_configured": self._dll_available(),
            "connected": self._connected,
            "subscriptions": sorted(self._subscriptions),
            "real_market_data": False,
            "orders_enabled": False,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "note": "Confirme contrato/custo da ProfitDLL com a Nelogica e configure PRUMO_PROFIT_DLL_PATH no Windows.",
        }


_FEED_LOCK = threading.Lock()
_ACTIVE_ADAPTER: MarketFeedAdapter | None = None
_ACTIVE_GUARDIANS: FeedGuardianSuite | None = None


def set_active_feed_adapter(adapter: MarketFeedAdapter | None) -> None:
    global _ACTIVE_ADAPTER
    with _FEED_LOCK:
        _ACTIVE_ADAPTER = adapter


def get_active_feed_adapter() -> MarketFeedAdapter | None:
    with _FEED_LOCK:
        return _ACTIVE_ADAPTER


def get_feed_guardians() -> FeedGuardianSuite:
    global _ACTIVE_GUARDIANS
    with _FEED_LOCK:
        if _ACTIVE_GUARDIANS is None:
            _ACTIVE_GUARDIANS = FeedGuardianSuite()
        return _ACTIVE_GUARDIANS


def set_feed_guardians(guardians: FeedGuardianSuite | None) -> None:
    global _ACTIVE_GUARDIANS
    with _FEED_LOCK:
        _ACTIVE_GUARDIANS = guardians


def feed_status(now_ms: int | None = None) -> dict[str, Any]:
    with _FEED_LOCK:
        active = _ACTIVE_ADAPTER
        guardians = _ACTIVE_GUARDIANS
    if guardians is None:
        guardians = get_feed_guardians()
    eff_now_ms = int(now_ms) if now_ms is not None else int(time.monotonic() * 1000)
    active_health = active.health() if active is not None else None
    active_name = active_health["adapter"] if active_health and "adapter" in active_health else "none"
    guardians_snap = guardians.snapshot(eff_now_ms)
    live_feed_healthy = bool(
        active_health is not None
        and active_health.get("connected") is True
        and active_health.get("real_market_data") is True
        and guardians_snap["all_guardians_healthy"] is True
    )
    return {
        "active_adapter": active_name,
        "active_health": active_health,
        "live_feed_healthy": live_feed_healthy,
        "watchdog": guardians_snap["watchdog"],
        "stale_detector": guardians_snap["stale_detector"],
        "reconnect_guard": guardians_snap["reconnect_guard"],
        "clock_sync_guard": guardians_snap["clock_sync_guard"],
        "guardians": guardians_snap,
        "profitdll": ProfitDLLAdapter().health(),
        "replay_supported": True,
        "decision": "AGUARDAR",
        "entry_permitted": False,
        "fail_closed": True,
        "orders_enabled": False,
    }


def serialize_tick(tick: TickEvent) -> dict[str, Any]:
    return asdict(tick)


# ---------------------------------------------------------------------------
# Guardiões de Feed Ao Vivo (Estágio 4 do MANIFESTO PRUMO QUANT)
# ---------------------------------------------------------------------------
class FeedWatchdog:
    """Detecta silêncio/interrupção de feed acima de `max_silence_ms` (fail-closed)."""

    def __init__(self, max_silence_ms: int = 5_000) -> None:
        if max_silence_ms <= 0:
            raise ValueError("max_silence_ms deve ser positivo")
        self._max_silence_ms = int(max_silence_ms)
        self._last_heartbeat_ms: int | None = None

    def record_heartbeat(self, now_ms: int) -> None:
        if not isinstance(now_ms, int) or isinstance(now_ms, bool) or now_ms < 0:
            raise ValueError("now_ms deve ser inteiro não negativo")
        self._last_heartbeat_ms = now_ms

    def check(self, now_ms: int) -> dict[str, Any]:
        if self._last_heartbeat_ms is None:
            return {"healthy": False, "silence_ms": None, "reason": "no_heartbeat_received", "orders_enabled": False}
        silence = now_ms - self._last_heartbeat_ms
        if silence < 0:
            return {"healthy": False, "silence_ms": silence, "reason": "clock_skew_negative", "orders_enabled": False}
        healthy = silence <= self._max_silence_ms
        return {
            "healthy": healthy,
            "silence_ms": silence,
            "max_silence_ms": self._max_silence_ms,
            "reason": "ok" if healthy else "feed_timeout_exceeded",
            "orders_enabled": False,
        }


class StaleDataDetector:
    """Bloqueia sinais com cotações antigas ou desvio de relógio (clock skew)."""

    def __init__(self, max_age_ms: int = 2_000, max_future_skew_ms: int = 500) -> None:
        if max_age_ms <= 0 or max_future_skew_ms < 0:
            raise ValueError("Parâmetros de stale detector inválidos")
        self._max_age_ms = int(max_age_ms)
        self._max_future_skew_ms = int(max_future_skew_ms)

    def evaluate(self, quote_timestamp: str, reference_now: datetime) -> dict[str, Any]:
        try:
            q_dt = datetime.fromisoformat(quote_timestamp.strip().replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return {"fresh": False, "age_ms": None, "reason": "invalid_timestamp", "orders_enabled": False}
        if q_dt.tzinfo is None or reference_now.tzinfo is None:
            return {"fresh": False, "age_ms": None, "reason": "missing_timezone", "orders_enabled": False}
        delta_ms = int(round((reference_now.astimezone(timezone.utc) - q_dt.astimezone(timezone.utc)).total_seconds() * 1000.0))
        if delta_ms < -self._max_future_skew_ms:
            return {"fresh": False, "age_ms": delta_ms, "reason": "clock_skew_future", "orders_enabled": False}
        if delta_ms > self._max_age_ms:
            return {"fresh": False, "age_ms": delta_ms, "reason": "stale_quote", "orders_enabled": False}
        return {"fresh": True, "age_ms": max(0, delta_ms), "reason": "ok", "orders_enabled": False}


class ReconnectManager:
    """Gerencia reconexões com backoff exponencial e deduplicação estrita de eventos (sem eventos duplicados)."""

    def __init__(self, base_backoff_s: float = 1.0, max_backoff_s: float = 30.0, dedup_window: int = 10_000) -> None:
        self._base = float(base_backoff_s)
        self._max = float(max_backoff_s)
        self._attempts = 0
        self._seen_order: deque[str] = deque()
        self._seen_set: set[str] = set()
        self._dedup_window = max(100, int(dedup_window))

    def next_backoff_seconds(self) -> float:
        wait = min(self._max, self._base * (2 ** self._attempts))
        self._attempts += 1
        return round(wait, 3)

    def mark_connected(self) -> None:
        self._attempts = 0

    def accept_event(self, event_key: str) -> bool:
        """Retorna True se evento é inédito; False se duplicado após reconexão."""
        if not event_key or event_key in self._seen_set:
            return False
        self._seen_set.add(event_key)
        self._seen_order.append(event_key)
        while len(self._seen_order) > self._dedup_window:
            oldest = self._seen_order.popleft()
            self._seen_set.discard(oldest)
        return True

    def status(self) -> dict[str, Any]:
        return {
            "reconnect_attempts": self._attempts,
            "dedup_cache_size": len(self._seen_set),
            "orders_enabled": False,
        }


class ClockSyncGuard:
    """Guardião de sincronização de relógio/timestamps do Estágio 4 (Manifesto).

    Bloqueia eventos (fail-closed -> AGUARDAR) diante de:
    - timestamp inválido ou sem fuso horário explícito;
    - deriva absoluta entre relógio local e timestamp do feed acima de `max_skew_ms`;
    - regressão temporal (timestamp anterior ao último observado para o mesmo contrato).
    """

    def __init__(self, max_skew_ms: int = 1_000) -> None:
        if max_skew_ms <= 0:
            raise ValueError("max_skew_ms deve ser positivo")
        self._max_skew_ms = int(max_skew_ms)
        self._last_ts_utc: dict[str, datetime] = {}

    def verify(self, symbol: str, feed_timestamp: str, local_now: datetime) -> dict[str, Any]:
        sym = symbol.upper()
        try:
            f_dt = datetime.fromisoformat(feed_timestamp.strip().replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return {
                "synced": False,
                "decision": "AGUARDAR",
                "reason": "invalid_feed_timestamp",
                "skew_ms": None,
                "entry_permitted": False,
                "orders_enabled": False,
            }
        if f_dt.tzinfo is None or local_now.tzinfo is None:
            return {
                "synced": False,
                "decision": "AGUARDAR",
                "reason": "missing_timezone",
                "skew_ms": None,
                "entry_permitted": False,
                "orders_enabled": False,
            }
        f_utc = f_dt.astimezone(timezone.utc)
        l_utc = local_now.astimezone(timezone.utc)
        skew_ms = int(round((l_utc - f_utc).total_seconds() * 1000.0))

        prev = self._last_ts_utc.get(sym)
        if prev is not None and f_utc < prev:
            return {
                "synced": False,
                "decision": "AGUARDAR",
                "reason": "timestamp_regression",
                "skew_ms": skew_ms,
                "entry_permitted": False,
                "orders_enabled": False,
            }

        if abs(skew_ms) > self._max_skew_ms:
            return {
                "synced": False,
                "decision": "AGUARDAR",
                "reason": "clock_skew_exceeded",
                "skew_ms": skew_ms,
                "max_skew_ms": self._max_skew_ms,
                "entry_permitted": False,
                "orders_enabled": False,
            }

        self._last_ts_utc[sym] = f_utc
        return {
            "synced": True,
            "decision": "AGUARDAR",
            "reason": "ok",
            "skew_ms": skew_ms,
            "max_skew_ms": self._max_skew_ms,
            "entry_permitted": False,
            "orders_enabled": False,
        }


class FeedGuardianSuite:
    """Coordena de forma thread-safe os 4 guardiões somente-leitura de feed (Estágio 4 do Manifesto).

    Agrega `FeedWatchdog`, `StaleDataDetector`, `ReconnectManager` e `ClockSyncGuard`.
    Nunca envia ordens reais (`orders_enabled = False`, `entry_permitted = False`, `decision = AGUARDAR`).
    """

    def __init__(
        self,
        *,
        max_silence_ms: int = 5_000,
        max_quote_age_ms: int = 2_000,
        max_future_skew_ms: int = 500,
        max_clock_skew_ms: int = 1_000,
        base_backoff_s: float = 1.0,
        max_backoff_s: float = 30.0,
        dedup_window: int = 10_000,
    ) -> None:
        self._lock = threading.Lock()
        self.watchdog = FeedWatchdog(max_silence_ms=max_silence_ms)
        self.stale_detector = StaleDataDetector(max_age_ms=max_quote_age_ms, max_future_skew_ms=max_future_skew_ms)
        self.reconnect_guard = ReconnectManager(
            base_backoff_s=base_backoff_s,
            max_backoff_s=max_backoff_s,
            dedup_window=dedup_window,
        )
        self.clock_sync_guard = ClockSyncGuard(max_skew_ms=max_clock_skew_ms)
        self._last_stale_check: dict[str, Any] = {
            "fresh": False,
            "age_ms": None,
            "reason": "no_quote_received",
            "orders_enabled": False,
        }
        self._last_clock_check: dict[str, Any] = {
            "synced": False,
            "decision": "AGUARDAR",
            "reason": "no_quote_received",
            "skew_ms": None,
            "entry_permitted": False,
            "orders_enabled": False,
        }
        self._duplicate_events_dropped = 0
        self._events_observed = 0

    def record_tick_observation(
        self,
        *,
        symbol: str,
        quote_timestamp: str,
        now_ms: int,
        reference_now: datetime | None = None,
        event_key: str | None = None,
    ) -> dict[str, Any]:
        """Registra heartbeat e avalia frescor, sincronização de relógio e deduplicação em modo fail-closed."""
        ref_dt = reference_now if reference_now is not None else datetime.now(timezone.utc)
        sym = str(symbol or "WIN").upper()
        with self._lock:
            duplicate = False
            if event_key:
                accepted = self.reconnect_guard.accept_event(event_key)
                if not accepted:
                    duplicate = True
                    self._duplicate_events_dropped += 1
            self._events_observed += 1
            self.watchdog.record_heartbeat(int(now_ms))
            stale_res = self.stale_detector.evaluate(str(quote_timestamp or ""), ref_dt)
            clock_res = self.clock_sync_guard.verify(sym, str(quote_timestamp or ""), ref_dt)
            self._last_stale_check = dict(stale_res)
            self._last_clock_check = dict(clock_res)
            wd_res = self.watchdog.check(int(now_ms))
            rec_res = self.reconnect_guard.status()
            all_ok = bool(wd_res["healthy"] and stale_res["fresh"] and clock_res["synced"] and not duplicate)
            return {
                "healthy": all_ok,
                "duplicate_event": duplicate,
                "watchdog": wd_res,
                "stale_detector": stale_res,
                "clock_sync_guard": clock_res,
                "reconnect_guard": rec_res,
                "decision": "AGUARDAR",
                "entry_permitted": False,
                "fail_closed": True,
                "orders_enabled": False,
            }

    def snapshot(self, now_ms: int) -> dict[str, Any]:
        with self._lock:
            wd = self.watchdog.check(int(now_ms))
            stale = dict(self._last_stale_check)
            clock = dict(self._last_clock_check)
            rec = self.reconnect_guard.status()
            all_ok = bool(wd.get("healthy") and stale.get("fresh") and clock.get("synced"))
            return {
                "all_guardians_healthy": all_ok,
                "events_observed": self._events_observed,
                "duplicate_events_dropped": self._duplicate_events_dropped,
                "watchdog": wd,
                "stale_detector": stale,
                "reconnect_guard": rec,
                "clock_sync_guard": clock,
                "decision": "AGUARDAR",
                "entry_permitted": False,
                "fail_closed": True,
                "orders_enabled": False,
            }
