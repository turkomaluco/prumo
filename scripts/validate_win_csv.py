from __future__ import annotations

import argparse
import csv
import json
import random
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BRT = timezone(timedelta(hours=-3))
DEFAULT_ENGINE_DIR = Path("C:/Projetos/prumo/engine")
DEFAULT_BASE_URL = "http://127.0.0.1:18741"


def load_storage_data_dir(engine_dir: Path) -> Path:
    if str(engine_dir) not in sys.path:
        sys.path.insert(0, str(engine_dir))
    from prumo_engine.storage import data_dir  # type: ignore

    return data_dir()


def req_json(
    base_url: str,
    token: str,
    path: str,
    method: str = "GET",
    payload: dict | None = None,
    timeout: float = 60.0,
) -> tuple[int, dict]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Host": "127.0.0.1",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw)
        except json.JSONDecodeError:
            return err.code, {"raw": raw}


def parse_timestamp(raw_ts: str) -> datetime:
    dt = datetime.fromisoformat(raw_ts.strip())
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BRT)
    return dt.astimezone(BRT)


def load_bars_from_csv(csv_path: Path, max_bars: int = 0) -> tuple[list[str], list[float]]:
    if not csv_path.exists():
        raise FileNotFoundError(f"Arquivo CSV nao encontrado: {csv_path}")

    by_ts: dict[datetime, float] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            raw_ts = (
                row.get("timestamp")
                or row.get("datetime")
                or row.get("time")
                or row.get("date")
                or ""
            )
            raw_px = (
                row.get("close")
                or row.get("price")
                or row.get("last")
                or row.get("fechamento")
                or ""
            )
            if not raw_ts.strip() or not raw_px.strip():
                continue
            dt = parse_timestamp(raw_ts)
            px = float(raw_px.replace(",", "."))
            if px > 0:
                by_ts[dt] = px

    ordered_dts = sorted(by_ts.keys())
    closes = [by_ts[dt] for dt in ordered_dts]
    if max_bars > 0 and len(closes) > max_bars:
        ordered_dts = ordered_dts[-max_bars:]
        closes = closes[-max_bars:]

    if len(closes) < 40:
        raise ValueError(f"Barras insuficientes em {csv_path} ({len(closes)}); minimo recomendado: 40.")
    return [dt.isoformat() for dt in ordered_dts], closes


def ensure_demo_csv(csv_path: Path, seed: int = 42, n_bars: int = 380) -> Path:
    rng = random.Random(seed)
    px = 128000.0
    t0 = datetime(2026, 12, 1, 9, 0, 0, tzinfo=BRT)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["timestamp", "close"])
        for idx in range(n_bars):
            ts = (t0 + timedelta(minutes=5 * idx)).isoformat()
            drift = 14.0 if (idx % 40) < 25 else -6.0
            px = max(90000.0, round((px + drift + rng.gauss(0.0, 55.0)) / 5.0) * 5.0)
            writer.writerow([ts, f"{px:.1f}"])
    return csv_path


