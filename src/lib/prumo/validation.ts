import { computeMetrics, DEFAULT_COSTS_B3, periodsPerYearFor, runBacktest } from "./backtest.ts";
import { assertNotBrowserFrontend } from "./governance.ts";
import { ENGINE_VERSION, sha256Hex } from "./hash.ts";
import { trainAndEvaluatePatternModel } from "./ml.ts";
import { mulberry32 } from "./series.ts";
import { blockBootstrapCI, deflatedSharpe, kurtosis, mean, periodSharpe, skewness, stdDev } from "./stats.ts";
import type {
  BacktestTrade,
  Bar,
  CostModel,
  EquityPoint,
  IAPatternEvaluation,
  MarketDataset,
  OverfitDiagnostics,
  PerformanceMetrics,
  SkippedFold,
  StrategyId,
  StrategyParams,
  WalkForwardFold,
  WalkForwardReport,
} from "./types.ts";

export const MIN_OOS_TRADES = 30;
export const MIN_SHARPE_RETENTION = 0.45;
export const MAX_PERMUTATION_P = 0.05;
export const MIN_DSR_PROBABILITY = 0.95;
const IA_MIN_TRAIN_BARS = 400;

type Candidate = { params: StrategyParams; idx: number[] };

/** Grade por estratégia: stop, alvo, prazo e o parâmetro próprio da estratégia (4 dimensões). */
export function buildCandidateGridIndexed(strategyId: StrategyId): Candidate[] {
  const stops = [1.4, 1.8, 2.3];
  const payoffs = [1.6, 2.0, 2.6];
  const maxBarsList = [14, 22];
  const base: StrategyParams = {
    strategyId,
    atrStopMult: 1.8,
    payoffR: 2.0,
    maxBars: 20,
    rsiLow: 32,
    rsiHigh: 68,
    minVolumeRatio: 1.0,
    iaProbThreshold: 0.56,
  };
  const specific: { values: number[]; apply: (p: StrategyParams, v: number) => void } =
    strategyId === "trend_pullback"
      ? { values: [62, 68, 74], apply: (p, v) => ((p.rsiHigh = v), (p.rsiLow = 100 - v)) }
      : strategyId === "mean_reversion_rsi"
        ? { values: [25, 32, 38], apply: (p, v) => ((p.rsiLow = v), (p.rsiHigh = 100 - v)) }
        : strategyId === "breakout_structure"
          ? { values: [0.8, 1.0, 1.3], apply: (p, v) => (p.minVolumeRatio = v) }
          : { values: [0.54, 0.56, 0.6], apply: (p, v) => (p.iaProbThreshold = v) };

  const grid: Candidate[] = [];
  stops.forEach((atrStopMult, a) =>
    payoffs.forEach((payoffR, b) =>
      maxBarsList.forEach((maxBars, c) =>
        specific.values.forEach((sv, d) => {
          const params = { ...base, atrStopMult, payoffR, maxBars };
          specific.apply(params, sv);
          grid.push({ params, idx: [a, b, c, d] });
        }),
      ),
    ),
  );
  return grid;
}

export function buildCandidateGrid(strategyId: StrategyId): StrategyParams[] {
  return buildCandidateGridIndexed(strategyId).map((c) => c.params);
}

function robustObjective(sharpe: number, expectancyR: number, trades: number, maxDdPct: number, minTrades: number): number {
  if (trades < minTrades) return Number.NEGATIVE_INFINITY;
  const samplePenalty = Math.min(1, trades / 20);
  return (sharpe * 0.6 + expectancyR * 1.4 - maxDdPct * 0.02) * samplePenalty;
}

