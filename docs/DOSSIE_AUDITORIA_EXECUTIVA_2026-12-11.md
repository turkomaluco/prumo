# Dossiê Executivo de Auditoria & Supervisão — PRUMO QUANT (Sessão 2026-12-11)

- **Preparado para revisão do proprietário (janela 17:30 BRT)**
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (`35` commits atômicos publicados após o commit base, working tree limpa)
- **Branch principal (`main`):** preservada **100% intocada** em `e863f46`
- **Constituição técnica:** `MANIFESTO_PRUMO_QUANT.md` (5 seções oficiais, SHA-256 `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`)
- **Snapshot imutável original:** `config/original-parameters.json` (SHA-256 `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`)
- **Decisão operacional atual:** **`AGUARDAR`** (`approved = false`, `entry_permitted = false`, `orders_enabled = false`, `fail_closed = true`, `seed = 42`)

---

## 1. Resumo Executivo dos 38 Ciclos Concluídos

1. **Governança Constitucional & Segurança (Seções 1 e 5):**
   - `MANIFESTO_PRUMO_QUANT.md` registrado integralmente + regras permanentes em `AGENTS.md`.
   - `Safety Invariant Suite` ampliada para **11 suítes negativas obrigatórias** (`engine/tests/test_safety_invariant_suite.py`) exigindo `AGUARDAR` em 100% dos cenários hostis (injeção de IA, custos não validados, timestamps antigos, adulteração de risco, reutilização de sinal/idempotência, perda de conexão, clock skew, divergência de reconciliação simulada, crash/adulteração SHA-256, circuit breaker e teto `FEED_AGE_CEILING_MS`).
   - Fechamento de malha de segurança ponta-a-ponta no servidor (`server.py`): **Kill Switch**, **Drift Latch (Page-Hinkley/CUSUM + Paper Fidelity)**, **Circuit Breaker (`OrderStateMachine`)** e **Integridade de `original-parameters.json`** travam automaticamente `POST /api/v1/decision/evaluate` em `AGUARDAR` e bloqueiam `POST /api/v1/orders/submit`.
   - Travas ambientais (`PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`) congeladas em **todos os pontos de entrada**: supervisor Rust Tauri (`src-tauri/src/lib.rs`), CI (`.github/workflows/ci.yml`), `scripts/dev.ps1` e `scripts/cloud-run.sh`.
   - UI React/Tauri endurecida como **estritamente somente leitura** (`ProductionOpsPanel.tsx`, `PrumoFocusView.tsx`, `QuantLab.tsx`, `NewsTicker.tsx` com `href` sanitizado por `isSafeExternalUrl`, `Desk.tsx`, `src/routes/index.tsx`, `src/lib/prumo/governance.ts`, `validation.ts` com `MIN_DSR_PROBABILITY=0.95` e `seed=42`, `report.ts` consultivo explícito) — zero caminhos de aprovação ou bypass.

2. **Bugs Críticos Reais Encontrados e Corrigidos:**
   - Rotas HTTP ausentes/quebradas no `server.py` e risco de execução indevida de `evaluate_gate` em rotas desconhecidas (corrigido com 404 explícito e limite 413).
   - Matriz `returns_matrix` transposta (`M × T` em vez de `T × M`) em `scripts/validate_win_csv.py`.
   - Vazamento temporal (*look-ahead*) no cálculo de `surprise_zscore` em `macro_bcb.py` (`reference_date != ?` corrigido para `reference_date < ?`).
   - 4 bugs reais em `forward_journal.py`: comparação lexicográfica incorreta `BRT vs UTC`, omissão de `stop_gap`/slippage, vazamento overnight em reações 60m e backup SQLite sem atomicidade/`SHA-256`.
   - `PRAGMA foreign_keys=ON` ausente em `storage.py` (permitia inserção SQL direta de trials órfãos).
   - Downgrade `HTTPS → HTTP` e credenciais em URLs de redirecionamento bloqueados em `news.py`, `intelligence_calendar.py` e `macro_bcb.py`.
   - Teto `FEED_AGE_CEILING_MS` (`5.000 ms`) efetivamente imposto em `controls.py` (`set_policy` e `effective_limits`).
   - Omissão de `config/broker-cost-profiles.json` no empacotamento PyInstaller (`scripts/build-sidecar.ps1`) e inclusão acidental de `duckdb`/`pyarrow`/`numpy` no sidecar (reduzido para **`11,27 MB`**).
   - Validação estrita `YYYY-MM-DD` (anti *path traversal*) e consulta DuckDB parametrizada em `l2_store.py`, escrita atômica (`*.tmp` + `fsync` + `os.replace`) em `scripts/merge_audit_win_5min_seed42.py`, e CLI turnkey Dia 1 para `ProfitDLL` (`scripts/run_l2_replay_audit_seed42.py`).

