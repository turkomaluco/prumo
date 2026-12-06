from prumo_engine.safety import evaluate_gate


def test_default_evidence_always_waits():
    result = evaluate_gate({})
    assert result["decision"] == "AGUARDAR"
    assert result["entry_permitted"] is False
    assert result["order_execution_enabled"] is False
    assert len(result["blockers"]) >= 8


def test_ai_or_score_cannot_override_missing_evidence():
    result = evaluate_gate({"ai_recommendation": "BUY", "score": 100, "probability": 0.99})
    assert result["decision"] == "AGUARDAR"


def test_even_complete_evidence_does_not_enable_orders_yet():
    result = evaluate_gate({
        "real_market_data": True, "feed_healthy": True, "feed_age_ms": 50,
        "out_of_sample_validated": True, "calibrated_probability": True,
        "positive_net_edge": True, "costs_validated_for_contract": True,
        "risk_limits_ok": True, "kill_switch_active": False,
        "manual_arming_active": True,
    })
    assert result["decision"] == "CANDIDATO_A_ENTRADA"
    assert result["entry_permitted"] is False
    assert result["order_execution_enabled"] is False


def test_stale_feed_blocks():
    result = evaluate_gate({"feed_healthy": True, "feed_age_ms": 20_000})
    assert "Cotação ausente ou desatualizada" in result["blockers"]
