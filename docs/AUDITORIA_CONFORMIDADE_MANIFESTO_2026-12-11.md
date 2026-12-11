# Matriz de Conformidade & Prontidão para Auditoria Técnica Independente — PRUMO QUANT

- **Data:** 2026-12-11 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (branch `main` preservada intacta em `e863f46`)
- **Constituição técnica:** `MANIFESTO_PRUMO_QUANT.md` (5 seções oficiais, SHA-256 `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`)
- **Snapshot imutável de parâmetros originais:** `config/original-parameters.json` (SHA-256 `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`)
- **Estado operacional atual:** **`AGUARDAR`** (`approved = false`, `entry_permitted = false`, `orders_enabled = false`, `fail_closed = true`, `seed = 42`)

---

## 1. Matriz de Conformidade Item por Item (`MANIFESTO_PRUMO_QUANT.md`)

| Seção / Requisito do Manifesto | Status | Implementação Verificável | Evidência de Teste |
|---|---|---|---|
| **1. Autoridade quantitativa única em Python (`Prumo Quant Research Core`)** | **CONFORME** | `engine/prumo_engine/` concentra ingestão, custos, estatística, risco e `evaluate_gate`; UI React/Tauri (`ProductionOpsPanel.tsx`, `src/lib/prumo/governance.ts`) é estritamente somente leitura. | `test_stage4_5_server_integration.py` (POST/PUT rejeitados 404), `src/lib/prumo/governance.test.ts` |
| **1. Travas permanentes (`seed=42`, `fail_closed=true`, `orders_enabled=false`)** | **CONFORME** | Varredura estática: `0` ocorrências de `orders_enabled=True` ou `entry_permitted=True` em `engine/prumo_engine/*.py`; `.github/workflows/ci.yml` congela `PYTHONHASHSEED=42` e `PRUMO_SEED=42`. | `test_safety_invariant_suite.py`, `test_audit_evolution_hardening.py` |
| **1. Reprodutibilidade integral (`seed`, Git, versões, SHA-256)** | **CONFORME** | `research_ledger.py` (`build_reproducibility_manifest`) + `GET /api/v1/reproducibility` e `/api/v1/governance/summary` registrando `seed=42`, commit Git, versões Python/Engine/DuckDB e `SHA-256` do Manifesto e de todas as configurações B3. | `test_research_ledger_and_regimes.py`, `test_stage4_5_server_integration.py` |
| **1. Custo zero & adequação a 8 GB RAM / Celeron 6305** | **CONFORME** | `market_store.py` usa DuckDB com `memory_limit='1GB'`, `threads=2` e Parquet ZSTD particionado; `microstructure.py` e `replay_runner.py` usam memória $O(1)$. | `test_market_store_and_guardians.py`, `test_microstructure.py`, `test_replay_and_global_spread.py` |
| **1. Prioridade de auditoria tarifária (`WIN` e `WDO`)** | **CONFORME (WDO bloqueado até nota real)** | `broker_costs.py` (`audit_b3_cost_catalog`), `scripts/audit_b3_costs.py`, `data/b3_cost_audit_20261211_seed42.json`, endpoint `GET /api/v1/costs/audit`. `WIN` Inter validado (`13,0` pts breakeven 1-tick); `WDO` permanece `costs_validated=false` (`fail_closed=true`). | `test_broker_costs_journal.py`, `test_safety_invariant_suite.py` |
| **2. Especificações oficiais B3 (`WIN` e `WDO`) + Calendário de Feriados** | **CONFORME** | `b3_calendar.py` (feriados nacionais/móveis B3, vencimentos oficiais `WIN` `G/J/M/Q/V/Z` e `WDO` 1º dia útil `F-Z`, códigos vigentes e horários `09:00-18:25` / `09:00-18:30`, `GET /api/v1/calendar/b3-contracts`), `execution_model.py`, `broker_costs.py`. | `test_b3_calendar.py`, `test_etapa1_financial_truth.py`, `test_research_ledger_and_regimes.py` |
| **3. Pré-registro SHA-256 com hash encadeado e `Trial Ledger` imutável** | **CONFORME** | `research_ledger.py`: pré-registro SHA-256 encadeado (`prev_chain_hash` → `chain_hash`) em hipóteses e trials, auditoria `verify_ledger_chain()` (`GET /api/v1/research/ledger/verify`), triggers SQLite `BEFORE UPDATE`/`BEFORE DELETE` (`ABORT`) e `cumulative_trial_count`. | `test_research_ledger_and_regimes.py`, `test_stage4_5_server_integration.py` |
| **3. Sinais informativos causais (incl. spreads globais & L2) & Parquet particionado** | **CONFORME** | `market_store.py` (173 pregões limpos / 5 bloqueados WIN; 175 limpos / 1 bloqueado WDO), `l2_store.py` (captura imutável L2/Tick + gate de qualidade por pregão + Parquet ZSTD particionado), `informative_signals.py` (7 famílias causais: WIN×WDO, absorção, leilão abertura, fechamento, rolagem B3, spread global e momentum 60m) e `microstructure.py` (OBI/OFI/CVD/absorção L2). | `test_market_store_and_guardians.py`, `test_l2_store_pipeline.py`, `test_informative_signals.py`, `test_microstructure.py`, `test_replay_and_global_spread.py` |
| **4. Estágio 1 — Horizontes brutos (1/5/15/60m), custos reais, latência, zeragem B3 & stops intradiários** | **CONFORME** | `evaluate_raw_signal_horizons` (1/5/15/60m) + `execution_model.py` (`estimate_latency_penalty_points`, `force_intraday_flat` `18:10`/`18:15`, `daily_max_loss_brl`, `max_consecutive_losses_per_day`, estresse slippage 1x/2x/3x). | `test_market_store_and_guardians.py`, `test_etapa1_financial_truth.py`, `test_latency_and_paper_fidelity.py` |
| **4. Estágio 2 — DSR >= 0,95, MinTRL dominante + OOS >= 30, CPCV >= 0,60, PBO < 0,40, estabilidade paramétrica & concentração** | **CONFORME** | `validation.py`: `deflated_sharpe_ratio` (com `trial_sr_std` real e assimetria/curtose), `minimum_track_record_length`, `evaluate_cpcv` (purge/embargo), `probability_of_backtest_overfitting` (`T x M`), `evaluate_profit_concentration` e `evaluate_parametric_stability`. | `test_quant_v040.py`, `test_validation_dsr_scale.py`, `test_stage2_stability_and_concentration.py` |
| **4. Estágio 3 — OOS cronológico & quebra em 4 dimensões de regime** | **CONFORME** | `research_ledger.py` (`classify_bar_regimes`, `decompose_trades_by_regime`: volatilidade, tendência/range, janela intradiária, vencimento B3 `NEAR_EXPIRY`). | `test_research_ledger_and_regimes.py` |
| **4. Estágio 4 — Paper trading, Confronto Teórico×Simulado, Replay Fiel, Edge Decay e Guardiões ao vivo** | **CONFORME** | `drift_monitor.py` (`evaluate_paper_vs_theoretical` + Page-Hinkley/CUSUM + latch SQLite via `/api/v1/monitoring/paper-fidelity`); `replay_runner.py` (replay determinístico com todos os guardiões); `feed_adapter.py` (`FeedWatchdog`, `StaleDataDetector`, `ReconnectManager`, `ClockSyncGuard`); `simulation.py` (crash recovery atômico `SHA-256` + quarentena + `reconcile_positions`). | `test_sequential_edge_decay.py`, `test_latency_and_paper_fidelity.py`, `test_replay_and_global_spread.py`, `test_stage4_5_server_integration.py`, `test_safety_invariant_suite.py` |
| **4. Estágio 5 — Portão determinístico exclusivo `evaluate_gate` (`safety.py`)** | **CONFORME** | `evaluate_gate` exige aprovação cumulativa + `costs_validated_for_contract` + `drift_clear` + `data_integrity_ok` + ausência de `server_kill_switch` / `server_drift_detected`, forçando `AGUARDAR` e `entry_permitted=False` diante de qualquer falha. | `test_safety.py`, `test_safety_invariant_suite.py`, `test_stage4_5_server_integration.py` |
| **5. `Safety Invariant Suite` & Critério Formal de Desistência** | **CONFORME** | `engine/tests/test_safety_invariant_suite.py` com **11 suítes negativas obrigatórias** (100% `AGUARDAR`, incluindo circuit breaker ↔ `evaluate_gate`, idempotência `client_order_id` e teto `FEED_AGE_CEILING_MS` em `controls.py`). Critério Formal de Desistência aplicado honestamente à linha puramente OHLCV após **42 trials WIN + 8 WDO** com 0 aprovações. | `test_safety_invariant_suite.py` (11/11), relatórios JSON das 4 campanhas em `data/` |

