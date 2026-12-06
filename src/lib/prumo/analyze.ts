import type {
  Analysis,
  Bar,
  CandleHit,
  ConfluenceScan,
  PatternHit,
  RsiReading,
  ScanOptions,
  SchoolWeights,
  Side,
  SignalFactor,
  Swing,
  Trendline,
  Zone,
} from "./types.ts";
import { DEFAULT_SCHOOL_WEIGHTS } from "./types.ts";
import { getIndicators } from "./indicators.ts";

function body(b: Bar) {
  return Math.abs(b.c - b.o);
}
function range(b: Bar) {
  return Math.max(1e-9, b.h - b.l);
}
function upper(b: Bar) {
  return b.h - Math.max(b.o, b.c);
}
function lower(b: Bar) {
  return Math.min(b.o, b.c) - b.l;
}
function bull(b: Bar) {
  return b.c >= b.o;
}
function bear(b: Bar) {
  return b.c < b.o;
}

/** Wilder ATR (RMA of true range). Uses high-low for the first bar. */
export function atr(bars: Bar[], n = 14): number {
  if (!Number.isInteger(n) || n < 1 || bars.length === 0) return 0;
  const trs = bars.map((bar, i) => {
    if (i === 0) return Math.max(0, bar.h - bar.l);
    const previousClose = bars[i - 1].c;
    return Math.max(bar.h - bar.l, Math.abs(bar.h - previousClose), Math.abs(bar.l - previousClose));
  });
  if (trs.length < n) return trs.reduce((sum, value) => sum + value, 0) / trs.length;
  let value = trs.slice(0, n).reduce((sum, item) => sum + item, 0) / n;
  for (let i = n; i < trs.length; i++) value = (value * (n - 1) + trs[i]) / n;
  return value;
}

export function sma(bars: Bar[], n: number): (number | null)[] {
  const out: (number | null)[] = [];
  let sum = 0;
  for (let i = 0; i < bars.length; i++) {
    sum += bars[i].c;
    if (i >= n) sum -= bars[i - n].c;
    out.push(i >= n - 1 ? sum / n : null);
  }
  return out;
}

/** RSI using Wilder's smoothing, matching the commonly used RSI(14). */
export function rsi(bars: Bar[], n = 14): number | null {
  if (!Number.isInteger(n) || n < 1 || bars.length <= n) return null;
  let averageGain = 0;
  let averageLoss = 0;
  for (let i = 1; i <= n; i++) {
    const delta = bars[i].c - bars[i - 1].c;
    averageGain += Math.max(0, delta);
    averageLoss += Math.max(0, -delta);
  }
  averageGain /= n;
  averageLoss /= n;
  for (let i = n + 1; i < bars.length; i++) {
    const delta = bars[i].c - bars[i - 1].c;
    averageGain = (averageGain * (n - 1) + Math.max(0, delta)) / n;
    averageLoss = (averageLoss * (n - 1) + Math.max(0, -delta)) / n;
  }
  if (averageGain === 0 && averageLoss === 0) return 50;
  if (averageLoss === 0) return 100;
  if (averageGain === 0) return 0;
  const rs = averageGain / averageLoss;
  return 100 - 100 / (1 + rs);
}

/** Série completa de RSI Wilder (null até ter período suficiente). */
export function rsiSeries(bars: Bar[], n = 14): (number | null)[] {
  const out: (number | null)[] = new Array(bars.length).fill(null);
  if (!Number.isInteger(n) || n < 1 || bars.length <= n) return out;
  let averageGain = 0;
  let averageLoss = 0;
  for (let i = 1; i <= n; i++) {
    const delta = bars[i].c - bars[i - 1].c;
    averageGain += Math.max(0, delta);
    averageLoss += Math.max(0, -delta);
  }
  averageGain /= n;
  averageLoss /= n;
  const valueAt = (ag: number, al: number) => {
    if (ag === 0 && al === 0) return 50;
    if (al === 0) return 100;
    if (ag === 0) return 0;
    return 100 - 100 / (1 + ag / al);
  };
  out[n] = valueAt(averageGain, averageLoss);
  for (let i = n + 1; i < bars.length; i++) {
    const delta = bars[i].c - bars[i - 1].c;
    averageGain = (averageGain * (n - 1) + Math.max(0, delta)) / n;
    averageLoss = (averageLoss * (n - 1) + Math.max(0, -delta)) / n;
    out[i] = valueAt(averageGain, averageLoss);
  }
  return out;
}

/**
 * Leitura contextual do RSI: zona, inclinação, regime, divergência rigorosa e RSI(7) de contexto.
 * Baseado na tradição de Wilder e no uso prudente de Murphy (indicador atrasa; divergência é pista, não ordem).
 */
