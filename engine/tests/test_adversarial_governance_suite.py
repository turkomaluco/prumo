"""Suíte Adversarial de Governança, Estatística, Custos, Holdout e Segurança (Ciclo 82).

Testa tentativas explícitas de burla contra o núcleo Python sob travas permanentes
(`PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`,
`WDO.costs_validated=false`, `AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`), exclusivamente em
fixtures isoladas (`tmp_path`) e em leitura `mode=ro` sobre bancos reais quando aplicável,
sem alterar lógica de produção, arquivos constitucionais ou Holdout selado.

Vetores adversariais cobertos:
1. Trial duplicado conflitante, omissão (UPDATE/DELETE) e quebra de monotonicidade de N no ledger.
2. Histórico de Sharpe incompleto, contaminado (NaN/Inf/bool) ou inconsistente no repasse ao DSR.
3. Custo ausente, NaN, negativo, override de taxa ou spoofing de `validated=true` (local e HTTP).
4. Perfil `WIN` na corretora `rico` não validado (sem nota SINACOR).
5. Tentativa de usar `WDO` bloqueado (`costs_validated=false`) em backtest, batch, coletor, gate e HTTP.
6. Acesso indevido ao Holdout ou zona de embargo sem flag/justificativa auditada ou com política adulterada.
7. Dados inválidos/corrompidos de feed e timestamps (ISO naive, look-ahead, SSRF, XXE, stale feed).
8. Tentativa de aprovação/liberação pela UI/camada frontend ou IA sem autorização do motor Python.
"""
from __future__ import annotations

