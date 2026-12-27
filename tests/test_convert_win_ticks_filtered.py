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


def test_bitmask_0x047e_decomposition_bit1024_and_exact_conservation_fail_closed(tmp_path: Path):
    # Mix de linhas COM bit 1024 (1080, 1144) e SEM bit 1024 (88, 2) -> conservacao exata 4 == 3 + 1
    mixed = _write_ticks(
        tmp_path / "WING27_ticks.parquet",
        [
            (128500.0, 128505.0, 1080),  # com bit 1024 -> l1_clean
            (128500.0, 128505.0, 88),    # sem bit 1024 -> l1_clean
            (128500.0, 128505.0, 2),     # sem bit 1024 -> l1_clean
            (128500.0, 128505.0, 1144),  # com bit 1024 -> quarantine_ambiguous_120
        ],
    )
    out_dir = tmp_path / "ticks_filtered_ok"
    manifest_json = tmp_path / "manifest_ok.json"
    manifest = filt_mod.convert_win_ticks_filtered(
        input_files=[mixed],
        out_dir=out_dir,
        manifest_json=manifest_json,
    )

    assert manifest["bitmasks"]["known_mask_hex"] == "0x047E"
    assert manifest["bitmasks"]["bits"]["0x0400"]["int"] == 1024
    assert manifest["totals"]["rows_with_bit_1024"] == 2
    assert manifest["totals"]["rows_without_bit_1024"] == 2
    assert manifest["totals"]["conservation_exact_match"] is True

    c = manifest["contracts"][0]
    assert c["bit_1024_breakdown"]["rows_with_bit_1024"] == 2
    assert c["bit_1024_breakdown"]["rows_without_bit_1024"] == 2
    assert c["conservation_check"] == {
        "total_rows": 4,
        "l1_clean_rows": 3,
        "quarantine_rows": 1,
        "sum_clean_plus_quarantine": 4,
        "unaccounted_rows": 0,
        "exact_match": True,
    }

    # Quebra de conservacao: flag 1048 (= 1024 + 24, LAST|VOLUME sem direcao, dentro de 0x047E)
    # nao pertence a l1_clean nem a quarantine_120/crossed -> deve falhar fechado sem gravar Parquet
    unmapped = _write_ticks(
        tmp_path / "WINZ26_ticks.parquet",
        [
            (128500.0, 128505.0, 1080),
            (128500.0, 128505.0, 1024 | 24),
        ],
    )
    out_bad = tmp_path / "ticks_filtered_bad"
    with pytest.raises(ValueError, match="quebra de conservacao de contagem"):
        filt_mod.convert_win_ticks_filtered(
            input_files=[unmapped],
            out_dir=out_bad,
            manifest_json=tmp_path / "manifest_bad.json",
        )
    assert not (out_bad / "contract=WINZ26" / "l1_clean.parquet").exists()
    assert not (out_bad / "contract=WINZ26" / "quarantine.parquet").exists()


def test_differentiates_absent_zero_locked_and_crossed_book_in_quarantine(tmp_path: Path):
    src = _write_ticks(
        tmp_path / "WING27_ticks.parquet",
        [
            # 2 linhas L1 normais limpas (bid < ask)
            (128500.0, 128505.0, 1080),  # trade_buy normal_l1
            (128500.0, 128505.0, 1112),  # trade_sell normal_l1
            # 2 ausencias / zeros (0/0 e bid=0)
            (0.0, 0.0, 1080),            # absent_or_zero
            (0.0, 128505.0, 1026),       # absent_or_zero
            # 2 livros travados (bid == ask > 0)
            (128505.0, 128505.0, 1026),  # locked_book
            (128510.0, 128510.0, 1080),  # locked_book
            # 1 livro cruzado (bid > ask > 0)
            (128515.0, 128505.0, 1026),  # crossed_book
            # 1 ambiguo 120 com livro L1 normal (normal_l1 em quarentena)
            (128500.0, 128505.0, 1144),  # normal_l1 + quarantine_ambiguous_120
        ],
    )
    out_dir = tmp_path / "ticks_filtered_states"
    manifest_json = tmp_path / "manifest_states.json"

    manifest = filt_mod.convert_win_ticks_filtered(
        input_files=[src],
        out_dir=out_dir,
        manifest_json=manifest_json,
    )

    c = manifest["contracts"][0]
    assert c["conservation_check"] == {
        "total_rows": 8,
        "l1_clean_rows": 2,
        "quarantine_rows": 6,
        "sum_clean_plus_quarantine": 8,
        "unaccounted_rows": 0,
        "exact_match": True,
    }
    assert c["l1_anomaly_breakdown"] == {
        "absent_or_zero": 2,
        "locked_bid_eq_ask": 2,
        "crossed_bid_gt_ask": 1,
        "sum_l1_anomalies": 5,
        "matches_quarantine_crossed_or_zero": True,
    }
    assert c["counts"]["quarantine_crossed_or_zero"] == 5
    assert c["counts"]["quarantine_ambiguous_120"] == 1

    quar_pq = out_dir / "contract=WING27" / "quarantine.parquet"
    clean_pq = out_dir / "contract=WING27" / "l1_clean.parquet"
    con = duckdb.connect(":memory:")
    try:
        quar_states = dict(
            con.execute(
                f"SELECT l1_book_state, COUNT(*) FROM read_parquet('{quar_pq.as_posix()}') GROUP BY 1"
            ).fetchall()
        )
        clean_states = dict(
            con.execute(
                f"SELECT l1_book_state, COUNT(*) FROM read_parquet('{clean_pq.as_posix()}') GROUP BY 1"
            ).fetchall()
        )
    finally:
        con.close()

    assert quar_states == {
        "absent_or_zero": 2,
        "locked_book": 2,
        "crossed_book": 1,
        "normal_l1": 1,
    }
    assert clean_states == {"normal_l1": 2}
