from __future__ import annotations

import json
import os
import secrets
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .ai import ai_status, run_read_only_review
from .b3_calendar import active_b3_contract
from .batch_research import run_research_cycle
from .controls import effective_limits, get_policy, kill_switch_active, set_kill_switch, set_policy
from .drift_monitor import CANONICAL_DRIFT_STATES, evaluate_execution_drift, evaluate_paper_vs_theoretical
from .execution_model import run_unified_backtest
from .feed_adapter import feed_status, get_feed_guardians
from .forward_journal import (
    auto_resolve_from_bars,
    backup_database,
    capture_event_reactions_from_bars,
    initialize_journal_storage,
    list_forward_decisions,
    record_forward_decision,
    record_market_reaction,
    resolve_forward_decision,
    summarize_conditional_reactions,
)
from .hardware_budget import WORKLOAD_GUARD, enforce_memory_budget
from .intelligence_calendar import calendar_status, initialize_calendar_storage, list_events, refresh_bcb_calendar
from .macro_bcb import initialize_macro_storage, list_macro_surprises, record_macro_surprise
from .microstructure import RollingMicrostructureEngine
from .news import initialize_news_storage, is_refreshing, list_news, news_status, refresh_in_background, start_autorefresh, stop_autorefresh
from .order_lifecycle import OrderStateMachine
from .parameter_guard import verify_snapshot
from .research_ledger import (
    build_reproducibility_manifest,
    cumulative_trial_count,
    initialize_research_ledger_storage,
    list_hypotheses,
    list_trials,
    record_trial,
    register_hypothesis,
    verify_ledger_chain,
)
from .risk_controls import evaluate_operational_risk
from .safety import assert_runtime_safety_locks, evaluate_gate
from .sentiment import classify_sentiment, sentiment_status
from .simulation import PaperSimulator
from .broker_costs import audit_b3_cost_catalog, reconcile_broker_note_costs, resolve_broker_costs
from .storage import counts, data_dir, get_state, record_decision, record_event, set_state
from .strategy_lifecycle import (
    get_current_strategy_state,
    list_strategy_transitions,
    transition_strategy_state,
    verify_lifecycle_chain,
)
from .telemetry import TELEMETRY, run_hotpath_benchmark
from .validation import full_validation_suite

HOST = "127.0.0.1"
PORT = int(os.getenv("PRUMO_ENGINE_PORT", "18741"))
TOKEN = os.getenv("PRUMO_LOCAL_TOKEN") or secrets.token_urlsafe(32)
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
PARAMETER_INTEGRITY = verify_snapshot(ROOT / "config")
MAX_BODY = 64_000
MAX_RESEARCH_BODY = 10_000_000
LARGE_BODY_PATHS = frozenset({
    "/api/v1/backtest/run",
    "/api/v1/validation/evaluate",
    "/api/v1/research/cycle",
    "/api/v1/journal/auto-resolve",
    "/api/v1/intelligence/reactions/capture",
})

# Estado do paper corrompido NÃO derruba o serviço (evita crash-loop do supervisor): a simulação fica
# bloqueada com mensagem clara e o restante da API continua disponível.
# Inicialização lazy por data_dir evita efeitos colaterais de I/O em tempo de importação.
PAPER: PaperSimulator | None = None
PAPER_ERROR: str | None = None
_RUNTIME_INIT_DIR: str | None = None
_RUNTIME_INIT_LOCK = threading.Lock()
CONFIG_DIR = ROOT / "config"
_OPEN_LOCK = threading.Lock()
ORDERS = OrderStateMachine()
FEED_GUARDIANS = get_feed_guardians()
FEED_WATCHDOG = FEED_GUARDIANS.watchdog
STALE_DETECTOR = FEED_GUARDIANS.stale_detector
RECONNECT_GUARD = FEED_GUARDIANS.reconnect_guard
CLOCK_SYNC_GUARD = FEED_GUARDIANS.clock_sync_guard
MICROSTRUCTURE = RollingMicrostructureEngine(window_ticks=100)
DRIFT_ALERT_KEY = "sequential_drift_alert_v1"


def _drift_alert_state() -> dict:
    st = get_state(DRIFT_ALERT_KEY)
    if isinstance(st, dict):
        active = bool(st.get("active", False))
        raw_state = str(st.get("stability_state") or "").strip().upper()
        if raw_state not in CANONICAL_DRIFT_STATES:
            raw_state = "SUSPENSO" if active else "NORMAL"
        return {
            "active": active,
            "stability_state": raw_state,
            "auto_suspend": bool(st.get("auto_suspend", raw_state == "SUSPENSO")),
            "revalidation_required": bool(st.get("revalidation_required", raw_state == "SUSPENSO")),
            "alerts": list(st.get("alerts") or []),
            "updated_at": st.get("updated_at"),
            "decision": "AGUARDAR",
        }
    return {
        "active": False,
        "stability_state": "NORMAL",
        "auto_suspend": False,
        "revalidation_required": False,
        "alerts": [],
        "updated_at": None,
        "decision": "AGUARDAR",
    }


def _set_drift_alert_state(
    active: bool,
    alerts: list[str] | None = None,
    *,
    stability_state: str | None = None,
    auto_suspend: bool | None = None,
    revalidation_required: bool | None = None,
) -> dict:
    from datetime import datetime, timezone

    eff_active = bool(active)
    eff_state = str(stability_state or "").strip().upper()
    if eff_state not in CANONICAL_DRIFT_STATES:
        eff_state = "SUSPENSO" if eff_active else "NORMAL"
    eff_auto_suspend = bool(auto_suspend) if auto_suspend is not None else (eff_state == "SUSPENSO")
    eff_reval = bool(revalidation_required) if revalidation_required is not None else eff_auto_suspend
    payload = {
        "active": eff_active,
        "stability_state": eff_state,
        "auto_suspend": eff_auto_suspend,
        "revalidation_required": eff_reval,
        "alerts": list(alerts or []),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "decision": "AGUARDAR",
    }
    set_state(DRIFT_ALERT_KEY, payload)
    return payload


