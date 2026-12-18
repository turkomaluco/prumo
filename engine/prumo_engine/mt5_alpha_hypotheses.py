"""Famílias Causais Pré-Registradas sobre Parquets Reais MT5 Rico-PRD (`WIN`, com `WDO` apenas exógeno).

Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1:
- 100% causal (barra `i` usa exclusivamente `0..i`; execução na abertura `i+1` via `execution_model`).
- Zero dependências pesadas (stdlib Python, memória O(N) para Celeron 6305 / 8 GB RAM).
- `WDO` nunca é operado (`costs_validated = False`); usado apenas como variável informativa exógena.
- `orders_enabled = False`, `entry_permitted = False`, estado padrão `AGUARDAR`.
"""
from __future__ import annotations

import math
import statistics
from typing import Any

from .execution_model import round_to_tick

WIN_TICK = 5.0


def _causal_atr(bars: list[dict[str, Any]], idx: int, window: int = 14) -> float:
    """ATR estritamente causal usando apenas barras `<= idx`."""
    start = max(1, idx - window + 1)
    trs: list[float] = []
    for k in range(start, idx + 1):
        hi = float(bars[k]["high"])
        lo = float(bars[k]["low"])
        prev_c = float(bars[k - 1]["close"])
        trs.append(max(hi - lo, abs(hi - prev_c), abs(lo - prev_c)))
    return (sum(trs) / len(trs)) if trs else max(WIN_TICK, float(bars[idx]["high"]) - float(bars[idx]["low"]))


