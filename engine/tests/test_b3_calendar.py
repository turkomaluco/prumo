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
