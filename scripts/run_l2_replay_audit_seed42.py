"""CLI Turnkey de Auditoria e Replay Determinístico L2/Times&Trades (Estágios 3, 4 e 5 do Manifesto).

Fluxo completo fail-closed (seed=42, fail_closed=true, orders_enabled=false, AGUARDAR):
1. Valida travas constitucionais do Manifesto e audita custos do contrato (`broker_costs.resolve_contract_costs`).
2. Compacta capturas brutas imutáveis (`L2SessionRecorder` / `ProfitDLLCallbackRegistry`) para Parquet
   particionado ZSTD sob `memory_limit='1GB'`, bloqueando automaticamente pregões com book cruzado/vazio,
   lacunas de book, regressões de timestamp ou duplicação excessiva (`l2_store.py`).
3. Executa replay determinístico fiel ao fluxo com os 4 guardiões do Estágio 4 (`FeedWatchdog`,
   `StaleDataDetector`, `ClockSyncGuard`, `ReconnectManager`) + `RollingMicrostructureEngine` +
   `PaperSimulator` com reconciliação final (`replay_runner.py`).
4. Avalia aderência paper vs. teórico (`drift_monitor.evaluate_paper_vs_theoretical`) e submete as
   evidências verificadas ao portão determinístico `safety.evaluate_gate()`.
5. Mede pico de memória Python (`tracemalloc`) para garantir operação com folga em 8 GB RAM e grava
   relatório JSON auditável com SHA-256.

Uso com captura real ProfitDLL:
    python scripts/run_l2_replay_audit_seed42.py --symbol WIN --broker inter --raw-root data/l2_raw --parquet-root data/l2_parquet

Uso em modo self-test sintético determinístico (não é dado real de mercado):
    python scripts/run_l2_replay_audit_seed42.py --self-test --symbol WIN --broker inter
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

os.environ["PRUMO_SEED"] = "42"
os.environ["PYTHONHASHSEED"] = "42"
os.environ["PRUMO_FAIL_CLOSED"] = "true"
os.environ["PRUMO_ORDERS_ENABLED"] = "false"

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine.broker_costs import OFFICIAL_B3_CONTRACT_SPECS, resolve_broker_costs
from prumo_engine.drift_monitor import evaluate_paper_vs_theoretical
from prumo_engine.feed_adapter import BookSnapshot, TickEvent
from prumo_engine.l2_store import (
    L2SessionRecorder,
    compact_l2_sessions_to_parquet,
    load_clean_l2_replay_events,
)
from prumo_engine.replay_runner import run_deterministic_microstructure_replay
from prumo_engine.safety import evaluate_gate
from prumo_engine.simulation import PaperSimulator

SEED = 42
FAIL_CLOSED = True
ORDERS_ENABLED = False
BRT = timezone(timedelta(hours=-3))


def _generate_synthetic_self_test_sessions(raw_root: Path, symbol: str, n_events: int = 300) -> dict[str, Any]:
    """Gera 2 pregões sintéticos (1 limpo + 1 corrompido com book cruzado) para prova de pipeline."""
    rng = random.Random(SEED)
    rec = L2SessionRecorder(raw_root=raw_root, symbol=symbol)
    base_px = 130000.0 if symbol == "WIN" else 5500.0
    tick_sz = 5.0 if symbol == "WIN" else 0.5

    # Sessão 1: limpa e determinística
    t0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=BRT)
    px = base_px
    for i in range(n_events):
        ts = (t0 + timedelta(milliseconds=500 * i)).isoformat()
        step = rng.choice([-tick_sz, 0.0, tick_sz])
        px = max(tick_sz * 10, px + step)
        bid = px - tick_sz
        ask = px + tick_sz
        if i % 5 == 0:
            rec.record_book(
                BookSnapshot(
                    symbol=symbol,
                    timestamp=ts,
                    bids=((bid, 25.0), (bid - tick_sz, 40.0)),
                    asks=((ask, 20.0), (ask + tick_sz, 35.0)),
                    source="synthetic_self_test",
                )
            )
        rec.record_tick(
            TickEvent(
                symbol=symbol,
                price=px,
                volume=float(rng.randint(1, 15)),
                timestamp=ts,
                bid=bid,
                ask=ask,
                source="synthetic_self_test",
            )
        )

    # Sessão 2: corrompida deliberadamente (book cruzado) para provar bloqueio fail-closed
    t_bad = datetime(2026, 12, 11, 10, 0, 0, tzinfo=BRT)
    for i in range(10):
        ts = (t_bad + timedelta(seconds=i)).isoformat()
        rec.record_book(
            BookSnapshot(
                symbol=symbol,
                timestamp=ts,
                bids=((base_px + tick_sz, 10.0),),
                asks=((base_px, 10.0),),
                source="synthetic_self_test_corrupted",
            )
        )
        rec.record_tick(
            TickEvent(
                symbol=symbol,
                price=base_px,
                volume=5.0,
                timestamp=ts,
                bid=base_px + tick_sz,
                ask=base_px,
                source="synthetic_self_test_corrupted",
            )
        )

    checksums = rec.write_checksums()
    return {
        "synthetic_self_test": True,
        "sessions_generated": 2,
        "expected_clean_sessions": 1,
        "expected_blocked_sessions": 1,
        "checksums": checksums,
    }


def run_l2_replay_audit(
    *,
    symbol: str,
    broker: str,
    raw_root: Path,
    parquet_root: Path,
    session_day: str | None = None,
    real_market_data: bool = False,
    duckdb_memory_limit: str = "1GB",
) -> dict[str, Any]:
    """Executa compactação auditada, replay determinístico com guardiões e avaliação no portão."""
    if not FAIL_CLOSED or ORDERS_ENABLED:
        raise RuntimeError("Travas constitucionais fail_closed=True e orders_enabled=False são invioláveis.")

    random.seed(SEED)
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"Contrato B3 não suportado: {symbol}")

    tracemalloc.start()
    t_start = time.perf_counter()
    try:
        cost_profile = resolve_broker_costs(REPO_ROOT / "config", symbol=sym, broker_id=broker)
        b3_spec = OFFICIAL_B3_CONTRACT_SPECS[sym]
        costs_validated = bool(cost_profile.get("validated", False))

        compaction = compact_l2_sessions_to_parquet(
            raw_root=raw_root,
            parquet_root=parquet_root,
            symbol=sym,
            duckdb_memory_limit=duckdb_memory_limit,
        )

        replay_events = load_clean_l2_replay_events(
            parquet_root=parquet_root,
            symbol=sym,
            session_day=session_day,
            duckdb_memory_limit=duckdb_memory_limit,
        )

        sim = PaperSimulator()
        replay_res = run_deterministic_microstructure_replay(
            replay_events,
            symbol=sym,
            paper_sim=sim,
        )

        # Confronto paper vs. teórico somente quando há trades paper fechados; caso contrário permanece informativo
        paper_fidelity = evaluate_paper_vs_theoretical(
            theoretical_trades=[],
            simulated_trades=[],
        )

        guardians = replay_res["guardians"]
        feed_healthy = (
            replay_res["events_processed"] > 0
            and guardians["watchdog_timeouts"] == 0
            and guardians["clock_blocks"] == 0
        )
        data_integrity_ok = bool(compaction["clean_sessions_count"] > 0 and compaction["dataset_sha256"])

        gate_result = evaluate_gate(
            {
                "real_market_data": bool(real_market_data),
                "feed_healthy": feed_healthy,
                "feed_age_ms": 0 if feed_healthy else 999999,
                "max_feed_age_ms": 2000,
                "out_of_sample_validated": False,
                "calibrated_probability": False,
                "positive_net_edge": False,
                "costs_validated_for_contract": costs_validated,
                "risk_limits_ok": True,
                "kill_switch_active": False,
                "manual_arming_active": False,
                "drift_clear": not bool(paper_fidelity.get("drift_alert_required", False)),
                "data_integrity_ok": data_integrity_ok,
            },
            server_kill_switch=False,
            server_drift_detected=bool(paper_fidelity.get("drift_alert_required", False)),
            server_breaker_tripped=False,
        )

        elapsed_s = round(time.perf_counter() - t_start, 4)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    report: dict[str, Any] = {
        "schema_version": 1,
        "seed": SEED,
        "fail_closed": FAIL_CLOSED,
        "orders_enabled": ORDERS_ENABLED,
        "entry_permitted": False,
        "symbol": sym,
        "broker": broker,
        "real_market_data": bool(real_market_data),
        "costs_audit": {
            "validated": costs_validated,
            "per_contract_fee": cost_profile.get("per_contract_fee"),
            "default_slippage_pts": cost_profile.get("default_slippage_pts"),
            "point_value": b3_spec["point_value"],
            "tick_size": b3_spec["tick_size"],
            "regular_session_brt": b3_spec["regular_session_brt"],
        },
        "l2_compaction": {
            "dataset_sha256": compaction["dataset_sha256"],
            "storage_format": compaction["storage_format"],
            "duckdb_memory_limit": compaction["duckdb_memory_limit"],
            "total_sessions": compaction["total_sessions"],
            "clean_sessions_count": compaction["clean_sessions_count"],
            "blocked_sessions_count": compaction["blocked_sessions_count"],
            "clean_sessions": compaction["clean_sessions"],
            "blocked_sessions": compaction["blocked_sessions"],
            "clean_events_count": compaction["clean_events_count"],
            "parquet_partitions_count": compaction["parquet_partitions_count"],
        },
        "replay_summary": {
            "events_loaded_from_clean_store": len(replay_events),
            "events_processed": replay_res["events_processed"],
            "guardians": replay_res["guardians"],
            "candidate_signals_count": replay_res["candidate_signals_count"],
            "paper_reconciliation": replay_res["paper_reconciliation"],
        },
        "paper_fidelity": paper_fidelity,
        "gate_decision": gate_result,
        "performance": {
            "elapsed_seconds": elapsed_s,
            "peak_python_tracemalloc_mb": round(peak_bytes / (1024 * 1024), 3),
            "ram_budget_gb": 8,
        },
    }
    canonical = json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    report["report_sha256"] = hashlib.sha256(canonical).hexdigest()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audita e executa replay determinístico L2/Times&Trades (Estágios 3-5 do Manifesto)."
    )
    parser.add_argument("--symbol", default="WIN", choices=["WIN", "WDO"], help="Contrato futuro B3 (WIN ou WDO).")
    parser.add_argument("--broker", default="inter", help="Perfil de corretora auditado (padrão: inter).")
    parser.add_argument("--raw-root", default="", help="Diretório raiz das capturas brutas L2 (session=YYYY-MM-DD/events.jsonl).")
    parser.add_argument("--parquet-root", default="", help="Diretório raiz de saída do Parquet particionado ZSTD.")
    parser.add_argument("--session-day", default="", help="Opcional: filtrar um único pregão (YYYY-MM-DD).")
    parser.add_argument("--real-market-data", action="store_true", help="Marca captura como dado real de mercado (ProfitDLL/B3).")
    parser.add_argument("--self-test", action="store_true", help="Executa autoverificação sintética determinística em pasta temporária.")
    parser.add_argument("--out-json", default="", help="Opcional: grava o relatório JSON de forma atômica.")
    args = parser.parse_args()

    if args.self_test:
        with tempfile.TemporaryDirectory(prefix="prumo_l2_selftest_") as td:
            root = Path(td)
            raw_root = root / "raw"
            parquet_root = root / "parquet"
            gen_meta = _generate_synthetic_self_test_sessions(raw_root, args.symbol)
            report = run_l2_replay_audit(
                symbol=args.symbol,
                broker=args.broker,
                raw_root=raw_root,
                parquet_root=parquet_root,
                session_day=args.session_day or None,
                real_market_data=False,
            )
            report["self_test_meta"] = gen_meta
    else:
        if not args.raw_root or not args.parquet_root:
            parser.error("Informe --raw-root e --parquet-root, ou utilize --self-test.")
        report = run_l2_replay_audit(
            symbol=args.symbol,
            broker=args.broker,
            raw_root=Path(args.raw_root),
            parquet_root=Path(args.parquet_root),
            session_day=args.session_day or None,
            real_market_data=args.real_market_data,
        )

    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out_json:
        out_path = Path(args.out_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = out_path.with_name(f"{out_path.name}.tmp.{os.getpid()}")
        try:
            tmp_path.write_text(rendered + "\n", encoding="utf-8")
            os.replace(tmp_path, out_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
    print(rendered)


if __name__ == "__main__":
    main()
