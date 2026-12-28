"""Soak Real de Resiliência, Crash Recovery, Rotação de Token e Memória no Sidecar Compilado (.exe).

Valida empiricamente no hardware local (Windows 64-bit, 8 GB RAM) com `orders_enabled = False`:
1. Inicialização limpa do sidecar `prumo-engine-x86_64-pc-windows-msvc.exe` sob travas do Manifesto.
2. Polling contínuo sob carga moderada medindo latência HTTP (p50/p95/max) e WorkingSet RAM (MB).
3. Persistência SQLite de estado de segurança (`kill_switch`) através de crash abrupto (`terminate()`).
4. Rotação de `session.token` pós-reinício (token antigo rejeitado com HTTP 401; token novo aceito).
5. Auto-encerramento limpo via `PRUMO_EXIT_ON_STDIN_EOF=1` ao fechar o pipe stdin do pai (0 órfãos).
6. Garantia de 100% `AGUARDAR`, `orders_enabled=false`, `entry_permitted=false` em todas as amostras.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SEED = 42
BRT = timezone(timedelta(hours=-3))
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EXE = REPO_ROOT / "src-tauri" / "binaries" / "prumo-engine-x86_64-pc-windows-msvc.exe"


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


def _get_process_rss_mb(pid: int) -> float | None:
    if os.name != "nt":
        return None
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, int(pid))
    if not handle:
        return None
    try:
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        ok = ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        if not ok:
            return None
        return round(counters.WorkingSetSize / (1024 * 1024), 2)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    token: str | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, Any], float]:
    headers = {"Host": "127.0.0.1"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ms = (time.perf_counter() - t0) * 1000.0
            return resp.status, json.loads(resp.read().decode("utf-8")), ms
    except urllib.error.HTTPError as err:
        ms = (time.perf_counter() - t0) * 1000.0
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw), ms
        except json.JSONDecodeError:
            return err.code, {"raw": raw}, ms


def _spawn_sidecar(exe_path: Path, data_dir: Path, port: int) -> subprocess.Popen[bytes]:
    env = dict(os.environ)
    env.update({
        "PRUMO_DATA_DIR": str(data_dir),
        "PRUMO_ENGINE_PORT": str(port),
        "PRUMO_SEED": "42",
        "PYTHONHASHSEED": "42",
        "PRUMO_FAIL_CLOSED": "true",
        "PRUMO_ORDERS_ENABLED": "false",
        "PRUMO_EXIT_ON_STDIN_EOF": "1",
    })
    return subprocess.Popen(
        [str(exe_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )


def _wait_health(base_url: str, timeout_s: float = 30.0) -> float:
    t0 = time.perf_counter()
    deadline = t0 + timeout_s
    last_err: Exception | None = None
    while time.perf_counter() < deadline:
        try:
            st, body, _ = _http_json(base_url, "/health", timeout=1.5)
            if st == 200 and body.get("status") == "ok":
                return round(time.perf_counter() - t0, 3)
        except Exception as exc:
            last_err = exc
        time.sleep(0.25)
    raise TimeoutError(f"Sidecar não respondeu /health em {timeout_s}s (último erro: {last_err!r})")


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1))))
    return round(s[idx], 2)


def run_soak(exe_path: Path, duration_seconds: int = 120) -> dict[str, Any]:
    if not exe_path.is_file():
        raise FileNotFoundError(f"Sidecar não encontrado: {exe_path}")
    exe_sha256 = hashlib.sha256(exe_path.read_bytes()).hexdigest()

    latencies_ms: list[float] = []
    rss_samples_mb: list[float] = []
    polls_ok = 0
    locks_violations = 0
    orphan_pids_detected = 0

    with tempfile.TemporaryDirectory(prefix="prumo_soak_") as td:
        data_dir = Path(td)
        port1 = _free_port()
        base1 = f"http://127.0.0.1:{port1}"

        # FASE 1: Startup, seed de kill_switch em SQLite e soak contínuo
        proc1 = _spawn_sidecar(exe_path, data_dir, port1)
        try:
            boot1_s = _wait_health(base1)
            token1 = (data_dir / "session.token").read_text(encoding="utf-8").strip()
            assert len(token1) >= 16

            # Ativa kill switch via endpoint autenticado para provar persistência pós-crash
            st_ks, ks_body, lat_ks = _http_json(
                base1,
                "/api/v1/risk/kill-switch",
                method="POST",
                token=token1,
                payload={"active": True},
            )
            assert st_ks == 200 and ks_body.get("active") is True, f"kill-switch failed: {st_ks} {ks_body}"
            latencies_ms.append(lat_ks)

            phase1_end = time.perf_counter() + max(10, duration_seconds // 2)
            while time.perf_counter() < phase1_end:
                st_g, gov, lat_g = _http_json(base1, "/api/v1/governance/summary", token=token1)
                latencies_ms.append(lat_g)
                st_d, dec, lat_d = _http_json(
                    base1,
                    "/api/v1/decision/evaluate",
                    method="POST",
                    token=token1,
                    payload={"real_market_data": True, "feed_healthy": True, "feed_age_ms": 50},
                )
                latencies_ms.append(lat_d)
                ok_sample = (
                    st_g == 200
                    and st_d == 200
                    and gov.get("orders_enabled") is False
                    and gov.get("entry_permitted") is False
                    and gov.get("safety_locks", {}).get("seed") == 42
                    and gov.get("safety_locks", {}).get("fail_closed") is True
                    and gov.get("safety_locks", {}).get("kill_switch_active") is True
                    and dec.get("decision") == "AGUARDAR"
                    and dec.get("entry_permitted") is False
                    and dec.get("order_execution_enabled") is False
                )
                if ok_sample:
                    polls_ok += 1
                else:
                    locks_violations += 1
                rss = _get_process_rss_mb(proc1.pid)
                if rss is not None:
                    rss_samples_mb.append(rss)
                time.sleep(1.0)

            # Simula crash abrupto (kill)
            proc1.kill()
            proc1.wait(timeout=10)
        finally:
            if proc1.poll() is None:
                proc1.kill()
                proc1.wait(timeout=5)
                orphan_pids_detected += 1

        # FASE 2: Reinício no mesmo PRUMO_DATA_DIR -> token rotacionado + SQLite preservado
        port2 = _free_port()
        base2 = f"http://127.0.0.1:{port2}"
        proc2 = _spawn_sidecar(exe_path, data_dir, port2)
        stdin_eof_exit_s: float | None = None
        old_token_rejected_401 = False
        kill_switch_persisted_after_crash = False
        try:
            boot2_s = _wait_health(base2)
            token2 = (data_dir / "session.token").read_text(encoding="utf-8").strip()
            token_rotated = (token2 != token1)

            # Token antigo DEVE ser rejeitado com HTTP 401
            st_old, _, _ = _http_json(base2, "/api/v1/governance/summary", token=token1)
            old_token_rejected_401 = (st_old == 401)

            # Token novo DEVE funcionar e preservar kill_switch_active=True
            st_g2, gov2, lat_g2 = _http_json(base2, "/api/v1/governance/summary", token=token2)
            latencies_ms.append(lat_g2)
            kill_switch_persisted_after_crash = (
                st_g2 == 200 and gov2.get("safety_locks", {}).get("kill_switch_active") is True
            )

            phase2_end = time.perf_counter() + max(10, duration_seconds // 2)
            while time.perf_counter() < phase2_end:
                st_g, gov, lat_g = _http_json(base2, "/api/v1/governance/summary", token=token2)
                latencies_ms.append(lat_g)
                if (
                    st_g == 200
                    and gov.get("orders_enabled") is False
                    and gov.get("entry_permitted") is False
                    and gov.get("safety_locks", {}).get("kill_switch_active") is True
                ):
                    polls_ok += 1
                else:
                    locks_violations += 1
                rss = _get_process_rss_mb(proc2.pid)
                if rss is not None:
                    rss_samples_mb.append(rss)
                time.sleep(1.0)

            # FASE 3: Fechar stdin simula morte do processo pai (Tauri) -> sidecar deve sair sozinho!
            t_eof = time.perf_counter()
            if proc2.stdin is not None:
                proc2.stdin.close()
            proc2.wait(timeout=10)
            stdin_eof_exit_s = round(time.perf_counter() - t_eof, 3)
        finally:
            if proc2.poll() is None:
                proc2.kill()
                proc2.wait(timeout=5)
                orphan_pids_detected += 1

    passed = (
        polls_ok > 0
        and locks_violations == 0
        and orphan_pids_detected == 0
        and token_rotated
        and old_token_rejected_401
        and kill_switch_persisted_after_crash
        and stdin_eof_exit_s is not None
        and stdin_eof_exit_s <= 10.0
    )

    report: dict[str, Any] = {
        "schema_version": 1,
        "seed": SEED,
        "fail_closed": True,
        "orders_enabled": False,
        "entry_permitted": False,
        "executed_at_brt": datetime.now(tz=BRT).isoformat(),
        "sidecar_binary": str(exe_path.name),
        "sidecar_size_bytes": exe_path.stat().st_size,
        "sidecar_sha256": exe_sha256,
        "duration_target_seconds": duration_seconds,
        "boot1_seconds": boot1_s,
        "boot2_after_crash_seconds": boot2_s,
        "stdin_eof_self_exit_seconds": stdin_eof_exit_s,
        "polls_ok": polls_ok,
        "locks_violations": locks_violations,
        "token_rotated_after_crash": token_rotated,
        "old_token_rejected_401": old_token_rejected_401,
        "kill_switch_persisted_after_crash": kill_switch_persisted_after_crash,
        "orphan_processes_detected": orphan_pids_detected,
        "http_latency_ms": {
            "samples": len(latencies_ms),
            "p50": _percentile(latencies_ms, 50),
            "p95": _percentile(latencies_ms, 95),
            "max": round(max(latencies_ms), 2) if latencies_ms else 0.0,
        },
        "sidecar_working_set_mb": {
            "samples": len(rss_samples_mb),
            "min": min(rss_samples_mb) if rss_samples_mb else None,
            "median": _percentile(rss_samples_mb, 50) if rss_samples_mb else None,
            "peak": max(rss_samples_mb) if rss_samples_mb else None,
            "hardware_ram_gb": 8,
        },
        "soak_passed": passed,
    }
    canonical = json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    report["report_sha256"] = hashlib.sha256(canonical).hexdigest()
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Executa soak real de resiliência no sidecar compilado.")
    parser.add_argument("--exe", default=str(DEFAULT_EXE))
    parser.add_argument("--duration-seconds", type=int, default=60)
    parser.add_argument("--out-json", default=str(REPO_ROOT / "data" / "resilience_soak_20261211_seed42.json"))
    args = parser.parse_args()

    rep = run_soak(Path(args.exe), duration_seconds=args.duration_seconds)
    out_path = Path(args.out_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f"{out_path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, out_path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep["soak_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
