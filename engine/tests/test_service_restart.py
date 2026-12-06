"""Smoke tests do serviço HTTP e persistência entre reinicializações do processo."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(url, token=None, payload=None, method=None):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=2) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def start_engine(port, data_dir, token):
    env = {**os.environ, "PRUMO_DATA_DIR": str(data_dir), "PRUMO_LOCAL_TOKEN": token, "PRUMO_NEWS_AUTOREFRESH": "0"}
    return subprocess.Popen(
        [sys.executable, "-m", "prumo_engine", "--port", str(port)],
        cwd=ENGINE_DIR, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def wait_health(port, process):
    for _ in range(60):
        if process.poll() is not None:
            raise AssertionError("Prumo Engine encerrou antes de ficar saudável")
        try:
            status, body = request(f"http://127.0.0.1:{port}/health")
            if status == 200 and body.get("status") == "ok":
                return
        except (OSError, TimeoutError):
            pass
        time.sleep(0.1)
    raise AssertionError("Prumo Engine não ficou saudável dentro do prazo")


def stop_engine(process):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def test_http_authentication_and_health(tmp_path):
    port, token = free_port(), "test-only-local-token"
    process = start_engine(port, tmp_path, token)
    try:
        wait_health(port, process)
        assert request(f"http://127.0.0.1:{port}/health")[0] == 200
        assert request(f"http://127.0.0.1:{port}/api/v1/system/status")[0] == 401
        status, body = request(f"http://127.0.0.1:{port}/api/v1/system/status", token)
        assert status == 200
        assert body["order_execution"] == "disabled"
        assert body["original_parameters"]["ok"] is True
    finally:
        stop_engine(process)


def test_database_persists_across_manual_process_restart(tmp_path):
    port, token = free_port(), "test-only-local-token"
    process = start_engine(port, tmp_path, token)
    try:
        wait_health(port, process)
        status, result = request(
            f"http://127.0.0.1:{port}/api/v1/decision/evaluate", token,
            {"ai_recommendation": "BUY", "score": 999},
        )
        assert status == 200 and result["decision"] == "AGUARDAR"
    finally:
        stop_engine(process)

    process = start_engine(port, tmp_path, token)
    try:
        wait_health(port, process)
        status, body = request(f"http://127.0.0.1:{port}/api/v1/system/status", token)
        assert status == 200
        assert body["storage"]["decisions"] == 1
    finally:
        stop_engine(process)


def test_http_paper_simulation_requires_explicit_complete_risk_policy(tmp_path):
    port, token = free_port(), "test-only-local-token"
    process = start_engine(port, tmp_path, token)
    try:
        wait_health(port, process)
        status, tick = request(
            f"http://127.0.0.1:{port}/api/v1/simulation/tick", token,
            {"symbol": "WIN", "price": 128000, "timestamp": "2026-12-01T10:00:00-03:00"},
        )
        assert status == 200 and tick["mode"] == "PAPER"
        status, blocked = request(
            f"http://127.0.0.1:{port}/api/v1/simulation/open", token,
            {"intent": {"position_id": "p1", "idempotency_key": "k1", "symbol": "WIN",
                         "side": "compra", "units": 1, "stop_price": 127900,
                         "target_price": 128200, "timestamp": "2026-12-01T10:00:00-03:00"}},
        )
        assert status == 409 and blocked["error"] == "risk_blocked"
        _, snapshot = request(f"http://127.0.0.1:{port}/api/v1/simulation/status", token)
        assert snapshot["open_positions"] == []
        assert snapshot["orders_enabled"] is False
    finally:
        stop_engine(process)


def test_http_paper_trade_runs_only_after_all_risk_controls_pass(tmp_path):
    port, token = free_port(), "test-only-local-token"
    process = start_engine(port, tmp_path, token)
    limits = {
        "max_daily_loss_pct": 3.0, "max_open_risk_pct": 2.0,
        "max_trades_per_day": 8, "max_consecutive_losses": 3,
        "max_spread_ticks": 2, "max_quote_age_ms": 1000,
        "max_volatility_pct": 1.5, "max_position_units": 2,
    }
    context = {
        "daily_pnl_pct": 0.0, "open_risk_pct": 0.0, "proposed_risk_pct": 0.5,
        "trades_today": 0, "consecutive_losses": 0, "spread_ticks": 1,
        "quote_age_ms": 100, "volatility_pct": 0.4, "proposed_units": 1,
        "kill_switch_active": False,
    }
    try:
        wait_health(port, process)
        status, policy = request(f"http://127.0.0.1:{port}/api/v1/policy/risk", token, limits, method="PUT")
        assert status == 200 and policy["approved"] is True
        request(f"http://127.0.0.1:{port}/api/v1/simulation/tick", token,
                {"symbol": "WDO", "price": 6000.0, "timestamp": "2026-12-01T10:00:00-03:00"})
        status, opened = request(
            f"http://127.0.0.1:{port}/api/v1/simulation/open", token,
            {"risk_limits": limits, "risk_context": context,
             "intent": {"position_id": "paper-wdo-1", "idempotency_key": "wdo-idem-1",
                        "symbol": "WDO", "side": "venda", "units": 1,
                        "stop_price": 6010.0, "target_price": 5980.0,
                        "timestamp": "2026-12-01T10:00:00-03:00", "entry_cost": 0.5}},
        )
        assert status == 200
        assert opened["position"]["mode"] == "PAPER"
        assert opened["orders_enabled"] is False
        status, closed = request(
            f"http://127.0.0.1:{port}/api/v1/simulation/close", token,
            {"position_id": "paper-wdo-1", "price": 5990.0,
             "timestamp": "2026-12-01T10:02:00-03:00", "exit_cost": 0.5},
        )
        assert status == 200
        assert closed["net_pnl"] == 9.0
        assert closed["orders_enabled"] is False
    finally:
        stop_engine(process)


def test_http_rejects_negative_content_length(tmp_path):
    port, token = free_port(), "test-only-local-token"
    process = start_engine(port, tmp_path, token)
    try:
        wait_health(port, process)
        with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
            request_bytes = (
                "POST /api/v1/simulation/tick HTTP/1.1\r\n"
                "Host: 127.0.0.1\r\n"
                f"Authorization: Bearer {token}\r\n"
                "Content-Type: application/json\r\n"
                "Content-Length: -1\r\n"
                "Connection: close\r\n\r\n"
            ).encode()
            sock.sendall(request_bytes)
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
            response = b"".join(chunks).decode("utf-8", errors="replace")
        assert "400 Bad Request" in response
        assert "invalid_content_length" in response
    finally:
        stop_engine(process)


def test_intelligence_calendar_endpoints_are_authenticated_and_fail_closed(tmp_path):
    port, token = free_port(), "test-only-local-token"
    process = start_engine(port, tmp_path, token)
    try:
        wait_health(port, process)
        assert request(f"http://127.0.0.1:{port}/api/v1/intelligence/calendar/status")[0] == 401
        status, body = request(f"http://127.0.0.1:{port}/api/v1/intelligence/calendar/status", token)
        assert status == 200
        assert body["stored_event_count"] == 0
        assert body["stale"] is True
        assert body["orders_enabled"] is False
        status, body = request(f"http://127.0.0.1:{port}/api/v1/intelligence/calendar/events?instrument=WIN&limit=10", token)
        assert status == 200 and body["events"] == []
    finally:
        stop_engine(process)
