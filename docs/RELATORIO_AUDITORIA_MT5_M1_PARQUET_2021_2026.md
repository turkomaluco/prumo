# Relatório de Auditoria — Conversão MT5 M1 CSV → Parquet (`WIN$` e `WDO$`, 2021–2026)

> [!WARNING]
> **Séries Contínuas Ajustadas por Rolagem (WIN$ e WDO$)**
> AVISO CRÍTICO DE ROLAGEM (SERIES_TYPE=adjusted_continuous): WIN$ e WDO$ exportados do MetaTrader 5 são séries contínuas retroativamente ajustadas por rolagem (back-adjusted). Os preços históricos retroativos NÃO representam cotações brutas negociadas na B3 e frequentemente violam a grade oficial de tick (5 pts no WIN; 0,5 pt no WDO), sem preservar preço bruto nem fator de ajuste por barra (Manifesto v3.1 Seção 5.1). NÃO utilizar preços retroativos brutos de WIN$/WDO$ para cálculos de tick, slippage em ticks/pontos, arredondamento à grade B3, valor nocional ou simulação fiel de execução sem revisão prévia e reconciliação com contratos individuais ou série não ajustada.
> - **Regra obrigatória de uso:** NÃO utilizar preços retroativos brutos de `WIN$` ou `WDO$` para cálculo de tick, slippage em pontos/ticks, arredondamento à grade B3, custos nominais ou simulação de execução sem revisão e reconciliação com contratos individuais ou série não ajustada + fator de rolagem (`MANIFESTO_PRUMO_QUANT.md` v3.1, Seção 5.1).

## 1. Governança, Travas Permanentes e Proteção de Holdout

| Parâmetro | Valor Auditado |
|---|---|
| **Decisão Operacional** | `AGUARDAR` |
| **`ORDERS_ENABLED`** | `False` |
| **`FAIL_CLOSED`** | `True` |
| **`PRUMO_SEED` / `PYTHONHASHSEED`** | `42` |
| **`WDO.costs_validated`** | `False` (`BLOQUEADO` até nota SINACOR real) |
| **CSVs Originais Preservados** | `True` (somente leitura) |
| **Holdout Tocado / Avaliado?** | `False` (ETL/auditoria estrutural pura) |
| **Faixas Seladas de Holdout (Aviso)** | `2026-01-07..2026-03-13 (default), 2026-11-24..2026-12-16 (expanded_m1_win)` |
| **RAM RSS Pico / Teto v3.1** | `391.71 MB` / `2560.00 MB` |

## 2. Schema Padronizado e Convenção Temporal

- **Diretório Parquet:** `C:\Projetos\prumo\data\parquet\m1` (particionado em `<SYMBOL>/year=YYYY/data.parquet`, compressão `zstd`).
- **Versão do Schema:** `prumo-mt5-m1-adjusted-continuous-v1`.
- **Convenção de `datetime`:** armazenado como **`timestamp[us, tz=UTC]`** (`UTC`), convertido deterministicamente a partir do relógio local B3 do MT5 (**`America/Sao_Paulo`**, offset fixo **`-03:00`** — O Brasil aboliu o horário de verão em 2019 (Decreto 9.772/2019); em 2021–2026 America/Sao_Paulo equivale a UTC-03:00 fixo.).
- **Particionamento por `year`:** calculado no fuso **`America/Sao_Paulo`** (ano do pregão B3).

| Coluna | Tipo Arrow | Nullable | Observação |
|---|---|---|---|
| `datetime` | `timestamp[us, tz=UTC]` | `False` | Instante UTC convertido de America/Sao_Paulo (-03:00) do MT5 |
| `open` | `float64` | `False` | Preço de abertura da barra M1 (série ajustada por rolagem) |
| `high` | `float64` | `False` | Preço máximo da barra M1 (série ajustada por rolagem) |
| `low` | `float64` | `False` | Preço mínimo da barra M1 (série ajustada por rolagem) |
| `close` | `float64` | `False` | Preço de fechamento da barra M1 (série ajustada por rolagem) |
| `tickvol` | `int64` | `False` | Volume de ticks reportado pelo MT5 |
| `vol` | `int64` | `False` | Volume real (contratos) reportado pelo MT5 |
| `spread` | `int32` | `False` | Spread reportado pelo MT5 |
| `symbol` | `string` | `False` | Símbolo MT5 canônico ('WIN$' ou 'WDO$') |
| `series_type` | `string` | `False` | Tipo da série ('adjusted_continuous') |

## 3. Resumo Consolidado (`WIN$` vs `WDO$`)

