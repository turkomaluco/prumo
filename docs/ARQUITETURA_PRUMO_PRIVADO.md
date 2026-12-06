# Prumo — arquitetura privada e plano de evolução

## Objetivo

Aplicativo privado para uso exclusivo do proprietário. Não há requisito de comercialização, multiusuário ou distribuição pública. A prioridade é autonomia local, auditabilidade, segurança e capacidade de evolução.

## Decisões da primeira fundação

- **Desktop:** Tauri 2 + React. A interface atual é preservada como base e passa a ser servida por Vite dentro de uma janela desktop.
- **Motor local:** serviço Python separado, inicialmente com biblioteca padrão, API limitada a loopback e armazenamento SQLite em modo WAL.
- **Pesquisa quantitativa:** o motor TypeScript original permanece intacto. Os novos serviços ainda não substituem estratégias nem parâmetros existentes.
- **Histórico analítico:** DuckDB + Parquet são opcionais para a etapa de pesquisa histórica; SQLite é usado para eventos operacionais e auditoria.
- **Agentes de IA:** LangGraph para orquestração de fluxo com estado; LiteLLM como gateway para modelos locais e provedores em nuvem. Ambos são opcionais e não precisam ser instalados até a contratação/configuração de um modelo.
- **IA somente consultiva:** os agentes podem analisar contexto, auditar evidências e produzir relatórios. Não podem alterar parâmetros, limites de risco, liberar entradas ou enviar ordens.

## Preservação de parâmetros

`config/original-parameters.json` registra os valores padrão observados no código recebido. Não é uma nova configuração operacional: é uma fotografia de referência. As alterações futuras deverão ser versionadas e comparadas com esse arquivo.

Os custos `DEFAULT_COSTS_B3` do código original não estão validados para mini-índice (WIN) ou mini-dólar (WDO). A integração WIN/WDO deverá exigir tabela de custos específica, corretagem, emolumentos, slippage, tick size, tick value, multiplicador e regras vigentes antes de liberar qualquer avaliação operacional.

## Portão de decisão fail-closed

O serviço local implementa um gate inicial. Na ausência de dados reais, feed saudável e recente, validação fora da amostra, calibração, edge líquido positivo, custos específicos do contrato, limites de risco aprovados e autorização manual, a resposta permanece `AGUARDAR`.

Mesmo com todas as evidências preenchidas, a primeira versão não permite execução: `entry_permitted=false` e `order_execution_enabled=false` são fixos.

## Execução atual

- Windows: `scripts/install.ps1` prepara Node/Python e instala dependências.
- Desenvolvimento desktop: `scripts/dev.ps1` inicia o serviço local e a janela Tauri.
- API local: `127.0.0.1:18741`.
- Dados locais: `%LOCALAPPDATA%\\Prumo\\prumo.sqlite3` no Windows, ou diretório XDG no Linux.
- API autenticada por bearer token gerado a cada inicialização. `/health` é a única rota sem token e permanece limitada a loopback.

## Próximas fases (ainda não implementadas)

1. Gerenciador de processo para iniciar/parar/reiniciar o motor como sidecar Tauri, com backoff, encerramento limpo e logs rotativos.
2. Empacotar o serviço Python em executável Windows e incluí-lo como sidecar no instalador.
3. Integrar dados de mercado B3 via API/SDK autorizado e homologado; sem credenciais e licença não existe feed ao vivo.
4. Implementar contratos WIN/WDO, calendário, vencimentos, custos e regras de sessão.
5. Ingestão tick/bar com validação de sequência, timestamps, gaps, duplicatas e reconexão.
6. Histórico DuckDB/Parquet, datasets imutáveis com hash e reprodutibilidade de experimentos.
7. Agentes LangGraph e gateway LiteLLM com chaves guardadas no cofre do sistema operacional, limites de custo e logs sem segredos.
8. Monitoramento contínuo, replay, paper trading e testes de falha.
9. Só depois de evidência e aprovação explícita: desenho separado de execução real, com kill switch e reconciliação de posição/ordens.

## Referências de arquitetura

- Tauri sidecars: https://v2.tauri.app/develop/sidecar/
- LangGraph: https://github.com/langchain-ai/langgraph
- LangGraph persistence: https://github.com/langchain-ai/docs/blob/main/src/oss/langgraph/persistence.mdx
- LiteLLM providers: https://docs.litellm.ai/docs/providers/
- DuckDB: https://github.com/duckdb/duckdb
- Exemplo de referência Tauri + Python sidecar: https://github.com/matshoppenbrouwers/tauri-python-sidecar (referência de padrões; não é dependência do Prumo)
