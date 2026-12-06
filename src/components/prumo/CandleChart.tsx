import { useEffect, useRef, useState } from "react";
import type { Analysis, Bar } from "@/lib/prumo/types";
import type { Overlays } from "@/lib/prumo/store";

type Props = {
  bars: Bar[];
  analysis: Analysis;
  show: Overlays;
};

export function CandleChart({ bars, analysis, show }: Props) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 640, h: 288 });

  useEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    const measure = () => {
      const rect = wrap.getBoundingClientRect();
      const nextW = Math.max(280, Math.floor(rect.width));
      const nextH = Math.max(220, Math.floor(rect.height));
      setSize((prev) => (prev.w === nextW && prev.h === nextH ? prev : { w: nextW, h: nextH }));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(wrap);
    return () => observer.disconnect();
  }, []);

  if (bars.length < 2) {
    return <div ref={wrapRef} className="h-72 w-full min-w-0 md:h-[28rem]" />;
  }

  const { w, h } = size;
  const rsiH = show.rsi ? Math.min(52, h * 0.15) : 0;
  const volH = show.volume ? Math.min(48, h * 0.14) : 0;
  const top = 12;
  const bottom = h - volH - rsiH - 6;
  let min = Math.min(...bars.map((b) => b.l));
  let max = Math.max(...bars.map((b) => b.h));
  const pad = (max - min) * 0.08 || 1;
  min -= pad;
  max += pad;
  const yOf = (price: number) => top + ((max - price) / (max - min)) * (bottom - top);
  const slot = (w - 56) / Math.max(1, bars.length);
  const ticks = [0, 1, 2, 3].map((g) => min + ((max - min) * g) / 3);
  const rsiSeries = analysis.rsiReading?.series ?? [];
  const rsiTop = bottom + 4;
  const rsiBottom = rsiTop + rsiH - 4;
  const yRsi = (v: number) => rsiTop + ((100 - v) / 100) * Math.max(1, rsiBottom - rsiTop);

  return (
    <div ref={wrapRef} className="h-72 w-full min-w-0 md:h-[28rem]">
      <svg
        viewBox={`0 0 ${w} ${h}`}
        className="h-full w-full"
        role="img"
        aria-label="Gráfico de velas da série didática"
      >
        <rect width={w} height={h} className="fill-surface" />
        {ticks.map((price) => {
          const y = yOf(price);
          return (
            <g key={price}>
              <line x1={0} x2={w - 52} y1={y} y2={y} className="stroke-line" strokeWidth={1} />
              <text x={w - 48} y={y + 4} className="fill-muted" fontSize={11}>
                {price.toFixed(2)}
              </text>
            </g>
          );
        })}
        {show.zones &&
          analysis.zones.map((zone) => {
            const y1 = yOf(zone.high);
            const y2 = yOf(zone.low);
            return (
              <rect
                key={`${zone.role}-${zone.price}`}
                x={0}
                y={Math.min(y1, y2)}
                width={w - 52}
                height={Math.max(2, Math.abs(y2 - y1))}
                className={zone.role === "suporte" ? "fill-pine" : "fill-oxide"}
                opacity={0.13}
              />
            );
          })}
        {show.sma && (
          <polyline
            fill="none"
            className="stroke-ink"
            strokeWidth={1.4}
            opacity={0.45}
            points={analysis.sma20Series
              .map((value, i) => (value == null || i >= bars.length ? null : `${i * slot + slot / 2},${yOf(value)}`))
              .filter(Boolean)
              .join(" ")}
          />
        )}
        {show.trendline && analysis.trendline && (
          <line
            x1={0}
            y1={yOf(lineAt(analysis.trendline, 0))}
            x2={(bars.length - 1) * slot + slot / 2}
            y2={yOf(lineAt(analysis.trendline, bars.length - 1))}
            className="stroke-pine"
            strokeWidth={1.2}
            strokeDasharray="4 4"
          />
        )}
        {show.patterns &&
          analysis.patterns.map((pattern) => (
            <g key={`${pattern.name}-${pattern.from}`}>
              <polyline
                fill="none"
                className={pattern.bias === "alta" ? "stroke-pine" : "stroke-oxide"}
                strokeWidth={1.5}
                points={pattern.points.map((pt) => `${pt.i * slot + slot / 2},${yOf(pt.price)}`).join(" ")}
              />
              {pattern.neck != null && (
                <line
                  x1={pattern.from * slot}
                  x2={w - 52}
                  y1={yOf(pattern.neck)}
                  y2={yOf(pattern.neck)}
                  className={pattern.bias === "alta" ? "stroke-pine" : "stroke-oxide"}
                  strokeDasharray="3 3"
                  opacity={0.7}
                />
              )}
            </g>
          ))}
        {bars.map((bar, i) => {
          const x = i * slot + slot / 2;
          const up = bar.c >= bar.o;
          const bw = Math.max(1.5, slot * 0.62);
          const yBody = yOf(Math.max(bar.o, bar.c));
          const bodyH = Math.max(1, yOf(Math.min(bar.o, bar.c)) - yBody);
          return (
            <g key={bar.t} className={up ? "stroke-pine fill-pine" : "stroke-oxide fill-oxide"}>
              <line x1={x} x2={x} y1={yOf(bar.h)} y2={yOf(bar.l)} strokeWidth={1} />
              <rect x={x - bw / 2} y={yBody} width={bw} height={bodyH} />
            </g>
          );
        })}
        {show.swings &&
          analysis.swings.map((swing) =>
            swing.i >= 0 && swing.i < bars.length ? (
              <circle
                key={`${swing.kind}-${swing.i}`}
                cx={swing.i * slot + slot / 2}
                cy={yOf(swing.price)}
                r={2.5}
                className={swing.kind === "alta" ? "fill-oxide" : "fill-pine"}
              />
            ) : null,
          )}
        {show.candles &&
          analysis.candles.map((hit) => {
            if (hit.i < 0 || hit.i >= bars.length) return null;
            const bar = bars[hit.i];
            const upBias = hit.bias === "alta";
            const cy = upBias ? yOf(bar.l) + 8 : yOf(bar.h) - 8;
            return (
              <circle
                key={`${hit.name}-${hit.i}`}
                cx={hit.i * slot + slot / 2}
                cy={cy}
                r={3}
                className={hit.bias === "neutro" ? "fill-ink" : upBias ? "fill-pine" : "fill-oxide"}
              />
            );
          })}
        {show.rsi && rsiH > 0 && (
          <g>
            <line x1={0} x2={w - 52} y1={yRsi(70)} y2={yRsi(70)} className="stroke-muted" strokeWidth={1} opacity={0.5} />
            <line x1={0} x2={w - 52} y1={yRsi(30)} y2={yRsi(30)} className="stroke-muted" strokeWidth={1} opacity={0.5} />
            <text x={w - 48} y={yRsi(70) + 3} className="fill-muted" fontSize={9}>
              70
            </text>
            <text x={w - 48} y={yRsi(30) + 3} className="fill-muted" fontSize={9}>
              30
            </text>
            <polyline
              fill="none"
              className="stroke-oxide"
              strokeWidth={1.3}
              points={rsiSeries
                .map((value, i) =>
                  value == null || i >= bars.length ? null : `${i * slot + slot / 2},${yRsi(value)}`,
                )
                .filter(Boolean)
                .join(" ")}
            />
            {analysis.rsiReading?.divergence === "alta" || analysis.rsiReading?.divergence === "baixa" ? (
              <text x={4} y={rsiTop + 10} className="fill-ink" fontSize={10}>
                RSI div. {analysis.rsiReading.divergence}
              </text>
            ) : (
              <text x={4} y={rsiTop + 10} className="fill-muted" fontSize={10}>
                RSI 14
              </text>
            )}
          </g>
        )}
        {show.volume && volH > 0 && (
          <g>
            {bars.map((bar, i) => {
              const maxV = Math.max(...bars.map((item) => item.v), 1);
              const bh = (bar.v / maxV) * (volH - 8);
              const bw = Math.max(1, slot * 0.62);
              const x = i * slot + slot / 2;
              return (
                <rect
                  key={`v-${bar.t}`}
                  x={x - bw / 2}
                  y={h - 4 - bh}
                  width={bw}
                  height={bh}
                  className={bar.c >= bar.o ? "fill-pine" : "fill-oxide"}
                  opacity={0.45}
                />
              );
            })}
          </g>
        )}
      </svg>
    </div>
  );
}

function lineAt(tl: NonNullable<Analysis["trendline"]>, i: number) {
  const span = tl.i2 - tl.i1 || 1;
  return tl.p1 + ((tl.p2 - tl.p1) * (i - tl.i1)) / span;
}
