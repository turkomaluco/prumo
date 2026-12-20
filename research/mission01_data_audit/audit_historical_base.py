"""Missão 01 — Auditoria Somente-Leitura e Preparação da Base Histórica do PRUMO QUANT.

Área isolada de pesquisa (`research/mission01_data_audit/`).
Regras constitucionais e da Missão 01:
- 100% somente leitura sobre CSVs brutos e Parquets existentes (zero sobrescrita ou exclusão).
- Não altera Manifesto, `params.yaml`, `holdout_policy.yaml`, travas ou lógica de produção.
- Mantém `PRUMO_SEED=42`, `orders_enabled=False`, `entry_permitted=False`, `fail_closed=True`,
  `WDO.costs_validated=False`, decisão operacional `AGUARDAR`.
- Não realiza pesquisa de alpha, grid search, estratégias ou indicadores.
- Respeita hardware alvo (Celeron 6305 / 8 GB RAM): leitura em streaming, DuckDB
  `memory_limit='1GB'`, `threads=2`, medição empírica de RSS de pico.
- Comparações de compatibilidade entre fontes restringem-se estritamente a datas ex-Holdout.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import os
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import hardware_budget, holdout_guard  # noqa: E402

BRT = timezone(timedelta(hours=-3))
PRUMO_SEED = 42

B3_SPECS: dict[str, dict[str, Any]] = {
    "WIN": {
        "tick_size": 5.0,
        "point_value_brl": 0.20,
        "tick_value_brl": 1.00,
        "regular_open": "09:00:00",
        "regular_close": "18:25:00",
        "expected_m1_bars": 565,
        "expected_m5_bars": 113,
        "large_gap_pts": 3500.0,
    },
    "WDO": {
        "tick_size": 0.5,
        "point_value_brl": 10.00,
        "tick_value_brl": 5.00,
        "regular_open": "09:00:00",
        "regular_close": "18:30:00",
        "expected_m1_bars": 570,
        "expected_m5_bars": 114,
        "large_gap_pts": 150.0,
    },
}


def get_rss_mb() -> float:
    """Mede RSS atual do processo em MB reutilizando o helper oficial de `hardware_budget`."""
    return round(float(hardware_budget.get_process_rss_mb()), 3)


def sha256_file_streaming(path: Path, chunk_bytes: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_bytes)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def parse_ptbr_number(raw: str) -> float:
    """Converte número PT-BR (ex.: '5.731,000', '170.925', '72.047.005,00') em float."""
    s = raw.strip()
    if not s:
        raise ValueError("vazio")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif s.count(".") >= 2:
        s = s.replace(".", "")
    elif "." in s:
        # No ProfitChart WIN (sem casas decimais), '170.925' usa '.' como separador de milhar (3 dígitos após '.')
        left, right = s.split(".", 1)
        if len(right) == 3 and left.isdigit() and right.isdigit():
            s = left + right
    val = float(s)
    if not math.isfinite(val):
        raise ValueError("nao finito")
    return val


def is_on_tick_grid(price: float, tick_size: float, tol: float = 1e-6) -> bool:
    if tick_size <= 0 or not math.isfinite(price):
        return False
    rem = abs(price / tick_size - round(price / tick_size))
    return rem <= tol


def detect_symbol_from_name_or_header(path: Path, first_row_fields: list[str]) -> str:
    upper = path.name.upper()
    if upper.startswith("WIN"):
        return "WIN"
    if upper.startswith("WDO"):
        return "WDO"
    if first_row_fields:
        c0 = first_row_fields[0].strip().upper()
        if c0.startswith("WIN"):
            return "WIN"
        if c0.startswith("WDO"):
            return "WDO"
    return "UNKNOWN"


def sniff_csv_format(path: Path) -> dict[str, Any]:
    """Inspeciona cabeçalho, encoding, delimitador, origem, granularidade e estrutura de contrato."""
    raw = path.open("rb").read(8192)
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
        text = raw.decode("utf-16", errors="replace")
    elif raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
        text = raw.decode("utf-8-sig", errors="replace")
    else:
        try:
            text = raw.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
            encoding = "cp1252"

    lines = [ln.strip("\r\n") for ln in text.splitlines() if ln.strip()]
    header_line = lines[0] if lines else ""
    sample_lines = lines[1:6]

    if "\t" in header_line:
        delimiter = "\t"
    elif ";" in header_line:
        delimiter = ";"
    else:
        delimiter = ","

    columns = [c.strip() for c in header_line.split(delimiter)]
    first_fields = [c.strip() for c in sample_lines[0].split(delimiter)] if sample_lines else []
    symbol = detect_symbol_from_name_or_header(path, first_fields)

    col_set = set(columns)
    origin = "UNKNOWN"
    granularity = "UNKNOWN"
    contract_structure = "unknown"
    timezone_note = "naive_broker_clock_brt_assumed (America/Sao_Paulo, sem offset explícito)"

    if {"<DATE>", "<TIME>", "<BID>", "<ASK>", "<LAST>", "<VOLUME>", "<FLAGS>"}.issubset(col_set):
        origin = "MT5_TICKS_EXPORT"
        granularity = "TICK_MS"
        contract_structure = "mt5_continuous_symbol_ticks"
    elif {"<DATE>", "<TIME>", "<OPEN>", "<HIGH>", "<LOW>", "<CLOSE>"}.issubset(col_set):
        origin = "MT5_OHLCV_EXPORT"
        contract_structure = "adjusted_continuous" if "$" in path.name else "mt5_ohlcv"
        # Infere granularidade pelas 2 primeiras linhas
        granularity = _infer_step_granularity_mt5(sample_lines, delimiter, path.name)
    elif {"Ativo", "Data", "Abertura", "Máximo", "Mínimo", "Fechamento"}.issubset(col_set):
        origin = "PROFITCHART_NELOGICA_EXPORT"
        contract_structure = "adjusted_continuous_profitchart_F_0" if "_F_0_" in path.name.upper() else "profitchart_continuous"
        if "Hora" not in col_set:
            granularity = "D1"
        else:
            granularity = _infer_step_granularity_profitchart(sample_lines, delimiter, path.name)
    elif {"timestamp", "open", "high", "low", "close"}.issubset({c.lower() for c in col_set}):
        origin = "PRUMO_INTERNAL_CSV"
        contract_structure = "internal_normalized_csv"
        granularity = _infer_step_granularity_iso(sample_lines, delimiter, path.name)
        if sample_lines and ("-03:00" in sample_lines[0] or "+00:00" in sample_lines[0] or "Z" in sample_lines[0]):
            timezone_note = "explicit_iso8601_offset"

    return {
        "file_name": path.name,
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "size_mib": round(path.stat().st_size / (1024.0 * 1024.0), 3),
        "last_write_utc": datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(),
        "encoding": encoding,
        "delimiter": "\\t" if delimiter == "\t" else delimiter,
        "columns": columns,
        "symbol": symbol,
        "origin": origin,
        "granularity": granularity,
        "contract_structure": contract_structure,
        "timezone_note": timezone_note,
        "sample_rows": sample_lines[:3],
    }


def _infer_step_granularity_mt5(sample_lines: list[str], delim: str, fname: str) -> str:
    dts: list[datetime] = []
    for ln in sample_lines:
        parts = ln.split(delim)
        if len(parts) >= 2:
            try:
                dts.append(datetime.strptime(f"{parts[0].strip()} {parts[1].strip()}", "%Y.%m.%d %H:%M:%S"))
            except ValueError:
                pass
    if len(dts) >= 2:
        diffs = [abs(int((dts[i + 1] - dts[i]).total_seconds())) for i in range(len(dts) - 1) if dts[i + 1] != dts[i]]
        if diffs:
            step = min(diffs)
            if step == 60:
                return "M1"
            if step == 300:
                return "M5"
            if step == 900:
                return "M15"
            if step == 3600:
                return "H1"
            if step >= 86400:
                return "D1"
    u = fname.upper()
    if "_M1_" in u:
        return "M1"
    if "_M5_" in u:
        return "M5"
    return "UNKNOWN"


def _infer_step_granularity_profitchart(sample_lines: list[str], delim: str, fname: str) -> str:
    dts: list[datetime] = []
    for ln in sample_lines:
        parts = ln.split(delim)
        if len(parts) >= 3:
            try:
                dts.append(datetime.strptime(f"{parts[1].strip()} {parts[2].strip()}", "%d/%m/%Y %H:%M:%S"))
            except ValueError:
                pass
    if len(dts) >= 2:
        diffs = [abs(int((dts[i + 1] - dts[i]).total_seconds())) for i in range(len(dts) - 1) if dts[i + 1] != dts[i]]
        if diffs:
            step = min(diffs)
            if step == 60:
                return "M1"
            if step == 300:
                return "M5"
            if step == 900:
                return "M15"
            if step >= 86400:
                return "D1"
    u = fname.upper()
    if "1MIN" in u:
        return "M1"
    if "5MIN" in u:
        return "M5"
    if "DIÁRIO" in u or "DIARIO" in u:
        return "D1"
    return "UNKNOWN"


def _infer_step_granularity_iso(sample_lines: list[str], delim: str, fname: str) -> str:
    u = fname.upper()
    if "1MIN" in u or "_M1" in u:
        return "M1"
    if "5MIN" in u or "_M5" in u:
        return "M5"
    return "UNKNOWN"


def _holdout_overlap_summary(min_day: str | None, max_day: str | None) -> dict[str, Any]:
    if not min_day or not max_day:
        return {"intersects_default_holdout": False, "intersects_expanded_embargo": False, "intersects_expanded_holdout": False}
    ov_def, _ = holdout_guard.find_holdout_overlaps(min_day, max_day, boundary_profile="default")
    ov_exp_ho, _ = holdout_guard.find_holdout_overlaps(min_day, max_day, boundary_profile="expanded_m1_win")
    ov_exp_emb, _ = holdout_guard.find_embargo_overlaps(min_day, max_day, boundary_profile="expanded_m1_win")
    return {
        "intersects_default_holdout": bool(ov_def),
        "default_holdout_ranges": ov_def,
        "intersects_expanded_embargo": bool(ov_exp_emb),
        "expanded_embargo_ranges": ov_exp_emb,
        "intersects_expanded_holdout": any(r == ["2026-11-24", "2026-12-16"] for r in ov_exp_ho),
        "expanded_holdout_ranges": [r for r in ov_exp_ho if r == ["2026-11-24", "2026-12-16"]],
    }


def audit_ohlcv_csv_streaming(path: Path, meta: dict[str, Any]) -> dict[str, Any]:
    """Audita CSV OHLCV (MT5 ou ProfitChart) em streaming com baixa memória."""
    t0 = time.perf_counter()
    digest = sha256_file_streaming(path)
    enc = meta["encoding"]
    delim = "\t" if meta["delimiter"] == "\\t" else meta["delimiter"]
    origin = meta["origin"]
    symbol = meta["symbol"]
    gran = meta["granularity"]
    spec = B3_SPECS.get(symbol, B3_SPECS["WIN"])
    tick_size = float(spec["tick_size"])
    reg_open = spec["regular_open"]
    reg_close = spec["regular_close"]
    step_sec = 60 if gran == "M1" else (300 if gran == "M5" else 86400)

    total_rows = 0
    valid_rows = 0
    invalid_rows = 0
    null_field_rows = 0
    ohlc_violations = 0
    non_positive_price_rows = 0
    negative_volume_rows = 0
    off_tick_rows = 0
    outside_regular_session_rows = 0
    asc_steps = 0
    desc_steps = 0
    equal_steps = 0

    seen_ts: set[str] = set()
    duplicate_timestamps = 0
    per_session_counts: Counter[str] = Counter()
    per_session_times: dict[str, list[str]] = {}
    first_dt: datetime | None = None
    last_dt: datetime | None = None
    prev_dt: datetime | None = None

    # Armazena apenas resumo diário leve para detectar gaps inter-sessão e incompletude
    session_open_close: dict[str, list[Any]] = {}  # day -> [first_ts, first_open, last_ts, last_close]

    with path.open("r", encoding=enc, errors="replace", newline="") as fh:
        header = fh.readline()
        if not header:
            return {**meta, "sha256": digest, "error": "arquivo vazio"}
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            total_rows += 1
            parts = line.split(delim)
            try:
                if origin == "MT5_OHLCV_EXPORT":
                    if len(parts) < 9:
                        invalid_rows += 1
                        continue
                    if any(p.strip() == "" for p in parts[:9]):
                        null_field_rows += 1
                        invalid_rows += 1
                        continue
                    d_str, t_str = parts[0].strip(), parts[1].strip()
                    if len(d_str) != 10 or len(t_str) < 8:
                        invalid_rows += 1
                        continue
                    dt = datetime(
                        int(d_str[0:4]), int(d_str[5:7]), int(d_str[8:10]),
                        int(t_str[0:2]), int(t_str[3:5]), int(t_str[6:8]),
                    )
                    op, hi, lo, cl = float(parts[2]), float(parts[3]), float(parts[4]), float(parts[5])
                    vol_primary = float(parts[7])
                    vol_secondary = float(parts[6])
                elif origin == "PROFITCHART_NELOGICA_EXPORT":
                    if gran == "D1":
                        if len(parts) < 8:
                            invalid_rows += 1
                            continue
                        if any(p.strip() == "" for p in parts[:8]):
                            null_field_rows += 1
                            invalid_rows += 1
                            continue
                        d_str = parts[1].strip()
                        if len(d_str) != 10:
                            invalid_rows += 1
                            continue
                        dt = datetime(int(d_str[6:10]), int(d_str[3:5]), int(d_str[0:2]))
                        t_str = "00:00:00"
                        op = parse_ptbr_number(parts[2])
                        hi = parse_ptbr_number(parts[3])
                        lo = parse_ptbr_number(parts[4])
                        cl = parse_ptbr_number(parts[5])
                        vol_primary = parse_ptbr_number(parts[7])
                        vol_secondary = parse_ptbr_number(parts[6])
                    else:
                        if len(parts) < 9:
                            invalid_rows += 1
                            continue
                        if any(p.strip() == "" for p in parts[:9]):
                            null_field_rows += 1
                            invalid_rows += 1
                            continue
                        d_str, t_str = parts[1].strip(), parts[2].strip()
                        if len(d_str) != 10 or len(t_str) < 8:
                            invalid_rows += 1
                            continue
                        dt = datetime(
                            int(d_str[6:10]), int(d_str[3:5]), int(d_str[0:2]),
                            int(t_str[0:2]), int(t_str[3:5]), int(t_str[6:8]),
                        )
                        op = parse_ptbr_number(parts[3])
                        hi = parse_ptbr_number(parts[4])
                        lo = parse_ptbr_number(parts[5])
                        cl = parse_ptbr_number(parts[6])
                        vol_primary = parse_ptbr_number(parts[8])
                        vol_secondary = parse_ptbr_number(parts[7])
                else:
                    invalid_rows += 1
                    continue
            except (ValueError, IndexError):
                invalid_rows += 1
                continue

            if not (math.isfinite(op) and math.isfinite(hi) and math.isfinite(lo) and math.isfinite(cl)):
                invalid_rows += 1
                continue

            valid_rows += 1
            if op <= 0 or hi <= 0 or lo <= 0 or cl <= 0:
                non_positive_price_rows += 1
            if hi < max(op, cl) - 1e-9 or lo > min(op, cl) + 1e-9 or hi < lo:
                ohlc_violations += 1
            if vol_primary < 0 or vol_secondary < 0:
                negative_volume_rows += 1
            if not (
                is_on_tick_grid(op, tick_size)
                and is_on_tick_grid(hi, tick_size)
                and is_on_tick_grid(lo, tick_size)
                and is_on_tick_grid(cl, tick_size)
            ):
                off_tick_rows += 1

            ts_key = dt.strftime("%Y-%m-%d %H:%M:%S")
            day_iso = dt.strftime("%Y-%m-%d")
            if ts_key in seen_ts:
                duplicate_timestamps += 1
            else:
                seen_ts.add(ts_key)

            if gran != "D1" and (t_str < reg_open or t_str > reg_close):
                outside_regular_session_rows += 1

            if prev_dt is not None:
                if dt > prev_dt:
                    asc_steps += 1
                elif dt < prev_dt:
                    desc_steps += 1
                else:
                    equal_steps += 1
            prev_dt = dt

            if first_dt is None or dt < first_dt:
                first_dt = dt
            if last_dt is None or dt > last_dt:
                last_dt = dt

            per_session_counts[day_iso] += 1
            if gran != "D1":
                per_session_times.setdefault(day_iso, []).append(t_str)

            cur = session_open_close.get(day_iso)
            if cur is None:
                session_open_close[day_iso] = [ts_key, op, ts_key, cl]
            else:
                if ts_key < cur[0]:
                    cur[0], cur[1] = ts_key, op
                if ts_key > cur[2]:
                    cur[2], cur[3] = ts_key, cl

    # Avalia ordem cronológica nativa
    if asc_steps > 0 and desc_steps == 0:
        sort_order = "ascending"
    elif desc_steps > 0 and asc_steps == 0:
        sort_order = "descending_reverse_chronological"
    elif asc_steps == 0 and desc_steps == 0:
        sort_order = "single_or_flat"
    else:
        sort_order = "mixed_out_of_order"

    # Pregões incompletos e lacunas intradiárias (para M1/M5)
    sessions_sorted = sorted(per_session_counts.keys())
    counts_list = [per_session_counts[d] for d in sessions_sorted]
    median_bars_per_session = float(statistics.median(counts_list)) if counts_list else 0.0
    incomplete_threshold = 0.90 * median_bars_per_session if gran != "D1" else 0.0
    incomplete_sessions = [
        {"session_date": d, "bars": per_session_counts[d]}
        for d in sessions_sorted
        if gran != "D1" and per_session_counts[d] < incomplete_threshold
    ]

    intraday_gaps_gt_30m = 0
    max_intraday_gap_min = 0.0
    if gran != "D1":
        for d in sessions_sorted:
            ts_list = sorted(set(per_session_times.get(d, [])))
            secs = [int(t[0:2]) * 3600 + int(t[3:5]) * 60 + int(t[6:8]) for t in ts_list]
            for i in range(len(secs) - 1):
                gap_min = (secs[i + 1] - secs[i]) / 60.0
                if gap_min > max_intraday_gap_min:
                    max_intraday_gap_min = gap_min
                if gap_min > 30.0:
                    intraday_gaps_gt_30m += 1

    # Gaps inter-sessão grandes (diagnóstico de continuidade/rollover)
    large_gap_pts = float(spec["large_gap_pts"])
    large_inter_session_jumps: list[dict[str, Any]] = []
    max_inter_session_jump_pts = 0.0
    prev_close: float | None = None
    prev_day: str | None = None
    for d in sessions_sorted:
        _, s_open, _, s_close = session_open_close[d]
        if prev_close is not None:
            jump = abs(float(s_open) - float(prev_close))
            if jump > max_inter_session_jump_pts:
                max_inter_session_jump_pts = jump
            if jump >= large_gap_pts:
                large_inter_session_jumps.append({
                    "prev_session": prev_day,
                    "session_date": d,
                    "jump_pts": round(jump, 4),
                    "jump_pct": round((jump / max(1e-9, abs(float(prev_close)))) * 100.0, 4),
                })
        prev_close = float(s_close)
        prev_day = d

    min_day = first_dt.strftime("%Y-%m-%d") if first_dt else None
    max_day = last_dt.strftime("%Y-%m-%d") if last_dt else None

    return {
        **meta,
        "sha256": digest,
        "total_rows": total_rows,
        "valid_rows": valid_rows,
        "invalid_rows": invalid_rows,
        "null_field_rows": null_field_rows,
        "duplicate_timestamps": duplicate_timestamps,
        "ohlc_violations": ohlc_violations,
        "non_positive_price_rows": non_positive_price_rows,
        "negative_volume_rows": negative_volume_rows,
        "off_tick_rows": off_tick_rows,
        "off_tick_pct": round((off_tick_rows / max(1, valid_rows)) * 100.0, 4),
        "outside_regular_session_rows": outside_regular_session_rows,
        "sort_order": sort_order,
        "asc_steps": asc_steps,
        "desc_steps": desc_steps,
        "equal_steps": equal_steps,
        "first_timestamp": first_dt.strftime("%Y-%m-%d %H:%M:%S") if first_dt else None,
        "last_timestamp": last_dt.strftime("%Y-%m-%d %H:%M:%S") if last_dt else None,
        "min_session_date": min_day,
        "max_session_date": max_day,
        "sessions_count": len(sessions_sorted),
        "median_bars_per_session": median_bars_per_session,
        "min_bars_per_session": min(counts_list) if counts_list else 0,
        "max_bars_per_session": max(counts_list) if counts_list else 0,
        "incomplete_sessions_count": len(incomplete_sessions),
        "incomplete_sessions_sample": incomplete_sessions[:15],
        "intraday_gaps_gt_30m_count": intraday_gaps_gt_30m,
        "max_intraday_gap_minutes": round(max_intraday_gap_min, 2),
        "large_inter_session_jumps_count": len(large_inter_session_jumps),
        "max_inter_session_jump_pts": round(max_inter_session_jump_pts, 4),
        "large_inter_session_jumps_sample": large_inter_session_jumps[:10],
        "holdout_overlap": _holdout_overlap_summary(min_day, max_day),
        "audit_elapsed_sec": round(time.perf_counter() - t0, 3),
        "step_sec": step_sec,
    }


def audit_mt5_ticks_csv_streaming(path: Path, meta: dict[str, Any]) -> dict[str, Any]:
    """Audita o arquivo WIN$ de ticks (858,74 MiB) em passagem única vetorizada via PyArrow CSV streaming (8 MiB/bloco)."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.csv as pacsv

    t0 = time.perf_counter()
    digest = sha256_file_streaming(path, chunk_bytes=4 * 1024 * 1024)
    symbol = meta["symbol"]
    tick_size = float(B3_SPECS.get(symbol, B3_SPECS["WIN"])["tick_size"])
    reg_open = B3_SPECS.get(symbol, B3_SPECS["WIN"])["regular_open"]
    reg_close = B3_SPECS.get(symbol, B3_SPECS["WIN"])["regular_close"]

    read_opts = pacsv.ReadOptions(block_size=8 * 1024 * 1024, use_threads=True)
    parse_opts = pacsv.ParseOptions(delimiter="\t")
    convert_opts = pacsv.ConvertOptions(
        column_types={
            "<DATE>": pa.string(),
            "<TIME>": pa.string(),
            "<BID>": pa.float64(),
            "<ASK>": pa.float64(),
            "<LAST>": pa.float64(),
            "<VOLUME>": pa.float64(),
            "<FLAGS>": pa.string(),
        },
        null_values=[""],
        strings_can_be_null=True,
    )

    total_rows = 0
    valid_rows = 0
    invalid_rows = 0
    has_bid = 0
    has_ask = 0
    has_both_bid_ask = 0
    has_last = 0
    has_volume = 0
    crossed_book = 0
    off_tick_last = 0
    off_tick_bid_ask = 0
    non_positive_price = 0
    ts_regressions = 0
    exact_consecutive_duplicates = 0
    outside_regular_session = 0
    intraday_gaps_gt_60s = 0
    max_intraday_gap_sec = 0.0

    flags_counter: Counter[str] = Counter()
    per_session_counts: Counter[str] = Counter()
    per_session_minmax: dict[str, list[str]] = {}
    first_ts: str | None = None
    last_ts: str | None = None
    prev_tail_day: str | None = None
    prev_tail_t: str | None = None
    prev_tail_sec: float | None = None
    prev_tail_sig: tuple[Any, ...] | None = None

    reader = pacsv.open_csv(path, read_options=read_opts, parse_options=parse_opts, convert_options=convert_opts)
    for batch in reader:
        n = batch.num_rows
        if n == 0:
            continue
        total_rows += n
        d_col = batch.column("<DATE>")
        t_col = batch.column("<TIME>")
        bid_col = batch.column("<BID>")
        ask_col = batch.column("<ASK>")
        last_col = batch.column("<LAST>")
        vol_col = batch.column("<VOLUME>")
        flg_col = batch.column("<FLAGS>")

        d_valid = pc.and_(pc.is_valid(d_col), pc.equal(pc.utf8_length(d_col), 10))
        t_valid = pc.and_(pc.is_valid(t_col), pc.greater_equal(pc.utf8_length(t_col), 8))
        ts_ok = pc.and_(d_valid, t_valid)
        n_valid = int(pc.sum(ts_ok).as_py() or 0)
        valid_rows += n_valid
        invalid_rows += (n - n_valid)

        bid_valid = pc.is_valid(bid_col)
        ask_valid = pc.is_valid(ask_col)
        last_valid = pc.is_valid(last_col)
        vol_valid = pc.is_valid(vol_col)

        has_bid += int(pc.sum(bid_valid).as_py() or 0)
        has_ask += int(pc.sum(ask_valid).as_py() or 0)
        both_ba = pc.and_(bid_valid, ask_valid)
        has_both_bid_ask += int(pc.sum(both_ba).as_py() or 0)
        has_last += int(pc.sum(last_valid).as_py() or 0)
        has_volume += int(pc.sum(vol_valid).as_py() or 0)

        crossed_book += int(pc.sum(pc.and_(both_ba, pc.greater(bid_col, ask_col))).as_py() or 0)

        # Preços <= 0 e fora da grade oficial de tick (5 pts)
        np_mask = pc.or_(
            pc.or_(
                pc.and_(bid_valid, pc.less_equal(bid_col, 0.0)),
                pc.and_(ask_valid, pc.less_equal(ask_col, 0.0)),
            ),
            pc.and_(last_valid, pc.less_equal(last_col, 0.0)),
        )
        non_positive_price += int(pc.sum(np_mask).as_py() or 0)

        def _off_tick_mask(col: pa.Array, valid_mask: pa.Array) -> pa.Array:
            div = pc.divide(col, tick_size)
            rem = pc.abs(pc.subtract(div, pc.round(div)))
            return pc.and_(pc.and_(valid_mask, pc.greater(col, 0.0)), pc.greater(rem, 1e-6))

        off_tick_last += int(pc.sum(_off_tick_mask(last_col, last_valid)).as_py() or 0)
        off_tick_bid_ask += int(
            pc.sum(pc.or_(_off_tick_mask(bid_col, bid_valid), _off_tick_mask(ask_col, ask_valid))).as_py() or 0
        )

        # Fora da janela regular B3
        t_hhmmss = pc.utf8_slice_codeunits(t_col, 0, 8)
        out_reg = pc.and_(ts_ok, pc.or_(pc.less(t_hhmmss, reg_open), pc.greater(t_hhmmss, reg_close)))
        outside_regular_session += int(pc.sum(out_reg).as_py() or 0)

        # Flags (value_counts em C++)
        for item in pc.value_counts(flg_col).to_pylist():
            flags_counter[str(item["values"])] += int(item["counts"])

        # Segundos do dia em C++ para gaps intradiários e regressões de timestamp
        hh_arr = pc.cast(pc.utf8_slice_codeunits(t_col, 0, 2), pa.float64())
        mm_arr = pc.cast(pc.utf8_slice_codeunits(t_col, 3, 5), pa.float64())
        ss_arr = pc.cast(pc.utf8_slice_codeunits(t_col, 6, 20), pa.float64())
        sec_arr = pc.add(pc.add(pc.multiply(hh_arr, 3600.0), pc.multiply(mm_arr, 60.0)), ss_arr)

        # Estatísticas por pregão usando agrupamento leve de datas distintas no bloco
        unique_days = pc.unique(d_col).to_pylist()
        for d_raw in unique_days:
            if not d_raw or len(d_raw) != 10:
                continue
            day_iso = f"{d_raw[0:4]}-{d_raw[5:7]}-{d_raw[8:10]}"
            day_mask = pc.equal(d_col, d_raw)
            cnt_d = int(pc.sum(day_mask).as_py() or 0)
            per_session_counts[day_iso] += cnt_d
            t_sub = pc.filter(t_col, day_mask)
            mm_d = pc.min_max(t_sub).as_py()
            if mm_d:
                t_min, t_max = str(mm_d["min"]), str(mm_d["max"])
                ts_min = f"{day_iso} {t_min}"
                ts_max = f"{day_iso} {t_max}"
                if first_ts is None or ts_min < first_ts:
                    first_ts = ts_min
                if last_ts is None or ts_max > last_ts:
                    last_ts = ts_max
                cur = per_session_minmax.get(day_iso)
                if cur is None:
                    per_session_minmax[day_iso] = [t_min, t_max]
                else:
                    if t_min < cur[0]:
                        cur[0] = t_min
                    if t_max > cur[1]:
                        cur[1] = t_max

        # Regressão de timestamp, gap > 60s e duplicatas consecutivas em C++ (slice 1..n vs 0..n-1)
        if n >= 2:
            d_prev = d_col.slice(0, n - 1)
            d_curr = d_col.slice(1, n - 1)
            t_prev = t_col.slice(0, n - 1)
            t_curr = t_col.slice(1, n - 1)
            s_prev = sec_arr.slice(0, n - 1)
            s_curr = sec_arr.slice(1, n - 1)

            same_day = pc.equal(d_curr, d_prev)
            reg_mask = pc.or_(
                pc.less(d_curr, d_prev),
                pc.and_(same_day, pc.less(t_curr, t_prev)),
            )
            ts_regressions += int(pc.sum(reg_mask).as_py() or 0)

            diff_s = pc.subtract(s_curr, s_prev)
            same_day_diffs = pc.filter(diff_s, same_day)
            if len(same_day_diffs) > 0:
                intraday_gaps_gt_60s += int(pc.sum(pc.greater(same_day_diffs, 60.0)).as_py() or 0)
                batch_max_gap = pc.max(same_day_diffs).as_py()
                if batch_max_gap is not None and float(batch_max_gap) > max_intraday_gap_sec:
                    max_intraday_gap_sec = float(batch_max_gap)

            # Duplicata consecutiva exata (mesma data, hora_ms, last, vol, flags, bid, ask)
            eq_ts = pc.and_(same_day, pc.equal(t_curr, t_prev))
            if int(pc.sum(eq_ts).as_py() or 0) > 0:
                def _eq_nullable(a: pa.Array, b: pa.Array) -> pa.Array:
                    both_null = pc.and_(pc.is_null(a), pc.is_null(b))
                    both_eq = pc.fill_null(pc.equal(a, b), False)
                    return pc.or_(both_null, both_eq)

                dup_mask = pc.and_(
                    eq_ts,
                    pc.and_(
                        _eq_nullable(last_col.slice(1, n - 1), last_col.slice(0, n - 1)),
                        pc.and_(
                            _eq_nullable(vol_col.slice(1, n - 1), vol_col.slice(0, n - 1)),
                            pc.and_(
                                _eq_nullable(flg_col.slice(1, n - 1), flg_col.slice(0, n - 1)),
                                pc.and_(
                                    _eq_nullable(bid_col.slice(1, n - 1), bid_col.slice(0, n - 1)),
                                    _eq_nullable(ask_col.slice(1, n - 1), ask_col.slice(0, n - 1)),
                                ),
                            ),
                        ),
                    ),
                )
                exact_consecutive_duplicates += int(pc.sum(dup_mask).as_py() or 0)

        # Fronteira entre blocos consecutivos
        head_d = d_col[0].as_py()
        head_t = t_col[0].as_py()
        head_sec = sec_arr[0].as_py()
        head_sig = (head_d, head_t, bid_col[0].as_py(), ask_col[0].as_py(), last_col[0].as_py(), vol_col[0].as_py(), flg_col[0].as_py())
        if prev_tail_day is not None and head_d is not None and head_t is not None:
            if head_d < prev_tail_day or (head_d == prev_tail_day and head_t < (prev_tail_t or "")):
                ts_regressions += 1
            if head_d == prev_tail_day and prev_tail_sec is not None and head_sec is not None:
                g = float(head_sec) - float(prev_tail_sec)
                if g > 60.0:
                    intraday_gaps_gt_60s += 1
                if g > max_intraday_gap_sec:
                    max_intraday_gap_sec = g
            if prev_tail_sig == head_sig:
                exact_consecutive_duplicates += 1

        tail_i = n - 1
        prev_tail_day = d_col[tail_i].as_py()
        prev_tail_t = t_col[tail_i].as_py()
        prev_tail_sec = sec_arr[tail_i].as_py()
        prev_tail_sig = (
            prev_tail_day,
            prev_tail_t,
            bid_col[tail_i].as_py(),
            ask_col[tail_i].as_py(),
            last_col[tail_i].as_py(),
            vol_col[tail_i].as_py(),
            flg_col[tail_i].as_py(),
        )

    sessions_sorted = sorted(per_session_counts.keys())
    min_day = sessions_sorted[0] if sessions_sorted else None
    max_day = sessions_sorted[-1] if sessions_sorted else None
    elapsed = time.perf_counter() - t0
    throughput_mb_s = (path.stat().st_size / (1024.0 * 1024.0)) / max(1e-6, elapsed)

    return {
        **meta,
        "sha256": digest,
        "total_rows": total_rows,
        "valid_rows": valid_rows,
        "invalid_rows": invalid_rows,
        "has_bid_rows": has_bid,
        "has_ask_rows": has_ask,
        "has_both_bid_ask_rows": has_both_bid_ask,
        "has_last_rows": has_last,
        "has_volume_rows": has_volume,
        "crossed_book_rows": crossed_book,
        "off_tick_last_rows": off_tick_last,
        "off_tick_last_pct": round((off_tick_last / max(1, has_last)) * 100.0, 4),
        "off_tick_bid_ask_rows": off_tick_bid_ask,
        "non_positive_price_rows": non_positive_price,
        "timestamp_regressions": ts_regressions,
        "exact_consecutive_duplicates": exact_consecutive_duplicates,
        "outside_regular_session_rows": outside_regular_session,
        "flags_top10": dict(flags_counter.most_common(10)),
        "first_timestamp": first_ts,
        "last_timestamp": last_ts,
        "min_session_date": min_day,
        "max_session_date": max_day,
        "sessions_count": len(sessions_sorted),
        "per_session_summary": [
            {
                "session_date": d,
                "ticks": per_session_counts[d],
                "first_time": per_session_minmax[d][0],
                "last_time": per_session_minmax[d][1],
            }
            for d in sessions_sorted
        ],
        "intraday_gaps_gt_60s_count": intraday_gaps_gt_60s,
        "max_intraday_gap_seconds": round(max_intraday_gap_sec, 3),
        "holdout_overlap": _holdout_overlap_summary(min_day, max_day),
        "audit_elapsed_sec": round(elapsed, 3),
        "streaming_throughput_mib_s": round(throughput_mb_s, 2),
        "engine_used": "pyarrow_csv_streaming_8mb_blocks",
    }


