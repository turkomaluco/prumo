"""Testes anti-lookahead e invariantes fail-closed da camada de microestrutura WIN.

Valida (MANIFESTO_PRUMO_QUANT.md v3.1 Secoes 6, 10, 11 e 12):
- Invariancia causal por truncamento temporal (remover minutos futuros nao altera nenhuma metrica anterior).
- Ordenacao causal e empate exato de timestamp (`time_msc` identico) sem promover evento futuro ou
  ambiguo (`120`/`1144`) a direcional (`buy`/`sell`).
- Bloqueio fail-closed de book cruzado/zerado (`bid <= 0`, `ask <= 0`, `bid >= ask`) e de `WIN$N` como L1.
- Rejeicao fail-closed de bits fora de `0x047E` e de `flags = NULL` em auditor, agregador M1 e conversor filtrado.
"""
from __future__ import annotations

import random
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

import audit_win_micro_bit1024 as aud_mod  # noqa: E402
import build_win_micro_m1 as micro_mod  # noqa: E402
import convert_win_ticks_filtered as filt_mod  # noqa: E402


def _write_ticks(
    path: Path,
    rows: list[tuple[int, float, float, int, int | None]],
) -> Path:
    """rows: (time_msc, bid, ask, volume, flags | None)."""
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
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, compression="ZSTD")
    return path


def _read_micro_rows(pq_path: Path) -> list[tuple]:
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET TimeZone='UTC';")
        return con.execute(
            f"SELECT CAST(datetime_utc AS VARCHAR), contract, buy_trades, sell_trades, "
            f"neutral_120_trades, quote_only_count, crossed_or_zero_count, "
            f"buy_vol, sell_vol, delta_vol, spread_median_pts "
            f"FROM read_parquet('{pq_path.as_posix()}') ORDER BY datetime_utc ASC;"
        ).fetchall()
    finally:
        con.close()


def test_causal_truncation_no_lookahead_and_timestamp_tie_invariance(tmp_path: Path):
    # 3 minutos consecutivos (m0, m1, m2)
    m0 = 1_797_328_800_000
    m1 = m0 + 60_000
    m2 = m0 + 120_000

    # Empate exato de timestamp em m0 + 500ms com BUY, SELL, ambiguo 1144 (vol 500) e quote_only (vol 999)
    tied_events = [
        (m0 + 500, 128500.0, 128505.0, 10, 1080),   # trade_buy
        (m0 + 500, 128500.0, 128505.0, 4, 1112),    # trade_sell
        (m0 + 500, 128500.0, 128510.0, 500, 1144),  # ambiguo 120 (NAO pode virar direcional)
        (m0 + 500, 128500.0, 128505.0, 999, 1026),  # quote_only (NAO entra em volume de trade)
    ]
    m1_events = [
        (m1 + 100, 128510.0, 128520.0, 7, 56),      # trade_buy sem bit 1024
        (m1 + 200, 128510.0, 128515.0, 12, 88),     # trade_sell sem bit 1024
        (m1 + 300, 128510.0, 128515.0, 300, 120),   # ambiguo 120 sem bit 1024
    ]
    future_m2_events = [
        (m2 + 100, 129000.0, 129005.0, 9000, 1080),  # evento futuro massivo em m2
        (m2 + 200, 129000.0, 129050.0, 1000, 1026),
    ]

    # 1) Full (m0..m2) vs Truncated (m0..m1): m0 e m1 devem ser bit-a-bit identicos (zero look-ahead)
    full_pq = _write_ticks(tmp_path / "full" / "WING27_ticks.parquet", tied_events + m1_events + future_m2_events)
    trunc_pq = _write_ticks(tmp_path / "trunc" / "WING27_ticks.parquet", tied_events + m1_events)

    out_full = tmp_path / "out_full"
    out_trunc = tmp_path / "out_trunc"
    micro_mod.build_win_micro_m1(input_files=[full_pq], out_dir=out_full, manifest_json=tmp_path / "m_full.json")
    micro_mod.build_win_micro_m1(input_files=[trunc_pq], out_dir=out_trunc, manifest_json=tmp_path / "m_trunc.json")

    rows_full = _read_micro_rows(out_full / "contract=WING27" / "data.parquet")
    rows_trunc = _read_micro_rows(out_trunc / "contract=WING27" / "data.parquet")
    assert len(rows_full) == 3
    assert len(rows_trunc) == 2
    assert rows_full[:2] == rows_trunc

    # Confirma que 1144 (vol 500) e quote_only (vol 999) nao contaminaram buy/sell/delta_vol em m0
    m0_row = rows_trunc[0]
    assert m0_row[2:10] == (1, 1, 1, 1, 0, 10.0, 4.0, 6.0)
    # Confirma que 120 (vol 300) nao contaminou buy/sell/delta_vol em m1
    m1_row = rows_trunc[1]
    assert m1_row[2:10] == (1, 1, 1, 0, 0, 7.0, 12.0, -5.0)

    # 2) Embaralhamento deterministico (seed=42) nos empates de timestamp produz exatamente o mesmo agregado
    rng = random.Random(42)
    shuffled_ties = list(tied_events)
    rng.shuffle(shuffled_ties)
    shuf_pq = _write_ticks(tmp_path / "shuf" / "WING27_ticks.parquet", shuffled_ties + m1_events)
    out_shuf = tmp_path / "out_shuf"
    micro_mod.build_win_micro_m1(input_files=[shuf_pq], out_dir=out_shuf, manifest_json=tmp_path / "m_shuf.json")
    assert _read_micro_rows(out_shuf / "contract=WING27" / "data.parquet") == rows_trunc

    # 3) No conversor filtrado, 120/1144 vai exclusivamente para quarentena e nunca para l1_clean
    out_filt = tmp_path / "out_filt"
    res_f = filt_mod.convert_win_ticks_filtered(
        input_files=[trunc_pq], out_dir=out_filt, manifest_json=tmp_path / "m_filt.json"
    )
    assert res_f["contracts"][0]["counts"]["quarantine_ambiguous_120"] == 2
    con = duckdb.connect(":memory:")
    try:
        clean_cores = [
            int(r[0])
            for r in con.execute(
                f"SELECT DISTINCT core_flag FROM read_parquet('{(out_filt / 'contract=WING27' / 'l1_clean.parquet').as_posix()}')"
            ).fetchall()
        ]
    finally:
        con.close()
    assert 120 not in clean_cores