| Métrica | `WIN$` | `WDO$` |
|---|---|---|
| `series_type` | `adjusted_continuous` | `adjusted_continuous` |
| Arquivos CSV fonte | `1` | `1` |
| Linhas brutas lidas | `693,158` | `699,915` |
| Linhas gravadas no Parquet | `693,158` | `699,915` |
| Linhas descartadas (total) | `0` | `0` |
| Duplicatas exatas removidas | `0` | `0` |
| Duplicatas conflitantes removidas | `0` | `0` |
| Nulos / erros de parse | `0` | `0` |
| Anomalias OHLC inválidas removidas | `0` | `0` |
| Transições não monotônicas (CSV) | `0` | `0` |
| Pregões únicos (BRT) | `1,248` | `1,248` |
| Cobertura BRT | `2021-12-20T09:03:00-03:00` → `2026-12-18T18:31:00-03:00` | `2021-12-20T09:00:00-03:00` → `2026-12-18T18:29:00-03:00` |
| Cobertura UTC | `2021-12-20T12:03:00+00:00` → `2026-12-18T21:31:00+00:00` | `2021-12-20T12:00:00+00:00` → `2026-12-18T21:29:00+00:00` |
| Barras fora da grade de tick B3 | `689,854` (`99.5233%`) | `691,365` (`98.7784%`) |
| Barras fora do horário regular B3 | `1` | `0` |
| Barras `high == low` (zero range) | `30` | `59` |
| Barras `vol == 0` | `0` | `0` |
| Compressão CSV → Parquet (ZSTD) | `3.05x` (`43,087,526` → `14,106,490` B) | `3.74x` (`47,929,352` → `12,821,161` B) |
| Leitura DuckDB verificada | `True` (`nulls=0`, `bad_ohlc=0`) | `True` (`nulls=0`, `bad_ohlc=0`) |

## 4. Evidência Quantitativa do Ajuste por Rolagem por Ano (Grade de Tick B3)

Percentual de barras cujos preços OHLC **não** caem na grade oficial de tick da B3 (`5,0 pts` para `WIN`; `0,5 pt` para `WDO`), comprovando o ajuste retroativo das séries contínuas `WIN$` e `WDO$`:

| Ano | `WIN$` Barras | `WIN$` Fora da Grade 5 pts | `WIN$` Close Min–Max | `WDO$` Barras | `WDO$` Fora da Grade 0,5 pt | `WDO$` Close Min–Max |
|---|---|---|---|---|---|---|
| `2021` | `4,517` | `4,510` (`99.845%`) | `182298.0` – `186815.0` | `4,559` | `4,559` (`100.0%`) | `7866.236` – `8167.157` |
| `2022` | `136,043` | `135,816` (`99.8331%`) | `158983.0` – `209732.0` | `137,310` | `137,310` (`100.0%`) | `6344.989` – `8095.507` |
| `2023` | `134,962` | `134,467` (`99.6332%`) | `149387.0` – `191004.0` | `136,213` | `136,213` (`100.0%`) | `5855.903` – `7084.719` |
| `2024` | `141,555` | `141,184` (`99.7379%`) | `154683.0` – `189924.0` | `142,735` | `142,735` (`100.0%`) | `5893.646` – `7420.482` |
| `2025` | `140,733` | `140,471` (`99.8138%`) | `151764.0` – `191208.0` | `142,229` | `142,229` (`100.0%`) | `5776.862` – `7316.892` |
| `2026` | `135,348` | `133,406` (`98.5652%`) | `164715.0` – `220600.0` | `136,869` | `128,319` (`93.7532%`) | `5034.075` – `6053.939` |

## 5. Alinhamento de Pregões e Minutos (`WIN$` vs `WDO$`)

- **Pregões `WIN$`:** `1248` | **Pregões `WDO$`:** `1248` | **Em comum:** `1248` (Jaccard: **`100.0%`**).
- **Pregões exclusivos `WIN$` (`0`):** `nenhum`.
- **Pregões exclusivos `WDO$` (`0`):** `nenhum`.
- **Alinhamento minuto a minuto na janela regular comum (`09:00–18:25` BRT):** `693,009` correspondências exatas (Jaccard: **`99.5149%`**, cobertura `WIN$` por `WDO$`: `99.9786%`, cobertura `WDO$` por `WIN$`: `99.5361%`).
- **Cauda estrutural `18:26–18:30` BRT (exclusiva do `WDO$`):** `3,676` barras.
- **Pregões comuns com sobreposição `< 95%` (09:00–18:25):** `3`.