export type WalkForwardOptions = {
  folds?: number;
  initialCapital?: number;
  riskPct?: number;
  costs?: CostModel;
  seed?: number;
  /** Nº de séries substitutas para o teste de permutação ANINHADO (repete otimização + OOS em cada uma). */
  permutations?: number;
  /** Barras mínimas de treino da 1ª fold (a estratégia IA exige ao menos 400). Padrão 252. */
  minTrainBars?: number;
  /** Barras mínimas por janela de teste. Padrão 40. */
  minTestBars?: number;
  /** Barras ignoradas entre fim do treino e início do teste (evita vazamento por rótulos/indicadores). Padrão 5. */
  embargoBars?: number;
  windowMode?: "anchored" | "rolling";
  rollingTrainBars?: number;
  /** Operações mínimas para um candidato ser elegível no treino. Padrão 6. */
  minTradesPerCandidate?: number;
  /** Tamanho do bloco do embaralhamento de barras no teste de permutação. Padrão 10. */
  permutationBlock?: number;
  /** Nº de estratégias comparadas no laboratório; o DSR conta candidatos × estratégias (seleção entre famílias). Padrão 4. */
  strategyFamilySize?: number;
};

type ResolvedCfg = Required<Omit<WalkForwardOptions, "costs" | "folds" | "permutations" | "seed" | "strategyFamilySize">> & {
  costs: CostModel;
  folds: number;
};

type Range = { trainStart: number; trainEnd: number; testStart: number; testEnd: number };

function buildLayout(total: number, strategyId: StrategyId, cfg: ResolvedCfg): Range[] {
  const minTrain = strategyId === "ia_logistic_pattern" ? Math.max(cfg.minTrainBars, IA_MIN_TRAIN_BARS) : cfg.minTrainBars;
  const available = total - minTrain - cfg.embargoBars;
  const nFolds = Math.min(cfg.folds, Math.floor(available / cfg.minTestBars));
  if (nFolds < 1) {
    throw new Error(
      `Walk-Forward requer ao menos ${minTrain + cfg.embargoBars + cfg.minTestBars} barras para esta estratégia (treino mínimo ${minTrain} + embargo ${cfg.embargoBars} + teste ${cfg.minTestBars}); atual: ${total}.`,
    );
  }
  const block = Math.floor(available / nFolds);
  const layout: Range[] = [];
  for (let f = 0; f < nFolds; f++) {
    const trainEnd = minTrain - 1 + f * block;
    const testStart = trainEnd + 1 + cfg.embargoBars;
    const testEnd = f === nFolds - 1 ? total - 1 : testStart + block - 1;
    const trainStart = cfg.windowMode === "rolling" ? Math.max(0, trainEnd - cfg.rollingTrainBars + 1) : 0;
    layout.push({ trainStart, trainEnd, testStart, testEnd });
  }
  return layout;
}

type CoreResult = {
  folds: WalkForwardFold[];
  skipped: SkippedFold[];
  equity: EquityPoint[];
  trades: BacktestTrade[];
  metrics: PerformanceMetrics;
  isSharpeSum: number;
  oosSharpeSum: number;
  isExpSum: number;
  oosExpSum: number;
  positiveSum: number;
  executed: number;
  trialVariances: number[];
};