def test_fail_closed_crossed_or_zero_book_and_win_n_blocked_as_l1(tmp_path: Path):
    m0 = 1_797_328_800_000

    # Todos os vetores de book invalido/cruzado/zerado sem nenhuma linha L1 valida
    all_bad_pq = _write_ticks(
        tmp_path / "WING27_ticks.parquet",
        [
            (m0 + 100, 0.0, 128505.0, 5, 1080),       # bid <= 0
            (m0 + 200, -5.0, 128505.0, 5, 1080),      # bid < 0
            (m0 + 300, 128500.0, 0.0, 5, 1112),       # ask <= 0
            (m0 + 400, 128500.0, -5.0, 5, 1112),      # ask < 0
            (m0 + 500, 128505.0, 128505.0, 5, 1080),  # bid == ask
            (m0 + 600, 128510.0, 128505.0, 5, 1112),  # bid > ask
        ],
    )
    out_m1 = tmp_path / "micro_bad"
    out_filt = tmp_path / "filt_bad"

    with pytest.raises(ValueError, match="nenhum tick com livro L1 valido"):
        micro_mod.build_win_micro_m1(input_files=[all_bad_pq], out_dir=out_m1, manifest_json=tmp_path / "mb.json")
    assert not (out_m1 / "contract=WING27" / "data.parquet").exists()

    with pytest.raises(ValueError, match="0 linhas L1 limpas"):
        filt_mod.convert_win_ticks_filtered(input_files=[all_bad_pq], out_dir=out_filt, manifest_json=tmp_path / "fb.json")
    assert not (out_filt / "contract=WING27" / "l1_clean.parquet").exists()

    # WIN$N (serie continua trade-only sem L1) bloqueado fail-closed nos dois pipelines
    win_n_pq = _write_ticks(
        tmp_path / "WIN$N_ticks.parquet",
        [(m0 + 100, 0.0, 0.0, 10, 1080)],
    )
    with pytest.raises(ValueError, match="serie continua sem L1"):
        micro_mod.build_win_micro_m1(input_files=[win_n_pq], out_dir=out_m1, manifest_json=tmp_path / "mwn.json")
    with pytest.raises(ValueError, match="serie trade-only continua sem L1"):
        filt_mod.convert_win_ticks_filtered(input_files=[win_n_pq], out_dir=out_filt, manifest_json=tmp_path / "fwn.json")


@pytest.mark.parametrize(
    "bad_flag",
    [
        None,        # NULL flag
        1,           # bit 0x0001 fora de 0x047E
        0x0080 | 56, # bit 0x0080 (128) fora de 0x047E
        0x0800 | 88, # bit 0x0800 (2048) fora de 0x047E
    ],
)
def test_rejects_unknown_bits_outside_0x047e_and_null_flags_across_pipeline(tmp_path: Path, bad_flag: int | None):
    m0 = 1_797_328_800_000
    pq_path = _write_ticks(
        tmp_path / "WINZ26_ticks.parquet",
        [
            (m0 + 100, 128500.0, 128505.0, 5, 1080),
            (m0 + 200, 128500.0, 128505.0, 5, bad_flag),
        ],
    )

    # 1) Auditor retorna BLOQUEADO e exit code 2
    aud_out = tmp_path / "aud.json"
    assert aud_mod.main(["--input", str(pq_path), "--out-json", str(aud_out)]) == 2
    rep = aud_mod.run_audit_win_micro_bit1024(input_files=[pq_path], out_json=aud_out)
    assert rep["status"] == "BLOQUEADO"
    assert rep["totals"]["quarantine_unknown_bits"] == 1
    assert rep["governance"]["orders_enabled"] is False

    # 2) Agregador M1 falha fechado sem gravar Parquet
    out_m1 = tmp_path / "m1"
    with pytest.raises(ValueError, match="bits de flag desconhecidos fora de 0x047E"):
        micro_mod.build_win_micro_m1(input_files=[pq_path], out_dir=out_m1, manifest_json=tmp_path / "m1.json")
    assert not (out_m1 / "contract=WINZ26" / "data.parquet").exists()

    # 3) Conversor filtrado falha fechado sem gravar Parquet
    out_filt = tmp_path / "filt"
    with pytest.raises(ValueError, match="bits de flag fora de 0x047E"):
        filt_mod.convert_win_ticks_filtered(input_files=[pq_path], out_dir=out_filt, manifest_json=tmp_path / "f.json")
    assert not (out_filt / "contract=WINZ26" / "l1_clean.parquet").exists()
