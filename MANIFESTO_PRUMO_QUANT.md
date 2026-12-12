# PRUMO QUANT — MANIFESTO DE ENGENHARIA, GOVERNANÇA E EVOLUÇÃO QUANTITATIVA (v3.1)

**DESCUBRIR. COMPROVAR. MONITORAR. PRESERVAR.**

| Parâmetro de Governança | Especificação Oficial |
|---|---|
| **Versão Canônica** | `v3.1` (substitui e consolida a v3.0 como única fonte de verdade ativa) |
| **Data de Consolidação** | 12 de dezembro de 2026 |
| **Mercados Alvo** | B3 — Mini-Índice (`WIN`) e Mini-Dólar (`WDO`) |
| **Arquitetura** | Python Quantitative Research Core + Tauri Desktop |
| **Ambiente de Referência** | Windows 64-bit • Intel Celeron 6305 • 8 GB RAM |
| **Modo de Operação** | Pesquisa, validação estatística, monitoramento e simulação prospectiva |
| **Situação Operacional** | **NÃO LIBERADO PARA OPERAÇÃO REAL (`ORDERS_ENABLED = False`)** |

> **Objetivo Principal:** Encontrar vantagens matemáticas reais nos mercados `WIN` e `WDO`, demonstrar sua capacidade de produzir expectativa líquida positiva após todos os custos e detectar rapidamente quando essas vantagens se deterioram ou desaparecem. A inteligência do Prumo não será medida pela quantidade de estratégias, indicadores ou sinais produzidos, mas pela qualidade científica das vantagens que descobre, comprova e preserva.

---

## 1. Identidade, Missão e Princípio Soberano

### 1.1. O que é o Prumo Quant
O Prumo Quant é uma plataforma independente de pesquisa quantitativa, inteligência de mercado, validação estatística e monitoramento de vantagens matemáticas. Sua finalidade não é gerar sinais frequentes de compra e venda, mas investigar se determinadas condições de mercado apresentam expectativa matemática líquida positiva, considerando custos, riscos e restrições reais de execução.

O Prumo deverá ser capaz de: (1) observar o comportamento de `WIN` e `WDO`; (2) identificar padrões e anomalias; (3) formular hipóteses verificáveis; (4) investigar hipóteses automaticamente; (5) comprovar ou rejeitar resultados com rigor estatístico; (6) mapear os regimes em que cada vantagem funciona; (7) monitorar estabilidade continuamente; (8) bloquear estratégias degradadas; (9) aprender sem reutilizar indevidamente dados de teste; e (10) permanecer em **`AGUARDAR`** na ausência de evidência suficiente.

### 1.2. O que o Prumo não é
* Um gerador de sinais para manter o usuário ocupado ou um sistema que busca operações diárias por obrigação.
* Um otimizador que ajusta parâmetros até fabricar curvas históricas atraentes.
* Um robô que confunde acerto histórico com expectativa futura.
* Uma inteligência artificial autorizada a decidir que uma estratégia é lucrativa ou a liberar ordens.
* Um sistema que aumenta exposição para recuperar perdas ou sacrifica segurança por frequência operacional.

### 1.3. Princípio Soberano
Nenhuma operação merece ser realizada apenas porque existe uma oportunidade aparente. Ela precisa apresentar vantagem matemática demonstrável e compatível com os controles de risco. A decisão **`AGUARDAR`** é um resultado válido e, frequentemente, o resultado mais correto.

---

## 2. Governança Documental e Padronização de Nomenclatura `[INCREMENTO V3.1]`
Para eliminar ambiguidades entre o diretório local (`C:\Projetos\prumo`), o repositório remoto no GitHub e as sessões de desenvolvimento autônomo, fica estabelecida a nomenclatura única abaixo:

