"""Notícias mundiais (RSS + GDELT) como CONTEXTO para WIN/WDO. Nunca é sinal de compra/venda.

Só título, link, fonte e horário são guardados (sem texto das matérias). Cada fonte é isolada:
uma fonte fora do ar vira status de erro daquela fonte e não afeta as outras.
"""
from __future__ import annotations

import hashlib
import html
import http.client
import ipaddress
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from .storage import connect, data_dir

MAX_FEED_BYTES = 2_000_000
FETCH_TIMEOUT_S = 8.0
RSS_MIN_INTERVAL_S = 120
GDELT_MIN_INTERVAL_S = 300
GDELT_SPACING_S = 5.5          # a GDELT pede ≥ 5 s entre requisições
MAX_AGE_HOURS = 48             # notícias mais velhas que isso nem entram
RETENTION_HOURS = 72
MAX_ROWS = 3000
STALE_AFTER_MIN = 20
USER_AGENT = "PrumoQuant/0.2 (private desktop; news headlines only)"
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"

_schema_ready: set[str] = set()
_schema_lock = threading.Lock()
_gdelt_lock = threading.Lock()
_last_gdelt_request = 0.0

# --------------------------------------------------------------------------- classificação
# (tag, peso, termos). Termos casam como palavra inteira (sem "Federal" → "fed").
_TAGS: list[tuple[str, int, tuple[str, ...]]] = [
    ("BANCOS_CENTRAIS", 60, ("fed", "fomc", "powell", "ecb", "bce", "lagarde", "boj", "copom", "selic", "central bank", "banco central",
                              "interest rate", "interest rates", "rate cut", "rate hike", "rate decision", "juros", "taxa de juros",
                              "monetary policy", "política monetária")),
    ("INFLACAO", 45, ("inflation", "inflação", "cpi", "ipca", "pce", "ppi", "consumer prices", "deflation", "preços ao consumidor")),
    ("GEOPOLITICA", 40, ("war", "guerra", "sanctions", "sanções", "tariff", "tariffs", "tarifa", "tarifas", "invasion", "invasão", "missile",
                         "míssil", "ceasefire", "cessar-fogo", "nuclear", "embargo", "trade war", "guerra comercial")),
    ("ATIVIDADE_EMPREGO", 35, ("gdp", "pib", "payroll", "payrolls", "jobs report", "unemployment", "desemprego", "pmi", "retail sales",
                               "recession", "recessão", "industrial production", "produção industrial")),
    ("COMMODITIES", 30, ("oil", "petróleo", "opec", "opep", "brent", "wti", "iron ore", "minério de ferro", "gold", "ouro", "soybean",
                         "soybeans", "soja", "copper", "cobre", "natural gas", "gás natural")),
    ("CAMBIO_JUROS_EUA", 30, ("dollar", "dólar", "us dollar", "currency", "câmbio", "brl", "usd", "yuan", "treasury yields", "treasuries",
                              "bond yields", "treasury yield")),
    ("BRASIL", 30, ("brazil", "brasil", "brazilian", "brasileiro", "brasileira", "ibovespa", "bovespa", "b3", "petrobras", "lula",
                    "haddad", "tesouro nacional", "ministério da fazenda")),
    ("CHINA", 20, ("china", "chinese", "beijing", "pboc")),
    ("CRISE_VOLATILIDADE", 20, ("crash", "plunge", "plunges", "plummets", "turmoil", "crisis", "crise", "default", "bankruptcy",
                                "bank run", "selloff", "sell-off", "tumble", "tumbles")),
    ("MERCADOS", 15, ("stocks", "equities", "wall street", "nasdaq", "s&p 500", "dow jones", "stock market", "bolsa", "bolsas", "mercado financeiro")),
]
_TAG_PATTERNS = [
    (tag, weight, re.compile("|".join(r"(?<!\w)" + re.escape(t) + r"(?!\w)" for t in terms)))
    for tag, weight, terms in _TAGS
]
MIN_RELEVANCE_DEFAULT = 15


