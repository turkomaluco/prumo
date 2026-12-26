"""Validação estatística rigorosa portada diretamente para o Prumo (zero dependências alpha).

Implementa:
- Sharpe Ratio, Assimetria (skew) e Curtose (kurtosis)
- PSR (Probabilistic Sharpe Ratio) — Bailey & López de Prado (2012)
- DSR (Deflated Sharpe Ratio) — ajuste para múltiplos testes (n_trials)
- MinTRL (Minimum Track Record Length) — número mínimo de observações exigidas
- CPCV (Combinatorial Purged Cross-Validation) com purge e embargo
- PBO (Probability of Backtest Overfitting via CSCV) — Bailey et al. (2015)
"""
from __future__ import annotations

import itertools
import math
import random
import statistics
from pathlib import Path
from typing import Any

from . import holdout_guard
from .policy_loader import load_validation_thresholds


def _load_stat_policy() -> dict[str, Any]:
    """Lê os limiares congelados v3.1 em runtime de `governance/policies/validation_thresholds.yaml`."""
    return load_validation_thresholds()["statistical_validation"]


# Espelhos de referência inicializados diretamente a partir do YAML em runtime
_INITIAL_STAT_POLICY = _load_stat_policy()
V31_DSR_MIN = float(_INITIAL_STAT_POLICY["dsr_min"])
V31_PBO_MAX = float(_INITIAL_STAT_POLICY["pbo_max"])
V31_MINTRL_MULTIPLIER = float(_INITIAL_STAT_POLICY["mintrl_oos_multiplier"])
V31_CPCV_POSITIVE_MIN = float(_INITIAL_STAT_POLICY["cpcv_positive_path_rate_min"])
V31_EMBARGO_PCT_MIN = float(_INITIAL_STAT_POLICY["cpcv_embargo_pct_min"])
V31_COST_STRESS_PCT = float(_INITIAL_STAT_POLICY["cost_and_slippage_stress_pct"])
V31_MAX_TOP5_SHARE = float(_INITIAL_STAT_POLICY["max_top5_trades_pnl_pct"]) / 100.0


def block_bootstrap_expectancy_ci95(
    values: list[float],
    *,
    block_size: int = 5,
    n_iterations: int = 1000,
    seed: int = 42,
) -> dict[str, Any]:
    """Intervalo de confiança 95% determinístico via block bootstrap (Manifesto v3.1 Seção 8)."""
    clean = [float(x) for x in values if math.isfinite(float(x))]
    n = len(clean)
    if n < 5:
        return {
            "mean": round(sum(clean) / n, 6) if n else 0.0,
            "ci95_low": None,
            "ci95_high": None,
            "p_value_le_zero": 1.0,
            "positive_ci95": False,
            "n": n,
            "seed": seed,
        }
    rng = random.Random(seed)
    b = max(1, min(n, int(block_size)))
    means: list[float] = []
    le_zero = 0
    for _ in range(max(100, int(n_iterations))):
        sample_sum = 0.0
        drawn = 0
        while drawn < n:
            start = rng.randrange(0, n)
            for k in range(b):
                if drawn >= n:
                    break
                sample_sum += clean[(start + k) % n]
                drawn += 1
        m = sample_sum / n
        means.append(m)
        if m <= 0.0:
            le_zero += 1
    means.sort()
    lo = means[int(0.025 * (len(means) - 1))]
    hi = means[int(0.975 * (len(means) - 1))]
    obs_mean = sum(clean) / n
    p_val = (le_zero + 1) / (len(means) + 1)
    return {
        "mean": round(obs_mean, 6),
        "ci95_low": round(lo, 6),
        "ci95_high": round(hi, 6),
        "p_value_le_zero": round(p_val, 4),
        "positive_ci95": lo > 0.0 and obs_mean > 0.0,
        "n": n,
        "seed": seed,
    }


