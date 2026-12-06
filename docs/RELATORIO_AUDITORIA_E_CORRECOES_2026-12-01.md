# Auditoria e correções — Prumo Desktop Intelligence Fase 1 (01/12/2026)

Versão resultante: **0.3.0** (0.2.0 = correções; 0.3.0 = + notícias, ver final). Modo continua **PAPER / observador**: nenhuma ordem real é enviada.

## O que foi verificado
- Checksum SHA-256 do zip recebido: confere.
- Testes antes das correções: 34 (TypeScript) + 46 (Python) passavam. Achados abaixo foram **reproduzidos** contra o serviço rodando, não apenas lidos.
- Testes depois: **38 (TypeScript) + 60 (Python) = 98 aprovados**.

## Achados críticos e correção
| # | Achado (reproduzido) | Correção |
|---|---|---|
| 1 | Paper abriu 500 unidades com limite de 2: contexto de risco e intenção eram independentes; entrada usou tick de 6 h antes | `/simulation/open` exige `intent.units == proposed_units`; idade do tick ≤ `max_quote_age_ms` (`ValueError` se vencido); contadores `trades_today` e `consecutive_losses` derivados do estado do servidor |
| 2 | Gate devolvia `CANDIDATO_A_ENTRADA` com evidência autodeclarada e `max_feed_age_ms = 10¹²` | Política de risco aprovada **no servidor** (`PUT /api/v1/policy/risk`; sem ela tudo bloqueia; o cliente só pode apertar limites); kill switch persistente no servidor; teto de 5 s para a idade da cotação no gate |
| 3 | `ZoneInfo` carregado na importação sem `tzdata`: motor provavelmente não inicia no Windows | `tzdata` como dependência (Windows) + `--collect-data tzdata` no PyInstaller + fallback UTC−03:00 com aviso |
| 4 | Token velho lido do disco após (re)início; `validate-resilience` só olhava `/health` | Tauri apaga o token antes de cada spawn; escrita atômica no Python; cliente tenta de novo em 401; teste de resiliência agora exercita endpoint autenticado |
| 5 | `npm run build` quebrava (`zod` ausente) e havia código de template morto | Removidos `auth`, `app-data`, `db`, `multiplayer`, `preview-*`, `og`, `server/`, `eslint.config.mjs`; `tsconfig` sem exclusões; varredura: 0 imports sem dependência |

## Altos
- **Erros HTTP:** todas as exceções viram JSON com status útil (400/403/404/409/413/503/500); `RuntimeError` e header não-ASCII não derrubam mais a conexão; validação do header `Host` (anti DNS-rebinding); timeout de 15 s por conexão.
- **Calendário:** filtro de datas normaliza para UTC (e exige fuso); sem `start` devolve primeiro os eventos futuros; classificação por palavra inteira ("Federal" ≠ "Fed"); eventos cancelados/removidos do feed saem das consultas (histórico mantido); eventos sem tema não afetam WIN/WDO; campo `importance` (heurística); redirecionamento para host fora do BCB é recusado; erros de HTTP/SQLite tratados.
- **IA:** t do Brier corrigido pela sobreposição de rótulos (÷√horizonte), limiar 1,96 (dois cabeçotes), ECE ≤ 0,10 exigido.
- **Validação:** mínimo de 30 operações OOS, p ≤ 0,05, IC95% da expectativa não pode incluir zero, DSR conta candidatos × 4 estratégias.
- **Futuros:** `perContractFee`, `isFuture` (sem aluguel de ativo, sem teto de alavancagem por nocional) e `marginPerContract` no modelo de custos. Valores reais **não** foram preenchidos.
- **Supervisor Tauri:** backoff reseta após execução estável (>60 s); aviso após 5 falhas rápidas; o serviço encerra se o pipe do pai fechar (mitiga sidecar órfão); validadores de argumentos ancorados; mesmo diretório de dados do Python.
- **Persistência:** conexões SQLite fechadas, schema criado uma vez, retenção de eventos (200 mil) e decisões (50 mil), `paper_tick` não é mais gravado a cada tick; estado do paper com fsync, persistência de ticks limitada a 1/s, arquivo corrompido vai para quarentena e **não derruba mais o serviço** (simulação fica bloqueada com mensagem clara).
- **Interface:** walk-forward em Web Worker (com fallback), 60 permutações; ids únicos no Desk; cliente do motor com timeout, retry de token e mensagens de erro do serviço; CSP sem Google Fonts.
- **Build do sidecar:** IA (langgraph/litellm) só com `-WithAI`; smoke test de `/health` e SHA-256 do executável.