| Ano | Pregões `WIN$` | Pregões `WDO$` | Comuns | Exclusivos `WIN$` | Exclusivos `WDO$` | Jaccard (%) |
|---|---|---|---|---|---|---|
| `2021` | `8` | `8` | `8` | `—` | `—` | `100.0%` |
| `2022` | `250` | `250` | `250` | `—` | `—` | `100.0%` |
| `2023` | `248` | `248` | `248` | `—` | `—` | `100.0%` |
| `2024` | `251` | `251` | `251` | `—` | `—` | `100.0%` |
| `2025` | `250` | `250` | `250` | `—` | `—` | `100.0%` |
| `2026` | `241` | `241` | `241` | `—` | `—` | `100.0%` |

## 6. Proveniência SHA-256 (CSVs Originais e Partições Parquet)

### Arquivos CSV Brutos (Intactos)

| Símbolo | Arquivo | Tamanho (B) | Linhas | SHA-256 |
|---|---|---|---|---|
| `WIN$` | `WIN$_M1_202112200903_202612181831.csv` | `43,087,526` | `693,158` | `f2f5d21d08101659318a09f59b197c87606ff59a438828333b883bd04f7ec5a5` |
| `WDO$` | `WDO$_M1_202112200900_202612181829.csv` | `47,929,352` | `699,915` | `e354d73c09b79122ad3864b0e411628ab3073f30b9ec9565a00a1627dbc9236a` |

### Arquivos Excluídos da Ingestão M1 (Preservados Intactos na Origem)

| Arquivo | Tamanho (B) | Motivo da Exclusão | Original Preservado |
|---|---|---|---|
| `WIN$_202612031149_202612181831.csv` | `900,456,356` | `non_m1_ticks_csv_excluded_from_m1_ingestion` | `True` |
| `WIN$_M1_202112200903_202112301824.csv` | `280,637` | `split_m1_csv_subsumed_by_WIN$_M1_202112200903_202612181831.csv` | `True` |
| `WIN$_M1_202201030900_202312281824.csv` | `16,866,383` | `split_m1_csv_subsumed_by_WIN$_M1_202112200903_202612181831.csv` | `True` |
| `WIN$_M1_202401020900_202612181831.csv` | `25,940,642` | `split_m1_csv_subsumed_by_WIN$_M1_202112200903_202612181831.csv` | `True` |

### Partições Parquet Geradas

| Símbolo | Ano | Linhas | Pregões | Tamanho (B) | SHA-256 |
|---|---|---|---|---|---|
| `WIN$` | `2021` | `4,517` | `8` | `89,492` | `96e59dafddeb104cd2e4c0319becc06161659068d403551fe81756ee47ff61ee` |
| `WIN$` | `2022` | `136,043` | `250` | `2,790,872` | `2dadea2937e0ccc45bcaa90ab409602f77e630982708891d5b8d9f8d1409adae` |
| `WIN$` | `2023` | `134,962` | `248` | `2,718,809` | `d9d3d3727e5747dcbe40034d2cbf0e29232660a99429cd96b8b80a7b1d620db6` |
| `WIN$` | `2024` | `141,555` | `251` | `2,802,293` | `c945464abd0ed140e2eb8c2a8871282c3a11d7ab5c9f0b5e69940788e94c15b3` |
| `WIN$` | `2025` | `140,733` | `250` | `2,799,965` | `deda0907d4c388da5415d6f082002c00ec152a9acd3ee2c0399c5d56bc9428a8` |
| `WIN$` | `2026` | `135,348` | `241` | `2,905,059` | `6bd6d46aac59d559480098a2982c12b6303c57cf6f49075c9a327bef239f4a8c` |
| `WDO$` | `2021` | `4,559` | `8` | `89,970` | `18dafc44d386281671804c43838f63092ca79a8fee1f14b8a3f35c6d438dfe21` |
| `WDO$` | `2022` | `137,310` | `250` | `2,636,625` | `111b858240613d6f48720cd4dfe4c512c110445c18cc4655629920ee1802d983` |
| `WDO$` | `2023` | `136,213` | `248` | `2,503,775` | `27d059c94422995991f39c7e405f6e5587df3bf19161bb1ff9e533be144fab31` |
| `WDO$` | `2024` | `142,735` | `251` | `2,556,491` | `9e78484cc1055f80fd244a4bde66f73ee4177b0b94bf27ef344159ae34920c23` |
| `WDO$` | `2025` | `142,229` | `250` | `2,598,628` | `6c91b8f993d24219f4d0eedda9c4fde70cc21bfe850794d4b31559591ff2ec10` |
| `WDO$` | `2026` | `136,869` | `241` | `2,435,672` | `970b8bcf860622d22d0199ed6fa27aad99af3237dfe103768b5566eec9c91a7d` |
