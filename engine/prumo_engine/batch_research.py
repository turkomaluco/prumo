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

from .ai import ai_status, run_read_only_review
from .execution_model import load_contract_specs, run_unified_backtest
from .forward_journal import backup_database
from .storage import batch_db_session, data_dir, flush_batch_db, get_state, record_event, set_state
from .validation import full_validation_suite

CHECKPOINT_KEY = "batch_research_checkpoint_v1"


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
            try:
                o = float((lowered.get("open") or lowered.get("abertura") or "").replace(",", "."))
                h = float((lowered.get("high") or lowered.get("maxima") or "").replace(",", "."))
                low_v = float((lowered.get("low") or lowered.get("minima") or "").replace(",", "."))
                c = float((lowered.get("close") or lowered.get("fechamento") or "").replace(",", "."))
                vol = float((lowered.get("volume") or "0").replace(",", "."))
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
    if len(bars) < 30:
        raise ValueError(f"CSV possui apenas {len(bars)} barras válidas (mínimo 30)")
    return bars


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


def run_research_cycle(
    bars: list[dict[str, Any]],
    symbol: str = "WIN",
    config_dir: Path | None = None,
    window_bars: int = 500,
    step_bars: int = 250,
    max_windows: int | None = None,
    use_ai_audit: bool = False,
) -> dict[str, Any]:
    """Executa ciclo de pesquisa por janelas deslizantes com checkpoint persistente."""
    specs = load_contract_specs(config_dir)
    spec = specs[symbol.upper()]
    with batch_db_session():
        ckpt = get_state(CHECKPOINT_KEY) or {"next_offset": 0, "completed_windows": 0, "all_returns": []}
        offset = int(ckpt.get("next_offset", 0))
        all_returns: list[float] = list(ckpt.get("all_returns", []))
        completed = int(ckpt.get("completed_windows", 0))

        processed_now = 0
        window_summaries: list[dict[str, Any]] = []

        while offset + window_bars <= len(bars):
            if max_windows is not None and processed_now >= max_windows:
                break
            chunk = bars[offset : offset + window_bars]
            signals = generate_baseline_signals(chunk)
            bt = run_unified_backtest(
                bars=chunk,
                signals=signals,
                symbol=spec.symbol,
                spec_overrides={
                    "per_contract_fee": spec.per_contract_fee,
                    "margin_per_contract": spec.margin_per_contract,
                    "validated": spec.validated,
                },
                units=1,
            )
            all_returns.extend(bt["returns"])
            completed += 1
            processed_now += 1
            offset += max(1, step_bars)

            window_summaries.append({
                "window_index": completed,
                "trades": bt["trades_count"],
                "win_rate": bt["win_rate"],
                "net_pnl": bt["net_pnl"],
                "max_dd_pct": bt["max_drawdown_pct"],
            })
            set_state(CHECKPOINT_KEY, {
                "next_offset": offset,
                "completed_windows": completed,
                "all_returns": all_returns[-5000:],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })

        validation_report: dict[str, Any] | None = None
        if len(all_returns) >= 10:
            validation_report = full_validation_suite(all_returns[-2000:], n_trials=4)

        ai_review: dict[str, Any] | None = None
        if use_ai_audit and ai_status()["enabled"] and validation_report is not None:
            ai_review = run_read_only_review({
                "symbol": spec.symbol,
                "costs_validated": spec.validated,
                "completed_windows": completed,
                "validation": validation_report,
                "recent_windows": window_summaries[-5:],
            })

        report = {
            "symbol": spec.symbol,
            "costs_validated": spec.validated,
            "completed_windows_total": completed,
            "windows_processed_now": processed_now,
            "next_offset": offset,
            "total_bars": len(bars),
            "finished_dataset": (offset + window_bars > len(bars)),
            "validation": validation_report,
            "ai_review": ai_review,
            "orders_enabled": False,
        }
        record_event("batch_research_cycle", {
            "symbol": spec.symbol,
            "windows_processed_now": processed_now,
            "completed_windows_total": completed,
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
                set_state(CHECKPOINT_KEY, {"next_offset": 0, "completed_windows": last_report["completed_windows_total"], "all_returns": []})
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


if __name__ == "__main__":
    main()
