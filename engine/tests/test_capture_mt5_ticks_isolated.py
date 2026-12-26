"""Testes unitários do coletor isolado somente-leitura tools/capture_mt5_ticks_isolated.py.

Cobre:
1. Modo --dry-run (Python + CLI real sem conectar ao MT5 nem gravar arquivos).
2. Bloqueio fail-closed de Holdout/Embargo (2026-11-19..2026-12-16 e 2026-01-07..2026-03-13),
   adulteração de boundary_sha256 e datas retroativas.
3. Escrita atômica Parquet ZSTD particionada por pregão (America/Sao_Paulo), manifesto SHA-256,
   classificação de duplicatas (rows_dropped=0) e zero resíduos .tmp em falha mid-write.
4. Detecção explícita de ausência de Bid/Ask (trade-only FLAGS=56 -> MissingBBOError fail-closed).
5. Guarda AST estática anti-roteamento de ordens e clamp de batch_size para Celeron 6305 / 8 GB RAM.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
ENGINE_DIR = REPO_ROOT / "engine"
for _p in (TOOLS_DIR, ENGINE_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import capture_mt5_ticks_isolated as cap  # noqa: E402
from prumo_engine import b3_calendar, holdout_guard  # noqa: E402

ANCHORED_VALID_B3_SESSION = date(2026, 12, 21)


def _next_safe_b3_session_date(anchor_brt: date | None = None) -> date:
    """Resolve deterministicamente o próximo pregão válido B3 (>= anchor_brt) fora de Holdout/Embargo."""
    cur = anchor_brt or datetime.now(cap.BRT).date()
    for _ in range(400):
        cand = b3_calendar.next_b3_business_day(cur)
        try:
            cap.validate_capture_session_date(cand, reference_today_brt=cur)
            return cand
        except cap.TickCaptureBlockedDateError:
            cur = cand + timedelta(days=1)
    raise AssertionError("Nenhum pregão B3 válido encontrado fora de Holdout/Embargo.")


def _make_sample_bbo_ticks(day_iso: str = "2026-12-21") -> list[dict[str, Any]]:
    """Cria lote determinístico com Bid/Ask reais + duplicata consecutiva + evento distinto no mesmo ms."""
    base_dt = datetime.fromisoformat(f"{day_iso}T10:00:00.100-03:00").astimezone(timezone.utc)
    ms0 = int(base_dt.timestamp() * 1000)
    return [
        {"time_msc": ms0, "bid": 168000.0, "ask": 168005.0, "last": 168005.0, "volume": 5.0, "flags": 62},
        {"time_msc": ms0, "bid": 168000.0, "ask": 168005.0, "last": 168005.0, "volume": 5.0, "flags": 62},
        {"time_msc": ms0, "bid": 168000.0, "ask": 168010.0, "last": 168005.0, "volume": 2.0, "flags": 62},
        {"time_msc": ms0 + 250, "bid": 168005.0, "ask": 168010.0, "last": 168010.0, "volume": 10.0, "flags": 62},
    ]


# ---------------------------------------------------------------------------
# 1. MODO --dry-run (PYTHON E CLI SEM MT5)
# ---------------------------------------------------------------------------

def test_01_dry_run_mode_validates_without_mt5_or_disk_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "out_dry"
    anchored_day = ANCHORED_VALID_B3_SESSION
    assert b3_calendar.is_b3_business_day(anchored_day) is True

    # Referência temporal ancorada deterministicamente no pregão B3 válido (2026-12-21)
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            base = datetime(2026, 12, 21, 10, 30, 0, tzinfo=cap.BRT)
            return base.astimezone(tz) if tz is not None else base.replace(tzinfo=None)

    monkeypatch.setattr(cap, "datetime", _FixedDatetime)

    res = cap.run_capture_cli(
        symbol="WING27",
        session_date=anchored_day.isoformat(),
        output_dir=out_dir,
        dry_run=True,
        batch_size=10_000,
    )
    assert res["mode"] == "DRY_RUN"
    assert res["session_date_brt"] == anchored_day.isoformat()
    assert res["reference_today_brt"] == anchored_day.isoformat()
    assert res["mt5_connected"] is False
    assert res["files_written"] == 0
    assert res["orders_enabled"] is False
    assert res["entry_permitted"] is False
    assert res["fail_closed"] is True
    assert res["operational_decision"] == "AGUARDAR"
    assert res["seed"] == 42
    assert not out_dir.exists()

    # Execução real da CLI em subprocesso com --dry-run usando pregão B3 válido calculado relativamente ao relógio BRT atual
    cli_session_day = _next_safe_b3_session_date()
    assert b3_calendar.is_b3_business_day(cli_session_day) is True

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
            str(TOOLS_DIR / "capture_mt5_ticks_isolated.py"),
            "--symbol",
            "WING27",
            "--session-date",
            cli_session_day.isoformat(),
            "--output-dir",
            str(out_dir),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["mode"] == "DRY_RUN"
    assert payload["session_date_brt"] == cli_session_day.isoformat()
    assert payload["orders_enabled"] is False
    assert payload["entry_permitted"] is False
    assert payload["fail_closed"] is True
    assert payload["operational_decision"] == "AGUARDAR"
    assert payload["seed"] == 42
    assert payload["mt5_connected"] is False


def test_01b_calendar_valid_session_holiday_weekend_and_out_of_window_rejection(tmp_path: Path) -> None:
    # Pregão B3 válido (segunda-feira útil) vs feriados B3 (véspera/Natal) e fim de semana
    assert b3_calendar.is_b3_business_day(date(2026, 12, 21)) is True
    assert b3_calendar.is_b3_business_day(date(2026, 12, 24)) is False  # Véspera de Natal (sem pregão B3)
    assert b3_calendar.is_b3_business_day(date(2026, 12, 25)) is False  # Natal
    assert b3_calendar.is_b3_business_day(date(2026, 12, 26)) is False  # Sábado
    assert b3_calendar.is_b3_business_day(date(2026, 12, 27)) is False  # Domingo
    assert _next_safe_b3_session_date(date(2026, 12, 24)) == date(2026, 12, 28)

    # Rejeição fail-closed de data fora da janela (retroativa) na CLI real
    past_day = (datetime.now(cap.BRT).date() - timedelta(days=3)).isoformat()
    env = dict(os.environ)
    env.update({
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    proc_past = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "capture_mt5_ticks_isolated.py"),
            "--symbol",
            "WING27",
            "--session-date",
            past_day,
            "--output-dir",
            str(tmp_path / "out_past"),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_past.returncode != 0
    assert "BLOQUEADO" in proc_past.stderr


# ---------------------------------------------------------------------------
# 2. BLOQUEIO FAIL-CLOSED DE HOLDOUT, EMBARGO, BOUNDARY SHA-256 E RETROATIVAS
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "blocked_day",
    [
        "2026-01-15",  # HOLDOUT_DEFAULT
        "2026-11-19",  # início EMBARGO_EXPANDED
        "2026-11-23",  # fim EMBARGO_EXPANDED
        "2026-11-24",  # início HOLDOUT_EXPANDED
        "2026-12-16",  # fim HOLDOUT_EXPANDED
    ],
)
def test_02_holdout_and_embargo_dates_blocked_fail_closed(tmp_path: Path, blocked_day: str) -> None:
    with pytest.raises(cap.TickCaptureBlockedDateError, match="BLOQUEADO"):
        cap.run_capture_cli(
            symbol="WING27",
            session_date=blocked_day,
            output_dir=tmp_path / "out_ho",
            dry_run=True,
            reference_today_brt=date(2026, 1, 1),
        )


def test_02b_retroactive_date_and_tampered_boundary_sha256_blocked(tmp_path: Path) -> None:
    # Data retroativa (< reference_today_brt) -> bloqueada em fail-closed
    with pytest.raises(cap.TickCaptureBlockedDateError, match="data retroativa"):
        cap.validate_capture_session_date("2026-12-18", reference_today_brt=date(2026, 12, 21))

    # Adulteração em cópia temporária de holdout_policy.yaml -> bloqueia por boundary_sha256
    real_policy = REPO_ROOT / "governance" / "policies" / "holdout_policy.yaml"
    tampered = tmp_path / "holdout_policy_tampered.yaml"
    tampered.write_text(real_policy.read_text(encoding="utf-8").replace("2026-12-16", "2026-12-01"), encoding="utf-8")
    with pytest.raises(holdout_guard.HoldoutAccessError, match="boundary_sha256"):
        cap.validate_capture_session_date(
            "2026-12-21",
            reference_today_brt=date(2026, 12, 21),
            policy_path=tampered,
        )


# ---------------------------------------------------------------------------
# 3. ESCRITA ATÔMICA PARQUET ZSTD, MANIFESTO SHA-256 E ZERO RESÍDUO .tmp
# ---------------------------------------------------------------------------

def test_03_atomic_parquet_write_manifest_sha256_and_cleanup_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "capture_ok"
    ticks = _make_sample_bbo_ticks("2026-12-21")

    manifest = cap.write_ticks_partitioned_atomic(
        ticks,
        output_dir=out_dir,
        symbol="WING27",
        session_date="2026-12-21",
        batch_size=100,
        require_bbo=True,
        reference_today_brt=date(2026, 12, 21),
    )
    assert manifest["record_count"] == 4
    assert manifest["rows_dropped"] == 0
    assert manifest["orders_enabled"] is False
    assert manifest["operational_decision"] == "AGUARDAR"
    assert manifest["bbo_audit"]["bbo_present"] is True
    assert manifest["bbo_audit"]["diagnosis"] == "BBO_PRESENT"
    assert manifest["duplicate_classification"] == {
        "UNIQUE_MS": 2,
        "EXACT_CONSECUTIVE_DUPLICATE": 1,
        "SAME_MS_DISTINCT_EVENT": 1,
    }
    assert list(out_dir.rglob("*.tmp")) == []

    # Verifica arquivo Parquet particionado por pregão BRT e SHA-256 real
    part_path = out_dir / "WING27" / "date=2026-12-21" / "data.parquet"
    assert part_path.is_file()
    actual_sha = hashlib.sha256(part_path.read_bytes()).hexdigest()
    assert manifest["partitions"][0]["sha256"] == actual_sha
    table = pq.read_table(part_path)
    assert table.num_rows == 4
    assert table.column("spread_pts").to_pylist() == [5.0, 5.0, 10.0, 5.0]
    assert table.column("session_date_brt").to_pylist() == ["2026-12-21"] * 4

    # Simula falha no meio da gravação -> zero .parquet final e zero .tmp residual
    out_fail = tmp_path / "capture_fail"
    real_writer_cls = cap.pq.ParquetWriter

    class _ExplodingWriter:
        def __init__(self, path: Path, *args: Any, **kwargs: Any) -> None:
            self._inner = real_writer_cls(path, *args, **kwargs)

        def write_table(self, table: Any) -> None:
            raise OSError("Simulated disk failure mid-write")

        def close(self) -> None:
            self._inner.close()

    monkeypatch.setattr(cap.pq, "ParquetWriter", _ExplodingWriter)
    with pytest.raises(OSError, match="Simulated disk failure"):
        cap.write_ticks_partitioned_atomic(
            ticks,
            output_dir=out_fail,
            symbol="WING27",
            session_date="2026-12-21",
            batch_size=100,
            require_bbo=True,
            reference_today_brt=date(2026, 12, 21),
        )
    assert list(out_fail.rglob("*.parquet")) == []
    assert list(out_fail.rglob("*.tmp")) == []


# ---------------------------------------------------------------------------
# 4. DETECÇÃO EXPLÍCITA DE AUSÊNCIA DE BID/ASK (TRADE-ONLY FLAGS=56)
# ---------------------------------------------------------------------------

def test_04_missing_bid_ask_trade_only_detected_and_rejected_fail_closed(tmp_path: Path) -> None:
    base_dt = datetime.fromisoformat("2026-12-21T10:00:00.100-03:00").astimezone(timezone.utc)
    ms0 = int(base_dt.timestamp() * 1000)
    trade_only_ticks = [
        {"time_msc": ms0, "bid": 0.0, "ask": 0.0, "last": 168005.0, "volume": 5.0, "flags": 56},
        {"time_msc": ms0 + 100, "bid": None, "ask": None, "last": 168010.0, "volume": 3.0, "flags": 56},
    ]

    diag = cap.assess_bbo_presence(trade_only_ticks)
    assert diag["bbo_present"] is False
    assert diag["has_bid_count"] == 0
    assert diag["has_ask_count"] == 0
    assert diag["diagnosis"] == "BBO_MISSING_TRADE_ONLY"

    out_dir = tmp_path / "capture_no_bbo"
    with pytest.raises(cap.MissingBBOError, match="BBO_MISSING_TRADE_ONLY"):
        cap.write_ticks_partitioned_atomic(
            trade_only_ticks,
            output_dir=out_dir,
            symbol="WING27",
            session_date="2026-12-21",
            batch_size=100,
            require_bbo=True,
            reference_today_brt=date(2026, 12, 21),
        )
    # Fail-closed: nenhum arquivo parcial ou .tmp deixado para trás
    assert list(out_dir.rglob("*.parquet")) == []
    assert list(out_dir.rglob("*.tmp")) == []


# ---------------------------------------------------------------------------
# 5. GUARDA AST ANTI-ROTEAMENTO & ORÇAMENTO DE BATCH (CELERON 6305 / 8 GB)
# ---------------------------------------------------------------------------

def test_05_ast_readonly_guard_and_hardware_batch_clamp() -> None:
    src = (TOOLS_DIR / "capture_mt5_ticks_isolated.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    forbidden_calls = {"order_send", "order_check", "SendBuyOrder", "SendSellOrder", "CancelOrder"}
    found_calls: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                found_calls.add(node.func.attr)
            elif isinstance(node.func, ast.Name):
                found_calls.add(node.func.id)
    assert found_calls.isdisjoint(forbidden_calls), f"Funções proibidas detectadas: {found_calls & forbidden_calls}"

    # Clamp do batch_size para orçamento Celeron 6305 / 8 GB RAM
    assert cap.clamp_batch_size(250_000) == cap.MAX_SAFE_BATCH_SIZE
    assert cap.clamp_batch_size(10_000) == 10_000
    with pytest.raises(ValueError):
        cap.clamp_batch_size(10)


# ---------------------------------------------------------------------------
# 6. PROTEÇÃO CONTRA DUPLO OFFSET UTC->BRT E ROTULAGEM DE LEILÃO B3
# ---------------------------------------------------------------------------

def test_06_rico_prd_brt_packed_clock_no_double_offset_and_auction_phase_labeling(tmp_path: Path) -> None:
    # 18:25:01 BRT empacotado como UTC (Rico-PRD): não pode sofrer subtração -3h para 15:25:01 BRT!
    ms_1825 = int(datetime(2026, 12, 21, 18, 25, 1, 0, tzinfo=timezone.utc).timestamp() * 1000)
    ms_1000 = int(datetime(2026, 12, 21, 10, 0, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    ticks = [
        {"time_msc": ms_1000, "bid": 168000.0, "ask": 168005.0, "last": 168005.0, "volume": 5.0, "flags": 1080},
        {"time_msc": ms_1825, "bid": 180220.0, "ask": 147455.0, "last": 168010.0, "volume": 100.0, "flags": 1080},
    ]
    out_dir = tmp_path / "capture_brt_packed"
    manifest = cap.write_ticks_partitioned_atomic(
        ticks,
        output_dir=out_dir,
        symbol="WING27",
        session_date="2026-12-21",
        batch_size=100,
        require_bbo=True,
        clock_tz="BRT",
        epoch_mode=cap.EPOCH_MODE_MT5_BROKER_BRT,
        reference_today_brt=date(2026, 12, 21),
    )
    assert manifest["clock_tz"] == "BRT"
    assert manifest["epoch_mode"] == cap.EPOCH_MODE_MT5_BROKER_BRT
    assert manifest["orders_enabled"] is False
    assert manifest["operational_decision"] == "AGUARDAR"

    part_path = out_dir / "WING27" / "date=2026-12-21" / "data.parquet"
    table = pq.read_table(part_path)
    assert table.column("timestamp_brt").to_pylist() == [
        "2026-12-21T10:00:00.000-03:00",
        "2026-12-21T18:25:01.000-03:00",
    ]
    assert table.column("session_phase").to_pylist() == ["CONTINUOUS", "CLOSING_CALL_AUCTION"]
    assert table.column("is_auction").to_pylist() == [False, True]
    assert table.schema.metadata[b"prumo_clock_tz"] == b"BRT"
    assert table.schema.metadata[b"prumo_epoch_mode"] == cap.EPOCH_MODE_MT5_BROKER_BRT.encode("utf-8")

    # Conflito de relógio rejeitado em fail-closed
    with pytest.raises(cap.TickCaptureGovernanceError, match="Conflito de relógio"):
        cap.validate_capture_clock_config(clock_tz="UTC", epoch_mode=cap.EPOCH_MODE_MT5_BROKER_BRT)
    with pytest.raises(cap.TickCaptureGovernanceError, match="Conflito de relógio"):
        cap.validate_capture_clock_config(clock_tz="BRT", epoch_mode=cap.EPOCH_MODE_TRUE_UTC)


def test_07_patch_f1_f8_rico_query_no_plus3h_shift_opening_call_reset_and_dry_run_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regressão F1 & F8:
    - F1: copy_ticks_range sob MT5_BROKER_BRT_PACKED_AS_UTC consulta 08:55..18:32 sem deslocamento +3h;
    - F8: OPENING_CALL_AUCTION e SESSION_RESET_EXCLUDED rotulados no Parquet, e --dry-run valida --clock-tz/--epoch-mode."""
    # F1: mock somente-leitura do SDK MT5 para verificar janelas exatas enviadas a copy_ticks_range
    captured_windows: list[tuple[datetime, datetime]] = []

    class _FakeMt5:
        COPY_TICKS_ALL = 7

        def initialize(self) -> bool:
            return True

        def symbol_select(self, _sym: str, _enable: bool) -> bool:
            return True

        def copy_ticks_range(self, _sym: str, t_from: datetime, t_to: datetime, _flags: int) -> list[Any]:
            captured_windows.append((t_from, t_to))
            return []

        def shutdown(self) -> None:
            return None

    monkeypatch.setattr(cap, "_lazy_import_mt5", lambda: _FakeMt5())
    list(cap._fetch_mt5_ticks_readonly_stream("WING27", date(2026, 12, 21), chunk_minutes=60, epoch_mode=cap.EPOCH_MODE_MT5_BROKER_BRT))
    assert captured_windows[0][0] == datetime(2026, 12, 21, 8, 55, 0, tzinfo=timezone.utc)
    assert captured_windows[-1][1] == datetime(2026, 12, 21, 18, 32, 0, tzinfo=timezone.utc)

    # Sob TRUE_UTC_EPOCH, aplica conversão UTC real (+3h: 11:55..21:32 UTC)
    captured_windows.clear()
    list(cap._fetch_mt5_ticks_readonly_stream("WING27", date(2026, 12, 21), chunk_minutes=60, epoch_mode=cap.EPOCH_MODE_TRUE_UTC))
    assert captured_windows[0][0] == datetime(2026, 12, 21, 11, 55, 0, tzinfo=timezone.utc)
    assert captured_windows[-1][1] == datetime(2026, 12, 21, 21, 32, 0, tzinfo=timezone.utc)

    # F8: rotulagem OPENING_CALL_AUCTION (09:01 flag=6 cruzado sem trade) e SESSION_RESET_EXCLUDED (PRE_OPEN/POST_CLOSE 0/0/0/0/0)
    def _ms_brt(h: int, m: int, s: int) -> int:
        return int(datetime(2026, 12, 21, h, m, s, tzinfo=timezone.utc).timestamp() * 1000)

    ticks = [
        {"time_msc": _ms_brt(6, 0, 1), "bid": 0.0, "ask": 0.0, "last": 0.0, "volume": 0.0, "flags": 0},
        {"time_msc": _ms_brt(9, 1, 14), "bid": 184970.0, "ask": 151340.0, "last": 0.0, "volume": 0.0, "flags": 6},
        {"time_msc": _ms_brt(10, 0, 0), "bid": 168000.0, "ask": 168005.0, "last": 168005.0, "volume": 5.0, "flags": 1080},
        {"time_msc": _ms_brt(18, 31, 0), "bid": 180220.0, "ask": 147455.0, "last": 168010.0, "volume": 10.0, "flags": 1080},
        {"time_msc": _ms_brt(19, 30, 0), "bid": 0.0, "ask": 0.0, "last": 0.0, "volume": 0.0, "flags": 0},
    ]
    out_dir = tmp_path / "capture_f8"
    cap.write_ticks_partitioned_atomic(
        ticks,
        output_dir=out_dir,
        symbol="WING27",
        session_date="2026-12-21",
        batch_size=100,
        require_bbo=True,
        clock_tz="BRT",
        epoch_mode=cap.EPOCH_MODE_MT5_BROKER_BRT,
        reference_today_brt=date(2026, 12, 21),
    )
    tbl = pq.read_table(out_dir / "WING27" / "date=2026-12-21" / "data.parquet")
    assert tbl.column("session_phase").to_pylist() == [
        "SESSION_RESET_EXCLUDED",
        "OPENING_CALL_AUCTION",
        "CONTINUOUS",
        "CLOSING_CALL_AUCTION",
        "SESSION_RESET_EXCLUDED",
    ]
    assert tbl.column("is_auction").to_pylist() == [False, True, False, True, False]

    # F8: --dry-run valida --clock-tz / --epoch-mode em fail-closed (API e CLI)
    dry_ok = cap.run_capture_cli(
        symbol="WING27",
        session_date="2026-12-21",
        output_dir=tmp_path / "dry_ok",
        dry_run=True,
        clock_tz="BRT",
        epoch_mode=cap.EPOCH_MODE_MT5_BROKER_BRT,
        reference_today_brt=date(2026, 12, 21),
    )
    assert dry_ok["clock_tz"] == "BRT"
    assert dry_ok["epoch_mode"] == cap.EPOCH_MODE_MT5_BROKER_BRT
    assert dry_ok["session_window_brt"] == ["08:55:00", "18:32:00"]

    with pytest.raises(cap.TickCaptureGovernanceError, match="Conflito de relógio"):
        cap.run_capture_cli(
            symbol="WING27",
            session_date="2026-12-21",
            output_dir=tmp_path / "dry_bad",
            dry_run=True,
            clock_tz="UTC",
            epoch_mode=cap.EPOCH_MODE_MT5_BROKER_BRT,
            reference_today_brt=date(2026, 12, 21),
        )

    cli_day = _next_safe_b3_session_date()
    env = dict(os.environ)
    env.update({
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    proc_bad_clk = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "capture_mt5_ticks_isolated.py"),
            "--symbol",
            "WING27",
            "--session-date",
            cli_day.isoformat(),
            "--output-dir",
            str(tmp_path / "dry_cli_bad"),
            "--clock-tz",
            "UTC",
            "--epoch-mode",
            cap.EPOCH_MODE_MT5_BROKER_BRT,
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_bad_clk.returncode != 0
    assert "Conflito de relógio" in proc_bad_clk.stderr

    # Bloqueio fail-closed de WDO / WDOF27 em API e CLI --dry-run (costs_validated=false / SINACOR)
    for blocked_sym in ("WDO", "WDOF27"):
        with pytest.raises(cap.TickCaptureGovernanceError, match="WDO/SINACOR"):
            cap.run_capture_cli(
                symbol=blocked_sym,
                session_date="2026-12-21",
                output_dir=tmp_path / "dry_wdo",
                dry_run=True,
                clock_tz="BRT",
                epoch_mode=cap.EPOCH_MODE_MT5_BROKER_BRT,
                reference_today_brt=date(2026, 12, 21),
            )
    proc_wdo = subprocess.run(
        [
            sys.executable,
            str(TOOLS_DIR / "capture_mt5_ticks_isolated.py"),
            "--symbol",
            "WDO",
            "--session-date",
            cli_day.isoformat(),
            "--output-dir",
            str(tmp_path / "dry_cli_wdo"),
            "--clock-tz",
            "BRT",
            "--epoch-mode",
            cap.EPOCH_MODE_MT5_BROKER_BRT,
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_wdo.returncode != 0
    assert "WDO/SINACOR" in proc_wdo.stderr



