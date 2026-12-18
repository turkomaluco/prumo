"""Testes de coleta e ingestão somente leitura de Ticks e Livro L2 (DOM) no MT5 (Rico-PRD)."""
from __future__ import annotations

import ast
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import pytest

from prumo_engine import mt5_parquet_ingest, mt5_win_diagnostic, research_ledger

REPO_ROOT = Path(__file__).resolve().parents[2]
REPO_CONFIG = REPO_ROOT / "config"


def _write_ticks_pq(path: Path, rows: list[tuple[Any, ...]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET memory_limit='256MB'")
        con.execute("SET threads=1")
        con.execute(
            """
            CREATE TABLE t (
                time BIGINT,
                time_msc BIGINT,
                bid DOUBLE,
                ask DOUBLE,
                last DOUBLE,
                volume DOUBLE,
                volume_real DOUBLE,
                flags INTEGER
            )
            """
        )
        if rows:
            con.executemany("INSERT INTO t VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        pq_esc = path.as_posix().replace("'", "''")
        con.execute(f"COPY t TO '{pq_esc}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    finally:
        con.close()
    return path


def _write_dom_pq(path: Path, rows: list[tuple[Any, ...]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET memory_limit='256MB'")
        con.execute("SET threads=1")
        con.execute(
            """
            CREATE TABLE d (
                snapshot_id INTEGER,
                captured_at_utc VARCHAR,
                mt5_symbol VARCHAR,
                side VARCHAR,
                level INTEGER,
                price DOUBLE,
                volume DOUBLE,
                volume_real DOUBLE
            )
            """
        )
        if rows:
            con.executemany("INSERT INTO d VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        pq_esc = path.as_posix().replace("'", "''")
        con.execute(f"COPY d TO '{pq_esc}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    finally:
        con.close()
    return path


def _sample_clean_win_ticks(day_iso: str = "2026-12-15") -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    t0 = datetime.fromisoformat(f"{day_iso}T10:00:00-03:00")
    for k in range(10):
        dt_utc = (t0 + timedelta(seconds=k * 5)).astimezone(timezone.utc)
        t_sec = int(dt_utc.timestamp())
        t_msc = int(dt_utc.timestamp() * 1000)
        bid = 162_700.0 + (k * 5.0)
        ask = bid + 5.0
        last = ask if (k % 2 == 0) else bid
        flags = 32 if (k % 2 == 0) else 64  # BUY / SELL aggressor flags
        rows.append((t_sec, t_msc, bid, ask, last, 5.0, 5.0, flags))
    return rows


def _sample_clean_dom_rows(symbol: str = "WINZ26", best_bid: float = 162_700.0, tick: float = 5.0) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for sid in (1, 2):
        ts = f"2026-12-15T13:00:0{sid}+00:00"
        for lvl in range(1, 4):
            rows.append((sid, ts, symbol, "BID", lvl, best_bid - (lvl - 1) * tick, 20.0 * lvl, 20.0 * lvl))
            rows.append((sid, ts, symbol, "ASK", lvl, best_bid + lvl * tick, 10.0 * lvl, 10.0 * lvl))
    return rows


def test_ast_readonly_guard_on_mt5_ticks_dom_exporter_and_ingest() -> None:
    forbidden = {"order_send", "order_check", "order_calc_margin", "SendBuyOrder", "SendSellOrder"}
    targets = [
        REPO_ROOT / "tools" / "export_mt5_ticks_dom.py",
        REPO_ROOT / "tools" / "export_mt5_parquets.py",
        REPO_ROOT / "engine" / "prumo_engine" / "mt5_parquet_ingest.py",
        REPO_ROOT / "engine" / "prumo_engine" / "mt5_win_diagnostic.py",
        REPO_ROOT / "scripts" / "diagnose_mt5_win_ticks_dom_seed42.py",
    ]
    for src in targets:
        assert src.is_file()
        tree = ast.parse(src.read_text(encoding="utf-8"), filename=str(src))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in forbidden, f"Roteamento proibido em {src.name}: {node.attr}"
            elif isinstance(node, ast.Name):
                assert node.id not in forbidden, f"Roteamento proibido em {src.name}: {node.id}"


def test_mt5_ticks_parquet_ingestion_valid_and_fail_closed_cases(tmp_path: Path) -> None:
    # 1. Ticks limpos WINZ26
    pq_ok = _write_ticks_pq(tmp_path / "WINZ26_ticks.parquet", _sample_clean_win_ticks())
    ticks, man = mt5_parquet_ingest.load_and_audit_mt5_ticks_parquet(pq_ok, source_timezone="UTC")
    assert man["integrity_ok"] is True
    assert man["decision"] == "AGUARDAR"
    assert man["valid_ticks_count"] == 10
    assert man["spread_pts_median"] == 5.0
    assert man["spread_ticks_median"] == 1.0
    assert man["orders_enabled"] is False
    assert man["entry_permitted"] is False
    assert len(ticks) == 10

    # 2. Fail-closed: arquivo vazio
    pq_empty = _write_ticks_pq(tmp_path / "WINZ26_empty_ticks.parquet", [])
    ticks_e, man_e = mt5_parquet_ingest.load_and_audit_mt5_ticks_parquet(pq_empty)
    assert ticks_e == []
    assert man_e["integrity_ok"] is False
    assert man_e["decision"] == "BLOQUEADO"
    assert "arquivo_ticks_vazio" in man_e["fail_closed_reasons"]

    # 3. Fail-closed: quote cruzado (ask < bid) + fora de ordem
    bad_rows = _sample_clean_win_ticks()
    bad_rows[2], bad_rows[3] = bad_rows[3], bad_rows[2]  # fora de ordem
    t_s, t_m, bid, _ask, last, v, vr, fl = bad_rows[5]
    bad_rows[5] = (t_s, t_m, bid, bid - 10.0, last, v, vr, fl)  # ask < bid
    pq_bad = _write_ticks_pq(tmp_path / "WING27_bad_ticks.parquet", bad_rows)
    _, man_bad = mt5_parquet_ingest.load_and_audit_mt5_ticks_parquet(pq_bad, source_timezone="UTC")
    assert man_bad["integrity_ok"] is False
    assert man_bad["decision"] == "BLOQUEADO"
    assert man_bad["crossed_quote_count"] == 1
    assert man_bad["out_of_order_count"] >= 1


def test_mt5_dom_parquet_ingestion_valid_and_fail_closed_cases(tmp_path: Path) -> None:
    # 1. DOM limpo com 3 níveis em cada lado (BID > ASK em volume -> OBI positivo)
    pq_ok = _write_dom_pq(tmp_path / "WINZ26_dom.parquet", _sample_clean_dom_rows("WINZ26", 162_700.0, 5.0))
    snaps, man = mt5_parquet_ingest.load_and_audit_mt5_dom_parquet(pq_ok, min_depth_levels=3)
    assert man["integrity_ok"] is True
    assert man["dom_available"] is True
    assert man["valid_snapshots_count"] == 2
    assert man["spread_pts_median"] == 5.0
    assert man["spread_ticks_median"] == 1.0
    assert man["obi_l1_mean"] > 0.0
    assert man["obi_depth_mean"] > 0.0
    assert man["decision"] == "AGUARDAR"
    assert man["orders_enabled"] is False
    assert len(snaps) == 2

    # 2. Fail-closed: DOM vazio
    pq_empty = _write_dom_pq(tmp_path / "WINZ26_empty_dom.parquet", [])
    _, man_e = mt5_parquet_ingest.load_and_audit_mt5_dom_parquet(pq_empty)
    assert man_e["integrity_ok"] is False
    assert man_e["dom_available"] is False
    assert man_e["decision"] == "BLOQUEADO"

    # 3. Fail-closed: livro unilateral (sem ASK)
    one_side = [r for r in _sample_clean_dom_rows("WINZ26") if r[3] == "BID"]
    pq_one = _write_dom_pq(tmp_path / "WINZ26_oneside_dom.parquet", one_side)
    _, man_one = mt5_parquet_ingest.load_and_audit_mt5_dom_parquet(pq_one)
    assert man_one["integrity_ok"] is False
    assert man_one["one_sided_count"] == 2
    assert man_one["decision"] == "BLOQUEADO"

    # 4. Fail-closed: livro cruzado (best_bid >= best_ask)
    crossed = [
        (1, "2026-12-15T13:00:01+00:00", "WINZ26", "BID", 1, 162_710.0, 20.0, 20.0),
        (1, "2026-12-15T13:00:01+00:00", "WINZ26", "ASK", 1, 162_705.0, 15.0, 15.0),
    ]
    pq_cross = _write_dom_pq(tmp_path / "WINZ26_crossed_dom.parquet", crossed)
    _, man_cross = mt5_parquet_ingest.load_and_audit_mt5_dom_parquet(pq_cross)
    assert man_cross["integrity_ok"] is False
    assert man_cross["crossed_count"] == 1
    assert man_cross["decision"] == "BLOQUEADO"

    # 5. Fail-closed: profundidade insuficiente
    shallow = [
        (1, "2026-12-15T13:00:01+00:00", "WINZ26", "BID", 1, 162_700.0, 20.0, 20.0),
        (1, "2026-12-15T13:00:01+00:00", "WINZ26", "ASK", 1, 162_705.0, 15.0, 15.0),
    ]
    pq_sh = _write_dom_pq(tmp_path / "WINZ26_shallow_dom.parquet", shallow)
    _, man_sh = mt5_parquet_ingest.load_and_audit_mt5_dom_parquet(pq_sh, min_depth_levels=3)
    assert man_sh["integrity_ok"] is False
    assert man_sh["shallow_count"] == 1
    assert man_sh["decision"] == "BLOQUEADO"


def test_mt5_ticks_dom_directory_fail_closed_and_wdo_blocked(tmp_path: Path) -> None:
    # 1. Diretório ausente e diretório vazio -> fail-closed
    res_miss = mt5_parquet_ingest.ingest_mt5_ticks_dom_directory(tmp_path / "inexistente", config_dir=REPO_CONFIG)
    assert res_miss["status"] == "MISSING_DIRECTORY"
    assert res_miss["data_gate_decision"] == "BLOQUEADO"
    assert res_miss["decision"] == "AGUARDAR"
    assert res_miss["orders_enabled"] is False

    empty_dir = tmp_path / "empty_td"
    empty_dir.mkdir()
    res_empty = mt5_parquet_ingest.ingest_mt5_ticks_dom_directory(empty_dir, config_dir=REPO_CONFIG)
    assert res_empty["status"] == "EMPTY_DIRECTORY"
    assert res_empty["data_gate_decision"] == "BLOQUEADO"

    # 2. Apenas ticks WIN sem DOM -> bloqueia fail-closed por ausência de livro L2
    only_ticks = tmp_path / "only_ticks"
    _write_ticks_pq(only_ticks / "WINZ26_ticks.parquet", _sample_clean_win_ticks())
    res_partial = mt5_parquet_ingest.ingest_mt5_ticks_dom_directory(only_ticks, config_dir=REPO_CONFIG, source_timezone="UTC")
    assert res_partial["status"] == "PARTIAL_FAIL_CLOSED"
    assert res_partial["win_ticks_ready"] is True
    assert res_partial["win_dom_ready"] is False
    assert res_partial["data_gate_decision"] == "BLOQUEADO"

    # 3. WIN limpo + WDO limpo -> WIN liberado para pesquisa (AGUARDAR) e WDO obrigatoriamente BLOQUEADO
    full_dir = tmp_path / "full_td"
    _write_ticks_pq(full_dir / "WINZ26_ticks.parquet", _sample_clean_win_ticks())
    _write_dom_pq(full_dir / "WINZ26_dom.parquet", _sample_clean_dom_rows("WINZ26", 162_700.0, 5.0))
    _write_ticks_pq(full_dir / "WDOF27_ticks.parquet", _sample_clean_win_ticks())
    _write_dom_pq(full_dir / "WDOF27_dom.parquet", _sample_clean_dom_rows("WDOF27", 5800.0, 0.5))

    res_full = mt5_parquet_ingest.ingest_mt5_ticks_dom_directory(full_dir, config_dir=REPO_CONFIG, source_timezone="UTC")
    assert res_full["integrity_ok"] is True
    assert res_full["wdo_blocked"] is True
    assert res_full["wdo_readiness"]["wdo_decision"] == "MANTER_BLOQUEADO"
    assert res_full["orders_enabled"] is False
    assert res_full["entry_permitted"] is False

    wdo_t = next(m for m in res_full["ticks_files_audited"] if m["mt5_symbol"] == "WDOF27")
    wdo_d = next(m for m in res_full["dom_files_audited"] if m["mt5_symbol"] == "WDOF27")
    assert wdo_t["contract_cost_blocked"] is True and wdo_t["decision"] == "BLOQUEADO"
    assert wdo_d["contract_cost_blocked"] is True and wdo_d["decision"] == "BLOQUEADO"
    assert "wdo_costs_validated_false" in wdo_t["fail_closed_reasons"]
    assert "wdo_costs_validated_false" in wdo_d["fail_closed_reasons"]


def test_export_mt5_ticks_dom_mock_fail_closed_and_book_release_guaranteed(tmp_path: Path) -> None:
    """Valida que o coletor libera market_book_release() sempre e nunca fabrica Parquets vazios."""
    script_path = REPO_ROOT / "tools" / "export_mt5_ticks_dom.py"
    spec = importlib.util.spec_from_file_location("export_mt5_ticks_dom", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    released: list[str] = []
    shutdown_called = {"v": False}

    class _FakeAcc:
        server = "Rico-PRD-MOCK"

    class _FakeMT5:
        COPY_TICKS_ALL = 7

        def initialize(self) -> bool:
            return True

        def shutdown(self) -> None:
            shutdown_called["v"] = True

        def account_info(self) -> Any:
            return _FakeAcc()

        def symbol_select(self, sym: str, enable: bool) -> bool:
            return True

        def copy_ticks_range(self, sym: str, t0: Any, t1: Any, flags: int) -> Any:
            return ()

        def copy_ticks_from(self, sym: str, t0: Any, count: int, flags: int) -> Any:
            return ()

        def market_book_add(self, sym: str) -> bool:
            return True

        def market_book_get(self, sym: str) -> Any:
            return ()  # Simula fora de pregão / DOM vazio

        def market_book_release(self, sym: str) -> bool:
            released.append(sym)
            return True

        def last_error(self) -> tuple[int, str]:
            return (1, "No data")

    out_dir = tmp_path / "ticks_dom"
    res = mod.export_mt5_ticks_and_dom(
        symbols=("WINZ26", "WDOF27"),
        out_dir=out_dir,
        dom_snapshots=2,
        dom_interval_ms=0,
        mt5_module=_FakeMT5(),
    )
    assert shutdown_called["v"] is True
    assert released == ["WINZ26", "WDOF27"]
    assert res["any_ticks_captured"] is False
    assert res["any_dom_captured"] is False
    assert res["decision"] == "BLOQUEADO"
    assert res["orders_enabled"] is False
    assert res["wdo_costs_validated"] is False
    assert list(out_dir.glob("*.parquet")) == []
    assert (out_dir / "capture_manifest.json").is_file()
    saved = json.loads((out_dir / "capture_manifest.json").read_text(encoding="utf-8"))
    assert saved["decision"] == "BLOQUEADO"
    assert saved["symbols"]["WDOF27"]["wdo_cost_blocked"] is True


def test_research_ledger_cumulative_override_strictly_monotonic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Garante que `record_trial` persiste `cumulative_n_trials_override` sem nunca reduzir a contagem."""
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "ledger_mono"))
    research_ledger.initialize_research_ledger_storage()
    research_ledger.register_hypothesis({
        "hypothesis_id": "HYP-WIN-MONO-001-v1",
        "symbol": "WIN",
        "signal_family": "monotonic_audit_test",
        "timeframe": "M5",
        "economic_rationale": "Teste de monotonicidade cumulativa do Trial Ledger v3.1 sem subcontagem.",
        "expected_horizon_bars": 5,
        "pre_cost_edge_claim": "Controle de contagem cumulativa global de trials.",
        "cost_profile_broker": "inter",
        "dataset_sha256": "a" * 64,
        "seed": 42,
        "parameter_bounds": {"k": [1, 2]},
    })

    t1 = research_ledger.record_trial({
        "hypothesis_id": "HYP-WIN-MONO-001-v1",
        "symbol": "WIN",
        "costs_validated": True,
        "gross_pnl_brl": -10.0,
        "total_fees_brl": 2.0,
        "net_pnl_brl": -12.0,
        "trades_count": 5,
        "oos_sample_n": 5,
        "cumulative_n_trials_override": 80,
    })
    assert t1["cumulative_n_trials"] == 80

    # Tentativa de reduzir override para 10 é bloqueada (permanece estritamente crescente: 81)
    t2 = research_ledger.record_trial({
        "hypothesis_id": "HYP-WIN-MONO-001-v1",
        "symbol": "WIN",
        "costs_validated": True,
        "gross_pnl_brl": -5.0,
        "total_fees_brl": 2.0,
        "net_pnl_brl": -7.0,
        "trades_count": 5,
        "oos_sample_n": 5,
        "cumulative_n_trials_override": 10,
    })
    assert t2["cumulative_n_trials"] == 81
    assert research_ledger.verify_ledger_chain()["valid"] is True


def test_mt5_win_diagnostic_hourly_profile_and_microstructure_bridge(tmp_path: Path) -> None:
    """Valida diagnóstico horário M5, ponte ticks/DOM -> RollingMicrostructureEngine e veto WDO."""
    # 1. Perfil horário M5
    sample_m5 = [
        {
            "timestamp": "2026-12-15T10:05:00-03:00",
            "open": 162_700.0,
            "high": 162_820.0,
            "low": 162_680.0,
            "close": 162_790.0,
            "volume": 30_000.0,
            "tick_volume": 10_000.0,
            "spread_raw": 5.0,
            "session_blocked": False,
        },
        {
            "timestamp": "2026-12-15T14:05:00-03:00",
            "open": 162_800.0,
            "high": 162_860.0,
            "low": 162_760.0,
            "close": 162_820.0,
            "volume": 15_000.0,
            "tick_volume": 5_000.0,
            "spread_raw": 5.0,
            "session_blocked": False,
        },
    ]
    prof = mt5_win_diagnostic.build_win_intraday_liquidity_profile(sample_m5, breakeven_1x_pts=13.0, breakeven_2x_pts=23.0)
    assert "10:00" in prof and "14:00" in prof
    assert prof["10:00"]["median_lot_intensity"] == 3.0
    assert prof["10:00"]["median_range_pts"] == 140.0
    assert prof["10:00"]["range_to_breakeven_1x"] > 10.0

    # 2. Ponte ticks/DOM -> RollingMicrostructureEngine (WIN vs WDO bloqueado vs vazio fail-closed)
    pq_t = _write_ticks_pq(tmp_path / "WINZ26_ticks.parquet", _sample_clean_win_ticks())
    pq_d = _write_dom_pq(tmp_path / "WINZ26_dom.parquet", _sample_clean_dom_rows("WINZ26", 162_700.0, 5.0))
    ticks, _ = mt5_parquet_ingest.load_and_audit_mt5_ticks_parquet(pq_t, source_timezone="UTC")
    snaps, _ = mt5_parquet_ingest.load_and_audit_mt5_dom_parquet(pq_d)

    br_win = mt5_win_diagnostic.bridge_ticks_dom_to_microstructure_engine(ticks, snaps, symbol="WIN", costs_validated=True)
    assert br_win["has_both_ticks_and_dom"] is True
    assert br_win["ticks_fed"] == 10
    assert br_win["decision"] == "AGUARDAR"
    assert br_win["orders_enabled"] is False
    assert br_win["entry_permitted"] is False

    br_wdo = mt5_win_diagnostic.bridge_ticks_dom_to_microstructure_engine(ticks, snaps, symbol="WDO", costs_validated=False)
    assert br_wdo["decision"] == "BLOQUEADO"
    assert br_wdo["orders_enabled"] is False

    br_empty = mt5_win_diagnostic.bridge_ticks_dom_to_microstructure_engine([], [], symbol="WIN", costs_validated=True)
    assert br_empty["has_both_ticks_and_dom"] is False
    assert br_empty["decision"] == "BLOQUEADO"


def test_ticks_dom_research_sufficiency_gate_blocks_near_expiry_and_after_hours_dom(tmp_path: Path) -> None:
    """Portão de suficiência bloqueia amostra em D-1 de vencimento ou com DOM pós-fechamento (sem fabricar dados)."""
    # 1. Simula amostra real de 2026-12-15 (D-1 do vencimento WINZ26 em 2026-12-16) com DOM às 19:16 BRT (22:16 UTC)
    td_near = tmp_path / "td_near_expiry"
    _write_ticks_pq(td_near / "WINZ26_ticks.parquet", _sample_clean_win_ticks("2026-12-15"))
    after_hours_dom = [
        (1, "2026-12-15T22:16:14+00:00", "WINZ26", "BID", 1, 162_700.0, 20.0, 20.0),
        (1, "2026-12-15T22:16:14+00:00", "WINZ26", "ASK", 1, 162_705.0, 15.0, 15.0),
    ]
    _write_dom_pq(td_near / "WINZ26_dom.parquet", after_hours_dom)

    res_near = mt5_win_diagnostic.evaluate_ticks_dom_research_sufficiency(
        td_near, symbol="WIN", config_dir=REPO_CONFIG, source_timezone="UTC"
    )
    assert res_near["sufficient_for_microstructure_research"] is False
    assert res_near["data_gate_decision"] == "BLOQUEADO"
    assert res_near["decision"] == "AGUARDAR"
    assert res_near["orders_enabled"] is False
    assert any("near_expiry" in b for b in res_near["blockers"])
    assert any("snapshots_dom_em_pregao_regular_insuficientes" in b for b in res_near["blockers"])

    # 2. Amostra limpa fora de vencimento (2026-12-07) com ticks na janela líquida e DOM dentro do pregão -> liberada para pesquisa (AGUARDAR)
    td_ok = tmp_path / "td_valid"
    rows_ok: list[tuple[Any, ...]] = []
    t0 = datetime.fromisoformat("2026-12-07T10:00:00-03:00")
    for k in range(15):
        dt_utc = (t0 + timedelta(minutes=k)).astimezone(timezone.utc)
        rows_ok.append((int(dt_utc.timestamp()), int(dt_utc.timestamp() * 1000), 162_700.0, 162_705.0, 162_705.0, 5.0, 5.0, 32))
    _write_ticks_pq(td_ok / "WINZ26_ticks.parquet", rows_ok)
    dom_ok: list[tuple[Any, ...]] = []
    for sid in range(1, 6):
        ts_iso = (t0 + timedelta(seconds=sid * 10)).astimezone(timezone.utc).isoformat()
        dom_ok.append((sid, ts_iso, "WINZ26", "BID", 1, 162_700.0, 20.0, 20.0))
        dom_ok.append((sid, ts_iso, "WINZ26", "ASK", 1, 162_705.0, 15.0, 15.0))
    _write_dom_pq(td_ok / "WINZ26_dom.parquet", dom_ok)

    res_ok = mt5_win_diagnostic.evaluate_ticks_dom_research_sufficiency(
        td_ok,
        symbol="WIN",
        config_dir=REPO_CONFIG,
        source_timezone="UTC",
        min_regular_sessions=1,
        min_liquid_minutes_total=10.0,
        min_dom_snapshots_in_session=5,
    )
    assert res_ok["sufficient_for_microstructure_research"] is True
    assert res_ok["data_gate_decision"] == "AGUARDAR"
    assert res_ok["decision"] == "AGUARDAR"
    assert res_ok["orders_enabled"] is False
    assert res_ok["entry_permitted"] is False


def test_incremental_exporter_merges_ticks_appends_dom_and_enforces_liquid_window(tmp_path: Path) -> None:
    """Valida coleta incremental sem sobrescrita (dedup ticks, snapshot_id crescente) e guarda 09:15-16:45 BRT."""
    script_path = REPO_ROOT / "tools" / "export_mt5_ticks_dom.py"
    spec = importlib.util.spec_from_file_location("export_mt5_ticks_dom_inc", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    brt_tz = timezone(timedelta(hours=-3))
    call_count = {"ticks": 0, "released": 0}

    class _FakeAcc:
        server = "Rico-PRD-MOCK"

    class _FakeMT5:
        COPY_TICKS_ALL = 7

        def initialize(self) -> bool:
            return True

        def shutdown(self) -> None:
            return None

        def account_info(self) -> Any:
            return _FakeAcc()

        def symbol_select(self, sym: str, enable: bool) -> bool:
            return True

        def copy_ticks_range(self, sym: str, t0: Any, t1: Any, flags: int) -> Any:
            call_count["ticks"] += 1
            base_s = int(datetime(2026, 12, 17, 10, 0, 0, tzinfo=timezone.utc).timestamp())
            # Rodada 1: t=0,1,2; Rodada 2: t=2(sobreposto),3,4 -> total único = 5
            offsets = (0, 1, 2) if call_count["ticks"] == 1 else (2, 3, 4)
            return [
                {
                    "time": base_s + off,
                    "time_msc": (base_s + off) * 1000,
                    "bid": 165_700.0,
                    "ask": 165_705.0,
                    "last": 165_705.0,
                    "volume": 5.0,
                    "volume_real": 5.0,
                    "flags": 32,
                }
                for off in offsets
            ]

        def copy_ticks_from(self, sym: str, t0: Any, count: int, flags: int) -> Any:
            return ()

        def market_book_add(self, sym: str) -> bool:
            return True

        def market_book_get(self, sym: str) -> Any:
            return [
                {"type": 2, "price": 165_700.0, "volume": 20.0, "volume_real": 20.0},
                {"type": 1, "price": 165_705.0, "volume": 15.0, "volume_real": 15.0},
            ]

        def market_book_release(self, sym: str) -> bool:
            call_count["released"] += 1
            return True

        def last_error(self) -> tuple[int, str]:
            return (1, "Success")

    out_dir = tmp_path / "ticks_dom"
    in_session = datetime(2026, 12, 17, 10, 30, 0, tzinfo=brt_tz)
    r1 = mod.export_mt5_ticks_and_dom(
        symbols=("WING27",),
        out_dir=out_dir,
        dom_snapshots=2,
        dom_interval_ms=0,
        incremental=True,
        session_date="2026-12-17",
        enforce_liquid_window=True,
        now_brt_override=in_session,
        mt5_module=_FakeMT5(),
    )
    r2 = mod.export_mt5_ticks_and_dom(
        symbols=("WING27",),
        out_dir=out_dir,
        dom_snapshots=2,
        dom_interval_ms=0,
        incremental=True,
        session_date="2026-12-17",
        enforce_liquid_window=True,
        now_brt_override=in_session,
        mt5_module=_FakeMT5(),
    )
    assert r1["symbols"]["WING27"]["ticks"]["total_session_ticks_after_merge"] == 3
    assert r2["symbols"]["WING27"]["ticks"]["total_session_ticks_after_merge"] == 5  # deduplicado sem sobrescrever!
    assert r2["symbols"]["WING27"]["dom"]["total_session_snapshots_after_append"] == 4  # snapshot_id 1..4
    assert call_count["released"] == 2

    # Fora da janela líquida (19:30 BRT) com enforce_liquid_window=True -> não polui DOM
    after_close = datetime(2026, 12, 17, 19, 30, 0, tzinfo=brt_tz)
    r3 = mod.export_mt5_ticks_and_dom(
        symbols=("WING27",),
        out_dir=out_dir,
        dom_snapshots=2,
        dom_interval_ms=0,
        incremental=True,
        session_date="2026-12-17",
        enforce_liquid_window=True,
        now_brt_override=after_close,
        mt5_module=_FakeMT5(),
    )
    assert r3["symbols"]["WING27"]["dom"]["available"] is False
    assert "outside_liquid_window_0915_1645_brt" in r3["symbols"]["WING27"]["dom"]["reason"]
    assert r3["orders_enabled"] is False


def test_multi_session_incremental_progress_wing27_and_wdo_strict_block(tmp_path: Path) -> None:
    """Valida progresso incremental multi-pregão de WING27 (exclui vencimento) e bloqueio permanente de WDO."""
    td_dir = tmp_path / "ticks_dom"

    def _seed_day(day_iso: str, ticker: str, best_bid: float, tick: float) -> None:
        part = td_dir / "sessions" / f"date={day_iso}"
        t0 = datetime.fromisoformat(f"{day_iso}T10:00:00-03:00")
        t_rows = []
        for k in range(12):
            dt_wall = datetime.fromisoformat(f"{day_iso}T10:{k:02d}:00+00:00")  # MT5_BROKER_BRT wall clock
            t_rows.append((int(dt_wall.timestamp()), int(dt_wall.timestamp() * 1000), best_bid, best_bid + tick, best_bid + tick, 5.0, 5.0, 32))
        _write_ticks_pq(part / f"{ticker}_ticks.parquet", t_rows)

        d_rows = []
        for sid in range(1, 5):
            ts_utc = (t0 + timedelta(seconds=sid * 15)).astimezone(timezone.utc).isoformat()
            d_rows.append((sid, ts_utc, ticker, "BID", 1, best_bid, 25.0, 25.0))
            d_rows.append((sid, ts_utc, ticker, "ASK", 1, best_bid + tick, 15.0, 15.0))
        _write_dom_pq(part / f"{ticker}_dom.parquet", d_rows)

    # 2026-12-16 é vencimento do WIN (janela +-2d exclui 14..18); 2026-12-21 e 2026-12-22 são pregões regulares limpos
    _seed_day("2026-12-16", "WING27", 165_700.0, 5.0)
    _seed_day("2026-12-21", "WING27", 165_750.0, 5.0)
    _seed_day("2026-12-22", "WING27", 165_800.0, 5.0)

    # Sob pisos padrão (5 pregões, 180 min, 50 DOMs) -> segue bloqueado com progresso exato
    prog_partial = mt5_win_diagnostic.summarize_incremental_ticks_dom_progress(
        td_dir, symbol="WIN", target_ticker="WING27", config_dir=REPO_CONFIG, ref_date=datetime(2026, 12, 15).date()
    )
    assert prog_partial["recommended_front_month"] == "WING27"
    assert prog_partial["excluded_near_expiry_sessions"] == ["2026-12-16"]
    assert prog_partial["eligible_regular_sessions"] == ["2026-12-21", "2026-12-22"]
    assert prog_partial["remaining_sessions_needed"] == 3
    assert prog_partial["ready_for_preregistration"] is False
    assert prog_partial["data_gate_decision"] == "BLOQUEADO"
    assert prog_partial["decision"] == "AGUARDAR"
    assert prog_partial["orders_enabled"] is False

    # Quando atinge pisos configurados -> ready_for_preregistration=True (ainda AGUARDAR / orders_enabled=False)
    prog_ready = mt5_win_diagnostic.summarize_incremental_ticks_dom_progress(
        td_dir,
        symbol="WIN",
        target_ticker="WING27",
        config_dir=REPO_CONFIG,
        min_regular_sessions=2,
        min_liquid_minutes_total=20.0,
        min_dom_snapshots_in_session=6,
    )
    assert prog_ready["ready_for_preregistration"] is True
    assert prog_ready["data_gate_decision"] == "AGUARDAR"
    assert prog_ready["orders_enabled"] is False
    assert prog_ready["entry_permitted"] is False

    # WDO permanece BLOQUEADO mesmo com pregões limpos abundantes (WDO.costs_validated=False)
    _seed_day("2026-12-21", "WDOF27", 5800.0, 0.5)
    _seed_day("2026-12-22", "WDOF27", 5805.0, 0.5)
    prog_wdo = mt5_win_diagnostic.summarize_incremental_ticks_dom_progress(
        td_dir,
        symbol="WDO",
        target_ticker="WDOF27",
        config_dir=REPO_CONFIG,
        min_regular_sessions=2,
        min_liquid_minutes_total=20.0,
        min_dom_snapshots_in_session=6,
    )
    assert prog_wdo["ready_for_preregistration"] is False
    assert prog_wdo["data_gate_decision"] == "BLOQUEADO"
    assert any("wdo_costs_validated_false" in b for b in prog_wdo["blockers"])
    assert prog_wdo["orders_enabled"] is False



