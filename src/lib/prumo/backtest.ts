import { analyze } from "./analyze.ts";
import { assertNotBrowserFrontend } from "./governance.ts";
import { ENGINE_VERSION, sha256Hex } from "./hash.ts";
import { getIndicators } from "./indicators.ts";
import { predictDirectionalAt } from "./ml.ts";
import { stdDev, mean } from "./stats.ts";
import { positionSizeCapped } from "./trade.ts";
import type {
  BacktestResult,
  BacktestTrade,
  Bar,
  CostModel,
  EquityPoint,
  IAPatternEvaluation,
  MarketDataset,
  PerformanceMetrics,
  Side,
  SizingCaps,
  StrategyParams,
} from "./types.ts";

export const DEFAULT_COSTS_B3: CostModel = {
  commissionFixed: 0,
  feePct: 0.03,
  slippagePct: 0.05,
  multiplier: 1,
  lotSize: 1,
  maxLeverage: 1,
  maxVolumeParticipationPct: 10,
  shortBorrowPctYear: 2,
};

export const DEFAULT_STRATEGY_PARAMS: StrategyParams = {
  strategyId: "trend_pullback",
  atrStopMult: 1.8,
  payoffR: 2.0,
  maxBars: 20,
  rsiLow: 32,
  rsiHigh: 68,
  minVolumeRatio: 1.0,
  iaProbThreshold: 0.56,
};

/** Períodos por ano para anualizar Sharpe/Sortino conforme o timeframe (minutos em minúsculas: "5m"). */
export function periodsPerYearFor(timeframe: string, market?: string): number {
  const tf = (timeframe ?? "1D").trim();
  const days = market === "CRYPTO" || market === "FX" ? 365 : 252;
  const sessionMin = market === "US" ? 390 : market === "CRYPTO" || market === "FX" ? 1440 : 540;
  const min = tf.match(/^(\d+)\s*(m|min)$/);
  if (min) return days * Math.max(1, Math.floor(sessionMin / Number(min[1])));
  const hour = tf.match(/^(\d+)\s*h$/i);
  if (hour) return days * Math.max(1, Math.floor(sessionMin / (60 * Number(hour[1]))));
  if (/^1?w$/i.test(tf)) return 52;
  if (/^1?mo$/i.test(tf)) return 12;
  return days;
}

type Signal = {
  side: Side;
  stopDistance: number;
  reason: string;
  iaProbability?: number;
};

const TREND_CODES: string[] = [];
const trendCache = new WeakMap<Bar[], Uint8Array>();

/** Tendência de analyze() em janela de 80 barras terminando em `index`; memoizada por série (não depende dos parâmetros). */
function trendAt(bars: Bar[], index: number): string {
  let arr = trendCache.get(bars);
  if (!arr) {
    arr = new Uint8Array(bars.length);
    trendCache.set(bars, arr);
  }
  if (arr[index] === 0) {
    const trend = String(analyze(bars.slice(Math.max(0, index - 79), index + 1)).trend);
    let code = TREND_CODES.indexOf(trend);
    if (code < 0) code = TREND_CODES.push(trend) - 1;
    arr[index] = code + 1;
  }
  return TREND_CODES[arr[index] - 1];
}

const iaCache = new WeakMap<IAPatternEvaluation, WeakMap<Bar[], Float64Array>>();

function iaProbsAt(bars: Bar[], i: number, model: IAPatternEvaluation): { pUp: number; pDown: number } {
  let perBars = iaCache.get(model);
  if (!perBars) {
    perBars = new WeakMap();
    iaCache.set(model, perBars);
  }
  let arr = perBars.get(bars);
  if (!arr) {
    arr = new Float64Array(bars.length * 2).fill(Number.NaN);
    perBars.set(bars, arr);
  }
  if (Number.isNaN(arr[2 * i])) {
    const r = predictDirectionalAt(bars, i, model);
    arr[2 * i] = r.pUp;
    arr[2 * i + 1] = r.pDown;
  }
  return { pUp: arr[2 * i], pDown: arr[2 * i + 1] };
}

