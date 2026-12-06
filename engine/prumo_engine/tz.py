"""Fuso de São Paulo com fallback seguro quando o banco IANA não está disponível (Windows sem tzdata)."""
from __future__ import annotations

import warnings
from datetime import timedelta, timezone, tzinfo


def _load() -> tzinfo:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Sao_Paulo")
    except Exception:  # ZoneInfoNotFoundError, ImportError, ValueError
        warnings.warn(
            "Banco de fusos IANA indisponível (instale 'tzdata'); usando UTC-03:00 fixo. "
            "Correto para datas desde 2019 (o Brasil não tem horário de verão).",
            RuntimeWarning, stacklevel=2,
        )
        return timezone(timedelta(hours=-3), "America/Sao_Paulo")


SAO_PAULO: tzinfo = _load()


def zone(name: str) -> tzinfo:
    """Resolve um TZID do ICS; cai em São Paulo se desconhecido."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return SAO_PAULO