| Artefato / Identificador | Padrão Oficial (`v3.1`) | Regra de Uso |
|---|---|---|
| **Documento Canônico** | `MANIFESTO_PRUMO_QUANT.md` | Versão interna marcada como `v3.1`. Versões anteriores vão para `docs/archive/`. |
| **Módulos Python** | `snake_case` | Ex.: `data_engine`, `validation_engine`, `drift_monitor`, `risk_engine`. |
| **Estados de Estratégia** | `UPPER_SNAKE_CASE` | Ex.: `IDEA`, `RESEARCH`, `VALIDATING`, `PAPER_TRADING`, `DEGRADED`, `SUSPENDED`. |
| **Estados de Decisão** | `AGUARDAR` / `SINAL_APROVADO` / `BLOQUEADO` | Sem sinônimos paralelos na interface Tauri ou nos logs estruturados. |
| **Travas de Ambiente** | `PRUMO_SEED`, `PYTHONHASHSEED`, `FAIL_CLOSED`, `ORDERS_ENABLED` | Nomes exatos em variáveis de ambiente, arquivos de configuração e testes. |
| **Identificador de Hipótese** | `HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>` | Ex.: `HYP-WDO-MICRO-001-v1`. Qualquer alteração exige incremento de versão. |

---

## 3. Hierarquia de Autoridade e Separação Arquitetural

| Componente | Responsabilidade Principal | Nível de Autoridade |
|---|---|---|
| **Python Quant Core** | Cálculos oficiais, estatística, estados e decisões quantitativas | **Soberana** |
| **Risk Engine** | Limites de exposição, travas de segurança e bloqueios operacionais | **Veto obrigatório** |
| **Validation Engine** | Comprovação estatística independente e controle de viés | **Certificadora** |
| **Drift Monitor** | Detecção contínua de degradação e mudança de regime | **Supervisora** |
| **Data Engine** | Ingestão, auditoria de integridade, rolagem e custos | **Técnica** |
| **Research Engine** | Formulação e investigação sistemática de hipóteses | **Propositiva** |
| **IA Local / Externa** | Análise exploratória, organização e sugestão de hipóteses | **Não soberana** |
| **Tauri Desktop** | Visualização, explicabilidade e auditoria humana | **Não soberana** |

Somente o núcleo Python pode calcular métricas oficiais, aprovar ou rejeitar hipóteses, promover estágios e acionar bloqueios. Nenhum resultado produzido por IA será aceito como evidência estatística sem reprodução independente pelo motor Python, e a interface Tauri nunca executará cálculos quantitativos paralelos.

---

## 4. Objetivo Quantitativo e Expectativa Líquida
O objetivo do Prumo não é maximizar o número de operações nem o retorno bruto de um backtest, mas maximizar a probabilidade de encontrar vantagens estatisticamente sustentáveis, financeiramente positivas após custos, reproduzíveis e monitoráveis:

$$E_{\text{líquida}} = P(W) \times G - P(L) \times L - C$$

Onde $P(W)$ é a probabilidade de ganho, $G$ é o ganho médio bruto, $P(L)$ é a probabilidade de perda, $L$ é a perda média bruta e $C$ é o custo total médio por operação (incluindo corretagem, emolumentos e taxas de registro da B3, *spread* observado e *slippage* estimado). É estritamente proibido apresentar uma estratégia como lucrativa com base apenas em resultados brutos.

### 4.1. As 20 Métricas Obrigatórias por Estratégia
Toda estratégia avaliada deverá registrar definições padronizadas para: (1) Expectativa líquida por operação; (2) Resultado líquido acumulado; (3) Taxa de acerto; (4) Ganho médio; (5) Perda média; (6) Profit Factor líquido; (7) Drawdown máximo; (8) Drawdown médio; (9) Sequências máximas de perdas; (10) Sharpe Ratio; (11) Sortino Ratio; (12) Distribuição dos retornos (assimetria e curtose); (13) Intervalos de confiança; (14) Número de operações; (15) Tempo de exposição; (16) Custos totais; (17) Sensibilidade ao *slippage*; (18) Desempenho por período e regime; (19) Capacidade estimada de execução; e (20) Risco de deterioração. Nenhuma métrica isolada autoriza promoção.

---

## 5. Especificações dos Mercados, Custos e Rolagem B3

