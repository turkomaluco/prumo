"""Diário imutável de Forward-Test, Reações Condicionais (5/15/60 min) e Backup Atômico.

Registra cada decisão ANTES do desfecho (evita viés retrospectivo) e permite estudar
como WIN/WDO reagem após eventos macro/notícias nos horizontes de 5, 15 e 60 minutos.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import statistics
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .intelligence_calendar import initialize_calendar_storage
from .storage import connect, data_dir

BRT = timezone(timedelta(hours=-3))


def _parse_dt_utc(raw: str) -> datetime | None:
    """Converte ISO-8601 com fuso horário para UTC; fail-closed (None) para timestamps naive ou inválidos."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(timezone.utc)

_schema_ready: set[str] = set()
_schema_lock = threading.Lock()


def initialize_journal_storage() -> None:
    key = str(data_dir())
    with _schema_lock:
        if key in _schema_ready:
            return
    initialize_calendar_storage()
    with connect() as db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS forward_journal (
            decision_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            symbol TEXT NOT NULL CHECK(symbol IN ('WIN','WDO')),
            side TEXT NOT NULL CHECK(side IN ('compra','venda','aguardar')),
            strategy_id TEXT NOT NULL,
            strategy_hash TEXT NOT NULL DEFAULT '',
            engine_version TEXT NOT NULL DEFAULT '0.8.0',
            entry_price_ref REAL,
            stop_price REAL,
            target_price REAL,
            expected_cost REAL NOT NULL DEFAULT 0.0,
            expected_slippage_pts REAL NOT NULL DEFAULT 0.0,
            regime_json TEXT NOT NULL DEFAULT '{}',
            calendar_context_json TEXT NOT NULL DEFAULT '{}',
            news_context_json TEXT NOT NULL DEFAULT '{}',
            decision TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','RESOLVED','CANCELLED')),
            resolved_at TEXT,
            realized_entry REAL,
            realized_exit REAL,
            realized_net_pnl REAL,
            outcome TEXT
          );
          CREATE INDEX IF NOT EXISTS idx_fj_created ON forward_journal(created_at);
          CREATE INDEX IF NOT EXISTS idx_fj_symbol_status ON forward_journal(symbol, status);
        """)
    with _schema_lock:
        _schema_ready.add(key)


def record_forward_decision(payload: dict[str, Any]) -> dict[str, Any]:
    """Registra decisão ANTES de o resultado existir. Campos originais nunca são alterados depois."""
    initialize_journal_storage()
    symbol = str(payload.get("symbol", "")).upper()
    side = str(payload.get("side", "aguardar")).lower()
    strategy_id = str(payload.get("strategy_id", "")).strip()
    decision = str(payload.get("decision", "AGUARDAR")).strip()
    if symbol not in {"WIN", "WDO"}:
        raise ValueError("symbol deve ser WIN ou WDO")
    if side not in {"compra", "venda", "aguardar"}:
        raise ValueError("side deve ser compra, venda ou aguardar")
    if not strategy_id:
        raise ValueError("strategy_id obrigatório")

    decision_id = str(payload.get("decision_id") or f"fj-{uuid.uuid4().hex[:16]}")
    now = datetime.now(timezone.utc).isoformat()

    def _opt_num(key: str) -> float | None:
        v = payload.get(key)
        if v is None:
            return None
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
            raise ValueError(f"{key} inválido")
        return float(v)

    entry_ref = _opt_num("entry_price_ref")
    stop_p = _opt_num("stop_price")
    target_p = _opt_num("target_price")
    exp_cost = _opt_num("expected_cost") or 0.0
    exp_slip = _opt_num("expected_slippage_pts") or 0.0

    row = (
        decision_id,
        now,
        symbol,
        side,
        strategy_id,
        str(payload.get("strategy_hash", "")),
        str(payload.get("engine_version", "0.8.0")),
        entry_ref,
        stop_p,
        target_p,
        exp_cost,
        exp_slip,
        json.dumps(payload.get("regime", {}), ensure_ascii=False),
        json.dumps(payload.get("calendar_context", {}), ensure_ascii=False),
        json.dumps(payload.get("news_context", {}), ensure_ascii=False),
        decision,
        str(payload.get("notes", ""))[:500],
    )
    with connect() as db:
        try:
            db.execute(
                """
                INSERT INTO forward_journal(
                  decision_id,created_at,symbol,side,strategy_id,strategy_hash,engine_version,
                  entry_price_ref,stop_price,target_price,expected_cost,expected_slippage_pts,
                  regime_json,calendar_context_json,news_context_json,decision,notes
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                row,
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"decision_id já registrado: {decision_id}") from exc
    return {"decision_id": decision_id, "created_at": now, "status": "PENDING", "orders_enabled": False}


