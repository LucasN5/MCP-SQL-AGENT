# Status do projeto: Fase 0 (em andamento)

Atualizado em 18/12/2026. Branch `wip/fase-0`. Este arquivo existe porque o rebuild do
codespace apaga a memória do Claude Code (`~/.claude`): ele é o ponto de retomada.

## Onde estamos

Fase 0 (Fundação), itens 1 a 4 do prompt: código escrito, **ainda não testado**. O venv
nunca foi instalado neste container (ver "Ambiente" abaixo).

- Gasto na API Anthropic: **US$ 0,00 de US$ 1,50** (nenhuma chamada paga; não existe
  `data/cost_ledger.jsonl`).
- BigQuery: nenhuma query executada.

## O que foi criado

| Arquivo | Conteúdo |
|---|---|
| `pyproject.toml` | `[tool.ruff]` e `[tool.mypy]` iguais aos do Projeto 1; pytest com marker `integration` (BigQuery), excluído por padrão (`-m 'not integration'`) |
| `.python-version`, `.gitignore` | copiados do Projeto 1 |
| `.claude/settings.json`, `.claude/hooks/ruff-on-edit.sh` | copiados do Projeto 1 (ruff format + check a cada edição) |
| `.claude/skills/mudanca-agente-ou-guardrail/SKILL.md` | skill no formato da `nova-variante-retrieval` do Projeto 1 |
| `src/config.py` | pydantic-settings: tetos de US$ 1,50 / US$ 0,30, preço do Haiku 5.5, limites do BigQuery, warehouse, cache de respostas, tracing |
| `src/llm_cache.py` | cache de respostas em disco (`data/llm_cache/<sha256>.json`) |
| `src/costs.py` | `CostTracker`, `BudgetedMessages` (com cache), registro e limites de bytes do BigQuery |
| `src/tracing.py` | igual ao Projeto 1, mais `install_tracer_provider` para o servidor MCP |
| `src/warehouse/base.py` | interface `Warehouse` e modelos `TableInfo`, `ColumnInfo`, `TableSchema`, `QueryResult` |
| `tests/src/` | `conftest.py` (fixtures `settings` e `spans`), `test_costs.py`, `test_llm_cache.py`, `test_tracing.py`, `warehouse/test_base.py` |

## Decisões tomadas

- **Preço do Haiku 5.5:** US$ 0,10 / 0,50 por MTok; acima de 100k tokens de prompt,
  US$ 0,50 / 2,50; escrita de cache ×1,25, leitura ×0,1. Conferido na doc oficial em
  18/12/2026 (platform.claude.com/docs/en/models/haiku-5-5/overview). Só o Haiku está em
  `model_prices`: modelo maior só com aprovação.
- **Ledger:** mesmo formato do Projeto 1. Query BigQuery = `model: "bigquery"`,
  `cost_usd: 0`, tokens 0 e o campo extra `bytes_processed`.
- **Limites do BigQuery:** 1 GB = 10^9 bytes (o BigQuery cobra em unidades decimais).
  Acima de `max_bytes_per_query`, `QueryTooExpensiveError` (código MCP
  `query_too_expensive`). Soma do mês corrente (UTC) no ledger acima de
  `max_bytes_per_month`, `BudgetExceededError` (`budget_exceeded`).
- **Cache de respostas:** a chave é o sha256 da requisição inteira (modelo, max_tokens,
  system, messages, tools e demais parâmetros), então mudar o prompt invalida o cache.
  Um acerto no cache não checa orçamento, não grava no ledger e conta em
  `tracker.cache_hits`; por isso o CI reproduz respostas gravadas com orçamento 0. Uma
  chamada bloqueada pelo orçamento não grava nada no cache. O diretório é commitado.
  Desliga com `LLM_CACHE_ENABLED=false` ou `make_llm_cache(settings, enabled=False)` (flag
  `--no-cache` nos scripts).
- **`QueryResult.rows`** é `list[list]` (nomes das colunas uma vez só, em `columns`), para
  economizar tokens quando o resultado vai ao LLM. O `/ask` monta `data: list[dict]` com
  `QueryResult.records()`.
