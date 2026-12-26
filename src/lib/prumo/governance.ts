/**
 * Helpers somente leitura para exibição de governança do Manifesto PRUMO QUANT na interface Tauri.
 * A interface NUNCA aprova operações, NUNCA altera limites de risco e NUNCA contorna o motor Python.
 */

export const CANONICAL_DRIFT_STATES = ["NORMAL", "ALERTA", "DEGRADADO", "SUSPENSO"] as const;
export type DriftStabilityState = (typeof CANONICAL_DRIFT_STATES)[number];

export const CANONICAL_STRATEGY_STATES = [
  "IDEA",
  "RESEARCH",
  "REJECTED",
  "INCONCLUSIVE",
  "VALIDATING",
  "APPROVED_RESEARCH",
  "PAPER_TRADING",
  "MONITORING",
  "DEGRADED",
  "SUSPENDED",
  "RETIRED",
] as const;
export type StrategyLifecycleState = (typeof CANONICAL_STRATEGY_STATES)[number];

const DRIFT_STATE_SET = new Set<string>(CANONICAL_DRIFT_STATES);
const STRATEGY_STATE_SET = new Set<string>(CANONICAL_STRATEGY_STATES);
const BLOCKED_STRATEGY_STATE_SET = new Set<string>(["REJECTED", "INCONCLUSIVE", "DEGRADED", "SUSPENDED", "RETIRED"]);

export type StrategyLifecycleTransition = {
  transition_id?: number;
  strategy_id: string;
  from_state: string | null;
  to_state: string;
  reason?: string;
  actor?: string;
  created_at?: string;
};

export type StrategyLifecycleSummary = {
  strategy_id: string | null;
  current_state: string | null;
  transitions: StrategyLifecycleTransition[];
  chain?: { valid?: boolean; count?: number };
  orders_enabled: boolean;
};

export type StrategyLifecycleItemView = {
  readonly strategyId: string;
  readonly state: StrategyLifecycleState;
  readonly blocked: boolean;
  readonly updatedAt: string | null;
};

export type StrategyLifecycleViewState = {
  readonly available: boolean;
  readonly chainValid: boolean;
  readonly ordersEnabled: false;
  readonly primaryState: StrategyLifecycleState | null;
  readonly strategies: StrategyLifecycleItemView[];
  readonly totalTransitions: number;
};

export type GovernanceBrokerRow = {
  broker: string;
  symbol: "WIN" | "WDO" | string;
  validated: boolean;
  fail_closed: boolean;
  orders_enabled_allowed: boolean;
  per_side_fee_brl: number;
  round_turn_fee_brl: number;
  min_round_turn_friction_1tick_each_side_brl: number;
  breakeven_points_per_trade: number;
  margin_per_contract_brl: number;
};

export type GovernanceManifestEntry = {
  available?: boolean;
  dataset_sha256?: string;
  total_valid_bars?: number;
  total_sessions?: number;
  clean_sessions_count?: number;
  blocked_sessions_count?: number;
  parquet_partitions_count?: number;
  duckdb_memory_limit?: string;
};

export type GovernanceSummary = {
  authority: "python_only" | string;
  safety_locks: {
    seed: number;
    fail_closed: boolean;
    orders_enabled: boolean;
    entry_permitted: boolean;
    default_decision: string;
    kill_switch_active: boolean;
    parameter_integrity_ok: boolean;
    ledger_chain_valid?: boolean;
  };
  b3_cost_audit: {
    all_contract_specs_match_official_b3: boolean;
    wdo_audit_pending: boolean;
    broker_matrix: GovernanceBrokerRow[];
    orders_enabled: boolean;
    fail_closed: boolean;
  };
  data_quality: {
    manifests: Record<string, GovernanceManifestEntry>;
    orders_enabled: boolean;
  };
  research_ledger: {
    hypotheses_count: number;
    trials_recorded_count: number;
    cumulative_n_trials_win: number;
    cumulative_n_trials_wdo: number;
    approved_for_paper_count: number;
    approved_for_live_count: number;
    chain_valid?: boolean;
  };
  drift_latch: {
    active: boolean;
    drift_clear: boolean;
    stability_state?: DriftStabilityState | string | null;
    auto_suspend?: boolean;
    revalidation_required?: boolean;
    alerts: string[];
    updated_at: string | null;
  };
  feed_guardians: {
    active_adapter: string;
    watchdog: { healthy?: boolean; reason?: string };
  };
  microstructure: {
    engine_ready: boolean;
    window_ticks: number;
    active_adapter: string;
    live_l2_feed_active: boolean;
    default_signal: string;
    entry_permitted: boolean;
    orders_enabled: boolean;
  };
  orders_enabled: boolean;
  entry_permitted: boolean;
};

