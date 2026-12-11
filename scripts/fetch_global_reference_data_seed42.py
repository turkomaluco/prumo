"""Coletor Imutável de Séries Globais de Referência (Custo Zero, Seção 3 do Manifesto).

Baixa séries históricas públicas gratuitas (Yahoo Finance v8 public chart API, HTTPS estrito,
sem credenciais e sem custo) alinhadas à janela real dos dados de WIN/WDO em `data/`:
- `ES=F` (E-mini S&P 500 Futures — 1h e 1d)
- `^GSPC` (S&P 500 Cash — 1h e 1d)
- `EWZ` (iShares MSCI Brazil ETF — 1h e 1d)
- `DX-Y.NYB` (DXY US Dollar Index — 1h e 1d)
- `BRL=X` (Spot USD/BRL — 1h e 1d)
- `^TNX` (US 10Y Treasury Yield — 1h e 1d)
- `^BVSP` (Ibovespa Spot — 1h e 1d)

Salva CSVs imutáveis em `data/global_ref/` com timestamps UTC e BRT explícitos, filtros de
qualidade OHLC, checksums `.sha256` individuais e manifesto `global_ref_manifest_seed42.json`.
Nunca habilita ordens reais (`orders_enabled = False`, `fail_closed = True`, `seed = 42`).
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

os.environ["PRUMO_SEED"] = "42"
os.environ["PYTHONHASHSEED"] = "42"
os.environ["PRUMO_FAIL_CLOSED"] = "true"
os.environ["PRUMO_ORDERS_ENABLED"] = "false"

SEED = 42
FAIL_CLOSED = True
ORDERS_ENABLED = False
BRT = timezone(timedelta(hours=-3))
REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "data" / "global_ref"

ALLOWED_HOSTS = {"query1.finance.yahoo.com", "query2.finance.yahoo.com"}

ASSETS: list[dict[str, str]] = [
    {"alias": "ES_F", "ticker": "ES=F", "description": "E-mini S&P 500 Futures (global equity risk)"},
    {"alias": "GSPC", "ticker": "^GSPC", "description": "S&P 500 Index"},
    {"alias": "EWZ", "ticker": "EWZ", "description": "iShares MSCI Brazil ETF (NYSE ADR/ETF anchor for WIN)"},
    {"alias": "DXY", "ticker": "DX-Y.NYB", "description": "US Dollar Index (global USD anchor for WDO)"},
    {"alias": "USDBRL", "ticker": "BRL=X", "description": "Spot USD/BRL FX"},
    {"alias": "TNX", "ticker": "^TNX", "description": "CBOE US 10Y Treasury Yield (global rates/carry)"},
    {"alias": "BVSP", "ticker": "^BVSP", "description": "Ibovespa Cash Index"},
]


def _validate_https_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"Esquema não permitido (somente HTTPS): {url}")
    if parsed.username or parsed.password:
        raise ValueError("Credenciais em URL são proibidas")
    if (parsed.hostname or "").lower() not in ALLOWED_HOSTS:
        raise ValueError(f"Host fora da allowlist pública: {parsed.hostname}")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fetch_yahoo_bars(ticker: str, interval: str, period1: int, period2: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    quoted = urllib.parse.quote(ticker, safe="")
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quoted}"
        f"?period1={period1}&period2={period2}&interval={interval}&includePrePost=true"
    )
    _validate_https_url(url)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "PrumoQuantResearch/1.0 (+manifesto-zero-cost)"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read()
        server_date = resp.headers.get("Date")
    payload = json.loads(raw.decode("utf-8"))
    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        raise RuntimeError(f"Sem dados retornados para {ticker} ({interval})")
    res = results[0]
    timestamps = res.get("timestamp") or []
    quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []

    dedup: dict[int, dict[str, Any]] = {}
    dropped = 0
    for idx, ts in enumerate(timestamps):
        if ts is None:
            dropped += 1
            continue
        o = opens[idx] if idx < len(opens) else None
        h = highs[idx] if idx < len(highs) else None
        l = lows[idx] if idx < len(lows) else None
        c = closes[idx] if idx < len(closes) else None
        v = volumes[idx] if idx < len(volumes) else 0
        if any(x is None for x in (o, h, l, c)):
            dropped += 1
            continue
        fo, fh, fl, fc = float(o), float(h), float(l), float(c)
        fv = float(v) if v is not None and math.isfinite(float(v)) and float(v) >= 0 else 0.0
        if not all(math.isfinite(x) and x > 0 for x in (fo, fh, fl, fc)):
            dropped += 1
            continue
        if fh < fl:
            dropped += 1
            continue
        dt_utc = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        dt_brt = dt_utc.astimezone(BRT)
        dedup[int(ts)] = {
            "epoch_utc": int(ts),
            "timestamp_utc": dt_utc.isoformat(),
            "timestamp_brt": dt_brt.isoformat(),
            "open": fo,
            "high": fh,
            "low": fl,
            "close": fc,
            "volume": fv,
        }

    ordered = [dedup[k] for k in sorted(dedup.keys())]
    meta = {
        "ticker": ticker,
        "interval": interval,
        "server_date": server_date,
        "raw_count": len(timestamps),
        "clean_count": len(ordered),
        "dropped_invalid": dropped,
        "first_brt": ordered[0]["timestamp_brt"] if ordered else None,
        "last_brt": ordered[-1]["timestamp_brt"] if ordered else None,
        "exchange_timezone": (res.get("meta") or {}).get("exchangeTimezoneName"),
        "currency": (res.get("meta") or {}).get("currency"),
    }
    return ordered, meta


def write_immutable_csv(path: Path, rows: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["epoch_utc", "timestamp_utc", "timestamp_brt", "open", "high", "low", "close", "volume"])
            for r in rows:
                writer.writerow([
                    r["epoch_utc"],
                    r["timestamp_utc"],
                    r["timestamp_brt"],
                    f"{r['open']:.6f}",
                    f"{r['high']:.6f}",
                    f"{r['low']:.6f}",
                    f"{r['close']:.6f}",
                    f"{r['volume']:.0f}",
                ])
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    digest = _sha256_bytes(path.read_bytes())
    path.with_suffix(".csv.sha256").write_text(f"{digest}  {path.name}\n", encoding="ascii")
    return digest


def main() -> None:
    if not FAIL_CLOSED or ORDERS_ENABLED:
        raise RuntimeError("Travas constitucionais invioláveis")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # Janela 2026-02-01 até 2026-12-11 UTC (cobre integralmente WINFUT/WDOFUT 2026-03-20..2026-12-04 com warm-up)
    p1 = int(datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc).timestamp())
    p2 = int(datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc).timestamp())

    entries: list[dict[str, Any]] = []
    for asset in ASSETS:
        for interval in ("1d", "60m"):
            try:
                rows, meta = fetch_yahoo_bars(asset["ticker"], interval, p1, p2)
                fname = f"{asset['alias']}_{interval}.csv"
                fpath = OUT_DIR / fname
                digest = write_immutable_csv(fpath, rows)
                entries.append({
                    "alias": asset["alias"],
                    "ticker": asset["ticker"],
                    "description": asset["description"],
                    "interval": interval,
                    "file": fname,
                    "sha256": digest,
                    "status": "ok" if rows else "empty",
                    **meta,
                })
                print(f"[OK] {fname}: {len(rows)} barras ({meta['first_brt']} -> {meta['last_brt']}) sha256={digest[:12]}")
            except Exception as exc:
                entries.append({
                    "alias": asset["alias"],
                    "ticker": asset["ticker"],
                    "description": asset["description"],
                    "interval": interval,
                    "status": "error",
                    "error": str(exc),
                })
                print(f"[WARN] {asset['alias']}_{interval}: {exc}")

    manifest = {
        "schema_version": 1,
        "seed": SEED,
        "fail_closed": FAIL_CLOSED,
        "orders_enabled": ORDERS_ENABLED,
        "source": "yahoo_finance_public_v8_zero_cost",
        "window_utc": ["2026-02-01T00:00:00+00:00", "2026-12-12T00:00:00+00:00"],
        "generated_at_brt": datetime.now(tz=BRT).isoformat(),
        "assets": entries,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    manifest_path = OUT_DIR / "global_ref_manifest_seed42.json"
    manifest_path.write_bytes(manifest_bytes)
    print(f"Manifesto gravado: {manifest_path} (sha256={_sha256_bytes(manifest_bytes)[:16]})")


if __name__ == "__main__":
    main()