## Ainda pendente (não resolvido nesta rodada)
1. **Evidências do gate** (`real_market_data`, `out_of_sample_validated`, `positive_net_edge`…) continuam declaradas pelo chamador até existir feed e validação reais no servidor. `daily_pnl_pct` e `open_risk_pct` também.
2. **Rótulo da IA** (alta > 0,25 ATR em 5 barras) ainda difere do resultado do trade (stop 1,8 ATR, alvo 2R, 20 barras). Alinhar exige redesenhar o alvo de treino.
3. **Custos, margem e tributação reais de WIN/WDO** precisam ser preenchidos com os valores da corretora/B3 e validados; o módulo de IR segue regras de ações.
4. **Não executado neste ambiente:** compilação Rust (`cargo`), `tsc`/`vite build` (sem `node_modules` nem rede), scripts PowerShell e qualquer teste no Windows. Rode `npm install`, `npm run typecheck`, `npm run build`, `npm run test`, `.\scripts\build-sidecar.ps1` e o teste de resiliência antes de confiar.
5. Sem `package-lock.json` (gere com `npm install` e versione).
6. `analyze.ts` (1.515 linhas) e `Desk.tsx` revisados só por amostragem.

## Adição 0.3.0 — Notícias mundiais (RSS + GDELT) com rodapé em looping
- **Motor (`news.py`)**: 17 feeds RSS/Atom públicos (Bloomberg, CNN, CNBC, MarketWatch, BBC, Guardian, Al Jazeera, DW, SCMP, Fed, BCE, g1, InfoMoney) + 2 consultas GDELT (mundo e Brasil), configuráveis em `config/news-sources.json` (um `news-sources.json` na pasta de dados do usuário tem prioridade).
- **Só título, link, fonte e horário** são guardados (sem texto das matérias). Duplicatas entre fontes são removidas pelo título normalizado; itens com mais de 48 h são descartados; retenção de 72 h / 3.000 itens.
- **Classificação transparente** (palavras inteiras, PT/EN): bancos centrais, inflação, geopolítica, atividade/emprego, commodities, câmbio/juros EUA, Brasil, China, crise/volatilidade, mercados → `relevance` 0–100 e `impact` ALTA/MEDIA/BAIXA. É priorização de atenção, **não** previsão de impacto em preço nem sinal de operação.
- **Isolamento por fonte**: cada fonte tem status próprio; fonte fora do ar, redirecionada para outro domínio ou que devolve algo que não é feed vira erro só daquela fonte. XML com DOCTYPE/ENTITY é recusado; só links http(s) sem credenciais; limite de 2 MB por resposta; GDELT respeita o espaçamento de 5 s.
- **Atualização automática** em segundo plano a cada 5 min (`PRUMO_NEWS_AUTOREFRESH=0` desliga) + `POST /api/v1/intelligence/news/refresh` (202, não bloqueia). Consultas: `GET /api/v1/intelligence/news` (`limit`, `min_relevance`, `category`, `since`, `sort`) e `/news/status`.
- **Interface**: rodapé fixo `NewsTicker` com manchetes em loop contínuo, selo ALTA, idade e fonte; pausa ao passar o mouse/foco ou no botão; botão de atualizar; aviso quando desatualizado/offline; respeita `prefers-reduced-motion` (rolagem manual); links abrem no navegador do sistema (`@tauri-apps/plugin-shell`, permissão `shell:allow-open`).
- **Testes**: +10 Python e +4 TypeScript (feeds de exemplo, sem rede). Total: **42 (TS) + 70 (Python) = 112**.
- **Não verificado aqui (sem rede)**: se cada URL de feed ainda está ativa e a sintaxe exata da consulta GDELT. O app mostra o status por fonte; ajuste/remova feeds mortos em `news-sources.json`. Bloomberg/CNN/CNBC podem mudar ou encerrar feeds sem aviso, e os termos de uso de cada site continuam valendo (o Prumo só exibe manchete + link).
- **Tempo real do gráfico** continua para a próxima fase: exige um adaptador de cotações (ex.: ProfitDLL/Nelogica, MetaTrader 5 ou API da corretora) alimentando `/api/v1/simulation/tick` e o gráfico; o endpoint de tick, a validação de ordem e a idade máxima de cotação já existem.