---

## 2. Síntese Científica Acumulada (`seed = 42`, Zero *P-Hacking*)

| Campanha | Dados Utilizados | Famílias Avaliadas | Trials Cumulativos (`WIN` / `WDO`) | Aprovadas Paper | Aprovadas Live | Veredito |
|---|---|---|---:|---:|---:|---|
| Ciclo 3 (`campaign_20261211_ohlcv_seed42_report.json`) | OHLCV 1m→5m/15m (178/176 pregões) | ORB15, Tarde MeanRev, Manhã Pullback 15m, WDO ORB15 | `12` / `4` | `0` | `0` | **`AGUARDAR`** |
| Ciclo 5 (`campaign_20261211_informative_parquet_seed42_report.json`) | Parquet ZSTD limpo (173/175 pregões) | WIN×WDO Lead 1m & 5m, Absorção Volume 5m, Gap Abertura 5m | `28` / `4` | `0` | `0` | **`AGUARDAR`** |
| Ciclo 10 (`campaign_20261211_structural_b3_seed42_report.json`) | Parquet ZSTD limpo (173/175 pregões) | Rebalanceamento Fechamento 5m, Rolagem/Vencimento WIN & WDO 5m | `38` / `8` | `0` | `0` | **`AGUARDAR`** |
| Ciclo 23 (`stage1_signal_landscape_20261211_seed42.json`) | Parquet ZSTD limpo (`196.651` barras) | Diagnóstico de Estágio 1: autocorrelação `1/5/15/60m` e lead-lag `WDO->WIN` vs. fricção B3 | diagnóstico | `0` | `0` | **`AGUARDAR`** |
| Ciclo 24 (`campaign_20261211_win60m_momentum_seed42_report.json`) | Parquet ZSTD limpo (173 pregões WIN) | Momentum Intradiário 60m (`15m`, 4 variantes, `mom60m_atr1.4_r2.4`) | `42` / `8` | `0` | `0` | **`AGUARDAR`** |

