from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

from prumo_engine import feed_adapter, server


def _make_bars(n: int = 80, base_price: float = 130000.0, step_pts: float = 35.0) -> list[dict]:
    bars: list[dict] = []
    base = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)
    px = base_price
    for i in range(n):
        delta = step_pts if (i % 6 < 3) else -(step_pts * 0.6)
        o = px
        c = round(o + delta, 2)
        h = round(max(o, c) + step_pts * 0.8, 2)
        low_v = round(min(o, c) - step_pts * 0.8, 2)
        bars.append({
            "timestamp": (base + timedelta(minutes=5 * i)).isoformat(),
            "open": o,
            "high": h,
            "low": low_v,
            "close": c,
            "volume": 100.0 + (i % 5) * 20.0,
        })
        px = c
    return bars


def test_feed_status_and_research_cycle_via_http(tmp_path, monkeypatch) -> None:
    token = "test-prumo-local-token-42"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PRUMO_LOCAL_TOKEN", token)
    monkeypatch.setenv("PYTHONHASHSEED", "42")
    monkeypatch.setattr(server, "TOKEN", token)

    replay = feed_adapter.DeterministicReplayAdapter([
        feed_adapter.TickEvent("WIN", 130050.0, 2.0, "2026-11-02T09:05:00+00:00", 130045.0, 130050.0, 1.0),
    ])
    replay.connect()
    replay.subscribe("WIN")
    feed_adapter.set_active_feed_adapter(replay)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    auth_headers = {"Authorization": f"Bearer {token}"}

    try:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/feed/status", timeout=5)
            raise AssertionError("Esperado HTTP 401 sem token")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        get_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/feed/status",
            headers=auth_headers,
            method="GET",
        )
        with urllib.request.urlopen(get_req, timeout=5) as resp:
            assert resp.status == 200
            st = json.loads(resp.read().decode("utf-8"))
            assert st["active_adapter"] == "deterministic_replay"
            assert st["orders_enabled"] is False

        win_payload = json.dumps({
            "symbol": "WIN",
            "bars": _make_bars(80, base_price=130000.0, step_pts=35.0),
            "window_bars": 40,
            "step_bars": 20,
            "max_windows": 2,
            "use_ai_audit": False,
        }).encode("utf-8")
        post_win = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/research/cycle",
            data=win_payload,
            headers={**auth_headers, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(post_win, timeout=10) as resp:
            assert resp.status == 200
            out_win = json.loads(resp.read().decode("utf-8"))
            assert out_win["symbol"] == "WIN"
            assert out_win["orders_enabled"] is False
            assert out_win["windows_processed_now"] == 2

        # WDO (costs_validated=False) bloqueado fail-closed via require_validated_costs=True (HTTP 400)
        wdo_payload = json.dumps({
            "symbol": "WDO",
            "bars": _make_bars(80, base_price=5500.0, step_pts=3.0),
            "window_bars": 40,
            "step_bars": 20,
            "max_windows": 1,
            "use_ai_audit": False,
        }).encode("utf-8")
        post_wdo = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/research/cycle",
            data=wdo_payload,
            headers={**auth_headers, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(post_wdo, timeout=10)
            raise AssertionError("Esperado HTTP 400 fail-closed para WDO sem custos validados")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            err_wdo = json.loads(exc.read().decode("utf-8"))
            assert "nao validado" in err_wdo["message"]

        # WIN com corretora rico (validated=False sem nota SINACOR) também bloqueado fail-closed
        rico_payload = json.dumps({
            "symbol": "WIN",
            "broker_id": "rico",
            "bars": _make_bars(80, base_price=130000.0, step_pts=35.0),
            "window_bars": 40,
            "step_bars": 20,
            "max_windows": 1,
            "use_ai_audit": False,
        }).encode("utf-8")
        post_rico = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/research/cycle",
            data=rico_payload,
            headers={**auth_headers, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(post_rico, timeout=10)
            raise AssertionError("Esperado HTTP 400 fail-closed para WIN+rico sem nota SINACOR")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            err_rico = json.loads(exc.read().decode("utf-8"))
            assert "nao validado" in err_rico["message"]

        # /api/v1/backtest/run exige require_validated_costs=True: bloqueia WDO (mesmo tentando spoofar validated=True),
        # bloqueia WIN+rico e aceita WIN+inter mantendo orders_enabled=False
        bt_bars = _make_bars(10, base_price=130000.0, step_pts=35.0)
        bt_sig = [{"bar_index": 1, "side": "compra", "stop_price": 129800.0, "target_price": 130300.0}]

        for bad_label, bad_body in [
            ("WDO_spoof", {"symbol": "WDO", "bars": bt_bars, "signals": bt_sig, "contract_spec": {"validated": True}}),
            ("WIN_rico", {"symbol": "WIN", "broker_id": "rico", "bars": bt_bars, "signals": bt_sig}),
            ("WIN_fee_override", {"symbol": "WIN", "bars": bt_bars, "signals": bt_sig, "contract_spec": {"per_contract_fee": 0.0, "validated": True}}),
        ]:
            req_bad = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/backtest/run",
                data=json.dumps(bad_body).encode("utf-8"),
                headers={**auth_headers, "Content-Type": "application/json"},
                method="POST",
            )
            try:
                urllib.request.urlopen(req_bad, timeout=10)
                raise AssertionError(f"Esperado HTTP 400 fail-closed em /api/v1/backtest/run ({bad_label})")
            except urllib.error.HTTPError as exc:
                assert exc.code == 400
                err_bt = json.loads(exc.read().decode("utf-8"))
                assert "nao validado" in err_bt["message"]

        req_ok = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/backtest/run",
            data=json.dumps({"symbol": "WIN", "broker_id": "inter", "bars": bt_bars, "signals": bt_sig}).encode("utf-8"),
            headers={**auth_headers, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=10) as resp:
            assert resp.status == 200
            out_bt = json.loads(resp.read().decode("utf-8"))
            assert out_bt["costs_validated"] is True
            assert out_bt["orders_enabled"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()
        feed_adapter.set_active_feed_adapter(None)