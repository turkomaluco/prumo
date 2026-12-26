import { atr, rsi, sma, swingsOf } from "./analyze.ts";
import { assertNotBrowserFrontend } from "./governance.ts";
import { mean, stdDev } from "./stats.ts";
import type { Bar, IALogisticHead, IAPatternEvaluation, PatternFeatureVector } from "./types.ts";

const FEATURE_NAMES: (keyof PatternFeatureVector)[] = [
  "ret1",
  "ret3",
  "ret5",
  "atrPct",
  "rsiNorm",
  "distSma20Pct",
  "smaSlopePct",
  "volumeRatio",
  "bodyRatio",
  "upperWickRatio",
  "lowerWickRatio",
  "swingPosNorm",
];

/** Amostras mínimas de validação OOS interna para um cabeçote poder passar no gate. */
export const IA_MIN_TEST_SAMPLES = 50;
/** t unilateral 5%: a melhora de Brier sobre o baseline precisa ser estatisticamente distinguível de zero. */
/** z unilateral de 2,5%: o gate aceita `alta` OU `baixa`, então 1,645 (5%) inflaria falsos positivos (Bonferroni, 2 cabeçotes). */
export const IA_GATE_T_STAT = 1.96;
/** ECE máximo (5 faixas) para considerar a probabilidade utilizável como probabilidade. */
export const IA_MAX_CALIBRATION_ERROR = 0.1;

export function extractCausalFeatures(bars: Bar[]): PatternFeatureVector | null {
  if (bars.length < 30) return null;
  const n = bars.length;
  const cur = bars[n - 1];
  const prev1 = bars[n - 2];
  const prev3 = bars[n - 4];
  const prev5 = bars[n - 6];

  const atrVal = atr(bars.slice(-30), 14);
  const rsiVal = rsi(bars.slice(-30), 14);
  const sma20Arr = sma(bars.slice(-30), 20);
  const s20Now = sma20Arr[sma20Arr.length - 1];
  const s20Prev = sma20Arr[sma20Arr.length - 6];
  if (rsiVal == null || s20Now == null || s20Prev == null || cur.c <= 0) return null;

  const volSlice = bars.slice(-20);
  const volAvg = volSlice.reduce((a, b) => a + b.v, 0) / Math.max(1, volSlice.length);
  const range = Math.max(1e-9, cur.h - cur.l);
  const body = Math.abs(cur.c - cur.o);
  const upper = cur.h - Math.max(cur.o, cur.c);
  const lower = Math.min(cur.o, cur.c) - cur.l;

  const swings = swingsOf(bars.slice(-50));
  const lastHigh = [...swings].reverse().find((s) => s.kind === "alta")?.price ?? cur.h;
  const lastLow = [...swings].reverse().find((s) => s.kind === "baixa")?.price ?? cur.l;
  const span = Math.max(1e-9, lastHigh - lastLow);

  return {
    ret1: (cur.c - prev1.c) / prev1.c,
    ret3: (cur.c - prev3.c) / prev3.c,
    ret5: (cur.c - prev5.c) / prev5.c,
    atrPct: atrVal / cur.c,
    rsiNorm: (rsiVal - 50) / 50,
    distSma20Pct: (cur.c - s20Now) / s20Now,
    smaSlopePct: (s20Now - s20Prev) / s20Prev,
    volumeRatio: volAvg > 0 ? Math.min(5, cur.v / volAvg) : 1,
    bodyRatio: ((cur.c >= cur.o ? 1 : -1) * body) / range,
    upperWickRatio: upper / range,
    lowerWickRatio: lower / range,
    swingPosNorm: Math.max(0, Math.min(1, (cur.c - lastLow) / span)),
  };
}

/** Features no índice `i` usando somente barras <= i (janela de 50 barras; O(1) por chamada). */
export function extractCausalFeaturesAt(bars: Bar[], i: number): PatternFeatureVector | null {
  return extractCausalFeatures(bars.slice(Math.max(0, i - 49), i + 1));
}

