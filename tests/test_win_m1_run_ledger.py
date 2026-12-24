"""Testes unitários de integração do manifesto M1 OHLCV WIN com research_run_ledger (SQLite + JSONL append-only).

Cobre:
(a) Registro e verificação válidos de manifesto M1 no ledger (com vinculação ao manifest_sha256 da
    auditoria de ticks, clock_tz='BRT' sem duplo offset, exclusão de CLOSING_CALL_AUCTION e
    quarentenas L1 separadas, leitura pontual do JSON sem reprocessar o Parquet).
(b) Bloqueio fail-closed em manifesto ausente, adulterado/hash divergente, sem vínculo de auditoria,
    clock inválido, WDO/SINACOR ou cadeia SHA-256 rompida (verify_ledger_chain=False), sem bypass
    via --force-rerun e registrando motivo no ledger append-only.
(c) Re-run determinístico com seed=42 (CACHED_REUSE por run_hash + --force-rerun com manifesto
    e cadeia íntegros + CLI --record-run-ledger).
"""
from __future__ import annotations

import copy
import json
import os
import random
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPO_ROOT / "tools"
ENGINE_DIR = REPO_ROOT / "engine"
for _p in (TOOLS_DIR, ENGINE_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import audit_win_ticks_stream as tick_audit  # noqa: E402
import build_win_m1_from_ticks_stream as m1_mod  # noqa: E402
from prumo_engine import research_ledger, storage  # noqa: E402


def _ms_brt_packed(h: int, m: int, s: int, ms: int = 0) -> int:
    return int(datetime(2026, 12, 15, h, m, s, ms * 1000, tzinfo=timezone.utc).timestamp() * 1000)


def _build_valid_pass_artifacts(tmp_path: Path, stem: str = "win_ok") -> dict[str, Any]:
    ticks_pq = tmp_path / f"{stem}_ticks.parquet"
    pq.write_table(
        pa.table({
            "time_msc": pa.array([
                _ms_brt_packed(8, 57, 0),    # PRE_OPEN
                _ms_brt_packed(18, 24, 10),  # CONTINUOUS BUY
                _ms_brt_packed(18, 24, 50),  # CONTINUOUS SELL
                _ms_brt_packed(18, 25, 5),   # CLOSING_CALL_AUCTION (bid > ask legítimo)
                _ms_brt_packed(18, 31, 27),  # CLOSING_CALL_AUCTION print
                _ms_brt_packed(18, 35, 0),   # POST_CLOSE
            ], type=pa.int64()),
            "bid": pa.array([162600.0, 162700.0, 162720.0, 180220.0, 180220.0, 162740.0], type=pa.float64()),
            "ask": pa.array([162605.0, 162705.0, 162725.0, 147455.0, 147455.0, 162750.0], type=pa.float64()),
            "last": pa.array([162605.0, 162705.0, 162720.0, 162720.0, 162750.0, 162750.0], type=pa.float64()),
            "volume_real": pa.array([10.0, 4.0, 6.0, 4.0, 28508.0, 2.0], type=pa.float64()),
            "flags": pa.array([1080, 1080, 1112, 1026, 1080, 1080], type=pa.uint32()),
        }),
        ticks_pq,
        compression="zstd",
    )

    audit_path = tmp_path / f"{stem}_tick_audit.json"
    audit_rep = tick_audit.audit_win_ticks_stream(
        ticks_pq,
        report_path=audit_path,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
    )
    assert audit_rep["status"] == "PASS"

    m1_pq = tmp_path / f"{stem}_m1.parquet"
    m1_manifest_path = tmp_path / f"{stem}_m1_manifest.json"
    m1_manifest = m1_mod.build_win_m1_from_ticks_stream(
        ticks_pq,
        output_parquet_path=m1_pq,
        manifest_out_path=m1_manifest_path,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
        tick_audit_report=audit_rep,
    )
    assert m1_manifest["status"] == "PASS"
    return {
        "ticks_pq": ticks_pq,
        "audit_path": audit_path,
        "audit_rep": audit_rep,
        "m1_pq": m1_pq,
        "m1_manifest_path": m1_manifest_path,
        "m1_manifest": m1_manifest,
    }


def _assert_locks(entry: dict[str, Any]) -> None:
    assert entry["seed"] == 42
    assert entry["orders_enabled"] is False
    assert entry["entry_permitted"] is False
    assert entry["fail_closed"] is True
    assert entry["decision"] in {"AGUARDAR", "BLOQUEADO"}


# ---------------------------------------------------------------------------
# (a) REGISTRO E VERIFICAÇÃO VÁLIDOS DE MANIFESTO M1 NO LEDGER APPEND-ONLY
# ---------------------------------------------------------------------------

def test_a_valid_m1_manifest_registered_and_verified_in_run_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "prumo_data"))
    art = _build_valid_pass_artifacts(tmp_path, stem="win_m1_valid")
    jsonl_path = tmp_path / "prumo_data" / "research_run_ledger.jsonl"

    # Remove o Parquet de ticks para provar que o gate lê pontualmente apenas os manifestos JSON (8 GB RAM budget)
    art["ticks_pq"].unlink()
    assert not art["ticks_pq"].exists()

    entry = research_ledger.record_win_m1_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        hypothesis_id="HYP-WIN-M1STREAM-001-v1",
        params={"horizon_bars": 5},
        m1_manifest_path=art["m1_manifest_path"],
        tick_audit_report_path=art["audit_path"],
        jsonl_path=jsonl_path,
    )

    _assert_locks(entry)
    assert entry["decision"] == "AGUARDAR"
    assert entry["execution_status"] == "EXECUTED"
    assert entry["promotion_allowed"] is True
    assert entry["costs_validated"] is True
    assert entry["ledger_chain_valid_before"] is True
    assert entry["manifest_intact"] is True
    assert entry["m1_manifest_status"] == "PASS"
    assert entry["m1_manifest_sha256"] == art["m1_manifest"]["manifest_sha256"]
    assert entry["manifest_sha256"] == art["audit_rep"]["manifest_sha256"]
    assert entry["m1_series_sha256"] == art["m1_manifest"]["output"]["m1_series_sha256"]
    assert entry["m1_bars_count"] == 1
    assert entry["m1_exclusions"]["excluded_closing_call_auction_rows"] == 2
    assert entry["m1_exclusions"]["excluded_pre_open_rows"] == 1
    assert entry["m1_exclusions"]["excluded_post_close_rows"] == 1
    assert entry["blockers"] == []

    # Verifica cadeia SHA-256, persistência SQLite + JSONL e triggers append-only
    chain = research_ledger.verify_ledger_chain()
    assert chain["valid"] is True
    assert chain["runs_checked"] == 1

    listed = research_ledger.list_runs(limit=10)
    assert listed["total_runs"] == 1
    assert listed["items"][0]["m1_manifest_sha256"] == art["m1_manifest"]["manifest_sha256"]
    assert listed["items"][0]["m1_exclusions"]["excluded_closing_call_auction_rows"] == 2

    jsonl_rows = [json.loads(ln) for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(jsonl_rows) == 1
    assert jsonl_rows[0]["m1_manifest_sha256"] == art["m1_manifest"]["manifest_sha256"]

    with storage.connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="imutável"):
            db.execute("UPDATE research_run_ledger SET m1_manifest_status='FAIL' WHERE run_id=?", (entry["run_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM research_run_ledger WHERE run_id=?", (entry["run_id"],))


# ---------------------------------------------------------------------------
# (b) BLOQUEIO FAIL-CLOSED: HASH ADULTERADO/AUSENTE, CLOCK, WDO E CADEIA ROMPIDA
# ---------------------------------------------------------------------------

def test_b_fail_closed_blocks_missing_tampered_unlinked_wdo_and_broken_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "prumo_data"))
    art = _build_valid_pass_artifacts(tmp_path, stem="win_m1_blocks")
    jsonl_path = tmp_path / "prumo_data" / "research_run_ledger.jsonl"

    called = {"n": 0}

    def _never_exec(_ctx: dict[str, Any]) -> dict[str, Any]:
        called["n"] += 1
        return {"forbidden": True}

    # 1. Manifesto M1 ausente (sem bypass via force_rerun=True)
    r_missing = research_ledger.record_win_m1_run(
        symbol="WIN",
        broker="inter",
        m1_manifest_path=tmp_path / "inexistente.json",
        force_rerun=True,
        run_fn=_never_exec,
        jsonl_path=jsonl_path,
    )
    _assert_locks(r_missing)
    assert r_missing["execution_status"] == "BLOCKED"
    assert r_missing["promotion_allowed"] is False
    assert r_missing["decision"] == "BLOQUEADO"
    assert r_missing["m1_manifest_status"] == "MISSING"
    assert any("--force-rerun recusado" in b for b in r_missing["blockers"])

    # 2. Manifesto M1 adulterado (hash divergente; sem bypass via force_rerun=True)
    tampered = copy.deepcopy(art["m1_manifest"])
    tampered["exclusions_and_quarantine"]["excluded_closing_call_auction_rows"] = 0
    r_tamp = research_ledger.record_win_m1_run(
        symbol="WIN",
        broker="inter",
        m1_manifest=tampered,
        tick_audit_report=art["audit_rep"],
        force_rerun=True,
        run_fn=_never_exec,
        jsonl_path=jsonl_path,
    )
    assert r_tamp["execution_status"] == "BLOCKED"
    assert r_tamp["m1_manifest_status"] == "HASH_MISMATCH"
    assert r_tamp["promotion_allowed"] is False
    assert any("manifest_sha256 do manifesto M1 divergente" in b for b in r_tamp["blockers"])

    # 3. Manifesto M1 sem vinculação ao tick_audit_manifest_sha256 ou com clock_tz != BRT
    unlinked = copy.deepcopy(art["m1_manifest"])
    unlinked["input"]["tick_audit_manifest_sha256"] = ""
    unlinked["governance"]["clock_tz"] = "UTC"
    unlinked["manifest_sha256"] = research_ledger.compute_win_m1_manifest_sha256(unlinked)
    r_unlinked = research_ledger.record_win_m1_run(
        symbol="WIN",
        broker="inter",
        m1_manifest=unlinked,
        run_fn=_never_exec,
        jsonl_path=jsonl_path,
    )
    assert r_unlinked["execution_status"] == "BLOCKED"
    assert r_unlinked["m1_manifest_status"] == "INVALID"
    assert any("tick_audit_manifest_sha256" in b for b in r_unlinked["blockers"])
    assert any("clock_tz='BRT'" in b for b in r_unlinked["blockers"])

    # 4. Bloqueio de WDO e WIN+rico (sem validação SINACOR) mesmo com manifesto M1 PASS
    r_wdo = research_ledger.record_win_m1_run(
        symbol="WDO",
        broker="inter",
        m1_manifest=art["m1_manifest"],
        tick_audit_report=art["audit_rep"],
        run_fn=_never_exec,
        jsonl_path=jsonl_path,
    )
    assert r_wdo["execution_status"] == "BLOCKED"
    assert r_wdo["costs_validated"] is False
    assert any("WDO" in b or "SINACOR" in b for b in r_wdo["blockers"])

    r_rico = research_ledger.record_win_m1_run(
        symbol="WIN",
        broker="rico",
        m1_manifest=art["m1_manifest"],
        tick_audit_report=art["audit_rep"],
        run_fn=_never_exec,
        jsonl_path=jsonl_path,
    )
    assert r_rico["execution_status"] == "BLOCKED"
    assert r_rico["costs_validated"] is False
    assert any("SINACOR" in b for b in r_rico["blockers"])

    # 5. Cadeia SHA-256 rompida no SQLite (simula violação externa direta) -> bloqueia sem bypass via force_rerun=True
    with storage.connect() as db:
        db.execute("DROP TRIGGER trg_run_ledger_no_update")
        db.execute("UPDATE research_run_ledger SET chain_hash = ? WHERE seq_id = 1", ("f" * 64,))
        db.execute(
            """
            CREATE TRIGGER trg_run_ledger_no_update
            BEFORE UPDATE ON research_run_ledger
            BEGIN
              SELECT RAISE(ABORT, 'research_run_ledger é imutável (append-only)');
            END;
            """
        )

    assert research_ledger.verify_ledger_chain()["valid"] is False
    r_broken = research_ledger.record_win_m1_run(
        symbol="WIN",
        broker="inter",
        m1_manifest=art["m1_manifest"],
        tick_audit_report=art["audit_rep"],
        force_rerun=True,
        run_fn=_never_exec,
        jsonl_path=jsonl_path,
    )
    assert r_broken["execution_status"] == "BLOCKED"
    assert r_broken["promotion_allowed"] is False
    assert r_broken["decision"] == "BLOQUEADO"
    assert r_broken["ledger_chain_valid_before"] is False
    assert any("Cadeia SHA-256 do ledger rompida" in b for b in r_broken["blockers"])
    assert any("--force-rerun recusado" in b for b in r_broken["blockers"])
    assert called["n"] == 0

    # Todas as 6 tentativas bloqueadas foram registradas append-only no SQLite e no JSONL
    assert research_ledger.list_runs(limit=20)["total_runs"] == 6
    assert len([ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]) == 6


