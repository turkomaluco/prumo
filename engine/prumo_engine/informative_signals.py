"""Fontes de Sinal Informativas Causais (Seção 3 do MANIFESTO PRUMO QUANT).

Implementa 3 famílias de sinais baseadas em mecanismos econômicos e microestruturais reais da B3
(zero look-ahead; todos os cálculos usam exclusivamente informações até o fechamento da barra `i`,
com entrada simulada apenas na abertura da barra `i+1`):
1. `CROSS_ASSET_WDO_LEAD_WIN`: choque de fluxo cambial no mini-dólar (WDO) liderando ajuste inverso no WIN.
2. `VOLUME_ABSORPTION_CLIMAX`: clímax de volume financeiro absorvido por liquidez passiva (rejeição de pavio).
3. `OPENING_AUCTION_GAP`: reação a desequilíbrios do leilão de abertura B3 com filtro explícito de vencimento/rolagem.
"""
from __future__ import annotations

import math
from typing import Any

from .research_ledger import is_near_b3_expiry


def _causal_trs(bars: list[dict[str, Any]]) -> list[float]:
    if not bars:
        return []
    out = [max(0.0, float(bars[0]["high"]) - float(bars[0]["low"]))]
    for i in range(1, len(bars)):
        hi, lo, prev_c = float(bars[i]["high"]), float(bars[i]["low"]), float(bars[i - 1]["close"])
        out.append(max(hi - lo, abs(hi - prev_c), abs(lo - prev_c)))
    return out


def _hhmm(ts: str) -> str:
    return ts[11:16] if len(ts) >= 16 else ""


def _day(ts: str) -> str:
    return ts[:10] if len(ts) >= 10 else ""


