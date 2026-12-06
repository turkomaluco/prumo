from __future__ import annotations

import json
import os
import random
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _api_call(
    base_url: str,
    path: str,
    token: str,
    method: str = "GET",
    payload: dict | None = None,
) -> tuple[int, dict]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Host": "127.0.0.1",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw_body = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw_body)
        except json.JSONDecodeError:
            parsed = {"raw": raw_body}
        return err.code, parsed


def _wait_healthy(base_url: str, proc: subprocess.Popen, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise AssertionError(
                f"Engine encerrou prematuramente (rc={proc.returncode}): stdout={out} stderr={err}"
            )
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=1.5) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.15)
    raise AssertionError("Tempo esgotado aguardando /health do Prumo Engine")


def _generate_deterministic_returns(seed: int = 42, n_bars: int = 120) -> list[float]:
    rng = random.Random(seed)
    return [round(rng.gauss(0.0008, 0.006), 6) for _ in range(n_bars)]


def _run_reproducible_cycle(tmp_root: Path, run_tag: str, seed: int = 42) -> dict:
    engine_dir = Path(__file__).resolve().parents[1]
    repo_root = engine_dir.parent
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    token = f"repro-test-token-{run_tag}"

    data_dir = tmp_root / run_tag / "data"
    cfg_dir = tmp_root / run_tag / "config"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)

    src_profiles = repo_root / "config" / "broker-cost-profiles.json"
    if src_profiles.exists():
        (cfg_dir / "broker-cost-profiles.json").write_text(
            src_profiles.read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    env = {
        **os.environ,
        "PYTHONPATH": str(engine_dir),
        "PRUMO_DATA_DIR": str(data_dir),
        "PRUMO_CONFIG_DIR": str(cfg_dir),
        "PRUMO_LOCAL_TOKEN": token,
        "PRUMO_NEWS_AUTOREFRESH": "0",
    }

    proc = subprocess.Popen(
        [sys.executable, "-m", "prumo_engine.server", "--port", str(port)],
        cwd=str(engine_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        _wait_healthy(base_url, proc)

        st_inter, costs_inter = _api_call(base_url, "/api/v1/costs/resolve?symbol=WIN&broker=inter", token)
        st_xp, costs_xp = _api_call(base_url, "/api/v1/costs/resolve?symbol=WIN&broker=xp", token)
        assert st_inter == 200 and costs_inter["orders_enabled"] is False
        assert st_xp == 200 and costs_xp["orders_enabled"] is False
        assert costs_xp["fail_closed"] is True and costs_xp["orders_enabled_allowed"] is False

        decision_payload = {
            "symbol": "WIN",
            "side": "compra",
            "strategy_id": "repro_seed_check",
            "decision": "COMPRA_PAPER",
            "entry_price_ref": 128000.0,
            "stop_price": 127800.0,
            "target_price": 128400.0,
            "broker": "inter",
            "seed": seed,
        }
        st_dec, dec_body = _api_call(
            base_url,
            "/api/v1/journal/decisions",
            token,
            method="POST",
            payload=decision_payload,
        )
        assert st_dec in (200, 201), f"Falha em /api/v1/journal/decisions: {st_dec} {dec_body}"
        assert dec_body["orders_enabled"] is False

        val_payload = {
            "returns": _generate_deterministic_returns(seed=seed, n_bars=120),
            "n_trials": 4,
            "benchmark_sr": 0.0,
            "cpcv_groups": 6,
            "cpcv_test_groups": 2,
            "purge": 1,
            "embargo": 1,
        }
        st_val, val_body = _api_call(
            base_url,
            "/api/v1/validation/evaluate",
            token,
            method="POST",
            payload=val_payload,
        )
        assert st_val == 200, f"Falha em /api/v1/validation/evaluate: {st_val} {val_body}"
        if "orders_enabled" in val_body:
            assert val_body["orders_enabled"] is False

        return {
            "seed": seed,
            "costs_inter_orders_enabled": costs_inter["orders_enabled"],
            "costs_xp_fail_closed": costs_xp["fail_closed"],
            "costs_xp_orders_enabled": costs_xp["orders_enabled"],
            "journal_orders_enabled": dec_body["orders_enabled"],
            "validation_orders_enabled": val_body.get("orders_enabled", False),
            "validation_summary": {
                k: v
                for k, v in val_body.items()
                if k in {"psr", "dsr", "pbo", "min_trl", "sharpe_ratio", "passed", "approved"}
            },
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_reproducible_seed_validation_and_fail_closed(tmp_path: Path) -> None:
    run1 = _run_reproducible_cycle(tmp_path, "run1", seed=42)
    run2 = _run_reproducible_cycle(tmp_path, "run2", seed=42)

    assert run1["validation_summary"] == run2["validation_summary"]
    assert all(
        flag is False
        for flag in (
            run1["costs_inter_orders_enabled"],
            run1["costs_xp_orders_enabled"],
            run1["journal_orders_enabled"],
            run1["validation_orders_enabled"],
            run2["costs_inter_orders_enabled"],
            run2["costs_xp_orders_enabled"],
            run2["journal_orders_enabled"],
            run2["validation_orders_enabled"],
        )
    )
    assert run1["costs_xp_fail_closed"] is True
    assert run2["costs_xp_fail_closed"] is True