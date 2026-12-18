import { invoke } from "@tauri-apps/api/core";

export const ENGINE_BASE_URL = "http://127.0.0.1:18741";
const REQUEST_TIMEOUT_MS = 8_000;

export type EngineStatus = {
  service: "online";
  mode: "local-observer";
  market_feed: "not_configured" | string;
  ai: "not_configured" | string;
  order_execution: "disabled";
  decision: "AGUARDAR";
  risk_policy_approved?: boolean;
  kill_switch_active?: boolean;
  paper_state?: "ok" | "blocked";
  drift_alert_active?: boolean;
  drift_stability_state?: "NORMAL" | "ALERTA" | "DEGRADADO" | "SUSPENSO" | string;
};

export class EngineError extends Error {
  constructor(
    message: string,
    readonly status: number | null,
    readonly code: string | null,
  ) {
    super(message);
    this.name = "EngineError";
  }
}

async function readToken(): Promise<string> {
  return invoke<string>("get_engine_token");
}

async function once(path: string, init: RequestInit | undefined, token: string): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    return await fetch(`${ENGINE_BASE_URL}${path}`, {
      ...init,
      signal: controller.signal,
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}`, ...(init?.headers ?? {}) },
    });
  } catch (err) {
    const aborted = err instanceof DOMException && err.name === "AbortError";
    throw new EngineError(aborted ? "Prumo Engine não respondeu a tempo" : "Prumo Engine indisponível", null, aborted ? "timeout" : "unreachable");
  } finally {
    clearTimeout(timer);
  }
}

/** Chama o motor. Em 401 (token trocado após reinício do serviço) relê o token e tenta UMA vez. */
export async function engineRequest<T>(path: string, init?: RequestInit): Promise<T> {
  let response = await once(path, init, await readToken());
  if (response.status === 401) {
    await new Promise((resolve) => setTimeout(resolve, 500));
    response = await once(path, init, await readToken());
  }
  const body = (await response.json().catch(() => ({}))) as { error?: string; message?: string };
  if (!response.ok) {
    // Preserva o motivo devolvido pelo serviço (ex.: bloqueio de risco) em vez de um "HTTP 409" opaco.
    throw new EngineError(body.message ?? `Prumo Engine respondeu HTTP ${response.status}`, response.status, body.error ?? null);
  }
  return body as T;
}

export const getEngineStatus = () => engineRequest<EngineStatus>("/api/v1/system/status");
export const sendPaperTick = (tick: { symbol: string; price: number; timestamp: string }) =>
  engineRequest("/api/v1/simulation/tick", { method: "POST", body: JSON.stringify(tick) });
export const setEngineKillSwitch = (active: boolean) =>
  engineRequest<{ active: boolean }>("/api/v1/risk/kill-switch", { method: "POST", body: JSON.stringify({ active }) });
export const getCalendarEvents = (query = "") => engineRequest(`/api/v1/intelligence/calendar/events${query}`);
export const runUnifiedBacktest = (payload: Record<string, unknown>) =>
  engineRequest("/api/v1/backtest/run", { method: "POST", body: JSON.stringify(payload) });
export const runValidationSuite = (payload: Record<string, unknown>) =>
  engineRequest("/api/v1/validation/evaluate", { method: "POST", body: JSON.stringify(payload) });
export const recordForwardDecision = (payload: Record<string, unknown>) =>
  engineRequest("/api/v1/journal/decisions", { method: "POST", body: JSON.stringify(payload) });
export const resolveForwardDecision = (payload: Record<string, unknown>) =>
  engineRequest("/api/v1/journal/resolve", { method: "POST", body: JSON.stringify(payload) });
export const getConditionalReactions = (instrument: "WIN" | "WDO", category?: string) =>
  engineRequest(`/api/v1/intelligence/reactions?instrument=${instrument}${category ? `&category=${encodeURIComponent(category)}` : ""}`);
export const getMacroSurprises = (indicator?: string) =>
  engineRequest(`/api/v1/intelligence/macro/surprises${indicator ? `?indicator=${encodeURIComponent(indicator)}` : ""}`);
export const createDatabaseBackup = () =>
  engineRequest("/api/v1/system/backup", { method: "POST", body: "{}" });
export const getFeedStatus = () => engineRequest("/api/v1/feed/status");
export const getOrderLifecycleStatus = () => engineRequest("/api/v1/orders/status");
export const submitManagedOrder = (payload: Record<string, unknown>) =>
  engineRequest("/api/v1/orders/submit", { method: "POST", body: JSON.stringify(payload) });
export const transitionManagedOrder = (payload: Record<string, unknown>) =>
  engineRequest("/api/v1/orders/transition", { method: "POST", body: JSON.stringify(payload) });
export const reconcilePositions = (external_positions: Record<string, number>) =>
  engineRequest("/api/v1/orders/reconcile", { method: "POST", body: JSON.stringify({ external_positions }) });
export const evaluateExecutionDrift = (payload: Record<string, unknown>) =>
  engineRequest("/api/v1/monitoring/drift", { method: "POST", body: JSON.stringify(payload) });
export const getLatencyTelemetry = () => engineRequest("/api/v1/telemetry/latency");
export const runHotpathBenchmark = (iterations = 500) =>
  engineRequest("/api/v1/telemetry/benchmark", { method: "POST", body: JSON.stringify({ iterations }) });
export const autoResolveForwardJournal = (symbol: "WIN" | "WDO", bars: Record<string, unknown>[]) =>
  engineRequest("/api/v1/journal/auto-resolve", { method: "POST", body: JSON.stringify({ symbol, bars }) });
export const captureEventReactions = (payload: Record<string, unknown>) =>
  engineRequest("/api/v1/intelligence/reactions/capture", { method: "POST", body: JSON.stringify(payload) });
export const runBatchResearchCycle = (payload: Record<string, unknown>) =>
  engineRequest("/api/v1/research/cycle", { method: "POST", body: JSON.stringify(payload) });
export const getB3CostAudit = () => engineRequest("/api/v1/costs/audit");
export const getDataQualityStatus = () => engineRequest("/api/v1/data/quality");
export const getResearchHypotheses = (symbol?: "WIN" | "WDO") =>
  engineRequest(`/api/v1/research/hypotheses${symbol ? `?symbol=${symbol}` : ""}`);
export const getResearchLedger = (symbol?: "WIN" | "WDO", limit = 50) =>
  engineRequest(`/api/v1/research/ledger?limit=${limit}${symbol ? `&symbol=${symbol}` : ""}`);
export const getDriftStatus = () => engineRequest("/api/v1/monitoring/drift/status");
export const getMicrostructureStatus = () => engineRequest("/api/v1/microstructure/status");
export const getGovernanceSummary = () => engineRequest("/api/v1/governance/summary");
export const getStrategyLifecycle = (strategyId?: string) =>
  engineRequest(`/api/v1/strategies/lifecycle${strategyId ? `?strategy_id=${encodeURIComponent(strategyId)}` : ""}`);
export const verifyResearchLedger = () => engineRequest("/api/v1/research/ledger/verify");
export const getReproducibilityManifest = () => engineRequest("/api/v1/reproducibility");
export const getB3Contracts = (dateIso?: string) =>
  engineRequest(`/api/v1/calendar/b3-contracts${dateIso ? `?date=${encodeURIComponent(dateIso)}` : ""}`);
