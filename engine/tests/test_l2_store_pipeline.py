"""Testes ponta-a-ponta do pipeline imutável L2/Tick -> Parquet Particionado -> Replay Determinístico."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from prumo_engine import feed_adapter, l2_store, replay_runner

BRT = timezone(timedelta(hours=-3))


def test_l2_store_records_callbacks_blocks_defective_session_and_replays_clean_parquet(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw_l2"
    pq_root = tmp_path / "pq_l2"

    registry = feed_adapter.ProfitDLLCallbackRegistry()
    recorder = l2_store.L2SessionRecorder(raw_root=raw_root, symbol="WIN")
    recorder.attach_to_callbacks(registry)

    # Pregão 1 (2026-12-10): LIMPO — 20 ticks compradores + book L2 saudável
    t_clean = datetime(2026, 12, 10, 10, 0, 0, tzinfo=BRT)
    for i in range(20):
        ts = (t_clean + timedelta(seconds=i)).isoformat()
        registry.emit_book(feed_adapter.BookSnapshot(
            symbol="WIN",
            timestamp=ts,
            bids=((130000.0 + i * 5.0, 350.0), (129995.0 + i * 5.0, 200.0)),
            asks=((130005.0 + i * 5.0, 60.0), (130010.0 + i * 5.0, 50.0)),
            source="profitdll_ro",
        ))
        registry.emit_tick(feed_adapter.TickEvent(
            symbol="WIN",
            price=130005.0 + i * 5.0,
            volume=20.0,
            timestamp=ts,
            bid=130000.0 + i * 5.0,
            ask=130005.0 + i * 5.0,
            source="profitdll_ro",
        ))

    # Pregão 2 (2026-12-11): DEFEITUOSO — book cruzado (bid >= ask) e lacuna de 120s -> DEVE SER BLOQUEADO!
    t_bad = datetime(2026, 12, 11, 10, 0, 0, tzinfo=BRT)
    for i in range(6):
        ts = (t_bad + timedelta(seconds=i * 60)).isoformat()  # lacuna de 60s > 30s
        registry.emit_book(feed_adapter.BookSnapshot(
            symbol="WIN",
            timestamp=ts,
            bids=((130020.0, 100.0),),
            asks=((130010.0, 100.0),),  # book cruzado!
            source="profitdll_ro",
        ))
        registry.emit_tick(feed_adapter.TickEvent(
            symbol="WIN", price=130015.0, volume=10.0, timestamp=ts, source="profitdll_ro"
        ))

    checksums = recorder.write_checksums()
    assert len(checksums) == 2

    # Compactação com gate de qualidade por pregão -> 2026-12-10 limpo, 2026-12-11 bloqueado
    manifest = l2_store.compact_l2_sessions_to_parquet(raw_root, pq_root, "WIN", max_book_gap_seconds=30.0)
    assert manifest["clean_sessions_count"] == 1
    assert manifest["blocked_sessions_count"] == 1
    assert manifest["clean_sessions"] == ["2026-12-10"]
    assert "2026-12-11" in manifest["blocked_sessions"]
    assert any("crossed_or_empty_book" in r for r in manifest["blocked_sessions"]["2026-12-11"])
    assert any("book_gap_exceeded" in r for r in manifest["blocked_sessions"]["2026-12-11"])
    assert manifest["orders_enabled"] is False

    # Tentativa de carregar o pregão defeituoso retorna vazio (fail-closed)
    assert l2_store.load_clean_l2_replay_events(pq_root, "WIN", session_day="2026-12-11") == []

    # Leitura do pregão limpo alimenta diretamente o replay determinístico de microestrutura
    replay_events = l2_store.load_clean_l2_replay_events(pq_root, "WIN")
    assert len(replay_events) == 20
    rep = replay_runner.run_deterministic_microstructure_replay(replay_events, symbol="WIN")
    assert rep["events_processed"] == 20
    assert rep["candidate_signals_count"] >= 1
    assert rep["decision"] == "AGUARDAR"
    assert rep["entry_permitted"] is False
    assert rep["orders_enabled"] is False


def test_l2_store_blocks_invalid_session_day_path_traversal_and_sql_injection(tmp_path: Path) -> None:
    import pytest

    raw_root = tmp_path / "raw_l2"
    pq_root = tmp_path / "pq_l2"
    recorder = l2_store.L2SessionRecorder(raw_root=raw_root, symbol="WIN")

    with pytest.raises(ValueError, match="Timestamp inválido"):
        recorder.record_tick(
            feed_adapter.TickEvent(
                symbol="WIN",
                price=130000.0,
                volume=5.0,
                timestamp="../../evilT10:00:00-03:00",
                source="malicious",
            )
        )

    t_clean = datetime(2026, 12, 10, 10, 0, 0, tzinfo=BRT)
    for i in range(6):
        ts = (t_clean + timedelta(seconds=i)).isoformat()
        recorder.record_book(
            feed_adapter.BookSnapshot(
                symbol="WIN",
                timestamp=ts,
                bids=((130000.0, 20.0),),
                asks=((130005.0, 20.0),),
                source="profitdll_ro",
            )
        )
        recorder.record_tick(
            feed_adapter.TickEvent(
                symbol="WIN", price=130005.0, volume=10.0, timestamp=ts, source="profitdll_ro"
            )
        )
    l2_store.compact_l2_sessions_to_parquet(raw_root, pq_root, "WIN")

    assert l2_store.load_clean_l2_replay_events(pq_root, "WIN", session_day="2026-12-10' OR '1'='1") == []
    assert len(l2_store.load_clean_l2_replay_events(pq_root, "WIN", session_day="2026-12-10")) == 6


def test_turnkey_l2_replay_audit_cli_win_and_wdo_fail_closed(tmp_path: Path) -> None:
    import importlib.util

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "run_l2_replay_audit_seed42.py"
    spec = importlib.util.spec_from_file_location("run_l2_replay_audit_seed42", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    for sym, expected_costs_validated in (("WIN", True), ("WDO", False)):
        raw_root = tmp_path / sym / "raw"
        pq_root = tmp_path / sym / "parquet"
        mod._generate_synthetic_self_test_sessions(raw_root, sym, n_events=60)
        rep = mod.run_l2_replay_audit(
            symbol=sym,
            broker="inter",
            raw_root=raw_root,
            parquet_root=pq_root,
            real_market_data=False,
        )
        assert rep["seed"] == 42
        assert rep["fail_closed"] is True
        assert rep["orders_enabled"] is False
        assert rep["entry_permitted"] is False
        assert rep["costs_audit"]["validated"] is expected_costs_validated
        assert rep["l2_compaction"]["clean_sessions_count"] == 1
        assert rep["l2_compaction"]["blocked_sessions_count"] == 1
        assert rep["replay_summary"]["events_processed"] == 60
        expected_decision = "BLOQUEADO" if sym == "WDO" else "AGUARDAR"
        assert rep["gate_decision"]["decision"] == expected_decision
        assert rep["gate_decision"]["entry_permitted"] is False
        assert rep["gate_decision"]["order_execution_enabled"] is False
        if sym == "WDO":
            assert any("Custos específicos do contrato não validados" in b for b in rep["gate_decision"]["blockers"])
