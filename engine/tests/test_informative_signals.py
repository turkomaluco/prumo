"""Testes de causalidade (zero look-ahead) e funcionalidade para as 3 famílias de sinais informativos."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from prumo_engine import informative_signals

BRT = timezone(timedelta(hours=-3))


def _make_pair_bars(n: int = 80):
    t0 = datetime(2026, 11, 3, 9, 0, tzinfo=BRT)
    win, wdo = [], []
    w_px, d_px = 130000.0, 5500.0
    for i in range(n):
        ts = (t0 + timedelta(minutes=5 * i)).isoformat()
        # Pequeno ruído determinístico nas barras anteriores
        d_delta = 0.5 if (i % 2 == 0) else -0.5
        w_delta = -10.0 if (i % 2 == 0) else 10.0
        vol_d = 1000.0
        # Choque abrupto de dólar para cima na barra 35 com volume 3x, enquanto WIN ainda não caiu
        if i == 35:
            d_delta = 25.0
            w_delta = 5.0
            vol_d = 3500.0
        win.append({
            "timestamp": ts,
            "open": w_px,
            "high": w_px + max(20.0, w_delta + 10.0),
            "low": w_px + min(-20.0, w_delta - 10.0),
            "close": w_px + w_delta,
            "volume": 2000.0,
        })
        wdo.append({
            "timestamp": ts,
            "open": d_px,
            "high": d_px + max(2.0, d_delta + 1.0),
            "low": d_px + min(-2.0, d_delta - 1.0),
            "close": d_px + d_delta,
            "volume": vol_d,
        })
        w_px += w_delta
        d_px += d_delta
    return win, wdo


def test_wdo_lead_win_is_causal_and_triggers_inverse_signal() -> None:
    win_a, wdo_a = _make_pair_bars(80)
    win_b = [dict(b) for b in win_a]
    wdo_b = [dict(b) for b in wdo_a]
    # Corrompe barras futuras (índices >= 50)
    for k in range(50, 80):
        win_b[k]["close"] += 5000.0
        wdo_b[k]["close"] -= 200.0

    sig_a = informative_signals.generate_wdo_lead_win_signals(win_a, wdo_a, z_thresh=2.0)
    sig_b = informative_signals.generate_wdo_lead_win_signals(win_b, wdo_b, z_thresh=2.0)

    # Zero look-ahead: todos os sinais até índice 49 devem ser idênticos
    assert [s for s in sig_a if s["bar_index"] < 50] == [s for s in sig_b if s["bar_index"] < 50]
    assert any(s["bar_index"] == 35 and s["side"] == "venda" for s in sig_a)


def test_volume_absorption_climax_triggers_and_has_no_lookahead() -> None:
    t0 = datetime(2026, 11, 3, 9, 0, tzinfo=BRT)
    bars = []
    px = 130000.0
    for i in range(60):
        ts = (t0 + timedelta(minutes=5 * i)).isoformat()
        if i == 30:
            # Clímax de volume com longo pavio inferior e fechamento próximo da máxima -> absorção compradora
            bars.append({"timestamp": ts, "open": px, "high": px + 30.0, "low": px - 300.0, "close": px + 20.0, "volume": 5000.0})
        else:
            bars.append({"timestamp": ts, "open": px, "high": px + 40.0, "low": px - 40.0, "close": px + 5.0, "volume": 1000.0})
            px += 5.0

    bars_mut = [dict(b) for b in bars]
    for k in range(40, 60):
        bars_mut[k]["close"] -= 4000.0

    sa = informative_signals.generate_volume_absorption_signals(bars)
    sb = informative_signals.generate_volume_absorption_signals(bars_mut)
    assert [s for s in sa if s["bar_index"] < 40] == [s for s in sb if s["bar_index"] < 40]
    assert any(s["bar_index"] == 30 and s["side"] == "compra" for s in sa)


def test_opening_auction_gap_excludes_b3_expiry_day() -> None:
    bars = []
    # Dia anterior normal: 2026-04-14 (fechamento 130000)
    t_prev = datetime(2026, 4, 14, 15, 0, tzinfo=BRT)
    for i in range(20):
        ts = (t_prev + timedelta(minutes=5 * i)).isoformat()
        bars.append({"timestamp": ts, "open": 130000, "high": 130040, "low": 129960, "close": 130000, "volume": 1000})
    # Dia 2026-04-15 (quarta-feira dia 15 mês par = vencimento WIN!): gap de +0.6% -> deve ser ignorado!
    t_exp = datetime(2026, 4, 15, 9, 0, tzinfo=BRT)
    bars.append({"timestamp": t_exp.isoformat(), "open": 130800, "high": 130850, "low": 130750, "close": 130780, "volume": 2000})
    for i in range(1, 10):
        ts = (t_exp + timedelta(minutes=5 * i)).isoformat()
        bars.append({"timestamp": ts, "open": 130740, "high": 130760, "low": 130600, "close": 130650, "volume": 2000})

    sigs_filtered = informative_signals.generate_opening_auction_gap_signals(bars, symbol="WIN", mode="fade", exclude_near_expiry=True)
    sigs_unfiltered = informative_signals.generate_opening_auction_gap_signals(bars, symbol="WIN", mode="fade", exclude_near_expiry=False)
    assert len(sigs_filtered) == 0
    assert len(sigs_unfiltered) == 1 and sigs_unfiltered[0]["side"] == "venda"


def test_closing_rebalance_and_b3_rollover_are_causal_and_window_scoped() -> None:
    # Pregão em dia de vencimento WIN (2026-04-15, quarta-feira dia 15 mês par)
    t0 = datetime(2026, 4, 15, 9, 0, tzinfo=BRT)
    bars = []
    px = 130000.0
    for i in range(110):  # 09:00 até 18:05 (barras de 5 min)
        ts = (t0 + timedelta(minutes=5 * i)).isoformat()
        hh = ts[11:16]
        if hh == "10:50":
            # Rompimento matinal de rolagem com volume
            bars.append({"timestamp": ts, "open": px, "high": px + 180.0, "low": px - 10.0, "close": px + 170.0, "volume": 3500.0})
            px += 170.0
        elif hh == "16:45":
            # Rejeição no rebalanceamento de fechamento após forte alta no pregão
            bars.append({"timestamp": ts, "open": px + 20.0, "high": px + 40.0, "low": px - 90.0, "close": px - 70.0, "volume": 3500.0})
            px -= 70.0
        else:
            delta = 15.0 if i < 90 else 5.0
            bars.append({"timestamp": ts, "open": px, "high": px + 35.0, "low": px - 15.0, "close": px + delta, "volume": 1000.0})
            px += delta

    # Zero look-ahead: alterar barras após 17:00 não altera sinais gerados até 16:55
    bars_mut = [dict(b) for b in bars]
    for k in range(97, len(bars_mut)):
        bars_mut[k]["close"] -= 5000.0

    roll_a = informative_signals.generate_b3_rollover_window_signals(bars, symbol="WIN", mode="momentum")
    roll_b = informative_signals.generate_b3_rollover_window_signals(bars_mut, symbol="WIN", mode="momentum")
    assert roll_a == roll_b
    assert len(roll_a) == 1 and roll_a[0]["timestamp"][11:16] <= "12:30"

    close_a = informative_signals.generate_closing_rebalance_signals(bars, symbol="WIN", mode="reversion")
    close_b = informative_signals.generate_closing_rebalance_signals(bars_mut, symbol="WIN", mode="reversion")
    assert [s for s in close_a if s["bar_index"] < 97] == [s for s in close_b if s["bar_index"] < 97]
    assert len(close_a) == 1 and close_a[0]["side"] == "venda" and close_a[0]["timestamp"][11:16] == "16:45"


def test_intraday_60m_momentum_is_causal_and_single_trade_per_session() -> None:
    t0 = datetime(2026, 11, 10, 9, 0, tzinfo=BRT)
    bars_15m = []
    px = 130000.0
    for i in range(32):  # 09:00 até 16:45 em barras de 15m
        ts = (t0 + timedelta(minutes=15 * i)).isoformat()
        delta = 90.0 if 20 <= i <= 24 else 10.0
        vol = 3000.0 if i == 24 else 1000.0
        bars_15m.append({"timestamp": ts, "open": px, "high": px + max(30.0, delta + 10.0), "low": px - 20.0, "close": px + delta, "volume": vol})
        px += delta

    mut = [dict(b) for b in bars_15m]
    for k in range(26, len(mut)):
        mut[k]["close"] -= 5000.0

    sa = informative_signals.generate_intraday_60m_momentum_signals(bars_15m, min_move_atr=1.0)
    sb = informative_signals.generate_intraday_60m_momentum_signals(mut, min_move_atr=1.0)
    assert [s for s in sa if s["bar_index"] < 26] == [s for s in sb if s["bar_index"] < 26]
    assert len(sa) == 1 and sa[0]["side"] == "compra"