3. **Infraestrutura Quantitativa, Dados & Hardware 8 GB RAM (Seções 2, 3 e 4):**
   - **Calendário Oficial B3 (`b3_calendar.py`):** feriados fixos/móveis B3, vencimentos exatos `WIN` (`G/J/M/Q/V/Z`) e `WDO` (1º dia útil `F–Z`), códigos ativos (`WINZ26`, `WDOF27`) e horários `09:00–18:25` / `09:00–18:30`.
   - **Auditoria Tarifária B3 (`broker_costs.py`, `scripts/audit_broker_note.py`):** fricção mínima round-turn validada para `WIN` Inter (`13,0 pts` = `R$ 2,60`) e `WDO` bloqueado (`costs_validated=false`, `1,23 pts` = `R$ 12,30`), com reconciliador de notas SINACOR com atestado `SHA-256`.
   - **Parquet Particionado ZSTD / DuckDB (1 GB RAM):** `market_store.py` (OHLCV: 173 pregões limpos / 5 bloqueados WIN; 175 limpos / 1 bloqueado WDO) e `l2_store.py` (captura imutável L2/Tick acoplável a `ProfitDLLCallbackRegistry` com gate de qualidade contra book cruzado/lacunas/regressão).
   - **Pipeline Eliminatório de 5 Estágios completo:** horizontes brutos `1/5/15/60m`, penalidade explícita de latência, zeragem compulsória B3 (`18:10`/`18:15`), daily stop, `DSR` cumulativo com cadeia `SHA-256` (`verify_ledger_chain()`), `MinTRL` dominante, `CPCV`, `PBO`, `evaluate_profit_concentration()`, `evaluate_parametric_stability()`, 4 dimensões de regime B3, confronto teórico × simulado (`evaluate_paper_vs_theoretical`), Page-Hinkley/CUSUM, motor causal L2 (`microstructure.py`) e harness de replay determinístico (`replay_runner.py`).
   - **Benchmark empírico de hardware local (`data/hardware_benchmark_8gb_seed42.json`):** `196.651` barras Parquet em `6,51 s`, `25.000` eventos L2/tick em `4,26 s` (`5.869 ev/s`), Estágio 2 `120×6` em `0,072 s`, pico de memória Python **`107,44 MB`** (< 1,4% de 8 GB RAM).

---

## 2. Veredito Científico Honesto (Zero *P-Hacking*, `seed = 42`)

Após **4 campanhas pré-registradas** + **mapa empírico completo de fricção sobre `196.651` barras limpas**:
- **Total acumulado no Trial Ledger:** **`42` trials no `WIN`** e **`8` controles fail-closed no `WDO`**.
- **Estratégias aprovadas para Paper:** **`0`**.
- **Estratégias aprovadas para Live:** **`0`**.
- **Conclusão científica (Critério Formal de Desistência — Seção 5):** barras OHLCV agregadas de `1m/5m/15m` sem livro de ofertas (L2) e sem fluxo agressor/passivo real não sustentaram vantagem líquida OOS após fricção real B3 (`13,0 pts`/trade no `WIN`). A linha puramente OHLCV está formalmente encerrada em **`AGUARDAR`**.

---

## 3. Evidências Técnicas Finais Verificadas

- **Testes Python (`pytest -q engine/tests`):** **`161 / 161` aprovados** (`23,61 s`) + `compileall` OK.
- **Testes TypeScript (`npm run test:quant`):** **`50 / 50` aprovados** (`20,76 s`) + `tsc --noEmit` (0 erros).
- **Total de testes automatizados:** **`211 / 211` aprovados**.
- **Build Frontend Vite (`npm run build`):** aprovado (`11,39 s`).
- **Compilação Rust Tauri (`cargo check --all-targets`):** aprovada (`0` erros, `0` warnings, `5,37 s`).
- **Sidecar Windows compilado (`src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe`):** `11,27 MB` (`11.820.608` bytes, SHA-256 `b9d9e48384559911cebb351a16b5d53350b241847491eb5fbe2832c9bf41b8b7`), aprovado no **smoke test 11/11 rotas do Manifesto** (`scripts/smoke_test_sidecar_manifesto.py`), `0` processos órfãos.
- **Varredura estática de travas:** `0` ocorrências de `orders_enabled=True` ou `entry_permitted=True` em `engine/prumo_engine/*.py`.
- **Backups preservados:** `scratch/backup_pre_evolution_20261211/`, `scratch/backup_manifesto_20261211/`, `scratch/backup_sidecar_20261211/`.

---

## 4. Checklist de Decisões & Aprovações para o Proprietário (17:30)

1. **[ ] Revisão do diff `main..dev/quant-autonomo-v081`:** aprovar (ou solicitar ajustes antes de) eventual merge para `main`.
2. **[ ] Auditoria tarifária real do `WDO`:** rodar `.\engine\.venv\Scripts\python.exe scripts\audit_broker_note.py --symbol WDO ...` com os valores de uma nota SINACOR real da corretora antes de autorizar mudança de `validated: false` para `true`.
3. **[ ] Próxima fronteira científica (dados reais):** decidir contratação/configuração de `ProfitDLL` (somente leitura para alimentar `l2_store.py` + `microstructure.py`) e/ou importação de séries históricas reais de ativos globais (`S&P500`/`EWZ`/`DXY`/`DI1`) em `data/`.
4. **[ ] Homologação desktop contínua:** rodar `.\scripts\validate-resilience.ps1 -Hours 24 -AppPath <exe>` na janela operacional desejada (sempre com `orders_enabled = false`).
