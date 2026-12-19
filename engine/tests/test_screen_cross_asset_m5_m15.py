"""Testes de invariância ao Holdout, quarentena de gaps, causalidade e fail-closed para scripts/screen_cross_asset_m5_m15.py."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prumo_engine.mt5_csv_parquet_converter import STANDARD_PARQUET_SCHEMA

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "screen_cross_asset_m5_m15.py"


def _load_screen_module():
    spec = importlib.util.spec_from_file_location("screen_cross_asset_m5_m15", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_synthetic_m1_parquet(
    out_root: Path,
    symbol: str,
    sessions: list[tuple[str, float, float, float]],
) -> None:
    """Grava partições anuais sintéticas (09:00-11:25 BRT = 146 min) com choques controlados."""
    brt = timezone(timedelta(hours=-3))
    by_year: dict[int, list[tuple[datetime, float, float, float, float, int, int, int]]] = {}
    for day_iso, base_price, base_step, shock_mult in sessions:
        yr = int(day_iso[:4])
        y, m, d = map(int, day_iso.split("-"))
        price = base_price
        for i in range(146):
            hh, mm = divmod(540 + i, 60)
            dt_utc = datetime(y, m, d, hh, mm, 0, tzinfo=brt).astimezone(timezone.utc)
            o = price
            # Padrão alternado para gerar divergências de M5/M15 acima de 1.5 sigma
            if i % 15 == 10:
                ret = base_step * shock_mult
            elif i % 15 == 11:
                ret = -base_step * (shock_mult * 0.5)
            else:
                ret = base_step if (i % 2 == 0) else -base_step * 0.8
            c = o * (1.0 + ret)
            h = max(o, c) * 1.0004
            lo = min(o, c) * 0.9996
            by_year.setdefault(yr, []).append((dt_utc, o, h, lo, c, 100, 400, 0))
            price = c

    for yr, rows in by_year.items():
        part_dir = out_root / symbol / f"year={yr}"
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
                "symbol": pa.array([symbol] * n, type=pa.string()),
                "series_type": pa.array(["adjusted_continuous"] * n, type=pa.string()),
            },
            schema=STANDARD_PARQUET_SCHEMA,
        )
        pq.write_table(tbl, part_dir / "data.parquet", compression="zstd")


def test_screen_cross_asset_holdout_and_quarantine_invariance_and_determinism(tmp_path: Path) -> None:
    mod = _load_screen_module()
    pq_a = tmp_path / "pq_a"
    pq_b = tmp_path / "pq_b"

    # 8 pregões elegíveis (2024-09-02..2024-09-11) + 1 pregão em quarentena (2024-09-27) + 2 pregões de holdout (2026-02-10, 2026-12-01)
    eligible_days = [
        "2024-09-02", "2024-09-03", "2024-09-04", "2024-09-05",
        "2024-09-06", "2024-09-09", "2024-09-10", "2024-09-11",
    ]
    win_clean = [(d, 150000.0, 0.0004, 5.0) for d in eligible_days]
    wdo_clean = [(d, 5500.0, -0.0003, 1.0) for d in eligible_days]

    # Em pq_a: valores moderados em holdout e quarentena; em pq_b: choques extremos 50x nessas datas proibidas
    win_blocked_a = [("2024-09-27", 150000.0, 0.0004, 1.0), ("2026-02-10", 160000.0, 0.0004, 1.0), ("2026-12-01", 165000.0, 0.0004, 1.0)]
    wdo_blocked_a = [("2024-09-27", 5500.0, -0.0003, 1.0), ("2026-02-10", 5600.0, -0.0003, 1.0), ("2026-12-01", 5700.0, -0.0003, 1.0)]

    win_blocked_b = [("2024-09-27", 150000.0, 0.0150, 20.0), ("2026-02-10", 160000.0, 0.0200, 20.0), ("2026-12-01", 165000.0, 0.0250, 20.0)]
    wdo_blocked_b = [("2024-09-27", 5500.0, +0.0150, 20.0), ("2026-02-10", 5600.0, +0.0200, 20.0), ("2026-12-01", 5700.0, +0.0250, 20.0)]

    _write_synthetic_m1_parquet(pq_a, "WIN$", win_clean + win_blocked_a)
    _write_synthetic_m1_parquet(pq_a, "WDO$", wdo_clean + wdo_blocked_a)
    _write_synthetic_m1_parquet(pq_b, "WIN$", win_clean + win_blocked_b)
    _write_synthetic_m1_parquet(pq_b, "WDO$", wdo_clean + wdo_blocked_b)

    rep_a = mod.run_cross_asset_screening(
        pq_a, out_json=None, out_md=None, lookback_sessions=4, n_bootstrap=100, n_permutations=100
    )
    rep_b = mod.run_cross_asset_screening(
        pq_b, out_json=None, out_md=None, lookback_sessions=4, n_bootstrap=100, n_permutations=100
    )

    assert rep_a["coverage"]["total_common_sessions_in_store"] == 11
    assert rep_a["coverage"]["excluded_holdout_and_embargo_sessions"] == 2
    assert rep_a["coverage"]["quarantined_gap_sessions_excluded"] == 1
    assert rep_a["coverage"]["eligible_sessions_loaded_incl_warmup"] == 8

    # Invariância exata + determinismo (seed=42): mutação extrema em holdout e quarentena não altera nada
    assert rep_a["candidates"] == rep_b["candidates"]
    assert rep_a["governance"]["operational_decision"] == "AGUARDAR"
    assert rep_a["governance"]["orders_enabled"] is False
    assert rep_a["governance"]["entry_permitted"] is False
    assert rep_a["governance"]["holdout_touched"] is False
    assert rep_a["governance"]["holdout_bars_used"] == 0
    assert rep_a["governance"]["quarantined_bars_used"] == 0
    assert rep_a["governance"]["wdo_costs_validated"] is False

    # Qualquer candidato envolvendo WDO$ ou spread permanece BLOQUEADO
    for cand in rep_a["candidates"]:
        assert cand["operational_decision"] == "AGUARDAR"
        assert cand["orders_enabled"] is False
        assert cand["entry_permitted"] is False
        if not cand["cost_penalty_bps"]["costs_validated"]:
            assert cand["screening_gate_decision"] == "BLOQUEADO"


def test_screen_cross_asset_fails_closed_on_safety_lock_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_screen_module()
    monkeypatch.setenv("PRUMO_ORDERS_ENABLED", "true")
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        mod.run_cross_asset_screening(tmp_path, out_json=None, out_md=None)
