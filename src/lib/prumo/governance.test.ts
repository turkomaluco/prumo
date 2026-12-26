import assert from "node:assert/strict";
import test from "node:test";
import {
  CANONICAL_DRIFT_STATES,
  CANONICAL_STRATEGY_STATES,
  FRONTEND_CHECK_ADVISORY_ONLY,
  deriveGovernanceViewState,
  deriveStrategyLifecycleView,
  hasAuthoritativePythonGate,
  normalizeDriftStabilityState,
  type GovernanceSummary,
} from "./governance.ts";

function makeValidSummary(overrides: Partial<GovernanceSummary> = {}): GovernanceSummary {
  return {
    authority: "python_only",
    safety_locks: {
      seed: 42,
      fail_closed: true,
      orders_enabled: false,
      entry_permitted: false,
      default_decision: "AGUARDAR",
      kill_switch_active: false,
      parameter_integrity_ok: true,
    },
    b3_cost_audit: {
      all_contract_specs_match_official_b3: true,
      wdo_audit_pending: true,
      broker_matrix: [
        {
          broker: "inter",
          symbol: "WIN",
          validated: true,
          fail_closed: false,
          orders_enabled_allowed: false,
          per_side_fee_brl: 0.3,
          round_turn_fee_brl: 0.6,
          min_round_turn_friction_1tick_each_side_brl: 2.6,
          breakeven_points_per_trade: 13.0,
          margin_per_contract_brl: 100.0,
        },
        {
          broker: "inter",
          symbol: "WDO",
          validated: false,
          fail_closed: true,
          orders_enabled_allowed: false,
          per_side_fee_brl: 1.15,
          round_turn_fee_brl: 2.3,
          min_round_turn_friction_1tick_each_side_brl: 12.3,
          breakeven_points_per_trade: 1.23,
          margin_per_contract_brl: 150.0,
        },
      ],
      orders_enabled: false,
      fail_closed: true,
    },
    data_quality: {
      manifests: {
        WIN: { clean_sessions_count: 173, blocked_sessions_count: 5, total_sessions: 178 },
        WDO: { clean_sessions_count: 175, blocked_sessions_count: 1, total_sessions: 176 },
      },
      orders_enabled: false,
    },
    research_ledger: {
      hypotheses_count: 8,
      trials_recorded_count: 32,
      cumulative_n_trials_win: 28,
      cumulative_n_trials_wdo: 4,
      approved_for_paper_count: 0,
      approved_for_live_count: 0,
    },
    drift_latch: {
      active: false,
      drift_clear: true,
      alerts: [],
      updated_at: null,
    },
    feed_guardians: {
      active_adapter: "none",
      watchdog: { healthy: false, reason: "no_heartbeat_received" },
    },
    microstructure: {
      engine_ready: true,
      window_ticks: 100,
      active_adapter: "none",
      live_l2_feed_active: false,
      default_signal: "AGUARDAR",
      entry_permitted: false,
      orders_enabled: false,
    },
    orders_enabled: false,
    entry_permitted: false,
    ...overrides,
  };
}

test("governança read-only falha fechado (AGUARDAR) quando motor Python está offline", () => {
  const view = deriveGovernanceViewState(null);
  assert.equal(view.decision, "AGUARDAR");
  assert.equal(view.entryPermitted, false);
  assert.equal(view.ordersEnabled, false);
  assert.equal(view.locksHealthy, false);
  assert.equal(view.wdoBlocked, true);
  assert.ok(view.blockers.some((b) => b.includes("fail-closed")));
});

test("governança read-only destaca WDO bloqueado e fricção mínima B3 mantendo AGUARDAR", () => {
  const view = deriveGovernanceViewState(makeValidSummary());
  assert.equal(view.decision, "AGUARDAR");
  assert.equal(view.entryPermitted, false);
  assert.equal(view.ordersEnabled, false);
  assert.equal(view.locksHealthy, true);
  assert.equal(view.wdoBlocked, true);
  assert.equal(view.driftAlertActive, false);
  assert.equal(view.winInterFrictionPts, 13.0);
  assert.equal(view.wdoInterFrictionPts, 1.23);
  assert.ok(view.blockers.some((b) => b.includes("WDO bloqueado")));
});

