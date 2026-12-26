import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { buildSampleB3Dataset } from "./data.ts";
import { DEFAULT_COSTS_B3, DEFAULT_STRATEGY_PARAMS, runBacktest } from "./backtest.ts";
import { computeBrierTStat, IA_GATE_T_STAT, IA_MAX_CALIBRATION_ERROR, trainAndEvaluatePatternModel } from "./ml.ts";
import { MAX_PERMUTATION_P, MIN_OOS_TRADES } from "./validation.ts";
import { DEFAULT_SCHOOL_WEIGHTS } from "./types.ts";

// Única estratégia que gera operações (inclusive vendas) no dataset sintético de teste.
const MEAN_REVERSION = { ...DEFAULT_STRATEGY_PARAMS, strategyId: "mean_reversion_rsi" as const };

const snapshot = JSON.parse(readFileSync(new URL("../../../config/original-parameters.json", import.meta.url), "utf-8"));

test("snapshot dos parâmetros originais coincide com as constantes reais do código", () => {
  // O SHA-256 do Python só prova que o JSON não mudou; este teste prova que o JSON ainda descreve o código.
  assert.deepEqual(DEFAULT_STRATEGY_PARAMS, snapshot.strategy);
  assert.deepEqual(DEFAULT_COSTS_B3, snapshot.backtestDefaultCosts);
  assert.deepEqual(DEFAULT_SCHOOL_WEIGHTS, snapshot.schoolWeights);
});

test("custos de futuros: taxa por contrato escala com a quantidade e reduz o resultado líquido", () => {
  const ds = buildSampleB3Dataset("FUT_TESTE", 1200);
  const base = { initialCapital: 100_000, riskPct: 1, params: MEAN_REVERSION };
  const a = runBacktest(ds, { ...base, costs: { ...DEFAULT_COSTS_B3, isFuture: true } });
  const b = runBacktest(ds, { ...base, costs: { ...DEFAULT_COSTS_B3, isFuture: true, perContractFee: 0.5 } });
  assert.ok(a.trades.length > 0, "o dataset de teste precisa gerar operações");
  const first = { a: a.trades[0], b: b.trades[0] };
  assert.equal(first.a.entryBar, first.b.entryBar);
  assert.ok(Math.abs(first.b.costs - first.a.costs - 0.5 * first.b.shares * 2) < 1e-9);
});

test("futuros: aluguel de ativo não é cobrado e margem por contrato limita a quantidade", () => {
  const ds = buildSampleB3Dataset("FUT_TESTE", 1200);
  const base = { initialCapital: 100_000, riskPct: 1, params: MEAN_REVERSION };
  const stock = runBacktest(ds, { ...base, costs: { ...DEFAULT_COSTS_B3, shortBorrowPctYear: 50 } });
  const future = runBacktest(ds, { ...base, costs: { ...DEFAULT_COSTS_B3, shortBorrowPctYear: 50, isFuture: true } });
  assert.ok(stock.trades.some((t) => (t.borrowCost ?? 0) > 0), "ação paga aluguel nas vendas");
  assert.ok(future.trades.every((t) => (t.borrowCost ?? 0) === 0), "futuro não paga aluguel");
  const noMargin = runBacktest(ds, { ...base, costs: { ...DEFAULT_COSTS_B3, isFuture: true } });
  const huge = runBacktest(ds, { ...base, costs: { ...DEFAULT_COSTS_B3, isFuture: true, marginPerContract: 1_000_000 } });
  assert.ok(noMargin.trades.length > 0);
  assert.equal(huge.trades.length, 0, "margem acima do patrimônio impede qualquer contrato");
});

test("gate da IA: critérios mais rígidos, probabilidade com erro de calibração medido", () => {
  assert.ok(IA_GATE_T_STAT >= 1.96);
  assert.ok(IA_MAX_CALIBRATION_ERROR <= 0.1);
  assert.ok(MIN_OOS_TRADES >= 30);
  assert.ok(MAX_PERMUTATION_P <= 0.05);
  const ds = buildSampleB3Dataset("ITUB4", 520);
  const ev = trainAndEvaluatePatternModel(ds.bars, 5, 0.7);
  for (const head of [ev.up, ev.down]) {
    assert.ok(head.calibrationError !== undefined && head.calibrationError >= 0 && head.calibrationError <= 1);
    if (head.passedGate) assert.ok((head.calibrationError ?? 1) <= IA_MAX_CALIBRATION_ERROR);
  }
});

test("gate da IA: effectiveN < 2 zera brierTStat e reprova cabeçotes em modo conservador", () => {
  const ds = buildSampleB3Dataset("ITUB4", 200);
  const horizonBars = 15;
  const ev = trainAndEvaluatePatternModel(ds.bars, horizonBars, 0.7);
  const effectiveN = Math.floor(ev.testSamples / horizonBars);
  assert.ok(ev.testSamples > 0, "janela de teste precisa estar preenchida");
  assert.ok(effectiveN < 2, `esperado effectiveN < 2, obtido ${effectiveN} (testSamples=${ev.testSamples})`);
  assert.equal(ev.up.brierTStat, 0);
  assert.equal(ev.down.brierTStat, 0);
  assert.equal(ev.up.passedGate, false);
  assert.equal(ev.down.passedGate, false);
  assert.equal(ev.passedGate, false);
});

test("gate da IA: ruído numérico próximo de zero (sd <= 1e-12) e NaN/Infinity retornam brierTStat = 0", () => {
  // 100 amostras / horizon 5 -> effectiveN = 20 (>= 2), mas diffs com ruído ~1e-16 (sd <= 1e-12)
  const nearZeroDiffs = Array.from({ length: 100 }, (_, i) => (i % 2 === 0 ? 1e-16 : 0));
  assert.equal(computeBrierTStat(nearZeroDiffs, 5), 0);
  // Série constante positiva (sd = 0) -> 0
  assert.equal(computeBrierTStat(Array.from({ length: 100 }, () => 0.01), 5), 0);
  // NaN / Infinity -> 0
  assert.equal(computeBrierTStat([Number.NaN, 0.01, 0.02, 0.03, 0.04, 0.05], 1), 0);
  assert.equal(computeBrierTStat([Number.POSITIVE_INFINITY, 0.01, 0.02, 0.03, 0.04, 0.05], 1), 0);
  // Sinal real acima do piso numérico -> t positivo e finito
  const realDiffs = Array.from({ length: 100 }, (_, i) => (i % 2 === 0 ? 0.02 : 0.01));
  const tReal = computeBrierTStat(realDiffs, 5);
  assert.ok(Number.isFinite(tReal) && tReal > 0);
});