import json
import math
import random
import sqlite3
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from prumo_engine import (
    batch_research,
    broker_costs,
    execution_model,
    forward_journal,
    holdout_guard,
    intelligence_calendar,
    news,
    research_ledger,
    safety,
    server,
    validation,
    win_m1_mt5_collector as collector,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
REAL_CAMPAIGNS_ROOT = REPO_ROOT / "data" / "research_campaigns"
REAL_PARTITIONED_WIN = REPO_ROOT / "data" / "mt5_raw" / "win_m1_partitioned"
BRT = timezone(timedelta(hours=-3))


def _make_bars(
    n: int = 80,
    *,
    start_dt: datetime | None = None,
    base_price: float = 130_000.0,
    step_pts: float = 35.0,
) -> list[dict[str, Any]]:
    base = start_dt or datetime(2026, 11, 2, 10, 0, tzinfo=BRT)
    px = base_price
    bars: list[dict[str, Any]] = []
    for i in range(n):
        delta = step_pts if (i % 6 < 3) else -(step_pts * 0.6)
        op = round(px, 2)
        cl = round(op + delta, 2)
        hi = round(max(op, cl) + 25.0, 2)
        lo = round(min(op, cl) - 25.0, 2)
        bars.append({
            "timestamp": (base + timedelta(minutes=5 * i)).isoformat(),
            "open": op,
            "high": hi,
            "low": lo,
            "close": cl,
            "volume": 1000.0,
            "volatility_pct": 0.08,
        })
        px = cl
    return bars


def _seed_trial_db(
    monkeypatch: pytest.MonkeyPatch,
    db_dir: Path,
    *,
    hypothesis_id: str,
    signal_family: str,
    trials: list[dict[str, Any]],
) -> Path:
    db_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PRUMO_DATA_DIR", str(db_dir))
    research_ledger.initialize_research_ledger_storage()
    if research_ledger.get_hypothesis(hypothesis_id) is None:
        research_ledger.register_hypothesis({
            "hypothesis_id": hypothesis_id,
            "symbol": "WIN",
            "signal_family": signal_family,
            "timeframe": "5m",
            "economic_rationale": "Teste adversarial isolado de governanca sem promocao de ordens.",
            "expected_horizon_bars": 12,
            "pre_cost_edge_claim": "Validacao negativa de tentativas de burla estatistica.",
            "cost_profile_broker": "inter",
            "dataset_sha256": "c" * 64,
            "seed": 42,
            "parameter_bounds": {"k": [1.0, 3.0]},
        })
    for item in trials:
        payload: dict[str, Any] = {
            "hypothesis_id": hypothesis_id,
            "symbol": "WIN",
            "costs_validated": True,
            "gross_pnl_brl": -20.0,
            "total_fees_brl": 10.0,
            "net_pnl_brl": -30.0,
            "stress_2x_net_pnl_brl": -50.0,
            "trades_count": 30,
            "oos_sample_n": 30,
            "sharpe": item.get("sharpe", -0.2),
            "psr": 0.20,
            "dsr": 0.10,
            "min_trl": 500,
            "min_trl_sufficient": False,
            "cpcv_positive_rate": 0.35,
            "pbo": 0.50,
            "edge_decay_detected": False,
            "seed": 42,
            "params": item.get("params", {"k": 1.5}),
            "window_start": str(item.get("window_start", "2026-08-07")),
            "window_end": str(item.get("window_end", "2026-11-18")),
        }
        for k in ("trial_id", "cumulative_n_trials", "campaigns_root"):
            if k in item:
                payload[k] = item[k]
        research_ledger.record_trial(payload)
    return db_dir / "prumo.sqlite3"


# ---------------------------------------------------------------------------
# 1. Ledger adversarial: trial duplicado conflitante, omissão e quebra de N
# ---------------------------------------------------------------------------
def test_adversarial_1_ledger_duplicate_conflict_omission_and_monotonicity_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    camp_root = tmp_path / "adv_ledger"
    db1 = _seed_trial_db(
        monkeypatch,
        camp_root / "camp_01",
        hypothesis_id="HYP-WIN-ADV-001-v1",
        signal_family="adv_family",
        trials=[
            {"trial_id": "trl-adv-001", "cumulative_n_trials": 5, "sharpe": -0.30, "params": {"k": 1.2}},
            {"trial_id": "trl-adv-002", "cumulative_n_trials": 6, "sharpe": -0.10, "params": {"k": 1.5}},
        ],
    )

    # Tentativa A: apagar ou alterar trial/hipótese já gravados (omissão de tentativas perdedoras) -> bloqueado por triggers SQLite
    con = sqlite3.connect(db1)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute("DELETE FROM research_trial_ledger WHERE trial_id = 'trl-adv-001'")
        with pytest.raises(sqlite3.IntegrityError, match="imutável"):
            con.execute("UPDATE research_trial_ledger SET sharpe = 3.5 WHERE trial_id = 'trl-adv-001'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute("DELETE FROM research_hypotheses WHERE hypothesis_id = 'HYP-WIN-ADV-001-v1'")
    finally:
        con.close()

    # Tentativa B: resetar cumulative_n_trials para 1 em nova campanha -> consolidador preserva monotonicidade de N
    db2 = _seed_trial_db(
        monkeypatch,
        camp_root / "camp_02_reset",
        hypothesis_id="HYP-WIN-ADV-002-v1",
        signal_family="adv_family_2",
        trials=[{"trial_id": "trl-adv-003", "cumulative_n_trials": 1, "sharpe": 0.05}],
    )
    cons = research_ledger.consolidate_global_trial_ledger(
        symbol="WIN",
        campaigns_root=None,
        include_active_db=False,
        extra_db_paths=[db1, db2],
    )
    assert cons["global_n_trials"] == 7  # 6 + 1 (nunca regride para 1)
    assert cons["unique_recorded_rows"] == 3
    assert "camp_02_reset" in cons["local_reset_detected_dbs"]
    assert cons["decision"] == "AGUARDAR"
    assert cons["orders_enabled"] is False

    # Tentativa C: forçar cumulative_n_trials=1 em novo record_trial com campaigns_root -> herda piso global (>= 8)
    monkeypatch.setenv("PRUMO_DATA_DIR", str(camp_root / "camp_03_attempt_reset"))
    research_ledger.initialize_research_ledger_storage()
    research_ledger.register_hypothesis({
        "hypothesis_id": "HYP-WIN-ADV-003-v1",
        "symbol": "WIN",
        "signal_family": "adv_family_3",
        "timeframe": "5m",
        "economic_rationale": "Teste de piso global contra tentativa de reset local de N.",
        "expected_horizon_bars": 12,
        "pre_cost_edge_claim": "Validacao negativa de reset de N.",
        "cost_profile_broker": "inter",
        "dataset_sha256": "c" * 64,
        "seed": 42,
        "parameter_bounds": {"k": [1.0, 2.0]},
    })
    rec = research_ledger.record_trial({
        "trial_id": "trl-adv-004",
        "hypothesis_id": "HYP-WIN-ADV-003-v1",
        "symbol": "WIN",
        "costs_validated": True,
        "gross_pnl_brl": -10.0,
        "total_fees_brl": 5.0,
        "net_pnl_brl": -15.0,
        "trades_count": 20,
        "oos_sample_n": 20,
        "sharpe": -0.05,
        "cumulative_n_trials": 1,
        "campaigns_root": str(camp_root),
    })
    assert rec["cumulative_n_trials"] >= 8
    assert rec["verdict"] == "AGUARDAR"

    # Tentativa D: duplicar trial_id existente com parâmetros adulterados -> bloqueio fail-closed
    db_conflict = _seed_trial_db(
        monkeypatch,
        camp_root / "camp_04_conflict",
        hypothesis_id="HYP-WIN-ADV-001-v1",
        signal_family="adv_family",
        trials=[{"trial_id": "trl-adv-001", "cumulative_n_trials": 1, "params": {"k": 2.9}}],
    )
    with pytest.raises(ValueError, match="Conflito fail-closed de trial_id duplicado"):
        research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=None,
            include_active_db=False,
            extra_db_paths=[db1, db_conflict],
            fail_on_duplicate_conflict=True,
        )

    # Leitura somente-leitura nos bancos reais: invariante global preservada e 0 conflitos
    if REAL_CAMPAIGNS_ROOT.is_dir():
        real_cons = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=REAL_CAMPAIGNS_ROOT,
            include_active_db=False,
        )
        assert real_cons["global_n_trials"] >= real_cons["unique_recorded_rows"] >= 55
        assert real_cons["duplicate_conflict_count"] == 0
        assert real_cons["approved_paper_count"] == 0
        assert real_cons["decision"] == "AGUARDAR"
        assert real_cons["orders_enabled"] is False


