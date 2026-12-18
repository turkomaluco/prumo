import { useCallback, useEffect, useState } from "react";
import { Activity, DatabaseBackup, Gauge, RefreshCw, ShieldAlert, ShieldCheck } from "lucide-react";
import {
  createDatabaseBackup,
  engineRequest,
  getConditionalReactions,
  getFeedStatus,
  getGovernanceSummary,
  getLatencyTelemetry,
  getOrderLifecycleStatus,
  getStrategyLifecycle,
  runHotpathBenchmark,
  runValidationSuite,
} from "@/lib/engine/client";
import {
  deriveGovernanceViewState,
  deriveStrategyLifecycleView,
  type GovernanceSummary,
  type StrategyLifecycleSummary,
} from "@/lib/prumo/governance";

type LatencyStage = {
  count: number;
  mean_us: number;
  p50_us: number;
  p95_us: number;
  p99_us: number;
  max_us: number;
};

type OrderStatus = {
  breaker_tripped: boolean;
  breaker_reasons: string[];
  total_orders: number;
  active_orders: number;
  total_fills: number;
  order_to_trade_ratio: number;
  net_positions: Record<string, number>;
  realized_pnl_brl: number;
  orders_enabled: boolean;
};

type JournalItem = {
  decision_id: string;
  created_at: string;
  symbol: string;
  side: string;
  strategy_id: string;
  decision: string;
  status: string;
  realized_net_pnl: number | null;
  outcome: string | null;
};

type ReactionSummary = {
  instrument: string;
  horizons: Record<string, { count: number; mean_bps: number | null; median_bps: number | null; mean_abs_bps: number | null }>;
  continuation_5m_to_15m: { sample_size: number; continuation_rate: number | null; reversal_rate: number | null };
  continuation_5m_to_60m: { sample_size: number; continuation_rate: number | null; reversal_rate: number | null };
};

type ValidationResult = {
  approved: boolean;
  blockers: string[];
  psr: { psr: number; sharpe: number };
  dsr: { dsr: number; expected_max_sr: number };
  min_trl: { min_trl: number | null; observed_n: number; sufficient: boolean };
  cpcv: { n_paths: number; mean_oos_sharpe: number; positive_path_rate: number };
};

type Props = {
  oosReturns: number[];
  nTrials?: number;
};

/**
 * Painel de Operação, Telemetria e Governança do Motor Python (v0.6.0).
 * Exibe latência em microssegundos, estado dos circuit breakers, validação CPCV/DSR/MinTRL,
 * reações condicionais 5/15/60 min (WIN/WDO), diário de forward-test e backup atômico.
 */
