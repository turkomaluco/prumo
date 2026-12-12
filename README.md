# Prumo Quant — Motor Determinístico de Pesquisa, Validação e Governança (`v0.8.1` • Manifesto `v3.1`)

Aplicativo desktop híbrido (**Tauri 2 + React/TypeScript somente leitura + Núcleo Quantitativo Soberano em Python**) para pesquisa científica, validação estatística rigorosa, monitoramento de *edge decay* e simulação controlada (*paper trading* fail-closed) para contratos futuros da B3 (**`WIN`** e **`WDO`**).

> **Constituição e Travas Permanentes ([MANIFESTO_PRUMO_QUANT.md](./MANIFESTO_PRUMO_QUANT.md) v3.1):**
> - **Autoridade Quantitativa Única em Python (`engine/prumo_engine/`):** a interface Tauri/React é estritamente consultiva/auditoria e não executa cálculos quantitativos paralelos nem aprova operações.
> - **Travas congeladas:** `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=true`, `ORDERS_ENABLED=false`, `entry_permitted=false` e decisão padrão **`AGUARDAR`**.
> - **Contratos B3:** `WIN` (`R$ 0,20/pt`, tick `5 pts = R$ 1,00`, pregão `09:00–18:25` BRT, vencimento quarta-feira mais próxima do dia 15 nos meses pares, `costs_validated=true`) e `WDO` (`R$ 10,00/pt`, tick `0,5 pt = R$ 5,00`, pregão `09:00–18:30` BRT, vencimento 1º dia útil do mês, **`costs_validated=false` — bloqueado até auditoria tarifária real**).
> - **Hardware local:** calibrado para **Windows 64-bit / Intel Celeron 6305 / 8 GB RAM** (`<= 2,5 GB` RAM por processo, `max_workers <= 2`, DuckDB `1 GB`, Parquet ZSTD, sem treino local de ML pesado).

---

## Arquitetura do Repositório (`v0.8.1`)

```text
prumo/
├── MANIFESTO_PRUMO_QUANT.md   # Constituição técnica/estatística v3.1 (versões anteriores em docs/archive/)
├── governance/policies/       # Limiares congelados v3.1 lidos em runtime (validation_thresholds.yaml)
├── config/                    # params.yaml (v3.1), broker-cost-profiles.json, contract-specs.json e original-parameters.json
├── engine/
│   ├── prumo_engine/          # Núcleo soberano Python (validação, custos/execução, risco, drift, lifecycle, L2/ticks, ledger)
│   └── tests/                 # Suíte automatizada pytest (Safety Invariant Suite, permutação, multi-seed, auditoria v3.1)
├── scripts/                   # Automação Windows/sidecar, coletores públicos B3/BCB e smoke tests do Manifesto
├── src/                       # Interface Tauri/React estritamente somente leitura (barreira runtime contra cálculo local)
└── src-tauri/                 # Invólucro desktop nativo Tauri 2 e supervisor do sidecar Python
```

## Módulos Principais (`v0.8.1` / Manifesto `v3.1`)

- **Política Congelada em Runtime (`policy_loader.py`):** carrega `governance/policies/validation_thresholds.yaml` em runtime (fail-closed se ausente, corrompido ou afrouxado).
- **Validação Estatística v3.1 (`validation.py`):** **CPCV** com seleção/gating efetivo em `train_idx` + *purge*/*embargo*, **DSR** (`>= 0,95` sobre histórico cumulativo de trials com fallback conservador e nota explícita de significância sob H0), **PBO** (`<= 0,10`), **MinTRL** (`OOS >= 1,2 × MinTRL`), **IC 95% via block bootstrap**, **concentração top-5 <= 50%**, **estabilidade paramétrica ±5%** e **permutação por blocos temporais** (`seed=42`).
- **Custos B3, Execução Conservadora e Decisão WDO (`execution_model.py`, `broker_costs.py`, `b3_calendar.py`):** taxas round-turn, spread, slippage adverso, preenchimento conservador de ordens limitadas (exige rompimento >= 1 tick, nunca mero toque), estresse em 3 cenários (**base**, **adverso +25%**, **severo 2x**), rolagem causal auditada (preço bruto + ajuste), blackout nos últimos 30 min do vencimento e saída explícita de governança do `WDO` (`MANTER_BLOQUEADO` / `LIBERAR_PESQUISA_PAPER` / `DESCARTAR`).
- **Drift Monitor, Ciclo de Vida Imutável e Controles Humanos (`drift_monitor.py`, `strategy_lifecycle.py`, `risk_controls.py`, `safety.py`):** detectores `Page-Hinkley` e `CUSUM` fail-closed em `NaN`/inválidos com `min_samples` e persistência de alerta, 4 estados (`NORMAL`, `ALERTA`, `DEGRADADO`, `SUSPENSO`) acoplados à transição automática `SUSPENDED` em SQLite imutável (`BEFORE UPDATE/DELETE`), controles humanos (`max_daily_loss_brl`, `max_weekly_loss_brl`, `max_contracts_win`, `max_contracts_wdo`, `manual_kill_switch`), limites de correlação/estratégias simultâneas e portão determinístico (`AGUARDAR` / `SINAL_APROVADO` / `BLOQUEADO`).
- **Livro Imutável de Evidências (`research_ledger.py`):** pré-registro `HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>` com cadeia `SHA-256`, janela temporal, versão do modelo de custo, detecção fail-closed de sobreposição com `holdout` e separação entre trials totais e trials sob o modelo de custo vigente.
- **Orçamento de Hardware e Ingestão L2/Ticks (`hardware_budget.py`, `l2_ingestion.py`, `profitdll_readonly.py`):** guarda ativa de RAM (`<= 2,5 GB`), `max_workers <= 2`, mutex `WorkloadIsolationGuard` (pesquisa vs. monitoramento) e adaptadores L2/ticks 100% somente leitura (Offline Replay, ProfitDLL e MT5 sem roteamento de ordens).

---

## Como Executar Localmente (Windows)

1. Instale dependências Node.js e Python (3.11+):
   ```powershell
   .\scripts\install.ps1
   ```
2. Execute toda a suíte de testes (`pytest` + testes TypeScript):
   ```powershell
   $env:PRUMO_SEED='42'; $env:PYTHONHASHSEED='42'; $env:PRUMO_FAIL_CLOSED='true'; $env:PRUMO_ORDERS_ENABLED='false'
   .\engine\.venv\Scripts\python.exe -m pytest -q engine/tests
   npm run test:quant
   ```
3. Inicie a aplicação desktop em modo de desenvolvimento:
   ```powershell
   .\scripts\dev.ps1
   ```
