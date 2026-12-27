"""Agregador isolado de barras M1 de microestrutura WIN em quarentena (DuckDB streaming ZSTD).

Conformidade constitucional estrita (MANIFESTO_PRUMO_QUANT.md v3.1):
- Somente leitura sobre os arquivos Parquet brutos em `data/mt5_raw/ticks_dom/` (jamais sobrescreve).
- Nao altera nem afrouxa fail-closed de nenhum conversor existente e nao promove estrategia.
- Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true,
  PRUMO_ORDERS_ENABLED=false, entry_permitted=false, decisao AGUARDAR (ou BLOQUEADO em falha).
- Processa exclusivamente contratos individuais WIN (ex.: WING27, WINZ26).
- Bloqueio fail-closed para:
  * qualquer arquivo WDO/DOL (SINACOR costs_validated=false),
  * series continuas sem L1 como WIN$N_ticks.parquet (ou 100% L1 zerado/inativo),
  * qualquer flag com bit fora da mascara conhecida `0x047E` ou NULL.
- Orcamento computacional v3.1: DuckDB streaming `memory_limit='1GB'` (teto <= 2.50 GB),
  `threads <= 2`, escrita atomica `.tmp` -> `os.replace` e manifesto SHA-256 com RSS.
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

SCHEMA_VERSION = "prumo-win-micro-m1-quarantine-v1"
HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming

BITMASK_EXT_1024 = 0x0400  # 1024
KNOWN_MASK_047E = 0x047E   # 1150 = 1024 | 64 | 32 | 16 | 8 | 4 | 2

EPOCH_MODE_BRT_PACKED_AS_UTC = "MT5_BROKER_BRT_PACKED_AS_UTC"
EPOCH_MODE_TRUE_UTC = "TRUE_UTC_EPOCH"
VALID_EPOCH_MODES = frozenset({EPOCH_MODE_BRT_PACKED_AS_UTC, EPOCH_MODE_TRUE_UTC})

_MEM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(MB|MIB|GB|GIB)\s*$", re.IGNORECASE)
_WDO_RE = re.compile(r"(^|[\\/_\-])(WDO|DOL)", re.IGNORECASE)
# Contratos individuais B3 WIN: WIN + letra de vencimento par (G,J,M,Q,V,Z) + 2 digitos de ano
_WIN_INDIVIDUAL_CONTRACT_RE = re.compile(r"^(WIN[GJMQVZ]\d{2})(?:_|$)", re.IGNORECASE)
_WIN_CONTINUOUS_RE = re.compile(r"^WIN(?:\$|@|_CONT|FUT)", re.IGNORECASE)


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


def _sql_quote(text: str) -> str:
    return text.replace("'", "''")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def extract_individual_win_contract_fail_closed(path: Path) -> str:
    """Valida e extrai o codigo de contrato individual WIN (ex.: WING27, WINZ26); bloqueia WDO e WIN$N."""
    name = path.name
    upper_name = name.upper()
    upper_parent = path.parent.name.upper()

    if _WDO_RE.search(upper_name) or upper_parent.startswith(("WDO", "DOL")):
        raise ValueError(
            f"BLOQUEADO (fail-closed): contrato WDO/SINACOR proibido (costs_validated=false): {name}"
        )
    if _WIN_CONTINUOUS_RE.match(upper_name) or "$" in upper_name or "@" in upper_name:
        raise ValueError(
            f"BLOQUEADO (fail-closed): serie continua sem L1 ({name}) proibida em build_win_micro_m1; "
            "use apenas contratos individuais WIN (ex.: WING27, WINZ26)."
        )
    match = _WIN_INDIVIDUAL_CONTRACT_RE.match(upper_name)
    if not match:
        raise ValueError(
            f"BLOQUEADO (fail-closed): nome de arquivo nao corresponde a contrato individual WIN B3 "
            f"(WIN[G,J,M,Q,V,Z]YY): {name}"
        )
    return match.group(1).upper()


def _build_contract_micro_m1(
    con: duckdb.DuckDBPyConnection,
    pq_path: Path,
    out_root: Path,
    epoch_mode: str,
) -> dict[str, Any]:
    contract = extract_individual_win_contract_fail_closed(pq_path)
    if not pq_path.is_file():
        raise FileNotFoundError(f"BLOQUEADO (fail-closed): arquivo de ticks ausente: {pq_path}")

    source_sha = sha256_file_stream(pq_path)
    quoted_in = _sql_quote(str(pq_path.resolve()))

    desc = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{quoted_in}');").fetchall()
    cols_lower = {str(r[0]).lower(): str(r[0]) for r in desc}
    for req in ("bid", "ask", "flags"):
        if req not in cols_lower:
            raise ValueError(f"BLOQUEADO (fail-closed): coluna obrigatoria '{req}' ausente em {pq_path.name}")

    ts_col = cols_lower.get("time_msc") or cols_lower.get("time")
    if ts_col is None:
        raise ValueError(f"BLOQUEADO (fail-closed): coluna temporal ('time_msc' ou 'time') ausente em {pq_path.name}")
    is_msc = ts_col.lower() == "time_msc"

    vol_col = cols_lower.get("volume")
    vol_real_col = cols_lower.get("volume_real")
    if vol_col is None and vol_real_col is None:
        raise ValueError(f"BLOQUEADO (fail-closed): coluna de volume ('volume'/'volume_real') ausente em {pq_path.name}")

    qb = '"' + cols_lower["bid"].replace('"', '""') + '"'
    qa = '"' + cols_lower["ask"].replace('"', '""') + '"'
    qf = '"' + cols_lower["flags"].replace('"', '""') + '"'
    qt = '"' + ts_col.replace('"', '""') + '"'

    if vol_real_col and vol_col:
        qvr = '"' + vol_real_col.replace('"', '""') + '"'
        qv = '"' + vol_col.replace('"', '""') + '"'
        vol_expr = f"COALESCE(NULLIF(CAST({qvr} AS DOUBLE), 0.0), CAST({qv} AS DOUBLE), 0.0)"
    elif vol_col:
        qv = '"' + vol_col.replace('"', '""') + '"'
        vol_expr = f"COALESCE(CAST({qv} AS DOUBLE), 0.0)"
    else:
        qvr = '"' + vol_real_col.replace('"', '""') + '"'  # type: ignore[union-attr]
        vol_expr = f"COALESCE(CAST({qvr} AS DOUBLE), 0.0)"

    # Conversao explicita para UTC real sem duplo offset (Ciclo 91: MT5 Rico-PRD empacota BRT como epoch UTC)
    raw_ts_expr = f"epoch_ms(CAST({qt} AS BIGINT))" if is_msc else f"to_timestamp(CAST({qt} AS DOUBLE))"
    if epoch_mode == EPOCH_MODE_BRT_PACKED_AS_UTC:
        utc_ts_expr = f"CAST(({raw_ts_expr} + INTERVAL 3 HOUR) AS TIMESTAMPTZ)"
    else:
        utc_ts_expr = f"CAST({raw_ts_expr} AS TIMESTAMPTZ)"

    # 1) Pre-auditoria fail-closed: bits desconhecidos fora de 0x047E, NULLs, dataset vazio ou 100% L1 zerado
    con.execute("DROP VIEW IF EXISTS _ticks_stage;")
    con.execute(
        f"""
        CREATE TEMP VIEW _ticks_stage AS
        SELECT
            date_trunc('minute', {utc_ts_expr}) AS datetime_utc,
            CAST({qb} AS DOUBLE) AS bid,
            CAST({qa} AS DOUBLE) AS ask,
            {vol_expr} AS vol,
            TRY_CAST({qf} AS BIGINT) AS flg,
            CASE WHEN TRY_CAST({qf} AS BIGINT) IS NULL THEN NULL
                 ELSE (TRY_CAST({qf} AS BIGINT) & ~CAST({BITMASK_EXT_1024} AS BIGINT))
            END AS core_flg,
            CASE WHEN TRY_CAST({qf} AS BIGINT) IS NULL THEN 1
                 WHEN (TRY_CAST({qf} AS BIGINT) & ~CAST({KNOWN_MASK_047E} AS BIGINT)) <> 0 THEN 1
                 ELSE 0
            END AS has_unknown_bits,
            CASE WHEN CAST({qb} AS DOUBLE) IS NULL OR CAST({qa} AS DOUBLE) IS NULL
                   OR CAST({qb} AS DOUBLE) <= 0 OR CAST({qa} AS DOUBLE) <= 0
                   OR CAST({qb} AS DOUBLE) >= CAST({qa} AS DOUBLE)
                 THEN 1 ELSE 0
            END AS is_crossed_or_zero
        FROM read_parquet('{quoted_in}');
        """
    )

    qa_row = con.execute(
        """
        SELECT
            COUNT(*) AS total_ticks,
            SUM(has_unknown_bits) AS unknown_bits_rows,
            SUM(CASE WHEN is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS valid_l1_ticks,
            SUM(CASE WHEN core_flg = 56 AND is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS trade_buy_ticks,
            SUM(CASE WHEN core_flg = 88 AND is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS trade_sell_ticks,
            SUM(CASE WHEN core_flg = 120 THEN 1 ELSE 0 END) AS neutral_120_ticks,
            SUM(CASE WHEN core_flg IN (2, 4, 6) THEN 1 ELSE 0 END) AS quote_only_ticks,
            SUM(is_crossed_or_zero) AS crossed_or_zero_ticks,
            SUM(CASE WHEN vol < 0 THEN 1 ELSE 0 END) AS neg_vol_ticks
        FROM _ticks_stage;
        """
    ).fetchone()

    total_ticks = int(qa_row[0] or 0)
    unknown_bits_rows = int(qa_row[1] or 0)
    valid_l1_ticks = int(qa_row[2] or 0)
    neg_vol_ticks = int(qa_row[8] or 0)

    if total_ticks <= 0:
        raise ValueError(f"BLOQUEADO (fail-closed): arquivo de ticks vazio: {pq_path.name}")
    if neg_vol_ticks > 0:
        raise ValueError(f"BLOQUEADO (fail-closed): volume negativo detectado em {pq_path.name}: {neg_vol_ticks}")
    if unknown_bits_rows > 0:
        unk_rows = con.execute(
            "SELECT COALESCE(CAST(flg AS VARCHAR), 'NULL') AS f, COUNT(*) FROM _ticks_stage "
            "WHERE has_unknown_bits = 1 GROUP BY 1 ORDER BY 2 DESC;"
        ).fetchall()
        unk_map = {str(r[0]): int(r[1]) for r in unk_rows}
        raise ValueError(
            f"BLOQUEADO (fail-closed): bits de flag desconhecidos fora de 0x047E em {pq_path.name}: {unk_map}"
        )
    if valid_l1_ticks <= 0:
        raise ValueError(
            f"BLOQUEADO (fail-closed): nenhum tick com livro L1 valido (bid>0, ask>0, bid<ask) em {pq_path.name}"
        )

    # 2) Agregacao M1 UTC + escrita atomica ZSTD particionada por contrato
    contract_dir = out_root / f"contract={contract}"
    contract_dir.mkdir(parents=True, exist_ok=True)
    final_pq = contract_dir / "data.parquet"
    tmp_pq = contract_dir / "data.parquet.tmp"
    if tmp_pq.exists():
        tmp_pq.unlink()

    quoted_tmp = _sql_quote(str(tmp_pq.resolve()))
    contract_q = _sql_quote(contract)

    try:
        con.execute(
            f"""
            COPY (
                SELECT
                    datetime_utc,
                    CAST('{contract_q}' AS VARCHAR) AS contract,
                    CAST(SUM(CASE WHEN core_flg = 56 AND is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS BIGINT) AS buy_trades,
                    CAST(SUM(CASE WHEN core_flg = 88 AND is_crossed_or_zero = 0 THEN 1 ELSE 0 END) AS BIGINT) AS sell_trades,
                    CAST(SUM(CASE WHEN core_flg = 120 THEN 1 ELSE 0 END) AS BIGINT) AS neutral_120_trades,
                    CAST(SUM(CASE WHEN core_flg IN (2, 4, 6) THEN 1 ELSE 0 END) AS BIGINT) AS quote_only_count,
                    CAST(SUM(is_crossed_or_zero) AS BIGINT) AS crossed_or_zero_count,
                    CAST(COALESCE(SUM(CASE WHEN core_flg = 56 AND is_crossed_or_zero = 0 THEN vol ELSE 0.0 END), 0.0) AS DOUBLE) AS buy_vol,
                    CAST(COALESCE(SUM(CASE WHEN core_flg = 88 AND is_crossed_or_zero = 0 THEN vol ELSE 0.0 END), 0.0) AS DOUBLE) AS sell_vol,
                    CAST(
                        COALESCE(SUM(CASE WHEN core_flg = 56 AND is_crossed_or_zero = 0 THEN vol ELSE 0.0 END), 0.0)
                        - COALESCE(SUM(CASE WHEN core_flg = 88 AND is_crossed_or_zero = 0 THEN vol ELSE 0.0 END), 0.0)
                        AS DOUBLE
                    ) AS delta_vol,
                    CAST(MEDIAN(CASE WHEN is_crossed_or_zero = 0 THEN (ask - bid) ELSE NULL END) AS DOUBLE) AS spread_median_pts
                FROM _ticks_stage
                GROUP BY datetime_utc
                ORDER BY datetime_utc ASC
            ) TO '{quoted_tmp}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000);
            """
        )
        os.replace(tmp_pq, final_pq)
    finally:
        if tmp_pq.exists():
            try:
                tmp_pq.unlink()
            except OSError:
                pass

    out_sha = sha256_file_stream(final_pq)
    out_q = _sql_quote(str(final_pq.resolve()))
    agg = con.execute(
        f"""
        SELECT
            COUNT(*) AS m1_bars,
            CAST(MIN(datetime_utc) AS VARCHAR) AS min_utc,
            CAST(MAX(datetime_utc) AS VARCHAR) AS max_utc,
            CAST(SUM(buy_trades) AS BIGINT),
            CAST(SUM(sell_trades) AS BIGINT),
            CAST(SUM(neutral_120_trades) AS BIGINT),
            CAST(SUM(quote_only_count) AS BIGINT),
            CAST(SUM(crossed_or_zero_count) AS BIGINT),
            CAST(SUM(buy_vol) AS DOUBLE),
            CAST(SUM(sell_vol) AS DOUBLE),
            CAST(SUM(delta_vol) AS DOUBLE),
            CAST(MEDIAN(spread_median_pts) AS DOUBLE)
        FROM read_parquet('{out_q}');
        """
    ).fetchone()

    return {
        "contract": contract,
        "source_file": pq_path.name,
        "source_path": str(pq_path.resolve()),
        "source_sha256": source_sha,
        "output_path": str(final_pq.resolve()),
        "output_rel_path": f"contract={contract}/data.parquet",
        "output_sha256": out_sha,
        "output_size_bytes": final_pq.stat().st_size,
        "compression": "ZSTD",
        "input_ticks": {
            "total_ticks": total_ticks,
            "valid_l1_ticks": valid_l1_ticks,
            "trade_buy_ticks": int(qa_row[3] or 0),
            "trade_sell_ticks": int(qa_row[4] or 0),
            "neutral_120_ticks": int(qa_row[5] or 0),
            "quote_only_ticks": int(qa_row[6] or 0),
            "crossed_or_zero_ticks": int(qa_row[7] or 0),
            "unknown_bits_ticks": 0,
        },
        "m1_summary": {
            "bars": int(agg[0] or 0),
            "min_datetime_utc": agg[1],
            "max_datetime_utc": agg[2],
            "buy_trades": int(agg[3] or 0),
            "sell_trades": int(agg[4] or 0),
            "neutral_120_trades": int(agg[5] or 0),
            "quote_only_count": int(agg[6] or 0),
            "crossed_or_zero_count": int(agg[7] or 0),
            "buy_vol": round(float(agg[8] or 0.0), 4),
            "sell_vol": round(float(agg[9] or 0.0), 4),
            "delta_vol": round(float(agg[10] or 0.0), 4),
            "median_of_spread_median_pts": round(float(agg[11]), 4) if agg[11] is not None else None,
        },
    }


def build_win_micro_m1(
    *,
    ticks_dir: Path | None = None,
    input_files: Sequence[Path] | None = None,
    out_dir: Path = REPO_ROOT / "data" / "parquet" / "micro_m1",
    manifest_json: Path = REPO_ROOT / "artifacts" / "win_micro_m1_build_seed42.json",
    epoch_mode: str = EPOCH_MODE_BRT_PACKED_AS_UTC,
    memory_limit: str | None = None,
    threads: int = 2,
) -> dict[str, Any]:
    """Constrói barras M1 de microestrutura em quarentena para contratos individuais WIN."""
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
    if epoch_mode not in VALID_EPOCH_MODES:
        raise ValueError(f"BLOQUEADO (fail-closed): epoch_mode invalido {epoch_mode!r}; use {sorted(VALID_EPOCH_MODES)}")

    eff_threads = hardware_budget.clamp_workers(int(threads))
    hw_pre = hardware_budget.enforce_memory_budget(context="build_win_micro_m1_pre")

    blocked_wdo: list[str] = []
    blocked_continuous: list[str] = []
    targets: list[Path] = []

    if input_files:
        for p in input_files:
            extract_individual_win_contract_fail_closed(p)
            targets.append(p)
    else:
        root = ticks_dir or (REPO_ROOT / "data" / "mt5_raw" / "ticks_dom")
        if not root.is_dir():
            raise FileNotFoundError(f"BLOQUEADO (fail-closed): diretorio ticks_dom ausente: {root}")
        for p in sorted(root.glob("*_ticks.parquet")):
            uname = p.name.upper()
            if _WDO_RE.search(uname):
                blocked_wdo.append(p.name)
            elif _WIN_CONTINUOUS_RE.match(uname) or "$" in uname or "@" in uname:
                blocked_continuous.append(p.name)
            elif _WIN_INDIVIDUAL_CONTRACT_RE.match(uname):
                targets.append(p)

    if not targets:
        raise FileNotFoundError(
            "BLOQUEADO (fail-closed): nenhum arquivo de contrato individual WIN (*_ticks.parquet) elegivel encontrado."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(database=":memory:")
    contracts_out: list[dict[str, Any]] = []
    try:
        con.execute(f"SET memory_limit='{eff_mem}';")
        con.execute(f"SET threads={eff_threads};")
        con.execute("SET preserve_insertion_order=false;")
        con.execute("SET TimeZone='UTC';")

        for pq_file in targets:
            contracts_out.append(_build_contract_micro_m1(con, pq_file, out_dir, epoch_mode=epoch_mode))
    finally:
        con.close()

    hw_post = hardware_budget.enforce_memory_budget(context="build_win_micro_m1_post")

    totals = {
        "contracts_built": len(contracts_out),
        "total_m1_bars": sum(c["m1_summary"]["bars"] for c in contracts_out),
        "total_input_ticks": sum(c["input_ticks"]["total_ticks"] for c in contracts_out),
        "buy_trades": sum(c["m1_summary"]["buy_trades"] for c in contracts_out),
        "sell_trades": sum(c["m1_summary"]["sell_trades"] for c in contracts_out),
        "neutral_120_trades": sum(c["m1_summary"]["neutral_120_trades"] for c in contracts_out),
        "quote_only_count": sum(c["m1_summary"]["quote_only_count"] for c in contracts_out),
        "crossed_or_zero_count": sum(c["m1_summary"]["crossed_or_zero_count"] for c in contracts_out),
        "buy_vol": round(sum(c["m1_summary"]["buy_vol"] for c in contracts_out), 4),
        "sell_vol": round(sum(c["m1_summary"]["sell_vol"] for c in contracts_out), 4),
        "delta_vol": round(sum(c["m1_summary"]["delta_vol"] for c in contracts_out), 4),
    }

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "PASS",
        "epoch_mode": epoch_mode,
        "output_dir": str(out_dir.resolve()),
        "compression": "ZSTD",
        "schema_columns": [
            "datetime_utc",
            "contract",
            "buy_trades",
            "sell_trades",
            "neutral_120_trades",
            "quote_only_count",
            "crossed_or_zero_count",
            "buy_vol",
            "sell_vol",
            "delta_vol",
            "spread_median_pts",
        ],
        "bitmasks": {
            "ext_bit_1024_hex": "0x0400",
            "known_mask_hex": "0x047E",
            "known_mask_int": KNOWN_MASK_047E,
        },
        "blocked_wdo_files_skipped": blocked_wdo,
        "blocked_continuous_or_non_l1_files_skipped": blocked_continuous,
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
            "strategy_promoted": False,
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Constrói barras M1 de microestrutura em quarentena (Parquet ZSTD particionado por contrato WIN) "
            "a partir de ticks individuais, com bloqueio fail-closed para WDO, WIN$N e bits fora de 0x047E."
        )
    )
    parser.add_argument(
        "--ticks-dir",
        type=Path,
        default=REPO_ROOT / "data" / "mt5_raw" / "ticks_dom",
        help="Diretorio de entrada com *_ticks.parquet (padrao: data/mt5_raw/ticks_dom).",
    )
    parser.add_argument(
        "--input",
        type=Path,
        action="append",
        default=None,
        help="Arquivo individual WIN explicito (pode ser repetido; bloqueia WDO e WIN$N fail-closed).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "data" / "parquet" / "micro_m1",
        help="Diretorio de saida Parquet ZSTD particionado por contrato.",
    )
    parser.add_argument(
        "--manifest-json",
        type=Path,
        default=REPO_ROOT / "artifacts" / "win_micro_m1_build_seed42.json",
        help="Caminho do manifesto JSON de auditoria SHA-256.",
    )
    parser.add_argument(
        "--epoch-mode",
        default=EPOCH_MODE_BRT_PACKED_AS_UTC,
        choices=sorted(VALID_EPOCH_MODES),
        help="Convencao do epoch time_msc (padrao MT5 Rico-PRD: MT5_BROKER_BRT_PACKED_AS_UTC).",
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
        manifest = build_win_micro_m1(
            ticks_dir=args.ticks_dir,
            input_files=args.input,
            out_dir=args.out_dir,
            manifest_json=args.manifest_json,
            epoch_mode=args.epoch_mode,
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
