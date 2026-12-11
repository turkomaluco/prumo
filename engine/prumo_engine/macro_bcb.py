"""Macroeconomia com valores reais do Banco Central (SGS, PTAX e Focus) + cálculo de Surpresa.

Respeita o limite oficial do BCB de 10 anos por consulta dividindo automaticamente intervalos
maiores em janelas <= 10 anos. Allowlist fixa nos domínios oficiais do BCB.
"""
from __future__ import annotations

import json
import math
import statistics
import threading
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .storage import connect, data_dir

ALLOWED_BCB_HOSTS = frozenset({"api.bcb.gov.br", "olinda.bcb.gov.br"})
SGS_URL = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{code}/dados"
PTAX_URL = "https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/CotacaoDolarPeriodo(dataInicial=@dataInicial,dataFinalCotacao=@dataFinalCotacao)"
FOCUS_MONTHLY_URL = "https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/ExpectativaMercadoMensal"
FOCUS_ANNUAL_URL = "https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/ExpectativasMercadoAnuais"
MAX_SPAN_DAYS = 3650  # ~10 anos (limite do BCB por consulta)
MAX_RESPONSE_BYTES = 5_000_000

_schema_ready: set[str] = set()
_schema_lock = threading.Lock()


def _validate_bcb_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Esquema não permitido para API do BCB (exige HTTPS): {parsed.scheme}")
    if parsed.username or parsed.password:
        raise ValueError("Credenciais embutidas na URL não são permitidas")
    if host not in ALLOWED_BCB_HOSTS:
        raise ValueError(f"Host não permitido (fora da allowlist oficial BCB): {host}")


class _BCBRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_bcb_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def split_date_windows(start: date, end: date, max_days: int = MAX_SPAN_DAYS) -> list[tuple[date, date]]:
    """Divide qualquer período em janelas de no máximo 10 anos (limite BCB)."""
    if end < start:
        raise ValueError("Data final anterior à data inicial")
    windows: list[tuple[date, date]] = []
    cur = start
    while cur <= end:
        win_end = min(end, cur + timedelta(days=max_days))
        windows.append((cur, win_end))
        cur = win_end + timedelta(days=1)
    return windows


