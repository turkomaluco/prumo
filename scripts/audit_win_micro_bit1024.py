"""Auditoria somente-leitura e quarentena AUD-WIN-MICRO-BIT1024-001-v1 para ticks WIN (bitmask 0x0400).

Conformidade constitucional estrita (MANIFESTO_PRUMO_QUANT.md v3.1):
- 100% SOMENTE LEITURA sobre os arquivos Parquet brutos em `data/mt5_raw/ticks_dom/` (jamais sobrescreve).
- Nao altera nem afrouxa fail-closed de nenhum conversor existente (`convert_ticks_parquet.py`, etc.).
- Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true,
  PRUMO_ORDERS_ENABLED=false, entry_permitted=false, decisao operacional AGUARDAR (ou BLOQUEADO em violacao).
- Bloqueio fail-closed para qualquer arquivo WDO/DOL (SINACOR costs_validated=false) e para qualquer
  flag com bit fora da mascara conhecida `0x047E` (bits conhecidos: 0x02 BID, 0x04 ASK, 0x08 LAST,
  0x10 VOLUME, 0x20 BUY, 0x40 SELL, 0x0400 MT5_EXT_1024) ou NULL.
- Orcamento computacional v3.1: DuckDB streaming `memory_limit='1GB'` (teto <= 2.50 GB),
  `threads <= 2`, checagem RSS via `hardware_budget.enforce_memory_budget()` e escrita JSON atomica
  (`.tmp` -> `os.replace`).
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

from prumo_engine import hardware_budget, policy_loader, safety  # noqa: E402

AUDIT_ID = "AUD-WIN-MICRO-BIT1024-001-v1"
SCHEMA_VERSION = "prumo-aud-win-micro-bit1024-v1"
HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming

BITMASK_EXT_1024 = 0x0400  # 1024
KNOWN_MASK_047E = 0x047E   # 1150 = 1024 | 64 | 32 | 16 | 8 | 4 | 2

DEFAULT_TARGET_FILENAMES: tuple[str, ...] = (
    "WING27_ticks.parquet",
    "WINZ26_ticks.parquet",
    "WIN$N_ticks.parquet",
)

_MEM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(MB|MIB|GB|GIB)\s*$", re.IGNORECASE)
_WDO_RE = re.compile(r"(^|[\\/_\-])(WDO|DOL)", re.IGNORECASE)
_WIN_RE = re.compile(r"(^|[\\/_\-])WIN", re.IGNORECASE)


def sha256_file_stream(path: Path, chunk_bytes: int = HASH_CHUNK_BYTES) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_bytes)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _parse_memory_limit_gb(spec: str) -> float:
    m = _MEM_RE.match(spec or "")
    if not m:
        raise ValueError(f"memory_limit invalido: {spec!r}")
    val = float(m.group(1))
    unit = m.group(2).upper()
    if val <= 0.0:
        raise ValueError(f"memory_limit deve ser positivo: {spec!r}")
    return (val / 1024.0) if unit in {"MB", "MIB"} else val


def _sql_quote_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "''")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def _validate_target_path_fail_closed(path: Path) -> None:
    name_upper = path.name.upper()
    parent_upper = path.parent.name.upper()
    if _WDO_RE.search(name_upper) or parent_upper.startswith(("WDO", "DOL")):
        raise ValueError(
            f"BLOQUEADO (fail-closed): arquivo WDO/SINACOR proibido em {AUDIT_ID} "
            f"(costs_validated=false): {path}"
        )
    if not _WIN_RE.search(name_upper):
        raise ValueError(
            f"BLOQUEADO (fail-closed): apenas arquivos de ticks da familia WIN sao permitidos "
            f"em {AUDIT_ID}: {path.name}"
        )


def _audit_single_win_parquet(
    con: duckdb.DuckDBPyConnection,
    pq_path: Path,
) -> dict[str, Any]:
    _validate_target_path_fail_closed(pq_path)
    if not pq_path.is_file():
        raise FileNotFoundError(f"BLOQUEADO (fail-closed): arquivo Parquet ausente: {pq_path}")

    fsha = sha256_file_stream(pq_path)
    quoted = _sql_quote_path(pq_path)

    desc = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{quoted}');").fetchall()
    cols_lower = {str(r[0]).lower(): str(r[0]) for r in desc}
    required_cols = ("bid", "ask", "flags")
    missing_cols = [c for c in required_cols if c not in cols_lower]
    if missing_cols:
        raise ValueError(
            f"BLOQUEADO (fail-closed): colunas obrigatorias ausentes em {pq_path.name}: {missing_cols}"
        )

    qb = '"' + cols_lower["bid"].replace('"', '""') + '"'
    qa = '"' + cols_lower["ask"].replace('"', '""') + '"'
    qf = '"' + cols_lower["flags"].replace('"', '""') + '"'

    # Segregacao exata das categorias especificadas em AUD-WIN-MICRO-BIT1024-001-v1
    # Usando bitwise BIGINT: (flags & ~0x0400) = flags & ~1024; (flags & ~0x047E) = flags & ~1150
    row = con.execute(
        f"""
        WITH base AS (
            SELECT
                CAST({qb} AS DOUBLE) AS bid,
                CAST({qa} AS DOUBLE) AS ask,
                TRY_CAST({qf} AS BIGINT) AS flg,
                CASE WHEN TRY_CAST({qf} AS BIGINT) IS NULL THEN NULL
                     ELSE (TRY_CAST({qf} AS BIGINT) & ~CAST({BITMASK_EXT_1024} AS BIGINT))
                END AS core_flg,
                CASE WHEN TRY_CAST({qf} AS BIGINT) IS NULL THEN 1
                     WHEN (TRY_CAST({qf} AS BIGINT) & ~CAST({KNOWN_MASK_047E} AS BIGINT)) <> 0 THEN 1
                     ELSE 0
                END AS has_unknown_bits,
                CASE WHEN TRY_CAST({qf} AS BIGINT) IS NOT NULL
                      AND (TRY_CAST({qf} AS BIGINT) & CAST({BITMASK_EXT_1024} AS BIGINT)) <> 0
                     THEN 1 ELSE 0
                END AS has_bit_1024,
                CASE WHEN CAST({qb} AS DOUBLE) IS NULL OR CAST({qa} AS DOUBLE) IS NULL
                       OR CAST({qb} AS DOUBLE) <= 0 OR CAST({qa} AS DOUBLE) <= 0
                       OR CAST({qb} AS DOUBLE) >= CAST({qa} AS DOUBLE)
                     THEN 1 ELSE 0
                END AS is_crossed_or_zero
            FROM read_parquet('{quoted}')
        )
        SELECT
            COUNT(*) AS total_rows,
            SUM(has_bit_1024) AS rows_with_bit_1024,
            SUM(CASE WHEN core_flg IN (2, 4, 6) THEN 1 ELSE 0 END) AS quote_only,
            SUM(CASE WHEN core_flg = 56 AND is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS trade_buy,
            SUM(CASE WHEN core_flg = 88 AND is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS trade_sell,
            SUM(CASE WHEN core_flg = 120 THEN 1 ELSE 0 END) AS quarantine_ambiguous_120,
            SUM(is_crossed_or_zero) AS quarantine_crossed_or_zero,
            SUM(has_unknown_bits) AS quarantine_unknown_bits,
            -- Detalhamento auxiliar para rastreabilidade completa (sem sobrescrever categorias principais)
            SUM(CASE WHEN bid > 0 AND ask > 0 AND bid > ask THEN 1 ELSE 0 END) AS active_bid_gt_ask,
            SUM(CASE WHEN bid > 0 AND ask > 0 AND bid = ask THEN 1 ELSE 0 END) AS active_bid_eq_ask,
            SUM(CASE WHEN bid = 0 AND ask = 0 THEN 1 ELSE 0 END) AS zero_both_resets,
            SUM(CASE WHEN core_flg IN (2, 4, 6) AND is_crossed_or_zero = 0 AND has_unknown_bits = 0 THEN 1 ELSE 0 END) AS quote_only_clean,
            SUM(CASE WHEN core_flg IN (2, 4, 6) AND is_crossed_or_zero = 1 AND has_unknown_bits = 0 THEN 1 ELSE 0 END) AS quote_only_crossed_or_zero,
            SUM(CASE WHEN core_flg IN (56, 88) AND is_crossed_or_zero = 1 AND has_unknown_bits = 0 THEN 1 ELSE 0 END) AS trade_buy_sell_crossed_or_zero,
            SUM(CASE WHEN core_flg = 120 AND is_crossed_or_zero = 0 AND has_unknown_bits = 0 THEN 1 ELSE 0 END) AS ambiguous_120_clean_quote,
            SUM(CASE WHEN core_flg = 120 AND is_crossed_or_zero = 1 AND has_unknown_bits = 0 THEN 1 ELSE 0 END) AS ambiguous_120_crossed_or_zero,
            SUM(CASE WHEN has_unknown_bits = 0 AND is_crossed_or_zero = 0 AND core_flg NOT IN (2, 4, 6, 56, 88, 120) THEN 1 ELSE 0 END) AS other_known_clean
        FROM base;
        """
    ).fetchone()

    flag_rows = con.execute(
        f"""
        SELECT
            CAST(TRY_CAST({qf} AS BIGINT) AS VARCHAR) AS flg_str,
            CAST(
                CASE WHEN TRY_CAST({qf} AS BIGINT) IS NULL THEN NULL
                     ELSE (TRY_CAST({qf} AS BIGINT) & ~CAST({BITMASK_EXT_1024} AS BIGINT))
                END AS VARCHAR
            ) AS core_str,
            CASE WHEN TRY_CAST({qf} AS BIGINT) IS NULL THEN 1
                 WHEN (TRY_CAST({qf} AS BIGINT) & ~CAST({KNOWN_MASK_047E} AS BIGINT)) <> 0 THEN 1
                 ELSE 0
            END AS unknown_flag,
            COUNT(*) AS cnt
        FROM read_parquet('{quoted}')
        GROUP BY 1, 2, 3
        ORDER BY cnt DESC, flg_str;
        """
    ).fetchall()

    flags_observed: dict[str, dict[str, Any]] = {}
    unknown_flags_detail: dict[str, int] = {}
    for flg_str, core_str, is_unk, cnt in flag_rows:
        key = flg_str if flg_str is not None else "NULL"
        cnt_i = int(cnt)
        flags_observed[key] = {
            "count": cnt_i,
            "core_without_1024": int(core_str) if (core_str is not None and core_str.lstrip("-").isdigit()) else None,
            "unknown_bits_outside_0x047E": bool(is_unk),
        }
        if is_unk:
            unknown_flags_detail[key] = cnt_i

    total_rows = int(row[0] or 0)
    if total_rows <= 0:
        raise ValueError(f"BLOQUEADO (fail-closed): dataset vazio em {pq_path.name}")

    unknown_bits_cnt = int(row[7] or 0)
    categories = {
        "quote_only": int(row[2] or 0),
        "trade_buy": int(row[3] or 0),
        "trade_sell": int(row[4] or 0),
        "quarantine_ambiguous_120": int(row[5] or 0),
        "quarantine_crossed_or_zero": int(row[6] or 0),
        "quarantine_unknown_bits": unknown_bits_cnt,
    }
    breakdown = {
        "rows_with_bit_1024": int(row[1] or 0),
        "active_bid_gt_ask": int(row[8] or 0),
        "active_bid_eq_ask": int(row[9] or 0),
        "zero_both_resets": int(row[10] or 0),
        "quote_only_clean": int(row[11] or 0),
        "quote_only_crossed_or_zero": int(row[12] or 0),
        "trade_buy_sell_crossed_or_zero": int(row[13] or 0),
        "ambiguous_120_clean_quote": int(row[14] or 0),
        "ambiguous_120_crossed_or_zero": int(row[15] or 0),
        "other_known_clean": int(row[16] or 0),
    }

    file_status = "BLOQUEADO_UNKNOWN_BITS" if unknown_bits_cnt > 0 else "AUDITED_OK"
    return {
        "file": pq_path.name,
        "path": str(pq_path.resolve()),
        "sha256": fsha,
        "size_bytes": pq_path.stat().st_size,
        "total_rows": total_rows,
        "status": file_status,
        "categories": categories,
        "breakdown": breakdown,
        "flags_observed": flags_observed,
        "unknown_flags_outside_0x047E": unknown_flags_detail,
    }


def run_audit_win_micro_bit1024(
    *,
    ticks_dir: Path | None = None,
    input_files: Sequence[Path] | None = None,
    out_json: Path = REPO_ROOT / "artifacts" / "aud_win_micro_bit1024_001_v1_seed42.json",
    memory_limit: str | None = None,
    threads: int = 2,
) -> dict[str, Any]:
    """Executa auditoria somente-leitura/quarentena AUD-WIN-MICRO-BIT1024-001-v1 via DuckDB streaming."""
    locks = safety.assert_runtime_safety_locks()
    policy = policy_loader.load_validation_thresholds()
    hb = policy["hardware_budget"]
    policy_cap_gb = float(hb["max_ram_gb_per_process"])
    eff_mem = str(hb["duckdb_memory_limit"]) if not memory_limit else memory_limit.strip().upper()
    eff_mem_gb = _parse_memory_limit_gb(eff_mem)
    if eff_mem_gb > policy_cap_gb:
        raise ValueError(
            f"BLOQUEADO (conflito constitucional v3.1 Secao 11): memory_limit={eff_mem!r} ({eff_mem_gb:.2f} GB) "
            f"> max_ram_gb_per_process={policy_cap_gb:.2f} GB."
        )
    eff_threads = hardware_budget.clamp_workers(int(threads))
    hw_pre = hardware_budget.enforce_memory_budget(context="aud_win_micro_bit1024_pre")

    blocked_wdo_in_dir: list[str] = []
    targets: list[Path] = []
    if input_files:
        for p in input_files:
            _validate_target_path_fail_closed(p)
            targets.append(p)
    else:
        root = ticks_dir or (REPO_ROOT / "data" / "mt5_raw" / "ticks_dom")
        if not root.is_dir():
            raise FileNotFoundError(f"BLOQUEADO (fail-closed): diretorio ticks_dom ausente: {root}")
        # Registra arquivos WDO presentes no diretorio como bloqueados (jamais lidos)
        for p in sorted(root.glob("*.parquet")):
            if _WDO_RE.search(p.name):
                blocked_wdo_in_dir.append(p.name)
        for fname in DEFAULT_TARGET_FILENAMES:
            cand = root / fname
            if cand.is_file():
                targets.append(cand)
        if not targets:
            # fallback: qualquer WIN*_ticks.parquet no diretorio (exceto WDO)
            for p in sorted(root.glob("WIN*_ticks.parquet")):
                if not _WDO_RE.search(p.name):
                    targets.append(p)

    if not targets:
        raise FileNotFoundError("BLOQUEADO (fail-closed): nenhum arquivo WIN *_ticks.parquet encontrado para auditoria.")

    con = duckdb.connect(database=":memory:")
    file_reports: list[dict[str, Any]] = []
    try:
        con.execute(f"SET memory_limit='{eff_mem}';")
        con.execute(f"SET threads={eff_threads};")
        con.execute("SET preserve_insertion_order=false;")
        for pq_file in targets:
            file_reports.append(_audit_single_win_parquet(con, pq_file))
    finally:
        con.close()

    hw_post = hardware_budget.enforce_memory_budget(context="aud_win_micro_bit1024_post")

    totals = {
        "files_audited": len(file_reports),
        "total_rows": sum(r["total_rows"] for r in file_reports),
        "quote_only": sum(r["categories"]["quote_only"] for r in file_reports),
        "trade_buy": sum(r["categories"]["trade_buy"] for r in file_reports),
        "trade_sell": sum(r["categories"]["trade_sell"] for r in file_reports),
        "quarantine_ambiguous_120": sum(r["categories"]["quarantine_ambiguous_120"] for r in file_reports),
        "quarantine_crossed_or_zero": sum(r["categories"]["quarantine_crossed_or_zero"] for r in file_reports),
        "quarantine_unknown_bits": sum(r["categories"]["quarantine_unknown_bits"] for r in file_reports),
    }

    any_unknown_bits = totals["quarantine_unknown_bits"] > 0
    overall_status = "BLOQUEADO" if any_unknown_bits else "PASS"
    reason = (
        f"UNKNOWN_FLAG_BITS_OUTSIDE_0x047E: {totals['quarantine_unknown_bits']} registros detectados"
        if any_unknown_bits
        else None
    )

    report = {
        "audit_id": AUDIT_ID,
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": overall_status,
        "reason": reason,
        "bitmasks": {
            "ext_bit_1024_hex": "0x0400",
            "known_mask_hex": "0x047E",
            "known_mask_int": KNOWN_MASK_047E,
        },
        "blocked_wdo_files_skipped": blocked_wdo_in_dir,
        "totals": totals,
        "files": file_reports,
        "duckdb": {
            "version": duckdb.__version__,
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
            "operational_decision": "BLOQUEADO" if any_unknown_bits else "AGUARDAR",
            "wdo_costs_validated": False,
            "converters_fail_closed_unchanged": True,
        },
        "hardware": {
            "pre_rss_mb": hw_pre["rss_mb"],
            "post_rss_mb": hw_post["rss_mb"],
            "max_ram_gb": hw_post["max_ram_gb"],
            "within_budget": hw_post["within_budget"],
        },
    }

    _atomic_write_json(out_json, report)
    report["output_json"] = str(out_json.resolve())
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            f"Auditoria somente-leitura e quarentena {AUDIT_ID} sobre ticks WIN "
            "(bitmask 0x0400, segregacao quote_only vs trade_buy/trade_sell, fail-closed WDO e bits fora de 0x047E)."
        )
    )
    parser.add_argument(
        "--ticks-dir",
        type=Path,
        default=REPO_ROOT / "data" / "mt5_raw" / "ticks_dom",
        help="Diretorio com arquivos WIN*_ticks.parquet (padrao: data/mt5_raw/ticks_dom).",
    )
    parser.add_argument(
        "--input",
        type=Path,
        action="append",
        default=None,
        help="Arquivo Parquet WIN explicito (pode ser repetido; bloqueia WDO em fail-closed).",
    )
    parser.add_argument(
        "--out-json",
        type=Path,
        default=REPO_ROOT / "artifacts" / "aud_win_micro_bit1024_001_v1_seed42.json",
        help="Caminho de saida atomica do relatorio JSON.",
    )
    parser.add_argument(
        "--memory-limit",
        default="1GB",
        help="Limite DuckDB (padrao 1GB; teto constitucional v3.1 <= 2.5GB).",
    )
    parser.add_argument("--threads", type=int, default=2, help="Threads DuckDB (<= 2).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report = run_audit_win_micro_bit1024(
            ticks_dir=args.ticks_dir,
            input_files=args.input,
            out_json=args.out_json,
            memory_limit=args.memory_limit,
            threads=args.threads,
        )
    except Exception as exc:
        print(
            json.dumps(
                {
                    "audit_id": AUDIT_ID,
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
                },
                indent=2,
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
