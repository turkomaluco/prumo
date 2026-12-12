"""Carregador fail-closed em runtime da política congelada `governance/policies/validation_thresholds.yaml`.

Manifesto Prumo Quant v3.1 (Seções 2, 8, 9, 10 e 11):
- Fonte única em runtime para limiares estatísticos, drift e orçamento de hardware.
- Falha fechado (`RuntimeError`) se o arquivo estiver ausente, corrompido ou tentar afrouxar
  qualquer piso/teto congelado da v3.1.
- Zero dependências externas (compatível com o sidecar PyInstaller leve de ~12 MB).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

# Pisos/tetos constitucionais v3.1 invioláveis (o YAML pode endurecer, nunca afrouxar)
_MIN_DSR = 0.95
_MAX_PBO = 0.10
_MIN_MINTRL_MULTIPLIER = 1.2
_MIN_CPCV_POSITIVE_RATE = 0.60
_MIN_EMBARGO_PCT = 0.01
_MIN_COST_STRESS_PCT = 25.0
_MAX_TOP5_TRADES_PCT = 50.0
_MAX_RAM_GB = 2.5
_MAX_WORKERS = 2


def default_thresholds_path() -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    return root / "governance" / "policies" / "validation_thresholds.yaml"


def _parse_yaml_scalar(raw: str) -> Any:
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


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            raise RuntimeError(f"Linha YAML inválida em validation_thresholds.yaml: {raw_line!r}")
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        key, rest = stripped.split(":", 1)
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if rest.strip() == "":
            child: dict[str, Any] = {}
            parent[key.strip()] = child
            stack.append((indent, child))
        else:
            parent[key.strip()] = _parse_yaml_scalar(rest)
    return root


def load_validation_thresholds(path: Path | None = None) -> dict[str, Any]:
    """Lê e valida `governance/policies/validation_thresholds.yaml` em runtime (fail-closed)."""
    target = path or default_thresholds_path()
    if not target.is_file():
        raise RuntimeError(f"Política congelada v3.1 ausente (fail-closed): {target}")

    raw_bytes = target.read_bytes()
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    try:
        data = _parse_simple_yaml(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Falha ao interpretar validation_thresholds.yaml: {exc}") from exc

    for section in ("meta", "safety_locks", "statistical_validation", "drift_monitor", "hardware_budget"):
        if not isinstance(data.get(section), dict):
            raise RuntimeError(f"Seção obrigatória ausente em validation_thresholds.yaml: {section}")

    meta = data["meta"]
    if meta.get("manifesto_version") != "v3.1":
        raise RuntimeError(f"Versão de manifesto incompatível em validation_thresholds.yaml: {meta.get('manifesto_version')!r}")

    locks = data["safety_locks"]
    if (
        locks.get("prumo_seed") != 42
        or locks.get("pythonhashseed") != 42
        or locks.get("fail_closed") is not True
        or locks.get("orders_enabled") is not False
        or locks.get("default_decision") != "AGUARDAR"
    ):
        raise RuntimeError("Travas de segurança violadas em validation_thresholds.yaml (fail-closed)")

    sv = data["statistical_validation"]
    if float(sv.get("dsr_min", 0.0)) < _MIN_DSR:
        raise RuntimeError(f"Afrouxamento proibido em validation_thresholds.yaml: dsr_min < {_MIN_DSR}")
    if float(sv.get("pbo_max", 1.0)) > _MAX_PBO:
        raise RuntimeError(f"Afrouxamento proibido em validation_thresholds.yaml: pbo_max > {_MAX_PBO}")
    if float(sv.get("mintrl_oos_multiplier", 0.0)) < _MIN_MINTRL_MULTIPLIER:
        raise RuntimeError(f"Afrouxamento proibido em validation_thresholds.yaml: mintrl_oos_multiplier < {_MIN_MINTRL_MULTIPLIER}")
    if float(sv.get("cpcv_positive_path_rate_min", 0.0)) < _MIN_CPCV_POSITIVE_RATE:
        raise RuntimeError(f"Afrouxamento proibido em validation_thresholds.yaml: cpcv_positive_path_rate_min < {_MIN_CPCV_POSITIVE_RATE}")
    if float(sv.get("cpcv_embargo_pct_min", 0.0)) < _MIN_EMBARGO_PCT:
        raise RuntimeError(f"Afrouxamento proibido em validation_thresholds.yaml: cpcv_embargo_pct_min < {_MIN_EMBARGO_PCT}")
    if float(sv.get("cost_and_slippage_stress_pct", 0.0)) < _MIN_COST_STRESS_PCT:
        raise RuntimeError(f"Afrouxamento proibido em validation_thresholds.yaml: cost_and_slippage_stress_pct < {_MIN_COST_STRESS_PCT}")
    if float(sv.get("max_top5_trades_pnl_pct", 100.0)) > _MAX_TOP5_TRADES_PCT:
        raise RuntimeError(f"Afrouxamento proibido em validation_thresholds.yaml: max_top5_trades_pnl_pct > {_MAX_TOP5_TRADES_PCT}")
    if sv.get("require_profitable_under_cost_stress") is not True:
        raise RuntimeError("Afrouxamento proibido em validation_thresholds.yaml: require_profitable_under_cost_stress != true")

    hb = data["hardware_budget"]
    if float(hb.get("max_ram_gb_per_process", 99.0)) > _MAX_RAM_GB:
        raise RuntimeError(f"Afrouxamento proibido em validation_thresholds.yaml: max_ram_gb_per_process > {_MAX_RAM_GB}")
    if int(hb.get("max_workers", 99)) > _MAX_WORKERS:
        raise RuntimeError(f"Afrouxamento proibido em validation_thresholds.yaml: max_workers > {_MAX_WORKERS}")
    if hb.get("isolate_research_from_monitoring") is not True:
        raise RuntimeError("Afrouxamento proibido em validation_thresholds.yaml: isolate_research_from_monitoring != true")

    data["_source_path"] = str(target)
    data["_sha256"] = sha256_hex
    return data
