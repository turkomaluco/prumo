# Reconciliação de Custos B3 — `WDO` e `WIN + rico` (Auditoria Somente Leitura)

- **Projeto:** PRUMO QUANT (`C:\Projetos\prumo`)
- **Branch:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f4611927dc6a1dd472123780233a8cd1f087`; sem push)
- **Data/Horário:** `2026-12-19 22:55 BRT`
- **Modo:** **Somente leitura** — nenhum arquivo de configuração, trava ou hash constitucional foi alterado.
- **Travas Permanentes:** `AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING` | `orders_enabled=false` | `entry_permitted=false` | `fail_closed=true` | `PRUMO_SEED=42` | `PYTHONHASHSEED=42` | `WDO.costs_validated=false`

---

## 1. Divergência de Taxa no `WDO` (`R$ 1,15` vs. `R$ 1,20/lado`) e Impacto por Round-Turn

A inspeção cruzada em modo somente leitura de `config/broker-cost-profiles.json`, `config/contract-specs.json` e `config/params.yaml` confirma divergência não reconciliada no custo unitário do mini-dólar (`WDO`, `R$ 10,00/pt`, tick `0,5 pt = R$ 5,00`):

| Fonte / Perfil | Taxa por Lado (`per_contract_fee`) | Custo por Round-Turn (2 lados) | Estresse `+25%` (RT) | Estresse `2x` (RT) | `validated` | Status |
|---|---:|---:|---:|---:|---:|---|
| `config/broker-cost-profiles.json` → `inter` / `clear` / `rico` | **`R$ 1,15`** | **`R$ 2,30`** | `R$ 2,875` | `R$ 4,60` | **`false`** | **BLOQUEADO** |
| `config/contract-specs.json` → `contracts.WDO` | **`R$ 1,20`** | **`R$ 2,40`** | `R$ 3,000` | `R$ 4,80` | **`false`** | **BLOQUEADO** |
| `config/broker-cost-profiles.json` → `btg` | `R$ 1,75` | `R$ 3,50` | `R$ 4,375` | `R$ 7,00` | **`false`** | **BLOQUEADO** |
| `config/broker-cost-profiles.json` → `xp` / `fallback_conservative` | `R$ 1,80` | `R$ 3,60` | `R$ 4,500` | `R$ 7,20` | **`false`** | **BLOQUEADO** |

### Impacto Quantitativo da Divergência (`R$ 1,15` vs. `R$ 1,20/lado`)
- **Por lado:** `+R$ 0,05` (`+4,3478%` sobre `R$ 1,15`).
- **Por round-turn (1 contrato, compra + venda):** **`+R$ 0,10/RT`** (`+0,01 pt` de WDO = `2%` de 1 tick de `R$ 5,00`).
- **Sob estresse `+25%` (Manifesto v3.1):** `+R$ 0,125/RT`.
- **Sob estresse severo `2x`:** `+R$ 0,20/RT`.
- **Acumulado em `100` round-turns (1 contrato):** `R$ 10,00` (base) / `R$ 20,00` (`2x`).
- **Acumulado em `1.000` round-turns (1 contrato):** `R$ 100,00` (base) / `R$ 200,00` (`2x`).
- **Regra fail-closed vigente:** Enquanto `WDO.costs_validated = false` em `config/params.yaml` e `validated = false` nos perfis JSON, qualquer chamada via `batch_research.py`, `server.py`, `execution_model.py` (`require_validated_costs=True`) ou `canonical_pipeline.py` permanece **bloqueada em fail-closed**.

---

## 2. Status `WIN + rico` vs. `WIN + inter`

Comparativo direto em `config/broker-cost-profiles.json` e `config/contract-specs.json` para o mini-índice (`WIN`, `R$ 0,20/pt`, tick `5 pts = R$ 1,00`):

| Corretora (`broker_id`) | Taxa / Lado (`per_contract_fee`) | Round-Turn (2 lados) | Margem / Contrato | Slippage Padrão | `validated` | Decisão no Motor Python |
|---|---:|---:|---:|---:|---:|---|
| **`inter`** *(Banco Inter, RLP ativo)* | `R$ 0,30` | `R$ 0,60` | `R$ 150,00` | `5,0 pts` (`1 tick`) | **`true`** | Único perfil validado por nota real (mantém `AGUARDAR` / `orders_enabled=false`) |
| **`rico`** *(Rico-PRD MT5)* | `R$ 0,30` | `R$ 0,60` | `R$ 150,00` | `5,0 pts` (`1 tick`) | **`false`** | **BLOQUEADO** em fail-closed (`require_validated_costs=True`) até nota SINACOR real da Rico |
| `clear` | `R$ 0,30` | `R$ 0,60` | `R$ 150,00` | `5,0 pts` | **`false`** | **BLOQUEADO** |
| `btg` | `R$ 0,75` | `R$ 1,50` | `R$ 150,00` | `5,0 pts` | **`false`** | **BLOQUEADO** |
| `xp` | `R$ 0,80` | `R$ 1,60` | `R$ 150,00` | `5,0 pts` | **`false`** | **BLOQUEADO** |
| `fallback_conservative` | `R$ 0,60` | `R$ 1,20` | `R$ 200,00` | `10,0 pts` | **`false`** | **BLOQUEADO** |

> **Observação crítica:** Embora `WIN + rico` declare a mesma taxa nominal (`R$ 0,30/lado`) que `WIN + inter`, o Manifesto v3.1 proíbe assumir equivalência entre corretoras sem auditoria documental. Sem nota de corretagem SINACOR real emitida pela **Rico**, `WIN + rico` permanece `validated = false` (bloqueado em `batch_research.py` e `/api/v1/backtest/run`).

---

## 3. Inventário dos 6 Scripts Legados sem `require_validated_costs=True` Explícito

Conforme decisão de governança do Ciclo 81, os 6 scripts históricos abaixo permanecem **intocados** para preservar reprodutibilidade arqueológica das campanhas encerradas (`0` estratégias aprovadas, todas em `AGUARDAR`). **Aviso explícito:** nenhum deles deve ser reutilizado em novas campanhas sem refatoração formal exigindo `require_validated_costs=True` e resolução via `broker_costs.resolve_broker_costs(...)`.

| # | Script Legado (Intocado) | Linhas com `run_unified_backtest(...)` | Estado / Aviso |
|---:|---|---|---|
| 1 | `scripts/run_b3_structural_daily_campaign_seed42.py` | `L401`, `L407`, `L413` | Campanha encerrada (Ciclo 43) — **não reutilizar sem `require_validated_costs=True`** |
| 2 | `scripts/run_global_spreads_campaign_seed42.py` | `L241`, `L247`, `L253` | Campanha encerrada — **não reutilizar sem `require_validated_costs=True`** |
| 3 | `scripts/run_informative_signals_campaign_seed42.py` | `L113`, `L126`, `L139` | Campanha encerrada — **não reutilizar sem `require_validated_costs=True`** |
| 4 | `scripts/run_preregistered_campaign_seed42.py` | `L115`, `L125`, `L135` | Campanha encerrada — **não reutilizar sem `require_validated_costs=True`** |
| 5 | `scripts/run_structural_b3_campaign_seed42.py` | `L105`, `L117`, `L129` | Campanha encerrada — **não reutilizar sem `require_validated_costs=True`** |
| 6 | `scripts/run_win60m_momentum_campaign_seed42.py` | `L125`, `L131`, `L137` | Campanha encerrada — **não reutilizar sem `require_validated_costs=True`** |

*(Os fluxos ativos do motor Python — `engine/prumo_engine/batch_research.py` e `engine/prumo_engine/server.py` — já exigem `require_validated_costs=True` explicitamente e bloqueiam `WDO`, `WIN+rico`, overrides de taxa e spoofing HTTP `validated=true`, cobertos pela suíte adversarial.)*

---

## 4. Checklist Objetivo e Comandos de `scripts/audit_broker_note.py` (Quando Houver Nota SINACOR Real)

> **Regra de segurança:** `scripts/audit_broker_note.py` é estritamente não-destrutivo (`config_mutated = False`, `orders_enabled = False`). Ele gera apenas o atestado JSON + SHA-256; qualquer atualização futura de `config/broker-cost-profiles.json`, `config/contract-specs.json` ou `config/params.yaml` exige revisão humana e aditivo constitucional explícito.

### 4.1 Checklist de Campos Obrigatórios a Extrair da Nota SINACOR Real

- [ ] `--symbol`: `WDO` ou `WIN` (nota exclusiva ou discriminada por ativo, sem misturar contratos)
- [ ] `--broker`: `inter` ou `rico` (exatamente a corretora emissora da nota SINACOR)
- [ ] `--note-id`: número oficial da nota de corretagem SINACOR (ex.: `SINACOR-2026-123456`)
- [ ] `--note-date`: data do pregão no formato `YYYY-MM-DD`
- [ ] `--sides`: número inteiro **total de lados executados** (`>= 2`, sempre par em day trade completo; ex.: `2` para 1 round-turn, `10` para 5 round-turns)
- [ ] `--emolumentos`: valor total em R$ da linha *Emolumentos* da nota (número positivo)
- [ ] `--taxa-registro`: valor total em R$ da linha *Taxa de Registro / Liquidação / BM&F* da nota (número positivo)
- [ ] `--corretagem`: valor total em R$ da *Taxa Operacional / Corretagem* (usar `0.0` se isenta / RLP)
- [ ] `--iss-outros`: soma em R$ de *ISS*, *PIS/COFINS* ou outras taxas operacionais incidentes sobre corretagem (`0.0` se zero)
- [ ] Conferência adicional para **WDO**: verificar se o custo efetivo por lado apurado pela nota reconcilia **`R$ 1,15/lado`** vs. **`R$ 1,20/lado`** (adotando sempre o maior/conservador em caso de arredondamento)

### 4.2 Comandos PowerShell Prontos (Não Executar com Dados Fictícios)

#### Caso A — Nota SINACOR Real de `WDO` (Banco Inter ou Rico)
```powershell
Set-Location C:\Projetos\prumo
$env:PRUMO_SEED='42'
$env:PYTHONHASHSEED='42'
$env:PRUMO_FAIL_CLOSED='true'
$env:PRUMO_ORDERS_ENABLED='false'
$env:PRUMO_ENTRY_PERMITTED='false'
$env:PYTHONDONTWRITEBYTECODE='1'