def generate_wdo_lead_win_signals(
    win_bars: list[dict[str, Any]],
    wdo_bars: list[dict[str, Any]],
    *,
    lookback: int = 3,
    vol_window: int = 20,
    z_thresh: float = 2.0,
    max_win_moved_z: float = 1.0,
    vol_mult: float = 1.2,
    stop_atr: float = 1.5,
    payoff_r: float = 1.8,
    stop_cap_pts: float = 250.0,
    start_hhmm: str = "09:20",
    end_hhmm: str = "17:00",
    cooldown_bars: int = 6,
) -> list[dict[str, Any]]:
    """Família A: Choque direcional de WDO (câmbio) com volume liderando ajuste inverso defasado no WIN."""
    if len(win_bars) < vol_window + lookback + 2 or len(wdo_bars) < vol_window + lookback + 2:
        return []

    # Indexa séries do WDO estritamente pelo timestamp exato (sincronização causal sem forward-fill futuro)
    wdo_idx_by_ts: dict[str, int] = {}
    for idx, b in enumerate(wdo_bars):
        ts = str(b.get("timestamp", ""))
        if ts:
            wdo_idx_by_ts[ts] = idx

    win_trs = _causal_trs(win_bars)
    win_closes = [float(b["close"]) for b in win_bars]
    wdo_closes = [float(b["close"]) for b in wdo_bars]
    wdo_vols = [float(b.get("volume", 0.0) or 0.0) for b in wdo_bars]

    # Retornos log/relativos 1-barra causais do WDO e WIN
    wdo_ret1 = [0.0] + [
        (wdo_closes[k] - wdo_closes[k - 1]) / max(1e-9, wdo_closes[k - 1])
        for k in range(1, len(wdo_bars))
    ]
    win_ret1 = [0.0] + [
        (win_closes[k] - win_closes[k - 1]) / max(1e-9, win_closes[k - 1])
        for k in range(1, len(win_bars))
    ]

    signals: list[dict[str, Any]] = []
    last_sig_idx = -cooldown_bars - 1

    for i in range(max(vol_window, lookback) + 1, len(win_bars) - 1):
        if i - last_sig_idx < cooldown_bars:
            continue
        ts = str(win_bars[i].get("timestamp", ""))
        hh = _hhmm(ts)
        cur_day = _day(ts)
        if not (start_hhmm <= hh <= end_hhmm):
            continue
        if _day(str(win_bars[i - lookback].get("timestamp", ""))) != cur_day:
            continue

        j = wdo_idx_by_ts.get(ts)
        if j is None or j < max(vol_window, lookback) + 1:
            continue
        if _day(str(wdo_bars[j - lookback].get("timestamp", ""))) != cur_day:
            continue

        # Volatilidade causal do WDO nas `vol_window` barras ANTERIORES (j - vol_window .. j - 1)
        wdo_hist = wdo_ret1[j - vol_window : j]
        wdo_mean = sum(wdo_hist) / len(wdo_hist)
        wdo_var = sum((x - wdo_mean) ** 2 for x in wdo_hist) / max(1, len(wdo_hist) - 1)
        wdo_std = math.sqrt(max(0.0, wdo_var))
        if wdo_std <= 1e-9:
            continue

        # Retorno acumulado de `lookback` barras no WDO até `j`
        wdo_cum_ret = (wdo_closes[j] - wdo_closes[j - lookback]) / max(1e-9, wdo_closes[j - lookback])
        wdo_z = wdo_cum_ret / (wdo_std * math.sqrt(lookback))

        # Confirmação de volume financeiro no WDO (barra `j` vs média causal anterior)
        avg_wdo_vol = sum(wdo_vols[j - vol_window : j]) / vol_window
        if avg_wdo_vol > 0.0 and wdo_vols[j] < avg_wdo_vol * vol_mult:
            continue

        # Verifica se WIN ainda não absorveu integralmente o choque
        win_hist = win_ret1[i - vol_window : i]
        win_mean = sum(win_hist) / len(win_hist)
        win_var = sum((x - win_mean) ** 2 for x in win_hist) / max(1, len(win_hist) - 1)
        win_std = math.sqrt(max(0.0, win_var))
        if win_std <= 1e-9:
            continue
        win_cum_ret = (win_closes[i] - win_closes[i - lookback]) / max(1e-9, win_closes[i - lookback])
        win_z = win_cum_ret / (win_std * math.sqrt(lookback))

        atr = max(5.0, sum(win_trs[i - 14 + 1 : i + 1]) / 14.0)
        risk_pts = min(stop_cap_pts, max(25.0, stop_atr * atr))
        reward_pts = risk_pts * payoff_r
        c = win_closes[i]

        # WDO dispara (+z) e WIN ainda não caiu proporcionalmente -> venda WIN
        if wdo_z >= z_thresh and win_z > -max_win_moved_z:
            signals.append({
                "bar_index": i,
                "timestamp": ts,
                "side": "venda",
                "stop_price": c + risk_pts,
                "target_price": c - reward_pts,
                "source": "cross_asset_wdo_lead_win",
            })
            last_sig_idx = i
        # WDO cai forte (-z) e WIN ainda não subiu proporcionalmente -> compra WIN
        elif wdo_z <= -z_thresh and win_z < max_win_moved_z:
            signals.append({
                "bar_index": i,
                "timestamp": ts,
                "side": "compra",
                "stop_price": c - risk_pts,
                "target_price": c + reward_pts,
                "source": "cross_asset_wdo_lead_win",
            })
            last_sig_idx = i

    return signals


