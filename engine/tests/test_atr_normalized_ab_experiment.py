"""Testes do experimento pareado A/B pré-registrado de ATR normalizado causal (t-1) no WIN.

Valida sob seed=42, fail_closed=true e orders_enabled=false:
1. Causalidade estrita `t-1` do ATR normalizado (mutação na barra `i` ou `> i` não altera `atr_norm[i-1]`
   nem a decisão do filtro no instante `i`; choque em `i-1` bloqueia entrada na Variante B).
2. Bloqueio fail-closed em tentativa de acesso ao embargo/Holdout selado e em corretora não validada (`rico`).
3. Incremento monotônico de N global (+2 variantes: A e B), repasse de histórico de Sharpes ao DSR,
   avaliação conjunta sob DSR/CPCV/PBO (v3.1 <= 0.10)/MinTRL e estresse 1x/1.25x/2x/3x.
4. Respeito ao teto de iterações por família, preservação de WDO bloqueado e estado final AGUARDAR.
5. Guarda AST estrita somente leitura (zero símbolos de envio de ordens).
"""
from __future__ import annotations

import ast
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from prumo_engine import (
    atr_normalized_ab as ab,
    hardware_budget,
    holdout_guard,
    mt5_parquet_ingest,
    research_ledger,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
BRT = timezone(timedelta(hours=-3))


def _make_synthetic_win_m5_sessions(
    *,
    start_day: str = "2026-09-01",
    n_sessions: int = 22,
    bars_per_session: int = 45,
    high_vol_session_every: int = 4,
    seed: int = 42,
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    d = date.fromisoformat(start_day)
    bars: list[dict[str, Any]] = []
    px = 135_000.0
    made = 0
    while made < n_sessions:
        if d.weekday() < 5:
            is_high_vol = (made % high_vol_session_every == high_vol_session_every - 1)
            amp = 180.0 if is_high_vol else 45.0
            dt = datetime(d.year, d.month, d.day, 9, 15, tzinfo=BRT)
            for idx in range(bars_per_session):
                leg = (idx // 6) % 2
                drift = (40.0 if leg == 0 else -40.0) * (1.8 if is_high_vol else 1.0)
                step = drift + rng.uniform(-amp * 0.25, amp * 0.25)
                o = round(px, 2)
                c = round(max(110_000.0, px + step), 2)
                hi = round(max(o, c) + amp, 2)
                lo = round(min(o, c) - amp, 2)
                bars.append({
                    "timestamp": dt.isoformat(),
                    "open": o,
                    "high": hi,
                    "low": lo,
                    "close": c,
                    "volume": 500.0 + idx * 10.0,
                    "volatility_pct": round(min(0.25, ((hi - lo) / c) * 100.0), 6),
                })
                px = c
                dt += timedelta(minutes=5)
            made += 1
        d += timedelta(days=1)
    return bars


def test_strict_t_minus_1_atr_normalized_causality_and_no_lookahead() -> None:
    """Comprova causalidade estrita `t-1`: mutação na barra `i` ou futura não altera `atr_norm[i-1]`."""
    bars = _make_synthetic_win_m5_sessions(start_day="2026-09-01", n_sessions=4, bars_per_session=40, seed=42)
    base_sigs = ab.generate_win_base_signals_m5(bars)
    assert len(base_sigs) >= 5

    atr_orig = ab.compute_causal_atr_normalized_series(bars, atr_period=14)
    target_sig = next(s for s in base_sigs if int(s["bar_index"]) >= 25)
    sig_idx = int(target_sig["bar_index"])
    prev_val = atr_orig[sig_idx - 1]
    assert prev_val is not None and prev_val > 0.0

    # 1. Mutar violentamente a barra `sig_idx` e barras futuras `> sig_idx` NÃO pode alterar `atr_norm[sig_idx - 1]`
    bars_mut_future = [dict(b) for b in bars]
    for k in range(sig_idx, len(bars_mut_future)):
        bars_mut_future[k]["high"] = float(bars_mut_future[k]["high"]) + 4_500.0
        bars_mut_future[k]["low"] = float(bars_mut_future[k]["low"]) - 4_500.0
    atr_mut = ab.compute_causal_atr_normalized_series(bars_mut_future, atr_period=14)
    assert atr_mut[:sig_idx] == atr_orig[:sig_idx]
    assert atr_mut[sig_idx - 1] == prev_val

    # 2. Limiar justo acima de `prev_val` permite o sinal na barra `sig_idx` mesmo após mutação em `>= sig_idx`
    thr_allow = prev_val * 1.05
    kept_orig, _ = ab.apply_strict_t_minus_1_atr_filter(bars, [target_sig], atr_norm_threshold=thr_allow)
    kept_mut, _ = ab.apply_strict_t_minus_1_atr_filter(bars_mut_future, [target_sig], atr_norm_threshold=thr_allow)
    assert len(kept_orig) == 1 and len(kept_mut) == 1
    assert kept_orig[0]["atr_norm_t_minus_1"] == kept_mut[0]["atr_norm_t_minus_1"]

    # 3. Choque de volatilidade na barra `sig_idx - 1` eleva `atr_norm[sig_idx - 1]` acima do limiar -> BLOQUEIA na Variante B!
    bars_shock_t1 = [dict(b) for b in bars]
    bars_shock_t1[sig_idx - 1]["high"] = float(bars_shock_t1[sig_idx - 1]["high"]) + 3_500.0
    bars_shock_t1[sig_idx - 1]["low"] = float(bars_shock_t1[sig_idx - 1]["low"]) - 3_500.0
    kept_blocked, blocked_cnt = ab.apply_strict_t_minus_1_atr_filter(
        bars_shock_t1, [target_sig], atr_norm_threshold=thr_allow
    )
    assert len(kept_blocked) == 0 and blocked_cnt == 1

    # 4. Prova completa anti-look-ahead em ambas as variantes
    thr_cal = ab.compute_train_atr_percentile_threshold(bars[:80], atr_period=14, percentile=0.80)["threshold_atr_norm"]
    la_a = mt5_parquet_ingest.verify_no_lookahead_bias(bars, ab.generate_win_base_signals_m5)
    la_b = mt5_parquet_ingest.verify_no_lookahead_bias(
        bars, lambda sl: ab.generate_win_atr_filtered_signals_m5(sl, atr_norm_threshold=thr_cal)
    )
    assert la_a["passed"] is True
    assert la_b["passed"] is True


def test_paired_ab_experiment_global_n_dsr_stress_holdout_guard_and_family_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Testa experimento pareado A/B ponta-a-ponta: Holdout/embargo, N global (+2), DSR, estresse 2x/3x e AGUARDAR."""
    # 1. Guarda AST somente leitura (zero funções de ordem)
    forbidden = {"order_send", "order_check", "SendBuyOrder", "SendSellOrder", "SendOrder"}
    for src in (
        REPO_ROOT / "engine" / "prumo_engine" / "atr_normalized_ab.py",
        REPO_ROOT / "scripts" / "run_hyp_win_atrnorm_ab_seed42.py",
    ):
        tree = ast.parse(src.read_text(encoding="utf-8"), filename=str(src))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in forbidden
            elif isinstance(node, ast.Name):
                assert node.id not in forbidden

    # 2. Tentativa de rodar sobre barras que invadem embargo (2026-11-19) ou Holdout (2026-11-24) BLOQUEIA fail-closed!
    bars_embargo = _make_synthetic_win_m5_sessions(start_day="2026-11-16", n_sessions=6, bars_per_session=25, seed=42)
    with pytest.raises(holdout_guard.HoldoutAccessError):
        ab.run_atr_normalized_ab_experiment(
            bars_m5_override=bars_embargo,
            campaign_dir=tmp_path / "blocked_camp",
            config_dir=CONFIG_DIR,
            boundary_profile="expanded_m1_win",
        )

    # 3. Prepara raiz de campanhas prévia com 10 trials e 5 Sharpes para validar soma global monotônica (+2 -> 12)
    camps_root = tmp_path / "campaigns"
    prior_dir = camps_root / "camp_prior"
    prior_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PRUMO_DATA_DIR", str(prior_dir))
    research_ledger.initialize_research_ledger_storage()
    research_ledger.register_hypothesis({
        "hypothesis_id": "HYP-WIN-PRIOR-001-v1",
        "symbol": "WIN",
        "signal_family": "prior_family",
        "timeframe": "5m",
        "economic_rationale": "Hipótese prévia sintética para validar consolidação monotônica de N e histórico de Sharpes.",
        "expected_horizon_bars": 12,
        "pre_cost_edge_claim": "Referência histórica prévia sob seed 42.",
        "cost_profile_broker": "inter",
        "dataset_sha256": "b" * 64,
        "seed": 42,
        "parameter_bounds": {"x": [1, 2]},
    })
    for idx, sr in enumerate((-0.25, -0.15, 0.05, -0.30, 0.10), start=1):
        research_ledger.record_trial({
            "hypothesis_id": "HYP-WIN-PRIOR-001-v1",
            "symbol": "WIN",
            "costs_validated": True,
            "gross_pnl_brl": -20.0,
            "total_fees_brl": 5.0,
            "net_pnl_brl": -25.0,
            "trades_count": 20,
            "oos_sample_n": 20,
            "sharpe": sr,
            "cumulative_n_trials": 5 + idx,  # termina em global_n = 10
        })

    # 4. Executa experimento pareado A/B exclusivamente na janela limpa de treino/CPCV (`2026-09-01..2026-10-08`)
    bars_train = _make_synthetic_win_m5_sessions(start_day="2026-09-01", n_sessions=24, bars_per_session=45, seed=42)
    camp_ab = camps_root / "camp_atrnorm_ab"
    rep_path = tmp_path / "ab_report.json"

    # 4a. Corretora `rico` (validated=false) bloqueia fail-closed sob require_validated_costs=True
    with pytest.raises(ValueError, match="nao validado"):
        ab.run_atr_normalized_ab_experiment(
            bars_m5_override=bars_train,
            campaign_dir=tmp_path / "camp_rico_fail",
            campaigns_root=camps_root,
            config_dir=CONFIG_DIR,
            boundary_profile="expanded_m1_win",
            broker_id="rico",
        )

    # 4b. Corretora validada `inter` executa A/B completo (N = 2)
    rep = ab.run_atr_normalized_ab_experiment(
        bars_m5_override=bars_train,
        campaign_dir=camp_ab,
        campaigns_root=camps_root,
        report_path=rep_path,
        config_dir=CONFIG_DIR,
        boundary_profile="expanded_m1_win",
        broker_id="inter",
    )
    assert rep_path.is_file()
    assert rep["status"] == "COMPLETED"
    assert rep["decision"] == "AGUARDAR"
    assert rep["safety_locks"]["orders_enabled"] is False
    assert rep["safety_locks"]["entry_permitted"] is False
    assert rep["safety_locks"]["fail_closed"] is True
    assert rep["safety_locks"]["prumo_seed"] == 42
    assert rep["dataset_and_boundary"]["holdout_untouched"] is True
    assert rep["dataset_and_boundary"]["signals_blocked_by_atr_filter"] > 0
    assert rep["lookahead_proof"]["variant_a_passed"] is True
    assert rep["lookahead_proof"]["variant_b_passed"] is True
    assert rep["lookahead_proof"]["strict_t_minus_1_causality"] is True

    # Global N incrementou exatamente +2 (10 -> 12) e Sharpes foram repassados ao DSR
    gl = rep["global_trial_ledger"]
    assert gl["global_n_before"] == 10
    assert gl["global_n_after"] == 12
    assert gl["delta_n_recorded"] == 2
    assert gl["sharpe_history_count_before"] == 5
    assert gl["sharpe_history_count_after"] == 7
    assert gl["local_chain_valid"] is True

    va = rep["variants"]["variant_a_baseline"]
    vb = rep["variants"]["variant_b_atr_norm"]
    assert va["cumulative_n_trials"] == 11
    assert vb["cumulative_n_trials"] == 12
    assert va["validation_suite_v31"]["dsr"]["n_trials"] == 11
    assert vb["validation_suite_v31"]["dsr"]["n_trials"] == 12
    assert vb["validation_suite_v31"]["dsr"]["trial_history_count"] == 6  # 5 prévios + Variante A
    assert vb["validation_suite_v31"]["dsr"]["dispersion_source"] == "cumulative_trial_history"
    assert vb["validation_suite_v31"]["pbo"] is not None
    assert vb["validation_suite_v31"]["v31_thresholds"]["pbo_max"] == 0.10
    assert "MANTER_BLOQUEADO" in rep["cost_governance"]["wdo_status"]
    assert rep["cost_governance"]["rico_win_validated"] is False
    assert rep["cost_governance"]["inter_win_validated"] is True
    assert rep["ram_within_v31_budget"] is True

    # Estresse 1x / 1.25x / 2x / 3x presente e monotônico em taxas
    for v_out in (va, vb):
        sc = v_out["stress_1x_2x_3x"]["scenarios"]
        assert set(sc.keys()) == {"1x", "1.25x_v31", "2x", "3x"}
        if sc["1x"]["trades_count"] > 0:
            assert sc["1x"]["total_fees_brl"] < sc["2x"]["total_fees_brl"] < sc["3x"]["total_fees_brl"]

    # 5. Teto de iterações por família (max_iterations_per_family=2 já atingido) força desistência em AGUARDAR
    fam_after = research_ledger.evaluate_family_iteration_budget(
        ab.SIGNAL_FAMILY,
        symbol="WIN",
        max_iterations_per_family=2,
        planned_variants=2,
        campaigns_root=camps_root,
        include_active_db=False,
    )
    assert fam_after["budget_exceeded"] is True
    assert fam_after["abandon_strategy_family"] is True
    assert fam_after["decision"] == "AGUARDAR"

    mem = hardware_budget.enforce_memory_budget(context="test_atr_normalized_ab")
    assert mem["within_budget"] is True
