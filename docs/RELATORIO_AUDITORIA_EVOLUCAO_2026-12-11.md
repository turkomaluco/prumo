# Relatório de Auditoria Técnica e Evolução — PRUMO QUANT (2026-12-11)

- **Commit base:** `e863f46` (`main`)
- **Travas mantidas intactas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`
- **Integridade de snapshot:** `config/original-parameters.json` / `.sha256` preservados sem alteração.
- **Dados históricos e relatórios de pesquisa (`data/`):** preservados integralmente sem qualquer remoção ou sobrescrita.
- **Backup pré-alterações:** salvo em `C:\Users\msimc\.gemini\antigravity-cli\brain\1dbc4361-adc8-4127-940f-d6f802e4a056\scratch\backup_pre_evolution_20261211\` (11 arquivos originais).
- **Status de estratégias:** **Nenhuma estratégia está aprovada** (`any_approved: false` em `data/ranking_consolidado_seed42.json`); decisão padrão permanece `AGUARDAR` e `orders_enabled=false`.

---

## Modificações Aplicadas (Fase 3 — Evolução de Baixo Risco)

| Arquivo | Correção / Melhoria | Motivação Técnica |
|---|---|---|
| `engine/prumo_engine/server.py` | Adicionadas rotas `GET /api/v1/telemetry/latency`, `GET /api/v1/journal/decisions` e `POST /api/v1/intelligence/news/refresh`; `404` explícito para rotas desconhecidas em `GET`/`POST`; `evaluate_gate` restrito a `/api/v1/decision/evaluate`; aplicação de limite de corpo (`413` com `MAX_BODY=64KB` e `MAX_RESEARCH_BODY=10MB`); inicialização lazy de `PAPER`/SQLite sem I/O em tempo de importação; repasse de `trial_sr_std` em `/api/v1/validation/evaluate`; `market_feed` sincronizado com `feed_status()`. | Corrige falha permanente do `ProductionOpsPanel` (que ficava "offline"), impede gravação espúria de decisões no clique de refresh de notícias, protege contra payloads abusivos e elimina quebra de coleta do `pytest` por I/O no import. |
| `engine/prumo_engine/news.py` | Aplicada guarda pré-redirect v2 (`_ValidatingRedirectHandler` + `_install_redirect_guard` + `_prumo_anchor_url`). | Bloqueia redirecionamentos HTTP para hosts estrangeiros **antes** de estabelecer conexão com o destino (mitigação SSRF/vazamento). |
| `engine/prumo_engine/intelligence_calendar.py` | Aplicada guarda pré-redirect v2 (`_ValidatingRedirectHandler` + `_install_redirect_guard` + `_prumo_anchor_url`), mantendo a verificação exata de `www.bcb.gov.br` como 2ª linha de defesa. | Impede contato com host estrangeiro antes do descarte caso o endpoint do BCB redirecione indevidamente. |
| `engine/prumo_engine/execution_model.py` | Em `run_unified_backtest`, sobrescrever parâmetros financeiros (`tick_size`, `point_value`, `per_contract_fee`, `margin_per_contract`) sem `validated` explícito agora falha fechado (`validated=False`). | Elimina herança silenciosa de `validated=True` quando taxas/margens são alteradas manualmente. |
| `engine/prumo_engine/batch_research.py` | `run_research_cycle` bloqueia `validation["approved"] = False` quando `spec.validated is False` (ex.: WDO) e valida símbolo; `main()` agora limpa também `candidate_returns` no reset de dataset; reporta `overlapping_windows`; corrigidos textos UTF-8 corrompidos (`?`) e movido `if __name__ == "__main__"` para o fim do módulo. | Garante fail-closed em pesquisa contínua (WDO), evita acúmulo cruzado de `candidate_returns` e sinaliza sobreposição de janelas. |
| `engine/prumo_engine/validation.py` | Guarda `len(returns_matrix) >= 3` e verificação de retangularidade em `full_validation_suite`. | Alinha pré-condição com `return_moments` (`n >= 3`) evitando exceção ambígua em matrizes curtas. |
| `engine/prumo_engine/__init__.py` | Sincronizado `__version__ = "0.8.0"`. | Alinha versão do pacote com `pyproject.toml`, `package.json`, `tauri.conf.json` e `server.py`. |
| `scripts/validate_win_csv.py` | Corrigida orientação da matriz `returns_matrix` de `M × T` para **`T × M`** e resolução de `point_value_brl` por símbolo (`WIN=0.20`, `WDO=10.0`). | Corrige erro estatístico crítico que invertia estratégias e períodos temporais no cálculo de PBO (CSCV) e `trial_sr_std` empírico do DSR. |
| `src/routes/index.tsx` | `specValidated` inicia `false` (fail-closed) e é sincronizado com `GET /api/v1/costs/resolve?symbol=WIN` do motor Python. | Mantém Python como única autoridade quantitativa/financeira também na interface principal. |
| `src-tauri/src/lib.rs` | Marcados helpers e imports exclusivos de release com `#[cfg(not(debug_assertions))]`. | Elimina todos os avisos `dead_code`/`unused_imports` no `cargo check` em modo `dev`. |
| `.github/workflows/ci.yml` | Adicionadas variáveis `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false` no job `engine-tests`. | Garante reprodutibilidade determinística e aprovação da suíte Python no GitHub Actions. |
| `engine/tests/test_audit_evolution_hardening.py` | Criados 6 novos testes cobrindo rotas HTTP corrigidas, `404`/`413`, `trial_sr_std`, bloqueio pré-redirect v2, fail-closed em overrides de custo, fail-closed de WDO em `batch_research` e orientação `T × M` de validação. | Previne regressão de todos os achados críticos e importantes da auditoria. |

---

## Verificação Pós-Alterações

| Verificação | Resultado |
|---|---|
| `pytest -v engine/tests` (suíte completa, incluindo HTTP) | **112 / 112 APROVADOS** (20,34 s) |
| `pytest` unitários sem `PRUMO_DATA_DIR` (isolado) | **96 / 96 APROVADOS** (4,19 s, 0 erros de coleta) |
| `python -m compileall -q` (engine, tests, scripts) | **APROVADO** (exit 0) |
| `npm run typecheck` (`tsc --noEmit`) | **APROVADO** (0 erros) |
| `npm run test:quant` | **44 / 44 APROVADOS** |
| `npm run build` (Vite produção) | **APROVADO** (12,07 s) |
| `cargo check --manifest-path src-tauri/Cargo.toml` | **APROVADO** (0 erros, 0 warnings) |

**Total automatizado:** **156 / 156 testes aprovados**, sem push para GitHub.