| Instrumento | Especificação Contratual | Regra de Auditoria e Custos |
|---|---|---|
| **`WIN` (Mini-Índice)** | `R$ 0,20` por ponto • Tick mínimo de `5` pontos (`R$ 1,00` por tick) • Pregão `09:00–18:25` BRT | Custos centralizados em tabela versionada (`costs_validated = true`); *slippage* mínimo de 1 tick em simulações conservadoras. |
| **`WDO` (Mini-Dólar)** | `US$ 10.000` de valor nocional • `R$ 10,00` por ponto • Tick mínimo de `0,5` ponto (`R$ 5,00` por tick) • Pregão `09:00–18:30` BRT | Tarifas B3 auditadas por faixa de volume (`costs_validated = false` até auditoria por nota SINACOR real); *slippage* mínimo de `0,5` ponto e penalidade adicional em horários de baixa liquidez. |

### 5.1. Protocolo Formal de Rolagem de Contratos (`WIN` e `WDO`) `[INCREMENTO V3.1]`
Para evitar distorções artificiais de preço, lacunas de liquidez e falsos disparos do `Drift Monitor` durante o vencimento de contratos futuros na B3, o `Data Engine` deverá aplicar regras explícitas e auditáveis de rolagem:
* **Critério de transição:** a migração do contrato vigente para o próximo vencimento líquido ocorrerá quando o volume financeiro ou contratos em aberto do vencimento seguinte superar o atual no fechamento do pregão anterior, respeitando o calendário oficial da B3 (quarta-feira mais próxima do dia 15 nos meses pares para `WIN`; primeiro/último dia útil conforme calendário oficial B3 de vencimento mensal para `WDO`).
* **Proibição de operação na janela crítica:** novas entradas ficam bloqueadas nos últimos `30` minutos de negociação do dia de vencimento do contrato que expira, e posições simuladas devem ser encerradas antes da liquidação.
* **Série contínua auditada:** toda série contínua utilizada em pesquisa deve preservar tanto o **preço bruto** quanto o **fator de ajuste** aplicado, impedindo sinais gerados por saltos contábeis entre vencimentos.

---

## 6. Data Engine — Integridade, Proveniência e Fail-Closed
A qualidade da pesquisa nunca poderá superar a qualidade dos dados. O `Data Engine` auditará obrigatoriamente: dados ausentes, duplicidades, sequências temporais inválidas, *timestamps* inconsistentes, dados atrasados, valores impossíveis, mudanças de contrato, ajustes de vencimento, mudanças de sessão, lacunas de negociação e divergências entre fontes.
* **Proveniência obrigatória:** todo conjunto de dados deve registrar fonte, instrumento, período coberto, data de aquisição, data de processamento, frequência, versão do esquema, *hash* `SHA-256` de integridade e **log de registros removidos com justificativa**.
* **Política `FAIL_CLOSED = True`:** dados inválidos, atrasados, divergentes, sem proveniência ou com falha de auditoria bloqueiam imediatamente qualquer geração de sinal ou promoção de estratégia.

---

## 7. Research Engine — Descoberta e Controle de Experimentos
O `Research Engine` investigará seis famílias prioritárias sem depender exclusivamente de indicadores técnicos clássicos: **(A) Microestrutura** (desequilíbrio de livro, agressão, absorção e filas); **(B) Comportamento de preços** (reversão, rompimentos, falsos rompimentos e volatilidade); **(C) Sazonalidade intradiária** (abertura, faixas horárias e fechamento); **(D) Relações entre mercados** (`WIN` vs. `WDO` e índices/moedas globais); **(E) Eventos macroeconômicos** (juros, inflação, emprego e leilões); e **(F) Regimes de mercado**.

Toda hipótese exigirá registro formal prévio contendo identificador único (`HYP-<MERCADO>-<FAMILIA>-<NNN>-v<X>`), data/hora, instrumento, família, fundamentação econômica, regra matemática exata, variáveis, condições de entrada e saída, horizonte, modelo de custos, critérios prévios de sucesso e rejeição, método de validação, limites de parâmetros e *hash* da especificação. É estritamente proibido ocultar testes malsucedidos; o contador global de tentativas alimentará diretamente a correção para múltiplos testes.

---

