import random
from prumo_engine.validation import full_validation_suite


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
