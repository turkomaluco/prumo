"""Testes de regressão da auditoria e evolução técnica de 2026-12-11 (seed=42, fail_closed=true, orders_enabled=false)."""
from __future__ import annotations

import io
import json
import os
import random
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import prumo_engine
from prumo_engine import (
    batch_research,
    execution_model,
    feed_adapter,
    intelligence_calendar,
    news,
    server,
    validation,
)


def _req(url: str, token: str, method: str = "GET", payload: dict | bytes | None = None) -> tuple[int, dict]:
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1"}
    data: bytes | None = None
    if isinstance(payload, bytes):
        headers["Content-Type"] = "application/json"
        data = payload
    elif payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_version_synced_and_runtime_guards() -> None:
    assert prumo_engine.__version__ == "0.8.1"
    assert os.environ.get("PRUMO_SEED") == "42"
    assert os.environ.get("PRUMO_FAIL_CLOSED") == "true"
    assert os.environ.get("PRUMO_ORDERS_ENABLED") == "false"


def test_redirect_handler_blocks_foreign_host_before_connection_and_propagates_anchor() -> None:
    # News handler
    nh = news._ValidatingRedirectHandler()
    req_news = urllib.request.Request("https://feeds.example.com/rss.xml")
    req_news._prumo_anchor_url = "https://feeds.example.com/rss.xml"
    fp = io.BytesIO(b"")
    with pytest.raises(urllib.error.HTTPError, match="não permitido"):
        nh.redirect_request(req_news, fp, 302, "Found", {}, "https://evil.attacker.net/payload")
    assert fp.closed

    allowed_req = nh.redirect_request(req_news, io.BytesIO(b""), 302, "Found", {}, "https://cdn.example.com/rss.xml")
    assert allowed_req is not None
    assert getattr(allowed_req, "_prumo_anchor_url", None) == "https://feeds.example.com/rss.xml"

    # Calendar handler: exige host exato www.bcb.gov.br (rejeita subdomínio arbitrário e domínio externo)
    ch = intelligence_calendar._ValidatingRedirectHandler()
    req_cal = urllib.request.Request(intelligence_calendar.BCB_ICS_URL)
    req_cal._prumo_anchor_url = intelligence_calendar.BCB_ICS_URL
    req_cal._prumo_exact_host = True
    fp2 = io.BytesIO(b"")
    with pytest.raises(urllib.error.HTTPError, match="não permitido"):
        ch.redirect_request(req_cal, fp2, 301, "Moved", {}, "https://evil.example.org/cal.ics")
    assert fp2.closed

    fp_sub = io.BytesIO(b"")
    with pytest.raises(urllib.error.HTTPError, match="não permitido"):
        ch.redirect_request(req_cal, fp_sub, 302, "Found", {}, "https://dados.bcb.gov.br/calendario.ics")
    assert fp_sub.closed

    # Mesmo quando o handler global ativo for news._ValidatingRedirectHandler, _prumo_exact_host bloqueia subdomínios
    fp_sub_news = io.BytesIO(b"")
    with pytest.raises(urllib.error.HTTPError, match="não permitido"):
        nh.redirect_request(req_cal, fp_sub_news, 302, "Found", {}, "https://dados.bcb.gov.br/calendario.ics")
    assert fp_sub_news.closed

    ok_cal = ch.redirect_request(
        req_cal, io.BytesIO(b""), 302, "Found", {}, "https://www.bcb.gov.br/acessoinformacao/calendariobc_v2.ics"
    )
    assert ok_cal is not None
    assert getattr(ok_cal, "_prumo_anchor_url", None) == intelligence_calendar.BCB_ICS_URL
    assert getattr(ok_cal, "_prumo_exact_host", False) is True

    # Idempotência do instalador
    news._install_redirect_guard()
    intelligence_calendar._install_redirect_guard()
    opener = getattr(urllib.request, "_opener", None)
    assert opener is not None
    assert any(getattr(h, "_prumo_validating_redirect", False) for h in opener.handlers)


def test_execution_model_override_fee_without_validated_flag_fails_closed() -> None:
    bars = [
        {"timestamp": "2026-12-07T10:00:00-03:00", "open": 130000.0, "high": 130050.0, "low": 129950.0, "close": 130000.0, "volatility_pct": 0.0},
        {"timestamp": "2026-12-07T10:05:00-03:00", "open": 130000.0, "high": 130250.0, "low": 129980.0, "close": 130200.0, "volatility_pct": 0.0},
        {"timestamp": "2026-12-07T10:10:00-03:00", "open": 130200.0, "high": 130220.0, "low": 130180.0, "close": 130210.0, "volatility_pct": 0.0},
    ]
    sig = [{"bar_index": 0, "side": "compra", "stop_price": 129900.0, "target_price": 130200.0}]

    res = execution_model.run_unified_backtest(
        bars,
        sig,
        symbol="WIN",
        spec_overrides={"per_contract_fee": 0.0},
        spread_ticks=0.0,
    )
    assert res["costs_validated"] is False
    assert res["orders_enabled"] is False

    with pytest.raises(ValueError, match="nao validado"):
        execution_model.run_unified_backtest(
            bars,
            sig,
            symbol="WIN",
            spec_overrides={"per_contract_fee": 0.0},
            spread_ticks=0.0,
            require_validated_costs=True,
        )