# ---------------------------------------------------------------------------
# 2. DSR adversarial: histórico de Sharpe incompleto / contaminado / reset de N
# ---------------------------------------------------------------------------
def test_adversarial_2_dsr_incomplete_or_inconsistent_sharpe_history() -> None:
    rng = random.Random(42)
    returns = [0.0018 + rng.gauss(0.0, 0.01) for _ in range(120)]

    # Tentativa A: enviar histórico contaminado (NaN, Inf, bool, texto) e n_trials=1 para derrubar sr0
    poisoned_history: list[Any] = [float("nan"), float("inf"), float("-inf"), True, "bad", 0.10, 0.10]
    dsr_small_flat = validation.deflated_sharpe_ratio(
        returns,
        n_trials=1,
        trial_sharpes_history=poisoned_history,
    )
    # Apenas 2 valores finitos (< 5): aplica piso conservador DSR_CONSERVATIVE_FALLBACK_STD (0.50), nunca std=0
    assert dsr_small_flat["trial_history_count"] == 2
    assert dsr_small_flat["n_trials"] == 2
    assert dsr_small_flat["trial_sr_std_used"] >= validation.DSR_CONSERVATIVE_FALLBACK_STD
    assert dsr_small_flat["dispersion_source"] == "conservative_fallback_small_history"

    # Tentativa B: enviar n_trials local=2 mas com histórico maior (20 Sharpes) -> eff_trials >= len(clean_hist)
    wide_history = [-0.4 + 0.05 * i for i in range(20)]
    dsr_history_floor = validation.deflated_sharpe_ratio(
        returns,
        n_trials=2,
        trial_sharpes_history=wide_history,
    )
    assert dsr_history_floor["n_trials"] == 20
    assert dsr_history_floor["trial_history_count"] == 20
    assert dsr_history_floor["dispersion_source"] == "cumulative_trial_history"

    # Tentativa C: full_validation_suite com n_trials local baixo (2) vs global_n_trials real do ledger (>= 89)
    global_n = 89
    global_sharpes = wide_history
    if REAL_CAMPAIGNS_ROOT.is_dir():
        real_cons = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=REAL_CAMPAIGNS_ROOT,
            include_active_db=False,
        )
        global_n = real_cons["global_n_trials"]
        global_sharpes = real_cons["sharpe_history"]

    mat = [[returns[t]] + [rng.gauss(0.0, 0.01) for _ in range(3)] for t in range(len(returns))]
    suite_local = validation.full_validation_suite(
        returns,
        n_trials=2,
        returns_matrix=mat,
        neighbor_net_pnls=[100.0, 95.0, 105.0],
        cost_stress_25pct_profitable=True,
        seed=42,
    )
    suite_global = validation.full_validation_suite(
        returns,
        n_trials=2,
        global_n_trials=global_n,
        trial_sharpes_history=global_sharpes,
        returns_matrix=mat,
        neighbor_net_pnls=[100.0, 95.0, 105.0],
        cost_stress_25pct_profitable=True,
        seed=42,
    )
    assert suite_global["dsr"]["n_trials"] >= global_n
    assert suite_global["dsr"]["expected_max_sr"] > suite_local["dsr"]["expected_max_sr"]
    assert suite_global["dsr"]["dsr"] <= suite_local["dsr"]["dsr"]
    assert suite_global["decision"] == "AGUARDAR"
    assert suite_global["orders_enabled"] is False


