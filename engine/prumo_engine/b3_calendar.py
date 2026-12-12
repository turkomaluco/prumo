"""Calendário Oficial B3: Feriados, Dias Úteis, Vencimentos e Códigos de Contratos (`WIN` e `WDO`).

Implementa integralmente a Seção 2 do MANIFESTO PRUMO QUANT sem dependências externas:
- `WIN` (Mini Índice): vencimento na quarta-feira mais próxima do dia 15 nos meses pares
  (`G` Fev, `J` Abr, `M` Jun, `Q` Ago, `V` Out, `Z` Dez); se feriado B3, próximo dia útil.
  Pregão regular: `09:00` às `18:25` BRT (zeragem compulsória `18:10`).
- `WDO` (Mini Dólar): vencimento no primeiro dia útil de cada mês (`F` a `Z`).
  Pregão regular: `09:00` às `18:30` BRT (zeragem compulsória `18:15`).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

BRT = timezone(timedelta(hours=-3))

WIN_MONTH_CODES: dict[int, str] = {2: "G", 4: "J", 6: "M", 8: "Q", 10: "V", 12: "Z"}
WDO_MONTH_CODES: dict[int, str] = {
    1: "F", 2: "G", 3: "H", 4: "J", 5: "K", 6: "M",
    7: "N", 8: "Q", 9: "U", 10: "V", 11: "X", 12: "Z",
}


def easter_sunday(year: int) -> date:
    """Algoritmo exato de Meeus/Jones/Butcher para o Domingo de Páscoa (calendário gregoriano)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month = (h + el - 7 * m + 114) // 31
    day = ((h + el - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def b3_holidays(year: int) -> set[date]:
    """Retorna o conjunto de feriados nacionais/sem pregão oficial da B3 no ano informado."""
    easter = easter_sunday(year)
    holidays = {
        date(year, 1, 1),          # Confraternização Universal
        easter - timedelta(days=48),  # Segunda de Carnaval
        easter - timedelta(days=47),  # Terça de Carnaval
        easter - timedelta(days=2),   # Sexta-Feira Santa
        date(year, 4, 21),         # Tiradentes
        date(year, 5, 1),          # Dia do Trabalho
        easter + timedelta(days=60),  # Corpus Christi
        date(year, 9, 7),          # Independência do Brasil
        date(year, 10, 12),        # Nossa Senhora Aparecida
        date(year, 11, 2),         # Finados
        date(year, 11, 15),        # Proclamação da República
        date(year, 12, 24),        # Véspera de Natal (sem pregão B3)
        date(year, 12, 25),        # Natal
        date(year, 12, 31),        # Último dia do ano (sem pregão B3)
    }
    if year >= 2024:
        holidays.add(date(year, 11, 20))  # Dia Nacional de Zumbi e da Consciência Negra (Lei 14.759/2023)
    return holidays


def is_b3_business_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    return d not in b3_holidays(d.year)


def next_b3_business_day(d: date) -> date:
    cur = d
    while not is_b3_business_day(cur):
        cur += timedelta(days=1)
    return cur


def win_expiry_date(year: int, month: int) -> date | None:
    """Quarta-feira mais próxima do dia 15 nos meses pares (ou próximo dia útil B3 se feriado)."""
    if month not in WIN_MONTH_CODES:
        return None
    mid = date(year, month, 15)
    best: date | None = None
    best_dist = 99
    for delta in range(-3, 4):
        cand = mid + timedelta(days=delta)
        if cand.weekday() == 2 and abs(delta) < best_dist:
            best = cand
            best_dist = abs(delta)
    assert best is not None
    return next_b3_business_day(best)


def wdo_expiry_date(year: int, month: int) -> date:
    """Primeiro dia útil B3 de cada mês (regra oficial do Mini Dólar WDO)."""
    if month not in WDO_MONTH_CODES:
        raise ValueError(f"Mês inválido: {month}")
    return next_b3_business_day(date(year, month, 1))


def is_near_expiry(ref_date: date, symbol: str = "WIN", window_days: int = 2) -> bool:
    sym = symbol.upper()
    candidates: list[date] = []
    if sym == "WIN":
        for m_off in (-1, 0, 1, 2):
            y = ref_date.year + ((ref_date.month - 1 + m_off) // 12)
            m = ((ref_date.month - 1 + m_off) % 12) + 1
            exp = win_expiry_date(y, m)
            if exp is not None:
                candidates.append(exp)
    elif sym == "WDO":
        for m_off in (0, 1):
            y = ref_date.year + ((ref_date.month - 1 + m_off) // 12)
            m = ((ref_date.month - 1 + m_off) % 12) + 1
            candidates.append(wdo_expiry_date(y, m))
    else:
        raise ValueError(f"Contrato não suportado: {symbol}")

    return any(abs((ref_date - exp).days) <= window_days for exp in candidates)


def active_b3_contract(symbol: str, ref_date: date | None = None) -> dict[str, Any]:
    """Determina o código do contrato vigente B3, data de vencimento, janela de pregão e status de rolagem."""
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"Contrato não suportado: {symbol}")
    d = ref_date or datetime.now(BRT).date()

    # Busca o vencimento vigente cuja data de vencimento >= d
    chosen_year, chosen_month, chosen_exp = d.year, d.month, d
    if sym == "WIN":
        found = False
        for m_off in range(0, 6):
            y = d.year + ((d.month - 1 + m_off) // 12)
            m = ((d.month - 1 + m_off) % 12) + 1
            exp = win_expiry_date(y, m)
            if exp is not None and exp >= d:
                chosen_year, chosen_month, chosen_exp = y, m, exp
                found = True
                break
        if not found:
            raise RuntimeError("Não foi possível resolver próximo vencimento WIN")
        code = f"WIN{WIN_MONTH_CODES[chosen_month]}{str(chosen_year)[-2:]}"
        session_close = "18:25"
        flat_hhmm = "18:10"
        tick_size, point_value = 5.0, 0.20
    else:
        found = False
        for m_off in range(0, 3):
            y = d.year + ((d.month - 1 + m_off) // 12)
            m = ((d.month - 1 + m_off) % 12) + 1
            exp = wdo_expiry_date(y, m)
            if exp >= d:
                chosen_year, chosen_month, chosen_exp = y, m, exp
                found = True
                break
        if not found:
            raise RuntimeError("Não foi possível resolver próximo vencimento WDO")
        code = f"WDO{WDO_MONTH_CODES[chosen_month]}{str(chosen_year)[-2:]}"
        session_close = "18:30"
        flat_hhmm = "18:15"
        tick_size, point_value = 0.5, 10.0

    days_to_expiry = (chosen_exp - d).days
    return {
        "symbol": sym,
        "reference_date": d.isoformat(),
        "is_b3_business_day": is_b3_business_day(d),
        "active_contract_code": code,
        "expiry_date": chosen_exp.isoformat(),
        "days_to_expiry": days_to_expiry,
        "near_expiry": is_near_expiry(d, symbol=sym, window_days=2),
        "session_open_brt": "09:00",
        "session_close_brt": session_close,
        "compulsory_flat_brt": flat_hhmm,
        "tick_size": tick_size,
        "point_value_brl": point_value,
        "tick_value_brl": round(tick_size * point_value, 4),
        "orders_enabled": False,
        "fail_closed": True,
    }


def _next_b3_contract(symbol: str, current_expiry: date) -> tuple[str, date]:
    sym = symbol.upper()
    d_after = current_expiry + timedelta(days=1)
    nxt = active_b3_contract(sym, ref_date=d_after)
    return str(nxt["active_contract_code"]), date.fromisoformat(str(nxt["expiry_date"]))


def is_in_expiry_critical_window(
    dt: datetime,
    *,
    symbol: str = "WIN",
    blackout_minutes: int = 30,
) -> dict[str, Any]:
    """Bloqueia entradas em feriados/fins de semana B3 e nos últimos `blackout_minutes` do dia de vencimento."""
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"Contrato não suportado: {symbol}")
    dt_brt = dt.replace(tzinfo=BRT) if dt.tzinfo is None else dt.astimezone(BRT)
    d = dt_brt.date()
    info = active_b3_contract(sym, ref_date=d)

    if not info["is_b3_business_day"]:
        return {
            "symbol": sym,
            "timestamp_brt": dt_brt.isoformat(),
            "blocked": True,
            "reason": "b3_holiday_or_weekend",
            "active_contract_code": info["active_contract_code"],
            "decision": "AGUARDAR",
            "orders_enabled": False,
            "fail_closed": True,
        }

    close_h, close_m = (18, 25) if sym == "WIN" else (18, 30)
    close_dt = datetime(d.year, d.month, d.day, close_h, close_m, tzinfo=BRT)
    cutoff_dt = close_dt - timedelta(minutes=max(1, int(blackout_minutes)))
    is_expiry_day = (info["expiry_date"] == d.isoformat())
    in_blackout = is_expiry_day and (dt_brt >= cutoff_dt)

    return {
        "symbol": sym,
        "timestamp_brt": dt_brt.isoformat(),
        "is_expiry_day": is_expiry_day,
        "blackout_start_brt": cutoff_dt.strftime("%H:%M"),
        "blocked": in_blackout,
        "reason": "expiry_final_blackout_window" if in_blackout else "ok",
        "active_contract_code": info["active_contract_code"],
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
    }


def select_rollover_contract(
    symbol: str,
    ref_date: date,
    *,
    current_financial_volume: float = 0.0,
    next_financial_volume: float = 0.0,
    current_open_interest: int = 0,
    next_open_interest: int = 0,
) -> dict[str, Any]:
    """Protocolo determinístico de rolagem B3 (migra quando próximo vencimento supera volume/OI ou no vencimento)."""
    sym = symbol.upper()
    cur = active_b3_contract(sym, ref_date=ref_date)
    cur_exp = date.fromisoformat(str(cur["expiry_date"]))
    nxt_code, nxt_exp = _next_b3_contract(sym, cur_exp)

    vol_flipped = next_financial_volume > current_financial_volume and next_financial_volume > 0
    oi_flipped = next_open_interest > current_open_interest and next_open_interest > 0
    on_expiry = ref_date >= cur_exp

    rolled = bool(on_expiry or vol_flipped or oi_flipped)
    reason = (
        "expiry_day_mandatory_roll"
        if on_expiry
        else "next_contract_volume_or_oi_higher"
        if (vol_flipped or oi_flipped)
        else "keep_current_front_month"
    )
    return {
        "symbol": sym,
        "reference_date": ref_date.isoformat(),
        "current_contract": cur["active_contract_code"],
        "current_expiry": cur["expiry_date"],
        "next_contract": nxt_code,
        "next_expiry": nxt_exp.isoformat(),
        "selected_contract": nxt_code if rolled else cur["active_contract_code"],
        "rolled": rolled,
        "reason": reason,
        "orders_enabled": False,
        "fail_closed": True,
    }
