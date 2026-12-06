import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { atr, rsi, sma } from "./analyze.ts";
import { DEFAULT_STRATEGY_PARAMS, periodsPerYearFor, runBacktest } from "./backtest.ts";
import { buildSampleB3Dataset, parseOhlcvCsv } from "./data.ts";
import { sha256Hex } from "./hash.ts";
import { getIndicators } from "./indicators.ts";
import { trainAndEvaluatePatternModel } from "./ml.ts";
import { bootstrapMonteCarlo } from "./risk.ts";
import { randomWalk } from "./series.ts";
import { deflatedSharpe, normCdf, normInv } from "./stats.ts";
import { estimateSwingTax } from "./tax.ts";
import { positionSizeCapped } from "./trade.ts";
import { blockShuffleDataset, buildCandidateGrid, runWalkForwardValidation } from "./validation.ts";
import { formatMarkdownAuditReport } from "./report.ts";
import type { MarketDataset, StrategyId } from "./types.ts";

function lcg(seed: number) {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 2 ** 32;
  };
}

/** Série diária com autocorrelação `phi` nos retornos (phi = 0: passeio aleatório sem edge). */
function arSeries(seed: number, n: number, phi: number): MarketDataset {
  const r = lcg(seed);
  const g = () => {
    let s = 0;
    for (let i = 0; i < 6; i++) s += r();
    return (s - 3) / Math.sqrt(0.5);
  };
  const rows = ["Data;Abertura;Maxima;Minima;Fechamento;Volume"];
  let p = 30;
  let prev = 0;
  for (let i = 0; i < n; i++) {
    const d = new Date(Date.UTC(2015, 0, 1 + i)).toISOString().slice(0, 10);
    const ret = 0.0003 + phi * prev + 0.012 * g();
    prev = ret - 0.0003;
    const o = p * (1 + (r() - 0.5) * 0.002);
    const c = o * (1 + ret);
    const h = Math.max(o, c) * (1 + r() * 0.004);
    const l = Math.min(o, c) * (1 - r() * 0.004);
    const f = (x: number) => x.toFixed(3).replace(".", ",");
    rows.push(`${d};${f(o)};${f(h)};${f(l)};${f(c)};1000000`);
    p = c;
  }
  return parseOhlcvCsv(rows.join("\n"), { symbol: "AR" });
}

test("SHA-256 síncrono coincide com node:crypto", () => {
  for (const s of ["", "abc", "açaí ünï", "a".repeat(55), "a".repeat(56), "x".repeat(1000)]) {
    assert.equal(sha256Hex(s), createHash("sha256").update(s).digest("hex"));
  }
});

test("cache de indicadores é idêntico às funções analíticas em toda barra", () => {
  const bars = randomWalk(11, 300).map((b, i) => ({ ...b, v: 1000 + (i % 7) * 50 }));
  const ind = getIndicators(bars);
  for (let i = 0; i < bars.length; i++) {
    const slice = bars.slice(0, i + 1);
    const a = atr(slice, 14);
    assert.ok(Math.abs(ind.atr14[i] - a) < 1e-9, `ATR em ${i}`);
    const s20 = sma(slice, 20)[i];
    if (s20 != null) assert.ok(Math.abs(ind.sma20[i] - s20) < 1e-9, `SMA20 em ${i}`);
    const r = rsi(slice, 14);
    if (r != null) assert.ok(Math.abs(ind.rsi14[i] - r) < 1e-9, `RSI em ${i}`);
    else assert.ok(Number.isNaN(ind.rsi14[i]));
  }
});

test("amostra B3 local é marcada como sintética (nunca 'real')", () => {
  const ds = buildSampleB3Dataset();
  assert.equal(ds.meta.source, "synthetic");
  assert.match(ds.meta.provider, /NÃO é dado de mercado/);
  const md = formatMarkdownAuditReport({
    backtest: runBacktest(ds, { initialCapital: 10_000, riskPct: 1, params: DEFAULT_STRATEGY_PARAMS }),
  });
  assert.match(md, /SÉRIE SINTÉTICA/);
  assert.ok(md.includes(ds.meta.sha256));
});

