import type { Bar } from "./types.ts";

/** Indicadores causais pré-calculados uma única vez por série (valor em i usa só barras <= i). */
export type IndicatorCache = {
  atr14: Float64Array;
  sma20: Float64Array;
  sma50: Float64Array;
  rsi14: Float64Array;
  volAvg20: Float64Array;
};

const cache = new WeakMap<Bar[], IndicatorCache>();

export function getIndicators(bars: Bar[]): IndicatorCache {
  const hit = cache.get(bars);
  if (hit && hit.atr14.length === bars.length) return hit;
  const built = buildIndicators(bars);
  cache.set(bars, built);
  return built;
}

export function buildIndicators(bars: Bar[]): IndicatorCache {
  const n = bars.length;
  const atr14 = new Float64Array(n).fill(Number.NaN);
  const sma20 = new Float64Array(n).fill(Number.NaN);
  const sma50 = new Float64Array(n).fill(Number.NaN);
  const rsi14 = new Float64Array(n).fill(Number.NaN);
  const volAvg20 = new Float64Array(n).fill(Number.NaN);

  // ATR de Wilder (idêntico a analyze.atr aplicado a bars.slice(0, i + 1)).
  let trSum = 0;
  let atrVal = 0;
  for (let i = 0; i < n; i++) {
    const b = bars[i];
    const tr = i === 0 ? Math.max(0, b.h - b.l) : Math.max(b.h - b.l, Math.abs(b.h - bars[i - 1].c), Math.abs(b.l - bars[i - 1].c));
    if (i < 14) {
      trSum += tr;
      atrVal = trSum / (i + 1);
    } else {
      atrVal = (atrVal * 13 + tr) / 14;
    }
    atr14[i] = atrVal;
  }

  let s20 = 0;
  let s50 = 0;
  let vSum = 0;
  for (let i = 0; i < n; i++) {
    s20 += bars[i].c;
    if (i >= 20) s20 -= bars[i - 20].c;
    if (i >= 19) sma20[i] = s20 / 20;
    s50 += bars[i].c;
    if (i >= 50) s50 -= bars[i - 50].c;
    if (i >= 49) sma50[i] = s50 / 50;
    vSum += bars[i].v;
    if (i >= 20) vSum -= bars[i - 20].v;
    volAvg20[i] = vSum / Math.min(20, i + 1);
  }

  // RSI de Wilder (idêntico a analyze.rsi aplicado a bars.slice(0, i + 1)).
  let ag = 0;
  let al = 0;
  for (let i = 1; i < n; i++) {
    const delta = bars[i].c - bars[i - 1].c;
    const gain = Math.max(0, delta);
    const loss = Math.max(0, -delta);
    if (i <= 14) {
      ag += gain;
      al += loss;
      if (i === 14) {
        ag /= 14;
        al /= 14;
      }
    } else {
      ag = (ag * 13 + gain) / 14;
      al = (al * 13 + loss) / 14;
    }
    if (i >= 14) {
      if (ag === 0 && al === 0) rsi14[i] = 50;
      else if (al === 0) rsi14[i] = 100;
      else if (ag === 0) rsi14[i] = 0;
      else rsi14[i] = 100 - 100 / (1 + ag / al);
    }
  }
  return { atr14, sma20, sma50, rsi14, volAvg20 };
}