def classify_news(title: str) -> tuple[list[str], int, str]:
    """Heurística de PRIORIZAÇÃO de atenção (não mede nem prevê impacto em preço)."""
    text = title.casefold()
    tags, score = [], 0
    for tag, weight, pattern in _TAG_PATTERNS:
        if pattern.search(text):
            tags.append(tag)
            score += weight
    relevance = min(100, score)
    impact = "ALTA" if relevance >= 60 else "MEDIA" if relevance >= 30 else "BAIXA" if relevance >= MIN_RELEVANCE_DEFAULT else "RUIDO"
    return tags, relevance, impact


def _norm_title(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", title.casefold())).strip()[:120]


# --------------------------------------------------------------------------- fontes
_COMPOUND_SUFFIXES = frozenset({
    "com.br", "gov.br", "org.br", "net.br", "edu.br",
    "co.uk", "org.uk", "gov.uk", "ac.uk",
    "com.au", "gov.au", "org.au", "co.jp", "ne.jp", "or.jp", "com.cn", "com.hk",
})


def _base_domain(host: str) -> str:
    labels = [p for p in host.lower().strip(".").split(".") if p]
    if len(labels) <= 2:
        return ".".join(labels)
    if ".".join(labels[-2:]) in _COMPOUND_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


_DISALLOWED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".localdomain")


def _check_public_hostname(host: str) -> str | None:
    """Retorna motivo de rejeição se o host for IP literal, loopback, link-local, privado ou reservado."""
    cleaned = (host or "").strip().lower().strip(".")
    if not cleaned:
        return "host vazio"
    # Remove zone id de IPv6 (ex.: fe80::1%eth0) antes do parse
    ip_candidate = cleaned.split("%", 1)[0]
    try:
        ip_obj = ipaddress.ip_address(ip_candidate)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if ip_obj.is_loopback:
            return f"IP literal de loopback recusado ({cleaned})"
        if ip_obj.is_link_local:
            return f"IP literal link-local recusado ({cleaned})"
        if ip_obj.is_private:
            return f"IP literal privado recusado ({cleaned})"
        if ip_obj.is_reserved or ip_obj.is_multicast or ip_obj.is_unspecified:
            return f"IP literal reservado/inválido recusado ({cleaned})"
        return f"IP literal recusado ({cleaned})"
    if cleaned == "localhost" or any(cleaned.endswith(sfx) for sfx in _DISALLOWED_HOST_SUFFIXES):
        return f"host local/reservado recusado ({cleaned})"
    labels = [p for p in cleaned.split(".") if p]
    if len(labels) < 2:
        return f"host sem domínio público recusado ({cleaned})"
    # Bloqueia formas ofuscadas numéricas/octais/hexadecimais de IPv4 (ex.: 0177.0.0.1, 0x7f.0.0.1)
    if all(re.fullmatch(r"(0x[0-9a-f]+|[0-9]+)", lbl) for lbl in labels):
        return f"IP literal numérico/ofuscado recusado ({cleaned})"
    return None


def _host_allowed(final_url: str, source_url: str, *, exact_host: bool = False) -> bool:
    final = urllib.parse.urlparse(final_url)
    src = urllib.parse.urlparse(source_url)
    if final.scheme not in {"https", "http"} or not final.hostname:
        return False
    if final.username or final.password:
        return False
    if src.scheme == "https" and final.scheme != "https":
        return False
    host = final.hostname.lower().strip(".")
    if _check_public_hostname(host) is not None:
        return False
    src_host = (src.hostname or "").lower().strip(".")
    if exact_host:
        return bool(src_host) and host == src_host
    base = _base_domain(src_host)
    return host == base or host.endswith("." + base)


