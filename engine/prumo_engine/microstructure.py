"""Motor Causal de Microestrutura B3: Desequilíbrio de Book (L2), Fluxo Agressor/Passivo e Absorção.

Implementa as prioridades de sinal da Seção 3 do MANIFESTO PRUMO QUANT, pronto para consumo direto
de `TickEvent` e `BookSnapshot` (ProfitDLL somente leitura ou replay determinístico), com memória
constante (deque limitado para 8 GB RAM) e bloqueio fail-closed diante de spread aberto, book
cruzado ou cotações vencidas (`StaleDataDetector`).

Nunca autoriza ordens reais (`orders_enabled = False`).
"""
from __future__ import annotations

import math
from collections import deque
from datetime import datetime
from typing import Any

from .execution_model import DEFAULT_CONTRACT_SPECS
from .feed_adapter import BookSnapshot, StaleDataDetector, TickEvent


def compute_book_imbalance(book: BookSnapshot, levels: int = 5) -> dict[str, Any]:
    """Calcula OBI (Order Book Imbalance) no topo (k=1) e em profundidade (k=levels) + spread em ticks."""
    sym = book.symbol.upper()
    if sym not in DEFAULT_CONTRACT_SPECS:
        raise ValueError(f"Contrato não suportado: {book.symbol}")
    tick_size = DEFAULT_CONTRACT_SPECS[sym].tick_size
    k = max(1, int(levels))

    top_bids = book.bids[:k]
    top_asks = book.asks[:k]
    if not top_bids or not top_asks:
        return {
            "valid": False,
            "reason": "empty_book_side",
            "obi_l1": 0.0,
            "obi_depth": 0.0,
            "spread_pts": None,
            "spread_ticks": None,
            "orders_enabled": False,
        }

    best_bid, best_bid_qty = float(top_bids[0][0]), float(top_bids[0][1])
    best_ask, best_ask_qty = float(top_asks[0][0]), float(top_asks[0][1])
    if best_bid <= 0 or best_ask <= 0 or best_bid >= best_ask:
        return {
            "valid": False,
            "reason": "crossed_or_invalid_book",
            "obi_l1": 0.0,
            "obi_depth": 0.0,
            "spread_pts": round(best_ask - best_bid, 8),
            "spread_ticks": None,
            "orders_enabled": False,
        }

    bid_sum = sum(max(0.0, float(q)) for _, q in top_bids)
    ask_sum = sum(max(0.0, float(q)) for _, q in top_asks)
    l1_denom = max(1e-9, best_bid_qty + best_ask_qty)
    depth_denom = max(1e-9, bid_sum + ask_sum)

    obi_l1 = (best_bid_qty - best_ask_qty) / l1_denom
    obi_depth = (bid_sum - ask_sum) / depth_denom
    spread_pts = round(best_ask - best_bid, 8)
    spread_ticks = round(spread_pts / tick_size, 4)

    return {
        "valid": True,
        "reason": "ok",
        "levels_used": min(k, len(top_bids), len(top_asks)),
        "best_bid": best_bid,
        "best_ask": best_ask,
        "bid_liquidity": round(bid_sum, 4),
        "ask_liquidity": round(ask_sum, 4),
        "obi_l1": round(obi_l1, 6),
        "obi_depth": round(obi_depth, 6),
        "spread_pts": spread_pts,
        "spread_ticks": spread_ticks,
        "orders_enabled": False,
    }


def classify_tick_aggression(tick: TickEvent, prev_price: float | None = None) -> int:
    """Regra causal Lee-Ready: +1 agressão compradora, -1 agressão vendedora, 0 indeterminado."""
    px = float(tick.price)
    if tick.bid is not None and tick.ask is not None and tick.ask > tick.bid:
        if px >= tick.ask:
            return 1
        if px <= tick.bid:
            return -1
        mid = 0.5 * (tick.bid + tick.ask)
        if px > mid:
            return 1
        if px < mid:
            return -1
    if prev_price is not None:
        if px > prev_price:
            return 1
        if px < prev_price:
            return -1
    return 0


