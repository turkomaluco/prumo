"""Regressões da auditoria de 2026-12-01: cada teste reproduz uma falha encontrada."""
import socket

import pytest
from prumo_engine import controls, safety
from prumo_engine.intelligence_calendar import classify_event, list_events, parse_ics, save_events
from prumo_engine.simulation import PaperSimulator

from test_service_restart import free_port, request, start_engine, stop_engine, wait_health

LIMITS = {
    "max_daily_loss_pct": 3.0, "max_open_risk_pct": 2.0, "max_trades_per_day": 8,
    "max_consecutive_losses": 3, "max_spread_ticks": 2, "max_quote_age_ms": 1000,
    "max_volatility_pct": 1.5, "max_position_units": 2,
}
CONTEXT = {
    "daily_pnl_pct": 0.0, "open_risk_pct": 0.0, "proposed_risk_pct": 0.5, "trades_today": 0,
    "consecutive_losses": 0, "spread_ticks": 1, "quote_age_ms": 100, "volatility_pct": 0.4,
    "proposed_units": 1, "kill_switch_active": False,
}


def intent(**kw):
    base = {"position_id": "p1", "idempotency_key": "k1", "symbol": "WIN", "side": "compra", "units": 1,
            "stop_price": 127900, "target_price": 128200, "timestamp": "2026-12-01T10:00:00-03:00"}
    return {**base, **kw}


def url(port, path):
    return f"http://127.0.0.1:{port}{path}"


# ---------------------------------------------------------------- simulador
def test_stale_entry_tick_is_rejected_when_age_limit_given():
    sim = PaperSimulator()
    sim.update_tick({"symbol": "WIN", "price": 128000, "timestamp": "2026-12-01T09:00:00-03:00"})
    with pytest.raises(ValueError, match="desatualizado"):
        sim.open_position(intent(), risk_approved=True, max_tick_age_ms=1000)


def test_session_stats_are_derived_from_server_state():
    sim = PaperSimulator()
    sim.update_tick({"symbol": "WIN", "price": 128000, "timestamp": "2026-12-01T10:00:00-03:00"})
    sim.open_position(intent(), risk_approved=True)
    sim.close_position("p1", 127950, "2026-12-01T10:01:00-03:00")
    assert sim.session_stats("2026-12-01T11:00:00-03:00") == {"trades_today": 1, "consecutive_losses": 1}
    assert sim.session_stats("2026-12-02T11:00:00-03:00")["trades_today"] == 0


def test_corrupt_state_is_quarantined_and_blocks(tmp_path):
    path = tmp_path / "paper.json"
    path.write_text("{corrompido", encoding="utf-8")
    with pytest.raises(RuntimeError, match="corrompido"):
        PaperSimulator(state_path=path)
    assert not path.exists() and any(p.name.startswith("paper.json.corrompido") for p in tmp_path.iterdir())


# ---------------------------------------------------------------- gate / política
def test_gate_caps_declared_feed_age_and_honors_server_kill_switch():
    declared = {k: True for k in ("real_market_data", "feed_healthy", "out_of_sample_validated",
                                  "calibrated_probability", "positive_net_edge",
                                  "costs_validated_for_contract", "risk_limits_ok", "manual_arming_active")}
    declared.update(kill_switch_active=False, feed_age_ms=4000, max_feed_age_ms=10**12)
    result = safety.evaluate_gate(declared)
    assert result["evidence"]["max_feed_age_ms"] == safety.FEED_AGE_CEILING_MS
    assert result["server_notes"] and result["decision"] == "SINAL_APROVADO"
    declared["feed_age_ms"] = 6000
    assert "Cotação ausente ou desatualizada" in safety.evaluate_gate(declared)["blockers"]
    assert safety.evaluate_gate(declared)["decision"] == "BLOQUEADO"
    assert "Kill switch do servidor ativo" in safety.evaluate_gate(declared, server_kill_switch=True)["blockers"]
    assert safety.evaluate_gate(declared, server_kill_switch=True)["decision"] == "BLOQUEADO"
    assert safety.evaluate_gate(declared)["entry_permitted"] is False