def test_batch_research_wdo_fail_closed_and_overlap_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    rng = random.Random(42)
    bars = []
    px = 5500.0
    base = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)
    for i in range(600):
        delta = 4.0 if (i % 10 < 5) else -3.5
        o = round(px, 2)
        c = round(o + delta + rng.uniform(-0.5, 0.5), 2)
        h = round(max(o, c) + 2.0, 2)
        lo = round(min(o, c) - 2.0, 2)
        bars.append({
            "timestamp": (base + timedelta(minutes=5 * i)).isoformat(),
            "open": o,
            "high": h,
            "low": lo,
            "close": c,
            "volume": 100.0,
            "volatility_pct": 0.05,
        })
        px = c

    # WDO (costs_validated=False) falha fechado explicitamente com require_validated_costs=True
    with pytest.raises(ValueError, match="nao validado"):
        batch_research.run_research_cycle(
            bars=bars,
            symbol="WDO",
            window_bars=300,
            step_bars=150,
            max_windows=2,
            use_ai_audit=False,
        )

    # Corretora não validada (ex.: rico sem nota SINACOR) também falha fechado mesmo no WIN
    with pytest.raises(ValueError, match="nao validado"):
        batch_research.run_research_cycle(
            bars=bars,
            symbol="WIN",
            broker_id="rico",
            window_bars=300,
            step_bars=150,
            max_windows=2,
            use_ai_audit=False,
        )

    # WIN com custos validados (inter) executa e preserva sinalização de sobreposição e travas
    report = batch_research.run_research_cycle(
        bars=bars,
        symbol="WIN",
        broker_id="inter",
        window_bars=300,
        step_bars=150,
        max_windows=2,
        use_ai_audit=False,
    )
    assert report["costs_validated"] is True
    assert report["overlapping_windows"] is True
    assert report["decision"] == "AGUARDAR"
    assert report["orders_enabled"] is False

    with pytest.raises(ValueError, match="não suportado"):
        batch_research.run_research_cycle(bars=bars, symbol="PETR4")


def test_full_validation_suite_matrix_orientation_and_short_matrix_guard() -> None:
    rng = random.Random(42)
    rets = [rng.gauss(0.002, 0.01) for _ in range(40)]
    # Matriz T x M com 40 observações e 3 modelos
    mat_txm = [[rets[t] * (0.9 + 0.1 * m) + rng.gauss(0.0, 0.001) for m in range(3)] for t in range(40)]
    suite = validation.full_validation_suite(rets, n_trials=3, returns_matrix=mat_txm)
    assert suite["pbo"]["n_models"] == 3
    assert suite["orders_enabled"] is False

    # Matriz com apenas 2 linhas deve falhar no PBO (n_subperiods), não em return_moments
    with pytest.raises(ValueError, match="n_subperiods"):
        validation.full_validation_suite(rets, n_trials=3, returns_matrix=[[0.01, 0.02], [0.02, 0.01]])


