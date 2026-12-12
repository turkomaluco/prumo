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
    max_strategy_correlation: float = 0.70
    max_concurrent_strategies: int = 3


REQUIRED_LIMIT_FIELDS = frozenset({
    "max_daily_loss_pct",
    "max_open_risk_pct",
    "max_trades_per_day",
    "max_consecutive_losses",
    "max_spread_ticks",
    "max_quote_age_ms",
    "max_volatility_pct",
    "max_position_units",
})

NUMERIC_FLOATS = {
    "max_daily_loss_pct", "max_open_risk_pct", "max_spread_ticks", "max_volatility_pct", "max_strategy_correlation"
}
NUMERIC_INTS = {
    "max_trades_per_day", "max_consecutive_losses", "max_quote_age_ms", "max_position_units", "max_concurrent_strategies"
}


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
        elif key == "max_strategy_correlation" and value is not None and value > 1.0:
            errors.append("Limite inválido: max_strategy_correlation deve ser <= 1.0")
    for key in NUMERIC_INTS:
        value = limits_input.get(key)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value <= 0):
            errors.append(f"Limite inválido: {key}")
    limits = RiskLimits(**limits_input)
    if errors:
        blockers.extend(errors)

    missing_limits = sorted(k for k in REQUIRED_LIMIT_FIELDS if getattr(limits, k) is None)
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

    # Controles v3.1 de correlação máxima e estratégias simultâneas (Seção 10)
    if "active_strategy_correlation" in context and context.get("active_strategy_correlation") is not None:
        corr_val = context.get("active_strategy_correlation")
        if not _finite_number(corr_val) or abs(float(corr_val)) > 1.0:
            blockers.append("Contexto de risco ausente ou inválido: active_strategy_correlation")
        elif abs(float(corr_val)) > float(limits.max_strategy_correlation):
            blockers.append(
                f"Correlação entre estratégias excede o limite ({abs(float(corr_val)):.2f} > {float(limits.max_strategy_correlation):.2f})"
            )

    if "active_concurrent_strategies" in context and context.get("active_concurrent_strategies") is not None:
        conc_val = context.get("active_concurrent_strategies")
        if not isinstance(conc_val, int) or isinstance(conc_val, bool) or conc_val < 0:
            blockers.append("Contexto de risco ausente ou inválido: active_concurrent_strategies")
        elif conc_val >= int(limits.max_concurrent_strategies):
            blockers.append(
                f"Limite de estratégias simultâneas atingido ({conc_val} >= {int(limits.max_concurrent_strategies)})"
            )

    return {
        "approved": not blockers,
        "decision": "RISCO_APROVADO_PARA_SIMULACAO" if not blockers else "BLOQUEADO",
        "blockers": blockers,
        "limits": asdict(limits),
        "orders_enabled": False,
        "scope": "paper_trading_only",
    }
