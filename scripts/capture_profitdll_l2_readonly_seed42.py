"""CLI Dia-1 de Captura L2 / Times & Trades Somente Leitura via ProfitDLL (`seed = 42`).

Travas constitucionais invioláveis (MANIFESTO PRUMO QUANT):
- SOMENTE LEITURA: utiliza exclusivamente `ProfitDLLReadOnlyBridge` (zero funções de roteamento).
- Credenciais lidas APENAS de variáveis de ambiente (`PROFIT_ACTIVATION_KEY`, `PROFIT_USER`,
  `PROFIT_PASS`), nunca gravadas em disco nem impressas em tela/log.
- Ao encerrar (Ctrl+C ou fim de duração), grava checksums SHA-256 imutáveis e compacta pregões
  limpos em Parquet ZSTD sob DuckDB (`memory_limit='1GB'`, `threads=2`).
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

os.environ["PRUMO_SEED"] = "42"
os.environ["PYTHONHASHSEED"] = "42"
os.environ["PRUMO_FAIL_CLOSED"] = "true"
os.environ["PRUMO_ORDERS_ENABLED"] = "false"

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import b3_calendar, l2_store, profitdll_readonly, safety
from prumo_engine.tz import SAO_PAULO


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Captura L2 / Times & Trades somente leitura via ProfitDLL (zero roteamento)."
    )
    parser.add_argument("--dll-path", required=True, help="Caminho absoluto para ProfitDLL.dll (Windows 64-bit).")
    parser.add_argument("--symbol", default="WIN", choices=["WIN", "WDO"], help="Contrato B3 (WIN ou WDO).")
    parser.add_argument("--ticker", default="", help="Ticker B3 exato (ex.: WINZ26). Padrão: contrato ativo via b3_calendar.")
    parser.add_argument("--raw-root", default=str(REPO_ROOT / "data" / "l2_raw"))
    parser.add_argument("--parquet-root", default=str(REPO_ROOT / "data" / "l2_parquet"))
    parser.add_argument("--duration-seconds", type=int, default=300, help="Duração máxima da captura (padrão: 300s).")
    parser.add_argument("--history-hours", type=float, default=0.0, help="Opcional: histórico intradiário curto (0 a 24h) via GetHistoryTrades.")
    parser.add_argument("--check-only", action="store_true", help="Apenas valida status fail-closed sem conectar.")
    args = parser.parse_args()

    safety.assert_runtime_safety_locks()
    active_info = b3_calendar.active_b3_contract(args.symbol)
    ticker = (args.ticker or str(active_info["active_contract_code"])).strip().upper()
    raw_root = Path(args.raw_root)
    pq_root = Path(args.parquet_root)

    bridge = profitdll_readonly.ProfitDLLReadOnlyBridge(
        dll_path=Path(args.dll_path),
        symbol=args.symbol,
        raw_l2_root=raw_root,
    )

    if args.check_only:
        print(json.dumps({**bridge.status(), "target_ticker": ticker}, indent=2, ensure_ascii=False))
        return 0

    key = os.getenv("PROFIT_ACTIVATION_KEY", "")
    user = os.getenv("PROFIT_USER", "")
    pwd = os.getenv("PROFIT_PASS", "")
    st = bridge.connect_market_data_only(activation_key=key, user=user, password=pwd)
    if not st["connected"]:
        print(json.dumps(st, indent=2, ensure_ascii=False))
        return 2

    sub_st = bridge.subscribe_contract(ticker)
    if ticker not in sub_st["subscribed_tickers"]:
        bridge.disconnect()
        print(json.dumps(sub_st, indent=2, ensure_ascii=False))
        return 3

    history_res = None
    if args.history_hours > 0:
        now_brt = datetime.now(tz=SAO_PAULO)
        history_res = bridge.request_short_history_trades(
            ticker,
            start_brt=now_brt - timedelta(hours=args.history_hours),
            end_brt=now_brt,
        )

    stop_flag = {"stop": False}

    def _handle_sig(_sig: int, _frame: object) -> None:
        stop_flag["stop"] = True

    signal.signal(signal.SIGINT, _handle_sig)
    deadline = time.monotonic() + max(1, args.duration_seconds)
    try:
        while not stop_flag["stop"] and time.monotonic() < deadline:
            time.sleep(1.0)
    finally:
        end_st = bridge.disconnect()

    compaction = None
    if (raw_root / args.symbol).is_dir():
        compaction = l2_store.compact_l2_sessions_to_parquet(
            raw_root=raw_root,
            parquet_root=pq_root,
            symbol=args.symbol,
            duckdb_memory_limit="1GB",
        )
    print(json.dumps({"disconnect_status": end_st, "history_request": history_res, "compaction": compaction}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
