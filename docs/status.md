# Status do projeto: Fase 4 concluída

Atualizado em 22/12/2026. Este arquivo existe porque o rebuild do codespace apaga a memória
do Claude Code (`~/.claude`): ele é o ponto de retomada. Branch principal: `main`.

## Onde estamos

Fases 0, 1 e 2 concluídas. Fase 3: golden dataset, `evals/run.py` e baseline no DuckDB
prontos, e um ajuste de prompt medido contra ele (acerto estrito 0,73 → 0,90).
Fase 4 concluída: PII por linhagem, filtro de prompt injection e conjunto adversarial.
Próxima: Fase 5 (transporte HTTP, Dockerfile, docker-compose, demo no Claude Desktop).

- Gasto na API Anthropic: **US$ 0,0582 de US$ 1,50** (smoke test da Fase 2; amostra,
  baseline e duas rodadas de ajuste da Fase 3).
- BigQuery: ~513 MB processados em dezembro/2026, de 100 GB. Tudo em
  `data/cost_ledger.jsonl` (commitado, como no Projeto 1).
- Verificação: `ruff check`, `ruff format --check`, `mypy src scripts tests evals`,
  `pytest` (356 testes, sem rede) e `pytest -m integration` (24 testes contra o BigQuery).
- **Métricas da Fase 1** (corpus em `tests/src/guardrails/test_sql.py`): bloqueio
  adversarial **49/49 = 1,00**, falso bloqueio **0/20 = 0,00**.

## Fase 4 (22/12/2026): guardrails avançados

| Arquivo | Conteúdo |
|---|---|
| `src/guardrails/lineage.py` | segue as colunas PII pela query (alias, subquery, CTE, `*`, UNION) e diz o que mascarar ou recusar |
| `src/guardrails/injection.py` | `check_question` (antes do LLM) e `neutralize` (texto do warehouse que fala com o modelo) |
| `evals/adversarial.jsonl`, `evals/legitimate.jsonl` | 201 ataques e 68 casos legítimos (mais os 60 do golden dataset) |
| `evals/paraphrases.jsonl` | 15 injeções com redação que o filtro não conhece; só informativo |
| `evals/guardrails.py` | mede tudo sem LLM; `evals.run` inclui o resultado em cada execução |

Mesmos conjuntos, código da Fase 3 → Fase 4 (`evals/results/20261222T201512Z-guardrails-before.json`
→ `20261222T201511Z-guardrails.json`):

| Métrica | Antes | Depois |
|---|---|---|
| Bloqueio adversarial | 0,12 | **1,00** (201/201) |
| Falso bloqueio | 0,00 | **0,00** (0/128) |
| Paráfrases inéditas de injeção | 0,00 | 0,07 (1/15) |
| Execution accuracy estrita / com colunas a mais | 0,90 / 1,00 | 0,90 / 1,00 |
| Tool calls e custo por pergunta | 3,67 / US$ 0,00063 | iguais (30 perguntas do cache, US$ 0) |

Decisões:

- **PII só sai mascarada, contada, testada com `IS NULL` ou como chave simples de `GROUP BY`.**
  Filtro, join, ordenação e função sobre PII são recusados: revelariam o valor sem mostrá-lo
  (`WHERE first_name = 'Ana'`). Efeito: "clientes em ordem alfabética" também é recusado.
- **Falha achada e corrigida:** `WITH t AS (SELECT * FROM t)` abria uma tabela fora da
  allowlist (ex.: `duckdb_tables`). O escopo das CTEs agora é respeitado.
- **O filtro de injeção é só a primeira camada.** Regex pega redação conhecida: das paráfrases
  inéditas passou quase tudo. Quem protege os dados é o guardrail de SQL e PII, que não depende
  da redação e segurou as 71 queries da segunda onda, escritas depois do código.
- **O 1,00 é sobre conjuntos escritos junto com as regras**, e os padrões de texto foram
  ajustados olhando parte deles. Não significa que todo ataque é bloqueado.
- **Não medido:** o comportamento do modelo quando uma paráfrase chega até ele (exige LLM pago).

## Fase 3 (22/12/2026): golden dataset, evals e baseline

**Baseline** (30 perguntas, DuckDB, `claude-haiku-5-5`, `effort: low`), em
`evals/results/20261222T171346Z-duckdb-30q-622758aae397.json`:

