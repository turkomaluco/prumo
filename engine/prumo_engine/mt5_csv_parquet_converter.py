"""Conversor e Auditor Fail-Closed de CSVs M1 Exportados do MT5 (WIN$/WDO$) para Parquet Particionado por Ano.

Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1 (Seções 5, 6, 10, 11 e 12):
- Preserva integralmente os CSVs brutos originais (acesso estritamente somente-leitura, zero exclusão/edição).
- Converte para Parquet ZSTD particionado por ano (`data/parquet/<SYMBOL>/year=YYYY/data.parquet`)
  com escrita atômica (`.tmp` + `os.replace`) e teto de RAM <= 2,5 GB (leitura streaming linha a linha).
- Schema padronizado:
    * `datetime`    : timestamp[us, tz=UTC] (derivado de America/Sao_Paulo UTC-03:00 documentado)
    * `open`        : float64
    * `high`        : float64
    * `low`         : float64
    * `close`       : float64
    * `tickvol`     : int64
    * `vol`         : int64
    * `spread`      : int32
    * `symbol`      : string ("WIN$" ou "WDO$")
    * `series_type` : string ("adjusted_continuous")
- Emite relatório de auditoria completo em JSON e Markdown checando duplicatas, nulos,
  anomalias OHLC, aderência ao tick B3, alinhamento de pregões WIN$ x WDO$ e aviso explícito
  de que WIN$/WDO$ são séries contínuas ajustadas por rolagem.
- Mantém travas permanentes (`PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`,
  `ORDERS_ENABLED=False`, decisão operacional `AGUARDAR`, `WDO.costs_validated=False`).
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

from . import broker_costs, hardware_budget, holdout_guard
from .safety import assert_runtime_safety_locks

BRT = timezone(timedelta(hours=-3), name="America/Sao_Paulo")
UTC = timezone.utc

SCHEMA_VERSION = "prumo-mt5-m1-adjusted-continuous-v1"
SERIES_TYPE_CANONICAL = "adjusted_continuous"

ROLLOVER_WARNING_PT = (
    "AVISO CRÍTICO DE ROLAGEM (SERIES_TYPE=adjusted_continuous): "
    "WIN$ e WDO$ exportados do MetaTrader 5 são séries contínuas retroativamente ajustadas por rolagem "
    "(back-adjusted). Os preços históricos retroativos NÃO representam cotações brutas negociadas na B3 "
    "e frequentemente violam a grade oficial de tick (5 pts no WIN; 0,5 pt no WDO), sem preservar "
    "preço bruto nem fator de ajuste por barra (Manifesto v3.1 Seção 5.1). "
    "NÃO utilizar preços retroativos brutos de WIN$/WDO$ para cálculos de tick, slippage em ticks/pontos, "
    "arredondamento à grade B3, valor nocional ou simulação fiel de execução sem revisão prévia e "
    "reconciliação com contratos individuais ou série não ajustada."
)

REQUIRED_MT5_HEADERS: tuple[str, ...] = (
    "<DATE>",
    "<TIME>",
    "<OPEN>",
    "<HIGH>",
    "<LOW>",
    "<CLOSE>",
    "<TICKVOL>",
    "<VOL>",
    "<SPREAD>",
)

REGULAR_SESSION_BOUNDS_BRT: dict[str, tuple[str, str]] = {
    "WIN$": ("09:00:00", "18:25:00"),
    "WDO$": ("09:00:00", "18:30:00"),
}

CANONICAL_B3_SYMBOL: dict[str, str] = {
    "WIN$": "WIN",
    "WDO$": "WDO",
}

OFFICIAL_TICK_SIZE: dict[str, float] = {
    "WIN$": 5.0,
    "WDO$": 0.5,
}

JUMP_DIAGNOSTIC_THRESHOLD_PTS: dict[str, float] = {
    "WIN$": 3500.0,
    "WDO$": 100.0,
}

STANDARD_PARQUET_SCHEMA = pa.schema(
    [
        pa.field("datetime", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("open", pa.float64(), nullable=False),
        pa.field("high", pa.float64(), nullable=False),
        pa.field("low", pa.float64(), nullable=False),
        pa.field("close", pa.float64(), nullable=False),
        pa.field("tickvol", pa.int64(), nullable=False),
        pa.field("vol", pa.int64(), nullable=False),
        pa.field("spread", pa.int32(), nullable=False),
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("series_type", pa.string(), nullable=False),
    ],
    metadata={
        b"prumo_schema": SCHEMA_VERSION.encode("utf-8"),
        b"datetime_timezone": b"UTC",
        b"source_timezone": b"America/Sao_Paulo",
        b"source_utc_offset": b"-03:00",
        b"year_partition_timezone": b"America/Sao_Paulo",
        b"dst_note": b"Brazil abolished DST in 2019 (Decree 9772/2019); 2021-2026 America/Sao_Paulo is fixed UTC-03:00",
        b"series_type": SERIES_TYPE_CANONICAL.encode("utf-8"),
        b"rollover_adjustment_warning": ROLLOVER_WARNING_PT.encode("utf-8"),
        b"prumo_seed": b"42",
        b"orders_enabled": b"false",
        b"fail_closed": b"true",
        b"operational_decision": b"AGUARDAR",
        b"wdo_costs_validated": b"false",
    },
)


def sha256_streaming(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65_536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _is_on_tick_grid(price: float, tick_size: float, tol: float = 1e-6) -> bool:
    if tick_size <= 0.0 or not math.isfinite(price):
        return False
    scaled = price / tick_size
    return abs(scaled - round(scaled)) <= tol


def _parse_mt5_datetime_brt(raw_date: str, raw_time: str) -> datetime | None:
    d_txt = raw_date.strip()
    t_txt = raw_time.strip()
    if not d_txt or not t_txt:
        return None
    d_norm = d_txt.replace(".", "-").replace("/", "-")
    try:
        dt_naive = datetime.strptime(f"{d_norm} {t_txt}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            dt_naive = datetime.strptime(f"{d_norm} {t_txt}", "%Y-%m-%d %H:%M")
        except ValueError:
            return None
    return dt_naive.replace(tzinfo=BRT)


def _parse_float_strict(raw: str) -> float | None:
    txt = raw.strip().replace(",", ".")
    if not txt:
        return None
    try:
        val = float(txt)
    except ValueError:
        return None
    if not math.isfinite(val):
        return None
    return val


def _parse_int_strict(raw: str) -> int | None:
    txt = raw.strip()
    if not txt:
        return None
    try:
        return int(txt)
    except ValueError:
        try:
            fval = float(txt)
            if math.isfinite(fval) and fval.is_integer():
                return int(fval)
        except ValueError:
            pass
        return None


_MT5_M1_FILENAME_RE = re.compile(
    r"^(WIN\$|WDO\$)_M1_(\d{12})_(\d{12})\.csv$", re.IGNORECASE
)
_MT5_NON_M1_TICK_RE = re.compile(
    r"^(WIN\$|WDO\$)_(\d{12})_(\d{12})\.csv$", re.IGNORECASE
)


def discover_mt5_m1_csvs(
    search_dirs: Sequence[Path],
    *,
    prefer_consolidated: bool = True,
) -> dict[str, list[Path]]:
    """Localiza CSVs brutos M1 exportados do MT5 para WIN$ e WDO$ em diretórios candidatos.

    Quando `prefer_consolidated=True` (padrão), se existir um CSV consolidado M1 cuja janela
    `[start, end]` cobre integralmente arquivos divididos antigos do mesmo símbolo, apenas o
    consolidado é selecionado; arquivos de ticks (ex.: `WIN$_202612031149_202612181831.csv`)
    nunca entram na ingestão M1.
    """
    result = discover_mt5_m1_csvs_with_exclusions(
        search_dirs, prefer_consolidated=prefer_consolidated
    )
    return {"WIN$": result["WIN$"], "WDO$": result["WDO$"]}


def discover_mt5_m1_csvs_with_exclusions(
    search_dirs: Sequence[Path],
    *,
    prefer_consolidated: bool = True,
) -> dict[str, Any]:
    """Localiza CSVs M1 e retorna também a lista auditável de arquivos ignorados/excluídos."""
    candidates: dict[str, list[tuple[Path, str | None, str | None]]] = {"WIN$": [], "WDO$": []}
    excluded: list[dict[str, Any]] = []
    seen: set[Path] = set()
    win_m1_re = re.compile(r"^WIN\$_M1_.*\.csv$", re.IGNORECASE)
    wdo_m1_re = re.compile(r"^WDO\$_M1_.*\.csv$", re.IGNORECASE)

    for base in search_dirs:
        if not base.exists() or not base.is_dir():
            continue
        for p in sorted(base.iterdir()):
            if not p.is_file():
                continue
            resolved = p.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            m_std = _MT5_M1_FILENAME_RE.match(p.name)
            if m_std:
                sym = m_std.group(1).upper()
                candidates[sym].append((resolved, m_std.group(2), m_std.group(3)))
            elif win_m1_re.match(p.name):
                candidates["WIN$"].append((resolved, None, None))
            elif wdo_m1_re.match(p.name):
                candidates["WDO$"].append((resolved, None, None))
            elif _MT5_NON_M1_TICK_RE.match(p.name):
                excluded.append({
                    "file_name": p.name,
                    "source_path": str(resolved),
                    "bytes": p.stat().st_size,
                    "reason": "non_m1_ticks_csv_excluded_from_m1_ingestion",
                    "original_preserved": True,
                })

    selected: dict[str, list[Path]] = {"WIN$": [], "WDO$": []}
    for sym in ("WIN$", "WDO$"):
        items = sorted(candidates[sym], key=lambda item: item[0].name)
        if not prefer_consolidated or len(items) <= 1:
            selected[sym] = [item[0] for item in items]
            continue

        # Identify any consolidated M1 file whose [start, end] spans all other timed parts
        timed = [(p, s, e) for p, s, e in items if s is not None and e is not None]
        if len(timed) >= 2:
            min_s = min(s for _, s, _ in timed)
            max_e = max(e for _, _, e in timed)
            covering = [
                (p, s, e)
                for p, s, e in timed
                if s == min_s and e == max_e
            ]
            if covering:
                chosen = sorted(covering, key=lambda x: (-x[0].stat().st_size, x[0].name))[0][0]
                selected[sym] = [chosen]
                for p, _, _ in items:
                    if p != chosen:
                        excluded.append({
                            "file_name": p.name,
                            "source_path": str(p),
                            "bytes": p.stat().st_size,
                            "reason": f"split_m1_csv_subsumed_by_{chosen.name}",
                            "original_preserved": True,
                        })
                continue
        selected[sym] = [item[0] for item in items]

    excluded.sort(key=lambda item: item["file_name"])
    return {"WIN$": selected["WIN$"], "WDO$": selected["WDO$"], "excluded_files": excluded}


def _convert_single_symbol(
    symbol: str,
    csv_paths: Sequence[Path],
    out_dir: Path,
    *,
    compression: str = "zstd",
    max_sample_entries: int = 25,
) -> tuple[dict[str, Any], dict[str, set[str]], dict[str, set[str]]]:
    """Lê CSVs MT5 M1 de um símbolo, audita, grava Parquets por ano e retorna métricas + índices de alinhamento."""
    if symbol not in CANONICAL_B3_SYMBOL:
        raise ValueError(f"Símbolo não suportado: {symbol!r} (esperado WIN$ ou WDO$)")
    if not csv_paths:
        raise FileNotFoundError(f"Nenhum CSV bruto M1 localizado para {symbol} (fail-closed)")

    ordered_paths = sorted((Path(p).resolve() for p in csv_paths), key=lambda p: p.name)
    for p in ordered_paths:
        if not p.is_file():
            raise FileNotFoundError(f"Arquivo CSV ausente para {symbol}: {p}")

    tick_size = OFFICIAL_TICK_SIZE[symbol]
    reg_open_hhmmss, reg_close_hhmmss = REGULAR_SESSION_BOUNDS_BRT[symbol]
    jump_thr = JUMP_DIAGNOSTIC_THRESHOLD_PTS[symbol]

    source_files_meta: list[dict[str, Any]] = []
    # Deduplicated store per BRT year: year -> {epoch_us_utc: tuple(open, high, low, close, tickvol, vol, spread)}
    by_year_rows: dict[int, dict[int, tuple[float, float, float, float, int, int, int]]] = defaultdict(dict)

    # Counters
    total_raw_rows = 0
    null_or_parse_errors = 0
    null_reasons: dict[str, int] = defaultdict(int)
    duplicate_exact_count = 0
    duplicate_conflict_count = 0
    non_monotonic_transitions = 0

    ohlc_anomalies: dict[str, int] = {
        "high_lt_low": 0,
        "high_lt_max_open_close": 0,
        "low_gt_min_open_close": 0,
        "non_positive_price": 0,
        "negative_volume_or_spread": 0,
        "total_invalid_ohlc_rows_dropped": 0,
    }
    informational_anomalies: dict[str, int] = {
        "zero_range_bars_high_eq_low": 0,
        "zero_tickvol_bars": 0,
        "zero_vol_bars": 0,
        "zero_spread_bars": 0,
        "outside_regular_session_bars": 0,
        "pre_open_bars": 0,
        "post_close_bars": 0,
        "off_official_tick_grid_bars": 0,
        "large_intraday_close_jumps": 0,
        "large_inter_session_close_gaps": 0,
    }

    removed_samples: list[dict[str, Any]] = []
    duplicate_conflict_samples: list[dict[str, Any]] = []
    outside_session_samples: list[dict[str, Any]] = []
    jump_samples: list[dict[str, Any]] = []

    def _add_removed(file_name: str, line_no: int, reason: str, raw_dt: str = "") -> None:
        if len(removed_samples) < max_sample_entries:
            removed_samples.append({
                "file": file_name,
                "line_number": line_no,
                "reason": reason,
                "raw_datetime": raw_dt,
            })

    # Stream each CSV file
    for csv_path in ordered_paths:
        file_sha = sha256_streaming(csv_path)
        file_size = csv_path.stat().st_size
        file_rows = 0
        file_min_brt: str | None = None
        file_max_brt: str | None = None
        prev_epoch_us_in_file: int | None = None

        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            sample = fh.read(2048)
            fh.seek(0)
            delimiter = "\t" if sample.count("\t") >= max(sample.count(","), sample.count(";")) else (
                ";" if sample.count(";") > sample.count(",") else ","
            )
            reader = csv.reader(fh, delimiter=delimiter)
            try:
                header = [c.strip() for c in next(reader)]
            except StopIteration as exc:
                raise ValueError(f"CSV vazio para {symbol}: {csv_path}") from exc

            header_upper = [h.upper() for h in header]
            missing_cols = [col for col in REQUIRED_MT5_HEADERS if col not in header_upper]
            if missing_cols:
                raise ValueError(
                    f"Cabeçalho MT5 inválido em {csv_path.name}: colunas ausentes {missing_cols}; encontradas {header}"
                )
            idx = {col: header_upper.index(col) for col in REQUIRED_MT5_HEADERS}
            min_len = max(idx.values()) + 1

            for line_no, row in enumerate(reader, start=2):
                if not row or all(not cell.strip() for cell in row):
                    continue
                total_raw_rows += 1
                file_rows += 1

                if len(row) < min_len:
                    null_or_parse_errors += 1
                    null_reasons["short_row_missing_columns"] += 1
                    _add_removed(csv_path.name, line_no, "short_row_missing_columns")
                    continue

                raw_d = row[idx["<DATE>"]]
                raw_t = row[idx["<TIME>"]]
                dt_brt = _parse_mt5_datetime_brt(raw_d, raw_t)
                if dt_brt is None:
                    null_or_parse_errors += 1
                    null_reasons["invalid_or_null_datetime"] += 1
                    _add_removed(csv_path.name, line_no, "invalid_or_null_datetime", f"{raw_d} {raw_t}".strip())
                    continue

                o = _parse_float_strict(row[idx["<OPEN>"]])
                h = _parse_float_strict(row[idx["<HIGH>"]])
                lo = _parse_float_strict(row[idx["<LOW>"]])
                c = _parse_float_strict(row[idx["<CLOSE>"]])
                tv = _parse_int_strict(row[idx["<TICKVOL>"]])
                vl = _parse_int_strict(row[idx["<VOL>"]])
                sp = _parse_int_strict(row[idx["<SPREAD>"]])

                if any(v is None for v in (o, h, lo, c, tv, vl, sp)):
                    null_or_parse_errors += 1
                    null_reasons["null_or_non_numeric_field"] += 1
                    _add_removed(csv_path.name, line_no, "null_or_non_numeric_field", dt_brt.isoformat())
                    continue

                assert o is not None and h is not None and lo is not None and c is not None
                assert tv is not None and vl is not None and sp is not None

                # Strict OHLC & sign validation
                invalid_reasons: list[str] = []
                if o <= 0.0 or h <= 0.0 or lo <= 0.0 or c <= 0.0:
                    ohlc_anomalies["non_positive_price"] += 1
                    invalid_reasons.append("non_positive_price")
                if h < lo:
                    ohlc_anomalies["high_lt_low"] += 1
                    invalid_reasons.append("high_lt_low")
                if h < max(o, c):
                    ohlc_anomalies["high_lt_max_open_close"] += 1
                    invalid_reasons.append("high_lt_max_open_close")
                if lo > min(o, c):
                    ohlc_anomalies["low_gt_min_open_close"] += 1
                    invalid_reasons.append("low_gt_min_open_close")
                if tv < 0 or vl < 0 or sp < 0:
                    ohlc_anomalies["negative_volume_or_spread"] += 1
                    invalid_reasons.append("negative_volume_or_spread")

                if invalid_reasons:
                    ohlc_anomalies["total_invalid_ohlc_rows_dropped"] += 1
                    _add_removed(csv_path.name, line_no, "+".join(invalid_reasons), dt_brt.isoformat())
                    continue

                dt_utc = dt_brt.astimezone(UTC)
                epoch_us = int(dt_utc.timestamp() * 1_000_000)

                if prev_epoch_us_in_file is not None and epoch_us < prev_epoch_us_in_file:
                    non_monotonic_transitions += 1
                prev_epoch_us_in_file = epoch_us

                iso_brt = dt_brt.isoformat()
                if file_min_brt is None or iso_brt < file_min_brt:
                    file_min_brt = iso_brt
                if file_max_brt is None or iso_brt > file_max_brt:
                    file_max_brt = iso_brt

                yr_brt = dt_brt.year
                rec = (o, h, lo, c, tv, vl, sp)
                existing = by_year_rows[yr_brt].get(epoch_us)
                if existing is not None:
                    if existing == rec:
                        duplicate_exact_count += 1
                        _add_removed(csv_path.name, line_no, "duplicate_timestamp_exact", iso_brt)
                    else:
                        duplicate_conflict_count += 1
                        _add_removed(csv_path.name, line_no, "duplicate_timestamp_conflicting_ohlcv", iso_brt)
                        if len(duplicate_conflict_samples) < max_sample_entries:
                            duplicate_conflict_samples.append({
                                "file": csv_path.name,
                                "line_number": line_no,
                                "datetime_brt": iso_brt,
                                "kept_ohlcv": list(existing),
                                "dropped_ohlcv": list(rec),
                            })
                    continue

                by_year_rows[yr_brt][epoch_us] = rec

        source_files_meta.append({
            "file_name": csv_path.name,
            "source_path": str(csv_path),
            "bytes": file_size,
            "sha256": file_sha,
            "raw_data_rows": file_rows,
            "min_datetime_brt": file_min_brt,
            "max_datetime_brt": file_max_brt,
        })
        hardware_budget.enforce_memory_budget(context=f"read_csv:{symbol}:{csv_path.name}")

    # Write year-partitioned Parquets & compute per-year + global diagnostics
    symbol_out_dir = out_dir / symbol
    partitions_meta: list[dict[str, Any]] = []
    per_year_stats: dict[str, dict[str, Any]] = {}

    # Session indices for cross-asset alignment:
    # session_minutes_all[session_date_iso] = set of "HH:MM:SS"
    # session_minutes_overlap_win_window[session_date_iso] = set of "HH:MM:SS" in [09:00:00, 18:25:00]
    session_minutes_all: dict[str, set[str]] = defaultdict(set)
    session_minutes_0900_1825: dict[str, set[str]] = defaultdict(set)

    total_clean_rows = 0
    global_min_utc: datetime | None = None
    global_max_utc: datetime | None = None
    prev_day_iso: str | None = None
    prev_close: float | None = None

    for yr in sorted(by_year_rows.keys()):
        year_map = by_year_rows[yr]
        sorted_epochs = sorted(year_map.keys())
        n_yr = len(sorted_epochs)
        if n_yr == 0:
            continue

        # Build Arrow columns
        opens: list[float] = []
        highs: list[float] = []
        lows: list[float] = []
        closes: list[float] = []
        tickvols: list[int] = []
        vols: list[int] = []
        spreads: list[int] = []

        yr_sessions: set[str] = set()
        yr_off_tick = 0
        yr_outside_reg = 0
        yr_zero_range = 0
        yr_zero_vol = 0
        yr_min_close = math.inf
        yr_max_close = -math.inf

        for ep_us in sorted_epochs:
            o, h, lo, c, tv, vl, sp = year_map[ep_us]
            opens.append(o)
            highs.append(h)
            lows.append(lo)
            closes.append(c)
            tickvols.append(tv)
            vols.append(vl)
            spreads.append(sp)

            dt_utc = datetime.fromtimestamp(ep_us / 1_000_000.0, tz=UTC)
            dt_brt = dt_utc.astimezone(BRT)
            day_iso = dt_brt.date().isoformat()
            hhmmss = dt_brt.strftime("%H:%M:%S")
            yr_sessions.add(day_iso)
            session_minutes_all[day_iso].add(hhmmss)
            if "09:00:00" <= hhmmss <= "18:25:00":
                session_minutes_0900_1825[day_iso].add(hhmmss)

            if global_min_utc is None or dt_utc < global_min_utc:
                global_min_utc = dt_utc
            if global_max_utc is None or dt_utc > global_max_utc:
                global_max_utc = dt_utc

            if c < yr_min_close:
                yr_min_close = c
            if c > yr_max_close:
                yr_max_close = c

            if h == lo:
                yr_zero_range += 1
                informational_anomalies["zero_range_bars_high_eq_low"] += 1
            if tv == 0:
                informational_anomalies["zero_tickvol_bars"] += 1
            if vl == 0:
                yr_zero_vol += 1
                informational_anomalies["zero_vol_bars"] += 1
            if sp == 0:
                informational_anomalies["zero_spread_bars"] += 1

            if hhmmss < reg_open_hhmmss:
                yr_outside_reg += 1
                informational_anomalies["outside_regular_session_bars"] += 1
                informational_anomalies["pre_open_bars"] += 1
                if len(outside_session_samples) < max_sample_entries:
                    outside_session_samples.append({"datetime_brt": dt_brt.isoformat(), "kind": "pre_open"})
            elif hhmmss > reg_close_hhmmss:
                yr_outside_reg += 1
                informational_anomalies["outside_regular_session_bars"] += 1
                informational_anomalies["post_close_bars"] += 1
                if len(outside_session_samples) < max_sample_entries:
                    outside_session_samples.append({"datetime_brt": dt_brt.isoformat(), "kind": "post_close"})

            if not (
                _is_on_tick_grid(o, tick_size)
                and _is_on_tick_grid(h, tick_size)
                and _is_on_tick_grid(lo, tick_size)
                and _is_on_tick_grid(c, tick_size)
            ):
                yr_off_tick += 1
                informational_anomalies["off_official_tick_grid_bars"] += 1

            if prev_close is not None and prev_day_iso is not None:
                diff = abs(c - prev_close)
                if diff >= jump_thr:
                    if day_iso == prev_day_iso:
                        informational_anomalies["large_intraday_close_jumps"] += 1
                        kind = "intraday_jump"
                    else:
                        informational_anomalies["large_inter_session_close_gaps"] += 1
                        kind = "inter_session_gap"
                    if len(jump_samples) < max_sample_entries:
                        jump_samples.append({
                            "datetime_brt": dt_brt.isoformat(),
                            "kind": kind,
                            "prev_day": prev_day_iso,
                            "prev_close": round(prev_close, 4),
                            "close": round(c, 4),
                            "abs_diff_pts": round(diff, 4),
                        })
            prev_day_iso = day_iso
            prev_close = c

        dt_array = pa.array(sorted_epochs, type=pa.int64()).cast(pa.timestamp("us", tz="UTC"))
        table = pa.table(
            {
                "datetime": dt_array,
                "open": pa.array(opens, type=pa.float64()),
                "high": pa.array(highs, type=pa.float64()),
                "low": pa.array(lows, type=pa.float64()),
                "close": pa.array(closes, type=pa.float64()),
                "tickvol": pa.array(tickvols, type=pa.int64()),
                "vol": pa.array(vols, type=pa.int64()),
                "spread": pa.array(spreads, type=pa.int32()),
                "symbol": pa.array([symbol] * n_yr, type=pa.string()),
                "series_type": pa.array([SERIES_TYPE_CANONICAL] * n_yr, type=pa.string()),
            },
            schema=STANDARD_PARQUET_SCHEMA,
        )

        part_dir = symbol_out_dir / f"year={yr}"
        part_dir.mkdir(parents=True, exist_ok=True)
        part_file = part_dir / "data.parquet"
        tmp_file = part_dir / "data.parquet.tmp"
        pq.write_table(table, tmp_file, compression=compression)
        os.replace(tmp_file, part_file)

        part_sha = sha256_streaming(part_file)
        part_bytes = part_file.stat().st_size
        min_yr_utc = datetime.fromtimestamp(sorted_epochs[0] / 1_000_000.0, tz=UTC)
        max_yr_utc = datetime.fromtimestamp(sorted_epochs[-1] / 1_000_000.0, tz=UTC)

        partitions_meta.append({
            "year": yr,
            "path": str(part_file),
            "rows": n_yr,
            "sessions": len(yr_sessions),
            "bytes": part_bytes,
            "sha256": part_sha,
            "min_datetime_utc": min_yr_utc.isoformat(),
            "max_datetime_utc": max_yr_utc.isoformat(),
            "min_datetime_brt": min_yr_utc.astimezone(BRT).isoformat(),
            "max_datetime_brt": max_yr_utc.astimezone(BRT).isoformat(),
        })
        per_year_stats[str(yr)] = {
            "rows": n_yr,
            "sessions": len(yr_sessions),
            "min_close": round(yr_min_close, 4),
            "max_close": round(yr_max_close, 4),
            "off_official_tick_grid_bars": yr_off_tick,
            "off_official_tick_grid_pct": round((yr_off_tick / n_yr) * 100.0, 4),
            "outside_regular_session_bars": yr_outside_reg,
            "zero_range_bars": yr_zero_range,
            "zero_vol_bars": yr_zero_vol,
        }
        total_clean_rows += n_yr

        # Free year dict promptly to keep RSS minimal
        year_map.clear()
        hardware_budget.enforce_memory_budget(context=f"write_parquet:{symbol}:year={yr}")

    total_csv_bytes = sum(item["bytes"] for item in source_files_meta)
    total_parquet_bytes = sum(item["bytes"] for item in partitions_meta)
    canonical_sym = CANONICAL_B3_SYMBOL[symbol]
    costs_validated = bool(canonical_sym == "WIN")

    summary: dict[str, Any] = {
        "symbol": symbol,
        "canonical_b3_symbol": canonical_sym,
        "series_type": SERIES_TYPE_CANONICAL,
        "official_b3_tick_size_pts": tick_size,
        "regular_session_brt": list(REGULAR_SESSION_BOUNDS_BRT[symbol]),
        "costs_validated": costs_validated,
        "trading_gate_status": "AGUARDAR" if costs_validated else "BLOQUEADO_WDO_COSTS_UNVALIDATED",
        "source_files": source_files_meta,
        "parquet_partitions": partitions_meta,
        "counts": {
            "raw_rows_read": total_raw_rows,
            "clean_rows_written": total_clean_rows,
            "total_rows_dropped": total_raw_rows - total_clean_rows,
            "unique_sessions_brt": len(session_minutes_all),
            "total_csv_bytes": total_csv_bytes,
            "total_parquet_bytes": total_parquet_bytes,
            "compression_ratio_csv_to_parquet": round(total_csv_bytes / max(1, total_parquet_bytes), 2),
        },
        "time_coverage": {
            "min_datetime_utc": global_min_utc.isoformat() if global_min_utc else None,
            "max_datetime_utc": global_max_utc.isoformat() if global_max_utc else None,
            "min_datetime_brt": global_min_utc.astimezone(BRT).isoformat() if global_min_utc else None,
            "max_datetime_brt": global_max_utc.astimezone(BRT).isoformat() if global_max_utc else None,
        },
        "duplicates": {
            "exact_duplicates_removed": duplicate_exact_count,
            "conflicting_duplicates_removed": duplicate_conflict_count,
            "total_duplicates_removed": duplicate_exact_count + duplicate_conflict_count,
            "conflicting_samples": duplicate_conflict_samples,
        },
        "nulls_and_parse_errors": {
            "total_null_or_parse_errors": null_or_parse_errors,
            "by_reason": dict(null_reasons),
        },
        "monotonicity": {
            "non_monotonic_raw_transitions": non_monotonic_transitions,
            "parquet_strictly_sorted_ascending": True,
        },
        "ohlc_anomalies": ohlc_anomalies,
        "informational_diagnostics": {
            **informational_anomalies,
            "off_official_tick_grid_pct": round(
                (informational_anomalies["off_official_tick_grid_bars"] / max(1, total_clean_rows)) * 100.0, 4
            ),
            "outside_regular_session_samples": outside_session_samples,
            "large_jump_threshold_pts": jump_thr,
            "large_jump_samples": jump_samples,
        },
        "per_year": per_year_stats,
        "removed_records_log_sample": removed_samples,
    }
    return summary, session_minutes_all, session_minutes_0900_1825


def _compute_session_alignment(
    win_sessions_all: dict[str, set[str]],
    wdo_sessions_all: dict[str, set[str]],
    win_sessions_overlap_win: dict[str, set[str]],
    wdo_sessions_overlap_win: dict[str, set[str]],
) -> dict[str, Any]:
    """Audita alinhamento de pregões e sobreposição minuto a minuto entre WIN$ e WDO$."""
    win_days = set(win_sessions_all.keys())
    wdo_days = set(wdo_sessions_all.keys())
    common_days = sorted(win_days & wdo_days)
    win_only_days = sorted(win_days - wdo_days)
    wdo_only_days = sorted(wdo_days - win_days)
    union_days = win_days | wdo_days

    per_year: dict[str, dict[str, Any]] = {}
    years = sorted({d[:4] for d in union_days})
    for yr in years:
        w_y = {d for d in win_days if d.startswith(yr)}
        d_y = {d for d in wdo_days if d.startswith(yr)}
        c_y = w_y & d_y
        u_y = w_y | d_y
        per_year[yr] = {
            "win_sessions": len(w_y),
            "wdo_sessions": len(d_y),
            "common_sessions": len(c_y),
            "win_only_sessions": sorted(w_y - d_y),
            "wdo_only_sessions": sorted(d_y - w_y),
            "session_jaccard_pct": round((len(c_y) / max(1, len(u_y))) * 100.0, 4),
        }

    # Minute-level overlap on common sessions
    total_win_min_common = 0
    total_wdo_min_common = 0
    total_inter_min_common = 0

    total_win_min_0900_1825 = 0
    total_wdo_min_0900_1825 = 0
    total_inter_min_0900_1825 = 0
    wdo_1826_1830_tail_minutes = 0

    open_mismatch_days: list[dict[str, Any]] = []
    close_mismatch_0900_1825_days: list[dict[str, Any]] = []
    low_overlap_sessions: list[dict[str, Any]] = []

    for day in common_days:
        wm = win_sessions_all[day]
        dm = wdo_sessions_all[day]
        total_win_min_common += len(wm)
        total_wdo_min_common += len(dm)
        total_inter_min_common += len(wm & dm)

        wm_reg = win_sessions_overlap_win.get(day, set())
        dm_reg = wdo_sessions_overlap_win.get(day, set())
        inter_reg = wm_reg & dm_reg
        union_reg = wm_reg | dm_reg
        total_win_min_0900_1825 += len(wm_reg)
        total_wdo_min_0900_1825 += len(dm_reg)
        total_inter_min_0900_1825 += len(inter_reg)
        wdo_1826_1830_tail_minutes += sum(1 for t in dm if "18:25:00" < t <= "18:30:00")

        if wm_reg and dm_reg:
            w_first, d_first = min(wm_reg), min(dm_reg)
            w_last, d_last = max(wm_reg), max(dm_reg)
            if w_first != d_first and len(open_mismatch_days) < 25:
                open_mismatch_days.append({
                    "session_date": day,
                    "win_first_brt": w_first,
                    "wdo_first_brt": d_first,
                })
            if w_last != d_last and len(close_mismatch_0900_1825_days) < 25:
                close_mismatch_0900_1825_days.append({
                    "session_date": day,
                    "win_last_0900_1825_brt": w_last,
                    "wdo_last_0900_1825_brt": d_last,
                })
            ov_pct = (len(inter_reg) / max(1, len(union_reg))) * 100.0
            if ov_pct < 95.0:
                low_overlap_sessions.append({
                    "session_date": day,
                    "win_bars_0900_1825": len(wm_reg),
                    "wdo_bars_0900_1825": len(dm_reg),
                    "common_bars_0900_1825": len(inter_reg),
                    "overlap_pct": round(ov_pct, 2),
                })

    low_overlap_sessions.sort(key=lambda item: item["overlap_pct"])
    union_min_0900_1825 = total_win_min_0900_1825 + total_wdo_min_0900_1825 - total_inter_min_0900_1825

    return {
        "win_total_sessions": len(win_days),
        "wdo_total_sessions": len(wdo_days),
        "common_sessions": len(common_days),
        "win_only_sessions_count": len(win_only_days),
        "wdo_only_sessions_count": len(wdo_only_days),
        "win_only_sessions": win_only_days,
        "wdo_only_sessions": wdo_only_days,
        "session_jaccard_pct": round((len(common_days) / max(1, len(union_days))) * 100.0, 4),
        "minute_alignment_on_common_sessions": {
            "all_hours_win_bars": total_win_min_common,
            "all_hours_wdo_bars": total_wdo_min_common,
            "all_hours_exact_minute_matches": total_inter_min_common,
            "regular_overlap_window_brt": ["09:00:00", "18:25:00"],
            "win_bars_0900_1825": total_win_min_0900_1825,
            "wdo_bars_0900_1825": total_wdo_min_0900_1825,
            "exact_minute_matches_0900_1825": total_inter_min_0900_1825,
            "minute_jaccard_0900_1825_pct": round(
                (total_inter_min_0900_1825 / max(1, union_min_0900_1825)) * 100.0, 4
            ),
            "win_coverage_by_wdo_0900_1825_pct": round(
                (total_inter_min_0900_1825 / max(1, total_win_min_0900_1825)) * 100.0, 4
            ),
            "wdo_coverage_by_win_0900_1825_pct": round(
                (total_inter_min_0900_1825 / max(1, total_wdo_min_0900_1825)) * 100.0, 4
            ),
            "expected_wdo_tail_1826_1830_bars": wdo_1826_1830_tail_minutes,
            "note": (
                "Na B3, o pregão regular do WIN encerra às 18:25 BRT e o do WDO às 18:30 BRT; "
                "portanto a janela de 5 minutos (18:26–18:30 BRT) existe estruturalmente apenas no WDO$."
            ),
        },
        "opening_minute_mismatches_sample": open_mismatch_days,
        "closing_minute_0900_1825_mismatches_sample": close_mismatch_0900_1825_days,
        "low_overlap_sessions_lt_95pct_count": len(low_overlap_sessions),
        "low_overlap_sessions_lt_95pct_sample": low_overlap_sessions[:25],
        "per_year": per_year,
    }


def _verify_parquet_readback_duckdb(out_dir: Path) -> dict[str, Any]:
    """Valida leitura dos Parquets particionados via DuckDB respeitando memory_limit='1GB' e threads=2."""
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=2")
    results: dict[str, Any] = {}
    try:
        for sym in ("WIN$", "WDO$"):
            glob_path = (out_dir / sym / "year=*" / "data.parquet").as_posix()
            row = con.execute(
                f"""
                SELECT
                    COUNT(*) AS rows,
                    COUNT(DISTINCT datetime) AS distinct_dt,
                    COUNT(*) FILTER (WHERE datetime IS NULL OR open IS NULL OR high IS NULL OR low IS NULL OR close IS NULL OR tickvol IS NULL OR vol IS NULL OR spread IS NULL OR symbol IS NULL OR series_type IS NULL) AS any_nulls,
                    COUNT(*) FILTER (WHERE high < low OR high < open OR high < close OR low > open OR low > close OR open <= 0 OR close <= 0) AS invalid_ohlc,
                    COUNT(*) FILTER (WHERE symbol <> ? OR series_type <> ?) AS bad_tags,
                    MIN(year) AS min_year,
                    MAX(year) AS max_year
                FROM read_parquet(?, hive_partitioning=true)
                """,
                [sym, SERIES_TYPE_CANONICAL, glob_path],
            ).fetchone()
            assert row is not None
            results[sym] = {
                "rows": int(row[0]),
                "distinct_datetime": int(row[1]),
                "any_nulls": int(row[2]),
                "invalid_ohlc": int(row[3]),
                "bad_tags": int(row[4]),
                "min_year": int(row[5]),
                "max_year": int(row[6]),
                "duckdb_verified_ok": (
                    int(row[0]) > 0
                    and int(row[0]) == int(row[1])
                    and int(row[2]) == 0
                    and int(row[3]) == 0
                    and int(row[4]) == 0
                ),
            }
    finally:
        con.close()
    return results


def render_audit_markdown(report: dict[str, Any]) -> str:
    """Renderiza relatório de auditoria legível em Markdown com aviso explícito de rolagem."""
    win = report["symbols"]["WIN$"]
    wdo = report["symbols"]["WDO$"]
    align = report["session_alignment"]
    gov = report["governance"]
    schema = report["schema"]
    ddb = report["duckdb_readback_verification"]

    lines: list[str] = [
        "# Relatório de Auditoria — Conversão MT5 M1 CSV → Parquet (`WIN$` e `WDO$`, 2021–2026)",
        "",
        "> [!WARNING]",
        f"> **{report['rollover_adjustment_warning']['title']}**",
        f"> {report['rollover_adjustment_warning']['message']}",
        "> - **Regra obrigatória de uso:** NÃO utilizar preços retroativos brutos de `WIN$` ou `WDO$` para cálculo de tick, slippage em pontos/ticks, arredondamento à grade B3, custos nominais ou simulação de execução sem revisão e reconciliação com contratos individuais ou série não ajustada + fator de rolagem (`MANIFESTO_PRUMO_QUANT.md` v3.1, Seção 5.1).",
        "",
        "## 1. Governança, Travas Permanentes e Proteção de Holdout",
        "",
        "| Parâmetro | Valor Auditado |",
        "|---|---|",
        f"| **Decisão Operacional** | `{gov['operational_decision']}` |",
        f"| **`ORDERS_ENABLED`** | `{gov['orders_enabled']}` |",
        f"| **`FAIL_CLOSED`** | `{gov['fail_closed']}` |",
        f"| **`PRUMO_SEED` / `PYTHONHASHSEED`** | `{gov['prumo_seed']}` |",
        f"| **`WDO.costs_validated`** | `{gov['wdo_costs_validated']}` (`BLOQUEADO` até nota SINACOR real) |",
        f"| **CSVs Originais Preservados** | `{gov['raw_csvs_preserved_untouched']}` (somente leitura) |",
        f"| **Holdout Tocado / Avaliado?** | `{gov['holdout_evaluated_or_modified']}` (ETL/auditoria estrutural pura) |",
        f"| **Faixas Seladas de Holdout (Aviso)** | `{', '.join(gov['sealed_holdout_ranges_in_policy'])}` |",
        f"| **RAM RSS Pico / Teto v3.1** | `{report['hardware']['peak_rss_mb']:.2f} MB` / `2560.00 MB` |",
        "",
        "## 2. Schema Padronizado e Convenção Temporal",
        "",
        f"- **Diretório Parquet:** `{report['output_parquet_dir']}` (particionado em `<SYMBOL>/year=YYYY/data.parquet`, compressão `{schema['compression']}`).",
        f"- **Versão do Schema:** `{schema['schema_version']}`.",
        f"- **Convenção de `datetime`:** armazenado como **`{schema['datetime_arrow_type']}`** (`UTC`), convertido deterministicamente a partir do relógio local B3 do MT5 (**`{schema['source_timezone']}`**, offset fixo **`{schema['source_utc_offset']}`** — {schema['dst_note']}).",
        f"- **Particionamento por `year`:** calculado no fuso **`{schema['year_partition_timezone']}`** (ano do pregão B3).",
        "",
        "| Coluna | Tipo Arrow | Nullable | Observação |",
        "|---|---|---|---|",
    ]
    for col in schema["columns"]:
        lines.append(f"| `{col['name']}` | `{col['type']}` | `{col['nullable']}` | {col['description']} |")

    lines.extend([
        "",
        "## 3. Resumo Consolidado (`WIN$` vs `WDO$`)",
        "",
        "| Métrica | `WIN$` | `WDO$` |",
        "|---|---|---|",
        f"| `series_type` | `{win['series_type']}` | `{wdo['series_type']}` |",
        f"| Arquivos CSV fonte | `{len(win['source_files'])}` | `{len(wdo['source_files'])}` |",
        f"| Linhas brutas lidas | `{win['counts']['raw_rows_read']:,}` | `{wdo['counts']['raw_rows_read']:,}` |",
        f"| Linhas gravadas no Parquet | `{win['counts']['clean_rows_written']:,}` | `{wdo['counts']['clean_rows_written']:,}` |",
        f"| Linhas descartadas (total) | `{win['counts']['total_rows_dropped']:,}` | `{wdo['counts']['total_rows_dropped']:,}` |",
        f"| Duplicatas exatas removidas | `{win['duplicates']['exact_duplicates_removed']:,}` | `{wdo['duplicates']['exact_duplicates_removed']:,}` |",
        f"| Duplicatas conflitantes removidas | `{win['duplicates']['conflicting_duplicates_removed']:,}` | `{wdo['duplicates']['conflicting_duplicates_removed']:,}` |",
        f"| Nulos / erros de parse | `{win['nulls_and_parse_errors']['total_null_or_parse_errors']:,}` | `{wdo['nulls_and_parse_errors']['total_null_or_parse_errors']:,}` |",
        f"| Anomalias OHLC inválidas removidas | `{win['ohlc_anomalies']['total_invalid_ohlc_rows_dropped']:,}` | `{wdo['ohlc_anomalies']['total_invalid_ohlc_rows_dropped']:,}` |",
        f"| Transições não monotônicas (CSV) | `{win['monotonicity']['non_monotonic_raw_transitions']:,}` | `{wdo['monotonicity']['non_monotonic_raw_transitions']:,}` |",
        f"| Pregões únicos (BRT) | `{win['counts']['unique_sessions_brt']:,}` | `{wdo['counts']['unique_sessions_brt']:,}` |",
        f"| Cobertura BRT | `{win['time_coverage']['min_datetime_brt']}` → `{win['time_coverage']['max_datetime_brt']}` | `{wdo['time_coverage']['min_datetime_brt']}` → `{wdo['time_coverage']['max_datetime_brt']}` |",
        f"| Cobertura UTC | `{win['time_coverage']['min_datetime_utc']}` → `{win['time_coverage']['max_datetime_utc']}` | `{wdo['time_coverage']['min_datetime_utc']}` → `{wdo['time_coverage']['max_datetime_utc']}` |",
        f"| Barras fora da grade de tick B3 | `{win['informational_diagnostics']['off_official_tick_grid_bars']:,}` (`{win['informational_diagnostics']['off_official_tick_grid_pct']}%`) | `{wdo['informational_diagnostics']['off_official_tick_grid_bars']:,}` (`{wdo['informational_diagnostics']['off_official_tick_grid_pct']}%`) |",
        f"| Barras fora do horário regular B3 | `{win['informational_diagnostics']['outside_regular_session_bars']:,}` | `{wdo['informational_diagnostics']['outside_regular_session_bars']:,}` |",
        f"| Barras `high == low` (zero range) | `{win['informational_diagnostics']['zero_range_bars_high_eq_low']:,}` | `{wdo['informational_diagnostics']['zero_range_bars_high_eq_low']:,}` |",
        f"| Barras `vol == 0` | `{win['informational_diagnostics']['zero_vol_bars']:,}` | `{wdo['informational_diagnostics']['zero_vol_bars']:,}` |",
        f"| Compressão CSV → Parquet (ZSTD) | `{win['counts']['compression_ratio_csv_to_parquet']}x` (`{win['counts']['total_csv_bytes']:,}` → `{win['counts']['total_parquet_bytes']:,}` B) | `{wdo['counts']['compression_ratio_csv_to_parquet']}x` (`{wdo['counts']['total_csv_bytes']:,}` → `{wdo['counts']['total_parquet_bytes']:,}` B) |",
        f"| Leitura DuckDB verificada | `{ddb['WIN$']['duckdb_verified_ok']}` (`nulls={ddb['WIN$']['any_nulls']}`, `bad_ohlc={ddb['WIN$']['invalid_ohlc']}`) | `{ddb['WDO$']['duckdb_verified_ok']}` (`nulls={ddb['WDO$']['any_nulls']}`, `bad_ohlc={ddb['WDO$']['invalid_ohlc']}`) |",
        "",
        "## 4. Evidência Quantitativa do Ajuste por Rolagem por Ano (Grade de Tick B3)",
        "",
        "Percentual de barras cujos preços OHLC **não** caem na grade oficial de tick da B3 (`5,0 pts` para `WIN`; `0,5 pt` para `WDO`), comprovando o ajuste retroativo das séries contínuas `WIN$` e `WDO$`:",
        "",
        "| Ano | `WIN$` Barras | `WIN$` Fora da Grade 5 pts | `WIN$` Close Min–Max | `WDO$` Barras | `WDO$` Fora da Grade 0,5 pt | `WDO$` Close Min–Max |",
        "|---|---|---|---|---|---|---|",
    ])

    all_years = sorted(set(win["per_year"].keys()) | set(wdo["per_year"].keys()))
    for yr in all_years:
        wy = win["per_year"].get(yr, {})
        dy = wdo["per_year"].get(yr, {})
        lines.append(
            f"| `{yr}` | `{wy.get('rows', 0):,}` | `{wy.get('off_official_tick_grid_bars', 0):,}` (`{wy.get('off_official_tick_grid_pct', 0.0)}%`) | `{wy.get('min_close', '-')}` – `{wy.get('max_close', '-')}` | "
            f"`{dy.get('rows', 0):,}` | `{dy.get('off_official_tick_grid_bars', 0):,}` (`{dy.get('off_official_tick_grid_pct', 0.0)}%`) | `{dy.get('min_close', '-')}` – `{dy.get('max_close', '-')}` |"
        )

    ma = align["minute_alignment_on_common_sessions"]
    lines.extend([
        "",
        "## 5. Alinhamento de Pregões e Minutos (`WIN$` vs `WDO$`)",
        "",
        f"- **Pregões `WIN$`:** `{align['win_total_sessions']}` | **Pregões `WDO$`:** `{align['wdo_total_sessions']}` | **Em comum:** `{align['common_sessions']}` (Jaccard: **`{align['session_jaccard_pct']}%`**).",
        f"- **Pregões exclusivos `WIN$` (`{align['win_only_sessions_count']}`):** `{', '.join(align['win_only_sessions']) if align['win_only_sessions'] else 'nenhum'}`.",
        f"- **Pregões exclusivos `WDO$` (`{align['wdo_only_sessions_count']}`):** `{', '.join(align['wdo_only_sessions']) if align['wdo_only_sessions'] else 'nenhum'}`.",
        f"- **Alinhamento minuto a minuto na janela regular comum (`09:00–18:25` BRT):** `{ma['exact_minute_matches_0900_1825']:,}` correspondências exatas (Jaccard: **`{ma['minute_jaccard_0900_1825_pct']}%`**, cobertura `WIN$` por `WDO$`: `{ma['win_coverage_by_wdo_0900_1825_pct']}%`, cobertura `WDO$` por `WIN$`: `{ma['wdo_coverage_by_win_0900_1825_pct']}%`).",
        f"- **Cauda estrutural `18:26–18:30` BRT (exclusiva do `WDO$`):** `{ma['expected_wdo_tail_1826_1830_bars']:,}` barras.",
        f"- **Pregões comuns com sobreposição `< 95%` (09:00–18:25):** `{align['low_overlap_sessions_lt_95pct_count']}`.",
        "",
        "| Ano | Pregões `WIN$` | Pregões `WDO$` | Comuns | Exclusivos `WIN$` | Exclusivos `WDO$` | Jaccard (%) |",
        "|---|---|---|---|---|---|---|",
    ])
    for yr, st in align["per_year"].items():
        wo = ", ".join(st["win_only_sessions"]) if st["win_only_sessions"] else "—"
        do = ", ".join(st["wdo_only_sessions"]) if st["wdo_only_sessions"] else "—"
        lines.append(
            f"| `{yr}` | `{st['win_sessions']}` | `{st['wdo_sessions']}` | `{st['common_sessions']}` | `{wo}` | `{do}` | `{st['session_jaccard_pct']}%` |"
        )

    lines.extend([
        "",
        "## 6. Proveniência SHA-256 (CSVs Originais e Partições Parquet)",
        "",
        "### Arquivos CSV Brutos (Intactos)",
        "",
        "| Símbolo | Arquivo | Tamanho (B) | Linhas | SHA-256 |",
        "|---|---|---|---|---|",
    ])
    for sym in ("WIN$", "WDO$"):
        for sf in report["symbols"][sym]["source_files"]:
            lines.append(
                f"| `{sym}` | `{sf['file_name']}` | `{sf['bytes']:,}` | `{sf['raw_data_rows']:,}` | `{sf['sha256']}` |"
            )

    excluded_files = report.get("excluded_source_files", [])
    if excluded_files:
        lines.extend([
            "",
            "### Arquivos Excluídos da Ingestão M1 (Preservados Intactos na Origem)",
            "",
            "| Arquivo | Tamanho (B) | Motivo da Exclusão | Original Preservado |",
            "|---|---|---|---|",
        ])
        for ef in excluded_files:
            lines.append(
                f"| `{ef['file_name']}` | `{ef['bytes']:,}` | `{ef['reason']}` | `{ef['original_preserved']}` |"
            )

    lines.extend([
        "",
        "### Partições Parquet Geradas",
        "",
        "| Símbolo | Ano | Linhas | Pregões | Tamanho (B) | SHA-256 |",
        "|---|---|---|---|---|---|",
    ])
    for sym in ("WIN$", "WDO$"):
        for pf in report["symbols"][sym]["parquet_partitions"]:
            lines.append(
                f"| `{sym}` | `{pf['year']}` | `{pf['rows']:,}` | `{pf['sessions']}` | `{pf['bytes']:,}` | `{pf['sha256']}` |"
            )

    lines.append("")
    return "\n".join(lines)


def convert_and_audit_mt5_m1_csvs(
    *,
    win_csvs: Sequence[Path],
    wdo_csvs: Sequence[Path],
    out_parquet_dir: Path,
    audit_json_path: Path | None = None,
    audit_md_path: Path | None = None,
    excluded_source_files: Sequence[dict[str, Any]] | None = None,
    compression: str = "zstd",
) -> dict[str, Any]:
    """Executa conversão completa WIN$/WDO$ CSV -> Parquet particionado por ano + auditoria JSON/MD."""
    assert_runtime_safety_locks()
    hb_start = hardware_budget.enforce_memory_budget(context="convert_mt5_m1_start")

    out_parquet_dir = Path(out_parquet_dir).resolve()
    out_parquet_dir.mkdir(parents=True, exist_ok=True)

    win_summary, win_all, win_reg = _convert_single_symbol(
        "WIN$", win_csvs, out_parquet_dir, compression=compression
    )
    wdo_summary, wdo_all, wdo_reg = _convert_single_symbol(
        "WDO$", wdo_csvs, out_parquet_dir, compression=compression
    )

    alignment = _compute_session_alignment(win_all, wdo_all, win_reg, wdo_reg)
    duckdb_check = _verify_parquet_readback_duckdb(out_parquet_dir)

    if not (duckdb_check["WIN$"]["duckdb_verified_ok"] and duckdb_check["WDO$"]["duckdb_verified_ok"]):
        raise RuntimeError(f"Falha fail-closed na verificação de leitura DuckDB dos Parquets: {duckdb_check}")

    # Load holdout policy purely read-only to document sealed ranges in the report (without touching holdout)
    policy_ranges: list[str] = []
    try:
        hp = holdout_guard.load_holdout_policy()
        for start_s, end_s in hp.get("sealed_ranges", ()):
            policy_ranges.append(f"{start_s}..{end_s} (default)")
        exp_m1 = hp.get("boundaries", {}).get("expanded_m1_win", {})
        if exp_m1.get("oos_holdout_start") and exp_m1.get("oos_holdout_end"):
            policy_ranges.append(
                f"{exp_m1['oos_holdout_start']}..{exp_m1['oos_holdout_end']} (expanded_m1_win)"
            )
    except Exception:
        policy_ranges = ["2026-01-07..2026-03-13 (default)", "2026-11-24..2026-12-16 (expanded_m1_win)"]

    hb_end = hardware_budget.enforce_memory_budget(context="convert_mt5_m1_finish")
    rss_mb = max(float(hb_start["rss_mb"]), float(hb_end["rss_mb"]), float(hardware_budget.get_process_rss_mb()))

    report: dict[str, Any] = {
        "schema_report_version": "prumo-mt5-m1-parquet-audit-v1",
        "generated_at_utc": datetime.now(tz=UTC).isoformat(),
        "output_parquet_dir": str(out_parquet_dir),
        "governance": {
            "manifesto_version": "v3.1",
            "operational_decision": "AGUARDAR",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
            "prumo_seed": 42,
            "pythonhashseed": 42,
            "win_costs_validated": True,
            "wdo_costs_validated": False,
            "wdo_status": "BLOQUEADO",
            "raw_csvs_preserved_untouched": True,
            "holdout_evaluated_or_modified": False,
            "sealed_holdout_ranges_in_policy": policy_ranges,
            "holdout_warning": (
                "Os arquivos Parquet 2026 cobrem datas que intersectam faixas seladas de Holdout. "
                "Esta rotina executou apenas ETL e auditoria estrutural de higiene; nenhuma pesquisa, "
                "ajuste de parâmetros ou avaliação de estratégia foi realizada sobre o Holdout. "
                "Qualquer uso futuro em pesquisa DEVE acionar holdout_guard."
            ),
        },
        "rollover_adjustment_warning": {
            "severity": "CRITICAL",
            "series_type": SERIES_TYPE_CANONICAL,
            "title": "Séries Contínuas Ajustadas por Rolagem (WIN$ e WDO$)",
            "message": ROLLOVER_WARNING_PT,
            "prohibited_uses_without_review": [
                "arredondamento_direto_grade_tick_b3",
                "estimativa_slippage_em_ticks_sobre_precos_retroativos_brutos",
                "simulacao_execucao_fiel_ou_valor_nocional_sem_fator_de_rolagem",
            ],
            "manifesto_reference": "MANIFESTO_PRUMO_QUANT.md v3.1 — Seção 5.1 (Protocolo Formal de Rolagem de Contratos)",
        },
        "schema": {
            "schema_version": SCHEMA_VERSION,
            "compression": compression,
            "partitioning": "<symbol>/year=YYYY/data.parquet",
            "datetime_arrow_type": "timestamp[us, tz=UTC]",
            "source_timezone": "America/Sao_Paulo",
            "source_utc_offset": "-03:00",
            "year_partition_timezone": "America/Sao_Paulo",
            "dst_note": "O Brasil aboliu o horário de verão em 2019 (Decreto 9.772/2019); em 2021–2026 America/Sao_Paulo equivale a UTC-03:00 fixo.",
            "columns": [
                {"name": "datetime", "type": "timestamp[us, tz=UTC]", "nullable": False, "description": "Instante UTC convertido de America/Sao_Paulo (-03:00) do MT5"},
                {"name": "open", "type": "float64", "nullable": False, "description": "Preço de abertura da barra M1 (série ajustada por rolagem)"},
                {"name": "high", "type": "float64", "nullable": False, "description": "Preço máximo da barra M1 (série ajustada por rolagem)"},
                {"name": "low", "type": "float64", "nullable": False, "description": "Preço mínimo da barra M1 (série ajustada por rolagem)"},
                {"name": "close", "type": "float64", "nullable": False, "description": "Preço de fechamento da barra M1 (série ajustada por rolagem)"},
                {"name": "tickvol", "type": "int64", "nullable": False, "description": "Volume de ticks reportado pelo MT5"},
                {"name": "vol", "type": "int64", "nullable": False, "description": "Volume real (contratos) reportado pelo MT5"},
                {"name": "spread", "type": "int32", "nullable": False, "description": "Spread reportado pelo MT5"},
                {"name": "symbol", "type": "string", "nullable": False, "description": "Símbolo MT5 canônico ('WIN$' ou 'WDO$')"},
                {"name": "series_type", "type": "string", "nullable": False, "description": "Tipo da série ('adjusted_continuous')"},
            ],
        },
        "symbols": {
            "WIN$": win_summary,
            "WDO$": wdo_summary,
        },
        "excluded_source_files": list(excluded_source_files or []),
        "session_alignment": alignment,
        "duckdb_readback_verification": duckdb_check,
        "hardware": {
            "peak_rss_mb": round(rss_mb, 3),
            "budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
            "within_budget": bool(rss_mb <= hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0),
        },
    }

    manifest_path = out_parquet_dir / "manifest.json"
    _write_json_atomic(manifest_path, report)

    if audit_json_path is not None:
        _write_json_atomic(Path(audit_json_path), report)

    if audit_md_path is not None:
        md_text = render_audit_markdown(report)
        _write_text_atomic(Path(audit_md_path), md_text)

    return report