export function readRsi(
  bars: Bar[],
  trend: Analysis["trend"],
  swings: Swing[],
  n = 14,
): RsiReading {
  const empty: RsiReading = {
    value: null,
    valueFast: null,
    zone: "indisponível",
    slope: "indisponível",
    regime: "indisponível",
    divergence: "indisponível",
    contextNote: "RSI ainda sem histórico suficiente (precisa de mais barras fechadas).",
    limitNote: "RSI mede momentum relativo do fechamento; não prevê o próximo giro sozinho.",
    series: [],
    seriesFast: [],
  };
  if (bars.length <= n + 5) return empty;

  const series = rsiSeries(bars, n);
  const seriesFast = rsiSeries(bars, 7);
  const value = series[series.length - 1];
  const valueFast = seriesFast[seriesFast.length - 1];
  if (value == null) return { ...empty, series, seriesFast };

  // Zona clássica 30/70 com faixas intermediárias para leitura mais fina.
  let zone: RsiReading["zone"] = "neutro";
  if (value < 30) zone = "sobrevenda";
  else if (value < 45) zone = "neutro-baixo";
  else if (value <= 55) zone = "neutro";
  else if (value <= 70) zone = "neutro-alto";
  else zone = "sobrecompra";

  // Inclinação: média das últimas 5 variações válidas.
  const recent: number[] = [];
  for (let i = series.length - 1; i >= 1 && recent.length < 5; i--) {
    const a = series[i];
    const b = series[i - 1];
    if (a != null && b != null) recent.push(a - b);
  }
  const avgDelta = recent.length ? recent.reduce((s, d) => s + d, 0) / recent.length : 0;
  const slope: RsiReading["slope"] =
    avgDelta > 0.6 ? "subindo" : avgDelta < -0.6 ? "caindo" : "plano";

  // Regime à la Wilder: em tendência de alta o RSI costuma oscilar alto (40–80);
  // em baixa, baixo (20–60). Olhamos a mediana aproximada das últimas 14 leituras.
  const window: number[] = [];
  for (let i = series.length - 1; i >= 0 && window.length < 14; i--) {
    if (series[i] != null) window.push(series[i] as number);
  }
  const sorted = [...window].sort((a, b) => a - b);
  const mid = sorted[Math.floor(sorted.length / 2)] ?? value;
  let regime: RsiReading["regime"] = "oscilação";
  if (mid >= 52 && value >= 40) regime = "tendência de alta";
  else if (mid <= 48 && value <= 60) regime = "tendência de baixa";

  // Divergência mais rigorosa:
  // - mínimo 5 barras entre giros
  // - diferença de preço >= 0.4% do preço
  // - diferença de RSI >= 4 pontos
  // - segundo giro nos últimos 25% da série (atualidade)
  let divergence: RsiReading["divergence"] = "nenhuma";
  const minGap = 5;
  const minPricePct = 0.004;
  const minRsiGap = 4;
  const recentCut = Math.floor(bars.length * 0.75);
  const lows = swings.filter((s) => s.kind === "baixa").slice(-4);
  const highs = swings.filter((s) => s.kind === "alta").slice(-4);
  if (lows.length >= 2) {
    const a = lows[lows.length - 2];
    const b = lows[lows.length - 1];
    const ra = series[a.i];
    const rb = series[b.i];
    const barGap = b.i - a.i;
    const priceOk = a.price > 0 && (a.price - b.price) / a.price >= minPricePct;
    if (
      ra != null &&
      rb != null &&
      barGap >= minGap &&
      b.i >= recentCut &&
      priceOk &&
      b.price < a.price &&
      rb > ra + minRsiGap
    ) {
      divergence = "alta";
    }
  }
  if (divergence === "nenhuma" && highs.length >= 2) {
    const a = highs[highs.length - 2];
    const b = highs[highs.length - 1];
    const ra = series[a.i];
    const rb = series[b.i];
    const barGap = b.i - a.i;
    const priceOk = a.price > 0 && (b.price - a.price) / a.price >= minPricePct;
    if (
      ra != null &&
      rb != null &&
      barGap >= minGap &&
      b.i >= recentCut &&
      priceOk &&
      b.price > a.price &&
      rb < ra - minRsiGap
    ) {
      divergence = "baixa";
    }
  }

  // Nota de contexto cruzando tendência de preço.
  let contextNote = `RSI ${value.toFixed(0)} em zona ${zone}, inclinação ${slope}.`;
  if (trend === "alta" && zone === "sobrecompra") {
    contextNote =
      `RSI ${value.toFixed(0)} em sobrecompra dentro de tendência de alta: comum em pernas fortes; ` +
      `não é, sozinho, sinal de venda. Observe se perde o regime (queda sustentada abaixo de ~40).`;
  } else if (trend === "baixa" && zone === "sobrevenda") {
    contextNote =
      `RSI ${value.toFixed(0)} em sobrevenda dentro de tendência de baixa: comum em pernas de queda; ` +
      `não é, sozinho, sinal de compra. Observe se recupera o regime (alta sustentada acima de ~60).`;
  } else if (trend === "alta" && zone === "sobrevenda") {
    contextNote =
      `RSI ${value.toFixed(0)} sobrevendido em tendência de alta: possível esticamento de pullback. ` +
      `Ganha peso se houver suporte/zona e vela de rejeição — ainda assim é filtro, não gatilho isolado.`;
  } else if (trend === "baixa" && zone === "sobrecompra") {
    contextNote =
      `RSI ${value.toFixed(0)} sobrecomprado em tendência de baixa: possível esticamento de rally. ` +
      `Ganha peso junto de resistência e vela de rejeição — filtro, não ordem.`;
  } else if (divergence === "alta") {
    contextNote =
      `Divergência de alta: preço fez mínima mais baixa e o RSI mínima mais alta. ` +
      `Pista de perda de momentum de venda; só opera com confirmação de estrutura/vela.`;
  } else if (divergence === "baixa") {
    contextNote =
      `Divergência de baixa: preço fez máxima mais alta e o RSI máxima mais baixa. ` +
      `Pista de perda de momentum de compra; só opera com confirmação de estrutura/vela.`;
  } else if (regime === "tendência de alta") {
    contextNote = `RSI ${value.toFixed(0)} em regime de tendência de alta (oscilando elevado). Pullbacks que mantêm o RSI acima de ~40 costumam ser pausa, não virada.`;
  } else if (regime === "tendência de baixa") {
    contextNote = `RSI ${value.toFixed(0)} em regime de tendência de baixa (oscilando rebaixado). Rallies que não recuperam ~60 costumam ser pausa, não virada.`;
  }

  let limitNote =
    "RSI atrasa o preço e mede só a força relativa dos fechamentos. Extremo não inverte o gráfico; " +
    "divergência é hipótese até a estrutura confirmar. Não use como oráculo isolado.";
  if (valueFast != null) {
    limitNote += ` RSI(7)=${valueFast.toFixed(0)} é mais rápido e mais ruidoso — só contexto de curto prazo.`;
  }

  return {
    value,
    valueFast: valueFast ?? null,
    zone,
    slope,
    regime,
    divergence,
    contextNote,
    limitNote,
    series,
    seriesFast,
  };
}

export function swingsOf(bars: Bar[], pct = 0.023): Swing[] {
  if (bars.length < 3) return [];
  const out: Swing[] = [];
  let hip = bars[0].h;
  let hii = 0;
  let lop = bars[0].l;
  let loi = 0;
  let dir: 1 | -1 | 0 = 0;

  for (let i = 1; i < bars.length; i++) {
    const b = bars[i];
    if (dir === 0) {
      if (b.h > hip) {
        hip = b.h;
        hii = i;
      }
      if (b.l < lop) {
        lop = b.l;
        loi = i;
      }
      if ((hip - lop) / hip >= pct && hii !== loi) {
        if (hii < loi) {
          out.push({ i: hii, price: hip, kind: "alta" });
          dir = -1;
          lop = b.l;
          loi = i;
        } else {
          out.push({ i: loi, price: lop, kind: "baixa" });
          dir = 1;
          hip = b.h;
          hii = i;
        }
      }
      continue;
    }
    if (dir === 1) {
      if (b.h >= hip) {
        hip = b.h;
        hii = i;
      } else if ((hip - b.l) / hip >= pct) {
        out.push({ i: hii, price: hip, kind: "alta" });
        dir = -1;
        lop = b.l;
        loi = i;
      }
    } else if (b.l <= lop) {
      lop = b.l;
      loi = i;
    } else if ((b.h - lop) / lop >= pct) {
      out.push({ i: loi, price: lop, kind: "baixa" });
      dir = 1;
      hip = b.h;
      hii = i;
    }
  }
  return out;
}

function trendOf(swings: Swing[], bars: Bar[]) {
  const highs = swings.filter((s) => s.kind === "alta");
  const lows = swings.filter((s) => s.kind === "baixa");
  if (highs.length >= 2 && lows.length >= 2) {
    const h1 = highs[highs.length - 2];
    const h2 = highs[highs.length - 1];
    const l1 = lows[lows.length - 2];
    const l2 = lows[lows.length - 1];
    const hh = h2.price > h1.price * 1.004;
    const hl = l2.price > l1.price * 1.004;
    const lh = h2.price < h1.price * 0.996;
    const ll = l2.price < l1.price * 0.996;
    if (hh && hl) {
      return {
        trend: "alta" as const,
        trendNote:
          "Topos e fundos ascendentes. A leitura clássica trata isso como tendência de alta enquanto o último fundo relevante segurar.",
      };
    }
    if (lh && ll) {
      return {
        trend: "baixa" as const,
        trendNote:
          "Topos e fundos descendentes. A tendência de baixa vale até um fundo deixar de ser rompido e um topo superar o anterior.",
      };
    }
    return {
      trend: "lateral" as const,
      trendNote:
        "Giros mistos. Sem sequência limpa de topos e fundos, o preço está em equilíbrio — romper é hipótese, não fato.",
    };
  }
  const a = bars[Math.max(0, bars.length - 30)].c;
  const b = bars[bars.length - 1].c;
  if (b > a * 1.03) {
    return {
      trend: "alta" as const,
      trendNote: "A perna recente sobe, mas ainda não há dois topos e dois fundos para cravar a estrutura.",
    };
  }
  if (b < a * 0.97) {
    return {
      trend: "baixa" as const,
      trendNote: "A perna recente cai, mas a estrutura de topos e fundos ainda está incompleta.",
    };
  }
  return {
    trend: "lateral" as const,
    trendNote: "Ainda há poucos giros para declarar tendência. Preço sem estrutura clara é range até prova em contrário.",
  };
}

