# Relatório Técnico — Missão 02: Construção da Base Histórica Canônica do PRUMO QUANT

- **Projeto:** PRUMO QUANT (`C:\Projetos\prumo`)
- **Branch de desenvolvimento isolada:** `dev/quant-autonomo-v081` (`main` preservada intacta em `e863f4611927dc6a1dd472123780233a8cd1f087`; sem push)
- **Data/Horário de conclusão:** `2026-12-19 22:16 BRT` (`2026-12-20T01:16:03Z`)
- **Autoridade Constitucional:** `MANIFESTO_PRUMO_QUANT.md` **v3.1** (SHA-256 intacto), `config/params.yaml` (`prumo-params-v3.1`), `governance/policies/validation_thresholds.yaml`, `governance/policies/holdout_policy.yaml` e `config/original-parameters.json`
- **Travas Permanentes Ativas:** `PRUMO_SEED=42` | `PYTHONHASHSEED=42` | `FAIL_CLOSED=True` | `ORDERS_ENABLED=False` | `entry_permitted=False` | `WDO.costs_validated=False` (`BLOQUEADO`)
- **Decisão Operacional:** **`AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`**
- **Escopo estrito:** Engenharia de dados, governança, segregação de rollover e proteção fail-closed de holdout. **Zero pesquisa de alpha, zero grid search, zero estratégias ou indicadores novos.**
- **Status para revisão independente:** **PRONTO PARA REVISÃO INDEPENDENTE DO GPT-6 (AGUARDAR)**

---

## 1. Arquitetura Criada

Toda a infraestrutura da Missão 02 foi construída em **área isolada de pesquisa** (`research/mission02_canonical_base/`), sem alterar a lógica de produção do motor (`engine/prumo_engine/`), sem sobrescrever os 15 CSVs originais (`C:\Users\msimc\Desktop\dados hist`) e sem alterar arquivos constitucionais ou `main`:

```text
research/mission02_canonical_base/
├── canonical_pipeline.py                # Motor canônico (Entregas A, B, C, D, E)
├── canonical_catalog.json               # Catálogo auditável v1 (hashes, políticas, qualidade, rejeições)
├── holdout_access_audit.jsonl           # Trilha imutável JSONL de tentativas de leitura em Holdout/Embargo
└── canonical_store/                     # (gitignored) Partições Parquet ZSTD segregadas por origem/política
    ├── mt5/
    │   ├── adjusted_continuous/
    │   │   ├── m1/WIN/year=2021..2026/data.parquet        (DS-MT5-ADJ-M1-WIN-v1)
    │   │   └── m1/WDO/year=2021..2026/data.parquet        (DS-MT5-ADJ-M1-WDO-v1)
    │   └── unadjusted_ticks/
    │       └── tick_ms/WIN/date=2026-12-03..18/data.parquet (DS-MT5-RAW-TICKS-WIN-v1)
    └── profitchart/
        └── adjusted_continuous/
            ├── m5/WIN/year=2024..2026/data.parquet        (DS-PROFITCHART-ADJ-M5-WIN-v1)
            ├── m5/WDO/year=2024..2025/data.parquet        (DS-PROFITCHART-ADJ-M5-WDO-v1)
            ├── d1/WIN/year=2024..2026/data.parquet        (DS-PROFITCHART-ADJ-D1-WIN-v1)
            └── d1/WDO/year=2024..2026/data.parquet        (DS-PROFITCHART-ADJ-D1-WDO-v1)
```

Além dos 7 datasets canônicos derivados dos 15 CSVs externos, o catálogo referencia explicitamente, em modo **somente-leitura** e sob políticas de rollover distintas, os **4 datasets já existentes no repositório**:
- `REF-MT5-UNADJ-M1-WIN$N-v1` (`data/mt5_raw/win_m1_partitioned`, `unadjusted_continuous`, `50.023` barras)
- `REF-MT5-DATED-M1-WINZ26-v1` (`data/mt5_raw/WINZ26.parquet`, `dated_contract`, `46.456` barras)
- `REF-MT5-DATED-M1-WING27-v1` (`data/mt5_raw/WING27.parquet`, `dated_contract`, `23.384` barras)
- `REF-MT5-DATED-M1-WDOF27-v1` (`data/mt5_raw/WDOF27.parquet`, `dated_contract`, `16.439` barras, bloqueado `WDO.costs_validated=false`)

### Componentes Implementados

