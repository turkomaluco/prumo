---
description: Regras permanentes obrigatórias do projeto PRUMO QUANT subordinadas ao MANIFESTO_PRUMO_QUANT.md
---

# Instruções Permanentes do Agente — PRUMO QUANT

## Autoridade Constitucional
O arquivo [MANIFESTO_PRUMO_QUANT.md](./MANIFESTO_PRUMO_QUANT.md) (**v3.1**, SHA-256 `0e49531956801fd3d57a896a48cb1f0d63b0bcc38618e2b88840a982ffd51b42`) em conjunto com os limiares congelados [governance/policies/validation_thresholds.yaml](./governance/policies/validation_thresholds.yaml) (SHA-256 `8d93d078640efc8d23e315709157710075f9af7bdde8722f15627d12b67866ac`) e [config/params.yaml](./config/params.yaml) (`prumo-params-v3.1`, SHA-256 `141df5914573b8a59fc25ab53939c6d62334aec96a5863736d2648e0336b6a2c`) é a **constituição técnica, estatística e de segurança** do projeto **PRUMO QUANT** e prevalece sobre qualquer outra instrução, código existente ou sugestão de IA. O snapshot histórico [config/original-parameters.json](./config/original-parameters.json) (SHA-256 `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`) deve permanecer intacto; versões anteriores do Manifesto ficam preservadas em `docs/archive/`.

## Protocolo Obrigatório em Caso de Conflito
Em caso de conflito entre instruções anteriores, código existente, sugestões de IA e o `MANIFESTO_PRUMO_QUANT.md`:
1. **Interrompa** a atividade conflitante imediatamente.
2. **Documente o conflito** de forma explícita no relatório de evolução (`RELATORIO_EVOLUCAO_PRUMO.md`).
3. **Obedeça integralmente** às regras de segurança, governança e estatística do `MANIFESTO_PRUMO_QUANT.md`.

## Regras Permanentes Invioláveis
1. **Autoridade Quantitativa Única em Python:** toda ingestão de dados, auditoria de custos, pesquisa, estatística, controles de risco e decisão determinística (`evaluate_gate`) pertencem exclusivamente ao núcleo Python (`engine/prumo_engine/`). A interface Tauri/React e modelos de IA são somente leitura/consultivos e nunca podem aprovar operações ou contornar controles do motor.
2. **Travas Permanentes:** manter sempre `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `FAIL_CLOSED=True` (`PRUMO_FAIL_CLOSED=true`), `ORDERS_ENABLED=False` (`PRUMO_ORDERS_ENABLED=false`) e `entry_permitted=false`. Nenhuma autonomia de pesquisa ou desenvolvimento autoriza habilitar ordens reais ou flexibilizar limites de risco.
3. **Estado Padrão `AGUARDAR` e Limiares Congelados v3.1:** sem aprovação simultânea nos critérios da v3.1 (`Expectativa Líquida OOS > 0` com `IC 95% inferior > 0`, `DSR >= 0,95` contabilizando o `Trial Ledger` completo, `OOS >= 1,2 × MinTRL`, `CPCV >= 0,60` com `Purge >= horizonte` e `Embargo >= 1%`, `PBO <= 0,10`, lucratividade com `+25%` de custos/slippage, estabilidade `5%`, top-5 trades `<= 50%`, quebra de regimes, custos reais validados e ausência de *edge decay* Page-Hinkley/CUSUM), a decisão permanece `AGUARDAR` ou `BLOQUEADO`.
4. **Especificações B3 (WIN e WDO):** respeitar rigorosamente `WIN` (`R$ 0,20/pt`, tick `5 pts = R$ 1,00`, pregão `09:00-18:25` BRT) e `WDO` (`R$ 10,00/pt`, tick `0,5 pt = R$ 5,00`, pregão `09:00-18:30` BRT). Contratos com `costs_validated = false` permanecem bloqueados (`fail_closed`).
5. **Disciplina Científica e Dados:** exigir pré-registro com `SHA-256` e justificativa econômica causal antes de qualquer teste, registrar todas as tentativas no `Trial Ledger`, nunca apagar dados históricos originais ou evidências de experimentos, e projetar pipelines eficientes para 8 GB de RAM / custo zero.
6. **Segurança, Git e Rastreabilidade:** nunca expor ou commitar senhas, tokens ou credenciais; nunca alterar ou publicar diretamente na branch `main` sem auditoria final; usar branches de desenvolvimento, manter backup/commits claros e atualizar `RELATORIO_EVOLUCAO_PRUMO.md` a cada ciclo.
7. **Safety Invariant Suite:** preservar e ampliar testes negativos garantindo `AGUARDAR` em 100% dos cenários de evidência falsa, custos não validados, timestamps antigos, alteração externa de risco, sinais vencidos e perda de conexão.
