"""Testes unitários e de segurança fail-closed para conversão MT5 M1 CSV -> Parquet (WIN$/WDO$)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prumo_engine import mt5_csv_parquet_converter as conv


def _write_mt5_csv(path: Path, rows: list[str]) -> str:
    header = "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>"
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return conv.sha256_streaming(path)


def test_convert_mt5_m1_schema_partitioning_hygiene_alignment_and_warnings(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw_mt5"
    raw_dir.mkdir()
    out_dir = tmp_path / "parquet"
    audit_json = tmp_path / "audit.json"
    audit_md = tmp_path / "audit.md"

    # WIN$: 2 files spanning 2021 and 2022, including:
    # - back-adjusted off-grid price (186224 not multiple of 5)
    # - exact duplicate, conflicting duplicate, null field, OHLC anomaly, non-monotonic order, post-close bar
    # - one WIN$-only session (2022-01-04)
    win_csv_1 = raw_dir / "WIN$_M1_202112200900_202112301824.csv"
    win_sha_1 = _write_mt5_csv(
        win_csv_1,
        [
            "2021.12.20\t09:01:00\t186224\t186528\t186137\t186363\t100\t300\t1",
            "2021.12.20\t09:00:00\t186200\t186300\t186100\t186220\t90\t250\t1",  # out-of-order (non-monotonic)
            "2021.12.20\t09:00:00\t186200\t186300\t186100\t186220\t90\t250\t1",  # exact duplicate
            "2021.12.20\t09:01:00\t186225\t186528\t186137\t186363\t101\t300\t1",  # conflicting duplicate
            "2021.12.20\t09:02:00\t\t186500\t186100\t186200\t50\t100\t1",       # null open
            "2021.12.20\t09:03:00\t186200\t186100\t186300\t186250\t50\t100\t1",  # invalid OHLC (high < low)
            "2021.12.20\t18:31:00\t186200\t186200\t186200\t186200\t10\t50\t0",   # post-close auction bar
        ],
    )
    win_csv_2 = raw_dir / "WIN$_M1_202201030900_202201041824.csv"
    win_sha_2 = _write_mt5_csv(
        win_csv_2,
        [
            "2022.01.03\t09:00:00\t185000\t185050\t184950\t185010\t120\t400\t0",
            "2022.01.04\t09:00:00\t185100\t185150\t185050\t185120\t110\t380\t0",  # WIN$-only day
        ],
    )

    # WDO$: 1 file spanning 2021 and 2022, including:
    # - back-adjusted off-grid price (8107.672 not multiple of 0.5)
    # - WDO$ structural 18:29:00 tail
    # - one WDO$-only session (2022-01-05)
    wdo_csv = raw_dir / "WDO$_M1_202112200900_202201051829.csv"
    wdo_sha = _write_mt5_csv(
        wdo_csv,
        [
            "2021.12.20\t09:00:00\t8107.672\t8111.921\t8091.385\t8104.131\t300\t800\t1",
            "2021.12.20\t09:01:00\t8104.000\t8106.500\t8102.500\t8105.000\t200\t600\t1",
            "2021.12.20\t18:29:00\t8100.000\t8101.000\t8099.500\t8100.500\t80\t200\t0",
            "2022.01.03\t09:00:00\t8050.000\t8052.500\t8049.000\t8051.500\t250\t700\t0",
            "2022.01.05\t09:00:00\t8040.000\t8041.500\t8039.500\t8041.000\t180\t500\t0",  # WDO$-only day
        ],
    )

    discovered = conv.discover_mt5_m1_csvs([raw_dir])
    assert len(discovered["WIN$"]) == 2
    assert len(discovered["WDO$"]) == 1

    report = conv.convert_and_audit_mt5_m1_csvs(
        win_csvs=discovered["WIN$"],
        wdo_csvs=discovered["WDO$"],
        out_parquet_dir=out_dir,
        audit_json_path=audit_json,
        audit_md_path=audit_md,
    )

    # 1. Raw CSVs untouched (read-only)
    assert win_csv_1.is_file() and conv.sha256_streaming(win_csv_1) == win_sha_1
    assert win_csv_2.is_file() and conv.sha256_streaming(win_csv_2) == win_sha_2
    assert wdo_csv.is_file() and conv.sha256_streaming(wdo_csv) == wdo_sha

    # 2. Year partitions exist and match standardized schema
    win_2021 = out_dir / "WIN$" / "year=2021" / "data.parquet"
    win_2022 = out_dir / "WIN$" / "year=2022" / "data.parquet"
    wdo_2021 = out_dir / "WDO$" / "year=2021" / "data.parquet"
    wdo_2022 = out_dir / "WDO$" / "year=2022" / "data.parquet"
    for p in (win_2021, win_2022, wdo_2021, wdo_2022):
        assert p.is_file()

    tbl = pq.read_table(win_2021)
    assert pq.read_schema(win_2021).names == [
        "datetime",
        "open",
        "high",
        "low",
        "close",
        "tickvol",
        "vol",
        "spread",
        "symbol",
        "series_type",
    ]
    assert tbl.schema.field("datetime").type == pa.timestamp("us", tz="UTC")
    assert tbl.schema.metadata[b"source_timezone"] == b"America/Sao_Paulo"
    assert tbl.schema.metadata[b"series_type"] == b"adjusted_continuous"
    assert b"rolagem" in tbl.schema.metadata[b"rollover_adjustment_warning"].lower()

    # Strictly sorted ascending UTC timestamps (09:00 BRT = 12:00 UTC)
    dts = tbl.column("datetime").to_pylist()
    assert dts == [
        datetime(2021, 12, 20, 12, 0, tzinfo=timezone.utc),
        datetime(2021, 12, 20, 12, 1, tzinfo=timezone.utc),
        datetime(2021, 12, 20, 21, 31, tzinfo=timezone.utc),
    ]
    assert set(tbl.column("symbol").to_pylist()) == {"WIN$"}
    assert set(tbl.column("series_type").to_pylist()) == {"adjusted_continuous"}

    # 3. Hygiene counters
    win_rep = report["symbols"]["WIN$"]
    assert win_rep["counts"]["raw_rows_read"] == 9
    assert win_rep["counts"]["clean_rows_written"] == 5
    assert win_rep["duplicates"]["exact_duplicates_removed"] == 1
    assert win_rep["duplicates"]["conflicting_duplicates_removed"] == 1
    assert win_rep["nulls_and_parse_errors"]["total_null_or_parse_errors"] == 1
    assert win_rep["ohlc_anomalies"]["high_lt_low"] == 1
    assert win_rep["ohlc_anomalies"]["total_invalid_ohlc_rows_dropped"] == 1
    assert win_rep["monotonicity"]["non_monotonic_raw_transitions"] == 1
    assert win_rep["informational_diagnostics"]["post_close_bars"] == 1
    assert win_rep["informational_diagnostics"]["off_official_tick_grid_bars"] == 1

    wdo_rep = report["symbols"]["WDO$"]
    assert wdo_rep["counts"]["clean_rows_written"] == 5
    assert wdo_rep["informational_diagnostics"]["off_official_tick_grid_bars"] == 1
    assert wdo_rep["costs_validated"] is False

    # 4. Session alignment
    align = report["session_alignment"]
    assert align["common_sessions"] == 2
    assert align["win_only_sessions"] == ["2022-01-04"]
    assert align["wdo_only_sessions"] == ["2022-01-05"]
    assert align["minute_alignment_on_common_sessions"]["exact_minute_matches_0900_1825"] == 3
    assert align["minute_alignment_on_common_sessions"]["expected_wdo_tail_1826_1830_bars"] == 1

    # 5. DuckDB readback + Governance + Explicit Rollover Warning in JSON & MD
    assert report["duckdb_readback_verification"]["WIN$"]["duckdb_verified_ok"] is True
    assert report["duckdb_readback_verification"]["WDO$"]["duckdb_verified_ok"] is True
    assert report["governance"]["operational_decision"] == "AGUARDAR"
    assert report["governance"]["orders_enabled"] is False
    assert report["governance"]["fail_closed"] is True
    assert report["governance"]["prumo_seed"] == 42
    assert report["governance"]["wdo_costs_validated"] is False
    assert report["governance"]["holdout_evaluated_or_modified"] is False

    saved_json = json.loads(audit_json.read_text(encoding="utf-8"))
    assert saved_json["rollover_adjustment_warning"]["series_type"] == "adjusted_continuous"
    md_text = audit_md.read_text(encoding="utf-8")
    assert "adjusted_continuous" in md_text
    assert "rolagem" in md_text.lower()
    assert "AGUARDAR" in md_text


def test_discover_prefers_consolidated_m1_and_excludes_ticks_and_old_splits(tmp_path: Path) -> None:
    d = tmp_path / "dados_hist"
    d.mkdir()
    _write_mt5_csv(d / "WIN$_M1_202112200903_202112301824.csv", ["2021.12.20\t09:03:00\t100\t105\t95\t100\t10\t20\t1"])
    _write_mt5_csv(d / "WIN$_M1_202201030900_202312281824.csv", ["2022.01.03\t09:00:00\t100\t105\t95\t100\t10\t20\t1"])
    _write_mt5_csv(d / "WIN$_M1_202401020900_202612181831.csv", ["2024.01.02\t09:00:00\t100\t105\t95\t100\t10\t20\t1"])
    _write_mt5_csv(
        d / "WIN$_M1_202112200903_202612181831.csv",
        [
            "2021.12.20\t09:03:00\t100\t105\t95\t100\t10\t20\t1",
            "2026.12.18\t18:31:00\t100\t105\t95\t100\t10\t20\t0",
        ],
    )
    _write_mt5_csv(d / "WDO$_M1_202112200900_202612181829.csv", ["2021.12.20\t09:00:00\t5000\t5005\t4995\t5000\t10\t20\t1"])
    (d / "WIN$_202612031149_202612181831.csv").write_text("<DATE>\t<TIME>\t<BID>\t<ASK>\n", encoding="utf-8")

    res = conv.discover_mt5_m1_csvs_with_exclusions([d], prefer_consolidated=True)
    assert [p.name for p in res["WIN$"]] == ["WIN$_M1_202112200903_202612181831.csv"]
    assert [p.name for p in res["WDO$"]] == ["WDO$_M1_202112200900_202612181829.csv"]
    excluded_names = {item["file_name"] for item in res["excluded_files"]}
    assert excluded_names == {
        "WIN$_202612031149_202612181831.csv",
        "WIN$_M1_202112200903_202112301824.csv",
        "WIN$_M1_202201030900_202312281824.csv",
        "WIN$_M1_202401020900_202612181831.csv",
    }
    assert all(item["original_preserved"] is True for item in res["excluded_files"])


def test_convert_fails_closed_on_safety_lock_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORDERS_ENABLED", "true")
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        conv.convert_and_audit_mt5_m1_csvs(
            win_csvs=[],
            wdo_csvs=[],
            out_parquet_dir=tmp_path / "parquet",
        )
