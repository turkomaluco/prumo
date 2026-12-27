"""Conversor em streaming de ticks WIN para Parquet ZSTD via DuckDB com auditoria SHA-256 e bloqueio fail-closed.

Conformidade constitucional (MANIFESTO_PRUMO_QUANT.md v3.1, governance/policies/validation_thresholds.yaml):
- Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true, PRUMO_ORDERS_ENABLED=false,
  entry_permitted=false, decisao operacional AGUARDAR (ou BLOQUEADO em falha).
- WDO / SINACOR bloqueado fail-closed (costs_validated=false).
- Orcamento de memoria v3.1 (Secao 11): teto rigido <= 2.5 GB por processo quantitativo,
  duckdb_memory_limit padrao '1GB' (lido do YAML) e threads <= 2 (clamp_workers).
  Qualquer solicitacao > 2.5 GB (ex.: '3GB') e rejeitada em fail-closed.
- Bloqueio fail-closed para flags desconhecidas do WIN fora de {56, 88, 120} (incluindo NULL).
- Somente leitura sobre o arquivo de origem (jamais apaga ou modifica dados historicos).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import duckdb  # noqa: E402

from prumo_engine import hardware_budget, policy_loader, safety  # noqa: E402

SCHEMA_VERSION = "prumo-win-ticks-parquet-duckdb-v1"
ALLOWED_WIN_FLAGS: frozenset[int] = frozenset({56, 88, 120})
ALLOWED_WIN_FLAGS_SORTED: tuple[int, ...] = tuple(sorted(ALLOWED_WIN_FLAGS))
HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming

_MEM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(MB|MIB|GB|GIB)\s*$", re.IGNORECASE)


def sha256_file_stream(path: Path, chunk_bytes: int = HASH_CHUNK_BYTES) -> str:
    """Calcula SHA-256 em streaming (memoria O(1))."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_bytes)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def parse_memory_limit_gb(spec: str) -> float:
    """Converte string de limite de memoria DuckDB (ex.: '1GB', '1536MB', '2.5GB') para GB."""
    match = _MEM_RE.match(spec or "")
    if not match:
        raise ValueError(f"memory_limit invalido: {spec!r}. Use formato como '1GB', '2GB' ou '1536MB'.")
    val = float(match.group(1))
    unit = match.group(2).upper()
    if val <= 0.0:
        raise ValueError(f"memory_limit deve ser positivo: {spec!r}")
    if unit in {"MB", "MIB"}:
        return val / 1024.0
    return val


def validate_symbol_fail_closed(symbol: str) -> str:
    """Permite somente contratos da familia WIN; bloqueia WDO/SINACOR e simbolos desconhecidos."""
    clean = (symbol or "").strip().upper()
    if not clean:
        raise ValueError("BLOQUEADO (fail-closed): symbol vazio.")
    if clean.startswith("WDO") or clean.startswith("DOL"):
        raise ValueError(
            f"BLOQUEADO (fail-closed): {clean} bloqueado por politica v3.1 (WDO/SINACOR costs_validated=false)."
        )
    if not clean.startswith("WIN"):
        raise ValueError(f"BLOQUEADO (fail-closed): contrato nao suportado {clean!r}; apenas familia WIN permitida.")
    return clean


def validate_memory_limit_fail_closed(memory_limit: str | None) -> tuple[str, float, float]:
    """Valida memory_limit contra o teto constitucional v3.1 (<= max_ram_gb_per_process = 2.5 GB)."""
    hb = policy_loader.load_validation_thresholds()["hardware_budget"]
    policy_cap_gb = float(hb["max_ram_gb_per_process"])
    default_limit = str(hb["duckdb_memory_limit"])
    chosen = default_limit if not memory_limit else memory_limit.strip().upper()
    chosen_gb = parse_memory_limit_gb(chosen)
    if chosen_gb > policy_cap_gb:
        raise ValueError(
            f"BLOQUEADO (conflito constitucional v3.1 Secao 11): memory_limit={chosen!r} ({chosen_gb:.2f} GB) "
            f"excede o teto congelado max_ram_gb_per_process={policy_cap_gb:.2f} GB "
            f"(padrao congelado: duckdb_memory_limit={default_limit!r})."
        )
    return chosen, chosen_gb, policy_cap_gb


def _sql_quote_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "''")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)
    return path


def _detect_source_relation_sql(input_path: Path, delimiter: str | None = None) -> tuple[str, str]:
    suffix = input_path.suffix.lower()
    quoted = _sql_quote_path(input_path)
    if suffix == ".parquet":
        return f"read_parquet('{quoted}')", "parquet"
    if suffix in {".csv", ".tsv", ".txt"}:
        if delimiter:
            delim_q = delimiter.replace("'", "''")
            return f"read_csv_auto('{quoted}', delim='{delim_q}', header=true)", "csv"
        return f"read_csv_auto('{quoted}', header=true)", "csv"
    raise ValueError(f"BLOQUEADO (fail-closed): extensao de entrada nao suportada: {input_path.suffix!r}")