| Entrega | Função / Classe em `canonical_pipeline.py` | Papel na Arquitetura |
|---|---|---|
| **A. Camada de Ingestão** | `build_canonical_historical_base`, `_parse_ohlcv_csv_to_canonical_rows`, `detect_silent_truncation`, `_merge_verified_same_origin_ohlcv`, `_write_ohlcv_partitioned_parquet` | SHA-256 streaming dos 15 CSVs, detecção de duplicação total e truncamento silencioso, normalização encoding (`UTF-8`/`CP1252`), delimitador (`\t`/`;`), decimal pt-BR, timezone (`America/Sao_Paulo -03:00` → `UTC +00:00`), unidades de volume, rejeições logadas, escrita atômica (`.tmp` + `os.replace`) e idempotência por `source_sha256` + `dataset_sha256`. |
| **B. Política de Rollover** | `ROLLOVER_POLICIES`, `assert_dataset_allowed_for_usage`, `RolloverPolicyViolationError` | Segrega `adjusted_continuous`, `unadjusted_continuous`, `dated_contract` e `unadjusted_ticks_trade_only`; bloqueia séries ajustadas em `EXECUTION_VALIDATION`/`TICK_SLIPPAGE_SIMULATION` sem conversão formal validada; bloqueia `WDO` enquanto `costs_validated=False`; bloqueia `LIVE_ORDERS` e `HOLDOUT_DISCOVERY`. |
| **C. Política de Holdout** | `classify_holdout_zone`, `enforce_canonical_holdout_guard`, `read_canonical_dataset`, `CanonicalHoldoutBlockedError` | Bloqueia em fail-closed qualquer leitura sobre `HOLDOUT_DEFAULT` (`2026-01-07..2026-03-13`), `EMBARGO_EXPANDED` (`2026-11-19..2026-11-23`) e `HOLDOUT_EXPANDED` (`2026-11-24..2026-12-16`); grava evento auditável em `holdout_access_audit.jsonl` (dataset, período, zonas, motivo, `orders_enabled=false`, `fail_closed=true`); proíbe fallback silencioso. |
| **D. Duplicatas de Ticks** | `ingest_mt5_ticks_canonical_streaming` | Streaming PyArrow em passagem única (`8 MiB/bloco`, 100% vetorizado em C++), preservando 100% dos `18.652.827` ticks (`rows_dropped = 0`, `raw_row_seq = 1..18652827`) e classificando cada registro em `UNIQUE_MS`, `EXACT_CONSECUTIVE_DUPLICATE` ou `SAME_MS_DISTINCT_EVENT`. |
| **E. Datasets Canônicos** | `canonical_catalog.json` (`prumo-mission02-canonical-catalog-v1`) | Metadados completos por dataset: `dataset_id`, `dataset_sha256`, `origin`, `source_files`, `effective_period`, `granularity`, `record_count`, `rollover_policy`, `duplicate_policy`, `validation_status`, `usage_restrictions` e `quality_report`. |

---

## 2. Decisões Técnicas

1. **Segregação rígida por origem e tipo de ajuste:** MT5 (`MT5_OHLCV_EXPORT`), ProfitChart (`PROFITCHART_NELOGICA_EXPORT`) e Ticks MT5 (`MT5_TICKS_EXPORT`) nunca são fundidos entre si. A Missão 01 provou deslocamento sistemático de `3.312,48 pts` (`1,01825×`) entre MT5 `WIN$` e ProfitChart `WINFUT_F_0` e de até `10.686 pts` entre `WIN$` e `WIN$N` (repositório) devido a datas-base distintas de rolagem retro-ajustada.
2. **Merge intra-origem condicionado à paridade exata (0 divergências):** Os dois arquivos ProfitChart M5 de `WIN` (`01-01-2024_01-01-2026` e `01-08-2025_19-03-2026`) foram consolidados **exclusivamente dentro do namespace isolado ProfitChart** após comprovar `11.852/11.852` barras de overlap com `overlap_mismatches = 0` e `max_overlap_close_diff = 0.0`, adicionando `+5.941` barras incrementais (total `62.431` barras). Qualquer divergência `> 1e-6` ou origem distinta dispara `IngestionIntegrityError` em fail-closed.
3. **Preservação integral de ticks (Entrega D):** Como o export MT5 não inclui `trade_id` único do servidor, remover duplicatas poderia destruir negócios reais ocorridos no mesmo milissegundo com mesmo preço e volume. Portanto, **zero linhas são descartadas** (`rows_dropped = 0`); cada linha recebe `raw_row_seq` monotônico e `duplicate_class`.
4. **Unidades de volume preservadas sem mistura:** O schema OHLCV separa explicitamente `volume_contracts` (`int64`), `tick_volume` (`int64`, MT5) e `volume_financial_brl` (`float64`, ProfitChart em R$), acompanhados da coluna `volume_unit` (`contracts_and_tickvol` vs. `financial_brl_and_contracts`).
5. **Eficiência para Intel Celeron 6305 / 8 GB RAM:**
   - Streaming PyArrow CSV (`block_size = 8 MiB`) + classificação vetorizada em C++ (`pc.if_else`, `pc.cast(..., pa.timestamp("ms"))`) sem `strptime` dependente de `tzdata` nem loops Python sobre 18,65M linhas.
   - Cache `@functools.lru_cache` por data em `classify_holdout_zone` (reduzindo leituras de `holdout_policy.yaml` de milhões para `~1.250`).
   - Leitura canônica via DuckDB restrita a `memory_limit='1GB'` e `threads=2`, sob vigilância ativa de `hardware_budget.enforce_memory_budget()` (teto `2.560 MB`).
6. **Idempotência verificada por conteúdo:** Cada dataset só é marcado `SKIPPED_IDEMPOTENT` quando **ambos** coincidem: lista de `source_files` (nome + tamanho + SHA-256) **e** SHA-256 determinístico recalculado sobre todas as partições Parquet em disco. Qualquer alteração de origem ou corrupção em partição força reconstrução atômica.
7. **Binários Parquet fora do Git:** `research/mission02_canonical_base/canonical_store/` (`~195,7 MB` ZSTD) foi adicionado ao `.gitignore`, mantendo o código, catálogo JSON, testes e relatório sob versionamento leve e auditável.

