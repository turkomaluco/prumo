from __future__ import annotations

import ast
import csv
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

BRT = timezone(timedelta(hours=-3))
SCHEMA_VERSION = "prumo.io.session.v1"


def parse_time_brt(raw: str) -> datetime:
    val = (raw or "").strip()
    if not val:
        raise ValueError("time_brt vazio")
    try:
        return datetime.strptime(val, "%Y.%m.%d %H:%M").replace(tzinfo=BRT)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
    except ValueError as e:
        raise ValueError(f"Formato invalido: {raw!r}") from e
    if dt.utcoffset() is None:
        raise ValueError(f"ISO sem fuso rejeitado: {raw!r}")
    return dt.astimezone(BRT)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def semantic_hash(source: str) -> str:
    tree = ast.parse(source)
    return hashlib.sha256(ast.dump(tree).encode("utf-8")).hexdigest()


def params_snapshot_hash(params: dict) -> str:
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_run_hash(
    strategy_ast_hash: str,
    params_hash: str,
    manifest_hash: str,
    cost_table_version: str,
    seed: int,
    pythonhashseed: str,
) -> str:
    payload = {
        "strategy_ast_hash": strategy_ast_hash,
        "params_hash": params_hash,
        "manifest_hash": manifest_hash,
        "cost_table_version": cost_table_version,
        "seed": seed,
        "pythonhashseed": pythonhashseed,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class SessionAudit:
    schema_version: str
    file_name: str
    sha256: str
    bars: int
    first_ts_brt: str | None
    last_ts_brt: str | None
    close_hhmm_calendario: str
    status_sessao: str
    missing_intervals: list[str]
    liquidity_check_note: str
    dups: int
    order_errors: int
    ohlc_errors: int


def audit_m1_csv(
    csv_path: Path,
    close_hhmm: str,
    gap_threshold_minutes: int = 2,
    has_tick_or_l2_proof: bool = False,
) -> SessionAudit:
    if not close_hhmm:
        raise ValueError("close_hhmm e obrigatorio e deve vir do calendario B3")

    timestamps: list[datetime] = []
    dups = order_errors = ohlc_errors = 0
    missing: list[str] = []
    zero_volume_neighbors = 0
    prev: datetime | None = None

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            ts = parse_time_brt(row["time_brt"])
            o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
            tv = float(row.get("tick_volume") or 0.0)
            rv = float(row.get("real_volume") or 0.0)
            if h < max(o, c) or l > min(o, c) or h < l:
                ohlc_errors += 1
            if prev is not None:
                if ts == prev:
                    dups += 1
                elif ts < prev:
                    order_errors += 1
                else:
                    delta_min = int((ts - prev).total_seconds() // 60)
                    if delta_min >= gap_threshold_minutes:
                        missing.append(f"gap_{prev:%H_%M}_{ts:%H_%M}")
                        if tv == 0.0 and rv == 0.0:
                            zero_volume_neighbors += 1
            prev = ts
            timestamps.append(ts)

    bars = len(timestamps)
    last_hhmm = timestamps[-1].strftime("%H:%M") if timestamps else ""
    if missing:
        status = "GAP_DETECTADO"
        note = (
            "sem_negocios_confirmado_por_tick_l2"
            if (has_tick_or_l2_proof and zero_volume_neighbors == len(missing))
            else "ausencia_barra_sem_prova_tick_l2_tratar_como_falha_ou_incerteza"
        )
    elif bars == 0 or last_hhmm < close_hhmm:
        status = "PARCIAL_TRUNCADA"
        note = "encerramento_anterior_ao_calendario_b3"
    else:
        status = "COMPLETA"
        note = "sessao_conforme_calendario_b3"

    return SessionAudit(
        schema_version=SCHEMA_VERSION,
        file_name=csv_path.name,
        sha256=sha256_file(csv_path),
        bars=bars,
        first_ts_brt=timestamps[0].isoformat() if timestamps else None,
        last_ts_brt=timestamps[-1].isoformat() if timestamps else None,
        close_hhmm_calendario=close_hhmm,
        status_sessao=status,
        missing_intervals=missing,
        liquidity_check_note=note,
        dups=dups,
        order_errors=order_errors,
        ohlc_errors=ohlc_errors,
    )


def write_sidecar_json(audit: SessionAudit, out_path: Path) -> Path:
    out_path.write_text(json.dumps(asdict(audit), indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path


def is_overnight_eligible(audit: SessionAudit) -> bool:
    return (
        audit.status_sessao == "COMPLETA"
        and not audit.missing_intervals
        and audit.order_errors == 0
        and audit.ohlc_errors == 0
    )