# Relatório de implementação — Prumo Intelligence Fase 1

Data: 2026-12-01
Base: `Prumo-Desktop-Auditoria-Continuidade-2026-12-01.zip`

## Escopo entregue

Foi implementada a camada inicial de calendário econômico oficial, antes da análise de notícias por IA. O adaptador consulta apenas o calendário iCalendar do Banco Central por URL fixa e não aceita endereços arbitrários recebidos pela API.

- Parser ICS para `VEVENT`, UID, título, descrição, URL, data de início/fim, `TZID`, UTC, dia inteiro e linhas dobradas.
- Normalização de timestamps para UTC e preservação do fuso de origem.
- Classificação temática determinística para Copom/Selic, inflação, atividade, fiscal, Focus, exterior e outros. Não estima direção, magnitude ou probabilidade.
- SQLite com chave UID, atualização idempotente, índices por data/tema e registro da última sincronização. Eventos previamente importados são preservados se uma atualização falhar.
- Consulta por intervalo, contrato e categoria. Alerta de calendário desatualizado após 24 horas sem sucesso.
- Tabela futura para registrar reações observadas de WIN/WDO em 5, 15 e 60 minutos. Ainda vazia: não há ProfitDLL conectado e nenhum dado de mercado foi inventado.
- Ordens reais continuam desabilitadas.

## API criada

- `GET /api/v1/intelligence/calendar/status`
- `GET /api/v1/intelligence/calendar/events?start=<ISO-8601>&end=<ISO-8601>&instrument=WIN&category=COPOM_SELIC&limit=200`
- `POST /api/v1/intelligence/calendar/refresh`

Todos os endpoints exigem o token local, exceto `/health`. A sincronização externa é acionada explicitamente; não existe agendador nesta versão.

## Testes executados

- Python: **46/46 aprovados**.
- TypeScript quantitativo: **34/34 aprovados**.
- `compileall`: aprovado.
- Cobertura nova: parsing e normalização de datas, dia inteiro, linhas dobradas, descarte de evento inválido, classificação temática, persistência idempotente, filtros, estado stale e autenticação da API.

## Verificações pendentes / limitações

- A atualização ao vivo do ICS não foi exercitada neste ambiente; o teste de parser usa fixture local controlada.
- Build React/Vite continua bloqueado pela ausência de `vite/client`/dependências npm.
- Nenhuma integração IBGE/B3 foi codificada ainda.
- Nenhuma manchete é coletada; não há provedor de notícias conectado.
- Nenhum modelo de IA interpreta eventos ainda. FinBERT/FinGPT/OpenBB continuam candidatos de pesquisa, não dependências instaladas.
- ProfitDLL, observações reais de reação, painel Tauri, instalador Windows e testes 24h/72h continuam pendentes.

## Garantias preservadas

O snapshot `config/original-parameters.json` não foi alterado. O calendário é somente contexto; não altera parâmetros, não aprova estratégias e não pode liberar entrada. Se não houver vantagem estatística demonstrada, a decisão continua `AGUARDAR`.
