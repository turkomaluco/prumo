"""Mapa Empírico de Estágio 1 (Sinal Bruto vs. Fricção B3) em Parquet Limpo (`seed = 42`).

Cumpre a Seção 3 e o Estágio 1 do MANIFESTO PRUMO QUANT sem p-hacking de parâmetros:
Mede empiricamente sobre os pregões limpos no Parquet particionado (`data/parquet_store/`):
1. Distribuição de amplitude (ATR/range) e custo mínimo B3 (13,0 pts WIN / 1,23 pts WDO) por janela intradiária
   (`09:00-10:00`, `10:00-12:00`, `12:00-14:00`, `14:00-17:00`, `17:00-18:10`) e vencimento B3 (`NEAR_EXPIRY` vs `REGULAR_DAY`).
2. Autocorrelação serial (momentum vs. reversão) nos horizontes brutos `1m`, `5m`, `15m` e `60m` (com t-stat).
3. Correlação defasada causal `corr(WDO_ret_t, WIN_ret_{t+h})` nos horizontes `1m`, `5m`, `15m` e `60m` (com t-stat).
4. Razão Sinal-Bruto / Fricção Mínima B3 (evidencia objetivamente onde há ou não margem sobre custos reais).

Não otimiza estratégias e mantém permanentemente `decision = "AGUARDAR"` e `orders_enabled = False`.
"""
from __future__ import annotations

import json
import math
import os
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import b3_calendar, market_store

SEED = 42
WIN_FRICTION_PTS = 13.0   # Inter WIN validado: R$ 0,60 taxa + 2 ticks (10 pts = R$ 2,00) = R$ 2,60 = 13,0 pts
WDO_FRICTION_PTS = 1.23   # Inter WDO (fail-closed): R$ 2,30 taxa + 2 ticks (1,0 pt = R$ 10,00) = R$ 12,30 = 1,23 pts


def _git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return "unknown"


def _window_bucket(hhmm: str) -> str:
    if "09:00" <= hhmm < "10:00":
        return "01_OPEN_0900_1000"
    if "10:00" <= hhmm < "12:00":
        return "02_MORNING_1000_1200"
    if "12:00" <= hhmm < "14:00":
        return "03_LUNCH_1200_1400"
    if "14:00" <= hhmm < "17:00":
        return "04_US_OVERLAP_1400_1700"
    if "17:00" <= hhmm <= "18:30":
        return "05_CLOSE_1700_1830"
    return "06_OTHER"


def _pearson_with_t(xs: list[float], ys: list[float]) -> dict[str, Any]:
    n = min(len(xs), len(ys))
    if n < 30:
        return {"n": n, "r": None, "t_stat": None}
    mx = statistics.fmean(xs[:n])
    my = statistics.fmean(ys[:n])
    num = sum((x - mx) * (y - my) for x, y in zip(xs[:n], ys[:n]))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs[:n]))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys[:n]))
    if dx <= 1e-12 or dy <= 1e-12:
        return {"n": n, "r": 0.0, "t_stat": 0.0}
    r = max(-0.999999, min(0.999999, num / (dx * dy)))
    t_stat = r * math.sqrt((n - 2) / max(1e-12, 1.0 - r * r))
    return {"n": n, "r": round(r, 5), "t_stat": round(t_stat, 3)}


def _analyze_symbol(bars_1m: list[dict[str, Any]], symbol: str, friction_pts: float) -> dict[str, Any]:
    by_window: dict[str, list[float]] = {}
    by_expiry: dict[str, list[float]] = {"NEAR_EXPIRY": [], "REGULAR_DAY": []}
    for b in bars_1m:
        ts = str(b.get("timestamp", ""))
        hh = ts[11:16] if len(ts) >= 16 else ""
        day = ts[:10] if len(ts) >= 10 else ""
        rng = max(0.0, float(b["high"]) - float(b["low"]))
        by_window.setdefault(_window_bucket(hh), []).append(rng)
        if day:
            exp_key = "NEAR_EXPIRY" if b3_calendar.is_near_expiry(datetime.fromisoformat(day).date(), symbol=symbol) else "REGULAR_DAY"
            by_expiry[exp_key].append(rng)

    window_stats = {}
    for w, vals in sorted(by_window.items()):
        m = statistics.fmean(vals) if vals else 0.0
        window_stats[w] = {
            "bars": len(vals),
            "mean_1m_range_pts": round(m, 3),
            "range_to_friction_ratio": round(m / friction_pts, 3),
        }

    expiry_stats = {}
    for k, vals in by_expiry.items():
        m = statistics.fmean(vals) if vals else 0.0
        expiry_stats[k] = {
            "bars": len(vals),
            "mean_1m_range_pts": round(m, 3),
            "range_to_friction_ratio": round(m / friction_pts, 3),
        }

    # Autocorrelação intradia estritamente dentro do mesmo pregão em horizontes 1, 5, 15 e 60 min
    autocorr_by_horizon: dict[str, Any] = {}
    for h in (1, 5, 15, 60):
        xs: list[float] = []
        ys: list[float] = []
        for i in range(h, len(bars_1m) - h):
            d_prev = str(bars_1m[i - h]["timestamp"])[:10]
            d_cur = str(bars_1m[i]["timestamp"])[:10]
            d_fut = str(bars_1m[i + h]["timestamp"])[:10]
            if d_prev != d_cur or d_cur != d_fut:
                continue
            r_past = float(bars_1m[i]["close"]) - float(bars_1m[i - h]["close"])
            r_fut = float(bars_1m[i + h]["close"]) - float(bars_1m[i]["close"])
            xs.append(r_past)
            ys.append(r_fut)
        st = _pearson_with_t(xs, ys)
        # Retorno bruto médio condicionado a |r_past| >= 1.5 * friction_pts seguindo o sinal da correlação
        cond_sign = 1.0 if (st["r"] is not None and st["r"] >= 0) else -1.0
        cond_rets = [
            (cond_sign * (1.0 if x > 0 else -1.0)) * y
            for x, y in zip(xs, ys)
            if abs(x) >= 1.5 * friction_pts
        ]
        cond_mean = statistics.fmean(cond_rets) if cond_rets else 0.0
        autocorr_by_horizon[f"{h}m"] = {
            **st,
            "dominant_bias": "MOMENTUM" if (st["r"] or 0.0) >= 0 else "MEAN_REVERSION",
            "large_move_sample": len(cond_rets),
            "cond_gross_mean_pts": round(cond_mean, 3),
            "cond_gross_to_friction_ratio": round(cond_mean / friction_pts, 3),
        }

    return {
        "symbol": symbol,
        "clean_1m_bars": len(bars_1m),
        "min_round_turn_friction_pts": friction_pts,
        "by_intraday_window": window_stats,
        "by_b3_expiry": expiry_stats,
        "serial_autocorrelation_by_horizon": autocorr_by_horizon,
    }


