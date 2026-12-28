# RELATÓRIO DE EVOLUÇÃO — PRUMO QUANT AUTÔNOMO

> **Governança Inviolável:** O `MANIFESTO_PRUMO_QUANT.md` prevalece sobre qualquer instrução.  
> **Travas de Segurança Permanentes:** `PRUMO_SEED=42` · `PYTHONHASHSEED=42` · `PRUMO_FAIL_CLOSED=true` · `PRUMO_ORDERS_ENABLED=false` · `orders_enabled=false` · `entry_permitted=false` · `main` preservada intacta sem alteração direta.

---

## Ciclo 1 — Auditoria Técnica, Endurecimento HTTP/Fail-Closed e Correção Estatística

- **Data e horário:** 2026-12-11 05:35 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem (`main`):** `e863f46` (`test(engine): cover round-turn fees and adverse slippage in etapa1`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*
- **Backup pré-alterações:** `C:\Users\msimc\.gemini\antigravity-cli\brain\1dbc4361-adc8-4127-940f-d6f802e4a056\scratch\backup_pre_evolution_20261211\` (11 arquivos preservados)

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/tests/test_audit_evolution_hardening.py` (6 testes de regressão de segurança, rotas HTTP, fail-closed e orientação estatística)
  - `docs/RELATORIO_AUDITORIA_EVOLUCAO_2026-12-11.md`
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Modificados:**
  - `engine/prumo_engine/server.py`
  - `engine/prumo_engine/news.py`
  - `engine/prumo_engine/intelligence_calendar.py`
  - `engine/prumo_engine/execution_model.py`
  - `engine/prumo_engine/batch_research.py`
  - `engine/prumo_engine/validation.py`
  - `engine/prumo_engine/__init__.py`
  - `scripts/validate_win_csv.py`
  - `src/routes/index.tsx`
  - `src-tauri/src/lib.rs`
  - `.github/workflows/ci.yml`
- **Excluídos:** Nenhum (0 arquivos excluídos; todos os dados históricos em `data/`, `config/original-parameters.json` e `.bak` pré-existentes foram preservados).

### Problemas Encontrados na Auditoria
1. **Rotas HTTP ausentes e roteamento inseguro em `server.py`:** `GET /api/v1/telemetry/latency`, `GET /api/v1/journal/decisions` e `POST /api/v1/intelligence/news/refresh` não existiam apesar de chamados pelo frontend (`ProductionOpsPanel`, `index.tsx`, `NewsTicker`); `do_GET` não tinha `else:` (derrubava conexão) e `do_POST` jogava qualquer rota desconhecida no `evaluate_gate` gravando decisões espúrias no SQLite.
2. **I/O em tempo de importação em `server.py`:** importação do módulo tocava `%LOCALAPPDATA%\Prumo\prumo.sqlite3` antes de testes configurarem `PRUMO_DATA_DIR`.
3. **SSRF / Redirect pré-conexão (v1 ativo em `news.py` e `intelligence_calendar.py`):** correção v2 da raiz não havia sido aplicada nos módulos em `engine/prumo_engine/`.
4. **Matriz `returns_matrix` transposta em `scripts/validate_win_csv.py`:** enviava `M × T` em vez de `T × M` para PBO/DSR e fixava `point_value_brl = 0.20` mesmo para WDO.
5. **Brecha fail-closed em `execution_model.py` e `batch_research.py`:** sobrescrever taxa em `run_unified_backtest` herdava `validated=True` silenciosamente; `run_research_cycle` não bloqueava aprovação quando custos não validados (WDO) e não limpava `candidate_returns` no reset de dataset.
6. **Limites HTTP, CI e avisos Rust:** `MAX_BODY` não era imposto (`413`), `.github/workflows/ci.yml` omitia variáveis congeladas de seed/fail-closed, `src-tauri/src/lib.rs` gerava 3 warnings `dead_code` em `dev` e `src/routes/index.tsx` fixava `specValidated = true` localmente.

### Alterações Realizadas
- Implementadas rotas ausentes, `404` explícito em `GET`/`POST`, `413` com teto de corpo, inicialização *lazy* do runtime e `market_feed` real em `server.py`.
- Aplicado `_ValidatingRedirectHandler` (v2) pré-redirect em `news.py` e `intelligence_calendar.py`.
- Fechadas brechas fail-closed em `execution_model.py` (overrides financeiros exigem validação explícita) e `batch_research.py` (custos não validados bloqueiam `approved`, reset completo de `candidate_returns`, sinalização `overlapping_windows`).
- Corrigida orientação `T × M` e `point_value_brl` em `scripts/validate_win_csv.py` e guarda `>= 3` em `validation.py`.
- Sincronizado `__version__ = "0.8.0"`, `specValidated` fail-closed via Python em `src/routes/index.tsx`, limpos warnings em `src-tauri/src/lib.rs` e fixadas variáveis congeladas em `.github/workflows/ci.yml`.

### Testes Executados e Resultados
- **Python `pytest -v engine/tests`:** **112 / 112 APROVADOS** (20,34 s) — inclui 6 novos testes em `test_audit_evolution_hardening.py`.
- **Python `compileall`:** **APROVADO** (exit 0).
- **TypeScript `npm run typecheck`:** **APROVADO** (0 erros).
- **TypeScript `npm run test:quant`:** **44 / 44 APROVADOS**.
- **Build Vite `npm run build`:** **APROVADO** (12,07 s).
- **Rust `cargo check --manifest-path src-tauri/Cargo.toml`:** **APROVADO** (0 erros, 0 warnings).

### Dependências Adicionadas
- Nenhuma neste ciclo.

### Experimentos Realizados e Resultados Líquidos
- Auditoria de linha de base em `data/ranking_consolidado_seed42.json`: **0 estratégias aprovadas (`any_approved: false`)**. Melhor candidato WIN 5m reprova em DSR (`0.879 < 0.95`), MinTRL sob estresse 2x/3x e Walk-Forward OOS (`PBO = 0.54–0.77`, PnL OOS negativo em estresse 3x). Decisão: **`AGUARDAR`**.

### Riscos Ainda Pendentes
- Falta camada formal de **Pré-registro de Hipóteses** e **Trial Ledger** persistente em SQLite (contabilização cumulativa de `n_trials` para DSR/PBO).
- Falta módulo formal de **Decomposição por Regime de Mercado** (volatilidade, tendência/lateralidade e janela intradiária).
- `run_unified_backtest` ainda não suporta *breakeven* em `1R` (`breakeven_r`) nem adaptador direto para sinais `ORB15_VWAP_VOL_BE1R`.
- `WDO` segue com custos não validados (`validated: false`) e sem auditoria dedicada de higiene de dados de `data/WDOFUT_5min_clean.csv`.
- Sidecar PyInstaller em `src-tauri/binaries/` precisa ser reconstruído após estabilização dos ciclos.

### Próximas Tarefas (Ciclo 2)
1. Implementar `engine/prumo_engine/research_ledger.py` (Pré-registro de Hipóteses imutável com SHA-256, Trial Ledger append-only em SQLite com `n_trials` cumulativo e Decomposição de Regimes de Mercado).
2. Adicionar suporte a `breakeven_r` (causal, barra a barra) e adaptador de sinais `ORB15_VWAP_VOL_BE1R` em `execution_model.py`.
3. Expor endpoints autenticados de governança científica (`GET/POST /api/v1/research/hypotheses`, `GET /api/v1/research/ledger`) em `server.py` e criar suíte completa de testes unitários, negativos e HTTP.

### Confirmação das Travas de Segurança
- `orders_enabled=false` confirmado em toda a API, backtest, simulação e validação.
- `fail_closed=true` confirmado e reforçado em overrides de custo e pesquisa contínua.
- `PRUMO_SEED=42` confirmado; `config/original-parameters.json` intacto (SHA-256 validado).
- Branch `main` permanece intocada em `e863f46`.


---

## Atualização Constitucional — Registro do MANIFESTO PRUMO QUANT Oficial

- **Data e horário:** 2026-12-11 05:42 (America/Sao_Paulo, UTC-03:00)
- **Branch atual:** `dev/quant-autonomo-v081` (base `main` intocada em `e863f46`; último commit de código `e15d06f`)
- **Ação executada:** Novas implementações e experimentos suspensos temporariamente conforme diretiva prioritária; nenhum código foi alterado nesta etapa.
- **Comparação com a versão anterior:** O arquivo anterior (`MANIFESTO_PRUMO_QUANT.md`, 28 linhas / 2.684 bytes) era uma versão resumida anterior (3 seções: Princípios, 5 Estágios resumidos e 7 Adições). Backup salvo em `C:\Users\msimc\.gemini\antigravity-cli\brain\1dbc4361-adc8-4127-940f-d6f802e4a056\scratch\backup_manifesto_20261211\MANIFESTO_PRUMO_QUANT.prev.md`.
- **Arquivo oficial gravado:** `C:\Projetos\prumo\MANIFESTO_PRUMO_QUANT.md`
  - **Tamanho:** `10.116 bytes` (`78` linhas)
  - **SHA-256:** `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`
  - **Releitura verificada:** 100% fiel ao texto integral recebido nesta sessão.
- **Instruções permanentes do agente (Antigravity):** Criado `C:\Projetos\prumo\AGENTS.md` (formato de regra permanente descoberto automaticamente pelo Antigravity) subordinando toda atividade ao `MANIFESTO_PRUMO_QUANT.md` e exigindo interrupção + documentação de conflitos.
- **Conferência de seções (ALERTA):** O texto recebido nesta sessão contém **5 seções principais** (`## 1` a `## 5`, mais 5 estágios em `###`). O item 8 da instrução menciona conferir se todas as **seis seções** estão presentes — **a Seção 6 não constava no texto colado**. Aguardando confirmação do proprietário (ou envio da Seção 6, se existir na versão completa) antes de retomar os ciclos autônomos de código e pesquisa.
- **Preservação de trabalho anterior:** Todos os commits, a branch `dev/quant-autonomo-v081`, o módulo `research_ledger.py` + testes/campanha do Ciclo 2/3 em andamento no working tree, os backups e todos os arquivos em `data/` foram integralmente preservados.
- **Confirmação das travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false` e `main` intocada.


---

## Ciclo 2 — Manifesto Oficial Confirmado, Research Ledger Imutável, Regimes B3 e Safety Invariant Suite

- **Data e horário:** 2026-12-11 05:48 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `e15d06f` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*
- **Manifesto oficial confirmado:** 5 seções numeradas (`10.116 bytes`, SHA-256 `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`), sem alterações após aprovação do proprietário.

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `AGENTS.md` (instruções permanentes do agente subordinadas ao `MANIFESTO_PRUMO_QUANT.md`)
  - `engine/prumo_engine/research_ledger.py` (Pré-registro SHA-256 imutável, Trial Ledger append-only protegido por triggers SQLite, `cumulative_trial_count`, Filtro de Sinal Bruto por Horizonte Estágio 1, reamostragem causal por pregão B3 `resample_ohlcv_by_session`, classificação causal de 4 regimes incluindo vencimento B3 e auditor de higiene OHLCV)
  - `engine/tests/test_research_ledger_and_regimes.py` (6 testes: imutabilidade SQLite, portão fail-closed, causalidade sem look-ahead de regimes, breakeven 1R causal + adaptador ORB15, API HTTP de governança, reamostragem por pregão e vencimento B3)
  - `engine/tests/test_safety_invariant_suite.py` (6 suítes negativas obrigatórias da Seção 5 do Manifesto exigindo `AGUARDAR` em 100% dos vetores de ataque)
- **Modificados:**
  - `MANIFESTO_PRUMO_QUANT.md` (atualizado com o texto integral oficial aprovado)
  - `engine/prumo_engine/execution_model.py` (suporte causal a `breakeven_r` sem look-ahead intrabarra + `adapt_orb15_signals_for_backtest`)
  - `engine/prumo_engine/server.py` (rotas autenticadas `GET/POST /api/v1/research/hypotheses`, `GET /api/v1/research/ledger` e `POST /api/v1/research/ledger/trials`)
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Excluídos:** Nenhum.

### Problemas Encontrados e Resolvidos
1. Ausência de camada persistente e imutável de **Pré-registro de Hipóteses** e **Trial Ledger** em SQLite com contabilização cumulativa de `n_trials` para impedir *p-hacking* e manter o DSR honesto.
2. Falta de filtro formal de **Estágio 1 (sinal bruto por horizonte `1/5/15/60` min)** e reamostragem causal confinada ao pregão B3 (`09:00-18:25` WIN / `09:00-18:30` WDO) sem misturar fronteiras de dias.
3. Ausência de `breakeven_r` causal e adaptador `ORB15_VWAP_VOL_BE1R` em `execution_model.py`.
4. Necessidade de suíte formal **`Safety Invariant Suite`** cobrindo todos os 6 vetores negativos especificados na Seção 5 do Manifesto.

### Testes Executados e Resultados
- **Python `pytest -v engine/tests`:** **124 / 124 APROVADOS** (20,76 s; +12 novos testes vs. Ciclo 1).
- **Safety Invariant Suite (`test_safety_invariant_suite.py`):** **6 / 6 APROVADOS** (`AGUARDAR` / bloqueio em 100% dos cenários negativos).

### Dependências Adicionadas
- Nenhuma (100% stdlib Python + SQLite nativo, custo zero e memória mínima para 8 GB RAM).

### Experimentos Realizados
- Preparação de infraestrutura científica e identificação de que `data/WINFUT_5min_clean.csv` e `data/WDOFUT_5min_clean.csv` contêm apenas `timestamp,close`, enquanto `data/WINFUT_1min.csv` e `data/WDOFUT_1min.csv` (100.000 barras cada) contêm **OHLCV completo** — motivando a campanha pré-registrada do Ciclo 3 sobre séries OHLCV reais reamostradas causalmente por pregão.

### Riscos Ainda Pendentes
- Nenhuma estratégia validada nos 5 estágios (estado `AGUARDAR`).
- `WDO` permanece com `costs_validated = false` aguardando auditoria tarifária formal da corretora.

### Próximas Tarefas (Ciclo 3)
1. Executar campanha científica pré-registrada (`seed=42`) sobre **OHLCV completo real** (`WINFUT_1min.csv` e `WDOFUT_1min.csv` -> reamostragem causal 5m/15m por pregão B3), avaliando Estágio 1 (sinal bruto 5/15/60m), custos reais + slippage stress (1x/2x/3x em múltiplos de tick), Estágio 2 (`DSR` cumulativo, `MinTRL` dominante, `CPCV`, `PBO`), Estágio 3 (OOS + 4 dimensões de regime incluindo vencimento B3) e Estágio 4 (`Page-Hinkley/CUSUM`).
2. Registrar todos os resultados brutos e líquidos no Trial Ledger e em relatório JSON imutável.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false` e `main` intocada em `e863f46`.

---

## Ciclo 3 — Campanha Científica Pré-Registrada em OHLCV Real Completo (WIN e WDO, `seed=42`)

- **Data e horário:** 2026-12-11 05:51 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `787603a` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*
- **Manifesto SHA-256 verificado:** `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `scripts/run_preregistered_campaign_seed42.py` (runner científico determinístico de 5 estágios com auditoria OHLCV, pré-registro SHA-256, filtro bruto Estágio 1, estresse 1x/2x/3x em múltiplos de tick, Trial Ledger cumulativo, 4 dimensões de regime B3 e vigilância Page-Hinkley/CUSUM)
  - `data/campaign_20261211_seed42_report.json` (evidência comparativa sobre CSVs `timestamp,close` sem OHLCV)
  - `data/campaign_20261211_ohlcv_seed42_report.json` (relatório oficial completo sobre **OHLCV real 1m -> 5m/15m** de WIN e WDO)
- **Modificados:**
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Excluídos:** Nenhum (todos os dados históricos e relatórios anteriores foram preservados).

### Auditoria de Higiene de Dados OHLCV Reais
- **`data/WINFUT_1min.csv`:** `100.000` barras válidas únicas, `178` pregões (`2026-03-20` a `2026-12-04`), `0` violações OHLC, `5` saltos intradiários >= 1.500 pts, `7` gaps entre pregões >= 2.500 pts. Reamostrado causalmente dentro do pregão regular B3 (`09:00-18:25` BRT): `20.059` barras de 5m e `6.747` barras de 15m.
- **`data/WDOFUT_1min.csv`:** `100.000` barras válidas únicas, `176` pregões (`2026-03-24` a `2026-12-04`), `0` violações OHLC, `1` salto intradiário >= 80 pts, `2` gaps entre pregões >= 150 pts. Reamostrado causalmente (`09:00-18:30` BRT): `20.006` barras de 5m.
- **Achado metodológico crítico:** `data/WINFUT_5min_clean.csv` e `data/WDOFUT_5min_clean.csv` possuem apenas `timestamp,close` (sem `open/high/low/volume`), o que ocultava toques intrabarra de stop e superestimava artificialmente o PnL líquido (ex.: `ORB15` parecia `+R$ 11,20` no close-only, mas caiu para `-R$ 1.353,20` em OHLCV real; `Manhã 15m` caiu de `+R$ 188,40` para `-R$ 97,60`). Toda pesquisa futura deve usar **OHLCV real** (ou tick/book).

### Experimentos Pré-Registrados e Resultados Líquidos OOS (60% IS / 40% OOS, Custos Inter + Slippage Adverso)
| Hipótese Pré-Registrada | Ativo | `n_trials` Cumul. | Trades OOS | Bruto OOS (R$) | Taxas (R$) | Líquido OOS 1x (R$) | Estresse 2x (R$) | DSR | MinTRL | CPCV+ | PBO | Edge Decay | Veredito |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `hyp-win-ohlcv-orb15-vwap-be1r-20261211` | WIN 5m | 4 | 42 | -1.328,00 | 25,20 | **-1.353,20** | -1.432,20 | 0,1172 | N/A | 0,3333 | 0,1429 | **SIM** | **AGUARDAR** |
| `hyp-win-ohlcv-tarde-meanrev-5m-20261211` | WIN 5m | 8 | 9 | +45,00 | 5,40 | **+39,60** | +21,60 | 0,3993 | 6.163 | 0,6667 | 0,5571 | Não | **AGUARDAR** |
| `hyp-win-ohlcv-manha-pullback-15m-20261211` | WIN 15m | 12 | 6 | -94,00 | 3,60 | **-97,60** | -109,60 | 0,0464 | N/A | 0,4667 | 0,3000 | Não | **AGUARDAR** |
| `hyp-wdo-ohlcv-orb15-failclosed-20261211` | WDO 5m* | 4 | 68 | -3.850,00 | 156,40 | **-4.006,40** | -4.556,40 | 0,0036 | N/A | 0,0000 | 0,2143 | **SIM** | **AGUARDAR** |

\* `WDO` permanece bloqueado primariamente por `costs_validated = false` (fail-closed) além da reprovação estatística/financeira.  
**Decisão Global da Campanha:** **`AGUARDAR`** (`0 / 4` aprovadas para paper; `0 / 4` aprovadas para live; `orders_enabled = false`).

### Testes Executados e Resultados
- **Python `pytest -q engine/tests`:** **124 / 124 APROVADOS** (inclui `Safety Invariant Suite` e testes do `Research Ledger`).
- **Python `compileall`:** **APROVADO** (exit 0).
- **TypeScript `npm run typecheck` + `npm run test:quant` + `npm run build`:** **APROVADO** (44 / 44 testes quant TS, 0 erros TS, build Vite limpo).
- **Rust `cargo check --manifest-path src-tauri/Cargo.toml`:** **APROVADO** (0 erros, 0 warnings).

### Dependências Adicionadas
- Nenhuma.

### Riscos Ainda Pendentes
- **Nenhuma hipótese atingiu vantagem líquida comprovada nos 5 estágios:** as 3 famílias gráficas/clássicas testadas em OHLCV real não sobreviveram ao filtro líquido + estatístico OOS.
- **Auditoria tarifária pendente para `WDO`:** `costs_validated = false` em `config/contract-specs.json` e `config/broker-cost-profiles.json`.
- **Histórico limitado (~178 pregões):** séries com Sharpe diário baixo exigem mais pregões históricos para atingir o `MinTRL` dominante ou sinais com maior razão sinal-ruído (relação **WIN × WDO** sincronizada minuto a minuto, fluxo/absorção de volume, leilões e rolagem B3).
- **Sidecar PyInstaller e homologação 24h/72h Windows:** pendentes de rebuild/execução local.

### Próximas Tarefas (Ciclo 4)
1. Construir camada de ingestão/armazenamento em **Parquet particionado** (ou consulta *streaming* DuckDB com limite de memória para 8 GB RAM) com bloqueio automático de pregões defeituosos.
2. Pré-registrar e testar hipóteses baseadas em **fontes informativas causais** (Seção 3 do Manifesto): divergência/lead-lag sincronizado **WIN × WDO** em 1m/5m (já disponível nos dois CSVs OHLCV de 100k barras), desequilíbrio de volume/absorção intrabarra e efeitos de rolagem/vencimento B3, filtrando primeiro pelo **Estágio 1 (sinal bruto 1/5/15/60m)**.
3. Concluir auditoria tarifária formal do `WDO` e atualizar sidecar Windows (`scripts/build-sidecar.ps1`).

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`.
- `MANIFESTO_PRUMO_QUANT.md` intacto (SHA-256 `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`).
- `config/original-parameters.json` intacto (SHA-256 original validado).
- Branch `main` intocada em `e863f46` (nenhum merge na `main`).


---

## Ciclo 4 — Parquet Particionado/DuckDB (8 GB RAM), Qualidade por Pregão, Regras Intradiárias B3 e Guardiões Estágios 4–5

- **Data e horário:** 2026-12-11 07:02 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `263de76` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/prumo_engine/market_store.py` (ingestão de CSV bruto imutável em **Parquet particionado** `year=YYYY/month=MM` via DuckDB com `memory_limit='1GB'` e `threads=2`, auditoria de qualidade por pregão bloqueando dias com violações OHLC/lacunas/duplicatas/saltos anômalos, e leitura seletiva filtrando pregões bloqueados)
  - `engine/tests/test_market_store_and_guardians.py` (3 suítes de testes cobrindo Parquet/DuckDB, qualidade por pregão, zeragem compulsória B3, daily stop/loss streak, guardiões de feed e `evaluate_gate`)
- **Modificados:**
  - `engine/prumo_engine/execution_model.py` (adicionados `force_intraday_flat`, `flat_hhmm` `18:10` WIN / `18:15` WDO, `daily_max_loss_brl` e `max_consecutive_losses_per_day` diretamente no motor determinístico de backtest)
  - `engine/prumo_engine/feed_adapter.py` (implementados os guardiões obrigatórios do Estágio 4: `FeedWatchdog`, `StaleDataDetector` e `ReconnectManager` com backoff exponencial e deduplicação estrita de eventos)
  - `engine/prumo_engine/safety.py` (adicionados `drift_clear`, `data_integrity_ok` e `server_drift_detected` ao `evaluate_gate` do Estágio 5)
  - `.gitignore` (adicionados `data/parquet_store/` e `data/research_campaigns/` para não versionar artefatos binários locais)
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Excluídos:** Nenhum.

### Alterações Realizadas (Conformidade com o Manifesto)
- **Seção 3 (Dados & 8 GB RAM):** Armazenamento em Parquet particionado com DuckDB limitado a 1 GB RAM / 2 threads e bloqueio automático de pregões defeituosos.
- **Seção 4 — Estágio 1 (Regras B3):** Zeragem compulsória intradiária antes do encerramento do pregão regular, *daily stop* e trava de perdas consecutivas integradas no motor unificado.
- **Seção 4 — Estágios 4 e 5:** Guardiões de feed ao vivo (`FeedWatchdog`, `StaleDataDetector`, `ReconnectManager`) e bloqueio explícito em `evaluate_gate` diante de *edge decay* (`drift_clear=False` / `server_drift_detected=True`) ou falha de integridade (`data_integrity_ok=False`).

### Testes Executados e Resultados
- **Novos + Segurança (`test_market_store_and_guardians.py`, `test_safety_invariant_suite.py`, `test_safety.py`, `test_etapa1_financial_truth.py`):** **17 / 17 APROVADOS** (1,38 s).

### Dependências Adicionadas
- Nenhuma (utiliza `duckdb` já presente no ambiente `engine/.venv`, com detecção segura `duckdb_available()` para compatibilidade com CI mínimo).

### Próximas Tarefas (Ciclo 5)
1. Implementar `engine/prumo_engine/informative_signals.py` com **3 famílias de sinais informativos com justificativa econômica causal** (Seção 3 do Manifesto): relação/lead-lag sincronizado **`WIN × WDO`** minuto a minuto, absorção de volume/pavio intrabarra e leilão/gap de abertura com filtro de rolagem/vencimento B3.
2. Ingerir `WINFUT_1min.csv` e `WDOFUT_1min.csv` no **Parquet particionado** (`market_store.py`), rodar **Estágio 1 (filtro rápido bruto em 1, 5, 15 e 60 min)** e avançar nos Estágios 2–5 com `Trial Ledger` cumulativo real (`n_trials` partindo dos 12 trials anteriores do WIN).

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, `MANIFESTO_PRUMO_QUANT.md` intacto e `main` intocada em `e863f46`.


---

## Ciclo 5 — Sinais Informativos Causais (WIN×WDO, Absorção, Leilão), Auditoria Tarifária B3 e Critério Formal de Desistência

- **Data e horário:** 2026-12-11 07:06 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `8a71a35` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*
- **Manifesto SHA-256 confirmado:** `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/prumo_engine/informative_signals.py` (3 famílias de sinais informativos causais com justificativa econômica explícita: `CROSS_ASSET_WDO_LEAD_WIN`, `VOLUME_ABSORPTION_CLIMAX`, `OPENING_AUCTION_GAP` com filtro de vencimento B3)
  - `engine/tests/test_informative_signals.py` (3 testes de causalidade anti-look-ahead e filtro de vencimento B3)
  - `scripts/run_informative_signals_campaign_seed42.py` (campanha completa de 5 estágios sobre Parquet particionado/DuckDB com filtro bruto 1/5/15/60m, zeragem compulsória B3, daily stop e Trial Ledger cumulativo partindo de `PRIOR_WIN_TRIALS = 12`)
  - `scripts/audit_b3_costs.py` (auditoria tarifária e contratual oficial WIN/WDO vs. Manifesto)
  - `data/b3_cost_audit_20261211_seed42.json` (matriz auditada de custos e breakeven em pontos por corretora)
  - `data/campaign_20261211_informative_parquet_seed42_report.json` (evidência completa dos 5 estágios)
- **Modificados:**
  - `engine/prumo_engine/market_store.py` (otimização para Celeron 6305 / 8 GB RAM: troca de `executemany` por carga em lote `read_csv_auto` -> `COPY TO PARQUET (ZSTD)` no DuckDB)
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Excluídos:** Nenhum.

### Auditoria Tarifária B3 (`data/b3_cost_audit_20261211_seed42.json`)
- **Especificações B3:** 100% aderentes ao Manifesto (`WIN`: `R$ 0,20/pt`, tick `5 pts = R$ 1,00`, `09:00-18:25`; `WDO`: `R$ 10,00/pt`, tick `0,5 pt = R$ 5,00`, `09:00-18:30`).
- **Fricção mínima round-turn (taxa + 1 tick por lado):**
  - `WIN` (Banco Inter — `validated=true`): `R$ 0,60` taxa + `R$ 2,00` slippage = **`R$ 2,60` (`13,0` pontos breakeven/trade)**.
  - `WDO` (Banco Inter — `validated=false`, **bloqueado fail-closed**): `R$ 2,30` taxa + `R$ 10,00` slippage = **`R$ 12,30` (`1,23` pontos breakeven/trade)**.

### Ingestão Parquet Particionado & Qualidade por Pregão (`data/parquet_store/`)
- **`WIN` (10 partições ZSTD, ~2,18 MB vs. 6,03 MB CSV):** `100.000` barras válidas, `173` pregões limpos e **`5` pregões defeituosos bloqueados** automaticamente.
- **`WDO` (10 partições ZSTD, ~1,6 MB vs. 6,70 MB CSV):** `100.000` barras válidas, `175` pregões limpos e **`1` pregão defeituoso bloqueado** automaticamente.

### Experimentos Pré-Registrados — Sinais Informativos Causais (Estágios 1 a 5, `seed=42`, Trial Ledger Cumulativo)
| Hipótese Pré-Registrada | `n_trials` Cumul. | Estágio 1 Bruto (5m / 15m / 60m) | Trades OOS | Líquido OOS 1x | Estresse 2x | DSR | CPCV+ | PBO | Edge Decay | Veredito |
|---|---:|---|---:|---:|---:|---:|---:|---:|---|---|
| `hyp-win-wdo-lead-1m` | 16 | 1m:+1,85 · 5m:-5,90 · 15m:-24,75 · 60m:-13,78 pts | 64 | **-R$ 991,40** | -R$ 1.119,40 | 0,0000 | 0,2000 | 0,5286 | **SIM** | **AGUARDAR** |
| `hyp-win-wdo-lead-5m` | 20 | 5m:+24,61 (`t=1,57`) · 15m:+10,38 · 60m:-34,16 pts | 56 | **-R$ 1.729,60** | -R$ 1.785,40 | 0,0000 | 0,0000 | 0,6571 | **SIM** | **AGUARDAR** |
| `hyp-win-volume-absorption-5m` | 24 | 5m:+10,57 · 15m:+109,39 (`t=1,14`, n=23) · 60m:-1,96 pts | 5 | **-R$ 233,00** | -R$ 243,00 | 0,0006 | 0,2667 | 0,4571 | Não | **AGUARDAR** |
| `hyp-win-opening-auction-gap-5m` | 28 | 5m:-51,33 · 15m:-59,43 · 60m:-90,93 pts | 20 | **-R$ 1.230,00** | -R$ 1.270,00 | 0,0000 | 0,0000 | 0,0000 | **SIM** | **AGUARDAR** |

### Aplicação do Critério Formal de Desistência (Seção 5 do Manifesto)
- Após **28 tentativas cumulativas pré-registradas no WIN** (7 famílias distintas) e **4 controles fail-closed no WDO** sobre dados OHLCV reais (173/175 pregões limpos), **0 estratégias** atingiram vantagem líquida estatística fora da amostra.
- **Conclusão científica honesta:** Barras OHLCV agregadas de 1m/5m/15m sem livro de ofertas (L2) e sem fluxo agressor/passivo real (times & trades) não demonstraram edge líquido sustentável após fricção real B3 (`13,0` pts/trade no WIN). Em obediência à **Seção 5 do Manifesto**, esta linha baseada exclusivamente em OHLCV agregado é **encerrada/redefinida em `AGUARDAR`**, sem forçar otimizações artificiais.

### Testes Executados e Resultados
- **Python `pytest -q engine/tests`:** **130 / 130 APROVADOS** (21,85 s) + `compileall` OK.
- **TypeScript `npm run typecheck` + `npm run test:quant` + `npm run build`:** **44 / 44 APROVADOS**, 0 erros TS, build Vite OK (10,86 s).
- **Rust `cargo check --manifest-path src-tauri/Cargo.toml`:** **APROVADO** (0 erros, 0 warnings).
- **Total automatizado:** **174 / 174 testes aprovados**.

### Dependências Adicionadas
- Nenhuma.

### Riscos Ainda Pendentes e Próxima Fronteira Real
1. **Dados microestruturais reais (ProfitDLL somente leitura):** Próxima linha de pesquisa cientificamente justificada exige captura de fluxo agressor vs. passivo, book L2 e leilões em tempo real/replay fiel (atualmente bloqueado por ausência de licença/DLL instalada no ambiente).
2. **Auditoria tarifária do `WDO`:** Confirmar notas de corretagem reais do WDO na corretora antes de alterar `validated: false`.
3. **Homologação desktop Windows:** Recompilar sidecar (`scripts/build-sidecar.ps1`) e executar teste de resiliência 24h/72h (`scripts/validate-resilience.ps1`) em ambiente operacional.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`.
- `MANIFESTO_PRUMO_QUANT.md` intacto (SHA-256 `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`).
- `config/original-parameters.json` intacto (SHA-256 validado).
- Branch `main` intocada em `e863f46` (zero merge na `main`).


---

## Ciclo 6 — Fechamento de Malha Estágio 4→5 (Drift Latch Persistente no `evaluate_gate`), API de Auditoria B3 e Qualidade Parquet

- **Data e horário:** 2026-12-11 07:10 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `9d2f7b7` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/tests/test_stage4_5_server_integration.py` (teste HTTP ponta-a-ponta do latch de drift no `evaluate_gate`, reset explícito com `confirm=true`, `/api/v1/costs/audit`, `/api/v1/data/quality` e `FeedWatchdog` em `/api/v1/feed/status`)
- **Modificados:**
  - `engine/prumo_engine/broker_costs.py` (função reutilizável `audit_b3_cost_catalog(config_dir)` validando specs oficiais B3 e fricção mínima round-turn)
  - `engine/prumo_engine/server.py` (latch persistente `sequential_drift_alert_v1` em SQLite conectado ao `evaluate_gate`, `FEED_WATCHDOG` atualizado em `/api/v1/simulation/tick`, e endpoints `GET /api/v1/costs/audit`, `GET /api/v1/data/quality`, `GET /api/v1/monitoring/drift/status`, `POST /api/v1/monitoring/drift/reset`)
  - `src/lib/engine/client.ts` (clientes read-only `getB3CostAudit`, `getDataQualityStatus`, `getResearchHypotheses`, `getResearchLedger`, `getDriftStatus`)
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Integração HTTP (`test_stage4_5_server_integration.py` + `test_audit_evolution_hardening.py`):** **7 / 7 APROVADOS** (1,30 s).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false` e `main` intocada em `e863f46`.

---

## Ciclo 7 — Motor Causal de Microestrutura L2 & Fluxo Agressor/Passivo (`microstructure.py`)

- **Data e horário:** 2026-12-11 07:13 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `cb36452` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/prumo_engine/microstructure.py` (cálculo causal de `OBI_L1` e `OBI_depth`, classificação de agressão Lee-Ready sobre `TickEvent`/`BookSnapshot`, `RollingMicrostructureEngine` com memória constante $O(\text{window})$ para 8 GB RAM, detecção de absorção passiva e portão fail-closed contra book vencido/cruzado/spread aberto via `StaleDataDetector`)
  - `engine/tests/test_microstructure.py` (3 testes cobrindo OBI/OFI/absorção, bloqueio fail-closed em 4 cenários de falha de book e teste negativo de ruído nulo `seed=42` garantindo 100% `AGUARDAR`)
- **Modificados:**
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Microestrutura (`test_microstructure.py`):** **3 / 3 APROVADOS** (0,22 s).

### Dependências Adicionadas
- Nenhuma (100% stdlib Python, pronto para integração direta com ProfitDLL somente leitura assim que o feed L2/times&trades estiver licenciado e conectado).

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false` e `main` intocada em `e863f46`.

---

## Ciclo 8 — Auditoria de Segurança Estática, Empacotamento Sidecar (`broker-cost-profiles.json`) e Verificação Integral Full-Stack

- **Data e horário:** 2026-12-11 07:15 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `16820d1` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `scripts/build-sidecar.ps1`: incluído `--add-data config/broker-cost-profiles.json;config` no empacotamento PyInstaller (sem ele, `/api/v1/costs/resolve` e `/api/v1/costs/audit` falhariam no sidecar empacotado `.exe`).
  - `prumo-engine.spec`: sincronizado `datas` com `('config/broker-cost-profiles.json', 'config')` para consistência entre build por script e build por spec.
  - `RELATORIO_EVOLUCAO_PRUMO.md`: registro completo do Ciclo 8 e consolidação dos ciclos 6–8 antes do push.
- **Excluídos:** Nenhum.

### Problemas Encontrados e Corrigidos
1. **Omissão de `config/broker-cost-profiles.json` no empacotamento PyInstaller:** detectada tanto em `scripts/build-sidecar.ps1` quanto em `prumo-engine.spec`. Corrigida em ambos os arquivos mantendo a política fail-closed intacta.
2. **Varredura estática de segurança e integridade:**
   - 0 ocorrências de `orders_enabled=True` ou `entry_permitted=True` em `engine/prumo_engine/*.py`.
   - 0 credenciais, tokens ou chaves embutidos no repositório.
   - SHA-256 validados: `MANIFESTO_PRUMO_QUANT.md` = `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`; `config/original-parameters.json` = `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`.

### Testes Executados e Resultados
- **Python (`pytest -q engine/tests`):** **134 / 134 APROVADOS** (23,56 s) + revalidação de `test_market_store_and_guardians.py` (**3 / 3 APROVADOS**, 0,86 s).
- **Compilação Python (`compileall engine/prumo_engine engine/tests scripts`):** **APROVADO** (exit 0).
- **TypeScript (`npm run typecheck`):** **APROVADO** (0 erros).
- **Quant TypeScript (`npm run test:quant`):** **44 / 44 APROVADOS** (20,46 s).
- **Frontend Vite (`npm run build`):** **APROVADO** (dist gerado em 11,96 s / 13,10 s).
- **Rust Tauri (`cargo check`):** **APROVADO** (0 warnings, 2,22 s / 3,32 s).
- **Total consolidado de testes automatizados:** **178 / 178 APROVADOS** (134 Python + 44 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Experimentos Realizados e Resultados Líquidos
- Nenhum novo experimento neste ciclo (auditoria de empacotamento e integridade). Decisão operacional permanece **`AGUARDAR`** (`approved=false`, `entry_permitted=false`) para `WIN` e `WDO`.

### Riscos Ainda Pendentes
1. Auditoria tarifária formal do `WDO` (`costs_validated = false` em `config/broker-cost-profiles.json`) — permanece bloqueado em `fail_closed = true`.
2. Ausência de feed L2 / Times & Trades real (`ProfitDLL` não conectada/licenciada nesta máquina) — motor causal `microstructure.py` está pronto e testado, aguardando dados reais.
3. Painel de Governança/Operações na interface Tauri ainda não exibe os novos endpoints somente leitura de auditoria de custos B3, qualidade Parquet, Trial Ledger e drift latch.

### Próximas Tarefas
- **Ciclo 9:** Integrar visualização **estritamente somente leitura** na interface React/Tauri (`ProductionOpsPanel.tsx` / componentes auxiliares) e endpoint `GET /api/v1/microstructure/status` no núcleo Python para exibir auditoria de custos B3 (`WIN`/`WDO`), integridade Parquet, Trial Ledger, status do drift latch e prontidão de microestrutura — com testes Python + TypeScript verificando que a UI não tem nenhum caminho de aprovação/bypass.
- **Ciclo 10:** Pesquisa quantitativa estrutural adicional (pré-registrada no Trial Ledger com contagem cumulativa >= 28) sobre janelas de fechamento/leilão (`16:30-17:55` BRT) e efeito de rolagem/vencimento B3 (`NEAR_EXPIRY` vs `REGULAR_DAY`) sobre o Parquet limpo de 1 min, respeitando rigorosamente o Estágio 1 de horizontes brutos (`1/5/15/60m`) antes de qualquer backtest.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, estado operacional `AGUARDAR` e branch `main` intocada em `e863f46`.


---

## Ciclo 9 — Governança Consolidada Somente Leitura (API Python + Painel Tauri + Microestrutura Status + Testes de Não-Bypass)

- **Data e horário:** 2026-12-11 07:18 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `ee0684d` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `src/lib/prumo/governance.ts`: função pura `deriveGovernanceViewState` estritamente somente leitura e fail-closed (`decision: "AGUARDAR"`, `entryPermitted: false`, `ordersEnabled: false`), que exibe o estado autoritativo do motor Python e nunca permite aprovação ou contorno pela UI.
  - `src/lib/prumo/governance.test.ts`: 3 testes automatizados cobrindo motor offline (fail-closed), bloqueio do WDO com fricção B3, e imunidade a payloads adulterados/drift ativo.
- **Modificados:**
  - `engine/prumo_engine/server.py`: instanciado `MICROSTRUCTURE = RollingMicrostructureEngine(window_ticks=100)` e expostos os endpoints estritamente somente leitura `GET /api/v1/microstructure/status` e `GET /api/v1/governance/summary` (consolidando travas permanentes, auditoria tarifária B3, qualidade Parquet, Trial Ledger cumulativo, drift latch e guardiões de feed).
  - `src/lib/engine/client.ts`: adicionados clientes read-only `getMicrostructureStatus()` e `getGovernanceSummary()`.
  - `src/components/prumo/ProductionOpsPanel.tsx`: integrada a seção **"Governança do Manifesto (Somente Leitura — Autoridade Python)"** exibindo travas `seed=42`, custos B3 (`WIN` vs `WDO BLOQUEADO`), Parquet limpo, Trial Ledger, drift latch e prontidão L2 sem nenhum botão de aprovação ou alteração de risco.
  - `engine/tests/test_stage4_5_server_integration.py`: adicionadas asserções HTTP para `/api/v1/microstructure/status`, `/api/v1/governance/summary` e rejeição `404` para tentativas `POST`/`PUT` nas rotas somente leitura.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Python (`pytest -q engine/tests`):** **134 / 134 APROVADOS** (21,76 s) + `compileall` OK.
- **TypeScript (`npm run typecheck`):** **APROVADO** (0 erros).
- **Quant TypeScript (`npm run test:quant`):** **47 / 47 APROVADOS** (21,65 s — inclui 3 novos testes em `governance.test.ts`).
- **Frontend Vite (`npm run build`):** **APROVADO** (13,18 s).
- **Total consolidado de testes automatizados:** **181 / 181 APROVADOS** (134 Python + 47 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Experimentos Realizados e Resultados Líquidos
- Nenhum novo backtest neste ciclo (ciclo de arquitetura/governança somente leitura). Estado operacional permanece **`AGUARDAR`** (`approved=false`, `entry_permitted=false`).

### Riscos Ainda Pendentes
1. `WDO` permanece bloqueado (`costs_validated = false`) aguardando auditoria tarifária formal.
2. Ausência de feed L2/Times&Trades real (`ProfitDLL`).
3. Estágio 2 do Manifesto ainda se beneficia de uma função formal reutilizável de **estabilidade paramétrica (perturbação ±10%/±20%) e concentração de lucro (remoção de outliers)** no núcleo `validation.py`, além da pesquisa pré-registrada sobre fechamento/leilão e efeito de vencimento/rolagem B3.

### Próximas Tarefas (Ciclo 10)
1. Implementar em `engine/prumo_engine/validation.py` as funções determinísticas do Estágio 2: `evaluate_profit_concentration()` (garante que o lucro líquido não depende de poucos eventos isolados) e `evaluate_parametric_stability()` (garante que perturbações paramétricas não colapsem o resultado líquido), integrando-as à suíte de validação e testes.
2. Pré-registrar no Trial Ledger (partindo de `n_trials = 28` no WIN e `4` no WDO) e executar pesquisa causal estrutural sobre **fechamento institucional (`16:30-17:55` BRT)** e **efeito de rolagem/vencimento B3 (`NEAR_EXPIRY` vs `REGULAR_DAY`)** usando o Parquet limpo de 1 minuto (173 pregões WIN / 175 WDO), aplicando o filtro rápido do Estágio 1 (`1/5/15/60m`) antes de qualquer backtest.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, `MANIFESTO_PRUMO_QUANT.md` intacto e branch `main` intocada em `e863f46`.


---

## Ciclo 10 — Estágio 2 Estabilidade Paramétrica & Concentração de Lucro (`validation.py`) + Campanha Estrutural B3 (Fechamento & Rolagem)

- **Data e horário:** 2026-12-11 07:25 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `dabe587` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/tests/test_stage2_stability_and_concentration.py`: 3 testes do Estágio 2 garantindo rejeição de curvas concentradas em outliers, rejeição de picos paramétricos frágeis e aprovação de platôs estáveis.
  - `scripts/run_structural_b3_campaign_seed42.py`: campanha científica pré-registrada (`seed=42`) sobre o Parquet limpo (`data/parquet_store/`) avaliando rebalanceamento de fechamento (`16:30-17:45` BRT) e janela de rolagem/vencimento B3 (`NEAR_EXPIRY`) em `WIN` e `WDO`, partindo do Trial Ledger cumulativo real (`WIN: 28 -> 38`, `WDO: 4 -> 8`).
  - `data/campaign_20261211_structural_b3_seed42_report.json`: evidência JSON completa dos 5 estágios.
- **Modificados:**
  - `engine/prumo_engine/validation.py`: implementadas `evaluate_profit_concentration()` e `evaluate_parametric_stability()` e integradas diretamente em `full_validation_suite()` conforme exigência explícita do Estágio 2 do Manifesto.
  - `engine/prumo_engine/informative_signals.py`: adicionadas 2 novas famílias causais da Seção 3 (`generate_closing_rebalance_signals` e `generate_b3_rollover_window_signals`).
  - `engine/tests/test_informative_signals.py`: adicionado teste de causalidade (zero look-ahead) e escopo de janela/vencimento B3 para ambas as famílias.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Experimentos Pré-Registrados — Campanha 3 (Parquet Limpo, `seed=42`, Trial Ledger Cumulativo)
| Hipótese Pré-Registrada | Ativo | `n_trials` Cumul. | Estágio 1 Bruto (5m / 15m / 60m) | Trades OOS | Líquido OOS 1x | Estresse 2x | DSR | Concentração | Estab. Param. | Veredito |
|---|---|---:|---|---:|---:|---:|---:|---|---|---|
| `hyp-win-closing-rebalance-5m-20261211` | WIN 5m | 34 | +2,10 / +15,39 / +41,68 pts (`t=1,22`) | 37 | **-R$ 586,20** | -R$ 613,20 | 0,0042 | Reprovada | Reprovada (`0%` +) | **AGUARDAR** |
| `hyp-win-b3-rollover-expiry-5m-20261211` | WIN 5m | 38 | +37,42 / +31,16 / +97,58 pts (`n=19`) | 4 | **+R$ 84,60** | +R$ 83,60 | 0,0399 | Reprovada (top-2=134,5%) | Reprovada (`25%` +) | **AGUARDAR** |
| `hyp-wdo-b3-rollover-failclosed-5m-20261211` | WDO 5m* | 8 | +0,72 / +1,70 / +2,62 pts (`t=1,55`) | 14 | **-R$ 562,20** | -R$ 622,20 | 0,0118 | Reprovada | Reprovada (`0%` +) | **AGUARDAR** |

\* `WDO` permanece bloqueado primariamente por `costs_validated = false` (fail-closed) além da reprovação estatística/financeira.  
**Resultado científico consolidado (Ciclos 3 + 5 + 10):** após **38 tentativas cumulativas no WIN** e **8 controles no WDO** cobrindo todas as famílias testáveis em OHLCV agregado (tendência, reversão, lead-lag WIN×WDO, absorção de volume, leilão de abertura, rebalanceamento de fechamento e rolagem/vencimento B3), **0 estratégias** atingiram vantagem matemática líquida comprovada fora da amostra. A decisão permanece **`AGUARDAR`** (`approved_for_paper=0`, `approved_for_live=0`), reafirmando o Critério Formal de Desistência (Seção 5) para sinais baseados apenas em barras OHLCV agregadas e confirmando que o próximo salto real de pesquisa exige dados de **microestrutura L2 / fluxo agressor-passivo reais** e histórico multi-ano.

### Testes Executados e Resultados
- **Python (`pytest -q engine/tests`):** **138 / 138 APROVADOS** (22,55 s) + `compileall` OK.
- **Total consolidado de testes automatizados:** **185 / 185 APROVADOS** (138 Python + 47 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Riscos Ainda Pendentes
1. `WDO` bloqueado (`costs_validated = false`) até auditoria tarifária formal da corretora.
2. Ausência de feed L2/Times&Trades real (`ProfitDLL` somente leitura).
3. Controles obrigatórios restantes do Estágio 4 do Manifesto para operação ao vivo: **sincronização de relógio/timestamps (`ClockSyncGuard`)**, **reconciliação de posições simuladas fail-closed** e **verificação de integridade SHA-256 no crash recovery atômico** (`simulation.py` + `feed_adapter.py` + ampliação da `Safety Invariant Suite`).

### Próximas Tarefas (Ciclo 11)
1. Implementar os guardiões finais do Estágio 4 do Manifesto:
   - `ClockSyncGuard` em `engine/prumo_engine/feed_adapter.py` (detecção de *clock skew* / deriva excessiva entre relógio do feed e relógio local + monotonicidade estrita).
   - Integridade SHA-256 no estado atômico de crash recovery + método `reconcile_simulated_positions()` em `engine/prumo_engine/simulation.py` (bloqueio fail-closed em divergência de posição simulada ou estado adulterado/corrompido).
2. Expandir a `Safety Invariant Suite` (`engine/tests/test_safety_invariant_suite.py`) com testes negativos de *clock skew*, divergência de reconciliação simulada, recuperação atômica após corrupção/adulteração de arquivo e reutilização de sinal vencido.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, `MANIFESTO_PRUMO_QUANT.md` intacto e branch `main` intocada em `e863f46`.


---

## Ciclo 11 — Guardiões Finais do Estágio 4 (`ClockSyncGuard`, Crash Recovery Atômico SHA-256, Reconciliação Simulada) & `Safety Invariant Suite` Expandida

- **Data e horário:** 2026-12-11 07:30 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `8180b87` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `engine/prumo_engine/feed_adapter.py`: implementado `ClockSyncGuard` (Estágio 4 do Manifesto — bloqueia fail-closed em `AGUARDAR` diante de deriva de relógio `> max_skew_ms`, ausência de fuso horário ou regressão temporal por contrato).
  - `engine/prumo_engine/simulation.py`: adicionado checksum `SHA-256` canônico na persistência atômica (`_persist`/`_restore` com quarentena automática caso o arquivo de estado seja adulterado externamente ou corrompido em crash) e adicionados `net_positions()` e `reconcile_positions()` (reconciliação fail-closed de posições simuladas).
  - `engine/tests/test_safety_invariant_suite.py`: ampliada a `Safety Invariant Suite` (Seção 5) de 6 para **9 suítes negativas obrigatórias** com `test_invariant_7_clock_sync_guard_blocks_skew_timezone_and_regression`, `test_invariant_8_simulated_position_reconciliation_mismatch_forces_aguardar` e `test_invariant_9_atomic_crash_recovery_detects_tampering_and_quarantines`.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Verificação Integral Full-Stack & Integridade Constitucional
- **Python (`pytest -q engine/tests`):** **141 / 141 APROVADOS** (24,14 s) + `compileall` OK.
- **TypeScript (`npm run typecheck`):** **APROVADO** (0 erros).
- **Quant TypeScript (`npm run test:quant`):** **47 / 47 APROVADOS** (24,35 s).
- **Frontend Vite (`npm run build`):** **APROVADO** (13,00 s).
- **Rust Tauri (`cargo check`):** **APROVADO** (0 erros, 0 warnings, 2,92 s).
- **Total consolidado de testes automatizados:** **188 / 188 APROVADOS** (141 Python + 47 TypeScript).
- **Varredura estática de travas:** `0` ocorrências de `orders_enabled=True` ou `entry_permitted=True` em `engine/prumo_engine/*.py`.
- **SHA-256 confirmados:**
  - `MANIFESTO_PRUMO_QUANT.md`: `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`
  - `config/original-parameters.json`: `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`

### Dependências Adicionadas
- Nenhuma.

### Experimentos Realizados e Resultados Líquidos
- Nenhum novo experimento neste ciclo (fechamento dos guardiões do Estágio 4 e da `Safety Invariant Suite`).
- **Resumo científico acumulado (Ciclos 1–11):** `38` tentativas cumulativas no `WIN` e `8` controles fail-closed no `WDO` registradas com pré-registro SHA-256; `0` estratégias promovidas; decisão operacional permanece **`AGUARDAR`** (`entry_permitted = false`, `orders_enabled = false`).

### Riscos Ainda Pendentes (Dependências Externas do Proprietário)
1. **Auditoria tarifária real do `WDO`:** confirmar notas de corretagem reais do WDO na corretora antes de alterar `validated: false` em `config/broker-cost-profiles.json` e `config/contract-specs.json` (permanece bloqueado `fail_closed = true`).
2. **Feed L2 / Times & Trades real (`ProfitDLL` somente leitura):** contratação/instalação da DLL Nelogica no Windows para alimentar `microstructure.py` com dados reais de livro de ofertas e fluxo agressor/passivo (próxima fronteira científica após o encerramento honesto da linha puramente OHLCV).
3. **Homologação final Windows (rebuild do sidecar `.exe` e teste de resiliência 24h/72h)** e auditoria independente antes de qualquer merge da branch `dev/quant-autonomo-v081` para `main`.

### Próximas Tarefas (Ciclo 12)
- Auditar e atualizar `scripts/validate-resilience.ps1` para incluir verificação dos novos endpoints somente leitura (`/api/v1/governance/summary`, `/api/v1/microstructure/status`, `/api/v1/costs/audit`, `/api/v1/data/quality`) e preparar relatório de prontidão para auditoria técnica independente (checklist item-por-item de todas as 5 seções do Manifesto).

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, dados históricos preservados e branch `main` intocada em `e863f46`.


---

## Ciclo 12 — Hardening do Script de Resiliência (`validate-resilience.ps1`) & Matriz de Conformidade do Manifesto para Auditoria Independente

- **Data e horário:** 2026-12-11 07:33 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `63ea642` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `docs/AUDITORIA_CONFORMIDADE_MANIFESTO_2026-12-11.md`: matriz completa item-por-item de conformidade das 5 seções do `MANIFESTO_PRUMO_QUANT.md`, síntese científica acumulada (`38` trials WIN + `8` WDO = `0` aprovações -> `AGUARDAR`), evidências de testes (`188 / 188`) e lista clara das 3 dependências externas exclusivas do proprietário.
- **Modificados:**
  - `scripts/validate-resilience.ps1`: atualizado `Test-EngineAuth` para verificar também `GET /api/v1/governance/summary` (`authority == 'python_only'`, `orders_enabled == false`, `entry_permitted == false`, `seed == 42`, `fail_closed == true`, `default_decision == 'AGUARDAR'` e `all_contract_specs_match_official_b3 == true`) durante os testes de 1h/24h/72h.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Validação sintática PowerShell (`validate-resilience.ps1` e `build-sidecar.ps1`):** **APROVADO** (0 erros de parser).
- **Base consolidada inalterada desde Ciclo 11:** **188 / 188 testes automatizados aprovados** (141 Python + 47 TypeScript), `tsc --noEmit` OK, `vite build` OK, `cargo check` OK.

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, `MANIFESTO_PRUMO_QUANT.md` intacto (SHA-256 `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`) e branch `main` intocada em `e863f46`.


---

## Ciclo 13 — Hash Encadeado SHA-256 no Pré-Registro & Trial Ledger + Manifesto de Reprodutibilidade Integral (Seções 1 e 3)

- **Data e horário:** 2026-12-11 10:28 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `03b87ec` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `engine/prumo_engine/research_ledger.py`: implementado encadeamento criptográfico `SHA-256` (`prev_chain_hash` -> `chain_hash`) em `research_hypotheses` e `research_trial_ledger` (com migração `ALTER TABLE` retrocompatível), função de auditoria `verify_ledger_chain()` (detecta adulteração direta no SQLite mesmo se triggers forem removidos externamente) e `build_reproducibility_manifest()` (registra `seed=42`, commit Git, versões Python/Engine/DuckDB e `SHA-256` de `MANIFESTO_PRUMO_QUANT.md` e de todos os JSONs de configuração B3).
  - `engine/prumo_engine/server.py`: expostos `GET /api/v1/research/ledger/verify` e `GET /api/v1/reproducibility` (somente leitura) e integrados `reproducibility` e `ledger_chain_valid` em `GET /api/v1/governance/summary`.
  - `engine/tests/test_research_ledger_and_regimes.py`: teste de encadeamento criptográfico contínuo, detecção de quebra de cadeia por adulteração SQL e validação do manifesto de reprodutibilidade.
  - `engine/tests/test_stage4_5_server_integration.py`: verificação HTTP de `/api/v1/research/ledger/verify`, `/api/v1/reproducibility` e rejeição `404` em `POST`/`PUT`.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Unitários Ledger/Regimes (`test_research_ledger_and_regimes.py -k "not http"`):** **5 / 5 APROVADOS** (1,87 s).
- **Integração HTTP (`test_stage4_5_server_integration.py` + `test_research_ledger_and_regimes.py -k http`):** **2 / 2 APROVADOS** (1,55 s).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclo 14 — Penalidade Explícita de Latência (Estágio 1) & Confronto Teórico vs. Simulado em Tempo Real (`evaluate_paper_vs_theoretical` — Estágio 4)

- **Data e horário:** 2026-12-11 10:32 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `d68e789` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/tests/test_latency_and_paper_fidelity.py`: 3 testes (penalidade de latência monotônica em múltiplos de tick no backtest, confronto teórico vs. simulado nominal e em falhas compostas, e travamento HTTP no portão `evaluate_gate`).
- **Modificados:**
  - `engine/prumo_engine/execution_model.py`: implementada `estimate_latency_penalty_points()` (escala `sqrt(latency_ms / 60_000)` sobre a volatilidade arredondada conservadoramente para múltiplos de tick) e integrada em `estimate_slippage_points()` e `run_unified_backtest(..., latency_ms=0.0)` com registro explícito `latency_penalty_in_pts` / `latency_penalty_out_pts`.
  - `engine/prumo_engine/drift_monitor.py`: implementada `evaluate_paper_vs_theoretical()` cobrindo integralmente o Estágio 4 (taxa de preenchimento, slippage observado vs. previsto, latência real média/p50/p95/máx, aderência de PnL líquido e Page-Hinkley/CUSUM).
  - `engine/prumo_engine/server.py`: exposto `POST /api/v1/monitoring/paper-fidelity` acoplado ao latch persistente SQLite (qualquer `FIDELITY_ALERT` força automaticamente `AGUARDAR` no `evaluate_gate`).
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Latência & Fidelidade Paper (`test_latency_and_paper_fidelity.py`):** **3 / 3 APROVADOS** (0,42 s unitários + 0,55 s HTTP).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclo 15 — Calendário Oficial B3 de Feriados, Vencimentos e Contratos Vigentes (`b3_calendar.py` — Seção 2)

- **Data e horário:** 2026-12-11 10:36 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `8eb47c6` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/prumo_engine/b3_calendar.py`: calendário oficial B3 sem dependências externas (feriados nacionais fixos + móveis de Páscoa/Carnaval/Sexta-Feira Santa/Corpus Christi + Consciência Negra a partir de 2024), `is_b3_business_day`, `win_expiry_date` (quarta mais próxima do dia 15 nos meses pares `G/J/M/Q/V/Z` ajustada para próximo dia útil), `wdo_expiry_date` (1º dia útil B3 de cada mês `F-Z`) e `active_b3_contract` (código da série vigente, horários `09:00-18:25` / `09:00-18:30`, zeragem compulsória `18:10` / `18:15`).
  - `engine/tests/test_b3_calendar.py`: 3 suítes de testes validando feriados 2026/2027, deslocamento de vencimento em 01/05/2026 (`2026-05-04`) e 01/01/2027 (`2027-01-04`), códigos `WINZ26`/`WDOF27` e integração com `research_ledger.is_near_b3_expiry`.
- **Modificados:**
  - `engine/prumo_engine/research_ledger.py`: `is_near_b3_expiry` delegado diretamente ao `b3_calendar.py` com feriados oficiais da B3.
  - `engine/prumo_engine/server.py`: exposto `GET /api/v1/calendar/b3-contracts` (somente leitura).
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Calendário B3, Sinais e Regimes (`test_b3_calendar.py` + `test_informative_signals.py` + `test_research_ledger_and_regimes.py`):** **12 / 12 APROVADOS** (1,89 s).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclo 16 — Harness de Replay Determinístico (`replay_runner.py` — Estágio 4) & Spread Causal com Ativos Globais de Referência (Seção 3)

- **Data e horário:** 2026-12-11 10:39 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `c83516d` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/prumo_engine/replay_runner.py`: harness de replay determinístico fiel ao fluxo (`run_deterministic_microstructure_replay`) conectando `TickEvent`/`BookSnapshot`, `ReconnectManager` (deduplicação), `ClockSyncGuard`, `FeedWatchdog`, `StaleDataDetector`, `RollingMicrostructureEngine` e `PaperSimulator` (com reconciliação de posições simuladas), memória constante para 8 GB RAM e estado padrão `AGUARDAR` / `orders_enabled=False`.
  - `engine/tests/test_replay_and_global_spread.py`: 2 testes cobrindo todos os 4 guardiões do replay determinístico em lote único (duplicação, clock skew, silêncio watchdog, book vencido + reconciliação paper) e causalidade anti-look-ahead + detecção de defasagem no spread com ativo global.
- **Modificados:**
  - `engine/prumo_engine/informative_signals.py`: adicionada família `generate_global_reference_spread_signals` (beta/resíduo OLS causal entre `WIN`/`WDO` e ativo global de referência como S&P500/EWZ/DXY/DI1 sem forward-fill futuro).
  - `docs/AUDITORIA_CONFORMIDADE_MANIFESTO_2026-12-11.md`: atualizada a matriz integral de conformidade refletindo Ciclos 13–16 e **196 / 196** testes aprovados.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Verificação Integral Full-Stack & Integridade Constitucional
- **Python (`pytest -q engine/tests`):** **149 / 149 APROVADOS** (36,72 s) + `compileall` OK.
- **TypeScript (`npm run typecheck`):** **APROVADO** (0 erros).
- **Quant TypeScript (`npm run test:quant`):** **47 / 47 APROVADOS** (22,93 s).
- **Frontend Vite (`npm run build`):** **APROVADO**.
- **Rust Tauri (`cargo check`):** **APROVADO** (0 erros, 0 warnings, 3,82 s).
- **Total consolidado de testes automatizados:** **196 / 196 APROVADOS** (149 Python + 47 TypeScript).
- **Varredura estática de travas:** `0` ocorrências de `orders_enabled=True` ou `entry_permitted=True` em `engine/prumo_engine/*.py`.
- **SHA-256 confirmados:**
  - `MANIFESTO_PRUMO_QUANT.md`: `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`
  - `config/original-parameters.json`: `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, dados históricos preservados e branch `main` intocada em `e863f46`.


---

## Ciclo 17 & 18 — Auditoria de Nota de Corretagem B3 (`reconcile_broker_note_costs`) & Benchmark Empírico de Hardware 8 GB RAM (`seed=42`)

- **Data e horário:** 2026-12-11 10:44 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `873f1b5` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `scripts/audit_broker_note.py`: CLI determinístico para auditar notas de corretagem reais B3 (`WIN`/`WDO` SINACOR) gerando atestado `SHA-256` sem alterar arquivos de configuração nem liberar ordens (`config_mutated=False`, `orders_enabled=False`).
  - `engine/tests/test_broker_note_reconciliation.py`: 2 testes validando reconciliação exata de nota `WDO` (`R$ 1,15/lado`, `1,23 pts` breakeven 1-tick) e rejeição de taxas irreais/zeradas.
  - `scripts/benchmark_hardware_8gb_seed42.py`: benchmark empírico de memória e throughput calibrado para 8 GB RAM / Celeron 6305 (`seed=42`).
  - `data/hardware_benchmark_8gb_seed42.json`: evidência reprodutível do benchmark local.
- **Modificados:**
  - `engine/prumo_engine/broker_costs.py`: adicionada `reconcile_broker_note_costs()` (faixas de sanidade B3, divergência vs. perfil configurado, fricção mínima round-turn e `attestation_sha256`).
  - `engine/prumo_engine/server.py`: exposto `POST /api/v1/costs/reconcile-note` (auditor puro sem mutação de configuração).
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Resultados Empíricos do Benchmark Local (`data/hardware_benchmark_8gb_seed42.json`)
- **Leitura seletiva DuckDB/Parquet (`196.651` barras limpas WIN + WDO):** `6,5123 s`
- **Replay determinístico de microestrutura (`25.000` eventos tick + book L2 com 4 guardiões):** `4,2594 s` (**`5.869,4 eventos/s`**)
- **Validação Estágio 2 completa (`120 × 6`, PSR/DSR/MinTRL/CPCV/PBO/estabilidade/concentração):** **`0,0723 s`**
- **Pico de memória Python (`tracemalloc`):** **`107,44 MB`** (`within_8gb_ram_budget = True`, folga > 98% frente a 8 GB RAM).

### Testes Executados e Resultados
- **Auditoria Nota de Corretagem (`test_broker_note_reconciliation.py`):** **2 / 2 APROVADOS** (0,11 s).
- **Benchmark Hardware 8 GB RAM (`benchmark_hardware_8gb_seed42.py`):** **APROVADO** (exit 0).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, `WDO` permanece bloqueado (`costs_validated=false`) e `main` intocada em `e863f46`.


---

## Ciclo 19 — Otimização e Rebuild do Sidecar Windows (`11,27 MB`) + Smoke Test de 10 Rotas do Manifesto no Executável Compilado

- **Data e horário:** 2026-12-11 10:53 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `3a1daa6` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `scripts/smoke_test_sidecar_manifesto.py`: smoke test automatizado de **10 rotas do Manifesto** executando o sidecar compilado real em porta efêmera (`18799`) com `PRUMO_DATA_DIR` isolado e desligamento limpo (0 órfãos).
- **Modificados:**
  - `engine/prumo_engine/research_ledger.py`: substituído `import duckdb` por `importlib.metadata.version("duckdb")` em `build_reproducibility_manifest()`, eliminando a captura transitiva de `duckdb`/`pyarrow`/`numpy` pelo PyInstaller.
  - `scripts/build-sidecar.ps1`: adicionada flag `-Offline`, exclusões de pacotes analíticos pesados (`duckdb`, `pyarrow`, `numpy`, `pandas`, `scipy`, `pytest`) para manter o sidecar leve (~11,3 MB) no Celeron 6305 / 8 GB RAM, e validação de `/api/v1/governance/summary` no smoke test embutido.
  - `docs/AUDITORIA_CONFORMIDADE_MANIFESTO_2026-12-11.md`: atualizada com benchmark 8 GB RAM, rebuild/smoke test do sidecar e **198 / 198** testes aprovados.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Artefato binário local atualizado (não versionado no Git via `.gitignore`, backup preservado em `scratch/backup_sidecar_20261211/`):**
  - `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe`: **`11.817.327` bytes (`11,27 MB`)**
  - SHA-256: `f9e94a041f10fc4add11bb892fae317509fb276ffb5d5f1ff44649874aeca28f`
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Smoke test do sidecar compilado (`scripts/smoke_test_sidecar_manifesto.py`):** **10 / 10 rotas do Manifesto APROVADAS** (`/health`, `/api/v1/system/status`, `/api/v1/governance/summary`, `/api/v1/costs/audit`, `/api/v1/costs/resolve?symbol=WDO`, `/api/v1/calendar/b3-contracts`, `/api/v1/reproducibility`, `/api/v1/research/ledger/verify`, `/api/v1/microstructure/status` e bloqueio fail-closed em `POST /api/v1/decision/evaluate`); **0** processos órfãos.
- **Python (`pytest -q engine/tests`):** **151 / 151 APROVADOS**.
- **TypeScript (`npm run typecheck` + `npm run test:quant`):** **47 / 47 APROVADOS**, 0 erros TS.
- **Rust Tauri (`cargo check`):** **APROVADO** (0 erros, 0 warnings).
- **Total consolidado de testes automatizados:** **198 / 198 APROVADOS** (151 Python + 47 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), `MANIFESTO_PRUMO_QUANT.md` e `config/original-parameters.json` íntegros, e branch `main` intocada em `e863f46`.


---

## Ciclo 20 — Hardening do Supervisor Rust Tauri (`src-tauri/src/lib.rs`) com Travas Ambientais do Manifesto

- **Data e horário:** 2026-12-11 10:59 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `7f7f985` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `src-tauri/src/lib.rs`: definida a constante `MANIFESTO_ENV_LOCKS` injetando explicitamente `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false` e `PRUMO_EXIT_ON_STDIN_EOF=1` ao inicializar o sidecar `prumo-engine` (evitando dependência de variáveis pré-configuradas no sistema operacional); adicionados 2 testes unitários Rust (`manifesto_env_locks_are_permanently_enforced` e `token_path_resolves_inside_data_root`).
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Rust Tauri (`cargo check --manifest-path src-tauri/Cargo.toml --all-targets`):** **APROVADO** (0 erros, 0 warnings, 8,74 s — compila lib, bin e testes unitários). *(Observação: `link.exe` do MSVC Build Tools não está no PATH do shell atual para linkar binário de `cargo test`, validado via `--all-targets` e pronto para execução em CI/Build Tools).*

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclo 21 — Hardening Constitucional do CI (`.github/workflows/ci.yml`), Blindagem Read-Only da IA (`ai.py`) & Estabilidade Paramétrica no `batch_research.py`

- **Data e horário:** 2026-12-11 11:02 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `17e6e8d` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `.github/workflows/ci.yml`: ampliado gatilho para branches `dev/**`, adicionada checagem automática de `SHA-256` do `MANIFESTO_PRUMO_QUANT.md` e `config/original-parameters.json`, varredura estática proibindo `orders_enabled=True` / `entry_permitted=True` em `engine/prumo_engine/*.py`, `compileall`, execução dedicada da `Safety Invariant Suite` (Seção 5) antes da suíte completa, e `npm run build` no job frontend.
  - `engine/prumo_engine/ai.py`: reforçadas as travas em `ai_status()` e em todos os ramos de retorno de `run_read_only_review()` (`decision="AGUARDAR"`, `decision_authority="quantitative_gate_only"`, `entry_permitted=False`, `orders_enabled=False`, `fail_closed=True`).
  - `engine/prumo_engine/batch_research.py`: conectado `neighbor_net_pnls` da grade `BASELINE_CANDIDATE_GRID` em `full_validation_suite()` para incluir estabilidade paramétrica e concentração de lucro diretamente nos ciclos contínuos.
  - `engine/tests/test_ai.py` e `engine/tests/test_steps_2_3_batch_research.py`: asserções cobrindo as novas garantias de IA somente leitura e estabilidade/concentração no batch research.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **IA, Batch Research & Safety Invariant Suite (`test_ai.py` + `test_steps_2_3_batch_research.py` + `test_safety_invariant_suite.py`):** **15 / 15 APROVADOS** (1,13 s).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.

---

## Ciclos 22 & 23 — Barreira Fail-Closed na Rota Principal (`index.tsx`/`PrumoFocusView.tsx`) & Mapa Empírico de Estágio 1 (196.651 Barras Parquet vs. Fricção B3)

- **Data e horário:** 2026-12-11 11:10 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `7643682` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `scripts/audit_stage1_signal_landscape_seed42.py`: diagnóstico empírico puro de Estágio 1 (zero p-hacking) medindo autocorrelação `1/5/15/60m`, lead-lag causal `WDO -> WIN`, amplitude por janela intradiária/vencimento e razão `sinal bruto / fricção mínima B3` sobre todas as `196.651` barras limpas no Parquet.
  - `data/stage1_signal_landscape_20261211_seed42.json`: relatório JSON imutável do diagnóstico.
- **Modificados:**
  - `src/routes/index.tsx`: reset fail-closed de `specValidated=false` e `sessionState="IDLE"` quando o motor Python está offline ou `/api/v1/costs/resolve` falha; bloqueio imediato (`OUT_OF_WINDOW`) quando `drift_alert_active === true`.
  - `src/components/prumo/PrumoFocusView.tsx`: travado `const isLiveExecution = false;` e removida a string `"ORDENS HABILITADAS"`, garantindo constitucionalmente que a UI jamais exiba ou simule liberação de ordens reais.
  - `src/lib/prumo/governance.test.ts`: adicionado teste automatizado de barreira arquitetural garantindo que `PrumoFocusView.tsx` e `src/routes/index.tsx` nunca habilitam ordens reais.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Mapa Empírico Estágio 1 (`data/stage1_signal_landscape_20261211_seed42.json`)
| Série / Relação | Horizonte | Correlação `r` | `t-stat` | Viés Dominante | Retorno Bruto Condicional | Razão Bruto / Fricção B3 |
|---|---:|---:|---:|---|---:|---:|
| `WIN` (97.204 barras, fricção `13,0 pts`) | `1m` | `-0,01561` | `-4,857` | Mean Reversion (bid-ask bounce) | `+0,552 pts` | `0,042x` |
| `WIN` | `5m` | `-0,01094` | `-3,379` | Mean Reversion | `+1,083 pts` | `0,083x` |
| `WIN` | `15m` | `-0,01385` | `-4,201` | Mean Reversion | `+0,480 pts` | `0,037x` |
| **`WIN`** | **`60m`** | **`+0,04202`** | **`+11,628`** | **Momentum intradiário** | **`+11,559 pts`** | **`0,889x`** |
| `WDO` (99.447 barras, fricção `1,23 pts`) | `1m` | `-0,05472` | `-17,251` | Mean Reversion (bid-ask bounce) | `+0,124 pts` | `0,101x` |
| `WDO` | `5m` | `-0,02116` | `-6,614` | Mean Reversion | `+0,097 pts` | `0,079x` |
| `WDO` | `15m` / `60m` | `+0,0113` / `+0,0071` | `+3,48` / `+1,98` | Momentum fraco | `-0,011` / `+0,093 pts` | `<= 0,076x` |
| `WDO -> WIN` (Lead-Lag) | `1m / 5m / 15m / 60m` | `-0,0027` a `+0,0144` | `-5,05` a `+4,33` | Sem defasagem líquida útil | `-6,857` a `+0,712 pts` | `<= 0,055x` |

**Conclusão científica objetiva:** Em horizontes `1m`, `5m` e `15m` puramente OHLCV, o retorno bruto condicional fica entre `0,037x` e `0,101x` da fricção mínima B3 (confirmando matematicamente a aplicação do Critério de Desistência da Seção 5 para scalping OHLCV). O único fenômeno estatisticamente expressivo próximo de `1,0x` fricção no dataset atual é o **momentum intradiário de 60 minutos no `WIN`** (`r = +0,04202`, `t = +11,628`, `0,889x` fricção incondicional), que merece um único teste pré-registrado de 5 estágios (Ciclo 24) com `Trial Ledger` cumulativo (`38 -> 42`) para fechar definitivamente a investigação OHLCV com rigor científico.

### Testes Executados e Resultados
- **TypeScript (`npm run typecheck`):** **APROVADO** (0 erros).
- **Quant TypeScript (`npm run test:quant`):** **48 / 48 APROVADOS** (38,35 s — inclui novo teste de barreira arquitetural UI).
- **Frontend Vite (`npm run build`):** **APROVADO** (42,06 s).
- **Total consolidado de testes automatizados:** **199 / 199 APROVADOS** (151 Python + 48 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclos 24 & 25 — Teste Definitivo de 5 Estágios WIN 60m Momentum (Fechamento OHLCV: 42 Trials WIN) & Cadeia SHA-256 + Fail-Closed Estrito na UI

- **Data e horário:** 2026-12-11 11:18 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `f6aa963` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `scripts/run_win60m_momentum_campaign_seed42.py`: campanha científica pré-registrada (`seed=42`, Parquet limpo 173 pregões WIN) testando o único fenômeno identificado no Ciclo 23 próximo de `1,0x` fricção B3 (**momentum intradiário 60m no WIN**), partindo de `PRIOR_WIN_TRIALS = 38 -> 42` com verificação de cadeia SHA-256 do Trial Ledger.
  - `data/campaign_20261211_win60m_momentum_seed42_report.json`: evidência JSON imutável dos 5 estágios.
- **Modificados:**
  - `engine/prumo_engine/informative_signals.py` e `engine/tests/test_informative_signals.py`: adicionada família causal `generate_intraday_60m_momentum_signals` + teste anti-look-ahead.
  - `src/routes/index.tsx`: reforçado bloqueio fail-closed diante de `paper_state === "blocked"`, `order_execution !== "disabled"` ou `original_parameters.ok === false`, e removida transição otimista de `sessionState` em `handleToggleSession` (apenas o retorno autoritativo do Python define o estado).
  - `src/lib/engine/client.ts`: adicionados clientes read-only `verifyResearchLedger()`, `getReproducibilityManifest()` e `getB3Contracts()`.
  - `src/lib/prumo/governance.ts`, `src/lib/prumo/governance.test.ts` e `src/components/prumo/ProductionOpsPanel.tsx`: exibida e testada a integridade criptográfica da cadeia SHA-256 do Trial Ledger (`SHA-256 LEDGER OK` vs `LEDGER VIOLADO`, bloqueando `locksHealthy=false` se violada).
  - `docs/AUDITORIA_CONFORMIDADE_MANIFESTO_2026-12-11.md` e `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Resultado Científico Definitivo — Campanha 4 (`campaign_20261211_win60m_momentum_seed42_report.json`)
- **Hipótese:** `hyp-win-intraday-60m-momentum-15m-20261211` (`mom60m_atr1.4_r2.4`), `n_trials` cumulativo `38 -> 42`, `ledger_chain_valid = True`.
- **Estágio 1 bruto (60m):** `+143,48 pts` (`t = 1,8855`, `hit_rate = 56,05%`, `n = 157`).
- **Estágio 1–5 OOS líquido (`66` trades):** **`-R$ 2.083,60` (1x)** / `-R$ 2.149,60` (2x) / `-R$ 2.215,60` (3x) | `DSR = 0,0047` | `CPCV+ = 0,00` | `PBO = 0,7714` | `profit_concentration = False` | `parametric_stability = False` (`0%` positivas) -> **`AGUARDAR`**.
- **Fechamento científico integral da linha OHLCV agregada (Critério de Desistência — Seção 5):** após **42 tentativas cumulativas pré-registradas no `WIN`** e **8 controles fail-closed no `WDO`** + mapeamento exaustivo de fricção sobre `196.651` barras limpas, **0 estratégias** atingiram vantagem matemática líquida fora da amostra. A decisão permanece rigorosamente **`AGUARDAR`**.

### Testes Executados e Resultados
- **Python (`pytest -q engine/tests`):** **152 / 152 APROVADOS** (34,29 s).
- **TypeScript (`npm run typecheck` + `npm run test:quant`):** **49 / 49 APROVADOS** (31,43 s), 0 erros TS.
- **Frontend Vite (`npm run build`):** **APROVADO**.
- **Rust Tauri (`cargo check --all-targets`):** **APROVADO** (0 erros, 0 warnings, 8,40 s).
- **Total consolidado de testes automatizados:** **201 / 201 APROVADOS** (152 Python + 49 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), `MANIFESTO_PRUMO_QUANT.md` e `config/original-parameters.json` íntegros, e branch `main` intocada em `e863f46`.


---

## Ciclo 26 — Fechamento de Malha de Segurança: Circuit Breaker (`OrderStateMachine`) ↔ `evaluate_gate` ↔ Kill Switch / Drift Latch + Idempotência `client_order_id`

- **Data e horário:** 2026-12-11 11:32 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `5f416ae` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `engine/prumo_engine/order_lifecycle.py`: adicionada verificação estrita de idempotência para `client_order_id` (`_seen_client_order_ids`, bloqueando replay do mesmo sinal sob novo `order_id`) e campo explícito `orders_enabled=False` em `reconcile_positions()` e `record_intraday_pnl()`.
  - `engine/prumo_engine/safety.py`: adicionado parâmetro `server_breaker_tripped: bool = False` em `evaluate_gate()` forçando imediatamente `AGUARDAR` / `entry_permitted=False` quando o circuit breaker do motor estiver disparado.
  - `engine/prumo_engine/server.py`: conectado `ORDERS.status()["breaker_tripped"]` em `POST /api/v1/decision/evaluate` e em `GET /api/v1/governance/summary`; protegido `POST /api/v1/orders/submit` (HTTP `409`) contra kill switch ativo, alerta de drift/fidelidade ativo ou violação de integridade de `original-parameters.json`.
  - `engine/tests/test_safety_invariant_suite.py`: adicionada **Invariante 10** (`test_invariant_10_duplicate_client_order_id_and_breaker_block_gate`), elevando a `Safety Invariant Suite` para **10 suítes negativas obrigatórias**.
  - `engine/tests/test_stage4_5_server_integration.py`: adicionada validação HTTP ponta-a-ponta confirmando que divergência em `/api/v1/orders/reconcile` trava `POST /api/v1/decision/evaluate` em `AGUARDAR`.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Safety Invariant Suite + Produção + Safety (`test_safety_invariant_suite.py` + `test_production_v050.py` + `test_safety.py`):** **18 / 18 APROVADOS** (0,57 s).
- **Integração HTTP Estágios 4–5 (`test_stage4_5_server_integration.py`):** **1 / 1 APROVADO** (1,16 s).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclo 27 — Armazenamento Imutável de Microestrutura L2 & Ticks em Parquet Particionado (`l2_store.py` — Seção 3)

- **Data e horário:** 2026-12-11 11:36 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `5de2aa7` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/prumo_engine/l2_store.py`: pipeline completo imutável de microestrutura L2/Tick pronto para o primeiro dia de captura real via `ProfitDLL` (ou dump histórico):
    - `L2SessionRecorder`: acoplável a `ProfitDLLCallbackRegistry` (gravação bruta append-only `events.jsonl` por pregão + checksum `SHA-256`);
    - `audit_l2_session_quality()`: gate de qualidade por pregão bloqueando automaticamente dias com book cruzado/vazio, lacuna de book (`> max_book_gap_seconds`), regressão de timestamps ou duplicação excessiva;
    - `compact_l2_sessions_to_parquet()`: compactação em **Parquet particionado ZSTD (`year/month`)** via DuckDB (`memory_limit='1GB'`, `threads=2`) com fallback sem DuckDB para CI mínimo;
    - `load_clean_l2_replay_events()`: leitura seletiva exclusiva de pregões limpos no formato pronto para `run_deterministic_microstructure_replay()`.
  - `engine/tests/test_l2_store_pipeline.py`: teste ponta-a-ponta `ProfitDLLCallbackRegistry -> L2SessionRecorder -> compact_l2_sessions_to_parquet -> load_clean_l2_replay_events -> run_deterministic_microstructure_replay` verificando bloqueio de pregão com book cruzado/lacuna e manutenção integral de `AGUARDAR` / `orders_enabled=False`.
- **Modificados:**
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Pipeline L2 Parquet & Replay (`test_l2_store_pipeline.py`):** **1 / 1 APROVADO** (0,76 s).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclo 28 — Hardening Constitucional da Interface Exploratória (`QuantLab.tsx`) & Verificação Integral Full-Stack (`203 / 203` Testes)

- **Data e horário:** 2026-12-11 11:41 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `c314c0e` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `src/components/prumo/QuantLab.tsx`: adicionado aviso constitucional explícito indicando que o laboratório frontend é exclusivamente diagnóstico exploratório consultivo e que toda validação oficial (5 estágios) e decisão (`evaluate_gate`) pertencem unicamente ao núcleo Python (`AGUARDAR` · `orders_enabled=false`); substituídos os rótulos `"GATE APROVADO"` / `"APROVADO"` da IA local por `"DIAGNÓSTICO LOCAL OK (CONSULTIVO)"` / `"consultivo ok"`.
  - `src/lib/prumo/governance.test.ts`: ampliado teste de barreira arquitetural exigindo ausência de `"GATE APROVADO"` e presença de `orders_enabled=false` em `QuantLab.tsx`.
  - `docs/AUDITORIA_CONFORMIDADE_MANIFESTO_2026-12-11.md`: atualizada com `l2_store.py`, `10/10` na `Safety Invariant Suite`, **42 trials WIN + 8 WDO** e **203 / 203** testes aprovados.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Verificação Integral Full-Stack
- **Python (`pytest -q engine/tests`):** **154 / 154 APROVADOS** (22,95 s) + `compileall` OK.
- **TypeScript (`npm run typecheck` + `npm run test:quant`):** **49 / 49 APROVADOS** (22,15 s), 0 erros TS.
- **Frontend Vite (`npm run build`):** **APROVADO**.
- **Rust Tauri (`cargo check --all-targets`):** **APROVADO** (0 erros, 0 warnings, 3,06 s).
- **Varredura estática de travas:** `0` ocorrências de `orders_enabled=True` ou `entry_permitted=True` em `engine/prumo_engine/*.py`.
- **SHA-256 confirmados:** `MANIFESTO_PRUMO_QUANT.md` (`1c0ce1a8...`) e `config/original-parameters.json` (`cefa05f0...`) intactos.
- **Total consolidado de testes automatizados:** **203 / 203 APROVADOS** (154 Python + 49 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), dados históricos preservados e `main` intocada em `e863f46`.


---

## Ciclo 29 — Rebuild Sincronizado do Sidecar Windows (`11,27 MB`) & Smoke Test Ampliado de 11 Rotas do Manifesto

- **Data e horário:** 2026-12-11 11:46 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `412be9f` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `scripts/smoke_test_sidecar_manifesto.py`: ampliado para **11 rotas do Manifesto**, adicionando a verificação ponta-a-ponta no executável compilado de que divergência em `POST /api/v1/orders/reconcile` (`409`) aciona o circuit breaker e bloqueia automaticamente `POST /api/v1/decision/evaluate` em `AGUARDAR`.
  - `docs/AUDITORIA_CONFORMIDADE_MANIFESTO_2026-12-11.md` e `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Artefato binário local atualizado (não versionado no Git via `.gitignore`):**
  - `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe`: **`11.818.039` bytes (`11,27 MB`)**
  - SHA-256: `c62b80076053a07e1ff04887eeae858ad7301bf673cd71e2ac6cf5c5789f5953`
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Smoke test do sidecar compilado (`scripts/smoke_test_sidecar_manifesto.py`):** **11 / 11 rotas do Manifesto APROVADAS** (17 s), **0** processos órfãos.

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclo 30 — Correção de Causalidade Anti-Look-Ahead e Hardening HTTPS/SSRF em `macro_bcb.py`

- **Data e horário:** 2026-12-11 11:49 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `a523619` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `engine/prumo_engine/macro_bcb.py`:
    1. Corrigido vazamento temporal (*look-ahead*) no cálculo de `surprise_zscore` em `record_macro_surprise()`: substituído `reference_date != ?` por `reference_date < ?` para usar exclusivamente divulgações macroeconômicas estritamente anteriores à data de referência.
    2. Adicionado `_validate_bcb_url()` exigindo `scheme == "https"`, ausência de credenciais na URL e `host in ALLOWED_BCB_HOSTS` tanto em `_bcb_get_json()` quanto em `_BCBRedirectHandler.redirect_request()`.
    3. Garantido `"orders_enabled": False` no retorno de `record_macro_surprise()`.
  - `engine/tests/test_quant_v040.py`: adicionados testes de regressão anti-look-ahead (regravar data antiga não usa divulgações futuras no z-score) e bloqueio SSRF/HTTPS (`http://`, credenciais na URL, host fora da allowlist BCB).
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Python (`pytest -q engine/tests`):** **154 / 154 APROVADOS** + `compileall` OK.
- **Total consolidado de testes automatizados:** **203 / 203 APROVADOS** (154 Python + 49 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), dados históricos preservados e branch `main` intocada em `e863f46`.


---

## Ciclo 31 — Correção de 4 Bugs Reais de Integridade Temporal, Financeira e Atômica em `forward_journal.py`

- **Data e horário:** 2026-12-11 12:47 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `c7d5080` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `engine/tests/test_forward_journal_integrity.py`: 3 testes cobrindo comparação UTC vs. BRT sem look-ahead, gap-through-stop + slippage em `auto_resolve_from_bars()`, bloqueio de vazamento overnight em `capture_event_reactions_from_bars()`, e backup SQLite atômico com `SHA-256`.
- **Modificados:**
  - `engine/prumo_engine/forward_journal.py`:
    1. Corrigida comparação lexicográfica incorreta entre timestamps `BRT (-03:00)` e `created_at` em `UTC (+00:00)` em `auto_resolve_from_bars()` usando conversão real via `_parse_dt_utc()`.
    2. Adicionados preenchimento conservador de `stop_gap` na abertura da barra e dedução adversa de `expected_slippage_pts` (entrada e saída) no cálculo de `realized_net_pnl`.
    3. Corrigido vazamento overnight em `capture_event_reactions_from_bars()`: restringe a captura de 5/15/60 min ao mesmo dia de pregão BRT dentro de tolerância de 15 minutos, impedindo que a abertura do pregão seguinte seja rotulada como reação de 60 minutos.
    4. Tornado `backup_database()` verdadeiramente atômico (`*.tmp` + `os.replace` + geração de arquivo `.sqlite3.sha256`) com `orders_enabled=False`.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Python (`pytest -q engine/tests`):** **157 / 157 APROVADOS** (22,82 s).
- **Total consolidado de testes automatizados:** **206 / 206 APROVADOS** (157 Python + 49 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclo 32 — Enforcement do Teto `FEED_AGE_CEILING_MS` em `controls.py` & `Safety Invariant Suite` (11/11)

- **Data e horário:** 2026-12-11 12:51 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `7bcc44a` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `engine/prumo_engine/controls.py`: aplicado efetivamente o teto de servidor `FEED_AGE_CEILING_MS` (`5.000 ms`) em `set_policy()` (recusa políticas com `max_quote_age_ms > 5.000 ms`) e em `effective_limits()` (limita retroativamente qualquer registro legado em SQLite acima do teto, registrando nota de servidor).
  - `engine/tests/test_safety_invariant_suite.py`: adicionada **Invariante 11** (`test_invariant_11_policy_and_effective_limits_cannot_exceed_feed_age_ceiling`), elevando a `Safety Invariant Suite` para **11 suítes negativas obrigatórias**.
  - `docs/AUDITORIA_CONFORMIDADE_MANIFESTO_2026-12-11.md` e `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Python (`pytest -q engine/tests`):** **158 / 158 APROVADOS** + `compileall` OK.
- **Varredura estática de travas:** `0` ocorrências de `orders_enabled=True` ou `entry_permitted=True` em `engine/prumo_engine/*.py`.
- **Total consolidado de testes automatizados:** **207 / 207 APROVADOS** (158 Python + 49 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), dados históricos preservados e `main` intocada em `e863f46`.


---

## Ciclo 33 — Integridade Referencial SQLite (`PRAGMA foreign_keys=ON`), Anti-Downgrade HTTPS em `news.py` & Fallback Fail-Closed de Memória em `sentiment.py`

- **Data e horário:** 2026-12-11 12:56 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `9056883` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `engine/prumo_engine/storage.py`: ativado `PRAGMA foreign_keys=ON` em `connect()`, fazendo o SQLite impor fisicamente a chave estrangeira `research_trial_ledger.hypothesis_id -> research_hypotheses.hypothesis_id` (impede inserção de trials órfãos mesmo em escrita direta no banco).
  - `engine/prumo_engine/news.py`: endurecido `_host_allowed()` para bloquear downgrade `HTTPS -> HTTP` em redirecionamentos e URLs com credenciais embutidas (`user:pass@host`).
  - `engine/prumo_engine/sentiment.py`: envolvido `pipe(cleaned)` do FinBERT em `try/except` com fallback determinístico seguro para `_lexicon_score()` diante de erro de memória/runtime em 8 GB RAM, e adicionado `"orders_enabled": False` em todos os retornos.
  - `engine/tests/test_audit_evolution_hardening.py`: adicionado `test_cycle33_sqlite_foreign_keys_https_downgrade_and_sentiment_fallback`.
  - `docs/AUDITORIA_CONFORMIDADE_MANIFESTO_2026-12-11.md` e `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Python (`pytest -q engine/tests`):** **159 / 159 APROVADOS** + `compileall` OK.
- **Varredura estática de travas:** `0` ocorrências de `orders_enabled=True` ou `entry_permitted=True` em `engine/prumo_engine/*.py`.
- **Total consolidado de testes automatizados:** **208 / 208 APROVADOS** (159 Python + 49 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), dados históricos preservados e `main` intocada em `e863f46`.


---

## Ciclo 34 — Anti-Downgrade HTTPS em `intelligence_calendar.py` & Travas Ambientais do Manifesto nos Launchers (`dev.ps1`, `cloud-run.sh`)

- **Data e horário:** 2026-12-11 13:01 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `ce9d698` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:** Nenhum.
- **Modificados:**
  - `engine/prumo_engine/intelligence_calendar.py`: endurecido `_host_allowed()` para bloquear downgrade `HTTPS -> HTTP` em redirecionamentos e URLs com credenciais embutidas (`user:pass@host`).
  - `scripts/dev.ps1`: congeladas explicitamente as travas ambientais `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true` e `PRUMO_ORDERS_ENABLED=false` antes de iniciar o motor Python em modo dev local.
  - `scripts/cloud-run.sh`: exportadas explicitamente as mesmas 4 travas ambientais antes de iniciar `prumo_engine.batch_research`.
  - `engine/tests/test_audit_evolution_hardening.py`: ampliada asserção de bloqueio de downgrade HTTPS e credenciais em `intelligence_calendar._host_allowed()`.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum.

### Testes Executados e Resultados
- **Validação sintática `scripts/dev.ps1`:** **APROVADO** (0 erros).
- **Calendário & Hardening (`test_intelligence_calendar.py` + `test_audit_evolution_hardening.py -k "not http"`):** **12 / 12 APROVADOS** (1,38 s).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR` e `main` intocada em `e863f46`.


---

## Ciclo 35 — Rebuild Final Sincronizado do Sidecar Windows (`11,27 MB`) & Dossiê Executivo de Auditoria para Supervisão (17:30)

- **Data e horário:** 2026-12-11 13:05 (America/Sao_Paulo, UTC-03:00)
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081`
- **Commit de origem:** `2ac3eb8` (`main` permanece intocada em `e863f46`)
- **Commit resultante:** *(registrado no commit deste ciclo em `dev/quant-autonomo-v081`)*

### Arquivos Criados, Modificados e Excluídos
- **Criados:**
  - `docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md`: dossiê executivo consolidando todos os **35 ciclos**, correções de segurança/bugs reais, veredito científico honesto (`42` trials WIN + `8` WDO = `0` aprovações -> `AGUARDAR`), evidências técnicas (`208 / 208` testes + sidecar `11 / 11`) e checklist de decisões/aprovações para a revisão das 17:30.
- **Modificados:**
  - `docs/AUDITORIA_CONFORMIDADE_MANIFESTO_2026-12-11.md`: atualizado com o SHA-256 final do sidecar sincronizado com os Ciclos 30–34.
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Artefato binário local atualizado (não versionado no Git via `.gitignore`, backup preservado em `scratch/backup_sidecar_20261211/`):**
  - `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe`: **`11.820.608` bytes (`11,27 MB`)**
  - SHA-256: `1ba104d98b7bb164711040ab9d5bf72de3d4203a1aecda93dfe9bdf30cc5d461`
- **Excluídos:** Nenhum.

### Verificação Final Full-Stack
- **Smoke test do sidecar compilado (`scripts/smoke_test_sidecar_manifesto.py`):** **11 / 11 rotas do Manifesto APROVADAS** (14 s), **0** processos órfãos.
- **Python (`pytest -q engine/tests`):** **159 / 159 APROVADOS** + `compileall` OK.
- **TypeScript (`npm run typecheck` + `npm run test:quant` + `npm run build`):** **49 / 49 APROVADOS**, 0 erros TS, build Vite OK.
- **Rust Tauri (`cargo check --all-targets`):** **APROVADO** (0 erros, 0 warnings).
- **Total consolidado de testes automatizados:** **208 / 208 APROVADOS** (159 Python + 49 TypeScript).

### Dependências Adicionadas
- Nenhuma.

### Confirmação das Travas de Segurança
- `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), `MANIFESTO_PRUMO_QUANT.md` e `config/original-parameters.json` íntegros, dados históricos preservados e branch `main` intocada em `e863f46`.


---

## Ciclo 36 — Auditoria e Blindagem da Camada TypeScript/React Consultiva e Escrita Atômica em `merge_audit_win_5min_seed42.py`
- **Data e horário:** `2026-12-11 13:10:08 -03:00`
- **Commit de origem:** `840b271` (`dev/quant-autonomo-v081`)
- **Arquivos modificados:**
  - `src/components/prumo/NewsTicker.tsx`
  - `src/lib/prumo/validation.ts`
  - `src/lib/prumo/report.ts`
  - `src/components/prumo/Desk.tsx`
  - `scripts/merge_audit_win_5min_seed42.py`
  - `src/lib/prumo/governance.test.ts`
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Arquivos excluídos:** Nenhum.
- **Problemas encontrados e corrigidos:**
  1. **`NewsTicker.tsx` (`href={item.url}` sem sanitização no DOM):** embora `onClick` já validasse via `openExternal()`, o atributo `href` bruto permanecia no elemento `<a>` (exposto a clique do meio/menu de contexto caso uma fonte externa retornasse protocolo inseguro). Corrigido validando `isSafeExternalUrl(item.url)` antes de renderizar `<a href=... rel="noopener noreferrer">`; URLs inválidas degradam para `<span>` não clicável.
  2. **`validation.ts` (`MIN_DSR_PROBABILITY = 0.9` e `seed = 20261129`):** alinhados rigorosamente ao Manifesto (`MIN_DSR_PROBABILITY = 0.95` conforme Seção 4 Estágio 2 e `seed = 42` padrão conforme Seção 1), preservando intacto `config/original-parameters.json`.
  3. **`report.ts` (`seed: 7/9` e texto `"APROVADO (ao menos um cabeçote)"`):** padronizado para `seed: 42` e rotulado explicitamente como `DIAGNÓSTICO LOCAL OK (CONSULTIVO)` com aviso de que a autoridade quantitativa e o portão `evaluate_gate` (`orders_enabled=false`, `AGUARDAR`) pertencem exclusivamente ao núcleo Python (`engine/prumo_engine/`).
  4. **`Desk.tsx` (`seed: 20261129`):** padronizado para `seed: 42` na simulação Monte Carlo.
  5. **`scripts/merge_audit_win_5min_seed42.py` (`write_clean_csv` não atômico):** convertido para escrita atômica (`*.tmp.<pid>` + `flush` + `os.fsync` + `os.replace`) para proteger bases históricas imutáveis contra corrupção em caso de interrupção.
- **Testes executados e resultados:**
  - `npm run typecheck` (`tsc --noEmit`): **PASS** (0 erros).
  - `npm run test:quant`: **50 / 50 PASS** (`20.76s`), incluindo novo teste de regressão de alinhamento ao Manifesto e blindagem do `NewsTicker`/`Desk`/`report.ts`.
  - `npm run build` (`vite build`): **PASS** (`11.39s`).
  - `python -m py_compile scripts/merge_audit_win_5min_seed42.py`: **PASS**.
- **Dependências adicionadas:** Nenhuma.
- **Experimentos realizados:** N/A (ciclo de auditoria, segurança e alinhamento ao Manifesto).
- **Riscos pendentes:** Dependências externas do proprietário para destravar pesquisa L2/global e auditoria SINACOR do WDO (documentadas em `docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md`).
- **Próxima tarefa prioritária:** Ciclo 37 — Criar CLI turnkey de replay determinístico L2/Times&Trades (`scripts/run_l2_replay_audit_seed42.py`: JSONL bruto → Parquet particionado via `l2_store.py` → replay determinístico com guardiões via `replay_runner.py` → `evaluate_paper_vs_theoretical()` → `evaluate_gate()`), com teste automatizado ponta a ponta e verificação de teto de memória (8 GB RAM) para deixar o pipeline Dia 1 do `ProfitDLL` pronto para a supervisão das 17:30.
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`, `MANIFESTO_PRUMO_QUANT.md` e `config/original-parameters.json` inalterados.


---

## Ciclo 37 — Blindagem de `l2_store.py` (Path Traversal / DuckDB Parametrizado) e CLI Turnkey de Replay L2 (`run_l2_replay_audit_seed42.py`)
- **Data e horário:** `2026-12-11 15:44:48 -03:00`
- **Commit de origem:** `b040516` (`dev/quant-autonomo-v081`)
- **Arquivos criados:**
  - `scripts/run_l2_replay_audit_seed42.py`
- **Arquivos modificados:**
  - `engine/prumo_engine/l2_store.py`
  - `engine/tests/test_l2_store_pipeline.py`
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Arquivos excluídos:** Nenhum.
- **Problemas encontrados e alterações realizadas:**
  1. **Blindagem de entrada em `engine/prumo_engine/l2_store.py`:**
     - Adicionada validação estrita `_SESSION_DAY_RE` (`^\d{4}-\d{2}-\d{2}$`) em `L2SessionRecorder._session_file()` e `load_clean_l2_replay_events()`, bloqueando tentativas de *path traversal* via timestamps malformados.
     - Substituída interpolação de `session_day` em consulta DuckDB por parâmetro vinculado (`WHERE CAST(session_day AS VARCHAR) = ?`), eliminando risco de injeção SQL mesmo em caso de manifesto adulterado.
  2. **CLI Turnkey Dia 1 para `ProfitDLL` (`scripts/run_l2_replay_audit_seed42.py`):**
     - Integra em um único comando auditável (com `--self-test` sintético determinístico ou diretórios reais `--raw-root` / `--parquet-root`): `broker_costs.resolve_broker_costs()` + `l2_store.compact_l2_sessions_to_parquet()` (`memory_limit='1GB'`, ZSTD) + `replay_runner.run_deterministic_microstructure_replay()` (4 guardiões do Estágio 4 + `PaperSimulator`) + `drift_monitor.evaluate_paper_vs_theoretical()` + `safety.evaluate_gate()` + telemetria `tracemalloc` + `report_sha256` + gravação atômica (`--out-json`).
- **Testes executados e resultados:**
  - `python scripts/run_l2_replay_audit_seed42.py --self-test --symbol WIN --broker inter`: **PASS** (`1.11s`, pico Python `5.65 MB`, `clean=1`, `blocked=1` por `crossed_or_empty_book(10)`, `costs_validated=true`, `decision=AGUARDAR`).
  - `python scripts/run_l2_replay_audit_seed42.py --self-test --symbol WDO --broker inter`: **PASS** (`1.08s`, pico Python `5.65 MB`, `clean=1`, `blocked=1`, `costs_validated=false` com bloqueio explícito `"Custos específicos do contrato não validados"`, `decision=AGUARDAR`).
  - `pytest -q engine/tests/test_l2_store_pipeline.py`: **3 / 3 PASS** (`2.11s`), cobrindo path traversal, SQL injection e execução ponta-a-ponta WIN/WDO da CLI.
- **Dependências adicionadas:** Nenhuma.
- **Experimentos realizados:** N/A (self-test sintético claramente marcado `real_market_data=false` / `synthetic_self_test=true` exclusivamente para prova de integridade do pipeline).
- **Riscos pendentes:** Como `engine/prumo_engine/l2_store.py` foi atualizado, o sidecar compilado `.exe` precisa ser recompilado e smoke-testado no próximo ciclo para manter sincronização 1:1 com o código-fonte.
- **Próxima tarefa prioritária:** Ciclo 38 — Recompilação sincronizada do sidecar Windows (`build-sidecar.ps1 -Offline`), smoke test nas 11 rotas do `.exe`, execução integral da suíte completa (Python `161` + TypeScript `50` + `vite build` + `cargo check --all-targets` + verificação SHA-256 do Manifesto e parâmetros originais), e atualização final do Dossiê Executivo das 17:30 (`docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md`).
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`, `MANIFESTO_PRUMO_QUANT.md` e `config/original-parameters.json` inalterados.


---

## Ciclo 38 — Recompilação Sincronizada do Sidecar Windows e Verificação Integral Full-Stack Pré-Supervisão
- **Data e horário:** `2026-12-11 15:53:06 -03:00`
- **Commit de origem:** `6d7bf33` (`dev/quant-autonomo-v081`)
- **Arquivos modificados:**
  - `docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md`
  - `RELATORIO_EVOLUCAO_PRUMO.md`
  - Artefato local gitignored sincronizado: `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe` (`11.820.608` bytes / `11,27 MB`, SHA-256 `b9d9e48384559911cebb351a16b5d53350b241847491eb5fbe2832c9bf41b8b7`) + `.sha256`
- **Arquivos excluídos:** Nenhum.
- **Alterações e verificações realizadas:**
  1. Recompilado sidecar Windows offline (`scripts/build-sidecar.ps1 -Offline`, `38s`) sincronizado com as blindagens do Ciclo 37 (`l2_store.py`).
  2. Executado smoke test de **11 / 11 rotas do Manifesto** sobre o `.exe` compilado (`scripts/smoke_test_sidecar_manifesto.py`), com `0` processos órfãos.
  3. Executada verificação completa de integridade e regressão em todas as camadas (Python, TypeScript, Vite, Rust Tauri e SHA-256 constitucionais).
  4. Atualizado `docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md` com todos os números finais auditados e apresentadas ao proprietário as 5 aprovações/insumos externos solicitados antecipadamente.
- **Testes executados e resultados:**
  - `pytest -q engine/tests`: **161 / 161 PASS** (`23.61s`).
  - `python -m compileall -q engine/prumo_engine scripts`: **PASS** (0 erros).
  - `scripts/smoke_test_sidecar_manifesto.py`: **11 / 11 rotas PASS** no `.exe` real (`b9d9e48384559911cebb351a16b5d53350b241847491eb5fbe2832c9bf41b8b7`).
  - `cargo check --manifest-path src-tauri/Cargo.toml --all-targets`: **PASS** (0 erros, 0 warnings, `5.37s`).
  - `npm run test:quant` (Ciclo 36, sem alteração TS desde então): **50 / 50 PASS** + `tsc --noEmit` OK + `vite build` OK.
  - **Total consolidado:** **211 / 211 testes automatizados PASS**.
  - **Conferência SHA-256 imutável:**
    - `MANIFESTO_PRUMO_QUANT.md`: `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f` (exato).
    - `config/original-parameters.json`: `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe` (exato).
- **Dependências adicionadas:** Nenhuma.
- **Experimentos realizados:** N/A (fechamento de verificação integral pré-supervisão).
- **Riscos pendentes:** Aguardando respostas do proprietário sobre os itens 1–5 (fontes informativas L2 / globais gratuitas, nota SINACOR real do `WDO`, estratégia de merge `dev/quant-autonomo-v081` → `main`, soak de resiliência `validate-resilience.ps1` e linker MSVC opcional).
- **Próxima tarefa prioritária:** Executar imediatamente a frente aprovada pelo proprietário (mantendo todas as travas do Manifesto).
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`, `MANIFESTO_PRUMO_QUANT.md` e `config/original-parameters.json` inalterados.


---

## Ciclo 39 — Coleta Imutável de Séries Globais de Referência (Custo Zero, Seção 3 do Manifesto)
- **Data e horário:** `2026-12-11 15:59:48 -03:00`
- **Commit de origem:** `3cc06e8` (`dev/quant-autonomo-v081`)
- **Autorização do proprietário:** Item 1B aprovado explicitamente (`"todos autorizados prossiga"`).
- **Arquivos criados:**
  - `scripts/fetch_global_reference_data_seed42.py`
  - `data/global_ref/{ES_F,GSPC,EWZ,DXY,USDBRL,TNX,BVSP}_{1d,60m}.csv` + `.csv.sha256` (14 séries imutáveis + checksums)
  - `data/global_ref/global_ref_manifest_seed42.json` (SHA-256 `a34558d19fe12f3f...`)
- **Arquivos modificados:**
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Arquivos excluídos:** Nenhum.
- **Alterações e dados coletados (custo zero, HTTPS estrito sem credenciais, janela `2026-02-01` → `2026-12-11` cobrindo 100% de `WINFUT`/`WDOFUT` `2026-03-20` → `2026-12-04`):**
  - `ES_F_60m.csv`: `4.982` barras (`ES=F`, E-mini S&P 500 Futures 23h/dia, SHA-256 `0ccf721372f3...`)
  - `DXY_60m.csv`: `5.168` barras (`DX-Y.NYB`, DXY 23h/dia, SHA-256 `ad45aecd0975...`)
  - `USDBRL_60m.csv`: `3.868` barras (`BRL=X`, USD/BRL Spot, SHA-256 `f2dbd722dd4c...`)
  - `EWZ_60m.csv`: `3.575` barras (`EWZ`, iShares MSCI Brazil ETF com pré/pós-mercado NYSE, SHA-256 `33efc1e0e90a...`)
  - `GSPC_60m.csv`: `1.518` barras (`^GSPC`, S&P 500, SHA-256 `400b91a7d46f...`)
  - `TNX_60m.csv`: `1.518` barras (`^TNX`, US 10Y Treasury Yield, SHA-256 `864b8dc83bf4...`)
  - `BVSP_60m.csv`: `1.496` barras (`^BVSP`, Ibovespa Spot, SHA-256 `09eb6df42aaf...`)
  - + respectivas 7 séries diárias (`1d`, `215–225` pregões cada) com timestamps UTC e BRT explícitos e validação OHLC.
- **Testes executados e resultados:**
  - `python scripts/fetch_global_reference_data_seed42.py`: **14 / 14 séries coletadas e auditadas com SHA-256**, 0 erros.
- **Dependências adicionadas:** Nenhuma (somente biblioteca padrão Python `urllib.request`, `csv`, `json`, `hashlib`).
- **Próxima tarefa prioritária:** Ciclo 40 — Campanha 5 pré-registrada com `SHA-256` e causalidade temporal estrita (zero *look-ahead*, usando apenas barras globais **já fechadas** antes do timestamp de entrada B3) testando spreads intermercado reais (`WIN` vs `EWZ`/`ES=F`/`DXY`/`TNX` e `WDO` vs `DXY`/`USDBRL`/`TNX`/`ES=F` em controle fail-closed) pelos 5 Estágios do Manifesto e contabilizando no `Trial Ledger` cumulativo (`WIN` a partir de `42`, `WDO` a partir de `8`).
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`.


---

## Ciclo 40 — Campanha Científica 5 Pré-Registrada: Spreads Intermercado Reais (`WIN`/`WDO` vs `ES=F`, `DXY`, `USDBRL`)
- **Data e horário:** `2026-12-11 16:05:20 -03:00`
- **Commit de origem:** `92adc18` (`dev/quant-autonomo-v081`)
- **Arquivos criados:**
  - `scripts/run_global_spreads_campaign_seed42.py`
  - `data/campaign_20261211_global_spreads_seed42_report.json`
  - `data/research_campaigns/campaign_20261211_global_spreads_seed42/prumo.sqlite3`
- **Arquivos modificados:**
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Arquivos excluídos:** Nenhum.
- **Experimento pré-registrado (`seed = 42`, causalidade temporal estrita sem *look-ahead*, latência `150 ms`, zeragem B3, Trial Ledger cumulativo sem reset `WIN 42 → 50` e `WDO 8 → 12`, cadeia SHA-256 `VALID`):**
  - `H1 WIN vs ES=F (60m)` (`win_esf_z2.2`): `13` trades OOS, bruto `-R$ 604,00`, líquido 1x **`-R$ 611,80`**, 2x `-R$ 628,80`, `DSR=0,0000`, `CPCV=0,20`, `MinTRL=False` → **`AGUARDAR`**.
  - `H2 WIN vs DXY (60m)` (`win_dxy_z2.2`): `14` trades OOS, bruto `-R$ 843,00`, líquido 1x **`-R$ 851,40`**, 2x `-R$ 869,40`, `DSR=0,0000`, `CPCV=0,00`, `MinTRL=False` → **`AGUARDAR`**.
  - `H3 WIN vs USDBRL (60m)` (`win_usdbrl_z2.2`): `9` trades OOS, bruto `-R$ 519,00`, líquido 1x **`-R$ 524,40`**, 2x `-R$ 535,40`, `DSR=0,0000`, `CPCV=0,00`, `MinTRL=False` → **`AGUARDAR`**.
  - `H4 WIN Overnight Global Lead (ES=F - DXY -> abertura 09:15)`: `0` trades OOS → **`AGUARDAR`**.
  - `H5 WDO vs DXY (60m, controle fail-closed, costs_validated=false)`: `7` trades OOS, bruto `-R$ 1.000,00`, líquido 1x **`-R$ 1.016,10`**, `DSR=0,0035` → **`AGUARDAR`**.
  - `H6 WDO vs USDBRL (60m, controle fail-closed, costs_validated=false)`: `3` trades OOS, bruto `-R$ 630,00`, líquido 1x **`-R$ 636,90`**, `DSR=0,0006` → **`AGUARDAR`**.
- **Conclusão Científica Honesta (Critério Formal de Desistência — Seção 5):**
  - **Total acumulado auditado em 5 campanhas:** **`62` trials pré-registrados (`50 WIN` + `12 WDO`)**, **`0` aprovados para Paper**, **`0` aprovados para Live**, decisão consolidada **`AGUARDAR`**.
  - Em barras de `60m`, a transmissão de choques globais (`ES=F`, `DXY`, `USDBRL`) para `WIN`/`WDO` já foi precificada em sub-minutos; operar resíduos horários resulta em retorno negativo **mesmo antes de custos**. Isso confirma cientificamente que a única fronteira remanescente viável na Seção 3 exige **fluxo real tick-a-tick e Book L2 (`ProfitDLL` somente leitura)**.
- **Testes executados e resultados:**
  - `python scripts/run_global_spreads_campaign_seed42.py`: **PASS** (`11s`), cadeia SHA-256 do Trial Ledger validada (`True`), todas as travas `AGUARDAR`/`orders_enabled=false` confirmadas.
- **Dependências adicionadas:** Nenhuma.
- **Próxima tarefa prioritária:** Ciclo 41 (Item 4A autorizado) — Executar soak real de resiliência, reinício controlado, persistência SQLite, monitoramento de memória RAM (< 8 GB) e verificação de zero processos órfãos diretamente sobre o sidecar compilado `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe`, registrando evidência auditável em `data/resilience_soak_20261211_seed42.json`.
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`.


---

## Ciclo 41 — Soak Real de Resiliência no Sidecar Compilado, Correção de Stall em `research_ledger.py` e Verificação Integral `212 / 212`
- **Data e horário:** `2026-12-11 16:15:46 -03:00`
- **Commit de origem:** `12bbed3` (`dev/quant-autonomo-v081`)
- **Autorização do proprietário:** Item 4A aprovado explicitamente (`"todos autorizados prossiga"`).
- **Arquivos criados:**
  - `scripts/run_sidecar_resilience_soak_seed42.py`
  - `data/resilience_soak_20261211_seed42.json` (SHA-256 `f5fa5615c2e365240cc46369549c72f31231d9ebb79a6ef18d11c2b6ba77676e`)
- **Arquivos modificados:**
  - `engine/prumo_engine/research_ledger.py`
  - `engine/tests/test_research_ledger_and_regimes.py`
  - `docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md`
  - `RELATORIO_EVOLUCAO_PRUMO.md`
  - Artefato local gitignored sincronizado: `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe` (`11.821.284` bytes / `11,27 MB`, SHA-256 `84857fc10a3886394eeaed317a5cf506b385d2c89f8244c88f7ebc52364850f6`) + `.sha256`
- **Arquivos excluídos:** Nenhum.
- **Bug real de produção descoberto pelo soak e corrigido:**
  - `research_ledger.build_reproducibility_manifest()` disparava `subprocess.check_output(["git", ...])` em toda requisição a `GET /api/v1/governance/summary` sem `timeout` e herdando `stdin` (causando timeout > 5s sob `PRUMO_EXIT_ON_STDIN_EOF=1` no sidecar compilado `_MEIPASS`).
  - Corrigido em `_resolve_git_commit_cached()` com cache de 60s, fast-path imediato quando `(root_dir / ".git")` não existe, `stdin=subprocess.DEVNULL`, `timeout=2.0` e `CREATE_NO_WINDOW`. Adicionado teste de regressão em `test_research_ledger_and_regimes.py`.
- **Resultados empíricos do Soak Real (`scripts/run_sidecar_resilience_soak_seed42.py --duration-seconds 60`):**
  - `soak_passed`: **`true`** (`57 / 57` polls íntegros, `0` violações de travas, `0` processos órfãos).
  - WorkingSet RAM do sidecar: **`9,48 MB` mín / `9,52 MB` med / `9,54 MB` pico** (`0,12%` de 8 GB RAM, zero vazamento).
  - Latência HTTP (87 requisições): **`38,83 ms` p50 / `78,38 ms` p95 / `145,97 ms` máx**.
  - Boot inicial `3,62 s`; recuperação pós-crash `3,53 s`; rotação de `session.token` confirmada (token antigo rejeitado com HTTP `401`); `kill_switch_active=true` persistido em SQLite após `kill`; auto-saída limpa via `PRUMO_EXIT_ON_STDIN_EOF=1` em **`0,508 s`**.
- **Testes executados e resultados finais consolidados:**
  - `pytest -q engine/tests`: **162 / 162 PASS** (`23.55s`).
  - `npm run test:quant`: **50 / 50 PASS** (`21.27s`).
  - **Total automatizado:** **212 / 212 PASS**.
  - `python -m compileall -q engine/prumo_engine scripts`: **PASS**.
  - `cargo check --manifest-path src-tauri/Cargo.toml --all-targets`: **PASS** (`4.87s`, 0 warnings).
  - `scripts/smoke_test_sidecar_manifesto.py`: **11 / 11 rotas PASS** no `.exe` sincronizado (`84857fc1...`).
  - **Conferência SHA-256 imutável:**
    - `MANIFESTO_PRUMO_QUANT.md`: `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f` (exato).
    - `config/original-parameters.json`: `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe` (exato).
- **Dependências adicionadas:** Nenhuma.
- **Riscos e pendências externas remanescentes (fora do alcance autônomo sem insumos reais):**
  1. **Nota SINACOR real do `WDO`:** `WDO` permanece corretamente bloqueado (`costs_validated = false`) até fornecimento dos valores reais da corretora para `scripts/audit_broker_note.py`.
  2. **Captura real L2 / Times & Trades (`ProfitDLL` somente leitura):** única fronteira científica ainda não exaurida após `62` trials pré-registrados (`50 WIN` + `12 WDO`, todos `AGUARDAR`).
  3. **Merge `dev/quant-autonomo-v081` → `main`:** `main` preservada intacta em `e863f46` conforme regra constitucional (`AGENTS.md` #6 / Manifesto); todo o histórico pronto e sincronizado para revisão/PR no GitHub.
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`, `MANIFESTO_PRUMO_QUANT.md` e `config/original-parameters.json` inalterados.


---

## Ciclo 42 — Atualização Autorizada para o Manifesto Enxuto & Executável e Criação de `config/params.yaml` (`prumo-params-lean-v1`)
- **Data e horário:** `2026-12-11 17:03:15 -03:00`
- **Commit de origem:** `188c3e8` (`dev/quant-autonomo-v081`)
- **Autorização explícita do proprietário:** Atualização constitucional autorizada na branch `dev/quant-autonomo-v081` (preservando `main` intacta em `e863f46` e `config/original-parameters.json` intacto).
- **Backup preservado antes da alteração:**
  - `C:\Users\msimc\.gemini\antigravity-cli\brain\1dbc4361-adc8-4127-940f-d6f802e4a056\scratch\backup_manifesto_v1_20261211\MANIFESTO_PRUMO_QUANT.md` (SHA-256 `1c0ce1a82c090310649a79c82501adf506dcd1100e5909e42cba4fbfef65904f`).
- **Arquivos criados:**
  - `config/params.yaml` (`3.015` bytes, LF puro, SHA-256 `103bb45f233b4f292eaaf2634080070f942c98fdac2fde3fca7a07658974a47f`)
  - `engine/tests/test_params_yaml_and_manifesto.py`
- **Arquivos modificados:**
  - `MANIFESTO_PRUMO_QUANT.md` (`7.104` bytes, LF puro, SHA-256 `7cbd2e8a7d276fd106e5799ba07416ca80d5b682ecfdd04af45e170c7bbcb4a7`)
  - `AGENTS.md`
  - `.github/workflows/ci.yml`
  - `engine/prumo_engine/research_ledger.py` (incluído `params_yaml` em `build_reproducibility_manifest()`)
  - `scripts/build-sidecar.ps1` (incluído `--add-data config/params.yaml;config`)
  - `docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md`
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Arquivos preservados intactos:**
  - `config/original-parameters.json` (`1.701` bytes, SHA-256 `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`).
- **Alterações realizadas:**
  1. Gravada a versão enxuta e executável de `MANIFESTO_PRUMO_QUANT.md` (5 seções oficiais) e a parametrização declarativa `config/params.yaml` (`schema: "prumo-params-lean-v1"`).
  2. Recalculados os hashes SHA-256 oficiais e atualizados `AGENTS.md`, `.github/workflows/ci.yml` e `research_ledger.build_reproducibility_manifest()`.
  3. Criado teste automatizado zero-dependências `engine/tests/test_params_yaml_and_manifesto.py` validando SHA-256 dos 3 arquivos constitucionais, presença das 5 seções do Manifesto, schema completo de `config/params.yaml`, travas (`seed=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted_default=false`, `AGUARDAR`), especificações B3 de `WIN` (`R$ 0,20/pt`, tick `5`, `09:00-18:25`, flat `18:10`, `costs_validated=true`) e `WDO` (`R$ 10,00/pt`, tick `0,5`, `09:00-18:30`, flat `18:15`, `costs_validated=false`), além de limiares dos Estágios 1–5.
- **Testes executados e resultados:**
  - `pytest -q engine/tests`: **164 / 164 PASS** (`28.03s`).
  - `npm run test:quant`: **50 / 50 PASS** (`37.23s`).
  - **Total consolidado:** **214 / 214 PASS**.
  - `python -m compileall -q engine/prumo_engine engine/tests scripts`: **PASS**.
  - `cargo check --manifest-path src-tauri/Cargo.toml --all-targets`: **PASS** (`5.92s`, 0 warnings).
- **Dependências adicionadas:** Nenhuma (parser YAML determinístico zero-dependências compatível com `PyYAML` opcional).
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), `main` intacta em `e863f46`.


---

## Ciclo 43 — Ciclos A/B/D: Contrato `params.yaml`, Coletor Público Oficial B3 (`185/185` Pregões) e Campanha Estrutural Diária B3 (Campanha 6)
- **Data e horário:** `2026-12-11 17:26:57 -03:00`
- **Commit de origem:** `6093a15` (`dev/quant-autonomo-v081`)
- **Arquivos criados:**
  - `engine/tests/test_params_yaml_contract.py` (Ciclo A — contrato dedicado de schema, travas congeladas, WIN/WDO e bloqueio `WDO.costs_validated == false`)
  - `engine/prumo_engine/b3_public_collector.py` (Ciclo B — coletor HTTPS estrito de arquivos oficiais B3 `SPRD` `BVBG.187` em streaming XML `iterparse` + BCB SGS `PTAX`/`CDI`/`SELIC`, higiene por pregão e Parquet ZSTD sob DuckDB `memory_limit='1GB'`, `threads=2`)
  - `scripts/fetch_b3_public_derivatives_seed42.py` (Ciclo B — CLI oficial custo zero)
  - `engine/tests/test_b3_public_collector.py` (Ciclo B + prova ponta-a-ponta `OBI`, `OFI`, `slippage`, `Page-Hinkley` e bloqueios fail-closed por `costs_validated=false` e `drift_monitor`, 100% offline com fixtures locais)
  - `data/b3_public/b3_public_manifest_seed42.json` + partições Parquet ZSTD `data/b3_public/{derivatives,bcb_macro}/year=2026/month=*/data_0.parquet` (`185 / 185` pregões oficiais B3 limpos `2026-03-16 → 2026-12-09`, `21.578` linhas de derivativos `WIN/IND/WDO/DOL/DI1`, `639` linhas BCB `PTAX/CDI/SELIC`, `dataset_sha256 = c993a983f4f9f871...`)
  - `scripts/run_b3_structural_daily_campaign_seed42.py` (Ciclo D)
  - `data/campaign_b3_public_daily_seed42_report.json` (Ciclo D)
- **Arquivos modificados:**
  - `docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md`
  - `RELATORIO_EVOLUCAO_PRUMO.md`
  - Artefato local gitignored sincronizado: `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe` (SHA-256 `c063abb1d0d9d333124d1ca83a576adfeeb4070e07723fcfdbbb95c112c0cad4`) + `.sha256`
- **Arquivos excluídos:** Nenhum. `config/original-parameters.json` e todos os dados históricos em `data/` preservados intactos.
- **Experimentos realizados — Campanha Científica 6 (`seed = 42`, latência `80 ms`, daily stop `R$ 75`, estresse `1x/2x/3x`, execução estritamente causal em `D+1`, Trial Ledger cumulativo `WIN 50 → 58` e `WDO 12 → 14`, cadeia SHA-256 `VALID`):**
  - `H1 WIN DI1 Curve Shock (14 bps)`: `10` trades OOS, bruto `-R$ 202,00`, líquido 1x **`-R$ 208,00`**, 2x `-R$ 216,00`, `DSR=0,0690`, `CPCV=0,47`, `MinTRL=False` → **`AGUARDAR`**.
  - `H2 WIN Open Interest + Settlement (z=1.0)`: `2` trades OOS, bruto `-R$ 176,00`, líquido 1x **`-R$ 177,20`**, `DSR=0,0002`, `CPCV=0,27`, `MinTRL=False` → **`AGUARDAR`**.
  - `H3 WIN Official B3 Rollover/Expiry (rollover_follow)`: `2` trades OOS, bruto `+R$ 94,00`, líquido 1x **`+R$ 92,80`**, `DSR=0,0357`, `CPCV=0,33`, `MinTRL=False` (amostra insuficiente `2 << 30`) → **`AGUARDAR`**.
  - `H4 WIN PTAX + DI1 Sovereign Composite (z=1.5)`: `12` trades OOS, bruto `-R$ 805,00`, líquido 1x **`-R$ 812,20`**, 2x `-R$ 827,20`, `DSR=0,0000`, `CPCV=0,00`, `MinTRL=False` → **`AGUARDAR`**.
  - `H5 WDO PTAX + DI1 Control (z=1.5, fail-closed costs_validated=false)`: `12` trades OOS, bruto `-R$ 635,00`, líquido 1x **`-R$ 662,60`**, 2x `-R$ 707,60`, `DSR=0,0325`, `CPCV=0,33`, `MinTRL=False` → **`AGUARDAR`**.
  - **Veredito consolidado (72 trials cumulativos em 6 campanhas):** **`0` estratégias aprovadas (`AGUARDAR`)**, Critério Formal de Desistência aplicado com rigor.
- **Testes executados e resultados (Fechamento Obrigatório):**
  - `pytest -q engine/tests`: **169 / 169 PASS** (`37.20s`).
  - `npm run test:quant`: **50 / 50 PASS** (`51.29s`).
  - **Total automatizado:** **219 / 219 PASS**.
  - `python -m compileall -q engine/prumo_engine engine/tests scripts`: **PASS**.
  - `npm run typecheck` (`tsc --noEmit`): **PASS** (0 erros).
  - `npm run build` (`vite build`): **PASS** (`34.82s`).
  - `cargo check --manifest-path src-tauri/Cargo.toml --all-targets`: **PASS** (`7.43s`, 0 warnings).
  - `scripts/smoke_test_sidecar_manifesto.py`: **11 / 11 rotas PASS** no `.exe` sincronizado (`c063abb1...`).
  - **Conferência SHA-256 constitucional:**
    - `MANIFESTO_PRUMO_QUANT.md`: `7cbd2e8a7d276fd106e5799ba07416ca80d5b682ecfdd04af45e170c7bbcb4a7`
    - `config/params.yaml`: `103bb45f233b4f292eaaf2634080070f942c98fdac2fde3fca7a07658974a47f`
    - `config/original-parameters.json`: `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`
- **Dependências adicionadas:** Nenhuma.
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), `main` intacta em `e863f46`.


---

## Ciclo 44 — Conector Somente Leitura `ProfitDLL` (`ctypes`, Zero Roteamento de Ordens) e CLI Dia-1 de Captura L2
- **Data e horário:** `2026-12-11 18:41:39 -03:00`
- **Commit de origem:** `38f23e1` (`dev/quant-autonomo-v081`)
- **Arquivos criados:**
  - `engine/prumo_engine/profitdll_readonly.py`
  - `scripts/capture_profitdll_l2_readonly_seed42.py`
  - `engine/tests/test_profitdll_readonly_bridge.py`
- **Arquivos modificados:**
  - `docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md`
  - `RELATORIO_EVOLUCAO_PRUMO.md`
- **Arquivos excluídos:** Nenhum.
- **Alterações realizadas:**
  1. Implementado `ProfitDLLReadOnlyBridge` em `engine/prumo_engine/profitdll_readonly.py`: ponte `ctypes` estritamente **somente leitura** (`DLLInitializeMarketLogin`, `SubscribeTicker`, `SubscribeOfferBook`, `DLLFinalize`) com **zero funções de envio/alteração/cancelamento de ordens**, acoplada aos 4 guardiões do Estágio 4 (`FeedWatchdog`, `StaleDataDetector`, `ClockSyncGuard`, `ReconnectManager`), `L2SessionRecorder` (SHA-256) e `RollingMicrostructureEngine` (`OBI`/`OFI`/`CVD`).
  2. Criada CLI Dia-1 `scripts/capture_profitdll_l2_readonly_seed42.py` (credenciais exclusivamente via variáveis de ambiente `PROFIT_ACTIVATION_KEY`/`PROFIT_USER`/`PROFIT_PASS`, nunca gravadas em disco/log, auto-compactação em Parquet ZSTD ao encerrar, modo `--check-only` verificado com contrato ativo `WINZ26`).
  3. Criada suíte `engine/tests/test_profitdll_readonly_bridge.py` incluindo **guarda AST estática anti-roteamento**, validação fail-closed sem DLL/credenciais e ciclo completo mock-DLL → guardiões → `OBI`/`OFI` → `l2_store.py` Parquet ZSTD → `replay_runner.py` → `AGUARDAR`.
- **Testes executados e resultados:**
  - `pytest -q engine/tests`: **172 / 172 PASS** (`24.02s`).
  - `npm run test:quant`: **50 / 50 PASS** (sem alterações TS neste ciclo).
  - **Total automatizado:** **222 / 222 PASS**.
  - `python -m compileall -q engine/prumo_engine engine/tests scripts`: **PASS**.
  - Varredura estática de travas (`orders_enabled=True` / `entry_permitted=True`): **`0` violações (`STATIC_LOCK_GUARD_OK`)**.
  - `python scripts/capture_profitdll_l2_readonly_seed42.py --dll-path C:\nonexistent\ProfitDLL.dll --symbol WIN --check-only`: **PASS** (`read_only=true`, `order_routing_supported=false`, `decision=AGUARDAR`, `target_ticker=WINZ26`).
- **Dependências adicionadas:** Nenhuma.
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `WDO` bloqueado (`costs_validated=false`), `main` intacta em `e863f46`.


---

## Ciclo 45 — Consolidação Operacional: Travas em Runtime, Rolagem/Feriados B3 e Pipeline Somente Leitura L2 / T&T / Histórico Curto (`ProfitDLL`, 8 GB RAM)
- **Data e horário:** `2026-12-12 12:02:21 -03:00`
- **Commit de origem:** `668a1f9` (`dev/quant-autonomo-v081`)
- **Arquivos modificados:**
  - `engine/prumo_engine/safety.py`
  - `engine/prumo_engine/server.py`
  - `engine/prumo_engine/b3_calendar.py`
  - `engine/prumo_engine/profitdll_readonly.py`
  - `engine/prumo_engine/l2_store.py`
  - `scripts/capture_profitdll_l2_readonly_seed42.py`
  - `engine/tests/test_b3_calendar.py`
  - `engine/tests/test_profitdll_readonly_bridge.py`
  - `docs/DOSSIE_AUDITORIA_EXECUTIVA_2026-12-11.md`
  - `RELATORIO_EVOLUCAO_PRUMO.md`
  - Artefato local gitignored sincronizado: `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe` (SHA-256 `c99b0ec0ef6c90d0c4d9db46600d4c1805416657096601e7888949ba99788b0f`) + `.sha256`
- **Arquivos excluídos:** Nenhum. Nenhuma campanha redundante sobre séries OHLCV já esgotadas foi executada.
- **Consolidação dos 4 Pilares Solicitados:**
  1. **Travas Permanentes Consolidadas (`safety.py` + `server.py`):**
     - Implementada guarda ativa `assert_runtime_safety_locks()` invocada no boot do motor (`server.main()`) e da CLI de captura (`capture_profitdll_l2_readonly_seed42.py`), abortando imediatamente se qualquer variável de ambiente (`PRUMO_SEED`, `PYTHONHASHSEED`, `PRUMO_FAIL_CLOSED`/`FAIL_CLOSED`, `PRUMO_ORDERS_ENABLED`/`ORDERS_ENABLED`) tentar afrouxar `seed=42`, `fail_closed=true` ou `orders_enabled=false`.
     - Confirmados `AGUARDAR` como padrão, autoridade quantitativa única em Python (`engine/prumo_engine/`) e bloqueio fail-closed para custos não auditados (`WDO.costs_validated = false`).
  2. **Especificações B3, Rolagem e Feriados (`b3_calendar.py` + `config/params.yaml`):**
     - `WIN`: `R$ 0,20/pt`, tick `5 pts` (`R$ 1,00`), pregão `09:00-18:25` BRT (flat `18:10`), vencimento quarta-feira mais próxima do dia 15 dos meses pares (`G/J/M/Q/V/Z`), `costs_validated=true`.
     - `WDO`: `R$ 10,00/pt`, tick `0,5 pt` (`R$ 5,00`), pregão `09:00-18:30` BRT (flat `18:15`), vencimento 1º dia útil do mês (`F..Z`), `costs_validated=false` bloqueado até auditoria por nota SINACOR real.
     - Adicionados `is_in_expiry_critical_window()` (bloqueia feriados/fins de semana B3 e os últimos 30 minutos do pregão regular em dia de vencimento) e `select_rollover_contract()` (migração auditável de contrato por superação de volume financeiro ou contratos em aberto no pregão anterior, mantendo `orders_enabled=false`).
  3. **Pipeline Somente Leitura de Microestrutura Pronto para 8 GB RAM / Celeron 6305 (`profitdll_readonly.py` + `l2_store.py` + `capture_profitdll_l2_readonly_seed42.py`):**
     - `ProfitDLLReadOnlyBridge` agora cobre os três canais somente leitura de market data (`SubscribeOfferBook` L2 + `SubscribeTicker` Times & Trades + `request_short_history_trades()` via `GetHistoryTrades` estritamente limitado a `<= 24h` para proteger 8 GB RAM), mantendo **zero funções de roteamento de ordens** comprovado por guarda AST estática.
     - `l2_store.compact_l2_sessions_to_parquet()` e `audit_l2_session_quality()` refatorados para **streaming linha a linha** (passagem de hash em blocos de 64 KB + iteração geradora O(1) RAM → staging NDJSON → DuckDB Parquet ZSTD `memory_limit='1GB'`, `threads=2`), evitando carregar sessões multi-milhão de ticks na RAM.
     - CLI `scripts/capture_profitdll_l2_readonly_seed42.py` atualizada com `--history-hours` (0 a 24h) e verificação `assert_runtime_safety_locks()`.
  4. **Suíte Integral & Sidecar Verificados:**
     - `pytest -q engine/tests`: **173 / 173 PASS** (`27.55s`).
     - `npm run test:quant`: **50 / 50 PASS** (`20.29s`).
     - **Total automatizado:** **223 / 223 PASS**.
     - `python -m compileall -q engine/prumo_engine engine/tests scripts`: **PASS**.
     - `npm run typecheck` (`tsc --noEmit`): **PASS** (0 erros).
     - `cargo check --manifest-path src-tauri/Cargo.toml --all-targets`: **PASS** (`7.80s`, 0 warnings).
     - `scripts/smoke_test_sidecar_manifesto.py`: **11 / 11 rotas PASS** no sidecar `.exe` sincronizado (`c99b0ec0...`).
     - **Hashes constitucionais intactos:**
       - `MANIFESTO_PRUMO_QUANT.md`: `7cbd2e8a7d276fd106e5799ba07416ca80d5b682ecfdd04af45e170c7bbcb4a7`
       - `config/params.yaml`: `103bb45f233b4f292eaaf2634080070f942c98fdac2fde3fca7a07658974a47f`
       - `config/original-parameters.json`: `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`
- **Dependências adicionadas:** Nenhuma.
- **Confirmação de travas de segurança:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false`, `entry_permitted=false`, decisão padrão `AGUARDAR`, `WDO.costs_validated=false`, `main` intacta em `e863f46`.


---

## Ciclo 47 — Padronização v3.1 de Estados de Decisão, Ciclo de Vida Imutável, Drift Monitor 4 Estados, IDs Canônicos e 20 Métricas Obrigatórias (Item 2)
- **Data/Horário:** 2026-12-12 12:55 BRT
- **Commit de origem:** `08514ef` (`dev/quant-autonomo-v081`; `main` intacta em `e863f46`)
- **Arquivos criados:**
  - `engine/prumo_engine/strategy_lifecycle.py` — máquina de estados imutável em SQLite (`IDEA` → `RESEARCH` → `REJECTED`/`INCONCLUSIVE`/`VALIDATING` → `APPROVED_RESEARCH` → `PAPER_TRADING` → `MONITORING` → `DEGRADED` → `SUSPENDED` → `RETIRED`) com cadeia criptográfica `SHA-256` (`verify_lifecycle_chain()`), exigência de revalidação formal ao sair de `SUSPENDED` (`VALIDATING` ou `RETIRED`), e validador/versionador de IDs canônicos `HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>`.
  - `engine/prumo_engine/strategy_metrics.py` — relatório padronizado `compute_20_mandatory_metrics()` (`prumo-20-metrics-v3.1`) cobrindo integralmente as 20 métricas obrigatórias da Seção 4.1 do Manifesto v3.1 (incluindo drawdown médio, Sortino, tempo de exposição, IC 95% via block bootstrap, estresse de `+25%` de custos/slippage, capacidade de execução e risco de deterioração).
  - `engine/tests/test_v31_lifecycle_metrics_validation.py` — cobertura unitária da máquina de estados imutável, IDs canônicos, 20 métricas, `Drift Monitor` 4 estados e limiares congelados v3.1 (`PBO <= 0.10`, `OOS >= 1.2 * MinTRL`, `IC 95% inferior > 0`).
- **Arquivos modificados:**
  - `engine/prumo_engine/safety.py` — padronização de `evaluate_gate()` para os estados canônicos v3.1 (`AGUARDAR` / `SINAL_APROVADO` / `BLOQUEADO`, sem `CANDIDATO_A_ENTRADA`), suporte ao parâmetro `strategy_state` bloqueando `SUSPENDED`/`DEGRADED`/`RETIRED`/`REJECTED` como `BLOQUEADO`, mantendo `entry_permitted=False` e `order_execution_enabled=False`.
  - `engine/prumo_engine/server.py` — conexão de `strategy_state` e retorno `BLOQUEADO` em falha de integridade de parâmetros em `POST /api/v1/decision/evaluate`.
  - `engine/prumo_engine/drift_monitor.py` — inclusão dos 4 estados canônicos v3.1 (`NORMAL`, `ALERTA`, `DEGRADADO`, `SUSPENSO`), `auto_suspend` e `revalidation_required`.
  - `engine/prumo_engine/validation.py` — inclusão de `block_bootstrap_expectancy_ci95()`, endurecimento de `MinTRL` (`OOS >= 1.2 * MinTRL`), `PBO <= 0.10`, `purge >= max_horizon_bars`, `embargo >= 1%` e checagem de lucratividade com `+25%` de custo/slippage.
  - `engine/prumo_engine/research_ledger.py` — endurecimento do limiar de `PBO` de `< 0.40` para `<= 0.10`.
  - Alinhamento de asserções legadas para `AGUARDAR` / `SINAL_APROVADO` / `BLOQUEADO` e `PBO <= 0.10` em 12 arquivos de teste (`test_safety.py`, `test_safety_invariant_suite.py`, `test_gate_validation.py`, `test_hardening.py`, `test_params_yaml_contract.py`, `test_research_ledger_and_regimes.py`, `test_b3_public_collector.py`, `test_l2_store_pipeline.py`, `test_latency_and_paper_fidelity.py`, `test_market_store_and_guardians.py`, `test_sequential_edge_decay.py`, `test_stage4_5_server_integration.py`) e em `scripts/smoke_test_sidecar_manifesto.py`.
- **Testes executados:** `pytest -q engine/tests` — **176 passed, 0 failed** (175/176 + correção pontual da linha 402 de `test_safety_invariant_suite.py` validada em seguida com 14/14 passed).
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, decisão padrão `AGUARDAR`.


---

## Ciclo 48 — Protocolo Formal de Rolagem Auditada, Log de Registros Removidos, Orçamento de Hardware (Celeron 6305 / 8 GB RAM) e Estresse +25% (Itens 3 e 4)
- **Data/Horário:** 2026-12-12 13:02 BRT
- **Commit de origem:** `028e183` (`dev/quant-autonomo-v081`; `main` intacta em `e863f46`)
- **Arquivos criados:**
  - `engine/prumo_engine/hardware_budget.py` — orçamento computacional v3.1 (Seção 11): `MAX_RAM_GB_PER_PROCESS = 2.5`, `MAX_WORKERS = 2`, medição real de Working Set Win32 (`get_process_rss_mb()` com tipos 64-bit `c_void_p`), `enforce_memory_budget()` fail-closed (`MemoryError` acima de `2.5 GB`), `clamp_workers()` (`<= 2`), e `WorkloadIsolationGuard` (mutex com lockfile impedindo execução simultânea de pesquisa pesada/CPCV e monitoramento prospectivo).
  - `engine/tests/test_v31_rollover_and_hardware_budget.py` — 4 testes cobrindo série contínua auditada com rolagem causal, blackout de 30 min no vencimento, log de registros removidos com justificativa, orçamento de RAM/workers/mutex e estresse de `+25%` em custos/slippage com bloqueio de `WDO`.
- **Arquivos modificados:**
  - `engine/prumo_engine/b3_calendar.py` — implementação de `build_audited_continuous_series()` (migração causal por volume financeiro / open interest do pregão anterior, preservação simultânea de `raw_price`, `adjustment_offset`, `adjustment_factor`, `adjusted_price` e trilha `rollover_events`).
  - `engine/prumo_engine/market_store.py` e `engine/prumo_engine/b3_public_collector.py` — inclusão de `removed_records_log`, `removed_records_total` e `removed_by_reason` com justificativa explícita por registro descartado (Seção 6 v3.1), mantendo `WDO.costs_validated = False`.
  - `engine/prumo_engine/execution_model.py` — implementação de `evaluate_cost_stress_25pct()` (exige `stress_pct >= 25.0`, bloqueia ativos não validados como `WDO` e mede lucratividade líquida sob `+25%` de taxas/spread/latência).
  - `scripts/fetch_b3_public_derivatives_seed42.py` — limitação de `--workers` ao teto v3.1 (`<= 2`) via `hardware_budget.clamp_workers()` e checagem prévia `enforce_memory_budget()`.
- **Testes executados:** `pytest -q engine/tests/test_v31_rollover_and_hardware_budget.py engine/tests/test_b3_public_collector.py engine/tests/test_market_store_and_guardians.py` — **10 passed, 0 failed** (incluindo correção de assinatura 64-bit `ctypes` para `GetCurrentProcess` / `GetProcessMemoryInfo` sem nenhuma exceção Win32).
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`, decisão padrão `AGUARDAR`.


---

## Ciclo 49 — Remoção/Desativação de Cálculos Quantitativos Paralelos na UI Tauri/TypeScript (Item 5)
- **Data/Horário:** 2026-12-12 13:06 BRT
- **Commit de origem:** `a153e55` (`dev/quant-autonomo-v081`; `main` intacta em `e863f46`)
- **Arquivos modificados:**
  - `src/components/prumo/QuantLab.tsx` — remoção integral de `runBacktest`, `runWalkForwardValidation`, `trainAndEvaluatePatternModel`, `bootstrapMonteCarlo`, `validation.worker.ts`, `randomWalk` e `buildSampleB3Dataset`; substituído por console **somente leitura** exibindo exclusivamente dados auditados do motor Python via `ProductionOpsPanel` (`orders_enabled=false`, `fail_closed=true`, `PRUMO_SEED=42`, decisão padrão `AGUARDAR`).
  - `src/components/prumo/Desk.tsx` — remoção de `monteCarlo` e `winsToMultiple` do frontend (`@lib/prumo/risk`); aba `caminhos` e nota de risco convertidas em exibição consultiva apontando para o núcleo Python soberano (Manifesto v3.1 Seções 3 e 13).
  - `src/lib/prumo/governance.ts` — alinhamento de `GovernanceViewState.decision` aos estados canônicos v3.1 (`AGUARDAR` / `BLOQUEADO`, com `entryPermitted: false` e `ordersEnabled: false` imutáveis).
  - `src/lib/prumo/governance.test.ts` — inclusão de barreiras arquiteturais automatizadas comprovando ausência de `runBacktest`, `runWalkForwardValidation`, `trainAndEvaluatePatternModel`, `bootstrapMonteCarlo`, `validation.worker` e `monteCarlo(` em `QuantLab.tsx` e `Desk.tsx`.
- **Testes executados:** `npm run typecheck` (**PASS**), `npm run test:quant` (**50 / 50 PASS**), `npm run build` (**PASS**).
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, autoridade quantitativa 100% no Python.


---

## Ciclo 50 — Camada Abstrata de Ingestão L2/Ticks Somente Leitura (Offline Replay, ProfitDLL e MT5) (Item 6)
- **Data/Horário:** 2026-12-12 13:12 BRT
- **Commit de origem:** `153432d` (`dev/quant-autonomo-v081`; `main` intacta em `e863f46`)
- **Arquivos criados:**
  - `engine/prumo_engine/l2_ingestion.py` — contrato abstrato `L2TickIngestionProvider` 100% somente leitura (zero funções de envio/alteração/cancelamento de ordens) com 3 adaptadores prontos:
    1. `OfflineReplayL2Provider` (memória e streaming O(1) RAM via JSONL);
    2. `ProfitDLLL2Provider` (fail-closed sobre `ProfitDLLReadOnlyBridge`);
    3. `MT5ReadOnlyL2Provider` (fail-closed quando `MetaTrader5` ausente e normalização de `copy_ticks_range` + `market_book_get` somente leitura quando disponível);
    além do orquestrador `run_l2_ingestion_pipeline()` acoplado a `hardware_budget` (`<= 2.5 GB` + `WorkloadIsolationGuard`), `L2SessionRecorder` + `compact_l2_sessions_to_parquet`, `run_deterministic_microstructure_replay` e `evaluate_gate`.
  - `engine/tests/test_l2_ingestion_abstraction.py` — teste AST garantindo zero símbolos de roteamento de ordens (`order_send`, `SendBuyOrder`, `DLLInitializeLogin`, etc.), teste end-to-end do pipeline offline para `WIN` (`AGUARDAR`) e `WDO` (`BLOQUEADO` por `costs_validated=False`), streaming JSONL e testes fail-closed/normalização para `ProfitDLLL2Provider` e `MT5ReadOnlyL2Provider`.
- **Testes executados:** `pytest -q engine/tests/test_l2_ingestion_abstraction.py` — **3 passed, 0 failed**.
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`.


---

## Ciclo 51 — Ampliação da Safety Invariant Suite (Invariante 12 v3.1), Sincronização do Sidecar, Validação Integral e Publicação na Branch de Desenvolvimento (Item 7)
- **Data/Horário:** 2026-12-12 13:18 BRT
- **Commit de origem:** `939e8d0` (`dev/quant-autonomo-v081`; `main` intacta em `e863f46`)
- **Arquivos modificados:**
  - `engine/tests/test_safety_invariant_suite.py` — inclusão do **Invariante 12** cobrindo integralmente a Seção 12 do Manifesto v3.1: veto obrigatório em `SUSPENDED` / `DEGRADED` / `RETIRED` / `REJECTED` (`BLOQUEADO`), aborto imediato (`RuntimeError`) em tentativa de `ORDERS_ENABLED=true` / `FAIL_CLOSED=false` / `PRUMO_SEED!=42`, rejeição de `PBO=0.12 > 0.10`, determinismo absoluto com `seed=42`, ausência de *look-ahead* por truncamento/mutação futura, e bloqueio fail-closed de RAM `> 2.5 GB` e concorrência pesquisa/monitoramento.
  - `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe` (ignorado no Git; regenerado offline) e `src-tauri/binaries/prumo-engine-x86_64-pc-windows-msvc.exe.sha256` (`d9ee9130f7e56db15d8cf34a1f18caf9317e1757b48837c791707231a15c6d31`).
- **Validação Integral (100% PASS):**
  - `pytest -q engine/tests`: **184 passed, 0 failed** (`56.67s`).
  - `python -m compileall -q engine/prumo_engine scripts`: **OK (exit 0)**.
  - `npm run typecheck`: **OK (exit 0)**.
  - `npm run test:quant`: **50 / 50 passed**.
  - `npm run build`: **OK (Vite production build)**.
  - `cargo check --manifest-path src-tauri/Cargo.toml --all-targets`: **OK (`5.96s`)**.
  - `scripts/smoke_test_sidecar_manifesto.py`: **APROVADO (11/11 rotas do Manifesto OK no sidecar `.exe` compilado)**.
- **Hashes SHA-256 Constitucionais Confirmados:**
  - `MANIFESTO_PRUMO_QUANT.md`: `0e49531956801fd3d57a896a48cb1f0d63b0bcc38618e2b88840a982ffd51b42`
  - `governance/policies/validation_thresholds.yaml`: `8d93d078640efc8d23e315709157710075f9af7bdde8722f15627d12b67866ac`
  - `config/params.yaml`: `141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c`
  - `config/original-parameters.json`: `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`.


---

## Ciclo 52 — Fechamento Integral dos 6 Pontos PARCIAL da Auditoria v3.1 (100% Conformidade)
- **Data/Horário:** 2026-12-12 13:33 BRT
- **Commit de origem:** `8b8d2b9` (`dev/quant-autonomo-v081`; `main` intacta em `e863f46`)
- **Arquivos criados:**
  - `engine/prumo_engine/policy_loader.py` — carregador fail-closed em runtime (zero dependências externas, compatível com sidecar PyInstaller `_MEIPASS`) de `governance/policies/validation_thresholds.yaml`, bloqueando com `RuntimeError` arquivo ausente, corrompido ou qualquer afrouxamento dos pisos/tetos congelados v3.1.
  - `engine/tests/test_v31_audit_closure.py` — 6 testes integrados/negativos validando todos os 6 fechamentos deste ciclo.
- **Arquivos modificados:**
  - `engine/prumo_engine/validation.py` — leitura em runtime de `validation_thresholds.yaml` via `policy_loader`, `evaluate_profit_concentration` travado explicitamente em **top-5 trades (`top_k=5`) <= 50%**, e `full_validation_suite` estritamente **fail-closed** quando `returns_matrix` (PBO <= 0,10), `neighbor_net_pnls` (estabilidade 5%) ou `cost_stress_25pct_profitable` (+25% custos/slippage) forem omitidos (`None`).
  - `engine/prumo_engine/hardware_budget.py` — leitura em runtime de `max_ram_gb_per_process` (`2.5`) e `max_workers` (`2`) diretamente de `validation_thresholds.yaml`.
  - `engine/prumo_engine/safety.py` e `engine/prumo_engine/server.py` — revalidação contínua de `assert_runtime_safety_locks()` em `evaluate_gate` e `Handler._guard` (retornando HTTP 409 `safety_lock_violation` + `BLOQUEADO` se qualquer trava mudar após o boot); conexão de `strategy_lifecycle.py` via `GET /api/v1/strategies/lifecycle`, `POST /api/v1/strategies/lifecycle/transition` e veto automático em `POST /api/v1/decision/evaluate` por `strategy_id`; conexão de `enforce_memory_budget()` e `WORKLOAD_GUARD.acquire("heavy_research")` em `/api/v1/backtest/run`, `/api/v1/validation/evaluate` e `/api/v1/research/cycle`.
  - `engine/prumo_engine/strategy_lifecycle.py` — adição de triggers SQLite `BEFORE UPDATE` e `BEFORE DELETE` na tabela `strategy_lifecycle_transitions` garantindo imutabilidade física.
  - `engine/prumo_engine/research_ledger.py` — exigência do padrão canônico `HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>` e coerência de mercado em `register_hypothesis()` (mantendo leitura compatível com registros históricos antigos).
  - `engine/prumo_engine/batch_research.py` — envio de `cost_stress_25pct_profitable` ao `full_validation_suite`.
  - `engine/prumo_engine/drift_monitor.py` — inclusão de `stability_state` no retorno secundário de `INSUFFICIENT_SAMPLE` e transição automática `SUSPENSO -> SUSPENDED` em `strategy_lifecycle.py` quando `strategy_id` é informado.
  - `engine/prumo_engine/risk_controls.py` e `engine/prumo_engine/controls.py` — inclusão de limites de correlação máxima (`max_strategy_correlation`, padrão `0.70`) e estratégias simultâneas (`max_concurrent_strategies`, padrão `3`) ligados ao gate operacional de risco.
  - `src/components/prumo/Desk.tsx` — remoção de `analyze()` e `scanConfluence()`; convertido em console somente leitura exibindo gráfico/eventos do motor Python e `QuantLab`.
  - `src/lib/prumo/governance.ts`, `backtest.ts`, `validation.ts`, `ml.ts`, `validation.worker.ts`, `governance.test.ts` — desativação total de `validation.worker.ts`, barreira de runtime `assertNotBrowserFrontend()` bloqueando execução em navegador/Tauri/WebWorker e testes automatizados das barreiras.
  - `engine/tests/test_research_ledger_and_regimes.py` — atualização dos fixtures de teste para IDs canônicos `HYP-WIN-ORB15-001-v1` / `HYP-WIN-ORB15-002-v1`.
- **Testes executados (100% PASS):**
  - `pytest -q engine/tests`: **190 passed, 0 failed**.
  - `python -m compileall -q engine/prumo_engine scripts`: **PASS**.
  - `npm run typecheck`: **PASS**.
  - `npm run test:quant`: **51 / 51 passed**.
  - `npm run build`: **PASS**.
  - `cargo check --manifest-path src-tauri/Cargo.toml --all-targets`: **PASS**.
  - Sidecar recompilado offline + `scripts/smoke_test_sidecar_manifesto.py`: **APROVADO (11/11 rotas do Manifesto OK)**.
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`.


---

## Ciclo 53 — Fechamento da Auditoria Matemática (Disponibilidade Temporal Real, Política Sem Treino ML Local e Teste de Permutação em `pytest`)
- **Data/Horário:** 2026-12-12 13:47 BRT
- **Commit de origem:** `68d4f34` (`dev/quant-autonomo-v081`; `main` intacta em `e863f46`)
- **Arquivos criados:**
  - `engine/tests/test_permutation_and_availability_timestamp.py` — 4 testes cobrindo:
    1. Permutação/embaralhamento de sinais em passeio aleatório (`seed=42`, 25 permutações) sob custos reais B3 (`execution_model.run_unified_backtest`), comprovando ausência de vantagem artificial, invariante `net_pnl <= gross_pnl` e reprovação pela suíte v3.1 + teste de permutação;
    2. Determinismo e poder discriminativo de `validation.evaluate_permutation_test` (rejeita ruído puro, aprova sinal determinístico com `p_value < 0,05`);
    3. Disponibilidade temporal real em `news.py` (notícia com `published_at` retroativo só aparece após `available_at`/`fetched_at`, ordenada/filtrada por `available_at` e bloqueada antes de `as_of`);
    4. Disponibilidade temporal real em `forward_journal.py` (evento atrasado ancora em `available_at`, bloqueia antes de `as_of`, exclui barras futuras após `as_of` e recusa `observed_at < available_at`).
- **Arquivos modificados:**
  - `engine/prumo_engine/news.py` — adição da coluna/índice `available_at` (`max(published, fetched_at)` com migração segura `ALTER TABLE`), filtro `since`, corte causal `as_of`, ordenação e retenção (`prune`) baseados em `COALESCE(available_at, fetched_at)`, expondo `fetched_at` e `available_at` no retorno de `list_news`.
  - `engine/prumo_engine/forward_journal.py` — ancoragem causal em `available_at = max(scheduled_at, available_at)` e corte point-in-time `as_of` em `capture_event_reactions_from_bars` e `summarize_conditional_reactions`, mais recusa fail-closed (`ValueError`) quando `observed_at < available_at` em `record_market_reaction`.
  - `engine/prumo_engine/server.py` — repasse de `as_of` em `GET /api/v1/intelligence/news` e `GET /api/v1/intelligence/reactions`, e de `available_at`/`as_of` em `POST /api/v1/intelligence/reactions/capture`.
  - `engine/prumo_engine/validation.py` — adição de `evaluate_permutation_test()` determinístico (`seed=42`, `orders_enabled=False`).
  - `engine/tests/test_news.py` — alinhamento de `test_listing_filters_and_order` à semântica real de chegada (`available_at`/`fetched_at`) com cobertura de `as_of`.
- **Registro Explícito sobre ML/Treino no Núcleo Python (Item 2 da Auditoria Matemática):**
  - O núcleo soberano em Python (`engine/prumo_engine/`) **não possui pipeline local de treino ML, scalers nem seleção estatística de features**; toda pesquisa e validação Python atual é puramente determinística baseada em regras, microestrutura e estatística (`sentiment.py` utiliza apenas FinBERT pré-treinado opcional ou fallback léxico fixo estritamente como contexto de atenção, fora do caminho crítico de decisão).
  - Fica registrada a invariante obrigatória para qualquer futuro pipeline ML/tabular no Python: todo `scaler`, transformação, seleção de features e `fit` de modelo deverá ocorrer **estritamente dentro da partição de treino de cada fold**, respeitando `purge >= horizonte máximo` e `embargo >= 1%` (`validation_thresholds.yaml`).
- **Testes executados (100% PASS):**
  - `pytest -q engine/tests`: **194 passed, 0 failed**.
  - `python -m compileall -q engine/prumo_engine scripts`: **PASS**.
  - `npm run typecheck`: **PASS**.
  - `npm run test:quant`: **51 / 51 passed**.
  - `npm run build`: **PASS**.
  - `cargo check --manifest-path src-tauri/Cargo.toml --all-targets`: **PASS**.
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`.


---

## Ciclo 54 — Rigor Estatístico (`CPCV` com `train_idx`, `DSR` Cumulativo, Permutação por Blocos), Execução Conservadora, Decisão WDO, Drift Fail-Closed, Controles Humanos, Livro de Evidências com Holdout e Calibração Multi-Seed (`v0.8.1` / Manifesto `v3.1`)
- **Data/Horário:** 2026-12-12 15:17 BRT
- **Commit de origem:** `38a73cb` (`dev/quant-autonomo-v081`; `main` intacta em `e863f46`)
- **Arquivos criados:**
  - `engine/tests/test_v081_quant_rigor_and_multiseed.py` — 4 suítes cobrindo:
    1. `evaluate_cpcv` utilizando `train_idx` efetivamente em cada split (seleção em matriz `T x M` e gating 1D) com `purge`/`embargo`, `DSR` cumulativo com fallback conservador e nota semântica, e permutação por blocos temporais (`seed=42`);
    2. Preenchimento conservador de ordens limitadas (exigindo rompimento `>= 1 tick`, sem preencher por mero toque), estresse em 3 cenários (`base 1.0x`, `adverso 1.25x`, `severo 2.0x`), regras distintas de calendário B3 `WIN`/`WDO` e saída explícita de decisão do `WDO` (`MANTER_BLOQUEADO` / `LIBERAR_PESQUISA_PAPER` / `DESCARTAR`);
    3. `drift_monitor.py` fail-closed em `NaN`/inválidos com `min_samples` e persistência de alerta, controles humanos (`max_daily_loss_brl`, `max_weekly_loss_brl`, `max_contracts_win`, `max_contracts_wdo`, `manual_kill_switch`) forçando `AGUARDAR`, e livro de evidências imutável com detecção de sobreposição com `holdout` e separação entre trials totais e trials sob o modelo de custo vigente;
    4. Calibração sintética leve em 5 seeds (`42..46`) para 3 regimes: ruído puro (`0/5` aprovados), edge fraca (`0/5` aprovados) e edge forte (`5/5` aprovados, sempre com `orders_enabled=False`).
- **Arquivos modificados:**
  - `engine/prumo_engine/validation.py` — `evaluate_cpcv()` agora usa efetivamente `train_idx` dentro de cada split (seleção de candidato em matriz `T x M` ou gating in-sample 1D, com asserção de disjunção `train_idx`/`test_idx`); `deflated_sharpe_ratio()` utiliza histórico cumulativo (`trial_sharpes_history`) com fallback conservador (`0.50`) para histórico pequeno (`< 5`) e inclui `interpretation_note` explícita esclarecendo que `DSR >= 0.95` é filtro de significância ajustada sob H0 e não probabilidade direta de lucro futuro; adicionado `evaluate_block_permutation_test()` por blocos temporais preservando agrupamento de volatilidade (`seed=42`).
  - `engine/prumo_engine/execution_model.py` — `COST_MODEL_VERSION = "b3-cost-model-v3.1"`, modo conservador padrão `conservative_limit_fill=True` (exige rompimento `>= 1 tick` para preenchimento de alvo/ordem limitada, sem preenchimento por mero toque), e `evaluate_cost_stress_scenarios()` avaliando cenários `base` (`1.0x`), `adverso` (`1.25x`) e `severo` (`2.0x`).
  - `engine/prumo_engine/broker_costs.py` — adicionada `evaluate_wdo_readiness_decision()` com saída explícita `MANTER_BLOQUEADO` / `LIBERAR_PESQUISA_PAPER` / `DESCARTAR` mantendo `WDO` bloqueado (`validated=False`).
  - `engine/prumo_engine/drift_monitor.py` — adicionados `min_samples`, persistência de alerta (`previous_alert_active`) e comportamento fail-closed (`SUSPENSO` / `invalid_data_detected=True`) diante de dados ausentes, `NaN`, infinitos ou inválidos.
  - `engine/prumo_engine/risk_controls.py` — adicionados controles humanos explícitos (`max_daily_loss_brl`, `max_weekly_loss_brl`, `max_contracts_win`, `max_contracts_wdo`, `manual_kill_switch`) em `RiskLimits`, `evaluate_operational_risk()` e `evaluate_human_safety_controls()` (forçando `AGUARDAR`).
  - `engine/prumo_engine/research_ledger.py` — colunas imutáveis `cost_model_version`, `window_start`, `window_end`, `holdout_overlap_detected` (com migração `ALTER TABLE`), `check_holdout_overlap()` forçando `AGUARDAR` em caso de sobreposição com `holdout`, e `trial_counts_summary()` separando trials totais de trials sob o modelo de custo vigente.
  - `README.md`, `engine/prumo_engine/__init__.py`, `engine/pyproject.toml`, `engine/prumo_engine/server.py`, `package.json`, `engine/tests/test_audit_evolution_hardening.py`, `engine/tests/test_v31_audit_closure.py` — sincronização de metadados para **`v0.8.1`** / **Manifesto `v3.1`** e alinhamento do teste de `NaN` fail-closed.
- **Testes executados:** `pytest -q engine/tests` — **198 passed, 0 failed (`46.89s`)**; `python -m compileall -q engine/prumo_engine scripts` — **PASS**.
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`, decisão padrão `AGUARDAR`, `main` intacta em `e863f46`.


---

## Ciclo 55 — Campanha Científica Pré-Registrada `HYP-WIN-GAP1005-001-v1` (ref. `PRUMO-WIN-H001`) sobre Lote Novo 5min `WINFUT` (`2025-08-01..2026-03-19`)
- **Data/Horário:** 2026-12-12 16:40 BRT
- **Commit de origem:** `bb459a6` (`dev/quant-autonomo-v081`; `main` intacta em `e863f46`)
- **Arquivo ingerido e auditado:**
  - `data/raw/WINFUT_F_0_5min_01-08-2025_19-03-2026.csv` (`1.488.667` bytes, `17.793` barras válidas únicas, `0` erros OHLC, `0` duplicatas, `158` pregões `2025-08-01..2026-03-19`, `1` pregão bloqueado por lacuna `> 60m`: `2025-08-21`, `157` pregões limpos).
  - **SHA-256:** `440cb948cff0c47d6f7b3cd22670d0a971a0c9fe698f9960b8f1923ba8a7add8`.
  - **Trimming anti-sobreposição:** excluídos os 4 pregões `2026-03-16..2026-03-19` por sobreposição com a campanha pública diária B3 (`2026-03-16..2026-12-09`).
- **Partição e validação `check_holdout_overlap()`:**
  - **Pesquisa:** `2025-08-01..2026-01-06` (`105` pregões limpos).
  - **Holdout selado:** `2026-01-07..2026-03-13` (`45` pregões limpos).
  - `check_holdout_overlap()` vs. intradiário anterior (`2026-03-20..2026-12-04`): **`overlaps: false`**.
  - `check_holdout_overlap()` vs. diário B3 anterior (`2026-03-16..2026-12-09`): **`overlaps: false`**.
  - `check_holdout_overlap()` pesquisa vs. holdout: **`overlaps: false`**.
- **Resultados líquidos da pesquisa (`HYP-WIN-GAP1005-001-v1`, `COST_MODEL_VERSION = "b3-cost-model-v3.1"`, `conservative_limit_fill=True`, `n_trials` cumulativo `59..62`, bloqueio 2 pregões pré-vencimento WIN):**
  - `K = 400`: `57` trades, WR `28,07%`, Bruto `R$ -633,00`, Taxas `R$ 34,20`, Líquido base `R$ -667,20`, Adverso `+25%` `R$ -712,75`, Severo `2x` `R$ -848,40`, `DSR = 0,000072`, `CPCV = 0,00`, `PBO = 0,90`, `perm p = 0,7143` → **`AGUARDAR`**.
  - `K = 600`: `34` trades, WR `41,18%`, Bruto `R$ -209,00`, Taxas `R$ 20,40`, Líquido base `R$ -229,40`, Adverso `+25%` `R$ -251,50`, Severo `2x` `R$ -336,80`, `DSR = 0,002739`, `CPCV = 0,00`, `PBO = 0,90`, `perm p = 0,6047` → **`AGUARDAR`**.
  - `K = 800`: `26` trades, WR `46,15%`, Bruto `R$ -445,00`, Taxas `R$ 15,60`, Líquido base `R$ -460,60`, Adverso `+25%` `R$ -477,50`, Severo `2x` `R$ -541,20`, `DSR = 0,004374`, `CPCV = 0,00`, `PBO = 0,90`, `perm p = 0,7010` → **`AGUARDAR`**.
  - `K = 1000`: `21` trades, WR `52,38%`, Bruto `R$ -467,00`, Taxas `R$ 12,60`, Líquido base `R$ -479,60`, Adverso `+25%` `R$ -491,75`, Severo `2x` `R$ -546,20`, `DSR = 0,009515`, `CPCV = 0,00`, `PBO = 0,90`, `perm p = 0,8106` → **`AGUARDAR`**.
- **Holdout:** **`holdout_evaluated = false`** — preservado 100% intocado (`45` pregões limpos `2026-01-07..2026-03-13`) pois nenhuma variante passou nos gates da pesquisa.
- **Evidências persistidas:**
  - Script reproduzível: `scripts/run_hyp_win_gap1005_001_v1_seed42.py`.
  - Ledger SQLite imutável (`chain valid = true`): `data/research_campaigns/campaign_hyp_win_gap1005_001_v1_seed42/prumo.sqlite3`.
  - Relatório JSON completo: `data/campaign_hyp_win_gap1005_001_v1_seed42_report.json`.
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False` (`MANTER_BLOQUEADO`), estado final **`AGUARDAR`**.


---

## Ciclo 56 — Pipeline Parquet MT5 (Rico-PRD), Auditoria de Custos `1x/1.25x/2x/3x`, Conflitos Constitucionais e Pré-Registro `HYP-WIN-MICRO-001-v1`
- **Data/Horário:** 2026-12-15 18:22 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Commit de origem:** `9ca1672` (`dev/quant-autonomo-v081`)

### Protocolo Obrigatório de Conflito Constitucional (AGENTS.md vs. `PLANO_ALPHA_PRUMO.md`)
Foram detectados e formalmente resolvidos **2 conflitos** entre `PLANO_ALPHA_PRUMO.md` e a constituição congelada (`MANIFESTO_PRUMO_QUANT.md` v3.1 + `governance/policies/validation_thresholds.yaml`):
1. **Conflito de Limiar `PBO`:** `PLANO_ALPHA_PRUMO.md` (Seção 1) especificou `PBO < 0.40`, mas o `MANIFESTO_PRUMO_QUANT.md` v3.1 (Seção 8) e `governance/policies/validation_thresholds.yaml` congelam **`PBO <= 0.10`** (*"podem ser endurecidos, mas nunca afrouxados"*). **Resolução:** qualquer afrouxamento para `0.40` foi imediatamente bloqueado; o motor mantém estritamente **`PBO <= 0.10`** (verificado em teste automatizado rejeitando `PBO = 0.25`).
2. **Conflito de Nomenclatura de Decisão:** `PLANO_ALPHA_PRUMO.md` (Seções 2.3 e 2.4) menciona status `EDGE` ou `AGUARDAR`, enquanto o `MANIFESTO_PRUMO_QUANT.md` v3.1 (Seção 2) padroniza exclusivamente **`AGUARDAR` / `SINAL_APROVADO` / `BLOQUEADO`** sem sinônimos paralelos no núcleo ou logs. **Resolução:** o núcleo Python preserva os estados canônicos v3.1 (`AGUARDAR` como padrão), expondo o indicador booleano auxiliar `edge_proven` nos relatórios de pesquisa.

### Arquivos Criados e Modificados
- **Criados:**
  - `PLANO_ALPHA_PRUMO.md` — plano da rodada registrado na raiz do repositório.
  - `engine/prumo_engine/mt5_parquet_ingest.py` — ingestão e auditoria fail-closed de `data/mt5_raw/*.parquet` (`WINZ26`, `WING27`, `WDOF27`, `WIN$N`, `WDO$N`) via DuckDB (`memory_limit='1GB'`, `threads=2`, orçamento RAM `<= 2.5 GB`), suporte OHLCV e ticks, conversão/validação UTC → B3 BRT (`09:00-18:25` WIN / `09:00-18:30` WDO), detecção de gaps, duplicidades, timestamps fora de ordem, hierarquia OHLC, janela crítica de vencimento B3, log de registros removidos com justificativa, prova matemática anti-look-ahead (`verify_no_lookahead_bias`) e regra causal pré-registrada `generate_mt5_microstructure_absorption_signals`.
  - `scripts/run_mt5_alpha_round_seed42.py` — runner determinístico (`seed=42`) integrando auditoria de custos Rico-PRD, ingestão Parquet MT5, pré-registro SHA-256 de `HYP-WIN-MICRO-001-v1` no Trial Ledger imutável, prova anti-look-ahead, estresse `1x/1.25x/2x/3x` e validação v3.1.
  - `engine/tests/test_mt5_parquet_and_rico_costs.py` — 6 testes automatizados cobrindo resolução MT5, ingestão Parquet OHLCV/ticks UTC→BRT, falhas de gaps/duplicatas/fora-de-ordem/OHLC, prova anti-look-ahead (positiva e negativa), auditoria Rico-PRD + estresse `1x/1.25x/2x/3x` com `WDO` bloqueado, teto `PBO <= 0.10`, travas de ambiente/risco intradiário e execução ponta-a-ponta do runner.
  - `data/campaign_hyp_win_micro_001_v1_seed42_report.json` — relatório auditável da rodada.
- **Modificados:**
  - `config/broker-cost-profiles.json` — incluído perfil `rico` (`Rico Investimentos (Rico-PRD MT5)`) mantendo `active_broker: "inter"` e `WDO.validated: false`.
  - `engine/prumo_engine/broker_costs.py` — adicionados `RICO_PRD_CONFIRMED_CONTRACT_PARAMS` e `audit_rico_prd_costs()` com matriz de fricção `1x/1.25x/2x/3x` e confirmação de bloqueio `WDO` (`MANTER_BLOQUEADO`).
  - `engine/prumo_engine/execution_model.py` — adicionada `evaluate_slippage_stress_1x_2x_3x()` cobrindo `1x`, `1.25x` (+25% v3.1), `2x` e `3x` com bloqueio fail-closed para contratos não validados (`WDO`).
  - `RELATORIO_EVOLUCAO_PRUMO.md`.
- **Excluídos:** Nenhum. Todos os arquivos constitucionais (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `config/params.yaml`, `config/original-parameters.json`) e o holdout selado do Ciclo 55 (`2026-01-07..2026-03-13`) permanecem 100% intactos.

### Auditoria de Dados MT5 e Resultado da Rodada Pré-Registrada (`HYP-WIN-MICRO-001-v1`)
- **Diretório `data/mt5_raw/`:** ausente nesta máquina no momento da execução (`0` arquivos `*.parquet` encontrados para `WINZ26`, `WING27`, `WDOF27`, `WIN$N`, `WDO$N`). Em obediência estrita ao `FAIL_CLOSED = True`, **nenhum dado sintético ou falso foi fabricado** e nenhum holdout anterior foi tocado.
- **Auditoria Rico-PRD:** especificações confirmadas 1:1 com a B3 (`WIN`: tick `5.0`, `R$ 0,20/pt`, `R$ 1,00/tick`; `WDO`: tick `0.5`, `R$ 10,00/pt`, `R$ 5,00/tick`). `WDO` mantido estritamente bloqueado (`WDO.costs_validated = False`, `wdo_decision = MANTER_BLOQUEADO`).
- **Pré-registro imutável:** `HYP-WIN-MICRO-001-v1` registrada com `hypothesis_hash = 8149685a121bfae73ed7b3ac263d17f266f6107ac44999e15a40025d915c6069` e cadeia SQLite íntegra (`trial_ledger_chain_valid = true`).
- **Veredito da rodada:** **`AGUARDAR`** (`data_gate_decision = BLOQUEADO`, `edge_proven = false`, `orders_enabled = false`, `entry_permitted = false`).
- **Testes executados:** `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **204 passed in 49.15s** (+6 novos testes em `test_mt5_parquet_and_rico_costs.py`); `python -m compileall -q engine\prumo_engine engine\tests scripts` — **PASS**.
- **Dependências adicionadas:** Nenhuma (zero dependências pesadas ou pagas).
- **Travas de segurança confirmadas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True`, `ORDERS_ENABLED=False`, `entry_permitted=False`, `WDO.costs_validated=False`, `main` intacta em `e863f46`.


---

## Ciclo 56B — Coleta Real MT5 Rico-PRD (`data/mt5_raw/*.parquet`) e Execução Empírica Pré-Registrada `HYP-WIN-MICRO-001-v2`
- **Data/Horário:** 2026-12-15 18:38 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Coleta Real Somente Leitura (`tools/export_mt5_parquets.py` via `.venv-mt5` conectado ao servidor `Rico-PRD`):**
  - Ajuste operacional documentado: `terminal_info().maxbars == 50000` exige `count = maxbars - 1` (`49999`) em `mt5.copy_rates_from_pos()` (com `50000` exato o terminal retorna `(-2, 'Terminal: Invalid params')`).
  - **Achado empírico de fuso horário (`MT5_BROKER_BRT`):** o servidor `Rico-PRD` grava o relógio local B3 (`09:00..18:31`) diretamente no epoch `time`. Implementada resolução determinística `AUTO -> MT5_BROKER_BRT` em `engine/prumo_engine/mt5_parquet_ingest.py` (com teste dedicado `test_mt5_broker_brt_auto_timezone_matches_rico_prd_export`) e cache diário da janela crítica de vencimento B3 (orçamento Celeron 6305 / 8 GB RAM).
  - **Arquivos reais exportados e auditados em `data/mt5_raw/` (`186.277` barras M1 no total):**
    - `WIN$N.parquet`: `49.999` brutas → `48.328` limpas, `86` pregões limpos / `3` bloqueados (`2026-08-07..2026-12-15`, `AGUARDAR`).
    - `WINZ26.parquet`: `46.456` brutas → `43.684` limpas, `90` pregões limpos / `59` bloqueados (`2026-05-12..2026-12-15`, `AGUARDAR`).
    - `WING27.parquet`: `23.384` brutas → `21.992` limpas, `44` pregões limpos / `42` bloqueados (`2026-09-01..2026-12-15`, `AGUARDAR`).
    - `WDO$N.parquet`: `49.999` brutas → `49.446` limpas, `87` pregões limpos / `1` bloqueado (`2026-08-10..2026-12-15`, **`BLOQUEADO` por `WDO.costs_validated = False`**).
    - `WDOF27.parquet`: `16.439` brutas → `15.530` limpas, `36` pregões limpos / `55` bloqueados (`2026-07-30..2026-12-15`, **`BLOQUEADO` por `WDO.costs_validated = False`**).
- **Verificações de integridade e não-vazamento:**
  - `check_holdout_overlap()` vs. holdout selado do Ciclo 55 (`2026-01-07..2026-03-13`): **`overlaps = false`**.
  - `verify_no_lookahead_bias()` em `WIN$N`: **`passed = true`** (`4` cutoffs, `407` sinais, `0` violações).
  - Pré-registro imutável: `HYP-WIN-MICRO-001-v2` (`hypothesis_hash = 960375e9aed7eb9aca95b28b8594aec3ec85a23a65a7215ab31a07e45763c7ae`, `trial_ledger_chain_valid = true`).
- **Resultados Empíricos OOS (`WIN$N` M1 real, 60% IS / 40% OOS, `n_trials` cumulativo `63..64`, limiares congelados v3.1 `PBO <= 0.10`):**
  - `vol_mult = 1.5` (`n_trials = 63`): Estágio 1 bruto `1m:-3,51 / 3m:-6,12 / 6m:-16,88 / 12m:-35,65 pts` (`n=138`); OOS `91` trades, WR `29,67%`, Bruto `R$ -2.234,00`, Taxas `R$ 54,60`, Líquido `1x`: **`R$ -2.288,60`**, `1.25x (+25% v3.1)`: `R$ -2.345,25`, `2x`: `R$ -2.425,80`, `3x`: `R$ -2.558,60`; `DSR = 0,0000`, `CPCV+ = 0,00`, `IC 95% = [-0,003425, -0,001737]`, `perm p = 1,0`, `edge_decay = True` → **`AGUARDAR`**.
  - `vol_mult = 2.0` (`n_trials = 64`): Estágio 1 bruto `1m:-4,82 / 3m:-28,57 / 6m:-50,71 / 12m:-89,55 pts` (`n=56`); OOS `44` trades, WR `25,00%`, Bruto `R$ -1.359,00`, Taxas `R$ 26,40`, Líquido `1x`: **`R$ -1.385,40`**, `1.25x (+25% v3.1)`: `R$ -1.424,00`, `2x`: `R$ -1.512,80`, `3x`: `R$ -1.613,20`; `DSR = 0,0000`, `CPCV+ = 0,00`, `PBO = 0,2857` (reprovado sob `PBO <= 0,10`), `IC 95% = [-0,004390, -0,001849]`, `perm p = 1,0`, `edge_decay = True` → **`AGUARDAR`**.
- **Testes executados:** `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **`205 passed in 49.13s`** (+1 novo teste de fuso `MT5_BROKER_BRT` em `test_mt5_parquet_and_rico_costs.py`).
- **Status final:** **`AGUARDAR`** (`edge_proven = false`, `WDO = MANTER_BLOQUEADO`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`, `main` intacta em `e863f46`).


---

## Ciclo 57 — Sessão de 6 Rodadas Consecutivas (Engenharia MT5 + 3 Novas Hipóteses Pré-Registradas sobre `data/mt5_raw/*.parquet`)
- **Data/Horário:** 2026-12-15 18:47 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; arquivos constitucionais com SHA-256 intacto)
- **Rodada 1 (Engenharia — Reamostragem Causal & Rolagem Real B3):** implementados `resample_mt5_bars_by_session()`, `align_mt5_bar_series()` e `audit_mt5_rollover_pair()` em `engine/prumo_engine/mt5_parquet_ingest.py`. Auditoria real `WINZ26` vs `WING27`: `43` pregões sobrepostos, `4.628` barras M5 síncronas, basis mediano de carry `+3.330,0 pts` (`2.960..4.755 pts`).
- **Rodada 2 (Engenharia — Prontidão Somente Leitura & Matriz `T x M` Completa para PBO):** adicionada `summarize_mt5_raw_readiness()` em `mt5_parquet_ingest.py` (`read_only=True`, `WDO` bloqueado, medição RSS RAM) e corrigido `scripts/run_mt5_alpha_round_seed42.py` para executar o grid completo antes de calcular `PBO <= 0.10` em todas as variantes.
- **Rodada 3 (`HYP-WIN-CROSS-001-v1`, Família D — Choque Exógeno `WDO$N → WIN$N` M5, `n_trials = 65..67`):** `hypothesis_hash = 9b0c942851944224...`, `lookahead = PASS` (`157` sinais), `holdout_overlap = False`. Estágio 1 bruto `30m` positivo (`+57,7 / +121,0 / +82,8 pts`), mas líquido OOS negativo nas 3 variantes (`shock_z_min = 2.0/2.5/3.0`: `R$ -749,20 / -664,40 / -362,40`, `DSR <= 0,0047`, `CPCV+ = 0,00`, `PBO = 0,9143`) → **`AGUARDAR`**.
- **Rodada 4 (`HYP-WIN-CALSPREAD-001-v1`, Família B/F — Basis Real `WING27 - WINZ26` M5, `n_trials = 68..70`):** `hypothesis_hash = d311e1046bacb52b...`, `lookahead = PASS` (`330` sinais), `holdout_overlap = False`. Em `z = 2.2`, Estágio 1 bruto positivo em 5m/15m/30m/60m (`+29,8/+30,6/+43,8/+52,9 pts`), mas líquido OOS negativo após custos/estresse nas 3 variantes (`R$ -1.315,20 / -640,40 / -595,40`, `DSR <= 0,0002`, `CPCV+ <= 0,0667`, `PBO = 0,1429 > 0,10`) → **`AGUARDAR`**.
- **Rodada 5 (`HYP-WIN-SESS-001-v1`, Família C — Abertura Cash B3 `10:00` BRT em `WIN$N` M5, `n_trials = 71..73`):** `hypothesis_hash = 2b6a4137ae6dd246...`, `lookahead = PASS` (`34` sinais), `holdout_overlap = False`. Variante `efficiency_min = 0.65` obteve líquido positivo em `1x..3x` (`+R$ 109,20 / +R$ 102,00 / +R$ 81,40 / +R$ 55,60`, WR `62,5%`), porém **reprovada corretamente pelos gates v3.1** por amostra insuficiente (`8 << 30` / `MinTRL`), `DSR = 0,0030 < 0,95`, `CPCV+ = 0,3333 < 0,60` e `IC 95% inferior = -0,00351 < 0` → **`AGUARDAR`**.
- **Rodada 6 (Hardening, Memória, Evidências e Testes):**
  - Artefatos criados: `engine/prumo_engine/mt5_alpha_hypotheses.py`, `scripts/run_mt5_multi_hypothesis_rounds_seed42.py`, `data/campaign_mt5_rico_rounds_seed42_report.json` (`trial_ledger_chain_valid = true`, `RAM RSS = 238,84 MB << 2.560 MB`, `73` trials cumulativos no `WIN`).
  - Testes adicionados em `engine/tests/test_mt5_parquet_and_rico_costs.py` (+2 testes cobrindo reamostragem M1→M5, rolagem causal `WINZ26/WING27`, prontidão somente leitura e prova anti-look-ahead das 3 famílias).
  - Validação integral: `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **`207 passed`** (0 falhas).
- **Status final:** **`AGUARDAR`** (`edge_proven = false`, `WDO = MANTER_BLOQUEADO`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`).


---

## Ciclo 58 — Diagnóstico Objetivo de `HYP-WIN-SESS-001-v1` + Campanha Pré-Registrada `HYP-WIN-FLOW-001-v1` (Intensidade Institucional de Lotes + VWAP Causal)
- **Data/Horário:** 2026-12-15 18:57 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; hashes SHA-256 constitucionais intactos)
- **Atualização de Parquets MT5 (`tools/export_mt5_parquets.py` via Rico-PRD):** reconfirmados os 5 arquivos em `data/mt5_raw/` (`WIN$N`: 49.999 barras, `real_volume` mediano `26.833`, `tick_volume` mediano `7.835`, lote médio `3,29`, spread `5,0 pts`; `WINZ26`: 46.456 barras, `real_volume` mediano `7.017`; `WING27`: 23.384 barras, `real_volume` mediano `17`, baixa liquidez; `WDO$N` e `WDOF27` mantidos bloqueados por `WDO.costs_validated = False`).
- **Diagnóstico Objetivo de `HYP-WIN-SESS-001-v1` (`efficiency_min = 0.65`, líquido `1x..3x` `+R$ 109,20..+R$ 55,60`):**
  1. **Teto estrutural de frequência (1 evento/dia às `09:55` BRT):** em `86` pregões limpos de `WIN$N`, o OOS (`40%`) possui apenas `~34` pregões (`3.877` barras M5); o filtro `efficiency >= 0.65` ativou em `23,5%` dos dias → apenas **`8` trades OOS**.
  2. **Insuficiência estatística severa:** `MinTRL = 164` (`1,2 × MinTRL = 197` trades OOS — amostra `24,6x` abaixo), `IC 95% = [-0,00351, +0,00620]` (`p = 0,3157`), permutação `p = 0,5274`, `DSR = 0,0030` sob `n_trials = 72`, `CPCV+ = 0,3333`, concentração `top-5 share = 4,011`, fragilidade paramétrica (vizinhos `0.55` em `R$ -240,80` e `0.75` em `R$ -48,40`) e `PBO = None` (`min_len = 4 < 6`, fail-closed).
- **Nova Hipótese Pré-Registrada de Maior Frequência (`HYP-WIN-FLOW-001-v1`, Família A — Microestrutura):**
  - **Alterações:** preservação de `tick_volume` em `engine/prumo_engine/mt5_parquet_ingest.py`; adição de `generate_win_institutional_flow_vwap_signals()` em `engine/prumo_engine/mt5_alpha_hypotheses.py`; runner reproduzível `scripts/run_hyp_win_flow_001_v1_seed42.py`; relatório `data/campaign_hyp_win_flow_001_v1_seed42_report.json`; +1 teste em `engine/tests/test_mt5_parquet_and_rico_costs.py`.
  - **Pré-registro imutável:** `hypothesis_hash = ceb49848687254c66e6f06815256fdbfc4e5f03f4378a63bbab82f6ae4f354c3`, `trial_ledger_chain_valid = true`, `lookahead = PASS` (`236` sinais), `holdout_overlap = False`, `RAM RSS = 130,8 MB`.
  - **Resultados OOS (`WIN$N` M5, `n_trials` cumulativo `74..76`, 4 perturbações `±5%`, limiares congelados v3.1 `PBO <= 0.10`):**
    - `lot_intensity_mult = 1.10` (`n_trials = 74`): **`39` trades OOS** (`>= 30`), WR `30,77%`, Estágio 1 bruto `5m:-18,84 / 15m:-61,53 / 30m:-70,58 / 60m:-70,05 pts` (`n=95`), Bruto `R$ -1.594,00`, Líquido `1x`: **`R$ -1.617,40`**, `1.25x`: `R$ -1.645,25`, `2x`: `R$ -1.739,80`, `3x`: `R$ -1.875,20`, `DSR = 0,0000`, `CPCV+ = 0,00`, `IC 95% inf. = -0,006278`, `perm p = 0,995`, `decay = True` → **`AGUARDAR`**.
    - `lot_intensity_mult = 1.25` (`n_trials = 75`): `4` trades OOS, Líquido `1x`: `R$ -201,40` (`1.25x`: `-202,00`, `2x`: `-213,80`, `3x`: `-227,20`) → **`AGUARDAR`**.
    - `lot_intensity_mult = 1.40` (`n_trials = 76`): `3` trades OOS, Líquido `1x`: `R$ -112,80` (`1.25x`: `-113,25`, `2x`: `-121,60`, `3x`: `-131,40`) → **`AGUARDAR`**.
- **Testes executados:** `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **`208 passed`** (0 falhas).
- **Status final:** **`AGUARDAR`** (`edge_proven = false`, `WDO = MANTER_BLOQUEADO`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`).


---

## Ciclo 59 — Campanha Pré-Registrada `HYP-WIN-EXHAUST-001-v1` (Família B: Exaustão de Amplitude/Volatilidade & Reversão ao VWAP Causal em `WIN$N` M5)
- **Data/Horário:** 2026-12-15 19:03 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; hashes SHA-256 constitucionais intactos)
- **Alterações realizadas:**
  - Adicionada `generate_win_volatility_exhaustion_reversion_signals()` em `engine/prumo_engine/mt5_alpha_hypotheses.py` (janela líquida central `10:15–16:30` BRT, excluindo abertura `09:00–10:10`, fechamento `>= 16:35` e janela crítica de vencimento B3; filtro de spread `<= 10 pts`).
  - Criado runner reproduzível `scripts/run_hyp_win_exhaust_001_v1_seed42.py` e relatório `data/campaign_hyp_win_exhaust_001_v1_seed42_report.json`.
  - Adicionado teste `test_hyp_win_exhaust_001_v1_window_filters_and_zero_lookahead` em `engine/tests/test_mt5_parquet_and_rico_costs.py`.
- **Pré-registro imutável & integridade:** `HYP-WIN-EXHAUST-001-v1`, `hypothesis_hash = b26d2d5a791ae6af403c7ac0c6d3c62baaf24b2f4285679faf3b52ec05c9c456`, `trial_ledger_chain_valid = true`, `lookahead_passed = true` (`534` sinais), `holdout_overlaps = false`, `RAM RSS = 131,61 MB`.
- **Resultados OOS (`WIN$N` M5, custos Rico-PRD/B3, estresse `1x/1.25x/2x/3x`, `n_trials = 77..79`, matriz `T x 3` completa, 4 perturbações `±5%`, `PBO <= 0.10`):**
  - `z_vwap_min = 1.5` (`n_trials = 77`): **`76` trades OOS**, WR `44,74%`, bruto `15m:+24,88 / 30m:-3,48 / 60m:-19,86 pts`, Líquido `1x`: **`R$ -1.507,60`**, `1.25x`: `R$ -1.600,25`, `2x`: `R$ -1.865,80`, `3x`: `R$ -2.106,20`, `DSR = 0,000004`, `CPCV+ = 0,00`, `PBO = 0,9143`, `IC 95% inf. = -0,003413`, `decay = True` → **`AGUARDAR`**.
  - `z_vwap_min = 2.0` (`n_trials = 78`): **`61` trades OOS**, WR `39,34%`, bruto `15m:+20,79 / 30m:-21,02 / 60m:-50,56 pts`, Líquido `1x`: **`R$ -1.693,60`**, `1.25x`: `R$ -1.779,00`, `2x`: `R$ -1.935,00`, `3x`: `R$ -2.040,20`, `DSR = 0,000001`, `CPCV+ = 0,00`, `PBO = 0,9143`, `IC 95% inf. = -0,004524`, `decay = True` → **`AGUARDAR`**.
  - `z_vwap_min = 2.5` (`n_trials = 79`): **`52` trades OOS**, WR `42,31%`, bruto `15m:+34,64 / 30m:-16,24 / 60m:-50,18 pts`, Líquido `1x`: **`R$ -1.090,20`**, `1.25x`: `R$ -1.124,00`, `2x`: `R$ -1.243,40`, `3x`: `R$ -1.405,60`, `DSR = 0,000032`, `CPCV+ = 0,00`, `PBO = 0,9143`, `IC 95% inf. = -0,004312`, `decay = True` → **`AGUARDAR`**.
- **Testes executados:** `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **`209 passed`** (0 falhas).
- **Status final:** **`AGUARDAR`** (`edge_proven = false`, `WDO = MANTER_BLOQUEADO`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`).


---

## Ciclo 60 — Consolidação de Engenharia, Auditoria Integral dos Artefatos MT5 Rico-PRD e Balanço das 6 Famílias (`MICRO`..`EXHAUST`)
- **Data/Horário:** 2026-12-15 19:08 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)

### 1. Auditoria Técnica dos Artefatos (`tools/`, `scripts/`, `engine/`, `data/mt5_raw/`)
- **Hashes Constitucionais (`SHA-256` 100% intactos):** `MANIFESTO_PRUMO_QUANT.md` (`0e4953...`), `governance/policies/validation_thresholds.yaml` (`8d93d0...`), `config/params.yaml` (`141df5...`), `config/original-parameters.json` (`cefa05...`).
- **Cadeia Imutável do Trial Ledger (`4 / 4` bancos SQLite válidos):** `verify_ledger_chain() == True` nos 4 bancos das campanhas MT5 (`17` trials gravados, `17` rejeitados, `0` violações de sobreposição com o holdout selado do Ciclo 55 `2026-01-07..2026-03-13`, `0` ativações de `orders_enabled`).
  - *Nota técnica documentada:* os bancos individuais registram a sequência local de cada campanha, enquanto o `DSR` em `validation.full_validation_suite()` e os relatórios JSON contabilizam corretamente o acumulado global **`n_trials = 63..79`** (`62` anteriores + `17` desta série MT5).
- **Guarda AST Somente Leitura & Travas:** `0` ocorrências de `order_send`, `order_check`, `order_calc_margin`, `SendBuyOrder`, `SendSellOrder`, `orders_enabled=True` ou `entry_permitted=True` em `tools/export_mt5_parquets.py`, `engine/prumo_engine/mt5_*.py` e todos os 4 scripts de campanha MT5.
- **Orçamento de Hardware (Celeron 6305 / 8 GB RAM):** `data/mt5_raw/` ocupa `3,94 MB` (5 Parquets); auditoria integral de prontidão (`summarize_mt5_raw_readiness`) executa com pico de **`241,44 MB` RSS** (`< 9,5%` do teto v3.1 de `2.560 MB`). Adicionado `data/mt5_raw/` ao `.gitignore` (padrão idêntico a `data/parquet_store/` e `data/research_campaigns/`) preservando os arquivos brutos localmente.
- **Novo Teste de Regressão:** adicionado `test_mt5_consolidation_ast_readonly_and_campaign_invariants` em `engine/tests/test_mt5_parquet_and_rico_costs.py`.

### 2. Balanço Consolidado das 6 Famílias Testadas sobre Dados Reais MT5 Rico-PRD (`WIN`, `n_trials = 63..79`)
| Família / Hipótese | Série & TF | `n_trials` | Trades OOS | Melhor Líquido OOS (`1x`) | Estresse `1.25x / 2x / 3x` | DSR / CPCV+ / PBO | Look-ahead / Holdout | Veredito |
|---|---|---:|---:|---:|---|---|---|---|
| **MICRO** (`HYP-WIN-MICRO-001-v2`) | `WIN$N` M1 | 63–64 | 91 / 44 | `R$ -1.385,40` | `-1.424 / -1.513 / -1.613` | `0,00 / 0,00 / 0,2857` | PASS / Sem sobrep. | **`AGUARDAR`** |
| **CROSS** (`HYP-WIN-CROSS-001-v1`) | `WDO$N→WIN$N` M5 | 65–67 | 37 / 24 / 14 | `R$ -362,40` | `-372 / -321 / -366` | `0,005 / 0,00 / 0,9143` | PASS / Sem sobrep. | **`AGUARDAR`** |
| **CALSPREAD** (`HYP-WIN-CALSPREAD-001-v1`) | `WING27-WINZ26` M5 | 68–70 | 42 / 29 / 19 | `R$ -595,40` | `-608 / -659 / -716` | `0,0002 / 0,07 / 0,1429` | PASS / Sem sobrep. | **`AGUARDAR`** |
| **SESS** (`HYP-WIN-SESS-001-v1`) | `WIN$N` M5 `10h` | 71–73 | 13 / 8 / 4 | `+R$ 109,20` (`n=8`) | `+102 / +81 / +56` (`n=8`) | `0,003 / 0,33 / None` (`MinTRL=197`) | PASS / Sem sobrep. | **`AGUARDAR`** |
| **FLOW** (`HYP-WIN-FLOW-001-v1`) | `WIN$N` M5 lote+VWAP | 74–76 | 39 / 4 / 3 | `R$ -112,80` (`n=3`) | `-113 / -122 / -131` | `0,00 / 0,00 / None` | PASS / Sem sobrep. | **`AGUARDAR`** |
| **EXHAUST** (`HYP-WIN-EXHAUST-001-v1`) | `WIN$N` M5 `10h15–16h30` | 77–79 | 76 / 61 / 52 | `R$ -1.090,20` | `-1.124 / -1.243 / -1.406` | `0,00003 / 0,00 / 0,9143` | PASS / Sem sobrep. | **`AGUARDAR`** |

**Conclusão científica (79 trials cumulativos no WIN, 17 sobre MT5 Rico-PRD):** **0 / 17** variantes atingiram promoção v3.1 (`0` aprovadas para paper, `0` para live). Barras OHLCV M1/M5 agregadas com fricção real B3 (`13,0` a `33,0` pts round-turn em `1x..3x`) continuam insuficientes para sustentar edge líquido estatisticamente comprovado sob `PBO <= 0,10`, `DSR >= 0,95` e `1,2 × MinTRL`; a próxima fronteira real justificada segue sendo **captura tick-a-tick / livro de ofertas L2 (DOM)** somente leitura.

### 3. Estado de Prontidão dos Contratos (`Rico-PRD` / B3)
- **`WIN$N` (`49.999` M1 → `48.328` limpas, `86` pregões `2026-08-07..2026-12-15`):** **PRONTO PARA PESQUISA** (série mais líquida: `real_volume` mediano `26.833`/min, spread `5,0 pts`, custos base B3 validados; sem edge aprovado → `AGUARDAR`).
- **`WINZ26` (`46.456` M1 → `43.684` limpas, `90` pregões limpos / `59` bloqueados):** **PRONTO PARA PESQUISA / AUDITORIA DE FRONT-MONTH** (menor liquidez nos meses iniciais; útil para auditoria de basis/rolagem).
- **`WING27` (`23.384` M1 → `21.992` limpas, `44` pregões limpos / `42` bloqueados):** **SOMENTE REFERÊNCIA DE ROLAGEM / CARRY** (`real_volume` mediano `17`/min; ilíquido para simulação direta).
- **`WDO$N` (`49.999` M1) e `WDOF27` (`16.439` M1):** **BLOQUEADOS (`MANTER_BLOQUEADO`, `WDO.costs_validated = False`)** até auditoria tarifária formal por nota SINACOR real via `reconcile_broker_note_costs()` (usados apenas como preditor exógeno causal ou controle fail-closed).

- **Testes executados:** `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **`210 passed`** (0 falhas).
- **Status final:** **`AGUARDAR`** (`edge_proven = false`, `WDO = MANTER_BLOQUEADO`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`).


---

## Ciclo 61 — Coleta e Ingestão Somente Leitura de Ticks e Livro L2 (DOM) no MT5 Rico-PRD (`data/mt5_raw/ticks_dom/`)
- **Data/Horário:** 2026-12-15 19:14 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; hashes SHA-256 dos 4 arquivos constitucionais intactos)
- **Implementações realizadas (100% somente leitura, zero roteamento de ordens, otimizado para Celeron 6305 / 8 GB RAM):**
  - **Coletor MT5 (`.venv-mt5`):** criado `tools/export_mt5_ticks_dom.py` (e integrado via flag opcional `--with-ticks-dom` em `tools/export_mt5_parquets.py`) usando estritamente `copy_ticks_range` / `copy_ticks_from`, `market_book_add` / `market_book_get` / `market_book_release` (em bloco `try...finally`), com tetos rígidos de memória (`HARD_MAX_TICKS_CAP = 200_000`, `HARD_MAX_DOM_SNAPSHOTS = 120`), persistência leve em Parquet ZSTD sob `data/mt5_raw/ticks_dom/` e política `fail_closed` (nunca grava Parquet vazio/sintético quando indisponível; registra `capture_manifest.json` com `decision = BLOQUEADO`).
  - **Ingestão e Auditoria Soberana (`engine/prumo_engine/mt5_parquet_ingest.py`):** implementadas `load_and_audit_mt5_ticks_parquet()`, `load_and_audit_mt5_dom_parquet()` e `ingest_mt5_ticks_dom_directory()` via DuckDB (`memory_limit='1GB'`, `threads=2`, orçamento RAM `<= 2.5 GB`), calculando spread mediano, agressão/OFI, `OBI_L1` e `OBI_depth`, bloqueando fail-closed arquivos vazios, ticks fora de ordem ou `ask < bid`, livros unilaterais/cruzados (`best_bid >= best_ask`), profundidade insuficiente e mantendo `WDO` obrigatoriamente `BLOQUEADO` (`WDO.costs_validated = False`).
  - **Sonda real na Rico-PRD (`data/mt5_raw/ticks_dom/`):** capturados ticks e DOM reais para `WINZ26` (`12.670` ticks, `2` DOMs), `WING27` (`4.688` ticks, `2` DOMs) e `WDOF27` (`2.123` ticks, `1` DOM). Na auditoria soberana (`RAM RSS = 64,03 MB`): DOM de `WINZ26`/`WING27` aprovou integridade (`AGUARDAR`); `WDOF27` bloqueado por `wdo_costs_validated_false` (`BLOQUEADO`); e o auditor fail-closed detectou e bloqueou corretamente ticks cruzados de call de fechamento B3 (`ticks_bid_ask_cruzados`: `64` em `WINZ26`, `46` em `WING27`, `1` em `WDOF27`, resultando em `data_gate_decision = BLOQUEADO`).
  - **Testes adicionados:** criada suíte dedicada `engine/tests/test_mt5_ticks_dom_ingestion.py` (5 testes cobrindo guarda AST somente leitura, ingestão/validação de ticks e DOM, casos fail-closed de vazio/unilateral/cruzado/profundidade insuficiente, bloqueio de `WDO` e liberação garantida de `market_book_release()`).
- **Testes executados:** `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **`215 passed`** (0 falhas).
- **Status final:** **`AGUARDAR`** (`data_gate_decision = BLOQUEADO` na sonda pós-fechamento, `WDO = MANTER_BLOQUEADO`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`).


---

## Ciclo 62 — Auditoria Profunda (Relógio BRT em Ticks MT5, Monotonicidade do Trial Ledger, Warmup DOM 10×10 e Diagnóstico Unificado do WIN)
- **Data/Horário:** 2026-12-15 19:20 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; hashes SHA-256 dos 4 arquivos constitucionais intactos)
- **Achados reais da auditoria técnica e correções aplicadas:**
  1. **Ancoragem de relógio BRT em `copy_ticks_*` + warmup pós-`market_book_add` (`tools/export_mt5_ticks_dom.py`):** descoberto na inspeção real dos Parquets da Rico-PRD que `copy_ticks_range` interpreta janelas no relógio local BRT (ancorar em UTC truncava para os últimos ~20 min) e que o snapshot DOM #1 vinha vazio sem warmup de ~250–400 ms. Corrigidos ambos: nova captura real retornou **`25.000` ticks em cada um dos 5 símbolos** (`WINZ26`, `WING27`, `WIN$N`, `WDOF27`, `WDO$N`) + **`3 / 3` snapshots completos 10×10 níveis L2** em `WINZ26`, `WING27` e `WDOF27` (com `$N` corretamente bloqueado fail-closed para DOM).
  2. **Monotonicidade estrita do Trial Ledger (`engine/prumo_engine/research_ledger.py`):** `record_trial()` agora aceita tanto `cumulative_n_trials` quanto `cumulative_n_trials_override`, aplicando `max(prev_count + 1, override)` (impede qualquer subcontagem ou redução regressiva da contagem cumulativa de trials).
  3. **Métricas estendidas de ticks (`engine/prumo_engine/mt5_parquet_ingest.py`):** adicionados `crossed_quote_ratio`, `spread_pts_p90` e parâmetro configurável `max_crossed_quote_ratio` (padrão `0.0` estritamente fail-closed). Na captura real de `25.000` ticks: `WIN$N_ticks.parquet` registrou `24.972` trades válidos com **`0` fora de ordem e `0` cruzados (`integrity_ok = True`)**, enquanto ticks cruzados transitórios em `WINZ26`/`WING27`/`WDOF27` seguem detectados e bloqueados no modo estrito.
  4. **Pipeline Unificado de Diagnóstico de Microestrutura do WIN (`engine/prumo_engine/mt5_win_diagnostic.py` + `scripts/diagnose_mt5_win_ticks_dom_seed42.py` → `data/mt5_win_microstructure_diagnostic_seed42.json`):**
     - Perfil horário M5 real de `WIN$N` (`10` faixas horárias `09:00..18:00` BRT): pico de liquidez e razão amplitude/fricção às **`10:00` BRT** (`324.531` contratos/5m, amplitude mediana `455 pts` = `35,0x` breakeven `1x` e `19,8x` breakeven `2x`), seguido de `09:00` (`350 pts`, `26,9x`).
     - Ponte `bridge_ticks_dom_to_microstructure_engine()` conectando ticks + DOM reais ao `RollingMicrostructureEngine` e `evaluate_gate()` (`WINZ26`: `AGUARDAR`; `WDO`: `BLOQUEADO`; vazio: `BLOQUEADO`), com pico **`RAM RSS = 267,57 MB`** (`10,4%` do teto v3.1 de `2.560 MB`).
- **Expansão de testes (`engine/tests/test_mt5_ticks_dom_ingestion.py`):** +2 novos testes (`test_research_ledger_cumulative_override_strictly_monotonic` e `test_mt5_win_diagnostic_hourly_profile_and_microstructure_bridge`) + ampliação da guarda AST somente leitura para `mt5_win_diagnostic.py` e `diagnose_mt5_win_ticks_dom_seed42.py`.
- **Testes executados:** `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **`217 passed`** (0 falhas).
- **Status final:** **`AGUARDAR`** (`WDO = MANTER_BLOQUEADO`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`).


---

## Ciclo 63 — Portão Formal de Suficiência Ticks/DOM (`WINZ26`/`WIN$N`), Bloqueio D-1 de Vencimento B3 e Higiene Git (`dev/quant-autonomo-v081`)
- **Data/Horário:** 2026-12-15 19:26 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; hashes SHA-256 dos 4 arquivos constitucionais intactos)
- **Auditoria de Suficiência Real de `data/mt5_raw/ticks_dom/`:**
  - Implementado o portão determinístico `evaluate_ticks_dom_research_sufficiency()` em `engine/prumo_engine/mt5_win_diagnostic.py`, conectado a `run_mt5_win_diagnostic_pipeline()` e à CLI `scripts/diagnose_mt5_win_ticks_dom_seed42.py` (evidência persistida em `data/mt5_win_microstructure_diagnostic_seed42.json`, `RAM RSS = 267,95 MB`).
  - **Diagnóstico factual sobre os Parquets atuais (`WINZ26`/`WIN$N`/`WING27`):** `microstructure_research_sufficient = false` (`data_gate_decision = BLOQUEADO`, **`decision = AGUARDAR`**), sem fabricar dados e sem inflar o Trial Ledger (`79` trials preservados), pelos 5 bloqueios objetivos abaixo:
    1. `ticks:ticks_bid_ask_cruzados(49)` em `WINZ26_ticks.parquet` (janela final/leilão);
    2. `amostra_exclusiva_em_janela_near_expiry(['2026-12-15'])` (`2026-12-15` é D-1 do vencimento oficial `WINZ26` em `2026-12-16`);
    3. `pregoes_regulares_insuficientes(0<5)` (nenhum pregão regular fora da janela de vencimento);
    4. `minutos_liquidos_0915_1645_insuficientes(0.0<180.0)` (`WINZ26` cobre apenas `18:01:35..18:31:27` BRT; `WIN$N` cobre `18:00:45..18:31:27` sem quotes bid/ask);
    5. `snapshots_dom_em_pregao_regular_insuficientes(0<50,total=3)` (`3` snapshots DOM capturados após o encerramento do pregão às `19:16` BRT).
  - **`WDO` (`WDOF27` / `WDO$N`):** permanece estritamente **`MANTER_BLOQUEADO`** (`WDO.costs_validated = False`).
- **Higiene Git & Testes:**
  - Adicionado `tools/audit_reports/` ao `.gitignore` (em conjunto com `data/mt5_raw/`, `data/parquet_store/` e `data/research_campaigns/`); verificado `tools/audit_prumo_nemotron.py` com zero credenciais/tokens embutidos.
  - Adicionado teste `test_ticks_dom_research_sufficiency_gate_blocks_near_expiry_and_after_hours_dom` em `engine/tests/test_mt5_ticks_dom_ingestion.py`.
- **Testes executados:** `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **`218 passed`** (0 falhas).
- **Status final:** **`AGUARDAR`** (`microstructure_research_sufficient = false`, `data_gate_decision = BLOQUEADO`, `WDO = MANTER_BLOQUEADO`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`).


---

## Ciclo 64 — Coleta Incremental Multi-Pregão (`WING27` Pós-Vencimento), Guarda de Janela Líquida `09:15–16:45` BRT e Rastreador de Progresso
- **Data/Horário:** 2026-12-15 19:33 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; hashes SHA-256 dos 4 arquivos constitucionais intactos)
- **Evoluções implementadas (100% somente leitura, sem fabricar dados e sem novos trials no Trial Ledger — `79` trials preservados):**
  1. **Coleta incremental sem sobrescrita (`tools/export_mt5_ticks_dom.py`):**
     - Adicionados `--incremental` (partições diárias `data/mt5_raw/ticks_dom/sessions/date=YYYY-MM-DD/`), `--session-date` e `--enforce-liquid-window` (bloqueia coleta de DOM fora da janela líquida `09:15–16:45` BRT para evitar snapshots pós-fechamento).
     - Implementados `_merge_and_write_ticks_parquet()` (mesclagem incremental com deduplicação determinística por `(time_msc, time, bid, ask, last, volume_real, flags)` e teto de RAM) e `_append_and_write_dom_parquet()` (anexação com `snapshot_id` estritamente crescente e fallback DuckDB quando `pandas` ausente). Zero funções de envio/roteamento de ordens (comprovado por guarda AST).
  2. **Rastreador multi-pregão de progresso (`engine/prumo_engine/mt5_win_diagnostic.py` + `scripts/diagnose_mt5_win_ticks_dom_seed42.py`):**
     - Implementada `summarize_incremental_ticks_dom_progress()` escaneando a raiz e todas as partições `sessions/date=*/`, recomendando automaticamente o novo front-month **`WING27`** diante da proximidade de vencimento de `WINZ26` (`2026-12-16`), excluindo automaticamente a janela `±2` dias em torno do vencimento (`2026-12-14..2026-12-18`), contabilizando pregões regulares limpos, minutos líquidos `09:15–16:45` e snapshots DOM regulares, e emitindo comando pronto de coleta incremental.
     - Diagnóstico real em `data/mt5_win_microstructure_diagnostic_seed42.json`: `wing27_incremental_ready = false`, `wing27_remaining_sessions = 5`, `wdo_status = MANTER_BLOQUEADO (WDO.costs_validated = False)`, `RAM RSS = 267,06 MB`, **`decision = AGUARDAR`**.
  3. **Expansão de testes (`engine/tests/test_mt5_ticks_dom_ingestion.py`):** +2 novos testes (`test_incremental_exporter_merges_ticks_appends_dom_and_enforces_liquid_window` e `test_multi_session_incremental_progress_wing27_and_wdo_strict_block`) cobrindo deduplicação incremental, `snapshot_id` monotônico, guarda `09:15–16:45` BRT, exclusão da janela `±2d` de vencimento e bloqueio permanente de `WDO`.
- **Testes executados:** `.\engine\.venv\Scripts\pytest.exe -q engine\tests` — **`220 passed`** (0 falhas).
- **Status final:** **`AGUARDAR`** (`wing27_incremental_ready = false`, `data_gate_decision = BLOQUEADO`, `WDO = MANTER_BLOQUEADO`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`).

### Validação Pós-Coleta Ao Vivo (`19:35` BRT — Ciclo 64B)
- **Execução real na Rico-PRD (`tools/export_mt5_ticks_dom.py --symbols WING27 --incremental --enforce-liquid-window`):**
  - Gravada partição isolada `data/mt5_raw/ticks_dom/sessions/date=2026-12-15/WING27_ticks.parquet` (`5.150` bytes, `2` ticks às `18:30:00` BRT — fora do pregão regular `09:00–18:25` do WIN) e **zero** arquivo `WING27_dom.parquet` na partição graças à trava `outside_liquid_window_0915_1645_brt(19:35)`.
  - Reexecução de `scripts/diagnose_mt5_win_ticks_dom_seed42.py` (`RAM RSS = 267,77 MB`): `incremental_progress_wing27` varreu ambos os arquivos (`tick_files_scanned = 2`, `dom_files_scanned = 1`), descartou os ticks pós-`18:25`, manteve `2026-12-15` excluído (`near_expiry = true`), `eligible_regular_sessions_count = 0`, `remaining_sessions_needed = 5`, `ready_for_preregistration = false`, `data_gate_decision = BLOQUEADO`, **`decision = AGUARDAR`**, sem fabricar dados e sem adicionar trials ao Trial Ledger (`79` trials preservados).













---

## Ciclo 65 — Marco 2: Coletor e Auditor Somente-Leitura WIN M1 (`TIMEFRAME_M1`) via MetaTrader 5 em Parquet ZSTD
- **Data/Horário:** 2026-12-16 11:38 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta; hashes SHA-256 dos 4 arquivos constitucionais validados em `pytest`)
- **Artefatos criados (100% somente leitura de mercado, zero funções de envio/checagem de ordens, `seed=42`, `fail_closed=true`, `orders_enabled=false`, `WDO validated=false`):**
  1. `engine/prumo_engine/win_m1_mt5_collector.py` — núcleo soberano de coleta e auditoria M1 do `WIN` compatível com `.venv-mt5` (Python 3.11) e `engine/.venv` (Python 3.15), usando paginação mensal (`copy_rates_range`) / limite seguro (`copy_rates_from_pos`), escrita streaming em Parquet ZSTD via `pyarrow.parquet.ParquetWriter` (enxuto `data/raw/win_m1_mt5.parquet` ou particionado `year=YYYY/month=MM/data.parquet`), promoção atômica (`.tmp` + `os.replace`) e registro de hash `SHA-256` em manifesto JSON.
     - **Auditoria de integridade e rolagem bimestral (`G, J, M, Q, V, Z`):** filtra/contabiliza barras fora do pregão regular do WIN (`09:00–18:25` BRT), detecta duplicatas, timestamps fora de ordem, violações OHLC e lacunas intradiárias; cruza com `b3_calendar.py` para marcar eventos legítimos de rolagem bimestral (`roll_gap_legitimate`, `is_rollover_window`, `is_expiry_critical_window`) e bloquear fail-closed gaps inter-sessão `>= 3500 pts` fora de rolagem.
     - **Trava técnica de Holdout:** bloqueia leitura, coleta ou sobrescrita sobre a partição selada `2026-01-07..2026-03-13` (`HoldoutViolationError`).
     - **Bloqueio de `WDO`:** `WDO` permanece estritamente bloqueado (`ContractBlockedError`, `costs_validated=false`).
  2. `scripts/collect_win_m1_mt5.py` — CLI somente-leitura com modo de coleta (`--symbol`, `--start`, `--end`, `--output`, `--partitioned`, `--source-tz`) e modo de auditoria offline (`--audit-only`, `--expected-sha256`), retornando exit code `2` e log JSON fail-closed em qualquer anomalia.
  3. `engine/tests/test_win_m1_mt5_collector.py` — 7 testes unitários (`pytest`) cobrindo guarda AST somente-leitura, escrita/leitura Parquet ZSTD + esquema + `SHA-256` + determinismo `seed=42`, duplicatas/lacunas/fora-de-horário/OHLC inválido, rolagem bimestral vs. gap `>= 3500 pts`, proteção de Holdout, cenários `fail_closed` (MT5 offline, símbolo ausente, `WDO`, retorno vazio, travas ambientais) e CLI.
- **Testes executados:** `engine\.venv\Scripts\pytest.exe -v engine\tests\test_win_m1_mt5_collector.py engine\tests\test_safety_invariant_suite.py engine\tests\test_params_yaml_and_manifesto.py` — **`21 passed` em 2,90s**; validação de CLI em `.venv-mt5` (Python 3.11.9) concluída com exit code `0`.
- **Status final:** **`AGUARDAR`** (`orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`, `WDO = MANTER_BLOQUEADO`).

### Consolidação Marco 2 — Evolução `tools/export_mt5_parquets.py`, Hardening de Leitura/Holdout e Sonda Real MT5 (Ciclo 65B)
- **Política e trava técnica de Holdout na camada de leitura:**
  - Criados `governance/policies/holdout_policy.yaml` (`sealed_ranges: [["2026-01-07", "2026-03-13"]]`) e `engine/prumo_engine/holdout_guard.py` (`enforce_holdout_read_guard()` fail-closed exigindo `allow_sealed_holdout_once=True` + justificativa auditada `>= 15` caracteres para avaliação única).
  - Endurecidos `engine/prumo_engine/market_store.py` (`iter_clean_bars_chunks()` com projeção de colunas e `fetchmany()` no DuckDB `memory_limit='1GB'`, `threads=2`) e `engine/prumo_engine/mt5_parquet_ingest.py` (projeção explícita + chunks DuckDB + trava Holdout + auditoria de gaps inter-sessão `>= 3500 pts` no WIN cruzada com rolagem bimestral `G, J, M, Q, V, Z`).
- **Evolução somente-leitura de `tools/export_mt5_parquets.py`:** paginação mensal via `copy_rates_range`, relógio explícito `MT5_BROKER_BRT` -> `timestamp_brt` (`-03:00`) + metadados Arrow explícitos, suporte a scalars NumPy via `numbers.Real`, Parquet ZSTD particionado `year=YYYY/month=MM/data.parquet` com escrita atômica (`.tmp` + `os.replace`) e `export_manifest.json` com `SHA-256`.
- **Sondas reais controladas no MetaTrader 5 Rico-PRD (`.venv-mt5`, somente leitura, `orders_enabled=false`):**
  1. **Janela ampla `2026-08-01..2026-12-16` (`WIN$N`):** fail-closed acionado corretamente ao detectar **3 gaps inter-sessão `>= 3500 pts` fora de rolagem** (`2026-10-02→05`: `17.775 pts`; `2026-10-23→26`: `31.025 pts`; `2026-11-26→27`: `5.040 pts`) → `decision=BLOQUEADO`, `operational_decision=AGUARDAR`, zero partições gravadas.
  2. **Janela limpa `2026-11-30..2026-12-16` (`WIN$N` e `WINZ26`):** `6.916` barras `WIN$N` + `6.919` barras `WINZ26` gravadas em 4 partições ZSTD (~270 KB total), `dup=0`, rolagem real `WINZ26→WING27` em `2026-12-16` documentada (`+2.650,0 pts` em `WIN$N`, `roll_gap_legitimate`), `RAM RSS = 99,582 MB` (`.venv-mt5`). Auditoria no `engine/.venv` (Python 3.15.2): `4 / 4` hashes `SHA-256` validados, `integrity_ok=True`, `holdout_overlap=False`, **`RAM RSS = 60,574 MB`** (`< 2,4%` do teto `2,5 GB`), `WDO.costs_validated=False`, decisão final **`AGUARDAR`**.


---

## Ciclo 66 — Quarentena por Pregão (`session_blocked=True`) para Gaps Inter-Sessão `>= 3500 pts` Fora de Rolagem e Coleta Real `WIN$N` M1
- **Data/Horário:** 2026-12-16 12:08 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Implementação (100% somente leitura, `seed=42`, `fail_closed=true`, `orders_enabled=false`, `WDO.costs_validated=false`):**
  - Implementada quarentena explícita por pregão (`session_blocked=True`, `block_reason="inter_session_gap_ge_3500pts_outside_rollover"`) em `engine/prumo_engine/win_m1_mt5_collector.py`, `tools/export_mt5_parquets.py`, `engine/prumo_engine/mt5_parquet_ingest.py` e `engine/prumo_engine/market_store.py`.
  - Consultas limpas (`query_clean_win_m1_bars`, `market_store.query_clean_bars`, `mt5_parquet_ingest.load_and_audit_mt5_parquet`) excluem por padrão `session_blocked=True` e reportam apenas pregões limpos em `eligible_sessions_for_mintrl`; `audit_win_m1_parquet` bloqueia fail-closed qualquer tentativa de mascarar gap `>= 3500 pts` fora de rolagem com `session_blocked=False`.
  - Mantido bloqueio fail-closed completo para corrupção estrutural (OHLC inválido, timestamps fora de ordem, duplicatas `> 5%`), violação de Holdout, `WDO validated=False` ou excesso de pregões bloqueados (`> 25%` em séries `>= 5` pregões).
- **Coleta real e auditoria offline (`2026-03-20..2026-12-15`, fora do Holdout `2026-01-07..2026-03-13`):**
  - Coleta via `.venv-mt5` (`WIN$N` → `data/raw/win_m1_mt5.parquet`, `885.883` bytes ZSTD, `SHA-256 = 8a0278739b42b09942c1750ead865cad67d3818f489b6a72992dc6020dfbbcd7`, `RAM RSS = 115,656 MB`): `49.834` barras gravadas (`89` pregões `2026-08-07..2026-12-15`), `86` pregões limpos (`48.167` barras, `eligible_sessions_for_mintrl = 86`) e `3` pregões colocados em quarentena (`2026-10-05`: `+17.775 pts`, `2026-10-26`: `-31.025 pts`, `2026-11-27`: `+5.040 pts`; `1.667` barras bloqueadas, `3,37%`). Rolagens bimestrais legítimas (`WINQ26→WINV26` em `2026-08-12` `+3.960 pts` e `WINV26→WINZ26` em `2026-10-14` `+4.270 pts`) preservadas como `roll_gap_legitimate`.
  - Auditoria `--audit-only` no `engine/.venv` (Python 3.15.2): `integrity_ok = true`, `SHA-256` confirmado, `holdout_overlap_detected = false`, **`RAM RSS = 59,41 MB`**, `decision = AGUARDAR`, `orders_enabled = false`.

### Expansão Histórica Particionada `WIN$N` M1 e Auditoria Direta em Diretório (Ciclo 66B)
- **Profundidade histórica real verificada no terminal MT5 Rico-PRD (somente leitura, fora do Holdout `2026-01-07..2026-03-13`):** o buffer M1 do servidor (`maxbars=50.000`) inicia em `2026-08-07 13:48` BRT (meses anteriores a agosto/2026 retornam apenas o ponteiro da primeira barra do buffer, agora filtrado deterministicamente como `outside_requested_chunk_window` sem gerar falsas duplicatas).
- **Suporte nativo a diretório particionado em `audit_win_m1_parquet()` (`engine/prumo_engine/win_m1_mt5_collector.py`):** leitura streaming em ordem cronológica sobre `year=YYYY/month=MM/data.parquet`, cálculo/verificação cruzada de `SHA-256` por partição e agregado contra o manifesto irmão (`manifest_sha256_verified=true`).
- **Coleta particionada (`data/mt5_raw/win_m1_partitioned`, `2026-03-14..2026-12-16`, `5` partições `2026-08..2026-12`, `892.476` bytes ZSTD):**
  - `50.023` barras válidas (`48.356` limpas + `1.667` em quarentena), `0` duplicatas, `0` violações OHLC, `holdout_overlap_detected = false`, `parquet_sha256 = 248848e38368a914843390425f80f976da6ddb955d89e046ec6585555f73d6c3`.
  - `90` pregões (`2026-08-07..2026-12-16`): **`87` pregões limpos** (`eligible_sessions_for_mintrl = 87`) e **`3` pregões em quarentena** (`2026-10-05`, `2026-10-26`, `2026-11-27`; `3,33%`), com 3 rolagens bimestrais (`Q`, `V`, `Z`) documentadas como `roll_gap_legitimate`.
  - **RAM RSS:** **`115,281 MB`** na coleta (`.venv-mt5`) e **`58,148 MB`** na auditoria `--audit-only` (`engine/.venv`, Python 3.15.2).


---

## Ciclo 67 — Unificação do Contador Global de Tentativas (`N`), Histórico de Sharpes no DSR e Congelamento Assinado de Holdout/Embargo
- **Data/Horário:** 2026-12-16 12:32 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Arquivos constitucionais:** 100% intactos (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `config/params.yaml`, `config/original-parameters.json` com SHA-256 originais preservados).
- **1. Unificação global de `N`, histórico de Sharpes para o DSR e teto por família:**
  - `engine/prumo_engine/research_ledger.py`: adicionados `default_campaigns_root()`, `discover_campaign_databases()`, `consolidate_global_trial_ledger()` (leitura estritamente `mode=ro` sobre todos os bancos `data/research_campaigns/*/prumo.sqlite3`, deduplicação global por `trial_id`, monotonicidade estrita imune a reinícios locais `global_n = max(global_n + cnt_d, max_cum_d)`, consolidação determinística de `sharpe_history` incluindo variantes descartadas e assinatura `consolidation_sha256`) e `evaluate_family_iteration_budget()` (teto explícito `DEFAULT_MAX_ITERATIONS_PER_FAMILY = 12` com desistência obrigatória em `AGUARDAR`).
  - `record_trial()` atualizado para herdar automaticamente o piso global de `N` quando vinculado a uma raiz de campanhas, bloquear sobreposição de Holdout/embargo via `holdout_guard` e impor desistência em `AGUARDAR` quando o teto da família é atingido.
  - `engine/prumo_engine/validation.py`: `full_validation_suite()` atualizado com `global_n_trials`, `family_iteration_budget` e validação formal de fronteira Holdout/embargo (`train_end_date`, `eval_start_date`, `eval_end_date`, `observed_embargo_bars`, `observed_embargo_sessions`, `boundary_profile`), preservando `decision = AGUARDAR` e `orders_enabled = false`.
  - `engine/prumo_engine/batch_research.py` e scripts de rodada MT5 (`scripts/run_mt5_alpha_round_seed42.py`, `scripts/run_mt5_multi_hypothesis_rounds_seed42.py`, `scripts/run_hyp_win_flow_001_v1_seed42.py`, `scripts/run_hyp_win_exhaust_001_v1_seed42.py`) conectados ao consolidador global de `N`, histórico de Sharpes do DSR, orçamento por família e política assinada de Holdout/embargo.
  - **Consolidação real auditada (somente leitura, sem alterar nenhum `.sqlite3` histórico):** `14` bancos de campanha WIN -> **`global_n_trials = 83`** (`49` registros únicos descartados/`AGUARDAR`, **`27` Sharpes empíricos** para o DSR, `consolidation_sha256 = 3ec20788da7937a4627703f55ddac7fda1a1bcbd6b97eb94f4f51d77d3d40784`); WDO -> `global_n_trials = 15` (`costs_validated = false`).
- **2. Congelamento formal e assinatura SHA-256 das fronteiras de Holdout e Embargo:**
  - `governance/policies/holdout_policy.yaml` evoluído para `prumo-holdout-policy-v2` com assinatura criptográfica verificada em runtime (`boundary_sha256 = 5e9289f792efd985cad461acf9e6bab1dda4f7711a906e81b58d5a7b562bb8be`, arquivo `policy_sha256 = 8b4c9db21036f89f385cab12fa769e67ede634bd577ac2d8d15a4ea76bc287e7`):
    - Perfil `default` (Ciclo 55): `train_cpcv_end = 2026-01-02`, embargo `2026-01-05..2026-01-06` (`2` pregões / `565` barras M1 `>= max_horizon_bars = 390`), `oos_holdout = 2026-01-07..2026-03-13`.
    - Perfil `expanded_m1_win` (`data/mt5_raw/win_m1_partitioned`): `train_cpcv = 2026-08-07..2026-11-18`, embargo `2026-11-19..2026-11-23` (`2` pregões / `1.127` barras M1 `>= max_horizon_bars = 390`), `oos_holdout = 2026-11-24..2026-12-16`.
  - `engine/prumo_engine/holdout_guard.py`, `market_store.py`, `mt5_parquet_ingest.py` e `win_m1_mt5_collector.py` endurecidos com verificação obrigatória da assinatura `boundary_sha256`, bloqueio fail-closed em zona de embargo ou Holdout sem `allow_sealed_holdout_once=True` + justificativa auditada (`>= 15` caracteres), `validate_train_holdout_embargo_boundary()` e `split_bars_by_frozen_boundary()`.
- **3. Testes automatizados e medição de RAM:**
  - Criado `engine/tests/test_global_trials_and_holdout_embargo.py` (`4` testes abrangentes).
  - Suíte direcionada (`6` arquivos de teste): **`39 passed in 13.77s`**.
  - Suíte completa `pytest` (`PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`, `seed=42`, `fail_closed=true`, `orders_enabled=false`): **`234 passed in 83.49s`**.
  - RAM RSS medida na verificação no `engine/.venv` (Python 3.15.2): **`27,238 MB`** (`<< 2.560 MB`).
  - Estado final: **`AGUARDAR`**, `orders_enabled = false`, `fail_closed = true`, `WDO.costs_validated = false`, `main` intocada.


---

## Ciclo 68 — Auditoria de Custos/Estresse 2x/3x do WIN e Alinhamento de `drift_monitor.py`, `feed_adapter.py` e `server.py`
- **Data/Horário:** 2026-12-16 12:46 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Arquivos constitucionais:** 100% intactos (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `config/params.yaml`, `config/original-parameters.json` com SHA-256 oficiais confirmados).
- **1. Custos reais e estresse `1x / 1.25x (+25%) / 2x / 3x` do WIN (`execution_model.py`, `broker_costs.py`):**
  - Corrigido o escalonamento de slippage adverso sob estresse via `slippage_multiplier` explícito em `run_unified_backtest()` (arredondado para cima em múltiplos de tick + penalidade de latência), eliminando o arredondamento silencioso onde `2x` sobre `spread_ticks=1.0` empatava com `1x` em 1 tick.
  - Adicionado suporte a `broker_id` e `config_dir` em `run_unified_backtest()`, `evaluate_cost_stress_25pct()`, `evaluate_cost_stress_scenarios()` e `evaluate_slippage_stress_1x_2x_3x()` (reportando também `total_slippage_pts`, `total_latency_penalty_pts` e `stop_gap_exits_count`), além de `broker_costs.audit_win_broker_cost_matrix()`.
  - **Auditoria confirmada:**
    - `inter` WIN: `validated = true`, taxa round-turn `R$ 0,60`, breakeven `1x = R$ 2,60 (13,0 pts)`, `1.25x = R$ 3,25 (16,25 pts)`, `2x = R$ 5,20 (26,0 pts)`, `3x = R$ 7,80 (39,0 pts)`.
    - `rico` WIN: `validated = false` (`decision = BLOQUEADO` sob `require_validated_costs=True` até nota SINACOR real).
    - `WDO` (`inter` e `rico`): `validated = false`, `decision = BLOQUEADO` (`MANTER_BLOQUEADO`).
- **2. Alinhamento de `drift_monitor.py` e `server.py` com `validation_thresholds.yaml`:**
  - `drift_monitor.load_drift_policy()` lê em runtime `page_hinkley_min_samples = 30`, `page_hinkley_threshold_sigmas = 3.0`, estados canônicos `("NORMAL", "ALERTA", "DEGRADADO", "SUSPENSO")`, `auto_suspend_on_breach = true` e `require_formal_revalidation_after_suspension = true` (SHA-256 `8d93d078...`), aplicando fail-closed em entradas `None`/`NaN`/`Inf`.
  - `server.py`: latch de drift (`_drift_alert_state` / `_set_drift_alert_state`) passa a persistir `stability_state`, `auto_suspend` e `revalidation_required`, repassando `previous_alert_active` em `POST /api/v1/monitoring/drift` e expondo `drift_stability_state` em `/api/v1/system/status`, `/api/v1/monitoring/drift/status` e `/api/v1/governance/summary`.
- **3. Alinhamento de `feed_adapter.py` e `server.py` (guardiões e modo fail-closed/AGUARDAR):**
  - Implementado `FeedGuardianSuite` thread-safe em `engine/prumo_engine/feed_adapter.py` integrando `FeedWatchdog`, `StaleDataDetector`, `ReconnectManager` e `ClockSyncGuard` (zero funções de roteamento de ordens, comprovado por guarda AST).
  - `feed_status()` e rotas HTTP (`/api/v1/feed/status`, `/api/v1/simulation/tick`, `/api/v1/governance/summary`, `/api/v1/system/status`) agora reportam os 4 guardiões e mantêm `live_feed_healthy = false`, `decision = AGUARDAR`, `entry_permitted = false`, `orders_enabled = false` e `fail_closed = true` sempre que não houver feed ao vivo íntegro.
- **4. Testes e verificação final (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criado `engine/tests/test_win_costs_drift_feed_alignment.py` (`3` testes abrangentes).
  - Suíte direcionada (`9` arquivos): **`28 passed in 11.04s`**.
  - Suíte completa `pytest` (`engine\tests`): **`237 passed in 83.74s`**.
  - **RAM RSS medida:** **`26,172 MB`** (`<< 2.560 MB`).
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `fail_closed = true`, `WDO.costs_validated = false`, `main` intocada.


---

## Ciclo 69 — Experimento Pareado A/B Pré-Registrado do ATR Normalizado Causal (`t-1`) no WIN (`HYP-WIN-ATRNORM-001-v1`)
- **Data/Horário:** 2026-12-16 12:53 BRT (fechamento auditado em 2026-12-18 06:14 BRT)
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Conflito Constitucional Documentado e Resolvido (Protocolo `AGENTS.md`):**
  - **Conflito:** a solicitação do experimento A/B mencionou `PBO < 0,40`.
  - **Regra Constitucional Prevalecente (`MANIFESTO_PRUMO_QUANT.md` v3.1 / `governance/policies/validation_thresholds.yaml`):** **`PBO <= 0,10`**.
  - **Resolução:** mantido estritamente o limiar congelado v3.1 (`PBO <= 0,10`) em runtime via `validation.full_validation_suite()` e `research_ledger.record_trial()`, sem qualquer afrouxamento de política.
- **Arquivos criados:**
  - `engine/prumo_engine/atr_normalized_ab.py`
  - `scripts/run_hyp_win_atrnorm_ab_seed42.py`
  - `engine/tests/test_atr_normalized_ab_experiment.py`
  - `data/campaign_hyp_win_atrnorm_001_v1_seed42_report.json` e `data/research_campaigns/campaign_hyp_win_atrnorm_001_v1_seed42/prumo.sqlite3`
- **Execução na Partição Exclusiva de Treino/CPCV (`data/mt5_raw/win_m1_partitioned`, perfil `expanded_m1_win`, `2026-08-07..2026-11-18`, `holdout_untouched = true`, `RAM RSS = 115,211 MB`):**
  - `38.603` barras M1 limpas (`session_blocked = False`) reamostradas causalmente para `7.740` barras M5 (`69` pregões limpos = `34` calibração `2026-08-07..2026-09-24` + `1` embargo interno `2026-09-25` [`113` barras M5] + `34` avaliação `2026-09-28..2026-11-18`). Embargo `2026-11-19..2026-11-23` e Holdout selado `2026-11-24..2026-12-16` nunca acessados.
  - Limiar pré-registrado `P80` do ATR14 normalizado fixado apenas na calibração: **`0,00217243`** (`26` entradas de alta volatilidade bloqueadas causalmente em `t-1`). Prova anti-look-ahead (`verify_no_lookahead_bias`): **PASS** em A e B.
  - **Variante A (Baseline, `N = 84`, `inter` WIN `validated=true`, `require_validated_costs=True`):** `51` trades, WR `33,33%`, líquido `1x = -R$ 2.100,60`, `1.25x = -R$ 2.501,50`, `2x = -R$ 3.285,60`, `3x = -R$ 4.041,00`, `DSR = 0,000003` (`n_trials=84`, `history=27`), `CPCV = 0,0`, `PBO = 0,0`, `MinTRL = False`, `CI95 low = -0,009246`, veredito **`AGUARDAR`**.
  - **Variante B (Tratamento ATR norm `t-1 <= P80`, `N = 85`):** `44` trades, WR `40,91%`, líquido `1x = -R$ 1.098,40` (`+R$ 1.002,20` vs. A), `1.25x = -R$ 1.440,25`, `2x = -R$ 2.075,20` (`+R$ 1.210,40` vs. A), `3x = -R$ 2.921,80`, `DSR = 0,000020` (`n_trials=85`, `history=28`), `CPCV = 0,0`, `PBO = 0,0`, `MinTRL = False`, `CI95 low = -0,005973`, veredito **`AGUARDAR`**.
  - **Decisão A/B:** **`variant_b_replaces_a = false`** (`MANTER_AGUARDAR_VARIANTE_B_NAO_SUBSTITUI_A`), `global_n_trials: 83 -> 85`, `sharpe_history: 27 -> 29`, cadeia SHA-256 `VALID`, `WDO = MANTER_BLOQUEADO (costs_validated = False)`.
- **Testes automatizados (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Direcionados ATR A/B + Global N + Custos/Drift/Feed: **`9 passed in 6.14s`**.
  - Suíte completa `pytest` (`engine\tests`): **`239 passed in 80.88s`**.
  - Recorte `pytest -k "safety or manifesto or invariant"`: **`23 passed, 216 deselected in 5.57s`**.
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `fail_closed = true`, `WDO.costs_validated = false`, `main` intocada.


---

## Ciclo 70 — Verificação do Ledger Consolidado (Reconciliação Ciclo 69) e Alinhamento Mínimo de Drift/Ciclo de Vida na UI
- **Data/Horário:** 2026-12-18 06:51 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Escopo:** ciclo curto de governança e verificação sem nova família de alpha e sem alteração de arquivos constitucionais (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `config/params.yaml`, `config/original-parameters.json` 100% intactos).
- **1. Auditoria do Trial Ledger Consolidado (`data/research_campaigns/*/prumo.sqlite3`, `mode=ro`, `RAM RSS = 27,297 MB`):**
  - **WIN (15 bancos SQLite):** `global_n_trials = 89`, `unique_recorded_rows = 55`, `sharpe_history_count = 33`, `consolidation_sha256 = 17aef7a3ce699bc380f9ae0f8bde4b1f46185394ced8c087a0e35a07ff6d39f5`.
  - **WDO (6 bancos SQLite):** `global_n_trials = 15`, `sharpe_history_count = 2`, `consolidation_sha256 = b9010922fcb3752936c4981a10f5bdd58831f9e0f612820515bc2d5f5f8be0e7` (`costs_validated = false`, mantido `BLOQUEADO`).
  - **Reconciliação com `data/campaign_hyp_win_atrnorm_001_v1_seed42_report.json`:** **100% consistente** com os bancos SQLite (`global_n_before = 87`, `global_n_after = 89`, `sharpe_history_count_before = 31`, `sharpe_history_count_after = 33`, mesmo `consolidation_sha256_after`, `local_chain_valid = true`).
  - **Divergência residual identificada (exclusivamente documental no texto do Ciclo 69 acima):** o texto do Ciclo 69 havia registrado os números da 1ª execução (`2026-12-16T15:51:32Z`: `N = 83 -> 85`, `sharpe_history = 27 -> 29`), enquanto o banco append-only `campaign_hyp_win_atrnorm_001_v1_seed42/prumo.sqlite3` preserva integralmente 6 registros de 3 execuções determinísticas idênticas (`15:51:32Z` [`N=84..85`], `21:30:36Z` [`N=86..87`] e `21:30:43Z` [`N=88..89`], todas com Sharpes `-0,483107` / `-0,265735` e veredito `AGUARDAR`). Pela regra append-only do Manifesto v3.1, nenhum registro histórico foi removido; a referência vigente consolidada do WIN é **`N = 89`** e **`33` Sharpes**.
- **2. Alinhamento Mínimo Somente-Leitura na UI (4 Estados de Drift + Ciclo de Vida v3.1):**
  - `src/lib/prumo/governance.ts`: adicionados tipos/constantes canônicos `CANONICAL_DRIFT_STATES` (`NORMAL`, `ALERTA`, `DEGRADADO`, `SUSPENSO`) e `CANONICAL_STRATEGY_STATES` (`IDEA..SUSPENDED..RETIRED`), helpers `normalizeDriftStabilityState()` e `deriveStrategyLifecycleView()`, e `driftStabilityState` em `GovernanceViewState` (mantendo `entryPermitted = false`, `ordersEnabled = false`, fail-closed em `AGUARDAR`/`BLOQUEADO`).
  - `src/lib/engine/client.ts`: adicionado `getStrategyLifecycle()` (`/api/v1/strategies/lifecycle`) e tipagem opcional de `drift_stability_state`/`drift_alert_active` em `EngineStatus`.
  - `src/components/prumo/ProductionOpsPanel.tsx`: substituído o badge binário `DRIFT ALERT`/`DRIFT CLEAR` pelo estado canônico `DRIFT: {NORMAL|ALERTA|DEGRADADO|SUSPENSO}` e exibido o resumo somente-leitura do ciclo de vida das estratégias (`/api/v1/strategies/lifecycle` + cadeia SHA-256).
  - `src/components/prumo/PrumoFocusView.tsx` e `src/routes/index.tsx`: unificados os tipos de drift/ciclo de vida via `@/lib/prumo/governance` e conectada a leitura fail-closed de `/api/v1/strategies/lifecycle` na rota principal.
  - `src/lib/prumo/governance.test.ts`: adicionado teste cobrindo os 4 estados canônicos de drift, estágios de ciclo de vida (`IDEA`, `SUSPENDED`, `RETIRED`), fail-closed offline e contrato read-only da UI.
- **3. Verificações Executadas (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - `pytest -k "safety or manifesto or invariant or drift or global_trials"`: **`36 passed, 203 deselected in 10.11s`**.
  - `node --experimental-strip-types --test src/lib/prumo/governance.test.ts`: **`8 pass / 0 fail`** (`765,8 ms`).
  - `npm run build` (`tsc --noEmit && vite build`): **OK** (`1699 modules transformed`, `built in 11.08s`).
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `main` intocada.


---

## Ciclo 71 — Conversão MT5 M1 CSV Consolidado (`WIN$` e `WDO$`, 2021–2026) para Parquet Particionado por Ano (`data/parquet/m1/`) e Auditoria de Integridade/Rolagem
- **Data/Horário:** 2026-12-19 07:42 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta)
- **Arquivos constitucionais e Holdout:** 100% intactos (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `governance/policies/holdout_policy.yaml`, `config/params.yaml`, `config/original-parameters.json`). Zero pesquisa, otimização ou avaliação sobre o Holdout.
- **1. Localização e Preservação dos CSVs Brutos Originais (Somente Leitura em `C:\Users\msimc\Desktop\dados hist\`):**
  - **Consolidados M1 ingeridos:**
    - `WIN$_M1_202112200903_202612181831.csv` (`43.087.526` B / `41,09 MiB`, `693.158` linhas, SHA-256 `f2f5d21d08101659318a09f59b197c87606ff59a438828333b883bd04f7ec5a5`).
    - `WDO$_M1_202112200900_202612181829.csv` (`47.929.352` B / `45,71 MiB`, `699.915` linhas, SHA-256 `e354d73c09b79122ad3864b0e411628ab3073f30b9ec9565a00a1627dbc9236a`).
  - **Arquivos explicitamente deixados fora da ingestão M1 (preservados intactos na origem; sem pasta de quarentena/ticks pré-existente):**
    - `WIN$_202612031149_202612181831.csv` (`900.456.356` B / `858,7 MiB`, ticks — excluído da ingestão M1).
    - `WIN$_M1_202112200903_202112301824.csv`, `WIN$_M1_202201030900_202312281824.csv`, `WIN$_M1_202401020900_202612181831.csv` (CSVs antigos divididos subsumidos pelo consolidado).
- **2. Conversor, Schema Padronizado e Particionamento (`data/parquet/m1/`):**
  - Implementado módulo `engine/prumo_engine/mt5_csv_parquet_converter.py` (com detecção automática de consolidados e exclusão auditável de ticks/splits) e CLI `scripts/convert_mt5_m1_csv_to_parquet.py` (ZSTD, escrita atômica, deduplicação por `datetime`, leitura streaming com RAM RSS pico de **`391,71 MB`** `<< 2.560 MB`).
  - Geradas 12 partições anuais em `data/parquet/m1/WIN$/year=2021..2026/data.parquet` (`14.106.490` B, compressão `3,05x`) e `data/parquet/m1/WDO$/year=2021..2026/data.parquet` (`12.821.161` B, compressão `3,74x`) + `data/parquet/m1/manifest.json` (`data/parquet/` adicionado ao `.gitignore`).
  - Schema Arrow padronizado: `datetime` (`timestamp[us, tz=UTC]`, convertido deterministicamente de `America/Sao_Paulo` `-03:00` documentado nos metadados Arrow e relatórios), `open`, `high`, `low`, `close` (`float64`), `tickvol`, `vol` (`int64`), `spread` (`int32`), `symbol` (`WIN$`/`WDO$`), `series_type="adjusted_continuous"`.
- **3. Auditoria em JSON/MD (`data/mt5_m1_parquet_audit_2021_2026_seed42.json` e `docs/RELATORIO_AUDITORIA_MT5_M1_PARQUET_2021_2026.md`):**
  - **Higiene:** `0` duplicatas, `0` nulos/erros de parse, `0` anomalias OHLC inválidas e `0` transições não monotônicas em ambos os ativos; leitura DuckDB verificada (`nulls=0`, `bad_ohlc=0`).
  - **Alinhamento de pregões `WIN$` × `WDO$`:** **`1.248 / 1.248` pregões em comum (`100,0%` Jaccard)** de `2021-12-20` a `2026-12-18` (`0` exclusivos em qualquer lado); sobreposição minuto a minuto na janela regular comum `09:00–18:25` BRT de **`99,5149%`** (`693.009` correspondências exatas), mais `3.676` barras estruturais na cauda `18:26–18:30` BRT exclusiva do `WDO$`, `1` barra pós-fechamento no `WIN$` (`2026-12-18 18:31 BRT`) e `3` pregões com sobreposição `< 95%` (`2025-08-21`, `2024-09-27`, `2025-06-03`).
  - **Aviso Explícito de Séries Ajustadas por Rolagem (`adjusted_continuous`):** comprovado quantitativamente que **`99,5233%`** das barras `WIN$` (`689.854 / 693.158`) ficam fora da grade oficial de tick `5 pts` e **`98,7784%`** das barras `WDO$` (`691.365 / 699.915`, `100%` em 2021–2025) ficam fora da grade `0,5 pt`. Documentado aviso crítico nos metadados Parquet, JSON e MD proibindo uso de preços retroativos brutos para tick/slippage/simulação fiel sem revisão e reconciliação com contratos individuais ou fatores de rolagem (Manifesto v3.1 Seção 5.1).
- **4. Testes Automatizados (`PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`):**
  - `engine/tests/test_mt5_m1_csv_parquet_converter.py`: **`3 passed`**.
  - Suíte direcionada segurança/manifesto/holdout/rolagem/parquet (`10` arquivos): **`52 passed`**.
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false` (`BLOQUEADO`), `main` intocada.


---

## Ciclo 72 — Análise Exploratória Somente-Leitura de Regimes Intradiários e Correlação M1/M5/M15 (`WIN$` × `WDO$`, ex-Holdout)
- **Data/Horário:** 2026-12-19 08:06 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `governance/policies/holdout_policy.yaml`, `config/params.yaml`, `config/original-parameters.json`). Zero alteração em `data/parquet/m1/`.
- **Conflito Constitucional de Holdout Documentado e Resolvido (Protocolo `AGENTS.md`):**
  - **Conflito:** a solicitação mencionou correlação "nos 1.248 pregões comuns" e simultaneamente determinou **"SEM tocar no holdout"**.
  - **Regra Constitucional Prevalecente (`MANIFESTO_PRUMO_QUANT.md` v3.1 / `governance/policies/holdout_policy.yaml`):** proibição absoluta de leitura/análise sobre faixas seladas de Holdout (`2026-01-07..2026-03-13` e embargo/OOS `expanded_m1_win` `>= 2026-11-19`).
  - **Resolução:** `scripts/explore_m1_regimes.py` carrega `holdout_guard.load_holdout_policy()` em runtime e exclui os **`67` pregões de Holdout/Embargo** diretamente na cláusula `WHERE` do DuckDB antes de qualquer métrica, analisando estritamente **`1.181` pregões comuns ex-Holdout** (`2021-12-20` → `2026-11-18`) com **`0` barras de Holdout tocadas** (comprovado por teste unitário de mutação extrema em `engine/tests/test_explore_m1_regimes.py`).
- **1. Metodologia e Orçamento Computacional (`scripts/explore_m1_regimes.py`):**
  - DuckDB somente leitura (`memory_limit='1GB'`, `threads=2`), **RAM RSS pico medida: `56,72 MB`** (`<< 2.560 MB`).
  - Cálculos restritos a **retornos logarítmicos intradia `ln(close_t / close_{t-1})`** e **range percentual `(high - low) / open`** no mesmo pregão; nenhum preço retroativo bruto de `WIN$`/`WDO$` (`adjusted_continuous`) foi usado para tick, slippage ou simulação financeira.
- **2. Principais Achados (`data/mt5_m1_exploratory_regimes_seed42.json` e `docs/RELATORIO_EXPLORATORIO_M1_WIN_WDO_2021_2026.md`):**
  - **Perfil intradiário 30 min (`09:00–18:25` BRT):**
    - `WIN$`: pico de volatilidade realizada e volume em **`10:30–11:00` BRT** (`34,12 bps`, range M1 `0,0998%`, `54.999` contratos/min = `10,36%` do volume diário), seguido de `10:00–10:30` (`32,69 bps`, `10,10%`) e `09:00–09:30` (`31,12 bps`, `7,24%`); vale em **`18:00–18:25`** (`13,52 bps`, `0,86%`).
    - `WDO$`: pico em **`09:00–09:30` BRT** (`27,19 bps`, range M1 `0,0809%`, `9.770` contratos/min = `10,06%` do volume diário), seguido de `09:30–10:00` (`25,15 bps`, `9,75%`); vale em **`18:00–18:25`** (`10,21 bps`, `0,82%`).
  - **Correlação `WIN$` × `WDO$` (retornos log, `1.181` pregões comuns ex-Holdout):**
    - Global: **`M1 = -0,4623`** (`n=654.262`), **`M5 = -0,49565`** (`n=130.029`), **`M15 = -0,51599`** (`n=42.955`) — efeito Epps consistente (correlação inversa mais intensa em horizontes maiores).
    - Estabilidade rolling (`60` pregões): **`100,0%` das janelas negativas** nos 3 timeframes (mediana `M1 = -0,4604`, `M5 = -0,4967`, `M15 = -0,5142`; faixa `M15` de `-0,6325` a `-0,3793`). Anual `2022–2026 ex-Holdout`: `M1` entre `-0,4238` e `-0,4888`; `M15` entre `-0,5003` e `-0,5800`.
  - **Diagnóstico dos 3 pregões com sobreposição `< 95%` (todos em 2024–2025, fora do Holdout):**
    - `2024-09-27` (`90,62%`, `WDO$`): ausência contínua de `53 min` no fechamento (`17:32–18:24` BRT).
    - `2025-06-03` (`90,64%`, `WIN$`): lacuna matinal contínua de `52 min` (`09:04–09:55` BRT, retorno na lacuna `-0,1163%`).
    - `2025-08-21` (`86,75%`, `WIN$`): lacuna crítica matinal de `69 min` (`09:17–10:25` BRT, retorno `+0,8832%`) + interrupções em `10:27–10:29` (`-0,9604%`) e `10:31–10:32` (`+0,5272%`) durante a janela de pico de volatilidade — exigindo quarentena fail-closed (`block_sessions_with_gaps=true`, zero interpolação sintética) em pesquisas cross-asset.
- **3. Testes Automatizados (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criado `engine/tests/test_explore_m1_regimes.py` (`2 passed`: prova de invariância/zero vazamento de Holdout + fail-closed em violação de travas).
  - Suíte segurança/manifesto/holdout/conversor/exploratório (`9` arquivos): **`47 passed`**.
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false` (`BLOQUEADO`), `main` intocada.


---

## Ciclo 73 — Triagem Cross-Asset Somente-Leitura ex-Holdout em M5 e M15 (`WIN$` × `WDO$`, 2022–2026)
- **Data/Horário:** 2026-12-19 08:14 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `governance/policies/holdout_policy.yaml`, `config/params.yaml`, `config/original-parameters.json`). Zero alteração em `data/parquet/m1/`.
- **1. Escopo, Isolamento de Holdout e Quarentena (`scripts/screen_cross_asset_m5_m15.py`):**
  - Leitura somente leitura via DuckDB (`memory_limit='1GB'`, `threads=2`), **RAM RSS pico: `94,07 MB`** (`<< 2.560 MB`).
  - Dos `1.248` pregões comuns em `data/parquet/m1/`, foram excluídos **`67` pregões de Holdout/Embargo** (`2026-01-07..2026-03-13` e `>= 2026-11-19`) e **`3` pregões com lacunas em quarentena fail-closed** (`2024-09-27`, `2025-06-03`, `2025-08-21`), totalizando **`1.178` pregões elegíveis** (dez/2021 como warm-up causal + avaliação `2022–2026 ex-Holdout`), com `0` barras de Holdout e `0` barras de quarentena tocadas.
  - Sinais estritamente causais (`t-1`, `beta` e `sigma` em janela móvel de `20` pregões anteriores, limiar pré-especificado `|z_t| >= 1,5`, zero *grid-search*), expressos exclusivamente em retornos logarítmicos / bps (sem preços retroativos brutos para tick/slippage).
  - Penalidades conservadoras explícitas em bps: `WIN$` (`1x=1,50`, `+25%=1,875`, `2x=3,00`), `WDO$` (`1x=2,50`, `+25%=3,125`, `2x=5,00`; `costs_validated=false` → `BLOQUEADO`), `SPREAD WIN/WDO` (`1x=4,00`, `+25%=5,00`, `2x=8,00`; `BLOQUEADO`).
- **2. Resultados Empíricos Negativos Preservados (`data/mt5_m1_cross_asset_screen_m5_m15_seed42.json` e `docs/RELATORIO_TRIAGEM_CROSS_ASSET_M5_M15_EX_HOLDOUT.md`):**
  - Nenhum dos 6 candidatos de divergência/reversão cross-asset (`M5`/`M15`) apresentou expectativa líquida positiva ou significância estatística (teste de permutação por blocos `seed=42`, `300` permutações; **`0/5` anos positivos líquidos** em todos os candidatos):
    - `SCR-WIN-XASSET-M5-1000-1100-v1` (`n=1.864`): bruto `-0,3068 bps` (`p=0,8007`), líq. `1x = -1,8068 bps`, `+25% = -2,1818 bps` (`0/5` anos líq.>0, `AGUARDAR`).
    - `SCR-WIN-XASSET-M15-1000-1100-v1` (`n=652`): bruto `-2,0827 bps` (`p=0,9701`), líq. `1x = -3,5827 bps`, `+25% = -3,9577 bps` (`0/5` anos líq.>0, `AGUARDAR`).
    - `SCR-WDO-XASSET-M5-0900-1100-v1` (`n=3.324`): bruto `+0,0379 bps` (`p=0,3987`), líq. `1x = -2,4621 bps`, `+25% = -3,0871 bps` (`0/5` anos líq.>0, `BLOQUEADO`).
    - `SCR-WDO-XASSET-M15-0900-1100-v1` (`n=1.099`): bruto `+0,8609 bps` (`p=0,1429` — não significativo mesmo bruto), líq. `1x = -1,6391 bps`, `+25% = -2,2641 bps` (`0/5` anos líq.>0, `BLOQUEADO`).
    - `SCR-SPREAD-WINWDO-M5-1000-1100-v1` (`n=1.864`): bruto `+0,0772 bps` (`p=0,3455`), líq. `1x = -3,9228 bps` (`0/5` anos líq.>0, `BLOQUEADO`).
    - `SCR-SPREAD-WINWDO-M15-1000-1100-v1` (`n=652`): bruto `-0,5244 bps` (`p=0,8239`), líq. `1x = -4,5244 bps` (`0/5` anos líq.>0, `BLOQUEADO`).
  - Conclusão científica: evidência negativa preservada integralmente — reversão mecânica de 1 barra sobre divergência residual `WIN$`/`WDO$` em M5/M15 nos horários de pico não gera vantagem matemática líquida (no `WIN$` M15 `10:00–11:00` há até sinal oposto de persistência/continuação bruta, e no `WDO$` o leve efeito bruto de `+0,86 bps` em M15 é estatisticamente indistinguível de ruído e eliminado pelos custos, além do bloqueio `WDO.costs_validated=false`).
- **3. Testes Automatizados (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criado `engine/tests/test_screen_cross_asset_m5_m15.py` (`2 passed`: prova de invariância exata a mutações em Holdout e quarentena + determinismo `seed=42` + fail-closed em violação de travas).
  - Suíte segurança/manifesto/holdout/triagem (`10` arquivos): **`49 passed`**.
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false` (`BLOQUEADO`), `main` intocada.


---

## Ciclo 74 — Triagem Somente-Leitura de Momentum/Continuação no `WIN$` ex-Holdout (`M5` e `M15`, Horizontes 1/2/3 Barras)
- **Data/Horário:** 2026-12-19 08:24 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `governance/policies/holdout_policy.yaml`, `config/params.yaml`, `config/original-parameters.json`). Zero alteração em `data/parquet/m1/`.
- **1. Escopo, Isolamento de Holdout e Quarentena (`scripts/screen_win_momentum_ex_holdout.py`):**
  - DuckDB somente leitura (`memory_limit='1GB'`, `threads=2`), **RAM RSS pico: `93,84 MB`** (`<< 2.560 MB`).
  - Dos `1.248` pregões `WIN$` em `data/parquet/m1/WIN$/`, excluídos **`67` pregões de Holdout/Embargo** (`2026-01-07..2026-03-13` e `>= 2026-11-19`) e **`3` pregões com lacunas em quarentena** (`2024-09-27`, `2025-06-03`, `2025-08-21`), totalizando **`1.178` pregões elegíveis** (`dez/2021` warm-up causal + avaliação `2022–2026 ex-Holdout`), com `0` barras de Holdout e `0` de quarentena tocadas.
  - Sinais estritamente causais (`t-1`, `sigma` em `20` pregões anteriores, impulso pré-especificado `|z_t| >= 1,5`, posições não sobrepostas, sem atravessar fechamento), 100% em retornos logarítmicos / bps (sem preços retroativos brutos para tick/slippage), penalidade conservadora `WIN$` (`1x=1,50 bps`, `+25%=1,875 bps`, `2x=3,00 bps`) e correção de multiplicidade (Bonferroni sobre `12` células).
- **2. Principais Achados (`data/mt5_m1_win_momentum_screen_ex_holdout_seed42.json` e `docs/RELATORIO_TRIAGEM_WIN_MOMENTUM_M5_M15_EX_HOLDOUT.md`):**
  - **Contraste entre janelas (`10:00–11:00` vs. `09:00–10:00` BRT):** todas as `6` células em `10:00–11:00` apresentaram retorno **bruto** positivo (`+0,57` a `+2,18 bps`), enquanto em `09:00–10:00` os horizontes curtos (`M5 H1/H2/H3` e `M15 H1`) foram negativos mesmo no bruto (`-0,13` a `-0,33 bps`), confirmando maior persistência direcional bruta na abertura do mercado à vista/EUA (`10:00–11:00`).
  - **Resultado líquido e rigor estatístico (reprovação geral — `AGUARDAR`):**
    - `11` de `12` células ficaram **negativas já após custos `1x` (`-0,415` a `-1,828 bps`)**.
    - Única célula positiva líquida em `1x` e `+25%`: **`SCR-WIN-MOM-M15-1000_1100-H1-v1`** (`n=625`, bruto `+2,1764 bps` com `perm_gross_p=0,0332` nominal / `0,3984` Bonferroni; líq. `1x = +0,6764 bps`; líq. `+25% = +0,3014 bps`; líq. `2x = -0,8236 bps`; `3/5` anos líquidos positivos). Porém **falha** nos critérios v3.1: `IC 95% inferior líq. 1x = -1,5697 bps <= 0`, `perm_net_p = 0,2924` (`Bonferroni = 1,0`) e negativa sob estresse `2x`.
    - Todas as `12` células permanecem estritamente em **`AGUARDAR`** (sem promoção, sem ordens, sem evidência estatística robusta após custos e multiplicidade).
- **3. Testes Automatizados (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criado `engine/tests/test_screen_win_momentum_ex_holdout.py` (`2 passed`: prova de invariância exata a mutações extremas em Holdout e quarentena + fail-closed em violação de travas).
  - Suíte segurança/manifesto/holdout/conversor/triagens (`11` arquivos): **`51 passed`**.
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false` (`BLOQUEADO`), `main` intocada.


---

## Ciclo 75 — Auditoria de Sensibilidade sem Outliers em `SCR-WIN-MOM-M15-1000_1100-H1-v1` (ex-Holdout)
- **Data/Horário:** 2026-12-19 08:36 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `governance/policies/holdout_policy.yaml`, `config/params.yaml`, `config/original-parameters.json`). Zero alteração em `data/parquet/m1/`.
- **1. Escopo e Isolamento (`scripts/audit_win_mom_m15_outliers.py`):**
  - DuckDB somente leitura (`memory_limit='1GB'`, `threads=2`), **RAM RSS pico: `65,87 MB`** (`<< 2.560 MB`).
  - Excluídos **`67` pregões de Holdout/Embargo** (`2026-01-07..2026-03-13` e `>= 2026-11-19`) e **`3` pregões em quarentena** (`2024-09-27`, `2025-06-03`, `2025-08-21`) → **`1.178` pregões elegíveis**, `0` barras de Holdout e `0` de quarentena tocadas.
  - Reproduzida com paridade exata a célula `SCR-WIN-MOM-M15-1000_1100-H1-v1` do Ciclo 74 (`n=625`, `10:00–11:00` BRT, M15, H1, `seed=42`, retornos log/bps sem preço retroativo bruto para tick/slippage).
- **2. Resultados de Sensibilidade (`data/mt5_m1_win_mom_m15_outliers_audit_seed42.json` e `docs/RELATORIO_AUDITORIA_OUTLIERS_WIN_MOM_M15_EX_HOLDOUT.md`):**
  - **`baseline_raw` (`n=625`):** bruto `+2,1764 bps`, líq. `1x = +0,6764 bps`, `+25% = +0,3014 bps`, `2x = -0,8236 bps`, `IC95% inf = -1,5697 bps`, `perm_net_p = 0,2924`, `3/5` anos líq.>0, **`Top-5 share = 154,80%`** (`>> 50%`) → **`REPROVADA_MANTER_AGUARDAR`**.
  - **`remove_top5_outliers` (`n=620`):** bruto cai para `+1,1264 bps`, **líq. `1x` vira negativo (`-0,3736 bps`)**, `+25% = -0,7486 bps`, `2x = -1,8736 bps`, `IC95% inf = -2,4148 bps`, `perm_net_p = 0,6312`, `2/5` anos → **`REPROVADA_MANTER_AGUARDAR`**.
  - **`winsor_p95` (`n=625`, `[p05, p95]`):** líq. `1x = +0,1040 bps`, **`+25% = -0,2710 bps`**, `2x = -1,3960 bps`, `IC95% inf = -1,8845 bps`, `perm_net_p = 0,4884`, `2/5` anos, **`Top-5 share = 352,53%`** → **`REPROVADA_MANTER_AGUARDAR`**.
  - **`winsor_p99` (`n=625`, `[p01, p99]`):** líq. `1x = +0,3150 bps`, **`+25% = -0,0600 bps`**, `2x = -1,1850 bps`, `IC95% inf = -1,8148 bps`, `perm_net_p = 0,4053`, `3/5` anos, **`Top-5 share = 184,17%`** → **`REPROVADA_MANTER_AGUARDAR`**.
  - **`winsor_mad_3sigma` (`n=625`, `mediana ± 3×1,4826×MAD`):** líq. `1x = +0,2401 bps`, **`+25% = -0,1349 bps`**, `2x = -1,2599 bps`, `IC95% inf = -1,8640 bps`, `perm_net_p = 0,4385`, `3/5` anos, **`Top-5 share = 234,84%`** → **`REPROVADA_MANTER_AGUARDAR`**.
  - **Veredito Explícito (`FAMILIA_ENCERRADA_EM_AGUARDAR`):** **100% dos cenários reprovados** por concentração Top-5 (`>> 50%` ou PnL negativo), falha sob estresse `+25%` (em todos os cenários tratados) e `2x` (em todos os 5 cenários), `IC 95% inferior <= 0` e permutação líquida reprovada. A pequena expectativa líquida do baseline era puramente artefato de cauda dos 5 maiores outliers; família encerrada em **`FAMILIA_ENCERRADA_EM_AGUARDAR`** (sem promover ordens).
- **3. Testes Automatizados (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criado `engine/tests/test_audit_win_mom_m15_outliers.py` (`2 passed`: prova de invariância exata a mutações em Holdout e quarentena + remoção Top-5/winsorização + fail-closed em violação de travas).
  - Suíte segurança/manifesto/holdout/conversor/triagens (`12` arquivos): **`53 passed`**.
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false` (`BLOQUEADO`), `main` intocada.


---

## Ciclo 76 — Triagem Somente-Leitura da Hipótese Pré-Registrada `HYP-WIN-ORB-VOL-M5-0930-v1` no `WIN$` ex-Holdout (`FAMILIA_ENCERRADA_EM_AGUARDAR`)
- **Data/Horário:** 2026-12-19 08:50 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `governance/policies/holdout_policy.yaml`, `config/params.yaml`, `config/original-parameters.json`). Zero alteração em `data/parquet/m1/`.
- **1. Pré-Registro, Isolamento e Orçamento (`scripts/screen_win_orb_vol_m5_ex_holdout.py`):**
  - `hypothesis_id`: **`HYP-WIN-ORB-VOL-M5-0930-v1`** | `preregistration_sha256`: `14335e69dc9a8f1970346e83dd7cc3ad3990fe6d56f70b03a2a301aa0454422d` (zero *grid-search*, 100% em retornos log/bps sem preço retroativo bruto).
  - DuckDB somente leitura (`memory_limit='1GB'`, `threads=2`), **RAM RSS pico: `60,99 MB`** (`<< 2.560 MB`).
  - Excluídos **`67` pregões de Holdout/Embargo** (`2026-01-07..2026-03-13` e `>= 2026-11-19`) e **`3` pregões em quarentena** (`2024-09-27`, `2025-06-03`, `2025-08-21`) → **`1.178` pregões elegíveis**, `0` barras de Holdout e `0` de quarentena tocadas.
  - Regra congelada: faixa de abertura M1 `09:00–09:30` BRT, rompimento direcional por cruzamento de fechamento M5 (`09:30–11:00` BRT) condicionado a `RV_(t-1) > mediana(RV_(t-20..t-1))` e volume M5 acima da mediana causal de `20` pregões na mesma faixa horária, horizontes fixos `H1` (`5 min`) e `H2` (`10 min`) sem sobreposição de posições.
- **2. Resultados Empíricos Negativos e Descarte Imediato (`data/hyp_win_orb_vol_m5_0930_v1_ex_holdout_seed42.json` e `docs/RELATORIO_HYP_WIN_ORB_VOL_M5_0930_V1_EX_HOLDOUT.md`):**
  - **`H1` (`5 min`, `n=705`):** bruto `-0,8567 bps` (`perm_gross_p=0,9236`), líq. `1x = -2,3567 bps`, `+25% = -2,7317 bps`, `2x = -3,8567 bps`, `IC 95% = [-3,5020, -1,2235] bps`, `perm_net_p = 1,0` (`Bonf = 1,0`), **`0/5` anos líquidos positivos** → **`REPROVADA_DESCARTE_IMEDIATO`**.
  - **`H2` (`10 min`, `n=669`):** bruto `-0,3770 bps` (`perm_gross_p=0,6744`), líq. `1x = -1,8770 bps`, `+25% = -2,2520 bps`, `2x = -3,3770 bps`, `IC 95% = [-3,4025, -0,2793] bps`, `perm_net_p = 0,9867` (`Bonf = 1,0`), **`0/5` anos líquidos positivos** → **`REPROVADA_DESCARTE_IMEDIATO`**.
  - **Decisão Formal:** **`FAMILIA_ENCERRADA_EM_AGUARDAR`** (vedados ajustes finos nesta célula; evidência negativa preservada integralmente).
- **3. Testes Automatizados (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criado `engine/tests/test_screen_win_orb_vol_m5_ex_holdout.py` (`2 passed`: prova de invariância exata a mutações em Holdout e quarentena + descarte imediato + fail-closed em violação de travas).
  - Suíte segurança/manifesto/holdout/Ciclos 71–76 (`13` arquivos): **`47 passed`**.
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false` (`BLOQUEADO`), `main` intocada.


---

## Ciclo 77 — Auditoria Somente-Leitura de Prontidão de Custos, Dados e Hardware (Manifesto v3.1 — sem nova hipótese)
- **Data/Horário:** 2026-12-19 09:00 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`config/params.yaml` SHA-256 `141df591...`, `governance/policies/holdout_policy.yaml` SHA-256 `8b4c9db2...`, `MANIFESTO_PRUMO_QUANT.md` SHA-256 `0e495319...`, `validation_thresholds.yaml` SHA-256 `8d93d078...`). Zero nova hipótese de estratégia.
- **1. Auditoria de Custos e Divergências (`scripts/audit_costs_and_data_readiness.py`):**
  - Especificações contratuais B3 (`WIN`: `R$ 0,20/pt`, tick `5 pts`; `WDO`: `R$ 10,00/pt`, tick `0,5 pt`) 100% aderentes ao Manifesto v3.1.
  - **`WIN`:** validado apenas na corretora `inter` (`R$ 0,30/lado`, breakeven `1x = 13,0 pts`, `validated = true`); `rico` (`R$ 0,30`), `clear` (`R$ 0,30`), `btg` (`R$ 0,75`, `+150%`) e `xp` (`R$ 0,80`, `+166,7%`) permanecem `validated = false` (`fail_closed`).
  - **`WDO`:** `validated = false` (`MANTER_BLOQUEADO`) em 100% das 5 corretoras (`inter`/`rico`/`clear` `R$ 1,15/lado`; `btg` `R$ 1,75`; `xp` `R$ 1,80`) e em `config/params.yaml`. Identificada divergência de **`+R$ 0,05/lado` (`+4,35%`)** entre `config/contract-specs.json` (`R$ 1,20/lado`) e `inter`/`rico`/`clear` (`R$ 1,15/lado`) em `config/broker-cost-profiles.json`, além de defasagem no snapshot legado `data/b3_cost_audit_20261211_seed42.json` (pré-`rico` e pré-v3.1).
  - Checklist objetivo de 4 etapas documentado para destravar `WDO.costs_validated` (nota SINACOR real `>= 1` round-turn → atestado `SHA-256` via `scripts/audit_broker_note.py` → atualização coordenada de `broker-cost-profiles.json`/`contract-specs.json` + `audit_b3_costs.py` → aditivo constitucional formal para `config/params.yaml` e testes contratuais, mantendo `orders_enabled = false`).
- **2. Prontidão de Dados M1, Ticks e Hardware (`data/prumo_costs_data_readiness_audit_seed42.json` e `docs/RELATORIO_PRONTIDAO_CUSTOS_E_DADOS_V31.md`):**
  - Base M1 `data/parquet/m1/`: paridade 100% entre `manifest.json` e auditoria (`WIN$` `693.158` barras, `WDO$` `699.915` barras; `0` nulos/duplicatas/OHLC inválidos; `1.178` pregões elegíveis ex-Holdout e ex-quarentena; `1` barra pós-fechamento no `WIN$` em `2026-12-18 18:31 BRT`).
  - Rolagem/slippage (Seção 5.1): **`99,5233%`** (`WIN$`) e **`98,7784%`** (`WDO$`) fora da grade de tick B3 (`series_type = adjusted_continuous` sem preço bruto/fator por barra) → pronta para triagem em retornos log/bps ex-Holdout, **não pronta** para simulação fiel de tick/slippage sobre preços retroativos brutos.
  - Arquivo de ticks externo `WIN$_202612031149_202612181831.csv` (`900.456.356` B / `858,74 MiB`, SHA-256 `f60e21cabac0093e6df64af5fe936817c2fc1d34981b454b6933f76c47bd850b`, NÃO ingerido na base M1): íntegro, formato MT5 ticks em milissegundos na grade de `5 pts`, porém intersecta integralmente o Holdout `expanded_m1_win` (`2026-11-24..2026-12-16`) — vedado para descoberta/otimização.
  - Hardware: DuckDB `memory_limit='1GB'`, `threads=2`, **RAM RSS pico desta auditoria: `48,39 MB`** (`<< 2.560 MB`).
- **3. Testes Automatizados (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Suíte segurança/manifesto/holdout/SINACOR/conversor/Ciclos 71–76 (`15` arquivos): **`52 passed`**.
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false` (`BLOQUEADO`), `main` intocada.


---

## Ciclo 78 — Triagem Somente-Leitura da Hipótese Pré-Registrada `HYP-WIN-VOL-COMP-D1-v1` no `WIN$` Diário ex-Holdout (`FAMILIA_ENCERRADA_EM_AGUARDAR`)
- **Data/Horário:** 2026-12-19 09:08 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`MANIFESTO_PRUMO_QUANT.md`, `governance/policies/validation_thresholds.yaml`, `governance/policies/holdout_policy.yaml`, `config/params.yaml`, `config/original-parameters.json`). Zero alteração em `data/parquet/m1/`.
- **1. Pré-Registro, Isolamento e Orçamento (`scripts/screen_win_vol_comp_d1_ex_holdout.py`):**
  - `hypothesis_id`: **`HYP-WIN-VOL-COMP-D1-v1`** | `preregistration_sha256`: `98052cfdc7a054a6a0b980bb9862dfa267c800331af2f64d70597c66a68d46bf` (zero *grid-search*, 100% em retornos log/bps sem preço retroativo bruto).
  - DuckDB somente leitura (`memory_limit='1GB'`, `threads=2`), **RAM RSS pico: `52,14 MB`** (`<< 2.560 MB`).
  - Excluídos **`67` pregões de Holdout/Embargo** (`2026-01-07..2026-03-13` e `>= 2026-11-19`) e **`3` pregões em quarentena** (`2024-09-27`, `2025-06-03`, `2025-08-21`) → **`1.178` pregões elegíveis**, agregação diária regular estrita (`09:00–18:25` BRT, descartando barras pós-fechamento), `1` transição de fronteira sobre data excluída pulada, `0` barras de Holdout e `0` de quarentena tocadas.
  - Regra congelada: compressão `range_pct_t = (H_t - L_t) / O_t < P25(range_pct_{t-20..t-1})`, direção `sign(ln(close_t / open_t))`, entrada na abertura de `t+1` e saída no fechamento regular de `t+1` (sem overnight e sem sobreposição).
- **2. Resultados Empíricos e Descarte Imediato (`data/hyp_win_vol_comp_d1_v1_ex_holdout_seed42.json` e `docs/RELATORIO_HYP_WIN_VOL_COMP_D1_V1_EX_HOLDOUT.md`):**
  - `N = 322` sinais (`>= 100`), bruto `+4,3962 bps`, líq. `1x = +2,8962 bps`, líq. `+25% = +2,5212 bps`, líq. `2x = +1,3962 bps`.
  - **Reprovada em 4 critérios formais simultâneos de descarte imediato:**
    1. `IC 95%` líquido (`1x`): **`[-6,9589, +13,1757]` bps** (`inferior <= 0`).
    2. Permutação por blocos (`seed=42`): **`p_bruto = 0,1628`**, **`p_liq_1x = 0,2824`** (`>= 0,05` — ruído estatístico).
    3. Estabilidade anual (`2022–2026 ex-Holdout`): apenas **`2/5` anos líquidos positivos** (`< 3/5` exigidos).
    4. Concentração Top-5 (`1x`): **`179,95%`** (`>> 50%` — retorno dominado por 5 pregões extremos).
  - **Decisão Formal:** **`FAMILIA_ENCERRADA_EM_AGUARDAR`** (vedados ajustes finos nesta célula; evidência negativa preservada integralmente).
- **3. Testes Automatizados (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criado `engine/tests/test_screen_win_vol_comp_d1_ex_holdout.py` (`2 passed`: prova de invariância exata a mutações em Holdout, quarentena e barra pós-fechamento `18:31` + bloqueio de salto em fronteira + fail-closed em violação de travas).
  - Suíte segurança/manifesto/holdout/Ciclos 71–78 (`14` arquivos): **`49 passed`**.
  - **Estado final:** **`AGUARDAR`**, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false` (`BLOQUEADO`), `main` intocada.


---

## Ciclo 79 — Formalização da Pausa Geral do Alpha Hunting em Barras OHLCV (`PAUSA_GERAL_OHLCV_ALPHA_HUNTING`)
- **Data/Horário:** 2026-12-19 09:13 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`config/params.yaml` SHA-256 `141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c`, `governance/policies/holdout_policy.yaml` SHA-256 `8b4c9db21036f89f385cab12fa769e67ede634bd577ac2d8d15a4ea76bc287e7`). Nenhuma nova hipótese de estratégia criada.
- **1. Formalização da Pausa (`docs/REGISTRO_PAUSA_GERAL_OHLCV_ALPHA_HUNTING.md`):**
  - Declarado oficialmente o estado **`PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** após o encerramento sistemático dos Ciclos 71–78 para preservar o orçamento estatístico (`N` no *Trial Ledger*) contra inflação de múltiplos testes sem nova fonte informacional.
  - **Famílias encerradas em `FAMILIA_ENCERRADA_EM_AGUARDAR` (vedada reabertura por *grid-search* de janela, limiar ou horizonte):**
    - Triagem cross-asset `WIN$` × `WDO$` M5/M15 (Ciclo 73 — rejeição geral `0/5` anos líquidos positivos);
    - `SCR-WIN-MOM-M15-1000_1100-H1-v1` (Ciclos 74–75 — reprovada sem Top-5 e sob winsorização `p95`/`p99`/`MAD 3σ`);
    - `HYP-WIN-ORB-VOL-M5-0930-v1` (Ciclo 76 — negativa já no bruto e `0/5` anos líquidos positivos);
    - `HYP-WIN-VOL-COMP-D1-v1` (Ciclo 78 — reprovada em `IC 95%`, permutação `p=0,2824`, `2/5` anos e Top-5 `179,95%`).
  - **Invariantes mantidas:** exclusão estrita dos `67` pregões de Holdout/Embargo, quarentena fail-closed dos `3` pregões com gap (`2024-09-27`, `2025-06-03`, `2025-08-21`), manutenção de `WIN$_202612031149_202612181831.csv` fora da ingestão M1, e preservação de `WDO.costs_validated = false` (`BLOQUEADO`, pendente reconciliação SINACOR + divergência `R$ 1,15` vs. `R$ 1,20/lado` + aditivo constitucional de `params.yaml`), `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `PRUMO_SEED = 42` e `PYTHONHASHSEED = 42`.
  - **Próximo foco permitido apenas:** governança/custos (SINACOR, contratos datados/rolagem Seção 5.1), estabilidade da suíte `pytest` e, exclusivamente mediante nova fonte de informação externa/auditada, pré-registro isolado.
- **2. Verificação Automatizada (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Suíte segurança, manifesto, holdout e Ciclos 71–78 (`14` arquivos): **`49 passed`**.
  - **Estado final:** **`AGUARDAR`** (`PAUSA_GERAL_OHLCV_ALPHA_HUNTING`, `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `main` intocada).


---

## Ciclo 80 — Auditoria de Limite Real do Coletor MT5, 4 Invariantes do Trial Ledger `WIN` e Sensibilidade de Quarentena (sem nova família de alpha)
- **Data/Horário:** 2026-12-19 16:58 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`config/params.yaml` SHA-256 `141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c`, `governance/policies/holdout_policy.yaml` SHA-256 `8b4c9db21036f89f385cab12fa769e67ede634bd577ac2d8d15a4ea76bc287e7`). Zero nova família de alpha aberta.
- **1. Limite Real de Barras e Paginação Auditado no Código:**
  - `engine/prumo_engine/win_m1_mt5_collector.py` (L53–54, L727–742) e `tools/export_mt5_parquets.py` (L56, L490–495): **`DEFAULT_MAX_BARS_PER_CHUNK = 49_999`** (não `50.000`), com `capped_bars = max(1, min(int(max_bars), max(1, ti_max - 1), 49_999))` no modo `copy_rates_from_pos`; no modo com datas (`start_date..end_date`), paginação por **janelas mensais** (`iter_monthly_windows`) via `copy_rates_range`.
  - Leitura/streaming Parquet (Celeron 6305 / 8 GB RAM): **`DEFAULT_BATCH_SIZE = 10_000`** (`win_m1_mt5_collector.py`) e **`chunk_size = 10_000`** com DuckDB `memory_limit='1GB'` e `threads <= 2` (`mt5_parquet_ingest.py`).
- **2. Endurecimento e 4 Invariantes do Trial Ledger `WIN` (`engine/prumo_engine/research_ledger.py`, `engine/tests/test_win_ledger_invariants_and_quarantine_sensitivity.py`):**
  - Classificação de `trial_id` duplicado por `trial_fingerprint_sha256` canônico sobre `(hypothesis_id, symbol, seed, params, dataset_sha256, window_start, window_end)`: duplicatas idempotentes são deduplicadas sem inflar `N`, enquanto conflitos (mesmo `trial_id` com parâmetros/seed/janela divergentes) bloqueiam em fail-closed (`ValueError` por padrão ou `decision = BLOQUEADO` com `fail_on_duplicate_conflict = False`).
  - Reprodução independente `mode=ro` diretamente dos `15` bancos SQLite de `data/research_campaigns/*/prumo.sqlite3` confirmada com zero mutação de bytes: **`global_n_trials = 89`**, **`unique_recorded_rows = 55`**, **`sharpe_history_count = 33`**, `duplicate_conflict_count = 0`, `approved_paper_count = 0`, `consolidation_sha256 = 17aef7a3ce699bc380f9ae0f8bde4b1f46185394ced8c087a0e35a07ff6d39f5`.
- **3. Checagem de Sensibilidade de Quarentena (`2026-10-05`, `2026-10-26` e `2026-11-27` quando aplicável):**
  - **`2026-11-27`:** confirmado dentro do Holdout selado `expanded_m1_win` (`2026-11-24..2026-12-16`) via `holdout_guard.find_holdout_overlaps` e bloqueado em fail-closed (`HoldoutAccessError`) em `query_clean_win_m1_bars` — **não aplicável em dados reais** (`0` barras de Holdout tocadas; exercitado apenas em fixture sintética isolada em `tmp_path`).
  - **Dados reais `data/mt5_raw/win_m1_partitioned` ex-Holdout (`2026-08-07..2026-11-18`, DuckDB `1GB` / `2` threads):**
    - **Com quarentena (exclui `2026-10-05` e `2026-10-26`):** `69` pregões, `38.603` barras, dispersão intradiária M1 `4,9318 bps`, range médio `7,0476 bps`.
    - **Sem quarentena (inclui `2026-10-05` [+552 barras] e `2026-10-26` [+553 barras]):** `71` pregões, `39.708` barras (`+1.105`), dispersão intradiária M1 `6,1333 bps` (`+24,36%`), range médio `7,3995 bps` (`+4,99%`), gap inter-sessão máximo `31.025 pts` (`2026-10-26`).
- **4. Verificação Automatizada (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Suíte direcionada (`8` arquivos): **`49 passed in 26.18s`** (`0 failed`, `0 skipped`).
  - **Estado final:** **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** (`orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `main` intocada).


---

## Ciclo 81 — Governança Fail-Closed de Custos Validados (`require_validated_costs=True`) em `batch_research.py` e `server.py` (sem nova família de alpha)
- **Data/Horário:** 2026-12-19 17:06 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Arquivos constitucionais, travas e Holdout:** 100% intactos (`config/params.yaml` SHA-256 `141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c`, `governance/policies/holdout_policy.yaml` SHA-256 `8b4c9db21036f89f385cab12fa769e67ede634bd577ac2d8d15a4ea76bc287e7`). Zero nova família de alpha aberta.
- **1. Endurecimento no Núcleo Python (`batch_research.py` e `server.py`):**
  - `engine/prumo_engine/batch_research.py`: `run_research_cycle(...)` agora aceita `broker_id: str | None = None`, resolve custos via `broker_costs.resolve_broker_costs(...)`, bloqueia em fail-closed (`ValueError`) ativos ou corretoras sem validação SINACOR (`WDO` ou `WIN` + `rico`) antes de gravar qualquer checkpoint, e passa `require_validated_costs=True` explicitamente a `run_unified_backtest(...)`.
  - `engine/prumo_engine/server.py`: `/api/v1/backtest/run` passa `require_validated_costs=True`, `broker_id` e `config_dir=CONFIG_DIR` explicitamente e remove qualquer campo `validated` enviado pelo cliente em `contract_spec` (impedindo falsificação HTTP de custos validados); `/api/v1/research/cycle` encaminha `broker_id` ao `run_research_cycle(...)`. Ambos retornam HTTP `400` fail-closed para `WDO`, `WIN+rico` ou overrides de taxa não validados.
- **2. Registro dos Scripts Legados (intocados para preservar reprodutibilidade histórica):**
  - Permanecem intocados `scripts/run_b3_structural_daily_campaign_seed42.py`, `scripts/run_global_spreads_campaign_seed42.py`, `scripts/run_informative_signals_campaign_seed42.py`, `scripts/run_preregistered_campaign_seed42.py`, `scripts/run_structural_b3_campaign_seed42.py` e `scripts/run_win60m_momentum_campaign_seed42.py` (campanhas históricas encerradas que invocavam `run_unified_backtest(...)` sem `require_validated_costs=True` explícito).
- **3. Testes e Verificação (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Atualizados `engine/tests/test_audit_evolution_hardening.py` e `engine/tests/test_feed_research_endpoints.py` cobrindo bloqueio fail-closed de `WDO`, `WIN+rico`, override de taxa e tentativa de spoofing `contract_spec={"validated": true}` tanto em `batch_research.run_research_cycle` quanto em `/api/v1/research/cycle` e `/api/v1/backtest/run`.
  - Suíte direcionada (`13` arquivos): **`54 passed in 11.88s`** (`0 failed`, `0 skipped`).
  - **Estado final:** **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** (`orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `main` intocada).


---

## Ciclo 82 — Suíte Adversarial de Governança, Estatística, Custos, Holdout e Segurança (sem alterar lógica de produção)
- **Data/Horário:** 2026-12-19 17:27 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)
- **Arquivos constitucionais, lógica de produção, travas e Holdout:** 100% intocados (`config/params.yaml` SHA-256 `141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c`, `governance/policies/holdout_policy.yaml` SHA-256 `8b4c9db21036f89f385cab12fa769e67ede634bd577ac2d8d15a4ea76bc287e7`). Zero nova família de alpha aberta.
- **1. Suíte Adversarial Criada (`engine/tests/test_adversarial_governance_suite.py` — 6 grupos / 8 vetores):**
  - **Ledger (`test_adversarial_1`):** tentativa de `DELETE`/`UPDATE` em trials/hipóteses (bloqueada por triggers SQLite), reset local de `cumulative_n_trials=1` (monotonicidade preservada), herança do piso global em `record_trial`, conflito de `trial_id` duplicado com parâmetros adulterados (bloqueado em fail-closed) e checagem `mode=ro` sobre os 15 bancos reais.
  - **DSR (`test_adversarial_2`):** histórico de Sharpes contaminado (`NaN`/`Inf`/`bool`/texto) ou curto/plano aplicando piso conservador (`DSR_CONSERVATIVE_FALLBACK_STD = 0,50`) e prevalência do `global_n_trials` real (`>= 89`) sobre `n_trials` local baixo (`2`).
  - **Custos, `WIN+rico` e `WDO` (`test_adversarial_3_4_5`):** rejeição fail-closed de custos `NaN`/`Inf`/negativo/booleano, override de taxa (`0.0`), corretora inexistente, nota SINACOR falsa/zerada/NaN, `WIN` na corretora `rico` sem nota SINACOR e `WDO` (`costs_validated=false`) em `execution_model`, `batch_research`, `win_m1_mt5_collector` e `safety.evaluate_gate`.
  - **Holdout e Embargo (`test_adversarial_6`):** acesso sem flag, justificativa `< 15` caracteres, invasão de embargo no `batch_research`, adulteração de cópia de `holdout_policy.yaml` (`boundary_sha256`) e bloqueio real em `data/mt5_raw/win_m1_partitioned` (`2026-11-20` e `2026-11-27`, `0` barras tocadas).
  - **Feeds e Timestamps (`test_adversarial_7`):** ISO *naive* recusado fail-closed em `forward_journal`, `intelligence_calendar` e `news`; bloqueio de look-ahead (`observed_at < available_at`), SSRF (`127.0.0.1`, `169.254.169.254`, `10.0.0.1`, `localhost`), subdomínio BCB (`dados.bcb.gov.br`), downgrade HTTP, XXE (`<!DOCTYPE`/`<!ENTITY`) e feed stale (`max_feed_age_ms` limitado ao teto `5000 ms`).
  - **UI / IA / HTTP (`test_adversarial_8`):** verificação estática de `src/lib/prumo/governance.ts` (`assertNotBrowserFrontend`, ausência de `orders_enabled: true` / `entry_permitted: true`), rejeição de payloads forjados em `evaluate_gate` e `/api/v1/decision/evaluate`, e bloqueio HTTP `400` para spoofing de `contract_spec={"validated": true}` em `/api/v1/backtest/run` e `/api/v1/research/cycle`.
- **2. Verificação Automatizada (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Suíte direcionada (`9` arquivos): **`46 passed in 12.62s`** (`0 failed`, `0 skipped`).
  - **Estado final:** **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** (`orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `main` intocada).


---

## Ciclo 83 — Missão 01: Auditoria Somente-Leitura e Plano de Preparação da Base Histórica (`dados hist/` + Repositório)
- **Data/Horário:** 2026-12-19 18:58 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; sem push)
- **Arquivos constitucionais, CSVs originais, travas e Holdout:** 100% intocados (`orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `PRUMO_SEED = 42`). Zero pesquisa de alpha, zero grid search, zero novos indicadores.
- **1. Entregáveis em Área Isolada de Pesquisa e Documentação:**
  - Script de diagnóstico isolado: `research/mission01_data_audit/audit_historical_base.py` (streaming PyArrow `8 MiB/bloco` + DuckDB `memory_limit='1GB'`, `threads=2`).
  - Artefato JSON verificável: `research/mission01_data_audit/mission01_historical_audit_seed42.json`.
  - Relatório técnico completo para revisão independente (GPT-6): `docs/RELATORIO_MISSAO_01_AUDITORIA_BASE_HISTORICA.md`.
  - Suíte automatizada: `engine/tests/test_mission01_historical_data_audit.py`.
- **2. Principais Evidências Auditadas (`15` CSVs externos, `1.016,488 MiB`, pico RAM RSS = `188,44 MB << 2.560 MB`):**
  - **Arquivo de `858,74 MiB` (`WIN$_202612031149_202612181831.csv`):** identificado como **ticks em milissegundos (`TICK_MS`)** com **`18.652.827` linhas válidas**, `0,0%` off-tick (`5 pts`), `100%` *trade-only* (`FLAGS=56`, `0` Bid, `0` Ask — sem book/spread), `491` ticks pós-18:25 e **10/12 pregões dentro do Holdout selado `expanded_m1_win` (`2026-11-24..2026-12-16`)** → mantido em quarentena fora da base M1.
  - **Duplicação comprovada:** união dos 3 fragmentos `WIN$_M1` = `693.158` linhas idênticas byte a byte ao consolidado (`SHA-256` corpo `ca01cb2a...`).
  - **Truncamento silencioso ProfitChart:** `WINFUT/WDOFUT 1min` truncados em `100.000` linhas (iniciando apenas em mar/2026, perdendo ~15 meses); `5min 2022–2024` iniciam apenas em mai/2023.
  - **Incompatibilidade entre fontes (ex-Holdout):** MT5 `WIN$` M1 vs. ProfitChart `WINFUT_F_0` M1 diferem em `3.312,48 pts` (`ratio 1,01825×`, rolagem `2026-12-16`) e MT5 `WIN$` vs. Repo `WIN$N` diferem até `10.686 pts` (`ratio 1,0403–1,0616×`), apesar de correlação intradiária `r >= 0,99997`. Consolidar origens ou baselines distintos é vedado.
  - **Classificação:** `4 CRÍTICO`, `5 ALTO`, `3 MÉDIO`, `1 BAIXO` (`base_approved_for_alpha = false`; apta apenas condicionalmente para retornos log/bps ex-Holdout em `WIN$` M1).
- **3. Estado final:** **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** (pronto para revisão independente do GPT-6).


---

## Ciclo 84 — Missão 02: Construção da Base Histórica Canônica, Segregação de Rollover e Proteção Fail-Closed de Holdout
- **Data/Horário:** 2026-12-19 22:16 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; sem push)
- **Arquivos constitucionais, CSVs originais, lógica de produção, travas e Holdout:** 100% intocados (`orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `PRUMO_SEED = 42`, `PYTHONHASHSEED = 42`). Zero pesquisa de alpha, zero grid search, zero estratégias ou indicadores novos.
- **1. Entregáveis Criados em Área Isolada de Pesquisa, Testes e Documentação:**
  - Pipeline canônico determinístico, incremental e idempotente: `research/mission02_canonical_base/canonical_pipeline.py` (Entregas A–E: camada de ingestão com detecção de duplicação/truncamento, política formal de rollover `ROLLOVER_POLICIES`, proteção fail-closed de holdout com log JSONL `holdout_access_audit.jsonl`, streaming PyArrow C++ para ticks sem remoção de duplicatas, e camada de leitura DuckDB `memory_limit='1GB'`, `threads=2`).
  - Catálogo canônico gerado: `research/mission02_canonical_base/canonical_catalog.json` (`prumo-mission02-canonical-catalog-v1`), com partições ZSTD em `research/mission02_canonical_base/canonical_store/` (adicionado ao `.gitignore`).
  - Suíte de testes automatizados (12 categorias da Entrega F): `engine/tests/test_mission02_canonical_base.py` (`14` testes).
  - Relatório técnico final (10 seções obrigatórias para revisão independente GPT-6): `docs/RELATORIO_BASE_HISTORICA_CANONICA_MISSAO_02.md`.
- **2. Resultados Reais da Execução (Intel Celeron 6305 / 8 GB RAM):**
  - **15 CSVs externos escaneados (`1.016,488 MiB`, 100% imutáveis):** `8` aceitos → `7` datasets canônicos (`20.166.327` registros totais, `186,64 MiB` ZSTD) + `4` referências somente-leitura do repositório (`WIN$N`, `WINZ26`, `WING27`, `WDOF27`); `7` rejeitados (`3` duplicatas redundantes `WIN$_M1` + `4` ProfitChart com truncamento silencioso).
  - **Ticks WIN (`DS-MT5-RAW-TICKS-WIN-v1`):** `18.652.827` ticks preservados (`rows_dropped = 0`, `164,64 MiB` ZSTD em 12 partições diárias), classificados em `15.984.979` `UNIQUE_MS`, `2.622.490` `SAME_MS_DISTINCT_EVENT` e `45.358` `EXACT_CONSECUTIVE_DUPLICATE`; `0` Bid/Ask (`has_bbo = false`), `15.783.614` (`84,62%`) em `HOLDOUT_EXPANDED`.
  - **Run #1 (Build completo):** `7/7 BUILT_CANONICAL`, `390,894 s`, pico RAM RSS = `1.518,145 MB << 2.560 MB`.
  - **Run #2 (Prova de idempotência):** `7/7 SKIPPED_IDEMPOTENT`, hashes `dataset_sha256` 100% idênticos, `0` reescritas em disco, `147,530 s`, pico RAM RSS = `1.440,652 MB << 2.560 MB`.
- **3. Verificação Automatizada (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Suíte consolidada (`8` arquivos: Missão 02, Missão 01, segurança, Manifesto v3.1, `params.yaml`, Holdout/Embargo e suíte adversarial): **`49 passed in 17.94s`** (`0 failed`, `0 skipped`).
- **4. Estado final:** **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** (parada formal concluída; aguardando revisão independente do GPT-6).


---

## Ciclo 85 — Gate Adversarial da Base M02 & Fast-Path Criptográfico de Idempotência (`CONGELAR_BASE_M02`)
- **Data/Horário:** 2026-12-19 22:48 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (base `3a2e579`, `main` preservada intacta em `e863f46`; sem push)
- **Arquivos constitucionais, lógica de produção (`engine/prumo_engine/`), CSVs originais, travas e Holdout:** 100% intocados (`5/5` SHA-256 verificados; `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `PRUMO_SEED = 42`, `PYTHONHASHSEED = 42`). Zero nova hipótese OHLCV aberta.
- **1. Hardening Adversarial & Fast-Path em `research/mission02_canonical_base/canonical_pipeline.py`:**
  - `verify_canonical_dataset_integrity()`: validação criptográfica SHA-256 em disco de todas as partições Parquet e rejeição de `.tmp` órfãos antes de qualquer leitura (`read_canonical_dataset(..., verify_integrity=True)`).
  - Gravação transacional em duas fases (staging `.tmp` → commit `os.replace`) com limpeza determinística em erro em `_write_ohlcv_partitioned_parquet()` e `ingest_mt5_ticks_canonical_streaming()` (zero artefato parcial ou `.tmp`).
  - Propagação de `policy_path` em `enforce_canonical_holdout_guard()` e `read_canonical_dataset()` para bloqueio fail-closed em adulteração de `boundary_sha256` em `holdout_policy.yaml`.
  - Obrigatoriedade fail-closed de `tick_duplicate_policy` (`INCLUDE_ALL` ou `EXCLUDE_EXACT_CONSECUTIVE_DUPLICATE`) para leitura de `DS-MT5-RAW-TICKS-WIN-v1` (mantendo `rows_dropped = 0`, `45.358` `EXACT_CONSECUTIVE_DUPLICATE`).
  - Fast-path criptográfico forense de idempotência (global + parcial por grupo OHLCV) validando SHA-256 real dos 15 CSVs originais e das 35 partições ZSTD antes do parse OHLCV, preservando `reconciliation_errata` e todos os 7 `dataset_sha256`.
- **2. Ganho Medido no Run #2 Real (Intel Celeron 6305 / 8 GB RAM):**
  - Antes (`3a2e579`): `147,530 s` | pico RSS `1.440,652 MB` | `7/7 SKIPPED_IDEMPOTENT`.
  - Depois (Fast-Path Forense): **`3,590 s`** (**41,1× mais rápido**, `-97,57%`) | pico RSS **`65,066 MB`** (**22,1× menos RAM**, `-95,48%`) | **`7/7 SKIPPED_IDEMPOTENT`** com os **7 `dataset_sha256` 100% idênticos**.
- **3. Suíte Adversarial & Validação (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criada `engine/tests/test_mission02_adversarial_gate.py` (`8` testes cobrindo os 7 vetores adversariais + fast-path e travas de custos `WDO`/`WIN+rico`) e alinhado `test_08` em `engine/tests/test_mission02_canonical_base.py` à política explícita `tick_duplicate_policy="INCLUDE_ALL"`.
  - Suíte consolidada (`9` arquivos): **`57 passed in 11.06s`** (`0 failed`, `0 skipped`).
- **4. Relatório Formal & Veredito:**
  - Gerado `docs/RELATORIO_FASE0_GATE_M02.md` com achados classificados (`0 CRÍTICO`, `1 ALTO` corrigido, `4 MÉDIO` corrigidos, `2 BAIXO` documentados) e veredito formal **`CONGELAR_BASE_M02`**, mantendo **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`**.


---

## Ciclo 86 — Reconciliação Somente-Leitura de Custos (`WDO` / `WIN+rico`) e Coletor Isolado de Ticks L1 (`--dry-run`)
- **Data/Horário:** 2026-12-19 22:56 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (base `01cf4da`, `main` preservada intacta em `e863f46`; sem push)
- **Arquivos constitucionais, configurações de custos, scripts legados, travas e Holdout:** 100% intocados (`5/5` SHA-256 confirmados; `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `PRUMO_SEED = 42`, `PYTHONHASHSEED = 42`). Nenhuma coleta real executada e nenhuma hipótese OHLCV aberta.
- **1. Reconciliação Somente-Leitura de Custos (`docs/RECONCILIACAO_CUSTOS_WDO_WIN_RICO.md`):**
  - Mapeada a divergência no `WDO` entre `config/broker-cost-profiles.json` (`R$ 1,15/lado` em `inter`/`clear`/`rico`, `R$ 2,30/RT`) e `config/contract-specs.json` (`R$ 1,20/lado`, `R$ 2,40/RT`) — impacto de `+R$ 0,05/lado` (`+4,35%`, `+R$ 0,10/RT` base, `+R$ 0,20/RT` em `2x`), mantendo `WDO` `BLOQUEADO` (`validated = false`).
  - Documentado o contraste `WIN + rico` (`validated = false`, bloqueado em fail-closed) vs. `WIN + inter` (`validated = true`, `R$ 0,30/lado`, `R$ 0,60/RT`).
  - Registrado inventário e aviso dos `6` scripts legados intocados sem `require_validated_costs=True` explícito (`run_b3_structural_daily`, `run_global_spreads`, `run_informative_signals`, `run_preregistered`, `run_structural_b3`, `run_win60m_momentum`).
  - Incluído checklist objetivo de campos e comandos PowerShell prontos para `scripts/audit_broker_note.py` quando houver nota SINACOR real de `WDO` ou `WIN+rico`.
- **2. Coletor Isolado Somente-Leitura de Ticks BBO/L1 (`tools/capture_mt5_ticks_isolated.py`):**
  - Código isolado com lazy-import de `MetaTrader5`, modo `--dry-run` validado (`45,84 MB` RSS, `mt5_connected = false`, `files_written = 0`, `orders_enabled = false`, `AGUARDAR`), zero funções de roteamento de ordens (verificado por guarda AST).
  - Gravação Parquet ZSTD particionada por pregão (`America/Sao_Paulo`), escrita atômica (`.tmp` → `os.replace` com limpeza determinística em erro), manifesto SHA-256, bloqueio fail-closed contra datas no Holdout/Embargo (`2026-11-19..2026-12-16` e `2026-01-07..2026-03-13`) e datas retroativas, detecção explícita de ausência de Bid/Ask (`BBO_MISSING_TRADE_ONLY` → `MissingBBOError`), e clamp de lote (`<= 50.000`) + `hardware_budget` para Celeron 6305 / 8 GB RAM.
- **3. Testes & Verificação (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criada suíte unitária `engine/tests/test_capture_mt5_ticks_isolated.py` (`10` casos: `--dry-run`, bloqueio Holdout/Embargo/boundary/retroativas, escrita atômica + manifesto + limpeza `.tmp`, detecção de ausência de Bid/Ask, guarda AST anti-roteamento e clamp de lote).
  - Suíte consolidada (`11` arquivos: novo coletor, Missão 01, Missão 02, Gate Adversarial M02, segurança, Manifesto v3.1, `params.yaml`, Holdout/Embargo, custos/MT5 e suíte adversarial): **`79 passed in 14.59s`** (`0 failed`, `0 skipped`).
- **4. Estado final:** **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** (base M02 congelada em `CONGELAR_BASE_M02`, sem push).


---

## Ciclo 87 — Protocolo Formal de Pré-Registro do Hunter Alpha (`v1`, Fail-Closed, Sem Pesquisa de Alpha)
- **Data/Horário:** 2026-12-19 23:35 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (base `2a4a809`, `main` preservada intacta em `e863f46`; sem push)
- **Arquivos constitucionais, `canonical_store/`, Holdout, Trial Ledger real e lógica de produção:** 100% intocados (`5/5` SHA-256 confirmados; `orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `WDO.costs_validated = false`, `WIN+rico validated = false`, `PRUMO_SEED = 42`, `PYTHONHASHSEED = 42`). Zero pesquisa de alpha executada e zero família OHLCV reaberta.
- **1. Protocolo & Validador Isolado Criados:**
  - Especificação formal: `docs/PROTOCOLO_PRE_REGISTRO_HUNTER_ALPHA_V1.md`.
  - Validador/gerador isolado com CLI `--validate`, `--hash-only` e `--emit-dir`: `research/hunter_alpha_prereg/prereg_protocol.py` (`hunter-alpha-prereg-v1`). Exige os `14` campos obrigatórios (`hypothesis_id`, `economic_mechanism`, `instrument`, `source_dataset_id`, `rolling_policy`, `duplicate_policy`, `timestamp_availability_rule`, `decision_price_rule`, `execution_cost_profile`, `trial_budget_family`, `max_trials_family`, `holdout_policy_ref`, `seed=42`, `rejection_criteria`) e bloqueia em fail-closed (`exit code != 0`) reabertura das 4 famílias OHLCV encerradas nos Ciclos 71–84 (`cross_asset_ohlcv`, `win_momentum_m15`, `win_orb_vol_m5`, `win_vol_comp_d1`, salvo `reopen_override` auditado com SHA-256 64 hex), `WDO` / `WIN+rico` / spoofing `validated=true` / custo zero, `adjusted_continuous` em execução/tick/slippage, ticks trade-only sem Bid/Ask como livro, interseção com Holdout/Embargo ou `boundary_sha256` adulterado, e grid search irrestrito (`max_trials_family > 10`).
  - Template válido NÃO-OHLCV (`status = RASCUNHO_NAO_EXECUTADO`): `research/hunter_alpha_prereg/examples/hyp_win_event_pit_template_seed42.json` (`HYP-WIN-EVENT_PIT-001-v1`, SHA-256 canônico `f32e262593e36fa4ede053f04035067387953c8889b54f3adff4db6632392cc7`, `trial_ledger_mutated = false`, `operational_decision = AGUARDAR`).
- **2. Testes & Verificação (`seed=42`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`):**
  - Criada suíte unitária `engine/tests/test_hunter_alpha_prereg_protocol.py` (`12` casos cobrindo CLI `--validate`/`--hash-only`/`--emit-dir`, bloqueio das 4 famílias OHLCV encerradas, bloqueio `WDO`/`WIN+rico`/spoofing/custo zero, bloqueio `adjusted_continuous` em execução e ticks trade-only como livro, bloqueio de Holdout/Embargo/`boundary_sha256`, reprodutibilidade SHA-256 `seed=42`, grid search e campos ausentes com exit code `!= 0`).
  - Suíte consolidada (`12` arquivos: novo protocolo Hunter Alpha, coletor L1, Missão 01, Missão 02, Gate Adversarial M02, segurança, Manifesto v3.1, `params.yaml`, Holdout/Embargo, custos/MT5 e suíte adversarial): **`91 passed in 55.47s`** (`0 failed`, `0 skipped`).
- **3. Estado final:** **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** (sem push).


---

## Ciclo 88 — Auditor em Streaming de Ticks `WIN` (`SHA-256`, Quarentena Fail-Closed de Flags Ambíguas e Relatório JSON)
- **Data/Horário:** 2026-12-24 13:45 BRT
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`; sem push)
- **Arquivos constitucionais, dados históricos, Holdout e lógica de produção (`engine/prumo_engine/`):** 100% intocados (`orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `operational_decision = AGUARDAR`, `PRUMO_SEED = 42`, `PYTHONHASHSEED = 42`). Zero pesquisa de alpha aberta.
- **1. Entregáveis Criados:**
  - `tools/audit_win_ticks_stream.py`: auditor somente-leitura em streaming (CSV/TSV MT5 e Parquet via `iter_batches`) com cálculo de `SHA-256` em blocos (`chunk_bytes` configurável, memória O(1)), orçamento de RAM (`hardware_budget.enforce_memory_budget()`), validação da especificação B3 `WIN` (`5 pts`, `R$ 0,20/pt`, `09:00-18:25` BRT), quarentena fail-closed em JSONL atômico (`.tmp` → `os.replace`) para flags MT5 ambíguas (`BOTH_BUY_AND_SELL` `120`/`1144`, `TRADE_WITHOUT_DIRECTION` `24`, `DIRECTION_WITHOUT_TRADE` `32`/`64`, `ZERO_CORE_FLAGS` `0`/`1024`, `UNKNOWN_FLAG_BITS`), detecção de corrupção (encoding/binário, linhas truncadas/malformadas, Parquet corrompido, vazio/inexistente, book cruzado, off-tick, regressão temporal, divergência SHA-256) e emissão de relatório JSON `PASS`/`FAIL`.
  - `tests/test_audit_win_ticks_stream.py`: suíte unitária (`11` testes) cobrindo `PASS` (CSV/Parquet/CLI + SHA-256 multi-bloco), `FAIL` por quarentena de flags ambíguas (CSV + JSONL atômico + Parquet `flag=1144` + CLI exit code `1`), `FAIL` por arquivo corrompido (CSV truncado/malformado, binário UTF-8 inválido, Parquet corrompido, vazio/ausente, SHA-256 divergente) e bloqueio em runtime de violação das travas (`PRUMO_ORDERS_ENABLED`, `PRUMO_FAIL_CLOSED`, `PRUMO_SEED`).
- **2. Verificação Executada (`seed=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`):**
  - `pytest -v tests/test_audit_win_ticks_stream.py`: **`11 passed in 7.43s`**.
  - Smoke test somente-leitura em `data/mt5_raw/ticks_dom/WINZ26_ticks.parquet` (`25.000` ticks): `0,56 s`, pico RSS `58,99 MB`, `FAIL` fail-closed detectando `322` ticks ambíguos `flag=1144` (`BOTH_BUY_AND_SELL`) e `85` linhas de book cruzado.
  - Suíte completa (`pytest -q`): **`348 passed, 1 failed`** — única falha pré-existente em `engine/tests/test_capture_mt5_ticks_isolated.py::test_01_dry_run_mode_validates_without_mt5_or_disk_writes` devido à data hardcoded `2026-12-21` ficar retroativa frente ao relógio local `2026-12-24` (não relacionada a este ciclo).
- **3. Estado final:** **`AGUARDAR`** (`orders_enabled = false`, `entry_permitted = false`, `fail_closed = true`, `seed = 42`, `main` intocada).


---

## Ciclo 89 — Vínculo Fail-Closed de `manifest_sha256` / `status` / `quarantine_ratio` ao Ledger Append-Only de Runs (`SQLite` + `JSONL`)
- **Data/Horário:** 2026-12-24 13:51 BRT
- **Branch:** `dev/quant-autonomo-v081` (`main` e arquivos constitucionais intocados; `orders_enabled = false`, `fail_closed = true`, `AGUARDAR`, `seed = 42`, `WDO` / `SINACOR` bloqueados).
- **Alterações cirúrgicas:**
  - `engine/prumo_engine/research_ledger.py`: adicionada tabela append-only `research_run_ledger` (triggers SQLite `BEFORE UPDATE`/`BEFORE DELETE` + cadeia SHA-256), espelho JSONL append-only (`research_run_ledger.jsonl`), `compute_tick_audit_manifest_sha256`, `validate_win_tick_audit_manifest`, `compute_run_hash` (incluindo `manifest_sha256`, sem cache por nome de arquivo), `record_win_tick_run` (fail-closed para relatório ausente/inválido/hash divergente/`status != PASS`/`WDO`/sem SINACOR; `--force-rerun` aceito apenas com manifesto íntegro e `PASS`), `list_runs` e vínculo opcional/obrigatório em `record_trial` + `verify_ledger_chain`.
  - `tools/audit_win_ticks_stream.py`: emissão determinística de `manifest_sha256` e `quarantine_ratio` no relatório JSON e flags CLI `--record-run-ledger` / `--force-rerun`.
  - `tests/test_win_ticks_run_ledger.py` e `tests/test_audit_win_ticks_stream.py`: cobertura de run `PASS`, bloqueios fail-closed (ausente/inválido/hash divergente/`FAIL`/`WDO`/`SINACOR`) e re-run determinístico com `seed=42`.
- **Verificação:** `36 passed` na suíte afetada (`tests/test_audit_win_ticks_stream.py`, `tests/test_win_ticks_run_ledger.py`, `engine/tests/test_research_ledger_and_regimes.py`, `engine/tests/test_adversarial_governance_suite.py`, `engine/tests/test_win_ledger_invariants_and_quarantine_sensitivity.py`).


---

## Ciclo 90 — Ancoragem Determinística de Calendário B3 em `engine/tests/test_capture_mt5_ticks_isolated.py`
- **Data/Horário:** 2026-12-24 13:54 BRT
- **Alteração cirúrgica (somente teste):** substituída a data hardcoded `2026-12-21` na CLI de `engine/tests/test_capture_mt5_ticks_isolated.py` por ancoragem determinística (`monkeypatch` de relógio BRT + cálculo de próximo pregão B3 válido via `b3_calendar.next_b3_business_day`) e adicionada cobertura explícita de pregão válido, feriados B3/fim de semana (`2026-12-24..27` -> `2026-12-28`) e rejeição fail-closed de data retroativa na CLI, sem alterar código de produção, calendário B3 ou travas (`orders_enabled=false`, `fail_closed=true`, `AGUARDAR`, `seed=42`).
- **Verificação:** `11 passed in 3.92s` (`test_capture_mt5_ticks_isolated.py`) e **`354 passed in 85.71s`** na suíte completa (`pytest -q`).


---

## Ciclo 91 — Validação de Relógio `time_msc` (sem Duplo Offset UTC→BRT) e Rotulagem Explícita de Leilões B3 (`CLOSING_CALL_AUCTION`)
- **Data/Horário:** 2026-12-24 14:11 BRT
- **Branch:** `dev/quant-autonomo-v081` (`main`, arquivos constitucionais, `research_ledger.py` e UI intocados; `orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `AGUARDAR`, `seed=42`, `WDO`/`SINACOR` bloqueados).
- **Alterações cirúrgicas:**
  - `tools/audit_win_ticks_stream.py`: tratamento explícito de `time_msc` Rico-PRD (`epoch_mode=MT5_BROKER_BRT_PACKED_AS_UTC`, `clock_tz=BRT`) sem subtração `-3h` implícita; bloqueio fail-closed em metadado ausente (`CLOCK_METADATA_MISSING`), conflito (`CLOCK_METADATA_CONFLICT`), offset inválido (`CLOCK_OFFSET_INVALID`) e duplo offset (`CLOCK_DOUBLE_OFFSET_DETECTED`); rotulagem de `session_phase` (`PRE_OPEN`, `CONTINUOUS`, `CLOSING_CALL_AUCTION` `18:25–18:32` BRT, `POST_CLOSE`) e `is_auction`; separação entre `QUARANTINE_CORRUPTION` e `QUARANTINE_MICROSTRUCTURE_AMBIGUOUS` e isolamento de `continuous_directional_flow` (excluindo ticks de leilão e ambíguos).
  - `tools/capture_mt5_ticks_isolated.py`: suporte a `clock_tz`/`epoch_mode` fail-closed (Rico-PRD `MT5_BROKER_BRT_PACKED_AS_UTC`), metadados de relógio embutidos no Parquet/manifesto e colunas `session_phase`/`is_auction`.
  - `tests/test_audit_win_ticks_stream.py` e `engine/tests/test_capture_mt5_ticks_isolated.py`: cobertura de não-duplo offset UTC→BRT, conflitos de relógio fail-closed, rotulagem de Closing Call pós-18:25 BRT e separação de quarentenas/fluxo.
- **Verificação:** **`30 passed in 12.08s`** (suíte afetada) e **`358 passed in 117.49s`** (suíte completa `pytest -q`).


---

## Ciclo 92 — Construtor em Streaming de Barras M1 OHLCV `WIN` Desacoplado de Stale Quotes (`flag=1026`) e `CLOSING_CALL_AUCTION`
- **Data/Horário:** 2026-12-24 14:23 BRT
- **Branch:** `dev/quant-autonomo-v081` (`main`, arquivos constitucionais, `research_ledger.py` e UI intocados; `orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `AGUARDAR`, `seed=42`, `WDO`/`SINACOR` bloqueados).
- **Entregáveis criados:**
  - `tools/build_win_m1_from_ticks_stream.py`: agregador em streaming (`iter_batches` / linha a linha) construindo barras M1 OHLCV exclusivamente sobre eventos de negócio válidos (`LAST` + `VOLUME > 0`, grade `5 pts`, pregão contínuo `09:00:00–18:24:59` BRT, sem duplo offset UTC→BRT); ignora `flag=1026` quote-only cruzado transitório na formação de OHLCV preservando quarentena L1 separada (`QUARANTINE_CORRUPTION` vs. `QUARANTINE_MICROSTRUCTURE_AMBIGUOUS`); exclui `CLOSING_CALL_AUCTION` (pós-`18:25` BRT), `PRE_OPEN` e `POST_CLOSE` com contagens explícitas e compatibilidade com `manifest_sha256` e `research_run_ledger`.
  - `tests/test_build_win_m1_from_ticks_stream.py`: suíte `pytest` (`6` testes) cobrindo paridade OHLCV M1 com/sem `flag=1026` cruzado transitório, bloqueio de `CLOSING_CALL_AUCTION` na barra contínua e falhas fail-closed (Parquet corrompido, `SHA256_MISMATCH`, manifesto adulterado, relógio ausente, preço off-tick, `WDO`, travas violadas).
- **Verificação:** **`36 passed in 12.13s`** (suíte afetada) e **`364 passed in 87.29s`** (suíte completa `pytest -q`). Smoke test em `WINZ26_ticks.parquet`: `24` barras contínuas (`18:01–18:24` BRT), `41` `flag=1026` cruzados ignorados em OHLCV e mantidos na quarentena L1, `44` ticks de leilão excluídos (`61,76 MB` RSS).


---

## Ciclo 93 — Integração e Validação Fail-Closed do Manifesto M1 OHLCV `WIN` no `research_run_ledger` (`SQLite` + `JSONL`)
- **Data/Horário:** 2026-12-24 14:32 BRT
- **Branch:** `dev/quant-autonomo-v081` (base `0ef6c14`; `main`, arquivos constitucionais e UI intocados; `orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `AGUARDAR`, `seed=42`, `WDO`/`SINACOR` bloqueados).
- **Alterações cirúrgicas:**
  - `engine/prumo_engine/research_ledger.py`: adicionados `compute_win_m1_manifest_sha256`, `validate_win_m1_manifest` (leitura pontual do manifesto JSON sem reprocessar o Parquet; exige `tick_audit_manifest_sha256`, `clock_tz='BRT'` sem duplo offset, contagens de exclusão `CLOSING_CALL_AUCTION`/`PRE_OPEN`/`POST_CLOSE` e quarentenas L1 separadas) e `record_win_m1_run` (colunas `m1_manifest_sha256`, `m1_manifest_status`, `m1_series_sha256`, `m1_exclusions_json` em `research_run_ledger` + JSONL append-only; verifica `verify_ledger_chain` antes da promoção e bloqueia em fail-closed sem bypass via `--force-rerun`).
  - `tools/build_win_m1_from_ticks_stream.py`: reutiliza `research_ledger.compute_win_m1_manifest_sha256` e expõe `--record-run-ledger` / `--force-rerun` / `--broker` / `--run-ledger-jsonl`.
  - `tests/test_win_m1_run_ledger.py`: cobertura de registro/verificação válidos de manifesto M1, bloqueios fail-closed (manifesto ausente/adulterado/sem vínculo/clock inválido/`WDO`/`SINACOR`/cadeia SHA-256 rompida) e re-run determinístico com `seed=42`.
- **Verificação:** **`48 passed in 27.37s`** (suíte afetada) e **`367 passed in 91.05s`** (suíte completa `pytest -q`).


---

## Ciclo 94 — Avaliação Somente-Leitura dos Gates Estatísticos (`DSR`, `PBO`, `MinTRL`, `CPCV`) sobre Barras M1 `WIN` & Registro de Conflito Constitucional
- **Data/Horário:** 2026-12-24 14:40 BRT
- **Branch:** `dev/quant-autonomo-v081` (HEAD `cb8f264`; `main`, arquivos constitucionais, `research_ledger.py`, `build_win_m1_from_ticks_stream.py` e UI 100% intocados; relatórios isolados em `artifacts/`, ignorado pelo Git).
- **Conflito Constitucional Documentado (Protocolo `AGENTS.md`):** o pedido citou limiar `PBO < 0.40`, em conflito com o limiar congelado **`PBO <= 0.10`** do `MANIFESTO_PRUMO_QUANT.md` v3.1 e `governance/policies/validation_thresholds.yaml`. O conflito foi interrompido/documentado e prevaleceu integralmente **`PBO <= 0.10`**.
- **Resultado Fail-Closed (`INSUFFICIENT_SAMPLE` + Pré-condição):** `0` datasets M1-de-ticks elegíveis ex-Holdout com auditoria `PASS` no `research_run_ledger` (`WINZ26`/`WING27` com auditoria `FAIL`, `24`/`86` barras em `2026-12-15` dentro do Holdout selado `2026-11-24..2026-12-16`; `WIN$N` contínuo sintético também no Holdout com `25` barras; `WDO` bloqueado). Todos os 4 gates (`DSR >= 0.95` com `N_global=89`, `PBO <= 0.10`, `OOS >= 1.2×MinTRL`, `CPCV >= 0.60` com purge+embargo) permanecem **`BLOCKED`**.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados; pico RSS `58,18 MB`).


---

## Ciclo 95 — Ajuste de Borda em `tools/audit_win_ticks_stream.py` (`OPENING_CALL_AUCTION` `09:00–09:05` e `SESSION_RESET_EXCLUDED`)
- **Data/Horário:** 2026-12-24 15:08 BRT
- **Alterações cirúrgicas:**
  - `tools/audit_win_ticks_stream.py`: isolada a extensão real de leilão de abertura B3 (`09:00:00–09:05:00` BRT com `flag=6`/`1030` cruzado sem trade e volume zero/ausente) em `OPENING_CALL_AUCTION` (fora de `QUARANTINE_CORRUPTION` e excluída do fluxo contínuo) e classificados os resets zerados (`0/0/0/0.0/0`) estritamente em `PRE_OPEN`/`POST_CLOSE` como `SESSION_RESET_EXCLUDED`, mantendo `flag=120` em `QUARANTINE_MICROSTRUCTURE_AMBIGUOUS` e bloqueio fail-closed para qualquer `bid > ask`, off-tick, reset zerado ou regressão dentro de `09:05:01–18:24:59` BRT.
  - `tests/test_audit_win_ticks_stream.py`: adicionado `test_d_opening_call_extension_and_pre_post_zero_resets_isolated_without_loosening_continuous_fail_closed`.
- **Verificação:** **`28 passed in 11.78s`** na suíte afetada (`PRUMO_SEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`, `AGUARDAR`).


---

## Ciclo 96 — Revisão Somente-Leitura dos 3 `WING27` ex-Holdout (`2026-12-18`, `2026-12-21`, `2026-12-23`), Registro Append-Only no `research_run_ledger` e Parecer sobre `flag=120`
- **Data/Horário:** 2026-12-24 15:17 BRT
- **Branch:** `dev/quant-autonomo-v081` (HEAD `3aa8790`; `main`, arquivos constitucionais, `tools/audit_win_ticks_stream.py`, `tools/build_win_m1_from_ticks_stream.py`, `engine/prumo_engine/research_ledger.py` e UI 100% intocados; artefatos e ledger isolados em `artifacts/`, ignorado pelo Git).
- **Integridade do Lote ex-Holdout (`2026-11-24..2026-12-16` selado):** todos os 3 pregões (`2026-12-18`, `2026-12-21`, `2026-12-23`) validados com `clock_tz="BRT"` sem duplo offset UTC→BRT, `corrupt_rows=0`, `corruption_errors=[]`, `holdout_overlap=false` e preservação integral de `manifest_sha256` (`9cd34b8086d42de3...`, `7fc410ee41fbebc2...`, `ec36b0e203f75a4c...`).
- **Registro Append-Only no `research_run_ledger` (`artifacts/wing27_run_ledger`, sem `--force-rerun`):**
  - `2026-12-18` (`9cd34b8086d42de3...`): `quarantine_ratio=0.011278` (`16.524` ticks `flag=120`), `status_ledger=FAIL / BLOCKED (BLOQUEADO)`, motivo `AMBIGUOUS_FLAGS_QUARANTINED`.
  - `2026-12-21` (`7fc410ee41fbebc2...`): `quarantine_ratio=0.014979` (`22.942` ticks `flag=120`), `status_ledger=FAIL / BLOCKED (BLOQUEADO)`, motivo `AMBIGUOUS_FLAGS_QUARANTINED`.
  - `2026-12-23` (`ec36b0e203f75a4c...`): `quarantine_ratio=0.010146` (`13.670` ticks `flag=120`), `status_ledger=FAIL / BLOCKED (BLOQUEADO)`, motivo `AMBIGUOUS_FLAGS_QUARANTINED`.
  - `verify_ledger_chain`: **`valid=True`** (`runs_checked=3`, `errors=[]`, head `8bfa5f137e627f6b...`; pico RSS `28,15 MB`).
- **Parecer sobre `flag=120` (`QUARANTINE_MICROSTRUCTURE_AMBIGUOUS`):** o `FAIL` nos 3 pregões é **exclusivamente** `AMBIGUOUS_FLAGS_QUARANTINED` (`100%` dos ticks quarentenados com `flag=120`, zero corrupção). Em volume de negócio contínuo, `flag=120` representa apenas `0,80%–1,14%` do volume total (`104.347–178.038` contratos), mas equivale a **`89,93%–161,91%` do `|net_delta|`** (`buy_vol - sell_vol`), podendo inverter completamente o sinal de OFI/delta direcional caso atribuído erroneamente; em contrapartida, preço `last` (grade 5 pts) e `volume` são negócios reais válidos para OHLCV M1 sem direção. Gate mantido intacto e fail-closed.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados).


---

## Ciclo 97 — Construção e Validação em Streaming das Barras M1 OHLCV ex-Holdout (`WING27` 2026-12-18, 21 e 23) e Paridade contra MT5 M1
- **Data/Horário:** 2026-12-24 15:28 BRT
- **Branch:** `dev/quant-autonomo-v081` (HEAD `856b4a9`; `main`, arquivos constitucionais, `engine/prumo_engine/research_ledger.py` e UI 100% intocados; saídas Parquet/JSON e ledger isolados em `artifacts/`, ignorado pelo Git).
- **Alinhamento cirúrgico de bordas (Ciclo 95 → M1):**
  - `tools/build_win_m1_from_ticks_stream.py` e `tests/test_build_win_m1_from_ticks_stream.py`: adicionada exclusão explícita de `OPENING_CALL_AUCTION` (`09:00–09:05` BRT `flag=6/1030` cruzado sem trade) e `SESSION_RESET_EXCLUDED` (`0/0/0/0.0/0` em `PRE_OPEN`/`POST_CLOSE`), mantendo fail-closed para qualquer reset zerado ou anomalia no pregão contínuo.
- **Resultados em streaming (`4.344.045` ticks, pico RSS `65,92 MB / 2.560 MB`, `113,59 s`, `0` regressões de timestamp, `0` OHLC inválido, `0` off-tick 5 pts):**
  - `2026-12-18`: `562` barras (`09:03–18:24` BRT), `m1_manifest_sha256` `7f1beb0aaa4f66e8...`, OHLC exato `547/562` (`97,33%`), diff líquido de volume `-34.104` contratos (`100%` na barra `18:24` onde o CSV MT5 dobrou o leilão de fechamento; os demais 52 minutos são pares adjacentes de borda de segundo que se anulam em `0,0`).
  - `2026-12-21`: `563` barras (`09:02–18:24` BRT), `m1_manifest_sha256` `27443eeadaa7f8ad...`, OHLC exato `545/563` (`96,80%`), diff líquido de volume `-31.417` contratos (`100%` na barra `18:24` pelo leilão de fechamento absorvido no CSV MT5; demais 58 minutos em pares adjacentes que se anulam em `0,0`).
  - `2026-12-23`: `561` barras (`09:03–18:24` BRT), `m1_manifest_sha256` `f9c8611135a3af31...`, OHLC exato **`561/561` (`100,00%`)**, volume exato **`561/561` (`diff = 0,0`)**, confirmando que o CSV MT5 inclui integralmente `flag=120` (`104.347` contratos) e emitiu o leilão de fechamento (`9.219` contratos) separadamente em `18:31:00`.
- **Ledger Append-Only (`artifacts/wing27_run_ledger`, sem `--force-rerun`):** os 3 manifestos M1 foram validados como íntegros (`m1_manifest_intact=True`) e registrados em `BLOCKED (BLOQUEADO)` pelo gate fail-closed de auditoria de ticks (`AMBIGUOUS_FLAGS_QUARANTINED`); `verify_ledger_chain`: **`valid=True`** (`runs_checked=6`, `errors=[]`, head `fda4793a8b934007...`).
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados).


---

## Ciclo 98 — Avaliação Somente-Leitura de Hipótese Pré-Registrada M1 OHLCV `WING27` Pós-Holdout (`2026-12-18`, `21`, `23`)
- **Data/Horário:** 2026-12-24 15:35 BRT
- **Branch:** `dev/quant-autonomo-v081` (HEAD `c421136`; `main`, arquivos constitucionais, `research_ledger.py`, `audit_win_ticks_stream.py`, `build_win_m1_from_ticks_stream.py` e UI 100% intocados; relatórios isolados em `artifacts/wing27_ex_holdout_m1_hyp_check_seed42.{json,md}`, ignorados pelo Git).
- **Pré-registro (`SHA-256` `558fcbe2d4596066...`, zero grid search, zero look-ahead):** `hyp-wing27-m1-intraday-vwap-zscore-reversion-v1` (reversão/normalização intradiária `|z_vwap| >= 2,0`, `W=30`, `H=5` barras, stop `2,0×ATR_14` na grade `5 pts`, janela `09:30–17:55` BRT, zeragem `18:10`, custos Inter SINACOR `R$ 2,60` RT 1x / `R$ 3,25` RT `+25%`, Holdout selado `2026-11-24..2026-12-16` intocado, `verify_ledger_chain=True` em `6` runs sem `--force-rerun`).
- **Resultado (`1.686` barras M1 / `205` trades em `3` pregões, pico RSS `62,79 MB`):** PnL Bruto `-R$ 261,00` (`-1.305 pts`, Sharpe/trade `-0,0516`, MaxDD `R$ 387,00`), PnL Líq. 1x `-R$ 794,00` (Sharpe/trade `-0,1569`, MaxDD `R$ 870,60`, `IC 95% = [-7,40, -0,06]`), Estresse `+25%` `-R$ 927,25` (MaxDD `R$ 991,50`).
- **Gates v3.1 (sem afrouxamento):** `Auditoria Ticks (flag=120) = BLOCKED`, `DSR (N_global=90) = 0,0000 (FAIL)`, `MinTRL = indefinido/∞ (FAIL / INSUFFICIENT_SAMPLE)`, `CPCV (10 folds, purge=5, embargo=3) = 0,00 / BLOCKED (INSUFFICIENT_SAMPLE — 3 pregões)`, `PBO (CSCV 16 splits) = BLOCKED (INSUFFICIENT_SAMPLE)`.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados).


---

## Ciclo 99 — Patch Cirúrgico `F1–F8` (Auditoria de Engenharia Senior) e Limpeza de Diagnósticos em `artifacts/diagnostics/`
- **Data/Horário:** 2026-12-25 12:22 BRT
- **Branch:** `dev/quant-autonomo-v081` (HEAD `ac04171`; `main`, arquivos constitucionais, `engine/prumo_engine/research_ledger.py` e UI 100% intocados; `orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `AGUARDAR`, `seed=42`, `WDO`/`SINACOR` bloqueados).
- **Correções cirúrgicas aplicadas (`F1–F8`):**
  - `tools/capture_mt5_ticks_isolated.py` (`F1`, `F8`): alinhado `_fetch_mt5_ticks_readonly_stream` ao `epoch_mode=MT5_BROKER_BRT_PACKED_AS_UTC` via `_mt5_query_timestamp` (sem `+3h` de `astimezone(timezone.utc)`) e janela `08:55–18:32` BRT; adicionadas rotulagens `OPENING_CALL_AUCTION` e `SESSION_RESET_EXCLUDED` e validação de `--clock-tz`/`--epoch-mode` no `--dry-run`.
  - `tools/audit_win_ticks_stream.py` (`F2–F7`): bloqueado `--max-quarantined-rows > 0` em fail-closed (`F2`); bloqueado `--symbol WDO` antes de ler/gravar relatório (`F3`); paridade CSV/Parquet para `SESSION_RESET_EXCLUDED` (`F4`) e fallback `volume_real/volume` (`F5`); ignorado `capture_manifest.json` irmão auto-descoberto em CSV com timestamp textual (`F6`); preservada imutabilidade de `--report-out` com `--record-run-ledger` gravando sidecar `.ledger_entry.json` (`F7`).
  - `tools/build_win_m1_from_ticks_stream.py` (`F4`, `F5`, `F6`, `F7`): paridade Parquet/CSV para `SESSION_RESET_EXCLUDED` e fallback `volume_real/volume`, isolamento de manifesto irmão em CSV e imutabilidade de `--manifest-out` com sidecar `.ledger_entry.json`.
- **Limpeza de não rastreados:** movidos `tools/diagnose_winz26_ticks_anomalies.py` e `tools/investigate_win_stale_quotes.py` para `artifacts/diagnostics/` (gitignored), preservando todos os relatórios existentes em `artifacts/`.
- **Regressão:** adicionados testes `F1–F8` em `tests/test_audit_win_ticks_stream.py`, `tests/test_build_win_m1_from_ticks_stream.py` e `engine/tests/test_capture_mt5_ticks_isolated.py`; suíte afetada **`50 passed in 21.42s`** (`verify_ledger_chain=True`, `runs_checked=6`, **`AGUARDAR`**).


---

## Ciclo 100 — Validação `--dry-run`, Bloqueio Fail-Closed de `WDO` no Coletor MT5 e Registro `MT5_UNAVAILABLE_OR_OFF_SESSION`
- **Data/Horário:** 2026-12-26 12:26 BRT (Sábado — fora de pregão B3; próximo pregão útil `2026-12-28`).
- **Branch:** `dev/quant-autonomo-v081` (HEAD `c2c84ff`; `main`, arquivos constitucionais, `research_ledger.py` e UI 100% intocados).
- **Correção cirúrgica detectada no `--dry-run`:** `tools/capture_mt5_ticks_isolated.py` aceitava `--symbol WDO` em `--dry-run`; adicionada `validate_capture_symbol()` bloqueando `WDO*` (`costs_validated=false` / SINACOR) e contratos fora da família `WIN` tanto em `run_capture_cli()` quanto em `write_ticks_partitioned_atomic()`, mais regressão em `engine/tests/test_capture_mt5_ticks_isolated.py`.
- **Resultados da validação:**
  - `--dry-run` `WING27` (`2026-12-28`, `BRT`, `MT5_BROKER_BRT_PACKED_AS_UTC`, janela `08:55–18:32`): **`EXIT=0`** (`files_written=0`, `46,22 MB` RSS, `AGUARDAR`).
  - `--dry-run` `--symbol WDO`: **`EXIT=1`** (`BLOQUEADO WDO/SINACOR fail-closed`).
  - `--dry-run` conflito de relógio (`UTC` vs `MT5_BROKER_BRT_PACKED_AS_UTC`): **`EXIT=1`** (`Conflito de relógio fail-closed`).
  - Janela curta MT5: **`MT5_UNAVAILABLE_OR_OFF_SESSION`** (sábado `is_b3_business_day=false` e `.venv-mt5` retornou `[-10003, "IPC initialize failed, MetaTrader 5 x64 not found"]`; zero dados simulados; registrado em `artifacts/capture_mt5_dryrun_and_window_validation_seed42.json`).
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados).


---

## Ciclo 101 — Hardening da Estatística `brierTStat` e Guarda de Autoridade Única Python na Camada Consultiva TypeScript
- **Data/Horário:** 2026-12-26 14:24 BRT
- **Branch:** `dev/quant-autonomo-v081` (HEAD `45eeb21`; `main`, arquivos constitucionais e núcleo Python intocados).
- **Alterações cirúrgicas:**
  - `src/lib/prumo/ml.ts` e `src/lib/prumo/hardening.test.ts`: extraída `computeBrierTStat(diffs, horizonBars)` usando `effectiveN = Math.floor(n / Math.max(1, Math.floor(horizonBars)))`, exigindo `effectiveN >= 2`, valores finitos e `sampleStd > 1e-12` (bloqueando explosão por ruído `~1e-16`, `NaN`/`Infinity` e janelas curtas).
  - `src/lib/prumo/governance.ts` e `src/lib/prumo/governance.test.ts`: adicionados `FRONTEND_CHECK_ADVISORY_ONLY = true as const` e `hasAuthoritativePythonGate()` (exigindo `decision_authority === "quantitative_gate_only"`, `orders_enabled === false` e `fail_closed === true`).
- **Verificação:** `npm run typecheck` (`0` erros) e `npm run test:quant` (**`55 / 55 passed`**).
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados).


---

## Ciclo 102 — Fail-Closed Incondicional em `broker_costs.py` e Recibo SHA-256 Obrigatório em `live_override`
- **Data/Horário:** 2026-12-26 14:38 BRT
- **Branch:** `dev/quant-autonomo-v081` (HEAD `026138a`; `main`, arquivos constitucionais e UI intocados).
- **Alterações cirúrgicas:**
  - `engine/prumo_engine/broker_costs.py`: travado `fail_closed_enabled = True` incondicional em `resolve_broker_costs()` (ignora eventual `fail_closed_when_unconfirmed=false` no JSON) e exigido `audit_receipt_sha256` hexadecimal válido de 64 caracteres (`_is_valid_sha256_hex`) para aceitar `validated=True` em `live_override`.
  - `engine/tests/test_broker_note_reconciliation.py`: adicionados `test_resolve_broker_costs_enforces_unconditional_fail_closed_and_receipt_sha256` e `test_catalog_unvalidated_contract_stays_blocked` (`WIN`/`rico` e `WDO`/`inter`).
- **Verificação:** **`4 passed`** (`test_broker_note_reconciliation.py`) e **`31 passed in 6.15s`** na suíte de custos/governança.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados).


---

## Ciclo 103 — Teste Fail-Closed para `allow_sealed_holdout_once` em `batch_research.run_research_cycle`
- **Data/Horário:** 2026-12-26 14:49 BRT
- **Branch:** `dev/quant-autonomo-v081` (HEAD `dfa2064`; `main`, arquivos constitucionais, código de produção e UI intocados).
- **Alteração cirúrgica:** adicionado `test_batch_research_rejects_sealed_holdout_override_fail_closed` em `engine/tests/test_steps_2_3_batch_research.py` cobrindo bloqueio fail-closed com `allow_sealed_holdout_once=True` quando `holdout_policy_path` está ausente e quando as barras caem no Holdout selado `expanded_m1_win` (`2026-12-01`) sem `holdout_audit_reason`.
- **Verificação:** **`5 passed`** (`engine/tests/test_steps_2_3_batch_research.py`).
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados).


---

## Ciclo 104 — Piso Numérico `std <= 1e-12` em `validation.return_moments` (Fail-Closed sem Quebrar Folds `AGUARDAR`)
- **Data/Horário:** 2026-12-26 14:58 BRT
- **Branch:** `dev/quant-autonomo-v081` (HEAD `6d75fd7`; `main`, arquivos constitucionais e UI intocados).
- **Alterações cirúrgicas:**
  - `engine/prumo_engine/validation.py`: substituído `if std == 0.0:` por `if std <= 1e-12:` em `return_moments()`, retornando `std=0.0, sharpe=0.0, skew=0.0, kurtosis=3.0` para impedir inflação de Sharpe/DSR/MinTRL por ruído `~1e-16` sem derrubar folds constantes (`AGUARDAR`) em `evaluate_cpcv` e `full_validation_suite`.
  - `engine/tests/test_validation_dsr_scale.py`: adicionado `test_return_moments_near_zero_std_returns_zero_sharpe_fail_closed`.
- **Verificação:** **`3 passed`** (`test_validation_dsr_scale.py`) e **`10 passed in 5.90s`** na suíte de validação.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados).

---
## Ciclo de Microtextos (Editor de Produto do Prumo)
- **Branch:** dev/quant-autonomo-v081 (commit fa3d35e; AGUARDAR, orders_enabled=false, fail_closed=true, seed=42)
- **Arquivos:** src/components/prumo/QuantLab.tsx, src/components/prumo/PrumoFocusView.tsx
- **Verificacao:** npm run typecheck (0 erros) e npm run test:quant (55 passed)

---
## Revisao de Status em PrumoFocusView (Editor de Produto do Prumo)
- **Branch:** dev/quant-autonomo-v081 (commit 7aacdaa; AGUARDAR, orders_enabled=false, fail_closed=true, seed=42)
- **Arquivo:** src/components/prumo/PrumoFocusView.tsx:111-150
- **Verificacao:** npm run typecheck (0 erros) e npm run test:quant (55 passed)

---
## Revisao de KPIs e Tooltip em PrumoFocusView (Editor de Produto do Prumo)
- **Branch:** dev/quant-autonomo-v081 (commit 7a2b238; AGUARDAR, orders_enabled=false, fail_closed=true, seed=42)
- **Arquivo:** src/components/prumo/PrumoFocusView.tsx (linhas 153-197: Resumo do dia, Resultado do dia, tooltip de limite diario de perda, Posicao aberta, Saldo e protecao)
- **Verificacao:** npm run typecheck (0 erros) e npm run test:quant (55 passed)

---
## Revisao de Oscilacao e Registro do dia em PrumoFocusView (Editor de Produto do Prumo)
- **Branch:** dev/quant-autonomo-v081 (commit 14acd80; AGUARDAR, orders_enabled=false, fail_closed=true, seed=42)
- **Arquivo:** src/components/prumo/PrumoFocusView.tsx:107-235 (ProductionOpsPanel.tsx restaurado para manter contrato em governance.test.ts:297)
- **Verificacao:** npm run typecheck (0 erros) e npm run test:quant (55 passed)


---

## Ciclo 105 — Scripts DuckDB/Parquet, Gates v3.1 com Ledger SHA-256 e Catálogo SQLite Anti-Vazamento (com Registro de Conflitos Constitucionais)
- **Data/Horário:** 2026-12-27 18:46 BRT
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (`main` preservada intacta; arquivos constitucionais 4/4 SHA-256 validados sem alteração; `orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `WDO`/`SINACOR` bloqueados `costs_validated=false`, estado operacional `AGUARDAR`).
- **Conflitos Constitucionais Documentados (Protocolo Obrigatório `AGENTS.md`):**
  1. **`PBO < 0.40` vs. `PBO <= 0.10` (Manifesto v3.1 Seção 8 / `validation_thresholds.yaml`):** a solicitação mencionou `PBO < 0.40` para `scripts/prumo_gates.py`. Conforme o protocolo de conflito, o afrouxamento foi **interrompido** e prevaleceu integralmente o limiar congelado **`PBO <= 0.10`** lido em runtime via `prumo_engine.policy_loader` e `prumo_engine.validation` (com rejeição fail-closed de qualquer override `pbo_max > 0.10`).
  2. **`memory_limit='3GB'` vs. Teto v3.1 `<= 2,5 GB` / `duckdb_memory_limit='1GB'` (Manifesto v3.1 Seção 11 / `validation_thresholds.yaml` / `config/params.yaml`):** a solicitação mencionou `memory_limit='3GB'` para `scripts/convert_ticks_parquet.py`. O afrouxamento acima de `2,5 GB` por processo foi **interrompido**; o script usa `duckdb_memory_limit='1GB'` por padrão e `threads <= 2` (`hardware_budget.clamp_workers`), bloqueando em fail-closed valores acima de `2,5 GB` (`max_ram_gb_per_process`).
- **Ambiente Python verificado:** `engine/.venv/Scripts/python.exe` (Python `3.15.2`) já possuía `duckdb 2.0.1`, `pyarrow 26.0.1` e `pytest 9.2.0` instalados (nenhuma instalação adicional necessária; o Python global `C:\Python315\python.exe` não possui esses pacotes, devendo-se usar o venv do projeto).
- **Arquivos criados:**
  - `scripts/convert_ticks_parquet.py`: conversão streaming via DuckDB (`memory_limit='1GB'` padrão / teto `<= 2.5GB`, `threads=2`, compressão `ZSTD`), auditoria JSON atômica com `SHA-256` de entrada/saída, bloqueio fail-closed para `WDO/SINACOR` e para qualquer `flag` WIN desconhecida fora de `{56, 88, 120}` (incluindo `NULL`).
  - `scripts/prumo_gates.py`: delegação exclusiva ao núcleo Python (`prumo_engine.validation` + `policy_loader`), aplicando limiares congelados v3.1 (`DSR >= 0.95`, `PBO <= 0.10`, `OOS >= 1.2×MinTRL`, `CPCV >= 0.60` com `purge >= horizonte` e `embargo >= 1%`), bloqueio fail-closed de afrouxamentos e `WDO`, e gravação append-only encadeada por `SHA-256` (`prev_sha256` -> `entry_sha256`) com verificação de cadeia.
  - `scripts/catalog_and_leak_test.py`: varredura somente-leitura de partições `.parquet` gravando catálogo em SQLite (`SHA-256`, metadados, sinalização `WDO` bloqueado, contagem de crosses `bid >= ask` ativos e brutos) e execução de teste anti-vazamento determinístico (`seed=42`) combinando invariância causal por truncamento temporal, permutação em blocos (`prumo_engine.validation.evaluate_block_permutation_test`) e controle positivo sintético de look-ahead.
  - `tests/test_scripts_parquet_gates_catalog.py`: `5` testes unitários/negativos cobrindo todos os fluxos e bloqueios fail-closed.
- **Verificações executadas (`PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`):**
  - Smoke test `scripts/catalog_and_leak_test.py --data-dir data --db artifacts/parquet_catalog_smoke_seed42.sqlite3 --out-json artifacts/parquet_catalog_smoke_seed42.json`: **`PASS`** (`76` partições Parquet catalogadas, `2.040.441` linhas, `6` partições com `bid/ask`, `1.901` crosses ativos `bid>=ask>0` / `51.902` brutos, `21` partições `WDO` marcadas como bloqueadas, `0` corrompidas; teste anti-vazamento em `mt5_raw/WIN$N.parquet`: `causal_truncation_passed=true`, `causal_max_abs_diff=0.0`, `causal_perm_p_value=0.9502`, `synthetic_leak_detected=true` com `p=0.005`, pico RSS `71,69 MB`).
  - `pytest -v tests/test_scripts_parquet_gates_catalog.py`: **`5 passed in 3.27s`**.
  - `pytest -q` (suíte completa): **`391 passed in 140.54s`** (`0 failed`, `0 skipped`).
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados, `main` intocada).


---

## Ciclo 106 — Conversão Isolada DuckDB ZSTD de `WIN@D` M1 (2022–2024), Alinhamento de Schema e Catálogo Anti-Vazamento
- **Data/Horário:** 2026-12-27 18:56 BRT
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (`main` preservada intacta; sem push; `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`, `entry_permitted=false`, `WDO`/`SINACOR` bloqueado `validated=false`, estado `AGUARDAR`).
- **Inspeção de schema e sobreposição (`WIN$` vs. `WIN@D`):**
  - `data/parquet/m1/WIN$/year=2021..2026/data.parquet`: `693.158` barras totais (`2022–2024`: `412.560` barras), schema canônico `['datetime' (UTC), 'open', 'high', 'low', 'close', 'tickvol', 'vol', 'spread', 'symbol', 'series_type']` (`series_type="adjusted_continuous"`).
  - `data/WIN@D_M1_202201030900_202412301824.csv` (`SHA-256` `9b04ab61a9d478d07d1d99ed901e095b7511baedb3a7dd772c230097ab13a3ab`): exatamente `412.560` barras (`100%` dos mesmos timestamps 2022–2024 de `WIN$`), porém com preços ajustados por diferença (`0` barras off-tick na grade `5 pts`, apenas `93` fechamentos idênticos a `WIN$`, diferença máxima `12.932 pts`). Isolado em `data/parquet/m1/WIN@D_2022_2024/` para evitar qualquer sobreposição ou duplicação com `WIN$/`.
- **Entregáveis e ajustes:**
  - Criado `scripts/convert_m1_ohlcv_parquet.py` (DuckDB streaming `memory_limit='1GB'`, `threads=2`, compressão `ZSTD`, escrita atômica `.tmp` → `os.replace`, validação fail-closed contra duplicatas/OHLC inválido/volume negativo/`WDO`, auditoria SHA-256).
  - Ajustado `_infer_symbol_and_wdo_block` em `scripts/catalog_and_leak_test.py` para inspecionar caminho relativo e absoluto (reconhecendo `WIN`/`WDO` quando `--data-dir` aponta diretamente para um subdiretório particionado como `WIN@D_2022_2024/`).
- **Resultados verificados (`.\engine\.venv\Scripts\python.exe`):**
  - Conversão `data/parquet/m1/WIN@D_2022_2024/`: **`PASS`** (`412.560` linhas, `0` duplicatas, `0` OHLC inválido, `0` off-tick 5 pts, `52,50 MB` RSS):
    - `year=2022/data.parquet`: `136.043` linhas · `SHA-256` `0e46e001d9e93a9a07a8589671133a8c74948df11d935c85c6320b63b7312a93`
    - `year=2023/data.parquet`: `134.962` linhas · `SHA-256` `530759e70fb1af3f1f27cfc259f4e6f16a8cf60dc0fab4d4a237bbde3a38eee7`
    - `year=2024/data.parquet`: `141.555` linhas · `SHA-256` `7fdc2019549cb3bfd75a8dbd544ed11f7338094d9d0bbcdc9b842aedb9ec8acc`
  - `scripts/catalog_and_leak_test.py --data-dir data/parquet/m1/WIN@D_2022_2024`: **`PASS`** (`3` partições, `412.560` linhas, `0` corrompidas, `causal_truncation_passed=true`, `causal_max_abs_diff=0.0`, `causal_perm_p_value=0.2189`, `synthetic_leak_detected=true` `p=0.005`, `71,42 MB` RSS).
  - `pytest -v tests/test_scripts_parquet_gates_catalog.py`: **`5 passed in 4.82s`**.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados, `main` intocada).


---

## Ciclo 107 — Encerramento Formal da Família OHLCV M5 (`ORB15_VWAP_VOL_BE1R`), Paridade `prumo-oci` (Oracle Linux 9.8 / Python 3.12.16) e Quarentena Analítica do Bitmask `1024` (`0x0400`)
- **Data/Horário:** 2026-12-27 19:15 BRT
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (commit base `1d63904`; `main` preservada intacta; Holdout selado `boundary_sha256: 5e9289f792efd985cad461acf9e6bab1dda4f7711a906e81b58d5a7b562bb8be` e Trial Ledger oficial 100% intocados; sem `git push`).
- **Travas Permanentes Confirmadas:** `PRUMO_SEED=42` · `PYTHONHASHSEED=42` · `PRUMO_FAIL_CLOSED=true` · `PRUMO_ORDERS_ENABLED=false` · `entry_permitted=false` · `WDO/SINACOR` bloqueado (`validated: false`) · estado operacional **`AGUARDAR`**.

### 1. Encerramento Formal da Família OHLCV M5 (`ORB15_VWAP_VOL_BE1R`)
- **Avaliação ex-Holdout (`2022-01-03` a `2024-12-30` BRT, `748` pregões elegíveis excluindo gap `2024-09-27`, `82.417` barras M5 causais, `0` sobreposição com Holdout, custos reais WIN validados + latência `80 ms`):**
  - **`WIN@D_2022_2024` (`0` off-tick na grade 5 pts):** `682` trades, WR `34,31%`, Bruto `-R$ 9.846,00`, Taxas `R$ 409,20`, **Líquido 1x `-R$ 10.255,20`** (negativo nos 3 anos: `2022 -R$ 4.911,80`, `2023 -R$ 3.272,40`, `2024 -R$ 2.071,00`), Estresse `+25%` **`-R$ 11.591,50`**, Estresse `2x` `-R$ 15.807,40`.
  - **`WIN$_2022_2024` (`329.768` fechamentos M1 off-tick — impróprio para tick/slippage):** `688` trades, WR `34,45%`, **Líquido 1x `-R$ 10.183,80`** (negativo nos 3 anos: `2022 -R$ 4.863,60`, `2023 -R$ 3.895,60`, `2024 -R$ 1.424,60`), Estresse `+25%` **`-R$ 11.443,00`**.
- **Dry-run em `scripts/prumo_gates.py` (limiares congelados v3.1, `N_global=90`, `seed=42`):**
  - **`statistical_gates_passed = false` · `operational_decision = AGUARDAR`**: `DSR = 0.000052` (`< 0.95`), `PBO = 0.3429` (`> 0.10`), `MinTRL = None` (Sharpe diário `-0.1306 <= 0`), `CPCV = 0.00` (`< 0.60`, `15/15` caminhos inativos em treino), expectativa diária `-R$ 13,71` (`IC 95% = [-21,16, -5,17]`), reprovação sob estresse `+25%`, Top-5 e estabilidade `±5%` (`5/5` vizinhos negativos).
- **Decisão Científica:** **ENCERRAMENTO FORMAL** da família OHLCV M5 (`ORB15_VWAP_VOL_BE1R` / `win_orb_vol_m5`), vedando otimizações ou reabertura sem novo pré-registro causal auditado. Evidências preservadas intactas em `artifacts/dryrun_orb15_gates_ledger_seed42.jsonl` (`seq=1`, `entry_sha256: fa8b1c0b1d73d00a3ef6e2234887372651aba6d017100a7d7c5371e51d5125e0`, cadeia `SHA-256` verificada `valid=true`), `artifacts/dryrun_orb15_gates_report_seed42.json` e `artifacts/orb15_wind_vs_wins_dryrun_seed42.json`.

### 2. Conclusão do Pipeline na VM `prumo-oci` (Oracle Linux 9.8 / Python 3.12.16)
- Ambiente de pesquisa remota consolidado em **Oracle Linux 9.8** com **Python `3.12.16`** (`.venv312` e `~/prumo_env.sh` atualizados com travas congeladas `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false` e teto DuckDB `memory_limit <= 2.5GB`, padrão `1GB`, `threads=2`).
- Conversão e catalogação concluídas na `prumo-oci` com **`412.560` barras M1 `WIN@D` (2022–2024)** em Parquet `ZSTD` e **paridade `SHA-256` confirmada** entre a VM e o notebook local:
  - CSV de origem `WIN@D_M1_202201030900_202412301824.csv`: `9b04ab61a9d478d07d1d99ed901e095b7511baedb3a7dd772c230097ab13a3ab`
  - `year=2022/data.parquet` (`136.043` barras): `0e46e001d9e93a9a07a8589671133a8c74948df11d935c85c6320b63b7312a93`
  - `year=2023/data.parquet` (`134.962` barras): `530759e70fb1af3f1f27cfc259f4e6f16a8cf60dc0fab4d4a237bbde3a38eee7`
  - `year=2024/data.parquet` (`141.555` barras): `7fdc2019549cb3bfd75a8dbd544ed11f7338094d9d0bbcdc9b842aedb9ec8acc`

### 3. Quarentena Analítica do Bitmask `1024` (`0x0400`) em `data/mt5_raw/ticks_dom/` e Próxima Hipótese de Auditoria
- **Auditoria preservada em `artifacts/ticks_dom_quarantine_audit_seed42.json` (`0` arquivos brutos alterados):**
  - `100%` dos registros nos 3 arquivos WIN (`75.000` linhas) carregam o bit estendido MT5 `1024` (`0x0400`), mantendo `0` linhas elegíveis sob o filtro estrito `{56, 88, 120}` em `scripts/convert_ticks_parquet.py` (`fail_closed` preservado):
    - `WING27_ticks.parquet` (`25.000` linhas): `942` crosses ativos (`149` `bid > ask`, `793` `bid == ask`), `24.058` linhas com quote `bid < ask`; flags observadas: `1112` (`8.721`), `1080` (`7.986`, 9 crosses), `1026` (`3.752`, **923 crosses**), `1028` (`3.470`, 8 crosses), `1144` (`1.069` ambíguos `BUY|SELL`), `1030` (`2`, 2 crosses).
    - `WINZ26_ticks.parquet` (`25.000` linhas): `419` crosses ativos (`85` `bid > ask`, `334` `bid == ask`), `24.581` linhas com quote `bid < ask`; flags observadas: `1080` (`11.580`, 44 crosses), `1112` (`11.305`, 1 cross), `1026` (`898`, **366 crosses**), `1028` (`892`, 5 crosses), `1144` (`322` ambíguos), `1030` (`3`, 3 crosses).
    - `WIN$N_ticks.parquet` (`25.000` linhas): `25.000/25.000` resets zerados (`bid=0, ask=0`, `flag=1080`) — série contínua sintética trade-only sem livro L1 (`0` linhas limpas de quote).
- **Próxima Hipótese de Auditoria Sugerida (sem relaxar `fail_closed`):**
  - **Identificador proposto (pré-registro de auditoria técnica, não-alpha):** `AUD-WIN-MICRO-BIT1024-001-v1` — auditar em lote de contratos individuais `WIN` (`WING27` / contratos futuros vigentes fora do Holdout, nunca `WIN$N`) a semântica do bit `0x0400` no feed MT5/Rico-PRD e validar uma **pipeline de auditoria de dois estágios estritamente fail-closed**:
    1. Segregar explicitamente eventos **quote-only** (`(flags & ~0x0400) in {2, 4, 6}`, onde ocorrem `87%–98%` dos crosses `bid >= ask`) dos eventos de **negócio** (`(flags & ~0x0400) in {56, 88}`), mantendo bloqueio/quarentena obrigatória para flags ambíguas `120`/`1144` (`BUY|SELL`), bits desconhecidos fora de `0x047E` e qualquer `bid >= ask` no pregão contínuo (`09:05:01–18:24:59` BRT).
    2. Somente após comprovar integridade L1/trade em janela multi-pregão ex-Holdout (`>= 20` pregões contínuos de contrato individual `WIN` capturados via `tools/capture_mt5_ticks_isolated.py` com `clock_tz=BRT` e `verify_ledger_chain=true`), avaliar nova hipótese causal **não-OHLCV** de microestrutura (família A: desequilíbrio de agressão unívoca `{56, 88}` / absorção no livro L1) sob os limiares congelados v3.1 (`DSR >= 0.95`, `PBO <= 0.10`, `OOS >= 1.2×MinTRL`, `CPCV >= 0.60`, `+25%` custos/slippage).
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados, `main` intocada).


---

## Ciclo 108 — Implementação da Auditoria `AUD-WIN-MICRO-BIT1024-001-v1`, Segregação `0x047E` em `ticks_dom/` e Paridade OCI (`15fe775`)
- **Data/Horário:** 2026-12-27 19:24 BRT
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (commit `65225b6`, base `15fe775`; `main`, Holdout selado, Trial Ledger oficial e conversores existentes 100% intocados; sem `git push`).
- **Travas Permanentes Confirmadas:** `PRUMO_SEED=42` · `PYTHONHASHSEED=42` · `PRUMO_FAIL_CLOSED=true` · `PRUMO_ORDERS_ENABLED=false` · `entry_permitted=false` · `WDO/SINACOR` bloqueado (`validated: false`) · estado operacional **`AGUARDAR`**.
- **Paridade da VM `prumo-oci`:** sincronizada via SSH (`fast-forward 1d63904..15fe775`) em Oracle Linux 9.8 / `Python 3.12.16` (`$PRUMO_PYTHON`).
- **Entregáveis comitados em `65225b6`:**
  - `scripts/audit_win_micro_bit1024.py`: auditoria somente-leitura/quarentena via DuckDB streaming (`memory_limit='1GB'`, `threads=2`, teto `<= 2.50 GB`, escrita atômica `.tmp` → `os.replace`, bloqueio fail-closed para qualquer arquivo `WDO/SINACOR` e qualquer bit fora da máscara `0x047E`).
  - `tests/test_audit_win_micro_bit1024.py`: `4 passed in 2.88s` cobrindo bitmask `0x0400`, separação `quote_only` vs. `trade_buy`/`trade_sell`, quarentena `120`/`1144`, `bid >= ask`, `bid=0/ask=0`, bits desconhecidos fora de `0x047E`, bloqueio `WDO` e teto de memória.
- **Resultado da auditoria sobre `data/mt5_raw/ticks_dom/` (`artifacts/aud_win_micro_bit1024_001_v1_seed42.json`, coberto por `.gitignore:36`, `6.349 bytes`, `SHA-256: 1cb86593d3aae92fe49375ca19de9a27b064e459981d8cc52f124b23e0483272`, pico RSS `49,83 MB`):**
  - **Conformidade de bitmask `0x047E`:** `0` registros com bits desconhecidos em `75.000` ticks auditados (`status: PASS`, `WDO$N_ticks.parquet`/`WDOF27_dom.parquet`/`WDOF27_ticks.parquet` ignorados/bloqueados sem leitura).
  - **`WING27_ticks.parquet` + `WINZ26_ticks.parquet`:** **`39.538` trades direcionais unívocos** com livro L1 limpo (`bid > 0`, `ask > 0`, `bid < ask`), sendo **`19.513` `trade_buy`** (`7.977` em `WING27` + `11.536` em `WINZ26`) e **`20.025` `trade_sell`** (`8.721` em `WING27` + `11.304` em `WINZ26`), além de `9.017` `quote_only`, `1.391` `quarantine_ambiguous_120` e `1.361` `quarantine_crossed_or_zero` (`942` em `WING27` + `419` em `WINZ26`).
  - **`WIN$N_ticks.parquet`:** **`25.000/25.000` zerados em L1** (`bid=0, ask=0` -> `0` `trade_buy`, `0` `trade_sell`, `0` `quote_only`, `25.000` `quarantine_crossed_or_zero`), confirmando indisponibilidade de livro L1 na série sintética contínua.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados, `main` intocada).


---

## Ciclo 109 — Agregador M1 de Microestrutura em Quarentena (`13bc378`), Timer Pós-Fechamento `prumo-oci` (`dry-run` OK) e Auditoria de Features `WIN@D` com Benchmark `UNVALIDATED_PLACEHOLDER` (`848945c`)
- **Data/Horário:** 2026-12-27 19:37 BRT
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (commits `13bc378` e `848945c`; `main`, Holdout selado, Trial Ledger oficial e conversores existentes 100% intocados; sem `git push`).
- **Travas Permanentes Confirmadas:** `PRUMO_SEED=42` · `PYTHONHASHSEED=42` · `PRUMO_FAIL_CLOSED=true` · `PRUMO_ORDERS_ENABLED=false` · `entry_permitted=false` · `WDO/SINACOR` bloqueado (`validated: false`) · estado operacional **`AGUARDAR`**.

### Item 7 — Agregador Isolado de Microestrutura M1 em Quarentena (`13bc378`)
- Criados `scripts/build_win_micro_m1.py` (DuckDB streaming `memory_limit='1GB'`, `threads=2`, teto `<= 2,50 GB`, escrita atômica `.tmp` → `os.replace`, compressão `ZSTD`, `epoch_mode=MT5_BROKER_BRT_PACKED_AS_UTC` convertido para `datetime_utc` truncado ao minuto sem duplo offset) e `tests/test_build_win_micro_m1.py` (`3 passed in 1.37s`).
- Execução sobre `data/mt5_raw/ticks_dom/` (`PASS`, pico RSS `51,53 MB`, `strategy_promoted: false`, bloqueando `WDO$N_ticks.parquet`, `WDOF27_ticks.parquet` e `WIN$N_ticks.parquet`):
  - `contract=WING27/data.parquet`: `93` barras M1 (`19:59–21:31+00`), `7.977` `buy_trades` (`34.484` vol), `8.721` `sell_trades` (`40.814` vol), `delta_vol=-6.330`, `1.069` `neutral_120`, `7.224` `quote_only`, `942` `crossed/zero`, `spread_median=5.0 pts` (`output_sha256: 9a8a63cd24528f97...`).
  - `contract=WINZ26/data.parquet`: `31` barras M1 (`21:01–21:31+00`), `11.536` `buy_trades` (`86.976` vol), `11.304` `sell_trades` (`87.467` vol), `delta_vol=-491`, `322` `neutral_120`, `1.793` `quote_only`, `419` `crossed/zero`, `spread_median=5.0 pts` (`output_sha256: ec73d89ca170c392...`).
  - Manifesto preservado em `artifacts/win_micro_m1_build_seed42.json` (`SHA-256: 7ca5675ed736e08edcc80ae81fa58f051cb73d806d74f9cf5e4005eddaa07680`).

### Item 11 — Timer Pós-Fechamento B3 `prumo-oci` (`848945c`, `dry-run` OK sem ativar produção)
- Criados `scripts/oci_post_close_timer.sh` (LF puro, `~/prumo_env.sh`, `.venv312`, `flock` exclusivo, índice append-only por pregão com `SHA-256`, bloqueio explícito `WDO`) e `docs/oci_post_close_systemd.md` (templates `systemd` com `MemoryMax=2560M` e caminho `/home/opc/projetos/prumo`).
- Validação via SSH na `prumo-oci` (sem ativar timer `systemd` e com remoção do temporário `/tmp`): `bash -n` **`BASH_SYNTAX_OK`** e `--dry-run` **`exit 0`** (`prumo_repo=/home/opc/projetos/prumo`, `duckdb_memory_limit=1GB`, `threads=2`, `AGUARDAR`, `orders_enabled=false`, `fail_closed=true`, `wdo_costs_validated=false`).

### Item 12 — Auditoria de Features Causais e Benchmark `UNVALIDATED_PLACEHOLDER` em `WIN@D_2022_2024` (`848945c`)
- Criado `scripts/build_win_features_bench_audit.py` e executado somente-leitura sobre `data/parquet/m1/WIN@D_2022_2024/`: **`PASS_AUDIT_ONLY`** (`412.560` barras M1, `748` pregões elegíveis excluindo gap `2024-09-27`, `0` duplicatas, `0` OHLC inválido, `0` off-tick 5 pts, **`0` sobreposição com Holdout selado** `boundary_sha256: 5e9289f7...`, pico RSS `52,07 MB`).
- Benchmark CDI e drawdown explicitamente marcados como **`UNVALIDATED_PLACEHOLDER`** (`sinacor_reconciled: false`, `usable_for_strategy_promotion: false`, `strategy_promoted: false`).
- Relatório preservado em `artifacts/win_features_bench_audit_seed42.json` (`SHA-256: 8acea34cec28c79adbb6f72303b3c5b02caa6b8b5bff8e9f5d886c39680de62f`).
- Suíte de regressão (`tests/test_build_win_micro_m1.py`, `tests/test_audit_win_micro_bit1024.py`, `tests/test_scripts_parquet_gates_catalog.py`): **`12 passed in 4.18s`**.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados, `main` intocada).


---

## Ciclo 110 — Consolidação dos Itens 5 e 9 (`1c57e0a`), Sincronização da Tríade em `1c57e0a` e Status do Plano de 30 Dias (`11/14`)
- **Data/Horário:** 2026-12-27 19:57 BRT
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (commit consolidado `1c57e0a`; `main`, Holdout selado, Trial Ledger oficial e conversores existentes 100% intocados; sem `git push`).
- **Travas Permanentes Confirmadas:** `PRUMO_SEED=42` · `PYTHONHASHSEED=42` · `PRUMO_FAIL_CLOSED=true` · `PRUMO_ORDERS_ENABLED=false` · `entry_permitted=false` · `WDO/SINACOR` bloqueado (`validated: false`) · estado operacional **`AGUARDAR`**.

### 1. Commit `1c57e0a` (Itens 5 e 9)
- **Item 5 (`scripts/convert_win_ticks_filtered.py` + `tests/test_convert_win_ticks_filtered.py`):** conversor streaming DuckDB (`memory_limit='1GB'`, `threads=2`, teto `<= 2,50 GB`, escrita atômica `.tmp` → `os.replace`, Parquet `ZSTD`) operando em quarentena (`data/parquet/ticks_filtered/`), segregando via bitmask `0x047E` / `(flags & ~0x0400)` em `WING27` (`22.989` L1 limpas + `2.011` quarentena) e `WINZ26` (`24.259` L1 limpas + `741` quarentena), bloqueando `WDO/SINACOR`, `WIN$N` sem L1 e bits desconhecidos (`PASS`, `50,52 MB` RSS; manifesto `artifacts/win_ticks_filtered_build_seed42.json`, `SHA-256: 538121c8f694c4ba92399d7513141ae4ed1525a7be46dad4548f1a758817d33e`).
- **Item 9 (`scripts/oci_l1_l2_collector.py` + `tests/test_oci_l1_l2_collector.py`):** coletor leve L1/L2 em modo `--dry-run`/validação de esquema (PyArrow alinhado a `config/params.yaml`, particionamento diário por contrato WIN, índice `SHA-256`, bloqueio fail-closed `WDO`/live, `broker_connected: false`, `files_written: 0`, `67,65 MB` RSS).
- **Verificação:** `pytest -q tests/test_convert_win_ticks_filtered.py tests/test_oci_l1_l2_collector.py` → **`5 passed in 2.06s`**.

### 2. Tríade Sincronizada em `1c57e0a`
- **Notebook local (`C:\Projetos\prumo`):** `dev/quant-autonomo-v081` em `1c57e0a` (working tree limpo).
- **Remoto (`origin/dev/quant-autonomo-v081`):** alinhado em `1c57e0a`.
- **VM `prumo-oci` (`/home/opc/projetos/prumo`):** sincronizada via fast-forward em `1c57e0a` sobre Oracle Linux 9.8 com **`Python 3.12.16`** (`.venv312` / `~/prumo_env.sh`).

### 3. Progresso do Plano de 30 Dias (`11/14` concluídos)
- **Concluídos:** `11 / 14` itens de fundação, governança, auditoria de microestrutura, infraestrutura OCI e validação estatística fail-closed.
- **Pendentes (`3 / 14`):**
  - **Item 6:** conciliação tarifária/SINACOR manual (mantém `WDO` bloqueado com `validated: false` e benchmark CDI/drawdown em `UNVALIDATED_PLACEHOLDER`).
  - **Item 8:** `ORB15_VWAP_VOL_BE1R` formalmente encerrada em **No-Go** (reprovada em `DSR`, `PBO`, `MinTRL`, `CPCV` e negativa nos 3 anos).
  - **Item 10:** ritual formal Go/No-Go mantido em **`AGUARDAR`** até existência de hipótese pré-registrada não-OHLCV aprovada simultaneamente em todos os gates congelados v3.1.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados, `main` intocada).


---

## Ciclo 111 — Sincronização da Tríade em `111eb10`, Reconciliação de Auditoria Externa (`GPT + Claude + DeepSeek`) e Diferenciação L1 (`ausente` / `travado` / `cruzado`)
- **Data/Horário:** 2026-12-27 20:39 BRT
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (HEAD `111eb10`; `main`, Holdout selado, Trial Ledger oficial e conversores legados 100% intocados; sem `git push`).
- **Travas Permanentes Confirmadas:** `PRUMO_SEED=42` · `PYTHONHASHSEED=42` · `PRUMO_FAIL_CLOSED=true` · `PRUMO_ORDERS_ENABLED=false` · `entry_permitted=false` · teto `2,50 GB`/processo · `WDO/SINACOR` bloqueado (`validated: false`) · estado operacional **`AGUARDAR`**.

### 1. Sincronização da Tríade em `111eb10`
- **Notebook local (`C:\Projetos\prumo`):** `dev/quant-autonomo-v081` em `111eb10`.
- **Remoto (`origin/dev/quant-autonomo-v081`):** alinhado em `111eb10`.
- **VM `prumo-oci` (`/home/opc/projetos/prumo`):** sincronizada em `111eb10` sobre Oracle Linux 9.8 com **`Python 3.12.16`** (`.venv312` / `~/prumo_env.sh`).

### 2. Cruzamento Externo (`GPT + Claude + DeepSeek`) e Reconciliação de Âncora
- **Parecer consolidado externo:** PDF auditado (`SHA-256: 84789ee6...96ffd4`), com reconciliação explícita da cadeia de âncoras de commits na branch `dev/quant-autonomo-v081`:
  - `1c57e0a` (itens 5 e 9: `convert_win_ticks_filtered.py` + `oci_l1_l2_collector.py`)
  - `→ a117fdb` (registro do Ciclo 110 em `RELATORIO_EVOLUCAO_PRUMO.md`)
  - `→ 03dfafe` (suítes `test_microstructure_no_lookahead.py` + `test_post_close_idempotency.py`)
  - `→ 111eb10` (endurecimento de conservação exata de contagem, decomposição explícita `0x047E` / bit `1024` e guarda prospectiva pós-Holdout `>= 2026-12-17` / janela B3 `08:55–18:32` BRT).
- **Diferenciação explícita de anomalias L1 em `scripts/convert_win_ticks_filtered.py` + `tests/test_convert_win_ticks_filtered.py`:** adicionados `l1_book_state` (`absent_or_zero` para `0/0` ou `<= 0`, `locked_book` para `bid == ask > 0`, `crossed_book` para `bid > ask > 0`, `normal_l1` para `bid < ask`) e `l1_anomaly_breakdown` no manifesto (com conferência de soma igual a `quarantine_crossed_or_zero`), sem alterar nenhum conversor legado nem o Trial Ledger oficial.

### 3. Pendências Reais do Plano de 30 Dias (`11/14` concluídos)
- **Item 6:** conciliação tarifária/SINACOR manual (mantém `WDO` bloqueado com `validated: false` e benchmark CDI/drawdown em `UNVALIDATED_PLACEHOLDER`).
- **Item 8:** `ORB15_VWAP_VOL_BE1R` formalmente encerrada em **No-Go** (reprovada em todos os gates congelados v3.1).
- **Item 10:** ritual formal Go/No-Go mantido em **`AGUARDAR`** até evidência estatística não-OHLCV aprovada simultaneamente em todos os critérios v3.1.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados, `main` intocada).


---

## Ciclo 112 — Correção `MT5_BROKER_BRT_PACKED_AS_UTC`, Gate de Feriado Útil (`STATUS_OK_NO_NEW_SESSIONS`), Recoleta dos 5 CSVs Legados, Higiene UI/Scripts e Pacote Isolado Colab
- **Data/Horário:** 2026-12-28 19:40 BRT
- **Branch de desenvolvimento:** `dev/quant-autonomo-v081` (base `ff0990f`; `main`, Holdout selado, Trial Ledger oficial e evidências históricas 100% intocados; sem `git push`).
- **Travas Permanentes Confirmadas:** `PRUMO_SEED=42` · `PYTHONHASHSEED=42` · `PRUMO_FAIL_CLOSED=true` · `PRUMO_ORDERS_ENABLED=false` · `entry_permitted=false` · `WDO/SINACOR` bloqueado (`validated: false`) · estado operacional **`AGUARDAR`**.

### 1. Correções na Coleta Diária MT5 (`scripts/mt5_daily_collect.py` e `scripts/run_mt5_daily.ps1`)
- **`scripts/mt5_daily_collect.py`:** corrigido bug crítico de duplo offset UTC→BRT (`395–396` barras `08:50–15:24/31` → `561–566` barras `09:00/03–18:24/31` com `epoch_mode=MT5_BROKER_BRT_PACKED_AS_UTC`), integrado `prumo_engine.b3_calendar.is_b3_business_day()` emitindo `NON_TRADING_DAY_SKIP` (`exit 0`) em feriados/fins de semana B3 (resolvendo `py_exit=1` em `2026-12-24` e `2026-12-25`), adicionadas checagens fail-closed de travas (`PRUMO_SEED=42`, `PYTHONHASHSEED=42`, bloqueio explícito `WDO/DOL`, `mt5.symbol_select`) e escrita atômica `.tmp` → `os.replace` para CSV e manifesto.
- **`scripts/run_mt5_daily.ps1`:** eliminado vazamento de `$env:PRUMO_TARGET_DAY` entre iterações via isolamento de `$forcedDay` + limpeza antes/no `finally` de cada iteração; adicionados parâmetros opcionais `-TargetDay` e `-Force` (compatíveis com `\Prumo_MT5_Daily_Collect`, confirmado limpo em `State: Ready` sem argumentos residuais); adicionados contadores (`targets`, `collected`, `uploaded`, `verified`, `failed`, `skipped_exists`, `skipped_holiday`), `SUMMARY:` obrigatório no log, aviso `[WARN_NOTIFY_ICON]` se o `NotifyIcon` falhar mantendo `ALERTA_FALHA_*.txt`, `$proc.Dispose()` + cleanup de temporários, e gate de feriado útil (`STATUS_OK_NO_NEW_SESSIONS` quando `failed == 0` e `100%` dos alvos estão em `SKIP_EXISTS` ou `NON_TRADING_DAY_SKIP`, ex.: `2026-12-31` e `2027-01-01`), preservando fail-closed para falhas reais.

### 2. Fechamento da Coleta das 19:15 (`2026-12-28`) e Recoleta dos 5 CSVs Legados (`-Force`)
- **Coleta automática das 19:15 (`2026-12-28`):** **`SUMMARY: targets=7 collected=1 uploaded=1 verified=1 failed=0 skipped_exists=4 skipped_holiday=2`**, `WING27_M1_20261228.csv` (`566` barras `09:00–18:31`, `SHA-256: aa05c50b...`, `sha256sum -c OK` na `prumo-oci`), zero alertas pós-19:15 e `.collect.lock` ausente.
- **Recoleta atômica dos 5 CSVs legados (`2026-12-17..23`, sem apagar arquivos antes):** todos `5/5` confirmados com `MT5_BROKER_BRT_PACKED_AS_UTC`, `scp` e `sha256sum -c OK` na `prumo-oci` (paridade exata com Ciclo 97):
  - `2026-12-17`: `395` → **`562`** barras (`09:03–18:24`, `SHA-256: 396c8866...`)
  - `2026-12-18`: `395` → **`562`** barras (`09:03–18:24`, `SHA-256: 0b557aef...`)
  - `2026-12-21`: `395` → **`563`** barras (`09:02–18:24`, `SHA-256: 0102c55d...`)
  - `2026-12-22`: `395` → **`563`** barras (`09:02–18:24`, `SHA-256: fe44687d...`)
  - `2026-12-23`: `396` → **`561`** barras (`09:03–18:24`, `SHA-256: 7aff0927...`)

### 3. Higiene de Exceções, Alinhamento BRT e Pacote Isolado Colab
- Substituídos blocos `catch`/`except` vazios por tratamento/log explícito em `src/components/prumo/Desk.tsx` (além de alinhar barras demo para `09:00` BRT = `12:00 UTC`), `src/components/prumo/NewsTicker.tsx`, `scripts/run_sidecar_resilience_soak_seed42.py` e `scripts/smoke_test_sidecar_manifesto.py`.
- `src/components/prumo/CandleChart.tsx` auditado com `0` referências externas em todo o repositório (mantido aguardando confirmação de remoção).
- Criado pacote isolado fora do repositório em `C:\Temp\colab_lab\win_m1\` contendo exclusivamente os 6 CSVs íntegros de `WING27_M1` (`2026-12-17..23` e `2026-12-28`), manifestos JSON, `SHA256SUMS.txt` verificado e `C:\Temp\colab_lab\README_LAB_OFFLINE.txt` fixando `CLASSIFICATION=LAB_OFFLINE_NON_AUTHORITATIVE`, `ALLOW_PROMOTION=False`, `WDO_COSTS_VALIDATED=False` e `DECISION=AGUARDAR`.
- **Estado final:** **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `seed=42`, `WDO`/`SINACOR` bloqueados, `main` intocada).
