"""Máquina de estados determinística de ordens, Circuit Breakers e Reconciliação.

- Controla o ciclo de vida completo (NEW -> SENT -> ACK -> PARTIAL_FILLED -> FILLED / CANCELED / REJECTED)
  com proteção contra corridas de cancelamento/substituição (replace/cancel race) e price collars.
- Circuit Breakers automáticos: rajada de rejeições, order-to-trade ratio (OTR), drawdown intradiário
  e divergência na reconciliação de posição.
- Modo estritamente PAPER / simulado (live_broker_connected=False, orders_enabled=False).
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from .execution_model import DEFAULT_CONTRACT_SPECS, round_to_tick

TERMINAL_STATES = frozenset({"FILLED", "CANCELED", "REJECTED", "EXPIRED"})
ACTIVE_STATES = frozenset({"NEW", "SENT", "ACK", "PARTIAL_FILLED", "PENDING_CANCEL", "PENDING_REPLACE"})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "NEW": frozenset({"SENT", "REJECTED", "CANCELED"}),
    "SENT": frozenset({"ACK", "REJECTED", "CANCELED", "PENDING_CANCEL", "PENDING_REPLACE"}),
    "ACK": frozenset({"PARTIAL_FILLED", "FILLED", "PENDING_CANCEL", "PENDING_REPLACE", "CANCELED", "REJECTED", "EXPIRED"}),
    "PARTIAL_FILLED": frozenset({"PARTIAL_FILLED", "FILLED", "PENDING_CANCEL", "PENDING_REPLACE", "CANCELED"}),
    "PENDING_CANCEL": frozenset({"CANCELED", "FILLED", "PARTIAL_FILLED", "REJECTED"}),
    "PENDING_REPLACE": frozenset({"ACK", "PARTIAL_FILLED", "FILLED", "CANCELED", "REJECTED"}),
    "FILLED": frozenset(),
    "CANCELED": frozenset(),
    "REJECTED": frozenset(),
    "EXPIRED": frozenset(),
}


@dataclass(frozen=True)
class CircuitBreakerPolicy:
    max_rejections_window: int = 3
    rejection_window_seconds: float = 60.0
    max_order_to_trade_ratio: float = 10.0
    min_orders_for_otr: int = 10
    price_collar_pct: float = 0.015  # 1.5% máximo de desvio do preço de referência
    max_intraday_drawdown_brl: float = 500.0


@dataclass
class ManagedOrder:
    order_id: str
    client_order_id: str
    symbol: str
    side: str
    order_type: str  # LIMIT | MARKET | STOP
    units: int
    limit_price: float | None
    reference_price: float
    created_at_ns: int
    state: str = "NEW"
    filled_units: int = 0
    avg_fill_price: float = 0.0
    reject_reason: str | None = None
    history: list[dict[str, Any]] = field(default_factory=list)


class OrderStateMachine:
    """Gerenciador thread-safe em memória de ciclo de vida de ordens (zero I/O bloqueante no caminho quente)."""

    def __init__(self, policy: CircuitBreakerPolicy | None = None) -> None:
        self._lock = threading.RLock()
        self._policy = policy or CircuitBreakerPolicy()
        self._orders: dict[str, ManagedOrder] = {}
        self._seen_client_order_ids: set[str] = set()
        self._rejection_timestamps: deque[float] = deque()
        self._total_orders_sent: int = 0
        self._total_fills: int = 0
        self._net_positions: dict[str, int] = {"WIN": 0, "WDO": 0}
        self._realized_pnl_brl: float = 0.0
        self._peak_pnl_brl: float = 0.0
        self._breaker_tripped: bool = False
        self._breaker_reasons: list[str] = []

    def _trip_breaker(self, reason: str) -> None:
        self._breaker_tripped = True
        if reason not in self._breaker_reasons:
            self._breaker_reasons.append(reason)

    def reset_breaker(self, confirm: bool = False) -> dict[str, Any]:
        if confirm is not True:
            raise ValueError("Confirmação explícita (confirm=true) obrigatória para rearmar circuit breaker")
        with self._lock:
            self._breaker_tripped = False
            self._breaker_reasons.clear()
            self._rejection_timestamps.clear()
            return self.status()

    def _check_pre_trade_guards(self, symbol: str, side: str, order_type: str, units: int, limit_price: float | None, reference_price: float) -> None:
        if self._breaker_tripped:
            raise PermissionError("Circuit breaker ativo: " + "; ".join(self._breaker_reasons))
        if symbol not in {"WIN", "WDO"}:
            raise ValueError("Símbolo deve ser WIN ou WDO")
        if side not in {"compra", "venda"}:
            raise ValueError("Lado deve ser compra ou venda")
        if order_type not in {"LIMIT", "MARKET", "STOP"}:
            raise ValueError("order_type deve ser LIMIT, MARKET ou STOP")
        if not isinstance(units, int) or isinstance(units, bool) or units <= 0:
            raise ValueError("units deve ser inteiro positivo")
        if not isinstance(reference_price, (int, float)) or isinstance(reference_price, bool) or not math.isfinite(reference_price) or reference_price <= 0:
            raise ValueError("reference_price inválido")

        # Price collar (proteção contra fat-finger / ordem fora de banda)
        if limit_price is not None:
            if not isinstance(limit_price, (int, float)) or isinstance(limit_price, bool) or not math.isfinite(limit_price) or limit_price <= 0:
                raise ValueError("limit_price inválido")
            deviation = abs(float(limit_price) - float(reference_price)) / float(reference_price)
            if deviation > self._policy.price_collar_pct:
                raise ValueError(
                    f"Price collar violado ({deviation * 100:.2f}% > {self._policy.price_collar_pct * 100:.2f}%)"
                )

        # Order-to-Trade Ratio (OTR)
        next_orders = self._total_orders_sent + 1
        if next_orders >= self._policy.min_orders_for_otr:
            denom = max(1, self._total_fills)
            otr = next_orders / denom
            if otr > self._policy.max_order_to_trade_ratio:
                self._trip_breaker(f"Order-to-Trade Ratio excedido ({otr:.1f} > {self._policy.max_order_to_trade_ratio:.1f})")
                raise PermissionError("Circuit breaker acionado por Order-to-Trade Ratio elevado")

    def submit_order(
        self,
        order_id: str,
        client_order_id: str,
        symbol: str,
        side: str,
        order_type: str,
        units: int,
        reference_price: float,
        limit_price: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id obrigatório")
        if not isinstance(client_order_id, str) or not client_order_id.strip():
            raise ValueError("client_order_id obrigatório")
        sym = symbol.upper()
        sd = side.lower()
        ot = order_type.upper()

        with self._lock:
            if order_id in self._orders:
                raise ValueError(f"order_id duplicado: {order_id}")
            if client_order_id in self._seen_client_order_ids:
                raise ValueError(f"client_order_id duplicado: {client_order_id}")
            self._check_pre_trade_guards(sym, sd, ot, units, limit_price, reference_price)
            spec = DEFAULT_CONTRACT_SPECS[sym]
            snapped_limit = round_to_tick(float(limit_price), spec.tick_size) if limit_price is not None else None
            now_ns = time.perf_counter_ns()
            order = ManagedOrder(
                order_id=order_id,
                client_order_id=client_order_id,
                symbol=sym,
                side=sd,
                order_type=ot,
                units=units,
                limit_price=snapped_limit,
                reference_price=float(reference_price),
                created_at_ns=now_ns,
                state="SENT",
                history=[{"state": "SENT", "ts": datetime.now(timezone.utc).isoformat()}],
            )
            self._orders[order_id] = order
            self._seen_client_order_ids.add(client_order_id)
            self._total_orders_sent += 1
            return self._serialize_order(order)

    def transition(
        self,
        order_id: str,
        new_state: str,
        fill_units: int = 0,
        fill_price: float | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        target = new_state.upper()
        with self._lock:
            order = self._orders.get(order_id)
            if order is None:
                raise KeyError(f"Ordem não encontrada: {order_id}")
            if target not in ALLOWED_TRANSITIONS[order.state]:
                raise RuntimeError(f"Transição inválida: {order.state} -> {target}")

            if target in {"PARTIAL_FILLED", "FILLED"}:
                if not isinstance(fill_units, int) or isinstance(fill_units, bool) or fill_units <= 0:
                    raise ValueError("fill_units deve ser inteiro positivo")
                if fill_price is None or not math.isfinite(fill_price) or fill_price <= 0:
                    raise ValueError("fill_price inválido")
                remaining = order.units - order.filled_units
                if fill_units > remaining:
                    raise ValueError(f"fill_units ({fill_units}) excede saldo aberto ({remaining})")
                if target == "FILLED" and fill_units != remaining:
                    raise ValueError("FILLED exige execução total do saldo restante")
                if target == "PARTIAL_FILLED" and fill_units == remaining:
                    target = "FILLED"

                prev_notional = order.avg_fill_price * order.filled_units
                new_filled = order.filled_units + fill_units
                order.avg_fill_price = round((prev_notional + float(fill_price) * fill_units) / new_filled, 6)
                order.filled_units = new_filled
                self._total_fills += 1

                signed = fill_units if order.side == "compra" else -fill_units
                self._net_positions[order.symbol] += signed

            if target == "REJECTED":
                order.reject_reason = reason or "rejected_by_venue"
                now_m = time.monotonic()
                self._rejection_timestamps.append(now_m)
                cutoff = now_m - self._policy.rejection_window_seconds
                while self._rejection_timestamps and self._rejection_timestamps[0] < cutoff:
                    self._rejection_timestamps.popleft()
                if len(self._rejection_timestamps) >= self._policy.max_rejections_window:
                    self._trip_breaker(
                        f"Rajada de rejeições ({len(self._rejection_timestamps)} em {self._policy.rejection_window_seconds:.0f}s)"
                    )

            order.state = target
            order.history.append({
                "state": target,
                "ts": datetime.now(timezone.utc).isoformat(),
                "fill_units": fill_units if fill_units else None,
                "fill_price": fill_price,
                "reason": reason,
            })
            return self._serialize_order(order)

    def record_intraday_pnl(self, realized_pnl_brl: float) -> dict[str, Any]:
        if not math.isfinite(realized_pnl_brl):
            raise ValueError("realized_pnl_brl inválido")
        with self._lock:
            self._realized_pnl_brl = float(realized_pnl_brl)
            self._peak_pnl_brl = max(self._peak_pnl_brl, self._realized_pnl_brl)
            drawdown = self._peak_pnl_brl - self._realized_pnl_brl
            if drawdown >= self._policy.max_intraday_drawdown_brl:
                self._trip_breaker(
                    f"Drawdown intradiário atingido (R$ {drawdown:.2f} >= R$ {self._policy.max_intraday_drawdown_brl:.2f})"
                )
            return {
                "realized_pnl_brl": self._realized_pnl_brl,
                "drawdown_brl": round(drawdown, 2),
                "breaker_tripped": self._breaker_tripped,
                "orders_enabled": False,
            }

    def reconcile_positions(self, external_positions: dict[str, int]) -> dict[str, Any]:
        """Compara posição local com posição reportada pela corretora/simulador; diverge -> aciona circuit breaker."""
        with self._lock:
            mismatches: list[dict[str, Any]] = []
            for sym in ("WIN", "WDO"):
                local_qty = self._net_positions.get(sym, 0)
                ext_qty = int(external_positions.get(sym, 0))
                if local_qty != ext_qty:
                    mismatches.append({"symbol": sym, "local": local_qty, "external": ext_qty})
            if mismatches:
                self._trip_breaker("Divergência de reconciliação de posição: " + ", ".join(f"{m['symbol']}({m['local']}!={m['external']})" for m in mismatches))
            return {
                "reconciled": not mismatches,
                "mismatches": mismatches,
                "local_positions": dict(self._net_positions),
                "breaker_tripped": self._breaker_tripped,
                "orders_enabled": False,
            }

    @staticmethod
    def _serialize_order(order: ManagedOrder) -> dict[str, Any]:
        data = asdict(order)
        data["remaining_units"] = order.units - order.filled_units
        data["is_terminal"] = order.state in TERMINAL_STATES
        data["mode"] = "PAPER_SIMULATED"
        data["orders_enabled"] = False
        return data

    def status(self) -> dict[str, Any]:
        with self._lock:
            active = sum(1 for o in self._orders.values() if o.state in ACTIVE_STATES)
            otr = round(self._total_orders_sent / max(1, self._total_fills), 2) if self._total_orders_sent else 0.0
            return {
                "breaker_tripped": self._breaker_tripped,
                "breaker_reasons": list(self._breaker_reasons),
                "total_orders": len(self._orders),
                "active_orders": active,
                "total_fills": self._total_fills,
                "order_to_trade_ratio": otr,
                "net_positions": dict(self._net_positions),
                "realized_pnl_brl": round(self._realized_pnl_brl, 2),
                "policy": asdict(self._policy),
                "orders_enabled": False,
            }
