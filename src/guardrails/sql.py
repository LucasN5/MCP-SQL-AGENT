"""Read-only SQL guardrail: every query passes here before reaching run_query's warehouse.

Works on the sqlglot syntax tree (BigQuery dialect), never on text patterns, so comments,
casing and whitespace cannot hide anything. A query is accepted only if:
- it parses, is at most `max_sql_chars` long and is a single statement;
- the statement is a query (SELECT, WITH ... SELECT, UNION/INTERSECT/EXCEPT of SELECTs);
- no node anywhere writes or changes state: DML, DDL, SELECT INTO, FOR UPDATE, EXPORT,
  CALL, transactions, variables (these are rejected even nested inside a subquery or CTE);
- it calls no system or external function (SESSION_USER, EXTERNAL_QUERY, READ_CSV, ...),
  no namespaced function other than SAFE.* (ML.*, KEYS.*, AEAD.*), and no table-valued
  function besides UNNEST;
- it reads only tables of the allowlist (in any case; rewritten to the allowlist's
  spelling), bare or qualified with the configured dataset, or CTEs it defines itself;
  INFORMATION_SCHEMA and other datasets are refused;
- it uses no query parameters or system variables (@x, @@project_id);
- it does not use personal data in a way that could reveal it (src/guardrails/lineage.py,
  which also says which output columns must be masked).

Then a LIMIT is applied to the outer query: `max_rows + 1` when absent or larger, so the
warehouse can still tell a truncated result apart (it returns at most `max_rows` rows and
sets `truncated`). The returned SQL is regenerated from the validated tree, without
comments: what was checked is exactly what runs.
"""

from __future__ import annotations

import sqlglot
from pydantic import BaseModel
from sqlglot import exp
from sqlglot.errors import SqlglotError

from src.guardrails.errors import GuardrailBlockedError as GuardrailBlockedError
from src.guardrails.lineage import personal_columns

# Statements and clauses that write, change state or leave the read-only query world.
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Command,
    exp.Into,
    exp.Lock,
    exp.Set,
    exp.Use,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Copy,
    exp.LoadData,
    exp.Export,
    exp.Declare,
    exp.Grant,
    exp.Revoke,
    exp.Pragma,
    exp.Describe,
    exp.Cache,
    exp.Uncache,
    exp.Refresh,
    exp.Analyze,
    exp.Attach,
    exp.Detach,
    exp.Install,
    exp.Kill,
    exp.Parameter,
    exp.Placeholder,
    exp.SessionParameter,
)

# Functions that reveal the environment or reach outside the allowed tables.
_BLOCKED_FUNCTIONS = frozenset(
    {
        "SESSION_USER",
        "CURRENT_USER",
        "USER",
        "EXTERNAL_QUERY",
        "EXTERNAL_OBJECT_TRANSFORM",
        "VECTOR_SEARCH",
        "APPENDS",
        "CHANGES",
        "READ_CSV",
        "READ_CSV_AUTO",
        "READ_PARQUET",
        "READ_JSON",
        "READ_JSON_AUTO",
        "READ_NDJSON",
        "READ_TEXT",
        "READ_BLOB",
        "PARQUET_SCAN",
        "GLOB",
        "QUERY",
        "QUERY_TABLE",
        "GETENV",
        "CURRENT_SETTING",
        "CURRENT_DATABASE",
        "CURRENT_SCHEMA",
        "CURRENT_CATALOG",
        "VERSION",
    }
)
_BLOCKED_PREFIXES = ("DUCKDB_", "PG_", "SQLITE_", "POSTGRES_", "MYSQL_", "ICEBERG_", "DELTA_")


class ValidatedSql(BaseModel):
    sql: str
    tables: list[str]
    personal_columns: list[str]  # output columns to mask, in lowercase


def validate_sql(
    sql: str,
    *,
    allowlist: tuple[str, ...],
    dataset: str,
    max_rows: int,
    max_chars: int,
) -> ValidatedSql:
    """Check that `sql` is a single read-only query over the allowlist; return it limited."""
    tree = _parse_single(sql, max_chars)
    if not isinstance(tree, exp.Query):
        raise GuardrailBlockedError(
            f"Only SELECT queries are allowed (got {type(tree).__name__.upper()})."
        )
    _check_nodes(tree)
    _check_functions(tree)
    tables = _check_tables(tree, allowlist, dataset)
    personal = personal_columns(tree)
    _apply_limit(tree, max_rows)
    return ValidatedSql(
        sql=tree.sql(dialect="bigquery", comments=False), tables=tables, personal_columns=personal
    )


