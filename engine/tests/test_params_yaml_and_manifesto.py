"""Validação automatizada de schema, travas e especificações B3 em config/params.yaml e MANIFESTO_PRUMO_QUANT.md."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from prumo_engine import broker_costs, research_ledger, safety

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFESTO_PATH = REPO_ROOT / "MANIFESTO_PRUMO_QUANT.md"
THRESHOLDS_YAML_PATH = REPO_ROOT / "governance" / "policies" / "validation_thresholds.yaml"
PARAMS_YAML_PATH = REPO_ROOT / "config" / "params.yaml"
ORIGINAL_PARAMS_PATH = REPO_ROOT / "config" / "original-parameters.json"

EXPECTED_MANIFESTO_SHA256 = "0e49531956801fd3d57a896a48cb1f0d63b0bcc38618e2b88840a982ffd51b42"
EXPECTED_THRESHOLDS_SHA256 = "8d93d078640efc8d23e315709157710075f9af7bdde8722f15627d12b67866ac"
EXPECTED_PARAMS_YAML_SHA256 = "141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c"
EXPECTED_ORIGINAL_PARAMS_SHA256 = "cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe"


def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if val.startswith("[") and val.endswith("]"):
        return json.loads(val)
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    lower = val.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in {"null", "~"}:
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
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-not-found]

        loaded = yaml.safe_load(text)
        assert isinstance(loaded, dict)
        return loaded
    except ImportError:
        pass

    # Parser determinístico zero-dependências para YAML estruturado (mapas aninhados, escalares e listas JSON inline)
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        assert indent % 2 == 0, f"Indentação YAML inválida na linha {lineno}: {line!r}"
        assert ":" in stripped, f"Linha YAML sem ':' na linha {lineno}: {line!r}"
        key, rest = stripped.split(":", 1)
        key = key.strip()
        rest = rest.strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if rest == "":
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _parse_yaml_scalar(rest)
    return root


def test_constitutional_files_sha256_and_manifesto_sections() -> None:
    assert MANIFESTO_PATH.is_file(), "MANIFESTO_PRUMO_QUANT.md ausente"
    assert THRESHOLDS_YAML_PATH.is_file(), "governance/policies/validation_thresholds.yaml ausente"
    assert PARAMS_YAML_PATH.is_file(), "config/params.yaml ausente"
    assert ORIGINAL_PARAMS_PATH.is_file(), "config/original-parameters.json ausente"
    assert (REPO_ROOT / "docs" / "archive" / "MANIFESTO_PRUMO_QUANT_lean_v1_2026-12-11.md").is_file()

    got_manifesto = hashlib.sha256(MANIFESTO_PATH.read_bytes()).hexdigest()
    got_thresholds = hashlib.sha256(THRESHOLDS_YAML_PATH.read_bytes()).hexdigest()
    got_params = hashlib.sha256(PARAMS_YAML_PATH.read_bytes()).hexdigest()
    got_orig = hashlib.sha256(ORIGINAL_PARAMS_PATH.read_bytes()).hexdigest()

    assert got_manifesto == EXPECTED_MANIFESTO_SHA256
    assert got_thresholds == EXPECTED_THRESHOLDS_SHA256
    assert got_params == EXPECTED_PARAMS_YAML_SHA256
    assert got_orig == EXPECTED_ORIGINAL_PARAMS_SHA256

    manifesto_text = MANIFESTO_PATH.read_text(encoding="utf-8")
    for heading in (
        "## 1. Identidade, Missão e Princípio Soberano",
        "## 2. Governança Documental e Padronização de Nomenclatura",
        "## 5. Especificações dos Mercados, Custos e Rolagem B3",
        "## 8. Validation Engine e Limiares Estatísticos Congelados",
        "## 11. Orçamento Computacional e Engenharia para Hardware Local",
        "## 14. Proibições Absolutas e Anexo Operacional",
    ):
        assert heading in manifesto_text, f"Seção ausente no Manifesto v3.1: {heading}"

    repro = research_ledger.build_reproducibility_manifest(REPO_ROOT, REPO_ROOT / "config")
    assert repro["config_sha256"]["manifesto_md"] == EXPECTED_MANIFESTO_SHA256
    assert repro["config_sha256"]["validation_thresholds_yaml"] == EXPECTED_THRESHOLDS_SHA256
    assert repro["config_sha256"]["params_yaml"] == EXPECTED_PARAMS_YAML_SHA256
    assert repro["config_sha256"]["original_parameters_json"] == EXPECTED_ORIGINAL_PARAMS_SHA256


def test_params_yaml_schema_safety_locks_and_b3_specs() -> None:
    cfg = _load_yaml(PARAMS_YAML_PATH)

    required_top_keys = {
        "meta",
        "safety",
        "runtime",
        "contracts",
        "data_hygiene",
        "stage1_execution_and_costs",
        "stage2_statistical_validation",
        "stage3_out_of_sample",
        "stage4_paper_and_guardians",
        "stage5_gate",
    }
    assert required_top_keys.issubset(cfg.keys())

    # Meta & estado padrão
    assert cfg["meta"]["schema"] == "prumo-params-v3.1"
    assert cfg["meta"]["default_decision"] == "AGUARDAR"

    # Travas invioláveis (Seção 1 do Manifesto)
    s = cfg["safety"]
    assert s["python_hashseed"] == 42
    assert s["prumo_seed"] == 42
    assert s["numpy_seed"] == 42
    assert s["fail_closed"] is True
    assert s["orders_enabled"] is False
    assert s["entry_permitted_default"] is False
    assert s["require_validated_costs"] is True
    assert s["require_hash_match"] is True

    # Runtime compatível com 8 GB RAM
    rt = cfg["runtime"]
    assert rt["timezone"] == "America/Sao_Paulo"
    assert rt["storage_format"] == "parquet"
    assert rt["parquet_compression"] == "zstd"
    assert rt["duckdb_memory_limit"] == "1GB"
    assert rt["duckdb_threads"] == 2

    # Especificações oficiais B3 (WIN e WDO) alinhadas ao núcleo Python
    win = cfg["contracts"]["WIN"]
    wdo = cfg["contracts"]["WDO"]
    official_win = broker_costs.OFFICIAL_B3_CONTRACT_SPECS["WIN"]
    official_wdo = broker_costs.OFFICIAL_B3_CONTRACT_SPECS["WDO"]

    assert win["underlying"] == "IND"
    assert win["contract_multiplier_pct"] == 20
    assert float(win["point_value_brl"]) == official_win["point_value"] == 0.20
    assert float(win["tick_size_points"]) == official_win["tick_size"] == 5.0
    assert float(win["tick_value_brl"]) == official_win["tick_value_brl"] == 1.00
    assert win["session_brt"] == ["09:00", "18:25"]
    assert win["compulsory_flat_brt"] == "18:10"
    assert win["expiry_months"] == ["G", "J", "M", "Q", "V", "Z"]
    assert win["costs_validated"] is True

    assert wdo["underlying"] == "DOL"
    assert wdo["notional_usd"] == 10000
    assert float(wdo["point_value_brl"]) == official_wdo["point_value"] == 10.00
    assert float(wdo["tick_size_points"]) == official_wdo["tick_size"] == 0.5
    assert float(wdo["tick_value_brl"]) == official_wdo["tick_value_brl"] == 5.00
    assert wdo["session_brt"] == ["09:00", "18:30"]
    assert wdo["compulsory_flat_brt"] == "18:15"
    assert len(wdo["expiry_months"]) == 12
    assert wdo["costs_validated"] is False  # WDO permanece bloqueado até auditoria real SINACOR

    # Coerência com os estágios 1 a 5 do Manifesto
    st1 = cfg["stage1_execution_and_costs"]
    assert st1["raw_horizons_minutes"] == [1, 5, 15, 60]
    assert st1["slippage"]["stress_multipliers"] == [1.0, 2.0, 3.0]
    assert float(st1["intraday_risk"]["daily_stop_brl"]) > 0

    st2 = cfg["stage2_statistical_validation"]
    assert st2["use_cumulative_trial_ledger"] is True
    assert float(st2["dsr_min"]) >= 0.95
    assert float(st2["cpcv"]["positive_path_rate_min"]) >= 0.60
    assert float(st2["pbo"]["max_pbo"]) <= 0.10
    assert float(st2["mintrl"]["oos_multiplier"]) >= 1.2
    assert st2["mintrl"]["dominant_sample_criterion"] is True
    assert float(st2["stability"]["param_perturbation_pct"]) == 5.0
    assert float(st2["stability"]["max_top5_trades_pnl_pct"]) == 50.0

    st3 = cfg["stage3_out_of_sample"]
    assert int(st3["min_oos_trades_floor"]) >= 30
    assert st3["require_mintrl_satisfied"] is True
    assert set(st3["required_regimes"]) == {"volatility", "trend_vs_range", "session_window", "expiry_proximity"}

    st4 = cfg["stage4_paper_and_guardians"]
    assert st4["drift_monitor"]["action_on_drift"] == "DRIFT_ALERT"
    assert int(st4["feed_guardians"]["feed_age_ceiling_ms"]) == safety.FEED_AGE_CEILING_MS == 5000
    assert st4["feed_guardians"]["deduplicate_reconnect_events"] is True
    assert st4["feed_guardians"]["reconcile_simulated_positions"] is True

    st5 = cfg["stage5_gate"]
    assert st5["require_all_previous_stages"] is True
    assert st5["require_costs_validated"] is True
    assert st5["require_drift_clear"] is True
    assert st5["require_data_integrity"] is True
    assert st5["fallback_decision"] == "AGUARDAR"
