# Relatório Exploratório Somente-Leitura — Regimes Intradiários e Correlação M1/M5/M15 (`WIN$` × `WDO$`, 2021–2026 ex-Holdout)

> [!IMPORTANT]
> **Governança e Proteção de Holdout (MANIFESTO_PRUMO_QUANT.md v3.1):**
> - Decisão operacional: **`AGUARDAR`** | `orders_enabled=False` | `entry_permitted=False` | `fail_closed=True` | `PRUMO_SEED=42` | `WDO.costs_validated=False` (`BLOQUEADO`).
> - **Conflito de Holdout Resolvido (Protocolo `AGENTS.md`):** o acervo completo em `data/parquet/m1/` possui `1248` pregões comuns, dos quais **`67`** caem nas faixas seladas de Holdout/Embargo (`2026-01-07..2026-03-13` e `>= 2026-11-19`). Todos esses pregões foram **excluídos na cláusula `WHERE` do DuckDB antes de qualquer métrica**, analisando-se estritamente **`1181` pregões comuns fora do Holdout** (`2021-12-20` → `2026-11-18`), com **`0` barras de Holdout tocadas**.
> - **Escala / Rolagem (`adjusted_continuous`):** todos os cálculos usam **exclusivamente retornos logarítmicos intradia `ln(close_t/close_{t-1})` e range percentual `(high-low)/open`** dentro do mesmo pregão. Nenhum preço retroativo bruto foi usado para tick, slippage ou simulação financeira.

## 1. Resumo Executivo e Orçamento Computacional

| Indicador | Valor |
|---|---|
| Pregões comuns no acervo (`2021–2026`) | `1248` |
| Pregões excluídos por Holdout/Embargo | `67` (`2026-01-07..2026-03-13` e `>= 2026-11-19`) |
| Pregões analisados (ex-Holdout) | **`1181`** (`2021-12-20` → `2026-11-18`) |
| Pico de volatilidade realizada 30 min (`WIN$`) | `10:30-11:00` (`34.12 bps`, `10.36%` do volume) |
| Vale de volatilidade realizada 30 min (`WIN$`) | `18:00-18:25` (`13.52 bps`, `0.86%` do volume) |
| Pico de volatilidade realizada 30 min (`WDO$`) | `09:00-09:30` (`27.19 bps`, `10.06%` do volume) |
| Vale de volatilidade realizada 30 min (`WDO$`) | `18:00-18:25` (`10.21 bps`, `0.82%` do volume) |
| Correlação global `WIN$` × `WDO$` (`M1` / `M5` / `M15`) | **`-0.4623`** / **`-0.49565`** / **`-0.51599`** |
| DuckDB / RAM RSS Pico | `memory_limit='1GB'`, `threads=2`, RSS pico **`56.72 MB`** (`<< 2560 MB`) |

## 2. Perfil Intradiário por Faixa de 30 Minutos (`09:00–18:25` BRT, ex-Holdout)

Volatilidade realizada média por bloco de 30 min (`sqrt(sum(r_1m^2))` em bps), range médio de barra M1 em `%` (`(H-L)/O × 100`) e volume médio por minuto (`vol` contratos):

