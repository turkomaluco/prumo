"""Testes unitarios e negativos (fail-closed) para `scripts/oci_l1_l2_collector.py` (Item 9)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oci_l1_l2_collector as col_mod  # noqa: E402


def test_dry_run_validates_schema_and_writes_zero_files(tmp_path: Path):
    out_dir = tmp_path / "l1_l2_daily"
    report = col_mod.run_dry_run_schema_validation(
        contract="WING27",
        session_date="2026-12-28",
        out_dir=out_dir,
        memory_limit="1GB",
        threads=2,
    )

    assert report["status"] == "PASS"
    assert report["mode"] == "DRY_RUN"
    assert report["broker_connected"] is False
    assert report["files_written"] == 0
    assert not out_dir.exists()
    assert report["governance"]["operational_decision"] == "AGUARDAR"
    assert report["governance"]["orders_enabled"] is False
    assert report["governance"]["fail_closed"] is True
    assert report["governance"]["wdo_costs_validated"] is False
    assert "contract=WING27" in report["planned_partition_path"]
    assert "date=2026-12-28" in report["planned_partition_path"]
    field_names = [f["name"] for f in report["schema_fields"]]
    for req in ("timestamp_brt", "bid", "ask", "bid_size", "ask_size", "last", "volume", "aggressor", "contract", "flags"):
        assert req in field_names


def test_atomic_partition_write_zstd_and_sha256_index(tmp_path: Path):
    out_dir = tmp_path / "l1_l2_daily"
    index_jsonl = tmp_path / "l1_l2_index.jsonl"
    records = [
        {
            "timestamp_brt": "2026-12-28T09:05:00.100000-03:00",
            "contract": "WING27",
            "bid": 128500.0,
            "ask": 128505.0,
            "bid_size": 10,
            "ask_size": 14,
            "last": 128505.0,
            "volume": 3,
            "aggressor": "BUY",
            "flags": 1080,
        },
        {
            "timestamp_brt": "2026-12-28T09:05:00.250000-03:00",
            "contract": "WING27",
            "bid": 128500.0,
            "ask": 128505.0,
            "bid_size": 8,
            "ask_size": 12,
            "last": 128500.0,
            "volume": 2,
            "aggressor": "SELL",
            "flags": 1112,
        },
    ]

    entry = col_mod.write_l1_l2_partition_atomic(
        records=records,
        contract="WING27",
        session_date="2026-12-28",
        out_dir=out_dir,
        index_jsonl=index_jsonl,
        memory_limit="1GB",
        threads=2,
    )

    pq_path = out_dir / "contract=WING27" / "date=2026-12-28" / "l1_l2.parquet"
    assert pq_path.is_file()
    assert entry["rows"] == 2
    assert entry["broker_connected"] is False
    assert entry["sha256"] == col_mod.sha256_file_stream(pq_path)
    assert entry["governance"]["orders_enabled"] is False

    pf = pq.ParquetFile(pq_path)
    assert pf.metadata.num_rows == 2
    assert pf.metadata.row_group(0).column(0).compression.upper() == "ZSTD"

    lines = index_jsonl.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["sha256"] == entry["sha256"]


def test_blocks_wdo_continuous_live_mode_crossed_book_and_memory_cap(tmp_path: Path):
    # WDO bloqueado fail-closed
    with pytest.raises(ValueError, match="WDO/SINACOR"):
        col_mod.run_dry_run_schema_validation(contract="WDOF27", session_date="2026-12-28")
    assert col_mod.main(["--dry-run", "--contract", "WDO"]) == 2

    # Continuo WIN$N bloqueado fail-closed
    with pytest.raises(ValueError, match="fora do padrao individual WIN"):
        col_mod.run_dry_run_schema_validation(contract="WIN$N", session_date="2026-12-28")

    # Sem --dry-run (tentativa de coleta live) bloqueada fail-closed
    assert col_mod.main(["--contract", "WING27"]) == 2

    # Teto > 2.5 GB bloqueado
    with pytest.raises(ValueError, match="conflito constitucional"):
        col_mod.run_dry_run_schema_validation(contract="WING27", session_date="2026-12-28", memory_limit="3GB")

    # Book cruzado rejeitado na validacao de esquema
    with pytest.raises(ValueError, match="book invalido/cruzado"):
        col_mod.validate_l1_l2_records_fail_closed(
            [
                {
                    "timestamp_brt": "2026-12-28T09:05:00-03:00",
                    "contract": "WING27",
                    "bid": 128510.0,
                    "ask": 128505.0,
                    "bid_size": 10,
                    "ask_size": 10,
                    "last": 128505.0,
                    "volume": 1,
                    "aggressor": "BUY",
                    "flags": 1080,
                }
            ],
            "WING27",
        )


def test_prospective_date_and_b3_window_guard_and_bitmask_decomposition(tmp_path: Path):
    # Dry-run expoe decomposicao 0x047E + guarda prospectiva
    rep = col_mod.run_dry_run_schema_validation(contract="WING27", session_date="2026-12-28", out_dir=tmp_path / "d")
    assert rep["bitmasks"]["known_mask_hex"] == "0x047E"
    assert rep["bitmasks"]["bits"]["0x0400"]["int"] == 1024
    assert rep["prospective_guard"]["min_prospective_date_brt"] == "2026-12-17"

    # Datas dentro do Holdout selado ou retroativas (<= 2026-12-16) sao bloqueadas fail-closed
    for blocked_date in ("2026-12-16", "2026-12-15", "2026-02-10", "2024-05-01"):
        with pytest.raises(ValueError, match="janela prospectiva/Holdout"):
            col_mod.run_dry_run_schema_validation(contract="WING27", session_date=blocked_date)
        assert col_mod.main(["--dry-run", "--contract", "WING27", "--session-date", blocked_date]) == 2

    # Registro com data divergente do session_date e rejeitado fail-closed
    with pytest.raises(ValueError, match="diverge de session_date"):
        col_mod.validate_l1_l2_records_fail_closed(
            [
                {
                    "timestamp_brt": "2026-12-29T09:05:00-03:00",
                    "contract": "WING27",
                    "bid": 128500.0,
                    "ask": 128505.0,
                    "bid_size": 10,
                    "ask_size": 10,
                    "last": 128505.0,
                    "volume": 1,
                    "aggressor": "BUY",
                    "flags": 1080,
                }
            ],
            "WING27",
            expected_session_date="2026-12-28",
        )

    # Registro fora da janela B3 WIN (08:55-18:32 BRT) e rejeitado fail-closed
    for off_session_ts in ("2026-12-28T08:00:00-03:00", "2026-12-28T19:00:00-03:00"):
        with pytest.raises(ValueError, match="janela B3 WIN"):
            col_mod.validate_l1_l2_records_fail_closed(
                [
                    {
                        "timestamp_brt": off_session_ts,
                        "contract": "WING27",
                        "bid": 128500.0,
                        "ask": 128505.0,
                        "bid_size": 10,
                        "ask_size": 10,
                        "last": 128505.0,
                        "volume": 1,
                        "aggressor": "BUY",
                        "flags": 1080,
                    }
                ],
                "WING27",
                expected_session_date="2026-12-28",
            )

    # Escrita atomica expoe bit_1024_breakdown e conservation_check exato
    entry = col_mod.write_l1_l2_partition_atomic(
        records=[
            {
                "timestamp_brt": "2026-12-28T09:05:00-03:00",
                "contract": "WING27",
                "bid": 128500.0,
                "ask": 128505.0,
                "bid_size": 10,
                "ask_size": 12,
                "last": 128505.0,
                "volume": 3,
                "aggressor": "BUY",
                "flags": 1080,  # com bit 1024
            },
            {
                "timestamp_brt": "2026-12-28T09:05:01-03:00",
                "contract": "WING27",
                "bid": 128500.0,
                "ask": 128505.0,
                "bid_size": 10,
                "ask_size": 12,
                "last": 128500.0,
                "volume": 2,
                "aggressor": "SELL",
                "flags": 88,    # sem bit 1024
            },
        ],
        contract="WING27",
        session_date="2026-12-28",
        out_dir=tmp_path / "l1_l2",
        index_jsonl=tmp_path / "idx.jsonl",
    )
    assert entry["bit_1024_breakdown"] == {"rows_with_bit_1024": 1, "rows_without_bit_1024": 1}
    assert entry["conservation_check"] == {"input_rows": 2, "verified_written_rows": 2, "exact_match": True}
