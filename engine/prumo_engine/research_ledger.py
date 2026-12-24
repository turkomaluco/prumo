"""Governança Científica de Pesquisa Quantitativa: Pré-Registro, Trial Ledger Imutável e Regimes.

Implementa as exigências do MANIFESTO PRUMO QUANT:
1. Pré-registro obrigatório de hipóteses com racional econômico e hash SHA-256 antes do teste.
2. Trial Ledger append-only em SQLite (protegido por triggers contra UPDATE/DELETE) para contabilizar
   tentativas cumulativas (`n_trials`) sem cherry-picking.
3. Classificação causal de regimes de mercado (volatilidade, tendência/lateralidade, janela B3) e
   decomposição de PnL bruto vs. líquido por regime.
4. Auditoria determinística de higiene de dados OHLCV (WIN/WDO) com hash SHA-256.

Estado padrão: `AGUARDAR`. `orders_enabled` é permanentemente `False`.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import sqlite3
import statistics
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import __version__ as ENGINE_VERSION
from . import broker_costs, holdout_guard, safety
from .execution_model import COST_MODEL_VERSION, load_contract_specs
from .storage import connect, data_dir
from .strategy_lifecycle import validate_canonical_hypothesis_id

BRT = timezone(timedelta(hours=-3))
PRUMO_SEED_REQUIRED = 42
CHAIN_GENESIS = "GENESIS_PRUMO_QUANT_SEED42"
DEFAULT_MAX_ITERATIONS_PER_FAMILY = 12
WIN_TICK_AUDIT_SCHEMA = "prumo-win-ticks-stream-audit-v1"
WIN_M1_MANIFEST_SCHEMA = "prumo-win-m1-from-ticks-manifest-v1"

_schema_ready: set[str] = set()
_schema_lock = threading.Lock()


def initialize_research_ledger_storage() -> None:
    key = str(data_dir())
    with _schema_lock:
        if key in _schema_ready:
            return
    with connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS research_hypotheses (
              hypothesis_id TEXT PRIMARY KEY,
              hypothesis_hash TEXT NOT NULL UNIQUE,
              created_at TEXT NOT NULL,
              symbol TEXT NOT NULL CHECK(symbol IN ('WIN','WDO')),
              signal_family TEXT NOT NULL,
              timeframe TEXT NOT NULL,
              economic_rationale TEXT NOT NULL,
              expected_horizon_bars INTEGER NOT NULL CHECK(expected_horizon_bars > 0),
              pre_cost_edge_claim TEXT NOT NULL,
              cost_profile_broker TEXT NOT NULL,
              dataset_sha256 TEXT NOT NULL,
              seed INTEGER NOT NULL,
              parameter_bounds_json TEXT NOT NULL,
              prev_chain_hash TEXT NOT NULL DEFAULT 'GENESIS_PRUMO_QUANT_SEED42',
              chain_hash TEXT NOT NULL DEFAULT ''
            );

            CREATE TRIGGER IF NOT EXISTS trg_hypotheses_no_update
            BEFORE UPDATE ON research_hypotheses
            BEGIN
              SELECT RAISE(ABORT, 'research_hypotheses é imutável (pré-registro)');
            END;

            CREATE TRIGGER IF NOT EXISTS trg_hypotheses_no_delete
            BEFORE DELETE ON research_hypotheses
            BEGIN
              SELECT RAISE(ABORT, 'research_hypotheses é append-only');
            END;

            CREATE TABLE IF NOT EXISTS research_trial_ledger (
              seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
              trial_id TEXT NOT NULL UNIQUE,
              hypothesis_id TEXT NOT NULL,
              hypothesis_hash TEXT NOT NULL,
              created_at TEXT NOT NULL,
              symbol TEXT NOT NULL CHECK(symbol IN ('WIN','WDO')),
              broker TEXT NOT NULL,
              dataset_sha256 TEXT NOT NULL,
              seed INTEGER NOT NULL,
              cumulative_n_trials INTEGER NOT NULL CHECK(cumulative_n_trials >= 1),
              costs_validated INTEGER NOT NULL CHECK(costs_validated IN (0, 1)),
              gross_pnl_brl REAL NOT NULL,
              total_fees_brl REAL NOT NULL,
              net_pnl_brl REAL NOT NULL,
              stress_2x_net_pnl_brl REAL,
              trades_count INTEGER NOT NULL CHECK(trades_count >= 0),
              oos_sample_n INTEGER NOT NULL CHECK(oos_sample_n >= 0),
              sharpe REAL,
              psr REAL,
              dsr REAL,
              min_trl INTEGER,
              min_trl_sufficient INTEGER NOT NULL CHECK(min_trl_sufficient IN (0, 1)),
              cpcv_positive_rate REAL,
              pbo REAL,
              edge_decay_detected INTEGER NOT NULL CHECK(edge_decay_detected IN (0, 1)),
              verdict TEXT NOT NULL CHECK(verdict IN ('AGUARDAR','CANDIDATO_PAPER')),
              orders_enabled INTEGER NOT NULL DEFAULT 0 CHECK(orders_enabled = 0),
              params_json TEXT NOT NULL,
              regime_breakdown_json TEXT NOT NULL,
              blockers_json TEXT NOT NULL,
              prev_chain_hash TEXT NOT NULL DEFAULT 'GENESIS_PRUMO_QUANT_SEED42',
              chain_hash TEXT NOT NULL DEFAULT '',
              cost_model_version TEXT NOT NULL DEFAULT 'b3-cost-model-v3.1',
              window_start TEXT NOT NULL DEFAULT '',
              window_end TEXT NOT NULL DEFAULT '',
              holdout_overlap_detected INTEGER NOT NULL DEFAULT 0 CHECK(holdout_overlap_detected IN (0, 1)),
              FOREIGN KEY(hypothesis_id) REFERENCES research_hypotheses(hypothesis_id)
            );

            CREATE INDEX IF NOT EXISTS idx_rtl_symbol_created ON research_trial_ledger(symbol, created_at);
            CREATE INDEX IF NOT EXISTS idx_rtl_hypothesis ON research_trial_ledger(hypothesis_id);

            CREATE TRIGGER IF NOT EXISTS trg_trial_ledger_no_update
            BEFORE UPDATE ON research_trial_ledger
            BEGIN
              SELECT RAISE(ABORT, 'research_trial_ledger é imutável (append-only)');
            END;

            CREATE TRIGGER IF NOT EXISTS trg_trial_ledger_no_delete
            BEFORE DELETE ON research_trial_ledger
            BEGIN
              SELECT RAISE(ABORT, 'research_trial_ledger é append-only');
            END;

            CREATE TABLE IF NOT EXISTS research_run_ledger (
              seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
              run_id TEXT NOT NULL UNIQUE,
              run_hash TEXT NOT NULL,
              created_at TEXT NOT NULL,
              hypothesis_id TEXT NOT NULL DEFAULT '',
              symbol TEXT NOT NULL CHECK(symbol IN ('WIN','WDO')),
              broker TEXT NOT NULL,
              seed INTEGER NOT NULL CHECK(seed = 42),
              costs_validated INTEGER NOT NULL CHECK(costs_validated IN (0, 1)),
              dataset_sha256 TEXT NOT NULL DEFAULT '',
              manifest_sha256 TEXT NOT NULL DEFAULT '',
              tick_audit_status TEXT NOT NULL CHECK(tick_audit_status IN ('PASS','FAIL','MISSING','INVALID','HASH_MISMATCH')),
              quarantine_ratio REAL,
              execution_status TEXT NOT NULL CHECK(execution_status IN ('EXECUTED','CACHED_REUSE','BLOCKED')),
              promotion_allowed INTEGER NOT NULL DEFAULT 0 CHECK(promotion_allowed IN (0, 1)),
              decision TEXT NOT NULL CHECK(decision IN ('AGUARDAR','BLOQUEADO')),
              force_rerun INTEGER NOT NULL DEFAULT 0 CHECK(force_rerun IN (0, 1)),
              orders_enabled INTEGER NOT NULL DEFAULT 0 CHECK(orders_enabled = 0),
              fail_closed INTEGER NOT NULL DEFAULT 1 CHECK(fail_closed = 1),
              params_json TEXT NOT NULL DEFAULT '{}',
              result_sha256 TEXT NOT NULL DEFAULT '',
              blockers_json TEXT NOT NULL DEFAULT '[]',
              prev_chain_hash TEXT NOT NULL DEFAULT 'GENESIS_PRUMO_QUANT_SEED42',
              chain_hash TEXT NOT NULL DEFAULT '',
              m1_manifest_sha256 TEXT NOT NULL DEFAULT '',
              m1_manifest_status TEXT NOT NULL DEFAULT '',
              m1_series_sha256 TEXT NOT NULL DEFAULT '',
              m1_exclusions_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_rrl_run_hash ON research_run_ledger(run_hash, seq_id);
            CREATE INDEX IF NOT EXISTS idx_rrl_manifest ON research_run_ledger(manifest_sha256);

            CREATE TRIGGER IF NOT EXISTS trg_run_ledger_no_update
            BEFORE UPDATE ON research_run_ledger
            BEGIN
              SELECT RAISE(ABORT, 'research_run_ledger é imutável (append-only)');
            END;

            CREATE TRIGGER IF NOT EXISTS trg_run_ledger_no_delete
            BEFORE DELETE ON research_run_ledger
            BEGIN
              SELECT RAISE(ABORT, 'research_run_ledger é append-only');
            END;
            """
        )
        # Migração segura de bancos existentes sem as colunas de hash encadeado
        hyp_cols = {r["name"] for r in db.execute("PRAGMA table_info(research_hypotheses)").fetchall()}
        if "prev_chain_hash" not in hyp_cols:
            db.execute("ALTER TABLE research_hypotheses ADD COLUMN prev_chain_hash TEXT NOT NULL DEFAULT 'GENESIS_PRUMO_QUANT_SEED42'")
        if "chain_hash" not in hyp_cols:
            db.execute("ALTER TABLE research_hypotheses ADD COLUMN chain_hash TEXT NOT NULL DEFAULT ''")
        trl_cols = {r["name"] for r in db.execute("PRAGMA table_info(research_trial_ledger)").fetchall()}
        if "prev_chain_hash" not in trl_cols:
            db.execute("ALTER TABLE research_trial_ledger ADD COLUMN prev_chain_hash TEXT NOT NULL DEFAULT 'GENESIS_PRUMO_QUANT_SEED42'")
        if "chain_hash" not in trl_cols:
            db.execute("ALTER TABLE research_trial_ledger ADD COLUMN chain_hash TEXT NOT NULL DEFAULT ''")
        if "cost_model_version" not in trl_cols:
            db.execute("ALTER TABLE research_trial_ledger ADD COLUMN cost_model_version TEXT NOT NULL DEFAULT 'legacy'")
        if "window_start" not in trl_cols:
            db.execute("ALTER TABLE research_trial_ledger ADD COLUMN window_start TEXT NOT NULL DEFAULT ''")
        if "window_end" not in trl_cols:
            db.execute("ALTER TABLE research_trial_ledger ADD COLUMN window_end TEXT NOT NULL DEFAULT ''")
        if "holdout_overlap_detected" not in trl_cols:
            db.execute("ALTER TABLE research_trial_ledger ADD COLUMN holdout_overlap_detected INTEGER NOT NULL DEFAULT 0")
        if "tick_audit_manifest_sha256" not in trl_cols:
            db.execute("ALTER TABLE research_trial_ledger ADD COLUMN tick_audit_manifest_sha256 TEXT NOT NULL DEFAULT ''")
        if "tick_audit_status" not in trl_cols:
            db.execute("ALTER TABLE research_trial_ledger ADD COLUMN tick_audit_status TEXT NOT NULL DEFAULT ''")
        if "tick_audit_quarantine_ratio" not in trl_cols:
            db.execute("ALTER TABLE research_trial_ledger ADD COLUMN tick_audit_quarantine_ratio REAL")
        rrl_cols = {r["name"] for r in db.execute("PRAGMA table_info(research_run_ledger)").fetchall()}
        if "m1_manifest_sha256" not in rrl_cols:
            db.execute("ALTER TABLE research_run_ledger ADD COLUMN m1_manifest_sha256 TEXT NOT NULL DEFAULT ''")
        if "m1_manifest_status" not in rrl_cols:
            db.execute("ALTER TABLE research_run_ledger ADD COLUMN m1_manifest_status TEXT NOT NULL DEFAULT ''")
        if "m1_series_sha256" not in rrl_cols:
            db.execute("ALTER TABLE research_run_ledger ADD COLUMN m1_series_sha256 TEXT NOT NULL DEFAULT ''")
        if "m1_exclusions_json" not in rrl_cols:
            db.execute("ALTER TABLE research_run_ledger ADD COLUMN m1_exclusions_json TEXT NOT NULL DEFAULT '{}'")
    with _schema_lock:
        _schema_ready.add(key)