def generate_volume_absorption_signals(
    bars: list[dict[str, Any]],
    *,
    vol_window: int = 20,
    vol_mult: float = 2.2,
    min_wick_ratio: float = 0.55,
    min_atr_mult: float = 1.0,
    payoff_r: float = 1.8,
    stop_cap_pts: float = 250.0,
    start_hhmm: str = "09:25",
    end_hhmm: str = "16:30",
    cooldown_bars: int = 5,
) -> list[dict[str, Any]]:
    """Família B: Clímax de volume financeiro com rejeição de pavio (absorção passiva de lotes)."""
    if len(bars) < vol_window + 2:
        return []

    trs = _causal_trs(bars)
    vols = [float(b.get("volume", 0.0) or 0.0) for b in bars]
    signals: list[dict[str, Any]] = []
    last_sig_idx = -cooldown_bars - 1

    for i in range(vol_window, len(bars) - 1):
        if i - last_sig_idx < cooldown_bars:
            continue
        ts = str(bars[i].get("timestamp", ""))
        hh = _hhmm(ts)
        if not (start_hhmm <= hh <= end_hhmm):
            continue
        if _day(ts) != _day(str(bars[i - 1].get("timestamp", ""))):
            continue

        avg_vol = sum(vols[i - vol_window : i]) / vol_window
        if avg_vol <= 0.0 or vols[i] < avg_vol * vol_mult:
            continue

        o = float(bars[i]["open"])
        h = float(bars[i]["high"])
        lo = float(bars[i]["low"])
        c = float(bars[i]["close"])
        rng = h - lo
        if rng <= 1e-9:
            continue

        atr = max(1e-6, sum(trs[max(0, i - 13) : i + 1]) / min(14, i + 1))
        if rng < atr * min_atr_mult:
            continue

        lower_wick = min(o, c) - lo
        upper_wick = h - max(o, c)
        close_pos = (c - lo) / rng

        # Absorção compradora: grande pavio inferior + fechamento no terço superior
        if (lower_wick / rng) >= min_wick_ratio and close_pos >= 0.65:
            risk_pts = min(stop_cap_pts, max(25.0, (c - lo) + 0.25 * atr))
            signals.append({
                "bar_index": i,
                "timestamp": ts,
                "side": "compra",
                "stop_price": c - risk_pts,
                "target_price": c + risk_pts * payoff_r,
                "source": "volume_absorption_climax",
            })
            last_sig_idx = i
        # Absorção vendedora: grande pavio superior + fechamento no terço inferior
        elif (upper_wick / rng) >= min_wick_ratio and close_pos <= 0.35:
            risk_pts = min(stop_cap_pts, max(25.0, (h - c) + 0.25 * atr))
            signals.append({
                "bar_index": i,
                "timestamp": ts,
                "side": "venda",
                "stop_price": c + risk_pts,
                "target_price": c - risk_pts * payoff_r,
                "source": "volume_absorption_climax",
            })
            last_sig_idx = i

    return signals


def generate_opening_auction_gap_signals(
    bars: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    mode: str = "fade",
    min_gap_pct: float = 0.0025,
    max_gap_pct: float = 0.0150,
    stop_atr: float = 1.5,
    payoff_r: float = 1.8,
    stop_cap_pts: float = 250.0,
    exclude_near_expiry: bool = True,
) -> list[dict[str, Any]]:
    """Família C: Desequilíbrio do leilão de abertura B3 (fade ou continuação) com filtro de vencimento/rolagem."""
    if mode not in {"fade", "continuation"}:
        raise ValueError("mode deve ser 'fade' ou 'continuation'")
    if len(bars) < 30:
        return []

    trs = _causal_trs(bars)
    signals: list[dict[str, Any]] = []

    prev_day = _day(str(bars[0].get("timestamp", "")))
    prev_day_close: float | None = None
    day_open_px: float | None = None
    first_bar_high = 0.0
    first_bar_low = 0.0
    first_bar_seen = False
    gap_pct = 0.0
    skip_day = False
    traded_today = False

    for i in range(1, len(bars) - 1):
        ts = str(bars[i].get("timestamp", ""))
        cur_day = _day(ts)
        hh = _hhmm(ts)

        if cur_day != prev_day:
            prev_day_close = float(bars[i - 1]["close"])
            prev_day = cur_day
            day_open_px = float(bars[i]["open"])
            first_bar_high = float(bars[i]["high"])
            first_bar_low = float(bars[i]["low"])
            first_bar_seen = True
            traded_today = False
            gap_pct = ((day_open_px - prev_day_close) / max(1e-9, prev_day_close)) if prev_day_close > 0 else 0.0
            near_exp = is_near_b3_expiry(ts, symbol=symbol) == "NEAR_EXPIRY"
            skip_day = (exclude_near_expiry and near_exp) or not (min_gap_pct <= abs(gap_pct) <= max_gap_pct)
            continue

        if skip_day or traded_today or not first_bar_seen or i < 15:
            continue
        if not ("09:05" <= hh <= "10:00"):
            continue

        o = float(bars[i]["open"])
        c = float(bars[i]["close"])
        atr = max(5.0, sum(trs[i - 14 + 1 : i + 1]) / 14.0)
        risk_pts = min(stop_cap_pts, max(30.0, stop_atr * atr))
        reward_pts = risk_pts * payoff_r

        if mode == "fade":
            if gap_pct > 0 and c < first_bar_low and c < o:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "venda",
                    "stop_price": c + risk_pts,
                    "target_price": c - reward_pts,
                    "source": "opening_auction_gap_fade",
                })
                traded_today = True
            elif gap_pct < 0 and c > first_bar_high and c > o:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "compra",
                    "stop_price": c - risk_pts,
                    "target_price": c + reward_pts,
                    "source": "opening_auction_gap_fade",
                })
                traded_today = True
        else:
            if gap_pct > 0 and c > first_bar_high and c > o:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "compra",
                    "stop_price": c - risk_pts,
                    "target_price": c + reward_pts,
                    "source": "opening_auction_gap_continuation",
                })
                traded_today = True
            elif gap_pct < 0 and c < first_bar_low and c < o:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "venda",
                    "stop_price": c + risk_pts,
                    "target_price": c - reward_pts,
                    "source": "opening_auction_gap_continuation",
                })
                traded_today = True

    return signals