def simulate_mtm_variation(
    closes: list[float],
    fast_w: int,
    slow_w: int,
    stop_pts: float,
    target_pts: float,
    point_value_brl: float,
    half_friction_brl: float,
    capital_brl: float,
    margin_min_brl: float = 150.0,
) -> tuple[list[float], dict]:
    returns: list[float] = []
    pos = 0
    entry_price = 0.0
    closed_trades = 0
    friction_paid = 0.0
    equity = capital_brl
    peak_equity = capital_brl
    max_dd_pct = 0.0
    margin_breached = False

    start_idx = max(20, slow_w)
    for idx in range(start_idx, len(closes)):
        prev_px = closes[idx - 1]
        cur_px = closes[idx]
        bar_pnl_brl = 0.0

        if pos != 0:
            bar_pnl_brl += pos * (cur_px - prev_px) * point_value_brl

        exited = False
        if pos == 1:
            diff = cur_px - entry_price
            if diff <= -stop_pts or diff >= target_pts:
                bar_pnl_brl -= half_friction_brl
                friction_paid += half_friction_brl
                pos = 0
                entry_price = 0.0
                closed_trades += 1
                exited = True
        elif pos == -1:
            diff = entry_price - cur_px
            if diff <= -stop_pts or diff >= target_pts:
                bar_pnl_brl -= half_friction_brl
                friction_paid += half_friction_brl
                pos = 0
                entry_price = 0.0
                closed_trades += 1
                exited = True

        if pos == 0 and not exited and not margin_breached:
            fast_ma = sum(closes[idx - fast_w + 1 : idx + 1]) / fast_w
            slow_ma = sum(closes[idx - slow_w + 1 : idx + 1]) / slow_w
            if fast_ma > slow_ma + 10.0:
                pos = 1
                entry_price = cur_px
                bar_pnl_brl -= half_friction_brl
                friction_paid += half_friction_brl
            elif fast_ma < slow_ma - 10.0:
                pos = -1
                entry_price = cur_px
                bar_pnl_brl -= half_friction_brl
                friction_paid += half_friction_brl

        equity += bar_pnl_brl
        if equity > peak_equity:
            peak_equity = equity
        dd_pct = ((peak_equity - equity) / peak_equity) * 100.0 if peak_equity > 0 else 100.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
        if equity <= margin_min_brl:
            margin_breached = True

        returns.append(round(bar_pnl_brl / capital_brl, 6))

    return returns, {
        "closed_trades": closed_trades,
        "friction_paid_brl": round(friction_paid, 2),
        "net_pnl_brl": round(equity - capital_brl, 2),
        "net_return_pct": round(sum(returns) * 100.0, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "margin_call_breached": margin_breached,
    }


def default_param_grid() -> list[dict]:
    return [
        {"name": "mtm_f3_s10_st150_tg250", "fast": 3, "slow": 10, "stop": 150.0, "target": 250.0},
        {"name": "mtm_f3_s12_st150_tg300", "fast": 3, "slow": 12, "stop": 150.0, "target": 300.0},
        {"name": "mtm_f4_s12_st200_tg350", "fast": 4, "slow": 12, "stop": 200.0, "target": 350.0},
        {"name": "mtm_f4_s15_st200_tg400", "fast": 4, "slow": 15, "stop": 200.0, "target": 400.0},
        {"name": "mtm_f5_s15_st200_tg350", "fast": 5, "slow": 15, "stop": 200.0, "target": 350.0},
        {"name": "mtm_f5_s18_st250_tg450", "fast": 5, "slow": 18, "stop": 250.0, "target": 450.0},
        {"name": "mtm_f6_s18_st250_tg500", "fast": 6, "slow": 18, "stop": 250.0, "target": 500.0},
        {"name": "mtm_f6_s20_st300_tg550", "fast": 6, "slow": 20, "stop": 300.0, "target": 550.0},
    ]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Valida CSV de barras WIN em mark-to-market com custos e estresse (seed fixa, orders_enabled=false)."
    )
    parser.add_argument("--csv", required=True, help="Caminho do arquivo CSV com barras do WIN.")
    parser.add_argument("--broker", default="inter", help="Perfil de corretora (padrao: inter).")
    parser.add_argument("--symbol", default="WIN", help="Simbolo futuro (padrao: WIN).")
    parser.add_argument("--seed", type=int, default=42, help="Seed fixa de reproducibilidade (padrao: 42).")
    parser.add_argument("--max-bars", type=int, default=0, help="Limita as ultimas N barras (0 = todas).")
    parser.add_argument("--timeout", type=float, default=60.0, help="Timeout HTTP em segundos (padrao: 60.0).")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="URL base local do Prumo Engine.")
    parser.add_argument("--engine-dir", default=str(DEFAULT_ENGINE_DIR), help="Diretorio do pacote prumo_engine.")
    parser.add_argument("--out-json", default="", help="Opcional: salva o relatorio JSON completo em arquivo.")
    args = parser.parse_args()

    random.seed(args.seed)

    data_path = load_storage_data_dir(Path(args.engine_dir))
    token_file = data_path / "session.token"
    if not token_file.exists():
        raise FileNotFoundError(f"Token de sessao nao encontrado em {token_file}")
    token = token_file.read_text(encoding="utf-8").strip()

    st_cost, cost_cfg = req_json(
        args.base_url,
        token,
        f"/api/v1/costs/resolve?symbol={args.symbol}&broker={args.broker}",
        timeout=args.timeout,
    )
    if st_cost != 200 or cost_cfg.get("orders_enabled") is not False:
        raise RuntimeError(f"Falha ao resolver custos ou orders_enabled != false: {st_cost} {cost_cfg}")
    if cost_cfg.get("validated") is not True:
        raise RuntimeError(f"Perfil de corretora '{args.broker}' nao validado (fail-closed): {cost_cfg}")

    timestamps, closes = load_bars_from_csv(Path(args.csv), max_bars=args.max_bars)

    sym_upper = args.symbol.upper()
    if sym_upper == "WIN":
        point_value_brl = 0.20
    elif sym_upper == "WDO":
        point_value_brl = 10.0
    else:
        raise ValueError(f"Simbolo nao suportado para point_value_brl: {args.symbol}")
    roundtrip_fee_brl = float(cost_cfg["per_contract_fee"]) * 2.0
    base_slippage_pts = float(cost_cfg["default_slippage_pts"])
    margin_min_brl = float(cost_cfg.get("margin_per_contract", 150.0))

    scenarios = [
        {"label": "1_base", "slippage_pts": base_slippage_pts, "capital_brl": 1000.0},
        {"label": "2_stress_slip2x_cap500", "slippage_pts": base_slippage_pts * 2.0, "capital_brl": 500.0},
        {"label": "3_stress_slip3x_cap300", "slippage_pts": base_slippage_pts * 3.0, "capital_brl": 300.0},
    ]
    param_grid = default_param_grid()

    results = []
    for sc in scenarios:
        rt_friction = roundtrip_fee_brl + (sc["slippage_pts"] * point_value_brl)
        half_friction = rt_friction / 2.0
        trials_matrix = []
        summaries = []

        for cfg in param_grid:
            rets, summ = simulate_mtm_variation(
                closes=closes,
                fast_w=cfg["fast"],
                slow_w=cfg["slow"],
                stop_pts=cfg["stop"],
                target_pts=cfg["target"],
                point_value_brl=point_value_brl,
                half_friction_brl=half_friction,
                capital_brl=sc["capital_brl"],
                margin_min_brl=margin_min_brl,
            )
            summ["variation"] = cfg["name"]
            trials_matrix.append(rets)
            summaries.append(summ)

        best_idx = max(range(len(summaries)), key=lambda i: summaries[i]["net_pnl_brl"])
        # full_validation_suite exige matriz T x M (T observacoes no tempo x M candidatos).
        t_len = min(len(col) for col in trials_matrix) if trials_matrix else 0
        returns_matrix_txm = [
            [trials_matrix[m][t] for m in range(len(trials_matrix))]
            for t in range(t_len)
        ]
        eval_payload = {
            "returns": trials_matrix[best_idx],
            "returns_matrix": returns_matrix_txm,
            "n_trials": len(param_grid),
            "benchmark_sr": 0.0,
            "cpcv_groups": 6,
            "cpcv_test_groups": 2,
            "purge": 1,
            "embargo": 1,
            "seed": args.seed,
        }
        st_eval, eval_res = req_json(
            args.base_url,
            token,
            "/api/v1/validation/evaluate",
            method="POST",
            payload=eval_payload,
            timeout=args.timeout,
        )
        if st_eval != 200 or eval_res.get("orders_enabled", False) is not False:
            raise RuntimeError(f"Erro em validation/evaluate ({st_eval}): {eval_res}")

        results.append({
            "scenario": sc["label"],
            "slippage_pts": sc["slippage_pts"],
            "roundtrip_friction_brl": round(rt_friction, 2),
            "capital_per_contract_brl": sc["capital_brl"],
            "orders_enabled": False,
            "best_candidate": summaries[best_idx],
            "validation": {
                "approved": eval_res.get("approved"),
                "blockers": eval_res.get("blockers"),
                "sharpe": eval_res.get("psr", {}).get("sharpe"),
                "psr": eval_res.get("psr", {}).get("psr"),
                "dsr": eval_res.get("dsr", {}).get("dsr"),
                "pbo": eval_res.get("pbo", {}).get("pbo"),
                "min_trl_sufficient": eval_res.get("min_trl", {}).get("sufficient"),
            },
        })

    output = {
        "seed": args.seed,
        "orders_enabled": False,
        "broker": args.broker,
        "symbol": args.symbol,
        "csv_path": str(Path(args.csv).resolve()),
        "bars_loaded": len(closes),
        "period_range": [timestamps[0], timestamps[-1]],
        "scenarios": results,
    }

    rendered = json.dumps(output, indent=2, ensure_ascii=False)
    if args.out_json:
        out_file = Path(args.out_json)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(rendered + "\n", encoding="utf-8")

    print(rendered)


if __name__ == "__main__":
    main()