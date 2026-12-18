"""Testes de auditoria de custos/estresse 2x/3x do WIN e alinhamento de drift_monitor.py e feed_adapter.py.

Cobre sob seed=42, fail_closed=true e orders_enabled=false:
1. Custos round-turn, slippage adverso, penalidade de latência, stop com gap e estresse 1x/1.25x/2x/3x/+25%
   no WIN com require_validated_costs=True (perfil `inter` validado íntegro).
2. Preservação de `rico` com validated=false e `WDO` com validated=false / decision='BLOQUEADO'.
3. Leitura em runtime dos limiares de `governance/policies/validation_thresholds.yaml` no `drift_monitor.py`,
   fail-closed em NaN/None e persistência de `previous_alert_active` + estado canônico no latch HTTP.
4. Conexão dos 4 guardiões (`FeedWatchdog`, `StaleDataDetector`, `ReconnectManager`, `ClockSyncGuard`)
   em `feed_adapter.py` e `server.py`, zero roteamento de ordens (AST) e estado fail-closed/AGUARDAR.
"""
from __future__ import annotations

import ast
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from prumo_engine import (
    broker_costs,
    drift_monitor,
    execution_model,
    feed_adapter,
    hardware_budget,
    policy_loader,
    server,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"


def _http_req(url: str, token: str, method: str = "GET", payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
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


def test_win_real_costs_gap_stop_latency_and_1x_125x_2x_3x_stress_with_wdo_and_rico_blocked() -> None:
    """Valida custos reais WIN (inter), estresse 1x/1.25x/2x/3x/+25%, stop com gap e bloqueio de WDO e rico."""
    # 1. Matriz de auditoria de corretoras: inter WIN validado; rico WIN pendente (validated=false); WDO bloqueado
    win_audit = broker_costs.audit_win_broker_cost_matrix(CONFIG_DIR)
    assert win_audit["inter_validated"] is True
    assert win_audit["rico_validated"] is False
    assert win_audit["wdo_blocked"] is True
    assert win_audit["wdo_decision"] == "BLOQUEADO"
    assert win_audit["decision"] == "AGUARDAR"
    assert win_audit["orders_enabled"] is False
    assert win_audit["fail_closed"] is True
    assert win_audit["profiles"]["inter"]["round_turn_fee_brl"] == pytest.approx(0.60, abs=1e-6)
    assert win_audit["profiles"]["rico"]["validated"] is False
    assert win_audit["profiles"]["rico"]["decision"] == "BLOQUEADO"

    # 2. Série limpa com trade vencedor + penalidade de latência (250 ms) e escalonamento monotônico 1x/1.25x/2x/3x
    bars_win = [
        {"timestamp": "2026-10-15T10:00:00-03:00", "open": 130000.0, "high": 130040.0, "low": 129980.0, "close": 130010.0, "volatility_pct": 0.05},
        {"timestamp": "2026-10-15T10:05:00-03:00", "open": 130010.0, "high": 130550.0, "low": 129990.0, "close": 130500.0, "volatility_pct": 0.05},
        {"timestamp": "2026-10-15T10:10:00-03:00", "open": 130500.0, "high": 130560.0, "low": 130480.0, "close": 130520.0, "volatility_pct": 0.05},
        {"timestamp": "2026-10-15T10:15:00-03:00", "open": 130520.0, "high": 131100.0, "low": 130500.0, "close": 131050.0, "volatility_pct": 0.05},
    ]
    sigs_win = [
        {"bar_index": 0, "side": "compra", "stop_price": 129700.0, "target_price": 130500.0},
        {"bar_index": 2, "side": "compra", "stop_price": 130200.0, "target_price": 131050.0},
    ]

    st = execution_model.evaluate_slippage_stress_1x_2x_3x(
        bars_win,
        sigs_win,
        symbol="WIN",
        broker_id="inter",
        config_dir=CONFIG_DIR,
        require_validated_costs=True,
        latency_ms=250.0,
    )
    assert st["costs_validated"] is True
    assert st["decision"] == "AGUARDAR"
    assert st["entry_permitted"] is False
    assert st["orders_enabled"] is False
    s1 = st["scenarios"]["1x"]
    s125 = st["scenarios"]["1.25x_v31"]
    s2 = st["scenarios"]["2x"]
    s3 = st["scenarios"]["3x"]

    assert s1["trades_count"] == 2
    assert s1["total_fees_brl"] == pytest.approx(1.20, abs=1e-4)  # 2 trades * R$ 0.60 RT
    assert s1["total_latency_penalty_pts"] > 0.0
    # Monotonicidade estrita de atrito (taxas e slippage) e degradação de PnL líquido
    assert s1["total_fees_brl"] < s125["total_fees_brl"] < s2["total_fees_brl"] < s3["total_fees_brl"]
    assert s1["total_slippage_pts"] < s2["total_slippage_pts"] < s3["total_slippage_pts"]
    assert s1["net_pnl_brl"] > s125["net_pnl_brl"] >= s2["net_pnl_brl"] > s3["net_pnl_brl"]

    # Estresse +25% v3.1 com require_validated_costs=True
    s25 = execution_model.evaluate_cost_stress_25pct(
        bars_win,
        sigs_win,
        symbol="WIN",
        broker_id="inter",
        config_dir=CONFIG_DIR,
        require_validated_costs=True,
        latency_ms=250.0,
    )
    assert s25["costs_validated"] is True
    assert s25["stressed_net_pnl_brl"] < s25["base_net_pnl_brl"]
    assert s25["decision"] == "AGUARDAR"
    assert s25["orders_enabled"] is False

    # 3. Stop com gap: abertura da barra seguinte rompe abaixo do stop -> saída em stop_gap no open (não no stop!)
    bars_gap = [
        {"timestamp": "2026-10-16T10:00:00-03:00", "open": 130000.0, "high": 130020.0, "low": 129980.0, "close": 130000.0, "volatility_pct": 0.0},
        {"timestamp": "2026-10-16T10:05:00-03:00", "open": 130000.0, "high": 130050.0, "low": 129960.0, "close": 130010.0, "volatility_pct": 0.0},
        # Gap de abertura 300 pts abaixo do stop (129850 -> abre a 129550)
        {"timestamp": "2026-10-16T10:10:00-03:00", "open": 129550.0, "high": 129700.0, "low": 129500.0, "close": 129650.0, "volatility_pct": 0.0},
    ]
    sig_gap = [{"bar_index": 0, "side": "compra", "stop_price": 129850.0, "target_price": 130400.0}]
    bt_gap = execution_model.run_unified_backtest(
        bars_gap,
        sig_gap,
        symbol="WIN",
        broker_id="inter",
        config_dir=CONFIG_DIR,
        require_validated_costs=True,
        spread_ticks=1.0,
        latency_ms=0.0,
    )
    assert bt_gap["trades_count"] == 1
    tr_gap = bt_gap["trades"][0]
    assert tr_gap["exit_reason"] == "stop_gap"
    assert tr_gap["exit_price"] <= 129550.0  # executado na abertura do gap menos slippage adverso (jamais no stop 129850)
    assert tr_gap["net_pnl"] < 0.0

    # 4. Perfil `rico` (WIN) permanece validated=false -> bloqueado fail-closed sob require_validated_costs=True
    with pytest.raises(ValueError, match="nao validado"):
        execution_model.evaluate_slippage_stress_1x_2x_3x(
            bars_win,
            sigs_win,
            symbol="WIN",
            broker_id="rico",
            config_dir=CONFIG_DIR,
            require_validated_costs=True,
        )
    rico_diag = execution_model.evaluate_slippage_stress_1x_2x_3x(
        bars_win,
        sigs_win,
        symbol="WIN",
        broker_id="rico",
        config_dir=CONFIG_DIR,
        require_validated_costs=False,
    )
    assert rico_diag["costs_validated"] is False
    assert rico_diag["decision"] == "BLOQUEADO"
    assert rico_diag["orders_enabled"] is False

    # 5. WDO permanece validated=false e bloqueado (inter e rico)
    for brk in ("inter", "rico"):
        with pytest.raises(ValueError, match="nao validado"):
            execution_model.evaluate_slippage_stress_1x_2x_3x(
                bars_win,
                sigs_win,
                symbol="WDO",
                broker_id=brk,
                config_dir=CONFIG_DIR,
                require_validated_costs=True,
            )
    wdo_diag = execution_model.evaluate_slippage_stress_1x_2x_3x(
        bars_win,
        sigs_win,
        symbol="WDO",
        broker_id="inter",
        config_dir=CONFIG_DIR,
        require_validated_costs=False,
    )
    assert wdo_diag["costs_validated"] is False
    assert wdo_diag["decision"] == "BLOQUEADO"
    assert wdo_diag["entry_permitted"] is False
    assert wdo_diag["orders_enabled"] is False


def test_drift_monitor_loads_yaml_thresholds_fails_closed_on_nan_and_persists_latch_via_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Valida leitura em runtime de validation_thresholds.yaml no drift_monitor e persistência de estado/latch HTTP."""
    pol_raw = policy_loader.load_validation_thresholds()
    dm_pol = drift_monitor.load_drift_policy()
    assert dm_pol["page_hinkley_min_samples"] == int(pol_raw["drift_monitor"]["page_hinkley_min_samples"]) == 30
    assert dm_pol["page_hinkley_threshold_sigmas"] == float(pol_raw["drift_monitor"]["page_hinkley_threshold_sigmas"]) == 3.0
    assert dm_pol["states"] == ("NORMAL", "ALERTA", "DEGRADADO", "SUSPENSO")
    assert dm_pol["policy_sha256"] == pol_raw["_sha256"]

    # Sem passar min_observations/min_samples explicitamente, usa page_hinkley_min_samples=30 e 3.0 sigmas do YAML
    seq_25 = drift_monitor.detect_sequential_edge_decay([100.0] * 25, expected_avg_pnl=100.0)
    assert seq_25["min_samples"] == 30
    assert seq_25["decay_detected"] is False
    assert seq_25["policy_sha256"] == pol_raw["_sha256"]

    seq_35 = drift_monitor.detect_sequential_edge_decay(
        [100.0 + (i % 3) * 5.0 for i in range(35)],
        expected_avg_pnl=105.0,
    )
    assert seq_35["min_samples"] == 30
    assert seq_35["page_hinkley"]["threshold_sigmas"] == 3.0
    assert seq_35["cusum"]["threshold_sigmas"] == 3.0
    assert seq_35["stability_state"] == "NORMAL"
    assert seq_35["orders_enabled"] is False

    # Fail-closed em expected_avg_pnl NaN e em pnls com NaN/None
    nan_exp = drift_monitor.detect_sequential_edge_decay([10.0] * 35, expected_avg_pnl=float("nan"))
    assert nan_exp["decay_detected"] is True
    assert nan_exp["invalid_data_detected"] is True
    assert nan_exp["stability_state"] == "SUSPENSO"
    assert nan_exp["decision"] == "AGUARDAR"
    assert nan_exp["orders_enabled"] is False

    # Integração HTTP: persistência de previous_alert_active e stability_state no latch do servidor
    token = "drift-latch-align-token-42"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PRUMO_LOCAL_TOKEN", token)
    monkeypatch.setattr(server, "TOKEN", token)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    th.start()
    try:
        # 1. Estado inicial limpo: NORMAL, active=False
        st0, d0 = _http_req(f"{base}/api/v1/monitoring/drift/status", token)
        assert st0 == 200
        assert d0["active"] is False
        assert d0["stability_state"] == "NORMAL"
        assert d0["orders_enabled"] is False

        # 2. Dispara degradação severa -> SUSPENSO e latch ativado
        degraded = [{"net_pnl": 80.0, "slippage_pts": 5.0}] * 15 + [{"net_pnl": -110.0, "slippage_pts": 15.0}] * 20
        st1, r1 = _http_req(
            f"{base}/api/v1/monitoring/drift",
            token,
            method="POST",
            payload={
                "baseline": {"expected_win_rate": 0.55, "expected_avg_pnl": 70.0, "expected_slippage_pts": 5.0},
                "observed_trades": degraded,
            },
        )
        assert st1 == 200
        assert r1["min_samples"] == 30  # veio diretamente de validation_thresholds.yaml!
        assert r1["stability_state"] == "SUSPENSO"
        assert r1["drift_detected"] is True
        assert r1["auto_suspend"] is True

        # 3. Chamada subsequente com trades nominais DEVE receber previous_alert_active=True e manter SUSPENSO!
        nominal = [{"net_pnl": 75.0, "slippage_pts": 5.0}] * 35
        st2, r2 = _http_req(
            f"{base}/api/v1/monitoring/drift",
            token,
            method="POST",
            payload={
                "baseline": {"expected_win_rate": 0.55, "expected_avg_pnl": 70.0, "expected_slippage_pts": 5.0},
                "observed_trades": nominal,
            },
        )
        assert st2 == 200
        assert r2["alert_persisted"] is True
        assert r2["drift_detected"] is True
        assert r2["stability_state"] == "SUSPENSO"
        assert r2["decision"] == "AGUARDAR"
        assert r2["orders_enabled"] is False

        st_sys, sys_body = _http_req(f"{base}/api/v1/system/status", token)
        assert st_sys == 200
        assert sys_body["drift_alert_active"] is True
        assert sys_body["drift_stability_state"] == "SUSPENSO"
        assert sys_body["decision"] == "AGUARDAR"

        # 4. Reset explícito com confirm=true limpa o latch para NORMAL
        st_rst, rst = _http_req(f"{base}/api/v1/monitoring/drift/reset", token, method="POST", payload={"confirm": True})
        assert st_rst == 200
        assert rst["active"] is False
        assert rst["stability_state"] == "NORMAL"

        # 5. Entrada inválida (observed_trades=null) via HTTP falha fechado em SUSPENSO e ativa o latch!
        st_inv, r_inv = _http_req(
            f"{base}/api/v1/monitoring/drift",
            token,
            method="POST",
            payload={
                "baseline": {"expected_win_rate": 0.55, "expected_avg_pnl": 70.0, "expected_slippage_pts": 5.0},
                "observed_trades": None,
            },
        )
        assert st_inv == 200
        assert r_inv["invalid_data_detected"] is True
        assert r_inv["drift_detected"] is True
        assert r_inv["stability_state"] == "SUSPENSO"
        assert r_inv["decision"] == "AGUARDAR"
        assert r_inv["orders_enabled"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_feed_adapter_guardians_fail_closed_aguardar_and_zero_order_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Valida alinhamento dos 4 guardiões em feed_adapter.py e server.py, modo fail-closed/AGUARDAR e AST somente leitura."""
    # 1. Guarda AST: zero símbolos de envio/roteamento real de ordens em feed_adapter.py e drift_monitor.py
    forbidden = {"order_send", "order_check", "SendBuyOrder", "SendSellOrder", "SendOrder", "SendZeroPosition"}
    for mod_path in (
        REPO_ROOT / "engine" / "prumo_engine" / "feed_adapter.py",
        REPO_ROOT / "engine" / "prumo_engine" / "drift_monitor.py",
    ):
        tree = ast.parse(mod_path.read_text(encoding="utf-8"), filename=str(mod_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in forbidden, f"Símbolo proibido em {mod_path.name}: {node.attr}"
            elif isinstance(node, ast.Name):
                assert node.id not in forbidden, f"Símbolo proibido em {mod_path.name}: {node.id}"

    # 2. Sem adaptador ao vivo -> fail-closed, live_feed_healthy=False, decision=AGUARDAR
    prev_adapter = feed_adapter.get_active_feed_adapter()
    prev_guardians = feed_adapter.get_feed_guardians()
    fresh_suite = feed_adapter.FeedGuardianSuite(max_silence_ms=5_000, max_quote_age_ms=2_000, max_clock_skew_ms=1_000)
    feed_adapter.set_active_feed_adapter(None)
    feed_adapter.set_feed_guardians(fresh_suite)
    monkeypatch.setattr(server, "FEED_GUARDIANS", fresh_suite)
    monkeypatch.setattr(server, "FEED_WATCHDOG", fresh_suite.watchdog)
    monkeypatch.setattr(server, "STALE_DETECTOR", fresh_suite.stale_detector)
    monkeypatch.setattr(server, "RECONNECT_GUARD", fresh_suite.reconnect_guard)
    monkeypatch.setattr(server, "CLOCK_SYNC_GUARD", fresh_suite.clock_sync_guard)

    try:
        st_none = feed_adapter.feed_status(now_ms=1_000)
        assert st_none["active_adapter"] == "none"
        assert st_none["live_feed_healthy"] is False
        assert st_none["watchdog"]["healthy"] is False
        assert st_none["stale_detector"]["fresh"] is False
        assert st_none["clock_sync_guard"]["synced"] is False
        assert st_none["decision"] == "AGUARDAR"
        assert st_none["entry_permitted"] is False
        assert st_none["fail_closed"] is True
        assert st_none["orders_enabled"] is False

        # 3. Replay adapter conectado + tick fresco: guardiões saudáveis, mas real_market_data=False => live_feed_healthy=False!
        replay = feed_adapter.DeterministicReplayAdapter()
        replay.connect()
        replay.subscribe("WIN")
        feed_adapter.set_active_feed_adapter(replay)
        now_utc = datetime.now(timezone.utc)
        obs_ok = fresh_suite.record_tick_observation(
            symbol="WIN",
            quote_timestamp=now_utc.isoformat(),
            now_ms=2_000,
            reference_now=now_utc,
            event_key="WIN|seq-1",
        )
        assert obs_ok["healthy"] is True
        assert obs_ok["duplicate_event"] is False
        assert obs_ok["decision"] == "AGUARDAR"
        assert obs_ok["orders_enabled"] is False

        st_replay = feed_adapter.feed_status(now_ms=2_500)
        assert st_replay["active_adapter"] == "deterministic_replay"
        assert st_replay["guardians"]["all_guardians_healthy"] is True
        assert st_replay["live_feed_healthy"] is False  # replay não é feed ao vivo real
        assert st_replay["decision"] == "AGUARDAR"
        assert st_replay["orders_enabled"] is False

        # 4. Watchdog timeout (> 5000 ms de silêncio) -> unhealthy
        st_timeout = feed_adapter.feed_status(now_ms=9_000)
        assert st_timeout["watchdog"]["healthy"] is False
        assert st_timeout["watchdog"]["reason"] == "feed_timeout_exceeded"
        assert st_timeout["guardians"]["all_guardians_healthy"] is False
        assert st_timeout["decision"] == "AGUARDAR"

        # 5. Evento duplicado após reconexão -> rejeitado pelo ReconnectManager
        obs_dup = fresh_suite.record_tick_observation(
            symbol="WIN",
            quote_timestamp=now_utc.isoformat(),
            now_ms=9_100,
            reference_now=now_utc,
            event_key="WIN|seq-1",
        )
        assert obs_dup["duplicate_event"] is True
        assert obs_dup["healthy"] is False

        # 6. Integração HTTP em /api/v1/simulation/tick, /api/v1/feed/status e /api/v1/governance/summary
        token = "feed-guardian-align-42"
        monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data_feed"))
        monkeypatch.setenv("PRUMO_LOCAL_TOKEN", token)
        monkeypatch.setattr(server, "TOKEN", token)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        th.start()
        try:
            stale_ts = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
            st_tk, tk_res = _http_req(
                f"{base}/api/v1/simulation/tick",
                token,
                method="POST",
                payload={"symbol": "WIN", "price": 135000.0, "timestamp": stale_ts, "event_key": "WIN|stale-1"},
            )
            assert st_tk == 200
            assert tk_res["feed_guardian"]["stale_detector"]["fresh"] is False
            assert tk_res["feed_guardian"]["stale_detector"]["reason"] == "stale_quote"
            assert tk_res["orders_enabled"] is False

            st_fs, fs = _http_req(f"{base}/api/v1/feed/status", token)
            assert st_fs == 200
            assert fs["live_feed_healthy"] is False
            assert fs["decision"] == "AGUARDAR"
            assert fs["entry_permitted"] is False
            assert fs["orders_enabled"] is False
            assert fs["stale_detector"]["fresh"] is False
            assert fs["clock_sync_guard"]["synced"] is False
            assert fs["watchdog"]["healthy"] is True

            st_gov, gov = _http_req(f"{base}/api/v1/governance/summary", token)
            assert st_gov == 200
            fg = gov["feed_guardians"]
            assert fg["live_feed_healthy"] is False
            assert fg["decision"] == "AGUARDAR"
            assert fg["orders_enabled"] is False
            assert "stale_detector" in fg and "clock_sync_guard" in fg
        finally:
            httpd.shutdown()
            httpd.server_close()

        # Orçamento de hardware (<= 2.5 GB RAM)
        mem = hardware_budget.enforce_memory_budget(context="test_win_costs_drift_feed_alignment")
        assert mem["within_budget"] is True
    finally:
        feed_adapter.set_active_feed_adapter(prev_adapter)
        feed_adapter.set_feed_guardians(prev_guardians)
