"""Monitoramento de Drift em Produção (Live/Paper vs. Baseline OOS).

Detecta degradação silenciosa de edge antes de virar prejuízo acumulado:
- Slippage realizado vs. slippage esperado no backtest
- Taxa de acerto (win rate) realizada vs. OOS esperada (teste binomial / z-score)
- Expectativa média realizada vs. OOS esperada
- Detecção sequencial de edge decay via Page-Hinkley e CUSUM unilateral
"""
from __future__ import annotations

import math
import statistics
from pathlib import Path
from typing import Any

from .policy_loader import load_validation_thresholds

CANONICAL_DRIFT_STATES: tuple[str, ...] = ("NORMAL", "ALERTA", "DEGRADADO", "SUSPENSO")


def load_drift_policy(path: Path | None = None) -> dict[str, Any]:
    """Lê e valida a seção `drift_monitor` de `governance/policies/validation_thresholds.yaml` em runtime."""
    pol = load_validation_thresholds(path)
    dm = pol["drift_monitor"]
    raw_states = tuple(str(s).strip().upper() for s in (dm.get("states") or CANONICAL_DRIFT_STATES))
    for req in CANONICAL_DRIFT_STATES:
        if req not in raw_states:
            raise RuntimeError(f"Estado canônico ausente em validation_thresholds.yaml (drift_monitor): {req}")
    min_samples = int(dm.get("page_hinkley_min_samples", 30))
    if min_samples < 2:
        raise RuntimeError(f"page_hinkley_min_samples inválido em validation_thresholds.yaml: {min_samples}")
    threshold_sigmas = float(dm.get("page_hinkley_threshold_sigmas", 3.0))
    if not math.isfinite(threshold_sigmas) or threshold_sigmas <= 0.0:
        raise RuntimeError(f"page_hinkley_threshold_sigmas inválido em validation_thresholds.yaml: {threshold_sigmas}")
    return {
        "states": raw_states,
        "auto_suspend_on_breach": bool(dm.get("auto_suspend_on_breach", True)),
        "require_formal_revalidation_after_suspension": bool(
            dm.get("require_formal_revalidation_after_suspension", True)
        ),
        "page_hinkley_min_samples": min_samples,
        "page_hinkley_threshold_sigmas": threshold_sigmas,
        "policy_sha256": str(pol["_sha256"]),
    }