# ---------------------------------------------------------------------------
# (c) RE-RUN DETERMINÍSTICO COM SEED=42 (CACHE POR run_hash + --force-rerun + CLI)
# ---------------------------------------------------------------------------

def test_c_deterministic_m1_rerun_with_seed42_and_cli_record_run_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "prumo_data"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(data_dir))
    art = _build_valid_pass_artifacts(tmp_path, stem="win_m1_det")
    jsonl_path = data_dir / "research_run_ledger.jsonl"

    calls = {"n": 0}

    def _det_fn(ctx: dict[str, Any]) -> dict[str, Any]:
        calls["n"] += 1
        rng = random.Random(ctx["seed"])
        return {
            "draws": [round(rng.random(), 10) for _ in range(4)],
            "m1_series_sha256": ctx["m1_series_sha256"],
        }

    r1 = research_ledger.record_win_m1_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        params={"strategy": "m1_sanity"},
        m1_manifest_path=art["m1_manifest_path"],
        tick_audit_report_path=art["audit_path"],
        force_rerun=False,
        run_fn=_det_fn,
        jsonl_path=jsonl_path,
    )
    assert r1["execution_status"] == "EXECUTED"
    assert r1["cache_hit"] is False
    assert calls["n"] == 1

    # Reutilização determinística via run_hash (inclui manifest_sha256 + m1_manifest_sha256)
    r2 = research_ledger.record_win_m1_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        params={"strategy": "m1_sanity"},
        m1_manifest_path=art["m1_manifest_path"],
        tick_audit_report_path=art["audit_path"],
        force_rerun=False,
        run_fn=_det_fn,
        jsonl_path=jsonl_path,
    )
    assert r2["execution_status"] == "CACHED_REUSE"
    assert r2["cache_hit"] is True
    assert r2["run_hash"] == r1["run_hash"]
    assert r2["result_sha256"] == r1["result_sha256"]
    assert calls["n"] == 1

    # Re-run explícito com force_rerun=True (manifesto e cadeia íntegros) -> hash e saída 100% idênticos com seed=42
    r3 = research_ledger.record_win_m1_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        params={"strategy": "m1_sanity"},
        m1_manifest_path=art["m1_manifest_path"],
        tick_audit_report_path=art["audit_path"],
        force_rerun=True,
        run_fn=_det_fn,
        jsonl_path=jsonl_path,
    )
    assert r3["execution_status"] == "EXECUTED"
    assert r3["cache_hit"] is False
    assert r3["force_rerun"] is True
    assert calls["n"] == 2
    assert r3["run_hash"] == r1["run_hash"]
    assert r3["result_sha256"] == r1["result_sha256"]
    assert r3["run_output"] == r1["run_output"]

    # CLI integrada: --tick-audit-report + --record-run-ledger + --force-rerun (PASS -> exit 0; sem auditoria -> exit 1)
    env = dict(os.environ)
    env.update({
        "PRUMO_DATA_DIR": str(data_dir),
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    proc_ok = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "build_win_m1_from_ticks_stream.py"),
            str(art["ticks_pq"]),
            "--clock-tz",
            "BRT",
            "--epoch-mode",
            tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
            "--tick-audit-report",
            str(art["audit_path"]),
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
    assert proc_ok.returncode == 0, proc_ok.stderr
    cli_ok = json.loads(proc_ok.stdout)
    assert cli_ok["run_ledger_entry"]["execution_status"] == "EXECUTED"
    assert cli_ok["run_ledger_entry"]["m1_manifest_sha256"] == cli_ok["manifest_sha256"]
    assert cli_ok["run_ledger_entry"]["decision"] == "AGUARDAR"
    assert cli_ok["run_ledger_entry"]["orders_enabled"] is False

    # CLI sem --tick-audit-report (sem vínculo manifest_sha256) -> bloqueia fail-closed (exit 1) e grava no ledger
    proc_unlinked = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "build_win_m1_from_ticks_stream.py"),
            str(art["ticks_pq"]),
            "--clock-tz",
            "BRT",
            "--epoch-mode",
            tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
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
    assert proc_unlinked.returncode == 1
    cli_blk = json.loads(proc_unlinked.stdout)
    assert cli_blk["run_ledger_entry"]["execution_status"] == "BLOCKED"
    assert cli_blk["run_ledger_entry"]["promotion_allowed"] is False

    final_chain = research_ledger.verify_ledger_chain()
    assert final_chain["valid"] is True
    assert final_chain["runs_checked"] == 5
