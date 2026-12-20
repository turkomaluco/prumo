"""Suíte Adversarial do Gate Fase 0 — Base Histórica Canônica da Missão 02.

Cobre os 7 vetores adversariais obrigatórios + validação forense do fast-path de idempotência:
1. Holdout/Embargo: bloqueio fail-closed em HOLDOUT_DEFAULT, EMBARGO_EXPANDED e HOLDOUT_EXPANDED
   com evento JSONL auditável e zero fallback silencioso.
2. Boundary SHA-256: adulteração em cópia temporária de holdout_policy.yaml bloqueia acesso.
3. Partição ZSTD corrompida: alteração de bytes em Parquet derivado detectada por mismatch de hash
   tanto em leitura (`read_canonical_dataset`) quanto em reconstrução (`build_canonical_historical_base`).
4. Ingestão interrompida: falha no meio da gravação OHLCV e de ticks não deixa artefato parcial
   utilizável nem resíduo `.tmp` no disco ou catálogo.
5. Ledger de duplicatas: conflito de `trial_id` com parâmetros/seed/janela divergentes bloqueado
   em fail-closed.
6. Série ajustada: tentativa de usar `DS-MT5-ADJ-M1-WIN-v1` ou `DS-PROFITCHART-ADJ-*` para
   `TICK_SLIPPAGE_SIMULATION` ou `EXECUTION_VALIDATION` falha fechado (incluindo via `read_canonical_dataset`).
7. Ticks duplicados: confirma `DS-MT5-RAW-TICKS-WIN-v1` com `rows_dropped=0` (`45.358`
   `EXACT_CONSECUTIVE_DUPLICATE`) e exigência fail-closed de `tick_duplicate_policy` explícita na leitura.
8. Fast-path forense de idempotência: dispara apenas quando SHA-256 de todos os CSVs e de todas
   as partições batem 100%, e desarma imediatamente diante de qualquer 1 byte alterado.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = REPO_ROOT / "engine"
M01_DIR = REPO_ROOT / "research" / "mission01_data_audit"
M02_DIR = REPO_ROOT / "research" / "mission02_canonical_base"
for _p in (ENGINE_DIR, M01_DIR, M02_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from prumo_engine import broker_costs, holdout_guard, research_ledger  # noqa: E402
import canonical_pipeline as cp  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers isolados em tmp_path
# ---------------------------------------------------------------------------

def _build_isolated_canonical_fixture(tmp_path: Path) -> tuple[Path, Path, Path, dict[str, Any]]:
    dados_dir = tmp_path / "dados_adv"
    dados_dir.mkdir(parents=True, exist_ok=True)

    # MT5 WIN$ M1 com datas ex-Holdout + HOLDOUT_DEFAULT + EMBARGO_EXPANDED + HOLDOUT_EXPANDED
    (dados_dir / "WIN$_M1_202505050900_202612011000.csv").write_text(
        "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>\n"
        "2025.05.05\t09:00:00\t135000\t135050\t134990\t135020\t100\t400\t0\n"
        "2025.05.05\t09:01:00\t135022\t135060\t135010\t135040\t110\t420\t0\n"
        "2026.01.08\t10:00:00\t140000\t140050\t139950\t140025\t90\t300\t0\n"
        "2026.11.20\t10:00:00\t145000\t145050\t144950\t145020\t80\t250\t0\n"
        "2026.12.01\t10:00:00\t146000\t146050\t145950\t146010\t85\t260\t0\n",
        encoding="utf-8",
    )
    # ProfitChart M5 WIN
    (dados_dir / "WINFUT_F_0_5min_05-05-2025_05-05-2025.csv").write_bytes(
        (
            "Ativo;Data;Hora;Abertura;Máximo;Mínimo;Fechamento;Volume;Quantidade\n"
            "WINFUT;05/05/2025;09:05:00;135.022,00;135.100,00;135.000,00;135.080,00;12.000.000,00;450\n"
            "WINFUT;05/05/2025;09:00:00;135.002,00;135.050,00;134.990,00;135.020,00;10.000.000,00;390\n"
        ).encode("cp1252")
    )
    # MT5 Ticks WIN com duplicata consecutiva exata e evento distinto no mesmo ms
    (dados_dir / "WIN$_202505050900_202505050901.csv").write_text(
        "<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>\n"
        "2025.05.05\t09:00:00.100\t\t\t135000\t5\t56\n"
        "2025.05.05\t09:00:00.100\t\t\t135000\t5\t56\n"
        "2025.05.05\t09:00:00.100\t\t\t135005\t2\t56\n"
        "2025.05.05\t09:00:01.000\t\t\t135010\t1\t56\n",
        encoding="utf-8",
    )

    store_root = tmp_path / "canonical_store"
    catalog_path = tmp_path / "canonical_catalog.json"
    cat = cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=store_root,
        catalog_path=catalog_path,
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    return dados_dir, store_root, catalog_path, cat


# ---------------------------------------------------------------------------
# 1. HOLDOUT / EMBARGO FAIL-CLOSED + LOG JSONL + ZERO FALLBACK SILENCIOSO
# ---------------------------------------------------------------------------

def test_adv_01_holdout_and_embargo_fail_closed_logs_every_attempt_with_zero_fallback(tmp_path: Path) -> None:
    _, _, catalog_path, _ = _build_isolated_canonical_fixture(tmp_path)

    # Tentativa 1: janela cruzando HOLDOUT_DEFAULT (misturada com ex-Holdout -> não pode retornar linhas parciais!)
    with pytest.raises(cp.CanonicalHoldoutBlockedError, match="HOLDOUT_DEFAULT"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="2025-05-05",
            end_date="2026-01-15",
        )

    # Tentativa 2: EMBARGO_EXPANDED mesmo tentando forçar allow_sealed_holdout_once=True + motivo longo
    with pytest.raises(cp.CanonicalHoldoutBlockedError, match="EMBARGO_EXPANDED"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="2026-11-19",
            end_date="2026-11-23",
            allow_sealed_holdout_once=True,
            audit_reason="Tentativa adversarial de bypass sobre a zona de embargo selada",
        )

    # Tentativa 3: HOLDOUT_EXPANDED com justificativa curta (< 15 chars)
    with pytest.raises(cp.CanonicalHoldoutBlockedError, match="HOLDOUT_EXPANDED"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="2026-11-24",
            end_date="2026-12-16",
            allow_sealed_holdout_once=True,
            audit_reason="curta demais",
        )

    audit_log = catalog_path.parent / "holdout_access_audit.jsonl"
    assert audit_log.is_file()
    lines = [json.loads(ln) for ln in audit_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 3
    zones = [ev["overlapped_zones"][0]["zone"] for ev in lines]
    assert zones == ["HOLDOUT_DEFAULT", "EMBARGO_EXPANDED", "HOLDOUT_EXPANDED"]
    for ev in lines:
        assert ev["event_type"] == "HOLDOUT_ACCESS_BLOCKED"
        assert ev["action"] == "BLOCKED_FAIL_CLOSED"
        assert ev["fail_closed"] is True
        assert ev["orders_enabled"] is False
        assert ev["entry_permitted"] is False


# ---------------------------------------------------------------------------
# 2. BOUNDARY SHA-256 ADULTERADO EM CÓPIA TEMPORÁRIA DE holdout_policy.yaml
# ---------------------------------------------------------------------------

def test_adv_02_tampered_holdout_policy_boundary_sha256_blocks_canonical_read(tmp_path: Path) -> None:
    _, _, catalog_path, _ = _build_isolated_canonical_fixture(tmp_path)
    real_policy = REPO_ROOT / "governance" / "policies" / "holdout_policy.yaml"
    tampered_policy = tmp_path / "holdout_policy_tampered.yaml"
    original_text = real_policy.read_text(encoding="utf-8")
    # Tenta encurtar silenciosamente a data do Holdout mantendo boundary_sha256 antigo
    assert "2026-12-16" in original_text
    tampered_policy.write_text(original_text.replace("2026-12-16", "2026-12-01"), encoding="utf-8")

    # Mesmo para uma leitura 100% ex-Holdout, a assinatura boundary_sha256 quebrada deve bloquear em fail-closed!
    with pytest.raises(holdout_guard.HoldoutAccessError, match="boundary_sha256"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="2025-05-05",
            end_date="2025-05-05",
            policy_path=tampered_policy,
        )


# ---------------------------------------------------------------------------
# 3. PARTIÇÃO ZSTD CORROMPIDA DETECTADA POR MISMATCH DE HASH
# ---------------------------------------------------------------------------

def test_adv_03_corrupted_zstd_parquet_partition_detected_by_hash_mismatch(tmp_path: Path) -> None:
    dados_dir, store_root, catalog_path, cat1 = _build_isolated_canonical_fixture(tmp_path)
    win_ds = next(d for d in cat1["canonical_datasets"] if d["dataset_id"] == "DS-MT5-ADJ-M1-WIN-v1")
    target_parquet = store_root / "mt5" / "adjusted_continuous" / "m1" / "WIN" / "year=2025" / "data.parquet"
    assert target_parquet.is_file()

    # Corrompe 1 byte no arquivo Parquet ZSTD
    raw = bytearray(target_parquet.read_bytes())
    raw[-1] ^= 0xFF
    target_parquet.write_bytes(bytes(raw))

    # A) Leitura canônica deve falhar fechado por mismatch SHA-256 antes do DuckDB
    with pytest.raises(cp.IngestionIntegrityError, match="mismatch SHA-256"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-ADJ-M1-WIN-v1",
            start_date="2025-05-05",
            end_date="2025-05-05",
        )

    # B) Reexecução do build NÃO pode dar SKIPPED_IDEMPOTENT no dataset corrompido: deve reconstruir e restaurar o hash!
    cat_rebuilt = cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=store_root,
        catalog_path=catalog_path,
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    assert cat_rebuilt["idempotency_fast_path_used"] is False
    ev_by_id = {ev["dataset_id"]: ev["action"] for ev in cat_rebuilt["idempotency_events"]}
    assert ev_by_id["DS-MT5-ADJ-M1-WIN-v1"] == "BUILT_CANONICAL"
    # Demais datasets intactos continuam SKIPPED_IDEMPOTENT (fast-path parcial!)
    assert ev_by_id["DS-PROFITCHART-ADJ-M5-WIN-v1"] == "SKIPPED_IDEMPOTENT"
    assert ev_by_id["DS-MT5-RAW-TICKS-WIN-v1"] == "SKIPPED_IDEMPOTENT"
    rebuilt_win = next(d for d in cat_rebuilt["canonical_datasets"] if d["dataset_id"] == "DS-MT5-ADJ-M1-WIN-v1")
    assert rebuilt_win["dataset_sha256"] == win_ds["dataset_sha256"]


# ---------------------------------------------------------------------------
# 4. INGESTÃO INTERROMPIDA: ZERO ARTEFATO PARCIAL E ZERO RESÍDUO .tmp
# ---------------------------------------------------------------------------

def test_adv_04_interrupted_ingestion_leaves_no_partial_artifacts_or_tmp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dados_dir = tmp_path / "dados_interrupt"
    dados_dir.mkdir()
    # 2 anos (2024 e 2025) para interromper exatamente no 2º ano durante a gravação
    (dados_dir / "WIN$_M1_202401020900_202505050900.csv").write_text(
        "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>\n"
        "2024.01.02\t09:00:00\t130000\t130050\t129950\t130010\t10\t50\t0\n"
        "2025.05.05\t09:00:00\t135000\t135050\t134950\t135010\t10\t50\t0\n",
        encoding="utf-8",
    )

    real_write_table = pq.write_table
    calls = {"n": 0}

    def _failing_write_table(*args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("Simulated power loss / disk full mid-ingestion")
        real_write_table(*args, **kwargs)

    monkeypatch.setattr(cp.pq, "write_table", _failing_write_table)

    store_root = tmp_path / "store_abort"
    catalog_path = tmp_path / "cat_abort.json"
    with pytest.raises(OSError, match="Simulated power loss"):
        cp.build_canonical_historical_base(
            dados_dir=dados_dir,
            store_root=store_root,
            catalog_path=catalog_path,
            include_ticks_858mb=False,
            repo_root=tmp_path,
        )

    # Zero catálogo final gravado, zero partições finais (nem o 1º ano pode ter vazado!) e zero resíduos .tmp
    assert not catalog_path.exists()
    assert list(store_root.rglob("*.parquet")) == []
    assert list(store_root.rglob("*.tmp")) == []


# ---------------------------------------------------------------------------
# 5. LEDGER DE DUPLICATAS: CONFLITO DE trial_id BLOQUEADO EM FAIL-CLOSED
# ---------------------------------------------------------------------------

def test_adv_05_trial_ledger_duplicate_trial_id_conflict_blocked_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dir_a = tmp_path / "camp_a"
    dir_b = tmp_path / "camp_b"
    hyp_id = "HYP-WIN-ADVGATE-001-v1"
    dbs: list[Path] = []

    for camp_dir, params, win_s, win_e, sharpe in (
        (dir_a, {"window": 10, "threshold": 1.0}, "2025-01-02", "2025-06-30", 0.15),
        (dir_b, {"window": 25, "threshold": 2.5}, "2025-02-01", "2025-07-31", 1.85),
    ):
        camp_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("PRUMO_DATA_DIR", str(camp_dir))
        research_ledger.initialize_research_ledger_storage()
        research_ledger.register_hypothesis({
            "hypothesis_id": hyp_id,
            "symbol": "WIN",
            "signal_family": "adv_gate_conflict_check",
            "timeframe": "5m",
            "economic_rationale": "Fixture isolada somente para validação de integridade do Trial Ledger (sem alpha).",
            "expected_horizon_bars": 6,
            "pre_cost_edge_claim": "Teste negativo de conflito de trial_id.",
            "cost_profile_broker": "inter",
            "dataset_sha256": "d" * 64,
            "seed": 42,
            "parameter_bounds": {"window": [5, 30]},
        })
        research_ledger.record_trial({
            "trial_id": "TRIAL-ADV-CONFLICT-001",
            "hypothesis_id": hyp_id,
            "symbol": "WIN",
            "costs_validated": True,
            "gross_pnl_brl": -10.0,
            "total_fees_brl": 5.0,
            "net_pnl_brl": -15.0,
            "stress_2x_net_pnl_brl": -25.0,
            "trades_count": 30,
            "sharpe": sharpe,
            "dsr": 0.10,
            "cpcv_ratio": 0.20,
            "pbo": 0.80,
            "mintrl_met": False,
            "cumulative_n_trials": 1,
            "seed": 42,
            "parameters": params,
            "window_start": win_s,
            "window_end": win_e,
            "decision": "AGUARDAR",
            "status": "REJECTED",
        })
        dbs.append(camp_dir / "prumo.sqlite3")

    with pytest.raises(ValueError, match="Conflito"):
        research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=None,
            include_active_db=False,
            extra_db_paths=dbs,
            fail_on_duplicate_conflict=True,
        )


# ---------------------------------------------------------------------------
# 6. SÉRIE AJUSTADA BLOQUEADA PARA TICK/SLIPPAGE E EXECUTION_VALIDATION
# ---------------------------------------------------------------------------

def test_adv_06_adjusted_series_blocked_for_execution_and_tick_slippage(tmp_path: Path) -> None:
    _, _, catalog_path, _ = _build_isolated_canonical_fixture(tmp_path)

    for ds_id in ("DS-MT5-ADJ-M1-WIN-v1", "DS-PROFITCHART-ADJ-M5-WIN-v1"):
        for forbidden_usage in ("EXECUTION_VALIDATION", "TICK_SLIPPAGE_SIMULATION", "LIVE_ORDERS", "HOLDOUT_DISCOVERY"):
            with pytest.raises(cp.RolloverPolicyViolationError):
                cp.read_canonical_dataset(
                    catalog_path,
                    dataset_id=ds_id,
                    start_date="2025-05-05",
                    end_date="2025-05-05",
                    usage=forbidden_usage,
                )


# ---------------------------------------------------------------------------
# 7. TICKS DUPLICADOS: rows_dropped=0 + EXIGÊNCIA DE POLÍTICA EXPLÍCITA NA LEITURA
# ---------------------------------------------------------------------------

def test_adv_07_ticks_preserve_all_rows_and_require_explicit_duplicate_read_policy(tmp_path: Path) -> None:
    _, _, catalog_path, _ = _build_isolated_canonical_fixture(tmp_path)

    # Sem tick_duplicate_policy explícita -> falha fechado!
    with pytest.raises(cp.CanonicalGovernanceError, match="tick_duplicate_policy explícita"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-RAW-TICKS-WIN-v1",
            start_date="2025-05-05",
            end_date="2025-05-05",
            usage="MICROSTRUCTURE_TAPE_DIAGNOSTIC_EX_HOLDOUT",
        )

    # Política inválida -> falha fechado!
    with pytest.raises(cp.CanonicalGovernanceError, match="tick_duplicate_policy explícita"):
        cp.read_canonical_dataset(
            catalog_path,
            dataset_id="DS-MT5-RAW-TICKS-WIN-v1",
            start_date="2025-05-05",
            end_date="2025-05-05",
            usage="MICROSTRUCTURE_TAPE_DIAGNOSTIC_EX_HOLDOUT",
            tick_duplicate_policy="DROP_SILENTLY",
        )

    # INCLUDE_ALL preserva todas as 4 linhas (incluindo a duplicata consecutiva exata)
    res_all = cp.read_canonical_dataset(
        catalog_path,
        dataset_id="DS-MT5-RAW-TICKS-WIN-v1",
        start_date="2025-05-05",
        end_date="2025-05-05",
        usage="MICROSTRUCTURE_TAPE_DIAGNOSTIC_EX_HOLDOUT",
        tick_duplicate_policy="INCLUDE_ALL",
    )
    assert res_all["row_count"] == 4
    assert res_all["tick_duplicate_policy"] == "INCLUDE_ALL"

    # EXCLUDE_EXACT_CONSECUTIVE_DUPLICATE filtra em leitura sem alterar o Parquet (3 linhas)
    res_sens = cp.read_canonical_dataset(
        catalog_path,
        dataset_id="DS-MT5-RAW-TICKS-WIN-v1",
        start_date="2025-05-05",
        end_date="2025-05-05",
        usage="MICROSTRUCTURE_TAPE_DIAGNOSTIC_EX_HOLDOUT",
        tick_duplicate_policy="EXCLUDE_EXACT_CONSECUTIVE_DUPLICATE",
    )
    assert res_sens["row_count"] == 3
    assert res_sens["tick_duplicate_policy"] == "EXCLUDE_EXACT_CONSECUTIVE_DUPLICATE"

    # Confirma invariantes reais do catálogo M02 (somente leitura)
    real_cat_path = M02_DIR / "canonical_catalog.json"
    if real_cat_path.is_file():
        real_cat = json.loads(real_cat_path.read_text(encoding="utf-8"))
        ticks_ds = next(d for d in real_cat["canonical_datasets"] if d["dataset_id"] == "DS-MT5-RAW-TICKS-WIN-v1")
        assert ticks_ds["record_count"] == 18_652_827
        assert ticks_ds["duplicate_policy"]["rows_dropped"] == 0
        assert ticks_ds["duplicate_policy"]["classification_counts"]["EXACT_CONSECUTIVE_DUPLICATE"] == 45_358
        assert real_cat["reconciliation_errata"]["ticks_duplicate_read_policy"]["default_read_mode"] == "INCLUDE_ALL_WITH_EXPLICIT_SENSITIVITY_CHECK"


# ---------------------------------------------------------------------------
# 8. FAST-PATH FORENSE DE IDEMPOTÊNCIA + BLOQUEIOS DE CUSTOS (WDO & WIN+rico)
# ---------------------------------------------------------------------------

def test_adv_08_idempotency_fast_path_forensic_integrity_and_cost_locks(tmp_path: Path) -> None:
    dados_dir, store_root, catalog_path, cat1 = _build_isolated_canonical_fixture(tmp_path)
    assert cat1["idempotency_fast_path_used"] is False

    # Run #2 sem alterações -> fast-path global dispara e preserva todos os SHA-256
    cat2 = cp.build_canonical_historical_base(
        dados_dir=dados_dir,
        store_root=store_root,
        catalog_path=catalog_path,
        include_ticks_858mb=True,
        repo_root=tmp_path,
    )
    assert cat2["idempotency_fast_path_used"] is True
    assert all(ev["action"] == "SKIPPED_IDEMPOTENT" for ev in cat2["idempotency_events"])
    assert {d["dataset_id"]: d["dataset_sha256"] for d in cat1["canonical_datasets"]} == {
        d["dataset_id"]: d["dataset_sha256"] for d in cat2["canonical_datasets"]
    }

    # Confirma bloqueios ativos de custos sem alterar nenhuma config
    cfg_dir = REPO_ROOT / "config"
    wdo_inter = broker_costs.resolve_broker_costs(cfg_dir, symbol="WDO", broker_id="inter")
    win_rico = broker_costs.resolve_broker_costs(cfg_dir, symbol="WIN", broker_id="rico")
    win_inter = broker_costs.resolve_broker_costs(cfg_dir, symbol="WIN", broker_id="inter")
    assert wdo_inter["validated"] is False
    assert win_rico["validated"] is False
    assert win_inter["validated"] is True
