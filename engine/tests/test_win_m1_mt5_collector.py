"""Testes unitários do Marco 2 — Coleta e Auditoria Somente-Leitura WIN M1 (MT5 -> Parquet).

Valida:
1. Guarda AST estrita somente-leitura (zero funções de envio/checagem de ordens).
2. Leitura/escrita Parquet ZSTD enxuto e particionado, esquema obrigatório, hash SHA-256 e determinismo seed=42.
3. Detecção de duplicatas, timestamps fora de ordem, barras fora do pregão regular (09:00-18:25 BRT),
   OHLC inválido e lacunas intradiárias.
4. Marcação e documentação de rolagem bimestral WIN (G, J, M, Q, V, Z): roll gap >= 3500 pts em
   rolagem é documentado como legítimo; gap >= 3500 pts fora de rolagem bloqueia fail-closed.
5. Proteção da partição Holdout selada (proíbe leitura, coleta ou sobrescrita).
6. Comportamento fail-closed diante de MT5 offline, símbolo indisponível, WDO (validated=false),
   retorno vazio e violação de travas ambientais.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prumo_engine import (
    hardware_budget,
    holdout_guard,
    market_store,
    mt5_parquet_ingest,
    win_m1_mt5_collector as collector,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
BRT = timezone(timedelta(hours=-3))

FORBIDDEN_ORDER_SYMBOLS = frozenset({
    "order_send",
    "order_check",
    "order_calc_margin",
    "order_calc_profit",
    "orders_get",
    "orders_total",
    "positions_get",
    "positions_total",
    "SendBuyOrder",
    "SendSellOrder",
    "SendOrder",
    "SendCancelOrder",
    "SendCancelAllOrders",
    "SendZeroPosition",
})


def _broker_brt_epoch(iso_brt: str) -> int:
    """Converte horário local B3 (BRT) para epoch deslocado no padrão Rico-PRD MT5."""
    dt = datetime.fromisoformat(iso_brt)
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def _make_bar(
    iso_brt: str,
    o: float,
    h: float,
    lo: float,
    c: float,
    *,
    tvol: int = 120,
    rvol: int = 1500,
    spread: int = 5,
) -> dict[str, Any]:
    return {
        "time": _broker_brt_epoch(iso_brt),
        "open": o,
        "high": h,
        "low": lo,
        "close": c,
        "tick_volume": tvol,
        "real_volume": rvol,
        "spread": spread,
    }


def _make_session_bars(
    day_iso: str,
    *,
    start_hhmm: str = "09:00",
    count: int = 20,
    step_minutes: int = 1,
    base_price: float = 132_000.0,
) -> list[dict[str, Any]]:
    dt = datetime.fromisoformat(f"{day_iso}T{start_hhmm}:00-03:00")
    out: list[dict[str, Any]] = []
    px = base_price
    for i in range(count):
        delta = 10.0 if (i % 2 == 0) else -5.0
        o = px
        c = px + delta
        hi = max(o, c) + 15.0
        lo = min(o, c) - 15.0
        out.append(_make_bar(dt.isoformat(), o, hi, lo, c))
        px = c
        dt += timedelta(minutes=step_minutes)
    return out


class FakeMT5ReadOnly:
    """Mock determinístico somente leitura do cliente MetaTrader5."""

    TIMEFRAME_M1 = 1

    def __init__(
        self,
        *,
        init_ok: bool = True,
        select_ok: bool = True,
        rates: list[dict[str, Any]] | None = None,
        maxbars: int = 50_000,
    ) -> None:
        self.init_ok = init_ok
        self.select_ok = select_ok
        self.rates = list(rates or [])
        self.maxbars = maxbars
        self.initialize_called = 0
        self.shutdown_called = 0
        self.range_calls: list[tuple[str, int, datetime, datetime]] = []
        self.pos_calls: list[tuple[str, int, int, int]] = []

    def initialize(self) -> bool:
        self.initialize_called += 1
        return self.init_ok

    def shutdown(self) -> None:
        self.shutdown_called += 1

    def last_error(self) -> tuple[int, str]:
        return (-1, "simulated_mt5_error")

    def terminal_info(self) -> Any:
        return type("TerminalInfo", (), {"maxbars": self.maxbars})()

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        return self.select_ok

    def copy_rates_range(self, symbol: str, timeframe: int, dt_from: datetime, dt_to: datetime) -> list[dict[str, Any]]:
        self.range_calls.append((symbol, timeframe, dt_from, dt_to))
        t0 = int(dt_from.replace(tzinfo=timezone.utc).timestamp())
        t1 = int(dt_to.replace(tzinfo=timezone.utc).timestamp())
        return [r for r in self.rates if t0 <= int(r["time"]) <= t1]

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start_pos: int, count: int) -> list[dict[str, Any]]:
        self.pos_calls.append((symbol, timeframe, start_pos, count))
        return self.rates[-count:] if count > 0 else []


def test_ast_zero_order_routing_and_readonly_mt5_surface():
    """Regra 1: zero importações ou chamadas a funções de envio/checagem de ordens no coletor, exporter e módulos."""
    targets = [
        REPO_ROOT / "tools" / "export_mt5_parquets.py",
        REPO_ROOT / "engine" / "prumo_engine" / "win_m1_mt5_collector.py",
        REPO_ROOT / "engine" / "prumo_engine" / "holdout_guard.py",
        REPO_ROOT / "engine" / "prumo_engine" / "market_store.py",
        REPO_ROOT / "scripts" / "collect_win_m1_mt5.py",
    ]
    for path in targets:
        assert path.is_file(), f"Arquivo esperado não encontrado: {path}"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in FORBIDDEN_ORDER_SYMBOLS, f"Atributo proibido {node.attr} em {path.name}"
            elif isinstance(node, ast.Name):
                assert node.id not in FORBIDDEN_ORDER_SYMBOLS, f"Nome proibido {node.id} em {path.name}"
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    assert alias.name not in FORBIDDEN_ORDER_SYMBOLS, f"Import proibido {alias.name} em {path.name}"
        # Confirma que nenhuma constante/string liga ordens reais
        assert "orders_enabled=True" not in source.replace(" ", "")
        assert "entry_permitted=True" not in source.replace(" ", "")


def test_collect_monthly_parquet_zstd_schema_sha256_and_determinism_seed42(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Regras 3 e 6: paginação mensal, Parquet ZSTD, esquema completo, SHA-256 válido e determinismo seed=42."""
    monkeypatch.setenv("PRUMO_SEED", "42")
    monkeypatch.setenv("PYTHONHASHSEED", "42")
    monkeypatch.setenv("PRUMO_FAIL_CLOSED", "true")
    monkeypatch.setenv("PRUMO_ORDERS_ENABLED", "false")

    bars = (
        _make_session_bars("2026-05-04", start_hhmm="09:00", count=15, base_price=135_000.0)
        + _make_session_bars("2026-06-01", start_hhmm="09:00", count=15, base_price=135_200.0)
    )
    out1 = tmp_path / "win_m1_run1.parquet"
    out2 = tmp_path / "win_m1_run2.parquet"

    fake1 = FakeMT5ReadOnly(rates=bars)
    res1 = collector.collect_and_audit_win_m1_mt5(
        symbol="WIN$N",
        output_path=out1,
        start_date="2026-05-01",
        end_date="2026-06-30",
        config_dir=CONFIG_DIR,
        mt5_client=fake1,
    )
    fake2 = FakeMT5ReadOnly(rates=bars)
    res2 = collector.collect_and_audit_win_m1_mt5(
        symbol="WIN$N",
        output_path=out2,
        start_date="2026-05-01",
        end_date="2026-06-30",
        config_dir=CONFIG_DIR,
        mt5_client=fake2,
    )

    assert len(fake1.range_calls) == 2  # Paginação em 2 blocos mensais (maio e junho)
    assert fake1.shutdown_called == 1
    assert out1.is_file() and out2.is_file()
    assert res1["status"] == "COMPLETED_AUDITED"
    assert res1["decision"] == "AGUARDAR"
    assert res1["orders_enabled"] is False
    assert res1["entry_permitted"] is False
    assert res1["fail_closed"] is True
    assert res1["seed"] == 42
    assert res1["wdo_costs_validated"] is False
    assert res1["total_written_rows"] == 30
    assert res1["parquet_sha256"] == res2["parquet_sha256"]

    # Valida compressão ZSTD, esquema e auditoria streaming independente
    pf = pq.ParquetFile(out1)
    assert list(pf.schema_arrow.names) == list(collector.REQUIRED_PARQUET_COLUMNS)
    assert pf.metadata.row_group(0).column(0).compression.upper() == "ZSTD"

    audit = collector.audit_win_m1_parquet(out1, expected_sha256=res1["parquet_sha256"])
    assert audit["integrity_ok"] is True
    assert audit["decision"] == "AGUARDAR"
    assert audit["total_rows"] == 30
    assert audit["duplicate_rows"] == 0
    assert audit["holdout_overlap_detected"] is False

    # Divergência de SHA-256 falha fechado
    with pytest.raises(collector.IntegrityAuditError) as exc_sha:
        collector.audit_win_m1_parquet(out1, expected_sha256="0" * 64)
    assert exc_sha.value.code == "sha256_mismatch"

    # Modo particionado year=YYYY/month=MM/data.parquet também funciona
    part_dir = tmp_path / "win_m1_part"
    fake3 = FakeMT5ReadOnly(rates=bars)
    res_part = collector.collect_and_audit_win_m1_mt5(
        symbol="WIN$N",
        output_path=part_dir,
        start_date="2026-05-01",
        end_date="2026-06-30",
        partitioned=True,
        config_dir=CONFIG_DIR,
        mt5_client=fake3,
    )
    assert res_part["partitioned"] is True
    assert (part_dir / "year=2026" / "month=05" / "data.parquet").is_file()
    assert (part_dir / "year=2026" / "month=06" / "data.parquet").is_file()

    # Auditoria streaming direta sobre o diretório particionado valida SHA-256 agregado e manifesto irmão
    part_audit = collector.audit_win_m1_parquet(part_dir, expected_sha256=res_part["parquet_sha256"])
    assert part_audit["partitioned"] is True
    assert part_audit["partitions_count"] == 2
    assert part_audit["manifest_sha256_verified"] is True
    assert part_audit["integrity_ok"] is True
    assert part_audit["total_rows"] == 30
    assert part_audit["clean_sessions_count"] == 2
    assert part_audit["holdout_overlap_detected"] is False


