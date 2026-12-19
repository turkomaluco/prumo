# Relatório de Triagem Pré-Registrada — `HYP-WIN-VOL-COMP-D1-v1` (Ciclo 78, D1 ex-Holdout)

> [!WARNING]
> **Decisão Formal da Hipótese: `FAMILIA_ENCERRADA_EM_AGUARDAR` | Decisão Operacional: `AGUARDAR`**
> - Pré-registro `SHA-256`: `98052cfdc7a054a6a0b980bb9862dfa267c800331af2f64d70597c66a68d46bf` (zero *grid-search*; vedados ajustes finos em caso de descarte).
> - Travas permanentes preservadas: `orders_enabled=False`, `entry_permitted=False`, `fail_closed=True`, `PRUMO_SEED=42`, `WDO.costs_validated=False` (`BLOQUEADO`).
> - Holdout/Embargo (`67` pregões) e Quarentena (`3` pregões: `2024-09-27, 2025-06-03, 2025-08-21`) estritamente excluídos (`0` barras tocadas; **`1178` pregões elegíveis**; `1` transições em fronteira de exclusão puladas).
> - Agregação diária regular (`09:00–18:25` BRT, descartando barras pós-fechamento) e cálculos 100% em retornos logarítmicos / bps (`1x=1,50 bps`, `+25%=1,875 bps`, `2x=3,00 bps`).

## 1. Resumo Consolidado (`seed=42`, Critério de Descarte Imediato)

| Métrica | Resultado | Critério Pré-Registrado |
|---|---:|---|
| Sinais (`N`) | **`322`** | `>= 100` |
| Expectativa Bruta (bps) | `+4.3962` | `> 0` |
| Expectativa Líq. `1x` (`-1,50 bps`) | **`+2.8962`** | `> 0` |
| Expectativa Líq. `+25%` (`-1,875 bps`) | `+2.5212` | `> 0` |
| Expectativa Líq. `2x` (`-3,00 bps`) | `+1.3962` | `> 0` |
| IC 95% Líq. `1x` (`[Inf, Sup]`) | `[-6.958891, 13.175677]` | `Inf > 0` |
| Permutação Bruto `p` / Líq. `1x` `p` | `0.1628` / **`0.2824`** | `p_liq < 0,05` |
| Anos Líq. `1x > 0` (`2022–2026 ex-Holdout`) | **`2/5`** | `>= 3/5` |
| Top-5 Share Líq. `1x` | **`179.95%`** (`passes=False`) | `<= 50%` |
| Acerto Bruto / Líq. `1x` / PF Líq. `1x` | `50.00%` / `49.38%` / `1.0683` | — |
| DuckDB / RAM RSS Pico | `memory_limit='1GB'`, `threads=2`, **`52.15 MB`** | `<= 2560 MB` |

**Bloqueadores:** `IC 95% inferior liquido (1x) <= 0 (-6.958891 bps); permutacao liquida sem significancia (p=0.2824 >= 0.05); Top-5 share (179.95%) excede teto v3.1 (<= 50%); anos liquidos positivos insuficientes (2/5 < 3/5)`

## 2. Estabilidade Anual (`2022–2026 ex-Holdout`)

| Ano | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `2022` | `71` | `+9.449` | `+7.949` | `+7.574` | `+6.449` | `50.70%` | `50.70%` |
| `2023` | `75` | `+15.760` | `+14.260` | `+13.885` | `+12.760` | `52.00%` | `52.00%` |
| `2024` | `66` | `-3.492` | `-4.992` | `-5.367` | `-6.492` | `50.00%` | `48.48%` |
| `2025` | `63` | `-0.011` | `-1.511` | `-1.886` | `-3.011` | `50.79%` | `49.21%` |
| `2026` | `47` | `-4.386` | `-5.886` | `-6.261` | `-7.386` | `44.68%` | `44.68%` |
