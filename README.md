# Prumo — Estação Quantitativa Privada (v0.7.0)

Aplicativo desktop híbrido (**Tauri 2 + React/TypeScript + Motor Python**) para pesquisa, validação estatística rigorosa, monitoramento macro/notícias e simulação controlada (*paper trading* fail-closed) de mini contratos futuros da B3 (**WIN** e **WDO**).

> **Aviso de Segurança:** O envio real de ordens está permanentemente desabilitado (`orders_enabled: false`). Modelos de IA (Gemini / FinBERT-PT-BR) operam exclusivamente como auditores e classificadores de contexto fora do caminho crítico de execução.

---

## Arquitetura do Repositório

```text
prumo-app/
├── config/                    # Parâmetros travados por SHA-256, fontes RSS/GDELT e specs WIN/WDO
├── docs/                      # Relatórios técnicos de arquitetura, auditoria e etapas
├── engine/
│   ├── prumo_engine/          # Motor analítico, execução unificada, risco, CPCV/PBO, macro e servidor loopback
│   └── tests/                 # Suíte completa de testes unitários e de integração (v0.3 -> v0.7.0)
├── scripts/                   # Automação Windows (PowerShell) e Linux/Cloud (cloud-run.sh)
├── src/
│   ├── components/prumo/      # Desk, ProCandleChart (Lightweight Charts v5), NewsTicker, QuantLab, ProductionOpsPanel
│   └── lib/                   # Cliente HTTP autenticado do motor e bibliotecas quantitativas TypeScript
└── src-tauri/                 # Invólucro desktop nativo Tauri 2 e supervisor do sidecar
```

## Módulos Principais (v0.7.0)

- **Execução Unificada & Slippage (`engine/prumo_engine/execution_model.py`):** Mesmo cálculo determinístico de custos por contrato, margem e slippage (`spread_ticks` + volatilidade) para backtest, replay e simulação.
- **Controles de Risco & Ciclo de Vida de Ordem (`controls.py`, `risk_controls.py`, `safety.py`, `order_lifecycle.py`):** Política aprovada no servidor, *kill switch* persistente, *price collars*, *Order-to-Trade Ratio*, reconciliação de posição e *circuit breakers* automáticos.
- **Validação Estatística Pesada (`engine/prumo_engine/validation.py`):** **PSR**, **DSR**, **MinTRL**, **CPCV** (com *purge* e *embargo*) e **PBO via CSCV** implementados sem dependências *alpha*.
- **Diário Imutável de Forward-Test & Reações 5/15/60 min (`engine/prumo_engine/forward_journal.py`):** Registro de decisões antes do desfecho, resolução automática por barras, estudo condicional de continuação/reversão em 5, 15 e 60 minutos e backup atômico SQLite.
- **Macro BCB & Notícias Blindadas (`macro_bcb.py`, `news.py`, `sentiment.py`):** Séries SGS, PTAX e expectativas Focus (janelas automáticas ≤ 10 anos), cálculo de surpresa macro, feeds RSS/GDELT com *allowlist* de redirecionamento e sentimento PT-BR opcional.
- **Runner Contínuo Cloud/Local (`batch_research.py` + `scripts/cloud-run.sh`):** Processamento em lote com *checkpoint* persistente em SQLite e auditoria periódica opcional via Gemini.

---

## Como Executar Localmente (Windows)

1. Instale dependências Node.js e Python (3.11+):
   ```powershell
   .\scripts\install.ps1
   ```
2. Execute toda a suíte de testes (TypeScript + Python `pytest`):
   ```powershell
   npm test
   ```
3. Inicie a aplicação desktop em modo de desenvolvimento:
   ```powershell
   .\scripts\dev.ps1
   ```

## Como Executar Pesquisa Contínua na Nuvem (Linux VM)

```bash
bash scripts/cloud-run.sh ./caminho/WIN_M5.csv WIN 72
```