class RollingMicrostructureEngine:
    """Agregador causal de fluxo agressor/passivo e absorção com memória constante O(window)."""

    def __init__(self, window_ticks: int = 100) -> None:
        if window_ticks < 5:
            raise ValueError("window_ticks deve ser >= 5")
        self._window = int(window_ticks)
        self._history: dict[str, deque[tuple[float, float, int]]] = {}
        self._last_price: dict[str, float] = {}

    def on_tick(self, tick: TickEvent) -> dict[str, Any]:
        sym = tick.symbol.upper()
        if sym not in DEFAULT_CONTRACT_SPECS:
            raise ValueError(f"Contrato não suportado: {tick.symbol}")
        px = float(tick.price)
        vol = max(0.0, float(tick.volume))
        if not (math.isfinite(px) and math.isfinite(vol)) or px <= 0:
            raise ValueError("Tick inválido")

        prev_px = self._last_price.get(sym)
        aggr = classify_tick_aggression(tick, prev_price=prev_px)
        self._last_price[sym] = px

        buf = self._history.setdefault(sym, deque(maxlen=self._window))
        buf.append((px, vol, aggr))
        return self.flow_snapshot(sym)

    def flow_snapshot(self, symbol: str) -> dict[str, Any]:
        sym = symbol.upper()
        tick_size = DEFAULT_CONTRACT_SPECS[sym].tick_size
        buf = self._history.get(sym)
        if not buf:
            return {
                "symbol": sym,
                "tick_count": 0,
                "buy_volume": 0.0,
                "sell_volume": 0.0,
                "cvd": 0.0,
                "ofi": 0.0,
                "price_displacement_ticks": 0.0,
                "absorption_detected": False,
                "absorption_side": None,
                "orders_enabled": False,
            }

        buy_vol = sum(v for _, v, a in buf if a > 0)
        sell_vol = sum(v for _, v, a in buf if a < 0)
        total_aggr = buy_vol + sell_vol
        cvd = buy_vol - sell_vol
        ofi = (cvd / total_aggr) if total_aggr > 1e-9 else 0.0

        first_px = buf[0][0]
        last_px = buf[-1][0]
        disp_ticks = (last_px - first_px) / tick_size

        # Absorção passiva: forte pressão agressora (|OFI| >= 0.45) sem conseguir deslocar preço (> 1 tick a favor)
        absorption_detected = False
        absorption_side: str | None = None
        if len(buf) >= 15:
            if ofi <= -0.45 and disp_ticks >= -0.5:
                # Muita agressão de venda, mas preço não caiu -> absorção passiva compradora
                absorption_detected = True
                absorption_side = "compra"
            elif ofi >= 0.45 and disp_ticks <= 0.5:
                # Muita agressão de compra, mas preço não subiu -> absorção passiva vendedora
                absorption_detected = True
                absorption_side = "venda"

        return {
            "symbol": sym,
            "tick_count": len(buf),
            "buy_volume": round(buy_vol, 4),
            "sell_volume": round(sell_vol, 4),
            "cvd": round(cvd, 4),
            "ofi": round(ofi, 6),
            "price_displacement_ticks": round(disp_ticks, 4),
            "absorption_detected": absorption_detected,
            "absorption_side": absorption_side,
            "orders_enabled": False,
        }

    def evaluate_signal(
        self,
        symbol: str,
        book: BookSnapshot | None,
        reference_now: datetime,
        stale_detector: StaleDataDetector | None = None,
        *,
        max_spread_ticks: float = 2.0,
        min_ticks: int = 15,
        obi_thresh: float = 0.35,
        ofi_thresh: float = 0.30,
        levels: int = 5,
    ) -> dict[str, Any]:
        """Avalia sinal de microestrutura fail-closed (apenas contexto/candidato de pesquisa; nunca ordem real)."""
        sym = symbol.upper()
        detector = stale_detector or StaleDataDetector(max_age_ms=2_000)
        flow = self.flow_snapshot(sym)
        blockers: list[str] = []

        if book is None:
            blockers.append("Book L2 ausente")
            return {
                "symbol": sym,
                "signal": "AGUARDAR",
                "blockers": blockers,
                "flow": flow,
                "book": None,
                "entry_permitted": False,
                "orders_enabled": False,
            }

        freshness = detector.evaluate(book.timestamp, reference_now)
        if not freshness["fresh"]:
            blockers.append(f"Book L2 desatualizado ou inválido ({freshness['reason']})")

        book_metrics = compute_book_imbalance(book, levels=levels)
        if not book_metrics["valid"]:
            blockers.append(f"Book L2 inválido ({book_metrics['reason']})")
        elif book_metrics["spread_ticks"] is None or book_metrics["spread_ticks"] > max_spread_ticks:
            blockers.append(f"Spread acima do limite ({book_metrics['spread_ticks']} > {max_spread_ticks} ticks)")

        if flow["tick_count"] < min_ticks:
            blockers.append(f"Amostra de ticks insuficiente ({flow['tick_count']} < {min_ticks})")

        signal = "AGUARDAR"
        rationale = "Sem confluência microestrutural suficiente"
        if not blockers:
            obi = book_metrics["obi_depth"]
            ofi = flow["ofi"]
            if obi >= obi_thresh and ofi >= ofi_thresh:
                signal = "COMPRA_CANDIDATO"
                rationale = f"Confluência compradora: OBI={obi:.3f} e OFI={ofi:.3f}"
            elif obi <= -obi_thresh and ofi <= -ofi_thresh:
                signal = "VENDA_CANDIDATO"
                rationale = f"Confluência vendedora: OBI={obi:.3f} e OFI={ofi:.3f}"
            elif flow["absorption_detected"] and flow["absorption_side"] == "compra" and obi > 0.15:
                signal = "COMPRA_CANDIDATO"
                rationale = f"Absorção passiva compradora com suporte no book (OBI={obi:.3f}, OFI={ofi:.3f})"
            elif flow["absorption_detected"] and flow["absorption_side"] == "venda" and obi < -0.15:
                signal = "VENDA_CANDIDATO"
                rationale = f"Absorção passiva vendedora com resistência no book (OBI={obi:.3f}, OFI={ofi:.3f})"

        return {
            "symbol": sym,
            "signal": signal,
            "rationale": rationale,
            "blockers": blockers,
            "flow": flow,
            "book": book_metrics,
            "entry_permitted": False,
            "orders_enabled": False,
        }
