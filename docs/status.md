# Status do projeto: Fase 0 concluída

Atualizado em 18/12/2026. Este arquivo existe porque o rebuild do codespace apaga a memória
do Claude Code (`~/.claude`): ele é o ponto de retomada.

## Onde estamos

Fase 0 (Fundação), itens 1 a 8: **concluída e verificada**. Próxima: Fase 1 (servidor MCP
com as tools e o guardrail SQL read-only).

- Gasto na API Anthropic: **US$ 0,00 de US$ 1,50** (nenhuma chamada paga).
- BigQuery: 513 MB processados em dezembro/2026, de 100 GB (export da amostra; os testes de
  paridade processam quase nada). Tudo registrado em `data/cost_ledger.jsonl` (commitado,
  como no Projeto 1).
- Verificação: `ruff check`, `ruff format --check`, `mypy src scripts tests`,
  `pytest` (108 testes, sem rede) e `pytest -m integration` (24 testes contra o BigQuery).

## O que existe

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
