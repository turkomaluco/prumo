"""Testes de idempotencia pos-fechamento, --dry-run e bloqueio WDO (sem tocar systemd em producao).

Valida:
- `scripts/oci_l1_l2_collector.py`: idempotencia em `--dry-run` (0 arquivos gravados, broker_connected=False),
  idempotencia de escrita atomica Parquet ZSTD (SHA-256 deterministico sem sobras `.tmp`), e bloqueio
  fail-closed de `WDO`/`WDOF27`/`WDO$N`/`DOL` e execucao sem `--dry-run`.
- `scripts/oci_post_close_timer.sh` e `docs/oci_post_close_systemd.md`: conformidade LF puro,
  travas congeladas v3.1 (`PRUMO_SEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`),
  exclusao fail-closed de `WDO`, lock `flock`, zero comandos de ativacao `systemd` em producao,
  e verificacao `bash -n` quando `bash` esta disponivel localmente.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oci_l1_l2_collector as col_mod  # noqa: E402

TIMER_SH = REPO_ROOT / "scripts" / "oci_post_close_timer.sh"
SYSTEMD_DOC = REPO_ROOT / "docs" / "oci_post_close_systemd.md"


def test_oci_l1_l2_collector_dry_run_idempotency_and_wdo_block(tmp_path: Path):
    out_dir = tmp_path / "l1_l2_daily"

    r1 = col_mod.run_dry_run_schema_validation(
        contract="WING27",
        session_date="2026-12-28",
        out_dir=out_dir,
        memory_limit="1GB",
        threads=2,
    )
    r2 = col_mod.run_dry_run_schema_validation(
        contract="WING27",
        session_date="2026-12-28",
        out_dir=out_dir,
        memory_limit="1GB",
        threads=2,
    )

    for rep in (r1, r2):
        assert rep["status"] == "PASS"
        assert rep["mode"] == "DRY_RUN"
        assert rep["files_written"] == 0
        assert rep["broker_connected"] is False
        assert rep["governance"]["operational_decision"] == "AGUARDAR"
        assert rep["governance"]["orders_enabled"] is False
        assert rep["governance"]["fail_closed"] is True
        assert rep["governance"]["wdo_costs_validated"] is False

    # Idempotencia: saidas estruturais identicas e nenhum diretorio/arquivo criado em --dry-run
    assert r1["planned_partition_path"] == r2["planned_partition_path"]
    assert r1["schema_fields"] == r2["schema_fields"]
    assert r1["in_memory_check"] == r2["in_memory_check"]
    assert not out_dir.exists()

    # Bloqueio WDO/SINACOR em todas as variantes (CLI e API)
    for bad_contract in ("WDO", "WDOF27", "WDO$N", "DOL", "WIN$N"):
        assert col_mod.main(["--dry-run", "--contract", bad_contract, "--session-date", "2026-12-28"]) == 2
        with pytest.raises(ValueError, match="BLOQUEADO"):
            col_mod.run_dry_run_schema_validation(contract=bad_contract, session_date="2026-12-28")

    # Execucao CLI sem --dry-run bloqueada fail-closed
    assert col_mod.main(["--contract", "WING27", "--session-date", "2026-12-28"]) == 2


def test_oci_l1_l2_collector_atomic_write_idempotent_sha256(tmp_path: Path):
    out_dir = tmp_path / "l1_l2_daily"
    index_jsonl = tmp_path / "l1_l2_index.jsonl"
    sample_records = [
        {
            "timestamp_brt": "2026-12-28T09:05:00.000000-03:00",
            "contract": "WING27",
            "bid": 128500.0,
            "ask": 128505.0,
            "bid_size": 10,
            "ask_size": 12,
            "last": 128505.0,
            "volume": 5,
            "aggressor": "BUY",
            "flags": 1080,
        }
    ]

    e1 = col_mod.write_l1_l2_partition_atomic(
        records=sample_records,
        contract="WING27",
        session_date="2026-12-28",
        out_dir=out_dir,
        index_jsonl=index_jsonl,
    )
    e2 = col_mod.write_l1_l2_partition_atomic(
        records=sample_records,
        contract="WING27",
        session_date="2026-12-28",
        out_dir=out_dir,
        index_jsonl=index_jsonl,
    )

    # Reexecucao sobre o mesmo pregao/lote produz SHA-256 identico e zero sobras .tmp
    assert e1["sha256"] == e2["sha256"]
    assert e1["rows"] == e2["rows"] == 1
    assert list(out_dir.rglob("*.tmp")) == []

    lines = [json.loads(ln) for ln in index_jsonl.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert lines[0]["sha256"] == lines[1]["sha256"]
    assert all(ln["governance"]["orders_enabled"] is False for ln in lines)


def test_oci_post_close_timer_contract_locks_wdo_block_and_no_systemd_mutation():
    raw_bytes = TIMER_SH.read_bytes()
    assert b"\r\n" not in raw_bytes, "oci_post_close_timer.sh deve manter quebras de linha LF (Unix)"

    script_text = raw_bytes.decode("utf-8")

    # Travas constitucionais v3.1 e isolamento de carga
    assert "set -euo pipefail" in script_text
    assert 'PRUMO_SEED="${PRUMO_SEED:-42}"' in script_text
    assert 'PYTHONHASHSEED="${PYTHONHASHSEED:-42}"' in script_text
    assert 'PRUMO_FAIL_CLOSED="${PRUMO_FAIL_CLOSED:-true}"' in script_text
    assert 'PRUMO_ORDERS_ENABLED="${PRUMO_ORDERS_ENABLED:-false}"' in script_text
    assert "flock -n" in script_text
    assert "--dry-run" in script_text
    assert '"wdo_costs_validated": False' in script_text
    assert '"orders_enabled": False' in script_text
    assert '"operational_decision": "AGUARDAR"' in script_text

    # Bloqueio explicito de WDO/DOL na indexacao pos-fechamento
    assert re.search(r"wdo_re\s*=\s*re\.compile\(.+WDO\|DOL", script_text) is not None
    assert "blocked_wdo.append" in script_text

    # Garantia de NAO tocar/ativar systemd em producao
    for forbidden in ("systemctl enable", "systemctl start", "systemctl daemon-reload", "loginctl enable-linger"):
        assert forbidden not in script_text, f"Script nao deve ativar systemd diretamente: {forbidden}"

    # Documentacao systemd impoe teto cgroup de 2.5 GB (2560M) e mantem ativacao comentada
    doc_text = SYSTEMD_DOC.read_text(encoding="utf-8")
    assert "MemoryMax=2560M" in doc_text
    assert "Environment=PRUMO_ORDERS_ENABLED=false" in doc_text
    assert "Environment=PRUMO_FAIL_CLOSED=true" in doc_text
    assert "# systemctl --user enable --now prumo-post-close.timer" in doc_text

    # Se bash estiver disponivel localmente, valida sintaxe com `bash -n` (sem executar nem tocar systemd)
    bash_bin = shutil.which("bash")
    if bash_bin:
        chk = subprocess.run([bash_bin, "-n", str(TIMER_SH)], capture_output=True, text=True, check=False)
        assert chk.returncode == 0, f"bash -n falhou: {chk.stderr}"
