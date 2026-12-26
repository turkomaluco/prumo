from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any


def _is_valid_pos_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)) and float(val) >= 0.0


def _is_valid_sha256_hex(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    s = val.strip().lower()
    return len(s) == 64 and all(ch in "0123456789abcdef" for ch in s)


def resolve_broker_costs(
    config_dir: Path,
    symbol: str = "WIN",
    broker_id: str | None = None,
    live_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sym = str(symbol or "WIN").upper()
    catalog_path = config_dir / "broker-cost-profiles.json"

    if not catalog_path.is_file():
        return {
            "symbol": sym,
            "broker": str(broker_id or "unknown").lower(),
            "source": "fallback_conservative",
            "per_contract_fee": 0.60,
            "margin_per_contract": 200.0,
            "default_slippage_pts": 10.0,
            "validated": False,
            "fail_closed": True,
            "orders_enabled_allowed": False,
            "reason": "broker_cost_profiles_missing",
        }

    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    active_broker = str(broker_id or data.get("active_broker") or "").strip().lower()
    # Trava constitucional permanente (Manifesto v3.1): fail-closed nunca pode ser desligado via JSON
    fail_closed_enabled = True

    fallback_sym = (data.get("fallback_conservative") or {}).get(sym) or {
        "per_contract_fee": 0.60,
        "margin_per_contract": 200.0,
        "default_slippage_pts": 10.0,
        "validated": False,
    }

    if isinstance(live_override, dict) and _is_valid_pos_num(live_override.get("per_contract_fee")):
        fee = float(live_override["per_contract_fee"])
        margin = float(live_override["margin_per_contract"]) if _is_valid_pos_num(live_override.get("margin_per_contract")) else float(fallback_sym["margin_per_contract"])
        slip = float(live_override["default_slippage_pts"]) if _is_valid_pos_num(live_override.get("default_slippage_pts")) else float(fallback_sym["default_slippage_pts"])
        validated = bool(live_override.get("validated", False)) and _is_valid_sha256_hex(
            live_override.get("audit_receipt_sha256")
        )
        allowed = validated and fail_closed_enabled
        return {
            "symbol": sym,
            "broker": active_broker or "live",
            "source": "broker_live",
            "per_contract_fee": fee,
            "margin_per_contract": margin,
            "default_slippage_pts": slip,
            "validated": validated,
            "fail_closed": not allowed,
            "orders_enabled_allowed": allowed,
            "reason": "ok" if allowed else "live_cost_unconfirmed",
        }

    broker_cfg = (data.get("brokers") or {}).get(active_broker)
    contract_cfg = ((broker_cfg or {}).get("contracts") or {}).get(sym)

    if isinstance(contract_cfg, dict) and _is_valid_pos_num(contract_cfg.get("per_contract_fee")):
        validated = bool(contract_cfg.get("validated", False))
        allowed = validated and fail_closed_enabled
        return {
            "symbol": sym,
            "broker": active_broker,
            "source": "broker_profile",
            "per_contract_fee": float(contract_cfg["per_contract_fee"]),
            "margin_per_contract": float(contract_cfg.get("margin_per_contract", fallback_sym["margin_per_contract"])),
            "default_slippage_pts": float(contract_cfg.get("default_slippage_pts", fallback_sym["default_slippage_pts"])),
            "validated": validated,
            "fail_closed": not allowed,
            "orders_enabled_allowed": allowed,
            "reason": "ok" if allowed else "broker_profile_unvalidated",
        }

    return {
        "symbol": sym,
        "broker": active_broker or "unknown",
        "source": "fallback_conservative",
        "per_contract_fee": float(fallback_sym.get("per_contract_fee", 0.60)),
        "margin_per_contract": float(fallback_sym.get("margin_per_contract", 200.0)),
        "default_slippage_pts": float(fallback_sym.get("default_slippage_pts", 10.0)),
        "validated": False,
        "fail_closed": True,
        "orders_enabled_allowed": False,
        "reason": "broker_or_contract_not_found_fallback",
    }


OFFICIAL_B3_CONTRACT_SPECS: dict[str, dict[str, Any]] = {
    "WIN": {"tick_size": 5.0, "point_value": 0.20, "tick_value_brl": 1.00, "regular_session_brt": "09:00-18:25"},
    "WDO": {"tick_size": 0.5, "point_value": 10.00, "tick_value_brl": 5.00, "regular_session_brt": "09:00-18:30"},
}


def audit_b3_cost_catalog(config_dir: Path) -> dict[str, Any]:
    """Audita especificações B3 e custos de corretoras (WIN/WDO) mantendo fail-closed."""
    from .execution_model import load_contract_specs

    specs = load_contract_specs(config_dir)
    catalog_path = config_dir / "broker-cost-profiles.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8")) if catalog_path.is_file() else {}
    brokers = sorted((catalog.get("brokers") or {}).keys())

    contract_checks: dict[str, Any] = {}
    all_match = True
    for sym, official in OFFICIAL_B3_CONTRACT_SPECS.items():
        sp = specs[sym]
        ok = (
            abs(sp.tick_size - official["tick_size"]) < 1e-9
            and abs(sp.point_value - official["point_value"]) < 1e-9
            and abs((sp.tick_size * sp.point_value) - official["tick_value_brl"]) < 1e-9
            and sp.is_future
        )
        if not ok:
            all_match = False
        contract_checks[sym] = {
            "official_b3": official,
            "configured": {
                "tick_size": sp.tick_size,
                "point_value": sp.point_value,
                "tick_value_brl": round(sp.tick_size * sp.point_value, 4),
                "per_contract_fee": sp.per_contract_fee,
                "margin_per_contract": sp.margin_per_contract,
                "validated": sp.validated,
            },
            "matches_official_b3": ok,
            "fail_closed_if_unvalidated": not sp.validated,
        }

    broker_matrix: list[dict[str, Any]] = []
    for brk in brokers:
        for sym in ("WIN", "WDO"):
            res = resolve_broker_costs(config_dir, symbol=sym, broker_id=brk)
            pv = OFFICIAL_B3_CONTRACT_SPECS[sym]["point_value"]
            ts = OFFICIAL_B3_CONTRACT_SPECS[sym]["tick_size"]
            rt_fee = round(float(res["per_contract_fee"]) * 2.0, 4)
            min_slip_2sides = round(2.0 * ts * pv, 4)
            total_min = round(rt_fee + min_slip_2sides, 4)
            broker_matrix.append({
                "broker": brk,
                "symbol": sym,
                "validated": bool(res["validated"]),
                "fail_closed": bool(res["fail_closed"]),
                "orders_enabled_allowed": bool(res["orders_enabled_allowed"]),
                "per_side_fee_brl": float(res["per_contract_fee"]),
                "round_turn_fee_brl": rt_fee,
                "min_round_turn_friction_1tick_each_side_brl": total_min,
                "breakeven_points_per_trade": round(total_min / pv, 4),
                "margin_per_contract_brl": float(res["margin_per_contract"]),
            })

    return {
        "all_contract_specs_match_official_b3": all_match,
        "wdo_audit_pending": not contract_checks["WDO"]["configured"]["validated"],
        "contract_checks": contract_checks,
        "broker_matrix": broker_matrix,
        "orders_enabled": False,
        "fail_closed": True,
    }