function walkForwardCore(dataset: MarketDataset, strategyId: StrategyId, cfg: ResolvedCfg, layout: Range[]): CoreResult {
  const bars = dataset.bars;
  const ppy = periodsPerYearFor(dataset.meta.timeframe, dataset.meta.market);
  const candidates = buildCandidateGridIndexed(strategyId);
  const timeOf = (i: number) => bars[i].time ?? String(i);

  const folds: WalkForwardFold[] = [];
  const skipped: SkippedFold[] = [];
  const trades: BacktestTrade[] = [];
  const equity: EquityPoint[] = [];
  let runningCapital = cfg.initialCapital;
  let peakOos = cfg.initialCapital;
  let isSharpeSum = 0;
  let oosSharpeSum = 0;
  let isExpSum = 0;
  let oosExpSum = 0;
  let positiveSum = 0;
  const trialVariances: number[] = [];

  const flatTestRange = (r: Range) => {
    for (let b = r.testStart; b <= r.testEnd; b++) {
      equity.push({ bar: b, time: timeOf(b), equity: runningCapital, drawdownPct: peakOos > 0 ? ((peakOos - runningCapital) / peakOos) * 100 : 0 });
    }
  };

  layout.forEach((r, f) => {
    const testDates: [string, string] = [timeOf(r.testStart), timeOf(r.testEnd)];
    let iaModel: IAPatternEvaluation | null = null;
    if (strategyId === "ia_logistic_pattern") {
      iaModel = trainAndEvaluatePatternModel(bars, 5, 0.7, { endBar: r.trainEnd });
      if (!iaModel.passedGate) {
        skipped.push({ fold: f + 1, testDates, reason: `Modelo IA não passou no gate OOS interno. ${iaModel.gateReason}` });
        flatTestRange(r);
        return;
      }
    }

    const scored = candidates.map((c) => {
      const res = runBacktest(dataset, {
        initialCapital: cfg.initialCapital,
        riskPct: cfg.riskPct,
        params: c.params,
        costs: cfg.costs,
        startIndex: r.trainStart,
        endIndex: r.trainEnd,
        iaModel,
      });
      const m = res.metrics;
      return { c, res, raw: robustObjective(m.sharpeRatio, m.expectancyR, m.totalTrades, m.maxDrawdownPct, cfg.minTradesPerCandidate) };
    });

    const valid = scored.filter((s) => Number.isFinite(s.raw));
    if (valid.length === 0) {
      skipped.push({
        fold: f + 1,
        testDates,
        reason: `Nenhum candidato atingiu ${cfg.minTradesPerCandidate} operações no treino (${r.trainEnd - r.trainStart + 1} barras): fold ignorada em vez de escolher parâmetros arbitrários.`,
      });
      flatTestRange(r);
      return;
    }

    const trialSharpes = valid.map((s) => s.res.metrics.sharpeRatio / Math.sqrt(ppy));
    if (trialSharpes.length >= 2) trialVariances.push(stdDev(trialSharpes) ** 2);

    const smoothed = valid.map((item) => {
      const neighbors = valid.filter(
        (o) => o !== item && o.c.idx.every((v, k) => Math.abs(v - item.c.idx[k]) <= 1),
      );
      const neighborMean = neighbors.length > 0 ? mean(neighbors.map((n) => n.raw)) : item.raw;
      return { ...item, robustScore: item.raw * 0.55 + neighborMean * 0.45 };
    });
    smoothed.sort((a, b) => b.robustScore - a.robustScore);
    const winner = smoothed[0];
    positiveSum += scored.filter((s) => s.res.metrics.expectancyR > 0).length / scored.length;

    const oosRes = runBacktest(dataset, {
      initialCapital: runningCapital,
      riskPct: cfg.riskPct,
      params: winner.c.params,
      costs: cfg.costs,
      startIndex: r.testStart,
      endIndex: r.testEnd,
      iaModel,
    });
    runningCapital = oosRes.finalCapital;
    isSharpeSum += winner.res.metrics.sharpeRatio;
    oosSharpeSum += oosRes.metrics.sharpeRatio;
    isExpSum += winner.res.metrics.expectancyR;
    oosExpSum += oosRes.metrics.expectancyR;

    for (const t of oosRes.trades) trades.push({ ...t, id: trades.length + 1 });
    for (const pt of oosRes.equityCurve) {
      peakOos = Math.max(peakOos, pt.equity);
      equity.push({ ...pt, drawdownPct: peakOos > 0 ? ((peakOos - pt.equity) / peakOos) * 100 : 0 });
    }

    folds.push({
      fold: f + 1,
      trainRange: [r.trainStart, r.trainEnd],
      testRange: [r.testStart, r.testEnd],
      trainDates: [timeOf(r.trainStart), timeOf(r.trainEnd)],
      testDates,
      chosenParams: winner.c.params,
      embargoBars: cfg.embargoBars,
      iaGatePassed: iaModel ? iaModel.passedGate : undefined,
      inSampleMetrics: winner.res.metrics,
      outOfSampleMetrics: oosRes.metrics,
      oosTrades: oosRes.trades,
    });
  });

  const oosBars = bars.slice(layout[0].testStart);
  const barsInMarket = trades.reduce((acc, t) => acc + (t.exitBar - t.entryBar + 1), 0);
  const metrics = computeMetrics(equity, trades, cfg.initialCapital, oosBars, barsInMarket, ppy);
  return { folds, skipped, equity, trades, metrics, isSharpeSum, oosSharpeSum, isExpSum, oosExpSum, positiveSum, executed: folds.length, trialVariances };
}