def resolve_forward_decision(
    decision_id: str,
    realized_entry: float | None,
    realized_exit: float | None,
    realized_net_pnl: float | None,
    outcome: str,
    status: str = "RESOLVED",
) -> dict[str, Any]:
    """Anexa o resultado posterior sem alterar o registro original da decisão."""
    initialize_journal_storage()
    if status not in {"RESOLVED", "CANCELLED"}:
        raise ValueError("status deve ser RESOLVED ou CANCELLED")
    now = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        cur = db.execute("SELECT status FROM forward_journal WHERE decision_id=?", (decision_id,)).fetchone()
        if cur is None:
            raise KeyError("Decisão não encontrada no diário")
        if cur["status"] != "PENDING":
            raise RuntimeError("Decisão já foi resolvida anteriormente (diário imutável)")
        db.execute(
            """
            UPDATE forward_journal
            SET status=?, resolved_at=?, realized_entry=?, realized_exit=?, realized_net_pnl=?, outcome=?
            WHERE decision_id=?
            """,
            (status, now, realized_entry, realized_exit, realized_net_pnl, str(outcome)[:120], decision_id),
        )
    return {
        "decision_id": decision_id,
        "status": status,
        "resolved_at": now,
        "outcome": outcome,
        "orders_enabled": False,
    }


def list_forward_decisions(symbol: str | None = None, status: str | None = None, limit: int = 100) -> dict[str, Any]:
    initialize_journal_storage()
    clauses, args = [], []
    if symbol:
        clauses.append("symbol = ?")
        args.append(symbol.upper())
    if status:
        clauses.append("status = ?")
        args.append(status.upper())
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as db:
        rows = db.execute(
            f"SELECT * FROM forward_journal {where} ORDER BY created_at DESC LIMIT ?",
            (*args, max(1, min(int(limit), 500))),
        ).fetchall()
    items = [
        {
            "decision_id": r["decision_id"],
            "created_at": r["created_at"],
            "symbol": r["symbol"],
            "side": r["side"],
            "strategy_id": r["strategy_id"],
            "strategy_hash": r["strategy_hash"],
            "engine_version": r["engine_version"],
            "entry_price_ref": r["entry_price_ref"],
            "stop_price": r["stop_price"],
            "target_price": r["target_price"],
            "expected_cost": r["expected_cost"],
            "expected_slippage_pts": r["expected_slippage_pts"],
            "regime": json.loads(r["regime_json"]),
            "calendar_context": json.loads(r["calendar_context_json"]),
            "news_context": json.loads(r["news_context_json"]),
            "decision": r["decision"],
            "notes": r["notes"],
            "status": r["status"],
            "resolved_at": r["resolved_at"],
            "realized_entry": r["realized_entry"],
            "realized_exit": r["realized_exit"],
            "realized_net_pnl": r["realized_net_pnl"],
            "outcome": r["outcome"],
        }
        for r in rows
    ]
    return {"items": items, "count": len(items), "orders_enabled": False}


