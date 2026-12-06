"""Telemetria de latência em nanossegundos por estágio do pipeline (zero I/O no caminho crítico)."""
from __future__ import annotations

import math
import statistics
import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Any


class LatencyTracker:
    def __init__(self, window_size: int = 2000) -> None:
        self._lock = threading.Lock()
        self._window = window_size
        self._samples_us: dict[str, deque[float]] = {}

    def record_us(self, stage: str, duration_us: float) -> None:
        if not stage or not math.isfinite(duration_us) or duration_us < 0:
            return
        with self._lock:
            buf = self._samples_us.get(stage)
            if buf is None:
                buf = deque(maxlen=self._window)
                self._samples_us[stage] = buf
            buf.append(float(duration_us))

    @contextmanager
    def measure(self, stage: str):
        t0 = time.perf_counter_ns()
        try:
            yield
        finally:
            elapsed_us = (time.perf_counter_ns() - t0) / 1_000.0
            self.record_us(stage, elapsed_us)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            copied = {k: list(v) for k, v in self._samples_us.items()}
        stages: dict[str, Any] = {}
        for stage, vals in sorted(copied.items()):
            if not vals:
                continue
            s = sorted(vals)
            n = len(s)
            p50 = s[int(0.50 * (n - 1))]
            p95 = s[int(0.95 * (n - 1))]
            p99 = s[int(0.99 * (n - 1))]
            stages[stage] = {
                "count": n,
                "mean_us": round(statistics.fmean(s), 2),
                "p50_us": round(p50, 2),
                "p95_us": round(p95, 2),
                "p99_us": round(p99, 2),
                "max_us": round(s[-1], 2),
            }
        return {"stages": stages, "unit": "microseconds"}


TELEMETRY = LatencyTracker()


def run_hotpath_benchmark(iterations: int = 500) -> dict[str, Any]:
    """Executa benchmark sintético de latência do caminho crítico em memória."""
    from .execution_model import apply_execution_price, compute_trade_pnl, estimate_slippage_points, get_contract_spec
    from .risk_controls import evaluate_operational_risk

    iters = max(50, min(int(iterations), 5000))
    spec = get_contract_spec("WIN", {"per_contract_fee": 0.25})
    limits = {
        "max_daily_loss_pct": 2.0, "max_open_risk_pct": 1.0, "max_trades_per_day": 10,
        "max_consecutive_losses": 3, "max_spread_ticks": 2.0, "max_quote_age_ms": 2000,
        "max_volatility_pct": 3.0, "max_position_units": 5,
    }
    ctx = {
        "daily_pnl_pct": 0.0, "open_risk_pct": 0.0, "proposed_risk_pct": 0.2, "trades_today": 1,
        "consecutive_losses": 0, "spread_ticks": 1.0, "quote_age_ms": 50, "volatility_pct": 0.04,
        "proposed_units": 1, "kill_switch_active": False,
    }

    tracker = LatencyTracker(window_size=iters)
    for _ in range(iters):
        with tracker.measure("hotpath_total"):
            with tracker.measure("risk_check"):
                evaluate_operational_risk(limits, ctx)
            with tracker.measure("slippage_and_pnl"):
                slip = estimate_slippage_points(1.0, 0.04, spec.tick_size, 130000.0)
                ep = apply_execution_price(130000.0, "compra", True, slip, spec.tick_size)
                compute_trade_pnl(spec, "compra", 1, ep, 130100.0)

    return {"iterations": iters, **tracker.snapshot()}