def test_detects_outside_regular_hours_duplicates_intraday_gaps_and_schema_errors(tmp_path: Path):
    """Regras 4 e 6: filtra fora de 09:00-18:25 BRT, detecta lacunas intradiárias, duplicatas e esquema inválido."""
    day = "2026-05-11"
    bars = [
        _make_bar(f"{day}T08:55:00-03:00", 134_000.0, 134_020.0, 133_990.0, 134_010.0),  # pré-abertura (fora)
        *_make_session_bars(day, start_hhmm="09:00", count=25, base_price=134_000.0),
        _make_bar(f"{day}T09:24:00-03:00", 134_050.0, 134_065.0, 134_035.0, 134_055.0),  # 1 duplicata (<= 5%)
        # Lacuna intradiária de 95 min (09:24 -> 11:00)
        *_make_session_bars(day, start_hhmm="11:00", count=10, base_price=134_100.0),
        _make_bar(f"{day}T18:26:00-03:00", 134_200.0, 134_220.0, 134_190.0, 134_210.0),  # pós-fechamento WIN (fora)
    ]
    out_pq = tmp_path / "win_m1_gaps.parquet"
    res = collector.collect_and_audit_win_m1_mt5(
        symbol="WIN$N",
        output_path=out_pq,
        start_date=day,
        end_date=day,
        config_dir=CONFIG_DIR,
        mt5_client=FakeMT5ReadOnly(rates=bars),
    )
    assert res["outside_regular_session_rows"] == 2
    assert res["duplicate_rows"] == 1
    assert res["total_written_rows"] == 35
    assert res["intraday_gaps_count"] == 1
    assert res["intraday_gaps"][0]["gap_minutes"] >= 90.0

    # Validação de esquema: Parquet sem colunas obrigatórias falha fechado
    bad_schema_pq = tmp_path / "bad_schema.parquet"
    pq.write_table(pa.table({"timestamp_brt": ["2026-05-11T09:00:00-03:00"], "close": [134_000.0]}), bad_schema_pq)
    with pytest.raises(collector.IntegrityAuditError) as exc_schema:
        collector.audit_win_m1_parquet(bad_schema_pq)
    assert exc_schema.value.code == "invalid_parquet_schema"

    # Auditoria independente detecta duplicata embutida diretamente em Parquet
    dup_table = pq.read_table(out_pq)
    dup_pq = tmp_path / "with_dup.parquet"
    pq.write_table(pa.concat_tables([dup_table.slice(0, 1), dup_table.slice(0, 1)]), dup_pq)
    dup_audit = collector.audit_win_m1_parquet(dup_pq)
    assert dup_audit["integrity_ok"] is False
    assert dup_audit["duplicate_rows"] == 1
    assert dup_audit["decision"] == "BLOQUEADO"


