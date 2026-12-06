"""Controles operacionais de risco. Falha fechada e sem qualquer envio de ordens."""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Any


@dataclass(frozen=True)
class RiskLimits:
    # Limites precisam ser fornecidos explicitamente; None significa não configurado.
    max_daily_loss_pct: float | None = None
    max_open_risk_pct: float | None = None
    max_trades_per_day: int | None = None
    max_consecutive_losses: int | None = None
    max_spread_ticks: float | None = None
    max_quote_age_ms: int | None = None
    max_volatility_pct: float | None = None
    max_position_units: int | None = None


NUMERIC_FLOATS = {
    "max_daily_loss_pct", "max_open_risk_pct", "max_spread_ticks", "max_volatility_pct"
}
NUMERIC_INTS = {"max_trades_per_day", "max_consecutive_losses", "max_quote_age_ms", "max_position_units"}


def _finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def evaluate_operational_risk(raw_limits: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Avalia limites diários/exposição/mercado. Sem política completa, bloqueia."""
    if not isinstance(raw_limits, dict):
        raw_limits = {}
    if not isinstance(context, dict):
        context = {}
    blockers: list[str] = []
    errors: list[str] = []
    known = set(RiskLimits.__dataclass_fields__)
    limits_input = {k: v for k, v in raw_limits.items() if k in known}
    for key in NUMERIC_FLOATS:
        value = limits_input.get(key)
        if value is not None and (not _finite_number(value) or value <= 0):
            errors.append(f"Limite inválido: {key}")
    for key in NUMERIC_INTS:
        value = limits_input.get(key)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value <= 0):
            errors.append(f"Limite inválido: {key}")
    limits = RiskLimits(**limits_input)
    if errors:
        blockers.extend(errors)

    required_limits = known
    missing_limits = sorted(k for k in required_limits if getattr(limits, k) is None)
    if missing_limits:
        blockers.append("Política de risco incompleta: " + ", ".join(missing_limits))

    required_context = {
        "daily_pnl_pct": ("number",),
        "open_risk_pct": ("number",),
        "proposed_risk_pct": ("number",),
        "trades_today": ("int",),
        "consecutive_losses": ("int",),
        "spread_ticks": ("number",),
        "quote_age_ms": ("int",),
        "volatility_pct": ("number",),
        "proposed_units": ("int",),
        "kill_switch_active": ("bool",),
    }
    clean: dict[str, Any] = {}
    for key, (kind,) in required_context.items():
        value = context.get(key)
        valid = (
            isinstance(value, bool) if kind == "bool" else
            isinstance(value, int) and not isinstance(value, bool) and value >= 0 if kind == "int" else
            _finite_number(value) and (key == "daily_pnl_pct" or value >= 0)
        )
        if not valid:
            blockers.append(f"Contexto de risco ausente ou inválido: {key}")
        else:
            clean[key] = value

    if clean.get("kill_switch_active") is True:
        blockers.append("Kill switch ativo")
    if not missing_limits and not errors and len(clean) == len(required_context):
        checks = [
            (clean["daily_pnl_pct"] <= -limits.max_daily_loss_pct, "Limite de perda diária atingido"),
            (clean["open_risk_pct"] + clean["proposed_risk_pct"] > limits.max_open_risk_pct, "Exposição de risco excede o limite"),
            (clean["trades_today"] >= limits.max_trades_per_day, "Limite de operações diárias atingido"),
            (clean["consecutive_losses"] >= limits.max_consecutive_losses, "Limite de perdas consecutivas atingido"),
            (clean["spread_ticks"] > limits.max_spread_ticks, "Spread acima do limite"),
            (clean["quote_age_ms"] > limits.max_quote_age_ms, "Cotação desatualizada para risco operacional"),
            (clean["volatility_pct"] > limits.max_volatility_pct, "Volatilidade acima do limite"),
            (clean["proposed_units"] > limits.max_position_units, "Quantidade excede o limite de posição"),
        ]
        blockers.extend(message for failed, message in checks if failed)

    return {
        "approved": not blockers,
        "decision": "RISCO_APROVADO_PARA_SIMULACAO" if not blockers else "BLOQUEADO",
        "blockers": blockers,
        "limits": asdict(limits),
        "orders_enabled": False,
        "scope": "paper_trading_only",
    }
