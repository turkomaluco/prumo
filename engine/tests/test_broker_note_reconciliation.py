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