function zonesOf(swings: Swing[], last: number): Zone[] {
  const ordered = [...swings].sort((a, b) => a.price - b.price);
  const groups: Swing[][] = [];
  for (const swing of ordered) {
    const group = groups.find((g) => Math.abs(g[0].price - swing.price) / g[0].price < 0.014);
    if (group) group.push(swing);
    else groups.push([swing]);
  }
  return groups
    .filter((g) => g.length >= 2)
    .map((g) => {
      const price = g.reduce((sum, s) => sum + s.price, 0) / g.length;
      const pad = price * 0.0035;
      const role: Zone["role"] =
        price < last * 0.996 ? "suporte" : price > last * 1.004 ? "resistência" : "eixo";
      return { price, low: price - pad, high: price + pad, touches: g.length, role };
    })
    .sort((a, b) => b.touches - a.touches)
    .slice(0, 4);
}

function trendlineOf(swings: Swing[], trend: Analysis["trend"]): Trendline | null {
  if (trend === "alta") {
    const lows = swings.filter((s) => s.kind === "baixa");
    if (lows.length < 2) return null;
    const a = lows[lows.length - 2];
    const b = lows[lows.length - 1];
    if (b.price <= a.price) return null;
    return { kind: "suporte dinâmico", i1: a.i, p1: a.price, i2: b.i, p2: b.price };
  }
  if (trend === "baixa") {
    const highs = swings.filter((s) => s.kind === "alta");
    if (highs.length < 2) return null;
    const a = highs[highs.length - 2];
    const b = highs[highs.length - 1];
    if (b.price >= a.price) return null;
    return { kind: "resistência dinâmica", i1: a.i, p1: a.price, i2: b.i, p2: b.price };
  }
  return null;
}

function afterStatus(
  bars: Bar[],
  from: number,
  breakPrice: number,
  failPrice: number,
  bias: "alta" | "baixa",
): PatternHit["status"] {
  for (const bar of bars) {
    if (bar.t <= from) continue;
    const broke = bias === "baixa" ? bar.c < breakPrice : bar.c > breakPrice;
    const failed = bias === "baixa" ? bar.c > failPrice : bar.c < failPrice;
    if (broke) return "rompido";
    if (failed) return "falhou";
  }
  return "em formação";
}

function doubleExtreme(bars: Bar[], swings: Swing[], kind: "alta" | "baixa"): PatternHit | null {
  const primary = swings.filter((s) => s.kind === kind);
  const other = kind === "alta" ? "baixa" : "alta";
  for (let n = primary.length - 1; n >= 1; n--) {
    const second = primary[n];
    const first = primary[n - 1];
    if (second.i - first.i < 6 || second.i - first.i > 48) continue;
    const mid = (first.price + second.price) / 2;
    if (Math.abs(first.price - second.price) / mid > 0.028) continue;
    const between = swings.filter((s) => s.kind === other && s.i > first.i && s.i < second.i);
    if (!between.length) continue;
    const neckSwing =
      kind === "alta"
        ? between.reduce((m, s) => (s.price < m.price ? s : m))
        : between.reduce((m, s) => (s.price > m.price ? s : m));
    const depth = Math.abs(mid - neckSwing.price) / mid;
    if (depth < 0.02) continue;
    const bias = kind === "alta" ? "baixa" : "alta";
    const peak = kind === "alta" ? Math.max(first.price, second.price) : Math.min(first.price, second.price);
    const status = afterStatus(bars, second.i, neckSwing.price, peak, bias);
    const name = kind === "alta" ? "Topo duplo" : "Fundo duplo";
    return {
      name,
      bias,
      from: first.i,
      to: second.i,
      status,
      neck: neckSwing.price,
      points: [
        { i: first.i, price: first.price },
        { i: neckSwing.i, price: neckSwing.price },
        { i: second.i, price: second.price },
      ],
      note:
        status === "rompido"
          ? "O eixo entre os dois extremos foi rompido no fechamento. A projeção clássica existe; o resultado desta série é uma amostra."
          : status === "falhou"
            ? "O preço atravessou o extremo e invalidou a figura. Figura desenhada não é figura confirmada."
            : "Dois extremos no mesmo preço, com vale ou pico entre eles. Sem rompimento do eixo, ainda é desenho.",
    };
  }
  return null;
}

function headShoulders(bars: Bar[], swings: Swing[], inverse: boolean): PatternHit | null {
  const highs = swings.filter((s) => s.kind === (inverse ? "baixa" : "alta"));
  const lows = swings.filter((s) => s.kind === (inverse ? "alta" : "baixa"));
  for (let n = highs.length - 1; n >= 2; n--) {
    const right = highs[n];
    const head = highs[n - 1];
    const left = highs[n - 2];
    const prominent = inverse
      ? head.price < left.price * 0.985 && head.price < right.price * 0.985
      : head.price > left.price * 1.015 && head.price > right.price * 1.015;
    if (!prominent) continue;
    const shoulderGap = Math.abs(left.price - right.price) / head.price;
    if (shoulderGap > 0.045) continue;
    if (right.i - left.i < 10) continue;
    const neckPts = lows.filter((s) => s.i > left.i && s.i < right.i);
    if (neckPts.length < 1) continue;
    const neck = neckPts.reduce((sum, s) => sum + s.price, 0) / neckPts.length;
    const bias = inverse ? "alta" : "baixa";
    const fail = inverse ? Math.min(left.price, right.price, head.price) : Math.max(left.price, right.price, head.price);
    const status = afterStatus(bars, right.i, neck, fail, bias);
    return {
      name: inverse ? "OCO invertido" : "Ombro-cabeça-ombro",
      bias,
      from: left.i,
      to: right.i,
      status,
      neck,
      points: [
        { i: left.i, price: left.price },
        { i: head.i, price: head.price },
        { i: right.i, price: right.price },
      ],
      note:
        status === "rompido"
          ? "Neckline rompida no fechamento. Ombros parecidos e cabeça destacada — ainda assim, um gráfico é n=1."
          : status === "falhou"
            ? "A cabeça foi superada de novo. A figura deixou de valer como leitura de reversão."
            : "Três extremos, o do meio destacado, ombros na mesma faixa. Falta o fechamento além da neckline.",
    };
  }
  return null;
}