B3_PER_SIDE_FEE_SANITY_BOUNDS: dict[str, tuple[float, float]] = {
    "WIN": (0.10, 5.00),
    "WDO": (0.50, 15.00),
}


def reconcile_broker_note_costs(config_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Audita uma nota de corretagem real B3 (SINACOR) contra o perfil de custos configurado.

    Nunca altera arquivos de configuração automaticamente (`config_mutated = False`) e nunca
    habilita ordens reais (`orders_enabled = False`). Gera atestado determinístico `SHA-256`
    para rastreabilidade da auditoria tarifária exigida na Seção 1 do Manifesto.
    """
    if not isinstance(payload, dict):
        raise ValueError("Payload da nota de corretagem deve ser objeto JSON")
    sym = str(payload.get("symbol", "")).strip().upper()
    if sym not in OFFICIAL_B3_CONTRACT_SPECS:
        raise ValueError("symbol deve ser WIN ou WDO")
    broker = str(payload.get("broker", "inter")).strip().lower()
    if not broker:
        raise ValueError("broker obrigatório")
    note_id = str(payload.get("note_id", "")).strip()
    note_date = str(payload.get("note_date", "")).strip()
    if not note_id or len(note_date) < 10:
        raise ValueError("note_id e note_date (YYYY-MM-DD) são obrigatórios")

    sides = payload.get("contracts_side_count")
    if not isinstance(sides, int) or isinstance(sides, bool) or sides < 2:
        raise ValueError("contracts_side_count deve ser inteiro >= 2 (ao menos 1 round-turn)")

    fields = ("emolumentos_brl", "taxa_registro_brl", "corretagem_brl", "iss_outros_brl")
    costs: dict[str, float] = {}
    for f in fields:
        val = payload.get(f, 0.0)
        if not _is_valid_pos_num(val):
            raise ValueError(f"{f} deve ser número finito >= 0")
        costs[f] = float(val)

    total_fees = sum(costs.values())
    obs_per_side = total_fees / sides
    obs_rt = obs_per_side * 2.0

    low_b, high_b = B3_PER_SIDE_FEE_SANITY_BOUNDS[sym]
    sanity_ok = (low_b <= obs_per_side <= high_b) and (costs["emolumentos_brl"] + costs["taxa_registro_brl"] > 0.0)

    resolved = resolve_broker_costs(config_dir, symbol=sym, broker_id=broker)
    cfg_per_side = float(resolved["per_contract_fee"])
    delta_per_side = obs_per_side - cfg_per_side
    pct_diff = ((delta_per_side / cfg_per_side) * 100.0) if cfg_per_side > 1e-9 else None

    official = OFFICIAL_B3_CONTRACT_SPECS[sym]
    min_slip_2sides = 2.0 * float(official["tick_value_brl"])
    min_total_friction = obs_rt + min_slip_2sides
    breakeven_pts = min_total_friction / float(official["point_value"])

    warnings: list[str] = []
    if not sanity_ok:
        warnings.append(
            f"Custo unitário observado (R$ {obs_per_side:.4f}/lado) fora da faixa realista B3 "
            f"[R$ {low_b:.2f}, R$ {high_b:.2f}] ou sem emolumentos/taxa de registro B3"
        )
    if pct_diff is not None and abs(pct_diff) > 15.0:
        warnings.append(
            f"Divergência de {pct_diff:+.1f}% frente ao perfil configurado (R$ {cfg_per_side:.4f}/lado)"
        )

    canonical = {
        "symbol": sym,
        "broker": broker,
        "note_id": note_id,
        "note_date": note_date,
        "contracts_side_count": sides,
        "costs_brl": {k: round(v, 4) for k, v in costs.items()},
        "total_fees_brl": round(total_fees, 4),
        "observed_per_side_fee_brl": round(obs_per_side, 4),
        "observed_round_turn_fee_brl": round(obs_rt, 4),
        "configured_per_side_fee_brl": round(cfg_per_side, 4),
        "delta_per_side_brl": round(delta_per_side, 4),
        "pct_diff_vs_configured": round(pct_diff, 2) if pct_diff is not None else None,
        "min_round_turn_friction_1tick_each_side_brl": round(min_total_friction, 4),
        "breakeven_points_per_trade": round(breakeven_pts, 4),
        "b3_sanity_ok": sanity_ok,
        "profile_currently_validated": bool(resolved["validated"]),
        "eligible_for_manual_profile_update": sanity_ok,
    }
    attestation_sha = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return {
        **canonical,
        "warnings": warnings,
        "attestation_sha256": attestation_sha,
        "config_mutated": False,
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
    }


def evaluate_wdo_readiness_decision(
    config_dir: Path,
    *,
    broker_id: str | None = None,
    discard_requested: bool = False,
) -> dict[str, Any]:
    """Emite decisão explícita e auditável sobre o contrato WDO: MANTER_BLOQUEADO, LIBERAR_PESQUISA_PAPER ou DESCARTAR.

    Conforme MANIFESTO_PRUMO_QUANT.md v3.1:
    - Sem auditoria tarifária real (`validated=False`), o WDO permanece obrigatoriamente em `MANTER_BLOQUEADO`.
    - Mesmo quando validado, `orders_enabled` permanece `False` e `entry_permitted` permanece `False`.
    """
    audit = audit_b3_cost_catalog(config_dir)
    resolved = resolve_broker_costs(config_dir, symbol="WDO", broker_id=broker_id)
    wdo_spec_ok = bool((audit["contract_checks"].get("WDO") or {}).get("matches_official_b3", False))

    if discard_requested:
        wdo_decision = "DESCARTAR"
        rationale = "Contrato WDO descartado explicitamente da linha ativa de pesquisa."
    elif not wdo_spec_ok:
        wdo_decision = "MANTER_BLOQUEADO"
        rationale = "Especificação contratual B3 do WDO diverge da referência oficial (R$ 10,00/pt, tick 0,5 pt)."
    elif not bool(resolved["validated"]):
        wdo_decision = "MANTER_BLOQUEADO"
        rationale = "WDO permanece bloqueado (validated=false) até auditoria tarifária por nota SINACOR real."
    else:
        wdo_decision = "LIBERAR_PESQUISA_PAPER"
        rationale = "WDO auditado para pesquisa e paper trading (ordens reais seguem permanentemente desabilitadas)."

    return {
        "symbol": "WDO",
        "broker": resolved["broker"],
        "wdo_decision": wdo_decision,
        "allowed_decisions": ["MANTER_BLOQUEADO", "LIBERAR_PESQUISA_PAPER", "DESCARTAR"],
        "costs_validated": bool(resolved["validated"]),
        "b3_spec_matches_official": wdo_spec_ok,
        "official_spec": OFFICIAL_B3_CONTRACT_SPECS["WDO"],
        "rationale": rationale,
        "operational_decision": "AGUARDAR",
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
    }


RICO_PRD_CONFIRMED_CONTRACT_PARAMS: dict[str, dict[str, Any]] = {
    "WIN": {
        "broker": "rico",
        "server": "Rico-PRD",
        "tick_size": 5.0,
        "point_value": 0.20,
        "tick_value_brl": 1.00,
        "regular_session_brt": "09:00-18:25",
        "compulsory_flat_brt": "18:10",
    },
    "WDO": {
        "broker": "rico",
        "server": "Rico-PRD",
        "tick_size": 0.5,
        "point_value": 10.00,
        "tick_value_brl": 5.00,
        "regular_session_brt": "09:00-18:30",
        "compulsory_flat_brt": "18:15",
    },
}


def audit_rico_prd_costs(
    config_dir: Path,
    *,
    slippage_multipliers: tuple[float, ...] = (1.0, 1.25, 2.0, 3.0),
) -> dict[str, Any]:
    """Audita parâmetros confirmados da Rico-PRD (`WIN` e `WDO`) + matriz de fricção `1x/1.25x/2x/3x`.

    Mantém política estritamente `fail_closed`:
    - `WDO` permanece bloqueado (`costs_validated = False`, `wdo_decision = 'MANTER_BLOQUEADO'`)
      até auditoria formal por nota SINACOR real via `reconcile_broker_note_costs()`.
    - Nunca altera arquivos de configuração e nunca habilita ordens reais (`orders_enabled = False`).
    """
    catalog_audit = audit_b3_cost_catalog(config_dir)
    wdo_readiness = evaluate_wdo_readiness_decision(config_dir, broker_id="rico")

    contracts_report: dict[str, Any] = {}
    all_rico_specs_match = True
    for sym, rico_spec in RICO_PRD_CONFIRMED_CONTRACT_PARAMS.items():
        official = OFFICIAL_B3_CONTRACT_SPECS[sym]
        cfg_chk = (catalog_audit["contract_checks"].get(sym) or {}).get("configured") or {}
        rico_res = resolve_broker_costs(config_dir, symbol=sym, broker_id="rico")
        inter_res = resolve_broker_costs(config_dir, symbol=sym, broker_id="inter")

        spec_matches = (
            abs(float(rico_spec["tick_size"]) - float(official["tick_size"])) < 1e-9
            and abs(float(rico_spec["point_value"]) - float(official["point_value"])) < 1e-9
            and abs(float(rico_spec["tick_value_brl"]) - float(official["tick_value_brl"])) < 1e-9
            and abs(float(cfg_chk.get("tick_size", -1.0)) - float(rico_spec["tick_size"])) < 1e-9
            and abs(float(cfg_chk.get("point_value", -1.0)) - float(rico_spec["point_value"])) < 1e-9
        )
        if not spec_matches:
            all_rico_specs_match = False

        pv = float(rico_spec["point_value"])
        tv = float(rico_spec["tick_value_brl"])
        rt_fee = round(float(rico_res["per_contract_fee"]) * 2.0, 4)

        stress_scenarios: dict[str, dict[str, Any]] = {}
        for mult in slippage_multipliers:
            m_val = float(mult)
            if not math.isfinite(m_val) or m_val <= 0.0:
                raise ValueError(f"Multiplicador de estresse inválido: {mult}")
            label = f"{m_val:g}x"
            slip_rt_brl = round(2.0 * tv * m_val, 4)
            fee_eff_brl = round(rt_fee * (m_val if abs(m_val - 1.25) < 1e-9 else 1.0), 4)
            total_friction = round(fee_eff_brl + slip_rt_brl, 4)
            stress_scenarios[label] = {
                "multiplier": m_val,
                "round_turn_fee_brl": fee_eff_brl,
                "round_turn_slippage_brl": slip_rt_brl,
                "total_round_turn_friction_brl": total_friction,
                "breakeven_points_per_trade": round(total_friction / pv, 4),
                "breakeven_ticks_per_trade": round(total_friction / tv, 4),
            }

        # Para WIN, o contrato base em contract-specs.json / inter possui validação SINACOR;
        # para WDO, permanece estritamente bloqueado em todas as corretoras.
        contract_validated = bool(cfg_chk.get("validated", False))
        rico_profile_validated = bool(rico_res["validated"])
        contracts_report[sym] = {
            "symbol": sym,
            "rico_prd_confirmed_spec": dict(rico_spec),
            "matches_official_b3_and_config": spec_matches,
            "rico_profile_per_side_fee_brl": float(rico_res["per_contract_fee"]),
            "rico_profile_validated": rico_profile_validated,
            "contract_spec_validated": contract_validated,
            "inter_reference_validated": bool(inter_res["validated"]),
            "fail_closed_blocked": not contract_validated,
            "stress_matrix": stress_scenarios,
        }

    return {
        "schema": "prumo-rico-prd-cost-audit-v3.1",
        "broker": "rico",
        "server": "Rico-PRD",
        "all_rico_specs_match_b3": all_rico_specs_match,
        "wdo_costs_validated": bool(contracts_report["WDO"]["contract_spec_validated"]),
        "wdo_blocked_fail_closed": bool(contracts_report["WDO"]["fail_closed_blocked"]),
        "wdo_readiness": wdo_readiness,
        "contracts": contracts_report,
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }


def audit_win_broker_cost_matrix(
    config_dir: Path,
    *,
    brokers: tuple[str, ...] = ("inter", "rico"),
    stress_multipliers: tuple[float, ...] = (1.0, 1.25, 2.0, 3.0),
) -> dict[str, Any]:
    """Audita perfis WIN (`inter` validado vs. `rico` pendente de SINACOR) e mantém WDO bloqueado fail-closed."""
    official_win = OFFICIAL_B3_CONTRACT_SPECS["WIN"]
    pv = float(official_win["point_value"])
    tv = float(official_win["tick_value_brl"])

    profiles: dict[str, dict[str, Any]] = {}
    for brk in brokers:
        res = resolve_broker_costs(config_dir, symbol="WIN", broker_id=brk)
        rt_fee = round(float(res["per_contract_fee"]) * 2.0, 4)
        validated = bool(res["validated"])
        matrix: dict[str, dict[str, Any]] = {}
        for m in stress_multipliers:
            m_val = float(m)
            label = f"{m_val:g}x"
            fee_m = round(rt_fee * m_val, 4)
            slip_m = round(2.0 * tv * m_val, 4)
            total_m = round(fee_m + slip_m, 4)
            matrix[label] = {
                "multiplier": m_val,
                "round_turn_fee_brl": fee_m,
                "round_turn_slippage_brl": slip_m,
                "total_round_turn_friction_brl": total_m,
                "breakeven_points": round(total_m / pv, 4),
                "breakeven_ticks": round(total_m / tv, 4),
            }
        profiles[brk] = {
            "broker": brk,
            "symbol": "WIN",
            "validated": validated,
            "fail_closed_blocked": not validated,
            "decision": "AGUARDAR" if validated else "BLOQUEADO",
            "per_side_fee_brl": float(res["per_contract_fee"]),
            "round_turn_fee_brl": rt_fee,
            "margin_per_contract_brl": float(res["margin_per_contract"]),
            "stress_matrix": matrix,
        }

    wdo_inter = evaluate_wdo_readiness_decision(config_dir, broker_id="inter")
    wdo_rico = evaluate_wdo_readiness_decision(config_dir, broker_id="rico")
    return {
        "schema": "prumo-win-broker-cost-audit-v3.1",
        "symbol": "WIN",
        "official_b3_spec": dict(official_win),
        "profiles": profiles,
        "inter_validated": bool((profiles.get("inter") or {}).get("validated", False)),
        "rico_validated": bool((profiles.get("rico") or {}).get("validated", False)),
        "wdo_blocked": (not wdo_inter["costs_validated"]) and (not wdo_rico["costs_validated"]),
        "wdo_decision": "BLOQUEADO" if not wdo_inter["costs_validated"] else "AGUARDAR",
        "decision": "AGUARDAR",
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
    }
