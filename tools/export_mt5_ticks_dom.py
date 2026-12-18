"""Coletor Somente Leitura de Ticks e Livro L2 (DOM) no MetaTrader 5 (Rico-PRD).

Destinado ao ambiente `.venv-mt5` (Python 3.11 + MetaTrader5 + pandas/pyarrow).
Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1:
- 100% SOMENTE LEITURA: utiliza exclusivamente chamadas de leitura de dados de mercado
  (`initialize`, `terminal_info`, `account_info`, `symbol_select`, `copy_ticks_from`,
  `copy_ticks_range`, `market_book_add`, `market_book_get`, `market_book_release`, `shutdown`).
  ZERO funções de envio, modificação ou cancelamento de ordens.
- Fail-closed: se ticks ou livro L2/DOM não estiverem disponíveis ou vierem vazios,
  registra bloqueio explícito no manifesto e nunca grava Parquet sintético/vazio.
- Otimizado para Celeron 6305 e 8 GB RAM: limites rígidos de ticks por símbolo (`max_ticks`)
  e snapshots DOM (`dom_snapshots`), salvando em Parquet ZSTD sob `data/mt5_raw/ticks_dom/`.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_SYMBOLS: tuple[str, ...] = ("WINZ26", "WING27", "WIN$N", "WDOF27", "WDO$N")
DEFAULT_OUT_DIR = Path("C:/Projetos/prumo/data/mt5_raw/ticks_dom")
HARD_MAX_TICKS_CAP = 200_000
HARD_MAX_DOM_SNAPSHOTS = 120


def _capture_ticks_for_symbol(
    mt5: Any,
    symbol: str,
    *,
    tick_mode: str,
    lookback_minutes: int,
    max_ticks: int,
    broker_ref: datetime,
) -> tuple[Any, dict[str, Any]]:
    """Coleta ticks somente leitura via `copy_ticks_range` ou `copy_ticks_from` (relógio BRT Rico-PRD)."""
    flags = getattr(mt5, "COPY_TICKS_ALL", 0)
    capped = max(1, min(int(max_ticks), HARD_MAX_TICKS_CAP))
    t_to = broker_ref
    t_from = t_to - timedelta(minutes=max(1, int(lookback_minutes)))

    if tick_mode == "from":
        raw = mt5.copy_ticks_from(symbol, t_from, capped, flags)
        method_used = "copy_ticks_from"
    else:
        raw = mt5.copy_ticks_range(symbol, t_from, t_to, flags)
        method_used = "copy_ticks_range"
        if raw is None or len(raw) == 0:
            raw = mt5.copy_ticks_from(symbol, t_from, capped, flags)
            method_used = "copy_ticks_from_fallback"

    if raw is None or len(raw) == 0:
        return None, {
            "available": False,
            "method": method_used,
            "ticks_count": 0,
            "decision": "BLOQUEADO",
            "reason": f"ticks_indisponiveis_ou_vazios(err={mt5.last_error()})",
        }

    if len(raw) > capped:
        raw = raw[-capped:]

    return raw, {
        "available": True,
        "method": method_used,
        "ticks_count": int(len(raw)),
        "broker_clock_mode": "MT5_BROKER_BRT",
        "decision": "AGUARDAR",
        "reason": "ok",
    }


def _capture_dom_for_symbol(
    mt5: Any,
    symbol: str,
    *,
    snapshots: int,
    interval_ms: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Coleta snapshots do livro de ofertas L2 (DOM) com warmup pós-subscribe e `market_book_release` em `finally`."""
    n_snaps = max(1, min(int(snapshots), HARD_MAX_DOM_SNAPSHOTS))
    sleep_s = max(0.0, float(interval_ms) / 1000.0)
    added = bool(mt5.market_book_add(symbol))
    if not added:
        return [], {
            "available": False,
            "book_subscribed": False,
            "snapshots_requested": n_snaps,
            "snapshots_non_empty": 0,
            "rows_count": 0,
            "decision": "BLOQUEADO",
            "reason": f"market_book_add_falhou(err={mt5.last_error()})",
        }

    rows: list[dict[str, Any]] = []
    non_empty_snaps = 0
    try:
        # Warmup curto após market_book_add para o servidor Rico-PRD popular os 10 níveis antes do snapshot 1
        if sleep_s > 0.0:
            time.sleep(min(0.4, max(0.25, sleep_s)))
        for snap_idx in range(1, n_snaps + 1):
            entries = mt5.market_book_get(symbol)
            captured_iso = datetime.now(timezone.utc).isoformat()
            if entries:
                bids: list[tuple[float, float, float]] = []
                asks: list[tuple[float, float, float]] = []
                for e in entries:
                    etype = int(getattr(e, "type", e.get("type", 0)) if isinstance(e, dict) else getattr(e, "type", 0))
                    px = float(e["price"] if isinstance(e, dict) else getattr(e, "price", 0.0))
                    vol = float(e["volume"] if isinstance(e, dict) else getattr(e, "volume", 0.0))
                    vol_real = float(
                        e.get("volume_real", vol) if isinstance(e, dict) else getattr(e, "volume_real", vol)
                    )
                    if px <= 0.0 or (vol <= 0.0 and vol_real <= 0.0):
                        continue
                    # MT5: BOOK_TYPE_SELL = 1 (ASK), BOOK_TYPE_BUY = 2 (BID)
                    if etype == 2:
                        bids.append((px, vol, vol_real))
                    elif etype == 1:
                        asks.append((px, vol, vol_real))

                bids.sort(key=lambda x: x[0], reverse=True)
                asks.sort(key=lambda x: x[0])
                if bids or asks:
                    non_empty_snaps += 1
                    for lvl, (px, vol, vol_real) in enumerate(bids[:10], start=1):
                        rows.append({
                            "snapshot_id": snap_idx,
                            "captured_at_utc": captured_iso,
                            "mt5_symbol": symbol,
                            "side": "BID",
                            "level": lvl,
                            "price": px,
                            "volume": vol,
                            "volume_real": vol_real,
                        })
                    for lvl, (px, vol, vol_real) in enumerate(asks[:10], start=1):
                        rows.append({
                            "snapshot_id": snap_idx,
                            "captured_at_utc": captured_iso,
                            "mt5_symbol": symbol,
                            "side": "ASK",
                            "level": lvl,
                            "price": px,
                            "volume": vol,
                            "volume_real": vol_real,
                        })
            if snap_idx < n_snaps and sleep_s > 0.0:
                time.sleep(sleep_s)
    finally:
        try:
            mt5.market_book_release(symbol)
        except Exception:
            pass

    if not rows or non_empty_snaps == 0:
        return [], {
            "available": False,
            "book_subscribed": True,
            "snapshots_requested": n_snaps,
            "snapshots_non_empty": 0,
            "rows_count": 0,
            "decision": "BLOQUEADO",
            "reason": "market_book_get_vazio_ou_fora_de_pregao",
        }

    return rows, {
        "available": True,
        "book_subscribed": True,
        "snapshots_requested": n_snaps,
        "snapshots_non_empty": non_empty_snaps,
        "rows_count": len(rows),
        "decision": "AGUARDAR",
        "reason": "ok",
    }


