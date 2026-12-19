from __future__ import annotations

import hashlib
import http.client
import json
import re
import sqlite3
import threading
import urllib.error
import urllib.request
from datetime import datetime, time, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from .storage import connect, data_dir
from .tz import SAO_PAULO, zone

# Allowlist fixa: o endpoint de atualização não aceita URLs fornecidas pelo cliente.
BCB_ICS_URL = "https://www.bcb.gov.br/acessoinformacao/calendariobc_ics"
BCB_SOURCE = "Banco Central do Brasil"
BCB_HOST = "www.bcb.gov.br"
_schema_ready: set[str] = set()
_schema_lock = threading.Lock()
MAX_ICS_BYTES = 2_000_000


def _unescape_ics(value: str) -> str:
    return value.replace(r"\n", "\n").replace(r"\N", "\n").replace(r"\,", ",").replace(r"\;", ";").replace(r"\\", "\\")


def _parse_ics_datetime(value: str, params: dict[str, str]) -> tuple[str, bool]:
    value = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", value):
        d = datetime.strptime(value[:8], "%Y%m%d").date()
        local_dt = datetime.combine(d, time.min, SAO_PAULO)
        return local_dt.astimezone(timezone.utc).isoformat(), True
    if value.endswith("Z"):
        dt = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    else:
        dt = datetime.strptime(value, "%Y%m%dT%H%M%S")
        dt = dt.replace(tzinfo=zone(params.get("TZID", "America/Sao_Paulo")))
    return dt.astimezone(timezone.utc).isoformat(), False


