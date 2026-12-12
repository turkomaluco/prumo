from prumo_engine.safety import evaluate_gate


def complete():
    return {"real_market_data": True, "feed_healthy": True, "feed_age_ms": 50,
            "out_of_sample_validated": True, "calibrated_probability": True,
            "positive_net_edge": True, "costs_validated_for_contract": True,
            "risk_limits_ok": True, "kill_switch_active": False,
            "manual_arming_active": True}


def test_string_boolean_cannot_bypass_gate():
    result = evaluate_gate({**complete(), "real_market_data": "false"})
    assert result["decision"] == "BLOQUEADO"
    assert result["entry_permitted"] is False


def test_negative_feed_age_is_rejected():
    result = evaluate_gate({**complete(), "feed_age_ms": -10})
    assert result["decision"] == "BLOQUEADO"


def test_invalid_feed_age_type_is_rejected():
    result = evaluate_gate({**complete(), "feed_age_ms": "0"})
    assert result["decision"] == "BLOQUEADO"
