import { useEffect, useMemo, useState } from "react";
import { Download, FileSpreadsheet, ShieldAlert, ShieldCheck, Sparkles } from "lucide-react";
import {
  buildSampleB3Dataset,
  datasetFromSyntheticBars,
  parseOhlcvCsv,
} from "@/lib/prumo/data";
import {
  DEFAULT_COSTS_B3,
  DEFAULT_STRATEGY_PARAMS,
  runBacktest,
} from "@/lib/prumo/backtest";
import { trainAndEvaluatePatternModel } from "@/lib/prumo/ml";
import { runWalkForwardValidation } from "@/lib/prumo/validation";
import { bootstrapMonteCarlo } from "@/lib/prumo/risk";
import { formatMarkdownAuditReport } from "@/lib/prumo/report";
import { ProductionOpsPanel } from "@/components/prumo/ProductionOpsPanel";
import { randomWalk } from "@/lib/prumo/series";
import type {
  CostModel,
  MarketDataset,
  MarketVenue,
  StrategyId,
  StrategyParams,
  WalkForwardReport,
} from "@/lib/prumo/types";

type Props = {
  capital: number;
  riskPct: number;
};

const STRATEGY_LABELS: { id: StrategyId; label: string }[] = [
  { id: "trend_pullback", label: "Pullback em Tendência (SMA20/50 + RSI)" },
  { id: "breakout_structure", label: "Rompimento 20 Barras + Volume" },
  { id: "mean_reversion_rsi", label: "Reversão à Média (RSI Extremo)" },
  { id: "ia_logistic_pattern", label: "IA Causal (Regressão Logística L2)" },
];

