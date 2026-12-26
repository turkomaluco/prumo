"""Testes unitários de tools/build_win_m1_from_ticks_stream.py.

Cobre:
(a) Paridade 100% de OHLCV M1 com/sem `flag=1026` cruzado transitório (`bid > ask` stale quote
    do COPY_TICKS_ALL), mantendo quarentena L1 separada (`QUARANTINE_CORRUPTION` vs.
    `QUARANTINE_MICROSTRUCTURE_AMBIGUOUS`) e sem duplo offset UTC->BRT.
(b) Bloqueio estrito de `CLOSING_CALL_AUCTION` (pós-18:25 BRT), `PRE_OPEN` e `POST_CLOSE` na
    barra contínua M1, com registro exato das contagens de ticks excluídos no manifesto.
(c) Falha fail-closed em arquivo corrompido, divergência de SHA-256, manifesto de auditoria
    adulterado, conflito/ausência de relógio, contrato WDO e violação das travas permanentes
    (`orders_enabled=false`, `fail_closed=true`, `AGUARDAR`, `seed=42`).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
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

import audit_win_ticks_stream as tick_audit  # noqa: E402
import build_win_m1_from_ticks_stream as m1_mod  # noqa: E402
from prumo_engine import research_ledger  # noqa: E402


def _ms_brt_packed(h: int, m: int, s: int, ms: int = 0) -> int:
    return int(datetime(2026, 12, 15, h, m, s, ms * 1000, tzinfo=timezone.utc).timestamp() * 1000)


def _assert_locks(manifest: dict) -> None:
    assert manifest["seed"] == 42
    assert manifest["orders_enabled"] is False
    assert manifest["entry_permitted"] is False
    assert manifest["fail_closed"] is True
    assert manifest["operational_decision"] == "AGUARDAR"
    assert manifest["governance"]["wdo_costs_validated"] is False


# ---------------------------------------------------------------------------
# (a) PARIDADE DE OHLCV M1 COM/SEM flag=1026 CRUZADO TRANSITÓRIO + QUARENTENA L1
# ---------------------------------------------------------------------------

def test_a_m1_ohlcv_parity_with_and_without_transient_crossed_flag_1026(tmp_path: Path) -> None:
    # Base limpa: 4 negócios contínuos em 2 minutos (18:01 e 18:02 BRT) + quotes limpas
    clean_pq = tmp_path / "ticks_clean.parquet"
    tbl_clean = pa.table({
        "time_msc": pa.array([
            _ms_brt_packed(18, 1, 10, 0),
            _ms_brt_packed(18, 1, 10, 50),
            _ms_brt_packed(18, 1, 20, 0),
            _ms_brt_packed(18, 1, 50, 0),
            _ms_brt_packed(18, 2, 5, 0),
        ], type=pa.int64()),
        "bid": pa.array([162750.0, 162755.0, 162755.0, 162745.0, 162760.0], type=pa.float64()),
        "ask": pa.array([162755.0, 162760.0, 162760.0, 162750.0, 162765.0], type=pa.float64()),
        "last": pa.array([162755.0, 0.0, 162760.0, 162745.0, 162765.0], type=pa.float64()),
        "volume_real": pa.array([5.0, 0.0, 10.0, 3.0, 8.0], type=pa.float64()),
        "flags": pa.array([1080, 1026, 1080, 1112, 1080], type=pa.uint32()),
    })
    pq.write_table(tbl_clean, clean_pq, compression="zstd")

    # Mesmo fluxo de trades, mas injetando quotes assíncronas flag=1026 cruzadas (bid > ask) resolvidas por 1028
    crossed_pq = tmp_path / "ticks_with_stale_1026.parquet"
    tbl_crossed = pa.table({
        "time_msc": pa.array([
            _ms_brt_packed(18, 1, 10, 0),
            _ms_brt_packed(18, 1, 10, 50),  # flag=1026 stale quote: bid=162760 > ask=162755!
            _ms_brt_packed(18, 1, 10, 50),  # flag=1028 ask alcança: bid=162760, ask=162765
            _ms_brt_packed(18, 1, 20, 0),
            _ms_brt_packed(18, 1, 35, 10),  # outro flag=1026 stale quote: bid=162780 > ask=162760!
            _ms_brt_packed(18, 1, 35, 15),  # flag=1028 resolve
            _ms_brt_packed(18, 1, 50, 0),
            _ms_brt_packed(18, 2, 5, 0),
        ], type=pa.int64()),
        "bid": pa.array([162750.0, 162760.0, 162760.0, 162755.0, 162780.0, 162780.0, 162745.0, 162760.0], type=pa.float64()),
        "ask": pa.array([162755.0, 162755.0, 162765.0, 162760.0, 162760.0, 162785.0, 162750.0, 162765.0], type=pa.float64()),
        "last": pa.array([162755.0, 162755.0, 162755.0, 162760.0, 162760.0, 162760.0, 162745.0, 162765.0], type=pa.float64()),
        "volume_real": pa.array([5.0, 5.0, 5.0, 10.0, 10.0, 10.0, 3.0, 8.0], type=pa.float64()),
        "flags": pa.array([1080, 1026, 1028, 1080, 1026, 1028, 1112, 1080], type=pa.uint32()),
    })
    pq.write_table(tbl_crossed, crossed_pq, compression="zstd")

    out_clean = tmp_path / "m1_clean.parquet"
    out_crossed = tmp_path / "m1_crossed.parquet"
    man_clean = m1_mod.build_win_m1_from_ticks_stream(
        clean_pq,
        output_parquet_path=out_clean,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
    )
    man_crossed = m1_mod.build_win_m1_from_ticks_stream(
        crossed_pq,
        output_parquet_path=out_crossed,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
    )

    _assert_locks(man_clean)
    _assert_locks(man_crossed)
    assert man_clean["status"] == "PASS"
    assert man_crossed["status"] == "PASS"

    # Paridade 100% exata das barras M1 OHLCV (open, high, low, close, volume, trade_count e timestamp sem duplo offset)
    assert man_clean["output"]["m1_series_sha256"] == man_crossed["output"]["m1_series_sha256"]
    assert man_clean["output"]["bars_count"] == man_crossed["output"]["bars_count"] == 2
    assert man_clean["output"]["first_bar_brt"] == "2026-12-15T18:01:00-03:00"
    assert man_clean["output"]["last_bar_brt"] == "2026-12-15T18:02:00-03:00"

    t_clean = pq.read_table(out_clean).to_pydict()
    t_crossed = pq.read_table(out_crossed).to_pydict()
    assert t_clean == t_crossed
    assert t_clean["open"] == [162755.0, 162765.0]
    assert t_clean["high"] == [162760.0, 162765.0]
    assert t_clean["low"] == [162745.0, 162765.0]
    assert t_clean["close"] == [162745.0, 162765.0]
    assert t_clean["volume"] == [18.0, 8.0]
    assert t_clean["trade_count"] == [3, 1]

    # Quarentena L1 continua sinalizando os 2 stale quotes cruzados separadamente do OHLCV M1
    q_ex = man_crossed["exclusions_and_quarantine"]
    assert q_ex["ignored_quote_only_rows"] == 4
    assert q_ex["ignored_quote_only_crossed_bbo_rows"] == 2
    assert q_ex["l1_quarantine"]["QUARANTINE_CORRUPTION"]["crossed_quote_only_rows"] == 2
    assert q_ex["l1_quarantine"]["QUARANTINE_CORRUPTION"]["l1_spread_ofi_quarantined"] is True
    assert list(tmp_path.rglob("*.tmp")) == []


# ---------------------------------------------------------------------------
# (b) BLOQUEIO DE CLOSING_CALL_AUCTION NA BARRA CONTÍNUA M1
# ---------------------------------------------------------------------------

def test_b_closing_call_auction_pre_open_and_post_close_excluded_from_continuous_m1(tmp_path: Path) -> None:
    pq_path = tmp_path / "ticks_with_closing_call.parquet"
    tbl = pa.table({
        "time_msc": pa.array([
            _ms_brt_packed(8, 58, 0),    # PRE_OPEN (deve ser excluído)
            _ms_brt_packed(18, 24, 10),  # CONTINUOUS BUY 162700 vol=4
            _ms_brt_packed(18, 24, 59),  # CONTINUOUS SELL 162735 vol=6
            _ms_brt_packed(18, 25, 0),   # CLOSING_CALL_AUCTION bid > ask (deve ser excluído)
            _ms_brt_packed(18, 31, 27),  # CLOSING_CALL_AUCTION print 28508 contratos (NÃO pode entrar em M1!)
            _ms_brt_packed(18, 35, 0),   # POST_CLOSE (deve ser excluído)
        ], type=pa.int64()),
        "bid": pa.array([162600.0, 162695.0, 162730.0, 180220.0, 180220.0, 162740.0], type=pa.float64()),
        "ask": pa.array([162605.0, 162700.0, 162735.0, 147455.0, 147455.0, 162750.0], type=pa.float64()),
        "last": pa.array([162605.0, 162700.0, 162735.0, 162735.0, 162750.0, 162750.0], type=pa.float64()),
        "volume_real": pa.array([10.0, 4.0, 6.0, 4.0, 28508.0, 5.0], type=pa.float64()),
        "flags": pa.array([1080, 1080, 1112, 1026, 1080, 1080], type=pa.uint32()),
    })
    pq.write_table(tbl, pq_path, compression="zstd")

    out_pq = tmp_path / "m1_cont_only.parquet"
    out_man = tmp_path / "m1_manifest.json"
    manifest = m1_mod.build_win_m1_from_ticks_stream(
        pq_path,
        output_parquet_path=out_pq,
        manifest_out_path=out_man,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
    )

    _assert_locks(manifest)
    assert manifest["status"] == "PASS"
    assert manifest["output"]["bars_count"] == 1
    assert manifest["output"]["first_bar_brt"] == "2026-12-15T18:24:00-03:00"
    assert manifest["output"]["last_bar_brt"] == "2026-12-15T18:24:00-03:00"

    bars = pq.read_table(out_pq).to_pydict()
    assert bars["timestamp_brt"] == ["2026-12-15T18:24:00-03:00"]
    assert bars["session_phase"] == ["CONTINUOUS"]
    assert bars["open"] == [162700.0]
    assert bars["high"] == [162735.0]
    assert bars["low"] == [162700.0]
    assert bars["close"] == [162735.0]
    assert bars["volume"] == [10.0]  # 4 + 6; os 28.508 contratos de 18:31:27 foram estritamente bloqueados!
    assert bars["trade_count"] == [2]

    ex = manifest["exclusions_and_quarantine"]
    assert ex["included_continuous_trade_rows"] == 2
    assert ex["excluded_pre_open_rows"] == 1
    assert ex["excluded_closing_call_auction_rows"] == 2
    assert ex["excluded_post_close_rows"] == 1
    assert ex["l1_quarantine"]["QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"]["auction_rows_excluded"] == 2
    assert ex["l1_quarantine"]["QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"]["auction_crossed_bbo_rows"] == 2
    assert out_man.is_file()
    assert len(manifest["manifest_sha256"]) == 64


# ---------------------------------------------------------------------------
# (c) FAIL-CLOSED EM ARQUIVO/HASH CORROMPIDO, CONFLITO DE RELÓGIO, WDO E TRAVAS
# ---------------------------------------------------------------------------

def test_c_fail_closed_on_corrupt_file_hash_mismatch_tampered_manifest_clock_and_wdo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Parquet corrompido -> FAIL e nenhum Parquet M1 gravado
    bad_pq = tmp_path / "corrupt.parquet"
    bad_pq.write_bytes(b"PAR1_CORRUPT_TRUNCATED")
    out_bad = tmp_path / "should_not_exist.parquet"
    rep_bad = m1_mod.build_win_m1_from_ticks_stream(
        bad_pq,
        output_parquet_path=out_bad,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
    )
    _assert_locks(rep_bad)
    assert rep_bad["status"] == "FAIL"
    assert "CORRUPT_PARQUET" in rep_bad["failure_reasons"]
    assert not out_bad.exists()

    # 2. Arquivo válido com expected_sha256 divergente -> FAIL
    good_pq = tmp_path / "good.parquet"
    pq.write_table(
        pa.table({
            "time_msc": pa.array([_ms_brt_packed(10, 0, 0)], type=pa.int64()),
            "bid": pa.array([162700.0], type=pa.float64()),
            "ask": pa.array([162705.0], type=pa.float64()),
            "last": pa.array([162705.0], type=pa.float64()),
            "volume_real": pa.array([5.0], type=pa.float64()),
            "flags": pa.array([1080], type=pa.uint32()),
        }),
        good_pq,
        compression="zstd",
    )
    rep_hash = m1_mod.build_win_m1_from_ticks_stream(
        good_pq,
        output_parquet_path=out_bad,
        expected_sha256="0" * 64,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
    )
    assert rep_hash["status"] == "FAIL"
    assert "SHA256_MISMATCH" in rep_hash["failure_reasons"]
    assert not out_bad.exists()

    # 3. Relatório de auditoria de ticks adulterado (manifest_sha256 divergente) -> FAIL
    audit_rep = tick_audit.audit_win_ticks_stream(
        good_pq,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
    )
    assert audit_rep["status"] == "PASS"
    tampered_audit = copy.deepcopy(audit_rep)
    tampered_audit["quarantine_ratio"] = 0.25  # adultera sem recalcular manifest_sha256
    rep_tamp = m1_mod.build_win_m1_from_ticks_stream(
        good_pq,
        output_parquet_path=out_bad,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
        tick_audit_report=tampered_audit,
    )
    assert rep_tamp["status"] == "FAIL"
    assert "TICK_AUDIT_MANIFEST_INVALID" in rep_tamp["failure_reasons"]
    assert not out_bad.exists()

    # 4. Vínculo íntegro com manifest_sha256 + compatibilidade com research_run_ledger
    monkeypatch.setenv("PRUMO_DATA_DIR", str(tmp_path / "prumo_data"))
    rep_ok_linked = m1_mod.build_win_m1_from_ticks_stream(
        good_pq,
        output_parquet_path=tmp_path / "ok_m1.parquet",
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
        tick_audit_report=audit_rep,
    )
    assert rep_ok_linked["status"] == "PASS"
    assert rep_ok_linked["input"]["tick_audit_manifest_sha256"] == audit_rep["manifest_sha256"]
    run_entry = research_ledger.record_win_tick_run(
        symbol="WIN",
        broker="inter",
        seed=42,
        audit_report=audit_rep,
        params={"m1_series_sha256": rep_ok_linked["output"]["m1_series_sha256"]},
    )
    assert run_entry["execution_status"] == "EXECUTED"
    assert run_entry["manifest_sha256"] == audit_rep["manifest_sha256"]
    assert run_entry["decision"] == "AGUARDAR"
    assert run_entry["orders_enabled"] is False

    # 5. Conflito/ausência de relógio -> FAIL
    rep_no_clk = m1_mod.build_win_m1_from_ticks_stream(good_pq, output_parquet_path=out_bad)
    assert rep_no_clk["status"] == "FAIL"
    assert "CLOCK_METADATA_MISSING" in rep_no_clk["failure_reasons"]

    # 6. Preço fora da grade de 5 pts -> FAIL
    off_tick_pq = tmp_path / "off_tick.parquet"
    pq.write_table(
        pa.table({
            "time_msc": pa.array([_ms_brt_packed(10, 0, 0)], type=pa.int64()),
            "last": pa.array([162702.0], type=pa.float64()),  # fora da grade de 5 pts!
            "volume_real": pa.array([5.0], type=pa.float64()),
            "flags": pa.array([1080], type=pa.uint32()),
        }),
        off_tick_pq,
        compression="zstd",
    )
    rep_off = m1_mod.build_win_m1_from_ticks_stream(
        off_tick_pq,
        output_parquet_path=out_bad,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
    )
    assert rep_off["status"] == "FAIL"
    assert "OFF_TICK_GRID" in rep_off["failure_reasons"]
    assert not out_bad.exists()

    # 7. Contrato WDO bloqueado fail-closed
    with pytest.raises(ValueError, match="WDO"):
        m1_mod.build_win_m1_from_ticks_stream(
            good_pq,
            symbol="WDO",
            clock_tz="BRT",
            epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
        )

    # 8. CLI retorna exit code 1 em arquivo corrompido
    env = dict(os.environ)
    env.update({
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    proc = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "build_win_m1_from_ticks_stream.py"),
            str(bad_pq),
            "--clock-tz",
            "BRT",
            "--epoch-mode",
            tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["status"] == "FAIL"


@pytest.mark.parametrize(
    ("env_key", "bad_val"),
    [
        ("PRUMO_ORDERS_ENABLED", "true"),
        ("PRUMO_FAIL_CLOSED", "false"),
        ("PRUMO_SEED", "99"),
    ],
)
def test_c2_runtime_safety_lock_violations_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env_key: str, bad_val: str
) -> None:
    pq_path = tmp_path / "dummy.parquet"
    pq_path.write_bytes(b"")
    monkeypatch.setenv(env_key, bad_val)
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        m1_mod.build_win_m1_from_ticks_stream(pq_path)


def test_d_opening_call_extension_and_session_resets_excluded_while_preserving_fail_closed(tmp_path: Path) -> None:
    csv_path = tmp_path / "wing27_edges.csv"
    csv_path.write_text(
        "\n".join([
            "<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>",
            "2026.12.23\t06:00:01.870\t0\t0\t0\t0.0\t0",
            "2026.12.23\t09:01:14.000\t184970\t151340\t\t\t6",
            "2026.12.23\t09:05:10.000\t162700\t162705\t162705\t5\t56",
            "2026.12.23\t09:05:20.000\t162705\t162710\t162705\t3\t120",
            "2026.12.23\t18:25:01.000\t180000\t150000\t162750\t200\t56",
            "2026.12.23\t19:30:00.001\t0\t0\t0\t0.0\t0",
        ]) + "\n",
        encoding="utf-8",
    )
    out_pq = tmp_path / "m1_edges.parquet"
    manifest = m1_mod.build_win_m1_from_ticks_stream(
        csv_path,
        output_parquet_path=out_pq,
        clock_tz="BRT",
    )
    _assert_locks(manifest)
    assert manifest["status"] == "PASS"
    assert manifest["output"]["bars_count"] == 1
    ex = manifest["exclusions_and_quarantine"]
    assert ex["excluded_opening_call_auction_rows"] == 1
    assert ex["excluded_closing_call_auction_rows"] == 1
    assert ex["excluded_session_reset_rows"] == 2
    assert ex["excluded_pre_open_rows"] == 1
    assert ex["excluded_post_close_rows"] == 1
    assert ex["l1_quarantine"]["QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"]["ambiguous_flag_rows"] == 1
    assert ex["l1_quarantine"]["QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"]["reasons"] == {"BOTH_BUY_AND_SELL": 1}

    # Reset zerado dentro do pregão contínuo continua bloqueando em fail-closed
    bad_reset = tmp_path / "bad_cont_reset.csv"
    bad_reset.write_text(
        "\n".join([
            "<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>",
            "2026.12.23\t10:00:00.000\t0\t0\t0\t0.0\t0",
        ]) + "\n",
        encoding="utf-8",
    )
    rep_bad = m1_mod.build_win_m1_from_ticks_stream(bad_reset, clock_tz="BRT")
    assert rep_bad["status"] == "FAIL"
    assert "CORRUPT_FLAGS" in rep_bad["failure_reasons"]


def test_e_patch_f4_f5_f7_parquet_reset_volume_fallback_and_immutable_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regressão F4/F5/F7 no construtor M1: paridade Parquet/CSV para reset zerado em PRE_OPEN/POST_CLOSE,
    fallback volume_real=0 -> volume e imutabilidade do --manifest-out com --record-run-ledger."""
    data_dir = tmp_path / "prumo_data"
    monkeypatch.setenv("PRUMO_DATA_DIR", str(data_dir))
    pq_path = tmp_path / "ticks_f457.parquet"
    pq.write_table(
        pa.table({
            "time_msc": pa.array([
                _ms_brt_packed(6, 0, 1),    # PRE_OPEN reset zerado -> SESSION_RESET_EXCLUDED
                _ms_brt_packed(10, 0, 10),  # volume_real=0 -> fallback volume=9
                _ms_brt_packed(10, 0, 40),  # volume_real=4 -> usa 4
                _ms_brt_packed(19, 30, 0),  # POST_CLOSE reset zerado -> SESSION_RESET_EXCLUDED
            ], type=pa.int64()),
            "bid": pa.array([0.0, 162700.0, 162705.0, 0.0], type=pa.float64()),
            "ask": pa.array([0.0, 162705.0, 162710.0, 0.0], type=pa.float64()),
            "last": pa.array([0.0, 162705.0, 162710.0, 0.0], type=pa.float64()),
            "volume_real": pa.array([0.0, 0.0, 4.0, 0.0], type=pa.float64()),
            "volume": pa.array([0.0, 9.0, 4.0, 0.0], type=pa.float64()),
            "flags": pa.array([0, 1080, 1112, 0], type=pa.uint32()),
        }),
        pq_path,
        compression="zstd",
    )

    audit_path = tmp_path / "audit_f457.json"
    audit_rep = tick_audit.audit_win_ticks_stream(
        pq_path,
        report_path=audit_path,
        clock_tz="BRT",
        epoch_mode=tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
    )
    assert audit_rep["status"] == "PASS"

    m1_pq = tmp_path / "m1_f457.parquet"
    m1_man = tmp_path / "m1_f457_manifest.json"
    sidecar = tmp_path / "m1_f457_manifest.ledger_entry.json"
    jsonl_path = data_dir / "research_run_ledger.jsonl"

    env = dict(os.environ)
    env.update({
        "PRUMO_DATA_DIR": str(data_dir),
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    proc = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "build_win_m1_from_ticks_stream.py"),
            str(pq_path),
            "--output-parquet",
            str(m1_pq),
            "--manifest-out",
            str(m1_man),
            "--clock-tz",
            "BRT",
            "--epoch-mode",
            tick_audit.EPOCH_MODE_MT5_BROKER_BRT,
            "--tick-audit-report",
            str(audit_path),
            "--record-run-ledger",
            "--run-ledger-jsonl",
            str(jsonl_path),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    stdout_obj = json.loads(proc.stdout)
    disk_obj = json.loads(m1_man.read_text(encoding="utf-8"))
    sidecar_obj = json.loads(sidecar.read_text(encoding="utf-8"))

    # F4 & F5 verificados nas barras e no manifesto
    bars = pq.read_table(m1_pq).to_pydict()
    assert bars["volume"] == [13.0]
    assert disk_obj["exclusions_and_quarantine"]["excluded_session_reset_rows"] == 2

    # F7: arquivo --manifest-out imutável (sem run_ledger_entry), sidecar gravado e compatível com validate_win_m1_manifest
    assert "run_ledger_entry" in stdout_obj
    assert "run_ledger_entry" not in disk_obj
    assert sidecar_obj["m1_manifest_sha256"] == disk_obj["manifest_sha256"]
    assert sidecar_obj["execution_status"] == "EXECUTED"
    val = research_ledger.validate_win_m1_manifest(m1_manifest_path=m1_man)
    assert val["manifest_intact"] is True
    assert val["m1_passed"] is True

