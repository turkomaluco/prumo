from pathlib import Path
import pytest

from scripts.prumo_io_contract import (
    audit_m1_csv,
    compute_run_hash,
    is_overnight_eligible,
    params_snapshot_hash,
    parse_time_brt,
    semantic_hash,
)

HEADER = "time_brt,open,high,low,close,tick_volume,spread,real_volume\n"


def _write_csv(tmp_path: Path, body: str, bom: bool = False) -> Path:
    p = tmp_path / "WING27_M1_20261223.csv"
    enc = "utf-8-sig" if bom else "utf-8"
    p.write_text(HEADER + body, encoding=enc)
    return p


def test_parse_time_brt_with_and_without_offset():
    dt = parse_time_brt("2026.12.23 08:50")
    assert dt.utcoffset().total_seconds() == -3 * 3600
    assert parse_time_brt("2026-12-23T08:50:00-03:00") == dt
    with pytest.raises(ValueError):
        parse_time_brt("2026-12-23T08:50:00")


def test_bom_and_early_close_session_is_complete(tmp_path: Path):
    p = _write_csv(
        tmp_path,
        "2026.12.23 15:59,100,101,99,100,10,0,100\n2026.12.23 16:00,100,101,99,100,10,0,100\n",
        bom=True,
    )
    audit = audit_m1_csv(p, close_hhmm="16:00")
    assert audit.status_sessao == "COMPLETA"
    assert is_overnight_eligible(audit) is True


def test_synthetic_gap_blocks_overnight(tmp_path: Path):
    p = _write_csv(
        tmp_path,
        "2026.12.23 15:24,169795,169805,169750,169785,248,0,2478\n"
        "2026.12.23 15:31,169820,169820,169820,169820,76,0,9219\n",
    )
    audit = audit_m1_csv(p, close_hhmm="18:25")
    assert audit.status_sessao == "GAP_DETECTADO"
    assert "gap_15_24_15_31" in audit.missing_intervals
    assert is_overnight_eligible(audit) is False


@pytest.mark.parametrize(
    "field,new_val",
    [
        ("strategy_ast_hash", "ast_v2"),
        ("params_hash", "par_v2"),
        ("manifest_hash", "man_v2"),
        ("cost_table_version", "inter_2026_12_v2"),
        ("seed", 43),
        ("pythonhashseed", "43"),
    ],
)
def test_run_hash_mutation_and_reproducibility(field: str, new_val):
    base_kw = dict(
        strategy_ast_hash=semantic_hash("def f(x): return x + 1\n"),
        params_hash=params_snapshot_hash({"k": 1}),
        manifest_hash="man_v1",
        cost_table_version="inter_2026_12_v1",
        seed=42,
        pythonhashseed="42",
    )
    h1 = compute_run_hash(**base_kw)
    h2 = compute_run_hash(**base_kw)
    assert h1 == h2
    mutated = compute_run_hash(**{**base_kw, field: new_val})
    assert h1 != mutated