function contraction(bars: Bar[], swings: Swing[]): PatternHit | null {
  const highs = swings.filter((s) => s.kind === "alta");
  const lows = swings.filter((s) => s.kind === "baixa");
  if (highs.length < 2 || lows.length < 2) return null;
  const h1 = highs[highs.length - 2];
  const h2 = highs[highs.length - 1];
  const l1 = lows[lows.length - 2];
  const l2 = lows[lows.length - 1];
  if (Math.max(h2.i, l2.i) - Math.min(h1.i, l1.i) < 8) return null;
  const hs = (h2.price - h1.price) / Math.max(1, h2.i - h1.i);
  const ls = (l2.price - l1.price) / Math.max(1, l2.i - l1.i);
  const mid = (h2.price + l2.price) / 2;
  const highsClose = Math.abs(h2.price - h1.price) / mid < 0.012;
  const lowsClose = Math.abs(l2.price - l1.price) / mid < 0.012;
  const early = Math.abs(h1.price - l1.price);
  const late = Math.abs(h2.price - l2.price);
  const tighter = late < early * 0.92;
  const points = [
    { i: h1.i, price: h1.price },
    { i: h2.i, price: h2.price },
    { i: l1.i, price: l1.price },
    { i: l2.i, price: l2.price },
  ];
  const from = Math.min(h1.i, l1.i);
  const to = Math.max(h2.i, l2.i);

  if (highsClose && ls > 0 && tighter) {
    const status = afterStatus(bars, to, h2.price, l2.price, "alta");
    return {
      name: "Triângulo ascendente",
      bias: "alta",
      from,
      to,
      status,
      neck: h2.price,
      points,
      note: "Resistência quase horizontal e fundos mais altos. O viés clássico é de alta só depois do fechamento acima do teto.",
    };
  }
  if (lowsClose && hs < 0 && tighter) {
    const status = afterStatus(bars, to, l2.price, h2.price, "baixa");
    return {
      name: "Triângulo descendente",
      bias: "baixa",
      from,
      to,
      status,
      neck: l2.price,
      points,
      note: "Suporte quase horizontal e topos mais baixos. Sem fechamento abaixo do piso, é compressão, não rompimento.",
    };
  }
  if (hs < 0 && ls > 0 && tighter) {
    const status = afterStatus(bars, to, h2.price, l2.price, "alta");
    return {
      name: "Triângulo simétrico",
      bias: "alta",
      from,
      to,
      status,
      neck: h2.price,
      points,
      note: "Topos caindo e fundos subindo. O lado do rompimento não está no desenho — está no fechamento.",
    };
  }
  if (hs > 0 && ls > 0 && tighter) {
    const status = afterStatus(bars, to, l2.price, h2.price, "baixa");
    return {
      name: "Cunha ascendente",
      bias: "baixa",
      from,
      to,
      status,
      neck: l2.price,
      points,
      note: "As duas bordas sobem e o intervalo aperta. O viés clássico é de baixa, e ele falha com frequência quando a tendência maior é forte.",
    };
  }
  if (hs < 0 && ls < 0 && tighter) {
    const status = afterStatus(bars, to, h2.price, l2.price, "alta");
    return {
      name: "Cunha descendente",
      bias: "alta",
      from,
      to,
      status,
      neck: h2.price,
      points,
      note: "As duas bordas caem e o intervalo aperta. O viés clássico é de alta apenas se o preço fechar fora da borda superior.",
    };
  }
  return null;
}

function flag(bars: Bar[], swings: Swing[]): PatternHit | null {
  let best: PatternHit | null = null;
  for (let i = 2; i < swings.length; i++) {
    const a = swings[i - 2];
    const b = swings[i - 1];
    const c = swings[i];
    const spanBars = b.i - a.i;
    if (spanBars < 3 || spanBars > 42) continue;
    const up = a.kind === "baixa" && b.kind === "alta" && c.kind === "baixa";
    const down = a.kind === "alta" && b.kind === "baixa" && c.kind === "alta";
    if (!up && !down) continue;
    const span = Math.abs(b.price - a.price);
    if (span / Math.max(a.price, 1e-6) < 0.045) continue;
    const retrace = Math.abs(b.price - c.price) / span;
    if (retrace < 0.18 || retrace > 0.58) continue;
    const dir: "alta" | "baixa" = up ? "alta" : "baixa";
    const status = afterStatus(bars, c.i, b.price, c.price, dir);
    best = {
      name: dir === "alta" ? "Bandeira de alta" : "Bandeira de baixa",
      bias: dir,
      from: a.i,
      to: c.i,
      status,
      neck: b.price,
      points: [
        { i: a.i, price: a.price },
        { i: b.i, price: b.price },
        { i: c.i, price: c.price },
      ],
      note:
        status === "rompido"
          ? "Impulso, pausa que não devolveu o movimento, e fechamento a favor. A pausa sozinha não é entrada."
          : status === "falhou"
            ? "A pausa devolveu o impulso. A bandeira deixou de ser leitura válida."
            : "Há impulso e uma pausa rasa. Sem fechamento fora da pausa, a bandeira está incompleta.",
    };
  }
  return best;
}

function failedBreak(bars: Bar[]): PatternHit | null {
  const unit = Math.max(atr(bars), 0.02);
  let found: PatternHit | null = null;
  const newest = bars.length - 36;
  for (let i = 20; i < bars.length - 1; i++) {
    const prior = bars.slice(Math.max(0, i - 18), i);
    if (prior.length < 10) continue;
    const hi = Math.max(...prior.map((b) => b.h));
    const lo = Math.min(...prior.map((b) => b.l));
    const typical = [...prior].map((b) => b.h - b.l).sort((a, b) => a - b)[Math.floor(prior.length / 2)] || unit;
    const mid = (hi + lo) / 2;
    if (hi - lo < typical * 2.2) continue;
    const bar = bars[i];
    if (bar.c > hi && bar.c - hi > typical * 0.8) {
      const back = bars.slice(i + 1, i + 10).find((b) => b.c < mid);
      if (back && back.t >= newest) {
        found = {
          name: "Rompimento falho de alta",
          bias: "baixa",
          from: prior[0].t,
          to: back.t,
          status: "rompido",
          neck: hi,
          points: [
            { i: bar.t, price: bar.h },
            { i: back.t, price: back.c },
          ],
          note: "Fechou fora da máxima do intervalo e voltou além do meio. Quem comprou a força ficou do lado errado nesta amostra.",
        };
      }
    }
    if (bar.c < lo && lo - bar.c > typical * 0.8) {
      const back = bars.slice(i + 1, i + 10).find((b) => b.c > mid);
      if (back && back.t >= newest) {
        found = {
          name: "Rompimento falho de baixa",
          bias: "alta",
          from: prior[0].t,
          to: back.t,
          status: "rompido",
          neck: lo,
          points: [
            { i: bar.t, price: bar.l },
            { i: back.t, price: back.c },
          ],
          note: "Fechou fora da mínima do intervalo e voltou além do meio. A fraqueza não se sustentou.",
        };
      }
    }
  }
  return found;
}

