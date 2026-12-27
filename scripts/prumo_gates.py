"""Avaliador deterministico dos gates estatisticos v3.1 com ledger encadeado SHA-256.

Conformidade constitucional estrita (MANIFESTO_PRUMO_QUANT.md v3.1 e governance/policies/validation_thresholds.yaml):
- Autoridade quantitativa unica em Python (`engine/prumo_engine/validation.py` + `policy_loader.py`).
- Limiares congelados v3.1 (podem ser endurecidos, NUNCA afrouxados):
  * DSR >= 0.95 (contabilizando n_trials cumulativo)
  * PBO <= 0.10 (qualquer tentativa de afrouxar, ex.: PBO < 0.40, e bloqueada em fail-closed)
  * OOS >= 1.2 x MinTRL
  * CPCV >= 0.60 com Purge >= horizonte maximo e Embargo >= 1%
  * Expectativa liquida OOS > 0 com IC 95% inferior > 0
  * Lucratividade sob estresse de +25% em custos/slippage, estabilidade 5% e top-5 <= 50%
- Travas permanentes: PRUMO_SEED=42, PYTHONHASHSEED=42, PRUMO_FAIL_CLOSED=true,
  PRUMO_ORDERS_ENABLED=false, entry_permitted=false, WDO/SINACOR bloqueado (costs_validated=false).
- Gravacao encadeada append-only em ledger JSONL com SHA-256 (`prev_sha256` -> `entry_sha256`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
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

from prumo_engine import hardware_budget, policy_loader, safety, validation  # noqa: E402

SCHEMA_VERSION = "prumo-gates-v31-ledger-v1"
GENESIS_HASH = "0" * 64


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_symbol_and_costs_fail_closed(symbol: str, costs_validated: bool) -> str:
    clean = (symbol or "").strip().upper()
    if not clean:
        raise ValueError("BLOQUEADO (fail-closed): symbol obrigatorio.")
    if clean.startswith("WDO") or clean.startswith("DOL"):
        raise ValueError(
            f"BLOQUEADO (fail-closed): {clean} bloqueado por politica v3.1 (WDO/SINACOR validated=false)."
        )
    if not costs_validated:
        raise ValueError(f"BLOQUEADO (fail-closed): custos reais nao validados para {clean} (costs_validated=false).")
    return clean


def _validate_thresholds_no_loosening(
    *,
    policy_sv: dict[str, Any],
    dsr_min: float | None = None,
    pbo_max: float | None = None,
    mintrl_multiplier: float | None = None,
    cpcv_positive_min: float | None = None,
    embargo_pct_min: float | None = None,
) -> dict[str, float]:
    frozen_dsr = float(policy_sv["dsr_min"])
    frozen_pbo = float(policy_sv["pbo_max"])
    frozen_mintrl = float(policy_sv["mintrl_oos_multiplier"])
    frozen_cpcv = float(policy_sv["cpcv_positive_path_rate_min"])
    frozen_embargo = float(policy_sv["cpcv_embargo_pct_min"])

    eff_dsr = frozen_dsr if dsr_min is None else float(dsr_min)
    eff_pbo = frozen_pbo if pbo_max is None else float(pbo_max)
    eff_mintrl = frozen_mintrl if mintrl_multiplier is None else float(mintrl_multiplier)
    eff_cpcv = frozen_cpcv if cpcv_positive_min is None else float(cpcv_positive_min)
    eff_embargo = frozen_embargo if embargo_pct_min is None else float(embargo_pct_min)

    violations: list[str] = []
    if eff_dsr < frozen_dsr:
        violations.append(f"dsr_min={eff_dsr} < limiar congelado v3.1 ({frozen_dsr})")
    if eff_pbo > frozen_pbo:
        violations.append(
            f"pbo_max={eff_pbo} > limiar congelado v3.1 ({frozen_pbo}) — afrouxamento constitucional proibido"
        )
    if eff_mintrl < frozen_mintrl:
        violations.append(f"mintrl_multiplier={eff_mintrl} < limiar congelado v3.1 ({frozen_mintrl})")
    if eff_cpcv < frozen_cpcv:
        violations.append(f"cpcv_positive_min={eff_cpcv} < limiar congelado v3.1 ({frozen_cpcv})")
    if eff_embargo < frozen_embargo:
        violations.append(f"embargo_pct_min={eff_embargo} < limiar congelado v3.1 ({frozen_embargo})")

    if violations:
        raise ValueError("BLOQUEADO (conflito constitucional v3.1): " + "; ".join(violations))

    return {
        "dsr_min": eff_dsr,
        "pbo_max": eff_pbo,
        "mintrl_multiplier": eff_mintrl,
        "cpcv_positive_min": eff_cpcv,
        "embargo_pct_min": eff_embargo,
    }


def verify_gate_ledger_chain(ledger_path: Path) -> dict[str, Any]:
    """Verifica integridade da cadeia SHA-256 append-only do ledger de gates (fail-closed)."""
    if not ledger_path.exists():
        return {
            "valid": True,
            "entries_checked": 0,
            "head_sha256": GENESIS_HASH,
            "errors": [],
        }

    errors: list[str] = []
    prev_hash = GENESIS_HASH
    count = 0
    raw_lines = ledger_path.read_text(encoding="utf-8").splitlines()
    for idx, line in enumerate(raw_lines, start=1):
        if not line.strip():
            errors.append(f"Linha {idx}: linha em branco inesperada no ledger append-only")
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"Linha {idx}: JSON invalido ({exc})")
            continue
        if not isinstance(entry, dict):
            errors.append(f"Linha {idx}: entrada nao e objeto JSON")
            continue
        seq = entry.get("seq")
        if seq != count + 1:
            errors.append(f"Linha {idx}: seq divergente (esperado={count + 1}, obtido={seq})")
        if entry.get("prev_sha256") != prev_hash:
            errors.append(
                f"Linha {idx}: quebra de encadeamento prev_sha256 (esperado={prev_hash}, obtido={entry.get('prev_sha256')})"
            )
        recorded_hash = entry.get("entry_sha256")
        body = {k: v for k, v in entry.items() if k != "entry_sha256"}
        expected_hash = _sha256_text(_canonical_json(body))
        if recorded_hash != expected_hash:
            errors.append(
                f"Linha {idx}: entry_sha256 adulterado (esperado={expected_hash}, obtido={recorded_hash})"
            )
        prev_hash = str(recorded_hash or "")
        count += 1

    return {
        "valid": len(errors) == 0,
        "entries_checked": count,
        "head_sha256": prev_hash,
        "errors": errors,
    }


def append_gate_ledger_entry(ledger_path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Anexa entrada imutavel encadeada por SHA-256 apos validar integridade previa (fail-closed)."""
    chain = verify_gate_ledger_chain(ledger_path)
    if not chain["valid"]:
        raise RuntimeError(
            "BLOQUEADO (fail-closed): cadeia SHA-256 do ledger corrompida antes da gravacao: "
            + "; ".join(chain["errors"])
        )

    entry_body = {
        "schema_version": SCHEMA_VERSION,
        "seq": chain["entries_checked"] + 1,
        "prev_sha256": chain["head_sha256"],
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        **payload,
    }
    entry_sha256 = _sha256_text(_canonical_json(entry_body))
    full_entry = {**entry_body, "entry_sha256": entry_sha256}

    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(_canonical_json(full_entry) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return full_entry


def evaluate_prumo_gates(
    *,
    hypothesis_id: str,
    symbol: str,
    returns: list[float],
    returns_matrix: list[list[float]] | None = None,
    n_trials: int = 1,
    global_n_trials: int | None = None,
    trial_sharpes_history: list[float] | None = None,
    benchmark_sr: float = 0.0,
    horizon_bars: int = 1,
    cpcv_groups: int = 6,
    cpcv_test_groups: int = 2,
    purge: int | None = None,
    embargo: int | None = None,
    neighbor_net_pnls: list[float] | None = None,
    cost_stress_25pct_profitable: bool | None = None,
    costs_validated: bool = True,
    dsr_min: float | None = None,
    pbo_max: float | None = None,
    mintrl_multiplier: float | None = None,
    cpcv_positive_min: float | None = None,
    embargo_pct_min: float | None = None,
    ledger_path: Path | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Executa os gates estatisticos v3.1 via prumo_engine.validation e grava no ledger encadeado SHA-256."""
    locks = safety.assert_runtime_safety_locks()
    if int(seed) != 42:
        raise ValueError(f"BLOQUEADO (fail-closed): seed={seed} viola PRUMO_SEED=42.")

    policy = policy_loader.load_validation_thresholds()
    thresholds = _validate_thresholds_no_loosening(
        policy_sv=policy["statistical_validation"],
        dsr_min=dsr_min,
        pbo_max=pbo_max,
        mintrl_multiplier=mintrl_multiplier,
        cpcv_positive_min=cpcv_positive_min,
        embargo_pct_min=embargo_pct_min,
    )
    clean_symbol = _validate_symbol_and_costs_fail_closed(symbol, costs_validated=costs_validated)
    hw_pre = hardware_budget.enforce_memory_budget(context="prumo_gates_pre")

    clean_returns = [float(x) for x in returns]
    if any(not math.isfinite(x) for x in clean_returns):
        raise ValueError("BLOQUEADO (fail-closed): returns contem NaN ou infinito.")

    eff_purge = max(int(purge) if purge is not None else int(horizon_bars), max(1, int(horizon_bars)))
    eff_embargo = max(
        int(embargo) if embargo is not None else 1,
        int(math.ceil(len(clean_returns) * thresholds["embargo_pct_min"])),
    )

    input_fingerprint = _sha256_text(
        _canonical_json(
            {
                "hypothesis_id": hypothesis_id,
                "symbol": clean_symbol,
                "n_returns": len(clean_returns),
                "returns": [round(x, 10) for x in clean_returns],
                "matrix_shape": [len(returns_matrix), len(returns_matrix[0])]
                if returns_matrix and returns_matrix[0]
                else None,
                "n_trials": int(n_trials),
                "global_n_trials": int(global_n_trials) if global_n_trials is not None else None,
                "horizon_bars": int(horizon_bars),
                "purge": eff_purge,
                "embargo": eff_embargo,
                "seed": 42,
            }
        )
    )

    suite = validation.full_validation_suite(
        returns=clean_returns,
        n_trials=int(n_trials),
        benchmark_sr=float(benchmark_sr),
        returns_matrix=returns_matrix,
        cpcv_groups=int(cpcv_groups),
        cpcv_test_groups=int(cpcv_test_groups),
        purge=eff_purge,
        embargo=eff_embargo,
        trial_sharpes_history=trial_sharpes_history,
        neighbor_net_pnls=neighbor_net_pnls,
        max_horizon_bars=max(1, int(horizon_bars)),
        cost_stress_25pct_profitable=cost_stress_25pct_profitable,
        seed=42,
        global_n_trials=global_n_trials,
    )

    # Aplica eventual endurecimento adicional (nunca afrouxamento) sobre os resultados oficiais do core
    blockers = list(suite["blockers"])
    if suite["dsr"]["dsr"] < thresholds["dsr_min"]:
        msg = f"DSR abaixo do limiar endurecido ({suite['dsr']['dsr']} < {thresholds['dsr_min']})"
        if msg not in blockers:
            blockers.append(msg)
    if suite["pbo"] is not None and suite["pbo"]["pbo"] > thresholds["pbo_max"]:
        msg = f"PBO acima do limiar endurecido ({suite['pbo']['pbo']} > {thresholds['pbo_max']})"
        if msg not in blockers:
            blockers.append(msg)
    if suite["cpcv"]["positive_path_rate"] < thresholds["cpcv_positive_min"]:
        msg = (
            f"CPCV positive_path_rate abaixo do limiar endurecido "
            f"({suite['cpcv']['positive_path_rate']} < {thresholds['cpcv_positive_min']})"
        )
        if msg not in blockers:
            blockers.append(msg)

    statistical_passed = len(blockers) == 0
    hw_post = hardware_budget.enforce_memory_budget(context="prumo_gates_post")

    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "hypothesis_id": hypothesis_id,
        "symbol": clean_symbol,
        "input_sha256": input_fingerprint,
        "policy_sha256": policy["_sha256"],
        "thresholds_v31": thresholds,
        "statistical_gates_passed": statistical_passed,
        "operational_decision": "AGUARDAR",
        "blockers": blockers,
        "metrics": {
            "dsr": suite["dsr"],
            "pbo": suite["pbo"],
            "min_trl": suite["min_trl"],
            "cpcv": suite["cpcv"],
            "expectancy_ci95": suite["expectancy_ci95"],
            "profit_concentration": suite["profit_concentration"],
            "parametric_stability": suite["parametric_stability"],
            "block_permutation": suite["block_permutation"],
        },
        "governance": {
            "prumo_seed": locks["seed"],
            "pythonhashseed": 42,
            "fail_closed": True,
            "orders_enabled": False,
            "entry_permitted": False,
            "wdo_costs_validated": False,
        },
        "hardware": {"pre_rss_mb": hw_pre["rss_mb"], "post_rss_mb": hw_post["rss_mb"], "max_ram_gb": hw_post["max_ram_gb"]},
    }

    if ledger_path is not None:
        ledger_entry = append_gate_ledger_entry(
            ledger_path,
            {
                "hypothesis_id": hypothesis_id,
                "symbol": clean_symbol,
                "input_sha256": input_fingerprint,
                "policy_sha256": policy["_sha256"],
                "thresholds_v31": thresholds,
                "statistical_gates_passed": statistical_passed,
                "operational_decision": "AGUARDAR",
                "blockers": blockers,
                "dsr": suite["dsr"]["dsr"],
                "pbo": suite["pbo"]["pbo"] if suite["pbo"] is not None else None,
                "min_trl_sufficient": suite["min_trl"]["sufficient"],
                "cpcv_positive_path_rate": suite["cpcv"]["positive_path_rate"],
                "cpcv_purge": suite["cpcv"]["purge"],
                "cpcv_embargo": suite["cpcv"]["embargo"],
                "seed": 42,
                "fail_closed": True,
                "orders_enabled": False,
                "entry_permitted": False,
            },
        )
        result["ledger"] = {
            "path": str(ledger_path.resolve()),
            "seq": ledger_entry["seq"],
            "prev_sha256": ledger_entry["prev_sha256"],
            "entry_sha256": ledger_entry["entry_sha256"],
        }

    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Avalia gates estatisticos congelados v3.1 (DSR>=0.95, PBO<=0.10, OOS>=1.2*MinTRL, "
            "CPCV>=0.60 com purge/embargo) via prumo_engine.validation e grava ledger encadeado SHA-256."
        )
    )
    parser.add_argument("--input-json", type=Path, default=None, help="JSON com returns/returns_matrix e metadados.")
    parser.add_argument(
        "--ledger",
        type=Path,
        default=REPO_ROOT / "artifacts" / "prumo_gates_ledger_seed42.jsonl",
        help="Caminho do ledger JSONL append-only encadeado por SHA-256.",
    )
    parser.add_argument("--out-json", type=Path, default=None, help="Opcional: grava relatorio completo em JSON.")
    parser.add_argument("--verify-ledger", action="store_true", help="Apenas verifica integridade da cadeia SHA-256.")
    parser.add_argument("--dsr-min", type=float, default=None, help="Opcional: endurecer DSR minimo (>= 0.95).")
    parser.add_argument("--pbo-max", type=float, default=None, help="Opcional: endurecer PBO maximo (<= 0.10).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        safety.assert_runtime_safety_locks()
        if args.verify_ledger:
            chain = verify_gate_ledger_chain(args.ledger)
            print(json.dumps({"ledger_path": str(args.ledger.resolve()), **chain, "operational_decision": "AGUARDAR", "orders_enabled": False, "fail_closed": True}, indent=2, ensure_ascii=False))
            return 0 if chain["valid"] else 2

        if args.input_json is None:
            raise ValueError("Informe --input-json ou --verify-ledger.")
        if not args.input_json.is_file():
            raise ValueError(f"Arquivo --input-json nao encontrado: {args.input_json}")

        raw = json.loads(args.input_json.read_text(encoding="utf-8"))
        report = evaluate_prumo_gates(
            hypothesis_id=str(raw.get("hypothesis_id") or "HYP-WIN-UNSPECIFIED-000-v1"),
            symbol=str(raw.get("symbol") or "WIN"),
            returns=list(raw["returns"]),
            returns_matrix=raw.get("returns_matrix"),
            n_trials=int(raw.get("n_trials", 1)),
            global_n_trials=int(raw["global_n_trials"]) if raw.get("global_n_trials") is not None else None,
            trial_sharpes_history=raw.get("trial_sharpes_history"),
            benchmark_sr=float(raw.get("benchmark_sr", 0.0)),
            horizon_bars=int(raw.get("horizon_bars", 1)),
            cpcv_groups=int(raw.get("cpcv_groups", 6)),
            cpcv_test_groups=int(raw.get("cpcv_test_groups", 2)),
            purge=int(raw["purge"]) if raw.get("purge") is not None else None,
            embargo=int(raw["embargo"]) if raw.get("embargo") is not None else None,
            neighbor_net_pnls=raw.get("neighbor_net_pnls"),
            cost_stress_25pct_profitable=raw.get("cost_stress_25pct_profitable"),
            costs_validated=bool(raw.get("costs_validated", True)),
            dsr_min=args.dsr_min,
            pbo_max=args.pbo_max,
            ledger_path=args.ledger,
            seed=int(raw.get("seed", 42)),
        )
        if args.out_json is not None:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            tmp = args.out_json.with_suffix(args.out_json.suffix + ".tmp")
            tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, args.out_json)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "status": "BLOQUEADO",
                    "error": str(exc),
                    "operational_decision": "AGUARDAR",
                    "orders_enabled": False,
                    "fail_closed": True,
                    "seed": 42,
                },
                indent=2,
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
