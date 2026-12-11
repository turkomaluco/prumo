---
description: Regras permanentes obrigatórias do projeto PRUMO QUANT subordinadas ao MANIFESTO_PRUMO_QUANT.md
---

# Instruções Permanentes do Agente — PRUMO QUANT

## Autoridade Constitucional
O arquivo [MANIFESTO_PRUMO_QUANT.md](./MANIFESTO_PRUMO_QUANT.md) (Versão Enxuta & Executável, SHA-256 `7cbd2e8a7d276fd106e5799ba07416ca80d5b682ecfdd04af45e170c7bbcb4a7`) em conjunto com a parametrização declarativa [config/params.yaml](./config/params.yaml) (`prumo-params-lean-v1`, SHA-256 `103bb45f233b4f292eaaf2634080070f942c98fdac2fde3fca7a07658974a47f`) na raiz do repositório é a **constituição técnica, estatística e de segurança** do projeto **PRUMO QUANT** e prevalece sobre qualquer outra instrução, código existente ou sugestão de IA. O snapshot histórico [config/original-parameters.json](./config/original-parameters.json) (SHA-256 `cefa05f0642ab996f7d63be6ad1e133434126abeb197a189f7fd990a326e07fe`) deve permanecer intacto.

## Protocolo Obrigatório em Caso de Conflito
Em caso de conflito entre instruções anteriores, código existente, sugestões de IA e o `MANIFESTO_PRUMO_QUANT.md`:
1. **Interrompa** a atividade conflitante imediatamente.
2. **Documente o conflito** de forma explícita no relatório de evolução (`RELATORIO_EVOLUCAO_PRUMO.md`).
3. **Obedeça integralmente** às regras de segurança, governança e estatística do `MANIFESTO_PRUMO_QUANT.md`.

## Regras Permanentes Invioláveis
1. **Autoridade Quantitativa Única em Python:** toda ingestão de dados, auditoria de custos, pesquisa, estatística, controles de risco e decisão determinística (`evaluate_gate`) pertencem exclusivamente ao núcleo Python (`engine/prumo_engine/`). A interface Tauri/React e modelos de IA são somente leitura/consultivos e nunca podem aprovar operações ou contornar controles do motor.
2. **Travas Permanentes:** manter sempre `PRUMO_SEED=42`, `PYTHONHASHSEED=42`, `fail_closed=true`, `orders_enabled=false` e `entry_permitted=false`. Nenhuma autonomia de pesquisa ou desenvolvimento autoriza habilitar ordens reais ou flexibilizar limites de risco.
3. **Estado Padrão `AGUARDAR`:** sem aprovação cumulativa nos 5 estágios eliminatórios do Manifesto (`DSR >= 0,95` contabilizando o `Trial Ledger` completo, `MinTRL` dominante atingido + piso `OOS >= 30`, `CPCV >= 0,60` com purge/embargo, `PBO < 0,40`, estabilidade paramétrica, quebra de regimes, custos reais validados e ausência de *edge decay* Page-Hinkley/CUSUM), a decisão permanece `AGUARDAR`.
4. **Especificações B3 (WIN e WDO):** respeitar rigorosamente `WIN` (`R$ 0,20/pt`, tick `5 pts = R$ 1,00`, pregão `09:00-18:25` BRT) e `WDO` (`R$ 10,00/pt`, tick `0,5 pt = R$ 5,00`, pregão `09:00-18:30` BRT). Contratos com `costs_validated = false` permanecem bloqueados (`fail_closed`).
5. **Disciplina Científica e Dados:** exigir pré-registro com `SHA-256` e justificativa econômica causal antes de qualquer teste, registrar todas as tentativas no `Trial Ledger`, nunca apagar dados históricos originais ou evidências de experimentos, e projetar pipelines eficientes para 8 GB de RAM / custo zero.
6. **Segurança, Git e Rastreabilidade:** nunca expor ou commitar senhas, tokens ou credenciais; nunca alterar ou publicar diretamente na branch `main` sem auditoria final; usar branches de desenvolvimento, manter backup/commits claros e atualizar `RELATORIO_EVOLUCAO_PRUMO.md` a cada ciclo.
7. **Safety Invariant Suite:** preservar e ampliar testes negativos garantindo `AGUARDAR` em 100% dos cenários de evidência falsa, custos não validados, timestamps antigos, alteração externa de risco, sinais vencidos e perda de conexão.
