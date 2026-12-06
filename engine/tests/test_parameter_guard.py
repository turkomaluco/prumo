from pathlib import Path
from prumo_engine.parameter_guard import verify_snapshot

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_original_parameter_snapshot_matches_pinned_sha256():
    result = verify_snapshot(PROJECT_ROOT / "config")
    assert result["ok"] is True
    assert result["reason"] == "verified"


def test_modified_snapshot_is_detected(tmp_path):
    (tmp_path / "original-parameters.json").write_text("{}", encoding="utf-8")
    (tmp_path / "original-parameters.sha256").write_text("0" * 64, encoding="utf-8")
    result = verify_snapshot(tmp_path)
    assert result["ok"] is False
    assert result["reason"] == "snapshot_changed"
