# Protocolo Formal de Pré-Registro — Hunter Alpha (v1)

- **Projeto:** PRUMO QUANT (`C:\Projetos\prumo`)
- **Subordinação Constitucional:** `MANIFESTO_PRUMO_QUANT.md` **v3.1**, `config/params.yaml` (`prumo-params-v3.1`), `governance/policies/validation_thresholds.yaml` e `governance/policies/holdout_policy.yaml`
- **Validador Oficial:** `research/hunter_alpha_prereg/prereg_protocol.py` (`--validate`, `--hash-only`)
- **Template Oficial (NÃO-OHLCV):** `research/hunter_alpha_prereg/examples/hyp_win_event_pit_template_seed42.json`
- **Travas Permanentes Invioláveis:** `AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING` | `orders_enabled=false` | `entry_permitted=false` | `fail_closed=true` | `PRUMO_SEED=42` | `PYTHONHASHSEED=42` | `WDO.costs_validated=false` | `WIN+rico validated=false`

---

## 1. Propósito e Escopo

Este protocolo estabelece a barreira científica **fail-closed** obrigatória **antes** da execução de qualquer novo experimento quantitativo no PRUMO QUANT. Ele existe para:

1. Impedir reabertura disfarçada de *alpha hunting* em famílias OHLCV já encerradas nos **Ciclos 71–84**;
2. Preservar o orçamento estatístico (`N` no `Trial Ledger` / `DSR`) proibindo *grid search* irrestrito;
3. Impedir vazamento temporal (*look-ahead*), violação de Holdout/Embargo e uso indevido de séries ajustadas (`adjusted_continuous`) ou ticks *trade-only* sem Bid/Ask;
4. Impedir falsificação (*spoofing*) de custos validados (`WDO`, `WIN+rico`, custo zero);
5. Gerar **SHA-256 canônico reproduzível (`seed=42`)** antes de qualquer execução, sem nunca aprovar ordens reais nem mutar o `Trial Ledger` real durante o pré-registro.

---

## 2. Campos Obrigatórios do Pré-Registro (14 Chaves)

Todo documento JSON submetido a `prereg_protocol.py --validate` deve conter explicitamente as 14 chaves abaixo:

| # | Campo | Regra Fail-Closed |
|---:|---|---|
| 1 | `hypothesis_id` | Padrão canônico v3.1 `HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>` (ex.: `HYP-WIN-EVENT_PIT-001-v1`), coerente com `instrument`. |
| 2 | `economic_mechanism` | Justificativa econômica causal clara (`>= 40` caracteres), sem linguagem de *data mining* puro. |
| 3 | `instrument` | Restrito inicialmente a `WIN`. `WDO` é **bloqueado em fail-closed** enquanto `WDO.costs_validated=false` em `config/params.yaml` / `config/broker-cost-profiles.json` e sem aditivo constitucional. |
| 4 | `source_dataset_id` | Identificador explícito da fonte (ex.: captura prospectiva L1 BBO ou calendário point-in-time). Proibido usar `DS-MT5-RAW-TICKS-WIN-v1` (trade-only, `0` Bid/Ask) como livro/spread. |
| 5 | `rolling_policy` | Objeto com `series_type` e `intended_usage`. **Proibido** usar `adjusted_continuous` para `EXECUTION_VALIDATION` ou `TICK_SLIPPAGE_SIMULATION`; **proibido** usar `unadjusted_ticks_trade_only` para `ORDERBOOK_L1_BBO` ou `SPREAD_BBO_EXECUTION`. |
| 6 | `duplicate_policy` | Política explícita de duplicatas. Para datasets de ticks, exige `rows_dropped == 0` e `read_mode` em `{"INCLUDE_ALL", "EXCLUDE_EXACT_CONSECUTIVE_DUPLICATE"}`. |
| 7 | `timestamp_availability_rule` | Exige `point_in_time: true`, `no_lookahead: true`, `timezone: "America/Sao_Paulo -> UTC"`, e campo explícito de disponibilidade (`availability_field` como `available_at` ou `fetched_at`). Timestamps *naive* são proibidos. |
| 8 | `decision_price_rule` | Regra causal de formação de sinal e preço de decisão (`causal_lag_only: true`, `uses_adjusted_price_as_executable: false`). |
| 9 | `execution_cost_profile` | Objeto com `broker_id`, `per_contract_fee_brl > 0`, `slippage_pts > 0`. Validado **diretamente** contra `engine/prumo_engine/broker_costs.resolve_broker_costs()`: qualquer tentativa de *spoofing* (`validated: true` no JSON) é ignorada/rejeitada; `WDO`, `WIN+rico` e custo zero falham fechado. |
| 10 | `trial_budget_family` | Identificador da família. **Bloqueio automático** das 4 famílias OHLCV encerradas nos Ciclos 71–84 (ver Seção 3), salvo nova fonte externa auditada (`SHA-256` 64 hex) + justificativa econômica distinta formalmente aprovada. |
| 11 | `max_trials_family` | Inteiro estrito entre `1` e `10` (teto anti-grid-search). Opcional `parameter_grid_combinations` (se informado) deve ser `<= max_trials_family`; `grid_search_unrestricted: true` é sempre bloqueado. |
| 12 | `holdout_policy_ref` | Objeto com `boundary_profile`, `research_window_start` e `research_window_end` (`YYYY-MM-DD`). Validado contra `governance/policies/holdout_policy.yaml` via `holdout_guard`: **zero interseção** permitida com `HOLDOUT_DEFAULT` (`2026-01-07..2026-03-13`), `EMBARGO_EXPANDED` (`2026-11-19..2026-11-23`) ou `HOLDOUT_EXPANDED` (`2026-11-24..2026-12-16`). |
| 13 | `seed` | Estritamente inteiro `42` (`PRUMO_SEED=42`). |
| 14 | `rejection_criteria` | Objeto com limiares congelados v3.1 (ou mais severos): `dsr_min >= 0.95`, `pbo_max <= 0.10`, `cpcv_min >= 0.60`, `top5_share_max <= 0.50`, `cost_stress_min_pct >= 25.0`, `ic95_lower_gt_zero: true`. |

