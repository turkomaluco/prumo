# Relatório de testes — Fase de autonomia e segurança

Data: 01/12/2026

## Resultado resumido

| Suíte | Resultado | Observação |
|---|---:|---|
| Motor quantitativo TypeScript | 34/34 | Passou; Node 22.16.0 |
| Serviço Python | 34/34 | Passou; Python 3.13.5 |
| Total | 68/68 | Sem falhas |

## Cobertura Python adicionada

- Tipagem estrita no portão fail-closed para impedir que strings como `"false"` sejam aceitas como booleanos.
- Feed age negativo ou em tipo incorreto é rejeitado.
- Política de risco incompleta bloqueia.
- Limite de perda diária, exposição agregada, operações/dia, perdas consecutivas, spread, idade da cotação, volatilidade, quantidade, kill switch e contexto inválido bloqueiam.
- Simulação exige aprovação explícita do controle de risco.
- Simulação aceita apenas WIN/WDO, valida stop/alvo e quantidade.
- Chave de idempotência duplicada é rejeitada.
- Ticks duplicados, fora de sequência, sem fuso ou com preço inválido são rejeitados.
- Stop e alvo são acionados por ticks posteriores; gap de preço usa preço observado do tick, não preço idealizado.
- P&L simulado desconta custos de entrada/saída informados.
- HTTP: health público, API protegida por bearer token, ordem real desabilitada.
- Reinício manual do processo confirma persistência SQLite.
- Reconstrução do simulador confirma persistência de posições abertas e chaves idempotentes; estado JSON corrompido bloqueia a simulação.
- API HTTP bloqueia abertura paper sem política completa e permite paper somente com todos os controles fornecidos.

## Testes não realizados

- Supervisor de processo dentro do Tauri (compilação Rust indisponível).
- Reinício automático real do sidecar depois de crash.
- Teste contínuo de 24h ou 72h.
- Falha de energia, reboot Windows, disco cheio ou corrupção SQLite.
- Build Vite/TypeScript: falhou neste ambiente por ausência das dependências instaladas (`vite/client`).
- Compilação Tauri, PyInstaller e instalador NSIS.
- Integração ProfitDLL/B3 e replay histórico.
- Testes com IA remota/local.

## Limites de interpretação

A aprovação dos testes comprova os comportamentos cobertos pelos testes, não rentabilidade, precisão de previsão, qualidade de dados B3 ou segurança de execução real. A simulação atual é paper-only e seu resultado numérico não equivale a reais até serem definidos e validados multiplicador, tick value e custos de cada contrato.

## Conclusão

A camada de serviço, validação fail-closed, controles operacionais e simulador paper passaram nos testes automatizados disponíveis. A fase de autonomia ainda está parcialmente aberta: falta validar o supervisor Tauri no Windows e realizar testes de longa duração. Não liberar execução real.
