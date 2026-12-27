import os
from pathlib import Path
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_params_yaml_and_env_locks_are_intact():
    params_path = REPO_ROOT / "config" / "params.yaml"
    data = yaml.safe_load(params_path.read_text(encoding="utf-8"))

    assert data["meta"]["default_decision"] == "AGUARDAR"
    safety = data["safety"]
    assert safety["python_hashseed"] == 42
    assert safety["prumo_seed"] == 42
    assert safety["fail_closed"] is True
    assert safety["orders_enabled"] is False
    assert safety["entry_permitted_default"] is False
    assert safety["require_validated_costs"] is True
    assert safety["require_hash_match"] is True

    assert data["contracts"]["WIN"]["session_brt"][1] == "18:25"
    assert data["contracts"]["WDO"]["costs_validated"] is False

    for var, expected in (
        ("PRUMO_ORDERS_ENABLED", "false"),
        ("PRUMO_FAIL_CLOSED", "true"),
        ("PRUMO_SEED", "42"),
        ("PYTHONHASHSEED", "42"),
    ):
        val = os.environ.get(var)
        if val is not None:
            assert val.lower() == expected