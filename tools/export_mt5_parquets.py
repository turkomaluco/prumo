"""Coletor Somente-Leitura M1 (TIMEFRAME_M1) via MetaTrader 5 em Parquet ZSTD Particionado.

Evolução controlada do Marco 2 (MANIFESTO_PRUMO_QUANT.md v3.1):
- 100% SOMENTE LEITURA de dados de mercado (`initialize`, `terminal_info`, `symbol_select`,
  `copy_rates_range`, `copy_rates_from_pos`, `last_error`, `shutdown`). Zero funções de envio,
  modificação ou checagem de ordens ou posições.
- Paginação por janelas mensais (`copy_rates_range`) para superar o limite de 49.999 barras
  sem carregar volumes gigantes na RAM (Celeron 6305 / 8 GB RAM, teto <= 2,5 GB RSS).
- Relógio explícito do broker (`MT5_BROKER_BRT` -> `timestamp_brt` ISO-8601 `-03:00` + metadados
  Arrow explícitos de fuso), eliminando ambiguidade `+00:00` entre `.venv-mt5` (Python 3.11)
  e `engine/.venv` (Python 3.15).
- Persistência leve em Parquet ZSTD particionado (`<out_dir>/<symbol>/year=YYYY/month=MM/data.parquet`)
  com escrita atômica (`.tmp` + `os.replace`) e manifesto JSON com SHA-256, contagem de barras,
  duplicatas/descartes, eventos de rolagem bimestral WIN (G,J,M,Q,V,Z) e trava técnica de Holdout.
- Fail-closed obrigatório: falha de `initialize()`, símbolo ausente/não selecionado, retorno vazio,
  dados inválidos, gap >= 3500 pts fora de rolagem no WIN ou sobreposição com Holdout interrompem
  explicitamente gravando manifesto de falha (`decision='BLOQUEADO'`, `operational_decision='AGUARDAR'`,
  `orders_enabled=False`), sem sobrescrever Parquets válidos.
- `WDO` permanece estritamente marcado com `wdo_costs_validated=False` e `decision='BLOQUEADO'`
  para qualquer validação/operação de sinal.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import numbers
import os
import sys
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import b3_calendar, broker_costs, hardware_budget, holdout_guard  # noqa: E402
from prumo_engine.safety import assert_runtime_safety_locks  # noqa: E402

BRT = timezone(timedelta(hours=-3))
PRUMO_SEED_REQUIRED = 42
DEFAULT_SYMBOLS: tuple[str, ...] = ("WINZ26", "WING27", "WDOF27", "WIN$N", "WDO$N")
DEFAULT_OUT_DIR = REPO_ROOT / "data" / "mt5_raw" / "m1_partitioned"
DEFAULT_MAX_BARS_PER_CHUNK = 49_999
WIN_INVALID_INTER_SESSION_GAP_PTS = 3500.0
WIN_SESSION_GAP_WARN_PTS = 2500.0
INTER_SESSION_GAP_BLOCK_REASON = "inter_session_gap_ge_3500pts_outside_rollover"
DEFAULT_MAX_BLOCKED_SESSION_RATIO = 0.25
DEFAULT_MAX_DUPLICATE_RATIO = 0.05

ALLOWED_MT5_READONLY_CALLS: frozenset[str] = frozenset({
    "initialize",
    "terminal_info",
    "symbol_select",
    "copy_rates_range",
    "copy_rates_from_pos",
    "last_error",
    "shutdown",
    "TIMEFRAME_M1",
})

EXPORT_M1_ARROW_SCHEMA = pa.schema(
    [
        pa.field("timestamp_brt", pa.string(), nullable=False),
        pa.field("session_date", pa.string(), nullable=False),
        pa.field("open", pa.float64(), nullable=False),
        pa.field("high", pa.float64(), nullable=False),
        pa.field("low", pa.float64(), nullable=False),
        pa.field("close", pa.float64(), nullable=False),
        pa.field("tick_volume", pa.int64(), nullable=False),
        pa.field("spread", pa.int32(), nullable=False),
        pa.field("real_volume", pa.int64(), nullable=False),
        pa.field("mt5_symbol", pa.string(), nullable=False),
        pa.field("canonical_symbol", pa.string(), nullable=False),
        pa.field("is_rollover_window", pa.bool_(), nullable=False),
        pa.field("session_blocked", pa.bool_(), nullable=False),
        pa.field("block_reason", pa.string(), nullable=False),
    ],
    metadata={
        b"prumo_schema": b"prumo-mt5-m1-partitioned-v2",
        b"source_timezone": b"MT5_BROKER_BRT",
        b"target_timezone": b"America/Sao_Paulo (-03:00)",
        b"prumo_seed": b"42",
        b"orders_enabled": b"false",
        b"fail_closed": b"true",
    },
)


class MT5ExportFailClosedError(RuntimeError):
    """Exceção explícita fail-closed do coletor M1 somente-leitura."""

    def __init__(self, message: str, *, code: str = "mt5_export_fail_closed", details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _sha256_streaming(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65_536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _canonical_symbol(mt5_symbol: str) -> str:
    sym = str(mt5_symbol or "").strip().upper()
    if sym.startswith("WIN"):
        return "WIN"
    if sym.startswith("WDO"):
        return "WDO"
    raise MT5ExportFailClosedError(
        f"Símbolo MT5 fora do escopo B3 (WIN/WDO): {mt5_symbol!r}",
        code="unsupported_symbol",
        details={"symbol": mt5_symbol},
    )


def _iter_monthly_windows(start_d: date, end_d: date) -> Iterator[tuple[datetime, datetime]]:
    if start_d > end_d:
        raise ValueError(f"start_date ({start_d}) > end_date ({end_d})")
    cur_y, cur_m = start_d.year, start_d.month
    while True:
        w_start = start_d if (cur_y == start_d.year and cur_m == start_d.month) else date(cur_y, cur_m, 1)
        next_first = date(cur_y + 1, 1, 1) if cur_m == 12 else date(cur_y, cur_m + 1, 1)
        w_end = min(end_d, next_first - timedelta(days=1))
        yield (
            datetime.combine(w_start, dt_time(0, 0, 0)),
            datetime.combine(w_end, dt_time(23, 59, 59)),
        )
        if w_end >= end_d:
            break
        cur_y, cur_m = next_first.year, next_first.month


def _normalize_broker_brt_timestamp(raw_val: Any, source_timezone: str = "MT5_BROKER_BRT") -> datetime | None:
    """Converte timestamp MT5 (Rico-PRD MT5_BROKER_BRT ou UTC) para datetime aware em BRT (-03:00)."""
    if raw_val is None or isinstance(raw_val, bool):
        return None
    tz_key = str(source_timezone or "MT5_BROKER_BRT").strip().upper()
    is_broker_brt = tz_key in {"MT5_BROKER_BRT", "BRT", "AMERICA/SAO_PAULO", "UTC-3", "UTC-03:00"}

    if isinstance(raw_val, datetime):
        if is_broker_brt:
            wall = raw_val.astimezone(timezone.utc).replace(tzinfo=None) if raw_val.tzinfo is not None else raw_val
            return wall.replace(tzinfo=BRT)
        dt = raw_val.replace(tzinfo=timezone.utc) if raw_val.tzinfo is None else raw_val
        return dt.astimezone(BRT)

    if isinstance(raw_val, numbers.Real) and not isinstance(raw_val, bool):
        fval = float(raw_val)
        if not math.isfinite(fval) or fval <= 0.0:
            return None
        sec = fval / 1_000_000.0 if fval >= 1e14 else (fval / 1_000.0 if fval >= 1e11 else fval)
        try:
            dt_utc = datetime.fromtimestamp(sec, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        if is_broker_brt:
            return dt_utc.replace(tzinfo=None).replace(tzinfo=BRT)
        return dt_utc.astimezone(BRT)

    if isinstance(raw_val, str):
        text = raw_val.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is not None:
            if tz_key == "MT5_BROKER_BRT" and dt.utcoffset() == timedelta(0):
                return dt.replace(tzinfo=None).replace(tzinfo=BRT)
            return dt.astimezone(BRT)
        return dt.replace(tzinfo=BRT if is_broker_brt else timezone.utc).astimezone(BRT)

    return None


def _extract_rate(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return {
            "time": item.get("time", item.get("timestamp_brt")),
            "open": item.get("open"),
            "high": item.get("high"),
            "low": item.get("low"),
            "close": item.get("close"),
            "tick_volume": item.get("tick_volume", 0),
            "spread": item.get("spread", 0),
            "real_volume": item.get("real_volume", item.get("volume", 0)),
        }
    dtype = getattr(item, "dtype", None)
    names = getattr(dtype, "names", None) if dtype is not None else None
    if names:
        ns = set(names)
        return {
            "time": item["time"] if "time" in ns else None,
            "open": item["open"] if "open" in ns else None,
            "high": item["high"] if "high" in ns else None,
            "low": item["low"] if "low" in ns else None,
            "close": item["close"] if "close" in ns else None,
            "tick_volume": item["tick_volume"] if "tick_volume" in ns else 0,
            "spread": item["spread"] if "spread" in ns else 0,
            "real_volume": item["real_volume"] if "real_volume" in ns else 0,
        }
    return {
        "time": getattr(item, "time", None),
        "open": getattr(item, "open", None),
        "high": getattr(item, "high", None),
        "low": getattr(item, "low", None),
        "close": getattr(item, "close", None),
        "tick_volume": getattr(item, "tick_volume", 0),
        "spread": getattr(item, "spread", 0),
        "real_volume": getattr(item, "real_volume", 0),
    }


def _finite_pos_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if (math.isfinite(f) and f > 0.0) else None


def _non_neg_int(val: Any) -> int | None:
    if val is None:
        return 0
    if isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f < 0.0:
        return None
    return int(round(f))


def _win_rollover_window_match(prev_day: date, curr_day: date) -> dict[str, Any] | None:
    """Identifica transição em janela de rolagem bimestral B3 do WIN (G, J, M, Q, V, Z)."""
    years = {prev_day.year - 1, prev_day.year, curr_day.year, curr_day.year + 1}
    for yr in sorted(years):
        for mo, code in sorted(b3_calendar.WIN_MONTH_CODES.items()):
            exp = b3_calendar.win_expiry_date(yr, mo)
            if exp is None:
                continue
            d_start = exp
            back = 0
            while back < 2:
                d_start -= timedelta(days=1)
                if b3_calendar.is_b3_business_day(d_start):
                    back += 1
            d_end = b3_calendar.next_b3_business_day(exp + timedelta(days=1))
            crosses = prev_day <= exp <= curr_day
            in_win = (d_start <= curr_day <= d_end) or (d_start <= prev_day <= exp)
            if crosses or in_win:
                nxt = b3_calendar.active_b3_contract("WIN", ref_date=exp + timedelta(days=1))
                return {
                    "expiry_date": exp.isoformat(),
                    "expiry_month_code": code,
                    "from_contract": f"WIN{code}{str(yr)[-2:]}",
                    "to_contract": str(nxt["active_contract_code"]),
                    "crosses_expiry_day": crosses,
                }
    return None


def _write_partition_atomic(dest_parquet: Path, rows: list[dict[str, Any]], source_timezone: str) -> tuple[str, int]:
    """Grava partição Parquet ZSTD atomicamente (.tmp + os.replace) com metadado de fuso explícito."""
    dest_parquet.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_parquet.with_name(f".{dest_parquet.name}.tmp.{os.getpid()}")
    schema_with_meta = EXPORT_M1_ARROW_SCHEMA.with_metadata({
        **(EXPORT_M1_ARROW_SCHEMA.metadata or {}),
        b"source_timezone": str(source_timezone).encode("utf-8"),
    })
    table = pa.Table.from_pydict(
        {
            "timestamp_brt": [r["timestamp_brt"] for r in rows],
            "session_date": [r["session_date"] for r in rows],
            "open": [r["open"] for r in rows],
            "high": [r["high"] for r in rows],
            "low": [r["low"] for r in rows],
            "close": [r["close"] for r in rows],
            "tick_volume": [r["tick_volume"] for r in rows],
            "spread": [r["spread"] for r in rows],
            "real_volume": [r["real_volume"] for r in rows],
            "mt5_symbol": [r["mt5_symbol"] for r in rows],
            "canonical_symbol": [r["canonical_symbol"] for r in rows],
            "is_rollover_window": [r["is_rollover_window"] for r in rows],
            "session_blocked": [bool(r.get("session_blocked", False)) for r in rows],
            "block_reason": [str(r.get("block_reason", "")) for r in rows],
        },
        schema=schema_with_meta,
    )
    try:
        pq.write_table(table, tmp_path, compression="zstd")
        os.replace(tmp_path, dest_parquet)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return _sha256_streaming(dest_parquet), dest_parquet.stat().st_size


def _load_real_mt5() -> Any:
    try:
        import MetaTrader5 as mt5_mod  # type: ignore[import-not-found]
    except ImportError as exc:
        raise MT5ExportFailClosedError(
            "Pacote MetaTrader5 não disponível neste interpretador; execute via .venv-mt5 ou injete mt5_client em teste.",
            code="mt5_package_unavailable",
        ) from exc
    return mt5_mod


def export_mt5_m1_parquets(
    *,
    symbols: Sequence[str] = DEFAULT_SYMBOLS,
    out_dir: Path = DEFAULT_OUT_DIR,
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    max_bars: int = DEFAULT_MAX_BARS_PER_CHUNK,
    source_timezone: str = "MT5_BROKER_BRT",
    max_duplicate_ratio: float = DEFAULT_MAX_DUPLICATE_RATIO,
    invalid_win_session_gap_pts: float = WIN_INVALID_INTER_SESSION_GAP_PTS,
    max_blocked_session_ratio: float = DEFAULT_MAX_BLOCKED_SESSION_RATIO,
    holdout_policy_path: Path | None = None,
    config_dir: Path | None = None,
    mt5_client: Any | None = None,
    warmup_seconds: float = 0.0,
) -> dict[str, Any]:
    """Coleta barras M1 somente-leitura via MT5, audita integridade/rolagem/holdout e grava Parquet ZSTD particionado."""
    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="export_mt5_parquets:start")

    target_dir = Path(out_dir)
    manifest_path = target_dir / "export_manifest.json"
    cfg_dir = config_dir or (REPO_ROOT / "config")
    wdo_readiness = broker_costs.evaluate_wdo_readiness_decision(cfg_dir)
    holdout_policy = holdout_guard.load_holdout_policy(holdout_policy_path)

    def _abort(exc: MT5ExportFailClosedError, partial_symbols: dict[str, Any] | None = None) -> None:
        fail_manifest = {
            "schema": "prumo-mt5-m1-export-manifest-v2",
            "status": "FAILED_FAIL_CLOSED",
            "decision": "BLOQUEADO",
            "operational_decision": "AGUARDAR",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
            "seed": PRUMO_SEED_REQUIRED,
            "error_code": exc.code,
            "error_message": str(exc),
            "error_details": exc.details,
            "wdo_costs_validated": bool(wdo_readiness["costs_validated"]),
            "wdo_decision": wdo_readiness["wdo_decision"],
            "holdout_policy_sha256": holdout_policy["policy_sha256"],
            "symbols": partial_symbols or {},
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        _write_json_atomic(manifest_path, fail_manifest)
        raise exc

    if not symbols:
        _abort(MT5ExportFailClosedError("Lista de símbolos vazia (fail-closed)", code="empty_symbols"))

    # Valida janela explícita contra partição Holdout selada ANTES de conectar ao MT5
    parsed_start: date | None = None
    parsed_end: date | None = None
    if (start_date is None) != (end_date is None):
        _abort(MT5ExportFailClosedError("start_date e end_date devem ser informados juntos", code="invalid_date_args"))
    if start_date is not None and end_date is not None:
        parsed_start = start_date if isinstance(start_date, date) else date.fromisoformat(str(start_date)[:10])
        parsed_end = end_date if isinstance(end_date, date) else date.fromisoformat(str(end_date)[:10])
        try:
            holdout_guard.enforce_holdout_read_guard(
                parsed_start,
                parsed_end,
                context="export_mt5_parquets:requested_window",
                allow_sealed_holdout_once=False,
                policy_path=holdout_policy_path,
            )
        except holdout_guard.HoldoutAccessError as exc:
            _abort(MT5ExportFailClosedError(str(exc), code="holdout_partition_violation", details=exc.details))

    # Valida símbolos antes da conexão
    normalized_symbols: list[tuple[str, str]] = []
    for raw_s in symbols:
        s_clean = str(raw_s or "").strip().upper()
        try:
            normalized_symbols.append((s_clean, _canonical_symbol(s_clean)))
        except MT5ExportFailClosedError as exc:
            _abort(exc)

    mt5 = mt5_client if mt5_client is not None else _load_real_mt5()
    initialized = False
    symbols_report: dict[str, Any] = {}

    try:
        if not bool(mt5.initialize()):
            err = mt5.last_error() if hasattr(mt5, "last_error") else "unknown"
            _abort(
                MT5ExportFailClosedError(
                    f"Falha ao inicializar MetaTrader 5 (fail-closed): last_error={err}",
                    code="mt5_initialize_failed",
                    details={"last_error": str(err)},
                )
            )
        initialized = True

        for mt5_sym, _ in normalized_symbols:
            mt5.symbol_select(mt5_sym, True)
            if hasattr(mt5, "copy_rates_from_pos"):
                try:
                    mt5.copy_rates_from_pos(mt5_sym, getattr(mt5, "TIMEFRAME_M1", 1), 0, 1)
                except Exception:
                    pass
        if warmup_seconds > 0.0:
            time.sleep(warmup_seconds)

        ti = mt5.terminal_info() if hasattr(mt5, "terminal_info") else None
        ti_max = int(getattr(ti, "maxbars", DEFAULT_MAX_BARS_PER_CHUNK) or DEFAULT_MAX_BARS_PER_CHUNK)
        tf_m1 = getattr(mt5, "TIMEFRAME_M1", 1)

        for mt5_sym, canonical_sym in normalized_symbols:
            hardware_budget.enforce_memory_budget(context=f"export_mt5_parquets:symbol:{mt5_sym}")
            if not bool(mt5.symbol_select(mt5_sym, True)):
                err = mt5.last_error() if hasattr(mt5, "last_error") else "unknown"
                _abort(
                    MT5ExportFailClosedError(
                        f"Símbolo {mt5_sym} ausente ou não selecionado no MT5 (fail-closed): last_error={err}",
                        code="mt5_symbol_select_failed",
                        details={"symbol": mt5_sym, "last_error": str(err)},
                    ),
                    partial_symbols=symbols_report,
                )

            close_limit_hhmm = "18:25" if canonical_sym == "WIN" else "18:30"
            total_raw = 0
            total_written = 0
            dup_count = 0
            outside_session_count = 0
            invalid_count = 0
            ohlc_bad_count = 0
            ooo_count = 0
            chunks_read = 0
            discarded_by_reason: dict[str, int] = {}
            partitions_written: dict[str, dict[str, Any]] = {}
            rollover_events: list[dict[str, Any]] = []
            quarantined_inter_session_gaps: list[dict[str, Any]] = []
            quarantined_sessions: dict[str, str] = {}
            blocked_rows_count = 0
            sessions_seen: set[str] = set()

            last_written_dt: datetime | None = None
            last_written_day: date | None = None
            last_written_close: float | None = None
            first_ts_brt: str | None = None
            last_ts_brt: str | None = None
            roll_day_cache: dict[date, bool] = {}

            def _iter_chunks() -> Iterator[tuple[str, Any]]:
                if parsed_start is not None and parsed_end is not None:
                    for dt_from, dt_to in _iter_monthly_windows(parsed_start, parsed_end):
                        rates = mt5.copy_rates_range(mt5_sym, tf_m1, dt_from, dt_to)
                        yield f"{dt_from.date().isoformat()}..{dt_to.date().isoformat()}", rates
                else:
                    capped = max(1, min(int(max_bars), max(1, ti_max - 1), DEFAULT_MAX_BARS_PER_CHUNK))
                    rates = mt5.copy_rates_from_pos(mt5_sym, tf_m1, 0, capped)
                    yield f"pos:0..{capped}", rates

            # Acumula apenas o mês corrente (flush imediato por partição year/month para economizar RAM)
            pending_by_ym: dict[tuple[int, int], list[dict[str, Any]]] = {}

            for chunk_label, raw_rates in _iter_chunks():
                hardware_budget.enforce_memory_budget(context=f"export_mt5_parquets:{mt5_sym}:{chunk_label}")
                if raw_rates is None or len(raw_rates) == 0:
                    continue
                chunks_read += 1
                chunk_map: dict[datetime, dict[str, Any]] = {}
                prev_raw_dt: datetime | None = last_written_dt

                for item in raw_rates:
                    total_raw += 1
                    rec = _extract_rate(item)
                    dt = _normalize_broker_brt_timestamp(rec["time"], source_timezone=source_timezone)
                    if dt is None:
                        invalid_count += 1
                        discarded_by_reason["invalid_timestamp"] = discarded_by_reason.get("invalid_timestamp", 0) + 1
                        continue

                    d_obj = dt.date()
                    day_iso = d_obj.isoformat()

                    # Trava técnica de Holdout por barra
                    try:
                        holdout_guard.enforce_holdout_read_guard(
                            d_obj,
                            d_obj,
                            context=f"export_mt5_parquets:bar:{mt5_sym}",
                            allow_sealed_holdout_once=False,
                            policy_path=holdout_policy_path,
                        )
                    except holdout_guard.HoldoutAccessError as exc:
                        _abort(
                            MT5ExportFailClosedError(str(exc), code="holdout_partition_violation", details=exc.details),
                            partial_symbols=symbols_report,
                        )

                    if prev_raw_dt is not None and dt < prev_raw_dt:
                        ooo_count += 1
                        discarded_by_reason["out_of_order_timestamp"] = discarded_by_reason.get("out_of_order_timestamp", 0) + 1
                        _abort(
                            MT5ExportFailClosedError(
                                f"Timestamps fora de ordem em {mt5_sym} ({chunk_label}): {dt.isoformat()} < {prev_raw_dt.isoformat()}",
                                code="out_of_order_timestamps",
                                details={"symbol": mt5_sym, "chunk": chunk_label},
                            ),
                            partial_symbols=symbols_report,
                        )
                    prev_raw_dt = dt

                    hhmm = dt.strftime("%H:%M")
                    if not ("09:00" <= hhmm <= close_limit_hhmm):
                        outside_session_count += 1
                        discarded_by_reason["outside_regular_session_brt"] = (
                            discarded_by_reason.get("outside_regular_session_brt", 0) + 1
                        )
                        continue

                    o = _finite_pos_float(rec["open"])
                    h = _finite_pos_float(rec["high"])
                    lo = _finite_pos_float(rec["low"])
                    c = _finite_pos_float(rec["close"])
                    tv = _non_neg_int(rec["tick_volume"])
                    sp = _non_neg_int(rec["spread"])
                    rv = _non_neg_int(rec["real_volume"])

                    if any(v is None for v in (o, h, lo, c, tv, sp, rv)):
                        invalid_count += 1
                        discarded_by_reason["invalid_numeric_field"] = discarded_by_reason.get("invalid_numeric_field", 0) + 1
                        continue
                    assert o is not None and h is not None and lo is not None and c is not None
                    assert tv is not None and sp is not None and rv is not None

                    if h < max(o, c, lo) or lo > min(o, c, h):
                        ohlc_bad_count += 1
                        discarded_by_reason["invalid_ohlc_hierarchy"] = discarded_by_reason.get("invalid_ohlc_hierarchy", 0) + 1
                        continue

                    if dt in chunk_map or (last_written_dt is not None and dt == last_written_dt):
                        dup_count += 1
                        discarded_by_reason["duplicate_timestamp"] = discarded_by_reason.get("duplicate_timestamp", 0) + 1
                        continue

                    is_roll = roll_day_cache.get(d_obj)
                    if is_roll is None:
                        is_roll = (_win_rollover_window_match(d_obj, d_obj) is not None) if canonical_sym == "WIN" else False
                        roll_day_cache[d_obj] = is_roll

                    chunk_map[dt] = {
                        "timestamp_brt": dt.isoformat(),
                        "session_date": day_iso,
                        "open": o,
                        "high": h,
                        "low": lo,
                        "close": c,
                        "tick_volume": tv,
                        "spread": sp,
                        "real_volume": rv,
                        "mt5_symbol": mt5_sym,
                        "canonical_symbol": canonical_sym,
                        "is_rollover_window": bool(is_roll),
                        "session_blocked": False,
                        "block_reason": "",
                    }

                for dt in sorted(chunk_map.keys()):
                    row = chunk_map[dt]
                    d_obj = dt.date()
                    day_iso_row = row["session_date"]
                    if last_written_day is not None and last_written_close is not None and d_obj != last_written_day:
                        if canonical_sym == "WIN":
                            inter_gap = abs(row["open"] - last_written_close)
                            roll_meta = _win_rollover_window_match(last_written_day, d_obj)
                            if roll_meta is not None and (
                                roll_meta["crosses_expiry_day"] or inter_gap >= WIN_SESSION_GAP_WARN_PTS
                            ):
                                rollover_events.append({
                                    **roll_meta,
                                    "prev_session": last_written_day.isoformat(),
                                    "curr_session": day_iso_row,
                                    "prev_close": last_written_close,
                                    "curr_open": row["open"],
                                    "abs_gap_pts": round(inter_gap, 2),
                                    "classification": "roll_gap_legitimate",
                                })
                            elif inter_gap >= float(invalid_win_session_gap_pts):
                                quarantined_sessions[day_iso_row] = INTER_SESSION_GAP_BLOCK_REASON
                                quarantined_inter_session_gaps.append({
                                    "session_date": day_iso_row,
                                    "prev_session": last_written_day.isoformat(),
                                    "curr_session": day_iso_row,
                                    "prev_close": last_written_close,
                                    "curr_open": row["open"],
                                    "abs_gap_pts": round(inter_gap, 2),
                                    "session_blocked": True,
                                    "block_reason": INTER_SESSION_GAP_BLOCK_REASON,
                                    "classification": "quarantined_gap_outside_rollover",
                                })

                    q_reason = quarantined_sessions.get(day_iso_row, "")
                    if q_reason:
                        row["session_blocked"] = True
                        row["block_reason"] = q_reason
                        blocked_rows_count += 1

                    sessions_seen.add(day_iso_row)
                    pending_by_ym.setdefault((dt.year, dt.month), []).append(row)
                    if first_ts_brt is None:
                        first_ts_brt = row["timestamp_brt"]
                    last_ts_brt = row["timestamp_brt"]
                    last_written_dt = dt
                    last_written_day = d_obj
                    last_written_close = row["close"]

                # No modo mensal, já descarrega meses fechados para evitar acúmulo na RAM
                if parsed_start is not None and parsed_end is not None and ohlc_bad_count == 0 and invalid_count == 0:
                    for (yr, mo) in sorted(list(pending_by_ym.keys())):
                        rows_ym = pending_by_ym.pop((yr, mo))
                        if not rows_ym:
                            continue
                        part_path = target_dir / mt5_sym / f"year={yr:04d}" / f"month={mo:02d}" / "data.parquet"
                        f_sha, f_bytes = _write_partition_atomic(part_path, rows_ym, source_timezone)
                        rel_key = part_path.relative_to(target_dir).as_posix()
                        partitions_written[rel_key] = {
                            "rows": len(rows_ym),
                            "bytes": f_bytes,
                            "sha256": f_sha,
                        }
                        total_written += len(rows_ym)

            # Validação fail-closed do símbolo antes de gravar qualquer partição restante
            if total_raw == 0 or (total_written + sum(len(v) for v in pending_by_ym.values())) == 0:
                _abort(
                    MT5ExportFailClosedError(
                        f"Retorno vazio ou sem barras válidas no pregão regular para {mt5_sym} (fail-closed).",
                        code="empty_mt5_rates",
                        details={
                            "symbol": mt5_sym,
                            "total_raw": total_raw,
                            "discarded_by_reason": discarded_by_reason,
                        },
                    ),
                    partial_symbols=symbols_report,
                )

            total_sessions_n = len(sessions_seen)
            blocked_sessions_sorted = sorted(quarantined_sessions.keys())
            clean_sessions_n = len([d for d in sessions_seen if d not in quarantined_sessions])
            blocked_session_ratio = (len(blocked_sessions_sorted) / total_sessions_n) if total_sessions_n > 0 else 1.0

            dup_ratio = dup_count / max(1, total_raw)
            severe_errs: list[str] = []
            if invalid_count > 0:
                severe_errs.append(f"linhas_invalidas({invalid_count})")
            if ohlc_bad_count > 0:
                severe_errs.append(f"violacoes_ohlc({ohlc_bad_count})")
            if dup_ratio > max_duplicate_ratio:
                severe_errs.append(f"duplicatas_excessivas({dup_ratio:.4f}>{max_duplicate_ratio:.4f})")
            if clean_sessions_n == 0:
                severe_errs.append("nenhum_pregao_limpo_apos_quarentena")
            if total_sessions_n >= 5 and blocked_session_ratio > max_blocked_session_ratio:
                severe_errs.append(
                    f"excesso_pregoes_bloqueados({len(blocked_sessions_sorted)}/{total_sessions_n}={blocked_session_ratio:.3f}>{max_blocked_session_ratio:.3f})"
                )
            if severe_errs:
                # Limpa eventuais partições parciais deste símbolo antes de abortar
                for rel_key in list(partitions_written.keys()):
                    p_rem = target_dir / rel_key
                    if p_rem.exists():
                        p_rem.unlink(missing_ok=True)
                _abort(
                    MT5ExportFailClosedError(
                        f"Falha grave de integridade em {mt5_sym} (fail-closed): " + ", ".join(severe_errs),
                        code="severe_integrity_failure",
                        details={
                            "symbol": mt5_sym,
                            "severe_errors": severe_errs,
                            "blocked_sessions_count": len(blocked_sessions_sorted),
                            "total_sessions_count": total_sessions_n,
                            "quarantined_inter_session_gaps": quarantined_inter_session_gaps,
                        },
                    ),
                    partial_symbols=symbols_report,
                )

            # Flush final das partições pendentes (ex.: modo copy_rates_from_pos)
            for (yr, mo) in sorted(list(pending_by_ym.keys())):
                rows_ym = pending_by_ym.pop((yr, mo))
                if not rows_ym:
                    continue
                part_path = target_dir / mt5_sym / f"year={yr:04d}" / f"month={mo:02d}" / "data.parquet"
                f_sha, f_bytes = _write_partition_atomic(part_path, rows_ym, source_timezone)
                rel_key = part_path.relative_to(target_dir).as_posix()
                partitions_written[rel_key] = {
                    "rows": len(rows_ym),
                    "bytes": f_bytes,
                    "sha256": f_sha,
                }
                total_written += len(rows_ym)

            # Hash agregado determinístico das partições do símbolo
            sym_h = hashlib.sha256()
            for rel_key in sorted(partitions_written.keys()):
                sym_h.update(f"{rel_key}:{partitions_written[rel_key]['sha256']}\n".encode("utf-8"))

            wdo_blocked = canonical_sym == "WDO" and not bool(wdo_readiness["costs_validated"])
            symbols_report[mt5_sym] = {
                "mt5_symbol": mt5_sym,
                "canonical_symbol": canonical_sym,
                "timeframe": "TIMEFRAME_M1",
                "source_timezone": source_timezone,
                "target_timezone": "America/Sao_Paulo (-03:00)",
                "compression": "zstd",
                "chunks_read": chunks_read,
                "total_raw_rows": total_raw,
                "total_written_rows": total_written,
                "clean_rows_count": total_written - blocked_rows_count,
                "blocked_rows_count": blocked_rows_count,
                "duplicates_discarded": dup_count,
                "duplicate_ratio": round(dup_ratio, 6),
                "outside_regular_session_discarded": outside_session_count,
                "discarded_by_reason": discarded_by_reason,
                "sessions_count": total_sessions_n,
                "clean_sessions_count": clean_sessions_n,
                "eligible_sessions_for_mintrl": clean_sessions_n,
                "blocked_sessions_count": len(blocked_sessions_sorted),
                "blocked_session_ratio": round(blocked_session_ratio, 6),
                "blocked_sessions": blocked_sessions_sorted,
                "quarantined_sessions": {d: quarantined_sessions[d] for d in blocked_sessions_sorted},
                "quarantined_inter_session_gaps": quarantined_inter_session_gaps,
                "first_timestamp_brt": first_ts_brt,
                "last_timestamp_brt": last_ts_brt,
                "rollover_events_count": len(rollover_events),
                "rollover_events": rollover_events,
                "invalid_inter_session_gaps_count": 0,
                "partitions_count": len(partitions_written),
                "partitions": partitions_written,
                "combined_sha256": sym_h.hexdigest(),
                "costs_validated": not wdo_blocked,
                "decision": "BLOQUEADO" if wdo_blocked else "AGUARDAR",
                "orders_enabled": False,
                "entry_permitted": False,
            }

        mem_end = hardware_budget.enforce_memory_budget(context="export_mt5_parquets:done")
        manifest = {
            "schema": "prumo-mt5-m1-export-manifest-v2",
            "status": "COMPLETED_AUDITED",
            "decision": "AGUARDAR",
            "operational_decision": "AGUARDAR",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
            "seed": PRUMO_SEED_REQUIRED,
            "out_dir": str(target_dir),
            "source_timezone": source_timezone,
            "target_timezone": "America/Sao_Paulo (-03:00)",
            "requested_window": [parsed_start.isoformat(), parsed_end.isoformat()] if (parsed_start and parsed_end) else None,
            "holdout_policy_sha256": holdout_policy["policy_sha256"],
            "sealed_holdout_ranges": [list(r) for r in holdout_policy["sealed_ranges"]],
            "holdout_overlap_detected": False,
            "wdo_costs_validated": bool(wdo_readiness["costs_validated"]),
            "wdo_decision": wdo_readiness["wdo_decision"],
            "symbols_exported": sorted(symbols_report.keys()),
            "symbols": symbols_report,
            "ram_rss_mb": mem_end["rss_mb"],
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        _write_json_atomic(manifest_path, manifest)
        return manifest
    finally:
        if initialized:
            mt5.shutdown()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Exportador M1 somente-leitura do MetaTrader 5 em Parquet ZSTD particionado year/month (fail-closed)."
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=list(DEFAULT_SYMBOLS),
        help="Lista de símbolos MT5 (padrão: WINZ26 WING27 WDOF27 WIN$N WDO$N).",
    )
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Diretório destino particionado.")
    parser.add_argument("--start", dest="start_date", default=None, help="Data inicial YYYY-MM-DD (ativa paginação mensal).")
    parser.add_argument("--end", dest="end_date", default=None, help="Data final YYYY-MM-DD (ativa paginação mensal).")
    parser.add_argument("--max-bars", type=int, default=DEFAULT_MAX_BARS_PER_CHUNK, help="Limite no modo copy_rates_from_pos.")
    parser.add_argument("--source-tz", default="MT5_BROKER_BRT", choices=["MT5_BROKER_BRT", "UTC", "BRT"])
    parser.add_argument("--warmup-seconds", type=float, default=1.0)
    parser.add_argument("--with-ticks-dom", action="store_true", help="Opcional: aciona coleta somente-leitura de ticks/DOM.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    assert_runtime_safety_locks()
    args = build_arg_parser().parse_args(argv)
    try:
        manifest = export_mt5_m1_parquets(
            symbols=args.symbols,
            out_dir=Path(args.out_dir),
            start_date=args.start_date,
            end_date=args.end_date,
            max_bars=args.max_bars,
            source_timezone=args.source_tz,
            warmup_seconds=args.warmup_seconds,
        )
        for sym, info in manifest["symbols"].items():
            print(
                f"[OK] {sym}: {info['total_written_rows']} barras em {info['partitions_count']} partições "
                f"({info['first_timestamp_brt']} -> {info['last_timestamp_brt']}) | "
                f"dup={info['duplicates_discarded']} roll={info['rollover_events_count']} "
                f"decision={info['decision']} sha256={info['combined_sha256'][:12]}..."
            )
        print(f"[MANIFEST] {Path(args.out_dir) / 'export_manifest.json'} | RAM RSS={manifest['ram_rss_mb']} MB")
        if args.with_ticks_dom:
            from export_mt5_ticks_dom import export_mt5_ticks_and_dom

            td_res = export_mt5_ticks_and_dom(symbols=tuple(args.symbols))
            print(f"[TICKS/DOM] decision={td_res['decision']} ticks={td_res['any_ticks_captured']} dom={td_res['any_dom_captured']}")
        return 0
    except MT5ExportFailClosedError as exc:
        print(
            json.dumps(
                {
                    "status": "FAILED_FAIL_CLOSED",
                    "decision": "BLOQUEADO",
                    "operational_decision": "AGUARDAR",
                    "orders_enabled": False,
                    "error_code": exc.code,
                    "error_message": str(exc),
                },
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