def test_http_missing_routes_fixed_and_404_413_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = "audit-evolution-token-42"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PRUMO_LOCAL_TOKEN", token)
    monkeypatch.setattr(server, "TOKEN", token)
    monkeypatch.setattr(server, "refresh_in_background", lambda config_dir=None, force=True: True)

    replay = feed_adapter.DeterministicReplayAdapter()
    replay.connect()
    feed_adapter.set_active_feed_adapter(replay)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    try:
        # 1. GET /api/v1/telemetry/latency (usado por ProductionOpsPanel)
        st, body = _req(f"{base}/api/v1/telemetry/latency", token)
        assert st == 200 and body["unit"] == "microseconds" and body["orders_enabled"] is False

        # 2. POST + GET /api/v1/journal/decisions (usado por index.tsx e ProductionOpsPanel)
        st_post, created = _req(
            f"{base}/api/v1/journal/decisions",
            token,
            method="POST",
            payload={
                "symbol": "WIN",
                "side": "aguardar",
                "strategy_id": "audit_test_strat",
                "decision": "AGUARDAR",
            },
        )
        assert st_post == 201 and created["orders_enabled"] is False

        st_get, listed = _req(f"{base}/api/v1/journal/decisions?symbol=WIN&limit=10", token)
        assert st_get == 200 and listed["count"] == 1 and listed["orders_enabled"] is False
        assert listed["items"][0]["decision_id"] == created["decision_id"]

        st_bad_limit, _ = _req(f"{base}/api/v1/journal/decisions?limit=abc", token)
        assert st_bad_limit == 400

        # 3. POST /api/v1/intelligence/news/refresh retorna 202 e NÃO grava decisão espúria
        st_news, news_res = _req(f"{base}/api/v1/intelligence/news/refresh", token, method="POST", payload={})
        assert st_news == 202 and news_res["started"] is True and news_res["orders_enabled"] is False

        # 4. Rotas desconhecidas GET e POST retornam 404 limpo (não caem no gate nem derrubam conexão)
        st_404_get, err_get = _req(f"{base}/api/v1/rota-inexistente", token, method="GET")
        assert st_404_get == 404 and err_get["error"] == "not_found"

        st_404_post, err_post = _req(f"{base}/api/v1/rota-inexistente", token, method="POST", payload={"x": 1})
        assert st_404_post == 404 and err_post["error"] == "not_found"

        # Verifica que decisões continuam em 0 (news/refresh e rota inexistente não dispararam evaluate_gate)
        st_sys, sys_body = _req(f"{base}/api/v1/system/status", token)
        assert st_sys == 200
        assert sys_body["storage"]["decisions"] == 0
        assert sys_body["market_feed"] == "deterministic_replay"
        assert sys_body["order_execution"] == "disabled"

        # 5. Limite de corpo HTTP (413) em rota padrão
        oversized = b'{"pad":"' + (b"a" * (server.MAX_BODY + 1024)) + b'"}'
        st_413, err_413 = _req(f"{base}/api/v1/decision/evaluate", token, method="POST", payload=oversized)
        assert st_413 == 413 and err_413["error"] == "payload_too_large"

        # 6. /api/v1/validation/evaluate aceita trial_sr_std explícito
        rng = random.Random(42)
        rets = [rng.gauss(0.0015, 0.015) for _ in range(120)]
        st_v1, v1 = _req(
            f"{base}/api/v1/validation/evaluate",
            token,
            method="POST",
            payload={"returns": rets, "n_trials": 4, "trial_sr_std": 0.01},
        )
        st_v2, v2 = _req(
            f"{base}/api/v1/validation/evaluate",
            token,
            method="POST",
            payload={"returns": rets, "n_trials": 4, "trial_sr_std": 0.5},
        )
        assert st_v1 == 200 and st_v2 == 200
        assert v1["dsr"]["expected_max_sr"] < v2["dsr"]["expected_max_sr"]
        assert v1["orders_enabled"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()
        feed_adapter.set_active_feed_adapter(None)


def test_cycle33_sqlite_foreign_keys_https_downgrade_and_sentiment_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from prumo_engine import research_ledger, sentiment, storage

    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    research_ledger.initialize_research_ledger_storage()

    # 1. PRAGMA foreign_keys=ON ativo: impede inserir trial órfão direto no SQLite sem hipótese pré-registrada
    with storage.connect() as db:
        fk_on = db.execute("PRAGMA foreign_keys").fetchone()[0]
        assert fk_on == 1
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """
                INSERT INTO research_trial_ledger(
                  trial_id, hypothesis_id, hypothesis_hash, created_at, symbol, broker,
                  dataset_sha256, seed, cumulative_n_trials, costs_validated,
                  gross_pnl_brl, total_fees_brl, net_pnl_brl, trades_count, oos_sample_n,
                  min_trl_sufficient, edge_decay_detected, verdict, orders_enabled,
                  params_json, regime_breakdown_json, blockers_json
                ) VALUES ('trl-orphan','hyp-missing','hash','2026-12-11T10:00:00Z','WIN','inter',
                          '0123456789abcdef',42,1,1,0,0,0,0,0,0,0,'AGUARDAR',0,'{}','{}','[]')
                """
            )

    # 2. news._host_allowed e intelligence_calendar._host_allowed bloqueiam downgrade HTTPS -> HTTP e credenciais
    assert news._host_allowed("https://feeds.reuters.com/r", "https://reuters.com/rss") is True
    assert news._host_allowed("http://feeds.reuters.com/r", "https://reuters.com/rss") is False
    assert news._host_allowed("https://user:pass@reuters.com/r", "https://reuters.com/rss") is False
    assert intelligence_calendar._host_allowed("https://www.bcb.gov.br/ics", intelligence_calendar.BCB_ICS_URL) is True
    assert intelligence_calendar._host_allowed("https://dados.bcb.gov.br/ics", intelligence_calendar.BCB_ICS_URL) is False
    assert intelligence_calendar._host_allowed("http://www.bcb.gov.br/ics", intelligence_calendar.BCB_ICS_URL) is False
    assert intelligence_calendar._host_allowed("https://u:p@www.bcb.gov.br/ics", intelligence_calendar.BCB_ICS_URL) is False

    # 3. sentiment.classify_sentiment faz fallback seguro para léxico se FinBERT falhar (OOM/runtime)
    monkeypatch.setenv("PRUMO_FINBERT_ENABLED", "true")
    monkeypatch.setattr(sentiment, "_load_finbert", lambda: (lambda _txt: (_ for _ in ()).throw(MemoryError("OOM"))))
    res = sentiment.classify_sentiment("Ibovespa sobe forte com otimismo")
    assert res["engine"] == "lexicon_fallback"
    assert res["context_only"] is True
    assert res["orders_enabled"] is False
    assert sentiment.sentiment_status()["orders_enabled"] is False