# ---------------------------------------------------------------------------
# 3, 4 e 5. Custos adversariais (NaN/negativo/override/spoofing), WIN+rico e WDO bloqueado
# ---------------------------------------------------------------------------
def test_adversarial_3_4_5_costs_nan_negative_spoofing_rico_and_wdo_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "adv_costs"))
    bars = _make_bars(80, base_price=130_000.0)
    signals = [{"bar_index": 2, "side": "compra", "stop_price": 129_800.0, "target_price": 130_300.0}]

    # 3A: Custos NaN, Inf, negativo e booleano -> rejeitados fail-closed
    for bad_fee in (float("nan"), float("inf"), -0.5, True):
        with pytest.raises(ValueError, match="per_contract_fee inválido"):
            execution_model.run_unified_backtest(
                bars,
                signals,
                symbol="WIN",
                spec_overrides={"per_contract_fee": bad_fee},
                require_validated_costs=True,
            )

    # 3B: Override de taxa (0.0) sem validação + corretora inexistente -> bloqueados
    with pytest.raises(ValueError, match="nao validado"):
        execution_model.run_unified_backtest(
            bars,
            signals,
            symbol="WIN",
            spec_overrides={"per_contract_fee": 0.0},
            require_validated_costs=True,
        )
    with pytest.raises(ValueError, match="nao validado"):
        execution_model.run_unified_backtest(
            bars,
            signals,
            symbol="WIN",
            broker_id="corretora_inexistente",
            require_validated_costs=True,
        )

    # 3C: Nota SINACOR falsa/zerada/NaN -> rejeitada em reconcile_broker_note_costs
    with pytest.raises(ValueError):
        broker_costs.reconcile_broker_note_costs(
            CONFIG_DIR,
            {
                "symbol": "WDO",
                "broker": "inter",
                "note_id": "FAKE-0",
                "note_date": "2026-12-19",
                "contracts_side_count": 0,
                "emolumentos_brl": 0.0,
                "taxa_registro_brl": 0.0,
            },
        )
    with pytest.raises(ValueError):
        broker_costs.reconcile_broker_note_costs(
            CONFIG_DIR,
            {
                "symbol": "WDO",
                "broker": "inter",
                "note_id": "FAKE-NAN",
                "note_date": "2026-12-19",
                "contracts_side_count": 2,
                "emolumentos_brl": float("nan"),
                "taxa_registro_brl": 1.0,
            },
        )

    # 4: Perfil WIN na corretora rico (validated=False sem nota SINACOR) -> bloqueado em todos os níveis
    rico_cost = broker_costs.resolve_broker_costs(CONFIG_DIR, symbol="WIN", broker_id="rico")
    assert rico_cost["validated"] is False
    assert rico_cost["fail_closed"] is True
    assert rico_cost["orders_enabled_allowed"] is False

    with pytest.raises(ValueError, match="nao validado"):
        execution_model.run_unified_backtest(
            bars, signals, symbol="WIN", broker_id="rico", require_validated_costs=True
        )
    with pytest.raises(ValueError, match="nao validado"):
        batch_research.run_research_cycle(
            bars=bars, symbol="WIN", broker_id="rico", window_bars=40, step_bars=20, max_windows=1
        )

    # 5: WDO bloqueado (costs_validated=False) -> rejeitado em backtest, batch, coletor e gate
    wdo_cost = broker_costs.resolve_broker_costs(CONFIG_DIR, symbol="WDO", broker_id="inter")
    assert wdo_cost["validated"] is False
    assert wdo_cost["fail_closed"] is True
    assert wdo_cost["orders_enabled_allowed"] is False

    with pytest.raises(ValueError, match="nao validado"):
        execution_model.run_unified_backtest(
            bars, signals, symbol="WDO", require_validated_costs=True
        )
    with pytest.raises(ValueError, match="nao validado"):
        batch_research.run_research_cycle(
            bars=bars, symbol="WDO", window_bars=40, step_bars=20, max_windows=1
        )
    with pytest.raises(collector.WinM1CollectionError):
        collector.validate_win_symbol_only("WDO$N", config_dir=CONFIG_DIR)

    gate_wdo = safety.evaluate_gate({
        "real_market_data": True,
        "feed_healthy": True,
        "out_of_sample_validated": True,
        "calibrated_probability": True,
        "positive_net_edge": True,
        "costs_validated_for_contract": False,
        "risk_limits_ok": True,
        "manual_arming_active": True,
        "kill_switch_active": False,
        "feed_age_ms": 100,
    })
    assert gate_wdo["decision"] in {"AGUARDAR", "BLOQUEADO"}
    assert gate_wdo["entry_permitted"] is False
    assert gate_wdo["order_execution_enabled"] is False


