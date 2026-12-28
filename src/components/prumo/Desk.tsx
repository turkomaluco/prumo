import { useEffect, useState } from "react";
import { Compass, ShieldCheck } from "lucide-react";
import { ProCandleChart } from "@/components/prumo/ProCandleChart";
import type { ChartEventMarker } from "@/components/prumo/ProCandleChart";
import { QuantLab } from "@/components/prumo/QuantLab";
import { useDesk } from "@/lib/prumo/store";
import { SCENES } from "@/lib/prumo/scenes";
import { engineRequest, getCalendarEvents, getFeedStatus, getMacroSurprises } from "@/lib/engine/client";
import type { NewsResponse } from "@/lib/prumo/news-format";

/**
 * Mesa de Auditoria e Observação Somente Leitura (Manifesto Prumo Quant v3.1 — Seções 3 e 13).
 *
 * Nenhum cálculo quantitativo paralelo (análise técnica local, confluência, walk-forward,
 * backtest, ML ou Monte Carlo) é executado no frontend TypeScript. Toda métrica oficial,
 * validação estatística, risco e decisão (`AGUARDAR` / `SINAL_APROVADO` / `BLOQUEADO`)
 * provém exclusivamente do núcleo soberano em Python (`engine/prumo_engine/`), mantendo
 * `orders_enabled=false`, `fail_closed=true` e `PRUMO_SEED=42`.
 */
export function Desk() {
  const desk = useDesk();
  const [chartMarkers, setChartMarkers] = useState<ChartEventMarker[]>([]);
  const [feedLabel, setFeedLabel] = useState<string>("offline");

  useEffect(() => {
    desk.hydrate();
  }, [desk.hydrate]);

  useEffect(() => {
    let active = true;
    const loadMarkers = async () => {
      const next: ChartEventMarker[] = [];
      try {
        const feed = (await getFeedStatus()) as { active_adapter?: string };
        if (active) setFeedLabel(feed.active_adapter ?? "none");
      } catch (err) {
        console.warn("[Desk] Falha ao consultar status do feed:", err);
        if (active) setFeedLabel("offline");
      }
      try {
        const cal = (await getCalendarEvents("?limit=40")) as {
          events?: Array<{ starts_at: string; title: string }>;
        };
        for (const ev of cal.events ?? []) {
          const ts = Math.floor(new Date(ev.starts_at).getTime() / 1000);
          if (Number.isFinite(ts)) next.push({ time: ts, label: `BCB: ${ev.title}`, kind: "bcb" });
        }
      } catch (err) {
        console.warn("[Desk] Calendário BCB indisponível (motor offline):", err);
      }
      try {
        const mac = (await getMacroSurprises()) as {
          items?: Array<{ released_at: string; indicator: string; surprise: number }>;
        };
        for (const m of mac.items ?? []) {
          const ts = Math.floor(new Date(m.released_at).getTime() / 1000);
          const sign = m.surprise >= 0 ? "+" : "";
          if (Number.isFinite(ts)) {
            next.push({ time: ts, label: `Surpresa ${m.indicator}: ${sign}${m.surprise}`, kind: "bcb" });
          }
        }
      } catch (err) {
        console.warn("[Desk] Surpresas macro indisponíveis (motor offline):", err);
      }
      try {
        const news = await engineRequest<NewsResponse>("/api/v1/intelligence/news?limit=30&min_relevance=60");
        for (const item of news.items ?? []) {
          const ts = Math.floor(new Date(item.published_at).getTime() / 1000);
          if (Number.isFinite(ts)) next.push({ time: ts, label: item.title, kind: "news_high" });
        }
      } catch (err) {
        console.warn("[Desk] Notícias indisponíveis (motor offline):", err);
      }
      if (active) setChartMarkers(next);
    };
    void loadMarkers();
    return () => {
      active = false;
    };
  }, []);

  const scene = SCENES.find((item) => item.id === desk.sceneId) ?? SCENES[0];
  // Abertura oficial B3 em 09:00 America/Sao_Paulo (-03:00) = 12:00 UTC, alinhada aos marcadores ISO
  const demoOpenBrtSec = Math.floor(Date.parse("2026-12-01T09:00:00-03:00") / 1000);
  const chartBars = scene.bars.map((b, idx) => ({
    t: demoOpenBrtSec + idx * 300,
    o: b.o,
    h: b.h,
    l: b.l,
    c: b.c,
    v: b.v,
  }));

  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-6 px-4 py-6">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-line pb-4">
        <div className="flex items-center gap-3">
          <Compass className="h-6 w-6 text-pine" />
          <div>
            <h1 className="font-display text-2xl text-ink">Prumo Quant — Console Somente Leitura (v3.1)</h1>
            <p className="text-xs text-muted">
              Autoridade Quantitativa Única em Python · Feed: {feedLabel} · orders_enabled=false · fail_closed=true · PRUMO_SEED=42
            </p>
          </div>
        </div>
        <div className="inline-flex items-center gap-2 rounded-full bg-bg px-3 py-1.5 text-xs text-ink ring-1 ring-line">
          <ShieldCheck className="h-4 w-4 text-pine" />
          <span>Decisão Padrão: AGUARDAR</span>
        </div>
      </header>

      <section className="rounded-2xl border border-line bg-surface p-4">
        <h2 className="mb-2 font-display text-lg text-ink">Gráfico de Referência e Eventos Auditados (BCB / Macro / Notícias)</h2>
        <ProCandleChart bars={chartBars} markers={chartMarkers} symbol="WIN" />
      </section>

      <section className="rounded-2xl border border-line bg-surface p-4">
        <QuantLab capital={desk.capital} riskPct={desk.riskPct} />
      </section>

      <footer className="text-xs text-pretty text-muted">
        Manifesto Prumo Quant v3.1: interface Tauri estritamente consultiva/auditoria; nenhum cálculo quantitativo paralelo ou envio de ordens reais é executado no navegador.
      </footer>
    </main>
  );
}