def detect_sequential_edge_decay(
    pnls: list[float] | None,
    expected_avg_pnl: float,
    delta: float | None = None,
    ph_threshold: float | None = None,
    cusum_k: float | None = None,
    cusum_h: float | None = None,
    min_observations: int | None = None,
    min_samples: int | None = None,
    previous_alert_active: bool = False,
    fail_closed_on_invalid: bool = True,
    policy_path: Path | None = None,
) -> dict[str, Any]:
    """Executa detecção sequencial fail-closed de degradação de edge (Page-Hinkley + CUSUM unilateral).

    - Lê em runtime `page_hinkley_min_samples` e `page_hinkley_threshold_sigmas` de
      `governance/policies/validation_thresholds.yaml` quando não sobrescritos explicitamente.
    - Suporta `min_samples` (alias canônico para `min_observations`).
    - Persiste alerta (`previous_alert_active=True`) até revalidação/reset explícito.
    - Falha fechado (`decay_detected=True`, `invalid_data_detected=True`, `stability_state='SUSPENSO'`)
      diante de dados ausentes, `NaN`, infinitos ou tipos inválidos quando `fail_closed_on_invalid=True`.
    """
    policy = load_drift_policy(policy_path)
    policy_min = int(policy["page_hinkley_min_samples"])
    policy_sigmas = float(policy["page_hinkley_threshold_sigmas"])
    if min_samples is not None:
        eff_min = int(min_samples)
    elif min_observations is not None:
        eff_min = int(min_observations)
    else:
        eff_min = policy_min
    if eff_min < 2:
        raise ValueError("min_samples deve ser >= 2")

    policy_meta = {
        "policy_sha256": policy["policy_sha256"],
        "policy_thresholds": {
            "page_hinkley_min_samples": policy_min,
            "page_hinkley_threshold_sigmas": policy_sigmas,
            "auto_suspend_on_breach": policy["auto_suspend_on_breach"],
            "require_formal_revalidation_after_suspension": policy["require_formal_revalidation_after_suspension"],
        },
    }

    exp_valid = (
        isinstance(expected_avg_pnl, (int, float))
        and not isinstance(expected_avg_pnl, bool)
        and math.isfinite(float(expected_avg_pnl))
    )
    if pnls is None or not isinstance(pnls, list) or not exp_valid:
        tripped = bool(fail_closed_on_invalid) or bool(previous_alert_active)
        return {
            "decay_detected": tripped,
            "stability_state": "SUSPENSO" if tripped else "NORMAL",
            "invalid_data_detected": True,
            "alert_persisted": bool(previous_alert_active),
            "min_samples": eff_min,
            "page_hinkley": {"triggered": bool(fail_closed_on_invalid), "statistic": 0.0, "threshold": ph_threshold, "trigger_index": None},
            "cusum": {"triggered": bool(fail_closed_on_invalid), "statistic": 0.0, "threshold": cusum_h, "trigger_index": None},
            "alerts": ["Dados ausentes ou inválidos no detector sequencial de edge decay (fail-closed)"],
            **policy_meta,
            "decision": "AGUARDAR",
            "orders_enabled": False,
        }

    exp_val = float(expected_avg_pnl)
    clean_pnls: list[float] = []
    invalid_count = 0
    for x in pnls:
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            invalid_count += 1
            continue
        fx = float(x)
        if not math.isfinite(fx):
            invalid_count += 1
            continue
        clean_pnls.append(fx)

    if invalid_count > 0 and fail_closed_on_invalid:
        return {
            "decay_detected": True,
            "stability_state": "SUSPENSO",
            "invalid_data_detected": True,
            "invalid_count": invalid_count,
            "alert_persisted": bool(previous_alert_active),
            "min_samples": eff_min,
            "page_hinkley": {"triggered": True, "statistic": 0.0, "threshold": ph_threshold, "trigger_index": None},
            "cusum": {"triggered": True, "statistic": 0.0, "threshold": cusum_h, "trigger_index": None},
            "alerts": [f"Detector sequencial fail-closed: {invalid_count} valor(es) NaN/Inf/inválido(s) em pnls"],
            **policy_meta,
            "decision": "AGUARDAR",
            "orders_enabled": False,
        }

    n = len(clean_pnls)
    if n < eff_min:
        persisted = bool(previous_alert_active)
        return {
            "decay_detected": persisted,
            "stability_state": "SUSPENSO" if persisted else "NORMAL",
            "invalid_data_detected": False,
            "alert_persisted": persisted,
            "min_samples": eff_min,
            "page_hinkley": {"triggered": persisted, "statistic": 0.0, "threshold": ph_threshold, "trigger_index": None},
            "cusum": {"triggered": persisted, "statistic": 0.0, "threshold": cusum_h, "trigger_index": None},
            "alerts": ["Alerta anterior de edge decay mantido por persistência até revalidação formal"] if persisted else [],
            **policy_meta,
            "decision": "AGUARDAR",
            "orders_enabled": False,
        }

    ref_std = statistics.stdev(clean_pnls[:eff_min]) if eff_min >= 2 else 0.0
    if ref_std <= 1e-9:
        ref_std = statistics.stdev(clean_pnls) if n >= 2 else 1.0
    if ref_std <= 1e-9:
        ref_std = max(abs(exp_val) * 0.25, 1.0)

    eff_delta = float(delta) if delta is not None else 0.05 * ref_std
    eff_ph_threshold = float(ph_threshold) if ph_threshold is not None else (policy_sigmas * ref_std)
    eff_cusum_k = float(cusum_k) if cusum_k is not None else 0.5 * ref_std
    eff_cusum_h = float(cusum_h) if cusum_h is not None else (policy_sigmas * ref_std)

    # 1. Page-Hinkley unilateral (queda na média acumulada)
    running_sum = 0.0
    m_t = 0.0
    max_m = 0.0
    max_ph = 0.0
    ph_trigger_idx: int | None = None
    for idx, x in enumerate(clean_pnls, start=1):
        running_sum += x
        mean_t = running_sum / idx
        m_t += (x - mean_t + eff_delta)
        if m_t > max_m:
            max_m = m_t
        ph_stat = max_m - m_t
        if ph_stat > max_ph:
            max_ph = ph_stat
        if idx >= eff_min and ph_stat > eff_ph_threshold and ph_trigger_idx is None:
            ph_trigger_idx = idx - 1

    # 2. CUSUM unilateral inferior (quedas abaixo de expected_avg_pnl - k)
    c_minus = 0.0
    max_cusum = 0.0
    cusum_trigger_idx: int | None = None
    for idx, x in enumerate(clean_pnls):
        c_minus = max(0.0, (exp_val - eff_cusum_k) - x + c_minus)
        if c_minus > max_cusum:
            max_cusum = c_minus
        if (idx + 1) >= eff_min and c_minus > eff_cusum_h and cusum_trigger_idx is None:
            cusum_trigger_idx = idx

    ph_triggered = ph_trigger_idx is not None
    cusum_triggered = cusum_trigger_idx is not None
    persisted = bool(previous_alert_active)
    alerts: list[str] = []
    if persisted:
        alerts.append("Alerta anterior de edge decay mantido por persistência até revalidação formal")
    if ph_triggered:
        alerts.append(
            f"Page-Hinkley detectou queda de regime no trade #{ph_trigger_idx} "
            f"(PH={max_ph:.2f} > {eff_ph_threshold:.2f}, sigmas={policy_sigmas:g})"
        )
    if cusum_triggered:
        alerts.append(
            f"CUSUM unilateral detectou degradação de expectativa no trade #{cusum_trigger_idx} "
            f"(C-={max_cusum:.2f} > {eff_cusum_h:.2f}, sigmas={policy_sigmas:g})"
        )

    decay_detected = ph_triggered or cusum_triggered or persisted
    return {
        "decay_detected": decay_detected,
        "stability_state": "SUSPENSO" if decay_detected else "NORMAL",
        "invalid_data_detected": False,
        "alert_persisted": persisted,
        "min_samples": eff_min,
        "page_hinkley": {
            "triggered": ph_triggered,
            "statistic": round(max_ph, 4),
            "threshold": round(eff_ph_threshold, 4),
            "threshold_sigmas": policy_sigmas,
            "delta": round(eff_delta, 4),
            "trigger_index": ph_trigger_idx,
        },
        "cusum": {
            "triggered": cusum_triggered,
            "statistic": round(max_cusum, 4),
            "threshold": round(eff_cusum_h, 4),
            "threshold_sigmas": policy_sigmas,
            "k": round(eff_cusum_k, 4),
            "trigger_index": cusum_trigger_idx,
        },
        "alerts": alerts,
        **policy_meta,
        "decision": "AGUARDAR",
        "orders_enabled": False,
    }


