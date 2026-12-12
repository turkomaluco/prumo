import { ShieldCheck } from "lucide-react";
import { ProductionOpsPanel } from "@/components/prumo/ProductionOpsPanel";

type Props = {
  capital: number;
  riskPct: number;
};

/**
 * Console Somente Leitura do Laboratório Quantitativo (Manifesto Prumo Quant v3.1 — Seções 3 e 13).
 *
 * Cálculos quantitativos paralelos no frontend TypeScript (backtest, walk-forward, ML e Monte Carlo
 * no navegador) foram permanentemente desativados. Toda pesquisa, validação estatística
 * (DSR >= 0,95, PBO <= 0,10, OOS >= 1,2 × MinTRL, CPCV >= 0,60, estresse +25%) e decisão
 * determinística (`AGUARDAR` / `SINAL_APROVADO` / `BLOQUEADO`) pertencem exclusivamente ao
 * núcleo Python (`engine/prumo_engine/`), mantendo `orders_enabled=false` e `fail_closed=true`.
 */
export function QuantLab({ capital, riskPct }: Props) {
  return (
    <div className="flex flex-col gap-4">
      <div className="rounded-2xl border border-line bg-bg p-4">
        <div className="flex items-start gap-3">
          <ShieldCheck className="mt-0.5 h-5 w-5 shrink-0 text-pine" />
          <div className="flex flex-col gap-1 text-sm">
            <h2 className="font-display text-xl text-ink">
              Laboratório Quantitativo — Somente Leitura (Manifesto v3.1)
            </h2>
            <p className="text-pretty text-muted">
              A interface Tauri exibe exclusivamente resultados auditados pelo núcleo Python (
              <code>engine/prumo_engine/</code>). Backtests, validações estatísticas e simulações
              paralelas no navegador foram desativados para preservar a autoridade quantitativa
              única e impedir divergências entre pesquisa e risco.
            </p>
            <div className="mt-2 flex flex-wrap gap-2 text-xs text-ink">
              <span className="rounded-full bg-surface px-2.5 py-1 ring-1 ring-line">
                orders_enabled=false
              </span>
              <span className="rounded-full bg-surface px-2.5 py-1 ring-1 ring-line">
                fail_closed=true
              </span>
              <span className="rounded-full bg-surface px-2.5 py-1 ring-1 ring-line">
                PRUMO_SEED=42
              </span>
              <span className="rounded-full bg-surface px-2.5 py-1 ring-1 ring-line">
                Decisão padrão: AGUARDAR
              </span>
              <span className="rounded-full bg-surface px-2.5 py-1 ring-1 ring-line">
                Referência exibida: R$ {capital.toLocaleString("pt-BR")} · risco {riskPct}%
              </span>
            </div>
          </div>
        </div>
      </div>

      <ProductionOpsPanel oosReturns={[]} nTrials={0} />
    </div>
  );
}