def parse_ics(text: str) -> list[dict[str, Any]]:
    """Parseia os campos VEVENT usados pelo Prumo, sem depender de pacote externo."""
    physical = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines: list[str] = []
    for line in physical:
        if line.startswith((" ", "\t")) and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    events: list[dict[str, Any]] = []
    current: dict[str, tuple[str, dict[str, str]]] | None = None
    for line in lines:
        if line == "BEGIN:VEVENT":
            current = {}
            continue
        if line == "END:VEVENT" and current is not None:
            uid = current.get("UID", ("", {}))[0].strip()
            title = _unescape_ics(current.get("SUMMARY", ("Evento sem título", {}))[0]).strip()
            start_raw, start_params = current.get("DTSTART", ("", {}))
            if not uid or not start_raw or not title:
                current = None
                continue
            try:
                starts_at, all_day = _parse_ics_datetime(start_raw, start_params)
                end_raw, end_params = current.get("DTEND", ("", {}))
                ends_at = _parse_ics_datetime(end_raw, end_params)[0] if end_raw else None
            except (ValueError, TypeError):
                current = None
                continue
            description = _unescape_ics(current.get("DESCRIPTION", ("", {}))[0]).strip()
            url = current.get("URL", ("", {}))[0].strip() or None
            if url and (urlparse(url).scheme not in {"https", "http"} or not urlparse(url).netloc):
                url = None
            category = classify_event(title, description)
            status = "cancelled" if current.get("STATUS", ("", {}))[0].strip().upper() == "CANCELLED" else "active"
            fingerprint = hashlib.sha256(json.dumps({
                "uid": uid, "title": title, "starts_at": starts_at, "ends_at": ends_at,
                "description": description, "url": url, "status": status,
            }, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            events.append({
                "external_id": uid,
                "source": BCB_SOURCE,
                "title": title,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "all_day": all_day,
                "description": description,
                "url": url,
                "category": category,
                "affected_instruments": affected_instruments(category),
                "importance": importance_of(category),
                "status": status,
                "source_timezone": start_params.get("TZID", "America/Sao_Paulo"),
                "raw_hash": fingerprint,
            })
            current = None
            continue
        if current is None or ":" not in line:
            continue
        left, value = line.split(":", 1)
        bits = left.split(";")
        key = bits[0].upper()
        params: dict[str, str] = {}
        for bit in bits[1:]:
            if "=" in bit:
                k, v = bit.split("=", 1)
                params[k.upper()] = v.strip('"')
        current[key] = (value, params)
    return events


_GROUPS = [
    ("COPOM_SELIC", ("copom", "selic", "taxa básica", "decisão de política monetária")),
    ("INFLACAO", ("ipca", "inflação", "índice de preços", "igp-m", "inpc")),
    ("ATIVIDADE_ECONOMICA", ("pib", "ibc-br", "produção industrial", "varejo", "volume de serviços", "atividade econômica")),
    ("FISCAL", ("resultado fiscal", "dívida pública", "arrecadação", "orçamento", "tesouro", "resultado primário")),
    ("PESQUISA_MACRO", ("relatório focus", "focus", "expectativas de mercado")),
    ("EXTERIOR", ("fed", "fomc", "payroll", "cpi", "pce", "banco central americano")),
]
# Termos como palavras inteiras: "fed" não casa com "Federal"; "cpi" não casa com palavras maiores.
_GROUP_PATTERNS = [
    (cat, re.compile("|".join(r"(?<!\w)" + re.escape(t) + r"(?!\w)" for t in terms)))
    for cat, terms in _GROUPS
]


def classify_event(title: str, description: str = "") -> str:
    text = f"{title} {description}".casefold()
    for category, pattern in _GROUP_PATTERNS:
        if pattern.search(text):
            return category
    return "OUTRO_EVENTO_BCB"


def affected_instruments(category: str) -> list[str]:
    # Escopo potencial para priorização; não é previsão de direção ou magnitude.
    # Eventos sem tema macro identificado não são associados a WIN/WDO.
    return [] if category == "OUTRO_EVENTO_BCB" else ["WIN", "WDO"]


def importance_of(category: str) -> str:
    # Heurística de priorização de atenção; não mede impacto real (isso exige reações observadas).
    if category in {"COPOM_SELIC", "INFLACAO"}:
        return "ALTA"
    if category == "OUTRO_EVENTO_BCB":
        return "BAIXA"
    return "MEDIA"


def initialize_calendar_storage() -> None:
    key = str(data_dir())
    with _schema_lock:
        if key in _schema_ready:
            return
        _init_calendar_schema()
        _schema_ready.add(key)


def _init_calendar_schema() -> None:
    with connect() as db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS intelligence_events (
            external_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            title TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT,
            all_day INTEGER NOT NULL DEFAULT 0,
            description TEXT NOT NULL DEFAULT '',
            url TEXT,
            category TEXT NOT NULL,
            affected_instruments_json TEXT NOT NULL,
            source_timezone TEXT NOT NULL DEFAULT 'America/Sao_Paulo',
            raw_hash TEXT NOT NULL,
            fetched_at TEXT NOT NULL
          );
          CREATE INDEX IF NOT EXISTS idx_intel_events_start ON intelligence_events(starts_at);
          CREATE INDEX IF NOT EXISTS idx_intel_events_category ON intelligence_events(category, starts_at);
          CREATE INDEX IF NOT EXISTS idx_intel_events_fetched ON intelligence_events(fetched_at);
          CREATE TABLE IF NOT EXISTS intelligence_market_reactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_uid TEXT NOT NULL,
            instrument TEXT NOT NULL CHECK(instrument IN ('WIN','WDO')),
            horizon_minutes INTEGER NOT NULL CHECK(horizon_minutes IN (5,15,60)),
            scheduled_at TEXT NOT NULL,
            available_at TEXT,
            observed_at TEXT NOT NULL,
            baseline_price REAL,
            observed_price REAL,
            return_bps REAL,
            baseline_volume REAL,
            observed_volume REAL,
            realized_volatility REAL,
            data_source TEXT NOT NULL,
            quality_status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(event_uid,instrument,horizon_minutes)
          );
          CREATE INDEX IF NOT EXISTS idx_intel_reactions_event ON intelligence_market_reactions(event_uid,instrument);
          CREATE TABLE IF NOT EXISTS intelligence_sync (
            source TEXT PRIMARY KEY,
            last_attempt_at TEXT NOT NULL,
            last_success_at TEXT,
            last_status TEXT NOT NULL,
            event_count INTEGER NOT NULL DEFAULT 0,
            message TEXT NOT NULL DEFAULT ''
          );
        """)
        columns = {r["name"] for r in db.execute("PRAGMA table_info(intelligence_events)")}
        if "status" not in columns:
            db.execute("ALTER TABLE intelligence_events ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
        if "importance" not in columns:
            db.execute("ALTER TABLE intelligence_events ADD COLUMN importance TEXT NOT NULL DEFAULT 'BAIXA'")
        reaction_cols = {r["name"] for r in db.execute("PRAGMA table_info(intelligence_market_reactions)")}
        if "available_at" not in reaction_cols:
            db.execute("ALTER TABLE intelligence_market_reactions ADD COLUMN available_at TEXT")
            db.execute(
                "UPDATE intelligence_market_reactions SET available_at = scheduled_at WHERE available_at IS NULL"
            )


def save_events(events: list[dict[str, Any]], reconcile: bool = False) -> int:
    """Grava por UID (idempotente). Com reconcile=True o lote é o feed COMPLETO: eventos futuros
    que sumiram do feed são marcados 'removed' (histórico preservado, fora das consultas padrão)."""
    initialize_calendar_storage()
    now = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        for event in events:
            db.execute("""
              INSERT INTO intelligence_events(
                external_id,source,title,starts_at,ends_at,all_day,description,url,
                category,affected_instruments_json,source_timezone,raw_hash,fetched_at,status,importance
              ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(external_id) DO UPDATE SET
                source=excluded.source,title=excluded.title,starts_at=excluded.starts_at,
                ends_at=excluded.ends_at,all_day=excluded.all_day,description=excluded.description,
                url=excluded.url,category=excluded.category,
                affected_instruments_json=excluded.affected_instruments_json,
                source_timezone=excluded.source_timezone,raw_hash=excluded.raw_hash,
                fetched_at=excluded.fetched_at,status=excluded.status,importance=excluded.importance
            """, (
                event["external_id"], event["source"], event["title"], event["starts_at"],
                event.get("ends_at"), int(event.get("all_day", False)), event.get("description", ""),
                event.get("url"), event["category"], json.dumps(event["affected_instruments"]),
                event.get("source_timezone", "America/Sao_Paulo"), event["raw_hash"], now,
                event.get("status", "active"), event.get("importance", "BAIXA"),
            ))
        removed = 0
        if reconcile and events:
            seen = {e["external_id"] for e in events}
            rows = db.execute(
                "SELECT external_id FROM intelligence_events WHERE source=? AND status='active' AND starts_at >= ?",
                (BCB_SOURCE, now),
            ).fetchall()
            for row in rows:
                if row["external_id"] not in seen:
                    db.execute("UPDATE intelligence_events SET status='removed' WHERE external_id=?", (row["external_id"],))
                    removed += 1
        db.execute("""
          INSERT INTO intelligence_sync(source,last_attempt_at,last_success_at,last_status,event_count,message)
          VALUES(?,?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET
          last_attempt_at=excluded.last_attempt_at,last_success_at=excluded.last_success_at,
          last_status=excluded.last_status,event_count=excluded.event_count,message=excluded.message
        """, (BCB_SOURCE, now, now, "ok", len(events),
              "Calendário oficial importado; eventos atualizados por UID." + (f" {removed} evento(s) futuro(s) removido(s) do feed." if removed else "")))
    return len(events)


# --------------------------------------------------------------------------- rede
def _host_allowed(final_url: str, source_url: str) -> bool:
    """Allowlist estrita para o calendário do BCB: exige host exato (`www.bcb.gov.br`), sem subdomínios arbitrários."""
    final = urlparse(final_url)
    src = urlparse(source_url)
    if final.scheme not in {"https", "http"} or not final.hostname:
        return False
    if final.username or final.password:
        return False
    if src.scheme == "https" and final.scheme != "https":
        return False
    src_host = (src.hostname or "").lower().strip(".")
    host = final.hostname.lower().strip(".")
    if not src_host or host != src_host:
        return False
    if src_host == BCB_HOST:
        return host == BCB_HOST
    return True


class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Valida o destino de um redirect ANTES de segui-lo (proteção pré-conexão com host exato)."""
    _prumo_validating_redirect = True

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        anchor = getattr(req, "_prumo_anchor_url", None)
        if anchor is not None and not _host_allowed(newurl, anchor):
            host = urlparse(newurl).hostname
            try:
                fp.close()
            except Exception:
                pass
            raise urllib.error.HTTPError(
                req.full_url, code,
                f"Redirecionamento para host não permitido: {host}",
                headers, fp)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and anchor is not None:
            new._prumo_anchor_url = anchor
            if getattr(req, "_prumo_exact_host", False):
                new._prumo_exact_host = True
        return new


def _install_redirect_guard() -> None:
    """Instala UMA VEZ um opener global com `_ValidatingRedirectHandler` (idempotente)."""
    existing = getattr(urllib.request, "_opener", None)
    if existing is not None:
        if any(getattr(h, "_prumo_validating_redirect", False)
               for h in getattr(existing, "handlers", [])):
            return
        kept = [h for h in existing.handlers
                if not isinstance(h, urllib.request.HTTPRedirectHandler)]
        urllib.request.install_opener(
            urllib.request.build_opener(*kept, _ValidatingRedirectHandler()))
    else:
        urllib.request.install_opener(
            urllib.request.build_opener(_ValidatingRedirectHandler()))


_install_redirect_guard()


def refresh_bcb_calendar(timeout: float = 12.0) -> dict[str, Any]:
    initialize_calendar_storage()
    now = datetime.now(timezone.utc).isoformat()
    try:
        request = urllib.request.Request(BCB_ICS_URL, headers={"User-Agent": "PrumoQuant/0.3 (private desktop calendar sync)"})
        request._prumo_anchor_url = BCB_ICS_URL  # type: ignore[attr-defined]
        request._prumo_exact_host = True  # type: ignore[attr-defined]
        # Usa urllib.request.urlopen (mantém compatibilidade com mocks de teste);
        # o handler acima bloqueia redirects fora de www.bcb.gov.br ANTES da conexão,
        # e a checagem exata de _host_allowed / BCB_HOST abaixo atua como 2ª linha de defesa.
        with urllib.request.urlopen(request, timeout=timeout) as response:
            content_type = response.headers.get("Content-Type", "")
            final_url = getattr(response, "geturl", lambda: BCB_ICS_URL)()
            if not _host_allowed(final_url, BCB_ICS_URL) or urlparse(final_url).hostname != BCB_HOST:
                raise ValueError(f"Redirecionamento para host não permitido: {urlparse(final_url).hostname}")
            data = response.read(MAX_ICS_BYTES + 1)
        if len(data) > MAX_ICS_BYTES:
            raise ValueError("Calendário excedeu o limite de 2 MB")
        decoded = data.decode("utf-8-sig")
        if "BEGIN:VCALENDAR" not in decoded:
            raise ValueError(f"Resposta não parece um iCalendar válido ({content_type or 'tipo não informado'})")
        events = parse_ics(decoded)
        if not events:
            raise ValueError("Nenhum evento válido foi encontrado; dados anteriores foram preservados")
        count = save_events(events, reconcile=True)
        return {"ok": True, "source": BCB_SOURCE, "events_received": count, "updated_at": now,
                "message": "Calendário sincronizado. Eventos são contexto, não sinais de compra/venda."}
    except (OSError, urllib.error.URLError, http.client.HTTPException, sqlite3.Error, UnicodeDecodeError, ValueError) as exc:
        try:
            with connect() as db:
                db.execute("""
                  INSERT INTO intelligence_sync(source,last_attempt_at,last_success_at,last_status,event_count,message)
                  VALUES(?,?,NULL,'error',0,?) ON CONFLICT(source) DO UPDATE SET
                  last_attempt_at=excluded.last_attempt_at,last_status='error',message=excluded.message
                """, (BCB_SOURCE, now, str(exc)[:500]))
        except sqlite3.Error:
            pass
        return {"ok": False, "source": BCB_SOURCE, "updated_at": now,
                "error": "calendar_sync_failed", "message": str(exc)[:500]}


def _to_utc_iso(value: str, field: str) -> str:
    """Normaliza para UTC: comparar texto com offsets diferentes ordena errado."""
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} deve ser ISO-8601") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} deve informar fuso horário")
    return parsed.astimezone(timezone.utc).isoformat()


def _sync_summary(db: sqlite3.Connection) -> tuple[dict[str, Any] | None, bool]:
    sync = db.execute("SELECT * FROM intelligence_sync WHERE source=?", (BCB_SOURCE,)).fetchone()
    last_success = sync["last_success_at"] if sync else None
    stale = True
    if last_success:
        try:
            stale = datetime.now(timezone.utc) - datetime.fromisoformat(last_success) > timedelta(hours=24)
        except ValueError:
            stale = True
    info = ({"last_attempt_at": sync["last_attempt_at"], "last_success_at": last_success,
             "last_status": sync["last_status"], "event_count": sync["event_count"],
             "message": sync["message"]} if sync else None)
    return info, stale


def list_events(start: str | None = None, end: str | None = None, instrument: str | None = None,
                category: str | None = None, limit: int = 200, include_inactive: bool = False,
                as_of: str | None = None) -> dict[str, Any]:
    """Sem `start`, devolve primeiro os eventos futuros (ordem crescente) e depois os passados.

    Quando `as_of` é informado (ISO-8601 com fuso horário), aplica filtro point-in-time
    por disponibilidade real (`fetched_at <= as_of`).
    """
    initialize_calendar_storage()
    clauses: list[str] = []
    args: list[Any] = []
    if not include_inactive:
        clauses.append("status = 'active'")
    if start:
        clauses.append("starts_at >= ?")
        args.append(_to_utc_iso(start, "start"))
    if end:
        clauses.append("starts_at < ?")
        args.append(_to_utc_iso(end, "end"))
    as_of_utc: str | None = None
    if as_of:
        as_of_utc = _to_utc_iso(as_of, "as_of")
        clauses.append("fetched_at <= ?")
        args.append(as_of_utc)
    if category:
        clauses.append("category = ?")
        args.append(category.upper())
    if instrument:
        clauses.append("affected_instruments_json LIKE ?")
        args.append(f'%"{instrument.upper()}"%')
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    now_iso = as_of_utc or datetime.now(timezone.utc).isoformat()
    order = "ORDER BY starts_at" if start else "ORDER BY (starts_at < ?) ASC, starts_at"
    order_args = [] if start else [now_iso]
    with connect() as db:
        rows = db.execute(f"SELECT * FROM intelligence_events {where} {order} LIMIT ?",
                          (*args, *order_args, max(1, min(limit, 500)))).fetchall()
        sync, stale = _sync_summary(db)
    events = [{
        "id": r["external_id"], "source": r["source"], "title": r["title"],
        "starts_at": r["starts_at"], "ends_at": r["ends_at"], "all_day": bool(r["all_day"]),
        "description": r["description"], "url": r["url"], "category": r["category"],
        "importance": r["importance"], "status": r["status"],
        "affected_instruments": json.loads(r["affected_instruments_json"]),
        "source_timezone": r["source_timezone"], "fetched_at": r["fetched_at"],
    } for r in rows]
    return {
        "source": BCB_SOURCE, "source_url": BCB_ICS_URL, "events": events,
        "count": len(events), "sync": sync,
        "stale": stale, "warning": "DADOS DE CALENDÁRIO DESATUALIZADOS" if stale else None,
        "orders_enabled": False,
    }


def calendar_status() -> dict[str, Any]:
    initialize_calendar_storage()
    with connect() as db:
        total = db.execute("SELECT COUNT(*) FROM intelligence_events WHERE status='active'").fetchone()[0]
        sync, stale = _sync_summary(db)
    return {
        "source": BCB_SOURCE, "source_url": BCB_ICS_URL,
        "stored_event_count": total, "sync": sync,
        "stale": stale, "warning": "DADOS DE CALENDÁRIO DESATUALIZADOS" if stale else None,
        "orders_enabled": False,
    }
