# PLANO_ALPHA_PRUMO.md  Coleta MT5 Rico-PRD + Auditoria de Custos + Pesquisa de Alpha

## 1. Travas Inegociáveis (MANIFESTO_PRUMO_QUANT.md)
- Manter `orders_enabled = False`, `fail_closed = True`, `seed = 42` (`PYTHONHASHSEED=42`, `PRUMO_SEED=42`) e estado padrão `AGUARDAR`.
- Nunca alterar `main` diretamente; trabalhar exclusivamente em branch isolada de desenvolvimento/pesquisa.
- `WDO` permanece bloqueado (`WDO.costs_validated = False`) até auditoria formal de custos reais (`tick=0.5`, `val=5.0`, spread, emolumentos/registro B3, corretagem e estresse `1x/2x/3x` slippage).
- Não adicionar dependências pesadas ou pagas (ambiente: Windows 64-bit, Celeron 6305, 8 GB RAM; motor em `engine\.venv` Python 3.15 e coletor MT5 em `.venv-mt5` Python 3.11).
- Nenhuma IA aprova própria hipótese ou código; promoção exige validação estatística independente (DSR >= 0.95, MinTRL, CPCV com purge/embargo e positive_path_rate >= 0.60, PBO < 0.40, OOS) após custos reais.

## 2. Tarefas da Rodada Atual
1. **Ingestão e Auditoria de Dados (`data/mt5_raw/*.parquet`):**
   - Integrar os arquivos Parquet coletados do MT5 (`WINZ26`, `WING27`, `WDOF27`, `WIN$N`, `WDO$N`) ao pipeline de pesquisa do `prumo_engine`, validando timestamps UTC/B3, gaps, duplicidades e ausência absoluta de look-ahead bias.
2. **Auditoria de Custos Reais (`WIN` e `WDO`):**
   - Atualizar/validar a camada de custos reais usando os parâmetros confirmados da Rico-PRD (`WIN`: tick 5.0 / R$ 1,00; `WDO`: tick 0.5 / R$ 5,00) + cenários `1x`, `2x` e `3x` de slippage/spread.
3. **Pesquisa de Alpha Pré-Registrada (`WIN` primeiro, `WDO` somente após custos):**
   - Registrar hipótese quantitativa com justificativa de microestrutura, regra exata, critérios de aceitação e hash/timestamp antes do teste.
   - Avaliar horizonte bruto e líquido após custos com DSR, MinTRL, CPCV e OOS; manter decisão determinística (`EDGE` ou `AGUARDAR`).
4. **Testes e Relatório Auditável:**
   - Adicionar testes cobrindo ingestão Parquet MT5, ausência de look-ahead, estresse de custos `1x/2x/3x` e travas de risco.
   - Rodar `engine\.venv\Scripts\pytest.exe -q` e reportar branch, `git status -sb`, `git diff --stat`, saída do `pytest` e status final (`EDGE` ou `AGUARDAR`).
