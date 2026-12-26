"""Construtor em Streaming de Barras M1 OHLCV WIN Desacoplado de Stale Quotes e Leilões B3.

Ferramenta isolada 100% somente-leitura sobre a entrada em `tools/build_win_m1_from_ticks_stream.py`.

Regras constitucionais e de engenharia (MANIFESTO_PRUMO_QUANT.md v3.1):
- Construção de barras M1 OHLCV exclusivamente sobre eventos de negócio válidos (`LAST` + `VOLUME > 0`,
  preço na grade oficial B3 de `5 pts`, pregão contínuo `09:00:00–18:24:59` BRT).
- Sem duplo offset UTC->BRT no `time_msc` Rico-PRD (`epoch_mode=MT5_BROKER_BRT_PACKED_AS_UTC`, `clock_tz=BRT`);
  exige metadado explícito de relógio em colunas epoch (fail-closed em ausência/conflito/duplo offset).
- Desacoplamento explícito:
  - Quotes assíncronas `quote-only` (`flag=1026`/`1028`/`1030`, inclusive com `bid > ask` transitório do
    `COPY_TICKS_ALL`) são ignoradas na formação de OHLCV M1, mantendo contagem separada na quarentena L1
    (`QUARANTINE_CORRUPTION` vs. `QUARANTINE_MICROSTRUCTURE_AMBIGUOUS`) para métricas L1/spread/OFI/execução.
  - Ticks de `CLOSING_CALL_AUCTION` (`18:25:00–18:32:00` BRT), `PRE_OPEN` (`< 09:00:00`) e `POST_CLOSE`
    (`> 18:32:00`) são estritamente excluídos das barras contínuas M1 e contabilizados no manifesto.
- Streaming / `iter_batches` respeitando orçamento de 8 GB RAM (`hardware_budget.enforce_memory_budget()`),
  escrita atômica (`.tmp` -> `os.replace`) sem resíduos em erro/FAIL e compatibilidade com `manifest_sha256`
  e `research_run_ledger` (`engine/prumo_engine/research_ledger.py` sem alterações).
- Travas permanentes: `orders_enabled=False`, `entry_permitted=False`, `fail_closed=True`,
  `operational_decision="AGUARDAR"`, `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, bloqueio de `WDO` / `SINACOR`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
ENGINE_DIR = REPO_ROOT / "engine"
for _p in (TOOLS_DIR, ENGINE_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import audit_win_ticks_stream as tick_audit  # noqa: E402
from prumo_engine import hardware_budget, research_ledger, safety  # noqa: E402

SCHEMA_VERSION = "prumo-win-m1-from-ticks-manifest-v1"
PRUMO_SEED = 42

M1_OHLCV_ARROW_SCHEMA = pa.schema([
    ("timestamp_brt", pa.string()),
    ("timestamp_utc", pa.string()),
    ("session_date_brt", pa.string()),
    ("session_phase", pa.string()),
    ("symbol", pa.string()),
    ("open", pa.float64()),
    ("high", pa.float64()),
    ("low", pa.float64()),
    ("close", pa.float64()),
    ("volume", pa.float64()),
    ("trade_count", pa.int64()),
    ("ambiguous_direction_trade_count", pa.int64()),
])


def _canonical_sha256(obj: Any) -> str:
    payload = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise


def _atomic_write_m1_parquet(
    bars: list[dict[str, Any]],
    output_path: Path,
    *,
    clock_tz: str,
    epoch_mode: str,
) -> str:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_path.with_name(f".{output_path.name}.tmp")
    schema = M1_OHLCV_ARROW_SCHEMA.with_metadata({
        b"prumo_schema": SCHEMA_VERSION.encode("utf-8"),
        b"prumo_symbol": b"WIN",
        b"prumo_clock_tz": clock_tz.encode("utf-8"),
        b"prumo_epoch_mode": epoch_mode.encode("utf-8"),
    })
    table = pa.Table.from_pydict(
        {col.name: [row[col.name] for row in bars] for col in schema},
        schema=schema,
    )
    try:
        pq.write_table(table, tmp, compression="zstd", use_dictionary=True, write_statistics=True)
        os.replace(tmp, output_path)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise
    return tick_audit.sha256_file_streaming(output_path)


class _M1StreamBuilder:
    """Acumulador em streaming de barras M1 OHLCV somente sobre eventos de negócio válidos no pregão contínuo."""

    def __init__(self) -> None:
        self.bars_by_minute: dict[str, dict[str, Any]] = {}
        self.total_ticks_scanned = 0
        self.included_continuous_trade_rows = 0
        self.ignored_quote_only_rows = 0
        self.ignored_quote_only_crossed_bbo_rows = 0
        self.ignored_zero_volume_trade_rows = 0
        self.excluded_opening_call_auction_rows = 0
        self.excluded_closing_call_auction_rows = 0
        self.excluded_pre_open_rows = 0
        self.excluded_post_close_rows = 0
        self.excluded_session_reset_rows = 0
        self.session_phase_counts: Counter[str] = Counter()

        # Quarentenas L1 preservadas separadamente (não contaminam M1 OHLCV mas protegem L1/OFI)
        self.l1_crossed_trade_bbo_rows = 0
        self.l1_ambiguous_flag_rows = 0
        self.l1_ambiguous_reasons: Counter[str] = Counter()
        self.l1_auction_crossed_bbo_rows = 0

        # Corrupção real (fail-closed -> bloqueia emissão das barras M1)
        self.corrupt_rows = 0
        self.fatal_codes: list[str] = []
        self.errors: list[dict[str, Any]] = []
        self._prev_epoch_ms: int | None = None

    def add_fatal(self, code: str, message: str, *, row_number: int | None = None) -> None:
        if code not in self.fatal_codes:
            self.fatal_codes.append(code)
        if len(self.errors) < tick_audit.MAX_SAMPLE_ITEMS:
            rec: dict[str, Any] = {
                "code": code,
                "quarantine_category": tick_audit.QUARANTINE_CAT_CORRUPTION,
                "message": message,
            }
            if row_number is not None:
                rec["row_number"] = row_number
            self.errors.append(rec)

    def ingest_row(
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
        raw_zero_reset_prices: bool = False,
    ) -> None:
        self.total_ticks_scanned += 1
        phase, is_auction = tick_audit.classify_win_session_phase(hhmmss)

        if self._prev_epoch_ms is not None and epoch_ms < self._prev_epoch_ms:
            self.session_phase_counts[phase] += 1
            self.corrupt_rows += 1
            self.add_fatal(
                "TIMESTAMP_REGRESSION",
                f"Regressão de timestamp na linha {row_number}: {epoch_ms} < {self._prev_epoch_ms}",
                row_number=row_number,
            )
            self._prev_epoch_ms = epoch_ms
            return
        self._prev_epoch_ms = epoch_ms

        try:
            flags_int = tick_audit._parse_strict_flags(flags_raw)
        except ValueError as exc:
            self.session_phase_counts[phase] += 1
            self.corrupt_rows += 1
            self.add_fatal("CORRUPT_ROWS", f"Flags inválidas na linha {row_number}: {exc}", row_number=row_number)
            return

        # Borda 2 (F4): Reset zerado de book MT5 (0/0/0/0.0/0) estritamente em PRE_OPEN ou POST_CLOSE (CSV e Parquet)
        is_zero_session_reset = (
            phase in {tick_audit.SESSION_PHASE_PRE_OPEN, tick_audit.SESSION_PHASE_POST_CLOSE}
            and flags_int == 0
            and bid in (None, 0.0)
            and ask in (None, 0.0)
            and last in (None, 0.0)
            and (raw_zero_reset_prices or bid == 0.0 or ask == 0.0 or last == 0.0)
            and volume in (None, 0.0)
        )
        if is_zero_session_reset:
            self.session_phase_counts[phase] += 1
            self.excluded_session_reset_rows += 1
            if phase == tick_audit.SESSION_PHASE_PRE_OPEN:
                self.excluded_pre_open_rows += 1
            else:
                self.excluded_post_close_rows += 1
            return

        # Borda 1: Extensão do leilão de abertura B3 (09:00:00..09:05:00 BRT) com flag=6/1030 cruzado sem trade/vol
        is_opening_call_ext = (
            phase == tick_audit.SESSION_PHASE_CONTINUOUS
            and tick_audit.WIN_REGULAR_OPEN_BRT <= hhmmss <= tick_audit.WIN_OPENING_CALL_EXTENSION_END_BRT
            and (flags_int & ~tick_audit.KNOWN_ALLOWED_FLAGS_MASK) == 0
            and (flags_int & tick_audit.KNOWN_CORE_FLAGS_MASK) == (tick_audit.TICK_FLAG_BID | tick_audit.TICK_FLAG_ASK)
            and bid is not None
            and ask is not None
            and bid > 0.0
            and ask > 0.0
            and bid > ask
            and last is None
            and (volume is None or volume == 0.0)
        )
        if is_opening_call_ext:
            phase = tick_audit.SESSION_PHASE_OPENING_CALL
            is_auction = True

        self.session_phase_counts[phase] += 1

        # Bits desconhecidos ou flags zeradas (fora de reset PRE_OPEN/POST_CLOSE) -> fail-closed
        flag_class, q_reason = tick_audit.classify_tick_flags(flags_int)
        if q_reason in {"UNKNOWN_FLAG_BITS", "ZERO_CORE_FLAGS"}:
            self.corrupt_rows += 1
            self.l1_ambiguous_flag_rows += 1
            self.l1_ambiguous_reasons[q_reason] += 1
            self.add_fatal("CORRUPT_FLAGS", f"Bitmask de flag inválida na linha {row_number}: flags={flags_int} ({q_reason})", row_number=row_number)
            return

        is_crossed = (bid is not None and ask is not None and bid > ask)

        # Exclusão estrita de janelas fora do pregão contínuo (PRE_OPEN, OPENING_CALL_AUCTION, CLOSING_CALL_AUCTION, POST_CLOSE)
        if phase == tick_audit.SESSION_PHASE_OPENING_CALL:
            self.excluded_opening_call_auction_rows += 1
            if is_crossed:
                self.l1_auction_crossed_bbo_rows += 1
            return
        if phase == tick_audit.SESSION_PHASE_CLOSING_CALL:
            self.excluded_closing_call_auction_rows += 1
            if is_crossed:
                self.l1_auction_crossed_bbo_rows += 1
            return
        if phase == tick_audit.SESSION_PHASE_PRE_OPEN:
            self.excluded_pre_open_rows += 1
            if is_crossed and is_auction:
                self.l1_auction_crossed_bbo_rows += 1
            return
        if phase == tick_audit.SESSION_PHASE_POST_CLOSE:
            self.excluded_post_close_rows += 1
            return

        # Pregão CONTÍNUO (09:00:00..18:24:59 BRT)
        has_last_bit = bool(flags_int & tick_audit.TICK_FLAG_LAST)
        has_vol_bit = bool(flags_int & tick_audit.TICK_FLAG_VOLUME)
        is_trade_event = has_last_bit and has_vol_bit

        if not is_trade_event:
            # Quote-only (ex.: flag=1026/1028/1030/2/4/6): ignorado na formação de M1 OHLCV!
            # Se bid > ask transitório (stale quote COPY_TICKS_ALL), registra em l1_quarantine sem corromper OHLCV M1.
            self.ignored_quote_only_rows += 1
            if is_crossed:
                self.ignored_quote_only_crossed_bbo_rows += 1
            return

        # Evento de negócio no pregão contínuo: valida estritamente preço `last` (grade 5 pts) e `volume > 0`
        if last is None or last <= 0.0:
            self.corrupt_rows += 1
            self.add_fatal("NON_POSITIVE_PRICE", f"Trade sem preço last > 0 na linha {row_number}: last={last}", row_number=row_number)
            return
        if not tick_audit.is_on_win_tick_grid(last):
            self.corrupt_rows += 1
            self.add_fatal("OFF_TICK_GRID", f"Trade fora da grade WIN (5 pts) na linha {row_number}: last={last}", row_number=row_number)
            return
        if volume is None or volume < 0.0:
            self.corrupt_rows += 1
            self.add_fatal("NEGATIVE_VOLUME", f"Volume inválido na linha {row_number}: volume={volume}", row_number=row_number)
            return
        if volume == 0.0:
            self.ignored_zero_volume_trade_rows += 1
            return

        if is_crossed:
            # Trade com BBO em cache stale: registra em quarentena L1 mas preserva preço/volume reais na barra M1
            self.l1_crossed_trade_bbo_rows += 1

        is_ambig_dir = (q_reason is not None)
        if is_ambig_dir:
            self.l1_ambiguous_flag_rows += 1
            self.l1_ambiguous_reasons[str(q_reason)] += 1

        # Agrega barra M1 (minuto fechado no fuso BRT, sem duplo offset)
        minute_key = iso_brt[:16]  # YYYY-MM-DDTHH:MM
        bar = self.bars_by_minute.get(minute_key)
        if bar is None:
            dt_brt = datetime.fromisoformat(f"{minute_key}:00-03:00")
            dt_utc = dt_brt.astimezone(timezone.utc)
            self.bars_by_minute[minute_key] = {
                "timestamp_brt": dt_brt.isoformat(),
                "timestamp_utc": dt_utc.isoformat(),
                "session_date_brt": minute_key[:10],
                "session_phase": tick_audit.SESSION_PHASE_CONTINUOUS,
                "symbol": tick_audit.WIN_SYMBOL,
                "open": last,
                "high": last,
                "low": last,
                "close": last,
                "volume": float(volume),
                "trade_count": 1,
                "ambiguous_direction_trade_count": 1 if is_ambig_dir else 0,
            }
        else:
            if last > bar["high"]:
                bar["high"] = last
            if last < bar["low"]:
                bar["low"] = last
            bar["close"] = last
            bar["volume"] += float(volume)
            bar["trade_count"] += 1
            if is_ambig_dir:
                bar["ambiguous_direction_trade_count"] += 1

        self.included_continuous_trade_rows += 1

    def ordered_bars(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for k in sorted(self.bars_by_minute.keys()):
            b = dict(self.bars_by_minute[k])
            b["volume"] = round(float(b["volume"]), 4)
            out.append(b)
        return out


def build_win_m1_from_ticks_stream(
    input_path: str | Path,
    *,
    output_parquet_path: str | Path | None = None,
    manifest_out_path: str | Path | None = None,
    symbol: str = "WIN",
    clock_tz: str | None = None,
    epoch_mode: str | None = None,
    clock_manifest_path: str | Path | None = None,
    expected_sha256: str | None = None,
    tick_audit_report: dict[str, Any] | None = None,
    tick_audit_report_path: str | Path | None = None,
    chunk_bytes: int = tick_audit.DEFAULT_CHUNK_BYTES,
    batch_size: int = tick_audit.DEFAULT_BATCH_SIZE,
) -> dict[str, Any]:
    """Agrega barras M1 OHLCV WIN em streaming somente sobre eventos de negócio válidos no pregão contínuo.

    Mantém fail-closed em arquivo/hash corrompido, conflito de relógio, manifesto de auditoria inválido,
    contrato WDO ou violação de travas permanentes (`orders_enabled=False`, `AGUARDAR`, `seed=42`).
    """
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="build_win_m1_from_ticks:start")

    sym = str(symbol or "").strip().upper()
    if sym != "WIN":
        raise ValueError(f"Apenas contrato WIN é permitido neste agregador (bloqueio fail-closed WDO/SINACOR; recebido={symbol!r}).")

    eff_batch = tick_audit._clamp_batch_size(batch_size)
    t0 = time.perf_counter()
    in_path = Path(input_path)
    out_pq = Path(output_parquet_path) if output_parquet_path is not None else None
    out_man = Path(manifest_out_path) if manifest_out_path is not None else None
    c_manifest = Path(clock_manifest_path) if clock_manifest_path is not None else None

    builder = _M1StreamBuilder()
    peak_rss_mb = hardware_budget.get_process_rss_mb()
    file_format = "unknown"
    size_bytes = 0
    input_sha256: str | None = None
    sha256_match: bool | None = None
    tick_audit_manifest_sha256: str = ""
    tick_audit_status: str = ""
    clock_info: dict[str, Any] = {"valid": False, "clock_tz": clock_tz, "epoch_mode": epoch_mode, "errors": []}
    manifest_src: str | None = None

    if not in_path.exists() or not in_path.is_file():
        builder.add_fatal("FILE_NOT_FOUND", f"Arquivo de ticks não encontrado: {in_path}")
    else:
        size_bytes = in_path.stat().st_size
        input_sha256 = tick_audit.sha256_file_streaming(in_path, chunk_bytes=int(chunk_bytes))
        if expected_sha256 is not None:
            exp_clean = str(expected_sha256).strip().lower()
            sha256_match = (input_sha256 == exp_clean)
            if not sha256_match:
                builder.add_fatal("SHA256_MISMATCH", f"SHA-256 divergente: esperado={exp_clean}, obtido={input_sha256}")

        # Se um relatório de auditoria de ticks for vinculado, valida criptograficamente seu manifest_sha256
        if tick_audit_report is not None or tick_audit_report_path is not None:
            ta_check = research_ledger.validate_win_tick_audit_manifest(
                audit_report=tick_audit_report,
                audit_report_path=tick_audit_report_path,
                expected_dataset_sha256=input_sha256,
            )
            tick_audit_manifest_sha256 = str(ta_check["manifest_sha256"])
            tick_audit_status = str(ta_check["tick_audit_status"])
            if not ta_check["manifest_intact"]:
                builder.add_fatal(
                    "TICK_AUDIT_MANIFEST_INVALID",
                    "Manifesto de auditoria de ticks inválido/adulterado: " + "; ".join(ta_check["blockers"]),
                )

        if size_bytes == 0:
            builder.add_fatal("EMPTY_FILE", "Arquivo de ticks vazio (0 bytes).")
        elif not builder.fatal_codes:
            man_tz, man_mode, manifest_src = tick_audit._read_clock_metadata_from_manifest(c_manifest, in_path)
            file_format = tick_audit._detect_format(in_path)
            if file_format == "parquet":
                peak_rss_mb, clock_info = _stream_parquet_to_m1(
                    in_path,
                    builder,
                    batch_size=eff_batch,
                    clock_tz=clock_tz,
                    epoch_mode=epoch_mode,
                    manifest_clock_tz=man_tz,
                    manifest_epoch_mode=man_mode,
                )
            else:
                peak_rss_mb, clock_info = _stream_csv_to_m1(
                    in_path,
                    builder,
                    batch_size=eff_batch,
                    clock_tz=clock_tz,
                    epoch_mode=epoch_mode,
                    manifest_clock_tz=man_tz,
                    manifest_epoch_mode=man_mode,
                    explicit_clock_manifest=(c_manifest is not None),
                )

    bars = builder.ordered_bars() if not builder.fatal_codes else []
    if not builder.fatal_codes and len(bars) == 0:
        builder.add_fatal("NO_CONTINUOUS_TRADE_BARS", "Nenhuma barra M1 contínua válida gerada a partir dos ticks.")

    passed = (len(builder.fatal_codes) == 0) and (builder.corrupt_rows == 0) and (len(bars) > 0)
    status = "PASS" if passed else "FAIL"

    m1_series_sha256 = _canonical_sha256(bars) if passed else None
    out_pq_sha: str | None = None
    out_pq_written: str | None = None
    if passed and out_pq is not None:
        out_pq_sha = _atomic_write_m1_parquet(
            bars,
            out_pq,
            clock_tz=str(clock_info.get("clock_tz") or "BRT"),
            epoch_mode=str(clock_info.get("epoch_mode") or tick_audit.EPOCH_MODE_MT5_BROKER_BRT),
        )
        out_pq_written = str(out_pq)

    peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())
    manifest: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "status": status,
        "passed": passed,
        "failure_reasons": list(builder.fatal_codes),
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
            "wdo_costs_validated": False,
            "symbol": "WIN",
            "tick_size_points": tick_audit.WIN_TICK_SIZE_POINTS,
            "clock_tz": clock_info.get("clock_tz"),
            "epoch_mode": clock_info.get("epoch_mode"),
            "clock_manifest_source": manifest_src,
            "double_offset_guard_active": True,
            "m1_aggregation_rule": "CONTINUOUS_VALID_TRADES_ONLY_DECOUPLED_FROM_ASYNC_QUOTE_BBO",
        },
        "input": {
            "path": str(in_path),
            "file_name": in_path.name,
            "format": file_format,
            "size_bytes": size_bytes,
            "sha256": input_sha256,
            "expected_sha256": expected_sha256.strip().lower() if expected_sha256 else None,
            "sha256_match": sha256_match,
            "tick_audit_manifest_sha256": tick_audit_manifest_sha256,
            "tick_audit_status": tick_audit_status,
        },
        "output": {
            "parquet_path": out_pq_written,
            "parquet_sha256": out_pq_sha,
            "bars_count": len(bars) if passed else 0,
            "first_bar_brt": bars[0]["timestamp_brt"] if passed else None,
            "last_bar_brt": bars[-1]["timestamp_brt"] if passed else None,
            "m1_series_sha256": m1_series_sha256,
        },
        "exclusions_and_quarantine": {
            "total_ticks_scanned": builder.total_ticks_scanned,
            "included_continuous_trade_rows": builder.included_continuous_trade_rows,
            "ignored_quote_only_rows": builder.ignored_quote_only_rows,
            "ignored_quote_only_crossed_bbo_rows": builder.ignored_quote_only_crossed_bbo_rows,
            "ignored_zero_volume_trade_rows": builder.ignored_zero_volume_trade_rows,
            "excluded_opening_call_auction_rows": builder.excluded_opening_call_auction_rows,
            "excluded_closing_call_auction_rows": builder.excluded_closing_call_auction_rows,
            "excluded_pre_open_rows": builder.excluded_pre_open_rows,
            "excluded_post_close_rows": builder.excluded_post_close_rows,
            "excluded_session_reset_rows": builder.excluded_session_reset_rows,
            "session_phase_counts": dict(sorted(builder.session_phase_counts.items())),
            "l1_quarantine": {
                tick_audit.QUARANTINE_CAT_CORRUPTION: {
                    "crossed_quote_only_rows": builder.ignored_quote_only_crossed_bbo_rows,
                    "crossed_trade_bbo_rows": builder.l1_crossed_trade_bbo_rows,
                    "structural_corrupt_rows": builder.corrupt_rows,
                    "codes": list(builder.fatal_codes),
                    "l1_spread_ofi_quarantined": bool(
                        builder.ignored_quote_only_crossed_bbo_rows > 0
                        or builder.l1_crossed_trade_bbo_rows > 0
                        or builder.corrupt_rows > 0
                    ),
                },
                tick_audit.QUARANTINE_CAT_MICROSTRUCTURE_AMBIGUOUS: {
                    "ambiguous_flag_rows": builder.l1_ambiguous_flag_rows,
                    "reasons": dict(sorted(builder.l1_ambiguous_reasons.items())),
                    "auction_rows_excluded": (
                        builder.excluded_closing_call_auction_rows + builder.excluded_opening_call_auction_rows
                    ),
                    "opening_call_auction_rows_excluded": builder.excluded_opening_call_auction_rows,
                    "closing_call_auction_rows_excluded": builder.excluded_closing_call_auction_rows,
                    "auction_crossed_bbo_rows": builder.l1_auction_crossed_bbo_rows,
                },
            },
        },
        "errors": builder.errors,
        "hardware": {
            "chunk_bytes": int(chunk_bytes),
            "batch_size": eff_batch,
            "peak_rss_mb": round(peak_rss_mb, 3),
            "ram_budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
            "elapsed_sec": round(time.perf_counter() - t0, 4),
        },
    }
    manifest["manifest_sha256"] = research_ledger.compute_win_m1_manifest_sha256(manifest)

    if out_man is not None:
        _atomic_write_json(out_man, manifest)

    return manifest


def _stream_parquet_to_m1(
    path: Path,
    builder: _M1StreamBuilder,
    *,
    batch_size: int,
    clock_tz: str | None,
    epoch_mode: str | None,
    manifest_clock_tz: str | None,
    manifest_epoch_mode: str | None,
    explicit_clock_manifest: bool = False,
) -> tuple[float, dict[str, Any]]:
    peak_rss_mb = hardware_budget.get_process_rss_mb()
    clock_info: dict[str, Any] = {"valid": False, "clock_tz": clock_tz, "epoch_mode": epoch_mode, "errors": []}
    try:
        pf = pq.ParquetFile(path)
    except (pa.ArrowInvalid, pa.ArrowIOError, OSError, ValueError) as exc:
        builder.add_fatal("CORRUPT_PARQUET", f"Parquet corrompido: {exc}")
        return peak_rss_mb, clock_info

    col_map = {tick_audit._normalize_col_name(c): c for c in pf.schema_arrow.names}
    pq_meta_raw = pf.schema_arrow.metadata or {}
    pq_meta = {
        (k.decode("utf-8", errors="ignore") if isinstance(k, bytes) else str(k)): (
            v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else str(v)
        )
        for k, v in pq_meta_raw.items()
    }
    emb_tz = pq_meta.get("prumo_clock_tz") or pq_meta.get("clock_tz")
    emb_mode = pq_meta.get("prumo_epoch_mode") or pq_meta.get("epoch_mode") or pq_meta.get("broker_clock_mode")

    has_iso_text = any(k in col_map for k in ("timestamp_brt", "timestamp_utc"))
    has_epoch_col = any(k in col_map for k in ("time_msc", "time"))
    if not (has_iso_text or has_epoch_col) or "flags" not in col_map or "last" not in col_map:
        builder.add_fatal("MISSING_REQUIRED_COLUMNS", "Colunas obrigatórias ausentes no Parquet (timestamp, last, flags).")
        return peak_rss_mb, clock_info

    clock_info = tick_audit._resolve_and_validate_clock_policy(
        uses_epoch_col=has_epoch_col,
        has_iso_text_ts=has_iso_text,
        has_date_time_text=False,
        clock_tz=clock_tz,
        epoch_mode=epoch_mode,
        embedded_clock_tz=emb_tz,
        embedded_epoch_mode=emb_mode,
        manifest_clock_tz=manifest_clock_tz,
        manifest_epoch_mode=manifest_epoch_mode,
    )
    if not clock_info["valid"]:
        for code, msg in clock_info["errors"]:
            builder.add_fatal(code, msg)
        return peak_rss_mb, clock_info
    eff_mode = str(clock_info["epoch_mode"])

    c_ts_brt = col_map.get("timestamp_brt")
    c_ts_utc = col_map.get("timestamp_utc")
    c_msc = col_map.get("time_msc")
    c_time = col_map.get("time")
    c_bid = col_map.get("bid")
    c_ask = col_map.get("ask")
    c_last = col_map["last"]
    c_vol_real = col_map.get("volume_real")
    c_vol = col_map.get("volume")
    c_flags = col_map["flags"]

    selected = list(dict.fromkeys(
        c for c in (c_ts_brt, c_ts_utc, c_msc, c_time, c_bid, c_ask, c_last, c_vol_real, c_vol, c_flags)
        if c is not None
    ))

    row_no = 0
    try:
        for batch in pf.iter_batches(batch_size=batch_size, columns=selected):
            data = batch.to_pydict()
            for i in range(batch.num_rows):
                row_no += 1
                try:
                    epoch_ms, iso_brt, hhmmss = tick_audit._parse_iso_or_epoch_ts(
                        ts_str=(data[c_ts_brt][i] if c_ts_brt else (data[c_ts_utc][i] if c_ts_utc else None)),
                        time_msc=(data[c_msc][i] if c_msc else None),
                        time_sec=(data[c_time][i] if c_time else None),
                        epoch_mode=eff_mode,
                    )
                    bid_raw = tick_audit._parse_optional_float(data[c_bid][i], field_name="bid") if c_bid else None
                    ask_raw = tick_audit._parse_optional_float(data[c_ask][i], field_name="ask") if c_ask else None
                    last_raw = tick_audit._parse_optional_float(data[c_last][i], field_name="last")
                    vr = tick_audit._parse_optional_float(data[c_vol_real][i], field_name="volume_real") if c_vol_real else None
                    vi = tick_audit._parse_optional_float(data[c_vol][i], field_name="volume") if c_vol else None
                    vol = vr if (vr is not None and vr > 0.0) else (vi if vi is not None else vr)
                    raw_zero_reset_prices = (
                        bid_raw in (None, 0.0)
                        and ask_raw in (None, 0.0)
                        and last_raw in (None, 0.0)
                        and (bid_raw == 0.0 or ask_raw == 0.0 or last_raw == 0.0)
                    )
                    bid = None if bid_raw == 0.0 else bid_raw
                    ask = None if ask_raw == 0.0 else ask_raw
                    last = None if last_raw == 0.0 else last_raw
                except ValueError as exc:
                    builder.corrupt_rows += 1
                    code = "CLOCK_DOUBLE_OFFSET_DETECTED" if "CLOCK_DOUBLE_OFFSET_DETECTED" in str(exc) else "CORRUPT_ROWS"
                    builder.add_fatal(code, f"Erro de parse Parquet linha {row_no}: {exc}", row_number=row_no)
                    continue

                builder.ingest_row(
                    row_number=row_no,
                    epoch_ms=epoch_ms,
                    iso_brt=iso_brt,
                    hhmmss=hhmmss,
                    bid=bid,
                    ask=ask,
                    last=last,
                    volume=vol,
                    flags_raw=data[c_flags][i],
                    raw_zero_reset_prices=raw_zero_reset_prices,
                )
            hardware_budget.enforce_memory_budget(context="build_win_m1_from_ticks:parquet_batch")
            peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())
    except (pa.ArrowInvalid, pa.ArrowIOError, OSError, ValueError) as exc:
        builder.add_fatal("CORRUPT_PARQUET", f"Falha de leitura streaming Parquet: {exc}")

    return peak_rss_mb, clock_info


def _stream_csv_to_m1(
    path: Path,
    builder: _M1StreamBuilder,
    *,
    batch_size: int,
    clock_tz: str | None,
    epoch_mode: str | None,
    manifest_clock_tz: str | None,
    manifest_epoch_mode: str | None,
    explicit_clock_manifest: bool = False,
) -> tuple[float, dict[str, Any]]:
    peak_rss_mb = hardware_budget.get_process_rss_mb()
    clock_info: dict[str, Any] = {"valid": False, "clock_tz": clock_tz, "epoch_mode": epoch_mode, "errors": []}

    with path.open("rb") as fh:
        header_raw = fh.readline()
        if not header_raw or b"\x00" in header_raw:
            builder.add_fatal("CORRUPT_ENCODING", "Cabeçalho CSV ausente ou com bytes NUL.")
            return peak_rss_mb, clock_info
        try:
            header_text = header_raw.decode("utf-8-sig").strip("\r\n")
        except UnicodeDecodeError as exc:
            builder.add_fatal("CORRUPT_ENCODING", f"Cabeçalho UTF-8 inválido: {exc}")
            return peak_rss_mb, clock_info

        delim = "\t" if "\t" in header_text else (";" if ";" in header_text else ",")
        raw_cols = [c.strip() for c in header_text.split(delim)]
        col_idx = {tick_audit._normalize_col_name(c): i for i, c in enumerate(raw_cols)}
        expected_ncols = len(raw_cols)

        has_date_time = "date" in col_idx and "time" in col_idx
        has_iso_text = any(k in col_idx for k in ("timestamp_brt", "timestamp_utc"))
        has_epoch_col = ("time_msc" in col_idx) or ("time" in col_idx and not has_date_time)
        if not (has_date_time or has_iso_text or has_epoch_col) or "flags" not in col_idx or "last" not in col_idx:
            builder.add_fatal("MISSING_REQUIRED_COLUMNS", "Colunas obrigatórias ausentes no CSV (timestamp, last, flags).")
            return peak_rss_mb, clock_info

        use_man_clock = explicit_clock_manifest or (has_epoch_col and not has_date_time and not has_iso_text)
        clock_info = tick_audit._resolve_and_validate_clock_policy(
            uses_epoch_col=has_epoch_col,
            has_iso_text_ts=has_iso_text,
            has_date_time_text=has_date_time,
            clock_tz=clock_tz,
            epoch_mode=epoch_mode,
            manifest_clock_tz=(manifest_clock_tz if use_man_clock else None),
            manifest_epoch_mode=(manifest_epoch_mode if use_man_clock else None),
        )
        if not clock_info["valid"]:
            for code, msg in clock_info["errors"]:
                builder.add_fatal(code, msg)
            return peak_rss_mb, clock_info
        eff_mode = str(clock_info["epoch_mode"])

        idx_date = col_idx.get("date")
        idx_time = col_idx.get("time")
        idx_ts_brt = col_idx.get("timestamp_brt")
        idx_ts_utc = col_idx.get("timestamp_utc")
        idx_msc = col_idx.get("time_msc")
        idx_bid = col_idx.get("bid")
        idx_ask = col_idx.get("ask")
        idx_last = col_idx["last"]
        idx_vol_real = col_idx.get("volume_real")
        idx_vol = col_idx.get("volume")
        idx_flags = col_idx["flags"]

        data_rows = 0
        for line_no, raw_line in enumerate(fh, start=2):
            if b"\x00" in raw_line:
                builder.corrupt_rows += 1
                builder.add_fatal("CORRUPT_ENCODING", f"Bytes NUL na linha {line_no}.", row_number=line_no)
                break
            try:
                line = raw_line.decode("utf-8").strip("\r\n")
            except UnicodeDecodeError as exc:
                builder.corrupt_rows += 1
                builder.add_fatal("CORRUPT_ENCODING", f"UTF-8 corrompido na linha {line_no}: {exc}", row_number=line_no)
                break
            if not line.strip():
                continue

            data_rows += 1
            parts = line.split(delim)
            if len(parts) != expected_ncols:
                builder.corrupt_rows += 1
                builder.add_fatal("CORRUPT_ROWS", f"Linha {line_no} truncada ({len(parts)}/{expected_ncols}).", row_number=line_no)
                continue

            try:
                if has_date_time:
                    epoch_ms, iso_brt, hhmmss = tick_audit._parse_date_time_brt(parts[idx_date], parts[idx_time])  # type: ignore[index]
                else:
                    epoch_ms, iso_brt, hhmmss = tick_audit._parse_iso_or_epoch_ts(
                        ts_str=(parts[idx_ts_brt] if idx_ts_brt is not None else (parts[idx_ts_utc] if idx_ts_utc is not None else None)),
                        time_msc=(parts[idx_msc] if idx_msc is not None else None),
                        time_sec=(parts[idx_time] if idx_time is not None else None),
                        epoch_mode=eff_mode,
                    )
                bid = tick_audit._parse_optional_float(parts[idx_bid], field_name="bid") if idx_bid is not None else None
                ask = tick_audit._parse_optional_float(parts[idx_ask], field_name="ask") if idx_ask is not None else None
                last = tick_audit._parse_optional_float(parts[idx_last], field_name="last")
                vr = tick_audit._parse_optional_float(parts[idx_vol_real], field_name="volume_real") if idx_vol_real is not None else None
                vi = tick_audit._parse_optional_float(parts[idx_vol], field_name="volume") if idx_vol is not None else None
                vol = vr if (vr is not None and vr > 0.0) else (vi if vi is not None else vr)
            except ValueError as exc:
                builder.corrupt_rows += 1
                code = "CLOCK_DOUBLE_OFFSET_DETECTED" if "CLOCK_DOUBLE_OFFSET_DETECTED" in str(exc) else "CORRUPT_ROWS"
                builder.add_fatal(code, f"Erro de parse CSV linha {line_no}: {exc}", row_number=line_no)
                continue

            builder.ingest_row(
                row_number=line_no,
                epoch_ms=epoch_ms,
                iso_brt=iso_brt,
                hhmmss=hhmmss,
                bid=bid,
                ask=ask,
                last=last,
                volume=vol,
                flags_raw=parts[idx_flags],
            )
            if data_rows % batch_size == 0:
                hardware_budget.enforce_memory_budget(context="build_win_m1_from_ticks:csv_batch")
                peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())

    return peak_rss_mb, clock_info


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Construtor em streaming de barras M1 OHLCV WIN desacoplado de stale quotes e leilões B3."
    )
    parser.add_argument("input_path", type=Path, help="Arquivo de ticks WIN (Parquet ou CSV/TSV MT5)")
    parser.add_argument("--output-parquet", type=Path, default=None, help="Caminho de saída Parquet ZSTD das barras M1")
    parser.add_argument("--manifest-out", type=Path, default=None, help="Caminho de saída do manifesto JSON M1")
    parser.add_argument("--clock-tz", type=str, default=None, help="Origem explícita do relógio (BRT ou UTC)")
    parser.add_argument("--epoch-mode", type=str, default=None, help="Modo de epoch (MT5_BROKER_BRT_PACKED_AS_UTC ou TRUE_UTC_EPOCH)")
    parser.add_argument("--clock-manifest", type=Path, default=None, help="Manifesto JSON opcional de relógio")
    parser.add_argument("--expected-sha256", type=str, default=None, help="SHA-256 esperado do arquivo de entrada")
    parser.add_argument("--tick-audit-report", type=Path, default=None, help="Relatório JSON da auditoria de ticks vinculado")
    parser.add_argument("--batch-size", type=int, default=tick_audit.DEFAULT_BATCH_SIZE)
    parser.add_argument("--record-run-ledger", action="store_true", help="Valida e registra o manifesto M1 no research_run_ledger (SQLite + JSONL)")
    parser.add_argument("--broker", type=str, default="inter", help="Corretora para verificação SINACOR (ex.: inter)")
    parser.add_argument("--hypothesis-id", type=str, default="", help="Identificador opcional da hipótese vinculada")
    parser.add_argument("--force-rerun", action="store_true", help="Força re-execução somente se manifesto M1 e cadeia SHA-256 estiverem íntegros e PASS")
    parser.add_argument("--run-ledger-jsonl", type=Path, default=None, help="Caminho do espelho JSONL append-only do ledger de runs")
    args = parser.parse_args(argv)

    res = build_win_m1_from_ticks_stream(
        args.input_path,
        output_parquet_path=args.output_parquet,
        manifest_out_path=args.manifest_out,
        clock_tz=args.clock_tz,
        epoch_mode=args.epoch_mode,
        clock_manifest_path=args.clock_manifest,
        expected_sha256=args.expected_sha256,
        tick_audit_report_path=args.tick_audit_report,
        batch_size=args.batch_size,
    )
    if args.record_run_ledger:
        run_entry = research_ledger.record_win_m1_run(
            symbol="WIN",
            broker=args.broker,
            seed=PRUMO_SEED,
            hypothesis_id=args.hypothesis_id,
            m1_manifest=res,
            tick_audit_report_path=args.tick_audit_report,
            force_rerun=bool(args.force_rerun),
            jsonl_path=args.run_ledger_jsonl,
        )
        # F7: preserva imutabilidade do manifesto M1 em --manifest-out; grava entrada do ledger em arquivo lateral
        if args.manifest_out is not None:
            sidecar = args.manifest_out.with_name(f"{args.manifest_out.stem}.ledger_entry.json")
            _atomic_write_json(sidecar, run_entry)
        stdout_payload = {**res, "run_ledger_entry": run_entry}
        print(json.dumps(stdout_payload, indent=2, ensure_ascii=False))
        return 0 if (res["passed"] and run_entry["promotion_allowed"]) else 1

    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
