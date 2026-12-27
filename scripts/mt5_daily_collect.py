import hashlib, json, os
from datetime import datetime, timedelta, timezone
import MetaTrader5 as mt5

BRT = timezone(timedelta(hours=-3))
symbol = os.environ.get("PRUMO_MT5_SYMBOL", "WING27")
out_dir = os.environ.get("PRUMO_MT5_OUT", r"C:\Projetos\prumo\artifacts\mt5_daily")
os.makedirs(out_dir, exist_ok=True)

assert os.environ.get("PRUMO_ORDERS_ENABLED", "false").lower() == "false"
assert os.environ.get("PRUMO_FAIL_CLOSED", "true").lower() == "true"

if not mt5.initialize():
    raise RuntimeError(f"mt5.initialize falhou: {mt5.last_error()}")

try:
    mt5.symbol_select(symbol, True)
    now_brt = datetime.now(BRT)
    day_str = os.environ.get("PRUMO_TARGET_DAY", now_brt.strftime("%Y-%m-%d"))
    d0 = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=BRT)
    start_dt = d0.replace(hour=8, minute=50, second=0)
    end_dt = d0.replace(hour=19, minute=10, second=0)

    rates = mt5.copy_rates_range(symbol, mt5.TIMEFRAME_M1, start_dt, end_dt)
    if rates is None or len(rates) == 0:
        raise RuntimeError(f"Sem barras M1 para {symbol} em {day_str}: {mt5.last_error()}")

    csv_path = os.path.join(out_dir, f"{symbol}_M1_{day_str.replace('-', '')}.csv")
    h = hashlib.sha256()
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        header = "time_brt,open,high,low,close,tick_volume,spread,real_volume\n"
        f.write(header); h.update(header.encode("utf-8"))
        for r in rates:
            ts = datetime.fromtimestamp(int(r["time"]), tz=timezone.utc).astimezone(BRT).strftime("%Y.%m.%d %H:%M")
            line = f"{ts},{r['open']},{r['high']},{r['low']},{r['close']},{int(r['tick_volume'])},{int(r['spread'])},{int(r['real_volume'])}\n"
            f.write(line); h.update(line.encode("utf-8"))

    manifest = {
        "symbol": symbol,
        "day_brt": day_str,
        "bars": int(len(rates)),
        "csv_path": csv_path,
        "sha256": h.hexdigest(),
        "status": "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
        "seed": 42,
    }
    man_path = csv_path.replace(".csv", "_manifest.json")
    with open(man_path, "w", encoding="utf-8") as jf:
        json.dump(manifest, jf, ensure_ascii=False, indent=2)
    print(json.dumps(manifest, ensure_ascii=False))
finally:
    mt5.shutdown()