function vectorToArray(v: PatternFeatureVector): number[] {
  return FEATURE_NAMES.map((k) => v[k]);
}

function sigmoid(z: number): number {
  if (z > 30) return 1;
  if (z < -30) return 0;
  return 1 / (1 + Math.exp(-z));
}

function fitLogistic(z: number[][], y: number[], dim: number): { weights: number[]; bias: number } {
  const weights = Array(dim).fill(0) as number[];
  let bias = 0;
  const lr = 0.08;
  const l2 = 0.15;
  for (let epoch = 0; epoch < 260; epoch++) {
    const gradW = Array(dim).fill(0) as number[];
    let gradB = 0;
    for (let i = 0; i < z.length; i++) {
      let s = bias;
      for (let j = 0; j < dim; j++) s += z[i][j] * weights[j];
      const err = sigmoid(s) - y[i];
      gradB += err;
      for (let j = 0; j < dim; j++) gradW[j] += err * z[i][j];
    }
    bias -= (lr * gradB) / z.length;
    for (let j = 0; j < dim; j++) weights[j] -= lr * (gradW[j] / z.length + l2 * weights[j]);
  }
  return { weights, bias };
}

function emptyHead(label: "alta" | "baixa", reason: string): IALogisticHead {
  return {
    label,
    weights: FEATURE_NAMES.map(() => 0),
    bias: 0,
    accuracy: 0,
    baselineAccuracy: 0,
    brierScore: 1,
    baselineBrier: 1,
    brierTStat: 0,
    passedGate: false,
    gateReason: reason,
  };
}

/**
 * Estatística t conservadora para diferença de Brier sob rótulos sobrepostos de `horizonBars` barras:
 * usa `effectiveN = floor(n / floor(max(1, horizonBars)))`, exige `effectiveN >= 2`,
 * valores finitos e `sampleStd > 1e-12` para impedir explosão por ruído de ponto flutuante.
 */
export function computeBrierTStat(diffs: number[], horizonBars: number): number {
  const safeHorizon = Math.max(1, Math.floor(horizonBars));
  const effectiveN = Math.floor(diffs.length / safeHorizon);
  const meanDelta = mean(diffs);
  const sampleStd = stdDev(diffs);
  const hasValidStats =
    effectiveN >= 2 &&
    Number.isFinite(meanDelta) &&
    Number.isFinite(sampleStd) &&
    sampleStd > 1e-12;
  return hasValidStats ? meanDelta / (sampleStd / Math.sqrt(effectiveN)) : 0;
}

