"""Motor unificado de custos, slippage e execução para Backtest, Replay e Paper Trading.

Mesmo código determinístico em backtest e ao vivo (lição NautilusTrader).
Nenhuma ordem real é enviada; especificações WIN/WDO iniciam com validated=False até
confirmação dos custos reais da corretora/B3.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .storage import data_dir

COST_MODEL_VERSION = "b3-cost-model-v3.1"


@dataclass(frozen=True)
class ContractSpec:
    symbol: str
    tick_size: float
    point_value: float
    per_contract_fee: float
    margin_per_contract: float
    is_future: bool = True
    validated: bool = False  # só true após conferência com B3/corretora


DEFAULT_CONTRACT_SPECS: dict[str, ContractSpec] = {
    # Valores de referência estrutural B3 (tick_size e point_value padrão de WIN/WDO);
    # taxas e margem devem ser preenchidas/validadas conforme corretora antes de operar.
    "WIN": ContractSpec(
        symbol="WIN",
        tick_size=5.0,
        point_value=0.20,
        per_contract_fee=0.0,
        margin_per_contract=0.0,
        is_future=True,
        validated=False,
    ),
    "WDO": ContractSpec(
        symbol="WDO",
        tick_size=0.5,
        point_value=10.0,
        per_contract_fee=0.0,
        margin_per_contract=0.0,
        is_future=True,
        validated=False,
    ),
}


def load_contract_specs(config_dir: Path | None = None) -> dict[str, ContractSpec]:
    """Carrega especificacoes de WIN/WDO priorizando pasta de dados e usando config/ do repo."""
    specs = dict(DEFAULT_CONTRACT_SPECS)
    repo_config_dir = Path(__file__).resolve().parents[2] / "config"
    candidates = [
        data_dir() / "contract-specs.json",
        (config_dir / "contract-specs.json") if config_dir is not None else (repo_config_dir / "contract-specs.json"),
    ]
    for path in candidates:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            for sym, cfg in (raw.get("contracts") or {}).items():
                if sym.upper() in specs and isinstance(cfg, dict):
                    specs[sym.upper()] = get_contract_spec(sym.upper(), cfg)
            break
    return specs

def get_contract_spec(symbol: str, overrides: dict[str, Any] | None = None) -> ContractSpec:
    key = symbol.upper()
    if key not in DEFAULT_CONTRACT_SPECS:
        raise ValueError(f"Contrato não suportado: {symbol}")
    base = DEFAULT_CONTRACT_SPECS[key]
    if not overrides:
        return base
    data = asdict(base)
    for field in ("tick_size", "point_value", "per_contract_fee", "margin_per_contract", "validated"):
        if field in overrides and overrides[field] is not None:
            val = overrides[field]
            if field == "validated":
                if type(val) is not bool:
                    raise ValueError("validated deve ser booleano")
            else:
                if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or val < 0:
                    raise ValueError(f"{field} inválido")
                if field in ("tick_size", "point_value") and val <= 0:
                    raise ValueError(f"{field} deve ser > 0")
                val = float(val)
            data[field] = val
    return ContractSpec(**data)


def round_to_tick(price: float, tick_size: float) -> float:
    if tick_size <= 0 or not math.isfinite(price):
        raise ValueError("Preço ou tick_size inválido")
    return round(round(price / tick_size) * tick_size, 8)


def estimate_latency_penalty_points(
    latency_ms: float,
    volatility_pct: float,
    tick_size: float,
    price: float,
) -> float:
    """Estágio 1 (Manifesto): penalidade conservadora de latência em múltiplos de tick.

    Escala pela raiz do tempo de execução (`sqrt(latency_ms / 60_000)`) sobre a volatilidade
    atual, arredondada para cima em múltiplos de tick. Quando `latency_ms == 0`, retorna `0.0`.
    """
    for name, val in (("latency_ms", latency_ms), ("volatility_pct", volatility_pct), ("tick_size", tick_size), ("price", price)):
        if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or val < 0:
            raise ValueError(f"{name} inválido")
    if tick_size <= 0 or price <= 0:
        raise ValueError("tick_size e price devem ser positivos")
    if latency_ms <= 0.0:
        return 0.0
    raw_pts = (volatility_pct / 100.0) * price * math.sqrt(float(latency_ms) / 60_000.0)
    ticks = math.ceil(raw_pts / tick_size) if raw_pts > 0 else 0
    if latency_ms >= 250.0 and ticks < 1:
        ticks = 1
    return round(ticks * tick_size, 8)


def estimate_slippage_points(
    spread_ticks: float,
    volatility_pct: float,
    tick_size: float,
    price: float,
    impact_factor: float = 0.15,
    latency_ms: float = 0.0,
) -> float:
    """Slippage realista em pontos: metade do spread + volatilidade + penalidade de latência."""
    for name, val in (("spread_ticks", spread_ticks), ("volatility_pct", volatility_pct), ("tick_size", tick_size), ("price", price), ("latency_ms", latency_ms)):
        if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or val < 0:
            raise ValueError(f"{name} inválido")
    if tick_size <= 0 or price <= 0:
        raise ValueError("tick_size e price devem ser positivos")
    half_spread_pts = 0.5 * spread_ticks * tick_size
    vol_pts = (volatility_pct / 100.0) * price * impact_factor
    raw_pts = half_spread_pts + vol_pts
    # Arredonda para cima em múltiplos de tick (conservador)
    ticks = math.ceil(raw_pts / tick_size) if raw_pts > 0 else 0
    lat_pts = estimate_latency_penalty_points(latency_ms, volatility_pct, tick_size, price) if latency_ms > 0 else 0.0
    return round(ticks * tick_size + lat_pts, 8)


def apply_execution_price(price: float, side: str, is_entry: bool, slippage_points: float, tick_size: float) -> float:
    """Aplica slippage sempre contra o operador (pior preço na entrada e na saída)."""
    if side not in {"compra", "venda"}:
        raise ValueError("Lado inválido")
    adverse_dir = 1.0 if (side == "compra" and is_entry) or (side == "venda" and not is_entry) else -1.0
    return round_to_tick(price + adverse_dir * slippage_points, tick_size)


def compute_trade_pnl(
    spec: ContractSpec,
    side: str,
    units: int,
    entry_price: float,
    exit_price: float,
    extra_cost: float = 0.0,
) -> dict[str, float]:
    if side not in {"compra", "venda"}:
        raise ValueError("Lado inválido")
    if not isinstance(units, int) or isinstance(units, bool) or units <= 0:
        raise ValueError("units deve ser inteiro positivo")
    direction = 1.0 if side == "compra" else -1.0
    points = (exit_price - entry_price) * direction
    gross = points * spec.point_value * units
    # Taxa por contrato aplicada na entrada e na saída (round-turn = 2 lados)
    fees = (2.0 * spec.per_contract_fee * units) + float(extra_cost)
    net = gross - fees
    return {
        "points": round(points, 6),
        "gross_pnl": round(gross, 4),
        "fees": round(fees, 4),
        "net_pnl": round(net, 4),
    }


def run_unified_backtest(
    bars: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    symbol: str = "WIN",
    spec_overrides: dict[str, Any] | None = None,
    units: int = 1,
    spread_ticks: float = 1.0,
    max_hold_bars: int = 20,
    initial_capital: float = 10_000.0,
    require_validated_costs: bool = False,
    force_intraday_flat: bool = False,
    flat_hhmm: str | None = None,
    daily_max_loss_brl: float | None = None,
    max_consecutive_losses_per_day: int | None = None,
    latency_ms: float = 0.0,
    conservative_limit_fill: bool = True,
    slippage_multiplier: float = 1.0,
    broker_id: str | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Backtest determinístico usando a MESMA matemática de custos/slippage do motor ao vivo.

    Cada barra: {timestamp, open, high, low, close, volume?, volatility_pct?}.
    Cada sinal: {bar_index, side ('compra'|'venda'), stop_price, target_price}.
    Sem look-ahead: sinal na barra i executa na abertura da barra i+1.
    """
    if (
        not isinstance(slippage_multiplier, (int, float))
        or isinstance(slippage_multiplier, bool)
        or not math.isfinite(float(slippage_multiplier))
        or float(slippage_multiplier) <= 0.0
    ):
        raise ValueError("slippage_multiplier deve ser número finito > 0")
    slip_mult = float(slippage_multiplier)

    loaded_specs = load_contract_specs(config_dir)
    base_loaded = loaded_specs.get(symbol.upper())
    explicit_overrides = dict(spec_overrides or {})
    merged_overrides = dict(explicit_overrides)

    if broker_id is not None:
        from .broker_costs import resolve_broker_costs

        eff_cfg_dir = config_dir if config_dir is not None else (Path(__file__).resolve().parents[2] / "config")
        brk_cost = resolve_broker_costs(eff_cfg_dir, symbol=symbol.upper(), broker_id=broker_id)
        merged_overrides.setdefault("per_contract_fee", float(brk_cost["per_contract_fee"]))
        merged_overrides.setdefault("margin_per_contract", float(brk_cost["margin_per_contract"]))
        if "validated" not in explicit_overrides or explicit_overrides.get("validated") is None:
            merged_overrides["validated"] = bool(brk_cost["validated"]) and (base_loaded.validated if base_loaded is not None else False)

    if base_loaded is not None:
        financial_fields = ('tick_size', 'point_value', 'per_contract_fee', 'margin_per_contract')
        financial_changed = any(
            f in explicit_overrides
            and explicit_overrides[f] is not None
            and float(explicit_overrides[f]) != float(getattr(base_loaded, f))
            for f in financial_fields
            if isinstance(explicit_overrides.get(f), (int, float)) and not isinstance(explicit_overrides.get(f), bool)
        )
        for f in financial_fields:
            merged_overrides.setdefault(f, getattr(base_loaded, f))
        # Fail-closed: se qualquer parâmetro financeiro foi alterado sem confirmação explícita de `validated`,
        # não herda `validated=True` do perfil padrão.
        if 'validated' not in merged_overrides or merged_overrides.get('validated') is None:
            merged_overrides['validated'] = False if financial_changed else base_loaded.validated
    spec = get_contract_spec(symbol, merged_overrides)
    if not bars or len(bars) < 3:
        raise ValueError("São necessárias pelo menos 3 barras")
    if not isinstance(units, int) or isinstance(units, bool) or units <= 0:
        raise ValueError("units inválido")
    if initial_capital <= 0 or not math.isfinite(initial_capital):
        raise ValueError("initial_capital inválido")
    if require_validated_costs and not spec.validated:
        raise ValueError(f"Perfil de custos nao validado para {spec.symbol}")

    sig_by_idx: dict[int, dict[str, Any]] = {}
    for s in signals:
        idx = s.get("bar_index")
        if isinstance(idx, int) and 0 <= idx < len(bars) - 1 and idx not in sig_by_idx:
            sig_by_idx[idx] = s

    trades: list[dict[str, Any]] = []
    equity = float(initial_capital)
    peak = equity
    max_dd = 0.0
    i = 0
    n = len(bars)
    eff_flat_hhmm = flat_hhmm or ("18:10" if spec.symbol == "WIN" else "18:15")
    daily_pnl_map: dict[str, float] = {}
    daily_loss_streak: dict[str, int] = {}

    while i < n - 1:
        sig = sig_by_idx.get(i)
        if sig is None:
            i += 1
            continue
        side = sig.get("side")
        if side not in {"compra", "venda"}:
            i += 1
            continue

        entry_idx = i + 1
        entry_bar = bars[entry_idx]
        entry_ts = str(entry_bar.get("timestamp") or "")
        entry_day = entry_ts[:10] if len(entry_ts) >= 10 else ""
        entry_hhmm = entry_ts[11:16] if len(entry_ts) >= 16 else ""

        # Proteção intradiária B3: não abrir posição após horário de zeragem compulsória,
        # nem após daily stop ou trava de sequência de perdas no pregão.
        if force_intraday_flat and entry_hhmm and entry_hhmm >= eff_flat_hhmm:
            i += 1
            continue
        if daily_max_loss_brl is not None and entry_day and daily_pnl_map.get(entry_day, 0.0) <= -abs(daily_max_loss_brl):
            i += 1
            continue
        if max_consecutive_losses_per_day is not None and entry_day and daily_loss_streak.get(entry_day, 0) >= max_consecutive_losses_per_day:
            i += 1
            continue

        ref_open = float(entry_bar["open"])
        vol_pct = float(entry_bar.get("volatility_pct", 0.05))
        # Ordem limitada opcional na entrada: modo conservador exige rompimento >= 1 tick (nunca preenche por mero toque)
        raw_lim_entry = sig.get("limit_entry_price")
        if raw_lim_entry is not None:
            lim_px = round_to_tick(float(raw_lim_entry), spec.tick_size)
            e_hi, e_lo = float(entry_bar["high"]), float(entry_bar["low"])
            if conservative_limit_fill:
                filled_lim = (e_lo <= lim_px - spec.tick_size) if side == "compra" else (e_hi >= lim_px + spec.tick_size)
            else:
                filled_lim = (e_lo <= lim_px) if side == "compra" else (e_hi >= lim_px)
            if not filled_lim:
                i += 1
                continue
            ref_open = lim_px
        lat_in = estimate_latency_penalty_points(latency_ms, vol_pct, spec.tick_size, ref_open) if latency_ms > 0 else 0.0
        if slip_mult == 1.0:
            slip_in = estimate_slippage_points(spread_ticks, vol_pct, spec.tick_size, ref_open, latency_ms=latency_ms)
        else:
            base_slip_in = estimate_slippage_points(spread_ticks, vol_pct, spec.tick_size, ref_open, latency_ms=0.0)
            scaled_in = (
                round(math.ceil((base_slip_in * slip_mult) / spec.tick_size) * spec.tick_size, 8)
                if base_slip_in > 0.0
                else 0.0
            )
            slip_in = round(scaled_in + lat_in, 8)
        entry_price = apply_execution_price(ref_open, side, True, slip_in, spec.tick_size)
        stop_price = round_to_tick(float(sig["stop_price"]), spec.tick_size)
        target_price = round_to_tick(float(sig["target_price"]), spec.tick_size)

        # Valida coerência stop/target após slippage de entrada
        if (side == "compra" and not (stop_price < entry_price < target_price)) or (
            side == "venda" and not (target_price < entry_price < stop_price)
        ):
            i += 1
            continue

        exit_idx = min(n - 1, entry_idx + max(1, max_hold_bars) - 1)
        # Se zeragem compulsória intradiária ativa, limita o horizonte ao próprio pregão e antes de eff_flat_hhmm
        if force_intraday_flat and entry_day:
            last_same_day = entry_idx
            for k in range(entry_idx, exit_idx + 1):
                kts = str(bars[k].get("timestamp") or "")
                kday = kts[:10] if len(kts) >= 10 else ""
                khhmm = kts[11:16] if len(kts) >= 16 else ""
                if kday and kday != entry_day:
                    break
                last_same_day = k
                if khhmm and khhmm >= eff_flat_hhmm:
                    break
            exit_idx = last_same_day
        exit_ref = float(bars[exit_idx]["close"])
        exit_reason = "intraday_flat" if (force_intraday_flat and entry_day and exit_idx < min(n - 1, entry_idx + max(1, max_hold_bars) - 1)) else "timeout"

        raw_be_r = sig.get("breakeven_r")
        be_r: float | None = None
        if isinstance(raw_be_r, (int, float)) and not isinstance(raw_be_r, bool) and math.isfinite(float(raw_be_r)) and float(raw_be_r) > 0:
            be_r = float(raw_be_r)
        initial_risk = abs(entry_price - stop_price)
        active_stop = stop_price
        breakeven_armed = False

        for j in range(entry_idx, exit_idx + 1):
            b = bars[j]
            op, hi, lo = float(b["open"]), float(b["high"]), float(b["low"])
            # Stop com gap: se a abertura ja rompe o stop contra a posicao, sai na abertura.
            # Regra conservadora: se stop e alvo tocarem na mesma barra, assume stop.
            # Breakeven causal: so arma o novo stop para a PROXIMA barra apos checar o stop atual.
            if side == "compra":
                if op <= active_stop:
                    exit_idx, exit_ref, exit_reason = j, op, ("breakeven_gap" if breakeven_armed else "stop_gap")
                    break
                if lo <= active_stop:
                    exit_idx, exit_ref, exit_reason = j, active_stop, ("breakeven" if breakeven_armed else "stop")
                    break
                target_hit = (hi >= target_price + spec.tick_size) if conservative_limit_fill else (hi >= target_price)
                if target_hit:
                    exit_idx, exit_ref, exit_reason = j, target_price, "target"
                    break
                if be_r is not None and not breakeven_armed and hi >= entry_price + (be_r * initial_risk):
                    active_stop = round_to_tick(entry_price, spec.tick_size)
                    breakeven_armed = True
            else:
                if op >= active_stop:
                    exit_idx, exit_ref, exit_reason = j, op, ("breakeven_gap" if breakeven_armed else "stop_gap")
                    break
                if hi >= active_stop:
                    exit_idx, exit_ref, exit_reason = j, active_stop, ("breakeven" if breakeven_armed else "stop")
                    break
                target_hit = (lo <= target_price - spec.tick_size) if conservative_limit_fill else (lo <= target_price)
                if target_hit:
                    exit_idx, exit_ref, exit_reason = j, target_price, "target"
                    break
                if be_r is not None and not breakeven_armed and lo <= entry_price - (be_r * initial_risk):
                    active_stop = round_to_tick(entry_price, spec.tick_size)
                    breakeven_armed = True

        exit_vol = float(bars[exit_idx].get("volatility_pct", vol_pct))
        lat_out = estimate_latency_penalty_points(latency_ms, exit_vol, spec.tick_size, exit_ref) if latency_ms > 0 else 0.0
        if slip_mult == 1.0:
            slip_out = estimate_slippage_points(spread_ticks, exit_vol, spec.tick_size, exit_ref, latency_ms=latency_ms)
        else:
            base_slip_out = estimate_slippage_points(spread_ticks, exit_vol, spec.tick_size, exit_ref, latency_ms=0.0)
            scaled_out = (
                round(math.ceil((base_slip_out * slip_mult) / spec.tick_size) * spec.tick_size, 8)
                if base_slip_out > 0.0
                else 0.0
            )
            slip_out = round(scaled_out + lat_out, 8)
        exit_price = apply_execution_price(exit_ref, side, False, slip_out, spec.tick_size)
        pnl = compute_trade_pnl(spec, side, units, entry_price, exit_price)

        equity += pnl["net_pnl"]
        if entry_day:
            daily_pnl_map[entry_day] = daily_pnl_map.get(entry_day, 0.0) + pnl["net_pnl"]
            if pnl["net_pnl"] <= 0.0:
                daily_loss_streak[entry_day] = daily_loss_streak.get(entry_day, 0) + 1
            else:
                daily_loss_streak[entry_day] = 0
        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 0.0
        max_dd = max(max_dd, dd)

        trades.append({
            "entry_index": entry_idx,
            "exit_index": exit_idx,
            "entry_time": entry_bar.get("timestamp"),
            "exit_time": bars[exit_idx].get("timestamp"),
            "side": side,
            "units": units,
            "entry_price": entry_price,
            "exit_price": exit_price,
            "slippage_in_pts": slip_in,
            "slippage_out_pts": slip_out,
            "latency_penalty_in_pts": lat_in,
            "latency_penalty_out_pts": lat_out,
            "exit_reason": exit_reason,
            **pnl,
            "equity_after": round(equity, 4),
        })
        i = exit_idx + 1

    wins = sum(1 for t in trades if t["net_pnl"] > 0)
    gross_profit = sum(t["net_pnl"] for t in trades if t["net_pnl"] > 0)
    gross_loss = abs(sum(t["net_pnl"] for t in trades if t["net_pnl"] < 0))
    pf = (gross_profit / gross_loss) if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)
    return {
        "symbol": spec.symbol,
        "cost_model_version": COST_MODEL_VERSION,
        "conservative_limit_fill": bool(conservative_limit_fill),
        "contract_spec": asdict(spec),
        "costs_validated": spec.validated,
        "orders_enabled": False,
        "trades_count": len(trades),
        "win_rate": round(wins / len(trades), 4) if trades else 0.0,
        "profit_factor": round(pf, 4) if math.isfinite(pf) else None,
        "net_pnl": round(equity - initial_capital, 4),
        "final_equity": round(equity, 4),
        "max_drawdown_pct": round(max_dd * 100.0, 4),
        "returns": [round(t["net_pnl"] / initial_capital, 8) for t in trades],
        "trades": trades,
    }


