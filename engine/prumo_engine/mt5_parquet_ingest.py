"""Ingestão e Auditoria Fail-Closed de Arquivos Parquet Coletados do MT5 (Rico-PRD).

Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1 (Seções 5, 6, 10, 11 e 12):
- Zero dependências pesadas ou pagas: leitura streaming via DuckDB (`memory_limit='1GB'`,
  `threads=2`) respeitando o teto de hardware (`<= 2.5 GB` RAM via `hardware_budget`).
- Suporte completo aos contratos MT5 B3 (`WINZ26`, `WING27`, `WDOF27`, `WIN$N`, `WDO$N`
  e séries datadas/contínuas `WIN`/`WDO`) em formato OHLCV ou ticks.
- Auditoria rigorosa de:
  * Proveniência (`SHA-256` do arquivo bruto, esquema, cobertura temporal e log de registros removidos);
  * Conversão explícita e validação de timestamps UTC/servidor -> B3 BRT (`America/Sao_Paulo`, UTC-03:00);
  * Ordem temporal monotônica, duplicidades, lacunas intradiárias, hierarquia OHLC, saltos anômalos
    e janela crítica de vencimento B3 (`b3_calendar.is_in_expiry_critical_window`);
  * Prova matemática de ausência de *look-ahead bias* (`verify_no_lookahead_bias`).
- Fail-closed absoluto: ausência de arquivos, corrupção, dados fora de ordem ou custos não validados
  (ex.: `WDO.costs_validated = False`) mantêm decisão `AGUARDAR` / `BLOQUEADO` e `orders_enabled = False`.
"""
from __future__ import annotations

import copy
import json
import math
import re
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import b3_calendar, broker_costs, hardware_budget, holdout_guard, market_store
from .execution_model import round_to_tick
from .research_ledger import BRT, sha256_file
from .safety import assert_runtime_safety_locks

WIN_INVALID_INTER_SESSION_GAP_PTS = 3500.0
WIN_SESSION_GAP_WARN_PTS = 2500.0
INTER_SESSION_GAP_BLOCK_REASON = "inter_session_gap_ge_3500pts_outside_rollover"
DEFAULT_MAX_BLOCKED_SESSION_RATIO = 0.25

EXPECTED_MT5_SYMBOLS: tuple[str, ...] = ("WINZ26", "WING27", "WDOF27", "WIN$N", "WDO$N")

_WIN_SYMBOL_RE = re.compile(r"^WIN(?:[GJMQVZ]\d{2}|\$N|\$D|\$|FUT|@)?$", re.IGNORECASE)
_WDO_SYMBOL_RE = re.compile(r"^WDO(?:[FGHJKMNQUVXZ]\d{2}|\$N|\$D|\$|FUT|@)?$", re.IGNORECASE)


def parse_mt5_symbol_metadata(raw_symbol_or_filename: str) -> dict[str, Any]:
    """Resolve código MT5 (ex.: WINZ26, WING27, WDOF27, WIN$N, WDO$N) para contrato canônico B3."""
    stem = Path(str(raw_symbol_or_filename or "")).stem.strip().upper()
    # Permite nomes como WINZ26_M1.parquet, WIN$N_5min.parquet, WDOF27_ticks.parquet
    token = re.split(r"[\s_\-]+", stem)[0] if stem else ""
    if not token:
        raise ValueError("Símbolo MT5 vazio ou inválido")

    if _WIN_SYMBOL_RE.match(token) or token.startswith("WIN$"):
        canonical = "WIN"
        is_continuous = ("$" in token) or token.endswith("FUT") or token == "WIN"
    elif _WDO_SYMBOL_RE.match(token) or token.startswith("WDO$"):
        canonical = "WDO"
        is_continuous = ("$" in token) or token.endswith("FUT") or token == "WDO"
    else:
        raise ValueError(f"Símbolo MT5 não suportado pelo escopo B3 (WIN/WDO): {raw_symbol_or_filename}")

    official = broker_costs.OFFICIAL_B3_CONTRACT_SPECS[canonical]
    return {
        "mt5_symbol": token,
        "canonical_symbol": canonical,
        "is_continuous": is_continuous,
        "tick_size": float(official["tick_size"]),
        "point_value": float(official["point_value"]),
        "tick_value_brl": float(official["tick_value_brl"]),
        "regular_session_brt": str(official["regular_session_brt"]),
        "compulsory_flat_brt": "18:10" if canonical == "WIN" else "18:15",
    }


def _normalize_mt5_timestamp(raw_val: Any, source_timezone: str = "UTC") -> datetime | None:
    """Normaliza timestamp MT5 (epoch s/ms, datetime ou ISO-8601) para BRT (UTC-03:00).

    Modos suportados para `source_timezone`:
    - `"UTC"` (padrão): converte timestamps UTC (ou epoch UTC) para BRT (`UTC-03:00`).
    - `"BRT"` / `"AMERICA/SAO_PAULO"`: timestamps ingênuos/epoch já representam horário de Brasília.
    - `"MT5_BROKER_BRT"`: trata o padrão de corretoras B3 no MT5 (ex.: Rico-PRD), onde o inteiro
      `time` carrega o relógio local B3 (`09:00-18:31`) e exports com `utc=True` rotulam esse
      relógio como `+00:00` — recupera o relógio de parede sem deslocar `-3h` e fixa `BRT (-03:00)`.
    """
    if raw_val is None:
        return None
    tz_key = str(source_timezone or "UTC").strip().upper()
    is_mt5_broker_brt = tz_key == "MT5_BROKER_BRT"
    assumed_tz = BRT if tz_key in {"BRT", "AMERICA/SAO_PAULO", "UTC-3", "UTC-03:00", "MT5_BROKER_BRT"} else timezone.utc

    if isinstance(raw_val, datetime):
        dt = raw_val
        if is_mt5_broker_brt:
            wall = dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo is not None else dt
            return wall.replace(tzinfo=BRT)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=assumed_tz)
        return dt.astimezone(BRT)

    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
        fval = float(raw_val)
        if not math.isfinite(fval) or fval <= 0.0:
            return None
        # Detecta epoch em microssegundos, milissegundos ou segundos
        if fval >= 1e14:
            sec = fval / 1_000_000.0
        elif fval >= 1e11:
            sec = fval / 1_000.0
        else:
            sec = fval
        try:
            # Epoch numérico do MT5 é UTC (ou offset servidor explícito)
            dt_utc = datetime.fromtimestamp(sec, tz=timezone.utc)
            if assumed_tz == BRT:
                # Corretoras B3 no MT5 (Rico-PRD) gravam epoch deslocado para o horário local BRT
                dt_naive = dt_utc.replace(tzinfo=None)
                return dt_naive.replace(tzinfo=BRT)
            return dt_utc.astimezone(BRT)
        except (OverflowError, OSError, ValueError):
            return None

    if isinstance(raw_val, str):
        text = raw_val.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            # Formato alternativo MT5 "YYYY.MM.DD HH:MM:SS"
            try:
                dt = datetime.strptime(text.replace(".", "-"), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
        if is_mt5_broker_brt:
            wall = dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo is not None else dt
            return wall.replace(tzinfo=BRT)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=assumed_tz)
        return dt.astimezone(BRT)

    return None


