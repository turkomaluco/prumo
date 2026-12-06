# Próximas etapas obrigatórias do Prumo

## Fase A — concluir desktop Windows

- Instalar Node.js LTS, Python 3.11+, Rust stable, MSVC Build Tools e Windows SDK.
- Executar `npm install` e `npm run build`.
- Gerar o sidecar Python com `scripts/build-sidecar.ps1`.
- Compilar `npm run desktop:build` e produzir instalador NSIS.
- Testar instalação limpa, atualização, inicialização, encerramento e desinstalação.

## Fase B — autonomia e resiliência

- Executar `scripts/validate-resilience.ps1 -Hours 24 -AppPath <caminho-do-Prumo.exe>` e depois repetir com `-Hours 72`; o script injeta crash do sidecar a cada 6h e verifica backoff/reinício do supervisor.
- Confirmar que o encerramento do Prumo não reinicia o sidecar.
- Testar API indisponível, porta ocupada, token ausente, timeout e corrupção do armazenamento.
- Testar retomada após reinício do Windows.
- Rodar 24h e depois 72h, registrando memória, CPU, tamanho do banco, falhas e reconexões.

## Fase C — dados e simulação

- Implementar ingestão somente leitura via adaptador ProfitDLL isolado.
- Armazenar ticks/barras com origem, timestamp/fuso, sequência e qualidade.
- Implementar replay histórico e paper trading sincronizado ao feed.
- Definir e validar tick size, tick value, multiplicador, emolumentos, corretagem e slippage para WIN/WDO.
- Não converter resultado da simulação em R$ enquanto custos e multiplicadores não forem validados.

## Fase D — risco e IA

- Definir política de risco explícita para cada contrato; sem política completa, bloquear.
- Acrescentar reconciliação e limites de sessão ao modo paper.
- Conectar LangGraph/LiteLLM somente em modo de leitura/análise.
- Versionar prompts, modelos, parâmetros e relatórios; registrar custo e latência.
- IA não pode alterar parâmetros, limites, aprovar estratégia ou enviar ordem.

## Fase E — homologação

- Walk-forward e calibração com dados reais, custos incluídos e amostra suficiente.
- Testes de falso positivo, estabilidade por regime e validação fora da amostra.
- Revisão independente dos controles e do kill switch.
- Execução real permanece fora de escopo até uma decisão futura explícita e homologação completa.

## Fase F — Prumo Intelligence: calendário e notícias (iniciada em 2026-12-01)

### Entregue nesta etapa

- Adaptador somente leitura para o calendário iCalendar oficial do Banco Central: `https://www.bcb.gov.br/acessoinformacao/calendariobc_ics`.
- Parser ICS com suporte a eventos, linhas dobradas, datas de dia inteiro, `TZID` e timestamps UTC; datas são normalizadas para UTC e o fuso de origem é preservado.
- Classificação determinística inicial por tema (Copom/Selic, inflação, atividade, fiscal, Focus, exterior e outros). Essa classificação serve apenas para organização; não estima direção, probabilidade ou magnitude.
- Persistência SQLite por UID, atualização idempotente e histórico de eventos passados que já tenham sido importados. Falhas de atualização preservam os dados anteriormente armazenados.
- Endpoints locais autenticados para consultar calendário, verificar estado e solicitar sincronização. A sincronização usa URL fixa em allowlist; o cliente não pode fornecer URL arbitrária.
- Sinalização `DADOS DE CALENDÁRIO DESATUALIZADOS` quando não há sincronização bem-sucedida nas últimas 24 horas.
- Estrutura de armazenamento para futuras observações de reação de WIN/WDO em 5, 15 e 60 minutos. Ela permanece vazia até existir feed ProfitDLL validado; nenhuma reação foi fabricada.
- Execução de ordens continua desabilitada.

### Endpoints locais

- `GET /api/v1/intelligence/calendar/status`
- `GET /api/v1/intelligence/calendar/events?start=<ISO-8601>&end=<ISO-8601>&instrument=WIN&category=COPOM_SELIC&limit=200`
- `POST /api/v1/intelligence/calendar/refresh`

### Próximas integrações, ainda não implementadas

1. Calendário de indicadores do IBGE e calendário de eventos corporativos da B3, com adaptadores oficiais separados e validação de formato/termos de uso.
2. Registrar consenso, valor divulgado, revisão e horário efetivo de publicação quando a fonte fornecer esses campos.
3. Ligar eventos ao feed ProfitDLL somente leitura e preencher observações de reação em 5/15/60 minutos, com controle rigoroso de look-ahead, qualidade e lacunas.
4. Só depois avaliar modelos de linguagem/classificação financeira em português, com avaliação fora da amostra e comparação contra baseline simples.
5. Exibir o estado e os eventos no painel Tauri; dados ausentes, atrasados ou contraditórios devem ser sinalizados e nunca gerar entrada.

### Fontes oficiais iniciais

- Banco Central — calendário ICS: https://www.bcb.gov.br/acessoinformacao/calendariobc_ics
- Banco Central — calendário de indicadores: https://www.bcb.gov.br/estatisticas/calendario_indicadores
- B3 — cronograma de eventos corporativos: https://www.b3.com.br/pt_br/produtos-e-servicos/negociacao/renda-variavel/acoes/consultas/cronograma-de-eventos-corporativos/
- B3 — calendário de eventos para investidores: https://ri.b3.com.br/pt-br/servicos-aos-investidores/calendario-de-eventos/

**Limite importante:** o módulo de calendário foi implementado; coleta contínua de manchetes, integração IBGE/B3, consenso/realizado, ProfitDLL, análise por IA e painel visual ainda não foram implementados. A atualização do calendário do BCB é acionada explicitamente pelo endpoint; ainda não existe agendador automático.

## Pós-auditoria (01/12/2026)
Ver "Ainda pendente" em `RELATORIO_AUDITORIA_E_CORRECOES_2026-12-01.md`: evidências do gate derivadas no servidor, rótulo da IA alinhado ao trade, custos/margem/IR reais de WIN/WDO, lockfile e validação no Windows.

## Próxima fase sugerida: gráfico em tempo real
1. Escolher a fonte de cotações (ProfitDLL/Nelogica, MetaTrader 5 ou API da corretora) e confirmar licença de dados em tempo real da B3.
2. Adaptador no motor que converta o feed em ticks para `/api/v1/simulation/tick` (já valida ordem, idade e política de risco).
3. Gráfico ao vivo na interface, com marcadores de eventos do calendário BCB e de notícias de impacto ALTA.
4. Tornar `real_market_data`, `feed_healthy` e `feed_age_ms` do gate valores medidos pelo servidor, não declarados.
