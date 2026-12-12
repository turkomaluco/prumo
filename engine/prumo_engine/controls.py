"""Controles guardados NO SERVIDOR: política de risco aprovada e kill switch persistente.

O chamador (UI/API) não define os limites: só pode propor limites mais restritivos que os aprovados.
Sem política aprovada, tudo bloqueia.
"""
from __future__ import annotations

import math
from typing import Any

from .risk_controls import NUMERIC_FLOATS, NUMERIC_INTS, RiskLimits, evaluate_operational_risk
from .safety import FEED_AGE_CEILING_MS
from .storage import get_state, record_event, set_state

POLICY_KEY = "risk_policy_v1"
KILL_KEY = "kill_switch_v1"

__all__ = [
    "FEED_AGE_CEILING_MS",
    "KILL_KEY",
    "POLICY_KEY",
    "effective_limits",
    "get_policy",
    "kill_switch_active",
    "set_kill_switch",
    "set_policy",
]


def get_policy() -> dict[str, Any] | None:
    return get_state(POLICY_KEY)


def set_policy(limits: dict[str, Any]) -> dict[str, Any]:
    """Valida (mesmas regras do avaliador) e persiste. Política incompleta é recusada."""
    if not isinstance(limits, dict):
        raise ValueError("Política deve ser um objeto")
    unknown = set(limits) - set(RiskLimits.__dataclass_fields__)
    if unknown:
        raise ValueError("Limites desconhecidos: " + ", ".join(sorted(unknown)))
    probe_context = {
        "daily_pnl_pct": 0, "open_risk_pct": 0, "proposed_risk_pct": 0, "trades_today": 0,
        "consecutive_losses": 0, "spread_ticks": 0, "quote_age_ms": 0, "volatility_pct": 0,
        "proposed_units": 0, "kill_switch_active": False,
    }
    check = evaluate_operational_risk(limits, probe_context)
    structural = [b for b in check["blockers"] if b.startswith(("Limite inválido", "Política de risco incompleta"))]
    if structural:
        raise ValueError("; ".join(structural))
    if limits["max_quote_age_ms"] > FEED_AGE_CEILING_MS:
        raise ValueError(f"Limite inválido: max_quote_age_ms excede o teto do servidor ({FEED_AGE_CEILING_MS} ms)")
    clean = {k: limits[k] for k in RiskLimits.__dataclass_fields__ if k in limits}
    set_state(POLICY_KEY, clean)
    record_event("risk_policy_set", clean)
    return clean


def effective_limits(client_limits: Any) -> tuple[dict[str, Any] | None, list[str]]:
    """Política aprovada no servidor; o cliente só pode APERTAR (nunca afrouxar) os limites."""
    policy = get_policy()
    if policy is None:
        return None, ["Política de risco não aprovada no servidor (PUT /api/v1/policy/risk)"]
    merged = dict(policy)
    notes: list[str] = []
    if isinstance(merged.get("max_quote_age_ms"), int) and merged["max_quote_age_ms"] > FEED_AGE_CEILING_MS:
        merged["max_quote_age_ms"] = FEED_AGE_CEILING_MS
        notes.append(f"max_quote_age_ms limitado ao teto do servidor ({FEED_AGE_CEILING_MS} ms)")
    if isinstance(client_limits, dict):
        for key, value in client_limits.items():
            if key not in merged:
                continue
            ok_type = (
                isinstance(value, (int, float)) and not isinstance(value, bool)
                if key in NUMERIC_FLOATS else
                isinstance(value, int) and not isinstance(value, bool)
                if key in NUMERIC_INTS else False
            )
            if not ok_type or not math.isfinite(value) or value <= 0:
                notes.append(f"Limite do cliente ignorado (inválido): {key}")
            elif value < merged[key]:
                merged[key] = value
            elif value > merged[key]:
                notes.append(f"Limite do cliente mais frouxo que a política foi ignorado: {key}")
    return merged, notes


def kill_switch_active() -> bool:
    return bool(get_state(KILL_KEY, False))


def set_kill_switch(active: bool) -> bool:
    if type(active) is not bool:
        raise ValueError("active deve ser booleano")
    set_state(KILL_KEY, active)
    record_event("kill_switch", {"active": active})
    return active