---

## 3. Dados Aceitos e Rejeitados

### 3.1 Resumo das 15 Fontes Externas (`1.065.864.455` bytes = `1.016,488 MiB`)

- **Escaneadas:** `15` CSVs originais em modo estritamente somente-leitura (`0` bytes alterados).
- **Aceitas:** `8` arquivos → materializados em **`7` datasets canônicos** (`20.166.327` registros totais, `195.702.987` bytes = `186,64 MiB` em Parquet ZSTD — redução de **5,45×**).
- **Rejeitadas:** `7` arquivos (`3` duplicatas integrais redundantes + `4` arquivos com truncamento silencioso comprovado).

### 3.2 Datasets Canônicos Aceitos (7)

| Dataset ID | Origem | Ativo | Freq. | Registros | Período Efetivo (BRT) | Pregões | Off-Tick (%) | Rejeições Linha | Partições / ZSTD | Status de Validação |
|---|---|---|---:|---:|---|---:|---:|---:|---:|---|
| `DS-MT5-ADJ-M1-WIN-v1` | MT5 | WIN | M1 | `693.157` | `2021-12-20 09:03` → `2026-12-18 18:24` | `1.248` | `99,5235%` | `1` (`18:31` pós-pregão) | `6` / `10,00 MiB` | `VALIDATED_FOR_EX_HOLDOUT_RETURNS_ONLY` |
| `DS-MT5-ADJ-M1-WDO-v1` | MT5 | WDO | M1 | `699.915` | `2021-12-20 09:00` → `2026-12-18 18:29` | `1.248` | `98,7784%` | `0` | `6` / `8,69 MiB` | `QUARANTINED_COSTS_UNVALIDATED` |
| `DS-PROFITCHART-ADJ-M5-WIN-v1` | ProfitChart | WIN | M5 | `62.431` | `2024-01-02 09:00` → `2026-03-19 18:20` | `554` | `99,8126%` | `0` (`11.852` overlap 0 diff) | `3` / `1,72 MiB` | `ISOLATED_SECONDARY_SOURCE_EX_HOLDOUT_RETURNS_ONLY` |
| `DS-PROFITCHART-ADJ-M5-WDO-v1` | ProfitChart | WDO | M5 | `57.005` | `2024-01-02 09:00` → `2025-12-30 18:25` | `501` | `100,0000%` | `0` | `2` / `1,50 MiB` | `QUARANTINED_COSTS_UNVALIDATED` |
| `DS-PROFITCHART-ADJ-D1-WIN-v1` | ProfitChart | WIN | D1 | `496` | `2024-12-06` → `2026-12-04` | `496` | `92,7419%` | `0` | `3` / `36,0 KiB` | `ISOLATED_SECONDARY_SOURCE_EX_HOLDOUT_RETURNS_ONLY` |
| `DS-PROFITCHART-ADJ-D1-WDO-v1` | ProfitChart | WDO | D1 | `496` | `2024-12-06` → `2026-12-04` | `496` | `98,9919%` | `0` | `3` / `41,8 KiB` | `QUARANTINED_COSTS_UNVALIDATED` |
| `DS-MT5-RAW-TICKS-WIN-v1` | MT5 Ticks | WIN | TICK_MS | `18.652.827` | `2026-12-03 11:49:33.749` → `2026-12-18 18:31:27.313` | `12` | `0,0000%` | `0` (`rows_dropped=0`) | `12` / `164,64 MiB` | `QUARANTINED_HOLDOUT_AND_NO_BBO` |

#### Classificação de Duplicatas e Holdout em `DS-MT5-RAW-TICKS-WIN-v1` (`18.652.827` ticks preservados)
- `UNIQUE_MS`: **`15.984.979`** (`85,6974%`)
- `SAME_MS_DISTINCT_EVENT`: **`2.622.490`** (`14,0595%`)
- `EXACT_CONSECUTIVE_DUPLICATE`: **`45.358`** (`0,2432%` — paridade exata com a Missão 01)
- `has_bid_rows = 0`, `has_ask_rows = 0` (`has_bbo = false`), `outside_regular_session_rows = 491` (marcadas com `session_regular_ok = False`, preservadas sem descarte).
- Distribuição Holdout: **`15.783.614` (`84,6178%`) em `HOLDOUT_EXPANDED`** (`10/12` pregões) e `2.869.213` (`15,3822%`) em `EX_HOLDOUT` (`2026-12-17` e `2026-12-18`).

#### Distribuição Holdout/Quarentena em `DS-MT5-ADJ-M1-WIN-v1` (`693.157` barras)
- `EX_HOLDOUT`: `655.624` | `EMBARGO_EXPANDED`: `2.251` | `HOLDOUT_DEFAULT`: `25.721` | `HOLDOUT_EXPANDED`: `9.561`
- Pregões em quarentena (`session_blocked = True`): `1.569` barras (`2024-09-27`, `2025-06-03`, `2025-08-21`) no WIN e `1.652` barras no WDO.

### 3.3 Fontes Externas Rejeitadas (7)