# ---------------------------------------------------------------------------
# Reações de mercado em 5, 15 e 60 minutos (WIN / WDO)
# ---------------------------------------------------------------------------
def record_market_reaction(payload: dict[str, Any]) -> dict[str, Any]:
    initialize_calendar_storage()
    event_uid = str(payload.get("event_uid", "")).strip()
    instrument = str(payload.get("instrument", "")).upper()
    horizon = payload.get("horizon_minutes")
    if not event_uid:
        raise ValueError("event_uid obrigatório")
    if instrument not in {"WIN", "WDO"}:
        raise ValueError("instrument deve ser WIN ou WDO")
    if horizon not in (5, 15, 60):
        raise ValueError("horizon_minutes deve ser 5, 15 ou 60")

    baseline_price = float(payload["baseline_price"])
    observed_price = float(payload["observed_price"])
    if baseline_price <= 0 or observed_price <= 0 or not (math.isfinite(baseline_price) and math.isfinite(observed_price)):
        raise ValueError("Preços inválidos")
    return_bps = ((observed_price - baseline_price) / baseline_price) * 10_000.0
    now = datetime.now(timezone.utc).isoformat()
    sched_str = str(payload.get("scheduled_at") or now)
    avail_str = str(payload.get("available_at") or payload.get("ingested_at") or sched_str)
    obs_str = str(payload.get("observed_at") or now)

    # Validação causal e fail-closed: exige timestamps ISO-8601 com fuso horário e observed_at >= available_at
    sched_dt = _parse_dt_utc(sched_str)
    avail_dt = _parse_dt_utc(avail_str)
    obs_dt = _parse_dt_utc(obs_str)
    if sched_dt is None or avail_dt is None or obs_dt is None:
        raise ValueError("scheduled_at, available_at e observed_at devem ser ISO-8601 com fuso horário")
    if obs_dt < avail_dt:
        raise ValueError("observed_at anterior ao timestamp real de disponibilidade (available_at): vazamento temporal bloqueado")

    with connect() as db:
        db.execute(
            """
            INSERT INTO intelligence_market_reactions(
              event_uid,instrument,horizon_minutes,scheduled_at,available_at,observed_at,
              baseline_price,observed_price,return_bps,baseline_volume,observed_volume,
              realized_volatility,data_source,quality_status,created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(event_uid,instrument,horizon_minutes) DO UPDATE SET
              scheduled_at=excluded.scheduled_at, available_at=excluded.available_at,
              observed_at=excluded.observed_at, baseline_price=excluded.baseline_price,
              observed_price=excluded.observed_price, return_bps=excluded.return_bps,
              baseline_volume=excluded.baseline_volume, observed_volume=excluded.observed_volume,
              realized_volatility=excluded.realized_volatility, data_source=excluded.data_source,
              quality_status=excluded.quality_status
            """,
            (
                event_uid,
                instrument,
                int(horizon),
                sched_str,
                avail_str,
                obs_str,
                baseline_price,
                observed_price,
                round(return_bps, 4),
                payload.get("baseline_volume"),
                payload.get("observed_volume"),
                payload.get("realized_volatility"),
                str(payload.get("data_source", "paper_replay")),
                str(payload.get("quality_status", "ok")),
                now,
            ),
        )
    return {
        "event_uid": event_uid,
        "instrument": instrument,
        "horizon_minutes": int(horizon),
        "scheduled_at": sched_str,
        "available_at": avail_str,
        "observed_at": obs_str,
        "return_bps": round(return_bps, 4),
        "recorded_at": now,
    }