def _data_quality_manifests() -> dict:
    pq_root = ROOT / "data" / "parquet_store"
    manifests: dict[str, dict] = {}
    for sym in ("WIN", "WDO"):
        mp = pq_root / sym / "quality_manifest.json"
        if mp.is_file():
            raw = json.loads(mp.read_text(encoding="utf-8"))
            manifests[sym] = {
                "dataset_sha256": raw.get("dataset_sha256"),
                "total_valid_bars": raw.get("total_valid_bars"),
                "total_sessions": raw.get("total_sessions"),
                "clean_sessions_count": raw.get("clean_sessions_count"),
                "blocked_sessions_count": raw.get("blocked_sessions_count"),
                "blocked_sessions": raw.get("blocked_sessions", []),
                "parquet_partitions_count": raw.get("parquet_partitions_count"),
                "duckdb_memory_limit": raw.get("duckdb_memory_limit"),
            }
        else:
            manifests[sym] = {"available": False}
    return {"store_root": str(pq_root), "manifests": manifests, "orders_enabled": False}


def _microstructure_status() -> dict:
    feed = feed_status()
    active_adapter = str(feed.get("active_adapter", "none"))
    l2_ready = active_adapter not in {"", "none", "not_configured"}
    return {
        "engine_ready": True,
        "window_ticks": 100,
        "active_adapter": active_adapter,
        "live_l2_feed_active": l2_ready,
        "default_signal": "AGUARDAR",
        "symbols": {
            "WIN": MICROSTRUCTURE.flow_snapshot("WIN"),
            "WDO": MICROSTRUCTURE.flow_snapshot("WDO"),
        },
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
    }


def _governance_summary() -> dict:
    import time as _time

    now_ms = int(_time.monotonic() * 1000)
    cost_audit = audit_b3_cost_catalog(CONFIG_DIR)
    quality = _data_quality_manifests()
    drift = _drift_alert_state()
    hyps = list_hypotheses(limit=500)
    trials = list_trials(limit=500)
    approved_for_paper = sum(1 for t in trials.get("items", []) if t.get("approved_for_paper") is True)
    chain_audit = verify_ledger_chain()
    repro = build_reproducibility_manifest(ROOT, CONFIG_DIR)
    feed = feed_status(now_ms=now_ms)
    return {
        "authority": "python_only",
        "safety_locks": {
            "seed": 42,
            "fail_closed": True,
            "orders_enabled": False,
            "entry_permitted": False,
            "default_decision": "AGUARDAR",
            "kill_switch_active": kill_switch_active(),
            "circuit_breaker_tripped": bool(ORDERS.status()["breaker_tripped"]),
            "parameter_integrity_ok": bool(PARAMETER_INTEGRITY.get("ok")),
            "ledger_chain_valid": bool(chain_audit["valid"]),
        },
        "reproducibility": repro,
        "b3_cost_audit": cost_audit,
        "data_quality": quality,
        "research_ledger": {
            "hypotheses_count": int(hyps.get("count", 0)),
            "trials_recorded_count": int(trials.get("count", 0)),
            "cumulative_n_trials_win": cumulative_trial_count("WIN"),
            "cumulative_n_trials_wdo": cumulative_trial_count("WDO"),
            "approved_for_paper_count": approved_for_paper,
            "approved_for_live_count": 0,
            "chain_valid": bool(chain_audit["valid"]),
            "head_hypothesis_chain_hash": chain_audit["head_hypothesis_chain_hash"],
            "head_trial_chain_hash": chain_audit["head_trial_chain_hash"],
        },
        "drift_latch": {
            **drift,
            "drift_clear": not drift["active"],
        },
        "feed_guardians": {
            "active_adapter": feed.get("active_adapter", "none"),
            "live_feed_healthy": bool(feed.get("live_feed_healthy", False)),
            "watchdog": feed.get("watchdog"),
            "stale_detector": feed.get("stale_detector"),
            "reconnect_guard": feed.get("reconnect_guard"),
            "clock_sync_guard": feed.get("clock_sync_guard"),
            "decision": "AGUARDAR",
            "entry_permitted": False,
            "orders_enabled": False,
        },
        "microstructure": _microstructure_status(),
        "orders_enabled": False,
        "entry_permitted": False,
    }


def _ensure_runtime_initialized() -> None:
    global PAPER, PAPER_ERROR, _RUNTIME_INIT_DIR
    current_dir = str(data_dir())
    if _RUNTIME_INIT_DIR == current_dir:
        return
    with _RUNTIME_INIT_LOCK:
        if _RUNTIME_INIT_DIR == current_dir:
            return
        try:
            PAPER = PaperSimulator(state_path=Path(current_dir) / "paper-simulation.json")
            PAPER_ERROR = None
        except RuntimeError as exc:
            PAPER, PAPER_ERROR = None, str(exc)
        initialize_calendar_storage()
        initialize_news_storage()
        initialize_journal_storage()
        initialize_macro_storage()
        initialize_research_ledger_storage()
        _RUNTIME_INIT_DIR = current_dir


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str | None = None, extra: dict | None = None) -> None:
        super().__init__(message or code)
        self.status, self.code, self.message, self.extra = status, code, message or code, extra or {}


