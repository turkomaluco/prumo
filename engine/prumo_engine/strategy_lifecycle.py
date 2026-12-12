"""Máquina de Estados Imutável de Estratégias e Identificador Canônico de Hipóteses (Manifesto v3.1).

Seções 2 e 9 do MANIFESTO PRUMO QUANT v3.1:
- Estados oficiais (`UPPER_SNAKE_CASE`):
  `IDEA` -> `RESEARCH` -> `REJECTED` | `INCONCLUSIVE` | `VALIDATING` -> `APPROVED_RESEARCH`
  -> `PAPER_TRADING` -> `MONITORING` -> `DEGRADED` -> `SUSPENDED` -> `RETIRED`.
- Histórico imutável de transições em SQLite com cadeia SHA-256 (`prev_chain_hash -> chain_hash`).
- Estratégias em `SUSPENDED` só podem retornar mediante revalidação formal (`SUSPENDED -> VALIDATING`)
  ou encerrar (`SUSPENDED -> RETIRED`), nunca voltando diretamente a `PAPER_TRADING` ou `MONITORING`.
- Identificador canônico de hipótese: `HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>` (ex.: `HYP-WDO-MICRO-001-v1`).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from .storage import connect

CANONICAL_STRATEGY_STATES = (
    "IDEA",
    "RESEARCH",
    "REJECTED",
    "INCONCLUSIVE",
    "VALIDATING",
    "APPROVED_RESEARCH",
    "PAPER_TRADING",
    "MONITORING",
    "DEGRADED",
    "SUSPENDED",
    "RETIRED",
)

BLOCKED_STRATEGY_STATES = frozenset({"REJECTED", "INCONCLUSIVE", "DEGRADED", "SUSPENDED", "RETIRED"})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "IDEA": frozenset({"RESEARCH", "REJECTED", "RETIRED"}),
    "RESEARCH": frozenset({"VALIDATING", "REJECTED", "INCONCLUSIVE", "RETIRED"}),
    "INCONCLUSIVE": frozenset({"RESEARCH", "RETIRED"}),
    "REJECTED": frozenset({"RETIRED"}),
    "VALIDATING": frozenset({"APPROVED_RESEARCH", "REJECTED", "INCONCLUSIVE"}),
    "APPROVED_RESEARCH": frozenset({"PAPER_TRADING", "SUSPENDED", "RETIRED"}),
    "PAPER_TRADING": frozenset({"MONITORING", "DEGRADED", "SUSPENDED", "RETIRED"}),
    "MONITORING": frozenset({"DEGRADED", "SUSPENDED", "RETIRED"}),
    "DEGRADED": frozenset({"SUSPENDED", "VALIDATING", "RETIRED"}),
    "SUSPENDED": frozenset({"VALIDATING", "RETIRED"}),  # Exige revalidação formal para retorno
    "RETIRED": frozenset(),
}

HYP_ID_RE = re.compile(r"^HYP-(WIN|WDO)-([A-Z0-9]+)-(\d{3})-v([1-9]\d*)$")
CHAIN_GENESIS = "0" * 64


def validate_canonical_hypothesis_id(hypothesis_id: str) -> dict[str, Any]:
    """Valida formato v3.1 `HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>` (ex.: `HYP-WDO-MICRO-001-v1`)."""
    hid = str(hypothesis_id or "").strip()
    m = HYP_ID_RE.match(hid)
    if not m:
        raise ValueError(
            f"Identificador de hipótese fora do padrão v3.1 (HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>): {hypothesis_id!r}"
        )
    return {
        "hypothesis_id": hid,
        "market": m.group(1),
        "family": m.group(2),
        "sequence": int(m.group(3)),
        "version": int(m.group(4)),
    }


def next_hypothesis_version(hypothesis_id: str) -> str:
    """Incrementa a versão (`-v<X>`) de um identificador canônico de hipótese."""
    info = validate_canonical_hypothesis_id(hypothesis_id)
    return f"HYP-{info['market']}-{info['family']}-{info['sequence']:03d}-v{info['version'] + 1}"


def is_strategy_state_blocked(state: str | None) -> bool:
    if not state:
        return False
    return str(state).strip().upper() in BLOCKED_STRATEGY_STATES


def initialize_lifecycle_storage() -> None:
    with connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS strategy_lifecycle_transitions (
              transition_id INTEGER PRIMARY KEY AUTOINCREMENT,
              strategy_id TEXT NOT NULL,
              from_state TEXT,
              to_state TEXT NOT NULL,
              reason TEXT NOT NULL,
              actor TEXT NOT NULL DEFAULT 'python_core',
              metadata_json TEXT NOT NULL DEFAULT '{}',
              created_at TEXT NOT NULL,
              prev_chain_hash TEXT NOT NULL,
              chain_hash TEXT NOT NULL,
              orders_enabled INTEGER NOT NULL DEFAULT 0 CHECK(orders_enabled = 0)
            );
            CREATE INDEX IF NOT EXISTS idx_lifecycle_strategy
              ON strategy_lifecycle_transitions(strategy_id, transition_id);
            CREATE TRIGGER IF NOT EXISTS trg_strategy_lifecycle_no_update
            BEFORE UPDATE ON strategy_lifecycle_transitions
            BEGIN
              SELECT RAISE(ABORT, 'strategy_lifecycle_transitions é imutável (Manifesto v3.1)');
            END;
            CREATE TRIGGER IF NOT EXISTS trg_strategy_lifecycle_no_delete
            BEFORE DELETE ON strategy_lifecycle_transitions
            BEGIN
              SELECT RAISE(ABORT, 'strategy_lifecycle_transitions é append-only (Manifesto v3.1)');
            END;
            """
        )