export function evaluateSignalAt(
  bars: Bar[],
  index: number,
  params: StrategyParams,
  iaModel?: IAPatternEvaluation | null,
): Signal | null {
  if (index < 55) return null;
  const ind = getIndicators(bars);
  const current = bars[index];
  const atrVal = ind.atr14[index];
  if (!Number.isFinite(atrVal) || atrVal <= 0) return null;
  const s20 = ind.sma20[index];
  const s50 = ind.sma50[index];
  const rsiVal = ind.rsi14[index];
  if (Number.isNaN(s20) || Number.isNaN(s50) || Number.isNaN(rsiVal)) return null;

  const volAvg = ind.volAvg20[index];
  const volRatio = volAvg > 0 ? current.v / volAvg : 1;
  const stopDistance = atrVal * params.atrStopMult;

  if (params.strategyId === "trend_pullback") {
    if (s20 > s50 && current.l <= s20 * 1.005 && current.c > s20 && current.c > current.o && rsiVal < params.rsiHigh) {
      return { side: "compra", stopDistance, reason: `Pullback na SMA20 em tendência de alta (RSI ${rsiVal.toFixed(0)})` };
    }
    if (s20 < s50 && current.h >= s20 * 0.995 && current.c < s20 && current.c < current.o && rsiVal > params.rsiLow) {
      return { side: "venda", stopDistance, reason: `Pullback na SMA20 em tendência de baixa (RSI ${rsiVal.toFixed(0)})` };
    }
    return null;
  }

  if (params.strategyId === "breakout_structure") {
    let highest20 = -Infinity;
    let lowest20 = Infinity;
    for (let k = index - 20; k < index; k++) {
      if (bars[k].h > highest20) highest20 = bars[k].h;
      if (bars[k].l < lowest20) lowest20 = bars[k].l;
    }
    if (current.c > highest20 && volRatio >= params.minVolumeRatio) {
      return { side: "compra", stopDistance, reason: `Rompimento máxima 20 barras com volume ${volRatio.toFixed(2)}x` };
    }
    if (current.c < lowest20 && volRatio >= params.minVolumeRatio) {
      return { side: "venda", stopDistance, reason: `Rompimento mínima 20 barras com volume ${volRatio.toFixed(2)}x` };
    }
    return null;
  }

  if (params.strategyId === "mean_reversion_rsi") {
    const longCand = rsiVal <= params.rsiLow && current.c > current.o;
    const shortCand = rsiVal >= params.rsiHigh && current.c < current.o;
    if (!longCand && !shortCand) return null;
    // analyze() é caro: só é chamado quando o RSI e a vela já qualificam o sinal.
    const trend = trendAt(bars, index);
    if (longCand && trend !== "baixa") {
      return { side: "compra", stopDistance, reason: `Reversão RSI sobrevendido (${rsiVal.toFixed(0)}) com vela compradora` };
    }
    if (shortCand && trend !== "alta") {
      return { side: "venda", stopDistance, reason: `Reversão RSI sobrecomprado (${rsiVal.toFixed(0)}) com vela vendedora` };
    }
    return null;
  }

  if (params.strategyId === "ia_logistic_pattern") {
    if (!iaModel || volRatio < params.minVolumeRatio) return null;
    const { pUp, pDown } = iaProbsAt(bars, index, iaModel);
    const buy = iaModel.up.passedGate && pUp >= params.iaProbThreshold;
    const sell = iaModel.down.passedGate && pDown >= params.iaProbThreshold;
    if (buy && (!sell || pUp >= pDown)) {
      return {
        side: "compra",
        stopDistance,
        reason: `Modelo IA P(alta)=${(pUp * 100).toFixed(1)}% >= ${(params.iaProbThreshold * 100).toFixed(0)}%`,
        iaProbability: pUp,
      };
    }
    if (sell) {
      return {
        side: "venda",
        stopDistance,
        reason: `Modelo IA P(baixa)=${(pDown * 100).toFixed(1)}% >= ${(params.iaProbThreshold * 100).toFixed(0)}%`,
        iaProbability: pDown,
      };
    }
  }

  return null;
}

function parseBarTime(time: string | undefined): number {
  if (!time) return Number.NaN;
  const t = time.trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(t)) return Date.parse(t);
  if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(t)) return Date.parse(`${t.replace(" ", "T")}${/[Zz]|[+-]\d{2}:?\d{2}$/.test(t) ? "" : "Z"}`);
  return Number.NaN;
}

