"""Testes v3.1 (Ciclo 48): Rolagem Formal Auditada, Log de Registros Removidos, Orçamento de Hardware e Estresse +25%."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from prumo_engine import (
    b3_calendar,
    b3_public_collector,
    execution_model,
    hardware_budget,
    market_store,
)


def test_formal_continuous_rollover_preserves_raw_price_and_adjustment_without_jump() -> None:
    # 3 pregões ao redor da rolagem WINV26 -> WINZ26 (vencimento WINV26 = 2026-10-14)
    # Em 2026-10-12: WINV26 tem maior volume; em 2026-10-13: WINZ26 supera volume/OI ->
    # por causalidade estrita (fechamento do dia anterior), a série migra em 2026-10-14.
    rows = [
        {"trade_date": "2026-10-12", "ticker": "WINV26", "settlement_price": 130000.0, "financial_volume_brl": 9e9, "open_interest": 500000},
        {"trade_date": "2026-10-12", "ticker": "WINZ26", "settlement_price": 132000.0, "financial_volume_brl": 2e9, "open_interest": 100000},
        {"trade_date": "2026-10-13", "ticker": "WINV26", "settlement_price": 130100.0, "financial_volume_brl": 3e9, "open_interest": 200000},
        {"trade_date": "2026-10-13", "ticker": "WINZ26", "settlement_price": 132100.0, "financial_volume_brl": 12e9, "open_interest": 650000},
        {"trade_date": "2026-10-14", "ticker": "WINV26", "settlement_price": 130200.0, "financial_volume_brl": 1e9, "open_interest": 50000},
        {"trade_date": "2026-10-14", "ticker": "WINZ26", "settlement_price": 132200.0, "financial_volume_brl": 15e9, "open_interest": 700000},
    ]
    res = b3_calendar.build_audited_continuous_series(rows, symbol="WIN")
    assert res["orders_enabled"] is False
    assert res["fail_closed"] is True
    assert res["series_count"] == 3
    assert res["rollover_count"] == 1

    ev = res["rollover_events"][0]
    assert ev["trade_date"] == "2026-10-14"
    assert ev["from_contract"] == "WINV26"
    assert ev["to_contract"] == "WINZ26"
    assert ev["gap_points"] == 2000.0

    s = res["series"]
    # Preço bruto preservado intacto em cada dia
    assert [x["raw_price"] for x in s] == [130000.0, 130100.0, 132200.0]
    # Ajuste aditivo retrospectivo elimina o salto artificial de +2000 pts na rolagem!
    assert [x["adjusted_price"] for x in s] == [132000.0, 132100.0, 132200.0]
    assert s[0]["adjustment_offset"] == 2000.0
    assert s[1]["adjustment_offset"] == 2000.0
    assert s[2]["adjustment_offset"] == 0.0
    assert s[2]["adjustment_factor"] == 1.0
    assert s[2]["is_rollover_date"] is True

    # Bloqueio nos últimos 30 minutos do dia de vencimento (WIN fecha 18:25 -> blackout >= 17:55)
    ok_win = b3_calendar.is_in_expiry_critical_window(datetime(2026, 10, 14, 17, 50, tzinfo=b3_calendar.BRT), symbol="WIN")
    blk_win = b3_calendar.is_in_expiry_critical_window(datetime(2026, 10, 14, 17, 56, tzinfo=b3_calendar.BRT), symbol="WIN")
    assert ok_win["blocked"] is False
    assert blk_win["blocked"] is True
    assert blk_win["reason"] == "expiry_final_blackout_window"

    # WDO fecha 18:30 -> blackout >= 18:00 no dia de vencimento (2026-12-01 = 1o dia útil de Dez/2026)
    blk_wdo = b3_calendar.is_in_expiry_critical_window(datetime(2026, 12, 1, 18, 5, tzinfo=b3_calendar.BRT), symbol="WDO")
    assert blk_wdo["blocked"] is True
    assert blk_wdo["reason"] == "expiry_final_blackout_window"


def test_data_engine_logs_removed_records_with_explicit_reasons(tmp_path: Path) -> None:
    csv_file = tmp_path / "dirty_win.csv"
    csv_file.write_text(
        "\n".join([
            "timestamp,open,high,low,close,volume",
            ",130000,130010,129990,130005,100",  # missing_timestamp
            "2026-12-07T08:45:00-03:00,130000,130010,129990,130005,100",  # outside_regular_session_brt
            "2026-12-07T10:00:00-03:00,130000,129000,131000,130005,100",  # invalid_ohlc_hierarchy
            "2026-12-07T10:05:00-03:00,130000,130050,129950,130020,100",  # valid
            "2026-12-07T10:05:00-03:00,130000,130050,129950,130025,120",  # duplicate_timestamp_overwritten
            "2026-12-07T10:10:00-03:00,-5,130050,129950,130020,100",  # non_finite_or_non_positive_price
        ]),
        encoding="utf-8",
    )
    _bars, manifest = market_store.evaluate_session_quality(csv_file, "WIN", min_bars_per_session=1)
    assert manifest["removed_records_total"] == 5
    by_reason = manifest["removed_by_reason"]
    assert by_reason["missing_timestamp"] == 1
    assert by_reason["outside_regular_session_brt"] == 1
    assert by_reason["invalid_ohlc_hierarchy"] == 1
    assert by_reason["duplicate_timestamp_overwritten"] == 1
    assert by_reason["non_finite_or_non_positive_price"] == 1
    assert len(manifest["removed_records_log"]) == 5

    # Também valida log de removidos no coletor público B3
    b3_audit = b3_public_collector.audit_b3_session_rows(
        "2026-12-04",
        [
            {"trade_date": "2026-12-04", "ticker": "WINZ26", "root_symbol": "WIN", "settlement_price": 170000.0},
            {"trade_date": "2026-12-04", "ticker": "WINZ26", "root_symbol": "WIN", "settlement_price": 170000.0},
            {"trade_date": "2026-12-04", "ticker": "DI1F27", "root_symbol": "DI1", "settlement_price": -10.0},
        ],
    )
    assert b3_audit["clean"] is False
    assert b3_audit["removed_records_total"] == 2
    assert b3_audit["removed_by_reason"]["duplicate_ticker"] == 1
    assert b3_audit["removed_by_reason"]["invalid_or_non_positive_price"] == 1


def test_hardware_budget_memory_workers_and_workload_isolation(tmp_path: Path) -> None:
    assert hardware_budget.MAX_RAM_GB_PER_PROCESS == 2.5
    assert hardware_budget.MAX_WORKERS == 2
    assert hardware_budget.clamp_workers(8) == 2
    assert hardware_budget.clamp_workers(2) == 2
    assert hardware_budget.clamp_workers(0) == 1
    with pytest.raises(ValueError):
        hardware_budget.clamp_workers(True)  # type: ignore[arg-type]

    # Processo atual deve estar bem abaixo de 2.5 GB e com medição real positiva no Windows
    ok = hardware_budget.enforce_memory_budget(context="pytest_unit")
    assert ok["within_budget"] is True
    assert ok["rss_mb"] > 0.0
    assert ok["orders_enabled"] is False
    assert ok["fail_closed"] is True

    # Simulação de estouro (> 2.5 GB) falha fechado com MemoryError
    with pytest.raises(MemoryError, match="Orçamento de memória excedido"):
        hardware_budget.enforce_memory_budget(simulated_rss_gb=2.65, context="cpcv_scan")

    # Mutex de isolamento impede pesquisa pesada e monitoramento simultâneos
    guard = hardware_budget.WorkloadIsolationGuard(lock_file=tmp_path / "workload.lock")
    with guard.acquire("live_monitoring") as st:
        assert st["active_role"] == "live_monitoring"
        assert (tmp_path / "workload.lock").exists()
        with pytest.raises(RuntimeError, match="Isolamento de carga v3.1"):
            with guard.acquire("heavy_research"):
                pass
    assert guard.active_role is None
    assert not (tmp_path / "workload.lock").exists()


def test_cost_stress_25pct_blocks_unvalidated_wdo_and_degrades_win() -> None:
    bars = [
        {"timestamp": "2026-12-07T10:00:00-03:00", "open": 130000.0, "high": 130020.0, "low": 129980.0, "close": 130000.0},
        {"timestamp": "2026-12-07T10:05:00-03:00", "open": 130000.0, "high": 130400.0, "low": 129990.0, "close": 130350.0},
        {"timestamp": "2026-12-07T10:10:00-03:00", "open": 130350.0, "high": 130450.0, "low": 130300.0, "close": 130400.0},
    ]
    signals = [{"bar_index": 0, "side": "compra", "stop_price": 129800.0, "target_price": 130350.0}]

    # Não permite reduzir estresse abaixo de +25%
    with pytest.raises(ValueError, match="\\+25%"):
        execution_model.evaluate_cost_stress_25pct(bars, signals, symbol="WIN", stress_pct=10.0)

    # WDO permanece bloqueado (costs_validated=False)
    with pytest.raises(ValueError, match="nao validado"):
        execution_model.evaluate_cost_stress_25pct(bars, signals, symbol="WDO", require_validated_costs=True)

    # WIN validado executa estresse +25% e preserva orders_enabled=False
    res = execution_model.evaluate_cost_stress_25pct(bars, signals, symbol="WIN", require_validated_costs=True)
    assert res["costs_validated"] is True
    assert res["orders_enabled"] is False
    assert res["fail_closed"] is True
    assert res["stressed_net_pnl_brl"] <= res["base_net_pnl_brl"]
    assert res["profitable_at_plus_25pct"] is True