| Faixa BRT | `WIN$` RV 30m (bps) | `WIN$` Range M1 (%) | `WIN$` Vol/min | `WIN$` % Vol Dia | `WDO$` RV 30m (bps) | `WDO$` Range M1 (%) | `WDO$` Vol/min | `WDO$` % Vol Dia |
|---|---|---|---|---|---|---|---|---|
| `09:00-09:30` | `31.12` | `0.0913%` | `38,989.2` | `7.24%` | `27.19` | `0.0809%` | `9,770.2` | `10.06%` |
| `09:30-10:00` | `22.92` | `0.0672%` | `33,615.8` | `6.32%` | `25.15` | `0.0715%` | `9,436.2` | `9.75%` |
| `10:00-10:30` | `32.69` | `0.0950%` | `53,679.1` | `10.10%` | `22.57` | `0.0660%` | `9,081.6` | `9.39%` |
| `10:30-11:00` | `34.12` | `0.0998%` | `54,998.7` | `10.36%` | `22.72` | `0.0672%` | `8,820.2` | `9.12%` |
| `11:00-11:30` | `28.56` | `0.0833%` | `43,611.2` | `8.22%` | `21.33` | `0.0620%` | `8,043.2` | `8.31%` |
| `11:30-12:00` | `26.47` | `0.0782%` | `40,066.6` | `7.55%` | `19.70` | `0.0584%` | `7,109.1` | `7.35%` |
| `12:00-12:30` | `22.91` | `0.0672%` | `31,549.9` | `5.95%` | `18.17` | `0.0530%` | `6,197.3` | `6.41%` |
| `12:30-13:00` | `19.12` | `0.0570%` | `24,853.2` | `4.69%` | `15.89` | `0.0464%` | `4,542.7` | `4.70%` |
| `13:00-13:30` | `17.28` | `0.0515%` | `22,286.2` | `4.22%` | `14.59` | `0.0431%` | `4,247.8` | `4.41%` |
| `13:30-14:00` | `16.96` | `0.0497%` | `22,025.6` | `4.17%` | `13.87` | `0.0401%` | `3,538.7` | `3.67%` |
| `14:00-14:30` | `17.38` | `0.0509%` | `23,062.7` | `4.36%` | `14.30` | `0.0412%` | `3,790.8` | `3.93%` |
| `14:30-15:00` | `17.10` | `0.0503%` | `22,917.3` | `4.34%` | `14.06` | `0.0408%` | `3,752.2` | `3.89%` |
| `15:00-15:30` | `17.63` | `0.0521%` | `23,665.7` | `4.48%` | `14.59` | `0.0422%` | `3,911.5` | `4.06%` |
| `15:30-16:00` | `17.05` | `0.0503%` | `22,550.0` | `4.27%` | `13.98` | `0.0410%` | `3,896.2` | `4.04%` |
| `16:00-16:30` | `16.48` | `0.0487%` | `21,373.1` | `4.04%` | `11.80` | `0.0352%` | `3,050.5` | `3.17%` |
| `16:30-17:00` | `16.65` | `0.0489%` | `21,205.5` | `4.01%` | `11.06` | `0.0326%` | `2,676.1` | `2.78%` |
| `17:00-17:30` | `14.98` | `0.0432%` | `15,121.8` | `2.86%` | `10.82` | `0.0312%` | `2,187.6` | `2.27%` |
| `17:30-18:00` | `13.88` | `0.0410%` | `10,930.2` | `1.97%` | `11.37` | `0.0328%` | `1,815.0` | `1.88%` |
| `18:00-18:25` | `13.52` | `0.0430%` | `7,544.7` | `0.86%` | `10.21` | `0.0324%` | `1,261.9` | `0.82%` |

## 3. Correlação de Retornos Logarítmicos `WIN$` × `WDO$` (`M1`, `M5`, `M15` — ex-Holdout)

### 3.1. Correlação Global e Rolling (20 e 60 Pregões)

| Timeframe | Obs. Pareadas | Correlação Global (`r`) | `t-stat` | Rolling 20d Mediana (`P10`–`P90`) | Rolling 20d Min / Max | Rolling 60d Mediana (`P10`–`P90`) | Rolling 60d Min / Max | % Janelas 60d `< 0` |
|---|---|---|---|---|---|---|---|---|
| **`M1`** | `654,262` | **`-0.4623`** | `-421.702` | `-0.45434` (`-0.55753` .. `-0.37208`) | `-0.62088` / `-0.29426` | `-0.46035` (`-0.544` .. `-0.39406`) | `-0.57759` / `-0.35051` | `100.0%` |
| **`M5`** | `130,029` | **`-0.49565`** | `-205.786` | `-0.49243` (`-0.59806` .. `-0.40394`) | `-0.66327` / `-0.28764` | `-0.49669` (`-0.57646` .. `-0.4251`) | `-0.62903` / `-0.38102` | `100.0%` |
| **`M15`** | `42,955` | **`-0.51599`** | `-124.842` | `-0.51179` (`-0.61556` .. `-0.39992`) | `-0.72425` / `-0.26151` | `-0.51419` (`-0.59455` .. `-0.42684`) | `-0.63251` / `-0.37928` | `100.0%` |

### 3.2. Correlação Anual (`2021–2026` ex-Holdout)

| Ano | Pregões Analisados | `M1` `r` (`n`) | `M5` `r` (`n`) | `M15` `r` (`n`) | Observação |
|---|---|---|---|---|---|
| `2021` | `8` | `-0.32428` (`4,509`) | `-0.29481` (`896`) | `-0.28104` (`296`) | dez/2021 (8 pregões) |
| `2022` | `250` | `-0.47288` (`135,771`) | `-0.50465` (`26,966`) | `-0.51471` (`8,906`) | ano completo |
| `2023` | `248` | `-0.47671` (`134,708`) | `-0.51057` (`26,749`) | `-0.50031` (`8,834`) | ano completo |
| `2024` | `251` | `-0.48881` (`141,214`) | `-0.51403` (`28,052`) | `-0.52114` (`9,268`) | ano completo |
| `2025` | `250` | `-0.42378` (`140,453`) | `-0.4739` (`27,925`) | `-0.51534` (`9,227`) | ano completo |
| `2026` | `174` | `-0.4714` (`97,607`) | `-0.50005` (`19,441`) | `-0.57995` (`6,424`) | ex-Holdout (exclui 2026-01-07..03-13 e >= 2026-11-19) |

