"""Testes unitarios e negativos (fail-closed) para `scripts/build_win_micro_m1.py`.

Cobre:
- Separacao exata de buy_trades, sell_trades, neutral_120_trades, quote_only_count e crossed_or_zero_count.
- Calculo exato de buy_vol, sell_vol, delta_vol = buy_vol - sell_vol e spread_median_pts apenas em ticks validos.
- Exclusao/bloqueio fail-closed de series continuas sem L1 (`WIN$N_ticks.parquet`).
- Bloqueio fail-closed de contratos `WDO/SINACOR`.
- Bloqueio fail-closed de bits fora de `0x047E` (sem gravar Parquet corrompido).
- Bloqueio fail-closed de `memory_limit > 2.5 GB`.
"""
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

import build_win_micro_m1 as micro_mod  # noqa: E402


def _write_ticks(path: Path, rows: list[tuple[int, float, float, int, int]]) -> Path:
    """rows: list of (time_msc, bid, ask, volume, flags)."""
    table = pa.table(
        {
            "time_msc": pa.array([r[0] for r in rows], type=pa.int64()),
            "bid": pa.array([r[1] for r in rows], type=pa.float64()),
            "ask": pa.array([r[2] for r in rows], type=pa.float64()),
            "last": pa.array([r[1] for r in rows], type=pa.float64()),
            "volume": pa.array([r[3] for r in rows], type=pa.uint64()),
            "volume_real": pa.array([float(r[3]) for r in rows], type=pa.float64()),
            "flags": pa.array([r[4] for r in rows], type=pa.uint32()),
        }
    )
    pq.write_table(table, path, compression="ZSTD")
    return path