def _paper() -> PaperSimulator:
    _ensure_runtime_initialized()
    if PAPER is None:
        raise ApiError(503, "paper_state_unavailable", PAPER_ERROR)
    return PAPER


def _allowed_host(header: str) -> bool:
    host = header.strip().lower()
    if host.startswith("["):  # IPv6 literal não é aceito (serviço só em IPv4 loopback)
        return False
    return host.rsplit(":", 1)[0] in {"127.0.0.1", "localhost"} if ":" in host else host in {"127.0.0.1", "localhost"}


class Handler(BaseHTTPRequestHandler):
    server_version = "PrumoEngine/0.8"
    timeout = 15  # corta clientes lentos/travados

    def log_message(self, fmt: str, *args: object) -> None:
        # Não registrar tokens, payloads de mercado ou dados pessoais.
        print(f"[PrumoEngine] {self.address_string()} {fmt % args}")

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        origin = self.headers.get("Origin", "")
        if origin in {"tauri://localhost", "http://tauri.localhost", "http://localhost:1420", "http://127.0.0.1:1420"}:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _fail(self, exc: Exception) -> None:
        if isinstance(exc, ApiError):
            self._send(exc.status, {"error": exc.code, "message": exc.message, **exc.extra})
        elif isinstance(exc, json.JSONDecodeError):
            self._send(400, {"error": "invalid_json", "message": str(exc)})
        elif isinstance(exc, PermissionError):
            self._send(403, {"error": "forbidden", "message": str(exc)})
        elif isinstance(exc, KeyError):
            self._send(404, {"error": "not_found", "message": str(exc.args[0]) if exc.args else "não encontrado"})
        elif isinstance(exc, (ValueError, TypeError, AttributeError)):
            self._send(400, {"error": "invalid_request", "message": str(exc)})
        elif isinstance(exc, MemoryError):
            self._send(503, {"error": "memory_budget_exceeded", "decision": "BLOQUEADO", "orders_enabled": False, "message": str(exc)})
        elif isinstance(exc, RuntimeError):
            self._send(409, {"error": "conflict", "message": str(exc)})
        elif isinstance(exc, sqlite3.Error):
            print(f"[PrumoEngine] erro de armazenamento: {exc!r}")
            self._send(503, {"error": "storage_error", "message": "Falha no armazenamento local"})
        else:
            print(f"[PrumoEngine] erro interno: {exc!r}")
            self._send(500, {"error": "internal_error", "message": "Erro interno (veja o log do serviço)"})

    def _guard(self) -> str | None:
        """Valida Host (anti DNS-rebinding), travas permanentes v3.1 e token. Retorna o path ou None se já respondeu."""
        if not _allowed_host(self.headers.get("Host", "")):
            self._send(403, {"error": "forbidden_host"})
            return None
        try:
            assert_runtime_safety_locks()
        except RuntimeError as exc:
            self._send(409, {"error": "safety_lock_violation", "decision": "BLOQUEADO", "orders_enabled": False, "message": str(exc)})
            return None
        path = urlparse(self.path).path
        if path == "/health":
            return path
        supplied = self.headers.get("Authorization", "").encode("utf-8", "surrogateescape")
        if not secrets.compare_digest(supplied, f"Bearer {TOKEN}".encode("utf-8")):
            self._send(401, {"error": "unauthorized"})
            return None
        return path

    def do_OPTIONS(self) -> None:  # noqa: N802
        if not _allowed_host(self.headers.get("Host", "")):
            self._send(403, {"error": "forbidden_host"})
            return
        self._send(200, {"ok": True})

    def do_GET(self) -> None:  # noqa: N802
        try:
            path = self._guard()
            if path is None:
                return
            if path == "/health":
                self._send(200, {"status": "ok", "service": "prumo-engine", "version": "0.8.1", "manifesto_version": "v3.1"})
                return
            _ensure_runtime_initialized()
            if path in {"/api/v1/costs/resolve", "/api/v1/costs/resolve/"}:
                query = parse_qs(urlparse(self.path).query)
                sym = (query.get("symbol", ["WIN"])[0] or "WIN").upper()
                brk = query.get("broker", [None])[0]
                resolved = resolve_broker_costs(ROOT / "config", symbol=sym, broker_id=brk)
                self._send(200, {**resolved, "orders_enabled": False})
            elif path in {"/api/v1/costs/audit", "/api/v1/costs/audit/"}:
                self._send(200, audit_b3_cost_catalog(CONFIG_DIR))
            elif path in {"/api/v1/data/quality", "/api/v1/data/quality/"}:
                self._send(200, _data_quality_manifests())
            elif path in {"/api/v1/monitoring/drift/status", "/api/v1/monitoring/drift/status/"}:
                self._send(200, {**_drift_alert_state(), "orders_enabled": False})
            elif path in {"/api/v1/microstructure/status", "/api/v1/microstructure/status/"}:
                self._send(200, _microstructure_status())
            elif path in {"/api/v1/governance/summary", "/api/v1/governance/summary/"}:
                self._send(200, _governance_summary())
            elif path in {"/api/v1/research/ledger/verify", "/api/v1/research/ledger/verify/"}:
                self._send(200, verify_ledger_chain())
            elif path in {"/api/v1/reproducibility", "/api/v1/reproducibility/"}:
                self._send(200, build_reproducibility_manifest(ROOT, CONFIG_DIR))
            elif path in {"/api/v1/calendar/b3-contracts", "/api/v1/calendar/b3-contracts/"}:
                from datetime import date as _date

                query = parse_qs(urlparse(self.path).query)
                raw_date = query.get("date", [None])[0]
                ref_d = _date.fromisoformat(raw_date) if raw_date else None
                self._send(200, {
                    "WIN": active_b3_contract("WIN", ref_d),
                    "WDO": active_b3_contract("WDO", ref_d),
                    "orders_enabled": False,
                    "fail_closed": True,
                })
            elif path == "/api/v1/system/status":
                ai = ai_status()
                ai_state = "enabled" if ai["enabled"] else ("configured" if ai["configured"] else "not_configured")
                feed_st = feed_status()
                active_feed = feed_st.get("active_adapter", "none")
                drift_st = _drift_alert_state()
                self._send(200, {
                    "service": "online", "mode": "local-observer",
                    "market_feed": active_feed if active_feed != "none" else "not_configured",
                    "live_feed_healthy": bool(feed_st.get("live_feed_healthy", False)),
                    "ai": ai_state, "order_execution": "disabled", "storage": counts(),
                    "decision": "AGUARDAR", "original_parameters": PARAMETER_INTEGRITY,
                    "paper_state": "ok" if PAPER is not None else "blocked",
                    "paper_state_error": PAPER_ERROR,
                    "news": {k: v for k, v in news_status().items() if k != "sources"},
                    "risk_policy_approved": get_policy() is not None,
                    "kill_switch_active": kill_switch_active(),
                    "drift_alert_active": drift_st["active"],
                    "drift_stability_state": drift_st["stability_state"],
                })
            elif path == "/api/v1/config/original":
                cfg_path = ROOT / "config" / "original-parameters.json"
                if not cfg_path.is_file():
                    raise ApiError(404, "config_not_found", "original-parameters.json não encontrado")
                self._send(200, json.loads(cfg_path.read_text(encoding="utf-8")))
            elif path == "/api/v1/ai/status":
                self._send(200, ai_status())
            elif path == "/api/v1/policy/risk":
                self._send(200, {"policy": get_policy(), "approved": get_policy() is not None})
            elif path == "/api/v1/risk/kill-switch":
                self._send(200, {"active": kill_switch_active()})
            elif path == "/api/v1/simulation/status":
                self._send(200, _paper().status())
            elif path == "/api/v1/intelligence/calendar/events":
                query = parse_qs(urlparse(self.path).query)
                one = lambda key: query.get(key, [None])[0]  # noqa: E731
                try:
                    limit = int(one("limit") or "200")
                except ValueError:
                    raise ApiError(400, "invalid_limit", "limit deve ser inteiro")
                self._send(200, list_events(one("start"), one("end"), one("instrument"), one("category"), limit))
            elif path == "/api/v1/intelligence/news":
                query = parse_qs(urlparse(self.path).query)
                one = lambda key, default=None: query.get(key, [default])[0]  # noqa: E731
                try:
                    limit, min_rel = int(one("limit", "60")), int(one("min_relevance", "15"))
                except ValueError:
                    raise ApiError(400, "invalid_query", "limit e min_relevance devem ser inteiros")
                if one("sort", "recent") not in {"recent", "impact"}:
                    raise ApiError(400, "invalid_query", "sort deve ser recent ou impact")
                self._send(
                    200,
                    {
                        **list_news(limit, min_rel, one("category"), one("since"), one("sort", "recent"), as_of=one("as_of")),
                        "refreshing": is_refreshing(),
                    },
                )
            elif path == "/api/v1/intelligence/news/status":
                self._send(200, {**news_status(), "refreshing": is_refreshing()})
            elif path == "/api/v1/intelligence/calendar/status":
                self._send(200, calendar_status())
            elif path == "/api/v1/feed/status":
                import time as _time
                now_ms = int(_time.monotonic() * 1000)
                self._send(200, feed_status(now_ms=now_ms))
            elif path == "/api/v1/intelligence/news/sentiment/status":
                self._send(200, sentiment_status())
            elif path == "/api/v1/intelligence/reactions":
                query = parse_qs(urlparse(self.path).query)
                one = lambda key, default=None: query.get(key, [default])[0]  # noqa: E731
                instrument = one("instrument", "WIN")
                self._send(200, summarize_conditional_reactions(instrument, one("category"), as_of=one("as_of")))
            elif path == "/api/v1/intelligence/macro/surprises":
                query = parse_qs(urlparse(self.path).query)
                one = lambda key, default=None: query.get(key, [default])[0]  # noqa: E731
                try:
                    limit = int(one("limit", "100"))
                except ValueError:
                    raise ApiError(400, "invalid_limit", "limit deve ser inteiro")
                self._send(200, list_macro_surprises(one("indicator"), limit))
            elif path == "/api/v1/orders/status":
                self._send(200, ORDERS.status())
            elif path == "/api/v1/telemetry/latency":
                self._send(200, {**TELEMETRY.snapshot(), "orders_enabled": False})
            elif path in {"/api/v1/journal/decisions", "/api/v1/journal/decisions/"}:
                query = parse_qs(urlparse(self.path).query)
                one = lambda key, default=None: query.get(key, [default])[0]  # noqa: E731
                try:
                    limit = int(one("limit", "100"))
                except ValueError:
                    raise ApiError(400, "invalid_limit", "limit deve ser inteiro")
                self._send(200, list_forward_decisions(one("symbol"), one("status"), limit))
            elif path in {"/api/v1/research/hypotheses", "/api/v1/research/hypotheses/"}:
                query = parse_qs(urlparse(self.path).query)
                one = lambda key, default=None: query.get(key, [default])[0]  # noqa: E731
                try:
                    limit = int(one("limit", "100"))
                except ValueError:
                    raise ApiError(400, "invalid_limit", "limit deve ser inteiro")
                self._send(200, list_hypotheses(one("symbol"), limit))
            elif path in {"/api/v1/research/ledger", "/api/v1/research/ledger/"}:
                query = parse_qs(urlparse(self.path).query)
                one = lambda key, default=None: query.get(key, [default])[0]  # noqa: E731
                try:
                    limit = int(one("limit", "100"))
                except ValueError:
                    raise ApiError(400, "invalid_limit", "limit deve ser inteiro")
                self._send(200, list_trials(one("symbol"), one("hypothesis_id"), limit))
            elif path in {"/api/v1/strategies/lifecycle", "/api/v1/strategies/lifecycle/"}:
                query = parse_qs(urlparse(self.path).query)
                sid = query.get("strategy_id", [None])[0]
                self._send(200, {
                    "strategy_id": sid,
                    "current_state": get_current_strategy_state(sid) if sid else None,
                    "transitions": list_strategy_transitions(sid),
                    "chain": verify_lifecycle_chain(),
                    "orders_enabled": False,
                })
            else:
                raise ApiError(404, "not_found", f"Rota não encontrada: {path}")
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)

    def _read_json_body(self, path: str) -> dict:
        cl_header = self.headers.get("Content-Length")
        if cl_header is None:
            length = 0
        else:
            try:
                length = int(cl_header.strip())
            except ValueError as exc:
                raise ApiError(400, "invalid_content_length", "Content-Length inválido") from exc
            if length < 0:
                raise ApiError(400, "invalid_content_length", "Content-Length não pode ser negativo")
        max_allowed = MAX_RESEARCH_BODY if path in LARGE_BODY_PATHS else MAX_BODY
        if length > max_allowed:
            raise ApiError(413, "payload_too_large", f"Corpo excede o limite permitido ({max_allowed} bytes)")
        raw_bytes = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw_bytes.decode("utf-8")) if raw_bytes.strip() else {}

    def do_PUT(self) -> None:  # noqa: N802
        try:
            path = self._guard()
            if path is None:
                return
            _ensure_runtime_initialized()
            raw = self._read_json_body(path)
            if path == "/api/v1/policy/risk":
                saved = set_policy(raw)
                self._send(200, {"approved": True, "policy": saved, "risk_limits": saved, "orders_enabled": False})
            else:
                raise ApiError(404, "not_found", f"Rota não encontrada: {path}")
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)

    def do_POST(self) -> None:  # noqa: N802
        try:
            path = self._guard()
            if path is None:
                return
            _ensure_runtime_initialized()
            raw = self._read_json_body(path)
            if path == "/api/v1/intelligence/calendar/refresh":
                result = refresh_bcb_calendar()
                record_event("intelligence_calendar_sync", {"ok": result.get("ok"), "source": result.get("source")})
                self._send(200 if result.get("ok") else 502, result)
            elif path == "/api/v1/intelligence/news/refresh":
                started = refresh_in_background(CONFIG_DIR, force=True)
                record_event("intelligence_news_refresh_requested", {"started": started})
                self._send(202, {"started": started, "refreshing": is_refreshing(), "orders_enabled": False})
            elif path == "/api/v1/risk/kill-switch":
                self._send(200, {"active": set_kill_switch(raw.get("active"))})
            elif path == "/api/v1/ai/review":
                result = run_read_only_review(raw)
                record_event("ai_review", {"status": result.get("status"), "orders_enabled": False})
                self._send(200, result)
            elif path == "/api/v1/simulation/tick":
                import time as _time
                now_ms = int(_time.monotonic() * 1000)
                result = _paper().update_tick(raw)
                tick_sym = str(raw.get("symbol") or "WIN").upper()
                tick_ts = str(raw.get("timestamp") or "")
                ev_key = str(raw.get("event_key") or "").strip() or (f"{tick_sym}|{tick_ts}|{raw.get('price')}" if tick_ts else None)
                guardian_obs = FEED_GUARDIANS.record_tick_observation(
                    symbol=tick_sym,
                    quote_timestamp=tick_ts,
                    now_ms=now_ms,
                    event_key=ev_key,
                )
                if result.get("triggered_closes"):
                    record_event("paper_tick_triggered_close", result)
                self._send(200, {**result, "feed_guardian": guardian_obs, "mode": "PAPER", "orders_enabled": False})
            elif path == "/api/v1/simulation/open":
                with _OPEN_LOCK:
                    self._send(*self._open_paper(raw))
            elif path == "/api/v1/simulation/close":
                result = _paper().close_position(
                    raw.get("position_id", ""), raw.get("price"), raw.get("timestamp", ""), raw.get("exit_cost", 0.0)
                )
                record_event("paper_position_closed", result)
                self._send(200, result)
            elif path == "/api/v1/backtest/run":
                enforce_memory_budget(context="http:/api/v1/backtest/run")
                raw_spec = dict(raw["contract_spec"]) if isinstance(raw.get("contract_spec"), dict) else None
                if raw_spec is not None:
                    # Nunca permite que cliente HTTP falsifique `validated=True` sobre ativo/corretora não auditada
                    raw_spec.pop("validated", None)
                brk_id = raw.get("broker_id") or raw.get("broker")
                with WORKLOAD_GUARD.acquire("heavy_research"):
                    result = run_unified_backtest(
                        bars=raw.get("bars", []),
                        signals=raw.get("signals", []),
                        symbol=raw.get("symbol", "WIN"),
                        spec_overrides=raw_spec,
                        units=raw.get("units", 1),
                        spread_ticks=raw.get("spread_ticks", 1.0),
                        max_hold_bars=raw.get("max_hold_bars", 20),
                        initial_capital=raw.get("initial_capital", 10_000.0),
                        require_validated_costs=True,
                        broker_id=str(brk_id).strip() if brk_id else None,
                        config_dir=CONFIG_DIR,
                    )
                enforce_memory_budget(context="http:/api/v1/backtest/run:done")
                self._send(200, result)
            elif path == "/api/v1/validation/evaluate":
                enforce_memory_budget(context="http:/api/v1/validation/evaluate")
                with WORKLOAD_GUARD.acquire("heavy_research"):
                    result = full_validation_suite(
                        returns=raw.get("returns", []),
                        n_trials=raw.get("n_trials", 4),
                        benchmark_sr=raw.get("benchmark_sr", 0.0),
                        returns_matrix=raw.get("returns_matrix"),
                        cpcv_groups=raw.get("cpcv_groups", 6),
                        cpcv_test_groups=raw.get("cpcv_test_groups", 2),
                        purge=raw.get("purge", 1),
                        embargo=raw.get("embargo", 1),
                        trial_sr_std=raw.get("trial_sr_std"),
                        neighbor_net_pnls=raw.get("neighbor_net_pnls"),
                        max_horizon_bars=raw.get("max_horizon_bars", 1),
                        cost_stress_25pct_profitable=raw.get("cost_stress_25pct_profitable"),
                    )
                enforce_memory_budget(context="http:/api/v1/validation/evaluate:done")
                self._send(200, result)
            elif path in {"/api/v1/journal/decisions", "/api/v1/journal/decisions/"}:
                enriched = dict(raw)
                sym = str(enriched.get("symbol") or "WIN").upper()
                brk = enriched.get("broker") or enriched.get("broker_id")
                cost_info = resolve_broker_costs(CONFIG_DIR, symbol=sym, broker_id=brk)
                if "expected_cost" not in enriched or enriched.get("expected_cost") is None:
                    enriched["expected_cost"] = round(float(cost_info["per_contract_fee"]) * 2.0, 4)
                if "expected_slippage_pts" not in enriched or enriched.get("expected_slippage_pts") is None:
                    enriched["expected_slippage_pts"] = float(cost_info["default_slippage_pts"])
                result = record_forward_decision(enriched)
                record_event("forward_decision_recorded", result)
                self._send(201, {**result, "cost_resolution": cost_info, "orders_enabled": False})
            elif path == "/api/v1/journal/resolve":
                result = resolve_forward_decision(
                    decision_id=str(raw.get("decision_id", "")),
                    realized_entry=raw.get("realized_entry"),
                    realized_exit=raw.get("realized_exit"),
                    realized_net_pnl=raw.get("realized_net_pnl"),
                    outcome=str(raw.get("outcome", "")),
                    status=str(raw.get("status", "RESOLVED")),
                )
                record_event("forward_decision_resolved", result)
                self._send(200, result)
            elif path == "/api/v1/intelligence/reactions":
                result = record_market_reaction(raw)
                self._send(201, result)
            elif path == "/api/v1/intelligence/macro/surprises":
                result = record_macro_surprise(
                    indicator=str(raw.get("indicator", "")),
                    reference_date=str(raw.get("reference_date", "")),
                    actual_value=float(raw["actual_value"]),
                    focus_median=float(raw["focus_median"]),
                    event_uid=raw.get("event_uid"),
                    released_at=raw.get("released_at"),
                    source=str(raw.get("source", "BCB/Focus")),
                )
                self._send(201, result)
            elif path == "/api/v1/intelligence/news/sentiment":
                result = classify_sentiment(str(raw.get("text", "")))
                self._send(200, result)
            elif path == "/api/v1/system/backup":
                result = backup_database()
                record_event("database_backup_created", {"size_bytes": result["size_bytes"]})
                self._send(200, result)
            elif path == "/api/v1/orders/submit":
                if kill_switch_active():
                    raise ApiError(409, "kill_switch_active", "Envio simulado bloqueado: kill switch do servidor ativo")
                if _drift_alert_state()["active"]:
                    raise ApiError(409, "drift_alert_active", "Envio simulado bloqueado: alerta de edge decay/fidelidade ativo")
                if not PARAMETER_INTEGRITY.get("ok"):
                    raise ApiError(409, "parameter_integrity_failed", "Envio simulado bloqueado: integridade dos parâmetros originais violada")
                with TELEMETRY.measure("order_submit"):
                    result = ORDERS.submit_order(
                        order_id=str(raw.get("order_id", "")),
                        client_order_id=str(raw.get("client_order_id", "")),
                        symbol=str(raw.get("symbol", "")),
                        side=str(raw.get("side", "")),
                        order_type=str(raw.get("order_type", "LIMIT")),
                        units=raw.get("units", 0),
                        reference_price=raw.get("reference_price", 0.0),
                        limit_price=raw.get("limit_price"),
                    )
                self._send(201, result)
            elif path == "/api/v1/orders/transition":
                with TELEMETRY.measure("order_transition"):
                    result = ORDERS.transition(
                        order_id=str(raw.get("order_id", "")),
                        new_state=str(raw.get("new_state", "")),
                        fill_units=raw.get("fill_units", 0),
                        fill_price=raw.get("fill_price"),
                        reason=raw.get("reason"),
                    )
                self._send(200, result)
            elif path == "/api/v1/orders/reconcile":
                result = ORDERS.reconcile_positions(raw.get("external_positions") or {})
                self._send(200 if result["reconciled"] else 409, result)
            elif path == "/api/v1/orders/breaker/reset":
                result = ORDERS.reset_breaker(confirm=raw.get("confirm") is True)
                record_event("circuit_breaker_reset", result)
                self._send(200, result)
            elif path == "/api/v1/monitoring/drift":
                enforce_memory_budget(context="http:/api/v1/monitoring/drift")
                prev_drift = _drift_alert_state()
                obs_trades = raw["observed_trades"] if "observed_trades" in raw else []
                req_min_sample = int(raw["min_sample"]) if ("min_sample" in raw and raw["min_sample"] is not None) else None
                req_min_samples = int(raw["min_samples"]) if ("min_samples" in raw and raw["min_samples"] is not None) else None
                result = evaluate_execution_drift(
                    baseline=raw.get("baseline") or {},
                    observed_trades=obs_trades,
                    min_sample=req_min_sample,
                    min_samples=req_min_samples,
                    strategy_id=str(raw["strategy_id"]) if raw.get("strategy_id") else None,
                    previous_alert_active=bool(prev_drift["active"]),
                )
                res_state = str(result.get("stability_state") or ("SUSPENSO" if result.get("drift_detected") else "NORMAL")).upper()
                if result.get("drift_detected") or res_state in {"DEGRADADO", "SUSPENSO"}:
                    _set_drift_alert_state(
                        True,
                        result.get("alerts") or [],
                        stability_state=res_state,
                        auto_suspend=bool(result.get("auto_suspend", res_state == "SUSPENSO")),
                        revalidation_required=bool(result.get("revalidation_required", res_state == "SUSPENSO")),
                    )
                    record_event(
                        "sequential_drift_alert_latched",
                        {
                            "stability_state": res_state,
                            "alerts": result.get("alerts") or [],
                            "strategy_id": raw.get("strategy_id"),
                        },
                    )
                elif not prev_drift["active"]:
                    _set_drift_alert_state(
                        False,
                        [],
                        stability_state=res_state,
                        auto_suspend=False,
                        revalidation_required=False,
                    )
                self._send(200, result)
            elif path == "/api/v1/monitoring/paper-fidelity":
                result = evaluate_paper_vs_theoretical(
                    theoretical_trades=raw.get("theoretical_trades") or [],
                    simulated_trades=raw.get("simulated_trades") or [],
                    min_fill_rate=float(raw.get("min_fill_rate", 0.85)),
                    max_p95_latency_ms=float(raw.get("max_p95_latency_ms", 500.0)),
                    max_slippage_ratio=float(raw.get("max_slippage_ratio", 1.50)),
                    min_pnl_adherence=float(raw.get("min_pnl_adherence", 0.75)),
                    min_sample=int(raw.get("min_sample", 10)),
                )
                if result.get("status") == "FIDELITY_ALERT":
                    _set_drift_alert_state(
                        True,
                        result.get("alerts") or [],
                        stability_state="SUSPENSO",
                        auto_suspend=True,
                        revalidation_required=True,
                    )
                    record_event("paper_fidelity_alert_latched", {"alerts": result.get("alerts") or []})
                self._send(200, result)
            elif path == "/api/v1/monitoring/drift/reset":
                if raw.get("confirm") is not True:
                    raise ApiError(400, "confirmation_required", "Confirmação explícita (confirm=true) obrigatória para rearmar drift alert")
                st = _set_drift_alert_state(
                    False,
                    [],
                    stability_state="NORMAL",
                    auto_suspend=False,
                    revalidation_required=False,
                )
                record_event("sequential_drift_alert_reset", st)
                self._send(200, {**st, "orders_enabled": False})
            elif path == "/api/v1/telemetry/benchmark":
                self._send(200, run_hotpath_benchmark(int(raw.get("iterations", 500))))
            elif path == "/api/v1/journal/auto-resolve":
                result = auto_resolve_from_bars(raw.get("bars") or [], str(raw.get("symbol", "WIN")))
                self._send(200, result)
            elif path == "/api/v1/intelligence/reactions/capture":
                result = capture_event_reactions_from_bars(
                    event_uid=str(raw.get("event_uid", "")),
                    instrument=str(raw.get("instrument", "WIN")),
                    scheduled_at=str(raw.get("scheduled_at", "")),
                    bars=raw.get("bars") or [],
                    data_source=str(raw.get("data_source", "historical_bars")),
                    available_at=str(raw["available_at"]) if raw.get("available_at") else None,
                    as_of=str(raw["as_of"]) if raw.get("as_of") else None,
                )
                self._send(201, result)
            elif path == "/api/v1/research/cycle":
                enforce_memory_budget(context="http:/api/v1/research/cycle")
                brk_id = raw.get("broker_id") or raw.get("broker")
                with WORKLOAD_GUARD.acquire("heavy_research"):
                    result = run_research_cycle(
                        bars=raw.get("bars") or [],
                        symbol=str(raw.get("symbol", "WIN")),
                        config_dir=CONFIG_DIR,
                        window_bars=int(raw.get("window_bars", 500)),
                        step_bars=int(raw.get("step_bars", 250)),
                        max_windows=int(raw.get("max_windows", 5)),
                        use_ai_audit=bool(raw.get("use_ai_audit", False)),
                        broker_id=str(brk_id).strip() if brk_id else None,
                    )
                enforce_memory_budget(context="http:/api/v1/research/cycle:done")
                self._send(200, result)
            elif path in {"/api/v1/research/hypotheses", "/api/v1/research/hypotheses/"}:
                result = register_hypothesis(raw)
                record_event("research_hypothesis_registered", {"hypothesis_id": result["hypothesis_id"], "symbol": result["symbol"]})
                self._send(201, result)
            elif path in {"/api/v1/research/ledger/trials", "/api/v1/research/ledger/trials/"}:
                result = record_trial(raw)
                record_event("research_trial_recorded", {"trial_id": result["trial_id"], "verdict": result["verdict"]})
                self._send(201, result)
            elif path in {"/api/v1/costs/reconcile-note", "/api/v1/costs/reconcile-note/"}:
                result = reconcile_broker_note_costs(CONFIG_DIR, raw)
                record_event("broker_note_reconciled", {"symbol": result["symbol"], "note_id": result["note_id"], "attestation_sha256": result["attestation_sha256"]})
                self._send(200, result)
            elif path in {"/api/v1/strategies/lifecycle/transition", "/api/v1/strategies/lifecycle/transition/"}:
                result = transition_strategy_state(
                    strategy_id=str(raw.get("strategy_id", "")),
                    to_state=str(raw.get("to_state", "")),
                    reason=str(raw.get("reason", "")),
                    actor=str(raw.get("actor", "python_core")),
                    metadata=raw.get("metadata") if isinstance(raw.get("metadata"), dict) else None,
                )
                record_event("strategy_lifecycle_transition", result)
                self._send(201, result)
            elif path in {"/api/v1/decision/evaluate", "/api/v1/decision/evaluate/"}:
                drift_active = _drift_alert_state()["active"]
                breaker_active = bool(ORDERS.status()["breaker_tripped"])
                sid = raw.get("strategy_id")
                db_state = get_current_strategy_state(str(sid)) if sid else None
                eff_state = db_state if db_state is not None else raw.get("strategy_state")
                result = evaluate_gate(
                    raw,
                    server_kill_switch=kill_switch_active(),
                    server_drift_detected=drift_active,
                    server_breaker_tripped=breaker_active,
                    strategy_state=eff_state,
                )
                if not PARAMETER_INTEGRITY.get("ok"):
                    result["decision"] = "BLOQUEADO"
                    result["decision_v31"] = "BLOQUEADO"
                    result["entry_permitted"] = False
                    result["blockers"].append("Integridade do snapshot dos parâmetros originais não confirmada")
                record_decision(result)
                record_event("decision_evaluated", result)
                self._send(200, result)
            else:
                raise ApiError(404, "not_found", f"Rota não encontrada: {path}")
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)

    def _open_paper(self, raw: dict) -> tuple[int, dict]:
        sim = _paper()
        intent = raw.get("intent", {})
        if not isinstance(intent, dict):
            raise ApiError(400, "invalid_request", "intent deve ser objeto")
        limits, notes = effective_limits(raw.get("risk_limits"))
        context = raw.get("risk_context", {})
        context = dict(context) if isinstance(context, dict) else {}
        extra_blockers: list[str] = list(notes) if limits is None else []
        if kill_switch_active():
            extra_blockers.append("Kill switch do servidor ativo")
        if not PARAMETER_INTEGRITY.get("ok"):
            extra_blockers.append("Integridade do snapshot dos parâmetros originais não confirmada")

        # Contadores derivados do estado do servidor prevalecem sobre o que o cliente declara.
        try:
            stats = sim.session_stats(intent["timestamp"])
            for key in ("trades_today", "consecutive_losses"):
                declared = context.get(key)
                context[key] = max(declared, stats[key]) if isinstance(declared, int) and not isinstance(declared, bool) else stats[key]
        except (KeyError, ValueError, TypeError):
            extra_blockers.append("Intenção sem timestamp válido: contadores de sessão não verificáveis")

        # O contexto de risco precisa descrever EXATAMENTE a ordem proposta.
        if intent.get("units") != context.get("proposed_units"):
            extra_blockers.append("Quantidade da intenção difere de proposed_units do contexto de risco")

        risk = evaluate_operational_risk(limits or {}, context)
        if extra_blockers:
            risk["approved"] = False
            risk["decision"] = "BLOQUEADO"
            risk["blockers"] = extra_blockers + risk["blockers"]
        if notes:
            risk["notes"] = notes
        if not risk["approved"]:
            record_event("paper_open_blocked", {"blockers": risk["blockers"]})
            return 409, {"error": "risk_blocked", "risk": risk}
        result = sim.open_position(intent, risk_approved=True, max_tick_age_ms=limits["max_quote_age_ms"])
        record_event("paper_position_opened", result)
        return 200, {"position": result, "risk": risk, "orders_enabled": False}