def generate_closing_rebalance_signals(
    bars: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    mode: str = "reversion",
    min_day_disp_atr: float = 2.0,
    vol_mult: float = 1.15,
    stop_atr: float = 1.4,
    payoff_r: float = 1.5,
    stop_cap_pts: float = 250.0,
    start_hhmm: str = "16:30",
    end_hhmm: str = "17:45",
) -> list[dict[str, Any]]:
    """Família D (Seção 3 Manifesto): Rebalanceamento institucional / leilão de fechamento B3 (16:30-17:45 BRT).

    Mecanismo econômico causal: fundos de ações, ETFs e mesas de derivativos ajustam hedge de fim de pregão
    antes do call de fechamento da B3 (16:55-17:55 BRT). Quando o ativo já acumulou deslocamento intradiário
    extremo desde a abertura do pregão (`>= min_day_disp_atr` ATRs) e surge volume de fim de dia, avalia
    reversão de exaustão (`mode="reversion"`) ou continuidade de hedge forçado (`mode="continuation"`).
    100% causal (usa apenas barras até `i`), máximo 1 entrada por pregão, zeragem obrigatória antes de 18:10.
    """
    if len(bars) < 30:
        return []
    if mode not in {"reversion", "continuation"}:
        raise ValueError("mode deve ser 'reversion' ou 'continuation'")

    trs = _causal_trs(bars)
    vols = [float(b.get("volume", 0.0) or 0.0) for b in bars]
    min_risk = 30.0 if symbol.upper() == "WIN" else 3.0

    signals: list[dict[str, Any]] = []
    cur_day = ""
    day_open = 0.0
    traded_today = False

    for i in range(20, len(bars) - 1):
        ts = str(bars[i].get("timestamp", ""))
        d = _day(ts)
        hh = _hhmm(ts)
        if d != cur_day:
            cur_day = d
            day_open = float(bars[i]["open"])
            traded_today = False

        if traded_today or not (start_hhmm <= hh <= end_hhmm):
            continue

        o = float(bars[i]["open"])
        c = float(bars[i]["close"])
        atr = max(min_risk / 6.0, sum(trs[i - 14 + 1 : i + 1]) / 14.0)
        avg_vol = sum(vols[i - 20 : i]) / 20.0
        if avg_vol > 0.0 and vols[i] < avg_vol * vol_mult:
            continue

        day_disp_atr = (c - day_open) / max(1e-9, atr)
        if abs(day_disp_atr) < min_day_disp_atr:
            continue

        risk_pts = min(stop_cap_pts, max(min_risk, stop_atr * atr))
        reward_pts = risk_pts * payoff_r

        if mode == "reversion":
            # Deslocamento intradiário esticado para cima + barra de rejeição fechando abaixo da abertura -> venda
            if day_disp_atr >= min_day_disp_atr and c < o:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "venda",
                    "stop_price": c + risk_pts,
                    "target_price": c - reward_pts,
                    "source": "closing_rebalance_reversion",
                })
                traded_today = True
            elif day_disp_atr <= -min_day_disp_atr and c > o:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "compra",
                    "stop_price": c - risk_pts,
                    "target_price": c + reward_pts,
                    "source": "closing_rebalance_reversion",
                })
                traded_today = True
        else:
            # Continuidade de hedge forçado no mesmo sentido do deslocamento intradiário
            if day_disp_atr >= min_day_disp_atr and c > o:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "compra",
                    "stop_price": c - risk_pts,
                    "target_price": c + reward_pts,
                    "source": "closing_rebalance_continuation",
                })
                traded_today = True
            elif day_disp_atr <= -min_day_disp_atr and c < o:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "venda",
                    "stop_price": c + risk_pts,
                    "target_price": c - reward_pts,
                    "source": "closing_rebalance_continuation",
                })
                traded_today = True

    return signals


