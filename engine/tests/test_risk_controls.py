from prumo_engine.risk_controls import evaluate_operational_risk

LIMITS = {
    "max_daily_loss_pct": 3.0, "max_open_risk_pct": 2.0,
    "max_trades_per_day": 8, "max_consecutive_losses": 3,
    "max_spread_ticks": 2, "max_quote_age_ms": 1000,
    "max_volatility_pct": 1.5, "max_position_units": 2,
}
CONTEXT = {
    "daily_pnl_pct": 0.2, "open_risk_pct": 0.5, "proposed_risk_pct": 0.5,
    "trades_today": 2, "consecutive_losses": 0, "spread_ticks": 1,
    "quote_age_ms": 100, "volatility_pct": 0.4, "proposed_units": 1,
    "kill_switch_active": False,
}


def test_complete_policy_and_context_approve_paper_only():
    result = evaluate_operational_risk(LIMITS, CONTEXT)
    assert result["approved"] is True
    assert result["scope"] == "paper_trading_only"
    assert result["orders_enabled"] is False


def test_missing_policy_fails_closed():
    result = evaluate_operational_risk({}, CONTEXT)
    assert result["approved"] is False
    assert any("Política de risco incompleta" in b for b in result["blockers"])


def test_daily_loss_limit_blocks():
    result = evaluate_operational_risk(LIMITS, {**CONTEXT, "daily_pnl_pct": -3.0})
    assert "Limite de perda diária atingido" in result["blockers"]


def test_total_exposure_limit_blocks():
    result = evaluate_operational_risk(LIMITS, {**CONTEXT, "open_risk_pct": 1.7, "proposed_risk_pct": 0.5})
    assert "Exposição de risco excede o limite" in result["blockers"]


def test_consecutive_losses_blocks():
    result = evaluate_operational_risk(LIMITS, {**CONTEXT, "consecutive_losses": 3})
    assert "Limite de perdas consecutivas atingido" in result["blockers"]


def test_bad_types_and_bool_as_number_fail_closed():
    result = evaluate_operational_risk({**LIMITS, "max_daily_loss_pct": True}, {**CONTEXT, "spread_ticks": True})
    assert result["approved"] is False
    assert any("inválido" in b for b in result["blockers"])


def test_kill_switch_blocks():
    result = evaluate_operational_risk(LIMITS, {**CONTEXT, "kill_switch_active": True})
    assert "Kill switch ativo" in result["blockers"]


def test_each_remaining_operational_limit_blocks():
    cases = [
        ({"trades_today": 8}, "Limite de operações diárias atingido"),
        ({"spread_ticks": 3}, "Spread acima do limite"),
        ({"quote_age_ms": 1001}, "Cotação desatualizada para risco operacional"),
        ({"volatility_pct": 1.6}, "Volatilidade acima do limite"),
        ({"proposed_units": 3}, "Quantidade excede o limite de posição"),
    ]
    for change, expected in cases:
        result = evaluate_operational_risk(LIMITS, {**CONTEXT, **change})
        assert expected in result["blockers"]
