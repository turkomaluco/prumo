# Contexto permanente do projeto Prumo

Este arquivo é a referência de continuidade do projeto. Leia antes de alterar arquitetura, parâmetros ou comportamento.

## Objetivo

Construir o Prumo Quant como uma estação quantitativa autônoma para uso exclusivo e pessoal do proprietário. **Não será comercializado.** O alvo operacional é B3 mini-índice (WIN) e mini-dólar (WDO).

## Princípios inegociáveis

1. Não forçar entradas. Se não existir vantagem estatística líquida demonstrada, o estado é `AGUARDAR`.
2. Não inventar probabilidade. Score não é probabilidade; probabilidade exige calibração e validação fora da amostra.
3. A IA é consultiva e read-only. Não pode alterar estratégia, parâmetros, limites de risco, aprovar ordens ou enviar ordens.
4. Execução real permanece desabilitada até decisão explícita futura e homologação completa.
5. Não assumir custos de ações da B3 como custos válidos de WIN/WDO.
6. Preservar o motor e parâmetros originais. Mudanças devem ser incrementais, documentadas e testadas.
7. ProfitDLL deve ficar isolada num adaptador de dados, começando em somente leitura.
8. O Prumo deve justificar entrada, não entrada, evidências, bloqueios e dinheiro efetivamente em risco.

## Parâmetros originais de referência

Arquivo canônico: `config/original-parameters.json`. Integridade fixada em `config/original-parameters.sha256` e verificada por `prumo_engine.parameter_guard`.

Estratégias: `trend_pullback`, `breakout_structure`, `mean_reversion_rsi`, `ia_logistic_pattern`.

Valores centrais preservados: ATR stop 1.8; payoff 2.0R; RSI 32/68; volume mínimo 1.0; limiar IA 0.56; risco padrão do painel 1%; capital padrão R$ 2.000. Os custos padrão no motor são genéricos e não validados para WIN/WDO.

## Arquitetura escolhida

- Desktop Windows: Tauri 2 + React/Vite.
- Motor quantitativo existente: TypeScript.
- Serviços locais: Python.
- Persistência: SQLite/WAL e estado paper persistido.
- IA futura: LangGraph + LiteLLM, multi-provedor e opcional.
- Dados: ProfitDLL isolada, inicialmente somente leitura.

## Estado validado em 01/12/2026

- Fundação desktop e serviço local existem no ZIP de trabalho.
- Portão de decisão fail-closed reforçado e testado.
- Controles operacionais de risco implementados e testados.
- Simulador paper-only WIN/WDO implementado com ticks, idempotência, stop/alvo, persistência de posições e custo informado.
- Snapshot original protegido por SHA-256.
- Motor TypeScript: 42 testes aprovados (`npm run test:quant`).
- Serviço Python: 70 testes aprovados (`npm run test:engine`).
- Total após a auditoria de 01/12/2026: 112 testes aprovados. Detalhes: `docs/RELATORIO_AUDITORIA_E_CORRECOES_2026-12-01.md`.
- Prumo Intelligence Fase 1: calendário ICS oficial do BCB, parser e classificação temática não direcional, armazenamento SQLite idempotente, filtros e API local autenticada; sincronização ainda manual, não executada contra a fonte ao vivo neste ambiente.
- Estrutura futura para reação WIN/WDO em 5/15/60 minutos criada, ainda vazia até integração ProfitDLL.

## Limitações atuais

- O paper simulator não tem feed B3 nem replay histórico integrado; recebe ticks pela API. O contexto de risco ainda é fornecido à API para paper e não é reconciliado com uma conta real.
- P&L do simulador é diferença de preço x unidades menos custos informados, não P&L em reais. Multiplicador, tick value e custos WIN/WDO ainda precisam ser homologados.
- A simulação não é execução real e não possui conexão com corretora.
- Supervisor Tauri foi ajustado no código, mas não compilado/testado neste ambiente. Há script PowerShell de homologação 1h/24h/72h em `scripts/validate-resilience.ps1`, ainda não executado.
- Build Vite/React não passou por falta de dependências instaladas.
- Sidecar PyInstaller e instalador NSIS ainda não foram gerados.
- Não houve teste contínuo de 24h/72h nem reinicialização automática real do supervisor.
- ProfitDLL/B3 não conectados; IA não ativada.
- Coleta de notícias, calendário IBGE/B3, consenso/realizado, modelos de sentimento em português e painel visual do Prumo Intelligence ainda não implementados.

## Próximo trabalho obrigatório

1. Validar `npm install`, `npm run build`, sidecar PyInstaller e Tauri/NSIS em Windows 10/11.
2. Testar supervisor real: matar sidecar, verificar reinício/backoff, fechar app e garantir que não reinicie.
3. Testes 24h e 72h com logs e métricas de recursos.
4. Testar recuperação após reinício do Windows, desconexão de rede e falhas do armazenamento.
5. Integrar calendários oficiais IBGE e B3 e validar sincronização real e alterações de agenda.
6. Implementar feed somente leitura ProfitDLL, replay e observações de reação histórica em 5/15/60 minutos.
7. Implementar notícias por fonte licenciada, deduplicação e classificação financeira em português avaliada fora da amostra.
8. Homologar especificações/custos WIN/WDO e definir política de risco por contrato.
9. Conectar LangGraph/LiteLLM somente em análise read-only; gate quantitativo continua como única autoridade.
10. Entregar instalador, ZIP fonte, documentação e relatório final de homologação.
