"""Runner contínuo de pesquisa histórica e auditoria (Cloud VM ou Local).

- Lê CSVs intradiários de WIN/WDO em lotes, mantendo checkpoint atômico em SQLite
  (retoma exatamente de onde parou se a VM reiniciar).
- Executa backtest unificado (execution_model) + validação pesada (CPCV, PBO, PSR, DSR, MinTRL).
- Opcionalmente aciona `run_read_only_review` (Gemini via LiteLLM) ao final de cada ciclo
  para produzir parecer crítico de regimes e drift — nunca altera parâmetros ou envia ordens.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import broker_costs, holdout_guard, research_ledger
from .ai import ai_status, run_read_only_review
from .execution_model import load_contract_specs, run_unified_backtest
from .forward_journal import backup_database
from .storage import batch_db_session, data_dir, flush_batch_db, get_state, record_event, set_state
from .validation import full_validation_suite

CHECKPOINT_KEY = "batch_research_checkpoint_v1"


def _parse_bar_sort_key(ts_raw: str) -> tuple[int, Any]:
    """Gera chave cronológica comparável para ordenação estável de barras."""
    ts = (ts_raw or "").strip()
    if not ts:
        return (2, "")
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return (0, dt)
    except ValueError:
        return (1, ts)


def load_ohlcv_csv(csv_path: Path) -> list[dict[str, Any]]:
    """Carrega CSV OHLCV (colunas: timestamp/datetime/date, open, high, low, close, volume?)."""
    if not csv_path.is_file():
        raise FileNotFoundError(f"CSV histórico não encontrado: {csv_path}")
    bars: list[dict[str, Any]] = []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as fh:
        sample = fh.read(2048)
        fh.seek(0)
        delimiter = ";" if sample.count(";") > sample.count(",") else ","
        reader = csv.DictReader(fh, delimiter=delimiter)
        for row in reader:
            lowered = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            ts = lowered.get("timestamp") or lowered.get("datetime") or lowered.get("date") or lowered.get("data")
            raw_c = (lowered.get("close") or lowered.get("fechamento") or "").strip().replace(",", ".")
            raw_o = (lowered.get("open") or lowered.get("abertura") or "").strip().replace(",", ".")
            raw_h = (lowered.get("high") or lowered.get("maxima") or "").strip().replace(",", ".")
            raw_l = (lowered.get("low") or lowered.get("minima") or "").strip().replace(",", ".")
            raw_vol = (lowered.get("volume") or "0").strip().replace(",", ".")
            if not raw_c:
                continue
            try:
                c = float(raw_c)
                o = float(raw_o) if raw_o else c
                h = float(raw_h) if raw_h else c
                low_v = float(raw_l) if raw_l else c
                vol = float(raw_vol) if raw_vol else 0.0
            except ValueError:
                continue
            if not (math.isfinite(o) and math.isfinite(h) and math.isfinite(low_v) and math.isfinite(c)) or c <= 0:
                continue
            vol_pct = round(((h - low_v) / c) * 100.0, 6)
            bars.append({
                "timestamp": ts or "",
                "open": o,
                "high": h,
                "low": low_v,
                "close": c,
                "volume": vol,
                "volatility_pct": vol_pct,
            })

    bars.sort(key=lambda b: _parse_bar_sort_key(str(b.get("timestamp", ""))))
    deduped: list[dict[str, Any]] = []
    seen_keys: set[tuple[int, Any]] = set()
    for bar in bars:
        ts_str = str(bar.get("timestamp", "")).strip()
        if ts_str:
            key = _parse_bar_sort_key(ts_str)
            if key in seen_keys:
                deduped[-1] = bar
                continue
            seen_keys.add(key)
        deduped.append(bar)

    if len(deduped) < 30:
        raise ValueError(f"CSV possui apenas {len(deduped)} barras válidas (mínimo 30)")
    return deduped


def generate_baseline_signals(bars: list[dict[str, Any]], atr_stop_mult: float = 1.8, payoff_r: float = 2.0) -> list[dict[str, Any]]:
    """Gera sinais determinísticos causais (pullback de tendência SMA20) sem look-ahead."""
    signals: list[dict[str, Any]] = []
    if len(bars) < 25:
        return signals
    closes = [b["close"] for b in bars]
    trs = [max(bars[i]["high"] - bars[i]["low"], abs(bars[i]["high"] - closes[i - 1]), abs(bars[i]["low"] - closes[i - 1])) for i in range(1, len(bars))]
    for i in range(21, len(bars) - 1):
        sma20 = sum(closes[i - 20 : i]) / 20.0
        prev_sma = sum(closes[i - 21 : i - 1]) / 20.0
        atr = max(1e-6, sum(trs[i - 14 : i]) / 14.0)
        c_prev, c_cur = closes[i - 1], closes[i]
        if sma20 > prev_sma and c_prev <= sma20 and c_cur > sma20:
            stop = c_cur - atr_stop_mult * atr
            target = c_cur + (atr_stop_mult * payoff_r) * atr
            signals.append({"bar_index": i, "side": "compra", "stop_price": stop, "target_price": target})
        elif sma20 < prev_sma and c_prev >= sma20 and c_cur < sma20:
            stop = c_cur + atr_stop_mult * atr
            target = c_cur - (atr_stop_mult * payoff_r) * atr
            signals.append({"bar_index": i, "side": "venda", "stop_price": stop, "target_price": target})
    return signals


BASELINE_CANDIDATE_GRID: tuple[tuple[str, float, float], ...] = (
    ("WIN_BASE_18_20", 1.8, 2.0),
    ("WIN_CONSERV_15_15", 1.5, 1.5),
    ("WIN_TREND_20_25", 2.0, 2.5),
    ("WIN_TIGHT_12_18", 1.2, 1.8),
)


def _build_returns_matrix(candidate_series: dict[str, list[float]], max_rows: int = 2000) -> list[list[float]]:
    """Monta matriz T x M alinhada das séries de retornos dos candidatos testados."""
    keys = [k for k, vals in candidate_series.items() if vals]
    if len(keys) < 2:
        return []
    t_len = min(max_rows, min(len(candidate_series[k]) for k in keys))
    if t_len < 12:
        return []
    sliced = {k: candidate_series[k][-t_len:] for k in keys}
    return [[float(sliced[k][row_idx]) for k in keys] for row_idx in range(t_len)]


def run_research_cycle(
    bars: list[dict[str, Any]],
    symbol: str = "WIN",
    config_dir: Path | None = None,
    window_bars: int = 500,
    step_bars: int = 250,
    max_windows: int | None = None,
    use_ai_audit: bool = False,
    campaigns_root: Path | None = None,
    include_global_ledger: bool = False,
    signal_family: str = "baseline_sma20_pullback",
    max_iterations_per_family: int | None = None,
    boundary_profile: str = "default",
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    holdout_policy_path: Path | None = None,
    holdout_audit_log_path: Path | None = None,
    broker_id: str | None = None,
) -> dict[str, Any]:
    """Executa ciclo de pesquisa por janelas deslizantes com calibração sem vazamento,
    consolidação global de N/Sharpes para o DSR e guarda formal de Holdout/Embargo."""
    eff_cfg_dir = config_dir if config_dir is not None else (Path(__file__).resolve().parents[2] / "config")
    specs = load_contract_specs(eff_cfg_dir)
    sym_key = symbol.upper()
    if sym_key not in specs:
        raise ValueError(f"Contrato não suportado: {symbol}")
    spec = specs[sym_key]

    eff_fee = float(spec.per_contract_fee)
    eff_margin = float(spec.margin_per_contract)
    eff_validated = bool(spec.validated)
    if broker_id is not None:
        brk_cost = broker_costs.resolve_broker_costs(eff_cfg_dir, symbol=sym_key, broker_id=broker_id)
        eff_fee = float(brk_cost["per_contract_fee"])
        eff_margin = float(brk_cost["margin_per_contract"])
        eff_validated = bool(spec.validated) and bool(brk_cost["validated"])

    if not eff_validated:
        broker_note = f" / broker={broker_id}" if broker_id else ""
        raise ValueError(
            f"Perfil de custos nao validado para {spec.symbol}{broker_note} "
            "(fail-closed: require_validated_costs=True)"
        )

    # Trava técnica de Holdout e Embargo antes de processar qualquer barra
    bar_days = sorted({
        str(b.get("session_date") or str(b.get("timestamp", ""))[:10])[:10]
        for b in bars
        if str(b.get("session_date") or b.get("timestamp") or "").strip()
    })
    holdout_guard_res: dict[str, Any] | None = None
    if bar_days:
        holdout_guard_res = holdout_guard.enforce_holdout_read_guard(
            bar_days[0],
            bar_days[-1],
            context=f"batch_research.run_research_cycle:{sym_key}",
            allow_sealed_holdout_once=allow_sealed_holdout_once,
            holdout_audit_reason=holdout_audit_reason,
            boundary_profile=boundary_profile,
            enforce_embargo=True,
            policy_path=holdout_policy_path,
            audit_log_path=holdout_audit_log_path,
        )

    global_ledger_summary: dict[str, Any] | None = None
    family_budget: dict[str, Any] | None = None
    if campaigns_root is not None or include_global_ledger:
        eff_root = campaigns_root if campaigns_root is not None else research_ledger.default_campaigns_root()
        eff_cap = int(max_iterations_per_family or research_ledger.DEFAULT_MAX_ITERATIONS_PER_FAMILY)
        global_ledger_summary = research_ledger.consolidate_global_trial_ledger(
            symbol=sym_key,
            campaigns_root=eff_root,
            include_active_db=True,
            max_iterations_per_family=eff_cap,
        )
        if max_iterations_per_family is not None:
            family_budget = research_ledger.evaluate_family_iteration_budget(
                signal_family,
                symbol=sym_key,
                max_iterations_per_family=eff_cap,
                planned_variants=len(BASELINE_CANDIDATE_GRID),
                campaigns_root=eff_root,
                include_active_db=True,
            )

    with batch_db_session():
        ckpt = get_state(CHECKPOINT_KEY) or {
            "next_offset": 0,
            "completed_windows": 0,
            "all_returns": [],
            "candidate_returns": {},
        }
        offset = int(ckpt.get("next_offset", 0))
        all_returns: list[float] = list(ckpt.get("all_returns", []))
        raw_cand = ckpt.get("candidate_returns") or {}
        candidate_returns: dict[str, list[float]] = {
            name: list(raw_cand.get(name, []))
            for name, _, _ in BASELINE_CANDIDATE_GRID
        }
        completed = int(ckpt.get("completed_windows", 0))

        processed_now = 0
        window_summaries: list[dict[str, Any]] = []

        while offset + window_bars <= len(bars):
            if max_windows is not None and processed_now >= max_windows:
                break
            chunk = bars[offset : offset + window_bars]
            primary_bt: dict[str, Any] | None = None
            for cand_idx, (cand_name, atr_mult, payoff_r) in enumerate(BASELINE_CANDIDATE_GRID):
                signals = generate_baseline_signals(chunk, atr_stop_mult=atr_mult, payoff_r=payoff_r)
                bt = run_unified_backtest(
                    bars=chunk,
                    signals=signals,
                    symbol=spec.symbol,
                    spec_overrides={
                        "per_contract_fee": eff_fee,
                        "margin_per_contract": eff_margin,
                        "validated": eff_validated,
                    },
                    units=1,
                    require_validated_costs=True,
                    broker_id=broker_id,
                    config_dir=eff_cfg_dir,
                )
                candidate_returns[cand_name].extend(bt["returns"])
                if cand_idx == 0:
                    primary_bt = bt
                    all_returns.extend(bt["returns"])

            assert primary_bt is not None
            completed += 1
            processed_now += 1
            offset += max(1, step_bars)

            window_summaries.append({
                "window_index": completed,
                "trades": primary_bt["trades_count"],
                "win_rate": primary_bt["win_rate"],
                "net_pnl": primary_bt["net_pnl"],
                "max_dd_pct": primary_bt["max_drawdown_pct"],
            })
            set_state(CHECKPOINT_KEY, {
                "next_offset": offset,
                "completed_windows": completed,
                "all_returns": all_returns[-5000:],
                "candidate_returns": {k: v[-2500:] for k, v in candidate_returns.items()},
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })

        validation_report: dict[str, Any] | None = None
        local_trials = max(len(BASELINE_CANDIDATE_GRID), completed)
        global_prior_n = int(global_ledger_summary["global_n_trials"]) if global_ledger_summary is not None else 0
        global_sharpes = list(global_ledger_summary["sharpe_history"]) if global_ledger_summary is not None else None
        effective_trials = max(local_trials, global_prior_n + len(BASELINE_CANDIDATE_GRID)) if global_ledger_summary is not None else local_trials
        returns_matrix = _build_returns_matrix(candidate_returns, max_rows=2000)
        if len(all_returns) >= 10:
            neighbor_nets = [sum(candidate_returns[name]) for name, _, _ in BASELINE_CANDIDATE_GRID]
            # Avalia estresse conservador de +25% sobre o custo médio observado para alimentar a suíte v3.1
            est_cost_drag = (float(eff_fee) * 2.0 + float(spec.tick_size) * float(spec.point_value)) / 10_000.0
            stressed_returns_sum = sum(r - 0.25 * est_cost_drag for r in all_returns[-2000:])
            validation_report = full_validation_suite(
                all_returns[-2000:],
                n_trials=effective_trials,
                global_n_trials=effective_trials if global_ledger_summary is not None else None,
                returns_matrix=returns_matrix if returns_matrix else None,
                trial_sharpes_history=global_sharpes,
                neighbor_net_pnls=neighbor_nets,
                cost_stress_25pct_profitable=bool(stressed_returns_sum > 0.0),
                family_iteration_budget=family_budget,
            )
            if not eff_validated:
                validation_report["approved"] = False
                blocker = f"Custos específicos do contrato {spec.symbol} não validados (fail-closed)"
                if blocker not in validation_report["blockers"]:
                    validation_report["blockers"].append(blocker)

        ai_review: dict[str, Any] | None = None
        if use_ai_audit and ai_status()["enabled"] and validation_report is not None:
            ai_review = run_read_only_review({
                "symbol": spec.symbol,
                "costs_validated": eff_validated,
                "completed_windows": completed,
                "effective_trials": effective_trials,
                "validation": validation_report,
                "recent_windows": window_summaries[-5:],
            })

        overlapping_windows = step_bars < window_bars
        report = {
            "symbol": spec.symbol,
            "costs_validated": eff_validated,
            "completed_windows_total": completed,
            "windows_processed_now": processed_now,
            "effective_trials": effective_trials,
            "global_ledger_summary": (
                {
                    "global_n_trials_before": global_ledger_summary["global_n_trials"],
                    "sharpe_history_count": global_ledger_summary["sharpe_history_count"],
                    "databases_count": global_ledger_summary["databases_count"],
                    "consolidation_sha256": global_ledger_summary["consolidation_sha256"],
                }
                if global_ledger_summary is not None
                else None
            ),
            "family_iteration_budget": family_budget,
            "holdout_guard": holdout_guard_res,
            "overlapping_windows": overlapping_windows,
            "returns_matrix_shape": [len(returns_matrix), len(returns_matrix[0])] if returns_matrix else [0, 0],
            "next_offset": offset,
            "total_bars": len(bars),
            "finished_dataset": (offset + window_bars > len(bars)),
            "validation": validation_report,
            "ai_review": ai_review,
            "decision": "AGUARDAR",
            "orders_enabled": False,
        }
        record_event("batch_research_cycle", {
            "symbol": spec.symbol,
            "windows_processed_now": processed_now,
            "completed_windows_total": completed,
            "effective_trials": effective_trials,
            "approved": validation_report["approved"] if validation_report else False,
        })
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Prumo Continuous Batch Research Runner")
    parser.add_argument("--csv", required=True, help="Caminho para CSV OHLCV intradiário (WIN ou WDO)")
    parser.add_argument("--symbol", default="WIN", choices=["WIN", "WDO"])
    parser.add_argument("--hours", type=float, default=72.0, help="Duração máxima em horas (padrão 72h)")
    parser.add_argument("--window-bars", type=int, default=500)
    parser.add_argument("--step-bars", type=int, default=250)
    parser.add_argument("--sleep-seconds", type=float, default=30.0)
    parser.add_argument("--ai-audit", action="store_true", help="Executa auditoria read-only via Gemini ao final")
    args = parser.parse_args()

    csv_path = Path(args.csv)
    bars = load_ohlcv_csv(csv_path)
    deadline = time.monotonic() + max(0.01, args.hours) * 3600.0
    out_dir = data_dir() / "research-reports"
    out_dir.mkdir(parents=True, exist_ok=True)

    last_report: dict[str, Any] = {}
    cycle_count = 0
    with batch_db_session():
        while time.monotonic() < deadline:
            last_report = run_research_cycle(
                bars=bars,
                symbol=args.symbol,
                window_bars=args.window_bars,
                step_bars=args.step_bars,
                max_windows=20,
                use_ai_audit=False,
            )
            cycle_count += 1
            if last_report["finished_dataset"]:
                # Reinicia varredura a partir do início após backup consistente (limitado por intervalo em lote)
                flush_batch_db()
                backup_database(min_interval_sec=30.0)
                set_state(
                    CHECKPOINT_KEY,
                    {
                        "next_offset": 0,
                        "completed_windows": last_report["completed_windows_total"],
                        "all_returns": [],
                        "candidate_returns": {},
                    },
                )
            if cycle_count % 50 == 0:
                flush_batch_db()
                backup_database(min_interval_sec=30.0)
            if time.monotonic() + args.sleep_seconds >= deadline:
                break
            time.sleep(args.sleep_seconds)
        if last_report is not None:
            flush_batch_db()
            backup_database(min_interval_sec=0.0)

    if args.ai_audit:
        last_report = run_research_cycle(
            bars=bars,
            symbol=args.symbol,
            window_bars=args.window_bars,
            step_bars=args.step_bars,
            max_windows=1,
            use_ai_audit=True,
        )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = out_dir / f"research-{args.symbol}-{stamp}.json"
    report_path.write_text(json.dumps(last_report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Relatório gravado em: {report_path}")


# === WIN INTRADAY VALIDATED STRATEGY ===
def _ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for val in values[1:]:
        out.append(alpha * float(val) + (1.0 - alpha) * out[-1])
    return out


def _in_hhmm_window(timestamp: str, start_hhmm: str, end_hhmm: str) -> bool:
    if len(timestamp) < 16:
        return True
    hhmm = timestamp[11:16]
    return start_hhmm <= hhmm <= end_hhmm


def normalize_bar_volatility_pct(
    open_price: float,
    high_price: float,
    low_price: float,
    close_price: float,
    *,
    is_aggregated: bool = False,
    tick_size: float = 5.0,
    max_pct: float = 0.25,
) -> float:
    ref = max(abs(close_price), abs(open_price), 1e-9)
    raw_range = max(0.0, high_price - low_price)
    if is_aggregated:
        effective_span = min(raw_range * 0.15, max(tick_size, abs(close_price - open_price)))
    else:
        effective_span = min(raw_range, max(tick_size, abs(close_price - open_price)))
    pct = (effective_span / ref) * 100.0
    return round(min(max_pct, max(0.0, pct)), 6)


def resample_ohlcv_bars(bars: list[dict], factor: int) -> list[dict]:
    if factor <= 1:
        return [
            {
                **bar,
                "volatility_pct": normalize_bar_volatility_pct(
                    float(bar["open"]),
                    float(bar["high"]),
                    float(bar["low"]),
                    float(bar["close"]),
                    is_aggregated=False,
                ),
            }
            for bar in bars
        ]
    resampled: list[dict] = []
    for idx in range(0, len(bars) - factor + 1, factor):
        chunk = bars[idx : idx + factor]
        o = float(chunk[0]["open"])
        c = float(chunk[-1]["close"])
        h = max(float(b["high"]) for b in chunk)
        l = min(float(b["low"]) for b in chunk)
        vol = sum(float(b.get("volume", 0.0) or 0.0) for b in chunk)
        resampled.append(
            {
                "timestamp": str(chunk[-1]["timestamp"]),
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": vol,
                "volatility_pct": normalize_bar_volatility_pct(o, h, l, c, is_aggregated=True),
            }
        )
    return resampled


def _signals_tarde_meanrev_5m(
    bars5: list[dict],
    *,
    z_thresh: float = 2.2,
    stop_atr: float = 1.5,
    payoff_r: float = 1.5,
    stop_cap_pts: float = 250.0,
    start_hhmm: str = "13:00",
    end_hhmm: str = "16:15",
) -> list[dict]:
    if len(bars5) < 27:
        return []
    closes = [float(b["close"]) for b in bars5]
    trs = [
        max(
            float(bars5[i]["high"]) - float(bars5[i]["low"]),
            abs(float(bars5[i]["high"]) - closes[i - 1]),
            abs(float(bars5[i]["low"]) - closes[i - 1]),
        )
        for i in range(1, len(bars5))
    ]
    signals: list[dict] = []
    for i in range(25, len(bars5) - 1):
        ts = str(bars5[i]["timestamp"])
        if not _in_hhmm_window(ts, start_hhmm, end_hhmm):
            continue
        window = closes[i - 20 : i]
        sma = sum(window) / 20.0
        std = (sum((x - sma) ** 2 for x in window) / 20.0) ** 0.5
        atr = max(1e-6, sum(trs[i - 14 : i]) / 14.0)
        if std <= 0.0:
            continue
        z = (closes[i] - sma) / std
        risk_pts = min(stop_atr * atr, stop_cap_pts)
        reward_pts = risk_pts * payoff_r
        o = float(bars5[i]["open"])
        h = float(bars5[i]["high"])
        l = float(bars5[i]["low"])
        c = closes[i]
        bar_rng = h - l
        if z <= -z_thresh and c > o and (c - o) >= 0.3 * bar_rng:
            signals.append(
                {
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "compra",
                    "stop_price": c - risk_pts,
                    "target_price": c + reward_pts,
                    "source": "win_5m_tarde_meanrev",
                }
            )
        elif z >= z_thresh and c < o and (o - c) >= 0.3 * bar_rng:
            signals.append(
                {
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "venda",
                    "stop_price": c + risk_pts,
                    "target_price": c - reward_pts,
                    "source": "win_5m_tarde_meanrev",
                }
            )
    return signals


def _signals_manha_pullback_15m(
    bars15: list[dict],
    *,
    stop_atr: float = 1.5,
    payoff_r: float = 1.5,
    stop_cap_pts: float = 250.0,
    slope_thresh: float = 0.8,
    start_hhmm: str = "09:30",
    end_hhmm: str = "12:00",
) -> list[dict]:
    if len(bars15) < 42:
        return []
    closes = [float(b["close"]) for b in bars15]
    ema_fast = _ema_series(closes, 9)
    ema_slow = _ema_series(closes, 34)
    trs = [
        max(
            float(bars15[i]["high"]) - float(bars15[i]["low"]),
            abs(float(bars15[i]["high"]) - closes[i - 1]),
            abs(float(bars15[i]["low"]) - closes[i - 1]),
        )
        for i in range(1, len(bars15))
    ]
    signals: list[dict] = []
    for i in range(40, len(bars15) - 1):
        ts = str(bars15[i]["timestamp"])
        if not _in_hhmm_window(ts, start_hhmm, end_hhmm):
            continue
        atr = max(1e-6, sum(trs[i - 14 : i]) / 14.0)
        slope = (ema_slow[i] - ema_slow[i - 6]) / atr
        risk_pts = min(stop_atr * atr, stop_cap_pts)
        reward_pts = risk_pts * payoff_r
        o = float(bars15[i]["open"])
        c = closes[i]
        if (
            ema_fast[i] > ema_slow[i]
            and slope > slope_thresh
            and closes[i - 1] <= ema_fast[i - 1]
            and c > ema_fast[i]
            and c > o
        ):
            signals.append(
                {
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "compra",
                    "stop_price": c - risk_pts,
                    "target_price": c + reward_pts,
                    "source": "win_15m_manha_pullback",
                }
            )
        elif (
            ema_fast[i] < ema_slow[i]
            and slope < -slope_thresh
            and closes[i - 1] >= ema_fast[i - 1]
            and c < ema_fast[i]
            and c < o
        ):
            signals.append(
                {
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "venda",
                    "stop_price": c + risk_pts,
                    "target_price": c - reward_pts,
                    "source": "win_15m_manha_pullback",
                }
            )
    return signals


def apply_intraday_risk_guards(
    trades: list[dict],
    *,
    daily_max_loss_brl: float = 75.0,
    initial_capital: float = 1000.0,
    allow_overlap: bool = False,
    allow_overnight: bool = False,
) -> dict:
    ordered = sorted(trades, key=lambda item: str(item.get("entry_time", "")))
    filtered: list[dict] = []
    last_exit = ""
    for trade in ordered:
        entry_ts = str(trade.get("entry_time", ""))
        exit_ts = str(trade.get("exit_time", ""))
        if not allow_overnight and entry_ts[:10] != exit_ts[:10]:
            continue
        if not allow_overlap and last_exit and entry_ts < last_exit:
            continue
        filtered.append(trade)
        if exit_ts:
            last_exit = exit_ts

    by_day: dict[str, list[dict]] = {}
    for trade in filtered:
        day = str(trade.get("entry_time", ""))[:10] or "unknown"
        by_day.setdefault(day, []).append(trade)

    kept: list[dict] = []
    for day in sorted(by_day.keys()):
        day_pnl = 0.0
        for trade in by_day[day]:
            if day_pnl <= -abs(daily_max_loss_brl):
                break
            kept.append(trade)
            day_pnl += float(trade.get("net_pnl", 0.0))

    equity = float(initial_capital)
    peak = equity
    max_dd = 0.0
    for trade in kept:
        equity += float(trade.get("net_pnl", 0.0))
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)

    return {
        "trades": kept,
        "trades_count": len(kept),
        "net_pnl": round(equity - float(initial_capital), 2),
        "final_equity": round(equity, 2),
        "max_drawdown_brl": round(max_dd, 2),
        "orders_enabled": False,
    }


def generate_win_intraday_signals(
    bars_1m: list[dict],
    *,
    stop_cap_pts: float = 250.0,
    payoff_r: float = 1.5,
    z_thresh: float = 2.2,
    slope_thresh: float = 0.8,
) -> dict[str, list[dict]]:
    bars5 = resample_ohlcv_bars(bars_1m, 5)
    bars15 = resample_ohlcv_bars(bars_1m, 15)
    return {
        "bars_5m": bars5,
        "bars_15m": bars15,
        "signals_5m_tarde": _signals_tarde_meanrev_5m(
            bars5,
            z_thresh=z_thresh,
            stop_atr=1.5,
            payoff_r=payoff_r,
            stop_cap_pts=stop_cap_pts,
            start_hhmm="13:00",
            end_hhmm="16:15",
        ),
        "signals_15m_manha": _signals_manha_pullback_15m(
            bars15,
            stop_atr=1.5,
            payoff_r=payoff_r,
            stop_cap_pts=stop_cap_pts,
            slope_thresh=slope_thresh,
            start_hhmm="09:30",
            end_hhmm="12:00",
        ),
    }

def generate_orb15_vwap_signals(
    bars_5m: list[dict[str, Any]],
    *,
    cutoff_hhmm: int = 1200,
    payoff_r: float = 3.0,
    vol_mult: float = 1.2,
    min_rng_pct: float = 0.0015,
    max_rng_pct: float = 0.0080,
    min_stop_pts: float = 15.0,
) -> list[dict[str, Any]]:
    """Gera sinais ORB15 + VWAP + Volume + BE1R (candidato CUT1200_R30_V12_MAX08) sobre barras de 5 min."""
    signals: list[dict[str, Any]] = []
    if not bars_5m:
        return signals

    cur_day = None
    orb_high = orb_low = 0.0
    orb_valid = False
    risk_pts = 0.0
    cum_pv = cum_v = 0.0
    trades_today = 0

    for i, b in enumerate(bars_5m):
        ts = str(b.get("timestamp", ""))
        day = ts[:10]
        hhmm_str = ts[11:16] if len(ts) >= 16 else "00:00"
        try:
            hhmm = int(hhmm_str.replace(":", ""))
        except ValueError:
            hhmm = 0

        if day != cur_day:
            cur_day = day
            orb_high = float(b["high"])
            orb_low = float(b["low"])
            orb_valid = False
            risk_pts = 0.0
            cum_pv = 0.0
            cum_v = 0.0
            trades_today = 0

        if 900 <= hhmm < 915:
            orb_high = max(orb_high, float(b["high"]))
            orb_low = min(orb_low, float(b["low"]))
        elif hhmm >= 915 and not orb_valid:
            orb_rng = orb_high - orb_low
            ref_px = float(b["open"])
            rng_pct = (orb_rng / ref_px) if ref_px > 0 else 0.0
            orb_valid = (orb_rng >= min_stop_pts) and (min_rng_pct <= rng_pct <= max_rng_pct)
            risk_pts = max(min_stop_pts, orb_rng)

        tp = (float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0
        vol = float(b.get("volume") or 0.0)
        eff_vol = vol if vol > 0.0 else 1.0
        cum_pv += tp * eff_vol
        cum_v += eff_vol
        vwap = cum_pv / cum_v

        if not orb_valid or trades_today >= 1 or not (915 <= hhmm <= cutoff_hhmm) or i < 5:
            continue

        prev_vols = [float(bars_5m[k].get("volume") or 0.0) for k in range(i - 5, i)]
        avg_vol = (sum(prev_vols) / len(prev_vols)) if prev_vols else 0.0
        if avg_vol > 0.0 and vol < avg_vol * vol_mult:
            continue

        close_px = float(b["close"])
        if close_px > orb_high and close_px > vwap:
            signals.append({
                "index": i,
                "timestamp": ts,
                "side": "BUY",
                "stop_pts": round(risk_pts, 2),
                "target_pts": round(risk_pts * payoff_r, 2),
                "breakeven_r": 1.0,
                "strategy": "ORB15_VWAP_VOL_BE1R",
                "candidate": "CUT1200_R30_V12_MAX08",
            })
            trades_today += 1
        elif close_px < orb_low and close_px < vwap:
            signals.append({
                "index": i,
                "timestamp": ts,
                "side": "SELL",
                "stop_pts": round(risk_pts, 2),
                "target_pts": round(risk_pts * payoff_r, 2),
                "breakeven_r": 1.0,
                "strategy": "ORB15_VWAP_VOL_BE1R",
                "candidate": "CUT1200_R30_V12_MAX08",
            })
            trades_today += 1

    return signals


if __name__ == "__main__":
    main()