def test_bimonthly_rollover_marks_legitimate_roll_gap_and_blocks_invalid_3500pt_gap(tmp_path: Path):
    """Regra 4: roll gap >= 3500 pts em rolagem bimestral WIN (G,J,M,Q,V,Z) é documentado; fora de rolagem bloqueia."""
    # 1. Rolagem bimestral real WINJ26 -> WINM26: vencimento oficial quarta-feira 2026-04-15 (mês par J -> M)
    roll_bars = [
        *_make_session_bars("2026-04-15", start_hhmm="18:10", count=16, base_price=130_000.0),  # até 18:25
        # Salto de +4200 pts na abertura pós-vencimento (roll gap legítimo de juros/carry)
        *_make_session_bars("2026-04-16", start_hhmm="09:00", count=15, base_price=134_300.0),
    ]
    roll_pq = tmp_path / "win_m1_rollover.parquet"
    roll_res = collector.collect_and_audit_win_m1_mt5(
        symbol="WIN$N",
        output_path=roll_pq,
        start_date="2026-04-15",
        end_date="2026-04-16",
        config_dir=CONFIG_DIR,
        mt5_client=FakeMT5ReadOnly(rates=roll_bars),
    )
    assert roll_pq.is_file()
    assert roll_res["status"] == "COMPLETED_AUDITED"
    assert roll_res["invalid_inter_session_gaps_count"] == 0
    assert roll_res["rollover_events_count"] == 1
    ev = roll_res["rollover_events"][0]
    assert ev["expiry_date"] == "2026-04-15"
    assert ev["expiry_month_code"] == "J"
    assert ev["from_contract"] == "WINJ26"
    assert ev["to_contract"] == "WINM26"
    assert ev["classification"] == "roll_gap_legitimate"
    assert ev["abs_gap_pts"] >= 3500.0

    # Confirma marcação nas colunas do Parquet (is_rollover_window e is_expiry_critical_window >= 17:55)
    tbl = pq.read_table(roll_pq)
    assert any(tbl.column("is_rollover_window").to_pylist())
    assert any(tbl.column("is_expiry_critical_window").to_pylist())

    # 2. Gap >= 3500 pts FORA da janela de rolagem bimestral (maio = mês ímpar, sem vencimento WIN)
    # -> coloca pregão em quarentena (session_blocked=True, block_reason='inter_session_gap_ge_3500pts_outside_rollover')
    # sem mascarar como limpo e exclui automaticamente das consultas limpas de pesquisa/sinal!
    quarantine_gap_bars = [
        *_make_session_bars("2026-05-05", start_hhmm="18:10", count=16, base_price=135_000.0),
        *_make_session_bars("2026-05-06", start_hhmm="09:00", count=15, base_price=139_000.0),  # +4000 pts fora de rolagem
        *_make_session_bars("2026-05-07", start_hhmm="09:00", count=15, base_price=139_100.0),  # pregão limpo seguinte
    ]
    q_pq = tmp_path / "win_m1_quarantine_gap.parquet"
    q_log = tmp_path / "win_m1_quarantine_gap.manifest.json"
    q_res = collector.collect_and_audit_win_m1_mt5(
        symbol="WIN$N",
        output_path=q_pq,
        start_date="2026-05-05",
        end_date="2026-05-07",
        config_dir=CONFIG_DIR,
        log_path=q_log,
        mt5_client=FakeMT5ReadOnly(rates=quarantine_gap_bars),
    )
    assert q_pq.is_file()
    assert q_res["status"] == "COMPLETED_AUDITED"
    assert q_res["decision"] == "AGUARDAR"
    assert q_res["orders_enabled"] is False
    assert q_res["sessions_count"] == 3
    assert q_res["clean_sessions_count"] == 2
    assert q_res["eligible_sessions_for_mintrl"] == 2
    assert q_res["blocked_sessions_count"] == 1
    assert q_res["blocked_sessions"] == ["2026-05-06"]
    assert q_res["quarantined_sessions"]["2026-05-06"] == collector.INTER_SESSION_GAP_BLOCK_REASON
    assert q_res["clean_rows_count"] == 31
    assert q_res["blocked_rows_count"] == 15

    # Auditoria independente confirma quarentena e exclui da amostra útil (MinTRL)
    q_audit = collector.audit_win_m1_parquet(q_pq, expected_sha256=q_res["parquet_sha256"])
    assert q_audit["integrity_ok"] is True
    assert q_audit["clean_sessions_count"] == 2
    assert q_audit["eligible_sessions_for_mintrl"] == 2
    assert q_audit["blocked_sessions"] == ["2026-05-06"]
    assert q_audit["quarantined_sessions"]["2026-05-06"] == collector.INTER_SESSION_GAP_BLOCK_REASON

    # Consulta limpa exclui automaticamente 2026-05-06 (session_blocked=True)
    clean_rows = collector.query_clean_win_m1_bars(q_pq)
    assert len(clean_rows) == 31
    assert all(r["session_date"] != "2026-05-06" for r in clean_rows)

    # Se alguém tentar mascarar um gap >= 3500 pts fora de rolagem com session_blocked=False -> BLOQUEADO!
    masked_tbl = pq.read_table(q_pq)
    n_rows_m = masked_tbl.num_rows
    masked_tbl = masked_tbl.set_column(
        masked_tbl.schema.get_field_index("session_blocked"),
        "session_blocked",
        pa.array([False] * n_rows_m, type=pa.bool_()),
    ).set_column(
        masked_tbl.schema.get_field_index("block_reason"),
        "block_reason",
        pa.array([""] * n_rows_m, type=pa.string()),
    )
    masked_pq = tmp_path / "win_m1_masked_gap.parquet"
    pq.write_table(masked_tbl, masked_pq, compression="zstd")
    masked_audit = collector.audit_win_m1_parquet(masked_pq)
    assert masked_audit["integrity_ok"] is False
    assert masked_audit["decision"] == "BLOQUEADO"
    assert masked_audit["invalid_inter_session_gaps_count"] == 1

    # 3. Excesso de pregões bloqueados (>= 5 pregões com > 25% bloqueados) -> FAIL-CLOSED completo!
    excess_bars = [
        *_make_session_bars("2026-05-04", start_hhmm="18:10", count=16, base_price=135_000.0),
        *_make_session_bars("2026-05-05", start_hhmm="09:00", count=15, base_price=139_500.0),  # bloqueado 1
        *_make_session_bars("2026-05-06", start_hhmm="09:00", count=15, base_price=134_500.0),  # bloqueado 2
        *_make_session_bars("2026-05-07", start_hhmm="09:00", count=15, base_price=134_600.0),
        *_make_session_bars("2026-05-08", start_hhmm="09:00", count=15, base_price=134_700.0),
    ]
    excess_pq = tmp_path / "win_m1_excess_blocked.parquet"
    with pytest.raises(collector.IntegrityAuditError) as exc_excess:
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=excess_pq,
            start_date="2026-05-04",
            end_date="2026-05-08",
            config_dir=CONFIG_DIR,
            mt5_client=FakeMT5ReadOnly(rates=excess_bars),
        )
    assert exc_excess.value.code == "severe_integrity_failure"
    assert not excess_pq.exists()


