# Relatório Técnico — Fase 0: Gate Adversarial da Base M02 & Fast-Path de Idempotência

- **Projeto:** PRUMO QUANT (`C:\Projetos\prumo`)
- **Branch obrigatória:** `dev/quant-autonomo-v081` (base `3a2e579`, `main` preservada intacta em `e863f4611927dc6a1dd472123780233a8cd1f087`; sem push)
- **Data/Horário:** `2026-12-19 22:48 BRT`
- **Hardware alvo:** Intel Celeron 6305, 8 GB RAM (`DuckDB <= 1 GB`, `threads <= 2`, teto RSS `< 2.560 MB`)
- **Travas Permanentes:** `AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING` | `orders_enabled=false` | `entry_permitted=false` | `fail_closed=true` | `PRUMO_SEED=42` | `PYTHONHASHSEED=42` | `WDO.costs_validated=false`

---

## Veredito Formal Único

> **`CONGELAR_BASE_M02`**

*Escopo estrito do veredito:* Aprova o congelamento da camada canônica de dados da Missão 02 (`research/mission02_canonical_base/` + 7 datasets Parquet ZSTD + 4 referências somente-leitura) após o endurecimento adversarial e o fast-path forense implementados e validados neste ciclo (`57/57 pytest PASS`, `7/7 SKIPPED_IDEMPOTENT` em `3,590 s` / `65,066 MB` RSS, `5/5` hashes constitucionais intactos). **Não autoriza** abertura de novas hipóteses OHLCV, **não revoga** `PAUSA_GERAL_OHLCV_ALPHA_HUNTING`, **não desbloqueia** `WDO` nem `WIN+rico` e **mantém** `orders_enabled=false` / `AGUARDAR`.

---

## 1. Achados da Auditoria Adversarial (Classificados por Severidade)

Durante o gate adversarial sobre `research/mission02_canonical_base/canonical_pipeline.py` (commit base `3a2e579`), foram identificados e tratados os seguintes achados:

### CRÍTICO (`0` abertos)
- Nenhum achado crítico em aberto. Travas constitucionais (`MANIFESTO_PRUMO_QUANT.md`, `params.yaml`, `validation_thresholds.yaml`, `holdout_policy.yaml`, `original-parameters.json`), isolamento de `main`, preservação imutável dos 15 CSVs originais e proteção `AGUARDAR` / `orders_enabled=false` permaneceram 100% íntegros.

### ALTO (`1` identificado → **CORRIGIDO & TESTADO**)
- **A-01 — Leitura canônica sem verificação prévia de integridade SHA-256 em disco:**
  - *Evidência (base `3a2e579`):* `read_canonical_dataset()` executava `read_parquet(...)` via DuckDB sem conferir o SHA-256 real das partições Parquet em disco contra `ds_meta["dataset_sha256"]` do `canonical_catalog.json`. Uma adulteração silenciosa em arquivo Parquet sintaticamente válido não seria interceptada antes da leitura.
  - *Remediação aplicada:* Implementada `verify_canonical_dataset_integrity()` (confere diretório, ausência de `.tmp` órfãos, contagem de partições e `_hash_partition_files(...) == dataset_sha256`) invocada automaticamente em `read_canonical_dataset(..., verify_integrity=True)` (fail-closed via `IngestionIntegrityError`).
  - *Prova automatizada:* `test_adv_03_corrupted_zstd_parquet_partition_detected_by_hash_mismatch` (`PASSED`).

### MÉDIO (`4` identificados → **TODOS CORRIGIDOS & TESTADOS**)
- **M-01 — Resíduos `.tmp` em ingestão interrompida mid-write:**
  - *Evidência (base `3a2e579`):* `_write_ohlcv_partitioned_parquet()` fazia `os.replace()` ano a ano dentro do loop (podendo vazar partições do 1º ano se o 2º ano falhasse) e não removia `.data.parquet.tmp` em exceção; `ingest_mt5_ticks_canonical_streaming()` fechava writers no `finally` sem limpar `.tmp` pendentes.
  - *Remediação aplicada:* Escrita transacional em duas fases (staging de todos os `.tmp` primeiro, commit `os.replace` somente após 100% concluído) com remoção determinística de todos os `.tmp` em bloco `except`.
  - *Prova automatizada:* `test_adv_04_interrupted_ingestion_leaves_no_partial_artifacts_or_tmp_files` (`PASSED`).
- **M-02 — Ausência de propagação de `policy_path` em `enforce_canonical_holdout_guard()` e `read_canonical_dataset()`:**
  - *Evidência (base `3a2e579`):* A verificação de `boundary_sha256` em `holdout_policy.yaml` não podia ser exercitada com políticas isoladas em fixtures adversariais.
  - *Remediação aplicada:* Propagado parâmetro opcional `policy_path: Path | None = None` até `holdout_guard.find_holdout_overlaps()` e `holdout_guard.find_embargo_overlaps()`.
  - *Prova automatizada:* `test_adv_02_tampered_holdout_policy_boundary_sha256_blocks_canonical_read` (`PASSED`).
