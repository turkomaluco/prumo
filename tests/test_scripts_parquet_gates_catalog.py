"""Testes unitarios e negativos (fail-closed) para os scripts de ingestao, gates e catalogo Parquet.

Cobre:
- scripts/convert_ticks_parquet.py (DuckDB streaming ZSTD, SHA-256, bloqueio de flags fora de {56, 88, 120},
  bloqueio WDO/SINACOR e teto constitucional de memoria <= 2.5 GB).
- scripts/prumo_gates.py (limiares congelados v3.1 DSR>=0.95, PBO<=0.10 rejeitando 0.40, MinTRL,
  CPCV com purge/embargo, ledger encadeado SHA-256 com deteccao de adulteracao, seed=42, fail_closed=true).
- scripts/catalog_and_leak_test.py (catalogo SQLite, contagem de crosses bid>=ask, SHA-256,
  bloqueio WDO e teste anti-vazamento por truncamento + permutacao deterministica).
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import catalog_and_leak_test as catalog_mod  # noqa: E402
import convert_ticks_parquet as convert_mod  # noqa: E402
import prumo_gates as gates_mod  # noqa: E402


def test_convert_ticks_parquet_passes_allowed_win_flags_and_writes_zstd_audit(tmp_path: Path):
    src = tmp_path / "WIN_ticks_valid.csv"
    src.write_text(
        "time_msc,bid,ask,last,volume,flags\n"
        "1734523200000,128500.0,128505.0,128505.0,5,56\n"
        "1734523200100,128500.0,128505.0,128500.0,3,88\n"
        "1734523200200,128505.0,128510.0,128505.0,2,120\n",
        encoding="utf-8",
    )
    out_pq = tmp_path / "win_ticks.parquet"
    audit_json = tmp_path / "win_ticks.audit.json"

    report = convert_mod.convert_ticks_to_parquet(
        input_path=src,
        output_path=out_pq,
        audit_json_path=audit_json,
        symbol="WIN",
        memory_limit="1GB",
        threads=2,
    )

    assert report["status"] == "PASS"
    assert out_pq.is_file()
    assert audit_json.is_file()
    assert report["compression"] == "ZSTD"
    assert report["row_count"] == 3
    assert report["unknown_flags"] == {}
    assert report["observed_flags"] == {"56": 1, "88": 1, "120": 1}
    assert report["source_sha256"] == convert_mod.sha256_file_stream(src)
    assert report["output_sha256"] == convert_mod.sha256_file_stream(out_pq)
    assert report["governance"]["operational_decision"] == "AGUARDAR"
    assert report["governance"]["orders_enabled"] is False
    assert report["governance"]["fail_closed"] is True
    assert report["governance"]["wdo_costs_validated"] is False

    pf = pq.ParquetFile(out_pq)
    assert pf.metadata.num_rows == 3
    assert pf.metadata.row_group(0).column(0).compression.upper() == "ZSTD"


def test_convert_ticks_parquet_blocks_unknown_flags_fail_closed(tmp_path: Path):
    src = tmp_path / "WIN_ticks_bad_flag.csv"
    src.write_text(
        "time_msc,bid,ask,last,volume,flags\n"
        "1734523200000,128500.0,128505.0,128505.0,5,56\n"
        "1734523200100,128500.0,128505.0,128500.0,3,24\n"
        "1734523200200,128505.0,128510.0,128505.0,2,1024\n",
        encoding="utf-8",
    )
    out_pq = tmp_path / "win_ticks_blocked.parquet"
    audit_json = tmp_path / "win_ticks_blocked.audit.json"

    report = convert_mod.convert_ticks_to_parquet(
        input_path=src,
        output_path=out_pq,
        audit_json_path=audit_json,
        symbol="WING27",
    )

    assert report["status"] == "BLOQUEADO"
    assert "UNKNOWN_WIN_FLAGS_FAIL_CLOSED" in str(report["reason"])
    assert report["unknown_flags"] == {"24": 1, "1024": 1}
    assert not out_pq.exists()
    assert audit_json.is_file()
    assert report["governance"]["orders_enabled"] is False


def test_convert_ticks_parquet_blocks_wdo_and_memory_above_v31_cap(tmp_path: Path):
    src = tmp_path / "dummy.csv"
    src.write_text("time_msc,bid,ask,last,volume,flags\n1,1,2,1,1,56\n", encoding="utf-8")

    with pytest.raises(ValueError, match="WDO/SINACOR"):
        convert_mod.convert_ticks_to_parquet(
            input_path=src,
            output_path=tmp_path / "wdo.parquet",
            symbol="WDO",
        )

    with pytest.raises(ValueError, match="conflito constitucional"):
        convert_mod.convert_ticks_to_parquet(
            input_path=src,
            output_path=tmp_path / "win_3gb.parquet",
            symbol="WIN",
            memory_limit="3GB",
        )


def test_prumo_gates_rejects_pbo_loosening_and_chains_sha256_ledger(tmp_path: Path):
    ledger = tmp_path / "gates_ledger.jsonl"
    returns = [0.0012 if i % 3 != 0 else -0.0005 for i in range(60)]
    matrix = [[r, r * 0.5 - 0.0001, -r * 0.3] for r in returns]

    # Tentativa de afrouxamento constitucional PBO < 0.40 DEVE falhar fechado
    with pytest.raises(ValueError, match="afrouxamento constitucional proibido"):
        gates_mod.evaluate_prumo_gates(
            hypothesis_id="HYP-WIN-TEST-001-v1",
            symbol="WIN",
            returns=returns,
            returns_matrix=matrix,
            pbo_max=0.40,
            ledger_path=ledger,
        )

    # WDO bloqueado fail-closed
    with pytest.raises(ValueError, match="WDO/SINACOR"):
        gates_mod.evaluate_prumo_gates(
            hypothesis_id="HYP-WDO-TEST-001-v1",
            symbol="WDO",
            returns=returns,
            returns_matrix=matrix,
            ledger_path=ledger,
        )

    # Avaliacao valida grava 2 entradas encadeadas por SHA-256
    r1 = gates_mod.evaluate_prumo_gates(
        hypothesis_id="HYP-WIN-TEST-001-v1",
        symbol="WIN",
        returns=returns,
        returns_matrix=matrix,
        n_trials=10,
        horizon_bars=2,
        neighbor_net_pnls=[120.0, 115.0, 118.0, 110.0],
        cost_stress_25pct_profitable=True,
        ledger_path=ledger,
    )
    r2 = gates_mod.evaluate_prumo_gates(
        hypothesis_id="HYP-WIN-TEST-002-v1",
        symbol="WIN",
        returns=returns,
        returns_matrix=matrix,
        n_trials=11,
        horizon_bars=2,
        ledger_path=ledger,
    )

    assert r1["thresholds_v31"]["pbo_max"] == 0.10
    assert r1["thresholds_v31"]["dsr_min"] == 0.95
    assert r1["operational_decision"] == "AGUARDAR"
    assert r1["governance"]["orders_enabled"] is False
    assert r1["governance"]["fail_closed"] is True
    assert r1["ledger"]["seq"] == 1
    assert r2["ledger"]["seq"] == 2
    assert r2["ledger"]["prev_sha256"] == r1["ledger"]["entry_sha256"]

    chain = gates_mod.verify_gate_ledger_chain(ledger)
    assert chain["valid"] is True
    assert chain["entries_checked"] == 2

    # Adulteracao do ledger e detectada em fail-closed
    lines = ledger.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["dsr"] = 0.999999
    lines[0] = json.dumps(tampered)
    ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")

    bad_chain = gates_mod.verify_gate_ledger_chain(ledger)
    assert bad_chain["valid"] is False
    with pytest.raises(RuntimeError, match="cadeia SHA-256 do ledger corrompida"):
        gates_mod.append_gate_ledger_entry(ledger, {"hypothesis_id": "HYP-WIN-TEST-003-v1"})


def test_catalog_and_leak_test_counts_crosses_and_runs_permutation_check(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    # Particao WIN com 80 linhas de ticks e 2 crosses ativos (bid >= ask > 0) + 1 zero-reset (0 >= 0)
    import random

    rng = random.Random(42)
    n = 80
    bids = [128500.0 + (i % 7) * 5.0 for i in range(n)]
    asks = [b + 5.0 for b in bids]
    bids[10], asks[10] = 128520.0, 128520.0  # bid == ask (ativo)
    bids[20], asks[20] = 128530.0, 128525.0  # bid > ask (ativo)
    bids[30], asks[30] = 0.0, 0.0            # reset zerado (raw cross, nao ativo)
    lasts = [128500.0]
    for _ in range(1, n):
        lasts.append(lasts[-1] + rng.choice([-15.0, -10.0, -5.0, 5.0, 10.0, 15.0]))

    win_table = pa.table(
        {
            "time_msc": list(range(1_700_000_000_000, 1_700_000_000_000 + n * 1000, 1000)),
            "bid": bids,
            "ask": asks,
            "last": lasts,
            "volume": [1] * n,
            "flags": [56] * n,
        }
    )
    pq.write_table(win_table, data_dir / "WIN_ticks_sample.parquet", compression="ZSTD")

    wdo_table = pa.table({"datetime": ["2026-12-01T09:00:00Z"], "close": [5.80]})
    pq.write_table(wdo_table, data_dir / "WDO_sample.parquet", compression="ZSTD")

    db_path = tmp_path / "catalog.sqlite3"
    report = catalog_mod.catalog_and_run_leak_test(
        data_dir=data_dir,
        db_path=db_path,
        n_permutations=100,
        block_size=5,
        threads=2,
    )

    assert report["status"] == "PASS"
    assert report["summary"]["parquet_partitions"] == 2
    assert report["summary"]["total_crossed_bid_ge_ask_active"] == 2
    assert report["summary"]["total_crossed_bid_ge_ask_raw"] == 3
    assert report["summary"]["wdo_blocked_partitions"] == 1
    assert report["leak_test"] is not None
    assert report["leak_test"]["passed"] is True
    assert report["leak_test"]["causal_truncation_passed"] is True
    assert report["leak_test"]["causal_max_abs_diff"] == 0.0
    assert report["leak_test"]["synthetic_leak_detected"] is True
    assert report["governance"]["operational_decision"] == "AGUARDAR"
    assert report["governance"]["orders_enabled"] is False
    assert report["governance"]["wdo_costs_validated"] is False

    # Confirma persistencia SQLite
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT rel_path, symbol, wdo_blocked, crossed_bid_ge_ask_active, crossed_bid_ge_ask_raw, sha256 "
            "FROM parquet_partitions ORDER BY rel_path;"
        ).fetchall()
        assert len(rows) == 2
        wdo_row, win_row = rows[0], rows[1]
        assert wdo_row[1] == "WDO" and wdo_row[2] == 1
        assert win_row[1] == "WIN" and win_row[2] == 0
        assert win_row[3] == 2 and win_row[4] == 3
        assert len(win_row[5]) == 64
        leak_rows = conn.execute("SELECT passed, causal_truncation_passed, synthetic_leak_detected FROM leak_tests;").fetchall()
        assert leak_rows == [(1, 1, 1)]
    finally:
        conn.close()