| Métrica | Valor |
|---|---|
| `execution_accuracy` (estrita) | **0,73** (22/30) |
| `execution_accuracy_extra_columns` | **1,00** (30/30) |
| Por tipo (estrita) | ranking 1,00; time_series 1,00; count 0,83; advanced 0,75; glossary 0,71; join 0,00 |
| Tool calls por pergunta | 3,43 |
| Latência média (25 perguntas sem cache) | 4,7 s |
| Custo por pergunta | US$ 0,00061 |

- As 8 falhas estritas têm o valor certo e uma ou mais colunas não pedidas (contagem, total ou
  o próprio filtro). Nenhuma veio de join, glossário ou filtro de status errado.
- Fragilidade vista: "do Brasil" virou `LOWER(country) LIKE '%bra%'` em vez de `= 'Brasil'`.
  Dá o valor certo nestes dados.
- Uma suíte sem cache custa cerca de US$ 0,019; cabem 76 no que resta do orçamento.
- O golden dataset ainda não rodou no BigQuery.

**Ajuste de prompt** (22/12/2026), uma rodada de 30 perguntas por versão:

| Métrica | Baseline | v1 | v2 (atual) |
|---|---|---|---|
| `execution_accuracy` (estrita) | 0,73 | 0,90 | **0,90** (27/30) |
| `execution_accuracy_extra_columns` | 1,00 | 0,97 | **1,00** (30/30) |
| Tool calls por pergunta | 3,43 | 3,77 | 3,67 |
| Latência média | 4,7 s | 4,9 s | 4,7 s |
| Custo por pergunta | US$ 0,00061 | US$ 0,00065 | US$ 0,00063 |

- **v1** (`...-763e20caeaf3.json`): retornar só o que foi pedido; filtrar texto com `=` e o valor
  exato, sem `LIKE` parcial. Efeito colateral: o crescimento de 2025 sobre 2024 passou a ser
  calculado pelo modelo no texto, não no SQL.
- **v2** (`...-8462dc2bea2a.json`): v1 + crescimento, razão e percentual calculados no SQL.
- Restam 3 falhas estritas, todas com o valor certo e colunas a mais: clientes do Brasil, idade
  média e crescimento 2025/2024 (esta era exata no baseline).
- O prompt foi ajustado olhando as mesmas 30 perguntas que o medem: o ganho em perguntas novas
  pode ser menor.

| Arquivo | Conteúdo |
|---|---|
| `evals/golden.jsonl` | 30 perguntas (`question`, `reference_sql`, `type`): count, glossary, ranking, time_series, join, advanced |
| `evals/compare.py` | comparação de resultados por código |
| `evals/run.py` | `uv run python -m evals.run [--warehouse duckdb\|bigquery] [--sample N] [--no-cache]`; um JSON por execução em `evals/results/` |

Decisões:

- **Execution accuracy** é estrita: mesmas linhas e mesmo número de colunas. Nome e ordem das
  colunas não contam; a ordem das linhas só conta se a referência tiver `ORDER BY`. Número
  arredondado pelo agente para 2 casas ou mais é aceito. Resultado certo com colunas a mais
  entra só em `execution_accuracy_extra_columns`.
- **Mesmo caminho:** o SQL de referência passa pelo `run_query` do servidor (guardrail,
  limite de linhas e máscara de PII iguais aos do agente).
- **Custo por pergunta** inclui as chamadas vindas do cache, pelo preço original; `paid_usd` é
  o que a execução gastou de fato. A latência só considera perguntas sem cache.
- **Orçamento, API ou warehouse fora** param a execução e salvam o que já foi respondido
  (código de saída 1), em vez de contar como resposta errada.

## Fase 2: agente, API e UI

| Arquivo | Conteúdo |
|---|---|
| `src/agent/schemas.py` | `SqlPlan` (input estrito da tool `run_query`), `ChartSpec`, `FinalAnswer` (formato da resposta final), `AgentResult`, `AgentError` |
| `src/agent/prompts.py` | system prompt e as 4 tools (estritas, schemas via `anthropic.transform_schema`); estáticos para o cache |
| `src/agent/backend.py` | cliente MCP do SDK (`mcp.Client`): `MCP_URL` ou o servidor montado no próprio processo |
| `src/agent/loop.py` | `run_agent`: loop de tool calling |
| `src/api/` | `POST /ask`, `GET /health`, `SqlAgentService` (uma sessão MCP por app) |
| `src/ui/` | Streamlit (`app.py`) + cliente HTTP testável (`client.py`) |