- **Valores do warehouse:** a interface devolve JSON pronto (`to_json_value`: datas em
  ISO, Decimal em float, NaN em null). O mascaramento de PII fica fora da interface, em
  `src/guardrails/pii.py` (Fase 4), aplicado por quem chama.
- **Tracing:** `fastapi` e `opentelemetry-instrumentation-fastapi` entram já na Fase 0,
  porque `src/tracing.py` (padrão do Projeto 1) os importa. Atributos `sql.*` no lugar de
  `rag.*`.
- **Testes:** em `tests/src/`, espelhando `src/`, como no Projeto 1. Nenhum teste depende
  dos valores padrão de orçamento.

## O que falta na Fase 0

1. Instalar as dependências no container glibc:
   ```bash
   uv add fastapi opentelemetry-instrumentation-fastapi
   uv add --dev pytest ruff mypy httpx
   ```
   O `pyproject.toml` e o `uv.lock` já têm anthropic, pydantic, pydantic-settings,
   opentelemetry (api, sdk, exporter OTLP/HTTP), sqlglot e duckdb 2.0.1.
2. Rodar `uv run pytest`, `uv run ruff check . && uv run ruff format --check .` e
   `uv run mypy src tests`, corrigir o que falhar e reportar o status dos itens 1 a 4.
3. **Parar antes de conectar no BigQuery.** Depois: itens 5 a 8 (adaptador BigQuery com
   dry-run e `maximum_bytes_billed`, `scripts/export_sample.py` mostrando os bytes
   estimados **antes** de exportar, adaptador DuckDB com transpilação via sqlglot e o teste
   comparando os dois adaptadores, marcado `integration`).

## Ambiente: o problema do DuckDB e a decisão

O shell do codespace estava em **Alpine Linux 3.23 (musl)**, e não em
`mcr.microsoft.com/devcontainers/python:3.12` (Debian/glibc). O DuckDB 2.0.1 só publica
wheel manylinux (glibc); no musl, o `uv` passou a compilá-lo do código-fonte (mais de 1 h
em 2 cores), e a compilação foi interrompida quando a sessão terminou.

Opções avaliadas: (1) compilar uma vez; (2) fixar `duckdb<1.4`, a última versão com wheel
musllinux; (3) rodar na imagem glibc que o devcontainer declara.
**Decisão do usuário: opção 3.** Não fixar a versão do DuckDB nem compilar nada.

### Diagnóstico (18/12/2026)

- `/workspaces/.codespaces/.persistedshare/RECOVERY-REASON-FILE` (gravado em 17/12 às
  18:23, dois minutos depois da criação do codespace):
  `Error code: 1302 (UnifiedContainersErrorFatalCreatingContainer)`.
- O `read-config.json` do container tem `"CODESPACES_RECOVERY_CONTAINER": "true"`:
  confirmado que o codespace está em **modo de recuperação**.
- Causa do erro 1302: **não aparece em nenhum log disponível**. O `creation.log` atual foi
  reescrito no reinício de 18/12 (`docker start` do container de recuperação, tudo com
  sucesso), e o `vsserverhostlog.txt` não tem linhas de erro. O log da criação original,
  de 17/12, não foi preservado.
- O `.devcontainer/devcontainer.json` é JSON válido (`python3 -m json.tool`), a telemetria
  do Codespaces o registra como `isDevContainerJsonValid: true`, e ele é idêntico à cópia
  usada na criação (`repo_devcontainer.json`). Não há indício de erro no repositório, então
  ele **não foi alterado**.
- Próximo passo do usuário: **Ctrl+Shift+P → Codespaces: Full Rebuild Container**. Se o
  rebuild cair de novo em recuperação, o `creation.log` novo vai mostrar o erro real (ver
  "Se o rebuild falhar" abaixo).

### Depois do rebuild, conferir

```bash
cat /etc/os-release                       # esperado: Debian, não Alpine
env | grep CODESPACES_RECOVERY_CONTAINER  # esperado: nada
uv --version                              # 0.13.14, instalado pelo postCreateCommand
```

### Se o rebuild falhar

Ler `/workspaces/.codespaces/.persistedshare/creation.log` logo depois (antes de qualquer
reinício) e procurar o primeiro `error`/`failed`. Causas comuns fora do repositório: falha
temporária ao baixar a imagem ou as features, dotfiles e cota de armazenamento.
