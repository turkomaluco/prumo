from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any


def _is_valid_pos_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)) and float(val) >= 0.0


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
    fail_closed_enabled = bool(data.get("fail_closed_when_unconfirmed", True))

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
        validated = bool(live_override.get("validated", False))
        allowed = (not fail_closed_enabled) or validated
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
        allowed = (not fail_closed_enabled) or validated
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