def _find_flags_column(columns: list[str]) -> str | None:
    norm_map = {c.strip().lower().strip("<>"): c for c in columns}
    for candidate in ("flags", "flag", "tick_flags", "tick_flag"):
        if candidate in norm_map:
            return norm_map[candidate]
    return None


def _quote_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def convert_ticks_to_parquet(
    *,
    input_path: Path,
    output_path: Path,
    audit_json_path: Path | None = None,
    symbol: str = "WIN",
    memory_limit: str | None = None,
    threads: int = 2,
    delimiter: str | None = None,
    allowed_flags: frozenset[int] = ALLOWED_WIN_FLAGS,
) -> dict[str, Any]:
    """Converte ticks WIN para Parquet ZSTD em streaming com DuckDB e auditoria SHA-256 fail-closed."""
    locks = safety.assert_runtime_safety_locks()
    policy = policy_loader.load_validation_thresholds()
    clean_symbol = validate_symbol_fail_closed(symbol)
    eff_mem_limit, eff_mem_gb, policy_cap_gb = validate_memory_limit_fail_closed(memory_limit)
    eff_threads = hardware_budget.clamp_workers(int(threads))

    if allowed_flags != ALLOWED_WIN_FLAGS:
        raise ValueError(
            f"BLOQUEADO (fail-closed): conjunto allowed_flags imutavel para WIN = {sorted(ALLOWED_WIN_FLAGS)}"
        )

    audit_path = audit_json_path or output_path.with_suffix(".audit.json")
    now_utc = datetime.now(timezone.utc).isoformat()

    def _base_report(status: str, reason: str | None) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "generated_at_utc": now_utc,
            "status": status,
            "reason": reason,
            "symbol": clean_symbol,
            "source_path": str(input_path.resolve()) if input_path.exists() else str(input_path),
            "source_sha256": None,
            "output_path": str(output_path.resolve()),
            "output_sha256": None,
            "compression": "ZSTD",
            "row_count": 0,
            "allowed_win_flags": list(ALLOWED_WIN_FLAGS_SORTED),
            "observed_flags": {},
            "unknown_flags": {},
            "null_flag_rows": 0,
            "duckdb": {
                "version": duckdb.__version__,
                "memory_limit": eff_mem_limit,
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
                "operational_decision": "AGUARDAR" if status == "PASS" else "BLOQUEADO",
                "wdo_costs_validated": False,
            },
            "hardware": hardware_budget.enforce_memory_budget(context="convert_ticks_parquet"),
        }

    if not input_path.is_file():
        report = _base_report("BLOQUEADO", f"INPUT_NOT_FOUND: {input_path}")
        _atomic_write_json(audit_path, report)
        return report

    source_sha = sha256_file_stream(input_path)
    relation_sql, source_format = _detect_source_relation_sql(input_path, delimiter=delimiter)

    tmp_parquet = output_path.with_suffix(output_path.suffix + ".tmp")
    con = duckdb.connect(database=":memory:")
    try:
        con.execute(f"SET memory_limit='{eff_mem_limit}';")
        con.execute(f"SET threads={eff_threads};")
        con.execute("SET preserve_insertion_order=false;")

        con.execute(f"CREATE TEMP VIEW raw_ticks AS SELECT * FROM {relation_sql};")
        desc_rows = con.execute("DESCRIBE raw_ticks;").fetchall()
        columns = [str(r[0]) for r in desc_rows]
        flags_col = _find_flags_column(columns)
        if flags_col is None:
            report = _base_report("BLOQUEADO", f"MISSING_FLAGS_COLUMN: colunas encontradas={columns}")
            report["source_sha256"] = source_sha
            report["source_format"] = source_format
            _atomic_write_json(audit_path, report)
            return report

        q_flags = _quote_ident(flags_col)
        total_rows = int(con.execute("SELECT COUNT(*) FROM raw_ticks;").fetchone()[0])
        if total_rows <= 0:
            report = _base_report("BLOQUEADO", "EMPTY_INPUT_DATASET")
            report["source_sha256"] = source_sha
            report["source_format"] = source_format
            _atomic_write_json(audit_path, report)
            return report

        flag_rows = con.execute(
            f"SELECT TRY_CAST({q_flags} AS BIGINT) AS flag_int, "
            f"CAST({q_flags} AS VARCHAR) AS flag_raw, COUNT(*) AS cnt "
            f"FROM raw_ticks GROUP BY 1, 2 ORDER BY 1 NULLS LAST, 2;"
        ).fetchall()

        observed_flags: dict[str, int] = {}
        unknown_flags: dict[str, int] = {}
        null_flag_rows = 0

        for flag_int, flag_raw, cnt in flag_rows:
            cnt_i = int(cnt)
            if flag_int is None:
                null_flag_rows += cnt_i
                key = "NULL" if flag_raw is None else f"NON_INTEGER:{flag_raw}"
                observed_flags[key] = observed_flags.get(key, 0) + cnt_i
                unknown_flags[key] = unknown_flags.get(key, 0) + cnt_i
            else:
                f_int = int(flag_int)
                key = str(f_int)
                observed_flags[key] = observed_flags.get(key, 0) + cnt_i
                if f_int not in allowed_flags:
                    unknown_flags[key] = unknown_flags.get(key, 0) + cnt_i

        if unknown_flags or null_flag_rows > 0:
            report = _base_report(
                "BLOQUEADO",
                f"UNKNOWN_WIN_FLAGS_FAIL_CLOSED: flags fora de {list(ALLOWED_WIN_FLAGS_SORTED)} detectadas: {unknown_flags}",
            )
            report["source_sha256"] = source_sha
            report["source_format"] = source_format
            report["row_count"] = total_rows
            report["observed_flags"] = observed_flags
            report["unknown_flags"] = unknown_flags
            report["null_flag_rows"] = null_flag_rows
            _atomic_write_json(audit_path, report)
            return report

        output_path.parent.mkdir(parents=True, exist_ok=True)
        if tmp_parquet.exists():
            tmp_parquet.unlink()

        quoted_tmp = _sql_quote_path(tmp_parquet)
        con.execute(
            f"COPY (SELECT * FROM raw_ticks) TO '{quoted_tmp}' "
            "(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000);"
        )
        os.replace(tmp_parquet, output_path)
        output_sha = sha256_file_stream(output_path)

        report = _base_report("PASS", None)
        report["source_sha256"] = source_sha
        report["source_format"] = source_format
        report["output_sha256"] = output_sha
        report["output_size_bytes"] = output_path.stat().st_size
        report["row_count"] = total_rows
        report["columns"] = columns
        report["flags_column"] = flags_col
        report["observed_flags"] = observed_flags
        report["unknown_flags"] = {}
        report["null_flag_rows"] = 0
        report["hardware"] = hardware_budget.enforce_memory_budget(context="convert_ticks_parquet_post")
        _atomic_write_json(audit_path, report)
        return report
    finally:
        con.close()
        if tmp_parquet.exists():
            try:
                tmp_parquet.unlink()
            except OSError:
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Converte ticks WIN para Parquet ZSTD via DuckDB streaming com auditoria SHA-256 "
            "e bloqueio fail-closed para flags fora de {56, 88, 120}."
        )
    )
    parser.add_argument("--input", required=True, type=Path, help="Arquivo de ticks de origem (CSV/TSV/Parquet).")
    parser.add_argument("--output", required=True, type=Path, help="Caminho de saida do Parquet ZSTD.")
    parser.add_argument(
        "--audit-json",
        type=Path,
        default=None,
        help="Caminho do JSON de auditoria SHA-256 (padrao: <output>.audit.json).",
    )
    parser.add_argument("--symbol", default="WIN", help="Contrato B3 (apenas familia WIN; WDO bloqueado fail-closed).")
    parser.add_argument(
        "--memory-limit",
        default=None,
        help="Limite de memoria DuckDB (padrao do YAML: '1GB'; teto constitucional v3.1 <= '2.5GB').",
    )
    parser.add_argument("--threads", type=int, default=2, help="Threads DuckDB (limitado a <= 2 pela v3.1).")
    parser.add_argument("--delimiter", default=None, help="Delimitador explicito para CSV/TSV (opcional).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = convert_ticks_to_parquet(
            input_path=args.input,
            output_path=args.output,
            audit_json_path=args.audit_json,
            symbol=args.symbol,
            memory_limit=args.memory_limit,
            threads=args.threads,
            delimiter=args.delimiter,
        )
    except Exception as exc:
        err_payload = {
            "schema_version": SCHEMA_VERSION,
            "status": "BLOQUEADO",
            "error": str(exc),
            "governance": {
                "prumo_seed": 42,
                "fail_closed": True,
                "orders_enabled": False,
                "entry_permitted": False,
                "operational_decision": "AGUARDAR",
                "wdo_costs_validated": False,
            },
        }
        print(json.dumps(err_payload, indent=2, ensure_ascii=False), file=sys.stderr)
        return 2

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
