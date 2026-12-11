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
