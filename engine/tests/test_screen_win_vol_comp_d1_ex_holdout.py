"""Testes de invariância ao Holdout, quarentena, não-salto em fronteira e descarte imediato para HYP-WIN-VOL-COMP-D1-v1."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prumo_engine.mt5_csv_parquet_converter import STANDARD_PARQUET_SCHEMA

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "screen_win_vol_comp_d1_ex_holdout.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("screen_win_vol_comp_d1_ex_holdout", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_synthetic_d1_win_parquet(
    out_root: Path,
    sessions: list[tuple[str, float, float, float, bool]],
) -> None:
    """Grava barras M1 sintéticas (09:00, 12:00, 18:24 e opcionalmente pós-fechamento 18:31) por pregão."""
    brt = timezone(timedelta(hours=-3))
    by_year: dict[int, list[tuple[datetime, float, float, float, float, int, int, int]]] = {}
    for day_iso, open_px, range_pct, close_ret_pct, include_post_close in sessions:
        yr = int(day_iso[:4])
        y, m, d = map(int, day_iso.split("-"))
        hi = open_px * (1.0 + range_pct * 0.6)
        lo = open_px * (1.0 - range_pct * 0.4)
        cl = open_px * (1.0 + close_ret_pct)
        cl = min(hi, max(lo, cl))
        pts = [
            (9, 0, open_px, max(open_px, hi), min(open_px, lo), open_px),
            (18, 24, open_px, hi, lo, cl),
        ]
        if include_post_close:
            # Barra pós-fechamento extrema às 18:31 que DEVE ser descartada pelo filtro 09:00-18:25
            pts.append((18, 31, open_px * 1.30, open_px * 1.35, open_px * 1.25, open_px * 1.32))
        for hh, mm, o, h, l_px, c in pts:
            dt_utc = datetime(y, m, d, hh, mm, 0, tzinfo=brt).astimezone(timezone.utc)
            by_year.setdefault(yr, []).append((dt_utc, o, h, l_px, c, 100, 500, 0))

    for yr, rows in by_year.items():
        part_dir = out_root / "WIN$" / f"year={yr}"
        part_dir.mkdir(parents=True, exist_ok=True)
        n = len(rows)
        tbl = pa.table(
            {
                "datetime": pa.array([r[0] for r in rows], type=pa.timestamp("us", tz="UTC")),
                "open": pa.array([r[1] for r in rows], type=pa.float64()),
                "high": pa.array([r[2] for r in rows], type=pa.float64()),
                "low": pa.array([r[3] for r in rows], type=pa.float64()),
                "close": pa.array([r[4] for r in rows], type=pa.float64()),
                "tickvol": pa.array([r[5] for r in rows], type=pa.int64()),
                "vol": pa.array([r[6] for r in rows], type=pa.int64()),
                "spread": pa.array([r[7] for r in rows], type=pa.int32()),
                "symbol": pa.array(["WIN$"] * n, type=pa.string()),
                "series_type": pa.array(["adjusted_continuous"] * n, type=pa.string()),
            },
            schema=STANDARD_PARQUET_SCHEMA,
        )
        pq.write_table(tbl, part_dir / "data.parquet", compression="zstd")


def test_vol_comp_d1_holdout_quarantine_post_close_invariance_and_boundary_skip(tmp_path: Path) -> None:
    mod = _load_mod()
    pq_a = tmp_path / "pq_a"
    pq_b = tmp_path / "pq_b"

    # 10 pregões elegíveis: 6 normais (range 2%) + 2 comprimidos (range 0.5%) + 2 pós-quarentena
    clean = [
        ("2024-09-16", 150000.0, 0.020, +0.005, False),
        ("2024-09-17", 150000.0, 0.022, -0.004, False),
        ("2024-09-18", 150000.0, 0.018, +0.003, False),
        ("2024-09-19", 150000.0, 0.021, -0.002, False),
        ("2024-09-20", 150000.0, 0.019, +0.004, False),
        ("2024-09-23", 150000.0, 0.020, +0.003, False),
        ("2024-09-24", 150000.0, 0.005, +0.002, True),   # Comprimido + barra 18:31 ignorada -> sinal para 2024-09-25
        ("2024-09-25", 150000.0, 0.025, -0.003, False),  # Trade t+1 de 2024-09-24 (range 2.5%, não comprimido)
        ("2024-09-26", 150000.0, 0.004, +0.002, False),  # Comprimido logo ANTES de 2024-09-27 (quarentena!) -> deve pular transição!
        ("2024-09-30", 150000.0, 0.018, +0.010, False),  # Pós-quarentena (não pode ser usado como t+1 de 2024-09-26)
    ]

    # Quarentena (2024-09-27) + Holdouts (2026-02-10, 2026-12-01)
    blocked_a = [
        ("2024-09-27", 150000.0, 0.010, +0.001, False),
        ("2026-02-10", 160000.0, 0.010, +0.001, False),
        ("2026-12-01", 165000.0, 0.010, +0.001, False),
    ]
    blocked_b = [
        ("2024-09-27", 150000.0, 0.150, +0.100, True),
        ("2026-02-10", 160000.0, 0.200, -0.150, True),
        ("2026-12-01", 165000.0, 0.250, +0.200, True),
    ]

    _write_synthetic_d1_win_parquet(pq_a, clean + blocked_a)
    _write_synthetic_d1_win_parquet(pq_b, clean + blocked_b)

    rep_a = mod.run_win_vol_comp_d1_screening(
        pq_a, out_json=None, out_md=None, lookback_sessions=5, n_bootstrap=100, n_permutations=100
    )
    rep_b = mod.run_win_vol_comp_d1_screening(
        pq_b, out_json=None, out_md=None, lookback_sessions=5, n_bootstrap=100, n_permutations=100
    )

    assert rep_a["coverage"]["total_win_sessions_in_store"] == 13
    assert rep_a["coverage"]["excluded_holdout_and_embargo_sessions"] == 2
    assert rep_a["coverage"]["quarantined_gap_sessions_excluded"] == 1
    assert rep_a["coverage"]["eligible_sessions_loaded_incl_warmup"] == 10
    assert rep_a["coverage"]["post_close_bars_discarded_in_eligible"] == 1
    # A transição 2024-09-26 -> 2024-09-30 atravessa 2024-09-27 em quarentena e foi pulada!
    assert rep_a["coverage"]["skipped_boundary_transitions_across_excluded_dates"] == 1
    assert rep_a["results"]["n_signals"] == 1

    # Invariância exata: mutação extrema em Holdout e quarentena produz ZERO alteração
    assert rep_a["results"] == rep_b["results"]
    assert rep_a["governance"]["operational_decision"] == "AGUARDAR"
    assert rep_a["governance"]["formal_hypothesis_decision"] == "FAMILIA_ENCERRADA_EM_AGUARDAR"
    assert rep_a["governance"]["orders_enabled"] is False
    assert rep_a["governance"]["entry_permitted"] is False
    assert rep_a["governance"]["holdout_touched"] is False
    assert rep_a["governance"]["holdout_bars_used"] == 0
    assert rep_a["governance"]["quarantined_bars_used"] == 0


def test_vol_comp_d1_fails_closed_on_safety_lock_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_mod()
    monkeypatch.setenv("ORDERS_ENABLED", "true")
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        mod.run_win_vol_comp_d1_screening(tmp_path, out_json=None, out_md=None)
