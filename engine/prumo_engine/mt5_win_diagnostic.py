"""Pipeline Unificado de Diagnóstico de Microestrutura e Liquidez Real do WIN (MT5 Rico-PRD).

Cumpre integralmente o MANIFESTO_PRUMO_QUANT.md v3.1:
- Somente leitura / pesquisa (`orders_enabled = False`, `entry_permitted = False`, `fail_closed = True`).
- Zero dependências pesadas ou pagas; memória controlada (`<= 2.5 GB` RSS para Celeron 6305 / 8 GB RAM).
- Integra Parquets OHLCV (`WIN$N`, `WINZ26`, `WING27`) + Parquets de ticks/DOM (`data/mt5_raw/ticks_dom/`)
  ao `RollingMicrostructureEngine` e `evaluate_gate()`, mantendo `WDO` obrigatoriamente bloqueado
  (`WDO.costs_validated = False` / `MANTER_BLOQUEADO`).
"""
from __future__ import annotations

import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import b3_calendar, broker_costs, hardware_budget, mt5_parquet_ingest, safety
from .feed_adapter import BookSnapshot, TickEvent
from .microstructure import RollingMicrostructureEngine, compute_book_imbalance

BRT = timezone(timedelta(hours=-3))


def build_win_intraday_liquidity_profile(
    bars_m5: list[dict[str, Any]],
    *,
    breakeven_1x_pts: float = 13.0,
    breakeven_2x_pts: float = 23.0,
) -> dict[str, dict[str, Any]]:
    """Calcula perfil horário (BRT) de liquidez, lote médio, spread e razão amplitude/fricção em M5."""
    by_hour: dict[str, list[dict[str, Any]]] = {}
    for b in bars_m5:
        if bool(b.get("session_blocked", False)):
            continue
        ts = str(b.get("timestamp") or "")
        if len(ts) < 13:
            continue
        hh = ts[11:13]
        by_hour.setdefault(hh, []).append(b)

    profile: dict[str, dict[str, Any]] = {}
    for hh in sorted(by_hour.keys()):
        bucket = by_hour[hh]
        rvols = [float(b.get("volume", 0.0)) for b in bucket]
        tvols = [float(b.get("tick_volume", 0.0)) for b in bucket]
        lots = [
            float(b["volume"]) / float(b["tick_volume"])
            for b in bucket
            if float(b.get("volume", 0.0)) > 0.0 and float(b.get("tick_volume", 0.0)) > 0.0
        ]
        spreads = [float(b.get("spread_raw", 0.0)) for b in bucket]
        ranges = [float(b["high"]) - float(b["low"]) for b in bucket]
        med_range = float(statistics.median(ranges)) if ranges else 0.0

        profile[f"{hh}:00"] = {
            "bars_m5": len(bucket),
            "median_real_volume": round(float(statistics.median(rvols)), 2) if rvols else 0.0,
            "median_tick_volume": round(float(statistics.median(tvols)), 2) if tvols else 0.0,
            "median_lot_intensity": round(float(statistics.median(lots)), 4) if lots else 0.0,
            "median_spread_pts": round(float(statistics.median(spreads)), 4) if spreads else 0.0,
            "median_range_pts": round(med_range, 2),
            "range_to_breakeven_1x": round(med_range / max(1e-9, breakeven_1x_pts), 3),
            "range_to_breakeven_2x": round(med_range / max(1e-9, breakeven_2x_pts), 3),
        }
    return profile