def adapt_orb15_signals_for_backtest(
    bars: list[dict[str, Any]],
    orb_signals: list[dict[str, Any]],
    tick_size: float = 5.0,
) -> list[dict[str, Any]]:
    """Converte sinais ORB15_VWAP_VOL_BE1R (`index`, `BUY/SELL`, `stop_pts`, `target_pts`) para o contrato de `run_unified_backtest`."""
    adapted: list[dict[str, Any]] = []
    n = len(bars)
    for sig in orb_signals:
        idx = sig.get("index")
        if not isinstance(idx, int) or not (0 <= idx < n - 1):
            continue
        raw_side = str(sig.get("side", "")).upper()
        if raw_side == "BUY":
            side = "compra"
            ref_close = float(bars[idx]["close"])
            stop_price = round_to_tick(ref_close - float(sig["stop_pts"]), tick_size)
            target_price = round_to_tick(ref_close + float(sig["target_pts"]), tick_size)
        elif raw_side == "SELL":
            side = "venda"
            ref_close = float(bars[idx]["close"])
            stop_price = round_to_tick(ref_close + float(sig["stop_pts"]), tick_size)
            target_price = round_to_tick(ref_close - float(sig["target_pts"]), tick_size)
        else:
            continue
        item: dict[str, Any] = {
            "bar_index": idx,
            "side": side,
            "stop_price": stop_price,
            "target_price": target_price,
            "source": str(sig.get("strategy", "ORB15_VWAP_VOL_BE1R")),
        }
        if sig.get("breakeven_r") is not None:
            item["breakeven_r"] = float(sig["breakeven_r"])
        adapted.append(item)
    return adapted


