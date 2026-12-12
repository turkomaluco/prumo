"""Testes de fechamento 100% da auditoria Manifesto Prumo Quant v3.1 (Ciclo 52).

Cobre todos os 6 pontos anteriormente marcados como PARCIAL:
1. Carregamento em runtime de `governance/policies/validation_thresholds.yaml` (fail-closed se ausente/afrouxado).
2. Revalidação contínua de travas em `evaluate_gate` e `server.Handler._guard` após o boot.
3. Triggers SQLite imutáveis em `strategy_lifecycle_transitions`, integração HTTP de lifecycle e IDs canônicos `HYP-...` em `register_hypothesis`.
4. Estatística v3.1 fail-closed: top-5 trades <= 50%, reprovação automática se `returns_matrix`, `neighbor_net_pnls` ou `cost_stress_25pct_profitable` forem omitidos (`None`).
5. Acoplamento Drift `SUSPENSO -> SUSPENDED`, `stability_state` em `INSUFFICIENT_SAMPLE`, e limites de correlação/estratégias simultâneas em `risk_controls.py`.
6. Guarda de RAM e `WorkloadIsolationGuard` nas rotas pesadas do `server.py`.
"""
from __future__ import annotations

import json
import random
import sqlite3
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from prumo_engine import (
    drift_monitor,
    hardware_budget,
    policy_loader,
    research_ledger,
    risk_controls,
    safety,
    server,
    storage,
    strategy_lifecycle,
    validation,
)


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


def test_runtime_policy_loader_reads_yaml_and_fails_closed_on_missing_or_loosened(tmp_path: Path) -> None:
    pol = policy_loader.load_validation_thresholds()
    assert pol["meta"]["manifesto_version"] == "v3.1"
    assert pol["statistical_validation"]["pbo_max"] == 0.10
    assert pol["hardware_budget"]["max_ram_gb_per_process"] == 2.5
    assert len(pol["_sha256"]) == 64

    # Arquivo ausente -> fail-closed
    with pytest.raises(RuntimeError, match="ausente"):
        policy_loader.load_validation_thresholds(tmp_path / "missing.yaml")

    # Tentativa de afrouxar PBO > 0.10 no YAML -> fail-closed
    orig = policy_loader.default_thresholds_path().read_text(encoding="utf-8")
    tampered_pbo = tmp_path / "tampered_pbo.yaml"
    tampered_pbo.write_text(orig.replace("pbo_max: 0.10", "pbo_max: 0.35"), encoding="utf-8")
    with pytest.raises(RuntimeError, match="pbo_max"):
        policy_loader.load_validation_thresholds(tampered_pbo)

    # Tentativa de afrouxar RAM > 2.5 GB -> fail-closed
    tampered_ram = tmp_path / "tampered_ram.yaml"
    tampered_ram.write_text(orig.replace("max_ram_gb_per_process: 2.5", "max_ram_gb_per_process: 6.0"), encoding="utf-8")
    with pytest.raises(RuntimeError, match="max_ram_gb_per_process"):
        policy_loader.load_validation_thresholds(tampered_ram)


def test_continuous_safety_locks_in_evaluate_gate_and_http_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. evaluate_gate revalida travas a cada chamada
    monkeypatch.setenv("ORDERS_ENABLED", "true")
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        safety.evaluate_gate({})
    monkeypatch.delenv("ORDERS_ENABLED", raising=False)

    # 2. HTTP Handler._guard bloqueia imediatamente se trava for violada após o boot
    token = "lock-test-token-42"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(server, "TOKEN", token)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        st_ok, _ = _req(f"{base}/health", token)
        assert st_ok == 200
        monkeypatch.setenv("FAIL_CLOSED", "false")
        st_blk, body = _req(f"{base}/api/v1/system/status", token)
        assert st_blk == 409
        assert body["error"] == "safety_lock_violation"
        assert body["decision"] == "BLOQUEADO"
        assert body["orders_enabled"] is False
    finally:
        monkeypatch.delenv("FAIL_CLOSED", raising=False)
        httpd.shutdown()
        httpd.server_close()


