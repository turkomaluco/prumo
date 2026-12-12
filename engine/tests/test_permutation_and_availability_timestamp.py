"""Testes de Permutação (Ausência de Overfitting Estrutural) e Disponibilidade Temporal Real (Ciclo 53).

Valida:
1. Permutação/embaralhamento determinístico (seed=42) de sinais e retornos no motor Python:
   - Sinais embaralhados em passeio aleatório sob custos reais B3 (`execution_model.run_unified_backtest`)
     não produzem vantagem líquida artificial e são rejeitados pela suíte estatística v3.1.
   - `validation.evaluate_permutation_test` rejeita ruído puro/retornos embaralhados e distingue sinal real.
2. Disponibilidade temporal real (point-in-time) em `news.py` e `forward_journal.py`:
   - Notícias com `published_at` retroativo só ficam visíveis após seu `available_at`/`fetched_at` real,
     são ordenadas/filtradas por `available_at` (não `published_at`), e nunca vazam antes de `as_of`.
   - Eventos macro/calendário ancoram reações no timestamp real de disponibilidade (`available_at`),
     bloqueiam eventos futuros antes de `as_of`, ignoram barras futuras após `as_of` e recusam
     `observed_at < available_at`.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from prumo_engine import execution_model, forward_journal, news, validation


def _synthetic_random_walk_bars(n: int = 400, seed: int = 42) -> list[dict]:
    rng = random.Random(seed)
    t0 = datetime(2026, 11, 10, 9, 0, tzinfo=timezone(timedelta(hours=-3)))
    px = 130000.0
    bars = []
    for i in range(n):
        step = round(rng.gauss(0.0, 55.0) / 5.0) * 5.0
        op = px
        cl = max(50000.0, op + step)
        hi = max(op, cl) + 25.0
        lo = min(op, cl) - 25.0
        bars.append({
            "timestamp": (t0 + timedelta(minutes=5 * i)).isoformat(),
            "open": op,
            "high": hi,
            "low": lo,
            "close": cl,
            "volume": 1000.0,
            "volatility_pct": 0.08,
        })
        px = cl
    return bars


def test_shuffled_signals_on_random_walk_produce_no_artificial_edge_after_b3_costs() -> None:
    """Embaralha sinais em passeio aleatório sob custos reais WIN e prova ausência de vantagem artificial."""
    bars = _synthetic_random_walk_bars(n=450, seed=42)
    rng = random.Random(42)

    base_indices = list(range(10, 420, 6))
    base_sides = ["compra" if i % 2 == 0 else "venda" for i in range(len(base_indices))]

    shuffled_net_pnls: list[float] = []
    all_candidate_returns: list[list[float]] = []

    for perm_i in range(25):
        perm_rng = random.Random(42 + perm_i)
        sides = list(base_sides)
        perm_rng.shuffle(sides)
        signals = []
        for idx, side in zip(base_indices, sides):
            c = bars[idx]["close"]
            stop = c - 150.0 if side == "compra" else c + 150.0
            target = c + 150.0 if side == "compra" else c - 150.0
            signals.append({"bar_index": idx, "side": side, "stop_price": stop, "target_price": target})

        bt = execution_model.run_unified_backtest(
            bars,
            signals,
            symbol="WIN",
            require_validated_costs=True,
            spread_ticks=1.0,
            max_hold_bars=8,
            latency_ms=80.0,
        )
        assert bt["orders_enabled"] is False
        assert bt["costs_validated"] is True
        # Invariante round-turn: em todo trade, líquido <= bruto
        for t in bt["trades"]:
            assert t["net_pnl"] <= t["gross_pnl"]
        shuffled_net_pnls.append(bt["net_pnl"])
        all_candidate_returns.append(bt["returns"])

    # Em passeio aleatório com custos reais, a expectativa média dos sinais embaralhados não é positiva
    mean_net = sum(shuffled_net_pnls) / len(shuffled_net_pnls)
    assert mean_net <= 0.0

    # Mesmo escolhendo a "melhor" permutação de ruído, a suíte estatística v3.1 + permutação REPROVAM
    best_idx = max(range(len(shuffled_net_pnls)), key=lambda k: shuffled_net_pnls[k])
    best_rets = all_candidate_returns[best_idx]
    perm_res = validation.evaluate_permutation_test(best_rets, n_permutations=300, seed=42)
    assert perm_res["orders_enabled"] is False
    assert perm_res["passed"] is False

    min_len = min(len(r) for r in all_candidate_returns if len(r) >= 10)
    mat = [[r[t] for r in all_candidate_returns[:6]] for t in range(min_len)]
    suite = validation.full_validation_suite(
        best_rets,
        n_trials=25,
        returns_matrix=mat,
        neighbor_net_pnls=shuffled_net_pnls[:5],
        cost_stress_25pct_profitable=(shuffled_net_pnls[best_idx] > 0),
        seed=42,
    )
    assert suite["approved"] is False
    assert suite["orders_enabled"] is False


def test_permutation_test_distinguishes_noise_from_genuine_drift_deterministically() -> None:
    rng_noise = random.Random(42)
    pure_noise = [rng_noise.gauss(0.0, 0.01) for _ in range(80)]
    r_noise_1 = validation.evaluate_permutation_test(pure_noise, n_permutations=300, seed=42)
    r_noise_2 = validation.evaluate_permutation_test(pure_noise, n_permutations=300, seed=42)
    assert r_noise_1 == r_noise_2  # Determinismo seed=42
    assert r_noise_1["passed"] is False
    assert r_noise_1["p_value"] >= 0.05

    # Sinal determinístico genuinamente positivo passa na permutação
    rng_sig = random.Random(42)
    strong_signal = [0.006 + rng_sig.gauss(0.0, 0.002) for _ in range(80)]
    r_sig = validation.evaluate_permutation_test(strong_signal, n_permutations=300, seed=42)
    assert r_sig["passed"] is True
    assert r_sig["p_value"] < 0.05
    assert r_sig["orders_enabled"] is False


def test_news_uses_real_availability_timestamp_never_retroactive_published_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    src = {"id": "reuters", "name": "Reuters", "kind": "rss", "region": "global"}

    t_0900 = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)  # 09:00 BRT
    t_1000 = t_0900 + timedelta(hours=1)                         # 10:00 BRT
    t_1015 = t_0900 + timedelta(hours=1, minutes=15)             # 10:15 BRT

    # Notícia A: publicada e ingerida às 09:30
    news.ingest(
        [{"title": "Oil rises on OPEC guidance", "url": "https://ex.com/a", "published": t_0900 + timedelta(minutes=30)}],
        src,
        t_0900 + timedelta(minutes=30),
    )
    # Notícia B: publicada retroativamente às 09:05, mas SÓ CHEGOU no feed às 10:15!
    news.ingest(
        [{"title": "Fed signals surprise rate hike", "url": "https://ex.com/b", "published": t_0900 + timedelta(minutes=5)}],
        src,
        t_1015,
    )

    # Em as_of=10:00, a notícia B (available_at=10:15) NÃO pode aparecer mesmo tendo published_at=09:05!
    at_1000 = news.list_news(as_of=t_1000.isoformat())
    assert at_1000["count"] == 1
    assert at_1000["items"][0]["url"] == "https://ex.com/a"
    assert at_1000["items"][0]["available_at"] == (t_0900 + timedelta(minutes=30)).isoformat()

    # Em as_of=10:15, a notícia B aparece em PRIMEIRO (ordenado por available_at=10:15 > 09:30)
    at_1015 = news.list_news(as_of=t_1015.isoformat())
    assert at_1015["count"] == 2
    assert at_1015["items"][0]["url"] == "https://ex.com/b"
    assert at_1015["items"][0]["fetched_at"] == t_1015.isoformat()
    assert at_1015["items"][0]["available_at"] == t_1015.isoformat()

    # Filtro `since=10:00` retorna a notícia B (chegou às 10:15) e NÃO a A (chegou às 09:30)
    since_1000 = news.list_news(since=t_1000.isoformat())
    assert since_1000["count"] == 1
    assert since_1000["items"][0]["url"] == "https://ex.com/b"


def test_forward_journal_reactions_respect_real_availability_and_as_of_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "data"))
    brt = timezone(timedelta(hours=-3))

    bars = [
        {"timestamp": datetime(2026, 12, 11, 10, 0, tzinfo=brt).isoformat(), "open": 130000.0, "high": 130020.0, "low": 129980.0, "close": 130000.0},
        {"timestamp": datetime(2026, 12, 11, 10, 3, tzinfo=brt).isoformat(), "open": 130000.0, "high": 130120.0, "low": 129990.0, "close": 130100.0},
        {"timestamp": datetime(2026, 12, 11, 10, 8, tzinfo=brt).isoformat(), "open": 130100.0, "high": 130250.0, "low": 130080.0, "close": 130200.0},
        {"timestamp": datetime(2026, 12, 11, 10, 18, tzinfo=brt).isoformat(), "open": 130200.0, "high": 130350.0, "low": 130180.0, "close": 130300.0},
        {"timestamp": datetime(2026, 12, 11, 11, 3, tzinfo=brt).isoformat(), "open": 130300.0, "high": 130450.0, "low": 130280.0, "close": 130400.0},
    ]
    sched = datetime(2026, 12, 11, 10, 0, tzinfo=brt).isoformat()
    avail = datetime(2026, 12, 11, 10, 3, tzinfo=brt).isoformat()  # Dado oficial só chegou às 10:03!

    # 1. Antes da disponibilidade real (as_of=10:01) -> bloqueado (zero vazamento de evento futuro)
    early = forward_journal.capture_event_reactions_from_bars(
        event_uid="ipca-2026-12",
        instrument="WIN",
        scheduled_at=sched,
        available_at=avail,
        as_of=datetime(2026, 12, 11, 10, 1, tzinfo=brt).isoformat(),
        bars=bars,
    )
    assert early["recorded"] == 0
    assert early["reason"] == "event_not_yet_available"

    # 2. Em as_of=10:10 -> ancora no preço das 10:03 (130100, não 130000!) e captura apenas 5m (10:08), sem vazar 15m/60m futuros!
    mid = forward_journal.capture_event_reactions_from_bars(
        event_uid="ipca-2026-12",
        instrument="WIN",
        scheduled_at=sched,
        available_at=avail,
        as_of=datetime(2026, 12, 11, 10, 10, tzinfo=brt).isoformat(),
        bars=bars,
    )
    assert mid["recorded"] == 1
    assert mid["available_at"] == avail
    assert mid["horizons"][0]["horizon_minutes"] == 5
    # Retorno ancorado em 130100 -> 130200 (+7.6864 bps), e NÃO em 130000 (+15.38 bps)
    assert mid["horizons"][0]["return_bps"] == pytest.approx(((130200.0 - 130100.0) / 130100.0) * 10_000.0, abs=1e-3)

    # 3. Sumário com as_of anterior à observação (10:05) não vaza a reação observada às 10:08
    s_before = forward_journal.summarize_conditional_reactions("WIN", as_of=datetime(2026, 12, 11, 10, 5, tzinfo=brt).isoformat())
    s_after = forward_journal.summarize_conditional_reactions("WIN", as_of=datetime(2026, 12, 11, 10, 9, tzinfo=brt).isoformat())
    assert s_before["horizons"]["5"]["count"] == 0
    assert s_after["horizons"]["5"]["count"] == 1

    # 4. record_market_reaction recusa observed_at anterior a available_at (fail-closed)
    with pytest.raises(ValueError, match="vazamento temporal"):
        forward_journal.record_market_reaction({
            "event_uid": "bad-leak",
            "instrument": "WIN",
            "horizon_minutes": 5,
            "available_at": avail,
            "observed_at": sched,
            "baseline_price": 130100.0,
            "observed_price": 130200.0,
        })