def summarize_conditional_reactions(
    instrument: str,
    category: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Resume reações de 5/15/60 min, taxa de continuação vs. reversão e volatilidade (com corte causal `as_of`)."""
    initialize_calendar_storage()
    inst = instrument.upper()
    if inst not in {"WIN", "WDO"}:
        raise ValueError("instrument deve ser WIN ou WDO")
    as_of_dt = _parse_dt_utc(as_of) if as_of else None
    if as_of and as_of_dt is None:
        raise ValueError("as_of inválido (use ISO-8601 com fuso horário)")

    with connect() as db:
        if category:
            rows = db.execute(
                """
                SELECT r.* FROM intelligence_market_reactions r
                JOIN intelligence_events e ON e.external_id = r.event_uid
                WHERE r.instrument = ? AND e.category = ?
                """,
                (inst, category.upper()),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM intelligence_market_reactions WHERE instrument = ?",
                (inst,),
            ).fetchall()

    by_horizon: dict[int, list[float]] = {5: [], 15: [], 60: []}
    by_event: dict[str, dict[int, float]] = {}
    vols: list[float] = []
    for r in rows:
        if as_of_dt is not None:
            r_obs = _parse_dt_utc(str(r["observed_at"]))
            r_avail_raw = r["available_at"] if ("available_at" in r.keys() and r["available_at"]) else r["scheduled_at"]
            r_avail = _parse_dt_utc(str(r_avail_raw))
            if r_obs is None or r_avail is None or r_obs > as_of_dt or r_avail > as_of_dt:
                continue
        h = int(r["horizon_minutes"])
        ret = r["return_bps"]
        if ret is not None:
            by_horizon[h].append(float(ret))
            by_event.setdefault(r["event_uid"], {})[h] = float(ret)
        if r["realized_volatility"] is not None:
            vols.append(float(r["realized_volatility"]))

    def _stats(vals: list[float]) -> dict[str, Any]:
        if not vals:
            return {"count": 0, "mean_bps": None, "median_bps": None, "mean_abs_bps": None}
        return {
            "count": len(vals),
            "mean_bps": round(statistics.fmean(vals), 4),
            "median_bps": round(statistics.median(vals), 4),
            "mean_abs_bps": round(statistics.fmean(abs(v) for v in vals), 4),
        }

    def _continuation_rate(h_start: int, h_end: int) -> dict[str, Any]:
        pairs = [(d[h_start], d[h_end]) for d in by_event.values() if h_start in d and h_end in d and d[h_start] != 0]
        if not pairs:
            return {"sample_size": 0, "continuation_rate": None, "reversal_rate": None}
        cont = sum(1 for a, b in pairs if (a > 0 and b > 0) or (a < 0 and b < 0))
        rate = cont / len(pairs)
        return {
            "sample_size": len(pairs),
            "continuation_rate": round(rate, 4),
            "reversal_rate": round(1.0 - rate, 4),
        }

    return {
        "instrument": inst,
        "category": category.upper() if category else None,
        "horizons": {str(h): _stats(by_horizon[h]) for h in (5, 15, 60)},
        "continuation_5m_to_15m": _continuation_rate(5, 15),
        "continuation_5m_to_60m": _continuation_rate(5, 60),
        "mean_realized_volatility": round(statistics.fmean(vols), 6) if vols else None,
        "disclaimer": "Estudo estatístico condicional de contexto; não constitui sinal automático de operação.",
    }


def auto_resolve_from_bars(bars: list[dict[str, Any]], symbol: str) -> dict[str, Any]:
    """Resolve automaticamente decisões PENDING do forward_journal usando barras reais/replay.

    Compara timestamps em UTC real (nunca string lexicográfica entre BRT e UTC), aplica
    gap-through-stop conservador na abertura e desconta slippage esperado + custo operacional.
    """
    initialize_journal_storage()
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError("symbol deve ser WIN ou WDO")
    with connect() as db:
        pending = db.execute(
            "SELECT * FROM forward_journal WHERE symbol = ? AND status = 'PENDING' ORDER BY created_at ASC",
            (sym,),
        ).fetchall()
    resolved_count = 0
    details: list[dict[str, Any]] = []
    for row in pending:
        side = row["side"]
        if side == "aguardar":
            continue
        stop_p = row["stop_price"]
        target_p = row["target_price"]
        entry_ref = row["entry_price_ref"]
        if stop_p is None or target_p is None or entry_ref is None:
            continue
        created_utc = _parse_dt_utc(str(row["created_at"]))
        if created_utc is None:
            continue
        exp_slip = max(0.0, float(row["expected_slippage_pts"] or 0.0))
        direction = 1.0 if side == "compra" else -1.0
        eff_entry = float(entry_ref) + direction * exp_slip

        for b in bars:
            bar_utc = _parse_dt_utc(str(b.get("timestamp", "")))
            if bar_utc is None or bar_utc < created_utc:
                continue
            op = float(b.get("open", b["close"]))
            hi, lo = float(b["high"]), float(b["low"])
            hit_price: float | None = None
            outcome: str | None = None
            if side == "compra":
                if op <= float(stop_p):
                    hit_price, outcome = op, "stop_gap"
                elif lo <= float(stop_p):
                    hit_price, outcome = float(stop_p), "stop"
                elif hi >= float(target_p):
                    hit_price, outcome = float(target_p), "target"
            else:
                if op >= float(stop_p):
                    hit_price, outcome = op, "stop_gap"
                elif hi >= float(stop_p):
                    hit_price, outcome = float(stop_p), "stop"
                elif lo <= float(target_p):
                    hit_price, outcome = float(target_p), "target"
            if hit_price is not None and outcome is not None:
                eff_exit = hit_price - direction * exp_slip
                mult = 0.20 if sym == "WIN" else 10.0
                net_pnl = round((eff_exit - eff_entry) * direction * mult - float(row["expected_cost"]), 4)
                res = resolve_forward_decision(row["decision_id"], eff_entry, eff_exit, net_pnl, outcome)
                resolved_count += 1
                details.append(res)
                break
    return {
        "symbol": sym,
        "checked": len(pending),
        "resolved": resolved_count,
        "details": details,
        "orders_enabled": False,
    }


def capture_event_reactions_from_bars(
    event_uid: str,
    instrument: str,
    scheduled_at: str,
    bars: list[dict[str, Any]],
    data_source: str = "historical_bars",
    max_horizon_tolerance_minutes: int = 15,
    available_at: str | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Calcula e grava reações 5/15/60 min ancoradas no timestamp real de disponibilidade (`available_at`), sem vazamento futuro."""
    inst = instrument.upper()
    if inst not in {"WIN", "WDO"}:
        raise ValueError("instrument deve ser WIN ou WDO")
    if _parse_dt_utc(scheduled_at) is None:
        raise ValueError("scheduled_at deve ser ISO-8601 com fuso horário")
    sched_dt = datetime.fromisoformat(scheduled_at.strip().replace("Z", "+00:00"))
    if available_at:
        if _parse_dt_utc(available_at) is None:
            raise ValueError("available_at deve ser ISO-8601 com fuso horário")
        avail_dt = datetime.fromisoformat(available_at.strip().replace("Z", "+00:00"))
        anchor_dt = avail_dt if avail_dt >= sched_dt else sched_dt
    else:
        anchor_dt = sched_dt

    as_of_dt: datetime | None = None
    if as_of:
        as_of_dt = _parse_dt_utc(as_of)
        if as_of_dt is None:
            raise ValueError("as_of deve ser ISO-8601 com fuso horário")
        if anchor_dt > as_of_dt:
            return {
                "event_uid": event_uid,
                "instrument": inst,
                "recorded": 0,
                "reason": "event_not_yet_available",
                "available_at": anchor_dt.isoformat(),
                "as_of": as_of_dt.isoformat(),
                "orders_enabled": False,
            }

    anchor_brt_day = anchor_dt.astimezone(BRT).date()

    parsed: list[tuple[datetime, dict[str, Any]]] = []
    for b in bars:
        ts = b.get("timestamp")
        if not ts:
            continue
        dt = _parse_dt_utc(str(ts))
        if dt is None:
            continue
        if as_of_dt is not None and dt > as_of_dt:
            continue
        parsed.append((dt, b))
    parsed.sort(key=lambda x: x[0])

    baseline_bar = next(
        (b for dt, b in reversed(parsed) if dt <= anchor_dt and dt.astimezone(BRT).date() == anchor_brt_day),
        None,
    )
    if baseline_bar is None:
        return {"event_uid": event_uid, "instrument": inst, "recorded": 0, "reason": "no_baseline_bar", "orders_enabled": False}
    base_price = float(baseline_bar["close"])
    recorded: list[dict[str, Any]] = []
    tol_sec = max(60, int(max_horizon_tolerance_minutes) * 60)
    for horizon in (5, 15, 60):
        target_ts = anchor_dt.timestamp() + horizon * 60
        obs = next(
            (
                (dt, b)
                for dt, b in parsed
                if dt.astimezone(BRT).date() == anchor_brt_day and target_ts <= dt.timestamp() <= target_ts + tol_sec
            ),
            None,
        )
        if obs is None:
            continue
        obs_dt, obs_bar = obs
        obs_price = float(obs_bar["close"])
        hi, lo = float(obs_bar["high"]), float(obs_bar["low"])
        r_vol = round((hi - lo) / max(1e-9, obs_price), 6)
        recorded.append(
            record_market_reaction({
                "event_uid": event_uid,
                "instrument": inst,
                "horizon_minutes": horizon,
                "scheduled_at": sched_dt.isoformat(),
                "available_at": anchor_dt.isoformat(),
                "observed_at": obs_dt.isoformat(),
                "baseline_price": base_price,
                "observed_price": obs_price,
                "realized_volatility": r_vol,
                "data_source": data_source,
                "quality_status": "ok",
            })
        )
    return {
        "event_uid": event_uid,
        "instrument": inst,
        "available_at": anchor_dt.isoformat(),
        "recorded": len(recorded),
        "horizons": recorded,
        "orders_enabled": False,
    }


_LAST_BACKUP_MONO: float | None = None


def backup_database(destination_dir: Path | None = None, min_interval_sec: float = 0.0) -> dict[str, Any]:
    """Cria backup consistente e atômico (tmp + os.replace + SHA-256) do banco SQLite em disco."""
    global _LAST_BACKUP_MONO
    if min_interval_sec > 0.0 and _LAST_BACKUP_MONO is not None:
        if time.monotonic() - _LAST_BACKUP_MONO < min_interval_sec:
            return {"ok": True, "skipped": True, "reason": "min_interval_not_elapsed", "orders_enabled": False}
    target_dir = destination_dir or (data_dir() / "backups")
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = target_dir / f"prumo-backup-{stamp}.sqlite3"
    tmp_dest = dest.with_suffix(".sqlite3.tmp")
    with connect() as src:
        dst = sqlite3.connect(tmp_dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
    os.replace(tmp_dest, dest)
    h = hashlib.sha256()
    with dest.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    digest = h.hexdigest()
    dest.with_suffix(".sqlite3.sha256").write_text(f"{digest}  {dest.name}\n", encoding="ascii")
    _LAST_BACKUP_MONO = time.monotonic()
    return {
        "ok": True,
        "path": str(dest),
        "size_bytes": dest.stat().st_size,
        "sha256": digest,
        "created_at": stamp,
        "skipped": False,
        "orders_enabled": False,
    }