def load_sources(config_dir: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """Lê o config embarcado; `news-sources.json` na pasta de dados do usuário tem prioridade."""
    candidates = [data_dir() / "news-sources.json"]
    if config_dir is not None:
        candidates.append(config_dir / "news-sources.json")
    for path in candidates:
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            break
    else:
        raise FileNotFoundError("news-sources.json não encontrado")
    seen: set[str] = set()
    out: dict[str, list[dict[str, Any]]] = {"rss": [], "gdelt": []}
    for kind in ("rss", "gdelt"):
        for entry in raw.get(kind, []):
            sid = entry.get("id")
            if not isinstance(sid, str) or not re.fullmatch(r"[a-z0-9_]{2,40}", sid) or sid in seen:
                raise ValueError(f"Fonte de notícias inválida ou duplicada: {sid!r}")
            seen.add(sid)
            if not isinstance(entry.get("enabled", True), bool) or not isinstance(entry.get("name"), str):
                raise ValueError(f"Fonte {sid}: 'name'/'enabled' inválidos")
            if kind == "rss":
                url = entry.get("url", "")
                if not isinstance(url, str) or not url.startswith("https://") or len(url) > 500:
                    raise ValueError(f"Fonte {sid}: apenas URLs https são aceitas")
                parsed_url = urllib.parse.urlparse(url)
                if parsed_url.scheme != "https" or not parsed_url.hostname or parsed_url.username or parsed_url.password:
                    raise ValueError(f"Fonte {sid}: URL https inválida ou com credenciais")
                host_err = _check_public_hostname(parsed_url.hostname)
                if host_err is not None:
                    raise ValueError(f"Fonte {sid}: {host_err}")
            elif not isinstance(entry.get("query"), str) or not entry["query"].strip():
                raise ValueError(f"Fonte {sid}: query vazia")
            if entry.get("enabled", True):
                out[kind].append({**entry, "kind": kind})
    return out


# --------------------------------------------------------------------------- parsing
def clean_title(value: str | None) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", text).strip()[:300]


def _clean_url(value: str | None) -> str | None:
    url = (value or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or len(url) > 2000:
        return None
    return url


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        parsed = parsedate_to_datetime(value)  # RFC 822 (RSS)
    except (TypeError, ValueError, IndexError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))  # ISO 8601 (Atom)
        except ValueError:
            return None
    if parsed is None:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(data: bytes) -> list[dict[str, Any]]:
    """RSS 2.0, RSS 1.0 (RDF) e Atom. Rejeita DOCTYPE/ENTITY (ataques de expansão de entidades)."""
    head = data[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in data.lower():
        raise ValueError("Feed com DOCTYPE/ENTITY recusado por segurança")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"XML inválido: {exc}") from exc
    if _local(root.tag).lower() not in {"rss", "feed", "rdf"}:
        raise ValueError("Resposta não é um feed RSS/Atom")
    items = []
    for node in root.iter():
        if _local(node.tag) not in {"item", "entry"}:
            continue
        fields: dict[str, str] = {}
        link_attr = None
        for child in node:
            name = _local(child.tag)
            if name == "link" and child.get("href") and (child.get("rel") in (None, "alternate")):
                link_attr = child.get("href")
            elif name in {"title", "link", "pubDate", "published", "updated", "date", "guid"} and name not in fields:
                fields[name] = "".join(child.itertext()).strip()
        title = clean_title(fields.get("title"))
        url = _clean_url(link_attr or fields.get("link") or (fields.get("guid") if (fields.get("guid") or "").startswith("http") else None))
        if title and url:
            items.append({"title": title, "url": url,
                          "published": _parse_date(fields.get("pubDate") or fields.get("published") or fields.get("updated") or fields.get("date"))})
    return items


def parse_gdelt(data: bytes) -> list[dict[str, Any]]:
    try:
        payload = json.loads(data.decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise ValueError("Resposta do GDELT não é JSON (limite de taxa ou erro temporário)") from exc
    items = []
    for art in payload.get("articles", []) if isinstance(payload, dict) else []:
        title, url = clean_title(art.get("title")), _clean_url(art.get("url"))
        if not title or not url:
            continue
        try:
            published = datetime.strptime(art.get("seendate", ""), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            published = None
        items.append({"title": title, "url": url, "published": published, "domain": clean_title(art.get("domain")) or None})
    return items


# --------------------------------------------------------------------------- armazenamento
def initialize_news_storage() -> None:
    key = str(data_dir())
    with _schema_lock:
        if key in _schema_ready:
            return
        _init_news_schema()
        _schema_ready.add(key)


def _init_news_schema() -> None:
    with connect() as db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS news_items (
            id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            source_name TEXT NOT NULL,
            region TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            title_norm TEXT NOT NULL,
            url TEXT NOT NULL,
            published_at TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            available_at TEXT NOT NULL,
            tags_json TEXT NOT NULL,
            relevance INTEGER NOT NULL,
            impact TEXT NOT NULL
          );
          CREATE INDEX IF NOT EXISTS idx_news_published ON news_items(published_at);
          CREATE INDEX IF NOT EXISTS idx_news_available ON news_items(available_at);
          CREATE INDEX IF NOT EXISTS idx_news_norm ON news_items(title_norm);
          CREATE TABLE IF NOT EXISTS news_sync (
            source_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            last_attempt_at TEXT,
            last_success_at TEXT,
            last_status TEXT NOT NULL DEFAULT 'never',
            item_count INTEGER NOT NULL DEFAULT 0,
            new_count INTEGER NOT NULL DEFAULT 0,
            message TEXT NOT NULL DEFAULT ''
          );
        """)
        cols = {row[1] for row in db.execute("PRAGMA table_info(news_items)").fetchall()}
        if "available_at" not in cols:
            db.execute("ALTER TABLE news_items ADD COLUMN available_at TEXT")
            db.execute("UPDATE news_items SET available_at = fetched_at WHERE available_at IS NULL")
            db.execute("CREATE INDEX IF NOT EXISTS idx_news_available ON news_items(available_at)")


def ingest(items: list[dict[str, Any]], source: dict[str, Any], now: datetime) -> int:
    """Grava itens novos; descarta velhos, sem relevância e duplicatas (mesmo título normalizado)."""
    initialize_news_storage()
    cutoff = now - timedelta(hours=MAX_AGE_HOURS)
    inserted = 0
    with connect() as db:
        for item in items:
            published = item.get("published") or now
            if published > now + timedelta(minutes=10):
                published = now
            if published < cutoff:
                continue
            tags, relevance, impact = classify_news(item["title"])
            if relevance < MIN_RELEVANCE_DEFAULT:
                continue
            norm = _norm_title(item["title"])
            if not norm:
                continue
            item_id = hashlib.sha256(item["url"].encode("utf-8")).hexdigest()[:24]
            if db.execute("SELECT 1 FROM news_items WHERE id=? OR title_norm=?", (item_id, norm)).fetchone():
                continue
            name = source["name"] if source["kind"] == "rss" else (item.get("domain") or source["name"])
            # Timestamp real de disponibilidade (point-in-time): nunca anterior à chegada real (fetched_at = now).
            available_dt = max(published, now)
            db.execute(
                "INSERT INTO news_items(id,source_id,source_name,region,title,title_norm,url,published_at,fetched_at,available_at,tags_json,relevance,impact)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (item_id, source["id"], name, source.get("region", ""), item["title"], norm, item["url"],
                 published.isoformat(), now.isoformat(), available_dt.isoformat(), json.dumps(tags), relevance, impact),
            )
            inserted += 1
    return inserted


def prune(now: datetime | None = None) -> None:
    initialize_news_storage()
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(hours=RETENTION_HOURS)).isoformat()
    with connect() as db:
        db.execute("DELETE FROM news_items WHERE COALESCE(available_at, fetched_at) < ?", (cutoff,))
        db.execute(
            "DELETE FROM news_items WHERE id NOT IN "
            "(SELECT id FROM news_items ORDER BY COALESCE(available_at, fetched_at) DESC, published_at DESC LIMIT ?)",
            (MAX_ROWS,),
        )


def _record_sync(source: dict[str, Any], now: datetime, ok: bool, item_count: int, new_count: int, message: str) -> None:
    with connect() as db:
        db.execute("""
          INSERT INTO news_sync(source_id,name,kind,last_attempt_at,last_success_at,last_status,item_count,new_count,message)
          VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET
            name=excluded.name, kind=excluded.kind, last_attempt_at=excluded.last_attempt_at,
            last_success_at=CASE WHEN excluded.last_status='ok' THEN excluded.last_success_at ELSE news_sync.last_success_at END,
            last_status=excluded.last_status, item_count=excluded.item_count, new_count=excluded.new_count, message=excluded.message
        """, (source["id"], source["name"], source["kind"], now.isoformat(), now.isoformat() if ok else None,
              "ok" if ok else "error", item_count, new_count, message[:300]))


# --------------------------------------------------------------------------- rede
class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Valida o destino de um redirect ANTES de segui-lo.

    A âncora (URL da fonte RSS / do GDELT) é guardada no Request como
    `_prumo_anchor_url` por `_http_get`. Sem âncora — outro código do
    mesmo processo usando `urlopen` sem passar por aqui — o comportamento
    é o padrão da stdlib (permite o redirect).
    """
    _prumo_validating_redirect = True

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        anchor = getattr(req, "_prumo_anchor_url", None)
        exact_host = bool(getattr(req, "_prumo_exact_host", False))
        if anchor is not None and not _host_allowed(newurl, anchor, exact_host=exact_host):
            host = urllib.parse.urlparse(newurl).hostname
            try:
                fp.close()  # não deixa a conexão do redirect pendurada
            except Exception:
                pass
            raise urllib.error.HTTPError(
                req.full_url, code,
                f"Redirecionamento para host não permitido: {host}",
                headers, fp)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and anchor is not None:
            new._prumo_anchor_url = anchor  # propaga a âncora p/ redirects em cadeia
            if exact_host:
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


def _http_get(url: str, anchor_url: str, timeout: float = FETCH_TIMEOUT_S) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml, application/json, */*"})
    request._prumo_anchor_url = anchor_url  # type: ignore[attr-defined]
    # Usa urllib.request.urlopen (mantém compatibilidade com mocks de teste);
    # o redirect é bloqueado ANTES de contatar host estrangeiro pelo handler acima,
    # e a checagem pós-resposta permanece como 2ª linha de defesa.
    with urllib.request.urlopen(request, timeout=timeout) as response:
        final_url = getattr(response, "geturl", lambda: url)()
        if not _host_allowed(final_url, anchor_url):  # a allowlist vale também após redirecionamentos
            raise ValueError(f"Redirecionamento para host não permitido: {urllib.parse.urlparse(final_url).hostname}")
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("Resposta maior que o limite de 2 MB")
    return data


def _fetch_rss(source: dict[str, Any]) -> list[dict[str, Any]]:
    return parse_feed(_http_get(source["url"], source["url"]))


def _fetch_gdelt(source: dict[str, Any]) -> list[dict[str, Any]]:
    global _last_gdelt_request
    with _gdelt_lock:  # serializa e respeita o espaçamento pedido pelo GDELT
        wait = GDELT_SPACING_S - (time.monotonic() - _last_gdelt_request)
        if wait > 0:
            time.sleep(wait)
        _last_gdelt_request = time.monotonic()
    params = {"query": source["query"], "mode": "ArtList", "format": "json", "sort": "datedesc",
              "maxrecords": str(min(int(source.get("maxrecords", 75)), 250)), "timespan": source.get("timespan", "2h")}
    return parse_gdelt(_http_get(f"{GDELT_URL}?{urllib.parse.urlencode(params)}", GDELT_URL))


_NETWORK_ERRORS = (OSError, urllib.error.URLError, http.client.HTTPException, ValueError, UnicodeError)


def _due(source: dict[str, Any], now: datetime, force: bool) -> bool:
    if force:
        return True
    with connect() as db:
        row = db.execute("SELECT last_attempt_at FROM news_sync WHERE source_id=?", (source["id"],)).fetchone()
    if not row or not row["last_attempt_at"]:
        return True
    interval = RSS_MIN_INTERVAL_S if source["kind"] == "rss" else GDELT_MIN_INTERVAL_S
    return now - datetime.fromisoformat(row["last_attempt_at"]) >= timedelta(seconds=interval)


def refresh_news(sources: dict[str, list[dict[str, Any]]] | None = None, force: bool = False, config_dir: Path | None = None) -> dict[str, Any]:
    initialize_news_storage()
    sources = sources if sources is not None else load_sources(config_dir)
    now = datetime.now(timezone.utc)
    due = [s for kind in ("rss", "gdelt") for s in sources[kind] if _due(s, now, force)]
    results: list[dict[str, Any]] = []

    def work(src: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]] | None, str]:
        try:
            return src, (_fetch_rss(src) if src["kind"] == "rss" else _fetch_gdelt(src)), ""
        except _NETWORK_ERRORS as exc:
            return src, None, str(exc)[:300]

    rss_due = [s for s in due if s["kind"] == "rss"]
    gdelt_due = [s for s in due if s["kind"] == "gdelt"]
    fetched: list[tuple[dict[str, Any], list[dict[str, Any]] | None, str]] = []
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(rss_due) + len(gdelt_due)))) as pool:
        fetched = list(pool.map(work, rss_due + gdelt_due))
    total_new = 0
    for src, items, error in fetched:
        if items is None:
            _record_sync(src, now, False, 0, 0, error)
            results.append({"id": src["id"], "ok": False, "error": error})
            continue
        try:
            new = ingest(items, src, now)
        except sqlite3.Error as exc:
            _record_sync(src, now, False, len(items), 0, f"armazenamento: {exc}")
            results.append({"id": src["id"], "ok": False, "error": "storage_error"})
            continue
        total_new += new
        _record_sync(src, now, True, len(items), new, "ok")
        results.append({"id": src["id"], "ok": True, "items": len(items), "new": new})
    prune(now)
    return {"ok": any(r["ok"] for r in results) or not results, "attempted": len(due), "skipped_recent": sum(len(v) for v in sources.values()) - len(due),
            "new_items": total_new, "sources": results, "updated_at": now.isoformat()}


# --------------------------------------------------------------------------- consultas
def list_news(
    limit: int = 60,
    min_relevance: int = MIN_RELEVANCE_DEFAULT,
    category: str | None = None,
    since: str | None = None,
    sort: str = "recent",
    as_of: str | None = None,
) -> dict[str, Any]:
    """Lista notícias respeitando o timestamp real de disponibilidade (`available_at` / `fetched_at`).

    - `since` filtra por `COALESCE(available_at, fetched_at) >= since` (sem uso retroativo de `published_at`).
    - `as_of` bloqueia notícias futuras ainda não chegadas (`COALESCE(available_at, fetched_at) <= as_of`).
    """
    initialize_news_storage()
    clauses, args = ["relevance >= ?"], [int(min_relevance)]
    if category:
        clauses.append("tags_json LIKE ?")
        args.append(f'%"{category.upper()}"%')
    if since:
        from .intelligence_calendar import _to_utc_iso
        clauses.append("COALESCE(available_at, fetched_at) >= ?")
        args.append(_to_utc_iso(since, "since"))
    if as_of:
        from .intelligence_calendar import _to_utc_iso
        clauses.append("COALESCE(available_at, fetched_at) <= ?")
        args.append(_to_utc_iso(as_of, "as_of"))
    order = (
        "ORDER BY relevance DESC, COALESCE(available_at, fetched_at) DESC, published_at DESC"
        if sort == "impact"
        else "ORDER BY COALESCE(available_at, fetched_at) DESC, published_at DESC"
    )
    with connect() as db:
        rows = db.execute(f"SELECT * FROM news_items WHERE {' AND '.join(clauses)} {order} LIMIT ?", (*args, max(1, min(int(limit), 200)))).fetchall()
    status = news_status()
    return {
        "items": [
            {
                "id": r["id"],
                "source": r["source_name"],
                "region": r["region"],
                "title": r["title"],
                "url": r["url"],
                "published_at": r["published_at"],
                "fetched_at": r["fetched_at"],
                "available_at": r["available_at"] or r["fetched_at"],
                "tags": json.loads(r["tags_json"]),
                "relevance": r["relevance"],
                "impact": r["impact"],
            }
            for r in rows
        ],
        "count": len(rows), "stale": status["stale"], "warning": status["warning"], "last_success_at": status["last_success_at"],
        "last_success_age_seconds": status["last_success_age_seconds"],
        "disclaimer": "Notícias são contexto de atenção, não sinais de compra ou venda.", "orders_enabled": False,
    }


def news_status() -> dict[str, Any]:
    initialize_news_storage()
    with connect() as db:
        rows = db.execute("SELECT * FROM news_sync ORDER BY source_id").fetchall()
        total = db.execute("SELECT COUNT(*) FROM news_items").fetchone()[0]
    last_success = max((r["last_success_at"] for r in rows if r["last_success_at"]), default=None)
    stale = True
    age_seconds: int | None = None
    if last_success:
        delta = datetime.now(timezone.utc) - datetime.fromisoformat(last_success)
        age_seconds = max(0, int(delta.total_seconds()))
        stale = delta > timedelta(minutes=STALE_AFTER_MIN)
    ok = sum(1 for r in rows if r["last_status"] == "ok")
    return {
        "stored_items": total, "sources_total": len(rows), "sources_ok": ok, "last_success_at": last_success,
        "last_success_age_seconds": age_seconds,
        "stale": stale, "warning": "DADOS DE NOTÍCIAS DESATUALIZADAS" if stale else None,
        "sources": [{"id": r["source_id"], "name": r["name"], "kind": r["kind"], "status": r["last_status"],
                     "last_attempt_at": r["last_attempt_at"], "last_success_at": r["last_success_at"],
                     "items": r["item_count"], "new": r["new_count"], "message": r["message"]} for r in rows],
        "orders_enabled": False,
    }


# --------------------------------------------------------------------------- execução em segundo plano
_running = threading.Event()
_stop = threading.Event()
_refresh_lock = threading.Lock()
_autorefresh_lock = threading.Lock()
_autorefresh_thread: threading.Thread | None = None


def refresh_in_background(config_dir: Path | None = None, force: bool = True) -> bool:
    """Dispara uma atualização sem bloquear o chamador. False se já houver uma em andamento."""
    with _refresh_lock:
        if _running.is_set():
            return False
        _running.set()

    def run() -> None:
        try:
            refresh_news(force=force, config_dir=config_dir)
        except Exception as exc:  # noqa: BLE001 - a thread nunca pode morrer silenciosamente sem registro
            print(f"[PrumoEngine] falha na atualização de notícias: {exc!r}")
        finally:
            _running.clear()

    threading.Thread(target=run, name="news-refresh", daemon=True).start()
    return True


def is_refreshing() -> bool:
    return _running.is_set()


def start_autorefresh(config_dir: Path | None = None, interval_s: int = 300, first_delay_s: float = 3.0) -> threading.Thread:
    global _autorefresh_thread
    with _autorefresh_lock:
        if _autorefresh_thread is not None and _autorefresh_thread.is_alive():
            return _autorefresh_thread
        _stop.clear()

        def loop() -> None:
            if _stop.wait(first_delay_s):
                return
            while not _stop.is_set():
                refresh_in_background(config_dir, force=False)
                if _stop.wait(interval_s):
                    return

        thread = threading.Thread(target=loop, name="news-autorefresh", daemon=True)
        thread.start()
        _autorefresh_thread = thread
        return thread


def stop_autorefresh() -> None:
    _stop.set()
