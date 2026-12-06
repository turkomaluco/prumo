from prumo_engine.ai import ai_status, run_read_only_review


def test_ai_is_disabled_until_explicitly_configured(monkeypatch):
    monkeypatch.delenv("PRUMO_AI_ENABLED", raising=False)
    monkeypatch.delenv("PRUMO_AI_MODEL", raising=False)
    monkeypatch.delenv("PRUMO_AI_API_KEY", raising=False)
    status = ai_status()
    assert status["enabled"] is False
    assert status["configured"] is False
    assert "authorize_orders" in status["forbidden"]


def test_ai_disabled_returns_no_fake_analysis(monkeypatch):
    monkeypatch.delenv("PRUMO_AI_ENABLED", raising=False)
    monkeypatch.delenv("PRUMO_AI_MODEL", raising=False)
    monkeypatch.delenv("PRUMO_AI_API_KEY", raising=False)
    result = run_read_only_review({"symbol": "WIN"})
    assert result["status"] == "disabled"
    assert result["analysis"] is None
