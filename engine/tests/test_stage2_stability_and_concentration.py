"""Testes do Estágio 2 do MANIFESTO PRUMO QUANT: Estabilidade Paramétrica e Concentração de Lucro."""
from __future__ import annotations

import random

from prumo_engine import validation


def test_profit_concentration_blocks_outlier_dependent_equity() -> None:
    # 58 pequenas perdas (-10) + 2 acertos gigantes (+600 cada) -> lucro líquido positivo (+620),
    # mas 100% dependente de 2 eventos isolados (sem os 2 maiores cai para -580)!
    outlier_returns = [-10.0] * 58 + [600.0, 600.0]
    res = validation.evaluate_profit_concentration(outlier_returns)
    assert res["passed"] is False
    assert res["net_without_top_k"] < 0.0
    assert res["orders_enabled"] is False

    # Mesmo na suíte completa, concentração de lucro bloqueia aprovação
    suite = validation.full_validation_suite(outlier_returns, n_trials=4)
    assert suite["approved"] is False
    assert suite["profit_concentration"]["passed"] is False
    assert any("Concentração de lucro" in b for b in suite["blockers"])


def test_profit_concentration_approves_distributed_positive_series() -> None:
    rng = random.Random(42)
    distributed = [0.004 + rng.gauss(0.0, 0.0015) for _ in range(60)]
    res = validation.evaluate_profit_concentration(distributed)
    assert res["passed"] is True
    assert res["top_k_share_of_net"] is not None and res["top_k_share_of_net"] < 0.25
    assert res["net_without_top_k"] > 0.0
    assert res["orders_enabled"] is False


def test_parametric_stability_blocks_fragile_peak_and_approves_plateau() -> None:
    fragile = validation.evaluate_parametric_stability([+500.0, -320.0, -240.0, -410.0, -110.0])
    assert fragile["passed"] is False
    assert fragile["reason"] == "perturbation_net_collapse"
    assert fragile["orders_enabled"] is False

    plateau = validation.evaluate_parametric_stability([+410.0, +385.0, +440.0, +395.0, +420.0])
    assert plateau["passed"] is True
    assert plateau["positive_ratio"] == 1.0
    assert plateau["orders_enabled"] is False

    # Integração com full_validation_suite: série estatisticamente forte, mas vizinhança colapsa -> BLOQUEADO
    rng = random.Random(42)
    strong = [0.004 + rng.gauss(0.0, 0.002) for _ in range(60)]
    suite_fragile = validation.full_validation_suite(
        strong,
        n_trials=4,
        neighbor_net_pnls=[+500.0, -250.0, -180.0, -300.0, +20.0],
    )
    assert suite_fragile["approved"] is False
    assert suite_fragile["parametric_stability"]["passed"] is False
    assert any("Instabilidade paramétrica" in b for b in suite_fragile["blockers"])
    assert suite_fragile["orders_enabled"] is False