test("governança read-only sinaliza drift latch ativo e nunca libera entrada mesmo com payload adulterado", () => {
  const tampered = makeValidSummary({
    orders_enabled: true,
    entry_permitted: true,
    drift_latch: { active: true, drift_clear: false, alerts: ["CUSUM_EDGE_DECAY"], updated_at: "2026-12-11T10:00:00Z" },
    safety_locks: {
      seed: 99,
      fail_closed: false,
      orders_enabled: true,
      entry_permitted: true,
      default_decision: "OPERAR",
      kill_switch_active: true,
      parameter_integrity_ok: false,
    },
  });
  const view = deriveGovernanceViewState(tampered);
  assert.equal(view.decision, "BLOQUEADO");
  assert.equal(view.entryPermitted, false);
  assert.equal(view.ordersEnabled, false);
  assert.equal(view.locksHealthy, false);
  assert.equal(view.driftAlertActive, true);
  assert.ok(view.blockers.some((b) => b.includes("Edge decay ativo")));
  assert.ok(view.blockers.some((b) => b.includes("Seed divergente")));
  assert.ok(view.blockers.some((b) => b.includes("Kill switch ativo")));
});

test("governança read-only bloqueia quando cadeia SHA-256 do Trial Ledger está violada", () => {
  const brokenChain = makeValidSummary({
    safety_locks: {
      seed: 42,
      fail_closed: true,
      orders_enabled: false,
      entry_permitted: false,
      default_decision: "AGUARDAR",
      kill_switch_active: false,
      parameter_integrity_ok: true,
      ledger_chain_valid: false,
    },
    research_ledger: {
      hypotheses_count: 8,
      trials_recorded_count: 32,
      cumulative_n_trials_win: 28,
      cumulative_n_trials_wdo: 4,
      approved_for_paper_count: 0,
      approved_for_live_count: 0,
      chain_valid: false,
    },
  });
  const view = deriveGovernanceViewState(brokenChain);
  assert.equal(view.decision, "BLOQUEADO");
  assert.equal(view.entryPermitted, false);
  assert.equal(view.ordersEnabled, false);
  assert.equal(view.ledgerChainValid, false);
  assert.equal(view.locksHealthy, false);
  assert.ok(view.blockers.some((b) => b.includes("Cadeia SHA-256")));
});

test("barreira arquitetural: rota principal e PrumoFocusView nunca habilitam ordens reais", async () => {
  const { readFileSync } = await import("node:fs");
  const focusSrc = readFileSync(new URL("../../components/prumo/PrumoFocusView.tsx", import.meta.url), "utf8");
  const routeSrc = readFileSync(new URL("../../routes/index.tsx", import.meta.url), "utf8");
  assert.ok(focusSrc.includes("const isLiveExecution = false;"), "PrumoFocusView deve travar isLiveExecution=false");
  assert.ok(!focusSrc.includes('"ORDENS HABILITADAS"'), "UI nunca deve exibir ORDENS HABILITADAS");
  assert.ok(routeSrc.includes("ordersEnabled={false}"), "Rota principal deve passar ordersEnabled={false}");
  assert.ok(routeSrc.includes("st.drift_alert_active === true"), "Rota principal deve reagir ao drift_alert_active");
  const quantLabSrc = readFileSync(new URL("../../components/prumo/QuantLab.tsx", import.meta.url), "utf8");
  assert.ok(!quantLabSrc.includes('"GATE APROVADO"'), "QuantLab nunca deve sugerir aprovação de gate pela UI");
  assert.ok(quantLabSrc.includes("orders_enabled=false"), "QuantLab deve explicitar orders_enabled=false e autoridade Python");
  assert.ok(!quantLabSrc.includes("runBacktest"), "Manifesto v3.1: QuantLab não pode executar backtest paralelo no navegador");
  assert.ok(!quantLabSrc.includes("runWalkForwardValidation"), "Manifesto v3.1: QuantLab não pode executar Walk-Forward paralelo no navegador");
  assert.ok(!quantLabSrc.includes("trainAndEvaluatePatternModel"), "Manifesto v3.1: QuantLab não pode treinar ML paralelo no navegador");
  assert.ok(!quantLabSrc.includes("bootstrapMonteCarlo"), "Manifesto v3.1: QuantLab não pode executar Monte Carlo paralelo no navegador");
  assert.ok(!quantLabSrc.includes("validation.worker"), "Manifesto v3.1: QuantLab não pode instanciar worker quantitativo no navegador");
  const tickerSrc = readFileSync(new URL("../../components/prumo/NewsTicker.tsx", import.meta.url), "utf8");
  assert.ok(tickerSrc.includes("isSafeExternalUrl(item.url)"), "NewsTicker deve validar URL antes de renderizar href");
  const deskSrc = readFileSync(new URL("../../components/prumo/Desk.tsx", import.meta.url), "utf8");
  assert.ok(!deskSrc.includes("seed: 20261129"), "Desk nunca deve usar seed diferente de 42");
  assert.ok(!deskSrc.includes("monteCarlo("), "Manifesto v3.1: Desk não pode executar Monte Carlo paralelo no navegador");
  assert.ok(!deskSrc.includes("analyze("), "Manifesto v3.1: Desk não pode executar analyze() paralelo no navegador");
  assert.ok(!deskSrc.includes("scanConfluence("), "Manifesto v3.1: Desk não pode executar scanConfluence() paralelo no navegador");
  const workerSrc = readFileSync(new URL("./validation.worker.ts", import.meta.url), "utf8");
  assert.ok(!workerSrc.includes("runWalkForwardValidation"), "Manifesto v3.1: validation.worker.ts deve estar desativado");
});