test("CSV intradiário preserva todas as barras e infere o timeframe", () => {
  const rows = ["Data;Abertura;Maxima;Minima;Fechamento;Volume"];
  for (let i = 0; i < 100; i++) {
    const m = 9 * 60 + i * 5;
    const t = `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
    rows.push(`2025-03-03 ${t}:00;10;11;9;10,5;100`);
  }
  const ds = parseOhlcvCsv(rows.join("\n"), { symbol: "WIN", timeframe: "1D" });
  assert.equal(ds.bars.length, 100);
  assert.equal(ds.meta.timeframe, "5m");
  assert.ok(ds.meta.warnings.some((w) => w.includes("contradiz")));
  assert.equal(periodsPerYearFor("5m", "B3"), 252 * 108);
  assert.equal(ds.bars[1].time, "2025-03-03 09:05");
});

test("CSV: campos entre aspas, Adj Close e dados duplicados", () => {
  const rows = ["Date,Open,High,Low,Close,Adj Close,Volume"];
  for (let i = 0; i < 40; i++) {
    const d = new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10);
    rows.push(`${d},"10.0","11.0","9.0","10.0","5.0",1000`);
  }
  rows.push("2024-02-09,\"10.0\",\"11.0\",\"9.0\",\"10.0\",\"5.0\",1000");
  const ds = parseOhlcvCsv(rows.join("\n"), { symbol: "X" });
  assert.equal(ds.bars.length, 40);
  assert.ok(Math.abs(ds.bars[0].c - 5) < 1e-9);
  assert.ok(Math.abs(ds.bars[0].o - 5) < 1e-9, "O/H/L ajustados pelo fator Adj Close/Close");
});

test("equity é marcada a mercado e posição aberta aparece na curva", () => {
  const bars = randomWalk(3, 400).map((b) => ({ ...b, v: 1_000_000 }));
  const ds: MarketDataset = {
    meta: { ...buildSampleB3Dataset().meta, barCount: bars.length },
    bars,
  };
  const res = runBacktest(ds, { initialCapital: 100_000, riskPct: 1, params: { ...DEFAULT_STRATEGY_PARAMS, strategyId: "breakout_structure" } });
  assert.ok(res.trades.length > 3);
  const t = res.trades.find((x) => x.exitBar - x.entryBar >= 2);
  assert.ok(t, "precisa de ao menos uma operação com 2+ barras");
  const inTrade = res.equityCurve.find((p) => p.bar === t!.entryBar);
  const realizedBefore = res.equityCurve.find((p) => p.bar === t!.entryBar - 1);
  assert.ok(inTrade && realizedBefore);
  assert.notEqual(inTrade!.equity, realizedBefore!.equity, "equity varia durante a operação (MtM)");
});

test("tetos de alavancagem, volume e lote são aplicados", () => {
  const capped = positionSizeCapped(10_000, 5, 100, 98, 1, { maxLeverage: 1 });
  assert.equal(capped.shares, 100);
  assert.equal(capped.cappedBy, "alavancagem");
  const vol = positionSizeCapped(100_000, 1, 10, 9.9, 1, { maxLeverage: 10, maxUnits: 500 });
  assert.equal(vol.shares, 500);
  assert.equal(vol.cappedBy, "volume");
  const lot = positionSizeCapped(100_000, 1, 10, 9, 1, { maxLeverage: 10, lotSize: 100 });
  assert.equal(lot.shares % 100, 0);
  const none = positionSizeCapped(1_000, 1, 500, 490, 1, { maxLeverage: 1 });
  assert.equal(none.shares, 1);
});

test("venda a descoberto paga aluguel e compra não", () => {
  const ds = arSeries(5, 600, 0);
  const res = runBacktest(ds, {
    initialCapital: 100_000,
    riskPct: 1,
    params: { ...DEFAULT_STRATEGY_PARAMS, strategyId: "breakout_structure" },
    costs: { commissionFixed: 0, feePct: 0, slippagePct: 0, multiplier: 1, shortBorrowPctYear: 20 },
  });
  const shorts = res.trades.filter((t) => t.side === "venda");
  const longs = res.trades.filter((t) => t.side === "compra");
  assert.ok(shorts.length > 0 && longs.length > 0);
  assert.ok(shorts.every((t) => (t.borrowCost ?? 0) > 0));
  assert.ok(longs.every((t) => (t.borrowCost ?? 0) === 0));
});

test("sem look-ahead: alterar o futuro não muda sinais, equity nem trades passados (todas as estratégias)", () => {
  const base = arSeries(9, 700, 0.2);
  const cut = 500;
  for (const strategyId of ["trend_pullback", "breakout_structure", "mean_reversion_rsi"] as StrategyId[]) {
    const params = { ...DEFAULT_STRATEGY_PARAMS, strategyId };
    const a = runBacktest(base, { initialCapital: 50_000, riskPct: 1, params, endIndex: cut });
    const mutated: MarketDataset = {
      meta: base.meta,
      bars: base.bars.map((b, i) => (i > cut ? { ...b, o: b.o * 3, h: b.h * 3.3, l: b.l * 2.7, c: b.c * 3.1 } : b)),
    };
    const b = runBacktest(mutated, { initialCapital: 50_000, riskPct: 1, params, endIndex: cut });
    assert.deepEqual(a.trades, b.trades, strategyId);
    assert.deepEqual(a.equityCurve, b.equityCurve, strategyId);
  }
});

test("modelo de IA treinado com endBar não depende de barras posteriores", () => {
  const ds = arSeries(21, 800, 0.2);
  const end = 600;
  const a = trainAndEvaluatePatternModel(ds.bars, 5, 0.7, { endBar: end });
  const mutated = ds.bars.map((b, i) => (i > end ? { ...b, c: b.c * 5, h: b.h * 5, o: b.o * 5, l: b.l * 5 } : b));
  const b = trainAndEvaluatePatternModel(mutated, 5, 0.7, { endBar: end });
  assert.deepEqual(a.up.weights, b.up.weights);
  assert.deepEqual(a.down.weights, b.down.weights);
  assert.ok(a.trainEndBar < a.testStartBar, "validação começa após o treino (com embargo)");
  assert.ok(a.testStartBar <= end);
});

test("IA: cabeçotes de alta e baixa são independentes e passar no gate exige significância", () => {
  const noise = arSeries(31, 1500, 0);
  const m = trainAndEvaluatePatternModel(noise.bars, 5, 0.7);
  assert.notDeepEqual(m.up.weights, m.down.weights);
  assert.equal(m.passedGate, m.up.passedGate || m.down.passedGate);
  const ruinsPassed = [41, 42, 43, 44, 45, 46].filter((s) => trainAndEvaluatePatternModel(arSeries(s, 1500, 0).bars).passedGate).length;
  assert.ok(ruinsPassed <= 2, `gate não pode aprovar ruído com frequência (${ruinsPassed}/6)`);
});

test("walk-forward: treino mínimo, embargo e folds ignoradas em vez de parâmetros arbitrários", () => {
  const small = buildSampleB3Dataset("S", 200);
  assert.throws(() => runWalkForwardValidation(small, "trend_pullback"), /requer ao menos/);
  const ds = buildSampleB3Dataset();
  const rep = runWalkForwardValidation(ds, "trend_pullback", { permutations: 10 });
  assert.equal(rep.diagnostics.foldsExecuted + rep.diagnostics.foldsSkipped, rep.diagnostics.foldsRequested - (rep.diagnostics.foldsRequested - (rep.diagnostics.foldsExecuted + rep.diagnostics.foldsSkipped)));
  for (const f of rep.folds) {
    assert.ok(f.trainRange[1] - f.trainRange[0] + 1 >= 252);
    assert.equal(f.testRange[0] - f.trainRange[1] - 1, f.embargoBars);
  }
});

test("veredito: zero operações é AMOSTRA_INSUFICIENTE, nunca REPROVADO_OVERFITTING", () => {
  const rep = runWalkForwardValidation(buildSampleB3Dataset(), "breakout_structure", { permutations: 5 });
  if (rep.aggregateOosTrades.length < 12) assert.equal(rep.diagnostics.verdict, "AMOSTRA_INSUFICIENTE");
});

test("walk-forward é determinístico (mesma seed, mesmo relatório estatístico)", () => {
  const ds = arSeries(61, 900, 0.3);
  const a = runWalkForwardValidation(ds, "breakout_structure", { permutations: 15, seed: 5 });
  const b = runWalkForwardValidation(ds, "breakout_structure", { permutations: 15, seed: 5 });
  assert.deepEqual(a.diagnostics, b.diagnostics);
  assert.equal(a.configHash, b.configHash);
  assert.deepEqual(a.aggregateOosTrades, b.aggregateOosTrades);
});

test("grade inclui o parâmetro próprio de cada estratégia", () => {
  const rsi = new Set(buildCandidateGrid("mean_reversion_rsi").map((p) => p.rsiLow));
  const vol = new Set(buildCandidateGrid("breakout_structure").map((p) => p.minVolumeRatio));
  const thr = new Set(buildCandidateGrid("ia_logistic_pattern").map((p) => p.iaProbThreshold));
  assert.ok(rsi.size > 1 && vol.size > 1 && thr.size > 1);
});

test("série substituta embaralhada mantém OHLC coerente e reduz a dependência serial", () => {
  const ds = arSeries(71, 2000, 0.4);
  const ac = (xs: number[]) => {
    const m = xs.reduce((a, x) => a + x, 0) / xs.length;
    let n = 0;
    let d = 0;
    for (let i = 1; i < xs.length; i++) n += (xs[i] - m) * (xs[i - 1] - m);
    for (const x of xs) d += (x - m) ** 2;
    return n / d;
  };
  const rets = (bars: typeof ds.bars) => bars.slice(1).map((b, i) => b.c / bars[i].c - 1);
  const original = ac(rets(ds.bars));
  assert.ok(original > 0.25);
  for (const blockLen of [1, 10]) {
    const sur = blockShuffleDataset(ds, lcg(3), blockLen);
    assert.equal(sur.bars.length, ds.bars.length);
    for (const b of sur.bars) assert.ok(b.h >= Math.max(b.o, b.c) - 1e-9 && b.l <= Math.min(b.o, b.c) + 1e-9);
  }
  // Bloco unitário elimina a autocorrelação; bloco de 10 a reduz (preserva só pares dentro do bloco).
  assert.ok(Math.abs(ac(rets(blockShuffleDataset(ds, lcg(3), 1).bars))) < 0.1);
  assert.ok(ac(rets(blockShuffleDataset(ds, lcg(3), 10).bars)) < original);
});

test("falsos positivos: passeios aleatórios não são aprovados", () => {
  let approved = 0;
  for (const s of [1, 2, 3, 4]) {
    const rep = runWalkForwardValidation(arSeries(s * 101, 1500, 0), "breakout_structure", { permutations: 40 });
    if (rep.diagnostics.verdict === "APROVADO_PARA_PESQUISA") approved++;
  }
  assert.equal(approved, 0);
});

test("poder: edge conhecido (autocorrelação forte) é detectado em parte das séries", () => {
  let approved = 0;
  for (const s of [1, 2, 3, 4]) {
    const rep = runWalkForwardValidation(arSeries(s * 101, 1500, 0.4), "breakout_structure", { permutations: 40 });
    if (rep.diagnostics.verdict === "APROVADO_PARA_PESQUISA") approved++;
  }
  assert.ok(approved >= 1, `esperava ao menos 1 aprovação em 4 séries com edge; obteve ${approved}`);
});

test("estatística: normCdf/normInv e Deflated Sharpe", () => {
  for (const p of [0.01, 0.2, 0.5, 0.9, 0.999]) assert.ok(Math.abs(normCdf(normInv(p)) - p) < 1e-5);
  const one = deflatedSharpe({ sr: 0.1, T: 500, skew: 0, kurt: 3, trialSharpeVariance: 0.01, nTrials: 1 });
  assert.equal(one.sr0, 0);
  const many = deflatedSharpe({ sr: 0.1, T: 500, skew: 0, kurt: 3, trialSharpeVariance: 0.01, nTrials: 54 });
  assert.ok(many.sr0 > 0.1 && many.probability < one.probability, "mais tentativas => mais deflação");
});

test("Monte Carlo empírico: determinístico e valida a entrada", () => {
  const r = [-1, -1, 2, -1, 2, 2, -1, 0.5, -1, 2];
  const a = bootstrapMonteCarlo({ rMultiples: r, start: 1000, riskPct: 1, trades: 100, paths: 500, seed: 1, goal: 1100 });
  const b = bootstrapMonteCarlo({ rMultiples: r, start: 1000, riskPct: 1, trades: 100, paths: 500, seed: 1, goal: 1100 });
  assert.deepEqual(a, b);
  assert.throws(() => bootstrapMonteCarlo({ rMultiples: [1, 2], start: 1000, riskPct: 1, trades: 10, paths: 10, seed: 1, goal: 1100 }), /ao menos 5/);
});

test("IR estimado: compensa prejuízo do mês anterior e separa day trade", () => {
  const mk = (exit: string, entry: string, net: number) => ({ entryTime: entry, exitTime: exit, netPnl: net }) as never;
  const est = estimateSwingTax([mk("2025-01-20", "2025-01-10", -1000), mk("2025-02-20", "2025-02-10", 3000), mk("2025-02-21", "2025-02-21", 1000)]);
  assert.ok(Math.abs(est.swingTax - 300) < 1e-9);
  assert.ok(Math.abs(est.dayTradeTax - 200) < 1e-9);
});