def _to_records(raw_ticks: Any) -> list[dict[str, Any]]:
    """Converte numpy structured array / lista de dicts em lista de dicts com colunas compactas."""
    keep_cols = ("time", "time_msc", "bid", "ask", "last", "volume", "volume_real", "flags")
    out: list[dict[str, Any]] = []
    for item in raw_ticks:
        if isinstance(item, dict):
            rec = {k: item[k] for k in keep_cols if k in item}
        else:
            names = getattr(getattr(item, "dtype", None), "names", None) or ()
            if names:
                rec = {k: item[k].item() if hasattr(item[k], "item") else item[k] for k in keep_cols if k in names}
            else:
                rec = {k: getattr(item, k) for k in keep_cols if hasattr(item, k)}
        if rec:
            out.append(rec)
    return out


def _read_parquet_dicts(path: Path) -> list[dict[str, Any]]:
    try:
        import pandas as pd  # type: ignore[import-not-found]
        return pd.read_parquet(path).to_dict(orient="records")
    except ImportError:
        import duckdb
        con = duckdb.connect(":memory:")
        try:
            con.execute("SET memory_limit='256MB'")
            con.execute("SET threads=1")
            p_esc = path.as_posix().replace("'", "''")
            rel = con.execute(f"SELECT * FROM read_parquet('{p_esc}')")
            cols = [d[0] for d in rel.description]
            return [dict(zip(cols, row)) for row in rel.fetchall()]
        finally:
            con.close()