| Arquivo Original | Tamanho | Status | Motivo Comprovado |
|---|---:|---|---|
| `WIN$_M1_202112200903_202112301824.csv` | `280.637 B` | `REJECTED_REDUNDANT_FULL_DUPLICATE` | Subconjunto 100% idêntico ao consolidado (`SHA-256` corpo `ca01cb2a9baa781c...`). |
| `WIN$_M1_202201030900_202312281824.csv` | `16.866.383 B` | `REJECTED_REDUNDANT_FULL_DUPLICATE` | Subconjunto 100% idêntico ao consolidado (`SHA-256` corpo `ca01cb2a9baa781c...`). |
| `WIN$_M1_202401020900_202612181831.csv` | `25.940.642 B` | `REJECTED_REDUNDANT_FULL_DUPLICATE` | Subconjunto 100% idêntico ao consolidado (`SHA-256` corpo `ca01cb2a9baa781c...`). |
| `WINFUT_F_0_1min_06-12-2024_06-12-2026.csv` | `8.180.773 B` | `REJECTED_SILENT_TRUNCATION` | Teto de `100.000` linhas ProfitChart; inicia em `2026-03-20` (`469` dias ausentes). |
| `WDOFUT_F_0_1min_06-12-2024_06-12-2026.csv` | `8.744.711 B` | `REJECTED_SILENT_TRUNCATION` | Teto de `100.000` linhas ProfitChart; inicia em `2026-03-24` (`473` dias ausentes). |
| `WINFUT_F_0_5min_01-01-2022_01-01-2024.csv` | `1.461.607 B` | `REJECTED_SILENT_TRUNCATION` | Inicia apenas em `2023-05-09` (`493` dias iniciais ausentes). |
| `WDOFUT_F_0_5min_01-01-2022_01-01-2024.csv` | `1.503.470 B` | `REJECTED_SILENT_TRUNCATION` | Inicia apenas em `2023-05-22` (`506` dias iniciais ausentes). |

---

## 4. Problemas Ainda Existentes

1. **Ausência de fatores de rolagem e preços brutos nas séries contínuas longas (2021–2026):** Tanto MT5 (`WIN$`/`WDO$`) quanto ProfitChart (`WINFUT_F_0`/`WDOFUT_F_0`) apresentam `92,7%–100,0%` de preços fora da grade B3 (`5 pts` / `0,5 pt`) e não contêm `raw_price`, `adjustment_factor` nem `contract_code`. Impossível simular preenchimento de ordens limitadas, tick ou slippage exato sobre essas séries (Manifesto Seção 5.1).
2. **`WDO.costs_validated = false` (BLOQUEADO):** Falta nota de corretagem SINACOR real de WDO (round-turn `>= 2` lados), reconciliação da divergência `R$ 1,15` (`broker-cost-profiles.json`) vs. `R$ 1,20/lado` (`contract-specs.json`) e aditivo constitucional formal.
3. **Ticks WIN sem Bid/Ask (`FLAGS=56` trade-only) e majoritariamente no Holdout (`84,62%`):** O arquivo de `858,74 MiB` cobre apenas 12 pregões (`2026-12-03..18`), dos quais 10 estão dentro do `HOLDOUT_EXPANDED`, e possui `0` cotações Bid/Ask — inviável para modelagem de spread BBO, fila ou microestrutura L2.
4. **Sessões incompletas (`< 90%` da mediana de barras):** Identificadas `7` sessões em `WIN$` M1 (`2022-03-02`, `2023-02-22`, `2024-02-14`, `2025-03-05`, `2025-08-21`, `2026-02-18`, `2026-07-31`, incluindo quartas-feiras de cinzas B3 e falhas de feed) e `3` sessões em quarentena cruzada (`2024-09-27`, `2025-06-03`, `2025-08-21`).
5. **Contratos datados do repositório com janela curta:** `WINZ26`, `WING27` e `WDOF27` somam apenas semanas/meses recentes (insuficientes para `OOS >= 1,2 × MinTRL` em validação multi-regime).
6. **Divergência no tempo do Run #2 para OHLCV:** No Run #2, os OHLCV são checados contra truncamento antes do skip idempotente (os 18,65M ticks já pulam antes do streaming). Isso preservou `7/7 SKIPPED_IDEMPOTENT` e zero reescritas em disco, mas deixou o Run #2 em `147,53s` (podendo ser otimizado para `< 15s` checando SHA-256 de origem antes do parse OHLCV em futuras evoluções).

---

## 5. Resultados dos Testes

Suíte executada com travas constitucionais ativas (`PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`, `PRUMO_ENTRY_PERMITTED=false`, `PYTHONDONTWRITEBYTECODE=1`, `pytest -p no:cacheprovider -v`):

