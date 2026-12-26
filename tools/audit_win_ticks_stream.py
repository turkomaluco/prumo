"""Auditor em Streaming de Ticks WIN (B3/MT5) — PRUMO QUANT.

Ferramenta isolada 100% somente-leitura sobre o arquivo de entrada em `tools/audit_win_ticks_stream.py`.

Capacidades e invariantes constitucionais (MANIFESTO_PRUMO_QUANT.md v3.1):
- Cálculo de SHA-256 em streaming (blocos de tamanho fixo, memória O(1)) para CSV/TSV e Parquet.
- Leitura em streaming de ticks WIN (MT5 CSV/TSV ou Parquet em lotes `iter_batches`),
  adequada a Intel Celeron 6305 / 8 GB RAM (`hardware_budget.enforce_memory_budget()`).
- Especificação B3 WIN congelada: `R$ 0,20/pt`, tick `5 pts = R$ 1,00`, pregão regular `09:00-18:25` BRT.
- Quarentena fail-closed de flags MT5 ambíguas (ex.: `BUY|SELL` simultâneos `120`/`1144`,
  trade sem direção `24`/`1048`, direção sem trade `32`/`64`, flag nula `0`/`1024`, bits
  desconhecidos): grava registros ambíguos em JSONL atômico (`.tmp` -> `os.replace`) e falha
  fechado (`status="FAIL"`) sempre que `quarantined_rows > max_quarantined_rows` (padrão `0`).
- Detecção fail-closed de arquivo ausente, vazio, encoding/binário corrompido, Parquet corrompido,
  colunas ausentes, linhas truncadas/malformadas, preços inválidos/fora da grade de 5 pts,
  book cruzado (`bid > ask`), volume negativo, regressão de timestamp e divergência de SHA-256.
- Relatório JSON estruturado `PASS`/`FAIL` determinístico, mantendo permanentemente:
  `orders_enabled=False`, `entry_permitted=False`, `fail_closed=True`,
  `operational_decision="AGUARDAR"`, `seed=42`.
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, IO, Sequence

import pyarrow as pa
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import hardware_budget, research_ledger, safety  # noqa: E402

SCHEMA_VERSION = "prumo-win-ticks-stream-audit-v1"
PRUMO_SEED = 42
BRT = timezone(timedelta(hours=-3))

# Especificação congelada B3 WIN (config/params.yaml / MANIFESTO v3.1)
WIN_SYMBOL = "WIN"
WIN_POINT_VALUE_BRL = 0.20
WIN_TICK_SIZE_POINTS = 5.0
WIN_TICK_VALUE_BRL = 1.00
WIN_REGULAR_OPEN_BRT = "09:00:00"
WIN_REGULAR_CLOSE_BRT = "18:25:00"
WIN_PRE_OPEN_AUCTION_START_BRT = "08:55:00"
WIN_OPENING_CALL_EXTENSION_END_BRT = "09:05:00"
WIN_CLOSING_CALL_START_BRT = "18:25:00"
WIN_CLOSING_CALL_END_BRT = "18:32:00"

# Origens e modos explícitos de relógio (fail-closed contra duplo offset UTC->BRT)
EPOCH_MODE_MT5_BROKER_BRT = "MT5_BROKER_BRT_PACKED_AS_UTC"
EPOCH_MODE_TRUE_UTC = "TRUE_UTC_EPOCH"
EPOCH_MODE_NAIVE_BRT_TEXT = "NAIVE_BRT_TEXT"

_CLOCK_TZ_ALIASES: dict[str, str] = {
    "BRT": "BRT",
    "AMERICA/SAO_PAULO": "BRT",
    "UTC-3": "BRT",
    "UTC-03:00": "BRT",
    "-03:00": "BRT",
    "UTC": "UTC",
    "UTC+0": "UTC",
    "UTC+00:00": "UTC",
    "+00:00": "UTC",
    "Z": "UTC",
}

_EPOCH_MODE_ALIASES: dict[str, str] = {
    "MT5_BROKER_BRT_PACKED_AS_UTC": EPOCH_MODE_MT5_BROKER_BRT,
    "MT5_BROKER_BRT": EPOCH_MODE_MT5_BROKER_BRT,
    "BRT_PACKED_AS_UTC": EPOCH_MODE_MT5_BROKER_BRT,
    "RICO_PRD_BRT": EPOCH_MODE_MT5_BROKER_BRT,
    "TRUE_UTC_EPOCH": EPOCH_MODE_TRUE_UTC,
    "UTC_EPOCH": EPOCH_MODE_TRUE_UTC,
    "UTC": EPOCH_MODE_TRUE_UTC,
    "NAIVE_BRT_TEXT": EPOCH_MODE_NAIVE_BRT_TEXT,
}

# Categorias separadas de quarentena
QUARANTINE_CAT_CORRUPTION = "QUARANTINE_CORRUPTION"
QUARANTINE_CAT_MICROSTRUCTURE_AMBIGUOUS = "QUARANTINE_MICROSTRUCTURE_AMBIGUOUS"

SESSION_PHASE_PRE_OPEN = "PRE_OPEN"
SESSION_PHASE_OPENING_CALL = "OPENING_CALL_AUCTION"
SESSION_PHASE_CONTINUOUS = "CONTINUOUS"
SESSION_PHASE_CLOSING_CALL = "CLOSING_CALL_AUCTION"
SESSION_PHASE_POST_CLOSE = "POST_CLOSE"
SESSION_RESET_EXCLUDED_CLASS = "SESSION_RESET_EXCLUDED"

# Orçamento computacional (8 GB RAM / Celeron 6305)
DEFAULT_CHUNK_BYTES = 1024 * 1024  # 1 MiB
DEFAULT_BATCH_SIZE = 25_000
MAX_SAFE_BATCH_SIZE = 50_000
MAX_SAMPLE_ITEMS = 25

# Máscaras oficiais de flags de tick MetaTrader 5 (B3 / Rico-PRD)
TICK_FLAG_BID = 0x02          # 2
TICK_FLAG_ASK = 0x04          # 4
TICK_FLAG_LAST = 0x08         # 8
TICK_FLAG_VOLUME = 0x10       # 16
TICK_FLAG_BUY = 0x20          # 32
TICK_FLAG_SELL = 0x40         # 64
TICK_FLAG_MT5_EXT_1024 = 0x0400  # 1024 (bit estendido observado em copy_ticks_* MT5 B3)

KNOWN_CORE_FLAGS_MASK = (
    TICK_FLAG_BID
    | TICK_FLAG_ASK
    | TICK_FLAG_LAST
    | TICK_FLAG_VOLUME
    | TICK_FLAG_BUY
    | TICK_FLAG_SELL
)  # 0x7E (126)

KNOWN_ALLOWED_FLAGS_MASK = KNOWN_CORE_FLAGS_MASK | TICK_FLAG_MT5_EXT_1024  # 0x047E

_PARQUET_MAGIC = b"PAR1"


def sha256_file_streaming(path: Path, chunk_bytes: int = DEFAULT_CHUNK_BYTES) -> str:
    """Calcula SHA-256 em streaming com memória constante O(chunk_bytes)."""
    size = int(chunk_bytes)
    if size < 64:
        raise ValueError(f"chunk_bytes inválido ({size}): mínimo 64 bytes.")
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            buf = fh.read(size)
            if not buf:
                break
            digest.update(buf)
    return digest.hexdigest()


def is_on_win_tick_grid(price: float, tick_size: float = WIN_TICK_SIZE_POINTS, tol: float = 1e-6) -> bool:
    """Verifica se o preço respeita exatamente a grade de tick do WIN (5 pts)."""
    if not math.isfinite(price) or price <= 0.0 or tick_size <= 0.0:
        return False
    scaled = price / tick_size
    return abs(scaled - round(scaled)) <= tol


def classify_tick_flags(flags: int) -> tuple[str, str | None]:
    """Classifica bitmask de flags MT5 de tick WIN; retorna `(classe, motivo_quarentena_ou_None)`.

    Qualquer bitmask ambígua (ex.: BUY e SELL simultâneos, trade sem lado agressor,
    lado agressor sem trade, flags zeradas ou bits desconhecidos) é enviada para quarentena
    em fail-closed (nunca coagida silenciosamente).
    """
    if isinstance(flags, bool) or not isinstance(flags, int) or flags < 0:
        raise ValueError(f"Valor de flags inválido (esperado inteiro >= 0): {flags!r}")

    if (flags & ~KNOWN_ALLOWED_FLAGS_MASK) != 0:
        return ("AMBIGUOUS", "UNKNOWN_FLAG_BITS")

    core = flags & KNOWN_CORE_FLAGS_MASK
    if core == 0:
        return ("AMBIGUOUS", "ZERO_CORE_FLAGS")

    has_bid = bool(core & TICK_FLAG_BID)
    has_ask = bool(core & TICK_FLAG_ASK)
    has_last = bool(core & TICK_FLAG_LAST)
    has_vol = bool(core & TICK_FLAG_VOLUME)
    has_buy = bool(core & TICK_FLAG_BUY)
    has_sell = bool(core & TICK_FLAG_SELL)

    if has_buy and has_sell:
        return ("AMBIGUOUS", "BOTH_BUY_AND_SELL")
    if (has_last or has_vol) and not (has_buy or has_sell):
        return ("AMBIGUOUS", "TRADE_WITHOUT_DIRECTION")
    if (has_buy or has_sell) and not (has_last or has_vol):
        return ("AMBIGUOUS", "DIRECTION_WITHOUT_TRADE")

    is_quote = has_bid or has_ask
    is_trade = has_last or has_vol
    if is_quote and is_trade:
        return ("QUOTE_AND_TRADE_BUY" if has_buy else "QUOTE_AND_TRADE_SELL", None)
    if is_trade:
        return ("TRADE_BUY" if has_buy else "TRADE_SELL", None)
    return ("QUOTE_ONLY", None)


def _clamp_batch_size(batch_size: int) -> int:
    val = int(batch_size)
    if val < 1:
        raise ValueError(f"batch_size inválido ({val}): mínimo 1.")
    return min(val, MAX_SAFE_BATCH_SIZE)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    try:
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _parse_optional_float(raw: Any, *, field_name: str) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f"Campo numérico '{field_name}' não pode ser booleano: {raw!r}")
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"Campo '{field_name}' não finito: {raw!r}")
        return val
    s = str(raw).strip()
    if s == "":
        return None
    val = float(s)
    if not math.isfinite(val):
        raise ValueError(f"Campo '{field_name}' não finito: {raw!r}")
    return val


def _parse_strict_flags(raw: Any) -> int:
    if raw is None or isinstance(raw, bool):
        raise ValueError(f"Flag ausente ou booleana: {raw!r}")
    if isinstance(raw, int):
        if raw < 0:
            raise ValueError(f"Flag negativa: {raw}")
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw) or raw < 0 or raw != int(raw):
            raise ValueError(f"Flag não inteira: {raw!r}")
        return int(raw)
    s = str(raw).strip()
    if not s or not s.isdigit():
        raise ValueError(f"Flag malformada: {raw!r}")
    return int(s)


def _parse_date_time_brt(date_raw: str, time_raw: str) -> tuple[int, str, str]:
    """Converte `<DATE>` (`YYYY.MM.DD`/`YYYY-MM-DD`) e `<TIME>` (`HH:MM:SS[.mmm]`) em `(epoch_ms, iso_brt, hhmmss)`."""
    d_s = date_raw.strip()
    t_s = time_raw.strip()
    if len(d_s) != 10 or len(t_s) < 8:
        raise ValueError(f"Timestamp malformado: date={d_s!r} time={t_s!r}")
    sep_d = d_s[4]
    if sep_d not in (".", "-") or d_s[7] != sep_d:
        raise ValueError(f"Data malformada: {d_s!r}")
    year = int(d_s[0:4])
    month = int(d_s[5:7])
    day = int(d_s[8:10])
    if t_s[2] != ":" or t_s[5] != ":":
        raise ValueError(f"Hora malformada: {t_s!r}")
    hour = int(t_s[0:2])
    minute = int(t_s[3:5])
    second = int(t_s[6:8])
    microsecond = 0
    if len(t_s) > 8:
        if t_s[8] != ".":
            raise ValueError(f"Subsegundos malformados: {t_s!r}")
        frac = t_s[9:]
        if not frac.isdigit() or len(frac) > 6:
            raise ValueError(f"Fração de segundo inválida: {t_s!r}")
        microsecond = int(frac.ljust(6, "0"))
    dt_brt = datetime(year, month, day, hour, minute, second, microsecond, tzinfo=BRT)
    epoch_ms = int(round(dt_brt.timestamp() * 1000.0))
    ms_part = microsecond // 1000
    iso_brt = dt_brt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms_part:03d}-03:00"
    hhmmss = dt_brt.strftime("%H:%M:%S")
    return epoch_ms, iso_brt, hhmmss


def classify_win_session_phase(hhmmss: str) -> tuple[str, bool]:
    """Rotula fase oficial de pregão B3 WIN (`SESSION_WINDOW` / `session_phase`) e sinaliza leilão (`is_auction`).

    - `< 09:00:00`: `PRE_OPEN` (`is_auction=True` na janela de call de abertura `08:55:00..08:59:59`)
    - `09:00:00..18:24:59`: `CONTINUOUS` (`is_auction=False`)
    - `18:25:00..18:32:00`: `CLOSING_CALL_AUCTION` (`is_auction=True`, leilão de fechamento B3)
    - `> 18:32:00`: `POST_CLOSE` (`is_auction=False`)
    """
    t = str(hhmmss or "").strip()[:8]
    if t < WIN_REGULAR_OPEN_BRT:
        return (SESSION_PHASE_PRE_OPEN, t >= WIN_PRE_OPEN_AUCTION_START_BRT)
    if t < WIN_CLOSING_CALL_START_BRT:
        return (SESSION_PHASE_CONTINUOUS, False)
    if t <= WIN_CLOSING_CALL_END_BRT:
        return (SESSION_PHASE_CLOSING_CALL, True)
    return (SESSION_PHASE_POST_CLOSE, False)


def _normalize_clock_tz(raw: str | None) -> str | None:
    if raw is None or str(raw).strip() == "":
        return None
    key = str(raw).strip().upper()
    if key not in _CLOCK_TZ_ALIASES:
        raise ValueError(f"Offset/fuso horário inválido em clock_tz: {raw!r} (permitidos: BRT, America/Sao_Paulo, -03:00, UTC)")
    return _CLOCK_TZ_ALIASES[key]


def _normalize_epoch_mode(raw: str | None) -> str | None:
    if raw is None or str(raw).strip() == "":
        return None
    key = str(raw).strip().upper()
    if key not in _EPOCH_MODE_ALIASES:
        raise ValueError(
            f"epoch_mode inválido: {raw!r} (permitidos: {EPOCH_MODE_MT5_BROKER_BRT}, {EPOCH_MODE_TRUE_UTC}, {EPOCH_MODE_NAIVE_BRT_TEXT})"
        )
    return _EPOCH_MODE_ALIASES[key]


def _read_clock_metadata_from_manifest(manifest_path: Path | None, input_path: Path) -> tuple[str | None, str | None, str | None]:
    """Lê metadados explícitos de relógio (`clock_tz`, `epoch_mode` / `broker_clock_mode`) de manifesto JSON."""
    cand_path: Path | None = manifest_path
    if cand_path is None:
        sibling = input_path.parent / "capture_manifest.json"
        if sibling.is_file():
            cand_path = sibling
    if cand_path is None or not cand_path.is_file():
        return None, None, None
    try:
        data = json.loads(cand_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None, None, str(cand_path)
    if not isinstance(data, dict):
        return None, None, str(cand_path)

    m_tz = data.get("clock_tz")
    m_mode = data.get("epoch_mode") or data.get("broker_clock_mode")
    if m_mode is None and isinstance(data.get("symbols"), dict):
        # Procura entrada correspondente ao nome do arquivo (ex.: WINZ26_ticks.parquet -> WINZ26)
        stem_sym = input_path.name.split("_", 1)[0].upper()
        sym_entry = data["symbols"].get(stem_sym)
        if isinstance(sym_entry, dict) and isinstance(sym_entry.get("ticks"), dict):
            m_mode = sym_entry["ticks"].get("broker_clock_mode") or sym_entry["ticks"].get("epoch_mode")
            m_tz = m_tz or sym_entry["ticks"].get("clock_tz")
    return (str(m_tz) if m_tz is not None else None), (str(m_mode) if m_mode is not None else None), str(cand_path)


def _resolve_and_validate_clock_policy(
    *,
    uses_epoch_col: bool,
    has_iso_text_ts: bool,
    has_date_time_text: bool,
    clock_tz: str | None,
    epoch_mode: str | None,
    embedded_clock_tz: str | None = None,
    embedded_epoch_mode: str | None = None,
    manifest_clock_tz: str | None = None,
    manifest_epoch_mode: str | None = None,
) -> dict[str, Any]:
    """Valida metadados de relógio em fail-closed, impedindo duplo offset UTC->BRT e conflitos."""
    errors: list[tuple[str, str]] = []

    def _safe_tz(val: str | None, src: str) -> str | None:
        try:
            return _normalize_clock_tz(val)
        except ValueError as exc:
            errors.append(("CLOCK_OFFSET_INVALID", f"{src}: {exc}"))
            return None

    def _safe_mode(val: str | None, src: str) -> str | None:
        try:
            return _normalize_epoch_mode(val)
        except ValueError as exc:
            errors.append(("CLOCK_OFFSET_INVALID", f"{src}: {exc}"))
            return None

    arg_tz = _safe_tz(clock_tz, "arg.clock_tz")
    arg_mode = _safe_mode(epoch_mode, "arg.epoch_mode")
    emb_tz = _safe_tz(embedded_clock_tz, "parquet_meta.clock_tz")
    emb_mode = _safe_mode(embedded_epoch_mode, "parquet_meta.epoch_mode")
    man_tz = _safe_tz(manifest_clock_tz, "manifest.clock_tz")
    man_mode = _safe_mode(manifest_epoch_mode, "manifest.epoch_mode")

    # Conflito entre fontes distintas de metadado (caller vs parquet metadata vs manifesto)
    tz_sources = [v for v in (arg_tz, emb_tz, man_tz) if v is not None]
    mode_sources = [v for v in (arg_mode, emb_mode, man_mode) if v is not None]
    if len(set(tz_sources)) > 1:
        errors.append(("CLOCK_METADATA_CONFLICT", f"Conflito entre fontes de clock_tz: {tz_sources}"))
    if len(set(mode_sources)) > 1:
        errors.append(("CLOCK_METADATA_CONFLICT", f"Conflito entre fontes de epoch_mode: {mode_sources}"))

    eff_tz = tz_sources[0] if tz_sources else None
    eff_mode = mode_sources[0] if mode_sources else None

    # Compatibilidade entre clock_tz e epoch_mode
    if eff_tz is not None and eff_mode is not None:
        if eff_mode == EPOCH_MODE_MT5_BROKER_BRT and eff_tz != "BRT":
            errors.append((
                "CLOCK_METADATA_CONFLICT",
                f"Conflito de relógio: epoch_mode={eff_mode} exige clock_tz='BRT' (recebido clock_tz={eff_tz!r}).",
            ))
        elif eff_mode == EPOCH_MODE_TRUE_UTC and eff_tz != "UTC":
            errors.append((
                "CLOCK_METADATA_CONFLICT",
                f"Conflito de relógio: epoch_mode={eff_mode} exige clock_tz='UTC' (recebido clock_tz={eff_tz!r}).",
            ))
        elif eff_mode == EPOCH_MODE_NAIVE_BRT_TEXT and eff_tz != "BRT":
            errors.append((
                "CLOCK_METADATA_CONFLICT",
                f"Conflito de relógio: epoch_mode={eff_mode} exige clock_tz='BRT' (recebido clock_tz={eff_tz!r}).",
            ))

    # Regra fail-closed para arquivos com coluna epoch (`time_msc`/`time`) sem ISO explícito:
    # exige metadado explícito (`clock_tz` ou `epoch_mode`) no manifesto/entrada!
    if uses_epoch_col and not has_iso_text_ts:
        if eff_tz is None and eff_mode is None and not errors:
            errors.append((
                "CLOCK_METADATA_MISSING",
                "Coluna epoch (`time_msc`/`time`) sem metadado explícito de origem do relógio (`clock_tz='BRT'` ou `epoch_mode`). "
                "Fail-closed contra duplo offset UTC->BRT.",
            ))
        elif eff_mode is None and eff_tz is not None:
            eff_mode = EPOCH_MODE_MT5_BROKER_BRT if eff_tz == "BRT" else EPOCH_MODE_TRUE_UTC
        elif eff_tz is None and eff_mode is not None:
            eff_tz = "BRT" if eff_mode in (EPOCH_MODE_MT5_BROKER_BRT, EPOCH_MODE_NAIVE_BRT_TEXT) else "UTC"
    elif has_date_time_text:
        if eff_tz is None:
            eff_tz = "BRT"
        if eff_mode is None:
            eff_mode = EPOCH_MODE_NAIVE_BRT_TEXT
        if eff_tz != "BRT" or eff_mode != EPOCH_MODE_NAIVE_BRT_TEXT:
            errors.append((
                "CLOCK_METADATA_CONFLICT",
                f"CSV MT5 (<DATE>+<TIME>) usa relógio BRT local; conflito com clock_tz={eff_tz!r}/epoch_mode={eff_mode!r}.",
            ))
    elif has_iso_text_ts:
        if eff_tz is None:
            eff_tz = "BRT"
        if eff_mode is None:
            eff_mode = EPOCH_MODE_TRUE_UTC if eff_tz == "UTC" else EPOCH_MODE_MT5_BROKER_BRT

    return {
        "valid": len(errors) == 0,
        "clock_tz": eff_tz,
        "epoch_mode": eff_mode,
        "double_offset_guard_active": True,
        "errors": errors,
    }


def _parse_iso_or_epoch_ts(
    *,
    ts_str: Any = None,
    time_msc: Any = None,
    time_sec: Any = None,
    epoch_mode: str = EPOCH_MODE_MT5_BROKER_BRT,
) -> tuple[int, str, str]:
    """Normaliza timestamp ISO-8601 ou `time_msc`/`time` em `(epoch_ms, iso_brt, hhmmss)` sem duplo offset UTC->BRT.

    - `MT5_BROKER_BRT_PACKED_AS_UTC`: `time_msc` do provedor Rico-PRD já está em BRT empacotado como UTC;
      NÃO aplica subtração `-3h`.
    - `TRUE_UTC_EPOCH`: epoch Unix UTC real -> converte para BRT (`-03:00`).
    - Se ambos `ts_str` (ISO) e `time_msc` estiverem presentes e divergirem (> 1.000 ms, ex.: 3h de duplo offset),
      falha fechado levantando `ValueError('CLOCK_DOUBLE_OFFSET_DETECTED: ...')`.
    """
    iso_parsed: tuple[int, str, str] | None = None
    epoch_parsed: tuple[int, str, str] | None = None

    if ts_str is not None and str(ts_str).strip() != "":
        raw = str(ts_str).strip()
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BRT)
        dt_brt = dt.astimezone(BRT)
        epoch_ms = int(round(dt_brt.timestamp() * 1000.0))
        iso_brt = dt_brt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt_brt.microsecond // 1000:03d}-03:00"
        iso_parsed = (epoch_ms, iso_brt, dt_brt.strftime("%H:%M:%S"))

    raw_ms: float | None = None
    if time_msc is not None and str(time_msc).strip() != "":
        val = float(time_msc)
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"time_msc inválido: {time_msc!r}")
        raw_ms = val
    elif time_sec is not None and str(time_sec).strip() != "":
        val = float(time_sec)
        if not math.isfinite(val) or val <= 0.0:
            raise ValueError(f"time inválido: {time_sec!r}")
        raw_ms = val * 1000.0

    if raw_ms is not None:
        dt_raw = datetime.fromtimestamp(raw_ms / 1000.0, tz=timezone.utc)
        if epoch_mode == EPOCH_MODE_MT5_BROKER_BRT:
            # Rico-PRD empacota relógio local BRT em time_msc como UTC -> NÃO subtrair 3h!
            dt_brt = dt_raw.replace(tzinfo=BRT)
        elif epoch_mode == EPOCH_MODE_TRUE_UTC:
            dt_brt = dt_raw.astimezone(BRT)
        else:
            raise ValueError(f"CLOCK_OFFSET_INVALID: epoch_mode incompatível para coluna epoch: {epoch_mode!r}")
        brt_epoch_ms = int(round(dt_brt.timestamp() * 1000.0))
        iso_brt = dt_brt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt_brt.microsecond // 1000:03d}-03:00"
        epoch_parsed = (brt_epoch_ms, iso_brt, dt_brt.strftime("%H:%M:%S"))

    if iso_parsed is not None and epoch_parsed is not None:
        drift_ms = abs(iso_parsed[0] - epoch_parsed[0])
        if drift_ms > 1_000:
            raise ValueError(
                f"CLOCK_DOUBLE_OFFSET_DETECTED: conflito de {drift_ms} ms entre timestamp ISO "
                f"({iso_parsed[1]}) e epoch {epoch_mode} ({epoch_parsed[1]})."
            )
        return iso_parsed
    if iso_parsed is not None:
        return iso_parsed
    if epoch_parsed is not None:
        return epoch_parsed

    raise ValueError("Timestamp ausente na linha.")


def _detect_format(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        return "parquet"
    if suffix in {".csv", ".tsv", ".txt"}:
        return "csv"
    with path.open("rb") as fh:
        head = fh.read(4)
    if head == _PARQUET_MAGIC:
        return "parquet"
    return "csv"


class _QuarantineWriter:
    """Escritor JSONL em streaming com commit atômico (.tmp -> os.replace) somente se houver quarentena."""

    def __init__(self, target_path: Path | None) -> None:
        self._target = target_path
        self._tmp: Path | None = None
        self._fh: IO[str] | None = None
        self.written_count = 0

    def write(self, record: dict[str, Any]) -> None:
        if self._target is None:
            return
        if self._fh is None:
            self._target.parent.mkdir(parents=True, exist_ok=True)
            self._tmp = self._target.with_name(f".{self._target.name}.tmp")
            self._fh = self._tmp.open("w", encoding="utf-8", newline="\n")
        self._fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.written_count += 1

    def commit(self) -> tuple[str | None, str | None]:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
        if self._target is not None and self._tmp is not None and self._tmp.exists():
            if self.written_count > 0:
                os.replace(self._tmp, self._target)
                return str(self._target), sha256_file_streaming(self._target)
            try:
                self._tmp.unlink()
            except OSError:
                pass
        return None, None

    def abort(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
        if self._tmp is not None and self._tmp.exists():
            try:
                self._tmp.unlink()
            except OSError:
                pass


class _AuditAccumulator:
    """Acumulador O(1) de métricas, erros de corrupção e quarentena em streaming."""

    def __init__(self, *, quarantine_writer: _QuarantineWriter, fail_on_outside_session: bool) -> None:
        self.q_writer = quarantine_writer
        self.fail_on_outside_session = fail_on_outside_session
        self.total_rows = 0
        self.valid_rows = 0
        self.corrupt_rows = 0
        self.quarantined_rows = 0
        self.has_bid_rows = 0
        self.has_ask_rows = 0
        self.has_bbo_rows = 0
        self.has_last_rows = 0
        self.crossed_book_rows = 0
        self.crossed_book_continuous_rows = 0
        self.crossed_book_auction_rows = 0
        self.off_tick_rows = 0
        self.non_positive_price_rows = 0
        self.negative_volume_rows = 0
        self.timestamp_regressions = 0
        self.outside_regular_session_rows = 0
        self.session_phase_counts: Counter[str] = Counter()
        self.auction_rows = 0
        self.opening_call_auction_rows = 0
        self.closing_call_auction_rows = 0
        self.session_reset_excluded_rows = 0
        # Métricas direcionais de fluxo/OFI ESTRITAMENTE do pregão contínuo (exclui leilões, ambíguos e corrupção)
        self.cont_buy_trades = 0
        self.cont_sell_trades = 0
        self.cont_buy_volume = 0.0
        self.cont_sell_volume = 0.0
        self.cont_excluded_auction_rows = 0
        self.cont_excluded_non_continuous_rows = 0
        self.flags_histogram: Counter[str] = Counter()
        self.flag_class_counts: Counter[str] = Counter()
        self.quarantine_reasons: Counter[str] = Counter()
        self.quarantine_sample: list[dict[str, Any]] = []
        self.corruption_errors: list[dict[str, Any]] = []
        self.fatal_failure_codes: list[str] = []
        self.first_timestamp: str | None = None
        self.last_timestamp: str | None = None
        self._prev_epoch_ms: int | None = None

    def add_corruption_error(self, code: str, message: str, *, row_number: int | None = None, preview: str | None = None) -> None:
        if code not in self.fatal_failure_codes:
            self.fatal_failure_codes.append(code)
        if len(self.corruption_errors) < MAX_SAMPLE_ITEMS:
            entry: dict[str, Any] = {
                "code": code,
                "quarantine_category": QUARANTINE_CAT_CORRUPTION,
                "message": message,
            }
            if row_number is not None:
                entry["row_number"] = row_number
            if preview is not None:
                entry["raw_preview"] = preview[:160]
            self.corruption_errors.append(entry)

    def process_row(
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
        raw_preview: str | None = None,
        raw_zero_reset_prices: bool = False,
    ) -> None:
        self.total_rows += 1
        session_phase, is_auction = classify_win_session_phase(hhmmss)

        if self.first_timestamp is None or iso_brt < self.first_timestamp:
            self.first_timestamp = iso_brt
        if self.last_timestamp is None or iso_brt > self.last_timestamp:
            self.last_timestamp = iso_brt

        if self._prev_epoch_ms is not None and epoch_ms < self._prev_epoch_ms:
            self.session_phase_counts[session_phase] += 1
            if is_auction:
                self.auction_rows += 1
                self.cont_excluded_auction_rows += 1
            if session_phase == SESSION_PHASE_CLOSING_CALL:
                self.closing_call_auction_rows += 1
            if session_phase != SESSION_PHASE_CONTINUOUS:
                self.cont_excluded_non_continuous_rows += 1
            self.timestamp_regressions += 1
            self.corrupt_rows += 1
            self.add_corruption_error(
                "TIMESTAMP_REGRESSION",
                f"Regressão de timestamp na linha {row_number}: {epoch_ms} < {self._prev_epoch_ms}",
                row_number=row_number,
                preview=raw_preview,
            )
            self._prev_epoch_ms = epoch_ms
            return
        self._prev_epoch_ms = epoch_ms

        if hhmmss < WIN_REGULAR_OPEN_BRT or hhmmss > WIN_REGULAR_CLOSE_BRT:
            self.outside_regular_session_rows += 1

        try:
            flags_int = _parse_strict_flags(flags_raw)
        except ValueError as exc:
            self.session_phase_counts[session_phase] += 1
            if is_auction:
                self.auction_rows += 1
                self.cont_excluded_auction_rows += 1
            if session_phase == SESSION_PHASE_CLOSING_CALL:
                self.closing_call_auction_rows += 1
            if session_phase != SESSION_PHASE_CONTINUOUS:
                self.cont_excluded_non_continuous_rows += 1
            self.corrupt_rows += 1
            self.add_corruption_error(
                "CORRUPT_ROWS",
                f"Flags inválidas na linha {row_number}: {exc}",
                row_number=row_number,
                preview=raw_preview,
            )
            return

        # Borda 2 (F4): Reset zerado de book MT5 (0/0/0/0.0/0) estritamente em PRE_OPEN ou POST_CLOSE (CSV e Parquet)
        is_zero_session_reset = (
            session_phase in {SESSION_PHASE_PRE_OPEN, SESSION_PHASE_POST_CLOSE}
            and flags_int == 0
            and bid in (None, 0.0)
            and ask in (None, 0.0)
            and last in (None, 0.0)
            and (raw_zero_reset_prices or bid == 0.0 or ask == 0.0 or last == 0.0)
            and volume in (None, 0.0)
        )
        if is_zero_session_reset:
            self.session_phase_counts[session_phase] += 1
            self.cont_excluded_non_continuous_rows += 1
            if is_auction:
                self.auction_rows += 1
                self.cont_excluded_auction_rows += 1
            self.session_reset_excluded_rows += 1
            self.flags_histogram["0"] += 1
            self.flag_class_counts[SESSION_RESET_EXCLUDED_CLASS] += 1
            return

        # Borda 1: Prorrogação do leilão de abertura B3 (09:00:00..09:05:00 BRT) com flag=6 (ou 1030) cruzado,
        # sem trade (`last is None`) e volume zero/ausente -> isola em OPENING_CALL_AUCTION fora de QUARANTINE_CORRUPTION
        is_opening_call_ext = (
            session_phase == SESSION_PHASE_CONTINUOUS
            and WIN_REGULAR_OPEN_BRT <= hhmmss <= WIN_OPENING_CALL_EXTENSION_END_BRT
            and (flags_int & ~KNOWN_ALLOWED_FLAGS_MASK) == 0
            and (flags_int & KNOWN_CORE_FLAGS_MASK) == (TICK_FLAG_BID | TICK_FLAG_ASK)
            and bid is not None
            and ask is not None
            and bid > 0.0
            and ask > 0.0
            and bid > ask
            and last is None
            and (volume is None or volume == 0.0)
        )
        if is_opening_call_ext:
            session_phase = SESSION_PHASE_OPENING_CALL
            is_auction = True

        self.session_phase_counts[session_phase] += 1
        if is_auction:
            self.auction_rows += 1
            self.cont_excluded_auction_rows += 1
        if session_phase == SESSION_PHASE_OPENING_CALL:
            self.opening_call_auction_rows += 1
        if session_phase == SESSION_PHASE_CLOSING_CALL:
            self.closing_call_auction_rows += 1
        if session_phase != SESSION_PHASE_CONTINUOUS:
            self.cont_excluded_non_continuous_rows += 1

        # Pelo menos um preço válido deve existir (bid, ask ou last)
        if bid is None and ask is None and last is None:
            self.corrupt_rows += 1
            self.add_corruption_error(
                "CORRUPT_ROWS",
                f"Linha {row_number} sem preço (bid/ask/last ausentes).",
                row_number=row_number,
                preview=raw_preview,
            )
            return

        # Preços não positivos (<= 0)
        for pname, pval in (("bid", bid), ("ask", ask), ("last", last)):
            if pval is not None and pval <= 0.0:
                self.non_positive_price_rows += 1
                self.corrupt_rows += 1
                self.add_corruption_error(
                    "NON_POSITIVE_PRICE",
                    f"Preço {pname} <= 0 na linha {row_number}: {pval}",
                    row_number=row_number,
                    preview=raw_preview,
                )
                return

        if bid is not None:
            self.has_bid_rows += 1
        if ask is not None:
            self.has_ask_rows += 1
        if bid is not None and ask is not None:
            self.has_bbo_rows += 1
            if bid > ask:
                self.crossed_book_rows += 1
                if is_auction:
                    # Em leilão B3 (OPENING_CALL_AUCTION / CLOSING_CALL_AUCTION), bid > ask é separado de QUARANTINE_CORRUPTION
                    self.crossed_book_auction_rows += 1
                else:
                    self.crossed_book_continuous_rows += 1
                    self.corrupt_rows += 1
                    self.add_corruption_error(
                        "CROSSED_BOOK",
                        f"Book cruzado em pregão não-leilão ({session_phase}) na linha {row_number}: bid={bid} > ask={ask}",
                        row_number=row_number,
                        preview=raw_preview,
                    )
                    return
        if last is not None:
            self.has_last_rows += 1

        # Grade oficial de tick WIN (5 pts)
        for pname, pval in (("bid", bid), ("ask", ask), ("last", last)):
            if pval is not None and not is_on_win_tick_grid(pval):
                self.off_tick_rows += 1
                self.corrupt_rows += 1
                self.add_corruption_error(
                    "OFF_TICK_GRID",
                    f"Preço {pname} fora da grade de tick WIN (5 pts) na linha {row_number}: {pval}",
                    row_number=row_number,
                    preview=raw_preview,
                )
                return

        if volume is not None and volume < 0.0:
            self.negative_volume_rows += 1
            self.corrupt_rows += 1
            self.add_corruption_error(
                "NEGATIVE_VOLUME",
                f"Volume negativo na linha {row_number}: {volume}",
                row_number=row_number,
                preview=raw_preview,
            )
            return

        self.flags_histogram[str(flags_int)] += 1
        flag_class, q_reason = classify_tick_flags(flags_int)
        self.flag_class_counts[flag_class] += 1

        if q_reason is not None:
            self.quarantined_rows += 1
            self.quarantine_reasons[q_reason] += 1
            q_rec = {
                "row_number": row_number,
                "quarantine_category": QUARANTINE_CAT_MICROSTRUCTURE_AMBIGUOUS,
                "reason": q_reason,
                "flags": flags_int,
                "timestamp_brt": iso_brt,
                "session_phase": session_phase,
                "is_auction": is_auction,
                "bid": bid,
                "ask": ask,
                "last": last,
                "volume": volume,
            }
            if raw_preview is not None:
                q_rec["raw_preview"] = raw_preview[:160]
            self.q_writer.write(q_rec)
            if len(self.quarantine_sample) < MAX_SAMPLE_ITEMS:
                self.quarantine_sample.append(q_rec)
            return

        # Métrica direcional de fluxo/OFI estritamente restrita ao pregão contínuo (exclui leilões e flags ambíguas)
        if session_phase == SESSION_PHASE_CONTINUOUS and not is_auction:
            vol_eff = float(volume) if volume is not None else 0.0
            if flag_class in ("TRADE_BUY", "QUOTE_AND_TRADE_BUY"):
                self.cont_buy_trades += 1
                self.cont_buy_volume += vol_eff
            elif flag_class in ("TRADE_SELL", "QUOTE_AND_TRADE_SELL"):
                self.cont_sell_trades += 1
                self.cont_sell_volume += vol_eff

        self.valid_rows += 1


def _normalize_col_name(col: str) -> str:
    return col.strip().strip("<>").strip().lower()


def _audit_csv_stream(
    path: Path,
    acc: _AuditAccumulator,
    *,
    batch_size: int,
    clock_tz: str | None = None,
    epoch_mode: str | None = None,
    manifest_clock_tz: str | None = None,
    manifest_epoch_mode: str | None = None,
    explicit_clock_manifest: bool = False,
) -> tuple[float, dict[str, Any]]:
    peak_rss_mb = hardware_budget.get_process_rss_mb()
    clock_info: dict[str, Any] = {
        "valid": False,
        "clock_tz": clock_tz,
        "epoch_mode": epoch_mode,
        "double_offset_guard_active": True,
        "errors": [],
    }

    with path.open("rb") as fh:
        header_raw = fh.readline()
        if not header_raw:
            acc.add_corruption_error("EMPTY_FILE", "Arquivo CSV vazio (0 bytes).")
            return peak_rss_mb, clock_info
        if b"\x00" in header_raw:
            acc.add_corruption_error("CORRUPT_ENCODING", "Bytes NUL detectados no cabeçalho do arquivo CSV.")
            return peak_rss_mb, clock_info
        try:
            header_text = header_raw.decode("utf-8-sig").strip("\r\n")
        except UnicodeDecodeError as exc:
            acc.add_corruption_error("CORRUPT_ENCODING", f"Cabeçalho com encoding UTF-8 inválido: {exc}")
            return peak_rss_mb, clock_info

        if not header_text.strip():
            acc.add_corruption_error("EMPTY_FILE", "Cabeçalho CSV vazio.")
            return peak_rss_mb, clock_info

        if "\t" in header_text:
            delimiter = "\t"
        elif ";" in header_text:
            delimiter = ";"
        else:
            delimiter = ","

        raw_cols = [c.strip() for c in header_text.split(delimiter)]
        norm_cols = [_normalize_col_name(c) for c in raw_cols]
        col_idx = {name: i for i, name in enumerate(norm_cols)}
        expected_ncols = len(raw_cols)

        has_date_time = "date" in col_idx and "time" in col_idx
        has_iso_text = any(k in col_idx for k in ("timestamp_brt", "timestamp_utc"))
        has_epoch_col = ("time_msc" in col_idx) or ("time" in col_idx and not has_date_time)
        has_single_ts = has_iso_text or has_epoch_col
        has_price = any(k in col_idx for k in ("last", "bid", "ask"))
        has_flags = "flags" in col_idx

        missing: list[str] = []
        if not (has_date_time or has_single_ts):
            missing.append("timestamp(<DATE>+<TIME>|timestamp_brt|timestamp_utc|time_msc)")
        if not has_price:
            missing.append("price(<LAST>|<BID>|<ASK>)")
        if not has_flags:
            missing.append("flags(<FLAGS>)")
        if missing:
            acc.add_corruption_error(
                "MISSING_REQUIRED_COLUMNS",
                f"Colunas obrigatórias ausentes no CSV: {', '.join(missing)}",
            )
            return peak_rss_mb, clock_info

        # F6: ignora capture_manifest.json irmão auto-descoberto quando CSV tem timestamp textual explícito (<DATE>+<TIME> ou ISO)
        use_man_clock = explicit_clock_manifest or (has_epoch_col and not has_date_time and not has_iso_text)
        clock_info = _resolve_and_validate_clock_policy(
            uses_epoch_col=has_epoch_col,
            has_iso_text_ts=has_iso_text,
            has_date_time_text=has_date_time,
            clock_tz=clock_tz,
            epoch_mode=epoch_mode,
            manifest_clock_tz=(manifest_clock_tz if use_man_clock else None),
            manifest_epoch_mode=(manifest_epoch_mode if use_man_clock else None),
        )
        if not clock_info["valid"]:
            for err_code, err_msg in clock_info["errors"]:
                acc.add_corruption_error(err_code, err_msg)
            return peak_rss_mb, clock_info
        eff_epoch_mode = str(clock_info["epoch_mode"])

        idx_date = col_idx.get("date")
        idx_time = col_idx.get("time")
        idx_ts_brt = col_idx.get("timestamp_brt")
        idx_ts_utc = col_idx.get("timestamp_utc")
        idx_time_msc = col_idx.get("time_msc")
        idx_bid = col_idx.get("bid")
        idx_ask = col_idx.get("ask")
        idx_last = col_idx.get("last")
        idx_vol_real = col_idx.get("volume_real")
        idx_vol = col_idx.get("volume")
        idx_flags = col_idx["flags"]

        data_row_idx = 0
        for file_line_no, raw_line in enumerate(fh, start=2):
            if b"\x00" in raw_line:
                acc.corrupt_rows += 1
                acc.add_corruption_error(
                    "CORRUPT_ENCODING",
                    f"Bytes NUL detectados na linha {file_line_no}.",
                    row_number=file_line_no,
                )
                break
            try:
                line = raw_line.decode("utf-8").strip("\r\n")
            except UnicodeDecodeError as exc:
                acc.corrupt_rows += 1
                acc.add_corruption_error(
                    "CORRUPT_ENCODING",
                    f"Encoding UTF-8 corrompido na linha {file_line_no}: {exc}",
                    row_number=file_line_no,
                )
                break

            if not line.strip():
                continue

            data_row_idx += 1
            parts = line.split(delimiter)
            if len(parts) != expected_ncols:
                acc.total_rows += 1
                acc.corrupt_rows += 1
                acc.add_corruption_error(
                    "CORRUPT_ROWS",
                    f"Linha {file_line_no} truncada/malformada: esperado {expected_ncols} colunas, recebido {len(parts)}.",
                    row_number=file_line_no,
                    preview=line,
                )
                continue

            try:
                if has_date_time:
                    epoch_ms, iso_brt, hhmmss = _parse_date_time_brt(parts[idx_date], parts[idx_time])  # type: ignore[index]
                else:
                    epoch_ms, iso_brt, hhmmss = _parse_iso_or_epoch_ts(
                        ts_str=(parts[idx_ts_brt] if idx_ts_brt is not None else (parts[idx_ts_utc] if idx_ts_utc is not None else None)),
                        time_msc=(parts[idx_time_msc] if idx_time_msc is not None else None),
                        time_sec=(parts[idx_time] if idx_time is not None else None),
                        epoch_mode=eff_epoch_mode,
                    )
                bid = _parse_optional_float(parts[idx_bid], field_name="bid") if idx_bid is not None else None
                ask = _parse_optional_float(parts[idx_ask], field_name="ask") if idx_ask is not None else None
                last = _parse_optional_float(parts[idx_last], field_name="last") if idx_last is not None else None
                vr = _parse_optional_float(parts[idx_vol_real], field_name="volume_real") if idx_vol_real is not None else None
                vi = _parse_optional_float(parts[idx_vol], field_name="volume") if idx_vol is not None else None
                volume = vr if (vr is not None and vr > 0.0) else (vi if vi is not None else vr)
            except ValueError as exc:
                acc.total_rows += 1
                acc.corrupt_rows += 1
                err_code = "CLOCK_DOUBLE_OFFSET_DETECTED" if "CLOCK_DOUBLE_OFFSET_DETECTED" in str(exc) else "CORRUPT_ROWS"
                acc.add_corruption_error(
                    err_code,
                    f"Erro de parse na linha {file_line_no}: {exc}",
                    row_number=file_line_no,
                    preview=line,
                )
                continue

            acc.process_row(
                row_number=file_line_no,
                epoch_ms=epoch_ms,
                iso_brt=iso_brt,
                hhmmss=hhmmss,
                bid=bid,
                ask=ask,
                last=last,
                volume=volume,
                flags_raw=parts[idx_flags],
                raw_preview=line,
            )

            if data_row_idx % batch_size == 0:
                hardware_budget.enforce_memory_budget(context="audit_win_ticks_stream:csv_batch")
                peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())

    if acc.total_rows == 0 and not acc.fatal_failure_codes:
        acc.add_corruption_error("NO_DATA_ROWS", "Arquivo CSV contém apenas cabeçalho (0 linhas de dados).")
    return peak_rss_mb, clock_info


def _audit_parquet_stream(
    path: Path,
    acc: _AuditAccumulator,
    *,
    batch_size: int,
    clock_tz: str | None = None,
    epoch_mode: str | None = None,
    manifest_clock_tz: str | None = None,
    manifest_epoch_mode: str | None = None,
    explicit_clock_manifest: bool = False,
) -> tuple[float, dict[str, Any]]:
    peak_rss_mb = hardware_budget.get_process_rss_mb()
    clock_info: dict[str, Any] = {
        "valid": False,
        "clock_tz": clock_tz,
        "epoch_mode": epoch_mode,
        "double_offset_guard_active": True,
        "errors": [],
    }
    try:
        pf = pq.ParquetFile(path)
    except (pa.ArrowInvalid, pa.ArrowIOError, OSError, ValueError) as exc:
        acc.add_corruption_error("CORRUPT_PARQUET", f"Falha ao abrir arquivo Parquet corrompido: {exc}")
        return peak_rss_mb, clock_info

    schema_names = list(pf.schema_arrow.names)
    col_map = {_normalize_col_name(c): c for c in schema_names}

    # Extrai metadados opcionais de relógio embutidos no schema Parquet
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
    has_ts = has_iso_text or has_epoch_col
    has_price = any(k in col_map for k in ("last", "bid", "ask"))
    has_flags = "flags" in col_map
    missing: list[str] = []
    if not has_ts:
        missing.append("timestamp(timestamp_brt|timestamp_utc|time_msc|time)")
    if not has_price:
        missing.append("price(last|bid|ask)")
    if not has_flags:
        missing.append("flags")
    if missing:
        acc.add_corruption_error(
            "MISSING_REQUIRED_COLUMNS",
            f"Colunas obrigatórias ausentes no Parquet: {', '.join(missing)}",
        )
        return peak_rss_mb, clock_info

    clock_info = _resolve_and_validate_clock_policy(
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
        for err_code, err_msg in clock_info["errors"]:
            acc.add_corruption_error(err_code, err_msg)
        return peak_rss_mb, clock_info
    eff_epoch_mode = str(clock_info["epoch_mode"])

    col_ts_brt = col_map.get("timestamp_brt")
    col_ts_utc = col_map.get("timestamp_utc")
    col_time_msc = col_map.get("time_msc")
    col_time = col_map.get("time")
    col_bid = col_map.get("bid")
    col_ask = col_map.get("ask")
    col_last = col_map.get("last")
    col_vol_real = col_map.get("volume_real")
    col_vol = col_map.get("volume")
    col_flags = col_map["flags"]

    selected_cols = list(dict.fromkeys(
        c for c in (col_ts_brt, col_ts_utc, col_time_msc, col_time, col_bid, col_ask, col_last, col_vol_real, col_vol, col_flags)
        if c is not None
    ))

    row_no = 0
    try:
        for batch in pf.iter_batches(batch_size=batch_size, columns=selected_cols):
            data = batch.to_pydict()
            n = batch.num_rows
            for i in range(n):
                row_no += 1
                try:
                    epoch_ms, iso_brt, hhmmss = _parse_iso_or_epoch_ts(
                        ts_str=(data[col_ts_brt][i] if col_ts_brt else (data[col_ts_utc][i] if col_ts_utc else None)),
                        time_msc=(data[col_time_msc][i] if col_time_msc else None),
                        time_sec=(data[col_time][i] if col_time else None),
                        epoch_mode=eff_epoch_mode,
                    )
                    bid_raw = _parse_optional_float(data[col_bid][i], field_name="bid") if col_bid else None
                    ask_raw = _parse_optional_float(data[col_ask][i], field_name="ask") if col_ask else None
                    last_raw = _parse_optional_float(data[col_last][i], field_name="last") if col_last else None
                    vr = _parse_optional_float(data[col_vol_real][i], field_name="volume_real") if col_vol_real else None
                    vi = _parse_optional_float(data[col_vol][i], field_name="volume") if col_vol else None
                    volume = vr if (vr is not None and vr > 0.0) else (vi if vi is not None else vr)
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
                    acc.total_rows += 1
                    acc.corrupt_rows += 1
                    err_code = "CLOCK_DOUBLE_OFFSET_DETECTED" if "CLOCK_DOUBLE_OFFSET_DETECTED" in str(exc) else "CORRUPT_ROWS"
                    acc.add_corruption_error(
                        err_code,
                        f"Erro de parse no Parquet linha {row_no}: {exc}",
                        row_number=row_no,
                    )
                    continue

                acc.process_row(
                    row_number=row_no,
                    epoch_ms=epoch_ms,
                    iso_brt=iso_brt,
                    hhmmss=hhmmss,
                    bid=bid,
                    ask=ask,
                    last=last,
                    volume=volume,
                    flags_raw=data[col_flags][i],
                    raw_zero_reset_prices=raw_zero_reset_prices,
                )
            hardware_budget.enforce_memory_budget(context="audit_win_ticks_stream:parquet_batch")
            peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())
    except (pa.ArrowInvalid, pa.ArrowIOError, OSError, ValueError) as exc:
        acc.add_corruption_error("CORRUPT_PARQUET", f"Erro de leitura em streaming no Parquet: {exc}")
        return peak_rss_mb, clock_info

    if acc.total_rows == 0 and not acc.fatal_failure_codes:
        acc.add_corruption_error("NO_DATA_ROWS", "Arquivo Parquet sem linhas de dados.")
    return peak_rss_mb, clock_info


def audit_win_ticks_stream(
    input_path: str | Path,
    *,
    symbol: str = WIN_SYMBOL,
    report_path: str | Path | None = None,
    quarantine_path: str | Path | None = None,
    expected_sha256: str | None = None,
    clock_tz: str | None = None,
    epoch_mode: str | None = None,
    clock_manifest_path: str | Path | None = None,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_quarantined_rows: int = 0,
    fail_on_outside_session: bool = False,
) -> dict[str, Any]:
    """Audita arquivo de ticks WIN (CSV/TSV ou Parquet) em streaming com SHA-256, quarentena fail-closed e relatório JSON.

    Nunca modifica o arquivo de entrada e mantém permanentemente:
    `orders_enabled=False`, `entry_permitted=False`, `fail_closed=True`, `operational_decision="AGUARDAR"`, `seed=42`.
    """
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget(context="audit_win_ticks_stream:start")

    # F3: bloqueia imediatamente qualquer contrato diferente de WIN (ex.: WDO / SINACOR) antes de ler ou gravar
    sym_norm = str(symbol or "").strip().upper()
    if sym_norm != WIN_SYMBOL:
        raise ValueError(
            f"Contrato '{symbol}' bloqueado em fail-closed neste auditor (apenas WIN permitido; bloqueio WDO/SINACOR)."
        )

    eff_batch = _clamp_batch_size(batch_size)
    if int(chunk_bytes) < 64:
        raise ValueError(f"chunk_bytes inválido ({chunk_bytes}): mínimo 64.")
    # F2: proíbe relaxar quarentena de flags ambíguas em fail-closed
    if int(max_quarantined_rows) != 0:
        raise ValueError(
            f"max_quarantined_rows={max_quarantined_rows} proibido em modo fail-closed "
            "(quarentena estrita exige max_quarantined_rows == 0)."
        )

    t0 = time.perf_counter()
    in_path = Path(input_path)
    q_target = Path(quarantine_path) if quarantine_path is not None else None
    r_target = Path(report_path) if report_path is not None else None
    c_manifest = Path(clock_manifest_path) if clock_manifest_path is not None else None

    q_writer = _QuarantineWriter(q_target)
    acc = _AuditAccumulator(quarantine_writer=q_writer, fail_on_outside_session=bool(fail_on_outside_session))

    file_format = "unknown"
    size_bytes = 0
    file_sha256: str | None = None
    sha256_match: bool | None = None
    peak_rss_mb = hardware_budget.get_process_rss_mb()
    clock_info: dict[str, Any] = {
        "valid": False,
        "clock_tz": clock_tz,
        "epoch_mode": epoch_mode,
        "double_offset_guard_active": True,
        "errors": [],
    }
    manifest_src: str | None = None

    try:
        if not in_path.exists() or not in_path.is_file():
            acc.add_corruption_error("FILE_NOT_FOUND", f"Arquivo de ticks não encontrado: {in_path}")
        else:
            size_bytes = in_path.stat().st_size
            file_sha256 = sha256_file_streaming(in_path, chunk_bytes=int(chunk_bytes))
            if expected_sha256 is not None:
                exp_clean = str(expected_sha256).strip().lower()
                sha256_match = (file_sha256 == exp_clean)
                if not sha256_match:
                    acc.add_corruption_error(
                        "SHA256_MISMATCH",
                        f"SHA-256 divergente: esperado={exp_clean}, obtido={file_sha256}",
                    )

            man_tz, man_mode, manifest_src = _read_clock_metadata_from_manifest(c_manifest, in_path)
            if size_bytes == 0:
                acc.add_corruption_error("EMPTY_FILE", "Arquivo de ticks vazio (0 bytes).")
            else:
                file_format = _detect_format(in_path)
                if file_format == "parquet":
                    rss_p, clock_info = _audit_parquet_stream(
                        in_path,
                        acc,
                        batch_size=eff_batch,
                        clock_tz=clock_tz,
                        epoch_mode=epoch_mode,
                        manifest_clock_tz=man_tz,
                        manifest_epoch_mode=man_mode,
                    )
                    peak_rss_mb = max(peak_rss_mb, rss_p)
                else:
                    rss_c, clock_info = _audit_csv_stream(
                        in_path,
                        acc,
                        batch_size=eff_batch,
                        clock_tz=clock_tz,
                        epoch_mode=epoch_mode,
                        manifest_clock_tz=man_tz,
                        manifest_epoch_mode=man_mode,
                        explicit_clock_manifest=(c_manifest is not None),
                    )
                    peak_rss_mb = max(peak_rss_mb, rss_c)

        q_file_out, q_file_sha = q_writer.commit()
    except Exception:
        q_writer.abort()
        raise

    failure_reasons: list[str] = list(acc.fatal_failure_codes)
    quarantine_triggered = acc.quarantined_rows > int(max_quarantined_rows)
    if quarantine_triggered and "AMBIGUOUS_FLAGS_QUARANTINED" not in failure_reasons:
        failure_reasons.append("AMBIGUOUS_FLAGS_QUARANTINED")
    if fail_on_outside_session and acc.outside_regular_session_rows > 0:
        if "OUTSIDE_REGULAR_SESSION" not in failure_reasons:
            failure_reasons.append("OUTSIDE_REGULAR_SESSION")

    corrupted = bool(acc.corrupt_rows > 0 or len(acc.fatal_failure_codes) > 0)
    passed = (len(failure_reasons) == 0) and (acc.total_rows > 0) and (not corrupted) and (not quarantine_triggered)
    status = "PASS" if passed else "FAIL"

    elapsed_sec = round(time.perf_counter() - t0, 4)
    peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())
    quarantine_rate = round(acc.quarantined_rows / acc.total_rows, 6) if acc.total_rows > 0 else 0.0

    report: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "status": status,
        "verdict": status,
        "passed": passed,
        "quarantine_ratio": quarantine_rate,
        "failure_reasons": failure_reasons,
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
            "read_only_input": True,
            "clock_tz": clock_info.get("clock_tz"),
            "epoch_mode": clock_info.get("epoch_mode"),
            "clock_manifest_source": manifest_src,
            "double_offset_guard_active": True,
            "contract": {
                "symbol": WIN_SYMBOL,
                "point_value_brl": WIN_POINT_VALUE_BRL,
                "tick_size_points": WIN_TICK_SIZE_POINTS,
                "tick_value_brl": WIN_TICK_VALUE_BRL,
                "session_brt": [WIN_REGULAR_OPEN_BRT[:5], WIN_REGULAR_CLOSE_BRT[:5]],
                "closing_call_brt": [WIN_CLOSING_CALL_START_BRT[:5], WIN_CLOSING_CALL_END_BRT[:5]],
            },
        },
        "file": {
            "path": str(in_path),
            "file_name": in_path.name,
            "format": file_format,
            "size_bytes": size_bytes,
            "sha256": file_sha256,
            "expected_sha256": expected_sha256.strip().lower() if expected_sha256 else None,
            "sha256_match": sha256_match,
        },
        "metrics": {
            "total_rows": acc.total_rows,
            "valid_rows": acc.valid_rows,
            "corrupt_rows": acc.corrupt_rows,
            "quarantined_rows": acc.quarantined_rows,
            "quarantine_rate": quarantine_rate,
            "quarantine_ratio": quarantine_rate,
            "has_bid_rows": acc.has_bid_rows,
            "has_ask_rows": acc.has_ask_rows,
            "has_bbo_rows": acc.has_bbo_rows,
            "has_last_rows": acc.has_last_rows,
            "crossed_book_rows": acc.crossed_book_rows,
            "crossed_book_continuous_rows": acc.crossed_book_continuous_rows,
            "crossed_book_auction_rows": acc.crossed_book_auction_rows,
            "off_tick_rows": acc.off_tick_rows,
            "non_positive_price_rows": acc.non_positive_price_rows,
            "negative_volume_rows": acc.negative_volume_rows,
            "timestamp_regressions": acc.timestamp_regressions,
            "outside_regular_session_rows": acc.outside_regular_session_rows,
            "session_phase_counts": dict(sorted(acc.session_phase_counts.items())),
            "auction_rows": acc.auction_rows,
            "opening_call_auction_rows": acc.opening_call_auction_rows,
            "closing_call_auction_rows": acc.closing_call_auction_rows,
            "session_reset_excluded_rows": acc.session_reset_excluded_rows,
            "continuous_directional_flow": {
                "eligible_trade_rows": acc.cont_buy_trades + acc.cont_sell_trades,
                "buy_trades": acc.cont_buy_trades,
                "sell_trades": acc.cont_sell_trades,
                "buy_volume": round(acc.cont_buy_volume, 4),
                "sell_volume": round(acc.cont_sell_volume, 4),
                "net_volume_delta": round(acc.cont_buy_volume - acc.cont_sell_volume, 4),
                "excluded_auction_rows": acc.cont_excluded_auction_rows,
                "excluded_non_continuous_rows": acc.cont_excluded_non_continuous_rows,
                "excluded_ambiguous_flag_rows": acc.quarantined_rows,
                "excluded_corrupt_rows": acc.corrupt_rows,
            },
            "flags_histogram": dict(sorted(acc.flags_histogram.items())),
            "flag_class_counts": dict(sorted(acc.flag_class_counts.items())),
            "first_timestamp_brt": acc.first_timestamp,
            "last_timestamp_brt": acc.last_timestamp,
        },
        "session_windows": {
            "by_phase": dict(sorted(acc.session_phase_counts.items())),
            "auction_rows": acc.auction_rows,
            "opening_call_auction_rows": acc.opening_call_auction_rows,
            "closing_call_auction_rows": acc.closing_call_auction_rows,
            "session_reset_excluded_rows": acc.session_reset_excluded_rows,
            "crossed_book_auction_rows": acc.crossed_book_auction_rows,
            "auction_excluded_from_continuous_flow": True,
        },
        "quarantine": {
            "fail_closed": True,
            "triggered": quarantine_triggered,
            "quarantined_rows": acc.quarantined_rows,
            "quarantine_ratio": quarantine_rate,
            "max_allowed_quarantined_rows": int(max_quarantined_rows),
            "quarantine_file": q_file_out,
            "quarantine_file_sha256": q_file_sha,
            "reasons": dict(sorted(acc.quarantine_reasons.items())),
            "sample": acc.quarantine_sample,
        },
        "quarantine_classification": {
            QUARANTINE_CAT_CORRUPTION: {
                "rows": acc.corrupt_rows,
                "triggered": corrupted,
                "codes": list(acc.fatal_failure_codes),
            },
            QUARANTINE_CAT_MICROSTRUCTURE_AMBIGUOUS: {
                "rows": acc.quarantined_rows,
                "triggered": quarantine_triggered,
                "reasons": dict(sorted(acc.quarantine_reasons.items())),
                "auction_rows_tagged": acc.auction_rows,
                "auction_crossed_book_rows": acc.crossed_book_auction_rows,
            },
        },
        "corruption": {
            "corrupted": corrupted,
            "corrupt_rows": acc.corrupt_rows,
            "errors": acc.corruption_errors,
        },
        "hardware": {
            "chunk_bytes": int(chunk_bytes),
            "batch_size": eff_batch,
            "peak_rss_mb": round(peak_rss_mb, 3),
            "ram_budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
            "elapsed_sec": elapsed_sec,
        },
    }
    report["manifest_sha256"] = research_ledger.compute_tick_audit_manifest_sha256(report)

    if r_target is not None:
        _atomic_write_json(r_target, report)

    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Auditor em streaming de ticks WIN (SHA-256, quarentena fail-closed de flags ambíguas e relatório JSON)."
    )
    parser.add_argument("input_path", type=Path, help="Caminho do arquivo de ticks WIN (CSV/TSV MT5 ou Parquet)")
    parser.add_argument("--report-out", type=Path, default=None, help="Caminho de saída para o relatório JSON pass/fail")
    parser.add_argument(
        "--quarantine-out",
        type=Path,
        default=None,
        help="Caminho JSONL para gravar linhas com flags ambíguas em quarentena",
    )
    parser.add_argument("--expected-sha256", type=str, default=None, help="SHA-256 esperado do arquivo de entrada")
    parser.add_argument("--clock-tz", type=str, default=None, help="Origem explícita do relógio (ex.: BRT, UTC)")
    parser.add_argument(
        "--epoch-mode",
        type=str,
        default=None,
        help="Modo explícito de epoch (`MT5_BROKER_BRT_PACKED_AS_UTC` ou `TRUE_UTC_EPOCH`)",
    )
    parser.add_argument("--clock-manifest", type=Path, default=None, help="Manifesto JSON opcional com metadado de relógio")
    parser.add_argument("--chunk-bytes", type=int, default=DEFAULT_CHUNK_BYTES, help="Tamanho de bloco SHA-256 em bytes")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help="Tamanho de lote em streaming (<= 50000)")
    parser.add_argument(
        "--max-quarantined-rows",
        type=int,
        default=0,
        help="Máximo tolerado de linhas em quarentena (padrão 0 = fail-closed estrito)",
    )
    parser.add_argument(
        "--fail-on-outside-session",
        action="store_true",
        help="Falha também se houver ticks fora do pregão regular B3 WIN (09:00-18:25 BRT)",
    )
    parser.add_argument(
        "--record-run-ledger",
        action="store_true",
        help="Vincula manifest_sha256, status e quarantine_ratio ao ledger append-only de runs (SQLite + JSONL)",
    )
    parser.add_argument("--symbol", type=str, default=WIN_SYMBOL, choices=["WIN", "WDO"], help="Contrato B3 alvo (WDO bloqueado fail-closed)")
    parser.add_argument("--broker", type=str, default="inter", help="Corretora para verificação SINACOR (ex.: inter)")
    parser.add_argument("--hypothesis-id", type=str, default="", help="Identificador opcional da hipótese vinculada")
    parser.add_argument("--force-rerun", action="store_true", help="Força re-execução somente se o manifesto estiver íntegro e PASS")
    parser.add_argument("--run-ledger-jsonl", type=Path, default=None, help="Caminho do espelho JSONL append-only do ledger de runs")
    args = parser.parse_args(argv)

    # F2 & F3: rejeita imediatamente em fail-closed antes de auditar ou gravar relatório
    if str(args.symbol or "").strip().upper() != WIN_SYMBOL:
        safety.assert_runtime_safety_locks()
        blocked_payload = {
            "schema": SCHEMA_VERSION,
            "status": "FAIL",
            "verdict": "FAIL",
            "passed": False,
            "failure_reasons": ["WDO_CONTRACT_BLOCKED_FAIL_CLOSED"],
            "symbol": str(args.symbol).strip().upper(),
            "seed": PRUMO_SEED,
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
            "operational_decision": "AGUARDAR",
            "error": f"Contrato '{args.symbol}' bloqueado em fail-closed antes da auditoria (bloqueio WDO/SINACOR).",
        }
        print(json.dumps(blocked_payload, indent=2, ensure_ascii=False))
        return 1

    if int(args.max_quarantined_rows) != 0:
        safety.assert_runtime_safety_locks()
        blocked_q = {
            "schema": SCHEMA_VERSION,
            "status": "FAIL",
            "verdict": "FAIL",
            "passed": False,
            "failure_reasons": ["MAX_QUARANTINED_ROWS_NONZERO_FORBIDDEN_FAIL_CLOSED"],
            "seed": PRUMO_SEED,
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
            "operational_decision": "AGUARDAR",
            "error": (
                f"--max-quarantined-rows={args.max_quarantined_rows} proibido em modo fail-closed "
                "(quarentena estrita de flags ambíguas exige 0)."
            ),
        }
        print(json.dumps(blocked_q, indent=2, ensure_ascii=False))
        return 1

    report = audit_win_ticks_stream(
        args.input_path,
        symbol=args.symbol,
        report_path=args.report_out,
        quarantine_path=args.quarantine_out,
        expected_sha256=args.expected_sha256,
        clock_tz=args.clock_tz,
        epoch_mode=args.epoch_mode,
        clock_manifest_path=args.clock_manifest,
        chunk_bytes=args.chunk_bytes,
        batch_size=args.batch_size,
        max_quarantined_rows=args.max_quarantined_rows,
        fail_on_outside_session=bool(args.fail_on_outside_session),
    )
    if args.record_run_ledger:
        run_entry = research_ledger.record_win_tick_run(
            symbol=args.symbol,
            broker=args.broker,
            seed=PRUMO_SEED,
            hypothesis_id=args.hypothesis_id,
            audit_report=report,
            force_rerun=bool(args.force_rerun),
            jsonl_path=args.run_ledger_jsonl,
        )
        # F7: preserva imutabilidade do JSON auditado em --report-out; grava entrada de ledger em arquivo lateral
        if args.report_out is not None:
            sidecar = args.report_out.with_name(f"{args.report_out.stem}.ledger_entry.json")
            _atomic_write_json(sidecar, run_entry)
        stdout_payload = {**report, "run_ledger_entry": run_entry}
        print(json.dumps(stdout_payload, indent=2, ensure_ascii=False))
        return 0 if (report["passed"] and run_entry["promotion_allowed"]) else 1

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