function evaluateHead(
  label: "alta" | "baixa",
  fit: { weights: number[]; bias: number },
  zTest: number[][],
  testY: number[],
  trainPosRate: number,
  horizonBars = 1,
): IALogisticHead {
  const baselineClass = trainPosRate >= 0.5 ? 1 : 0;
  let correct = 0;
  let baseCorrect = 0;
  let brier = 0;
  let baseBrier = 0;
  const diffs: number[] = [];
  const bins = Array.from({ length: 5 }, () => ({ n: 0, p: 0, y: 0 }));
  for (let i = 0; i < zTest.length; i++) {
    let s = fit.bias;
    for (let j = 0; j < zTest[i].length; j++) s += zTest[i][j] * fit.weights[j];
    const p = sigmoid(s);
    if ((p >= 0.5 ? 1 : 0) === testY[i]) correct++;
    if (baselineClass === testY[i]) baseCorrect++;
    const bin = bins[Math.min(4, Math.floor(p * 5))];
    bin.n++;
    bin.p += p;
    bin.y += testY[i];
    const me = (p - testY[i]) ** 2;
    const be = (trainPosRate - testY[i]) ** 2;
    brier += me;
    baseBrier += be;
    diffs.push(be - me);
  }
  const n = Math.max(1, zTest.length);
  const accuracy = correct / n;
  const baselineAccuracy = baseCorrect / n;
  const brierScore = brier / n;
  const baselineBrier = baseBrier / n;
  // Rótulos de `horizonBars` barras se sobrepõem: as diferenças de Brier são autocorrelacionadas e o
  // nº efetivo de amostras é floor(n / horizonte). Exige effectiveN >= 2 e desvios finitos > 1e-12.
  const brierTStat = computeBrierTStat(diffs, horizonBars);
  const calibrationError = bins.reduce((acc, b) => (b.n > 0 ? acc + (b.n / n) * Math.abs(b.p / b.n - b.y / b.n) : acc), 0);
  const enough = zTest.length >= IA_MIN_TEST_SAMPLES;
  const calibrated = calibrationError <= IA_MAX_CALIBRATION_ERROR;
  const passedGate = enough && brierTStat >= IA_GATE_T_STAT && accuracy >= baselineAccuracy - 0.02 && calibrated;
  const gateReason = !enough
    ? `Cabeçote "${label}": validação OOS com ${zTest.length} amostras (< ${IA_MIN_TEST_SAMPLES}).`
    : passedGate
      ? `Cabeçote "${label}" aprovado: Brier ${brierScore.toFixed(4)} < base ${baselineBrier.toFixed(4)} (t=${brierTStat.toFixed(2)} ≥ ${IA_GATE_T_STAT}, ECE ${calibrationError.toFixed(3)}).`
      : `Cabeçote "${label}" reprovado: melhora de Brier não é significativa (t=${brierTStat.toFixed(2)} < ${IA_GATE_T_STAT}) acurácia abaixo do baseline (${(accuracy * 100).toFixed(1)}% vs ${(baselineAccuracy * 100).toFixed(1)}%) ou calibração ruim (ECE ${calibrationError.toFixed(3)} > ${IA_MAX_CALIBRATION_ERROR}).`;
  return { label, weights: fit.weights, bias: fit.bias, accuracy, baselineAccuracy, brierScore, baselineBrier, brierTStat, calibrationError, passedGate, gateReason };
}

export type TrainOptions = {
  /** Múltiplo de ATR que define "subiu/caiu" no horizonte (simétrico para os dois cabeçotes). */
  labelAtrMult?: number;
  /** Usa somente barras [0..endBar] (rótulos nunca olham além). Para treinar dentro de uma fold. */
  endBar?: number;
};

/**
 * Dois cabeçotes logísticos L2 independentes: P(sobe > k·ATR) e P(cai > k·ATR) no horizonte.
 * Venda usa o cabeçote "baixa" (não 1−P(alta)). Cada cabeçote tem gate próprio: a melhora de
 * Brier sobre o baseline na validação OOS interna (com embargo = horizonte) precisa ser
 * estatisticamente significativa (t pareado), não apenas > 0.
 */
