import { mulberry32 } from "./series.ts";

export function mean(xs: ArrayLike<number>): number {
  const n = xs.length;
  if (n === 0) return 0;
  let s = 0;
  for (let i = 0; i < n; i++) s += xs[i];
  return s / n;
}

export function stdDev(xs: ArrayLike<number>): number {
  const n = xs.length;
  if (n < 2) return 0;
  const m = mean(xs);
  let s = 0;
  for (let i = 0; i < n; i++) s += (xs[i] - m) ** 2;
  return Math.sqrt(s / (n - 1));
}

export function skewness(xs: ArrayLike<number>): number {
  const n = xs.length;
  if (n < 3) return 0;
  const m = mean(xs);
  const sd = Math.sqrt(xs.length > 0 ? Array.from(xs).reduce((a, x) => a + (x - m) ** 2, 0) / n : 0);
  if (sd < 1e-15) return 0;
  return Array.from(xs).reduce((a, x) => a + ((x - m) / sd) ** 3, 0) / n;
}

/** Curtose bruta (normal = 3). */
export function kurtosis(xs: ArrayLike<number>): number {
  const n = xs.length;
  if (n < 4) return 3;
  const m = mean(xs);
  const sd = Math.sqrt(Array.from(xs).reduce((a, x) => a + (x - m) ** 2, 0) / n);
  if (sd < 1e-15) return 3;
  return Array.from(xs).reduce((a, x) => a + ((x - m) / sd) ** 4, 0) / n;
}

/** CDF normal (Abramowitz–Stegun 7.1.26 via erf, erro < 1,5e-7). */
export function normCdf(x: number): number {
  const sign = x < 0 ? -1 : 1;
  const z = Math.abs(x) / Math.SQRT2;
  const t = 1 / (1 + 0.3275911 * z);
  const y =
    1 -
    ((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) *
      t *
      Math.exp(-z * z);
  return 0.5 * (1 + sign * y);
}

/** Inversa da CDF normal (algoritmo de Acklam). */
export function normInv(p: number): number {
  if (!(p > 0 && p < 1)) return p <= 0 ? -Infinity : Infinity;
  const a = [-3.969683028665376e1, 2.209460984245205e2, -2.759285104469687e2, 1.38357751867269e2, -3.066479806614716e1, 2.506628277459239];
  const b = [-5.447609879822406e1, 1.615858368580409e2, -1.556989798598866e2, 6.680131188771972e1, -1.328068155288572e1];
  const c = [-7.784894002430293e-3, -3.223964580411365e-1, -2.400758277161838, -2.549732539343734, 4.374664141464968, 2.938163982698783];
  const d = [7.784695709041462e-3, 3.224671290700398e-1, 2.445134137142996, 3.754408661907416];
  const plow = 0.02425;
  if (p < plow) {
    const q = Math.sqrt(-2 * Math.log(p));
    return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1);
  }
  if (p > 1 - plow) {
    const q = Math.sqrt(-2 * Math.log(1 - p));
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1);
  }
  const q = p - 0.5;
  const r = q * q;
  return ((((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q) / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1);
}

const EULER_GAMMA = 0.5772156649015329;

/**
 * Deflated Sharpe Ratio (Bailey & López de Prado, 2014). Todas as grandezas em
 * unidades POR PERÍODO (não anualizadas).
 * - sr: Sharpe observado; T: nº de observações; skew/kurt: momentos dos retornos (kurt bruta).
 * - trialSharpeVariance: variância dos Sharpes entre as tentativas; nTrials: nº de tentativas.
 * Retorna sr0 (Sharpe esperado do melhor de N tentativas sem skill) e a probabilidade DSR.
 */
export function deflatedSharpe(input: {
  sr: number;
  T: number;
  skew: number;
  kurt: number;
  trialSharpeVariance: number;
  nTrials: number;
}): { sr0: number; probability: number } {
  const { sr, T, skew, kurt, trialSharpeVariance, nTrials } = input;
  const N = Math.max(1, Math.floor(nTrials));
  const sr0 =
    N > 1 && trialSharpeVariance > 0
      ? Math.sqrt(trialSharpeVariance) *
        ((1 - EULER_GAMMA) * normInv(1 - 1 / N) + EULER_GAMMA * normInv(1 - 1 / (N * Math.E)))
      : 0;
  if (T < 3) return { sr0, probability: 0 };
  const denom = 1 - skew * sr + ((kurt - 1) / 4) * sr * sr;
  if (!(denom > 1e-9)) return { sr0, probability: 0 };
  const z = ((sr - sr0) * Math.sqrt(T - 1)) / Math.sqrt(denom);
  return { sr0, probability: normCdf(z) };
}

/** Bootstrap em blocos circulares; devolve IC (1-alpha) de uma estatística. */
export function blockBootstrapCI(
  values: ArrayLike<number>,
  stat: (sample: Float64Array) => number,
  opts: { blockLen?: number; iters?: number; seed?: number; alpha?: number } = {},
): [number, number] {
  const n = values.length;
  if (n < 5) return [Number.NaN, Number.NaN];
  const block = Math.max(1, Math.min(n, Math.floor(opts.blockLen ?? 1)));
  const iters = opts.iters ?? 500;
  const alpha = opts.alpha ?? 0.05;
  const rand = mulberry32(opts.seed ?? 12345);
  const sample = new Float64Array(n);
  const results: number[] = [];
  for (let it = 0; it < iters; it++) {
    let k = 0;
    while (k < n) {
      const start = Math.floor(rand() * n);
      for (let j = 0; j < block && k < n; j++) sample[k++] = values[(start + j) % n];
    }
    results.push(stat(sample));
  }
  results.sort((x, y) => x - y);
  const lo = results[Math.floor((alpha / 2) * (iters - 1))];
  const hi = results[Math.ceil((1 - alpha / 2) * (iters - 1))];
  return [lo, hi];
}

/** Sharpe por período (média/desvio) de uma série de retornos. */
export function periodSharpe(returns: ArrayLike<number>): number {
  const sd = stdDev(returns);
  return sd > 1e-12 ? mean(returns) / sd : 0;
}