def _write_parquet_dicts(rows: list[dict[str, Any]], target_file: Path) -> float:
    target_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        import pandas as pd  # type: ignore[import-not-found]
        pd.DataFrame(rows).to_parquet(target_file, index=False, compression="zstd")
    except ImportError:
        import duckdb
        con = duckdb.connect(":memory:")
        try:
            con.execute("SET memory_limit='256MB'")
            con.execute("SET threads=1")
            cols = list(rows[0].keys())
            col_defs = []
            for c in cols:
                sample = next((r[c] for r in rows if r.get(c) is not None), 0)
                if isinstance(sample, bool):
                    ctype = "BOOLEAN"
                elif isinstance(sample, int):
                    ctype = "BIGINT"
                elif isinstance(sample, float):
                    ctype = "DOUBLE"
                else:
                    ctype = "VARCHAR"
                col_defs.append(f'"{c}" {ctype}')
            con.execute(f"CREATE TABLE stage ({', '.join(col_defs)})")
            placeholders = ", ".join(["?"] * len(cols))
            con.executemany(
                f"INSERT INTO stage VALUES ({placeholders})",
                [tuple(r.get(c) for c in cols) for r in rows],
            )
            p_esc = target_file.as_posix().replace("'", "''")
            con.execute(f"COPY stage TO '{p_esc}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        finally:
            con.close()
    return round(target_file.stat().st_size / 1024.0, 2)


def _merge_and_write_ticks_parquet(new_rows: list[dict[str, Any]], target_file: Path, max_ticks: int) -> tuple[int, float]:
    """Mescla incrementalmente ticks com deduplicação determinística e teto de RAM."""
    combined = (_read_parquet_dicts(target_file) if target_file.is_file() else []) + list(new_rows)
    dedup_keys = ("time_msc", "time", "bid", "ask", "last", "volume_real", "flags")
    seen: set[tuple[Any, ...]] = set()
    unique: list[dict[str, Any]] = []
    for r in combined:
        k = tuple(r.get(c) for c in dedup_keys if c in r)
        if k in seen:
            continue
        seen.add(k)
        unique.append(r)
    unique.sort(key=lambda r: (r.get("time_msc") or 0, r.get("time") or 0))
    capped = max(1, min(int(max_ticks), HARD_MAX_TICKS_CAP))
    if len(unique) > capped:
        unique = unique[-capped:]
    size_kb = _write_parquet_dicts(unique, target_file)
    return len(unique), size_kb


def _append_and_write_dom_parquet(new_rows: list[dict[str, Any]], target_file: Path) -> tuple[int, int, float]:
    """Anexa snapshots DOM com `snapshot_id` estritamente crescente sem sobrescrever sessões anteriores."""
    prev_rows = _read_parquet_dicts(target_file) if target_file.is_file() else []
    max_sid = max((int(r.get("snapshot_id", 0)) for r in prev_rows), default=0)
    shifted_rows = [{**r, "snapshot_id": int(r["snapshot_id"]) + max_sid} for r in new_rows]
    combined = prev_rows + shifted_rows

    unique_sids = sorted({int(r["snapshot_id"]) for r in combined})
    if len(unique_sids) > HARD_MAX_DOM_SNAPSHOTS:
        keep_sids = set(unique_sids[-HARD_MAX_DOM_SNAPSHOTS:])
        combined = [r for r in combined if int(r["snapshot_id"]) in keep_sids]
        unique_sids = sorted(keep_sids)

    size_kb = _write_parquet_dicts(combined, target_file)
    return len(combined), len(unique_sids), size_kb


def export_mt5_ticks_and_dom(
    *,
    symbols: tuple[str, ...] = DEFAULT_SYMBOLS,
    out_dir: Path = DEFAULT_OUT_DIR,
    tick_mode: str = "range",
    lookback_minutes: int = 60,
    max_ticks: int = 50_000,
    dom_snapshots: int = 5,
    dom_interval_ms: int = 200,
    incremental: bool = False,
    session_date: str | None = None,
    enforce_liquid_window: bool = False,
    now_brt_override: datetime | None = None,
    mt5_module: Any | None = None,
) -> dict[str, Any]:
    """Executa coleta somente leitura de ticks + DOM e grava Parquets compactos ZSTD com fail-closed.

    Quando `incremental=True`, grava em partição diária `sessions/date=YYYY-MM-DD/` mesclando
    ticks (deduplicados) e anexando snapshots DOM com `snapshot_id` monotônico sem sobrescrever
    coletas anteriores do mesmo pregão.
    Quando `enforce_liquid_window=True`, bloqueia coleta de DOM fora da janela líquida `09:15-16:45` BRT.
    """
    mt5 = mt5_module
    if mt5 is None:
        import MetaTrader5 as mt5_pkg  # type: ignore[import-not-found]
        mt5 = mt5_pkg

    if not mt5.initialize():
        raise RuntimeError(f"Erro MT5 initialize() (fail-closed): {mt5.last_error()}")

    brt_tz = timezone(timedelta(hours=-3))
    brt_now = now_brt_override.astimezone(brt_tz) if now_brt_override is not None else datetime.now(brt_tz)
    eff_session_date = (session_date or brt_now.date().isoformat()).strip()
    in_liquid_window = "09:15" <= brt_now.strftime("%H:%M") <= "16:45"

    out_path = Path(out_dir)
    target_dir = (out_path / "sessions" / f"date={eff_session_date}") if incremental else out_path
    target_dir.mkdir(parents=True, exist_ok=True)
    report_symbols: dict[str, Any] = {}

    try:
        ai = mt5.account_info()
        server_name = getattr(ai, "server", "unknown") if ai is not None else "unknown"
        # MT5 B3 (Rico-PRD) espera janelas de copy_ticks_* ancoradas no relógio local BRT empacotado como UTC
        broker_ref = brt_now.replace(tzinfo=timezone.utc)

        for sym in symbols:
            mt5.symbol_select(sym, True)
        if dom_interval_ms > 0:
            time.sleep(0.5)

        for sym in symbols:
            sym_u = str(sym).strip().upper()
            sel = bool(mt5.symbol_select(sym_u, True))
            if not sel:
                report_symbols[sym_u] = {
                    "selected": False,
                    "ticks": {"available": False, "decision": "BLOQUEADO", "reason": "symbol_select_false"},
                    "dom": {"available": False, "decision": "BLOQUEADO", "reason": "symbol_select_false"},
                    "wdo_cost_blocked": sym_u.startswith("WDO"),
                }
                continue

            raw_ticks, ticks_meta = _capture_ticks_for_symbol(
                mt5,
                sym_u,
                tick_mode=tick_mode,
                lookback_minutes=lookback_minutes,
                max_ticks=max_ticks,
                broker_ref=broker_ref,
            )
            if raw_ticks is not None and len(raw_ticks) > 0:
                tick_records = _to_records(raw_ticks)
                t_file = target_dir / f"{sym_u}_ticks.parquet"
                if incremental:
                    total_rows, size_kb = _merge_and_write_ticks_parquet(tick_records, t_file, max_ticks=max_ticks)
                    ticks_meta["total_session_ticks_after_merge"] = total_rows
                    ticks_meta["size_kb"] = size_kb
                else:
                    tick_records.sort(key=lambda r: (r.get("time_msc") or 0, r.get("time") or 0))
                    ticks_meta["size_kb"] = _write_parquet_dicts(tick_records, t_file)
                ticks_meta["file"] = str(t_file.relative_to(out_path)).replace("\\", "/")

            if enforce_liquid_window and not in_liquid_window:
                dom_rows = []
                dom_meta = {
                    "available": False,
                    "book_subscribed": False,
                    "snapshots_requested": dom_snapshots,
                    "snapshots_non_empty": 0,
                    "rows_count": 0,
                    "decision": "AGUARDAR",
                    "reason": f"outside_liquid_window_0915_1645_brt({brt_now.strftime('%H:%M')})",
                }
            else:
                dom_rows, dom_meta = _capture_dom_for_symbol(
                    mt5,
                    sym_u,
                    snapshots=dom_snapshots,
                    interval_ms=dom_interval_ms,
                )
            if dom_rows:
                d_file = target_dir / f"{sym_u}_dom.parquet"
                if incremental:
                    total_dom_rows, total_dom_snaps, size_kb = _append_and_write_dom_parquet(dom_rows, d_file)
                    dom_meta["total_session_rows_after_append"] = total_dom_rows
                    dom_meta["total_session_snapshots_after_append"] = total_dom_snaps
                    dom_meta["size_kb"] = size_kb
                else:
                    dom_meta["size_kb"] = _write_parquet_dicts(dom_rows, d_file)
                dom_meta["file"] = str(d_file.relative_to(out_path)).replace("\\", "/")

            report_symbols[sym_u] = {
                "selected": True,
                "ticks": ticks_meta,
                "dom": dom_meta,
                "wdo_cost_blocked": sym_u.startswith("WDO"),
            }
    finally:
        try:
            mt5.shutdown()
        except Exception:
            pass

    any_ticks = any(v["ticks"]["available"] for v in report_symbols.values())
    any_dom = any(v["dom"]["available"] for v in report_symbols.values())
    manifest = {
        "schema": "prumo-mt5-ticks-dom-capture-v3.1",
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "captured_at_brt": brt_now.isoformat(),
        "session_date": eff_session_date,
        "incremental": bool(incremental),
        "enforce_liquid_window": bool(enforce_liquid_window),
        "in_liquid_window_0915_1645_brt": in_liquid_window,
        "server": server_name,
        "out_dir": str(out_path),
        "target_dir": str(target_dir),
        "any_ticks_captured": any_ticks,
        "any_dom_captured": any_dom,
        "symbols": report_symbols,
        "read_only": True,
        "fail_closed": True,
        "orders_enabled": False,
        "entry_permitted": False,
        "wdo_costs_validated": False,
        "decision": "AGUARDAR" if (any_ticks or any_dom) else "BLOQUEADO",
    }
    (target_dir / "capture_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if target_dir != out_path:
        (out_path / "capture_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Coletor Somente Leitura MT5 Rico-PRD (Ticks + L2 DOM)")
    parser.add_argument("--symbols", nargs="+", default=list(DEFAULT_SYMBOLS))
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--tick-mode", choices=("range", "from"), default="range")
    parser.add_argument("--lookback-minutes", type=int, default=60)
    parser.add_argument("--max-ticks", type=int, default=50_000)
    parser.add_argument("--dom-snapshots", type=int, default=5)
    parser.add_argument("--dom-interval-ms", type=int, default=200)
    parser.add_argument("--incremental", action="store_true", help="Grava e mescla em partição diária sessions/date=YYYY-MM-DD/")
    parser.add_argument("--session-date", type=str, default=None, help="Sobrescreve YYYY-MM-DD da partição diária")
    parser.add_argument("--enforce-liquid-window", action="store_true", help="Coleta DOM somente entre 09:15 e 16:45 BRT")
    args = parser.parse_args()

    res = export_mt5_ticks_and_dom(
        symbols=tuple(args.symbols),
        out_dir=args.out_dir,
        tick_mode=args.tick_mode,
        lookback_minutes=args.lookback_minutes,
        max_ticks=args.max_ticks,
        dom_snapshots=args.dom_snapshots,
        dom_interval_ms=args.dom_interval_ms,
        incremental=bool(args.incremental),
        session_date=args.session_date,
        enforce_liquid_window=bool(args.enforce_liquid_window),
    )
    print(json.dumps({
        "server": res["server"],
        "any_ticks_captured": res["any_ticks_captured"],
        "any_dom_captured": res["any_dom_captured"],
        "decision": res["decision"],
        "orders_enabled": res["orders_enabled"],
        "symbols": {
            k: {
                "ticks": v["ticks"]["ticks_count"] if v["ticks"].get("available") else v["ticks"]["reason"],
                "dom": v["dom"]["snapshots_non_empty"] if v["dom"].get("available") else v["dom"]["reason"],
            }
            for k, v in res["symbols"].items()
        },
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