def test_holdout_protection_blocks_collection_overwrite_and_audit(tmp_path: Path):
    """Regra 5: nunca lê nem sobrescreve a partição Holdout selada (2026-01-07..2026-03-13)."""
    # 1. Intervalo solicitado sobrepondo Holdout falha ANTES de inicializar o MT5
    fake = FakeMT5ReadOnly(rates=_make_session_bars("2026-03-10", count=10))
    out_pq = tmp_path / "win_m1_date_overlap.parquet"
    with pytest.raises(collector.HoldoutViolationError) as exc_overlap:
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=out_pq,
            start_date="2026-03-01",
            end_date="2026-03-31",
            config_dir=CONFIG_DIR,
            mt5_client=fake,
        )
    assert "requested_window" in exc_overlap.value.details
    assert fake.initialize_called == 0
    assert not out_pq.exists()

    # 2. Caminho de saída contendo 'holdout' é bloqueado
    holdout_path = tmp_path / "holdout" / "win_m1.parquet"
    with pytest.raises(collector.HoldoutViolationError):
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=holdout_path,
            start_date="2026-05-04",
            end_date="2026-05-05",
            config_dir=CONFIG_DIR,
            mt5_client=FakeMT5ReadOnly(rates=_make_session_bars("2026-05-04", count=10)),
        )

    # 3. No modo copy_rates_from_pos, barras retornadas dentro do Holdout abortam fail-closed
    leak_bars = _make_session_bars("2026-02-10", count=10)
    fake_pos = FakeMT5ReadOnly(rates=leak_bars)
    out_pos = tmp_path / "win_m1_pos_leak.parquet"
    with pytest.raises(collector.HoldoutViolationError):
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=out_pos,
            config_dir=CONFIG_DIR,
            mt5_client=fake_pos,
        )
    assert fake_pos.shutdown_called == 1
    assert not out_pos.exists()

    # 4. Arquivo existente contendo barra em Holdout não pode ser sobrescrito nem lido na auditoria
    sealed_pq = tmp_path / "existing_sealed.parquet"
    sealed_tbl = collector._rows_to_arrow_batch([{
        "timestamp_brt": "2026-02-10T10:00:00-03:00",
        "session_date": "2026-02-10",
        "open": 130_000.0,
        "high": 130_050.0,
        "low": 129_980.0,
        "close": 130_020.0,
        "tick_volume": 100,
        "real_volume": 1000,
        "spread": 5,
        "mt5_symbol": "WIN$N",
        "active_contract_b3": "WING26",
        "is_rollover_window": False,
        "is_expiry_critical_window": False,
    }])
    pq.write_table(sealed_tbl, sealed_pq, compression="zstd")
    orig_bytes = sealed_pq.read_bytes()

    with pytest.raises(collector.HoldoutViolationError):
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=sealed_pq,
            start_date="2026-05-04",
            end_date="2026-05-04",
            config_dir=CONFIG_DIR,
            mt5_client=FakeMT5ReadOnly(rates=_make_session_bars("2026-05-04", count=10)),
        )
    assert sealed_pq.read_bytes() == orig_bytes

    with pytest.raises(collector.HoldoutViolationError):
        collector.audit_win_m1_parquet(sealed_pq)


