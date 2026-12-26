import React, { useMemo, useState } from "react";
import type { DriftStabilityState, StrategyLifecycleState } from "@/lib/prumo/governance";
import "./PrumoFocusView.css";

export type { DriftStabilityState, StrategyLifecycleState };

export type SessionState =
  | "AGUARDAR"
  | "BLOQUEADO"
  | "SINAL_APROVADO"
  | "IDLE"
  | "MONITORING"
  | "OUT_OF_WINDOW"
  | "IN_POSITION"
  | "DAILY_LOCKED"
  | "SPEC_UNVALIDATED";

export interface ActivePosition {
  side: "COMPRA" | "VENDA";
  contracts: number;
  entryPrice: number;
  currentPrice: number;
  stopPrice: number;
  targetPrice: number;
  unrealizedBrl: number;
}

export interface JournalEntry {
  id: string;
  time: string;
  side: "Compra" | "Venda";
  setup: "Manhã 15m" | "Tarde 5m";
  netPnlBrl: number;
  status: "Executado" | "Bloqueado (Trava)";
}

export interface PrumoFocusProps {
  symbol?: string;
  ordersEnabled?: boolean;
  specValidated?: boolean;
  initialCapitalBrl?: number;
  dailyPnlBrl?: number;
  dailyMaxLossBrl?: number;
  sessionState?: SessionState;
  driftStabilityState?: DriftStabilityState;
  lifecycleStage?: StrategyLifecycleState | null;
  position?: ActivePosition | null;
  journal?: JournalEntry[];
  onToggleSession?: (nextActive: boolean) => void;
  onFlattenPosition?: () => void;
  renderChart?: () => React.ReactNode;
}

const formatBrl = (val: number): string => {
  const sign = val < 0 ? "-" : val > 0 ? "+" : "";
  return `${sign}R$ ${Math.abs(val).toFixed(2).replace(".", ",")}`;
};