def test_policy_must_be_complete_and_client_can_only_tighten(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    limits, notes = controls.effective_limits(LIMITS)
    assert limits is None and "não aprovada" in notes[0]
    with pytest.raises(ValueError, match="incompleta"):
        controls.set_policy({"max_daily_loss_pct": 1.0})
    controls.set_policy(LIMITS)
    merged, notes = controls.effective_limits({"max_position_units": 1, "max_trades_per_day": 999, "max_spread_ticks": "x"})
    assert merged["max_position_units"] == 1          # mais restrito: aceito
    assert merged["max_trades_per_day"] == 8          # mais frouxo: ignorado
    assert merged["max_spread_ticks"] == 2            # inválido: ignorado
    assert len(notes) == 2


def test_kill_switch_persists_and_requires_boolean(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    assert controls.kill_switch_active() is False
    controls.set_kill_switch(True)
    assert controls.kill_switch_active() is True
    with pytest.raises(ValueError):
        controls.set_kill_switch("false")


# ---------------------------------------------------------------- HTTP
def test_http_risk_cannot_be_bypassed_by_client_declarations(tmp_path):
    port, token = free_port(), "test-only-local-token"
    process = start_engine(port, tmp_path, token)
    try:
        wait_health(port, process)
        request(url(port, "/api/v1/simulation/tick"), token,
                {"symbol": "WIN", "price": 128000, "timestamp": "2026-12-01T10:00:00-03:00"})
        body = {"risk_limits": LIMITS, "risk_context": CONTEXT, "intent": intent()}
        status, out = request(url(port, "/api/v1/simulation/open"), token, body)   # sem política aprovada
        assert status == 409 and any("não aprovada" in b for b in out["risk"]["blockers"])
        assert request(url(port, "/api/v1/policy/risk"), token, LIMITS, method="PUT")[0] == 200
        # intenção com 500 unidades, contexto declarando 1: bloqueado
        status, out = request(url(port, "/api/v1/simulation/open"), token,
                              {**body, "intent": intent(units=500)})
        assert status == 409 and any("difere" in b for b in out["risk"]["blockers"])
        # cliente tenta afrouxar o limite de posição: ignorado, ainda bloqueado
        status, out = request(url(port, "/api/v1/simulation/open"), token, {
            "risk_limits": {**LIMITS, "max_position_units": 1000},
            "risk_context": {**CONTEXT, "proposed_units": 500}, "intent": intent(units=500)})
        assert status == 409 and any("posição" in b for b in out["risk"]["blockers"])
        # kill switch do servidor bloqueia mesmo com contexto dizendo False
        request(url(port, "/api/v1/risk/kill-switch"), token, {"active": True})
        status, out = request(url(port, "/api/v1/simulation/open"), token, body)
        assert status == 409 and any("Kill switch" in b for b in out["risk"]["blockers"])
        request(url(port, "/api/v1/risk/kill-switch"), token, {"active": False})
        assert request(url(port, "/api/v1/simulation/open"), token, body)[0] == 200
    finally:
        stop_engine(process)


def test_http_errors_are_json_with_meaningful_status(tmp_path):
    port, token = free_port(), "test-only-local-token"
    process = start_engine(port, tmp_path, token)
    try:
        wait_health(port, process)
        status, out = request(url(port, "/api/v1/simulation/close"), token,
                              {"position_id": "zz", "price": 1, "timestamp": "2026-12-01T10:00:00-03:00"})
        assert status == 404 and "não encontrada" in out["message"]
        status, out = request(url(port, "/api/v1/simulation/tick"), token, {"symbol": "PETR4", "price": 1, "timestamp": "x"})
        assert status == 400 and "WIN ou WDO" in out["message"]
        status, out = request(url(port, "/api/v1/policy/risk"), token, {"max_daily_loss_pct": 1}, method="PUT")
        assert status == 400
        # abrir sem tick antes era uma conexão derrubada (RuntimeError não tratado)
        request(url(port, "/api/v1/policy/risk"), token, LIMITS, method="PUT")
        status, out = request(url(port, "/api/v1/simulation/open"), token,
                              {"risk_limits": LIMITS, "risk_context": CONTEXT, "intent": intent(symbol="WDO")})
        assert status == 409 and "Sem tick" in out["message"]
    finally:
        stop_engine(process)


def raw_get(port, headers):
    with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
        sock.sendall(("GET /api/v1/system/status HTTP/1.1\r\n" + headers + "Connection: close\r\n\r\n").encode("latin-1"))
        data = b""
        while chunk := sock.recv(4096):
            data += chunk
    return data.decode("latin-1")


def test_http_non_ascii_authorization_and_foreign_host_are_rejected_cleanly(tmp_path):
    port, token = free_port(), "test-only-local-token"
    process = start_engine(port, tmp_path, token)
    try:
        wait_health(port, process)
        assert " 401 " in raw_get(port, f"Host: 127.0.0.1:{port}\r\nAuthorization: Bearer é\r\n")
        assert " 403 " in raw_get(port, f"Host: evil.example\r\nAuthorization: Bearer {token}\r\n")
        assert " 200 " in raw_get(port, f"Host: localhost:{port}\r\nAuthorization: Bearer {token}\r\n")
    finally:
        stop_engine(process)


# ---------------------------------------------------------------- calendário
ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:a
DTSTART:20990101T010000Z
SUMMARY:Divulgação do IPCA
END:VEVENT
BEGIN:VEVENT
UID:b
DTSTART:20990102T010000Z
SUMMARY:Reunião Federal sobre serviços bancários
END:VEVENT
BEGIN:VEVENT
UID:c
DTSTART:20990103T010000Z
SUMMARY:Evento cancelado
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR
"""


def test_classifier_uses_whole_words():
    assert classify_event("Reunião na sede Federal") == "OUTRO_EVENTO_BCB"
    assert classify_event("Seminário sobre serviços bancários") == "OUTRO_EVENTO_BCB"
    assert classify_event("Ata do FOMC (Fed)") == "EXTERIOR"
    assert classify_event("Divulgação do PIB") == "ATIVIDADE_ECONOMICA"


def test_date_filter_normalizes_offsets_and_default_order_is_upcoming_first(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    save_events(parse_ics(ICS))
    # 'a' ocorre em 2099-01-01T01:00Z. Um start "00:00-03:00" de 01/01 equivale a 03:00Z e o EXCLUI
    # (comparar texto, como antes, o incluía). 'c' (cancelado) nunca aparece.
    assert [e["id"] for e in list_events(start="2099-01-01T00:00:00-03:00")["events"]] == ["b"]
    assert [e["id"] for e in list_events(start="2098-12-31T22:00:00-03:00")["events"]] == ["a", "b"]
    with pytest.raises(ValueError):
        list_events(start="2099-01-01")                                     # sem fuso: recusado
    old = {"external_id": "velho", "source": "Banco Central do Brasil", "title": "x", "starts_at": "2001-01-01T00:00:00+00:00",
           "ends_at": None, "all_day": False, "description": "", "url": None, "category": "INFLACAO",
           "affected_instruments": ["WIN"], "raw_hash": "h", "importance": "ALTA", "status": "active"}
    save_events([old])
    assert list_events()["events"][0]["id"] == "a"                          # futuro primeiro, passado depois


def test_cancelled_removed_and_unrelated_events_are_excluded(tmp_path, monkeypatch):
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    events = parse_ics(ICS)
    save_events(events, reconcile=True)
    ids = {e["id"] for e in list_events()["events"]}
    assert ids == {"a", "b"}                                                # 'c' cancelado
    assert list_events(instrument="WIN")["count"] == 1                      # 'b' é evento sem tema: não afeta WIN/WDO
    save_events([e for e in events if e["external_id"] == "a"], reconcile=True)   # 'b' sumiu do feed
    assert {e["id"] for e in list_events()["events"]} == {"a"}
    assert {e["id"] for e in list_events(include_inactive=True)["events"]} == {"a", "b", "c"}
    assert list_events()["events"][0]["importance"] == "ALTA"


# ---------------------------------------------------------------- Windows / processo
def test_timezone_falls_back_to_fixed_offset_without_tzdata(monkeypatch):
    import importlib
    import warnings
    import zoneinfo
    from prumo_engine import tz

    def missing(*args, **kwargs):
        raise zoneinfo.ZoneInfoNotFoundError("sem tzdata (simulado)")

    original = zoneinfo.ZoneInfo
    monkeypatch.setattr(zoneinfo, "ZoneInfo", missing)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        reloaded = importlib.reload(tz)
    assert any(issubclass(w.category, RuntimeWarning) for w in caught)
    from datetime import datetime, timedelta
    assert reloaded.SAO_PAULO.utcoffset(datetime(2026, 12, 1)) == timedelta(hours=-3)
    monkeypatch.setattr(zoneinfo, "ZoneInfo", original)
    importlib.reload(tz)


def test_engine_exits_when_parent_pipe_closes(tmp_path):
    import os
    import subprocess
    import sys
    from test_service_restart import ENGINE_DIR
    port = free_port()
    env = {**os.environ, "PRUMO_DATA_DIR": str(tmp_path), "PRUMO_LOCAL_TOKEN": "t", "PRUMO_EXIT_ON_STDIN_EOF": "1", "PRUMO_NEWS_AUTOREFRESH": "0"}
    process = subprocess.Popen([sys.executable, "-m", "prumo_engine", "--port", str(port)], cwd=ENGINE_DIR, env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_health(port, process)
        process.stdin.close()            # equivale a o Tauri/pai morrer
        assert process.wait(timeout=5) == 0
    finally:
        if process.poll() is None:
            process.kill()
    assert (tmp_path / "session.token").read_text() == "t"