def test_build_win_micro_m1_segregation_delta_vol_and_spread_median(tmp_path: Path):
    # Dois minutos no epoch_ms (2026-12-15 10:00 BRT -> 13:00 UTC e 10:01 BRT -> 13:01 UTC)
    # 2026-12-15 10:00:00 UTC = 1797328800000 ms
    m0 = 1_797_328_800_000
    m1 = m0 + 60_000

    pq_in = _write_ticks(
        tmp_path / "WING27_ticks.parquet",
        [
            # Minuto 0:
            # 2 trade_buy validos (vol 10 + 5 = 15, spreads 5 e 10)
            (m0 + 100, 128500.0, 128505.0, 10, 1080),  # 1024+56
            (m0 + 200, 128500.0, 128510.0, 5, 56),     # 56
            # 1 trade_sell valido (vol 4, spread 5)
            (m0 + 300, 128500.0, 128505.0, 4, 1112),   # 1024+88
            # 1 neutro 120/1144 (vol 99 NAO entra em buy_vol/sell_vol, spread valido 15)
            (m0 + 400, 128500.0, 128515.0, 99, 1144),  # 1024+120
            # 2 quote_only (vol 50 NAO entra em trade_vol; 1 valido spread 5, 1 cruzado bid>ask)
            (m0 + 500, 128500.0, 128505.0, 50, 1026),  # 1024+2 valido
            (m0 + 600, 128510.0, 128505.0, 50, 1026),  # 1024+2 cruzado
            # 1 trade_buy com book cruzado (vol 20 NAO entra em buy_trades/buy_vol)
            (m0 + 700, 128505.0, 128505.0, 20, 1080),  # bid==ask
            # Minuto 1:
            # 1 trade_sell valido (vol 12, spread 10) + 1 reset zerado
            (m1 + 100, 128510.0, 128520.0, 12, 88),
            (m1 + 200, 0.0, 0.0, 7, 1080),
        ],
    )

    out_dir = tmp_path / "micro_m1"
    manifest_json = tmp_path / "manifest.json"
    manifest = micro_mod.build_win_micro_m1(
        input_files=[pq_in],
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
    assert manifest["governance"]["strategy_promoted"] is False

    out_pq = out_dir / "contract=WING27" / "data.parquet"
    assert out_pq.is_file()
    assert manifest["contracts"][0]["output_sha256"] == micro_mod.sha256_file_stream(out_pq)
    assert manifest["contracts"][0]["source_sha256"] == micro_mod.sha256_file_stream(pq_in)

    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone='UTC';")
    rows = con.execute(
        f"SELECT contract, buy_trades, sell_trades, neutral_120_trades, quote_only_count, "
        f"crossed_or_zero_count, buy_vol, sell_vol, delta_vol, spread_median_pts "
        f"FROM read_parquet('{out_pq.as_posix()}') ORDER BY datetime_utc;"
    ).fetchall()
    con.close()

    assert len(rows) == 2
    # Minuto 0: buy=2 (vol=15), sell=1 (vol=4), delta=11, neutral_120=1, quote_only=2, crossed=2
    # Spreads validos em m0: [5, 10, 5, 15, 5] -> mediana = 5.0
    assert rows[0] == ("WING27", 2, 1, 1, 2, 2, 15.0, 4.0, 11.0, 5.0)
    # Minuto 1: buy=0 (vol=0), sell=1 (vol=12), delta=-12, neutral_120=0, quote_only=0, crossed=1, spread=10.0
    assert rows[1] == ("WING27", 0, 1, 0, 0, 1, 0.0, 12.0, -12.0, 10.0)


def test_excludes_or_blocks_continuous_win_n_and_blocks_wdo(tmp_path: Path):
    t0 = 1_797_328_800_000
    ticks_dir = tmp_path / "ticks_dom"
    ticks_dir.mkdir()
    win_n = _write_ticks(ticks_dir / "WIN$N_ticks.parquet", [(t0, 0.0, 0.0, 5, 1080)])
    wdo = _write_ticks(ticks_dir / "WDOF27_ticks.parquet", [(t0, 5800.0, 5800.5, 5, 1080)])
    win_g = _write_ticks(ticks_dir / "WING27_ticks.parquet", [(t0, 128500.0, 128505.0, 3, 1080)])

    out_dir = tmp_path / "micro_m1"
    manifest_json = tmp_path / "manifest.json"

    # Explicitamente passar WIN$N -> bloqueio fail-closed
    with pytest.raises(ValueError, match="serie continua sem L1"):
        micro_mod.build_win_micro_m1(input_files=[win_n], out_dir=out_dir, manifest_json=manifest_json)

    # Explicitamente passar WDO -> bloqueio fail-closed
    with pytest.raises(ValueError, match="WDO/SINACOR"):
        micro_mod.build_win_micro_m1(input_files=[wdo], out_dir=out_dir, manifest_json=manifest_json)

    # Modo diretorio: pula WDO e WIN$N com registro explicito e processa apenas WING27
    manifest = micro_mod.build_win_micro_m1(ticks_dir=ticks_dir, out_dir=out_dir, manifest_json=manifest_json)
    assert manifest["status"] == "PASS"
    assert manifest["blocked_wdo_files_skipped"] == ["WDOF27_ticks.parquet"]
    assert manifest["blocked_continuous_or_non_l1_files_skipped"] == ["WIN$N_ticks.parquet"]
    assert [c["contract"] for c in manifest["contracts"]] == ["WING27"]
    assert not (out_dir / "contract=WIN$N").exists()
    assert not (out_dir / "contract=WDOF27").exists()
    assert win_g.is_file()


def test_blocks_unknown_bits_outside_0x047e_and_memory_above_cap(tmp_path: Path):
    t0 = 1_797_328_800_000
    bad_pq = _write_ticks(
        tmp_path / "WINZ26_ticks.parquet",
        [
            (t0, 128500.0, 128505.0, 5, 1080),
            (t0 + 100, 128500.0, 128505.0, 5, 2048 | 56),  # bit 0x0800 desconhecido
        ],
    )
    out_dir = tmp_path / "micro_m1"
    manifest_json = tmp_path / "manifest.json"

    with pytest.raises(ValueError, match="bits de flag desconhecidos fora de 0x047E"):
        micro_mod.build_win_micro_m1(input_files=[bad_pq], out_dir=out_dir, manifest_json=manifest_json)
    assert not (out_dir / "contract=WINZ26" / "data.parquet").exists()

    good_pq = _write_ticks(tmp_path / "WING27_ticks.parquet", [(t0, 128500.0, 128505.0, 5, 1080)])
    with pytest.raises(ValueError, match="conflito constitucional"):
        micro_mod.build_win_micro_m1(
            input_files=[good_pq],
            out_dir=out_dir,
            manifest_json=manifest_json,
            memory_limit="3GB",
        )