def initialize_macro_storage() -> None:
    key = str(data_dir())
    with _schema_lock:
        if key in _schema_ready:
            return
    with connect() as db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS macro_surprises (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            indicator TEXT NOT NULL,
            reference_date TEXT NOT NULL,
            released_at TEXT NOT NULL,
            actual_value REAL NOT NULL,
            focus_median REAL NOT NULL,
            surprise REAL NOT NULL,
            surprise_zscore REAL,
            event_uid TEXT,
            source TEXT NOT NULL DEFAULT 'BCB',
            UNIQUE(indicator, reference_date)
          );
          CREATE INDEX IF NOT EXISTS idx_macro_indicator_date ON macro_surprises(indicator, reference_date);
        """)
    with _schema_lock:
        _schema_ready.add(key)


def _bcb_get_json(url: str, timeout: float = 12.0) -> Any:
    _validate_bcb_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": "PrumoQuant/0.4 (private desktop macro)", "Accept": "application/json"})
    opener = urllib.request.build_opener(_BCBRedirectHandler)
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Resposta do BCB excedeu 5 MB")
    return json.loads(raw.decode("utf-8"))


def fetch_sgs_series(code: int, start: date, end: date, timeout: float = 12.0) -> list[dict[str, Any]]:
    """Busca série SGS do BCB respeitando janelas de até 10 anos."""
    if not isinstance(code, int) or code <= 0:
        raise ValueError("Código SGS inválido")
    points: list[dict[str, Any]] = []
    for w_start, w_end in split_date_windows(start, end):
        params = urllib.parse.urlencode({
            "formato": "json",
            "dataInicial": w_start.strftime("%d/%m/%Y"),
            "dataFinal": w_end.strftime("%d/%m/%Y"),
        })
        url = f"{SGS_URL.format(code=code)}?{params}"
        rows = _bcb_get_json(url, timeout=timeout)
        if isinstance(rows, list):
            for r in rows:
                try:
                    val = float(str(r["valor"]).replace(",", "."))
                    points.append({"date": r["data"], "value": val})
                except (KeyError, ValueError, TypeError):
                    continue
    return points


def fetch_ptax_series(start: date, end: date, timeout: float = 12.0) -> list[dict[str, Any]]:
    """Busca cotações diárias PTAX (compra/venda) do BCB em janelas de até 10 anos."""
    points: list[dict[str, Any]] = []
    for w_start, w_end in split_date_windows(start, end):
        params = urllib.parse.urlencode({
            "@dataInicial": f"'{w_start.strftime('%m-%d-%Y')}'",
            "@dataFinalCotacao": f"'{w_end.strftime('%m-%d-%Y')}'",
            "$format": "json",
        })
        payload = _bcb_get_json(f"{PTAX_URL}?{params}", timeout=timeout)
        rows = payload.get("value", []) if isinstance(payload, dict) else []
        for r in rows:
            try:
                points.append({
                    "timestamp": str(r["dataHoraCotacao"]),
                    "buy": float(r["cotacaoCompra"]),
                    "sell": float(r["cotacaoVenda"]),
                })
            except (KeyError, ValueError, TypeError):
                continue
    return points


def fetch_focus_expectations(
    indicator: str,
    start: date,
    end: date,
    annual: bool = False,
    timeout: float = 12.0,
) -> list[dict[str, Any]]:
    """Busca medianas do Relatório Focus (Olinda BCB) para cálculo de surpresa macro."""
    ind = indicator.strip()
    if not ind:
        raise ValueError("indicator obrigatório")
    safe_ind = ind.replace("'", "''")
    base_url = FOCUS_ANNUAL_URL if annual else FOCUS_MONTHLY_URL
    points: list[dict[str, Any]] = []
    for w_start, w_end in split_date_windows(start, end):
        flt = f"Indicador eq '{safe_ind}' and Data ge '{w_start.isoformat()}' and Data le '{w_end.isoformat()}'"
        params = urllib.parse.urlencode({"$filter": flt, "$orderby": "Data asc", "$top": "5000", "$format": "json"})
        payload = _bcb_get_json(f"{base_url}?{params}", timeout=timeout)
        rows = payload.get("value", []) if isinstance(payload, dict) else []
        for r in rows:
            try:
                points.append({
                    "indicator": str(r.get("Indicador", ind)),
                    "date": str(r["Data"]),
                    "reference_date": str(r.get("DataReferencia", "")),
                    "median": float(r["Mediana"]),
                    "mean": float(r["Media"]) if r.get("Media") is not None else None,
                    "respondents": int(r["numeroRespondentes"]) if r.get("numeroRespondentes") is not None else None,
                })
            except (KeyError, ValueError, TypeError):
                continue
    return points


def record_macro_surprise(
    indicator: str,
    reference_date: str,
    actual_value: float,
    focus_median: float,
    event_uid: str | None = None,
    released_at: str | None = None,
    source: str = "BCB/Focus",
) -> dict[str, Any]:
    """Calcula e persiste surpresa macroeconômica (divulgado - mediana Focus) + z-score histórico."""
    initialize_macro_storage()
    ind = indicator.strip().upper()
    if not ind:
        raise ValueError("indicator obrigatório")
    if not (math.isfinite(actual_value) and math.isfinite(focus_median)):
        raise ValueError("actual_value e focus_median devem ser finitos")
    surprise = round(float(actual_value) - float(focus_median), 6)
    now = released_at or datetime.now(timezone.utc).isoformat()

    with connect() as db:
        # Estritamente causal (zero look-ahead): usa somente divulgações ANTERIORES a reference_date
        prev = [
            float(r["surprise"])
            for r in db.execute(
                "SELECT surprise FROM macro_surprises WHERE indicator = ? AND reference_date < ?",
                (ind, reference_date),
            ).fetchall()
        ]
        zscore: float | None = None
        if len(prev) >= 3:
            std = statistics.stdev(prev)
            if std > 1e-12:
                zscore = round((surprise - statistics.fmean(prev)) / std, 4)
        db.execute(
            """
            INSERT INTO macro_surprises(
              indicator,reference_date,released_at,actual_value,focus_median,
              surprise,surprise_zscore,event_uid,source
            ) VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(indicator,reference_date) DO UPDATE SET
              released_at=excluded.released_at, actual_value=excluded.actual_value,
              focus_median=excluded.focus_median, surprise=excluded.surprise,
              surprise_zscore=excluded.surprise_zscore, event_uid=excluded.event_uid,
              source=excluded.source
            """,
            (ind, reference_date, now, float(actual_value), float(focus_median), surprise, zscore, event_uid, source),
        )
    return {
        "indicator": ind,
        "reference_date": reference_date,
        "actual_value": float(actual_value),
        "focus_median": float(focus_median),
        "surprise": surprise,
        "surprise_zscore": zscore,
        "event_uid": event_uid,
        "orders_enabled": False,
    }


def list_macro_surprises(indicator: str | None = None, limit: int = 100) -> dict[str, Any]:
    initialize_macro_storage()
    clauses, args = [], []
    if indicator:
        clauses.append("indicator = ?")
        args.append(indicator.strip().upper())
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as db:
        rows = db.execute(
            f"SELECT * FROM macro_surprises {where} ORDER BY reference_date DESC LIMIT ?",
            (*args, max(1, min(int(limit), 500))),
        ).fetchall()
    return {
        "items": [dict(r) for r in rows],
        "count": len(rows),
        "orders_enabled": False,
    }
