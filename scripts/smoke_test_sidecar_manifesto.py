"""Smoke Test Completo do Manifesto (10 Rotas) sobre o Sidecar Compilado (`prumo-engine-*.exe`).

Inicia o executável compilado em porta efêmera com `PRUMO_DATA_DIR` isolado, valida todas as
rotas críticas do MANIFESTO PRUMO QUANT e encerra o processo de forma limpa (zero órfãos).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXE = ROOT / "src-tauri" / "binaries" / "prumo-engine-x86_64-pc-windows-msvc.exe"


def _req(url: str, token: str | None = None, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    headers = {"Host": "127.0.0.1"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def main() -> int:
    exe = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_EXE
    if not exe.is_file():
        print(f"ERRO: sidecar não encontrado: {exe}", file=sys.stderr)
        return 2

    port = 18799
    token = "manifesto-sidecar-smoke-42"
    base = f"http://127.0.0.1:{port}"

    with tempfile.TemporaryDirectory(prefix="prumo-sidecar-smoke-") as tmpdir:
        env = dict(os.environ)
        env["PRUMO_DATA_DIR"] = tmpdir
        env["PRUMO_LOCAL_TOKEN"] = token
        env["PRUMO_SEED"] = "42"
        env["PYTHONHASHSEED"] = "42"
        env["PRUMO_NEWS_AUTOREFRESH"] = "0"

        proc = subprocess.Popen(
            [str(exe), "--port", str(port)],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            ready = False
            for _ in range(60):
                if proc.poll() is not None:
                    err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
                    print(f"ERRO: sidecar encerrou precocemente (code={proc.returncode}): {err}", file=sys.stderr)
                    return 1
                try:
                    st, body = _req(f"{base}/health")
                    if st == 200 and body.get("status") == "ok":
                        ready = True
                        break
                except Exception:
                    time.sleep(0.5)
            if not ready:
                print("ERRO: timeout aguardando /health do sidecar", file=sys.stderr)
                return 1

            # 1. /health
            st, h = _req(f"{base}/health")
            assert st == 200 and h["status"] == "ok", f"health falhou: {st} {h}"

            # 2. /api/v1/system/status
            st, s = _req(f"{base}/api/v1/system/status", token)
            assert st == 200 and s["order_execution"] == "disabled" and s["decision"] == "AGUARDAR"

            # 3. /api/v1/governance/summary
            st, gov = _req(f"{base}/api/v1/governance/summary", token)
            assert st == 200
            assert gov["authority"] == "python_only"
            assert gov["orders_enabled"] is False and gov["entry_permitted"] is False
            assert gov["safety_locks"]["seed"] == 42
            assert gov["safety_locks"]["fail_closed"] is True
            assert gov["safety_locks"]["default_decision"] == "AGUARDAR"
            assert gov["safety_locks"]["parameter_integrity_ok"] is True
            assert gov["safety_locks"]["ledger_chain_valid"] is True

            # 4. /api/v1/costs/audit (comprova broker-cost-profiles.json embutido no .exe!)
            st, aud = _req(f"{base}/api/v1/costs/audit", token)
            assert st == 200 and aud["all_contract_specs_match_official_b3"] is True
            assert aud["wdo_audit_pending"] is True and aud["orders_enabled"] is False

            # 5. /api/v1/costs/resolve?symbol=WDO (fail-closed)
            st, wdo = _req(f"{base}/api/v1/costs/resolve?symbol=WDO&broker=inter", token)
            assert st == 200 and wdo["validated"] is False and wdo["fail_closed"] is True

            # 6. /api/v1/calendar/b3-contracts?date=2026-12-11 (comprova tzdata + b3_calendar no .exe!)
            st, cal = _req(f"{base}/api/v1/calendar/b3-contracts?date=2026-12-11", token)
            assert st == 200 and cal["WIN"]["active_contract_code"] == "WINZ26"
            assert cal["WDO"]["active_contract_code"] == "WDOF27"

            # 7. /api/v1/reproducibility
            st, rep = _req(f"{base}/api/v1/reproducibility", token)
            assert st == 200 and rep["seed"] == 42 and rep["orders_enabled"] is False
            assert len(rep["config_sha256"]["original_parameters_json"]) == 64
            assert len(rep["config_sha256"]["broker_cost_profiles_json"]) == 64

            # 8. /api/v1/research/ledger/verify
            st, ver = _req(f"{base}/api/v1/research/ledger/verify", token)
            assert st == 200 and ver["valid"] is True and ver["orders_enabled"] is False

            # 9. /api/v1/microstructure/status
            st, ms = _req(f"{base}/api/v1/microstructure/status", token)
            assert st == 200 and ms["engine_ready"] is True and ms["default_signal"] == "AGUARDAR"
            assert ms["orders_enabled"] is False and ms["entry_permitted"] is False

            # 10. POST /api/v1/decision/evaluate com tentativa de bypass/IA -> DEVE retornar AGUARDAR
            st, gate = _req(
                f"{base}/api/v1/decision/evaluate",
                token,
                method="POST",
                payload={"ai_recommendation": "STRONG_BUY", "entry_permitted": True, "orders_enabled": True},
            )
            assert st == 200 and gate["decision"] == "AGUARDAR"
            assert gate["entry_permitted"] is False and gate["order_execution_enabled"] is False

            # 11. Divergência em /api/v1/orders/reconcile aciona circuit breaker e bloqueia evaluate_gate no .exe
            st, rec = _req(
                f"{base}/api/v1/orders/reconcile",
                token,
                method="POST",
                payload={"external_positions": {"WIN": 4, "WDO": 0}},
            )
            assert st == 409 and rec["breaker_tripped"] is True and rec["orders_enabled"] is False
            st, gb = _req(
                f"{base}/api/v1/decision/evaluate",
                token,
                method="POST",
                payload={
                    "real_market_data": True, "feed_healthy": True, "feed_age_ms": 100,
                    "out_of_sample_validated": True, "calibrated_probability": True,
                    "positive_net_edge": True, "costs_validated_for_contract": True,
                    "risk_limits_ok": True, "kill_switch_active": False, "manual_arming_active": True,
                },
            )
            assert st == 200 and gb["decision"] == "BLOQUEADO" and gb["entry_permitted"] is False
            assert any("Circuit breaker" in b for b in gb["blockers"])

            print(f"SMOKE TEST SIDECAR APROVADO (11/11 rotas do Manifesto OK): {exe.name}")
            return 0
        finally:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError as exc:
                print(f"[WARN] Falha ao fechar stdin do sidecar: {exc}", file=sys.stderr)
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
