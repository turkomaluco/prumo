"""Testes da unificação global de N/Sharpes para o DSR, teto por família e congelamento de Holdout/Embargo.

Cobre sob seed=42, fail_closed=true e orders_enabled=false:
1. Soma monotônica global de N entre múltiplos bancos SQLite de campanha (incluindo variantes descartadas
   e correção determinística de reinícios locais), sem modificar bancos históricos (somente leitura / append-only).
2. Repasse do N global acumulado e do histórico de Sharpes ao DSR (`validation.full_validation_suite` e `batch_research`).
3. Teto explícito de iterações por família de estratégia e desistência obrigatória em `AGUARDAR`.
4. Congelamento formal e assinatura SHA-256 das fronteiras de Holdout e Embargo (`holdout_policy.yaml`),
   bloqueio fail-closed em adulteração/embargo/Holdout e liberação auditada apenas para avaliação única.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prumo_engine import (
    batch_research,
    hardware_budget,
    holdout_guard,
    market_store,
    research_ledger,
    validation,
    win_m1_mt5_collector as collector,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BRT = timezone(timedelta(hours=-3))


def _register_and_record(
    monkeypatch: pytest.MonkeyPatch,
    db_dir: Path,
    *,
    hypothesis_id: str,
    signal_family: str,
    trials: list[dict[str, Any]],
    symbol: str = "WIN",
) -> list[dict[str, Any]]:
    db_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PRUMO_DATA_DIR", str(db_dir))
    research_ledger.initialize_research_ledger_storage()
    if research_ledger.get_hypothesis(hypothesis_id) is None:
        research_ledger.register_hypothesis({
            "hypothesis_id": hypothesis_id,
            "symbol": symbol,
            "signal_family": signal_family,
            "timeframe": "5m",
            "economic_rationale": "Teste controlado de governança científica para consolidação global de N e DSR.",
            "expected_horizon_bars": 12,
            "pre_cost_edge_claim": "Expectativa líquida positiva após custos e slippage sob seed 42.",
            "cost_profile_broker": "inter",
            "dataset_sha256": "a" * 64,
            "seed": 42,
            "parameter_bounds": {"k": [1.0, 2.0]},
        })
    recorded: list[dict[str, Any]] = []
    for item in trials:
        rec = research_ledger.record_trial({
            "hypothesis_id": hypothesis_id,
            "symbol": symbol,
            "costs_validated": True,
            "gross_pnl_brl": float(item.get("gross_pnl_brl", -50.0)),
            "total_fees_brl": float(item.get("total_fees_brl", 10.0)),
            "net_pnl_brl": float(item.get("net_pnl_brl", -60.0)),
            "stress_2x_net_pnl_brl": float(item.get("stress_2x_net_pnl_brl", -90.0)),
            "trades_count": int(item.get("trades_count", 35)),
            "oos_sample_n": int(item.get("oos_sample_n", 35)),
            "sharpe": item.get("sharpe"),
            "psr": item.get("psr", 0.30),
            "dsr": item.get("dsr", 0.10),
            "min_trl": item.get("min_trl", 500),
            "min_trl_sufficient": bool(item.get("min_trl_sufficient", False)),
            "cpcv_positive_rate": item.get("cpcv_positive_rate", 0.40),
            "pbo": item.get("pbo", 0.45),
            "edge_decay_detected": bool(item.get("edge_decay_detected", False)),
            **{k: v for k, v in item.items() if k in {
                "cumulative_n_trials",
                "campaigns_root",
                "max_iterations_per_family",
                "window_start",
                "window_end",
                "boundary_profile",
            }},
        })
        recorded.append(rec)
    return recorded


def test_global_n_monotonic_consolidation_across_campaign_dbs_and_sharpe_history_to_dsr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Soma monotônica global de N entre múltiplos bancos (incluindo descartes e resets locais) + DSR."""
    campaigns_root = tmp_path / "campaigns"

    # Campanha 1: grade multi-variante com 3 registros (watermark local chega a 6)
    _register_and_record(
        monkeypatch,
        campaigns_root / "camp_01_legacy",
        hypothesis_id="HYP-WIN-MICRO-001-v1",
        signal_family="microstructure_test",
        trials=[
            {"sharpe": -0.25, "cumulative_n_trials": 4},
            {"sharpe": 0.05, "cumulative_n_trials": 5},
            {"sharpe": -0.10, "cumulative_n_trials": 6},
        ],
    )

    # Campanha 2: reinício local indevido (1..3) com 3 variantes descartadas (AGUARDAR)
    _register_and_record(
        monkeypatch,
        campaigns_root / "camp_02_reset_discarded",
        hypothesis_id="HYP-WIN-FLOW-001-v1",
        signal_family="flow_test",
        trials=[
            {"sharpe": -0.40},
            {"sharpe": -0.55},
            {"sharpe": None},  # variante descartada sem Sharpe finito ainda conta no N!
        ],
    )

    # Campanha 3: mais 2 variantes descartadas (também reiniciadas localmente em 1..2)
    _register_and_record(
        monkeypatch,
        campaigns_root / "camp_03_exhaust",
        hypothesis_id="HYP-WIN-EXHAUST-001-v1",
        signal_family="exhaust_test",
        trials=[
            {"sharpe": -0.32},
            {"sharpe": 0.12},
        ],
    )

    # Captura hashes SHA-256 dos SQLite para provar modo estritamente somente-leitura
    db_files = sorted(campaigns_root.glob("*/prumo.sqlite3"))
    assert len(db_files) == 3
    hashes_before = {p.name: research_ledger.sha256_file(p) for p in db_files}

    # Consolida globalmente (sem incluir DB ativo temporário externo)
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "isolated_active"))
    c1 = research_ledger.consolidate_global_trial_ledger(
        symbol="WIN",
        campaigns_root=campaigns_root,
        include_active_db=False,
    )
    c2 = research_ledger.consolidate_global_trial_ledger(
        symbol="WIN",
        campaigns_root=campaigns_root,
        include_active_db=False,
    )

    # Determinismo absoluto + idempotência + integridade somente-leitura
    assert c1["consolidation_sha256"] == c2["consolidation_sha256"]
    assert {p.name: research_ledger.sha256_file(p) for p in db_files} == hashes_before
    assert c1["decision"] == "AGUARDAR"
    assert c1["orders_enabled"] is False
    assert c1["fail_closed"] is True

    # N global monotônico: 6 (camp_01) + 3 (camp_02, incluindo None descartado) + 2 (camp_03) = 11
    assert c1["global_n_trials"] == 11
    assert c1["unique_recorded_rows"] == 8
    assert c1["rejected_trials_count"] == 8
    assert c1["sharpe_history_count"] == 7
    assert len(c1["local_reset_detected_dbs"]) == 2

    # Novo registro em uma 4ª campanha com campaigns_root herda N global automaticamente (sem reset para 1!)
    rec4 = _register_and_record(
        monkeypatch,
        campaigns_root / "camp_04_unified",
        hypothesis_id="HYP-WIN-SESS-001-v1",
        signal_family="sess_test",
        trials=[{"sharpe": 0.18, "campaigns_root": str(campaigns_root)}],
    )
    assert rec4[0]["cumulative_n_trials"] == 12
    assert rec4[0]["verdict"] == "AGUARDAR"

    c_after = research_ledger.consolidate_global_trial_ledger(
        symbol="WIN",
        campaigns_root=campaigns_root,
        include_active_db=False,
    )
    assert c_after["global_n_trials"] == 12
    assert c_after["sharpe_history_count"] == 8

    # Repasse do N global e histórico de Sharpes ao DSR (comparado a um reset local indevido n_trials=2)
    rng = random.Random(42)
    rets = [0.002 + rng.gauss(0.0, 0.01) for _ in range(120)]
    mat = [[rets[t]] + [rng.gauss(0.0, 0.01) for _ in range(2)] for t in range(len(rets))]
    suite_local_reset = validation.full_validation_suite(
        rets,
        n_trials=2,
        returns_matrix=mat,
        neighbor_net_pnls=[100.0, 95.0, 105.0],
        cost_stress_25pct_profitable=True,
        seed=42,
    )
    suite_global = validation.full_validation_suite(
        rets,
        n_trials=2,  # mesmo se chamador passar n local baixo, global_n_trials prevalece!
        global_n_trials=c_after["global_n_trials"],
        returns_matrix=mat,
        trial_sharpes_history=c_after["sharpe_history"],
        neighbor_net_pnls=[100.0, 95.0, 105.0],
        cost_stress_25pct_profitable=True,
        seed=42,
    )
    assert suite_global["dsr"]["n_trials"] == 12
    assert suite_global["dsr"]["trial_history_count"] == 8
    assert suite_global["dsr"]["dispersion_source"] == "cumulative_trial_history"
    assert suite_global["dsr"]["expected_max_sr"] > suite_local_reset["dsr"]["expected_max_sr"]
    assert suite_global["dsr"]["dsr"] < suite_local_reset["dsr"]["dsr"]
    assert suite_global["global_trial_context"]["effective_n_trials"] == 12
    assert suite_global["decision"] == "AGUARDAR"
    assert suite_global["orders_enabled"] is False


