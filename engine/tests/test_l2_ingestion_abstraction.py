"""Testes da Camada Abstrata de Ingestão L2/Ticks (Ciclo 50 — Offline Replay, ProfitDLL e MT5 Read-Only)."""
from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from prumo_engine import feed_adapter, hardware_budget, l2_ingestion
from prumo_engine.tz import SAO_PAULO

FORBIDDEN_ROUTING_TOKENS = (
    "order_send",
    "order_check",
    "TRADE_ACTION_DEAL",
    "TRADE_ACTION_PENDING",
    "SendBuyOrder",
    "SendSellOrder",
    "SendOrder",
    "SendCancelOrder",
    "SendChangeOrder",
    "SendZeroPosition",
    "DLLInitializeLogin",
)


def test_ast_zero_order_routing_in_l2_ingestion_module() -> None:
    src_path = Path(l2_ingestion.__file__).resolve()
    src = src_path.read_text(encoding="utf-8")
    tree = ast.parse(src)

    # Verifica todos identificadores, atributos e literais string
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in FORBIDDEN_ROUTING_TOKENS:
            found.append(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_ROUTING_TOKENS:
            found.append(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for tok in FORBIDDEN_ROUTING_TOKENS:
                if tok in node.value:
                    found.append(tok)
    assert found == [], f"Símbolos proibidos de envio de ordens detectados em l2_ingestion.py: {found}"


def _build_synthetic_l2_events(symbol: str, n: int = 30) -> list[dict[str, Any]]:
    t0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=SAO_PAULO)
    tick_sz = 5.0 if symbol == "WIN" else 0.5
    base_px = 171000.0 if symbol == "WIN" else 5730.0
    events: list[dict[str, Any]] = []
    for i in range(n):
        ts = (t0 + timedelta(seconds=i)).isoformat()
        bid = base_px
        ask = base_px + tick_sz
        book = feed_adapter.BookSnapshot(
            symbol=symbol,
            timestamp=ts,
            bids=((bid, 350.0), (bid - tick_sz, 200.0)),
            asks=((ask, 90.0), (ask + tick_sz, 75.0)),
            source="offline_fixture",
        )
        tick = feed_adapter.TickEvent(
            symbol=symbol,
            price=ask,
            volume=12.0,
            timestamp=ts,
            bid=bid,
            ask=ask,
            source="offline_fixture",
        )
        events.append({"event_id": f"{symbol}|ev|{i}", "tick": tick, "book": book})
    return events


def test_offline_replay_provider_end_to_end_win_and_wdo_blocked(tmp_path: Path) -> None:
    guard = hardware_budget.WorkloadIsolationGuard(lock_file=tmp_path / "l2.lock")

    for sym, expected_costs_ok, expected_decision in (("WIN", True, "AGUARDAR"), ("WDO", False, "BLOQUEADO")):
        events = _build_synthetic_l2_events(sym, n=30)
        provider = l2_ingestion.OfflineReplayL2Provider(events=events)
        provider.connect()
        provider.subscribe(sym)
        assert provider.health()["read_only"] is True
        assert provider.health()["orders_enabled"] is False

        rep = l2_ingestion.run_l2_ingestion_pipeline(
            provider,
            symbol=sym,
            raw_root=tmp_path / f"raw_{sym}",
            parquet_root=tmp_path / f"pq_{sym}",
            real_market_data=False,
            workload_guard=guard,
        )
        assert rep["seed"] == 42
        assert rep["fail_closed"] is True
        assert rep["orders_enabled"] is False
        assert rep["entry_permitted"] is False
        assert rep["events_ingested"] == 30
        assert rep["costs_audit"]["validated"] is expected_costs_ok
        assert rep["l2_compaction"]["clean_sessions_count"] == 1
        assert rep["replay_summary"]["events_processed"] == 30
        assert rep["gate_decision"]["decision"] == expected_decision
        assert rep["gate_decision"]["entry_permitted"] is False
        assert rep["gate_decision"]["order_execution_enabled"] is False
        assert rep["hardware_budget"]["max_ram_gb"] == 2.5
        provider.disconnect()

    # Também valida streaming O(1) a partir de arquivo JSONL gravado em disco
    jsonl_files = list((tmp_path / "raw_WIN").rglob("*.jsonl"))
    assert len(jsonl_files) == 1
    file_provider = l2_ingestion.OfflineReplayL2Provider(jsonl_path=jsonl_files[0])
    file_provider.connect()
    streamed = list(file_provider.iter_events("WIN"))
    assert len(streamed) == 30
    assert streamed[0]["book"] is not None
    file_provider.disconnect()


def test_profitdll_and_mt5_providers_fail_closed_and_mt5_readonly_normalization() -> None:
    # 1. ProfitDLL sem DLL instalada falha fechado
    p_prov = l2_ingestion.ProfitDLLL2Provider(dll_path=None, symbol="WIN")
    p_conn = p_prov.connect()
    assert p_conn["connected"] is False
    assert p_conn["orders_enabled"] is False
    assert p_prov.health()["read_only"] is True

    # 2. MT5 sem módulo instalado falha fechado
    mt5_missing = l2_ingestion.MT5ReadOnlyL2Provider(mt5_module=None)
    # Se MetaTrader5 não estiver instalado no ambiente, connect() lança RuntimeError fail-closed
    try:
        import MetaTrader5  # noqa: F401
        mt5_installed = True
    except ImportError:
        mt5_installed = False
    if not mt5_installed:
        with pytest.raises(RuntimeError, match="fail-closed"):
            mt5_missing.connect()
        assert mt5_missing.health()["connected"] is False
        assert mt5_missing.health()["decision"] == "BLOQUEADO"
        assert mt5_missing.health()["orders_enabled"] is False

    # 3. MT5 com mock somente leitura normaliza ticks + book L2 sem qualquer roteamento de ordens
    t0_utc = datetime(2026, 12, 11, 13, 0, 0, tzinfo=timezone.utc)

    class _FakeReadOnlyMT5:
        COPY_TICKS_ALL = 7

        def __init__(self) -> None:
            self.book_released: list[str] = []
            self.shutdown_called = False

        def initialize(self, path: str | None = None) -> bool:
            return True

        def shutdown(self) -> None:
            self.shutdown_called = True

        def symbol_select(self, ticker: str, enable: bool) -> bool:
            return enable and ticker == "WIN$N"

        def market_book_add(self, ticker: str) -> bool:
            return True

        def market_book_release(self, ticker: str) -> bool:
            self.book_released.append(ticker)
            return True

        def market_book_get(self, ticker: str) -> list[dict[str, Any]]:
            return [
                {"type": 2, "price": 171000.0, "volume_real": 300.0},
                {"type": 1, "price": 171005.0, "volume_real": 100.0},
            ]

        def copy_ticks_range(self, ticker: str, dt_from: datetime, dt_to: datetime, flags: int) -> list[dict[str, Any]]:
            return [
                {
                    "time_msc": int((t0_utc + timedelta(seconds=i)).timestamp() * 1000),
                    "bid": 171000.0,
                    "ask": 171005.0,
                    "last": 171005.0,
                    "volume_real": 10.0,
                }
                for i in range(20)
            ]

    fake_mt5 = _FakeReadOnlyMT5()
    mt5_prov = l2_ingestion.MT5ReadOnlyL2Provider(mt5_module=fake_mt5)
    assert mt5_prov.connect()["connected"] is True
    assert mt5_prov.subscribe("WIN", broker_ticker="WIN$N")["subscribed"] is True
    events = list(mt5_prov.iter_events("WIN", utc_from=t0_utc, utc_to=t0_utc + timedelta(minutes=1)))
    assert len(events) == 20
    assert events[0]["tick"].symbol == "WIN"
    assert events[0]["tick"].price == 171005.0
    assert events[0]["book"] is not None
    assert events[0]["book"].best_bid == 171000.0
    assert events[0]["book"].best_ask == 171005.0

    mt5_prov.disconnect()
    assert fake_mt5.shutdown_called is True
    assert fake_mt5.book_released == ["WIN$N"]
    assert mt5_prov.health()["orders_enabled"] is False
