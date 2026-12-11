# MANIFESTO PRUMO QUANT (Versão Enxuta & Executável)

## 1. Missão e Travas Permanentes
O **Prumo Quant** é um motor determinístico de pesquisa, validação estatística e governança de risco para contratos futuros da B3 (`WIN` e `WDO`). Seu propósito é identificar apenas estratégias com **vantagem matemática líquida comprovada**, detectar perda de desempenho (*edge decay*) e manter o estado **`AGUARDAR`** sempre que não houver evidência robusta.

### Regras Invioláveis
1. **Autoridade Quantitativa Única em Python:** toda ingestão de dados, cálculo financeiro, teste estatístico e decisão do portão determinístico vivem no núcleo Python (`prumo_engine`). A interface Tauri e ferramentas auxiliares apenas exibem resultados auditados e nunca aprovam operações nem alteram parâmetros.
2. **Travas Congeladas:**
   - `PRUMO_SEED = 42` e `PYTHONHASHSEED = 42`
   - `fail_closed = true`
   - `orders_enabled = false`
   - Estado padrão operacional: `AGUARDAR` (`entry_permitted = false`)
3. **Nenhuma Promoção sem Custos Validados:** qualquer contrato com `costs_validated = false` (caso do `WDO` até auditoria por nota de corretagem real) permanece bloqueado na origem.
4. **Reprodutibilidade e Leveza Local:** toda execução registra *hash* `SHA-256` dos dados, parâmetros e relatórios, com processamento em blocos/Parquet compatível com **8 GB de RAM** e custo zero de execução.

---

## 2. Especificações Contratuais na B3
Toda simulação de PnL, *slippage* e calendário deve obedecer às especificações vigentes da B3 (horário de Brasília):

| Parâmetro | Mini Índice (`WIN`) | Mini Dólar (`WDO`) |
|---|---|---|
| **Tamanho do contrato** | 20% do contrato cheio (`IND`) | US$ 10.000 (20% do contrato cheio `DOL`) |
| **Valor por ponto** | `R$ 0,20` por contrato | `R$ 10,00` por contrato |
| **Variação mínima (*tick*)** | `5` pontos (`R$ 1,00` por contrato) | `0,5` ponto (`R$ 5,00` por contrato) |
| **Pregão regular** | `09:00` às `18:25` (respeitando janela de liquidez e zeragem antes do fechamento) | `09:00` às `18:30` (respeitando janela de liquidez e zeragem antes do fechamento) |
| **Regra de vencimento** | Quarta-feira mais próxima do dia 15 dos meses pares (`G`, `J`, `M`, `Q`, `V`, `Z`) | Primeiro dia útil de cada mês (`F` a `Z`) |
| **Status de custos** | Auditado (`costs_validated = true`) | Bloqueado até auditoria (`costs_validated = false`) |

---

## 3. Disciplina Científica e Dados
* **Pré-Registro Obrigatório (`SHA-256`):** nenhuma hipótese é testada sem registro prévio contendo mecanismo econômico causal (quem está na contraparte e por que a fricção persiste), regra exata, horizontes, critérios de corte e *hash* encadeado.
* **`Trial Ledger` Cumulativo:** todas as tentativas aprovadas e rejeitadas permanecem registradas de forma imutável para contabilizar o número acumulado de testes (`n_trials`) e impedir *p-hacking*.
* **Higiene de Dados:** séries armazenadas em Parquet particionado, com bloqueio automático de pregões que apresentem lacunas de horário, duplicações, timestamps fora de ordem ou OHLC inválido.
* **Prioridade a Sinais de Fluxo e Microestrutura:** após esgotar barras OHLCV agregadas sem vantagem líquida, novas hipóteses devem priorizar desequilíbrio de livro (`OBI`/`OFI`), agressão de fluxo (*times & trades*), absorção passiva e janelas de liquidez/rolagem.

---

