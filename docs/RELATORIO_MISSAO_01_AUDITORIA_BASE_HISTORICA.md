# MISSÃO 01 — Relatório Técnico de Auditoria e Preparação da Base Histórica do PRUMO QUANT

- **Data de geração:** 2026-12-19 (BRT)
- **Branch:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f4611927dc6a1dd472123780233a8cd1f087`; sem push)
- **Seed determinística:** `PRUMO_SEED=42` / `PYTHONHASHSEED=42`
- **Travas permanentes:** `orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `WDO.costs_validated=false` (`BLOQUEADO`)
- **Decisão operacional:** **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`**
- **Escopo da missão:** exclusivamente auditoria e preparação de dados (zero pesquisa de alpha, zero grid search, zero criação de estratégias/indicadores, zero sobrescrita dos CSVs originais).
- **Script de diagnóstico isolado:** `research/mission01_data_audit/audit_historical_base.py`
- **Artefato JSON auditável:** `research/mission01_data_audit/mission01_historical_audit_seed42.json`

---

## Veredito Executivo (Sem Aprovação Irrestrita)

> **A base histórica local NÃO está aprovada de forma irrestrita para pesquisa/validação final de alpha.**
>
> - **Apta condicionalmente:** apenas a camada M1 consolidada do MT5 (`WIN$_M1_202112200903_202612181831.csv` → já convertida em `data/parquet/m1/WIN$/`) para **análises em retornos percentuais/log (bps) estritamente ex-Holdout**, aplicando filtro de pregão regular (`09:00–18:25` BRT) e quarentena dos 3 pregões com gap.
> - **Bloqueada / Inapta para:**
>   1. **Simulação fiel de tick, spread ou slippage sobre preços retroativos brutos** (`99,52%` das barras `WIN$` e `98,78%` das barras `WDO$` estão fora da grade oficial B3 por retro-ajuste multiplicativo sem preço bruto nem fator de rolagem por barra — Manifesto v3.1, Seção 5.1);
>   2. **Qualquer uso operacional ou validação de `WDO`** (`costs_validated=false` + divergência `R$ 1,15` vs. `R$ 1,20/lado`);
>   3. **Consolidação direta entre origens distintas** (`MT5 WIN$/WDO$` vs. `ProfitChart WINFUT_F_0/WDOFUT_F_0` vs. `MT5 WIN$N` não ajustado) — comprovadamente incompatíveis em nível de preço por divergência de data-base de rolagem;
>   4. **Descoberta/otimização sobre o arquivo de ticks de `858,74 MiB`** (`WIN$_202612031149_202612181831.csv`) — `10` de seus `12` pregões (`2026-12-03..2026-12-16`) estão integralmente dentro do Holdout selado `expanded_m1_win` (`2026-11-24..2026-12-16`), além de ser um tape *trade-only* sem cotações Bid/Ask (`0` Bid, `0` Ask).

---

## 1. Inventário Completo dos Arquivos Externos (`C:\Users\msimc\Desktop\dados hist`)

Total inventariado em modo somente leitura: **`15` arquivos CSV**, **`1.065.864.455` bytes (`1.016,488 MiB`)**. Nenhum arquivo foi movido, alterado ou sobrescrito.

| # | Arquivo | Tamanho (MiB) | Origem | Enc. / Delim. | Gran. | Ordem | Linhas válidas | Cobertura real | Pregões | Off-Tick (%) | Holdout (`def` / `exp`) | SHA-256 (12 chars) |
| ---: | --- | ---: | --- | --- | :---: | --- | ---: | --- | ---: | ---: | :---: | --- |
| 1 | `WIN$_M1_202112200903_202612181831.csv` | `41,091` | MT5 OHLCV | `utf-8` / `\t` | `M1` | Asc | `693.158` | `2021-12-20..2026-12-18` | `1.248` | `99,5233%` | Sim / Sim | `f2f5d21d0810` |
| 2 | `WDO$_M1_202112200900_202612181829.csv` | `45,709` | MT5 OHLCV | `utf-8` / `\t` | `M1` | Asc | `699.915` | `2021-12-20..2026-12-18` | `1.248` | `98,7784%` | Sim / Sim | `e354d73c09b7` |
| 3 | `WIN$_M1_202112200903_202112301824.csv` | `0,268` | MT5 OHLCV | `utf-8` / `\t` | `M1` | Asc | `4.517` | `2021-12-20..2021-12-30` | `8` | `99,8450%` | Não / Não | `ff672a2941e2` |
| 4 | `WIN$_M1_202201030900_202312281824.csv` | `16,085` | MT5 OHLCV | `utf-8` / `\t` | `M1` | Asc | `271.005` | `2022-01-03..2023-12-28` | `498` | `99,7336%` | Não / Não | `13dc7e10cf6b` |
| 5 | `WIN$_M1_202401020900_202612181831.csv` | `24,739` | MT5 OHLCV | `utf-8` / `\t` | `M1` | Asc | `417.636` | `2024-01-02..2026-12-18` | `742` | `99,3834%` | Sim / Sim | `c69d9f8a580a` |
| 6 | `WIN$_202612031149_202612181831.csv` | `858,742` | MT5 Ticks | `utf-8` / `\t` | `TICK_MS` | Asc | `18.652.827` | `2026-12-03..2026-12-18` | `12` | `0,0000%` | Não / **Sim** | `f60e21cabac0` |
| 7 | `WINFUT_F_0_1min_06-12-2024_06-12-2026.csv` | `7,802` | ProfitChart | `cp1252` / `;` | `M1` | **Desc** | `100.000` | `2026-03-20..2026-12-04` | `178` | `79,4980%` | Não / Sim | `588e769c93bb` |
| 8 | `WDOFUT_F_0_1min_06-12-2024_06-12-2026.csv` | `8,340` | ProfitChart | `cp1252` / `;` | `M1` | **Desc** | `100.000` | `2026-03-24..2026-12-04` | `176` | `97,1500%` | Não / Sim | `127793e37ea5` |
| 9 | `WINFUT_F_0_5min_01-01-2022_01-01-2024.csv` | `1,394` | ProfitChart | `cp1252` / `;` | `M5` | **Desc** | `17.463` | `2023-05-09..2023-12-28` | `162` | `99,8168%` | Não / Não | `9944d9d0184f` |
| 10 | `WDOFUT_F_0_5min_01-01-2022_01-01-2024.csv` | `1,434` | ProfitChart | `cp1252` / `;` | `M5` | **Desc** | `16.718` | `2023-05-22..2023-12-28` | `153` | `100,0000%` | Não / Não | `44f023c235ea` |
| 11 | `WINFUT_F_0_5min_01-01-2024_01-01-2026.csv` | `4,500` | ProfitChart | `cp1252` / `;` | `M5` | **Desc** | `56.490` | `2024-01-02..2025-12-30` | `501` | `99,8177%` | Não / Não | `9f27335122fe` |
| 12 | `WDOFUT_F_0_5min_01-01-2024_01-01-2026.csv` | `4,887` | ProfitChart | `cp1252` / `;` | `M5` | **Desc** | `57.005` | `2024-01-02..2025-12-30` | `501` | `100,0000%` | Não / Não | `db43b15fae6d` |
| 13 | `WINFUT_F_0_5min_01-08-2025_19-03-2026.csv` | `1,420` | ProfitChart | `cp1252` / `;` | `M5` | **Desc** | `17.793` | `2025-08-01..2026-03-19` | `158` | `99,8539%` | Sim / Não | `440cb948cff0` |
| 14 | `WINFUT_F_0_Diário_06-12-2024_06-12-2026.csv` | `0,038` | ProfitChart | `cp1252` / `;` | `D1` | **Desc** | `496` | `2024-12-06..2026-12-04` | `496` | `92,7419%` | Sim / Sim | `de12ff4135c5` |
| 15 | `WDOFUT_F_0_Diário_06-12-2024_06-12-2026.csv` | `0,041` | ProfitChart | `cp1252` / `;` | `D1` | **Desc** | `496` | `2024-12-06..2026-12-04` | `496` | `98,9919%` | Sim / Sim | `2caea7cd7eaa` |

---

## 2. Identificação Forense de Cabeçalhos, Granularidade, Timezone e do Arquivo de `858,74 MiB`

### 2.1 Três esquemas distintos na pasta `dados hist`
1. **MT5 OHLCV (`5` arquivos):** `<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>` — UTF-8/ASCII, delimitador `\t`, decimal `.`, data `YYYY.MM.DD`, ordem crescente, relógio local ingênuo B3 (`America/Sao_Paulo`, sem offset). `<VOL>` = contratos; `<TICKVOL>` = contagem de ticks.
2. **ProfitChart / Nelogica (`9` arquivos):** `Ativo;Data;Hora;Abertura;Máximo;Mínimo;Fechamento;Volume;Quantidade` (e sem `Hora` nos arquivos `Diário`) — encoding **`cp1252`**, delimitador `;`, datas `DD/MM/YYYY`, formato numérico **PT-BR** (milhar `.`, decimal `,`), **ordem cronológica reversa** (mais recente primeiro), relógio local ingênuo B3. Atenção semântica: `Volume` é **volume financeiro em R$**, enquanto `Quantidade` é o número de contratos (equivalente ao `<VOL>` do MT5).
3. **MT5 Ticks (`WIN$_202612031149_202612181831.csv` — `858,742 MiB`):** `<DATE>\t<TIME>\t<BID>\t<ASK>\t<LAST>\t<VOLUME>\t<FLAGS>` — **granularidade de tick em milissegundos (`HH:MM:SS.mmm`)**.

### 2.2 Diagnóstico completo do arquivo `WIN$_202612031149_202612181831.csv` (`858,742 MiB`)
Auditado em passagem única vetorizada via PyArrow CSV streaming (`8 MiB/bloco`, `52,794s`, `16,27 MiB/s`):
- **Total de linhas:** **`18.652.827`** (`100%` válidas, `0` inválidas, `0` regressões de timestamp, `0` preços `<= 0`).
- **Duplicatas consecutivas exatas (mesmo `ms`, preço, volume e flag):** **`45.358` ocorrências (`0,2432%`)** — comportamento típico de múltiplos negócios parciais executados no mesmo milissegundo no motor da B3 com mesmo lote; **não deduplicar** sem `trade_id`/sequência sob risco de subestimar volume real.
- **Natureza do dado (achado ALTO):** **`has_last = 18.652.827` (`100%`)**, **`has_bid = 0`**, **`has_ask = 0`**, **`flags = {'56': 18.652.827}`** (`100%` *trade-only*). **Não há cotações Bid/Ask (BBO) nem DOM** — impossível medir spread bid-ask real a partir deste arquivo.
- **Grade oficial de tick (`5 pts`):** **`0` ticks fora da grade (`0,0000%`)** — preços brutos reais na janela de 12 pregões (`2026-12-03 11:49:33.749` a `2026-12-18 18:31:27.313`, com `491` ticks pós-fechamento regular `> 18:25:00` BRT).
- **Cobertura por pregão e Holdout (achado CRÍTICO):** o primeiro pregão (`2026-12-03`) inicia às `11:49:33.749` (parcial), e **10 dos 12 pregões (`2026-12-03..2026-12-16`) estão integralmente dentro do Holdout selado `expanded_m1_win` (`2026-11-24..2026-12-16`)**.

---

## 3. Qualidade, Duplicidades, Lacunas e Truncamentos Silenciosos

- **Integridade sintática dos 15 CSVs:** `0` linhas inválidas, `0` timestamps duplicados intra-arquivo, `0` violações OHLC (`high < max(O,C)` ou `low > min(O,C)`), `0` volumes negativos.
- **Truncamentos silenciosos nos arquivos ProfitChart (achado ALTO):**
  - `WINFUT_F_0_1min_06-12-2024_06-12-2026.csv` e `WDOFUT_F_0_1min_06-12-2024_06-12-2026.csv` anunciam 2 anos (`2024..2026`) no nome, mas bateram no **teto de `100.000` linhas** do ProfitChart, iniciando apenas em **`2026-03-20` (`WIN`)** e **`2026-03-24` (`WDO`)** (~15 meses perdidos silenciosamente).
  - `WINFUT_F_0_5min_01-01-2022_01-01-2024.csv` inicia apenas em **`2023-05-09`** (`17.463` barras) e `WDOFUT_F_0_5min_01-01-2022_01-01-2024.csv` apenas em **`2023-05-22`** (`16.718` barras) — **todo o ano de 2022 e jan–abr/2023 estão ausentes**.
- **Lacunas intradiárias e barras fora do pregão regular:**
  - `WIN$_M1_202112200903_202612181831.csv`: `1` barra pós-fechamento (`2026-12-18 18:31:00`), `7` pregões incompletos (`< 90%` da mediana `565` barras/pregão), `2` gaps intradiários `> 30 min` (máximo `70,0 min` — pregões com falha/pausa na B3/feed; já em quarentena nos Ciclos 72–78: `2024-09-27`, `2025-06-03`, `2025-08-21`).
  - `WDO$_M1_202112200900_202612181829.csv`: `0` barras fora do pregão regular (`09:00–18:30`), `7` pregões incompletos (`< 90%` da mediana `570`), gap intradiário máximo `15,0 min`.

---

## 4. Overlaps Entre Arquivos e Risco de Duplicação

Foram identificados **`27` pares com sobreposição temporal** dentro de `dados hist/`:
- **Duplicação 100% comprovada (achado ALTO):** a união dos 3 fragmentos `WIN$_M1` (`20211220..20211230` [`4.517`] + `20220103..20231228` [`271.005`] + `20240102..20261218` [`417.636`] = **`693.158` linhas**) é **idêntica linha a linha** ao consolidado `WIN$_M1_202112200903_202612181831.csv` (**SHA-256 do corpo = `ca01cb2a9baa781cf6865ecc24d19005fb6ce840a92be1dee2c11f4dbba134e9`**). Ingerir os 4 arquivos juntos duplicaria 100% do histórico `WIN` M1.
- **Overlap entre exports M5 do ProfitChart (`152` dias corridos, `2025-08-01..2025-12-30`):** `WINFUT_F_0_5min_01-01-2024_01-01-2026.csv` × `WINFUT_F_0_5min_01-08-2025_19-03-2026.csv` possuem **`11.852` barras M5 comuns** com **`100,0%` de igualdade exata** (`diff = 0.0`, `ratio = 1.0`) por terem sido exportados antes da rolagem de `2026-12-16`; além disso, `WINFUT_F_0_5min_01-08-2025_19-03-2026.csv` em `dados hist/` é **idêntico byte a byte** (`SHA-256 = 440cb948cff0c47d6f7b3cd22670d0a971a0c9fe698f9960b8f1923ba8a7add8`) à cópia já existente em `data/raw/WINFUT_F_0_5min_01-08-2025_19-03-2026.csv`.
- **Overlaps críticos entre origens distintas na mesma granularidade (`M1`):** `MT5 WIN$ M1` × `ProfitChart WINFUT_F_0 M1` (`260` dias, `2026-03-20..2026-12-04`) e `MT5 WDO$ M1` × `ProfitChart WDOFUT_F_0 M1` (`256` dias, `2026-03-24..2026-12-04`).

---

## 5. Rollover, Continuidade e Compatibilidade Entre Fontes (Estritamente Ex-Holdout)

Todas as comparações abaixo foram executadas **exclusivamente em janelas ex-Holdout** (`0` barras de Holdout tocadas):

| Comparação (ex-Holdout) | Barras comuns | Match exato de preço | Dif. média abs. | Razão de preço (`A / B`) | Correlação log-retorno intradiário | Erro máx. retorno (bps) | Compatível p/ merge direto? |
| --- | ---: | ---: | ---: | --- | ---: | ---: | :---: |
| MT5 `WIN$` M1 vs. ProfitChart `WINFUT_F_0` M1 (`2026-06..08`) | `36.401` | `0,00%` | `3.312,48 pts` | `1,018243..1,018254` | `0,999973` | `0,1027` | **NÃO** |
| MT5 `WDO$` M1 vs. ProfitChart `WDOFUT_F_0` M1 (`2026-06..08`) | `36.837` | `92,39%` | `0,0001 pt` | `1,000000` | `1,000000` | `0,0019` | **NÃO** *(esquemas/arredondamento e risco de rolagem futura)* |
| MT5 `WIN$` M1 (ajust.) vs. Repo `WIN$N` (não ajust.) pré-`2026-10-14` | `25.059` | `0,00%` | `7.624,11 pts` | `1,040267..1,061597` | `0,999991` | `0,0559` | **NÃO** |
| MT5 `WIN$` M1 (ajust.) vs. Repo `WIN$N` (não ajust.) pós-`2026-10-14` | `12.979` | `0,00%` | `3.346,23 pts` | `1,018246..1,018252` | `0,999990` | `0,0582` | **NÃO** |
| ProfitChart `WINFUT` M5 (`2026-12-07`) vs. (`2026-12-12`) (`2025-08..12`) | `11.852` | `100,00%` | `0,0000 pts` | `1,000000` | `1,000000` | `0,0000` | Sim *(mesma origem/baseline)* |

**Conclusão técnica sobre rollover e vieses:**
1. Tanto o MT5 (`WIN$`/`WDO$`) quanto o ProfitChart (`F_0`) aplicam **retro-ajuste multiplicativo** (razão constante entre datas de rolagem: `~1,01825×` para a rolagem `WINZ26 → WING27` de `2026-12-16` e `~1,0403–1,0616×` acumulando rolagens anteriores).
2. O ajuste multiplicativo **preserva retornos percentuais/log intradiários** (`r >= 0,99997`, diferença máxima `<= 0,10 bps` por arredondamento inteiro), mas **invalida preços retroativos absolutos para tick size, pontos fixos, stops em pontos e slippage** (violando Manifesto Seção 5.1 se usado como preço bruto).
3. **Exportações de datas separadas por uma rolagem mudam todo o histórico retroativo** (caso comprovado entre `ProfitChart 2026-12-06` e `MT5 2026-12-19`, defasados em `~3.312 pts` no `WIN`). **Consolidar origens distintas ou snapshots de datas-base diferentes é estritamente proibido.**

---

## 6. Comparação com as Bases Atualmente Usadas pelo Prumo

| Base existente no repositório (`C:\Projetos\prumo\data\`) | Linhas | Tamanho | Cobertura | Relação com `dados hist/` |
| --- | ---: | ---: | --- | --- |
| `data/parquet/m1/WIN$` (`6` parquets anuais, Ciclo 71) | `693.158` | `14,11 MB` | `2021-12-20..2026-12-18` | Derivado canônico de `WIN$_M1_202112200903_202612181831.csv` (ZSTD, `0` perdas). |
| `data/parquet/m1/WDO$` (`6` parquets anuais, Ciclo 71) | `699.915` | `12,82 MB` | `2021-12-20..2026-12-18` | Derivado canônico de `WDO$_M1_202112200900_202612181829.csv` (`WDO` bloqueado). |
| `data/mt5_raw/win_m1_partitioned` (`5` parquets mensais, Ciclo 66B) | `50.023` (`48.356` limpas) | `892 KB` | `2026-08-07..2026-12-16` | `WIN$N` **não ajustado** via API MT5 (possui flags `session_blocked` em `2026-10-05`, `2026-10-26`, `2026-11-27`). Incompatível em nível com `WIN$` ajustado. |
| `data/mt5_raw/{WINZ26,WING27,WDOF27}.parquet` | `46.456` / `23.384` / `16.439` | `1,92 MB` | Final de 2026 | Únicos **contratos datados** reais disponíveis atualmente (curta janela histórica). |
| `data/mt5_raw/{WIN$N,WDO$N}.parquet` | `49.999` / `49.999` | `2,21 MB` | Final de 2026 | Snapshots diretos MT5 (`DEFAULT_MAX_BARS_PER_CHUNK = 49_999`). |
| `data/parquet_store/{WIN,WDO}` (`10` meses 2026) | `100.000` / `100.000` | `3,87 MB` | `2026-03..2026-12` | Derivado legado dos CSVs ProfitChart M1 truncados em `100.000` linhas. |
| `data/{WINFUT,WDOFUT}_{1min,5min_clean}.csv` | `100k` / `20k` | `14,52 MB` | Legado 2025–2026 | CSVs legados ProfitChart (superados por `data/parquet/m1/`). |

---

## 7. Limitações Empíricas de Hardware (`Intel Celeron 6305 / 8 GB RAM`)

Medições empíricas realizadas durante esta auditoria no equipamento alvo:
- **Processamento total dos 15 CSVs (`1.016,488 MiB`) + comparações cruzadas + auditoria do repositório:** `160,527s` no total.
- **Memória RAM medida (`hardware_budget.get_process_rss_mb()`):** **RSS atual = `133,08 MB`**, **RSS de pico = `188,44 MB`** (`7,36%` do teto constitucional de `2.560 MB`).
- **Lições empíricas comprovadas para o Celeron 6305:**
  1. `pandas.read_csv()` / carregamento integral do arquivo de ticks de `858,74 MiB` em RAM é inviável (estoura o teto de `2,5 GB` RSS).
  2. Queries DuckDB com `WINDOW LAG(...) ORDER BY rn` em 4 passagens sobre `18,65M` linhas sob `memory_limit='1GB'` provocam *disk spill* (`> 90s`).
  3. **Padrão vencedor comprovado:** leitura em **passagem única vetorizada via PyArrow CSV streaming (`8 MiB/bloco`)** processou os `18.652.827` ticks em **`52,794s` (`16,27 MiB/s`)** mantendo o pico do processo em **`188,44 MB`**, e leitura de Parquets particionados via DuckDB (`memory_limit='1GB'`, `threads=2`) mantém RSS entre **`48–95 MB`**.

---

## 8. Lista Classificada de Problemas Encontrados (`13` achados verificados)

| ID | Severidade | Problema | Evidência verificada |
| --- | :---: | --- | --- |
| **F-01** | **CRÍTICO** | Séries contínuas retro-ajustadas sem preço bruto nem fator de rolagem por barra | `99,52%` (`WIN$` M1), `98,78%` (`WDO$` M1) e `79,5%–100%` (ProfitChart) fora da grade oficial B3. Impede simulação de tick/slippage em preço bruto (Manifesto Seção 5.1). |
| **F-02** | **CRÍTICO** | Incompatibilidade de preço entre fontes distintas e datas-base de rolagem | `WIN$` MT5 vs. `WINFUT_F_0` ProfitChart diferem em `3.312,48 pts` (`ratio 1,01825×`); `WIN$` vs. `WIN$N` diferem até `10.686 pts` (`ratio 1,0403–1,0616×`). Proibido merge direto. |
| **F-03** | **CRÍTICO** | Sobreposição integral do arquivo de ticks (`858,74 MiB`) com o Holdout selado | `10` de `12` pregões (`2026-12-03..2026-12-16`) estão dentro do Holdout `expanded_m1_win` (`2026-11-24..2026-12-16`). Vedado para descoberta/otimização. |
| **F-04** | **CRÍTICO** | `WDO` bloqueado constitucionalmente (`costs_validated=false`) | Divergência `R$ 1,15` vs. `R$ 1,20/lado` sem nota SINACOR real; qualquer validação/operação permanece em `BLOQUEADO`/`AGUARDAR`. |
| **F-05** | **ALTO** | Duplicação 100% entre `WIN$_M1` consolidado e os 3 fragmentos divididos | União dos 3 splits = `693.158` linhas, SHA-256 de corpo idêntico (`ca01cb2a...`). Risco de duplicação 2× em ingestão por glob amplo. |
| **F-06** | **ALTO** | Arquivos OHLCV contêm pregões de Holdout e Embargo selados | `8` arquivos OHLCV cruzam `2026-01-07..2026-03-13` (`default`) e/ou `2026-11-19..2026-12-16` (`expanded_m1_win`). Exige filtragem SQL/DuckDB + `holdout_guard`. |
| **F-07** | **ALTO** | CSVs ProfitChart em ordem reversa, `cp1252`, decimais PT-BR e `Volume` financeiro | `9` arquivos em ordem decrescente com `;`, `DD/MM/YYYY`, milhar `.` / decimal `,` e `Volume` em R$ (não contratos). |
| **F-08** | **ALTO** | Truncamento silencioso nos exports ProfitChart (`100.000` linhas em M1 e ausência de 2022 em M5) | `WINFUT/WDOFUT 1min` perdem ~15 meses; `5min 2022–2024` só iniciam em maio/2023. |
| **F-09** | **ALTO** | Arquivo de ticks `WIN$` (`858,74 MiB`) sem Bid/Ask (`FLAGS=56` *trade-only*) | `0` registros com `<BID>` ou `<ASK>` em `18.652.827` linhas; não mede spread nem DOM. |
| **F-10** | **MÉDIO** | Ausência de offset de fuso horário explícito nos 15 CSVs brutos | Todos usam relógio local ingênuo B3 (`America/Sao_Paulo`, `-03:00`). Exige normalização explícita na ingestão. |
| **F-11** | **MÉDIO** | Barras/ticks pós-fechamento regular e pregões parciais/com gap | `1` barra `18:31` no `WIN$` M1, `491` ticks `>18:25` no tape, `7` pregões `<90%` da mediana e `3` pregões com gap WIN×WDO (`2024-09-27`, `2025-06-03`, `2025-08-21`). |
| **F-12** | **MÉDIO** | Limitações de CPU/RAM do Celeron 6305 para leituras não-streaming | Exige PyArrow streaming (`8 MiB/bloco`) para arquivos grandes e DuckDB `memory_limit='1GB'`, `threads=2` para Parquets particionados. |
| **F-13** | **BAIXO** | Cópia idêntica de `WINFUT_F_0_5min_01-08-2025_19-03-2026.csv` em `dados hist/` e `data/raw/` | SHA-256 idêntico (`440cb948cff0...`); evitar dupla contagem no inventário. |

---

## 9. Plano Mínimo de Preparação e Pipeline Incremental, Idempotente e Auditável

1. **Segregação rígida por namespace (nunca misturar origens):**
   - `bronze` (imutável): manter os 15 CSVs originais intactos fora do Git, indexados por `source_sha256`.
   - `silver` (Parquet ZSTD particionado por ano):
     - `data/parquet/mt5/adjusted_continuous/m1/{WIN$,WDO$}/year=YYYY/data.parquet` (já materializado em `data/parquet/m1/` no Ciclo 71 exclusivamente a partir dos 2 CSVs consolidados MT5, rejeitando os 3 splits redundantes por catálogo de SHA-256).
     - `data/parquet/mt5/unadjusted/m1/WIN$N/year=YYYY/month=MM/data.parquet` (já materializado em `data/mt5_raw/win_m1_partitioned`, separado do ajustado).
     - `data/parquet/profitchart/...` (**opcional e isolado**, jamais mesclado ao MT5, registrando obrigatoriamente `export_baseline_date` no manifesto).
     - `WIN$_202612031149_202612181831.csv`: mantido em **quarentena fora da camada M1** (bloqueado por `holdout_guard`).
2. **Idempotência e incrementalidade:**
   - Chave primária lógica: `(origin, series_type, granularity, symbol, timestamp_utc)`.
   - Antes de ingerir qualquer arquivo novo, verificar `source_sha256` e `export_baseline_date` no `manifest.json`: se o `source_sha256` já existir, *no-op*; se `series_type == adjusted_continuous` e `export_baseline_date` cruzar uma data de rolagem B3 em relação à partição existente, **falhar fechado (`ValueError`)** em vez de anexar incrementalmente preços com fatores de ajuste incompatíveis.
3. **Limpeza determinística e quarentena:**
   - Atribuir `America/Sao_Paulo` (`-03:00`) → converter para UTC + manter `session_date` BRT; filtrar pregão regular (`WIN 09:00–18:25`, `WDO 09:00–18:30`); marcar `session_blocked=true` nos pregões com gap (`2024-09-27`, `2025-06-03`, `2025-08-21` no M1 ajustado; `2026-10-05`, `2026-10-26`, `2026-11-27` no `WIN$N` não ajustado).
4. **Pré-requisitos pendentes antes de qualquer pesquisa futura com execução fiel:**
   - **Para simulação de tick/slippage (Manifesto Seção 5.1):** coletar contratos datados individuais históricos (`WING/J/M/Q/V/Z`) ou tabela explícita de fator de rolagem por barra.
   - **Para destravar `WDO` ou `WIN+rico`:** reconciliar nota SINACOR real via `scripts/audit_broker_note.py` + atualizar perfis + aditivo constitucional formal (mantendo `orders_enabled=false`).

---

## 10. Estado Final para Revisão Independente (GPT-6)

- **Base aprovada para alpha irrestrito?** **NÃO** (apenas triagem em retornos log/bps ex-Holdout sobre `WIN$` M1; sem nova pesquisa executada nesta missão).
- **Travas preservadas:** `AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`, `orders_enabled=false`, `entry_permitted=false`, `fail_closed=true`, `WDO.costs_validated=false`, `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `main` e arquivos constitucionais 100% intactos, sem push.