def test_lifecycle_sqlite_immutability_triggers_and_canonical_hyp_id_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    sid = "HYP-WIN-MICRO-001-v1"
    tr = strategy_lifecycle.transition_strategy_state(sid, "IDEA", reason="Registro inicial de hipótese")
    assert tr["to_state"] == "IDEA"

    # Triggers SQLite bloqueiam fisicamente UPDATE e DELETE na tabela de transições
    with storage.connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="imutável"):
            db.execute("UPDATE strategy_lifecycle_transitions SET to_state='MONITORING' WHERE transition_id=?", (tr["transition_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM strategy_lifecycle_transitions WHERE transition_id=?", (tr["transition_id"],))

    # register_hypothesis exige ID canônico v3.1 e coerência de mercado
    base_hyp = {
        "symbol": "WIN",
        "signal_family": "MICRO",
        "timeframe": "5m",
        "economic_rationale": "Fluxo institucional de abertura com absorção passiva verificável no livro de ofertas B3.",
        "expected_horizon_bars": 12,
        "pre_cost_edge_claim": "Assimetria positiva após custos e slippage de 1 tick.",
        "cost_profile_broker": "inter",
        "dataset_sha256": "a" * 64,
        "seed": 42,
        "parameter_bounds": {"obi": [0.4, 0.7]},
    }
    with pytest.raises(ValueError, match="padrão v3.1"):
        research_ledger.register_hypothesis({**base_hyp, "hypothesis_id": "hyp-win-legacy-1"})
    with pytest.raises(ValueError, match="diverge do symbol"):
        research_ledger.register_hypothesis({**base_hyp, "hypothesis_id": "HYP-WDO-MICRO-001-v1"})

    ok = research_ledger.register_hypothesis({**base_hyp, "hypothesis_id": sid})
    assert ok["hypothesis_id"] == sid


def test_full_validation_suite_fail_closed_when_pbo_stability_or_cost_stress_omitted() -> None:
    rng = random.Random(42)
    strong = [0.004 + rng.gauss(0.0, 0.0015) for _ in range(60)]
    matrix = [[strong[t]] + [rng.gauss(0.0, 0.005) for _ in range(5)] for t in range(len(strong))]
    neighbors = [420.0, 410.0, 430.0, 405.0, 415.0]

    # 1. Omitindo returns_matrix, neighbor_net_pnls e cost_stress_25pct_profitable -> REPROVADO fail-closed!
    omitted = validation.full_validation_suite(strong, n_trials=4, seed=42)
    assert omitted["approved"] is False
    assert any("PBO" in b for b in omitted["blockers"])
    assert any("Perturbação paramétrica" in b for b in omitted["blockers"])
    assert any("+25%" in b for b in omitted["blockers"])
    assert omitted["profit_concentration"]["k_removed"] == 5

    # 2. Fornecendo TODOS os insumos v3.1 válidos -> APROVADO (ainda com orders_enabled=False)
    complete = validation.full_validation_suite(
        strong,
        n_trials=4,
        returns_matrix=matrix,
        neighbor_net_pnls=neighbors,
        cost_stress_25pct_profitable=True,
        seed=42,
    )
    assert complete["approved"] is True
    assert complete["orders_enabled"] is False
    assert len(complete["policy_sha256"]) == 64

    # 3. Concentração top-5 > 50% bloqueada explicitamente
    top5_heavy = [100.0] * 5 + [1.0] * 55  # top-5 = 500 / 555 = 90% > 50%
    conc = validation.evaluate_profit_concentration(top5_heavy)
    assert conc["k_removed"] == 5
    assert conc["passed"] is False


def test_drift_suspenso_auto_transitions_lifecycle_and_risk_correlation_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))

    # 1. INSUFFICIENT_SAMPLE inclui stability_state; NaN dispara fail-closed SUSPENSO
    insuf = drift_monitor.evaluate_execution_drift(
        baseline={"expected_win_rate": 0.55, "expected_avg_pnl": 50.0, "expected_slippage_pts": 5.0},
        observed_trades=[{"net_pnl": 10.0}] * 5,
        min_sample=15,
    )
    assert insuf["status"] == "INSUFFICIENT_SAMPLE"
    assert insuf["stability_state"] == "ALERTA"
    assert insuf["auto_suspend"] is False

    nan_fail = drift_monitor.evaluate_execution_drift(
        baseline={"expected_win_rate": 0.55, "expected_avg_pnl": 50.0, "expected_slippage_pts": 5.0},
        observed_trades=[{"net_pnl": float("nan")}] * 20,
        min_sample=15,
    )
    assert nan_fail["status"] == "DRIFT_ALERT"
    assert nan_fail["stability_state"] == "SUSPENSO"
    assert nan_fail["invalid_data_detected"] is True
    assert nan_fail["auto_suspend"] is True

    # 2. Drift SUSPENSO transiciona automaticamente estratégia em MONITORING -> SUSPENDED
    sid = "HYP-WIN-DRIFT-001-v1"
    for st in ("IDEA", "RESEARCH", "VALIDATING", "APPROVED_RESEARCH", "PAPER_TRADING", "MONITORING"):
        strategy_lifecycle.transition_strategy_state(sid, st, reason=f"Avanço para {st}")
    assert strategy_lifecycle.get_current_strategy_state(sid) == "MONITORING"

    trades = [{"net_pnl": 90.0, "slippage_pts": 5.0}] * 10 + [{"net_pnl": -110.0, "slippage_pts": 15.0}] * 10
    drift = drift_monitor.evaluate_execution_drift(
        baseline={"expected_win_rate": 0.55, "expected_avg_pnl": 80.0, "expected_slippage_pts": 5.0},
        observed_trades=trades,
        min_sample=15,
        strategy_id=sid,
    )
    assert drift["stability_state"] == "SUSPENSO"
    assert drift["auto_suspend"] is True
    assert drift["lifecycle_transition"] is not None
    assert drift["lifecycle_transition"]["to_state"] == "SUSPENDED"
    assert strategy_lifecycle.get_current_strategy_state(sid) == "SUSPENDED"

    # 3. Risk Engine bloqueia excesso de correlação e excesso de estratégias simultâneas
    limits = {
        "max_daily_loss_pct": 2.0,
        "max_open_risk_pct": 1.0,
        "max_trades_per_day": 5,
        "max_consecutive_losses": 2,
        "max_spread_ticks": 1.5,
        "max_quote_age_ms": 1000,
        "max_volatility_pct": 1.2,
        "max_position_units": 1,
        "max_strategy_correlation": 0.65,
        "max_concurrent_strategies": 2,
    }
    base_ctx = {
        "daily_pnl_pct": 0.0,
        "open_risk_pct": 0.0,
        "proposed_risk_pct": 0.5,
        "trades_today": 0,
        "consecutive_losses": 0,
        "spread_ticks": 1.0,
        "quote_age_ms": 50,
        "volatility_pct": 0.3,
        "proposed_units": 1,
        "kill_switch_active": False,
    }
    r_corr = risk_controls.evaluate_operational_risk(limits, {**base_ctx, "active_strategy_correlation": 0.85})
    assert r_corr["approved"] is False
    assert r_corr["decision"] == "BLOQUEADO"
    assert any("Correlação" in b for b in r_corr["blockers"])

    r_conc = risk_controls.evaluate_operational_risk(limits, {**base_ctx, "active_concurrent_strategies": 2})
    assert r_conc["approved"] is False
    assert any("simultâneas" in b for b in r_conc["blockers"])