def evaluate_execution_drift(
    baseline: dict[str, Any],
    observed_trades: list[dict[str, Any]] | None,
    min_sample: int | None = None,
    strategy_id: str | None = None,
    min_samples: int | None = None,
    previous_alert_active: bool = False,
    fail_closed_on_invalid: bool = True,
    policy_path: Path | None = None,
) -> dict[str, Any]:
    """Compara trades recentes (paper/live) contra métricas aprovadas na validação OOS.

    Lê limiares em runtime de `governance/policies/validation_thresholds.yaml` (`drift_monitor`)
    e emite exclusivamente estados canônicos `NORMAL` / `ALERTA` / `DEGRADADO` / `SUSPENSO`.

    baseline: {expected_win_rate, expected_avg_pnl, expected_slippage_pts}
    observed_trades: lista de {net_pnl, slippage_pts?}
    """
    policy = load_drift_policy(policy_path)
    policy_min = int(policy["page_hinkley_min_samples"])
    if min_samples is not None:
        eff_min = int(min_samples)
    elif min_sample is not None:
        eff_min = int(min_sample)
    else:
        eff_min = policy_min
    if eff_min < 2:
        raise ValueError("min_samples deve ser >= 2")

    policy_meta = {
        "policy_sha256": policy["policy_sha256"],
        "policy_thresholds": {
            "states": list(policy["states"]),
            "auto_suspend_on_breach": policy["auto_suspend_on_breach"],
            "require_formal_revalidation_after_suspension": policy["require_formal_revalidation_after_suspension"],
            "page_hinkley_min_samples": policy_min,
            "page_hinkley_threshold_sigmas": policy["page_hinkley_threshold_sigmas"],
        },
    }

    if not isinstance(baseline, dict):
        raise ValueError("baseline deve ser objeto")
    try:
        raw_wr = baseline.get("expected_win_rate", 0.5)
        raw_pnl = baseline.get("expected_avg_pnl", 0.0)
        raw_slip = baseline.get("expected_slippage_pts", 0.0)
        if any(isinstance(v, bool) for v in (raw_wr, raw_pnl, raw_slip)):
            raise ValueError("Parâmetros de baseline inválidos")
        exp_wr = float(raw_wr)
        exp_pnl = float(raw_pnl)
        exp_slip = float(raw_slip)
    except (TypeError, ValueError) as exc:
        raise ValueError("Parâmetros de baseline inválidos") from exc
    if not (0.0 < exp_wr < 1.0) or not math.isfinite(exp_pnl) or not math.isfinite(exp_slip) or exp_slip < 0:
        raise ValueError("Parâmetros de baseline inválidos")

    if observed_trades is None or not isinstance(observed_trades, list):
        tripped = bool(fail_closed_on_invalid) or bool(previous_alert_active)
        auto_susp = tripped and bool(policy["auto_suspend_on_breach"])
        return {
            "status": "DRIFT_ALERT" if tripped else "INSUFFICIENT_SAMPLE",
            "stability_state": "SUSPENSO" if tripped else "NORMAL",
            "auto_suspend": auto_susp,
            "revalidation_required": auto_susp and bool(policy["require_formal_revalidation_after_suspension"]),
            "invalid_data_detected": True,
            "alert_persisted": bool(previous_alert_active),
            "drift_detected": tripped,
            "sample_size": 0,
            "min_sample": eff_min,
            "min_samples": eff_min,
            "alerts": ["Série observed_trades ausente ou inválida (fail-closed)"],
            "recommendation": "SUSPENDER_E_REVALIDAR" if tripped else "AGUARDAR_AMOSTRA",
            **policy_meta,
            "decision": "AGUARDAR",
            "orders_enabled": False,
        }

    pnls: list[float] = []
    slips: list[float] = []
    invalid_rows = 0
    for t in observed_trades:
        if not isinstance(t, dict) or "net_pnl" not in t:
            invalid_rows += 1
            continue
        raw_p = t["net_pnl"]
        if isinstance(raw_p, bool) or not isinstance(raw_p, (int, float)) or not math.isfinite(float(raw_p)):
            invalid_rows += 1
            continue
        pnls.append(float(raw_p))
        if "slippage_pts" in t and t["slippage_pts"] is not None:
            raw_s = t["slippage_pts"]
            if isinstance(raw_s, bool) or not isinstance(raw_s, (int, float)) or not math.isfinite(float(raw_s)):
                invalid_rows += 1
            else:
                slips.append(float(raw_s))

    if invalid_rows > 0 and fail_closed_on_invalid:
        alerts = [f"Dados ausentes/NaN/inválidos em observed_trades ({invalid_rows} registro(s), fail-closed)"]
        lifecycle_transition: dict[str, Any] | None = None
        if strategy_id:
            from .strategy_lifecycle import get_current_strategy_state, transition_strategy_state

            cur_state = get_current_strategy_state(strategy_id)
            if cur_state in {"APPROVED_RESEARCH", "PAPER_TRADING", "MONITORING", "DEGRADED"}:
                lifecycle_transition = transition_strategy_state(
                    strategy_id,
                    "SUSPENDED",
                    reason="Suspensão fail-closed por dados inválidos no Drift Monitor",
                    actor="drift_monitor",
                    metadata={"invalid_rows": invalid_rows},
                )
        return {
            "status": "DRIFT_ALERT",
            "stability_state": "SUSPENSO",
            "auto_suspend": bool(policy["auto_suspend_on_breach"]),
            "revalidation_required": bool(policy["require_formal_revalidation_after_suspension"]),
            "lifecycle_transition": lifecycle_transition,
            "invalid_data_detected": True,
            "invalid_rows": invalid_rows,
            "alert_persisted": bool(previous_alert_active),
            "drift_detected": True,
            "sample_size": len(pnls),
            "min_sample": eff_min,
            "min_samples": eff_min,
            "alerts": alerts,
            "recommendation": "SUSPENDER_E_REVALIDAR",
            **policy_meta,
            "decision": "AGUARDAR",
            "orders_enabled": False,
        }

    n = len(pnls)
    if n < eff_min:
        if previous_alert_active:
            return {
                "status": "DRIFT_ALERT",
                "stability_state": "SUSPENSO",
                "auto_suspend": bool(policy["auto_suspend_on_breach"]),
                "revalidation_required": bool(policy["require_formal_revalidation_after_suspension"]),
                "invalid_data_detected": False,
                "alert_persisted": True,
                "drift_detected": True,
                "sample_size": n,
                "min_sample": eff_min,
                "min_samples": eff_min,
                "alerts": ["Alerta de edge decay mantido por persistência até revalidação formal"],
                "recommendation": "SUSPENDER_E_REVALIDAR",
                **policy_meta,
                "decision": "AGUARDAR",
                "orders_enabled": False,
            }
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "stability_state": "ALERTA" if n > 0 else "NORMAL",
            "auto_suspend": False,
            "revalidation_required": False,
            "invalid_data_detected": False,
            "alert_persisted": False,
            "drift_detected": False,
            "sample_size": n,
            "min_sample": eff_min,
            "min_samples": eff_min,
            "alerts": [],
            "recommendation": "AGUARDAR_AMOSTRA",
            **policy_meta,
            "decision": "AGUARDAR",
            "orders_enabled": False,
        }

    wins = sum(1 for p in pnls if p > 0)
    obs_wr = wins / len(pnls)
    obs_avg_pnl = statistics.fmean(pnls)
    obs_std_pnl = statistics.stdev(pnls) if len(pnls) >= 2 else 0.0
    obs_avg_slip = statistics.fmean(slips) if slips else 0.0

    alerts: list[str] = []

    # 1. Queda estatisticamente relevante no Win Rate (z <= -1.96)
    wr_se = math.sqrt((exp_wr * (1.0 - exp_wr)) / len(pnls))
    wr_z = (obs_wr - exp_wr) / max(1e-9, wr_se)
    if wr_z <= -1.96:
        alerts.append(f"Drift de taxa de acerto: observado {obs_wr*100:.1f}% vs esperado {exp_wr*100:.1f}% (z={wr_z:.2f})")

    # 2. Degradação na expectativa média (z <= -1.96)
    if obs_std_pnl > 1e-9:
        pnl_se = obs_std_pnl / math.sqrt(len(pnls))
        pnl_z = (obs_avg_pnl - exp_pnl) / pnl_se
        if pnl_z <= -1.96:
            alerts.append(f"Drift de expectativa líquida: R$ {obs_avg_pnl:.2f} vs esperado R$ {exp_pnl:.2f} (z={pnl_z:.2f})")
    else:
        pnl_z = 0.0

    # 3. Slippage realizado 50% acima do modelado
    if slips and exp_slip > 0 and obs_avg_slip > exp_slip * 1.5:
        alerts.append(f"Slippage acima do modelo: {obs_avg_slip:.2f} pts vs {exp_slip:.2f} pts esperados")

    # 4. Detecção sequencial de edge decay (Page-Hinkley + CUSUM unilateral)
    seq_min_samples = min(10, eff_min) if (min_samples is not None or min_sample is not None) else policy_min
    sequential = detect_sequential_edge_decay(
        pnls=pnls,
        expected_avg_pnl=exp_pnl,
        min_samples=seq_min_samples,
        previous_alert_active=previous_alert_active,
        fail_closed_on_invalid=fail_closed_on_invalid,
        policy_path=policy_path,
    )
    alerts.extend(sequential["alerts"])

    drift = len(alerts) > 0 or bool(previous_alert_active)
    seq_triggered = bool(sequential.get("decay_detected", False))
    if seq_triggered or len(alerts) >= 2 or previous_alert_active:
        stability_state = "SUSPENSO"
    elif drift:
        stability_state = "DEGRADADO"
    elif wr_z <= -1.25 or pnl_z <= -1.25 or (exp_slip > 0 and obs_avg_slip > exp_slip * 1.2):
        stability_state = "ALERTA"
    else:
        stability_state = "NORMAL"

    auto_suspend = (stability_state == "SUSPENSO") and bool(policy["auto_suspend_on_breach"])
    lifecycle_transition: dict[str, Any] | None = None
    if auto_suspend and strategy_id:
        from .strategy_lifecycle import get_current_strategy_state, transition_strategy_state

        cur_state = get_current_strategy_state(strategy_id)
        if cur_state in {"APPROVED_RESEARCH", "PAPER_TRADING", "MONITORING", "DEGRADED"}:
            lifecycle_transition = transition_strategy_state(
                strategy_id,
                "SUSPENDED",
                reason="Suspensão automática pelo Drift Monitor (estado SUSPENSO): " + "; ".join(alerts[:3]),
                actor="drift_monitor",
                metadata={"stability_state": stability_state, "alerts": alerts},
            )

    return {
        "status": "DRIFT_ALERT" if drift else "NOMINAL",
        "stability_state": stability_state,
        "auto_suspend": auto_suspend,
        "revalidation_required": auto_suspend and bool(policy["require_formal_revalidation_after_suspension"]),
        "alert_persisted": bool(previous_alert_active),
        "invalid_data_detected": False,
        "min_samples": eff_min,
        "lifecycle_transition": lifecycle_transition,
        "drift_detected": drift,
        "sample_size": len(pnls),
        "observed": {
            "win_rate": round(obs_wr, 4),
            "avg_net_pnl": round(obs_avg_pnl, 4),
            "avg_slippage_pts": round(obs_avg_slip, 4),
        },
        "baseline": {
            "expected_win_rate": exp_wr,
            "expected_avg_pnl": exp_pnl,
            "expected_slippage_pts": exp_slip,
        },
        "z_scores": {
            "win_rate_z": round(wr_z, 4),
            "expectancy_z": round(pnl_z, 4),
        },
        "sequential_decay": sequential,
        "alerts": alerts,
        "recommendation": "SUSPENDER_E_REVALIDAR" if auto_suspend else ("PAUSAR_E_REVISAR" if drift else "MANTER_OBSERVACAO"),
        **policy_meta,
        "decision": "AGUARDAR",
        "orders_enabled": False,
    }


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(math.ceil(q * len(sorted_vals))) - 1))
    return float(sorted_vals[idx])