test("barreira runtime v3.1: módulos quantitativos TS bloqueiam execução em ambiente navegador/Tauri", async () => {
  const { runBacktest, DEFAULT_STRATEGY_PARAMS } = await import("./backtest.ts");
  const { runWalkForwardValidation } = await import("./validation.ts");
  const { trainAndEvaluatePatternModel } = await import("./ml.ts");
  const { buildSampleB3Dataset } = await import("./data.ts");
  const ds = buildSampleB3Dataset("GUARD_TEST", 120);
  const g = globalThis as Record<string, unknown>;
  g.__TAURI__ = {};
  try {
    assert.throws(() => runBacktest(ds, { initialCapital: 10_000, riskPct: 1, params: DEFAULT_STRATEGY_PARAMS }), /BLOQUEADO pelo Manifesto v3\.1/);
    assert.throws(() => runWalkForwardValidation(ds, "trend_pullback", { folds: 2, permutations: 5 }), /BLOQUEADO pelo Manifesto v3\.1/);
    assert.throws(() => trainAndEvaluatePatternModel(ds.bars, 5, 0.7), /BLOQUEADO pelo Manifesto v3\.1/);
  } finally {
    delete g.__TAURI__;
  }
});

test("alinhamento Manifesto: MIN_DSR_PROBABILITY >= 0.95, seed=42 padrão e relatório consultivo explícito", async () => {
  const { MIN_DSR_PROBABILITY, runWalkForwardValidation } = await import("./validation.ts");
  const { buildSampleB3Dataset } = await import("./data.ts");
  const { DEFAULT_STRATEGY_PARAMS, runBacktest } = await import("./backtest.ts");
  const { trainAndEvaluatePatternModel } = await import("./ml.ts");
  const { formatMarkdownAuditReport } = await import("./report.ts");

  assert.ok(MIN_DSR_PROBABILITY >= 0.95, "DSR mínimo deve seguir Manifesto (>= 0.95)");
  const ds = buildSampleB3Dataset("TESTE_MANIFESTO", 340);
  const wf = runWalkForwardValidation(ds, "trend_pullback", { folds: 2, permutations: 5 });
  assert.equal(wf.seed, 42, "seed padrão do walk-forward deve ser 42");

  const iaEval = trainAndEvaluatePatternModel(ds.bars, 5, 0.7);
  const bt = runBacktest(ds, { initialCapital: 10_000, riskPct: 1, params: DEFAULT_STRATEGY_PARAMS });
  const md = formatMarkdownAuditReport({ backtest: bt, walkForward: wf, iaEval });
  assert.ok(!md.includes("APROVADO (ao menos um cabeçote)"), "Relatório consultivo não deve simular aprovação do gate Python");
  assert.ok(md.includes("orders_enabled=false"), "Relatório deve registrar orders_enabled=false");
  assert.ok(md.includes("evaluate_gate"), "Relatório deve atribuir autoridade exclusiva ao evaluate_gate Python");
});