| Arquivo de Teste | Escopo | Resultado |
|---|---|---|
| `engine/tests/test_mission02_canonical_base.py` | 12 categorias da Entrega F (idempotência, duplicação + preservação de ticks, holdout fail-closed + JSONL, truncamento, rollover + bloqueio WDO, off-tick, unidades de volume, timestamp BRT→UTC/ordenação, dados inválidos, falhas de ingestão, reprodutibilidade, integridade dos originais + invariantes do `canonical_catalog.json` real) | **14 / 14 PASSED** |
| `engine/tests/test_mission01_historical_data_audit.py` | Auditoria Missão 01 e invariantes do JSON | **5 / 5 PASSED** |
| `engine/tests/test_safety.py` | Travas básicas `AGUARDAR` e `orders_enabled=false` | **4 / 4 PASSED** |
| `engine/tests/test_safety_invariant_suite.py` | 12 invariantes de segurança v3.1 | **12 / 12 PASSED** |
| `engine/tests/test_params_yaml_and_manifesto.py` | SHA-256 e seções do Manifesto v3.1 + `params.yaml` | **2 / 2 PASSED** |
| `engine/tests/test_params_yaml_contract.py` | Contrato `params.yaml` e bloqueio WDO | **2 / 2 PASSED** |
| `engine/tests/test_global_trials_and_holdout_embargo.py` | Trial Ledger global monotônico e política de Holdout/Embargo | **4 / 4 PASSED** |
| `engine/tests/test_adversarial_governance_suite.py` | 8 vetores adversariais (ledger, DSR, custos, WDO, holdout, feeds, UI) | **6 / 6 PASSED** |
| **TOTAL CONSOLIDADO** | **8 arquivos de teste** | **`49 passed, 0 failed, 0 skipped` (`17.94s`)** |

---

## 6. Métricas de RAM e Tempo (Intel Celeron 6305 / 8 GB RAM)

Orçamento constitucional v3.1 (`hardware_budget.py` / `validation_thresholds.yaml`): **teto `2.560,0 MB` RSS por processo**, DuckDB `memory_limit='1GB'`, `threads <= 2`.

| Execução | Ação | Tempo Total | Tempo Ticks (18,65M) | Pico RAM RSS | RSS Final | Limite Constitucional | Conformidade |
|---|---|---:|---:|---:|---:|---:|---|
| **Run #1 (Build Completo)** | `7/7 BUILT_CANONICAL` (`35` partições ZSTD, `186,64 MiB`) | **`390,894 s`** (`6m 31s`) | `201,178 s` | **`1.518,145 MB`** | `516,133 MB` | `2.560,0 MB` | **APROVADO (`59,3%` do teto)** |
| **Run #2 (Prova de Idempotência)** | `7/7 SKIPPED_IDEMPOTENT` (`0` reescritas em disco) | **`147,530 s`** (`2m 28s`) | `0,000 s` (skip) | **`1.440,652 MB`** | `1.440,656 MB` | `2.560,0 MB` | **APROVADO (`56,3%` do teto)** |

---

## 7. Hashes SHA-256

### 7.1 Arquivos Constitucionais Congelados (100% Intactos)

| Arquivo | SHA-256 |
|---|---|
| `MANIFESTO_PRUMO_QUANT.md` | `0e49531956801fd3d57a896a48cb1f0d63b0bcc38618e2b88840a982ffd51b42` |
| `config/params.yaml` | `141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c` |
| `governance/policies/validation_thresholds.yaml` | `8d93d078640efc8d23e315709157710075f9af7bdde8722f15627d12b67866ac` |
| `governance/policies/holdout_policy.yaml` | `8b4c9db21036f89f385cab12fa769e67ede634bd577ac2d8d15a4ea76bc287e7` |
| `config/original-parameters.json` | `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe` |

### 7.2 Datasets Canônicos Gerados (Idênticos no Run #1 e Run #2)

| Dataset ID | `dataset_sha256` (Determinístico sobre partições Parquet) |
|---|---|
| `DS-MT5-ADJ-M1-WIN-v1` | `181a6c8f5405ef5ccf86e7bd67827a737675cbd1642a7e9ed23402207b6b2766` |
| `DS-MT5-ADJ-M1-WDO-v1` | `ad6e0db3f664f2f476f4403d8fd0d7455e2f8f3cbb7ee1e60ac21ea2adcc257c` |
| `DS-PROFITCHART-ADJ-M5-WIN-v1` | `fc7d4ddf3bb463a3c5afaa665c94a2758f3fc5b7a8442254b2128fdb3e203178` |
| `DS-PROFITCHART-ADJ-M5-WDO-v1` | `c1c22fe8f89712b5881939a8e2447d2a0a14efa25687e6ac64fc365bd4e0fdc1` |
| `DS-PROFITCHART-ADJ-D1-WIN-v1` | `c9ce3598b73c292b6b6b36c9a936583ab888787e02d851a4a7bc63b778f641f2` |
| `DS-PROFITCHART-ADJ-D1-WDO-v1` | `b30fb6ec55e7ae4ad9f51ea11cb195498aad0bc5b00343222e2f70cf2a3f259e` |
| `DS-MT5-RAW-TICKS-WIN-v1` | `415be962cac91fcbf3c73c3d809c4436fb28b0294645cd13fc593ce732572334` |

### 7.3 Referências Somente-Leitura do Repositório (4)

| Reference ID | SHA-256 |
|---|---|
| `REF-MT5-UNADJ-M1-WIN$N-v1` | `248848e38368a914843390425f80f976da6ddb955d89e046ec6585555f73d6c3` |
| `REF-MT5-DATED-M1-WINZ26-v1` | `b685155fea62f84ff0cf74f21af94908b0cda9b81be52db08325a01653598ad9` |
| `REF-MT5-DATED-M1-WING27-v1` | `2ff8dbfc0c0eb0bbd64889a5870e5ed35694fab84dd4f45b96e6a730375a3ae1` |
| `REF-MT5-DATED-M1-WDOF27-v1` | `83f4210786ae29cf6bc9a29af0496fd48ea749c7f5dafc59bdbee02e2a395952` |

