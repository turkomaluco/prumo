# Relatório Consolidado de Prontidão de Custos, Dados e Hardware (Manifesto v3.1 — Somente Leitura)

> [!IMPORTANT]
> **Status Operacional:** **`AGUARDAR`** | `orders_enabled=False` | `entry_permitted=False` | `fail_closed=True` | `PRUMO_SEED=42` | `WDO.costs_validated=False` (`MANTER_BLOQUEADO`).
> - Auditoria **100% somente leitura**, sem criação de nova hipótese de estratégia e sem alteração de `config/params.yaml`, hashes congelados, travas, Holdout ou `main`.

## 1. Auditoria de Custos B3 e Corretoras (`WIN` vs. `WDO`)

- **Corretora ativa em `broker-cost-profiles.json`:** `inter` | `fail_closed_when_unconfirmed=True` | **Especificações B3 oficiais:** `100% aderentes` (`all_contract_specs_match_official_b3=True`).

| Corretora | Ativo | Validado | Fail-Closed | Taxa/Lado (R$) | `contract-specs` (R$) | Desvio vs `specs` | Round-Turn (R$) | Fricção Mín. 1x (R$) | Breakeven (pts) |
|---|---|---|---|---:|---:|---:|---:|---:|---:|
| `btg` | `WIN` | `False` | `True` | `0.75` | `0.30` | `+0.45` (`+150.0%`) | `1.50` | `3.50` | `17.50` |
| `btg` | `WDO` | `False` | `True` | `1.75` | `1.20` | `+0.55` (`+45.8%`) | `3.50` | `13.50` | `1.35` |
| `clear` | `WIN` | `False` | `True` | `0.30` | `0.30` | `+0.00` (`+0.0%`) | `0.60` | `2.60` | `13.00` |
| `clear` | `WDO` | `False` | `True` | `1.15` | `1.20` | `-0.05` (`-4.2%`) | `2.30` | `12.30` | `1.23` |
| `inter` | `WIN` | `True` | `False` | `0.30` | `0.30` | `+0.00` (`+0.0%`) | `0.60` | `2.60` | `13.00` |
| `inter` | `WDO` | `False` | `True` | `1.15` | `1.20` | `-0.05` (`-4.2%`) | `2.30` | `12.30` | `1.23` |
| `rico` | `WIN` | `False` | `True` | `0.30` | `0.30` | `+0.00` (`+0.0%`) | `0.60` | `2.60` | `13.00` |
| `rico` | `WDO` | `False` | `True` | `1.15` | `1.20` | `-0.05` (`-4.2%`) | `2.30` | `12.30` | `1.23` |
| `xp` | `WIN` | `False` | `True` | `0.80` | `0.30` | `+0.50` (`+166.7%`) | `1.60` | `3.60` | `18.00` |
| `xp` | `WDO` | `False` | `True` | `1.80` | `1.20` | `+0.60` (`+50.0%`) | `3.60` | `13.60` | `1.36` |

### Divergências e Achados Tarifários
- WDO em contract-specs.json declara R$ 1,20/lado (validated=false), enquanto inter/rico/clear em broker-cost-profiles.json declaram R$ 1,15/lado (+R$ 0,05/lado ou +4,35% de divergencia).
- WIN esta validado APENAS na corretora inter (R$ 0,30/lado, validated=true); rico (R$ 0,30/lado), clear (R$ 0,30/lado), btg (R$ 0,75/lado, +150%) e xp (R$ 0,80/lado, +166,7%) seguem validated=false (fail-closed).
- WDO segue validated=false (MANTER_BLOQUEADO) em 100% das 5 corretoras (inter/rico/clear R$ 1,15; btg R$ 1,75; xp R$ 1,80) e em config/params.yaml.
- Snapshot legado data/b3_cost_audit_20261211_seed42.json possui manifesto_sha256 antigo (1c0ce1a82c09...) e ainda nao inclui a corretora rico (adicionada depois em broker-cost-profiles.json).

## 2. Checklist Objetivo para Destravar `WDO.costs_validated = true`

Referências auditadas: `scripts/audit_broker_note.py`, `engine/prumo_engine/broker_costs.py` (`reconcile_broker_note_costs`, faixa de sanidade WDO `[R$ 0,50, R$ 15,00]/lado`) e `scripts/audit_b3_costs.py`.

