"""Testes da rodada MT5 Rico-PRD: Ingestão Parquet, Anti-Look-Ahead, Custos 1x/2x/3x e Travas v3.1."""
from __future__ import annotations

import ast
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import pytest

from prumo_engine import broker_costs, execution_model, mt5_alpha_hypotheses, mt5_parquet_ingest, policy_loader, research_ledger, safety

REPO_ROOT = Path(__file__).resolve().parents[2]
REPO_CONFIG = REPO_ROOT / "config"
BRT = timezone(timedelta(hours=-3))


def _write_ohlcv_parquet(path: Path, rows: list[tuple[Any, ...]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET memory_limit='512MB'")
        con.execute("SET threads=1")
        con.execute(
            """
            CREATE TABLE bars (
                time BIGINT,
                open DOUBLE,
                high DOUBLE,
                low DOUBLE,
                close DOUBLE,
                tick_volume DOUBLE,
                spread DOUBLE
            )
            """
        )
        con.executemany("INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        pq_esc = path.as_posix().replace("'", "''")
        con.execute(f"COPY bars TO '{pq_esc}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    finally:
        con.close()
    return path


def _write_ticks_parquet(path: Path, rows: list[tuple[Any, ...]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET memory_limit='512MB'")
        con.execute("SET threads=1")
        con.execute(
            """
            CREATE TABLE ticks (
                time_msc BIGINT,
                bid DOUBLE,
                ask DOUBLE,
                last DOUBLE,
                volume DOUBLE
            )
            """
        )
        con.executemany("INSERT INTO ticks VALUES (?, ?, ?, ?, ?)", rows)
        pq_esc = path.as_posix().replace("'", "''")
        con.execute(f"COPY ticks TO '{pq_esc}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    finally:
        con.close()
    return path


def _make_clean_mt5_session_rows(
    day_iso: str,
    *,
    n_bars: int = 40,
    start_hour_brt: int = 9,
    step_minutes: int = 5,
    base_price: float = 130_000.0,
    tick: float = 5.0,
    inject_absorption_at: set[int] | None = None,
) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    dt_brt = datetime.fromisoformat(f"{day_iso}T{start_hour_brt:02d}:00:00-03:00")
    px = base_price
    abs_set = inject_absorption_at or set()
    for i in range(n_bars):
        ts_utc_epoch = int(dt_brt.astimezone(timezone.utc).timestamp())
        if i in abs_set:
            # Pavio inferior forte (>= 60% do range) + volume burst (3x)
            o = px
            c = px + 20.0 * (tick / 5.0)
            hi = c + 10.0 * (tick / 5.0)
            lo = o - 140.0 * (tick / 5.0)
            vol = 3000.0
        else:
            delta = (10.0 if (i % 2 == 0) else -5.0) * (tick / 5.0)
            o = px
            c = px + delta
            hi = max(o, c) + 25.0 * (tick / 5.0)
            lo = min(o, c) - 25.0 * (tick / 5.0)
            vol = 1000.0
        rows.append((ts_utc_epoch, o, hi, lo, c, vol, tick))
        px = c
        dt_brt += timedelta(minutes=step_minutes)
    return rows


def test_mt5_parquet_symbol_resolution_and_utc_to_brt_ingestion(tmp_path: Path) -> None:
    # 1. Resolução dos 5 contratos MT5 Rico-PRD e fail-closed para desconhecido
    for sym, expected_can, expected_cont in (
        ("WINZ26.parquet", "WIN", False),
        ("WING27.parquet", "WIN", False),
        ("WDOF27.parquet", "WDO", False),
        ("WIN$N.parquet", "WIN", True),
        ("WDO$N.parquet", "WDO", True),
    ):
        meta = mt5_parquet_ingest.parse_mt5_symbol_metadata(sym)
        assert meta["canonical_symbol"] == expected_can
        assert meta["is_continuous"] is expected_cont

    with pytest.raises(ValueError, match="não suportado"):
        mt5_parquet_ingest.parse_mt5_symbol_metadata("PETR4.parquet")

    # 2. Cria diretório mt5_raw com OHLCV (UTC epoch) + fora de pregão + ticks
    mt5_dir = tmp_path / "mt5_raw"
    win_rows = _make_clean_mt5_session_rows("2026-12-07", n_bars=30, base_price=130_000.0, tick=5.0)
    # Adiciona uma barra fora do pregão regular B3 (08:30 BRT = 11:30 UTC) para testar log de remoção
    outside_epoch = int(datetime.fromisoformat("2026-12-07T08:30:00-03:00").astimezone(timezone.utc).timestamp())
    win_rows = [(outside_epoch, 129900.0, 129950.0, 129850.0, 129920.0, 500.0, 5.0)] + win_rows
    _write_ohlcv_parquet(mt5_dir / "WINZ26.parquet", win_rows)

    wdo_rows = _make_clean_mt5_session_rows("2026-12-07", n_bars=30, base_price=5800.0, tick=0.5)
    _write_ohlcv_parquet(mt5_dir / "WDOF27.parquet", wdo_rows)

    # Ticks Parquet para WIN$N (time_msc UTC -> barras causais de 5 min BRT)
    tick_rows: list[tuple[Any, ...]] = []
    t0 = datetime.fromisoformat("2026-12-07T10:00:00-03:00")
    for k in range(15):
        t_msc = int((t0 + timedelta(minutes=k * 5)).astimezone(timezone.utc).timestamp() * 1000)
        px = 130_100.0 + (k * 10.0)
        tick_rows.append((t_msc, px - 5.0, px, px, 25.0))
    _write_ticks_parquet(mt5_dir / "WIN$N.parquet", tick_rows)

    audit = mt5_parquet_ingest.ingest_mt5_raw_directory(mt5_dir, config_dir=REPO_CONFIG, min_bars_per_session=10)
    assert audit["integrity_ok"] is True
    assert audit["files_found"] == 3
    assert audit["orders_enabled"] is False
    assert audit["entry_permitted"] is False
    assert audit["wdo_blocked"] is True
    assert audit["decision"] == "AGUARDAR"

    by_sym = {m["mt5_symbol"]: m for m in audit["files_audited"]}
    assert by_sym["WINZ26"]["outside_regular_session_rows"] == 1
    assert by_sym["WINZ26"]["removed_by_reason"]["outside_regular_session_brt"] == 1
    assert by_sym["WINZ26"]["clean_bars_count"] == 30
    assert by_sym["WINZ26"]["contract_cost_blocked"] is False
    assert audit["clean_bars_by_symbol"]["WINZ26"][0]["timestamp"].startswith("2026-12-07T09:00:00-03:00")

    assert by_sym["WIN$N"]["data_kind"] == "ticks"
    assert by_sym["WIN$N"]["clean_bars_count"] == 15

    # WDO permanece bloqueado (fail-closed) por costs_validated = False
    assert by_sym["WDOF27"]["contract_cost_blocked"] is True
    assert by_sym["WDOF27"]["decision"] == "BLOQUEADO"
    assert "wdo_costs_validated_false" in by_sym["WDOF27"]["fail_closed_reasons"]


def test_mt5_parquet_audit_detects_gaps_duplicates_out_of_order_and_invalid_ohlc(tmp_path: Path) -> None:
    # 1. Diretório inexistente -> fail-closed
    missing_audit = mt5_parquet_ingest.ingest_mt5_raw_directory(tmp_path / "nao_existe", config_dir=REPO_CONFIG)
    assert missing_audit["status"] == "MISSING_DIRECTORY"
    assert missing_audit["integrity_ok"] is False
    assert missing_audit["data_gate_decision"] == "BLOQUEADO"
    assert missing_audit["decision"] == "AGUARDAR"
    assert missing_audit["orders_enabled"] is False

    # 2. Gap intradiário (> 60 min) bloqueia pregão
    gap_rows = _make_clean_mt5_session_rows("2026-12-08", n_bars=15, start_hour_brt=9, step_minutes=5)
    gap_rows += _make_clean_mt5_session_rows("2026-12-08", n_bars=15, start_hour_brt=12, step_minutes=5)
    pq_gap = _write_ohlcv_parquet(tmp_path / "WINZ26_gap.parquet", gap_rows)
    clean_gap, man_gap = mt5_parquet_ingest.load_and_audit_mt5_parquet(pq_gap, min_bars_per_session=10)
    assert len(clean_gap) == 0
    assert man_gap["integrity_ok"] is False
    assert man_gap["decision"] == "BLOQUEADO"
    assert any("lacuna_intradiaria" in r for r in man_gap["sessions"]["2026-12-08"]["reasons"])

    # 3. Timestamps fora de ordem + duplicatas excessivas + OHLC inválido
    bad_rows = _make_clean_mt5_session_rows("2026-12-09", n_bars=14, start_hour_brt=10, step_minutes=5)
    bad_rows[3], bad_rows[4] = bad_rows[4], bad_rows[3]  # fora de ordem
    bad_rows.append(bad_rows[0])  # duplicata 1
    bad_rows.append(bad_rows[1])  # duplicata 2 (> 5%)
    t_bad = bad_rows[-1][0] + 300
    bad_rows.append((t_bad, 130000.0, 129900.0, 130100.0, 130050.0, 100.0, 5.0))  # high < low
    pq_bad = _write_ohlcv_parquet(tmp_path / "WING27_bad.parquet", bad_rows)
    clean_bad, man_bad = mt5_parquet_ingest.load_and_audit_mt5_parquet(pq_bad, min_bars_per_session=10)
    assert len(clean_bad) == 0
    assert man_bad["integrity_ok"] is False
    assert man_bad["out_of_order_count"] >= 1
    assert man_bad["duplicates_count"] >= 2
    assert man_bad["removed_by_reason"]["invalid_ohlc_hierarchy"] == 1
    assert man_bad["orders_enabled"] is False


def test_zero_lookahead_bias_truncation_and_future_mutation(tmp_path: Path) -> None:
    rows = _make_clean_mt5_session_rows(
        "2026-12-07",
        n_bars=55,
        base_price=130_000.0,
        tick=5.0,
        inject_absorption_at={24, 34, 44},
    )
    pq = _write_ohlcv_parquet(tmp_path / "WIN$N.parquet", rows)
    bars, manifest = mt5_parquet_ingest.load_and_audit_mt5_parquet(pq, min_bars_per_session=10)
    assert manifest["integrity_ok"] is True

    proof_ok = mt5_parquet_ingest.verify_no_lookahead_bias(
        bars,
        lambda b_slice: mt5_parquet_ingest.generate_mt5_microstructure_absorption_signals(
            b_slice, symbol="WIN", vol_mult=1.5
        ),
    )
    assert proof_ok["passed"] is True
    assert proof_ok["violations"] == []
    assert proof_ok["total_full_signals"] >= 1
    assert proof_ok["orders_enabled"] is False

    # Teste negativo: gerador propositalmente com look-ahead (olha barra i+1) DEVE ser pego
    def _leaky_signal_fn(b_slice: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for idx in range(len(b_slice) - 1):
            if float(b_slice[idx + 1]["close"]) > float(b_slice[idx]["close"]) * 1.05:
                out.append({"bar_index": idx, "side": "compra", "stop_price": 129000.0, "target_price": 131000.0})
        return out

    proof_bad = mt5_parquet_ingest.verify_no_lookahead_bias(bars, _leaky_signal_fn)
    assert proof_bad["passed"] is False
    assert len(proof_bad["violations"]) > 0


def test_rico_prd_cost_audit_and_1x_2x_3x_slippage_stress_with_wdo_fail_closed() -> None:
    # 1. Auditoria Rico-PRD confirma WIN (tick 5.0 / R$ 1,00) e WDO (tick 0.5 / R$ 5,00) com WDO bloqueado
    audit = broker_costs.audit_rico_prd_costs(REPO_CONFIG)
    assert audit["all_rico_specs_match_b3"] is True
    assert audit["wdo_costs_validated"] is False
    assert audit["wdo_blocked_fail_closed"] is True
    assert audit["wdo_readiness"]["wdo_decision"] == "MANTER_BLOQUEADO"
    assert audit["orders_enabled"] is False
    assert audit["entry_permitted"] is False
    assert audit["fail_closed"] is True

    win_m = audit["contracts"]["WIN"]["stress_matrix"]
    wdo_m = audit["contracts"]["WDO"]["stress_matrix"]
    assert win_m["1x"]["total_round_turn_friction_brl"] < win_m["1.25x"]["total_round_turn_friction_brl"]
    assert win_m["1.25x"]["total_round_turn_friction_brl"] < win_m["2x"]["total_round_turn_friction_brl"]
    assert win_m["2x"]["total_round_turn_friction_brl"] < win_m["3x"]["total_round_turn_friction_brl"]
    assert wdo_m["1x"]["total_round_turn_friction_brl"] < wdo_m["2x"]["total_round_turn_friction_brl"] < wdo_m["3x"]["total_round_turn_friction_brl"]

    # 2. Estresse de execução 1x / 1.25x (+25% v3.1) / 2x / 3x em WIN
    bars_win = [
        {"timestamp": "2026-12-07T10:00:00-03:00", "open": 130000.0, "high": 130020.0, "low": 129980.0, "close": 130000.0},
        {"timestamp": "2026-12-07T10:05:00-03:00", "open": 130000.0, "high": 130600.0, "low": 129990.0, "close": 130500.0},
        {"timestamp": "2026-12-07T10:10:00-03:00", "open": 130500.0, "high": 130650.0, "low": 130450.0, "close": 130550.0},
    ]
    sigs_win = [{"bar_index": 0, "side": "compra", "stop_price": 129700.0, "target_price": 130400.0}]
    st_win = execution_model.evaluate_slippage_stress_1x_2x_3x(
        bars_win, sigs_win, symbol="WIN", require_validated_costs=True
    )
    assert st_win["costs_validated"] is True
    assert st_win["decision"] == "AGUARDAR"
    assert st_win["orders_enabled"] is False
    assert st_win["entry_permitted"] is False
    assert st_win["scenarios"]["1x"]["net_pnl_brl"] >= st_win["scenarios"]["1.25x_v31"]["net_pnl_brl"]
    assert st_win["scenarios"]["1.25x_v31"]["net_pnl_brl"] >= st_win["scenarios"]["2x"]["net_pnl_brl"]
    assert st_win["scenarios"]["2x"]["net_pnl_brl"] >= st_win["scenarios"]["3x"]["net_pnl_brl"]

    # 3. Fail-closed absoluto para WDO (costs_validated = False)
    bars_wdo = [
        {"timestamp": "2026-12-07T10:00:00-03:00", "open": 5800.0, "high": 5802.0, "low": 5798.0, "close": 5800.0},
        {"timestamp": "2026-12-07T10:05:00-03:00", "open": 5800.0, "high": 5815.0, "low": 5799.0, "close": 5812.0},
        {"timestamp": "2026-12-07T10:10:00-03:00", "open": 5812.0, "high": 5816.0, "low": 5810.0, "close": 5814.0},
    ]
    sigs_wdo = [{"bar_index": 0, "side": "compra", "stop_price": 5790.0, "target_price": 5810.0}]
    with pytest.raises(ValueError, match="nao validado"):
        execution_model.evaluate_slippage_stress_1x_2x_3x(
            bars_wdo, sigs_wdo, symbol="WDO", require_validated_costs=True
        )

    st_wdo_diag = execution_model.evaluate_slippage_stress_1x_2x_3x(
        bars_wdo, sigs_wdo, symbol="WDO", require_validated_costs=False
    )
    assert st_wdo_diag["costs_validated"] is False
    assert st_wdo_diag["decision"] == "BLOQUEADO"
    assert st_wdo_diag["orders_enabled"] is False
    assert st_wdo_diag["entry_permitted"] is False


def test_risk_locks_v31_pbo_ceiling_and_end_to_end_mt5_runner(tmp_path: Path) -> None:
    # 1. Travas permanentes + teto constitucional v3.1 PBO <= 0.10 (nunca 0.40)
    locks = safety.assert_runtime_safety_locks()
    assert locks["orders_enabled"] is False
    assert locks["fail_closed"] is True
    assert locks["seed"] == 42

    thresholds = policy_loader.load_validation_thresholds()
    assert float(thresholds["statistical_validation"]["pbo_max"]) <= 0.10

    verdict_pbo_025 = research_ledger.evaluate_trial_verdict(
        symbol="WIN",
        costs_validated=True,
        net_pnl_brl=500.0,
        stress_2x_net_pnl_brl=300.0,
        oos_sample_n=50,
        dsr=0.98,
        min_trl_sufficient=True,
        cpcv_positive_rate=0.80,
        pbo=0.25,  # Reprova sob v3.1 (0.25 > 0.10), mesmo sendo < 0.40
        edge_decay_detected=False,
    )
    assert verdict_pbo_025["verdict"] == "AGUARDAR"
    assert any("PBO" in b for b in verdict_pbo_025["blockers"])

    # 2. Execução ponta-a-ponta do runner científico sobre Parquet MT5 temporário
    mt5_dir = tmp_path / "mt5_raw"
    rows_d1 = _make_clean_mt5_session_rows("2026-12-07", n_bars=45, inject_absorption_at={25, 35})
    rows_d2 = _make_clean_mt5_session_rows("2026-12-08", n_bars=45, inject_absorption_at={25, 35})
    _write_ohlcv_parquet(mt5_dir / "WIN$N.parquet", rows_d1 + rows_d2)
    _write_ohlcv_parquet(
        mt5_dir / "WDOF27.parquet",
        _make_clean_mt5_session_rows("2026-12-07", n_bars=25, base_price=5800.0, tick=0.5),
    )

    script_path = REPO_ROOT / "scripts" / "run_mt5_alpha_round_seed42.py"
    spec = importlib.util.spec_from_file_location("run_mt5_alpha_round_seed42", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rep_path = tmp_path / "report.json"
    res = mod.run_mt5_alpha_round(
        mt5_raw_dir=mt5_dir,
        campaign_dir=tmp_path / "campaign_db",
        report_path=rep_path,
        min_bars_per_session=10,
        config_dir=REPO_CONFIG,
    )
    assert rep_path.is_file()
    loaded = json.loads(rep_path.read_text(encoding="utf-8"))
    assert res["status"] == "COMPLETED"
    assert loaded["decision"] == "AGUARDAR"
    assert loaded["safety_locks"]["orders_enabled"] is False
    assert loaded["safety_locks"]["fail_closed"] is True
    assert loaded["safety_locks"]["prumo_seed"] == 42
    assert loaded["lookahead_proof"]["passed"] is True
    assert loaded["trial_ledger_chain_valid"] is True
    assert loaded["rico_prd_cost_audit"]["wdo_costs_validated"] is False
    assert len(loaded["trials_evaluated"]) == 2


def test_mt5_round_intraday_risk_locks_and_env_lock_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Tentativa de afrouxar travas permanentes em ambiente aborta fail-closed
    monkeypatch.setenv("PRUMO_ORDERS_ENABLED", "true")
    with pytest.raises(RuntimeError, match="orders_enabled=false"):
        safety.assert_runtime_safety_locks()
    monkeypatch.setenv("PRUMO_ORDERS_ENABLED", "false")

    monkeypatch.setenv("PRUMO_FAIL_CLOSED", "false")
    with pytest.raises(RuntimeError, match="fail_closed=true"):
        safety.assert_runtime_safety_locks()
    monkeypatch.setenv("PRUMO_FAIL_CLOSED", "true")

    monkeypatch.setenv("PRUMO_SEED", "99")
    with pytest.raises(RuntimeError, match="seed fixa 42"):
        safety.assert_runtime_safety_locks()
    monkeypatch.setenv("PRUMO_SEED", "42")

    # 2. Zeragem compulsória B3 (18:10 WIN) bloqueia novas entradas no fim do pregão
    late_bars = [
        {"timestamp": "2026-12-07T18:05:00-03:00", "open": 130000.0, "high": 130050.0, "low": 129950.0, "close": 130020.0},
        {"timestamp": "2026-12-07T18:10:00-03:00", "open": 130020.0, "high": 130100.0, "low": 129990.0, "close": 130080.0},
        {"timestamp": "2026-12-07T18:15:00-03:00", "open": 130080.0, "high": 130120.0, "low": 130000.0, "close": 130100.0},
    ]
    late_sig = [{"bar_index": 0, "side": "compra", "stop_price": 129800.0, "target_price": 130400.0}]
    bt_late = execution_model.run_unified_backtest(
        late_bars, late_sig, symbol="WIN", force_intraday_flat=True, flat_hhmm="18:10"
    )
    assert bt_late["trades_count"] == 0
    assert bt_late["orders_enabled"] is False


def test_mt5_broker_brt_auto_timezone_matches_rico_prd_export(tmp_path: Path) -> None:
    """Valida o padrão real Rico-PRD: epoch local BRT (09:00-18:25) salvo como TIMESTAMPTZ UTC."""
    pq_path = tmp_path / "WIN$N.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET memory_limit='256MB'")
        con.execute("SET threads=1")
        con.execute(
            """
            CREATE TABLE bars (
                time TIMESTAMPTZ,
                open DOUBLE,
                high DOUBLE,
                low DOUBLE,
                close DOUBLE,
                tick_volume UBIGINT,
                spread INTEGER,
                real_volume UBIGINT
            )
            """
        )
        rows = []
        # Simula pd.to_datetime(rates['time'], unit='s', utc=True) onde o relógio do broker já é 09:00..11:55 BRT
        t_wall = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
        for i in range(25):
            px = 130_000.0 + i * 5.0
            rows.append((t_wall + timedelta(minutes=i * 5), px, px + 20.0, px - 20.0, px + 5.0, 100, 5, 500))
        con.executemany("INSERT INTO bars VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        pq_esc = pq_path.as_posix().replace("'", "''")
        con.execute(f"COPY bars TO '{pq_esc}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    finally:
        con.close()

    clean_bars, manifest = mt5_parquet_ingest.load_and_audit_mt5_parquet(
        pq_path, source_timezone="AUTO", min_bars_per_session=10
    )
    assert manifest["integrity_ok"] is True
    assert manifest["source_timezone"] == "MT5_BROKER_BRT"
    assert len(clean_bars) == 25
    assert clean_bars[0]["timestamp"].startswith("2026-12-07T09:00:00-03:00")
    assert manifest["orders_enabled"] is False


def test_mt5_causal_resampler_rollover_audit_and_readiness_summary(tmp_path: Path) -> None:
    # 1. Reamostragem causal M1 -> M5 confinada ao pregão (sem misturar dias)
    m1_d1 = _make_clean_mt5_session_rows("2026-12-07", n_bars=15, start_hour_brt=9, step_minutes=1, base_price=130_000.0)
    m1_d2 = _make_clean_mt5_session_rows("2026-12-08", n_bars=15, start_hour_brt=9, step_minutes=1, base_price=131_000.0)
    pq_front = _write_ohlcv_parquet(tmp_path / "WINZ26.parquet", m1_d1 + m1_d2)
    front_m1, man_f = mt5_parquet_ingest.load_and_audit_mt5_parquet(pq_front, min_bars_per_session=10)
    assert man_f["integrity_ok"] is True

    front_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(front_m1, target_minutes=5, symbol="WIN")
    assert len(front_m5) == 6  # 3 barras M5 por pregão x 2 pregões
    assert front_m5[0]["session_date"] == "2026-12-07"
    assert front_m5[3]["session_date"] == "2026-12-08"
    assert front_m5[0]["bars_merged"] == 5

    # 2. Auditoria causal de rolagem WINZ26 vs WING27 (volume do dia anterior dispara transição no dia seguinte)
    next_m5 = []
    for b in front_m5:
        nb = dict(b)
        nb["mt5_symbol"] = "WING27"
        nb["close"] = float(b["close"]) + 1800.0
        # Dia 1: próximo vencimento já supera volume do front -> rolagem causal dispara no Dia 2
        nb["volume"] = float(b["volume"]) * (2.0 if b["session_date"] == "2026-12-07" else 3.0)
        next_m5.append(nb)

    roll = mt5_parquet_ingest.audit_mt5_rollover_pair(front_m5, next_m5, symbol="WIN")
    assert roll["overlapping_sessions"] == 2
    assert roll["rollover_trigger_date_causal"] == "2026-12-08"
    assert roll["basis_median_pts"] == 1800.0
    assert roll["orders_enabled"] is False

    # 3. Resumo somente leitura de prontidão MT5
    readiness = mt5_parquet_ingest.summarize_mt5_raw_readiness(tmp_path, config_dir=REPO_CONFIG)
    assert readiness["read_only"] is True
    assert readiness["wdo_blocked"] is True
    assert readiness["wdo_decision"] == "MANTER_BLOQUEADO"
    assert readiness["ram_rss_mb"] < 2560.0
    assert readiness["orders_enabled"] is False
    assert readiness["entry_permitted"] is False


def test_mt5_alpha_hypotheses_three_families_strictly_causal_no_lookahead() -> None:
    # Constrói 2 sessões M5 sintéticas limpas para validar ausência de look-ahead nas 3 novas famílias
    win_bars: list[dict[str, Any]] = []
    wdo_bars: list[dict[str, Any]] = []
    next_bars: list[dict[str, Any]] = []

    for day_idx, day in enumerate(("2026-12-07", "2026-12-08")):
        dt = datetime.fromisoformat(f"{day}T09:00:00-03:00")
        w_px = 130_000.0 + day_idx * 400.0
        d_px = 5800.0 + day_idx * 10.0
        for step in range(40):
            ts = dt.isoformat()
            w_delta = 30.0 if step < 12 else (15.0 if step % 2 == 0 else -10.0)
            # Injeta choque de dólar no passo 28
            d_delta = 25.0 if step == 28 else (1.0 if step % 2 == 0 else -1.0)
            # Injeta desvio de basis no passo 34 sobre oscilação realista de carry (+-10 pts)
            basis_extra = 250.0 if step == 34 else (10.0 if step % 2 == 0 else -10.0)
            win_bars.append({
                "timestamp": ts,
                "session_date": day,
                "open": w_px,
                "high": max(w_px, w_px + w_delta) + 25.0,
                "low": min(w_px, w_px + w_delta) - 25.0,
                "close": w_px + w_delta,
                "volume": 2000.0,
                "volatility_pct": 0.04,
                "expiry_critical_window": False,
                "session_blocked": False,
            })
            wdo_bars.append({
                "timestamp": ts,
                "session_date": day,
                "open": d_px,
                "high": max(d_px, d_px + d_delta) + 2.0,
                "low": min(d_px, d_px + d_delta) - 2.0,
                "close": d_px + d_delta,
                "volume": 1500.0,
                "expiry_critical_window": False,
                "session_blocked": False,
            })
            next_bars.append({
                "timestamp": ts,
                "session_date": day,
                "open": w_px + 1800.0,
                "high": max(w_px, w_px + w_delta) + 1825.0 + basis_extra,
                "low": min(w_px, w_px + w_delta) + 1775.0,
                "close": w_px + w_delta + 1800.0 + basis_extra,
                "volume": 1200.0,
                "expiry_critical_window": False,
                "session_blocked": False,
            })
            w_px += w_delta
            d_px += d_delta
            dt += timedelta(minutes=5)

    paired_cross = [{**wb, "_wdo": db} for wb, db in zip(win_bars, wdo_bars)]
    paired_cal = [{**wb, "_next": nb} for wb, nb in zip(win_bars, next_bars)]

    p_cross = mt5_parquet_ingest.verify_no_lookahead_bias(
        paired_cross,
        lambda sl: mt5_alpha_hypotheses.generate_win_wdo_cross_shock_signals(sl, [x["_wdo"] for x in sl], shock_z_min=2.0),
    )
    p_cal = mt5_parquet_ingest.verify_no_lookahead_bias(
        paired_cal,
        lambda sl: mt5_alpha_hypotheses.generate_win_calendar_basis_signals(sl, [x["_next"] for x in sl], z_threshold=1.8),
    )
    p_sess = mt5_parquet_ingest.verify_no_lookahead_bias(
        win_bars,
        lambda sl: mt5_alpha_hypotheses.generate_win_cash_open_10h_signals(sl, efficiency_min=0.55),
    )
    assert p_cross["passed"] is True and p_cross["total_full_signals"] >= 1
    assert p_cal["passed"] is True and p_cal["total_full_signals"] >= 1
    assert p_sess["passed"] is True and p_sess["total_full_signals"] >= 1


def test_hyp_win_flow_001_v1_preserves_tick_volume_and_zero_lookahead(tmp_path: Path) -> None:
    """Valida preservação de `tick_volume` na reamostragem M1->M5 e causalidade de `HYP-WIN-FLOW-001-v1`."""
    rows: list[tuple[Any, ...]] = []
    dt_brt = datetime.fromisoformat("2026-12-07T09:00:00-03:00")
    px = 130_000.0
    for step in range(35):
        # Cada barra M5 com 1 barra M1 sintética; passo 26 tem forte burst de real_volume/tick_volume
        ts_utc = int(dt_brt.astimezone(timezone.utc).timestamp())
        o = px
        c = px + (40.0 if step == 26 else 5.0)
        hi = max(o, c) + 5.0
        lo = min(o, c) - 5.0
        tvol = 100.0
        rvol = 800.0 if step == 26 else 250.0  # lot_intensity = 8.0 vs mediana 2.5
        rows.append((ts_utc, o, hi, lo, c, tvol, 5.0, rvol))
        px = c
        dt_brt += timedelta(minutes=5)

    pq_path = tmp_path / "WIN$N.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET memory_limit='256MB'")
        con.execute("SET threads=1")
        con.execute(
            "CREATE TABLE b (time BIGINT, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, tick_volume DOUBLE, spread DOUBLE, real_volume DOUBLE)"
        )
        con.executemany("INSERT INTO b VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        pq_esc = pq_path.as_posix().replace("'", "''")
        con.execute(f"COPY b TO '{pq_esc}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    finally:
        con.close()

    bars_raw, man = mt5_parquet_ingest.load_and_audit_mt5_parquet(pq_path, min_bars_per_session=10)
    assert man["integrity_ok"] is True
    assert bars_raw[0]["tick_volume"] == 100.0
    bars_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(bars_raw, target_minutes=5, symbol="WIN")
    assert bars_m5[26]["tick_volume"] == 100.0

    proof = mt5_parquet_ingest.verify_no_lookahead_bias(
        bars_m5,
        lambda sl: mt5_alpha_hypotheses.generate_win_institutional_flow_vwap_signals(
            sl, lot_intensity_mult=1.25
        ),
    )
    assert proof["passed"] is True
    assert proof["total_full_signals"] >= 1
    assert proof["orders_enabled"] is False


def test_hyp_win_exhaust_001_v1_window_filters_and_zero_lookahead() -> None:
    """Valida exclusão de abertura/fechamento, filtro de spread e causalidade de `HYP-WIN-EXHAUST-001-v1`."""
    bars: list[dict[str, Any]] = []
    dt = datetime.fromisoformat("2026-12-07T09:00:00-03:00")
    px = 130_000.0
    # 09:00..17:00 em M5 (97 barras)
    for step in range(97):
        ts = dt.isoformat()
        hhmm = dt.strftime("%H:%M")
        # Injeta esticamento na abertura (09:50 -> deve ser IGNORADO), no meio (11:30 -> deve DISPARAR venda)
        # e no fechamento (16:45 -> deve ser IGNORADO)
        if hhmm in {"09:50", "11:30", "16:45"}:
            o = px
            c = px + 350.0
            hi = c + 40.0
            lo = o - 20.0
            vol = 500.0
        else:
            o = px
            c = px + (10.0 if step % 2 == 0 else -10.0)
            hi = max(o, c) + 30.0
            lo = min(o, c) - 30.0
            vol = 2000.0
        bars.append({
            "timestamp": ts,
            "session_date": "2026-12-07",
            "open": o,
            "high": hi,
            "low": lo,
            "close": c,
            "volume": vol,
            "spread_raw": 5.0,
            "volatility_pct": 0.04,
            "expiry_critical_window": False,
            "session_blocked": False,
        })
        if hhmm not in {"09:50", "11:30", "16:45"}:
            px = c
        dt += timedelta(minutes=5)

    sigs = mt5_alpha_hypotheses.generate_win_volatility_exhaustion_reversion_signals(bars, z_vwap_min=1.5)
    assert len(sigs) >= 1
    # Todos os sinais devem estar estritamente em 10:15..16:30 BRT
    for s in sigs:
        hhmm_sig = bars[s["bar_index"]]["timestamp"][11:16]
        assert "10:15" <= hhmm_sig <= "16:30"
    assert any(bars[s["bar_index"]]["timestamp"][11:16] == "11:30" and s["side"] == "venda" for s in sigs)

    # Spread aberto (> 10 pts) bloqueia disparo
    wide_bars = [{**b, "spread_raw": 25.0} for b in bars]
    assert mt5_alpha_hypotheses.generate_win_volatility_exhaustion_reversion_signals(wide_bars, z_vwap_min=1.5) == []

    # Prova anti-look-ahead (truncamento + mutação futura)
    proof = mt5_parquet_ingest.verify_no_lookahead_bias(
        bars,
        lambda sl: mt5_alpha_hypotheses.generate_win_volatility_exhaustion_reversion_signals(sl, z_vwap_min=1.5),
    )
    assert proof["passed"] is True
    assert proof["violations"] == []
    assert proof["orders_enabled"] is False


def test_mt5_consolidation_ast_readonly_and_campaign_invariants() -> None:
    """Audita guarda AST somente leitura nos artefatos MT5 e invariantes v3.1 nos relatórios consolidados."""
    forbidden = {"order_send", "order_check", "order_calc_margin", "SendBuyOrder", "SendSellOrder"}
    targets = [
        REPO_ROOT / "engine" / "prumo_engine" / "mt5_parquet_ingest.py",
        REPO_ROOT / "engine" / "prumo_engine" / "mt5_alpha_hypotheses.py",
        REPO_ROOT / "scripts" / "run_mt5_alpha_round_seed42.py",
        REPO_ROOT / "scripts" / "run_mt5_multi_hypothesis_rounds_seed42.py",
        REPO_ROOT / "scripts" / "run_hyp_win_flow_001_v1_seed42.py",
        REPO_ROOT / "scripts" / "run_hyp_win_exhaust_001_v1_seed42.py",
    ]
    exporter = REPO_ROOT / "tools" / "export_mt5_parquets.py"
    if exporter.is_file():
        targets.append(exporter)

    for src_file in targets:
        assert src_file.is_file(), f"Artefato MT5 esperado ausente: {src_file}"
        tree = ast.parse(src_file.read_text(encoding="utf-8"), filename=str(src_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in forbidden, f"Símbolo proibido de roteamento em {src_file.name}: {node.attr}"
            elif isinstance(node, ast.Name):
                assert node.id not in forbidden, f"Símbolo proibido de roteamento em {src_file.name}: {node.id}"

    # Verifica consistência dos relatórios JSON das 6 famílias MT5 (quando presentes no workspace)
    report_names = (
        "campaign_hyp_win_micro_001_v1_seed42_report.json",
        "campaign_mt5_rico_rounds_seed42_report.json",
        "campaign_hyp_win_flow_001_v1_seed42_report.json",
        "campaign_hyp_win_exhaust_001_v1_seed42_report.json",
    )
    for rname in report_names:
        rpath = REPO_ROOT / "data" / rname
        if not rpath.is_file():
            continue
        rep = json.loads(rpath.read_text(encoding="utf-8"))
        assert rep["decision"] == "AGUARDAR"
        assert rep["edge_proven"] is False
        assert rep["trial_ledger_chain_valid"] is True
        locks = rep["safety_locks"]
        assert locks["orders_enabled"] is False
        assert locks["fail_closed"] is True
        assert locks["prumo_seed"] == 42
        assert locks["entry_permitted"] is False
        assert "MANTER_BLOQUEADO" in str(rep["wdo_status"])






