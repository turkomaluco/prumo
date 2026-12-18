"""CLI do Experimento Pareado A/B Pré-Registrado — ATR Normalizado Causal (t-1) no WIN.

Executa exclusivamente sobre a partição de treino/CPCV limpa (`2026-08-07..2026-11-18`) de
`data/mt5_raw/win_m1_partitioned`, respeitando `governance/policies/holdout_policy.yaml`,
`PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False` e `WDO.costs_validated=False`.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import atr_normalized_ab  # noqa: E402

DEFAULT_PARQUET_SOURCE = REPO_ROOT / "data" / "mt5_raw" / "win_m1_partitioned"
DEFAULT_CAMPAIGN_DIR = REPO_ROOT / "data" / "research_campaigns" / "campaign_hyp_win_atrnorm_001_v1_seed42"
DEFAULT_REPORT_PATH = REPO_ROOT / "data" / "campaign_hyp_win_atrnorm_001_v1_seed42_report.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experimento pareado A/B pré-registrado — ATR normalizado causal (t-1) WIN")
    parser.add_argument("--parquet-source", type=Path, default=DEFAULT_PARQUET_SOURCE)
    parser.add_argument("--campaign-dir", type=Path, default=DEFAULT_CAMPAIGN_DIR)
    parser.add_argument("--report-path", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument("--broker", type=str, default="inter")
    args = parser.parse_args(argv)

    rep = atr_normalized_ab.run_atr_normalized_ab_experiment(
        parquet_source=args.parquet_source,
        campaign_dir=args.campaign_dir,
        campaigns_root=args.campaign_dir.parent,
        report_path=args.report_path,
        config_dir=REPO_ROOT / "config",
        broker_id=args.broker,
    )
    summary = {
        "status": rep["status"],
        "hypothesis_id": rep["hypothesis_id"],
        "decision": rep["decision"],
        "variant_b_replaces_a": rep["variant_b_replaces_a"],
        "replacement_verdict": rep["replacement_verdict"],
        "dataset_and_boundary": rep["dataset_and_boundary"],
        "lookahead_proof": rep["lookahead_proof"],
        "global_trial_ledger": rep["global_trial_ledger"],
        "cost_governance": rep["cost_governance"],
        "ab_comparison": rep["ab_comparison"],
        "variants_summary": {
            k: {
                "cumulative_n_trials": v["cumulative_n_trials"],
                "trades_1x": v["stress_1x_2x_3x"]["scenarios"]["1x"]["trades_count"],
                "win_rate_1x": v["stress_1x_2x_3x"]["scenarios"]["1x"]["win_rate"],
                "net_1x_brl": v["stress_1x_2x_3x"]["scenarios"]["1x"]["net_pnl_brl"],
                "net_1_25x_brl": v["stress_1x_2x_3x"]["scenarios"]["1.25x_v31"]["net_pnl_brl"],
                "net_2x_brl": v["stress_1x_2x_3x"]["scenarios"]["2x"]["net_pnl_brl"],
                "net_3x_brl": v["stress_1x_2x_3x"]["scenarios"]["3x"]["net_pnl_brl"],
                "dsr": v["validation_suite_v31"]["dsr"]["dsr"] if v["validation_suite_v31"] else None,
                "dsr_n_trials": v["validation_suite_v31"]["dsr"]["n_trials"] if v["validation_suite_v31"] else None,
                "dsr_history_count": v["validation_suite_v31"]["dsr"]["trial_history_count"] if v["validation_suite_v31"] else None,
                "cpcv_positive_rate": v["validation_suite_v31"]["cpcv"]["positive_path_rate"] if v["validation_suite_v31"] else None,
                "pbo": v["validation_suite_v31"]["pbo"]["pbo"] if (v["validation_suite_v31"] and v["validation_suite_v31"].get("pbo")) else None,
                "min_trl_required": v["validation_suite_v31"]["min_trl"]["required_oos_v31"] if v["validation_suite_v31"] else None,
                "min_trl_sufficient": v["validation_suite_v31"]["min_trl"]["sufficient"] if v["validation_suite_v31"] else False,
                "ci95_low": v["validation_suite_v31"]["expectancy_ci95"]["ci95_low"] if v["validation_suite_v31"] else None,
                "decay_detected": v["drift_monitor"]["decay_detected"],
                "verdict": v["trial_ledger_record"]["verdict"],
                "blockers_count": len(v["validation_suite_v31"]["blockers"]) if v["validation_suite_v31"] else None,
            }
            for k, v in rep["variants"].items()
        },
        "ram_rss_mb": rep["ram_rss_mb"],
        "report_path": str(args.report_path),
        "orders_enabled": False,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