def bridge_ticks_dom_to_microstructure_engine(
    ticks: list[dict[str, Any]],
    dom_snapshots: list[dict[str, Any]],
    *,
    symbol: str = "WIN",
    costs_validated: bool = True,
    window_ticks: int = 100,
) -> dict[str, Any]:
    """Alimenta `RollingMicrostructureEngine` com ticks e DOM auditados em modo estritamente causal e fail-closed."""
    safety.assert_runtime_safety_locks()
    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"Contrato B3 não suportado: {symbol}")

    engine = RollingMicrostructureEngine(window_ticks=max(10, int(window_ticks)))
    last_book_obj: BookSnapshot | None = None

    for snap in dom_snapshots:
        bids = tuple((float(p), float(v)) for p, v in (snap.get("bids") or []))
        asks = tuple((float(p), float(v)) for p, v in (snap.get("asks") or []))
        if not bids or not asks:
            continue
        last_book_obj = BookSnapshot(
            symbol=sym,
            timestamp=str(snap.get("captured_at_utc") or datetime.now(timezone.utc).isoformat()),
            bids=bids,
            asks=asks,
            source="mt5_rico_prd_dom_parquet",
        )

    ticks_fed = 0
    for tk in ticks:
        px = float(tk.get("price", 0.0))
        if px <= 0.0:
            continue
        ev = TickEvent(
            symbol=sym,
            price=px,
            volume=max(1.0, float(tk.get("volume", 1.0))),
            timestamp=str(tk.get("timestamp") or datetime.now(timezone.utc).isoformat()),
            bid=tk.get("bid"),
            ask=tk.get("ask"),
            source="mt5_rico_prd_ticks_parquet",
        )
        engine.on_tick(ev)
        ticks_fed += 1

    has_both = (ticks_fed > 0) and (last_book_obj is not None)
    flow_state = engine.flow_snapshot(sym)
    book_state = compute_book_imbalance(last_book_obj, levels=5) if last_book_obj is not None else None
    snap_state = {"flow": flow_state, "book": book_state}
    gate = safety.evaluate_gate(
        {
            "real_market_data": has_both,
            "feed_healthy": has_both,
            "feed_age_ms": 50 if has_both else 99_999,
            "max_feed_age_ms": 2_000,
            "out_of_sample_validated": False,
            "calibrated_probability": False,
            "positive_net_edge": False,
            "costs_validated_for_contract": bool(costs_validated),
            "risk_limits_ok": True,
            "kill_switch_active": False,
            "manual_arming_active": False,
            "drift_clear": True,
            "data_integrity_ok": has_both,
        }
    )

    return {
        "schema": "prumo-mt5-microstructure-bridge-v3.1",
        "symbol": sym,
        "ticks_fed": ticks_fed,
        "dom_snapshots_fed": len(dom_snapshots),
        "has_both_ticks_and_dom": has_both,
        "microstructure_snapshot": snap_state,
        "gate_decision": gate,
        "decision": gate["decision"],
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }


