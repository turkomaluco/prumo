"""Testes do Calendário Oficial B3 (Seção 2 do MANIFESTO PRUMO QUANT)."""
from __future__ import annotations

from datetime import date

from prumo_engine import b3_calendar, research_ledger


def test_b3_holidays_and_easter_2026() -> None:
    # Em 2026, a Páscoa cai em 05/04/2026 -> Sexta-Feira Santa em 03/04/2026 e Corpus Christi em 04/06/2026
    assert b3_calendar.easter_sunday(2026) == date(2026, 4, 5)
    hols = b3_calendar.b3_holidays(2026)
    assert date(2026, 1, 1) in hols
    assert date(2026, 2, 16) in hols  # Segunda de Carnaval
    assert date(2026, 2, 17) in hols  # Terça de Carnaval
    assert date(2026, 4, 3) in hols   # Sexta-Feira Santa
    assert date(2026, 5, 1) in hols   # Dia do Trabalho
    assert date(2026, 6, 4) in hols   # Corpus Christi
    assert date(2026, 11, 20) in hols # Consciência Negra (nacional desde 2024)
    assert b3_calendar.is_b3_business_day(date(2026, 5, 1)) is False
    assert b3_calendar.is_b3_business_day(date(2026, 5, 4)) is True


def test_wdo_and_win_expiry_dates_respect_b3_holidays() -> None:
    # WDO Maio/2026: 01/05 é feriado (sexta), 02-03 fim de semana -> vence 04/05/2026 (WDOK26)
    assert b3_calendar.wdo_expiry_date(2026, 5) == date(2026, 5, 4)
    # WDO Janeiro/2026: 01/01 é feriado (quinta) -> vence 02/01/2026 (WDOF26)
    assert b3_calendar.wdo_expiry_date(2026, 1) == date(2026, 1, 2)

    # WIN meses ímpares não têm vencimento; meses pares = quarta mais próxima do dia 15
    assert b3_calendar.win_expiry_date(2026, 3) is None
    assert b3_calendar.win_expiry_date(2026, 4) == date(2026, 4, 15)  # Quarta 15/04/2026 (WINJ26)
    assert b3_calendar.win_expiry_date(2026, 12) == date(2026, 12, 16)  # Quarta 16/12/2026 (WINZ26)

    # Integração com research_ledger.is_near_b3_expiry
    assert research_ledger.is_near_b3_expiry("2026-05-04T10:00:00-03:00", symbol="WDO") == "NEAR_EXPIRY"
    assert research_ledger.is_near_b3_expiry("2026-04-15T10:00:00-03:00", symbol="WIN") == "NEAR_EXPIRY"
    assert research_ledger.is_near_b3_expiry("2026-04-28T10:00:00-03:00", symbol="WIN") == "REGULAR_DAY"


def test_active_b3_contract_codes_and_specs_match_manifesto() -> None:
    win = b3_calendar.active_b3_contract("WIN", date(2026, 12, 11))
    assert win["active_contract_code"] == "WINZ26"
    assert win["expiry_date"] == "2026-12-16"
    assert win["session_open_brt"] == "09:00"
    assert win["session_close_brt"] == "18:25"
    assert win["compulsory_flat_brt"] == "18:10"
    assert win["tick_size"] == 5.0 and win["point_value_brl"] == 0.20 and win["tick_value_brl"] == 1.0
    assert win["orders_enabled"] is False

    wdo = b3_calendar.active_b3_contract("WDO", date(2026, 12, 11))
    assert wdo["active_contract_code"] == "WDOF27"
    assert wdo["expiry_date"] == "2027-01-04"  # 01/01/2027 sexta feriado -> 04/01/2027 segunda!
    assert wdo["session_open_brt"] == "09:00"
    assert wdo["session_close_brt"] == "18:30"
    assert wdo["compulsory_flat_brt"] == "18:15"
    assert wdo["tick_size"] == 0.5 and wdo["point_value_brl"] == 10.0 and wdo["tick_value_brl"] == 5.0
    assert wdo["orders_enabled"] is False


def test_expiry_critical_window_rollover_and_runtime_safety_locks(monkeypatch) -> None:
    import pytest
    from datetime import datetime
    from prumo_engine import safety

    # Feriado B3 (Dia do Trabalho) bloqueia imediatamente
    hol = b3_calendar.is_in_expiry_critical_window(datetime(2026, 5, 1, 10, 30, tzinfo=b3_calendar.BRT), symbol="WIN")
    assert hol["blocked"] is True and hol["reason"] == "b3_holiday_or_weekend" and hol["decision"] == "AGUARDAR"

    # Dia de vencimento WIN (16/12/2026): 17:54 OK, 17:55 bloqueado (últimos 30 min antes de 18:25)
    before_cut = b3_calendar.is_in_expiry_critical_window(datetime(2026, 12, 16, 17, 54, tzinfo=b3_calendar.BRT), symbol="WIN")
    at_cut = b3_calendar.is_in_expiry_critical_window(datetime(2026, 12, 16, 17, 55, tzinfo=b3_calendar.BRT), symbol="WIN")
    assert before_cut["blocked"] is False
    assert at_cut["blocked"] is True and at_cut["reason"] == "expiry_final_blackout_window"

    # Protocolo de rolagem por volume/OI antes do vencimento
    roll_keep = b3_calendar.select_rollover_contract(
        "WIN", date(2026, 12, 14), current_financial_volume=1000.0, next_financial_volume=200.0
    )
    assert roll_keep["selected_contract"] == "WINZ26" and roll_keep["rolled"] is False

    roll_flip = b3_calendar.select_rollover_contract(
        "WIN", date(2026, 12, 15), current_financial_volume=300.0, next_financial_volume=900.0
    )
    assert roll_flip["selected_contract"] == "WING27" and roll_flip["rolled"] is True and roll_flip["orders_enabled"] is False

    # Guarda de travas ambientais permanentes (bloqueia qualquer tentativa de afrouxamento)
    monkeypatch.setenv("PRUMO_SEED", "42")
    monkeypatch.setenv("PYTHONHASHSEED", "42")
    monkeypatch.setenv("PRUMO_FAIL_CLOSED", "true")
    monkeypatch.setenv("PRUMO_ORDERS_ENABLED", "false")
    assert safety.assert_runtime_safety_locks()["locks_valid"] is True

    monkeypatch.setenv("ORDERS_ENABLED", "true")
    with pytest.raises(RuntimeError, match="ORDERS_ENABLED"):
        safety.assert_runtime_safety_locks()
    monkeypatch.delenv("ORDERS_ENABLED", raising=False)

    monkeypatch.setenv("FAIL_CLOSED", "false")
    with pytest.raises(RuntimeError, match="FAIL_CLOSED"):
        safety.assert_runtime_safety_locks()
    monkeypatch.delenv("FAIL_CLOSED", raising=False)