def _resolve_effective_source_timezone(
    rows_raw: list[tuple[Any, ...]],
    ts_idx: int,
    requested_timezone: str,
    close_limit_hhmm: str,
) -> str:
    """Resolve `AUTO` de forma determinística entre `UTC` e `MT5_BROKER_BRT` (padrão Rico-PRD B3)."""
    req = str(requested_timezone or "UTC").strip().upper()
    if req != "AUTO":
        return requested_timezone
    if not rows_raw:
        return "UTC"
    # Amostra determinística ao longo do arquivo (até 2000 pontos)
    step = max(1, len(rows_raw) // 2000)
    sample = rows_raw[::step][:2000]
    in_utc = 0
    in_broker_brt = 0
    valid_n = 0
    for row in sample:
        raw_ts = row[ts_idx]
        d_u = _normalize_mt5_timestamp(raw_ts, source_timezone="UTC")
        d_b = _normalize_mt5_timestamp(raw_ts, source_timezone="MT5_BROKER_BRT")
        if d_u is None or d_b is None:
            continue
        valid_n += 1
        if "09:00" <= d_u.strftime("%H:%M") <= close_limit_hhmm:
            in_utc += 1
        if "09:00" <= d_b.strftime("%H:%M") <= close_limit_hhmm:
            in_broker_brt += 1
    if valid_n == 0:
        return "UTC"
    ratio_u = in_utc / valid_n
    ratio_b = in_broker_brt / valid_n
    if ratio_b >= 0.90 and ratio_b > (ratio_u + 0.15):
        return "MT5_BROKER_BRT"
    return "UTC"


def _safe_float(val: Any, default: float | None = None) -> float | None:
    if val is None or isinstance(val, bool):
        return default
    try:
        f = float(val)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _connect_duckdb_bounded(memory_limit: str = market_store.DEFAULT_MEMORY_LIMIT, threads: int = market_store.DEFAULT_THREADS):
    if not market_store.duckdb_available():
        raise RuntimeError("duckdb não disponível no ambiente Python (engine/.venv)")
    eff_threads = hardware_budget.clamp_workers(threads)
    return market_store._connect_duckdb(memory_limit=memory_limit, threads=eff_threads)


def _win_bimonthly_rollover_match(prev_day_iso: str, curr_day_iso: str) -> dict[str, Any] | None:
    """Verifica se a transição entre pregões cai na janela oficial de rolagem bimestral WIN (G,J,M,Q,V,Z)."""
    from datetime import date as _date

    prev_d = _date.fromisoformat(prev_day_iso)
    curr_d = _date.fromisoformat(curr_day_iso)
    years = {prev_d.year - 1, prev_d.year, curr_d.year, curr_d.year + 1}
    for yr in sorted(years):
        for mo, code in sorted(b3_calendar.WIN_MONTH_CODES.items()):
            exp = b3_calendar.win_expiry_date(yr, mo)
            if exp is None:
                continue
            d_start = exp
            b_back = 0
            while b_back < 2:
                d_start -= timedelta(days=1)
                if b3_calendar.is_b3_business_day(d_start):
                    b_back += 1
            d_end = b3_calendar.next_b3_business_day(exp + timedelta(days=1))
            crosses_expiry = prev_d <= exp <= curr_d
            in_roll_window = (d_start <= curr_d <= d_end) or (d_start <= prev_d <= exp)
            if crosses_expiry or in_roll_window:
                next_info = b3_calendar.active_b3_contract("WIN", ref_date=exp + timedelta(days=1))
                return {
                    "expiry_date": exp.isoformat(),
                    "expiry_month_code": code,
                    "from_contract": f"WIN{code}{str(yr)[-2:]}",
                    "to_contract": str(next_info["active_contract_code"]),
                    "crosses_expiry_day": crosses_expiry,
                }
    return None


def load_and_audit_mt5_parquet(
    parquet_path: Path,
    *,
    symbol_override: str | None = None,
    source_timezone: str = "UTC",
    tick_bar_minutes: int = 5,
    min_bars_per_session: int = 10,
    max_intraday_gap_minutes: float = 60.0,
    max_duplicate_ratio: float = 0.05,
    intraday_jump_pts: float | None = None,
    invalid_inter_session_gap_pts: float = WIN_INVALID_INTER_SESSION_GAP_PTS,
    max_blocked_session_ratio: float = DEFAULT_MAX_BLOCKED_SESSION_RATIO,
    block_out_of_order_sessions: bool = True,
    memory_limit: str = market_store.DEFAULT_MEMORY_LIMIT,
    threads: int = market_store.DEFAULT_THREADS,
    chunk_size: int = 10_000,
    boundary_profile: str | None = None,
    enforce_embargo: bool = True,
    max_horizon_bars: int | None = None,
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    holdout_policy_path: Path | None = None,
    holdout_audit_log_path: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Lê e audita um arquivo Parquet MT5 (OHLCV ou ticks) em chunks DuckDB com projeção, Holdout e rolagem B3."""
    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()

    pq_path = Path(parquet_path)
    if not pq_path.is_file():
        raise FileNotFoundError(f"Arquivo Parquet MT5 não encontrado: {pq_path}")

    meta = parse_mt5_symbol_metadata(symbol_override or pq_path.name)
    sym = meta["canonical_symbol"]
    close_limit_hhmm = "18:25" if sym == "WIN" else "18:30"
    jump_thr = intraday_jump_pts if intraday_jump_pts is not None else (1500.0 if sym == "WIN" else 80.0)
    digest = sha256_file(pq_path)

    con = _connect_duckdb_bounded(memory_limit=memory_limit, threads=threads)
    try:
        pq_esc = pq_path.as_posix().replace("'", "''")
        desc_rows = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{pq_esc}')").fetchall()
        all_columns = [str(r[0]) for r in desc_rows]
        col_lower_map = {c.lower(): c for c in all_columns}

        ts_col = next(
            (col_lower_map[k] for k in ("timestamp_brt", "timestamp_utc", "timestamp", "datetime", "time_msc", "time", "date") if k in col_lower_map),
            None,
        )
        if ts_col is None:
            raise ValueError(f"Coluna de timestamp ausente em {pq_path.name}; colunas={all_columns}")

        is_ohlcv = all(k in col_lower_map for k in ("open", "high", "low", "close"))
        is_ticks = (not is_ohlcv) and any(k in col_lower_map for k in ("last", "price", "bid", "ask"))
        if not (is_ohlcv or is_ticks):
            raise ValueError(f"Esquema Parquet MT5 não reconhecido (nem OHLCV nem ticks): {all_columns}")
        data_kind = "ohlcv" if is_ohlcv else "ticks"

        # Projeção explícita apenas das colunas necessárias (reduz consumo de RAM no DuckDB/Python)
        wanted_keys = (
            (ts_col.lower(), "open", "high", "low", "close", "real_volume", "volume", "tick_volume", "spread", "session_blocked", "block_reason")
            if is_ohlcv
            else (ts_col.lower(), "last", "price", "bid", "ask", "volume_real", "volume")
        )
        projected_cols: list[str] = []
        for k in wanted_keys:
            orig = col_lower_map.get(k)
            if orig is not None and orig not in projected_cols:
                projected_cols.append(orig)
        columns = projected_cols
        quoted_select = ", ".join('"' + c.replace('"', '""') + '"' for c in projected_cols)

        # Leitura em chunks via fetchmany() com checagem de orçamento de memória
        rows_raw: list[tuple[Any, ...]] = []
        cursor = con.execute(f"SELECT {quoted_select} FROM read_parquet('{pq_esc}')")
        eff_chunk = max(500, int(chunk_size))
        while True:
            batch = cursor.fetchmany(eff_chunk)
            if not batch:
                break
            hardware_budget.enforce_memory_budget(context=f"mt5_parquet_ingest:chunk:{pq_path.name}")
            rows_raw.extend(batch)
    finally:
        con.close()

    removed_records_log: list[dict[str, Any]] = []
    removed_by_reason: dict[str, int] = {}
    max_removed_log = 500

    def _log_removed(row_num: int, reason: str, raw_ts: Any = "", session_day: str = "") -> None:
        removed_by_reason[reason] = removed_by_reason.get(reason, 0) + 1
        if len(removed_records_log) < max_removed_log:
            removed_records_log.append({
                "row_number": row_num,
                "session_date": session_day or "unknown",
                "raw_timestamp": str(raw_ts),
                "reason": reason,
            })

    total_raw = len(rows_raw)
    total_outside_regular = 0
    out_of_order_count = 0
    prev_raw_dt: datetime | None = None

    per_day_raw: dict[str, int] = {}
    per_day_invalid: dict[str, int] = {}
    per_day_ohlc_bad: dict[str, int] = {}
    per_day_dups: dict[str, int] = {}
    per_day_ooo: dict[str, int] = {}
    per_day_bars: dict[str, dict[datetime, dict[str, Any]]] = {}

    col_idx = {c.lower(): idx for idx, c in enumerate(columns)}
    ts_idx = col_idx[ts_col.lower()]
    eff_source_tz = _resolve_effective_source_timezone(rows_raw, ts_idx, source_timezone, close_limit_hhmm)

    # Cache determinístico por dia para janela crítica de vencimento B3 (reduz ~500x chamadas em séries M1)
    expiry_day_cache: dict[str, tuple[bool, str | None]] = {}

    def _is_expiry_critical_fast(dt_brt: datetime, day_str: str, hhmm_str: str) -> bool:
        cached = expiry_day_cache.get(day_str)
        if cached is None:
            info = b3_calendar.active_b3_contract(sym, ref_date=dt_brt.date())
            if not info["is_b3_business_day"]:
                cached = (True, "00:00")
            elif info["expiry_date"] == day_str:
                cached = (True, "17:55" if sym == "WIN" else "18:00")
            else:
                cached = (False, None)
            expiry_day_cache[day_str] = cached
        is_special, cutoff_hhmm = cached
        return bool(is_special and cutoff_hhmm is not None and hhmm_str >= cutoff_hhmm)

    if data_kind == "ohlcv":
        o_idx = col_idx["open"]
        h_idx = col_idx["high"]
        l_idx = col_idx["low"]
        c_idx = col_idx["close"]
        vol_idx = next((col_idx[k] for k in ("real_volume", "volume", "tick_volume") if k in col_idx), None)
        tvol_idx = col_idx.get("tick_volume")
        spr_idx = col_idx.get("spread")
        sb_idx = col_idx.get("session_blocked")
        br_idx = col_idx.get("block_reason")
        pre_quarantined_days: dict[str, str] = {}

        for row_num, row in enumerate(rows_raw, start=1):
            raw_ts = row[ts_idx]
            dt = _normalize_mt5_timestamp(raw_ts, source_timezone=eff_source_tz)
            if dt is None:
                per_day_invalid["unknown"] = per_day_invalid.get("unknown", 0) + 1
                _log_removed(row_num, "invalid_or_missing_timestamp", raw_ts=raw_ts)
                continue

            day = dt.date().isoformat()
            if prev_raw_dt is not None and dt < prev_raw_dt:
                out_of_order_count += 1
                per_day_ooo[day] = per_day_ooo.get(day, 0) + 1
            prev_raw_dt = dt

            hhmm = dt.strftime("%H:%M")
            if not ("09:00" <= hhmm <= close_limit_hhmm):
                total_outside_regular += 1
                _log_removed(row_num, "outside_regular_session_brt", raw_ts=raw_ts, session_day=day)
                continue

            per_day_raw[day] = per_day_raw.get(day, 0) + 1
            o = _safe_float(row[o_idx])
            h = _safe_float(row[h_idx])
            lo = _safe_float(row[l_idx])
            c = _safe_float(row[c_idx])
            vol = _safe_float(row[vol_idx], 0.0) if vol_idx is not None else 0.0
            tvol = _safe_float(row[tvol_idx], 0.0) if tvol_idx is not None else 0.0
            spr = _safe_float(row[spr_idx], 0.0) if spr_idx is not None else 0.0

            if any(x is None for x in (o, h, lo, c, vol, tvol, spr)) or min(o, h, lo, c) <= 0.0 or vol < 0.0 or tvol < 0.0 or spr < 0.0:
                per_day_invalid[day] = per_day_invalid.get(day, 0) + 1
                _log_removed(row_num, "non_finite_or_non_positive_ohlcv", raw_ts=raw_ts, session_day=day)
                continue
            assert o is not None and h is not None and lo is not None and c is not None and vol is not None and tvol is not None and spr is not None
            if h < max(o, c, lo) or lo > min(o, c, h):
                per_day_ohlc_bad[day] = per_day_ohlc_bad.get(day, 0) + 1
                _log_removed(row_num, "invalid_ohlc_hierarchy", raw_ts=raw_ts, session_day=day)
                continue

            day_map = per_day_bars.setdefault(day, {})
            if dt in day_map:
                per_day_dups[day] = per_day_dups.get(day, 0) + 1
                _log_removed(row_num, "duplicate_timestamp_overwritten", raw_ts=raw_ts, session_day=day)

            vol_pct = round(min(0.25, ((h - lo) / max(1e-9, c)) * 100.0), 6)
            row_sb = bool(row[sb_idx]) if sb_idx is not None and row[sb_idx] is not None else False
            row_br = str(row[br_idx] or "").strip() if br_idx is not None and row[br_idx] is not None else ""
            if row_sb:
                pre_quarantined_days.setdefault(day, row_br or "pre_quarantined_session")
            day_map[dt] = {
                "timestamp": dt.isoformat(),
                "session_date": day,
                "year": dt.year,
                "month": dt.month,
                "open": float(o),
                "high": float(h),
                "low": float(lo),
                "close": float(c),
                "volume": float(vol),
                "tick_volume": float(tvol),
                "spread_raw": float(spr),
                "volatility_pct": vol_pct,
                "mt5_symbol": meta["mt5_symbol"],
                "canonical_symbol": sym,
                "expiry_critical_window": _is_expiry_critical_fast(dt, day, hhmm),
                "block_reason": row_br,
            }
    else:
        # Agregação causal de ticks MT5 para barras OHLCV dentro do pregão regular B3
        bucket_min = max(1, int(tick_bar_minutes))
        last_idx = col_idx.get("last") if "last" in col_idx else col_idx.get("price")
        bid_idx = col_idx.get("bid")
        ask_idx = col_idx.get("ask")
        vol_idx = next((col_idx[k] for k in ("volume_real", "volume") if k in col_idx), None)

        seen_tick_keys: dict[str, set[tuple[datetime, float, float]]] = {}
        buckets: dict[str, dict[datetime, dict[str, Any]]] = {}

        for row_num, row in enumerate(rows_raw, start=1):
            raw_ts = row[ts_idx]
            dt = _normalize_mt5_timestamp(raw_ts, source_timezone=eff_source_tz)
            if dt is None:
                per_day_invalid["unknown"] = per_day_invalid.get("unknown", 0) + 1
                _log_removed(row_num, "invalid_or_missing_timestamp", raw_ts=raw_ts)
                continue

            day = dt.date().isoformat()
            if prev_raw_dt is not None and dt < prev_raw_dt:
                out_of_order_count += 1
                per_day_ooo[day] = per_day_ooo.get(day, 0) + 1
            prev_raw_dt = dt

            hhmm = dt.strftime("%H:%M")
            if not ("09:00" <= hhmm <= close_limit_hhmm):
                total_outside_regular += 1
                _log_removed(row_num, "outside_regular_session_brt", raw_ts=raw_ts, session_day=day)
                continue

            per_day_raw[day] = per_day_raw.get(day, 0) + 1
            bid = _safe_float(row[bid_idx]) if bid_idx is not None else None
            ask = _safe_float(row[ask_idx]) if ask_idx is not None else None
            last = _safe_float(row[last_idx]) if last_idx is not None else None
            vol = _safe_float(row[vol_idx], 0.0) if vol_idx is not None else 0.0

            if bid is not None and ask is not None and bid > 0.0 and ask > 0.0 and ask < bid:
                per_day_invalid[day] = per_day_invalid.get(day, 0) + 1
                _log_removed(row_num, "crossed_bid_ask_tick", raw_ts=raw_ts, session_day=day)
                continue

            px = last if (last is not None and last > 0.0) else (
                (0.5 * (bid + ask)) if (bid is not None and ask is not None and bid > 0.0 and ask > 0.0) else None
            )
            if px is None or vol is None or vol < 0.0:
                per_day_invalid[day] = per_day_invalid.get(day, 0) + 1
                _log_removed(row_num, "invalid_tick_price_or_volume", raw_ts=raw_ts, session_day=day)
                continue

            tick_key = (dt, px, vol)
            seen = seen_tick_keys.setdefault(day, set())
            if tick_key in seen:
                per_day_dups[day] = per_day_dups.get(day, 0) + 1
                _log_removed(row_num, "duplicate_tick_ignored", raw_ts=raw_ts, session_day=day)
                continue
            seen.add(tick_key)

            b_minute = (dt.minute // bucket_min) * bucket_min
            b_dt = dt.replace(minute=b_minute, second=0, microsecond=0)
            spr_pts = (ask - bid) if (bid is not None and ask is not None and bid > 0.0 and ask >= bid) else 0.0
            day_buckets = buckets.setdefault(day, {})
            cur = day_buckets.get(b_dt)
            if cur is None:
                day_buckets[b_dt] = {
                    "open": px,
                    "high": px,
                    "low": px,
                    "close": px,
                    "volume": vol,
                    "spreads": [spr_pts] if spr_pts > 0.0 else [],
                    "tick_count": 1,
                }
            else:
                cur["high"] = max(cur["high"], px)
                cur["low"] = min(cur["low"], px)
                cur["close"] = px
                cur["volume"] += vol
                cur["tick_count"] += 1
                if spr_pts > 0.0:
                    cur["spreads"].append(spr_pts)

        for day, day_buckets in buckets.items():
            day_map = per_day_bars.setdefault(day, {})
            for b_dt, agg in sorted(day_buckets.items()):
                o, h, lo, c = agg["open"], agg["high"], agg["low"], agg["close"]
                vol_pct = round(min(0.25, ((h - lo) / max(1e-9, c)) * 100.0), 6)
                med_spread = float(statistics.median(agg["spreads"])) if agg["spreads"] else 0.0
                day_map[b_dt] = {
                    "timestamp": b_dt.isoformat(),
                    "session_date": day,
                    "year": b_dt.year,
                    "month": b_dt.month,
                    "open": float(o),
                    "high": float(h),
                    "low": float(lo),
                    "close": float(c),
                    "volume": float(agg["volume"]),
                    "spread_raw": round(med_spread, 6),
                    "tick_count": int(agg["tick_count"]),
                    "volatility_pct": vol_pct,
                    "mt5_symbol": meta["mt5_symbol"],
                    "canonical_symbol": sym,
                    "expiry_critical_window": _is_expiry_critical_fast(b_dt, day, b_dt.strftime("%H:%M")),
                }

    sessions_summary: dict[str, dict[str, Any]] = {}
    blocked_sessions: list[str] = []
    clean_sessions: list[str] = []
    all_bars: list[dict[str, Any]] = []
    clean_bars: list[dict[str, Any]] = []

    for day in sorted(set(per_day_raw.keys()) | set(per_day_bars.keys())):
        day_map = per_day_bars.get(day, {})
        ordered_dts = sorted(day_map.keys())
        n_bars = len(ordered_dts)
        raw_cnt = per_day_raw.get(day, n_bars)
        inv_cnt = per_day_invalid.get(day, 0)
        ohlc_bad = per_day_ohlc_bad.get(day, 0)
        dup_cnt = per_day_dups.get(day, 0)
        ooo_cnt = per_day_ooo.get(day, 0)
        dup_ratio = (dup_cnt / raw_cnt) if raw_cnt > 0 else 0.0

        max_gap_min = 0.0
        jumps = 0
        for idx in range(1, n_bars):
            gap_min = (ordered_dts[idx] - ordered_dts[idx - 1]).total_seconds() / 60.0
            if gap_min > max_gap_min:
                max_gap_min = gap_min
            if abs(day_map[ordered_dts[idx]]["close"] - day_map[ordered_dts[idx - 1]]["close"]) >= jump_thr:
                jumps += 1

        reasons: list[str] = []
        if n_bars < min_bars_per_session:
            reasons.append(f"amostra_insuficiente({n_bars}<{min_bars_per_session})")
        if inv_cnt > 0:
            reasons.append(f"linhas_invalidas({inv_cnt})")
        if ohlc_bad > 0:
            reasons.append(f"violacoes_ohlc({ohlc_bad})")
        if dup_ratio > max_duplicate_ratio:
            reasons.append(f"duplicatas_excessivas({dup_ratio:.3f})")
        if max_gap_min > max_intraday_gap_minutes:
            reasons.append(f"lacuna_intradiaria({max_gap_min:.1f}m>{max_intraday_gap_minutes:.1f}m)")
        if jumps > 0:
            reasons.append(f"salto_intradiario_anomalo({jumps})")
        if block_out_of_order_sessions and ooo_cnt > 0:
            reasons.append(f"timestamps_fora_de_ordem({ooo_cnt})")
        if data_kind == "ohlcv" and day in pre_quarantined_days:
            pre_r = pre_quarantined_days[day]
            if pre_r not in reasons:
                reasons.append(pre_r)

        is_blocked = len(reasons) > 0
        if is_blocked:
            blocked_sessions.append(day)
        else:
            clean_sessions.append(day)

        sessions_summary[day] = {
            "bars": n_bars,
            "invalid_rows": inv_cnt,
            "ohlc_violations": ohlc_bad,
            "duplicates": dup_cnt,
            "out_of_order": ooo_cnt,
            "max_gap_minutes": round(max_gap_min, 2),
            "intraday_jumps": jumps,
            "blocked": is_blocked,
            "block_reason": reasons[0] if reasons else "",
            "reasons": reasons,
        }
        for dt in ordered_dts:
            bar = dict(day_map[dt])
            bar["session_blocked"] = is_blocked
            bar["block_reason"] = reasons[0] if reasons else ""
            all_bars.append(bar)
            if not is_blocked:
                clean_bars.append(bar)

    # Trava técnica de Holdout na camada de leitura (fail-closed salvo avaliação única explicitamente auditada)
    all_session_days = sorted(sessions_summary.keys())
    holdout_guard_status: dict[str, Any] = {
        "holdout_overlap_detected": False,
        "authorized_single_evaluation": False,
    }
    if all_session_days:
        eff_boundary_profile = boundary_profile or holdout_guard.detect_boundary_profile_for_path(pq_path)
        holdout_guard_status = holdout_guard.enforce_holdout_read_guard(
            all_session_days[0],
            all_session_days[-1],
            context=f"mt5_parquet_ingest:{pq_path.name}",
            allow_sealed_holdout_once=allow_sealed_holdout_once,
            holdout_audit_reason=holdout_audit_reason,
            boundary_profile=eff_boundary_profile,
            enforce_embargo=enforce_embargo,
            max_horizon_bars=max_horizon_bars,
            policy_path=holdout_policy_path,
            audit_log_path=holdout_audit_log_path,
        )

    # Auditoria de gaps inter-sessão (>= 3500 pts WIN) cruzada com calendário bimestral B3 (G,J,M,Q,V,Z):
    # coloca o pregão afetado em quarentena (session_blocked=True) em vez de mascará-lo como limpo.
    rollover_events: list[dict[str, Any]] = []
    quarantined_inter_session_gaps: list[dict[str, Any]] = []
    newly_quarantined_days: set[str] = set()
    if sym == "WIN" and len(all_session_days) >= 2:
        prev_day_any: str | None = None
        prev_last_close: float | None = None
        for day in all_session_days:
            day_map = per_day_bars.get(day, {})
            if not day_map:
                continue
            ordered_dts = sorted(day_map.keys())
            first_open = float(day_map[ordered_dts[0]]["open"])
            last_close = float(day_map[ordered_dts[-1]]["close"])
            if prev_day_any is not None and prev_last_close is not None:
                inter_gap = abs(first_open - prev_last_close)
                roll_meta = _win_bimonthly_rollover_match(prev_day_any, day)
                if roll_meta is not None and (roll_meta["crosses_expiry_day"] or inter_gap >= WIN_SESSION_GAP_WARN_PTS):
                    rollover_events.append({
                        **roll_meta,
                        "prev_session": prev_day_any,
                        "curr_session": day,
                        "prev_close": prev_last_close,
                        "curr_open": first_open,
                        "abs_gap_pts": round(inter_gap, 2),
                        "classification": "roll_gap_legitimate",
                    })
                elif inter_gap >= float(invalid_inter_session_gap_pts):
                    quarantined_inter_session_gaps.append({
                        "session_date": day,
                        "prev_session": prev_day_any,
                        "curr_session": day,
                        "prev_close": prev_last_close,
                        "curr_open": first_open,
                        "abs_gap_pts": round(inter_gap, 2),
                        "session_blocked": True,
                        "block_reason": INTER_SESSION_GAP_BLOCK_REASON,
                        "classification": "quarantined_gap_outside_rollover",
                    })
                    newly_quarantined_days.add(day)
            prev_day_any = day
            prev_last_close = last_close

    if newly_quarantined_days:
        for q_day in sorted(newly_quarantined_days):
            s_entry = sessions_summary[q_day]
            if INTER_SESSION_GAP_BLOCK_REASON not in s_entry["reasons"]:
                s_entry["reasons"].append(INTER_SESSION_GAP_BLOCK_REASON)
            s_entry["blocked"] = True
            s_entry["block_reason"] = INTER_SESSION_GAP_BLOCK_REASON
            if q_day in clean_sessions:
                clean_sessions.remove(q_day)
            if q_day not in blocked_sessions:
                blocked_sessions.append(q_day)
        blocked_sessions.sort()
        clean_sessions.sort()
        # Atualiza flags em all_bars e remove pregões em quarentena de clean_bars
        for bar in all_bars:
            if bar["session_date"] in newly_quarantined_days:
                bar["session_blocked"] = True
                bar["block_reason"] = INTER_SESSION_GAP_BLOCK_REASON
        clean_bars = [b for b in clean_bars if b["session_date"] not in newly_quarantined_days]

    total_sessions_n = len(sessions_summary)
    blocked_session_ratio = (len(blocked_sessions) / total_sessions_n) if total_sessions_n > 0 else 1.0
    fail_closed_reasons: list[str] = []
    if total_raw == 0:
        fail_closed_reasons.append("arquivo_parquet_vazio")
    if len(clean_sessions) == 0:
        fail_closed_reasons.append("nenhum_pregao_limpo_apos_auditoria")
    if per_day_invalid.get("unknown", 0) > 0:
        fail_closed_reasons.append(f"timestamps_invalidos_globais({per_day_invalid['unknown']})")
    if total_sessions_n >= 5 and blocked_session_ratio > float(max_blocked_session_ratio):
        fail_closed_reasons.append(
            f"excesso_pregoes_bloqueados({len(blocked_sessions)}/{total_sessions_n}={blocked_session_ratio:.3f}>{float(max_blocked_session_ratio):.3f})"
        )

    integrity_ok = len(fail_closed_reasons) == 0
    manifest = {
        "schema": "prumo-mt5-parquet-audit-v3.1",
        "source_file": str(pq_path),
        "file_name": pq_path.name,
        "dataset_sha256": digest,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mt5_symbol": meta["mt5_symbol"],
        "canonical_symbol": sym,
        "is_continuous": meta["is_continuous"],
        "data_kind": data_kind,
        "source_timezone_requested": source_timezone,
        "source_timezone": eff_source_tz,
        "target_timezone": "America/Sao_Paulo (UTC-03:00)",
        "columns": columns,
        "total_raw_rows": total_raw,
        "out_of_order_count": out_of_order_count,
        "duplicates_count": sum(per_day_dups.values()),
        "outside_regular_session_rows": total_outside_regular,
        "total_valid_bars": len(all_bars),
        "clean_bars_count": len(clean_bars),
        "blocked_bars_count": len(all_bars) - len(clean_bars),
        "total_sessions": total_sessions_n,
        "clean_sessions_count": len(clean_sessions),
        "eligible_sessions_for_mintrl": len(clean_sessions),
        "blocked_sessions_count": len(blocked_sessions),
        "blocked_session_ratio": round(blocked_session_ratio, 6),
        "clean_sessions": clean_sessions,
        "blocked_sessions": blocked_sessions,
        "quarantined_sessions": {
            d: sessions_summary[d].get("block_reason") or (sessions_summary[d]["reasons"][0] if sessions_summary[d]["reasons"] else "blocked")
            for d in blocked_sessions
        },
        "date_start": clean_sessions[0] if clean_sessions else None,
        "date_end": clean_sessions[-1] if clean_sessions else None,
        "rollover_events_count": len(rollover_events),
        "rollover_events": rollover_events,
        "quarantined_inter_session_gaps_count": len(quarantined_inter_session_gaps),
        "quarantined_inter_session_gaps": quarantined_inter_session_gaps,
        "invalid_inter_session_gaps_count": 0,
        "invalid_inter_session_gaps": [],
        "holdout_guard": holdout_guard_status,
        "removed_records_total": sum(removed_by_reason.values()),
        "removed_by_reason": removed_by_reason,
        "removed_records_log": removed_records_log,
        "integrity_ok": integrity_ok,
        "fail_closed_reasons": fail_closed_reasons,
        "decision": "AGUARDAR" if integrity_ok else "BLOQUEADO",
        "sessions": sessions_summary,
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }
    return clean_bars, manifest


def ingest_mt5_raw_directory(
    mt5_raw_dir: Path,
    *,
    config_dir: Path | None = None,
    source_timezone: str = "UTC",
    min_bars_per_session: int = 10,
    max_intraday_gap_minutes: float = 60.0,
    expected_symbols: tuple[str, ...] = EXPECTED_MT5_SYMBOLS,
) -> dict[str, Any]:
    """Varre `data/mt5_raw/*.parquet`, audita todos os arquivos e bloqueia fail-closed se ausentes/corrompidos."""
    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()

    raw_dir = Path(mt5_raw_dir)
    cfg_dir = config_dir or (Path(__file__).resolve().parents[2] / "config")
    wdo_readiness = broker_costs.evaluate_wdo_readiness_decision(cfg_dir)

    if not raw_dir.is_dir():
        return {
            "schema": "prumo-mt5-raw-directory-audit-v3.1",
            "mt5_raw_dir": str(raw_dir),
            "status": "MISSING_DIRECTORY",
            "integrity_ok": False,
            "files_found": 0,
            "files_audited": [],
            "missing_expected_symbols": list(expected_symbols),
            "clean_bars_by_symbol": {},
            "wdo_blocked": not bool(wdo_readiness["costs_validated"]),
            "wdo_readiness": wdo_readiness,
            "data_gate_decision": "BLOQUEADO",
            "decision": "AGUARDAR",
            "blockers": [f"Diretório MT5 bruto ausente (fail-closed): {raw_dir}"],
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
        }

    parquet_files = sorted(raw_dir.glob("*.parquet"))
    if not parquet_files:
        return {
            "schema": "prumo-mt5-raw-directory-audit-v3.1",
            "mt5_raw_dir": str(raw_dir),
            "status": "EMPTY_DIRECTORY",
            "integrity_ok": False,
            "files_found": 0,
            "files_audited": [],
            "missing_expected_symbols": list(expected_symbols),
            "clean_bars_by_symbol": {},
            "wdo_blocked": not bool(wdo_readiness["costs_validated"]),
            "wdo_readiness": wdo_readiness,
            "data_gate_decision": "BLOQUEADO",
            "decision": "AGUARDAR",
            "blockers": [f"Nenhum arquivo *.parquet encontrado em {raw_dir} (fail-closed)"],
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
        }

    files_audited: list[dict[str, Any]] = []
    clean_bars_by_symbol: dict[str, list[dict[str, Any]]] = {}
    found_symbols: set[str] = set()
    blockers: list[str] = []

    for pq in parquet_files:
        try:
            bars, manifest = load_and_audit_mt5_parquet(
                pq,
                source_timezone=source_timezone,
                min_bars_per_session=min_bars_per_session,
                max_intraday_gap_minutes=max_intraday_gap_minutes,
            )
            mt5_sym = str(manifest["mt5_symbol"])
            found_symbols.add(mt5_sym)
            # WDO permanece bloqueado para pesquisa/sinal enquanto costs_validated == False
            if manifest["canonical_symbol"] == "WDO" and not bool(wdo_readiness["costs_validated"]):
                manifest["contract_cost_blocked"] = True
                manifest["decision"] = "BLOQUEADO"
                manifest["fail_closed_reasons"].append("wdo_costs_validated_false")
            else:
                manifest["contract_cost_blocked"] = False
            files_audited.append(manifest)
            if manifest["integrity_ok"]:
                clean_bars_by_symbol[mt5_sym] = bars
            else:
                blockers.append(f"{pq.name}: {', '.join(manifest['fail_closed_reasons'])}")
        except Exception as exc:
            files_audited.append({
                "file_name": pq.name,
                "source_file": str(pq),
                "integrity_ok": False,
                "error": str(exc),
                "decision": "BLOQUEADO",
                "orders_enabled": False,
                "fail_closed": True,
            })
            blockers.append(f"{pq.name}: erro_ingestao({exc})")

    missing_expected = [s for s in expected_symbols if s.upper() not in found_symbols]
    any_win_ready = any(
        m.get("canonical_symbol") == "WIN" and bool(m.get("integrity_ok"))
        for m in files_audited
    )
    overall_ok = len(files_audited) > 0 and all(bool(m.get("integrity_ok")) for m in files_audited)

    return {
        "schema": "prumo-mt5-raw-directory-audit-v3.1",
        "mt5_raw_dir": str(raw_dir),
        "status": "AUDITED_OK" if overall_ok else ("PARTIAL_AUDITED" if any_win_ready else "AUDIT_FAILED"),
        "integrity_ok": overall_ok,
        "any_win_ready": any_win_ready,
        "files_found": len(parquet_files),
        "files_audited": files_audited,
        "found_symbols": sorted(found_symbols),
        "missing_expected_symbols": missing_expected,
        "clean_bars_by_symbol": clean_bars_by_symbol,
        "wdo_blocked": not bool(wdo_readiness["costs_validated"]),
        "wdo_readiness": wdo_readiness,
        "data_gate_decision": "AGUARDAR" if overall_ok else "BLOQUEADO",
        "decision": "AGUARDAR",
        "blockers": blockers,
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }


def verify_no_lookahead_bias(
    bars: list[dict[str, Any]],
    signal_generator: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    *,
    cutoff_indices: list[int] | None = None,
) -> dict[str, Any]:
    """Comprova ausência de *look-ahead bias* por truncamento e por mutação adversa do futuro.

    Para cada `cutoff`:
    1. Executa `signal_generator(bars[:cutoff + 1])` e exige igualdade exata com os sinais
       de `signal_generator(bars)` cujo `bar_index <= cutoff`.
    2. Muta severamente todas as barras futuras `bars[cutoff + 1:]` e exige que nenhum sinal
       em `bar_index <= cutoff` seja alterado.
    """
    n = len(bars)
    if n < 5:
        return {
            "passed": False,
            "reason": "amostra_insuficiente_para_teste_lookahead",
            "cutoffs_tested": 0,
            "violations": ["n < 5"],
            "orders_enabled": False,
        }

    full_signals = signal_generator(bars)
    cutoffs = cutoff_indices or sorted({
        max(2, n // 4),
        max(3, n // 2),
        max(4, (3 * n) // 4),
        n - 2,
    })
    cutoffs = [c for c in cutoffs if 1 <= c < n - 1]
    violations: list[str] = []

    # Verifica invariante básica de índice
    for s in full_signals:
        idx = s.get("bar_index")
        if not isinstance(idx, int) or idx < 0 or idx >= n:
            violations.append(f"bar_index_invalido({idx})")

    for c in cutoffs:
        expected = [s for s in full_signals if isinstance(s.get("bar_index"), int) and s["bar_index"] <= c]

        # 1. Truncamento futuro
        trunc_sigs = [s for s in signal_generator(bars[: c + 1]) if isinstance(s.get("bar_index"), int) and s["bar_index"] <= c]
        if trunc_sigs != expected:
            violations.append(f"divergencia_truncamento_cutoff_{c}(full={len(expected)},trunc={len(trunc_sigs)})")

        # 2. Mutação adversa de todas as barras estritamente futuras (> c) sem deepcopy pesado (8 GB RAM)
        mutated = list(bars[: c + 1])
        for j in range(c + 1, n):
            bj = dict(bars[j])
            bj["open"] = float(bj["open"]) * 1.50
            bj["high"] = float(bj["high"]) * 1.80
            bj["low"] = float(bj["low"]) * 0.50
            bj["close"] = float(bj["close"]) * 1.40
            bj["volume"] = float(bj.get("volume", 1.0)) * 25.0
            mutated.append(bj)
        mut_sigs = [s for s in signal_generator(mutated) if isinstance(s.get("bar_index"), int) and s["bar_index"] <= c]
        if mut_sigs != expected:
            violations.append(f"vazamento_mutacao_futura_cutoff_{c}")

    return {
        "passed": len(violations) == 0,
        "cutoffs_tested": len(cutoffs),
        "total_full_signals": len(full_signals),
        "violations": violations,
        "orders_enabled": False,
        "fail_closed": True,
    }


def generate_mt5_microstructure_absorption_signals(
    bars: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    lookback: int = 20,
    vol_mult: float = 1.5,
    wick_ratio_min: float = 0.55,
    range_mult_min: float = 1.2,
    rr_target: float = 1.5,
) -> list[dict[str, Any]]:
    """Regra pré-registrada causal `HYP-WIN-MICRO-001-v1` (absorção de liquidez por pavio + burst de volume).

    Estritamente causal: decisão no fechamento da barra `i` usa exclusivamente `bars[0..i]`;
    execução simulada ocorre na abertura da barra `i + 1` via `run_unified_backtest`.
    Respeita janela intradiária B3 (`09:15–16:45` BRT) e bloqueio de janela crítica de vencimento.
    """
    sym = symbol.upper()
    official = broker_costs.OFFICIAL_B3_CONTRACT_SPECS[sym]
    tick = float(official["tick_size"])
    min_stop = 80.0 if sym == "WIN" else 4.0
    max_stop = 300.0 if sym == "WIN" else 18.0
    lb = max(5, int(lookback))

    signals: list[dict[str, Any]] = []
    n = len(bars)
    for i in range(lb, n):
        b = bars[i]
        if bool(b.get("session_blocked", False)) or bool(b.get("expiry_critical_window", False)):
            continue
        ts = str(b.get("timestamp") or "")
        hhmm = ts[11:16] if len(ts) >= 16 else ""
        if not ("09:15" <= hhmm <= "16:45"):
            continue

        o = float(b["open"])
        h = float(b["high"])
        lo = float(b["low"])
        c = float(b["close"])
        vol = float(b.get("volume", 0.0))
        bar_range = h - lo
        if bar_range < (4.0 * tick) or vol <= 0.0:
            continue

        # Histórico estritamente passado: bars[i - lb : i] (zero acesso a i+1 ou futuro)
        past_vols = [float(bars[k].get("volume", 0.0)) for k in range(i - lb, i) if float(bars[k].get("volume", 0.0)) > 0.0]
        past_ranges = [float(bars[k]["high"]) - float(bars[k]["low"]) for k in range(i - lb, i)]
        if len(past_vols) < max(3, lb // 2) or not past_ranges:
            continue

        vol_med = statistics.median(past_vols)
        range_med = statistics.median(past_ranges)
        if vol_med <= 0.0 or range_med <= 0.0:
            continue
        if vol < (float(vol_mult) * vol_med) or bar_range < (float(range_mult_min) * range_med):
            continue

        lower_wick = min(o, c) - lo
        upper_wick = h - max(o, c)
        lower_ratio = lower_wick / bar_range
        upper_ratio = upper_wick / bar_range

        stop_dist = round_to_tick(min(max_stop, max(min_stop, bar_range)), tick)
        target_dist = round_to_tick(stop_dist * float(rr_target), tick)

        if lower_ratio >= float(wick_ratio_min) and c >= o:
            signals.append({
                "bar_index": i,
                "side": "compra",
                "stop_price": round_to_tick(c - stop_dist, tick),
                "target_price": round_to_tick(c + target_dist, tick),
                "hypothesis_id": "HYP-WIN-MICRO-001-v1",
                "signal_metrics": {
                    "vol_ratio": round(vol / vol_med, 4),
                    "wick_ratio": round(lower_ratio, 4),
                    "range_ratio": round(bar_range / range_med, 4),
                },
            })
        elif upper_ratio >= float(wick_ratio_min) and c <= o:
            signals.append({
                "bar_index": i,
                "side": "venda",
                "stop_price": round_to_tick(c + stop_dist, tick),
                "target_price": round_to_tick(c - target_dist, tick),
                "hypothesis_id": "HYP-WIN-MICRO-001-v1",
                "signal_metrics": {
                    "vol_ratio": round(vol / vol_med, 4),
                    "wick_ratio": round(upper_ratio, 4),
                    "range_ratio": round(bar_range / range_med, 4),
                },
            })
    return signals


def resample_mt5_bars_by_session(
    bars: list[dict[str, Any]],
    *,
    target_minutes: int = 5,
    symbol: str | None = None,
) -> list[dict[str, Any]]:
    """Reamostra barras MT5 M1 para M5/M15 estritamente dentro de cada pregão B3 (zero vazamento entre dias).

    Preserva `open` (primeira barra), `high` (máximo), `low` (mínimo), `close` (última barra),
    `volume` (soma), `spread_raw` (mediana), `expiry_critical_window` (OR lógico) e `volatility_pct`.
    Complexidade O(N) em tempo e memória (adequado a Celeron 6305 / 8 GB RAM).
    """
    tf = int(target_minutes)
    if tf < 1 or tf > 60:
        raise ValueError("target_minutes deve estar entre 1 e 60")
    if not bars:
        return []
    if tf == 1:
        return [dict(b) for b in bars]

    out: list[dict[str, Any]] = []
    cur_key: tuple[str, datetime] | None = None
    acc: dict[str, Any] | None = None
    spreads: list[float] = []

    def _flush() -> None:
        nonlocal acc, spreads
        if acc is None:
            return
        h, lo, c = acc["high"], acc["low"], acc["close"]
        acc["spread_raw"] = round(float(statistics.median(spreads)), 6) if spreads else 0.0
        acc["volatility_pct"] = round(min(0.25, ((h - lo) / max(1e-9, c)) * 100.0), 6)
        out.append(acc)
        acc = None
        spreads = []

    for b in bars:
        if bool(b.get("session_blocked", False)):
            continue
        ts_str = str(b.get("timestamp") or "")
        if not ts_str:
            continue
        dt = datetime.fromisoformat(ts_str)
        day = str(b.get("session_date") or dt.date().isoformat())
        b_min = (dt.minute // tf) * tf
        bucket_dt = dt.replace(minute=b_min, second=0, microsecond=0)
        key = (day, bucket_dt)

        if cur_key is not None and key != cur_key:
            _flush()

        o = float(b["open"])
        h = float(b["high"])
        lo = float(b["low"])
        c = float(b["close"])
        vol = float(b.get("volume", 0.0))
        tvol = float(b.get("tick_volume", 0.0))
        spr = float(b.get("spread_raw", 0.0))
        exp_flag = bool(b.get("expiry_critical_window", False))

        if acc is None:
            cur_key = key
            acc = {
                "timestamp": bucket_dt.isoformat(),
                "session_date": day,
                "year": bucket_dt.year,
                "month": bucket_dt.month,
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": vol,
                "tick_volume": tvol,
                "bars_merged": 1,
                "mt5_symbol": str(b.get("mt5_symbol") or (symbol or "")),
                "canonical_symbol": str(b.get("canonical_symbol") or (symbol or "")),
                "expiry_critical_window": exp_flag,
                "session_blocked": False,
            }
            spreads = [spr]
        else:
            acc["high"] = max(acc["high"], h)
            acc["low"] = min(acc["low"], lo)
            acc["close"] = c
            acc["volume"] += vol
            acc["tick_volume"] += tvol
            acc["bars_merged"] += 1
            acc["expiry_critical_window"] = bool(acc["expiry_critical_window"] or exp_flag)
            spreads.append(spr)

    _flush()
    return out


def align_mt5_bar_series(
    primary_bars: list[dict[str, Any]],
    secondary_bars: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Alinha duas séries MT5 por timestamp exato BRT (interseção estritamente síncrona, zero forward-fill futuro)."""
    sec_by_ts: dict[str, dict[str, Any]] = {}
    for b in secondary_bars:
        if bool(b.get("session_blocked", False)):
            continue
        ts = str(b.get("timestamp") or "")
        if ts:
            sec_by_ts[ts] = b

    aligned_primary: list[dict[str, Any]] = []
    aligned_secondary: list[dict[str, Any]] = []
    for b in primary_bars:
        if bool(b.get("session_blocked", False)):
            continue
        ts = str(b.get("timestamp") or "")
        match = sec_by_ts.get(ts)
        if match is not None:
            aligned_primary.append(b)
            aligned_secondary.append(match)
    return aligned_primary, aligned_secondary


def audit_mt5_rollover_pair(
    front_bars: list[dict[str, Any]],
    next_bars: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
) -> dict[str, Any]:
    """Audita rolagem causal entre vencimento atual e próximo (ex.: WINZ26 vs WING27) conforme Seção 5.1 v3.1."""
    assert_runtime_safety_locks()
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"Contrato não suportado: {symbol}")

    front_daily_vol: dict[str, float] = {}
    next_daily_vol: dict[str, float] = {}
    for b in front_bars:
        d = str(b.get("session_date") or "")
        if d:
            front_daily_vol[d] = front_daily_vol.get(d, 0.0) + float(b.get("volume", 0.0))
    for b in next_bars:
        d = str(b.get("session_date") or "")
        if d:
            next_daily_vol[d] = next_daily_vol.get(d, 0.0) + float(b.get("volume", 0.0))

    common_days = sorted(set(front_daily_vol.keys()) & set(next_daily_vol.keys()))
    aligned_front, aligned_next = align_mt5_bar_series(front_bars, next_bars)
    basis_vals = [float(nb["close"]) - float(fb["close"]) for fb, nb in zip(aligned_front, aligned_next)]

    rollover_trigger_date: str | None = None
    for idx in range(1, len(common_days)):
        prev_day = common_days[idx - 1]
        cur_day = common_days[idx]
        # Critério estritamente causal: volume do pregão ANTERIOR define transição do dia atual
        if next_daily_vol[prev_day] > front_daily_vol[prev_day] and next_daily_vol[prev_day] > 0.0:
            rollover_trigger_date = cur_day
            break

    return {
        "schema": "prumo-mt5-rollover-audit-v3.1",
        "symbol": sym,
        "front_sessions": len(front_daily_vol),
        "next_sessions": len(next_daily_vol),
        "overlapping_sessions": len(common_days),
        "aligned_bars_count": len(aligned_front),
        "rollover_trigger_date_causal": rollover_trigger_date,
        "basis_median_pts": round(float(statistics.median(basis_vals)), 4) if basis_vals else None,
        "basis_min_pts": round(min(basis_vals), 4) if basis_vals else None,
        "basis_max_pts": round(max(basis_vals), 4) if basis_vals else None,
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
    }


def summarize_mt5_raw_readiness(
    mt5_raw_dir: Path,
    *,
    config_dir: Path | None = None,
    source_timezone: str = "AUTO",
) -> dict[str, Any]:
    """Resumo somente leitura da prontidão de dados MT5 Rico-PRD e custos B3 (zero escrita, fail-closed)."""
    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()
    cfg_dir = config_dir or (Path(__file__).resolve().parents[2] / "config")
    dir_audit = ingest_mt5_raw_directory(mt5_raw_dir, config_dir=cfg_dir, source_timezone=source_timezone)
    cost_audit = broker_costs.audit_rico_prd_costs(cfg_dir)

    files_compact: list[dict[str, Any]] = []
    for m in dir_audit.get("files_audited") or []:
        files_compact.append({
            "mt5_symbol": m.get("mt5_symbol"),
            "canonical_symbol": m.get("canonical_symbol"),
            "source_timezone": m.get("source_timezone"),
            "total_raw_rows": m.get("total_raw_rows", 0),
            "clean_bars_count": m.get("clean_bars_count", 0),
            "clean_sessions_count": m.get("clean_sessions_count", 0),
            "blocked_sessions_count": m.get("blocked_sessions_count", 0),
            "date_start": m.get("date_start"),
            "date_end": m.get("date_end"),
            "integrity_ok": bool(m.get("integrity_ok", False)),
            "contract_cost_blocked": bool(m.get("contract_cost_blocked", False)),
            "decision": m.get("decision", "BLOQUEADO"),
        })

    return {
        "schema": "prumo-mt5-readiness-summary-v3.1",
        "read_only": True,
        "status": dir_audit["status"],
        "files_found": dir_audit["files_found"],
        "missing_expected_symbols": dir_audit["missing_expected_symbols"],
        "files": files_compact,
        "wdo_blocked": bool(cost_audit["wdo_blocked_fail_closed"]),
        "wdo_decision": cost_audit["wdo_readiness"]["wdo_decision"],
        "all_rico_specs_match_b3": bool(cost_audit["all_rico_specs_match_b3"]),
        "ram_rss_mb": round(hardware_budget.get_process_rss_mb(), 2),
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }


def load_and_audit_mt5_ticks_parquet(
    parquet_path: Path,
    *,
    symbol_override: str | None = None,
    source_timezone: str = "AUTO",
    min_valid_ticks: int = 1,
    max_crossed_quote_ratio: float = 0.0,
    memory_limit: str = market_store.DEFAULT_MEMORY_LIMIT,
    threads: int = market_store.DEFAULT_THREADS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Ingere e audita arquivo Parquet de ticks MT5 (`*_ticks.parquet`) em modo fail-closed.

    Respeita orçamento de memória (`memory_limit='1GB'`, `threads=2`, `<= 2.5 GB` RSS),
    valida timestamps (UTC ou `MT5_BROKER_BRT`), pregão regular B3, integridade bid/ask
    (bloqueia livro cruzado `ask < bid` acima de `max_crossed_quote_ratio`, padrão 0.0 estrito)
    e calcula estatísticas reais de spread e agressão.
    """
    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()

    pq_path = Path(parquet_path)
    if not pq_path.is_file():
        raise FileNotFoundError(f"Arquivo Parquet de ticks MT5 não encontrado: {pq_path}")

    meta = parse_mt5_symbol_metadata(symbol_override or pq_path.name)
    sym = meta["canonical_symbol"]
    tick_size = float(meta["tick_size"])
    close_limit_hhmm = "18:25" if sym == "WIN" else "18:30"
    digest = sha256_file(pq_path)

    con = _connect_duckdb_bounded(memory_limit=memory_limit, threads=threads)
    try:
        pq_esc = pq_path.as_posix().replace("'", "''")
        desc_rows = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{pq_esc}')").fetchall()
        columns = [str(r[0]) for r in desc_rows]
        col_lower = {c.lower(): c for c in columns}

        ts_col = next(
            (col_lower[k] for k in ("time_msc", "timestamp_brt", "timestamp_utc", "timestamp", "time") if k in col_lower),
            None,
        )
        if ts_col is None:
            raise ValueError(f"Coluna de timestamp ausente em {pq_path.name}; colunas={columns}")
        if not any(k in col_lower for k in ("bid", "ask", "last", "price")):
            raise ValueError(f"Esquema Parquet de ticks MT5 inválido (sem bid/ask/last): {columns}")

        rows_raw = con.execute(f"SELECT * FROM read_parquet('{pq_esc}')").fetchall()
    finally:
        con.close()

    col_idx = {c.lower(): idx for idx, c in enumerate(columns)}
    ts_idx = col_idx[ts_col.lower()]
    eff_source_tz = _resolve_effective_source_timezone(rows_raw, ts_idx, source_timezone, close_limit_hhmm)

    bid_idx = col_idx.get("bid")
    ask_idx = col_idx.get("ask")
    last_idx = col_idx.get("last") if "last" in col_idx else col_idx.get("price")
    vol_idx = col_idx.get("volume_real") if "volume_real" in col_idx else col_idx.get("volume")
    flags_idx = col_idx.get("flags")

    valid_ticks: list[dict[str, Any]] = []
    removed_by_reason: dict[str, int] = {}
    removed_records_log: list[dict[str, Any]] = []

    def _drop(row_num: int, reason: str, raw_ts: Any = "") -> None:
        removed_by_reason[reason] = removed_by_reason.get(reason, 0) + 1
        if len(removed_records_log) < 500:
            removed_records_log.append({"row_number": row_num, "raw_timestamp": str(raw_ts), "reason": reason})

    out_of_order_count = 0
    crossed_quote_count = 0
    prev_dt: datetime | None = None
    spreads_pts: list[float] = []
    buy_aggr_vol = 0.0
    sell_aggr_vol = 0.0
    trade_ticks = 0

    for row_num, row in enumerate(rows_raw, start=1):
        raw_ts = row[ts_idx]
        dt = _normalize_mt5_timestamp(raw_ts, source_timezone=eff_source_tz)
        if dt is None:
            _drop(row_num, "invalid_or_missing_timestamp", raw_ts)
            continue
        if prev_dt is not None and dt < prev_dt:
            out_of_order_count += 1
        prev_dt = dt

        hhmm = dt.strftime("%H:%M")
        if not ("09:00" <= hhmm <= close_limit_hhmm):
            _drop(row_num, "outside_regular_session_brt", raw_ts)
            continue

        bid = _safe_float(row[bid_idx]) if bid_idx is not None else None
        ask = _safe_float(row[ask_idx]) if ask_idx is not None else None
        last = _safe_float(row[last_idx]) if last_idx is not None else None
        vol = _safe_float(row[vol_idx], 0.0) if vol_idx is not None else 0.0
        flags = int(row[flags_idx]) if (flags_idx is not None and row[flags_idx] is not None) else 0

        if bid is not None and ask is not None and bid > 0.0 and ask > 0.0 and ask < bid:
            crossed_quote_count += 1
            _drop(row_num, "crossed_bid_ask_tick", raw_ts)
            continue

        px = last if (last is not None and last > 0.0) else (
            (0.5 * (bid + ask)) if (bid is not None and ask is not None and bid > 0.0 and ask > 0.0) else None
        )
        if px is None or vol is None or vol < 0.0:
            _drop(row_num, "invalid_tick_price_or_volume", raw_ts)
            continue

        spr_pts = (ask - bid) if (bid is not None and ask is not None and bid > 0.0 and ask >= bid) else None
        if spr_pts is not None:
            spreads_pts.append(spr_pts)

        # MT5 TICK_FLAG_BUY = 32, TICK_FLAG_SELL = 64 (fallback Lee-Ready contra mid-price)
        aggressor = "unknown"
        if last is not None and last > 0.0 and vol > 0.0:
            trade_ticks += 1
            if (flags & 32) and not (flags & 64):
                aggressor = "buy"
                buy_aggr_vol += vol
            elif (flags & 64) and not (flags & 32):
                aggressor = "sell"
                sell_aggr_vol += vol
            elif bid is not None and ask is not None and bid > 0.0 and ask >= bid:
                mid = 0.5 * (bid + ask)
                if last > mid:
                    aggressor = "buy"
                    buy_aggr_vol += vol
                elif last < mid:
                    aggressor = "sell"
                    sell_aggr_vol += vol

        valid_ticks.append({
            "timestamp": dt.isoformat(),
            "session_date": dt.date().isoformat(),
            "mt5_symbol": meta["mt5_symbol"],
            "canonical_symbol": sym,
            "bid": bid if (bid is not None and bid > 0.0) else None,
            "ask": ask if (ask is not None and ask > 0.0) else None,
            "last": last if (last is not None and last > 0.0) else None,
            "price": float(px),
            "volume": float(vol),
            "spread_pts": round(spr_pts, 6) if spr_pts is not None else None,
            "aggressor": aggressor,
            "flags": flags,
        })

    crossed_ratio = (crossed_quote_count / len(rows_raw)) if rows_raw else 0.0
    fail_reasons: list[str] = []
    if len(rows_raw) == 0:
        fail_reasons.append("arquivo_ticks_vazio")
    if len(valid_ticks) < max(1, int(min_valid_ticks)):
        fail_reasons.append(f"ticks_validos_insuficientes({len(valid_ticks)}<{min_valid_ticks})")
    if crossed_quote_count > 0 and crossed_ratio > float(max_crossed_quote_ratio):
        fail_reasons.append(f"ticks_bid_ask_cruzados({crossed_quote_count})")
    if out_of_order_count > 0:
        fail_reasons.append(f"ticks_fora_de_ordem({out_of_order_count})")

    integrity_ok = len(fail_reasons) == 0
    total_aggr = buy_aggr_vol + sell_aggr_vol
    med_spr = round(float(statistics.median(spreads_pts)), 6) if spreads_pts else None
    p90_spr = (
        round(float(sorted(spreads_pts)[min(len(spreads_pts) - 1, int(0.90 * (len(spreads_pts) - 1)))]), 6)
        if spreads_pts
        else None
    )
    manifest = {
        "schema": "prumo-mt5-ticks-audit-v3.1",
        "source_file": str(pq_path),
        "file_name": pq_path.name,
        "dataset_sha256": digest,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mt5_symbol": meta["mt5_symbol"],
        "canonical_symbol": sym,
        "source_timezone_requested": source_timezone,
        "source_timezone": eff_source_tz,
        "total_raw_ticks": len(rows_raw),
        "valid_ticks_count": len(valid_ticks),
        "trade_ticks_count": trade_ticks,
        "out_of_order_count": out_of_order_count,
        "crossed_quote_count": crossed_quote_count,
        "crossed_quote_ratio": round(crossed_ratio, 6),
        "spread_pts_median": med_spr,
        "spread_pts_p90": p90_spr,
        "spread_ticks_median": round(med_spr / tick_size, 4) if med_spr is not None else None,
        "aggressor_buy_volume": round(buy_aggr_vol, 4),
        "aggressor_sell_volume": round(sell_aggr_vol, 4),
        "order_flow_imbalance": round((buy_aggr_vol - sell_aggr_vol) / total_aggr, 6) if total_aggr > 0.0 else 0.0,
        "removed_records_total": sum(removed_by_reason.values()),
        "removed_by_reason": removed_by_reason,
        "removed_records_log": removed_records_log,
        "integrity_ok": integrity_ok,
        "fail_closed_reasons": fail_reasons,
        "decision": "AGUARDAR" if integrity_ok else "BLOQUEADO",
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }
    return valid_ticks, manifest


def load_and_audit_mt5_dom_parquet(
    parquet_path: Path,
    *,
    symbol_override: str | None = None,
    min_depth_levels: int = 1,
    memory_limit: str = market_store.DEFAULT_MEMORY_LIMIT,
    threads: int = market_store.DEFAULT_THREADS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Ingere e audita arquivo Parquet de livro L2 / DOM MT5 (`*_dom.parquet`) em modo fail-closed.

    Valida profundidade mínima em ambos os lados (BID e ASK), rejeita livros unilaterais ou
    cruzados (`best_bid >= best_ask`), calcula OBI L1/profundidade e spread observado.
    """
    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()

    pq_path = Path(parquet_path)
    if not pq_path.is_file():
        raise FileNotFoundError(f"Arquivo Parquet de livro DOM MT5 não encontrado: {pq_path}")

    meta = parse_mt5_symbol_metadata(symbol_override or pq_path.name)
    sym = meta["canonical_symbol"]
    tick_size = float(meta["tick_size"])
    digest = sha256_file(pq_path)

    con = _connect_duckdb_bounded(memory_limit=memory_limit, threads=threads)
    try:
        pq_esc = pq_path.as_posix().replace("'", "''")
        desc_rows = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{pq_esc}')").fetchall()
        columns = [str(r[0]) for r in desc_rows]
        col_lower = {c.lower(): c for c in columns}

        required = ("snapshot_id", "side", "price")
        missing = [c for c in required if c not in col_lower]
        if missing:
            raise ValueError(f"Colunas obrigatórias ausentes em DOM {pq_path.name}: {missing}")

        rows_raw = con.execute(f"SELECT * FROM read_parquet('{pq_esc}')").fetchall()
    finally:
        con.close()

    col_idx = {c.lower(): idx for idx, c in enumerate(columns)}
    sid_idx = col_idx["snapshot_id"]
    side_idx = col_idx["side"]
    px_idx = col_idx["price"]
    vol_idx = col_idx.get("volume_real") if "volume_real" in col_idx else col_idx.get("volume")
    ts_idx = next((col_idx[k] for k in ("captured_at_utc", "timestamp", "time") if k in col_idx), None)

    grouped: dict[Any, dict[str, Any]] = {}
    removed_by_reason: dict[str, int] = {}

    for row in rows_raw:
        sid = row[sid_idx]
        side_raw = str(row[side_idx] or "").strip().upper()
        px = _safe_float(row[px_idx])
        vol = _safe_float(row[vol_idx], 0.0) if vol_idx is not None else 0.0
        ts_val = str(row[ts_idx]) if (ts_idx is not None and row[ts_idx] is not None) else ""

        if side_raw not in {"BID", "ASK"} or px is None or px <= 0.0 or vol is None or vol <= 0.0:
            removed_by_reason["invalid_dom_level"] = removed_by_reason.get("invalid_dom_level", 0) + 1
            continue

        bucket = grouped.setdefault(sid, {"snapshot_id": sid, "captured_at_utc": ts_val, "bids": [], "asks": []})
        if side_raw == "BID":
            bucket["bids"].append((float(px), float(vol)))
        else:
            bucket["asks"].append((float(px), float(vol)))

    valid_snapshots: list[dict[str, Any]] = []
    one_sided_count = 0
    crossed_count = 0
    shallow_count = 0
    spreads_pts: list[float] = []
    obi_l1_vals: list[float] = []
    obi_depth_vals: list[float] = []
    min_lvl = max(1, int(min_depth_levels))

    for sid in sorted(grouped.keys(), key=lambda x: str(x)):
        snap = grouped[sid]
        bids = sorted(snap["bids"], key=lambda x: x[0], reverse=True)
        asks = sorted(snap["asks"], key=lambda x: x[0])

        if not bids or not asks:
            one_sided_count += 1
            removed_by_reason["one_sided_dom_snapshot"] = removed_by_reason.get("one_sided_dom_snapshot", 0) + 1
            continue
        if len(bids) < min_lvl or len(asks) < min_lvl:
            shallow_count += 1
            removed_by_reason["insufficient_dom_depth"] = removed_by_reason.get("insufficient_dom_depth", 0) + 1
            continue
        best_bid_px, best_bid_vol = bids[0]
        best_ask_px, best_ask_vol = asks[0]
        if best_bid_px >= best_ask_px:
            crossed_count += 1
            removed_by_reason["crossed_or_locked_dom"] = removed_by_reason.get("crossed_or_locked_dom", 0) + 1
            continue

        spr_pts = best_ask_px - best_bid_px
        obi_l1 = (best_bid_vol - best_ask_vol) / max(1e-9, best_bid_vol + best_ask_vol)
        tot_bid = sum(v for _, v in bids)
        tot_ask = sum(v for _, v in asks)
        obi_depth = (tot_bid - tot_ask) / max(1e-9, tot_bid + tot_ask)

        spreads_pts.append(spr_pts)
        obi_l1_vals.append(obi_l1)
        obi_depth_vals.append(obi_depth)
        valid_snapshots.append({
            "snapshot_id": sid,
            "captured_at_utc": snap["captured_at_utc"],
            "mt5_symbol": meta["mt5_symbol"],
            "canonical_symbol": sym,
            "best_bid": best_bid_px,
            "best_ask": best_ask_px,
            "spread_pts": round(spr_pts, 6),
            "bid_levels": len(bids),
            "ask_levels": len(asks),
            "obi_l1": round(obi_l1, 6),
            "obi_depth": round(obi_depth, 6),
            "bids": bids,
            "asks": asks,
        })

    fail_reasons: list[str] = []
    if len(rows_raw) == 0:
        fail_reasons.append("arquivo_dom_vazio")
    if len(valid_snapshots) == 0:
        fail_reasons.append("nenhum_snapshot_dom_valido")
    if crossed_count > 0:
        fail_reasons.append(f"snapshots_dom_cruzados({crossed_count})")
    if one_sided_count > 0:
        fail_reasons.append(f"snapshots_dom_unilaterais({one_sided_count})")
    if shallow_count > 0:
        fail_reasons.append(f"profundidade_dom_insuficiente({shallow_count})")

    integrity_ok = len(fail_reasons) == 0
    med_spr = round(float(statistics.median(spreads_pts)), 6) if spreads_pts else None
    manifest = {
        "schema": "prumo-mt5-dom-audit-v3.1",
        "source_file": str(pq_path),
        "file_name": pq_path.name,
        "dataset_sha256": digest,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mt5_symbol": meta["mt5_symbol"],
        "canonical_symbol": sym,
        "total_raw_rows": len(rows_raw),
        "total_snapshots_seen": len(grouped),
        "valid_snapshots_count": len(valid_snapshots),
        "dom_available": len(valid_snapshots) > 0,
        "one_sided_count": one_sided_count,
        "crossed_count": crossed_count,
        "shallow_count": shallow_count,
        "spread_pts_median": med_spr,
        "spread_ticks_median": round(med_spr / tick_size, 4) if med_spr is not None else None,
        "obi_l1_mean": round(statistics.fmean(obi_l1_vals), 6) if obi_l1_vals else None,
        "obi_depth_mean": round(statistics.fmean(obi_depth_vals), 6) if obi_depth_vals else None,
        "removed_records_total": sum(removed_by_reason.values()),
        "removed_by_reason": removed_by_reason,
        "integrity_ok": integrity_ok,
        "fail_closed_reasons": fail_reasons,
        "decision": "AGUARDAR" if integrity_ok else "BLOQUEADO",
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }
    return valid_snapshots, manifest


def ingest_mt5_ticks_dom_directory(
    ticks_dom_dir: Path,
    *,
    config_dir: Path | None = None,
    source_timezone: str = "AUTO",
    min_depth_levels: int = 1,
) -> dict[str, Any]:
    """Audita `data/mt5_raw/ticks_dom/` (`*_ticks.parquet` e `*_dom.parquet`) em modo fail-closed.

    - Bloqueia imediatamente diretório ausente/vazio, ausência de ticks ou DOM, livro cruzado/unilateral.
    - Mantém `WDO` obrigatoriamente bloqueado (`contract_cost_blocked=True`, `decision='BLOQUEADO'`)
      enquanto `WDO.costs_validated == False`.
    """
    assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()

    root = Path(ticks_dom_dir)
    cfg_dir = config_dir or (Path(__file__).resolve().parents[2] / "config")
    wdo_readiness = broker_costs.evaluate_wdo_readiness_decision(cfg_dir, broker_id="rico")
    wdo_blocked = not bool(wdo_readiness["costs_validated"])

    if not root.is_dir():
        return {
            "schema": "prumo-mt5-ticks-dom-directory-audit-v3.1",
            "ticks_dom_dir": str(root),
            "status": "MISSING_DIRECTORY",
            "integrity_ok": False,
            "ticks_files_audited": [],
            "dom_files_audited": [],
            "wdo_blocked": wdo_blocked,
            "wdo_readiness": wdo_readiness,
            "data_gate_decision": "BLOQUEADO",
            "decision": "AGUARDAR",
            "blockers": [f"Diretório ticks/DOM ausente (fail-closed): {root}"],
            "ram_rss_mb": round(hardware_budget.get_process_rss_mb(), 2),
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
        }

    tick_files = sorted(root.glob("*_ticks.parquet"))
    dom_files = sorted(root.glob("*_dom.parquet"))
    if not tick_files and not dom_files:
        return {
            "schema": "prumo-mt5-ticks-dom-directory-audit-v3.1",
            "ticks_dom_dir": str(root),
            "status": "EMPTY_DIRECTORY",
            "integrity_ok": False,
            "ticks_files_audited": [],
            "dom_files_audited": [],
            "wdo_blocked": wdo_blocked,
            "wdo_readiness": wdo_readiness,
            "data_gate_decision": "BLOQUEADO",
            "decision": "AGUARDAR",
            "blockers": [f"Nenhum arquivo *_ticks.parquet ou *_dom.parquet em {root} (fail-closed)"],
            "ram_rss_mb": round(hardware_budget.get_process_rss_mb(), 2),
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
        }

    ticks_audited: list[dict[str, Any]] = []
    dom_audited: list[dict[str, Any]] = []
    blockers: list[str] = []

    for tf in tick_files:
        try:
            _, man = load_and_audit_mt5_ticks_parquet(tf, source_timezone=source_timezone)
            if man["canonical_symbol"] == "WDO" and wdo_blocked:
                man["contract_cost_blocked"] = True
                man["decision"] = "BLOQUEADO"
                man["fail_closed_reasons"].append("wdo_costs_validated_false")
            else:
                man["contract_cost_blocked"] = False
            ticks_audited.append(man)
            if not man["integrity_ok"]:
                blockers.append(f"{tf.name}: {', '.join(man['fail_closed_reasons'])}")
        except Exception as exc:
            ticks_audited.append({
                "file_name": tf.name,
                "integrity_ok": False,
                "decision": "BLOQUEADO",
                "error": str(exc),
                "orders_enabled": False,
                "fail_closed": True,
            })
            blockers.append(f"{tf.name}: erro_ingestao({exc})")

    for df in dom_files:
        try:
            _, man = load_and_audit_mt5_dom_parquet(df, min_depth_levels=min_depth_levels)
            if man["canonical_symbol"] == "WDO" and wdo_blocked:
                man["contract_cost_blocked"] = True
                man["decision"] = "BLOQUEADO"
                man["fail_closed_reasons"].append("wdo_costs_validated_false")
            else:
                man["contract_cost_blocked"] = False
            dom_audited.append(man)
            if not man["integrity_ok"]:
                blockers.append(f"{df.name}: {', '.join(man['fail_closed_reasons'])}")
        except Exception as exc:
            dom_audited.append({
                "file_name": df.name,
                "integrity_ok": False,
                "dom_available": False,
                "decision": "BLOQUEADO",
                "error": str(exc),
                "orders_enabled": False,
                "fail_closed": True,
            })
            blockers.append(f"{df.name}: erro_ingestao({exc})")

    win_ticks_ok = any(m.get("canonical_symbol") == "WIN" and bool(m.get("integrity_ok")) for m in ticks_audited)
    win_dom_ok = any(m.get("canonical_symbol") == "WIN" and bool(m.get("integrity_ok")) for m in dom_audited)
    if not win_ticks_ok:
        blockers.append("nenhum_parquet_ticks_win_valido")
    if not win_dom_ok:
        blockers.append("nenhum_parquet_dom_win_valido")

    overall_ok = (len(blockers) == 0) and win_ticks_ok and win_dom_ok
    return {
        "schema": "prumo-mt5-ticks-dom-directory-audit-v3.1",
        "ticks_dom_dir": str(root),
        "status": "AUDITED_OK" if overall_ok else ("PARTIAL_FAIL_CLOSED" if (win_ticks_ok or win_dom_ok) else "AUDIT_FAILED"),
        "integrity_ok": overall_ok,
        "win_ticks_ready": win_ticks_ok,
        "win_dom_ready": win_dom_ok,
        "ticks_files_audited": ticks_audited,
        "dom_files_audited": dom_audited,
        "wdo_blocked": wdo_blocked,
        "wdo_readiness": wdo_readiness,
        "data_gate_decision": "AGUARDAR" if overall_ok else "BLOQUEADO",
        "decision": "AGUARDAR",
        "blockers": blockers,
        "ram_rss_mb": round(hardware_budget.get_process_rss_mb(), 2),
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }


