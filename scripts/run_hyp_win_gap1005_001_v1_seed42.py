"""Campanha Científica Pré-Registrada: HYP-WIN-GAP1005-001-v1 (ref. PRUMO-WIN-H001).

Manifesto Prumo Quant v3.1:
- PRUMO_SEED=42, PYTHONHASHSEED=42, FAIL_CLOSED=True, ORDERS_ENABLED=False, estado padrão AGUARDAR.
- WDO mantido bloqueado (validated=False).
- Sem treino local de ML pesado (stack leve para Celeron 6305 / 8 GB RAM).

Regra pré-registrada:
- Entrada às 10h05 (execução causal na abertura da barra seguinte 10h10, sem look-ahead) contra
  o deslocamento DeltaP = P_{10:05} - P_{fechamento anterior} quando |DeltaP| >= K.
- Grade fixa (1 parâmetro livre): K in {400, 600, 800, 1000} pontos.
- Saída fixa às 16h30 BRT ou stop simétrico de 1.0 * K pontos.
- Bloqueio dos 2 pregões úteis B3 anteriores ao vencimento do WIN (e do próprio dia de vencimento).
- Holdout selado e intocado: avaliado uma única vez SOMENTE se alguma variante passar em todos
  os gates no período de pesquisa.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

os.environ["PRUMO_SEED"] = "42"
os.environ["PYTHONHASHSEED"] = "42"
os.environ["PRUMO_FAIL_CLOSED"] = "true"
os.environ["PRUMO_ORDERS_ENABLED"] = "false"

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import (
    b3_calendar,
    broker_costs,
    drift_monitor,
    execution_model,
    hardware_budget,
    market_store,
    research_ledger,
    safety,
    validation,
)

BRT = timezone(timedelta(hours=-3))
RAW_FILE = REPO_ROOT / "data" / "raw" / "WINFUT_F_0_5min_01-08-2025_19-03-2026.csv"
CAMPAIGN_DB_DIR = REPO_ROOT / "data" / "research_campaigns" / "campaign_hyp_win_gap1005_001_v1_seed42"
NORMALIZED_CSV = CAMPAIGN_DB_DIR / "WINFUT_5min_20250801_20260319_normalized.csv"
REPORT_PATH = REPO_ROOT / "data" / "campaign_hyp_win_gap1005_001_v1_seed42_report.json"

PRIOR_INTRADAY_TOUCHED = ("2026-03-20", "2026-12-04")
PRIOR_B3_DAILY_TOUCHED = ("2026-03-16", "2026-12-09")
K_GRID: tuple[int, ...] = (400, 600, 800, 1000)
HYPOTHESIS_ID = "HYP-WIN-GAP1005-001-v1"


def _parse_ptbr_num(raw: str) -> float:
    return float(raw.strip().replace(".", "").replace(",", "."))


def _load_and_audit_raw_batch(raw_path: Path) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    if not raw_path.is_file():
        raise FileNotFoundError(f"Arquivo bruto não encontrado: {raw_path}")
    raw_sha256 = hashlib.sha256(raw_path.read_bytes()).hexdigest()

    parsed_rows: list[dict[str, Any]] = []
    removed_parse = 0
    with raw_path.open("r", encoding="cp1252", newline="") as fh:
        reader = csv.DictReader(fh, delimiter=";")
        for r in reader:
            try:
                dt = datetime.strptime(f"{r['Data'].strip()} {r['Hora'].strip()}", "%d/%m/%Y %H:%M:%S").replace(tzinfo=BRT)
                o = _parse_ptbr_num(r["Abertura"])
                hi = _parse_ptbr_num(r["Máximo"])
                lo = _parse_ptbr_num(r["Mínimo"])
                c = _parse_ptbr_num(r["Fechamento"])
                vol = _parse_ptbr_num(r["Volume"])
            except Exception:
                removed_parse += 1
                continue
            parsed_rows.append({
                "timestamp": dt.isoformat(),
                "open": o,
                "high": hi,
                "low": lo,
                "close": c,
                "volume": vol,
            })

    parsed_rows.sort(key=lambda x: x["timestamp"])
    CAMPAIGN_DB_DIR.mkdir(parents=True, exist_ok=True)
    with NORMALIZED_CSV.open("w", encoding="utf-8", newline="") as out_fh:
        writer = csv.DictWriter(out_fh, fieldnames=["timestamp", "open", "high", "low", "close", "volume"])
        writer.writeheader()
        writer.writerows(parsed_rows)

    bars, manifest = market_store.evaluate_session_quality(
        NORMALIZED_CSV,
        "WIN",
        min_bars_per_session=30,
        max_intraday_gap_minutes=60.0,
    )
    manifest["raw_source_file"] = str(raw_path)
    manifest["raw_source_sha256"] = raw_sha256
    manifest["parse_errors_dropped"] = removed_parse
    return bars, manifest, raw_sha256


def _collect_prior_win_ledger_history() -> tuple[int, list[float]]:
    """Extrai contagem cumulativa histórica de trials WIN e sharpes de todas as campanhas anteriores."""
    prior_cum = 0
    sharpes: list[float] = []
    campaigns_dir = REPO_ROOT / "data" / "research_campaigns"
    if campaigns_dir.is_dir():
        for dbp in sorted(campaigns_dir.rglob("prumo.sqlite3")):
            if dbp.parent == CAMPAIGN_DB_DIR:
                continue
            con = sqlite3.connect(str(dbp))
            try:
                rows = con.execute(
                    "SELECT cumulative_n_trials, sharpe FROM research_trial_ledger WHERE symbol = 'WIN' ORDER BY seq_id"
                ).fetchall()
                for cum, sr in rows:
                    if cum is not None and int(cum) > prior_cum:
                        prior_cum = int(cum)
                    if sr is not None and math.isfinite(float(sr)):
                        sharpes.append(float(sr))
            finally:
                con.close()
    return prior_cum, sharpes


def _is_win_expiry_blackout_2d(day_iso: str) -> tuple[bool, str, int]:
    """Bloqueia os 2 pregões úteis B3 anteriores ao vencimento do WIN e o próprio dia de vencimento."""
    d_obj = date.fromisoformat(day_iso)
    info = b3_calendar.active_b3_contract("WIN", ref_date=d_obj)
    exp_d = date.fromisoformat(str(info["expiry_date"]))
    bdays_to_exp = 0
    cur = d_obj
    while cur < exp_d:
        cur += timedelta(days=1)
        if b3_calendar.is_b3_business_day(cur):
            bdays_to_exp += 1
    return (bdays_to_exp <= 2), str(info["expiry_date"]), bdays_to_exp


def _generate_gap1005_signals(
    bars: list[dict[str, Any]],
    k_points: int,
    prev_day_close_map: dict[str, float],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Gera sinais causais às 10:05 contra DeltaP = P_{10:05} - P_{fechamento anterior} quando |DeltaP| >= K."""
    signals: list[dict[str, Any]] = []
    stats = {
        "sessions_seen": 0,
        "skipped_no_prev_close": 0,
        "skipped_expiry_blackout": 0,
        "skipped_below_threshold": 0,
        "signals_generated": 0,
    }
    seen_days: set[str] = set()

    for idx, bar in enumerate(bars):
        if idx >= len(bars) - 1:
            continue
        ts = str(bar["timestamp"])
        day = ts[:10]
        hhmm = ts[11:16]
        if day not in seen_days:
            seen_days.add(day)
            stats["sessions_seen"] += 1
        if hhmm != "10:05":
            continue

        blocked_exp, _exp_date, _bdays = _is_win_expiry_blackout_2d(day)
        if blocked_exp:
            stats["skipped_expiry_blackout"] += 1
            continue

        prev_close = prev_day_close_map.get(day)
        if prev_close is None:
            stats["skipped_no_prev_close"] += 1
            continue

        p_1005 = float(bar["close"])
        delta_p = p_1005 - prev_close
        if abs(delta_p) < float(k_points):
            stats["skipped_below_threshold"] += 1
            continue

        # Contra o deslocamento: subiu >= K -> venda; caiu <= -K -> compra
        side = "venda" if delta_p >= float(k_points) else "compra"
        # Referência estritamente causal (conhecida às 10:05, zero acesso a bars[idx+1])
        if side == "compra":
            stop_px = execution_model.round_to_tick(p_1005 - float(k_points), 5.0)
            target_px = execution_model.round_to_tick(p_1005 + 50_000.0, 5.0)
        else:
            stop_px = execution_model.round_to_tick(p_1005 + float(k_points), 5.0)
            target_px = execution_model.round_to_tick(max(50.0, p_1005 - 50_000.0), 5.0)

        signals.append({
            "bar_index": idx,
            "side": side,
            "stop_price": stop_px,
            "target_price": target_px,
            "signal_day": day,
            "delta_p": round(delta_p, 2),
            "k_points": int(k_points),
        })
        stats["signals_generated"] += 1

    return signals, stats


