"""Simulador determinístico de paper trading. Não possui adaptador de corretora."""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from dataclasses import dataclass, asdict
from typing import Any

from .tz import SAO_PAULO


@dataclass
class PaperPosition:
    position_id: str
    symbol: str
    side: str
    units: int
    entry_price: float
    stop_price: float
    target_price: float
    opened_at: str
    entry_cost: float
    exit_cost: float


class PaperSimulator:
    def __init__(self, state_path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._state_path = state_path
        self._ticks: dict[str, dict[str, Any]] = {}
        self._positions: dict[str, PaperPosition] = {}
        self._closed: list[dict[str, Any]] = []
        self._seen_keys: set[str] = set()
        self._last_persist = 0.0
        if self._state_path and self._state_path.exists():
            self._restore()

    TICK_PERSIST_INTERVAL_S = 1.0

    @staticmethod
    def _state_checksum(body: dict[str, Any]) -> str:
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _persist(self, force: bool = True) -> None:
        if not self._state_path:
            return
        now = time.monotonic()
        if not force and now - self._last_persist < self.TICK_PERSIST_INTERVAL_S:
            return
        self._last_persist = now
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        body = {
            "version": 1,
            "ticks": self._ticks,
            "positions": {k: asdict(v) for k, v in self._positions.items()},
            "closed": self._closed,
            "seen_keys": sorted(self._seen_keys),
        }
        payload = {**body, "sha256": self._state_checksum(body)}
        temporary = self._state_path.with_suffix(self._state_path.suffix + ".tmp")
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, allow_nan=False))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self._state_path)

    def _restore(self) -> None:
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            if raw.get("version") != 1:
                raise ValueError("versão de estado não suportada")
            recorded_hash = raw.get("sha256")
            if recorded_hash is not None:
                body = {
                    "version": raw["version"],
                    "ticks": raw["ticks"],
                    "positions": raw["positions"],
                    "closed": raw["closed"],
                    "seen_keys": raw["seen_keys"],
                }
                expected_hash = self._state_checksum(body)
                if not isinstance(recorded_hash, str) or recorded_hash != expected_hash:
                    raise ValueError("integridade SHA-256 do estado violada")
            self._ticks = raw["ticks"]
            self._positions = {k: PaperPosition(**v) for k, v in raw["positions"].items()}
            self._closed = raw["closed"]
            self._seen_keys = set(raw["seen_keys"])
        except Exception as exc:
            try:  # preserva o arquivo suspeito para análise; a simulação fica bloqueada até intervenção
                quarantine = self._state_path.with_suffix(self._state_path.suffix + f".corrompido-{int(time.time())}")
                os.replace(self._state_path, quarantine)
            except OSError:
                quarantine = self._state_path
            raise RuntimeError(f"Estado de paper trading corrompido (arquivo movido para {quarantine.name}); simulação bloqueada: {exc}") from exc

    def update_tick(self, tick: dict[str, Any]) -> dict[str, Any]:
        symbol = tick.get("symbol")
        price = tick.get("price")
        timestamp = tick.get("timestamp")
        if not isinstance(symbol, str) or symbol not in {"WIN", "WDO"}:
            raise ValueError("Símbolo deve ser WIN ou WDO")
        if not isinstance(price, (int, float)) or isinstance(price, bool) or not math.isfinite(price) or price <= 0:
            raise ValueError("Preço simulado inválido")
        current_time = self._parse_timestamp(timestamp)
        with self._lock:
            previous = self._ticks.get(symbol)
            if previous:
                previous_time = datetime.fromisoformat(previous["timestamp"].replace("Z", "+00:00"))
                if current_time <= previous_time:
                    raise ValueError("Tick fora de sequência ou duplicado")
            self._ticks[symbol] = {"symbol": symbol, "price": float(price), "timestamp": timestamp}
            triggered = []
            for position_id, pos in list(self._positions.items()):
                if pos.symbol != symbol:
                    continue
                reason = None
                if pos.side == "compra":
                    if price <= pos.stop_price:
                        reason = "stop"
                    elif price >= pos.target_price:
                        reason = "target"
                else:
                    if price >= pos.stop_price:
                        reason = "stop"
                    elif price <= pos.target_price:
                        reason = "target"
                if reason:
                    triggered.append(self.close_position(position_id, float(price), timestamp, pos.exit_cost, reason))
            self._persist(force=bool(triggered))
            return {**self._ticks[symbol], "triggered_closes": triggered}

    @staticmethod
    def _parse_timestamp(value: Any):
        if not isinstance(value, str) or not value:
            raise ValueError("Timestamp obrigatório")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("Timestamp deve estar em formato ISO-8601") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("Timestamp deve informar fuso horário")
        return parsed

    def open_position(self, intent: dict[str, Any], risk_approved: bool, max_tick_age_ms: int | None = None) -> dict[str, Any]:
        if risk_approved is not True:
            raise PermissionError("Simulação bloqueada: controles de risco não aprovados")
        required = ("position_id", "idempotency_key", "symbol", "side", "units", "stop_price", "target_price", "timestamp")
        if any(k not in intent for k in required):
            raise ValueError("Intenção incompleta")
        if intent["symbol"] not in {"WIN", "WDO"} or intent["side"] not in {"compra", "venda"}:
            raise ValueError("Símbolo ou lado inválido")
        if not isinstance(intent["units"], int) or isinstance(intent["units"], bool) or intent["units"] <= 0:
            raise ValueError("Quantidade inválida")
        for key in ("stop_price", "target_price"):
            value = intent[key]
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{key} inválido")
        requested_time = self._parse_timestamp(intent["timestamp"])
        with self._lock:
            key = intent["idempotency_key"]
            if not isinstance(key, str) or not key or key in self._seen_keys:
                raise ValueError("Chave idempotente ausente ou duplicada")
            pos_id = intent["position_id"]
            if not isinstance(pos_id, str) or not pos_id.strip():
                raise ValueError("position_id inválido")
            if pos_id in self._positions or any(c.get("position_id") == pos_id for c in self._closed):
                raise ValueError("Posição já existe")
            tick = self._ticks.get(intent["symbol"])
            if tick is None:
                raise RuntimeError("Sem tick simulado para o contrato")
            entry = tick["price"]
            tick_time = self._parse_timestamp(tick["timestamp"])
            if requested_time < tick_time:
                raise ValueError("Timestamp da intenção anterior ao tick de entrada")
            if max_tick_age_ms is not None:
                age_ms = (requested_time - tick_time).total_seconds() * 1000
                if age_ms > max_tick_age_ms:
                    raise ValueError(f"Tick de entrada desatualizado ({age_ms:.0f} ms > {max_tick_age_ms} ms)")
            stop, target = float(intent["stop_price"]), float(intent["target_price"])
            if intent["side"] == "compra" and not stop < entry < target:
                raise ValueError("Compra exige stop < preço de entrada < alvo")
            if intent["side"] == "venda" and not target < entry < stop:
                raise ValueError("Venda exige alvo < preço de entrada < stop")
            raw_entry_cost = intent.get("entry_cost", 0.0)
            raw_exit_cost = intent.get("exit_cost", 0.0)
            if not isinstance(raw_entry_cost, (int, float)) or isinstance(raw_entry_cost, bool) or not math.isfinite(raw_entry_cost) or raw_entry_cost < 0:
                raise ValueError("Custo de entrada inválido")
            if not isinstance(raw_exit_cost, (int, float)) or isinstance(raw_exit_cost, bool) or not math.isfinite(raw_exit_cost) or raw_exit_cost < 0:
                raise ValueError("Custo de saída inválido")
            pos = PaperPosition(
                position_id=pos_id, symbol=intent["symbol"], side=intent["side"],
                units=intent["units"], entry_price=entry, stop_price=stop, target_price=target,
                opened_at=tick["timestamp"], entry_cost=float(raw_entry_cost),
                exit_cost=float(raw_exit_cost),
            )
            self._positions[pos.position_id] = pos
            self._seen_keys.add(key)
            self._persist()
            return {**asdict(pos), "mode": "PAPER", "orders_enabled": False}

    def close_position(self, position_id: str, price: float, timestamp: str, exit_cost: float = 0.0, close_reason: str = "manual") -> dict[str, Any]:
        if not isinstance(price, (int, float)) or isinstance(price, bool) or not math.isfinite(price) or price <= 0:
            raise ValueError("Preço de saída inválido")
        if not isinstance(exit_cost, (int, float)) or isinstance(exit_cost, bool) or not math.isfinite(exit_cost) or exit_cost < 0:
            raise ValueError("Custo de saída inválido")
        close_time = self._parse_timestamp(timestamp)
        with self._lock:
            pos = self._positions.get(position_id)
            if pos is None:
                raise KeyError("Posição simulada não encontrada")
            if close_time < self._parse_timestamp(pos.opened_at):
                raise ValueError("Timestamp de fechamento anterior à abertura")
            self._positions.pop(position_id)
            direction = 1 if pos.side == "compra" else -1
            gross = (price - pos.entry_price) * direction * pos.units
            net = gross - pos.entry_cost - float(exit_cost)
            closed = {**asdict(pos), "exit_price": float(price), "closed_at": timestamp,
                      "exit_cost": float(exit_cost), "gross_pnl": gross, "net_pnl": net,
                      "close_reason": close_reason, "mode": "PAPER", "orders_enabled": False}
            self._closed.append(closed)
            self._persist()
            return dict(closed)

    def session_stats(self, reference_timestamp: str) -> dict[str, int]:
        """Contadores derivados do ESTADO DO SERVIDOR (não do que o cliente declara)."""
        ref_day = self._parse_timestamp(reference_timestamp).astimezone(SAO_PAULO).date()
        with self._lock:
            opened_today = 0
            opened_timestamps = [p.opened_at for p in self._positions.values()] + [c["opened_at"] for c in self._closed]
            for ts in opened_timestamps:
                if self._parse_timestamp(ts).astimezone(SAO_PAULO).date() == ref_day:
                    opened_today += 1
            streak = 0
            for closed in reversed(self._closed):
                if closed["net_pnl"] <= 0:
                    streak += 1
                else:
                    break
            return {"trades_today": opened_today, "consecutive_losses": streak}

    def net_positions(self) -> dict[str, int]:
        """Retorna posição líquida simulada por contrato (+compra, -venda)."""
        with self._lock:
            net: dict[str, int] = {"WIN": 0, "WDO": 0}
            for pos in self._positions.values():
                sign = 1 if pos.side == "compra" else -1
                net[pos.symbol] = net.get(pos.symbol, 0) + sign * int(pos.units)
            return net

    def reconcile_positions(self, expected_net_positions: dict[str, int]) -> dict[str, Any]:
        """Reconciliação fail-closed de posições simuladas (Estágio 4 do Manifesto)."""
        if not isinstance(expected_net_positions, dict):
            raise ValueError("expected_net_positions deve ser um dicionário")
        actual = self.net_positions()
        symbols = sorted(set(actual.keys()) | {str(k).upper() for k in expected_net_positions.keys()})
        mismatches: dict[str, dict[str, int]] = {}
        for sym in symbols:
            exp_val = int(expected_net_positions.get(sym, expected_net_positions.get(sym.lower(), 0)))
            act_val = int(actual.get(sym, 0))
            if act_val != exp_val:
                mismatches[sym] = {"simulated": act_val, "expected": exp_val, "diff": act_val - exp_val}
        reconciled = not mismatches
        return {
            "reconciled": reconciled,
            "decision": "AGUARDAR",
            "simulated_positions": actual,
            "mismatches": mismatches,
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"mode": "PAPER", "ticks": {k: dict(v) for k, v in self._ticks.items()},
                    "open_positions": [asdict(v) for v in self._positions.values()],
                    "closed_positions": len(self._closed), "orders_enabled": False,
                    "state_persisted": self._state_path is not None,
                    "live_broker_connected": False}
