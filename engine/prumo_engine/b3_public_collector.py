"""Coletor Público Oficial B3 & BCB (Custo Zero, HTTPS Estrito, Parquet ZSTD 1 GB RAM).

Coleta, audita e compacta dados públicos oficiais sem corretora nem credenciais:
- B3 Pesquisa por Pregão (`SPRD{YYMMDD}.zip` — XML `BVBG.187.01` oficial): preços de ajuste diário
  (`AdjstdQt`), taxa de ajuste (`AdjstdQtTax` para `DI1`), contratos em aberto (`OpnIntrst`), OHLC,
  VWAP e quantidade de negócios para contratos futuros listados (`WIN`, `IND`, `WDO`, `DOL`, `DI1`).
- Banco Central do Brasil SGS (`api.bcb.gov.br`): PTAX (`sgs.1`), CDI (`sgs.4389`) e Selic (`sgs.432`).

Garantias do MANIFESTO PRUMO QUANT:
- HTTPS estrito com allowlist (`www.b3.com.br`, `api.bcb.gov.br`), bloqueando downgrade e credenciais.
- Leitura XML em streaming (`iterparse` + `clear()`) + DuckDB (`memory_limit='1GB'`, `threads=2`).
- Higiene por pregão bloqueando duplicações, preços inválidos, OHLC incoerente ou divergência de data.
- Manifesto SHA-256 imutável. Nunca habilita ordens reais (`orders_enabled = False`, `fail_closed = True`).
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .b3_calendar import is_b3_business_day
from .market_store import duckdb_available

ALLOWED_PUBLIC_HOSTS = {"www.b3.com.br", "api.bcb.gov.br"}
TARGET_ROOT_SYMBOLS = ("WIN", "IND", "WDO", "DOL", "DI1")
FUTURE_TICKER_RE = re.compile(r"^(WIN|IND|WDO|DOL|DI1)[FGHJKMNQUVXZ]\d{2}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_UNCOMPRESSED_XML_BYTES = 250 * 1024 * 1024  # proteção anti zip-bomb (250 MB)

BCB_PUBLIC_SERIES = {
    "PTAX": 1,
    "SELIC": 432,
    "CDI": 4389,
}


def validate_public_https_url(url: str) -> str:
    """Garante esquema HTTPS estrito, sem credenciais e dentro da allowlist oficial B3/BCB."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"Esquema bloqueado (somente HTTPS): {url}")
    if parsed.username or parsed.password:
        raise ValueError("Credenciais em URL são proibidas")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_PUBLIC_HOSTS:
        raise ValueError(f"Host fora da allowlist oficial B3/BCB: {host}")
    return url


class _StrictPublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        validate_public_https_url(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _fetch_https_bytes(url: str, timeout: float = 25.0) -> bytes:
    validate_public_https_url(url)
    opener = urllib.request.build_opener(_StrictPublicRedirectHandler())
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "PrumoQuantResearch/1.0 (+b3-public-zero-cost)"},
    )
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_float(text: str | None) -> float | None:
    if text is None:
        return None
    s = text.strip().replace(",", ".")
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _extract_latest_xml_bytes(raw_zip_bytes: bytes) -> bytes:
    """Extrai o XML mais recente de um ZIP B3 (`SPRD`/`PR`, que pode conter ZIP aninhado)."""
    if not raw_zip_bytes.startswith(b"PK"):
        if b"<PricRpt" in raw_zip_bytes or raw_zip_bytes.lstrip().startswith(b"<?xml"):
            return raw_zip_bytes
        raise ValueError("Payload B3 inválido: não é ZIP nem XML BVBG")

    with zipfile.ZipFile(io.BytesIO(raw_zip_bytes)) as z1:
        names1 = sorted(z1.namelist())
        if not names1:
            raise ValueError("Arquivo ZIP B3 vazio")
        xml_in_z1 = [n for n in names1 if n.lower().endswith(".xml")]
        if xml_in_z1:
            info = z1.getinfo(xml_in_z1[-1])
            if info.file_size > MAX_UNCOMPRESSED_XML_BYTES:
                raise ValueError(f"XML excede limite seguro: {info.file_size} bytes")
            return z1.read(xml_in_z1[-1])

        zip_in_z1 = [n for n in names1 if n.lower().endswith(".zip")]
        if not zip_in_z1:
            raise ValueError(f"Nenhum XML ou ZIP interno encontrado em {names1}")
        inner_bytes = z1.read(zip_in_z1[-1])

    with zipfile.ZipFile(io.BytesIO(inner_bytes)) as z2:
        xml_in_z2 = sorted(n for n in z2.namelist() if n.lower().endswith(".xml"))
        if not xml_in_z2:
            raise ValueError("ZIP interno B3 sem arquivos XML")
        info = z2.getinfo(xml_in_z2[-1])
        if info.file_size > MAX_UNCOMPRESSED_XML_BYTES:
            raise ValueError(f"XML interno excede limite seguro: {info.file_size} bytes")
        return z2.read(xml_in_z2[-1])


