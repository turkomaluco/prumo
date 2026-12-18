import { useCallback, useEffect, useState, type ComponentProps } from "react";
import { createFileRoute } from "@tanstack/react-router";
import {
  PrumoFocusView,
  type ActivePosition,
  type JournalEntry,
  type DriftStabilityState,
  type SessionState,
  type StrategyLifecycleState,
} from "@/components/prumo/PrumoFocusView";
import { ProCandleChart } from "@/components/prumo/ProCandleChart";
import {
  engineRequest,
  getEngineStatus,
  getOrderLifecycleStatus,
  getStrategyLifecycle,
  setEngineKillSwitch,
} from "@/lib/engine/client";
import {
  deriveStrategyLifecycleView,
  normalizeDriftStabilityState,
  type StrategyLifecycleSummary,
} from "@/lib/prumo/governance";

export const Route = createFileRoute("/")({
  component: Home,
});

type ChartBars = ComponentProps<typeof ProCandleChart>["bars"];

function parseEpochSeconds(rawTime: unknown): number | null {
  if (typeof rawTime === "number" && Number.isFinite(rawTime)) {
    return rawTime > 1e11 ? Math.floor(rawTime / 1000) : rawTime;
  }
  if (typeof rawTime === "string" && rawTime.trim()) {
    const parsed = Date.parse(rawTime.replace(" ", "T"));
    if (Number.isFinite(parsed)) {
      return Math.floor(parsed / 1000);
    }
  }
  return null;
}

function normalizeBars(raw: unknown): ChartBars {
  if (!Array.isArray(raw)) return [];
  const out: ChartBars = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const b = item as Record<string, unknown>;
    const t = parseEpochSeconds(b.t ?? b.timestamp);
    const o = Number(b.o ?? b.open ?? 0);
    const h = Number(b.h ?? b.high ?? 0);
    const l = Number(b.l ?? b.low ?? 0);
    const c = Number(b.c ?? b.close ?? 0);
    const v = Number(b.v ?? b.volume ?? 0);
    if (t === null || !Number.isFinite(c)) continue;
    out.push({ t, o, h, l, c, v });
  }
  return out;
}