def evaluate_paper_vs_theoretical(
    theoretical_trades: list[dict[str, Any]],
    simulated_trades: list[dict[str, Any]],
    *,
    min_fill_rate: float = 0.85,
    max_p95_latency_ms: float = 500.0,
    max_slippage_ratio: float = 1.50,
    min_pnl_adherence: float = 0.75,
    min_sample: int = 10,
) -> dict[str, Any]:
    """Estágio 4 (Manifesto): confronto contínuo teórico vs. simulado em tempo real/replay.

    Monitora:
    - slippage observado vs. previsto;
    - taxa de preenchimento (fill rate);
    - latência real (média, p50, p95, máxima);
    - aderência do PnL líquido simulado vs. teórico;
    - edge decay sequencial (Page-Hinkley / CUSUM).
    """
    if not isinstance(theoretical_trades, list) or not isinstance(simulated_trades, list):
        raise ValueError("theoretical_trades e simulated_trades devem ser listas")

    n_theo = len(theoretical_trades)
    n_sim = len(simulated_trades)
    if n_theo < min_sample or n_sim == 0:
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "fidelity_ok": False,
            "decision": "AGUARDAR",
            "entry_permitted": False,
            "theoretical_count": n_theo,
            "simulated_count": n_sim,
            "fill_rate": round(n_sim / n_theo, 4) if n_theo > 0 else 0.0,
            "alerts": [f"Amostra insuficiente para confronto teórico vs. simulado ({n_theo} < {min_sample})"],
            "orders_enabled": False,
            "fail_closed": True,
        }

    fill_rate = n_sim / n_theo
    theo_pnls = [float(t.get("net_pnl", 0.0)) for t in theoretical_trades if math.isfinite(float(t.get("net_pnl", 0.0)))]
    sim_pnls = [float(t.get("net_pnl", 0.0)) for t in simulated_trades if math.isfinite(float(t.get("net_pnl", 0.0)))]
    theo_slips = [float(t["slippage_pts"]) for t in theoretical_trades if "slippage_pts" in t and math.isfinite(float(t["slippage_pts"]))]
    sim_slips = [float(t["slippage_pts"]) for t in simulated_trades if "slippage_pts" in t and math.isfinite(float(t["slippage_pts"]))]
    latencies = sorted(
        float(t["latency_ms"]) for t in simulated_trades if "latency_ms" in t and math.isfinite(float(t["latency_ms"])) and float(t["latency_ms"]) >= 0
    )

    exp_slip = statistics.fmean(theo_slips) if theo_slips else 0.0
    obs_slip = statistics.fmean(sim_slips) if sim_slips else 0.0
    slip_ratio = (obs_slip / exp_slip) if exp_slip > 1e-9 else (1.0 if obs_slip <= 1e-9 else float("inf"))

    lat_mean = statistics.fmean(latencies) if latencies else 0.0
    lat_p50 = _percentile(latencies, 0.50) if latencies else 0.0
    lat_p95 = _percentile(latencies, 0.95) if latencies else 0.0
    lat_max = max(latencies) if latencies else 0.0

    theo_net = sum(theo_pnls)
    sim_net = sum(sim_pnls)
    tracking_gap = sim_net - theo_net
    adherence = (sim_net / theo_net) if theo_net > 1e-9 else (1.0 if sim_net >= theo_net else 0.0)

    exp_avg_pnl = statistics.fmean(theo_pnls) if theo_pnls else 0.0
    seq_decay = detect_sequential_edge_decay(sim_pnls, expected_avg_pnl=exp_avg_pnl, min_observations=min(10, len(sim_pnls)))

    alerts: list[str] = []
    if fill_rate < min_fill_rate:
        alerts.append(f"Taxa de preenchimento baixa ({fill_rate * 100:.1f}% < {min_fill_rate * 100:.1f}%)")
    if latencies and lat_p95 > max_p95_latency_ms:
        alerts.append(f"Latência real p95 acima do limite ({lat_p95:.1f} ms > {max_p95_latency_ms:.1f} ms)")
    if sim_slips and exp_slip > 0 and slip_ratio > max_slippage_ratio:
        alerts.append(f"Slippage observado excede o previsto ({obs_slip:.2f} vs {exp_slip:.2f} pts, {slip_ratio:.2f}x)")
    if theo_net > 0 and adherence < min_pnl_adherence:
        alerts.append(f"Aderência do PnL líquido insuficiente ({adherence * 100:.1f}% < {min_pnl_adherence * 100:.1f}%)")
    elif sim_net < theo_net and theo_net <= 0:
        alerts.append(f"PnL líquido simulado piorou frente ao teórico (gap R$ {tracking_gap:.2f})")
    if seq_decay["decay_detected"]:
        alerts.extend(seq_decay["alerts"])

    fidelity_ok = len(alerts) == 0
    return {
        "status": "FIDELITY_OK" if fidelity_ok else "FIDELITY_ALERT",
        "fidelity_ok": fidelity_ok,
        "decision": "AGUARDAR",
        "entry_permitted": False,
        "theoretical_count": n_theo,
        "simulated_count": n_sim,
        "fill_rate": round(fill_rate, 4),
        "slippage": {
            "expected_mean_pts": round(exp_slip, 4),
            "observed_mean_pts": round(obs_slip, 4),
            "ratio": round(slip_ratio, 4) if math.isfinite(slip_ratio) else None,
        },
        "latency_ms": {
            "mean": round(lat_mean, 2),
            "p50": round(lat_p50, 2),
            "p95": round(lat_p95, 2),
            "max": round(lat_max, 2),
        },
        "pnl_adherence": {
            "theoretical_net_pnl_brl": round(theo_net, 4),
            "simulated_net_pnl_brl": round(sim_net, 4),
            "tracking_gap_brl": round(tracking_gap, 4),
            "adherence_ratio": round(adherence, 4),
        },
        "sequential_decay": seq_decay,
        "alerts": alerts,
        "orders_enabled": False,
        "fail_closed": True,
    }