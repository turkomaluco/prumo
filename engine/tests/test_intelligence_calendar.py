from __future__ import annotations

from prumo_engine.intelligence_calendar import (
    calendar_status, classify_event, list_events, parse_ics, save_events,
)

SAMPLE_ICS = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:copom-2026-12@example.bcb.gov.br
DTSTART;TZID=America/Sao_Paulo:20261209T183000
DTEND;TZID=America/Sao_Paulo:20261209T190000
SUMMARY:Decisão do Copom - Taxa Selic
DESCRIPTION:Decisão de política monetária\nComunicado oficial.
URL:https://www.bcb.gov.br/
END:VEVENT
BEGIN:VEVENT
UID:ipca-2026-12@example.ibge.gov.br
DTSTART;VALUE=DATE:20261210
SUMMARY:Divulgação do IPCA
END:VEVENT
END:VCALENDAR
"""


def test_parse_ics_extracts_events_and_normalizes_times_to_utc():
    events = parse_ics(SAMPLE_ICS)
    assert len(events) == 2
    copom = events[0]
    assert copom["title"] == "Decisão do Copom - Taxa Selic"
    assert copom["category"] == "COPOM_SELIC"
    assert copom["starts_at"] == "2026-12-09T21:30:00+00:00"
    assert copom["source_timezone"] == "America/Sao_Paulo"
    ipca = events[1]
    assert ipca["all_day"] is True
    assert ipca["category"] == "INFLACAO"
    assert ipca["starts_at"] == "2026-12-10T03:00:00+00:00"
    assert copom["raw_hash"] != ipca["raw_hash"]


def test_parser_handles_folded_ics_lines_and_skips_invalid_events():
    ics = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:folded-1
DTSTART:20261211T120000Z
SUMMARY:Indicador econômico com título muito 
 longo
END:VEVENT
BEGIN:VEVENT
UID:invalid-1
SUMMARY:Sem data inicial
END:VEVENT
END:VCALENDAR
"""
    events = parse_ics(ics)
    assert len(events) == 1
    assert events[0]["title"] == "Indicador econômico com título muito longo"


def test_event_classification_is_context_only_not_directional():
    assert classify_event("IPCA acima da expectativa") == "INFLACAO"
    assert classify_event("Divulgação sem palavra-chave") == "OUTRO_EVENTO_BCB"


def test_save_is_idempotent_and_calendar_query_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    events = parse_ics(SAMPLE_ICS)
    assert save_events(events) == 2
    assert save_events(events) == 2
    result = list_events(start="2026-12-09T00:00:00+00:00", end="2026-12-11T00:00:00+00:00", instrument="WIN")
    assert result["count"] == 2
    assert result["orders_enabled"] is False
    assert result["sync"]["last_status"] == "ok"
    assert calendar_status()["stored_event_count"] == 2


def test_event_category_filter(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    save_events(parse_ics(SAMPLE_ICS))
    result = list_events(category="copom_selic")
    assert result["count"] == 1
    assert result["events"][0]["id"] == "copom-2026-12@example.bcb.gov.br"


def test_failed_refresh_preserves_last_success_and_imported_events(tmp_path, monkeypatch):
    import prumo_engine.intelligence_calendar as calendar

    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    save_events(parse_ics(SAMPLE_ICS))
    before = list_events()
    previous_success = before["sync"]["last_success_at"]

    def fail_urlopen(*args, **kwargs):
        raise OSError("offline test")

    monkeypatch.setattr(calendar.urllib.request, "urlopen", fail_urlopen)
    result = calendar.refresh_bcb_calendar()
    after = list_events()
    assert result["ok"] is False
    assert after["count"] == 2
    assert after["sync"]["last_success_at"] == previous_success
    assert after["sync"]["last_status"] == "error"
    assert after["stale"] is False


def test_refresh_uses_fixed_official_bcb_url_and_imports_valid_ics(tmp_path, monkeypatch):
    import io
    import prumo_engine.intelligence_calendar as calendar

    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    requested = []

    class FakeResponse(io.BytesIO):
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.close()

    def fake_urlopen(request, timeout):
        requested.append(request.full_url)
        return FakeResponse(SAMPLE_ICS.encode("utf-8"))

    monkeypatch.setattr(calendar.urllib.request, "urlopen", fake_urlopen)
    result = calendar.refresh_bcb_calendar()
    assert result["ok"] is True
    assert result["events_received"] == 2
    assert requested == [calendar.BCB_ICS_URL]
    assert calendar.calendar_status()["stored_event_count"] == 2
