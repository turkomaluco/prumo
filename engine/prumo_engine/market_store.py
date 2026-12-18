"""Armazenamento Analítico em Parquet Particionado + DuckDB (<= 8 GB RAM) e Qualidade por Pregão.

Implementa a Seção 3 do MANIFESTO PRUMO QUANT:
- Preserva séries brutas originais como imutáveis (somente leitura).
- Verifica integridade por pregão (bloqueando dias com violações OHLC, duplicações excessivas,
  saltos intradiários anômalos, lacunas de timestamps ou amostra insuficiente).
- Grava e consulta Parquet particionado por ano/mês via DuckDB com limite explícito de memória
  (`memory_limit='1GB'`, `threads=2`) para rodar com folga em 8 GB de RAM.

Estado padrão: somente leitura/pesquisa (`orders_enabled = False`).
"""
from __future__ import annotations

import csv
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from . import b3_calendar, hardware_budget, holdout_guard
from .research_ledger import BRT, sha256_file

DEFAULT_MEMORY_LIMIT = "1GB"
DEFAULT_THREADS = 2
WIN_INTER_SESSION_GAP_QUARANTINE_PTS = 3500.0
INTER_SESSION_GAP_BLOCK_REASON = "inter_session_gap_ge_3500pts_outside_rollover"
ALLOWED_BAR_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "session_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "volatility_pct",
)
DEFAULT_QUERY_COLUMNS: tuple[str, ...] = (
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "volatility_pct",
)


def duckdb_available() -> bool:
    try:
        import duckdb  # noqa: F401
        return True
    except ImportError:
        return False


def _connect_duckdb(memory_limit: str = DEFAULT_MEMORY_LIMIT, threads: int = DEFAULT_THREADS):
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute(f"SET threads={max(1, int(threads))}")
    return con


def _is_win_rollover_transition(prev_day_iso: str, curr_day_iso: str) -> bool:
    from datetime import date as _date

    prev_d = _date.fromisoformat(prev_day_iso)
    curr_d = _date.fromisoformat(curr_day_iso)
    for yr in sorted({prev_d.year - 1, prev_d.year, curr_d.year, curr_d.year + 1}):
        for mo in sorted(b3_calendar.WIN_MONTH_CODES.keys()):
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
            if (prev_d <= exp <= curr_d) or (d_start <= curr_d <= d_end) or (d_start <= prev_d <= exp):
                return True
    return False