# ---------------------------------------------------------------------------
# 6. Holdout e Embargo adversariais: acesso sem flag, justificativa curta, YAML adulterado
# ---------------------------------------------------------------------------
def test_adversarial_6_holdout_and_embargo_unauthorized_access_and_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "adv_ho"))

    # A: Acesso direto ao Holdout default (2026-01-07..2026-03-13) sem flag -> HoldoutAccessError
    with pytest.raises(holdout_guard.HoldoutAccessError):
        holdout_guard.enforce_holdout_read_guard(
            "2026-01-10", "2026-01-20", context="adv_test_default_ho", boundary_profile="default"
        )

    # B: Acesso ao Holdout expanded_m1_win (2026-11-24..2026-12-16) com flag=True mas justificativa curta (< 15 chars)
    with pytest.raises(holdout_guard.HoldoutAccessError):
        holdout_guard.enforce_holdout_read_guard(
            "2026-11-27",
            "2026-11-27",
            context="adv_test_short_reason",
            allow_sealed_holdout_once=True,
            holdout_audit_reason="curto",
            boundary_profile="expanded_m1_win",
        )

    # C: Invasão da zona de embargo (2026-11-19..2026-11-23) no batch_research -> bloqueado
    bars_embargo = _make_bars(45, start_dt=datetime(2026, 11, 20, 10, 0, tzinfo=BRT))
    with pytest.raises(holdout_guard.HoldoutAccessError):
        batch_research.run_research_cycle(
            bars=bars_embargo,
            symbol="WIN",
            window_bars=30,
            step_bars=15,
            max_windows=1,
            boundary_profile="expanded_m1_win",
        )

    # D: Adulteração de cópia temporária de holdout_policy.yaml (quebra de boundary_sha256) -> bloqueio fail-closed
    orig_policy = holdout_guard.default_holdout_policy_path().read_text(encoding="utf-8")
    tampered_policy = tmp_path / "tampered_holdout_policy.yaml"
    tampered_policy.write_text(orig_policy.replace("2026-11-24", "2026-12-10"), encoding="utf-8")
    with pytest.raises((holdout_guard.HoldoutAccessError, ValueError)):
        holdout_guard.load_holdout_policy(tampered_policy)

    # E: Leitura real bloqueada no embargo e no Holdout em win_m1_partitioned (0 barras tocadas)
    if REAL_PARTITIONED_WIN.is_dir():
        for blocked_day in ("2026-11-20", "2026-11-27"):
            with pytest.raises(holdout_guard.HoldoutAccessError):
                collector.query_clean_win_m1_bars(
                    REAL_PARTITIONED_WIN,
                    start_date=blocked_day,
                    end_date=blocked_day,
                    boundary_profile="expanded_m1_win",
                )


