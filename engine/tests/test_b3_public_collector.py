"""Testes offline (fixtures locais, zero internet) do Coletor Público B3/BCB e prova ponta-a-ponta L2/Drift."""
from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from prumo_engine import (
    b3_public_collector,
    drift_monitor,
    execution_model,
    feed_adapter,
    microstructure,
    safety,
)

BRT = timezone(timedelta(hours=-3))


def _make_nested_sprd_zip(xml_text: str, inner_name: str = "BVBG.187.01_20261204.xml") -> bytes:
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_DEFLATED) as z2:
        z2.writestr(inner_name, xml_text.encode("utf-8"))
    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, "w", compression=zipfile.ZIP_DEFLATED) as z1:
        z1.writestr("SPRD261204.zip", inner_buf.getvalue())
    return outer_buf.getvalue()


SAMPLE_BVBG_XML = """<?xml version="1.0" encoding="utf-8"?>
<Document xmlns="urn:bvmf.217.01.xsd">
  <PricRpt>
    <TradDt><Dt>2026-12-04</Dt></TradDt>
    <SctyId><TckrSymb>WINZ26</TckrSymb></SctyId>
    <FinInstrmAttrbts>
      <OpnIntrst>1326453</OpnIntrst>
      <FrstPric>171160</FrstPric>
      <MinPric>170285</MinPric>
      <MaxPric>172635</MaxPric>
      <TradAvrgPric>171585</TradAvrgPric>
      <LastPric>170965</LastPric>
      <RglrTxsQty>5423401</RglrTxsQty>
      <AdjstdQt>170810.0</AdjstdQt>
      <PrvsAdjstdQt>171200.0</PrvsAdjstdQt>
    </FinInstrmAttrbts>
  </PricRpt>
  <PricRpt>
    <TradDt><Dt>2026-12-04</Dt></TradDt>
    <SctyId><TckrSymb>WDOF27</TckrSymb></SctyId>
    <FinInstrmAttrbts>
      <OpnIntrst>820100</OpnIntrst>
      <FrstPric>5725.0</FrstPric>
      <MinPric>5710.0</MinPric>
      <MaxPric>5745.0</MaxPric>
      <TradAvrgPric>5728.5</TradAvrgPric>
      <LastPric>5730.0</LastPric>
      <RglrTxsQty>910200</RglrTxsQty>
      <AdjstdQt>5731.25</AdjstdQt>
    </FinInstrmAttrbts>
  </PricRpt>
  <PricRpt>
    <TradDt><Dt>2026-12-04</Dt></TradDt>
    <SctyId><TckrSymb>WDOF27C005800</TckrSymb></SctyId>
    <FinInstrmAttrbts>
      <OpnIntrst>120</OpnIntrst>
      <LastPric>66</LastPric>
    </FinInstrmAttrbts>
  </PricRpt>
  <PricRpt>
    <TradDt><Dt>2026-12-04</Dt></TradDt>
    <SctyId><TckrSymb>DI1F27</TckrSymb></SctyId>
    <FinInstrmAttrbts>
      <OpnIntrst>9047235</OpnIntrst>
      <FrstPric>13.67</FrstPric>
      <MinPric>13.658</MinPric>
      <MaxPric>13.67</MaxPric>
      <LastPric>13.663</LastPric>
      <AdjstdQt>99038.99</AdjstdQt>
      <AdjstdQtTax>13.664</AdjstdQtTax>
    </FinInstrmAttrbts>
  </PricRpt>
  <PricRpt>
    <TradDt><Dt>2026-12-04</Dt></TradDt>
    <SctyId><TckrSymb>DI1F31</TckrSymb></SctyId>
    <FinInstrmAttrbts>
      <OpnIntrst>2868219</OpnIntrst>
      <FrstPric>14.22</FrstPric>
      <MinPric>14.085</MinPric>
      <MaxPric>14.365</MaxPric>
      <LastPric>14.16</LastPric>
      <AdjstdQt>61200.50</AdjstdQt>
      <AdjstdQtTax>14.180</AdjstdQtTax>
    </FinInstrmAttrbts>
  </PricRpt>
</Document>
"""


