"""Missão 02 — Pipeline Canônico de Ingestão, Segregação de Rollover e Proteção de Holdout.

Área isolada de pesquisa (`research/mission02_canonical_base/`).
Regras constitucionais e inegociáveis:
- Preserva 100% dos CSVs originais em modo imutável (somente leitura, rastreados por SHA-256).
- Nunca altera MANIFESTO_PRUMO_QUANT.md, params.yaml, holdout_policy.yaml ou lógica de produção.
- Mantém PRUMO_SEED=42, orders_enabled=False, entry_permitted=False, fail_closed=True,
  WDO.costs_validated=False (bloqueado), decisão operacional AGUARDAR.
- Zero pesquisa de alpha, zero grid search, zero novos indicadores ou estratégias.
- Hardware alvo: Intel Celeron 6305 / 8 GB RAM (PyArrow streaming 8 MiB/bloco, DuckDB <= 1 GB,
  threads <= 2, teto RSS <= 2,5 GB).
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import json
import math
import os
import re
import statistics
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = REPO_ROOT / "engine"
MISSION01_DIR = REPO_ROOT / "research" / "mission01_data_audit"
for _p in (ENGINE_DIR, MISSION01_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from prumo_engine import broker_costs, hardware_budget, holdout_guard  # noqa: E402
import audit_historical_base as m01  # noqa: E402

BRT = timezone(timedelta(hours=-3))
PRUMO_SEED = 42

# Sessões com gap estrutural já auditadas nos Ciclos 71–78 (MT5 M1 ajustado WIN$ x WDO$)
QUARANTINED_M1_GAP_SESSIONS: frozenset[str] = frozenset({
    "2024-09-27",
    "2025-06-03",
    "2025-08-21",
})

# Limiares de truncamento silencioso
PROFITCHART_ROW_CAP = 100_000
MAX_ALLOWED_LEADING_DATE_GAP_DAYS = 90

# Políticas formais de rollover (Entrega B)
ROLLOVER_POLICIES: dict[str, dict[str, Any]] = {
    "adjusted_continuous": {
        "series_type": "adjusted_continuous",
        "executable_prices_allowed": False,
        "requires_formal_conversion": True,
        "allowed_usages": ["RESEARCH_RETURNS_EX_HOLDOUT"],
        "prohibited_usages": [
            "EXECUTION_VALIDATION",
            "TICK_SLIPPAGE_SIMULATION",
            "LIVE_ORDERS",
            "HOLDOUT_DISCOVERY",
        ],
        "description": (
            "Série contínua retro-ajustada multiplicativamente sem preço bruto nem fator de rolagem por barra. "
            "Uso restrito a retornos percentuais/log (bps) ex-Holdout; proibida como preço executável (Manifesto Seção 5.1)."
        ),
    },
    "unadjusted_continuous": {
        "series_type": "unadjusted_continuous",
        "executable_prices_allowed": False,
        "requires_formal_conversion": False,
        "allowed_usages": [
            "RESEARCH_RETURNS_EX_HOLDOUT",
            "EXECUTION_DIAGNOSTIC_EX_ROLLOVER_AND_QUARANTINE",
        ],
        "prohibited_usages": ["LIVE_ORDERS", "HOLDOUT_DISCOVERY"],
        "description": (
            "Série contínua não ajustada (ex.: WIN$N): preserva preços brutos na grade B3, "
            "mas exige quarentena de gaps inter-sessão e isolamento de datas de rolagem bimestral."
        ),
    },
    "dated_contract": {
        "series_type": "dated_contract",
        "executable_prices_allowed": True,
        "requires_formal_conversion": False,
        "allowed_usages": [
            "RESEARCH_RETURNS_EX_HOLDOUT",
            "EXECUTION_VALIDATION",
            "TICK_SLIPPAGE_SIMULATION",
        ],
        "prohibited_usages": ["LIVE_ORDERS", "HOLDOUT_DISCOVERY"],
        "description": (
            "Contrato individual datado B3 (ex.: WINZ26, WING27, WDOF27): elegível para validação de execução "
            "e simulação fiel de tick/slippage exclusivamente quando costs_validated=True."
        ),
    },
    "unadjusted_ticks_trade_only": {
        "series_type": "unadjusted_ticks_trade_only",
        "executable_prices_allowed": False,
        "requires_formal_conversion": False,
        "allowed_usages": ["MICROSTRUCTURE_TAPE_DIAGNOSTIC_EX_HOLDOUT"],
        "prohibited_usages": [
            "SPREAD_BBO_EXECUTION",
            "EXECUTION_VALIDATION",
            "LIVE_ORDERS",
            "HOLDOUT_DISCOVERY",
        ],
        "description": (
            "Tape de negócios em milissegundos na grade B3 (0% off-tick), porém sem Bid/Ask (FLAGS=56 trade-only). "
            "Impróprio para reconstrução de spread BBO/DOM e parcialmente selado pelo Holdout expanded_m1_win."
        ),
    },
}


class CanonicalGovernanceError(RuntimeError):
    """Erro base fail-closed da camada canônica de dados."""


class RolloverPolicyViolationError(CanonicalGovernanceError):
    """Levantada ao tentar usar série incompatível (ex.: ajustada como preço executável ou WDO bloqueado)."""


class CanonicalHoldoutBlockedError(PermissionError):
    """Levantada em qualquer tentativa não autorizada de leitura sobre Holdout ou Embargo."""


class IngestionIntegrityError(CanonicalGovernanceError):
    """Levantada em falhas estruturais, truncamento silencioso ou tentativa de merge entre fontes incompatíveis."""


def _canonical_json_sha256(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _hash_partition_files(part_files: list[Path], base_dir: Path) -> str:
    """Hash determinístico SHA-256 sobre todos os arquivos Parquet do dataset em ordem lexicográfica."""
    entries: list[dict[str, Any]] = []
    for p in sorted(part_files, key=lambda x: x.relative_to(base_dir).as_posix()):
        entries.append({
            "rel_path": p.relative_to(base_dir).as_posix(),
            "size_bytes": p.stat().st_size,
            "sha256": m01.sha256_file_streaming(p),
        })
    return _canonical_json_sha256(entries)


@functools.lru_cache(maxsize=8192)
def classify_holdout_zone(session_date: str) -> str:
    """Classifica um pregão ISO (YYYY-MM-DD) contra as fronteiras congeladas de `holdout_policy.yaml` (cacheado por data)."""
    ov_def, _ = holdout_guard.find_holdout_overlaps(session_date, session_date, boundary_profile="default")
    if ov_def:
        return "HOLDOUT_DEFAULT"
    ov_emb, _ = holdout_guard.find_embargo_overlaps(session_date, session_date, boundary_profile="expanded_m1_win")
    if ov_emb:
        return "EMBARGO_EXPANDED"
    ov_exp, _ = holdout_guard.find_holdout_overlaps(session_date, session_date, boundary_profile="expanded_m1_win")
    if any(r == ["2026-11-24", "2026-12-16"] for r in ov_exp):
        return "HOLDOUT_EXPANDED"
    return "EX_HOLDOUT"


def _parse_advertised_dates_from_filename(file_name: str) -> tuple[str | None, str | None]:
    """Extrai intervalo anunciado no nome do arquivo (DD-MM-YYYY_DD-MM-YYYY ou YYYYMMDDHHMM_YYYYMMDDHHMM)."""
    m_pc = re.search(r"(\d{2})-(\d{2})-(\d{4})_(\d{2})-(\d{2})-(\d{4})", file_name)
    if m_pc:
        d0 = f"{m_pc.group(3)}-{m_pc.group(2)}-{m_pc.group(1)}"
        d1 = f"{m_pc.group(6)}-{m_pc.group(5)}-{m_pc.group(4)}"
        return d0, d1
    m_mt5 = re.search(r"(\d{4})(\d{2})(\d{2})\d{4}_(\d{4})(\d{2})(\d{2})\d{4}", file_name)
    if m_mt5:
        d0 = f"{m_mt5.group(1)}-{m_mt5.group(2)}-{m_mt5.group(3)}"
        d1 = f"{m_mt5.group(4)}-{m_mt5.group(5)}-{m_mt5.group(6)}"
        return d0, d1
    return None, None


def detect_silent_truncation(file_name: str, origin: str, granularity: str, valid_rows: int, min_day: str | None) -> dict[str, Any]:
    """Detecta truncamento silencioso (teto de 100.000 linhas ProfitChart ou lacuna inicial > 90 dias)."""
    adv_start, adv_end = _parse_advertised_dates_from_filename(file_name)
    reasons: list[str] = []
    leading_gap_days: int | None = None

    if origin == "PROFITCHART_NELOGICA_EXPORT" and granularity == "M1" and valid_rows == PROFITCHART_ROW_CAP:
        reasons.append(f"profitchart_row_cap_reached_{PROFITCHART_ROW_CAP}")

    if adv_start and min_day:
        try:
            gap = (date.fromisoformat(min_day) - date.fromisoformat(adv_start)).days
            leading_gap_days = gap
            if gap > MAX_ALLOWED_LEADING_DATE_GAP_DAYS:
                reasons.append(
                    f"leading_date_truncation_{gap}d_missing (advertised={adv_start}, actual_min={min_day})"
                )
        except ValueError:
            pass

    return {
        "truncated": bool(reasons),
        "advertised_start": adv_start,
        "advertised_end": adv_end,
        "actual_min_day": min_day,
        "leading_gap_days": leading_gap_days,
        "reasons": reasons,
    }


def _record_holdout_audit_event(audit_log_path: Path, event: dict[str, Any]) -> None:
    audit_log_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")


ALLOWED_TICK_DUPLICATE_POLICIES: frozenset[str] = frozenset({
    "INCLUDE_ALL",
    "EXCLUDE_EXACT_CONSECUTIVE_DUPLICATE",
})


def _resolve_dataset_dir(storage_path: str | Path, *, catalog_path: Path | None = None, repo_root: Path = REPO_ROOT) -> Path:
    ds_dir = Path(storage_path)
    if ds_dir.is_absolute():
        return ds_dir
    if catalog_path is not None:
        cand_cat = (catalog_path.parent / ds_dir).resolve()
        if cand_cat.exists():
            return cand_cat
    return (repo_root / ds_dir).resolve()


def verify_canonical_dataset_integrity(
    ds_meta: dict[str, Any],
    *,
    catalog_path: Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Verifica criptograficamente todas as partições Parquet em disco contra `dataset_sha256` (fail-closed)."""
    ds_id = str(ds_meta.get("dataset_id", "UNKNOWN"))
    expected_sha = str(ds_meta.get("dataset_sha256") or "").strip().lower()
    expected_parts = int(ds_meta.get("partition_files_count", 0))
    if len(expected_sha) != 64 or expected_parts < 1:
        raise IngestionIntegrityError(
            f"Metadados de integridade inválidos/incompletos para {ds_id} (fail-closed)"
        )
    ds_dir = _resolve_dataset_dir(ds_meta["storage_path"], catalog_path=catalog_path, repo_root=repo_root)
    if not ds_dir.is_dir():
        raise IngestionIntegrityError(f"Diretório de partições ausente em disco para {ds_id}: {ds_dir}")

    stray_tmps = sorted(ds_dir.rglob("*.tmp"))
    if stray_tmps:
        raise IngestionIntegrityError(
            f"Resíduos temporários (.tmp) encontrados em {ds_id} (ingestão interrompida/incompleta): "
            f"{[p.name for p in stray_tmps[:5]]}"
        )

    glob_pattern = "date=*/data.parquet" if ds_meta.get("granularity") == "TICK_MS" else "year=*/data.parquet"
    part_files = sorted(ds_dir.glob(glob_pattern))
    if len(part_files) != expected_parts:
        raise IngestionIntegrityError(
            f"Contagem de partições divergente em {ds_id}: esperado={expected_parts}, encontrado={len(part_files)}"
        )

    actual_sha = _hash_partition_files(part_files, ds_dir)
    if actual_sha != expected_sha:
        raise IngestionIntegrityError(
            f"Corrupção/adulteração detectada em {ds_id} (mismatch SHA-256 fail-closed): "
            f"esperado={expected_sha[:16]}..., calculado={actual_sha[:16]}..."
        )
    return {
        "dataset_id": ds_id,
        "verified": True,
        "partition_files_count": len(part_files),
        "dataset_sha256": actual_sha,
    }


