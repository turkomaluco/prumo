"""Auditoria e invariantes do Trial Ledger WIN + sensibilidade de quarentena (Ciclo 80).

Cobre sob seed=42, fail_closed=true, orders_enabled=false, WDO.costs_validated=false:
0. Limite real de barras e paginação do coletor/ingestão MT5 (`DEFAULT_MAX_BARS_PER_CHUNK = 49_999`,
   `DEFAULT_BATCH_SIZE = 10_000`, paginação mensal via `iter_monthly_windows`).
1. Invariante 1 do Ledger WIN: monotonicidade estrita de `global_n_trials` entre snapshots cronológicos.
2. Invariante 2 do Ledger WIN: cobertura de piso `global_n_trials >= distinct trial_ids`.
3. Invariante 3 do Ledger WIN: classificação de `trial_id` duplicado por hash canônico de
   `(params, seed, janela, dataset_sha256)` — deduplicando cópias idempotentes e bloqueando conflitos
   em fail-closed (`ValueError` por padrão; `BLOQUEADO` quando `fail_on_duplicate_conflict=False`).
4. Invariante 4 do Ledger WIN: reprodução independente de `N` diretamente dos bancos SQLite reais
   em `mode=ro` (zero mutação de bytes, SHA-256 idêntico) batendo exatamente com o consolidador.
5. Checagem de sensibilidade de quarentena (com e sem `2026-10-05`, `2026-10-26` e `2026-11-27`
   quando aplicável): em dados reais `win_m1_partitioned`, avalia apenas `train_cpcv` ex-Holdout
   (`2026-08-07..2026-11-18`) e comprova bloqueio fail-closed de `2026-11-27` (Holdout selado
   `expanded_m1_win`); em fixture sintética isolada, exercita as 3 datas sem tocar no Holdout.
"""
from __future__ import annotations