def test_b3_public_https_allowlist_blocks_http_credentials_and_foreign_hosts() -> None:
    ok_url = "https://www.b3.com.br/pesquisapregao/download?filelist=SPRD261204.zip"
    assert b3_public_collector.validate_public_https_url(ok_url) == ok_url
    assert b3_public_collector.validate_public_https_url(
        "https://api.bcb.gov.br/dados/serie/bcdata.sgs.1/dados?formato=json"
    ).startswith("https://api.bcb.gov.br")

    with pytest.raises(ValueError, match="HTTPS"):
        b3_public_collector.validate_public_https_url("http://www.b3.com.br/pesquisapregao/download")
    with pytest.raises(ValueError, match="Credenciais"):
        b3_public_collector.validate_public_https_url("https://user:pass@www.b3.com.br/pesquisapregao/download")
    with pytest.raises(ValueError, match="allowlist"):
        b3_public_collector.validate_public_https_url("https://evil.example.com/SPRD261204.zip")


def test_b3_sprd_streaming_parser_hygiene_and_parquet_roundtrip(tmp_path: Path) -> None:
    raw_zip = _make_nested_sprd_zip(SAMPLE_BVBG_XML)
    rows = b3_public_collector.parse_b3_sprd_zip_bytes(raw_zip, expected_trade_date="2026-12-04")

    # Opções como WDOF27C005800 devem ser excluídas; apenas futuros WIN/WDO/DI1 permanecem
    tickers = [r["ticker"] for r in rows]
    assert tickers == ["WINZ26", "WDOF27", "DI1F27", "DI1F31"]
    win_row = rows[0]
    assert win_row["open_interest"] == 1326453
    assert win_row["settlement_price"] == 170810.0
    assert rows[2]["settlement_rate_pct"] == pytest.approx(13.664, abs=1e-6)
    assert rows[3]["settlement_rate_pct"] == pytest.approx(14.180, abs=1e-6)

    audit_clean = b3_public_collector.audit_b3_session_rows("2026-12-04", rows)
    assert audit_clean["clean"] is True
    assert audit_clean["orders_enabled"] is False

    # Higiene fail-closed bloqueia fim de semana, duplicata e OHLC inválido
    audit_weekend = b3_public_collector.audit_b3_session_rows("2026-12-05", rows)
    assert audit_weekend["clean"] is False
    assert any("non_trading_day" in r for r in audit_weekend["reasons"])

    dup_rows = rows + [dict(win_row)]
    audit_dup = b3_public_collector.audit_b3_session_rows("2026-12-04", dup_rows)
    assert audit_dup["clean"] is False
    assert any("duplicate_tickers" in r for r in audit_dup["reasons"])

    bad_ohlc = [dict(win_row, high_price=169000.0, low_price=171000.0)]
    audit_bad_ohlc = b3_public_collector.audit_b3_session_rows("2026-12-04", bad_ohlc)
    assert audit_bad_ohlc["clean"] is False
    assert any("invalid_ohlc" in r for r in audit_bad_ohlc["reasons"])

    # BCB SGS JSON parser
    bcb_json = json.dumps([
        {"data": "03/12/2026", "valor": "5.7120"},
        {"data": "04/12/2026", "valor": "5.7305"},
    ]).encode("utf-8")
    ptax_rows = b3_public_collector.parse_bcb_sgs_json(bcb_json, "PTAX")
    assert len(ptax_rows) == 2
    assert ptax_rows[-1] == {"trade_date": "2026-12-04", "series": "PTAX", "value": 5.7305}

    # Compactação ZSTD Parquet + manifesto SHA-256 + leitura seletiva
    store_root = tmp_path / "b3_public"
    manifest = b3_public_collector.compact_b3_public_to_parquet(
        store_root=store_root,
        clean_derivative_rows=audit_clean["valid_rows"],
        bcb_rows=ptax_rows,
        session_audits={"2026-12-04": {k: v for k, v in audit_clean.items() if k != "valid_rows"}},
        raw_hashes={"B3_SPRD_2026-12-04": "a" * 64, "BCB_PTAX": "b" * 64},
        duckdb_memory_limit="1GB",
    )
    assert manifest["clean_sessions_count"] == 1
    assert manifest["orders_enabled"] is False
    assert manifest["fail_closed"] is True
    assert len(manifest["dataset_sha256"]) == 64

    loaded_win = b3_public_collector.query_b3_public_derivatives(store_root, root_symbols=("WIN",))
    assert len(loaded_win) == 1 and loaded_win[0]["ticker"] == "WINZ26"
    loaded_macro = b3_public_collector.query_bcb_public_macro(store_root)
    assert len(loaded_macro) == 2


