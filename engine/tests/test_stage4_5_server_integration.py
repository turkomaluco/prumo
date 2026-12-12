"""Integração HTTP ponta-a-ponta dos Estágios 4 e 5 do MANIFESTO PRUMO QUANT.

Valida:
- Alerta sequencial de edge decay (`POST /api/v1/monitoring/drift`) trava persistentemente em SQLite
  e força automaticamente `AGUARDAR` em `POST /api/v1/decision/evaluate` mesmo com evidências True.
- Rearme exige confirmação explícita (`confirm=true`) em `POST /api/v1/monitoring/drift/reset`.
- `GET /api/v1/costs/audit` valida specs oficiais B3 WIN/WDO e confirma `wdo_audit_pending=True`.
- `GET /api/v1/data/quality` e heartbeat do `FeedWatchdog` em `/api/v1/feed/status`.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from prumo_engine import server


def _req(url: str, token: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_http_drift_latch_blocks_gate_and_audit_endpoints_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "stage45-integration-token-42"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PRUMO_LOCAL_TOKEN", token)
    monkeypatch.setattr(server, "TOKEN", token)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    full_ev = {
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
    }

    try:
        # 1. Auditoria tarifária B3 via API
        st_aud, aud = _req(f"{base}/api/v1/costs/audit", token)
        assert st_aud == 200
        assert aud["all_contract_specs_match_official_b3"] is True
        assert aud["wdo_audit_pending"] is True
        assert aud["orders_enabled"] is False
        assert aud["fail_closed"] is True

        # 2. Qualidade de dados Parquet via API
        st_dq, dq = _req(f"{base}/api/v1/data/quality", token)
        assert st_dq == 200 and dq["orders_enabled"] is False
        assert "WIN" in dq["manifests"] and "WDO" in dq["manifests"]

        # 3. FeedWatchdog registra heartbeat quando tick chega em /api/v1/simulation/tick
        st_tick, _ = _req(
            f"{base}/api/v1/simulation/tick",
            token,
            method="POST",
            payload={"symbol": "WIN", "price": 130000.0, "timestamp": "2026-12-11T10:00:00-03:00"},
        )
        assert st_tick == 200
        st_feed, feed_body = _req(f"{base}/api/v1/feed/status", token)
        assert st_feed == 200
        assert feed_body["watchdog"]["healthy"] is True
        assert feed_body["orders_enabled"] is False

        # 4. Dispara DRIFT_ALERT sequencial (Page-Hinkley/CUSUM) -> trava persistente
        trades = [{"net_pnl": 80.0, "slippage_pts": 5.0}] * 10 + [{"net_pnl": -95.0, "slippage_pts": 15.0}] * 10
        st_drift, drift_res = _req(
            f"{base}/api/v1/monitoring/drift",
            token,
            method="POST",
            payload={
                "baseline": {"expected_win_rate": 0.55, "expected_avg_pnl": 70.0, "expected_slippage_pts": 5.0},
                "observed_trades": trades,
                "min_sample": 15,
            },
        )
        assert st_drift == 200 and drift_res["drift_detected"] is True

        st_ds, ds = _req(f"{base}/api/v1/monitoring/drift/status", token)
        assert st_ds == 200 and ds["active"] is True and ds["orders_enabled"] is False

        # 5. Com drift ativo no servidor, evaluate_gate FORÇA BLOQUEADO mesmo com todas evidências True
        st_gate, gate_res = _req(f"{base}/api/v1/decision/evaluate", token, method="POST", payload=full_ev)
        assert st_gate == 200
        assert gate_res["decision"] == "BLOQUEADO"
        assert gate_res["entry_permitted"] is False
        assert gate_res["order_execution_enabled"] is False
        assert any("drift" in b.lower() for b in gate_res["blockers"])

        # 6. Reset sem confirmação explícita é recusado (400); com confirm=true limpa o latch
        st_bad_reset, _ = _req(f"{base}/api/v1/monitoring/drift/reset", token, method="POST", payload={"confirm": False})
        assert st_bad_reset == 400

        st_ok_reset, reset_res = _req(f"{base}/api/v1/monitoring/drift/reset", token, method="POST", payload={"confirm": True})
        assert st_ok_reset == 200 and reset_res["active"] is False and reset_res["orders_enabled"] is False

        # 7. Microestrutura L2 e Governança Consolidada (estritamente somente leitura)
        st_ms, ms = _req(f"{base}/api/v1/microstructure/status", token)
        assert st_ms == 200
        assert ms["engine_ready"] is True
        assert ms["default_signal"] == "AGUARDAR"
        assert ms["entry_permitted"] is False
        assert ms["orders_enabled"] is False
        assert ms["fail_closed"] is True
        assert "WIN" in ms["symbols"] and "WDO" in ms["symbols"]

        st_gov, gov = _req(f"{base}/api/v1/governance/summary", token)
        assert st_gov == 200
        assert gov["authority"] == "python_only"
        assert gov["safety_locks"]["seed"] == 42
        assert gov["safety_locks"]["fail_closed"] is True
        assert gov["safety_locks"]["orders_enabled"] is False
        assert gov["safety_locks"]["entry_permitted"] is False
        assert gov["safety_locks"]["default_decision"] == "AGUARDAR"
        assert gov["b3_cost_audit"]["wdo_audit_pending"] is True
        assert gov["research_ledger"]["approved_for_live_count"] == 0
        assert gov["drift_latch"]["drift_clear"] is True
        assert gov["orders_enabled"] is False
        assert gov["entry_permitted"] is False

        # 8. Rotas de governança e microestrutura são somente leitura (POST/PUT rejeitados com 404)
        for ro_path in (
            "/api/v1/governance/summary",
            "/api/v1/microstructure/status",
            "/api/v1/research/ledger/verify",
            "/api/v1/reproducibility",
        ):
            st_post, _ = _req(f"{base}{ro_path}", token, method="POST", payload={"orders_enabled": True})
            st_put, _ = _req(f"{base}{ro_path}", token, method="PUT", payload={"entry_permitted": True})
            assert st_post == 404 and st_put == 404

        # 9. Verificação criptográfica do Trial Ledger e Manifesto de Reprodutibilidade via HTTP
        st_ver, ver = _req(f"{base}/api/v1/research/ledger/verify", token)
        assert st_ver == 200 and ver["valid"] is True and ver["orders_enabled"] is False
        st_rep, rep = _req(f"{base}/api/v1/reproducibility", token)
        assert st_rep == 200 and rep["seed"] == 42 and rep["orders_enabled"] is False
        assert len(rep["config_sha256"]["manifesto_md"]) == 64

        # 10. Divergência em /api/v1/orders/reconcile aciona circuit breaker e bloqueia evaluate_gate (Estágio 5)
        st_rec, rec = _req(f"{base}/api/v1/orders/reconcile", token, method="POST", payload={"external_positions": {"WIN": 5, "WDO": 0}})
        assert st_rec == 409 and rec["breaker_tripped"] is True and rec["orders_enabled"] is False

        st_gb, gb = _req(f"{base}/api/v1/decision/evaluate", token, method="POST", payload=full_ev)
        assert st_gb == 200 and gb["decision"] == "BLOQUEADO" and gb["entry_permitted"] is False
        assert any("Circuit breaker" in b for b in gb["blockers"])

        # Rearma circuit breaker explicitamente (confirm=true) para deixar estado limpo
        st_rst, rst = _req(f"{base}/api/v1/orders/breaker/reset", token, method="POST", payload={"confirm": True})
        assert st_rst == 200 and rst["breaker_tripped"] is False and rst["orders_enabled"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()
