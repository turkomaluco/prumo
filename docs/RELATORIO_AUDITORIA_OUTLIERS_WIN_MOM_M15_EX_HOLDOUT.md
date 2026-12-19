# Auditoria de Sensibilidade sem Outliers — `SCR-WIN-MOM-M15-1000_1100-H1-v1` (Ciclo 75, ex-Holdout)

> [!WARNING]
> **Veredito Explícito: `REPROVADA_MANTER_AGUARDAR` | Decisão Operacional: `AGUARDAR`**
> - Travas permanentes preservadas: `orders_enabled=False`, `entry_permitted=False`, `fail_closed=True`, `PRUMO_SEED=42`, `WDO.costs_validated=False` (`BLOQUEADO`).
> - Holdout/Embargo (`67` pregões) e Quarentena (`3` pregões: `2024-09-27, 2025-06-03, 2025-08-21`) estritamente excluídos (`0` barras tocadas; **`1178` pregões elegíveis**).
> - 100% em retornos logarítmicos / bps (`1x=1,50 bps`, `+25%=1,875 bps`, `2x=3,00 bps`); nenhum preço retroativo bruto usado para tick ou slippage.

## 1. Matriz Comparativa de Sensibilidade (`seed=42`, teto Top-5 `<= 50%`)

| Cenário | `n` | Rem./Clip. | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | IC95% Inf. (1x) | Perm. Bruto `p` | Perm. Líq. 1x `p` | Anos Líq.>0 | Top-5 Share (%) | `<= 50%`? | Veredito |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `baseline_raw` | `625` | `—` | `+2.1764` | **`+0.6764`** | `+0.3014` | `-0.8236` | `-1.569681` | `0.0332` | `0.2924` | `3/5` | `154.80%` | `False` | **`REPROVADA_MANTER_AGUARDAR`** |
| `remove_top5_outliers` | `620` | `rem=5` | `+1.1264` | **`-0.3736`** | `-0.7486` | `-1.8736` | `-2.414778` | `0.1495` | `0.6312` | `2/5` | `N/A (PnL<=0)` | `False` | **`REPROVADA_MANTER_AGUARDAR`** |
| `winsor_p95` | `625` | `clip=64` | `+1.6040` | **`+0.1040`** | `-0.2710` | `-1.3960` | `-1.88453` | `0.0631` | `0.4884` | `2/5` | `352.53%` | `False` | **`REPROVADA_MANTER_AGUARDAR`** |
| `winsor_p99` | `625` | `clip=14` | `+1.8150` | **`+0.3150`** | `-0.0600` | `-1.1850` | `-1.814839` | `0.0631` | `0.4053` | `3/5` | `184.17%` | `False` | **`REPROVADA_MANTER_AGUARDAR`** |
| `winsor_mad_3sigma` | `625` | `clip=11` | `+1.7401` | **`+0.2401`** | `-0.1349` | `-1.2599` | `-1.864008` | `0.0631` | `0.4385` | `3/5` | `234.84%` | `False` | **`REPROVADA_MANTER_AGUARDAR`** |

## 2. Diagnóstico de Caudas (Top-5 Positivos vs. Bottom-5 Negativos no Baseline `n=625`)

- **Mediana bruta:** `+2.0065 bps` | **MAD bruto:** `15.7320 bps` | **Sigma MAD (`1,4826×MAD`):** `23.3242 bps`.
- **Percentis brutos:** `p01=-60.01`, `p05=-44.85`, `p95=+47.33`, `p99=+74.03` bps.
- **RAM RSS Pico (DuckDB `memory_limit='1GB'`, `threads=2`):** **`65.87 MB`** (`<< 2560 MB`).

### Top-5 Outliers Positivos (Removidos em `remove_top5_outliers`)

| Pregão | Barra BRT | Direção | `z-score` | Bruto (bps) | Líq. 1x (bps) |
|---|---|---|---:|---:|---:|
| `2025-04-07` | `10:45` | `LONG` | `+3.99` | `+212.81` | `+211.31` |
| `2022-10-31` | `10:15` | `LONG` | `+1.93` | `+132.15` | `+130.65` |
| `2022-10-31` | `10:30` | `LONG` | `+4.53` | `+131.28` | `+129.78` |
| `2022-12-12` | `10:30` | `SHORT` | `-2.60` | `+105.68` | `+104.18` |
| `2022-12-02` | `10:45` | `LONG` | `+2.48` | `+79.97` | `+78.47` |

### Bottom-5 Outliers Negativos (Cauda Inferior)

| Pregão | Barra BRT | Direção | `z-score` | Bruto (bps) | Líq. 1x (bps) |
|---|---|---|---:|---:|---:|
| `2025-04-07` | `10:30` | `SHORT` | `-2.95` | `-85.16` | `-86.66` |
| `2022-12-02` | `10:30` | `SHORT` | `-3.06` | `-84.24` | `-85.74` |
| `2022-03-10` | `10:00` | `LONG` | `+2.71` | `-70.16` | `-71.66` |
| `2026-10-05` | `10:45` | `SHORT` | `-1.53` | `-62.64` | `-64.14` |
| `2023-03-15` | `10:30` | `LONG` | `+1.97` | `-62.08` | `-63.58` |

## 3. Estabilidade Anual (`2022–2026 ex-Holdout`) e Bloqueadores por Cenário

### `baseline_raw` — Série original de SCR-WIN-MOM-M15-1000_1100-H1-v1 (paridade exata com Ciclo 74)
- **Veredito:** `REPROVADA_MANTER_AGUARDAR` (`AGUARDAR`)
- **Bloqueadores:** `expectativa sob estresse 2x <= 0 (-0.8236 bps); IC 95% inferior liquido (1x) <= 0 (-1.569681 bps); permutacao por blocos liquida (1x) reprovada (p=0.2924); concentracao Top-5 (154.80%) excede teto v3.1 (<= 50%)`

