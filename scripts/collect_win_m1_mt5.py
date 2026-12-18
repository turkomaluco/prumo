"""CLI Somente-Leitura — Coleta e Auditoria M1 (TIMEFRAME_M1) do WIN via MetaTrader 5.

Uso recomendado (coleta ao vivo somente leitura no terminal MT5 via `.venv-mt5` ou auditoria via `engine/.venv`):
  .venv-mt5\\Scripts\\python.exe scripts\\collect_win_m1_mt5.py --symbol WIN$N --start 2026-03-20 --end 2026-12-15
  engine\\.venv\\Scripts\\python.exe scripts\\collect_win_m1_mt5.py --audit-only --output data\\raw\\win_m1_mt5.parquet

Regras invioláveis (MANIFESTO_PRUMO_QUANT.md v3.1):
- 100% SOMENTE LEITURA de dados de mercado (zero funções de envio ou checagem de ordens).
- PRUMO_SEED=42, PYTHONHASHSEED=42, FAIL_CLOSED=True, ORDERS_ENABLED=False, estado padrão AGUARDAR.
- WDO bloqueado (`validated=false`); escopo exclusivo WIN.
- Partição Holdout selada (`2026-01-07..2026-03-13`) nunca é lida nem sobrescrita.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Sequence

os.environ.setdefault("PRUMO_SEED", "42")
os.environ.setdefault("PYTHONHASHSEED", "42")
os.environ.setdefault("PRUMO_FAIL_CLOSED", "true")
os.environ.setdefault("PRUMO_ORDERS_ENABLED", "false")

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine.safety import assert_runtime_safety_locks  # noqa: E402
from prumo_engine.win_m1_mt5_collector import (  # noqa: E402
    DEFAULT_MAX_BARS_PER_CHUNK,
    WinM1CollectionError,
    audit_win_m1_parquet,
    collect_and_audit_win_m1_mt5,
)

DEFAULT_OUTPUT_PARQUET = REPO_ROOT / "data" / "raw" / "win_m1_mt5.parquet"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Coleta e audita barras M1 (TIMEFRAME_M1) do WIN via MetaTrader 5 (100% somente leitura, fail-closed)."
    )
    parser.add_argument("--symbol", default="WIN$N", help="Símbolo WIN no MT5 (ex.: WIN$N, WINZ26, WING27). WDO é bloqueado.")
    parser.add_argument("--start", dest="start_date", default=None, help="Data inicial inclusiva YYYY-MM-DD (obrigatória com --end).")
    parser.add_argument("--end", dest="end_date", default=None, help="Data final inclusiva YYYY-MM-DD (obrigatória com --start).")
    parser.add_argument(
        "--max-bars",
        type=int,
        default=DEFAULT_MAX_BARS_PER_CHUNK,
        help=f"Limite de barras no modo copy_rates_from_pos (padrão {DEFAULT_MAX_BARS_PER_CHUNK}).",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT_PARQUET),
        help="Caminho do arquivo Parquet ZSTD enxuto (ou diretório raiz quando --partitioned).",
    )
    parser.add_argument(
        "--partitioned",
        action="store_true",
        help="Grava em Parquet particionado year=YYYY/month=MM/data.parquet sob --output.",
    )
    parser.add_argument(
        "--source-tz",
        default="AUTO",
        choices=["AUTO", "MT5_BROKER_BRT", "UTC", "BRT"],
        help="Fuso horário de origem dos timestamps MT5 (padrão AUTO).",
    )
    parser.add_argument("--log-path", default=None, help="Caminho opcional do manifesto/log JSON de auditoria.")
    parser.add_argument(
        "--audit-only",
        action="store_true",
        help="Apenas audita um arquivo Parquet M1 existente sem conectar ao MetaTrader 5.",
    )
    parser.add_argument("--expected-sha256", default=None, help="SHA-256 esperado no modo --audit-only.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    assert_runtime_safety_locks()
    args = build_arg_parser().parse_args(argv)
    out_path = Path(args.output)
    log_path = Path(args.log_path) if args.log_path else None

    try:
        if args.audit_only:
            result = audit_win_m1_parquet(
                out_path,
                expected_sha256=args.expected_sha256,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["integrity_ok"] else 2

        manifest = collect_and_audit_win_m1_mt5(
            symbol=args.symbol,
            output_path=out_path,
            start_date=args.start_date,
            end_date=args.end_date,
            max_bars=args.max_bars,
            source_timezone=args.source_tz,
            partitioned=bool(args.partitioned),
            config_dir=REPO_ROOT / "config",
            log_path=log_path,
        )
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0
    except WinM1CollectionError as exc:
        err_payload = {
            "status": "FAILED_FAIL_CLOSED",
            "decision": "BLOQUEADO",
            "operational_decision": "AGUARDAR",
            "entry_permitted": False,
            "orders_enabled": False,
            "fail_closed": True,
            "seed": 42,
            "error_code": exc.code,
            "error_message": str(exc),
            "error_details": exc.details,
        }
        print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