function candleHits(bars: Bar[], swings: Swing[]): CandleHit[] {
  const hits: CandleHit[] = [];
  const unit = Math.max(atr(bars), 0.02);
  const priorDown = (i: number) => bars[Math.max(0, i - 1)].c - bars[Math.max(0, i - 12)].c < 0;
  const priorUp = (i: number) => bars[Math.max(0, i - 1)].c - bars[Math.max(0, i - 12)].c > 0;

  for (let i = 1; i < bars.length; i++) {
    const b = bars[i];
    const p = bars[i - 1];
    const r = range(b);
    const bd = body(b);
    if (r < unit * 0.28) continue;

    if (bd / r <= 0.12) {
      hits.push({
        i,
        name: "Doji",
        bias: "neutro",
        note: "Abertura e fechamento quase no mesmo preço. Equilíbrio, não ordem de entrada.",
      });
    }

    const hammerShape = lower(b) >= bd * 2 && upper(b) <= Math.max(bd, r * 0.18) && bd / r < 0.45;
    if (hammerShape && priorDown(i)) {
      hits.push({
        i,
        name: "Martelo",
        bias: "alta",
        note: "Sombra inferior longa depois de queda. Compradores apareceram; a confirmação é o fechamento seguinte.",
      });
    } else if (hammerShape && priorUp(i)) {
      hits.push({
        i,
        name: "Enforcado",
        bias: "baixa",
        note: "O mesmo desenho do martelo, depois de alta. Sozinho é alerta, não reversão fechada.",
      });
    }

    const star = upper(b) >= bd * 2 && lower(b) <= Math.max(bd, r * 0.18) && bd / r < 0.4;
    if (star && priorUp(i)) {
      hits.push({
        i,
        name: "Estrela cadente",
        bias: "baixa",
        note: "Sombra superior longa após avanço. Rejeição de preço, válida como alerta no contexto de resistência.",
      });
    }

    if (bd / r >= 0.9 && r > unit * 1.55) {
      hits.push({
        i,
        name: bull(b) ? "Marubozu de alta" : "Marubozu de baixa",
        bias: bull(b) ? "alta" : "baixa",
        note: "Corpo dominante, quase sem sombra, e alcance largo. Pressão de um lado — a barra seguinte pode continuar ou exaurir.",
      });
    }

    const engulfs =
      bull(b) !== bull(p) &&
      Math.max(b.o, b.c) >= Math.max(p.o, p.c) &&
      Math.min(b.o, b.c) <= Math.min(p.o, p.c) &&
      bd > body(p);
    if (engulfs && bull(b) && bear(p)) {
      hits.push({
        i,
        name: "Engolfo de alta",
        bias: "alta",
        note: "O corpo de alta cobre o corpo anterior de baixa. Força relativa mudou nesta barra.",
      });
    } else if (engulfs && bear(b) && bull(p)) {
      hits.push({
        i,
        name: "Engolfo de baixa",
        bias: "baixa",
        note: "O corpo de baixa cobre o corpo anterior de alta. Sem localização (resistência, exaustão), é só uma barra larga.",
      });
    }

    const insideBody =
      Math.max(b.o, b.c) <= Math.max(p.o, p.c) && Math.min(b.o, b.c) >= Math.min(p.o, p.c);
    if (insideBody && body(p) > bd && body(p) / range(p) > 0.45) {
      hits.push({
        i,
        name: bull(b) ? "Harami de alta" : "Harami de baixa",
        bias: bull(b) ? "alta" : "baixa",
        note: "O corpo ficou dentro do corpo anterior. Indecisão depois de impulso — espere o fechamento que sai da mãe.",
      });
    }

    if (i >= 2) {
      const a = bars[i - 2];
      const mid = bars[i - 1];
      if (
        bear(a) &&
        body(a) / range(a) > 0.45 &&
        body(mid) < body(a) * 0.45 &&
        bull(b) &&
        b.c > (a.o + a.c) / 2 &&
        b.c < a.o
      ) {
        hits.push({
          i,
          name: "Estrela da manhã",
          bias: "alta",
          note: "Queda, pausa pequena, e alta que recupera além do meio da primeira barra. Reversão de três tempos.",
        });
      }
      if (
        bull(a) &&
        body(a) / range(a) > 0.45 &&
        body(mid) < body(a) * 0.45 &&
        bear(b) &&
        b.c < (a.o + a.c) / 2 &&
        b.c > a.o
      ) {
        hits.push({
          i,
          name: "Estrela da tarde",
          bias: "baixa",
          note: "Alta, pausa pequena, e baixa que devolve além do meio da primeira barra.",
        });
      }
    }

    if (
      bear(p) &&
      bull(b) &&
      b.o < p.l &&
      b.c > (p.o + p.c) / 2 &&
      b.c < p.o
    ) {
      hits.push({
        i,
        name: "Linha de perfuração",
        bias: "alta",
        note: "Abriu abaixo da mínima anterior e fechou dentro da metade superior daquele corpo de baixa.",
      });
    }
    if (
      bull(p) &&
      bear(b) &&
      b.o > p.h &&
      b.c < (p.o + p.c) / 2 &&
      b.c > p.o
    ) {
      hits.push({
        i,
        name: "Nuvem negra",
        bias: "baixa",
        note: "Abriu acima da máxima anterior e fechou dentro da metade inferior daquele corpo de alta.",
      });
    }
  }

  if (bars.length >= 3) {
    const a = bars[bars.length - 3];
    const b = bars[bars.length - 2];
    const c = bars[bars.length - 1];
    const soldiers =
      bull(a) &&
      bull(b) &&
      bull(c) &&
      c.c > b.c &&
      b.c > a.c &&
      body(a) / range(a) > 0.4 &&
      body(b) / range(b) > 0.4 &&
      body(c) / range(c) > 0.4;
    const crows =
      bear(a) &&
      bear(b) &&
      bear(c) &&
      c.c < b.c &&
      b.c < a.c &&
      body(a) / range(a) > 0.4 &&
      body(b) / range(b) > 0.4 &&
      body(c) / range(c) > 0.4;
    if (soldiers) {
      hits.push({
        i: c.t,
        name: "Três soldados",
        bias: "alta",
        note: "Três fechamentos ascendentes com corpo. Continuação só faz sentido se não for climax no fim de uma perna já esticada.",
      });
    }
    if (crows) {
      hits.push({
        i: c.t,
        name: "Três corvos",
        bias: "baixa",
        note: "Três fechamentos descendentes com corpo. O mesmo cuidado: no fundo de uma perna longa pode ser exaustão.",
      });
    }
  }

  const rank = [
    "Estrela da manhã",
    "Estrela da tarde",
    "Engolfo de alta",
    "Engolfo de baixa",
    "Martelo",
    "Enforcado",
    "Estrela cadente",
    "Linha de perfuração",
    "Nuvem negra",
    "Harami de alta",
    "Harami de baixa",
    "Doji",
    "Três soldados",
    "Três corvos",
    "Marubozu de alta",
    "Marubozu de baixa",
  ];
  const windowed = hits.filter((h) => h.i >= bars.length - 42);
  windowed.sort((a, b) => {
    const ra = rank.indexOf(a.name);
    const rb = rank.indexOf(b.name);
    if (ra !== rb) return ra - rb;
    return b.i - a.i;
  });
  const seen = new Set<string>();
  const unique: CandleHit[] = [];
  for (const hit of windowed) {
    if (seen.has(hit.name)) continue;
    seen.add(hit.name);
    unique.push(hit);
    if (unique.length === 3) break;
  }
  return unique.sort((a, b) => a.i - b.i);
}

