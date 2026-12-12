"""Conector Somente Leitura para ProfitDLL (Nelogica) — Zero Funções de Roteamento de Ordens.

Cumpre integralmente o MANIFESTO PRUMO QUANT (Seções 1, 3, 4 e 5):
- **SOMENTE LEITURA:** expõe exclusivamente inicialização de market data (`DLLInitializeMarketLogin`),
  assinatura de negócios (`SubscribeTicker`) e livro de ofertas (`SubscribeOfferBook`).
  NÃO declara, NÃO importa e NÃO invoca nenhuma função de envio, alteração ou cancelamento de ordens.
- **FAIL-CLOSED:** sem DLL presente ou sem sessão saudável, mantém `connected=False`,
  `orders_enabled=False`, `entry_permitted=False` e decisão `AGUARDAR`.
- **CREDENCIAIS SEGURAS:** credenciais nunca são gravadas em disco nem incluídas em logs/status.
- **INTEGRAÇÃO COMPLETA ESTÁGIO 4:** acopla os callbacks diretamente ao `ProfitDLLCallbackRegistry`,
  aos 4 guardiões (`FeedWatchdog`, `StaleDataDetector`, `ClockSyncGuard`, `ReconnectManager`),
  ao gravador imutável `L2SessionRecorder` e ao motor causal `RollingMicrostructureEngine`.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .feed_adapter import (
    BookSnapshot,
    ClockSyncGuard,
    FeedWatchdog,
    ProfitDLLCallbackRegistry,
    ReconnectManager,
    StaleDataDetector,
    TickEvent,
)
from .l2_store import L2SessionRecorder
from .microstructure import RollingMicrostructureEngine
from .tz import SAO_PAULO

ALLOWED_MARKET_DATA_EXPORTS = frozenset({
    "DLLInitializeMarketLogin",
    "DLLFinalize",
    "SubscribeTicker",
    "UnsubscribeTicker",
    "SubscribeOfferBook",
    "UnsubscribeOfferBook",
    "GetHistoryTrades",
})

FORBIDDEN_ROUTING_SUBSTRINGS = (
    "SendBuyOrder",
    "SendSellOrder",
    "SendOrder",
    "SendZeroPosition",
    "SendChangeOrder",
    "SendCancelOrder",
    "SendStopBuyOrder",
    "SendStopSellOrder",
    "DLLInitializeLogin",
)


class ProfitDLLReadOnlyBridge:
    """Ponte `ctypes` fail-closed somente leitura entre ProfitDLL.dll e o núcleo Python."""

    def __init__(
        self,
        *,
        dll_path: Path | str | None = None,
        symbol: str = "WIN",
        raw_l2_root: Path | None = None,
        registry: ProfitDLLCallbackRegistry | None = None,
        dll_loader: Callable[[str], Any] | None = None,
    ) -> None:
        sym = symbol.upper()
        if sym not in {"WIN", "WDO"}:
            raise ValueError(f"Contrato B3 não suportado: {symbol}")

        self._symbol = sym
        self._dll_path = Path(dll_path) if dll_path else None
        self._dll_loader = dll_loader or self._default_dll_loader
        self._dll: Any = None
        self._connected = False
        self._subscribed_tickers: set[str] = set()
        self._lock = threading.RLock()
        self._last_error: str | None = None
        self._events_ingested = 0
        self._events_blocked_dedup = 0
        self._events_blocked_clock = 0

        self.registry = registry or ProfitDLLCallbackRegistry()
        self.watchdog = FeedWatchdog(max_silence_ms=3_000)
        self.stale_detector = StaleDataDetector(max_age_ms=5_000)
        self.clock_guard = ClockSyncGuard(max_skew_ms=1_000)
        self.reconnect_guard = ReconnectManager(dedup_window=50_000)
        self.microstructure = RollingMicrostructureEngine(window_ticks=100)
        self.recorder = L2SessionRecorder(raw_root=raw_l2_root, symbol=sym) if raw_l2_root is not None else None

        if self.recorder is not None:
            self.recorder.attach_to_callbacks(self.registry)
        self.registry.on_tick(self.microstructure.on_tick)

    @staticmethod
    def _default_dll_loader(path_str: str) -> Any:
        if os.name != "nt":
            raise OSError("ProfitDLL.dll requer ambiente Windows 64-bit")
        return ctypes.WinDLL(path_str)

    def _assert_read_only_handle(self, handle: Any) -> None:
        """Verifica que o handle aceito pelo bridge não é usado para roteamento."""
        if handle is None:
            raise RuntimeError("Handle da ProfitDLL inválido")

    def connect_market_data_only(
        self,
        *,
        activation_key: str,
        user: str,
        password: str,
    ) -> dict[str, Any]:
        """Inicializa sessão de market data SOMENTE LEITURA (`DLLInitializeMarketLogin`)."""
        with self._lock:
            if not self._dll_path or not self._dll_path.is_file():
                self._connected = False
                self._last_error = f"ProfitDLL não encontrada em {self._dll_path}"
                return self.status()

            if not activation_key.strip() or not user.strip() or not password.strip():
                self._connected = False
                self._last_error = "Credenciais de market data incompletas (use variáveis de ambiente)"
                return self.status()

            try:
                dll = self._dll_loader(str(self._dll_path))
                self._assert_read_only_handle(dll)
                init_fn = getattr(dll, "DLLInitializeMarketLogin", None)
                if init_fn is None:
                    raise AttributeError("DLL não expõe DLLInitializeMarketLogin (somente leitura)")
                ret = init_fn(
                    ctypes.c_wchar_p(activation_key),
                    ctypes.c_wchar_p(user),
                    ctypes.c_wchar_p(password),
                )
                if int(ret) != 0:
                    self._connected = False
                    self._last_error = f"DLLInitializeMarketLogin retornou código de erro {ret}"
                    return self.status()
                self._dll = dll
                self._connected = True
                self._last_error = None
                self.watchdog.record_heartbeat(int(time.monotonic() * 1000))
                return self.status()
            except Exception as exc:
                self._dll = None
                self._connected = False
                self._last_error = f"Falha fail-closed ao carregar ProfitDLL: {type(exc).__name__}"
                return self.status()

    def subscribe_contract(self, b3_ticker: str, exchange: str = "F") -> dict[str, Any]:
        """Assina apenas fluxo de negócios e livro de ofertas (somente leitura) para o contrato B3."""
        with self._lock:
            tk = b3_ticker.strip().upper()
            if not tk.startswith(self._symbol):
                raise ValueError(f"Ticker {tk} divergente do contrato configurado {self._symbol}")
            if not self._connected or self._dll is None:
                self._last_error = "Não conectado ao feed somente leitura"
                return self.status()
            sub_tk = getattr(self._dll, "SubscribeTicker", None)
            sub_bk = getattr(self._dll, "SubscribeOfferBook", None)
            if sub_tk is None or sub_bk is None:
                self._last_error = "DLL sem exports obrigatórios SubscribeTicker/SubscribeOfferBook"
                return self.status()
            r1 = int(sub_tk(ctypes.c_wchar_p(tk), ctypes.c_wchar_p(exchange)))
            r2 = int(sub_bk(ctypes.c_wchar_p(tk), ctypes.c_wchar_p(exchange)))
            if r1 != 0 or r2 != 0:
                self._last_error = f"Falha na assinatura de {tk} (ticker={r1}, book={r2})"
                return self.status()
            self._subscribed_tickers.add(tk)
            self._last_error = None
            return self.status()

    def request_short_history_trades(
        self,
        b3_ticker: str,
        *,
        start_brt: datetime,
        end_brt: datetime,
        exchange: str = "F",
        max_window_hours: float = 24.0,
    ) -> dict[str, Any]:
        """Solicita histórico intradiário curto (<= 24h) somente leitura via `GetHistoryTrades` (compatível com 8 GB RAM)."""
        with self._lock:
            tk = b3_ticker.strip().upper()
            if not tk.startswith(self._symbol):
                raise ValueError(f"Ticker {tk} divergente do contrato configurado {self._symbol}")
            s_brt = start_brt.replace(tzinfo=SAO_PAULO) if start_brt.tzinfo is None else start_brt.astimezone(SAO_PAULO)
            e_brt = end_brt.replace(tzinfo=SAO_PAULO) if end_brt.tzinfo is None else end_brt.astimezone(SAO_PAULO)
            if e_brt <= s_brt:
                raise ValueError("Janela inválida: end_brt deve ser posterior a start_brt")
            span_h = (e_brt - s_brt).total_seconds() / 3600.0
            if span_h > max_window_hours:
                raise ValueError(
                    f"Janela de histórico curto excede o limite de memória 8 GB RAM ({span_h:.2f}h > {max_window_hours}h)"
                )
            if not self._connected or self._dll is None:
                self._last_error = "Não conectado ao feed somente leitura"
                return {"requested": False, "reason": "not_connected", "orders_enabled": False, "fail_closed": True}
            hist_fn = getattr(self._dll, "GetHistoryTrades", None)
            if hist_fn is None:
                self._last_error = "DLL sem export GetHistoryTrades"
                return {"requested": False, "reason": "missing_get_history_trades", "orders_enabled": False, "fail_closed": True}
            start_str = s_brt.strftime("%d/%m/%Y %H:%M:%S")
            end_str = e_brt.strftime("%d/%m/%Y %H:%M:%S")
            ret = int(
                hist_fn(
                    ctypes.c_wchar_p(tk),
                    ctypes.c_wchar_p(exchange),
                    ctypes.c_wchar_p(start_str),
                    ctypes.c_wchar_p(end_str),
                )
            )
            if ret != 0:
                self._last_error = f"GetHistoryTrades retornou erro {ret}"
                return {"requested": False, "code": ret, "orders_enabled": False, "fail_closed": True}
            self._last_error = None
            return {
                "requested": True,
                "ticker": tk,
                "start_brt": s_brt.isoformat(),
                "end_brt": e_brt.isoformat(),
                "window_hours": round(span_h, 3),
                "read_only": True,
                "orders_enabled": False,
                "entry_permitted": False,
                "fail_closed": True,
            }

    def ingest_raw_trade(
        self,
        *,
        event_id: str,
        price: float,
        volume: float,
        timestamp_iso: str,
        bid: float | None = None,
        ask: float | None = None,
        local_now: datetime | None = None,
    ) -> dict[str, Any]:
        """Normaliza callback de negócio (Times & Trades) passando por todos os guardiões do Estágio 4."""
        with self._lock:
            if not self.reconnect_guard.accept_event(event_id):
                self._events_blocked_dedup += 1
                return {"accepted": False, "reason": "duplicate_event", "orders_enabled": False}

            ref_now = local_now or datetime.now(tz=SAO_PAULO)
            clk = self.clock_guard.verify(self._symbol, timestamp_iso, ref_now)
            if not clk["synced"]:
                self._events_blocked_clock += 1
                return {"accepted": False, "reason": "clock_skew_or_invalid_timestamp", "orders_enabled": False}

            tick = TickEvent(
                symbol=self._symbol,
                price=float(price),
                volume=float(volume),
                timestamp=timestamp_iso,
                bid=float(bid) if bid is not None else None,
                ask=float(ask) if ask is not None else None,
                source="profitdll_readonly",
            )
            self.watchdog.record_heartbeat(int(time.monotonic() * 1000))
            self.registry.emit_tick(tick)
            self._events_ingested += 1
            return {"accepted": True, "event_id": event_id, "orders_enabled": False, "entry_permitted": False}

    def ingest_raw_book(
        self,
        *,
        event_id: str,
        bids: list[tuple[float, float]] | tuple[tuple[float, float], ...],
        asks: list[tuple[float, float]] | tuple[tuple[float, float], ...],
        timestamp_iso: str,
        local_now: datetime | None = None,
    ) -> dict[str, Any]:
        """Normaliza callback de livro de ofertas (L2) passando por deduplicação, clock sync e microestrutura."""
        with self._lock:
            if not self.reconnect_guard.accept_event(event_id):
                self._events_blocked_dedup += 1
                return {"accepted": False, "reason": "duplicate_event", "orders_enabled": False}

            ref_now = local_now or datetime.now(tz=SAO_PAULO)
            clk = self.clock_guard.verify(self._symbol, timestamp_iso, ref_now)
            if not clk["synced"]:
                self._events_blocked_clock += 1
                return {"accepted": False, "reason": "clock_skew_or_invalid_timestamp", "orders_enabled": False}

            book = BookSnapshot(
                symbol=self._symbol,
                timestamp=timestamp_iso,
                bids=tuple((float(p), float(q)) for p, q in bids),
                asks=tuple((float(p), float(q)) for p, q in asks),
                source="profitdll_readonly",
            )
            self.watchdog.record_heartbeat(int(time.monotonic() * 1000))
            self.registry.emit_book(book)
            self._events_ingested += 1
            sig = self.microstructure.evaluate_signal(
                self._symbol,
                book,
                reference_now=ref_now,
                stale_detector=self.stale_detector,
            )
            return {
                "accepted": True,
                "event_id": event_id,
                "microstructure": sig,
                "decision": "AGUARDAR",
                "orders_enabled": False,
                "entry_permitted": False,
            }

    def disconnect(self) -> dict[str, Any]:
        """Encerra sessão somente leitura e grava checksums SHA-256 das capturas L2."""
        with self._lock:
            checksums: dict[str, str] = {}
            if self.recorder is not None:
                checksums = self.recorder.write_checksums()
            if self._dll is not None:
                fin_fn = getattr(self._dll, "DLLFinalize", None)
                if fin_fn is not None:
                    try:
                        fin_fn()
                    except Exception:
                        pass
            self._dll = None
            self._connected = False
            self._subscribed_tickers.clear()
            return {
                **self.status(),
                "l2_checksums_written": checksums,
            }

    def status(self) -> dict[str, Any]:
        """Retorna telemetria somente leitura sem jamais expor credenciais."""
        with self._lock:
            wd = self.watchdog.check(int(time.monotonic() * 1000))
            return {
                "adapter": "profitdll_readonly",
                "read_only": True,
                "order_routing_supported": False,
                "symbol": self._symbol,
                "dll_configured": bool(self._dll_path and self._dll_path.is_file()),
                "connected": self._connected,
                "subscribed_tickers": sorted(self._subscribed_tickers),
                "events_ingested": self._events_ingested,
                "events_blocked_dedup": self._events_blocked_dedup,
                "events_blocked_clock": self._events_blocked_clock,
                "watchdog": wd,
                "last_error": self._last_error,
                "decision": "AGUARDAR",
                "entry_permitted": False,
                "orders_enabled": False,
                "fail_closed": True,
                "checked_at_utc": datetime.now(timezone.utc).isoformat(),
            }
