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
        with urllib.request.urlopen(post_wdo, timeout=10) as resp:
            assert resp.status == 200
            out_wdo = json.loads(resp.read().decode("utf-8"))
            assert out_wdo["symbol"] == "WDO"
            assert out_wdo["costs_validated"] is False
            assert out_wdo["orders_enabled"] is False
            assert out_wdo["windows_processed_now"] == 1
    finally:
        httpd.shutdown()
        httpd.server_close()
        feed_adapter.set_active_feed_adapter(None)