def parse_b3_sprd_zip_bytes(
    raw_bytes: bytes,
    *,
    expected_trade_date: str | None = None,
    target_roots: tuple[str, ...] = TARGET_ROOT_SYMBOLS,
) -> list[dict[str, Any]]:
    """Analisa XML oficial B3 (`BVBG.187` / `BVBG.086`) em streaming de memória constante."""
    xml_bytes = _extract_latest_xml_bytes(raw_bytes)
    allowed_roots = {r.upper() for r in target_roots}
    rows: list[dict[str, Any]] = []

    context = ET.iterparse(io.BytesIO(xml_bytes), events=("end",))
    for _event, elem in context:
        if _local_tag(elem.tag) != "PricRpt":
            continue
        trade_dt = ""
        ticker = ""
        attrs: dict[str, float | None] = {
            "open_interest": None,
            "open_price": None,
            "low_price": None,
            "high_price": None,
            "vwap_price": None,
            "close_price": None,
            "settlement_price": None,
            "prev_settlement_price": None,
            "settlement_rate_pct": None,
            "trades_qty": None,
            "financial_volume_brl": None,
        }
        tag_map = {
            "OpnIntrst": "open_interest",
            "FrstPric": "open_price",
            "MinPric": "low_price",
            "MaxPric": "high_price",
            "TradAvrgPric": "vwap_price",
            "LastPric": "close_price",
            "AdjstdQt": "settlement_price",
            "PrvsAdjstdQt": "prev_settlement_price",
            "AdjstdQtTax": "settlement_rate_pct",
            "RglrTxsQty": "trades_qty",
            "NtlFinVol": "financial_volume_brl",
        }
        for sub in elem.iter():
            lt = _local_tag(sub.tag)
            if lt == "Dt" and sub.text and not trade_dt:
                trade_dt = sub.text.strip()
            elif lt == "TckrSymb" and sub.text and not ticker:
                ticker = sub.text.strip().upper()
            elif lt in tag_map and attrs[tag_map[lt]] is None:
                attrs[tag_map[lt]] = _parse_float(sub.text)

        elem.clear()

        if not ticker or not FUTURE_TICKER_RE.match(ticker):
            continue
        root_sym = ticker[:3]
        if root_sym not in allowed_roots:
            continue
        if expected_trade_date and trade_dt and trade_dt != expected_trade_date:
            continue

        rows.append({
            "trade_date": trade_dt or (expected_trade_date or ""),
            "ticker": ticker,
            "root_symbol": root_sym,
            "open_interest": int(round(attrs["open_interest"])) if attrs["open_interest"] is not None else 0,
            "open_price": attrs["open_price"],
            "low_price": attrs["low_price"],
            "high_price": attrs["high_price"],
            "vwap_price": attrs["vwap_price"],
            "close_price": attrs["close_price"],
            "settlement_price": attrs["settlement_price"],
            "prev_settlement_price": attrs["prev_settlement_price"],
            "settlement_rate_pct": attrs["settlement_rate_pct"],
            "trades_qty": int(round(attrs["trades_qty"])) if attrs["trades_qty"] is not None else 0,
            "financial_volume_brl": attrs["financial_volume_brl"],
        })

    return rows


