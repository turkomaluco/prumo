from __future__ import annotations

import importlib
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest


@pytest.fixture()
def engine_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    data_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)

    profiles = {
        "brokers": {
            "inter": {
                "validated": True,
                "symbols": {
                    "WIN": {
                        "per_contract_fee": 0.3,
                        "margin_per_contract": 150.0,
                        "default_slippage_pts": 5.0,
                    }
                },
            },
            "xp": {
                "validated": False,
                "symbols": {
                    "WIN": {
                        "per_contract_fee": 0.8,
                        "margin_per_contract": 150.0,
                        "default_slippage_pts": 5.0,
                    }
                },
            },
        }
    }
    (config_dir / "broker-cost-profiles.json").write_text(
        json.dumps(profiles, ensure_ascii=False),
        encoding="utf-8",
    )

    monkeypatch.setenv("PRUMO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("PRUMO_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("PRUMO_NEWS_AUTOREFRESH", "0")

    import prumo_engine.storage as storage_mod
    import prumo_engine.forward_journal as fj_mod
    import prumo_engine.server as server_mod

    importlib.reload(storage_mod)
    importlib.reload(fj_mod)
    server_mod = importlib.reload(server_mod)
    fj_mod.initialize_journal_storage()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_mod.Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    try:
        yield {
            "base_url": f"http://127.0.0.1:{port}",
            "token": server_mod.TOKEN,
            "connect": storage_mod.connect,
        }
    finally:
        httpd.shutdown()
        httpd.server_close()


def _request_json(
    url: str,
    token: str,
    method: str = "GET",
    payload: dict | None = None,
) -> tuple[int, dict]:
    headers = {"Authorization": f"Bearer {token}"}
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


def test_resolve_costs_validated_and_unvalidated_fail_closed(engine_server: dict) -> None:
    base_url = engine_server["base_url"]
    token = engine_server["token"]

    status_inter, body_inter = _request_json(
        f"{base_url}/api/v1/costs/resolve?symbol=WIN&broker=inter",
        token=token,
    )
    assert status_inter == 200
    assert body_inter["source"] == "broker_profile"
    assert body_inter["per_contract_fee"] == pytest.approx(0.3)
    assert body_inter["default_slippage_pts"] == pytest.approx(5.0)
    assert body_inter["validated"] is True
    assert body_inter["fail_closed"] is False
    assert body_inter["orders_enabled_allowed"] is True
    assert body_inter["orders_enabled"] is False

    status_xp, body_xp = _request_json(
        f"{base_url}/api/v1/costs/resolve?symbol=WIN&broker=xp",
        token=token,
    )
    assert status_xp == 200
    assert body_xp["source"] == "broker_profile"
    assert body_xp["per_contract_fee"] == pytest.approx(0.8)
    assert body_xp["default_slippage_pts"] == pytest.approx(5.0)
    assert body_xp["validated"] is False
    assert body_xp["fail_closed"] is True
    assert body_xp["orders_enabled_allowed"] is False
    assert body_xp["orders_enabled"] is False


def test_post_journal_decision_auto_cost_and_fail_closed(engine_server: dict) -> None:
    base_url = engine_server["base_url"]
    token = engine_server["token"]
    connect_fn = engine_server["connect"]

    base_payload = {
        "symbol": "WIN",
        "side": "compra",
        "strategy_id": "afternoon_mean_reversion_5m",
        "decision": "COMPRA_PAPER",
        "entry_price_ref": 170965.0,
        "stop_price": 170715.0,
        "target_price": 171340.0,
    }

    status_inter, res_inter = _request_json(
        f"{base_url}/api/v1/journal/decisions",
        token=token,
        method="POST",
        payload={**base_payload, "broker": "inter"},
    )
    assert status_inter in (200, 201)
    assert res_inter["status"] == "PENDING"
    assert res_inter["orders_enabled"] is False
    assert res_inter["cost_resolution"]["validated"] is True
    assert res_inter["cost_resolution"]["fail_closed"] is False
    assert res_inter["cost_resolution"]["orders_enabled_allowed"] is True

    status_xp, res_xp = _request_json(
        f"{base_url}/api/v1/journal/decisions",
        token=token,
        method="POST",
        payload={**base_payload, "broker": "xp"},
    )
    assert status_xp in (200, 201)
    assert res_xp["status"] == "PENDING"
    assert res_xp["orders_enabled"] is False
    assert res_xp["cost_resolution"]["validated"] is False
    assert res_xp["cost_resolution"]["fail_closed"] is True
    assert res_xp["cost_resolution"]["orders_enabled_allowed"] is False

    with connect_fn() as db:
        row_inter = db.execute(
            "SELECT expected_cost, expected_slippage_pts FROM forward_journal WHERE decision_id = ?",
            (res_inter["decision_id"],),
        ).fetchone()
        row_xp = db.execute(
            "SELECT expected_cost, expected_slippage_pts FROM forward_journal WHERE decision_id = ?",
            (res_xp["decision_id"],),
        ).fetchone()

    assert row_inter is not None
    assert row_inter["expected_cost"] == pytest.approx(0.6)
    assert row_inter["expected_slippage_pts"] == pytest.approx(5.0)

    assert row_xp is not None
    assert row_xp["expected_cost"] == pytest.approx(1.6)
    assert row_xp["expected_slippage_pts"] == pytest.approx(5.0)


def test_missing_broker_keeps_fail_closed(engine_server: dict) -> None:
    base_url = engine_server["base_url"]
    token = engine_server["token"]

    status_resolve, body_resolve = _request_json(
        f"{base_url}/api/v1/costs/resolve?symbol=WIN&broker=clear_nao_cadastrada",
        token=token,
    )
    assert status_resolve == 200
    assert body_resolve["validated"] is False
    assert body_resolve["fail_closed"] is True
    assert body_resolve["orders_enabled_allowed"] is False
    assert body_resolve["orders_enabled"] is False

    status_post, body_post = _request_json(
        f"{base_url}/api/v1/journal/decisions",
        token=token,
        method="POST",
        payload={
            "symbol": "WIN",
            "side": "compra",
            "strategy_id": "afternoon_mean_reversion_5m",
            "decision": "COMPRA_PAPER",
            "entry_price_ref": 170965.0,
            "stop_price": 170715.0,
            "target_price": 171340.0,
            "broker": "clear_nao_cadastrada",
        },
    )
    assert status_post in (200, 201)
    assert body_post["status"] == "PENDING"
    assert body_post["orders_enabled"] is False
    assert body_post["cost_resolution"]["validated"] is False
    assert body_post["cost_resolution"]["fail_closed"] is True
    assert body_post["cost_resolution"]["orders_enabled_allowed"] is False