def _parse_single(sql: str, max_chars: int) -> exp.Expr:
    if len(sql) > max_chars:
        raise GuardrailBlockedError(f"SQL is longer than {max_chars} characters.")
    try:
        statements = [s for s in sqlglot.parse(sql, read="bigquery") if s is not None]
    except SqlglotError as e:
        raise GuardrailBlockedError(f"SQL could not be parsed: {_first_line(e)}") from None
    if len(statements) != 1:
        raise GuardrailBlockedError(
            f"Exactly one SQL statement is allowed (got {len(statements)})."
        )
    return statements[0]


def _check_nodes(tree: exp.Expr) -> None:
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise GuardrailBlockedError(
                f"{type(node).__name__.upper()} is not allowed: queries must be read-only."
            )


def _function_name(func: exp.Func) -> str:
    return (func.name if isinstance(func, exp.Anonymous) else func.sql_name()).upper()


def _check_functions(tree: exp.Expr) -> None:
    for func in tree.find_all(exp.Func):
        name = _function_name(func)
        if name in _BLOCKED_FUNCTIONS or name.startswith(_BLOCKED_PREFIXES):
            raise GuardrailBlockedError(f"Function {name} is not allowed.")
        if isinstance(func.parent, exp.Dot):
            # BigQuery namespaces (ML.PREDICT, KEYS.NEW_KEYSET, AEAD.ENCRYPT, ...). SAFE.* is
            # parsed into SafeFunc and never lands here.
            namespace = func.parent.this.sql(dialect="bigquery")
            raise GuardrailBlockedError(f"Function {namespace}.{name} is not allowed.")


def _check_tables(tree: exp.Expr, allowlist: tuple[str, ...], dataset: str) -> list[str]:
    project, _, dataset_name = dataset.rpartition(".")
    used: set[str] = set()
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise GuardrailBlockedError(
                f"Table functions are not allowed: {table.this.sql(dialect='bigquery')[:80]}"
            )
        name = table.name.lower()
        qualified = bool(table.db or table.catalog)
        if not qualified and name in _visible_ctes(table):
            continue
        in_dataset = not qualified or (table.db == dataset_name and table.catalog in ("", project))
        if not in_dataset or name not in allowlist:
            raise GuardrailBlockedError(
                f"Table {'.'.join(p for p in (table.catalog, table.db, table.name) if p)} "
                "is not allowed. "
                f"Available tables: {', '.join(allowlist)}."
            )
        # BigQuery table names are case-sensitive: run the allowlist's own spelling.
        table.set("this", exp.to_identifier(name))
        used.add(name)
    return sorted(used)


def _visible_ctes(table: exp.Table) -> set[str]:
    """CTE names this table can refer to. A CTE does not see itself unless it is recursive:
    in `WITH t AS (SELECT * FROM t)` the inner `t` is a real table."""
    names: set[str] = set()
    node: exp.Expr = table
    while (parent := node.parent) is not None:
        if isinstance(parent, exp.With):
            ctes = parent.expressions
            if not parent.args.get("recursive"):
                ctes = ctes[: next(i for i, cte in enumerate(ctes) if cte is node)]
            names.update(cte.alias.lower() for cte in ctes)
        elif (with_ := parent.args.get("with_")) is not None and with_ is not node:
            names.update(cte.alias.lower() for cte in with_.expressions)
        node = parent
    return names


def _apply_limit(tree: exp.Query, max_rows: int) -> None:
    cap = max_rows + 1
    limit = tree.args.get("limit")
    if limit is None:
        tree.limit(cap, copy=False)
        return
    value = limit.expression
    if not (isinstance(value, exp.Literal) and value.is_int):
        raise GuardrailBlockedError("LIMIT must be an integer literal.")
    if int(value.this) > cap:
        limit.set("expression", exp.Literal.number(cap))


def _first_line(error: Exception) -> str:
    return str(error).strip().splitlines()[0][:200]