def _watch_parent_pipe() -> None:
    """Encerra o serviço se o processo pai (Tauri) morrer: evita sidecar órfão ocupando a porta."""
    def watch() -> None:
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)
    threading.Thread(target=watch, name="parent-watch", daemon=True).start()


def _write_token_atomically(token: str) -> None:
    token_path = data_dir() / "session.token"
    tmp = token_path.with_suffix(".tmp")
    tmp.write_text(token, encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    os.replace(tmp, token_path)


def main() -> None:
    import argparse
    assert_runtime_safety_locks()
    parser = argparse.ArgumentParser(description="Prumo local engine")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    if os.getenv("PRUMO_EXIT_ON_STDIN_EOF") == "1":
        _watch_parent_pipe()
    _ensure_runtime_initialized()
    _write_token_atomically(TOKEN)
    if os.getenv("PRUMO_NEWS_AUTOREFRESH", "1") != "0":
        start_autorefresh(CONFIG_DIR)
    record_event("engine_started", {"version": "0.8.1", "manifesto_version": "v3.1", "orders_enabled": False, "paper_state": "ok" if PAPER else "blocked"})
    server = ThreadingHTTPServer((HOST, args.port), Handler)
    print(f"Prumo Engine listening on http://{HOST}:{args.port}")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop_autorefresh()
        server.server_close()
        record_event("engine_stopped", {})


if __name__ == "__main__":
    main()
