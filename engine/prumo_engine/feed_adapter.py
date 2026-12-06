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


def set_active_feed_adapter(adapter: MarketFeedAdapter | None) -> None:
    global _ACTIVE_ADAPTER
    with _FEED_LOCK:
        _ACTIVE_ADAPTER = adapter


def get_active_feed_adapter() -> MarketFeedAdapter | None:
    with _FEED_LOCK:
        return _ACTIVE_ADAPTER


def feed_status() -> dict[str, Any]:
    with _FEED_LOCK:
        active = _ACTIVE_ADAPTER
    active_health = active.health() if active is not None else None
    active_name = active_health["adapter"] if active_health and "adapter" in active_health else "none"
    return {
        "active_adapter": active_name,
        "active_health": active_health,
        "profitdll": ProfitDLLAdapter().health(),
        "replay_supported": True,
        "orders_enabled": False,
    }


def serialize_tick(tick: TickEvent) -> dict[str, Any]:
    return asdict(tick)