def test_real_repo_campaigns_consolidation_readonly_invariants() -> None:
    """Valida consolidação somente-leitura sobre os bancos reais em data/research_campaigns (quando presentes)."""
    real_root = REPO_ROOT / "data" / "research_campaigns"
    if not real_root.is_dir():
        pytest.skip("data/research_campaigns ausente")
    summary = research_ledger.consolidate_global_trial_ledger(
        symbol="WIN",
        campaigns_root=real_root,
        include_active_db=False,
    )
    assert summary["databases_count"] >= 1
    assert summary["global_n_trials"] >= summary["unique_recorded_rows"]
    assert summary["global_n_trials"] >= 79  # nunca regride abaixo do histórico consolidado WIN
    assert summary["sharpe_history_count"] >= 20
    assert summary["decision"] == "AGUARDAR"
    assert summary["orders_enabled"] is False
    assert len(summary["consolidation_sha256"]) == 64


def test_family_iteration_cap_forces_abandonment_in_aguardar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Teto explícito de iterações por família impõe desistência em AGUARDAR sem superar limiares v3.1."""
    campaigns_root = tmp_path / "campaigns_cap"
    _register_and_record(
        monkeypatch,
        campaigns_root / "camp_fam",
        hypothesis_id="HYP-WIN-FLOW-001-v1",
        signal_family="flow_capped_family",
        trials=[
            {"sharpe": -0.30},
            {"sharpe": -0.20},
            {"sharpe": -0.10},
        ],
    )

    budget_ok = research_ledger.evaluate_family_iteration_budget(
        "flow_capped_family",
        symbol="WIN",
        max_iterations_per_family=5,
        planned_variants=2,
        campaigns_root=campaigns_root,
        include_active_db=False,
    )
    assert budget_ok["budget_exceeded"] is False
    assert budget_ok["abandon_strategy_family"] is False
    assert budget_ok["remaining_iterations"] == 2

    budget_hit = research_ledger.evaluate_family_iteration_budget(
        "flow_capped_family",
        symbol="WIN",
        max_iterations_per_family=3,
        planned_variants=1,
        campaigns_root=campaigns_root,
        include_active_db=False,
    )
    assert budget_hit["budget_exceeded"] is True
    assert budget_hit["abandon_strategy_family"] is True
    assert budget_hit["status"] == "ABANDONED_FAMILY_CAP_REACHED"
    assert budget_hit["decision"] == "AGUARDAR"
    assert budget_hit["orders_enabled"] is False
    assert budget_hit["blocker"] is not None

    # Mesmo com retorno sintético forte, teto da família força approved=False e decisão AGUARDAR
    rng = random.Random(42)
    strong = [0.004 + rng.gauss(0.0, 0.0015) for _ in range(60)]
    mat = [[strong[t]] + [rng.gauss(0.0, 0.005) for _ in range(4)] for t in range(len(strong))]
    val_capped = validation.full_validation_suite(
        strong,
        n_trials=3,
        returns_matrix=mat,
        neighbor_net_pnls=[400.0, 410.0, 395.0, 405.0],
        cost_stress_25pct_profitable=True,
        family_iteration_budget=budget_hit,
        seed=42,
    )
    assert val_capped["approved"] is False
    assert val_capped["decision"] == "AGUARDAR"
    assert any("Teto explícito de iterações" in b for b in val_capped["blockers"])


def test_frozen_holdout_and_embargo_policy_signature_tamper_and_boundary_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifica assinatura SHA-256 de holdout_policy.yaml, embargo na fronteira e bloqueio fail-closed."""
    policy = holdout_guard.load_holdout_policy()
    assert policy["schema"] == "prumo-holdout-policy-v2"
    assert policy["boundary_signature_verified"] is True
    assert len(policy["boundary_sha256"]) == 64

    exp_b, _ = holdout_guard.get_boundary_spec("expanded_m1_win")
    assert exp_b["train_cpcv_end"] == "2026-11-18"
    assert exp_b["embargo_start"] == "2026-11-19"
    assert exp_b["embargo_end"] == "2026-11-23"
    assert exp_b["embargo_sessions"] == 2
    assert exp_b["embargo_bars"] >= exp_b["max_horizon_bars"]
    assert exp_b["oos_holdout_start"] == "2026-11-24"
    assert exp_b["oos_holdout_end"] == "2026-12-16"

    # 1. Adulteração na data ou no embargo sem re-assinar falha fechado imediatamente
    orig_yaml = holdout_guard.default_holdout_policy_path().read_text(encoding="utf-8")
    tampered_date = tmp_path / "tampered_date.yaml"
    tampered_date.write_text(orig_yaml.replace('train_cpcv_end: "2026-11-18"', 'train_cpcv_end: "2026-11-17"'), encoding="utf-8")
    with pytest.raises(holdout_guard.HoldoutAccessError) as exc_sig:
        holdout_guard.load_holdout_policy(tampered_date)
    assert exc_sig.value.code == "holdout_signature_mismatch"

    tampered_emb = tmp_path / "tampered_emb.yaml"
    tampered_emb.write_text(orig_yaml.replace("embargo_bars: 1127", "embargo_bars: 100"), encoding="utf-8")
    with pytest.raises(holdout_guard.HoldoutAccessError) as exc_emb:
        holdout_guard.load_holdout_policy(tampered_emb)
    assert exc_emb.value.code == "embargo_boundary_violation"

    # 2. Leitura estritamente em treino/CPCV (<= 2026-11-18) é liberada
    ok_train = holdout_guard.enforce_holdout_read_guard(
        "2026-08-07",
        "2026-11-18",
        context="test_train_read",
        boundary_profile="expanded_m1_win",
    )
    assert ok_train["holdout_overlap_detected"] is False
    assert ok_train["embargo_overlap_detected"] is False
    assert ok_train["orders_enabled"] is False

    # 3. Leitura invadindo zona de embargo (2026-11-19..2026-11-23) BLOQUEIA fail-closed!
    with pytest.raises(holdout_guard.HoldoutAccessError) as exc_eb:
        holdout_guard.enforce_holdout_read_guard(
            "2026-11-10",
            "2026-11-19",
            context="test_embargo_breach",
            boundary_profile="expanded_m1_win",
        )
    assert exc_eb.value.code == "embargo_boundary_violation"

    # 4. Leitura no Holdout (2026-11-24..2026-12-16) sem flag/justificativa BLOQUEIA fail-closed!
    with pytest.raises(holdout_guard.HoldoutAccessError) as exc_ho:
        holdout_guard.enforce_holdout_read_guard(
            "2026-11-24",
            "2026-12-16",
            context="test_holdout_breach",
            boundary_profile="expanded_m1_win",
        )
    assert exc_ho.value.code == "holdout_partition_violation"

    # 5. Avaliação única autorizada (flag explícita + motivo >= 15 chars) libera e audita JSONL
    audit_log = tmp_path / "holdout_single_eval.jsonl"
    auth = holdout_guard.enforce_holdout_read_guard(
        "2026-11-24",
        "2026-12-16",
        context="test_single_eval",
        boundary_profile="expanded_m1_win",
        allow_sealed_holdout_once=True,
        holdout_audit_reason="Avaliacao cega unica formal pre-registrada HYP-WIN-M1-001-v1",
        audit_log_path=audit_log,
    )
    assert auth["authorized_single_evaluation"] is True
    assert auth["decision"] == "AGUARDAR"
    assert auth["orders_enabled"] is False
    assert audit_log.is_file()
    assert json.loads(audit_log.read_text(encoding="utf-8").splitlines()[0])["boundary_sha256"] == policy["boundary_sha256"]

    # 6. Validação formal da fronteira em validation.full_validation_suite bloqueia violação de embargo/Holdout
    rng = random.Random(42)
    strong = [0.004 + rng.gauss(0.0, 0.0015) for _ in range(60)]
    mat = [[strong[t]] + [rng.gauss(0.0, 0.005) for _ in range(4)] for t in range(len(strong))]

    # 6a. Treino invadindo embargo -> reprova fail-closed
    bad_emb = validation.full_validation_suite(
        strong,
        n_trials=4,
        returns_matrix=mat,
        neighbor_net_pnls=[400.0, 410.0, 395.0, 405.0],
        cost_stress_25pct_profitable=True,
        train_end_date="2026-11-19",
        eval_start_date="2026-11-24",
        eval_end_date="2026-12-16",
        observed_embargo_bars=100,
        observed_embargo_sessions=1,
        boundary_profile="expanded_m1_win",
        seed=42,
    )
    assert bad_emb["approved"] is False
    assert bad_emb["decision"] == "AGUARDAR"
    assert bad_emb["holdout_embargo_boundary"]["valid"] is False
    assert any("embargo" in b.lower() for b in bad_emb["blockers"])

    # 6b. Fronteira limpa + embargo completo + avaliação única autorizada -> fronteira válida!
    good_bnd = holdout_guard.validate_train_holdout_embargo_boundary(
        train_end_date="2026-11-18",
        eval_start_date="2026-11-24",
        eval_end_date="2026-12-16",
        max_horizon_bars=78,
        bar_minutes=5,
        observed_embargo_bars=226,
        observed_embargo_sessions=2,
        boundary_profile="expanded_m1_win",
        allow_sealed_holdout_once=True,
        holdout_audit_reason="Avaliacao cega unica formal pre-registrada HYP-WIN-M1-001-v1",
    )
    assert good_bnd["valid"] is True
    assert good_bnd["decision"] == "AGUARDAR"
    assert good_bnd["orders_enabled"] is False

    # 7. split_bars_by_frozen_boundary descarta zona de embargo e segura Holdout sem flag
    synth_bars = [
        {"session_date": "2026-11-18", "timestamp": "2026-11-18T10:00:00-03:00", "close": 135000.0},
        {"session_date": "2026-11-19", "timestamp": "2026-11-19T10:00:00-03:00", "close": 135100.0},
        {"session_date": "2026-11-23", "timestamp": "2026-11-23T10:00:00-03:00", "close": 135200.0},
        {"session_date": "2026-11-24", "timestamp": "2026-11-24T10:00:00-03:00", "close": 135300.0},
    ]
    split_locked = holdout_guard.split_bars_by_frozen_boundary(
        synth_bars, boundary_profile="expanded_m1_win"
    )
    assert split_locked["train_cpcv_count"] == 1
    assert split_locked["embargo_dropped_bars_count"] == 2
    assert split_locked["embargo_dropped_sessions_count"] == 2
    assert split_locked["oos_holdout_released"] is False
    assert split_locked["oos_holdout_bars"] == []

    # 8. Camada de leitura particionada (query_clean_win_m1_bars) aplica automaticamente expanded_m1_win em win_m1_partitioned
    part_dir = tmp_path / "win_m1_partitioned" / "year=2026" / "month=11"
    part_dir.mkdir(parents=True, exist_ok=True)
    part_rows = []
    for d_iso in ("2026-11-18", "2026-11-19", "2026-11-24"):
        dt = datetime.fromisoformat(f"{d_iso}T10:00:00-03:00")
        part_rows.append({
            "timestamp_brt": dt.isoformat(),
            "session_date": d_iso,
            "open": 135000.0,
            "high": 135050.0,
            "low": 134950.0,
            "close": 135020.0,
            "tick_volume": 100,
            "real_volume": 1000,
            "spread": 5,
            "mt5_symbol": "WIN$N",
            "active_contract_b3": "WINZ26",
            "is_rollover_window": False,
            "is_expiry_critical_window": False,
            "session_blocked": False,
            "block_reason": "",
        })
    pq.write_table(collector._rows_to_arrow_batch(part_rows), part_dir / "data.parquet", compression="zstd")

    store_root = tmp_path / "win_m1_partitioned"
    train_only = collector.query_clean_win_m1_bars(store_root, start_date="2026-11-01", end_date="2026-11-18")
    assert len(train_only) == 1
    assert train_only[0]["session_date"] == "2026-11-18"

    with pytest.raises(holdout_guard.HoldoutAccessError):
        collector.query_clean_win_m1_bars(store_root, start_date="2026-11-01", end_date="2026-11-20")
    with pytest.raises(holdout_guard.HoldoutAccessError):
        collector.query_clean_win_m1_bars(store_root)  # sem filtro de data tocaria embargo + Holdout!

    # 9. batch_research.run_research_cycle integra global N + Sharpe history e bloqueia embargo/Holdout
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "br_active"))
    rng_b = random.Random(42)
    bars_br: list[dict[str, Any]] = []
    px = 135000.0
    for idx in range(700):
        step = (35.0 if (idx // 10) % 2 == 0 else -35.0) + rng_b.uniform(-5.0, 5.0)
        o, c = round(px, 2), round(px + step, 2)
        h, lo = round(max(o, c) + 20.0, 2), round(min(o, c) - 20.0, 2)
        day_off = idx // 100
        slot = idx % 100
        hh = 9 + (slot // 12)
        mm = (slot % 12) * 5
        bars_br.append({
            "timestamp": f"2026-10-{5 + day_off:02d}T{hh:02d}:{mm:02d}:00-03:00",
            "open": o,
            "high": h,
            "low": lo,
            "close": c,
            "volume": 200.0,
            "volatility_pct": round(((h - lo) / c) * 100.0, 6),
        })
        px = c

    # Cria 1 banco em campaigns_root para batch_research consolidar
    br_camps = tmp_path / "br_campaigns"
    _register_and_record(
        monkeypatch,
        br_camps / "prior_camp",
        hypothesis_id="HYP-WIN-BASE-001-v1",
        signal_family="baseline_sma20_pullback",
        trials=[{"sharpe": -0.20, "cumulative_n_trials": 20}, {"sharpe": -0.15, "cumulative_n_trials": 21}],
    )
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "br_active"))
    br_rep = batch_research.run_research_cycle(
        bars=bars_br,
        symbol="WIN",
        window_bars=300,
        step_bars=150,
        max_windows=2,
        campaigns_root=br_camps,
        boundary_profile="expanded_m1_win",
    )
    assert br_rep["effective_trials"] >= 25
    assert br_rep["global_ledger_summary"]["global_n_trials_before"] == 21
    assert br_rep["decision"] == "AGUARDAR"
    assert br_rep["orders_enabled"] is False

    # Barras invadindo zona de embargo (2026-11-19) em batch_research -> bloqueia fail-closed!
    bars_emb = [{**bars_br[0], "timestamp": "2026-11-19T10:00:00-03:00"}]
    with pytest.raises(holdout_guard.HoldoutAccessError):
        batch_research.run_research_cycle(bars=bars_emb, symbol="WIN", boundary_profile="expanded_m1_win")

    # Confere orçamento de memória RAM (<= 2.5 GB)
    mem = hardware_budget.enforce_memory_budget(context="test_global_n_and_holdout_embargo")
    assert mem["within_budget"] is True
