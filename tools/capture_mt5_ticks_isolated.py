"""Coletor Isolado Somente-Leitura de Ticks MT5 com Bid/Ask/Last/Volume/Flags (BBO/L1).

Ferramenta isolada em `tools/capture_mt5_ticks_isolated.py` destinada EXCLUSIVAMENTE à futura
captura prospectiva limpa de ticks L1 (com Bid e Ask preenchidos) para pesquisa de microestrutura.

Regras constitucionais e de segurança invioláveis:
- ZERO roteamento de ordens (nunca importa/chama `order_send`, `order_check` ou similares).
- Lazy-import de `MetaTrader5` apenas fora de `--dry-run` (permite testes 100% offline/sandbox).
- Travas permanentes: PRUMO_SEED=42, FAIL_CLOSED=True, ORDERS_ENABLED=False, entry_permitted=False,
  operational_decision="AGUARDAR".
- Bloqueio fail-closed contra datas no Holdout/Embargo (incluindo 2026-11-19..2026-12-16 e
  2026-01-07..2026-03-13) e contra datas retroativas (< data de referência atual em America/Sao_Paulo).
- Detecção explícita de ausência de Bid/Ask (trade-only FLAGS=56 sem BBO): falha fechado quando
  `require_bbo=True` (padrão), impedindo contaminar a base L1 com arquivos sem spread.
- Escrita Parquet ZSTD particionada por pregão (`date=YYYY-MM-DD/data.parquet`), escrita atômica
  (`.tmp` -> `os.replace` com limpeza determinística em erro) e manifesto SHA-256.
- Orçamento Intel Celeron 6305 / 8 GB RAM: lotes pequenos (`batch_size <= 50_000`), controle ativo
  de RSS via `hardware_budget.enforce_memory_budget()` (< 2.560 MB).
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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import hardware_budget, holdout_guard, safety  # noqa: E402

BRT = timezone(timedelta(hours=-3))
PRUMO_SEED = 42
DEFAULT_BATCH_SIZE = 25_000
MAX_SAFE_BATCH_SIZE = 50_000

# Faixa congelada explícita de Embargo + Holdout expanded_m1_win (além da verificação em holdout_policy.yaml)
FROZEN_BLOCKED_RANGE_START = date(2026, 11, 19)
FROZEN_BLOCKED_RANGE_END = date(2026, 12, 16)

TICK_CAPTURE_SCHEMA = pa.schema([
    ("raw_row_seq", pa.int64()),
    ("timestamp_utc", pa.string()),
    ("timestamp_brt", pa.string()),
    ("session_date_brt", pa.string()),
    ("session_phase", pa.string()),
    ("is_auction", pa.bool_()),
    ("symbol", pa.string()),
    ("bid", pa.float64()),
    ("ask", pa.float64()),
    ("last", pa.float64()),
    ("volume", pa.float64()),
    ("flags", pa.int64()),
    ("has_bbo", pa.bool_()),
    ("spread_pts", pa.float64()),
    ("duplicate_class", pa.string()),
])

EPOCH_MODE_MT5_BROKER_BRT = "MT5_BROKER_BRT_PACKED_AS_UTC"
EPOCH_MODE_TRUE_UTC = "TRUE_UTC_EPOCH"

TICK_FLAG_BID = 0x02
TICK_FLAG_ASK = 0x04
TICK_FLAG_MT5_EXT_1024 = 0x0400
KNOWN_CORE_FLAGS_MASK = 0x7E
KNOWN_ALLOWED_FLAGS_MASK = KNOWN_CORE_FLAGS_MASK | TICK_FLAG_MT5_EXT_1024

SESSION_PHASE_OPENING_CALL = "OPENING_CALL_AUCTION"
SESSION_PHASE_SESSION_RESET = "SESSION_RESET_EXCLUDED"


def classify_session_phase_brt(
    hhmmss: str,
    *,
    bid: float | None = None,
    ask: float | None = None,
    last: float | None = None,
    volume: float | None = None,
    flags: int | None = None,
    raw_zero_reset_prices: bool = False,
) -> tuple[str, bool]:
    """Rotula fase do pregão B3 WIN (`PRE_OPEN`, `OPENING_CALL_AUCTION`, `CONTINUOUS`, `CLOSING_CALL_AUCTION`, `POST_CLOSE`, `SESSION_RESET_EXCLUDED`)."""
    t = str(hhmmss or "")[:8]
    if t < "09:00:00":
        phase, is_auction = ("PRE_OPEN", t >= "08:55:00")
    elif t < "18:25:00":
        phase, is_auction = ("CONTINUOUS", False)
    elif t <= "18:32:00":
        phase, is_auction = ("CLOSING_CALL_AUCTION", True)
    else:
        phase, is_auction = ("POST_CLOSE", False)

    # Borda F8: reset zerado MT5 (0/0/0/0.0/0) estritamente em PRE_OPEN ou POST_CLOSE
    if (
        phase in {"PRE_OPEN", "POST_CLOSE"}
        and flags == 0
        and bid in (None, 0.0)
        and ask in (None, 0.0)
        and last in (None, 0.0)
        and (raw_zero_reset_prices or bid == 0.0 or ask == 0.0 or last == 0.0)
        and volume in (None, 0.0)
    ):
        return (SESSION_PHASE_SESSION_RESET, False)

    # Borda F8: extensão de leilão de abertura B3 (09:00:00..09:05:00 BRT) com flag=6/1030 cruzado sem trade/vol
    if (
        phase == "CONTINUOUS"
        and "09:00:00" <= t <= "09:05:00"
        and flags is not None
        and (flags & ~KNOWN_ALLOWED_FLAGS_MASK) == 0
        and (flags & KNOWN_CORE_FLAGS_MASK) == (TICK_FLAG_BID | TICK_FLAG_ASK)
        and bid is not None
        and ask is not None
        and bid > 0.0
        and ask > 0.0
        and bid > ask
        and last is None
        and (volume is None or volume == 0.0)
    ):
        return (SESSION_PHASE_OPENING_CALL, True)

    return (phase, is_auction)


def validate_capture_clock_config(*, clock_tz: str, epoch_mode: str) -> tuple[str, str]:
    """Valida combinação explícita (`clock_tz`, `epoch_mode`) em fail-closed contra duplo offset UTC->BRT."""
    tz_norm = str(clock_tz or "").strip().upper()
    mode_norm = str(epoch_mode or "").strip().upper()
    if tz_norm in {"AMERICA/SAO_PAULO", "-03:00", "UTC-3", "UTC-03:00"}:
        tz_norm = "BRT"
    elif tz_norm in {"+00:00", "Z", "UTC+0", "UTC+00:00"}:
        tz_norm = "UTC"
    if mode_norm in {"MT5_BROKER_BRT", "BRT_PACKED_AS_UTC", "RICO_PRD_BRT"}:
        mode_norm = EPOCH_MODE_MT5_BROKER_BRT
    elif mode_norm in {"UTC", "UTC_EPOCH"}:
        mode_norm = EPOCH_MODE_TRUE_UTC

    if tz_norm not in {"BRT", "UTC"}:
        raise TickCaptureGovernanceError(f"clock_tz inválido (fail-closed): {clock_tz!r}")
    if mode_norm not in {EPOCH_MODE_MT5_BROKER_BRT, EPOCH_MODE_TRUE_UTC}:
        raise TickCaptureGovernanceError(f"epoch_mode inválido (fail-closed): {epoch_mode!r}")
    if mode_norm == EPOCH_MODE_MT5_BROKER_BRT and tz_norm != "BRT":
        raise TickCaptureGovernanceError(
            f"Conflito de relógio (fail-closed): epoch_mode={mode_norm} exige clock_tz='BRT' (recebido {clock_tz!r})."
        )
    if mode_norm == EPOCH_MODE_TRUE_UTC and tz_norm != "UTC":
        raise TickCaptureGovernanceError(
            f"Conflito de relógio (fail-closed): epoch_mode={mode_norm} exige clock_tz='UTC' (recebido {clock_tz!r})."
        )
    return tz_norm, mode_norm


class TickCaptureGovernanceError(RuntimeError):
    """Erro base fail-closed do coletor isolado de ticks."""


class TickCaptureBlockedDateError(PermissionError):
    """Levantada quando a data solicitada invade Holdout/Embargo ou é retroativa."""


class MissingBBOError(TickCaptureGovernanceError):
    """Levantada quando o lote capturado não contém cotações Bid/Ask válidas (trade-only)."""


def validate_capture_symbol(symbol: str) -> str:
    """Valida símbolo alvo em fail-closed: permite apenas família WIN e bloqueia WDO/SINACOR."""
    sym_clean = str(symbol or "").strip().upper()
    if not sym_clean:
        raise ValueError("Símbolo vazio proibido (fail-closed).")
    if sym_clean.startswith("WDO"):
        raise TickCaptureGovernanceError(
            f"BLOQUEADO (WDO/SINACOR fail-closed): contrato '{sym_clean}' possui costs_validated=false e é proibido."
        )
    if not sym_clean.startswith("WIN"):
        raise TickCaptureGovernanceError(
            f"BLOQUEADO (contrato não autorizado em fail-closed): apenas família WIN permitida (recebido '{sym_clean}')."
        )
    return sym_clean


def _sha256_file(path: Path, chunk_bytes: int = 4 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            buf = fh.read(chunk_bytes)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _canonical_json_sha256(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _parse_iso_date(value: str | date) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError as exc:
        raise ValueError(f"Data ISO inválida (esperado YYYY-MM-DD): {value!r}") from exc


def validate_capture_session_date(
    session_date: str | date,
    *,
    reference_today_brt: date | None = None,
    policy_path: Path | None = None,
) -> dict[str, Any]:
    """Valida em fail-closed que a data alvo não invade Holdout/Embargo e não é retroativa."""
    target = _parse_iso_date(session_date)
    today_brt = reference_today_brt or datetime.now(BRT).date()
    iso_day = target.isoformat()

    # 1. Bloqueio explícito da janela congelada 2026-11-19..2026-12-16 (embargo + holdout expanded)
    if FROZEN_BLOCKED_RANGE_START <= target <= FROZEN_BLOCKED_RANGE_END:
        raise TickCaptureBlockedDateError(
            f"BLOQUEADO (Holdout/Embargo congelado 2026-11-19..2026-12-16): data={iso_day} proibida em fail-closed."
        )

    # 2. Verificação criptográfica completa contra governance/policies/holdout_policy.yaml
    ov_def, _ = holdout_guard.find_holdout_overlaps(iso_day, iso_day, boundary_profile="default", policy_path=policy_path)
    if ov_def:
        raise TickCaptureBlockedDateError(
            f"BLOQUEADO (HOLDOUT_DEFAULT {ov_def}): data={iso_day} proibida em fail-closed."
        )
    ov_emb, _ = holdout_guard.find_embargo_overlaps(iso_day, iso_day, boundary_profile="expanded_m1_win", policy_path=policy_path)
    if ov_emb:
        raise TickCaptureBlockedDateError(
            f"BLOQUEADO (EMBARGO_EXPANDED {ov_emb}): data={iso_day} proibida em fail-closed."
        )
    ov_exp, _ = holdout_guard.find_holdout_overlaps(iso_day, iso_day, boundary_profile="expanded_m1_win", policy_path=policy_path)
    if ov_exp:
        raise TickCaptureBlockedDateError(
            f"BLOQUEADO (HOLDOUT_EXPANDED {ov_exp}): data={iso_day} proibida em fail-closed."
        )

    # 3. Bloqueio fail-closed contra datas retroativas (< hoje BRT)
    if target < today_brt:
        raise TickCaptureBlockedDateError(
            f"BLOQUEADO (data retroativa proibida em fail-closed): data={iso_day} < referencia_atual_brt={today_brt.isoformat()}."
        )

    return {
        "allowed": True,
        "session_date_brt": iso_day,
        "reference_today_brt": today_brt.isoformat(),
        "holdout_overlap": False,
        "retroactive_blocked": False,
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }


def clamp_batch_size(batch_size: int) -> int:
    val = int(batch_size)
    if val < 100:
        raise ValueError(f"batch_size inválido ({val}): mínimo 100 para streaming estável.")
    return min(val, MAX_SAFE_BATCH_SIZE)


def assess_bbo_presence(ticks: Sequence[dict[str, Any]], *, min_bbo_ratio: float = 0.05) -> dict[str, Any]:
    """Audita presença real de Bid/Ask (BBO) em um lote de ticks (detecta arquivos trade-only)."""
    total = len(ticks)
    if total == 0:
        return {
            "total_ticks": 0,
            "has_bid_count": 0,
            "has_ask_count": 0,
            "has_both_bbo_count": 0,
            "crossed_book_count": 0,
            "bbo_ratio": 0.0,
            "bbo_present": False,
            "diagnosis": "EMPTY_TICK_BATCH",
        }

    has_bid = 0
    has_ask = 0
    has_both = 0
    crossed = 0
    for r in ticks:
        bid = r.get("bid")
        ask = r.get("ask")
        b_ok = bid is not None and math.isfinite(float(bid)) and float(bid) > 0.0
        a_ok = ask is not None and math.isfinite(float(ask)) and float(ask) > 0.0
        if b_ok:
            has_bid += 1
        if a_ok:
            has_ask += 1
        if b_ok and a_ok:
            has_both += 1
            if float(bid) > float(ask):
                crossed += 1

    ratio = has_both / total
    present = has_both > 0 and ratio >= float(min_bbo_ratio)
    if has_both == 0:
        diag = "BBO_MISSING_TRADE_ONLY"
    elif ratio < float(min_bbo_ratio):
        diag = "BBO_INSUFFICIENT_COVERAGE"
    else:
        diag = "BBO_PRESENT"

    return {
        "total_ticks": total,
        "has_bid_count": has_bid,
        "has_ask_count": has_ask,
        "has_both_bbo_count": has_both,
        "crossed_book_count": crossed,
        "bbo_ratio": round(ratio, 6),
        "bbo_present": present,
        "diagnosis": diag,
    }


def _normalize_tick_record(
    raw: dict[str, Any],
    *,
    symbol: str,
    raw_row_seq: int,
    prev_sig: tuple[Any, ...] | None,
    epoch_mode: str = EPOCH_MODE_TRUE_UTC,
) -> tuple[dict[str, Any], tuple[Any, ...]]:
    """Normaliza 1 tick para o schema canônico com rotulagem de fase B3 e proteção contra duplo offset UTC->BRT."""
    if "time_msc" in raw and raw["time_msc"] is not None:
        dt_raw = datetime.fromtimestamp(float(raw["time_msc"]) / 1000.0, tz=timezone.utc)
        if epoch_mode == EPOCH_MODE_MT5_BROKER_BRT:
            # Rico-PRD empacota relógio local BRT dentro de time_msc como UTC -> preserva BRT sem subtrair 3h
            dt_brt = dt_raw.replace(tzinfo=BRT)
            dt_utc = dt_brt.astimezone(timezone.utc)
        elif epoch_mode == EPOCH_MODE_TRUE_UTC:
            dt_utc = dt_raw
            dt_brt = dt_utc.astimezone(BRT)
        else:
            raise TickCaptureGovernanceError(f"epoch_mode inválido em _normalize_tick_record: {epoch_mode!r}")
    elif "timestamp_utc" in raw and raw["timestamp_utc"]:
        dt_utc = datetime.fromisoformat(str(raw["timestamp_utc"]).replace("Z", "+00:00"))
        if dt_utc.tzinfo is None:
            raise ValueError("Timestamp naive proibido em fail-closed no coletor isolado de ticks.")
        dt_utc = dt_utc.astimezone(timezone.utc)
        dt_brt = dt_utc.astimezone(BRT)
    else:
        raise ValueError("Tick sem 'time_msc' ou 'timestamp_utc' válido (fail-closed).")

    ts_utc = dt_utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt_utc.microsecond // 1000:03d}+00:00"
    ts_brt = dt_brt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt_brt.microsecond // 1000:03d}-03:00"
    day_brt = dt_brt.strftime("%Y-%m-%d")

    def _opt_raw_float(val: Any) -> float | None:
        if val is None:
            return None
        f = float(val)
        if not math.isfinite(f):
            return None
        return f

    def _opt_pos_float(val: float | None) -> float | None:
        if val is None or val <= 0.0:
            return None
        return val

    raw_bid = _opt_raw_float(raw.get("bid"))
    raw_ask = _opt_raw_float(raw.get("ask"))
    raw_last = _opt_raw_float(raw.get("last"))
    raw_zero_reset_prices = (
        raw_bid in (None, 0.0)
        and raw_ask in (None, 0.0)
        and raw_last in (None, 0.0)
        and (raw_bid == 0.0 or raw_ask == 0.0 or raw_last == 0.0)
    )
    bid = _opt_pos_float(raw_bid)
    ask = _opt_pos_float(raw_ask)
    last = _opt_pos_float(raw_last)
    vol_raw = raw.get("volume", raw.get("volume_real", 0.0))
    volume = float(vol_raw) if vol_raw is not None else 0.0
    if not math.isfinite(volume) or volume < 0.0:
        raise ValueError(f"Volume inválido em tick seq={raw_row_seq}: {vol_raw!r}")
    flags = int(raw.get("flags", 0))
    session_phase, is_auction = classify_session_phase_brt(
        dt_brt.strftime("%H:%M:%S"),
        bid=bid,
        ask=ask,
        last=last,
        volume=volume,
        flags=flags,
        raw_zero_reset_prices=raw_zero_reset_prices,
    )

    has_bbo = bid is not None and ask is not None
    spread_pts = round(ask - bid, 6) if has_bbo else None

    sig = (ts_utc, bid, ask, last, volume, flags)
    if prev_sig is not None and sig[0] == prev_sig[0]:
        dup_cls = "EXACT_CONSECUTIVE_DUPLICATE" if sig == prev_sig else "SAME_MS_DISTINCT_EVENT"
    else:
        dup_cls = "UNIQUE_MS"

    row = {
        "raw_row_seq": raw_row_seq,
        "timestamp_utc": ts_utc,
        "timestamp_brt": ts_brt,
        "session_date_brt": day_brt,
        "session_phase": session_phase,
        "is_auction": is_auction,
        "symbol": symbol,
        "bid": bid,
        "ask": ask,
        "last": last,
        "volume": volume,
        "flags": flags,
        "has_bbo": has_bbo,
        "spread_pts": spread_pts,
        "duplicate_class": dup_cls,
    }
    return row, sig


def write_ticks_partitioned_atomic(
    ticks_iter: Iterable[dict[str, Any]],
    *,
    output_dir: Path,
    symbol: str,
    session_date: str | date,
    batch_size: int = DEFAULT_BATCH_SIZE,
    require_bbo: bool = True,
    min_bbo_ratio: float = 0.05,
    clock_tz: str = "UTC",
    epoch_mode: str = EPOCH_MODE_TRUE_UTC,
    reference_today_brt: date | None = None,
    policy_path: Path | None = None,
) -> dict[str, Any]:
    """Grava ticks em Parquet ZSTD particionado por pregão (BRT) com escrita atômica (.tmp -> os.replace) e manifesto SHA-256."""
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="capture_mt5_ticks:start")
    eff_clock_tz, eff_epoch_mode = validate_capture_clock_config(clock_tz=clock_tz, epoch_mode=epoch_mode)
    date_check = validate_capture_session_date(
        session_date,
        reference_today_brt=reference_today_brt,
        policy_path=policy_path,
    )
    eff_batch = clamp_batch_size(batch_size)
    sym_clean = validate_capture_symbol(symbol)

    schema_with_clock_meta = TICK_CAPTURE_SCHEMA.with_metadata({
        b"prumo_clock_tz": eff_clock_tz.encode("utf-8"),
        b"prumo_epoch_mode": eff_epoch_mode.encode("utf-8"),
    })

    t0 = time.perf_counter()
    peak_rss_mb = hardware_budget.get_process_rss_mb()

    writers: dict[str, pq.ParquetWriter] = {}
    tmp_targets: dict[str, tuple[Path, Path]] = {}
    buffers: dict[str, list[dict[str, Any]]] = {}
    dup_counts: Counter[str] = Counter()
    bbo_probe_rows: list[dict[str, Any]] = []

    total_rows = 0
    has_bid_total = 0
    has_ask_total = 0
    has_both_total = 0
    crossed_total = 0
    prev_sig: tuple[Any, ...] | None = None

    def _flush_day(day_iso: str) -> None:
        buf = buffers.get(day_iso)
        if not buf:
            return
        if day_iso not in writers:
            pdir = output_dir / sym_clean / f"date={day_iso}"
            pdir.mkdir(parents=True, exist_ok=True)
            dest = pdir / "data.parquet"
            tmp = pdir / ".data.parquet.tmp"
            writers[day_iso] = pq.ParquetWriter(
                tmp,
                schema_with_clock_meta,
                compression="zstd",
                use_dictionary=True,
                write_statistics=True,
            )
            tmp_targets[day_iso] = (tmp, dest)
        table = pa.Table.from_pydict(
            {col.name: [r[col.name] for r in buf] for col in schema_with_clock_meta},
            schema=schema_with_clock_meta,
        )
        writers[day_iso].write_table(table)
        buf.clear()
        hardware_budget.enforce_memory_budget(context="capture_mt5_ticks:flush")

    def _cleanup_all_tmps() -> None:
        for w in writers.values():
            try:
                w.close()
            except Exception:
                pass
        writers.clear()
        for tmp_p, _ in tmp_targets.values():
            if tmp_p.exists():
                try:
                    tmp_p.unlink()
                except OSError:
                    pass
        if output_dir.is_dir():
            for stray in output_dir.rglob("*.tmp"):
                try:
                    stray.unlink()
                except OSError:
                    pass

    try:
        for raw in ticks_iter:
            total_rows += 1
            norm, prev_sig = _normalize_tick_record(
                raw,
                symbol=sym_clean,
                raw_row_seq=total_rows,
                prev_sig=prev_sig,
                epoch_mode=eff_epoch_mode,
            )
            # Valida que cada tick individual também não pertence a Holdout/Embargo nem data retroativa
            validate_capture_session_date(
                norm["session_date_brt"],
                reference_today_brt=reference_today_brt,
                policy_path=policy_path,
            )
            dup_counts[norm["duplicate_class"]] += 1
            if norm["bid"] is not None:
                has_bid_total += 1
            if norm["ask"] is not None:
                has_ask_total += 1
            if norm["has_bbo"]:
                has_both_total += 1
                if norm["bid"] > norm["ask"]:
                    crossed_total += 1
            if len(bbo_probe_rows) < 5_000:
                bbo_probe_rows.append({"bid": norm["bid"], "ask": norm["ask"]})

            day_iso = norm["session_date_brt"]
            buffers.setdefault(day_iso, []).append(norm)
            if len(buffers[day_iso]) >= eff_batch:
                _flush_day(day_iso)
                peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())

        for day_iso in sorted(buffers.keys()):
            _flush_day(day_iso)

        for w in writers.values():
            w.close()
        writers.clear()

        bbo_ratio = (has_both_total / total_rows) if total_rows > 0 else 0.0
        bbo_summary = {
            "total_ticks": total_rows,
            "has_bid_count": has_bid_total,
            "has_ask_count": has_ask_total,
            "has_both_bbo_count": has_both_total,
            "crossed_book_count": crossed_total,
            "bbo_ratio": round(bbo_ratio, 6),
            "bbo_present": bool(total_rows > 0 and has_both_total > 0 and bbo_ratio >= float(min_bbo_ratio)),
            "diagnosis": (
                "EMPTY_TICK_BATCH"
                if total_rows == 0
                else ("BBO_MISSING_TRADE_ONLY" if has_both_total == 0 else ("BBO_INSUFFICIENT_COVERAGE" if bbo_ratio < float(min_bbo_ratio) else "BBO_PRESENT"))
            ),
        }

        if total_rows == 0:
            raise TickCaptureGovernanceError("Nenhum tick recebido para gravação (fail-closed).")
        if require_bbo and not bbo_summary["bbo_present"]:
            raise MissingBBOError(
                f"Captura rejeitada em fail-closed ({bbo_summary['diagnosis']}): "
                f"has_bid={has_bid_total}, has_ask={has_ask_total}, bbo_ratio={bbo_summary['bbo_ratio']} "
                f"< min_bbo_ratio={min_bbo_ratio}."
            )
    except Exception:
        _cleanup_all_tmps()
        raise

    # Commit atômico das partições somente após validação BBO e encerramento limpo de todos os writers
    written_entries: list[dict[str, Any]] = []
    for day_iso in sorted(tmp_targets.keys()):
        tmp_p, dest_p = tmp_targets[day_iso]
        os.replace(tmp_p, dest_p)
        written_entries.append({
            "session_date_brt": day_iso,
            "rel_path": dest_p.relative_to(output_dir).as_posix(),
            "size_bytes": dest_p.stat().st_size,
            "sha256": _sha256_file(dest_p),
        })

    dataset_sha = _canonical_json_sha256(written_entries)
    peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())
    manifest = {
        "schema": "prumo-mt5-ticks-capture-manifest-v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": PRUMO_SEED,
        "symbol": sym_clean,
        "requested_session_date_brt": date_check["session_date_brt"],
        "clock_tz": eff_clock_tz,
        "epoch_mode": eff_epoch_mode,
        "timezone": "America/Sao_Paulo (-03:00) -> UTC ISO-8601 (ms)",
        "record_count": total_rows,
        "rows_dropped": 0,
        "duplicate_classification": dict(dup_counts),
        "bbo_audit": bbo_summary,
        "dataset_sha256": dataset_sha,
        "partitions": written_entries,
        "hardware_metrics": {
            "target_hardware": "Intel Celeron 6305 / 8 GB RAM",
            "batch_size": eff_batch,
            "ram_budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
            "peak_rss_mb": round(peak_rss_mb, 3),
            "elapsed_sec": round(time.perf_counter() - t0, 3),
        },
        "operational_decision": "AGUARDAR",
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
        "read_only_capture": True,
    }

    manifest_path = output_dir / sym_clean / f"manifest_{date_check['session_date_brt']}.json"
    manifest_tmp = manifest_path.with_suffix(".json.tmp")
    manifest_tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(manifest_tmp, manifest_path)
    manifest["manifest_path"] = str(manifest_path)
    return manifest


def _lazy_import_mt5() -> Any:
    """Importa MetaTrader5 sob demanda apenas em execução real (nunca no --dry-run)."""
    try:
        import MetaTrader5 as mt5  # type: ignore[import-not-found]
    except Exception as exc:
        raise TickCaptureGovernanceError(
            f"SDK MetaTrader5 indisponível neste ambiente ({exc}). Use --dry-run ou ambiente .venv-mt5 somente-leitura."
        ) from exc
    return mt5


def _mt5_query_timestamp(dt_brt: datetime, *, epoch_mode: str) -> datetime:
    """Converte instante BRT para o relógio esperado por `mt5.copy_ticks_range` sem deslocamento +3h indevido."""
    if epoch_mode == EPOCH_MODE_MT5_BROKER_BRT:
        # Rico-PRD empacota BRT dentro de UTC (idêntico a export_mt5_ticks_dom.py): NÃO aplicar astimezone(UTC)
        return dt_brt.replace(tzinfo=timezone.utc)
    if epoch_mode == EPOCH_MODE_TRUE_UTC:
        return dt_brt.astimezone(timezone.utc)
    raise TickCaptureGovernanceError(f"epoch_mode inválido em _mt5_query_timestamp: {epoch_mode!r}")


def _fetch_mt5_ticks_readonly_stream(
    symbol: str,
    session_date_brt: date,
    *,
    chunk_minutes: int = 30,
    epoch_mode: str = EPOCH_MODE_MT5_BROKER_BRT,
) -> Iterable[dict[str, Any]]:
    """Lê ticks L1 do MT5 em sub-janelas curtas (somente-leitura via copy_ticks_range; ZERO envio de ordens)."""
    if epoch_mode not in {EPOCH_MODE_MT5_BROKER_BRT, EPOCH_MODE_TRUE_UTC}:
        raise TickCaptureGovernanceError(f"epoch_mode inválido para consulta MT5: {epoch_mode!r}")
    mt5 = _lazy_import_mt5()
    if not mt5.initialize():
        raise TickCaptureGovernanceError(f"Falha ao inicializar MetaTrader5 em modo somente-leitura: {mt5.last_error()}")
    try:
        if not mt5.symbol_select(symbol, True):
            raise TickCaptureGovernanceError(f"Símbolo indisponível no terminal MT5: {symbol}")
        # Janela oficial B3 WIN cobrindo pré-abertura (08:55) até fim do Closing Call (18:32 BRT)
        start_brt = datetime(session_date_brt.year, session_date_brt.month, session_date_brt.day, 8, 55, 0, tzinfo=BRT)
        end_brt = datetime(session_date_brt.year, session_date_brt.month, session_date_brt.day, 18, 32, 0, tzinfo=BRT)
        cursor = start_brt
        step = timedelta(minutes=max(5, int(chunk_minutes)))
        while cursor < end_brt:
            nxt = min(cursor + step, end_brt)
            raw_ticks = mt5.copy_ticks_range(
                symbol,
                _mt5_query_timestamp(cursor, epoch_mode=epoch_mode),
                _mt5_query_timestamp(nxt, epoch_mode=epoch_mode),
                mt5.COPY_TICKS_ALL,
            )
            if raw_ticks is not None and len(raw_ticks) > 0:
                for t in raw_ticks:
                    yield {
                        "time_msc": int(t["time_msc"]),
                        "bid": float(t["bid"]),
                        "ask": float(t["ask"]),
                        "last": float(t["last"]),
                        "volume": float(t["volume_real"] if "volume_real" in t.dtype.names and t["volume_real"] > 0 else t["volume"]),
                        "flags": int(t["flags"]),
                    }
            cursor = nxt
    finally:
        mt5.shutdown()


def run_capture_cli(
    *,
    symbol: str,
    session_date: str,
    output_dir: Path,
    dry_run: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
    require_bbo: bool = True,
    clock_tz: str = "BRT",
    epoch_mode: str = EPOCH_MODE_MT5_BROKER_BRT,
    reference_today_brt: date | None = None,
    policy_path: Path | None = None,
) -> dict[str, Any]:
    """Executa validação + modo --dry-run (sem conectar ao MT5) ou captura real somente-leitura."""
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="capture_mt5_ticks_cli:start")
    eff_clock_tz, eff_epoch_mode = validate_capture_clock_config(clock_tz=clock_tz, epoch_mode=epoch_mode)
    eff_batch = clamp_batch_size(batch_size)
    date_check = validate_capture_session_date(
        session_date,
        reference_today_brt=reference_today_brt,
        policy_path=policy_path,
    )
    sym_clean = validate_capture_symbol(symbol)

    if dry_run:
        return {
            "mode": "DRY_RUN",
            "symbol": sym_clean,
            "session_date_brt": date_check["session_date_brt"],
            "reference_today_brt": date_check["reference_today_brt"],
            "clock_tz": eff_clock_tz,
            "epoch_mode": eff_epoch_mode,
            "session_window_brt": ["08:55:00", "18:32:00"],
            "output_dir": str(output_dir),
            "target_partition": f"{sym_clean}/date={date_check['session_date_brt']}/data.parquet",
            "batch_size": eff_batch,
            "require_bbo": bool(require_bbo),
            "mt5_connected": False,
            "files_written": 0,
            "hardware_budget_rss_mb": round(hardware_budget.get_process_rss_mb(), 3),
            "ram_budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
            "seed": PRUMO_SEED,
            "operational_decision": "AGUARDAR",
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
            "read_only_capture": True,
        }

    target_d = _parse_iso_date(date_check["session_date_brt"])
    ticks_stream = _fetch_mt5_ticks_readonly_stream(sym_clean, target_d, epoch_mode=eff_epoch_mode)
    return write_ticks_partitioned_atomic(
        ticks_stream,
        output_dir=output_dir,
        symbol=sym_clean,
        session_date=target_d,
        batch_size=eff_batch,
        require_bbo=require_bbo,
        clock_tz=eff_clock_tz,
        epoch_mode=eff_epoch_mode,
        reference_today_brt=reference_today_brt,
        policy_path=policy_path,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Coletor isolado somente-leitura de ticks MT5 (Bid/Ask/Last/Volume/Flags) — PRUMO QUANT."
    )
    parser.add_argument("--symbol", required=True, help="Contrato datado B3 (ex.: WING27, WINJ27)")
    parser.add_argument(
        "--session-date",
        default=datetime.now(BRT).date().isoformat(),
        help="Pregão alvo YYYY-MM-DD (America/Sao_Paulo; proibido Holdout/Embargo e datas retroativas)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "research" / "mt5_ticks_l1_isolated",
        help="Diretório isolado de saída Parquet ZSTD",
    )
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help="Tamanho de lote (<= 50000)")
    parser.add_argument("--clock-tz", type=str, default="BRT", help="Origem explícita do relógio (BRT ou UTC)")
    parser.add_argument(
        "--epoch-mode",
        type=str,
        default=EPOCH_MODE_MT5_BROKER_BRT,
        help="Modo explícito de epoch (MT5_BROKER_BRT_PACKED_AS_UTC ou TRUE_UTC_EPOCH)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Valida governança/holdout/budget sem conectar ao MT5")
    parser.add_argument(
        "--allow-no-bbo",
        action="store_true",
        help="Apenas para diagnóstico explícito; por padrão falha fechado se Bid/Ask estiverem ausentes",
    )
    args = parser.parse_args(argv)

    res = run_capture_cli(
        symbol=args.symbol,
        session_date=args.session_date,
        output_dir=args.output_dir,
        dry_run=bool(args.dry_run),
        batch_size=args.batch_size,
        require_bbo=not bool(args.allow_no_bbo),
        clock_tz=args.clock_tz,
        epoch_mode=args.epoch_mode,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
