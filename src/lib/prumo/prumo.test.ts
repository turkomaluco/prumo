import test from "node:test";
import assert from "node:assert/strict";
import { analyze, atr, rsi } from "./analyze.ts";
import { SCENES } from "./scenes.ts";
import { monteCarlo } from "./risk.ts";
import { positionSize, stopsFromSnapshot, walkTrade } from "./trade.ts";
import type { Bar } from "./types.ts";

function barsFromCloses(closes: number[]): Bar[] {
  return closes.map((close, index) => ({
    t: index,
    o: close,
    h: close + 1,
    l: close - 1,
    c: close,
    v: 100,
  }));
}

test("ATR usa suavização de Wilder e respeita gaps", () => {
  const data: Bar[] = [
    { t: 0, o: 10, h: 12, l: 9, c: 11, v: 1 },
    { t: 1, o: 11, h: 13, l: 10, c: 12, v: 1 },
    { t: 2, o: 15, h: 16, l: 14, c: 15, v: 1 },
  ];
  // TRs = 3, 3, 4; period 2 => seed 3, then Wilder update 3.5.
  assert.equal(atr(data, 2), 3.5);
});

test("RSI de Wilder trata mercado de alta, baixa e sem variação", () => {
  assert.equal(rsi(barsFromCloses(Array.from({ length: 16 }, (_, i) => 100 + i)), 14), 100);
  assert.equal(rsi(barsFromCloses(Array.from({ length: 16 }, (_, i) => 100 - i)), 14), 0);
  assert.equal(rsi(barsFromCloses(Array(16).fill(100)), 14), 50);
  assert.equal(rsi(barsFromCloses([100, 101, 102]), 14), null);
});

test("stops são função apenas do snapshot recebido e ficam do lado correto", () => {
  const first = stopsFromSnapshot(100, 2, [96], [104]);
  const sameSnapshot = stopsFromSnapshot(100, 2, [96], [104]);
  assert.deepEqual(first, sameSnapshot);
  assert.ok(first.buyStop < 100);
  assert.ok(first.sellStop > 100);
});

test("walkTrade só avalia barras posteriores à entrada", () => {
  const data: Bar[] = [
    { t: 0, o: 100, h: 102, l: 99, c: 100, v: 1 },
    { t: 1, o: 100, h: 103, l: 99, c: 102, v: 1 },
    { t: 2, o: 102, h: 104, l: 101, c: 103, v: 1 },
  ];
  assert.equal(walkTrade(data, 0, "compra", 98, 103).outcome, "alvo");
  assert.equal(walkTrade(data, 0, "compra", 101, 103).outcome, "sem caminho");
  assert.equal(walkTrade(data, 0, "compra", -1, 103).outcome, "sem caminho");
});

test("walkTrade usa stop conservador quando stop e alvo são tocados na mesma barra", () => {
  const data: Bar[] = [
    { t: 0, o: 100, h: 101, l: 99, c: 100, v: 1 },
    { t: 1, o: 100, h: 104, l: 96, c: 101, v: 1 },
  ];
  const result = walkTrade(data, 0, "compra", 98, 103);
  assert.equal(result.outcome, "stop");
  assert.equal(result.r, -1);
});

test("walkTrade reconhece gap através do stop e custos reduzem R", () => {
  const data: Bar[] = [
    { t: 0, o: 100, h: 101, l: 99, c: 100, v: 1 },
    { t: 1, o: 95, h: 97, l: 94, c: 96, v: 1 },
  ];
  const result = walkTrade(data, 0, "compra", 98, 104, 36, { feePerUnit: 0.1 });
  assert.equal(result.outcome, "stop");
  assert.equal(result.exit, 95);
  assert.ok(result.r! < -1);
});

test("position sizing respeita multiplicador e não excede risco definido", () => {
  const size = positionSize(10_000, 1, 100, 95, 10);
  assert.equal(size.riskCash, 100);
  assert.equal(size.perUnit, 50);
  assert.equal(size.shares, 2);
  assert.equal(size.estimatedRisk, 100);
  assert.equal(positionSize(1000, 1, 100, 100).shares, 0);
});

test("Monte Carlo é reproduzível, expõe expectativa e drawdown", () => {
  const input = { start: 1000, winRate: 50, payoffR: 2, riskPct: 1, trades: 100, paths: 100, seed: 42, goal: 2000 };
  const first = monteCarlo(input);
  const second = monteCarlo(input);
  assert.deepEqual(first, second);
  assert.equal(first.expectedR, 0.5);
  assert.ok(first.medianMaxDrawdownPct >= 0);
  assert.equal(first.bins.reduce((sum, item) => sum + item.n, 0), 100);
});

test("Monte Carlo rejeita parâmetros inválidos em vez de os alterar silenciosamente", () => {
  assert.throws(() => monteCarlo({ start: 0, winRate: 50, payoffR: 2, riskPct: 1, trades: 10, paths: 10, seed: 1, goal: 100 }), /Capital inicial/);
  assert.throws(() => monteCarlo({ start: 100, winRate: 120, payoffR: 2, riskPct: 1, trades: 10, paths: 10, seed: 1, goal: 200 }), /Taxa de acerto/);
});


test("cada cena tem OHLC coerente e stops calculados no instante da decisão", () => {
  assert.ok(SCENES.length >= 8);
  for (const scene of SCENES) {
    assert.ok(scene.decisionAt >= 0 && scene.decisionAt < scene.bars.length - 1, scene.id);
    for (const bar of scene.bars) {
      assert.ok(bar.h >= Math.max(bar.o, bar.c), `${scene.id}: máxima inválida`);
      assert.ok(bar.l <= Math.min(bar.o, bar.c), `${scene.id}: mínima inválida`);
      assert.ok(bar.v >= 0, `${scene.id}: volume negativo`);
    }
    const prefix = scene.bars.slice(0, scene.decisionAt + 1);
    const snapshot = analyze(prefix);
    const entry = prefix[prefix.length - 1].c;
    const lows = snapshot.swings.filter((s) => s.kind === "baixa").map((s) => s.price);
    const highs = snapshot.swings.filter((s) => s.kind === "alta").map((s) => s.price);
    const stops = stopsFromSnapshot(entry, snapshot.atr, lows, highs);
    assert.ok(stops.buyStop < entry, `${scene.id}: stop de compra inválido`);
    assert.ok(stops.sellStop > entry, `${scene.id}: stop de venda inválido`);
    // Changing every future candle cannot alter the decision snapshot or its stops.
    const alteredFuture = scene.bars.map((bar, index) => index <= scene.decisionAt
      ? bar
      : { ...bar, o: bar.o * 1.5, h: bar.h * 1.5, l: bar.l * 1.5, c: bar.c * 1.5 });
    const secondSnapshot = analyze(alteredFuture.slice(0, scene.decisionAt + 1));
    const secondStops = stopsFromSnapshot(entry, secondSnapshot.atr,
      secondSnapshot.swings.filter((s) => s.kind === "baixa").map((s) => s.price),
      secondSnapshot.swings.filter((s) => s.kind === "alta").map((s) => s.price));
    assert.deepEqual(secondStops, stops, `${scene.id}: stop dependeu de dados futuros`);
  }
});