| Ano | `n` | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) |
|---|---:|---:|---:|---:|---:|
| `2022` | `127` | `+3.005` | `+1.505` | `+1.130` | `+0.005` |
| `2023` | `116` | `+1.777` | `+0.277` | `-0.098` | `-1.223` |
| `2024` | `137` | `+0.901` | `-0.599` | `-0.974` | `-2.099` |
| `2025` | `144` | `+4.940` | `+3.440` | `+3.065` | `+1.940` |
| `2026` | `101` | `-0.618` | `-2.118` | `-2.493` | `-3.618` |

### `remove_top5_outliers` — Remoção exata dos 5 maiores trades positivos (teste de concentração Top-5)
- **Veredito:** `REPROVADA_MANTER_AGUARDAR` (`AGUARDAR`)
- **Bloqueadores:** `expectativa liquida 1x <= 0 (-0.3736 bps); expectativa sob estresse +25% <= 0 (-0.7486 bps); expectativa sob estresse 2x <= 0 (-1.8736 bps); IC 95% inferior liquido (1x) <= 0 (-2.414778 bps); permutacao por blocos liquida (1x) reprovada (p=0.6312); Top-5 share invalido (PnL liquido total <= 0)`

| Ano | `n` | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) |
|---|---:|---:|---:|---:|---:|
| `2022` | `123` | `-0.548` | `-2.048` | `-2.423` | `-3.548` |
| `2023` | `116` | `+1.777` | `+0.277` | `-0.098` | `-1.223` |
| `2024` | `137` | `+0.901` | `-0.599` | `-0.974` | `-2.099` |
| `2025` | `143` | `+3.486` | `+1.986` | `+1.611` | `+0.486` |
| `2026` | `101` | `-0.618` | `-2.118` | `-2.493` | `-3.618` |

### `winsor_p95` — Winsorização simétrica nos percentis p05 / p95 dos retornos brutos (bps)
- **Veredito:** `REPROVADA_MANTER_AGUARDAR` (`AGUARDAR`) | Limites brutos: `[-44.8511, 47.3286] bps`
- **Bloqueadores:** `expectativa sob estresse +25% <= 0 (-0.2710 bps); expectativa sob estresse 2x <= 0 (-1.3960 bps); IC 95% inferior liquido (1x) <= 0 (-1.88453 bps); permutacao por blocos liquida (1x) reprovada (p=0.4884); concentracao Top-5 (352.53%) excede teto v3.1 (<= 50%)`

| Ano | `n` | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) |
|---|---:|---:|---:|---:|---:|
| `2022` | `127` | `+1.394` | `-0.106` | `-0.481` | `-1.606` |
| `2023` | `116` | `+2.114` | `+0.614` | `+0.239` | `-0.886` |
| `2024` | `137` | `+0.825` | `-0.675` | `-1.050` | `-2.175` |
| `2025` | `144` | `+3.835` | `+2.335` | `+1.960` | `+0.835` |
| `2026` | `101` | `-0.842` | `-2.342` | `-2.717` | `-3.842` |

### `winsor_p99` — Winsorização simétrica nos percentis p01 / p99 dos retornos brutos (bps)
- **Veredito:** `REPROVADA_MANTER_AGUARDAR` (`AGUARDAR`) | Limites brutos: `[-60.014, 74.0252] bps`
- **Bloqueadores:** `expectativa sob estresse +25% <= 0 (-0.0600 bps); expectativa sob estresse 2x <= 0 (-1.1850 bps); IC 95% inferior liquido (1x) <= 0 (-1.814839 bps); permutacao por blocos liquida (1x) reprovada (p=0.4053); concentracao Top-5 (184.17%) excede teto v3.1 (<= 50%)`

| Ano | `n` | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) |
|---|---:|---:|---:|---:|---:|
| `2022` | `127` | `+2.084` | `+0.584` | `+0.209` | `-0.916` |
| `2023` | `116` | `+1.798` | `+0.298` | `-0.077` | `-1.202` |
| `2024` | `137` | `+0.901` | `-0.599` | `-0.974` | `-2.099` |
| `2025` | `144` | `+4.151` | `+2.651` | `+2.276` | `+1.151` |
| `2026` | `101` | `-0.595` | `-2.095` | `-2.470` | `-3.595` |

### `winsor_mad_3sigma` — Winsorização robusta simétrica em mediana ± 3,0 × (1,4826 × MAD)
- **Veredito:** `REPROVADA_MANTER_AGUARDAR` (`AGUARDAR`) | Limites brutos: `[-67.9661, 71.9791] bps`
- **Bloqueadores:** `expectativa sob estresse +25% <= 0 (-0.1349 bps); expectativa sob estresse 2x <= 0 (-1.2599 bps); IC 95% inferior liquido (1x) <= 0 (-1.864008 bps); permutacao por blocos liquida (1x) reprovada (p=0.4385); concentracao Top-5 (234.84%) excede teto v3.1 (<= 50%)`

| Ano | `n` | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) |
|---|---:|---:|---:|---:|---:|
| `2022` | `127` | `+1.865` | `+0.365` | `-0.010` | `-1.135` |
| `2023` | `116` | `+1.777` | `+0.277` | `-0.098` | `-1.223` |
| `2024` | `137` | `+0.901` | `-0.599` | `-0.974` | `-2.099` |
| `2025` | `144` | `+4.069` | `+2.568` | `+2.193` | `+1.069` |
| `2026` | `101` | `-0.641` | `-2.141` | `-2.516` | `-3.641` |