## 4. Pipeline Eliminatório de 5 Estágios
A avaliação é sequencial e *fail-closed*. Reprovação em qualquer etapa encerra o ciclo em `approved = false` e mantém `AGUARDAR`.

### Estágio 1  Sinal Bruto, Custos Reais e Proteção Intradiária
* **Triagem bruta:** verificação de expectativa bruta em horizontes curtos antes de otimizar regras.
* **Custos e atritos reais:** cálculo do resultado **líquido** descontando corretagem, emolumentos e registro da B3, *spread* bid-ask, *slippage* adverso por *tick* (incluindo estresse 2x/3x) e penalidade de latência.
* **Controles intradiários:** bloqueio de pregões de vencimento/rolagem quando aplicável, *daily stop*, trava por sequência de perdas e zeragem compulsória antes do encerramento do pregão.

### Estágio 2  Validação Estatística Interna (`seed = 42`)
Apenas séries líquidas aprovadas no Estágio 1 avançam, exigindo aprovação simultânea em todos os critérios:
* **Correção para múltiplos testes (`DSR >= 0,95` e/ou `block bootstrap` `p < 0,05`):** calculada sobre o histórico acumulado real do `Trial Ledger` e ajustada para assimetria, curtose e dependência serial.
* **Suficiência amostral (`MinTRL`):** o tamanho mínimo de histórico exigido pelo `MinTRL` prevalece sobre qualquer piso fixo de operações.
* **`CPCV` com *purge* e *embargo*:** validação cruzada combinatória sem vazamento temporal, exigindo taxa de caminhos positivos `>= 0,60`.
* **`PBO < 0,40`:** probabilidade de *overfitting* estimada via `CSCV` sobre a matriz real `T x M` de candidatos.
* **Estabilidade e concentração:** perturbações de `5%` nos parâmetros não podem colapsar o resultado líquido, e os 5 melhores trades não podem concentrar mais de `50%` do lucro total.

### Estágio 3  Fora da Amostra (`OOS`) e Regimes
* Avaliação em janela histórica isolada nunca usada na descoberta, respeitando `MinTRL` (e piso mínimo absoluto de operações `OOS`).
* Decomposição obrigatória por **volatilidade**, **tendência vs. lateralidade**, **faixa horária do pregão** e **proximidade de vencimento**, rejeitando estratégias cuja expectativa inverta ou dependa de um único regime.

### Estágio 4  *Paper Trading*, Guardiões de Feed e *Edge Decay*
* Execução simulada fiel ao fluxo mantendo `orders_enabled = false`, confrontando *slippage*, taxa de preenchimento, latência real e PnL líquido contra o modelo teórico.
* **Detector sequencial de deriva (`Page-Hinkley` / `CUSUM`):** qualquer quebra persistente na média dos retornos líquidos dispara `DRIFT_ALERT` e suspende imediatamente a elegibilidade.
* **Guardiões de feed ao vivo:** *watchdog* de desconexão, bloqueio de dados antigos (*stale data*), sincronização de relógio, deduplicação na reconexão e reconciliação de estado.

### Estágio 5  Portão Determinístico (`safety.py`)
* `evaluate_gate` libera elegibilidade simulada apenas quando Estágios 14 estão aprovados, `costs_validated = true`, `drift_clear = true` e os *hashes* de dados, configuração e versão conferem. Caso contrário, retorna `AGUARDAR` (`entry_permitted = false`).

---

## 5. Testes Negativos e Critério Formal de Desistência
* **`Safety Invariant Suite`:** suíte automatizada que injeta custos não validados, dados antigos, falhas de linhagem, quebra de conexão e tentativas de alteração de risco, exigindo `AGUARDAR` em 100% dos cenários.
* **Critério Formal de Desistência:** se, após ciclos pré-registrados sobre dados limpos e custos reais, nenhuma hipótese atingir os critérios estatísticos e financeiros líquidos deste Manifesto, a linha de pesquisa é encerrada e o sistema permanece disciplinadamente em `AGUARDAR`.
