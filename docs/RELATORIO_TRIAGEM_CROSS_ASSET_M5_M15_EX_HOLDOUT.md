# Relatório de Triagem Cross-Asset Somente-Leitura (`WIN$` × `WDO$`, M5 e M15, 2022–2026 ex-Holdout)

> [!WARNING]
> **Governança, Travas Permanentes e Bloqueio de `WDO` (MANIFESTO_PRUMO_QUANT.md v3.1):**
> - Decisão operacional: **`AGUARDAR`** | `orders_enabled=False` | `entry_permitted=False` | `fail_closed=True` | `PRUMO_SEED=42`.
> - **`WDO.costs_validated=False` (`BLOQUEADO`):** bloqueia qualquer promoção acima de `AGUARDAR` para sinais no `WDO$` ou no spread `WIN$/WDO$` até auditoria por nota SINACOR real.
> - **Holdout & Quarentena:** `67` pregões de Holdout/Embargo (`2026-01-07..2026-03-13` e `>= 2026-11-19`) e `3` pregões com lacuna (`2024-09-27, 2025-06-03, 2025-08-21`) excluídos antes de qualquer cálculo (`0` barras tocadas).
> - **Escala / Rolagem (`adjusted_continuous`):** todos os sinais, retornos e penalidades de custos estão expressos **exclusivamente em retornos logarítmicos / bps**; nenhum preço retroativo bruto foi usado para tick ou slippage.

## 1. Cobertura, Metodologia Causal e Orçamento Computacional

| Parâmetro | Valor |
|---|---|
| Pregões comuns no acervo (`data/parquet/m1/`) | `1248` |
| Excluídos por Holdout/Embargo | `67` |
| Excluídos por Quarentena Fail-Closed (`block_sessions_with_gaps`) | `3` (`2024-09-27, 2025-06-03, 2025-08-21`) |
| Pregões elegíveis carregados (incl. warm-up dez/2021) | **`1178`** (`2021-12-20` → `2026-11-18`) |
| Regra causal (`t-1`) pré-especificada (zero grid-search) | Resíduo `e_t = r_alvo,t - beta_(t-1)*r_ref,t` (janela móvel `20` pregões anteriores); reversão se `|z_t| >= 1.5` avaliada em `t+1` no mesmo pregão |
| DuckDB / RAM RSS Pico | `memory_limit='1GB'`, `threads=2`, RSS pico **`94.07 MB`** (`<< 2560 MB`) |

## 2. Resultado Consolidado da Triagem (Bruto vs. Custos Conservadores em bps e Permutação `seed=42`)

| Candidato | Janela BRT | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | IC95% Inf. (1x) | Perm. Bruto `p` | Perm. Líq. 1x `p` | Anos Líq.>0 | Gate |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `SCR-WIN-XASSET-M5-1000-1100-v1` | `10:00–11:00` | `1,864` | `-0.307` | **`-1.807`** | `-2.182` | `-3.307` | `-2.602421` | `0.8007` | `1.0` | `0/5` | **`AGUARDAR`** |
| `SCR-WIN-XASSET-M15-1000-1100-v1` | `10:00–11:00` | `652` | `-2.083` | **`-3.583`** | `-3.958` | `-5.083` | `-5.640593` | `0.9701` | `1.0` | `0/5` | **`AGUARDAR`** |
| `SCR-WDO-XASSET-M5-0900-1100-v1` | `09:00–11:00` | `3,324` | `+0.038` | **`-2.462`** | `-3.087` | `-4.962` | `-2.86443` | `0.3987` | `1.0` | `0/5` | **`BLOQUEADO`** |
| `SCR-WDO-XASSET-M15-0900-1100-v1` | `09:00–11:00` | `1,099` | `+0.861` | **`-1.639`** | `-2.264` | `-4.139` | `-2.827187` | `0.1429` | `0.9834` | `0/5` | **`BLOQUEADO`** |
| `SCR-SPREAD-WINWDO-M5-1000-1100-v1` | `10:00–11:00` | `1,864` | `+0.077` | **`-3.923`** | `-4.923` | `-7.923` | `-4.302437` | `0.3455` | `1.0` | `0/5` | **`BLOQUEADO`** |
| `SCR-SPREAD-WINWDO-M15-1000-1100-v1` | `10:00–11:00` | `652` | `-0.524` | **`-4.524`** | `-5.524` | `-8.524` | `-5.536007` | `0.8239` | `1.0` | `0/5` | **`BLOQUEADO`** |

## 3. Estabilidade Temporal Anual (`2022–2026 ex-Holdout`)