### 7.4 Manifesto de Integridade dos 15 CSVs Originais (Imutáveis)

| Arquivo Original (`C:\Users\msimc\Desktop\dados hist\`) | Tamanho (B) | SHA-256 | Destino |
|---|---:|---|---|
| `WDO$_M1_202112200900_202612181829.csv` | `47.929.352` | `e354d73c09b79122ad3864b0e411628ab3073f30b9ec9565a00a1627dbc9236a` | Aceito (`DS-MT5-ADJ-M1-WDO-v1`) |
| `WDOFUT_F_0_1min_06-12-2024_06-12-2026.csv` | `8.744.711` | `127793e37ea5d1629a82733d9e19ad1c973676d3d725ce88c7d6e8547af843f4` | Rejeitado (Truncado) |
| `WDOFUT_F_0_5min_01-01-2022_01-01-2024.csv` | `1.503.470` | `44f023c235eaa76f6c657ed59f567a4270bda6104c313b476b7d75fb769088d2` | Rejeitado (Truncado) |
| `WDOFUT_F_0_5min_01-01-2024_01-01-2026.csv` | `5.124.159` | `db43b15fae6d15223f463697f32c9067b8f65cfa19250cab67812dec2b03272f` | Aceito (`DS-PROFITCHART-ADJ-M5-WDO-v1`) |
| `WDOFUT_F_0_Diário_06-12-2024_06-12-2026.csv` | `43.170` | `2caea7cd7eaa80d040c799c846fa3eacd93b8347ab6f0d80b06bc56f18412c5d` | Aceito (`DS-PROFITCHART-ADJ-D1-WDO-v1`) |
| `WIN$_202612031149_202612181831.csv` | `900.456.356` | `f60e21cabac0093e6df64af5fe936817c2fc1d34981b454b6933f76c47bd850b` | Aceito (`DS-MT5-RAW-TICKS-WIN-v1`) |
| `WIN$_M1_202112200903_202112301824.csv` | `280.637` | `ff672a2941e2a6066b42dbb6858fc610318f9fba1c5aad73a4b18319ce4f8c36` | Rejeitado (Duplicata) |
| `WIN$_M1_202112200903_202612181831.csv` | `43.087.526` | `f2f5d21d08101659318a09f59b197c87606ff59a438828333b883bd04f7ec5a5` | Aceito (`DS-MT5-ADJ-M1-WIN-v1`) |
| `WIN$_M1_202201030900_202312281824.csv` | `16.866.383` | `13dc7e10cf6b6944835ab8a4fd4073a860d47cd38dc260bb400391a667734244` | Rejeitado (Duplicata) |
| `WIN$_M1_202401020900_202612181831.csv` | `25.940.642` | `c69d9f8a580a7dbf445b8b6ace1da697b698af51ccc765d9cc96b10821a495bf` | Rejeitado (Duplicata) |
| `WINFUT_F_0_1min_06-12-2024_06-12-2026.csv` | `8.180.773` | `588e769c93bb1a5176f27dc216cc4f61e3bac2d94253e72c3615c34cd1b808ec` | Rejeitado (Truncado) |
| `WINFUT_F_0_5min_01-01-2022_01-01-2024.csv` | `1.461.607` | `9944d9d0184f52173ac0fdaf28348271a1232b7fd5d4a28ad5de052509dd502e` | Rejeitado (Truncado) |
| `WINFUT_F_0_5min_01-01-2024_01-01-2026.csv` | `4.718.177` | `9f27335122fe1eaced570ec334948c72e8aaf25c676456963f9ada94faeb5587` | Aceito (`DS-PROFITCHART-ADJ-M5-WIN-v1`) |
| `WINFUT_F_0_5min_01-08-2025_19-03-2026.csv` | `1.488.667` | `440cb948cff0c47d6f7b3cd22670d0a971a0c9fe698f9960b8f1923ba8a7add8` | Aceito (`DS-PROFITCHART-ADJ-M5-WIN-v1`) |
| `WINFUT_F_0_Diário_06-12-2024_06-12-2026.csv` | `39.740` | `de12ff4135c58b437353fa39c349c84eaf696c87668084888b828f0e06e61f01` | Aceito (`DS-PROFITCHART-ADJ-D1-WIN-v1`) |

---

## 8. Limitações

1. **Sem reconstrução retroativa de preços brutos:** O pipeline não inventa nem estima fatores de rolagem sintéticos para converter `WIN$`/`WDO$` ajustados em preços brutos; cumpre estritamente a proibição de afirmar equivalência sem evidência.
2. **Sem BBO/DOM histórico:** `DS-MT5-RAW-TICKS-WIN-v1` não possui Bid/Ask (`FLAGS=56`), portanto não permite estimar spread efetivo ou impacto de livro histórico.
3. **Resolução de timezone fixa (`-03:00`):** Aplicável sem ambiguidade a todo o período 2021–2026 (Brasil aboliu o horário de verão em 2019), mas séries anteriores a 2019 exigiriam calendário histórico `America/Sao_Paulo` IANA completo.
4. **Ambiente local isolado:** Os arquivos Parquet residem em `research/mission02_canonical_base/canonical_store/` (gitignored); qualquer reprodução em outra máquina exige os mesmos 15 CSVs originais verificados pelo manifesto SHA-256 acima.

---

## 9. Critérios que Ainda Impedem a Pesquisa de Alpha

Mesmo com a base canônica construída, segregada e protegida, **a pesquisa de alpha em OHLCV permanece bloqueada em `AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING`** pelos seguintes critérios objetivos:

1. **Pausa formal em OHLCV puro (`PAUSA_GERAL_OHLCV_ALPHA_HUNTING`, Ciclo 79):** 89 trials acumulados no ledger WIN e famílias OHLCV encerradas sem edge líquida robusta (`SCR-WIN-MOM-M15`, `HYP-WIN-ORB-VOL-M5`, `HYP-WIN-VOL-COMP-D1`, triagem cross-asset). Reabrir busca sobre barras OHLCV sem nova fonte de informação violaria o orçamento estatístico (`N` no DSR).
2. **Falta de série contínua auditada multi-ano com `raw_price` + `adjustment_factor` + contratos datados históricos:** Exigência da Seção 5.1 do Manifesto v3.1 para qualquer simulação executável e validação realista de tick/slippage.
3. **Ausência de histórico L2/BBO (Bid/Ask + livro de ofertas) ex-Holdout:** Indispensável para microestrutura real (`OBI`/`OFI`/spread/fila) que constitui nova informação ortogonal às barras OHLCV esgotadas.
4. **`WDO.costs_validated = false`:** Impede qualquer validação executável ou promoção no mini-dólar até reconciliação SINACOR real + aditivo constitucional.
5. **Revisão independente pendente:** Conforme critério de encerramento da Missão 02, nenhum passo seguinte deve ser iniciado antes da auditoria independente do GPT-6.

---

## 10. Recomendação Objetiva para a Próxima Missão (Missão 03)

Após aprovação da Missão 02 pelo **GPT-6**, recomenda-se que a **Missão 03** continue estritamente fora de alpha hunting em OHLCV, priorizando **uma única frente de desbloqueio estrutural (sem grid search)**:

1. **Opção Primária (Frente de Dados Executáveis + Nova Informação — WIN):** Construir o pipeline de captura/arquivamento somente-leitura de **contratos datados individuais + book L2/BBO** (via `ProfitDLLReadOnlyBridge` / `MT5ReadOnlyL2Provider` já auditados no motor) e montar a tabela histórica de **fatores de rolagem auditados B3** (`build_audited_continuous_series`) a partir de contratos datados + dados públicos oficiais B3 (`BVBG.187`), encerrando a lacuna da Seção 5.1 do Manifesto v3.1.
2. **Opção Complementar de Governança (Frente de Custos — WDO):** Caso o proprietário disponha de **nota de corretagem SINACOR real de WDO** (round-turn `>= 2` lados em `inter` ou `rico`), executar a auditoria formal (`scripts/audit_broker_note.py` + reconciliação `R$ 1,15` vs. `R$ 1,20/lado`) para avaliar em aditivo constitucional separado se `WDO` sai de `MANTER_BLOQUEADO`.

---

## 11. Errata e Reconciliação Formal (Missão 01 ↔ Missão 02)

Este bloco reconcilia explicitamente diferenças aparentes entre os relatórios da Missão 01 e da Missão 02 e fixa interpretações obrigatórias para auditoria independente (GPT-6):

1. **Diferença de 1 linha no `WIN$` M1 (`693.158` vs. `693.157`):**
   - `raw_row_count` (Missão 01 — CSV bruto `WIN$_M1_202112200903_202612181831.csv`): **`693.158`** linhas de dados.
   - `canonical_row_count` (Missão 02 — `DS-MT5-ADJ-M1-WIN-v1`): **`693.157`** barras canônicas válidas.
   - **Motivo exato da diferença (`-1` linha, `rejected_rows = 1`, `outside_regular_session_b3`):** rejeição determinística da linha `693.159` do CSV original (`2026.12.18\t18:31:00\t168005\t168005\t168005\t168005\t47\t34104\t0`), ocorrida **após o encerramento do pregão regular do WIN na B3 (`09:00–18:25 BRT`)**, registrada integralmente em `quality_report.rejection_samples`.
2. **Separação explícita entre inventário externo (`15` CSVs) e referências do repositório (`4` datasets):**
   - **Inventário externo auditado (`C:\Users\msimc\Desktop\dados hist`):** exatamente **`15` arquivos CSV originais** (`1.065.864.455 B` = `1.016,488 MiB`, 100% imutáveis) = **`8` arquivos aceitos** (que geram `7` datasets canônicos em `canonical_datasets`, pois os 2 CSVs ProfitChart M5 WIN da mesma origem foram consolidados com `0` divergências) + **`7` arquivos rejeitados** (`3` `REJECTED_REDUNDANT_FULL_DUPLICATE` + `4` `REJECTED_SILENT_TRUNCATION`).
   - **Referências somente-leitura do repositório (`data/mt5_raw/`):** exatamente **`4` datasets pré-existentes** (`REF-MT5-UNADJ-M1-WIN$N-v1`, `REF-MT5-DATED-M1-WINZ26-v1`, `REF-MT5-DATED-M1-WING27-v1`, `REF-MT5-DATED-M1-WDOF27-v1`), listados separadamente em `repo_reference_datasets` para governança de rollover; **não** compõem a contagem dos `15` CSVs externos nem foram re-ingeridos ou modificados.
3. **Reconciliação da cobertura de Holdout nos ticks (`84,62%` em linhas vs. `10/12` pregões):**
   - Por **pregão** (leitura inicial da Missão 01): `10` de `12` sessões (`83,33%` dos pregões: `2026-12-03` a `2026-12-16`) pertencem integralmente ao Holdout selado `HOLDOUT_EXPANDED` (`2026-11-24..2026-12-16`), enquanto `2` de `12` sessões (`16,67%`: `2026-12-17` e `2026-12-18`) estão em `EX_HOLDOUT`.
   - Por **volume de ticks** (contagem exata linha a linha em `DS-MT5-RAW-TICKS-WIN-v1`): **`15.783.614 / 18.652.827 = 84,6178%` (`84,62%`)** residem em `HOLDOUT_EXPANDED` e **`2.869.213 / 18.652.827 = 15,3822%` (`15,38%`)** em `EX_HOLDOUT`. A diferença de `+1,29 p.p.` entre `83,33%` (sessões) e `84,62%` (linhas) reflete exclusivamente a maior densidade média de negócios nos pregões dentro do Holdout em relação aos dois pregões posteriores.
4. **Política explícita de leitura de duplicatas em `DS-MT5-RAW-TICKS-WIN-v1` e escopo dos `11.852` overlaps ProfitChart:**
   - **Ticks (`DS-MT5-RAW-TICKS-WIN-v1`):** `rows_dropped = 0` (`100%` dos `18.652.827` registros preservados com `raw_row_seq` monotônico), sendo **`45.358` (`0,2432%`)** classificados como `EXACT_CONSECUTIVE_DUPLICATE`, `2.622.490` (`14,0595%`) como `SAME_MS_DISTINCT_EVENT` e `15.984.979` (`85,6974%`) como `UNIQUE_MS`. Política obrigatória de consumo futuro: **leitura padrão preserva todas as linhas (`INCLUDE_ALL`)**, exigindo que qualquer estudo diagnóstico reporte sensibilidade explícita com e sem `duplicate_class == 'EXACT_CONSECUTIVE_DUPLICATE'`, sendo vedada eliminação destrutiva no armazenamento canônico na ausência de `trade_id`.
   - **ProfitChart M5 WIN (`DS-PROFITCHART-ADJ-M5-WIN-v1`):** a concordância de `100%` (`0` divergências, `max_overlap_close_diff = 0.0`) nos **`11.852` overlaps** entre os dois arquivos ProfitChart M5 comprova **exclusivamente consistência interna intra-origem** (mesmo provedor ProfitChart/Nelogica e mesma base de retro-ajuste), **NÃO** equivalência de preço executável B3 (`99,8126%` das barras continuam fora da grade de tick de `5 pts`; uso para execução/slippage permanece bloqueado em fail-closed).
5. **Tempo do Run #2 (`147,53s` em `SKIPPED_IDEMPOTENT`) como ponto de otimização futura (Celeron 6305 / 8 GB RAM):**
   - No Run #2, `7/7` datasets resultaram em `SKIPPED_IDEMPOTENT` com `0` reescritas em disco e hashes idênticos, mas a execução levou **`147,530 s`** (`peak_rss_mb = 1.440,652 MB`) porque: (i) os 15 CSVs (incluindo o de `858,74 MiB`) passam por SHA-256 streaming completo a cada execução, e (ii) `_parse_ohlcv_csv_to_canonical_rows` roda no passo 3 antes da checagem de skip idempotente no passo 4.
   - **Ponto de otimização futura registrado (fora do escopo desta missão):** antecipar a verificação de `source_files` SHA-256 + `dataset_sha256` antes do parse dos OHLCV no passo 3, reduzindo o tempo e o pico de RAM de execuções idempotentes no-op no Intel Celeron 6305 / 8 GB RAM sem abrir mão da verificação criptográfica.

---

## Critério de Encerramento da Missão 02 — Verificação Final

- [x] Originais preservados em modo imutável (15/15 CSVs com SHA-256 intacto)
- [x] Holdout protegido em fail-closed com trilha JSONL auditável e zero fallback silencioso
- [x] Ingestão comprovadamente idempotente (`7/7 SKIPPED_IDEMPOTENT` no Run #2, hashes idênticos)
- [x] Fontes incompatíveis segregadas (`MT5` / `ProfitChart` / `Ticks` / `Unadjusted` / `Dated`)
- [x] Datasets canônicos reproduzíveis (`seed=42`, SHA-256 determinístico verificado em testes)
- [x] Todos os testes passando (`49 passed, 0 failed, 0 skipped`)
- [x] Proteções constitucionais 100% intactas (`MANIFESTO`, `params.yaml`, `validation_thresholds.yaml`, `holdout_policy.yaml`, `original-parameters.json`, `main` intocada, sem push)

**PARADA FORMAL EXECUTADA.** Aguardando revisão independente do **GPT-6**.