test("alinhamento UI v3.1: 4 estados canônicos de drift e estágios de ciclo de vida somente-leitura", async () => {
  assert.deepEqual([...CANONICAL_DRIFT_STATES], ["NORMAL", "ALERTA", "DEGRADADO", "SUSPENSO"]);
  assert.ok(CANONICAL_STRATEGY_STATES.includes("IDEA"));
  assert.ok(CANONICAL_STRATEGY_STATES.includes("SUSPENDED"));
  assert.ok(CANONICAL_STRATEGY_STATES.includes("RETIRED"));

  for (const state of CANONICAL_DRIFT_STATES) {
    assert.equal(normalizeDriftStabilityState(state.toLowerCase(), false), state);
    const view = deriveGovernanceViewState(
      makeValidSummary({
        drift_latch: {
          active: state === "SUSPENSO",
          drift_clear: state !== "SUSPENSO",
          stability_state: state,
          alerts: state === "SUSPENSO" ? ["EDGE_DECAY"] : [],
          updated_at: "2026-12-18T09:00:00Z",
        },
      }),
    );
    assert.equal(view.driftStabilityState, state);
    assert.equal(view.entryPermitted, false);
    assert.equal(view.ordersEnabled, false);
    assert.equal(view.decision, state === "SUSPENSO" ? "BLOQUEADO" : "AGUARDAR");
  }

  assert.equal(normalizeDriftStabilityState(null, true), "SUSPENSO");
  assert.equal(normalizeDriftStabilityState("UNKNOWN", false), "NORMAL");

  const offlineLc = deriveStrategyLifecycleView(null);
  assert.equal(offlineLc.available, false);
  assert.equal(offlineLc.chainValid, false);
  assert.equal(offlineLc.ordersEnabled, false);

  const lcView = deriveStrategyLifecycleView({
    strategy_id: null,
    current_state: null,
    transitions: [
      { strategy_id: "HYP-WIN-ATRNORM-001-v1", from_state: null, to_state: "IDEA", created_at: "2026-12-16T10:00:00Z" },
      { strategy_id: "HYP-WIN-ATRNORM-001-v1", from_state: "IDEA", to_state: "SUSPENDED", created_at: "2026-12-16T11:00:00Z" },
      { strategy_id: "HYP-WIN-FLOW-001-v1", from_state: "RESEARCH", to_state: "RETIRED", created_at: "2026-12-16T12:00:00Z" },
    ],
    chain: { valid: true, count: 3 },
    orders_enabled: false,
  });
  assert.equal(lcView.available, true);
  assert.equal(lcView.chainValid, true);
  assert.equal(lcView.ordersEnabled, false);
  assert.equal(lcView.strategies.length, 2);
  assert.equal(lcView.strategies[0].state, "SUSPENDED");
  assert.equal(lcView.strategies[0].blocked, true);
  assert.equal(lcView.primaryState, "RETIRED");

  const { readFileSync } = await import("node:fs");
  const opsSrc = readFileSync(new URL("../../components/prumo/ProductionOpsPanel.tsx", import.meta.url), "utf8");
  const routeSrc = readFileSync(new URL("../../routes/index.tsx", import.meta.url), "utf8");
  assert.ok(opsSrc.includes("DRIFT: {govView.driftStabilityState}"), "ProductionOpsPanel deve exibir os 4 estados canônicos de drift");
  assert.ok(opsSrc.includes("getStrategyLifecycle"), "ProductionOpsPanel deve ler /api/v1/strategies/lifecycle");
  assert.ok(routeSrc.includes("getStrategyLifecycle"), "Rota principal deve ler /api/v1/strategies/lifecycle");
});

test("autoridade única Python: frontend é permanentemente consultivo e hasAuthoritativePythonGate exige travas íntegras", () => {
  assert.equal(FRONTEND_CHECK_ADVISORY_ONLY, true);
  assert.equal(hasAuthoritativePythonGate(null), false);
  assert.equal(
    hasAuthoritativePythonGate({
      decision_authority: "quantitative_gate_only",
      orders_enabled: false,
      fail_closed: true,
    }),
    true,
  );
  assert.equal(
    hasAuthoritativePythonGate({
      decision_authority: "quantitative_gate_only",
      orders_enabled: true,
      fail_closed: true,
    }),
    false,
  );
  assert.equal(
    hasAuthoritativePythonGate({
      decision_authority: "quantitative_gate_only",
      orders_enabled: false,
      fail_closed: false,
    }),
    false,
  );
  assert.equal(
    hasAuthoritativePythonGate({
      decision_authority: "frontend_advisory",
      orders_enabled: false,
      fail_closed: true,
    }),
    false,
  );
});
