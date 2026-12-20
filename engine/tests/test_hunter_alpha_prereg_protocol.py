"""Testes unitários do Protocolo Formal de Pré-Registro Hunter Alpha (v1).

Cobre:
1. Validação do template oficial NÃO-OHLCV, CLI --validate / --hash-only / --emit-dir (sem tocar no Trial Ledger real).
2. Bloqueio fail-closed das 4 famílias OHLCV encerradas nos Ciclos 71-84 (e exigência de override auditado com SHA-256).
3. Bloqueio de WDO, WIN+rico, spoofing validated=true, custo zero e subavaliação de taxa.
4. Bloqueio de adjusted_continuous em EXECUTION_VALIDATION/TICK_SLIPPAGE_SIMULATION e ticks trade-only como livro.
5. Bloqueio de interseção com HOLDOUT_DEFAULT, EMBARGO_EXPANDED, HOLDOUT_EXPANDED e boundary_sha256 adulterado.
6. Bloqueio de grid search irrestrito e look-ahead/naive timestamps.
7. Reprodutibilidade determinística do SHA-256 sob seed=42 e rejeição de seed != 42.
8. Rejeição de campos obrigatórios ausentes e confirmação de exit code != 0 na CLI.
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PREREG_DIR = REPO_ROOT / "research" / "hunter_alpha_prereg"
TEMPLATE_PATH = PREREG_DIR / "examples" / "hyp_win_event_pit_template_seed42.json"
if str(PREREG_DIR) not in sys.path:
    sys.path.insert(0, str(PREREG_DIR))

import prereg_protocol as pp  # noqa: E402


def _load_template() -> dict[str, Any]:
    return json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. TEMPLATE OFICIAL VÁLIDO + CLI (--validate, --hash-only, --emit-dir)
# ---------------------------------------------------------------------------

def test_01_official_non_ohlcv_template_validates_and_cli_emits_isolated_receipt(tmp_path: Path) -> None:
    tpl = _load_template()
    res = pp.validate_preregistration(tpl)
    assert res["valid"] is True
    assert res["status"] == "RASCUNHO_NAO_EXECUTADO"
    assert res["operational_decision"] == "AGUARDAR"
    assert res["orders_enabled"] is False
    assert res["entry_permitted"] is False
    assert res["fail_closed"] is True
    assert res["trial_ledger_mutated"] is False
    assert res["violations_count"] == 0
    assert len(res["prereg_sha256"]) == 64

    env = dict(os.environ)
    env.update({
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    emit_dir = tmp_path / "receipts"
    p_val = subprocess.run(
        [sys.executable, str(PREREG_DIR / "prereg_protocol.py"), "--validate", str(TEMPLATE_PATH), "--emit-dir", str(emit_dir)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert p_val.returncode == 0, p_val.stderr
    val_out = json.loads(p_val.stdout)
    assert val_out["valid"] is True
    assert Path(val_out["emitted_receipt_json"]).is_file()
    assert Path(val_out["emitted_receipt_md"]).is_file()

    p_hash = subprocess.run(
        [sys.executable, str(PREREG_DIR / "prereg_protocol.py"), "--hash-only", str(TEMPLATE_PATH)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert p_hash.returncode == 0, p_hash.stderr
    hash_out = json.loads(p_hash.stdout)
    assert hash_out["prereg_sha256"] == res["prereg_sha256"]


# ---------------------------------------------------------------------------
# 2. BLOQUEIO DE FAMÍLIAS OHLCV ENCERRADAS (CICLOS 71-84)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "closed_family",
    [
        "cross_asset_ohlcv",
        "win_momentum_m15",
        "win_orb_vol_m5",
        "win_vol_comp_d1",
    ],
)
def test_02_closed_ohlcv_families_blocked_without_audited_new_source_override(closed_family: str) -> None:
    payload = _load_template()
    payload["trial_budget_family"] = closed_family
    res = pp.validate_preregistration(payload)
    assert res["valid"] is False
    assert res["status"] == "REJEITADO_FAIL_CLOSED"
    assert any(v["code"] == "closed_ohlcv_family_reopen_blocked" for v in res["violations"])

    # Override incompleto (SHA-256 inválido) continua bloqueado
    payload["reopen_override"] = {
        "audited_new_external_source": True,
        "new_source_sha256": "curto",
        "distinct_economic_rationale_approved": True,
        "approval_reference": "APROV-2026-001",
    }
    res_bad = pp.validate_preregistration(payload)
    assert res_bad["valid"] is False

    # Override completo e auditado (nova fonte SHA-256 64 hex + aprovação distinta) permite rascunho não executado
    payload["reopen_override"]["new_source_sha256"] = "a" * 64
    res_ok = pp.validate_preregistration(payload)
    assert res_ok["valid"] is True
    assert res_ok["orders_enabled"] is False


# ---------------------------------------------------------------------------
# 3. BLOQUEIO DE WDO, WIN+RICO, SPOOFING validated=true E CUSTO ZERO
# ---------------------------------------------------------------------------

def test_03_unvalidated_wdo_win_rico_spoofing_and_zero_cost_blocked() -> None:
    # A) WDO (mesmo tentando spoofing validated=true)
    p_wdo = _load_template()
    p_wdo["instrument"] = "WDO"
    p_wdo["hypothesis_id"] = "HYP-WDO-EVENT_PIT-001-v1"
    p_wdo["execution_cost_profile"] = {
        "broker_id": "inter",
        "per_contract_fee_brl": 1.20,
        "slippage_pts": 0.5,
        "validated": True,  # spoofing!
    }
    res_wdo = pp.validate_preregistration(p_wdo)
    assert res_wdo["valid"] is False
    assert any(
        v["code"] == "unvalidated_cost_profile_blocked" and "spoofing" in v["message"]
        for v in res_wdo["violations"]
    )

    # B) WIN + rico (validated=false, com tentativa de spoofing)
    p_rico = _load_template()
    p_rico["execution_cost_profile"] = {
        "broker_id": "rico",
        "per_contract_fee_brl": 0.30,
        "slippage_pts": 5.0,
        "validated": True,  # spoofing!
    }
    res_rico = pp.validate_preregistration(p_rico)
    assert res_rico["valid"] is False
    assert any(v["code"] == "unvalidated_cost_profile_blocked" for v in res_rico["violations"])

    # C) Custo zero em WIN/inter -> bloqueado
    p_zero = _load_template()
    p_zero["execution_cost_profile"]["per_contract_fee_brl"] = 0.0
    res_zero = pp.validate_preregistration(p_zero)
    assert res_zero["valid"] is False
    assert any(v["code"] == "zero_or_invalid_cost_forbidden" for v in res_zero["violations"])

    # D) Taxa abaixo do piso auditado (0.10 < 0.30) em WIN/inter -> bloqueado
    p_low = _load_template()
    p_low["execution_cost_profile"]["per_contract_fee_brl"] = 0.10
    res_low = pp.validate_preregistration(p_low)
    assert res_low["valid"] is False
    assert any(v["code"] == "cost_understated_below_validated_floor" for v in res_low["violations"])


# ---------------------------------------------------------------------------
# 4. BLOQUEIO DE adjusted_continuous EM EXECUÇÃO & TICKS TRADE-ONLY COMO LIVRO
# ---------------------------------------------------------------------------

def test_04_adjusted_continuous_execution_and_trade_only_ticks_as_book_blocked() -> None:
    for usage in ("EXECUTION_VALIDATION", "TICK_SLIPPAGE_SIMULATION"):
        p_adj = _load_template()
        p_adj["source_dataset_id"] = "DS-MT5-ADJ-M1-WIN-v1"
        p_adj["rolling_policy"] = {"series_type": "adjusted_continuous", "intended_usage": usage}
        res_adj = pp.validate_preregistration(p_adj)
        assert res_adj["valid"] is False
        assert any(v["code"] == "adjusted_series_executable_blocked" for v in res_adj["violations"])

    p_ticks = _load_template()
    p_ticks["source_dataset_id"] = "DS-MT5-RAW-TICKS-WIN-v1"
    p_ticks["rolling_policy"] = {
        "series_type": "unadjusted_ticks_trade_only",
        "intended_usage": "ORDERBOOK_L1_BBO",
    }
    res_tk = pp.validate_preregistration(p_ticks)
    assert res_tk["valid"] is False
    assert any(v["code"] == "trade_only_ticks_as_book_blocked" for v in res_tk["violations"])


# ---------------------------------------------------------------------------
# 5. BLOQUEIO DE INTERSEÇÃO COM HOLDOUT/EMBARGO E boundary_sha256 ADULTERADO
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "start_d,end_d",
    [
        ("2026-01-02", "2026-01-15"),  # invade HOLDOUT_DEFAULT
        ("2026-11-15", "2026-11-20"),  # invade EMBARGO_EXPANDED
        ("2026-11-24", "2026-12-16"),  # invade HOLDOUT_EXPANDED
    ],
)
def test_05_holdout_and_embargo_overlap_blocked(start_d: str, end_d: str) -> None:
    payload = _load_template()
    payload["holdout_policy_ref"]["research_window_start"] = start_d
    payload["holdout_policy_ref"]["research_window_end"] = end_d
    res = pp.validate_preregistration(payload)
    assert res["valid"] is False
    assert any(v["code"] == "holdout_or_embargo_overlap_blocked" for v in res["violations"])


def test_05b_tampered_holdout_policy_boundary_sha256_blocked(tmp_path: Path) -> None:
    real_pol = REPO_ROOT / "governance" / "policies" / "holdout_policy.yaml"
    tampered = tmp_path / "holdout_policy_tampered.yaml"
    tampered.write_text(real_pol.read_text(encoding="utf-8").replace("2026-12-16", "2026-12-01"), encoding="utf-8")
    payload = _load_template()
    res = pp.validate_preregistration(payload, policy_path=tampered)
    assert res["valid"] is False
    assert any(v["code"] == "holdout_policy_integrity_error" for v in res["violations"])


# ---------------------------------------------------------------------------
# 6. REPRODUTIBILIDADE DO SHA-256 (seed=42), GRID SEARCH & CAMPOS AUSENTES
# ---------------------------------------------------------------------------

def test_06_sha256_reproducibility_grid_search_block_and_missing_fields_cli_nonzero(tmp_path: Path) -> None:
    tpl_a = _load_template()
    # Reconstrói dict com chaves em ordem reversa + campo volátil -> SHA-256 deve ser 100% idêntico!
    tpl_b = {k: copy.deepcopy(tpl_a[k]) for k in reversed(list(tpl_a.keys()))}
    tpl_b["prereg_sha256"] = "0" * 64
    assert pp.compute_prereg_sha256(tpl_a) == pp.compute_prereg_sha256(tpl_b)

    # Seed != 42 bloqueado
    p_seed = _load_template()
    p_seed["seed"] = 99
    res_seed = pp.validate_preregistration(p_seed)
    assert res_seed["valid"] is False
    assert any(v["code"] == "invalid_seed" for v in res_seed["violations"])

    # Grid search irrestrito bloqueado
    p_grid = _load_template()
    p_grid["max_trials_family"] = 50
    p_grid["grid_search_unrestricted"] = True
    res_grid = pp.validate_preregistration(p_grid)
    assert res_grid["valid"] is False
    assert any(v["code"] == "invalid_max_trials_family" for v in res_grid["violations"])
    assert any(v["code"] == "unrestricted_grid_search_blocked" for v in res_grid["violations"])

    # Campos obrigatórios ausentes -> bloqueado + CLI retorna exit code != 0
    p_missing = _load_template()
    del p_missing["economic_mechanism"]
    del p_missing["rejection_criteria"]
    bad_file = tmp_path / "bad_prereg.json"
    bad_file.write_text(json.dumps(p_missing, indent=2), encoding="utf-8")

    env = dict(os.environ)
    env.update({
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    proc = subprocess.run(
        [sys.executable, str(PREREG_DIR / "prereg_protocol.py"), "--validate", str(bad_file)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode != 0
    out = json.loads(proc.stdout)
    assert out["valid"] is False
    assert any(v["code"] == "missing_required_fields" for v in out["violations"])