def _build_prev_close_map(clean_bars: list[dict[str, Any]]) -> dict[str, float]:
    day_last_close: dict[str, float] = {}
    for b in clean_bars:
        day_last_close[str(b["timestamp"])[:10]] = float(b["close"])
    ordered_days = sorted(day_last_close.keys())
    prev_map: dict[str, float] = {}
    for i in range(1, len(ordered_days)):
        prev_map[ordered_days[i]] = day_last_close[ordered_days[i - 1]]
    return prev_map


def _daily_return_vector(days: list[str], trades: list[dict[str, Any]], initial_capital: float = 10_000.0) -> list[float]:
    pnl_by_day: dict[str, float] = {d: 0.0 for d in days}
    for t in trades:
        d = str(t.get("entry_time", ""))[:10]
        if d in pnl_by_day:
            pnl_by_day[d] += float(t["net_pnl"])
    return [round(pnl_by_day[d] / initial_capital, 8) for d in days]


def main() -> int:
    safety.assert_runtime_safety_locks()
    mem_start = hardware_budget.enforce_memory_budget(context="campaign_hyp_win_gap1005_start")

    # Confirma WDO bloqueado (validated=False) e WIN validado (R$ 0,20/pt, tick 5 pts)
    wdo_status = broker_costs.evaluate_wdo_readiness_decision(REPO_ROOT / "config")
    win_costs = broker_costs.resolve_broker_costs(REPO_ROOT / "config", symbol="WIN", broker_id="inter")
    assert wdo_status["wdo_decision"] == "MANTER_BLOQUEADO" and wdo_status["costs_validated"] is False
    assert win_costs["validated"] is True

    # 1. Ingestão e auditoria do lote 5min
    all_bars, quality_manifest, raw_sha256 = _load_and_audit_raw_batch(RAW_FILE)
    clean_bars = [b for b in all_bars if not b.get("session_blocked")]
    clean_days = sorted({str(b["timestamp"])[:10] for b in clean_bars})
    all_days = sorted({str(b["timestamp"])[:10] for b in all_bars})

    # Verifica disponibilidade de 10:05 e 16:30 nas sessões limpas
    bars_by_day: dict[str, list[dict[str, Any]]] = {}
    for b in clean_bars:
        bars_by_day.setdefault(str(b["timestamp"])[:10], []).append(b)
    days_with_1005 = sum(1 for d in clean_days if any(str(b["timestamp"])[11:16] == "10:05" for b in bars_by_day[d]))
    days_with_1630 = sum(1 for d in clean_days if any(str(b["timestamp"])[11:16] == "16:30" for b in bars_by_day[d]))

    # Remove quaisquer datas que sobreponham QUALQUER campanha anterior (intradiária OU diária B3 pública)
    # Intradiária anterior: 2026-03-20..2026-12-04; Diária B3 anterior: 2026-03-16..2026-12-09.
    untouched_days = [d for d in clean_days if d < PRIOR_B3_DAILY_TOUCHED[0]]
    trimmed_overlap_days = [d for d in clean_days if d >= PRIOR_B3_DAILY_TOUCHED[0]]

    # Divide estritamente cronologicamente o bloco 100% intocado em Pesquisa (~70%) e Holdout (~30%)
    split_idx = int(len(untouched_days) * 0.70)
    research_days = untouched_days[:split_idx]
    holdout_days = untouched_days[split_idx:]

    research_start, research_end = research_days[0], research_days[-1]
    holdout_start, holdout_end = holdout_days[0], holdout_days[-1]

    # Validação formal de não-sobreposição via check_holdout_overlap()
    ov_vs_prior_intraday = research_ledger.check_holdout_overlap(
        PRIOR_INTRADAY_TOUCHED[0], PRIOR_INTRADAY_TOUCHED[1], holdout_start, holdout_end
    )
    ov_vs_prior_daily = research_ledger.check_holdout_overlap(
        PRIOR_B3_DAILY_TOUCHED[0], PRIOR_B3_DAILY_TOUCHED[1], holdout_start, holdout_end
    )
    ov_research_vs_holdout = research_ledger.check_holdout_overlap(
        research_start, research_end, holdout_start, holdout_end
    )
    assert ov_vs_prior_intraday["overlaps"] is False
    assert ov_vs_prior_daily["overlaps"] is False
    assert ov_research_vs_holdout["overlaps"] is False

    # 2. Histórico cumulativo de trials WIN e pré-registro imutável
    prior_win_trials, prior_win_sharpes = _collect_prior_win_ledger_history()

    # Usa banco SQLite dedicado da campanha (preservando imutabilidade e histórico isolado)
    if (CAMPAIGN_DB_DIR / "prumo.sqlite3").exists():
        (CAMPAIGN_DB_DIR / "prumo.sqlite3").unlink()
    os.environ["PRUMO_DATA_DIR"] = str(CAMPAIGN_DB_DIR)
    research_ledger._schema_ready.clear()

    hyp = research_ledger.register_hypothesis({
        "hypothesis_id": HYPOTHESIS_ID,
        "symbol": "WIN",
        "signal_family": "GAP1005_MEANREV_INTRADAY",
        "timeframe": "5m",
        "economic_rationale": (
            "Ref PRUMO-WIN-H001: deslocamentos matinais extremos ate 10h05 (abertura a vista B3) "
            "tendem a refletir excesso temporario de fluxo/rebalanceamento de abertura com reversao "
            "ate 16h30 sob stop simetrico 1.0xK e bloqueio nos 2 pregoes pre-vencimento WIN."
        ),
        "expected_horizon_bars": 77,  # ~10:10 -> 16:30 em barras de 5m
        "pre_cost_edge_claim": "Reversao contra deslocamento extremo |DeltaP| >= K gera expectativa liquida positiva apos custos B3.",
        "cost_profile_broker": "inter",
        "dataset_sha256": raw_sha256,
        "seed": 42,
        "parameter_bounds": {
            "external_ref": "PRUMO-WIN-H001",
            "K_points": list(K_GRID),
            "entry_time_brt": "10:05",
            "exit_time_brt": "16:30",
            "stop_multiplier": 1.0,
            "expiry_blackout_bdays": 2,
        },
    })

    prev_close_map = _build_prev_close_map(clean_bars)
    research_day_set = set(research_days)
    holdout_day_set = set(holdout_days)
    research_bars = [b for b in clean_bars if str(b["timestamp"])[:10] in research_day_set]
    holdout_bars = [b for b in clean_bars if str(b["timestamp"])[:10] in holdout_day_set]

    # Executa as 4 variantes K in {400, 600, 800, 1000} estritamente no período de pesquisa
    variant_runs: dict[int, dict[str, Any]] = {}
    daily_return_cols: list[list[float]] = []

    for k_pts in K_GRID:
        signals, sig_stats = _generate_gap1005_signals(research_bars, k_pts, prev_close_map)
        bt = execution_model.run_unified_backtest(
            research_bars,
            signals,
            symbol="WIN",
            units=1,
            spread_ticks=1.0,
            max_hold_bars=90,
            initial_capital=10_000.0,
            require_validated_costs=True,
            force_intraday_flat=True,
            flat_hhmm="16:30",
            latency_ms=80.0,
            conservative_limit_fill=True,
        )
        stress = execution_model.evaluate_cost_stress_scenarios(
            research_bars,
            signals,
            symbol="WIN",
            units=1,
            spread_ticks=1.0,
            max_hold_bars=90,
            initial_capital=10_000.0,
            require_validated_costs=True,
            latency_ms=80.0,
            conservative_limit_fill=True,
        )
        # Re-executa stress com zeragem 16:30 para consistência exata com a regra de saída fixa
        stress_1630: dict[str, dict[str, Any]] = {}
        base_spec = bt["contract_spec"]
        for sc_name, mult in (("base", 1.0), ("adverso", 1.25), ("severo", 2.0)):
            ov = {
                "per_contract_fee": round(float(base_spec["per_contract_fee"]) * mult, 6),
                "validated": bool(base_spec["validated"]),
            }
            bt_sc = execution_model.run_unified_backtest(
                research_bars,
                signals,
                symbol="WIN",
                spec_overrides=ov,
                units=1,
                spread_ticks=round(1.0 * mult, 6),
                max_hold_bars=90,
                initial_capital=10_000.0,
                require_validated_costs=True,
                force_intraday_flat=True,
                flat_hhmm="16:30",
                latency_ms=round(80.0 * mult, 4),
                conservative_limit_fill=True,
            )
            stress_1630[sc_name] = {
                "multiplier": mult,
                "net_pnl_brl": round(float(bt_sc["net_pnl"]), 4),
                "trades_count": int(bt_sc["trades_count"]),
                "max_drawdown_pct": float(bt_sc["max_drawdown_pct"]),
                "profitable": float(bt_sc["net_pnl"]) > 0.0,
            }

        daily_col = _daily_return_vector(research_days, bt["trades"], initial_capital=10_000.0)
        daily_return_cols.append(daily_col)
        variant_runs[k_pts] = {
            "k_points": k_pts,
            "signal_stats": sig_stats,
            "backtest": bt,
            "stress_1630": stress_1630,
            "stress_scenarios_helper": stress,
            "daily_returns": daily_col,
        }

    # Matriz T x 4 alinhada por pregão da pesquisa para CPCV (train_idx) e PBO (CSCV)
    returns_matrix_tx4 = [
        [daily_return_cols[m][t] for m in range(len(K_GRID))]
        for t in range(len(research_days))
    ]
    neighbor_nets = [float(variant_runs[k]["backtest"]["net_pnl"]) for k in K_GRID]

    # Avalia estatística v3.1 completa e grava TODAS as 4 variantes no research_trial_ledger
    cumulative_n_base = prior_win_trials
    trial_sharpes_acc = list(prior_win_sharpes)
    variants_report: list[dict[str, Any]] = []
    passing_variants: list[int] = []

    for idx_k, k_pts in enumerate(K_GRID):
        run = variant_runs[k_pts]
        bt = run["backtest"]
        trades = bt["trades"]
        trade_rets = list(bt["returns"])
        daily_rets = run["daily_returns"]
        cum_n = cumulative_n_base + idx_k + 1

        # Sharpe por trade (quando >= 3 trades) e validação sobre retornos diários + trade-level
        trade_sharpe: float | None = None
        if len(trade_rets) >= 3:
            trade_sharpe = float(validation.return_moments(trade_rets)["sharpe"])
            trial_sharpes_acc.append(trade_sharpe)

        # Validação v3.1 sobre retornos por trade (quando >= 6) ou diários alinhados T x 4
        if len(trade_rets) >= 6:
            # CPCV com matriz T x 4 diária (usa train_idx!) e estatísticas trade-level
            cpcv_daily = validation.evaluate_cpcv(
                daily_rets,
                n_groups=6,
                n_test_groups=2,
                purge=2,
                embargo=max(1, int(math.ceil(len(daily_rets) * 0.01))),
                returns_matrix=returns_matrix_tx4,
            )
            pbo_daily = validation.probability_of_backtest_overfitting(returns_matrix_tx4, n_subperiods=8)
            dsr_res = validation.deflated_sharpe_ratio(
                trade_rets,
                n_trials=cum_n,
                trial_sharpes_history=trial_sharpes_acc,
            )
            mintrl_res = validation.minimum_track_record_length(trade_rets)
            ci95_res = validation.block_bootstrap_expectancy_ci95(trade_rets, block_size=5, n_iterations=1000, seed=42)
            perm_res = validation.evaluate_block_permutation_test(trade_rets, block_size=5, n_permutations=300, seed=42)
            conc_res = validation.evaluate_profit_concentration(trade_rets, top_k=5)
            stab_res = validation.evaluate_parametric_stability(neighbor_nets)
        else:
            cpcv_daily = validation.evaluate_cpcv(
                daily_rets, n_groups=6, n_test_groups=2, purge=2, embargo=2, returns_matrix=returns_matrix_tx4
            )
            pbo_daily = validation.probability_of_backtest_overfitting(returns_matrix_tx4, n_subperiods=8)
            dsr_res = {
                "dsr": 0.0,
                "psr": 0.0,
                "sharpe": trade_sharpe or 0.0,
                "n_trials": cum_n,
                "interpretation_note": validation.DSR_SEMANTIC_NOTE,
                "dispersion_source": "insufficient_trades",
            }
            mintrl_res = {"min_trl": None, "required_oos_v31": None, "observed_n": len(trade_rets), "sufficient": False}
            ci95_res = {"mean": 0.0, "ci95_low": None, "ci95_high": None, "positive_ci95": False, "n": len(trade_rets)}
            perm_res = validation.evaluate_block_permutation_test(trade_rets, block_size=5, n_permutations=300, seed=42)
            conc_res = validation.evaluate_profit_concentration(trade_rets, top_k=5)
            stab_res = validation.evaluate_parametric_stability(neighbor_nets)

        gross_pnl = round(sum(float(t["gross_pnl"]) for t in trades), 4)
        total_fees = round(sum(float(t["fees"]) for t in trades), 4)
        net_pnl = round(float(bt["net_pnl"]), 4)
        adv_net = float(run["stress_1630"]["adverso"]["net_pnl_brl"])
        sev_net = float(run["stress_1630"]["severo"]["net_pnl_brl"])

        # Avalia drift sequencial sobre os trades observados
        drift_res = drift_monitor.evaluate_execution_drift(
            baseline={"expected_win_rate": 0.50, "expected_avg_pnl": max(1.0, (net_pnl / len(trades)) if trades else 1.0), "expected_slippage_pts": 5.0},
            observed_trades=[{"net_pnl": float(t["net_pnl"]), "slippage_pts": float(t["slippage_in_pts"])} for t in trades],
            min_samples=15,
        )

        # Verificação completa de gates de pesquisa (v3.1)
        research_blockers: list[str] = []
        if len(trades) < 30:
            research_blockers.append(f"Amostra insuficiente na pesquisa ({len(trades)} < 30)")
        if net_pnl <= 0.0:
            research_blockers.append(f"PnL líquido base não positivo (R$ {net_pnl:.2f})")
        if not ci95_res.get("positive_ci95"):
            research_blockers.append(f"IC 95% inferior <= 0 (ci95_low={ci95_res.get('ci95_low')})")
        if float(dsr_res.get("dsr", 0.0)) < 0.95:
            research_blockers.append(f"DSR < 0.95 ({dsr_res.get('dsr')}) com n_trials={cum_n}")
        if not mintrl_res.get("sufficient"):
            research_blockers.append(f"MinTRL v3.1 (1.2x) não atingido (obs={len(trades)}, req={mintrl_res.get('required_oos_v31')})")
        if float(cpcv_daily["positive_path_rate"]) < 0.60:
            research_blockers.append(f"CPCV positive_path_rate < 0.60 ({cpcv_daily['positive_path_rate']})")
        if float(pbo_daily["pbo"]) > 0.10:
            research_blockers.append(f"PBO > 0.10 ({pbo_daily['pbo']})")
        if adv_net <= 0.0:
            research_blockers.append(f"Não sobrevive ao estresse adverso +25% (R$ {adv_net:.2f})")
        if sev_net <= 0.0:
            research_blockers.append(f"Não sobrevive ao estresse severo 2x (R$ {sev_net:.2f})")
        if not perm_res.get("passed"):
            research_blockers.append(f"Permutação por blocos reprovada (p={perm_res.get('p_value')})")
        if not conc_res.get("passed"):
            research_blockers.append(f"Concentração top-5 reprovada ({conc_res.get('reason')})")
        if not stab_res.get("passed"):
            research_blockers.append(f"Estabilidade paramétrica reprovada ({stab_res.get('reason')})")
        if drift_res.get("drift_detected"):
            research_blockers.append("Drift/edge decay detectado na pesquisa")

        passed_research = len(research_blockers) == 0
        if passed_research:
            passing_variants.append(k_pts)

        # Persiste TODA variante no research_trial_ledger imutável (inclusive rejeitadas!)
        ledger_rec = research_ledger.record_trial({
            "hypothesis_id": HYPOTHESIS_ID,
            "symbol": "WIN",
            "broker": "inter",
            "dataset_sha256": raw_sha256,
            "seed": 42,
            "cumulative_n_trials": cum_n,
            "costs_validated": True,
            "gross_pnl_brl": gross_pnl,
            "total_fees_brl": total_fees,
            "net_pnl_brl": net_pnl,
            "stress_2x_net_pnl_brl": sev_net,
            "trades_count": len(trades),
            "oos_sample_n": len(trades),
            "sharpe": trade_sharpe,
            "psr": float(dsr_res.get("psr", 0.0)),
            "dsr": float(dsr_res.get("dsr", 0.0)),
            "min_trl": mintrl_res.get("required_oos_v31"),
            "min_trl_sufficient": bool(mintrl_res.get("sufficient", False)),
            "cpcv_positive_rate": float(cpcv_daily["positive_path_rate"]),
            "pbo": float(pbo_daily["pbo"]),
            "edge_decay_detected": bool(drift_res.get("drift_detected", False)),
            "cost_model_version": execution_model.COST_MODEL_VERSION,
            "window_start": research_start,
            "window_end": research_end,
            "holdout_start": holdout_start,
            "holdout_end": holdout_end,
            "params": {
                "external_ref": "PRUMO-WIN-H001",
                "K_points": k_pts,
                "conservative_limit_fill": True,
                "exit_time_brt": "16:30",
                "stop_multiplier": 1.0,
            },
            "regime_breakdown": {
                "stress_scenarios": run["stress_1630"],
                "block_permutation": perm_res,
                "expectancy_ci95": ci95_res,
            },
        })

        variants_report.append({
            "k_points": k_pts,
            "trial_id": ledger_rec["trial_id"],
            "trial_chain_hash": ledger_rec["chain_hash"],
            "cumulative_n_trials": ledger_rec["cumulative_n_trials"],
            "signal_stats": run["signal_stats"],
            "trades_count": len(trades),
            "win_rate": bt["win_rate"],
            "profit_factor": bt["profit_factor"],
            "gross_pnl_brl": gross_pnl,
            "total_fees_brl": total_fees,
            "net_pnl_brl": net_pnl,
            "max_drawdown_pct": bt["max_drawdown_pct"],
            "stress_scenarios": run["stress_1630"],
            "expectancy_ci95": ci95_res,
            "dsr": dsr_res,
            "min_trl": mintrl_res,
            "cpcv": cpcv_daily,
            "pbo": pbo_daily,
            "block_permutation": perm_res,
            "profit_concentration": conc_res,
            "parametric_stability": stab_res,
            "drift_monitor": {
                "status": drift_res["status"],
                "stability_state": drift_res["stability_state"],
                "drift_detected": drift_res["drift_detected"],
            },
            "passed_all_research_gates": passed_research,
            "research_blockers": research_blockers,
            "ledger_verdict": ledger_rec["verdict"],
            "holdout_overlap_detected": ledger_rec["holdout_overlap_detected"],
        })

    # 3. Holdout intocado: avalia UMA ÚNICA VEZ somente se alguma variante passou em TODOS os gates
    holdout_evaluation: dict[str, Any]
    if passing_variants:
        best_k = max(passing_variants, key=lambda k: float(variant_runs[k]["backtest"]["net_pnl"]))
        ho_signals, ho_stats = _generate_gap1005_signals(holdout_bars, best_k, prev_close_map)
        ho_bt = execution_model.run_unified_backtest(
            holdout_bars,
            ho_signals,
            symbol="WIN",
            units=1,
            spread_ticks=1.0,
            max_hold_bars=90,
            initial_capital=10_000.0,
            require_validated_costs=True,
            force_intraday_flat=True,
            flat_hhmm="16:30",
            latency_ms=80.0,
            conservative_limit_fill=True,
        )
        holdout_evaluation = {
            "evaluated": True,
            "selected_k_points": best_k,
            "window": [holdout_start, holdout_end],
            "signal_stats": ho_stats,
            "trades_count": ho_bt["trades_count"],
            "net_pnl_brl": ho_bt["net_pnl"],
            "win_rate": ho_bt["win_rate"],
            "max_drawdown_pct": ho_bt["max_drawdown_pct"],
            "orders_enabled": False,
        }
    else:
        holdout_evaluation = {
            "evaluated": False,
            "reason": "Nenhuma variante K in {400, 600, 800, 1000} passou nos gates de pesquisa; holdout preservado 100% intocado.",
            "window": [holdout_start, holdout_end],
            "sessions_preserved_untouched": len(holdout_days),
            "orders_enabled": False,
        }

    ledger_chain = research_ledger.verify_ledger_chain()
    counts_summary = research_ledger.trial_counts_summary(symbol="WIN", cost_model_version=execution_model.COST_MODEL_VERSION)
    mem_end = hardware_budget.enforce_memory_budget(context="campaign_hyp_win_gap1005_done")

    report = {
        "campaign_id": "campaign_hyp_win_gap1005_001_v1_seed42",
        "hypothesis_id": HYPOTHESIS_ID,
        "external_ref": "PRUMO-WIN-H001",
        "hypothesis_hash": hyp["hypothesis_hash"],
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": 42,
        "fail_closed": True,
        "orders_enabled": False,
        "entry_permitted": False,
        "final_decision": "AGUARDAR",
        "cost_model_version": execution_model.COST_MODEL_VERSION,
        "conservative_limit_fill": True,
        "wdo_status": wdo_status,
        "raw_file": {
            "path": str(RAW_FILE),
            "filename": RAW_FILE.name,
            "size_bytes": RAW_FILE.stat().st_size,
            "sha256": raw_sha256,
            "total_bars": len(all_bars),
            "clean_bars": len(clean_bars),
            "total_sessions": len(all_days),
            "clean_sessions": len(clean_days),
            "blocked_sessions": quality_manifest["blocked_sessions"],
            "date_range_raw": [all_days[0], all_days[-1]],
            "days_with_1005_bar": days_with_1005,
            "days_with_1630_bar": days_with_1630,
            "trimmed_overlap_days_with_prior_b3_daily": trimmed_overlap_days,
        },
        "windows": {
            "research": [research_start, research_end],
            "research_clean_sessions": len(research_days),
            "holdout": [holdout_start, holdout_end],
            "holdout_clean_sessions": len(holdout_days),
        },
        "holdout_overlap_checks": {
            "vs_prior_win_intraday": ov_vs_prior_intraday,
            "vs_prior_b3_daily": ov_vs_prior_daily,
            "research_vs_holdout": ov_research_vs_holdout,
        },
        "prior_win_trials": prior_win_trials,
        "prior_win_sharpes_count": len(prior_win_sharpes),
        "variants": variants_report,
        "holdout_evaluation": holdout_evaluation,
        "ledger_db_path": str(CAMPAIGN_DB_DIR / "prumo.sqlite3"),
        "ledger_chain_verification": ledger_chain,
        "ledger_counts_summary": {k: v for k, v in counts_summary.items() if k != "sharpe_history_all_models"},
        "hardware_budget": {
            "rss_mb_start": mem_start["rss_mb"],
            "rss_mb_end": mem_end["rss_mb"],
            "max_ram_gb": mem_end["max_ram_gb"],
        },
    }

    REPORT_PATH.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({
        "hypothesis_id": HYPOTHESIS_ID,
        "raw_file": RAW_FILE.name,
        "sha256": raw_sha256,
        "raw_range": [all_days[0], all_days[-1]],
        "research_window": [research_start, research_end, len(research_days)],
        "holdout_window": [holdout_start, holdout_end, len(holdout_days)],
        "holdout_overlaps": {
            "vs_intraday": ov_vs_prior_intraday["overlaps"],
            "vs_daily": ov_vs_prior_daily["overlaps"],
            "vs_research": ov_research_vs_holdout["overlaps"],
        },
        "variants_summary": [
            {
                "K": v["k_points"],
                "trades": v["trades_count"],
                "win_rate": v["win_rate"],
                "gross_brl": v["gross_pnl_brl"],
                "fees_brl": v["total_fees_brl"],
                "net_base_brl": v["net_pnl_brl"],
                "net_adv_25pct_brl": v["stress_scenarios"]["adverso"]["net_pnl_brl"],
                "net_sev_2x_brl": v["stress_scenarios"]["severo"]["net_pnl_brl"],
                "dsr": v["dsr"]["dsr"],
                "pbo": v["pbo"]["pbo"],
                "cpcv_pos": v["cpcv"]["positive_path_rate"],
                "perm_p": v["block_permutation"]["p_value"],
                "verdict": v["ledger_verdict"],
                "passed_research": v["passed_all_research_gates"],
            }
            for v in variants_report
        ],
        "holdout_evaluated": holdout_evaluation["evaluated"],
        "ledger_chain_valid": ledger_chain["valid"],
        "orders_enabled": False,
        "final_decision": "AGUARDAR",
    }, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
