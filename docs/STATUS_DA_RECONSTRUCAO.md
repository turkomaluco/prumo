# Estado técnico do Prumo

Data: 2026-12-01 (atualização Prumo Intelligence)  
Base original: `Prumo-evoluido-quant-v3-scanner.zip`  
Base desktop anterior: `Prumo-Desktop-Foundation-2026-12-01.zip`

## Identidade e restrições permanentes

- Projeto privado, exclusivo para uso pessoal do proprietário; não será comercializado.
- Mercados-alvo: mini-índice WIN e mini-dólar WDO da B3.
- Preservar os parâmetros originais. `config/original-parameters.json` é a fotografia de referência; não substituir silenciosamente seus valores.
- A decisão padrão é `AGUARDAR`.
- Score, recomendação de IA ou probabilidade não calibrada nunca autorizam entrada.
- A IA é somente consultiva. Não pode alterar parâmetros/limites nem autorizar ou enviar ordens.
- Envio de ordens reais permanece desabilitado.
- ProfitDLL deve permanecer isolada atrás de um adaptador de dados/broker, sem contaminar o motor quantitativo.

## Arquitetura escolhida

- Desktop: Tauri 2 + React/Vite.
- Núcleo quantitativo: motor TypeScript original preservado.
- Serviços locais: Python.
- Persistência local: SQLite com WAL.
- IA futura: LangGraph para orquestração e LiteLLM como gateway multi-provedor; ambos opcionais e desativados por padrão.
- Dados B3 futuros: integração ProfitDLL isolada; requer SDK/licença/credenciais e homologação.

## Implementado nesta etapa

- Primeira camada do Prumo Intelligence: adaptador somente leitura para calendário ICS oficial do Banco Central, parser com suporte a fuso/data de dia inteiro/linhas dobradas, classificação temática determinística, persistência SQLite idempotente e endpoints locais autenticados de status/consulta/sincronização.
- Eventos históricos permanecem armazenados mesmo se uma atualização posterior falhar; dados de calendário são marcados como desatualizados após 24h sem sincronização bem-sucedida.
- Estrutura de tabela preparada para reações de WIN/WDO em 5/15/60 minutos, ainda sem registros porque ProfitDLL não está conectado.
- Sincronização do calendário é acionada manualmente pela API nesta fase; não existe agendador automático nem coleta de manchetes.

- Serviço HTTP local restrito a `127.0.0.1`, token bearer local e endpoint de saúde.
- Persistência SQLite/WAL de eventos e decisões.
- Validação fail-closed reforçada: campos booleanos precisam ser booleanos reais; idade do feed precisa ser inteiro não negativo.
- Controles operacionais de risco configuráveis: perda diária, risco aberto + proposto, operações/dia, perdas consecutivas, spread, idade da cotação, volatilidade e tamanho de posição. Política incompleta ou contexto inválido bloqueia.
- Simulador paper-only para WIN/WDO: ticks ordenados por timestamp ISO-8601 com fuso, entrada condicionada à aprovação de risco, idempotência, validação de stop/alvo, fechamento manual e disparo automático de stop/alvo em ticks posteriores.
- Resultado da simulação é diferença de preço x unidades menos custos informados. **Não representa P&L em reais** até validar multiplicador, tick value, taxas, corretagem e slippage específicos de WIN/WDO.
- API de simulação não possui conexão com corretora e sempre informa `orders_enabled=false`.
- Supervisor Tauri atualizado para interromper tentativas de reinício quando o aplicativo está saindo; código ainda não compilado neste ambiente. Criado `scripts/validate-resilience.ps1` para teste de 1h, 24h ou 72h com encerramento controlado do sidecar e verificação de recuperação; script ainda não executado em Windows.
- Testes HTTP de autenticação, health, decisão fail-closed, simulação bloqueada sem política, simulação aprovada para paper e persistência após reinício manual do processo.

## Testes executados em 2026-12-01

Ambiente: Python 3.13.5; Node.js 22.16.0.

- Motor quantitativo TypeScript: **42/42 aprovados** (`npm run test:quant`).
- Serviço Python: **70/70 aprovados** (`python -m pytest -q` em `engine/`), incluindo parser ICS, persistência/idempotência, filtros e endpoints autenticados do calendário.
- `python -m compileall -q prumo_engine tests`: aprovado.
- Total atual: **112 testes aprovados** nas duas suítes, sem falhas.
- Os testes de processo encerram e iniciam novamente o serviço manualmente e confirmam persistência SQLite. Isso não equivale a um teste do supervisor Tauri.

## Não implementado ou não homologado

- Não houve teste de 24h/72h.
- Recuperação automática pelo supervisor Tauri não foi executada: falta toolchain Rust/MSVC e compilação Windows.
- Build React/Vite não foi validado: nova tentativa de `npm run build` falhou porque `vite/client` não está instalado no ambiente (dependências npm indisponíveis/não instaladas).
- Sidecar PyInstaller Windows não foi gerado.
- Instalador NSIS não foi gerado.
- Nenhum teste em Windows 10/11 real foi executado.
- ProfitDLL e feed B3 real não foram implementados/conectados.
- Integração do calendário IBGE/B3, coleta de notícias, consenso/realizado, IA financeira e painel visual do Prumo Intelligence ainda não foram implementados. O endpoint de atualização do calendário BCB foi criado, mas a conexão externa em produção ainda não foi exercitada neste ambiente.
- Não há replay de dados históricos real conectado ao simulador; o simulador atual recebe ticks enviados pela API e não calcula P&L em reais.
- Não há política operacional WIN/WDO homologada. Os limites devem ser definidos e aprovados pelo proprietário, sem presumir números.
- LangGraph/LiteLLM não foram instalados nem testados com provedor/modelo; IA permanece desativada.
- Sem calibração de probabilidade e edge OOS com dados reais WIN/WDO.
- Execução real de ordens permanece bloqueada.

## Próximas etapas obrigatórias

1. Compilar interface e Tauri em Windows com Node LTS, Rust stable, MSVC Build Tools e Windows SDK.
2. Empacotar o serviço Python como sidecar e testar início/parada/reinício automático do processo Tauri.
3. Integrar calendário IBGE e B3 por adaptadores oficiais e validar atualizações reais, datas, fusos e revisões.
4. Integrar ProfitDLL em módulo isolado, primeiro somente leitura; depois preencher reações históricas de WIN/WDO em 5/15/60 minutos, sem look-ahead.
5. Implementar coleta de notícias por fonte licenciada, deduplicação e registro de horário original/atualização.
6. Avaliar classificação financeira em português com teste OOS antes de conectar LangGraph/LiteLLM; IA segue consultiva e fora do caminho crítico.
7. Teste de estresse 24h e 72h, incluindo kill do serviço, encerramento abrupto do aplicativo, perda/reconexão de rede, reinício do Windows e recuperação de banco.
8. Homologar custos e regras de WIN/WDO antes de calcular edge líquido ou P&L em reais.
9. Completar painel de risco, kill switch e auditoria operacional.
10. Gerar instalador Windows, ZIP fonte, documentação e relatório final de homologação.

**Status:** fundação melhorada e testada em nível de serviço e simulação unitária/HTTP. Ainda não é uma estação desktop homologada nem um sistema de negociação ao vivo.


## Auditoria e correções de 01/12/2026
Ver `docs/RELATORIO_AUDITORIA_E_CORRECOES_2026-12-01.md` (achados, correções aplicadas e o que continua pendente).
