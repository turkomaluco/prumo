import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import MetaTrader5 as mt5

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from prumo_engine import b3_calendar  # noqa: E402

BRT = timezone(timedelta(hours=-3))
EPOCH_MODE = "MT5_BROKER_BRT_PACKED_AS_UTC"
symbol = os.environ.get("PRUMO_MT5_SYMBOL", "WING27").strip().upper()
out_dir = os.environ.get("PRUMO_MT5_OUT", r"C:\Projetos\prumo\artifacts\mt5_daily")
os.makedirs(out_dir, exist_ok=True)

if os.environ.get("PRUMO_ORDERS_ENABLED", "false").lower() != "false":
    raise RuntimeError("FAIL_CLOSED: PRUMO_ORDERS_ENABLED deve permanecer false.")
if os.environ.get("PRUMO_FAIL_CLOSED", "true").lower() != "true":
    raise RuntimeError("FAIL_CLOSED: PRUMO_FAIL_CLOSED deve permanecer true.")
if os.environ.get("PRUMO_SEED", "42").strip() != "42":
    raise RuntimeError("FAIL_CLOSED: PRUMO_SEED deve permanecer 42.")
if os.environ.get("PYTHONHASHSEED", "42").strip() != "42":
    raise RuntimeError("FAIL_CLOSED: PYTHONHASHSEED deve permanecer 42.")
if symbol.startswith(("WDO", "DOL")):
    raise RuntimeError(f"FAIL_CLOSED_WDO_BLOCKED: contrato {symbol} bloqueado (SINACOR validated=false).")

now_brt = datetime.now(BRT)
day_str = os.environ.get("PRUMO_TARGET_DAY", now_brt.strftime("%Y-%m-%d")).strip()
target_date = datetime.strptime(day_str, "%Y-%m-%d").date()

if not b3_calendar.is_b3_business_day(target_date):
    skip_payload = {
        "symbol": symbol,
        "day_brt": day_str,
        "bars": 0,
        "csv_path": None,
        "sha256": None,
        "status": "NON_TRADING_DAY_SKIP",
        "reason": "B3_HOLIDAY_OR_WEEKEND",
        "epoch_mode": EPOCH_MODE,
        "orders_enabled": False,
        "fail_closed": True,
        "seed": 42,
    }
    print(json.dumps(skip_payload, ensure_ascii=False))
    sys.exit(0)

if not mt5.initialize():
    raise RuntimeError(f"mt5.initialize falhou: {mt5.last_error()}")

try:
    if not mt5.symbol_select(symbol, True):
        raise RuntimeError(f"mt5.symbol_select falhou para {symbol}: {mt5.last_error()}")

    # MT5 Rico-PRD empacota horario BRT do servidor como epoch UTC (evita duplo offset -3h)
    d0_broker = datetime(target_date.year, target_date.month, target_date.day, tzinfo=timezone.utc)
    start_dt = d0_broker.replace(hour=8, minute=50, second=0)
    end_dt = d0_broker.replace(hour=19, minute=10, second=0)

    rates = mt5.copy_rates_range(symbol, mt5.TIMEFRAME_M1, start_dt, end_dt)
    if rates is None or len(rates) == 0:
        raise RuntimeError(f"Sem barras M1 para {symbol} em {day_str}: {mt5.last_error()}")

    csv_path = os.path.join(out_dir, f"{symbol}_M1_{day_str.replace('-', '')}.csv")
    csv_tmp = csv_path + ".tmp"
    man_path = csv_path.replace(".csv", "_manifest.json")
    man_tmp = man_path + ".tmp"

    h = hashlib.sha256()
    try:
        with open(csv_tmp, "w", encoding="utf-8", newline="") as f:
            header = "time_brt,open,high,low,close,tick_volume,spread,real_volume\n"
            f.write(header)
            h.update(header.encode("utf-8"))
            for r in rates:
                # Epoch MT5 ja representa wall-clock BRT empacotado em UTC (sem .astimezone(BRT))
                ts = datetime.fromtimestamp(int(r["time"]), tz=timezone.utc).strftime("%Y.%m.%d %H:%M")
                line = (
                    f"{ts},{r['open']},{r['high']},{r['low']},{r['close']},"
                    f"{int(r['tick_volume'])},{int(r['spread'])},{int(r['real_volume'])}\n"
                )
                f.write(line)
                h.update(line.encode("utf-8"))
        os.replace(csv_tmp, csv_path)

        manifest = {
            "symbol": symbol,
            "day_brt": day_str,
            "bars": int(len(rates)),
            "csv_path": csv_path,
            "sha256": h.hexdigest(),
            "epoch_mode": EPOCH_MODE,
            "status": "AGUARDAR",
            "orders_enabled": False,
            "fail_closed": True,
            "seed": 42,
        }
        with open(man_tmp, "w", encoding="utf-8") as jf:
            json.dump(manifest, jf, ensure_ascii=False, indent=2)
        os.replace(man_tmp, man_path)
    finally:
        for tmp_file in (csv_tmp, man_tmp):
            if os.path.exists(tmp_file):
                try:
                    os.remove(tmp_file)
                except OSError:
                    pass

    print(json.dumps(manifest, ensure_ascii=False))
finally:
    mt5.shutdown()
