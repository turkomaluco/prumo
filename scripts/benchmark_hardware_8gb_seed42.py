"""Benchmark Reprodutível de Hardware Local — 8 GB RAM / Intel Celeron 6305 (`seed = 42`).

Cumpre a Seção 1 e a Seção 3 do MANIFESTO PRUMO QUANT:
Verifica empiricamente que os 4 pipelines críticos rodam com folga absoluta de memória (< 1 GB RSS
em máquina de 8 GB RAM) e latência determinística sem dependência de serviços pagos:
1. Leitura seletiva DuckDB/Parquet (`memory_limit='1GB'`, `threads=2`) de WIN + WDO limpos.
2. Replay determinístico de microestrutura (`replay_runner.py`) com 25.000 eventos tick + book L2
   e todos os guardiões do Estágio 4 ativos.
3. Suíte estatística completa do Estágio 2 (`full_validation_suite`: PSR, DSR, MinTRL, CPCV, PBO,
   concentração de lucro e estabilidade paramétrica).
4. Benchmark do caminho crítico (`run_hotpath_benchmark(1000)`).
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import random
import subprocess
import sys
import time
import tracemalloc
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import feed_adapter, market_store, replay_runner, telemetry, validation

SEED = 42
BRT = timezone(timedelta(hours=-3))


def _rss_mb() -> float | None:
    """Lê WorkingSetSize real do processo atual via Win32 API (stdlib ctypes, zero dependências)."""
    if os.name != "nt":
        return None
    try:
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return round(counters.PeakWorkingSetSize / (1024.0 * 1024.0), 2)
    except Exception:
        return None
    return None


def _git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "--short", "HEAD"],
            cwd=str(ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return "unknown"


def main() -> int:
    os.environ["PYTHONHASHSEED"] = str(SEED)
    os.environ["PRUMO_SEED"] = str(SEED)
    random.seed(SEED)
    tracemalloc.start()

    pq_root = ROOT / "data" / "parquet_store"

    # 1. DuckDB / Parquet query
    t0 = time.perf_counter()
    win_bars = market_store.query_clean_bars(pq_root, "WIN")
    wdo_bars = market_store.query_clean_bars(pq_root, "WDO")
    parquet_s = round(time.perf_counter() - t0, 4)
    _, pq_peak_bytes = tracemalloc.get_traced_memory()
    # Libera listas grandes após medir
    n_win, n_wdo = len(win_bars), len(wdo_bars)
    del win_bars, wdo_bars

    # 2. Replay determinístico de 25.000 eventos de microestrutura (memória O(1) no engine)
    rng = random.Random(SEED)
    base_dt = datetime(2026, 12, 11, 10, 0, 0, tzinfo=BRT)
    px = 130000.0
    events: list[dict[str, Any]] = []
    for i in range(25_000):
        step = rng.choice((-5.0, 0.0, 5.0))
        px = max(100000.0, px + step)
        dt = base_dt + timedelta(milliseconds=200 * i)
        ts = dt.isoformat()
        tick = feed_adapter.TickEvent("WIN", px, float(rng.randint(1, 20)), ts, bid=px - 5.0, ask=px)
        book = (
            feed_adapter.BookSnapshot(symbol="WIN", timestamp=ts, bids=[(px - 5.0, 120.0)], asks=[(px, 110.0)])
            if (i % 10 == 0)
            else None
        )
        events.append({"event_id": f"b-{i}", "tick": tick, "book": book, "local_now": dt})

    t1 = time.perf_counter()
    replay_res = replay_runner.run_deterministic_microstructure_replay(events, symbol="WIN")
    replay_s = round(time.perf_counter() - t1, 4)
    replay_eps = round(len(events) / max(1e-6, replay_s), 1)
    del events

    # 3. Suíte estatística completa Estágio 2 (T=120 x M=6)
    rets = [0.002 + rng.gauss(0.0, 0.008) for _ in range(120)]
    mat = [[rets[t]] + [rng.gauss(0.0, 0.008) for _ in range(5)] for t in range(120)]
    t2 = time.perf_counter()
    val_res = validation.full_validation_suite(
        rets, n_trials=38, returns_matrix=mat, neighbor_net_pnls=[120.0, 110.0, 95.0, 130.0, 105.0]
    )
    val_s = round(time.perf_counter() - t2, 4)

    # 4. Hotpath latency benchmark (1.000 iterações)
    hp = telemetry.run_hotpath_benchmark(1000)

    _, peak_traced_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    peak_traced_mb = round(peak_traced_bytes / (1024.0 * 1024.0), 2)
    peak_os_rss_mb = _rss_mb()

    within_8gb_budget = (peak_os_rss_mb is None or peak_os_rss_mb < 1024.0) and (peak_traced_mb < 512.0)

    report = {
        "benchmark_id": "hardware_benchmark_8gb_seed42",
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": SEED,
        "git_commit": _git_head(),
        "platform": platform.platform(),
        "python_version": sys.version.split()[0],
        "within_8gb_ram_budget": within_8gb_budget,
        "memory": {
            "python_tracemalloc_peak_mb": peak_traced_mb,
            "parquet_query_tracemalloc_peak_mb": round(pq_peak_bytes / (1024.0 * 1024.0), 2),
            "os_peak_working_set_mb": peak_os_rss_mb,
            "budget_ceiling_mb": 1024.0,
        },
        "workloads": {
            "parquet_duckdb_query": {
                "win_clean_bars": n_win,
                "wdo_clean_bars": n_wdo,
                "total_bars": n_win + n_wdo,
                "elapsed_seconds": parquet_s,
            },
            "microstructure_replay_25k": {
                "events_processed": replay_res["events_processed"],
                "elapsed_seconds": replay_s,
                "events_per_second": replay_eps,
                "decision": replay_res["decision"],
                "orders_enabled": replay_res["orders_enabled"],
            },
            "stage2_validation_120x6": {
                "elapsed_seconds": val_s,
                "approved": val_res["approved"],
                "orders_enabled": val_res["orders_enabled"],
            },
            "hotpath_1000x": hp.get("stages", {}).get("hotpath_total"),
        },
        "orders_enabled": False,
        "fail_closed": True,
    }

    out = ROOT / "data" / "hardware_benchmark_8gb_seed42.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== BENCHMARK HARDWARE 8 GB RAM (SEED=42) ===")
    print(f"Parquet DuckDB ({n_win + n_wdo} barras): {parquet_s}s")
    print(f"Replay Microestrutura (25.000 eventos): {replay_s}s ({replay_eps} ev/s)")
    print(f"Validação Estágio 2 (120x6): {val_s}s")
    print(f"Memória Pico Python: {peak_traced_mb} MB | Pico RSS OS: {peak_os_rss_mb} MB | Budget <1024 MB: {within_8gb_budget}")
    return 0 if within_8gb_budget else 1


if __name__ == "__main__":
    raise SystemExit(main())
