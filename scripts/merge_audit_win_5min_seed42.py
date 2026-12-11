from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BRT = timezone(timedelta(hours=-3))
SEED = 42
ORDERS_ENABLED = False
FAIL_CLOSED = True
NEW_SESSION_GAP_BLOCK_PTS = 3500.0
SESSION_GAP_WARN_PTS = 2500.0
INTRADAY_JUMP_WARN_PTS = 1500.0


def parse_dt_brt(raw_ts: str) -> datetime:
    dt = datetime.fromisoformat(raw_ts.strip())
    return dt.replace(tzinfo=BRT) if dt.tzinfo is None else dt.astimezone(BRT)


def floor_to_5min(dt: datetime) -> datetime:
    floored_min = (dt.minute // 5) * 5
    return dt.replace(minute=floored_min, second=0, microsecond=0)


def read_bars(csv_path: Path, align_5min: bool = False) -> tuple[dict[datetime, dict[str, float]], dict[str, int]]:
    if not csv_path.exists():
        raise FileNotFoundError(f"Arquivo CSV nao encontrado: {csv_path}")

    stats = {
        "raw_rows": 0,
        "invalid_rows": 0,
        "duplicate_timestamps_in_source": 0,
    }
    by_ts: dict[datetime, dict[str, float]] = {}

    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            stats["raw_rows"] += 1
            try:
                ts_raw = (row.get("timestamp") or row.get("datetime") or row.get("time") or "").strip()
                if not ts_raw:
                    raise ValueError("timestamp ausente")
                dt = parse_dt_brt(ts_raw)
                if align_5min:
                    dt = floor_to_5min(dt)

                close_px = float(row["close"])
                if close_px <= 0:
                    raise ValueError("close <= 0")

                open_px = float(row["open"]) if row.get("open") not in (None, "") else close_px
                high_px = float(row["high"]) if row.get("high") not in (None, "") else max(open_px, close_px)
                low_px = float(row["low"]) if row.get("low") not in (None, "") else min(open_px, close_px)
                vol_val = float(row["volume"]) if row.get("volume") not in (None, "") else 0.0

                if any(v <= 0 for v in (open_px, high_px, low_px)) or high_px < low_px:
                    raise ValueError("OHLC invalido")
            except (KeyError, ValueError, TypeError):
                stats["invalid_rows"] += 1
                continue

            if dt in by_ts:
                stats["duplicate_timestamps_in_source"] += 1
                prev = by_ts[dt]
                by_ts[dt] = {
                    "open": prev["open"],
                    "high": max(prev["high"], high_px),
                    "low": min(prev["low"], low_px),
                    "close": close_px,
                    "volume": prev["volume"] + vol_val,
                }
            else:
                by_ts[dt] = {
                    "open": open_px,
                    "high": high_px,
                    "low": low_px,
                    "close": close_px,
                    "volume": vol_val,
                }

    return by_ts, stats


def audit_series(sorted_dts: list[datetime], bars: dict[datetime, dict[str, float]]) -> dict:
    sessions = sorted({d.date().isoformat() for d in sorted_dts})
    intraday_jumps = []
    session_gaps_2500 = []
    session_gaps_3500 = []

    for i in range(1, len(sorted_dts)):
        d_prev = sorted_dts[i - 1]
        d_curr = sorted_dts[i]
        px_prev = bars[d_prev]["close"]
        px_curr = bars[d_curr]["close"]
        diff = abs(px_curr - px_prev)

        if d_curr.date() == d_prev.date():
            if diff >= INTRADAY_JUMP_WARN_PTS:
                intraday_jumps.append({
                    "ts_prev": d_prev.isoformat(),
                    "ts_curr": d_curr.isoformat(),
                    "prev_close": px_prev,
                    "curr_close": px_curr,
                    "abs_pts": round(diff, 2),
                })
        else:
            gap_item = {
                "date_prev": d_prev.date().isoformat(),
                "date_curr": d_curr.date().isoformat(),
                "prev_close": px_prev,
                "curr_close": px_curr,
                "abs_pts": round(diff, 2),
            }
            if diff >= SESSION_GAP_WARN_PTS:
                session_gaps_2500.append(gap_item)
            if diff >= NEW_SESSION_GAP_BLOCK_PTS:
                session_gaps_3500.append(gap_item)

    return {
        "valid_unique_bars": len(sorted_dts),
        "total_sessions": len(sessions),
        "first_session": sessions[0] if sessions else None,
        "last_session": sessions[-1] if sessions else None,
        "min_trl_targets": {
            "1_base": 162,
            "2_stress_slip2x_cap500": 236,
            "3_stress_slip3x_cap300": 387,
        },
        "additional_sessions_needed_for_stress_2x": max(0, 236 - len(sessions)),
        "additional_sessions_needed_for_stress_3x": max(0, 387 - len(sessions)),
        "intraday_jumps_ge_1500pts_count": len(intraday_jumps),
        "intraday_jumps_ge_1500pts": intraday_jumps,
        "session_gaps_ge_2500pts_count": len(session_gaps_2500),
        "session_gaps_ge_2500pts": session_gaps_2500,
        "session_gaps_ge_3500pts_count": len(session_gaps_3500),
        "session_gaps_ge_3500pts": session_gaps_3500,
    }


def write_clean_csv(out_path: Path, sorted_dts: list[datetime], bars: dict[datetime, dict[str, float]]) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f"{out_path.name}.tmp.{os.getpid()}")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
            for dt in sorted_dts:
                b = bars[dt]
                writer.writerow([
                    dt.isoformat(),
                    f"{b['open']:.2f}",
                    f"{b['high']:.2f}",
                    f"{b['low']:.2f}",
                    f"{b['close']:.2f}",
                    f"{b['volume']:.0f}",
                ])
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def main() -> None:
    random.seed(SEED)
    parser = argparse.ArgumentParser(description="Mescla e audita dados 5min de WINFUT em modo fail-closed.")
    parser.add_argument("--base-csv", default="C:/Projetos/prumo/data/WINFUT_5min_clean.csv")
    parser.add_argument("--input-csv", required=True, help="CSV com novos dados de WINFUT (1min ou 5min).")
    parser.add_argument("--output-csv", default="C:/Projetos/prumo/data/WINFUT_5min_clean.csv")
    parser.add_argument("--audit-json", default="C:/Projetos/prumo/data/WINFUT_merge_audit_seed42.json")
    parser.add_argument("--align-5min", action="store_true", help="Alinha timestamps de entrada para blocos de 5min.")
    parser.add_argument(
        "--overwrite-existing",
        action="store_true",
        help="Permite sobrescrever timestamps ja existentes na base (desativado por padrao).",
    )
    parser.add_argument(
        "--allow-roll-gaps",
        action="store_true",
        help="Permite gravar mesmo se surgirem novos gaps entre pregoes >= 3500 pts (apenas para auditoria).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Apenas audita a mesclagem sem sobrescrever output-csv.")
    args = parser.parse_args()

    if not FAIL_CLOSED or ORDERS_ENABLED:
        raise RuntimeError("Travas fail_closed=True e orders_enabled=False sao obrigatorias.")

    base_path = Path(args.base_csv)
    in_path = Path(args.input_csv)
    out_path = Path(args.output_csv)
    audit_path = Path(args.audit_json)

    base_bars, base_stats = read_bars(base_path, align_5min=False)
    new_bars, new_stats = read_bars(in_path, align_5min=args.align_5min)

    base_sorted_dts = sorted(base_bars.keys())
    base_audit = audit_series(base_sorted_dts, base_bars)
    base_gap_keys_3500 = {
        (g["date_prev"], g["date_curr"]) for g in base_audit["session_gaps_ge_3500pts"]
    }

    merged_bars: dict[datetime, dict[str, float]] = dict(base_bars)
    added_bars = 0
    skipped_existing_bars = 0
    overwritten_existing_bars = 0

    for dt, bar in new_bars.items():
        if dt in merged_bars:
            if args.overwrite_existing:
                merged_bars[dt] = bar
                overwritten_existing_bars += 1
            else:
                skipped_existing_bars += 1
        else:
            merged_bars[dt] = bar
            added_bars += 1

    sorted_dts = sorted(merged_bars.keys())
    merged_audit = audit_series(sorted_dts, merged_bars)

    new_session_gaps_3500 = [
        g for g in merged_audit["session_gaps_ge_3500pts"]
        if (g["date_prev"], g["date_curr"]) not in base_gap_keys_3500
    ]
    fail_closed_triggered = len(new_session_gaps_3500) > 0 and not args.allow_roll_gaps

    wrote_output = False
    if not args.dry_run and not fail_closed_triggered:
        write_clean_csv(out_path, sorted_dts, merged_bars)
        wrote_output = True

    report = {
        "seed": SEED,
        "orders_enabled": ORDERS_ENABLED,
        "fail_closed": FAIL_CLOSED,
        "fail_closed_blocked_write": fail_closed_triggered,
        "wrote_output_csv": wrote_output,
        "dry_run": args.dry_run,
        "overwrite_existing": args.overwrite_existing,
        "allow_roll_gaps": args.allow_roll_gaps,
        "new_session_gap_block_threshold_pts": NEW_SESSION_GAP_BLOCK_PTS,
        "base_csv": str(base_path),
        "input_csv": str(in_path),
        "output_csv": str(out_path),
        "base_read_stats": base_stats,
        "input_read_stats": new_stats,
        "merge_stats": {
            "added_new_bars": added_bars,
            "skipped_existing_bars": skipped_existing_bars,
            "overwritten_existing_bars": overwritten_existing_bars,
            "final_unique_bars": len(sorted_dts),
        },
        "base_audit_summary": {
            "valid_unique_bars": base_audit["valid_unique_bars"],
            "total_sessions": base_audit["total_sessions"],
            "intraday_jumps_ge_1500pts_count": base_audit["intraday_jumps_ge_1500pts_count"],
            "session_gaps_ge_2500pts_count": base_audit["session_gaps_ge_2500pts_count"],
            "session_gaps_ge_3500pts_count": base_audit["session_gaps_ge_3500pts_count"],
        },
        "new_session_gaps_ge_3500pts_count": len(new_session_gaps_3500),
        "new_session_gaps_ge_3500pts": new_session_gaps_3500,
        "merged_audit": merged_audit,
    }

    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))

    if fail_closed_triggered:
        print(
            f"FAIL_CLOSED_ABORT: detectados {len(new_session_gaps_3500)} novos gaps entre pregoes >= "
            f"{NEW_SESSION_GAP_BLOCK_PTS:.0f} pts. Nenhuma gravacao em {out_path}.",
            file=sys.stderr,
        )
        sys.exit(2)


if __name__ == "__main__":
    main()