- **M-03 — Leitura de ticks sem obrigatoriedade de declaração explícita da política de duplicatas:**
  - *Evidência (base `3a2e579`):* `DS-MT5-RAW-TICKS-WIN-v1` preserva `100%` dos `18.652.827` ticks (`rows_dropped=0`, `45.358` `EXACT_CONSECUTIVE_DUPLICATE`), porém `read_canonical_dataset()` aceitava chamadas sem especificar explicitamente como tratar duplicatas consecutivas.
  - *Remediação aplicada:* Adicionado parâmetro `tick_duplicate_policy` obrigatório para `granularity == "TICK_MS"` (`{"INCLUDE_ALL", "EXCLUDE_EXACT_CONSECUTIVE_DUPLICATE"}`), falhando fechado (`CanonicalGovernanceError`) se omitido ou inválido.
  - *Prova automatizada:* `test_adv_07_ticks_preserve_all_rows_and_require_explicit_duplicate_read_policy` (`PASSED`).
- **M-04 — Gargalo de tempo (`147,53s`) e RAM (`1.440,65 MB`) no Run #2 idempotente (Celeron 6305):**
  - *Evidência (base `3a2e579`):* `build_canonical_historical_base()` executava `_parse_ohlcv_csv_to_canonical_rows()` em 11 CSVs (~1,6M dicts Python em RAM) no passo 3 **antes** de verificar a igualdade `source_sha256` + `dataset_sha256` no passo 4.
  - *Remediação aplicada:* Implementado fast-path criptográfico forense (global + parcial por grupo OHLCV) validando **SHA-256 real** dos 15 CSVs originais e **SHA-256 real** das 35 partições Parquet antes do split-check e do parse OHLCV.
  - *Prova automatizada + medição real:* `test_adv_08_idempotency_fast_path_forensic_integrity_and_cost_locks` (`PASSED`) + Run #2 real em **`3,590 s` / `65,066 MB` RSS**.

### BAIXO (`2` observações estruturais documentadas — sem bloqueio ao congelamento M02)
- **B-01 — Armazenamento de partições ZSTD fora do Git (`.gitignore`):** `research/mission02_canonical_base/canonical_store/` (`186,64 MiB`) permanece intencionalmente fora do controle de versão; a reprodutibilidade é garantida pelo pipeline determinístico (`seed=42`) + `canonical_catalog.json` com SHA-256 de todas as fontes e saídas.
- **B-02 — Preservação de `reconciliation_errata` entre execuções:** `build_canonical_historical_base()` agora preserva automaticamente o bloco `reconciliation_errata` já registrado em `canonical_catalog.json` tanto no fast-path quanto em reconstruções completas.

---

## 2. Comparativo do Run #2 — Antes vs. Depois do Fast-Path (Celeron 6305 / 8 GB RAM)

Execução real sobre os `15` CSVs originais em `C:\Users\msimc\Desktop\dados hist` (`1.016,488 MiB`) e as `35` partições ZSTD em `canonical_store/` (`186,64 MiB`):

| Métrica | Run #2 Antes (`3a2e579`) | Run #2 Depois (Fast-Path Forense) | Ganho |
|---|---:|---:|---:|
| **Ação nos 7 datasets** | `7/7 SKIPPED_IDEMPOTENT` | `7/7 SKIPPED_IDEMPOTENT` (`fast_path_source_and_output_sha256_match`) | Paridade `100%` |
| **Tempo total (`elapsed_sec`)** | `147,530 s` (`2m 28s`) | **`3,590 s`** | **`41,1×` mais rápido (`-97,57%`)** |
| **Pico RAM RSS (`peak_rss_mb`)** | `1.440,652 MB` (`56,3%` do teto) | **`65,066 MB`** (`2,5%` do teto) | **`22,1×` menos RAM (`-95,48%`)** |
| **Verificação SHA-256 real** | 15 CSVs + 35 Parquets | **15 CSVs + 35 Parquets (100% verificados, zero atalho de `mtime`)** | Integridade mantida |
| **Paridade dos 7 `dataset_sha256`** | Baseline M02 | **7/7 idênticos bit a bit** | Zero quebra de hash |

