"""Contrato formal de validação do arquivo declarativo config/params.yaml (Ciclo A)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from prumo_engine import broker_costs, safety

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFESTO_PATH = REPO_ROOT / "MANIFESTO_PRUMO_QUANT.md"
THRESHOLDS_YAML_PATH = REPO_ROOT / "governance" / "policies" / "validation_thresholds.yaml"
PARAMS_YAML_PATH = REPO_ROOT / "config" / "params.yaml"
ORIGINAL_PARAMS_PATH = REPO_ROOT / "config" / "original-parameters.json"

EXPECTED_MANIFESTO_SHA256 = "0e49531956801fd3d57a896a48cb1f0d63b0bcc38618e2b88840a982ffd51b42"
EXPECTED_THRESHOLDS_SHA256 = "8d93d078640efc8d23e315709157710075f9af7bdde8722f15627d12b67866ac"
EXPECTED_PARAMS_YAML_SHA256 = "141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c"
EXPECTED_ORIGINAL_PARAMS_SHA256 = "cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe"


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if val.startswith("[") and val.endswith("]"):
        return json.loads(val)
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in {"null", "~"}:
        return None
    try:
        return int(val)
    except ValueError:
        pass
    try:
        return float(val)
    except ValueError:
        return val


def _load_yaml(path: Path) -> dict[str, Any]:
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        key, rest = stripped.split(":", 1)
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if rest.strip() == "":
            child: dict[str, Any] = {}
            parent[key.strip()] = child
            stack.append((indent, child))
        else:
            parent[key.strip()] = _parse_scalar(rest)
    return root


def test_params_yaml_contract_frozen_locks_and_wdo_blocked() -> None:
    cfg = _load_yaml(PARAMS_YAML_PATH)

    # Travas congeladas
    assert cfg["meta"]["schema"] == "prumo-params-v3.1"
    assert cfg["meta"]["default_decision"] == "AGUARDAR"
    assert cfg["safety"]["python_hashseed"] == 42
    assert cfg["safety"]["prumo_seed"] == 42
    assert cfg["safety"]["numpy_seed"] == 42
    assert cfg["safety"]["fail_closed"] is True
    assert cfg["safety"]["orders_enabled"] is False
    assert cfg["safety"]["entry_permitted_default"] is False
    assert cfg["safety"]["require_validated_costs"] is True

    # Especificações WIN e WDO
    win = cfg["contracts"]["WIN"]
    wdo = cfg["contracts"]["WDO"]
    assert float(win["point_value_brl"]) == 0.20
    assert float(win["tick_size_points"]) == 5.0
    assert float(win["tick_value_brl"]) == 1.00
    assert win["session_brt"] == ["09:00", "18:25"]
    assert win["costs_validated"] is True

    assert float(wdo["point_value_brl"]) == 10.00
    assert float(wdo["tick_size_points"]) == 0.5
    assert float(wdo["tick_value_brl"]) == 5.00
    assert wdo["session_brt"] == ["09:00", "18:30"]
    assert wdo["costs_validated"] is False

    # Confirma alinhamento 1:1 com catálogo auditado de custos em config/broker-cost-profiles.json
    win_cost = broker_costs.resolve_broker_costs(REPO_ROOT / "config", symbol="WIN", broker_id="inter")
    wdo_cost = broker_costs.resolve_broker_costs(REPO_ROOT / "config", symbol="WDO", broker_id="inter")
    assert win_cost["validated"] is True
    assert wdo_cost["validated"] is False

    # Portão determinístico bloqueia WDO quando costs_validated == false
    gate_wdo = safety.evaluate_gate(
        {
            "real_market_data": True,
            "feed_healthy": True,
            "feed_age_ms": 50,
            "max_feed_age_ms": cfg["stage4_paper_and_guardians"]["feed_guardians"]["feed_age_ceiling_ms"],
            "out_of_sample_validated": True,
            "calibrated_probability": True,
            "positive_net_edge": True,
            "costs_validated_for_contract": bool(wdo["costs_validated"]),
            "risk_limits_ok": True,
            "kill_switch_active": False,
            "manual_arming_active": True,
            "drift_clear": True,
            "data_integrity_ok": True,
        }
    )
    assert gate_wdo["decision"] == "BLOQUEADO"
    assert gate_wdo["entry_permitted"] is False
    assert gate_wdo["order_execution_enabled"] is False
    assert any("Custos específicos do contrato não validados" in b for b in gate_wdo["blockers"])


def test_params_yaml_contract_validation_thresholds_and_immutable_files() -> None:
    import hashlib

    cfg = _load_yaml(PARAMS_YAML_PATH)
    st2 = cfg["stage2_statistical_validation"]
    assert float(st2["dsr_min"]) == 0.95
    assert st2["block_bootstrap"]["enabled"] is True
    assert int(st2["block_bootstrap"]["block_size"]) == 5
    assert float(st2["block_bootstrap"]["p_value_max"]) == 0.05
    assert st2["mintrl"]["dominant_sample_criterion"] is True
    assert int(st2["cpcv"]["folds"]) == 10
    assert float(st2["cpcv"]["embargo_pct"]) == 0.01
    assert float(st2["cpcv"]["positive_path_rate_min"]) == 0.60
    assert float(st2["pbo"]["max_pbo"]) == 0.10
    assert float(st2["mintrl"]["oos_multiplier"]) == 1.2
    assert float(st2["stability"]["param_perturbation_pct"]) == 5.0
    assert float(st2["stability"]["max_top5_trades_pnl_pct"]) == 50.0

    th = _load_yaml(THRESHOLDS_YAML_PATH)
    assert th["meta"]["manifesto_version"] == "v3.1"
    assert float(th["statistical_validation"]["pbo_max"]) == 0.10
    assert float(th["statistical_validation"]["mintrl_oos_multiplier"]) == 1.2
    assert float(th["statistical_validation"]["cost_and_slippage_stress_pct"]) == 25.0
    assert float(th["hardware_budget"]["max_ram_gb_per_process"]) == 2.5
    assert int(th["hardware_budget"]["max_workers"]) == 2

    dm = cfg["stage4_paper_and_guardians"]["drift_monitor"]
    assert dm["method"] == "page_hinkley"
    assert int(dm["min_samples"]) == 30
    assert float(dm["threshold_sigmas"]) == 3.0

    assert hashlib.sha256(MANIFESTO_PATH.read_bytes()).hexdigest() == EXPECTED_MANIFESTO_SHA256
    assert hashlib.sha256(THRESHOLDS_YAML_PATH.read_bytes()).hexdigest() == EXPECTED_THRESHOLDS_SHA256
    assert hashlib.sha256(PARAMS_YAML_PATH.read_bytes()).hexdigest() == EXPECTED_PARAMS_YAML_SHA256
    assert hashlib.sha256(ORIGINAL_PARAMS_PATH.read_bytes()).hexdigest() == EXPECTED_ORIGINAL_PARAMS_SHA256