export type GovernanceViewState = {
  readonly decision: "AGUARDAR" | "BLOQUEADO";
  readonly entryPermitted: false;
  readonly ordersEnabled: false;
  readonly locksHealthy: boolean;
  readonly ledgerChainValid: boolean;
  readonly wdoBlocked: boolean;
  readonly driftAlertActive: boolean;
  readonly driftStabilityState: DriftStabilityState;
  readonly blockers: string[];
  readonly winInterFrictionPts: number | null;
  readonly wdoInterFrictionPts: number | null;
};

export function normalizeDriftStabilityState(
  rawState?: string | null,
  driftAlertActive?: boolean,
): DriftStabilityState {
  const upper = String(rawState ?? "").trim().toUpperCase();
  if (DRIFT_STATE_SET.has(upper)) {
    return upper as DriftStabilityState;
  }
  return driftAlertActive === true ? "SUSPENSO" : "NORMAL";
}

export function normalizeStrategyLifecycleState(rawState?: string | null): StrategyLifecycleState | null {
  const upper = String(rawState ?? "").trim().toUpperCase();
  return STRATEGY_STATE_SET.has(upper) ? (upper as StrategyLifecycleState) : null;
}

export function deriveStrategyLifecycleView(
  summary: StrategyLifecycleSummary | null | undefined,
): StrategyLifecycleViewState {
  if (!summary || typeof summary !== "object") {
    return {
      available: false,
      chainValid: false,
      ordersEnabled: false,
      primaryState: null,
      strategies: [],
      totalTransitions: 0,
    };
  }

  const transitions = Array.isArray(summary.transitions) ? summary.transitions : [];
  const latestByStrategy = new Map<string, StrategyLifecycleItemView>();

  for (const tr of transitions) {
    const sid = String(tr?.strategy_id ?? "").trim();
    const state = normalizeStrategyLifecycleState(tr?.to_state);
    if (!sid || !state) continue;
    latestByStrategy.set(sid, {
      strategyId: sid,
      state,
      blocked: BLOCKED_STRATEGY_STATE_SET.has(state),
      updatedAt: tr?.created_at ?? null,
    });
  }

  const directState = normalizeStrategyLifecycleState(summary.current_state);
  if (summary.strategy_id && directState && !latestByStrategy.has(summary.strategy_id)) {
    latestByStrategy.set(summary.strategy_id, {
      strategyId: summary.strategy_id,
      state: directState,
      blocked: BLOCKED_STRATEGY_STATE_SET.has(directState),
      updatedAt: null,
    });
  }

  const strategies = Array.from(latestByStrategy.values());
  const primaryState =
    directState ?? (strategies.length > 0 ? strategies[strategies.length - 1].state : null);

  return {
    available: true,
    chainValid: summary.chain?.valid !== false && summary.orders_enabled === false,
    ordersEnabled: false,
    primaryState,
    strategies,
    totalTransitions: transitions.length,
  };
}

/**
 * Converte o resumo autoritativo do Python em estado de exibição estritamente fail-closed.
 * Mesmo se o servidor estiver offline ou retornar campos corrompidos, a UI permanece em AGUARDAR
 * com entryPermitted=false e ordersEnabled=false.
 */
export function deriveGovernanceViewState(summary: GovernanceSummary | null | undefined): GovernanceViewState {
  const blockers: string[] = [];
  if (!summary || summary.authority !== "python_only") {
    blockers.push("Autoridade Python indisponível — modo fail-closed (AGUARDAR)");
    return {
      decision: "AGUARDAR",
      entryPermitted: false,
      ordersEnabled: false,
      locksHealthy: false,
      ledgerChainValid: false,
      wdoBlocked: true,
      driftAlertActive: false,
      driftStabilityState: "NORMAL",
      blockers,
      winInterFrictionPts: null,
      wdoInterFrictionPts: null,
    };
  }

  const locks = summary.safety_locks;
  const ledgerChainValid =
    locks.ledger_chain_valid !== false && summary.research_ledger?.chain_valid !== false;
  const locksHealthy =
    locks.seed === 42 &&
    locks.fail_closed === true &&
    locks.orders_enabled === false &&
    locks.entry_permitted === false &&
    locks.parameter_integrity_ok === true &&
    ledgerChainValid &&
    !locks.kill_switch_active;

  if (locks.seed !== 42) blockers.push(`Seed divergente de 42 (${locks.seed})`);
  if (!locks.fail_closed) blockers.push("fail_closed desativado no payload");
  if (locks.orders_enabled !== false || summary.orders_enabled !== false) {
    blockers.push("Violação de invariante: orders_enabled deve ser sempre false");
  }
  if (!locks.parameter_integrity_ok) blockers.push("Snapshot original-parameters.json inválido");
  if (!ledgerChainValid) blockers.push("Cadeia SHA-256 do Trial Ledger violada");
  if (locks.kill_switch_active) blockers.push("Kill switch ativo no motor Python");

  const wdoBlocked = summary.b3_cost_audit?.wdo_audit_pending !== false;
  if (wdoBlocked) blockers.push("WDO bloqueado: costs_validated=false (auditoria tarifária pendente)");

  const driftAlertActive = summary.drift_latch?.active === true || summary.drift_latch?.drift_clear === false;
  const driftStabilityState = normalizeDriftStabilityState(summary.drift_latch?.stability_state, driftAlertActive);
  if (driftAlertActive || driftStabilityState === "SUSPENSO") {
    blockers.push(`Edge decay ativo (${driftStabilityState} — Page-Hinkley / CUSUM latch)`);
  } else if (driftStabilityState === "ALERTA" || driftStabilityState === "DEGRADADO") {
    blockers.push(`Monitor de drift em estado ${driftStabilityState}`);
  }

  if (!summary.microstructure?.live_l2_feed_active) {
    blockers.push("Feed L2/Times&Trades ao vivo não conectado (microestrutura em espera)");
  }

  const matrix = summary.b3_cost_audit?.broker_matrix ?? [];
  const winInter = matrix.find((r) => r.broker === "inter" && r.symbol === "WIN");
  const wdoInter = matrix.find((r) => r.broker === "inter" && r.symbol === "WDO");

  const hardBlocked = !locksHealthy || driftAlertActive || driftStabilityState === "SUSPENSO";

  return {
    decision: hardBlocked ? "BLOQUEADO" : "AGUARDAR",
    entryPermitted: false,
    ordersEnabled: false,
    locksHealthy,
    ledgerChainValid,
    wdoBlocked,
    driftAlertActive,
    driftStabilityState,
    blockers,
    winInterFrictionPts: winInter ? winInter.breakeven_points_per_trade : null,
    wdoInterFrictionPts: wdoInter ? wdoInter.breakeven_points_per_trade : null,
  };
}

/**
 * Barreira de runtime v3.1 (Seções 3 e 13): impede categoricamente a execução de módulos
 * quantitativos legados TypeScript no navegador, WebView Tauri ou WebWorker.
 * Apenas testes unitários offline em Node.js (regressão de snapshot histórico) podem acessá-los.
 */
export function assertNotBrowserFrontend(operation: string): void {
  const g = globalThis as Record<string, unknown>;
  const inBrowserOrTauri =
    typeof g.window !== "undefined" ||
    typeof g.document !== "undefined" ||
    typeof g.__TAURI__ !== "undefined" ||
    typeof g.__TAURI_INTERNALS__ !== "undefined" ||
    typeof g.WorkerGlobalScope !== "undefined";
  if (inBrowserOrTauri) {
    throw new Error(
      `BLOQUEADO pelo Manifesto v3.1: cálculo quantitativo paralelo (${operation}) proibido no frontend Tauri/navegador; use exclusivamente o núcleo Python (engine/prumo_engine/).`,
    );
  }
}

/** Qualquer diagnóstico em src/lib/prumo/* é permanentemente consultivo (Manifesto v3.1, Regra 1). */
export const FRONTEND_CHECK_ADVISORY_ONLY = true as const;

export function hasAuthoritativePythonGate(engineDecision: {
  decision_authority?: string;
  orders_enabled?: boolean;
  fail_closed?: boolean;
} | null): boolean {
  return (
    engineDecision !== null &&
    engineDecision.decision_authority === "quantitative_gate_only" &&
    engineDecision.orders_enabled === false &&
    engineDecision.fail_closed === true
  );
}
