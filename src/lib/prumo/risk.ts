import { mulberry32 } from "./series.ts";

export type PathSummary = {
  median: number;
  p10: number;
  p90: number;
  reached: number;
  halved: number;
  medianMaxDrawdownPct: number;
  expectedR: number;
  bins: { label: string; n: number }[];
};

export type MonteCarloInput = {
  start: number;
  winRate: number;
  payoffR: number;
  riskPct: number;
  trades: number;
  paths: number;
  seed: number;
  goal: number;
};

function validate(input: MonteCarloInput) {
  if (![input.start, input.winRate, input.payoffR, input.riskPct, input.trades, input.paths, input.seed, input.goal].every(Number.isFinite)) {
    throw new Error("Parâmetros da simulação devem ser números finitos.");
  }
  if (input.start <= 0 || input.goal <= 0) throw new Error("Capital inicial e objetivo devem ser maiores que zero.");
  if (input.winRate < 0 || input.winRate > 100) throw new Error("Taxa de acerto deve ficar entre 0 e 100%.");
  if (input.payoffR <= 0) throw new Error("Relação retorno/risco deve ser maior que zero.");
  if (input.riskPct <= 0 || input.riskPct > 100) throw new Error("Risco por operação deve ficar entre 0 e 100%.");
  if (!Number.isInteger(input.trades) || input.trades < 1 || input.trades > 100_000) throw new Error("Número de operações inválido (1 a 100.000).");
  if (!Number.isInteger(input.paths) || input.paths < 1 || input.paths > 100_000) throw new Error("Número de caminhos inválido (1 a 100.000).");
}

/** Fixed-fractional Monte Carlo. Assumes independent, identically distributed
 * binary outcomes; it is a scenario model, not a market forecast. */
export function monteCarlo(input: MonteCarloInput): PathSummary {
  validate(input);
  const rand = mulberry32(input.seed);
  const finals: number[] = [];
  const drawdowns: number[] = [];
  let reached = 0;
  let halved = 0;
  const winP = input.winRate / 100;
  const risk = input.riskPct / 100;
  const payoff = input.payoffR;
  const expectedR = winP * payoff - (1 - winP);

  for (let p = 0; p < input.paths; p++) {
    let equity = input.start;
    let peak = equity;
    let maxDrawdown = 0;
    let hitGoal = equity >= input.goal;
    let hitHalf = false;
    for (let t = 0; t < input.trades; t++) {
      equity *= 1 + (rand() < winP ? risk * payoff : -risk);
      if (!Number.isFinite(equity)) equity = Number.MAX_VALUE;
      peak = Math.max(peak, equity);
      if (peak > 0) maxDrawdown = Math.max(maxDrawdown, (peak - equity) / peak);
      if (equity >= input.goal) hitGoal = true;
      if (equity <= input.start * 0.5) hitHalf = true;
    }
    finals.push(equity);
    drawdowns.push(maxDrawdown * 100);
    if (hitGoal) reached++;
    if (hitHalf) halved++;
  }

  finals.sort((a, b) => a - b);
  drawdowns.sort((a, b) => a - b);
  const quantile = (values: number[], q: number) => values[Math.min(values.length - 1, Math.floor(q * (values.length - 1)))] ?? 0;
  const edges = [0, 0.5, 1, 2, 5, 10, 50, Infinity];
  const names = ["<0,5×", "0,5–1×", "1–2×", "2–5×", "5–10×", "10–50×", "≥50×"];
  const counts = names.map(() => 0);
  for (const equity of finals) {
    const multiple = equity / input.start;
    const idx = edges.slice(1).findIndex((edge) => multiple < edge);
    counts[idx < 0 ? counts.length - 1 : idx]++;
  }
  return {
    median: quantile(finals, 0.5),
    p10: quantile(finals, 0.1),
    p90: quantile(finals, 0.9),
    reached,
    halved,
    medianMaxDrawdownPct: quantile(drawdowns, 0.5),
    expectedR,
    bins: names.map((label, i) => ({ label, n: counts[i] })),
  };
}

