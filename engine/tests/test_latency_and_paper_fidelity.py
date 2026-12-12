"""Testes do Estágio 1 (penalidade de latência) e Estágio 4 (confronto teórico vs. simulado em tempo real)."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from prumo_engine import drift_monitor, execution_model, server


def test_latency_penalty_reduces_net_pnl_monotonically_in_backtest() -> None:
    assert execution_model.estimate_latency_penalty_points(0.0, 0.10, 5.0, 130000.0) == 0.0
    lat_pts = execution_model.estimate_latency_penalty_points(300.0, 0.10, 5.0, 130000.0)
    assert lat_pts >= 5.0 and lat_pts % 5.0 == 0.0

    bars = [
        {"timestamp": f"2026-12-07T10:{i:02d}:00-03:00", "open": 130000.0 + i * 25.0, "high": 130080.0 + i * 25.0,
         "low": 129970.0 + i * 25.0, "close": 130030.0 + i * 25.0, "volatility_pct": 0.12}
        for i in range(30)
    ]
    signals = [{"bar_index": 2, "side": "compra", "stop_price": 129700.0, "target_price": 130600.0}]

    bt_zero = execution_model.run_unified_backtest(bars, signals, symbol="WIN", latency_ms=0.0)
    bt_slow = execution_model.run_unified_backtest(bars, signals, symbol="WIN", latency_ms=400.0)

    assert bt_zero["trades_count"] == 1 and bt_slow["trades_count"] == 1
    assert bt_zero["trades"][0]["latency_penalty_in_pts"] == 0.0
    assert bt_slow["trades"][0]["latency_penalty_in_pts"] >= 5.0
    assert bt_slow["trades"][0]["slippage_in_pts"] > bt_zero["trades"][0]["slippage_in_pts"]
    assert bt_slow["net_pnl"] < bt_zero["net_pnl"]
    assert bt_slow["orders_enabled"] is False


def test_evaluate_paper_vs_theoretical_nominal_and_failure_modes() -> None:
    theo = [{"net_pnl": 40.0, "slippage_pts": 5.0} for _ in range(15)]
    sim_ok = [{"net_pnl": 38.0, "slippage_pts": 5.5, "latency_ms": 85.0} for _ in range(15)]

    ok = drift_monitor.evaluate_paper_vs_theoretical(theo, sim_ok)
    assert ok["status"] == "FIDELITY_OK"
    assert ok["fidelity_ok"] is True
    assert ok["fill_rate"] == 1.0
    assert ok["decision"] == "AGUARDAR"
    assert ok["entry_permitted"] is False
    assert ok["orders_enabled"] is False

    # Falha composta: fill rate baixo (10/15=66.7%), latência p95 alta (800ms), slippage 3x e aderência de PnL baixa
    sim_bad = [{"net_pnl": 5.0, "slippage_pts": 15.0, "latency_ms": 800.0} for _ in range(10)]
    bad = drift_monitor.evaluate_paper_vs_theoretical(theo, sim_bad)
    assert bad["status"] == "FIDELITY_ALERT"
    assert bad["fidelity_ok"] is False
    assert bad["decision"] == "AGUARDAR"
    assert bad["entry_permitted"] is False
    assert bad["orders_enabled"] is False
    assert any("preenchimento" in a for a in bad["alerts"])
    assert any("Latência" in a for a in bad["alerts"])
    assert any("Slippage" in a for a in bad["alerts"])
    assert any("Aderência" in a for a in bad["alerts"])


def _http_req(url: str, token: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Host": "127.0.0.1", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_http_paper_fidelity_alert_latches_and_blocks_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "fidelity-test-token-42"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PRUMO_LOCAL_TOKEN", token)
    monkeypatch.setattr(server, "TOKEN", token)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        theo = [{"net_pnl": 50.0, "slippage_pts": 5.0} for _ in range(12)]
        sim_bad = [{"net_pnl": -10.0, "slippage_pts": 15.0, "latency_ms": 900.0} for _ in range(10)]
        st, body = _http_req(
            f"{base}/api/v1/monitoring/paper-fidelity",
            token,
            {"theoretical_trades": theo, "simulated_trades": sim_bad},
        )
        assert st == 200 and body["status"] == "FIDELITY_ALERT" and body["orders_enabled"] is False

        # Alerta travado impede promoção no portão determinístico (Estágio 5)
        st_g, gate = _http_req(
            f"{base}/api/v1/decision/evaluate",
            token,
            {
                "real_market_data": True,
                "feed_healthy": True,
                "feed_age_ms": 100,
                "out_of_sample_validated": True,
                "calibrated_probability": True,
                "positive_net_edge": True,
                "costs_validated_for_contract": True,
                "risk_limits_ok": True,
                "kill_switch_active": False,
                "manual_arming_active": True,
            },
        )
        assert st_g == 200
        assert gate["decision"] == "BLOQUEADO"
        assert gate["entry_permitted"] is False
        assert gate["order_execution_enabled"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()
