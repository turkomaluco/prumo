"""Testes completos dos Blocos A, B, C e D da versão 0.4.0 (execução, validação, macro, notícias, feed e sentimento)."""
from __future__ import annotations

import json
import math
import random
import threading
import time
import urllib.request
from datetime import date, datetime, timezone
from http.server import ThreadingHTTPServer

from prumo_engine import (
    execution_model,
    feed_adapter,
    forward_journal,
    macro_bcb,
    news,
    sentiment,
    server,
    validation,
)


def test_execution_model_slippage_and_unified_backtest() -> None:
    spec = execution_model.get_contract_spec("WIN", {"per_contract_fee": 0.25, "validated": True})
    assert spec.tick_size == 5.0
    assert spec.point_value == 0.20
    slip = execution_model.estimate_slippage_points(spread_ticks=1.0, volatility_pct=0.05, tick_size=5.0, price=130000.0)
    assert slip >= 5.0 and slip % 5.0 == 0.0

    bars = [
        {"timestamp": f"2026-12-04T10:{i:02d}:00-03:00", "open": 130000 + i * 20, "high": 130060 + i * 20,
         "low": 129980 + i * 20, "close": 130030 + i * 20, "volatility_pct": 0.03}
        for i in range(40)
    ]
    signals = [
        {"bar_index": 2, "side": "compra", "stop_price": 129800.0, "target_price": 130300.0},
        {"bar_index": 20, "side": "compra", "stop_price": 130100.0, "target_price": 130700.0},
    ]
    res = execution_model.run_unified_backtest(bars, signals, symbol="WIN", spec_overrides={"per_contract_fee": 0.25})
    assert res["orders_enabled"] is False
    assert res["trades_count"] >= 1
    assert all(t["slippage_in_pts"] >= 5.0 for t in res["trades"])


def test_forward_journal_reactions_and_backup(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    rec = forward_journal.record_forward_decision({
        "symbol": "WDO", "side": "compra", "strategy_id": "trend_pullback",
        "strategy_hash": "abc123", "entry_price_ref": 5800.0, "stop_price": 5790.0,
        "target_price": 5820.0, "decision": "CANDIDATO_A_ENTRADA",
    })
    assert rec["status"] == "PENDING"
    resolved = forward_journal.resolve_forward_decision(rec["decision_id"], 5800.5, 5815.0, 145.0, "target")
    assert resolved["status"] == "RESOLVED"

    # Reações 5/15/60 min
    forward_journal.record_market_reaction({"event_uid": "copom-1", "instrument": "WDO", "horizon_minutes": 5, "baseline_price": 5800.0, "observed_price": 5810.0, "realized_volatility": 0.012})
    forward_journal.record_market_reaction({"event_uid": "copom-1", "instrument": "WDO", "horizon_minutes": 15, "baseline_price": 5800.0, "observed_price": 5820.0, "realized_volatility": 0.015})
    forward_journal.record_market_reaction({"event_uid": "copom-1", "instrument": "WDO", "horizon_minutes": 60, "baseline_price": 5800.0, "observed_price": 5795.0, "realized_volatility": 0.018})
    summary = forward_journal.summarize_conditional_reactions("WDO")
    assert summary["horizons"]["5"]["count"] == 1
    assert summary["continuation_5m_to_15m"]["continuation_rate"] == 1.0
    assert summary["continuation_5m_to_60m"]["reversal_rate"] == 1.0

    bkp = forward_journal.backup_database()
    assert bkp["ok"] is True and bkp["size_bytes"] > 0


def test_validation_cpcv_pbo_psr_dsr_mintrl() -> None:
    rng = random.Random(42)
    strong = [0.004 + rng.gauss(0, 0.002) for _ in range(60)]
    suite = validation.full_validation_suite(strong, n_trials=4)
    assert suite["psr"]["psr"] > 0.99
    assert suite["dsr"]["dsr"] > 0.95
    assert suite["min_trl"]["sufficient"] is True
    assert suite["cpcv"]["n_paths"] == 15
    assert suite["cpcv"]["positive_path_rate"] == 1.0

    # PBO: 1 modelo forte + 5 ruídos => PBO baixo
    matrix = [[strong[t]] + [rng.gauss(0, 0.005) for _ in range(5)] for t in range(len(strong))]
    pbo = validation.probability_of_backtest_overfitting(matrix, n_subperiods=6)
    assert pbo["pbo"] <= 0.25
    assert pbo["overfitting_risk"] == "BAIXO"


def test_macro_10y_window_split_and_surprises(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    windows = macro_bcb.split_date_windows(date(2005, 1, 1), date(2026, 12, 1))
    assert len(windows) == 3
    assert all((w[1] - w[0]).days <= macro_bcb.MAX_SPAN_DAYS for w in windows)

    for i, (act, foc) in enumerate([(0.50, 0.45), (0.40, 0.42), (0.60, 0.50), (0.85, 0.55)]):
        s = macro_bcb.record_macro_surprise("IPCA", f"2026-0{i+1}-01", act, foc)
    assert s["surprise"] == 0.3
    assert s["surprise_zscore"] is not None
    assert s["orders_enabled"] is False
    listed = macro_bcb.list_macro_surprises("IPCA")
    assert listed["count"] == 4

    # Zero look-ahead: regravar uma data antiga não pode usar surpresas futuras no z-score
    old_rec = macro_bcb.record_macro_surprise("IPCA", "2026-01-01", 0.50, 0.45)
    assert old_rec["surprise_zscore"] is None

    # Segurança SSRF/HTTPS: bloqueia HTTP em texto claro, credenciais na URL e hosts fora da allowlist BCB
    import pytest
    for bad_url in (
        "http://api.bcb.gov.br/dados/serie/bcdata.sgs.433/dados",
        "https://user:pass@api.bcb.gov.br/dados",
        "https://evil.example.com/dados",
    ):
        with pytest.raises(ValueError):
            macro_bcb._validate_bcb_url(bad_url)


def test_feed_adapter_and_sentiment() -> None:
    adapter = feed_adapter.DeterministicReplayAdapter([
        feed_adapter.TickEvent("WIN", 130000.0, 10.0, "2026-12-04T10:00:00-03:00", 129995.0, 130000.0, 1.0)
    ])
    adapter.connect()
    adapter.subscribe("WIN")
    ticks = adapter.poll_ticks()
    assert len(ticks) == 1 and ticks[0].symbol == "WIN"
    assert feed_adapter.ProfitDLLAdapter().health()["orders_enabled"] is False

    s_pos = sentiment.classify_sentiment("Ibovespa sobe forte com otimismo após acordo e corte de juros")
    s_neg = sentiment.classify_sentiment("Dólar dispara e bolsa desaba com crise e risco fiscal")
    assert s_pos["label"] == "POSITIVO" and s_pos["context_only"] is True
    assert s_neg["label"] == "NEGATIVO" and s_neg["context_only"] is True


def test_news_stale_warning_and_age(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path))
    st = news.news_status()
    assert st["stale"] is True
    assert st["warning"] == "DADOS DE NOTÍCIAS DESATUALIZADAS"
    assert st["last_success_age_seconds"] is None