def generate_b3_rollover_window_signals(
    bars: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    mode: str = "momentum",
    lookback: int = 6,
    vol_mult: float = 1.2,
    stop_atr: float = 1.5,
    payoff_r: float = 1.8,
    stop_cap_pts: float = 250.0,
    start_hhmm: str = "09:30",
    end_hhmm: str = "12:30",
) -> list[dict[str, Any]]:
    """Família E (Seção 3 Manifesto): Efeito de rolagem e vencimento B3 (`NEAR_EXPIRY`).

    Mecanismo econômico causal: na janela próxima ao vencimento oficial da B3 (WIN: quarta mais próxima do
    dia 15 em meses pares; WDO: 1º dia útil do mês), institucionais executam rolagem de grandes posições
    entre contrato corrente e próximo vencimento durante a manhã líquida (09:30-12:30 BRT), gerando
    desequilíbrio temporário direcional ou reversão pós-execução. Restrito estritamente a dias `NEAR_EXPIRY`.
    """
    if len(bars) < max(25, lookback + 16):
        return []
    if mode not in {"momentum", "reversion"}:
        raise ValueError("mode deve ser 'momentum' ou 'reversion'")

    sym = symbol.upper()
    trs = _causal_trs(bars)
    vols = [float(b.get("volume", 0.0) or 0.0) for b in bars]
    min_risk = 30.0 if sym == "WIN" else 3.0

    signals: list[dict[str, Any]] = []
    cur_day = ""
    is_expiry_day = False
    traded_today = False

    for i in range(max(20, lookback + 1), len(bars) - 1):
        ts = str(bars[i].get("timestamp", ""))
        d = _day(ts)
        hh = _hhmm(ts)
        if d != cur_day:
            cur_day = d
            is_expiry_day = is_near_b3_expiry(ts, symbol=sym) == "NEAR_EXPIRY"
            traded_today = False

        if not is_expiry_day or traded_today or not (start_hhmm <= hh <= end_hhmm):
            continue
        if _day(str(bars[i - lookback].get("timestamp", ""))) != cur_day:
            continue

        avg_vol = sum(vols[i - 20 : i]) / 20.0
        if avg_vol > 0.0 and vols[i] < avg_vol * vol_mult:
            continue

        c = float(bars[i]["close"])
        prev_high = max(float(bars[k]["high"]) for k in range(i - lookback, i))
        prev_low = min(float(bars[k]["low"]) for k in range(i - lookback, i))
        atr = max(min_risk / 6.0, sum(trs[i - 14 + 1 : i + 1]) / 14.0)
        risk_pts = min(stop_cap_pts, max(min_risk, stop_atr * atr))
        reward_pts = risk_pts * payoff_r

        if mode == "momentum":
            if c > prev_high:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "compra",
                    "stop_price": c - risk_pts,
                    "target_price": c + reward_pts,
                    "source": "b3_rollover_momentum",
                })
                traded_today = True
            elif c < prev_low:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "venda",
                    "stop_price": c + risk_pts,
                    "target_price": c - reward_pts,
                    "source": "b3_rollover_momentum",
                })
                traded_today = True
        else:
            if c > prev_high:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "venda",
                    "stop_price": c + risk_pts,
                    "target_price": c - reward_pts,
                    "source": "b3_rollover_reversion",
                })
                traded_today = True
            elif c < prev_low:
                signals.append({
                    "bar_index": i,
                    "timestamp": ts,
                    "side": "compra",
                    "stop_price": c - risk_pts,
                    "target_price": c + reward_pts,
                    "source": "b3_rollover_reversion",
                })
                traded_today = True

    return signals


