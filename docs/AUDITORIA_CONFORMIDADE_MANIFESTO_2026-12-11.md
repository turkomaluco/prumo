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
| **1. Custo zero & adequação a 8 GB RAM / Celeron 6305** | **CONFORME** | `market_store.py` usa DuckDB com `memory_limit='1GB'`, `threads=2` e Parquet ZSTD particionado; `microstructure.py` usa `deque(maxlen=window)` com memória $O(1)$. | `test_market_store_and_guardians.py`, `test_microstructure.py` |
| **1. Prioridade de auditoria tarifária (`WIN` e `WDO`)** | **CONFORME (WDO bloqueado até nota real)** | `broker_costs.py` (`audit_b3_cost_catalog`), `scripts/audit_b3_costs.py`, `data/b3_cost_audit_20261211_seed42.json`, endpoint `GET /api/v1/costs/audit`. `WIN` Inter validado (`13,0` pts breakeven 1-tick); `WDO` permanece `costs_validated=false` (`fail_closed=true`). | `test_broker_costs_journal.py`, `test_safety_invariant_suite.py` |
| **2. Especificações oficiais B3 (`WIN` e `WDO`)** | **CONFORME** | `WIN`: `R$ 0,20/pt`, tick `5 pts = R$ 1,00`, `09:00-18:25`, vencimento quarta mais próxima do dia 15 meses pares; `WDO`: `R$ 10,00/pt`, tick `0,5 pt = R$ 5,00`, `09:00-18:30`, 1º dia útil (`execution_model.py`, `broker_costs.py`, `research_ledger.py`). | `test_etapa1_financial_truth.py`, `test_research_ledger_and_regimes.py` |
| **3. Pré-registro SHA-256 obrigatório e `Trial Ledger` imutável** | **CONFORME** | `research_ledger.py`: pré-registro SHA-256 antes do teste, tabela SQLite `research_trial_ledger` append-only protegida por triggers `BEFORE UPDATE` / `BEFORE DELETE` (`ABORT`), `cumulative_trial_count`. | `test_research_ledger_and_regimes.py` |
| **3. Sinais informativos causais & Parquet particionado com qualidade por pregão** | **CONFORME** | `market_store.py` (173 pregões limpos / 5 bloqueados WIN; 175 limpos / 1 bloqueado WDO), `informative_signals.py` (5 famílias causais: WIN×WDO, absorção, leilão abertura, fechamento, rolagem B3) e `microstructure.py` (OBI/OFI/CVD/absorção L2). | `test_market_store_and_guardians.py`, `test_informative_signals.py`, `test_microstructure.py` |
| **4. Estágio 1 — Horizontes brutos (1/5/15/60m), custos reais, zeragem B3 & stops intradiários** | **CONFORME** | `evaluate_raw_signal_horizons` (1/5/15/60m) + `execution_model.py` (`force_intraday_flat` `18:10`/`18:15`, `daily_max_loss_brl`, `max_consecutive_losses_per_day`, estresse slippage 1x/2x/3x). | `test_market_store_and_guardians.py`, `test_etapa1_financial_truth.py` |
| **4. Estágio 2 — DSR >= 0,95, MinTRL dominante + OOS >= 30, CPCV >= 0,60, PBO < 0,40, estabilidade paramétrica & concentração** | **CONFORME** | `validation.py`: `deflated_sharpe_ratio` (com `trial_sr_std` real e assimetria/curtose), `minimum_track_record_length`, `evaluate_cpcv` (purge/embargo), `probability_of_backtest_overfitting` (`T x M`), `evaluate_profit_concentration` e `evaluate_parametric_stability`. | `test_quant_v040.py`, `test_validation_dsr_scale.py`, `test_stage2_stability_and_concentration.py` |
| **4. Estágio 3 — OOS cronológico & quebra em 4 dimensões de regime** | **CONFORME** | `research_ledger.py` (`classify_bar_regimes`, `decompose_trades_by_regime`: volatilidade, tendência/range, janela intradiária, vencimento B3 `NEAR_EXPIRY`). | `test_research_ledger_and_regimes.py` |
| **4. Estágio 4 — Paper trading, Edge Decay (Page-Hinkley/CUSUM) e Guardiões de Feed ao vivo** | **CONFORME** | `drift_monitor.py` + latch persistente SQLite no `server.py`; `feed_adapter.py` (`FeedWatchdog`, `StaleDataDetector`, `ReconnectManager`, `ClockSyncGuard`); `simulation.py` (crash recovery atômico com `fsync` + `os.replace` + `SHA-256` + quarentena + `reconcile_positions`). | `test_sequential_edge_decay.py`, `test_stage4_5_server_integration.py`, `test_safety_invariant_suite.py` |
| **4. Estágio 5 — Portão determinístico exclusivo `evaluate_gate` (`safety.py`)** | **CONFORME** | `evaluate_gate` exige aprovação cumulativa + `costs_validated_for_contract` + `drift_clear` + `data_integrity_ok` + ausência de `server_kill_switch` / `server_drift_detected`, forçando `AGUARDAR` e `entry_permitted=False` diante de qualquer falha. | `test_safety.py`, `test_safety_invariant_suite.py`, `test_stage4_5_server_integration.py` |
| **5. `Safety Invariant Suite` & Critério Formal de Desistência** | **CONFORME** | `engine/tests/test_safety_invariant_suite.py` com **9 suítes negativas obrigatórias** (100% `AGUARDAR`). Critério Formal de Desistência aplicado honestamente à linha puramente OHLCV após **38 trials WIN + 8 WDO** com 0 aprovações. | `test_safety_invariant_suite.py` (9/9), relatórios JSON das 3 campanhas em `data/` |

