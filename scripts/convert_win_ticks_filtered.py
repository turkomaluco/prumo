"""Conversor streaming de ticks pesados WIN com filtro de crosses/quarentena (Item 5).

Conformidade constitucional estrita (MANIFESTO_PRUMO_QUANT.md v3.1):
- 100% SOMENTE LEITURA sobre os arquivos brutos (jamais sobrescreve nem altera conversores existentes).
- Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true,
  PRUMO_ORDERS_ENABLED=false, entry_permitted=false, status AGUARDAR, WDO/SINACOR bloqueado.
- Bloqueio fail-closed para:
  * qualquer arquivo WDO/DOL (SINACOR validated=false),
  * series continuas trade-only sem L1 como WIN$N para output L1 (ou 0 ticks com L1 valido),
  * qualquer flag com bit fora de 0x047E ou NULL,
  * memory_limit > 2.50 GB (teto constitucional v3.1 Secao 11).
- Segregacao via core = (flags & ~0x0400):
  * trade_buy (56), trade_sell (88), quote_only ({2, 4, 6}) com bid>0, ask>0, bid<ask -> l1_clean.parquet
  * quarantine_ambiguous_120 (120) e quarantine_crossed_or_zero (bid<=0, ask<=0 ou bid>=ask) -> quarantine.parquet
- Saida exclusivamente em pasta de quarentena `data/parquet/ticks_filtered/` (Parquet ZSTD,
  escrita atomica `.tmp` -> `os.replace`) e manifesto SHA-256 + RSS em
  `artifacts/win_ticks_filtered_build_seed42.json`.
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

SCHEMA_VERSION = "prumo-win-ticks-filtered-quarantine-v1"
HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming

BITMASK_EXT_1024 = 0x0400  # 1024
KNOWN_MASK_047E = 0x047E   # 1150

BITMASK_047E_DECOMPOSITION: dict[str, Any] = {
    "ext_bit_1024_hex": "0x0400",
    "known_mask_hex": "0x047E",
    "known_mask_int": KNOWN_MASK_047E,
    "bits": {
        "0x0002": {"int": 2, "name": "TICK_FLAG_BID", "role": "quote_only_sem_trade"},
        "0x0004": {"int": 4, "name": "TICK_FLAG_ASK", "role": "quote_only_sem_trade"},
        "0x0008": {"int": 8, "name": "TICK_FLAG_LAST", "role": "ultimo_negocio"},
        "0x0010": {"int": 16, "name": "TICK_FLAG_VOLUME", "role": "volume_negocio"},
        "0x0020": {"int": 32, "name": "TICK_FLAG_BUY", "role": "agressao_compra"},
        "0x0040": {"int": 64, "name": "TICK_FLAG_SELL", "role": "agressao_venda"},
        "0x0400": {
            "int": 1024,
            "name": "TICK_FLAG_MT5_EXT_1024",
            "role": "bit_estendido_mt5_b3_removido_apenas_em_core_flag_para_segregacao_em_quarentena_sem_afrouxar_fail_closed",
        },
    },
    "quarantine_policy": {
        "l1_clean_core_flags": [2, 4, 6, 56, 88],
        "ambiguous_quarantine_core_flags": [120],
        "crossed_or_zero_l1": "bid<=0 OR ask<=0 OR bid>=ask -> quarantine.parquet",
        "unmapped_known_core_flags": "fail_closed_conservation_abort",
        "unknown_bits_outside_0x047E": "fail_closed_abort_zero_parquet_written",
    },
}

_MEM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(MB|MIB|GB|GIB)\s*$", re.IGNORECASE)
_WDO_RE = re.compile(r"(^|[\\/_\-])(WDO|DOL)", re.IGNORECASE)
_WIN_INDIVIDUAL_RE = re.compile(r"^(WIN[GJMQVZ]\d{2})(?:_|$)", re.IGNORECASE)
_WIN_CONTINUOUS_RE = re.compile(r"^WIN(?:\$|@|_CONT|FUT)", re.IGNORECASE)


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


def _sql_quote(text: str) -> str:
    return text.replace("'", "''")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def validate_individual_l1_win_path(path: Path) -> str:
    """Aceita apenas contratos individuais WIN B3; bloqueia WDO/SINACOR e series continuas sem L1 (WIN$N)."""
    name = path.name
    upper = name.upper()
    parent_upper = path.parent.name.upper()
    if _WDO_RE.search(upper) or parent_upper.startswith(("WDO", "DOL")):
        raise ValueError(f"BLOQUEADO (fail-closed): arquivo WDO/SINACOR proibido (validated=false): {name}")
    if _WIN_CONTINUOUS_RE.match(upper) or "$" in upper or "@" in upper:
        raise ValueError(
            f"BLOQUEADO (fail-closed): serie trade-only continua sem L1 ({name}) proibida para output L1."
        )
    m = _WIN_INDIVIDUAL_RE.match(upper)
    if not m:
        raise ValueError(
            f"BLOQUEADO (fail-closed): contrato fora do padrao individual WIN B3 (WIN[G,J,M,Q,V,Z]YY): {name}"
        )
    return m.group(1).upper()


def _detect_source_relation_sql(path: Path) -> str:
    q = _sql_quote(str(path.resolve()))
    suf = path.suffix.lower()
    if suf == ".parquet":
        return f"read_parquet('{q}')"
    if suf in {".csv", ".tsv", ".txt"}:
        return f"read_csv_auto('{q}', header=true)"
    raise ValueError(f"BLOQUEADO (fail-closed): formato nao suportado: {path.suffix!r}")


def _convert_single_contract(
    con: duckdb.DuckDBPyConnection,
    src_path: Path,
    out_root: Path,
) -> dict[str, Any]:
    contract = validate_individual_l1_win_path(src_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"BLOQUEADO (fail-closed): arquivo de ticks ausente: {src_path}")

    source_sha = sha256_file_stream(src_path)
    rel_sql = _detect_source_relation_sql(src_path)

    con.execute("DROP VIEW IF EXISTS _raw_src;")
    con.execute(f"CREATE TEMP VIEW _raw_src AS SELECT * FROM {rel_sql};")
    desc = con.execute("DESCRIBE _raw_src;").fetchall()
    cols_lower = {str(r[0]).lower().strip("<>"): str(r[0]) for r in desc}
    for req in ("bid", "ask", "flags"):
        if req not in cols_lower:
            raise ValueError(f"BLOQUEADO (fail-closed): coluna obrigatoria '{req}' ausente em {src_path.name}")

    qb = '"' + cols_lower["bid"].replace('"', '""') + '"'
    qa = '"' + cols_lower["ask"].replace('"', '""') + '"'
    qf = '"' + cols_lower["flags"].replace('"', '""') + '"'

    con.execute("DROP VIEW IF EXISTS _classified_ticks;")
    con.execute(
        f"""
        CREATE TEMP VIEW _classified_ticks AS
        SELECT
            _raw_src.*,
            TRY_CAST({qf} AS BIGINT) AS _flg_i,
            CASE WHEN TRY_CAST({qf} AS BIGINT) IS NULL THEN NULL
                 ELSE (TRY_CAST({qf} AS BIGINT) & ~CAST({BITMASK_EXT_1024} AS BIGINT))
            END AS core_flag,
            CASE WHEN TRY_CAST({qf} AS BIGINT) IS NULL THEN 1
                 WHEN (TRY_CAST({qf} AS BIGINT) & ~CAST({KNOWN_MASK_047E} AS BIGINT)) <> 0 THEN 1
                 ELSE 0
            END AS _has_unknown_bits,
            CASE WHEN TRY_CAST({qf} AS BIGINT) IS NOT NULL
                  AND (TRY_CAST({qf} AS BIGINT) & CAST({BITMASK_EXT_1024} AS BIGINT)) <> 0
                 THEN 1 ELSE 0
            END AS _has_bit_1024,
            CASE WHEN CAST({qb} AS DOUBLE) IS NULL OR CAST({qa} AS DOUBLE) IS NULL
                   OR CAST({qb} AS DOUBLE) <= 0 OR CAST({qa} AS DOUBLE) <= 0
                   OR CAST({qb} AS DOUBLE) >= CAST({qa} AS DOUBLE)
                 THEN 1 ELSE 0
            END AS _is_crossed_or_zero,
            CASE
                WHEN CAST({qb} AS DOUBLE) IS NULL OR CAST({qa} AS DOUBLE) IS NULL
                     OR CAST({qb} AS DOUBLE) <= 0 OR CAST({qa} AS DOUBLE) <= 0
                    THEN 'absent_or_zero'
                WHEN CAST({qb} AS DOUBLE) = CAST({qa} AS DOUBLE)
                    THEN 'locked_book'
                WHEN CAST({qb} AS DOUBLE) > CAST({qa} AS DOUBLE)
                    THEN 'crossed_book'
                ELSE 'normal_l1'
            END AS l1_book_state
        FROM _raw_src;
        """
    )

    stats = con.execute(
        """
        SELECT
            COUNT(*) AS total_rows,
            SUM(_has_unknown_bits) AS unknown_bits_rows,
            SUM(CASE WHEN core_flag = 56 AND _is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS trade_buy,
            SUM(CASE WHEN core_flag = 88 AND _is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS trade_sell,
            SUM(CASE WHEN core_flag IN (2, 4, 6) AND _is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS quote_only_clean,
            SUM(CASE WHEN core_flag IN (2, 4, 6) THEN 1 ELSE 0 END) AS quote_only_total,
            SUM(CASE WHEN core_flag = 120 THEN 1 ELSE 0 END) AS quarantine_ambiguous_120,
            SUM(_is_crossed_or_zero) AS quarantine_crossed_or_zero,
            SUM(CASE WHEN _is_crossed_or_zero = 0 AND core_flag IN (56, 88, 2, 4, 6) THEN 1 ELSE 0 END) AS l1_clean_rows,
            SUM(CASE WHEN _is_crossed_or_zero = 1 OR core_flag = 120 THEN 1 ELSE 0 END) AS quarantine_rows,
            SUM(_has_bit_1024) AS rows_with_bit_1024,
            SUM(CASE WHEN l1_book_state = 'absent_or_zero' THEN 1 ELSE 0 END) AS absent_or_zero_rows,
            SUM(CASE WHEN l1_book_state = 'locked_book' THEN 1 ELSE 0 END) AS locked_book_rows,
            SUM(CASE WHEN l1_book_state = 'crossed_book' THEN 1 ELSE 0 END) AS crossed_book_rows
        FROM _classified_ticks;
        """
    ).fetchone()

    total_rows = int(stats[0] or 0)
    unknown_bits = int(stats[1] or 0)
    l1_clean_rows = int(stats[8] or 0)
    quarantine_rows = int(stats[9] or 0)
    rows_with_bit_1024 = int(stats[10] or 0)
    rows_without_bit_1024 = total_rows - rows_with_bit_1024
    absent_or_zero_rows = int(stats[11] or 0)
    locked_book_rows = int(stats[12] or 0)
    crossed_book_rows = int(stats[13] or 0)

    if total_rows <= 0:
        raise ValueError(f"BLOQUEADO (fail-closed): arquivo vazio: {src_path.name}")
    if unknown_bits > 0:
        unk = con.execute(
            "SELECT COALESCE(CAST(_flg_i AS VARCHAR), 'NULL'), COUNT(*) FROM _classified_ticks "
            "WHERE _has_unknown_bits = 1 GROUP BY 1 ORDER BY 2 DESC;"
        ).fetchall()
        raise ValueError(
            f"BLOQUEADO (fail-closed): bits de flag fora de 0x047E detectados em {src_path.name}: "
            f"{ {str(r[0]): int(r[1]) for r in unk} }"
        )
    if (l1_clean_rows + quarantine_rows) != total_rows:
        unmapped = con.execute(
            "SELECT COALESCE(CAST(core_flag AS VARCHAR), 'NULL'), COUNT(*) FROM _classified_ticks "
            "WHERE NOT ((_is_crossed_or_zero = 0 AND core_flag IN (56, 88, 2, 4, 6)) "
            "OR (_is_crossed_or_zero = 1 OR core_flag = 120)) GROUP BY 1 ORDER BY 2 DESC;"
        ).fetchall()
        raise ValueError(
            f"BLOQUEADO (fail-closed): quebra de conservacao de contagem em {src_path.name}: "
            f"l1_clean_rows({l1_clean_rows}) + quarantine_rows({quarantine_rows}) != total_rows({total_rows}); "
            f"core_flags_nao_mapeadas={ {str(r[0]): int(r[1]) for r in unmapped} }"
        )
    if l1_clean_rows <= 0:
        raise ValueError(
            f"BLOQUEADO (fail-closed): 0 linhas L1 limpas em {src_path.name} (serie sem livro L1 valido)."
        )

    contract_dir = out_root / f"contract={contract}"
    contract_dir.mkdir(parents=True, exist_ok=True)
    clean_pq = contract_dir / "l1_clean.parquet"
    clean_tmp = contract_dir / "l1_clean.parquet.tmp"
    quar_pq = contract_dir / "quarantine.parquet"
    quar_tmp = contract_dir / "quarantine.parquet.tmp"

    for tmp in (clean_tmp, quar_tmp):
        if tmp.exists():
            tmp.unlink()

    try:
        con.execute(
            f"""
            COPY (
                SELECT
                    * EXCLUDE (_flg_i, _has_unknown_bits, _has_bit_1024, _is_crossed_or_zero),
                    CASE
                        WHEN core_flag = 56 THEN 'trade_buy'
                        WHEN core_flag = 88 THEN 'trade_sell'
                        ELSE 'quote_only'
                    END AS event_class
                FROM _classified_ticks
                WHERE _is_crossed_or_zero = 0 AND core_flag IN (56, 88, 2, 4, 6)
            ) TO '{_sql_quote(str(clean_tmp.resolve()))}'
            (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000);
            """
        )
        os.replace(clean_tmp, clean_pq)

        quar_sha = None
        quar_size = 0
        if quarantine_rows > 0:
            con.execute(
                f"""
                COPY (
                    SELECT
                        * EXCLUDE (_flg_i, _has_unknown_bits, _has_bit_1024, _is_crossed_or_zero),
                        CASE
                            WHEN core_flag = 120 AND _is_crossed_or_zero = 1 THEN 'quarantine_ambiguous_120_and_crossed'
                            WHEN core_flag = 120 THEN 'quarantine_ambiguous_120'
                            ELSE 'quarantine_crossed_or_zero'
                        END AS quarantine_reason
                    FROM _classified_ticks
                    WHERE _is_crossed_or_zero = 1 OR core_flag = 120
                ) TO '{_sql_quote(str(quar_tmp.resolve()))}'
                (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000);
                """
            )
            os.replace(quar_tmp, quar_pq)
            quar_sha = sha256_file_stream(quar_pq)
            quar_size = quar_pq.stat().st_size
        elif quar_pq.exists():
            quar_pq.unlink()

        # Revalidacao fail-closed pos-escrita: soma exata das linhas gravadas deve igualar total_rows
        written_clean = int(
            con.execute(f"SELECT COUNT(*) FROM read_parquet('{_sql_quote(str(clean_pq.resolve()))}');").fetchone()[0]
        )
        written_quar = (
            int(con.execute(f"SELECT COUNT(*) FROM read_parquet('{_sql_quote(str(quar_pq.resolve()))}');").fetchone()[0])
            if quar_sha
            else 0
        )
        if written_clean != l1_clean_rows or written_quar != quarantine_rows or (written_clean + written_quar) != total_rows:
            for p_bad in (clean_pq, quar_pq):
                if p_bad.exists():
                    p_bad.unlink()
            raise RuntimeError(
                f"BLOQUEADO (fail-closed): divergencia de conservacao pos-escrita em {src_path.name}: "
                f"written_clean={written_clean}, written_quar={written_quar}, total_rows={total_rows}"
            )
    finally:
        for tmp in (clean_tmp, quar_tmp):
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    return {
        "contract": contract,
        "source_file": src_path.name,
        "source_path": str(src_path.resolve()),
        "source_sha256": source_sha,
        "l1_clean_path": str(clean_pq.resolve()),
        "l1_clean_sha256": sha256_file_stream(clean_pq),
        "l1_clean_size_bytes": clean_pq.stat().st_size,
        "quarantine_path": str(quar_pq.resolve()) if quar_sha else None,
        "quarantine_sha256": quar_sha,
        "quarantine_size_bytes": quar_size,
        "compression": "ZSTD",
        "bit_1024_breakdown": {
            "rows_with_bit_1024": rows_with_bit_1024,
            "rows_without_bit_1024": rows_without_bit_1024,
            "role": BITMASK_047E_DECOMPOSITION["bits"]["0x0400"]["role"],
        },
        "l1_anomaly_breakdown": {
            "absent_or_zero": absent_or_zero_rows,
            "locked_bid_eq_ask": locked_book_rows,
            "crossed_bid_gt_ask": crossed_book_rows,
            "sum_l1_anomalies": absent_or_zero_rows + locked_book_rows + crossed_book_rows,
            "matches_quarantine_crossed_or_zero": (
                (absent_or_zero_rows + locked_book_rows + crossed_book_rows) == int(stats[7] or 0)
            ),
        },
        "conservation_check": {
            "total_rows": total_rows,
            "l1_clean_rows": l1_clean_rows,
            "quarantine_rows": quarantine_rows,
            "sum_clean_plus_quarantine": l1_clean_rows + quarantine_rows,
            "unaccounted_rows": total_rows - (l1_clean_rows + quarantine_rows),
            "exact_match": (l1_clean_rows + quarantine_rows) == total_rows,
        },
        "counts": {
            "total_rows": total_rows,
            "l1_clean_rows": l1_clean_rows,
            "quarantine_rows": quarantine_rows,
            "trade_buy": int(stats[2] or 0),
            "trade_sell": int(stats[3] or 0),
            "quote_only_clean": int(stats[4] or 0),
            "quote_only_total": int(stats[5] or 0),
            "quarantine_ambiguous_120": int(stats[6] or 0),
            "quarantine_crossed_or_zero": int(stats[7] or 0),
            "quarantine_unknown_bits": 0,
        },
    }


def convert_win_ticks_filtered(
    *,
    ticks_dir: Path | None = None,
    input_files: Sequence[Path] | None = None,
    out_dir: Path = REPO_ROOT / "data" / "parquet" / "ticks_filtered",
    manifest_json: Path = REPO_ROOT / "artifacts" / "win_ticks_filtered_build_seed42.json",
    memory_limit: str | None = None,
    threads: int = 2,
) -> dict[str, Any]:
    """Converte ticks WIN individuais segregando L1 limpo e quarentena em `data/parquet/ticks_filtered/`."""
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
    hw_pre = hardware_budget.enforce_memory_budget(context="convert_win_ticks_filtered_pre")

    blocked_wdo: list[str] = []
    blocked_continuous: list[str] = []
    targets: list[Path] = []

    if input_files:
        for p in input_files:
            validate_individual_l1_win_path(p)
            targets.append(p)
    else:
        root = ticks_dir or (REPO_ROOT / "data" / "mt5_raw" / "ticks_dom")
        if not root.is_dir():
            raise FileNotFoundError(f"BLOQUEADO (fail-closed): diretorio de ticks ausente: {root}")
        for p in sorted(root.glob("*_ticks.parquet")):
            uname = p.name.upper()
            if _WDO_RE.search(uname):
                blocked_wdo.append(p.name)
            elif _WIN_CONTINUOUS_RE.match(uname) or "$" in uname or "@" in uname:
                blocked_continuous.append(p.name)
            elif _WIN_INDIVIDUAL_RE.match(uname):
                targets.append(p)

    if not targets:
        raise FileNotFoundError(
            "BLOQUEADO (fail-closed): nenhum arquivo individual WIN (*_ticks.parquet) elegivel encontrado."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(database=":memory:")
    contracts_out: list[dict[str, Any]] = []
    try:
        con.execute(f"SET memory_limit='{eff_mem}';")
        con.execute(f"SET threads={eff_threads};")
        con.execute("SET preserve_insertion_order=false;")
        for p in targets:
            contracts_out.append(_convert_single_contract(con, p, out_dir))
    finally:
        con.close()

    hw_post = hardware_budget.enforce_memory_budget(context="convert_win_ticks_filtered_post")

    totals = {
        "contracts_converted": len(contracts_out),
        "total_rows": sum(c["counts"]["total_rows"] for c in contracts_out),
        "l1_clean_rows": sum(c["counts"]["l1_clean_rows"] for c in contracts_out),
        "quarantine_rows": sum(c["counts"]["quarantine_rows"] for c in contracts_out),
        "rows_with_bit_1024": sum(c["bit_1024_breakdown"]["rows_with_bit_1024"] for c in contracts_out),
        "rows_without_bit_1024": sum(c["bit_1024_breakdown"]["rows_without_bit_1024"] for c in contracts_out),
        "trade_buy": sum(c["counts"]["trade_buy"] for c in contracts_out),
        "trade_sell": sum(c["counts"]["trade_sell"] for c in contracts_out),
        "quote_only_clean": sum(c["counts"]["quote_only_clean"] for c in contracts_out),
        "quote_only_total": sum(c["counts"]["quote_only_total"] for c in contracts_out),
        "quarantine_ambiguous_120": sum(c["counts"]["quarantine_ambiguous_120"] for c in contracts_out),
        "quarantine_crossed_or_zero": sum(c["counts"]["quarantine_crossed_or_zero"] for c in contracts_out),
        "quarantine_unknown_bits": 0,
        "conservation_exact_match": all(c["conservation_check"]["exact_match"] for c in contracts_out),
    }

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "PASS",
        "output_dir": str(out_dir.resolve()),
        "compression": "ZSTD",
        "bitmasks": BITMASK_047E_DECOMPOSITION,
        "blocked_wdo_files_skipped": blocked_wdo,
        "blocked_non_l1_continuous_skipped": blocked_continuous,
        "totals": totals,
        "contracts": contracts_out,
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
            "operational_decision": "AGUARDAR",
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
    _atomic_write_json(manifest_json, manifest)
    manifest["manifest_json"] = str(manifest_json.resolve())
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Converte ticks pesados WIN individuais para pasta de quarentena `data/parquet/ticks_filtered/` "
            "(Parquet ZSTD) segregando L1 limpo e quarentena em fail-closed."
        )
    )
    parser.add_argument("--ticks-dir", type=Path, default=REPO_ROOT / "data" / "mt5_raw" / "ticks_dom")
    parser.add_argument("--input", type=Path, action="append", default=None)
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "data" / "parquet" / "ticks_filtered")
    parser.add_argument("--manifest-json", type=Path, default=REPO_ROOT / "artifacts" / "win_ticks_filtered_build_seed42.json")
    parser.add_argument("--memory-limit", default="1GB")
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args(argv)
    try:
        manifest = convert_win_ticks_filtered(
            ticks_dir=args.ticks_dir,
            input_files=args.input,
            out_dir=args.out_dir,
            manifest_json=args.manifest_json,
            memory_limit=args.memory_limit,
            threads=args.threads,
        )
        print(json.dumps(manifest, indent=2, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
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


if __name__ == "__main__":
    raise SystemExit(main())
