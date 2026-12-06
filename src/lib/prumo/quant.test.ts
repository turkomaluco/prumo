import test from "node:test";
import assert from "node:assert/strict";
import { buildSampleB3Dataset, parseOhlcvCsv } from "./data.ts";
import { DEFAULT_COSTS_B3, DEFAULT_STRATEGY_PARAMS, runBacktest } from "./backtest.ts";
import { trainAndEvaluatePatternModel } from "./ml.ts";
import { runWalkForwardValidation } from "./validation.ts";
import { formatMarkdownAuditReport } from "./report.ts";

function buildB3Csv(rows = 320): string {
  const lines = ["Data;Abertura;Maxima;Minima;Fechamento;Volume"];
  let price = 30.0;
  for (let i = 0; i < rows; i++) {
    const date = new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10);
    const wave = Math.sin(i / 8) * 0.55 + 0.05;
    const o = price;
    const c = Math.max(5, o + wave);
    const h = Math.max(o, c) + 0.35;
    const l = Math.min(o, c) - 0.35;
    const v = 1_000_000 + (i % 7) * 150_000;
    price = c;
    lines.push(
      `${date};${o.toFixed(2).replace(".", ",")};${h.toFixed(2).replace(".", ",")};${l.toFixed(2).replace(".", ",")};${c.toFixed(2).replace(".", ",")};${v}`,
    );
  }
  return lines.join("\n");
}

test("parseOhlcvCsv importa formato B3 e gera hash determinístico", () => {
  const csv = buildB3Csv(120);
  const ds1 = parseOhlcvCsv(csv, { symbol: "PETR4", market: "B3" });
  const ds2 = parseOhlcvCsv(csv, { symbol: "PETR4", market: "B3" });
  assert.equal(ds1.meta.symbol, "PETR4");
  assert.equal(ds1.meta.hash, ds2.meta.hash);
  assert.equal(ds1.bars.length, 120);
});

test("backtest não sofre look-ahead quando barras futuras são alteradas", () => {
  const ds = parseOhlcvCsv(buildB3Csv(260), { symbol: "VALE3", market: "B3" });
  const cut = 180;
  const altered = {
    ...ds,
    bars: ds.bars.map((b, idx) =>
      idx <= cut ? b : { ...b, o: b.o * 2, h: b.h * 2, l: b.l * 2, c: b.c * 2 },
    ),
  };
  const r1 = runBacktest(ds, { initialCapital: 10_000, riskPct: 1, params: DEFAULT_STRATEGY_PARAMS, costs: DEFAULT_COSTS_B3 });
  const r2 = runBacktest(altered, { initialCapital: 10_000, riskPct: 1, params: DEFAULT_STRATEGY_PARAMS, costs: DEFAULT_COSTS_B3 });
  assert.deepEqual(
    r1.trades.filter((t) => t.exitBar < cut),
    r2.trades.filter((t) => t.exitBar < cut),
  );
});

test("walk-forward, IA e relatório são reproduzíveis", () => {
  const ds = buildSampleB3Dataset("ITUB4", 340);
  const wf1 = runWalkForwardValidation(ds, "trend_pullback", { folds: 3, seed: 42, permutations: 100 });
  const wf2 = runWalkForwardValidation(ds, "trend_pullback", { folds: 3, seed: 42, permutations: 100 });
  assert.deepEqual(wf1.diagnostics, wf2.diagnostics);

  const iaEval = trainAndEvaluatePatternModel(ds.bars, 5, 0.7);
  const bt = runBacktest(ds, { initialCapital: 10_000, riskPct: 1, params: DEFAULT_STRATEGY_PARAMS });
  const md = formatMarkdownAuditReport({ backtest: bt, walkForward: wf1, iaEval });
  assert.ok(md.includes(ds.meta.hash));
  assert.ok(md.includes(wf1.diagnostics.verdict));
});
