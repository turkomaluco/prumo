"""Testes de segurança, isolamento de Holdout e determinismo para scripts/explore_m1_regimes.py."""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prumo_engine.mt5_csv_parquet_converter import STANDARD_PARQUET_SCHEMA

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "explore_m1_regimes.py"


def _load_explore_module():
    spec = importlib.util.spec_from_file_location("explore_m1_regimes", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_synthetic_parquet(
    out_root: Path,
    symbol: str,
    sessions: list[tuple[str, float, float]],
) -> None:
    """Grava partições anuais sintéticas (35 min por pregão, 09:00-09:34 BRT) em schema padronizado."""
    by_year: dict[int, list[tuple[datetime, float, float, float, float, int, int, int]]] = {}
    brt = timezone(timedelta(hours=-3))
    for day_iso, base_price, step_pct in sessions:
        yr = int(day_iso[:4])
        y, m, d = map(int, day_iso.split("-"))
        price = base_price
        for minute_i in range(35):
            dt_utc = datetime(y, m, d, 9, minute_i, 0, tzinfo=brt).astimezone(timezone.utc)
            o = price
            # Alterna direção para gerar variância não-nula e correlação controlada
            sign = 1.0 if (minute_i % 2 == 0) else -0.6
            c = o * (1.0 + sign * step_pct)
            h = max(o, c) * 1.0005
            lo = min(o, c) * 0.9995
            by_year.setdefault(yr, []).append((dt_utc, o, h, lo, c, 100, 500, 0))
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


def test_explore_m1_regimes_strictly_excludes_sealed_holdout_dates(tmp_path: Path) -> None:
    mod = _load_explore_module()
    pq_a = tmp_path / "pq_a"
    pq_b = tmp_path / "pq_b"

    # Mesmos pregões não-holdout em pq_a e pq_b; valores radicalmente diferentes nos pregões selados de holdout!
    win_common = [("2025-05-05", 150000.0, 0.0010), ("2025-05-06", 151000.0, 0.0012)]
    wdo_common = [("2025-05-05", 5500.0, -0.0008), ("2025-05-06", 5480.0, -0.0009)]

    win_holdout_a = [("2026-02-10", 160000.0, 0.001), ("2026-12-01", 165000.0, 0.001)]
    wdo_holdout_a = [("2026-02-10", 5600.0, -0.001), ("2026-12-01", 5700.0, -0.001)]

    # Mutação extrema nos pregões de holdout em pq_b (sinal invertido + 20x volatilidade)
    win_holdout_b = [("2026-02-10", 160000.0, 0.040), ("2026-12-01", 165000.0, 0.050)]
    wdo_holdout_b = [("2026-02-10", 5600.0, +0.040), ("2026-12-01", 5700.0, +0.050)]

    _write_synthetic_parquet(pq_a, "WIN$", win_common + win_holdout_a)
    _write_synthetic_parquet(pq_a, "WDO$", wdo_common + wdo_holdout_a)
    _write_synthetic_parquet(pq_b, "WIN$", win_common + win_holdout_b)
    _write_synthetic_parquet(pq_b, "WDO$", wdo_common + wdo_holdout_b)

    rep_a = mod.run_exploratory_analysis(pq_a, out_json=None, out_md=None)
    rep_b = mod.run_exploratory_analysis(pq_b, out_json=None, out_md=None)

    # Prova matemática: mutar pregões selados de holdout produz ZERO diferença nas métricas exploratórias
    assert rep_a["coverage"]["total_common_sessions_in_store"] == 4
    assert rep_a["coverage"]["excluded_holdout_and_embargo_sessions"] == 2
    assert rep_a["coverage"]["analyzed_common_sessions_ex_holdout"] == 2
    assert rep_a["governance"]["holdout_touched"] is False
    assert rep_a["governance"]["holdout_bars_used_in_metrics"] == 0
    assert rep_a["governance"]["operational_decision"] == "AGUARDAR"
    assert rep_a["governance"]["orders_enabled"] is False
    assert rep_a["governance"]["entry_permitted"] is False
    assert rep_a["governance"]["wdo_costs_validated"] is False

    assert rep_a["intraday_30m_profile"] == rep_b["intraday_30m_profile"]
    assert rep_a["cross_asset_return_correlations"] == rep_b["cross_asset_return_correlations"]
    # Correlação negativa nos pregões não-holdout
    assert rep_a["cross_asset_return_correlations"]["M1"]["overall"]["pearson_r"] < -0.90


def test_explore_m1_regimes_fails_closed_when_safety_lock_violated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_explore_module()
    monkeypatch.setenv("ORDERS_ENABLED", "true")
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        mod.run_exploratory_analysis(tmp_path, out_json=None, out_md=None)
