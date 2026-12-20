"""Suíte de testes automatizados da Missão 02 — Base Histórica Canônica do PRUMO QUANT.

Cobre as 12 categorias exigidas pela Entrega F da Missão 02:
1. Idempotência
2. Duplicação de arquivos (e preservação/classificação de duplicatas de ticks)
3. Holdout (proteção fail-closed + log JSONL auditável + proibição de fallback silencioso)
4. Truncamento silencioso
5. Política de rollover (e trava constitucional WDO.costs_validated=False)
6. Off-tick (grade B3 WIN 5 pts / WDO 0,5 pt)
7. Unidades de volume (MT5 contratos/tickvol vs ProfitChart financeiro R$/contratos)
8. Timestamp (BRT -> UTC, ordenação reversa ProfitChart, normalização ms, validação estrita)
9. Dados inválidos (OHLC, NaN/<=0, colunas ausentes, pós-fechamento, duplicatas intra-arquivo)
10. Falhas de ingestão (diretório ausente, pasta vazia, arquivo vazio, merge cross-origin)
11. Reprodutibilidade determinística (seed=42, SHA-256 idêntico em dois builds limpos)
12. Integridade imutável dos originais (SHA-256, tamanho e mtime inalterados) + invariantes do catálogo real.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
M01_DIR = REPO_ROOT / "research" / "mission01_data_audit"
M02_DIR = REPO_ROOT / "research" / "mission02_canonical_base"
for _p in (M01_DIR, M02_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import audit_historical_base as m01  # noqa: E402
import canonical_pipeline as cp  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers de fixtures sintéticas isoladas (sem tocar nos dados reais)
# ---------------------------------------------------------------------------

def _write_mt5_m1_csv(path: Path, rows: list[str]) -> Path:
    header = "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>\n"
    path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return path


def _write_profitchart_m5_csv(path: Path, rows: list[str]) -> Path:
    header = "Ativo;Data;Hora;Abertura;Máximo;Mínimo;Fechamento;Volume;Quantidade\n"
    path.write_bytes((header + "\n".join(rows) + "\n").encode("cp1252"))
    return path


def _write_mt5_ticks_csv(path: Path, rows: list[str]) -> Path:
    header = "<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>\n"
    path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return path


def _make_standard_fixture_dir(tmp_path: Path) -> Path:
    """Cria um mini-ecossistema fiel com MT5 M1 (WIN/WDO), ProfitChart M5 (reverse) e Ticks MT5."""
    d = tmp_path / "dados_fixture"
    d.mkdir(parents=True, exist_ok=True)

    # 1) MT5 WIN$ M1 consolidado (inclui linha válida, off-tick, e 1 barra pós-fechamento 18:31)
    win_rows = [
        "2025.05.05\t09:00:00\t135000\t135050\t134990\t135020\t120\t450\t0",
        "2025.05.05\t09:01:00\t135022\t135060\t135010\t135040\t110\t380\t0",  # 135022 off-tick
        "2025.05.05\t18:31:00\t135040\t135040\t135040\t135040\t1\t1\t0",      # fora pregão regular -> rejeitada
        "2026.01.08\t10:00:00\t140000\t140050\t139950\t140025\t90\t300\t0",   # dentro HOLDOUT_DEFAULT
        "2026.11.20\t10:00:00\t145000\t145050\t144950\t145020\t80\t250\t0",   # dentro EMBARGO_EXPANDED
        "2026.12.01\t10:00:00\t146000\t146050\t145950\t146010\t85\t260\t0",   # dentro HOLDOUT_EXPANDED
    ]
    _write_mt5_m1_csv(d / "WIN$_M1_202505050900_202612011000.csv", win_rows)

    # 2) MT5 WDO$ M1 (grade 0.5 pt; 5100.25 off-tick)
    wdo_rows = [
        "2025.05.05\t09:00:00\t5100.00\t5102.50\t5099.50\t5101.00\t200\t900\t0",
        "2025.05.05\t09:01:00\t5101.25\t5103.00\t5100.50\t5102.00\t180\t850\t0",  # off-tick
    ]
    _write_mt5_m1_csv(d / "WDO$_M1_202505050900_202505050901.csv", wdo_rows)

    # 3) ProfitChart M5 em ordem cronológica reversa, CP1252, pt-BR, volume em R$
    pc_rows = [
        "WINFUT;05/05/2025;09:05:00;135.020,00;135.100,00;135.000,00;135.080,00;12.345.678,90;450",
        "WINFUT;05/05/2025;09:00:00;135.000,00;135.050,00;134.990,00;135.020,00;10.000.000,50;390",
    ]
    _write_profitchart_m5_csv(d / "WINFUT_F_0_5min_05-05-2025_05-05-2025.csv", pc_rows)

    # 4) MT5 Ticks (com UNIQUE_MS, EXACT_CONSECUTIVE_DUPLICATE, SAME_MS_DISTINCT_EVENT e 1 tick sem .mmm)
    tick_rows = [
        "2025.05.05\t09:00:00.100\t\t\t135000\t5\t56",   # UNIQUE_MS
        "2025.05.05\t09:00:00.100\t\t\t135000\t5\t56",   # EXACT_CONSECUTIVE_DUPLICATE
        "2025.05.05\t09:00:00.100\t\t\t135005\t2\t56",   # SAME_MS_DISTINCT_EVENT
        "2025.05.05\t09:00:01\t\t\t135010\t1\t56",       # UNIQUE_MS (sem .mmm -> normalizado para .000)
    ]
    _write_mt5_ticks_csv(d / "WIN$_202505050900_202505050901.csv", tick_rows)
    return d


# ---------------------------------------------------------------------------
# 1. IDEMPOTÊNCIA
# ---------------------------------------------------------------------------

def test_01_idempotency_second_run_skips_and_preserves_hashes(tmp_path: Path) -> None:
    dados_dir = _make_standard_fixture_dir(tmp_path)
    store_root = tmp_path / "canonical_store"
    catalog_path = tmp_path / "canonical_catalog.json"

    cat1 = cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=store_root,
        catalog_path=catalog_path,
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    assert all(ev["action"] == "BUILT_CANONICAL" for ev in cat1["idempotency_events"])
    hashes_1 = {d["dataset_id"]: d["dataset_sha256"] for d in cat1["canonical_datasets"]}
    mtimes_1 = {
        str(p.relative_to(store_root)): p.stat().st_mtime_ns
        for p in sorted(store_root.rglob("*.parquet"))
    }

    cat2 = cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=store_root,
        catalog_path=catalog_path,
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    assert len(cat2["idempotency_events"]) == len(cat1["idempotency_events"])
    assert all(ev["action"] == "SKIPPED_IDEMPOTENT" for ev in cat2["idempotency_events"])
    hashes_2 = {d["dataset_id"]: d["dataset_sha256"] for d in cat2["canonical_datasets"]}
    mtimes_2 = {
        str(p.relative_to(store_root)): p.stat().st_mtime_ns
        for p in sorted(store_root.rglob("*.parquet"))
    }
    assert hashes_1 == hashes_2
    assert mtimes_1 == mtimes_2


# ---------------------------------------------------------------------------
# 2. DUPLICAÇÃO DE ARQUIVOS & PRESERVAÇÃO/CLASSIFICAÇÃO DE TICKS (ENTREGA D)
# ---------------------------------------------------------------------------

def test_02_redundant_splits_rejected_and_conflicting_overlap_blocked(tmp_path: Path) -> None:
    d = tmp_path / "dup_splits"
    d.mkdir()
    r1 = ["2021.12.20\t09:03:00\t105000\t105050\t104990\t105020\t10\t50\t0"]
    r2 = ["2022.01.03\t09:00:00\t106000\t106050\t105990\t106020\t10\t50\t0"]
    r3 = ["2024.01.02\t09:00:00\t130000\t130050\t129990\t130020\t10\t50\t0"]
    _write_mt5_m1_csv(d / "WIN$_M1_202112200903_202612181831.csv", r1 + r2 + r3)
    _write_mt5_m1_csv(d / "WIN$_M1_202112200903_202112301824.csv", r1)
    _write_mt5_m1_csv(d / "WIN$_M1_202201030900_202312281824.csv", r2)
    _write_mt5_m1_csv(d / "WIN$_M1_202401020900_202612181831.csv", r3)

    cat = cp.build_canonical_historical_base(
        dados_dir=d,
        store_root=tmp_path / "store",
        catalog_path=tmp_path / "cat.json",
        include_ticks_858mb=False,
        repo_root=tmp_path,
    )
    rej = {r["file_name"]: r["status"] for r in cat["rejected_sources"]}
    assert rej == {
        "WIN$_M1_202112200903_202112301824.csv": "REJECTED_REDUNDANT_FULL_DUPLICATE",
        "WIN$_M1_202201030900_202312281824.csv": "REJECTED_REDUNDANT_FULL_DUPLICATE",
        "WIN$_M1_202401020900_202612181831.csv": "REJECTED_REDUNDANT_FULL_DUPLICATE",
    }
    assert cat["canonical_datasets_count"] == 1
    assert cat["canonical_datasets"][0]["record_count"] == 3

    # Conflito de preço no overlap intra-origem deve bloquear em fail-closed
    row_a = [{"timestamp_utc": "2025-05-05T12:00:00+00:00", "close": 135000.0, "origin": "PROFITCHART_NELOGICA_EXPORT"}]
    row_b = [{"timestamp_utc": "2025-05-05T12:00:00+00:00", "close": 135050.0, "origin": "PROFITCHART_NELOGICA_EXPORT"}]
    with pytest.raises(cp.IngestionIntegrityError, match="Merge fail-closed bloqueado"):
        cp._merge_verified_same_origin_ohlcv(row_a, row_b, label_a="A", label_b="B")


def test_02b_tick_duplicates_never_deleted_and_properly_classified(tmp_path: Path) -> None:
    dados_dir = _make_standard_fixture_dir(tmp_path)
    cat = cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=tmp_path / "store",
        catalog_path=tmp_path / "cat.json",
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    tick_ds = next(d for d in cat["canonical_datasets"] if d["dataset_id"] == "DS-MT5-RAW-TICKS-WIN-v1")
    assert tick_ds["record_count"] == 4
    assert tick_ds["duplicate_policy"]["rows_dropped"] == 0
    assert tick_ds["duplicate_policy"]["classification_counts"] == {
        "UNIQUE_MS": 2,
        "EXACT_CONSECUTIVE_DUPLICATE": 1,
        "SAME_MS_DISTINCT_EVENT": 1,
    }
    assert tick_ds["quality_report"]["has_bbo"] is False


# ---------------------------------------------------------------------------
# 3. HOLDOUT FAIL-CLOSED (ENTREGA C)
# ---------------------------------------------------------------------------

def test_03_holdout_and_embargo_fail_closed_with_auditable_log_and_no_fallback(tmp_path: Path) -> None:
    dados_dir = _make_standard_fixture_dir(tmp_path)
    catalog_path = tmp_path / "cat.json"
    cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=tmp_path / "store",
        catalog_path=catalog_path,
        include_ticks_858mb=False,
        repo_root=tmp_path,
    )

    # Leitura ex-Holdout permitida
    ok = cp.read_canonical_dataset(
        catalog_path,
        dataset_id="DS-MT5-ADJ-M1-WIN-v1",
        start_date="2025-05-05",
        end_date="2025-05-05",
        usage="RESEARCH_RETURNS_EX_HOLDOUT",
    )
    assert ok["row_count"] == 2
    assert ok["orders_enabled"] is False
    assert ok["decision"] == "AGUARDAR"

    # Leitura invadindo HOLDOUT_DEFAULT -> bloqueada + evento JSONL
    with pytest.raises(cp.CanonicalHoldoutBlockedError, match="HOLDOUT_DEFAULT"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="2025-05-05",
            end_date="2026-01-10",
        )

    # Leitura invadindo EMBARGO_EXPANDED -> bloqueada mesmo com flag allow_sealed_holdout_once=True
    with pytest.raises(cp.CanonicalHoldoutBlockedError, match="EMBARGO_EXPANDED"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="2026-11-19",
            end_date="2026-11-23",
            allow_sealed_holdout_once=True,
            audit_reason="Tentativa invalida sobre zona de embargo selada",
        )

    # Leitura invadindo HOLDOUT_EXPANDED sem autorização -> bloqueada
    with pytest.raises(cp.CanonicalHoldoutBlockedError, match="HOLDOUT_EXPANDED"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="2026-11-24",
            end_date="2026-12-16",
        )

    audit_log = catalog_path.parent / "holdout_access_audit.jsonl"
    assert audit_log.is_file()
    events = [json.loads(line) for line in audit_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(events) == 3
    for ev in events:
        assert ev["event_type"] == "HOLDOUT_ACCESS_BLOCKED"
        assert ev["action"] == "BLOCKED_FAIL_CLOSED"
        assert ev["dataset_id"] == "DS-MT5-ADJ-M1-WIN-v1"
        assert ev["orders_enabled"] is False
        assert ev["fail_closed"] is True
        assert ev["reason"]


# ---------------------------------------------------------------------------
# 4. TRUNCAMENTO SILENCIOSO
# ---------------------------------------------------------------------------

def test_04_silent_truncation_detected_for_row_cap_and_leading_date_gap(tmp_path: Path) -> None:
    t_cap = cp.detect_silent_truncation(
        "WINFUT_F_0_1min_06-12-2024_06-12-2026.csv",
        "PROFITCHART_NELOGICA_EXPORT",
        "M1",
        100_000,
        "2026-03-20",
    )
    assert t_cap["truncated"] is True
    assert any("profitchart_row_cap_reached_100000" in r for r in t_cap["reasons"])
    assert any("leading_date_truncation" in r for r in t_cap["reasons"])

    # End-to-end: arquivo ProfitChart M5 anunciando 01-01-2022 mas começando em 2023-05-09 -> rejeitado
    d = tmp_path / "trunc_dir"
    d.mkdir()
    _write_profitchart_m5_csv(
        d / "WINFUT_F_0_5min_01-01-2022_01-01-2024.csv",
        ["WINFUT;09/05/2023;09:00:00;110.000,00;110.050,00;109.950,00;110.010,00;5.000.000,00;200"],
    )
    cat = cp.build_canonical_historical_base(
        dados_dir=d,
        store_root=tmp_path / "store",
        catalog_path=tmp_path / "cat.json",
        include_ticks_858mb=False,
        repo_root=tmp_path,
    )
    assert cat["canonical_datasets_count"] == 0
    assert cat["external_sources_rejected"] == 1
    assert cat["rejected_sources"][0]["status"] == "REJECTED_SILENT_TRUNCATION"


# ---------------------------------------------------------------------------
# 5. POLÍTICA DE ROLLOVER & TRAVA CONSTITUCIONAL WDO (ENTREGA B)
# ---------------------------------------------------------------------------

def test_05_rollover_policy_blocks_adjusted_as_executable_and_locks_wdo() -> None:
    ds_win_adj = {
        "dataset_id": "DS-MT5-ADJ-M1-WIN-v1",
        "symbol": "WIN",
        "rollover_policy": cp.ROLLOVER_POLICIES["adjusted_continuous"],
    }
    ds_wdo_dated = {
        "dataset_id": "REF-MT5-DATED-M1-WDOF27-v1",
        "symbol": "WDO",
        "rollover_policy": cp.ROLLOVER_POLICIES["dated_contract"],
    }
    ds_win_dated = {
        "dataset_id": "REF-MT5-DATED-M1-WINZ26-v1",
        "symbol": "WIN",
        "rollover_policy": cp.ROLLOVER_POLICIES["dated_contract"],
    }
    ds_win_ticks = {
        "dataset_id": "DS-MT5-RAW-TICKS-WIN-v1",
        "symbol": "WIN",
        "rollover_policy": cp.ROLLOVER_POLICIES["unadjusted_ticks_trade_only"],
    }

    # Série ajustada bloqueada como preço executável / slippage sem conversão formal validada
    with pytest.raises(cp.RolloverPolicyViolationError, match="conversão formal validada"):
        cp.assert_dataset_allowed_for_usage(ds_win_adj, usage="EXECUTION_VALIDATION")
    with pytest.raises(cp.RolloverPolicyViolationError, match="conversão formal validada"):
        cp.assert_dataset_allowed_for_usage(ds_win_adj, usage="TICK_SLIPPAGE_SIMULATION")

    # Mas permitida para retornos ex-Holdout
    res_ret = cp.assert_dataset_allowed_for_usage(ds_win_adj, usage="RESEARCH_RETURNS_EX_HOLDOUT")
    assert res_ret["allowed"] is True and res_ret["orders_enabled"] is False

    # WDO bloqueado (costs_validated=False) mesmo em contrato datado
    with pytest.raises(cp.RolloverPolicyViolationError, match="WDO bloqueado"):
        cp.assert_dataset_allowed_for_usage(ds_wdo_dated, usage="EXECUTION_VALIDATION")

    # Contrato datado WIN permitido para validação de execução (orders_enabled permanece False)
    res_exec = cp.assert_dataset_allowed_for_usage(ds_win_dated, usage="EXECUTION_VALIDATION")
    assert res_exec["allowed"] is True and res_exec["orders_enabled"] is False

    # Ticks sem Bid/Ask bloqueados para spread BBO
    with pytest.raises(cp.RolloverPolicyViolationError, match="proibido"):
        cp.assert_dataset_allowed_for_usage(ds_win_ticks, usage="SPREAD_BBO_EXECUTION")

    # Ordens reais e Holdout Discovery sempre proibidos
    with pytest.raises(cp.RolloverPolicyViolationError, match="estritamente proibido"):
        cp.assert_dataset_allowed_for_usage(ds_win_dated, usage="LIVE_ORDERS")
    with pytest.raises(cp.RolloverPolicyViolationError, match="estritamente proibido"):
        cp.assert_dataset_allowed_for_usage(ds_win_dated, usage="HOLDOUT_DISCOVERY")


# ---------------------------------------------------------------------------
# 6. OFF-TICK (GRADE B3 WIN 5 PTS / WDO 0,5 PT)
# ---------------------------------------------------------------------------

def test_06_off_tick_detection_matches_b3_grid_for_win_and_wdo(tmp_path: Path) -> None:
    dados_dir = _make_standard_fixture_dir(tmp_path)
    cat = cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=tmp_path / "store",
        catalog_path=tmp_path / "cat.json",
        include_ticks_858mb=False,
        repo_root=tmp_path,
    )
    win_ds = next(d for d in cat["canonical_datasets"] if d["dataset_id"] == "DS-MT5-ADJ-M1-WIN-v1")
    wdo_ds = next(d for d in cat["canonical_datasets"] if d["dataset_id"] == "DS-MT5-ADJ-M1-WDO-v1")
    # WIN: 5 barras aceitas (1 fora 18:31 rejeitada), sendo 1 off-tick (135022) => 20.0%
    assert win_ds["quality_report"]["off_tick_rows"] == 1
    assert win_ds["quality_report"]["off_tick_pct"] == 20.0
    # WDO: 2 barras aceitas, sendo 1 off-tick (5101.25) => 50.0%
    assert wdo_ds["quality_report"]["off_tick_rows"] == 1
    assert wdo_ds["quality_report"]["off_tick_pct"] == 50.0


# ---------------------------------------------------------------------------
# 7. UNIDADES DE VOLUME
# ---------------------------------------------------------------------------

def test_07_volume_units_preserved_separately_and_negative_rejected(tmp_path: Path) -> None:
    dados_dir = _make_standard_fixture_dir(tmp_path)
    catalog_path = tmp_path / "cat.json"
    cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=tmp_path / "store",
        catalog_path=catalog_path,
        include_ticks_858mb=False,
        repo_root=tmp_path,
    )
    mt5_res = cp.read_canonical_dataset(
        catalog_path, dataset_id="DS-MT5-ADJ-M1-WIN-v1", start_date="2025-05-05", end_date="2025-05-05"
    )
    pc_res = cp.read_canonical_dataset(
        catalog_path, dataset_id="DS-PROFITCHART-ADJ-M5-WIN-v1", start_date="2025-05-05", end_date="2025-05-05"
    )
    assert mt5_res["rows"][0]["volume_unit"] == "contracts_and_tickvol"
    assert mt5_res["rows"][0]["volume_contracts"] == 450
    assert mt5_res["rows"][0]["tick_volume"] == 120
    assert mt5_res["rows"][0]["volume_financial_brl"] is None

    assert pc_res["rows"][0]["volume_unit"] == "financial_brl_and_contracts"
    assert pc_res["rows"][0]["volume_financial_brl"] == pytest.approx(10_000_000.50)
    assert pc_res["rows"][0]["volume_contracts"] == 390
    assert pc_res["rows"][0]["tick_volume"] is None


# ---------------------------------------------------------------------------
# 8. TIMESTAMP (BRT -> UTC, ORDENAÇÃO ASCENDENTE, VALIDAÇÃO ESTRITA)
# ---------------------------------------------------------------------------

def test_08_timestamp_normalization_sorting_and_invalid_query_rejection(tmp_path: Path) -> None:
    dados_dir = _make_standard_fixture_dir(tmp_path)
    catalog_path = tmp_path / "cat.json"
    cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=tmp_path / "store",
        catalog_path=catalog_path,
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    # ProfitChart veio em ordem reversa (09:05 antes de 09:00) -> canônico estritamente ascendente em UTC (+3h)
    pc_res = cp.read_canonical_dataset(
        catalog_path, dataset_id="DS-PROFITCHART-ADJ-M5-WIN-v1", start_date="2025-05-05", end_date="2025-05-05"
    )
    assert [r["timestamp_brt"] for r in pc_res["rows"]] == [
        "2025-05-05T09:00:00-03:00",
        "2025-05-05T09:05:00-03:00",
    ]
    assert [r["timestamp_utc"] for r in pc_res["rows"]] == [
        "2025-05-05T12:00:00+00:00",
        "2025-05-05T12:05:00+00:00",
    ]

    # Ticks: 09:00:01 sem .mmm normalizado para 12:00:01.000+00:00 (com política explícita de duplicatas)
    tk_res = cp.read_canonical_dataset(
        catalog_path,
        dataset_id="DS-MT5-RAW-TICKS-WIN-v1",
        start_date="2025-05-05",
        end_date="2025-05-05",
        usage="MICROSTRUCTURE_TAPE_DIAGNOSTIC_EX_HOLDOUT",
        tick_duplicate_policy="INCLUDE_ALL",
    )
    assert tk_res["rows"][-1]["timestamp_utc"] == "2025-05-05T12:00:01.000+00:00"
    assert tk_res["rows"][-1]["timestamp_brt"] == "2025-05-05T09:00:01.000-03:00"

    # Datas inválidas / invertidas rejeitadas em fail-closed
    with pytest.raises(ValueError, match="Datas inválidas"):
        cp.enforce_canonical_holdout_guard(
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="not-a-date",
            end_date="2025-05-05",
            audit_log_path=tmp_path / "audit.jsonl",
        )
    with pytest.raises(ValueError, match="Intervalo invertido"):
        cp.enforce_canonical_holdout_guard(
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="2025-05-10",
            end_date="2025-05-05",
            audit_log_path=tmp_path / "audit.jsonl",
        )


# ---------------------------------------------------------------------------
# 9. DADOS INVÁLIDOS (OHLC, NaN/<=0, VOLUME NEGATIVO, PÓS-FECHAMENTO, DUPLICATA)
# ---------------------------------------------------------------------------

def test_09_invalid_rows_rejected_and_logged_with_breakdown(tmp_path: Path) -> None:
    p = tmp_path / "WIN$_M1_202505050900_202505051835.csv"
    _write_mt5_m1_csv(
        p,
        [
            "2025.05.05\t09:00:00\t135000\t135050\t134990\t135020\t10\t100\t0",  # válida
            "2025.05.05\t09:00:00\t135000\t135050\t134990\t135020\t10\t100\t0",  # duplicate_timestamp_within_file
            "2025.05.05\t09:01:00\t135000\t134900\t134800\t135020\t10\t100\t0",  # ohlc_violation (high < open)
            "2025.05.05\t09:02:00\t0\t135050\t134990\t135020\t10\t100\t0",       # non_positive_price
            "2025.05.05\t09:03:00\tnan\t135050\t134990\t135020\t10\t100\t0",     # non_finite_price
            "2025.05.05\t09:04:00\t135000\t135050\t134990\t135020\t10\t-5\t0",   # negative_volume
            "2025.05.05\t18:31:00\t135000\t135050\t134990\t135020\t10\t100\t0",  # outside_regular_session_b3
            "2025.05.05\t09:05:00\t135000\t135050",                              # missing_or_null_column
        ],
    )
    meta = m01.sniff_csv_format(p)
    rows, stats = cp._parse_ohlcv_csv_to_canonical_rows(p, meta, quarantine_sessions=frozenset())
    assert len(rows) == 1
    assert stats["rejected_rows"] == 7
    assert stats["rejection_breakdown"] == {
        "duplicate_timestamp_within_file": 1,
        "ohlc_violation": 1,
        "non_positive_price": 1,
        "non_finite_price": 1,
        "negative_volume": 1,
        "outside_regular_session_b3": 1,
        "missing_or_null_column": 1,
    }


# ---------------------------------------------------------------------------
# 10. FALHAS DE INGESTÃO (FAIL-CLOSED)
# ---------------------------------------------------------------------------

def test_10_ingestion_failures_raise_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        cp.build_canonical_historical_base(
            dados_dir=tmp_path / "does_not_exist",
            store_root=tmp_path / "store",
            catalog_path=tmp_path / "cat.json",
            repo_root=tmp_path,
        )

    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    with pytest.raises(cp.IngestionIntegrityError, match="Nenhum CSV"):
        cp.build_canonical_historical_base(
            dados_dir=empty_dir,
            store_root=tmp_path / "store2",
            catalog_path=tmp_path / "cat2.json",
            repo_root=tmp_path,
        )

    empty_csv = tmp_path / "WIN$_M1_202505050900_202505050901.csv"
    empty_csv.write_text("", encoding="utf-8")
    with pytest.raises(cp.IngestionIntegrityError, match="Arquivo vazio"):
        cp._parse_ohlcv_csv_to_canonical_rows(
            empty_csv,
            {"encoding": "utf-8", "delimiter": "\\t", "origin": "MT5_OHLCV_EXPORT", "symbol": "WIN", "granularity": "M1"},
            quarantine_sessions=frozenset(),
        )

    # Tentativa de merge entre origens distintas bloqueada em fail-closed
    row_mt5 = [{"timestamp_utc": "2025-05-05T12:00:00+00:00", "close": 135000.0, "origin": "MT5_OHLCV_EXPORT"}]
    row_pc = [{"timestamp_utc": "2025-05-05T12:00:00+00:00", "close": 135000.0, "origin": "PROFITCHART_NELOGICA_EXPORT"}]
    with pytest.raises(cp.IngestionIntegrityError, match="Merge fail-closed bloqueado"):
        cp._merge_verified_same_origin_ohlcv(row_mt5, row_pc, label_a="MT5", label_b="PC")


# ---------------------------------------------------------------------------
# 11. REPRODUTIBILIDADE DETERMINÍSTICA (SEED=42)
# ---------------------------------------------------------------------------

def test_11_reproducibility_two_clean_builds_produce_identical_sha256(tmp_path: Path) -> None:
    dados_dir = _make_standard_fixture_dir(tmp_path)
    cat_a = cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=tmp_path / "store_a",
        catalog_path=tmp_path / "cat_a.json",
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    cat_b = cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=tmp_path / "store_b",
        catalog_path=tmp_path / "cat_b.json",
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    map_a = {d["dataset_id"]: d["dataset_sha256"] for d in cat_a["canonical_datasets"]}
    map_b = {d["dataset_id"]: d["dataset_sha256"] for d in cat_b["canonical_datasets"]}
    assert map_a == map_b
    assert cat_a["seed"] == 42 and cat_b["seed"] == 42


# ---------------------------------------------------------------------------
# 12. INTEGRIDADE IMUTÁVEL DOS ORIGINAIS + INVARIANTES DO CATÁLOGO REAL
# ---------------------------------------------------------------------------

def test_12_originals_strictly_immutable_before_and_after_build(tmp_path: Path) -> None:
    dados_dir = _make_standard_fixture_dir(tmp_path)
    before = {
        p.name: (m01.sha256_file_streaming(p), p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(dados_dir.glob("*.csv"))
    }
    cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=tmp_path / "store",
        catalog_path=tmp_path / "cat.json",
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    after = {
        p.name: (m01.sha256_file_streaming(p), p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(dados_dir.glob("*.csv"))
    }
    assert before == after


def test_12b_real_canonical_catalog_governance_invariants_readonly() -> None:
    cat_path = M02_DIR / "canonical_catalog.json"
    if not cat_path.is_file():
        pytest.skip("canonical_catalog.json ainda não materializado neste ambiente")

    cat = json.loads(cat_path.read_text(encoding="utf-8"))
    assert cat["schema"] == "prumo-mission02-canonical-catalog-v1"
    assert cat["seed"] == 42
    assert cat["operational_decision"] == "AGUARDAR"
    assert cat["orders_enabled"] is False
    assert cat["entry_permitted"] is False
    assert cat["fail_closed"] is True
    assert cat["wdo_costs_validated"] is False
    assert cat["external_sources_scanned"] == 15
    assert cat["external_sources_accepted"] == 8
    assert cat["external_sources_rejected"] == 7
    assert cat["canonical_datasets_count"] == 7
    assert cat["hardware_metrics"]["peak_rss_mb"] < 2560.0

    # Verifica que todas as fontes rejeitadas têm motivo explícito e classificação formal
    rej_statuses = {r["status"] for r in cat["rejected_sources"]}
    assert rej_statuses == {"REJECTED_REDUNDANT_FULL_DUPLICATE", "REJECTED_SILENT_TRUNCATION"}

    # Verifica ticks 100% preservados sem descarte
    ds_map = {d["dataset_id"]: d for d in cat["canonical_datasets"]}
    ticks = ds_map["DS-MT5-RAW-TICKS-WIN-v1"]
    assert ticks["record_count"] == 18_652_827
    assert ticks["duplicate_policy"]["rows_dropped"] == 0
    assert ticks["quality_report"]["has_bbo"] is False

    # Verifica WDO travado em todos os datasets WDO
    for ds in cat["canonical_datasets"]:
        if ds["symbol"] == "WDO":
            assert ds["validation_status"] == "QUARANTINED_COSTS_UNVALIDATED"
            assert any("WDO.costs_validated=false" in r for r in ds["usage_restrictions"])
