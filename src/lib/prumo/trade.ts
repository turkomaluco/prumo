import type { Bar, Side } from "./types.ts";

export type Walk = {
  outcome: "alvo" | "stop" | "tempo" | "sem caminho";
  exit: number | null;
  r: number | null;
  barsHeld: number;
};

export type ExecutionCosts = {
  /** Adverse slippage in price units per unit, charged on entry and exit. */
  slippagePerUnit?: number;
  /** Round-trip fees in currency per unit. */
  feePerUnit?: number;
};

/**
 * Scores a plan whose entry is the close of `from`. Only subsequent bars are
 * inspected. If a bar touches stop and target, stop wins (conservative OHLC
 * assumption). Gaps through a stop/target are filled at the opening price.
 */
export function walkTrade(
  bars: Bar[],
  from: number,
  side: Side,
  stop: number,
  target: number,
  maxBars = 36,
  costs: ExecutionCosts = {},
): Walk {
  const entryBar = bars[from];
  if (!entryBar || from < 0 || from >= bars.length - 1 || !Number.isInteger(from)) {
    return { outcome: "sem caminho", exit: null, r: null, barsHeld: 0 };
  }
  if (![stop, target, maxBars, entryBar.c].every(Number.isFinite) || stop <= 0 || target <= 0 || entryBar.c <= 0 || maxBars < 1) {
    return { outcome: "sem caminho", exit: null, r: null, barsHeld: 0 };
  }
  const rawEntry = entryBar.c;
  const stopIsValid = side === "compra" ? stop < rawEntry && target > rawEntry : stop > rawEntry && target < rawEntry;
  if (!stopIsValid) return { outcome: "sem caminho", exit: null, r: null, barsHeld: 0 };

  const slip = Math.max(0, costs.slippagePerUnit ?? 0);
  const fee = Math.max(0, costs.feePerUnit ?? 0);
  const entry = rawEntry + (side === "compra" ? slip : -slip);
  const risk = Math.abs(rawEntry - stop);
  if (!Number.isFinite(risk) || risk <= 1e-9) {
    return { outcome: "sem caminho", exit: null, r: null, barsHeld: 0 };
  }
  const last = Math.min(bars.length - 1, from + Math.floor(maxBars));

  const finish = (outcome: Walk["outcome"], rawExit: number, barsHeld: number): Walk => {
    const exit = rawExit + (side === "compra" ? -slip : slip);
    const gross = side === "compra" ? exit - entry : entry - exit;
    const net = gross - fee;
    return { outcome, exit, r: net / risk, barsHeld };
  };

  for (let i = from + 1; i <= last; i++) {
    const bar = bars[i];
    if (![bar.o, bar.h, bar.l, bar.c].every(Number.isFinite)
      || bar.l <= 0 || bar.h < Math.max(bar.o, bar.c) || bar.l > Math.min(bar.o, bar.c)) {
      return { outcome: "sem caminho", exit: null, r: null, barsHeld: i - from };
    }
    // A gap may execute materially worse than the stop/target trigger price.
    const stopGap = side === "compra" ? bar.o <= stop : bar.o >= stop;
    const targetGap = side === "compra" ? bar.o >= target : bar.o <= target;
    if (stopGap) return finish("stop", bar.o, i - from);
    if (targetGap) return finish("alvo", bar.o, i - from);

    const stopHit = side === "compra" ? bar.l <= stop : bar.h >= stop;
    const targetHit = side === "compra" ? bar.h >= target : bar.l <= target;
    if (stopHit) return finish("stop", stop, i - from);
    if (targetHit) return finish("alvo", target, i - from);
  }
  return finish("tempo", bars[last].c, last - from);
}

export function positionSize(
  capital: number,
  riskPct: number,
  entry: number,
  stop: number,
  multiplier = 1,
) {
  const valid = [capital, riskPct, entry, stop, multiplier].every(Number.isFinite)
    && capital > 0 && riskPct > 0 && riskPct <= 100 && entry > 0 && stop > 0 && multiplier > 0;
  const riskCash = valid ? capital * (riskPct / 100) : 0;
  const perUnit = valid ? Math.abs(entry - stop) * multiplier : 0;
  if (perUnit < 1e-9) return { shares: 0, riskCash, perUnit: 0, estimatedRisk: 0 };
  const shares = Math.floor(riskCash / perUnit);
  return { shares, riskCash, perUnit, estimatedRisk: shares * perUnit };
}

/** Stop levels derived from an analysis snapshot. Callers must pass only bars
 * available at the decision timestamp (never the full future series). */
export function stopsFromSnapshot(
  entry: number,
  atrValue: number,
  swingLows: number[],
  swingHighs: number[],
) {
  if (![entry, atrValue, ...swingLows, ...swingHighs].every(Number.isFinite) || entry <= 0 || atrValue < 0) {
    throw new Error("Dados inválidos para calcular stops.");
  }
  const fallbackDistance = Math.max(atrValue * 0.4, entry * 0.002);
  const lastLow = swingLows.length ? swingLows[swingLows.length - 1] : entry - atrValue;
  const lastHigh = swingHighs.length ? swingHighs[swingHighs.length - 1] : entry + atrValue;
  return {
    buyStop: Math.max(Number.EPSILON, Math.min(lastLow - atrValue * 0.15, entry - fallbackDistance)),
    sellStop: Math.max(lastHigh + atrValue * 0.15, entry + fallbackDistance),
  };
}

export type SizeLimits = {
  /** Nocional máximo / capital (1 = sem alavancagem). */
  maxLeverage?: number;
  /** Lote mínimo negociável; quantidade final é múltiplo do lote. */
  lotSize?: number;
  /** Teto absoluto de unidades (ex.: participação no volume). */
  maxUnits?: number;
};

export type CappedSize = ReturnType<typeof positionSize> & {
  riskShares: number;
  cappedBy: "alavancagem" | "volume" | "lote" | null;
};

/** Tamanho por risco fixo com tetos de alavancagem, volume e arredondamento ao lote. */
export function positionSizeCapped(
  capital: number,
  riskPct: number,
  entry: number,
  stop: number,
  multiplier = 1,
  limits: SizeLimits = {},
): CappedSize {
  const base = positionSize(capital, riskPct, entry, stop, multiplier);
  let shares = base.shares;
  let cappedBy: CappedSize["cappedBy"] = null;

  const lev = limits.maxLeverage;
  if (lev != null && Number.isFinite(lev) && lev > 0 && entry > 0 && multiplier > 0) {
    const cap = Math.floor((capital * lev) / (entry * multiplier));
    if (shares > cap) {
      shares = cap;
      cappedBy = "alavancagem";
    }
  }
  const maxUnits = limits.maxUnits;
  if (maxUnits != null && Number.isFinite(maxUnits) && maxUnits >= 0 && shares > maxUnits) {
    shares = Math.floor(maxUnits);
    cappedBy = "volume";
  }
  const lot = Math.max(1, Math.floor(limits.lotSize ?? 1));
  if (lot > 1) {
    const rounded = Math.floor(shares / lot) * lot;
    if (rounded !== shares) {
      shares = rounded;
      cappedBy = cappedBy ?? "lote";
    }
  }
  shares = Math.max(0, shares);
  return { ...base, shares, estimatedRisk: shares * base.perUnit, riskShares: base.shares, cappedBy };
}
