"""Testes de invariância ao Holdout, quarentena, remoção de Top-5/winsorização e fail-closed para scripts/audit_win_mom_m15_outliers.py."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prumo_engine.mt5_csv_parquet_converter import STANDARD_PARQUET_SCHEMA

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "audit_win_mom_m15_outliers.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("audit_win_mom_m15_outliers", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_synthetic_win_parquet(
    out_root: Path,
    sessions: list[tuple[str, float, float, float]],
) -> None:
    """Grava partições anuais sintéticas WIN$ (09:00-11:45 BRT = 166 min)."""
    brt = timezone(timedelta(hours=-3))
    by_year: dict[int, list[tuple[datetime, float, float, float, float, int, int, int]]] = {}
    for day_iso, base_price, base_step, shock_mult in sessions:
        yr = int(day_iso[:4])
        y, m, d = map(int, day_iso.split("-"))
        price = base_price
        for i in range(166):
            hh, mm = divmod(540 + i, 60)
            dt_utc = datetime(y, m, d, hh, mm, 0, tzinfo=brt).astimezone(timezone.utc)
            o = price
            if i % 15 == 10:
                ret = base_step * shock_mult
            elif i % 15 == 11:
                ret = base_step * 2.0
            else:
                ret = base_step if (i % 2 == 0) else -base_step * 0.75
            c = o * (1.0 + ret)
            h = max(o, c) * 1.0004
            lo = min(o, c) * 0.9996
            by_year.setdefault(yr, []).append((dt_utc, o, h, lo, c, 120, 500, 0))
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


def test_outlier_audit_holdout_quarantine_invariance_and_top5_removal(tmp_path: Path) -> None:
    mod = _load_mod()
    pq_a = tmp_path / "pq_a"
    pq_b = tmp_path / "pq_b"

    # 16 pregões elegíveis para gerar >= 10 trades M15 10:00-11:00
    eligible_days = [
        "2024-09-02", "2024-09-03", "2024-09-04", "2024-09-05", "2024-09-06",
        "2024-09-09", "2024-09-10", "2024-09-11", "2024-09-12", "2024-09-13",
        "2024-09-16", "2024-09-17", "2024-09-18", "2024-09-19", "2024-09-20",
        "2024-09-23",
    ]
    clean = [(d, 150000.0, 0.0003, 6.0 if idx % 3 != 0 else 10.0) for idx, d in enumerate(eligible_days)]

    # Quarentena (2024-09-27, 2025-06-03, 2025-08-21) + Holdouts (2026-02-10, 2026-12-01)
    blocked_a = [
        ("2024-09-27", 150000.0, 0.0003, 1.0),
        ("2025-06-03", 150000.0, 0.0003, 1.0),
        ("2025-08-21", 150000.0, 0.0003, 1.0),
        ("2026-02-10", 160000.0, 0.0003, 1.0),
        ("2026-12-01", 165000.0, 0.0003, 1.0),
    ]
    blocked_b = [
        ("2024-09-27", 150000.0, 0.0200, 30.0),
        ("2025-06-03", 150000.0, 0.0200, 30.0),
        ("2025-08-21", 150000.0, 0.0200, 30.0),
        ("2026-02-10", 160000.0, 0.0250, 30.0),
        ("2026-12-01", 165000.0, 0.0250, 30.0),
    ]

    _write_synthetic_win_parquet(pq_a, clean + blocked_a)
    _write_synthetic_win_parquet(pq_b, clean + blocked_b)

    rep_a = mod.run_outlier_sensitivity_audit(
        pq_a, out_json=None, out_md=None, lookback_sessions=10, n_bootstrap=100, n_permutations=100
    )
    rep_b = mod.run_outlier_sensitivity_audit(
        pq_b, out_json=None, out_md=None, lookback_sessions=10, n_bootstrap=100, n_permutations=100
    )

    assert rep_a["coverage"]["total_win_sessions_in_store"] == 21
    assert rep_a["coverage"]["excluded_holdout_and_embargo_sessions"] == 2
    assert rep_a["coverage"]["quarantined_gap_sessions_excluded"] == 3
    assert rep_a["coverage"]["eligible_sessions_loaded_incl_warmup"] == 16

    # Invariância matemática: mutação extrema em holdout e quarentena produz ZERO alteração
    assert rep_a["scenarios"] == rep_b["scenarios"]
    assert rep_a["distribution_diagnostics"] == rep_b["distribution_diagnostics"]
    assert rep_a["governance"]["operational_decision"] == "AGUARDAR"
    assert rep_a["governance"]["orders_enabled"] is False
    assert rep_a["governance"]["entry_permitted"] is False
    assert rep_a["governance"]["holdout_touched"] is False
    assert rep_a["governance"]["holdout_bars_used"] == 0
    assert rep_a["governance"]["quarantined_bars_used"] == 0
    assert rep_a["governance"]["wdo_costs_validated"] is False

    by_id = {sc["scenario_id"]: sc for sc in rep_a["scenarios"]}
    assert set(by_id.keys()) == {
        "baseline_raw",
        "remove_top5_outliers",
        "winsor_p95",
        "winsor_p99",
        "winsor_mad_3sigma",
    }
    n_base = by_id["baseline_raw"]["n_signals"]
    assert n_base >= 6
    assert by_id["remove_top5_outliers"]["n_signals"] == n_base - 5
    assert by_id["winsor_p95"]["n_signals"] == n_base
    assert by_id["winsor_p99"]["n_signals"] == n_base
    assert by_id["winsor_mad_3sigma"]["n_signals"] == n_base


def test_outlier_audit_fails_closed_on_safety_lock_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_mod()
    monkeypatch.setenv("FAIL_CLOSED", "false")
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        mod.run_outlier_sensitivity_audit(tmp_path, out_json=None, out_md=None)