function barStory(bars: Bar[], trend: Analysis["trend"]) {
  const b = bars[bars.length - 1];
  const p = bars[bars.length - 2];
  const r = range(b);
  const bd = body(b);
  let barLabel = "Barra comum";
  if (p && b.h <= p.h && b.l >= p.l) barLabel = "Inside bar";
  else if (p && b.h > p.h && b.l < p.l) barLabel = "Outside bar";
  else if (bd / r >= 0.62 && bull(b)) barLabel = "Barra de tendência de alta";
  else if (bd / r >= 0.62 && bear(b)) barLabel = "Barra de tendência de baixa";
  else if (bd / r <= 0.15) barLabel = "Doji de preço";

  const unit = atr(bars);
  if (r > unit * 1.7 && bd / r > 0.55) {
    barLabel = bull(b) ? "Climax de alta" : "Climax de baixa";
  }

  let trap = "";
  if (bars.length > 24) {
    const start = Math.max(0, bars.length - 18);
    for (let i = start; i < bars.length - 1; i++) {
      const prior = bars.slice(Math.max(0, i - 20), i);
      if (prior.length < 8) continue;
      const hi = Math.max(...prior.map((x) => x.h));
      const lo = Math.min(...prior.map((x) => x.l));
      const br = bars[i];
      const back = bars.slice(i + 1);
      if (br.c > hi && back.some((x) => x.c < hi)) {
        trap = "Houve fechamento fora da máxima recente e retorno para dentro. Rompimento falho de alta.";
      }
      if (br.c < lo && back.some((x) => x.c > lo)) {
        trap = "Houve fechamento fora da mínima recente e retorno para dentro. Rompimento falho de baixa.";
      }
    }
  }

  const context =
    trend === "alta"
      ? "O pano de fundo é de alta. Barra contra a tendência, sozinha, é pausa até o fundo ascendente quebrar."
      : trend === "baixa"
        ? "O pano de fundo é de baixa. Barra de alta isolada é reação até um topo descendente ser superado."
        : "O pano de fundo é lateral. Falso rompimento é mais comum do que continuação limpa.";

  return {
    barLabel,
    context: trap ? `${context} ${trap}` : context,
  };
}

export function analyze(bars: Bar[]): Analysis {
  const emptyRsi: RsiReading = {
    value: null,
    valueFast: null,
    zone: "indisponível",
    slope: "indisponível",
    regime: "indisponível",
    divergence: "indisponível",
    contextNote: "RSI ainda sem histórico suficiente.",
    limitNote: "RSI mede momentum relativo do fechamento; não prevê o próximo giro sozinho.",
    series: [],
    seriesFast: [],
  };
  const empty: Analysis = {
    trend: "lateral",
    trendNote: "Sem barras suficientes.",
    atr: 0,
    last: 0,
    rsi: null,
    rsiReading: emptyRsi,
    sma20: null,
    sma50: null,
    volumeRatio: 1,
    swings: [],
    zones: [],
    candles: [],
    patterns: [],
    trendline: null,
    sma20Series: [],
    barLabel: "—",
    context: "",
    tide: "",
    agreement: 0,
    lines: [],
  };
  if (bars.length < 8) return empty;

  const swings = swingsOf(bars);
  const trend = trendOf(swings, bars);
  const last = bars[bars.length - 1].c;
  const zones = zonesOf(swings, last);
  const patterns = [
    headShoulders(bars, swings, false),
    headShoulders(bars, swings, true),
    doubleExtreme(bars, swings, "alta"),
    doubleExtreme(bars, swings, "baixa"),
    contraction(bars, swings),
    flag(bars, swings),
    failedBreak(bars),
  ].filter((p): p is PatternHit => Boolean(p));
  patterns.sort((a, b) => {
    const weight = (p: PatternHit) => {
      const base = p.status === "rompido" ? 30 : p.status === "em formação" ? 18 : 8;
      const trap = p.name.startsWith("Rompimento") ? -14 : 0;
      return base + trap;
    };
    return weight(b) - weight(a) || b.to - a.to;
  });
  const topPatterns = patterns.slice(0, 3);
  const candles = candleHits(bars, swings);
  const sma20Series = sma(bars, 20);
  const sma50Series = sma(bars, 50);
  const sma20 = sma20Series[sma20Series.length - 1];
  const sma50 = sma50Series[sma50Series.length - 1];
  const volAvg =
    bars.slice(-21, -1).reduce((sum, b) => sum + b.v, 0) / Math.max(1, Math.min(20, bars.length - 1));
  const volumeRatio = volAvg > 0 ? bars[bars.length - 1].v / volAvg : 1;
  const story = barStory(bars, trend.trend);
  const nearZone = zones.find((z) => Math.abs(z.price - last) / last < 0.012);

  let tide = "Maré indefinida: a média longa ainda não tem história bastante.";
  if (sma50 != null && sma20 != null) {
    const rising = sma20 > sma50;
    if (rising && last > sma20) tide = "Maré de alta: preço acima da média curta, e a curta acima da longa. Tela maior a favor de compra.";
    else if (!rising && last < sma20) tide = "Maré de baixa: preço abaixo da média curta, e a curta abaixo da longa. Tela maior a favor de venda.";
    else tide = "Médias e preço discordam. É zona de transição, não de convicção.";
  }

  const lead = topPatterns[0];
  let agreement = 28;
  if (lead && lead.status === "rompido") agreement += 18;
  else if (lead && lead.status === "em formação") agreement += 8;
  const candle = candles[candles.length - 1];
  if (candle && lead && candle.bias === lead.bias) agreement += 14;
  if (candle && candle.bias === "neutro") agreement -= 6;
  if (nearZone) agreement += 12;
  if (volumeRatio > 1.25 && lead?.status === "rompido") agreement += 12;
  if (trend.trend === "lateral") agreement -= 8;
  if (lead && trend.trend === "alta" && lead.bias === "baixa" && lead.status !== "rompido") agreement -= 10;
  if (lead && trend.trend === "baixa" && lead.bias === "alta" && lead.status !== "rompido") agreement -= 10;
  agreement = Math.max(8, Math.min(92, agreement));

  const rsiReading = readRsi(bars, trend.trend, swings);
  if (rsiReading.divergence === "alta") agreement = Math.min(92, agreement + 8);
  if (rsiReading.divergence === "baixa") agreement = Math.min(92, agreement + 8);

  const lines = [
    trend.trendNote,
    lead
      ? `${lead.name} (${lead.status}). ${lead.note}`
      : "Nenhuma figura clássica nítida nestes giros. Ausência de figura também é leitura.",
    candle
      ? `${candle.name} na barra ${candle.i + 1}. ${candle.note}`
      : "Sem vela com desenho forte nas últimas barras.",
    nearZone
      ? `Preço perto de ${nearZone.role} em ${nearZone.price.toFixed(2)}, com ${nearZone.touches} toques nesta série.`
      : "Preço longe das zonas com mais de um toque.",
    rsiReading.value != null
      ? `RSI ${rsiReading.value.toFixed(0)} · ${rsiReading.zone} · regime ${rsiReading.regime}` +
        (rsiReading.divergence !== "nenhuma" && rsiReading.divergence !== "indisponível"
          ? ` · divergência de ${rsiReading.divergence}`
          : "") +
        "."
      : "RSI ainda sem histórico suficiente.",
    "Concordância das leituras não é probabilidade de lucro. Um fechamento novo reabre a conta.",
  ];

  return {
    trend: trend.trend,
    trendNote: trend.trendNote,
    atr: atr(bars),
    last,
    rsi: rsiReading.value,
    rsiReading,
    sma20,
    sma50,
    volumeRatio,
    swings,
    zones,
    candles,
    patterns: topPatterns,
    trendline: trendlineOf(swings, trend.trend),
    sma20Series,
    barLabel: story.barLabel,
    context: story.context,
    tide,
    agreement,
    lines,
  };
}

function scaleWeight(base: number, key: keyof SchoolWeights, weights: SchoolWeights): number {
  const m = weights[key] ?? 1;
  return Math.max(0, Math.round(base * m));
}

/**
 * Scanner de confluência em tempo real.
 * Combina escolas clássicas e, opcionalmente, estratégias do Lab.
 * Nunca força entrada: se a confluência for fraca ou conflitante, retorna hasEntry=false.
 */
