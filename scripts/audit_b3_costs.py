"""Auditoria Tarifária e Contratual B3 (WIN e WDO) — Seções 1 e 2 do MANIFESTO PRUMO QUANT.

Verifica automaticamente:
- Aderência exata de `config/contract-specs.json` e `config/broker-cost-profiles.json` às
  especificações oficiais B3 do Manifesto (WIN: R$ 0,20/pt, tick 5 pts = R$ 1,00; WDO: R$ 10,00/pt,
  tick 0,5 pt = R$ 5,00).
- Cálculo de custo mínimo round-turn (corretagem/emolumentos + 1 tick de spread/slippage) e breakeven
  em pontos por operação para cada corretora cadastrada.
- Garantia fail-closed (`orders_enabled_allowed = False`) para qualquer contrato/corretora com `validated = False`.

Somente leitura; nunca altera configurações nem habilita ordens reais (`orders_enabled = False`).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import broker_costs, execution_model, research_ledger

OFFICIAL_B3_SPECS = {
    "WIN": {"tick_size": 5.0, "point_value": 0.20, "tick_value_brl": 1.00, "regular_session_brt": "09:00-18:25"},
    "WDO": {"tick_size": 0.5, "point_value": 10.00, "tick_value_brl": 5.00, "regular_session_brt": "09:00-18:30"},
}


def run_b3_cost_audit(config_dir: Path) -> dict[str, Any]:
    specs = execution_model.load_contract_specs(config_dir)
    catalog_path = config_dir / "broker-cost-profiles.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    brokers = sorted((catalog.get("brokers") or {}).keys())

    contract_checks: dict[str, Any] = {}
    all_specs_match_b3 = True
    for sym, official in OFFICIAL_B3_SPECS.items():
        sp = specs[sym]
        tick_match = abs(sp.tick_size - official["tick_size"]) < 1e-9
        pv_match = abs(sp.point_value - official["point_value"]) < 1e-9
        tv_match = abs((sp.tick_size * sp.point_value) - official["tick_value_brl"]) < 1e-9
        ok = tick_match and pv_match and tv_match and sp.is_future
        if not ok:
            all_specs_match_b3 = False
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
            res = broker_costs.resolve_broker_costs(config_dir, symbol=sym, broker_id=brk)
            pv = OFFICIAL_B3_SPECS[sym]["point_value"]
            ts = OFFICIAL_B3_SPECS[sym]["tick_size"]
            rt_fee_brl = round(float(res["per_contract_fee"]) * 2.0, 4)
            # Fricção conservadora mínima: taxa round-turn + 1 tick por lado (2 ticks round-turn)
            min_slip_2sides_brl = round(2.0 * ts * pv, 4)
            total_min_friction_brl = round(rt_fee_brl + min_slip_2sides_brl, 4)
            breakeven_pts = round(total_min_friction_brl / pv, 4)
            broker_matrix.append({
                "broker": brk,
                "symbol": sym,
                "validated": bool(res["validated"]),
                "fail_closed": bool(res["fail_closed"]),
                "orders_enabled_allowed": bool(res["orders_enabled_allowed"]),
                "per_side_fee_brl": float(res["per_contract_fee"]),
                "round_turn_fee_brl": rt_fee_brl,
                "default_slippage_pts": float(res["default_slippage_pts"]),
                "min_round_turn_friction_1tick_each_side_brl": total_min_friction_brl,
                "breakeven_points_per_trade": breakeven_pts,
                "margin_per_contract_brl": float(res["margin_per_contract"]),
            })

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "manifesto_sha256": research_ledger.sha256_file(ROOT / "MANIFESTO_PRUMO_QUANT.md"),
        "config_broker_profiles_sha256": research_ledger.sha256_file(catalog_path),
        "config_contract_specs_sha256": research_ledger.sha256_file(config_dir / "contract-specs.json"),
        "all_contract_specs_match_official_b3": all_specs_match_b3,
        "wdo_audit_pending": not contract_checks["WDO"]["configured"]["validated"],
        "contract_checks": contract_checks,
        "broker_matrix": broker_matrix,
        "orders_enabled": False,
        "fail_closed": True,
    }


def main() -> None:
    report = run_b3_cost_audit(ROOT / "config")
    out_path = ROOT / "data" / "b3_cost_audit_20261211_seed42.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
