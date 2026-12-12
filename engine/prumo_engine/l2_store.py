"""Armazenamento Imutável de Microestrutura L2 & Ticks em Parquet Particionado (Seção 3 Manifesto).

Conecta captura somente leitura (`ProfitDLLCallbackRegistry` ou dump histórico) ao replay
determinístico (`replay_runner.py`), cumprindo todas as regras de dados e 8 GB RAM:
1. Gravação bruta append-only imutável por pregão (`events.jsonl` + checksum SHA-256).
2. Gate de qualidade por pregão bloqueando automaticamente dias com:
   - book cruzado ou lado vazio (`crossed_or_empty_book`);
   - lacunas excessivas de book (`book_gap_exceeded`);
   - regressão/divergência de timestamps (`timestamp_regression`);
   - duplicação excessiva de eventos (`duplicate_ratio_exceeded`).
3. Compactação em Parquet particionado (`year=YYYY/month=MM`, compressão ZSTD) via DuckDB
   com `memory_limit='1GB'` e `threads=2`, e leitura seletiva filtrando pregões bloqueados.

Nunca autoriza ordens reais (`orders_enabled = False`, `fail_closed = True`).
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .feed_adapter import BookSnapshot, ProfitDLLCallbackRegistry, TickEvent
from .market_store import duckdb_available

_SESSION_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_utc(ts: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)


class L2SessionRecorder:
    """Gravador imutável (append-only) de Ticks e Book L2 por pregão B3."""

    def __init__(self, raw_root: Path, symbol: str) -> None:
        sym = symbol.upper()
        if sym not in {"WIN", "WDO"}:
            raise ValueError(f"Contrato não suportado: {symbol}")
        self._root = raw_root
        self._symbol = sym
        self._lock = threading.Lock()
        self._seq = 0
        self._files_written: set[Path] = set()

    def _session_file(self, timestamp: str) -> Path:
        day = timestamp[:10] if len(timestamp) >= 10 else ""
        if not _SESSION_DAY_RE.match(day):
            raise ValueError(f"Timestamp inválido para particionamento de sessão L2: {timestamp!r}")
        p = self._root / self._symbol / f"session={day}" / "events.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def record_tick(self, tick: TickEvent, event_id: str | None = None) -> dict[str, Any]:
        if tick.symbol.upper() != self._symbol:
            raise ValueError(f"Símbolo divergente: esperado {self._symbol}, recebido {tick.symbol}")
        with self._lock:
            self._seq += 1
            eid = event_id or f"tk-{self._seq}"
            rec = {
                "kind": "tick",
                "event_id": eid,
                "symbol": self._symbol,
                "timestamp": tick.timestamp,
                "price": float(tick.price),
                "volume": float(tick.volume),
                "bid": float(tick.bid) if tick.bid is not None else None,
                "ask": float(tick.ask) if tick.ask is not None else None,
                "source": tick.source,
            }
            path = self._session_file(tick.timestamp)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            self._files_written.add(path)
            return rec

    def record_book(self, book: BookSnapshot, event_id: str | None = None) -> dict[str, Any]:
        if book.symbol.upper() != self._symbol:
            raise ValueError(f"Símbolo divergente: esperado {self._symbol}, recebido {book.symbol}")
        with self._lock:
            self._seq += 1
            eid = event_id or f"bk-{self._seq}"
            rec = {
                "kind": "book",
                "event_id": eid,
                "symbol": self._symbol,
                "timestamp": book.timestamp,
                "bids": [[float(p), float(q)] for p, q in book.bids],
                "asks": [[float(p), float(q)] for p, q in book.asks],
                "source": book.source,
            }
            path = self._session_file(book.timestamp)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            self._files_written.add(path)
            return rec

    def attach_to_callbacks(self, registry: ProfitDLLCallbackRegistry) -> None:
        """Conecta captura passiva somente leitura aos callbacks da ProfitDLL."""
        registry.on_tick(lambda tk: self.record_tick(tk) if tk.symbol.upper() == self._symbol else None)
        registry.on_book(lambda bk: self.record_book(bk) if bk.symbol.upper() == self._symbol else None)

    def write_checksums(self) -> dict[str, str]:
        """Grava checksums SHA-256 imutáveis de todos os arquivos de sessão gravados."""
        out: dict[str, str] = {}
        with self._lock:
            for p in sorted(self._files_written):
                if p.is_file():
                    digest = _sha256_file(p)
                    (p.with_suffix(".jsonl.sha256")).write_text(f"{digest}  {p.name}\n", encoding="ascii")
                    out[str(p)] = digest
        return out


def audit_l2_session_quality(
    records: Iterable[dict[str, Any]],
    *,
    symbol: str,
    max_book_gap_seconds: float = 30.0,
    max_duplicate_ratio: float = 0.02,
    min_events: int = 5,
) -> dict[str, Any]:
    """Audita qualidade de um pregão L2/Tick em streaming e decide bloqueio fail-closed (Seção 3 Manifesto)."""
    reasons: list[str] = []
    n_total = 0

    seen_ids: set[str] = set()
    duplicates = 0
    ts_regressions = 0
    invalid_ts = 0
    crossed_or_empty_books = 0
    book_gaps = 0

    last_any_dt: datetime | None = None
    last_book_dt: datetime | None = None
    ticks_count = 0
    books_count = 0

    for rec in records:
        n_total += 1
        eid = str(rec.get("event_id") or "")
        if eid:
            if eid in seen_ids:
                duplicates += 1
            else:
                seen_ids.add(eid)

        dt = _parse_utc(str(rec.get("timestamp", "")))
        if dt is None:
            invalid_ts += 1
            continue
        if last_any_dt is not None and dt < last_any_dt:
            ts_regressions += 1
        last_any_dt = dt

        kind = rec.get("kind")
        if kind == "tick":
            ticks_count += 1
        elif kind == "book":
            books_count += 1
            bids = rec.get("bids") or []
            asks = rec.get("asks") or []
            if not bids or not asks:
                crossed_or_empty_books += 1
            else:
                best_bid = float(bids[0][0])
                best_ask = float(asks[0][0])
                if best_bid <= 0 or best_ask <= 0 or best_bid >= best_ask:
                    crossed_or_empty_books += 1
            if last_book_dt is not None:
                gap_s = (dt - last_book_dt).total_seconds()
                if gap_s > max_book_gap_seconds:
                    book_gaps += 1
            last_book_dt = dt

    if n_total < min_events:
        reasons.append(f"insufficient_events({n_total}<{min_events})")
    dup_ratio = (duplicates / n_total) if n_total > 0 else 0.0
    if invalid_ts > 0:
        reasons.append(f"invalid_timestamps({invalid_ts})")
    if ts_regressions > 0:
        reasons.append(f"timestamp_regression({ts_regressions})")
    if crossed_or_empty_books > 0:
        reasons.append(f"crossed_or_empty_book({crossed_or_empty_books})")
    if book_gaps > 0:
        reasons.append(f"book_gap_exceeded({book_gaps})")
    if dup_ratio > max_duplicate_ratio:
        reasons.append(f"duplicate_ratio_exceeded({dup_ratio:.4f}>{max_duplicate_ratio})")

    return {
        "symbol": symbol.upper(),
        "clean": len(reasons) == 0,
        "reasons": reasons,
        "total_events": n_total,
        "ticks_count": ticks_count,
        "books_count": books_count,
        "duplicates": duplicates,
        "duplicate_ratio": round(dup_ratio, 6),
        "ts_regressions": ts_regressions,
        "crossed_or_empty_books": crossed_or_empty_books,
        "book_gaps": book_gaps,
        "orders_enabled": False,
        "fail_closed": True,
    }


def _iter_jsonl_records(path: Path):
    """Itera registros JSONL linha a linha mantendo uso constante de RAM (8 GB / Celeron 6305)."""
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s:
                yield json.loads(s)


def _format_clean_l2_row(day: str, r: dict[str, Any]) -> dict[str, Any]:
    return {
        "session_day": day,
        "year": int(day[:4]),
        "month": int(day[5:7]),
        "kind": str(r.get("kind")),
        "event_id": str(r.get("event_id")),
        "timestamp": str(r.get("timestamp")),
        "price": float(r["price"]) if r.get("price") is not None else None,
        "volume": float(r["volume"]) if r.get("volume") is not None else None,
        "bid": float(r["bid"]) if r.get("bid") is not None else None,
        "ask": float(r["ask"]) if r.get("ask") is not None else None,
        "bids_json": json.dumps(r["bids"], separators=(",", ":")) if "bids" in r else None,
        "asks_json": json.dumps(r["asks"], separators=(",", ":")) if "asks" in r else None,
        "source": str(r.get("source", "l2_recorder")),
    }


def compact_l2_sessions_to_parquet(
    raw_root: Path,
    parquet_root: Path,
    symbol: str,
    *,
    max_book_gap_seconds: float = 30.0,
    max_duplicate_ratio: float = 0.02,
    duckdb_memory_limit: str = "1GB",
) -> dict[str, Any]:
    """Audita sessões brutas L2/Tick em streaming e compacta apenas pregões limpos em Parquet ZSTD."""
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"Contrato não suportado: {symbol}")
    sym_raw = raw_root / sym
    if not sym_raw.is_dir():
        raise FileNotFoundError(f"Diretório bruto L2 não encontrado: {sym_raw}")

    session_dirs = sorted(p for p in sym_raw.glob("session=*") if p.is_dir())
    clean_sessions: list[str] = []
    clean_session_files: list[tuple[str, Path]] = []
    blocked_sessions: dict[str, list[str]] = {}
    session_reports: dict[str, dict[str, Any]] = {}
    clean_events_count = 0
    hasher = hashlib.sha256()

    # Passagem 1 (streaming): calcula SHA-256 em blocos de 64 KB e audita cada sessão sem carregar tudo em RAM
    for sdir in session_dirs:
        day = sdir.name.replace("session=", "")
        ev_file = sdir / "events.jsonl"
        if not ev_file.is_file():
            blocked_sessions[day] = ["missing_events_jsonl"]
            continue
        hasher.update(day.encode("utf-8"))
        with ev_file.open("rb") as bfh:
            for chunk in iter(lambda: bfh.read(65536), b""):
                hasher.update(chunk)
        audit = audit_l2_session_quality(
            _iter_jsonl_records(ev_file),
            symbol=sym,
            max_book_gap_seconds=max_book_gap_seconds,
            max_duplicate_ratio=max_duplicate_ratio,
        )
        session_reports[day] = audit
        if audit["clean"]:
            clean_sessions.append(day)
            clean_session_files.append((day, ev_file))
            clean_events_count += int(audit["total_events"])
        else:
            blocked_sessions[day] = audit["reasons"]

    out_dir = parquet_root / sym
    out_dir.mkdir(parents=True, exist_ok=True)
    partitions_written = 0
    storage_format = "jsonl_fallback"

    # Passagem 2 (streaming): grava apenas sessões limpas diretamente em NDJSON staging -> DuckDB Parquet ZSTD
    if clean_session_files and duckdb_available():
        import duckdb  # type: ignore[import-not-found]

        tmp_ndjson = out_dir / "_clean_staging.ndjson"
        with tmp_ndjson.open("w", encoding="utf-8") as fh:
            for day, ev_file in clean_session_files:
                for r in _iter_jsonl_records(ev_file):
                    fh.write(json.dumps(_format_clean_l2_row(day, r), ensure_ascii=False) + "\n")
        try:
            con = duckdb.connect(":memory:")
            con.execute(f"SET memory_limit='{duckdb_memory_limit}';")
            con.execute("SET threads=2;")
            part_root = out_dir / "partitions"
            part_root.mkdir(parents=True, exist_ok=True)
            con.execute(
                f"""
                COPY (
                  SELECT CAST(session_day AS VARCHAR) AS session_day, year, month, kind, event_id,
                         CAST(timestamp AS VARCHAR) AS timestamp,
                         price, volume, bid, ask, bids_json, asks_json, source
                  FROM read_json_auto('{tmp_ndjson.as_posix()}', dateformat='NONE', timestampformat='NONE')
                  ORDER BY timestamp ASC
                )
                TO '{part_root.as_posix()}'
                (FORMAT PARQUET, COMPRESSION ZSTD, PARTITION_BY (year, month), OVERWRITE_OR_IGNORE TRUE)
                """
            )
            con.close()
            partitions_written = len(list(part_root.rglob("*.parquet")))
            storage_format = "parquet_zstd_duckdb"
        finally:
            if tmp_ndjson.exists():
                tmp_ndjson.unlink()
    elif clean_session_files:
        # Fallback determinístico sem DuckDB (ex.: CI mínimo)
        fb_file = out_dir / "clean_events.ndjson"
        rows_fb = [
            _format_clean_l2_row(day, r)
            for day, ev_file in clean_session_files
            for r in _iter_jsonl_records(ev_file)
        ]
        with fb_file.open("w", encoding="utf-8") as fh:
            for row in sorted(rows_fb, key=lambda x: x["timestamp"]):
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    manifest = {
        "symbol": sym,
        "dataset_sha256": hasher.hexdigest(),
        "storage_format": storage_format,
        "duckdb_memory_limit": duckdb_memory_limit,
        "total_sessions": len(session_dirs),
        "clean_sessions_count": len(clean_sessions),
        "blocked_sessions_count": len(blocked_sessions),
        "clean_sessions": clean_sessions,
        "blocked_sessions": blocked_sessions,
        "clean_events_count": clean_events_count,
        "parquet_partitions_count": partitions_written,
        "session_reports": session_reports,
        "orders_enabled": False,
        "fail_closed": True,
    }
    (out_dir / "l2_quality_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def load_clean_l2_replay_events(
    parquet_root: Path,
    symbol: str,
    *,
    session_day: str | None = None,
    duckdb_memory_limit: str = "1GB",
) -> list[dict[str, Any]]:
    """Carrega apenas sessões L2 limpas em formato pronto para `run_deterministic_microstructure_replay()`."""
    sym = symbol.upper()
    out_dir = parquet_root / sym
    manifest_path = out_dir / "l2_quality_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifesto L2 não encontrado: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    allowed_days = {str(d) for d in (manifest.get("clean_sessions") or []) if _SESSION_DAY_RE.match(str(d))}
    if session_day is not None:
        if not _SESSION_DAY_RE.match(session_day) or session_day not in allowed_days:
            return []
        allowed_days = {session_day}
    if not allowed_days:
        return []

    rows: list[dict[str, Any]] = []
    part_root = out_dir / "partitions"
    if manifest.get("storage_format") == "parquet_zstd_duckdb" and part_root.is_dir() and duckdb_available():
        import duckdb  # type: ignore[import-not-found]

        con = duckdb.connect(":memory:")
        con.execute(f"SET memory_limit='{duckdb_memory_limit}';")
        con.execute("SET threads=2;")
        glob_expr = (part_root / "**" / "*.parquet").as_posix()
        if session_day:
            res = con.execute(
                f"""
                SELECT CAST(session_day AS VARCHAR) AS session_day, kind, event_id,
                       CAST(timestamp AS VARCHAR) AS timestamp,
                       price, volume, bid, ask, bids_json, asks_json, source
                FROM read_parquet('{glob_expr}', hive_partitioning=true)
                WHERE CAST(session_day AS VARCHAR) = ?
                ORDER BY timestamp ASC, CASE WHEN kind = 'book' THEN 0 ELSE 1 END ASC
                """,
                [session_day],
            )
        else:
            res = con.execute(
                f"""
                SELECT CAST(session_day AS VARCHAR) AS session_day, kind, event_id,
                       CAST(timestamp AS VARCHAR) AS timestamp,
                       price, volume, bid, ask, bids_json, asks_json, source
                FROM read_parquet('{glob_expr}', hive_partitioning=true)
                ORDER BY timestamp ASC, CASE WHEN kind = 'book' THEN 0 ELSE 1 END ASC
                """
            )
        cols = [d[0] for d in res.description]
        for tup in res.fetchall():
            r = dict(zip(cols, tup))
            if str(r["session_day"])[:10] in allowed_days:
                rows.append(r)
        con.close()
    else:
        fb_file = out_dir / "clean_events.ndjson"
        if fb_file.is_file():
            for line in fb_file.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                if r.get("session_day") in allowed_days:
                    rows.append(r)

    # Emparelha cada tick com o último book válido conhecido até aquele instante (100% causal)
    replay_events: list[dict[str, Any]] = []
    latest_book: BookSnapshot | None = None
    for r in rows:
        if r["kind"] == "book":
            bids_raw = json.loads(r["bids_json"]) if r.get("bids_json") else []
            asks_raw = json.loads(r["asks_json"]) if r.get("asks_json") else []
            latest_book = BookSnapshot(
                symbol=sym,
                timestamp=str(r["timestamp"]),
                bids=tuple((float(p), float(q)) for p, q in bids_raw),
                asks=tuple((float(p), float(q)) for p, q in asks_raw),
                source=str(r.get("source", "l2_parquet")),
            )
        elif r["kind"] == "tick":
            tick = TickEvent(
                symbol=sym,
                price=float(r["price"]),
                volume=float(r["volume"]),
                timestamp=str(r["timestamp"]),
                bid=float(r["bid"]) if r.get("bid") is not None else None,
                ask=float(r["ask"]) if r.get("ask") is not None else None,
                source=str(r.get("source", "l2_parquet")),
            )
            replay_events.append({
                "event_id": str(r["event_id"]),
                "tick": tick,
                "book": latest_book,
            })
    return replay_events