def test_fail_closed_mt5_errors_wdo_blocked_corrupt_ohlc_and_env_locks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Regra 2: fail-closed em MT5 offline, símbolo ausente, retorno vazio, WDO, OHLC inválido, fora de ordem e travas."""
    # 1. WDO bloqueado (validated=false) antes mesmo de inicializar MT5
    fake_wdo = FakeMT5ReadOnly(rates=_make_session_bars("2026-05-04", count=10))
    with pytest.raises(collector.ContractBlockedError):
        collector.collect_and_audit_win_m1_mt5(
            symbol="WDO$N",
            output_path=tmp_path / "wdo.parquet",
            start_date="2026-05-04",
            end_date="2026-05-04",
            config_dir=CONFIG_DIR,
            mt5_client=fake_wdo,
        )
    assert fake_wdo.initialize_called == 0
    assert not (tmp_path / "wdo.parquet").exists()

    # 2. Terminal MT5 falha em initialize()
    log_init = tmp_path / "init_fail.manifest.json"
    with pytest.raises(collector.IntegrityAuditError) as exc_init:
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=tmp_path / "init_fail.parquet",
            start_date="2026-05-04",
            end_date="2026-05-04",
            config_dir=CONFIG_DIR,
            log_path=log_init,
            mt5_client=FakeMT5ReadOnly(init_ok=False),
        )
    assert exc_init.value.code == "mt5_initialize_failed"
    assert json.loads(log_init.read_text(encoding="utf-8"))["decision"] == "BLOQUEADO"

    # 3. symbol_select retorna False (garante shutdown() no finally)
    fake_sel = FakeMT5ReadOnly(init_ok=True, select_ok=False)
    with pytest.raises(collector.IntegrityAuditError) as exc_sel:
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=tmp_path / "sel_fail.parquet",
            start_date="2026-05-04",
            end_date="2026-05-04",
            config_dir=CONFIG_DIR,
            mt5_client=fake_sel,
        )
    assert exc_sel.value.code == "mt5_symbol_select_failed"
    assert fake_sel.shutdown_called == 1

    # 4. Retorno vazio do MT5
    fake_empty = FakeMT5ReadOnly(rates=[])
    with pytest.raises(collector.IntegrityAuditError) as exc_empty:
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=tmp_path / "empty.parquet",
            start_date="2026-05-04",
            end_date="2026-05-04",
            config_dir=CONFIG_DIR,
            mt5_client=fake_empty,
        )
    assert exc_empty.value.code == "empty_mt5_rates"
    assert fake_empty.shutdown_called == 1
    assert not (tmp_path / "empty.parquet").exists()

    # 5. Timestamps fora de ordem -> falha imediata
    ooo_bars = [
        _make_bar("2026-05-04T09:05:00-03:00", 134_000.0, 134_020.0, 133_980.0, 134_010.0),
        _make_bar("2026-05-04T09:03:00-03:00", 134_010.0, 134_030.0, 133_990.0, 134_020.0),
    ]
    with pytest.raises(collector.IntegrityAuditError) as exc_ooo:
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=tmp_path / "ooo.parquet",
            start_date="2026-05-04",
            end_date="2026-05-04",
            config_dir=CONFIG_DIR,
            mt5_client=FakeMT5ReadOnly(rates=ooo_bars),
        )
    assert exc_ooo.value.code == "out_of_order_timestamps"

    # 6. OHLC inválido (high < low) -> falha grave de integridade
    bad_ohlc = [
        *_make_session_bars("2026-05-04", count=5),
        _make_bar("2026-05-04T09:10:00-03:00", 134_000.0, 133_900.0, 134_100.0, 134_000.0),
    ]
    with pytest.raises(collector.IntegrityAuditError) as exc_ohlc:
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=tmp_path / "bad_ohlc.parquet",
            start_date="2026-05-04",
            end_date="2026-05-04",
            config_dir=CONFIG_DIR,
            mt5_client=FakeMT5ReadOnly(rates=bad_ohlc),
        )
    assert exc_ohlc.value.code == "severe_integrity_failure"
    assert not (tmp_path / "bad_ohlc.parquet").exists()

    # 7. Violação das travas ambientais permanentes aborta imediatamente
    monkeypatch.setenv("PRUMO_ORDERS_ENABLED", "true")
    with pytest.raises(RuntimeError, match="Violação de travas permanentes"):
        collector.collect_and_audit_win_m1_mt5(
            symbol="WIN$N",
            output_path=tmp_path / "locked.parquet",
            config_dir=CONFIG_DIR,
            mt5_client=FakeMT5ReadOnly(rates=_make_session_bars("2026-05-04", count=5)),
        )


def test_cli_script_audit_only_and_fail_closed_exit_codes(tmp_path: Path):
    """Valida a CLI scripts/collect_win_m1_mt5.py em modo --audit-only e saída fail-closed."""
    cli_path = REPO_ROOT / "scripts" / "collect_win_m1_mt5.py"
    spec = importlib.util.spec_from_file_location("collect_win_m1_mt5", cli_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    pq_path = tmp_path / "cli_win_m1.parquet"
    manifest = collector.collect_and_audit_win_m1_mt5(
        symbol="WIN$N",
        output_path=pq_path,
        start_date="2026-05-04",
        end_date="2026-05-04",
        config_dir=CONFIG_DIR,
        mt5_client=FakeMT5ReadOnly(rates=_make_session_bars("2026-05-04", count=10)),
    )

    rc_ok = mod.main(["--audit-only", "--output", str(pq_path), "--expected-sha256", manifest["parquet_sha256"]])
    assert rc_ok == 0

    rc_missing = mod.main(["--audit-only", "--output", str(tmp_path / "nao_existe.parquet")])
    assert rc_missing == 2

    rc_wdo = mod.main(["--symbol", "WDO$N", "--start", "2026-05-04", "--end", "2026-05-04", "--output", str(tmp_path / "wdo.parquet")])
    assert rc_wdo == 2


def _load_export_mt5_module():
    exp_path = REPO_ROOT / "tools" / "export_mt5_parquets.py"
    spec = importlib.util.spec_from_file_location("export_mt5_parquets_marco2", exp_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_tools_export_mt5_parquets_monthly_zstd_broker_brt_sha256_and_wdo_blocked(tmp_path: Path):
    """Testa tools/export_mt5_parquets.py com mocks MT5: paginação mensal, MT5_BROKER_BRT, ZSTD, SHA-256 e WDO BLOQUEADO."""
    exp_mod = _load_export_mt5_module()

    win_bars = [
        *_make_session_bars("2026-04-15", start_hhmm="18:10", count=16, base_price=130_000.0),
        _make_bar("2026-04-15T18:25:00-03:00", 130_050.0, 130_065.0, 130_035.0, 130_055.0),  # duplicata (<= 5%)
        # Roll gap bimestral legítimo (+4100 pts) em WINJ26 -> WINM26
        *_make_session_bars("2026-04-16", start_hhmm="09:00", count=15, base_price=134_200.0),
        *_make_session_bars("2026-05-04", start_hhmm="09:00", count=15, base_price=134_500.0),
        _make_bar("2026-05-04T18:30:00-03:00", 134_600.0, 134_620.0, 134_580.0, 134_610.0),  # fora 09:00-18:25
    ]
    wdo_bars = _make_session_bars("2026-05-04", start_hhmm="09:00", count=12, base_price=5_500.0)

    class MultiSymFakeMT5(FakeMT5ReadOnly):
        def __init__(self) -> None:
            super().__init__(init_ok=True, select_ok=True, rates=[])
            self._by_sym = {"WIN$N": win_bars, "WDO$N": wdo_bars}

        def copy_rates_range(self, symbol: str, timeframe: int, dt_from: datetime, dt_to: datetime):
            self.range_calls.append((symbol, timeframe, dt_from, dt_to))
            t0 = int(dt_from.replace(tzinfo=timezone.utc).timestamp())
            t1 = int(dt_to.replace(tzinfo=timezone.utc).timestamp())
            return [r for r in self._by_sym.get(symbol, []) if t0 <= int(r["time"]) <= t1]

    out_dir_1 = tmp_path / "run1"
    out_dir_2 = tmp_path / "run2"
    fake1 = MultiSymFakeMT5()
    m1 = exp_mod.export_mt5_m1_parquets(
        symbols=["WIN$N", "WDO$N"],
        out_dir=out_dir_1,
        start_date="2026-04-01",
        end_date="2026-05-31",
        source_timezone="MT5_BROKER_BRT",
        config_dir=CONFIG_DIR,
        mt5_client=fake1,
    )
    fake2 = MultiSymFakeMT5()
    m2 = exp_mod.export_mt5_m1_parquets(
        symbols=["WIN$N", "WDO$N"],
        out_dir=out_dir_2,
        start_date="2026-04-01",
        end_date="2026-05-31",
        source_timezone="MT5_BROKER_BRT",
        config_dir=CONFIG_DIR,
        mt5_client=fake2,
    )

    assert len(fake1.range_calls) == 4  # 2 meses x 2 símbolos
    assert fake1.shutdown_called == 1
    assert m1["status"] == "COMPLETED_AUDITED"
    assert m1["decision"] == "AGUARDAR"
    assert m1["orders_enabled"] is False
    assert m1["wdo_costs_validated"] is False
    assert m1["wdo_decision"] == "MANTER_BLOQUEADO"
    assert m1["ram_rss_mb"] < 2560.0

    # WIN particionado em abril e maio, determinístico, ZSTD, timestamp_brt explícito -03:00
    win_info = m1["symbols"]["WIN$N"]
    assert win_info["partitions_count"] == 2
    assert win_info["duplicates_discarded"] == 1
    assert win_info["outside_regular_session_discarded"] == 1
    assert win_info["rollover_events_count"] == 1
    assert win_info["decision"] == "AGUARDAR"
    assert win_info["combined_sha256"] == m2["symbols"]["WIN$N"]["combined_sha256"]

    apr_pq = out_dir_1 / "WIN$N" / "year=2026" / "month=04" / "data.parquet"
    assert apr_pq.is_file()
    pf = pq.ParquetFile(apr_pq)
    assert pf.metadata.row_group(0).column(0).compression.upper() == "ZSTD"
    assert pf.schema_arrow.metadata[b"source_timezone"] == b"MT5_BROKER_BRT"
    assert pf.schema_arrow.metadata[b"target_timezone"] == b"America/Sao_Paulo (-03:00)"
    ts_sample = pq.read_table(apr_pq, columns=["timestamp_brt"]).column(0).to_pylist()
    assert all(str(t).endswith("-03:00") for t in ts_sample)

    # WDO permanece estritamente BLOQUEADO (costs_validated=False)
    wdo_info = m1["symbols"]["WDO$N"]
    assert wdo_info["costs_validated"] is False
    assert wdo_info["decision"] == "BLOQUEADO"

    # Leitura e auditoria da partição no núcleo Python 3.15 (mt5_parquet_ingest com chunks + projeção)
    clean_bars, audit_m = mt5_parquet_ingest.load_and_audit_mt5_parquet(
        apr_pq,
        symbol_override="WIN$N",
        source_timezone="UTC",
        chunk_size=10,
    )
    assert audit_m["integrity_ok"] is True
    assert audit_m["rollover_events_count"] == 1
    assert audit_m["invalid_inter_session_gaps_count"] == 0
    assert len(clean_bars) == 31


def test_tools_export_mt5_parquets_fail_closed_cases(tmp_path: Path):
    """Testa fail-closed em tools/export_mt5_parquets.py: init falso, vazio, gap >=3500 fora de rolagem e Holdout."""
    exp_mod = _load_export_mt5_module()

    # 1. initialize() falso
    with pytest.raises(exp_mod.MT5ExportFailClosedError) as e_init:
        exp_mod.export_mt5_m1_parquets(
            symbols=["WIN$N"],
            out_dir=tmp_path / "f_init",
            start_date="2026-05-01",
            end_date="2026-05-31",
            mt5_client=FakeMT5ReadOnly(init_ok=False),
        )
    assert e_init.value.code == "mt5_initialize_failed"
    assert json.loads((tmp_path / "f_init" / "export_manifest.json").read_text(encoding="utf-8"))["operational_decision"] == "AGUARDAR"

    # 2. Retorno vazio
    with pytest.raises(exp_mod.MT5ExportFailClosedError) as e_empty:
        exp_mod.export_mt5_m1_parquets(
            symbols=["WIN$N"],
            out_dir=tmp_path / "f_empty",
            start_date="2026-05-01",
            end_date="2026-05-31",
            mt5_client=FakeMT5ReadOnly(rates=[]),
        )
    assert e_empty.value.code == "empty_mt5_rates"

    # 3. Gap >= 3500 pts fora de rolagem no exporter -> coloca pregão em quarentena (session_blocked=True);
    # excesso de pregões bloqueados (>= 5 pregões com > 25% bloqueados) mantém fail-closed completo
    q_gap_exp = [
        *_make_session_bars("2026-05-05", start_hhmm="18:10", count=16, base_price=135_000.0),
        *_make_session_bars("2026-05-06", start_hhmm="09:00", count=15, base_price=139_100.0),
        *_make_session_bars("2026-05-07", start_hhmm="09:00", count=15, base_price=139_200.0),
    ]
    res_q_exp = exp_mod.export_mt5_m1_parquets(
        symbols=["WIN$N"],
        out_dir=tmp_path / "f_gap_quarantine",
        start_date="2026-05-05",
        end_date="2026-05-07",
        mt5_client=FakeMT5ReadOnly(rates=q_gap_exp),
    )
    win_q = res_q_exp["symbols"]["WIN$N"]
    assert win_q["blocked_sessions"] == ["2026-05-06"]
    assert win_q["clean_sessions_count"] == 2
    assert win_q["eligible_sessions_for_mintrl"] == 2
    assert win_q["quarantined_sessions"]["2026-05-06"] == exp_mod.INTER_SESSION_GAP_BLOCK_REASON

    excess_exp = [
        *_make_session_bars("2026-05-04", start_hhmm="18:10", count=16, base_price=135_000.0),
        *_make_session_bars("2026-05-05", start_hhmm="09:00", count=15, base_price=139_500.0),
        *_make_session_bars("2026-05-06", start_hhmm="09:00", count=15, base_price=134_500.0),
        *_make_session_bars("2026-05-07", start_hhmm="09:00", count=15, base_price=134_600.0),
        *_make_session_bars("2026-05-08", start_hhmm="09:00", count=15, base_price=134_700.0),
    ]
    with pytest.raises(exp_mod.MT5ExportFailClosedError) as e_gap:
        exp_mod.export_mt5_m1_parquets(
            symbols=["WIN$N"],
            out_dir=tmp_path / "f_gap",
            start_date="2026-05-04",
            end_date="2026-05-08",
            mt5_client=FakeMT5ReadOnly(rates=excess_exp),
        )
    assert e_gap.value.code == "severe_integrity_failure"
    assert not (tmp_path / "f_gap" / "WIN$N" / "year=2026" / "month=05" / "data.parquet").exists()

    # 4. Janela sobrepondo Holdout selado -> bloqueio antes de inicializar MT5
    fake_h = FakeMT5ReadOnly(rates=_make_session_bars("2026-02-10", count=10))
    with pytest.raises(exp_mod.MT5ExportFailClosedError) as e_h:
        exp_mod.export_mt5_m1_parquets(
            symbols=["WIN$N"],
            out_dir=tmp_path / "f_holdout",
            start_date="2026-02-01",
            end_date="2026-02-28",
            mt5_client=fake_h,
        )
    assert e_h.value.code == "holdout_partition_violation"
    assert fake_h.initialize_called == 0


def test_read_layer_duckdb_chunks_projection_holdout_guard_and_3500pt_gap_block(tmp_path: Path):
    """Testa market_store (chunks DuckDB + projeção + Holdout flag auditada) e mt5_parquet_ingest (Holdout + gap 3500)."""
    # 1. Cria store particionado contendo 1 pregão no Holdout (2026-02-10) e 1 fora (2026-05-04)
    csv_path = tmp_path / "win_mixed.csv"
    lines = ["timestamp,open,high,low,close,volume"]
    for day_iso, base in (("2026-02-10", 128_000.0), ("2026-05-04", 135_000.0)):
        dt = datetime.fromisoformat(f"{day_iso}T09:00:00-03:00")
        for i in range(35):
            px = base + i * 5.0
            lines.append(f"{dt.isoformat()},{px},{px+15},{px-15},{px+5},1000")
            dt += timedelta(minutes=1)
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    store_root = tmp_path / "pq_store"
    market_store.ingest_csv_to_partitioned_parquet(csv_path, "WIN", store_root, min_bars_per_session=30)

    # Leitura fora do Holdout com projeção reduzida e chunks pequenos funciona
    chunks = list(
        market_store.iter_clean_bars_chunks(
            store_root,
            "WIN",
            start_date="2026-05-01",
            end_date="2026-05-31",
            columns=("timestamp", "close"),
            chunk_size=10,
        )
    )
    assert len(chunks) >= 1
    flat = [b for ch in chunks for b in ch]
    assert len(flat) == 35
    assert set(flat[0].keys()) == {"timestamp", "close"}

    # Leitura acidental sobre o Holdout (com ou sem filtro de data) BLOQUEIA fail-closed!
    with pytest.raises(holdout_guard.HoldoutAccessError):
        market_store.query_clean_bars(store_root, "WIN", start_date="2026-02-01", end_date="2026-02-28")
    with pytest.raises(holdout_guard.HoldoutAccessError):
        market_store.query_clean_bars(store_root, "WIN")  # sem filtro de data também tenta ler 2026-02-10!

    # Flag explícita sem motivo suficiente ainda bloqueia
    with pytest.raises(holdout_guard.HoldoutAccessError):
        market_store.query_clean_bars(
            store_root,
            "WIN",
            start_date="2026-02-01",
            end_date="2026-02-28",
            allow_sealed_holdout_once=True,
            holdout_audit_reason="curto",
        )

    # Flag explícita + justificativa auditada (>= 15 chars) libera avaliação única e registra log JSONL
    audit_log = tmp_path / "holdout_access_audit.jsonl"
    h_bars = market_store.query_clean_bars(
        store_root,
        "WIN",
        start_date="2026-02-01",
        end_date="2026-02-28",
        allow_sealed_holdout_once=True,
        holdout_audit_reason="Avaliacao unica final pre-registrada HYP-WIN-TEST-001-v1",
        holdout_audit_log_path=audit_log,
    )
    assert len(h_bars) == 35
    assert audit_log.is_file()
    logged = json.loads(audit_log.read_text(encoding="utf-8").splitlines()[0])
    assert logged["authorized_single_evaluation"] is True
    assert logged["orders_enabled"] is False

    # 2. mt5_parquet_ingest coloca pregão com gap >= 3500 pts fora de rolagem em quarentena e exclui de clean_bars
    gap_pq = tmp_path / "WIN$N_gap_quarantine.parquet"
    gap_rows = [
        *_make_session_bars("2026-05-05", start_hhmm="18:10", count=16, base_price=135_000.0),
        *_make_session_bars("2026-05-06", start_hhmm="09:00", count=15, base_price=139_200.0),
        *_make_session_bars("2026-05-07", start_hhmm="09:00", count=15, base_price=139_300.0),
    ]
    tbl_gap = pa.Table.from_pydict({
        "time": [r["time"] for r in gap_rows],
        "open": [r["open"] for r in gap_rows],
        "high": [r["high"] for r in gap_rows],
        "low": [r["low"] for r in gap_rows],
        "close": [r["close"] for r in gap_rows],
        "tick_volume": [r["tick_volume"] for r in gap_rows],
        "spread": [r["spread"] for r in gap_rows],
        "real_volume": [r["real_volume"] for r in gap_rows],
    })
    pq.write_table(tbl_gap, gap_pq, compression="zstd")
    clean_bars_q, m_gap = mt5_parquet_ingest.load_and_audit_mt5_parquet(
        gap_pq,
        symbol_override="WIN$N",
        source_timezone="MT5_BROKER_BRT",
    )
    assert m_gap["integrity_ok"] is True
    assert m_gap["decision"] == "AGUARDAR"
    assert m_gap["blocked_sessions"] == ["2026-05-06"]
    assert m_gap["clean_sessions_count"] == 2
    assert m_gap["eligible_sessions_for_mintrl"] == 2
    assert m_gap["quarantined_sessions"]["2026-05-06"] == mt5_parquet_ingest.INTER_SESSION_GAP_BLOCK_REASON
    assert m_gap["quarantined_inter_session_gaps_count"] == 1
    assert len(clean_bars_q) == 31
    assert all(b["session_date"] != "2026-05-06" for b in clean_bars_q)

    # 3. market_store também coloca em quarentena pregão com gap >= 3500 pts e exclui em query_clean_bars
    csv_q = tmp_path / "win_gap_q.csv"
    q_lines = ["timestamp,open,high,low,close,volume"]
    for day_iso, base in (("2026-05-05", 135_000.0), ("2026-05-06", 139_500.0), ("2026-05-07", 139_600.0)):
        dt = datetime.fromisoformat(f"{day_iso}T09:00:00-03:00")
        for i in range(35):
            px = base + i * 5.0
            q_lines.append(f"{dt.isoformat()},{px},{px+15},{px-15},{px+5},1000")
            dt += timedelta(minutes=1)
    csv_q.write_text("\n".join(q_lines) + "\n", encoding="utf-8")
    q_store = tmp_path / "pq_store_gap_q"
    ing_q = market_store.ingest_csv_to_partitioned_parquet(csv_q, "WIN", q_store, min_bars_per_session=30)
    assert ing_q["blocked_sessions"] == ["2026-05-06"]
    assert ing_q["clean_sessions_count"] == 2
    clean_ms = market_store.query_clean_bars(q_store, "WIN", start_date="2026-05-01", end_date="2026-05-31")
    assert len(clean_ms) == 70
    assert all(not b["timestamp"].startswith("2026-05-06") for b in clean_ms)

    # Checa orçamento de hardware (Celeron 6305 / 8 GB RAM)
    mem = hardware_budget.enforce_memory_budget(context="marco2_offline_test_check")
    assert mem["within_budget"] is True
    assert hardware_budget.clamp_workers(8) <= 2