def enforce_canonical_holdout_guard(
    *,
    dataset_id: str,
    start_date: str,
    end_date: str,
    audit_log_path: Path,
    allow_sealed_holdout_once: bool = False,
    audit_reason: str | None = None,
    policy_path: Path | None = None,
) -> dict[str, Any]:
    """Proteção fail-closed unificada de Holdout/Embargo (Entrega C): bloqueia, registra JSONL e proíbe fallback silencioso."""
    # Valida formato ISO-8601 estrito (YYYY-MM-DD)
    try:
        d0 = date.fromisoformat(str(start_date).strip()[:10])
        d1 = date.fromisoformat(str(end_date).strip()[:10])
    except ValueError as exc:
        raise ValueError(f"Datas inválidas para consulta canônica: {start_date!r}..{end_date!r}") from exc
    if d0 > d1:
        raise ValueError(f"Intervalo invertido: {d0.isoformat()} > {d1.isoformat()}")

    s0, s1 = d0.isoformat(), d1.isoformat()
    ov_def, _ = holdout_guard.find_holdout_overlaps(s0, s1, boundary_profile="default", policy_path=policy_path)
    ov_emb, _ = holdout_guard.find_embargo_overlaps(s0, s1, boundary_profile="expanded_m1_win", policy_path=policy_path)
    ov_exp_all, _ = holdout_guard.find_holdout_overlaps(s0, s1, boundary_profile="expanded_m1_win", policy_path=policy_path)
    ov_exp = [r for r in ov_exp_all if r == ["2026-11-24", "2026-12-16"]]

    overlaps: list[dict[str, Any]] = []
    if ov_def:
        overlaps.append({"zone": "HOLDOUT_DEFAULT", "ranges": ov_def})
    if ov_emb:
        overlaps.append({"zone": "EMBARGO_EXPANDED", "ranges": ov_emb})
    if ov_exp:
        overlaps.append({"zone": "HOLDOUT_EXPANDED", "ranges": ov_exp})

    if not overlaps:
        return {
            "allowed": True,
            "dataset_id": dataset_id,
            "requested_start": s0,
            "requested_end": s1,
            "overlaps": [],
            "orders_enabled": False,
        }

    # Qualquer invasão de embargo ou holdout sem autorização auditada (>= 15 chars) bloqueia em fail-closed
    reason_clean = (audit_reason or "").strip()
    is_embargo = bool(ov_emb)
    if is_embargo or not allow_sealed_holdout_once or len(reason_clean) < 15:
        block_reason = (
            "Acesso à zona de embargo selada estritamente proibido (fail-closed, sem fallback silencioso)"
            if is_embargo
            else (
                "Acesso ao Holdout selado bloqueado sem flag allow_sealed_holdout_once=True e justificativa auditável (>= 15 chars)"
            )
        )
        event = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "event_type": "HOLDOUT_ACCESS_BLOCKED",
            "action": "BLOCKED_FAIL_CLOSED",
            "dataset_id": dataset_id,
            "requested_start": s0,
            "requested_end": s1,
            "overlapped_zones": overlaps,
            "reason": block_reason,
            "caller_reason": reason_clean,
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
        }
        _record_holdout_audit_event(audit_log_path, event)
        raise CanonicalHoldoutBlockedError(
            f"BLOQUEADO (Holdout/Embargo fail-closed): dataset={dataset_id}, periodo={s0}..{s1}, "
            f"zonas={[o['zone'] for o in overlaps]}, motivo={block_reason}"
        )

    # Leitura única explicitamente auditada (somente Holdout, nunca embargo)
    event_ok = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "event_type": "HOLDOUT_AUDITED_SINGLE_EVAL",
        "action": "ALLOWED_AUDITED_ONCE",
        "dataset_id": dataset_id,
        "requested_start": s0,
        "requested_end": s1,
        "overlapped_zones": overlaps,
        "reason": reason_clean,
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }
    _record_holdout_audit_event(audit_log_path, event_ok)
    return {
        "allowed": True,
        "audited_holdout_access": True,
        "dataset_id": dataset_id,
        "requested_start": s0,
        "requested_end": s1,
        "overlaps": overlaps,
        "orders_enabled": False,
    }


