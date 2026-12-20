"""Validador e Gerador Isolado do Protocolo Formal de Pré-Registro — Hunter Alpha (v1).

Área isolada de pesquisa (`research/hunter_alpha_prereg/prereg_protocol.py`).
Regras constitucionais e de governança:
- NÃO toca em `canonical_store/`, NÃO toca em dados de Holdout, NÃO altera o `Trial Ledger` real,
  NÃO aprova ordens reais (`orders_enabled=False`, `entry_permitted=False`, `decision="AGUARDAR"`).
- Impõe bloqueio fail-closed (exit code != 0) contra:
  1. Campos obrigatórios ausentes ou malformados;
  2. Reabertura das 4 famílias OHLCV encerradas nos Ciclos 71-84 (salvo nova fonte externa auditada
     com SHA-256 64 hex + justificativa econômica distinta formalmente aprovada);
  3. Instrumento `WDO` ou corretora sem custos validados (`WIN+rico`, custo zero, spoofing `validated=true`);
  4. Séries `adjusted_continuous` usadas para `EXECUTION_VALIDATION` ou `TICK_SLIPPAGE_SIMULATION`;
  5. Ticks trade-only sem Bid/Ask (`DS-MT5-RAW-TICKS-WIN-v1` / `unadjusted_ticks_trade_only`) usados como livro;
  6. Interseção de janela de pesquisa com Holdout/Embargo (`holdout_policy.yaml` + `boundary_sha256`);
  7. Grid search irrestrito (`max_trials_family > 10` ou `grid_search_unrestricted=True`);
  8. Ausência de regra point-in-time (`no_lookahead` / `available_at`) ou `seed != 42`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import broker_costs, holdout_guard, safety  # noqa: E402

PRUMO_SEED = 42
PROTOCOL_VERSION = "hunter-alpha-prereg-v1"
MAX_ALLOWED_TRIALS_PER_FAMILY = 10

REQUIRED_FIELDS: tuple[str, ...] = (
    "hypothesis_id",
    "economic_mechanism",
    "instrument",
    "source_dataset_id",
    "rolling_policy",
    "duplicate_policy",
    "timestamp_availability_rule",
    "decision_price_rule",
    "execution_cost_profile",
    "trial_budget_family",
    "max_trials_family",
    "holdout_policy_ref",
    "seed",
    "rejection_criteria",
)

CANONICAL_HYPOTHESIS_ID_RE = re.compile(r"^HYP-(WIN|WDO)-[A-Z0-9_]+-\d{3}-v\d+$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

# Famílias OHLCV encerradas nos Ciclos 71-84 (vedada reabertura sem nova fonte externa auditada)
CLOSED_OHLCV_FAMILIES: dict[str, tuple[str, ...]] = {
    "cross_asset_ohlcv": ("cross_asset", "cross-asset", "win_wdo_spread", "divergencia_win_wdo"),
    "win_momentum_m15": ("win_momentum_m15", "scr-win-mom-m15", "momentum_m15", "win_mom_m15"),
    "win_orb_vol_m5": ("win_orb_vol_m5", "hyp-win-orb-vol-m5", "orb_vol_m5", "orb_m5"),
    "win_vol_comp_d1": ("win_vol_comp_d1", "hyp-win-vol-comp-d1", "vol_comp_d1", "compressao_diaria_d1"),
}

TRADE_ONLY_TICK_DATASETS: frozenset[str] = frozenset({
    "DS-MT5-RAW-TICKS-WIN-v1",
})

ORDERBOOK_USAGES: frozenset[str] = frozenset({
    "ORDERBOOK_L1_BBO",
    "SPREAD_BBO_EXECUTION",
    "DOM_QUEUE_SIMULATION",
    "BOOK_IMBALANCE_EXECUTION",
})

EXECUTABLE_USAGES: frozenset[str] = frozenset({
    "EXECUTION_VALIDATION",
    "TICK_SLIPPAGE_SIMULATION",
    "LIVE_ORDERS",
})

VOLATILE_HASH_KEYS: frozenset[str] = frozenset({
    "prereg_sha256",
    "validated_at_utc",
    "validation_result",
})


def compute_prereg_sha256(payload: dict[str, Any]) -> str:
    """Calcula SHA-256 canônico e determinístico sobre o payload de pré-registro (excluindo metadados voláteis)."""
    if not isinstance(payload, dict):
        raise ValueError("Payload de pré-registro deve ser um objeto JSON (dict).")
    clean = {k: v for k, v in payload.items() if k not in VOLATILE_HASH_KEYS}
    canonical = json.dumps(clean, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _detect_closed_ohlcv_family(payload: dict[str, Any]) -> str | None:
    """Detecta se `trial_budget_family` ou `hypothesis_id` tenta reabrir uma família OHLCV encerrada (Ciclos 71-84)."""
    fam_text = str(payload.get("trial_budget_family") or "").strip().lower()
    hyp_text = str(payload.get("hypothesis_id") or "").strip().lower()
    combined = f"{fam_text} {hyp_text}"
    for canonical_fam, tokens in CLOSED_OHLCV_FAMILIES.items():
        if fam_text == canonical_fam or any(tok in combined for tok in tokens):
            return canonical_fam
    return None


def _has_valid_reopen_override(payload: dict[str, Any]) -> bool:
    ov = payload.get("reopen_override")
    if not isinstance(ov, dict):
        return False
    if ov.get("audited_new_external_source") is not True:
        return False
    if ov.get("distinct_economic_rationale_approved") is not True:
        return False
    src_sha = str(ov.get("new_source_sha256") or "").strip().lower()
    approval_ref = str(ov.get("approval_reference") or "").strip()
    return bool(HEX64_RE.match(src_sha)) and len(approval_ref) >= 12


def validate_preregistration(
    payload: dict[str, Any],
    *,
    config_dir: Path | None = None,
    policy_path: Path | None = None,
) -> dict[str, Any]:
    """Valida um pré-registro do Hunter Alpha em modo estritamente fail-closed (somente leitura)."""
    safety.assert_runtime_safety_locks()
    violations: list[dict[str, str]] = []

    def _fail(code: str, message: str) -> None:
        violations.append({"code": code, "message": message})

    if not isinstance(payload, dict):
        return {
            "protocol_version": PROTOCOL_VERSION,
            "valid": False,
            "prereg_sha256": None,
            "status": "REJEITADO_FAIL_CLOSED",
            "operational_decision": "AGUARDAR",
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
            "violations": [{"code": "invalid_root", "message": "Pré-registro deve ser um objeto JSON."}],
        }

    # 1. Campos obrigatórios
    missing = [k for k in REQUIRED_FIELDS if k not in payload or payload[k] is None or payload[k] == ""]
    if missing:
        _fail("missing_required_fields", f"Campos obrigatórios ausentes ou vazios: {missing}")

    # 2. Seed = 42 estrito (sem bool)
    seed_val = payload.get("seed")
    if isinstance(seed_val, bool) or seed_val != PRUMO_SEED:
        _fail("invalid_seed", f"seed deve ser exatamente inteiro 42 (recebido: {seed_val!r}).")

    # 3. Instrumento e hypothesis_id canônico
    inst = str(payload.get("instrument") or "").strip().upper()
    hyp_id = str(payload.get("hypothesis_id") or "").strip()
    if inst not in {"WIN", "WDO"}:
        _fail("invalid_instrument", f"Instrumento não suportado: {inst!r} (permitido: WIN; WDO bloqueado até validação).")
    if hyp_id and not CANONICAL_HYPOTHESIS_ID_RE.match(hyp_id):
        _fail(
            "invalid_hypothesis_id",
            f"hypothesis_id '{hyp_id}' fora do padrão canônico v3.1 HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>.",
        )
    elif hyp_id and inst in {"WIN", "WDO"} and not hyp_id.startswith(f"HYP-{inst}-"):
        _fail("hypothesis_instrument_mismatch", f"hypothesis_id '{hyp_id}' incompatível com instrument='{inst}'.")

    # 4. Justificativa econômica causal
    mech = str(payload.get("economic_mechanism") or "").strip()
    if len(mech) < 40:
        _fail("weak_economic_mechanism", "economic_mechanism deve explicar o mecanismo econômico causal (>= 40 caracteres).")

    # 5. Bloqueio de reabertura de famílias OHLCV encerradas nos Ciclos 71-84
    closed_fam = _detect_closed_ohlcv_family(payload)
    if closed_fam is not None and not _has_valid_reopen_override(payload):
        _fail(
            "closed_ohlcv_family_reopen_blocked",
            f"Reabertura da família OHLCV encerrada '{closed_fam}' (Ciclos 71-84) é bloqueada em fail-closed "
            "sob PAUSA_GERAL_OHLCV_ALPHA_HUNTING, salvo nova fonte externa auditada (SHA-256) + justificativa distinta aprovada.",
        )

    # 6. Política de rollover e uso de ticks trade-only
    src_ds = str(payload.get("source_dataset_id") or "").strip()
    rp = payload.get("rolling_policy")
    if not isinstance(rp, dict):
        _fail("invalid_rolling_policy", "rolling_policy deve ser um objeto com 'series_type' e 'intended_usage'.")
    else:
        series_type = str(rp.get("series_type") or "").strip()
        intended_usage = str(rp.get("intended_usage") or "").strip().upper()
        if not series_type or not intended_usage:
            _fail("incomplete_rolling_policy", "rolling_policy exige 'series_type' e 'intended_usage'.")
        if intended_usage in {"LIVE_ORDERS", "HOLDOUT_DISCOVERY"}:
            _fail("prohibited_usage", f"Uso '{intended_usage}' estritamente proibido pelo Manifesto v3.1.")
        if series_type == "adjusted_continuous" and intended_usage in EXECUTABLE_USAGES:
            _fail(
                "adjusted_series_executable_blocked",
                f"Série adjusted_continuous ({src_ds}) proibida para '{intended_usage}' (Manifesto Seção 5.1).",
            )
        if (series_type == "unadjusted_ticks_trade_only" or src_ds in TRADE_ONLY_TICK_DATASETS) and (
            intended_usage in ORDERBOOK_USAGES or intended_usage in EXECUTABLE_USAGES
        ):
            _fail(
                "trade_only_ticks_as_book_blocked",
                f"Ticks trade-only sem Bid/Ask ({src_ds}) proibidos como livro/BBO/execução ('{intended_usage}').",
            )

    # 7. Política de duplicatas
    dup = payload.get("duplicate_policy")
    if not isinstance(dup, dict) or not str(dup.get("policy_name") or "").strip():
        _fail("invalid_duplicate_policy", "duplicate_policy deve ser um objeto com 'policy_name' explícito.")
    elif isinstance(rp, dict) and "ticks" in str(rp.get("series_type") or "").lower():
        if dup.get("rows_dropped") != 0:
            _fail("tick_duplicates_drop_forbidden", "Para datasets de ticks, duplicate_policy.rows_dropped deve ser 0.")
        rm = str(dup.get("read_mode") or "").strip().upper()
        if rm not in {"INCLUDE_ALL", "EXCLUDE_EXACT_CONSECUTIVE_DUPLICATE"}:
            _fail("tick_duplicate_read_mode_required", "Para datasets de ticks, duplicate_policy.read_mode deve ser explícito.")

    # 8. Disponibilidade temporal point-in-time (sem look-ahead)
    ts_rule = payload.get("timestamp_availability_rule")
    if not isinstance(ts_rule, dict):
        _fail("invalid_timestamp_rule", "timestamp_availability_rule deve ser um objeto.")
    else:
        if ts_rule.get("point_in_time") is not True:
            _fail("pit_required", "timestamp_availability_rule.point_in_time deve ser true.")
        if ts_rule.get("no_lookahead") is not True:
            _fail("no_lookahead_required", "timestamp_availability_rule.no_lookahead deve ser true.")
        if not str(ts_rule.get("availability_field") or "").strip():
            _fail("availability_field_required", "timestamp_availability_rule.availability_field é obrigatório (ex.: available_at).")
        tz_str = str(ts_rule.get("timezone") or "").strip()
        if not tz_str or "naive" in tz_str.lower():
            _fail("timezone_required", "timestamp_availability_rule.timezone explícito obrigatório (timestamps naive proibidos).")

    # 9. Regra de preço de decisão
    dp_rule = payload.get("decision_price_rule")
    if not isinstance(dp_rule, dict):
        _fail("invalid_decision_price_rule", "decision_price_rule deve ser um objeto.")
    else:
        if dp_rule.get("causal_lag_only") is not True:
            _fail("causal_decision_price_required", "decision_price_rule.causal_lag_only deve ser true.")
        if dp_rule.get("uses_adjusted_price_as_executable") is True:
            _fail("adjusted_price_executable_forbidden", "decision_price_rule.uses_adjusted_price_as_executable não pode ser true.")
        if not str(dp_rule.get("description") or "").strip():
            _fail("decision_price_description_required", "decision_price_rule.description é obrigatório.")

    # 10. Custos reais validados (sem spoofing, sem custo zero, WDO e WIN+rico bloqueados)
    eff_cfg = config_dir if config_dir is not None else (REPO_ROOT / "config")
    ecp = payload.get("execution_cost_profile")
    if not isinstance(ecp, dict):
        _fail("invalid_cost_profile", "execution_cost_profile deve ser um objeto.")
    else:
        broker_id = str(ecp.get("broker_id") or "").strip().lower()
        fee_decl = ecp.get("per_contract_fee_brl")
        slip_decl = ecp.get("slippage_pts")
        if not broker_id:
            _fail("missing_broker_id", "execution_cost_profile.broker_id é obrigatório.")
        if (
            isinstance(fee_decl, bool)
            or fee_decl is None
            or not math.isfinite(float(fee_decl))
            or float(fee_decl) <= 0.0
        ):
            _fail("zero_or_invalid_cost_forbidden", f"Custo por lado inválido/zero proibido: {fee_decl!r}.")
        if (
            isinstance(slip_decl, bool)
            or slip_decl is None
            or not math.isfinite(float(slip_decl))
            or float(slip_decl) <= 0.0
        ):
            _fail("zero_or_invalid_slippage_forbidden", f"Slippage inválido/zero proibido: {slip_decl!r}.")

        if inst in {"WIN", "WDO"} and broker_id:
            resolved = broker_costs.resolve_broker_costs(eff_cfg, symbol=inst, broker_id=broker_id)
            real_validated = bool(resolved.get("validated", False))
            if not real_validated:
                spoof_note = " (spoofing validated=true detectado e recusado)" if ecp.get("validated") is True else ""
                _fail(
                    "unvalidated_cost_profile_blocked",
                    f"Perfil de custo {inst}/{broker_id} possui validated=false na configuração oficial{spoof_note} (fail-closed).",
                )
            else:
                # Se validado (ex.: WIN/inter), não pode declarar taxa abaixo do custo real auditado
                real_fee = float(resolved.get("per_contract_fee") or 0.0)
                if not isinstance(fee_decl, bool) and fee_decl is not None and float(fee_decl) < real_fee - 1e-9:
                    _fail(
                        "cost_understated_below_validated_floor",
                        f"Taxa declarada ({fee_decl}) inferior ao custo real auditado ({real_fee}) para {inst}/{broker_id}.",
                    )

    # 11. Orçamento de trials da família (bloqueia grid search irrestrito)
    max_trials = payload.get("max_trials_family")
    if isinstance(max_trials, bool) or not isinstance(max_trials, int) or max_trials < 1 or max_trials > MAX_ALLOWED_TRIALS_PER_FAMILY:
        _fail(
            "invalid_max_trials_family",
            f"max_trials_family deve ser inteiro em [1, {MAX_ALLOWED_TRIALS_PER_FAMILY}] (recebido: {max_trials!r}; grid search irrestrito proibido).",
        )
    if payload.get("grid_search_unrestricted") is True:
        _fail("unrestricted_grid_search_blocked", "grid_search_unrestricted=true é estritamente proibido.")
    grid_combos = payload.get("parameter_grid_combinations")
    if grid_combos is not None:
        if isinstance(grid_combos, bool) or not isinstance(grid_combos, int) or grid_combos < 1:
            _fail("invalid_parameter_grid_combinations", f"parameter_grid_combinations inválido: {grid_combos!r}.")
        elif isinstance(max_trials, int) and not isinstance(max_trials, bool) and grid_combos > max_trials:
            _fail(
                "grid_exceeds_trial_budget",
                f"parameter_grid_combinations ({grid_combos}) excede max_trials_family ({max_trials}).",
            )

    # 12. Proteção de Holdout/Embargo + boundary_sha256 (fail-closed)
    h_ref = payload.get("holdout_policy_ref")
    if not isinstance(h_ref, dict):
        _fail("invalid_holdout_policy_ref", "holdout_policy_ref deve ser um objeto com datas de pesquisa e perfil.")
    else:
        w_start = str(h_ref.get("research_window_start") or "").strip()
        w_end = str(h_ref.get("research_window_end") or "").strip()
        try:
            d0 = date.fromisoformat(w_start)
            d1 = date.fromisoformat(w_end)
            if d0 > d1:
                _fail("inverted_research_window", f"Janela de pesquisa invertida: {w_start} > {w_end}.")
            else:
                try:
                    ov_def, pol = holdout_guard.find_holdout_overlaps(w_start, w_end, boundary_profile="default", policy_path=policy_path)
                    ov_emb, _ = holdout_guard.find_embargo_overlaps(w_start, w_end, boundary_profile="expanded_m1_win", policy_path=policy_path)
                    ov_exp, _ = holdout_guard.find_holdout_overlaps(w_start, w_end, boundary_profile="expanded_m1_win", policy_path=policy_path)
                    if ov_def or ov_emb or ov_exp:
                        _fail(
                            "holdout_or_embargo_overlap_blocked",
                            f"Janela [{w_start}..{w_end}] intersecta Holdout/Embargo selado "
                            f"(default={ov_def}, embargo={ov_emb}, expanded={ov_exp}; fail-closed).",
                        )
                    # Confere policy_sha256 caso declarado no pré-registro
                    decl_pol_sha = str(h_ref.get("policy_sha256") or "").strip().lower()
                    if decl_pol_sha and decl_pol_sha != str(pol.get("policy_sha256", "")).lower():
                        _fail(
                            "holdout_policy_sha256_mismatch",
                            f"policy_sha256 declarado ({decl_pol_sha[:16]}...) diverge da política oficial.",
                        )
                except holdout_guard.HoldoutAccessError as exc:
                    _fail("holdout_policy_integrity_error", str(exc))
        except ValueError:
            _fail("invalid_research_window_dates", f"Datas de janela inválidas em holdout_policy_ref: {w_start!r}..{w_end!r}.")

    # 13. Critérios de rejeição congelados v3.1
    rc = payload.get("rejection_criteria")
    if not isinstance(rc, dict):
        _fail("invalid_rejection_criteria", "rejection_criteria deve ser um objeto com os limiares congelados v3.1.")
    else:
        try:
            if float(rc.get("dsr_min", 0.0)) < 0.95:
                _fail("weak_dsr_threshold", "rejection_criteria.dsr_min deve ser >= 0.95 (Manifesto v3.1).")
            if float(rc.get("pbo_max", 1.0)) > 0.10:
                _fail("weak_pbo_threshold", "rejection_criteria.pbo_max deve ser <= 0.10 (Manifesto v3.1).")
            if float(rc.get("cpcv_min", 0.0)) < 0.60:
                _fail("weak_cpcv_threshold", "rejection_criteria.cpcv_min deve ser >= 0.60 (Manifesto v3.1).")
            if float(rc.get("top5_share_max", 1.0)) > 0.50:
                _fail("weak_top5_threshold", "rejection_criteria.top5_share_max deve ser <= 0.50 (Manifesto v3.1).")
            if float(rc.get("cost_stress_min_pct", 0.0)) < 25.0:
                _fail("weak_cost_stress_threshold", "rejection_criteria.cost_stress_min_pct deve ser >= 25.0 (Manifesto v3.1).")
            if rc.get("ic95_lower_gt_zero") is not True:
                _fail("weak_ic95_threshold", "rejection_criteria.ic95_lower_gt_zero deve ser true (Manifesto v3.1).")
        except (TypeError, ValueError):
            _fail("malformed_rejection_criteria", "Valores numéricos inválidos em rejection_criteria.")

    digest = compute_prereg_sha256(payload)
    is_valid = len(violations) == 0
    return {
        "protocol_version": PROTOCOL_VERSION,
        "valid": is_valid,
        "hypothesis_id": hyp_id or None,
        "instrument": inst or None,
        "prereg_sha256": digest,
        "seed": PRUMO_SEED,
        "status": "RASCUNHO_NAO_EXECUTADO" if is_valid else "REJEITADO_FAIL_CLOSED",
        "operational_decision": "AGUARDAR",
        "research_status": "PAUSA_GERAL_OHLCV_ALPHA_HUNTING",
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
        "trial_ledger_mutated": False,
        "violations_count": len(violations),
        "violations": violations,
    }


def emit_deterministic_receipt(result: dict[str, Any], payload: dict[str, Any], emit_dir: Path) -> tuple[Path, Path]:
    """Grava recibo isolado JSON + Markdown (sem tocar no Trial Ledger real nem aprovar trades)."""
    emit_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", str(result.get("hypothesis_id") or "prereg"))
    short_hash = str(result.get("prereg_sha256") or "invalid")[:12]

    json_dest = emit_dir / f"{slug}_{short_hash}.receipt.json"
    md_dest = emit_dir / f"{slug}_{short_hash}.receipt.md"

    receipt_obj = {
        "receipt_schema": "hunter-alpha-prereg-receipt-v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "validation": result,
        "preregistration_payload": payload,
    }
    tmp_j = json_dest.with_suffix(".json.tmp")
    tmp_j.write_text(json.dumps(receipt_obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_j, json_dest)

    md_lines = [
        f"# Recibo de Pré-Registro — `{result.get('hypothesis_id')}`",
        "",
        f"- **Protocolo:** `{result['protocol_version']}`",
        f"- **Válido:** `{result['valid']}` | **Status:** `{result['status']}`",
        f"- **SHA-256 Canônico:** `{result['prereg_sha256']}`",
        f"- **Decisão Operacional:** `{result['operational_decision']}` (`orders_enabled={result['orders_enabled']}`, `entry_permitted={result['entry_permitted']}`)",
        f"- **Trial Ledger Real Mutado:** `{result['trial_ledger_mutated']}`",
        f"- **Violações ({result['violations_count']}):**",
    ]
    if result["violations"]:
        for v in result["violations"]:
            md_lines.append(f"  - `{v['code']}`: {v['message']}")
    else:
        md_lines.append("  - Nenhuma (apto apenas como `RASCUNHO_NAO_EXECUTADO`; execução requer liberação humana).")
    tmp_m = md_dest.with_suffix(".md.tmp")
    tmp_m.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    os.replace(tmp_m, md_dest)
    return json_dest, md_dest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validador/Gerador do Protocolo Formal de Pré-Registro Hunter Alpha (v1) — PRUMO QUANT."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--validate", type=Path, help="Valida um arquivo JSON de pré-registro em modo fail-closed")
    mode.add_argument("--hash-only", type=Path, help="Calcula apenas o SHA-256 canônico determinístico do JSON")
    parser.add_argument("--emit-dir", type=Path, default=None, help="Diretório isolado opcional para gravar recibo JSON/MD")
    args = parser.parse_args(argv)

    target_path = args.validate or args.hash_only
    if not target_path.is_file():
        print(json.dumps({"valid": False, "error": f"Arquivo não encontrado: {target_path}", "operational_decision": "AGUARDAR"}, ensure_ascii=False))
        return 1

    try:
        payload = json.loads(target_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(json.dumps({"valid": False, "error": f"JSON malformado: {exc}", "operational_decision": "AGUARDAR"}, ensure_ascii=False))
        return 1

    if args.hash_only is not None:
        if not isinstance(payload, dict) or isinstance(payload.get("seed"), bool) or payload.get("seed") != PRUMO_SEED:
            print(json.dumps({"valid": False, "error": "seed=42 obrigatório para hash canônico (fail-closed).", "operational_decision": "AGUARDAR"}, ensure_ascii=False))
            return 1
        digest = compute_prereg_sha256(payload)
        print(json.dumps({
            "protocol_version": PROTOCOL_VERSION,
            "file": str(target_path),
            "prereg_sha256": digest,
            "seed": PRUMO_SEED,
            "operational_decision": "AGUARDAR",
            "orders_enabled": False,
        }, indent=2, ensure_ascii=False))
        return 0

    result = validate_preregistration(payload)
    if args.emit_dir is not None and result["valid"]:
        j_p, m_p = emit_deterministic_receipt(result, payload, args.emit_dir)
        result["emitted_receipt_json"] = str(j_p)
        result["emitted_receipt_md"] = str(m_p)

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