### `SCR-WIN-XASSET-M5-1000-1100-v1` — Divergência/reversão de curto prazo em WIN$ vs WDO$ (M5, 10:00-11:00 BRT, |z| >= 1,5)
- **Custos conservadores aplicados (`WIN$`, `validated=True`):** `1x = 1.5 bps`, `+25% = 1.875 bps`, `2x = 3.0 bps`.
- **Beta causal médio (`t-1`):** `-0.7871` | **Bloqueadores:** `series_type=adjusted_continuous (requer revisao com serie nao ajustada/contratos individuais para slippage real); expectativa liquida 1x nao positiva (-1.8068 bps); expectativa sob estresse +25% nao positiva (-2.1818 bps); IC 95% inferior liquido (1x) <= 0; permutacao por blocos liquida (1x) reprovada (p=1.0)`.

| Ano | Sinais | Bruto Médio (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |
|---|---|---|---|---|---|---|---|
| `2022` | `436` | `-0.054` | `-1.554` | `-1.929` | `-3.054` | `53.21%` | `50.23%` |
| `2023` | `346` | `-0.008` | `-1.508` | `-1.883` | `-3.008` | `49.42%` | `45.95%` |
| `2024` | `403` | `+0.156` | `-1.344` | `-1.719` | `-2.844` | `49.38%` | `44.42%` |
| `2025` | `383` | `+0.001` | `-1.499` | `-1.874` | `-2.999` | `50.39%` | `45.43%` |
| `2026` | `296` | `-2.057` | `-3.557` | `-3.932` | `-5.057` | `43.92%` | `41.55%` |

### `SCR-WIN-XASSET-M15-1000-1100-v1` — Divergência/reversão de curto prazo em WIN$ vs WDO$ (M15, 10:00-11:00 BRT, |z| >= 1,5)
- **Custos conservadores aplicados (`WIN$`, `validated=True`):** `1x = 1.5 bps`, `+25% = 1.875 bps`, `2x = 3.0 bps`.
- **Beta causal médio (`t-1`):** `-0.8027` | **Bloqueadores:** `series_type=adjusted_continuous (requer revisao com serie nao ajustada/contratos individuais para slippage real); expectativa liquida 1x nao positiva (-3.5827 bps); expectativa sob estresse +25% nao positiva (-3.9577 bps); IC 95% inferior liquido (1x) <= 0; permutacao por blocos liquida (1x) reprovada (p=1.0)`.

| Ano | Sinais | Bruto Médio (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |
|---|---|---|---|---|---|---|---|
| `2022` | `136` | `-2.676` | `-4.176` | `-4.551` | `-5.676` | `46.32%` | `45.59%` |
| `2023` | `121` | `-1.153` | `-2.653` | `-3.028` | `-4.153` | `45.45%` | `43.80%` |
| `2024` | `146` | `-1.504` | `-3.004` | `-3.379` | `-4.504` | `47.95%` | `44.52%` |
| `2025` | `143` | `-5.160` | `-6.660` | `-7.035` | `-8.160` | `39.86%` | `37.06%` |
| `2026` | `106` | `+0.971` | `-0.529` | `-0.904` | `-2.029` | `53.77%` | `50.00%` |

### `SCR-WDO-XASSET-M5-0900-1100-v1` — Divergência/reversão de curto prazo em WDO$ vs WIN$ (M5, 09:00-11:00 BRT, |z| >= 1,5; WDO bloqueado)
- **Custos conservadores aplicados (`WDO$`, `validated=False`):** `1x = 2.5 bps`, `+25% = 3.125 bps`, `2x = 5.0 bps`.
- **Beta causal médio (`t-1`):** `-0.3993` | **Bloqueadores:** `WDO.costs_validated=false (BLOQUEADO ate auditoria por nota SINACOR real); series_type=adjusted_continuous (requer revisao com serie nao ajustada/contratos individuais para slippage real); expectativa liquida 1x nao positiva (-2.4621 bps); expectativa sob estresse +25% nao positiva (-3.0871 bps); IC 95% inferior liquido (1x) <= 0; permutacao por blocos liquida (1x) reprovada (p=1.0)`.

| Ano | Sinais | Bruto Médio (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |
|---|---|---|---|---|---|---|---|
| `2022` | `764` | `-0.411` | `-2.911` | `-3.536` | `-5.411` | `48.17%` | `41.62%` |
| `2023` | `663` | `+0.591` | `-1.909` | `-2.534` | `-4.409` | `50.83%` | `41.03%` |
| `2024` | `741` | `+0.015` | `-2.485` | `-3.110` | `-4.985` | `49.53%` | `41.70%` |
| `2025` | `662` | `-0.135` | `-2.635` | `-3.260` | `-5.135` | `46.98%` | `39.73%` |
| `2026` | `494` | `+0.256` | `-2.244` | `-2.869` | `-4.744` | `50.00%` | `40.08%` |

### `SCR-WDO-XASSET-M15-0900-1100-v1` — Divergência/reversão de curto prazo em WDO$ vs WIN$ (M15, 09:00-11:00 BRT, |z| >= 1,5; WDO bloqueado)
- **Custos conservadores aplicados (`WDO$`, `validated=False`):** `1x = 2.5 bps`, `+25% = 3.125 bps`, `2x = 5.0 bps`.
- **Beta causal médio (`t-1`):** `-0.4011` | **Bloqueadores:** `WDO.costs_validated=false (BLOQUEADO ate auditoria por nota SINACOR real); series_type=adjusted_continuous (requer revisao com serie nao ajustada/contratos individuais para slippage real); expectativa liquida 1x nao positiva (-1.6391 bps); expectativa sob estresse +25% nao positiva (-2.2641 bps); IC 95% inferior liquido (1x) <= 0; permutacao por blocos liquida (1x) reprovada (p=0.9834)`.

| Ano | Sinais | Bruto Médio (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |
|---|---|---|---|---|---|---|---|
| `2022` | `242` | `+0.103` | `-2.397` | `-3.022` | `-4.897` | `49.17%` | `45.87%` |
| `2023` | `221` | `+2.077` | `-0.423` | `-1.048` | `-2.923` | `52.04%` | `48.87%` |
| `2024` | `248` | `-0.546` | `-3.046` | `-3.671` | `-5.546` | `48.39%` | `42.74%` |
| `2025` | `221` | `+1.190` | `-1.310` | `-1.935` | `-3.810` | `53.39%` | `48.42%` |
| `2026` | `167` | `+2.004` | `-0.496` | `-1.121` | `-2.996` | `53.29%` | `45.51%` |

### `SCR-SPREAD-WINWDO-M5-1000-1100-v1` — Reversão do spread residual beta-neutro WIN$ - beta*WDO$ (M5, 10:00-11:00 BRT, |z| >= 1,5; WDO bloqueado)
- **Custos conservadores aplicados (`SPREAD_WIN_WDO`, `validated=False`):** `1x = 4.0 bps`, `+25% = 5.0 bps`, `2x = 8.0 bps`.
- **Beta causal médio (`t-1`):** `-0.7871` | **Bloqueadores:** `WDO.costs_validated=false (BLOQUEADO ate auditoria por nota SINACOR real); series_type=adjusted_continuous (requer revisao com serie nao ajustada/contratos individuais para slippage real); expectativa liquida 1x nao positiva (-3.9228 bps); expectativa sob estresse +25% nao positiva (-4.9228 bps); IC 95% inferior liquido (1x) <= 0; permutacao por blocos liquida (1x) reprovada (p=1.0)`.

| Ano | Sinais | Bruto Médio (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |
|---|---|---|---|---|---|---|---|
| `2022` | `436` | `+0.025` | `-3.975` | `-4.975` | `-7.975` | `53.67%` | `33.03%` |
| `2023` | `346` | `+0.654` | `-3.346` | `-4.346` | `-7.346` | `55.20%` | `31.79%` |
| `2024` | `403` | `+0.449` | `-3.551` | `-4.551` | `-7.551` | `52.61%` | `25.81%` |
| `2025` | `383` | `-0.024` | `-4.024` | `-5.024` | `-8.024` | `51.44%` | `28.20%` |
| `2026` | `296` | `-0.895` | `-4.895` | `-5.895` | `-8.895` | `45.95%` | `24.66%` |

### `SCR-SPREAD-WINWDO-M15-1000-1100-v1` — Reversão do spread residual beta-neutro WIN$ - beta*WDO$ (M15, 10:00-11:00 BRT, |z| >= 1,5; WDO bloqueado)
- **Custos conservadores aplicados (`SPREAD_WIN_WDO`, `validated=False`):** `1x = 4.0 bps`, `+25% = 5.0 bps`, `2x = 8.0 bps`.
- **Beta causal médio (`t-1`):** `-0.8027` | **Bloqueadores:** `WDO.costs_validated=false (BLOQUEADO ate auditoria por nota SINACOR real); series_type=adjusted_continuous (requer revisao com serie nao ajustada/contratos individuais para slippage real); expectativa liquida 1x nao positiva (-4.5244 bps); expectativa sob estresse +25% nao positiva (-5.5244 bps); IC 95% inferior liquido (1x) <= 0; permutacao por blocos liquida (1x) reprovada (p=1.0)`.

| Ano | Sinais | Bruto Médio (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |
|---|---|---|---|---|---|---|---|
| `2022` | `136` | `-0.655` | `-4.655` | `-5.655` | `-8.655` | `41.91%` | `36.76%` |
| `2023` | `121` | `+0.642` | `-3.358` | `-4.358` | `-7.358` | `50.41%` | `31.40%` |
| `2024` | `146` | `-0.636` | `-4.636` | `-5.636` | `-8.636` | `46.58%` | `26.03%` |
| `2025` | `143` | `-1.810` | `-5.811` | `-6.811` | `-9.810` | `41.26%` | `32.87%` |
| `2026` | `106` | `+0.201` | `-3.799` | `-4.799` | `-7.799` | `54.72%` | `40.57%` |
