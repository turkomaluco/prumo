"""CLI de conversão e auditoria MT5 M1 CSV consolidado (WIN$/WDO$, 2021-2026) -> Parquet particionado por ano.

Respeita MANIFESTO_PRUMO_QUANT.md v3.1:
- PRUMO_SEED=42, PYTHONHASHSEED=42, FAIL_CLOSED=true, ORDERS_ENABLED=false, decisão AGUARDAR.
- Somente leitura nos CSVs brutos (jamais apaga ou modifica os arquivos originais).
- Seleciona automaticamente os consolidados M1 (deixando ticks e CSVs antigos divididos fora da ingestão M1),
  ou aceita caminhos explícitos via `--win-csv` e `--wdo-csv`.
- Gera Parquets ZSTD particionados por ano em data/parquet/m1/<SYMBOL>/year=YYYY/data.parquet
  e relatórios de auditoria em JSON e Markdown.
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

from prumo_engine.mt5_csv_parquet_converter import (  # noqa: E402
    convert_and_audit_mt5_m1_csvs,
    discover_mt5_m1_csvs_with_exclusions,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Converte CSVs consolidados M1 do MT5 (WIN$/WDO$) para Parquet particionado por ano e gera auditoria JSON/MD."
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        action="append",
        default=None,
        help="Diretório contendo os CSVs brutos MT5 M1 (pode ser repetido).",
    )
    parser.add_argument(
        "--win-csv",
        type=Path,
        action="append",
        default=None,
        help="Caminho explícito do CSV M1 de WIN$ (substitui descoberta automática de WIN$).",
    )
    parser.add_argument(
        "--wdo-csv",
        type=Path,
        action="append",
        default=None,
        help="Caminho explícito do CSV M1 de WDO$ (substitui descoberta automática de WDO$).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "data" / "parquet" / "m1",
        help="Diretório de saída dos Parquets particionados por ano (padrão: data/parquet/m1).",
    )
    parser.add_argument(
        "--audit-json",
        type=Path,
        default=REPO_ROOT / "data" / "mt5_m1_parquet_audit_2021_2026_seed42.json",
        help="Caminho do relatório de auditoria em JSON.",
    )
    parser.add_argument(
        "--audit-md",
        type=Path,
        default=REPO_ROOT / "docs" / "RELATORIO_AUDITORIA_MT5_M1_PARQUET_2021_2026.md",
        help="Caminho do relatório de auditoria em Markdown.",
    )
    args = parser.parse_args(argv)

    search_dirs = args.source_dir or [
        REPO_ROOT / "data" / "raw",
        REPO_ROOT / "data" / "mt5_raw",
        REPO_ROOT / "data",
        Path.home() / "Desktop" / "dados hist",
    ]
    discovered = discover_mt5_m1_csvs_with_exclusions(search_dirs, prefer_consolidated=True)
    win_csvs = [p.resolve() for p in args.win_csv] if args.win_csv else discovered["WIN$"]
    wdo_csvs = [p.resolve() for p in args.wdo_csv] if args.wdo_csv else discovered["WDO$"]
    excluded_files = discovered["excluded_files"]

    if not win_csvs or not wdo_csvs:
        print(
            json.dumps(
                {
                    "status": "BLOQUEADO",
                    "operational_decision": "AGUARDAR",
                    "error": "CSVs brutos MT5 M1 para WIN$ e/ou WDO$ não localizados",
                    "searched_dirs": [str(d) for d in search_dirs],
                    "discovered": {
                        "WIN$": [str(p) for p in win_csvs],
                        "WDO$": [str(p) for p in wdo_csvs],
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return 2

    report = convert_and_audit_mt5_m1_csvs(
        win_csvs=win_csvs,
        wdo_csvs=wdo_csvs,
        out_parquet_dir=args.out_dir,
        audit_json_path=args.audit_json,
        audit_md_path=args.audit_md,
        excluded_source_files=excluded_files,
    )

    summary_out = {
        "status": "OK",
        "operational_decision": report["governance"]["operational_decision"],
        "orders_enabled": report["governance"]["orders_enabled"],
        "fail_closed": report["governance"]["fail_closed"],
        "prumo_seed": report["governance"]["prumo_seed"],
        "output_parquet_dir": report["output_parquet_dir"],
        "audit_json": str(args.audit_json.resolve()),
        "audit_md": str(args.audit_md.resolve()),
        "win_source_files": [f["file_name"] for f in report["symbols"]["WIN$"]["source_files"]],
        "wdo_source_files": [f["file_name"] for f in report["symbols"]["WDO$"]["source_files"]],
        "excluded_source_files": [f["file_name"] for f in report["excluded_source_files"]],
        "win_rows": report["symbols"]["WIN$"]["counts"]["clean_rows_written"],
        "wdo_rows": report["symbols"]["WDO$"]["counts"]["clean_rows_written"],
        "common_sessions": report["session_alignment"]["common_sessions"],
        "peak_rss_mb": report["hardware"]["peak_rss_mb"],
    }
    print(json.dumps(summary_out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
