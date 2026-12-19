"""Testes de invariância ao Holdout, quarentena, causalidade e descarte imediato para HYP-WIN-ORB-VOL-M5-0930-v1."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prumo_engine.mt5_csv_parquet_converter import STANDARD_PARQUET_SCHEMA

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "screen_win_orb_vol_m5_ex_holdout.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("screen_win_orb_vol_m5_ex_holdout", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_synthetic_orb_win_parquet(
    out_root: Path,
    sessions: list[tuple[str, float, float, int, bool]],
) -> None:
    """Grava partições anuais sintéticas WIN$ (09:00-11:30 BRT = 150 min) com OR e rompimento M5."""
    brt = timezone(timedelta(hours=-3))
    by_year: dict[int, list[tuple[datetime, float, float, float, float, int, int, int]]] = {}
    for day_iso, base_price, vol_step, vol_mult, do_breakout in sessions:
        yr = int(day_iso[:4])
        y, m, d = map(int, day_iso.split("-"))
        price = base_price
        for i in range(150):
            hh, mm = divmod(540 + i, 60)
            dt_utc = datetime(y, m, d, hh, mm, 0, tzinfo=brt).astimezone(timezone.utc)
            o = price
            if i < 30:
                # Faixa de abertura 09:00-09:29 oscilando em torno de base_price
                c = base_price * (1.0 + (vol_step if i % 2 == 0 else -vol_step))
                vol = 300
            elif do_breakout and i == 34:
                # Fecha a 1ª barra M5 (09:30-09:34) rompendo acima do OR com volume elevado
                c = base_price * (1.0 + vol_step * 4.0)
                vol = 300 * vol_mult
            elif do_breakout and i in (39, 44):
                # Reverte levemente em H1/H2 para testar descarte determinístico
                c = price * (1.0 - vol_step * 0.5)
                vol = 300
            else:
                c = o * (1.0 + (vol_step * 0.3 if i % 2 == 0 else -vol_step * 0.3))
                vol = 300
            h = max(o, c) * 1.0002
            lo = min(o, c) * 0.9998
            by_year.setdefault(yr, []).append((dt_utc, o, h, lo, c, 100, vol, 0))
            price = c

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


def test_orb_vol_m5_holdout_quarantine_invariance_and_discard_rule(tmp_path: Path) -> None:
    mod = _load_mod()
    pq_a = tmp_path / "pq_a"
    pq_b = tmp_path / "pq_b"

    # 12 pregões elegíveis com volatilidade crescente (para disparar RV_{t-1} > mediana) + rompimentos
    eligible_days = [
        "2024-09-02", "2024-09-03", "2024-09-04", "2024-09-05", "2024-09-06", "2024-09-09",
        "2024-09-10", "2024-09-11", "2024-09-12", "2024-09-13", "2024-09-16", "2024-09-17",
    ]
    clean = [
        (d, 150000.0, 0.0003 + idx * 0.0001, 3 if idx >= 6 else 1, idx >= 6)
        for idx, d in enumerate(eligible_days)
    ]

    # Quarentena (2024-09-27, 2025-06-03, 2025-08-21) + Holdouts (2026-02-10, 2026-12-01)
    blocked_a = [
        ("2024-09-27", 150000.0, 0.0004, 1, False),
        ("2025-06-03", 150000.0, 0.0004, 1, False),
        ("2025-08-21", 150000.0, 0.0004, 1, False),
        ("2026-02-10", 160000.0, 0.0004, 1, False),
        ("2026-12-01", 165000.0, 0.0004, 1, False),
    ]
    blocked_b = [
        ("2024-09-27", 150000.0, 0.0250, 10, True),
        ("2025-06-03", 150000.0, 0.0250, 10, True),
        ("2025-08-21", 150000.0, 0.0250, 10, True),
        ("2026-02-10", 160000.0, 0.0300, 10, True),
        ("2026-12-01", 165000.0, 0.0300, 10, True),
    ]

    _write_synthetic_orb_win_parquet(pq_a, clean + blocked_a)
    _write_synthetic_orb_win_parquet(pq_b, clean + blocked_b)

    rep_a = mod.run_win_orb_vol_screening(
        pq_a, out_json=None, out_md=None, lookback_sessions=5, n_bootstrap=100, n_permutations=100
    )
    rep_b = mod.run_win_orb_vol_screening(
        pq_b, out_json=None, out_md=None, lookback_sessions=5, n_bootstrap=100, n_permutations=100
    )

    assert rep_a["coverage"]["total_win_sessions_in_store"] == 17
    assert rep_a["coverage"]["excluded_holdout_and_embargo_sessions"] == 2
    assert rep_a["coverage"]["quarantined_gap_sessions_excluded"] == 3
    assert rep_a["coverage"]["eligible_sessions_loaded_incl_warmup"] == 12

    # Invariância exata: mutação extrema em Holdout e quarentena produz ZERO alteração
    assert rep_a["horizons"] == rep_b["horizons"]
    assert rep_a["hypothesis_id"] == "HYP-WIN-ORB-VOL-M5-0930-v1"
    assert len(rep_a["preregistration_sha256"]) == 64
    assert rep_a["governance"]["operational_decision"] == "AGUARDAR"
    assert rep_a["governance"]["formal_hypothesis_decision"] == "FAMILIA_ENCERRADA_EM_AGUARDAR"
    assert rep_a["governance"]["orders_enabled"] is False
    assert rep_a["governance"]["entry_permitted"] is False
    assert rep_a["governance"]["holdout_touched"] is False
    assert rep_a["governance"]["holdout_bars_used"] == 0
    assert rep_a["governance"]["quarantined_bars_used"] == 0
    assert rep_a["governance"]["wdo_costs_validated"] is False

    assert len(rep_a["horizons"]) == 2
    assert rep_a["horizons"][0]["n_signals"] >= 1
    assert rep_a["horizons"][1]["n_signals"] >= 1


def test_orb_vol_m5_fails_closed_on_safety_lock_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_mod()
    monkeypatch.setenv("PRUMO_ORDERS_ENABLED", "true")
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        mod.run_win_orb_vol_screening(tmp_path, out_json=None, out_md=None)