import json
import math
import sqlite3
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prumo_engine import (
    hardware_budget,
    holdout_guard,
    mt5_parquet_ingest,
    research_ledger,
    win_m1_mt5_collector as collector,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_CAMPAIGNS_ROOT = REPO_ROOT / "data" / "research_campaigns"
REAL_PARTITIONED_WIN = REPO_ROOT / "data" / "mt5_raw" / "win_m1_partitioned"
BRT = timezone(timedelta(hours=-3))


def _seed_campaign_db(
    monkeypatch: pytest.MonkeyPatch,
    db_dir: Path,
    *,
    hypothesis_id: str,
    signal_family: str,
    trials: list[dict[str, Any]],
    symbol: str = "WIN",
) -> Path:
    db_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PRUMO_DATA_DIR", str(db_dir))
    research_ledger.initialize_research_ledger_storage()
    if research_ledger.get_hypothesis(hypothesis_id) is None:
        research_ledger.register_hypothesis({
            "hypothesis_id": hypothesis_id,
            "symbol": symbol,
            "signal_family": signal_family,
            "timeframe": "5m",
            "economic_rationale": "Teste de governanca e invariantes do Trial Ledger WIN sob seed 42.",
            "expected_horizon_bars": 12,
            "pre_cost_edge_claim": "Validacao deterministica somente leitura sem promocao de ordens.",
            "cost_profile_broker": "inter",
            "dataset_sha256": "b" * 64,
            "seed": 42,
            "parameter_bounds": {"k": [1.0, 3.0]},
        })
    for item in trials:
        payload: dict[str, Any] = {
            "hypothesis_id": hypothesis_id,
            "symbol": symbol,
            "costs_validated": True,
            "gross_pnl_brl": float(item.get("gross_pnl_brl", -25.0)),
            "total_fees_brl": float(item.get("total_fees_brl", 10.0)),
            "net_pnl_brl": float(item.get("net_pnl_brl", -35.0)),
            "stress_2x_net_pnl_brl": float(item.get("stress_2x_net_pnl_brl", -60.0)),
            "trades_count": int(item.get("trades_count", 30)),
            "oos_sample_n": int(item.get("oos_sample_n", 30)),
            "sharpe": item.get("sharpe"),
            "psr": 0.25,
            "dsr": 0.10,
            "min_trl": 500,
            "min_trl_sufficient": False,
            "cpcv_positive_rate": 0.35,
            "pbo": 0.50,
            "edge_decay_detected": False,
            "seed": int(item.get("seed", 42)),
            "params": item.get("params", {"k": 1.5}),
            "window_start": str(item.get("window_start", "2026-08-07")),
            "window_end": str(item.get("window_end", "2026-11-18")),
        }
        for opt_key in ("trial_id", "cumulative_n_trials", "dataset_sha256", "created_at"):
            if opt_key in item:
                payload[opt_key] = item[opt_key]
        research_ledger.record_trial(payload)
    return db_dir / "prumo.sqlite3"


def _compute_intra_m1_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Calcula estatísticas intradiárias puramente em log-retornos/bps (sem preço bruto para tick/slippage)."""
    ordered = sorted(rows, key=lambda r: str(r["timestamp_brt"]))
    sessions = sorted({str(r["session_date"]) for r in ordered})
    intra_rets_bps: list[float] = []
    ranges_bps: list[float] = []
    prev_day: str | None = None
    prev_close: float | None = None
    for r in ordered:
        day = str(r["session_date"])
        op = float(r["open"])
        hi = float(r["high"])
        lo = float(r["low"])
        cl = float(r["close"])
        if op > 0:
            ranges_bps.append(((hi - lo) / op) * 10_000.0)
        if prev_day == day and prev_close is not None and prev_close > 0 and cl > 0:
            intra_rets_bps.append(math.log(cl / prev_close) * 10_000.0)
        prev_day = day
        prev_close = cl
    return {
        "sessions_count": len(sessions),
        "bars_count": len(ordered),
        "intra_m1_std_bps": round(statistics.stdev(intra_rets_bps), 4) if len(intra_rets_bps) >= 2 else 0.0,
        "intra_m1_mean_range_bps": round(statistics.fmean(ranges_bps), 4) if ranges_bps else 0.0,
    }


def test_collector_real_max_bars_and_pagination_constants() -> None:
    """Confirma os limites reais do coletor/ingestão MT5 (49.999 barras/bloco e paginação mensal)."""
    assert collector.DEFAULT_MAX_BARS_PER_CHUNK == 49_999
    assert collector.DEFAULT_BATCH_SIZE == 10_000
    assert hardware_budget.clamp_workers(8) <= 2

    windows = list(collector.iter_monthly_windows(date(2026, 8, 7), date(2026, 11, 18)))
    assert len(windows) == 4
    assert windows[0][0].date() == date(2026, 8, 7)
    assert windows[0][1].date() == date(2026, 8, 31)
    assert windows[-1][0].date() == date(2026, 11, 1)
    assert windows[-1][1].date() == date(2026, 11, 18)

    # Limite padrão de chunk DuckDB em mt5_parquet_ingest
    import inspect
    sig = inspect.signature(mt5_parquet_ingest.load_and_audit_mt5_parquet)
    assert sig.parameters["chunk_size"].default == 10_000


def test_win_ledger_invariant_1_monotonicity_across_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invariante 1: N global é estritamente não-decrescente entre snapshots cronológicos."""
    # A) Cenário sintético com resets locais entre snapshots incrementais
    camp_root = tmp_path / "mono_campaigns"
    db1 = _seed_campaign_db(
        monkeypatch,
        camp_root / "snap_01",
        hypothesis_id="HYP-WIN-MONO-001-v1",
        signal_family="mono_a",
        trials=[{"trial_id": "trl-m1", "sharpe": -0.2, "cumulative_n_trials": 3}],
    )
    db2 = _seed_campaign_db(
        monkeypatch,
        camp_root / "snap_02",
        hypothesis_id="HYP-WIN-MONO-002-v1",
        signal_family="mono_b",
        trials=[
            {"trial_id": "trl-m2", "sharpe": -0.1, "cumulative_n_trials": 1},
            {"trial_id": "trl-m3", "sharpe": 0.05, "cumulative_n_trials": 2},
        ],
    )
    db3 = _seed_campaign_db(
        monkeypatch,
        camp_root / "snap_03",
        hypothesis_id="HYP-WIN-MONO-003-v1",
        signal_family="mono_c",
        trials=[{"trial_id": "trl-m4", "sharpe": None, "cumulative_n_trials": 1}],
    )

    prev_n = 0
    prev_rows = 0
    prev_sharpes = 0
    for prefix in ([db1], [db1, db2], [db1, db2, db3]):
        snap = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=None,
            include_active_db=False,
            extra_db_paths=prefix,
        )
        assert snap["global_n_trials"] >= prev_n
        assert snap["unique_recorded_rows"] >= prev_rows
        assert snap["sharpe_history_count"] >= prev_sharpes
        assert snap["decision"] == "AGUARDAR"
        assert snap["orders_enabled"] is False
        prev_n = snap["global_n_trials"]
        prev_rows = snap["unique_recorded_rows"]
        prev_sharpes = snap["sharpe_history_count"]
    assert prev_n == 6  # 3 + 2 + 1

    # B) Snapshots cronológicos sobre os bancos reais de data/research_campaigns
    if REAL_CAMPAIGNS_ROOT.is_dir():
        full = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=REAL_CAMPAIGNS_ROOT,
            include_active_db=False,
        )
        ordered_paths = [Path(entry["db_path"]) for entry in full["databases_scanned"]]
        last_n = 0
        last_rows = 0
        for idx in range(1, len(ordered_paths) + 1):
            snap_real = research_ledger.consolidate_global_trial_ledger(
                symbol="WIN",
                campaigns_root=None,
                include_active_db=False,
                extra_db_paths=ordered_paths[:idx],
            )
            assert snap_real["global_n_trials"] >= last_n
            assert snap_real["unique_recorded_rows"] >= last_rows
            last_n = snap_real["global_n_trials"]
            last_rows = snap_real["unique_recorded_rows"]
        assert last_n == full["global_n_trials"]