function Home() {
  const [bars, setBars] = useState<ChartBars>([]);
  const [dailyPnlBrl, setDailyPnlBrl] = useState<number>(0);
  const [position, setPosition] = useState<ActivePosition | null>(null);
  const [journal, setJournal] = useState<JournalEntry[]>([]);
  const [sessionState, setSessionState] = useState<SessionState>("AGUARDAR");
  const [driftStabilityState, setDriftStabilityState] = useState<DriftStabilityState>("NORMAL");
  const [lifecycleStage, setLifecycleStage] = useState<StrategyLifecycleState | null>(null);
  const [specValidated, setSpecValidated] = useState<boolean>(false);

  const syncEngine = useCallback(async () => {
    try {
      const [statusRes, ordersRes, simRes, journalRes, costsRes, lifecycleRes] = await Promise.allSettled([
        getEngineStatus(),
        getOrderLifecycleStatus(),
        engineRequest<Record<string, unknown>>("/api/v1/simulation/status"),
        engineRequest<unknown>("/api/v1/journal/decisions?symbol=WIN&limit=20"),
        engineRequest<{ validated?: boolean }>("/api/v1/costs/resolve?symbol=WIN"),
        getStrategyLifecycle() as Promise<StrategyLifecycleSummary>,
      ]);

      if (lifecycleRes.status === "fulfilled" && lifecycleRes.value) {
        const lcView = deriveStrategyLifecycleView(lifecycleRes.value);
        setLifecycleStage(lcView.primaryState);
      } else {
        setLifecycleStage(null);
      }

      if (costsRes.status === "fulfilled" && costsRes.value) {
        setSpecValidated(costsRes.value.validated === true);
      } else {
        setSpecValidated(false);
      }

      if (statusRes.status === "fulfilled" && statusRes.value) {
        const st = statusRes.value as Record<string, unknown>;
        const origParams = st.original_parameters as { ok?: boolean } | undefined;
        const resolvedDrift = normalizeDriftStabilityState(
          st.drift_stability_state != null ? String(st.drift_stability_state) : null,
          st.drift_alert_active === true,
        );
        setDriftStabilityState(resolvedDrift);

        const blockedByEngine =
          st.kill_switch_active === true ||
          st.drift_alert_active === true ||
          resolvedDrift === "SUSPENSO" ||
          st.paper_state === "blocked" ||
          st.order_execution !== "disabled" ||
          (origParams !== undefined && origParams.ok === false);
        if (blockedByEngine) {
          setSessionState("BLOQUEADO");
        } else {
          setSessionState("AGUARDAR");
        }
      } else {
        setSessionState("AGUARDAR");
      }

      if (simRes.status === "fulfilled" && simRes.value) {
        const sim = simRes.value;
        if (Array.isArray(sim.bars) && sim.bars.length > 0) {
          setBars(normalizeBars(sim.bars));
        }
        const pnl =
          typeof sim.daily_pnl_brl === "number"
            ? sim.daily_pnl_brl
            : typeof sim.realized_pnl_brl === "number"
            ? sim.realized_pnl_brl
            : typeof sim.pnl === "number"
            ? sim.pnl
            : undefined;
        if (typeof pnl === "number") {
          setDailyPnlBrl(pnl);
        }
        if (sim.position && typeof sim.position === "object") {
          setPosition(sim.position as ActivePosition);
        }
      }

      if (ordersRes.status === "fulfilled" && ordersRes.value) {
        const ord = ordersRes.value as Record<string, unknown>;
        if (Array.isArray(ord.journal)) {
          setJournal(ord.journal as JournalEntry[]);
        }
      }

      if (journalRes.status === "fulfilled" && journalRes.value) {
        const jData = journalRes.value;
        const list = Array.isArray(jData)
          ? jData
          : jData && typeof jData === "object" && Array.isArray((jData as Record<string, unknown>).items)
          ? ((jData as Record<string, unknown>).items as unknown[])
          : jData && typeof jData === "object" && Array.isArray((jData as Record<string, unknown>).decisions)
          ? ((jData as Record<string, unknown>).decisions as unknown[])
          : [];
        if (list.length > 0) {
          setJournal(list as JournalEntry[]);
        }
      }
    } catch {
      // Mantém estado seguro e fail-closed caso o motor esteja desligado
      setSpecValidated(false);
      setSessionState("AGUARDAR");
    }
  }, []);

  useEffect(() => {
    let active = true;
    const run = async () => {
      if (!active) return;
      await syncEngine();
    };
    run();
    const timer = window.setInterval(run, 3000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [syncEngine]);

  const handleToggleSession = async (nextActive: boolean) => {
    try {
      await setEngineKillSwitch(!nextActive);
      // Nunca promove estado otimisticamente na UI: apenas a resposta autoritativa do Python define sessionState.
      if (!nextActive) {
        setSessionState("BLOQUEADO");
      }
      await syncEngine();
    } catch {
      // Fail-closed em caso de falha de comunicação com o motor Python
      setSessionState("AGUARDAR");
    }
  };

  return (
    <PrumoFocusView
      symbol="WIN"
      ordersEnabled={false}
      specValidated={specValidated}
      initialCapitalBrl={1000}
      dailyPnlBrl={dailyPnlBrl}
      dailyMaxLossBrl={75}
      sessionState={sessionState}
      driftStabilityState={driftStabilityState}
      lifecycleStage={lifecycleStage}
      position={position}
      journal={journal}
      onToggleSession={handleToggleSession}
      renderChart={() =>
        bars.length > 0 ? (
          <ProCandleChart bars={bars} symbol="WIN" />
        ) : (
          <div className="chart-clean-placeholder">
            <span>Aguardando candles de WIN • Manhã 15m (09:30–12:00) • Tarde 5m (13:00–16:15)</span>
          </div>
        )
      }
    />
  );
}