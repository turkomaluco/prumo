"""Camada Abstrata de Ingestão L2/Ticks (Offline Replay, ProfitDLL e MT5 Somente Leitura).

Cumpre integralmente o Manifesto Prumo Quant v3.1 (Seções 3, 5, 6, 10, 11 e 12):
- Contrato abstrato `L2TickIngestionProvider` 100% SOMENTE LEITURA (zero métodos de envio,
  modificação ou cancelamento de ordens).
- Adaptadores prontos e desacoplados:
  1. `OfflineReplayL2Provider` — replay determinístico offline (memória ou JSONL em O(1) RAM).
  2. `ProfitDLLL2Provider` — adaptador fail-closed sobre `ProfitDLLReadOnlyBridge`.
  3. `MT5ReadOnlyL2Provider` — adaptador fail-closed pronto para `MetaTrader5` (`copy_ticks_range`
     e `market_book_get`), sem importar nem declarar qualquer símbolo de roteamento de ordens.
- Orquestrador `run_l2_ingestion_pipeline()` integrando orçamento de hardware (`<= 2.5 GB`),
  isolamento de carga, gravação L2/Parquet, guardiões do Estágio 4, microestrutura OBI/OFI e
  portão determinístico `evaluate_gate()` (`orders_enabled = False`, `entry_permitted = False`).
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .broker_costs import resolve_broker_costs
from .feed_adapter import BookSnapshot, TickEvent
from .hardware_budget import WORKLOAD_GUARD, WorkloadIsolationGuard, enforce_memory_budget
from .l2_store import L2SessionRecorder, compact_l2_sessions_to_parquet
from .profitdll_readonly import ProfitDLLReadOnlyBridge
from .replay_runner import run_deterministic_microstructure_replay
from .safety import evaluate_gate
from .tz import SAO_PAULO

ALLOWED_MT5_READONLY_ATTRS = frozenset({
    "initialize",
    "shutdown",
    "symbol_select",
    "market_book_add",
    "market_book_release",
    "market_book_get",
    "copy_ticks_range",
    "copy_ticks_from",
    "COPY_TICKS_ALL",
})


class L2TickIngestionProvider(ABC):
    """Interface abstrata somente leitura para ingestão de ticks e book L2."""

    provider_name: str = "abstract"

    @abstractmethod
    def connect(self) -> dict[str, Any]:
        ...

    @abstractmethod
    def disconnect(self) -> dict[str, Any]:
        ...

    @abstractmethod
    def subscribe(self, symbol: str) -> dict[str, Any]:
        ...

    @abstractmethod
    def iter_events(self, symbol: str, *, max_events: int | None = None) -> Iterator[dict[str, Any]]:
        ...

    @abstractmethod
    def health(self) -> dict[str, Any]:
        ...


class OfflineReplayL2Provider(L2TickIngestionProvider):
    """Provedor determinístico offline (lista em memória ou arquivo JSONL em streaming O(1) RAM)."""

    provider_name = "offline_replay_l2"

    def __init__(
        self,
        *,
        events: list[dict[str, Any]] | None = None,
        jsonl_path: Path | str | None = None,
    ) -> None:
        self._events = list(events or [])
        self._jsonl_path = Path(jsonl_path) if jsonl_path is not None else None
        self._connected = False
        self._subscribed: set[str] = set()

    def connect(self) -> dict[str, Any]:
        if self._jsonl_path is not None and not self._jsonl_path.is_file():
            self._connected = False
            raise FileNotFoundError(f"Arquivo JSONL de replay não encontrado: {self._jsonl_path}")
        self._connected = True
        return self.health()

    def disconnect(self) -> dict[str, Any]:
        self._connected = False
        self._subscribed.clear()
        return self.health()

    def subscribe(self, symbol: str) -> dict[str, Any]:
        sym = symbol.upper()
        if sym not in {"WIN", "WDO"}:
            raise ValueError(f"Contrato B3 não suportado: {symbol}")
        self._subscribed.add(sym)
        return {"provider": self.provider_name, "symbol": sym, "subscribed": True, "orders_enabled": False}

    def _iter_jsonl(self, sym: str) -> Iterator[dict[str, Any]]:
        assert self._jsonl_path is not None
        last_book: BookSnapshot | None = None
        seq = 0
        with self._jsonl_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                raw_line = line.strip()
                if not raw_line:
                    continue
                rec = json.loads(raw_line)
                rec_sym = str(rec.get("symbol", "")).upper()
                if rec_sym != sym:
                    continue
                kind = str(rec.get("kind", "")).lower()
                if kind == "book":
                    bids = tuple((float(p), float(q)) for p, q in (rec.get("bids") or []))
                    asks = tuple((float(p), float(q)) for p, q in (rec.get("asks") or []))
                    last_book = BookSnapshot(
                        symbol=sym,
                        timestamp=str(rec["timestamp"]),
                        bids=bids,
                        asks=asks,
                        source=str(rec.get("source") or self.provider_name),
                    )
                elif kind == "tick":
                    seq += 1
                    tick = TickEvent(
                        symbol=sym,
                        price=float(rec["price"]),
                        volume=float(rec.get("volume", 1.0)),
                        timestamp=str(rec["timestamp"]),
                        bid=float(rec["bid"]) if rec.get("bid") is not None else (last_book.best_bid if last_book else None),
                        ask=float(rec["ask"]) if rec.get("ask") is not None else (last_book.best_ask if last_book else None),
                        source=str(rec.get("source") or self.provider_name),
                    )
                    yield {
                        "event_id": str(rec.get("event_id") or f"{sym}|jsonl|{seq}|{tick.timestamp}"),
                        "tick": tick,
                        "book": last_book,
                    }

    def iter_events(self, symbol: str, *, max_events: int | None = None) -> Iterator[dict[str, Any]]:
        if not self._connected:
            return
        sym = symbol.upper()
        emitted = 0
        source_iter = self._iter_jsonl(sym) if self._jsonl_path is not None else iter(self._events)
        for idx, item in enumerate(source_iter):
            tick = item.get("tick")
            if not isinstance(tick, TickEvent) or tick.symbol.upper() != sym:
                continue
            emitted += 1
            yield {
                "event_id": str(item.get("event_id") or f"{sym}|mem|{idx}|{tick.timestamp}"),
                "tick": tick,
                "book": item.get("book"),
                **({"local_now": item["local_now"]} if "local_now" in item else {}),
            }
            if max_events is not None and emitted >= max_events:
                break

    def health(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "connected": self._connected,
            "subscribed": sorted(self._subscribed),
            "read_only": True,
            "fail_closed": True,
            "orders_enabled": False,
            "entry_permitted": False,
            "decision": "AGUARDAR",
        }


class ProfitDLLL2Provider(L2TickIngestionProvider):
    """Provedor somente leitura sobre `ProfitDLLReadOnlyBridge` (fail-closed quando DLL ausente)."""

    provider_name = "profitdll_readonly_l2"

    def __init__(
        self,
        *,
        dll_path: Path | str | None = None,
        symbol: str = "WIN",
        activation_key: str = "",
        user: str = "",
        password: str = "",
        raw_l2_root: Path | None = None,
        bridge: ProfitDLLReadOnlyBridge | None = None,
    ) -> None:
        self._symbol = symbol.upper()
        self._activation_key = activation_key
        self._user = user
        self._password = password
        self.bridge = bridge or ProfitDLLReadOnlyBridge(
            dll_path=dll_path,
            symbol=self._symbol,
            raw_l2_root=raw_l2_root,
        )
        self._buffer: deque[dict[str, Any]] = deque(maxlen=10_000)
        self._last_book: BookSnapshot | None = None
        self._seq = 0
        self.bridge.registry.on_book(self._on_book)
        self.bridge.registry.on_tick(self._on_tick)

    def _on_book(self, book: BookSnapshot) -> None:
        self._last_book = book

    def _on_tick(self, tick: TickEvent) -> None:
        self._seq += 1
        self._buffer.append({
            "event_id": f"{tick.symbol}|profitdll|{self._seq}|{tick.timestamp}",
            "tick": tick,
            "book": self._last_book,
        })

    def connect(self) -> dict[str, Any]:
        return self.bridge.connect_market_data_only(
            activation_key=self._activation_key,
            user=self._user,
            password=self._password,
        )

    def disconnect(self) -> dict[str, Any]:
        return self.bridge.disconnect()

    def subscribe(self, symbol: str) -> dict[str, Any]:
        return self.bridge.subscribe_market_data(symbol)

    def iter_events(self, symbol: str, *, max_events: int | None = None) -> Iterator[dict[str, Any]]:
        sym = symbol.upper()
        emitted = 0
        while self._buffer:
            ev = self._buffer.popleft()
            if ev["tick"].symbol.upper() != sym:
                continue
            emitted += 1
            yield ev
            if max_events is not None and emitted >= max_events:
                break

    def health(self) -> dict[str, Any]:
        st = self.bridge.status()
        return {
            **st,
            "provider": self.provider_name,
            "buffered_events": len(self._buffer),
            "read_only": True,
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
        }


class MT5ReadOnlyL2Provider(L2TickIngestionProvider):
    """Provedor somente leitura pronto para `MetaTrader5` (ticks + DOM L2), zero envio de ordens."""

    provider_name = "mt5_readonly_l2"

    def __init__(
        self,
        *,
        terminal_path: str | None = None,
        mt5_module: Any | None = None,
    ) -> None:
        self._terminal_path = terminal_path
        self._mt5 = mt5_module
        self._connected = False
        self._subscribed: dict[str, str] = {}
        self._last_error: str | None = None

    def _resolve_module(self) -> Any:
        if self._mt5 is not None:
            return self._mt5
        try:
            import MetaTrader5 as mt5_pkg  # type: ignore[import-not-found]
            self._mt5 = mt5_pkg
            return mt5_pkg
        except ImportError as exc:
            self._last_error = "Pacote MetaTrader5 não instalado no ambiente Python"
            raise RuntimeError(self._last_error) from exc

    def connect(self) -> dict[str, Any]:
        try:
            mt5 = self._resolve_module()
            init_fn = getattr(mt5, "initialize", None)
            if not callable(init_fn):
                raise RuntimeError("Módulo MetaTrader5 inválido: initialize ausente")
            ok = bool(init_fn(self._terminal_path) if self._terminal_path else init_fn())
            self._connected = ok
            if not ok:
                self._last_error = "MT5 initialize() retornou False (terminal indisponível)"
                raise RuntimeError(self._last_error)
            self._last_error = None
            return self.health()
        except Exception as exc:
            self._connected = False
            self._last_error = str(exc)
            raise RuntimeError(f"MT5ReadOnlyL2Provider fail-closed: {exc}") from exc

    def disconnect(self) -> dict[str, Any]:
        if self._mt5 is not None:
            rel_fn = getattr(self._mt5, "market_book_release", None)
            if callable(rel_fn):
                for broker_sym in list(self._subscribed.values()):
                    try:
                        rel_fn(broker_sym)
                    except Exception:
                        pass
            shut_fn = getattr(self._mt5, "shutdown", None)
            if callable(shut_fn):
                try:
                    shut_fn()
                except Exception:
                    pass
        self._connected = False
        self._subscribed.clear()
        return self.health()

    def subscribe(self, symbol: str, *, broker_ticker: str | None = None) -> dict[str, Any]:
        sym = symbol.upper()
        if sym not in {"WIN", "WDO"}:
            raise ValueError(f"Contrato B3 não suportado: {symbol}")
        if not self._connected:
            raise RuntimeError("MT5ReadOnlyL2Provider desconectado — fail-closed")
        mt5 = self._resolve_module()
        ticker = (broker_ticker or f"{sym}$N").upper()
        sel_fn = getattr(mt5, "symbol_select", None)
        if callable(sel_fn) and not sel_fn(ticker, True):
            raise RuntimeError(f"MT5 symbol_select falhou para {ticker}")
        book_add = getattr(mt5, "market_book_add", None)
        if callable(book_add):
            book_add(ticker)
        self._subscribed[sym] = ticker
        return {
            "provider": self.provider_name,
            "symbol": sym,
            "broker_ticker": ticker,
            "subscribed": True,
            "read_only": True,
            "orders_enabled": False,
        }

    def fetch_book_snapshot(self, symbol: str) -> BookSnapshot | None:
        sym = symbol.upper()
        if not self._connected or sym not in self._subscribed:
            return None
        mt5 = self._resolve_module()
        book_get = getattr(mt5, "market_book_get", None)
        if not callable(book_get):
            return None
        entries = book_get(self._subscribed[sym]) or ()
        bids: list[tuple[float, float]] = []
        asks: list[tuple[float, float]] = []
        for entry in entries:
            etype = int(getattr(entry, "type", entry.get("type", 0)) if isinstance(entry, dict) else getattr(entry, "type", 0))
            px = float(entry["price"] if isinstance(entry, dict) else getattr(entry, "price"))
            vol = float(entry.get("volume_real", entry.get("volume", 0.0)) if isinstance(entry, dict) else getattr(entry, "volume_real", getattr(entry, "volume", 0.0)))
            if px <= 0.0 or vol <= 0.0:
                continue
            # MT5 BOOK_TYPE_SELL = 1 (ask), BOOK_TYPE_BUY = 2 (bid)
            if etype == 2:
                bids.append((px, vol))
            elif etype == 1:
                asks.append((px, vol))
        bids.sort(key=lambda x: x[0], reverse=True)
        asks.sort(key=lambda x: x[0])
        if not bids and not asks:
            return None
        return BookSnapshot(
            symbol=sym,
            timestamp=datetime.now(SAO_PAULO).isoformat(),
            bids=tuple(bids[:10]),
            asks=tuple(asks[:10]),
            source=self.provider_name,
        )

    def iter_events(
        self,
        symbol: str,
        *,
        max_events: int | None = None,
        utc_from: datetime | None = None,
        utc_to: datetime | None = None,
    ) -> Iterator[dict[str, Any]]:
        sym = symbol.upper()
        if not self._connected or sym not in self._subscribed:
            return
        mt5 = self._resolve_module()
        copy_fn = getattr(mt5, "copy_ticks_range", None)
        if not callable(copy_fn):
            return
        t_to = utc_to or datetime.now(timezone.utc)
        t_from = utc_from or t_to
        flags = getattr(mt5, "COPY_TICKS_ALL", 0)
        raw_ticks = copy_fn(self._subscribed[sym], t_from, t_to, flags) or ()
        book = self.fetch_book_snapshot(sym)

        emitted = 0
        for idx, rec in enumerate(raw_ticks):
            get = (lambda k, d=None: rec.get(k, d)) if isinstance(rec, dict) else (lambda k, d=None: getattr(rec, k, d))
            t_msc = get("time_msc")
            t_sec = get("time")
            if t_msc is not None:
                dt_brt = datetime.fromtimestamp(float(t_msc) / 1000.0, tz=timezone.utc).astimezone(SAO_PAULO)
            elif t_sec is not None:
                dt_brt = datetime.fromtimestamp(float(t_sec), tz=timezone.utc).astimezone(SAO_PAULO)
            else:
                continue
            last_px = float(get("last", 0.0) or 0.0)
            bid_px = float(get("bid", 0.0) or 0.0)
            ask_px = float(get("ask", 0.0) or 0.0)
            px = last_px if last_px > 0.0 else (0.5 * (bid_px + ask_px) if bid_px > 0 and ask_px > 0 else 0.0)
            if px <= 0.0:
                continue
            vol = float(get("volume_real", get("volume", 1.0)) or 1.0)
            tick = TickEvent(
                symbol=sym,
                price=px,
                volume=vol,
                timestamp=dt_brt.isoformat(),
                bid=bid_px if bid_px > 0.0 else None,
                ask=ask_px if ask_px > 0.0 else None,
                source=self.provider_name,
            )
            emitted += 1
            yield {
                "event_id": f"{sym}|mt5|{idx}|{t_msc or t_sec}",
                "tick": tick,
                "book": book,
            }
            if max_events is not None and emitted >= max_events:
                break

    def health(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "connected": self._connected,
            "subscribed": dict(self._subscribed),
            "last_error": self._last_error,
            "read_only": True,
            "fail_closed": True,
            "orders_enabled": False,
            "entry_permitted": False,
            "decision": "AGUARDAR" if self._connected else "BLOQUEADO",
        }


def run_l2_ingestion_pipeline(
    provider: L2TickIngestionProvider,
    *,
    symbol: str,
    config_dir: Path | None = None,
    raw_root: Path | None = None,
    parquet_root: Path | None = None,
    max_events: int | None = None,
    real_market_data: bool = False,
    workload_guard: WorkloadIsolationGuard | None = None,
) -> dict[str, Any]:
    """Pipeline unificado somente leitura: Provider -> (L2Store/Parquet) -> Replay Guardiões/OBI/OFI -> Gate v3.1."""
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"Contrato B3 não suportado: {symbol}")

    cfg_dir = config_dir or (Path(__file__).resolve().parents[2] / "config")
    guard = workload_guard or WORKLOAD_GUARD

    mem_before = enforce_memory_budget(context=f"l2_ingestion:{provider.provider_name}:{sym}")
    with guard.acquire("live_monitoring"):
        events = list(provider.iter_events(sym, max_events=max_events))

        compaction_report: dict[str, Any] | None = None
        if raw_root is not None and events:
            recorder = L2SessionRecorder(raw_root=raw_root, symbol=sym)
            for ev in events:
                if ev.get("book") is not None:
                    recorder.record_book(ev["book"])
                recorder.record_tick(ev["tick"])
            if parquet_root is not None:
                compaction_report = compact_l2_sessions_to_parquet(
                    raw_root=raw_root,
                    parquet_root=parquet_root,
                    symbol=sym,
                )

        replay_res = run_deterministic_microstructure_replay(events, symbol=sym)
        costs_audit = resolve_broker_costs(cfg_dir, symbol=sym, broker_id="inter")
        gate = evaluate_gate(
            {
                "real_market_data": bool(real_market_data),
                "feed_healthy": bool(provider.health().get("connected")),
                "feed_age_ms": 50 if events else 99_999,
                "max_feed_age_ms": 2_000,
                "out_of_sample_validated": False,
                "calibrated_probability": False,
                "positive_net_edge": False,
                "costs_validated_for_contract": bool(costs_audit["validated"]),
                "risk_limits_ok": True,
                "kill_switch_active": False,
                "manual_arming_active": False,
                "drift_clear": True,
                "data_integrity_ok": True,
            }
        )
    mem_after = enforce_memory_budget(context=f"l2_ingestion_done:{provider.provider_name}:{sym}")

    return {
        "provider": provider.provider_name,
        "symbol": sym,
        "seed": 42,
        "fail_closed": True,
        "orders_enabled": False,
        "entry_permitted": False,
        "events_ingested": len(events),
        "costs_audit": costs_audit,
        "l2_compaction": compaction_report,
        "replay_summary": replay_res,
        "gate_decision": gate,
        "hardware_budget": {
            "rss_mb_before": mem_before["rss_mb"],
            "rss_mb_after": mem_after["rss_mb"],
            "max_ram_gb": mem_after["max_ram_gb"],
        },
    }