---

## 3. Bloqueios Explícitos Fail-Closed (Exit Code `!= 0`)

O validador `prereg_protocol.py` retorna **exit code `1`** (bloqueado em fail-closed) se qualquer uma das violações abaixo ocorrer:

1. **Reabertura de Famílias OHLCV Encerradas (Ciclos 71–84):**
   - `cross_asset_ohlcv` / `cross-asset` (Ciclo 73)
   - `win_momentum_m15` / `SCR-WIN-MOM-M15` (Ciclos 74–75)
   - `win_orb_vol_m5` / `HYP-WIN-ORB-VOL-M5` (Ciclo 76)
   - `win_vol_comp_d1` / `HYP-WIN-VOL-COMP-D1` (Ciclo 78)
   *(Exceção única: somente se `reopen_override` declarar `audited_new_external_source: true`, `new_source_sha256` válido de 64 hex, `distinct_economic_rationale_approved: true` e `approval_reference` auditável.)*
2. **Instrumento ou Corretora sem Custo Validado:**
   - `WDO` (em qualquer corretora enquanto `WDO.costs_validated=false`);
   - `WIN + rico`, `WIN + clear`, `WIN + xp`, `WIN + btg` (somente `WIN + inter` possui nota SINACOR real validada);
   - Custo zero (`<= 0`), negativo, `NaN`, abaixo do piso configurado, ou tentativa de *spoofing* `validated: true` em perfil não validado.
3. **Violação de Política de Rollover ou Microestrutura:**
   - `adjusted_continuous` declarado para `EXECUTION_VALIDATION` ou `TICK_SLIPPAGE_SIMULATION`;
   - `DS-MT5-RAW-TICKS-WIN-v1` ou `unadjusted_ticks_trade_only` declarado como livro de ofertas (`ORDERBOOK_L1_BBO`, `SPREAD_BBO_EXECUTION`, `DOM_QUEUE_SIMULATION`).
4. **Violação de Holdout, Embargo ou Assinatura `boundary_sha256`:**
   - Qualquer janela `[research_window_start, research_window_end]` que toque `2026-01-07..2026-03-13` ou `2026-11-19..2026-12-16`, ou política `holdout_policy.yaml` com `boundary_sha256` adulterado.
5. **Grid Search Irrestrito:**
   - `max_trials_family > 10`, `max_trials_family < 1`, `grid_search_unrestricted: true` ou `parameter_grid_combinations > max_trials_family`.
6. **Campos Obrigatórios Ausentes, Look-Ahead ou `seed != 42`.**

---

## 4. Uso da CLI Isolada

### 4.1 Validar um pré-registro (somente leitura)
```powershell
$env:PRUMO_SEED='42'; $env:PYTHONHASHSEED='42'; $env:PRUMO_FAIL_CLOSED='true'; $env:PRUMO_ORDERS_ENABLED='false'; $env:PYTHONDONTWRITEBYTECODE='1'
C:\Projetos\prumo\engine\.venv\Scripts\python.exe C:\Projetos\prumo\research\hunter_alpha_prereg\prereg_protocol.py `
  --validate C:\Projetos\prumo\research\hunter_alpha_prereg\examples\hyp_win_event_pit_template_seed42.json
```

### 4.2 Calcular apenas o SHA-256 canônico
```powershell
C:\Projetos\prumo\engine\.venv\Scripts\python.exe C:\Projetos\prumo\research\hunter_alpha_prereg\prereg_protocol.py `
  --hash-only C:\Projetos\prumo\research\hunter_alpha_prereg\examples\hyp_win_event_pit_template_seed42.json
```

### 4.3 Emitir recibo isolado JSON + Markdown (sem tocar no Trial Ledger real)
```powershell
C:\Projetos\prumo\engine\.venv\Scripts\python.exe C:\Projetos\prumo\research\hunter_alpha_prereg\prereg_protocol.py `
  --validate C:\Projetos\prumo\research\hunter_alpha_prereg\examples\hyp_win_event_pit_template_seed42.json `
  --emit-dir C:\Projetos\prumo\research\hunter_alpha_prereg\receipts
```

---

## 5. Garantias Constitucionais
- O pré-registro aprovado pelo validador recebe status **`RASCUNHO_NAO_EXECUTADO`** e decisão operacional **`AGUARDAR`** (`orders_enabled=false`, `entry_permitted=false`).
- Nenhuma aprovação de trade é gravada e nenhum registro é inserido no `Trial Ledger` real (`data/research_campaigns/`) durante a validação do pré-registro.
