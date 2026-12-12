"""Orçamento Computacional e Isolamento de Cargas — Manifesto Prumo Quant v3.1 (Seção 11).

Ambiente de referência: Windows 64-bit • Intel Celeron 6305 • 8 GB RAM.
Regras congeladas (governance/policies/validation_thresholds.yaml):
- Teto de memória por processo quantitativo: <= 2.5 GB RAM (`MAX_RAM_GB_PER_PROCESS = 2.5`).
- Paralelismo máximo: `MAX_WORKERS = 2`.
- Isolamento estrito (mutex) entre pesquisa pesada (`CPCV` / varredura) e monitoramento prospectivo.
- Fail-closed em qualquer violação de memória ou concorrência; `orders_enabled = False`.
"""
from __future__ import annotations

import ctypes
import os
import threading
import tracemalloc
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .policy_loader import load_validation_thresholds


def _load_hardware_policy() -> dict[str, Any]:
    return load_validation_thresholds()["hardware_budget"]


_INITIAL_HB = _load_hardware_policy()
MAX_RAM_GB_PER_PROCESS: float = float(_INITIAL_HB["max_ram_gb_per_process"])
MAX_WORKERS: int = int(_INITIAL_HB["max_workers"])
DUCKDB_MEMORY_LIMIT: str = str(_INITIAL_HB["duckdb_memory_limit"])


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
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


def get_process_rss_mb() -> float:
    """Retorna o uso atual de RAM (Working Set / RSS em MB) do processo Python corrente."""
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            psapi = ctypes.windll.psapi
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
                ctypes.c_ulong,
            ]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_int
            handle = kernel32.GetCurrentProcess()
            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return round(counters.WorkingSetSize / (1024.0 * 1024.0), 3)
        except Exception:
            pass
    try:
        with open("/proc/self/statm", "r", encoding="utf-8") as fh:
            parts = fh.read().split()
            if len(parts) >= 2:
                rss_pages = int(parts[1])
                page_size = os.sysconf("SC_PAGE_SIZE")
                return round((rss_pages * page_size) / (1024.0 * 1024.0), 3)
    except Exception:
        pass
    if tracemalloc.is_tracing():
        cur_bytes, _peak = tracemalloc.get_traced_memory()
        return round(cur_bytes / (1024.0 * 1024.0), 3)
    return 0.0


def clamp_workers(requested_workers: int | None, *, max_workers: int | None = None) -> int:
    """Garante paralelismo estritamente limitado ao teto v3.1 lido em runtime do YAML (`1 <= workers <= max_workers`)."""
    policy_cap = int(_load_hardware_policy()["max_workers"])
    hard_cap = min(policy_cap, max(1, int(max_workers))) if max_workers is not None else policy_cap
    if requested_workers is None:
        return hard_cap
    if isinstance(requested_workers, bool) or not isinstance(requested_workers, int):
        raise ValueError("requested_workers deve ser inteiro")
    if requested_workers < 1:
        return 1
    return min(requested_workers, hard_cap)


def enforce_memory_budget(
    *,
    max_ram_gb: float | None = None,
    simulated_rss_gb: float | None = None,
    context: str = "quant_process",
) -> dict[str, Any]:
    """Verifica teto de memória lido em runtime do YAML (<= 2.5 GB). Falha fechado (`MemoryError`) se excedido."""
    policy_cap = float(_load_hardware_policy()["max_ram_gb_per_process"])
    cap_gb = min(policy_cap, float(max_ram_gb)) if max_ram_gb is not None else policy_cap
    if cap_gb <= 0.0:
        raise ValueError("max_ram_gb deve ser positivo")

    rss_mb = (
        round(float(simulated_rss_gb) * 1024.0, 3)
        if simulated_rss_gb is not None
        else get_process_rss_mb()
    )
    rss_gb = round(rss_mb / 1024.0, 4)
    exceeded = rss_gb > cap_gb
    snapshot = {
        "context": context,
        "rss_mb": rss_mb,
        "rss_gb": rss_gb,
        "max_ram_gb": cap_gb,
        "within_budget": not exceeded,
        "decision": "BLOQUEADO" if exceeded else "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    if exceeded:
        raise MemoryError(
            f"Orçamento de memória excedido em {context}: {rss_gb:.3f} GB > teto v3.1 de {cap_gb:.2f} GB"
        )
    return snapshot


class WorkloadIsolationGuard:
    """Mutex fail-closed que impede execução simultânea de pesquisa pesada e monitoramento prospectivo.

    Manifesto v3.1 Seção 11: rotinas de CPCV/pesquisa pesada não podem rodar simultaneamente
    ao monitoramento prospectivo/paper em tempo real no hardware local (Celeron 6305 / 8 GB RAM).
    """

    VALID_ROLES = frozenset({"heavy_research", "live_monitoring"})

    def __init__(self, lock_file: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._active_role: str | None = None
        self._lock_file = lock_file

    @property
    def active_role(self) -> str | None:
        with self._lock:
            return self._active_role

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active_role": self._active_role,
                "locked": self._active_role is not None,
                "max_ram_gb": MAX_RAM_GB_PER_PROCESS,
                "max_workers": MAX_WORKERS,
                "orders_enabled": False,
                "fail_closed": True,
            }

    @contextmanager
    def acquire(self, role: str) -> Iterator[dict[str, Any]]:
        if role not in self.VALID_ROLES:
            raise ValueError(f"role inválido: {role!r}; use {sorted(self.VALID_ROLES)}")

        with self._lock:
            if self._active_role is not None:
                raise RuntimeError(
                    f"Isolamento de carga v3.1 (fail-closed): não é permitido iniciar '{role}' "
                    f"enquanto '{self._active_role}' está ativo"
                )
            if self._lock_file is not None and self._lock_file.exists():
                existing = self._lock_file.read_text(encoding="utf-8", errors="replace").strip()
                raise RuntimeError(
                    f"Isolamento de carga v3.1 (fail-closed): lockfile ativo ({existing or self._lock_file.name})"
                )
            self._active_role = role
            if self._lock_file is not None:
                self._lock_file.parent.mkdir(parents=True, exist_ok=True)
                self._lock_file.write_text(
                    f"{role}|pid={os.getpid()}|{datetime.now(timezone.utc).isoformat()}",
                    encoding="utf-8",
                )

        try:
            yield self.status()
        finally:
            with self._lock:
                self._active_role = None
                if self._lock_file is not None and self._lock_file.exists():
                    try:
                        self._lock_file.unlink()
                    except OSError:
                        pass


WORKLOAD_GUARD = WorkloadIsolationGuard()