export function ProductionOpsPanel({ oosReturns, nTrials = 4 }: Props) {
  const [offline, setOffline] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [orderStatus, setOrderStatus] = useState<OrderStatus | null>(null);
  const [stages, setStages] = useState<Record<string, LatencyStage>>({});
  const [feedAdapter, setFeedAdapter] = useState<string>("none");
  const [journal, setJournal] = useState<JournalItem[]>([]);
  const [reactions, setReactions] = useState<ReactionSummary | null>(null);
  const [reactionInst, setReactionInst] = useState<"WIN" | "WDO">("WIN");
  const [serverVal, setServerVal] = useState<ValidationResult | null>(null);
  const [governance, setGovernance] = useState<GovernanceSummary | null>(null);
  const [lifecycle, setLifecycle] = useState<StrategyLifecycleSummary | null>(null);

  const refreshAll = useCallback(async () => {
    setBusy(true);
    try {
      const [ord, lat, feed, jr, reac, gov, lc] = await Promise.all([
        getOrderLifecycleStatus() as Promise<OrderStatus>,
        getLatencyTelemetry() as Promise<{ stages?: Record<string, LatencyStage> }>,
        getFeedStatus() as Promise<{ active_adapter?: string }>,
        engineRequest<{ items: JournalItem[] }>("/api/v1/journal/decisions?limit=8"),
        getConditionalReactions(reactionInst) as Promise<ReactionSummary>,
        (getGovernanceSummary() as Promise<GovernanceSummary>).catch(() => null),
        (getStrategyLifecycle() as Promise<StrategyLifecycleSummary>).catch(() => null),
      ]);
      setOrderStatus(ord);
      setStages(lat.stages ?? {});
      setFeedAdapter(feed.active_adapter ?? "none");
      setJournal(jr.items ?? []);
      setReactions(reac);
      setGovernance(gov);
      setLifecycle(lc);
      setOffline(false);
    } catch {
      setGovernance(null);
      setLifecycle(null);
      setOffline(true);
    } finally {
      setBusy(false);
    }
  }, [reactionInst]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  const handleBenchmark = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const res = (await runHotpathBenchmark(500)) as { stages?: Record<string, LatencyStage> };
      setStages((prev) => ({ ...prev, ...(res.stages ?? {}) }));
      const total = res.stages?.hotpath_total;
      if (total) {
        setMessage(`Benchmark 500x concluído: média ${total.mean_us} µs | p95 ${total.p95_us} µs | p99 ${total.p99_us} µs`);
      }
      setOffline(false);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Falha ao executar benchmark");
    } finally {
      setBusy(false);
    }
  };

  const handleServerValidation = async () => {
    if (oosReturns.length < 3) {
      setMessage("São necessárias pelo menos 3 operações OOS para avaliar CPCV/DSR/MinTRL no motor.");
      return;
    }
    setBusy(true);
    setMessage(null);
    try {
      const res = (await runValidationSuite({ returns: oosReturns, n_trials: nTrials })) as ValidationResult;
      setServerVal(res);
      setOffline(false);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Falha na validação estatística do motor");
    } finally {
      setBusy(false);
    }
  };

  const handleBackup = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const res = (await createDatabaseBackup()) as { path: string; size_bytes: number };
      setMessage(`Backup SQLite criado (${Math.round(res.size_bytes / 1024)} KB): ${res.path}`);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Falha ao criar backup");
    } finally {
      setBusy(false);
    }
  };

  const govView = deriveGovernanceViewState(governance);
  const lifecycleView = deriveStrategyLifecycleView(lifecycle);
  const winManifest = governance?.data_quality?.manifests?.WIN;
  const wdoManifest = governance?.data_quality?.manifests?.WDO;
  const driftBadgeTone =
    govView.driftStabilityState === "NORMAL"
      ? "bg-pine text-bg"
      : govView.driftStabilityState === "ALERTA"
        ? "bg-ink text-bg"
        : "bg-oxide text-bg";

  return (
    <section aria-label="Governança, Telemetria e Operação do Motor" className="space-y-4 rounded-2xl bg-surface p-4 ring-1 ring-line">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="font-display text-lg text-ink">Governança, Telemetria &amp; Forward-Test (Motor Python)</h3>
          <p className="text-xs text-muted">
            Estado em tempo real de circuit breakers, latência em microssegundos, validação CPCV/DSR e reações 5/15/60 min.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void refreshAll()}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-full bg-bg px-3 text-xs text-ink ring-1 ring-line hover:bg-ink/5"
          >
            <RefreshCw className={`size-3.5 ${busy ? "animate-spin" : ""}`} />
            Atualizar
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleBenchmark()}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-full bg-bg px-3 text-xs text-ink ring-1 ring-line hover:bg-ink/5"
          >
            <Gauge className="size-3.5" />
            Benchmark 500x
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleServerValidation()}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-full bg-ink px-3 text-xs text-bg"
          >
            <Activity className="size-3.5" />
            Validar CPCV/DSR
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleBackup()}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-full bg-bg px-3 text-xs text-ink ring-1 ring-line hover:bg-ink/5"
          >
            <DatabaseBackup className="size-3.5" />
            Backup SQLite
          </button>
        </div>
      </div>

      {offline && (
        <p className="rounded-lg bg-oxide/10 px-3 py-2 text-xs text-oxide">
          Motor Python local offline no momento — inicie o serviço (`.\scripts\dev.ps1`) para visualizar telemetria e diário ao vivo.
        </p>
      )}

      {message && <p className="rounded-lg bg-bg px-3 py-2 text-xs text-ink ring-1 ring-line">{message}</p>}

      <div className="grid gap-3 md:grid-cols-3">
        <div className="rounded-xl bg-bg p-3 ring-1 ring-line/70">
          <div className="flex items-center justify-between text-xs font-medium text-ink">
            <span>Circuit Breakers &amp; Execução</span>
            {orderStatus?.breaker_tripped ? (
              <span className="inline-flex items-center gap-1 rounded bg-oxide px-2 py-0.5 text-[10px] font-semibold text-bg">
                <ShieldAlert className="size-3" /> BLOQUEADO
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 rounded bg-pine px-2 py-0.5 text-[10px] font-semibold text-bg">
                <ShieldCheck className="size-3" /> FAIL-CLOSED OK
              </span>
            )}
          </div>
          <dl className="mt-2 grid grid-cols-2 gap-1.5 text-xs">
            <div>
              <dt className="text-[11px] text-muted">Ordens / Fills</dt>
              <dd className="font-medium text-ink tabular-nums">
                {orderStatus ? `${orderStatus.total_orders} / ${orderStatus.total_fills}` : "—"}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted">OTR / Feed</dt>
              <dd className="font-medium text-ink tabular-nums">
                {orderStatus ? `${orderStatus.order_to_trade_ratio}x` : "—"} · {feedAdapter}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted">Posição WIN / WDO</dt>
              <dd className="font-medium text-ink tabular-nums">
                {orderStatus ? `${orderStatus.net_positions.WIN ?? 0} / ${orderStatus.net_positions.WDO ?? 0}` : "0 / 0"}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted">Ordens Reais</dt>
              <dd className="font-medium text-oxide">DESABILITADAS</dd>
            </div>
          </dl>
          {orderStatus?.breaker_reasons && orderStatus.breaker_reasons.length > 0 && (
            <p className="mt-2 text-[11px] text-oxide">{orderStatus.breaker_reasons.join("; ")}</p>
          )}
        </div>

        <div className="rounded-xl bg-bg p-3 ring-1 ring-line/70">
          <div className="flex items-center justify-between text-xs font-medium text-ink">
            <span>Telemetria de Latência (µs)</span>
            <span className="text-[11px] text-muted">{Object.keys(stages).length} estágios</span>
          </div>
          {Object.keys(stages).length === 0 ? (
            <p className="mt-2 text-xs text-muted">Clique em &ldquo;Benchmark 500x&rdquo; para medir o caminho crítico.</p>
          ) : (
            <ul className="mt-2 space-y-1 text-xs tabular-nums">
              {Object.entries(stages).map(([name, st]) => (
                <li key={name} className="flex items-center justify-between">
                  <span className="truncate text-muted">{name}</span>
                  <span className="font-medium text-ink">
                    p50 {st.p50_us} · p95 {st.p95_us} µs
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="rounded-xl bg-bg p-3 ring-1 ring-line/70">
          <div className="flex items-center justify-between text-xs font-medium text-ink">
            <span>Reações 5 / 15 / 60 min</span>
            <div className="flex gap-1">
              {(["WIN", "WDO"] as const).map((sym) => (
                <button
                  key={sym}
                  type="button"
                  onClick={() => setReactionInst(sym)}
                  className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                    reactionInst === sym ? "bg-ink text-bg" : "bg-surface text-ink ring-1 ring-line"
                  }`}
                >
                  {sym}
                </button>
              ))}
            </div>
          </div>
          <dl className="mt-2 grid grid-cols-3 gap-1.5 text-xs tabular-nums">
            {(["5", "15", "60"] as const).map((h) => {
              const item = reactions?.horizons?.[h];
              return (
                <div key={h}>
                  <dt className="text-[11px] text-muted">{h} min (n={item?.count ?? 0})</dt>
                  <dd className="font-medium text-ink">{item?.mean_bps != null ? `${item.mean_bps} bps` : "—"}</dd>
                </div>
              );
            })}
          </dl>
          <p className="mt-2 text-[11px] text-muted">
            Continuação 5→15m:{" "}
            {reactions?.continuation_5m_to_15m?.continuation_rate != null
              ? `${(reactions.continuation_5m_to_15m.continuation_rate * 100).toFixed(0)}%`
              : "sem amostra"}
          </p>
        </div>
      </div>

      <div className="rounded-xl bg-bg p-3 ring-1 ring-line/70">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="font-medium text-ink">
            Governança do Manifesto (Somente Leitura — Autoridade Python)
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="rounded bg-ink px-2 py-0.5 text-[10px] font-semibold text-bg">
              DECISÃO: {govView.decision}
            </span>
            <span
              className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                govView.locksHealthy ? "bg-pine text-bg" : "bg-oxide text-bg"
              }`}
            >
              {govView.locksHealthy ? "TRAVAS SEED=42 OK" : "FAIL-CLOSED ATIVO"}
            </span>
            <span className={`rounded px-2 py-0.5 text-[10px] font-semibold ${driftBadgeTone}`}>
              DRIFT: {govView.driftStabilityState}
            </span>
            <span
              className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                govView.ledgerChainValid ? "bg-pine text-bg" : "bg-oxide text-bg"
              }`}
            >
              {govView.ledgerChainValid ? "SHA-256 LEDGER OK" : "LEDGER VIOLADO"}
            </span>
          </div>
        </div>
        <dl className="mt-2 grid grid-cols-2 gap-2 text-xs tabular-nums md:grid-cols-5">
          <div>
            <dt className="text-[11px] text-muted">Custos B3 (Inter 1-tick)</dt>
            <dd className="font-medium text-ink">
              WIN {govView.winInterFrictionPts != null ? `${govView.winInterFrictionPts} pts` : "—"} · WDO{" "}
              {govView.wdoBlocked ? "BLOQUEADO" : `${govView.wdoInterFrictionPts ?? "—"} pts`}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] text-muted">Parquet Limpo (WIN / WDO)</dt>
            <dd className="font-medium text-ink">
              {winManifest?.clean_sessions_count != null
                ? `${winManifest.clean_sessions_count}/${winManifest.total_sessions} (${winManifest.blocked_sessions_count ?? 0} blq)`
                : "—"}{" "}
              ·{" "}
              {wdoManifest?.clean_sessions_count != null
                ? `${wdoManifest.clean_sessions_count}/${wdoManifest.total_sessions}`
                : "—"}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] text-muted">Trial Ledger (WIN / WDO)</dt>
            <dd className="font-medium text-ink">
              {governance
                ? `${governance.research_ledger.cumulative_n_trials_win} / ${governance.research_ledger.cumulative_n_trials_wdo} trials (${governance.research_ledger.hypotheses_count} hip.)`
                : "—"}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] text-muted">Microestrutura L2</dt>
            <dd className="font-medium text-ink">
              {governance?.microstructure?.live_l2_feed_active
                ? `ATIVA (${governance.microstructure.active_adapter})`
                : "PRONTA · AGUARDANDO FEED"}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] text-muted">Ciclo de Vida (v3.1)</dt>
            <dd className="font-medium text-ink">
              {lifecycleView.available
                ? lifecycleView.strategies.length > 0
                  ? `${lifecycleView.primaryState ?? "RESEARCH"} (${lifecycleView.strategies.length} est. · ${
                      lifecycleView.chainValid ? "SHA-256 OK" : "CADEIA INVÁLIDA"
                    })`
                  : `SEM TRANSIÇÕES (${lifecycleView.chainValid ? "SHA-256 OK" : "OFFLINE"})`
                : "—"}
            </dd>
          </div>
        </dl>
        {lifecycleView.strategies.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1.5 text-[11px]">
            {lifecycleView.strategies.slice(0, 6).map((st) => (
              <span
                key={st.strategyId}
                className={`rounded px-2 py-0.5 font-medium ${
                  st.blocked ? "bg-oxide/15 text-oxide" : "bg-surface text-ink ring-1 ring-line"
                }`}
              >
                {st.strategyId}: {st.state}
              </span>
            ))}
          </div>
        )}
        {govView.blockers.length > 0 && (
          <p className="mt-2 text-[11px] text-muted">
            Guardas ativos: {govView.blockers.join(" · ")}
          </p>
        )}
      </div>

      {serverVal && (
        <div className="rounded-xl bg-bg p-3 ring-1 ring-line/70">
          <div className="flex items-center justify-between text-xs">
            <span className="font-medium text-ink">Validação Pesada (CPCV · DSR · MinTRL)</span>
            <span
              className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                serverVal.approved ? "bg-pine text-bg" : "bg-oxide text-bg"
              }`}
            >
              {serverVal.approved ? "APROVADA" : "BLOQUEADA"}
            </span>
          </div>
          <dl className="mt-2 grid grid-cols-2 gap-2 text-xs tabular-nums md:grid-cols-4">
            <div>
              <dt className="text-[11px] text-muted">PSR / DSR</dt>
              <dd className="font-medium text-ink">
                {(serverVal.psr.psr * 100).toFixed(1)}% / {(serverVal.dsr.dsr * 100).toFixed(1)}%
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted">MinTRL (Obs / Mín)</dt>
              <dd className="font-medium text-ink">
                {serverVal.min_trl.observed_n} / {serverVal.min_trl.min_trl ?? "∞"}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted">CPCV Caminhos +</dt>
              <dd className="font-medium text-ink">
                {(serverVal.cpcv.positive_path_rate * 100).toFixed(0)}% ({serverVal.cpcv.n_paths} caminhos)
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted">Sharpe OOS Médio</dt>
              <dd className="font-medium text-ink">{serverVal.cpcv.mean_oos_sharpe.toFixed(3)}</dd>
            </div>
          </dl>
          {serverVal.blockers.length > 0 && (
            <p className="mt-2 text-[11px] text-oxide">Bloqueios: {serverVal.blockers.join(" · ")}</p>
          )}
        </div>
      )}

      <div className="rounded-xl bg-bg p-3 ring-1 ring-line/70">
        <div className="flex items-center justify-between text-xs font-medium text-ink">
          <span>Diário de Forward-Test (últimos registros imutáveis)</span>
          <span className="text-[11px] text-muted">{journal.length} item(ns)</span>
        </div>
        {journal.length === 0 ? (
          <p className="mt-1.5 text-xs text-muted">Nenhuma decisão registrada ainda no diário de forward-test.</p>
        ) : (
          <ul className="mt-2 divide-y divide-line/60 text-xs">
            {journal.map((item) => (
              <li key={item.decision_id} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
                <span className="font-medium text-ink">
                  {item.symbol} · {item.side.toUpperCase()} · {item.strategy_id}
                </span>
                <span className="text-muted">
                  {item.decision} · {item.status}
                  {item.realized_net_pnl != null ? ` (R$ ${item.realized_net_pnl.toFixed(2)})` : ""}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
