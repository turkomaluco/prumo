"""Testes unitarios e negativos (fail-closed) para AUD-WIN-MICRO-BIT1024-001-v1 (`scripts/audit_win_micro_bit1024.py`).

Cobre:
- Bitmask 0x0400 (1024) em flags MT5 WIN (1026/1028/1030/1080/1112/1144 e versoes sem 1024).
- Separacao exata entre `quote_only`, `trade_buy`, `trade_sell`.
- Quarentena de `120` / `1144` (`quarantine_ambiguous_120`).
- Quarentena de book cruzado (`bid >= ask`) e resets zerados (`bid=0, ask=0`).
- Bloqueio fail-closed para qualquer bit desconhecido fora de `0x047E` (ex.: `0x0800 = 2048` ou `0x0001 = 1`).
- Bloqueio fail-closed para arquivos WDO/SINACOR e teto de memoria > 2.5 GB.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import audit_win_micro_bit1024 as aud_mod  # noqa: E402


def _write_ticks_parquet(path: Path, rows: list[tuple[float, float, int]]) -> Path:
    table = pa.table(
        {
            "time_msc": [1_700_000_000_000 + i * 100 for i in range(len(rows))],
            "bid": [r[0] for r in rows],
            "ask": [r[1] for r in rows],
            "last": [r[0] for r in rows],
            "volume": [1] * len(rows),
            "flags": pa.array([r[2] for r in rows], type=pa.uint32()),
        }
    )
    pq.write_table(table, path, compression="ZSTD")
    return path


def test_bitmask_1024_segregation_quotes_trades_ambiguous_and_crosses(tmp_path: Path):
    pq_path = _write_ticks_parquet(
        tmp_path / "WING27_ticks.parquet",
        [
            # quote_only com e sem bit 0x0400 (limpos)
            (128500.0, 128505.0, 1026),  # 1024 + 2 (BID)
            (128500.0, 128505.0, 1028),  # 1024 + 4 (ASK)
            (128500.0, 128505.0, 6),     # 6 (BID|ASK)
            # quote_only com book cruzado (bid >= ask)
            (128510.0, 128505.0, 1026),  # bid > ask
            (128505.0, 128505.0, 1030),  # bid == ask
            # trade_buy limpo (com e sem 0x0400)
            (128500.0, 128505.0, 1080),  # 1024 + 56
            (128500.0, 128505.0, 56),    # 56
            # trade_sell limpo (com e sem 0x0400)
            (128500.0, 128505.0, 1112),  # 1024 + 88
            (128500.0, 128505.0, 88),    # 88
            # trade com book cruzado e reset zerado (nao entra em trade_buy/trade_sell)
            (128510.0, 128505.0, 1080),  # crossed
            (0.0, 0.0, 1080),            # zero reset
            # ambiguo 120 e 1144 (1024 + 120)
            (128500.0, 128505.0, 120),
            (128500.0, 128505.0, 1144),
        ],
    )
    out_json = tmp_path / "audit_out.json"

    report = aud_mod.run_audit_win_micro_bit1024(
        input_files=[pq_path],
        out_json=out_json,
        memory_limit="1GB",
        threads=2,
    )

    assert report["audit_id"] == "AUD-WIN-MICRO-BIT1024-001-v1"
    assert report["status"] == "PASS"
    assert out_json.is_file()
    assert report["governance"]["operational_decision"] == "AGUARDAR"
    assert report["governance"]["orders_enabled"] is False
    assert report["governance"]["fail_closed"] is True
    assert report["governance"]["wdo_costs_validated"] is False

    f_rep = report["files"][0]
    assert f_rep["sha256"] == aud_mod.sha256_file_stream(pq_path)
    assert f_rep["total_rows"] == 13
    assert f_rep["categories"] == {
        "quote_only": 5,
        "trade_buy": 2,
        "trade_sell": 2,
        "quarantine_ambiguous_120": 2,
        "quarantine_crossed_or_zero": 4,
        "quarantine_unknown_bits": 0,
    }
    assert f_rep["breakdown"]["active_bid_gt_ask"] == 2
    assert f_rep["breakdown"]["active_bid_eq_ask"] == 1
    assert f_rep["breakdown"]["zero_both_resets"] == 1
    assert f_rep["breakdown"]["rows_with_bit_1024"] == 9


def test_unknown_bits_outside_0x047e_triggers_fail_closed_block(tmp_path: Path):
    pq_path = _write_ticks_parquet(
        tmp_path / "WINZ26_ticks.parquet",
        [
            (128500.0, 128505.0, 1080),
            (128500.0, 128505.0, 2048 | 56),  # bit 0x0800 desconhecido fora de 0x047E
            (128500.0, 128505.0, 1 | 88),     # bit 0x0001 desconhecido fora de 0x047E
        ],
    )
    out_json = tmp_path / "audit_unknown.json"

    exit_code = aud_mod.main(["--input", str(pq_path), "--out-json", str(out_json)])
    assert exit_code == 2
    assert out_json.is_file()
    doc = json.loads(out_json.read_text(encoding="utf-8"))
    assert doc["status"] == "BLOQUEADO"
    assert doc["governance"]["operational_decision"] == "BLOQUEADO"
    assert doc["governance"]["orders_enabled"] is False
    assert doc["totals"]["quarantine_unknown_bits"] == 2
    assert set(doc["files"][0]["unknown_flags_outside_0x047E"].keys()) == {"2104", "89"}


def test_wdo_file_and_memory_above_cap_blocked_fail_closed(tmp_path: Path):
    wdo_path = _write_ticks_parquet(
        tmp_path / "WDOF27_ticks.parquet",
        [(5800.0, 5800.5, 1080)],
    )
    out_json = tmp_path / "audit_wdo.json"

    with pytest.raises(ValueError, match="WDO/SINACOR"):
        aud_mod.run_audit_win_micro_bit1024(input_files=[wdo_path], out_json=out_json)

    assert aud_mod.main(["--input", str(wdo_path), "--out-json", str(out_json)]) == 2
    assert not out_json.exists()

    win_path = _write_ticks_parquet(tmp_path / "WING27_ticks.parquet", [(128500.0, 128505.0, 1080)])
    with pytest.raises(ValueError, match="conflito constitucional"):
        aud_mod.run_audit_win_micro_bit1024(
            input_files=[win_path],
            out_json=out_json,
            memory_limit="3GB",
        )


def test_directory_mode_skips_wdo_files_and_audits_only_win(tmp_path: Path):
    _write_ticks_parquet(tmp_path / "WDOF27_ticks.parquet", [(5800.0, 5800.5, 1080)])
    _write_ticks_parquet(tmp_path / "WIN$N_ticks.parquet", [(0.0, 0.0, 1080), (0.0, 0.0, 1080)])
    out_json = tmp_path / "dir_audit.json"

    report = aud_mod.run_audit_win_micro_bit1024(ticks_dir=tmp_path, out_json=out_json)
    assert report["status"] == "PASS"
    assert report["blocked_wdo_files_skipped"] == ["WDOF27_ticks.parquet"]
    assert [f["file"] for f in report["files"]] == ["WIN$N_ticks.parquet"]
    assert report["files"][0]["categories"]["quarantine_crossed_or_zero"] == 2
    assert report["files"][0]["categories"]["trade_buy"] == 0
