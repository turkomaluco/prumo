from prumo_engine.ai import ai_status, run_read_only_review


def test_ai_is_disabled_until_explicitly_configured(monkeypatch):
    monkeypatch.delenv("PRUMO_AI_ENABLED", raising=False)
    monkeypatch.delenv("PRUMO_AI_MODEL", raising=False)
    monkeypatch.delenv("PRUMO_AI_API_KEY", raising=False)
    status = ai_status()
    assert status["enabled"] is False
    assert status["configured"] is False
    assert "authorize_orders" in status["forbidden"]
    assert status["decision_authority"] == "quantitative_gate_only"
    assert status["entry_permitted"] is False
    assert status["orders_enabled"] is False
    assert status["fail_closed"] is True


def test_ai_disabled_returns_no_fake_analysis(monkeypatch):
    monkeypatch.delenv("PRUMO_AI_ENABLED", raising=False)
    monkeypatch.delenv("PRUMO_AI_MODEL", raising=False)
    monkeypatch.delenv("PRUMO_AI_API_KEY", raising=False)
    result = run_read_only_review({"symbol": "WIN"})
    assert result["status"] == "disabled"
    assert result["analysis"] is None
    assert result["decision"] == "AGUARDAR"
    assert result["decision_authority"] == "quantitative_gate_only"
    assert result["entry_permitted"] is False
    assert result["orders_enabled"] is False
    assert result["fail_closed"] is True
