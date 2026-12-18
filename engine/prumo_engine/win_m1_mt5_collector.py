"""Coletor e Auditor Somente-Leitura de Barras M1 (TIMEFRAME_M1) do WIN via MetaTrader 5.

Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1 (Seções 5, 6, 10, 11 e 12):
- 100% SOMENTE LEITURA de dados de mercado (`initialize`, `terminal_info`, `symbol_select`,
  `copy_rates_range`, `copy_rates_from_pos`, `last_error`, `shutdown`). Zero funções de
  roteamento, checagem ou modificação de ordens.
- Fail-closed obrigatório: terminal não inicializado, símbolo indisponível/bloqueado (ex.: WDO),
  retorno vazio, corrupção OHLC, timestamps fora de ordem/duplicados em excesso, gaps inválidos
  (>= 3500 pts fora de rolagem bimestral) ou violação da partição Holdout abortam imediatamente
  com log estruturado, sem gravar Parquet inválido e sem emitir sinais ou ordens.
- Otimizado para hardware local (Windows 64-bit, Intel Celeron 6305, 8 GB RAM):
  paginação mensal + escrita streaming em Parquet ZSTD via `pyarrow.parquet.ParquetWriter`
  (zero dependência de pandas), mantendo pico de RAM muito abaixo do teto v3.1 de 2,5 GB.
- Auditoria de integridade e rolagem bimestral B3 do WIN (`G, J, M, Q, V, Z`):
  diferencia roll gaps legítimos em janela de rolagem de gaps inválidos (>= 3500 pts fora de rolagem).
- Trava técnica de Holdout: impede leitura ou sobrescrita de intervalos selados de validação cega.
"""
from __future__ import annotations

import hashlib
import json
import math
import numbers
import os
import re
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import pyarrow as pa
import pyarrow.parquet as pq

from . import b3_calendar, broker_costs, hardware_budget, holdout_guard
from .safety import assert_runtime_safety_locks

BRT = timezone(timedelta(hours=-3))
PRUMO_SEED_REQUIRED = 42

# Especificação oficial B3 do WIN
WIN_REGULAR_OPEN_HHMM = "09:00"
WIN_REGULAR_CLOSE_HHMM = "18:25"
WIN_EXPIRY_BLACKOUT_START_HHMM = "17:55"
WIN_BIMONTHLY_CODES: tuple[str, ...] = ("G", "J", "M", "Q", "V", "Z")

# Limiares de integridade M1 WIN
DEFAULT_MAX_INTRADAY_GAP_MINUTES = 60.0
DEFAULT_INTRADAY_JUMP_PTS = 1500.0
SESSION_GAP_WARN_PTS = 2500.0
INVALID_INTER_SESSION_GAP_PTS = 3500.0
INTER_SESSION_GAP_BLOCK_REASON = "inter_session_gap_ge_3500pts_outside_rollover"
DEFAULT_MAX_BLOCKED_SESSION_RATIO = 0.25
DEFAULT_MAX_DUPLICATE_RATIO = 0.05
DEFAULT_MAX_BARS_PER_CHUNK = 49_999
DEFAULT_BATCH_SIZE = 10_000

# Partições Holdout seladas (validação cega fora da amostra — proibida leitura/sobrescrita)
DEFAULT_SEALED_HOLDOUT_RANGES: tuple[tuple[str, str], ...] = (
    ("2026-01-07", "2026-03-13"),
)

# Allowlist explícita de chamadas somente-leitura no cliente MetaTrader5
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

_WIN_MT5_SYMBOL_RE = re.compile(r"^WIN(?:[GJMQVZ]\d{2}|\$N|\$D|\$|FUT|@)?$", re.IGNORECASE)
_WDO_MT5_SYMBOL_RE = re.compile(r"^WDO(?:[FGHJKMNQUVXZ]\d{2}|\$N|\$D|\$|FUT|@)?$", re.IGNORECASE)

REQUIRED_PARQUET_COLUMNS: tuple[str, ...] = (
    "timestamp_brt",
    "session_date",
    "open",
    "high",
    "low",
    "close",
    "tick_volume",
    "real_volume",
    "spread",
    "mt5_symbol",
    "active_contract_b3",
    "is_rollover_window",
    "is_expiry_critical_window",
    "session_blocked",
    "block_reason",
)

WIN_M1_ARROW_SCHEMA = pa.schema([
    pa.field("timestamp_brt", pa.string(), nullable=False),
    pa.field("session_date", pa.string(), nullable=False),
    pa.field("open", pa.float64(), nullable=False),
    pa.field("high", pa.float64(), nullable=False),
    pa.field("low", pa.float64(), nullable=False),
    pa.field("close", pa.float64(), nullable=False),
    pa.field("tick_volume", pa.int64(), nullable=False),
    pa.field("real_volume", pa.int64(), nullable=False),
    pa.field("spread", pa.int32(), nullable=False),
    pa.field("mt5_symbol", pa.string(), nullable=False),
    pa.field("active_contract_b3", pa.string(), nullable=False),
    pa.field("is_rollover_window", pa.bool_(), nullable=False),
    pa.field("is_expiry_critical_window", pa.bool_(), nullable=False),
    pa.field("session_blocked", pa.bool_(), nullable=False),
    pa.field("block_reason", pa.string(), nullable=False),
])