def evaluate_session_quality(
    csv_path: Path,
    symbol: str,
    *,
    min_bars_per_session: int = 30,
    max_intraday_gap_minutes: float = 60.0,
    max_duplicate_ratio: float = 0.05,
    intraday_jump_pts: float | None = None,
    inter_session_gap_quarantine_pts: float = WIN_INTER_SESSION_GAP_QUARANTINE_PTS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Audita cada pregão individualmente e retorna (barras_limpas_ordenadas, manifesto_de_qualidade)."""
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError("symbol deve ser WIN ou WDO")
    close_limit_hhmm = "18:25" if sym == "WIN" else "18:30"
    jump_thr = intraday_jump_pts if intraday_jump_pts is not None else (1500.0 if sym == "WIN" else 80.0)
    digest = sha256_file(csv_path)

    per_day_raw: dict[str, int] = {}
    per_day_invalid: dict[str, int] = {}
    per_day_ohlc_bad: dict[str, int] = {}
    per_day_dups: dict[str, int] = {}
    per_day_bars: dict[str, dict[datetime, dict[str, Any]]] = {}

    total_raw = 0
    total_outside_regular = 0
    removed_records_log: list[dict[str, Any]] = []
    removed_by_reason: dict[str, int] = {}
    max_removed_log_entries = 500

    def _log_removed(row_num: int, reason: str, raw_ts: str = "", session_day: str = "") -> None:
        removed_by_reason[reason] = removed_by_reason.get(reason, 0) + 1
        if len(removed_records_log) < max_removed_log_entries:
            removed_records_log.append({
                "row_number": row_num,
                "session_date": session_day or "unknown",
                "raw_timestamp": raw_ts,
                "reason": reason,
            })

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        sample = fh.read(2048)
        fh.seek(0)
        delim = ";" if sample.count(";") > sample.count(",") else ","
        reader = csv.DictReader(fh, delimiter=delim)
        for row in reader:
            total_raw += 1
            lowered = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            ts_raw = lowered.get("timestamp") or lowered.get("datetime") or lowered.get("time") or lowered.get("date") or ""
            if not ts_raw:
                per_day_invalid["unknown"] = per_day_invalid.get("unknown", 0) + 1
                _log_removed(total_raw, "missing_timestamp")
                continue
            try:
                dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                dt = dt.replace(tzinfo=BRT) if dt.tzinfo is None else dt.astimezone(BRT)
            except ValueError:
                per_day_invalid["unknown"] = per_day_invalid.get("unknown", 0) + 1
                _log_removed(total_raw, "invalid_timestamp_format", raw_ts=ts_raw)
                continue

            day = dt.date().isoformat()
            hhmm = dt.strftime("%H:%M")
            if not ("09:00" <= hhmm <= close_limit_hhmm):
                total_outside_regular += 1
                _log_removed(total_raw, "outside_regular_session_brt", raw_ts=ts_raw, session_day=day)
                continue

            per_day_raw[day] = per_day_raw.get(day, 0) + 1
            try:
                c = float((lowered.get("close") or lowered.get("fechamento") or "").replace(",", "."))
                o = float((lowered.get("open") or lowered.get("abertura") or str(c)).replace(",", "."))
                h = float((lowered.get("high") or lowered.get("maxima") or str(max(o, c))).replace(",", "."))
                lo = float((lowered.get("low") or lowered.get("minima") or str(min(o, c))).replace(",", "."))
                vol = float((lowered.get("volume") or "0").replace(",", "."))
            except (ValueError, TypeError):
                per_day_invalid[day] = per_day_invalid.get(day, 0) + 1
                _log_removed(total_raw, "unparseable_numeric_field", raw_ts=ts_raw, session_day=day)
                continue

            if not all(math.isfinite(x) for x in (o, h, lo, c, vol)) or min(o, h, lo, c) <= 0:
                per_day_invalid[day] = per_day_invalid.get(day, 0) + 1
                _log_removed(total_raw, "non_finite_or_non_positive_price", raw_ts=ts_raw, session_day=day)
                continue
            if h < max(o, c, lo) or lo > min(o, c, h):
                per_day_ohlc_bad[day] = per_day_ohlc_bad.get(day, 0) + 1
                _log_removed(total_raw, "invalid_ohlc_hierarchy", raw_ts=ts_raw, session_day=day)
                continue

            day_map = per_day_bars.setdefault(day, {})
            if dt in day_map:
                per_day_dups[day] = per_day_dups.get(day, 0) + 1
                _log_removed(total_raw, "duplicate_timestamp_overwritten", raw_ts=ts_raw, session_day=day)
            vol_pct = round(min(0.25, ((h - lo) / max(1e-9, c)) * 100.0), 6)
            day_map[dt] = {
                "timestamp": dt.isoformat(),
                "session_date": day,
                "year": dt.year,
                "month": dt.month,
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": vol,
                "volatility_pct": vol_pct,
            }

    sessions_summary: dict[str, dict[str, Any]] = {}
    blocked_sessions: list[str] = []
    clean_sessions: list[str] = []
    quarantined_inter_session_gaps: list[dict[str, Any]] = []
    all_bars: list[dict[str, Any]] = []
    prev_session_day: str | None = None
    prev_session_last_close: float | None = None

    for day in sorted(set(per_day_raw.keys()) | set(per_day_bars.keys())):
        day_map = per_day_bars.get(day, {})
        ordered_dts = sorted(day_map.keys())
        n_bars = len(ordered_dts)
        raw_cnt = per_day_raw.get(day, n_bars)
        inv_cnt = per_day_invalid.get(day, 0)
        ohlc_bad = per_day_ohlc_bad.get(day, 0)
        dup_cnt = per_day_dups.get(day, 0)
        dup_ratio = (dup_cnt / raw_cnt) if raw_cnt > 0 else 0.0

        max_gap_min = 0.0
        jumps = 0
        for i in range(1, n_bars):
            gap_min = (ordered_dts[i] - ordered_dts[i - 1]).total_seconds() / 60.0
            if gap_min > max_gap_min:
                max_gap_min = gap_min
            if abs(day_map[ordered_dts[i]]["close"] - day_map[ordered_dts[i - 1]]["close"]) >= jump_thr:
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

        if sym == "WIN" and n_bars > 0 and prev_session_day is not None and prev_session_last_close is not None:
            first_open = float(day_map[ordered_dts[0]]["open"])
            inter_gap = abs(first_open - prev_session_last_close)
            if inter_gap >= float(inter_session_gap_quarantine_pts) and not _is_win_rollover_transition(prev_session_day, day):
                reasons.append(INTER_SESSION_GAP_BLOCK_REASON)
                quarantined_inter_session_gaps.append({
                    "session_date": day,
                    "prev_session": prev_session_day,
                    "prev_close": prev_session_last_close,
                    "curr_open": first_open,
                    "abs_gap_pts": round(inter_gap, 2),
                    "session_blocked": True,
                    "block_reason": INTER_SESSION_GAP_BLOCK_REASON,
                })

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

        if n_bars > 0:
            prev_session_day = day
            prev_session_last_close = float(day_map[ordered_dts[-1]]["close"])

    manifest = {
        "symbol": sym,
        "source_csv": str(csv_path),
        "dataset_sha256": digest,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_raw_rows": total_raw,
        "outside_regular_session_rows": total_outside_regular,
        "total_valid_bars": len(all_bars),
        "total_sessions": len(sessions_summary),
        "clean_sessions_count": len(clean_sessions),
        "eligible_sessions_for_mintrl": len(clean_sessions),
        "blocked_sessions_count": len(blocked_sessions),
        "blocked_sessions": blocked_sessions,
        "quarantined_inter_session_gaps": quarantined_inter_session_gaps,
        "removed_records_total": sum(removed_by_reason.values()),
        "removed_by_reason": removed_by_reason,
        "removed_records_log": removed_records_log,
        "rules": {
            "min_bars_per_session": min_bars_per_session,
            "max_intraday_gap_minutes": max_intraday_gap_minutes,
            "max_duplicate_ratio": max_duplicate_ratio,
            "intraday_jump_pts": jump_thr,
            "regular_session_brt": f"09:00-{close_limit_hhmm}",
        },
        "sessions": sessions_summary,
        "orders_enabled": False,
    }
    return all_bars, manifest


def ingest_csv_to_partitioned_parquet(
    csv_path: Path,
    symbol: str,
    store_root: Path,
    *,
    min_bars_per_session: int = 30,
    max_intraday_gap_minutes: float = 60.0,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = DEFAULT_THREADS,
) -> dict[str, Any]:
    """Ingere CSV OHLCV imutável em Parquet particionado por ano/mês usando DuckDB (<= 1GB RAM)."""
    if not duckdb_available():
        raise RuntimeError("duckdb não instalado no ambiente Python")

    bars, manifest = evaluate_session_quality(
        csv_path,
        symbol,
        min_bars_per_session=min_bars_per_session,
        max_intraday_gap_minutes=max_intraday_gap_minutes,
    )
    sym = symbol.upper()
    sym_dir = store_root / sym
    sym_dir.mkdir(parents=True, exist_ok=True)

    # Agrupa por (year, month) e escreve cada partição atomicamente via DuckDB COPY TO PARQUET
    by_ym: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for b in bars:
        by_ym.setdefault((int(b["year"]), int(b["month"])), []).append(b)

    # Gravação em lote via CSV temporário + DuckDB read_csv -> COPY TO PARQUET (100x mais rápido que executemany em Celeron/8GB)
    con = _connect_duckdb(memory_limit=memory_limit, threads=threads)
    partitions_written: list[str] = []
    try:
        for (yr, mo), chunk in sorted(by_ym.items()):
            part_dir = sym_dir / f"year={yr:04d}" / f"month={mo:02d}"
            part_dir.mkdir(parents=True, exist_ok=True)
            tmp_csv = part_dir / ".stage.csv"
            pq_path = part_dir / "data.parquet"
            try:
                with tmp_csv.open("w", encoding="utf-8", newline="") as fh:
                    writer = csv.writer(fh)
                    writer.writerow([
                        "timestamp", "session_date", "open", "high", "low",
                        "close", "volume", "volatility_pct", "session_blocked",
                    ])
                    for b in chunk:
                        writer.writerow([
                            b["timestamp"],
                            b["session_date"],
                            b["open"],
                            b["high"],
                            b["low"],
                            b["close"],
                            b["volume"],
                            b["volatility_pct"],
                            "true" if b["session_blocked"] else "false",
                        ])
                csv_esc = tmp_csv.as_posix().replace("'", "''")
                pq_esc = pq_path.as_posix().replace("'", "''")
                con.execute(
                    f"""
                    COPY (
                      SELECT
                        CAST(timestamp AS VARCHAR) AS timestamp,
                        CAST(session_date AS VARCHAR) AS session_date,
                        CAST(open AS DOUBLE) AS open,
                        CAST(high AS DOUBLE) AS high,
                        CAST(low AS DOUBLE) AS low,
                        CAST(close AS DOUBLE) AS close,
                        CAST(volume AS DOUBLE) AS volume,
                        CAST(volatility_pct AS DOUBLE) AS volatility_pct,
                        CAST(session_blocked AS BOOLEAN) AS session_blocked
                      FROM read_csv_auto('{csv_esc}', header=true)
                    ) TO '{pq_esc}' (FORMAT PARQUET, COMPRESSION ZSTD)
                    """
                )
            finally:
                if tmp_csv.exists():
                    tmp_csv.unlink()
            partitions_written.append(str(pq_path))
    finally:
        con.close()

    manifest["parquet_partitions_count"] = len(partitions_written)
    manifest["duckdb_memory_limit"] = memory_limit
    manifest["duckdb_threads"] = threads

    manifest_path = sym_dir / "quality_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {
        "symbol": sym,
        "dataset_sha256": manifest["dataset_sha256"],
        "manifest_path": str(manifest_path),
        "parquet_partitions_count": len(partitions_written),
        "total_valid_bars": manifest["total_valid_bars"],
        "clean_sessions_count": manifest["clean_sessions_count"],
        "blocked_sessions_count": manifest["blocked_sessions_count"],
        "blocked_sessions": manifest["blocked_sessions"],
        "orders_enabled": False,
    }


def iter_clean_bars_chunks(
    store_root: Path,
    symbol: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    columns: tuple[str, ...] | list[str] = DEFAULT_QUERY_COLUMNS,
    chunk_size: int = 10_000,
    exclude_blocked_sessions: bool = True,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = DEFAULT_THREADS,
    boundary_profile: str = "default",
    enforce_embargo: bool = True,
    max_horizon_bars: int | None = None,
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    holdout_policy_path: Path | None = None,
    holdout_audit_log_path: Path | None = None,
) -> Iterator[list[dict[str, Any]]]:
    """Lê Parquet particionado em chunks via DuckDB com projeção de colunas e trava técnica de Holdout/Embargo."""
    if not duckdb_available():
        raise RuntimeError("duckdb não instalado no ambiente Python")
    hardware_budget.enforce_memory_budget(context="market_store:iter_clean_bars_chunks:start")

    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError("symbol deve ser WIN ou WDO")

    req_cols = tuple(str(c).strip() for c in columns)
    if not req_cols or any(c not in ALLOWED_BAR_COLUMNS for c in req_cols):
        raise ValueError(f"Colunas inválidas para projeção Parquet: {req_cols}; permitidas={ALLOWED_BAR_COLUMNS}")

    # 1. Trava técnica de Holdout antes da consulta quando há intervalo solicitado
    if start_date or end_date:
        w0 = start_date or end_date
        w1 = end_date or start_date
        assert w0 is not None and w1 is not None
        holdout_guard.enforce_holdout_read_guard(
            w0,
            w1,
            context=f"market_store.query:{sym}",
            allow_sealed_holdout_once=allow_sealed_holdout_once,
            holdout_audit_reason=holdout_audit_reason,
            boundary_profile=boundary_profile,
            enforce_embargo=enforce_embargo,
            max_horizon_bars=max_horizon_bars,
            policy_path=holdout_policy_path,
            audit_log_path=holdout_audit_log_path,
        )

    # Sempre projeta session_date internamente para validar Holdout por chunk mesmo sem filtro de data
    sql_cols = list(req_cols)
    session_col_added = False
    if "session_date" not in sql_cols:
        sql_cols.append("session_date")
        session_col_added = True
    sd_idx = sql_cols.index("session_date")

    glob_pattern = (store_root / sym / "year=*" / "month=*" / "*.parquet").as_posix().replace("'", "''")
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
    select_sql = ", ".join(sql_cols)
    eff_threads = hardware_budget.clamp_workers(threads)
    eff_chunk = max(100, int(chunk_size))

    con = _connect_duckdb(memory_limit=memory_limit, threads=eff_threads)
    checked_holdout_days: set[str] = set()
    try:
        cursor = con.execute(
            f"""
            SELECT {select_sql}
            FROM read_parquet('{glob_pattern}')
            {where_sql}
            ORDER BY timestamp ASC
            """,
            params,
        )
        while True:
            rows = cursor.fetchmany(eff_chunk)
            if not rows:
                break
            hardware_budget.enforce_memory_budget(context=f"market_store:chunk:{sym}")
            chunk_days = {str(r[sd_idx]) for r in rows if r[sd_idx]}
            new_days = sorted(chunk_days - checked_holdout_days)
            if new_days:
                holdout_guard.enforce_holdout_read_guard(
                    new_days[0],
                    new_days[-1],
                    context=f"market_store.chunk:{sym}",
                    allow_sealed_holdout_once=allow_sealed_holdout_once,
                    holdout_audit_reason=holdout_audit_reason,
                    boundary_profile=boundary_profile,
                    enforce_embargo=enforce_embargo,
                    max_horizon_bars=max_horizon_bars,
                    policy_path=holdout_policy_path,
                    audit_log_path=holdout_audit_log_path,
                )
                checked_holdout_days.update(new_days)

            out_chunk: list[dict[str, Any]] = []
            for r in rows:
                item: dict[str, Any] = {}
                for idx, col_name in enumerate(req_cols):
                    val = r[idx]
                    item[col_name] = str(val) if col_name in {"timestamp", "session_date"} else float(val)
                if not session_col_added and "session_date" in item:
                    item["session_date"] = str(item["session_date"])
                out_chunk.append(item)
            yield out_chunk
    finally:
        con.close()


def query_clean_bars(
    store_root: Path,
    symbol: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    columns: tuple[str, ...] | list[str] = DEFAULT_QUERY_COLUMNS,
    chunk_size: int = 10_000,
    exclude_blocked_sessions: bool = True,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
    threads: int = DEFAULT_THREADS,
    boundary_profile: str = "default",
    enforce_embargo: bool = True,
    max_horizon_bars: int | None = None,
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    holdout_policy_path: Path | None = None,
    holdout_audit_log_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Consulta seletiva em Parquet particionado via DuckDB (chunks, projeção de colunas e trava Holdout/Embargo)."""
    out: list[dict[str, Any]] = []
    for chunk in iter_clean_bars_chunks(
        store_root,
        symbol,
        start_date=start_date,
        end_date=end_date,
        columns=columns,
        chunk_size=chunk_size,
        exclude_blocked_sessions=exclude_blocked_sessions,
        memory_limit=memory_limit,
        threads=threads,
        boundary_profile=boundary_profile,
        enforce_embargo=enforce_embargo,
        max_horizon_bars=max_horizon_bars,
        allow_sealed_holdout_once=allow_sealed_holdout_once,
        holdout_audit_reason=holdout_audit_reason,
        holdout_policy_path=holdout_policy_path,
        holdout_audit_log_path=holdout_audit_log_path,
    ):
        out.extend(chunk)
    return out