def _cross_asset_lead_lag(win_1m: list[dict[str, Any]], wdo_1m: list[dict[str, Any]]) -> dict[str, Any]:
    wdo_by_ts = {str(b["timestamp"]): idx for idx, b in enumerate(wdo_1m)}
    out: dict[str, Any] = {}
    for h in (1, 5, 15, 60):
        xs: list[float] = []
        ys: list[float] = []
        for i in range(h, len(win_1m) - h):
            ts = str(win_1m[i]["timestamp"])
            j = wdo_by_ts.get(ts)
            if j is None or j < h:
                continue
            day = ts[:10]
            if str(win_1m[i + h]["timestamp"])[:10] != day or str(wdo_1m[j - h]["timestamp"])[:10] != day:
                continue
            wdo_past_pts = float(wdo_1m[j]["close"]) - float(wdo_1m[j - h]["close"])
            win_fut_pts = float(win_1m[i + h]["close"]) - float(win_1m[i]["close"])
            xs.append(wdo_past_pts)
            ys.append(win_fut_pts)
        st = _pearson_with_t(xs, ys)
        # Sinal econômico inverso: se WDO subiu >= 1.5 * WDO_FRICTION, quanto WIN caiu nos próximos h min?
        shock_win_rets = [
            (-1.0 if x > 0 else 1.0) * y
            for x, y in zip(xs, ys)
            if abs(x) >= 2.0 * WDO_FRICTION_PTS
        ]
        shock_mean = statistics.fmean(shock_win_rets) if shock_win_rets else 0.0
        out[f"{h}m"] = {
            **st,
            "wdo_shock_sample": len(shock_win_rets),
            "inverse_win_gross_mean_pts": round(shock_mean, 3),
            "gross_to_win_friction_ratio": round(shock_mean / WIN_FRICTION_PTS, 3),
        }
    return out


def main() -> int:
    os.environ["PYTHONHASHSEED"] = str(SEED)
    os.environ["PRUMO_SEED"] = str(SEED)

    pq_root = ROOT / "data" / "parquet_store"
    win_1m = market_store.query_clean_bars(pq_root, "WIN")
    wdo_1m = market_store.query_clean_bars(pq_root, "WDO")

    win_diag = _analyze_symbol(win_1m, "WIN", WIN_FRICTION_PTS)
    wdo_diag = _analyze_symbol(wdo_1m, "WDO", WDO_FRICTION_PTS)
    cross_diag = _cross_asset_lead_lag(win_1m, wdo_1m)

    report = {
        "audit_id": "stage1_signal_landscape_20261211_seed42",
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": SEED,
        "git_commit": _git_head(),
        "decision": "AGUARDAR",
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
        "win_landscape": win_diag,
        "wdo_landscape": wdo_diag,
        "cross_asset_wdo_to_win_lead_lag": cross_diag,
    }
    out_path = ROOT / "data" / "stage1_signal_landscape_20261211_seed42.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== MAPA EMPÍRICO ESTÁGIO 1 (OHLCV LIMPO PARQUET vs FRICÇÃO B3) ===")
    for sym, diag in (("WIN", win_diag), ("WDO", wdo_diag)):
        print(f"\n[{sym}] barras_1m={diag['clean_1m_bars']} | fricção_min={diag['min_round_turn_friction_pts']} pts")
        for h, st in diag["serial_autocorrelation_by_horizon"].items():
            print(
                f"  AutoCorr {h:>3}: r={st['r']} (t={st['t_stat']}) | {st['dominant_bias']} | "
                f"cond_gross={st['cond_gross_mean_pts']} pts ({st['cond_gross_to_friction_ratio']}x fricção)"
            )
    print("\n[CROSS WDO->WIN Lead-Lag]")
    for h, st in cross_diag.items():
        print(
            f"  Horizonte {h:>3}: r={st['r']} (t={st['t_stat']}) | n_choques={st['wdo_shock_sample']} | "
            f"WIN_bruto_inverso={st['inverse_win_gross_mean_pts']} pts ({st['gross_to_win_friction_ratio']}x fricção WIN)"
        )
    print(f"\nRelatório salvo em: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
