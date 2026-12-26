"""Testes unitários de tools/audit_win_ticks_stream.py.

Cobre:
1. PASS: arquivo WIN ticks válido (CSV/TSV e Parquet + CLI), SHA-256 em streaming multi-bloco
   e preservação integral das travas constitucionais (orders_enabled=False, fail_closed=True,
   AGUARDAR, seed=42).
2. FAIL por quarentena: flags ambíguas MT5/B3 (BUY|SELL 120/1144, trade sem direção 24,
   flag nula 0, bits desconhecidos 255) com gravação atômica de quarentena JSONL, fail-closed
   e saída CLI código 1.
3. FAIL por arquivo corrompido: linha truncada/malformada, encoding binário corrompido,
   Parquet corrompido, arquivo vazio/inexistente e divergência de SHA-256 esperado.
4. Segurança: violação de travas ambientais (`PRUMO_ORDERS_ENABLED=true` / `PRUMO_FAIL_CLOSED=false`
   / `PRUMO_SEED!=42`) bloqueada imediatamente em fail-closed.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = REPO_ROOT / "tools"
ENGINE_DIR = REPO_ROOT / "engine"
for _p in (TOOLS_DIR, ENGINE_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import audit_win_ticks_stream as audit_mod  # noqa: E402


def _assert_safety_locks(report: dict) -> None:
    assert report["seed"] == 42
    assert report["orders_enabled"] is False
    assert report["entry_permitted"] is False
    assert report["fail_closed"] is True
    assert report["operational_decision"] == "AGUARDAR"
    gov = report["governance"]
    assert gov["seed"] == 42
    assert gov["pythonhashseed"] == 42
    assert gov["orders_enabled"] is False
    assert gov["entry_permitted"] is False
    assert gov["fail_closed"] is True
    assert gov["operational_decision"] == "AGUARDAR"
    assert gov["contract"]["symbol"] == "WIN"
    assert gov["contract"]["tick_size_points"] == 5.0


def _write_sample_win_csv(path: Path, rows: list[str]) -> Path:
    header = "<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>"
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


def _safe_env() -> dict[str, str]:
    env = dict(os.environ)
    env.update({
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return env


# ---------------------------------------------------------------------------
# 1. CENÁRIO PASS (CSV + PARQUET + SHA-256 STREAMING + CLI)
# ---------------------------------------------------------------------------

def test_pass_valid_win_ticks_csv_streaming_sha256_and_cli(tmp_path: Path) -> None:
    csv_path = _write_sample_win_csv(
        tmp_path / "win_ticks_valid.csv",
        [
            "2026.12.21\t10:00:00.100\t168000\t168005\t\t\t6",          # QUOTE_ONLY (BID|ASK)
            "2026.12.21\t10:00:00.125\t\t\t168005\t5.00000000\t56",       # TRADE_BUY (LAST|VOL|BUY)
            "2026.12.21\t10:00:00.250\t\t\t168000\t10.00000000\t88",      # TRADE_SELL (LAST|VOL|SELL)
            "2026.12.21\t10:00:00.500\t168000\t168005\t168005\t2.0\t62",  # QUOTE_AND_TRADE_BUY
        ],
    )
    expected_sha = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    report_path = tmp_path / "reports" / "pass_report.json"
    quarantine_path = tmp_path / "quarantine" / "should_not_exist.jsonl"

    # chunk_bytes=64 força múltiplas iterações de streaming no cálculo de SHA-256
    report = audit_mod.audit_win_ticks_stream(
        csv_path,
        report_path=report_path,
        quarantine_path=quarantine_path,
        expected_sha256=expected_sha,
        chunk_bytes=64,
        batch_size=2,
    )

    _assert_safety_locks(report)
    assert report["status"] == "PASS"
    assert report["verdict"] == "PASS"
    assert report["passed"] is True
    assert report["quarantine_ratio"] == 0.0
    assert len(report["manifest_sha256"]) == 64
    assert report["failure_reasons"] == []
    assert report["file"]["sha256"] == expected_sha
    assert report["file"]["sha256_match"] is True
    assert report["metrics"]["total_rows"] == 4
    assert report["metrics"]["valid_rows"] == 4
    assert report["metrics"]["corrupt_rows"] == 0
    assert report["metrics"]["quarantined_rows"] == 0
    assert report["metrics"]["has_bbo_rows"] == 2
    assert report["metrics"]["has_last_rows"] == 3
    assert report["quarantine"]["triggered"] is False
    assert report["quarantine"]["quarantine_file"] is None
    assert not quarantine_path.exists()
    assert report_path.is_file()
    assert json.loads(report_path.read_text(encoding="utf-8"))["status"] == "PASS"
    assert list(tmp_path.rglob("*.tmp")) == []

    # Execução CLI real (exit code 0)
    cli_report = tmp_path / "reports" / "cli_pass.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "audit_win_ticks_stream.py"),
            str(csv_path),
            "--report-out",
            str(cli_report),
            "--expected-sha256",
            expected_sha,
            "--chunk-bytes",
            "64",
        ],
        capture_output=True,
        text=True,
        env=_safe_env(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_payload = json.loads(proc.stdout)
    assert cli_payload["status"] == "PASS"
    assert cli_payload["file"]["sha256"] == expected_sha
    _assert_safety_locks(cli_payload)


def test_pass_valid_win_ticks_parquet_with_mt5_ext_1024_flags(tmp_path: Path) -> None:
    pq_path = tmp_path / "win_ticks_valid.parquet"
    table = pa.table({
        "time_msc": pa.array([1797858000100, 1797858000200, 1797858000300], type=pa.int64()),
        "bid": pa.array([168000.0, 0.0, 0.0], type=pa.float64()),
        "ask": pa.array([168005.0, 0.0, 0.0], type=pa.float64()),
        "last": pa.array([0.0, 168005.0, 168000.0], type=pa.float64()),
        "volume_real": pa.array([0.0, 5.0, 3.0], type=pa.float64()),
        "flags": pa.array([1030, 1080, 1112], type=pa.uint32()),  # 1024 + (6, 56, 88)
    })
    pq.write_table(table, pq_path, compression="zstd")

    report = audit_mod.audit_win_ticks_stream(
        pq_path,
        clock_tz="BRT",
        epoch_mode=audit_mod.EPOCH_MODE_MT5_BROKER_BRT,
        batch_size=2,
    )
    _assert_safety_locks(report)
    assert report["status"] == "PASS"
    assert report["passed"] is True
    assert report["file"]["format"] == "parquet"
    assert report["file"]["sha256"] == hashlib.sha256(pq_path.read_bytes()).hexdigest()
    assert report["metrics"]["total_rows"] == 3
    assert report["metrics"]["valid_rows"] == 3
    assert report["quarantine"]["quarantined_rows"] == 0
    assert report["governance"]["clock_tz"] == "BRT"
    assert report["governance"]["epoch_mode"] == audit_mod.EPOCH_MODE_MT5_BROKER_BRT


# ---------------------------------------------------------------------------
# 2. CENÁRIO FAIL POR QUARENTENA (FLAGS AMBÍGUAS EM FAIL-CLOSED)
# ---------------------------------------------------------------------------

def test_fail_quarantine_ambiguous_flags_csv_and_cli(tmp_path: Path) -> None:
    csv_path = _write_sample_win_csv(
        tmp_path / "win_ticks_ambiguous.csv",
        [
            "2026.12.21\t10:00:00.100\t\t\t168005\t5.0\t56",   # válida (BUY)
            "2026.12.21\t10:00:00.200\t\t\t168005\t2.0\t120",  # ambígua: BOTH_BUY_AND_SELL
            "2026.12.21\t10:00:00.300\t\t\t168000\t3.0\t24",   # ambígua: TRADE_WITHOUT_DIRECTION
            "2026.12.21\t10:00:00.400\t\t\t168000\t1.0\t0",    # ambígua: ZERO_CORE_FLAGS
            "2026.12.21\t10:00:00.500\t\t\t168000\t1.0\t255",  # ambígua: UNKNOWN_FLAG_BITS
            "2026.12.21\t10:00:00.600\t\t\t168000\t4.0\t88",   # válida (SELL)
        ],
    )
    original_sha = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    report_path = tmp_path / "reports" / "quarantine_report.json"
    quarantine_path = tmp_path / "quarantine" / "ambiguous_ticks.jsonl"

    report = audit_mod.audit_win_ticks_stream(
        csv_path,
        report_path=report_path,
        quarantine_path=quarantine_path,
    )

    _assert_safety_locks(report)
    assert report["status"] == "FAIL"
    assert report["passed"] is False
    assert "AMBIGUOUS_FLAGS_QUARANTINED" in report["failure_reasons"]
    assert report["corruption"]["corrupted"] is False
    assert report["metrics"]["total_rows"] == 6
    assert report["metrics"]["valid_rows"] == 2
    assert report["metrics"]["quarantined_rows"] == 4
    assert report["quarantine"]["triggered"] is True
    assert report["quarantine"]["reasons"] == {
        "BOTH_BUY_AND_SELL": 1,
        "TRADE_WITHOUT_DIRECTION": 1,
        "UNKNOWN_FLAG_BITS": 1,
        "ZERO_CORE_FLAGS": 1,
    }
    assert quarantine_path.is_file()
    q_lines = [json.loads(ln) for ln in quarantine_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(q_lines) == 4
    assert [r["flags"] for r in q_lines] == [120, 24, 0, 255]
    assert report["quarantine"]["quarantine_file_sha256"] == hashlib.sha256(quarantine_path.read_bytes()).hexdigest()
    # Arquivo original intacto (100% somente leitura)
    assert hashlib.sha256(csv_path.read_bytes()).hexdigest() == original_sha
    assert list(tmp_path.rglob("*.tmp")) == []

    # CLI retorna exit code 1 (fail-closed) e emite JSON completo
    cli_report = tmp_path / "reports" / "cli_fail_q.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "audit_win_ticks_stream.py"),
            str(csv_path),
            "--report-out",
            str(cli_report),
        ],
        capture_output=True,
        text=True,
        env=_safe_env(),
        check=False,
    )
    assert proc.returncode == 1
    cli_payload = json.loads(proc.stdout)
    assert cli_payload["status"] == "FAIL"
    assert cli_payload["quarantine"]["triggered"] is True
    _assert_safety_locks(cli_payload)


def test_fail_quarantine_ambiguous_flag_1144_in_parquet(tmp_path: Path) -> None:
    pq_path = tmp_path / "win_ticks_flag_1144.parquet"
    table = pa.table({
        "time_msc": pa.array([1797858000100, 1797858000200], type=pa.int64()),
        "bid": pa.array([0.0, 0.0], type=pa.float64()),
        "ask": pa.array([0.0, 0.0], type=pa.float64()),
        "last": pa.array([168005.0, 168005.0], type=pa.float64()),
        "volume_real": pa.array([5.0, 10.0], type=pa.float64()),
        "flags": pa.array([1080, 1144], type=pa.uint32()),  # 1144 = 1024 + 120 (BUY|SELL)
    })
    pq.write_table(table, pq_path, compression="zstd")

    report = audit_mod.audit_win_ticks_stream(
        pq_path,
        clock_tz="BRT",
        epoch_mode=audit_mod.EPOCH_MODE_MT5_BROKER_BRT,
    )
    _assert_safety_locks(report)
    assert report["status"] == "FAIL"
    assert report["passed"] is False
    assert "AMBIGUOUS_FLAGS_QUARANTINED" in report["failure_reasons"]
    assert report["quarantine"]["reasons"] == {"BOTH_BUY_AND_SELL": 1}
    assert report["quarantine_classification"]["QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"]["rows"] == 1
    assert report["quarantine_classification"]["QUARANTINE_CORRUPTION"]["rows"] == 0


# ---------------------------------------------------------------------------
# 3. CENÁRIO FAIL POR ARQUIVO CORROMPIDO (CSV TRUNCADO, BINÁRIO, PARQUET, VAZIO)
# ---------------------------------------------------------------------------

def test_fail_corrupted_truncated_and_malformed_csv(tmp_path: Path) -> None:
    csv_path = _write_sample_win_csv(
        tmp_path / "win_ticks_truncated.csv",
        [
            "2026.12.21\t10:00:00.100\t\t\t168005\t5.0\t56",
            "2026.12.21\t10:00:00.200\t\t\tNOT_A_PRICE\t5.0\t56",  # preço corrompido
            "2026.12.21\t10:00:00.300\t168000",                     # linha truncada
        ],
    )
    report_path = tmp_path / "reports" / "corrupt_csv.json"

    report = audit_mod.audit_win_ticks_stream(csv_path, report_path=report_path)
    _assert_safety_locks(report)
    assert report["status"] == "FAIL"
    assert report["passed"] is False
    assert report["corruption"]["corrupted"] is True
    assert report["corruption"]["corrupt_rows"] == 2
    assert "CORRUPT_ROWS" in report["failure_reasons"]
    assert report["file"]["sha256"] == hashlib.sha256(csv_path.read_bytes()).hexdigest()
    assert report_path.is_file()


def test_fail_corrupted_binary_encoding_csv(tmp_path: Path) -> None:
    bad_csv = tmp_path / "win_ticks_binary_corrupt.csv"
    bad_csv.write_bytes(b"<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>\n\xff\xfe\x00\x89PNG_CORRUPT\n")

    report = audit_mod.audit_win_ticks_stream(bad_csv)
    _assert_safety_locks(report)
    assert report["status"] == "FAIL"
    assert report["passed"] is False
    assert report["corruption"]["corrupted"] is True
    assert "CORRUPT_ENCODING" in report["failure_reasons"]
    assert report["file"]["sha256"] == hashlib.sha256(bad_csv.read_bytes()).hexdigest()


def test_fail_corrupted_parquet_and_cli_exit_code_1(tmp_path: Path) -> None:
    bad_pq = tmp_path / "win_ticks_corrupt.parquet"
    bad_pq.write_bytes(b"PAR1_THIS_IS_NOT_A_VALID_PARQUET_FOOTER_TRUNCATED")
    cli_report = tmp_path / "reports" / "corrupt_pq.json"

    proc = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "audit_win_ticks_stream.py"),
            str(bad_pq),
            "--report-out",
            str(cli_report),
        ],
        capture_output=True,
        text=True,
        env=_safe_env(),
        check=False,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    _assert_safety_locks(payload)
    assert payload["status"] == "FAIL"
    assert payload["passed"] is False
    assert payload["corruption"]["corrupted"] is True
    assert "CORRUPT_PARQUET" in payload["failure_reasons"]
    assert payload["file"]["sha256"] == hashlib.sha256(bad_pq.read_bytes()).hexdigest()
    assert cli_report.is_file()


def test_fail_empty_missing_and_sha256_mismatch(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.csv"
    empty_file.write_bytes(b"")
    rep_empty = audit_mod.audit_win_ticks_stream(empty_file)
    _assert_safety_locks(rep_empty)
    assert rep_empty["status"] == "FAIL"
    assert "EMPTY_FILE" in rep_empty["failure_reasons"]

    rep_missing = audit_mod.audit_win_ticks_stream(tmp_path / "does_not_exist.csv")
    _assert_safety_locks(rep_missing)
    assert rep_missing["status"] == "FAIL"
    assert "FILE_NOT_FOUND" in rep_missing["failure_reasons"]

    valid_csv = _write_sample_win_csv(
        tmp_path / "valid_for_hash.csv",
        ["2026.12.21\t10:00:00.100\t\t\t168005\t5.0\t56"],
    )
    rep_hash = audit_mod.audit_win_ticks_stream(valid_csv, expected_sha256="0" * 64)
    _assert_safety_locks(rep_hash)
    assert rep_hash["status"] == "FAIL"
    assert rep_hash["file"]["sha256_match"] is False
    assert "SHA256_MISMATCH" in rep_hash["failure_reasons"]


# ---------------------------------------------------------------------------
# 4. TRAVAS CONSTITUCIONAIS INVIOLÁVEIS (FAIL-CLOSED EM RUNTIME)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("env_key", "bad_value"),
    [
        ("PRUMO_ORDERS_ENABLED", "true"),
        ("PRUMO_FAIL_CLOSED", "false"),
        ("PRUMO_SEED", "99"),
    ],
)
def test_runtime_safety_locks_reject_tampered_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_key: str, bad_value: str
) -> None:
    csv_path = _write_sample_win_csv(
        tmp_path / "win_ticks_lock.csv",
        ["2026.12.21\t10:00:00.100\t\t\t168005\t5.0\t56"],
    )
    monkeypatch.setenv(env_key, bad_value)
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        audit_mod.audit_win_ticks_stream(csv_path)


# ---------------------------------------------------------------------------
# 5. RELÓGIO time_msc SEM DUPLO OFFSET UTC->BRT, CONFLITOS FAIL-CLOSED E LEILÃO B3
# ---------------------------------------------------------------------------

def test_a_no_double_offset_utc_to_brt_for_rico_prd_time_msc(tmp_path: Path) -> None:
    """Rico-PRD empacota BRT dentro de time_msc como UTC: 18:01:35 BRT deve permanecer 18:01:35-03:00 (nunca 15:01:35)."""
    from datetime import datetime, timezone

    # 2026-12-15 18:01:35.177 BRT empacotado como UTC (padrão real de WINZ26_ticks.parquet)
    ms_1801 = int(datetime(2026, 12, 15, 18, 1, 35, 177000, tzinfo=timezone.utc).timestamp() * 1000)
    ms_1824 = int(datetime(2026, 12, 15, 18, 24, 59, 900000, tzinfo=timezone.utc).timestamp() * 1000)

    pq_path = tmp_path / "win_rico_brt.parquet"
    table = pa.table({
        "time_msc": pa.array([ms_1801, ms_1824], type=pa.int64()),
        "bid": pa.array([162760.0, 162700.0], type=pa.float64()),
        "ask": pa.array([162765.0, 162705.0], type=pa.float64()),
        "last": pa.array([162765.0, 162700.0], type=pa.float64()),
        "volume_real": pa.array([5.0, 3.0], type=pa.float64()),
        "flags": pa.array([1080, 1112], type=pa.uint32()),
    })
    pq.write_table(table, pq_path, compression="zstd")

    rep = audit_mod.audit_win_ticks_stream(
        pq_path,
        clock_tz="BRT",
        epoch_mode=audit_mod.EPOCH_MODE_MT5_BROKER_BRT,
    )
    _assert_safety_locks(rep)
    assert rep["status"] == "PASS"
    assert rep["metrics"]["first_timestamp_brt"] == "2026-12-15T18:01:35.177-03:00"
    assert rep["metrics"]["last_timestamp_brt"] == "2026-12-15T18:24:59.900-03:00"
    assert rep["session_windows"]["by_phase"] == {"CONTINUOUS": 2}
    assert rep["metrics"]["continuous_directional_flow"]["buy_trades"] == 1
    assert rep["metrics"]["continuous_directional_flow"]["sell_trades"] == 1
    assert rep["metrics"]["continuous_directional_flow"]["net_volume_delta"] == 2.0


def test_b_clock_metadata_missing_conflict_invalid_offset_and_double_offset_fail_closed(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    ms_1801 = int(datetime(2026, 12, 15, 18, 1, 35, 0, tzinfo=timezone.utc).timestamp() * 1000)
    pq_path = tmp_path / "win_clock_check.parquet"
    table = pa.table({
        "time_msc": pa.array([ms_1801], type=pa.int64()),
        "bid": pa.array([162760.0], type=pa.float64()),
        "ask": pa.array([162765.0], type=pa.float64()),
        "last": pa.array([162765.0], type=pa.float64()),
        "volume_real": pa.array([5.0], type=pa.float64()),
        "flags": pa.array([1080], type=pa.uint32()),
    })
    pq.write_table(table, pq_path, compression="zstd")

    # 1. Ausência de metadado explícito de relógio em coluna epoch -> fail-closed
    rep_missing = audit_mod.audit_win_ticks_stream(pq_path)
    _assert_safety_locks(rep_missing)
    assert rep_missing["status"] == "FAIL"
    assert "CLOCK_METADATA_MISSING" in rep_missing["failure_reasons"]

    # 2. Conflito clock_tz="UTC" com epoch_mode=MT5_BROKER_BRT_PACKED_AS_UTC -> fail-closed
    rep_conflict1 = audit_mod.audit_win_ticks_stream(
        pq_path,
        clock_tz="UTC",
        epoch_mode=audit_mod.EPOCH_MODE_MT5_BROKER_BRT,
    )
    assert rep_conflict1["status"] == "FAIL"
    assert "CLOCK_METADATA_CONFLICT" in rep_conflict1["failure_reasons"]

    # 3. Conflito clock_tz="BRT" com epoch_mode=TRUE_UTC_EPOCH -> fail-closed
    rep_conflict2 = audit_mod.audit_win_ticks_stream(
        pq_path,
        clock_tz="BRT",
        epoch_mode=audit_mod.EPOCH_MODE_TRUE_UTC,
    )
    assert rep_conflict2["status"] == "FAIL"
    assert "CLOCK_METADATA_CONFLICT" in rep_conflict2["failure_reasons"]

    # 4. Offset/fuso horário inválido -> fail-closed
    rep_invalid = audit_mod.audit_win_ticks_stream(pq_path, clock_tz="EST+05:00")
    assert rep_invalid["status"] == "FAIL"
    assert "CLOCK_OFFSET_INVALID" in rep_invalid["failure_reasons"]

    # 5. Conflito entre manifesto JSON e argumento do chamador -> fail-closed
    manifest_p = tmp_path / "clock_manifest.json"
    manifest_p.write_text(
        json.dumps({"clock_tz": "BRT", "epoch_mode": audit_mod.EPOCH_MODE_MT5_BROKER_BRT}),
        encoding="utf-8",
    )
    rep_man_conflict = audit_mod.audit_win_ticks_stream(
        pq_path,
        clock_tz="UTC",
        clock_manifest_path=manifest_p,
    )
    assert rep_man_conflict["status"] == "FAIL"
    assert "CLOCK_METADATA_CONFLICT" in rep_man_conflict["failure_reasons"]

    # 6. Duplo offset detectado linha-a-linha entre timestamp_brt e time_msc (diferença de 3h) -> fail-closed
    pq_double = tmp_path / "win_double_offset.parquet"
    tbl_double = pa.table({
        "time_msc": pa.array([ms_1801], type=pa.int64()),
        "timestamp_brt": pa.array(["2026-12-15T15:01:35.000-03:00"], type=pa.string()),  # -3h indevido!
        "bid": pa.array([162760.0], type=pa.float64()),
        "ask": pa.array([162765.0], type=pa.float64()),
        "last": pa.array([162765.0], type=pa.float64()),
        "volume_real": pa.array([5.0], type=pa.float64()),
        "flags": pa.array([1080], type=pa.uint32()),
    })
    pq.write_table(tbl_double, pq_double, compression="zstd")
    rep_double = audit_mod.audit_win_ticks_stream(
        pq_double,
        clock_tz="BRT",
        epoch_mode=audit_mod.EPOCH_MODE_MT5_BROKER_BRT,
    )
    assert rep_double["status"] == "FAIL"
    assert "CLOCK_DOUBLE_OFFSET_DETECTED" in rep_double["failure_reasons"]


def test_c_closing_call_post_1825_labeling_and_quarantine_separation(tmp_path: Path) -> None:
    """Rotula PRE_OPEN, CONTINUOUS, CLOSING_CALL_AUCTION (>=18:25 BRT) e POST_CLOSE; separa leilão de corrupção e de fluxo OFI."""
    from datetime import datetime, timezone

    def _ms(h: int, m: int, s: int) -> int:
        return int(datetime(2026, 12, 15, h, m, s, 0, tzinfo=timezone.utc).timestamp() * 1000)

    pq_path = tmp_path / "win_session_phases.parquet"
    table = pa.table({
        "time_msc": pa.array([
            _ms(8, 57, 0),   # PRE_OPEN (call de abertura, is_auction=True)
            _ms(10, 0, 0),   # CONTINUOUS BUY vol=5
            _ms(10, 1, 0),   # CONTINUOUS SELL vol=2
            _ms(18, 25, 1),  # CLOSING_CALL_AUCTION com bid > ask legítimo (180220 > 147455)
            _ms(18, 31, 27), # CLOSING_CALL_AUCTION negócio de fechamento vol=28508 (NÃO pode entrar no fluxo contínuo!)
            _ms(18, 35, 0),  # POST_CLOSE
        ], type=pa.int64()),
        "bid": pa.array([162700.0, 162700.0, 162695.0, 180220.0, 180220.0, 162740.0], type=pa.float64()),
        "ask": pa.array([162705.0, 162705.0, 162700.0, 147455.0, 147455.0, 162750.0], type=pa.float64()),
        "last": pa.array([0.0, 162705.0, 162695.0, 0.0, 162750.0, 0.0], type=pa.float64()),
        "volume_real": pa.array([0.0, 5.0, 2.0, 0.0, 28508.0, 0.0], type=pa.float64()),
        "flags": pa.array([1030, 1080, 1112, 1026, 1080, 1028], type=pa.uint32()),
    })
    pq.write_table(table, pq_path, compression="zstd")

    rep = audit_mod.audit_win_ticks_stream(
        pq_path,
        clock_tz="BRT",
        epoch_mode=audit_mod.EPOCH_MODE_MT5_BROKER_BRT,
    )
    _assert_safety_locks(rep)
    assert rep["status"] == "PASS"
    assert rep["corruption"]["corrupted"] is False
    assert rep["metrics"]["crossed_book_continuous_rows"] == 0
    assert rep["metrics"]["crossed_book_auction_rows"] == 2
    assert rep["session_windows"]["by_phase"] == {
        "CLOSING_CALL_AUCTION": 2,
        "CONTINUOUS": 2,
        "POST_CLOSE": 1,
        "PRE_OPEN": 1,
    }
    assert rep["session_windows"]["auction_rows"] == 3  # 1 PRE_OPEN (08:57) + 2 CLOSING_CALL_AUCTION
    assert rep["session_windows"]["closing_call_auction_rows"] == 2
    assert rep["session_windows"]["auction_excluded_from_continuous_flow"] is True

    # Fluxo direcional do pregão contínuo NÃO mistura os 28.508 contratos do leilão de fechamento!
    flow = rep["metrics"]["continuous_directional_flow"]
    assert flow["eligible_trade_rows"] == 2
    assert flow["buy_trades"] == 1
    assert flow["sell_trades"] == 1
    assert flow["buy_volume"] == 5.0
    assert flow["sell_volume"] == 2.0
    assert flow["net_volume_delta"] == 3.0
    assert flow["excluded_auction_rows"] == 3

    # Separação explícita: book cruzado em CONTINUOUS (não leilão) continua sendo QUARANTINE_CORRUPTION (FAIL)
    pq_cont_cross = tmp_path / "win_cont_cross.parquet"
    tbl_cc = pa.table({
        "time_msc": pa.array([_ms(10, 5, 0), _ms(10, 5, 1)], type=pa.int64()),
        "bid": pa.array([162760.0, 162760.0], type=pa.float64()),
        "ask": pa.array([162755.0, 162770.0], type=pa.float64()),  # linha 1 cruzada em CONTINUOUS
        "last": pa.array([162755.0, 162765.0], type=pa.float64()),
        "volume_real": pa.array([1.0, 2.0], type=pa.float64()),
        "flags": pa.array([1026, 1144], type=pa.uint32()),  # linha 2 ambígua (microestrutura)
    })
    pq.write_table(tbl_cc, pq_cont_cross, compression="zstd")
    rep_cc = audit_mod.audit_win_ticks_stream(
        pq_cont_cross,
        clock_tz="BRT",
        epoch_mode=audit_mod.EPOCH_MODE_MT5_BROKER_BRT,
    )
    assert rep_cc["status"] == "FAIL"
    assert rep_cc["metrics"]["crossed_book_continuous_rows"] == 1
    assert rep_cc["metrics"]["crossed_book_auction_rows"] == 0
    assert rep_cc["quarantine_classification"]["QUARANTINE_CORRUPTION"]["rows"] == 1
    assert rep_cc["quarantine_classification"]["QUARANTINE_CORRUPTION"]["triggered"] is True
    assert rep_cc["quarantine_classification"]["QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"]["rows"] == 1
    assert rep_cc["quarantine_classification"]["QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"]["triggered"] is True


def test_d_opening_call_extension_and_pre_post_zero_resets_isolated_without_loosening_continuous_fail_closed(
    tmp_path: Path,
) -> None:
    """Borda B3: (1) 09:00..09:05 BRT flag=6 cruzado sem trade -> OPENING_CALL_AUCTION fora de corrupção;
    (2) 0/0/0/0.0/0 em PRE_OPEN/POST_CLOSE -> SESSION_RESET_EXCLUDED;
    (3) flag=120 permanece em quarentena e qualquer cruzamento/reset em 09:05:01..18:24:59 falha em fail-closed."""
    csv_ok = _write_sample_win_csv(
        tmp_path / "win_edge_ok.csv",
        [
            "2026.12.23\t06:00:01.870\t0\t0\t0\t0.00000000\t0",         # PRE_OPEN reset -> SESSION_RESET_EXCLUDED
            "2026.12.23\t09:01:16.669\t185285\t151605\t\t\t6",            # OPENING_CALL_AUCTION (flag=6, sem trade, vol=0)
            "2026.12.23\t09:03:16.407\t169215\t151605\t\t\t6",            # OPENING_CALL_AUCTION
            "2026.12.23\t09:05:10.000\t\t\t168005\t5.00000000\t56",       # CONTINUOUS BUY
            "2026.12.23\t09:05:11.000\t\t\t168000\t3.00000000\t88",       # CONTINUOUS SELL
            "2026.12.23\t19:30:00.001\t0\t0\t0\t0.00000000\t0",         # POST_CLOSE reset -> SESSION_RESET_EXCLUDED
        ],
    )
    rep_ok = audit_mod.audit_win_ticks_stream(csv_ok, clock_tz="BRT")
    _assert_safety_locks(rep_ok)
    assert rep_ok["status"] == "PASS"
    assert rep_ok["corruption"]["corrupted"] is False
    assert rep_ok["metrics"]["corrupt_rows"] == 0
    assert rep_ok["metrics"]["opening_call_auction_rows"] == 2
    assert rep_ok["metrics"]["session_reset_excluded_rows"] == 2
    assert rep_ok["metrics"]["crossed_book_continuous_rows"] == 0
    assert rep_ok["metrics"]["crossed_book_auction_rows"] == 2
    assert rep_ok["session_windows"]["by_phase"] == {
        "CONTINUOUS": 2,
        "OPENING_CALL_AUCTION": 2,
        "POST_CLOSE": 1,
        "PRE_OPEN": 1,
    }
    assert rep_ok["metrics"]["flag_class_counts"]["SESSION_RESET_EXCLUDED"] == 2
    assert rep_ok["metrics"]["continuous_directional_flow"]["eligible_trade_rows"] == 2
    assert rep_ok["metrics"]["continuous_directional_flow"]["excluded_auction_rows"] == 2

    # 1. flag=120 permanece em QUARANTINE_MICROSTRUCTURE_AMBIGUOUS (FAIL)
    csv_120 = _write_sample_win_csv(
        tmp_path / "win_edge_120.csv",
        [
            "2026.12.23\t09:01:16.669\t185285\t151605\t\t\t6",
            "2026.12.23\t09:10:00.000\t\t\t168005\t2.00000000\t120",
        ],
    )
    rep_120 = audit_mod.audit_win_ticks_stream(csv_120, clock_tz="BRT")
    assert rep_120["status"] == "FAIL"
    assert rep_120["corruption"]["corrupted"] is False
    assert rep_120["quarantine_classification"]["QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"]["rows"] == 1
    assert "AMBIGUOUS_FLAGS_QUARANTINED" in rep_120["failure_reasons"]

    # 2. bid > ask após 09:05:00 BRT (mesmo flag=6 sem trade) -> FAIL-CLOSED (CROSSED_BOOK)
    csv_after_0905 = _write_sample_win_csv(
        tmp_path / "win_cross_after_0905.csv",
        [
            "2026.12.23\t09:05:01.000\t168050\t168000\t\t\t6",
        ],
    )
    rep_after = audit_mod.audit_win_ticks_stream(csv_after_0905, clock_tz="BRT")
    assert rep_after["status"] == "FAIL"
    assert rep_after["corruption"]["corrupted"] is True
    assert "CROSSED_BOOK" in rep_after["failure_reasons"]

    # 3. 09:00..09:05 BRT cruzado COM trade/volume > 0 -> FAIL-CLOSED (CROSSED_BOOK)
    csv_open_trade = _write_sample_win_csv(
        tmp_path / "win_open_cross_with_trade.csv",
        [
            "2026.12.23\t09:01:16.669\t185285\t151605\t168000\t5.0\t62",
        ],
    )
    rep_open_trade = audit_mod.audit_win_ticks_stream(csv_open_trade, clock_tz="BRT")
    assert rep_open_trade["status"] == "FAIL"
    assert "CROSSED_BOOK" in rep_open_trade["failure_reasons"]

    # 4. Reset zerado (0/0/0/0.0/0) DENTRO do pregão contínuo (10:00:00) -> FAIL-CLOSED (NON_POSITIVE_PRICE)
    csv_zero_cont = _write_sample_win_csv(
        tmp_path / "win_zero_in_continuous.csv",
        [
            "2026.12.23\t10:00:00.000\t0\t0\t0\t0.00000000\t0",
        ],
    )
    rep_zero_cont = audit_mod.audit_win_ticks_stream(csv_zero_cont, clock_tz="BRT")
    assert rep_zero_cont["status"] == "FAIL"
    assert "NON_POSITIVE_PRICE" in rep_zero_cont["failure_reasons"]

    # 5. Regressão de timestamp mesmo em 09:00..09:05 -> FAIL-CLOSED (TIMESTAMP_REGRESSION)
    csv_reg = _write_sample_win_csv(
        tmp_path / "win_open_regression.csv",
        [
            "2026.12.23\t09:02:00.000\t185285\t151605\t\t\t6",
            "2026.12.23\t09:01:00.000\t185285\t151605\t\t\t6",
        ],
    )
    rep_reg = audit_mod.audit_win_ticks_stream(csv_reg, clock_tz="BRT")
    assert rep_reg["status"] == "FAIL"
    assert "TIMESTAMP_REGRESSION" in rep_reg["failure_reasons"]


def test_e_patch_f2_f3_f4_f5_f6_f7_fail_closed_and_immutability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regressão F2–F7: bloqueio --max-quarantined-rows>0, bloqueio --symbol WDO imediato,
    paridade Parquet/CSV para SESSION_RESET_EXCLUDED e volume_real/volume, isolamento de
    capture_manifest.json irmão em CSV e imutabilidade do JSON em --report-out com --record-run-ledger."""
    from datetime import datetime, timezone

    env = dict(os.environ)
    env.update({
        "PRUMO_DATA_DIR": str(tmp_path / "prumo_data"),
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "prumo_data"))

    csv_ok = _write_sample_win_csv(
        tmp_path / "win_f2367.csv",
        [
            "2026.12.23\t10:00:00.100\t168000\t168005\t\t\t6",
            "2026.12.23\t10:00:00.200\t\t\t168005\t5.0\t56",
        ],
    )

    # F2: max_quarantined_rows > 0 proibido em API e CLI (impede bypass de flag=120)
    with pytest.raises(ValueError, match="max_quarantined_rows"):
        audit_mod.audit_win_ticks_stream(csv_ok, max_quarantined_rows=10)

    rep_f2_out = tmp_path / "should_not_write_f2.json"
    proc_f2 = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "audit_win_ticks_stream.py"),
            str(csv_ok),
            "--max-quarantined-rows",
            "5",
            "--report-out",
            str(rep_f2_out),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_f2.returncode == 1
    assert "MAX_QUARANTINED_ROWS_NONZERO_FORBIDDEN_FAIL_CLOSED" in json.loads(proc_f2.stdout)["failure_reasons"]
    assert not rep_f2_out.exists()

    # F3: --symbol WDO rejeitado imediatamente antes de auditar ou gravar relatório
    with pytest.raises(ValueError, match="WDO"):
        audit_mod.audit_win_ticks_stream(csv_ok, symbol="WDO")

    rep_wdo_out = tmp_path / "should_not_write_wdo.json"
    proc_wdo = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "audit_win_ticks_stream.py"),
            str(csv_ok),
            "--symbol",
            "WDO",
            "--report-out",
            str(rep_wdo_out),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_wdo.returncode == 1
    wdo_json = json.loads(proc_wdo.stdout)
    assert wdo_json["status"] == "FAIL"
    assert "WDO_CONTRACT_BLOCKED_FAIL_CLOSED" in wdo_json["failure_reasons"]
    assert wdo_json["orders_enabled"] is False
    assert wdo_json["operational_decision"] == "AGUARDAR"
    assert not rep_wdo_out.exists()

    # F4 & F5: Parquet com reset zerado em PRE_OPEN/POST_CLOSE e fallback volume_real=0 -> volume
    def _ms(h: int, m: int, s: int) -> int:
        return int(datetime(2026, 12, 23, h, m, s, tzinfo=timezone.utc).timestamp() * 1000)

    pq_path = tmp_path / "win_f45.parquet"
    pq.write_table(
        pa.table({
            "time_msc": pa.array([_ms(6, 0, 1), _ms(10, 0, 1), _ms(10, 0, 2), _ms(19, 30, 0)], type=pa.int64()),
            "bid": pa.array([0.0, 168000.0, 168000.0, 0.0], type=pa.float64()),
            "ask": pa.array([0.0, 168005.0, 168005.0, 0.0], type=pa.float64()),
            "last": pa.array([0.0, 168005.0, 168000.0, 0.0], type=pa.float64()),
            "volume_real": pa.array([0.0, 0.0, 4.0, 0.0], type=pa.float64()),
            "volume": pa.array([0.0, 7.0, 4.0, 0.0], type=pa.float64()),
            "flags": pa.array([0, 1080, 1112, 0], type=pa.uint32()),
        }),
        pq_path,
        compression="zstd",
    )
    rep_pq = audit_mod.audit_win_ticks_stream(
        pq_path,
        clock_tz="BRT",
        epoch_mode=audit_mod.EPOCH_MODE_MT5_BROKER_BRT,
    )
    assert rep_pq["status"] == "PASS"
    assert rep_pq["metrics"]["session_reset_excluded_rows"] == 2
    assert rep_pq["metrics"]["corrupt_rows"] == 0
    assert rep_pq["metrics"]["continuous_directional_flow"]["buy_volume"] == 7.0
    assert rep_pq["metrics"]["continuous_directional_flow"]["sell_volume"] == 4.0

    # F6: capture_manifest.json irmão com MT5_BROKER_BRT_PACKED_AS_UTC não gera conflito espúrio em CSV <DATE>+<TIME>
    sib_manifest = tmp_path / "capture_manifest.json"
    sib_manifest.write_text(
        json.dumps({"clock_tz": "BRT", "epoch_mode": audit_mod.EPOCH_MODE_MT5_BROKER_BRT}),
        encoding="utf-8",
    )
    rep_sib = audit_mod.audit_win_ticks_stream(csv_ok, clock_tz="BRT")
    assert rep_sib["status"] == "PASS"
    # Já se o usuário passar --clock-manifest explicitamente conflitante, falha fechado
    rep_exp_conflict = audit_mod.audit_win_ticks_stream(csv_ok, clock_tz="BRT", clock_manifest_path=sib_manifest)
    assert rep_exp_conflict["status"] == "FAIL"
    assert "CLOCK_METADATA_CONFLICT" in rep_exp_conflict["failure_reasons"]
    sib_manifest.unlink()

    # F7: --record-run-ledger + --report-out preserva JSON auditado imutável e grava ledger_entry em arquivo lateral
    rep_f7_out = tmp_path / "audit_immutable_f7.json"
    sidecar_f7 = tmp_path / "audit_immutable_f7.ledger_entry.json"
    jsonl_f7 = tmp_path / "prumo_data" / "research_run_ledger.jsonl"
    proc_f7 = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "audit_win_ticks_stream.py"),
            str(csv_ok),
            "--report-out",
            str(rep_f7_out),
            "--record-run-ledger",
            "--run-ledger-jsonl",
            str(jsonl_f7),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_f7.returncode == 0, proc_f7.stderr
    stdout_f7 = json.loads(proc_f7.stdout)
    disk_f7 = json.loads(rep_f7_out.read_text(encoding="utf-8"))
    sidecar_data = json.loads(sidecar_f7.read_text(encoding="utf-8"))
    assert "run_ledger_entry" in stdout_f7
    assert "run_ledger_entry" not in disk_f7
    assert sidecar_data["manifest_sha256"] == disk_f7["manifest_sha256"]
    assert sidecar_data["execution_status"] == "EXECUTED"
    val_disk = audit_mod.research_ledger.validate_win_tick_audit_manifest(audit_report_path=rep_f7_out)
    assert val_disk["manifest_intact"] is True
    assert val_disk["audit_passed"] is True