/**
 * Série substituta: mantém a distribuição de barras (gap, amplitude, volume) mas destrói a
 * dependência serial embaralhando blocos de barras relativas. Preserva coerência OHLC.
 */
export function blockShuffleDataset(dataset: MarketDataset, rand: () => number, blockLen = 10): MarketDataset {
  const src = dataset.bars;
  const n = src.length;
  type Rel = { gap: number; hr: number; lr: number; cr: number; v: number };
  const rel: Rel[] = [];
  for (let i = 1; i < n; i++) {
    const b = src[i];
    rel.push({ gap: b.o / src[i - 1].c, hr: b.h / b.o, lr: b.l / b.o, cr: b.c / b.o, v: b.v });
  }
  const blocks: Rel[][] = [];
  for (let i = 0; i < rel.length; i += blockLen) blocks.push(rel.slice(i, i + blockLen));
  for (let i = blocks.length - 1; i > 0; i--) {
    const j = Math.floor(rand() * (i + 1));
    [blocks[i], blocks[j]] = [blocks[j], blocks[i]];
  }
  const out: Bar[] = [{ ...src[0] }];
  let prevC = src[0].c;
  let k = 1;
  for (const blk of blocks) {
    for (const r of blk) {
      const o = prevC * r.gap;
      const c = o * r.cr;
      out.push({ t: k, time: src[k].time, o, h: Math.max(o * r.hr, o, c), l: Math.min(o * r.lr, o, c), c, v: r.v });
      prevC = c;
      k++;
    }
  }
  return { meta: dataset.meta, bars: out };
}

function barReturns(equity: EquityPoint[]): number[] {
  const out: number[] = [];
  for (let i = 1; i < equity.length; i++) {
    const prev = equity[i - 1].equity;
    if (prev > 0) out.push((equity[i].equity - prev) / prev);
  }
  return out;
}

