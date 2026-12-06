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