export function computeMetrics(
  equityCurve: EquityPoint[],
  trades: BacktestTrade[],
  initialCapital: number,
  bars: Bar[],
  barsInMarket: number,
  periodsPerYear = 252,
): PerformanceMetrics {
  const finalCapital = equityCurve[equityCurve.length - 1]?.equity ?? initialCapital;
  const netProfit = finalCapital - initialCapital;
  const netReturnPct = initialCapital > 0 ? (netProfit / initialCapital) * 100 : 0;

  let maxDrawdownPct = 0;
  for (const pt of equityCurve) {
    if (pt.drawdownPct > maxDrawdownPct) maxDrawdownPct = pt.drawdownPct;
  }

  const barReturns: number[] = [];
  for (let i = 1; i < equityCurve.length; i++) {
    const prev = equityCurve[i - 1].equity;
    if (prev > 0) barReturns.push((equityCurve[i].equity - prev) / prev);
  }
  const meanRet = mean(barReturns);
  const sd = stdDev(barReturns);
  const ann = Math.sqrt(periodsPerYear);
  const sharpeRatio = sd > 1e-12 ? (meanRet / sd) * ann : 0;

  let downsideSquares = 0;
  for (const r of barReturns) if (r < 0) downsideSquares += r * r;
  const downsideDev = Math.sqrt(downsideSquares / Math.max(1, barReturns.length));
  const sortinoRatio = downsideDev > 1e-12 ? (meanRet / downsideDev) * ann : 0;

  const t0 = parseBarTime(bars[0]?.time);
  const t1 = parseBarTime(bars[bars.length - 1]?.time);
  const spanYears = Number.isFinite(t0) && Number.isFinite(t1) && t1 > t0 ? (t1 - t0) / (365.25 * 86_400_000) : Number.NaN;
  const years = Number.isFinite(spanYears) ? spanYears : Math.max(1 / periodsPerYear, bars.length / periodsPerYear);
  // Extrapolar CAGR de janelas < 3 meses é enganoso: nesses casos usa-se o retorno do período.
  const cagrPct =
    years >= 0.25
      ? initialCapital > 0 && finalCapital > 0
        ? (Math.pow(finalCapital / initialCapital, 1 / years) - 1) * 100
        : -100
      : netReturnPct;
  const calmarRatio = maxDrawdownPct > 0.01 ? cagrPct / maxDrawdownPct : 0;

  const wins = trades.filter((t) => t.netPnl > 0);
  const losses = trades.filter((t) => t.netPnl <= 0);
  const grossWin = wins.reduce((acc, t) => acc + t.netPnl, 0);
  const grossLoss = Math.abs(losses.reduce((acc, t) => acc + t.netPnl, 0));
  const profitFactor = grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? 99 : 0;

  const expectancyR = trades.length > 0 ? trades.reduce((acc, t) => acc + t.rMultiple, 0) / trades.length : 0;
  const avgWinR = wins.length > 0 ? wins.reduce((acc, t) => acc + t.rMultiple, 0) / wins.length : 0;
  const avgLossR = losses.length > 0 ? losses.reduce((acc, t) => acc + t.rMultiple, 0) / losses.length : 0;

  let maxConsecutiveLosses = 0;
  let streak = 0;
  for (const t of trades) {
    if (t.netPnl <= 0) {
      streak++;
      if (streak > maxConsecutiveLosses) maxConsecutiveLosses = streak;
    } else {
      streak = 0;
    }
  }

  const buyAndHoldReturnPct =
    bars.length >= 2 && bars[0].c > 0 ? ((bars[bars.length - 1].c - bars[0].c) / bars[0].c) * 100 : 0;

  return {
    totalTrades: trades.length,
    wins: wins.length,
    losses: losses.length,
    winRatePct: trades.length > 0 ? (wins.length / trades.length) * 100 : 0,
    netReturnPct,
    netProfit,
    maxDrawdownPct,
    sharpeRatio,
    sortinoRatio,
    calmarRatio,
    profitFactor,
    expectancyR,
    avgWinR,
    avgLossR,
    maxConsecutiveLosses,
    exposurePct: bars.length > 0 ? (barsInMarket / bars.length) * 100 : 0,
    buyAndHoldReturnPct,
    excessVsBuyHoldPct: netReturnPct - buyAndHoldReturnPct,
    cagrPct,
    periodsPerYear,
  };
}

export type BacktestOptions = {
  initialCapital: number;
  riskPct: number;
  params: StrategyParams;
  costs?: CostModel;
  startIndex?: number;
  endIndex?: number;
  iaModel?: IAPatternEvaluation | null;
};

