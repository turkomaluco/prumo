"""Testes unitários, negativos, de imutabilidade e integração HTTP para Research Ledger, Regimes e Breakeven Causal."""
from __future__ import annotations

import json
import sqlite3
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from prumo_engine import batch_research, execution_model, research_ledger, server, storage


def _sample_hypothesis(**overrides):
    base = {
        "hypothesis_id": "HYP-WIN-ORB15-001-v1",
        "symbol": "WIN",
        "signal_family": "ORB15_VWAP_VOL_BE1R",
        "timeframe": "5m",
        "economic_rationale": "Fluxo direcional de abertura B3 com confirmação de VWAP e volume acima da média recente.",
        "expected_horizon_bars": 24,
        "pre_cost_edge_claim": "Rompimento direcional matinal gera assimetria positiva > 1.5R antes de custos.",
        "cost_profile_broker": "inter",
        "dataset_sha256": "a" * 64,
        "seed": 42,
        "parameter_bounds": {"payoff_r": [2.0, 3.0], "vol_mult": [1.1, 1.4]},
    }
    return {**base, **overrides}


def _good_regime_breakdown():
    return {
        "by_volatility": {
            "LOW_VOL": {"trades": 12, "win_rate": 0.50, "gross_pnl_brl": 400.0, "fees_brl": 7.2, "net_pnl_brl": 392.8},
            "NORMAL_VOL": {"trades": 15, "win_rate": 0.53, "gross_pnl_brl": 450.0, "fees_brl": 9.0, "net_pnl_brl": 441.0},
            "HIGH_VOL": {"trades": 10, "win_rate": 0.50, "gross_pnl_brl": 300.0, "fees_brl": 6.0, "net_pnl_brl": 294.0},
        }
    }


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


