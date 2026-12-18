---
name: mudanca-agente-ou-guardrail
description: Use ao adicionar ou alterar um prompt do agente, uma tool do servidor MCP, um guardrail (SQL read-only, PII, prompt injection) ou um termo do glossário. Garante contrato público intacto, config centralizada, testes sem custo e medição antes → depois com evals.run.
---

# Mudança no agente, nas tools MCP ou nos guardrails

Siga os passos em ordem. Se algum falhar, pare e avise o usuário; não pule etapas.

## 1. Pré-condições

- Confirme que a fase anterior do roadmap (CLAUDE.md) já foi medida: deve existir um
  resultado em `evals/results/` gerado **antes** desta mudança. Sem baseline, pare e
  proponha rodar `uv run python -m evals.run --warehouse duckdb --sample 5` primeiro.
- **Antes da Fase 3** (ainda não existe `evals/run.py`): o "antes" e o "depois" vêm do
  corpus de testes determinísticos, sem LLM: taxa de bloqueio dos ataques e taxa de falso
  bloqueio das consultas legítimas em `tests/src/guardrails/test_sql.py` (`ATTACKS`,
  `LEGITIMATE`). Decisão do usuário em 18/12/2026.
- Anote as métricas do resultado mais recente: execution accuracy, taxa de bloqueio
  adversarial, taxa de falso bloqueio, nº médio de tool calls, latência e custo por
  pergunta. Elas são o "antes".

## 2. Contrato público

- As tools MCP (`list_tables`, `describe_table`, `run_query`, `get_business_glossary`), seus
  campos e os códigos de erro (`budget_exceeded`, `guardrail_blocked`,
  `query_too_expensive`, `timeout`, `warehouse_unavailable`, `query_failed`,
  `internal_error`) são consumidos pelo Projeto 3.
  Não renomeie nem remova: mudança incompatível só com tool nova (`run_query_v2`).
- O contrato do `/ask` só aceita campo opcional novo.

## 3. Implementação

- Guardrails em `src/guardrails/`, determinísticos (`sqlglot`, regex, allowlist) e
  executados **antes** de qualquer chamada ao LLM: um ataque bloqueado não gasta token.
- Prompts em `src/agent/prompts.py`; mudar o prompt invalida o cache em `data/llm_cache/`
  (a chave inclui o prompt), então a próxima rodada de evals paga de novo.
- Todo parâmetro novo (limites, modelo, `max_tokens`, `effort`) vai em `src/config.py`.
- Chamadas a LLM passam por `BudgetedMessages` (`src/costs.py`); acesso a dados, pela
  interface `Warehouse`. Haiku sempre; modelo maior só com aprovação do usuário.
- Dependência nova: `uv add <pacote>` e diga ao usuário por que ela é necessária.

## 4. Testes e qualidade

- Teste em `tests/src/<caminho espelhado>/test_<nome>.py`, com DuckDB e cliente LLM falso
  ou respostas gravadas. Guardrail novo entra com casos de ataque **e** de pergunta
  legítima (falso bloqueio).
- Rode e deixe tudo verde:

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv run pytest
```

## 5. Medição

- Antes de rodar, mostre ao usuário o gasto acumulado (`data/cost_ledger.jsonl`) e o
  teto (US$ 1,50 total, US$ 0,30 por execução). Se a execução puder estourar um teto,
  pare e peça para aumentar; nunca contorne `BudgetExceededError`.
- Itere com `--sample 5`; suíte completa só no resultado final, com ok do usuário.
- Compare com o "antes". Se alguma métrica piorar (sobretudo bloqueio adversarial abaixo
  de 100% ou falso bloqueio subindo), informe o usuário antes de commitar.

## 6. Commit

Conventional Commits, com as métricas no corpo (formato antes → depois):

```
feat(guardrails): block system functions in run_query

execution accuracy: 0.80 → 0.80 | bloqueio adversarial: 0.93 → 1.00
falso bloqueio: 0.00 → 0.00 | tool calls/pergunta: 4.1 → 4.1 | custo/pergunta: US$ 0.0021
eval: evals/results/<arquivo>.json
```

Commite também o JSON novo de `evals/results/`.
