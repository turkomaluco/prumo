"""Testes unitários do vínculo fail-closed entre auditoria de ticks WIN e ledger append-only de runs.

Cobre:
(a) Run vinculada com PASS (SQLite + JSONL append-only, cadeia SHA-256, triggers imutáveis,
    inclusão de manifest_sha256 em run_hash sem cache por nome de arquivo isolado).
(b) Bloqueio fail-closed com relatório ausente, inválido, hash divergente (adulteração ou mismatch),
    status FAIL (quarentena) e bloqueio de WDO / corretora sem validação SINACOR — inclusive com
    force_rerun=True, sempre registrando motivo no ledger.
(c) Re-run determinístico com seed=42: reutilização via run_hash (CACHED_REUSE), --force-rerun
    respeitado apenas com manifesto íntegro e PASS, produzindo run_hash e result_sha256 idênticos,
    mais integração com record_trial e CLI --record-run-ledger.
"""
from __future__ import annotations

import copy
import json
import os
import random
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPO_ROOT / "tools"
ENGINE_DIR = REPO_ROOT / "engine"
for _p in (TOOLS_DIR, ENGINE_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import audit_win_ticks_stream as audit_mod  # noqa: E402
from prumo_engine import research_ledger, storage  # noqa: E402


def _write_win_csv(path: Path, rows: list[str]) -> Path:
    header = "<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>"
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


def _make_pass_audit(tmp_path: Path, name: str = "win_ticks_ok.csv", extra_row: str | None = None) -> tuple[Path, dict[str, Any]]:
    rows = [
        "2026.12.21\t10:00:00.100\t168000\t168005\t\t\t6",
        "2026.12.21\t10:00:00.200\t\t\t168005\t5.0\t56",
        "2026.12.21\t10:00:00.300\t\t\t168000\t3.0\t88",
    ]
    if extra_row is not None:
        rows.append(extra_row)
    csv_path = _write_win_csv(tmp_path / name, rows)
    report_path = tmp_path / f"{csv_path.stem}_audit.json"
    report = audit_mod.audit_win_ticks_stream(csv_path, report_path=report_path)
    assert report["status"] == "PASS"
    assert len(report["manifest_sha256"]) == 64
    assert report["quarantine_ratio"] == 0.0
    return report_path, report


def _make_fail_quarantine_audit(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    csv_path = _write_win_csv(
        tmp_path / "win_ticks_fail_q.csv",
        [
            "2026.12.21\t10:00:00.100\t\t\t168005\t5.0\t56",
            "2026.12.21\t10:00:00.200\t\t\t168005\t2.0\t120",  # ambígua: BOTH_BUY_AND_SELL
        ],
    )
    report_path = tmp_path / "win_ticks_fail_q_audit.json"
    report = audit_mod.audit_win_ticks_stream(csv_path, report_path=report_path)
    assert report["status"] == "FAIL"
    assert report["quarantine_ratio"] == 0.5
    return report_path, report


def _assert_constitutional_locks(entry: dict[str, Any]) -> None:
    assert entry["seed"] == 42
    assert entry["orders_enabled"] is False
    assert entry["entry_permitted"] is False
    assert entry["fail_closed"] is True
    assert entry["decision"] in {"AGUARDAR", "BLOQUEADO"}


# ---------------------------------------------------------------------------
# (a) RUN VINCULADA COM PASS + APPEND-ONLY (SQLITE + JSONL) + SEM CACHE POR NOME
# ---------------------------------------------------------------------------

def test_a_pass_run_linked_to_append_only_sqlite_and_jsonl_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "prumo_data"))
    report_path, report = _make_pass_audit(tmp_path, name="same_name.csv")
    jsonl_path = tmp_path / "prumo_data" / "research_run_ledger.jsonl"

    executed_contexts: list[dict[str, Any]] = []

    def _run_fn(ctx: dict[str, Any]) -> dict[str, Any]:
        executed_contexts.append(ctx)
        rng = random.Random(ctx["seed"])
        return {"score": round(rng.random(), 8), "manifest_sha256": ctx["manifest_sha256"]}

    entry = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        hypothesis_id="HYP-WIN-TICKS-001-v1",
        params={"window_ms": 500},
        audit_report_path=report_path,
        run_fn=_run_fn,
        jsonl_path=jsonl_path,
    )

    _assert_constitutional_locks(entry)
    assert entry["decision"] == "AGUARDAR"
    assert entry["execution_status"] == "EXECUTED"
    assert entry["promotion_allowed"] is True
    assert entry["costs_validated"] is True
    assert entry["manifest_intact"] is True
    assert entry["tick_audit_status"] == "PASS"
    assert entry["quarantine_ratio"] == 0.0
    assert entry["manifest_sha256"] == report["manifest_sha256"]
    assert entry["dataset_sha256"] == report["file"]["sha256"]
    assert entry["blockers"] == []
    assert len(executed_contexts) == 1

    # Persistencia em JSONL append-only
    assert jsonl_path.is_file()
    jsonl_lines = [json.loads(ln) for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(jsonl_lines) == 1
    assert jsonl_lines[0]["manifest_sha256"] == report["manifest_sha256"]
    assert jsonl_lines[0]["tick_audit_status"] == "PASS"
    assert jsonl_lines[0]["quarantine_ratio"] == 0.0
    assert jsonl_lines[0]["run_hash"] == entry["run_hash"]

    # Cadeia criptográfica e triggers SQLite imutáveis (append-only)
    chain = research_ledger.verify_ledger_chain()
    assert chain["valid"] is True
    assert chain["runs_checked"] == 1
    with storage.connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="imutável"):
            db.execute("UPDATE research_run_ledger SET tick_audit_status='FAIL' WHERE run_id=?", (entry["run_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM research_run_ledger WHERE run_id=?", (entry["run_id"],))

    # Sem cache por nome de arquivo isolado: MESMO nome de arquivo com conteúdo diferente gera outro manifest_sha256 e run_hash
    dir_b = tmp_path / "other_dir"
    dir_b.mkdir()
    report_b_path, report_b = _make_pass_audit(
        dir_b,
        name="same_name.csv",
        extra_row="2026.12.21\t10:00:00.400\t\t\t168010\t7.0\t56",
    )
    assert report_b["manifest_sha256"] != report["manifest_sha256"]

    entry_b = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        hypothesis_id="HYP-WIN-TICKS-001-v1",
        params={"window_ms": 500},
        audit_report_path=report_b_path,
        run_fn=_run_fn,
        jsonl_path=jsonl_path,
    )
    assert entry_b["execution_status"] == "EXECUTED"
    assert entry_b["cache_hit"] is False
    assert entry_b["run_hash"] != entry["run_hash"]
    assert len(executed_contexts) == 2


# ---------------------------------------------------------------------------
# (b) BLOQUEIO FAIL-CLOSED: AUSENTE, INVÁLIDO, HASH DIVERGENTE, FAIL, WDO/SINACOR
# ---------------------------------------------------------------------------

def test_b_fail_closed_blocks_missing_invalid_mismatched_hash_fail_and_wdo_sinacor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "prumo_data"))
    jsonl_path = tmp_path / "prumo_data" / "research_run_ledger.jsonl"

    called = {"n": 0}

    def _never_run(_ctx: dict[str, Any]) -> dict[str, Any]:
        called["n"] += 1
        return {"should": "never_execute"}

    # 1. Relatório ausente (mesmo com force_rerun=True)
    r_missing = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        audit_report_path=tmp_path / "nao_existe.json",
        force_rerun=True,
        run_fn=_never_run,
        jsonl_path=jsonl_path,
    )
    _assert_constitutional_locks(r_missing)
    assert r_missing["execution_status"] == "BLOCKED"
    assert r_missing["promotion_allowed"] is False
    assert r_missing["decision"] == "BLOQUEADO"
    assert r_missing["tick_audit_status"] == "MISSING"
    assert any("ausente" in b.lower() for b in r_missing["blockers"])
    assert any("--force-rerun recusado" in b for b in r_missing["blockers"])

    # 2. Relatório JSON inválido/corrompido
    bad_json = tmp_path / "corrupt_audit.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    r_invalid = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        audit_report_path=bad_json,
        run_fn=_never_run,
        jsonl_path=jsonl_path,
    )
    assert r_invalid["execution_status"] == "BLOCKED"
    assert r_invalid["tick_audit_status"] == "INVALID"
    assert r_invalid["promotion_allowed"] is False

    # 3. Relatório adulterado (FAIL -> PASS falsificado gera HASH_MISMATCH; bloqueado mesmo com force_rerun=True)
    _, fail_rep = _make_fail_quarantine_audit(tmp_path)
    tampered = copy.deepcopy(fail_rep)
    tampered["status"] = "PASS"
    tampered["passed"] = True
    r_tampered = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        audit_report=tampered,
        force_rerun=True,
        run_fn=_never_run,
        jsonl_path=jsonl_path,
    )
    assert r_tampered["execution_status"] == "BLOCKED"
    assert r_tampered["tick_audit_status"] == "HASH_MISMATCH"
    assert r_tampered["manifest_intact"] is False
    assert r_tampered["promotion_allowed"] is False
    assert any("manifest_sha256 divergente" in b for b in r_tampered["blockers"])

    # 4. Relatório íntegro mas com status=FAIL (quarentena 0.5)
    r_fail = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        audit_report=fail_rep,
        force_rerun=True,
        run_fn=_never_run,
        jsonl_path=jsonl_path,
    )
    assert r_fail["execution_status"] == "BLOCKED"
    assert r_fail["tick_audit_status"] == "FAIL"
    assert r_fail["quarantine_ratio"] == 0.5
    assert r_fail["manifest_sha256"] == fail_rep["manifest_sha256"]
    assert r_fail["promotion_allowed"] is False
    assert any("reprovada" in b.lower() for b in r_fail["blockers"])

    # 5. Bloqueio de WDO e WIN+rico (sem validação SINACOR) mesmo com relatório PASS
    _, pass_rep = _make_pass_audit(tmp_path, name="win_pass_for_cost_test.csv")
    r_wdo = research_ledger.record_win_tick_run(
        symbol="WDO",
        broker="inter",
        audit_report=pass_rep,
        run_fn=_never_run,
        jsonl_path=jsonl_path,
    )
    assert r_wdo["execution_status"] == "BLOCKED"
    assert r_wdo["costs_validated"] is False
    assert r_wdo["promotion_allowed"] is False
    assert any("WDO" in b or "SINACOR" in b for b in r_wdo["blockers"])

    r_rico = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="rico",
        audit_report=pass_rep,
        run_fn=_never_run,
        jsonl_path=jsonl_path,
    )
    assert r_rico["execution_status"] == "BLOCKED"
    assert r_rico["costs_validated"] is False
    assert r_rico["promotion_allowed"] is False
    assert any("SINACOR" in b for b in r_rico["blockers"])

    # Nenhuma run bloqueada executou o callback e todas as 6 foram registradas no ledger append-only
    assert called["n"] == 0
    listed = research_ledger.list_runs(limit=20)
    assert listed["total_runs"] == 6
    assert all(item["execution_status"] == "BLOCKED" for item in listed["items"])
    assert len([ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]) == 6
    assert research_ledger.verify_ledger_chain()["valid"] is True