def generate_win_wdo_cross_shock_signals(
    win_bars: list[dict[str, Any]],
    wdo_bars: list[dict[str, Any]],
    *,
    lookback: int = 20,
    shock_z_min: float = 2.0,
    rr_target: float = 1.5,
) -> list[dict[str, Any]]:
    """HYP-WIN-CROSS-001-v1 (Família D): transmissão causal de choques agudos do WDO$N -> WIN$N (M5).

    `win_bars` e `wdo_bars` devem estar sincronizados 1:1 por timestamp BRT via `align_mt5_bar_series`.
    WDO atua estritamente como preditor exógeno (zero operação em WDO).
    """
    n = min(len(win_bars), len(wdo_bars))
    lb = max(5, int(lookback))
    signals: list[dict[str, Any]] = []

    for i in range(lb, n):
        wb = win_bars[i]
        db = wdo_bars[i]
        if bool(wb.get("session_blocked", False)) or bool(wb.get("expiry_critical_window", False)):
            continue
        ts = str(wb.get("timestamp") or "")
        hhmm = ts[11:16] if len(ts) >= 16 else ""
        if not ("09:15" <= hhmm <= "16:45"):
            continue

        # Histórico estritamente passado do WDO: [i - lb : i]
        past_ranges = [
            float(wdo_bars[k]["high"]) - float(wdo_bars[k]["low"])
            for k in range(i - lb, i)
            if (float(wdo_bars[k]["high"]) - float(wdo_bars[k]["low"])) > 0.0
        ]
        if len(past_ranges) < max(5, lb // 2):
            continue
        wdo_range_med = statistics.median(past_ranges)
        if wdo_range_med <= 0.0:
            continue

        wdo_body = float(db["close"]) - float(db["open"])
        z_wdo = wdo_body / wdo_range_med
        if abs(z_wdo) < float(shock_z_min):
            continue

        atr = _causal_atr(win_bars, i, window=14)
        stop_dist = round_to_tick(min(350.0, max(100.0, 1.2 * atr)), WIN_TICK)
        target_dist = round_to_tick(stop_dist * float(rr_target), WIN_TICK)
        win_c = float(wb["close"])

        # Correlação estrutural inversa B3: choque de alta no dólar -> pressão vendedora no WIN (e vice-versa)
        if z_wdo >= float(shock_z_min):
            signals.append({
                "bar_index": i,
                "side": "venda",
                "stop_price": round_to_tick(win_c + stop_dist, WIN_TICK),
                "target_price": round_to_tick(win_c - target_dist, WIN_TICK),
                "hypothesis_id": "HYP-WIN-CROSS-001-v1",
                "signal_metrics": {"z_wdo": round(z_wdo, 4), "win_atr14": round(atr, 2)},
            })
        elif z_wdo <= -float(shock_z_min):
            signals.append({
                "bar_index": i,
                "side": "compra",
                "stop_price": round_to_tick(win_c - stop_dist, WIN_TICK),
                "target_price": round_to_tick(win_c + target_dist, WIN_TICK),
                "hypothesis_id": "HYP-WIN-CROSS-001-v1",
                "signal_metrics": {"z_wdo": round(z_wdo, 4), "win_atr14": round(atr, 2)},
            })
    return signals


def generate_win_calendar_basis_signals(
    front_bars: list[dict[str, Any]],
    next_bars: list[dict[str, Any]],
    *,
    lookback: int = 30,
    z_threshold: float = 1.8,
    rr_target: float = 1.5,
) -> list[dict[str, Any]]:
    """HYP-WIN-CALSPREAD-001-v1 (Família B/F): divergência causal de carry/basis `WING27 - WINZ26` (M5).

    `front_bars` (WINZ26) e `next_bars` (WING27) devem estar sincronizados 1:1 por timestamp BRT.
    """
    n = min(len(front_bars), len(next_bars))
    lb = max(10, int(lookback))
    basis = [float(next_bars[k]["close"]) - float(front_bars[k]["close"]) for k in range(n)]
    signals: list[dict[str, Any]] = []

    for i in range(lb, n):
        fb = front_bars[i]
        if bool(fb.get("session_blocked", False)) or bool(fb.get("expiry_critical_window", False)):
            continue
        ts = str(fb.get("timestamp") or "")
        hhmm = ts[11:16] if len(ts) >= 16 else ""
        if not ("09:30" <= hhmm <= "16:30"):
            continue

        hist = basis[i - lb : i]
        mean_b = sum(hist) / len(hist)
        var_b = sum((x - mean_b) ** 2 for x in hist) / max(1, len(hist) - 1)
        std_b = math.sqrt(var_b)
        if std_b < WIN_TICK:
            continue

        z_b = (basis[i] - mean_b) / std_b
        if abs(z_b) < float(z_threshold):
            continue

        atr = _causal_atr(front_bars, i, window=14)
        stop_dist = round_to_tick(min(350.0, max(100.0, 1.2 * atr)), WIN_TICK)
        target_dist = round_to_tick(stop_dist * float(rr_target), WIN_TICK)
        c = float(fb["close"])

        # Basis anormalmente alto (front barato vs next) -> compra front; anormalmente baixo -> venda front
        if z_b >= float(z_threshold):
            signals.append({
                "bar_index": i,
                "side": "compra",
                "stop_price": round_to_tick(c - stop_dist, WIN_TICK),
                "target_price": round_to_tick(c + target_dist, WIN_TICK),
                "hypothesis_id": "HYP-WIN-CALSPREAD-001-v1",
                "signal_metrics": {"z_basis": round(z_b, 4), "basis_pts": round(basis[i], 2)},
            })
        elif z_b <= -float(z_threshold):
            signals.append({
                "bar_index": i,
                "side": "venda",
                "stop_price": round_to_tick(c + stop_dist, WIN_TICK),
                "target_price": round_to_tick(c - target_dist, WIN_TICK),
                "hypothesis_id": "HYP-WIN-CALSPREAD-001-v1",
                "signal_metrics": {"z_basis": round(z_b, 4), "basis_pts": round(basis[i], 2)},
            })
    return signals


def generate_win_cash_open_10h_signals(
    win_bars: list[dict[str, Any]],
    *,
    efficiency_min: float = 0.55,
    min_first_hour_range_pts: float = 150.0,
    rr_target: float = 1.5,
) -> list[dict[str, Any]]:
    """HYP-WIN-SESS-001-v1 (Família C): continuidade institucional na abertura do mercado à vista B3 (10:00 BRT).

    Avalia estritamente a primeira hora (`09:00..09:55` BRT) no fechamento da barra `09:55`,
    executando na abertura da barra seguinte (`10:00` BRT) sem look-ahead.
    """
    signals: list[dict[str, Any]] = []
    # Acumula estado causal estritamente por sessão atual
    cur_day = ""
    first_open: float | None = None
    hi_1h = -1e18
    lo_1h = 1e18
    count_1h = 0

    for i, b in enumerate(win_bars):
        if bool(b.get("session_blocked", False)):
            continue
        ts = str(b.get("timestamp") or "")
        day = str(b.get("session_date") or (ts[:10] if len(ts) >= 10 else ""))
        hhmm = ts[11:16] if len(ts) >= 16 else ""
        if not day or not hhmm:
            continue

        if day != cur_day:
            cur_day = day
            first_open = None
            hi_1h = -1e18
            lo_1h = 1e18
            count_1h = 0

        if "09:00" <= hhmm <= "09:55":
            o = float(b["open"])
            hi = float(b["high"])
            lo = float(b["low"])
            if first_open is None:
                first_open = o
            hi_1h = max(hi_1h, hi)
            lo_1h = min(lo_1h, lo)
            count_1h += 1

        if hhmm == "09:55" and first_open is not None and count_1h >= 6 and not bool(b.get("expiry_critical_window", False)):
            c = float(b["close"])
            range_1h = hi_1h - lo_1h
            if range_1h < float(min_first_hour_range_pts):
                continue
            net_1h = c - first_open
            eff = abs(net_1h) / max(WIN_TICK, range_1h)
            if eff < float(efficiency_min):
                continue

            stop_dist = round_to_tick(min(400.0, max(150.0, range_1h)), WIN_TICK)
            target_dist = round_to_tick(stop_dist * float(rr_target), WIN_TICK)
            if net_1h > 0.0:
                signals.append({
                    "bar_index": i,
                    "side": "compra",
                    "stop_price": round_to_tick(c - stop_dist, WIN_TICK),
                    "target_price": round_to_tick(c + target_dist, WIN_TICK),
                    "hypothesis_id": "HYP-WIN-SESS-001-v1",
                    "signal_metrics": {"eff_1h": round(eff, 4), "range_1h_pts": round(range_1h, 2)},
                })
            elif net_1h < 0.0:
                signals.append({
                    "bar_index": i,
                    "side": "venda",
                    "stop_price": round_to_tick(c + stop_dist, WIN_TICK),
                    "target_price": round_to_tick(c - target_dist, WIN_TICK),
                    "hypothesis_id": "HYP-WIN-SESS-001-v1",
                    "signal_metrics": {"eff_1h": round(eff, 4), "range_1h_pts": round(range_1h, 2)},
                })
    return signals


def generate_win_institutional_flow_vwap_signals(
    win_bars: list[dict[str, Any]],
    *,
    lookback: int = 20,
    lot_intensity_mult: float = 1.25,
    body_ratio_min: float = 0.55,
    max_spread_pts: float = 10.0,
    rr_target: float = 1.5,
) -> list[dict[str, Any]]:
    """HYP-WIN-FLOW-001-v1 (Família A): intensidade de lote institucional (`real_volume/tick_volume`) + VWAP causal.

    100% causal (barra `i` usa exclusivamente barras `0..i`; execução ocorre na abertura `i+1`):
    - Acumula VWAP intradiário da sessão corrente sem vazamento entre dias.
    - Mede `lot_intensity = real_volume / tick_volume` frente à mediana causal das últimas `lookback` barras.
    - Exige corpo direcional dominante (`|close - open| / (high - low) >= body_ratio_min`),
      spread preservado (`<= max_spread_pts`) e alinhamento com o VWAP causal da sessão.
    - Projetada para múltiplas ocorrências por pregão na janela líquida `09:15-16:45` BRT (maior
      potência estatística de amostra OOS sem afrouxar nenhum gate da v3.1).
    """
    lb = max(5, int(lookback))
    signals: list[dict[str, Any]] = []

    cur_day = ""
    cum_pv = 0.0
    cum_vol = 0.0
    lot_hist: list[float] = []

    for i, b in enumerate(win_bars):
        if bool(b.get("session_blocked", False)):
            continue
        ts = str(b.get("timestamp") or "")
        day = str(b.get("session_date") or (ts[:10] if len(ts) >= 10 else ""))
        hhmm = ts[11:16] if len(ts) >= 16 else ""
        if not day or not hhmm:
            continue

        if day != cur_day:
            cur_day = day
            cum_pv = 0.0
            cum_vol = 0.0

        o = float(b["open"])
        h = float(b["high"])
        lo = float(b["low"])
        c = float(b["close"])
        vol = float(b.get("volume", 0.0))
        tvol = float(b.get("tick_volume", 0.0))
        spr = float(b.get("spread_raw", 0.0))

        tp = (h + lo + c) / 3.0
        if vol > 0.0:
            cum_pv += tp * vol
            cum_vol += vol
        vwap = (cum_pv / cum_vol) if cum_vol > 0.0 else c

        lot_int = (vol / tvol) if (vol > 0.0 and tvol > 0.0) else 0.0
        # Mediana estritamente passada (antes de incluir a barra atual i)
        past_med = statistics.median(lot_hist[-lb:]) if len(lot_hist) >= lb else 0.0
        if lot_int > 0.0:
            lot_hist.append(lot_int)

        if bool(b.get("expiry_critical_window", False)):
            continue
        if not ("09:15" <= hhmm <= "16:45"):
            continue
        if past_med <= 0.0 or lot_int < (float(lot_intensity_mult) * past_med):
            continue
        if spr > float(max_spread_pts):
            continue

        bar_range = h - lo
        if bar_range < (4.0 * WIN_TICK):
            continue
        body = c - o
        body_ratio = abs(body) / bar_range
        if body_ratio < float(body_ratio_min):
            continue

        atr = _causal_atr(win_bars, i, window=14)
        stop_dist = round_to_tick(min(300.0, max(100.0, 1.2 * atr)), WIN_TICK)
        target_dist = round_to_tick(stop_dist * float(rr_target), WIN_TICK)

        if body > 0.0 and c > vwap:
            signals.append({
                "bar_index": i,
                "side": "compra",
                "stop_price": round_to_tick(c - stop_dist, WIN_TICK),
                "target_price": round_to_tick(c + target_dist, WIN_TICK),
                "hypothesis_id": "HYP-WIN-FLOW-001-v1",
                "signal_metrics": {
                    "lot_intensity_ratio": round(lot_int / past_med, 4),
                    "body_ratio": round(body_ratio, 4),
                    "dist_vwap_pts": round(c - vwap, 2),
                },
            })
        elif body < 0.0 and c < vwap:
            signals.append({
                "bar_index": i,
                "side": "venda",
                "stop_price": round_to_tick(c + stop_dist, WIN_TICK),
                "target_price": round_to_tick(c - target_dist, WIN_TICK),
                "hypothesis_id": "HYP-WIN-FLOW-001-v1",
                "signal_metrics": {
                    "lot_intensity_ratio": round(lot_int / past_med, 4),
                    "body_ratio": round(body_ratio, 4),
                    "dist_vwap_pts": round(c - vwap, 2),
                },
            })
    return signals


def generate_win_volatility_exhaustion_reversion_signals(
    win_bars: list[dict[str, Any]],
    *,
    z_vwap_min: float = 2.0,
    range_atr_min: float = 1.2,
    max_spread_pts: float = 10.0,
    rr_target: float = 1.5,
) -> list[dict[str, Any]]:
    """HYP-WIN-EXHAUST-001-v1 (Família B): exaustão de amplitude/volatilidade e reversão ao VWAP causal (WIN$N M5).

    100% causal (barra `i` usa exclusivamente barras `0..i`; execução na abertura `i+1`):
    - Atua estritamente na janela líquida central `10:15-16:30` BRT (excluindo abertura `09:00-10:10`,
      fechamento/zeragem `>= 16:35` e janela crítica de vencimento B3).
    - Detecta esticamento agudo frente ao VWAP intradiário causal (`|close - vwap| / atr14 >= z_vwap_min`)
      combinado com expansão de amplitude (`(high - low) >= range_atr_min * atr14`) e spread preservado
      (`<= max_spread_pts`), operando reversão contra a exaustão direcional da barra.
    """
    signals: list[dict[str, Any]] = []
    cur_day = ""
    cum_pv = 0.0
    cum_vol = 0.0

    for i, b in enumerate(win_bars):
        if bool(b.get("session_blocked", False)):
            continue
        ts = str(b.get("timestamp") or "")
        day = str(b.get("session_date") or (ts[:10] if len(ts) >= 10 else ""))
        hhmm = ts[11:16] if len(ts) >= 16 else ""
        if not day or not hhmm:
            continue

        if day != cur_day:
            cur_day = day
            cum_pv = 0.0
            cum_vol = 0.0

        o = float(b["open"])
        h = float(b["high"])
        lo = float(b["low"])
        c = float(b["close"])
        vol = float(b.get("volume", 0.0))
        spr = float(b.get("spread_raw", 0.0))

        tp = (h + lo + c) / 3.0
        if vol > 0.0:
            cum_pv += tp * vol
            cum_vol += vol
        vwap = (cum_pv / cum_vol) if cum_vol > 0.0 else c

        if i < 14 or bool(b.get("expiry_critical_window", False)):
            continue
        # Exclui minutos iniciais de abertura (09:00-10:10) e janela de fechamento (>= 16:35)
        if not ("10:15" <= hhmm <= "16:30"):
            continue
        if spr > float(max_spread_pts):
            continue

        atr = _causal_atr(win_bars, i, window=14)
        if atr < (4.0 * WIN_TICK):
            continue
        bar_range = h - lo
        if bar_range < (float(range_atr_min) * atr):
            continue

        z_vwap = (c - vwap) / atr
        if abs(z_vwap) < float(z_vwap_min):
            continue

        stop_dist = round_to_tick(min(300.0, max(100.0, 1.2 * atr)), WIN_TICK)
        target_dist = round_to_tick(stop_dist * float(rr_target), WIN_TICK)

        # Exaustão altista esticada acima do VWAP -> venda de reversão
        if z_vwap >= float(z_vwap_min) and c > o:
            signals.append({
                "bar_index": i,
                "side": "venda",
                "stop_price": round_to_tick(c + stop_dist, WIN_TICK),
                "target_price": round_to_tick(c - target_dist, WIN_TICK),
                "hypothesis_id": "HYP-WIN-EXHAUST-001-v1",
                "signal_metrics": {
                    "z_vwap": round(z_vwap, 4),
                    "range_atr_ratio": round(bar_range / atr, 4),
                    "atr14": round(atr, 2),
                },
            })
        # Exaustão baixista esticada abaixo do VWAP -> compra de reversão
        elif z_vwap <= -float(z_vwap_min) and c < o:
            signals.append({
                "bar_index": i,
                "side": "compra",
                "stop_price": round_to_tick(c - stop_dist, WIN_TICK),
                "target_price": round_to_tick(c + target_dist, WIN_TICK),
                "hypothesis_id": "HYP-WIN-EXHAUST-001-v1",
                "signal_metrics": {
                    "z_vwap": round(z_vwap, 4),
                    "range_atr_ratio": round(bar_range / atr, 4),
                    "atr14": round(atr, 2),
                },
            })
    return signals


