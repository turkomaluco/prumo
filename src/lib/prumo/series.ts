import type { Bar } from "./types.ts";

export function mulberry32(seed: number) {
  let a = seed >>> 0;
  return function rand() {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function gaussian(rand: () => number) {
  const u = Math.max(rand(), 1e-9);
  const v = Math.max(rand(), 1e-9);
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
}

function round2(n: number) {
  return Math.round(n * 100) / 100;
}

export function barsFromAnchors(
  anchors: { i: number; p: number }[],
  seed: number,
  vol = 0.45,
): Bar[] {
  const last = anchors[anchors.length - 1]?.i ?? 0;
  const rand = mulberry32(seed);
  const closes: number[] = [];
  for (let i = 0; i <= last; i++) {
    let left = anchors[0];
    let right = anchors[anchors.length - 1];
    for (let k = 0; k < anchors.length - 1; k++) {
      if (i >= anchors[k].i && i <= anchors[k + 1].i) {
        left = anchors[k];
        right = anchors[k + 1];
        break;
      }
    }
    const span = Math.max(1, right.i - left.i);
    const t = (i - left.i) / span;
    const base = left.p + (right.p - left.p) * t;
    const noise = gaussian(rand) * vol * base * 0.0032;
    closes.push(Math.max(1, base + noise));
  }

  const bars: Bar[] = [];
  for (let i = 0; i <= last; i++) {
    const c = closes[i];
    const o = i === 0 ? c * (1 + gaussian(rand) * 0.0015) : closes[i - 1];
    let h = Math.max(o, c);
    let l = Math.min(o, c);
    for (let tick = 0; tick < 5; tick++) {
      const p =
        o + ((c - o) * (tick + 1)) / 5 + gaussian(rand) * vol * c * 0.0024;
      h = Math.max(h, p);
      l = Math.min(l, p);
    }
    const impulse = Math.abs(c - o) / c;
    const wave = 0.75 + 0.5 * Math.abs(Math.sin(i / 7 + seed));
    const v = Math.round(800 * wave * (1 + impulse * 28) * (0.85 + rand() * 0.3));
    bars.push({
      t: i,
      o: round2(o),
      h: round2(h),
      l: round2(l),
      c: round2(c),
      v,
    });
  }
  return bars;
}

export function setBar(
  bars: Bar[],
  i: number,
  o: number,
  c: number,
  high: number,
  low: number,
  volMul = 1.7,
) {
  const prev = bars[i];
  if (!prev) return;
  const h = round2(Math.max(o, c, high));
  const l = round2(Math.min(o, c, low));
  bars[i] = {
    t: i,
    o: round2(o),
    h,
    l,
    c: round2(c),
    v: Math.round(prev.v * volMul),
  };
}

export function randomWalk(seed: number, n = 110): Bar[] {
  const rand = mulberry32(seed);
  const anchors: { i: number; p: number }[] = [{ i: 0, p: 100 }];
  let price = 100;
  for (let i = 16; i <= n; i += 16) {
    price = Math.max(40, price * (1 + (rand() - 0.48) * 0.08));
    anchors.push({ i, p: round2(price) });
  }
  if (anchors[anchors.length - 1].i < n) anchors.push({ i: n, p: price });
  return barsFromAnchors(anchors, seed, 1.15);
}