---

## 2. Síntese Científica Acumulada (`seed = 42`, Zero *P-Hacking*)

| Campanha | Dados Utilizados | Famílias Avaliadas | Trials Cumulativos (`WIN` / `WDO`) | Aprovadas Paper | Aprovadas Live | Veredito |
|---|---|---|---:|---:|---:|---|
| Ciclo 3 (`campaign_20261211_ohlcv_seed42_report.json`) | OHLCV 1m→5m/15m (178/176 pregões) | ORB15, Tarde MeanRev, Manhã Pullback 15m, WDO ORB15 | `12` / `4` | `0` | `0` | **`AGUARDAR`** |
| Ciclo 5 (`campaign_20261211_informative_parquet_seed42_report.json`) | Parquet ZSTD limpo (173/175 pregões) | WIN×WDO Lead 1m & 5m, Absorção Volume 5m, Gap Abertura 5m | `28` / `4` | `0` | `0` | **`AGUARDAR`** |
| Ciclo 10 (`campaign_20261211_structural_b3_seed42_report.json`) | Parquet ZSTD limpo (173/175 pregões) | Rebalanceamento Fechamento 5m, Rolagem/Vencimento WIN & WDO 5m | `38` / `8` | `0` | `0` | **`AGUARDAR`** |

---

## 3. Verificação Técnica Consolidada

- **Testes automatizados Python:** `141 / 141` aprovados (`pytest -q engine/tests`) + `compileall` OK.
- **Testes automatizados TypeScript:** `47 / 47` aprovados (`npm run test:quant`) + `tsc --noEmit` (0 erros).
- **Build de produção Frontend (Vite):** aprovado (`dist/` gerado sem erros).
- **Compilação Rust Tauri (`cargo check`):** aprovada (`0` erros, `0` warnings).
- **Total de testes automatizados passando:** **`188 / 188`**.
- **Empacotamento Sidecar (`scripts/build-sidecar.ps1` e `prumo-engine.spec`):** corrigidos para embutir `config/broker-cost-profiles.json`.
- **Script de resiliência (`scripts/validate-resilience.ps1`):** atualizado para verificar `/api/v1/governance/summary` e travas do Manifesto durante toda a janela 1h/24h/72h.

---

## 4. Ações Externas Pendentes (Dependem Exclusivamente do Proprietário)

1. **Auditoria tarifária real do `WDO`:** validar em notas de corretagem reais da corretora (emolumentos + taxa de registro B3 + corretagem) antes de alterar `validated: false` em `config/broker-cost-profiles.json` e `config/contract-specs.json`.
2. **Feed L2 / Times & Trades real (`ProfitDLL` somente leitura):** configurar licença/DLL Nelogica no Windows para alimentar `engine/prumo_engine/microstructure.py` com dados reais de microestrutura.
3. **Homologação final local & revisão de merge:** reconstruir o sidecar `.exe` (`.\scripts\build-sidecar.ps1`), executar `.\scripts\validate-resilience.ps1` e realizar revisão independente antes de qualquer merge de `dev/quant-autonomo-v081` para `main`.
