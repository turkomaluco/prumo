"""CLI de Diagnóstico Unificado de Microestrutura e Liquidez Real do WIN (MT5 Rico-PRD)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "engine"))

from prumo_engine import mt5_win_diagnostic  # noqa: E402

REPORT_PATH = REPO_ROOT / "data" / "mt5_win_microstructure_diagnostic_seed42.json"


def main() -> int:
    res = mt5_win_diagnostic.run_mt5_win_diagnostic_pipeline(
        REPO_ROOT / "data" / "mt5_raw",
        config_dir=REPO_ROOT / "config",
    )
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "ohlcv_status": res["ohlcv_directory_status"],
        "ticks_dom_status": res["ticks_dom_directory_audit"]["status"],
        "ticks_dom_gate": res["ticks_dom_directory_audit"]["data_gate_decision"],
        "microstructure_research_sufficient": res["microstructure_research_sufficiency_win"]["sufficient_for_microstructure_research"],
        "microstructure_sufficiency_blockers": res["microstructure_research_sufficiency_win"]["blockers"],
        "wing27_incremental_ready": res["incremental_progress_wing27"]["ready_for_preregistration"],
        "wing27_remaining_sessions": res["incremental_progress_wing27"]["remaining_sessions_needed"],
        "wing27_recommended_cmd": res["incremental_progress_wing27"]["recommended_capture_command"],
        "wdo_status": res["wdo_status"],
        "hourly_buckets": len(res["win_m5_hourly_liquidity_profile"]),
        "bridge_winz26_decision": (res["microstructure_bridge_winz26"] or {}).get("decision"),
        "ram_rss_mb": res["ram_rss_mb"],
        "decision": res["decision"],
        "orders_enabled": res["orders_enabled"],
        "report_path": str(REPORT_PATH),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