## 8. Validation Engine e Limiares Estatísticos Congelados `[INCREMENTO V3.1]`
O `Validation Engine` atua como barreira científica independente entre a descoberta e qualquer aprovação para simulação prospectiva. Todas as implementações de `DSR` (*Deflated Sharpe Ratio*), `MinTRL` (*Minimum Track Record Length*), `CPCV` (*Combinatorial Purged Cross-Validation* com *purge* e *embargo*) e `PBO` (*Probability of Backtest Overfitting*) devem possuir testes unitários contra casos matemáticos de referência.

Para evitar flexibilização de critérios durante pesquisas ou sessões autônomas, ficam estabelecidos os seguintes limiares mínimos padrão congelados em `governance/policies/validation_thresholds.yaml` (que podem ser endurecidos, mas nunca afrouxados):

| Controle Estatístico | Limiar Padrão `v3.1` | Finalidade e Regra de Bloqueio |
|---|---|---|
| **Expectativa Líquida (OOS)** | `> 0` com `IC 95%` inferior `> 0` | Rejeita vantagens que desaparecem após custos reais e *slippage*. |
| **Deflated Sharpe Ratio (`DSR`)** | `DSR >= 0,95` (probabilidade) | Corrige o Sharpe pelo número total de tentativas e assimetria/curtose. |
| **Probability of Backtest Overfitting (`PBO`)** | `PBO <= 0,10` (máximo 10%) | Bloqueia estratégias com alta probabilidade de sobreajuste combinatório. |
| **Minimum Track Record Length (`MinTRL`)** | Amostra OOS `>= 1,2 × MinTRL` | Impede aprovações baseadas em amostras curtas (ex.: regra arbitrária de 30 trades). |
| **Purge e Embargo no `CPCV`** | `Purge >= horizonte máximo`; `Embargo >= 1%` | Elimina vazamento temporal entre dobras de treino e validação. |
| **Sensibilidade a Custos** | Lucrativa com `+25%` de custo/*slippage* | Garante margem de segurança contra piora na execução real. |

---

## 9. Ciclo de Vida, Drift Monitor e Regime Engine
Cada estratégia transita exclusivamente por estados formais registrados pelo Python:

`IDEA` → `RESEARCH` → `REJECTED` / `INCONCLUSIVE` / `VALIDATING` → `APPROVED_RESEARCH` → `PAPER_TRADING` → `MONITORING` → `DEGRADED` → `SUSPENDED` → `RETIRED`.

O histórico de transições é imutável.

O `Drift Monitor` opera continuamente combinando **Page-Hinkley**, **CUSUM**, janelas móveis de expectativa líquida, monitoramento de *slippage* e mudança de distribuição, classificando a estabilidade em **`NORMAL`**, **`ALERTA`**, **`DEGRADADO`** ou **`SUSPENSO`**. A suspensão é automática quando os limites de degradação são atingidos, exigindo revalidação formal para retorno. O `Regime Engine` classifica volatilidade, direcionalidade, liquidez e contexto macroeconômico usando apenas dados disponíveis até o instante da decisão, sem jamais aprovar estratégias por si só.

---

## 10. Risk Engine, IA Assistiva e Travas Permanentes
O `Risk Engine` mantém autoridade de veto obrigatório sobre limites de exposição, contratos, perda diária, *drawdown*, risco por operação, operações simultâneas, correlação entre estratégias e integridade de conexão/dados. A `AI Research Layer` prioriza ferramentas locais/gratuitas de baixo consumo e atua apenas como assistente de pesquisa: toda sugestão segue o fluxo `IA sugere → Python registra → Research Engine testa → Validation Engine comprova → Risk Engine verifica → Python decide`.

> **Travas Permanentes Obrigatórias:** Os parâmetros `PRUMO_SEED = 42`, `PYTHONHASHSEED = 42`, `FAIL_CLOSED = True` e `ORDERS_ENABLED = False` são verificados na inicialização e durante todo o ciclo de execução. Qualquer divergência interrompe o processo imediatamente.

---

## 11. Orçamento Computacional e Engenharia para Hardware Local `[INCREMENTO V3.1]`
Considerando o ambiente de referência (**Intel Celeron 6305, 8 GB RAM, Windows 64-bit**), o código Python deverá obedecer a limites operacionais rígidos:
* **Teto de memória por execução:** máximo de **`2,5 GB` de RAM** por processo quantitativo, utilizando leitura em blocos (*chunks*), tipos numéricos compactos (`float32`/`int32` quando aplicável) e armazenamento colunar leve (Parquet).
* **Isolamento entre monitoramento e pesquisa pesada:** rotinas de `CPCV` e varredura de hipóteses não podem rodar simultaneamente ao monitoramento prospectivo em tempo real.
* **Paralelismo controlado:** limitar *workers* paralelos (`max_workers <= 2`) apenas a tarefas CPU-bound comprovadamente beneficiadas, priorizando cache determinístico em disco indexado por *hash*.

---

## 12. Testes Obrigatórios e Bateria de Falhas Negativas `[INCREMENTO V3.1]`
Nenhuma alteração no núcleo Python ou na interface Tauri será aceita sem aprovação na suíte automatizada (`pytest`), que deve incluir obrigatoriamente:
1. **Teste de bloqueio de ordens:** tentar forçar `ORDERS_ENABLED = True` ou enviar ordem sem autorização válida e verificar aborto imediato.
2. **Teste de falha fechada (`fail_closed`):** injetar dados com *timestamp* fora de ordem, valores `NaN`, lacunas de pregão ou atraso simulado e confirmar bloqueio de sinais.
3. **Teste de vazamento temporal (*look-ahead*):** verificar que o truncamento de dados futuros não altera nenhuma decisão tomada em instantes anteriores.
4. **Teste de determinismo:** reexecutar hipótese e validação com `seed = 42` e comprovar igualdade exata de métricas e *hashes*.
5. **Teste de contorno de risco:** simular excesso de contratos, perda diária ultrapassada ou estratégia em estado `SUSPENDED` e validar veto do `Risk Engine`.

---

## 13. Interface Tauri, Paper Trading e Roadmap com Gates
A interface Tauri Desktop deve exibir o estado geral do sistema, integridade dos dados, status das travas, estratégias por estágio, detectores de *drift* e explicabilidade completa de cada decisão `AGUARDAR`, `SINAL_APROVADO` ou `BLOQUEADO` (sem executar cálculos quantitativos paralelos). Toda estratégia aprovada historicamente passa obrigatoriamente por *Paper Trading* prospectivo comparando expectativa, frequência, custos e *slippage* previstos contra observados.

| Fase | Escopo Principal | Critério de Aceitação (Gate Obrigatório) `[INCREMENTO V3.1]` |
|---|---|---|
| **Fase 1** | Fundação quantitativa e dados | Data Engine com SHA-256, rolagem WIN/WDO, custos auditados, registro de hipóteses e 100% dos testes negativos passando. |
| **Fase 2** | Pesquisa avançada | Execução reproduzível das 6 famílias de hipóteses com contador global de experimentos e controle de memória (`<= 2,5 GB`). |
| **Fase 3** | Comprovação estatística | `DSR`, `MinTRL`, `CPCV` e `PBO` validados contra casos de referência e limiares congelados ativos. |
| **Fase 4** | Inteligência adaptativa | `Page-Hinkley`, `CUSUM` e `Regime Engine` detectando degradação sintética e disparando suspensão automática. |
| **Fase 5** | IA de pesquisa | Agente local propondo hipóteses formais sem capacidade de alterar métricas, limites ou estados. |
| **Fase 6** | Simulação prospectiva | Paper Trading contínuo comparando *slippage* e expectativa real contra histórico sem interferir na pesquisa. |
| **Fase 7** | Avaliação de prontidão | Auditoria independente completa, revisão humana explícita e emissão de novo aditivo formal (operação real segue bloqueada na v3.1). |

---

## 14. Proibições Absolutas e Anexo Operacional
Permanecem terminantemente proibidos: liberar operações sem expectativa líquida comprovada; aprovar estratégias apenas por backtest; otimizar sobre o conjunto de teste final; omitir custos ou *slippage*; manipular critérios estatísticos; apagar pesquisas negativas; ignorar mudanças de regime; operar estratégia suspensa; permitir que IA aprove estratégias ou Tauri calcule métricas; desativar `fail_closed`; ativar `orders_enabled`; aceitar dados sem proveniência; confundir correlação com causalidade; prometer retorno fixo; ou alterar este manifesto silenciosamente.