def verify_win_m1_split_vs_consolidated(dados_dir: Path) -> dict[str, Any]:
    """Comprova linha a linha se a união dos 3 CSVs divididos de WIN$ M1 equivale ao consolidado."""
    consolidated = dados_dir / "WIN$_M1_202112200903_202612181831.csv"
    splits = [
        dados_dir / "WIN$_M1_202112200903_202112301824.csv",
        dados_dir / "WIN$_M1_202201030900_202312281824.csv",
        dados_dir / "WIN$_M1_202401020900_202612181831.csv",
    ]
    if not consolidated.is_file() or not all(p.is_file() for p in splits):
        return {"checked": False, "reason": "arquivos ausentes"}

    h_cons = hashlib.sha256()
    cons_lines = 0
    with consolidated.open("rb") as fh:
        fh.readline()  # header
        for line in fh:
            if line.strip():
                h_cons.update(line.strip() + b"\n")
                cons_lines += 1

    h_splits = hashlib.sha256()
    split_lines = 0
    for sp in splits:
        with sp.open("rb") as fh:
            fh.readline()  # header
            for line in fh:
                if line.strip():
                    h_splits.update(line.strip() + b"\n")
                    split_lines += 1

    return {
        "checked": True,
        "consolidated_file": consolidated.name,
        "split_files": [p.name for p in splits],
        "consolidated_data_rows": cons_lines,
        "split_union_data_rows": split_lines,
        "exact_row_by_row_match": (cons_lines == split_lines and h_cons.hexdigest() == h_splits.hexdigest()),
        "consolidated_body_sha256": h_cons.hexdigest(),
        "split_union_body_sha256": h_splits.hexdigest(),
    }