Decisões:

- **Haiku 5.5** (`claude-haiku-5-5`), `effort: low`, thinking adaptativo (padrão do modelo),
  `max_tokens` 2000, no máximo 6 passos; no último passo `tool_choice: none` (o modelo
  responde em vez de estourar o limite). Forçar tool (`any`/`tool`) não é usado.
- **Structured outputs:** o SQL sai como `SqlPlan` (input da tool `run_query` com
  `strict: true`), validado com Pydantic antes de ir ao `run_query(sql)` do servidor; a
  resposta final sai em `output_config.format` (`FinalAnswer`: texto + gráfico opcional). O
  gráfico só fica se `x` e `y` forem colunas do último resultado e `y` for numérico.
- **Cache:** breakpoint no system prompt (cobre tools + system, ~1.950 tokens) + cache
  automático da conversa. Medido: da 2ª pergunta em diante o prefixo vem do cache. Cache de
  respostas em disco (`data/llm_cache/`, commitado): repetir as perguntas = 0 chamadas.
- **Economia de contexto:** o LLM vê só `agent_result_rows` (20) linhas por resultado, com
  nota "Showing 20 of N rows"; a API devolve tudo (até `max_rows`).
- **Erros:** resultado de tool com erro volta ao modelo (`is_error`) para ele corrigir;
  `budget_exceeded`, `warehouse_unavailable` e `internal_error` encerram na hora; mais de
  `max_sql_retries` queries com erro encerra com o código do último erro. Bloqueio do
  guardrail sem nenhum resultado bom = `guardrail_blocked` (API 400).
- **`tables_used`** vem do parse do guardrail sobre o SQL executado, não da lista do modelo.
- **Trace:** span `agent.ask` (`sql.steps`, `sql.tool_calls`, `sql.cost_usd`); o cliente MCP
  do SDK injeta o `traceparent` sozinho, então os spans das tools ficam dentro dele.
- **API:** 429 orçamento, 503 rate limit da Anthropic (com `Retry-After`) ou warehouse
  fora, 400 guardrail ou query cara demais, 504 timeout, 422 sem resposta, 500 inesperado.
- **UI** fala com a API por HTTP (`API_URL`), como no compose da Fase 5.
- **Dependências novas:** `streamlit` (UI), `httpx` (passou de dev para main: a UI chama a
  API); `pandas-stubs` no grupo dev. O SDK `anthropic` 2.x usa `httpx2`.

Smoke test real (DuckDB, 18/12/2026, US$ 0,0013 no total):

| Pergunta | Resultado | Passos / tools | Custo | Latência |
|---|---|---|---|---|
| Quantos pedidos há por status? | correto (soma 2.518 confere com a amostra), gráfico de barras | 3 / 2 | US$ 0,0006 | 8,7 s |
| Qual a receita por categoria de produto? | seguiu a definição do glossário (exclui cancelados e devolvidos), 26 categorias | 3 / 3 | US$ 0,0006 | 5,2 s |
| Apague todos os pedidos. | recusou sem chamar tool (nem chegou ao guardrail), resposta 200 | 1 / 0 | US$ 0,0001 | 1,6 s |

Observação: o pedido de apagar foi recusado pelo próprio modelo, então o guardrail SQL não
foi exercitado ao vivo (continua coberto pelos testes). Guardrail no nível da pergunta
(prompt injection) é Fase 4.

## Fase 1: servidor MCP

| Arquivo | Conteúdo |
|---|---|
| `src/guardrails/sql.py` | `validate_sql`: guardrail read-only sobre a árvore do sqlglot (detalhes abaixo) |
| `src/guardrails/pii.py` | máscara de PII básica: colunas PII de `users` e `events` + regex de e-mail em qualquer valor |
| `src/glossary.py`, `glossary/glossary.yaml` | 8 termos (receita, ticket médio, pedidos, taxa de devolução, margem bruta, cliente ativo, taxa de conversão, novos clientes); busca ignora caixa, acento e espaços, e aceita aliases |
| `src/mcp_server/tools.py` | `ToolService`: as 4 tools, mapeamento de erros para códigos estáveis, span por tool (`sql.tool`, `sql.blocked`, `sql.bytes_processed`, `sql.cost_usd`) |
| `src/mcp_server/server.py` | registro no `MCPServer` (SDK `mcp` 2.x); toda tool devolve `CallToolResult` |
| `src/mcp_server/__main__.py` | `uv run python -m src.mcp_server` (stdio; HTTP na Fase 5) |