def evaluate_ticks_dom_research_sufficiency(
    ticks_dom_dir: Path,
    *,
    symbol: str = "WIN",
    preferred_tickers: tuple[str, ...] = ("WINZ26", "WING27", "WIN$N"),
    config_dir: Path | None = None,
    source_timezone: str = "MT5_BROKER_BRT",
    min_regular_sessions: int = 5,
    min_liquid_minutes_total: float = 180.0,
    min_dom_snapshots_in_session: int = 50,
    exclude_near_expiry: bool = True,
) -> dict[str, Any]:
    """Portão fail-closed de suficiência amostral antes de pré-registrar hipóteses L2 (OBI/OFI/spread).

    Garante que nenhuma hipótese de microestrutura seja executada sobre:
    - Amostra curta (< `min_regular_sessions` pregões ou < `min_liquid_minutes_total` min na janela `09:15-16:45` BRT);
    - Pregões em janela crítica / proximidade de vencimento B3 (`is_near_expiry`);
    - Snapshots DOM capturados fora do pregão regular (`09:00-18:25` WIN / `09:00-18:30` WDO) ou insuficientes;
    - Ticks sem top-of-book bid/ask ou com quotes cruzados (`ask < bid`);
    - Contratos com custos não validados (ex.: `WDO.costs_validated = False`).
    """
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()

    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"Contrato B3 não suportado: {symbol}")

    cfg_dir = config_dir or (Path(__file__).resolve().parents[2] / "config")
    td_dir = Path(ticks_dom_dir)
    close_limit = "18:25" if sym == "WIN" else "18:30"
    flat_limit = "18:10" if sym == "WIN" else "18:15"

    blockers: list[str] = []
    if sym == "WDO":
        wdo_dec = broker_costs.evaluate_wdo_readiness_decision(cfg_dir, broker_id="rico")
        if not bool(wdo_dec["costs_validated"]):
            blockers.append("wdo_costs_validated_false (MANTER_BLOQUEADO)")

    if not td_dir.is_dir():
        blockers.append(f"diretorio_ticks_dom_ausente({td_dir})")
        return {
            "schema": "prumo-ticks-dom-sufficiency-gate-v3.1",
            "symbol": sym,
            "sufficient_for_microstructure_research": False,
            "data_gate_decision": "BLOQUEADO",
            "decision": "AGUARDAR",
            "blockers": blockers,
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
        }

    # Seleciona ticker com ticks disponíveis (priorizando contrato datado com bid/ask + DOM)
    chosen_ticker: str | None = None
    for tk in preferred_tickers:
        if (td_dir / f"{tk}_ticks.parquet").is_file():
            chosen_ticker = tk
            break
    if chosen_ticker is None:
        blockers.append(f"nenhum_arquivo_ticks_para_{sym}")
        return {
            "schema": "prumo-ticks-dom-sufficiency-gate-v3.1",
            "symbol": sym,
            "sufficient_for_microstructure_research": False,
            "data_gate_decision": "BLOQUEADO",
            "decision": "AGUARDAR",
            "blockers": blockers,
            "orders_enabled": False,
            "entry_permitted": False,
            "fail_closed": True,
        }

    ticks_pq = td_dir / f"{chosen_ticker}_ticks.parquet"
    dom_pq = td_dir / f"{chosen_ticker}_dom.parquet"

    ticks_rows, ticks_man = mt5_parquet_ingest.load_and_audit_mt5_ticks_parquet(
        ticks_pq, source_timezone=source_timezone, max_crossed_quote_ratio=0.0
    )
    if not ticks_man["integrity_ok"]:
        blockers.extend(f"ticks:{r}" for r in ticks_man["fail_closed_reasons"])

    # Analisa cobertura por pregão, janela líquida (09:15-16:45 BRT), pré-zeragem e vencimento B3
    sessions_all: set[str] = set()
    sessions_outside_expiry: set[str] = set()
    sessions_near_expiry: set[str] = set()
    liquid_minutes_by_day: dict[str, set[str]] = {}
    pre_flat_minutes_by_day: dict[str, set[str]] = {}
    quote_ticks_count = 0

    for tk in ticks_rows:
        ts = str(tk.get("timestamp") or "")
        day = str(tk.get("session_date") or (ts[:10] if len(ts) >= 10 else ""))
        hhmm = ts[11:16] if len(ts) >= 16 else ""
        if not day or not hhmm:
            continue
        sessions_all.add(day)
        d_obj = date.fromisoformat(day)
        near_exp = b3_calendar.is_near_expiry(d_obj, symbol=sym, window_days=2)
        if near_exp:
            sessions_near_expiry.add(day)
        else:
            sessions_outside_expiry.add(day)
        if tk.get("bid") is not None and tk.get("ask") is not None:
            quote_ticks_count += 1
        if "09:15" <= hhmm <= "16:45" and (not exclude_near_expiry or not near_exp):
            liquid_minutes_by_day.setdefault(day, set()).add(hhmm)
        if "09:00" <= hhmm < flat_limit:
            pre_flat_minutes_by_day.setdefault(day, set()).add(hhmm)

    total_liquid_min = float(sum(len(m) for m in liquid_minutes_by_day.values()))
    total_pre_flat_min = float(sum(len(m) for m in pre_flat_minutes_by_day.values()))
    eff_sessions = len(sessions_outside_expiry) if exclude_near_expiry else len(sessions_all)

    if quote_ticks_count == 0:
        blockers.append("ticks_sem_top_of_book_bid_ask")
    if exclude_near_expiry and sessions_near_expiry and not sessions_outside_expiry:
        blockers.append(f"amostra_exclusiva_em_janela_near_expiry({sorted(sessions_near_expiry)})")
    if eff_sessions < int(min_regular_sessions):
        blockers.append(f"pregoes_regulares_insuficientes({eff_sessions}<{min_regular_sessions})")
    if total_liquid_min < float(min_liquid_minutes_total):
        blockers.append(f"minutos_liquidos_0915_1645_insuficientes({total_liquid_min:.1f}<{min_liquid_minutes_total:.1f})")

    # Avalia DOM (presença + snapshots capturados efetivamente dentro do pregão regular BRT)
    dom_snaps_total = 0
    dom_snaps_in_regular = 0
    dom_man: dict[str, Any] | None = None
    if not dom_pq.is_file():
        blockers.append(f"arquivo_dom_ausente({dom_pq.name})")
    else:
        dom_rows, dom_man = mt5_parquet_ingest.load_and_audit_mt5_dom_parquet(dom_pq)
        dom_snaps_total = len(dom_rows)
        if not dom_man["integrity_ok"]:
            blockers.extend(f"dom:{r}" for r in dom_man["fail_closed_reasons"])
        for snap in dom_rows:
            raw_ts = str(snap.get("captured_at_utc") or "")
            if not raw_ts:
                continue
            try:
                dt_brt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00")).astimezone(BRT)
            except ValueError:
                continue
            hhmm = dt_brt.strftime("%H:%M")
            near_exp = b3_calendar.is_near_expiry(dt_brt.date(), symbol=sym, window_days=2)
            if "09:00" <= hhmm <= close_limit and (not exclude_near_expiry or not near_exp):
                dom_snaps_in_regular += 1
        if dom_snaps_in_regular < int(min_dom_snapshots_in_session):
            blockers.append(
                f"snapshots_dom_em_pregao_regular_insuficientes({dom_snaps_in_regular}<{min_dom_snapshots_in_session},total={dom_snaps_total})"
            )

    sufficient = len(blockers) == 0
    return {
        "schema": "prumo-ticks-dom-sufficiency-gate-v3.1",
        "symbol": sym,
        "chosen_ticker": chosen_ticker,
        "sufficient_for_microstructure_research": sufficient,
        "data_gate_decision": "AGUARDAR" if sufficient else "BLOQUEADO",
        "decision": "AGUARDAR",
        "metrics": {
            "total_sessions_seen": len(sessions_all),
            "sessions_outside_near_expiry": sorted(sessions_outside_expiry),
            "sessions_in_near_expiry": sorted(sessions_near_expiry),
            "quote_ticks_with_bid_ask": quote_ticks_count,
            "crossed_quote_count": int(ticks_man["crossed_quote_count"]),
            "liquid_minutes_0915_1645_outside_expiry": round(total_liquid_min, 2),
            "pre_flat_minutes_total": round(total_pre_flat_min, 2),
            "dom_snapshots_total": dom_snaps_total,
            "dom_snapshots_in_regular_session_outside_expiry": dom_snaps_in_regular,
        },
        "thresholds": {
            "min_regular_sessions": int(min_regular_sessions),
            "min_liquid_minutes_total": float(min_liquid_minutes_total),
            "min_dom_snapshots_in_session": int(min_dom_snapshots_in_session),
            "exclude_near_expiry": bool(exclude_near_expiry),
        },
        "blockers": blockers,
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }


def summarize_incremental_ticks_dom_progress(
    ticks_dom_dir: Path,
    *,
    symbol: str = "WIN",
    target_ticker: str | None = None,
    config_dir: Path | None = None,
    source_timezone: str = "MT5_BROKER_BRT",
    min_regular_sessions: int = 5,
    min_liquid_minutes_total: float = 180.0,
    min_dom_snapshots_in_session: int = 50,
    exclude_near_expiry: bool = True,
    ref_date: date | None = None,
) -> dict[str, Any]:
    """Consolida progresso multi-pregão em `data/mt5_raw/ticks_dom/` e `sessions/date=YYYY-MM-DD/`.

    Prepara e monitora a coleta incremental do novo front-month (ex.: `WING27` após vencimento de
    `WINZ26`), contabilizando apenas pregões regulares fora de vencimento e janela líquida
    `09:15-16:45` BRT. Mantém `WDO` obrigatoriamente bloqueado (`WDO.costs_validated = False`)
    e nunca fabrica dados (`decision = 'AGUARDAR'`, `orders_enabled = False`).
    """
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()

    sym = symbol.upper()
    if sym not in {"WIN", "WDO"}:
        raise ValueError(f"Contrato B3 não suportado: {symbol}")

    cfg_dir = config_dir or (Path(__file__).resolve().parents[2] / "config")
    td_dir = Path(ticks_dom_dir)
    d_ref = ref_date or datetime.now(BRT).date()
    active_info = b3_calendar.active_b3_contract(sym, ref_date=d_ref)
    # Se o contrato vigente está em D-1/D0 de vencimento, recomenda explicitamente o próximo front-month
    if sym == "WIN" and active_info["near_expiry"]:
        next_roll = b3_calendar.select_rollover_contract("WIN", ref_date=d_ref, next_financial_volume=1.0)
        recommended_ticker = str(next_roll["next_contract"])
    else:
        recommended_ticker = str(active_info["active_contract_code"])

    eff_ticker = str(target_ticker or recommended_ticker).strip().upper()
    close_limit = "18:25" if sym == "WIN" else "18:30"

    blockers: list[str] = []
    if sym == "WDO":
        wdo_dec = broker_costs.evaluate_wdo_readiness_decision(cfg_dir, broker_id="rico")
        if not bool(wdo_dec["costs_validated"]):
            blockers.append("wdo_costs_validated_false (MANTER_BLOQUEADO)")

    # Descobre arquivos na raiz e nas partições incrementais sessions/date=YYYY-MM-DD/
    tick_files: list[Path] = []
    dom_files: list[Path] = []
    if td_dir.is_dir():
        top_t = td_dir / f"{eff_ticker}_ticks.parquet"
        top_d = td_dir / f"{eff_ticker}_dom.parquet"
        if top_t.is_file():
            tick_files.append(top_t)
        if top_d.is_file():
            dom_files.append(top_d)
        sess_root = td_dir / "sessions"
        if sess_root.is_dir():
            for part_dir in sorted(sess_root.glob("date=*")):
                if not part_dir.is_dir():
                    continue
                pt = part_dir / f"{eff_ticker}_ticks.parquet"
                pd_f = part_dir / f"{eff_ticker}_dom.parquet"
                if pt.is_file():
                    tick_files.append(pt)
                if pd_f.is_file():
                    dom_files.append(pd_f)

    sessions_detail: dict[str, dict[str, Any]] = {}

    for tf in tick_files:
        rows, man = mt5_parquet_ingest.load_and_audit_mt5_ticks_parquet(
            tf, source_timezone=source_timezone, max_crossed_quote_ratio=0.0
        )
        per_day_liq: dict[str, set[str]] = {}
        per_day_quotes: dict[str, int] = {}
        per_day_ticks: dict[str, int] = {}
        for tk in rows:
            ts = str(tk.get("timestamp") or "")
            day = str(tk.get("session_date") or (ts[:10] if len(ts) >= 10 else ""))
            hhmm = ts[11:16] if len(ts) >= 16 else ""
            if not day or not hhmm:
                continue
            per_day_ticks[day] = per_day_ticks.get(day, 0) + 1
            if tk.get("bid") is not None and tk.get("ask") is not None:
                per_day_quotes[day] = per_day_quotes.get(day, 0) + 1
            if "09:15" <= hhmm <= "16:45":
                per_day_liq.setdefault(day, set()).add(hhmm)

        for day in sorted(per_day_ticks.keys()):
            d_obj = date.fromisoformat(day)
            near_exp = b3_calendar.is_near_expiry(d_obj, symbol=sym, window_days=2)
            entry = sessions_detail.setdefault(day, {
                "session_date": day,
                "near_expiry": near_exp,
                "ticks_count": 0,
                "quote_ticks_count": 0,
                "crossed_quote_count": 0,
                "liquid_minutes_0915_1645": 0,
                "dom_snapshots_in_regular": 0,
                "dom_snapshots_total": 0,
                "ticks_integrity_ok": True,
                "dom_integrity_ok": True,
            })
            entry["ticks_count"] += per_day_ticks[day]
            entry["quote_ticks_count"] += per_day_quotes.get(day, 0)
            entry["crossed_quote_count"] += int(man["crossed_quote_count"])
            entry["liquid_minutes_0915_1645"] = max(entry["liquid_minutes_0915_1645"], len(per_day_liq.get(day, set())))
            if not man["integrity_ok"]:
                entry["ticks_integrity_ok"] = False

    for df in dom_files:
        snaps, man = mt5_parquet_ingest.load_and_audit_mt5_dom_parquet(df)
        for snap in snaps:
            raw_ts = str(snap.get("captured_at_utc") or "")
            if not raw_ts:
                continue
            try:
                dt_brt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00")).astimezone(BRT)
            except ValueError:
                continue
            day = dt_brt.date().isoformat()
            hhmm = dt_brt.strftime("%H:%M")
            near_exp = b3_calendar.is_near_expiry(dt_brt.date(), symbol=sym, window_days=2)
            entry = sessions_detail.setdefault(day, {
                "session_date": day,
                "near_expiry": near_exp,
                "ticks_count": 0,
                "quote_ticks_count": 0,
                "crossed_quote_count": 0,
                "liquid_minutes_0915_1645": 0,
                "dom_snapshots_in_regular": 0,
                "dom_snapshots_total": 0,
                "ticks_integrity_ok": True,
                "dom_integrity_ok": True,
            })
            entry["dom_snapshots_total"] += 1
            if "09:00" <= hhmm <= close_limit:
                entry["dom_snapshots_in_regular"] += 1
            if not man["integrity_ok"]:
                entry["dom_integrity_ok"] = False

    eligible_sessions: list[str] = []
    excluded_near_expiry: list[str] = []
    total_liquid_min = 0.0
    total_dom_regular = 0

    for day, info in sorted(sessions_detail.items()):
        if exclude_near_expiry and info["near_expiry"]:
            excluded_near_expiry.append(day)
            info["eligible_for_research"] = False
            continue
        is_clean = (
            info["ticks_integrity_ok"]
            and info["dom_integrity_ok"]
            and info["quote_ticks_count"] > 0
            and info["liquid_minutes_0915_1645"] > 0
            and info["dom_snapshots_in_regular"] > 0
        )
        info["eligible_for_research"] = is_clean
        if is_clean:
            eligible_sessions.append(day)
            total_liquid_min += float(info["liquid_minutes_0915_1645"])
            total_dom_regular += int(info["dom_snapshots_in_regular"])

    if not tick_files:
        blockers.append(f"nenhum_parquet_ticks_para_{eff_ticker}")
    if not dom_files:
        blockers.append(f"nenhum_parquet_dom_para_{eff_ticker}")
    if len(eligible_sessions) < int(min_regular_sessions):
        blockers.append(f"pregoes_regulares_limpos_insuficientes({len(eligible_sessions)}<{min_regular_sessions})")
    if total_liquid_min < float(min_liquid_minutes_total):
        blockers.append(f"minutos_liquidos_0915_1645_insuficientes({total_liquid_min:.1f}<{min_liquid_minutes_total:.1f})")
    if total_dom_regular < int(min_dom_snapshots_in_session):
        blockers.append(f"snapshots_dom_regulares_insuficientes({total_dom_regular}<{min_dom_snapshots_in_session})")

    ready = len(blockers) == 0
    return {
        "schema": "prumo-incremental-ticks-dom-progress-v3.1",
        "symbol": sym,
        "target_ticker": eff_ticker,
        "recommended_front_month": recommended_ticker,
        "reference_date": d_ref.isoformat(),
        "tick_files_scanned": len(tick_files),
        "dom_files_scanned": len(dom_files),
        "eligible_regular_sessions_count": len(eligible_sessions),
        "eligible_regular_sessions": eligible_sessions,
        "excluded_near_expiry_sessions": excluded_near_expiry,
        "total_liquid_minutes_0915_1645": round(total_liquid_min, 2),
        "total_dom_snapshots_in_regular": total_dom_regular,
        "remaining_sessions_needed": max(0, int(min_regular_sessions) - len(eligible_sessions)),
        "remaining_liquid_minutes_needed": round(max(0.0, float(min_liquid_minutes_total) - total_liquid_min), 2),
        "remaining_dom_snapshots_needed": max(0, int(min_dom_snapshots_in_session) - total_dom_regular),
        "ready_for_preregistration": ready,
        "data_gate_decision": "AGUARDAR" if ready else "BLOQUEADO",
        "decision": "AGUARDAR",
        "blockers": blockers,
        "sessions_detail": sessions_detail,
        "recommended_capture_command": (
            f".\\.venv-mt5\\Scripts\\python.exe tools\\export_mt5_ticks_dom.py "
            f"--symbols {recommended_ticker} --incremental --enforce-liquid-window "
            f"--lookback-minutes 60 --max-ticks 50000 --dom-snapshots 15 --dom-interval-ms 1000"
        ),
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }


def run_mt5_win_diagnostic_pipeline(
    mt5_raw_dir: Path,
    *,
    config_dir: Path | None = None,
    ticks_dom_dir: Path | None = None,
    source_timezone: str = "AUTO",
) -> dict[str, Any]:
    """Executa diagnóstico unificado dos dados reais do WIN (`WIN$N`/`WINZ26`/`WING27` + ticks/DOM)."""
    safety.assert_runtime_safety_locks()
    hardware_budget.enforce_memory_budget()

    raw_dir = Path(mt5_raw_dir)
    td_dir = Path(ticks_dom_dir) if ticks_dom_dir is not None else (raw_dir / "ticks_dom")
    cfg_dir = config_dir or (Path(__file__).resolve().parents[2] / "config")

    rico_costs = broker_costs.audit_rico_prd_costs(cfg_dir)
    win_stress = rico_costs["contracts"]["WIN"]["stress_matrix"]
    be_1x = float(win_stress["1x"]["breakeven_points_per_trade"])
    be_2x = float(win_stress["2x"]["breakeven_points_per_trade"])

    dir_audit = mt5_parquet_ingest.ingest_mt5_raw_directory(
        raw_dir, config_dir=cfg_dir, source_timezone=source_timezone, min_bars_per_session=10
    )
    clean_map = dir_audit.get("clean_bars_by_symbol") or {}

    hourly_profile: dict[str, dict[str, Any]] = {}
    if "WIN$N" in clean_map:
        win_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(clean_map["WIN$N"], target_minutes=5, symbol="WIN")
        hourly_profile = build_win_intraday_liquidity_profile(
            win_m5, breakeven_1x_pts=be_1x, breakeven_2x_pts=be_2x
        )

    rollover_audit: dict[str, Any] | None = None
    if "WINZ26" in clean_map and "WING27" in clean_map:
        f_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(clean_map["WINZ26"], target_minutes=5, symbol="WIN")
        n_m5 = mt5_parquet_ingest.resample_mt5_bars_by_session(clean_map["WING27"], target_minutes=5, symbol="WIN")
        rollover_audit = mt5_parquet_ingest.audit_mt5_rollover_pair(f_m5, n_m5, symbol="WIN")

    td_audit = mt5_parquet_ingest.ingest_mt5_ticks_dom_directory(
        td_dir, config_dir=cfg_dir, source_timezone="MT5_BROKER_BRT"
    )
    sufficiency_win = evaluate_ticks_dom_research_sufficiency(
        td_dir, symbol="WIN", config_dir=cfg_dir, source_timezone="MT5_BROKER_BRT"
    )
    incremental_progress_wing27 = summarize_incremental_ticks_dom_progress(
        td_dir, symbol="WIN", target_ticker="WING27", config_dir=cfg_dir, source_timezone="MT5_BROKER_BRT"
    )

    bridge_win: dict[str, Any] | None = None
    win_tick_pq = td_dir / "WINZ26_ticks.parquet"
    win_dom_pq = td_dir / "WINZ26_dom.parquet"
    if win_tick_pq.is_file() and win_dom_pq.is_file():
        t_rows, _ = mt5_parquet_ingest.load_and_audit_mt5_ticks_parquet(
            win_tick_pq, source_timezone="MT5_BROKER_BRT", max_crossed_quote_ratio=0.02
        )
        d_rows, _ = mt5_parquet_ingest.load_and_audit_mt5_dom_parquet(win_dom_pq)
        bridge_win = bridge_ticks_dom_to_microstructure_engine(
            t_rows[-500:], d_rows, symbol="WIN", costs_validated=True
        )

    rss_mb = round(hardware_budget.get_process_rss_mb(), 2)
    return {
        "schema": "prumo-mt5-win-diagnostic-v3.1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "read_only": True,
        "rico_prd_cost_audit": rico_costs,
        "wdo_status": f"{rico_costs['wdo_readiness']['wdo_decision']} (WDO.costs_validated = {rico_costs['wdo_costs_validated']})",
        "ohlcv_directory_status": dir_audit["status"],
        "ohlcv_symbols_found": dir_audit.get("found_symbols", []),
        "win_m5_hourly_liquidity_profile": hourly_profile,
        "rollover_winz26_wing27": rollover_audit,
        "ticks_dom_directory_audit": td_audit,
        "microstructure_research_sufficiency_win": sufficiency_win,
        "incremental_progress_wing27": incremental_progress_wing27,
        "microstructure_bridge_winz26": bridge_win,
        "ram_rss_mb": rss_mb,
        "ram_within_v31_budget": rss_mb < 2560.0,
        "decision": "AGUARDAR",
        "orders_enabled": False,
        "entry_permitted": False,
        "fail_closed": True,
    }
