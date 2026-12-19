# Relatório de Triagem Pré-Registrada — `HYP-WIN-ORB-VOL-M5-0930-v1` (Ciclo 76, ex-Holdout)

> [!WARNING]
> **Decisão Formal da Hipótese: `FAMILIA_ENCERRADA_EM_AGUARDAR` | Decisão Operacional: `AGUARDAR`**
> - Pré-registro `SHA-256`: `14335e69dc9a8f1970346e83dd7cc3ad3990fe6d56f70b03a2a301aa0454422d` (zero *grid-search*; vedados ajustes finos em caso de descarte).
> - Travas permanentes preservadas: `orders_enabled=False`, `entry_permitted=False`, `fail_closed=True`, `PRUMO_SEED=42`, `WDO.costs_validated=False` (`BLOQUEADO`).
> - Holdout/Embargo (`67` pregões) e Quarentena (`3` pregões: `2024-09-27, 2025-06-03, 2025-08-21`) estritamente excluídos (`0` barras tocadas; **`1178` pregões elegíveis**).
> - 100% em retornos logarítmicos / bps (`1x=1,50 bps`, `+25%=1,875 bps`, `2x=3,00 bps`); nenhum preço retroativo bruto usado para tick ou slippage.

## 1. Especificação Causal Pré-Registrada e Orçamento Computacional

| Parâmetro | Especificação |
|---|---|
| Hipótese | `HYP-WIN-ORB-VOL-M5-0930-v1` |
| Faixa de Abertura (M1) | `09:00–09:30` BRT (`OR_high`, `OR_low`) |
| Janela de Rompimento (M5) | `09:30–11:00` BRT (cruzamento de fechamento M5 para fora do OR, posições não sobrepostas) |
| Filtro Causal de Volatilidade (`t-1`) | `RV_(t-1) > mediana(RV_(t-20..t-1))` em retornos log M1 intradia |
| Confirmação Causal de Volume (`t-1`) | `vol_m5(t, bucket) > mediana(vol_m5(t-20..t-1, bucket))` mesma faixa horária |
| Horizontes Fixos | `H1` (`5 min`) e `H2` (`10 min`) no mesmo pregão |
| DuckDB / RAM RSS Pico | `memory_limit='1GB'`, `threads=2`, RSS pico **`60.99 MB`** (`<< 2560 MB`) |

## 2. Resultado Consolidado (`H1` e `H2`, `seed=42`, Critério de Descarte Imediato)

| Horizonte | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | IC95% (`[Inf, Sup]`) | Perm. Bruto `p` (Bonf.) | Perm. Líq. 1x `p` (Bonf.) | Anos Líq.>0 | Top-5 Share (%) | Decisão |
|---|---:|---:|---:|---:|---:|---|---|---|---|---:|---|
| `H1` (`5m`) | `705` | `-0.8567` | **`-2.3567`** | `-2.7317` | `-3.8567` | `[-3.50196, -1.223506]` | `0.9236` (`1.0`) | `1.0` (`1.0`) | `0/5` | `N/A (PnL<=0)` | **`REPROVADA_DESCARTE_IMEDIATO`** |
| `H2` (`10m`) | `669` | `-0.3770` | **`-1.8770`** | `-2.2520` | `-3.3770` | `[-3.402522, -0.279348]` | `0.6744` (`1.0`) | `0.9867` (`1.0`) | `0/5` | `N/A (PnL<=0)` | **`REPROVADA_DESCARTE_IMEDIATO`** |

## 3. Estabilidade Anual (`2022–2026 ex-Holdout`) e Bloqueadores por Horizonte

### Horizonte `H1` (`5 min`) — `REPROVADA_DESCARTE_IMEDIATO`
- **Pregões avaliados:** `1152` | **Em regime de alta vol causal (`t-1`):** `569` | **Rompimentos antes do filtro de volume:** `988` | **Sinais confirmados:** `705`.
- **Bloqueadores:** `expectativa liquida 1x <= 0 (-2.3567 bps); expectativa sob estresse +25% <= 0 (-2.7317 bps); expectativa sob estresse 2x <= 0 (-3.8567 bps); IC 95% inferior liquido (1x) <= 0 (-3.50196 bps); permutacao liquida sem significancia apos multiplicidade (p=1.0, bonf=1.0); Top-5 share invalido (PnL liquido total <= 0); anos liquidos positivos insuficientes (0/5 < 3/5)`.

| Ano | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `2022` | `149` | `+0.050` | `-1.450` | `-1.825` | `-2.950` | `48.32%` | `42.28%` |
| `2023` | `151` | `-3.427` | `-4.927` | `-5.302` | `-6.427` | `39.07%` | `35.10%` |
| `2024` | `159` | `-1.554` | `-3.054` | `-3.429` | `-4.554` | `48.43%` | `41.51%` |
| `2025` | `137` | `+0.506` | `-0.994` | `-1.369` | `-2.494` | `50.36%` | `46.72%` |
| `2026` | `109` | `+0.770` | `-0.730` | `-1.105` | `-2.230` | `49.54%` | `46.79%` |

### Horizonte `H2` (`10 min`) — `REPROVADA_DESCARTE_IMEDIATO`
- **Pregões avaliados:** `1152` | **Em regime de alta vol causal (`t-1`):** `569` | **Rompimentos antes do filtro de volume:** `937` | **Sinais confirmados:** `669`.
- **Bloqueadores:** `expectativa liquida 1x <= 0 (-1.8770 bps); expectativa sob estresse +25% <= 0 (-2.2520 bps); expectativa sob estresse 2x <= 0 (-3.3770 bps); IC 95% inferior liquido (1x) <= 0 (-3.402522 bps); permutacao liquida sem significancia apos multiplicidade (p=0.9867, bonf=1.0); Top-5 share invalido (PnL liquido total <= 0); anos liquidos positivos insuficientes (0/5 < 3/5)`.

| Ano | Sinais | Bruto (bps) | Líq. 1x (bps) | Líq. +25% (bps) | Líq. 2x (bps) | Acerto Bruto (%) | Acerto Líq. 1x (%) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `2022` | `141` | `+1.464` | `-0.036` | `-0.411` | `-1.536` | `54.61%` | `51.77%` |
| `2023` | `144` | `-3.759` | `-5.258` | `-5.633` | `-6.758` | `39.58%` | `36.11%` |
| `2024` | `151` | `-0.869` | `-2.369` | `-2.744` | `-3.869` | `49.01%` | `45.03%` |
| `2025` | `130` | `+0.755` | `-0.745` | `-1.120` | `-2.245` | `51.54%` | `48.46%` |
| `2026` | `103` | `+1.123` | `-0.377` | `-0.752` | `-1.877` | `47.57%` | `44.66%` |