def test_end_to_end_obi_ofi_slippage_page_hinkley_and_fail_closed_blocks() -> None:
    """Comprova OBI, OFI, slippage adverso, Page-Hinkley e bloqueio imediato por costs_validated=False ou drift."""
    eng = microstructure.RollingMicrostructureEngine(window_ticks=50)
    t0 = datetime(2026, 12, 4, 10, 0, 0, tzinfo=BRT)
    for i in range(25):
        ts = (t0 + timedelta(seconds=i)).isoformat()
        eng.on_tick(
            feed_adapter.TickEvent(
                symbol="WIN",
                price=171005.0,
                volume=15.0,
                timestamp=ts,
                bid=171000.0,
                ask=171005.0,
                source="fixture_l2",
            )
        )
    book = feed_adapter.BookSnapshot(
        symbol="WIN",
        timestamp=(t0 + timedelta(seconds=25)).isoformat(),
        bids=((171000.0, 400.0), (170995.0, 250.0)),
        asks=((171005.0, 80.0), (171010.0, 70.0)),
        source="fixture_l2",
    )
    sig = eng.evaluate_signal("WIN", book, reference_now=t0 + timedelta(seconds=25), min_ticks=15)
    assert sig["book"]["obi_depth"] > 0.5
    assert sig["flow"]["ofi"] > 0.5
    assert sig["entry_permitted"] is False
    assert sig["orders_enabled"] is False

    # Slippage adverso + penalidade de latência
    lat_pts = execution_model.estimate_latency_penalty_points(
        latency_ms=80.0, volatility_pct=0.015, price=171000.0, tick_size=5.0
    )
    assert lat_pts >= 0.0
    slip_pts = execution_model.estimate_slippage_points(
        volatility_pct=0.015, price=171000.0, tick_size=5.0, spread_ticks=1.0
    )
    assert slip_pts >= 5.0

    # Page-Hinkley detecta queda persistente de retorno líquido
    # 20 trades bons (+12) seguidos de 20 trades ruins (-15) -> dispara drift sequencial
    seq_trades = [{"net_pnl": 12.0, "slippage_pts": 5.0}] * 20 + [{"net_pnl": -15.0, "slippage_pts": 5.0}] * 20
    drift = drift_monitor.evaluate_execution_drift(
        baseline={"expected_win_rate": 0.55, "expected_avg_pnl": 8.0, "expected_slippage_pts": 5.0},
        observed_trades=seq_trades,
        min_sample=20,
    )
    assert drift["status"] == "DRIFT_ALERT"
    assert drift["drift_detected"] is True
    assert drift["sequential_decay"]["decay_detected"] is True
    assert drift["sequential_decay"]["page_hinkley"]["triggered"] is True

    # Portão determinístico bloqueia IMEDIATAMENTE quando costs_validated=False ou quando drift dispara
    base_good_evidence = {
        "real_market_data": True,
        "feed_healthy": True,
        "feed_age_ms": 50,
        "max_feed_age_ms": 2000,
        "out_of_sample_validated": True,
        "calibrated_probability": True,
        "positive_net_edge": True,
        "costs_validated_for_contract": True,
        "risk_limits_ok": True,
        "kill_switch_active": False,
        "manual_arming_active": True,
        "drift_clear": True,
        "data_integrity_ok": True,
    }
    g_unvalidated = safety.evaluate_gate({**base_good_evidence, "costs_validated_for_contract": False})
    assert g_unvalidated["decision"] == "BLOQUEADO"
    assert g_unvalidated["entry_permitted"] is False

    g_drift = safety.evaluate_gate(base_good_evidence, server_drift_detected=bool(drift["drift_detected"]))
    assert g_drift["decision"] == "BLOQUEADO"
    assert g_drift["entry_permitted"] is False
    assert any("drift" in b.lower() or "edge decay" in b.lower() for b in g_drift["blockers"])