| Etapa | Requisito | Detalhe Obrigatório | Status |
|---:|---|---|---|
| `1` | **Obter nota de corretagem real B3 (SINACOR) de WDO** | Nota real da corretora alvo (inter ou rico) com >= 1 round-turn (contracts_side_count >= 2), note_id, note_date (YYYY-MM-DD) e valores discriminados de emolumentos_brl + taxa_registro_brl (> 0), corretagem_brl e iss_outros_brl na faixa de volume B3. | `PENDENTE` |
| `2` | **Gerar atestado deterministico SHA-256 via scripts/audit_broker_note.py** | Executar reconcile_broker_note_costs() confirmando b3_sanity_ok=true (R$ 0,50..R$ 15,00/lado), auditar eventual desvio > 15% e arquivar o JSON de atestado SHA-256 (config_mutated=false, orders_enabled=false). | `PENDENTE` |
| `3` | **Reconciliar e atualizar perfis tarifarios em config/** | Alinhar per_contract_fee (eliminando divergencia R$ 1,15 vs R$ 1,20/lado) e marcar validated=true para WDO apenas na corretora auditada em config/broker-cost-profiles.json e config/contract-specs.json; reexecutar scripts/audit_b3_costs.py. | `PENDENTE` |
| `4` | **Aditivo constitucional formal para config/params.yaml e testes contratuais** | Por ter SHA-256 congelado (141df591...) em AGENTS.md, test_params_yaml_and_manifesto.py e test_params_yaml_contract.py (alem da Secao 5 do MANIFESTO_PRUMO_QUANT.md), atualizar WDO.costs_validated=true exige revisao/aditivo formal explicito do proprietario atualizando params.yaml, seu SHA-256 e contratos de teste — mantendo SEMPRE orders_enabled=false e fail_closed=true (libera apenas LIBERAR_PESQUISA_PAPER). | `PENDENTE` |

## 3. Prontidão de Dados M1, Slippage/Rolagem (Manifesto v3.1 Seção 5.1) e Arquivo de Ticks

- **Base M1 `data/parquet/m1/` (Paridade manifest/audit=`True`):** `WIN$` = `693,158` barras (`2021-12-20T09:03:00-03:00` → `2026-12-18T18:31:00-03:00`); `WDO$` = `699,915` barras (`2021-12-20T09:00:00-03:00` → `2026-12-18T18:29:00-03:00`); `0` nulos, `0` duplicatas, `0` anomalias OHLC.
- **Pregões e Proteções:** `1248` pregões comuns → `67` excluídos por Holdout/Embargo + `3` em quarentena fail-closed (`2024-09-27, 2025-06-03, 2025-08-21`) → **`1178` pregões elegíveis**.
- **Barra pós-fechamento no `WIN$`:** `1` barra (`2026-12-18T18:31:00-03:00`, fora de `09:00–18:25` BRT; filtrar em backtests regulares).
- **Diagnóstico de Rolagem/Slippage (`series_type=adjusted_continuous`):** **`99.5233%`** das barras `WIN$` (`689,854`) estão fora da grade oficial de `5 pts` e **`98.7784%`** das barras `WDO$` (`691,365`; `100%` em 2021–2025) estão fora da grade de `0,5 pt`, sem preço bruto nem fator de rolagem por barra.
  - Pronta para triagem ex-Holdout em retornos log/bps: **`True`**.
  - Pronta para simulação fiel de tick/slippage/execução (Seção 5.1): **`False`** — Para simulação fiel de tick, spread, slippage e valor nocional (Manifesto v3.1 Seção 5.1), é obrigatório obter contratos individuais datados (ex.: WING/J/M/Q/V/Z e WDOF..Z) ou série contínua auditada preservando preço bruto + fator de ajuste por barra + janela de bloqueio nos últimos 30 min do dia de vencimento.
- **Arquivo de ticks externo (`WIN$_202612031149_202612181831.csv`, NÃO ingerido na base M1):** presente e íntegro (`900,456,356` B / `858.74 MiB`, `SHA-256: f60e21cabac0093e6df64af5fe936817c2fc1d34981b454b6933f76c47bd850b`, formato MT5 ticks com milissegundos e preços na grade de `5 pts`). **Atenção:** A cobertura 2026-12-03..2026-12-18 intersecta a faixa selada expanded_m1_win (2026-11-24..2026-12-16). Vedado para descoberta/otimização de estratégias; usar apenas com governança formal de Holdout ou coletar janelas futuras fora de Holdout para calibração de microestrutura.

## 4. Prontidão de Hardware (Manifesto v3.1 Seção 11)

- **Referência congelada:** `Windows 64-bit | Intel Celeron 6305 | 8 GB RAM` | DuckDB `memory_limit='1GB'`, `max_workers=2`, teto `2.5 GB` (`2.560 MB`).
- **RAM RSS pico desta auditoria:** **`48.39 MB`** (`within_budget=True`).
- **Histórico de RSS pico (Ciclos 71–76):** Ciclo 71 (`391,71 MB`), Ciclo 72 (`56,72 MB`), Ciclo 73 (`94,07 MB`), Ciclo 74 (`93,84 MB`), Ciclo 75 (`65,87 MB`), Ciclo 76 (`60,99 MB`) — **100% dentro do orçamento de 8 GB RAM**.