def sha256_file(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Arquivo não encontrado para hash SHA-256: {path}")
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _hypothesis_chain_hash(prev_hash: str, hypothesis_hash: str, created_at: str) -> str:
    return _canonical_hash({"prev": prev_hash, "hypothesis_hash": hypothesis_hash, "created_at": created_at})


def _trial_chain_hash(
    prev_hash: str,
    trial_id: str,
    hypothesis_hash: str,
    symbol: str,
    cumulative_n_trials: int,
    net_pnl_brl: float,
    verdict: str,
    created_at: str,
) -> str:
    return _canonical_hash({
        "prev": prev_hash,
        "trial_id": trial_id,
        "hypothesis_hash": hypothesis_hash,
        "symbol": symbol,
        "cumulative_n_trials": int(cumulative_n_trials),
        "net_pnl_brl": round(float(net_pnl_brl), 4),
        "verdict": verdict,
        "created_at": created_at,
    })


def _is_hex_sha256(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    s = value.strip().lower()
    if len(s) != 64:
        return False
    return all(ch in "0123456789abcdef" for ch in s)


def compute_tick_audit_manifest_sha256(report: dict[str, Any]) -> str:
    """Calcula `manifest_sha256` determinístico e endereçado por conteúdo sobre o relatório de auditoria WIN.

    Exclui apenas campos voláteis de tempo/memória e caminho/nome de arquivo para evitar cache por
    nome de arquivo isolado e garantir reprodutibilidade exata com `seed=42`.
    """
    if not isinstance(report, dict):
        raise ValueError("Relatório de auditoria de ticks deve ser um objeto JSON")
    file_sec = report.get("file") if isinstance(report.get("file"), dict) else {}
    metrics_sec = report.get("metrics") if isinstance(report.get("metrics"), dict) else {}
    quar_sec = report.get("quarantine") if isinstance(report.get("quarantine"), dict) else {}
    corr_sec = report.get("corruption") if isinstance(report.get("corruption"), dict) else {}
    gov_sec = report.get("governance") if isinstance(report.get("governance"), dict) else {}

    q_ratio = report.get("quarantine_ratio")
    if q_ratio is None:
        q_ratio = metrics_sec.get("quarantine_ratio", metrics_sec.get("quarantine_rate"))

    canonical = {
        "schema": report.get("schema"),
        "status": report.get("status"),
        "verdict": report.get("verdict"),
        "passed": report.get("passed"),
        "failure_reasons": report.get("failure_reasons"),
        "seed": report.get("seed"),
        "orders_enabled": report.get("orders_enabled"),
        "entry_permitted": report.get("entry_permitted"),
        "fail_closed": report.get("fail_closed"),
        "operational_decision": report.get("operational_decision"),
        "governance": gov_sec,
        "file": {
            "format": file_sec.get("format"),
            "size_bytes": file_sec.get("size_bytes"),
            "sha256": file_sec.get("sha256"),
            "expected_sha256": file_sec.get("expected_sha256"),
            "sha256_match": file_sec.get("sha256_match"),
        },
        "metrics": metrics_sec,
        "quarantine_ratio": q_ratio,
        "quarantine": {
            "fail_closed": quar_sec.get("fail_closed"),
            "triggered": quar_sec.get("triggered"),
            "quarantined_rows": quar_sec.get("quarantined_rows"),
            "quarantine_ratio": quar_sec.get("quarantine_ratio", q_ratio),
            "max_allowed_quarantined_rows": quar_sec.get("max_allowed_quarantined_rows"),
            "quarantine_file_sha256": quar_sec.get("quarantine_file_sha256"),
            "reasons": quar_sec.get("reasons"),
        },
        "corruption": corr_sec,
    }
    return _canonical_hash(canonical)


def validate_win_tick_audit_manifest(
    *,
    audit_report: dict[str, Any] | None = None,
    audit_report_path: Path | str | None = None,
    expected_manifest_sha256: str | None = None,
    expected_dataset_sha256: str | None = None,
) -> dict[str, Any]:
    """Valida em fail-closed o relatório/manifesto de auditoria de ticks WIN (`PASS`/`FAIL`, `manifest_sha256`, `quarantine_ratio`)."""
    safety.assert_runtime_safety_locks()
    blockers: list[str] = []

    report_obj: dict[str, Any] | None = None
    if audit_report is not None:
        if not isinstance(audit_report, dict):
            return {
                "manifest_intact": False,
                "audit_passed": False,
                "tick_audit_status": "INVALID",
                "manifest_sha256": "",
                "dataset_sha256": "",
                "quarantine_ratio": None,
                "blockers": ["Relatório de auditoria de ticks WIN inválido (esperado objeto JSON)"],
                "seed": PRUMO_SEED_REQUIRED,
                "orders_enabled": False,
                "fail_closed": True,
                "decision": "BLOQUEADO",
            }
        report_obj = audit_report
    elif audit_report_path is not None:
        rp = Path(audit_report_path)
        if not rp.is_file():
            return {
                "manifest_intact": False,
                "audit_passed": False,
                "tick_audit_status": "MISSING",
                "manifest_sha256": "",
                "dataset_sha256": "",
                "quarantine_ratio": None,
                "blockers": [f"Relatório de auditoria de ticks WIN ausente: {rp}"],
                "seed": PRUMO_SEED_REQUIRED,
                "orders_enabled": False,
                "fail_closed": True,
                "decision": "BLOQUEADO",
            }
        try:
            parsed = json.loads(rp.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            return {
                "manifest_intact": False,
                "audit_passed": False,
                "tick_audit_status": "INVALID",
                "manifest_sha256": "",
                "dataset_sha256": "",
                "quarantine_ratio": None,
                "blockers": [f"Relatório de auditoria de ticks WIN corrompido/ilegível: {exc}"],
                "seed": PRUMO_SEED_REQUIRED,
                "orders_enabled": False,
                "fail_closed": True,
                "decision": "BLOQUEADO",
            }
        if not isinstance(parsed, dict):
            return {
                "manifest_intact": False,
                "audit_passed": False,
                "tick_audit_status": "INVALID",
                "manifest_sha256": "",
                "dataset_sha256": "",
                "quarantine_ratio": None,
                "blockers": ["Relatório de auditoria de ticks WIN inválido (raiz JSON não é objeto)"],
                "seed": PRUMO_SEED_REQUIRED,
                "orders_enabled": False,
                "fail_closed": True,
                "decision": "BLOQUEADO",
            }
        report_obj = parsed
    else:
        return {
            "manifest_intact": False,
            "audit_passed": False,
            "tick_audit_status": "MISSING",
            "manifest_sha256": "",
            "dataset_sha256": "",
            "quarantine_ratio": None,
            "blockers": ["Relatório de auditoria de ticks WIN ausente (fail-closed)"],
            "seed": PRUMO_SEED_REQUIRED,
            "orders_enabled": False,
            "fail_closed": True,
            "decision": "BLOQUEADO",
        }

    schema = str(report_obj.get("schema") or "")
    raw_status = str(report_obj.get("status") or "").strip().upper()
    file_sec = report_obj.get("file") if isinstance(report_obj.get("file"), dict) else {}
    metrics_sec = report_obj.get("metrics") if isinstance(report_obj.get("metrics"), dict) else {}
    quar_sec = report_obj.get("quarantine") if isinstance(report_obj.get("quarantine"), dict) else {}
    corr_sec = report_obj.get("corruption") if isinstance(report_obj.get("corruption"), dict) else {}

    declared_manifest_sha = str(report_obj.get("manifest_sha256") or "").strip().lower()
    dataset_sha = str(file_sec.get("sha256") or "").strip().lower()

    raw_q_ratio = report_obj.get("quarantine_ratio")
    if raw_q_ratio is None:
        raw_q_ratio = metrics_sec.get("quarantine_ratio", metrics_sec.get("quarantine_rate"))
    q_ratio: float | None = None
    if isinstance(raw_q_ratio, (int, float)) and not isinstance(raw_q_ratio, bool) and math.isfinite(float(raw_q_ratio)):
        q_ratio = round(float(raw_q_ratio), 6)

    schema_invalid = False
    if schema != WIN_TICK_AUDIT_SCHEMA:
        schema_invalid = True
        blockers.append(f"Schema de auditoria inválido: esperado {WIN_TICK_AUDIT_SCHEMA}, recebido {schema!r}")
    if raw_status not in {"PASS", "FAIL"}:
        schema_invalid = True
        blockers.append(f"Status de auditoria inválido: {raw_status!r}")
    if q_ratio is None or q_ratio < 0.0 or q_ratio > 1.0:
        schema_invalid = True
        blockers.append(f"quarantine_ratio ausente ou inválido: {raw_q_ratio!r}")
    if not _is_hex_sha256(declared_manifest_sha):
        schema_invalid = True
        blockers.append("manifest_sha256 ausente ou fora do formato SHA-256 (64 hex)")
    if report_obj.get("orders_enabled") is not False:
        schema_invalid = True
        blockers.append("Relatório viola trava orders_enabled=false")
    if report_obj.get("fail_closed") is not True:
        schema_invalid = True
        blockers.append("Relatório viola trava fail_closed=true")
    if report_obj.get("entry_permitted") is not False:
        schema_invalid = True
        blockers.append("Relatório viola trava entry_permitted=false")
    if report_obj.get("operational_decision") != "AGUARDAR":
        schema_invalid = True
        blockers.append(f"Relatório viola operational_decision='AGUARDAR' (recebido={report_obj.get('operational_decision')!r})")
    if report_obj.get("seed") != PRUMO_SEED_REQUIRED:
        schema_invalid = True
        blockers.append(f"Relatório viola seed=42 (recebido={report_obj.get('seed')!r})")

    hash_mismatch = False
    if not schema_invalid:
        recomputed_manifest_sha = compute_tick_audit_manifest_sha256(report_obj)
        if recomputed_manifest_sha != declared_manifest_sha:
            hash_mismatch = True
            blockers.append(
                f"manifest_sha256 divergente (adulteração ou integridade violada: declarado={declared_manifest_sha}, recomputado={recomputed_manifest_sha})"
            )
        if expected_manifest_sha256 is not None:
            exp_m = str(expected_manifest_sha256).strip().lower()
            if not _is_hex_sha256(exp_m) or declared_manifest_sha != exp_m:
                hash_mismatch = True
                blockers.append(f"manifest_sha256 diverge do esperado (esperado={exp_m}, obtido={declared_manifest_sha})")
        if expected_dataset_sha256 is not None:
            exp_d = str(expected_dataset_sha256).strip().lower()
            if not _is_hex_sha256(dataset_sha) or dataset_sha != exp_d:
                hash_mismatch = True
                blockers.append(f"dataset_sha256 do manifesto diverge do esperado (esperado={exp_d}, obtido={dataset_sha})")

    manifest_intact = (not schema_invalid) and (not hash_mismatch)

    if schema_invalid:
        eff_status = "INVALID"
    elif hash_mismatch:
        eff_status = "HASH_MISMATCH"
    else:
        eff_status = raw_status

    audit_passed = False
    if manifest_intact:
        if raw_status != "PASS" or report_obj.get("passed") is not True:
            reasons = report_obj.get("failure_reasons") or []
            blockers.append(
                f"Auditoria de ticks WIN reprovada (status={raw_status}, quarantine_ratio={q_ratio}, failure_reasons={reasons})"
            )
        elif not _is_hex_sha256(dataset_sha):
            eff_status = "INVALID"
            manifest_intact = False
            blockers.append("SHA-256 do arquivo de ticks ausente/inválido no relatório PASS")
        elif bool(quar_sec.get("triggered")) or bool(corr_sec.get("corrupted")):
            blockers.append("Relatório inconsistente: quarentena ou corrupção ativa sob status PASS (fail-closed)")
        else:
            audit_passed = True

    return {
        "manifest_intact": manifest_intact,
        "audit_passed": audit_passed,
        "tick_audit_status": eff_status,
        "manifest_sha256": declared_manifest_sha if _is_hex_sha256(declared_manifest_sha) else "",
        "dataset_sha256": dataset_sha if _is_hex_sha256(dataset_sha) else "",
        "quarantine_ratio": q_ratio,
        "blockers": blockers,
        "seed": PRUMO_SEED_REQUIRED,
        "orders_enabled": False,
        "fail_closed": True,
        "decision": "AGUARDAR" if audit_passed else "BLOQUEADO",
    }


def compute_run_hash(
    *,
    symbol: str,
    broker: str,
    seed: int,
    manifest_sha256: str,
    dataset_sha256: str = "",
    hypothesis_id: str = "",
    params: dict[str, Any] | None = None,
    window_start: str = "",
    window_end: str = "",
    m1_manifest_sha256: str = "",
    m1_series_sha256: str = "",
) -> str:
    """Calcula `run_hash` determinístico incluindo `manifest_sha256` (e manifesto M1 quando presente; nunca cacheia por nome de arquivo)."""
    payload: dict[str, Any] = {
        "symbol": str(symbol).strip().upper(),
        "broker": str(broker).strip().lower(),
        "seed": int(seed),
        "hypothesis_id": str(hypothesis_id or "").strip(),
        "dataset_sha256": str(dataset_sha256 or "").strip().lower(),
        "manifest_sha256": str(manifest_sha256 or "").strip().lower(),
        "params": params or {},
        "window_start": str(window_start or "").strip(),
        "window_end": str(window_end or "").strip(),
    }
    if m1_manifest_sha256:
        payload["m1_manifest_sha256"] = str(m1_manifest_sha256).strip().lower()
    if m1_series_sha256:
        payload["m1_series_sha256"] = str(m1_series_sha256).strip().lower()
    return _canonical_hash(payload)


def compute_win_m1_manifest_sha256(manifest: dict[str, Any]) -> str:
    """Calcula `manifest_sha256` canônico sobre o manifesto de barras M1 OHLCV geradas a partir de ticks WIN."""
    if not isinstance(manifest, dict):
        raise ValueError("Manifesto M1 deve ser um objeto JSON")
    inp = manifest.get("input") if isinstance(manifest.get("input"), dict) else {}
    out = manifest.get("output") if isinstance(manifest.get("output"), dict) else {}
    gov = manifest.get("governance") if isinstance(manifest.get("governance"), dict) else {}
    exq = manifest.get("exclusions_and_quarantine") if isinstance(manifest.get("exclusions_and_quarantine"), dict) else {}
    return _canonical_hash({
        "schema": manifest.get("schema"),
        "status": manifest.get("status"),
        "passed": manifest.get("passed"),
        "failure_reasons": manifest.get("failure_reasons"),
        "governance": gov,
        "input_sha256": inp.get("sha256"),
        "tick_audit_manifest_sha256": inp.get("tick_audit_manifest_sha256"),
        "m1_series_sha256": out.get("m1_series_sha256"),
        "bars_count": out.get("bars_count"),
        "exclusions_and_quarantine": exq,
    })


def validate_win_m1_manifest(
    *,
    m1_manifest: dict[str, Any] | None = None,
    m1_manifest_path: Path | str | None = None,
    expected_m1_manifest_sha256: str | None = None,
    expected_tick_audit_manifest_sha256: str | None = None,
    expected_input_sha256: str | None = None,
) -> dict[str, Any]:
    """Valida em fail-closed o manifesto JSON de barras M1 OHLCV WIN (sem reler o Parquet inteiro)."""
    safety.assert_runtime_safety_locks()
    blockers: list[str] = []

    def _fail_payload(status_code: str, msg: str) -> dict[str, Any]:
        return {
            "manifest_intact": False,
            "m1_passed": False,
            "m1_status": status_code,
            "m1_manifest_sha256": "",
            "tick_audit_manifest_sha256": "",
            "tick_audit_status": "",
            "dataset_sha256": "",
            "m1_series_sha256": "",
            "bars_count": 0,
            "exclusions_summary": {},
            "blockers": [msg],
            "seed": PRUMO_SEED_REQUIRED,
            "orders_enabled": False,
            "fail_closed": True,
            "decision": "BLOQUEADO",
        }

    obj: dict[str, Any] | None = None
    if m1_manifest is not None:
        if not isinstance(m1_manifest, dict):
            return _fail_payload("INVALID", "Manifesto M1 inválido (esperado objeto JSON)")
        obj = m1_manifest
    elif m1_manifest_path is not None:
        mp = Path(m1_manifest_path)
        if not mp.is_file():
            return _fail_payload("MISSING", f"Manifesto M1 ausente: {mp}")
        try:
            parsed = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            return _fail_payload("INVALID", f"Manifesto M1 corrompido/ilegível: {exc}")
        if not isinstance(parsed, dict):
            return _fail_payload("INVALID", "Manifesto M1 inválido (raiz JSON não é objeto)")
        obj = parsed
    else:
        return _fail_payload("MISSING", "Manifesto M1 ausente (fail-closed)")

    schema = str(obj.get("schema") or "")
    raw_status = str(obj.get("status") or "").strip().upper()
    gov = obj.get("governance") if isinstance(obj.get("governance"), dict) else {}
    inp = obj.get("input") if isinstance(obj.get("input"), dict) else {}
    out = obj.get("output") if isinstance(obj.get("output"), dict) else {}
    exq = obj.get("exclusions_and_quarantine") if isinstance(obj.get("exclusions_and_quarantine"), dict) else {}
    l1q = exq.get("l1_quarantine") if isinstance(exq.get("l1_quarantine"), dict) else {}
    q_corr = l1q.get("QUARANTINE_CORRUPTION") if isinstance(l1q.get("QUARANTINE_CORRUPTION"), dict) else None
    q_micro = l1q.get("QUARANTINE_MICROSTRUCTURE_AMBIGUOUS") if isinstance(l1q.get("QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"), dict) else None

    declared_m1_sha = str(obj.get("manifest_sha256") or "").strip().lower()
    tick_audit_sha = str(inp.get("tick_audit_manifest_sha256") or "").strip().lower()
    tick_audit_st = str(inp.get("tick_audit_status") or "").strip().upper()
    dataset_sha = str(inp.get("sha256") or "").strip().lower()
    m1_series_sha = str(out.get("m1_series_sha256") or "").strip().lower()
    bars_count_raw = out.get("bars_count")
    bars_count = int(bars_count_raw) if isinstance(bars_count_raw, int) and not isinstance(bars_count_raw, bool) else -1

    schema_invalid = False
    if schema != WIN_M1_MANIFEST_SCHEMA:
        schema_invalid = True
        blockers.append(f"Schema M1 inválido: esperado {WIN_M1_MANIFEST_SCHEMA}, recebido {schema!r}")
    if raw_status not in {"PASS", "FAIL"}:
        schema_invalid = True
        blockers.append(f"Status M1 inválido: {raw_status!r}")
    if not _is_hex_sha256(declared_m1_sha):
        schema_invalid = True
        blockers.append("manifest_sha256 do manifesto M1 ausente ou fora do formato SHA-256 (64 hex)")
    if not _is_hex_sha256(tick_audit_sha):
        schema_invalid = True
        blockers.append("Vinculação obrigatória ausente/inválida: input.tick_audit_manifest_sha256 deve ser SHA-256 (64 hex)")
    if obj.get("orders_enabled") is not False:
        schema_invalid = True
        blockers.append("Manifesto M1 viola trava orders_enabled=false")
    if obj.get("entry_permitted") is not False:
        schema_invalid = True
        blockers.append("Manifesto M1 viola trava entry_permitted=false")
    if obj.get("fail_closed") is not True:
        schema_invalid = True
        blockers.append("Manifesto M1 viola trava fail_closed=true")
    if obj.get("operational_decision") != "AGUARDAR":
        schema_invalid = True
        blockers.append(f"Manifesto M1 viola operational_decision='AGUARDAR' (recebido={obj.get('operational_decision')!r})")
    if obj.get("seed") != PRUMO_SEED_REQUIRED:
        schema_invalid = True
        blockers.append(f"Manifesto M1 viola seed=42 (recebido={obj.get('seed')!r})")

    # Validação estrita de relógio BRT sem duplo offset UTC->BRT
    clock_tz = str(gov.get("clock_tz") or "").strip().upper()
    epoch_mode = str(gov.get("epoch_mode") or "").strip().upper()
    if clock_tz != "BRT":
        schema_invalid = True
        blockers.append(f"Manifesto M1 viola clock_tz='BRT' (recebido={gov.get('clock_tz')!r})")
    if gov.get("double_offset_guard_active") is not True:
        schema_invalid = True
        blockers.append("Manifesto M1 não comprova double_offset_guard_active=true")
    if epoch_mode not in {"MT5_BROKER_BRT_PACKED_AS_UTC", "NAIVE_BRT_TEXT"}:
        schema_invalid = True
        blockers.append(f"Manifesto M1 com epoch_mode incompatível com BRT sem duplo offset: {gov.get('epoch_mode')!r}")

    # Validação obrigatória das contagens de exclusão e quarentenas separadas
    req_int_fields = (
        "excluded_closing_call_auction_rows",
        "excluded_pre_open_rows",
        "excluded_post_close_rows",
        "ignored_quote_only_rows",
        "ignored_quote_only_crossed_bbo_rows",
        "included_continuous_trade_rows",
    )
    for k in req_int_fields:
        v = exq.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            schema_invalid = True
            blockers.append(f"Contagem de exclusão obrigatória ausente/inválida em manifesto M1: {k}={v!r}")
    if q_corr is None or q_micro is None:
        schema_invalid = True
        blockers.append("Quarentenas L1 obrigatórias ausentes (QUARANTINE_CORRUPTION / QUARANTINE_MICROSTRUCTURE_AMBIGUOUS)")

    hash_mismatch = False
    if not schema_invalid:
        recomputed_m1_sha = compute_win_m1_manifest_sha256(obj)
        if recomputed_m1_sha != declared_m1_sha:
            hash_mismatch = True
            blockers.append(
                f"manifest_sha256 do manifesto M1 divergente (adulteração detectada: declarado={declared_m1_sha}, recomputado={recomputed_m1_sha})"
            )
        if expected_m1_manifest_sha256 is not None:
            exp_m1 = str(expected_m1_manifest_sha256).strip().lower()
            if not _is_hex_sha256(exp_m1) or declared_m1_sha != exp_m1:
                hash_mismatch = True
                blockers.append(f"m1_manifest_sha256 diverge do esperado (esperado={exp_m1}, obtido={declared_m1_sha})")
        if expected_tick_audit_manifest_sha256 is not None:
            exp_ta = str(expected_tick_audit_manifest_sha256).strip().lower()
            if not _is_hex_sha256(exp_ta) or tick_audit_sha != exp_ta:
                hash_mismatch = True
                blockers.append(f"tick_audit_manifest_sha256 no manifesto M1 diverge da auditoria de origem (esperado={exp_ta}, obtido={tick_audit_sha})")
        if expected_input_sha256 is not None:
            exp_in = str(expected_input_sha256).strip().lower()
            if not _is_hex_sha256(dataset_sha) or dataset_sha != exp_in:
                hash_mismatch = True
                blockers.append(f"input.sha256 no manifesto M1 diverge do esperado (esperado={exp_in}, obtido={dataset_sha})")

    manifest_intact = (not schema_invalid) and (not hash_mismatch)
    if schema_invalid:
        eff_status = "INVALID"
    elif hash_mismatch:
        eff_status = "HASH_MISMATCH"
    else:
        eff_status = raw_status

    m1_passed = False
    if manifest_intact:
        if raw_status != "PASS" or obj.get("passed") is not True:
            blockers.append(
                f"Manifesto M1 reprovado (status={raw_status}, failure_reasons={obj.get('failure_reasons') or []})"
            )
        elif bars_count <= 0 or not _is_hex_sha256(m1_series_sha):
            eff_status = "INVALID"
            manifest_intact = False
            blockers.append("Manifesto M1 PASS inconsistente: bars_count <= 0 ou m1_series_sha256 inválido")
        else:
            m1_passed = True

    exclusions_summary = (
        {
            "included_continuous_trade_rows": int(exq.get("included_continuous_trade_rows", 0)),
            "ignored_quote_only_rows": int(exq.get("ignored_quote_only_rows", 0)),
            "ignored_quote_only_crossed_bbo_rows": int(exq.get("ignored_quote_only_crossed_bbo_rows", 0)),
            "excluded_closing_call_auction_rows": int(exq.get("excluded_closing_call_auction_rows", 0)),
            "excluded_pre_open_rows": int(exq.get("excluded_pre_open_rows", 0)),
            "excluded_post_close_rows": int(exq.get("excluded_post_close_rows", 0)),
            "quarantine_corruption_crossed_quote_only_rows": int((q_corr or {}).get("crossed_quote_only_rows", 0)),
            "quarantine_corruption_crossed_trade_bbo_rows": int((q_corr or {}).get("crossed_trade_bbo_rows", 0)),
            "quarantine_corruption_structural_rows": int((q_corr or {}).get("structural_corrupt_rows", 0)),
            "quarantine_microstructure_ambiguous_rows": int((q_micro or {}).get("ambiguous_flag_rows", 0)),
            "quarantine_microstructure_auction_excluded_rows": int((q_micro or {}).get("auction_rows_excluded", 0)),
        }
        if not schema_invalid
        else {}
    )

    return {
        "manifest_intact": manifest_intact,
        "m1_passed": m1_passed,
        "m1_status": eff_status,
        "m1_manifest_sha256": declared_m1_sha if _is_hex_sha256(declared_m1_sha) else "",
        "tick_audit_manifest_sha256": tick_audit_sha if _is_hex_sha256(tick_audit_sha) else "",
        "tick_audit_status": tick_audit_st,
        "dataset_sha256": dataset_sha if _is_hex_sha256(dataset_sha) else "",
        "m1_series_sha256": m1_series_sha if _is_hex_sha256(m1_series_sha) else "",
        "bars_count": max(0, bars_count),
        "exclusions_summary": exclusions_summary,
        "blockers": blockers,
        "seed": PRUMO_SEED_REQUIRED,
        "orders_enabled": False,
        "fail_closed": True,
        "decision": "AGUARDAR" if m1_passed else "BLOQUEADO",
    }


def _run_chain_hash(
    prev_hash: str,
    run_id: str,
    run_hash: str,
    manifest_sha256: str,
    tick_audit_status: str,
    quarantine_ratio: float | None,
    execution_status: str,
    decision: str,
    created_at: str,
) -> str:
    return _canonical_hash({
        "prev": prev_hash,
        "run_id": run_id,
        "run_hash": run_hash,
        "manifest_sha256": manifest_sha256,
        "tick_audit_status": tick_audit_status,
        "quarantine_ratio": round(float(quarantine_ratio), 6) if quarantine_ratio is not None else None,
        "execution_status": execution_status,
        "decision": decision,
        "created_at": created_at,
    })


def _append_run_ledger_jsonl(path: Path, entry: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())


def record_win_tick_run(
    *,
    symbol: str = "WIN",
    broker: str = "inter",
    seed: int = PRUMO_SEED_REQUIRED,
    hypothesis_id: str = "",
    params: dict[str, Any] | None = None,
    window_start: str = "",
    window_end: str = "",
    audit_report: dict[str, Any] | None = None,
    audit_report_path: Path | str | None = None,
    expected_manifest_sha256: str | None = None,
    expected_dataset_sha256: str | None = None,
    force_rerun: bool = False,
    run_fn: Any | None = None,
    config_dir: Path | None = None,
    jsonl_path: Path | str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Vincula `manifest_sha256`, `status` e `quarantine_ratio` ao ledger append-only de runs (SQLite + JSONL).

    Regras fail-closed:
    - Rejeita `orders_enabled!=false`, `fail_closed!=true` ou `seed!=42`.
    - Bloqueia `WDO` e corretoras sem validação SINACOR (`costs_validated=false`), registrando o motivo no ledger.
    - Bloqueia promoção/execução se o relatório de auditoria estiver ausente, inválido, com hash divergente
      ou `status != 'PASS'`, registrando o motivo no ledger.
    - Inclui `manifest_sha256` em `run_hash` (nunca reutiliza cache apenas por nome de arquivo).
    - Respeita `force_rerun=True` somente quando o manifesto está criptograficamente íntegro e `PASS`.
    """
    safety.assert_runtime_safety_locks()
    initialize_research_ledger_storage()

    sym = str(symbol or "").strip().upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"symbol deve ser WIN ou WDO (recebido: {symbol!r})")
    if not isinstance(seed, int) or isinstance(seed, bool) or seed != PRUMO_SEED_REQUIRED:
        raise ValueError(f"seed obrigatória = {PRUMO_SEED_REQUIRED} (determinismo PRUMO)")
    brk = str(broker or "").strip().lower()
    if not brk:
        raise ValueError("broker obrigatório")

    eff_params = dict(params or {})
    eff_cfg_dir = Path(config_dir) if config_dir is not None else (Path(__file__).resolve().parents[2] / "config")
    blockers: list[str] = []

    # 1. Validação de custos B3 / SINACOR (bloqueia WDO e corretoras não validadas)
    costs_validated = False
    try:
        specs = load_contract_specs(eff_cfg_dir)
        spec = specs.get(sym)
        brk_cost = broker_costs.resolve_broker_costs(eff_cfg_dir, symbol=sym, broker_id=brk)
        spec_val = bool(spec.validated) if spec is not None else False
        brk_val = bool(brk_cost.get("validated", False))
        costs_validated = spec_val and brk_val
        if not spec_val:
            blockers.append(f"Contrato {sym} com custos não validados (bloqueio fail-closed WDO/SINACOR)")
        if not brk_val:
            blockers.append(f"Custos da corretora '{brk}' para {sym} sem validação SINACOR ({brk_cost.get('reason')})")
    except Exception as exc:
        costs_validated = False
        blockers.append(f"Falha ao validar custos/SINACOR para {sym}/{brk}: {exc}")

    # 2. Validação criptográfica e semântica do manifesto de auditoria de ticks WIN
    audit_check = validate_win_tick_audit_manifest(
        audit_report=audit_report,
        audit_report_path=audit_report_path,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_dataset_sha256=expected_dataset_sha256,
    )
    blockers.extend(audit_check["blockers"])
    if force_rerun and not audit_check["manifest_intact"]:
        blockers.append("--force-rerun recusado: manifesto de auditoria ausente, inválido ou com hash divergente (fail-closed)")

    manifest_sha = str(audit_check["manifest_sha256"])
    dataset_sha = str(audit_check["dataset_sha256"] or (expected_dataset_sha256 or "")).strip().lower()
    tick_status = str(audit_check["tick_audit_status"])
    q_ratio = audit_check["quarantine_ratio"]

    run_hash = compute_run_hash(
        symbol=sym,
        broker=brk,
        seed=seed,
        manifest_sha256=manifest_sha,
        dataset_sha256=dataset_sha,
        hypothesis_id=hypothesis_id,
        params=eff_params,
        window_start=window_start,
        window_end=window_end,
    )

    eff_run_id = str(run_id or f"run-{uuid.uuid4().hex[:14]}").strip()
    now = datetime.now(timezone.utc).isoformat()
    eff_jsonl = Path(jsonl_path) if jsonl_path is not None else (data_dir() / "research_run_ledger.jsonl")

    can_execute = (len(blockers) == 0) and costs_validated and bool(audit_check["manifest_intact"]) and bool(audit_check["audit_passed"])
    cache_hit = False
    run_output: dict[str, Any] | None = None
    result_sha256 = ""

    with connect() as db:
        prior_exec = None
        if can_execute and manifest_sha:
            prior_exec = db.execute(
                """
                SELECT run_id, result_sha256
                FROM research_run_ledger
                WHERE run_hash = ?
                  AND manifest_sha256 = ?
                  AND tick_audit_status = 'PASS'
                  AND execution_status = 'EXECUTED'
                ORDER BY seq_id DESC
                LIMIT 1
                """,
                (run_hash, manifest_sha),
            ).fetchone()

        if not can_execute:
            exec_status = "BLOCKED"
            promotion_allowed = False
            decision = "BLOQUEADO"
        elif prior_exec is not None and not force_rerun:
            exec_status = "CACHED_REUSE"
            cache_hit = True
            promotion_allowed = True
            decision = "AGUARDAR"
            result_sha256 = str(prior_exec["result_sha256"] or "")
        else:
            exec_status = "EXECUTED"
            promotion_allowed = True
            decision = "AGUARDAR"
            if callable(run_fn):
                run_output = run_fn({
                    "run_id": eff_run_id,
                    "run_hash": run_hash,
                    "symbol": sym,
                    "broker": brk,
                    "seed": PRUMO_SEED_REQUIRED,
                    "manifest_sha256": manifest_sha,
                    "dataset_sha256": dataset_sha,
                    "quarantine_ratio": q_ratio,
                    "params": eff_params,
                })
                result_sha256 = _canonical_hash({
                    "run_hash": run_hash,
                    "seed": PRUMO_SEED_REQUIRED,
                    "output": run_output if isinstance(run_output, dict) else {"value": run_output},
                })
            else:
                result_sha256 = _canonical_hash({
                    "run_hash": run_hash,
                    "manifest_sha256": manifest_sha,
                    "seed": PRUMO_SEED_REQUIRED,
                    "quarantine_ratio": q_ratio,
                })

        last_r = db.execute(
            "SELECT chain_hash FROM research_run_ledger ORDER BY seq_id DESC LIMIT 1"
        ).fetchone()
        prev_r_chain = (last_r["chain_hash"] if (last_r and last_r["chain_hash"]) else CHAIN_GENESIS)
        r_chain = _run_chain_hash(
            prev_r_chain,
            eff_run_id,
            run_hash,
            manifest_sha,
            tick_status,
            q_ratio,
            exec_status,
            decision,
            now,
        )
        try:
            db.execute(
                """
                INSERT INTO research_run_ledger(
                  run_id, run_hash, created_at, hypothesis_id, symbol, broker, seed,
                  costs_validated, dataset_sha256, manifest_sha256, tick_audit_status,
                  quarantine_ratio, execution_status, promotion_allowed, decision,
                  force_rerun, orders_enabled, fail_closed, params_json, result_sha256,
                  blockers_json, prev_chain_hash, chain_hash
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,1,?,?,?,?,?)
                """,
                (
                    eff_run_id,
                    run_hash,
                    now,
                    str(hypothesis_id or "").strip(),
                    sym,
                    brk,
                    PRUMO_SEED_REQUIRED,
                    1 if costs_validated else 0,
                    dataset_sha,
                    manifest_sha,
                    tick_status,
                    round(float(q_ratio), 6) if q_ratio is not None else None,
                    exec_status,
                    1 if promotion_allowed else 0,
                    decision,
                    1 if force_rerun else 0,
                    json.dumps(eff_params, ensure_ascii=False, sort_keys=True),
                    result_sha256,
                    json.dumps(blockers, ensure_ascii=False),
                    prev_r_chain,
                    r_chain,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"run_id duplicado no ledger append-only: {eff_run_id}") from exc

    record: dict[str, Any] = {
        "schema": "prumo-win-tick-run-ledger-entry-v1",
        "run_id": eff_run_id,
        "run_hash": run_hash,
        "created_at": now,
        "hypothesis_id": str(hypothesis_id or "").strip(),
        "symbol": sym,
        "broker": brk,
        "seed": PRUMO_SEED_REQUIRED,
        "costs_validated": costs_validated,
        "dataset_sha256": dataset_sha,
        "manifest_sha256": manifest_sha,
        "tick_audit_status": tick_status,
        "quarantine_ratio": round(float(q_ratio), 6) if q_ratio is not None else None,
        "manifest_intact": bool(audit_check["manifest_intact"]),
        "execution_status": exec_status,
        "cache_hit": cache_hit,
        "force_rerun": bool(force_rerun),
        "promotion_allowed": promotion_allowed,
        "decision": decision,
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
        "params": eff_params,
        "result_sha256": result_sha256,
        "blockers": blockers,
        "prev_chain_hash": prev_r_chain,
        "chain_hash": r_chain,
        "jsonl_path": str(eff_jsonl),
    }
    if run_output is not None:
        record["run_output"] = run_output

    _append_run_ledger_jsonl(eff_jsonl, {k: v for k, v in record.items() if k != "run_output"})
    return record


def list_runs(
    *,
    symbol: str | None = None,
    run_hash: str | None = None,
    manifest_sha256: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Lista entradas append-only do `research_run_ledger` (mais recentes primeiro)."""
    initialize_research_ledger_storage()
    clauses: list[str] = []
    args: list[Any] = []
    if symbol:
        clauses.append("symbol = ?")
        args.append(symbol.strip().upper())
    if run_hash:
        clauses.append("run_hash = ?")
        args.append(run_hash.strip().lower())
    if manifest_sha256:
        clauses.append("manifest_sha256 = ?")
        args.append(manifest_sha256.strip().lower())
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as db:
        rows = db.execute(
            f"SELECT * FROM research_run_ledger {where} ORDER BY seq_id DESC LIMIT ?",
            (*args, max(1, min(int(limit), 500))),
        ).fetchall()
        total = int(db.execute(f"SELECT COUNT(*) FROM research_run_ledger {where}", args).fetchone()[0])

    items = [
        {
            "seq_id": r["seq_id"],
            "run_id": r["run_id"],
            "run_hash": r["run_hash"],
            "created_at": r["created_at"],
            "hypothesis_id": r["hypothesis_id"],
            "symbol": r["symbol"],
            "broker": r["broker"],
            "seed": r["seed"],
            "costs_validated": bool(r["costs_validated"]),
            "dataset_sha256": r["dataset_sha256"],
            "manifest_sha256": r["manifest_sha256"],
            "tick_audit_status": r["tick_audit_status"],
            "quarantine_ratio": r["quarantine_ratio"],
            "execution_status": r["execution_status"],
            "promotion_allowed": bool(r["promotion_allowed"]),
            "decision": r["decision"],
            "force_rerun": bool(r["force_rerun"]),
            "params": json.loads(r["params_json"]),
            "result_sha256": r["result_sha256"],
            "blockers": json.loads(r["blockers_json"]),
            "prev_chain_hash": r["prev_chain_hash"],
            "chain_hash": r["chain_hash"],
            "m1_manifest_sha256": r["m1_manifest_sha256"] if "m1_manifest_sha256" in r.keys() else "",
            "m1_manifest_status": r["m1_manifest_status"] if "m1_manifest_status" in r.keys() else "",
            "m1_series_sha256": r["m1_series_sha256"] if "m1_series_sha256" in r.keys() else "",
            "m1_exclusions": json.loads(r["m1_exclusions_json"]) if "m1_exclusions_json" in r.keys() and r["m1_exclusions_json"] else {},
            "orders_enabled": False,
            "fail_closed": True,
        }
        for r in rows
    ]
    return {"items": items, "count": len(items), "total_runs": total, "orders_enabled": False, "fail_closed": True}


def record_win_m1_run(
    *,
    symbol: str = "WIN",
    broker: str = "inter",
    seed: int = PRUMO_SEED_REQUIRED,
    hypothesis_id: str = "",
    params: dict[str, Any] | None = None,
    window_start: str = "",
    window_end: str = "",
    m1_manifest: dict[str, Any] | None = None,
    m1_manifest_path: Path | str | None = None,
    expected_m1_manifest_sha256: str | None = None,
    tick_audit_report: dict[str, Any] | None = None,
    tick_audit_report_path: Path | str | None = None,
    expected_tick_audit_manifest_sha256: str | None = None,
    require_tick_audit_pass: bool = True,
    force_rerun: bool = False,
    run_fn: Any | None = None,
    config_dir: Path | None = None,
    jsonl_path: Path | str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Integra e valida o manifesto de barras M1 OHLCV WIN contra `research_run_ledger` (SQLite + JSONL append-only).

    Regras fail-closed:
    - Verifica integridade prévia da cadeia SHA-256 (`verify_ledger_chain`); se rompida, bloqueia sem bypass.
    - Bloqueia `WDO`, corretoras sem SINACOR, `seed != 42` ou travas ambientais violadas.
    - Valida o manifesto M1 JSON pontualmente (sem reprocessar o Parquet), exigindo vinculação ao
      `manifest_sha256` da auditoria de ticks de origem, `clock_tz='BRT'` sem duplo offset, contagens de
      exclusão (`CLOSING_CALL_AUCTION`, `PRE_OPEN`, `POST_CLOSE`, quarentenas separadas) e `status == 'PASS'`.
    - Nunca permite bypass via `force_rerun=True` em caso de manifesto ausente/adulterado/divergente/`FAIL`
      ou cadeia rompida; registra o bloqueio no ledger append-only (SQLite + JSONL).
    """
    safety.assert_runtime_safety_locks()
    initialize_research_ledger_storage()

    sym = str(symbol or "").strip().upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"symbol deve ser WIN ou WDO (recebido: {symbol!r})")
    if not isinstance(seed, int) or isinstance(seed, bool) or seed != PRUMO_SEED_REQUIRED:
        raise ValueError(f"seed obrigatória = {PRUMO_SEED_REQUIRED} (determinismo PRUMO)")
    brk = str(broker or "").strip().lower()
    if not brk:
        raise ValueError("broker obrigatório")

    eff_params = dict(params or {})
    eff_cfg_dir = Path(config_dir) if config_dir is not None else (Path(__file__).resolve().parents[2] / "config")
    blockers: list[str] = []

    # 1. Integridade criptográfica da cadeia SHA-256 do ledger ANTES de qualquer promoção/execução
    chain_before = verify_ledger_chain()
    chain_valid_before = bool(chain_before["valid"])
    if not chain_valid_before:
        blockers.append(
            "Cadeia SHA-256 do ledger rompida (verify_ledger_chain=False; fail-closed): "
            + "; ".join(chain_before["errors"])
        )

    # 2. Validação de custos B3 / SINACOR (bloqueia WDO e corretoras sem validação)
    costs_validated = False
    try:
        specs = load_contract_specs(eff_cfg_dir)
        spec = specs.get(sym)
        brk_cost = broker_costs.resolve_broker_costs(eff_cfg_dir, symbol=sym, broker_id=brk)
        spec_val = bool(spec.validated) if spec is not None else False
        brk_val = bool(brk_cost.get("validated", False))
        costs_validated = spec_val and brk_val
        if not spec_val:
            blockers.append(f"Contrato {sym} com custos não validados (bloqueio fail-closed WDO/SINACOR)")
        if not brk_val:
            blockers.append(f"Custos da corretora '{brk}' para {sym} sem validação SINACOR ({brk_cost.get('reason')})")
    except Exception as exc:
        costs_validated = False
        blockers.append(f"Falha ao validar custos/SINACOR para {sym}/{brk}: {exc}")

    # 3. Validação opcional da auditoria de ticks de origem (se fornecida diretamente)
    ta_check: dict[str, Any] | None = None
    eff_exp_ta_sha = expected_tick_audit_manifest_sha256
    eff_exp_ds_sha: str | None = None
    if tick_audit_report is not None or tick_audit_report_path is not None:
        ta_check = validate_win_tick_audit_manifest(
            audit_report=tick_audit_report,
            audit_report_path=tick_audit_report_path,
            expected_manifest_sha256=expected_tick_audit_manifest_sha256,
        )
        if ta_check["manifest_sha256"]:
            eff_exp_ta_sha = ta_check["manifest_sha256"]
        if ta_check["dataset_sha256"]:
            eff_exp_ds_sha = ta_check["dataset_sha256"]
        if not ta_check["manifest_intact"]:
            blockers.extend(ta_check["blockers"])
        elif require_tick_audit_pass and not ta_check["audit_passed"]:
            blockers.extend(ta_check["blockers"])

    # 4. Validação pontual do manifesto M1 OHLCV (sem reler o Parquet)
    m1_check = validate_win_m1_manifest(
        m1_manifest=m1_manifest,
        m1_manifest_path=m1_manifest_path,
        expected_m1_manifest_sha256=expected_m1_manifest_sha256,
        expected_tick_audit_manifest_sha256=eff_exp_ta_sha,
        expected_input_sha256=eff_exp_ds_sha,
    )
    blockers.extend(m1_check["blockers"])

    # Se a auditoria de ticks não foi passada em separado, ainda exige status PASS registrado quando require_tick_audit_pass=True
    if ta_check is None and require_tick_audit_pass and m1_check["manifest_intact"]:
        if m1_check["tick_audit_status"] != "PASS":
            blockers.append(
                f"Auditoria de ticks de origem vinculada ao manifesto M1 não está PASS "
                f"(tick_audit_status={m1_check['tick_audit_status']!r}; fail-closed)"
            )

    manifest_sha = str(m1_check["tick_audit_manifest_sha256"] or (ta_check["manifest_sha256"] if ta_check else ""))
    m1_sha = str(m1_check["m1_manifest_sha256"])
    m1_series_sha = str(m1_check["m1_series_sha256"])
    dataset_sha = str(m1_check["dataset_sha256"] or (ta_check["dataset_sha256"] if ta_check else ""))

    # Status consolidado de auditoria para coluna `tick_audit_status` com CHECK válido
    if not chain_valid_before:
        eff_tick_status = "HASH_MISMATCH"
    elif ta_check is not None:
        eff_tick_status = str(ta_check["tick_audit_status"])
    elif m1_check["m1_status"] in {"PASS", "FAIL", "MISSING", "INVALID", "HASH_MISMATCH"}:
        eff_tick_status = (
            m1_check["tick_audit_status"]
            if (m1_check["m1_status"] == "PASS" and m1_check["tick_audit_status"] in {"PASS", "FAIL", "MISSING", "INVALID", "HASH_MISMATCH"})
            else m1_check["m1_status"]
        )
    else:
        eff_tick_status = "INVALID"

    q_ratio: float | None = ta_check["quarantine_ratio"] if ta_check is not None else None
    if q_ratio is None and m1_check["exclusions_summary"]:
        inc_t = int(m1_check["exclusions_summary"].get("included_continuous_trade_rows", 0))
        amb_t = int(m1_check["exclusions_summary"].get("quarantine_microstructure_ambiguous_rows", 0))
        q_ratio = round(amb_t / inc_t, 6) if inc_t > 0 else 0.0

    can_execute = (
        chain_valid_before
        and costs_validated
        and bool(m1_check["manifest_intact"])
        and bool(m1_check["m1_passed"])
        and (len(blockers) == 0)
    )
    if force_rerun and not can_execute:
        blockers.append("--force-rerun recusado em fail-closed: manifesto M1/auditoria ou cadeia SHA-256 não íntegros")

    run_hash = compute_run_hash(
        symbol=sym,
        broker=brk,
        seed=seed,
        manifest_sha256=manifest_sha,
        dataset_sha256=dataset_sha,
        hypothesis_id=hypothesis_id,
        params=eff_params,
        window_start=window_start,
        window_end=window_end,
        m1_manifest_sha256=m1_sha,
        m1_series_sha256=m1_series_sha,
    )

    eff_run_id = str(run_id or f"run-m1-{uuid.uuid4().hex[:12]}").strip()
    now = datetime.now(timezone.utc).isoformat()
    eff_jsonl = Path(jsonl_path) if jsonl_path is not None else (data_dir() / "research_run_ledger.jsonl")

    cache_hit = False
    run_output: dict[str, Any] | None = None
    result_sha256 = ""

    with connect() as db:
        prior_exec = None
        if can_execute and m1_sha and manifest_sha:
            prior_exec = db.execute(
                """
                SELECT run_id, result_sha256
                FROM research_run_ledger
                WHERE run_hash = ?
                  AND manifest_sha256 = ?
                  AND m1_manifest_sha256 = ?
                  AND m1_manifest_status = 'PASS'
                  AND execution_status = 'EXECUTED'
                ORDER BY seq_id DESC
                LIMIT 1
                """,
                (run_hash, manifest_sha, m1_sha),
            ).fetchone()

        if not can_execute:
            exec_status = "BLOCKED"
            promotion_allowed = False
            decision = "BLOQUEADO"
        elif prior_exec is not None and not force_rerun:
            exec_status = "CACHED_REUSE"
            cache_hit = True
            promotion_allowed = True
            decision = "AGUARDAR"
            result_sha256 = str(prior_exec["result_sha256"] or "")
        else:
            exec_status = "EXECUTED"
            promotion_allowed = True
            decision = "AGUARDAR"
            if callable(run_fn):
                run_output = run_fn({
                    "run_id": eff_run_id,
                    "run_hash": run_hash,
                    "symbol": sym,
                    "broker": brk,
                    "seed": PRUMO_SEED_REQUIRED,
                    "manifest_sha256": manifest_sha,
                    "m1_manifest_sha256": m1_sha,
                    "m1_series_sha256": m1_series_sha,
                    "dataset_sha256": dataset_sha,
                    "bars_count": m1_check["bars_count"],
                    "exclusions_summary": m1_check["exclusions_summary"],
                    "params": eff_params,
                })
                result_sha256 = _canonical_hash({
                    "run_hash": run_hash,
                    "m1_manifest_sha256": m1_sha,
                    "seed": PRUMO_SEED_REQUIRED,
                    "output": run_output if isinstance(run_output, dict) else {"value": run_output},
                })
            else:
                result_sha256 = _canonical_hash({
                    "run_hash": run_hash,
                    "manifest_sha256": manifest_sha,
                    "m1_manifest_sha256": m1_sha,
                    "m1_series_sha256": m1_series_sha,
                    "seed": PRUMO_SEED_REQUIRED,
                })

        last_r = db.execute(
            "SELECT chain_hash FROM research_run_ledger ORDER BY seq_id DESC LIMIT 1"
        ).fetchone()
        prev_r_chain = (last_r["chain_hash"] if (last_r and last_r["chain_hash"]) else CHAIN_GENESIS)
        r_chain = _run_chain_hash(
            prev_r_chain,
            eff_run_id,
            run_hash,
            manifest_sha,
            eff_tick_status,
            q_ratio,
            exec_status,
            decision,
            now,
        )
        try:
            db.execute(
                """
                INSERT INTO research_run_ledger(
                  run_id, run_hash, created_at, hypothesis_id, symbol, broker, seed,
                  costs_validated, dataset_sha256, manifest_sha256, tick_audit_status,
                  quarantine_ratio, execution_status, promotion_allowed, decision,
                  force_rerun, orders_enabled, fail_closed, params_json, result_sha256,
                  blockers_json, prev_chain_hash, chain_hash,
                  m1_manifest_sha256, m1_manifest_status, m1_series_sha256, m1_exclusions_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,1,?,?,?,?,?,?,?,?,?)
                """,
                (
                    eff_run_id,
                    run_hash,
                    now,
                    str(hypothesis_id or "").strip(),
                    sym,
                    brk,
                    PRUMO_SEED_REQUIRED,
                    1 if costs_validated else 0,
                    dataset_sha,
                    manifest_sha,
                    eff_tick_status,
                    round(float(q_ratio), 6) if q_ratio is not None else None,
                    exec_status,
                    1 if promotion_allowed else 0,
                    decision,
                    1 if force_rerun else 0,
                    json.dumps(eff_params, ensure_ascii=False, sort_keys=True),
                    result_sha256,
                    json.dumps(blockers, ensure_ascii=False),
                    prev_r_chain,
                    r_chain,
                    m1_sha,
                    str(m1_check["m1_status"]),
                    m1_series_sha,
                    json.dumps(m1_check["exclusions_summary"], ensure_ascii=False, sort_keys=True),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"run_id duplicado no ledger append-only: {eff_run_id}") from exc

    record: dict[str, Any] = {
        "schema": "prumo-win-m1-run-ledger-entry-v1",
        "run_id": eff_run_id,
        "run_hash": run_hash,
        "created_at": now,
        "hypothesis_id": str(hypothesis_id or "").strip(),
        "symbol": sym,
        "broker": brk,
        "seed": PRUMO_SEED_REQUIRED,
        "costs_validated": costs_validated,
        "ledger_chain_valid_before": chain_valid_before,
        "dataset_sha256": dataset_sha,
        "manifest_sha256": manifest_sha,
        "tick_audit_status": eff_tick_status,
        "quarantine_ratio": round(float(q_ratio), 6) if q_ratio is not None else None,
        "m1_manifest_sha256": m1_sha,
        "m1_manifest_status": str(m1_check["m1_status"]),
        "m1_series_sha256": m1_series_sha,
        "m1_bars_count": m1_check["bars_count"],
        "m1_exclusions": m1_check["exclusions_summary"],
        "manifest_intact": bool(m1_check["manifest_intact"]),
        "execution_status": exec_status,
        "cache_hit": cache_hit,
        "force_rerun": bool(force_rerun),
        "promotion_allowed": promotion_allowed,
        "decision": decision,
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
        "params": eff_params,
        "result_sha256": result_sha256,
        "blockers": blockers,
        "prev_chain_hash": prev_r_chain,
        "chain_hash": r_chain,
        "jsonl_path": str(eff_jsonl),
    }
    if run_output is not None:
        record["run_output"] = run_output

    _append_run_ledger_jsonl(eff_jsonl, {k: v for k, v in record.items() if k != "run_output"})
    return record


def register_hypothesis(payload: dict[str, Any]) -> dict[str, Any]:
    """Registra uma hipótese de pesquisa ANTES da execução de backtests/varreduras."""
    initialize_research_ledger_storage()
    if not isinstance(payload, dict):
        raise ValueError("Hipótese deve ser um objeto JSON")

    symbol = str(payload.get("symbol", "")).strip().upper()
    if symbol not in {"WIN", "WDO"}:
        raise ValueError("symbol deve ser WIN ou WDO")

    signal_family = str(payload.get("signal_family", "")).strip()
    if not signal_family:
        raise ValueError("signal_family obrigatório")

    timeframe = str(payload.get("timeframe", "")).strip()
    if not timeframe:
        raise ValueError("timeframe obrigatório")

    rationale = str(payload.get("economic_rationale", "")).strip()
    if len(rationale) < 20:
        raise ValueError("economic_rationale deve conter racional econômico explícito (>= 20 caracteres)")

    pre_cost_claim = str(payload.get("pre_cost_edge_claim", "")).strip()
    if len(pre_cost_claim) < 10:
        raise ValueError("pre_cost_edge_claim obrigatório (>= 10 caracteres)")

    horizon = payload.get("expected_horizon_bars")
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon <= 0:
        raise ValueError("expected_horizon_bars deve ser inteiro positivo")

    broker = str(payload.get("cost_profile_broker", "inter")).strip().lower()
    if not broker:
        raise ValueError("cost_profile_broker obrigatório")

    dataset_sha = str(payload.get("dataset_sha256", "")).strip().lower()
    if len(dataset_sha) < 16:
        raise ValueError("dataset_sha256 obrigatório (mínimo 16 caracteres hex)")

    seed = payload.get("seed", PRUMO_SEED_REQUIRED)
    if not isinstance(seed, int) or isinstance(seed, bool) or seed != PRUMO_SEED_REQUIRED:
        raise ValueError(f"seed obrigatória = {PRUMO_SEED_REQUIRED} (determinismo PRUMO)")

    bounds = payload.get("parameter_bounds")
    if not isinstance(bounds, dict) or not bounds:
        raise ValueError("parameter_bounds deve ser objeto não vazio definindo limites a priori")

    raw_hid = str(payload.get("hypothesis_id") or "").strip()
    if not raw_hid:
        raise ValueError("hypothesis_id obrigatório no padrão canônico v3.1 (HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>)")
    hid_info = validate_canonical_hypothesis_id(raw_hid)
    if hid_info["market"] != symbol:
        raise ValueError(
            f"Mercado do hypothesis_id ({hid_info['market']}) diverge do symbol informado ({symbol})"
        )
    hypothesis_id = hid_info["hypothesis_id"]
    canonical = {
        "hypothesis_id": hypothesis_id,
        "symbol": symbol,
        "signal_family": signal_family,
        "timeframe": timeframe,
        "economic_rationale": rationale,
        "expected_horizon_bars": horizon,
        "pre_cost_edge_claim": pre_cost_claim,
        "cost_profile_broker": broker,
        "dataset_sha256": dataset_sha,
        "seed": seed,
        "parameter_bounds": bounds,
    }
    h_hash = _canonical_hash(canonical)
    now = datetime.now(timezone.utc).isoformat()

    with connect() as db:
        last_h = db.execute(
            "SELECT chain_hash FROM research_hypotheses ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        prev_chain = (last_h["chain_hash"] if (last_h and last_h["chain_hash"]) else CHAIN_GENESIS)
        c_hash = _hypothesis_chain_hash(prev_chain, h_hash, now)
        try:
            db.execute(
                """
                INSERT INTO research_hypotheses(
                  hypothesis_id, hypothesis_hash, created_at, symbol, signal_family, timeframe,
                  economic_rationale, expected_horizon_bars, pre_cost_edge_claim,
                  cost_profile_broker, dataset_sha256, seed, parameter_bounds_json,
                  prev_chain_hash, chain_hash
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    hypothesis_id,
                    h_hash,
                    now,
                    symbol,
                    signal_family,
                    timeframe,
                    rationale,
                    horizon,
                    pre_cost_claim,
                    broker,
                    dataset_sha,
                    seed,
                    json.dumps(bounds, ensure_ascii=False, sort_keys=True),
                    prev_chain,
                    c_hash,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Hipótese já registrada ou hash duplicado: {hypothesis_id}") from exc

    return {
        **canonical,
        "hypothesis_hash": h_hash,
        "prev_chain_hash": prev_chain,
        "chain_hash": c_hash,
        "created_at": now,
        "orders_enabled": False,
    }


def get_hypothesis(hypothesis_id: str) -> dict[str, Any] | None:
    initialize_research_ledger_storage()
    with connect() as db:
        row = db.execute(
            "SELECT * FROM research_hypotheses WHERE hypothesis_id = ?",
            (hypothesis_id,),
        ).fetchone()
    if row is None:
        return None
    return _row_to_hypothesis(row)


def _row_to_hypothesis(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "hypothesis_id": row["hypothesis_id"],
        "hypothesis_hash": row["hypothesis_hash"],
        "created_at": row["created_at"],
        "symbol": row["symbol"],
        "signal_family": row["signal_family"],
        "timeframe": row["timeframe"],
        "economic_rationale": row["economic_rationale"],
        "expected_horizon_bars": row["expected_horizon_bars"],
        "pre_cost_edge_claim": row["pre_cost_edge_claim"],
        "cost_profile_broker": row["cost_profile_broker"],
        "dataset_sha256": row["dataset_sha256"],
        "seed": row["seed"],
        "parameter_bounds": json.loads(row["parameter_bounds_json"]),
        "prev_chain_hash": row["prev_chain_hash"],
        "chain_hash": row["chain_hash"],
        "orders_enabled": False,
    }


def list_hypotheses(symbol: str | None = None, limit: int = 100) -> dict[str, Any]:
    initialize_research_ledger_storage()
    clauses, args = [], []
    if symbol:
        clauses.append("symbol = ?")
        args.append(symbol.upper())
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as db:
        rows = db.execute(
            f"SELECT * FROM research_hypotheses {where} ORDER BY created_at DESC LIMIT ?",
            (*args, max(1, min(int(limit), 500))),
        ).fetchall()
    items = [_row_to_hypothesis(r) for r in rows]
    return {"items": items, "count": len(items), "orders_enabled": False}


def check_holdout_overlap(
    window_start: str | None,
    window_end: str | None,
    holdout_start: str | None,
    holdout_end: str | None,
) -> dict[str, Any]:
    """Verifica se a janela de descoberta/teste de um experimento sobrepõe o período de holdout selado."""
    if not (window_start and window_end and holdout_start and holdout_end):
        return {"checked": False, "overlaps": False, "orders_enabled": False}
    w0, w1 = str(window_start).strip(), str(window_end).strip()
    h0, h1 = str(holdout_start).strip(), str(holdout_end).strip()
    if w0 > w1:
        raise ValueError(f"Janela temporal inválida: window_start ({w0}) > window_end ({w1})")
    if h0 > h1:
        raise ValueError(f"Janela holdout inválida: holdout_start ({h0}) > holdout_end ({h1})")
    overlaps = (w0 <= h1) and (w1 >= h0)
    return {
        "checked": True,
        "overlaps": overlaps,
        "window": [w0, w1],
        "holdout": [h0, h1],
        "decision": "AGUARDAR",
        "orders_enabled": False,
    }


def trial_counts_summary(
    symbol: str | None = None,
    cost_model_version: str | None = None,
) -> dict[str, Any]:
    """Separa trials totais históricos (incluindo rejeitados) dos trials sob o modelo de custo vigente."""
    initialize_research_ledger_storage()
    eff_cost_ver = str(cost_model_version or COST_MODEL_VERSION).strip()
    clauses, args = [], []
    if symbol:
        clauses.append("symbol = ?")
        args.append(symbol.upper())
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as db:
        rows = db.execute(
            f"SELECT cumulative_n_trials, cost_model_version, verdict, sharpe, holdout_overlap_detected FROM research_trial_ledger {where}",
            args,
        ).fetchall()

    total_rows = len(rows)
    max_cum = max((int(r["cumulative_n_trials"]) for r in rows), default=0)
    total_trials_all = max(total_rows, max_cum)
    current_cost_rows = [r for r in rows if str(r["cost_model_version"] or "") == eff_cost_ver]
    rejected_count = sum(1 for r in rows if str(r["verdict"]) != "CANDIDATO_PAPER")
    holdout_violations = sum(1 for r in rows if int(r["holdout_overlap_detected"] or 0) == 1)
    sharpe_history = [
        float(r["sharpe"])
        for r in rows
        if r["sharpe"] is not None and math.isfinite(float(r["sharpe"]))
    ]
    return {
        "symbol": symbol.upper() if symbol else "ALL",
        "current_cost_model_version": eff_cost_ver,
        "total_trials_all_models": total_trials_all,
        "recorded_rows_all_models": total_rows,
        "trials_current_cost_model": len(current_cost_rows),
        "rejected_trials_count": rejected_count,
        "holdout_overlap_violations": holdout_violations,
        "sharpe_history_all_models": sharpe_history,
        "orders_enabled": False,
    }


def cumulative_trial_count(symbol: str | None = None, hypothesis_id: str | None = None) -> int:
    """Retorna o total cumulativo real de tentativas avaliadas (nunca subconta grades multi-variante)."""
    initialize_research_ledger_storage()
    clauses, args = [], []
    if symbol:
        clauses.append("symbol = ?")
        args.append(symbol.upper())
    if hypothesis_id:
        clauses.append("hypothesis_id = ?")
        args.append(hypothesis_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as db:
        row = db.execute(
            f"SELECT COUNT(*) AS cnt, COALESCE(MAX(cumulative_n_trials), 0) AS max_cum FROM research_trial_ledger {where}",
            args,
        ).fetchone()
        return max(int(row["cnt"]), int(row["max_cum"]))


def default_campaigns_root(repo_root: Path | None = None) -> Path:
    root = repo_root or Path(__file__).resolve().parents[2]
    return root / "data" / "research_campaigns"


def _normalize_family_key(signal_family: str | None, hypothesis_id: str | None = None) -> str:
    fam = str(signal_family or "").strip().lower()
    if fam:
        return fam
    hid = str(hypothesis_id or "").strip().upper()
    parts = hid.split("-")
    if len(parts) >= 3 and parts[0] == "HYP":
        return parts[2].lower()
    return hid.lower() or "unknown_family"


def discover_campaign_databases(
    *,
    campaigns_root: Path | None = None,
    include_active_db: bool = True,
    extra_db_paths: list[Path] | tuple[Path, ...] | None = None,
) -> list[Path]:
    """Descobre deterministicamente todos os bancos SQLite de campanha (somente leitura, sem apagar histórico)."""
    candidates: list[Path] = []
    if campaigns_root is not None:
        c_root = Path(campaigns_root)
        if c_root.is_dir():
            candidates.extend(sorted(c_root.glob("*/prumo.sqlite3")))
            direct = c_root / "prumo.sqlite3"
            if direct.is_file():
                candidates.append(direct)
    if include_active_db:
        active = data_dir() / "prumo.sqlite3"
        if active.is_file():
            candidates.append(active)
    if extra_db_paths:
        for p in extra_db_paths:
            pp = Path(p)
            if pp.is_file():
                candidates.append(pp)

    dedup: dict[str, Path] = {}
    for p in candidates:
        try:
            key = str(p.resolve()).lower()
        except OSError:
            key = str(p).lower()
        if key not in dedup:
            dedup[key] = p
    return sorted(dedup.values(), key=lambda x: x.as_posix().lower())


def _read_campaign_db_trials_readonly(db_path: Path, symbol: str | None = None) -> list[dict[str, Any]]:
    """Lê registros de `research_trial_ledger` em modo estritamente somente-leitura (`mode=ro`)."""
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "research_trial_ledger" not in tables:
            return []
        has_hyps = "research_hypotheses" in tables
        trl_cols = {r["name"] for r in con.execute("PRAGMA table_info(research_trial_ledger)").fetchall()}
        cost_col = "t.cost_model_version" if "cost_model_version" in trl_cols else "'legacy' AS cost_model_version"
        ho_col = "t.holdout_overlap_detected" if "holdout_overlap_detected" in trl_cols else "0 AS holdout_overlap_detected"
        seed_col = "t.seed" if "seed" in trl_cols else "42 AS seed"
        params_col = "t.params_json" if "params_json" in trl_cols else "'{}' AS params_json"
        ds_col = "t.dataset_sha256" if "dataset_sha256" in trl_cols else "'' AS dataset_sha256"
        ws_col = "t.window_start" if "window_start" in trl_cols else "'' AS window_start"
        we_col = "t.window_end" if "window_end" in trl_cols else "'' AS window_end"

        clauses: list[str] = []
        args: list[Any] = []
        if symbol:
            clauses.append("UPPER(t.symbol) = ?")
            args.append(symbol.upper())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        if has_hyps:
            sql = f"""
                SELECT
                  t.seq_id, t.trial_id, t.hypothesis_id, t.symbol, t.created_at,
                  t.cumulative_n_trials, t.sharpe, t.verdict,
                  {cost_col}, {ho_col}, {seed_col}, {params_col}, {ds_col}, {ws_col}, {we_col},
                  COALESCE(h.signal_family, '') AS signal_family
                FROM research_trial_ledger t
                LEFT JOIN research_hypotheses h ON h.hypothesis_id = t.hypothesis_id
                {where_sql}
                ORDER BY t.created_at ASC, t.seq_id ASC, t.trial_id ASC
            """
        else:
            sql = f"""
                SELECT
                  t.seq_id, t.trial_id, t.hypothesis_id, t.symbol, t.created_at,
                  t.cumulative_n_trials, t.sharpe, t.verdict,
                  {cost_col}, {ho_col}, {seed_col}, {params_col}, {ds_col}, {ws_col}, {we_col},
                  '' AS signal_family
                FROM research_trial_ledger t
                {where_sql}
                ORDER BY t.created_at ASC, t.seq_id ASC, t.trial_id ASC
            """
        rows = con.execute(sql, args).fetchall()
        campaign_name = db_path.parent.name
        out: list[dict[str, Any]] = []
        for r in rows:
            sr_raw = r["sharpe"]
            sr_val = float(sr_raw) if (sr_raw is not None and math.isfinite(float(sr_raw))) else None
            raw_params = str(r["params_json"] or "{}")
            try:
                parsed_params: Any = json.loads(raw_params)
            except (TypeError, ValueError):
                parsed_params = raw_params
            trial_fp = _canonical_hash({
                "hypothesis_id": str(r["hypothesis_id"]),
                "symbol": str(r["symbol"]).upper(),
                "seed": int(r["seed"]),
                "params": parsed_params,
                "dataset_sha256": str(r["dataset_sha256"] or ""),
                "window_start": str(r["window_start"] or ""),
                "window_end": str(r["window_end"] or ""),
            })
            out.append({
                "campaign_name": campaign_name,
                "db_path": db_path.as_posix(),
                "seq_id": int(r["seq_id"]),
                "trial_id": str(r["trial_id"]),
                "hypothesis_id": str(r["hypothesis_id"]),
                "signal_family": _normalize_family_key(r["signal_family"], r["hypothesis_id"]),
                "symbol": str(r["symbol"]).upper(),
                "created_at": str(r["created_at"]),
                "cumulative_n_trials": int(r["cumulative_n_trials"]),
                "sharpe": sr_val,
                "verdict": str(r["verdict"]),
                "cost_model_version": str(r["cost_model_version"] or "legacy"),
                "holdout_overlap_detected": bool(int(r["holdout_overlap_detected"] or 0)),
                "seed": int(r["seed"]),
                "dataset_sha256": str(r["dataset_sha256"] or ""),
                "window_start": str(r["window_start"] or ""),
                "window_end": str(r["window_end"] or ""),
                "trial_fingerprint_sha256": trial_fp,
            })
        return out
    finally:
        con.close()


def consolidate_global_trial_ledger(
    *,
    symbol: str | None = None,
    campaigns_root: Path | None = None,
    include_active_db: bool = True,
    extra_db_paths: list[Path] | tuple[Path, ...] | None = None,
    max_iterations_per_family: int = DEFAULT_MAX_ITERATIONS_PER_FAMILY,
    fail_on_duplicate_conflict: bool = True,
) -> dict[str, Any]:
    """Consolida deterministicamente N global acumulado e histórico de Sharpes entre bancos SQLite de campanha.

    Propriedades garantidas:
    - Somente leitura sobre bancos existentes (append-only, nunca altera nem apaga histórico).
    - Deduplicação global por `trial_id` (idempotente sem contagem dupla).
    - Monotonicidade estrita imune a reinícios locais (`global_n = max(global_n + cnt_d, max_cum_d)`).
    - Inclui todas as variantes testadas e descartadas (`verdict='AGUARDAR'`) no N e no histórico de Sharpes do DSR.
    - Contabiliza orçamento explícito por família de estratégia (`max_iterations_per_family`).
    """
    eff_cap = max(1, int(max_iterations_per_family))
    db_paths = discover_campaign_databases(
        campaigns_root=campaigns_root,
        include_active_db=include_active_db,
        extra_db_paths=extra_db_paths,
    )

    loaded_dbs: list[dict[str, Any]] = []
    for db_p in db_paths:
        rows = _read_campaign_db_trials_readonly(db_p, symbol=symbol)
        if not rows:
            continue
        earliest_ts = min(r["created_at"] for r in rows)
        loaded_dbs.append({
            "earliest_ts": earliest_ts,
            "db_path": db_p.as_posix(),
            "campaign_name": db_p.parent.name,
            "rows": rows,
        })

    loaded_dbs.sort(key=lambda item: (item["earliest_ts"], item["db_path"].lower()))

    seen_trial_fingerprints: dict[str, dict[str, Any]] = {}
    duplicate_idempotent_trials: list[dict[str, Any]] = []
    duplicate_conflict_trials: list[dict[str, Any]] = []
    unique_rows_all: list[dict[str, Any]] = []
    databases_summary: list[dict[str, Any]] = []
    local_reset_detected_dbs: list[str] = []
    global_n_trials = 0

    for entry in loaded_dbs:
        unique_d: list[dict[str, Any]] = []
        for r in entry["rows"]:
            tid = r["trial_id"]
            fp = r["trial_fingerprint_sha256"]
            if tid in seen_trial_fingerprints:
                prev = seen_trial_fingerprints[tid]
                if prev["fingerprint"] == fp:
                    duplicate_idempotent_trials.append({
                        "trial_id": tid,
                        "classification": "idempotent_duplicate",
                        "fingerprint_sha256": fp,
                        "first_campaign": prev["campaign_name"],
                        "duplicate_campaign": entry["campaign_name"],
                    })
                else:
                    duplicate_conflict_trials.append({
                        "trial_id": tid,
                        "classification": "conflicting_duplicate",
                        "first_fingerprint_sha256": prev["fingerprint"],
                        "conflicting_fingerprint_sha256": fp,
                        "first_campaign": prev["campaign_name"],
                        "conflicting_campaign": entry["campaign_name"],
                    })
                continue
            seen_trial_fingerprints[tid] = {
                "fingerprint": fp,
                "campaign_name": entry["campaign_name"],
                "db_path": entry["db_path"],
            }
            unique_d.append(r)
        if not unique_d:
            continue
        unique_rows_all.extend(unique_d)

        cnt_d = len(unique_d)
        min_cum_d = min(r["cumulative_n_trials"] for r in unique_d)
        max_cum_d = max(r["cumulative_n_trials"] for r in unique_d)
        local_reset = bool(global_n_trials > 0 and min_cum_d <= global_n_trials)
        if local_reset:
            local_reset_detected_dbs.append(entry["campaign_name"])

        prev_global_n = global_n_trials
        global_n_trials = max(global_n_trials + cnt_d, max_cum_d)
        databases_summary.append({
            "campaign_name": entry["campaign_name"],
            "db_path": entry["db_path"],
            "earliest_created_at": entry["earliest_ts"],
            "unique_rows": cnt_d,
            "local_min_cum": min_cum_d,
            "local_max_cum": max_cum_d,
            "local_reset_detected": local_reset,
            "global_n_before": prev_global_n,
            "global_n_after": global_n_trials,
            "sharpes_count": sum(1 for r in unique_d if r["sharpe"] is not None),
        })

    unique_rows_all.sort(
        key=lambda r: (r["created_at"], r["campaign_name"].lower(), r["seq_id"], r["trial_id"])
    )
    sharpe_history = [float(r["sharpe"]) for r in unique_rows_all if r["sharpe"] is not None]
    rejected_count = sum(1 for r in unique_rows_all if r["verdict"] != "CANDIDATO_PAPER")
    approved_paper_count = sum(1 for r in unique_rows_all if r["verdict"] == "CANDIDATO_PAPER")
    holdout_violations = sum(1 for r in unique_rows_all if r["holdout_overlap_detected"])

    family_buckets: dict[str, dict[str, int]] = {}
    for r in unique_rows_all:
        fam = r["signal_family"]
        b = family_buckets.setdefault(fam, {"trials": 0, "rejected": 0, "approved_paper": 0})
        b["trials"] += 1
        if r["verdict"] == "CANDIDATO_PAPER":
            b["approved_paper"] += 1
        else:
            b["rejected"] += 1

    family_budgets: dict[str, dict[str, Any]] = {}
    for fam in sorted(family_buckets.keys()):
        st = family_buckets[fam]
        used = st["trials"]
        cap_reached = used >= eff_cap
        abandon = bool(cap_reached and st["approved_paper"] == 0)
        family_budgets[fam] = {
            "signal_family": fam,
            "trials_count": used,
            "rejected_count": st["rejected"],
            "approved_paper_count": st["approved_paper"],
            "max_iterations": eff_cap,
            "remaining_iterations": max(0, eff_cap - used),
            "cap_reached": cap_reached,
            "abandon_in_aguardar": abandon,
            "decision": "AGUARDAR",
        }

    if duplicate_conflict_trials and fail_on_duplicate_conflict:
        conflict_ids = sorted({c["trial_id"] for c in duplicate_conflict_trials})
        raise ValueError(
            "Conflito fail-closed de trial_id duplicado com hash divergente de parâmetros/seed/janela: "
            + ", ".join(conflict_ids)
        )

    consolidation_sha256 = _canonical_hash({
        "symbol": symbol.upper() if symbol else "ALL",
        "global_n_trials": global_n_trials,
        "unique_trial_ids": [r["trial_id"] for r in unique_rows_all],
        "sharpe_history": [round(s, 6) for s in sharpe_history],
        "max_iterations_per_family": eff_cap,
    })

    return {
        "schema": "prumo-global-trial-ledger-consolidation-v1",
        "symbol": symbol.upper() if symbol else "ALL",
        "global_n_trials": int(global_n_trials),
        "unique_recorded_rows": len(unique_rows_all),
        "rejected_trials_count": int(rejected_count),
        "approved_paper_count": int(approved_paper_count),
        "holdout_overlap_violations": int(holdout_violations),
        "duplicate_idempotent_count": len(duplicate_idempotent_trials),
        "duplicate_conflict_count": len(duplicate_conflict_trials),
        "duplicate_conflict_detected": bool(duplicate_conflict_trials),
        "duplicate_trial_conflicts": duplicate_conflict_trials,
        "sharpe_history": sharpe_history,
        "sharpe_history_count": len(sharpe_history),
        "databases_count": len(databases_summary),
        "databases_scanned": databases_summary,
        "local_reset_detected_dbs": local_reset_detected_dbs,
        "max_iterations_per_family": eff_cap,
        "family_budgets": family_budgets,
        "consolidation_sha256": consolidation_sha256,
        "decision": "BLOQUEADO" if duplicate_conflict_trials else "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
    }


def evaluate_family_iteration_budget(
    signal_family: str,
    *,
    symbol: str = "WIN",
    max_iterations_per_family: int = DEFAULT_MAX_ITERATIONS_PER_FAMILY,
    planned_variants: int = 1,
    campaigns_root: Path | None = None,
    include_active_db: bool = True,
    extra_db_paths: list[Path] | tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Aplica teto explícito de iterações por família de estratégia e critério de desistência em AGUARDAR."""
    fam_key = _normalize_family_key(signal_family)
    cap = max(1, int(max_iterations_per_family))
    planned = max(0, int(planned_variants))

    consolidated = consolidate_global_trial_ledger(
        symbol=symbol,
        campaigns_root=campaigns_root,
        include_active_db=include_active_db,
        extra_db_paths=extra_db_paths,
        max_iterations_per_family=cap,
    )
    entry = consolidated["family_budgets"].get(
        fam_key,
        {
            "signal_family": fam_key,
            "trials_count": 0,
            "rejected_count": 0,
            "approved_paper_count": 0,
            "max_iterations": cap,
            "remaining_iterations": cap,
            "cap_reached": False,
            "abandon_in_aguardar": False,
        },
    )
    used = int(entry["trials_count"])
    approved_paper = int(entry["approved_paper_count"])
    would_exceed = (used >= cap) or ((used + planned) > cap)
    abandon = bool(would_exceed and approved_paper == 0)
    blocker = (
        f"Teto explícito de iterações atingido para família '{fam_key}' "
        f"(usadas={used}, planejadas={planned}, teto={cap}) sem superar limiares do Manifesto v3.1 — "
        f"desistência obrigatória em AGUARDAR."
        if abandon
        else None
    )
    return {
        "signal_family": fam_key,
        "symbol": symbol.upper(),
        "used_iterations": used,
        "planned_variants": planned,
        "max_iterations_per_family": cap,
        "remaining_iterations": max(0, cap - used),
        "approved_paper_count": approved_paper,
        "budget_exceeded": would_exceed,
        "abandon_strategy_family": abandon,
        "status": "ABANDONED_FAMILY_CAP_REACHED" if abandon else "WITHIN_FAMILY_BUDGET",
        "blocker": blocker,
        "global_n_trials": consolidated["global_n_trials"],
        "consolidation_sha256": consolidated["consolidation_sha256"],
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
    }


def evaluate_trial_verdict(
    *,
    symbol: str,
    costs_validated: bool,
    net_pnl_brl: float,
    stress_2x_net_pnl_brl: float | None,
    oos_sample_n: int,
    dsr: float | None,
    min_trl_sufficient: bool,
    cpcv_positive_rate: float | None,
    pbo: float | None,
    edge_decay_detected: bool,
    regime_breakdown: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Portão fail-closed de promoção científica para pesquisa/paper (NUNCA habilita ordens reais)."""
    blockers: list[str] = []
    if not costs_validated:
        blockers.append(f"Custos reais do contrato {symbol} não validados (fail-closed)")
    if not math.isfinite(net_pnl_brl) or net_pnl_brl <= 0.0:
        blockers.append(f"PnL líquido não positivo após custos e slippage (R$ {net_pnl_brl:.2f})")
    if stress_2x_net_pnl_brl is None or not math.isfinite(stress_2x_net_pnl_brl) or stress_2x_net_pnl_brl <= 0.0:
        blockers.append(
            "Não sobrevive ao estresse de slippage 2x "
            f"(stress_2x_net_pnl_brl={stress_2x_net_pnl_brl})"
        )
    if oos_sample_n < 30:
        blockers.append(f"Amostra OOS insuficiente ({oos_sample_n} < 30)")
    if dsr is None or not math.isfinite(dsr) or dsr < 0.95:
        blockers.append(f"DSR abaixo de 0.95 ({dsr})")
    if not min_trl_sufficient:
        blockers.append("MinTRL não atingido")
    if cpcv_positive_rate is None or not math.isfinite(cpcv_positive_rate) or cpcv_positive_rate < 0.60:
        blockers.append(f"CPCV positive_path_rate abaixo de 0.60 ({cpcv_positive_rate})")
    if pbo is None or not math.isfinite(pbo) or pbo > 0.10:
        blockers.append(f"PBO ausente ou acima do limite v3.1 > 0.10 ({pbo})")
    if edge_decay_detected:
        blockers.append("Detecção sequencial (Page-Hinkley/CUSUM) sinalizou edge decay")

    if isinstance(regime_breakdown, dict):
        vol_regimes = regime_breakdown.get("by_volatility") or {}
        active_regimes = [
            name for name, st in vol_regimes.items()
            if isinstance(st, dict) and int(st.get("trades", 0)) >= 5
        ]
        if len(active_regimes) < 2:
            blockers.append(f"Cobertura insuficiente de regimes de volatilidade ({len(active_regimes)} < 2 regimes com >= 5 trades)")
        if net_pnl_brl > 0 and vol_regimes:
            max_share = max(
                (float(st.get("net_pnl_brl", 0.0)) / net_pnl_brl)
                for st in vol_regimes.values()
                if isinstance(st, dict)
            )
            if max_share > 0.85 and len(active_regimes) >= 2:
                blockers.append(f"Concentração excessiva em 1 único regime de volatilidade ({max_share * 100:.1f}% > 85%)")

    verdict = "AGUARDAR" if blockers else "CANDIDATO_PAPER"
    return {
        "verdict": verdict,
        "approved_for_paper": verdict == "CANDIDATO_PAPER",
        "approved_for_live": False,
        "orders_enabled": False,
        "blockers": blockers,
    }


def record_trial(payload: dict[str, Any]) -> dict[str, Any]:
    """Registra um experimento no Trial Ledger imutável (exige hipótese pré-registrada)."""
    initialize_research_ledger_storage()
    if not isinstance(payload, dict):
        raise ValueError("Payload do trial deve ser um objeto JSON")

    hyp_id = str(payload.get("hypothesis_id", "")).strip()
    if not hyp_id:
        raise ValueError("hypothesis_id obrigatório (pré-registro exigido)")
    hyp = get_hypothesis(hyp_id)
    if hyp is None:
        raise KeyError(f"Hipótese não pré-registrada: {hyp_id}")

    symbol = str(payload.get("symbol") or hyp["symbol"]).strip().upper()
    if symbol != hyp["symbol"]:
        raise ValueError(f"symbol do trial ({symbol}) difere da hipótese pré-registrada ({hyp['symbol']})")

    seed = payload.get("seed", PRUMO_SEED_REQUIRED)
    if not isinstance(seed, int) or isinstance(seed, bool) or seed != PRUMO_SEED_REQUIRED:
        raise ValueError(f"seed obrigatória = {PRUMO_SEED_REQUIRED}")

    broker = str(payload.get("broker") or hyp["cost_profile_broker"]).strip().lower()
    dataset_sha = str(payload.get("dataset_sha256") or hyp["dataset_sha256"]).strip().lower()
    costs_validated = payload.get("costs_validated")
    if type(costs_validated) is not bool:
        raise ValueError("costs_validated deve ser booleano")

    def _req_float(k: str) -> float:
        v = payload.get(k)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(float(v)):
            raise ValueError(f"{k} deve ser número finito")
        return float(v)

    def _opt_float(k: str) -> float | None:
        v = payload.get(k)
        if v is None:
            return None
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(float(v)):
            raise ValueError(f"{k} inválido")
        return float(v)

    gross_pnl = _req_float("gross_pnl_brl")
    total_fees = _req_float("total_fees_brl")
    net_pnl = _req_float("net_pnl_brl")
    stress_2x = _opt_float("stress_2x_net_pnl_brl")

    trades_count = payload.get("trades_count", 0)
    oos_sample_n = payload.get("oos_sample_n", 0)
    if not isinstance(trades_count, int) or isinstance(trades_count, bool) or trades_count < 0:
        raise ValueError("trades_count deve ser inteiro >= 0")
    if not isinstance(oos_sample_n, int) or isinstance(oos_sample_n, bool) or oos_sample_n < 0:
        raise ValueError("oos_sample_n deve ser inteiro >= 0")

    sharpe = _opt_float("sharpe")
    psr = _opt_float("psr")
    dsr = _opt_float("dsr")
    min_trl = payload.get("min_trl")
    if min_trl is not None and (not isinstance(min_trl, int) or isinstance(min_trl, bool) or min_trl < 0):
        raise ValueError("min_trl inválido")
    min_trl_sufficient = bool(payload.get("min_trl_sufficient", False))
    cpcv_pos = _opt_float("cpcv_positive_rate")
    pbo = _opt_float("pbo")
    edge_decay = bool(payload.get("edge_decay_detected", False))
    regime_breakdown = payload.get("regime_breakdown") or {}
    params = payload.get("params") or {}
    cost_model_ver = str(payload.get("cost_model_version") or COST_MODEL_VERSION).strip()
    window_start = str(payload.get("window_start") or "").strip()
    window_end = str(payload.get("window_end") or "").strip()
    holdout_check = check_holdout_overlap(
        window_start or None,
        window_end or None,
        payload.get("holdout_start"),
        payload.get("holdout_end"),
    )
    holdout_overlap = bool(holdout_check["overlaps"])
    boundary_blockers: list[str] = []
    if window_start and window_end and not (payload.get("holdout_start") and payload.get("holdout_end")):
        boundary_profile = str(payload.get("boundary_profile") or "default").strip()
        try:
            holdout_guard.enforce_holdout_read_guard(
                window_start,
                window_end,
                context=f"research_ledger.record_trial:{hyp_id}",
                allow_sealed_holdout_once=bool(payload.get("allow_sealed_holdout_once", False)),
                holdout_audit_reason=payload.get("holdout_audit_reason"),
                boundary_profile=boundary_profile,
                enforce_embargo=True,
                policy_path=Path(payload["holdout_policy_path"]) if payload.get("holdout_policy_path") else None,
            )
        except holdout_guard.HoldoutAccessError as exc:
            holdout_overlap = True
            boundary_blockers.append(str(exc))

    gate = evaluate_trial_verdict(
        symbol=symbol,
        costs_validated=costs_validated,
        net_pnl_brl=net_pnl,
        stress_2x_net_pnl_brl=stress_2x,
        oos_sample_n=oos_sample_n,
        dsr=dsr,
        min_trl_sufficient=min_trl_sufficient,
        cpcv_positive_rate=cpcv_pos,
        pbo=pbo,
        edge_decay_detected=edge_decay,
        regime_breakdown=regime_breakdown,
    )
    if holdout_overlap:
        gate["verdict"] = "AGUARDAR"
        gate["approved_for_paper"] = False
        if boundary_blockers:
            gate["blockers"].extend(boundary_blockers)
        else:
            gate["blockers"].append(
                f"Sobreposição detectada com janela holdout selada ({window_start}..{window_end} vs {payload.get('holdout_start')}..{payload.get('holdout_end')})"
            )

    # Vínculo fail-closed opcional/obrigatório com manifesto de auditoria de ticks WIN
    tick_audit_manifest_sha = ""
    tick_audit_status = ""
    tick_audit_q_ratio: float | None = None
    has_tick_audit_req = bool(
        payload.get("require_win_tick_audit", False)
        or payload.get("tick_audit_report") is not None
        or payload.get("tick_audit_report_path") is not None
    )
    if has_tick_audit_req:
        tick_audit_res = validate_win_tick_audit_manifest(
            audit_report=payload.get("tick_audit_report"),
            audit_report_path=payload.get("tick_audit_report_path"),
            expected_manifest_sha256=payload.get("expected_manifest_sha256"),
            expected_dataset_sha256=payload.get("expected_dataset_sha256"),
        )
        tick_audit_manifest_sha = str(tick_audit_res["manifest_sha256"])
        tick_audit_status = str(tick_audit_res["tick_audit_status"])
        tick_audit_q_ratio = tick_audit_res["quarantine_ratio"]
        if not tick_audit_res["audit_passed"]:
            gate["verdict"] = "AGUARDAR"
            gate["approved_for_paper"] = False
            gate["blockers"].extend(tick_audit_res["blockers"])

    # Resolve raiz de campanhas para unificação global de N (evita reinícios locais em campanhas separadas)
    eff_campaigns_root: Path | None = None
    if payload.get("campaigns_root"):
        eff_campaigns_root = Path(str(payload["campaigns_root"]))
    elif os.getenv("PRUMO_CAMPAIGNS_ROOT"):
        eff_campaigns_root = Path(os.environ["PRUMO_CAMPAIGNS_ROOT"])
    elif data_dir().parent.name == "research_campaigns":
        eff_campaigns_root = data_dir().parent

    global_prior_n = 0
    if eff_campaigns_root is not None:
        global_prior_n = consolidate_global_trial_ledger(
            symbol=symbol,
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
        )["global_n_trials"]

    if payload.get("max_iterations_per_family") is not None or bool(payload.get("enforce_family_cap", False)):
        fam_cap = int(payload.get("max_iterations_per_family") or DEFAULT_MAX_ITERATIONS_PER_FAMILY)
        fam_budget = evaluate_family_iteration_budget(
            hyp["signal_family"],
            symbol=symbol,
            max_iterations_per_family=fam_cap,
            planned_variants=1,
            campaigns_root=eff_campaigns_root,
            include_active_db=True,
        )
        if fam_budget["abandon_strategy_family"] and fam_budget["blocker"]:
            gate["verdict"] = "AGUARDAR"
            gate["approved_for_paper"] = False
            gate["blockers"].append(str(fam_budget["blocker"]))

    trial_id = str(payload.get("trial_id") or f"trl-{uuid.uuid4().hex[:14]}").strip()
    now = datetime.now(timezone.utc).isoformat()

    with connect() as db:
        prev_row = db.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(MAX(cumulative_n_trials), 0) AS max_cum FROM research_trial_ledger WHERE symbol = ?",
            (symbol,),
        ).fetchone()
        prev_count = max(int(prev_row["cnt"]), int(prev_row["max_cum"]), int(global_prior_n))
        raw_override = payload.get("cumulative_n_trials")
        if raw_override is None:
            raw_override = payload.get("cumulative_n_trials_override")
        override_val = int(raw_override) if isinstance(raw_override, int) and not isinstance(raw_override, bool) else 0
        cum_n = max(prev_count + 1, override_val)
        last_t = db.execute(
            "SELECT chain_hash FROM research_trial_ledger ORDER BY seq_id DESC LIMIT 1"
        ).fetchone()
        prev_t_chain = (last_t["chain_hash"] if (last_t and last_t["chain_hash"]) else CHAIN_GENESIS)
        t_chain = _trial_chain_hash(
            prev_t_chain, trial_id, hyp["hypothesis_hash"], symbol, cum_n, round(net_pnl, 4), gate["verdict"], now
        )
        try:
            db.execute(
                """
                INSERT INTO research_trial_ledger(
                  trial_id, hypothesis_id, hypothesis_hash, created_at, symbol, broker,
                  dataset_sha256, seed, cumulative_n_trials, costs_validated,
                  gross_pnl_brl, total_fees_brl, net_pnl_brl, stress_2x_net_pnl_brl,
                  trades_count, oos_sample_n, sharpe, psr, dsr, min_trl, min_trl_sufficient,
                  cpcv_positive_rate, pbo, edge_decay_detected, verdict, orders_enabled,
                  params_json, regime_breakdown_json, blockers_json, prev_chain_hash, chain_hash,
                  cost_model_version, window_start, window_end, holdout_overlap_detected,
                  tick_audit_manifest_sha256, tick_audit_status, tick_audit_quarantine_ratio
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    trial_id,
                    hyp_id,
                    hyp["hypothesis_hash"],
                    now,
                    symbol,
                    broker,
                    dataset_sha,
                    seed,
                    cum_n,
                    1 if costs_validated else 0,
                    round(gross_pnl, 4),
                    round(total_fees, 4),
                    round(net_pnl, 4),
                    round(stress_2x, 4) if stress_2x is not None else None,
                    trades_count,
                    oos_sample_n,
                    round(sharpe, 6) if sharpe is not None else None,
                    round(psr, 6) if psr is not None else None,
                    round(dsr, 6) if dsr is not None else None,
                    min_trl,
                    1 if min_trl_sufficient else 0,
                    round(cpcv_pos, 4) if cpcv_pos is not None else None,
                    round(pbo, 4) if pbo is not None else None,
                    1 if edge_decay else 0,
                    gate["verdict"],
                    json.dumps(params, ensure_ascii=False, sort_keys=True),
                    json.dumps(regime_breakdown, ensure_ascii=False, sort_keys=True),
                    json.dumps(gate["blockers"], ensure_ascii=False),
                    prev_t_chain,
                    t_chain,
                    cost_model_ver,
                    window_start,
                    window_end,
                    1 if holdout_overlap else 0,
                    tick_audit_manifest_sha,
                    tick_audit_status,
                    round(float(tick_audit_q_ratio), 6) if tick_audit_q_ratio is not None else None,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"trial_id duplicado: {trial_id}") from exc

    return {
        "trial_id": trial_id,
        "hypothesis_id": hyp_id,
        "hypothesis_hash": hyp["hypothesis_hash"],
        "prev_chain_hash": prev_t_chain,
        "chain_hash": t_chain,
        "created_at": now,
        "symbol": symbol,
        "cost_model_version": cost_model_ver,
        "window_start": window_start,
        "window_end": window_end,
        "holdout_overlap_detected": holdout_overlap,
        "tick_audit_manifest_sha256": tick_audit_manifest_sha,
        "tick_audit_status": tick_audit_status,
        "tick_audit_quarantine_ratio": round(float(tick_audit_q_ratio), 6) if tick_audit_q_ratio is not None else None,
        "cumulative_n_trials": cum_n,
        "verdict": gate["verdict"],
        "approved_for_paper": gate["approved_for_paper"],
        "approved_for_live": False,
        "blockers": gate["blockers"],
        "orders_enabled": False,
    }


def list_trials(symbol: str | None = None, hypothesis_id: str | None = None, limit: int = 100) -> dict[str, Any]:
    initialize_research_ledger_storage()
    clauses, args = [], []
    if symbol:
        clauses.append("symbol = ?")
        args.append(symbol.upper())
    if hypothesis_id:
        clauses.append("hypothesis_id = ?")
        args.append(hypothesis_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as db:
        rows = db.execute(
            f"SELECT * FROM research_trial_ledger {where} ORDER BY seq_id DESC LIMIT ?",
            (*args, max(1, min(int(limit), 500))),
        ).fetchall()
        total = int(db.execute(f"SELECT COUNT(*) FROM research_trial_ledger {where}", args).fetchone()[0])

    items = [
        {
            "seq_id": r["seq_id"],
            "trial_id": r["trial_id"],
            "hypothesis_id": r["hypothesis_id"],
            "hypothesis_hash": r["hypothesis_hash"],
            "created_at": r["created_at"],
            "symbol": r["symbol"],
            "broker": r["broker"],
            "dataset_sha256": r["dataset_sha256"],
            "seed": r["seed"],
            "cumulative_n_trials": r["cumulative_n_trials"],
            "costs_validated": bool(r["costs_validated"]),
            "gross_pnl_brl": r["gross_pnl_brl"],
            "total_fees_brl": r["total_fees_brl"],
            "net_pnl_brl": r["net_pnl_brl"],
            "stress_2x_net_pnl_brl": r["stress_2x_net_pnl_brl"],
            "trades_count": r["trades_count"],
            "oos_sample_n": r["oos_sample_n"],
            "sharpe": r["sharpe"],
            "psr": r["psr"],
            "dsr": r["dsr"],
            "min_trl": r["min_trl"],
            "min_trl_sufficient": bool(r["min_trl_sufficient"]),
            "cpcv_positive_rate": r["cpcv_positive_rate"],
            "pbo": r["pbo"],
            "edge_decay_detected": bool(r["edge_decay_detected"]),
            "verdict": r["verdict"],
            "params": json.loads(r["params_json"]),
            "regime_breakdown": json.loads(r["regime_breakdown_json"]),
            "blockers": json.loads(r["blockers_json"]),
            "prev_chain_hash": r["prev_chain_hash"],
            "chain_hash": r["chain_hash"],
            "tick_audit_manifest_sha256": r["tick_audit_manifest_sha256"] if "tick_audit_manifest_sha256" in r.keys() else "",
            "tick_audit_status": r["tick_audit_status"] if "tick_audit_status" in r.keys() else "",
            "tick_audit_quarantine_ratio": r["tick_audit_quarantine_ratio"] if "tick_audit_quarantine_ratio" in r.keys() else None,
            "orders_enabled": False,
        }
        for r in rows
    ]
    return {
        "items": items,
        "count": len(items),
        "total_trials": total,
        "orders_enabled": False,
    }


def verify_ledger_chain() -> dict[str, Any]:
    """Audita integralmente o encadeamento criptográfico SHA-256 de hipóteses e trials (Seção 3 Manifesto)."""
    initialize_research_ledger_storage()
    errors: list[str] = []
    with connect() as db:
        hyp_rows = db.execute("SELECT rowid, * FROM research_hypotheses ORDER BY rowid ASC").fetchall()
        trl_rows = db.execute("SELECT * FROM research_trial_ledger ORDER BY seq_id ASC").fetchall()
        run_rows = db.execute("SELECT * FROM research_run_ledger ORDER BY seq_id ASC").fetchall()

    expected_prev = CHAIN_GENESIS
    for r in hyp_rows:
        if r["prev_chain_hash"] != expected_prev:
            errors.append(f"Quebra de cadeia em hipótese {r['hypothesis_id']}: prev_chain_hash divergente")
        recomputed = _hypothesis_chain_hash(r["prev_chain_hash"], r["hypothesis_hash"], r["created_at"])
        if r["chain_hash"] != recomputed:
            errors.append(f"Hash encadeado adulterado em hipótese {r['hypothesis_id']}")
        expected_prev = r["chain_hash"]

    expected_t_prev = CHAIN_GENESIS
    for r in trl_rows:
        if r["prev_chain_hash"] != expected_t_prev:
            errors.append(f"Quebra de cadeia em trial {r['trial_id']}: prev_chain_hash divergente")
        recomputed = _trial_chain_hash(
            r["prev_chain_hash"],
            r["trial_id"],
            r["hypothesis_hash"],
            r["symbol"],
            int(r["cumulative_n_trials"]),
            float(r["net_pnl_brl"]),
            r["verdict"],
            r["created_at"],
        )
        if r["chain_hash"] != recomputed:
            errors.append(f"Hash encadeado adulterado em trial {r['trial_id']}")
        expected_t_prev = r["chain_hash"]

    expected_r_prev = CHAIN_GENESIS
    for r in run_rows:
        if r["prev_chain_hash"] != expected_r_prev:
            errors.append(f"Quebra de cadeia em run {r['run_id']}: prev_chain_hash divergente")
        recomputed = _run_chain_hash(
            r["prev_chain_hash"],
            r["run_id"],
            r["run_hash"],
            r["manifest_sha256"],
            r["tick_audit_status"],
            r["quarantine_ratio"],
            r["execution_status"],
            r["decision"],
            r["created_at"],
        )
        if r["chain_hash"] != recomputed:
            errors.append(f"Hash encadeado adulterado em run {r['run_id']}")
        expected_r_prev = r["chain_hash"]

    return {
        "valid": not errors,
        "hypotheses_checked": len(hyp_rows),
        "trials_checked": len(trl_rows),
        "runs_checked": len(run_rows),
        "head_hypothesis_chain_hash": expected_prev,
        "head_trial_chain_hash": expected_t_prev,
        "head_run_chain_hash": expected_r_prev,
        "errors": errors,
        "orders_enabled": False,
        "fail_closed": True,
    }


_GIT_COMMIT_CACHE: dict[str, tuple[float, str]] = {}


def _resolve_git_commit_cached(root_dir: Path) -> str:
    """Resolve commit Git sem bloquear stdin nem gerar janelas no Windows (cache 60s)."""
    import time as _time

    key = str(root_dir)
    now = _time.monotonic()
    cached = _GIT_COMMIT_CACHE.get(key)
    if cached is not None and (now - cached[0]) < 60.0:
        return cached[1]
    if not (root_dir / ".git").exists():
        _GIT_COMMIT_CACHE[key] = (now, "unknown")
        return "unknown"
    try:
        kwargs: dict[str, Any] = {
            "cwd": key,
            "stdin": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "timeout": 2.0,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        commit = subprocess.check_output(
            ["git", "-c", f"safe.directory={root_dir.as_posix()}", "rev-parse", "--short", "HEAD"],
            **kwargs,
        ).strip() or "unknown"
    except Exception:
        commit = "unknown"
    _GIT_COMMIT_CACHE[key] = (now, commit)
    return commit


def build_reproducibility_manifest(root_dir: Path, config_dir: Path | None = None) -> dict[str, Any]:
    """Gera manifesto de reprodutibilidade integral (Seção 1 do Manifesto): seed, Git, versões e SHA-256."""
    cfg_dir = config_dir or (root_dir / "config")
    git_commit = _resolve_git_commit_cached(root_dir)

    try:
        from importlib import metadata as _imp_meta
        duckdb_ver: str | None = _imp_meta.version("duckdb")
    except Exception:
        duckdb_ver = None

    tracked_files = {
        "manifesto_md": root_dir / "MANIFESTO_PRUMO_QUANT.md",
        "validation_thresholds_yaml": root_dir / "governance" / "policies" / "validation_thresholds.yaml",
        "holdout_policy_yaml": root_dir / "governance" / "policies" / "holdout_policy.yaml",
        "params_yaml": cfg_dir / "params.yaml",
        "original_parameters_json": cfg_dir / "original-parameters.json",
        "contract_specs_json": cfg_dir / "contract-specs.json",
        "broker_cost_profiles_json": cfg_dir / "broker-cost-profiles.json",
    }
    hashes: dict[str, str | None] = {}
    for key, p in tracked_files.items():
        hashes[key] = sha256_file(p) if p.is_file() else None

    return {
        "seed": PRUMO_SEED_REQUIRED,
        "prumo_seed_env": os.getenv("PRUMO_SEED"),
        "pythonhashseed_env": os.getenv("PYTHONHASHSEED"),
        "git_commit": git_commit,
        "versions": {
            "prumo_engine": ENGINE_VERSION,
            "python": sys.version.split()[0],
            "duckdb": duckdb_ver,
        },
        "config_sha256": hashes,
        "orders_enabled": False,
        "fail_closed": True,
    }


# ---------------------------------------------------------------------------
# Classificação causal de regimes de mercado e decomposição por regime
# ---------------------------------------------------------------------------
def _session_bucket(ts: str) -> str:
    if len(ts) < 16:
        return "EXTENDED_OTHER"
    hhmm = ts[11:16]
    if "09:00" <= hhmm < "12:00":
        return "MORNING_0900_1200"
    if "12:00" <= hhmm <= "16:30":
        return "AFTERNOON_1200_1630"
    return "EXTENDED_OTHER"


def _win_expiry_day(year: int, month: int) -> datetime | None:
    """Quarta-feira mais próxima do dia 15 nos meses pares (regra oficial B3 para WIN)."""
    if month % 2 != 0:
        return None
    mid = datetime(year, month, 15, tzinfo=BRT)
    # weekday(): Seg=0, Ter=1, Qua=2, Qui=3, Sex=4, Sab=5, Dom=6
    best: datetime | None = None
    best_dist = 99
    for delta in range(-3, 4):
        cand = mid + timedelta(days=delta)
        if cand.weekday() == 2 and abs(delta) < best_dist:
            best = cand
            best_dist = abs(delta)
    return best


def _wdo_expiry_day(year: int, month: int) -> datetime:
    """Primeiro dia útil do mês (regra oficial B3 para WDO; aproximação dias úteis seg-sex)."""
    first = datetime(year, month, 1, tzinfo=BRT)
    while first.weekday() >= 5:
        first += timedelta(days=1)
    return first


def is_near_b3_expiry(ts: str, symbol: str = "WIN", window_days: int = 2) -> str:
    """Classifica se a data está na janela de vencimento/rolagem B3 (com calendário oficial de feriados)."""
    from .b3_calendar import is_near_expiry as _b3_near_expiry

    if len(ts) < 10:
        return "REGULAR_DAY"
    try:
        d = datetime.fromisoformat(ts[:10]).date()
    except ValueError:
        return "REGULAR_DAY"
    return "NEAR_EXPIRY" if _b3_near_expiry(d, symbol=symbol, window_days=window_days) else "REGULAR_DAY"


def classify_bar_regimes(
    bars: list[dict[str, Any]],
    atr_window: int = 14,
    vol_lookback: int = 120,
    er_window: int = 20,
    symbol: str = "WIN",
) -> list[dict[str, str]]:
    """Classifica cada barra de forma estritamente CAUSAL (sem look-ahead) em 4 dimensões de regime."""
    n = len(bars)
    if n == 0:
        return []
    closes = [float(b["close"]) for b in bars]
    trs: list[float] = [float(bars[0]["high"]) - float(bars[0]["low"])]
    for i in range(1, n):
        hi, lo, prev_c = float(bars[i]["high"]), float(bars[i]["low"]), closes[i - 1]
        trs.append(max(hi - lo, abs(hi - prev_c), abs(lo - prev_c)))

    atr_pcts: list[float] = []
    regimes: list[dict[str, str]] = []
    for i in range(n):
        start_atr = max(0, i - atr_window + 1)
        atr_val = sum(trs[start_atr : i + 1]) / (i - start_atr + 1)
        cur_atr_pct = (atr_val / max(1e-9, closes[i])) * 100.0
        atr_pcts.append(cur_atr_pct)

        # Quantis causais sobre histórico passado até a barra i
        hist_start = max(0, i - vol_lookback + 1)
        hist = sorted(atr_pcts[hist_start : i + 1])
        if len(hist) < 10:
            vol_regime = "NORMAL_VOL"
        else:
            q33 = hist[int(0.33 * (len(hist) - 1))]
            q66 = hist[int(0.66 * (len(hist) - 1))]
            if cur_atr_pct <= q33:
                vol_regime = "LOW_VOL"
            elif cur_atr_pct >= q66:
                vol_regime = "HIGH_VOL"
            else:
                vol_regime = "NORMAL_VOL"

        # Kaufman Efficiency Ratio causal (0 = lateralidade pura, 1 = tendência pura)
        if i < er_window:
            trend_regime = "RANGE"
        else:
            net_move = abs(closes[i] - closes[i - er_window])
            path_sum = sum(abs(closes[k] - closes[k - 1]) for k in range(i - er_window + 1, i + 1))
            er = (net_move / path_sum) if path_sum > 1e-12 else 0.0
            trend_regime = "TREND" if er >= 0.30 else "RANGE"

        ts = str(bars[i].get("timestamp", ""))
        regimes.append({
            "volatility": vol_regime,
            "structure": trend_regime,
            "session": _session_bucket(ts),
            "expiry": is_near_b3_expiry(ts, symbol=symbol),
        })
    return regimes


def decompose_trades_by_regime(
    bars: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    regimes: list[dict[str, str]] | None = None,
    symbol: str = "WIN",
) -> dict[str, Any]:
    """Decompõe performance líquida e bruta de trades por volatilidade, estrutura, janela e vencimento B3."""
    tags = regimes if regimes is not None else classify_bar_regimes(bars, symbol=symbol)
    dims = ("volatility", "structure", "session", "expiry")
    buckets: dict[str, dict[str, list[dict[str, Any]]]] = {d: {} for d in dims}

    for tr in trades:
        idx = int(tr.get("entry_index", 0))
        if 0 <= idx < len(tags):
            tag = tags[idx]
        else:
            tag = {"volatility": "UNKNOWN", "structure": "UNKNOWN", "session": "UNKNOWN", "expiry": "UNKNOWN"}
        for d in dims:
            buckets[d].setdefault(tag.get(d, "UNKNOWN"), []).append(tr)

    def _summarize(group: list[dict[str, Any]]) -> dict[str, Any]:
        cnt = len(group)
        if cnt == 0:
            return {"trades": 0, "win_rate": 0.0, "gross_pnl_brl": 0.0, "fees_brl": 0.0, "net_pnl_brl": 0.0, "profit_factor": 0.0}
        wins = sum(1 for t in group if float(t.get("net_pnl", 0.0)) > 0.0)
        gross_sum = sum(float(t.get("gross_pnl", 0.0)) for t in group)
        fees_sum = sum(float(t.get("fees", 0.0)) for t in group)
        net_sum = sum(float(t.get("net_pnl", 0.0)) for t in group)
        gp = sum(float(t.get("net_pnl", 0.0)) for t in group if float(t.get("net_pnl", 0.0)) > 0.0)
        gl = abs(sum(float(t.get("net_pnl", 0.0)) for t in group if float(t.get("net_pnl", 0.0)) < 0.0))
        pf = round(gp / gl, 4) if gl > 0 else (None if gp > 0 else 0.0)
        return {
            "trades": cnt,
            "win_rate": round(wins / cnt, 4),
            "gross_pnl_brl": round(gross_sum, 2),
            "fees_brl": round(fees_sum, 2),
            "net_pnl_brl": round(net_sum, 2),
            "profit_factor": pf,
        }

    return {
        "by_volatility": {k: _summarize(v) for k, v in sorted(buckets["volatility"].items())},
        "by_structure": {k: _summarize(v) for k, v in sorted(buckets["structure"].items())},
        "by_session": {k: _summarize(v) for k, v in sorted(buckets["session"].items())},
        "by_expiry": {k: _summarize(v) for k, v in sorted(buckets["expiry"].items())},
        "orders_enabled": False,
    }


# ---------------------------------------------------------------------------
# Estágio 1 do Manifesto: Filtro Rápido de Sinal Bruto por Horizonte & Reamostragem Causal por Pregão
# ---------------------------------------------------------------------------
def resample_ohlcv_by_session(
    bars_1m: list[dict[str, Any]],
    timeframe_minutes: int,
    symbol: str = "WIN",
) -> list[dict[str, Any]]:
    """Reamostra barras 1m em blocos temporais exatos de N minutos DENTRO de cada pregão B3 (zero vazamento entre dias)."""
    if timeframe_minutes < 1:
        raise ValueError("timeframe_minutes deve ser >= 1")
    sym = symbol.upper()
    close_limit_hhmm = "18:25" if sym == "WIN" else "18:30"

    buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
    order_keys: list[tuple[str, str]] = []
    for b in bars_1m:
        ts_raw = str(b.get("timestamp", "")).strip()
        if not ts_raw:
            continue
        try:
            dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            dt = dt.replace(tzinfo=BRT) if dt.tzinfo is None else dt.astimezone(BRT)
        except ValueError:
            continue
        hhmm = dt.strftime("%H:%M")
        if not ("09:00" <= hhmm <= close_limit_hhmm):
            continue
        floored_min = (dt.minute // timeframe_minutes) * timeframe_minutes
        bucket_dt = dt.replace(minute=floored_min, second=0, microsecond=0)
        key = (dt.date().isoformat(), bucket_dt.isoformat())
        if key not in buckets:
            buckets[key] = []
            order_keys.append(key)
        buckets[key].append(b)

    out: list[dict[str, Any]] = []
    for key in order_keys:
        chunk = buckets[key]
        o = float(chunk[0]["open"])
        c = float(chunk[-1]["close"])
        h = max(float(x["high"]) for x in chunk)
        lo = min(float(x["low"]) for x in chunk)
        vol = sum(float(x.get("volume", 0.0) or 0.0) for x in chunk)
        vol_pct = round(min(0.25, ((h - lo) / max(1e-9, c)) * 100.0), 6)
        out.append({
            "timestamp": key[1],
            "open": o,
            "high": h,
            "low": lo,
            "close": c,
            "volume": round(vol, 2),
            "volatility_pct": vol_pct,
        })
    return out


def evaluate_raw_signal_horizons(
    bars: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    *,
    bar_minutes: int = 5,
    horizons_minutes: tuple[int, ...] = (5, 15, 60),
    point_value_brl: float = 0.20,
) -> dict[str, Any]:
    """Estágio 1 (Manifesto): mede retorno bruto direcional por horizonte (pré-custo) no mesmo pregão."""
    n = len(bars)
    out: dict[str, Any] = {}
    for h_min in horizons_minutes:
        step = max(1, int(round(h_min / max(1, bar_minutes))))
        pts_list: list[float] = []
        for s in signals:
            idx = s.get("bar_index")
            side = s.get("side")
            if not isinstance(idx, int) or side not in {"compra", "venda"}:
                continue
            entry_idx = idx + 1
            exit_idx = entry_idx + step - 1
            if entry_idx >= n or exit_idx >= n:
                continue
            # Mantém avaliação dentro do mesmo pregão (evita distorção de gap overnight)
            if str(bars[entry_idx].get("timestamp", ""))[:10] != str(bars[exit_idx].get("timestamp", ""))[:10]:
                continue
            entry_px = float(bars[entry_idx]["open"])
            exit_px = float(bars[exit_idx]["close"])
            direction = 1.0 if side == "compra" else -1.0
            pts_list.append((exit_px - entry_px) * direction)

        cnt = len(pts_list)
        if cnt == 0:
            out[f"{h_min}m"] = {"sample": 0, "mean_pts": 0.0, "mean_brl": 0.0, "hit_rate": 0.0, "t_stat": 0.0}
            continue
        mean_pts = statistics.fmean(pts_list)
        std_pts = statistics.stdev(pts_list) if cnt >= 2 else 0.0
        t_stat = (mean_pts / (std_pts / math.sqrt(cnt))) if std_pts > 1e-12 else 0.0
        hits = sum(1 for p in pts_list if p > 0.0)
        out[f"{h_min}m"] = {
            "sample": cnt,
            "mean_pts": round(mean_pts, 4),
            "mean_brl": round(mean_pts * point_value_brl, 4),
            "hit_rate": round(hits / cnt, 4),
            "t_stat": round(t_stat, 4),
        }
    return {"bar_minutes": bar_minutes, "horizons": out, "orders_enabled": False}


# ---------------------------------------------------------------------------
# Auditoria de higiene de dados OHLCV (WIN / WDO)
# ---------------------------------------------------------------------------
def audit_csv_hygiene(
    csv_path: Path,
    symbol: str,
    intraday_jump_warn_pts: float | None = None,
    session_gap_warn_pts: float | None = None,
) -> dict[str, Any]:
    """Audita integridade temporal, duplicatas, OHLC e gaps de um CSV histórico (somente leitura)."""
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError("symbol deve ser WIN ou WDO")
    jump_thr = intraday_jump_warn_pts if intraday_jump_warn_pts is not None else (1500.0 if sym == "WIN" else 80.0)
    gap_thr = session_gap_warn_pts if session_gap_warn_pts is not None else (2500.0 if sym == "WIN" else 150.0)

    digest = sha256_file(csv_path)
    raw_rows = 0
    invalid_rows = 0
    ohlc_violations = 0
    duplicate_ts = 0
    out_of_order_ts = 0
    by_ts: dict[datetime, dict[str, float]] = {}
    prev_raw_dt: datetime | None = None

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        sample = fh.read(2048)
        fh.seek(0)
        delim = ";" if sample.count(";") > sample.count(",") else ","
        reader = csv.DictReader(fh, delimiter=delim)
        for row in reader:
            raw_rows += 1
            lowered = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            ts_raw = lowered.get("timestamp") or lowered.get("datetime") or lowered.get("time") or lowered.get("date") or ""
            if not ts_raw:
                invalid_rows += 1
                continue
            try:
                dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                dt = dt.replace(tzinfo=BRT) if dt.tzinfo is None else dt.astimezone(BRT)
                c = float((lowered.get("close") or lowered.get("fechamento") or "").replace(",", "."))
                o = float((lowered.get("open") or lowered.get("abertura") or str(c)).replace(",", "."))
                h = float((lowered.get("high") or lowered.get("maxima") or str(max(o, c))).replace(",", "."))
                lo = float((lowered.get("low") or lowered.get("minima") or str(min(o, c))).replace(",", "."))
                vol = float((lowered.get("volume") or "0").replace(",", "."))
            except (ValueError, TypeError):
                invalid_rows += 1
                continue
            if not all(math.isfinite(x) for x in (o, h, lo, c, vol)) or min(o, h, lo, c) <= 0:
                invalid_rows += 1
                continue
            if h < max(o, c, lo) or lo > min(o, c, h):
                ohlc_violations += 1
            if prev_raw_dt is not None and dt < prev_raw_dt:
                out_of_order_ts += 1
            prev_raw_dt = dt
            if dt in by_ts:
                duplicate_ts += 1
            by_ts[dt] = {"open": o, "high": h, "low": lo, "close": c, "volume": vol}

    ordered = sorted(by_ts.keys())
    sessions = sorted({d.date().isoformat() for d in ordered})
    intraday_jumps: list[dict[str, Any]] = []
    session_gaps: list[dict[str, Any]] = []
    for i in range(1, len(ordered)):
        d0, d1 = ordered[i - 1], ordered[i]
        diff = abs(by_ts[d1]["close"] - by_ts[d0]["close"])
        if d1.date() == d0.date():
            if diff >= jump_thr:
                intraday_jumps.append({
                    "ts_prev": d0.isoformat(),
                    "ts_curr": d1.isoformat(),
                    "abs_pts": round(diff, 2),
                })
        elif diff >= gap_thr:
            session_gaps.append({
                "date_prev": d0.date().isoformat(),
                "date_curr": d1.date().isoformat(),
                "abs_pts": round(diff, 2),
            })

    median_step_min: float | None = None
    intraday_deltas = [
        (ordered[i] - ordered[i - 1]).total_seconds() / 60.0
        for i in range(1, len(ordered))
        if ordered[i].date() == ordered[i - 1].date()
    ]
    if intraday_deltas:
        median_step_min = round(statistics.median(intraday_deltas), 2)

    return {
        "symbol": sym,
        "csv_path": str(csv_path),
        "dataset_sha256": digest,
        "raw_rows": raw_rows,
        "valid_unique_bars": len(ordered),
        "invalid_rows": invalid_rows,
        "duplicate_timestamps": duplicate_ts,
        "out_of_order_timestamps": out_of_order_ts,
        "ohlc_violations": ohlc_violations,
        "total_sessions": len(sessions),
        "first_session": sessions[0] if sessions else None,
        "last_session": sessions[-1] if sessions else None,
        "median_intraday_step_minutes": median_step_min,
        "intraday_jump_threshold_pts": jump_thr,
        "intraday_jumps_count": len(intraday_jumps),
        "intraday_jumps_sample": intraday_jumps[:10],
        "session_gap_threshold_pts": gap_thr,
        "session_gaps_count": len(session_gaps),
        "session_gaps_sample": session_gaps[:10],
        "hygiene_ok": invalid_rows == 0 and ohlc_violations == 0 and len(ordered) >= 30,
        "orders_enabled": False,
    }