def evaluate_block_permutation_test(
    returns: list[float],
    *,
    block_size: int = 5,
    n_permutations: int = 300,
    seed: int = 42,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Teste de permutação por blocos temporais (seed=42).

    Preserva a estrutura temporal local e o agrupamento de volatilidade (volatility clustering)
    ao embaralhar blocos contíguos de tamanho `block_size` com inversão aleatória de sinal por bloco,
    destruindo a direção preditiva sob H0 sem quebrar a estrutura de caudas/volatilidade.
    """
    clean = [float(x) for x in returns if math.isfinite(float(x))]
    n = len(clean)
    if n < 5:
        return {
            "method": "temporal_block_permutation",
            "block_size": max(1, int(block_size)),
            "observed_mean": round(sum(clean) / n, 6) if n else 0.0,
            "observed_sharpe": 0.0,
            "p_value": 1.0,
            "null_mean_sharpe": 0.0,
            "null_p95_sharpe": 0.0,
            "n_permutations": 0,
            "passed": False,
            "seed": seed,
            "orders_enabled": False,
        }

    b = max(1, min(n // 2, int(block_size)))
    blocks = [clean[i : i + b] for i in range(0, n, b)]
    obs_m = return_moments(clean)
    obs_sr = float(obs_m["sharpe"])
    rng = random.Random(seed)
    null_srs: list[float] = []
    ge_count = 0
    iters = max(50, int(n_permutations))

    for _ in range(iters):
        order = list(range(len(blocks)))
        rng.shuffle(order)
        perm: list[float] = []
        for idx in order:
            sign = 1.0 if rng.random() >= 0.5 else -1.0
            perm.extend(v * sign for v in blocks[idx])
        sr_p = float(return_moments(perm)["sharpe"])
        null_srs.append(sr_p)
        if sr_p >= obs_sr:
            ge_count += 1

    null_srs.sort()
    p_value = (ge_count + 1) / (iters + 1)
    p95 = null_srs[min(iters - 1, int(math.floor(0.95 * (iters - 1))))]
    return {
        "method": "temporal_block_permutation",
        "block_size": b,
        "n_blocks": len(blocks),
        "observed_mean": round(float(obs_m["mean"]), 6),
        "observed_sharpe": round(obs_sr, 6),
        "p_value": round(p_value, 4),
        "null_mean_sharpe": round(statistics.fmean(null_srs), 6),
        "null_p95_sharpe": round(p95, 6),
        "n_permutations": iters,
        "passed": bool(obs_sr > 0.0 and p_value < float(alpha)),
        "seed": seed,
        "orders_enabled": False,
    }


def evaluate_permutation_test(
    returns: list[float],
    *,
    n_permutations: int = 300,
    seed: int = 42,
    alpha: float = 0.05,
    block_size: int = 5,
) -> dict[str, Any]:
    """Alias canônico para o teste de permutação por blocos temporais (seed=42)."""
    return evaluate_block_permutation_test(
        returns,
        block_size=block_size,
        n_permutations=n_permutations,
        seed=seed,
        alpha=alpha,
    )

_SQRT2 = math.sqrt(2.0)
_EULER_GAMMA = 0.5772156649015329


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / _SQRT2))


def _norm_ppf(p: float) -> float:
    """Inversa da CDF normal padrão (aproximação de Acklam, erro < 1.15e-9)."""
    if not (0.0 < p < 1.0):
        raise ValueError("p deve estar estritamente entre 0 e 1")
    a = (-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
         1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00)
    b = (-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
         6.680131188771972e01, -1.328068155288572e01)
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
         -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00)
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00, 3.754408661907416e00)
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (((((a[0]*r + a[1])*r + a[2])*r + a[3])*r + a[4])*r + a[5])*q / (((((b[0]*r + b[1])*r + b[2])*r + b[3])*r + b[4])*r + 1.0)
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)


def return_moments(returns: list[float]) -> dict[str, float]:
    n = len(returns)
    if n < 3:
        raise ValueError("São necessárias pelo menos 3 observações de retorno")
    clean = [float(r) for r in returns]
    if any(not math.isfinite(r) for r in clean):
        raise ValueError("Retornos contêm NaN ou infinito")
    mean = statistics.fmean(clean)
    diffs = [r - mean for r in clean]
    var = sum(d * d for d in diffs) / (n - 1)
    std = math.sqrt(var)
    if std <= 1e-12:
        return {
            "n": n,
            "mean": mean,
            "std": 0.0,
            "sharpe": 0.0,
            "skew": 0.0,
            "kurtosis": 3.0,
        }
    m3 = sum(d ** 3 for d in diffs) / n
    m4 = sum(d ** 4 for d in diffs) / n
    pop_std = math.sqrt(sum(d * d for d in diffs) / n)
    skew = m3 / (pop_std ** 3) if pop_std > 0 else 0.0
    kurt = m4 / (pop_std ** 4) if pop_std > 0 else 3.0
    return {"n": n, "mean": mean, "std": std, "sharpe": mean / std, "skew": skew, "kurtosis": kurt}


def probabilistic_sharpe_ratio(returns: list[float], benchmark_sr: float = 0.0) -> dict[str, float]:
    """PSR: probabilidade de o Sharpe verdadeiro exceder benchmark_sr."""
    m = return_moments(returns)
    n, sr, skew, kurt = m["n"], m["sharpe"], m["skew"], m["kurtosis"]
    denom_inner = 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * (sr * sr)
    if denom_inner <= 1e-12:
        denom_inner = 1e-12
    sigma_sr = math.sqrt(denom_inner / max(1.0, n - 1.0))
    z = (sr - benchmark_sr) / sigma_sr
    return {
        "n": int(n),
        "sharpe": round(sr, 6),
        "benchmark_sr": round(benchmark_sr, 6),
        "skew": round(skew, 6),
        "kurtosis": round(kurt, 6),
        "z_score": round(z, 6),
        "psr": round(_norm_cdf(z), 6),
    }


def expected_max_sharpe(n_trials: int, sr_std: float = 1.0) -> float:
    """Sharpe máximo esperado sob H0 ao testar n_trials estratégias independentes."""
    if n_trials <= 1:
        return 0.0
    z1 = _norm_ppf(1.0 - 1.0 / n_trials)
    z2 = _norm_ppf(1.0 - 1.0 / (n_trials * math.e))
    return sr_std * ((1.0 - _EULER_GAMMA) * z1 + _EULER_GAMMA * z2)


DSR_SEMANTIC_NOTE = (
    "DSR >= 0.95 é um filtro de significância estatística ajustado para múltiplos testes "
    "(avalia se o Sharpe observado excede o ruído esperado sob H0), NÃO uma probabilidade direta de lucro futuro."
)
DSR_CONSERVATIVE_FALLBACK_STD = 0.50
DSR_MIN_HISTORY_FOR_EMPIRICAL_STD = 5


def deflated_sharpe_ratio(
    returns: list[float],
    n_trials: int = 1,
    trial_sr_std: float | None = None,
    trial_sharpes_history: list[float] | None = None,
) -> dict[str, Any]:
    """DSR: PSR ajustado pelo histórico cumulativo de trials e dispersão empírica (com fallback conservador)."""
    if n_trials < 1:
        raise ValueError("n_trials deve ser >= 1")

    clean_hist = [
        float(s)
        for s in (trial_sharpes_history or [])
        if isinstance(s, (int, float)) and not isinstance(s, bool) and math.isfinite(float(s))
    ]
    eff_trials = max(int(n_trials), len(clean_hist))

    if trial_sr_std is not None:
        eff_std = max(0.0, float(trial_sr_std))
        dispersion_source = "explicit_parameter"
    elif len(clean_hist) >= DSR_MIN_HISTORY_FOR_EMPIRICAL_STD:
        emp_std = statistics.stdev(clean_hist)
        eff_std = max(emp_std, 1e-6)
        dispersion_source = "cumulative_trial_history"
    elif len(clean_hist) >= 2:
        # Histórico pequeno (< 5 trials): aplica piso conservador explícito para não subestimar múltiplos testes
        emp_std = statistics.stdev(clean_hist)
        eff_std = max(emp_std, DSR_CONSERVATIVE_FALLBACK_STD)
        dispersion_source = "conservative_fallback_small_history"
    else:
        eff_std = DSR_CONSERVATIVE_FALLBACK_STD
        dispersion_source = "conservative_fallback_default"

    sr0 = expected_max_sharpe(eff_trials, sr_std=eff_std)
    res = probabilistic_sharpe_ratio(returns, benchmark_sr=sr0)
    return {
        **res,
        "n_trials": int(eff_trials),
        "trial_history_count": len(clean_hist),
        "trial_sr_std_used": round(eff_std, 6),
        "dispersion_source": dispersion_source,
        "expected_max_sr": round(sr0, 6),
        "dsr": res["psr"],
        "interpretation_note": DSR_SEMANTIC_NOTE,
    }


def minimum_track_record_length(
    returns: list[float],
    benchmark_sr: float = 0.0,
    confidence: float = 0.95,
    oos_multiplier: float | None = None,
) -> dict[str, Any]:
    """MinTRL v3.1: exige Amostra OOS >= 1,2 x MinTRL (lido em runtime do YAML v3.1)."""
    policy_mult = float(_load_stat_policy()["mintrl_oos_multiplier"])
    eff_multiplier = max(policy_mult, float(oos_multiplier)) if oos_multiplier is not None else policy_mult
    m = return_moments(returns)
    sr, skew, kurt = m["sharpe"], m["skew"], m["kurtosis"]
    if sr <= benchmark_sr:
        return {
            "min_trl": None,
            "required_oos_v31": None,
            "oos_multiplier": eff_multiplier,
            "observed_n": int(m["n"]),
            "sufficient": False,
            "confidence": confidence,
        }
    z_alpha = _norm_ppf(confidence)
    factor = max(1e-12, 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * (sr * sr))
    min_n = 1.0 + factor * ((z_alpha / (sr - benchmark_sr)) ** 2)
    min_n_ceil = int(math.ceil(min_n))
    required_v31 = int(math.ceil(min_n_ceil * max(1.0, eff_multiplier)))
    return {
        "min_trl": min_n_ceil,
        "required_oos_v31": required_v31,
        "oos_multiplier": eff_multiplier,
        "observed_n": int(m["n"]),
        "sufficient": int(m["n"]) >= required_v31,
        "confidence": confidence,
    }


def cpcv_splits(
    n_samples: int,
    n_groups: int = 6,
    n_test_groups: int = 2,
    purge: int = 1,
    embargo: int = 1,
) -> list[dict[str, list[int]]]:
    """Gera partições Combinatorial Purged Cross-Validation (CPCV) sem vazamento temporal."""
    if n_groups < 2 or not (1 <= n_test_groups < n_groups):
        raise ValueError("Parâmetros n_groups / n_test_groups inválidos")
    if n_samples < n_groups:
        raise ValueError("n_samples deve ser >= n_groups")
    if purge < 0 or embargo < 0:
        raise ValueError("purge e embargo devem ser >= 0")

    base, rem = divmod(n_samples, n_groups)
    groups: list[tuple[int, int]] = []
    pos = 0
    for g in range(n_groups):
        size = base + (1 if g < rem else 0)
        groups.append((pos, pos + size))
        pos += size

    splits: list[dict[str, list[int]]] = []
    for test_combo in itertools.combinations(range(n_groups), n_test_groups):
        test_set: set[int] = set()
        excluded: set[int] = set()
        for g in test_combo:
            start, end = groups[g]
            test_set.update(range(start, end))
            # Purge antes do início do bloco de teste e embargo depois do fim
            excluded.update(range(max(0, start - purge), min(n_samples, end + embargo)))
        train_idx = [i for i in range(n_samples) if i not in excluded]
        test_idx = sorted(test_set)
        splits.append({"train": train_idx, "test": test_idx, "test_groups": list(test_combo)})
    return splits


def evaluate_cpcv(
    returns: list[float],
    n_groups: int = 6,
    n_test_groups: int = 2,
    purge: int = 1,
    embargo: int = 1,
    returns_matrix: list[list[float]] | None = None,
) -> dict[str, Any]:
    """Avalia estabilidade fora da amostra em todos os caminhos combinatórios CPCV usando `train_idx` em cada split.

    - Quando `returns_matrix` (T x M candidatos) é fornecida com o mesmo comprimento T, cada split
      seleciona o melhor candidato estritamente nos índices de treino expurgados (`train_idx`) e avalia
      esse candidato selecionado nos índices fora da amostra (`test_idx`), sem vazamento.
    - Quando apenas `returns` (1D) é fornecida, o ajuste in-sample em `train_idx` verifica se o modelo
      passa no filtro de deriva positiva em treino (`train_sr > 0`); se reprovar no treino do split,
      permanece fora (`AGUARDAR`, retorno OOS = 0.0 naquele split) em vez de olhar o teste diretamente.
    """
    n = len(returns)
    splits = cpcv_splits(n, n_groups=n_groups, n_test_groups=n_test_groups, purge=purge, embargo=embargo)
    use_matrix = (
        returns_matrix is not None
        and len(returns_matrix) == n
        and n > 0
        and len(returns_matrix[0]) >= 2
        and all(len(row) == len(returns_matrix[0]) for row in returns_matrix)
    )

    is_sharpes: list[float] = []
    path_sharpes: list[float] = []
    selected_candidates: list[int] = []
    positive_paths = 0
    inactive_paths = 0

    for sp in splits:
        tr_idx = sp["train"]
        te_idx = sp["test"]
        if len(tr_idx) < 3 or len(te_idx) < 3:
            continue
        # Sanidade anti-vazamento: interseção treino/teste sempre vazia
        assert set(tr_idx).isdisjoint(te_idx), "Vazamento detectado entre train_idx e test_idx no CPCV"

        if use_matrix:
            assert returns_matrix is not None
            n_models = len(returns_matrix[0])
            train_scores = [
                return_moments([returns_matrix[i][m] for i in tr_idx])["sharpe"]
                for m in range(n_models)
            ]
            best_m = max(range(n_models), key=lambda m: train_scores[m])
            is_sr = float(train_scores[best_m])
            selected_candidates.append(best_m)
            if is_sr > 0.0:
                oos_sr = float(return_moments([returns_matrix[i][best_m] for i in te_idx])["sharpe"])
            else:
                oos_sr = 0.0
                inactive_paths += 1
        else:
            is_sr = float(return_moments([returns[i] for i in tr_idx])["sharpe"])
            if is_sr > 0.0:
                oos_sr = float(return_moments([returns[i] for i in te_idx])["sharpe"])
            else:
                oos_sr = 0.0
                inactive_paths += 1

        is_sharpes.append(is_sr)
        path_sharpes.append(oos_sr)
        if oos_sr > 0.0:
            positive_paths += 1

    if not path_sharpes:
        raise ValueError("Amostra insuficiente para avaliar caminhos CPCV")

    mean_is = statistics.fmean(is_sharpes)
    mean_oos = statistics.fmean(path_sharpes)
    return {
        "n_paths": len(path_sharpes),
        "train_selection_mode": "matrix_best_in_sample" if use_matrix else "single_series_in_sample_gate",
        "train_used_per_split": True,
        "purge": int(purge),
        "embargo": int(embargo),
        "inactive_train_paths": inactive_paths,
        "mean_is_sharpe": round(mean_is, 6),
        "mean_oos_sharpe": round(mean_oos, 6),
        "median_oos_sharpe": round(statistics.median(path_sharpes), 6),
        "min_oos_sharpe": round(min(path_sharpes), 6),
        "oos_to_is_retention": round(mean_oos / mean_is, 4) if abs(mean_is) > 1e-9 else None,
        "positive_path_rate": round(positive_paths / len(path_sharpes), 4),
        **({"selected_candidates": selected_candidates} if use_matrix else {}),
    }


def probability_of_backtest_overfitting(
    returns_matrix: list[list[float]],
    n_subperiods: int = 8,
) -> dict[str, Any]:
    """PBO via CSCV (Combinatorially Symmetric Cross-Validation).

    returns_matrix: matriz T x M (T observações no tempo, M estratégias/configurações candidatas).
    n_subperiods (S): número par de subperíodos (ex.: 6, 8 ou 10).
    Retorna PBO = P(logit <= 0), onde logit = ln(w / (1 - w)) e w é o posto relativo OOS
    da estratégia vencedora IS.
    """
    if n_subperiods < 4 or n_subperiods % 2 != 0:
        raise ValueError("n_subperiods deve ser inteiro par >= 4")
    if not returns_matrix or len(returns_matrix) < n_subperiods:
        raise ValueError("Matriz insuficiente para n_subperiods")
    n_models = len(returns_matrix[0])
    if n_models < 2:
        raise ValueError("PBO exige pelo menos 2 estratégias/configurações candidatas")
    if any(len(row) != n_models for row in returns_matrix):
        raise ValueError("Todas as linhas da matriz devem ter o mesmo número de estratégias")

    t_len = len(returns_matrix)
    base, rem = divmod(t_len, n_subperiods)
    blocks: list[list[list[float]]] = []
    pos = 0
    for s in range(n_subperiods):
        size = base + (1 if s < rem else 0)
        blocks.append(returns_matrix[pos : pos + size])
        pos += size

    def _col_sharpe(rows: list[list[float]], col: int) -> float:
        vals = [r[col] for r in rows]
        if len(vals) < 2:
            return 0.0
        mean = statistics.fmean(vals)
        var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)
        std = math.sqrt(var)
        return mean / std if std > 1e-12 else 0.0

    half = n_subperiods // 2
    logits: list[float] = []
    under_median = 0
    all_idx = set(range(n_subperiods))

    for is_combo in itertools.combinations(range(n_subperiods), half):
        oos_combo = sorted(all_idx - set(is_combo))
        is_rows = [row for idx in is_combo for row in blocks[idx]]
        oos_rows = [row for idx in oos_combo for row in blocks[idx]]

        is_scores = [_col_sharpe(is_rows, m) for m in range(n_models)]
        oos_scores = [_col_sharpe(oos_rows, m) for m in range(n_models)]

        best_is = max(range(n_models), key=lambda m: is_scores[m])
        best_oos_val = oos_scores[best_is]
        # Rank relativo de best_is no OOS: (rank_1_based) / (M + 1) para evitar 0 ou 1 no logit
        rank = 1 + sum(1 for v in oos_scores if v < best_oos_val)
        w = rank / (n_models + 1.0)
        logit = math.log(w / (1.0 - w))
        logits.append(logit)
        if logit <= 0.0:
            under_median += 1

    pbo = under_median / len(logits)
    return {
        "pbo": round(pbo, 4),
        "combinations_evaluated": len(logits),
        "n_models": n_models,
        "n_subperiods": n_subperiods,
        "mean_logit": round(statistics.fmean(logits), 4),
        "overfitting_risk": "ALTO" if pbo >= 0.5 else ("MODERADO" if pbo >= 0.25 else "BAIXO"),
    }


def evaluate_profit_concentration(
    returns: list[float],
    *,
    top_k: int = 5,
    max_top_share: float | None = None,
) -> dict[str, Any]:
    """Estágio 2 (Manifesto v3.1): top-5 trades não podem concentrar mais de 50% do lucro líquido total.

    Remove explicitamente os top-k maiores retornos positivos (padrão v3.1: `top_k = 5`)
    e exige que o resultado líquido restante continue positivo e que a parcela concentrada
    não ultrapasse o teto congelado do YAML (`<= 50%`).
    """
    policy_max_share = float(_load_stat_policy()["max_top5_trades_pnl_pct"]) / 100.0
    eff_max_share = min(policy_max_share, float(max_top_share)) if max_top_share is not None else policy_max_share
    vals = [float(r) for r in returns if math.isfinite(float(r))]
    n = len(vals)
    if n < 3:
        return {
            "passed": False,
            "reason": "insufficient_sample",
            "n_trades": n,
            "k_removed": 0,
            "total_net": round(sum(vals), 6),
            "top_k_sum": 0.0,
            "top_k_share_of_net": None,
            "net_without_top_k": round(sum(vals), 6),
            "max_top_share": eff_max_share,
            "orders_enabled": False,
        }

    total_net = sum(vals)
    k = max(1, min(int(top_k), n - 1))
    positives_desc = sorted((v for v in vals if v > 0.0), reverse=True)
    removed = positives_desc[:k]
    top_k_sum = sum(removed)
    net_without = total_net - top_k_sum

    if total_net <= 0.0:
        return {
            "passed": False,
            "reason": "non_positive_total_net",
            "n_trades": n,
            "k_removed": len(removed),
            "total_net": round(total_net, 6),
            "top_k_sum": round(top_k_sum, 6),
            "top_k_share_of_net": None,
            "net_without_top_k": round(net_without, 6),
            "max_top_share": eff_max_share,
            "orders_enabled": False,
        }

    top_share = top_k_sum / total_net
    passed = (net_without > 0.0) and (top_share <= eff_max_share)
    reason = "ok" if passed else ("net_collapses_without_top_k" if net_without <= 0.0 else "excessive_top_k_share")
    return {
        "passed": passed,
        "reason": reason,
        "n_trades": n,
        "k_removed": len(removed),
        "total_net": round(total_net, 6),
        "top_k_sum": round(top_k_sum, 6),
        "top_k_share_of_net": round(top_share, 4),
        "net_without_top_k": round(net_without, 6),
        "max_top_share": eff_max_share,
        "orders_enabled": False,
    }


def evaluate_parametric_stability(
    neighbor_net_pnls: list[float],
    *,
    min_positive_ratio: float = 0.60,
    max_cv: float = 1.50,
) -> dict[str, Any]:
    """Estágio 2 (Manifesto): verifica que pequenas perturbações nos parâmetros não colapsam o resultado líquido."""
    vals = [float(v) for v in neighbor_net_pnls if math.isfinite(float(v))]
    n = len(vals)
    if n < 3:
        return {
            "passed": False,
            "reason": "insufficient_perturbation_points",
            "n_points": n,
            "positive_ratio": 0.0,
            "mean_net": 0.0,
            "median_net": 0.0,
            "min_net": 0.0,
            "max_net": 0.0,
            "std_net": 0.0,
            "cv": None,
            "orders_enabled": False,
        }

    mean_v = statistics.fmean(vals)
    median_v = statistics.median(vals)
    min_v = min(vals)
    max_v = max(vals)
    std_v = math.sqrt(sum((v - mean_v) ** 2 for v in vals) / (n - 1))
    pos_ratio = sum(1 for v in vals if v > 0.0) / n
    cv = (std_v / mean_v) if mean_v > 1e-12 else None

    passed = (
        mean_v > 0.0
        and median_v > 0.0
        and pos_ratio >= min_positive_ratio
        and (cv is not None and cv <= max_cv)
    )
    if passed:
        reason = "ok"
    elif mean_v <= 0.0 or median_v <= 0.0:
        reason = "perturbation_net_collapse"
    elif pos_ratio < min_positive_ratio:
        reason = "low_positive_neighbor_ratio"
    else:
        reason = "excessive_parametric_dispersion"

    return {
        "passed": passed,
        "reason": reason,
        "n_points": n,
        "positive_ratio": round(pos_ratio, 4),
        "mean_net": round(mean_v, 6),
        "median_net": round(median_v, 6),
        "min_net": round(min_v, 6),
        "max_net": round(max_v, 6),
        "std_net": round(std_v, 6),
        "cv": round(cv, 4) if cv is not None else None,
        "orders_enabled": False,
    }


def full_validation_suite(
    returns: list[float],
    n_trials: int = 4,
    benchmark_sr: float = 0.0,
    returns_matrix: list[list[float]] | None = None,
    cpcv_groups: int = 6,
    cpcv_test_groups: int = 2,
    purge: int = 1,
    embargo: int = 1,
    trial_sr_std: float | None = None,
    trial_sharpes_history: list[float] | None = None,
    neighbor_net_pnls: list[float] | None = None,
    max_top_profit_share: float | None = None,
    max_horizon_bars: int = 1,
    cost_stress_25pct_profitable: bool | None = None,
    seed: int = 42,
    global_n_trials: int | None = None,
    family_iteration_budget: dict[str, Any] | None = None,
    train_end_date: str | None = None,
    eval_start_date: str | None = None,
    eval_end_date: str | None = None,
    bar_minutes: int = 1,
    observed_embargo_bars: int | None = None,
    observed_embargo_sessions: int | None = None,
    boundary_profile: str = "default",
    allow_sealed_holdout_once: bool = False,
    holdout_audit_reason: str | None = None,
    holdout_policy_path: Path | None = None,
    holdout_audit_log_path: Path | None = None,
) -> dict[str, Any]:
    """Executa suíte estatística fail-closed v3.1 lendo limiares em runtime de `validation_thresholds.yaml`.

    Qualquer omissão (`None`) de `returns_matrix` (PBO), `neighbor_net_pnls` (estabilidade 5%) ou
    `cost_stress_25pct_profitable` (+25% custos/slippage) reprova automaticamente (fail-closed).
    Consome N global acumulado (`global_n_trials`), histórico de Sharpes (`trial_sharpes_history`),
    teto de iterações por família (`family_iteration_budget`) e fronteiras congeladas de Holdout/Embargo.
    """
    policy_full = load_validation_thresholds()
    sv = policy_full["statistical_validation"]
    dsr_min = float(sv["dsr_min"])
    pbo_max = float(sv["pbo_max"])
    mintrl_mult = float(sv["mintrl_oos_multiplier"])
    cpcv_pos_min = float(sv["cpcv_positive_path_rate_min"])
    embargo_pct_min = float(sv["cpcv_embargo_pct_min"])
    cost_stress_pct = float(sv["cost_and_slippage_stress_pct"])
    top5_max_share = float(sv["max_top5_trades_pnl_pct"]) / 100.0
    eff_top5_share = min(top5_max_share, float(max_top_profit_share)) if max_top_profit_share is not None else top5_max_share

    eff_n_trials = max(int(n_trials), int(global_n_trials)) if global_n_trials is not None else int(n_trials)
    eff_purge = max(int(purge), max(1, int(max_horizon_bars)))
    eff_embargo = max(int(embargo), int(math.ceil(len(returns) * embargo_pct_min)))
    psr = probabilistic_sharpe_ratio(returns, benchmark_sr=benchmark_sr)
    expectancy_ci95 = block_bootstrap_expectancy_ci95(returns, block_size=5, n_iterations=1000, seed=seed)
    combined_history: list[float] = list(trial_sharpes_history or [])
    if (
        returns_matrix
        and len(returns_matrix) >= 3
        and len(returns_matrix[0]) >= 2
        and all(len(row) == len(returns_matrix[0]) for row in returns_matrix)
    ):
        n_cols = len(returns_matrix[0])
        col_srs = [return_moments([row[c] for row in returns_matrix])["sharpe"] for c in range(n_cols)]
        if not combined_history:
            combined_history = col_srs
        elif len(combined_history) < DSR_MIN_HISTORY_FOR_EMPIRICAL_STD:
            combined_history = combined_history + col_srs

    if trial_sr_std is not None:
        dsr = deflated_sharpe_ratio(
            returns,
            n_trials=eff_n_trials,
            trial_sr_std=trial_sr_std,
            trial_sharpes_history=combined_history,
        )
    elif combined_history and returns_matrix and not trial_sharpes_history:
        # Compatibilidade exata quando apenas returns_matrix é fornecida: usa dispersão empírica das colunas
        mean_sr = sum(combined_history) / len(combined_history)
        var_sr = sum((x - mean_sr) ** 2 for x in combined_history) / max(1, len(combined_history) - 1)
        dsr = deflated_sharpe_ratio(
            returns,
            n_trials=eff_n_trials,
            trial_sr_std=math.sqrt(max(0.0, var_sr)),
            trial_sharpes_history=combined_history,
        )
    else:
        dsr = deflated_sharpe_ratio(
            returns,
            n_trials=eff_n_trials,
            trial_sharpes_history=combined_history,
        )

    min_trl = minimum_track_record_length(returns, benchmark_sr=benchmark_sr, oos_multiplier=mintrl_mult)
    cpcv = evaluate_cpcv(
        returns,
        n_groups=cpcv_groups,
        n_test_groups=cpcv_test_groups,
        purge=eff_purge,
        embargo=eff_embargo,
        returns_matrix=returns_matrix,
    )
    pbo = probability_of_backtest_overfitting(returns_matrix) if returns_matrix else None
    block_permutation = evaluate_block_permutation_test(returns, block_size=5, n_permutations=200, seed=seed)
    concentration = evaluate_profit_concentration(returns, top_k=5, max_top_share=eff_top5_share)
    parametric_stability = (
        evaluate_parametric_stability(neighbor_net_pnls) if neighbor_net_pnls is not None else None
    )

    blockers: list[str] = []
    if len(returns) < 30:
        blockers.append(f"Amostra OOS insuficiente ({len(returns)} < 30)")
    if not expectancy_ci95["positive_ci95"]:
        blockers.append(
            f"Expectativa líquida OOS sem IC 95% inferior > 0 (mean={expectancy_ci95['mean']}, ci95_low={expectancy_ci95['ci95_low']})"
        )
    if dsr["dsr"] < dsr_min:
        blockers.append(f"DSR abaixo de {dsr_min:.2f} ({dsr['dsr']})")
    if not min_trl["sufficient"]:
        blockers.append(
            f"MinTRL v3.1 ({mintrl_mult:.1f}x) não atingido (observado={min_trl['observed_n']}, mínimo={min_trl['required_oos_v31']})"
        )
    if cpcv["positive_path_rate"] < cpcv_pos_min:
        blockers.append(f"Taxa de caminhos positivos no CPCV baixa ({cpcv['positive_path_rate']})")
    if pbo is None:
        blockers.append(f"Matriz de candidatos (T x M) ausente: PBO <= {pbo_max:.2f} não verificado (fail-closed)")
    elif pbo["pbo"] > pbo_max:
        blockers.append(f"PBO acima do limite v3.1 ({pbo['pbo']} > {pbo_max:.2f})")
    if cost_stress_25pct_profitable is None:
        blockers.append(f"Estresse v3.1 de +{cost_stress_pct:.0f}% em custos/slippage não informado (fail-closed)")
    elif cost_stress_25pct_profitable is False:
        blockers.append(f"Estratégia não sobrevive ao estresse v3.1 de +{cost_stress_pct:.0f}% em custos/slippage")
    if not concentration["passed"]:
        blockers.append(
            f"Concentração de lucro top-5 reprovada ({concentration['reason']}, share={concentration['top_k_share_of_net']})"
        )
    if parametric_stability is None:
        blockers.append("Perturbação paramétrica (5%) ausente: estabilidade não verificada (fail-closed)")
    elif not parametric_stability["passed"]:
        blockers.append(
            f"Instabilidade paramétrica sob perturbação ({parametric_stability['reason']}, pos_ratio={parametric_stability['positive_ratio']})"
        )

    if isinstance(family_iteration_budget, dict) and (
        family_iteration_budget.get("abandon_strategy_family") or family_iteration_budget.get("budget_exceeded")
    ):
        fam_msg = str(
            family_iteration_budget.get("blocker")
            or "Teto explícito de iterações por família de estratégia atingido — desistência em AGUARDAR."
        )
        blockers.append(fam_msg)

    boundary_check: dict[str, Any] | None = None
    if train_end_date and eval_start_date:
        boundary_check = holdout_guard.validate_train_holdout_embargo_boundary(
            train_end_date=train_end_date,
            eval_start_date=eval_start_date,
            eval_end_date=eval_end_date,
            max_horizon_bars=max_horizon_bars,
            bar_minutes=bar_minutes,
            observed_embargo_bars=observed_embargo_bars,
            observed_embargo_sessions=observed_embargo_sessions,
            boundary_profile=boundary_profile,
            allow_sealed_holdout_once=allow_sealed_holdout_once,
            holdout_audit_reason=holdout_audit_reason,
            policy_path=holdout_policy_path,
            audit_log_path=holdout_audit_log_path,
            fail_closed_raise=False,
        )
        if not boundary_check["valid"]:
            blockers.extend(boundary_check["blockers"])

    return {
        "approved": not blockers,
        "decision": "AGUARDAR",
        "blockers": blockers,
        "policy_sha256": policy_full["_sha256"],
        "dsr_interpretation_note": DSR_SEMANTIC_NOTE,
        "global_trial_context": {
            "n_trials_requested": int(n_trials),
            "global_n_trials_floor": int(global_n_trials) if global_n_trials is not None else None,
            "effective_n_trials": int(dsr["n_trials"]),
            "sharpe_history_count": int(dsr["trial_history_count"]),
            "dispersion_source": dsr["dispersion_source"],
        },
        "family_iteration_budget": family_iteration_budget,
        "holdout_embargo_boundary": boundary_check,
        "v31_thresholds": {
            "dsr_min": dsr_min,
            "pbo_max": pbo_max,
            "mintrl_multiplier": mintrl_mult,
            "cpcv_positive_min": cpcv_pos_min,
            "cost_stress_pct": cost_stress_pct,
            "max_top5_share": eff_top5_share,
        },
        "expectancy_ci95": expectancy_ci95,
        "block_permutation": block_permutation,
        "psr": psr,
        "dsr": dsr,
        "min_trl": min_trl,
        "cpcv": cpcv,
        "pbo": pbo,
        "profit_concentration": concentration,
        "parametric_stability": parametric_stability,
        "orders_enabled": False,
    }