def evaluate_cost_stress_25pct(
    bars: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    spec_overrides: dict[str, Any] | None = None,
    units: int = 1,
    spread_ticks: float = 1.0,
    max_hold_bars: int = 20,
    initial_capital: float = 10_000.0,
    require_validated_costs: bool = True,
    stress_pct: float = 25.0,
    latency_ms: float = 80.0,
    broker_id: str | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Sensibilidade v3.1 (+25% em custos e slippage): exige lucratividade líquida mesmo sob degradação de execução."""
    if stress_pct < 25.0:
        raise ValueError("Limiar congelado v3.1 exige estresse mínimo de +25% em custos e slippage")
    mult = 1.0 + (float(stress_pct) / 100.0)

    base_res = run_unified_backtest(
        bars=bars,
        signals=signals,
        symbol=symbol,
        spec_overrides=spec_overrides,
        units=units,
        spread_ticks=spread_ticks,
        max_hold_bars=max_hold_bars,
        initial_capital=initial_capital,
        require_validated_costs=require_validated_costs,
        latency_ms=latency_ms,
        slippage_multiplier=1.0,
        broker_id=broker_id,
        config_dir=config_dir,
    )
    base_spec = base_res["contract_spec"]
    stressed_overrides = dict(spec_overrides or {})
    stressed_overrides["per_contract_fee"] = round(float(base_spec["per_contract_fee"]) * mult, 6)
    stressed_overrides["margin_per_contract"] = float(base_spec["margin_per_contract"])
    stressed_overrides["validated"] = bool(base_spec["validated"])

    stressed_res = run_unified_backtest(
        bars=bars,
        signals=signals,
        symbol=symbol,
        spec_overrides=stressed_overrides,
        units=units,
        spread_ticks=spread_ticks,
        max_hold_bars=max_hold_bars,
        initial_capital=initial_capital,
        require_validated_costs=require_validated_costs,
        latency_ms=round(float(latency_ms) * mult, 4),
        slippage_multiplier=mult,
        config_dir=config_dir,
    )

    base_net = float(base_res["net_pnl"])
    stressed_net = float(stressed_res["net_pnl"])
    profitable_25 = stressed_net > 0.0
    return {
        "symbol": base_res["symbol"],
        "cost_model_version": COST_MODEL_VERSION,
        "costs_validated": bool(base_res["costs_validated"]),
        "stress_pct": float(stress_pct),
        "base_net_pnl_brl": round(base_net, 4),
        "stressed_net_pnl_brl": round(stressed_net, 4),
        "pnl_degradation_brl": round(base_net - stressed_net, 4),
        "profitable_at_plus_25pct": profitable_25,
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
    }


def evaluate_cost_stress_scenarios(
    bars: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    spec_overrides: dict[str, Any] | None = None,
    units: int = 1,
    spread_ticks: float = 1.0,
    max_hold_bars: int = 20,
    initial_capital: float = 10_000.0,
    require_validated_costs: bool = True,
    latency_ms: float = 80.0,
    conservative_limit_fill: bool = True,
    broker_id: str | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Avalia três cenários padronizados de atrito/custos B3: base (1.0x), adverso (+25% / 1.25x) e severo (2.0x)."""
    multipliers = {"base": 1.0, "adverso": 1.25, "severo": 2.0}
    scenarios: dict[str, dict[str, Any]] = {}

    base_res = run_unified_backtest(
        bars=bars,
        signals=signals,
        symbol=symbol,
        spec_overrides=spec_overrides,
        units=units,
        spread_ticks=spread_ticks,
        max_hold_bars=max_hold_bars,
        initial_capital=initial_capital,
        require_validated_costs=require_validated_costs,
        latency_ms=latency_ms,
        conservative_limit_fill=conservative_limit_fill,
        slippage_multiplier=1.0,
        broker_id=broker_id,
        config_dir=config_dir,
    )
    base_spec = base_res["contract_spec"]
    scenarios["base"] = {
        "multiplier": 1.0,
        "net_pnl_brl": round(float(base_res["net_pnl"]), 4),
        "trades_count": int(base_res["trades_count"]),
        "max_drawdown_pct": float(base_res["max_drawdown_pct"]),
        "profitable": float(base_res["net_pnl"]) > 0.0,
    }

    for name in ("adverso", "severo"):
        mult = multipliers[name]
        ov = dict(spec_overrides or {})
        ov["per_contract_fee"] = round(float(base_spec["per_contract_fee"]) * mult, 6)
        ov["margin_per_contract"] = float(base_spec["margin_per_contract"])
        ov["validated"] = bool(base_spec["validated"])
        res = run_unified_backtest(
            bars=bars,
            signals=signals,
            symbol=symbol,
            spec_overrides=ov,
            units=units,
            spread_ticks=spread_ticks,
            max_hold_bars=max_hold_bars,
            initial_capital=initial_capital,
            require_validated_costs=require_validated_costs,
            latency_ms=round(float(latency_ms) * mult, 4),
            conservative_limit_fill=conservative_limit_fill,
            slippage_multiplier=mult,
            config_dir=config_dir,
        )
        scenarios[name] = {
            "multiplier": mult,
            "net_pnl_brl": round(float(res["net_pnl"]), 4),
            "trades_count": int(res["trades_count"]),
            "max_drawdown_pct": float(res["max_drawdown_pct"]),
            "profitable": float(res["net_pnl"]) > 0.0,
        }

    return {
        "symbol": base_res["symbol"],
        "cost_model_version": COST_MODEL_VERSION,
        "conservative_limit_fill": bool(conservative_limit_fill),
        "costs_validated": bool(base_res["costs_validated"]),
        "scenarios": scenarios,
        "survives_base": scenarios["base"]["profitable"],
        "survives_adverso": scenarios["adverso"]["profitable"],
        "survives_severo": scenarios["severo"]["profitable"],
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "fail_closed": True,
    }


def evaluate_slippage_stress_1x_2x_3x(
    bars: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    spec_overrides: dict[str, Any] | None = None,
    units: int = 1,
    base_spread_ticks: float = 1.0,
    max_hold_bars: int = 20,
    initial_capital: float = 10_000.0,
    require_validated_costs: bool = True,
    force_intraday_flat: bool = True,
    daily_max_loss_brl: float | None = 75.0,
    max_consecutive_losses_per_day: int | None = 4,
    latency_ms: float = 80.0,
    conservative_limit_fill: bool = True,
    broker_id: str | None = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Avalia cenários determinísticos de estresse `1x`, `1.25x` (+25% v3.1), `2x` e `3x` de slippage/custos.

    - Fail-closed por padrão (`require_validated_costs=True`): contratos ou perfis de corretora sem
      validação tarifária real (ex.: `WDO` ou `rico`) são bloqueados imediatamente com `ValueError`.
    - Mesmo quando executado com `require_validated_costs=False` para diagnóstico, contratos com
      `costs_validated=False` retornam `decision='BLOQUEADO'`, `entry_permitted=False` e `orders_enabled=False`.
    """
    scenario_defs: tuple[tuple[str, float, float], ...] = (
        ("1x", 1.0, 1.0),
        ("1.25x_v31", 1.25, 1.25),
        ("2x", 2.0, 2.0),
        ("3x", 3.0, 3.0),
    )

    base_res = run_unified_backtest(
        bars=bars,
        signals=signals,
        symbol=symbol,
        spec_overrides=spec_overrides,
        units=units,
        spread_ticks=float(base_spread_ticks),
        max_hold_bars=max_hold_bars,
        initial_capital=initial_capital,
        require_validated_costs=require_validated_costs,
        force_intraday_flat=force_intraday_flat,
        daily_max_loss_brl=daily_max_loss_brl,
        max_consecutive_losses_per_day=max_consecutive_losses_per_day,
        latency_ms=latency_ms,
        conservative_limit_fill=conservative_limit_fill,
        slippage_multiplier=1.0,
        broker_id=broker_id,
        config_dir=config_dir,
    )
    base_spec = base_res["contract_spec"]
    costs_validated = bool(base_res["costs_validated"])

    scenarios: dict[str, dict[str, Any]] = {}
    for label, slip_mult, fee_mult in scenario_defs:
        if label == "1x":
            res = base_res
        else:
            ov = dict(spec_overrides or {})
            ov["per_contract_fee"] = round(float(base_spec["per_contract_fee"]) * fee_mult, 6)
            ov["margin_per_contract"] = float(base_spec["margin_per_contract"])
            ov["validated"] = costs_validated
            res = run_unified_backtest(
                bars=bars,
                signals=signals,
                symbol=symbol,
                spec_overrides=ov,
                units=units,
                spread_ticks=float(base_spread_ticks),
                max_hold_bars=max_hold_bars,
                initial_capital=initial_capital,
                require_validated_costs=require_validated_costs,
                force_intraday_flat=force_intraday_flat,
                daily_max_loss_brl=daily_max_loss_brl,
                max_consecutive_losses_per_day=max_consecutive_losses_per_day,
                latency_ms=round(float(latency_ms) * slip_mult, 4),
                conservative_limit_fill=conservative_limit_fill,
                slippage_multiplier=slip_mult,
                config_dir=config_dir,
            )
        gross_pnl = round(sum(float(t["gross_pnl"]) for t in res["trades"]), 4)
        total_fees = round(sum(float(t["fees"]) for t in res["trades"]), 4)
        total_slip_pts = round(
            sum(float(t.get("slippage_in_pts", 0.0)) + float(t.get("slippage_out_pts", 0.0)) for t in res["trades"]),
            4,
        )
        total_lat_pts = round(
            sum(
                float(t.get("latency_penalty_in_pts", 0.0)) + float(t.get("latency_penalty_out_pts", 0.0))
                for t in res["trades"]
            ),
            4,
        )
        stop_gap_count = sum(1 for t in res["trades"] if str(t.get("exit_reason", "")).endswith("_gap"))
        net_pnl = round(float(res["net_pnl"]), 4)
        scenarios[label] = {
            "slippage_multiplier": slip_mult,
            "fee_multiplier": fee_mult,
            "trades_count": int(res["trades_count"]),
            "win_rate": float(res["win_rate"]),
            "gross_pnl_brl": gross_pnl,
            "total_fees_brl": total_fees,
            "total_slippage_pts": total_slip_pts,
            "total_latency_penalty_pts": total_lat_pts,
            "stop_gap_exits_count": stop_gap_count,
            "net_pnl_brl": net_pnl,
            "max_drawdown_pct": float(res["max_drawdown_pct"]),
            "profitable": net_pnl > 0.0,
        }

    return {
        "symbol": base_res["symbol"],
        "broker_id": broker_id,
        "cost_model_version": COST_MODEL_VERSION,
        "conservative_limit_fill": bool(conservative_limit_fill),
        "costs_validated": costs_validated,
        "scenarios": scenarios,
        "survives_1x": scenarios["1x"]["profitable"],
        "survives_plus_25pct_v31": scenarios["1.25x_v31"]["profitable"],
        "survives_2x": scenarios["2x"]["profitable"],
        "survives_3x": scenarios["3x"]["profitable"],
        "decision": "AGUARDAR" if costs_validated else "BLOQUEADO",
        "entry_permitted": False,
        "orders_enabled": False,
        "fail_closed": True,
    }