def audit_b3_session_rows(trade_date: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Higiene por pregão (Seção 3 Manifesto): bloqueia datas sem pregão, duplicações ou preços inválidos."""
    reasons: list[str] = []
    if not ISO_DATE_RE.match(trade_date):
        reasons.append(f"invalid_trade_date({trade_date})")
    else:
        dt_obj = date.fromisoformat(trade_date)
        if not is_b3_business_day(dt_obj):
            reasons.append(f"non_trading_day({trade_date})")

    if not rows:
        reasons.append("empty_session_rows")

    seen_tickers: set[str] = set()
    duplicates = 0
    invalid_prices = 0
    invalid_ohlc = 0
    date_mismatches = 0
    valid_rows: list[dict[str, Any]] = []
    removed_records_log: list[dict[str, Any]] = []
    removed_by_reason: dict[str, int] = {}

    def _log_removed(ticker: str, reason: str) -> None:
        removed_by_reason[reason] = removed_by_reason.get(reason, 0) + 1
        if len(removed_records_log) < 500:
            removed_records_log.append({
                "trade_date": trade_date,
                "ticker": ticker,
                "reason": reason,
            })

    for r in rows:
        tk = str(r.get("ticker", "")).upper()
        if str(r.get("trade_date", "")) != trade_date:
            date_mismatches += 1
        if tk in seen_tickers:
            duplicates += 1
            _log_removed(tk, "duplicate_ticker")
            continue
        seen_tickers.add(tk)

        settle = r.get("settlement_price")
        close_px = r.get("close_price")
        ref_px = settle if settle is not None else close_px
        if ref_px is None or not math.isfinite(float(ref_px)) or float(ref_px) <= 0.0:
            invalid_prices += 1
            _log_removed(tk, "invalid_or_non_positive_price")
            continue

        hi = r.get("high_price")
        lo = r.get("low_price")
        if hi is not None and lo is not None and float(hi) < float(lo):
            invalid_ohlc += 1
            _log_removed(tk, "invalid_ohlc_high_below_low")
            continue

        valid_rows.append(r)

    if date_mismatches > 0:
        reasons.append(f"date_mismatch({date_mismatches})")
    if duplicates > 0:
        reasons.append(f"duplicate_tickers({duplicates})")
    if invalid_ohlc > 0:
        reasons.append(f"invalid_ohlc({invalid_ohlc})")
    if not valid_rows and rows:
        reasons.append(f"all_prices_invalid({invalid_prices})")

    roots_present = sorted({str(r["root_symbol"]) for r in valid_rows})
    if "WIN" not in roots_present and "IND" not in roots_present:
        reasons.append("missing_equity_index_futures")
    if "DI1" not in roots_present:
        reasons.append("missing_di1_curve")

    return {
        "trade_date": trade_date,
        "clean": len(reasons) == 0,
        "reasons": reasons,
        "raw_rows": len(rows),
        "valid_rows_count": len(valid_rows),
        "invalid_prices_dropped": invalid_prices,
        "duplicates": duplicates,
        "invalid_ohlc": invalid_ohlc,
        "removed_records_total": sum(removed_by_reason.values()),
        "removed_by_reason": removed_by_reason,
        "removed_records_log": removed_records_log,
        "roots_present": roots_present,
        "valid_rows": valid_rows,
        "orders_enabled": False,
        "fail_closed": True,
    }


def parse_bcb_sgs_json(raw_bytes: bytes, series_name: str) -> list[dict[str, Any]]:
    """Converte resposta JSON oficial da API SGS do Banco Central em série diária auditada."""
    payload = json.loads(raw_bytes.decode("utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"Resposta BCB SGS inválida para {series_name}")
    by_day: dict[str, float] = {}
    for item in payload:
        raw_dt = str(item.get("data", "")).strip()
        val = _parse_float(str(item.get("valor", "")))
        if not raw_dt or val is None or val <= 0.0:
            continue
        parts = raw_dt.split("/")
        if len(parts) != 3:
            continue
        iso = f"{parts[2]}-{parts[1].zfill(2)}-{parts[0].zfill(2)}"
        if ISO_DATE_RE.match(iso):
            by_day[iso] = float(val)
    return [
        {"trade_date": d, "series": series_name.upper(), "value": by_day[d]}
        for d in sorted(by_day.keys())
    ]


def fetch_b3_sprd_day(trade_date: date, timeout: float = 25.0) -> tuple[bytes, str]:
    """Baixa o arquivo oficial `SPRD{YYMMDD}.zip` da Pesquisa por Pregão da B3 (HTTPS)."""
    yymmdd = trade_date.strftime("%y%m%d")
    url = f"https://www.b3.com.br/pesquisapregao/download?filelist=SPRD{yymmdd}.zip"
    raw = _fetch_https_bytes(url, timeout=timeout)
    return raw, hashlib.sha256(raw).hexdigest()


def fetch_bcb_sgs_series(series_name: str, start_day: date, end_day: date, timeout: float = 20.0) -> tuple[list[dict[str, Any]], str]:
    """Baixa série pública oficial do Banco Central do Brasil (PTAX, CDI, SELIC)."""
    key = series_name.upper()
    if key not in BCB_PUBLIC_SERIES:
        raise ValueError(f"Série BCB não suportada: {series_name}")
    code = BCB_PUBLIC_SERIES[key]
    d0 = start_day.strftime("%d/%m/%Y")
    d1 = end_day.strftime("%d/%m/%Y")
    url = f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{code}/dados?formato=json&dataInicial={d0}&dataFinal={d1}"
    raw = _fetch_https_bytes(url, timeout=timeout)
    rows = parse_bcb_sgs_json(raw, key)
    return rows, hashlib.sha256(raw).hexdigest()


def compact_b3_public_to_parquet(
    store_root: Path,
    clean_derivative_rows: list[dict[str, Any]],
    bcb_rows: list[dict[str, Any]],
    *,
    session_audits: dict[str, dict[str, Any]],
    raw_hashes: dict[str, str],
    duckdb_memory_limit: str = "1GB",
) -> dict[str, Any]:
    """Grava derivativos B3 e macro BCB em Parquet particionado ZSTD (`memory_limit='1GB'`, `threads=2`)."""
    store_root.mkdir(parents=True, exist_ok=True)
    deriv_dir = store_root / "derivatives"
    macro_dir = store_root / "bcb_macro"
    deriv_dir.mkdir(parents=True, exist_ok=True)
    macro_dir.mkdir(parents=True, exist_ok=True)

    storage_format = "ndjson_fallback"
    deriv_partitions = 0
    macro_partitions = 0

    enriched_deriv = [
        {
            **r,
            "year": int(str(r["trade_date"])[:4]),
            "month": int(str(r["trade_date"])[5:7]),
        }
        for r in clean_derivative_rows
    ]
    enriched_macro = [
        {
            **r,
            "year": int(str(r["trade_date"])[:4]),
            "month": int(str(r["trade_date"])[5:7]),
        }
        for r in bcb_rows
    ]

    if duckdb_available():
        import duckdb  # type: ignore[import-not-found]

        con = duckdb.connect(":memory:")
        con.execute(f"SET memory_limit='{duckdb_memory_limit}';")
        con.execute("SET threads=2;")
        try:
            if enriched_deriv:
                tmp_d = store_root / "_staging_deriv.ndjson"
                with tmp_d.open("w", encoding="utf-8") as fh:
                    for row in enriched_deriv:
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                try:
                    con.execute(
                        f"""
                        COPY (
                          SELECT CAST(trade_date AS VARCHAR) AS trade_date, year, month,
                                 ticker, root_symbol, open_interest,
                                 open_price, low_price, high_price, vwap_price, close_price,
                                 settlement_price, prev_settlement_price, settlement_rate_pct,
                                 trades_qty, financial_volume_brl
                          FROM read_json_auto('{tmp_d.as_posix()}', dateformat='NONE', timestampformat='NONE')
                          ORDER BY trade_date ASC, ticker ASC
                        )
                        TO '{deriv_dir.as_posix()}'
                        (FORMAT PARQUET, COMPRESSION ZSTD, PARTITION_BY (year, month), OVERWRITE_OR_IGNORE TRUE)
                        """
                    )
                    deriv_partitions = len(list(deriv_dir.rglob("*.parquet")))
                finally:
                    tmp_d.unlink(missing_ok=True)

            if enriched_macro:
                tmp_m = store_root / "_staging_macro.ndjson"
                with tmp_m.open("w", encoding="utf-8") as fh:
                    for row in enriched_macro:
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                try:
                    con.execute(
                        f"""
                        COPY (
                          SELECT CAST(trade_date AS VARCHAR) AS trade_date, year, month, series, value
                          FROM read_json_auto('{tmp_m.as_posix()}', dateformat='NONE', timestampformat='NONE')
                          ORDER BY trade_date ASC, series ASC
                        )
                        TO '{macro_dir.as_posix()}'
                        (FORMAT PARQUET, COMPRESSION ZSTD, PARTITION_BY (year, month), OVERWRITE_OR_IGNORE TRUE)
                        """
                    )
                    macro_partitions = len(list(macro_dir.rglob("*.parquet")))
                finally:
                    tmp_m.unlink(missing_ok=True)
            storage_format = "parquet_zstd_duckdb"
        finally:
            con.close()
    else:
        if enriched_deriv:
            (deriv_dir / "derivatives.ndjson").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in enriched_deriv) + "\n",
                encoding="utf-8",
            )
        if enriched_macro:
            (macro_dir / "bcb_macro.ndjson").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in enriched_macro) + "\n",
                encoding="utf-8",
            )

    clean_days = sorted(d for d, a in session_audits.items() if a.get("clean"))
    blocked_days = {d: a.get("reasons", []) for d, a in sorted(session_audits.items()) if not a.get("clean")}

    canonical_digest_src = json.dumps(
        {
            "clean_days": clean_days,
            "raw_hashes": dict(sorted(raw_hashes.items())),
            "deriv_rows": len(enriched_deriv),
            "macro_rows": len(enriched_macro),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    dataset_sha256 = hashlib.sha256(canonical_digest_src).hexdigest()

    manifest = {
        "schema_version": 1,
        "seed": 42,
        "fail_closed": True,
        "orders_enabled": False,
        "source": "b3_public_pesquisa_pregao_sprd_and_bcb_sgs",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "storage_format": storage_format,
        "duckdb_memory_limit": duckdb_memory_limit,
        "duckdb_threads": 2,
        "dataset_sha256": dataset_sha256,
        "clean_sessions_count": len(clean_days),
        "blocked_sessions_count": len(blocked_days),
        "clean_sessions": clean_days,
        "blocked_sessions": blocked_days,
        "derivative_rows_count": len(enriched_deriv),
        "bcb_macro_rows_count": len(enriched_macro),
        "derivative_parquet_partitions": deriv_partitions,
        "bcb_macro_parquet_partitions": macro_partitions,
        "raw_payload_sha256": dict(sorted(raw_hashes.items())),
    }
    manifest_path = store_root / "b3_public_manifest_seed42.json"
    tmp_mf = manifest_path.with_name(f"{manifest_path.name}.tmp.{os.getpid()}")
    try:
        tmp_mf.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp_mf, manifest_path)
    finally:
        tmp_mf.unlink(missing_ok=True)
    return manifest


def query_b3_public_derivatives(
    store_root: Path,
    *,
    root_symbols: tuple[str, ...] | None = None,
    duckdb_memory_limit: str = "1GB",
) -> list[dict[str, Any]]:
    """Lê derivativos públicos B3 limpos a partir do Parquet particionado (`memory_limit='1GB'`)."""
    deriv_dir = store_root / "derivatives"
    if duckdb_available() and list(deriv_dir.rglob("*.parquet")):
        import duckdb  # type: ignore[import-not-found]

        con = duckdb.connect(":memory:")
        con.execute(f"SET memory_limit='{duckdb_memory_limit}';")
        con.execute("SET threads=2;")
        glob_expr = (deriv_dir / "**" / "*.parquet").as_posix()
        try:
            if root_symbols:
                clean_syms = [s.upper() for s in root_symbols if s.upper() in TARGET_ROOT_SYMBOLS]
                placeholders = ",".join("?" for _ in clean_syms)
                res = con.execute(
                    f"""
                    SELECT CAST(trade_date AS VARCHAR) AS trade_date, ticker, root_symbol,
                           open_interest, open_price, low_price, high_price, vwap_price,
                           close_price, settlement_price, prev_settlement_price,
                           settlement_rate_pct, trades_qty, financial_volume_brl
                    FROM read_parquet('{glob_expr}', hive_partitioning=true)
                    WHERE root_symbol IN ({placeholders})
                    ORDER BY trade_date ASC, ticker ASC
                    """,
                    clean_syms,
                )
            else:
                res = con.execute(
                    f"""
                    SELECT CAST(trade_date AS VARCHAR) AS trade_date, ticker, root_symbol,
                           open_interest, open_price, low_price, high_price, vwap_price,
                           close_price, settlement_price, prev_settlement_price,
                           settlement_rate_pct, trades_qty, financial_volume_brl
                    FROM read_parquet('{glob_expr}', hive_partitioning=true)
                    ORDER BY trade_date ASC, ticker ASC
                    """
                )
            cols = [d[0] for d in res.description]
            return [dict(zip(cols, tup)) for tup in res.fetchall()]
        finally:
            con.close()

    fb = deriv_dir / "derivatives.ndjson"
    if not fb.is_file():
        return []
    allowed = {s.upper() for s in root_symbols} if root_symbols else None
    out: list[dict[str, Any]] = []
    for line in fb.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if allowed is None or str(r.get("root_symbol", "")).upper() in allowed:
            out.append(r)
    return out


def query_bcb_public_macro(store_root: Path, *, duckdb_memory_limit: str = "1GB") -> list[dict[str, Any]]:
    """Lê séries macro públicas do BCB (PTAX, CDI, SELIC) do Parquet particionado."""
    macro_dir = store_root / "bcb_macro"
    if duckdb_available() and list(macro_dir.rglob("*.parquet")):
        import duckdb  # type: ignore[import-not-found]

        con = duckdb.connect(":memory:")
        con.execute(f"SET memory_limit='{duckdb_memory_limit}';")
        con.execute("SET threads=2;")
        glob_expr = (macro_dir / "**" / "*.parquet").as_posix()
        try:
            res = con.execute(
                f"""
                SELECT CAST(trade_date AS VARCHAR) AS trade_date, series, value
                FROM read_parquet('{glob_expr}', hive_partitioning=true)
                ORDER BY trade_date ASC, series ASC
                """
            )
            cols = [d[0] for d in res.description]
            return [dict(zip(cols, tup)) for tup in res.fetchall()]
        finally:
            con.close()
    fb = macro_dir / "bcb_macro.ndjson"
    if not fb.is_file():
        return []
    return [json.loads(line) for line in fb.read_text(encoding="utf-8").splitlines() if line.strip()]