export function scanConfluence(bars: Bar[], opts?: ScanOptions): ConfluenceScan {
  const minScore = opts?.minScore ?? 68;
  const payoffR = opts?.payoffR ?? 2;
  const mode = opts?.mode ?? "classico_lab";
  const weights: SchoolWeights = { ...DEFAULT_SCHOOL_WEIGHTS, ...opts?.weights };
  const requireBarConfirm = opts?.requireBarConfirm ?? false;
  const empty: ConfluenceScan = {
    hasEntry: false,
    side: null,
    score: 0,
    minProbability: 0,
    factors: [],
    summary: "Barras insuficientes para leitura de confluência.",
    blockers: ["Série curta demais."],
    entryPrice: 0,
    stop: null,
    target: null,
    atr: 0,
    scoreAlta: 0,
    scoreBaixa: 0,
  };
  if (bars.length < 30) return empty;

  const a = analyze(bars);
  const lastBar = bars[bars.length - 1];
  const entryPrice = lastBar.c;
  const factors: SignalFactor[] = [];
  const blockers: string[] = [];

  // --- 1. Estrutura / tendência ---
  if (a.trend === "alta") {
    factors.push({
      source: "Estrutura (Murphy / Edwards & Magee)",
      bias: "alta",
      weight: scaleWeight(22, "estrutura", weights),
      detail: a.trendNote,
    });
  } else if (a.trend === "baixa") {
    factors.push({
      source: "Estrutura (Murphy / Edwards & Magee)",
      bias: "baixa",
      weight: scaleWeight(22, "estrutura", weights),
      detail: a.trendNote,
    });
  } else {
    blockers.push("Tendência lateral: estrutura não favorece lado definido.");
  }

  // --- 2. Maré de médias ---
  if (a.sma20 != null && a.sma50 != null) {
    if (a.sma20 > a.sma50 && entryPrice > a.sma20) {
      factors.push({
        source: "Médias (SMA20/50)",
        bias: "alta",
        weight: scaleWeight(12, "estrutura", weights),
        detail: a.tide,
      });
    } else if (a.sma20 < a.sma50 && entryPrice < a.sma20) {
      factors.push({
        source: "Médias (SMA20/50)",
        bias: "baixa",
        weight: scaleWeight(12, "estrutura", weights),
        detail: a.tide,
      });
    } else {
      blockers.push("Médias e preço discordam (zona de transição).");
    }
  }

  // --- 3. Figuras clássicas ---
  const leadPattern = a.patterns[0];
  if (leadPattern && leadPattern.status === "rompido") {
    factors.push({
      source: `Figura (${leadPattern.name})`,
      bias: leadPattern.bias,
      weight: scaleWeight(20, "figura", weights),
      detail: `${leadPattern.status}. ${leadPattern.note}`,
    });
  } else if (leadPattern && leadPattern.status === "em formação") {
    factors.push({
      source: `Figura em formação (${leadPattern.name})`,
      bias: leadPattern.bias,
      weight: scaleWeight(10, "figura", weights),
      detail: leadPattern.note,
    });
  }

  // --- 4. Velas (Nison) ---
  const lastCandle = a.candles[a.candles.length - 1];
  if (lastCandle && lastCandle.bias !== "neutro") {
    factors.push({
      source: `Vela (${lastCandle.name})`,
      bias: lastCandle.bias,
      weight: scaleWeight(14, "vela", weights),
      detail: lastCandle.note,
    });
  }

  // --- 5. Zona de suporte/resistência ---
  const nearZone = a.zones.find((z) => Math.abs(z.price - entryPrice) / entryPrice < 0.012);
  if (nearZone) {
    const zoneBias: "alta" | "baixa" | "neutro" =
      nearZone.role === "suporte" ? "alta" : nearZone.role === "resistência" ? "baixa" : "neutro";
    if (zoneBias !== "neutro") {
      factors.push({
        source: `Zona (${nearZone.role})`,
        bias: zoneBias,
        weight: scaleWeight(12, "zona", weights),
        detail: `${nearZone.role} em ${nearZone.price.toFixed(2)} com ${nearZone.touches} toques.`,
      });
    }
  }

  // --- 6. Volume ---
  if (a.volumeRatio >= 1.25) {
    const dominant = factors.find((f) => f.weight >= scaleWeight(14, "vela", weights) * 0.9);
    if (dominant && dominant.bias !== "neutro") {
      factors.push({
        source: "Volume",
        bias: dominant.bias,
        weight: scaleWeight(10, "volume", weights),
        detail: `Volume ${a.volumeRatio.toFixed(2)}× a média recente confirma interesse.`,
      });
    }
  }

  // --- 7. RSI aprofundado (filtro + divergência + regime; nunca isolado) ---
  const rr = a.rsiReading;
  if (rr.value != null) {
    if (rr.zone === "sobrevenda" && a.trend === "alta") {
      factors.push({
        source: "RSI (pullback em alta)",
        bias: "alta",
        weight: scaleWeight(10, "rsi", weights),
        detail: `RSI ${rr.value.toFixed(0)} sobrevendido em tendência de alta — esticamento de pullback, não virada automática.`,
      });
    } else if (rr.zone === "sobrecompra" && a.trend === "baixa") {
      factors.push({
        source: "RSI (rally em baixa)",
        bias: "baixa",
        weight: scaleWeight(10, "rsi", weights),
        detail: `RSI ${rr.value.toFixed(0)} sobrecomprado em tendência de baixa — esticamento de rally, não virada automática.`,
      });
    } else if (rr.zone === "sobrevenda" && a.trend !== "baixa") {
      factors.push({
        source: "RSI (sobrevenda)",
        bias: "alta",
        weight: scaleWeight(6, "rsi", weights),
        detail: `RSI ${rr.value.toFixed(0)} em sobrevenda. Filtro de esticamento; exige estrutura/vela.`,
      });
    } else if (rr.zone === "sobrecompra" && a.trend !== "alta") {
      factors.push({
        source: "RSI (sobrecompra)",
        bias: "baixa",
        weight: scaleWeight(6, "rsi", weights),
        detail: `RSI ${rr.value.toFixed(0)} em sobrecompra. Filtro de esticamento; exige estrutura/vela.`,
      });
    }

    if (rr.divergence === "alta") {
      factors.push({
        source: "RSI (divergência de alta)",
        bias: "alta",
        weight: scaleWeight(12, "rsi", weights),
        detail: rr.contextNote,
      });
    } else if (rr.divergence === "baixa") {
      factors.push({
        source: "RSI (divergência de baixa)",
        bias: "baixa",
        weight: scaleWeight(12, "rsi", weights),
        detail: rr.contextNote,
      });
    }

    if (rr.regime === "tendência de alta" && a.trend === "alta") {
      factors.push({
        source: "RSI (regime)",
        bias: "alta",
        weight: scaleWeight(5, "rsi", weights),
        detail: `Regime de RSI em tendência de alta (oscilando elevado), coerente com a estrutura.`,
      });
    } else if (rr.regime === "tendência de baixa" && a.trend === "baixa") {
      factors.push({
        source: "RSI (regime)",
        bias: "baixa",
        weight: scaleWeight(5, "rsi", weights),
        detail: `Regime de RSI em tendência de baixa (oscilando rebaixado), coerente com a estrutura.`,
      });
    }
  }

  // --- 8. Estratégias do Lab Quant (só no modo classico_lab) ---
  const index = bars.length - 1;
  if (mode === "classico_lab" && index >= 55) {
    const ind = getIndicators(bars);
    const s20 = ind.sma20[index];
    const s50 = ind.sma50[index];
    const rsiVal = ind.rsi14[index];
    const atrVal = ind.atr14[index];
    const volAvg = ind.volAvg20[index];
    const volRatio = volAvg > 0 ? lastBar.v / volAvg : 1;
    const rsiLow = 32;
    const rsiHigh = 68;
    const minVol = 1.0;

    if (Number.isFinite(s20) && Number.isFinite(s50) && Number.isFinite(rsiVal) && Number.isFinite(atrVal) && atrVal > 0) {
      // trend_pullback
      if (s20 > s50 && lastBar.l <= s20 * 1.005 && lastBar.c > s20 && lastBar.c > lastBar.o && rsiVal < rsiHigh) {
        factors.push({
          source: "Estratégia: Pullback em Tendência",
          bias: "alta",
          weight: scaleWeight(16, "estrategia", weights),
          detail: `Pullback na SMA20 em tendência de alta (RSI ${rsiVal.toFixed(0)}).`,
        });
      } else if (s20 < s50 && lastBar.h >= s20 * 0.995 && lastBar.c < s20 && lastBar.c < lastBar.o && rsiVal > rsiLow) {
        factors.push({
          source: "Estratégia: Pullback em Tendência",
          bias: "baixa",
          weight: scaleWeight(16, "estrategia", weights),
          detail: `Pullback na SMA20 em tendência de baixa (RSI ${rsiVal.toFixed(0)}).`,
        });
      }

      // breakout_structure
      let highest20 = -Infinity;
      let lowest20 = Infinity;
      for (let k = index - 20; k < index; k++) {
        if (bars[k].h > highest20) highest20 = bars[k].h;
        if (bars[k].l < lowest20) lowest20 = bars[k].l;
      }
      if (lastBar.c > highest20 && volRatio >= minVol) {
        factors.push({
          source: "Estratégia: Rompimento 20 barras",
          bias: "alta",
          weight: scaleWeight(16, "estrategia", weights),
          detail: `Rompimento da máxima de 20 barras com volume ${volRatio.toFixed(2)}×.`,
        });
      } else if (lastBar.c < lowest20 && volRatio >= minVol) {
        factors.push({
          source: "Estratégia: Rompimento 20 barras",
          bias: "baixa",
          weight: scaleWeight(16, "estrategia", weights),
          detail: `Rompimento da mínima de 20 barras com volume ${volRatio.toFixed(2)}×.`,
        });
      }

      // mean_reversion_rsi
      const longCand = rsiVal <= rsiLow && lastBar.c > lastBar.o;
      const shortCand = rsiVal >= rsiHigh && lastBar.c < lastBar.o;
      if (longCand && a.trend !== "baixa") {
        factors.push({
          source: "Estratégia: Reversão RSI",
          bias: "alta",
          weight: scaleWeight(12, "estrategia", weights),
          detail: `RSI sobrevendido (${rsiVal.toFixed(0)}) com vela compradora e tendência não de baixa.`,
        });
      } else if (shortCand && a.trend !== "alta") {
        factors.push({
          source: "Estratégia: Reversão RSI",
          bias: "baixa",
          weight: scaleWeight(12, "estrategia", weights),
          detail: `RSI sobrecomprado (${rsiVal.toFixed(0)}) com vela vendedora e tendência não de alta.`,
        });
      }
    }
  }

  // Contagem de votos ponderados
  let scoreAlta = 0;
  let scoreBaixa = 0;
  for (const f of factors) {
    if (f.bias === "alta") scoreAlta += f.weight;
    else if (f.bias === "baixa") scoreBaixa += f.weight;
  }

  const score = Math.max(scoreAlta, scoreBaixa);
  const side: Side | null =
    scoreAlta > scoreBaixa && scoreAlta >= minScore
      ? "compra"
      : scoreBaixa > scoreAlta && scoreBaixa >= minScore
        ? "venda"
        : null;

  // Conflito forte bloqueia
  const hasConflict =
    Math.min(scoreAlta, scoreBaixa) > 25 && Math.abs(scoreAlta - scoreBaixa) < 15;
  if (hasConflict) {
    blockers.push("Sinais conflitantes de peso semelhante nos dois lados.");
  }

  // Probabilidade mínima conservadora: mapeia score para faixa estreita com desconto forte
  // (heurística educacional, NÃO calibrada em dados históricos).
  const rawP = 0.38 + (Math.min(score, 95) / 100) * 0.32;
  const conflictPenalty = hasConflict ? 0.08 : blockers.length > 0 ? 0.04 : 0;
  const minProbability = Math.max(0.35, Math.min(0.62, rawP - conflictPenalty));

  // Stop e alvo a partir de ATR + swings
  const atrVal = a.atr;
  let stop: number | null = null;
  let target: number | null = null;
  if (side && atrVal > 0) {
    const swingLows = a.swings.filter((s) => s.kind === "baixa").map((s) => s.price);
    const swingHighs = a.swings.filter((s) => s.kind === "alta").map((s) => s.price);
    if (side === "compra") {
      const below = swingLows.filter((p) => p < entryPrice);
      const swingStop = below.length ? Math.max(...below) : entryPrice - atrVal * 1.8;
      stop = Math.min(entryPrice - atrVal * 1.2, swingStop);
      if (stop >= entryPrice) stop = entryPrice - atrVal * 1.5;
      target = entryPrice + (entryPrice - stop) * payoffR;
    } else {
      const above = swingHighs.filter((p) => p > entryPrice);
      stop = Math.max(
        entryPrice + atrVal * 1.2,
        above.length ? Math.min(...above) : entryPrice + atrVal * 1.8,
      );
      if (stop <= entryPrice) stop = entryPrice + atrVal * 1.5;
      target = entryPrice - (stop - entryPrice) * payoffR;
    }
  }

  // Confirmação na barra atual (fechamento a favor do lado sugerido)
  let barConfirmed = true;
  if (requireBarConfirm && side) {
    const bullClose = lastBar.c > lastBar.o;
    const bearClose = lastBar.c < lastBar.o;
    barConfirmed = side === "compra" ? bullClose : bearClose;
    if (!barConfirmed) {
      blockers.push(
        side === "compra"
          ? "Aguardando confirmação: barra atual não fechou compradora."
          : "Aguardando confirmação: barra atual não fechou vendedora.",
      );
    }
  }

  const hasEntry = side != null && !hasConflict && barConfirmed;

  const sideLabel = side === "compra" ? "COMPRA" : side === "venda" ? "VENDA" : "nenhum";
  const modeNote = mode === "classico" ? " (modo clássico)" : " (clássico + Lab)";
  const summary = hasEntry
    ? `Confluência ${sideLabel}${modeNote}: score ${score} com ${factors.filter((f) => f.bias === (side === "compra" ? "alta" : "baixa")).length} fatores no mesmo sentido. Probabilidade mínima conservadora ~${(minProbability * 100).toFixed(0)}% (heurística educacional).`
    : score > 40
      ? `Confluência parcial (score ${score}), ainda abaixo do limiar ${minScore}${!barConfirmed ? " ou sem confirmação de barra" : ""}. Aguardando mais alinhamento.`
      : `Sem combinação forte neste momento (score ${score}). Continuar observando.`;

  return {
    hasEntry,
    side: hasEntry ? side : null,
    score,
    minProbability: hasEntry ? minProbability : 0,
    factors,
    summary,
    blockers,
    entryPrice,
    stop: hasEntry ? stop : null,
    target: hasEntry ? target : null,
    atr: atrVal,
    scoreAlta,
    scoreBaixa,
  };
}