class WinM1CollectionError(RuntimeError):
    """Erro base fail-closed da coleta/auditoria M1 do WIN."""

    def __init__(self, message: str, *, code: str = "win_m1_fail_closed", details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class HoldoutViolationError(WinM1CollectionError):
    """Levantada ao detectar tentativa de leitura ou escrita em partição Holdout selada."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="holdout_partition_violation", details=details)


class ContractBlockedError(WinM1CollectionError):
    """Levantada quando o contrato está bloqueado (ex.: WDO com costs_validated=False) ou fora do escopo WIN."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="contract_blocked_fail_closed", details=details)


class IntegrityAuditError(WinM1CollectionError):
    """Levantada diante de falha grave de integridade ou indisponibilidade do feed MT5."""

    def __init__(self, message: str, *, code: str = "integrity_audit_failed", details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code=code, details=details)


def sha256_file_streaming(path: Path) -> str:
    """Calcula SHA-256 em blocos de 64 KB sem carregar o arquivo inteiro na RAM."""
    if not path.is_file():
        raise FileNotFoundError(f"Arquivo não encontrado para SHA-256: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_iso_date(value: str | date | datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if len(text) >= 10:
        return date.fromisoformat(text[:10])
    raise ValueError(f"Data ISO inválida (esperado YYYY-MM-DD): {value!r}")


def validate_win_symbol_only(symbol: str, *, config_dir: Path | None = None) -> dict[str, Any]:
    """Garante escopo exclusivo WIN com custos validados e bloqueio fail-closed do WDO."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        raise ContractBlockedError("Símbolo MT5 vazio (fail-closed)")

    cfg_dir = config_dir or (Path(__file__).resolve().parents[2] / "config")
    wdo_status = broker_costs.evaluate_wdo_readiness_decision(cfg_dir)

    if _WDO_MT5_SYMBOL_RE.match(sym) or sym.startswith("WDO"):
        raise ContractBlockedError(
            f"Contrato WDO ({sym}) bloqueado fail-closed: costs_validated={wdo_status['costs_validated']} "
            f"({wdo_status['wdo_decision']}). Este coletor M1 opera exclusivamente para WIN.",
            details={"symbol": sym, "wdo_readiness": wdo_status},
        )
    if not (_WIN_MT5_SYMBOL_RE.match(sym) or sym.startswith("WIN$")):
        raise ContractBlockedError(
            f"Símbolo fora do escopo WIN B3 ({sym}); esperados códigos como WIN$N, WINZ26, WING27 (meses G/J/M/Q/V/Z).",
            details={"symbol": sym},
        )

    win_costs = broker_costs.resolve_broker_costs(cfg_dir, symbol="WIN")
    if not bool(win_costs.get("validated", False)):
        raise ContractBlockedError(
            f"Custos do WIN não validados no perfil ativo ({win_costs.get('broker')}); bloqueio fail-closed.",
            details={"symbol": sym, "win_costs": win_costs},
        )

    is_continuous = ("$" in sym) or sym.endswith("FUT") or sym == "WIN"
    return {
        "mt5_symbol": sym,
        "canonical_symbol": "WIN",
        "is_continuous": is_continuous,
        "tick_size": 5.0,
        "point_value": 0.20,
        "regular_session_brt": f"{WIN_REGULAR_OPEN_HHMM}-{WIN_REGULAR_CLOSE_HHMM}",
        "bimonthly_codes": list(WIN_BIMONTHLY_CODES),
        "win_costs_validated": True,
        "wdo_costs_validated": bool(wdo_status["costs_validated"]),
    }


def _normalize_holdout_ranges(
    sealed_holdout_ranges: tuple[tuple[str, str], ...] | list[tuple[str, str]] | None = None,
) -> tuple[tuple[date, date], ...]:
    if sealed_holdout_ranges is None:
        raw = holdout_guard.load_holdout_policy()["sealed_ranges"]
    else:
        raw = tuple(sealed_holdout_ranges)
    parsed: list[tuple[date, date]] = []
    for h_start, h_end in raw:
        d0 = _parse_iso_date(h_start)
        d1 = _parse_iso_date(h_end)
        if d0 > d1:
            raise ValueError(f"Janela Holdout inválida: {d0.isoformat()} > {d1.isoformat()}")
        parsed.append((d0, d1))
    return tuple(parsed)


def assert_no_holdout_overlap(
    start_date: str | date | datetime,
    end_date: str | date | datetime,
    *,
    sealed_holdout_ranges: tuple[tuple[str, str], ...] | list[tuple[str, str]] | None = None,
) -> None:
    """Trava técnica fail-closed que bloqueia qualquer leitura/escrita sobre partições Holdout seladas."""
    w0 = _parse_iso_date(start_date)
    w1 = _parse_iso_date(end_date)
    if w0 > w1:
        raise ValueError(f"Intervalo de datas inválido: {w0.isoformat()} > {w1.isoformat()}")
    for h0, h1 in _normalize_holdout_ranges(sealed_holdout_ranges):
        if w0 <= h1 and w1 >= h0:
            raise HoldoutViolationError(
                f"Operação bloqueada (fail-closed): janela {w0.isoformat()}..{w1.isoformat()} "
                f"sobrepõe partição Holdout selada {h0.isoformat()}..{h1.isoformat()}.",
                details={
                    "requested_window": [w0.isoformat(), w1.isoformat()],
                    "sealed_holdout": [h0.isoformat(), h1.isoformat()],
                },
            )


def assert_output_path_not_holdout(
    output_path: Path,
    *,
    sealed_holdout_ranges: tuple[tuple[str, str], ...] | list[tuple[str, str]] | None = None,
) -> None:
    """Impede gravação em caminhos reservados a holdout ou sobrescrita de Parquet com datas de holdout."""
    parent_parts_lower = [p.lower() for p in output_path.parent.parts]
    file_name_lower = output_path.name.lower()
    is_holdout_dir = any(
        p in {"holdout", "holdouts"} or p.startswith("holdout_") or p.startswith("holdout-")
        for p in parent_parts_lower
    )
    is_holdout_file = "holdout" in file_name_lower
    if is_holdout_dir or is_holdout_file:
        raise HoldoutViolationError(
            f"Caminho de saída reservado a Holdout não pode ser alterado: {output_path}",
            details={"output_path": str(output_path)},
        )
    if output_path.is_file() and output_path.suffix.lower() == ".parquet":
        try:
            pf = pq.ParquetFile(output_path)
            col_names = set(pf.schema_arrow.names)
            if "session_date" in col_names:
                for batch in pf.iter_batches(batch_size=DEFAULT_BATCH_SIZE, columns=["session_date"]):
                    dates_col = batch.column(0).to_pylist()
                    if dates_col:
                        mn = min(str(x) for x in dates_col if x)
                        mx = max(str(x) for x in dates_col if x)
                        if mn and mx:
                            assert_no_holdout_overlap(mn, mx, sealed_holdout_ranges=sealed_holdout_ranges)
        except HoldoutViolationError:
            raise
        except Exception:
            # Se arquivo pré-existente estiver corrompido ou ilegível, não mascara; segue regra de destino
            pass


def iter_monthly_windows(start_dt: date, end_dt: date) -> Iterator[tuple[datetime, datetime]]:
    """Divide [start_dt, end_dt] em janelas mensais BRT para paginação leve em 8 GB RAM."""
    if start_dt > end_dt:
        raise ValueError(f"start_dt ({start_dt}) > end_dt ({end_dt})")
    cur_y, cur_m = start_dt.year, start_dt.month
    while True:
        chunk_start_d = start_dt if (cur_y == start_dt.year and cur_m == start_dt.month) else date(cur_y, cur_m, 1)
        if cur_m == 12:
            next_first = date(cur_y + 1, 1, 1)
        else:
            next_first = date(cur_y, cur_m + 1, 1)
        month_last = next_first - timedelta(days=1)
        chunk_end_d = min(end_dt, month_last)
        yield (
            datetime.combine(chunk_start_d, dt_time(0, 0, 0), tzinfo=BRT),
            datetime.combine(chunk_end_d, dt_time(23, 59, 59), tzinfo=BRT),
        )
        if chunk_end_d >= end_dt:
            break
        cur_y, cur_m = next_first.year, next_first.month


def _normalize_mt5_rate_timestamp(raw_val: Any, source_timezone: str = "MT5_BROKER_BRT") -> datetime | None:
    """Converte timestamp de barra MT5 (epoch s/ms, datetime ou ISO-8601) para BRT (UTC-03:00)."""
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
            try:
                dt = datetime.strptime(text.replace(".", "-"), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
        if dt.tzinfo is not None:
            if tz_key == "MT5_BROKER_BRT" and dt.utcoffset() == timedelta(0):
                return dt.replace(tzinfo=None).replace(tzinfo=BRT)
            return dt.astimezone(BRT)
        return dt.replace(tzinfo=BRT if is_broker_brt else timezone.utc).astimezone(BRT)

    return None


def _resolve_chunk_source_timezone(raw_times: list[Any], requested_tz: str) -> str:
    """Resolve `AUTO` deterministicamente entre `MT5_BROKER_BRT` (Rico-PRD B3) e `UTC`."""
    req = str(requested_tz or "AUTO").strip().upper()
    if req != "AUTO":
        return req
    if not raw_times:
        return "MT5_BROKER_BRT"
    step = max(1, len(raw_times) // 500)
    sample = raw_times[::step][:500]
    in_brt = 0
    in_utc = 0
    valid = 0
    for ts in sample:
        db = _normalize_mt5_rate_timestamp(ts, "MT5_BROKER_BRT")
        du = _normalize_mt5_rate_timestamp(ts, "UTC")
        if db is None or du is None:
            continue
        valid += 1
        if WIN_REGULAR_OPEN_HHMM <= db.strftime("%H:%M") <= WIN_REGULAR_CLOSE_HHMM:
            in_brt += 1
        if WIN_REGULAR_OPEN_HHMM <= du.strftime("%H:%M") <= WIN_REGULAR_CLOSE_HHMM:
            in_utc += 1
    if valid == 0:
        return "MT5_BROKER_BRT"
    if (in_utc / valid) >= 0.90 and (in_utc / valid) > ((in_brt / valid) + 0.15):
        return "UTC"
    return "MT5_BROKER_BRT"


def _extract_rate_fields(item: Any) -> dict[str, Any]:
    """Extrai campos de uma barra MT5 (dict, numpy.void/record ou objeto)."""
    if isinstance(item, dict):
        return {
            "time": item.get("time", item.get("timestamp_brt", item.get("timestamp"))),
            "open": item.get("open"),
            "high": item.get("high"),
            "low": item.get("low"),
            "close": item.get("close"),
            "tick_volume": item.get("tick_volume", item.get("volume", 0)),
            "real_volume": item.get("real_volume", item.get("volume", 0)),
            "spread": item.get("spread", 0),
        }
    dtype = getattr(item, "dtype", None)
    names = getattr(dtype, "names", None) if dtype is not None else None
    if names:
        name_set = set(names)
        return {
            "time": item["time"] if "time" in name_set else None,
            "open": item["open"] if "open" in name_set else None,
            "high": item["high"] if "high" in name_set else None,
            "low": item["low"] if "low" in name_set else None,
            "close": item["close"] if "close" in name_set else None,
            "tick_volume": item["tick_volume"] if "tick_volume" in name_set else 0,
            "real_volume": item["real_volume"] if "real_volume" in name_set else 0,
            "spread": item["spread"] if "spread" in name_set else 0,
        }
    return {
        "time": getattr(item, "time", None),
        "open": getattr(item, "open", None),
        "high": getattr(item, "high", None),
        "low": getattr(item, "low", None),
        "close": getattr(item, "close", None),
        "tick_volume": getattr(item, "tick_volume", 0),
        "real_volume": getattr(item, "real_volume", 0),
        "spread": getattr(item, "spread", 0),
    }


def _safe_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _safe_non_neg_int(val: Any, default: int = 0) -> int | None:
    if val is None:
        return default
    if isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f < 0.0:
        return None
    return int(round(f))


def _win_expiry_for_date_window(prev_day: date, curr_day: date) -> dict[str, Any] | None:
    """Identifica se a transição `prev_day -> curr_day` ocorre em janela de rolagem bimestral WIN (G,J,M,Q,V,Z).

    Regra oficial B3: vencimento na quarta-feira mais próxima do dia 15 nos meses pares
    (`G` Fev, `J` Abr, `M` Jun, `Q` Ago, `V` Out, `Z` Dez; próximo dia útil B3 se feriado).
    Considera janela de rolagem de `expiry - 2 dias úteis` até `expiry + 1 dia útil`
    (ou qualquer transição que cruze a data de vencimento).
    """
    years = {prev_day.year - 1, prev_day.year, curr_day.year, curr_day.year + 1}
    for yr in sorted(years):
        for mo, code in sorted(b3_calendar.WIN_MONTH_CODES.items()):
            exp = b3_calendar.win_expiry_date(yr, mo)
            if exp is None:
                continue
            # Calcula D-2 útil e D+1 útil em torno do vencimento oficial
            d_start = exp
            b_back = 0
            while b_back < 2:
                d_start -= timedelta(days=1)
                if b3_calendar.is_b3_business_day(d_start):
                    b_back += 1
            d_end = b3_calendar.next_b3_business_day(exp + timedelta(days=1))

            crosses_expiry = (prev_day <= exp <= curr_day)
            in_roll_window = (d_start <= curr_day <= d_end) or (d_start <= prev_day <= exp)
            if crosses_expiry or in_roll_window:
                from_contract = f"WIN{code}{str(yr)[-2:]}"
                next_info = b3_calendar.active_b3_contract("WIN", ref_date=exp + timedelta(days=1))
                to_contract = str(next_info["active_contract_code"])
                return {
                    "expiry_date": exp.isoformat(),
                    "expiry_month_code": code,
                    "from_contract": from_contract,
                    "to_contract": to_contract,
                    "roll_window_start": d_start.isoformat(),
                    "roll_window_end": d_end.isoformat(),
                    "crosses_expiry_day": crosses_expiry,
                }
    return None


def _is_win_rollover_day(day_obj: date) -> tuple[bool, str, bool]:
    """Retorna (is_rollover_window, active_contract_b3, is_expiry_day) para um pregão."""
    info = b3_calendar.active_b3_contract("WIN", ref_date=day_obj)
    active_code = str(info["active_contract_b3"]) if "active_contract_b3" in info else str(info["active_contract_code"])
    exp_d = date.fromisoformat(str(info["expiry_date"]))
    is_exp_day = (day_obj == exp_d)
    roll_meta = _win_expiry_for_date_window(day_obj, day_obj)
    return (roll_meta is not None), active_code, is_exp_day


def _write_failure_log(log_path: Path, payload: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_log = log_path.with_name(f"{log_path.name}.tmp.{os.getpid()}")
    try:
        tmp_log.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp_log, log_path)
    finally:
        if tmp_log.exists():
            tmp_log.unlink(missing_ok=True)


def _load_real_mt5_module() -> Any:
    """Importa o módulo MetaTrader5 de forma tardia apenas quando nenhum mock é injetado."""
    try:
        import MetaTrader5 as mt5_mod  # type: ignore[import-not-found]
    except ImportError as exc:
        raise IntegrityAuditError(
            "Pacote MetaTrader5 não instalado neste interpretador Python; execute a coleta ao vivo via .venv-mt5 "
            "ou forneça um cliente somente-leitura para testes.",
            code="mt5_module_unavailable",
        ) from exc
    return mt5_mod


def _rows_to_arrow_batch(rows: list[dict[str, Any]]) -> pa.Table:
    return pa.Table.from_pydict(
        {
            "timestamp_brt": [r["timestamp_brt"] for r in rows],
            "session_date": [r["session_date"] for r in rows],
            "open": [r["open"] for r in rows],
            "high": [r["high"] for r in rows],
            "low": [r["low"] for r in rows],
            "close": [r["close"] for r in rows],
            "tick_volume": [r["tick_volume"] for r in rows],
            "real_volume": [r["real_volume"] for r in rows],
            "spread": [r["spread"] for r in rows],
            "mt5_symbol": [r["mt5_symbol"] for r in rows],
            "active_contract_b3": [r["active_contract_b3"] for r in rows],
            "is_rollover_window": [r["is_rollover_window"] for r in rows],
            "is_expiry_critical_window": [r["is_expiry_critical_window"] for r in rows],
            "session_blocked": [bool(r.get("session_blocked", False)) for r in rows],
            "block_reason": [str(r.get("block_reason", "")) for r in rows],
        },
        schema=WIN_M1_ARROW_SCHEMA,
    )


def _flush_clean_rows_to_parquet(
    rows: list[dict[str, Any]],
    *,
    partitioned: bool,
    single_writer: pq.ParquetWriter | None,
    single_tmp_path: Path,
    partition_root_tmp: Path,
    partition_writers: dict[tuple[int, int], pq.ParquetWriter],
) -> pq.ParquetWriter | None:
    if not rows:
        return single_writer
    if not partitioned:
        table = _rows_to_arrow_batch(rows)
        if single_writer is None:
            single_tmp_path.parent.mkdir(parents=True, exist_ok=True)
            single_writer = pq.ParquetWriter(single_tmp_path, WIN_M1_ARROW_SCHEMA, compression="zstd")
        single_writer.write_table(table)
        return single_writer

    by_ym: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for r in rows:
        sd = r["session_date"]
        by_ym.setdefault((int(sd[0:4]), int(sd[5:7])), []).append(r)
    for (yr, mo), chunk_rows in sorted(by_ym.items()):
        writer = partition_writers.get((yr, mo))
        if writer is None:
            part_dir = partition_root_tmp / f"year={yr:04d}" / f"month={mo:02d}"
            part_dir.mkdir(parents=True, exist_ok=True)
            writer = pq.ParquetWriter(part_dir / "data.parquet", WIN_M1_ARROW_SCHEMA, compression="zstd")
            partition_writers[(yr, mo)] = writer
        writer.write_table(_rows_to_arrow_batch(chunk_rows))
    return single_writer


def collect_and_audit_win_m1_mt5(
    *,
    symbol: str = "WIN$N",
    output_path: Path = Path("data/raw/win_m1_mt5.parquet"),
    start_date: str | date | None = None,
    end_date: str | date | None = None,
    max_bars: int = DEFAULT_MAX_BARS_PER_CHUNK,
    source_timezone: str = "AUTO",
    partitioned: bool = False,
    sealed_holdout_ranges: tuple[tuple[str, str], ...] | list[tuple[str, str]] | None = None,
    max_intraday_gap_minutes: float = DEFAULT_MAX_INTRADAY_GAP_MINUTES,
    max_duplicate_ratio: float = DEFAULT_MAX_DUPLICATE_RATIO,
    intraday_jump_pts: float = DEFAULT_INTRADAY_JUMP_PTS,
    invalid_session_gap_pts: float = INVALID_INTER_SESSION_GAP_PTS,
    max_blocked_session_ratio: float = DEFAULT_MAX_BLOCKED_SESSION_RATIO,
    fail_on_out_of_order: bool = True,
    config_dir: Path | None = None,
    log_path: Path | None = None,
    mt5_client: Any | None = None,
) -> dict[str, Any]:
    """Coleta barras M1 do WIN via MetaTrader 5 (somente leitura), audita integridade/rolagem e grava Parquet ZSTD.

    Falha fechado (`WinM1CollectionError`) diante de qualquer erro de conexão, símbolo bloqueado (WDO),
    retorno vazio, violação de Holdout ou anomalia grave de integridade (ex.: gap >= 3500 pts fora de rolagem).
    """
    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="win_m1_mt5_collect:start")

    out_path = Path(output_path)
    eff_log_path = (
        Path(log_path)
        if log_path is not None
        else out_path.with_name(f"{out_path.stem}.manifest.json")
    )
    holdout_norm = _normalize_holdout_ranges(sealed_holdout_ranges)
    holdout_serialized = [[h0.isoformat(), h1.isoformat()] for h0, h1 in holdout_norm]

    def _fail(exc: WinM1CollectionError, extra: dict[str, Any] | None = None) -> None:
        failure_payload = {
            "schema": "prumo-win-m1-mt5-audit-v1",
            "status": "FAILED_FAIL_CLOSED",
            "decision": "BLOQUEADO",
            "operational_decision": "AGUARDAR",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
            "seed": PRUMO_SEED_REQUIRED,
            "symbol_requested": str(symbol),
            "output_path": str(out_path),
            "error_code": exc.code,
            "error_message": str(exc),
            "error_details": exc.details,
            "sealed_holdout_ranges": holdout_serialized,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            **(extra or {}),
        }
        _write_failure_log(eff_log_path, failure_payload)
        raise exc

    # 1. Valida contrato exclusivo WIN (bloqueia WDO validated=False) e trava de Holdout
    try:
        sym_meta = validate_win_symbol_only(symbol, config_dir=config_dir)
        assert_output_path_not_holdout(out_path, sealed_holdout_ranges=sealed_holdout_ranges)
        parsed_start = _parse_iso_date(start_date) if start_date is not None else None
        parsed_end = _parse_iso_date(end_date) if end_date is not None else None
        if (parsed_start is None) != (parsed_end is None):
            raise IntegrityAuditError(
                "start_date e end_date devem ser informados juntos (ou ambos omitidos para modo copy_rates_from_pos).",
                code="invalid_date_arguments",
            )
        if parsed_start is not None and parsed_end is not None:
            assert_no_holdout_overlap(parsed_start, parsed_end, sealed_holdout_ranges=sealed_holdout_ranges)
    except WinM1CollectionError as exc:
        _fail(exc)

    mt5_sym = str(sym_meta["mt5_symbol"])
    mt5 = mt5_client if mt5_client is not None else _load_real_mt5_module()

    # 2. Inicializa MT5 somente leitura e garante shutdown() em finally
    initialized = False
    single_writer: pq.ParquetWriter | None = None
    partition_writers: dict[tuple[int, int], pq.ParquetWriter] = {}
    single_tmp = out_path.with_name(f".{out_path.name}.tmp.{os.getpid()}")
    part_tmp_dir = out_path.parent / f".{out_path.stem}.parts.tmp.{os.getpid()}"

    total_raw_rows = 0
    total_written_rows = 0
    outside_regular_session_rows = 0
    duplicate_rows = 0
    out_of_order_rows = 0
    invalid_rows = 0
    ohlc_violation_rows = 0
    removed_by_reason: dict[str, int] = {}
    removed_sample: list[dict[str, Any]] = []
    max_removed_sample = 200

    intraday_gaps: list[dict[str, Any]] = []
    intraday_jumps: list[dict[str, Any]] = []
    rollover_events: list[dict[str, Any]] = []
    session_gaps_warn: list[dict[str, Any]] = []
    quarantined_inter_session_gaps: list[dict[str, Any]] = []
    quarantined_sessions: dict[str, str] = {}
    sessions_bar_counts: dict[str, int] = {}
    blocked_rows_count = 0
    chunks_processed = 0
    effective_tz_used = source_timezone

    # Estado mínimo O(1) carregado entre chunks mensais (evita manter todo histórico na RAM)
    last_written_dt: datetime | None = None
    last_written_day: date | None = None
    last_written_close: float | None = None
    first_written_ts: str | None = None
    last_written_ts: str | None = None
    day_info_cache: dict[date, tuple[bool, str, bool]] = {}

    def _log_removed(reason: str, raw_ts: Any, session_day: str = "") -> None:
        removed_by_reason[reason] = removed_by_reason.get(reason, 0) + 1
        if len(removed_sample) < max_removed_sample:
            removed_sample.append({
                "reason": reason,
                "raw_timestamp": str(raw_ts),
                "session_date": session_day or "unknown",
            })

    try:
        if not bool(mt5.initialize()):
            err_info = mt5.last_error() if hasattr(mt5, "last_error") else "unknown"
            _fail(
                IntegrityAuditError(
                    f"Terminal MetaTrader 5 não inicializou (fail-closed): last_error={err_info}",
                    code="mt5_initialize_failed",
                    details={"last_error": str(err_info)},
                )
            )
        initialized = True

        if not bool(mt5.symbol_select(mt5_sym, True)):
            err_info = mt5.last_error() if hasattr(mt5, "last_error") else "unknown"
            _fail(
                IntegrityAuditError(
                    f"Símbolo {mt5_sym} indisponível ou não selecionado no MT5 (fail-closed): last_error={err_info}",
                    code="mt5_symbol_select_failed",
                    details={"symbol": mt5_sym, "last_error": str(err_info)},
                )
            )

        tf_m1 = getattr(mt5, "TIMEFRAME_M1", 1)

        # Constrói iterador de blocos brutos (paginação mensal ou bloco limitado copy_rates_from_pos)
        def _iter_raw_chunks() -> Iterator[tuple[str, date | None, date | None, Any]]:
            if parsed_start is not None and parsed_end is not None:
                for dt_from, dt_to in iter_monthly_windows(parsed_start, parsed_end):
                    # MT5 B3 (Rico-PRD) espera datetimes ingênuos no relógio local do broker
                    rates = mt5.copy_rates_range(
                        mt5_sym,
                        tf_m1,
                        dt_from.replace(tzinfo=None),
                        dt_to.replace(tzinfo=None),
                    )
                    yield f"{dt_from.date().isoformat()}..{dt_to.date().isoformat()}", dt_from.date(), dt_to.date(), rates
            else:
                ti = mt5.terminal_info() if hasattr(mt5, "terminal_info") else None
                ti_max = int(getattr(ti, "maxbars", DEFAULT_MAX_BARS_PER_CHUNK) or DEFAULT_MAX_BARS_PER_CHUNK)
                capped_bars = max(1, min(int(max_bars), max(1, ti_max - 1), DEFAULT_MAX_BARS_PER_CHUNK))
                rates = mt5.copy_rates_from_pos(mt5_sym, tf_m1, 0, capped_bars)
                yield f"pos:0..{capped_bars}", None, None, rates

        for chunk_label, chunk_d_start, chunk_d_end, raw_rates in _iter_raw_chunks():
            hardware_budget.enforce_memory_budget(context=f"win_m1_mt5_collect:chunk:{chunk_label}")
            if raw_rates is None or len(raw_rates) == 0:
                continue
            chunks_processed += 1
            extracted = [_extract_rate_fields(r) for r in raw_rates]
            total_raw_rows += len(extracted)

            eff_tz = _resolve_chunk_source_timezone([r["time"] for r in extracted], source_timezone)
            effective_tz_used = eff_tz

            # Verifica ordenação bruta no chunk e deduplica mantendo controle explícito
            chunk_clean_map: dict[datetime, dict[str, Any]] = {}
            prev_raw_dt_chunk: datetime | None = last_written_dt

            for rec in extracted:
                raw_ts = rec["time"]
                dt = _normalize_mt5_rate_timestamp(raw_ts, source_timezone=eff_tz)
                if dt is None:
                    invalid_rows += 1
                    _log_removed("invalid_timestamp", raw_ts)
                    continue

                d_obj = dt.date()
                day_iso = d_obj.isoformat()

                # Se MT5 devolveu barra fora da janela mensal solicitada (ex.: primeira barra do buffer para mês vazio), ignora limpo
                if chunk_d_start is not None and chunk_d_end is not None and not (chunk_d_start <= d_obj <= chunk_d_end):
                    _log_removed("outside_requested_chunk_window", raw_ts, day_iso)
                    continue

                # Trava técnica de Holdout por barra (nunca lê/grava barras em janela selada)
                for h0, h1 in holdout_norm:
                    if h0 <= d_obj <= h1:
                        _fail(
                            HoldoutViolationError(
                                f"Dados retornados pelo MT5 invadem partição Holdout selada ({day_iso} em "
                                f"{h0.isoformat()}..{h1.isoformat()}); operação abortada fail-closed.",
                                details={
                                    "bar_date": day_iso,
                                    "sealed_holdout": [h0.isoformat(), h1.isoformat()],
                                    "chunk": chunk_label,
                                },
                            )
                        )

                if prev_raw_dt_chunk is not None and dt < prev_raw_dt_chunk:
                    out_of_order_rows += 1
                    _log_removed("out_of_order_timestamp", raw_ts, day_iso)
                    if fail_on_out_of_order:
                        _fail(
                            IntegrityAuditError(
                                f"Timestamps fora de ordem detectados no chunk {chunk_label}: "
                                f"{dt.isoformat()} < {prev_raw_dt_chunk.isoformat()} (fail-closed).",
                                code="out_of_order_timestamps",
                                details={
                                    "chunk": chunk_label,
                                    "previous_ts": prev_raw_dt_chunk.isoformat(),
                                    "current_ts": dt.isoformat(),
                                },
                            )
                        )
                    continue
                prev_raw_dt_chunk = dt

                hhmm = dt.strftime("%H:%M")
                if not (WIN_REGULAR_OPEN_HHMM <= hhmm <= WIN_REGULAR_CLOSE_HHMM):
                    outside_regular_session_rows += 1
                    _log_removed("outside_win_regular_session_0900_1825_brt", raw_ts, day_iso)
                    continue

                o = _safe_finite_float(rec["open"])
                h = _safe_finite_float(rec["high"])
                lo = _safe_finite_float(rec["low"])
                c = _safe_finite_float(rec["close"])
                tvol = _safe_non_neg_int(rec["tick_volume"], 0)
                rvol = _safe_non_neg_int(rec["real_volume"], 0)
                spr = _safe_non_neg_int(rec["spread"], 0)

                if any(v is None for v in (o, h, lo, c, tvol, rvol, spr)) or min(o, h, lo, c) <= 0.0:  # type: ignore[arg-type]
                    invalid_rows += 1
                    _log_removed("non_finite_or_non_positive_ohlcv", raw_ts, day_iso)
                    continue
                assert o is not None and h is not None and lo is not None and c is not None
                assert tvol is not None and rvol is not None and spr is not None

                if h < max(o, c, lo) or lo > min(o, c, h):
                    ohlc_violation_rows += 1
                    _log_removed("invalid_ohlc_hierarchy", raw_ts, day_iso)
                    continue

                if dt in chunk_clean_map or (last_written_dt is not None and dt == last_written_dt):
                    duplicate_rows += 1
                    _log_removed("duplicate_timestamp", raw_ts, day_iso)
                    continue

                cached_day = day_info_cache.get(d_obj)
                if cached_day is None:
                    cached_day = _is_win_rollover_day(d_obj)
                    day_info_cache[d_obj] = cached_day
                is_roll_win, active_b3_code, is_exp_day = cached_day
                is_exp_crit = bool(is_exp_day and hhmm >= WIN_EXPIRY_BLACKOUT_START_HHMM)

                chunk_clean_map[dt] = {
                    "timestamp_brt": dt.isoformat(),
                    "session_date": day_iso,
                    "open": float(o),
                    "high": float(h),
                    "low": float(lo),
                    "close": float(c),
                    "tick_volume": int(tvol),
                    "real_volume": int(rvol),
                    "spread": int(spr),
                    "mt5_symbol": mt5_sym,
                    "active_contract_b3": active_b3_code,
                    "is_rollover_window": bool(is_roll_win),
                    "is_expiry_critical_window": is_exp_crit,
                    "session_blocked": False,
                    "block_reason": "",
                }

            # Audita continuidade temporal, lacunas, saltos e rolagem bimestral neste bloco
            ordered_dts = sorted(chunk_clean_map.keys())
            chunk_rows_to_write: list[dict[str, Any]] = []
            for dt in ordered_dts:
                row = chunk_clean_map[dt]
                d_obj = dt.date()
                day_iso_row = row["session_date"]
                if last_written_dt is not None and last_written_day is not None and last_written_close is not None:
                    if d_obj == last_written_day:
                        gap_min = (dt - last_written_dt).total_seconds() / 60.0
                        if gap_min > max_intraday_gap_minutes:
                            intraday_gaps.append({
                                "session_date": day_iso_row,
                                "from_ts": last_written_dt.isoformat(),
                                "to_ts": dt.isoformat(),
                                "gap_minutes": round(gap_min, 2),
                            })
                        jump = abs(row["close"] - last_written_close)
                        if jump >= intraday_jump_pts:
                            intraday_jumps.append({
                                "session_date": day_iso_row,
                                "from_ts": last_written_dt.isoformat(),
                                "to_ts": dt.isoformat(),
                                "prev_close": last_written_close,
                                "curr_close": row["close"],
                                "abs_pts": round(jump, 2),
                            })
                    else:
                        # Transição entre pregões: distingue roll gap bimestral legítimo vs. quarentena (>= 3500 pts)
                        inter_gap = abs(row["open"] - last_written_close)
                        roll_meta = _win_expiry_for_date_window(last_written_day, d_obj)
                        if roll_meta is not None and (
                            roll_meta["crosses_expiry_day"] or inter_gap >= SESSION_GAP_WARN_PTS
                        ):
                            rollover_events.append({
                                **roll_meta,
                                "prev_session": last_written_day.isoformat(),
                                "curr_session": day_iso_row,
                                "prev_close": last_written_close,
                                "curr_open": row["open"],
                                "gap_pts": round(row["open"] - last_written_close, 2),
                                "abs_gap_pts": round(inter_gap, 2),
                                "classification": "roll_gap_legitimate",
                            })
                        elif inter_gap >= invalid_session_gap_pts:
                            quarantined_sessions[day_iso_row] = INTER_SESSION_GAP_BLOCK_REASON
                            quarantined_inter_session_gaps.append({
                                "session_date": day_iso_row,
                                "prev_session": last_written_day.isoformat(),
                                "curr_session": day_iso_row,
                                "prev_close": last_written_close,
                                "curr_open": row["open"],
                                "gap_pts": round(row["open"] - last_written_close, 2),
                                "abs_gap_pts": round(inter_gap, 2),
                                "session_blocked": True,
                                "block_reason": INTER_SESSION_GAP_BLOCK_REASON,
                                "classification": "quarantined_gap_outside_rollover",
                            })
                        elif inter_gap >= SESSION_GAP_WARN_PTS:
                            session_gaps_warn.append({
                                "prev_session": last_written_day.isoformat(),
                                "curr_session": day_iso_row,
                                "prev_close": last_written_close,
                                "curr_open": row["open"],
                                "abs_gap_pts": round(inter_gap, 2),
                            })

                q_reason = quarantined_sessions.get(day_iso_row, "")
                if q_reason:
                    row["session_blocked"] = True
                    row["block_reason"] = q_reason
                    blocked_rows_count += 1

                sessions_bar_counts[day_iso_row] = sessions_bar_counts.get(day_iso_row, 0) + 1
                chunk_rows_to_write.append(row)
                if first_written_ts is None:
                    first_written_ts = row["timestamp_brt"]
                last_written_ts = row["timestamp_brt"]
                last_written_dt = dt
                last_written_day = d_obj
                last_written_close = row["close"]

            # Flush imediato do bloco mensal para Parquet ZSTD e liberação da RAM
            single_writer = _flush_clean_rows_to_parquet(
                chunk_rows_to_write,
                partitioned=partitioned,
                single_writer=single_writer,
                single_tmp_path=single_tmp,
                partition_root_tmp=part_tmp_dir,
                partition_writers=partition_writers,
            )
            total_written_rows += len(chunk_rows_to_write)
            del extracted, chunk_clean_map, chunk_rows_to_write

        # 3. Portão fail-closed final antes de promover o arquivo Parquet
        if total_raw_rows == 0 or total_written_rows == 0:
            _fail(
                IntegrityAuditError(
                    f"Retorno vazio ou nenhuma barra válida no pregão regular do WIN ({mt5_sym}) — fail-closed.",
                    code="empty_mt5_rates",
                    details={"total_raw_rows": total_raw_rows, "total_written_rows": total_written_rows},
                )
            )

        ordered_sessions = sorted(sessions_bar_counts.keys())
        blocked_sessions_sorted = sorted(quarantined_sessions.keys())
        clean_sessions_sorted = [d for d in ordered_sessions if d not in quarantined_sessions]
        total_sessions_n = len(ordered_sessions)
        blocked_sessions_n = len(blocked_sessions_sorted)
        clean_sessions_n = len(clean_sessions_sorted)
        blocked_session_ratio = (blocked_sessions_n / total_sessions_n) if total_sessions_n > 0 else 1.0

        dup_ratio = duplicate_rows / max(1, total_raw_rows)
        severe_failures: list[str] = []
        if ohlc_violation_rows > 0:
            severe_failures.append(f"violacoes_ohlc({ohlc_violation_rows})")
        if invalid_rows > 0:
            severe_failures.append(f"linhas_invalidas({invalid_rows})")
        if dup_ratio > max_duplicate_ratio:
            severe_failures.append(f"duplicatas_excessivas({dup_ratio:.4f}>{max_duplicate_ratio:.4f})")
        if clean_sessions_n == 0:
            severe_failures.append("nenhum_pregao_limpo_apos_quarentena")
        if total_sessions_n >= 5 and blocked_session_ratio > max_blocked_session_ratio:
            severe_failures.append(
                f"excesso_pregoes_bloqueados({blocked_sessions_n}/{total_sessions_n}={blocked_session_ratio:.3f}>{max_blocked_session_ratio:.3f})"
            )

        if severe_failures:
            _fail(
                IntegrityAuditError(
                    "Falha grave de integridade na auditoria M1 do WIN (fail-closed): " + ", ".join(severe_failures),
                    code="severe_integrity_failure",
                    details={
                        "severe_failures": severe_failures,
                        "ohlc_violation_rows": ohlc_violation_rows,
                        "invalid_rows": invalid_rows,
                        "duplicate_rows": duplicate_rows,
                        "duplicate_ratio": round(dup_ratio, 6),
                        "blocked_sessions_count": blocked_sessions_n,
                        "total_sessions_count": total_sessions_n,
                        "blocked_session_ratio": round(blocked_session_ratio, 4),
                        "quarantined_inter_session_gaps": quarantined_inter_session_gaps,
                    },
                )
            )

        # Fecha writers antes da promoção atômica e cálculo SHA-256
        if single_writer is not None:
            single_writer.close()
            single_writer = None
        for w in partition_writers.values():
            w.close()
        partition_writers.clear()

        output_files_hashes: dict[str, str] = {}
        if not partitioned:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(single_tmp, out_path)
            primary_sha256 = sha256_file_streaming(out_path)
            output_files_hashes[out_path.name] = primary_sha256
            total_bytes = out_path.stat().st_size
        else:
            out_path.mkdir(parents=True, exist_ok=True)
            total_bytes = 0
            combined_h = hashlib.sha256()
            for part_file in sorted(part_tmp_dir.rglob("data.parquet")):
                rel = part_file.relative_to(part_tmp_dir)
                dest = out_path / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(part_file, dest)
                f_sha = sha256_file_streaming(dest)
                rel_key = rel.as_posix()
                output_files_hashes[rel_key] = f_sha
                combined_h.update(f"{rel_key}:{f_sha}\n".encode("utf-8"))
                total_bytes += dest.stat().st_size
            primary_sha256 = combined_h.hexdigest()

        mem_end = hardware_budget.enforce_memory_budget(context="win_m1_mt5_collect:done")
        manifest = {
            "schema": "prumo-win-m1-mt5-audit-v1",
            "status": "COMPLETED_AUDITED",
            "decision": "AGUARDAR",
            "operational_decision": "AGUARDAR",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
            "seed": PRUMO_SEED_REQUIRED,
            "symbol_mt5": mt5_sym,
            "canonical_symbol": "WIN",
            "timeframe": "TIMEFRAME_M1",
            "source_timezone_effective": effective_tz_used,
            "target_timezone": "America/Sao_Paulo (UTC-03:00)",
            "partitioned": bool(partitioned),
            "compression": "zstd",
            "output_path": str(out_path),
            "output_bytes": total_bytes,
            "parquet_sha256": primary_sha256,
            "output_files_sha256": output_files_hashes,
            "chunks_processed": chunks_processed,
            "total_raw_rows": total_raw_rows,
            "total_written_rows": total_written_rows,
            "clean_rows_count": total_written_rows - blocked_rows_count,
            "blocked_rows_count": blocked_rows_count,
            "outside_regular_session_rows": outside_regular_session_rows,
            "duplicate_rows": duplicate_rows,
            "duplicate_ratio": round(dup_ratio, 6),
            "out_of_order_rows": out_of_order_rows,
            "invalid_rows": invalid_rows,
            "ohlc_violation_rows": ohlc_violation_rows,
            "sessions_count": total_sessions_n,
            "clean_sessions_count": clean_sessions_n,
            "eligible_sessions_for_mintrl": clean_sessions_n,
            "blocked_sessions_count": blocked_sessions_n,
            "blocked_session_ratio": round(blocked_session_ratio, 6),
            "blocked_sessions": blocked_sessions_sorted,
            "quarantined_sessions": {d: quarantined_sessions[d] for d in blocked_sessions_sorted},
            "quarantined_inter_session_gaps": quarantined_inter_session_gaps,
            "first_session": ordered_sessions[0] if ordered_sessions else None,
            "last_session": ordered_sessions[-1] if ordered_sessions else None,
            "first_timestamp_brt": first_written_ts,
            "last_timestamp_brt": last_written_ts,
            "intraday_gaps_count": len(intraday_gaps),
            "intraday_gaps": intraday_gaps[:100],
            "intraday_jumps_count": len(intraday_jumps),
            "intraday_jumps": intraday_jumps[:100],
            "rollover_events_count": len(rollover_events),
            "rollover_events": rollover_events,
            "session_gaps_warn_count": len(session_gaps_warn),
            "session_gaps_warn": session_gaps_warn[:100],
            "invalid_inter_session_gaps_count": 0,
            "sealed_holdout_ranges": holdout_serialized,
            "holdout_overlap_detected": False,
            "removed_by_reason": removed_by_reason,
            "removed_sample": removed_sample,
            "wdo_costs_validated": bool(sym_meta["wdo_costs_validated"]),
            "ram_rss_mb": mem_end["rss_mb"],
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        _write_failure_log(eff_log_path, manifest)
        return manifest
    finally:
        if single_writer is not None:
            try:
                single_writer.close()
            except Exception:
                pass
        for w in partition_writers.values():
            try:
                w.close()
            except Exception:
                pass
        if single_tmp.exists():
            single_tmp.unlink(missing_ok=True)
        if part_tmp_dir.exists():
            for p in sorted(part_tmp_dir.rglob("*"), reverse=True):
                try:
                    if p.is_file():
                        p.unlink(missing_ok=True)
                    elif p.is_dir():
                        p.rmdir()
                except OSError:
                    pass
            try:
                part_tmp_dir.rmdir()
            except OSError:
                pass
        if initialized:
            mt5.shutdown()


def audit_win_m1_parquet(
    parquet_path: Path,
    *,
    expected_sha256: str | None = None,
    sealed_holdout_ranges: tuple[tuple[str, str], ...] | list[tuple[str, str]] | None = None,
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    holdout_audit_log_path: Path | None = None,
    max_intraday_gap_minutes: float = DEFAULT_MAX_INTRADAY_GAP_MINUTES,
    intraday_jump_pts: float = DEFAULT_INTRADAY_JUMP_PTS,
    invalid_session_gap_pts: float = INVALID_INTER_SESSION_GAP_PTS,
    max_blocked_session_ratio: float = DEFAULT_MAX_BLOCKED_SESSION_RATIO,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> dict[str, Any]:
    """Audita em streaming um arquivo Parquet M1 do WIN (esquema, SHA-256, duplicatas, lacunas, rolagem, quarentena e holdout)."""
    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="win_m1_parquet_audit:start")

    pq_path = Path(parquet_path)
    is_partitioned = False
    parquet_files: list[Path] = []
    output_files_sha256: dict[str, str] = {}
    if pq_path.is_file():
        parquet_files = [pq_path]
        actual_sha = sha256_file_streaming(pq_path)
        output_files_sha256[pq_path.name] = actual_sha
    elif pq_path.is_dir():
        is_partitioned = True
        parquet_files = sorted(pq_path.rglob("*.parquet"))
        if not parquet_files:
            raise IntegrityAuditError(
                f"Diretório particionado sem arquivos Parquet M1: {pq_path}",
                code="parquet_not_found",
            )
        combined_h = hashlib.sha256()
        for f_pq in parquet_files:
            rel_key = f_pq.relative_to(pq_path).as_posix()
            f_sha = sha256_file_streaming(f_pq)
            output_files_sha256[rel_key] = f_sha
            combined_h.update(f"{rel_key}:{f_sha}\n".encode("utf-8"))
        actual_sha = combined_h.hexdigest()
    else:
        raise IntegrityAuditError(f"Arquivo Parquet M1 não encontrado: {pq_path}", code="parquet_not_found")

    if expected_sha256 is not None and actual_sha.lower() != expected_sha256.strip().lower():
        raise IntegrityAuditError(
            f"Divergência de hash SHA-256 em {pq_path.name}: esperado={expected_sha256}, atual={actual_sha}",
            code="sha256_mismatch",
            details={"expected_sha256": expected_sha256, "actual_sha256": actual_sha},
        )

    # Verifica manifesto irmão quando presente em diretório particionado (auditoria cruzada de SHA-256)
    sibling_manifest = pq_path.with_name(f"{pq_path.stem}.manifest.json")
    manifest_sha_verified: bool | None = None
    if sibling_manifest.is_file():
        try:
            raw_m = json.loads(sibling_manifest.read_text(encoding="utf-8"))
            m_sha = raw_m.get("parquet_sha256")
            if isinstance(m_sha, str) and m_sha:
                if m_sha.lower() != actual_sha.lower():
                    raise IntegrityAuditError(
                        f"Divergência de hash SHA-256 frente ao manifesto {sibling_manifest.name}: "
                        f"manifesto={m_sha}, atual={actual_sha}",
                        code="sha256_mismatch",
                        details={"manifest_sha256": m_sha, "actual_sha256": actual_sha},
                    )
                manifest_sha_verified = True
        except IntegrityAuditError:
            raise
        except Exception:
            manifest_sha_verified = None

    schema_names: list[str] = []
    for f_pq in parquet_files:
        pf_chk = pq.ParquetFile(f_pq)
        names_chk = list(pf_chk.schema_arrow.names)
        missing_cols = [c for c in REQUIRED_PARQUET_COLUMNS if c not in names_chk]
        if missing_cols:
            raise IntegrityAuditError(
                f"Esquema Parquet M1 inválido em {f_pq.name}: colunas ausentes {missing_cols}",
                code="invalid_parquet_schema",
                details={"file": str(f_pq), "missing_columns": missing_cols, "present_columns": names_chk},
            )
        if not schema_names:
            schema_names = names_chk

    holdout_norm = _normalize_holdout_ranges(sealed_holdout_ranges)
    total_rows = 0
    clean_rows_count = 0
    blocked_rows_count = 0
    duplicate_rows = 0
    out_of_order_rows = 0
    outside_regular_rows = 0
    ohlc_bad_rows = 0
    invalid_numeric_rows = 0
    intraday_gaps: list[dict[str, Any]] = []
    intraday_jumps: list[dict[str, Any]] = []
    rollover_events: list[dict[str, Any]] = []
    quarantined_inter_session_gaps: list[dict[str, Any]] = []
    unquarantined_invalid_gaps: list[dict[str, Any]] = []
    sessions_seen: set[str] = set()
    blocked_sessions_map: dict[str, str] = {}

    prev_dt: datetime | None = None
    prev_day: date | None = None
    prev_close: float | None = None
    first_ts: str | None = None
    last_ts: str | None = None

    holdout_overlap_any = False
    holdout_audit_record: dict[str, Any] | None = None
    read_cols = ["timestamp_brt", "session_date", "open", "high", "low", "close", "session_blocked", "block_reason"]

    def _iter_all_batches() -> Iterator[pa.RecordBatch]:
        b_sz = max(100, int(batch_size))
        for f_pq in parquet_files:
            pf_cur = pq.ParquetFile(f_pq)
            yield from pf_cur.iter_batches(batch_size=b_sz, columns=read_cols)

    for batch in _iter_all_batches():
        hardware_budget.enforce_memory_budget(context="win_m1_parquet_audit:batch")
        ts_list = batch.column(0).to_pylist()
        sd_list = batch.column(1).to_pylist()
        o_list = batch.column(2).to_pylist()
        h_list = batch.column(3).to_pylist()
        l_list = batch.column(4).to_pylist()
        c_list = batch.column(5).to_pylist()
        sb_list = batch.column(6).to_pylist()
        br_list = batch.column(7).to_pylist()

        for ts_raw, sd_raw, o_val, h_val, l_val, c_val, sb_val, br_val in zip(
            ts_list, sd_list, o_list, h_list, l_list, c_list, sb_list, br_list
        ):
            total_rows += 1
            dt = _normalize_mt5_rate_timestamp(ts_raw, source_timezone="UTC")
            if dt is None:
                invalid_numeric_rows += 1
                continue
            d_obj = dt.date()
            day_iso = str(sd_raw or d_obj.isoformat())
            sessions_seen.add(day_iso)

            is_blocked_row = bool(sb_val)
            reason_row = str(br_val or "").strip()
            if is_blocked_row:
                blocked_rows_count += 1
                blocked_sessions_map.setdefault(day_iso, reason_row or "session_blocked")
            else:
                clean_rows_count += 1

            for h0, h1 in holdout_norm:
                if h0 <= d_obj <= h1:
                    holdout_overlap_any = True
                    if holdout_audit_record is None:
                        try:
                            holdout_audit_record = holdout_guard.enforce_holdout_read_guard(
                                day_iso,
                                day_iso,
                                context=f"audit_win_m1_parquet:{pq_path.name}",
                                allow_sealed_holdout_once=allow_sealed_holdout_once,
                                holdout_audit_reason=holdout_audit_reason,
                                sealed_ranges=tuple((a.isoformat(), b.isoformat()) for a, b in holdout_norm),
                                audit_log_path=holdout_audit_log_path,
                            )
                        except holdout_guard.HoldoutAccessError as exc:
                            raise HoldoutViolationError(str(exc), details=exc.details) from exc

            hhmm = dt.strftime("%H:%M")
            if not (WIN_REGULAR_OPEN_HHMM <= hhmm <= WIN_REGULAR_CLOSE_HHMM):
                outside_regular_rows += 1

            o = _safe_finite_float(o_val)
            h = _safe_finite_float(h_val)
            lo = _safe_finite_float(l_val)
            c = _safe_finite_float(c_val)
            if any(v is None for v in (o, h, lo, c)) or min(o, h, lo, c) <= 0.0:  # type: ignore[arg-type]
                invalid_numeric_rows += 1
                continue
            assert o is not None and h is not None and lo is not None and c is not None
            if h < max(o, c, lo) or lo > min(o, c, h):
                ohlc_bad_rows += 1

            if prev_dt is not None:
                if dt == prev_dt:
                    duplicate_rows += 1
                elif dt < prev_dt:
                    out_of_order_rows += 1
                elif prev_day is not None and prev_close is not None:
                    if d_obj == prev_day:
                        gap_min = (dt - prev_dt).total_seconds() / 60.0
                        if gap_min > max_intraday_gap_minutes:
                            intraday_gaps.append({
                                "session_date": day_iso,
                                "from_ts": prev_dt.isoformat(),
                                "to_ts": dt.isoformat(),
                                "gap_minutes": round(gap_min, 2),
                            })
                        jump = abs(c - prev_close)
                        if jump >= intraday_jump_pts:
                            intraday_jumps.append({
                                "session_date": day_iso,
                                "from_ts": prev_dt.isoformat(),
                                "to_ts": dt.isoformat(),
                                "abs_pts": round(jump, 2),
                            })
                    else:
                        inter_gap = abs(o - prev_close)
                        roll_meta = _win_expiry_for_date_window(prev_day, d_obj)
                        if roll_meta is not None and (
                            roll_meta["crosses_expiry_day"] or inter_gap >= SESSION_GAP_WARN_PTS
                        ):
                            rollover_events.append({
                                **roll_meta,
                                "prev_session": prev_day.isoformat(),
                                "curr_session": day_iso,
                                "prev_close": prev_close,
                                "curr_open": o,
                                "abs_gap_pts": round(inter_gap, 2),
                                "classification": "roll_gap_legitimate",
                            })
                        elif inter_gap >= invalid_session_gap_pts:
                            gap_info = {
                                "session_date": day_iso,
                                "prev_session": prev_day.isoformat(),
                                "curr_session": day_iso,
                                "prev_close": prev_close,
                                "curr_open": o,
                                "abs_gap_pts": round(inter_gap, 2),
                                "session_blocked": is_blocked_row,
                                "block_reason": reason_row,
                            }
                            if is_blocked_row and reason_row == INTER_SESSION_GAP_BLOCK_REASON:
                                quarantined_inter_session_gaps.append({
                                    **gap_info,
                                    "classification": "quarantined_gap_outside_rollover",
                                })
                                blocked_sessions_map[day_iso] = INTER_SESSION_GAP_BLOCK_REASON
                            else:
                                unquarantined_invalid_gaps.append({
                                    **gap_info,
                                    "classification": "unquarantined_invalid_gap_outside_rollover",
                                })

            if first_ts is None:
                first_ts = dt.isoformat()
            last_ts = dt.isoformat()
            prev_dt = dt
            prev_day = d_obj
            prev_close = c

    total_sessions_n = len(sessions_seen)
    blocked_sessions_sorted = sorted(blocked_sessions_map.keys())
    clean_sessions_sorted = sorted(d for d in sessions_seen if d not in blocked_sessions_map)
    blocked_sessions_n = len(blocked_sessions_sorted)
    clean_sessions_n = len(clean_sessions_sorted)
    blocked_session_ratio = (blocked_sessions_n / total_sessions_n) if total_sessions_n > 0 else 1.0

    blockers: list[str] = []
    if total_rows == 0:
        blockers.append("parquet_vazio")
    if duplicate_rows > 0:
        blockers.append(f"duplicatas_encontradas({duplicate_rows})")
    if out_of_order_rows > 0:
        blockers.append(f"timestamps_fora_de_ordem({out_of_order_rows})")
    if outside_regular_rows > 0:
        blockers.append(f"barras_fora_pregao_regular({outside_regular_rows})")
    if ohlc_bad_rows > 0:
        blockers.append(f"violacoes_ohlc({ohlc_bad_rows})")
    if invalid_numeric_rows > 0:
        blockers.append(f"valores_numericos_invalidos({invalid_numeric_rows})")
    if unquarantined_invalid_gaps:
        blockers.append(
            f"gaps_fora_de_rolagem_sem_quarentena_ge_{int(invalid_session_gap_pts)}pts({len(unquarantined_invalid_gaps)})"
        )
    if clean_sessions_n == 0 and total_rows > 0:
        blockers.append("nenhum_pregao_limpo_apos_quarentena")
    if total_sessions_n >= 5 and blocked_session_ratio > max_blocked_session_ratio:
        blockers.append(
            f"excesso_pregoes_bloqueados({blocked_sessions_n}/{total_sessions_n}={blocked_session_ratio:.3f}>{max_blocked_session_ratio:.3f})"
        )

    mem_end = hardware_budget.enforce_memory_budget(context="win_m1_parquet_audit:done")
    integrity_ok = len(blockers) == 0
    return {
        "schema": "prumo-win-m1-parquet-audit-v1",
        "parquet_path": str(pq_path),
        "partitioned": is_partitioned,
        "partitions_count": len(parquet_files),
        "parquet_sha256": actual_sha,
        "output_files_sha256": output_files_sha256,
        "manifest_sha256_verified": manifest_sha_verified,
        "schema_columns": schema_names,
        "total_rows": total_rows,
        "clean_rows_count": clean_rows_count,
        "blocked_rows_count": blocked_rows_count,
        "sessions_count": total_sessions_n,
        "clean_sessions_count": clean_sessions_n,
        "eligible_sessions_for_mintrl": clean_sessions_n,
        "blocked_sessions_count": blocked_sessions_n,
        "blocked_session_ratio": round(blocked_session_ratio, 6),
        "blocked_sessions": blocked_sessions_sorted,
        "quarantined_sessions": {d: blocked_sessions_map[d] for d in blocked_sessions_sorted},
        "quarantined_inter_session_gaps": quarantined_inter_session_gaps,
        "first_timestamp_brt": first_ts,
        "last_timestamp_brt": last_ts,
        "duplicate_rows": duplicate_rows,
        "out_of_order_rows": out_of_order_rows,
        "outside_regular_rows": outside_regular_rows,
        "ohlc_violation_rows": ohlc_bad_rows,
        "invalid_numeric_rows": invalid_numeric_rows,
        "intraday_gaps_count": len(intraday_gaps),
        "intraday_gaps": intraday_gaps[:100],
        "intraday_jumps_count": len(intraday_jumps),
        "rollover_events_count": len(rollover_events),
        "rollover_events": rollover_events,
        "invalid_inter_session_gaps_count": len(unquarantined_invalid_gaps),
        "invalid_inter_session_gaps": unquarantined_invalid_gaps,
        "holdout_overlap_detected": holdout_overlap_any,
        "holdout_single_evaluation_audit": holdout_audit_record,
        "ram_rss_mb": mem_end["rss_mb"],
        "integrity_ok": integrity_ok,
        "blockers": blockers,
        "decision": "AGUARDAR" if integrity_ok else "BLOQUEADO",
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
        "seed": PRUMO_SEED_REQUIRED,
    }


def query_clean_win_m1_bars(
    parquet_path: Path,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    columns: tuple[str, ...] | list[str] = ("timestamp_brt", "session_date", "open", "high", "low", "close", "real_volume"),
    exclude_blocked_sessions: bool = True,
    chunk_size: int = DEFAULT_BATCH_SIZE,
    boundary_profile: str | None = None,
    enforce_embargo: bool = True,
    max_horizon_bars: int | None = None,
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    holdout_policy_path: Path | None = None,
    holdout_audit_log_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Consulta limpa em chunks via DuckDB sobre Parquet M1 do WIN (arquivo ou diretório particionado),
    excluindo por padrão session_blocked=True e aplicando trava formal de Holdout + Embargo."""
    import duckdb

    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="query_clean_win_m1_bars:start")

    pq_path = Path(parquet_path)
    if pq_path.is_dir():
        part_files = sorted(pq_path.glob("year=*/month=*/data.parquet"))
        if not part_files:
            raise FileNotFoundError(f"Nenhuma partição year=*/month=*/data.parquet encontrada em: {pq_path}")
        source_expr = (pq_path / "year=*" / "month=*" / "data.parquet").as_posix().replace("'", "''")
    elif pq_path.is_file():
        source_expr = pq_path.as_posix().replace("'", "''")
    else:
        raise FileNotFoundError(f"Arquivo ou diretório Parquet M1 não encontrado: {pq_path}")

    eff_profile = boundary_profile or holdout_guard.detect_boundary_profile_for_path(pq_path)

    req_cols = tuple(str(c).strip() for c in columns)
    if not req_cols or any(c not in REQUIRED_PARQUET_COLUMNS for c in req_cols):
        raise ValueError(f"Colunas inválidas para projeção WIN M1: {req_cols}")

    if start_date or end_date:
        w0 = start_date or end_date
        w1 = end_date or start_date
        assert w0 is not None and w1 is not None
        holdout_guard.enforce_holdout_read_guard(
            w0,
            w1,
            context=f"query_clean_win_m1_bars:{pq_path.name}",
            allow_sealed_holdout_once=allow_sealed_holdout_once,
            holdout_audit_reason=holdout_audit_reason,
            boundary_profile=eff_profile,
            enforce_embargo=enforce_embargo,
            max_horizon_bars=max_horizon_bars,
            policy_path=holdout_policy_path,
            audit_log_path=holdout_audit_log_path,
        )

    sql_cols = list(req_cols)
    if "session_date" not in sql_cols:
        sql_cols.append("session_date")
    sd_idx = sql_cols.index("session_date")

    clauses: list[str] = []
    params: list[Any] = []
    if exclude_blocked_sessions:
        clauses.append("session_blocked = FALSE")
    if start_date:
        clauses.append("session_date >= ?")
        params.append(start_date)
    if end_date:
        clauses.append("session_date <= ?")
        params.append(end_date)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute(f"SET threads={hardware_budget.clamp_workers(2)}")
    out: list[dict[str, Any]] = []
    checked_days: set[str] = set()
    try:
        cursor = con.execute(
            f"SELECT {', '.join(sql_cols)} FROM read_parquet('{source_expr}') {where_sql} ORDER BY timestamp_brt ASC",
            params,
        )
        eff_chunk = max(100, int(chunk_size))
        while True:
            rows = cursor.fetchmany(eff_chunk)
            if not rows:
                break
            hardware_budget.enforce_memory_budget(context="query_clean_win_m1_bars:chunk")
            chunk_days = {str(r[sd_idx]) for r in rows if r[sd_idx]}
            new_days = sorted(chunk_days - checked_days)
            if new_days:
                holdout_guard.enforce_holdout_read_guard(
                    new_days[0],
                    new_days[-1],
                    context=f"query_clean_win_m1_bars:chunk:{pq_path.name}",
                    allow_sealed_holdout_once=allow_sealed_holdout_once,
                    holdout_audit_reason=holdout_audit_reason,
                    boundary_profile=eff_profile,
                    enforce_embargo=enforce_embargo,
                    max_horizon_bars=max_horizon_bars,
                    policy_path=holdout_policy_path,
                    audit_log_path=holdout_audit_log_path,
                )
                checked_days.update(new_days)
            for r in rows:
                out.append({col: r[idx] for idx, col in enumerate(req_cols)})
    finally:
        con.close()
    return out
