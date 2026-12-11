# MANIFESTO PRUMO QUANT

## 1. Missão e Princípios Inegociáveis de Governança
O **Prumo** existe para cumprir exatamente três capacidades fundamentais:
1. Encontrar oportunidades quantitativas que tenham **vantagem matemática líquida demonstrada**;
2. Reconhecer rapidamente quando essa vantagem desaparece (*edge decay*);
3. Ter disciplina absoluta para **não operar (`AGUARDAR`)** quando não houver vantagem comprovada.

### Regras Permanentes de Autoridade e Segurança
* **Python como fonte única da verdade quantitativa:** nenhum modelo de IA, interface visual ou módulo auxiliar pode contornar os controles estatísticos e de risco nem autorizar ordens ignorando o motor.
* **Desacoplamento arquitetural (`Prumo Quant Research Core` vs. Interface Tauri):** toda a ingestão de dados, auditoria de custos, pesquisa, estatística e decisão do portão determinístico vivem isolados no motor em Python; a interface em Tauri apenas consome e exibe os resultados auditados.
* **Travas permanentes ativas:** `seed = 42` (`PYTHONHASHSEED=42`, `PRUMO_SEED=42`), `fail_closed = true` e `orders_enabled = false` em toda pesquisa, validação e simulação.
* **Estado padrão em `AGUARDAR`:** sem vantagem líquida estatisticamente demonstrada fora da amostra e após custos reais, o resultado permanece `approved = false` e a decisão operacional permanece `AGUARDAR` (`entry_permitted = false`).
* **Reprodutibilidade integral:** toda execução deve registrar `seed`, commit Git, versões relevantes e *hash* (`SHA-256`) dos dados, configurações e experimentos.
* **Custo zero e adequação ao hardware local:** operação sem dependência obrigatória de APIs/serviços pagos e calibrada para rodar com folga no ambiente local (Windows 64-bit, Intel Celeron 6305, 8 GB de RAM).
* **Prioridade imediata de auditoria tarifária (`WDO` e `WIN`):** manter `AGUARDAR` e bloquear contratos sem custos auditados (`costs_validated = false`, caso atual do `WDO`) é obrigatório para segurança, mas a auditoria completa de tarifas e custos reais de `WIN` e `WDO` deve ser priorizada para destravar simulações líquidas honestas sem relaxar a segurança.

---

## 2. Especificações Oficiais de Referência na B3
Toda simulação, cálculo de PnL e regra de calendário deve respeitar rigorosamente os parâmetros contratuais da B3:
* **Mini Índice (`WIN`):**
  * **Tamanho:** 20% do contrato cheio de Ibovespa (`IND`).
  * **Valor do ponto:** `R$ 0,20` por contrato.
  * **Variação mínima (*tick*):** `5` pontos (`R$ 1,00` por contrato).
  * **Pregão regular:** `09:00` às `18:25` (horário de Brasília), respeitando janelas de liquidez e zeragem compulsória antes do encerramento.
  * **Vencimento:** quarta-feira mais próxima do dia 15 dos meses pares (`G` Fev, `J` Abr, `M` Jun, `Q` Ago, `V` Out, `Z` Dez).
* **Mini Dólar (`WDO`):**
  * **Tamanho:** `US$ 10.000` (20% do contrato cheio `DOL` de `US$ 50.000`).
  * **Valor do ponto:** `R$ 10,00` por contrato.
  * **Variação mínima (*tick*):** `0,5` ponto (`R$ 5,00` por contrato).
  * **Pregão regular:** `09:00` às `18:30` (horário de Brasília), respeitando janelas de liquidez e zeragem compulsória antes do encerramento.
  * **Vencimento:** primeiro dia útil de cada mês (`F` a `Z`).

---

