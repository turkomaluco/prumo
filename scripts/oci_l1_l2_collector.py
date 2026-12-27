"""Coletor leve L1/L2 para prumo-oci em modo --dry-run e validacao de esquema (Item 9).

Conformidade constitucional estrita (MANIFESTO_PRUMO_QUANT.md v3.1):
- ZERO conexao em conta real de corretora, ZERO envio de ordens (`ORDERS_ENABLED=false`, `entry_permitted=false`).
- Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true,
  PRUMO_ORDERS_ENABLED=false, status AGUARDAR, WDO/SINACOR bloqueado (`validated: false`).
- Schema PyArrow alinhado a `config/params.yaml` (`required_l2_columns`:
  timestamp_brt, bid, ask, bid_size, ask_size, last, volume, aggressor + contract + flags).
- Particionamento diario por contrato individual WIN:
  `<out_dir>/contract=<CONTRACT>/date=<YYYY-MM-DD>/l1_l2.parquet` (Parquet ZSTD).
- Orcamento v3.1: DuckDB `memory_limit='1GB'` (teto <= 2.50 GB), `threads=2`,
  escrita atomica `.tmp` -> `os.replace` e indice append-only SHA-256.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import duckdb  # noqa: E402
import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

from prumo_engine import hardware_budget, policy_loader, safety  # noqa: E402

SCHEMA_VERSION = "prumo-oci-l1-l2-collector-v1"
HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming
KNOWN_MASK_047E = 0x047E
VALID_AGGRESSORS = frozenset({"BUY", "SELL", "NEUTRAL", "QUOTE"})
BRT = timezone(timedelta(hours=-3))

_MEM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(MB|MIB|GB|GIB)\s*$", re.IGNORECASE)
_WDO_RE = re.compile(r"^(WDO|DOL)", re.IGNORECASE)
_WIN_CONTRACT_RE = re.compile(r"^WIN[GJMQVZ]\d{2}$", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

L1_L2_PARQUET_SCHEMA = pa.schema(
    [
        pa.field("timestamp_brt", pa.string(), nullable=False),
        pa.field("contract", pa.string(), nullable=False),
        pa.field("bid", pa.float64(), nullable=False),
        pa.field("ask", pa.float64(), nullable=False),
        pa.field("bid_size", pa.int64(), nullable=False),
        pa.field("ask_size", pa.int64(), nullable=False),
        pa.field("last", pa.float64(), nullable=False),
        pa.field("volume", pa.int64(), nullable=False),
        pa.field("aggressor", pa.string(), nullable=False),
        pa.field("flags", pa.uint32(), nullable=False),
    ],
    metadata={
        b"prumo_schema": SCHEMA_VERSION.encode("utf-8"),
        b"timezone": b"America/Sao_Paulo",
        b"prumo_seed": b"42",
        b"fail_closed": b"true",
        b"orders_enabled": b"false",
        b"entry_permitted": b"false",
        b"operational_decision": b"AGUARDAR",
        b"wdo_costs_validated": b"false",
    },
)


def sha256_file_stream(path: Path, chunk_bytes: int = HASH_CHUNK_BYTES) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_bytes)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_memory_limit_gb(spec: str) -> float:
    m = _MEM_RE.match(spec or "")
    if not m:
        raise ValueError(f"memory_limit invalido: {spec!r}")
    val = float(m.group(1))
    unit = m.group(2).upper()
    if val <= 0.0:
        raise ValueError(f"memory_limit deve ser positivo: {spec!r}")
    return (val / 1024.0) if unit in {"MB", "MIB"} else val


def validate_contract_fail_closed(contract: str) -> str:
    """Permite exclusivamente contrato individual WIN (ex.: WING27); bloqueia WDO/SINACOR e continuos."""
    clean = (contract or "").strip().upper()
    if not clean:
        raise ValueError("BLOQUEADO (fail-closed): contract vazio.")
    if _WDO_RE.match(clean):
        raise ValueError(
            f"BLOQUEADO (fail-closed): {clean} bloqueado por politica v3.1 (WDO/SINACOR validated=false)."
        )
    if not _WIN_CONTRACT_RE.match(clean):
        raise ValueError(
            f"BLOQUEADO (fail-closed): contrato '{clean}' fora do padrao individual WIN B3 (WIN[G,J,M,Q,V,Z]YY)."
        )
    return clean


def validate_session_date_fail_closed(session_date: str) -> str:
    clean = (session_date or "").strip()
    if not _ISO_DATE_RE.match(clean):
        raise ValueError(f"BLOQUEADO (fail-closed): session_date invalido {session_date!r}; use YYYY-MM-DD.")
    datetime.strptime(clean, "%Y-%m-%d")
    return clean


def partition_output_path(out_dir: Path, contract: str, session_date: str) -> Path:
    c = validate_contract_fail_closed(contract)
    d = validate_session_date_fail_closed(session_date)
    return out_dir / f"contract={c}" / f"date={d}" / "l1_l2.parquet"


def validate_l1_l2_records_fail_closed(records: Sequence[dict[str, Any]], contract: str) -> pa.Table:
    """Valida estritamente registros L1/L2 contra o schema canonico (fail-closed)."""
    clean_contract = validate_contract_fail_closed(contract)
    if not records:
        raise ValueError("BLOQUEADO (fail-closed): lote L1/L2 vazio.")

    cols: dict[str, list[Any]] = {f.name: [] for f in L1_L2_PARQUET_SCHEMA}
    for idx, rec in enumerate(records):
        ts = str(rec.get("timestamp_brt") or "").strip()
        if not ts:
            raise ValueError(f"BLOQUEADO (fail-closed): linha {idx} sem timestamp_brt.")
        try:
            dt = datetime.fromisoformat(ts)
        except ValueError as exc:
            raise ValueError(f"BLOQUEADO (fail-closed): linha {idx} timestamp_brt invalido: {ts!r}") from exc
        if dt.utcoffset() is None:
            raise ValueError(f"BLOQUEADO (fail-closed): linha {idx} timestamp_brt sem fuso horario: {ts!r}")

        bid = float(rec["bid"])
        ask = float(rec["ask"])
        last = float(rec["last"])
        bid_size = int(rec["bid_size"])
        ask_size = int(rec["ask_size"])
        volume = int(rec["volume"])
        aggressor = str(rec.get("aggressor") or "").strip().upper()
        flags = int(rec["flags"])
        rec_contract = str(rec.get("contract") or clean_contract).strip().upper()

        if rec_contract != clean_contract:
            raise ValueError(
                f"BLOQUEADO (fail-closed): contrato divergente na linha {idx} ({rec_contract} != {clean_contract})."
            )
        if not (math.isfinite(bid) and math.isfinite(ask) and math.isfinite(last)):
            raise ValueError(f"BLOQUEADO (fail-closed): linha {idx} contem NaN/Inf.")
        if bid <= 0.0 or ask <= 0.0 or bid >= ask:
            raise ValueError(f"BLOQUEADO (fail-closed): linha {idx} book invalido/cruzado (bid={bid}, ask={ask}).")
        if last < 0.0 or bid_size < 0 or ask_size < 0 or volume < 0:
            raise ValueError(f"BLOQUEADO (fail-closed): linha {idx} tamanho/volume/last negativo.")
        if aggressor not in VALID_AGGRESSORS:
            raise ValueError(f"BLOQUEADO (fail-closed): linha {idx} aggressor invalido: {aggressor!r}.")
        if flags < 0 or (flags & ~KNOWN_MASK_047E) != 0:
            raise ValueError(f"BLOQUEADO (fail-closed): linha {idx} flag fora de 0x047E: {flags}.")

        cols["timestamp_brt"].append(ts)
        cols["contract"].append(clean_contract)
        cols["bid"].append(bid)
        cols["ask"].append(ask)
        cols["bid_size"].append(bid_size)
        cols["ask_size"].append(ask_size)
        cols["last"].append(last)
        cols["volume"].append(volume)
        cols["aggressor"].append(aggressor)
        cols["flags"].append(flags)

    return pa.Table.from_pydict(cols, schema=L1_L2_PARQUET_SCHEMA)


def write_l1_l2_partition_atomic(
    *,
    records: Sequence[dict[str, Any]],
    contract: str,
    session_date: str,
    out_dir: Path,
    index_jsonl: Path,
    memory_limit: str = "1GB",
    threads: int = 2,
) -> dict[str, Any]:
    """Grava particao diaria L1/L2 em Parquet ZSTD atomicamente (.tmp -> os.replace) e atualiza indice SHA-256."""
    locks = safety.assert_runtime_safety_locks()
    policy = policy_loader.load_validation_thresholds()
    hb = policy["hardware_budget"]
    policy_cap_gb = float(hb["max_ram_gb_per_process"])
    eff_mem = memory_limit.strip().upper()
    if _parse_memory_limit_gb(eff_mem) > policy_cap_gb:
        raise ValueError(f"BLOQUEADO (conflito constitucional v3.1): memory_limit={eff_mem!r} > {policy_cap_gb:.2f} GB.")
    eff_threads = hardware_budget.clamp_workers(int(threads))
    hardware_budget.enforce_memory_budget(context="oci_l1_l2_write_pre")

    clean_contract = validate_contract_fail_closed(contract)
    clean_date = validate_session_date_fail_closed(session_date)
    table = validate_l1_l2_records_fail_closed(records, clean_contract)

    final_pq = partition_output_path(out_dir, clean_contract, clean_date)
    final_pq.parent.mkdir(parents=True, exist_ok=True)
    tmp_pq = final_pq.with_suffix(".parquet.tmp")
    if tmp_pq.exists():
        tmp_pq.unlink()

    try:
        pq.write_table(table, tmp_pq, compression="ZSTD")
        os.replace(tmp_pq, final_pq)
    finally:
        if tmp_pq.exists():
            try:
                tmp_pq.unlink()
            except OSError:
                pass

    # Validacao DuckDB de leitura da particao recem-escrita
    con = duckdb.connect(":memory:")
    try:
        con.execute(f"SET memory_limit='{eff_mem}';")
        con.execute(f"SET threads={eff_threads};")
        q = str(final_pq.resolve()).replace("'", "''")
        verified_rows = int(con.execute(f"SELECT COUNT(*) FROM read_parquet('{q}');").fetchone()[0])
    finally:
        con.close()

    file_sha = sha256_file_stream(final_pq)
    hw_post = hardware_budget.enforce_memory_budget(context="oci_l1_l2_write_post")

    entry = {
        "schema_version": SCHEMA_VERSION,
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "STAGING_OFFLINE_WRITE",
        "broker_connected": False,
        "contract": clean_contract,
        "session_date_brt": clean_date,
        "partition_path": str(final_pq.resolve()),
        "partition_rel_path": f"contract={clean_contract}/date={clean_date}/l1_l2.parquet",
        "rows": verified_rows,
        "size_bytes": final_pq.stat().st_size,
        "compression": "ZSTD",
        "sha256": file_sha,
        "governance": {
            "policy_sha256": policy["_sha256"],
            "prumo_seed": locks["seed"],
            "pythonhashseed": 42,
            "fail_closed": True,
            "orders_enabled": False,
            "entry_permitted": False,
            "operational_decision": "AGUARDAR",
            "wdo_costs_validated": False,
        },
        "hardware": {
            "duckdb_memory_limit": eff_mem,
            "duckdb_threads": eff_threads,
            "rss_mb": hw_post["rss_mb"],
            "max_ram_gb": hw_post["max_ram_gb"],
        },
    }

    index_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with index_jsonl.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return entry


def run_dry_run_schema_validation(
    *,
    contract: str = "WING27",
    session_date: str | None = None,
    out_dir: Path = REPO_ROOT / "data" / "parquet" / "l1_l2_daily",
    memory_limit: str = "1GB",
    threads: int = 2,
) -> dict[str, Any]:
    """Executa --dry-run validando esquema, particionamento, DuckDB/PyArrow e travas sem escrever disco nem conectar corretora."""
    locks = safety.assert_runtime_safety_locks()
    policy = policy_loader.load_validation_thresholds()
    hb = policy["hardware_budget"]
    policy_cap_gb = float(hb["max_ram_gb_per_process"])
    eff_mem = memory_limit.strip().upper()
    eff_mem_gb = _parse_memory_limit_gb(eff_mem)
    if eff_mem_gb > policy_cap_gb:
        raise ValueError(
            f"BLOQUEADO (conflito constitucional v3.1): memory_limit={eff_mem!r} ({eff_mem_gb:.2f} GB) "
            f"> max_ram_gb_per_process={policy_cap_gb:.2f} GB."
        )
    eff_threads = hardware_budget.clamp_workers(int(threads))
    hw_pre = hardware_budget.enforce_memory_budget(context="oci_l1_l2_dryrun_pre")

    clean_contract = validate_contract_fail_closed(contract)
    clean_date = validate_session_date_fail_closed(
        session_date or datetime.now(BRT).strftime("%Y-%m-%d")
    )
    target_path = partition_output_path(out_dir, clean_contract, clean_date)

    # Teste in-memory de esquema PyArrow + DuckDB (zero escrita em disco, zero conexao externa)
    sample_table = validate_l1_l2_records_fail_closed(
        [
            {
                "timestamp_brt": f"{clean_date}T09:05:00.000000-03:00",
                "contract": clean_contract,
                "bid": 128500.0,
                "ask": 128505.0,
                "bid_size": 15,
                "ask_size": 12,
                "last": 128505.0,
                "volume": 5,
                "aggressor": "BUY",
                "flags": 1080,
            }
        ],
        clean_contract,
    )

    con = duckdb.connect(":memory:")
    try:
        con.execute(f"SET memory_limit='{eff_mem}';")
        con.execute(f"SET threads={eff_threads};")
        con.register("sample_l1_l2", sample_table)
        chk = con.execute("SELECT COUNT(*), MIN(ask - bid) FROM sample_l1_l2;").fetchone()
    finally:
        con.close()

    hw_post = hardware_budget.enforce_memory_budget(context="oci_l1_l2_dryrun_post")
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "DRY_RUN",
        "status": "PASS",
        "broker_connected": False,
        "files_written": 0,
        "contract": clean_contract,
        "session_date_brt": clean_date,
        "planned_partition_path": str(target_path),
        "schema_fields": [{"name": f.name, "type": str(f.type), "nullable": f.nullable} for f in L1_L2_PARQUET_SCHEMA],
        "in_memory_check": {
            "sample_rows_validated": int(chk[0]),
            "min_spread_pts": float(chk[1]),
            "duckdb_version": duckdb.__version__,
            "pyarrow_version": pa.__version__,
        },
        "duckdb": {
            "memory_limit": eff_mem,
            "memory_limit_gb": round(eff_mem_gb, 4),
            "policy_max_ram_gb": policy_cap_gb,
            "threads": eff_threads,
        },
        "governance": {
            "policy_sha256": policy["_sha256"],
            "prumo_seed": locks["seed"],
            "pythonhashseed": 42,
            "fail_closed": True,
            "orders_enabled": False,
            "entry_permitted": False,
            "operational_decision": "AGUARDAR",
            "wdo_costs_validated": False,
        },
        "hardware": {
            "pre_rss_mb": hw_pre["rss_mb"],
            "post_rss_mb": hw_post["rss_mb"],
            "max_ram_gb": hw_post["max_ram_gb"],
            "within_budget": hw_post["within_budget"],
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Coletor leve L1/L2 (prumo-oci) em modo --dry-run / validacao de esquema "
            "(Parquet ZSTD particionado por contrato/dia, indice SHA-256, WDO bloqueado, zero conta real)."
        )
    )
    parser.add_argument("--contract", default="WING27", help="Contrato individual WIN B3 (ex.: WING27; WDO bloqueado).")
    parser.add_argument("--session-date", default=None, help="Data do pregao YYYY-MM-DD (padrao: data BRT atual).")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "data" / "parquet" / "l1_l2_daily")
    parser.add_argument("--memory-limit", default="1GB", help="Limite DuckDB (padrao 1GB; teto <= 2.5GB).")
    parser.add_argument("--threads", type=int, default=2, help="Threads DuckDB (<= 2).")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Valida esquema, particionamento e travas sem gravar arquivos nem conectar em corretora.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if not args.dry_run:
            raise RuntimeError(
                "BLOQUEADO (fail-closed): coletor L1/L2 OCI opera exclusivamente em --dry-run ou "
                "via API offline write_l1_l2_partition_atomic (conexao em conta real proibida na v3.1)."
            )
        report = run_dry_run_schema_validation(
            contract=args.contract,
            session_date=args.session_date,
            out_dir=args.out_dir,
            memory_limit=args.memory_limit,
            threads=args.threads,
        )
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "status": "BLOQUEADO",
                    "error": str(exc),
                    "broker_connected": False,
                    "governance": {
                        "prumo_seed": 42,
                        "fail_closed": True,
                        "orders_enabled": False,
                        "entry_permitted": False,
                        "operational_decision": "AGUARDAR",
                        "wdo_costs_validated": False,
                    },
                },
                indent=2,
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
