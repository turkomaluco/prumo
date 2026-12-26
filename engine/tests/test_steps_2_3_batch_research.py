import importlib
import os
import random
from pathlib import Path
import pytest


def _assert_frozen_runtime_guards() -> None:
    assert os.environ.get("PRUMO_SEED") == "42"
    assert os.environ.get("PYTHONHASHSEED") == "42"
    assert os.environ.get("PRUMO_FAIL_CLOSED") == "true"
    assert os.environ.get("PRUMO_ORDERS_ENABLED") == "false"


def _make_win_bars(count: int = 2400) -> list[dict[str, object]]:
    rng = random.Random(42)
    bars: list[dict[str, object]] = []
    px = 130000.0
    for idx in range(count):
        leg = (idx // 10) % 2
        drift = 45.0 if leg == 0 else -45.0
        step = drift + rng.uniform(-8.0, 8.0)
        o = round(px, 2)
        c = round(max(100000.0, px + step), 2)
        h = round(max(o, c) + 20.0, 2)
        lo = round(min(o, c) - 20.0, 2)
        vol_pct = round(((h - lo) / c) * 100.0, 6)
        day_offset = idx // 100
        slot = idx % 100
        hh = 9 + (slot // 12)
        mm = (slot % 12) * 5
        bars.append(
            {
                "timestamp": f"2026-11-{3 + day_offset:02d}T{hh:02d}:{mm:02d}:00-03:00",
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": 250.0 + idx,
                "volatility_pct": vol_pct,
            }
        )
        px = c
    return bars


def test_step2_load_ohlcv_csv_sorts_and_deduplicates_deterministically(tmp_path: Path) -> None:
    _assert_frozen_runtime_guards()
    from prumo_engine import batch_research as br

    csv_path = tmp_path / "win_step2.csv"
    rows = ["timestamp,open,high,low,close,volume"]
    for idx in range(32):
        hh = 9 + ((idx * 5) // 60)
        mm = (idx * 5) % 60
        px = 130000 + idx * 10
        rows.append(f"2026-11-03T{hh:02d}:{mm:02d}:00-03:00,{px},{px + 25},{px - 20},{px + 5},100")

    rows.append("2026-11-03T09:05:00-03:00,130010,130050,129990,130040,220")
    rows.insert(1, "2026-11-03T09:10:00-03:00,130020,130060,130000,130055,180")
    rows.append("2026-11-03T09:00:00-03:00,130000,130035,129980,130022,160")
    csv_path.write_text("\n".join(rows), encoding="utf-8")

    loaded = br.load_ohlcv_csv(csv_path)
    assert len(loaded) == 32
    assert [b["timestamp"] for b in loaded] == sorted(b["timestamp"] for b in loaded)
    assert loaded[0]["timestamp"] == "2026-11-03T09:00:00-03:00"
    assert loaded[0]["close"] == 130022.0
    assert loaded[1]["timestamp"] == "2026-11-03T09:05:00-03:00"
    assert loaded[1]["close"] == 130040.0


def test_step2_load_ohlcv_csv_rejects_fewer_than_30_valid_bars(tmp_path: Path) -> None:
    _assert_frozen_runtime_guards()
    from prumo_engine import batch_research as br

    csv_path = tmp_path / "win_too_short.csv"
    rows = ["timestamp,open,high,low,close,volume"]
    for idx in range(29):
        mm = idx * 5
        px = 130000 + idx * 5
        rows.append(f"2026-11-03T09:{mm:02d}:00-03:00,{px},{px + 15},{px - 15},{px + 5},50")
    csv_path.write_text("\n".join(rows), encoding="utf-8")

    with pytest.raises(ValueError, match=r"29 barras.*30"):
        br.load_ohlcv_csv(csv_path)


def test_step3_run_research_cycle_builds_real_matrix_and_keeps_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_frozen_runtime_guards()
    db_dir = tmp_path / "prumo_db"
    db_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PRUMO_DATA_DIR", str(db_dir))

    from prumo_engine import storage as st
    from prumo_engine import batch_research as br

    importlib.reload(st)
    importlib.reload(br)

    bars = _make_win_bars(count=2400)
    report = br.run_research_cycle(
        bars=bars,
        symbol="WIN",
        window_bars=600,
        step_bars=200,
        max_windows=8,
        use_ai_audit=False,
    )

    assert report["orders_enabled"] is False
    assert report["completed_windows_total"] == 8
    assert report["effective_trials"] == max(len(br.BASELINE_CANDIDATE_GRID), 8)
    t_rows, m_cols = report["returns_matrix_shape"]
    assert t_rows >= 12
    assert m_cols == len(br.BASELINE_CANDIDATE_GRID)

    validation = report["validation"]
    assert validation is not None
    assert validation["orders_enabled"] is False
    for key in ("psr", "dsr", "min_trl", "cpcv", "pbo", "profit_concentration", "parametric_stability", "approved", "blockers"):
        assert key in validation
    assert validation["parametric_stability"] is not None
    assert validation["dsr"]["n_trials"] == report["effective_trials"]

def test_step2_load_ohlcv_csv_timestamp_close_causal_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_frozen_runtime_guards()
    monkeypatch.setenv("PYTHONHASHSEED", "42")
    csv_path = tmp_path / "win_close_only.csv"
    lines = ["timestamp,close"]
    for idx in range(35):
        mm = idx * 5
        hh = 9 + (mm // 60)
        rem_m = mm % 60
        px = 130000.0 + idx * 10.0
        lines.append(f"2026-11-04T{hh:02d}:{rem_m:02d}:00-03:00,{px:.2f}")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    from prumo_engine import batch_research as br

    importlib.reload(br)
    bars = br.load_ohlcv_csv(csv_path)
    assert len(bars) == 35
    for bar in bars:
        assert bar["open"] == bar["close"]
        assert bar["high"] == bar["close"]
        assert bar["low"] == bar["close"]
        assert bar["volatility_pct"] == 0.0


def test_batch_research_rejects_sealed_holdout_override_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_frozen_runtime_guards()
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "prumo_db"))
    from prumo_engine import batch_research as br
    from prumo_engine.holdout_guard import HoldoutAccessError

    bars = _make_win_bars(count=60)

    # 1. Política de Holdout ausente -> bloqueia em fail-closed mesmo com allow_sealed_holdout_once=True
    with pytest.raises((HoldoutAccessError, FileNotFoundError)):
        br.run_research_cycle(
            bars=bars,
            symbol="WIN",
            allow_sealed_holdout_once=True,
            holdout_policy_path=tmp_path / "missing_holdout.yaml",
        )

    # 2. Datas dentro do Holdout selado expanded_m1_win (2026-11-24..2026-12-16) sem motivo auditado -> bloqueia
    holdout_bars = [
        {**b, "timestamp": f"2026-12-01T{9 + (i // 12):02d}:{(i % 12) * 5:02d}:00-03:00"}
        for i, b in enumerate(bars)
    ]
    with pytest.raises(HoldoutAccessError):
        br.run_research_cycle(
            bars=holdout_bars,
            symbol="WIN",
            boundary_profile="expanded_m1_win",
            allow_sealed_holdout_once=True,
            holdout_audit_reason=None,
        )

