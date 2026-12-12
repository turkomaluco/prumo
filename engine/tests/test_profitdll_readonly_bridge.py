"""Testes do conector ProfitDLL somente leitura (guarda AST anti-roteamento + pipeline L2 completo)."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from prumo_engine import l2_store, profitdll_readonly, replay_runner

BRT = timezone(timedelta(hours=-3))


class _FakeReadOnlyProfitDLL:
    """Mock determinístico de ProfitDLL expondo somente funções de market data."""

    def __init__(self) -> None:
        self.initialized = False
        self.finalized = False
        self.subscribed_tickers: list[str] = []
        self.subscribed_books: list[str] = []
        self.history_requests: list[tuple[str, str, str]] = []

    def DLLInitializeMarketLogin(self, key: Any, user: Any, pwd: Any) -> int:
        assert key.value and user.value and pwd.value
        self.initialized = True
        return 0

    def SubscribeTicker(self, ticker: Any, exchange: Any) -> int:
        self.subscribed_tickers.append(str(ticker.value))
        return 0

    def SubscribeOfferBook(self, ticker: Any, exchange: Any) -> int:
        self.subscribed_books.append(str(ticker.value))
        return 0

    def GetHistoryTrades(self, ticker: Any, exchange: Any, start_str: Any, end_str: Any) -> int:
        self.history_requests.append((str(ticker.value), str(start_str.value), str(end_str.value)))
        return 0

    def DLLFinalize(self) -> int:
        self.finalized = True
        return 0


def test_profitdll_readonly_ast_has_zero_order_routing_functions() -> None:
    """Safety Invariant: o módulo ProfitDLL somente leitura nunca pode definir nem chamar funções de envio de ordens."""
    src_path = Path(profitdll_readonly.__file__)
    tree = ast.parse(src_path.read_text(encoding="utf-8"))

    forbidden = set(profitdll_readonly.FORBIDDEN_ROUTING_SUBSTRINGS)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert node.name not in forbidden, f"Função proibida de roteamento encontrada: {node.name}"
        elif isinstance(node, ast.Attribute):
            assert node.attr not in forbidden, f"Acesso proibido a atributo de roteamento: {node.attr}"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in forbidden, f"Chamada proibida de roteamento: {node.func.id}"


def test_profitdll_readonly_fails_closed_when_dll_missing_or_empty_credentials(tmp_path: Path) -> None:
    bridge = profitdll_readonly.ProfitDLLReadOnlyBridge(
        dll_path=tmp_path / "nonexistent_ProfitDLL.dll",
        symbol="WIN",
    )
    st = bridge.connect_market_data_only(activation_key="k", user="u", password="p")
    assert st["connected"] is False
    assert st["read_only"] is True
    assert st["order_routing_supported"] is False
    assert st["decision"] == "AGUARDAR"
    assert st["entry_permitted"] is False
    assert st["orders_enabled"] is False
    assert st["fail_closed"] is True
    # Nenhuma credencial pode vazar no status
    assert "k" not in str(st.get("last_error", ""))

    dummy_dll = tmp_path / "ProfitDLL.dll"
    dummy_dll.write_bytes(b"fake")
    bridge2 = profitdll_readonly.ProfitDLLReadOnlyBridge(
        dll_path=dummy_dll,
        symbol="WIN",
        dll_loader=lambda _p: _FakeReadOnlyProfitDLL(),
    )
    st2 = bridge2.connect_market_data_only(activation_key="", user="", password="")
    assert st2["connected"] is False
    assert st2["orders_enabled"] is False


def test_profitdll_readonly_full_l2_pipeline_guardians_parquet_and_replay(tmp_path: Path) -> None:
    dummy_dll = tmp_path / "ProfitDLL.dll"
    dummy_dll.write_bytes(b"mock-dll")
    fake_dll = _FakeReadOnlyProfitDLL()
    raw_root = tmp_path / "l2_raw"
    pq_root = tmp_path / "l2_parquet"

    bridge = profitdll_readonly.ProfitDLLReadOnlyBridge(
        dll_path=dummy_dll,
        symbol="WIN",
        raw_l2_root=raw_root,
        dll_loader=lambda _p: fake_dll,
    )
    st = bridge.connect_market_data_only(activation_key="SECRET_KEY", user="SECRET_USER", password="SECRET_PASS")
    assert st["connected"] is True
    assert fake_dll.initialized is True
    assert "SECRET_" not in str(st)

    sub = bridge.subscribe_contract("WINZ26")
    assert "WINZ26" in sub["subscribed_tickers"]
    assert fake_dll.subscribed_tickers == ["WINZ26"]
    assert fake_dll.subscribed_books == ["WINZ26"]

    # Histórico intradiário curto (<= 24h) via GetHistoryTrades somente leitura; janelas > 24h bloqueadas (8 GB RAM)
    hist_ok = bridge.request_short_history_trades(
        "WINZ26",
        start_brt=datetime(2026, 12, 10, 9, 0, 0, tzinfo=BRT),
        end_brt=datetime(2026, 12, 10, 12, 0, 0, tzinfo=BRT),
    )
    assert hist_ok["requested"] is True and hist_ok["read_only"] is True and hist_ok["orders_enabled"] is False
    assert len(fake_dll.history_requests) == 1

    with pytest.raises(ValueError, match="8 GB RAM"):
        bridge.request_short_history_trades(
            "WINZ26",
            start_brt=datetime(2026, 12, 8, 9, 0, 0, tzinfo=BRT),
            end_brt=datetime(2026, 12, 10, 12, 0, 0, tzinfo=BRT),
        )

    t0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=BRT)
    last_book_res: dict[str, Any] = {}
    for i in range(20):
        now_dt = t0 + timedelta(seconds=i)
        ts = now_dt.isoformat()
        tr_res = bridge.ingest_raw_trade(
            event_id=f"tr-{i}",
            price=171005.0,
            volume=12.0,
            timestamp_iso=ts,
            bid=171000.0,
            ask=171005.0,
            local_now=now_dt,
        )
        assert tr_res["accepted"] is True
        assert tr_res["orders_enabled"] is False

        last_book_res = bridge.ingest_raw_book(
            event_id=f"bk-{i}",
            bids=((171000.0, 350.0), (170995.0, 200.0)),
            asks=((171005.0, 70.0), (171010.0, 60.0)),
            timestamp_iso=ts,
            local_now=now_dt,
        )
        assert last_book_res["accepted"] is True
        assert last_book_res["decision"] == "AGUARDAR"
        assert last_book_res["orders_enabled"] is False

    # OBI e OFI calculados corretamente
    assert last_book_res["microstructure"]["book"]["obi_depth"] > 0.5
    assert last_book_res["microstructure"]["flow"]["ofi"] > 0.5

    # Duplicata pós-reconexão bloqueada pelo ReconnectManager
    dup = bridge.ingest_raw_trade(
        event_id="tr-0",
        price=171005.0,
        volume=12.0,
        timestamp_iso=t0.isoformat(),
        local_now=t0,
    )
    assert dup["accepted"] is False and dup["reason"] == "duplicate_event"

    # Clock skew (> 1000 ms) bloqueado pelo ClockSyncGuard
    skewed = bridge.ingest_raw_trade(
        event_id="tr-skew",
        price=171005.0,
        volume=12.0,
        timestamp_iso=(t0 + timedelta(seconds=60)).isoformat(),
        local_now=t0,
    )
    assert skewed["accepted"] is False and skewed["reason"] == "clock_skew_or_invalid_timestamp"

    disc = bridge.disconnect()
    assert disc["connected"] is False
    assert fake_dll.finalized is True
    assert len(disc["l2_checksums_written"]) == 1
    assert disc["events_blocked_dedup"] == 1
    assert disc["events_blocked_clock"] == 1

    # Compactação em Parquet ZSTD + Replay determinístico ponta-a-ponta
    manifest = l2_store.compact_l2_sessions_to_parquet(raw_root, pq_root, "WIN")
    assert manifest["clean_sessions_count"] == 1
    events = l2_store.load_clean_l2_replay_events(pq_root, "WIN")
    assert len(events) == 20
    rep = replay_runner.run_deterministic_microstructure_replay(events, symbol="WIN")
    assert rep["events_processed"] == 20
    assert rep["decision"] == "AGUARDAR"
    assert rep["orders_enabled"] is False
    assert rep["entry_permitted"] is False