C:\Projetos\prumo\engine\.venv\Scripts\python.exe C:\Projetos\prumo\scripts\audit_broker_note.py `
  --symbol WDO `
  --broker inter `
  --note-id "<NUMERO_NOTA_SINACOR_WDO>" `
  --note-date "<YYYY-MM-DD>" `
  --sides <TOTAL_LADOS_PAR_MIN_2> `
  --emolumentos <EMOLUMENTOS_BRL> `
  --taxa-registro <TAXA_REGISTRO_BRL> `
  --corretagem <CORRETAGEM_BRL> `
  --iss-outros <ISS_OUTROS_BRL>
```

#### Caso B — Nota SINACOR Real de `WIN` na Corretora `rico`
```powershell
Set-Location C:\Projetos\prumo
$env:PRUMO_SEED='42'
$env:PYTHONHASHSEED='42'
$env:PRUMO_FAIL_CLOSED='true'
$env:PRUMO_ORDERS_ENABLED='false'
$env:PRUMO_ENTRY_PERMITTED='false'
$env:PYTHONDONTWRITEBYTECODE='1'

C:\Projetos\prumo\engine\.venv\Scripts\python.exe C:\Projetos\prumo\scripts\audit_broker_note.py `
  --symbol WIN `
  --broker rico `
  --note-id "<NUMERO_NOTA_SINACOR_WIN_RICO>" `
  --note-date "<YYYY-MM-DD>" `
  --sides <TOTAL_LADOS_PAR_MIN_2> `
  --emolumentos <EMOLUMENTOS_BRL> `
  --taxa-registro <TAXA_REGISTRO_BRL> `
  --corretagem <CORRETAGEM_BRL> `
  --iss-outros <ISS_OUTROS_BRL>
```

### 4.3 Pré-requisitos Pós-Nota para Desbloqueio Futuro (Aditivo Constitucional)
1. Persistir o atestado JSON + SHA-256 emitido por `scripts/audit_broker_note.py` (sem dados pessoais/CPF/conta expostos no Git).
2. Reconciliar e alinhar `config/broker-cost-profiles.json` e `config/contract-specs.json` (eliminando a divergência `R$ 1,15` vs. `R$ 1,20/lado` no WDO).
3. Somente para WDO: emitir aditivo constitucional formal atualizando `WDO.costs_validated` e o hash congelado de `config/params.yaml` em `AGENTS.md` e nos testes de contrato, mantendo sempre `orders_enabled=false`, `entry_permitted=false` e `fail_closed=true`.