export function winsToMultiple(multiple: number, gainPct: number) {
  if (!Number.isFinite(multiple) || !Number.isFinite(gainPct) || multiple <= 0 || gainPct <= 0) return Infinity;
  if (multiple <= 1) return 0;
  return Math.ceil(Math.log(multiple) / Math.log(1 + gainPct));
}

export type BootstrapInput = {
  /** Resultados líquidos por operação em múltiplos de R (ex.: trades OOS). */
  rMultiples: number[];
  start: number;
  riskPct: number;
  trades: number;
  paths: number;
  seed: number;
  goal: number;
  /** Tamanho do bloco de reamostragem (preserva sequências de perdas/ganhos). Padrão 3. */
  blockLen?: number;
};

/**
 * Monte Carlo empírico: reamostra (em blocos) a distribuição REAL de R-multiples em vez de
 * assumir acerto/payoff fixos e independentes. Continua sendo cenário, não previsão: a amostra
 * de origem pode não representar o futuro.
 */
export function bootstrapMonteCarlo(input: BootstrapInput): PathSummary {
  const r = input.rMultiples.filter(Number.isFinite);
  if (r.length < 5) throw new Error("Bootstrap requer ao menos 5 operações (R-multiples) de origem.");
  if (!(input.start > 0) || !(input.goal > 0)) throw new Error("Capital inicial e objetivo devem ser maiores que zero.");
  if (!(input.riskPct > 0 && input.riskPct <= 100)) throw new Error("Risco por operação deve ficar entre 0 e 100%.");
  if (!Number.isInteger(input.trades) || input.trades < 1 || input.trades > 100_000) throw new Error("Número de operações inválido (1 a 100.000).");
  if (!Number.isInteger(input.paths) || input.paths < 1 || input.paths > 100_000) throw new Error("Número de caminhos inválido (1 a 100.000).");

  const rand = mulberry32(input.seed);
  const block = Math.max(1, Math.min(r.length, Math.floor(input.blockLen ?? 3)));
  const risk = input.riskPct / 100;
  const finals: number[] = [];
  const drawdowns: number[] = [];
  let reached = 0;
  let halved = 0;

  for (let p = 0; p < input.paths; p++) {
    let equity = input.start;
    let peak = equity;
    let maxDrawdown = 0;
    let hitGoal = equity >= input.goal;
    let hitHalf = false;
    let t = 0;
    while (t < input.trades) {
      const s0 = Math.floor(rand() * r.length);
      for (let j = 0; j < block && t < input.trades; j++, t++) {
        equity *= Math.max(0, 1 + risk * r[(s0 + j) % r.length]);
        peak = Math.max(peak, equity);
        if (peak > 0) maxDrawdown = Math.max(maxDrawdown, (peak - equity) / peak);
        if (equity >= input.goal) hitGoal = true;
        if (equity <= input.start * 0.5) hitHalf = true;
      }
    }
    finals.push(equity);
    drawdowns.push(maxDrawdown * 100);
    if (hitGoal) reached++;
    if (hitHalf) halved++;
  }

  finals.sort((a, b) => a - b);
  drawdowns.sort((a, b) => a - b);
  const q = (v: number[], x: number) => v[Math.min(v.length - 1, Math.floor(x * (v.length - 1)))] ?? 0;
  const edges = [0.5, 1, 2, 5, 10, 50, Infinity];
  const names = ["<0,5×", "0,5–1×", "1–2×", "2–5×", "5–10×", "10–50×", "≥50×"];
  const counts = names.map(() => 0);
  for (const e of finals) {
    const idx = edges.findIndex((edge) => e / input.start < edge);
    counts[idx < 0 ? counts.length - 1 : idx]++;
  }
  return {
    median: q(finals, 0.5),
    p10: q(finals, 0.1),
    p90: q(finals, 0.9),
    reached,
    halved,
    medianMaxDrawdownPct: q(drawdowns, 0.5),
    expectedR: r.reduce((a, b) => a + b, 0) / r.length,
    bins: names.map((label, i) => ({ label, n: counts[i] })),
  };
}
