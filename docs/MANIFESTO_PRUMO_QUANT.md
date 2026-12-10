# MANIFESTO PRUMO QUANT — Governança, Validação e Execução

## 1. Princípios Inegociáveis (Fail-Closed)
- **Estado padrão:** `AGUARDAR` até aprovação explícita de todos os estágios.
- **Execução real:** `orders_enabled = False` por padrão; nenhuma automação, agente ou IA pode ativar ordens, afrouxar limites de risco ou aprovar estratégias.
- **Determinismo:** `PRUMO_SEED = 42` obrigatório em pipelines de pesquisa e testes.
- **Sem verdade financeira, sem conversão em R$:** Nenhum resultado é promovido sem validação explícita de `tick_size`, `tick_value`, `multiplier`, emolumentos, corretagem e *slippage* do ativo (WIN / WDO).

## 2. Cinco Estágios de Validação
1. **Estágio 1 — Verdade Financeira & Custos:** Contrato, lote mínimo, multiplicador, custos operacionais e *gap* de abertura validados com `fail_closed = True`.
2. **Estágio 2 — Higiene de Dados & Determinismo:** Deduplicação temporal, fuso horário (`America/Sao_Paulo`), amostra mínima e reprodutibilidade sob `seed = 42`.
3. **Estágio 3 — Pré-Registro & Racional Econômico:** Hipótese documentada antes do teste, horizonte pré-custo definido e sinais baseados em fluxo/livro/estrutura (sem *data-mining* cego).
4. **Estágio 4 — Validação Estatística Out-of-Sample:**
   - Amostra OOS mínima $\ge 30$ observações;
   - `DSR` (Deflated Sharpe Ratio) $\ge 0.95$;
   - `MinTRL` (Minimum Track Record Length) atingido;
   - `CPCV` (Combinatorial Purged Cross-Validation) com taxa de caminhos positivos $\ge 0.60$;
   - `PBO` (Probability of Backtest Overfitting) $< 0.40$.
5. **Estágio 5 — Paper Trading & Vigilância Sequencial:** Monitoramento contínuo em tempo real com detecção sequencial de degradação de *edge* (**Page-Hinkley** e **CUSUM** unilateral), bloqueando automaticamente (`PAUSAR_E_REVISAR` / `fail_closed = True`) diante de mudança de regime ou *slippage* acima do modelado.

## 3. Sete Adições Metodológicas
1. **Pré-registro de hipótese** antes de rodar varreduras de parâmetros.
2. **Separação entre alpha bruto (pré-custo) e alpha líquido (pós-custo)** por horizonte.
3. **Auditoria de custos por corretora/contrato** (`broker_costs.py`) com bloqueio *fail-closed* para perfis não validados.
4. **Penalização por múltiplos testes (`DSR` + `PBO`)** considerando a matriz completa de tentativas.
5. **Purge e embargo (`CPCV`)** para evitar vazamento temporal entre janelas.
6. **Disciplina de tamanho de amostra (`MinTRL`)** antes de qualquer promoção de estratégia.
7. **Detecção sequencial de *edge decay* (`Page-Hinkley` + `CUSUM`)** sobre o PnL líquido trade a trade, complementar aos testes de janela fixa.