def test_preregistration_validation_and_append_only_immutability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))

    # Testes negativos: seed != 42, racional curto, ativo inválido
    with pytest.raises(ValueError, match="seed obrigatória = 42"):
        research_ledger.register_hypothesis(_sample_hypothesis(seed=99))
    with pytest.raises(ValueError, match="racional econômico"):
        research_ledger.register_hypothesis(_sample_hypothesis(economic_rationale="curto"))
    with pytest.raises(ValueError, match="WIN ou WDO"):
        research_ledger.register_hypothesis(_sample_hypothesis(symbol="PETR4"))

    created = research_ledger.register_hypothesis(_sample_hypothesis())
    assert len(created["hypothesis_hash"]) == 64
    assert created["orders_enabled"] is False

    # Não permite re-registrar mesma hipótese
    with pytest.raises(ValueError, match="já registrada"):
        research_ledger.register_hypothesis(_sample_hypothesis())

    # Triggers SQLite bloqueiam UPDATE e DELETE
    with storage.connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="imutável"):
            db.execute("UPDATE research_hypotheses SET timeframe='15m' WHERE hypothesis_id=?", (created["hypothesis_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM research_hypotheses WHERE hypothesis_id=?", (created["hypothesis_id"],))


def test_trial_ledger_enforces_preregistration_cumulative_trials_and_fail_closed_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))

    # Recusa trial sem hipótese pré-registrada
    with pytest.raises(KeyError, match="não pré-registrada"):
        research_ledger.record_trial({
            "hypothesis_id": "hyp-inexistente",
            "costs_validated": True,
            "gross_pnl_brl": 100.0,
            "total_fees_brl": 10.0,
            "net_pnl_brl": 90.0,
        })

    hyp = research_ledger.register_hypothesis(_sample_hypothesis())

    # Trial 1: falha em DSR e estresse 2x -> AGUARDAR
    t1 = research_ledger.record_trial({
        "hypothesis_id": hyp["hypothesis_id"],
        "costs_validated": True,
        "gross_pnl_brl": 200.0,
        "total_fees_brl": 20.0,
        "net_pnl_brl": 180.0,
        "stress_2x_net_pnl_brl": -15.0,
        "trades_count": 40,
        "oos_sample_n": 40,
        "sharpe": 0.08,
        "psr": 0.85,
        "dsr": 0.40,
        "min_trl": 200,
        "min_trl_sufficient": False,
        "cpcv_positive_rate": 0.53,
        "pbo": 0.55,
        "edge_decay_detected": False,
        "regime_breakdown": _good_regime_breakdown(),
        "params": {"payoff_r": 2.0},
    })
    assert t1["verdict"] == "AGUARDAR"
    assert t1["cumulative_n_trials"] == 1
    assert t1["approved_for_paper"] is False
    assert t1["approved_for_live"] is False
    assert t1["orders_enabled"] is False
    assert len(t1["blockers"]) >= 4

    # Trial 2: custos não validados bloqueiam mesmo com métricas fortes
    t2 = research_ledger.record_trial({
        "hypothesis_id": hyp["hypothesis_id"],
        "costs_validated": False,
        "gross_pnl_brl": 1200.0,
        "total_fees_brl": 22.2,
        "net_pnl_brl": 1127.8,
        "stress_2x_net_pnl_brl": 800.0,
        "trades_count": 37,
        "oos_sample_n": 60,
        "sharpe": 0.35,
        "psr": 0.99,
        "dsr": 0.97,
        "min_trl": 40,
        "min_trl_sufficient": True,
        "cpcv_positive_rate": 0.85,
        "pbo": 0.15,
        "edge_decay_detected": False,
        "regime_breakdown": _good_regime_breakdown(),
        "params": {"payoff_r": 3.0},
    })
    assert t2["cumulative_n_trials"] == 2
    assert t2["verdict"] == "AGUARDAR"
    assert any("não validados" in b for b in t2["blockers"])

    # Trial 3: todos os critérios científicos atendidos (incluindo PBO <= 0.10 v3.1) -> CANDIDATO_PAPER (mas NUNCA live!)
    t3 = research_ledger.record_trial({
        "hypothesis_id": hyp["hypothesis_id"],
        "costs_validated": True,
        "gross_pnl_brl": 1150.0,
        "total_fees_brl": 22.2,
        "net_pnl_brl": 1127.8,
        "stress_2x_net_pnl_brl": 750.0,
        "trades_count": 37,
        "oos_sample_n": 60,
        "sharpe": 0.35,
        "psr": 0.99,
        "dsr": 0.97,
        "min_trl": 40,
        "min_trl_sufficient": True,
        "cpcv_positive_rate": 0.85,
        "pbo": 0.05,
        "edge_decay_detected": False,
        "regime_breakdown": _good_regime_breakdown(),
        "params": {"payoff_r": 3.0},
    })
    assert t3["cumulative_n_trials"] == 3
    assert t3["verdict"] == "CANDIDATO_PAPER"
    assert t3["approved_for_paper"] is True
    assert t3["approved_for_live"] is False
    assert t3["orders_enabled"] is False

    # Regra v3.1: PBO = 0.15 (> 0.10) deve ser bloqueado
    v_high_pbo = research_ledger.evaluate_trial_verdict(
        symbol="WIN",
        costs_validated=True,
        net_pnl_brl=1127.8,
        stress_2x_net_pnl_brl=750.0,
        oos_sample_n=60,
        dsr=0.97,
        min_trl_sufficient=True,
        cpcv_positive_rate=0.85,
        pbo=0.15,
        edge_decay_detected=False,
        regime_breakdown=_good_regime_breakdown(),
    )
    assert v_high_pbo["verdict"] == "AGUARDAR"
    assert v_high_pbo["approved_for_paper"] is False
    assert any("PBO" in b for b in v_high_pbo["blockers"])

    # Triggers SQLite impedem alterar/apagar o Trial Ledger
    with storage.connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="imutável"):
            db.execute("UPDATE research_trial_ledger SET verdict='CANDIDATO_PAPER' WHERE trial_id=?", (t1["trial_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM research_trial_ledger WHERE trial_id=?", (t1["trial_id"],))

    # Hash encadeado SHA-256 (Seção 3) e Manifesto de Reprodutibilidade (Seção 1)
    hyp2 = research_ledger.register_hypothesis({**_sample_hypothesis(), "hypothesis_id": "HYP-WIN-ORB15-002-v1", "timeframe": "15m"})
    assert hyp["prev_chain_hash"] == research_ledger.CHAIN_GENESIS
    assert hyp2["prev_chain_hash"] == hyp["chain_hash"]
    assert t1["prev_chain_hash"] == research_ledger.CHAIN_GENESIS
    assert t2["prev_chain_hash"] == t1["chain_hash"]
    assert t3["prev_chain_hash"] == t2["chain_hash"]
    chain_ok = research_ledger.verify_ledger_chain()
    assert chain_ok["valid"] is True
    assert chain_ok["hypotheses_checked"] == 2
    assert chain_ok["trials_checked"] == 3
    assert chain_ok["orders_enabled"] is False

    # Se um agente externo derrubar o trigger e adulterar um registro diretamente no SQLite,
    # verify_ledger_chain detecta a quebra criptográfica imediatamente (fail-closed)
    with storage.connect() as db:
        db.execute("DROP TRIGGER trg_trial_ledger_no_update")
        db.execute("UPDATE research_trial_ledger SET net_pnl_brl = 999999.0 WHERE trial_id = ?", (t1["trial_id"],))
    chain_broken = research_ledger.verify_ledger_chain()
    assert chain_broken["valid"] is False
    assert any(t1["trial_id"] in e for e in chain_broken["errors"])

    repo_root = Path(__file__).resolve().parents[2]
    repro = research_ledger.build_reproducibility_manifest(repo_root)
    assert repro["seed"] == 42
    assert repro["orders_enabled"] is False
    assert repro["fail_closed"] is True
    assert len(repro["config_sha256"]["manifesto_md"]) == 64
    assert len(repro["config_sha256"]["original_parameters_json"]) == 64
    assert len(repro["config_sha256"]["broker_cost_profiles_json"]) == 64


def test_regime_classification_is_strictly_causal_and_decomposes_trades() -> None:
    bars_a = [
        {
            "timestamp": f"2026-11-03T{9 + (i * 5) // 60:02d}:{(i * 5) % 60:02d}:00-03:00",
            "open": 130000.0 + i * 15.0,
            "high": 130040.0 + i * 15.0,
            "low": 129980.0 + i * 15.0,
            "close": 130020.0 + i * 15.0,
            "volume": 200.0,
        }
        for i in range(60)
    ]
    bars_b = [dict(b) for b in bars_a]
    # Altera drasticamente as barras futuras (índices 40..59)
    for i in range(40, 60):
        bars_b[i]["high"] += 2500.0
        bars_b[i]["low"] -= 2500.0
        bars_b[i]["close"] -= 1200.0

    reg_a = research_ledger.classify_bar_regimes(bars_a)
    reg_b = research_ledger.classify_bar_regimes(bars_b)
    # Sem look-ahead: classificações até barra 39 devem ser idênticas
    assert reg_a[:40] == reg_b[:40]

    trades = [
        {"entry_index": 5, "gross_pnl": 50.0, "fees": 0.6, "net_pnl": 49.4},
        {"entry_index": 25, "gross_pnl": -30.0, "fees": 0.6, "net_pnl": -30.6},
    ]
    decomp = research_ledger.decompose_trades_by_regime(bars_a, trades, regimes=reg_a)
    assert decomp["orders_enabled"] is False
    assert sum(v["trades"] for v in decomp["by_volatility"].values()) == 2
    assert sum(v["trades"] for v in decomp["by_session"].values()) == 2


def test_causal_breakeven_1r_and_orb15_adapter_in_unified_backtest() -> None:
    bars = [
        {"timestamp": "2025-06-02T09:00:00-03:00", "open": 130000.0, "high": 130200.0, "low": 129900.0, "close": 130100.0, "volume": 100.0, "volatility_pct": 0.0},
        {"timestamp": "2025-06-02T09:05:00-03:00", "open": 130100.0, "high": 130250.0, "low": 130000.0, "close": 130200.0, "volume": 100.0, "volatility_pct": 0.0},
        {"timestamp": "2025-06-02T09:10:00-03:00", "open": 130200.0, "high": 130300.0, "low": 130050.0, "close": 130250.0, "volume": 100.0, "volatility_pct": 0.0},
        {"timestamp": "2025-06-02T09:15:00-03:00", "open": 130250.0, "high": 130280.0, "low": 130100.0, "close": 130200.0, "volume": 100.0, "volatility_pct": 0.0},
        {"timestamp": "2025-06-02T09:20:00-03:00", "open": 130200.0, "high": 130250.0, "low": 130120.0, "close": 130180.0, "volume": 100.0, "volatility_pct": 0.0},
        # Barra 5: rompe orb_high=130300 com volume alto -> sinal BUY (risk=400 pts)
        {"timestamp": "2025-06-02T09:25:00-03:00", "open": 130200.0, "high": 130500.0, "low": 130180.0, "close": 130450.0, "volume": 300.0, "volatility_pct": 0.0},
        # Barra 6 (entrada @ open=130450): sobe +450 pts (>= 1R=400), armando breakeven para a barra 7
        {"timestamp": "2025-06-02T09:30:00-03:00", "open": 130450.0, "high": 130900.0, "low": 130400.0, "close": 130800.0, "volume": 200.0, "volatility_pct": 0.0},
        # Barra 7: recua até 130350 -> aciona breakeven em 130450 (evita stop original em 130050)
        {"timestamp": "2025-06-02T09:35:00-03:00", "open": 130750.0, "high": 130780.0, "low": 130350.0, "close": 130400.0, "volume": 150.0, "volatility_pct": 0.0},
    ]
    orb_sigs = batch_research.generate_orb15_vwap_signals(bars)
    assert len(orb_sigs) == 1
    adapted = execution_model.adapt_orb15_signals_for_backtest(bars, orb_sigs, tick_size=5.0)
    assert len(adapted) == 1 and adapted[0]["breakeven_r"] == 1.0

    bt = execution_model.run_unified_backtest(bars, adapted, symbol="WIN", spread_ticks=0.0, max_hold_bars=10)
    assert bt["orders_enabled"] is False
    assert bt["trades_count"] == 1
    assert bt["trades"][0]["exit_reason"] == "breakeven"
    assert bt["trades"][0]["exit_price"] == pytest.approx(130450.0, abs=1e-4)


def test_http_research_governance_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = "research-ledger-http-42"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PRUMO_LOCAL_TOKEN", token)
    monkeypatch.setattr(server, "TOKEN", token)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    try:
        st_post, hyp = _req(f"{base}/api/v1/research/hypotheses", token, method="POST", payload=_sample_hypothesis())
        assert st_post == 201 and hyp["orders_enabled"] is False

        st_get, hyps = _req(f"{base}/api/v1/research/hypotheses?symbol=WIN", token)
        assert st_get == 200 and hyps["count"] == 1

        st_tr, tr = _req(
            f"{base}/api/v1/research/ledger/trials",
            token,
            method="POST",
            payload={
                "hypothesis_id": hyp["hypothesis_id"],
                "costs_validated": True,
                "gross_pnl_brl": 50.0,
                "total_fees_brl": 12.0,
                "net_pnl_brl": 38.0,
                "stress_2x_net_pnl_brl": -10.0,
                "trades_count": 20,
                "oos_sample_n": 20,
                "dsr": 0.10,
                "min_trl_sufficient": False,
                "cpcv_positive_rate": 0.50,
                "pbo": 0.60,
                "edge_decay_detected": False,
            },
        )
        assert st_tr == 201 and tr["verdict"] == "AGUARDAR" and tr["orders_enabled"] is False

        st_list, ledger = _req(f"{base}/api/v1/research/ledger?symbol=WIN", token)
        assert st_list == 200 and ledger["total_trials"] == 1 and ledger["items"][0]["trial_id"] == tr["trial_id"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_stage1_raw_horizons_session_resampling_and_b3_expiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    # Reamostragem 1m -> 5m sem misturar pregões e filtrando fora do horário regular B3
    bars_1m = [
        {"timestamp": "2026-04-15T08:55:00-03:00", "open": 130000, "high": 130010, "low": 129990, "close": 130005, "volume": 10},
        {"timestamp": "2026-04-15T09:00:00-03:00", "open": 130000, "high": 130050, "low": 129980, "close": 130020, "volume": 100},
        {"timestamp": "2026-04-15T09:04:00-03:00", "open": 130020, "high": 130080, "low": 130010, "close": 130070, "volume": 120},
        {"timestamp": "2026-04-15T09:05:00-03:00", "open": 130070, "high": 130120, "low": 130060, "close": 130110, "volume": 150},
        {"timestamp": "2026-04-15T09:10:00-03:00", "open": 130110, "high": 130180, "low": 130100, "close": 130160, "volume": 180},
        {"timestamp": "2026-04-15T18:30:00-03:00", "open": 130200, "high": 130210, "low": 130190, "close": 130200, "volume": 5},
    ]
    bars_5m = research_ledger.resample_ohlcv_by_session(bars_1m, 5, symbol="WIN")
    assert len(bars_5m) == 3  # 08:55 e 18:30 fora do pregão regular WIN (09:00-18:25)
    assert bars_5m[0]["open"] == 130000.0 and bars_5m[0]["high"] == 130080.0 and bars_5m[0]["close"] == 130070.0
    assert bars_5m[0]["volume"] == 220.0

    # 2026-04-15 é quarta-feira (dia 15 de mês par Abr) -> vencimento oficial WIN
    assert research_ledger.is_near_b3_expiry("2026-04-15T10:00:00-03:00", symbol="WIN") == "NEAR_EXPIRY"
    assert research_ledger.is_near_b3_expiry("2026-03-10T10:00:00-03:00", symbol="WIN") == "REGULAR_DAY"
    assert research_ledger.is_near_b3_expiry("2026-04-01T10:00:00-03:00", symbol="WDO") == "NEAR_EXPIRY"

    # Estágio 1: sinal bruto por horizonte
    raw = research_ledger.evaluate_raw_signal_horizons(
        bars_5m,
        [{"bar_index": 0, "side": "compra"}],
        bar_minutes=5,
        horizons_minutes=(5, 10),
        point_value_brl=0.20,
    )
    assert raw["orders_enabled"] is False
    assert raw["horizons"]["5m"]["sample"] == 1
    assert raw["horizons"]["5m"]["mean_pts"] == pytest.approx(40.0, abs=1e-4)

    # Contabilização cumulativa de grades multi-variante
    hyp = research_ledger.register_hypothesis(_sample_hypothesis())
    research_ledger.record_trial({
        "hypothesis_id": hyp["hypothesis_id"],
        "costs_validated": True,
        "cumulative_n_trials": 4,
        "gross_pnl_brl": 10.0,
        "total_fees_brl": 2.0,
        "net_pnl_brl": 8.0,
    })
    assert research_ledger.cumulative_trial_count(symbol="WIN") == 4


def test_reproducibility_manifest_fastpaths_non_git_dir_without_spawning_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _forbid_subprocess(*args: object, **kwargs: object) -> str:
        raise AssertionError("subprocess.check_output não deve ser chamado fora de repositório Git")

    monkeypatch.setattr(research_ledger.subprocess, "check_output", _forbid_subprocess)
    research_ledger._GIT_COMMIT_CACHE.clear()
    repro = research_ledger.build_reproducibility_manifest(tmp_path)
    assert repro["git_commit"] == "unknown"
    assert repro["seed"] == 42
    assert repro["orders_enabled"] is False
    assert repro["fail_closed"] is True


