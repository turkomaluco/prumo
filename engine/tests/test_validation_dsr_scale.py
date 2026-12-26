import random
from prumo_engine.validation import (
    deflated_sharpe_ratio,
    full_validation_suite,
    minimum_track_record_length,
    return_moments,
)


def test_full_validation_suite_uses_empirical_trial_sr_std_from_matrix():
    rng = random.Random(42)
    n_obs = 600
    base = [rng.gauss(0.0012, 0.015) for _ in range(n_obs)]
    c1 = [r * 0.90 + rng.gauss(0.0, 0.001) for r in base]
    c2 = [r * 0.95 + rng.gauss(0.0, 0.001) for r in base]
    c3 = [r * 1.00 for r in base]
    c4 = [r * 0.85 + rng.gauss(0.0, 0.001) for r in base]
    matrix = [[c1[i], c2[i], c3[i], c4[i]] for i in range(n_obs)]

    suite_with_mat = full_validation_suite(c3, n_trials=4, benchmark_sr=0.0, returns_matrix=matrix)
    suite_no_mat = full_validation_suite(c3, n_trials=4, benchmark_sr=0.0)

    assert suite_with_mat["dsr"]["expected_max_sr"] < 0.05
    assert suite_with_mat["dsr"]["dsr"] > suite_no_mat["dsr"]["dsr"]


def test_full_validation_suite_respects_explicit_trial_sr_std():
    rng = random.Random(42)
    rets = [rng.gauss(0.0015, 0.015) for _ in range(500)]
    suite_low = full_validation_suite(rets, n_trials=4, benchmark_sr=0.0, trial_sr_std=0.005)
    suite_high = full_validation_suite(rets, n_trials=4, benchmark_sr=0.0, trial_sr_std=0.5)

    assert suite_low["dsr"]["expected_max_sr"] < suite_high["dsr"]["expected_max_sr"]
    assert suite_low["dsr"]["dsr"] > suite_high["dsr"]["dsr"]


def test_return_moments_near_zero_std_returns_zero_sharpe_fail_closed():
    # Ruído numérico ~1e-16 abaixo do piso 1e-12 não pode inflar Sharpe/DSR/MinTRL
    near_zero = [1.0 + (1e-16 if i % 2 == 0 else 0.0) for i in range(40)]
    m = return_moments(near_zero)
    assert m["std"] == 0.0
    assert m["sharpe"] == 0.0
    assert m["skew"] == 0.0
    assert m["kurtosis"] == 3.0
    assert deflated_sharpe_ratio(near_zero, n_trials=4)["dsr"] < 0.95
    assert minimum_track_record_length(near_zero)["sufficient"] is False

    # Fold constante em AGUARDAR ([0.0, ...]) retorna sharpe=0.0 sem levantar exceção
    flat = [0.0] * 10
    mf = return_moments(flat)
    assert mf["std"] == 0.0
    assert mf["sharpe"] == 0.0