### Confirmação dos 7 `dataset_sha256` Preservados
- `DS-MT5-ADJ-M1-WDO-v1`: `ad6e0db3f664f2f476f4403d8fd0d7455e2f8f3cbb7ee1e60ac21ea2adcc257c` (`699.915` linhas)
- `DS-MT5-ADJ-M1-WIN-v1`: `181a6c8f5405ef5ccf86e7bd67827a737675cbd1642a7e9ed23402207b6b2766` (`693.157` linhas)
- `DS-PROFITCHART-ADJ-D1-WDO-v1`: `b30fb6ec55e7ae4ad9f51ea11cb195498aad0bc5b00343222e2f70cf2a3f259e` (`496` linhas)
- `DS-PROFITCHART-ADJ-D1-WIN-v1`: `c9ce3598b73c292b6b6b36c9a936583ab888787e02d851a4a7bc63b778f641f2` (`496` linhas)
- `DS-PROFITCHART-ADJ-M5-WDO-v1`: `c1c22fe8f89712b5881939a8e2447d2a0a14efa25687e6ac64fc365bd4e0fdc1` (`57.005` linhas)
- `DS-PROFITCHART-ADJ-M5-WIN-v1`: `fc7d4ddf3bb463a3c5afaa665c94a2758f3fc5b7a8442254b2128fdb3e203178` (`62.431` linhas)
- `DS-MT5-RAW-TICKS-WIN-v1`: `415be962cac91fcbf3c73c3d809c4436fb28b0294645cd13fc593ce732572334` (`18.652.827` linhas, `rows_dropped=0`, `45.358` `EXACT_CONSECUTIVE_DUPLICATE`)

---

## 3. Resumo da Suíte `pytest`

Comando executado com `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `PRUMO_FAIL_CLOSED=true`, `PRUMO_ORDERS_ENABLED=false`, `PRUMO_ENTRY_PERMITTED=false`, `PYTHONDONTWRITEBYTECODE=1`, `-p no:cacheprovider`:

| Arquivo de Teste | Testes | Status |
|---|---:|---|
| `engine/tests/test_mission01_historical_data_audit.py` | 5 | **PASSED** |
| `engine/tests/test_mission02_canonical_base.py` | 14 | **PASSED** |
| `engine/tests/test_mission02_adversarial_gate.py` *(novo)* | 8 | **PASSED** |
| `engine/tests/test_safety.py` | 4 | **PASSED** |
| `engine/tests/test_safety_invariant_suite.py` | 12 | **PASSED** |
| `engine/tests/test_params_yaml_and_manifesto.py` | 2 | **PASSED** |
| `engine/tests/test_params_yaml_contract.py` | 2 | **PASSED** |
| `engine/tests/test_global_trials_and_holdout_embargo.py` | 4 | **PASSED** |
| `engine/tests/test_adversarial_governance_suite.py` | 6 | **PASSED** |
| **TOTAL** | **57** | **`57 passed, 0 failed, 0 skipped` (`11.06s`)** |

---

## 4. Integridade Constitucional, Git e Pendências de Custos

### 4.1 Os 5 Arquivos Constitucionais Congelados (`5/5 Match = True`)

| Arquivo | SHA-256 Confirmado | Status |
|---|---|---|
| `MANIFESTO_PRUMO_QUANT.md` | `0e49531956801fd3d57a896a48cb1f0d63b0bcc38618e2b88840a982ffd51b42` | **INTACTO** |
| `config/params.yaml` | `141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c` | **INTACTO** |
| `governance/policies/validation_thresholds.yaml` | `8d93d078640efc8d23e315709157710075f9af7bdde8722f15627d12b67866ac` | **INTACTO** |
| `governance/policies/holdout_policy.yaml` | `8b4c9db21036f89f385cab12fa769e67ede634bd577ac2d8d15a4ea76bc287e7` | **INTACTO** |
| `config/original-parameters.json` | `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe` | **INTACTO** |

- **`refs/heads/main`:** `e863f4611927dc6a1dd472123780233a8cd1f087` (**INTOCADA**, zero push para o GitHub).

### 4.2 Conferência de Bloqueios de Custos (Modo Somente Leitura)

| Ativo / Corretora | `validated` | Taxa / Lado Registrada | Pendência Objetiva |
|---|---:|---|---|
| **`WDO` (`inter` / `rico` / `clear` / `xp` / `btg`)** | **`false`** (`BLOQUEADO`) | `config/broker-cost-profiles.json` (`inter`/`clear`): **`R$ 1,15/lado`** vs. `config/contract-specs.json`: **`R$ 1,20/lado`** (`+R$ 0,05` / `+4,35%`) | Pendente nota de corretagem **SINACOR real** de WDO (round-turn `>= 2` lados), reconciliação da divergência `R$ 1,15` vs. `R$ 1,20/lado`, atestado SHA-256 e aditivo constitucional formal. |
| **`WIN` (`rico`)** | **`false`** (`BLOQUEADO`) | Perfil `rico` sem nota SINACOR auditada | Pendente nota SINACOR real da Rico para `WIN` (`WIN` permanece validado exclusivamente em `inter`). |
| **`WIN` (`inter`)** | **`true`** | `R$ 0,30/lado` (`per_contract_fee=0.30`, `margin=R$ 150,00`) | Único perfil com custo auditado; permanece sob `AGUARDAR | PAUSA_GERAL_OHLCV_ALPHA_HUNTING` e `orders_enabled=false`. |
