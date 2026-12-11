"""CLI de Auditoria Tarifária B3 por Nota de Corretagem Real (SINACOR).

Permite ao proprietário auditar taxas reais de WIN/WDO extraídas de uma nota de corretagem,
gerando atestado determinístico SHA-256 sem modificar automaticamente nenhum arquivo de
configuração ou trava de segurança (`config_mutated = False`, `orders_enabled = False`).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine.broker_costs import reconcile_broker_note_costs


def main() -> int:
    parser = argparse.ArgumentParser(description="Audita nota de corretagem B3 (WIN/WDO) contra perfil configurado.")
    parser.add_argument("--symbol", required=True, choices=["WIN", "WDO"])
    parser.add_argument("--broker", default="inter")
    parser.add_argument("--note-id", required=True)
    parser.add_argument("--note-date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--sides", required=True, type=int, help="Total de lados executados (ex: 10 para 5 round-turns)")
    parser.add_argument("--emolumentos", required=True, type=float)
    parser.add_argument("--taxa-registro", required=True, type=float)
    parser.add_argument("--corretagem", default=0.0, type=float)
    parser.add_argument("--iss-outros", default=0.0, type=float)
    args = parser.parse_args()

    res = reconcile_broker_note_costs(
        ROOT / "config",
        {
            "symbol": args.symbol,
            "broker": args.broker,
            "note_id": args.note_id,
            "note_date": args.note_date,
            "contracts_side_count": args.sides,
            "emolumentos_brl": args.emolumentos,
            "taxa_registro_brl": args.taxa_registro,
            "corretagem_brl": args.corretagem,
            "iss_outros_brl": args.iss_outros,
        },
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