export function QuantLab({ capital, riskPct }: Props) {
  const [dataset, setDataset] = useState<MarketDataset>(() => buildSampleB3Dataset());
  const [symbolInput, setSymbolInput] = useState("PETR4");
  const [marketInput, setMarketInput] = useState<MarketVenue>("B3");
  const [timeframeInput, setTimeframeInput] = useState("auto");
  const [uploadError, setUploadError] = useState<string | null>(null);

  const [params, setParams] = useState<StrategyParams>(DEFAULT_STRATEGY_PARAMS);
  const [costs, setCosts] = useState<CostModel>(DEFAULT_COSTS_B3);
  const [seed, setSeed] = useState(20261129);
  const [folds, setFolds] = useState(3);

  const iaEval = useMemo(
    () => trainAndEvaluatePatternModel(dataset.bars, 5, 0.7),
    [dataset],
  );

  const isIa = params.strategyId === "ia_logistic_pattern";
  // A IA só pode ser avaliada onde o modelo NÃO treinou: começa na validação OOS interna.
  const iaStart = isIa && iaEval.testStartBar >= 0 ? iaEval.testStartBar : undefined;

  const backtest = useMemo(
    () =>
      runBacktest(dataset, {
        initialCapital: capital,
        riskPct,
        params,
        costs,
        iaModel: iaEval,
        startIndex: iaStart,
      }),
    [dataset, capital, riskPct, params, costs, iaEval, iaStart],
  );

  const [walkForward, setWalkForward] = useState<{
    loading: boolean;
    report: WalkForwardReport | null;
    error: string | null;
  }>({ loading: true, report: null, error: null });

  useEffect(() => {
    let cancelled = false;
    setWalkForward((prev) => ({ ...prev, loading: true }));
    const opts = { folds, initialCapital: capital, riskPct, costs, seed, permutations: 60 };
    const fail = (message: string) => {
      if (!cancelled) setWalkForward({ loading: false, report: null, error: message });
    };
    let worker: Worker | null = null;
    let fallbackTimer: ReturnType<typeof setTimeout> | null = null;
    const runInline = () => {
      // Fallback (ambiente sem Worker): adia o cálculo para não congelar o primeiro paint.
      fallbackTimer = setTimeout(() => {
        try {
          const report = runWalkForwardValidation(dataset, params.strategyId, opts);
          if (!cancelled) setWalkForward({ loading: false, report, error: null });
        } catch (err) {
          fail(err instanceof Error ? err.message : "Falha na validação Walk-Forward.");
        }
      }, 30);
    };
    try {
      worker = new Worker(new URL("../../lib/prumo/validation.worker.ts", import.meta.url), { type: "module" });
      worker.onmessage = (event: MessageEvent<{ ok: boolean; report?: WalkForwardReport; error?: string }>) => {
        if (cancelled) return;
        if (event.data.ok && event.data.report) setWalkForward({ loading: false, report: event.data.report, error: null });
        else fail(event.data.error ?? "Falha na validação Walk-Forward.");
      };
      worker.onerror = () => {
        worker?.terminate();
        worker = null;
        if (!cancelled) runInline();
      };
      worker.postMessage({ dataset, strategyId: params.strategyId, opts });
    } catch {
      runInline();
    }
    return () => {
      cancelled = true;
      worker?.terminate();
      if (fallbackTimer) clearTimeout(fallbackTimer);
    };
  }, [dataset, params.strategyId, folds, capital, riskPct, costs, seed]);

  const monteCarlo = useMemo(() => {
    const trades = walkForward.report?.aggregateOosTrades ?? [];
    if (trades.length < 12) return null;
    try {
      return bootstrapMonteCarlo({
        rMultiples: trades.map((t) => t.rMultiple),
        start: capital,
        riskPct,
        trades: 100,
        paths: 2000,
        seed,
        goal: capital * 1.5,
      });
    } catch {
      return null;
    }
  }, [walkForward.report, capital, riskPct, seed]);

  function handleFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    setUploadError(null);
    const inferredSymbol =
      symbolInput.trim() || file.name.replace(/\.[^.]+$/, "").toUpperCase();
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const text = String(reader.result ?? "");
        const parsed = parseOhlcvCsv(text, {
          symbol: inferredSymbol,
          market: marketInput,
          timeframe: timeframeInput.trim().toLowerCase() === "auto" ? undefined : timeframeInput,
          source: "real",
          provider: `Arquivo: ${file.name}`,
        });
        setDataset(parsed);
      } catch (err) {
        setUploadError(err instanceof Error ? err.message : "Erro ao processar CSV.");
      }
    };
    reader.readAsText(file);
  }

  function loadSyntheticBenchmark() {
    setUploadError(null);
    const bars = randomWalk(seed, 600);
    setDataset(
      datasetFromSyntheticBars(bars, {
        symbol: "SYNTH_BENCHMARK",
        market: "SINTETICO",
        timeframe: timeframeInput.trim().toLowerCase() === "auto" ? "1D" : timeframeInput,
        provider: `Passeio Aleatório Sintético (seed ${seed})`,
      }),
    );
  }

  function downloadAuditReport() {
    const md = formatMarkdownAuditReport({
      backtest,
      walkForward: walkForward.report,
      iaEval,
    });
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `prumo-relatorio-${dataset.meta.symbol}-${dataset.meta.hash}.md`;
    a.click();
    URL.revokeObjectURL(url);
  }

  const m = backtest.metrics;
  const diag = walkForward.report?.diagnostics;
  const oos = walkForward.report?.aggregateOosMetrics;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
        <div>
          <h2 className="font-display text-2xl text-ink">Laboratório Quantitativo</h2>
          <p className="text-xs text-muted">
            Sem promessa algorítmica: toda hipótese passa por custos, corte OOS e teste contra o acaso.
          </p>
        </div>
        <button
          type="button"
          onClick={downloadAuditReport}
          className="inline-flex min-h-10 items-center gap-1.5 rounded-full bg-ink px-3.5 text-xs font-medium text-bg"
        >
          <Download className="size-3.5" aria-hidden="true" />
          Exportar Relatório (.md)
        </button>
      </div>

      <p className="rounded-xl bg-bg px-3 py-2 text-xs text-muted ring-1 ring-line">
        Diagnóstico exploratório consultivo na interface: toda validação oficial (5 estágios do Manifesto) e a decisão
        determinística (<code className="font-mono">evaluate_gate</code>) pertencem exclusivamente ao núcleo Python (
        <code className="font-mono">AGUARDAR</code> · <code className="font-mono">orders_enabled=false</code>).
      </p>

      {/* Proveniência do Dataset */}
      <div className="flex flex-col gap-2.5 rounded-xl bg-bg p-3 ring-1 ring-line">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span
            className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium ${
              dataset.meta.source === "real"
                ? "bg-pine-soft text-pine"
                : "bg-oxide-soft text-oxide"
            }`}
          >
            <FileSpreadsheet className="size-3.5" aria-hidden="true" />
            {dataset.meta.source === "real" ? "DADO IMPORTADO" : "SÉRIE SINTÉTICA — NÃO É DADO DE MERCADO"}
          </span>
          <span className="text-xs text-muted">
            {dataset.meta.symbol} · {dataset.meta.market} · {dataset.meta.timeframe} · {dataset.meta.barCount} barras · sha256{" "}
            <code className="font-mono">{dataset.meta.hash}…</code>
          </span>
        </div>
        <p className="text-xs text-muted">
          Janela: {dataset.meta.fromDate} até {dataset.meta.toDate} ({dataset.meta.provider})
        </p>
        {dataset.meta.warnings.map((w) => (
          <p key={w} className="text-xs text-oxide">
            • {w}
          </p>
        ))}

        <div className="grid grid-cols-3 gap-2 pt-1 text-xs">
          <label className="flex flex-col gap-1">
            Ticker
            <input
              className="min-h-9 rounded-lg bg-surface px-2.5 ring-1 ring-line"
              value={symbolInput}
              onChange={(e) => setSymbolInput(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1">
            Mercado
            <select
              className="min-h-9 rounded-lg bg-surface px-2 ring-1 ring-line"
              value={marketInput}
              onChange={(e) => setMarketInput(e.target.value as MarketVenue)}
            >
              <option value="B3">B3</option>
              <option value="US">US</option>
              <option value="CRYPTO">CRYPTO</option>
              <option value="FX">FX</option>
              <option value="OUTRO">OUTRO</option>
            </select>
          </label>
          <label className="flex flex-col gap-1">
            Timeframe (auto = detectar)
            <input
              className="min-h-9 rounded-lg bg-surface px-2.5 ring-1 ring-line"
              value={timeframeInput}
              onChange={(e) => setTimeframeInput(e.target.value)}
            />
          </label>
        </div>

        <div className="flex flex-wrap items-center gap-2 pt-1">
          <label className="inline-flex min-h-10 cursor-pointer items-center rounded-full bg-surface px-3.5 text-xs text-ink ring-1 ring-line">
            Importar CSV (B3 / Yahoo / etc.)
            <input type="file" accept=".csv,.txt" onChange={handleFileChange} className="sr-only" />
          </label>
          <button
            type="button"
            onClick={loadSyntheticBenchmark}
            className="min-h-10 rounded-full bg-surface px-3 text-xs text-muted ring-1 ring-line"
          >
            Testar série sintética
          </button>
        </div>
        {uploadError && <p className="text-xs text-oxide">{uploadError}</p>}
      </div>

      {/* Estratégia e Custos */}
      <div className="flex flex-col gap-2.5 rounded-xl bg-bg p-3 ring-1 ring-line">
        <label className="flex flex-col gap-1 text-xs">
          Estratégia
          <select
            className="min-h-10 rounded-lg bg-surface px-2.5 text-sm ring-1 ring-line"
            value={params.strategyId}
            onChange={(e) =>
              setParams((prev) => ({ ...prev, strategyId: e.target.value as StrategyId }))
            }
          >
            {STRATEGY_LABELS.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </select>
        </label>

        <div className="grid grid-cols-3 gap-2 text-xs">
          <label className="flex flex-col gap-1">
            Stop (× ATR)
            <input
              type="number"
              step="0.1"
              className="min-h-9 rounded-lg bg-surface px-2 ring-1 ring-line"
              value={params.atrStopMult}
              onChange={(e) =>
                setParams((prev) => ({ ...prev, atrStopMult: Math.max(0.5, Number(e.target.value) || 1.8) }))
              }
            />
          </label>
          <label className="flex flex-col gap-1">
            Alvo (R)
            <input
              type="number"
              step="0.2"
              className="min-h-9 rounded-lg bg-surface px-2 ring-1 ring-line"
              value={params.payoffR}
              onChange={(e) =>
                setParams((prev) => ({ ...prev, payoffR: Math.max(0.5, Number(e.target.value) || 2) }))
              }
            />
          </label>
          <label className="flex flex-col gap-1">
            Prazo máx (barras)
            <input
              type="number"
              step="1"
              className="min-h-9 rounded-lg bg-surface px-2 ring-1 ring-line"
              value={params.maxBars}
              onChange={(e) =>
                setParams((prev) => ({ ...prev, maxBars: Math.max(3, Math.floor(Number(e.target.value) || 20)) }))
              }
            />
          </label>
        </div>

        <div className="grid grid-cols-3 gap-2 text-xs">
          <label className="flex flex-col gap-1">
            Taxa ponta (%)
            <input
              type="number"
              step="0.01"
              className="min-h-9 rounded-lg bg-surface px-2 ring-1 ring-line"
              value={costs.feePct}
              onChange={(e) =>
                setCosts((prev) => ({ ...prev, feePct: Math.max(0, Number(e.target.value) || 0) }))
              }
            />
          </label>
          <label className="flex flex-col gap-1">
            Slippage ponta (%)
            <input
              type="number"
              step="0.01"
              className="min-h-9 rounded-lg bg-surface px-2 ring-1 ring-line"
              value={costs.slippagePct}
              onChange={(e) =>
                setCosts((prev) => ({ ...prev, slippagePct: Math.max(0, Number(e.target.value) || 0) }))
              }
            />
          </label>
          <label className="flex flex-col gap-1">
            Seed / Folds
            <div className="flex gap-1">
              <input
                type="number"
                className="min-h-9 w-full rounded-lg bg-surface px-2 ring-1 ring-line"
                value={seed}
                onChange={(e) => setSeed(Math.floor(Number(e.target.value) || 42))}
              />
              <input
                type="number"
                min={2}
                max={6}
                className="min-h-9 w-14 rounded-lg bg-surface px-2 ring-1 ring-line"
                value={folds}
                onChange={(e) => setFolds(Math.min(6, Math.max(2, Math.floor(Number(e.target.value) || 3))))}
              />
            </div>
          </label>
        </div>
      </div>

      <div className="grid grid-cols-3 gap-2 text-xs rounded-xl bg-bg p-3 ring-1 ring-line">
        <label className="flex flex-col gap-1">
          Lote mínimo
          <input
            type="number"
            min={1}
            className="min-h-9 rounded-lg bg-surface px-2 ring-1 ring-line"
            value={costs.lotSize ?? 1}
            onChange={(e) => setCosts((prev) => ({ ...prev, lotSize: Math.max(1, Math.floor(Number(e.target.value) || 1)) }))}
          />
        </label>
        <label className="flex flex-col gap-1">
          Alavancagem máx. (×)
          <input
            type="number"
            step="0.5"
            min={0.5}
            className="min-h-9 rounded-lg bg-surface px-2 ring-1 ring-line"
            value={costs.maxLeverage ?? 1}
            onChange={(e) => setCosts((prev) => ({ ...prev, maxLeverage: Math.max(0.5, Number(e.target.value) || 1) }))}
          />
        </label>
        <label className="flex flex-col gap-1">
          Aluguel venda (% a.a.)
          <input
            type="number"
            step="0.5"
            min={0}
            className="min-h-9 rounded-lg bg-surface px-2 ring-1 ring-line"
            value={costs.shortBorrowPctYear ?? 2}
            onChange={(e) => setCosts((prev) => ({ ...prev, shortBorrowPctYear: Math.max(0, Number(e.target.value) || 0) }))}
          />
        </label>
      </div>

      {/* Métricas de Backtest */}
      <div className="flex flex-col gap-2 rounded-xl bg-bg p-3 ring-1 ring-line">
        <p className="text-xs font-medium tracking-wide text-muted uppercase">
          Backtest ({backtest.windowLabel})
        </p>
        <dl className="grid grid-cols-2 gap-2 text-xs">
          <MetricBox label="Retorno Líquido" value={`${m.netReturnPct.toFixed(2)}%`} />
          <MetricBox label="Buy & Hold" value={`${m.buyAndHoldReturnPct.toFixed(2)}%`} />
          <MetricBox label="Expectativa / Trade" value={`${m.expectancyR.toFixed(2)} R`} />
          <MetricBox label="Profit Factor" value={m.profitFactor.toFixed(2)} />
          <MetricBox label="Max Drawdown" value={`${m.maxDrawdownPct.toFixed(2)}%`} />
          <MetricBox label="Sharpe / Sortino" value={`${m.sharpeRatio.toFixed(2)} / ${m.sortinoRatio.toFixed(2)}`} />
          <MetricBox label="Operações / Acerto" value={`${m.totalTrades} / ${m.winRatePct.toFixed(1)}%`} />
          <MetricBox label="Máx. Perdas Seguidas" value={String(m.maxConsecutiveLosses)} />
          <MetricBox label="CAGR" value={`${m.cagrPct.toFixed(2)}%`} />
          <MetricBox label="Exposição" value={`${m.exposurePct.toFixed(0)}%`} />
        </dl>
        <p className="text-[11px] text-muted">
          Equity marcada a mercado (fechamentos); {m.periodsPerYear} períodos/ano.
        </p>
        {isIa && (
          <p className="text-xs text-oxide">
            • IA: backtest limitado à validação OOS (a partir da barra {iaEval.testStartBar}); antes disso o modelo estava
            treinando.
            {!iaEval.passedGate && " Nenhum cabeçote passou no gate, então a estratégia não opera."}
          </p>
        )}
        {(backtest.sizingCaps.skippedNoSize > 0 ||
          backtest.sizingCaps.leverage + backtest.sizingCaps.volume + backtest.sizingCaps.lot > 0) && (
          <p className="text-xs text-oxide">
            • Tamanho limitado: {backtest.sizingCaps.leverage} por alavancagem, {backtest.sizingCaps.volume} por
            volume, {backtest.sizingCaps.lot} por lote; {backtest.sizingCaps.skippedNoSize} sinal(is) sem capital para
            1 unidade/lote.
          </p>
        )}
      </div>

      {/* Walk-Forward e Diagnóstico Anti-Overfitting */}
      <div className="flex flex-col gap-2 rounded-xl bg-bg p-3 ring-1 ring-line">
        <div className="flex items-center justify-between gap-2">
          <p className="text-xs font-medium tracking-wide text-muted uppercase">
            Walk-Forward OOS &amp; Anti-Overfitting
          </p>
          {diag && (
            <span
              className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium ${
                diag.verdict === "APROVADO_PARA_PESQUISA"
                  ? "bg-pine-soft text-pine"
                  : "bg-oxide-soft text-oxide"
              }`}
            >
              {diag.verdict === "APROVADO_PARA_PESQUISA" ? (
                <ShieldCheck className="size-3.5" aria-hidden="true" />
              ) : (
                <ShieldAlert className="size-3.5" aria-hidden="true" />
              )}
              {diag.verdict}
            </span>
          )}
        </div>
        {walkForward.loading ? (
          <p className="text-xs text-muted">Calculando validação (otimização + teste de permutação aninhado)…</p>
        ) : walkForward.error ? (
          <p className="text-xs text-oxide">{walkForward.error}</p>
        ) : (
          diag &&
          oos && (
            <>
              <dl className="grid grid-cols-2 gap-2 text-xs">
                <MetricBox label="Retorno OOS Agregado" value={`${oos.netReturnPct.toFixed(2)}%`} />
                <MetricBox label="Expectativa OOS" value={`${oos.expectancyR.toFixed(2)} R`} />
                <MetricBox label="Retenção Sharpe IS→OOS" value={`${(diag.isToOosSharpeRatio * 100).toFixed(0)}%`} />
                <MetricBox label="p-valor (nulo aninhado)" value={diag.permutationPValue.toFixed(3)} />
                <MetricBox label="Deflated Sharpe (prob.)" value={`${(diag.deflatedSharpeProbability * 100).toFixed(0)}%`} />
                <MetricBox
                  label="IC95% Expectativa OOS"
                  value={`${Number.isFinite(diag.oosExpectancyCI95[0]) ? diag.oosExpectancyCI95[0].toFixed(2) : "n/d"} a ${Number.isFinite(diag.oosExpectancyCI95[1]) ? diag.oosExpectancyCI95[1].toFixed(2) : "n/d"} R`}
                />
                <MetricBox label="Folds executadas" value={`${diag.foldsExecuted}/${diag.foldsRequested}`} />
              </dl>
              {diag.reasons.map((r) => (
                <p key={r} className="text-xs text-pretty text-muted">
                  • {r}
                </p>
              ))}
              {monteCarlo && (
                <p className="text-xs text-pretty text-muted">
                  • Monte Carlo empírico (bootstrap de R, 100 operações, risco {riskPct}%): mediana{" "}
                  {monteCarlo.median.toFixed(0)}, P10 {monteCarlo.p10.toFixed(0)}, P90 {monteCarlo.p90.toFixed(0)};{" "}
                  {((monteCarlo.halved / 2000) * 100).toFixed(1)}% dos caminhos perdem metade do capital. Cenário, não
                  previsão.
                </p>
              )}
            </>
          )
        )}
      </div>

      {/* IA Causal */}
      <div className="flex flex-col gap-2 rounded-xl bg-bg p-3 ring-1 ring-line">
        <div className="flex items-center justify-between gap-2">
          <p className="inline-flex items-center gap-1 text-xs font-medium tracking-wide text-muted uppercase">
            <Sparkles className="size-3.5" aria-hidden="true" />
            IA de Padrões (Gate vs. Baseline)
          </p>
          <span
            className={`rounded-full px-2 py-0.5 text-xs font-medium ${
              iaEval.passedGate ? "bg-pine-soft text-pine" : "bg-oxide-soft text-oxide"
            }`}
          >
            {iaEval.passedGate ? "DIAGNÓSTICO LOCAL OK (CONSULTIVO)" : "DIAGNÓSTICO REPROVADO"}
          </span>
        </div>
        <dl className="grid grid-cols-2 gap-2 text-xs">
          <MetricBox
            label="Acurácia OOS vs. Base"
            value={`${(iaEval.accuracy * 100).toFixed(1)}% vs ${(iaEval.baselineAccuracy * 100).toFixed(1)}%`}
          />
          <MetricBox
            label="Brier Score vs. Base"
            value={`${iaEval.brierScore.toFixed(4)} vs ${iaEval.baselineBrier.toFixed(4)}`}
          />
        </dl>
        <dl className="grid grid-cols-2 gap-2 text-xs">
          <MetricBox
            label={`Cabeçote alta (t=${iaEval.up.brierTStat.toFixed(2)})`}
            value={iaEval.up.passedGate ? "consultivo ok" : "reprovado"}
          />
          <MetricBox
            label={`Cabeçote baixa (t=${iaEval.down.brierTStat.toFixed(2)})`}
            value={iaEval.down.passedGate ? "consultivo ok" : "reprovado"}
          />
        </dl>
        <p className="text-xs text-pretty text-muted">{iaEval.gateReason}</p>
      </div>

      <ProductionOpsPanel
        oosReturns={walkForward.report?.folds.flatMap((f) => f.oosTrades.map((t) => t.netPnl / Math.max(1, t.entryPrice * t.shares))) ?? []}
        nTrials={STRATEGY_LABELS.length}
      />
    </div>
  );
}

function MetricBox({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg bg-surface px-2.5 py-2 ring-1 ring-line/60">
      <dt className="text-[11px] text-muted">{label}</dt>
      <dd className="mt-0.5 font-medium text-ink">{value}</dd>
    </div>
  );
}
