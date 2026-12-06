import { useEffect, useRef } from "react";
import { CandlestickSeries, ColorType, HistogramSeries, createChart, createSeriesMarkers } from "lightweight-charts";
import type { IChartApi, SeriesMarker, Time, UTCTimestamp } from "lightweight-charts";
import type { Bar } from "@/lib/prumo/types";

export type ChartEventMarker = {
  time: number; // Unix timestamp em segundos
  label: string;
  kind: "bcb" | "news_high";
};

type Props = {
  bars: Bar[];
  symbol: string;
  markers?: ChartEventMarker[];
  showVolume?: boolean;
};

/**
 * Gráfico profissional usando TradingView Lightweight Charts v5.
 * Plota candles, volume e marcadores de eventos BCB / notícias de impacto ALTA.
 * Mantém atribuição visível à TradingView conforme licença Apache 2.0 + diretrizes de marca.
 */
export function ProCandleChart({ bars, symbol, markers = [], showVolume = true }: Props) {
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || bars.length === 0) return;

    const chart: IChartApi = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: "#faf8f4" },
        textColor: "#1b1d1c",
        attributionLogo: true,
      },
      grid: {
        vertLines: { color: "#e6e2d8" },
        horzLines: { color: "#e6e2d8" },
      },
      width: Math.max(320, el.clientWidth),
      height: Math.max(260, el.clientHeight || 420),
      timeScale: { timeVisible: true, secondsVisible: false },
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: "#1f6f54",
      downColor: "#b8432e",
      borderVisible: false,
      wickUpColor: "#1f6f54",
      wickDownColor: "#b8432e",
    });

    // Lightweight Charts exige tempos estritamente crescentes.
    // O código antigo fazia `b.t ? Math.floor(b.t / 1000) : 1700000000 + idx * 300`:
    // com as barras didáticas, b.t é 0 na barra 0 (falsy -> cai no fallback
    // 1700000000) e 1, 2, ... nas seguintes (truthy, mas Math.floor(1/1000) = 0),
    // gerando a sequência 1700000000, 0, 0, ... e o erro
    // "data must be asc ordered by time, index=1, time=0, prev time=1700000000".
    // Normalização: só usa b.t quando ele é um timestamp de época real
    // (ms >= 1e12 ou segundos >= 1e9); qualquer outro valor usa o fallback
    // por índice. Depois ordena e remove tempos duplicados/não crescentes,
    // mantendo volume alinhado à mesma linha ordenada.
    const BASE_TIME = 1700000000;
    const toTime = (b: Bar, idx: number): UTCTimestamp => {
      const t = b.t;
      if (typeof t === "number" && Number.isFinite(t)) {
        if (t >= 1_000_000_000_000) return Math.floor(t / 1000) as UTCTimestamp; // ms
        if (t >= 1_000_000_000) return Math.floor(t) as UTCTimestamp; // s
      }
      return (BASE_TIME + idx * 300) as UTCTimestamp;
    };
    const rows = bars
      .map((b, idx) => ({
        time: toTime(b, idx),
        open: b.o,
        high: b.h,
        low: b.l,
        close: b.c,
        volume: b.v,
        up: b.c >= b.o,
      }))
      .sort((a, b) => a.time - b.time)
      .filter((row, i, arr) => i === 0 || row.time > arr[i - 1].time);
    const candleData = rows.map(({ time, open, high, low, close }) => ({
      time,
      open,
      high,
      low,
      close,
    }));
    candleSeries.setData(candleData);

    if (showVolume) {
      const volSeries = chart.addSeries(HistogramSeries, {
        priceFormat: { type: "volume" },
        priceScaleId: "",
      });
      volSeries.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
      volSeries.setData(
        rows.map((row) => ({
          time: row.time,
          value: row.volume,
          color: row.up ? "rgba(31,111,84,0.28)" : "rgba(184,67,46,0.28)",
        })),
      );
    }

    if (markers.length > 0) {
      const seriesMarkers: SeriesMarker<Time>[] = markers
        .slice()
        .sort((a, b) => a.time - b.time)
        .map((m) => ({
          time: m.time as UTCTimestamp,
          position: m.kind === "bcb" ? "aboveBar" : "belowBar",
          color: m.kind === "bcb" ? "#1d4ed8" : "#b8432e",
          shape: m.kind === "bcb" ? "arrowDown" : "circle",
          text: m.label.slice(0, 28),
        }));
      createSeriesMarkers(candleSeries, seriesMarkers);
    }

    chart.timeScale().fitContent();

    const observer = new ResizeObserver(() => {
      if (!containerRef.current) return;
      chart.applyOptions({
        width: Math.max(320, containerRef.current.clientWidth),
        height: Math.max(260, containerRef.current.clientHeight || 420),
      });
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      chart.remove();
    };
  }, [bars, markers, showVolume, symbol]);

  return (
    <div className="relative h-72 w-full min-w-0 md:h-[28rem]">
      <div ref={containerRef} className="h-full w-full" aria-label={`Gráfico profissional ${symbol}`} />
      <div className="pointer-events-none absolute top-2 left-3 select-none text-[11px] font-semibold tracking-wider text-ink/45 uppercase">
        {symbol} · Prumo Quant
      </div>
      <div className="absolute right-2 bottom-1 text-[10px] text-ink/55">
        Charts by{" "}
        <a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer" className="underline">
          TradingView
        </a>
      </div>
    </div>
  );
}