def assert_dataset_allowed_for_usage(
    dataset_meta: dict[str, Any],
    *,
    usage: str,
    formal_rollover_conversion_validated: bool = False,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Impõe política de rollover (Entrega B) e trava constitucional de custos WDO antes de qualquer uso."""
    u = str(usage).strip().upper()
    ds_id = str(dataset_meta.get("dataset_id", "UNKNOWN"))
    sym = str(dataset_meta.get("symbol", "UNKNOWN")).upper()
    rp = dataset_meta.get("rollover_policy") or {}
    series_type = str(rp.get("series_type", "unknown"))
    policy_spec = ROLLOVER_POLICIES.get(series_type)

    if policy_spec is None:
        raise RolloverPolicyViolationError(f"Política de rollover desconhecida ({series_type}) em {ds_id} (fail-closed)")

    if u == "LIVE_ORDERS" or u == "HOLDOUT_DISCOVERY":
        raise RolloverPolicyViolationError(f"Uso '{u}' estritamente proibido pelo Manifesto v3.1 para {ds_id}")

    # Regra 8: WDO bloqueado enquanto costs_validated=False
    eff_cfg = config_dir if config_dir is not None else (REPO_ROOT / "config")
    if sym == "WDO":
        wdo_cost = broker_costs.resolve_broker_costs(eff_cfg, symbol="WDO", broker_id="inter")
        if not bool(wdo_cost.get("validated", False)) and u in {
            "EXECUTION_VALIDATION",
            "TICK_SLIPPAGE_SIMULATION",
            "ALPHA_APPROVAL",
            "PAPER_PROMOTION",
        }:
            raise RolloverPolicyViolationError(
                f"WDO bloqueado (costs_validated=false): uso '{u}' recusado em {ds_id} (fail-closed)"
            )

    # Entrega B: séries ajustadas NUNCA podem ser usadas como preços executáveis sem conversão formal validada
    if series_type == "adjusted_continuous" and u in {"EXECUTION_VALIDATION", "TICK_SLIPPAGE_SIMULATION"}:
        if not formal_rollover_conversion_validated:
            raise RolloverPolicyViolationError(
                f"Série ajustada ({ds_id}) NÃO pode ser usada para '{u}' sem conversão formal validada "
                "para preços brutos + fator de rolagem (Manifesto Seção 5.1)."
            )

    if u in set(policy_spec["prohibited_usages"]) and not (
        series_type == "adjusted_continuous" and formal_rollover_conversion_validated and u in {"EXECUTION_VALIDATION", "TICK_SLIPPAGE_SIMULATION"}
    ):
        raise RolloverPolicyViolationError(
            f"Uso '{u}' proibido pela política '{series_type}' do dataset {ds_id}"
        )

    return {
        "allowed": True,
        "dataset_id": ds_id,
        "symbol": sym,
        "usage": u,
        "series_type": series_type,
        "orders_enabled": False,
        "entry_permitted": False,
    }


def read_canonical_dataset(
    catalog_path: Path,
    *,
    dataset_id: str,
    start_date: str,
    end_date: str,
    usage: str = "RESEARCH_RETURNS_EX_HOLDOUT",
    exclude_blocked_sessions: bool = True,
    allow_sealed_holdout_once: bool = False,
    audit_reason: str | None = None,
    formal_rollover_conversion_validated: bool = False,
    limit: int | None = None,
    policy_path: Path | None = None,
    verify_integrity: bool = True,
    tick_duplicate_policy: str | None = None,
) -> dict[str, Any]:
    """Camada de leitura canônica com guarda fail-closed de Rollover, WDO, Holdout, Integridade SHA-256 e Duplicatas de Ticks."""
    hardware_budget.enforce_memory_budget(context=f"read_canonical:{dataset_id}:start")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    ds_map = {d["dataset_id"]: d for d in catalog.get("canonical_datasets", [])}
    if dataset_id not in ds_map:
        raise KeyError(f"Dataset canônico não encontrado no catálogo: {dataset_id}")
    ds_meta = ds_map[dataset_id]

    assert_dataset_allowed_for_usage(
        ds_meta,
        usage=usage,
        formal_rollover_conversion_validated=formal_rollover_conversion_validated,
    )

    # Política explícita obrigatória de leitura de duplicatas para datasets TICK_MS (Entrega D / Errata)
    eff_tick_policy: str | None = None
    if ds_meta.get("granularity") == "TICK_MS":
        if not tick_duplicate_policy or str(tick_duplicate_policy).strip().upper() not in ALLOWED_TICK_DUPLICATE_POLICIES:
            raise CanonicalGovernanceError(
                f"Dataset de ticks ({dataset_id}) exige tick_duplicate_policy explícita "
                f"em {sorted(ALLOWED_TICK_DUPLICATE_POLICIES)} (recebido={tick_duplicate_policy!r}; fail-closed)."
            )
        eff_tick_policy = str(tick_duplicate_policy).strip().upper()

    audit_log_path = catalog_path.parent / "holdout_access_audit.jsonl"
    guard_res = enforce_canonical_holdout_guard(
        dataset_id=dataset_id,
        start_date=start_date,
        end_date=end_date,
        audit_log_path=audit_log_path,
        allow_sealed_holdout_once=allow_sealed_holdout_once,
        audit_reason=audit_reason,
        policy_path=policy_path,
    )

    integrity_res: dict[str, Any] | None = None
    if verify_integrity:
        integrity_res = verify_canonical_dataset_integrity(ds_meta, catalog_path=catalog_path)

    ds_dir = _resolve_dataset_dir(ds_meta["storage_path"], catalog_path=catalog_path)
    glob_expr = (ds_dir / "**" / "*.parquet").as_posix().replace("'", "''")

    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute(f"SET threads={hardware_budget.clamp_workers(2)}")
    try:
        clauses = ["session_date_brt >= ?", "session_date_brt <= ?"]
        params: list[Any] = [start_date[:10], end_date[:10]]
        if exclude_blocked_sessions and ds_meta["granularity"] != "TICK_MS":
            clauses.append("session_blocked = FALSE")
        if eff_tick_policy == "EXCLUDE_EXACT_CONSECUTIVE_DUPLICATE":
            clauses.append("duplicate_class != 'EXACT_CONSECUTIVE_DUPLICATE'")
        lim_sql = f" LIMIT {int(limit)}" if limit is not None else ""
        sql = (
            f"SELECT * FROM read_parquet('{glob_expr}', hive_partitioning=true) "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY timestamp_utc ASC{lim_sql}"
        )
        cur = con.execute(sql, params)
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        con.close()

    return {
        "dataset_id": dataset_id,
        "usage": usage,
        "holdout_guard": guard_res,
        "integrity_check": integrity_res,
        "tick_duplicate_policy": eff_tick_policy,
        "row_count": len(rows),
        "rows": rows,
        "orders_enabled": False,
        "entry_permitted": False,
        "decision": "AGUARDAR",
    }


def _parse_ohlcv_csv_to_canonical_rows(
    path: Path,
    meta: dict[str, Any],
    *,
    quarantine_sessions: frozenset[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Lê um CSV OHLCV (MT5 ou ProfitChart), normaliza encoding/delimitador/timezone/unidades e registra rejeições."""
    enc = meta["encoding"]
    delim = "\t" if meta["delimiter"] == "\\t" else meta["delimiter"]
    origin = meta["origin"]
    symbol = meta["symbol"]
    gran = meta["granularity"]
    spec = m01.B3_SPECS.get(symbol)
    if spec is None:
        raise IngestionIntegrityError(f"Símbolo não suportado em {path.name}: {symbol}")
    tick_size = float(spec["tick_size"])
    reg_open = spec["regular_open"]
    reg_close = spec["regular_close"]

    rows_by_ts: dict[str, dict[str, Any]] = {}
    rejection_counts: Counter[str] = Counter()
    rejection_samples: list[dict[str, Any]] = []
    raw_rows = 0
    off_tick_count = 0

    def _reject(reason: str, line_no: int, raw_preview: str) -> None:
        rejection_counts[reason] += 1
        if len(rejection_samples) < 50:
            rejection_samples.append({"line": line_no, "reason": reason, "preview": raw_preview[:140]})

    with path.open("r", encoding=enc, errors="replace", newline="") as fh:
        header = fh.readline()
        if not header.strip():
            raise IngestionIntegrityError(f"Arquivo vazio ou sem cabeçalho: {path.name}")
        for line_no, raw_line in enumerate(fh, start=2):
            line = raw_line.strip()
            if not line:
                continue
            raw_rows += 1
            parts = line.split(delim)
            try:
                if origin == "MT5_OHLCV_EXPORT":
                    if len(parts) < 9 or any(p.strip() == "" for p in parts[:9]):
                        _reject("missing_or_null_column", line_no, line)
                        continue
                    d_str, t_str = parts[0].strip(), parts[1].strip()
                    if len(d_str) != 10 or len(t_str) < 8:
                        _reject("malformed_timestamp", line_no, line)
                        continue
                    dt_brt = datetime(
                        int(d_str[0:4]), int(d_str[5:7]), int(d_str[8:10]),
                        int(t_str[0:2]), int(t_str[3:5]), int(t_str[6:8]),
                        tzinfo=BRT,
                    )
                    op, hi, lo, cl = float(parts[2]), float(parts[3]), float(parts[4]), float(parts[5])
                    tick_vol = int(round(float(parts[6])))
                    vol_contracts = int(round(float(parts[7])))
                    vol_financial_brl: float | None = None
                    spread_raw = float(parts[8])
                    volume_unit = "contracts_and_tickvol"
                elif origin == "PROFITCHART_NELOGICA_EXPORT":
                    if gran == "D1":
                        if len(parts) < 8 or any(p.strip() == "" for p in parts[:8]):
                            _reject("missing_or_null_column", line_no, line)
                            continue
                        d_str = parts[1].strip()
                        t_str = "09:00:00"
                        if len(d_str) != 10:
                            _reject("malformed_timestamp", line_no, line)
                            continue
                        dt_brt = datetime(int(d_str[6:10]), int(d_str[3:5]), int(d_str[0:2]), 9, 0, 0, tzinfo=BRT)
                        op = m01.parse_ptbr_number(parts[2])
                        hi = m01.parse_ptbr_number(parts[3])
                        lo = m01.parse_ptbr_number(parts[4])
                        cl = m01.parse_ptbr_number(parts[5])
                        vol_financial_brl = m01.parse_ptbr_number(parts[6])
                        vol_contracts = int(round(m01.parse_ptbr_number(parts[7])))
                        tick_vol = None
                        spread_raw = None
                        volume_unit = "financial_brl_and_contracts"
                    else:
                        if len(parts) < 9 or any(p.strip() == "" for p in parts[:9]):
                            _reject("missing_or_null_column", line_no, line)
                            continue
                        d_str, t_str = parts[1].strip(), parts[2].strip()
                        if len(d_str) != 10 or len(t_str) < 8:
                            _reject("malformed_timestamp", line_no, line)
                            continue
                        dt_brt = datetime(
                            int(d_str[6:10]), int(d_str[3:5]), int(d_str[0:2]),
                            int(t_str[0:2]), int(t_str[3:5]), int(t_str[6:8]),
                            tzinfo=BRT,
                        )
                        op = m01.parse_ptbr_number(parts[3])
                        hi = m01.parse_ptbr_number(parts[4])
                        lo = m01.parse_ptbr_number(parts[5])
                        cl = m01.parse_ptbr_number(parts[6])
                        vol_financial_brl = m01.parse_ptbr_number(parts[7])
                        vol_contracts = int(round(m01.parse_ptbr_number(parts[8])))
                        tick_vol = None
                        spread_raw = None
                        volume_unit = "financial_brl_and_contracts"
                else:
                    raise IngestionIntegrityError(f"Origem OHLCV não suportada: {origin}")
            except (ValueError, IndexError):
                _reject("parse_error", line_no, line)
                continue

            if not (math.isfinite(op) and math.isfinite(hi) and math.isfinite(lo) and math.isfinite(cl)):
                _reject("non_finite_price", line_no, line)
                continue
            if op <= 0 or hi <= 0 or lo <= 0 or cl <= 0:
                _reject("non_positive_price", line_no, line)
                continue
            if hi < max(op, cl) - 1e-9 or lo > min(op, cl) + 1e-9 or hi < lo:
                _reject("ohlc_violation", line_no, line)
                continue
            if vol_contracts < 0 or (vol_financial_brl is not None and vol_financial_brl < 0) or (tick_vol is not None and tick_vol < 0):
                _reject("negative_volume", line_no, line)
                continue
            if gran != "D1" and (t_str < reg_open or t_str > reg_close):
                _reject("outside_regular_session_b3", line_no, line)
                continue

            dt_utc = dt_brt.astimezone(timezone.utc)
            ts_utc_str = dt_utc.isoformat()
            day_brt = dt_brt.strftime("%Y-%m-%d")

            on_grid = (
                m01.is_on_tick_grid(op, tick_size)
                and m01.is_on_tick_grid(hi, tick_size)
                and m01.is_on_tick_grid(lo, tick_size)
                and m01.is_on_tick_grid(cl, tick_size)
            )
            if not on_grid:
                off_tick_count += 1

            if ts_utc_str in rows_by_ts:
                _reject("duplicate_timestamp_within_file", line_no, line)
                continue

            is_blocked = day_brt in quarantine_sessions
            rows_by_ts[ts_utc_str] = {
                "timestamp_utc": ts_utc_str,
                "timestamp_brt": dt_brt.isoformat(),
                "session_date_brt": day_brt,
                "year": dt_brt.year,
                "symbol": symbol,
                "origin": origin,
                "granularity": gran,
                "series_type": "adjusted_continuous",
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl,
                "volume_contracts": vol_contracts,
                "volume_financial_brl": vol_financial_brl,
                "tick_volume": tick_vol,
                "spread_raw": spread_raw,
                "volume_unit": volume_unit,
                "is_on_b3_tick_grid": on_grid,
                "session_blocked": is_blocked,
                "block_reason": "cross_asset_gap_quarantine" if is_blocked else "",
                "holdout_zone": classify_holdout_zone(day_brt),
            }

    ordered_rows = [rows_by_ts[k] for k in sorted(rows_by_ts.keys())]
    stats = {
        "raw_rows": raw_rows,
        "accepted_rows": len(ordered_rows),
        "rejected_rows": sum(rejection_counts.values()),
        "rejection_breakdown": dict(rejection_counts),
        "rejection_samples": rejection_samples,
        "off_tick_rows": off_tick_count,
        "off_tick_pct": round((off_tick_count / max(1, len(ordered_rows))) * 100.0, 4),
    }
    return ordered_rows, stats


_OHLCV_ARROW_SCHEMA = pa.schema([
    ("timestamp_utc", pa.string()),
    ("timestamp_brt", pa.string()),
    ("session_date_brt", pa.string()),
    ("symbol", pa.string()),
    ("origin", pa.string()),
    ("granularity", pa.string()),
    ("series_type", pa.string()),
    ("open", pa.float64()),
    ("high", pa.float64()),
    ("low", pa.float64()),
    ("close", pa.float64()),
    ("volume_contracts", pa.int64()),
    ("volume_financial_brl", pa.float64()),
    ("tick_volume", pa.int64()),
    ("spread_raw", pa.float64()),
    ("volume_unit", pa.string()),
    ("is_on_b3_tick_grid", pa.bool_()),
    ("session_blocked", pa.bool_()),
    ("block_reason", pa.string()),
    ("holdout_zone", pa.string()),
])


def _write_ohlcv_partitioned_parquet(rows: list[dict[str, Any]], dataset_dir: Path) -> list[Path]:
    """Grava partições anuais ZSTD de forma determinística e transacional (staging .tmp -> commit atômico, limpeza em erro)."""
    by_year: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        by_year.setdefault(int(r["year"]), []).append(r)

    staged: list[tuple[Path, Path]] = []
    try:
        for yr in sorted(by_year.keys()):
            yr_rows = sorted(by_year[yr], key=lambda x: x["timestamp_utc"])
            part_dir = dataset_dir / f"year={yr}"
            part_dir.mkdir(parents=True, exist_ok=True)
            dest = part_dir / "data.parquet"
            tmp = part_dir / ".data.parquet.tmp"
            table = pa.Table.from_pydict(
                {col.name: [r[col.name] for r in yr_rows] for col in _OHLCV_ARROW_SCHEMA},
                schema=_OHLCV_ARROW_SCHEMA,
            )
            pq.write_table(table, tmp, compression="zstd", use_dictionary=True, write_statistics=True)
            staged.append((tmp, dest))
    except Exception:
        for tmp_p, _ in staged:
            if tmp_p.exists():
                try:
                    tmp_p.unlink()
                except OSError:
                    pass
        # Limpa eventual .tmp do ano corrente que falhou no meio da escrita
        if dataset_dir.is_dir():
            for stray in dataset_dir.rglob("*.tmp"):
                try:
                    stray.unlink()
                except OSError:
                    pass
        raise

    written: list[Path] = []
    for tmp_p, dest_p in staged:
        os.replace(tmp_p, dest_p)
        written.append(dest_p)
    return written


def _compute_ohlcv_quality_report(rows: list[dict[str, Any]], parse_stats: dict[str, Any], gran: str) -> dict[str, Any]:
    if not rows:
        return {"empty": True, **parse_stats}
    per_sess = Counter(r["session_date_brt"] for r in rows)
    sess_sorted = sorted(per_sess.keys())
    counts = [per_sess[d] for d in sess_sorted]
    med = float(statistics.median(counts)) if counts else 0.0
    incomp = [d for d in sess_sorted if gran != "D1" and per_sess[d] < 0.90 * med]
    hz_counts = dict(Counter(r["holdout_zone"] for r in rows))
    blocked_rows = sum(1 for r in rows if r["session_blocked"])
    vol_units = sorted({r["volume_unit"] for r in rows})
    return {
        "raw_rows": parse_stats["raw_rows"],
        "accepted_rows": len(rows),
        "rejected_rows": parse_stats["rejected_rows"],
        "rejection_breakdown": parse_stats["rejection_breakdown"],
        "rejection_samples": parse_stats["rejection_samples"][:10],
        "off_tick_rows": parse_stats["off_tick_rows"],
        "off_tick_pct": parse_stats["off_tick_pct"],
        "sessions_count": len(sess_sorted),
        "median_bars_per_session": med,
        "incomplete_sessions_count": len(incomp),
        "incomplete_sessions_sample": incomp[:10],
        "quarantined_blocked_rows": blocked_rows,
        "holdout_zone_row_counts": hz_counts,
        "volume_units": vol_units,
        "timezone_normalized": "America/Sao_Paulo (-03:00) -> UTC ISO-8601",
    }


_TICKS_ARROW_SCHEMA = pa.schema([
    ("raw_row_seq", pa.int64()),
    ("timestamp_utc", pa.string()),
    ("timestamp_brt", pa.string()),
    ("session_date_brt", pa.string()),
    ("symbol", pa.string()),
    ("bid", pa.float64()),
    ("ask", pa.float64()),
    ("last", pa.float64()),
    ("volume", pa.float64()),
    ("flags", pa.string()),
    ("is_on_b3_tick_grid", pa.bool_()),
    ("session_regular_ok", pa.bool_()),
    ("duplicate_class", pa.string()),
    ("holdout_zone", pa.string()),
])


def ingest_mt5_ticks_canonical_streaming(
    path: Path,
    dataset_dir: Path,
    *,
    symbol: str = "WIN",
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Ingere ticks MT5 (858,74 MiB) em passagem única PyArrow (8 MiB/bloco) SEM eliminar duplicatas (Entrega D).

    Preserva 100% dos registros originais (`raw_row_seq` 1..N) e classifica cada linha em:
    - `UNIQUE_MS`
    - `EXACT_CONSECUTIVE_DUPLICATE`
    - `SAME_MS_DISTINCT_EVENT`
    """
    t0 = time.perf_counter()
    source_sha = m01.sha256_file_streaming(path, chunk_bytes=4 * 1024 * 1024)
    tick_size = float(m01.B3_SPECS[symbol]["tick_size"])
    reg_open = m01.B3_SPECS[symbol]["regular_open"]
    reg_close = m01.B3_SPECS[symbol]["regular_close"]

    read_opts = pacsv.ReadOptions(block_size=8 * 1024 * 1024, use_threads=True)
    parse_opts = pacsv.ParseOptions(delimiter="\t")
    convert_opts = pacsv.ConvertOptions(
        column_types={
            "<DATE>": pa.string(),
            "<TIME>": pa.string(),
            "<BID>": pa.float64(),
            "<ASK>": pa.float64(),
            "<LAST>": pa.float64(),
            "<VOLUME>": pa.float64(),
            "<FLAGS>": pa.string(),
        },
        null_values=[""],
        strings_can_be_null=True,
    )

    writers: dict[str, pq.ParquetWriter] = {}
    tmp_paths: dict[str, tuple[Path, Path]] = {}
    dup_class_counts: Counter[str] = Counter()
    hz_counts: Counter[str] = Counter()
    per_session_counts: Counter[str] = Counter()

    total_rows = 0
    off_tick_rows = 0
    outside_reg_rows = 0
    has_bid_rows = 0
    has_ask_rows = 0
    first_ts_brt: str | None = None
    last_ts_brt: str | None = None
    seq_cursor = 0

    prev_tail: tuple[Any, ...] | None = None  # (d, t, bid, ask, last, vol, flg)

    def _eq_nullable(a: pa.Array, b: pa.Array) -> pa.Array:
        return pc.or_(pc.and_(pc.is_null(a), pc.is_null(b)), pc.fill_null(pc.equal(a, b), False))

    def _get_writer(day_iso: str) -> pq.ParquetWriter:
        if day_iso not in writers:
            pdir = dataset_dir / f"date={day_iso}"
            pdir.mkdir(parents=True, exist_ok=True)
            dest = pdir / "data.parquet"
            tmp = pdir / ".data.parquet.tmp"
            writers[day_iso] = pq.ParquetWriter(tmp, _TICKS_ARROW_SCHEMA, compression="zstd", use_dictionary=True, write_statistics=True)
            tmp_paths[day_iso] = (tmp, dest)
        return writers[day_iso]

    try:
        reader = pacsv.open_csv(path, read_options=read_opts, parse_options=parse_opts, convert_options=convert_opts)
        for batch in reader:
            n = batch.num_rows
            if n == 0:
                continue
            d_col = batch.column("<DATE>")
            t_col = batch.column("<TIME>")
            bid_col = batch.column("<BID>")
            ask_col = batch.column("<ASK>")
            last_col = batch.column("<LAST>")
            vol_col = batch.column("<VOLUME>")
            flg_col = batch.column("<FLAGS>")

            total_rows += n
            has_bid_rows += int(pc.sum(pc.is_valid(bid_col)).as_py() or 0)
            has_ask_rows += int(pc.sum(pc.is_valid(ask_col)).as_py() or 0)

            # Classificação 100% vetorizada em C++ (sem descartar nenhuma linha!)
            head_same_ms = False
            head_exact = False
            if prev_tail is not None:
                h_d = d_col[0].as_py()
                h_t = t_col[0].as_py()
                if h_d == prev_tail[0] and h_t == prev_tail[1]:
                    head_same_ms = True
                    h_sig = (h_d, h_t, bid_col[0].as_py(), ask_col[0].as_py(), last_col[0].as_py(), vol_col[0].as_py(), flg_col[0].as_py())
                    if h_sig == prev_tail:
                        head_exact = True

            if n >= 2:
                same_d = pc.fill_null(pc.equal(d_col.slice(1, n - 1), d_col.slice(0, n - 1)), False)
                same_t = pc.fill_null(pc.equal(t_col.slice(1, n - 1), t_col.slice(0, n - 1)), False)
                same_ms_tail = pc.and_(same_d, same_t)
                exact_tail = pc.and_(
                    same_ms_tail,
                    pc.and_(
                        _eq_nullable(last_col.slice(1, n - 1), last_col.slice(0, n - 1)),
                        pc.and_(
                            _eq_nullable(vol_col.slice(1, n - 1), vol_col.slice(0, n - 1)),
                            pc.and_(
                                _eq_nullable(flg_col.slice(1, n - 1), flg_col.slice(0, n - 1)),
                                pc.and_(
                                    _eq_nullable(bid_col.slice(1, n - 1), bid_col.slice(0, n - 1)),
                                    _eq_nullable(ask_col.slice(1, n - 1), ask_col.slice(0, n - 1)),
                                ),
                            ),
                        ),
                    ),
                )
                same_ms_full = pa.concat_arrays([pa.array([head_same_ms], type=pa.bool_()), same_ms_tail])
                exact_full = pa.concat_arrays([pa.array([head_exact], type=pa.bool_()), exact_tail])
            else:
                same_ms_full = pa.array([head_same_ms], type=pa.bool_())
                exact_full = pa.array([head_exact], type=pa.bool_())

            dup_arr = pc.if_else(
                exact_full,
                pa.scalar("EXACT_CONSECUTIVE_DUPLICATE", type=pa.string()),
                pc.if_else(
                    same_ms_full,
                    pa.scalar("SAME_MS_DISTINCT_EVENT", type=pa.string()),
                    pa.scalar("UNIQUE_MS", type=pa.string()),
                ),
            )
            for item in pc.value_counts(dup_arr).to_pylist():
                dup_class_counts[str(item["values"])] += int(item["counts"])

            tail_i = n - 1
            prev_tail = (
                d_col[tail_i].as_py(),
                t_col[tail_i].as_py(),
                bid_col[tail_i].as_py(),
                ask_col[tail_i].as_py(),
                last_col[tail_i].as_py(),
                vol_col[tail_i].as_py(),
                flg_col[tail_i].as_py(),
            )

            # Grade de tick e pregão regular vetorizados
            last_valid = pc.is_valid(last_col)
            div = pc.divide(last_col, tick_size)
            rem = pc.abs(pc.subtract(div, pc.round(div)))
            on_grid_arr = pc.or_(pc.invert(last_valid), pc.and_(pc.greater(last_col, 0.0), pc.less_equal(rem, 1e-6)))
            off_tick_rows += int(pc.sum(pc.invert(on_grid_arr)).as_py() or 0)

            t_hhmmss = pc.utf8_slice_codeunits(t_col, 0, 8)
            reg_ok_arr = pc.and_(pc.greater_equal(t_hhmmss, reg_open), pc.less_equal(t_hhmmss, reg_close))
            outside_reg_rows += int(pc.sum(pc.invert(reg_ok_arr)).as_py() or 0)

            # Particiona por data (em blocos de 8 MiB normalmente há apenas 1 ou 2 datas!)
            d_iso_arr = pc.replace_substring(d_col, ".", "-")
            t_norm_arr = pc.if_else(
                pc.equal(pc.utf8_length(t_col), 8),
                pc.binary_join_element_wise(t_col, pa.scalar(".000", type=pa.string()), ""),
                t_col,
            )
            iso_naive_arr = pc.binary_join_element_wise(d_iso_arr, t_norm_arr, "T")
            ts_brt_arr = pc.binary_join_element_wise(iso_naive_arr, pa.scalar("-03:00", type=pa.string()), "")

            # Converte BRT (-03:00) -> UTC (+03:00 horas) via cast ISO-8601 nativo C++ (sem strptime/tzdata)
            ts_naive = pc.cast(iso_naive_arr, pa.timestamp("ms"))
            ts_utc_ms = pc.add(ts_naive, pa.scalar(timedelta(hours=3), type=pa.duration("ms")))
            ts_utc_str_arr = pc.replace_substring(pc.cast(ts_utc_ms, pa.string()), " ", "T", max_replacements=1)
            ts_utc_str_arr = pc.binary_join_element_wise(
                ts_utc_str_arr,
                pa.scalar("+00:00", type=pa.string()),
                "",
            )

            seq_arr = pa.array(range(seq_cursor + 1, seq_cursor + n + 1), type=pa.int64())
            seq_cursor += n
            sym_arr = pa.repeat(pa.scalar(symbol, type=pa.string()), n)

            unique_days = pc.unique(d_iso_arr).to_pylist()
            for day_iso in unique_days:
                if not day_iso:
                    continue
                mask = pc.equal(d_iso_arr, day_iso)
                cnt_d = int(pc.sum(mask).as_py() or 0)
                per_session_counts[day_iso] += cnt_d
                hz = classify_holdout_zone(day_iso)
                hz_counts[hz] += cnt_d

                sub_ts_brt = pc.filter(ts_brt_arr, mask)
                mm_b = pc.min_max(sub_ts_brt).as_py()
                if mm_b:
                    if first_ts_brt is None or str(mm_b["min"]) < first_ts_brt:
                        first_ts_brt = str(mm_b["min"])
                    if last_ts_brt is None or str(mm_b["max"]) > last_ts_brt:
                        last_ts_brt = str(mm_b["max"])

                sub_table = pa.Table.from_arrays(
                    [
                        pc.filter(seq_arr, mask),
                        pc.filter(ts_utc_str_arr, mask),
                        sub_ts_brt,
                        pc.filter(d_iso_arr, mask),
                        pc.filter(sym_arr, mask),
                        pc.filter(bid_col, mask),
                        pc.filter(ask_col, mask),
                        pc.filter(last_col, mask),
                        pc.filter(vol_col, mask),
                        pc.filter(flg_col, mask),
                        pc.filter(on_grid_arr, mask),
                        pc.filter(reg_ok_arr, mask),
                        pc.filter(dup_arr, mask),
                        pa.repeat(pa.scalar(hz, type=pa.string()), cnt_d),
                    ],
                    schema=_TICKS_ARROW_SCHEMA,
                )
                _get_writer(day_iso).write_table(sub_table)
            hardware_budget.enforce_memory_budget(context="ingest_ticks_canonical:batch")
    except Exception:
        for w in writers.values():
            try:
                w.close()
            except Exception:
                pass
        writers.clear()
        for tmp_p, _ in tmp_paths.values():
            if tmp_p.exists():
                try:
                    tmp_p.unlink()
                except OSError:
                    pass
        raise
    finally:
        for w in writers.values():
            w.close()

    written_files: list[Path] = []
    for day_iso in sorted(tmp_paths.keys()):
        tmp_p, dest_p = tmp_paths[day_iso]
        os.replace(tmp_p, dest_p)
        written_files.append(dest_p)

    sessions_sorted = sorted(per_session_counts.keys())
    ds_sha = _hash_partition_files(written_files, dataset_dir)
    elapsed = round(time.perf_counter() - t0, 3)

    return {
        "dataset_id": f"DS-MT5-RAW-TICKS-{symbol}-v1",
        "dataset_sha256": ds_sha,
        "symbol": symbol,
        "origin": "MT5_TICKS_EXPORT",
        "source_files": [{"file_name": path.name, "size_bytes": path.stat().st_size, "sha256": source_sha}],
        "storage_path": str(dataset_dir.relative_to(repo_root).as_posix()) if dataset_dir.is_relative_to(repo_root) else str(dataset_dir),
        "partition_files_count": len(written_files),
        "storage_bytes": sum(p.stat().st_size for p in written_files),
        "granularity": "TICK_MS",
        "record_count": total_rows,
        "effective_period": {
            "min_timestamp_brt": first_ts_brt,
            "max_timestamp_brt": last_ts_brt,
            "min_session_date": sessions_sorted[0] if sessions_sorted else None,
            "max_session_date": sessions_sorted[-1] if sessions_sorted else None,
            "sessions_count": len(sessions_sorted),
        },
        "rollover_policy": ROLLOVER_POLICIES["unadjusted_ticks_trade_only"],
        "duplicate_policy": {
            "policy_name": "PRESERVE_ALL_ORIGINAL_TICKS_AND_CLASSIFY",
            "rows_dropped": 0,
            "classification_counts": dict(dup_class_counts),
            "rationale": (
                "Sem trade_id confiável do servidor MT5, duplicatas de ticks NÃO são removidas; "
                "cada linha preserva raw_row_seq original e recebe classificação explícita."
            ),
        },
        "validation_status": "QUARANTINED_HOLDOUT_AND_NO_BBO",
        "usage_restrictions": [
            "PROIBIDO para descoberta/otimização (10/12 pregões dentro do Holdout expanded_m1_win)",
            "PROIBIDO para reconstrução de spread Bid/Ask ou DOM (0 linhas com Bid/Ask; FLAGS=56 trade-only)",
            "PROIBIDO para habilitação de ordens reais (orders_enabled=false)",
        ],
        "quality_report": {
            "total_rows_preserved": total_rows,
            "has_bid_rows": has_bid_rows,
            "has_ask_rows": has_ask_rows,
            "has_bbo": bool(has_bid_rows > 0 and has_ask_rows > 0),
            "off_tick_rows": off_tick_rows,
            "off_tick_pct": round((off_tick_rows / max(1, total_rows)) * 100.0, 4),
            "outside_regular_session_rows": outside_reg_rows,
            "holdout_zone_row_counts": dict(hz_counts),
            "build_elapsed_sec": elapsed,
            "timezone_normalized": "America/Sao_Paulo (-03:00) -> UTC ISO-8601 (ms)",
        },
    }


def _merge_verified_same_origin_ohlcv(
    rows_a: list[dict[str, Any]],
    rows_b: list[dict[str, Any]],
    *,
    label_a: str,
    label_b: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Consolida dois lotes da MESMA origem somente após comprovar 100% de paridade exata no overlap."""
    map_a = {r["timestamp_utc"]: r for r in rows_a}
    map_b = {r["timestamp_utc"]: r for r in rows_b}
    common = sorted(set(map_a.keys()) & set(map_b.keys()))
    mismatches = 0
    max_close_diff = 0.0
    for ts in common:
        diff = abs(float(map_a[ts]["close"]) - float(map_b[ts]["close"]))
        if diff > max_close_diff:
            max_close_diff = diff
        if diff > 1e-6 or map_a[ts]["origin"] != map_b[ts]["origin"]:
            mismatches += 1
    if common and mismatches > 0:
        raise IngestionIntegrityError(
            f"Merge fail-closed bloqueado entre {label_a} e {label_b}: "
            f"{mismatches}/{len(common)} barras divergentes no overlap (max_diff={max_close_diff:.4f})"
        )
    merged = dict(map_a)
    added_from_b = 0
    for ts, row in map_b.items():
        if ts not in merged:
            merged[ts] = row
            added_from_b += 1
    ordered = [merged[k] for k in sorted(merged.keys())]
    return ordered, {
        "common_overlap_bars": len(common),
        "overlap_mismatches": mismatches,
        "max_overlap_close_diff": round(max_close_diff, 6),
        "added_incremental_bars_from_second": added_from_b,
        "merged_total_bars": len(ordered),
    }


def build_canonical_historical_base(
    *,
    dados_dir: Path,
    store_root: Path,
    catalog_path: Path,
    include_ticks_858mb: bool = True,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Executa o pipeline completo determinístico, incremental e idempotente da Missão 02."""
    t_start = time.perf_counter()
    peak_rss_mb = hardware_budget.get_process_rss_mb()
    hardware_budget.enforce_memory_budget(context="mission02_build:start")

    if not dados_dir.is_dir():
        raise FileNotFoundError(f"Diretório de origem não encontrado: {dados_dir}")

    existing_catalog: dict[str, Any] = {}
    if catalog_path.is_file():
        existing_catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    existing_by_id = {d["dataset_id"]: d for d in existing_catalog.get("canonical_datasets", [])}

    csv_files = sorted(p for p in dados_dir.iterdir() if p.is_file() and p.suffix.lower() == ".csv")
    if not csv_files:
        raise IngestionIntegrityError(f"Nenhum CSV encontrado em {dados_dir}")

    # 1. Inventário + SHA-256 imutável de todos os arquivos de origem
    source_index: dict[str, dict[str, Any]] = {}
    for p in csv_files:
        meta = m01.sniff_csv_format(p)
        source_index[p.name] = {
            "path": p,
            "meta": meta,
            "sha256": m01.sha256_file_streaming(p, chunk_bytes=4 * 1024 * 1024),
            "size_bytes": p.stat().st_size,
        }

    current_source_manifest = [
        {"file_name": fn, "size_bytes": info["size_bytes"], "sha256": info["sha256"]}
        for fn, info in sorted(source_index.items())
    ]

    # 1b. Fast-Path Criptográfico Forense de Idempotência (Etapa 2 — Celeron 6305 / 8 GB RAM):
    # Valida SHA-256 real dos 15 CSVs originais E SHA-256 real de todas as partições Parquet em disco
    # ANTES de executar split-check ou parse OHLCV (~1,6M dicts). Qualquer 1-byte alterado desativa o fast-path.
    if (
        existing_catalog
        and existing_catalog.get("source_integrity_manifest") == current_source_manifest
        and isinstance(existing_catalog.get("canonical_datasets"), list)
        and (
            (not include_ticks_858mb and all(d.get("granularity") != "TICK_MS" for d in existing_catalog["canonical_datasets"]))
            or (
                include_ticks_858mb
                and (
                    not any(info["meta"]["origin"] == "MT5_TICKS_EXPORT" for info in source_index.values())
                    or any(d.get("granularity") == "TICK_MS" for d in existing_catalog["canonical_datasets"])
                )
            )
        )
    ):
        all_partitions_intact = True
        for prev_ds in existing_catalog["canonical_datasets"]:
            try:
                verify_canonical_dataset_integrity(prev_ds, catalog_path=catalog_path, repo_root=repo_root)
            except IngestionIntegrityError:
                all_partitions_intact = False
                break
        if all_partitions_intact:
            peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())
            elapsed_fast = round(time.perf_counter() - t_start, 3)
            fast_events = [
                {
                    "dataset_id": d["dataset_id"],
                    "action": "SKIPPED_IDEMPOTENT",
                    "reason": "fast_path_source_and_output_sha256_match",
                }
                for d in existing_catalog["canonical_datasets"]
            ]
            fast_catalog = dict(existing_catalog)
            fast_catalog["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
            fast_catalog["idempotency_fast_path_used"] = True
            fast_catalog["idempotency_events"] = fast_events
            fast_catalog["hardware_metrics"] = {
                "target_hardware": "Intel Celeron 6305 / 8 GB RAM",
                "ram_budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
                "duckdb_memory_limit": "1GB",
                "duckdb_threads": hardware_budget.clamp_workers(2),
                "current_rss_mb": round(hardware_budget.get_process_rss_mb(), 3),
                "peak_rss_mb": round(peak_rss_mb, 3),
                "elapsed_sec": elapsed_fast,
            }
            catalog_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_cat = catalog_path.with_suffix(".json.tmp")
            tmp_cat.write_text(json.dumps(fast_catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp_cat, catalog_path)
            return fast_catalog

    # 2. Comprovação de duplicação 100% dos 3 fragmentos WIN$_M1 vs consolidado
    split_check = m01.verify_win_m1_split_vs_consolidated(dados_dir)
    redundant_split_names = set(split_check.get("split_files", [])) if split_check.get("exact_row_by_row_match") else set()

    rejected_sources: list[dict[str, Any]] = []
    canonical_datasets: list[dict[str, Any]] = []
    idempotency_events: list[dict[str, Any]] = []

    for split_name in sorted(redundant_split_names):
        info = source_index[split_name]
        rejected_sources.append({
            "file_name": split_name,
            "sha256": info["sha256"],
            "size_bytes": info["size_bytes"],
            "status": "REJECTED_REDUNDANT_FULL_DUPLICATE",
            "reason": (
                "Subconjunto 100% redundante de WIN$_M1_202112200903_202612181831.csv "
                f"(SHA-256 corpo consolidado == união dos 3 fragmentos: {split_check['consolidated_body_sha256'][:16]}...)."
            ),
        })

    # Fast-path parcial por grupo OHLCV (quando apenas 1 partição ou 1 arquivo mudou, evita re-parse dos grupos intactos)
    intact_ohlcv_group_files: set[str] = set()
    intact_ohlcv_datasets_by_id: dict[str, dict[str, Any]] = {}
    for ds_id, prev_ds in existing_by_id.items():
        if prev_ds.get("granularity") == "TICK_MS":
            continue
        prev_src = prev_ds.get("source_files") or []
        if prev_src and all(
            (sf["file_name"] in source_index)
            and (source_index[sf["file_name"]]["sha256"] == sf["sha256"])
            and (source_index[sf["file_name"]]["size_bytes"] == sf["size_bytes"])
            for sf in prev_src
        ):
            try:
                verify_canonical_dataset_integrity(prev_ds, catalog_path=catalog_path, repo_root=repo_root)
                intact_ohlcv_datasets_by_id[ds_id] = prev_ds
                for sf in prev_src:
                    intact_ohlcv_group_files.add(sf["file_name"])
            except IngestionIntegrityError:
                pass

    # 3. Classifica demais OHLCV (checando truncamento silencioso antes de aceitar)
    accepted_ohlcv_groups: dict[tuple[str, str, str], list[str]] = {}  # (origin, granularity, symbol) -> [file_names]
    tick_files: list[str] = []

    for fname, info in sorted(source_index.items()):
        if fname in redundant_split_names:
            continue
        meta = info["meta"]
        if meta["origin"] == "MT5_TICKS_EXPORT":
            tick_files.append(fname)
            continue

        if fname in intact_ohlcv_group_files:
            key = (meta["origin"], meta["granularity"], meta["symbol"])
            accepted_ohlcv_groups.setdefault(key, []).append(fname)
            continue

        # Parse completo só para arquivos novos/alterados ou cuja partição precisou ser reconstruída
        rows, pstats = _parse_ohlcv_csv_to_canonical_rows(
            info["path"],
            meta,
            quarantine_sessions=QUARANTINED_M1_GAP_SESSIONS if (meta["origin"] == "MT5_OHLCV_EXPORT" and meta["granularity"] == "M1") else frozenset(),
        )
        min_day = rows[0]["session_date_brt"] if rows else None
        trunc = detect_silent_truncation(fname, meta["origin"], meta["granularity"], pstats["raw_rows"], min_day)
        if trunc["truncated"]:
            rejected_sources.append({
                "file_name": fname,
                "sha256": info["sha256"],
                "size_bytes": info["size_bytes"],
                "origin": meta["origin"],
                "granularity": meta["granularity"],
                "symbol": meta["symbol"],
                "status": "REJECTED_SILENT_TRUNCATION",
                "truncation_details": trunc,
                "reason": "Truncamento silencioso comprovado: " + "; ".join(trunc["reasons"]),
            })
            continue

        info["parsed_rows"] = rows
        info["parse_stats"] = pstats
        key = (meta["origin"], meta["granularity"], meta["symbol"])
        accepted_ohlcv_groups.setdefault(key, []).append(fname)
        peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())

    # 4. Constrói datasets OHLCV canônicos segregados por (origin, granularity, symbol) com idempotência por source_sha256
    for (origin, gran, sym), fnames in sorted(accepted_ohlcv_groups.items()):
        origin_slug = "mt5" if origin == "MT5_OHLCV_EXPORT" else "profitchart"
        ds_id = f"DS-{origin_slug.upper()}-ADJ-{gran}-{sym}-v1"
        ds_dir = store_root / origin_slug / "adjusted_continuous" / gran.lower() / sym
        src_entries = [
            {"file_name": fn, "size_bytes": source_index[fn]["size_bytes"], "sha256": source_index[fn]["sha256"]}
            for fn in sorted(fnames)
        ]

        # Verificação estrita de idempotência: mesmos source_sha256 + partições intactas em disco -> SKIPPED_IDEMPOTENT
        prev_ds = intact_ohlcv_datasets_by_id.get(ds_id) or existing_by_id.get(ds_id)
        if prev_ds is not None and prev_ds.get("source_files") == src_entries:
            try:
                verify_canonical_dataset_integrity(prev_ds, catalog_path=catalog_path, repo_root=repo_root)
                canonical_datasets.append(prev_ds)
                idempotency_events.append({"dataset_id": ds_id, "action": "SKIPPED_IDEMPOTENT", "reason": "source_sha256_and_output_hash_match"})
                continue
            except IngestionIntegrityError:
                # Se alguma partição foi corrompida, garante que todos os arquivos do grupo estejam parseados para reconstrução
                for fn_need in fnames:
                    if "parsed_rows" not in source_index[fn_need]:
                        m_need = source_index[fn_need]["meta"]
                        r_n, st_n = _parse_ohlcv_csv_to_canonical_rows(
                            source_index[fn_need]["path"],
                            m_need,
                            quarantine_sessions=QUARANTINED_M1_GAP_SESSIONS if (m_need["origin"] == "MT5_OHLCV_EXPORT" and m_need["granularity"] == "M1") else frozenset(),
                        )
                        source_index[fn_need]["parsed_rows"] = r_n
                        source_index[fn_need]["parse_stats"] = st_n

        # Merge somente dentro da MESMA origem/granularidade/ativo e com prova de paridade exata
        merged_rows = source_index[fnames[0]]["parsed_rows"]
        agg_stats = dict(source_index[fnames[0]]["parse_stats"])
        merge_audit: list[dict[str, Any]] = []
        for extra_fn in fnames[1:]:
            merged_rows, m_info = _merge_verified_same_origin_ohlcv(
                merged_rows,
                source_index[extra_fn]["parsed_rows"],
                label_a=fnames[0],
                label_b=extra_fn,
            )
            merge_audit.append({"file_a": fnames[0], "file_b": extra_fn, **m_info})
            extra_st = source_index[extra_fn]["parse_stats"]
            agg_stats["raw_rows"] += extra_st["raw_rows"]
            agg_stats["rejected_rows"] += extra_st["rejected_rows"]
            for rk, rv in extra_st["rejection_breakdown"].items():
                agg_stats["rejection_breakdown"][rk] = agg_stats["rejection_breakdown"].get(rk, 0) + rv

        # Recalcula off-tick sobre merged_rows finais
        off_tick_final = sum(1 for r in merged_rows if not r["is_on_b3_tick_grid"])
        agg_stats["off_tick_rows"] = off_tick_final
        agg_stats["off_tick_pct"] = round((off_tick_final / max(1, len(merged_rows))) * 100.0, 4)

        written_files = _write_ohlcv_partitioned_parquet(merged_rows, ds_dir)
        ds_sha = _hash_partition_files(written_files, ds_dir)
        qrep = _compute_ohlcv_quality_report(merged_rows, agg_stats, gran)
        if merge_audit:
            qrep["same_origin_merge_audit"] = merge_audit

        val_status = (
            "QUARANTINED_COSTS_UNVALIDATED"
            if sym == "WDO"
            else (
                "VALIDATED_FOR_EX_HOLDOUT_RETURNS_ONLY"
                if (origin == "MT5_OHLCV_EXPORT" and gran == "M1")
                else "ISOLATED_SECONDARY_SOURCE_EX_HOLDOUT_RETURNS_ONLY"
            )
        )
        restrictions = [
            "PROIBIDO como preço executável ou simulação de tick/slippage (série ajustada sem fator de rolagem — Manifesto Seção 5.1)",
            "PROIBIDO consumir datas de Holdout/Embargo para descoberta, ajuste ou calibração",
            "PROIBIDO mesclar diretamente com outras origens ou exportações de datas-base distintas",
            "PROIBIDO habilitar ordens reais (orders_enabled=false)",
        ]
        if sym == "WDO":
            restrictions.insert(0, "BLOQUEADO: WDO.costs_validated=false (pendente nota SINACOR real + aditivo constitucional)")

        canonical_datasets.append({
            "dataset_id": ds_id,
            "dataset_sha256": ds_sha,
            "symbol": sym,
            "origin": origin,
            "source_files": src_entries,
            "storage_path": str(ds_dir.relative_to(repo_root).as_posix()) if ds_dir.is_relative_to(repo_root) else str(ds_dir),
            "partition_files_count": len(written_files),
            "storage_bytes": sum(p.stat().st_size for p in written_files),
            "granularity": gran,
            "record_count": len(merged_rows),
            "effective_period": {
                "min_timestamp_brt": merged_rows[0]["timestamp_brt"],
                "max_timestamp_brt": merged_rows[-1]["timestamp_brt"],
                "min_session_date": merged_rows[0]["session_date_brt"],
                "max_session_date": merged_rows[-1]["session_date_brt"],
                "sessions_count": qrep["sessions_count"],
            },
            "rollover_policy": ROLLOVER_POLICIES["adjusted_continuous"],
            "duplicate_policy": {
                "policy_name": "DEDUPLICATE_EXACT_OHLCV_TIMESTAMPS_AND_BLOCK_CONFLICTING_OVERLAP",
                "rows_dropped": agg_stats["rejection_breakdown"].get("duplicate_timestamp_within_file", 0),
                "same_origin_overlap_deduped": sum(m["common_overlap_bars"] for m in merge_audit),
            },
            "validation_status": val_status,
            "usage_restrictions": restrictions,
            "quality_report": qrep,
        })
        idempotency_events.append({"dataset_id": ds_id, "action": "BUILT_CANONICAL", "partitions": len(written_files)})
        peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())

    # 5. Ingestão streaming do dataset de ticks MT5 (858,74 MiB) preservando 100% das linhas e classificando duplicatas
    if include_ticks_858mb:
        for tfn in tick_files:
            info = source_index[tfn]
            sym = info["meta"]["symbol"]
            ds_id = f"DS-MT5-RAW-TICKS-{sym}-v1"
            ds_dir = store_root / "mt5" / "unadjusted_ticks" / "tick_ms" / sym
            src_entries = [{"file_name": tfn, "size_bytes": info["size_bytes"], "sha256": info["sha256"]}]

            prev_ds = existing_by_id.get(ds_id)
            if prev_ds is not None and prev_ds.get("source_files") == src_entries:
                part_files = sorted(ds_dir.glob("date=*/data.parquet")) if ds_dir.is_dir() else []
                if part_files and _hash_partition_files(part_files, ds_dir) == prev_ds.get("dataset_sha256"):
                    canonical_datasets.append(prev_ds)
                    idempotency_events.append({"dataset_id": ds_id, "action": "SKIPPED_IDEMPOTENT", "reason": "source_sha256_and_output_hash_match"})
                    continue

            tick_ds = ingest_mt5_ticks_canonical_streaming(info["path"], ds_dir, symbol=sym, repo_root=repo_root)
            canonical_datasets.append(tick_ds)
            idempotency_events.append({"dataset_id": ds_id, "action": "BUILT_CANONICAL", "partitions": tick_ds["partition_files_count"]})
            peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())

    # 6. Referências somente-leitura para séries NÃO ajustadas e contratos datados já no repositório (Entrega B)
    repo_reference_datasets: list[dict[str, Any]] = []
    win_part_manifest = repo_root / "data" / "mt5_raw" / "win_m1_partitioned.manifest.json"
    if win_part_manifest.is_file():
        wm = json.loads(win_part_manifest.read_text(encoding="utf-8"))
        repo_reference_datasets.append({
            "dataset_id": "REF-MT5-UNADJ-M1-WIN$N-v1",
            "dataset_sha256": wm.get("parquet_sha256"),
            "symbol": "WIN",
            "origin": "MT5_API_DIRECT_EXPORT",
            "storage_path": "data/mt5_raw/win_m1_partitioned",
            "granularity": "M1",
            "record_count": int(wm.get("total_written_rows", 0)),
            "effective_period": {
                "min_timestamp_brt": wm.get("first_timestamp_brt"),
                "max_timestamp_brt": wm.get("last_timestamp_brt"),
                "sessions_count": int(wm.get("sessions_count", 0)),
                "clean_sessions": int(wm.get("eligible_sessions_for_mintrl", 0)),
            },
            "rollover_policy": ROLLOVER_POLICIES["unadjusted_continuous"],
            "validation_status": "REFERENCE_UNADJUSTED_WITH_3_QUARANTINED_SESSIONS",
        })
    for dated_name in ("WINZ26", "WING27", "WDOF27"):
        dp = repo_root / "data" / "mt5_raw" / f"{dated_name}.parquet"
        if dp.is_file():
            sym_d = "WIN" if dated_name.startswith("WIN") else "WDO"
            pf = pq.ParquetFile(dp)
            repo_reference_datasets.append({
                "dataset_id": f"REF-MT5-DATED-M1-{dated_name}-v1",
                "dataset_sha256": m01.sha256_file_streaming(dp),
                "symbol": sym_d,
                "origin": "MT5_API_DATED_CONTRACT",
                "storage_path": f"data/mt5_raw/{dated_name}.parquet",
                "granularity": "M1",
                "record_count": int(pf.metadata.num_rows),
                "rollover_policy": ROLLOVER_POLICIES["dated_contract"],
                "validation_status": "QUARANTINED_COSTS_UNVALIDATED" if sym_d == "WDO" else "DATED_CONTRACT_SHORT_WINDOW",
            })

    peak_rss_mb = max(peak_rss_mb, hardware_budget.get_process_rss_mb())
    elapsed_total = round(time.perf_counter() - t_start, 3)

    catalog = {
        "schema": "prumo-mission02-canonical-catalog-v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "seed": PRUMO_SEED,
        "operational_decision": "AGUARDAR",
        "research_status": "PAUSA_GERAL_OHLCV_ALPHA_HUNTING",
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
        "wdo_costs_validated": False,
        "dados_dir": str(dados_dir),
        "external_sources_scanned": len(source_index),
        "external_sources_accepted": len(source_index) - len(rejected_sources),
        "external_sources_rejected": len(rejected_sources),
        "canonical_datasets_count": len(canonical_datasets),
        "repo_reference_datasets_count": len(repo_reference_datasets),
        "hardware_metrics": {
            "target_hardware": "Intel Celeron 6305 / 8 GB RAM",
            "ram_budget_limit_mb": round(hardware_budget.MAX_RAM_GB_PER_PROCESS * 1024.0, 2),
            "duckdb_memory_limit": "1GB",
            "duckdb_threads": hardware_budget.clamp_workers(2),
            "current_rss_mb": round(hardware_budget.get_process_rss_mb(), 3),
            "peak_rss_mb": round(peak_rss_mb, 3),
            "elapsed_sec": elapsed_total,
        },
        "idempotency_fast_path_used": False,
        "idempotency_events": idempotency_events,
        "canonical_datasets": canonical_datasets,
        "repo_reference_datasets": repo_reference_datasets,
        "rejected_sources": rejected_sources,
        "source_integrity_manifest": current_source_manifest,
    }
    if "reconciliation_errata" in existing_catalog:
        catalog["reconciliation_errata"] = existing_catalog["reconciliation_errata"]

    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_cat = catalog_path.with_suffix(".json.tmp")
    tmp_cat.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_cat, catalog_path)
    return catalog


def main() -> int:
    parser = argparse.ArgumentParser(description="Missão 02 — Construção da base histórica canônica do PRUMO QUANT.")
    parser.add_argument("--dados-dir", type=Path, default=Path(r"C:\Users\msimc\Desktop\dados hist"))
    parser.add_argument(
        "--store-root",
        type=Path,
        default=REPO_ROOT / "research" / "mission02_canonical_base" / "canonical_store",
    )
    parser.add_argument(
        "--catalog-path",
        type=Path,
        default=REPO_ROOT / "research" / "mission02_canonical_base" / "canonical_catalog.json",
    )
    parser.add_argument("--skip-ticks", action="store_true")
    args = parser.parse_args()

    cat = build_canonical_historical_base(
        dados_dir=args.dados_dir,
        store_root=args.store_root,
        catalog_path=args.catalog_path,
        include_ticks_858mb=not args.skip_ticks,
    )
    print(
        json.dumps(
            {
                "catalog_path": str(args.catalog_path),
                "external_sources_scanned": cat["external_sources_scanned"],
                "external_sources_accepted": cat["external_sources_accepted"],
                "external_sources_rejected": cat["external_sources_rejected"],
                "canonical_datasets": [
                    {
                        "id": d["dataset_id"],
                        "rows": d["record_count"],
                        "bytes": d["storage_bytes"],
                        "sha256": d["dataset_sha256"][:16],
                        "status": d["validation_status"],
                    }
                    for d in cat["canonical_datasets"]
                ],
                "idempotency_events": cat["idempotency_events"],
                "hardware_metrics": cat["hardware_metrics"],
                "operational_decision": cat["operational_decision"],
                "orders_enabled": cat["orders_enabled"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