def _transition_hash(
    prev_hash: str,
    strategy_id: str,
    from_state: str | None,
    to_state: str,
    reason: str,
    created_at: str,
) -> str:
    payload = json.dumps(
        {
            "prev": prev_hash,
            "strategy_id": strategy_id,
            "from_state": from_state,
            "to_state": to_state,
            "reason": reason,
            "created_at": created_at,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def get_current_strategy_state(strategy_id: str) -> str | None:
    initialize_lifecycle_storage()
    with connect() as db:
        row = db.execute(
            "SELECT to_state FROM strategy_lifecycle_transitions WHERE strategy_id = ? ORDER BY transition_id DESC LIMIT 1",
            (strategy_id,),
        ).fetchone()
        return str(row["to_state"]) if row else None


def transition_strategy_state(
    strategy_id: str,
    to_state: str,
    *,
    reason: str,
    actor: str = "python_core",
    metadata: dict[str, Any] | None = None,
    enforce_canonical_id: bool = True,
) -> dict[str, Any]:
    """Registra transição imutável validando grafo oficial v3.1 e cadeia SHA-256."""
    initialize_lifecycle_storage()
    sid = str(strategy_id or "").strip()
    if enforce_canonical_id:
        validate_canonical_hypothesis_id(sid)
    target = str(to_state or "").strip().upper()
    if target not in CANONICAL_STRATEGY_STATES:
        raise ValueError(f"Estado de estratégia inválido: {to_state!r}")
    clean_reason = str(reason or "").strip()
    if len(clean_reason) < 3:
        raise ValueError("Justificativa obrigatória para transição de estado")
    if actor not in {"python_core", "validation_engine", "drift_monitor", "risk_engine", "human_audit"}:
        raise ValueError(f"Ator não autorizado para transição de estado: {actor!r}")

    with connect() as db:
        cur_row = db.execute(
            "SELECT to_state FROM strategy_lifecycle_transitions WHERE strategy_id = ? ORDER BY transition_id DESC LIMIT 1",
            (sid,),
        ).fetchone()
        from_state = str(cur_row["to_state"]) if cur_row else None

        if from_state is None:
            if target != "IDEA":
                raise ValueError(f"Toda estratégia deve iniciar no estado IDEA (recebido: {target})")
        else:
            if target not in ALLOWED_TRANSITIONS[from_state]:
                raise ValueError(f"Transição proibida pelo Manifesto v3.1: {from_state} -> {target}")

        last_row = db.execute(
            "SELECT chain_hash FROM strategy_lifecycle_transitions ORDER BY transition_id DESC LIMIT 1"
        ).fetchone()
        prev_hash = str(last_row["chain_hash"]) if last_row else CHAIN_GENESIS
        now = datetime.now(timezone.utc).isoformat()
        c_hash = _transition_hash(prev_hash, sid, from_state, target, clean_reason, now)

        cur = db.execute(
            """
            INSERT INTO strategy_lifecycle_transitions(
              strategy_id, from_state, to_state, reason, actor, metadata_json,
              created_at, prev_chain_hash, chain_hash, orders_enabled
            ) VALUES (?,?,?,?,?,?,?,?,?,0)
            """,
            (
                sid,
                from_state,
                target,
                clean_reason,
                actor,
                json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True),
                now,
                prev_hash,
                c_hash,
            ),
        )
        tid = int(cur.lastrowid)

    return {
        "transition_id": tid,
        "strategy_id": sid,
        "from_state": from_state,
        "to_state": target,
        "reason": clean_reason,
        "actor": actor,
        "created_at": now,
        "prev_chain_hash": prev_hash,
        "chain_hash": c_hash,
        "blocked_for_operation": is_strategy_state_blocked(target),
        "orders_enabled": False,
        "fail_closed": True,
    }


def list_strategy_transitions(strategy_id: str | None = None) -> list[dict[str, Any]]:
    initialize_lifecycle_storage()
    with connect() as db:
        if strategy_id:
            rows = db.execute(
                "SELECT * FROM strategy_lifecycle_transitions WHERE strategy_id = ? ORDER BY transition_id ASC",
                (strategy_id,),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM strategy_lifecycle_transitions ORDER BY transition_id ASC"
            ).fetchall()
        return [dict(r) for r in rows]


def verify_lifecycle_chain() -> dict[str, Any]:
    """Verifica integridade criptográfica SHA-256 de toda a cadeia imutável de transições."""
    initialize_lifecycle_storage()
    rows = list_strategy_transitions()
    prev = CHAIN_GENESIS
    errors: list[str] = []
    for r in rows:
        if r["prev_chain_hash"] != prev:
            errors.append(f"prev_chain_hash divergente em transition_id={r['transition_id']}")
        expected = _transition_hash(
            prev,
            str(r["strategy_id"]),
            r["from_state"],
            str(r["to_state"]),
            str(r["reason"]),
            str(r["created_at"]),
        )
        if r["chain_hash"] != expected:
            errors.append(f"chain_hash adulterado em transition_id={r['transition_id']}")
        prev = str(r["chain_hash"])
    return {
        "valid": len(errors) == 0,
        "transitions_checked": len(rows),
        "head_chain_hash": prev if rows else None,
        "errors": errors,
        "orders_enabled": False,
        "fail_closed": True,
    }