## 4. Diagnóstico dos 3 Pregões com Sobreposição `< 95%` (`2024-09-27`, `2025-06-03`, `2025-08-21`)

Todos os 3 pregões pertencem a `2024–2025` (100% fora das faixas seladas de Holdout):

### Pregão `2024-09-27` — Sobreposição `90.62%` (Ativo afetado: `WDO$`)
- **Barras `09:00–18:25` BRT:** `WIN$` = `565` (`09:00`–`18:24`), `WDO$` = `512` (`09:00`–`17:31`), em comum = `512`.
- **Minutos ausentes enquanto o par negociava:** `WIN$` = `0` min | `WDO$` = `53` min | Ambos ausentes na grade `09:00–18:25` = `1` min.
- **Janelas ausentes em `WDO$`:** `17:32–18:24` (53 min, retorno log na lacuna: `None%`).
- **Janelas ausentes simultaneamente em ambos:** `18:25–18:25` (1 min).
- **Impacto prático:** Lacuna concentrada em WDO$ (maior bloco ausente: 53 min) enquanto o par contraparte seguiu negociando normalmente. Em estratégias cross-asset (WIN$/WDO$) ou janelas móveis intradia (M5/M15/ATR), gera dessincronização temporal e salto artificial se interpolado; pela política fail-closed (`block_sessions_with_gaps=true` em config/params.yaml), este pregão deve ser colocado em quarentena/bloqueado em backtests de pesquisa cross-asset e nunca interpolado com preços sintéticos.

### Pregão `2025-06-03` — Sobreposição `90.64%` (Ativo afetado: `WIN$`)
- **Barras `09:00–18:25` BRT:** `WIN$` = `513` (`09:00`–`18:24`), `WDO$` = `566` (`09:00`–`18:25`), em comum = `513`.
- **Minutos ausentes enquanto o par negociava:** `WIN$` = `53` min | `WDO$` = `0` min | Ambos ausentes na grade `09:00–18:25` = `0` min.
- **Janelas ausentes em `WIN$`:** `09:04–09:55` (52 min, retorno log na lacuna: `-0.1163%`), `18:25–18:25` (1 min, retorno log na lacuna: `None%`).
- **Impacto prático:** Lacuna concentrada em WIN$ (maior bloco ausente: 52 min) enquanto o par contraparte seguiu negociando normalmente. Em estratégias cross-asset (WIN$/WDO$) ou janelas móveis intradia (M5/M15/ATR), gera dessincronização temporal e salto artificial se interpolado; pela política fail-closed (`block_sessions_with_gaps=true` em config/params.yaml), este pregão deve ser colocado em quarentena/bloqueado em backtests de pesquisa cross-asset e nunca interpolado com preços sintéticos.

### Pregão `2025-08-21` — Sobreposição `86.75%` (Ativo afetado: `WIN$`)
- **Barras `09:00–18:25` BRT:** `WIN$` = `491` (`09:00`–`18:24`), `WDO$` = `566` (`09:00`–`18:25`), em comum = `491`.
- **Minutos ausentes enquanto o par negociava:** `WIN$` = `75` min | `WDO$` = `0` min | Ambos ausentes na grade `09:00–18:25` = `0` min.
- **Janelas ausentes em `WIN$`:** `09:17–10:25` (69 min, retorno log na lacuna: `0.8832%`), `10:27–10:29` (3 min, retorno log na lacuna: `-0.9604%`), `10:31–10:32` (2 min, retorno log na lacuna: `0.5272%`), `18:25–18:25` (1 min, retorno log na lacuna: `None%`).
- **Impacto prático:** Lacuna concentrada em WIN$ (maior bloco ausente: 69 min) enquanto o par contraparte seguiu negociando normalmente. Em estratégias cross-asset (WIN$/WDO$) ou janelas móveis intradia (M5/M15/ATR), gera dessincronização temporal e salto artificial se interpolado; pela política fail-closed (`block_sessions_with_gaps=true` em config/params.yaml), este pregão deve ser colocado em quarentena/bloqueado em backtests de pesquisa cross-asset e nunca interpolado com preços sintéticos.
