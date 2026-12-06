import { useEffect, useMemo, useRef, useState } from "react";
import { Compass, Pause, Play, Shuffle, Crosshair, Download } from "lucide-react";
import { analyze, scanConfluence } from "@/lib/prumo/analyze";
import { monteCarlo, winsToMultiple } from "@/lib/prumo/risk";
import { SCENES } from "@/lib/prumo/scenes";
import { SCHOOLS } from "@/lib/prumo/schools";
import { useDesk } from "@/lib/prumo/store";
import type {
  Mindset,
  ScanAlert,
  ScanMode,
  SchoolWeights,
  Side,
} from "@/lib/prumo/types";
import { DEFAULT_SCHOOL_WEIGHTS } from "@/lib/prumo/types";
import { positionSize, stopsFromSnapshot, walkTrade } from "@/lib/prumo/trade";
import { CandleChart } from "@/components/prumo/CandleChart";
import { ProCandleChart } from "@/components/prumo/ProCandleChart";
import type { ChartEventMarker } from "@/components/prumo/ProCandleChart";
import { QuantLab } from "@/components/prumo/QuantLab";
import { engineRequest, getCalendarEvents, getFeedStatus, getMacroSurprises } from "@/lib/engine/client";
import type { NewsResponse } from "@/lib/prumo/news-format";

/** Id único mesmo para eventos no mesmo milissegundo (Date.now() sozinho colidia). */
let uidSeq = 0;
const uid = () => `${Date.now()}-${++uidSeq}`;

const TABS = [
  ["leitura", "Leitura"],
  ["escolas", "Escolas"],
  ["risco", "Risco"],
  ["pregao", "Pregão"],
  ["caminhos", "Caminhos"],
  ["lab", "Lab Quant"],
] as const;

const MINDSETS: Mindset[] = [
  "Posso perder e o plano continua válido",
  "Preciso que este dê certo",
  "Estou antecipando sem fechar a barra",
];

const OVERLAYS = [
  ["swings", "Giros"],
  ["zones", "Zonas"],
  ["trendline", "Linha"],
  ["patterns", "Figuras"],
  ["candles", "Velas"],
  ["volume", "Volume"],
  ["sma", "Média"],
  ["rsi", "RSI"],
] as const;

function money(n: number) {
  return n.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
}