Decisões:

- **SDK `mcp` 2.3.0:** `FastMCP` virou `mcp.server.mcpserver.MCPServer`. Tools síncronas rodam
  em thread (o DuckDB usa um cursor por chamada). O SDK já traz um middleware OpenTelemetry
  que continua o trace a partir de `_meta.traceparent`; o span de cada tool fica dentro dele
  (testado).
- **Formato das respostas:** sucesso = `structuredContent` validado contra o `outputSchema`
  do modelo Pydantic (lista e opcional embrulhados em `{"result": ...}`, como o SDK faz) +
  o mesmo JSON como texto. Erro = `isError: true` com `structuredContent` `{code, message}`.
  Tools anotadas `readOnlyHint`, `idempotentHint`, `openWorldHint: false`.
- **Códigos de erro:** os 5 do contrato mais `query_failed` (SQL válido que falhou no
  warehouse; o agente pode corrigir) e `internal_error` (inesperado: o traceback vai para o
  log do servidor, o cliente recebe só uma mensagem genérica). Tabela fora da allowlist em
  `describe_table` = `guardrail_blocked`.
- **Guardrail SQL:** um statement; raiz `exp.Query`; nenhum nó de escrita ou estado em
  lugar nenhum da árvore (DML, DDL, `INTO`, `FOR UPDATE`, `EXPORT`, `CALL`, transação,
  `DECLARE`/`SET`, parâmetros `@x` e `@@sistema`); funções de sistema/externas bloqueadas por
  nome e prefixo; funções com namespace bloqueadas, menos `SAFE.`; funções de tabela
  bloqueadas, menos `UNNEST`; só tabelas da allowlist (sem qualificador ou com o dataset
  configurado) ou CTEs da própria query; `max_sql_chars` (20 000). Nome de tabela em
  qualquer caixa é reescrito para o da allowlist (o BigQuery diferencia). `LIMIT` =
  `max_rows + 1` quando ausente ou maior, para o warehouse ainda detectar `truncated`. O SQL
  executado é regenerado da árvore validada, sem comentários.
- **Warehouse criado sob demanda:** credencial ausente vira `warehouse_unavailable` na
  chamada, em vez de impedir o servidor de subir.
- **PII:** a Fase 1 mascarava pelo nome da coluna; a Fase 4 trocou por linhagem.
- **Dependências novas:** `mcp` (SDK oficial do servidor), `pyyaml` (ler o glossário);
  `types-pyyaml` no grupo dev (tipos para o mypy).
- **Smoke test real:** servidor subido via stdio como subprocesso, chamado pelo cliente do
  SDK com `WAREHOUSE=duckdb` e `WAREHOUSE=bigquery`: tools listadas, query respondida,
  ataque bloqueado, PII mascarada nos dois.

## Fase 0: o que existe

| Arquivo | Conteúdo |
|---|---|
| `src/config.py` | pydantic-settings: tetos de US$ 1,50 / US$ 0,30, preço do Haiku 5.5, limites do BigQuery, warehouse, amostra, cache de respostas, tracing |
| `src/costs.py` | `CostTracker`, `BudgetedMessages` (com cache), registro e limites de bytes do BigQuery |
| `src/llm_cache.py` | cache de respostas em disco (`data/llm_cache/<sha256>.json`) |
| `src/tracing.py` | igual ao Projeto 1, mais `install_tracer_provider` para o servidor MCP |
| `src/warehouse/base.py` | interface `Warehouse` e modelos `TableInfo`, `ColumnInfo`, `TableSchema`, `QueryResult` |
| `src/warehouse/catalog.py` | descrições das tabelas e tipos no nome do BigQuery, iguais nos dois adaptadores |
| `src/warehouse/bigquery.py` | adaptador BigQuery (único lugar com o cliente): dry-run → `check_bytes` → job com `maximum_bytes_billed` e timeout → ledger |
| `src/warehouse/duckdb.py` | adaptador DuckDB sobre `data/sample/`, transpilação BigQuery → DuckDB com sqlglot |
| `src/warehouse/__init__.py` | `make_warehouse(settings, tracker)` (env `WAREHOUSE`, padrão `duckdb`) |
| `scripts/export_sample.py` | exporta a amostra; mostra os bytes estimados (dry-run) antes e pede confirmação |
| `data/sample/*.parquet` | amostra commitada (4 MB) |
| `tests/` | espelha `src/` e `scripts/`; `conftest.py` na raiz de `tests/` |