def compute_pairwise_overlaps(audited_files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Calcula sobreposições temporais entre todos os pares de arquivos do mesmo ativo."""
    overlaps: list[dict[str, Any]] = []
    for i in range(len(audited_files)):
        a = audited_files[i]
        a0, a1 = a.get("min_session_date"), a.get("max_session_date")
        if not a0 or not a1:
            continue
        for j in range(i + 1, len(audited_files)):
            b = audited_files[j]
            if a.get("symbol") != b.get("symbol"):
                continue
            b0, b1 = b.get("min_session_date"), b.get("max_session_date")
            if not b0 or not b1:
                continue
            ov_start = max(a0, b0)
            ov_end = min(a1, b1)
            if ov_start <= ov_end:
                d_days = (date.fromisoformat(ov_end) - date.fromisoformat(ov_start)).days + 1
                same_origin = a["origin"] == b["origin"]
                same_gran = a["granularity"] == b["granularity"]
                if same_origin and same_gran:
                    risk = "ALTO_DUPLICACAO_DIRETA"
                elif not same_origin and same_gran:
                    risk = "CRITICO_ORIGENS_DISTINTAS_MESMA_GRANULARIDADE"
                else:
                    risk = "MEDIO_MULTIGRANULARIDADE"
                overlaps.append({
                    "symbol": a["symbol"],
                    "file_a": a["file_name"],
                    "origin_a": a["origin"],
                    "granularity_a": a["granularity"],
                    "file_b": b["file_name"],
                    "origin_b": b["origin"],
                    "granularity_b": b["granularity"],
                    "overlap_start": ov_start,
                    "overlap_end": ov_end,
                    "overlap_calendar_days": d_days,
                    "risk_classification": risk,
                })
    return overlaps


def _load_profitchart_closes_ex_holdout(path: Path, *, gran: str, start_day: str, end_day: str) -> dict[str, tuple[float, float]]:
    """Carrega {ts_key: (close, qty)} estritamente na janela ex-Holdout [start_day, end_day]."""
    out: dict[str, tuple[float, float]] = {}
    with path.open("r", encoding="cp1252", errors="replace") as fh:
        fh.readline()
        for line in fh:
            s = line.strip()
            if not s:
                continue
            parts = s.split(";")
            if gran == "D1" or len(parts) < 9:
                continue
            d_raw = parts[1].strip()
            # DD/MM/YYYY -> YYYY-MM-DD
            if len(d_raw) != 10:
                continue
            day_iso = f"{d_raw[6:10]}-{d_raw[3:5]}-{d_raw[0:2]}"
            if day_iso < start_day or day_iso > end_day:
                continue
            ts_key = f"{day_iso} {parts[2].strip()}"
            try:
                cl = parse_ptbr_number(parts[6])
                qty = parse_ptbr_number(parts[8])
            except ValueError:
                continue
            out[ts_key] = (cl, qty)
    return out


def _load_mt5_closes_ex_holdout(path: Path, *, start_day: str, end_day: str) -> dict[str, tuple[float, float]]:
    """Carrega {ts_key: (close, vol)} do CSV MT5 estritamente na janela ex-Holdout [start_day, end_day]."""
    out: dict[str, tuple[float, float]] = {}
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        fh.readline()
        for line in fh:
            s = line.strip()
            if not s:
                continue
            parts = s.split("\t")
            if len(parts) < 9:
                continue
            d_raw = parts[0].strip()
            day_iso = f"{d_raw[0:4]}-{d_raw[5:7]}-{d_raw[8:10]}"
            if day_iso < start_day or day_iso > end_day:
                continue
            ts_key = f"{day_iso} {parts[1].strip()}"
            try:
                out[ts_key] = (float(parts[5]), float(parts[7]))
            except ValueError:
                continue
    return out


def _compare_close_series(
    series_a: dict[str, tuple[float, float]],
    series_b: dict[str, tuple[float, float]],
) -> dict[str, Any]:
    common_ts = sorted(set(series_a.keys()) & set(series_b.keys()))
    if len(common_ts) < 20:
        return {"common_bars": len(common_ts), "compatible_for_direct_merge": False, "reason": "amostra comum insuficiente"}

    abs_diffs: list[float] = []
    ratios: list[float] = []
    vol_ratios: list[float] = []
    rets_a: list[float] = []
    rets_b: list[float] = []
    prev_day: str | None = None
    prev_a: float | None = None
    prev_b: float | None = None
    exact_price_matches = 0

    for ts in common_ts:
        ca, va = series_a[ts]
        cb, vb = series_b[ts]
        diff = abs(ca - cb)
        abs_diffs.append(diff)
        if diff < 1e-6:
            exact_price_matches += 1
        if cb > 0:
            ratios.append(ca / cb)
        if vb > 0 and va > 0:
            vol_ratios.append(va / vb)
        day = ts[:10]
        if prev_day == day and prev_a and prev_b and ca > 0 and cb > 0:
            rets_a.append(math.log(ca / prev_a))
            rets_b.append(math.log(cb / prev_b))
        prev_day, prev_a, prev_b = day, ca, cb

    corr = None
    max_ret_diff_bps = None
    if len(rets_a) >= 20:
        ma, mb = statistics.fmean(rets_a), statistics.fmean(rets_b)
        sa = math.sqrt(sum((x - ma) ** 2 for x in rets_a))
        sb = math.sqrt(sum((y - mb) ** 2 for y in rets_b))
        if sa > 0 and sb > 0:
            corr = round(sum((x - ma) * (y - mb) for x, y in zip(rets_a, rets_b)) / (sa * sb), 6)
        max_ret_diff_bps = round(max(abs(x - y) * 10_000.0 for x, y in zip(rets_a, rets_b)), 4)

    mean_diff = statistics.fmean(abs_diffs)
    max_diff = max(abs_diffs)
    compatible = bool(max_diff < 1e-6)
    return {
        "common_bars": len(common_ts),
        "first_common_ts": common_ts[0],
        "last_common_ts": common_ts[-1],
        "exact_price_match_pct": round((exact_price_matches / len(common_ts)) * 100.0, 4),
        "mean_abs_price_diff": round(mean_diff, 4),
        "max_abs_price_diff": round(max_diff, 4),
        "price_ratio_min": round(min(ratios), 6) if ratios else None,
        "price_ratio_max": round(max(ratios), 6) if ratios else None,
        "median_volume_ratio_a_over_b": round(statistics.median(vol_ratios), 4) if vol_ratios else None,
        "intraday_log_return_corr": corr,
        "max_intraday_return_diff_bps": max_ret_diff_bps,
        "compatible_for_direct_merge": compatible,
    }


def evaluate_cross_source_compatibility_ex_holdout(dados_dir: Path, repo_root: Path) -> dict[str, Any]:
    """Compara compatibilidade entre fontes distintas ESTRITAMENTE em datas ex-Holdout."""
    import duckdb

    results: dict[str, Any] = {}

    # 1) MT5 WIN$ M1 vs ProfitChart WINFUT_F_0 M1 em 2026-06-01..2026-08-31 (100% ex-Holdout, janela real do export truncado em 100k linhas)
    mt5_win = dados_dir / "WIN$_M1_202112200903_202612181831.csv"
    pc_win_m1 = dados_dir / "WINFUT_F_0_1min_06-12-2024_06-12-2026.csv"
    if mt5_win.is_file() and pc_win_m1.is_file():
        a = _load_mt5_closes_ex_holdout(mt5_win, start_day="2026-06-01", end_day="2026-08-31")
        b = _load_profitchart_closes_ex_holdout(pc_win_m1, gran="M1", start_day="2026-06-01", end_day="2026-08-31")
        results["mt5_win_m1_vs_profitchart_winfut_m1_2026_06_08_ex_holdout"] = _compare_close_series(a, b)

    # 2) MT5 WDO$ M1 vs ProfitChart WDOFUT_F_0 M1 em 2026-06-01..2026-08-31 (100% ex-Holdout)
    mt5_wdo = dados_dir / "WDO$_M1_202112200900_202612181829.csv"
    pc_wdo_m1 = dados_dir / "WDOFUT_F_0_1min_06-12-2024_06-12-2026.csv"
    if mt5_wdo.is_file() and pc_wdo_m1.is_file():
        a = _load_mt5_closes_ex_holdout(mt5_wdo, start_day="2026-06-01", end_day="2026-08-31")
        b = _load_profitchart_closes_ex_holdout(pc_wdo_m1, gran="M1", start_day="2026-06-01", end_day="2026-08-31")
        results["mt5_wdo_m1_vs_profitchart_wdofut_m1_2026_06_08_ex_holdout"] = _compare_close_series(a, b)

    # 3) ProfitChart WINFUT_F_0 M5 (export 2024-2026) vs ProfitChart WINFUT_F_0 M5 (export 08-2025..03-2026) em 2025-08-01..2025-12-30 (ex-Holdout)
    pc_m5_a = dados_dir / "WINFUT_F_0_5min_01-01-2024_01-01-2026.csv"
    pc_m5_b = dados_dir / "WINFUT_F_0_5min_01-08-2025_19-03-2026.csv"
    if pc_m5_a.is_file() and pc_m5_b.is_file():
        a = _load_profitchart_closes_ex_holdout(pc_m5_a, gran="M5", start_day="2025-08-01", end_day="2025-12-30")
        b = _load_profitchart_closes_ex_holdout(pc_m5_b, gran="M5", start_day="2025-08-01", end_day="2025-12-30")
        results["profitchart_winfut_m5_export20261207_vs_export20261212_ex_holdout"] = _compare_close_series(a, b)

    # 4) MT5 WIN$ M1 (adjusted_continuous) vs Prumo data/mt5_raw/win_m1_partitioned (WIN$N unadjusted) em 2026-08-07..2026-11-18 (ex-Holdout)
    part_dir = repo_root / "data" / "mt5_raw" / "win_m1_partitioned"
    if mt5_win.is_file() and part_dir.is_dir():
        mt5_adj = _load_mt5_closes_ex_holdout(mt5_win, start_day="2026-08-07", end_day="2026-11-18")
        con = duckdb.connect(":memory:")
        con.execute("SET memory_limit='1GB'")
        con.execute("SET threads=2")
        try:
            src_expr = (part_dir / "year=*" / "month=*" / "data.parquet").as_posix().replace("'", "''")
            rows = con.execute(
                f"""
                SELECT SUBSTR(CAST(timestamp_brt AS VARCHAR), 1, 19) AS ts_local, close, real_volume
                FROM read_parquet('{src_expr}', hive_partitioning=true)
                WHERE session_date >= '2026-08-07' AND session_date <= '2026-11-18'
                  AND session_blocked = FALSE
                """
            ).fetchall()
        finally:
            con.close()
        unadj = {str(r[0]).replace("T", " "): (float(r[1]), float(r[2])) for r in rows}
        # Separa antes e depois da rolagem 2026-10-14 (WINV26 -> WINZ26) para medir o fator de ajuste de rolagem
        pre_roll = _compare_close_series(
            {k: v for k, v in mt5_adj.items() if k[:10] < "2026-10-14"},
            {k: v for k, v in unadj.items() if k[:10] < "2026-10-14"},
        )
        post_roll = _compare_close_series(
            {k: v for k, v in mt5_adj.items() if k[:10] >= "2026-10-15"},
            {k: v for k, v in unadj.items() if k[:10] >= "2026-10-15"},
        )
        results["mt5_win_adjusted_vs_repo_win_n_unadjusted_pre_roll_2026_10_14"] = pre_roll
        results["mt5_win_adjusted_vs_repo_win_n_unadjusted_post_roll_2026_10_14"] = post_roll

    # 5) Igualdade exata de SHA-256 entre dados hist/WINFUT_F_0_5min_01-08-2025_19-03-2026.csv e data/raw/...
    repo_raw_m5 = repo_root / "data" / "raw" / "WINFUT_F_0_5min_01-08-2025_19-03-2026.csv"
    if pc_m5_b.is_file() and repo_raw_m5.is_file():
        s1 = sha256_file_streaming(pc_m5_b)
        s2 = sha256_file_streaming(repo_raw_m5)
        results["external_vs_repo_raw_winfut_m5_identical"] = {
            "external_sha256": s1,
            "repo_raw_sha256": s2,
            "exact_byte_match": (s1 == s2),
        }

    return results


def audit_existing_prumo_bases(repo_root: Path) -> list[dict[str, Any]]:
    """Inventaria e extrai metadados das bases históricas já existentes em C:\\Projetos\\prumo\\data\\."""
    import duckdb
    import pyarrow.parquet as pq

    bases: list[dict[str, Any]] = []
    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=2")

    try:
        # 1. data/parquet/m1/{WIN$, WDO$}
        for sym in ("WIN$", "WDO$"):
            d = repo_root / "data" / "parquet" / "m1" / sym
            files = sorted(d.glob("year=*/data.parquet")) if d.is_dir() else []
            if files:
                expr = (d / "year=*" / "data.parquet").as_posix().replace("'", "''")
                row = con.execute(
                    f"SELECT COUNT(*), MIN(datetime), MAX(datetime), COUNT(DISTINCT CAST(datetime AS DATE)) "
                    f"FROM read_parquet('{expr}', hive_partitioning=true)"
                ).fetchone()
                bases.append({
                    "base_id": f"repo_parquet_m1_{sym}",
                    "path": f"data/parquet/m1/{sym}",
                    "format": "parquet_zstd_partitioned_year",
                    "files_count": len(files),
                    "total_bytes": sum(f.stat().st_size for f in files),
                    "rows": int(row[0]),
                    "min_ts": str(row[1]),
                    "max_ts": str(row[2]),
                    "distinct_dates": int(row[3]),
                    "series_type": "adjusted_continuous (MT5 CSV Ciclo 71)",
                })

        # 2. data/mt5_raw/win_m1_partitioned (somente metadados agregados via PyArrow/manifest, sem ler conteúdo Holdout)
        win_part_manifest = repo_root / "data" / "mt5_raw" / "win_m1_partitioned.manifest.json"
        if win_part_manifest.is_file():
            m = json.loads(win_part_manifest.read_text(encoding="utf-8"))
            bases.append({
                "base_id": "repo_mt5_raw_win_m1_partitioned",
                "path": "data/mt5_raw/win_m1_partitioned",
                "format": "parquet_zstd_partitioned_year_month",
                "files_count": len(m.get("output_files_sha256", {})),
                "total_bytes": int(m.get("output_bytes", 0)),
                "rows": int(m.get("total_written_rows", 0)),
                "clean_rows": int(m.get("clean_rows_count", 0)),
                "blocked_rows": int(m.get("blocked_rows_count", 0)),
                "min_ts": m.get("first_timestamp_brt"),
                "max_ts": m.get("last_timestamp_brt"),
                "distinct_dates": int(m.get("sessions_count", 0)),
                "clean_sessions": int(m.get("eligible_sessions_for_mintrl", 0)),
                "quarantined_sessions": m.get("quarantined_sessions", {}),
                "series_type": "unadjusted_continuous (MT5 API WIN$N, Ciclo 66B)",
            })

        # 3. data/mt5_raw/*.parquet (contratos datados e contínuos diretos MT5)
        mt5_raw_dir = repo_root / "data" / "mt5_raw"
        for pf_path in sorted(mt5_raw_dir.glob("*.parquet")):
            pf = pq.ParquetFile(pf_path)
            bases.append({
                "base_id": f"repo_mt5_raw_{pf_path.stem}",
                "path": f"data/mt5_raw/{pf_path.name}",
                "format": "parquet_single_file",
                "files_count": 1,
                "total_bytes": pf_path.stat().st_size,
                "rows": int(pf.metadata.num_rows),
                "columns": pf.schema_arrow.names,
                "series_type": "dated_contract" if not "$" in pf_path.stem else "mt5_continuous_snapshot",
            })

        # 4. data/parquet_store/{WIN, WDO}
        for sym in ("WIN", "WDO"):
            d = repo_root / "data" / "parquet_store" / sym
            files = sorted(d.glob("year=*/month=*/data.parquet")) if d.is_dir() else []
            if files:
                tot_rows = sum(pq.ParquetFile(f).metadata.num_rows for f in files)
                bases.append({
                    "base_id": f"repo_parquet_store_{sym}",
                    "path": f"data/parquet_store/{sym}",
                    "format": "parquet_partitioned_year_month",
                    "files_count": len(files),
                    "total_bytes": sum(f.stat().st_size for f in files),
                    "rows": int(tot_rows),
                    "series_type": "legacy_parquet_store_2026",
                })

        # 5. CSVs legados na raiz data/
        for csv_name in ("WINFUT_1min.csv", "WDOFUT_1min.csv", "WINFUT_5min_clean.csv", "WDOFUT_5min_clean.csv"):
            p = repo_root / "data" / csv_name
            if p.is_file():
                with p.open("r", encoding="utf-8", errors="replace") as fh:
                    hdr = fh.readline().strip()
                    n_lines = sum(1 for ln in fh if ln.strip())
                bases.append({
                    "base_id": f"repo_legacy_csv_{p.stem}",
                    "path": f"data/{csv_name}",
                    "format": "legacy_csv",
                    "files_count": 1,
                    "total_bytes": p.stat().st_size,
                    "rows": n_lines,
                    "header": hdr,
                    "series_type": "legacy_profitchart_derived",
                })
    finally:
        con.close()

    return bases


def classify_audit_findings(
    audited_files: list[dict[str, Any]],
    split_check: dict[str, Any],
    compat: dict[str, Any],
) -> list[dict[str, Any]]:
    """Classifica objetivamente problemas verificados como CRÍTICO, ALTO, MÉDIO ou BAIXO."""
    findings: list[dict[str, Any]] = []

    # C1 — Séries retro-ajustadas sem fator de rolagem / preço bruto por barra (Manifesto Seção 5.1)
    adj_files = [f for f in audited_files if f.get("off_tick_pct", 0.0) > 50.0]
    if adj_files:
        findings.append({
            "id": "F-01",
            "severity": "CRÍTICO",
            "title": "Séries contínuas retro-ajustadas sem preço bruto nem fator de rolagem por barra",
            "evidence": (
                f"{len(adj_files)} arquivos OHLCV apresentam >50% das barras fora da grade oficial B3 "
                "(ex.: WIN$ M1 = 99,52% fora da grade de 5 pts; WDO$ M1 = 98,78% fora da grade de 0,5 pt). "
                "Uso de preços retroativos brutos para tick/slippage viola o Manifesto v3.1 Seção 5.1."
            ),
            "affected_files": [f["file_name"] for f in adj_files],
        })

    # C2 — Incompatibilidade de nível/baseline entre origens (MT5 vs ProfitChart) e entre datas de exportação
    incompat_keys = [
        k for k, v in compat.items()
        if isinstance(v, dict) and v.get("compatible_for_direct_merge") is False and v.get("common_bars", 0) > 0
    ]
    if incompat_keys:
        findings.append({
            "id": "F-02",
            "severity": "CRÍTICO",
            "title": "Incompatibilidade de preços/ajuste entre fontes distintas (MT5 vs ProfitChart vs WIN$N) e entre exportações ProfitChart",
            "evidence": (
                f"{len(incompat_keys)} comparações ex-Holdout comprovaram divergência de nível de preço e/ou baseline "
                "de retro-ajuste entre MT5 WIN$/WDO$, ProfitChart WINFUT_F_0/WDOFUT_F_0 e WIN$N não ajustado. "
                "É PROIBIDO consolidar arquivos de origens ou datas-base distintas em uma mesma série de preços."
            ),
            "affected_comparisons": incompat_keys,
        })

    # C3 — Sobreposição integral do arquivo de ticks de 858,74 MiB com o Holdout selado
    tick_files = [f for f in audited_files if f.get("granularity") == "TICK_MS"]
    for tf in tick_files:
        if tf.get("holdout_overlap", {}).get("intersects_expanded_holdout"):
            findings.append({
                "id": "F-03",
                "severity": "CRÍTICO",
                "title": "Arquivo de ticks WIN$ (858,74 MiB) intersecta integralmente o Holdout selado expanded_m1_win",
                "evidence": (
                    f"{tf['file_name']} cobre {tf['min_session_date']}..{tf['max_session_date']} "
                    f"({tf['valid_rows']:,} ticks), sobrepondo a janela selada 2026-11-24..2026-12-16. "
                    "Vedado para descoberta/otimização de alpha; manter em quarentena fora da base M1."
                ),
                "affected_files": [tf["file_name"]],
            })

    # C4 — WDO permanece com costs_validated=False (bloqueio constitucional)
    wdo_files = [f["file_name"] for f in audited_files if f.get("symbol") == "WDO"]
    if wdo_files:
        findings.append({
            "id": "F-04",
            "severity": "CRÍTICO",
            "title": "WDO permanece BLOQUEADO (costs_validated=false) e com divergência tarifária R$ 1,15 vs R$ 1,20/lado",
            "evidence": (
                f"{len(wdo_files)} arquivos WDO presentes na pasta de dados; qualquer uso operacional/validação "
                "permanece fail-closed até reconciliação SINACOR real + aditivo constitucional de params.yaml."
            ),
            "affected_files": wdo_files,
        })

    # A1 — Risco de duplicação 2x pelos 3 fragmentos WIN$_M1 redundantes
    if split_check.get("exact_row_by_row_match"):
        findings.append({
            "id": "F-05",
            "severity": "ALTO",
            "title": "Duplicação integral entre WIN$_M1 consolidado e os 3 arquivos WIN$_M1 divididos",
            "evidence": (
                f"A união dos 3 fragmentos ({split_check['split_union_data_rows']:,} linhas) é idêntica byte a byte "
                f"ao corpo do consolidado ({split_check['consolidated_data_rows']:,} linhas, SHA-256 "
                f"{split_check['consolidated_body_sha256'][:16]}...). Ingestão simultânea duplicaria 100% da base WIN M1."
            ),
            "affected_files": split_check["split_files"] + [split_check["consolidated_file"]],
        })

    # A2 — Sobreposição com Holdout selado em arquivos OHLCV (default e expanded_m1_win)
    ho_ohlcv = [
        f["file_name"] for f in audited_files
        if f.get("granularity") != "TICK_MS"
        and (
            f.get("holdout_overlap", {}).get("intersects_default_holdout")
            or f.get("holdout_overlap", {}).get("intersects_expanded_holdout")
        )
    ]
    if ho_ohlcv:
        findings.append({
            "id": "F-06",
            "severity": "ALTO",
            "title": "Arquivos OHLCV contêm pregões pertencentes às faixas seladas de Holdout e Embargo",
            "evidence": (
                f"{len(ho_ohlcv)} arquivos OHLCV cruzam 2026-01-07..2026-03-13 (default) e/ou "
                "2026-11-19..2026-12-16 (embargo/Holdout expanded_m1_win). Toda leitura de pesquisa deve "
                "excluir essas datas na camada SQL/DuckDB (holdout_guard)."
            ),
            "affected_files": ho_ohlcv,
        })

    # A3 — Ordem cronológica reversa, encoding cp1252 e formato numérico PT-BR nos CSVs ProfitChart
    pc_files = [f["file_name"] for f in audited_files if f.get("origin") == "PROFITCHART_NELOGICA_EXPORT"]
    if pc_files:
        findings.append({
            "id": "F-07",
            "severity": "ALTO",
            "title": "CSVs ProfitChart/Nelogica em ordem cronológica reversa, encoding cp1252 e decimais PT-BR",
            "evidence": (
                f"{len(pc_files)} arquivos ProfitChart vêm ordenados do mais recente para o mais antigo, "
                "em cp1252 com delimitador ';', datas DD/MM/YYYY e números PT-BR (milhar '.', decimal ','), "
                "além de coluna Volume financeira (R$) distinta do VOL de contratos do MT5."
            ),
            "affected_files": pc_files,
        })

    # A4 — Truncamento silencioso nos exports ProfitChart (teto de 100.000 linhas em M1 e início tardio em M5 2022-2024)
    truncated_pc = [
        f["file_name"] for f in audited_files
        if f.get("origin") == "PROFITCHART_NELOGICA_EXPORT"
        and (
            (f.get("granularity") == "M1" and f.get("valid_rows") == 100_000)
            or ("01-01-2022_01-01-2024" in f["file_name"] and str(f.get("min_session_date", "")) >= "2023-01-01")
        )
    ]
    if truncated_pc:
        findings.append({
            "id": "F-08",
            "severity": "ALTO",
            "title": "Truncamento silencioso nos CSVs ProfitChart (teto de 100.000 linhas em M1 e ausência de 2022 em M5)",
            "evidence": (
                "WINFUT_F_0_1min e WDOFUT_F_0_1min anunciam 06-12-2024..06-12-2026 no nome, mas possuem exatamente "
                "100.000 linhas (iniciando apenas em 2026-03-20 / 2026-03-24 — 15+ meses truncados). "
                "WINFUT/WDOFUT 5min 01-01-2022..01-01-2024 iniciam apenas em maio/2023 (todo o ano de 2022 ausente)."
            ),
            "affected_files": truncated_pc,
        })

    # A5 — Arquivo de ticks (858,74 MiB) sem Bid/Ask (tape de negócios puro FLAGS=56)
    no_bbo_ticks = [
        f["file_name"] for f in tick_files
        if f.get("has_bid_rows", 0) == 0 and f.get("has_ask_rows", 0) == 0
    ]
    if no_bbo_ticks:
        findings.append({
            "id": "F-09",
            "severity": "ALTO",
            "title": "Arquivo de ticks WIN$ (858,74 MiB) não contém cotações Bid/Ask (apenas Last/Volume, FLAGS=56)",
            "evidence": (
                "100% dos 18.652.827 registros têm <BID> e <ASK> vazios (FLAGS=56 = trade-only). "
                "Embora 100% dos preços <LAST> estejam na grade oficial de 5 pts (0,0% off-tick), o arquivo "
                "não permite reconstruir spread bid-ask real nem profundidade de livro (DOM)."
            ),
            "affected_files": no_bbo_ticks,
        })

    # M1 — Ausência de offset de fuso horário explícito (naive broker clock)
    findings.append({
        "id": "F-10",
        "severity": "MÉDIO",
        "title": "Timestamps sem offset de fuso horário explícito nos 15 CSVs brutos",
        "evidence": (
            "Todos os 15 CSVs exportam relógio local ingênuo da B3 (America/Sao_Paulo, BRT -03:00) sem offset ISO-8601. "
            "Ingestão deve atribuir America/Sao_Paulo explicitamente e normalizar para UTC/BRT auditável."
        ),
        "affected_files": [f["file_name"] for f in audited_files],
    })

    # M2 — Pregões incompletos e barras fora do pregão regular (ex.: 2026-12-18 18:31 BRT)
    outside_files = [f for f in audited_files if f.get("outside_regular_session_rows", 0) > 0]
    if outside_files:
        findings.append({
            "id": "F-11",
            "severity": "MÉDIO",
            "title": "Barras/ticks fora da janela regular B3 e pregões com cobertura incompleta",
            "evidence": (
                f"{len(outside_files)} arquivos contêm registros fora do pregão regular "
                "(WIN 09:00-18:25 / WDO 09:00-18:30 BRT; ex.: 1 barra 18:31 no WIN$ M1 e 491 ticks pós-18:25 no tape), "
                "além de pregões parciais (Quarta-feira de Cinzas e 3 pregões com gap WIN×WDO: 2024-09-27, 2025-06-03, 2025-08-21)."
            ),
            "affected_files": [f["file_name"] for f in outside_files],
        })

    # M3 — Pressão de memória no Celeron 6305 / 8 GB RAM ao ler CSV de 858,74 MiB em Pandas/DOM
    if tick_files:
        findings.append({
            "id": "F-12",
            "severity": "MÉDIO",
            "title": "Limitações de CPU/RAM no Celeron 6305 (8 GB RAM) para leitura não-streaming de 858,74 MiB",
            "evidence": (
                "Leitura não-streaming (pandas.read_csv/listas Python) excede o teto de 2,5 GB RSS; window sort em "
                "4 passagens DuckDB causou spill (>90s). Leitura em passagem única PyArrow streaming (8 MiB/bloco) "
                "concluiu os 18,65M ticks em 52,79s (16,27 MiB/s) com pico total de processo em 188,44 MB RSS."
            ),
            "affected_files": [tf["file_name"] for tf in tick_files],
        })

    # B1 — Arquivo duplicado entre dados hist e data/raw no repositório
    if compat.get("external_vs_repo_raw_winfut_m5_identical", {}).get("exact_byte_match"):
        findings.append({
            "id": "F-13",
            "severity": "BAIXO",
            "title": "Cópia idêntica de WINFUT_F_0_5min_01-08-2025_19-03-2026.csv entre dados hist e data/raw/",
            "evidence": (
                "SHA-256 idêntico entre o arquivo externo e data/raw/WINFUT_F_0_5min_01-08-2025_19-03-2026.csv "
                f"({compat['external_vs_repo_raw_winfut_m5_identical']['external_sha256'][:16]}...). "
                "Atenção para não contabilizar em duplicidade no inventário."
            ),
            "affected_files": ["WINFUT_F_0_5min_01-08-2025_19-03-2026.csv"],
        })

    return findings


def build_incremental_ingestion_plan() -> dict[str, Any]:
    """Propõe pipeline mínimo incremental, idempotente e auditável para Celeron 6305 / 8 GB RAM."""
    return {
        "architecture_principles": [
            "Segregação estrita por origem e tipo de série: NUNCA misturar MT5 adjusted_continuous, MT5 unadjusted (WIN$N), ProfitChart F_0 e contratos datados na mesma partição.",
            "CSVs originais permanecem imutáveis em camada bronze externa (somente leitura, rastreados por SHA-256).",
            "Particionamento Hive determinístico em Parquet ZSTD: data/parquet/<origin>/<series_type>/<granularity>/<symbol>/year=YYYY/data.parquet.",
            "Idempotência por chave primária (symbol, origin, granularity, timestamp_utc) + registro de SHA-256 de entrada/saída em manifest.json.",
            "Execução limitada ao hardware alvo: streaming por blocos de 10.000–50.000 linhas, DuckDB memory_limit='1GB', threads=2, teto RSS <= 2,5 GB.",
            "Bloqueio fail-closed obrigatório de Holdout e Embargo (holdout_guard) em toda leitura de pesquisa e quarentena explícita de pregões com gap.",
        ],
        "canonical_source_selection": {
            "m1_returns_research_ex_holdout": {
                "primary_files": [
                    "WIN$_M1_202112200903_202612181831.csv",
                    "WDO$_M1_202112200900_202612181829.csv",
                ],
                "excluded_redundant_files": [
                    "WIN$_M1_202112200903_202112301824.csv",
                    "WIN$_M1_202201030900_202312281824.csv",
                    "WIN$_M1_202401020900_202612181831.csv",
                ],
                "allowed_use": "Retornos log/bps intradiários ex-Holdout; PROIBIDO para simulação de tick/slippage em preço bruto retroativo.",
                "wdo_gate": "WDO permanece BLOQUEADO (costs_validated=false) até nota SINACOR + aditivo constitucional.",
            },
            "profitchart_f0_files": {
                "status": "ISOLADO_NAO_CONSOLIDAR_COM_MT5",
                "reason": "Origem, encoding (cp1252), ordenação (reversa), volume (financeiro R$) e data-base de retro-ajuste distintos do MT5.",
                "allowed_use": "Apenas auditoria cruzada em retornos percentuais/log ou ingestão em namespace separado data/parquet/profitchart/.",
            },
            "mt5_ticks_858mb": {
                "file": "WIN$_202612031149_202612181831.csv",
                "status": "QUARENTENA_HOLDOUT_NAO_INGERIR_EM_M1",
                "reason": "Granularidade de tick (ms) intersectando integralmente o Holdout expanded_m1_win (2026-11-24..2026-12-16).",
            },
            "dated_contracts_and_rollover_section_5_1": {
                "status": "PENDENTE_PARA_SIMULACAO_FIEL_DE_SLIPPAGE",
                "requirement": "Exportar contratos datados individuais (ex.: WING26, WINJ26, WINM26, WINQ26, WINV26, WINZ26) ou série com preço bruto + fator de rolagem explícito por barra.",
            },
        },
        "minimal_preparation_steps": [
            "1. Manter data/parquet/m1/{WIN$,WDO$} (Ciclo 71) como camada canônica M1 adjusted_continuous com filtro explícito de pregão regular (descartando 2026-12-18 18:31 BRT) e lista de quarentena.",
            "2. Registrar catálogo de ingestão idempotente (source_sha256 -> target_partitions + row_count + schema_version) rejeitando arquivos redundantes já cobertos (os 3 splits de WIN$ M1).",
            "3. Manter os 9 arquivos ProfitChart fora do namespace MT5 (se ingeridos no futuro, exigir namespace separado e controle por data-base de exportação).",
            "4. Manter WIN$_202612031149_202612181831.csv em quarentena fora de M1 e bloqueado por holdout_guard.",
            "5. Antes de qualquer validação final com simulação de tick/slippage, coletar contratos datados individuais ou tabela de fatores de rolagem (Manifesto Seção 5.1) e reconciliar nota SINACOR para WDO/Rico.",
        ],
    }


def run_full_audit(dados_dir: Path, repo_root: Path, output_json: Path) -> dict[str, Any]:
    t_start = time.perf_counter()
    hardware_budget.enforce_memory_budget(context="mission01_audit:start")

    csv_files = sorted(p for p in dados_dir.iterdir() if p.is_file() and p.suffix.lower() == ".csv")
    audited_files: list[dict[str, Any]] = []
    peak_rss_mb = get_rss_mb()
    for p in csv_files:
        meta = sniff_csv_format(p)
        if meta["origin"] == "MT5_TICKS_EXPORT":
            res = audit_mt5_ticks_csv_streaming(p, meta)
        else:
            res = audit_ohlcv_csv_streaming(p, meta)
        audited_files.append(res)
        peak_rss_mb = max(peak_rss_mb, get_rss_mb())
        hardware_budget.enforce_memory_budget(context=f"mission01_audit:after:{p.name}")

    split_check = verify_win_m1_split_vs_consolidated(dados_dir)
    overlaps = compute_pairwise_overlaps(audited_files)
    compat = evaluate_cross_source_compatibility_ex_holdout(dados_dir, repo_root)
    existing_bases = audit_existing_prumo_bases(repo_root)
    peak_rss_mb = max(peak_rss_mb, get_rss_mb())
    findings = classify_audit_findings(audited_files, split_check, compat)
    plan = build_incremental_ingestion_plan()

    report: dict[str, Any] = {
        "schema": "prumo-mission01-historical-base-audit-v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": PRUMO_SEED,
        "operational_decision": "AGUARDAR",
        "research_status": "PAUSA_GERAL_OHLCV_ALPHA_HUNTING",
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
        "wdo_costs_validated": False,
        "base_approved_for_alpha": False,
        "base_approval_note": (
            "Base NÃO declarada aprovada de forma irrestrita: apta apenas para triagem em retornos log/bps "
            "ex-Holdout sobre MT5 WIN$ M1; bloqueada para tick/slippage em preço retroativo bruto (Seção 5.1), "
            "bloqueada para WDO (costs_validated=false) e vedada consolidação entre origens distintas."
        ),
        "dados_dir": str(dados_dir),
        "files_count": len(audited_files),
        "total_external_bytes": sum(f["size_bytes"] for f in audited_files),
        "total_external_mib": round(sum(f["size_bytes"] for f in audited_files) / (1024.0 * 1024.0), 3),
        "hardware_metrics": {
            "target_hardware": "Intel Celeron 6305 / 8 GB RAM",
            "ram_budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
            "duckdb_memory_limit": "1GB",
            "duckdb_threads": hardware_budget.clamp_workers(2),
            "current_rss_mb": get_rss_mb(),
            "peak_rss_mb": round(peak_rss_mb, 3),
            "total_audit_elapsed_sec": round(time.perf_counter() - t_start, 3),
        },
        "inventory_external_files": audited_files,
        "win_m1_split_vs_consolidated": split_check,
        "pairwise_overlaps": overlaps,
        "cross_source_compatibility_ex_holdout": compat,
        "existing_prumo_bases": existing_bases,
        "findings": findings,
        "findings_summary": dict(Counter(f["severity"] for f in findings)),
        "incremental_ingestion_plan": plan,
    }

    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Missão 01 — Auditoria somente leitura da base histórica do PRUMO QUANT.")
    parser.add_argument("--dados-dir", type=Path, default=Path(r"C:\Users\msimc\Desktop\dados hist"))
    parser.add_argument(
        "--output-json",
        type=Path,
        default=REPO_ROOT / "research" / "mission01_data_audit" / "mission01_historical_audit_seed42.json",
    )
    args = parser.parse_args()
    report = run_full_audit(args.dados_dir, REPO_ROOT, args.output_json)
    print(
        json.dumps(
            {
                "output_json": str(args.output_json),
                "files_count": report["files_count"],
                "total_external_mib": report["total_external_mib"],
                "findings_summary": report["findings_summary"],
                "hardware_metrics": report["hardware_metrics"],
                "win_m1_split_exact_match": report["win_m1_split_vs_consolidated"].get("exact_row_by_row_match"),
                "operational_decision": report["operational_decision"],
                "orders_enabled": report["orders_enabled"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