export function runBacktest(dataset: MarketDataset, opts: BacktestOptions): BacktestResult {
  assertNotBrowserFrontend("runBacktest");
  const costs = { ...DEFAULT_COSTS_B3, ...(opts.costs ?? {}) };
  const bars = dataset.bars;
  const ind = getIndicators(bars);
  const ppy = periodsPerYearFor(dataset.meta.timeframe, dataset.meta.market);
  const start = Math.max(0, opts.startIndex ?? 0);
  const end = Math.min(bars.length - 1, opts.endIndex ?? bars.length - 1);
  const slipFactor = costs.slippagePct / 100;
  const mult = costs.multiplier;

  let equity = opts.initialCapital;
  let peak = equity;
  const trades: BacktestTrade[] = [];
  const equityCurve: EquityPoint[] = [];
  let barsInMarket = 0;
  const caps: SizingCaps = { leverage: 0, volume: 0, lot: 0, skippedNoSize: 0 };

  let openPos: {
    side: Side;
    signalBar: number;
    entryBar: number;
    entryPrice: number;
    stop: number;
    target: number;
    shares: number;
    riskPerUnit: number;
    reason: string;
    iaProbability?: number;
  } | null = null;

  let pendingSignal: Signal | null = null;
  let pendingSignalBar = -1;

  for (let i = start; i <= end; i++) {
    const bar = bars[i];

    if (!openPos && pendingSignal && i === pendingSignalBar + 1) {
      const entryPrice = pendingSignal.side === "compra" ? bar.o * (1 + slipFactor) : bar.o * (1 - slipFactor);
      const stop =
        pendingSignal.side === "compra" ? entryPrice - pendingSignal.stopDistance : entryPrice + pendingSignal.stopDistance;
      const target =
        pendingSignal.side === "compra"
          ? entryPrice + pendingSignal.stopDistance * opts.params.payoffR
          : entryPrice - pendingSignal.stopDistance * opts.params.payoffR;

      const volAvgAtSignal = ind.volAvg20[pendingSignalBar];
      const partPct = costs.maxVolumeParticipationPct ?? 0;
      const maxUnits = partPct > 0 && volAvgAtSignal > 0 ? (volAvgAtSignal * partPct) / 100 : undefined;
      const sized = positionSizeCapped(equity, opts.riskPct, entryPrice, stop, mult, {
        maxLeverage: costs.isFuture ? undefined : costs.maxLeverage,
        lotSize: costs.lotSize,
        maxUnits,
      });
      if (sized.cappedBy === "alavancagem") caps.leverage++;
      else if (sized.cappedBy === "volume") caps.volume++;
      else if (sized.cappedBy === "lote") caps.lot++;

      let units = sized.shares;
      if ((costs.marginPerContract ?? 0) > 0) units = Math.min(units, Math.floor(equity / (costs.marginPerContract as number)));
      if (units >= 1 && stop > 0 && target > 0) {
        openPos = {
          side: pendingSignal.side,
          signalBar: pendingSignalBar,
          entryBar: i,
          entryPrice,
          stop,
          target,
          shares: units,
          riskPerUnit: Math.abs(entryPrice - stop),
          reason: pendingSignal.reason,
          iaProbability: pendingSignal.iaProbability,
        };
      } else {
        caps.skippedNoSize++;
      }
      pendingSignal = null;
    }

    if (openPos) {
      barsInMarket++;
      let rawExit: number | null = null;
      let outcome: BacktestTrade["outcome"] | null = null;

      if (openPos.side === "compra") {
        if (bar.o <= openPos.stop) {
          rawExit = bar.o;
          outcome = "stop";
        } else if (bar.o >= openPos.target) {
          rawExit = bar.o;
          outcome = "alvo";
        } else if (bar.l <= openPos.stop) {
          rawExit = openPos.stop;
          outcome = "stop";
        } else if (bar.h >= openPos.target) {
          rawExit = openPos.target;
          outcome = "alvo";
        }
      } else {
        if (bar.o >= openPos.stop) {
          rawExit = bar.o;
          outcome = "stop";
        } else if (bar.o <= openPos.target) {
          rawExit = bar.o;
          outcome = "alvo";
        } else if (bar.h >= openPos.stop) {
          rawExit = openPos.stop;
          outcome = "stop";
        } else if (bar.l <= openPos.target) {
          rawExit = openPos.target;
          outcome = "alvo";
        }
      }

      if (outcome == null && i - openPos.entryBar >= opts.params.maxBars) {
        rawExit = bar.c;
        outcome = "tempo";
      }
      if (outcome == null && i === end) {
        rawExit = bar.c;
        outcome = "fim_serie";
      }

      if (outcome != null && rawExit != null) {
        const exitPrice = openPos.side === "compra" ? rawExit * (1 - slipFactor) : rawExit * (1 + slipFactor);
        const grossPnl =
          (openPos.side === "compra" ? exitPrice - openPos.entryPrice : openPos.entryPrice - exitPrice) * openPos.shares * mult;
        const turnover = (openPos.entryPrice + exitPrice) * openPos.shares * mult;
        const barsHeld = i - openPos.entryBar + 1;
        const borrowCost =
          openPos.side === "venda"
            ? openPos.entryPrice * openPos.shares * mult * ((costs.isFuture ? 0 : costs.shortBorrowPctYear ?? 0) / 100) * (barsHeld / ppy)
            : 0;
        const totalCosts = turnover * (costs.feePct / 100) + costs.commissionFixed * 2 + (costs.perContractFee ?? 0) * openPos.shares * 2 + borrowCost;
        const netPnl = grossPnl - totalCosts;
        const riskCash = openPos.riskPerUnit * openPos.shares * mult;
        const rMultiple = riskCash > 0 ? netPnl / riskCash : 0;

        equity += netPnl;
        trades.push({
          id: trades.length + 1,
          side: openPos.side,
          signalBar: openPos.signalBar,
          entryBar: openPos.entryBar,
          exitBar: i,
          entryTime: bars[openPos.entryBar]?.time ?? String(openPos.entryBar),
          exitTime: bar.time ?? String(i),
          entryPrice: openPos.entryPrice,
          exitPrice,
          stop: openPos.stop,
          target: openPos.target,
          shares: openPos.shares,
          grossPnl,
          costs: totalCosts,
          netPnl,
          rMultiple,
          borrowCost,
          outcome,
          reason: openPos.reason,
          iaProbability: openPos.iaProbability,
        });
        openPos = null;
      }
    }

    if (!openPos && i < end) {
      const sig = evaluateSignalAt(bars, i, opts.params, opts.iaModel);
      if (sig) {
        pendingSignal = sig;
        pendingSignalBar = i;
      }
    }

    // Marcação a mercado: posição aberta entra na curva pelo fechamento da barra, líquida de custos estimados.
    let markToMarket = 0;
    if (openPos) {
      const px = bar.c;
      const gross = (openPos.side === "compra" ? px - openPos.entryPrice : openPos.entryPrice - px) * openPos.shares * mult;
      const estExit = px * slipFactor * openPos.shares * mult;
      const estFees = (openPos.entryPrice + px) * openPos.shares * mult * (costs.feePct / 100) + costs.commissionFixed * 2 + (costs.perContractFee ?? 0) * openPos.shares * 2;
      markToMarket = gross - estExit - estFees;
    }
    const equityMtm = equity + markToMarket;
    peak = Math.max(peak, equityMtm);
    const drawdownPct = peak > 0 ? ((peak - equityMtm) / peak) * 100 : 0;
    equityCurve.push({ bar: i, time: bar.time ?? String(i), equity: equityMtm, drawdownPct });
  }

  const subBars = bars.slice(start, end + 1);
  const metrics = computeMetrics(equityCurve, trades, opts.initialCapital, subBars, barsInMarket, ppy);
  const iaFingerprint = opts.iaModel
    ? { w: opts.iaModel.up.weights, b: opts.iaModel.up.bias, wd: opts.iaModel.down.weights, bd: opts.iaModel.down.bias }
    : null;
  const configHash = sha256Hex(
    JSON.stringify({
      v: ENGINE_VERSION,
      ds: dataset.meta.sha256,
      start,
      end,
      capital: opts.initialCapital,
      riskPct: opts.riskPct,
      params: opts.params,
      costs,
      ia: iaFingerprint,
    }),
  );

  return {
    engineVersion: ENGINE_VERSION,
    configHash,
    sizingCaps: caps,
    datasetMeta: dataset.meta,
    params: opts.params,
    costs,
    initialCapital: opts.initialCapital,
    finalCapital: equity,
    metrics,
    trades,
    equityCurve,
    windowLabel: `${subBars[0]?.time ?? start} → ${subBars[subBars.length - 1]?.time ?? end}`,
  };
}
