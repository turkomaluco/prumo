"""Testes de auditoria tarifária por nota de corretagem B3 (Seção 1 do MANIFESTO PRUMO QUANT)."""
from __future__ import annotations

from pathlib import Path

import pytest

from prumo_engine import broker_costs

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"


def test_reconcile_wdo_broker_note_computes_exact_friction_without_mutating_config() -> None:
    res = broker_costs.reconcile_broker_note_costs(
        REPO_CONFIG,
        {
            "symbol": "WDO",
            "broker": "inter",
            "note_id": "SINACOR-2026-0001",
            "note_date": "2026-12-10",
            "contracts_side_count": 10,  # 5 round-turns
            "emolumentos_brl": 6.40,
            "taxa_registro_brl": 5.10,
            "corretagem_brl": 0.0,
            "iss_outros_brl": 0.0,
        },
    )
    assert res["observed_per_side_fee_brl"] == pytest.approx(1.15, abs=1e-4)
    assert res["observed_round_turn_fee_brl"] == pytest.approx(2.30, abs=1e-4)
    assert res["min_round_turn_friction_1tick_each_side_brl"] == pytest.approx(12.30, abs=1e-4)
    assert res["breakeven_points_per_trade"] == pytest.approx(1.23, abs=1e-4)
    assert res["b3_sanity_ok"] is True
    assert res["profile_currently_validated"] is False
    assert len(res["attestation_sha256"]) == 64
    assert res["config_mutated"] is False
    assert res["entry_permitted"] is False
    assert res["orders_enabled"] is False
    assert res["fail_closed"] is True


def test_reconcile_broker_note_flags_unrealistic_zero_b3_fees() -> None:
    res = broker_costs.reconcile_broker_note_costs(
        REPO_CONFIG,
        {
            "symbol": "WIN",
            "broker": "inter",
            "note_id": "FAKE-ZERO-1",
            "note_date": "2026-12-10",
            "contracts_side_count": 10,
            "emolumentos_brl": 0.0,
            "taxa_registro_brl": 0.0,
            "corretagem_brl": 0.0,
            "iss_outros_brl": 0.0,
        },
    )
    assert res["b3_sanity_ok"] is False
    assert res["eligible_for_manual_profile_update"] is False
    assert len(res["warnings"]) >= 1
    assert res["orders_enabled"] is False


def test_resolve_broker_costs_enforces_unconditional_fail_closed_and_receipt_sha256(tmp_path: Path) -> None:
    import json

    # 1. Mesmo com fail_closed_when_unconfirmed=false adulterado no JSON, WDO unvalidated permanece bloqueado
    cfg = tmp_path / "broker-cost-profiles.json"
    cfg.write_text(
        json.dumps({
            "active_broker": "inter",
            "fail_closed_when_unconfirmed": False,
            "brokers": {
                "inter": {
                    "contracts": {
                        "WDO": {
                            "per_contract_fee": 1.15,
                            "margin_per_contract": 150.0,
                            "default_slippage_pts": 0.5,
                            "validated": False,
                        }
                    }
                }
            },
        }),
        encoding="utf-8",
    )
    res_tampered = broker_costs.resolve_broker_costs(tmp_path, symbol="WDO", broker_id="inter")
    assert res_tampered["validated"] is False
    assert res_tampered["fail_closed"] is True
    assert res_tampered["orders_enabled_allowed"] is False
    assert res_tampered["reason"] == "broker_profile_unvalidated"

    # 2. live_override sem audit_receipt_sha256 (ou com hash malformado) é recusado em fail-closed
    res_no_receipt = broker_costs.resolve_broker_costs(
        tmp_path,
        symbol="WDO",
        broker_id="inter",
        live_override={"per_contract_fee": 1.15, "validated": True},
    )
    assert res_no_receipt["validated"] is False
    assert res_no_receipt["fail_closed"] is True
    assert res_no_receipt["orders_enabled_allowed"] is False
    assert res_no_receipt["reason"] == "live_cost_unconfirmed"

    res_bad_receipt = broker_costs.resolve_broker_costs(
        tmp_path,
        symbol="WDO",
        broker_id="inter",
        live_override={"per_contract_fee": 1.15, "validated": True, "audit_receipt_sha256": "not-a-sha256"},
    )
    assert res_bad_receipt["validated"] is False
    assert res_bad_receipt["fail_closed"] is True
    assert res_bad_receipt["orders_enabled_allowed"] is False

    # 3. live_override com validated=True e SHA-256 64-hex válido passa na validação de custo
    res_valid = broker_costs.resolve_broker_costs(
        tmp_path,
        symbol="WIN",
        broker_id="inter",
        live_override={"per_contract_fee": 0.30, "validated": True, "audit_receipt_sha256": "a" * 64},
    )
    assert res_valid["validated"] is True
    assert res_valid["fail_closed"] is False
    assert res_valid["reason"] == "ok"


def test_catalog_unvalidated_contract_stays_blocked(tmp_path: Path) -> None:
    catalog = tmp_path / "broker-cost-profiles.json"
    catalog.write_text(
        '{"fail_closed_when_unconfirmed": false, "brokers": {"rico": {"contracts": {"WIN": {"per_contract_fee": 0.6, "validated": false}}}}}',
        encoding="utf-8",
    )
    resolved = broker_costs.resolve_broker_costs(tmp_path, symbol="WIN", broker_id="rico")
    assert resolved["validated"] is False
    assert resolved["fail_closed"] is True
    assert resolved["orders_enabled_allowed"] is False
    assert resolved["reason"] == "broker_profile_unvalidated"