export function runWalkForwardValidation(
  dataset: MarketDataset,
  strategyId: StrategyId,
  opts: WalkForwardOptions = {},
): WalkForwardReport {
  assertNotBrowserFrontend("runWalkForwardValidation");
  const cfg: ResolvedCfg = {
    folds: Math.max(2, Math.min(6, opts.folds ?? 3)),
    initialCapital: opts.initialCapital ?? 10_000,
    riskPct: opts.riskPct ?? 1,
    costs: { ...DEFAULT_COSTS_B3, ...(opts.costs ?? {}) },
    minTrainBars: opts.minTrainBars ?? 252,
    minTestBars: opts.minTestBars ?? 40,
    embargoBars: opts.embargoBars ?? 5,
    windowMode: opts.windowMode ?? "anchored",
    rollingTrainBars: opts.rollingTrainBars ?? 504,
    minTradesPerCandidate: opts.minTradesPerCandidate ?? 6,
    permutationBlock: opts.permutationBlock ?? 10,
  };
  const seed = opts.seed ?? 42;
  const permutations = Math.max(0, Math.floor(opts.permutations ?? 60));
  const ppy = periodsPerYearFor(dataset.meta.timeframe, dataset.meta.market);
  const candidates = buildCandidateGrid(strategyId);

  const layout = buildLayout(dataset.bars.length, strategyId, cfg);
  const real = walkForwardCore(dataset, strategyId, cfg, layout);
  const oos = real.metrics;
  const activeFolds = Math.max(1, real.executed);

  // --- Estatísticas de significância ---------------------------------------------------------
  const oosReturns = barReturns(real.equity);
  const srPeriod = periodSharpe(oosReturns);
  const trialVar = real.trialVariances.length > 0 ? mean(real.trialVariances) : 0;
  const dsr = deflatedSharpe({
    sr: srPeriod,
    T: oosReturns.length,
    skew: skewness(oosReturns),
    kurt: kurtosis(oosReturns),
    trialSharpeVariance: trialVar,
    nTrials: candidates.length * Math.max(1, Math.floor(opts.strategyFamilySize ?? 4)),
  });
  const annual = Math.sqrt(ppy);
  const sharpeCI = blockBootstrapCI(oosReturns, (s) => periodSharpe(s) * annual, { blockLen: 10, iters: 400, seed: seed + 11 });
  const rList = real.trades.map((t) => t.rMultiple);
  const expectancyCI = blockBootstrapCI(rList, (s) => mean(s), { blockLen: 1, iters: 1000, seed: seed + 23 });

  // Teste de permutação ANINHADO: cada série substituta repete TODO o procedimento (treino na grade,
  // escolha de parâmetros, OOS), portanto o p-valor já desconta a seleção entre os candidatos.
  const rand = mulberry32(seed ^ 0x9e3779b9);
  let betterOrEqual = 0;
  let permutationsRun = 0;
  const observedExp = oos.expectancyR;
  if (real.trades.length > 0 && permutations > 0) {
    for (let p = 0; p < permutations; p++) {
      const sur = blockShuffleDataset(dataset, rand, cfg.permutationBlock);
      const sim = walkForwardCore(sur, strategyId, cfg, layout);
      const simExp = sim.trades.length > 0 ? sim.metrics.expectancyR : 0;
      if (simExp >= observedExp) betterOrEqual++;
      permutationsRun++;
    }
  }
  const permutationPValue = permutationsRun > 0 ? (betterOrEqual + 1) / (permutationsRun + 1) : 1;

  const meanIsSharpe = real.isSharpeSum / activeFolds;
  const meanOosSharpe = real.oosSharpeSum / activeFolds;
  const isToOosSharpeRatio = meanIsSharpe > 0.05 ? meanOosSharpe / meanIsSharpe : 0;
  const meanIsExp = real.isExpSum / activeFolds;
  const meanOosExp = real.oosExpSum / activeFolds;
  const isToOosExpectancyRetention = meanIsExp > 0.02 ? meanOosExp / meanIsExp : 0;
  const neighborhoodStabilityPct = (real.positiveSum / activeFolds) * 100;
  const deflatedSharpeEstimate = oos.sharpeRatio - dsr.sr0 * annual;

  // --- Veredito: amostra insuficiente tem precedência sobre reprovação ------------------------
  const failures: string[] = [];
  const notes: string[] = [];
  const skippedCount = real.skipped.length;
  const insufficientReasons: string[] = [];
  if (real.trades.length < MIN_OOS_TRADES) {
    insufficientReasons.push(`Apenas ${real.trades.length} operações fora da amostra (mínimo recomendado: ${MIN_OOS_TRADES}).`);
  }
  if (real.executed === 0) {
    insufficientReasons.push("Nenhuma fold executável: nenhum candidato elegível (operações/gate) no treino.");
  } else if (skippedCount > layout.length / 2) {
    insufficientReasons.push(`${skippedCount} de ${layout.length} folds sem candidato elegível.`);
  }
  for (const s of real.skipped) notes.push(`Fold ${s.fold} ignorada: ${s.reason}`);

  if (insufficientReasons.length === 0) {
    if (oos.expectancyR <= 0 || oos.profitFactor <= 1.0) {
      failures.push(`Expectativa OOS não positiva (${oos.expectancyR.toFixed(2)}R, Profit Factor ${oos.profitFactor.toFixed(2)}).`);
    }
    if (isToOosSharpeRatio < MIN_SHARPE_RETENTION) {
      failures.push(`Degradação entre treino e teste OOS (retenção de Sharpe: ${(isToOosSharpeRatio * 100).toFixed(0)}%, mínimo ${(MIN_SHARPE_RETENTION * 100).toFixed(0)}%).`);
    }
    if (permutationPValue > MAX_PERMUTATION_P) {
      failures.push(`Não superou o acaso no teste de permutação aninhado (p = ${permutationPValue.toFixed(3)} > ${MAX_PERMUTATION_P.toFixed(2)}).`);
    }
    if (Number.isFinite(expectancyCI[0]) && expectancyCI[0] <= 0) {
      failures.push(`IC95% da expectativa OOS inclui zero [${expectancyCI[0].toFixed(2)}R, ${expectancyCI[1].toFixed(2)}R]: a vantagem não é distinguível de zero.`);
    }
    if (dsr.probability < MIN_DSR_PROBABILITY) {
      failures.push(`Deflated Sharpe insuficiente: P(SR verdadeiro > SR0) = ${(dsr.probability * 100).toFixed(0)}% (< ${(MIN_DSR_PROBABILITY * 100).toFixed(0)}%) após ${candidates.length * Math.max(1, Math.floor(opts.strategyFamilySize ?? 4))} tentativas (candidatos × estratégias).`);
    }
  }
  const verdict: OverfitDiagnostics["verdict"] =
    insufficientReasons.length > 0 ? "AMOSTRA_INSUFICIENTE" : failures.length > 0 ? "REPROVADO_OVERFITTING" : "APROVADO_PARA_PESQUISA";

  const reasons: string[] =
    verdict === "AMOSTRA_INSUFICIENTE"
      ? [...insufficientReasons]
      : verdict === "REPROVADO_OVERFITTING"
        ? [...failures]
        : [
            `Consistência OOS preservada (${(isToOosSharpeRatio * 100).toFixed(0)}% do Sharpe IS), p=${permutationPValue.toFixed(3)} no nulo aninhado e DSR=${(dsr.probability * 100).toFixed(0)}%.`,
          ];
  if (Number.isFinite(expectancyCI[0])) {
    reasons.push(`IC95% da expectativa OOS: [${expectancyCI[0].toFixed(2)}R, ${expectancyCI[1].toFixed(2)}R]${expectancyCI[0] <= 0 ? " — inclui zero." : "."}`);
  }
  reasons.push(...notes);

  const configHash = sha256Hex(
    JSON.stringify({ v: ENGINE_VERSION, ds: dataset.meta.sha256, strategyId, cfg, seed, permutations, layout }),
  );

  return {
    datasetMeta: dataset.meta,
    folds: real.folds,
    aggregateOosMetrics: oos,
    aggregateOosEquity: real.equity,
    aggregateOosTrades: real.trades,
    skippedFolds: real.skipped,
    diagnostics: {
      isToOosSharpeRatio,
      isToOosExpectancyRetention,
      neighborhoodStabilityPct,
      permutationPValue,
      trialsCount: candidates.length,
      deflatedSharpeEstimate,
      deflatedSharpeProbability: dsr.probability,
      oosSharpeCI95: sharpeCI,
      oosExpectancyCI95: expectancyCI,
      foldsRequested: opts.folds ?? 3,
      foldsExecuted: real.executed,
      foldsSkipped: skippedCount,
      permutationsRun,
      nullModel: `Embaralhamento em blocos de ${cfg.permutationBlock} barras + repetição completa da seleção (teste aninhado)`,
      verdict,
      reasons,
    },
    engineVersion: ENGINE_VERSION,
    configHash,
    seed,
    generatedAt: new Date().toISOString(),
  };
}