## 3. Disciplina Científica, Pré-Registro e Dados
* **Pré-registro obrigatório (`SHA-256`) antes do teste:** nenhuma hipótese pode ser rodada sem registro escrito prévio contendo intuição econômica/microestrutural, regra exata, horizontes/janelas, critérios de aprovação, data e *hash* encadeado.
* **`Trial Ledger` (registro permanente de tentativas):** todas as hipóteses aprovadas e rejeitadas, parâmetros testados, resultados brutos e líquidos e número acumulado de tentativas devem ser registrados para impedir *p-hacking* e manter o `DSR` honesto.
* **Exigência de justificativa econômica causal:** toda hipótese deve explicitar quem está do outro lado da operação, qual ineficiência ou fricção de mercado é explorada e por que ela persiste. Padrões puramente gráficos sem mecanismo econômico são descartados.
* **Prioridade a fontes de sinal informativas:** para `WIN` e `WDO`, priorizar hipóteses baseadas em fluxo agressivo vs. passivo, desequilíbrio e absorção do *book*, leilões de abertura e fechamento, relações/spreads entre `WIN`, `WDO` e ativos globais de referência, e efeitos de rolagem e vencimento.
* **Dados imutáveis, qualidade por pregão e eficiência em 8 GB de RAM:** armazenar séries brutas imutáveis com verificação de integridade por pregão (bloqueando dias com lacunas de *book*, duplicações ou divergência de *timestamps*) em **Parquet particionado**, usando leitura seletiva de colunas e processamento em blocos/*streaming* (como DuckDB com limite de memória ou Polars *lazy/streaming*) para não exceder os 8 GB de RAM.

---

## 4. Pipeline Eliminatório de Promoção de Estratégias (5 Estágios)
O avanço de qualquer hipótese ocorre por funil eliminatório estrito sob `fail_closed = true` e `seed = 42`: falhar em qualquer estágio encerra a avaliação em `approved = false` e mantém `AGUARDAR`. Nenhum indicador estatístico compensa custos irreais.

### Estágio 1  Sinal Bruto por Horizonte, Custos Reais e Regras de Execução
* **Filtro rápido de sinal bruto:** antes de otimizar execução, medir o retorno bruto em horizontes definidos (`1`, `5`, `15` e `60` minutos). Sem vantagem estatística bruta relevante, a hipótese é descartada cedo.
* **Custos e atritos operacionais reais:** calcular o PnL **líquido** descontando corretagem, emolumentos e taxas de registro da B3, *spread* bid-ask, *slippage* realista por *tick* e penalidade de latência. Enquanto `costs_validated` for `false` para um ativo (como no `WDO` pendente de auditoria tarifária), qualquer promoção permanece bloqueada (`require_validated_costs = True`).
* **Regras de execução e proteção intradiária:** tratamento explícito de rolagem/lacunas de vencimento, *daily stop*, trava por sequência de perdas e zeragem compulsória antes do fechamento do pregão regular.

### Estágio 2  Validação Estatística Interna (`seed = 42`)
Somente séries líquidas aprovadas no Estágio 1 avançam para a suíte determinística (`validation.py`), exigindo aprovação simultânea em todos os critérios:
* **`DSR >= 0,95` (*Deflated Sharpe Ratio*):** avaliado contabilizando o total de tentativas registradas no `Trial Ledger` e corrigido para assimetria ($\gamma_3$) e curtose ($\gamma_4$).
* **`MinTRL` (*Minimum Track Record Length*) como critério dominante:** sob retornos intradiários de caudas pesadas e não normais, o tamanho amostral exigido pelo `MinTRL` prevalece como critério dominante de suficiência estatística; `OOS >= 30` atua apenas como piso mínimo absoluto, nunca como substituto do `MinTRL`.
* **`CPCV` com *purge* e *embargo*:** validação cruzada combinatória expurgada e com embargo contra vazamento temporal, exigindo taxa de caminhos positivos `>= 0,60`.
* **`PBO < 0,40` (*Probability of Backtest Overfitting*):** estimado via CSCV sobre a matriz real `T x M` de candidatos.
* **Estabilidade paramétrica:** pequenas perturbações nos parâmetros não podem colapsar o resultado líquido nem concentrar todo o lucro em poucos eventos isolados.

### Estágio 3  Teste Fora da Amostra (`OOS` e Quebra de Regimes)
* **Isolamento temporal e de regimes:** avaliar em janelas históricas nunca consultadas na descoberta e segmentar por regimes de volatilidade, direção (tendência/lateralidade), horários do pregão e proximidade de vencimentos, respeitando o requisito dominante do `MinTRL` e o piso de `30` operações `OOS`.

### Estágio 4  *Paper Trading*, Guardiões de *Feed* e Vigilância de *Edge Decay*
Aprovada fora da amostra, a estratégia entra em execução simulada em tempo real (ou *replay* determinístico fiel ao fluxo) mantendo `orders_enabled = false`:
* **Confronto teórico vs. simulado em tempo real:** monitoramento contínuo de *slippage* observado vs. previsto, taxa de preenchimento, latência real e aderência do PnL líquido.
* **Detector sequencial de *edge decay* (`drift_monitor.py`):** teste unilateral (**Page-Hinkley / CUSUM**) sobre a série ordenada de retornos líquidos por operação; qualquer ultrapassagem do limiar calibrado dispara `DRIFT_ALERT` / `sequential_drift_detected = True` e interrompe imediatamente a elegibilidade.
* **Controles obrigatórios na etapa de *feed* ao vivo (`ProfitDLL`):** quando o feed ao vivo estiver ativo, o núcleo deve operar com *feed watchdog* (detecção de interrupção), *stale data detector* (bloqueio de sinais com cotações antigas), *reconnect manager* sem duplicação de eventos, sincronização de relógio/timestamps, reconciliação de posições simuladas e *crash recovery* atômico.

### Estágio 5  Portão Determinístico de Aprovação ou Rejeição (`safety.py`)
* **Decisão exclusiva em `evaluate_gate`:** somente estratégias aprovadas cumulativamente nos Estágios 1 a 4, com custos auditados (`costs_validated = true`), sem alerta de deriva (`drift_clear = true`) e com integridade de dados, *hash* e versão verificada podem ser promovidas; qualquer falha força imediatamente `decision = "AGUARDAR"` e `entry_permitted = False`.

---

## 5. `Safety Invariant Suite` e Critério Formal de Desistência
* **`Safety Invariant Suite` (testes negativos obrigatórios):** a suíte automatizada de testes deve tentar deliberadamente injetar evidências falsas, enviar custos não validados, simular *timestamps* antigos, alterar limites de risco externamente, reutilizar sinais vencidos e simular perda de conexão  exigindo **`AGUARDAR`** em 100% desses cenários.
* **Critério formal de desistência:** se, após ciclos disciplinados e pré-registrados de pesquisa com dados auditados e custos reais, nenhuma hipótese atingir os critérios de vantagem líquida estatística e estabilidade exigidos por este manifesto, a linha de pesquisa deve ser encerrada ou redefinida em `AGUARDAR` em vez de forçar regras sem vantagem real.