def test_b2_record_trial_blocks_promotion_when_win_tick_audit_fails_or_mismatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "prumo_data"))
    hyp = research_ledger.register_hypothesis({
        "hypothesis_id": "HYP-WIN-TICKAUDIT-001-v1",
        "symbol": "WIN",
        "signal_family": "tick_microstructure",
        "timeframe": "tick",
        "economic_rationale": "Auditoria de microestrutura WIN com manifesto SHA-256 vinculado ao trial ledger.",
        "expected_horizon_bars": 10,
        "pre_cost_edge_claim": "Assimetria positiva de microestrutura somente sobre ticks auditados PASS.",
        "cost_profile_broker": "inter",
        "dataset_sha256": "b" * 64,
        "seed": 42,
        "parameter_bounds": {"window_ms": [250, 1000]},
    })
    _, fail_rep = _make_fail_quarantine_audit(tmp_path)
    good_regimes = {
        "by_volatility": {
            "LOW_VOL": {"trades": 12, "win_rate": 0.55, "gross_pnl_brl": 400.0, "fees_brl": 7.2, "net_pnl_brl": 392.8},
            "HIGH_VOL": {"trades": 12, "win_rate": 0.55, "gross_pnl_brl": 400.0, "fees_brl": 7.2, "net_pnl_brl": 392.8},
        }
    }

    # Mesmo com todas as métricas estatísticas aprovadas, auditoria de ticks FAIL bloqueia promoção para CANDIDATO_PAPER
    trl = research_ledger.record_trial({
        "hypothesis_id": hyp["hypothesis_id"],
        "costs_validated": True,
        "gross_pnl_brl": 800.0,
        "total_fees_brl": 14.4,
        "net_pnl_brl": 785.6,
        "stress_2x_net_pnl_brl": 300.0,
        "trades_count": 40,
        "oos_sample_n": 40,
        "sharpe": 1.4,
        "psr": 0.99,
        "dsr": 0.97,
        "min_trl": 20,
        "min_trl_sufficient": True,
        "cpcv_positive_rate": 0.75,
        "pbo": 0.05,
        "edge_decay_detected": False,
        "regime_breakdown": good_regimes,
        "require_win_tick_audit": True,
        "tick_audit_report": fail_rep,
    })
    assert trl["verdict"] == "AGUARDAR"
    assert trl["approved_for_paper"] is False
    assert trl["tick_audit_manifest_sha256"] == fail_rep["manifest_sha256"]
    assert trl["tick_audit_status"] == "FAIL"
    assert trl["tick_audit_quarantine_ratio"] == 0.5
    assert any("reprovada" in b.lower() for b in trl["blockers"])