---

## 3. Verificação Técnica Consolidada

- **Testes automatizados Python:** `159 / 159` aprovados (`pytest -q engine/tests`) + `compileall` OK.
- **Testes automatizados TypeScript:** `49 / 49` aprovados (`npm run test:quant`) + `tsc --noEmit` (0 erros).
- **Build de produção Frontend (Vite):** aprovado (`dist/` gerado sem erros).
- **Compilação Rust Tauri (`cargo check --all-targets`):** aprovada (`0` erros, `0` warnings).
- **Total de testes automatizados passando:** **`208 / 208`**.
- **Benchmark empírico de hardware 8 GB RAM (`data/hardware_benchmark_8gb_seed42.json`):** `196.651` barras Parquet em `6,51 s`, `25.000` eventos de microestrutura em `4,26 s` (`5.869 ev/s`), Estágio 2 `120×6` em `0,072 s`, pico de memória Python **`107,44 MB`** (< 1,4% de 8 GB RAM).
- **Sidecar Windows compilado e verificado (`src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe`):** `11,27 MB` (`11.820.608` bytes, SHA-256 `1ba104d98b7bb164711040ab9d5bf72de3d4203a1aecda93dfe9bdf30cc5d461`), aprovado no **smoke test de 11/11 rotas do Manifesto** (`scripts/smoke_test_sidecar_manifesto.py`, incluindo bloqueio circuit breaker ↔ `evaluate_gate`) com zero processos órfãos.
- **Script de resiliência (`scripts/validate-resilience.ps1`):** atualizado para verificar `/api/v1/governance/summary` e travas do Manifesto durante toda a janela 1h/24h/72h.

---

## 4. Ações Externas Pendentes (Dependem Exclusivamente do Proprietário)

1. **Auditoria tarifária real do `WDO`:** rodar `.\engine\.venv\Scripts\python.exe scripts\audit_broker_note.py --symbol WDO ...` com os valores reais de uma nota de corretagem SINACOR antes de alterar `validated: false` em `config/broker-cost-profiles.json` e `config/contract-specs.json`.
2. **Feed L2 / Times & Trades real (`ProfitDLL` somente leitura) ou séries globais (`S&P500/EWZ/DXY`):** configurar licença/DLL Nelogica no Windows para alimentar `engine/prumo_engine/microstructure.py` e `replay_runner.py` com dados reais de microestrutura.
3. **Homologação 24h/72h & revisão de merge:** executar `.\scripts\validate-resilience.ps1` com o executável desktop empacotado e realizar auditoria independente antes de qualquer merge de `dev/quant-autonomo-v081` para `main`.
