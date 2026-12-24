"""Auditor em Streaming de Ticks WIN (B3/MT5) — PRUMO QUANT.

Ferramenta isolada 100% somente-leitura sobre o arquivo de entrada em `tools/audit_win_ticks_stream.py`.

Capacidades e invariantes constitucionais (MANIFESTO_PRUMO_QUANT.md v3.1):
- Cálculo de SHA-256 em streaming (blocos de tamanho fixo, memória O(1)) para CSV/TSV e Parquet.
- Leitura em streaming de ticks WIN (MT5 CSV/TSV ou Parquet em lotes `iter_batches`),
  adequada a Intel Celeron 6305 / 8 GB RAM (`hardware_budget.enforce_memory_budget()`).
- Especificação B3 WIN congelada: `R$ 0,20/pt`, tick `5 pts = R$ 1,00`, pregão regular `09:00-18:25` BRT.
- Quarentena fail-closed de flags MT5 ambíguas (ex.: `BUY|SELL` simultâneos `120`/`1144`,
  trade sem direção `24`/`1048`, direção sem trade `32`/`64`, flag nula `0`/`1024`, bits
  desconhecidos): grava registros ambíguos em JSONL atômico (`.tmp` -> `os.replace`) e falha
  fechado (`status="FAIL"`) sempre que `quarantined_rows > max_quarantined_rows` (padrão `0`).
- Detecção fail-closed de arquivo ausente, vazio, encoding/binário corrompido, Parquet corrompido,
  colunas ausentes, linhas truncadas/malformadas, preços inválidos/fora da grade de 5 pts,
  book cruzado (`bid > ask`), volume negativo, regressão de timestamp e divergência de SHA-256.
- Relatório JSON estruturado `PASS`/`FAIL` determinístico, mantendo permanentemente:
  `orders_enabled=False`, `entry_permitted=False`, `fail_closed=True`,
  `operational_decision="AGUARDAR"`, `seed=42`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, IO, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import hardware_budget, research_ledger, safety  # noqa: E402

SCHEMA_VERSION = "prumo-win-ticks-stream-audit-v1"
PRUMO_SEED = 42
BRT = timezone(timedelta(hours=-3))

# Especificação congelada B3 WIN (config/params.yaml / MANIFESTO v3.1)
WIN_SYMBOL = "WIN"
WIN_POINT_VALUE_BRL = 0.20
WIN_TICK_SIZE_POINTS = 5.0
WIN_TICK_VALUE_BRL = 1.00
WIN_REGULAR_OPEN_BRT = "09:00:00"
WIN_REGULAR_CLOSE_BRT = "18:25:00"

# Orçamento computacional (8 GB RAM / Celeron 6305)
DEFAULT_CHUNK_BYTES = 1024 * 1024  # 1 MiB
DEFAULT_BATCH_SIZE = 25_000
MAX_SAFE_BATCH_SIZE = 50_000
MAX_SAMPLE_ITEMS = 25

# Máscaras oficiais de flags de tick MetaTrader 5 (B3 / Rico-PRD)
TICK_FLAG_BID = 0x02          # 2
TICK_FLAG_ASK = 0x04          # 4
TICK_FLAG_LAST = 0x08         # 8
TICK_FLAG_VOLUME = 0x10       # 16
TICK_FLAG_BUY = 0x20          # 32
TICK_FLAG_SELL = 0x40         # 64
TICK_FLAG_MT5_EXT_1024 = 0x0400  # 1024 (bit estendido observado em copy_ticks_* MT5 B3)

KNOWN_CORE_FLAGS_MASK = (
    TICK_FLAG_BID
    | TICK_FLAG_ASK
    | TICK_FLAG_LAST
    | TICK_FLAG_VOLUME
    | TICK_FLAG_BUY
    | TICK_FLAG_SELL
)  # 0x7E (126)

KNOWN_ALLOWED_FLAGS_MASK = KNOWN_CORE_FLAGS_MASK | TICK_FLAG_MT5_EXT_1024  # 0x047E

_PARQUET_MAGIC = b"PAR1"


def sha256_file_streaming(path: Path, chunk_bytes: int = DEFAULT_CHUNK_BYTES) -> str:
    """Calcula SHA-256 em streaming com memória constante O(chunk_bytes)."""
    size = int(chunk_bytes)
    if size < 64:
        raise ValueError(f"chunk_bytes inválido ({size}): mínimo 64 bytes.")
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            buf = fh.read(size)
            if not buf:
                break
            digest.update(buf)
    return digest.hexdigest()


def is_on_win_tick_grid(price: float, tick_size: float = WIN_TICK_SIZE_POINTS, tol: float = 1e-6) -> bool:
    """Verifica se o preço respeita exatamente a grade de tick do WIN (5 pts)."""
    if not math.isfinite(price) or price <= 0.0 or tick_size <= 0.0:
        return False
    scaled = price / tick_size
    return abs(scaled - round(scaled)) <= tol


def classify_tick_flags(flags: int) -> tuple[str, str | None]:
    """Classifica bitmask de flags MT5 de tick WIN; retorna `(classe, motivo_quarentena_ou_None)`.

    Qualquer bitmask ambígua (ex.: BUY e SELL simultâneos, trade sem lado agressor,
    lado agressor sem trade, flags zeradas ou bits desconhecidos) é enviada para quarentena
    em fail-closed (nunca coagida silenciosamente).
    """
    if isinstance(flags, bool) or not isinstance(flags, int) or flags < 0:
        raise ValueError(f"Valor de flags inválido (esperado inteiro >= 0): {flags!r}")

    if (flags & ~KNOWN_ALLOWED_FLAGS_MASK) != 0:
        return ("AMBIGUOUS", "UNKNOWN_FLAG_BITS")

    core = flags & KNOWN_CORE_FLAGS_MASK
    if core == 0:
        return ("AMBIGUOUS", "ZERO_CORE_FLAGS")

    has_bid = bool(core & TICK_FLAG_BID)
    has_ask = bool(core & TICK_FLAG_ASK)
    has_last = bool(core & TICK_FLAG_LAST)
    has_vol = bool(core & TICK_FLAG_VOLUME)
    has_buy = bool(core & TICK_FLAG_BUY)
    has_sell = bool(core & TICK_FLAG_SELL)

    if has_buy and has_sell:
        return ("AMBIGUOUS", "BOTH_BUY_AND_SELL")
    if (has_last or has_vol) and not (has_buy or has_sell):
        return ("AMBIGUOUS", "TRADE_WITHOUT_DIRECTION")
    if (has_buy or has_sell) and not (has_last or has_vol):
        return ("AMBIGUOUS", "DIRECTION_WITHOUT_TRADE")

    is_quote = has_bid or has_ask
    is_trade = has_last or has_vol
    if is_quote and is_trade:
        return ("QUOTE_AND_TRADE_BUY" if has_buy else "QUOTE_AND_TRADE_SELL", None)
    if is_trade:
        return ("TRADE_BUY" if has_buy else "TRADE_SELL", None)
    return ("QUOTE_ONLY", None)


def _clamp_batch_size(batch_size: int) -> int:
    val = int(batch_size)
    if val < 1:
        raise ValueError(f"batch_size inválido ({val}): mínimo 1.")
    return min(val, MAX_SAFE_BATCH_SIZE)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    try:
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _parse_optional_float(raw: Any, *, field_name: str) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f"Campo numérico '{field_name}' não pode ser booleano: {raw!r}")
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"Campo '{field_name}' não finito: {raw!r}")
        return val
    s = str(raw).strip()
    if s == "":
        return None
    val = float(s)
    if not math.isfinite(val):
        raise ValueError(f"Campo '{field_name}' não finito: {raw!r}")
    return val


def _parse_strict_flags(raw: Any) -> int:
    if raw is None or isinstance(raw, bool):
        raise ValueError(f"Flag ausente ou booleana: {raw!r}")
    if isinstance(raw, int):
        if raw < 0:
            raise ValueError(f"Flag negativa: {raw}")
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw) or raw < 0 or raw != int(raw):
            raise ValueError(f"Flag não inteira: {raw!r}")
        return int(raw)
    s = str(raw).strip()
    if not s or not s.isdigit():
        raise ValueError(f"Flag malformada: {raw!r}")
    return int(s)


def _parse_date_time_brt(date_raw: str, time_raw: str) -> tuple[int, str, str]:
    """Converte `<DATE>` (`YYYY.MM.DD`/`YYYY-MM-DD`) e `<TIME>` (`HH:MM:SS[.mmm]`) em `(epoch_ms, iso_brt, hhmmss)`."""
    d_s = date_raw.strip()
    t_s = time_raw.strip()
    if len(d_s) != 10 or len(t_s) < 8:
        raise ValueError(f"Timestamp malformado: date={d_s!r} time={t_s!r}")
    sep_d = d_s[4]
    if sep_d not in (".", "-") or d_s[7] != sep_d:
        raise ValueError(f"Data malformada: {d_s!r}")
    year = int(d_s[0:4])
    month = int(d_s[5:7])
    day = int(d_s[8:10])
    if t_s[2] != ":" or t_s[5] != ":":
        raise ValueError(f"Hora malformada: {t_s!r}")
    hour = int(t_s[0:2])
    minute = int(t_s[3:5])
    second = int(t_s[6:8])
    microsecond = 0
    if len(t_s) > 8:
        if t_s[8] != ".":
            raise ValueError(f"Subsegundos malformados: {t_s!r}")
        frac = t_s[9:]
        if not frac.isdigit() or len(frac) > 6:
            raise ValueError(f"Fração de segundo inválida: {t_s!r}")
        microsecond = int(frac.ljust(6, "0"))
    dt_brt = datetime(year, month, day, hour, minute, second, microsecond, tzinfo=BRT)
    epoch_ms = int(round(dt_brt.timestamp() * 1000.0))
    ms_part = microsecond // 1000
    iso_brt = dt_brt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms_part:03d}-03:00"
    hhmmss = dt_brt.strftime("%H:%M:%S")
    return epoch_ms, iso_brt, hhmmss


def _parse_iso_or_epoch_ts(
    *,
    ts_str: Any = None,
    time_msc: Any = None,
    time_sec: Any = None,
) -> tuple[int, str, str]:
    """Normaliza timestamp ISO-8601 (UTC/BRT) ou `time_msc`/`time` em `(epoch_ms, iso_brt, hhmmss)`."""
    if ts_str is not None and str(ts_str).strip() != "":
        raw = str(ts_str).strip()
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BRT)
        dt_brt = dt.astimezone(BRT)
        epoch_ms = int(round(dt_brt.timestamp() * 1000.0))
        iso_brt = dt_brt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt_brt.microsecond // 1000:03d}-03:00"
        return epoch_ms, iso_brt, dt_brt.strftime("%H:%M:%S")

    if time_msc is not None and str(time_msc).strip() != "":
        val = float(time_msc)
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"time_msc inválido: {time_msc!r}")
        dt_brt = datetime.fromtimestamp(val / 1000.0, tz=timezone.utc).astimezone(BRT)
        iso_brt = dt_brt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt_brt.microsecond // 1000:03d}-03:00"
        return int(round(val)), iso_brt, dt_brt.strftime("%H:%M:%S")

    if time_sec is not None and str(time_sec).strip() != "":
        val = float(time_sec)
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"time inválido: {time_sec!r}")
        dt_brt = datetime.fromtimestamp(val, tz=timezone.utc).astimezone(BRT)
        iso_brt = dt_brt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt_brt.microsecond // 1000:03d}-03:00"
        return int(round(val * 1000.0)), iso_brt, dt_brt.strftime("%H:%M:%S")

    raise ValueError("Timestamp ausente na linha.")


def _detect_format(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        return "parquet"
    if suffix in {".csv", ".tsv", ".txt"}:
        return "csv"
    with path.open("rb") as fh:
        head = fh.read(4)
    if head == _PARQUET_MAGIC:
        return "parquet"
    return "csv"


class _QuarantineWriter:
    """Escritor JSONL em streaming com commit atômico (.tmp -> os.replace) somente se houver quarentena."""

    def __init__(self, target_path: Path | None) -> None:
        self._target = target_path
        self._tmp: Path | None = None
        self._fh: IO[str] | None = None
        self.written_count = 0

    def write(self, record: dict[str, Any]) -> None:
        if self._target is None:
            return
        if self._fh is None:
            self._target.parent.mkdir(parents=True, exist_ok=True)
            self._tmp = self._target.with_name(f".{self._target.name}.tmp")
            self._fh = self._tmp.open("w", encoding="utf-8", newline="\n")
        self._fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.written_count += 1

    def commit(self) -> tuple[str | None, str | None]:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
        if self._target is not None and self._tmp is not None and self._tmp.exists():
            if self.written_count > 0:
                os.replace(self._tmp, self._target)
                return str(self._target), sha256_file_streaming(self._target)
            try:
                self._tmp.unlink()
            except OSError:
                pass
        return None, None

    def abort(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
        if self._tmp is not None and self._tmp.exists():
            try:
                self._tmp.unlink()
            except OSError:
                pass


class _AuditAccumulator:
    """Acumulador O(1) de métricas, erros de corrupção e quarentena em streaming."""

    def __init__(self, *, quarantine_writer: _QuarantineWriter, fail_on_outside_session: bool) -> None:
        self.q_writer = quarantine_writer
        self.fail_on_outside_session = fail_on_outside_session
        self.total_rows = 0
        self.valid_rows = 0
        self.corrupt_rows = 0
        self.quarantined_rows = 0
        self.has_bid_rows = 0
        self.has_ask_rows = 0
        self.has_bbo_rows = 0
        self.has_last_rows = 0
        self.crossed_book_rows = 0
        self.off_tick_rows = 0
        self.non_positive_price_rows = 0
        self.negative_volume_rows = 0
        self.timestamp_regressions = 0
        self.outside_regular_session_rows = 0
        self.flags_histogram: Counter[str] = Counter()
        self.flag_class_counts: Counter[str] = Counter()
        self.quarantine_reasons: Counter[str] = Counter()
        self.quarantine_sample: list[dict[str, Any]] = []
        self.corruption_errors: list[dict[str, Any]] = []
        self.fatal_failure_codes: list[str] = []
        self.first_timestamp: str | None = None
        self.last_timestamp: str | None = None
        self._prev_epoch_ms: int | None = None

    def add_corruption_error(self, code: str, message: str, *, row_number: int | None = None, preview: str | None = None) -> None:
        if code not in self.fatal_failure_codes:
            self.fatal_failure_codes.append(code)
        if len(self.corruption_errors) < MAX_SAMPLE_ITEMS:
            entry: dict[str, Any] = {"code": code, "message": message}
            if row_number is not None:
                entry["row_number"] = row_number
            if preview is not None:
                entry["raw_preview"] = preview[:160]
            self.corruption_errors.append(entry)

    def process_row(
        self,
        *,
        row_number: int,
        epoch_ms: int,
        iso_brt: str,
        hhmmss: str,
        bid: float | None,
        ask: float | None,
        last: float | None,
        volume: float | None,
        flags_raw: Any,
        raw_preview: str | None = None,
    ) -> None:
        self.total_rows += 1

        if self.first_timestamp is None or iso_brt < self.first_timestamp:
            self.first_timestamp = iso_brt
        if self.last_timestamp is None or iso_brt > self.last_timestamp:
            self.last_timestamp = iso_brt

        if self._prev_epoch_ms is not None and epoch_ms < self._prev_epoch_ms:
            self.timestamp_regressions += 1
            self.corrupt_rows += 1
            self.add_corruption_error(
                "TIMESTAMP_REGRESSION",
                f"Regressão de timestamp na linha {row_number}: {epoch_ms} < {self._prev_epoch_ms}",
                row_number=row_number,
                preview=raw_preview,
            )
            self._prev_epoch_ms = epoch_ms
            return
        self._prev_epoch_ms = epoch_ms

        if hhmmss < WIN_REGULAR_OPEN_BRT or hhmmss > WIN_REGULAR_CLOSE_BRT:
            self.outside_regular_session_rows += 1

        # Pelo menos um preço válido deve existir (bid, ask ou last)
        if bid is None and ask is None and last is None:
            self.corrupt_rows += 1
            self.add_corruption_error(
                "CORRUPT_ROWS",
                f"Linha {row_number} sem preço (bid/ask/last ausentes).",
                row_number=row_number,
                preview=raw_preview,
            )
            return

        # Preços não positivos (<= 0)
        for pname, pval in (("bid", bid), ("ask", ask), ("last", last)):
            if pval is not None and pval <= 0.0:
                self.non_positive_price_rows += 1
                self.corrupt_rows += 1
                self.add_corruption_error(
                    "NON_POSITIVE_PRICE",
                    f"Preço {pname} <= 0 na linha {row_number}: {pval}",
                    row_number=row_number,
                    preview=raw_preview,
                )
                return

        if bid is not None:
            self.has_bid_rows += 1
        if ask is not None:
            self.has_ask_rows += 1
        if bid is not None and ask is not None:
            self.has_bbo_rows += 1
            if bid > ask:
                self.crossed_book_rows += 1
                self.corrupt_rows += 1
                self.add_corruption_error(
                    "CROSSED_BOOK",
                    f"Book cruzado na linha {row_number}: bid={bid} > ask={ask}",
                    row_number=row_number,
                    preview=raw_preview,
                )
                return
        if last is not None:
            self.has_last_rows += 1

        # Grade oficial de tick WIN (5 pts)
        for pname, pval in (("bid", bid), ("ask", ask), ("last", last)):
            if pval is not None and not is_on_win_tick_grid(pval):
                self.off_tick_rows += 1
                self.corrupt_rows += 1
                self.add_corruption_error(
                    "OFF_TICK_GRID",
                    f"Preço {pname} fora da grade de tick WIN (5 pts) na linha {row_number}: {pval}",
                    row_number=row_number,
                    preview=raw_preview,
                )
                return

        if volume is not None and volume < 0.0:
            self.negative_volume_rows += 1
            self.corrupt_rows += 1
            self.add_corruption_error(
                "NEGATIVE_VOLUME",
                f"Volume negativo na linha {row_number}: {volume}",
                row_number=row_number,
                preview=raw_preview,
            )
            return

        try:
            flags_int = _parse_strict_flags(flags_raw)
        except ValueError as exc:
            self.corrupt_rows += 1
            self.add_corruption_error(
                "CORRUPT_ROWS",
                f"Flags inválidas na linha {row_number}: {exc}",
                row_number=row_number,
                preview=raw_preview,
            )
            return

        self.flags_histogram[str(flags_int)] += 1
        flag_class, q_reason = classify_tick_flags(flags_int)
        self.flag_class_counts[flag_class] += 1

        if q_reason is not None:
            self.quarantined_rows += 1
            self.quarantine_reasons[q_reason] += 1
            q_rec = {
                "row_number": row_number,
                "reason": q_reason,
                "flags": flags_int,
                "timestamp_brt": iso_brt,
                "bid": bid,
                "ask": ask,
                "last": last,
                "volume": volume,
            }
            if raw_preview is not None:
                q_rec["raw_preview"] = raw_preview[:160]
            self.q_writer.write(q_rec)
            if len(self.quarantine_sample) < MAX_SAMPLE_ITEMS:
                self.quarantine_sample.append(q_rec)
            return

        self.valid_rows += 1


def _normalize_col_name(col: str) -> str:
    return col.strip().strip("<>").strip().lower()


def _audit_csv_stream(path: Path, acc: _AuditAccumulator, *, batch_size: int) -> float:
    peak_rss_mb = hardware_budget.get_process_rss_mb()

    with path.open("rb") as fh:
        header_raw = fh.readline()
        if not header_raw:
            acc.add_corruption_error("EMPTY_FILE", "Arquivo CSV vazio (0 bytes).")
            return peak_rss_mb
        if b"\x00" in header_raw:
            acc.add_corruption_error("CORRUPT_ENCODING", "Bytes NUL detectados no cabeçalho do arquivo CSV.")
            return peak_rss_mb
        try:
            header_text = header_raw.decode("utf-8-sig").strip("\r\n")
        except UnicodeDecodeError as exc:
            acc.add_corruption_error("CORRUPT_ENCODING", f"Cabeçalho com encoding UTF-8 inválido: {exc}")
            return peak_rss_mb

        if not header_text.strip():
            acc.add_corruption_error("EMPTY_FILE", "Cabeçalho CSV vazio.")
            return peak_rss_mb

        if "\t" in header_text:
            delimiter = "\t"
        elif ";" in header_text:
            delimiter = ";"
        else:
            delimiter = ","

        raw_cols = [c.strip() for c in header_text.split(delimiter)]
        norm_cols = [_normalize_col_name(c) for c in raw_cols]
        col_idx = {name: i for i, name in enumerate(norm_cols)}
        expected_ncols = len(raw_cols)

        has_date_time = "date" in col_idx and "time" in col_idx
        has_single_ts = any(k in col_idx for k in ("timestamp_brt", "timestamp_utc", "time_msc", "time"))
        has_price = any(k in col_idx for k in ("last", "bid", "ask"))
        has_flags = "flags" in col_idx

        missing: list[str] = []
        if not (has_date_time or has_single_ts):
            missing.append("timestamp(<DATE>+<TIME>|timestamp_brt|timestamp_utc|time_msc)")
        if not has_price:
            missing.append("price(<LAST>|<BID>|<ASK>)")
        if not has_flags:
            missing.append("flags(<FLAGS>)")
        if missing:
            acc.add_corruption_error(
                "MISSING_REQUIRED_COLUMNS",
                f"Colunas obrigatórias ausentes no CSV: {', '.join(missing)}",
            )
            return peak_rss_mb

        idx_date = col_idx.get("date")
        idx_time = col_idx.get("time")
        idx_ts_brt = col_idx.get("timestamp_brt")
        idx_ts_utc = col_idx.get("timestamp_utc")
        idx_time_msc = col_idx.get("time_msc")
        idx_bid = col_idx.get("bid")
        idx_ask = col_idx.get("ask")
        idx_last = col_idx.get("last")
        idx_vol = col_idx.get("volume_real") if "volume_real" in col_idx else col_idx.get("volume")
        idx_flags = col_idx["flags"]

        data_row_idx = 0
        for file_line_no, raw_line in enumerate(fh, start=2):
            if b"\x00" in raw_line:
                acc.corrupt_rows += 1
                acc.add_corruption_error(
                    "CORRUPT_ENCODING",
                    f"Bytes NUL detectados na linha {file_line_no}.",
                    row_number=file_line_no,
                )
                break
            try:
                line = raw_line.decode("utf-8").strip("\r\n")
            except UnicodeDecodeError as exc:
                acc.corrupt_rows += 1
                acc.add_corruption_error(
                    "CORRUPT_ENCODING",
                    f"Encoding UTF-8 corrompido na linha {file_line_no}: {exc}",
                    row_number=file_line_no,
                )
                break

            if not line.strip():
                continue

            data_row_idx += 1
            parts = line.split(delimiter)
            if len(parts) != expected_ncols:
                acc.total_rows += 1
                acc.corrupt_rows += 1
                acc.add_corruption_error(
                    "CORRUPT_ROWS",
                    f"Linha {file_line_no} truncada/malformada: esperado {expected_ncols} colunas, recebido {len(parts)}.",
                    row_number=file_line_no,
                    preview=line,
                )
                continue

            try:
                if has_date_time:
                    epoch_ms, iso_brt, hhmmss = _parse_date_time_brt(parts[idx_date], parts[idx_time])  # type: ignore[index]
                else:
                    epoch_ms, iso_brt, hhmmss = _parse_iso_or_epoch_ts(
                        ts_str=(parts[idx_ts_brt] if idx_ts_brt is not None else (parts[idx_ts_utc] if idx_ts_utc is not None else None)),
                        time_msc=(parts[idx_time_msc] if idx_time_msc is not None else None),
                        time_sec=(parts[idx_time] if idx_time is not None else None),
                    )
                bid = _parse_optional_float(parts[idx_bid], field_name="bid") if idx_bid is not None else None
                ask = _parse_optional_float(parts[idx_ask], field_name="ask") if idx_ask is not None else None
                last = _parse_optional_float(parts[idx_last], field_name="last") if idx_last is not None else None
                volume = _parse_optional_float(parts[idx_vol], field_name="volume") if idx_vol is not None else None
                # No MT5, valores 0.0 em bid/ask quando ausentes em trade-only são convertidos para None somente se campo vazio;
                # aqui em CSV, campo vazio já virou None; 0.0 explícito em CSV será tratado como preço inválido (<= 0).
            except ValueError as exc:
                acc.total_rows += 1
                acc.corrupt_rows += 1
                acc.add_corruption_error(
                    "CORRUPT_ROWS",
                    f"Erro de parse na linha {file_line_no}: {exc}",
                    row_number=file_line_no,
                    preview=line,
                )
                continue

            acc.process_row(
                row_number=file_line_no,
                epoch_ms=epoch_ms,
                iso_brt=iso_brt,
                hhmmss=hhmmss,
                bid=bid,
                ask=ask,
                last=last,
                volume=volume,
                flags_raw=parts[idx_flags],
                raw_preview=line,
            )

            if data_row_idx % batch_size == 0:
                hardware_budget.enforce_memory_budget(context="audit_win_ticks_stream:csv_batch")
                peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())

    if acc.total_rows == 0 and not acc.fatal_failure_codes:
        acc.add_corruption_error("NO_DATA_ROWS", "Arquivo CSV contém apenas cabeçalho (0 linhas de dados).")
    return peak_rss_mb


def _audit_parquet_stream(path: Path, acc: _AuditAccumulator, *, batch_size: int) -> float:
    peak_rss_mb = hardware_budget.get_process_rss_mb()
    try:
        pf = pq.ParquetFile(path)
    except (pa.ArrowInvalid, pa.ArrowIOError, OSError, ValueError) as exc:
        acc.add_corruption_error("CORRUPT_PARQUET", f"Falha ao abrir arquivo Parquet corrompido: {exc}")
        return peak_rss_mb

    schema_names = list(pf.schema_arrow.names)
    col_map = {_normalize_col_name(c): c for c in schema_names}

    has_ts = any(k in col_map for k in ("timestamp_brt", "timestamp_utc", "time_msc", "time"))
    has_price = any(k in col_map for k in ("last", "bid", "ask"))
    has_flags = "flags" in col_map
    missing: list[str] = []
    if not has_ts:
        missing.append("timestamp(timestamp_brt|timestamp_utc|time_msc|time)")
    if not has_price:
        missing.append("price(last|bid|ask)")
    if not has_flags:
        missing.append("flags")
    if missing:
        acc.add_corruption_error(
            "MISSING_REQUIRED_COLUMNS",
            f"Colunas obrigatórias ausentes no Parquet: {', '.join(missing)}",
        )
        return peak_rss_mb

    col_ts_brt = col_map.get("timestamp_brt")
    col_ts_utc = col_map.get("timestamp_utc")
    col_time_msc = col_map.get("time_msc")
    col_time = col_map.get("time")
    col_bid = col_map.get("bid")
    col_ask = col_map.get("ask")
    col_last = col_map.get("last")
    col_vol = col_map.get("volume_real") or col_map.get("volume")
    col_flags = col_map["flags"]

    selected_cols = list(dict.fromkeys(
        c for c in (col_ts_brt, col_ts_utc, col_time_msc, col_time, col_bid, col_ask, col_last, col_vol, col_flags)
        if c is not None
    ))

    row_no = 0
    try:
        for batch in pf.iter_batches(batch_size=batch_size, columns=selected_cols):
            data = batch.to_pydict()
            n = batch.num_rows
            for i in range(n):
                row_no += 1
                try:
                    epoch_ms, iso_brt, hhmmss = _parse_iso_or_epoch_ts(
                        ts_str=(data[col_ts_brt][i] if col_ts_brt else (data[col_ts_utc][i] if col_ts_utc else None)),
                        time_msc=(data[col_time_msc][i] if col_time_msc else None),
                        time_sec=(data[col_time][i] if col_time else None),
                    )
                    bid = _parse_optional_float(data[col_bid][i], field_name="bid") if col_bid else None
                    ask = _parse_optional_float(data[col_ask][i], field_name="ask") if col_ask else None
                    last = _parse_optional_float(data[col_last][i], field_name="last") if col_last else None
                    volume = _parse_optional_float(data[col_vol][i], field_name="volume") if col_vol else None
                    # Em Parquets MT5 copy_ticks_*, campos bid/ask/last ausentes vêm gravados como 0.0
                    # (ex.: quote tick com last=0.0, ou trade-only tick com bid=0.0 e ask=0.0).
                    if bid == 0.0:
                        bid = None
                    if ask == 0.0:
                        ask = None
                    if last == 0.0:
                        last = None
                except ValueError as exc:
                    acc.total_rows += 1
                    acc.corrupt_rows += 1
                    acc.add_corruption_error(
                        "CORRUPT_ROWS",
                        f"Erro de parse no Parquet linha {row_no}: {exc}",
                        row_number=row_no,
                    )
                    continue

                acc.process_row(
                    row_number=row_no,
                    epoch_ms=epoch_ms,
                    iso_brt=iso_brt,
                    hhmmss=hhmmss,
                    bid=bid,
                    ask=ask,
                    last=last,
                    volume=volume,
                    flags_raw=data[col_flags][i],
                )
            hardware_budget.enforce_memory_budget(context="audit_win_ticks_stream:parquet_batch")
            peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())
    except (pa.ArrowInvalid, pa.ArrowIOError, OSError, ValueError) as exc:
        acc.add_corruption_error("CORRUPT_PARQUET", f"Erro de leitura em streaming no Parquet: {exc}")
        return peak_rss_mb

    if acc.total_rows == 0 and not acc.fatal_failure_codes:
        acc.add_corruption_error("NO_DATA_ROWS", "Arquivo Parquet sem linhas de dados.")
    return peak_rss_mb


def audit_win_ticks_stream(
    input_path: str | Path,
    *,
    report_path: str | Path | None = None,
    quarantine_path: str | Path | None = None,
    expected_sha256: str | None = None,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_quarantined_rows: int = 0,
    fail_on_outside_session: bool = False,
) -> dict[str, Any]:
    """Audita arquivo de ticks WIN (CSV/TSV ou Parquet) em streaming com SHA-256, quarentena fail-closed e relatório JSON.

    Nunca modifica o arquivo de entrada e mantém permanentemente:
    `orders_enabled=False`, `entry_permitted=False`, `fail_closed=True`, `operational_decision="AGUARDAR"`, `seed=42`.
    """
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="audit_win_ticks_stream:start")

    eff_batch = _clamp_batch_size(batch_size)
    if int(chunk_bytes) < 64:
        raise ValueError(f"chunk_bytes inválido ({chunk_bytes}): mínimo 64.")
    if int(max_quarantined_rows) < 0:
        raise ValueError("max_quarantined_rows deve ser >= 0.")

    t0 = time.perf_counter()
    in_path = Path(input_path)
    q_target = Path(quarantine_path) if quarantine_path is not None else None
    r_target = Path(report_path) if report_path is not None else None

    q_writer = _QuarantineWriter(q_target)
    acc = _AuditAccumulator(quarantine_writer=q_writer, fail_on_outside_session=bool(fail_on_outside_session))

    file_format = "unknown"
    size_bytes = 0
    file_sha256: str | None = None
    sha256_match: bool | None = None
    peak_rss_mb = hardware_budget.get_process_rss_mb()

    try:
        if not in_path.exists() or not in_path.is_file():
            acc.add_corruption_error("FILE_NOT_FOUND", f"Arquivo de ticks não encontrado: {in_path}")
        else:
            size_bytes = in_path.stat().st_size
            file_sha256 = sha256_file_streaming(in_path, chunk_bytes=int(chunk_bytes))
            if expected_sha256 is not None:
                exp_clean = str(expected_sha256).strip().lower()
                sha256_match = (file_sha256 == exp_clean)
                if not sha256_match:
                    acc.add_corruption_error(
                        "SHA256_MISMATCH",
                        f"SHA-256 divergente: esperado={exp_clean}, obtido={file_sha256}",
                    )

            if size_bytes == 0:
                acc.add_corruption_error("EMPTY_FILE", "Arquivo de ticks vazio (0 bytes).")
            else:
                file_format = _detect_format(in_path)
                if file_format == "parquet":
                    peak_rss_mb = max(peak_rss_mb, _audit_parquet_stream(in_path, acc, batch_size=eff_batch))
                else:
                    peak_rss_mb = max(peak_rss_mb, _audit_csv_stream(in_path, acc, batch_size=eff_batch))

        q_file_out, q_file_sha = q_writer.commit()
    except Exception:
        q_writer.abort()
        raise

    failure_reasons: list[str] = list(acc.fatal_failure_codes)
    quarantine_triggered = acc.quarantined_rows > int(max_quarantined_rows)
    if quarantine_triggered and "AMBIGUOUS_FLAGS_QUARANTINED" not in failure_reasons:
        failure_reasons.append("AMBIGUOUS_FLAGS_QUARANTINED")
    if fail_on_outside_session and acc.outside_regular_session_rows > 0:
        if "OUTSIDE_REGULAR_SESSION" not in failure_reasons:
            failure_reasons.append("OUTSIDE_REGULAR_SESSION")

    corrupted = bool(acc.corrupt_rows > 0 or len(acc.fatal_failure_codes) > 0)
    passed = (len(failure_reasons) == 0) and (acc.total_rows > 0) and (not corrupted) and (not quarantine_triggered)
    status = "PASS" if passed else "FAIL"

    elapsed_sec = round(time.perf_counter() - t0, 4)
    peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())
    quarantine_rate = round(acc.quarantined_rows / acc.total_rows, 6) if acc.total_rows > 0 else 0.0

    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "status": status,
        "verdict": status,
        "passed": passed,
        "quarantine_ratio": quarantine_rate,
        "failure_reasons": failure_reasons,
        "seed": PRUMO_SEED,
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
        "operational_decision": "AGUARDAR",
        "governance": {
            "seed": PRUMO_SEED,
            "pythonhashseed": PRUMO_SEED,
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
            "operational_decision": "AGUARDAR",
            "read_only_input": True,
            "contract": {
                "symbol": WIN_SYMBOL,
                "point_value_brl": WIN_POINT_VALUE_BRL,
                "tick_size_points": WIN_TICK_SIZE_POINTS,
                "tick_value_brl": WIN_TICK_VALUE_BRL,
                "session_brt": [WIN_REGULAR_OPEN_BRT[:5], WIN_REGULAR_CLOSE_BRT[:5]],
            },
        },
        "file": {
            "path": str(in_path),
            "file_name": in_path.name,
            "format": file_format,
            "size_bytes": size_bytes,
            "sha256": file_sha256,
            "expected_sha256": expected_sha256.strip().lower() if expected_sha256 else None,
            "sha256_match": sha256_match,
        },
        "metrics": {
            "total_rows": acc.total_rows,
            "valid_rows": acc.valid_rows,
            "corrupt_rows": acc.corrupt_rows,
            "quarantined_rows": acc.quarantined_rows,
            "quarantine_rate": quarantine_rate,
            "quarantine_ratio": quarantine_rate,
            "has_bid_rows": acc.has_bid_rows,
            "has_ask_rows": acc.has_ask_rows,
            "has_bbo_rows": acc.has_bbo_rows,
            "has_last_rows": acc.has_last_rows,
            "crossed_book_rows": acc.crossed_book_rows,
            "off_tick_rows": acc.off_tick_rows,
            "non_positive_price_rows": acc.non_positive_price_rows,
            "negative_volume_rows": acc.negative_volume_rows,
            "timestamp_regressions": acc.timestamp_regressions,
            "outside_regular_session_rows": acc.outside_regular_session_rows,
            "flags_histogram": dict(sorted(acc.flags_histogram.items())),
            "flag_class_counts": dict(sorted(acc.flag_class_counts.items())),
            "first_timestamp_brt": acc.first_timestamp,
            "last_timestamp_brt": acc.last_timestamp,
        },
        "quarantine": {
            "fail_closed": True,
            "triggered": quarantine_triggered,
            "quarantined_rows": acc.quarantined_rows,
            "quarantine_ratio": quarantine_rate,
            "max_allowed_quarantined_rows": int(max_quarantined_rows),
            "quarantine_file": q_file_out,
            "quarantine_file_sha256": q_file_sha,
            "reasons": dict(sorted(acc.quarantine_reasons.items())),
            "sample": acc.quarantine_sample,
        },
        "corruption": {
            "corrupted": corrupted,
            "corrupt_rows": acc.corrupt_rows,
            "errors": acc.corruption_errors,
        },
        "hardware": {
            "chunk_bytes": int(chunk_bytes),
            "batch_size": eff_batch,
            "peak_rss_mb": round(peak_rss_mb, 3),
            "ram_budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
            "elapsed_sec": elapsed_sec,
        },
    }
    report["manifest_sha256"] = research_ledger.compute_tick_audit_manifest_sha256(report)

    if r_target is not None:
        _atomic_write_json(r_target, report)

    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Auditor em streaming de ticks WIN (SHA-256, quarentena fail-closed de flags ambíguas e relatório JSON)."
    )
    parser.add_argument("input_path", type=Path, help="Caminho do arquivo de ticks WIN (CSV/TSV MT5 ou Parquet)")
    parser.add_argument("--report-out", type=Path, default=None, help="Caminho de saída para o relatório JSON pass/fail")
    parser.add_argument(
        "--quarantine-out",
        type=Path,
        default=None,
        help="Caminho JSONL para gravar linhas com flags ambíguas em quarentena",
    )
    parser.add_argument("--expected-sha256", type=str, default=None, help="SHA-256 esperado do arquivo de entrada")
    parser.add_argument("--chunk-bytes", type=int, default=DEFAULT_CHUNK_BYTES, help="Tamanho de bloco SHA-256 em bytes")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help="Tamanho de lote em streaming (<= 50000)")
    parser.add_argument(
        "--max-quarantined-rows",
        type=int,
        default=0,
        help="Máximo tolerado de linhas em quarentena (padrão 0 = fail-closed estrito)",
    )
    parser.add_argument(
        "--fail-on-outside-session",
        action="store_true",
        help="Falha também se houver ticks fora do pregão regular B3 WIN (09:00-18:25 BRT)",
    )
    parser.add_argument(
        "--record-run-ledger",
        action="store_true",
        help="Vincula manifest_sha256, status e quarantine_ratio ao ledger append-only de runs (SQLite + JSONL)",
    )
    parser.add_argument("--symbol", type=str, default=WIN_SYMBOL, choices=["WIN", "WDO"], help="Contrato B3 alvo (WDO bloqueado fail-closed)")
    parser.add_argument("--broker", type=str, default="inter", help="Corretora para verificação SINACOR (ex.: inter)")
    parser.add_argument("--hypothesis-id", type=str, default="", help="Identificador opcional da hipótese vinculada")
    parser.add_argument("--force-rerun", action="store_true", help="Força re-execução somente se o manifesto estiver íntegro e PASS")
    parser.add_argument("--run-ledger-jsonl", type=Path, default=None, help="Caminho do espelho JSONL append-only do ledger de runs")
    args = parser.parse_args(argv)

    report = audit_win_ticks_stream(
        args.input_path,
        report_path=args.report_out,
        quarantine_path=args.quarantine_out,
        expected_sha256=args.expected_sha256,
        chunk_bytes=args.chunk_bytes,
        batch_size=args.batch_size,
        max_quarantined_rows=args.max_quarantined_rows,
        fail_on_outside_session=bool(args.fail_on_outside_session),
    )
    if args.record_run_ledger:
        run_entry = research_ledger.record_win_tick_run(
            symbol=args.symbol,
            broker=args.broker,
            seed=PRUMO_SEED,
            hypothesis_id=args.hypothesis_id,
            audit_report=report,
            force_rerun=bool(args.force_rerun),
            jsonl_path=args.run_ledger_jsonl,
        )
        report["run_ledger_entry"] = run_entry
        if args.report_out is not None:
            _atomic_write_json(args.report_out, report)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if (report["passed"] and run_entry["promotion_allowed"]) else 1

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
