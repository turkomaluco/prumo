"""Testes unitarios e negativos (fail-closed) para `scripts/convert_win_ticks_filtered.py` (Item 5)."""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import convert_win_ticks_filtered as filt_mod  # noqa: E402


def _write_ticks(path: Path, rows: list[tuple[float, float, int]]) -> Path:
    table = pa.table(
        {
            "time_msc": [1_797_328_800_000 + i * 100 for i in range(len(rows))],
            "bid": [r[0] for r in rows],
            "ask": [r[1] for r in rows],
            "last": [r[0] for r in rows],
            "volume": [2] * len(rows),
            "flags": pa.array([r[2] for r in rows], type=pa.uint32()),
        }
    )
    pq.write_table(table, path, compression="ZSTD")
    return path


def test_filtered_converter_segregates_clean_l1_and_quarantine_with_bitmask_0x047e(tmp_path: Path):
    src = _write_ticks(
        tmp_path / "WING27_ticks.parquet",
        [
            (128500.0, 128505.0, 1080),  # trade_buy limpo (1024+56)
            (128500.0, 128505.0, 1112),  # trade_sell limpo (1024+88)
            (128500.0, 128505.0, 1026),  # quote_only limpo (1024+2)
            (128510.0, 128505.0, 1026),  # quote_only cruzado -> quarantine
            (128505.0, 128505.0, 1080),  # trade cruzado (bid==ask) -> quarantine
            (0.0, 0.0, 1080),            # reset zerado -> quarantine
            (128500.0, 128505.0, 1144),  # ambiguo 120 (1024+120) -> quarantine
        ],
    )
    out_dir = tmp_path / "ticks_filtered"
    manifest_json = tmp_path / "manifest.json"

    manifest = filt_mod.convert_win_ticks_filtered(
        input_files=[src],
        out_dir=out_dir,
        manifest_json=manifest_json,
        memory_limit="1GB",
        threads=2,
    )

    assert manifest["status"] == "PASS"
    assert manifest_json.is_file()
    assert manifest["governance"]["operational_decision"] == "AGUARDAR"
    assert manifest["governance"]["orders_enabled"] is False
    assert manifest["governance"]["fail_closed"] is True
    assert manifest["governance"]["wdo_costs_validated"] is False

    c = manifest["contracts"][0]
    assert c["counts"] == {
        "total_rows": 7,
        "l1_clean_rows": 3,
        "quarantine_rows": 4,
        "trade_buy": 1,
        "trade_sell": 1,
        "quote_only_clean": 1,
        "quote_only_total": 2,
        "quarantine_ambiguous_120": 1,
        "quarantine_crossed_or_zero": 3,
        "quarantine_unknown_bits": 0,
    }

    clean_pq = out_dir / "contract=WING27" / "l1_clean.parquet"
    quar_pq = out_dir / "contract=WING27" / "quarantine.parquet"
    assert clean_pq.is_file() and quar_pq.is_file()
    assert c["l1_clean_sha256"] == filt_mod.sha256_file_stream(clean_pq)
    assert c["quarantine_sha256"] == filt_mod.sha256_file_stream(quar_pq)

    con = duckdb.connect(":memory:")
    classes = [r[0] for r in con.execute(f"SELECT event_class FROM read_parquet('{clean_pq.as_posix()}') ORDER BY 1").fetchall()]
    reasons = [r[0] for r in con.execute(f"SELECT quarantine_reason FROM read_parquet('{quar_pq.as_posix()}') ORDER BY 1").fetchall()]
    con.close()
    assert classes == ["quote_only", "trade_buy", "trade_sell"]
    assert reasons == [
        "quarantine_ambiguous_120",
        "quarantine_crossed_or_zero",
        "quarantine_crossed_or_zero",
        "quarantine_crossed_or_zero",
    ]


def test_blocks_unknown_bits_wdo_win_n_and_memory_above_cap(tmp_path: Path):
    out_dir = tmp_path / "ticks_filtered"
    manifest_json = tmp_path / "manifest.json"

    # Bit desconhecido fora de 0x047E -> bloqueio fail-closed, sem Parquet
    bad_bits = _write_ticks(tmp_path / "WINZ26_ticks.parquet", [(128500.0, 128505.0, 2048 | 56)])
    with pytest.raises(ValueError, match="bits de flag fora de 0x047E"):
        filt_mod.convert_win_ticks_filtered(input_files=[bad_bits], out_dir=out_dir, manifest_json=manifest_json)
    assert not (out_dir / "contract=WINZ26" / "l1_clean.parquet").exists()

    # WDO -> bloqueio fail-closed
    wdo = _write_ticks(tmp_path / "WDOF27_ticks.parquet", [(5800.0, 5800.5, 1080)])
    with pytest.raises(ValueError, match="WDO/SINACOR"):
        filt_mod.convert_win_ticks_filtered(input_files=[wdo], out_dir=out_dir, manifest_json=manifest_json)

    # WIN$N (continuo sem L1) -> bloqueio fail-closed
    win_n = _write_ticks(tmp_path / "WIN$N_ticks.parquet", [(0.0, 0.0, 1080)])
    with pytest.raises(ValueError, match="serie trade-only continua sem L1"):
        filt_mod.convert_win_ticks_filtered(input_files=[win_n], out_dir=out_dir, manifest_json=manifest_json)

    # Teto > 2.5 GB -> bloqueio constitucional fail-closed
    ok = _write_ticks(tmp_path / "WING27_ticks.parquet", [(128500.0, 128505.0, 1080)])
    with pytest.raises(ValueError, match="conflito constitucional"):
        filt_mod.convert_win_ticks_filtered(
            input_files=[ok],
            out_dir=out_dir,
            manifest_json=manifest_json,
            memory_limit="3GB",
        )
