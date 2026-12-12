"""Portão fail-closed: sem evidência verificável, o resultado é AGUARDAR."""
from __future__ import annotations

from dataclasses import dataclass, asdict
import os
from typing import Any


def assert_runtime_safety_locks() -> dict[str, Any]:
    """Verifica travas ambientais congeladas do Manifesto (fail-closed em caso de tentativa de afrouxamento)."""
    violations: list[str] = []

    for env_key in ("PRUMO_SEED", "PYTHONHASHSEED"):
        val = os.getenv(env_key)
        if val is not None and val.strip() != "" and val.strip() != "42":
            violations.append(f"{env_key}={val!r} viola seed fixa 42")

    for env_key in ("PRUMO_FAIL_CLOSED", "FAIL_CLOSED"):
        val = os.getenv(env_key)
        if val is not None and val.strip() != "" and val.strip().lower() not in {"1", "true", "yes"}:
            violations.append(f"{env_key}={val!r} viola fail_closed=true")

    for env_key in ("PRUMO_ORDERS_ENABLED", "ORDERS_ENABLED"):
        val = os.getenv(env_key)
        if val is not None and val.strip() != "" and val.strip().lower() not in {"0", "false", "no"}:
            violations.append(f"{env_key}={val!r} viola orders_enabled=false")

    if violations:
        raise RuntimeError("Violação de travas permanentes do Manifesto: " + "; ".join(violations))

    return {
        "seed": 42,
        "fail_closed": True,
        "orders_enabled": False,
        "entry_permitted": False,
        "default_decision": "AGUARDAR",
        "locks_valid": True,
    }


@dataclass(frozen=True)
class Evidence:
    real_market_data: bool = False
    feed_healthy: bool = False
    feed_age_ms: int | None = None
    max_feed_age_ms: int = 2_000
    out_of_sample_validated: bool = False
    calibrated_probability: bool = False
    positive_net_edge: bool = False
    costs_validated_for_contract: bool = False
    risk_limits_ok: bool = False
    kill_switch_active: bool = True
    manual_arming_active: bool = False
    drift_clear: bool = True
    data_integrity_ok: bool = True


FEED_AGE_CEILING_MS = 5_000  # teto do servidor: o chamador não pode declarar uma tolerância maior


def evaluate_gate(
    raw: dict[str, Any],
    server_kill_switch: bool = False,
    server_drift_detected: bool = False,
    server_breaker_tripped: bool = False,
) -> dict[str, Any]:
    """Nunca autoriza entrada apenas por score ou saída de IA.

    As evidências booleanas ainda são DECLARADAS pelo chamador até existir feed/validação real
    no servidor; por isso o kill switch persistente, o alerta de drift e o teto de idade são do servidor.
    """
    known = Evidence.__dataclass_fields__
    values = {k: v for k, v in raw.items() if k in known}
    blockers: list[str] = []
    bool_fields = {
        "real_market_data", "feed_healthy", "out_of_sample_validated", "calibrated_probability",
        "positive_net_edge", "costs_validated_for_contract", "risk_limits_ok", "kill_switch_active",
        "manual_arming_active", "drift_clear", "data_integrity_ok",
    }
    for key in bool_fields:
        if key in values and type(values[key]) is not bool:
            blockers.append(f"Evidência inválida: {key} deve ser booleana")
            values.pop(key)
    for key in ("feed_age_ms", "max_feed_age_ms"):
        if key in values and (type(values[key]) is not int or values[key] < 0):
            blockers.append(f"Evidência inválida: {key} deve ser inteiro não negativo")
            values.pop(key)
    server_notes: list[str] = []
    if values.get("max_feed_age_ms", 0) > FEED_AGE_CEILING_MS:
        values["max_feed_age_ms"] = FEED_AGE_CEILING_MS
        server_notes.append(f"max_feed_age_ms limitado ao teto do servidor ({FEED_AGE_CEILING_MS} ms)")
    evidence = Evidence(**values)
    if not evidence.real_market_data:
        blockers.append("Dados de mercado reais não confirmados")
    if not evidence.feed_healthy:
        blockers.append("Feed de mercado indisponível ou não saudável")
    if evidence.feed_age_ms is None or evidence.feed_age_ms > evidence.max_feed_age_ms:
        blockers.append("Cotação ausente ou desatualizada")
    if not evidence.out_of_sample_validated:
        blockers.append("Estratégia sem validação fora da amostra aprovada")
    if not evidence.calibrated_probability:
        blockers.append("Probabilidade não calibrada")
    if not evidence.positive_net_edge:
        blockers.append("Vantagem líquida positiva não demonstrada")
    if not evidence.costs_validated_for_contract:
        blockers.append("Custos específicos do contrato não validados")
    if not evidence.risk_limits_ok:
        blockers.append("Limites de risco não aprovados")
    if evidence.kill_switch_active:
        blockers.append("Kill switch ativo")
    if server_kill_switch:
        blockers.append("Kill switch do servidor ativo")
    if not evidence.manual_arming_active:
        blockers.append("Autorização manual não armada")
    if not evidence.drift_clear or server_drift_detected:
        blockers.append("Alerta de edge decay/drift ativo (Page-Hinkley/CUSUM)")
    if server_breaker_tripped:
        blockers.append("Circuit breaker do motor ativo (reconciliação/OTR/rejeições/drawdown)")
    if not evidence.data_integrity_ok:
        blockers.append("Integridade de dados/hash não confirmada")
    return {
        "decision": "AGUARDAR" if blockers else "CANDIDATO_A_ENTRADA",
        "entry_permitted": False,  # O serviço inicial nunca envia ordens.
        "order_execution_enabled": False,
        "blockers": blockers,
        "server_notes": server_notes,
        "evidence": asdict(evidence),
    }