function px(n: number) {
  return n.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function planFrom(entry: number, side: Side, stop: number, payoffR: number) {
  const risk = Math.abs(entry - stop);
  const target = side === "compra" ? entry + risk * payoffR : entry - risk * payoffR;
  return { risk, target };
}

export function Desk() {
  const [chartMode, setChartMode] = useState<"svg" | "pro">("svg");
  const [chartMarkers, setChartMarkers] = useState<ChartEventMarker[]>([]);
  const [feedLabel, setFeedLabel] = useState<string>("offline");

  useEffect(() => {
    if (chartMode !== "pro") return;
    let active = true;
    const loadMarkers = async () => {
      const next: ChartEventMarker[] = [];
      try {
        const feed = (await getFeedStatus()) as { active_adapter?: string };
        if (active) setFeedLabel(feed.active_adapter ?? "none");
      } catch {
        if (active) setFeedLabel("offline");
      }
      try {
        const cal = (await getCalendarEvents("?limit=40")) as { events?: Array<{ starts_at: string; title: string; importance?: string }> };
        for (const ev of cal.events ?? []) {
          const ts = Math.floor(new Date(ev.starts_at).getTime() / 1000);
          if (Number.isFinite(ts)) next.push({ time: ts, label: `BCB: ${ev.title}`, kind: "bcb" });
        }
      } catch { /* motor offline ou sem calendário */ }
      try {
        const mac = (await getMacroSurprises()) as { items?: Array<{ released_at: string; indicator: string; surprise: number }> };
        for (const m of mac.items ?? []) {
          const ts = Math.floor(new Date(m.released_at).getTime() / 1000);
          const sign = m.surprise >= 0 ? "+" : "";
          if (Number.isFinite(ts)) next.push({ time: ts, label: `Surpresa ${m.indicator}: ${sign}${m.surprise}`, kind: "bcb" });
        }
      } catch { /* motor offline ou sem surpresas macro */ }
      try {
        const news = await engineRequest<NewsResponse>("/api/v1/intelligence/news?limit=30&min_relevance=60");
        for (const item of news.items ?? []) {
          const ts = Math.floor(new Date(item.published_at).getTime() / 1000);
          if (Number.isFinite(ts)) next.push({ time: ts, label: item.title, kind: "news_high" });
        }
      } catch { /* motor offline ou sem notícias */ }
      if (active) setChartMarkers(next);
    };
    void loadMarkers();
    return () => { active = false; };
  }, [chartMode]);
  const desk = useDesk();
  const [tab, setTab] = useState<(typeof TABS)[number][0]>("leitura");
  const [school, setSchool] = useState(SCHOOLS[0].id);
  const [paths, setPaths] = useState<ReturnType<typeof monteCarlo> | null>(null);
  const [autoScan, setAutoScan] = useState(true);
  const [minScore, setMinScore] = useState(68);
  const [scanMode, setScanMode] = useState<ScanMode>("classico_lab");
  const [requireBarConfirm, setRequireBarConfirm] = useState(false);
  const [weights, setWeights] = useState<SchoolWeights>({ ...DEFAULT_SCHOOL_WEIGHTS });
  const [alerts, setAlerts] = useState<ScanAlert[]>([]);
  const [lastAlertBar, setLastAlertBar] = useState<number | null>(null);
  const prevCursor = useRef<number | null>(null);

  useEffect(() => {
    desk.hydrate();
  }, [desk.hydrate]);

  // Ao trocar de cena, limpa alerta de barra (mantém histórico da sessão).
  useEffect(() => {
    setLastAlertBar(null);
    prevCursor.current = null;
  }, [desk.sceneId, desk.noise]);

  useEffect(() => {
    if (!desk.playing) return;
    const id = window.setInterval(() => desk.tick(), 480);
    return () => window.clearInterval(id);
  }, [desk.playing, desk.tick]);

  const scene = desk.noise ?? SCENES.find((item) => item.id === desk.sceneId) ?? SCENES[0];
  const end = scene.bars.length - 1;
  const visibleCount = desk.cursor == null ? scene.bars.length : Math.min(end, desk.cursor) + 1;
  const visible = scene.bars.slice(0, visibleCount);
  const atDecision = scene.bars.slice(0, Math.min(scene.bars.length, scene.decisionAt + 1));
  const now = useMemo(() => analyze(visible), [visible]);
  const atBar = useMemo(() => analyze(atDecision), [atDecision]);
  const scan = useMemo(
    () =>
      scanConfluence(visible, {
        minScore,
        payoffR: desk.payoffR,
        mode: scanMode,
        weights,
        requireBarConfirm,
      }),
    [visible, desk.payoffR, minScore, scanMode, weights, requireBarConfirm],
  );

  // Em tempo real: confluência forte → registra alerta, pausa e foca Leitura.
  useEffect(() => {
    if (!autoScan || !desk.playing) return;
    if (desk.cursor == null) return;
    if (prevCursor.current === desk.cursor) return;
    prevCursor.current = desk.cursor;
    if (scan.hasEntry && scan.side && lastAlertBar !== desk.cursor) {
      const alert: ScanAlert = {
        id: `${Date.now()}-${desk.cursor}`,
        at: Date.now(),
        sceneId: scene.id,
        sceneTitle: scene.title,
        barIndex: desk.cursor,
        side: scan.side,
        score: scan.score,
        minProbability: scan.minProbability,
        entryPrice: scan.entryPrice,
        stop: scan.stop,
        target: scan.target,
        factors: scan.factors,
        summary: scan.summary,
        pendingConfirm: requireBarConfirm,
        confirmed: requireBarConfirm ? true : null,
      };
      setAlerts((prev) => [alert, ...prev].slice(0, 200));
      setLastAlertBar(desk.cursor);
      setTab("leitura");
      if (desk.playing) desk.togglePlay();
    }
  }, [
    scan.hasEntry,
    scan.side,
    scan.score,
    scan.minProbability,
    scan.entryPrice,
    scan.stop,
    scan.target,
    scan.factors,
    scan.summary,
    desk.cursor,
    desk.playing,
    autoScan,
    lastAlertBar,
    desk.togglePlay,
    scene.id,
    scene.title,
    requireBarConfirm,
  ]);

  const entryIndex = Math.min(end, Math.max(0, desk.cursor ?? scene.decisionAt));
  const entryBar = scene.bars[entryIndex];
  // Crucial anti-look-ahead rule: trade parameters are calculated only from
  // bars that had closed at the selected decision point. Future bars are used
  // exclusively by walkTrade to score the already-defined plan.
  const informationAtEntry = useMemo(
    () => analyze(scene.bars.slice(0, entryIndex + 1)),
    [scene.bars, entryIndex],
  );

  const stopGuess = useMemo(() => {
    const lows = informationAtEntry.swings.filter((s) => s.kind === "baixa").map((s) => s.price);
    const highs = informationAtEntry.swings.filter((s) => s.kind === "alta").map((s) => s.price);
    return stopsFromSnapshot(entryBar.c, informationAtEntry.atr, lows, highs);
  }, [informationAtEntry, entryBar.c]);

  function registerScanToJournal() {
    if (!scan.hasEntry || !scan.side || !desk.mindset) return;
    const stop = scan.stop ?? (scan.side === "compra" ? stopGuess.buyStop : stopGuess.sellStop);
    const target =
      scan.target ?? planFrom(scan.entryPrice, scan.side, stop, desk.payoffR).target;
    const walked = walkTrade(scene.bars, entryIndex, scan.side, stop, target);
    desk.pushJournal({
      id: uid(),
      sceneId: scene.id,
      sceneTitle: scene.title,
      side: scan.side,
      mindset: desk.mindset,
      entry: scan.entryPrice,
      stop,
      target,
      r: walked.r,
      outcome: walked.outcome,
      riskPct: desk.riskPct,
      at: Date.now(),
    });
    if (walked.outcome !== "sem caminho") {
      desk.setCursor(Math.min(end, entryIndex + Math.max(walked.barsHeld, 1)));
    }
  }

  function exportAlertsCsv() {
    const header =
      "id,at,sceneId,sceneTitle,barIndex,side,score,minProbability,entryPrice,stop,target,summary\n";
    const rows = alerts
      .map((a) =>
        [
          a.id,
          new Date(a.at).toISOString(),
          a.sceneId,
          JSON.stringify(a.sceneTitle),
          a.barIndex,
          a.side,
          a.score,
          a.minProbability,
          a.entryPrice,
          a.stop ?? "",
          a.target ?? "",
          JSON.stringify(a.summary),
        ].join(","),
      )
      .join("\n");
    const blob = new Blob([header + rows], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `prumo-alertas-${new Date().toISOString().slice(0, 10)}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  }

  function revealDecision() {
    desk.setCursor(Math.min(scene.decisionAt, end));
  }

  function register(side: Side | "fora") {
    if (side !== "fora" && !desk.mindset) return;
    const mindset = side === "fora" ? "sem entrada" : desk.mindset;
    if (!mindset) return;
    if (side === "fora") {
      desk.pushJournal({
        id: uid(),
        sceneId: scene.id,
        sceneTitle: scene.title,
        side,
        mindset,
        entry: entryBar.c,
        stop: null,
        target: null,
        r: null,
        outcome: "fora",
        riskPct: desk.riskPct,
        at: Date.now(),
      });
      return;
    }
    const stop = side === "compra" ? stopGuess.buyStop : stopGuess.sellStop;
    const { target } = planFrom(entryBar.c, side, stop, desk.payoffR);
    const walked = walkTrade(scene.bars, entryIndex, side, stop, target);
    desk.pushJournal({
      id: uid(),
      sceneId: scene.id,
      sceneTitle: scene.title,
      side,
      mindset,
      entry: entryBar.c,
      stop,
      target,
      r: walked.r,
      outcome: walked.outcome,
      riskPct: desk.riskPct,
      at: Date.now(),
    });
    if (walked.outcome !== "sem caminho") desk.setCursor(Math.min(end, entryIndex + Math.max(walked.barsHeld, 1)));
  }

  let balance = desk.capital;
  const chronological = [...desk.journal].reverse();
  for (const item of chronological) {
    if (item.r == null) continue;
    balance += balance * (item.riskPct / 100) * item.r;
  }

  const activeSchool = SCHOOLS.find((item) => item.id === school) ?? SCHOOLS[0];
  const buyPlan = planFrom(entryBar.c, "compra", stopGuess.buyStop, desk.payoffR);
  const sellPlan = planFrom(entryBar.c, "venda", stopGuess.sellStop, desk.payoffR);
  const size = positionSize(desk.capital, desk.riskPct, entryBar.c, stopGuess.buyStop);

  return (
    <main className="mx-auto flex w-full max-w-6xl min-w-0 flex-col gap-5 overflow-x-hidden px-4 py-5 md:px-6 md:py-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="flex items-center gap-3">
          <span className="flex size-11 items-center justify-center rounded-full bg-ink text-bg">
            <Compass className="size-5" aria-hidden="true" />
          </span>
          <div>
            <h1 className="font-display text-4xl leading-none text-ink">Prumo</h1>
            <p className="text-sm text-muted">Mesa de leitura gráfica</p>
          </div>
        </div>
        <p className="max-w-xl text-sm text-pretty text-muted">
          Quatro escolas no mesmo gráfico: estrutura, figura, vela e preço, com risco e processo ao lado. Série
          didática — não é cotação, não é ordem e não multiplica capital.
        </p>
      </header>

      <section className="grid min-w-0 items-start gap-4 lg:grid-cols-5">
        <div className="flex min-w-0 flex-col gap-3 rounded-2xl bg-surface p-3 ring-1 ring-line md:p-4 lg:col-span-3">
          <div className="flex flex-col gap-3 md:flex-row md:items-end">
            <label className="flex min-w-0 flex-1 flex-col gap-1 text-sm">
              <span className="text-muted">Cena</span>
              <select
                className="min-h-11 rounded-xl bg-bg px-3 text-ink ring-1 ring-line"
                value={desk.noise ? "ruido" : scene.id}
                onChange={(event) => {
                  if (event.target.value === "ruido") desk.shuffleNoise();
                  else desk.pickScene(event.target.value);
                }}
              >
                {SCENES.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.school} — {item.title}
                  </option>
                ))}
                <option value="ruido">Ruído — caminho sem figura prometida</option>
              </select>
            </label>
            <button
              type="button"
              onClick={() => desk.shuffleNoise()}
              className="inline-flex min-h-11 items-center justify-center gap-2 rounded-full bg-bg px-4 text-sm text-ink ring-1 ring-line"
            >
              <Shuffle className="size-4" aria-hidden="true" />
              Outro ruído
            </button>
          </div>

          <div>
            <p className="font-display text-2xl text-ink">{scene.title}</p>
            <p className="text-sm text-muted">
              {scene.market} · barra {visibleCount} de {scene.bars.length} · último {px(now.last)}
            </p>
            <p className="mt-2 text-sm text-pretty text-ink">{scene.summary}</p>
          </div>

          <div className="flex min-w-0 gap-2 overflow-x-auto pb-1">
            {OVERLAYS.map(([key, label]) => (
              <button
                key={key}
                type="button"
                aria-pressed={desk.overlays[key]}
                onClick={() => desk.toggleOverlay(key)}
                className={`min-h-11 shrink-0 rounded-full px-3 text-sm ${
                  desk.overlays[key] ? "bg-ink text-bg" : "bg-bg text-ink ring-1 ring-line"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] text-muted">Feed: {feedLabel} · {chartMarkers.length} marcador(es)</span>
            <div className="flex items-center gap-2">
            <button
              type="button"
              aria-pressed={chartMode === "svg"}
              onClick={() => setChartMode("svg")}
              className={`min-h-9 rounded-full px-3 text-xs ${chartMode === "svg" ? "bg-ink text-bg" : "bg-bg text-ink ring-1 ring-line"}`}
            >
              Gráfico didático
            </button>
            <button
              type="button"
              aria-pressed={chartMode === "pro"}
              onClick={() => setChartMode("pro")}
              className={`min-h-9 rounded-full px-3 text-xs ${chartMode === "pro" ? "bg-ink text-bg" : "bg-bg text-ink ring-1 ring-line"}`}
            >
              Gráfico Pro (Lightweight Charts v5)
            </button>
            </div>
          </div>

          {chartMode === "pro" ? (
            <ProCandleChart bars={visible} symbol={scene.market} markers={chartMarkers} showVolume={desk.overlays.volume} />
          ) : (
            <CandleChart bars={visible} analysis={now} show={desk.overlays} />
          )}

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="inline-flex min-h-11 items-center gap-2 rounded-full bg-oxide px-4 text-sm text-bg"
              onClick={() => desk.togglePlay()}
            >
              {desk.playing ? <Pause className="size-4" /> : <Play className="size-4" />}
              {desk.playing ? "Pausar" : "Revelar"}
            </button>
            <button type="button" className="min-h-11 rounded-full bg-bg px-4 text-sm ring-1 ring-line" onClick={revealDecision}>
              Ir à decisão
            </button>
            <button
              type="button"
              className="min-h-11 rounded-full bg-bg px-4 text-sm ring-1 ring-line"
              onClick={() => desk.setCursor(null)}
            >
              Gráfico inteiro
            </button>
            <button
              type="button"
              aria-pressed={autoScan}
              onClick={() => setAutoScan((v) => !v)}
              className={`inline-flex min-h-11 items-center gap-2 rounded-full px-3 text-sm ${
                autoScan ? "bg-ink text-bg" : "bg-bg text-ink ring-1 ring-line"
              }`}
              title="Enquanto o gráfico avança, avalia todas as escolas e só pausa se a confluência for forte"
            >
              <Crosshair className="size-4" aria-hidden="true" />
              Scanner {autoScan ? "ON" : "OFF"}
            </button>
            <label className="flex w-full min-w-0 items-center gap-2 text-xs text-muted">
              <span className="sr-only">Barra visível</span>
              <input
                type="range"
                min={12}
                max={end}
                value={Math.min(end, desk.cursor ?? end)}
                onChange={(event) => desk.setCursor(Number(event.target.value))}
                className="min-w-0 w-full accent-oxide"
              />
            </label>
          </div>
        </div>

        <div className="flex min-w-0 flex-col gap-3 lg:col-span-2">
          <div className="flex min-w-0 gap-2 overflow-x-auto">
            {TABS.map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={tab === id}
                onClick={() => setTab(id)}
                className={`min-h-11 shrink-0 rounded-full px-3 text-sm ${
                  tab === id ? "bg-ink text-bg" : "bg-surface text-ink ring-1 ring-line"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="rounded-2xl bg-surface p-4 ring-1 ring-line">
            {tab === "leitura" && (
              <div className="flex flex-col gap-3">
                {/* Scanner de confluência em tempo real */}
                <div
                  className={`rounded-xl px-3 py-3 ring-1 ${
                    scan.hasEntry
                      ? "bg-oxide-soft ring-oxide"
                      : "bg-bg ring-line"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <p className="text-xs tracking-wide text-muted uppercase">
                        Scanner multi-escola {autoScan ? "· ao vivo" : "· pausado"}
                      </p>
                      <p className="font-display text-2xl text-ink">
                        {scan.hasEntry
                          ? scan.side === "compra"
                            ? "ENTRADA COMPRA"
                            : "ENTRADA VENDA"
                          : "Aguardando confluência"}
                      </p>
                    </div>
                    <div className="text-right">
                      <p className="text-xs text-muted">Score</p>
                      <p className="font-display text-2xl text-ink">{scan.score}</p>
                    </div>
                  </div>
                  <div className="mt-2 h-2 overflow-hidden rounded-full bg-bg">
                    <div
                      className={`h-full ${scan.hasEntry ? "bg-oxide" : "bg-muted"}`}
                      style={{ width: `${Math.min(100, scan.score)}%` }}
                    />
                  </div>
                  {scan.hasEntry && (
                    <div className="mt-3 grid grid-cols-2 gap-2 text-sm">
                      <div>
                        <p className="text-xs text-muted">Entrada (fechamento)</p>
                        <p className="font-medium text-ink">{px(scan.entryPrice)}</p>
                      </div>
                      <div>
                        <p className="text-xs text-muted">Prob. mínima conservadora</p>
                        <p className="font-medium text-ink">
                          ~{(scan.minProbability * 100).toFixed(0)}%
                        </p>
                      </div>
                      <div>
                        <p className="text-xs text-muted">Stop sugerido</p>
                        <p className="font-medium text-ink">
                          {scan.stop != null ? px(scan.stop) : "—"}
                        </p>
                      </div>
                      <div>
                        <p className="text-xs text-muted">Alvo ({desk.payoffR}R)</p>
                        <p className="font-medium text-ink">
                          {scan.target != null ? px(scan.target) : "—"}
                        </p>
                      </div>
                    </div>
                  )}
                  <p className="mt-2 text-sm text-pretty text-ink">{scan.summary}</p>
                  <label className="mt-2 flex flex-col gap-1 text-xs text-muted">
                    <span className="flex items-center justify-between">
                      <span>Limiar de score para entrada</span>
                      <span className="font-medium text-ink">{minScore}</span>
                    </span>
                    <input
                      type="range"
                      min={50}
                      max={90}
                      step={1}
                      value={minScore}
                      onChange={(e) => setMinScore(Number(e.target.value))}
                      className="w-full accent-oxide"
                    />
                  </label>
                  <div className="mt-2 flex flex-wrap gap-2">
                    <button
                      type="button"
                      aria-pressed={scanMode === "classico"}
                      onClick={() => setScanMode("classico")}
                      className={`min-h-9 rounded-full px-3 text-xs ${
                        scanMode === "classico" ? "bg-ink text-bg" : "bg-surface text-ink ring-1 ring-line"
                      }`}
                    >
                      Só clássico
                    </button>
                    <button
                      type="button"
                      aria-pressed={scanMode === "classico_lab"}
                      onClick={() => setScanMode("classico_lab")}
                      className={`min-h-9 rounded-full px-3 text-xs ${
                        scanMode === "classico_lab" ? "bg-ink text-bg" : "bg-surface text-ink ring-1 ring-line"
                      }`}
                    >
                      Clássico + Lab
                    </button>
                    <button
                      type="button"
                      aria-pressed={requireBarConfirm}
                      onClick={() => setRequireBarConfirm((v) => !v)}
                      className={`min-h-9 rounded-full px-3 text-xs ${
                        requireBarConfirm ? "bg-oxide text-bg" : "bg-surface text-ink ring-1 ring-line"
                      }`}
                    >
                      Confirmar barra {requireBarConfirm ? "ON" : "OFF"}
                    </button>
                  </div>
                  <details className="mt-2 rounded-lg bg-surface px-2 py-2 text-xs">
                    <summary className="cursor-pointer font-medium text-ink">Pesos por escola</summary>
                    <div className="mt-2 grid grid-cols-1 gap-2">
                      {(
                        [
                          ["estrutura", "Estrutura/médias"],
                          ["figura", "Figuras"],
                          ["vela", "Velas"],
                          ["zona", "Zonas"],
                          ["volume", "Volume"],
                          ["rsi", "RSI"],
                          ["estrategia", "Estratégias Lab"],
                        ] as const
                      ).map(([key, label]) => (
                        <label key={key} className="flex flex-col gap-0.5 text-muted">
                          <span className="flex justify-between">
                            <span>{label}</span>
                            <span className="text-ink">{weights[key].toFixed(1)}×</span>
                          </span>
                          <input
                            type="range"
                            min={0}
                            max={2}
                            step={0.1}
                            value={weights[key]}
                            onChange={(e) =>
                              setWeights((w) => ({ ...w, [key]: Number(e.target.value) }))
                            }
                            className="w-full accent-oxide"
                          />
                        </label>
                      ))}
                      <button
                        type="button"
                        className="min-h-8 rounded-full bg-bg text-ink ring-1 ring-line"
                        onClick={() => setWeights({ ...DEFAULT_SCHOOL_WEIGHTS })}
                      >
                        Resetar pesos
                      </button>
                    </div>
                  </details>
                  {scan.hasEntry && (
                    <button
                      type="button"
                      onClick={registerScanToJournal}
                      disabled={!desk.mindset}
                      className="mt-2 min-h-10 w-full rounded-full bg-oxide px-3 text-sm text-bg disabled:opacity-50"
                      title={
                        desk.mindset
                          ? "Registra este alerta no diário com o mindset atual"
                          : "Escolha um mindset na aba Pregão antes de registrar"
                      }
                    >
                      Registrar alerta no diário
                      {!desk.mindset ? " (escolha mindset)" : ""}
                    </button>
                  )}
                  {scan.factors.length > 0 && (
                    <ul className="mt-2 flex flex-col gap-1">
                      {scan.factors.map((f) => (
                        <li
                          key={f.source + f.detail}
                          className="rounded-lg bg-surface px-2 py-1.5 text-xs text-pretty text-ink"
                        >
                          <span className="font-medium">
                            {f.bias === "alta" ? "↑" : f.bias === "baixa" ? "↓" : "·"} {f.source}
                          </span>
                          {" — "}
                          {f.detail}
                        </li>
                      ))}
                    </ul>
                  )}
                  {scan.blockers.length > 0 && (
                    <ul className="mt-2 flex flex-col gap-1">
                      {scan.blockers.map((b) => (
                        <li key={b} className="text-xs text-muted">
                          ⚠ {b}
                        </li>
                      ))}
                    </ul>
                  )}
                  <div className="mt-3 border-t border-line pt-2">
                    <div className="flex items-center justify-between gap-2">
                      <p className="text-xs font-medium text-ink">
                        Histórico da sessão ({alerts.length})
                      </p>
                      <div className="flex gap-1">
                        <button
                          type="button"
                          onClick={exportAlertsCsv}
                          disabled={alerts.length === 0}
                          className="inline-flex min-h-8 items-center gap-1 rounded-full bg-bg px-2 text-xs text-ink ring-1 ring-line disabled:opacity-40"
                        >
                          <Download className="size-3" /> CSV
                        </button>
                        <button
                          type="button"
                          onClick={() => setAlerts([])}
                          disabled={alerts.length === 0}
                          className="min-h-8 rounded-full bg-bg px-2 text-xs text-ink ring-1 ring-line disabled:opacity-40"
                        >
                          Limpar
                        </button>
                      </div>
                    </div>
                    {alerts.length === 0 ? (
                      <p className="mt-1 text-[11px] text-muted">
                        Nenhum alerta ainda. Com Scanner ON, alertas aparecem ao detectar confluência.
                      </p>
                    ) : (
                      <ul className="mt-1 max-h-40 overflow-y-auto flex flex-col gap-1">
                        {alerts.slice(0, 12).map((a) => (
                          <li key={a.id} className="rounded-lg bg-surface px-2 py-1 text-[11px] text-ink">
                            <span className="font-medium">
                              {a.side === "compra" ? "↑" : "↓"} barra {a.barIndex + 1}
                            </span>{" "}
                            score {a.score} · {px(a.entryPrice)} · {a.sceneTitle}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                  <p className="mt-2 text-[11px] leading-snug text-muted">
                    Heurística educacional. Modo clássico usa só métodos dos livros; clássico+Lab inclui
                    estratégias quantitativas. Confirmar barra exige fechamento a favor. Pesos e limiar são
                    ajustáveis. A “probabilidade mínima” não é chance real de lucro.
                  </p>
                </div>

                <div className="flex items-end justify-between gap-3">
                  <div>
                    <p className="text-xs tracking-wide text-muted uppercase">Confluência heurística (legado)</p>
                    <p className="font-display text-3xl text-ink">{now.agreement}</p>
                  </div>
                  <p className="max-w-48 text-right text-xs text-pretty text-muted">
                    Leituras que apontam juntas. Não é chance de lucro.
                  </p>
                </div>
                <div className="h-2 overflow-hidden rounded-full bg-bg">
                  <div className="h-full bg-oxide" style={{ width: `${now.agreement}%` }} />
                </div>
                <p className="text-xs text-muted">Pontuação interna baseada em regras fixas; não foi calibrada em dados históricos e não representa chance de acerto ou lucro.</p>
                <dl className="grid grid-cols-2 gap-2 text-sm">
                  <Stat label="Tendência" value={now.trend} />
                  <Stat label="Barra" value={now.barLabel} />
                  <Stat label="RSI 14" value={now.rsi == null ? "—" : now.rsi.toFixed(0)} />
                  <Stat label="Volume" value={`${now.volumeRatio.toFixed(1)}×`} />
                  <Stat label="Média 20" value={now.sma20 == null ? "—" : px(now.sma20)} />
                  <Stat label="Média 50" value={now.sma50 == null ? "—" : px(now.sma50)} />
                </dl>

                {/* RSI aprofundado */}
                <div className="rounded-xl bg-bg px-3 py-3 ring-1 ring-line">
                  <p className="text-xs tracking-wide text-muted uppercase">RSI 14 · leitura contextual</p>
                  <div className="mt-2 grid grid-cols-2 gap-2 text-sm">
                    <Stat
                      label="RSI 14"
                      value={now.rsiReading.value == null ? "—" : now.rsiReading.value.toFixed(1)}
                    />
                    <Stat
                      label="RSI 7 (ruído)"
                      value={
                        now.rsiReading.valueFast == null
                          ? "—"
                          : now.rsiReading.valueFast.toFixed(1)
                      }
                    />
                    <Stat label="Zona" value={now.rsiReading.zone} />
                    <Stat label="Inclinação" value={now.rsiReading.slope} />
                    <Stat label="Regime" value={now.rsiReading.regime} />
                    <Stat
                      label="Divergência"
                      value={
                        now.rsiReading.divergence === "nenhuma" ||
                        now.rsiReading.divergence === "indisponível"
                          ? "nenhuma"
                          : now.rsiReading.divergence
                      }
                    />
                  </div>
                  {/* Barra visual 0–100 com marcas 30/70 */}
                  {now.rsiReading.value != null && (
                    <div className="relative mt-3 h-2 rounded-full bg-surface">
                      <div
                        className="absolute inset-y-0 left-0 rounded-full bg-oxide"
                        style={{ width: `${Math.max(0, Math.min(100, now.rsiReading.value))}%` }}
                      />
                      <div
                        className="absolute inset-y-0 w-px bg-muted"
                        style={{ left: "30%" }}
                        title="30"
                      />
                      <div
                        className="absolute inset-y-0 w-px bg-muted"
                        style={{ left: "70%" }}
                        title="70"
                      />
                    </div>
                  )}
                  <p className="mt-2 text-sm text-pretty text-ink">{now.rsiReading.contextNote}</p>
                  <p className="mt-1 text-xs text-pretty text-muted">{now.rsiReading.limitNote}</p>
                </div>

                <p className="text-sm text-pretty text-ink">{now.tide}</p>
                <p className="text-sm text-pretty text-muted">{now.context}</p>
                <ul className="flex flex-col gap-2">
                  {now.lines.map((line) => (
                    <li key={line} className="rounded-xl bg-bg px-3 py-2 text-sm text-pretty text-ink">
                      {line}
                    </li>
                  ))}
                </ul>
                <div className="rounded-xl bg-oxide-soft px-3 py-2 text-sm text-pretty text-ink">
                  <p className="font-medium">Na barra da decisão</p>
                  <p>
                    {atBar.patterns[0]
                      ? `${atBar.patterns[0].name}, ${atBar.patterns[0].status}.`
                      : "Sem figura clássica ainda."}{" "}
                    {atBar.candles[0] ? atBar.candles[0].name + "." : "Sem vela dominante."}
                  </p>
                </div>
              </div>
            )}

            {tab === "escolas" && (
              <div className="flex flex-col gap-3">
                <div className="flex min-w-0 gap-2 overflow-x-auto">
                  {SCHOOLS.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => setSchool(item.id)}
                      className={`min-h-11 shrink-0 rounded-full px-3 text-sm ${
                        school === item.id ? "bg-oxide text-bg" : "bg-bg text-ink ring-1 ring-line"
                      }`}
                    >
                      {item.title.split(" ")[0]}
                    </button>
                  ))}
                </div>
                <div>
                  <h2 className="font-display text-2xl text-ink">{activeSchool.title}</h2>
                  <p className="text-xs text-muted">{activeSchool.source}</p>
                  <p className="mt-2 text-sm text-pretty text-ink">{activeSchool.lead}</p>
                </div>
                <ul className="flex flex-col gap-3">
                  {activeSchool.items.map((item) => (
                    <li key={item.name} className="border-t border-line pt-3">
                      <p className="text-sm font-medium text-ink">{item.name}</p>
                      <p className="mt-1 text-sm text-pretty text-ink">{item.watch}</p>
                      <p className="mt-1 text-sm text-pretty text-muted">{item.limit}</p>
                    </li>
                  ))}
                </ul>
                <p className="text-sm text-pretty text-ink">{scene.lesson}</p>
              </div>
            )}

            {tab === "risco" && (
              <div className="flex flex-col gap-3">
                <h2 className="font-display text-2xl text-ink">Tamanho da ideia</h2>
                <label className="flex flex-col gap-1 text-sm">
                  Capital
                  <input
                    inputMode="decimal"
                    className="min-h-11 rounded-xl bg-bg px-3 ring-1 ring-line"
                    value={desk.capital}
                    onChange={(event) => desk.setCapital(Number(event.target.value) || 0)}
                  />
                </label>
                <label className="flex flex-col gap-1 text-sm">
                  Risco por operação (%)
                  <input
                    inputMode="decimal"
                    className="min-h-11 rounded-xl bg-bg px-3 ring-1 ring-line"
                    value={desk.riskPct}
                    onChange={(event) => desk.setRiskPct(Math.min(5, Math.max(0.1, Number(event.target.value) || 0)))}
                  />
                </label>
                <p className="text-sm text-pretty text-ink">
                  Com compra no fechamento atual, stop em {px(stopGuess.buyStop)}, o risco de {desk.riskPct}% é{" "}
                  {money(size.riskCash)}. Cabem {size.shares} unidades (multiplicador 1), com risco estimado de {money(size.estimatedRisk)}.
                </p>
                <p className="text-xs text-muted">Estimativa educacional: não inclui corretagem, emolumentos, spread, slippage, margem, lote mínimo ou valor do ponto. Para contratos futuros, o multiplicador precisa refletir o valor financeiro de cada ponto.</p>
                <p className="text-sm text-pretty text-muted">
                  Para ir de {money(desk.capital)} a {money(desk.capital * 50)} só com ganhos de{" "}
                  {desk.riskPct * desk.payoffR}% compostos, sem nenhuma perda, seriam{" "}
                  {winsToMultiple(50, (desk.riskPct / 100) * desk.payoffR).toLocaleString("pt-BR")} acertos seguidos.
                  Isso é uma conta, não um plano.
                </p>
              </div>
            )}

            {tab === "pregao" && (
              <div className="flex flex-col gap-3">
                <h2 className="font-display text-2xl text-ink">Pregão de papel</h2>
                <p className="text-sm text-pretty text-muted">
                  A entrada é o fechamento da barra {entryIndex + 1}
                  {desk.cursor == null ? " (a decisão da cena, não o fim da história)" : ""}. Stop e alvo usam a
                  estrutura disponível até o fechamento escolhido e {desk.payoffR}R. Se a barra tocar os dois, conta o stop.
                </p>
                <div className="grid grid-cols-2 gap-2 text-sm">
                  <div className="rounded-xl bg-pine-soft p-3 text-ink">
                    <p className="font-medium">Compra</p>
                    <p>Stop {px(stopGuess.buyStop)}</p>
                    <p>Alvo {px(buyPlan.target)}</p>
                  </div>
                  <div className="rounded-xl bg-oxide-soft p-3 text-ink">
                    <p className="font-medium">Venda</p>
                    <p>Stop {px(stopGuess.sellStop)}</p>
                    <p>Alvo {px(sellPlan.target)}</p>
                  </div>
                </div>
                <p className="text-sm text-ink">Antes de entrar, nomeie o estado.</p>
                <div className="flex flex-col gap-2">
                  {MINDSETS.map((item) => (
                    <button
                      key={item}
                      type="button"
                      onClick={() => desk.setMindset(item)}
                      className={`min-h-11 rounded-xl px-3 text-left text-sm ${
                        desk.mindset === item ? "bg-ink text-bg" : "bg-bg text-ink ring-1 ring-line"
                      }`}
                    >
                      {item}
                    </button>
                  ))}
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={!desk.mindset}
                    onClick={() => register("compra")}
                    className="min-h-11 rounded-full bg-pine px-4 text-sm text-bg disabled:opacity-40"
                  >
                    Comprar
                  </button>
                  <button
                    type="button"
                    disabled={!desk.mindset}
                    onClick={() => register("venda")}
                    className="min-h-11 rounded-full bg-oxide px-4 text-sm text-bg disabled:opacity-40"
                  >
                    Vender
                  </button>
                  <button
                    type="button"
                    onClick={() => register("fora")}
                    className="min-h-11 rounded-full bg-bg px-4 text-sm ring-1 ring-line"
                  >
                    Ficar de fora
                  </button>
                </div>
                <div className="flex items-center justify-between text-sm">
                  <p>Caixa do diário: {money(balance)}</p>
                  <button type="button" className="text-muted underline" onClick={() => desk.clearJournal()}>
                    Limpar
                  </button>
                </div>
                <ul className="flex max-h-64 flex-col gap-2 overflow-auto">
                  {desk.journal.length === 0 && (
                    <li className="text-sm text-muted">Nenhuma amostra ainda. Uma operação não é uma distribuição.</li>
                  )}
                  {desk.journal.map((item) => (
                    <li key={item.id} className="rounded-xl bg-bg px-3 py-2 text-sm">
                      <p className="font-medium text-ink">
                        {item.sceneTitle} · {item.side} · {item.outcome}
                        {item.r != null ? ` · ${item.r.toFixed(2)}R` : ""}
                      </p>
                      <p className="text-pretty text-muted">{item.mindset}</p>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {tab === "lab" && <QuantLab capital={desk.capital} riskPct={desk.riskPct} />}

            {tab === "caminhos" && (
              <div className="flex flex-col gap-3">
                <h2 className="font-display text-2xl text-ink">O que uma taxa faz</h2>
                <p className="text-sm text-pretty text-muted">
                  Você escolhe a taxa. Se não mediu a sua, 48% com alvo de 2R é um ceticismo, não uma previsão. Cada
                  caminho faz {desk.trades} operações arriscando {desk.riskPct}%.
                </p>
                <label className="flex flex-col gap-1 text-sm">
                  Taxa de acerto imaginada (%)
                  <input
                    inputMode="decimal"
                    className="min-h-11 rounded-xl bg-bg px-3 ring-1 ring-line"
                    value={desk.winRate}
                    onChange={(event) => desk.setWinRate(Number(event.target.value) || 0)}
                  />
                </label>
                <label className="flex flex-col gap-1 text-sm">
                  Alvo em R
                  <input
                    inputMode="decimal"
                    className="min-h-11 rounded-xl bg-bg px-3 ring-1 ring-line"
                    value={desk.payoffR}
                    onChange={(event) => desk.setPayoffR(Number(event.target.value))}
                  />
                </label>
                <button
                  type="button"
                  className="min-h-11 rounded-full bg-ink px-4 text-sm text-bg"
                  onClick={() =>
                    setPaths(
                      monteCarlo({
                        start: desk.capital,
                        winRate: desk.winRate,
                        payoffR: desk.payoffR,
                        riskPct: desk.riskPct,
                        trades: desk.trades,
                        paths: 600,
                        seed: 20261129,
                        goal: desk.capital * 50,
                      }),
                    )
                  }
                >
                  Simular 600 caminhos
                </button>
                {paths && (
                  <div className="flex flex-col gap-3">
                    <dl className="grid grid-cols-2 gap-2 text-sm">
                      <Stat label="Mediana" value={money(paths.median)} />
                      <Stat label="10º–90º" value={`${money(paths.p10)} · ${money(paths.p90)}`} />
                      <Stat
                        label="Chegam a 50×"
                        value={`${((paths.reached / 600) * 100).toFixed(1)}%`}
                      />
                      <Stat label="Caem à metade" value={`${((paths.halved / 600) * 100).toFixed(1)}%`} />
                      <Stat label="Drawdown máximo mediano" value={`${paths.medianMaxDrawdownPct.toFixed(1)}%`} />
                      <Stat label="Expectativa teórica" value={`${paths.expectedR.toFixed(2)} R/op.`} />
                    </dl>
                    <p className="text-xs text-muted">Modelo hipotético de resultados independentes com taxa de acerto e payoff constantes. Não é previsão, backtest nem estimativa de probabilidade real de lucro.</p>
                    <div className="flex h-28 items-end gap-2">
                      {paths.bins.map((bin) => {
                        const max = Math.max(...paths.bins.map((item) => item.n), 1);
                        return (
                          <div key={bin.label} className="flex h-full min-w-0 flex-1 flex-col justify-end gap-1">
                            <div
                              className="w-full rounded-t-md bg-oxide"
                              style={{ height: `${Math.max(4, (bin.n / max) * 100)}%` }}
                            />
                            <span className="truncate text-center text-xs text-muted">{bin.label}</span>
                          </div>
                        );
                      })}
                    </div>
                    <p className="text-xs text-muted">Altura é quantos caminhos terminaram em cada faixa do capital inicial.</p>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </section>

      <footer className="text-xs text-pretty text-muted">
        Implementação original das ideias públicas associadas a Murphy, Edwards e Magee, Bulkowski, Nison, Brooks,
        Grimes, Elder e Douglas. Não é transcrição, não usa as tabelas dos livros e não há vínculo com os autores.
      </footer>
    </main>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-bg px-3 py-2">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="text-sm text-ink">{value}</dd>
    </div>
  );
}
