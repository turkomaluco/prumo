# Registro Formal — `PAUSA_GERAL_OHLCV_ALPHA_HUNTING` (Pós-Ciclos 71–78)

**Data:** 19 de dezembro de 2026  
**Branch:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f46`)  
**Status Formal de Pesquisa:** **`PAUSA_GERAL_OHLCV_ALPHA_HUNTING`**  
**Decisão Operacional:** **`AGUARDAR`**  
**Travas Permanentes:** `orders_enabled = false` • `entry_permitted = false` • `fail_closed = true` • `PRUMO_SEED = 42` • `PYTHONHASHSEED = 42` • `WDO.costs_validated = false` (`BLOQUEADO`)

---

## 1. Deliberação de Encerramento e Preservação do Orçamento Estatístico (`N`)
Concluídos os Ciclos 71–78 sobre a base M1 consolidada em `data/parquet/m1/` (`WIN$` e `WDO$`, `2021–2026`, `series_type="adjusted_continuous"`), fica formalmente decretada a **`PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** para pesquisas puramente derivadas de barras OHLCV (`M1`/`M5`/`M15`/`D1`), preservando o orçamento estatístico acumulado (`N` no *Trial Ledger*) contra degradação do `DSR` por múltiplos testes sem nova fonte informacional.

### Famílias Encerradas em `FAMILIA_ENCERRADA_EM_AGUARDAR` (Reabertura por Grid-Search Vedada)
Fica terminantemente vedado reabrir qualquer uma das células/famílias abaixo por ajuste fino de janelas horárias, limiares `z-score`/percentis ou horizontes:

| Ciclo | Identificador / Família | Resultado Empírico Principal (ex-Holdout) | Status Formal |
|---:|---|---|---|
| **73** | Cross-asset M5/M15 (`SCR-WIN/WDO/SPREAD-XASSET-*`, 6 candidatos) | `0/5` anos líquidos positivos em 100% dos candidatos; `p_liq >= 0,9834`; `WDO` bloqueado | **`REJEITADA / AGUARDAR`** |
| **74–75** | Momentum/continuação `WIN$` M5/M15 (`SCR-WIN-MOM-M15-1000_1100-H1-v1`) | `11/12` células negativas já em `1x`; única positiva em `1x` colapsa sem Top-5 (`-0,37 bps`) e sob winsorização (`p95`/`p99`/`MAD 3σ`), com Top-5 share `154,8%–352,5% >> 50%` e `IC 95% inf <= 0` | **`FAMILIA_ENCERRADA_EM_AGUARDAR`** |
| **76** | Opening Range Breakout + Volatilidade + Volume (`HYP-WIN-ORB-VOL-M5-0930-v1`, `H1`/`H2`) | Negativa já no bruto (`-0,86` / `-0,38 bps`); `IC 95%` líquido integralmente `< 0`; `0/5` anos líquidos positivos | **`FAMILIA_ENCERRADA_EM_AGUARDAR`** |
| **78** | Compressão de Volatilidade Diária (`HYP-WIN-VOL-COMP-D1-v1`) | Reprovada em 4 critérios simultâneos: `IC 95% inf = -6,96 bps`, `p_liq = 0,2824`, `2/5` anos líquidos positivos (`2024–2026` negativos) e Top-5 share `179,95% >> 50%` | **`FAMILIA_ENCERRADA_EM_AGUARDAR`** |

---

## 2. Proteções de Dados, Holdout e Custos Preservadas
- **Holdout/Embargo intocado:** `67` pregões (`2026-01-07..2026-03-13` e `>= 2026-11-19`) rigorosamente excluídos (`0` barras tocadas; `governance/policies/holdout_policy.yaml` SHA-256 `8b4c9db2...` intacto).
- **Quarentena fail-closed mantida:** `3` pregões com lacunas (`2024-09-27`, `2025-06-03`, `2025-08-21`) isolados em todas as rotinas (`1.178` pregões elegíveis; barra pós-fechamento `2026-12-18 18:31` BRT filtrada).
- **Ticks externos preservados fora da base M1:** `C:\Users\msimc\Desktop\dados hist\WIN$_202612031149_202612181831.csv` (`900.456.356` B, SHA-256 `f60e21ca...`) permanece fora da ingestão M1 e vedado para otimização (sobrepõe o Holdout `expanded_m1_win`).
- **`WDO.costs_validated = false` (`BLOQUEADO`):** pendente nota SINACOR real (`>= 1` round-turn), atestado `SHA-256` via `scripts/audit_broker_note.py`, reconciliação da divergência `R$ 1,15` (`broker-cost-profiles.json`) vs. `R$ 1,20/lado` (`contract-specs.json`) e aditivo constitucional formal para `config/params.yaml` (`SHA-256` congelado `141df591...`).
- **Séries ajustadas por rolagem (`WIN$`/`WDO$`):** `99,52%` (`WIN$`) e `98,78%` (`WDO$`) fora da grade de tick B3 — inaptas para simulação fiel de tick/slippage sem contratos datados ou fator de rolagem por barra (`MANIFESTO_PRUMO_QUANT.md` v3.1, Seção 5.1).

---

## 3. Próximo Foco Permitido (Escopo Estrito)
1. **Governança e Custos:** reconciliação SINACOR real (`WDO` e `WIN` `rico`), resolução de divergências tarifárias e eventual infraestrutura de contratos individuais datados / fator de rolagem (Seção 5.1).
2. **Qualidade e Engenharia:** manutenção da estabilidade da suíte `pytest`, integridade das travas permanentes e conformidade de hardware (`<= 2,5 GB` RAM, DuckDB `memory_limit='1GB'`, `threads=2`).
3. **Pesquisa Futura (Condicional):** somente mediante **nova fonte de informação externa/auditada** com proveniência verificada (ex.: microestrutura L2/book/ticks fora de Holdout, fluxo institucional B3 auditado ou eventos macro com *availability timestamp* comprovado), exigindo novo pré-registro isolado com `SHA-256`.
