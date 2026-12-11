"""Testes de integridade temporal, financeira e atômica do forward_journal (Ciclo 31)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from prumo_engine import forward_journal, storage


def test_auto_resolve_handles_brt_vs_utc_stop_gap_and_slippage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    rec = forward_journal.record_forward_decision({
        "decision_id": "fj-tz-1",
        "symbol": "WIN",
        "side": "compra",
        "strategy_id": "test_strat",
        "entry_price_ref": 130000.0,
        "stop_price": 129900.0,
        "target_price": 130200.0,
        "expected_cost": 0.60,
        "expected_slippage_pts": 5.0,
        "decision": "CANDIDATO_A_ENTRADA",
    })
    # Fixa created_at em 13:00:00+00:00 (= 10:00:00-03:00 BRT)
    with storage.connect() as db:
        db.execute("UPDATE forward_journal SET created_at = ? WHERE decision_id = ?", ("2026-12-11T13:00:00+00:00", rec["decision_id"]))

    bars = [
        # Barra anterior (09:55 BRT = 12:55 UTC): deve ser ignorada (zero look-ahead)
        {"timestamp": "2026-12-11T09:55:00-03:00", "open": 130000.0, "high": 130500.0, "low": 129500.0, "close": 130000.0},
        # Barra posterior (10:05 BRT = 13:05 UTC): abertura já rompe o stop com gap em 129850 -> stop_gap!
        {"timestamp": "2026-12-11T10:05:00-03:00", "open": 129850.0, "high": 130050.0, "low": 129800.0, "close": 129900.0},
    ]
    res = forward_journal.auto_resolve_from_bars(bars, "WIN")
    assert res["resolved"] == 1
    assert res["orders_enabled"] is False
    assert res["details"][0]["outcome"] == "stop_gap"

    listed = forward_journal.list_forward_decisions("WIN", "RESOLVED")
    item = listed["items"][0]
    # Entrada efetiva: 130000 + 5 = 130005; saída efetiva (gap 129850 - 5 slip) = 129845 -> -160 pts * R$0.20 - R$0.60 = -R$32.60
    assert item["realized_entry"] == pytest.approx(130005.0)
    assert item["realized_exit"] == pytest.approx(129845.0)
    assert item["realized_net_pnl"] == pytest.approx(-32.60)


def test_capture_event_reactions_blocks_overnight_gap_leakage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    # Evento às 18:00 BRT: existe barra de 5m (18:05) e 15m (18:15), mas NÃO existe barra 60m no mesmo dia;
    # a barra de 09:00 do dia seguinte NÃO pode ser capturada como reação de 60 minutos!
    bars = [
        {"timestamp": "2026-12-10T18:00:00-03:00", "open": 130000.0, "high": 130050.0, "low": 129950.0, "close": 130000.0},
        {"timestamp": "2026-12-10T18:05:00-03:00", "open": 130000.0, "high": 130100.0, "low": 129980.0, "close": 130050.0},
        {"timestamp": "2026-12-10T18:15:00-03:00", "open": 130050.0, "high": 130150.0, "low": 130000.0, "close": 130100.0},
        {"timestamp": "2026-12-11T09:00:00-03:00", "open": 133000.0, "high": 133500.0, "low": 132800.0, "close": 133200.0},
    ]
    res = forward_journal.capture_event_reactions_from_bars(
        event_uid="copom-close-1",
        instrument="WIN",
        scheduled_at="2026-12-10T18:00:00-03:00",
        bars=bars,
    )
    assert res["recorded"] == 2
    assert {h["horizon_minutes"] for h in res["horizons"]} == {5, 15}
    assert res["orders_enabled"] is False


def test_atomic_backup_writes_verified_sha256_and_no_tmp_leftovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    forward_journal.initialize_journal_storage()
    bkp = forward_journal.backup_database()
    assert bkp["ok"] is True
    assert bkp["orders_enabled"] is False
    dest = Path(bkp["path"])
    sha_file = dest.with_suffix(".sqlite3.sha256")
    assert dest.is_file() and sha_file.is_file()
    actual_sha = hashlib.sha256(dest.read_bytes()).hexdigest()
    assert bkp["sha256"] == actual_sha
    assert sha_file.read_text(encoding="ascii").startswith(actual_sha)
    assert list(dest.parent.glob("*.tmp")) == []