export function trainAndEvaluatePatternModel(
  allBars: Bar[],
  horizonBars = 5,
  trainRatio = 0.7,
  opts: TrainOptions = {},
): IAPatternEvaluation {
  assertNotBrowserFrontend("trainAndEvaluatePatternModel");
  const k = opts.labelAtrMult ?? 0.25;
  const bars = opts.endBar != null ? allBars.slice(0, Math.min(allBars.length, opts.endBar + 1)) : allBars;
  const X: number[][] = [];
  const yUp: number[] = [];
  const yDn: number[] = [];
  const barIdx: number[] = [];

  for (let i = 55; i < bars.length - horizonBars; i++) {
    const feat = extractCausalFeaturesAt(bars, i);
    if (!feat) continue;
    const atrNow = atr(bars.slice(Math.max(0, i - 20), i + 1), 14);
    const futureRet = bars[i + horizonBars].c - bars[i].c;
    X.push(vectorToArray(feat));
    yUp.push(futureRet > atrNow * k ? 1 : 0);
    yDn.push(futureRet < -atrNow * k ? 1 : 0);
    barIdx.push(i);
  }

  const dim = FEATURE_NAMES.length;
  const base = {
    modelType: "Regressão Logística L2 (cabeçotes alta/baixa independentes)",
    horizonBars,
    labelAtrMult: k,
    means: FEATURE_NAMES.map(() => 0),
    stds: FEATURE_NAMES.map(() => 1),
  };

  if (X.length < 80) {
    const reason = "Amostra insuficiente (< 80 janelas causais) para separar treino e validação fora da amostra.";
    const up = emptyHead("alta", reason);
    const down = emptyHead("baixa", reason);
    return {
      ...base,
      trainSamples: 0,
      testSamples: 0,
      accuracy: 0,
      brierScore: 1,
      baselineAccuracy: 0,
      baselineBrier: 1,
      edgeOverBaseline: -1,
      featureImportance: [],
      weights: up.weights,
      bias: 0,
      passedGate: false,
      gateReason: reason,
      up,
      down,
      trainEndBar: -1,
      testStartBar: -1,
    };
  }

  const split = Math.floor(X.length * trainRatio);
  const trainX = X.slice(0, split);
  const testX = X.slice(split + horizonBars);
  const means = Array.from({ length: dim }, (_, j) => mean(trainX.map((r) => r[j])));
  const stds = Array.from({ length: dim }, (_, j) => Math.max(1e-6, stdDev(trainX.map((r) => r[j]))));
  const norm = (row: number[]) => row.map((val, j) => (val - means[j]) / stds[j]);
  const zTrain = trainX.map(norm);
  const zTest = testX.map(norm);

  const upFit = fitLogistic(zTrain, yUp.slice(0, split), dim);
  const dnFit = fitLogistic(zTrain, yDn.slice(0, split), dim);
  const posUp = mean(yUp.slice(0, split));
  const posDn = mean(yDn.slice(0, split));
  const up = evaluateHead("alta", upFit, zTest, yUp.slice(split + horizonBars), posUp, horizonBars);
  const down = evaluateHead("baixa", dnFit, zTest, yDn.slice(split + horizonBars), posDn, horizonBars);

  const featureImportance = FEATURE_NAMES.map((name, j) => ({ name, weight: upFit.weights[j] })).sort(
    (a, b) => Math.abs(b.weight) - Math.abs(a.weight),
  );

  return {
    ...base,
    means,
    stds,
    trainSamples: zTrain.length,
    testSamples: zTest.length,
    accuracy: up.accuracy,
    brierScore: up.brierScore,
    baselineAccuracy: up.baselineAccuracy,
    baselineBrier: up.baselineBrier,
    edgeOverBaseline: (up.accuracy - up.baselineAccuracy) * 100,
    featureImportance,
    weights: up.weights,
    bias: up.bias,
    passedGate: up.passedGate || down.passedGate,
    gateReason: `${up.gateReason} ${down.gateReason}`,
    up,
    down,
    trainEndBar: barIdx[split - 1] ?? -1,
    testStartBar: barIdx[split + horizonBars] ?? -1,
  };
}

function headProb(raw: number[], model: IAPatternEvaluation, head: IALogisticHead): number {
  let s = head.bias;
  for (let j = 0; j < raw.length; j++) s += ((raw[j] - (model.means[j] ?? 0)) / (model.stds[j] || 1)) * (head.weights[j] ?? 0);
  return sigmoid(s);
}

/** P(alta) e P(baixa) no índice `i` (somente barras <= i). Sem features válidas: 0/0 (sem sinal). */
export function predictDirectionalAt(bars: Bar[], i: number, model: IAPatternEvaluation): { pUp: number; pDown: number } {
  const feat = extractCausalFeaturesAt(bars, i);
  if (!feat) return { pUp: 0, pDown: 0 };
  const raw = vectorToArray(feat);
  return { pUp: headProb(raw, model, model.up), pDown: headProb(raw, model, model.down) };
}

/** Compatibilidade: P(alta) com base nas barras fornecidas. */
export function predictPatternProbability(barsUpToNow: Bar[], model: IAPatternEvaluation): number {
  const feat = extractCausalFeatures(barsUpToNow);
  if (!feat) return 0.5;
  return headProb(vectorToArray(feat), model, model.up);
}