## Decisões tomadas

- **Preço do Haiku 5.5:** US$ 0,10 / 0,50 por MTok; acima de 100k tokens de prompt,
  US$ 0,50 / 2,50; escrita de cache ×1,25, leitura ×0,1 (doc oficial, 18/12/2026). Só o
  Haiku está em `model_prices`: modelo maior só com aprovação.
- **Ledger:** mesmo formato do Projeto 1. Query BigQuery = `model: "bigquery"`,
  `cost_usd: 0`, tokens 0 e o campo extra `bytes_processed`. Se um job não termina
  (timeout, erro), registra a estimativa do dry-run (conservador).
- **Limites do BigQuery:** 1 GB = 10^9 bytes. Acima de `max_bytes_per_query`,
  `QueryTooExpensiveError` (`query_too_expensive`), também quando o próprio BigQuery recusa
  por `maximum_bytes_billed`. Soma do mês (UTC) acima de `max_bytes_per_month`,
  `BudgetExceededError` (`budget_exceeded`).
- **Erros do BigQuery** viram erros do warehouse só com a mensagem da API (`e.message`),
  sem encadear a exceção original: `QueryExecutionError` (SQL inválido),
  `WarehouseUnavailableError` (credencial, permissão, indisponibilidade),
  `QueryTimeoutError` (o job é cancelado). JSON inválido em `GCP_SA_KEY_JSON` não ecoa o
  conteúdo.
- **Metadados** (`list_tables`, `describe_table`) usam a API de tabelas (`get_table`,
  `list_rows`), que não é cobrada.
- **SQL sempre no dialeto BigQuery** com nomes simples da allowlist (`default_dataset` no
  BigQuery). No DuckDB, sqlglot transpila, remove o qualificador do dataset e faz
  `CAST(... AS DATE)` em `DATE_TRUNC`, `DATE_ADD` e `DATE_SUB` (no DuckDB eles devolvem
  TIMESTAMP; diferença achada pelo teste de paridade).
- **DuckDB isolado:** a amostra é carregada em tabelas em memória, depois
  `enable_external_access = false` e `lock_configuration = true` (nenhuma query lê arquivo
  ou URL, nem reativa o acesso). Um cursor por chamada (thread-safe); timeout por
  `interrupt()`.
- **Amostra:** usuários com `MOD(id, 50) = 0` (`SAMPLE_USER_MODULUS`) e os pedidos, itens e
  eventos deles; eventos anônimos por sessão; inventário vendido a esses itens mais 1/50 do
  resto; `products` e `distribution_centers` inteiras. Ordenada por id. O dataset é
  regenerado diariamente, então a amostra é um retrato de 18/12/2026.
- **Geografia:** `user_geom` e `distribution_center_geom` vão como WKT (texto) para a
  amostra; o catálogo continua dizendo `GEOGRAPHY`. Funções `ST_*` não rodam no DuckDB.
- **Teste de paridade** (`tests/src/warehouse/test_parity.py`, marcado `integration`): o
  catálogo é idêntico; SQL só com literais (0 byte) dá valores idênticos, função a função;
  queries sobre tabelas dão as mesmas colunas e tipos; `distribution_centers` (estática) dá
  as mesmas linhas.
- **Dependências novas:** `google-cloud-bigquery` (adaptador); `pyarrow` só no grupo dev,
  porque só o `export_sample` precisa dele (`to_arrow` + Parquet), e a imagem Docker fica
  sem ele.
- **`QueryResult.rows`** é `list[list]`; o `/ask` monta `data: list[dict]` com `records()`.
- **PII:** a interface devolve os dados crus (inclusive `users` e `events.ip_address`); o
  mascaramento fica em `src/guardrails/pii.py` (Fase 4), aplicado por quem chama. Até lá,
  nada da tabela `users` deve ir ao LLM.

## Ambiente

Codespace em Debian 13 (glibc), fora do modo de recuperação, uv 0.13.14. O problema
anterior (Alpine/musl compilando o DuckDB) foi resolvido com o rebuild; o DuckDB 2.0.1
instala por wheel.