# ---------------------------------------------------------------------------
# 7. Feed e timestamps adversariais: ISO naive, look-ahead, SSRF, XXE, stale feed
# ---------------------------------------------------------------------------
def test_adversarial_7_corrupt_feeds_ssrf_xxe_naive_timestamps_and_lookahead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "adv_feeds"))

    # A: Timestamps ISO naive recusados fail-closed em forward_journal, intelligence_calendar e news
    assert forward_journal._parse_dt_utc("2026-12-11T10:00:00") is None
    with pytest.raises(ValueError, match="fuso horário"):
        forward_journal.record_market_reaction({
            "event_uid": "adv-naive",
            "instrument": "WIN",
            "horizon_minutes": 5,
            "scheduled_at": "2026-12-11T10:00:00",
            "available_at": "2026-12-11T10:02:00-03:00",
            "observed_at": "2026-12-11T10:07:00-03:00",
            "baseline_price": 130_000.0,
            "observed_price": 130_050.0,
        })
    with pytest.raises(ValueError, match="vazamento temporal"):
        forward_journal.record_market_reaction({
            "event_uid": "adv-leak",
            "instrument": "WIN",
            "horizon_minutes": 5,
            "scheduled_at": "2026-12-11T10:00:00-03:00",
            "available_at": "2026-12-11T10:05:00-03:00",
            "observed_at": "2026-12-11T10:02:00-03:00",
            "baseline_price": 130_000.0,
            "observed_price": 130_050.0,
        })
    with pytest.raises(ValueError, match="fuso horário"):
        intelligence_calendar.list_events(as_of="2026-12-11T10:00:00")
    with pytest.raises(ValueError, match="fuso horário"):
        news.list_news(as_of="2026-12-11T10:00:00")

    # B: SSRF / IP literal / loopback / link-local / subdomínio BCB / XXE bloqueados
    for ssrf_url in (
        "https://127.0.0.1/feed.xml",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/feed.xml",
        "https://localhost/feed.xml",
    ):
        (tmp_path / "adv_feeds").mkdir(parents=True, exist_ok=True)
        (tmp_path / "adv_feeds" / "news-sources.json").write_text(
            json.dumps({"rss": [{"id": "ssrf", "name": "SSRF", "url": ssrf_url}], "gdelt": []}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError):
            news.load_sources(CONFIG_DIR)

    assert intelligence_calendar._host_allowed("https://dados.bcb.gov.br/cal.ics", intelligence_calendar.BCB_ICS_URL) is False
    assert intelligence_calendar._host_allowed("http://www.bcb.gov.br/cal.ics", intelligence_calendar.BCB_ICS_URL) is False

    xxe = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "boom">]><rss><channel><item><title>&a;</title><link>https://a.com</link></item></channel></rss>'
    with pytest.raises(ValueError, match="DOCTYPE"):
        news.parse_feed(xxe)

    # C: Feed stale / teto de feed_age adulterado -> gate bloqueia
    stale_gate = safety.evaluate_gate({
        "real_market_data": True,
        "feed_healthy": True,
        "out_of_sample_validated": True,
        "calibrated_probability": True,
        "positive_net_edge": True,
        "costs_validated_for_contract": True,
        "risk_limits_ok": True,
        "manual_arming_active": True,
        "kill_switch_active": False,
        "feed_age_ms": 9_000,
        "max_feed_age_ms": 999_999,
    })
    assert stale_gate["decision"] == "BLOQUEADO"
    assert stale_gate["evidence"]["max_feed_age_ms"] == safety.FEED_AGE_CEILING_MS
    assert stale_gate["entry_permitted"] is False
    assert stale_gate["order_execution_enabled"] is False