export const PrumoFocusView: React.FC<PrumoFocusProps> = ({
  symbol = "WIN",
  ordersEnabled = false,
  specValidated = false,
  initialCapitalBrl = 1000,
  dailyPnlBrl = 0,
  dailyMaxLossBrl = 75,
  sessionState = "AGUARDAR",
  driftStabilityState = "NORMAL",
  lifecycleStage = null,
  position = null,
  journal = [],
  onToggleSession,
  onFlattenPosition,
  renderChart,
}) => {
  const [sessionActive, setSessionActive] = useState<boolean>(
    sessionState === "MONITORING" || sessionState === "IN_POSITION"
  );

  // Trava constitucional do MANIFESTO PRUMO QUANT: a interface NUNCA habilita ordens reais.
  const isLiveExecution = false;
  void ordersEnabled;
  const isDailyLocked =
    sessionState === "DAILY_LOCKED" || dailyPnlBrl <= -Math.abs(dailyMaxLossBrl);

  const effectiveState: SessionState = useMemo(() => {
    if (sessionState === "BLOQUEADO" || sessionState === "OUT_OF_WINDOW" || driftStabilityState === "SUSPENSO") {
      return "BLOQUEADO";
    }
    if (!specValidated && (sessionState === "IDLE" || sessionState === "AGUARDAR")) {
      return "SPEC_UNVALIDATED";
    }
    if (isDailyLocked) return "DAILY_LOCKED";
    if (position) return "IN_POSITION";
    if (sessionState === "IDLE" || sessionState === "MONITORING") return "AGUARDAR";
    return sessionState;
  }, [specValidated, sessionState, driftStabilityState, isDailyLocked, position]);

  const lossUsedPct = useMemo(() => {
    if (dailyPnlBrl >= 0) return 0;
    const used = Math.min(100, (Math.abs(dailyPnlBrl) / Math.abs(dailyMaxLossBrl)) * 100);
    return Math.round(used);
  }, [dailyPnlBrl, dailyMaxLossBrl]);

  const equityBrl = initialCapitalBrl + dailyPnlBrl + (position?.unrealizedBrl ?? 0);

  const statusBadgeText = useMemo(() => {
    switch (effectiveState) {
      case "BLOQUEADO":
        return `BLOQUEADO • Oscilação ${driftStabilityState}`;
      case "SINAL_APROVADO":
        return `SINAL_APROVADO • PAPER • Oscilação ${driftStabilityState}`;
      case "SPEC_UNVALIDATED":
        return `AGUARDAR • Custos não auditados • Oscilação ${driftStabilityState}`;
      case "DAILY_LOCKED":
        return `BLOQUEADO • TRAVA DIÁRIA (-R$ ${dailyMaxLossBrl.toFixed(0)})`;
      case "IN_POSITION":
        return `POSICIONADO • 1 ${symbol} • Oscilação ${driftStabilityState}`;
      default:
        return `AGUARDAR • Trava de segurança ativa • Oscilação ${driftStabilityState}`;
    }
  }, [effectiveState, driftStabilityState, dailyMaxLossBrl, symbol]);

  const handlePrimaryAction = () => {
    if (position && onFlattenPosition) {
      onFlattenPosition();
      return;
    }
    if (isDailyLocked) return;
    const next = !sessionActive;
    setSessionActive(next);
    onToggleSession?.(next);
  };

  return (
    <div className={`prumo-shell state-${effectiveState.toLowerCase()}`}>
      <header className="prumo-topbar">
        <div className="prumo-brand">
          <span className="prumo-logo">PRUMO</span>
          <span className="prumo-pill">
            {symbol} • 1 Contrato{lifecycleStage ? ` • ${lifecycleStage}` : ""}
          </span>
        </div>

        <div className="prumo-mode-tag safe">
          {isLiveExecution
            ? "Backtest / Paper • Ordens desativadas"
            : "AGUARDAR • Backtest / Paper • Ordens desativadas"}
        </div>

        <div className="prumo-state-chip">{statusBadgeText}</div>
      </header>

      <section className="prumo-kpis" aria-label="Resumo do dia">
        <div className="prumo-card">
          <span className="kpi-label">Resultado do dia</span>
          <strong
            className={`kpi-value ${
              dailyPnlBrl > 0 ? "pos" : dailyPnlBrl < 0 ? "neg" : ""
            }`}
          >
            {formatBrl(dailyPnlBrl)}
          </strong>
          <div className="loss-meter" title="Limite diário de perda: quanto da proteção do dia já foi usado">
            <div
              className="loss-meter-fill"
              style={{ width: `${lossUsedPct}%` }}
            />
          </div>
          <span className="kpi-sub">
            Trava diária: -{formatBrl(dailyMaxLossBrl).replace("+", "")}
          </span>
        </div>

        <div className="prumo-card">
          <span className="kpi-label">Posição aberta</span>
          {position ? (
            <>
              <strong className="kpi-value">
                {position.side} • {position.contracts} {symbol}
              </strong>
              <span className="kpi-sub">
                Stop máx. 250 pts ({position.stopPrice.toFixed(0)}) • Alvo 1,5R (
                {position.targetPrice.toFixed(0)})
              </span>
            </>
          ) : (
            <>
              <strong className="kpi-value neutral">ZERADO (FLAT)</strong>
              <span className="kpi-sub">
                Janelas: 09:30–12:00 (15m) • 13:00–16:15 (5m)
              </span>
            </>
          )}
        </div>

        <div className="prumo-card">
          <span className="kpi-label">Saldo e proteção</span>
          <strong className="kpi-value">{formatBrl(equityBrl)}</strong>
          <span className="kpi-sub">
            1 contrato • Sem overnight • Cap 250 pts
          </span>
        </div>
      </section>

      <section className="prumo-chart-stage" aria-label="Gráfico de preço">
        {renderChart ? (
          renderChart()
        ) : (
          <div className="chart-clean-placeholder">
            <span>ProCandleChart • Preço, Entrada, Alvo (1,5R) e Stop (máx. 250 pts)</span>
          </div>
        )}
      </section>

      <section className="prumo-bottom">
        <button
          type="button"
          className={`prumo-cta ${position ? "danger" : "primary"}`}
          disabled={!position && isDailyLocked}
          onClick={handlePrimaryAction}
        >
          {position
            ? "Encerrar Posição Agora"
            : isDailyLocked
            ? "Trava Diária Ativa (Encerrado Hoje)"
            : sessionActive
            ? "Pausar Sessão"
            : "Iniciar Sessão Paper"}
        </button>

        <div className="prumo-journal" aria-label="Registro do dia">
          <div className="journal-header">
            <span>Registro do dia</span>
            <span>{journal.length} registro(s)</span>
          </div>
          {journal.length === 0 ? (
            <div className="journal-empty">
              Nenhuma operação registrada hoje. Modo fail-closed ativo.
            </div>
          ) : (
            <ul className="journal-list">
              {journal.slice(0, 4).map((item) => (
                <li key={item.id} className="journal-row">
                  <span>{item.time}</span>
                  <span>
                    {item.side} • {item.setup}
                  </span>
                  <span className={item.netPnlBrl >= 0 ? "pos" : "neg"}>
                    {formatBrl(item.netPnlBrl)}
                  </span>
                  <span className="journal-status">{item.status}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
    </div>
  );
};

export default PrumoFocusView;