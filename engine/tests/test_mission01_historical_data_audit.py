"""Testes automatizados da Missão 01 — Auditoria e Preparação da Base Histórica.

Valida em fixtures sintéticas isoladas (`tmp_path`) e em leitura somente-leitura do artefato
JSON gerado (`research/mission01_data_audit/mission01_historical_audit_seed42.json`):
1. Detecção de formato/encoding/delimitador/origem/granularidade (MT5 OHLCV, MT5 Ticks ms, ProfitChart M1/D1).
2. Parsing numérico PT-BR (milhar '.', decimal ',') e grade oficial de tick B3.
3. Detecção de duplicatas, violações OHLC, preços fora da grade de tick, ordem reversa,
   barras fora do pregão regular e pregões incompletos.
4. Auditoria streaming PyArrow de ticks (Bid/Ask ausentes, crossed book, regressão de timestamp,
   duplicatas consecutivas, grade de 5 pts).
5. Comprovação de duplicação 100% de arquivos divididos vs. consolidado e matriz de overlaps.
6. Recusa de compatibilidade para merge direto quando há defasagem multiplicativa de rollover.
7. Verificação das invariantes de governança no relatório JSON gerado (AGUARDAR, orders_enabled=False,
   WDO bloqueado, base_approved_for_alpha=False, pico RSS << 2.560 MB).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MISSION01_DIR = REPO_ROOT / "research" / "mission01_data_audit"
if str(MISSION01_DIR) not in sys.path:
    sys.path.insert(0, str(MISSION01_DIR))

import audit_historical_base as ahb  # noqa: E402


def test_parse_ptbr_number_and_tick_grid() -> None:
    assert ahb.parse_ptbr_number("5.731,000") == pytest.approx(5731.0)
    assert ahb.parse_ptbr_number("170.925") == pytest.approx(170925.0)
    assert ahb.parse_ptbr_number("72.047.005,50") == pytest.approx(72047005.50)
    assert ahb.parse_ptbr_number("25.336") == pytest.approx(25336.0)
    assert ahb.is_on_tick_grid(170925.0, 5.0) is True
    assert ahb.is_on_tick_grid(170924.0, 5.0) is False
    assert ahb.is_on_tick_grid(5731.5, 0.5) is True
    assert ahb.is_on_tick_grid(5731.235, 0.5) is False


def test_sniff_and_audit_mt5_and_profitchart_ohlcv_anomalies(tmp_path: Path) -> None:
    # 1) MT5 OHLCV M1 com duplicata, violação OHLC, preço off-tick e barra pós-18:25
    mt5_csv = tmp_path / "WIN$_M1_test.csv"
    mt5_csv.write_text(
        "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>\n"
        "2025.05.05\t09:00:00\t130001\t130050\t129950\t130020\t100\t500\t1\n"
        "2025.05.05\t09:01:00\t130020\t129900\t130010\t130015\t100\t500\t1\n"  # OHLC inválido (high < low)
        "2025.05.05\t09:01:00\t130020\t130050\t130000\t130025\t100\t500\t1\n"  # timestamp duplicado
        "2025.05.05\t18:31:00\t130025\t130050\t130000\t130030\t100\t500\t1\n",  # fora do pregão regular WIN
        encoding="utf-8",
    )
    meta_mt5 = ahb.sniff_csv_format(mt5_csv)
    assert meta_mt5["origin"] == "MT5_OHLCV_EXPORT"
    assert meta_mt5["granularity"] == "M1"
    assert meta_mt5["symbol"] == "WIN"
    res_mt5 = ahb.audit_ohlcv_csv_streaming(mt5_csv, meta_mt5)
    assert res_mt5["valid_rows"] == 4
    assert res_mt5["duplicate_timestamps"] == 1
    assert res_mt5["ohlc_violations"] == 1
    assert res_mt5["outside_regular_session_rows"] == 1
    assert res_mt5["off_tick_rows"] == 1  # 130001 fora da grade de 5 pts

    # 2) ProfitChart cp1252 ordem reversa M5 + Diário
    pc_m5 = tmp_path / "WINFUT_F_0_5min_test.csv"
    pc_m5.write_bytes(
        (
            "Ativo;Data;Hora;Abertura;Máximo;Mínimo;Fechamento;Volume;Quantidade\n"
            "WINFUT;05/05/2025;09:10:00;130.100;130.150;130.080;130.120;1.000.000,00;1.200\n"
            "WINFUT;05/05/2025;09:05:00;130.050;130.110;130.040;130.100;900.000,00;1.100\n"
            "WINFUT;05/05/2025;09:00:00;130.000;130.060;129.990;130.050;800.000,00;1.000\n"
        ).encode("cp1252")
    )
    meta_pc = ahb.sniff_csv_format(pc_m5)
    assert meta_pc["encoding"] == "cp1252"
    assert meta_pc["origin"] == "PROFITCHART_NELOGICA_EXPORT"
    assert meta_pc["granularity"] == "M5"
    res_pc = ahb.audit_ohlcv_csv_streaming(pc_m5, meta_pc)
    assert res_pc["sort_order"] == "descending_reverse_chronological"
    assert res_pc["valid_rows"] == 3
    assert res_pc["ohlc_violations"] == 0
    assert res_pc["off_tick_rows"] == 0


def test_audit_mt5_ticks_streaming_detects_no_bbo_crossed_book_and_regressions(tmp_path: Path) -> None:
    tick_csv = tmp_path / "WIN$_ticks_test.csv"
    tick_csv.write_text(
        "<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>\n"
        "2026.12.04\t09:05:00.100\t\t\t172745\t4.00000000\t56\n"
        "2026.12.04\t09:05:00.100\t\t\t172745\t4.00000000\t56\n"  # duplicata consecutiva exata
        "2026.12.04\t09:04:59.900\t172760\t172750\t172752\t2.00000000\t56\n"  # regressão + crossed book + off-tick 172752
        "2026.12.04\t18:30:00.000\t\t\t172750\t1.00000000\t56\n",  # fora do pregão regular WIN (>18:25)
        encoding="utf-8",
    )
    meta = ahb.sniff_csv_format(tick_csv)
    assert meta["origin"] == "MT5_TICKS_EXPORT"
    assert meta["granularity"] == "TICK_MS"

    res = ahb.audit_mt5_ticks_csv_streaming(tick_csv, meta)
    assert res["total_rows"] == 4
    assert res["valid_rows"] == 4
    assert res["exact_consecutive_duplicates"] == 1
    assert res["timestamp_regressions"] == 1
    assert res["crossed_book_rows"] == 1
    assert res["off_tick_last_rows"] == 1
    assert res["outside_regular_session_rows"] == 1
    assert res["holdout_overlap"]["intersects_expanded_holdout"] is True


def test_split_vs_consolidated_and_rollover_incompatibility_guard(tmp_path: Path) -> None:
    # Comprova detecção de duplicação 100% entre splits e consolidado
    hdr = "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>\n"
    r1 = "2021.12.20\t09:03:00\t186224\t186528\t186137\t186363\t10\t20\t1\n"
    r2 = "2022.01.03\t09:00:00\t184826\t184878\t184661\t184765\t10\t20\t1\n"
    r3 = "2024.01.02\t09:00:00\t189853\t189874\t189713\t189755\t10\t20\t1\n"
    (tmp_path / "WIN$_M1_202112200903_202612181831.csv").write_text(hdr + r1 + r2 + r3, encoding="utf-8")
    (tmp_path / "WIN$_M1_202112200903_202112301824.csv").write_text(hdr + r1, encoding="utf-8")
    (tmp_path / "WIN$_M1_202201030900_202312281824.csv").write_text(hdr + r2, encoding="utf-8")
    (tmp_path / "WIN$_M1_202401020900_202612181831.csv").write_text(hdr + r3, encoding="utf-8")

    split_res = ahb.verify_win_m1_split_vs_consolidated(tmp_path)
    assert split_res["checked"] is True
    assert split_res["exact_row_by_row_match"] is True
    assert split_res["consolidated_data_rows"] == 3

    # Comprova recusa de merge direto entre séries com fator multiplicativo de rolagem (1.01825x)
    import math
    series_a = {
        f"2026-06-01 09:{m:02d}:00": (round((130000.0 + 400.0 * math.sin(m * 0.7)) * 1.01825, 2), 100.0)
        for m in range(30)
    }
    series_b = {
        f"2026-06-01 09:{m:02d}:00": (round(130000.0 + 400.0 * math.sin(m * 0.7), 2), 100.0)
        for m in range(30)
    }
    cmp_res = ahb._compare_close_series(series_a, series_b)
    assert cmp_res["common_bars"] == 30
    assert cmp_res["compatible_for_direct_merge"] is False
    assert cmp_res["intraday_log_return_corr"] > 0.9999
    assert cmp_res["mean_abs_price_diff"] > 2000.0


def test_mission01_audit_json_artifact_preserves_governance_locks() -> None:
    artifact = MISSION01_DIR / "mission01_historical_audit_seed42.json"
    if not artifact.is_file():
        pytest.skip("Artefato JSON da Missão 01 ausente")
    data = json.loads(artifact.read_text(encoding="utf-8"))
    assert data["seed"] == 42
    assert data["operational_decision"] == "AGUARDAR"
    assert data["orders_enabled"] is False
    assert data["entry_permitted"] is False
    assert data["fail_closed"] is True
    assert data["wdo_costs_validated"] is False
    assert data["base_approved_for_alpha"] is False
    assert data["files_count"] == 15
    assert data["win_m1_split_vs_consolidated"]["exact_row_by_row_match"] is True
    assert data["hardware_metrics"]["peak_rss_mb"] < 2560.0
    assert data["findings_summary"].get("CRÍTICO", 0) >= 4