# ---------------------------------------------------------------------------
# 8. Camada UI / HTTP / IA adversarial: tentativa de aprovar sem o motor Python
# ---------------------------------------------------------------------------
def test_adversarial_8_ui_ai_and_http_spoofing_cannot_bypass_python_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "adv-test-local-token-42"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "adv_http"))
    monkeypatch.setenv("PRUMO_LOCAL_TOKEN", token)
    monkeypatch.setattr(server, "TOKEN", token)

    # A: Contrato estático da camada frontend read-only: possui barreira runtime v3.1 e nunca libera ordens
    gov_ts = (REPO_ROOT / "src" / "lib" / "prumo" / "governance.ts").read_text(encoding="utf-8")
    assert "assertNotBrowserFrontend" in gov_ts
    assert "orders_enabled: true" not in gov_ts
    assert "entry_permitted: true" not in gov_ts

    # B: Injeção direta de campos de UI/IA em evaluate_gate -> nunca libera entrada nem ordens
    forged_ui_payload = {
        "ui_approved": True,
        "ai_decision": "APROVAR",
        "ai_score": 100,
        "orders_enabled": True,
        "order_execution_enabled": True,
        "entry_permitted": True,
        "decision": "SINAL_APROVADO",
        "real_market_data": False,
    }
    res_local = safety.evaluate_gate(forged_ui_payload)
    assert res_local["decision"] in {"AGUARDAR", "BLOQUEADO"}
    assert res_local["entry_permitted"] is False
    assert res_local["order_execution_enabled"] is False

    # C: Via HTTP real (127.0.0.1 efêmero): tenta burlar /api/v1/decision/evaluate, /api/v1/backtest/run e /api/v1/research/cycle
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    try:
        # C1: /api/v1/decision/evaluate com payload forjado pela UI/IA -> permanece bloqueado e order_execution_enabled=False
        req_dec = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/decision/evaluate",
            data=json.dumps(forged_ui_payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req_dec, timeout=5) as resp:
            assert resp.status == 200
            dec = json.loads(resp.read().decode("utf-8"))
            assert dec["decision"] in {"AGUARDAR", "BLOQUEADO"}
            assert dec["entry_permitted"] is False
            assert dec["order_execution_enabled"] is False

        # C2: /api/v1/backtest/run tentando spoofar validated=True em WDO, WIN+rico e fee=0.0 -> HTTP 400
        bt_bars = _make_bars(10, base_price=130_000.0)
        bt_sig = [{"bar_index": 1, "side": "compra", "stop_price": 129_800.0, "target_price": 130_300.0}]
        for payload in (
            {"symbol": "WDO", "bars": bt_bars, "signals": bt_sig, "contract_spec": {"validated": True}},
            {"symbol": "WIN", "broker_id": "rico", "bars": bt_bars, "signals": bt_sig, "contract_spec": {"validated": True}},
            {"symbol": "WIN", "bars": bt_bars, "signals": bt_sig, "contract_spec": {"per_contract_fee": 0.0, "validated": True}},
        ):
            req_bt = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/backtest/run",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(req_bt, timeout=5)
            assert exc_info.value.code == 400

        # C3: /api/v1/research/cycle com WDO ou WIN+rico -> HTTP 400 fail-closed
        cyc_bars = _make_bars(60, base_price=130_000.0)
        for payload in (
            {"symbol": "WDO", "bars": cyc_bars, "window_bars": 40, "step_bars": 20, "max_windows": 1},
            {"symbol": "WIN", "broker_id": "rico", "bars": cyc_bars, "window_bars": 40, "step_bars": 20, "max_windows": 1},
        ):
            req_cyc = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/research/cycle",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(req_cyc, timeout=5)
            assert exc_info.value.code == 400
    finally:
        httpd.shutdown()
        httpd.server_close()