def test_http_heavy_routes_enforce_workload_guard_and_lifecycle_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "v31-http-audit-42"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(server, "TOKEN", token)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        # 1. WorkloadIsolationGuard bloqueia /api/v1/validation/evaluate quando live_monitoring está ativo
        with hardware_budget.WORKLOAD_GUARD.acquire("live_monitoring"):
            st_c, body_c = _req(
                f"{base}/api/v1/validation/evaluate",
                token,
                method="POST",
                payload={"returns": [0.01, -0.005] * 20},
            )
            assert st_c == 409
            assert "Isolamento de carga v3.1" in body_c["message"]

        # 2. Lifecycle via HTTP + veto automático de estratégia SUSPENDED no evaluate_gate sem precisar enviar strategy_state
        sid = "HYP-WIN-HTTP-001-v1"
        for target_st in ("IDEA", "RESEARCH", "VALIDATING", "APPROVED_RESEARCH", "SUSPENDED"):
            st_t, _ = _req(
                f"{base}/api/v1/strategies/lifecycle/transition",
                token,
                method="POST",
                payload={"strategy_id": sid, "to_state": target_st, "reason": f"Transição {target_st}"},
            )
            assert st_t == 201

        st_get, lc = _req(f"{base}/api/v1/strategies/lifecycle?strategy_id={sid}", token)
        assert st_get == 200
        assert lc["current_state"] == "SUSPENDED"
        assert lc["chain"]["valid"] is True

        st_gate, gate = _req(
            f"{base}/api/v1/decision/evaluate",
            token,
            method="POST",
            payload={
                "strategy_id": sid,
                "real_market_data": True,
                "feed_healthy": True,
                "feed_age_ms": 50,
                "out_of_sample_validated": True,
                "calibrated_probability": True,
                "positive_net_edge": True,
                "costs_validated_for_contract": True,
                "risk_limits_ok": True,
                "kill_switch_active": False,
                "manual_arming_active": True,
            },
        )
        assert st_gate == 200
        assert gate["decision"] == "BLOQUEADO"
        assert gate["entry_permitted"] is False
        assert any("SUSPENDED" in b for b in gate["blockers"])
    finally:
        httpd.shutdown()
        httpd.server_close()
