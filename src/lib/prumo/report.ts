import { blockBootstrapCI, mean, periodSharpe } from "./stats.ts";
import { estimateSwingTax } from "./tax.ts";
import type { BacktestResult, IALogisticHead, IAPatternEvaluation, WalkForwardReport } from "./types.ts";

const f2 = (x: number) => (Number.isFinite(x) ? x.toFixed(2) : "n/d");

function headLine(h: IALogisticHead): string {
  return `- **Cabeçote "${h.label}":** acurácia ${(h.accuracy * 100).toFixed(1)}% vs. base ${(h.baselineAccuracy * 100).toFixed(1)}% · Brier ${h.brierScore.toFixed(4)} vs. ${h.baselineBrier.toFixed(4)} · t=${h.brierTStat.toFixed(2)} · ${h.passedGate ? "DIAGNÓSTICO LOCAL OK (CONSULTIVO)" : "REPROVADO"}`;
}

export function formatMarkdownAuditReport(params: {
  backtest: BacktestResult;
  walkForward?: WalkForwardReport | null;
  iaEval?: IAPatternEvaluation | null;
}): string {
  const { backtest, walkForward, iaEval } = params;
  const m = backtest.metrics;
  const meta = backtest.datasetMeta;
  const ppy = m.periodsPerYear;

  const rets: number[] = [];
  for (let i = 1; i < backtest.equityCurve.length; i++) {
    const prev = backtest.equityCurve[i - 1].equity;
    if (prev > 0) rets.push((backtest.equityCurve[i].equity - prev) / prev);
  }
  const sharpeCI = blockBootstrapCI(rets, (s) => periodSharpe(s) * Math.sqrt(ppy), { blockLen: 10, iters: 400, seed: 42 });
  const rCI = blockBootstrapCI(backtest.trades.map((t) => t.rMultiple), (s) => mean(s), { iters: 800, seed: 42 });
  const tax = estimateSwingTax(backtest.trades);
  const caps = backtest.sizingCaps;

  const lines: string[] = [
    `# Relatório Quantitativo Auditável — Prumo`,
    ``,
    `## 1. Proveniência e Reprodutibilidade`,
    `- **Ativo / Mercado:** ${meta.symbol} (${meta.market}) · Timeframe ${meta.timeframe}`,
    `- **Origem dos Dados:** ${meta.source === "real" ? "DADO HISTÓRICO IMPORTADO" : "SÉRIE SINTÉTICA (NÃO USAR PARA DECISÃO REAL)"} (${meta.provider})`,
    `- **Janela:** ${meta.fromDate} até ${meta.toDate} (${meta.barCount} barras)`,
    `- **SHA-256 do Dataset:** \`${meta.sha256}\``,
    `- **Motor / Hash da Configuração:** ${backtest.engineVersion} · \`${backtest.configHash}\``,
    `- **Estratégia / Parâmetros:** \`${JSON.stringify(backtest.params)}\``,
    `- **Modelo de Custos:** Taxa ${backtest.costs.feePct}%/ponta · Slippage ${backtest.costs.slippagePct}%/ponta · Corretagem ${backtest.costs.commissionFixed} · Multiplicador ${backtest.costs.multiplier} · Lote ${backtest.costs.lotSize ?? 1} · Alavancagem máx. ${backtest.costs.maxLeverage ?? 1}× · Participação máx. no volume ${backtest.costs.maxVolumeParticipationPct ?? 0}% · Aluguel (vendas) ${backtest.costs.shortBorrowPctYear ?? 0}% a.a.`,
    ...(meta.warnings.length > 0 ? [``, `**Avisos dos dados:**`, ...meta.warnings.map((w) => `- ${w}`)] : []),
    ``,
    `## 2. Desempenho e Risco (Backtest na Janela, equity marcada a mercado)`,
    `| Métrica | Valor |`,
    `| :--- | ---: |`,
    `| Capital Inicial → Final | ${backtest.initialCapital.toFixed(2)} → ${backtest.finalCapital.toFixed(2)} ${meta.currency} |`,
    `| Retorno Líquido vs. Buy & Hold | ${f2(m.netReturnPct)}% vs. ${f2(m.buyAndHoldReturnPct)}% (Excesso: ${f2(m.excessVsBuyHoldPct)}%) |`,
    `| CAGR (${ppy} períodos/ano) | ${f2(m.cagrPct)}% |`,
    `| Total de Operações / Taxa de Acerto | ${m.totalTrades} / ${m.winRatePct.toFixed(1)}% |`,
    `| Expectativa Média (R) [IC95% bootstrap] | ${m.expectancyR.toFixed(3)} R [${f2(rCI[0])}; ${f2(rCI[1])}] |`,
    `| Profit Factor | ${f2(m.profitFactor)} |`,
    `| Sharpe [IC95% bootstrap em blocos] | ${f2(m.sharpeRatio)} [${f2(sharpeCI[0])}; ${f2(sharpeCI[1])}] |`,
    `| Sortino / Calmar | ${f2(m.sortinoRatio)} / ${f2(m.calmarRatio)} |`,
    `| Drawdown Máximo (fechamento, MtM) | ${f2(m.maxDrawdownPct)}% |`,
    `| Maior Sequência de Perdas | ${m.maxConsecutiveLosses} |`,
    `| Exposição no Mercado | ${m.exposurePct.toFixed(1)}% |`,
    `| IR estimado (aprox.) | ${f2(tax.total)} ${meta.currency} (swing ${f2(tax.swingTax)} · day trade ${f2(tax.dayTradeTax)}) |`,
    ``,
    `> ${tax.note}`,
    `> Drawdown usa fechamentos; excursões intrabarra (mínimas) não são capturadas.`,
    ...(caps.leverage + caps.volume + caps.lot + caps.skippedNoSize > 0
      ? [
          `> Restrições de tamanho aplicadas: ${caps.leverage} por alavancagem, ${caps.volume} por volume, ${caps.lot} por lote; ${caps.skippedNoSize} sinal(is) descartado(s) por capital insuficiente para 1 unidade/lote.`,
        ]
      : []),
  ];

  if (walkForward) {
    const oos = walkForward.aggregateOosMetrics;
    const d = walkForward.diagnostics;
    lines.push(
      ``,
      `## 3. Validação Fora da Amostra (Walk-Forward) e Anti-Overfitting`,
      `- **Veredito Estatístico:** **${d.verdict}**`,
      `- **Motor / Hash da Configuração WF:** ${walkForward.engineVersion} · \`${walkForward.configHash}\``,
      `- **Seed:** \`${walkForward.seed}\` · Tentativas na grade: ${d.trialsCount} · Folds executadas: ${d.foldsExecuted}/${d.foldsRequested} (ignoradas: ${d.foldsSkipped})`,
      `- **Retorno OOS Agregado:** ${f2(oos.netReturnPct)}% (${oos.totalTrades} trades OOS)`,
      `- **Expectativa OOS [IC95%] / Profit Factor OOS:** ${oos.expectancyR.toFixed(3)} R [${f2(d.oosExpectancyCI95[0])}; ${f2(d.oosExpectancyCI95[1])}] / ${f2(oos.profitFactor)}`,
      `- **Sharpe OOS [IC95%]:** ${f2(oos.sharpeRatio)} [${f2(d.oosSharpeCI95[0])}; ${f2(d.oosSharpeCI95[1])}]`,
      `- **Deflated Sharpe (Bailey & López de Prado):** probabilidade ${(d.deflatedSharpeProbability * 100).toFixed(1)}% · Sharpe anualizado deflacionado ${f2(d.deflatedSharpeEstimate)}`,
      `- **Drawdown Máximo OOS:** ${f2(oos.maxDrawdownPct)}%`,
      `- **Retenção IS → OOS (Sharpe):** ${(d.isToOosSharpeRatio * 100).toFixed(1)}%`,
      `- **Estabilidade de Vizinhança:** ${d.neighborhoodStabilityPct.toFixed(1)}%`,
      `- **P-Valor (permutação aninhada, ${d.permutationsRun} séries):** ${d.permutationPValue.toFixed(4)} — ${d.nullModel}`,
      ...d.reasons.map((r) => `- **Diagnóstico:** ${r}`),
      ``,
      `| Fold | Treino | Teste | Parâmetros escolhidos | Trades OOS | Exp. IS → OOS (R) |`,
      `| :-- | :-- | :-- | :-- | --: | --: |`,
      ...walkForward.folds.map(
        (fo) =>
          `| ${fo.fold} | ${fo.trainDates[0]} → ${fo.trainDates[1]} | ${fo.testDates[0]} → ${fo.testDates[1]} | stop ${fo.chosenParams.atrStopMult}×ATR, alvo ${fo.chosenParams.payoffR}R, prazo ${fo.chosenParams.maxBars} | ${fo.oosTrades.length} | ${fo.inSampleMetrics.expectancyR.toFixed(2)} → ${fo.outOfSampleMetrics.expectancyR.toFixed(2)} |`,
      ),
    );
  }

  if (iaEval) {
    lines.push(
      ``,
      `## 4. Avaliação de IA para Reconhecimento de Padrões`,
      `- **Modelo:** ${iaEval.modelType} · horizonte ${iaEval.horizonBars} barras · rótulo ±${iaEval.labelAtrMult}×ATR`,
      `- **Amostras Treino / Validação OOS:** ${iaEval.trainSamples} / ${iaEval.testSamples} (validação inicia na barra ${iaEval.testStartBar}; o backtest da IA só deve ser lido a partir daí)`,
      headLine(iaEval.up),
      headLine(iaEval.down),
      `- **Status Diagnóstico Local (Consultivo — não substitui \`evaluate_gate\` Python):** ${iaEval.passedGate ? "DIAGNÓSTICO LOCAL OK (CONSULTIVO)" : "REPROVADO"} — ${iaEval.gateReason}`,
    );
  }

  lines.push(
    ``,
    `---`,
    `Relatório exploratório consultivo da interface (\`seed=42\`, \`orders_enabled=false\`). Autoridade quantitativa e decisão \`evaluate_gate\` (\`AGUARDAR\`) pertencem exclusivamente ao núcleo Python (\`engine/prumo_engine/\`). Não é recomendação financeira nem validação para capital real.`,
  );
  return lines.join("\n");
}
