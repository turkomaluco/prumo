from __future__ import annotations

import json
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

from prumo_engine import feed_adapter, server


def _make_bars(n: int = 80) -> list[dict]:
    bars: list[dict] = []
    base = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)
    px = 130000.0
    for i in range(n):
        delta = 40.0 if (i % 6 < 3) else -25.0
        o = px
        c = round(o + delta, 2)
        h = round(max(o, c) + 35.0, 2)
        low_v = round(min(o, c) - 35.0, 2)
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

        payload = json.dumps({
            "symbol": "WIN",
            "bars": _make_bars(80),
            "window_bars": 40,
            "step_bars": 20,
            "max_windows": 2,
            "use_ai_audit": False,
        }).encode("utf-8")
        post_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/research/cycle",
            data=payload,
            headers={**auth_headers, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(post_req, timeout=10) as resp:
            assert resp.status == 200
            out = json.loads(resp.read().decode("utf-8"))
            assert out["symbol"] == "WIN"
            assert out["orders_enabled"] is False
            assert out["windows_processed_now"] == 2
    finally:
        httpd.shutdown()
        httpd.server_close()
        feed_adapter.set_active_feed_adapter(None)