def test_win_ledger_invariant_2_floor_coverage_ge_distinct_trials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invariante 2: cobertura de piso global_n_trials >= quantidade de trial_ids distintos."""
    camp_root = tmp_path / "floor_campaigns"
    _seed_campaign_db(
        monkeypatch,
        camp_root / "camp_a",
        hypothesis_id="HYP-WIN-FLOOR-001-v1",
        signal_family="floor_a",
        trials=[
            {"trial_id": "trl-f1", "sharpe": -0.3, "cumulative_n_trials": 1},
            {"trial_id": "trl-f2", "sharpe": -0.2, "cumulative_n_trials": 2},
        ],
    )
    _seed_campaign_db(
        monkeypatch,
        camp_root / "camp_b",
        hypothesis_id="HYP-WIN-FLOOR-002-v1",
        signal_family="floor_b",
        trials=[
            {"trial_id": "trl-f3", "sharpe": -0.1, "cumulative_n_trials": 1},
            {"trial_id": "trl-f4", "sharpe": 0.0, "cumulative_n_trials": 2},
            {"trial_id": "trl-f5", "sharpe": 0.1, "cumulative_n_trials": 3},
        ],
    )
    res = research_ledger.consolidate_global_trial_ledger(
        symbol="WIN",
        campaigns_root=camp_root,
        include_active_db=False,
    )
    assert res["unique_recorded_rows"] == 5
    assert res["global_n_trials"] >= res["unique_recorded_rows"]
    assert res["global_n_trials"] == 5

    if REAL_CAMPAIGNS_ROOT.is_dir():
        real_res = research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=REAL_CAMPAIGNS_ROOT,
            include_active_db=False,
        )
        assert real_res["global_n_trials"] >= real_res["unique_recorded_rows"]
        assert real_res["unique_recorded_rows"] >= 55
        assert real_res["global_n_trials"] >= 89
        assert real_res["approved_paper_count"] == 0
        assert real_res["decision"] == "AGUARDAR"
        assert real_res["orders_enabled"] is False


@pytest.mark.parametrize(
    "conflict_field,conflict_value",
    [
        ("params", {"k": 2.5}),
        ("seed", 99),
        ("window_end", "2026-10-30"),
    ],
)
def test_win_ledger_invariant_3_duplicate_trial_id_classification_blocks_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    conflict_field: str,
    conflict_value: Any,
) -> None:
    """Invariante 3: trial_id duplicado idêntico é deduplicado; divergência em params/seed/janela bloqueia."""
    camp_root = tmp_path / f"dup_{conflict_field}"
    base_trial = {
        "trial_id": "trl-shared-win-001",
        "sharpe": -0.15,
        "cumulative_n_trials": 1,
        "seed": 42,
        "params": {"k": 1.5},
        "window_start": "2026-08-07",
        "window_end": "2026-11-18",
    }

    # DB 1 + DB 2 com exatamente os mesmos (params, seed, janela): duplicata idempotente permitida
    db1 = _seed_campaign_db(
        monkeypatch,
        camp_root / "camp_orig",
        hypothesis_id="HYP-WIN-DUP-001-v1",
        signal_family="dup_fam",
        trials=[base_trial],
    )
    db2 = _seed_campaign_db(
        monkeypatch,
        camp_root / "camp_idempotent_copy",
        hypothesis_id="HYP-WIN-DUP-001-v1",
        signal_family="dup_fam",
        trials=[dict(base_trial)],
    )
    ok_res = research_ledger.consolidate_global_trial_ledger(
        symbol="WIN",
        campaigns_root=None,
        include_active_db=False,
        extra_db_paths=[db1, db2],
    )
    assert ok_res["unique_recorded_rows"] == 1
    assert ok_res["global_n_trials"] == 1
    assert ok_res["duplicate_idempotent_count"] == 1
    assert ok_res["duplicate_conflict_count"] == 0
    assert ok_res["duplicate_conflict_detected"] is False
    assert ok_res["decision"] == "AGUARDAR"
    assert ok_res["orders_enabled"] is False

    # DB 3 reutiliza o mesmo trial_id com hash divergente em params/seed/janela -> bloqueio fail-closed!
    if conflict_field == "seed":
        # record_trial exige seed=42; simulamos banco externo/legado adulterado com seed divergente
        db3_dir = camp_root / "camp_conflict"
        db3 = _seed_campaign_db(
            monkeypatch,
            db3_dir,
            hypothesis_id="HYP-WIN-DUP-001-v1",
            signal_family="dup_fam",
            trials=[dict(base_trial)],
        )
        con = sqlite3.connect(db3)
        try:
            con.execute("DROP TRIGGER IF EXISTS trg_trial_ledger_no_update")
            con.execute(
                "UPDATE research_trial_ledger SET seed = ? WHERE trial_id = ?",
                (int(conflict_value), "trl-shared-win-001"),
            )
            con.commit()
        finally:
            con.close()
    else:
        conflicting_trial = dict(base_trial)
        conflicting_trial[conflict_field] = conflict_value
        db3 = _seed_campaign_db(
            monkeypatch,
            camp_root / "camp_conflict",
            hypothesis_id="HYP-WIN-DUP-001-v1",
            signal_family="dup_fam",
            trials=[conflicting_trial],
        )
    with pytest.raises(ValueError, match="Conflito fail-closed de trial_id duplicado"):
        research_ledger.consolidate_global_trial_ledger(
            symbol="WIN",
            campaigns_root=None,
            include_active_db=False,
            extra_db_paths=[db1, db3],
            fail_on_duplicate_conflict=True,
        )

    report = research_ledger.consolidate_global_trial_ledger(
        symbol="WIN",
        campaigns_root=None,
        include_active_db=False,
        extra_db_paths=[db1, db3],
        fail_on_duplicate_conflict=False,
    )
    assert report["duplicate_conflict_detected"] is True
    assert report["duplicate_conflict_count"] == 1
    assert report["duplicate_trial_conflicts"][0]["trial_id"] == "trl-shared-win-001"
    assert report["duplicate_trial_conflicts"][0]["classification"] == "conflicting_duplicate"
    assert report["decision"] == "BLOQUEADO"
    assert report["orders_enabled"] is False
    assert report["fail_closed"] is True


def test_win_ledger_invariant_4_independent_reproduction_of_n_from_sqlite_dbs() -> None:
    """Invariante 4: reprodução independente de N, linhas distintas e Sharpes direto dos SQLite (mode=ro)."""
    if not REAL_CAMPAIGNS_ROOT.is_dir():
        pytest.skip("data/research_campaigns ausente")

    db_files = sorted(REAL_CAMPAIGNS_ROOT.glob("*/prumo.sqlite3"))
    assert len(db_files) >= 15
    hashes_before = {p.as_posix(): research_ledger.sha256_file(p) for p in db_files}

    # Leitura 100% independente via sqlite3 mode=ro (sem usar helpers internos de research_ledger)
    loaded: list[tuple[str, str, list[dict[str, Any]]]] = []
    for db_p in db_files:
        con = sqlite3.connect(f"file:{db_p.resolve().as_posix()}?mode=ro", uri=True, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "research_trial_ledger" not in tables:
                continue
            rows = [
                dict(r)
                for r in con.execute(
                    """
                    SELECT seq_id, trial_id, created_at, cumulative_n_trials, sharpe
                    FROM research_trial_ledger
                    WHERE UPPER(symbol) = 'WIN'
                    ORDER BY created_at ASC, seq_id ASC, trial_id ASC
                    """
                ).fetchall()
            ]
        finally:
            con.close()
        if rows:
            earliest = min(str(r["created_at"]) for r in rows)
            loaded.append((earliest, db_p.as_posix().lower(), rows))

    loaded.sort(key=lambda item: (item[0], item[1]))
    seen_ids: set[str] = set()
    indep_n = 0
    indep_sharpes = 0
    for _earliest, _path_key, rows in loaded:
        uniq = [r for r in rows if str(r["trial_id"]) not in seen_ids]
        if not uniq:
            continue
        for r in uniq:
            seen_ids.add(str(r["trial_id"]))
            sr = r["sharpe"]
            if sr is not None and math.isfinite(float(sr)):
                indep_sharpes += 1
        indep_n = max(indep_n + len(uniq), max(int(r["cumulative_n_trials"]) for r in uniq))

    consolidated = research_ledger.consolidate_global_trial_ledger(
        symbol="WIN",
        campaigns_root=REAL_CAMPAIGNS_ROOT,
        include_active_db=False,
    )
    assert consolidated["global_n_trials"] == indep_n
    assert consolidated["unique_recorded_rows"] == len(seen_ids)
    assert consolidated["sharpe_history_count"] == indep_sharpes
    assert consolidated["databases_count"] == len(loaded)
    assert consolidated["duplicate_conflict_count"] == 0
    assert consolidated["decision"] == "AGUARDAR"
    assert consolidated["orders_enabled"] is False

    # Garante zero mutação nos bancos SQLite históricos
    hashes_after = {p.as_posix(): research_ledger.sha256_file(p) for p in db_files}
    assert hashes_after == hashes_before


def test_quarantine_sensitivity_ex_holdout_real_and_synthetic_three_dates(tmp_path: Path) -> None:
    """Checagem de sensibilidade de quarentena (com e sem 2026-10-05, 2026-10-26 e 2026-11-27 quando aplicável)."""
    # 1. Confirma via holdout_guard que 2026-11-27 pertence ao Holdout selado expanded_m1_win (NÃO aplicável em dados reais)
    overlaps_1127, _ = holdout_guard.find_holdout_overlaps(
        "2026-11-27", "2026-11-27", boundary_profile="expanded_m1_win"
    )
    assert overlaps_1127 == [["2026-11-24", "2026-12-16"]]

    overlaps_1005, _ = holdout_guard.find_holdout_overlaps(
        "2026-10-05", "2026-10-05", boundary_profile="expanded_m1_win"
    )
    overlaps_1026, _ = holdout_guard.find_holdout_overlaps(
        "2026-10-26", "2026-10-26", boundary_profile="expanded_m1_win"
    )
    assert overlaps_1005 == [] and overlaps_1026 == []

    # 2. Dados reais win_m1_partitioned: APENAS janela ex-Holdout (2026-08-07..2026-11-18); 2026-11-27 bloqueado fail-closed
    if REAL_PARTITIONED_WIN.is_dir():
        with pytest.raises(holdout_guard.HoldoutAccessError):
            collector.query_clean_win_m1_bars(
                REAL_PARTITIONED_WIN,
                start_date="2026-11-27",
                end_date="2026-11-27",
                boundary_profile="expanded_m1_win",
                exclude_blocked_sessions=False,
            )

        clean_rows = collector.query_clean_win_m1_bars(
            REAL_PARTITIONED_WIN,
            start_date="2026-08-07",
            end_date="2026-11-18",
            columns=("timestamp_brt", "session_date", "open", "high", "low", "close", "session_blocked"),
            boundary_profile="expanded_m1_win",
            exclude_blocked_sessions=True,
        )
        all_ex_ho_rows = collector.query_clean_win_m1_bars(
            REAL_PARTITIONED_WIN,
            start_date="2026-08-07",
            end_date="2026-11-18",
            columns=("timestamp_brt", "session_date", "open", "high", "low", "close", "session_blocked"),
            boundary_profile="expanded_m1_win",
            exclude_blocked_sessions=False,
        )

        # Garante 0 barras tocadas no Embargo/Holdout (>= 2026-11-19)
        assert all(str(r["session_date"]) <= "2026-11-18" for r in all_ex_ho_rows)

        clean_days = {str(r["session_date"]) for r in clean_rows}
        all_days = {str(r["session_date"]) for r in all_ex_ho_rows}
        excluded_days = sorted(all_days - clean_days)
        assert excluded_days == ["2026-10-05", "2026-10-26"]

        stats_with_q = _compute_intra_m1_stats(clean_rows)
        stats_without_q = _compute_intra_m1_stats(all_ex_ho_rows)
        assert stats_with_q["sessions_count"] == 69
        assert stats_without_q["sessions_count"] == 71
        assert stats_without_q["bars_count"] - stats_with_q["bars_count"] == 1105  # 552 + 553
        # Incluir os 2 pregões em quarentena infla materialmente a dispersão intradiária M1
        assert stats_without_q["intra_m1_std_bps"] > stats_with_q["intra_m1_std_bps"]
        assert stats_without_q["intra_m1_mean_range_bps"] > stats_with_q["intra_m1_mean_range_bps"]

    # 3. Fixture sintética isolada cobrindo as 3 datas (2026-10-05, 2026-10-26, 2026-11-27) sob perfil 'default'
    synth_pq = tmp_path / "synth_quarantine_sensitivity.parquet"
    synth_days = [
        ("2026-10-02", False, 130_000.0, 15.0),
        ("2026-10-05", True, 147_775.0, 220.0),
        ("2026-10-26", True, 116_750.0, 260.0),
        ("2026-10-27", False, 130_100.0, 15.0),
        ("2026-11-27", True, 135_140.0, 180.0),
    ]
    rows_buf: list[dict[str, Any]] = []
    for day_str, is_blk, base_px, step in synth_days:
        d_obj = date.fromisoformat(day_str)
        px = base_px
        for m in range(5):
            dt = datetime(d_obj.year, d_obj.month, d_obj.day, 10, m, tzinfo=BRT)
            delta = step if (m % 2 == 0) else -step
            op = px
            cl = op + delta
            hi = max(op, cl) + 10.0
            lo = min(op, cl) - 10.0
            rows_buf.append({
                "timestamp_brt": dt.isoformat(),
                "session_date": day_str,
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl,
                "tick_volume": 100,
                "real_volume": 500,
                "spread": 5,
                "mt5_symbol": "WIN$N",
                "active_contract_b3": "WINZ26",
                "is_rollover_window": False,
                "is_expiry_critical_window": False,
                "session_blocked": is_blk,
                "block_reason": collector.INTER_SESSION_GAP_BLOCK_REASON if is_blk else "",
                "source_timezone": "America/Sao_Paulo",
            })
            px = cl
    pq.write_table(pa.Table.from_pylist(rows_buf), synth_pq, compression="zstd")

    s_clean = collector.query_clean_win_m1_bars(
        synth_pq,
        start_date="2026-10-02",
        end_date="2026-11-27",
        columns=("timestamp_brt", "session_date", "open", "high", "low", "close", "session_blocked"),
        boundary_profile="default",
        exclude_blocked_sessions=True,
    )
    s_unq = collector.query_clean_win_m1_bars(
        synth_pq,
        start_date="2026-10-02",
        end_date="2026-11-27",
        columns=("timestamp_brt", "session_date", "open", "high", "low", "close", "session_blocked"),
        boundary_profile="default",
        exclude_blocked_sessions=False,
    )
    assert sorted({r["session_date"] for r in s_clean}) == ["2026-10-02", "2026-10-27"]
    assert sorted({r["session_date"] for r in s_unq} - {r["session_date"] for r in s_clean}) == [
        "2026-10-05",
        "2026-10-26",
        "2026-11-27",
    ]
    st_clean = _compute_intra_m1_stats(s_clean)
    st_unq = _compute_intra_m1_stats(s_unq)
    assert st_unq["bars_count"] - st_clean["bars_count"] == 15
    assert st_unq["intra_m1_std_bps"] > st_clean["intra_m1_std_bps"]