def generate_global_reference_spread_signals(
    target_bars: list[dict[str, Any]],
    ref_bars: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    ref_name: str = "GLOBAL_REF",
    corr_sign: int = 1,
    window: int = 30,
    z_thresh: float = 2.0,
    stop_atr: float = 1.5,
    payoff_r: float = 1.8,
    stop_cap_pts: float = 250.0,
    start_hhmm: str = "09:30",
    end_hhmm: str = "17:00",
    cooldown_bars: int = 6,
) -> list[dict[str, Any]]:
    """Família F (Seção 3 Manifesto): Spread causal entre WIN/WDO e ativo global de referência (S&P500/EWZ/DXY/DI1).

    Alinha estritamente pelo timestamp exato (zero forward-fill futuro). Estima o beta causal
    usando somente os retornos das `window` barras ANTERIORES (`i - window .. i - 1`) e mede o
    z-score do resíduo de retorno na barra `i`:
    - Quando o ativo global se move fortemente e o contrato B3 ainda não convergiu (resíduo
      significativamente negativo se `corr_sign=+1`, ou positivo se `corr_sign=-1`), gera sinal
      causal de convergência de arbitragem estatística.
    """
    if len(target_bars) < window + 5 or len(ref_bars) < window + 5:
        return []
    if corr_sign not in (-1, 1):
        raise ValueError("corr_sign deve ser +1 ou -1")

    ref_by_ts: dict[str, int] = {}
    for idx, b in enumerate(ref_bars):
        ts = str(b.get("timestamp", ""))
        if ts:
            ref_by_ts[ts] = idx

    t_closes = [float(b["close"]) for b in target_bars]
    r_closes = [float(b["close"]) for b in ref_bars]
    trs = _causal_trs(target_bars)
    min_risk = 30.0 if symbol.upper() == "WIN" else 3.0

    # Retornos simples 1-barra
    t_ret = [0.0] + [(t_closes[k] - t_closes[k - 1]) / max(1e-9, t_closes[k - 1]) for k in range(1, len(target_bars))]
    r_ret = [0.0] + [(r_closes[k] - r_closes[k - 1]) / max(1e-9, r_closes[k - 1]) for k in range(1, len(ref_bars))]

    signals: list[dict[str, Any]] = []
    last_sig_idx = -cooldown_bars - 1

    for i in range(window + 1, len(target_bars) - 1):
        if i - last_sig_idx < cooldown_bars:
            continue
        ts = str(target_bars[i].get("timestamp", ""))
        hh = _hhmm(ts)
        cur_day = _day(ts)
        if not (start_hhmm <= hh <= end_hhmm):
            continue

        j = ref_by_ts.get(ts)
        if j is None or j < window + 1:
            continue

        # Coleta pares sincronizados estritamente passados (k < i) dentro da janela causal
        xs: list[float] = []
        ys: list[float] = []
        for k in range(i - window, i):
            kts = str(target_bars[k].get("timestamp", ""))
            rj = ref_by_ts.get(kts)
            if rj is not None and rj >= 1:
                xs.append(r_ret[rj])
                ys.append(t_ret[k])
        if len(xs) < max(10, window // 2):
            continue

        mx = sum(xs) / len(xs)
        my = sum(ys) / len(ys)
        var_x = sum((x - mx) ** 2 for x in xs)
        if var_x <= 1e-12:
            continue
        cov_xy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        beta = cov_xy / var_x
        # Confirma que a relação empírica respeita o sinal econômico esperado (`corr_sign`)
        if beta * corr_sign <= 0.0:
            continue

        resids = [y - (my + beta * (x - mx)) for x, y in zip(xs, ys)]
        r_var = sum(e * e for e in resids) / max(1, len(resids) - 1)
        r_std = math.sqrt(max(0.0, r_var))
        if r_std <= 1e-9:
            continue

        # Resíduo da barra atual `i` (quanto o target ficou para trás do movimento esperado pela referência global)
        cur_expected = my + beta * (r_ret[j] - mx)
        cur_resid = t_ret[i] - cur_expected
        z_resid = cur_resid / r_std

        atr = max(min_risk / 6.0, sum(trs[i - 14 + 1 : i + 1]) / 14.0)
        risk_pts = min(stop_cap_pts, max(min_risk, stop_atr * atr))
        reward_pts = risk_pts * payoff_r
        c = t_closes[i]

        # Se resíduo muito negativo (target atrasou para baixo frente à referência global subindo) -> compra convergência
        if z_resid <= -z_thresh and (r_ret[j] * corr_sign) > 0:
            signals.append({
                "bar_index": i,
                "timestamp": ts,
                "side": "compra",
                "stop_price": c - risk_pts,
                "target_price": c + reward_pts,
                "source": f"global_spread_{ref_name.lower()}",
                "beta": round(beta, 4),
                "z_resid": round(z_resid, 4),
            })
            last_sig_idx = i
        elif z_resid >= z_thresh and (r_ret[j] * corr_sign) < 0:
            signals.append({
                "bar_index": i,
                "timestamp": ts,
                "side": "venda",
                "stop_price": c + risk_pts,
                "target_price": c - reward_pts,
                "source": f"global_spread_{ref_name.lower()}",
                "beta": round(beta, 4),
                "z_resid": round(z_resid, 4),
            })
            last_sig_idx = i

    return signals


def generate_intraday_60m_momentum_signals(
    bars_15m: list[dict[str, Any]],
    *,
    lookback_bars: int = 4,
    min_move_atr: float = 1.2,
    vol_mult: float = 1.1,
    stop_atr: float = 1.6,
    payoff_r: float = 2.0,
    stop_cap_pts: float = 400.0,
    start_hhmm: str = "10:00",
    end_hhmm: str = "15:30",
) -> list[dict[str, Any]]:
    """Família G (Seção 3 Manifesto): Momentum intradiário de 60 minutos (execução institucional VWAP/TWAP).

    Mecanismo econômico causal: ordens institucionais de grande porte no Ibovespa/WIN são fatiadas
    via algoritmos VWAP/TWAP ao longo de janelas de 1–3 horas, gerando persistência direcional
    (autocorrelação 60m empiricamente observada r=+0,042, t=+11,63).
    100% causal (usa apenas barras até `i` no mesmo pregão), máximo 1 operação por pregão.
    """
    if len(bars_15m) < max(25, lookback_bars + 16):
        return []

    trs = _causal_trs(bars_15m)
    vols = [float(b.get("volume", 0.0) or 0.0) for b in bars_15m]
    signals: list[dict[str, Any]] = []
    cur_day = ""
    traded_today = False

    for i in range(max(20, lookback_bars + 1), len(bars_15m) - 1):
        ts = str(bars_15m[i].get("timestamp", ""))
        d = _day(ts)
        hh = _hhmm(ts)
        if d != cur_day:
            cur_day = d
            traded_today = False
        if traded_today or not (start_hhmm <= hh <= end_hhmm):
            continue
        if _day(str(bars_15m[i - lookback_bars].get("timestamp", ""))) != cur_day:
            continue

        avg_vol = sum(vols[i - 20 : i]) / 20.0
        if avg_vol > 0.0 and vols[i] < avg_vol * vol_mult:
            continue

        c = float(bars_15m[i]["close"])
        prev_c = float(bars_15m[i - lookback_bars]["close"])
        atr = max(25.0, sum(trs[i - 14 + 1 : i + 1]) / 14.0)
        move_atr = (c - prev_c) / max(1e-9, atr)
        if abs(move_atr) < min_move_atr:
            continue

        risk_pts = min(stop_cap_pts, max(50.0, stop_atr * atr))
        reward_pts = risk_pts * payoff_r
        if move_atr >= min_move_atr:
            signals.append({
                "bar_index": i,
                "timestamp": ts,
                "side": "compra",
                "stop_price": c - risk_pts,
                "target_price": c + reward_pts,
                "source": "intraday_60m_momentum",
            })
            traded_today = True
        elif move_atr <= -min_move_atr:
            signals.append({
                "bar_index": i,
                "timestamp": ts,
                "side": "venda",
                "stop_price": c + risk_pts,
                "target_price": c - reward_pts,
                "source": "intraday_60m_momentum",
            })
            traded_today = True

    return signals