# ---------------------------------------------------------------------------
# (c) RE-RUN DETERMINÍSTICO COM SEED=42 (CACHE POR run_hash + --force-rerun)
# ---------------------------------------------------------------------------

def test_c_deterministic_rerun_with_seed42_cache_and_force_rerun_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "prumo_data"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(data_dir))
    report_path, report = _make_pass_audit(tmp_path, name="win_det.csv")
    jsonl_path = data_dir / "research_run_ledger.jsonl"

    calls = {"count": 0}

    def _deterministic_eval(ctx: dict[str, Any]) -> dict[str, Any]:
        calls["count"] += 1
        rng = random.Random(ctx["seed"])
        draws = [round(rng.random(), 10) for _ in range(5)]
        return {"draws": draws, "manifest_sha256": ctx["manifest_sha256"]}

    r1 = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        params={"alpha_horizon_ms": 1000},
        audit_report_path=report_path,
        force_rerun=False,
        run_fn=_deterministic_eval,
        jsonl_path=jsonl_path,
    )
    assert r1["execution_status"] == "EXECUTED"
    assert r1["cache_hit"] is False
    assert calls["count"] == 1

    # Segunda execução sem force_rerun -> reutiliza pelo run_hash (que inclui manifest_sha256)
    r2 = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        params={"alpha_horizon_ms": 1000},
        audit_report_path=report_path,
        force_rerun=False,
        run_fn=_deterministic_eval,
        jsonl_path=jsonl_path,
    )
    assert r2["execution_status"] == "CACHED_REUSE"
    assert r2["cache_hit"] is True
    assert r2["run_hash"] == r1["run_hash"]
    assert r2["result_sha256"] == r1["result_sha256"]
    assert calls["count"] == 1

    # Terceira execução com force_rerun=True e manifesto íntegro PASS -> re-executa deterministicamente com seed=42
    r3 = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        params={"alpha_horizon_ms": 1000},
        audit_report_path=report_path,
        force_rerun=True,
        run_fn=_deterministic_eval,
        jsonl_path=jsonl_path,
    )
    assert r3["execution_status"] == "EXECUTED"
    assert r3["cache_hit"] is False
    assert r3["force_rerun"] is True
    assert calls["count"] == 2
    assert r3["manifest_sha256"] == r1["manifest_sha256"] == report["manifest_sha256"]
    assert r3["run_hash"] == r1["run_hash"]
    assert r3["result_sha256"] == r1["result_sha256"]
    assert r3["run_output"] == r1["run_output"]

    # CLI --record-run-ledger + --force-rerun (PASS -> exit 0; FAIL -> exit 1)
    env = dict(os.environ)
    env.update({
        "PRUMO_DATA_DIR": str(data_dir),
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    csv_pass = tmp_path / "win_det.csv"
    proc_pass = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "audit_win_ticks_stream.py"),
            str(csv_pass),
            "--record-run-ledger",
            "--force-rerun",
            "--run-ledger-jsonl",
            str(jsonl_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_pass.returncode == 0, proc_pass.stderr
    cli_pass = json.loads(proc_pass.stdout)
    assert cli_pass["run_ledger_entry"]["execution_status"] == "EXECUTED"
    assert cli_pass["run_ledger_entry"]["manifest_sha256"] == cli_pass["manifest_sha256"]
    assert cli_pass["run_ledger_entry"]["orders_enabled"] is False
    assert cli_pass["run_ledger_entry"]["decision"] == "AGUARDAR"

    # CLI em arquivo FAIL com --force-rerun -> bloqueado (exit 1) e registrado no ledger
    csv_fail = _write_win_csv(
        tmp_path / "win_cli_fail.csv",
        [
            "2026.12.21\t10:00:00.100\t\t\t168005\t5.0\t56",
            "2026.12.21\t10:00:00.200\t\t\t168005\t2.0\t120",
        ],
    )
    proc_fail = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "audit_win_ticks_stream.py"),
            str(csv_fail),
            "--record-run-ledger",
            "--force-rerun",
            "--run-ledger-jsonl",
            str(jsonl_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_fail.returncode == 1
    cli_fail = json.loads(proc_fail.stdout)
    assert cli_fail["run_ledger_entry"]["execution_status"] == "BLOCKED"
    assert cli_fail["run_ledger_entry"]["promotion_allowed"] is False
    assert cli_fail["run_ledger_entry"]["tick_audit_status"] == "FAIL"
    assert cli_fail["run_ledger_entry"]["quarantine_ratio"] == 0.5

    chain = research_ledger.verify_ledger_chain()
    assert chain["valid"] is True
    assert chain["runs_checked"] == 5
