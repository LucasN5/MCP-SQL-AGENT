"""Follows personal data through a query: what must be masked, what must be refused.

Works on the validated sqlglot tree. A column is personal when it comes from a PII column of
a base table, under any name, through any number of subqueries and CTEs. Personal data can be:
- selected as is, or through MIN, MAX or ANY_VALUE: the output column is masked;
- counted (COUNT, APPROX_COUNT_DISTINCT), tested for NULL or used as a plain GROUP BY key.

Everything else is refused: filters, joins, sorting and functions would let a caller rebuild
the value without ever seeing it (`WHERE first_name = 'Ana'`, `1 / IF(email = ..., 0, 1)`).
When a query is too unusual to follow (pivots, recursive CTEs, SELECT * in a UNION) and it
touches personal data, it is refused too.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from sqlglot import exp

from src.guardrails.errors import GuardrailBlockedError
from src.guardrails.pii import PII_COLUMNS, matches_column

_NOTHING: frozenset[str] = frozenset()
# Clauses of a SELECT handled one by one; any other clause must not touch personal data.
_HANDLED = frozenset({"expressions", "from_", "joins", "laterals", "with_", "group", "order"})


@dataclass(frozen=True)
class _Output:
    """Columns a query returns. `columns` is None when a star hides their positions."""

    personal: frozenset[str] = _NOTHING
    columns: tuple[tuple[str, bool], ...] | None = None


@dataclass
class _Scope:
    ctes: dict[str, _Output]
    parent: _Scope | None = None
    sources: dict[str, frozenset[str]] = field(default_factory=dict)
    aliases: set[str] = field(default_factory=set)  # personal output names of this SELECT

    def add(self, name: str, personal: frozenset[str]) -> None:
        name = name.lower() or f"<unnamed {len(self.sources)}>"
        self.sources[name] = self.sources.get(name, _NOTHING) | personal

    def all_personal(self) -> frozenset[str]:
        return _NOTHING.union(*self.sources.values())

    def chain(self) -> Iterator[_Scope]:
        scope: _Scope | None = self
        while scope is not None:
            yield scope
            scope = scope.parent


def personal_columns(tree: exp.Query) -> list[str]:
    """Names of the output columns to mask. Names unnamed ones; raises if data could leak."""
    try:
        return sorted(_query(tree, {}, None).personal)
    except RecursionError:
        raise GuardrailBlockedError("The query is too deeply nested.") from None


def _refuse(what: str) -> GuardrailBlockedError:
    return GuardrailBlockedError(
        f"Personal data is protected ({what}). Personal columns can only be selected as is "
        "(they come back masked), counted, tested for NULL or used as a plain GROUP BY key: "
        "not in filters, joins, sorting or functions. Use the customer id instead."
    )


# Queries -------------------------------------------------------------------------------------


def _query(node: exp.Expr, ctes: dict[str, _Output], parent: _Scope | None) -> _Output:
    ctes = _with(node, ctes, parent)
    if isinstance(node, exp.Select):
        return _select(node, _Scope(ctes, parent))
    if isinstance(node, exp.SetOperation):
        output = _set_operation(node, ctes, parent)
    elif isinstance(node, exp.Subquery) and isinstance(node.this, exp.Query):
        output = _query(node.this, ctes, parent)
    else:
        _refuse_if_personal_table(node)
        return _Output()
    scope = _Scope(ctes, parent, aliases=set(output.personal))
    _check_order(node, output, scope)
    return output


def _with(node: exp.Expr, ctes: dict[str, _Output], parent: _Scope | None) -> dict[str, _Output]:
    with_ = node.args.get("with_")
    if with_ is None:
        return ctes
    ctes = dict(ctes)
    recursive = bool(with_.args.get("recursive"))
    if recursive:  # may refer to themselves and to later ones
        ctes.update({cte.alias.lower(): _Output() for cte in with_.expressions})
    for cte in with_.expressions:
        output = _rename(_query(cte.this, ctes, parent), cte)
        if recursive and output.personal:
            raise _refuse("recursive CTE")
        ctes[cte.alias.lower()] = output
    return ctes


def _set_operation(
    node: exp.SetOperation, ctes: dict[str, _Output], parent: _Scope | None
) -> _Output:
    left, right = _query(node.left, ctes, parent), _query(node.right, ctes, parent)
    if not left.personal and not right.personal:
        return left
    if left.columns is None or right.columns is None or node.args.get("by_name"):
        raise _refuse("set operation whose columns cannot be matched")
    if not isinstance(node, exp.Union):
        raise _refuse("INTERSECT or EXCEPT")
    # Mixing personal data with known values in one column would allow comparing them.
    if [p for _, p in left.columns] != [p for _, p in right.columns]:
        raise _refuse("UNION with other values")
    return left


def _select(node: exp.Select, scope: _Scope) -> _Output:
    if (from_ := node.args.get("from_")) is not None:
        _source(from_.this, scope)
    _joins(node, scope)
    for lateral in node.args.get("laterals") or []:
        _source(lateral, scope)

    output = _projections(node, scope)
    if output.personal and node.args.get("kind"):
        raise _refuse("SELECT AS STRUCT or AS VALUE")
    for clause, value in node.args.items():
        if clause not in _HANDLED:
            for expression in _expressions(value):
                _must_be_clean(expression, scope, clause.upper())
    _check_group(node, output, scope)
    _check_order(node, output, scope)
    return output


def _projections(node: exp.Select, scope: _Scope) -> _Output:
    columns: list[tuple[str, bool]] = []
    personal: set[str] = set()
    has_star = False
    for i, projection in enumerate(node.expressions):
        if projection.is_star:
            has_star = True
            personal |= _star(projection, scope)
            continue
        is_personal = _value(projection, scope)
        name = projection.alias_or_name
        if is_personal and not name:
            # The warehouse would pick a name; choose it here, so it can be masked.
            name = f"masked_{i + 1}"
            projection.replace(exp.alias_(projection.copy(), name))
        if is_personal:
            personal.add(name.lower())
            scope.aliases.add(name.lower())
        columns.append((name.lower(), is_personal))
    return _Output(frozenset(personal), None if has_star else tuple(columns))


def _star(projection: exp.Expr, scope: _Scope) -> set[str]:
    """Personal columns behind `*` or `t.*`, with what REPLACE and RENAME add."""
    star = projection
    personal = set(scope.all_personal())
    if isinstance(projection, exp.Column):
        star = projection.this
        table = projection.table.lower()
        owner = next((s for s in scope.chain() if table in s.sources), None)
        personal = set(owner.sources[table]) if owner else set()
    elif not isinstance(projection, exp.Star):  # COLUMNS(*), COUNT(*) and the like
        return {projection.alias_or_name.lower()} if _value(projection, scope) else set()
    for key in ("replace", "rename"):
        for item in _expressions(star.args.get(key)):
            if _value(item, scope):
                personal.add(item.alias.lower())
    return personal


def _check_group(node: exp.Select, output: _Output, scope: _Scope) -> None:
    group = node.args.get("group")
    if group is None:
        return
    for key in group.expressions:
        _value(key, scope)  # a plain personal column is fine, anything built on it raises
    for clause, value in group.args.items():
        if clause != "expressions":
            for expression in _expressions(value):
                _must_be_clean(expression, scope, "GROUP BY")


def _check_order(node: exp.Expr, output: _Output, scope: _Scope) -> None:
    order = node.args.get("order")
    if order is None:
        return
    for item in order.expressions:
        key = item.this if isinstance(item, exp.Ordered) else item
        if isinstance(key, exp.Literal) and key.is_int and output.personal:
            position = int(key.this) - 1
            columns = output.columns
            if columns is None or (position < len(columns) and columns[position][1]):
                raise _refuse("ORDER BY")
        if key.name.upper() == "ALL" and output.personal:
            raise _refuse("ORDER BY ALL")
        _must_be_clean(key, scope, "ORDER BY")


# Sources -------------------------------------------------------------------------------------


def _source(node: exp.Expr, scope: _Scope) -> None:
    if isinstance(node, exp.Table):
        name = node.name.lower()
        is_cte = not node.db and name in scope.ctes
        output = scope.ctes[name] if is_cte else _Output(PII_COLUMNS.get(name, _NOTHING))
        _add_source(node, node.alias_or_name, output, scope)
    elif isinstance(node, exp.Subquery) and isinstance(node.this, exp.Query):
        # The subquery node itself may carry a WITH; ORDER BY inside it is checked there.
        _add_source(node, node.alias, _query(node, scope.ctes, scope), scope)
    elif isinstance(node, exp.Subquery):  # parenthesized join
        inner = _Scope(scope.ctes, scope)
        _source(node.this, inner)
        if node.alias:
            scope.add(node.alias, inner.all_personal())
        else:
            for name, personal in inner.sources.items():
                scope.add(name, personal)
        _joins(node, scope)
    elif isinstance(node, exp.Lateral) and isinstance(node.this, exp.Subquery):
        _add_source(node, node.alias, _query(node.this, scope.ctes, scope), scope)
    else:  # UNNEST, VALUES: they may only read clean columns
        _must_be_clean(node, scope, type(node).__name__.upper())
        scope.add(node.alias_or_name, _NOTHING)


def _add_source(node: exp.Expr, alias: str, output: _Output, scope: _Scope) -> None:
    if output.personal and node.args.get("pivots"):
        raise _refuse("PIVOT or UNPIVOT")
    scope.add(alias, _rename(output, node).personal)
    _joins(node, scope)


def _rename(output: _Output, node: exp.Expr) -> _Output:
    """Apply a column list: `WITH c(a, b) AS ...`, `(SELECT ...) AS t(a, b)`."""
    names = (
        [c.name.lower() for c in node.args["alias"].args.get("columns") or []]
        if (node.args.get("alias"))
        else []
    )
    if not names or not output.personal:
        return output
    if output.columns is None or len(names) != len(output.columns):
        raise _refuse("column list over SELECT *")
    columns = tuple((name, p) for name, (_, p) in zip(names, output.columns, strict=True))
    return _Output(frozenset(name for name, p in columns if p), columns)


def _joins(node: exp.Expr, scope: _Scope) -> None:
    for join in node.args.get("joins") or []:
        _source(join.this, scope)
        personal = scope.all_personal()
        if str(join.args.get("method") or "").upper() == "NATURAL" and personal:
            raise _refuse("NATURAL JOIN")
        for column in join.args.get("using") or []:
            if matches_column(column.name, personal):
                raise _refuse(f"JOIN USING {column.name}")
        for clause, value in join.args.items():
            if clause not in ("this", "using"):
                for expression in _expressions(value):
                    _must_be_clean(expression, scope, "JOIN")


# Expressions ---------------------------------------------------------------------------------


def _must_be_clean(node: exp.Expr, scope: _Scope, where: str) -> None:
    if _value(node, scope):
        raise _refuse(where)


def _value(node: exp.Expr, scope: _Scope) -> bool:
    """Whether the expression is a personal value, unchanged. Raises if it is built on one."""
    if isinstance(node, exp.Alias | exp.Paren):
        return _value(node.this, scope)
    if isinstance(node, exp.Column):
        return _column(node, scope)
    if isinstance(node, exp.Table):
        _refuse_if_personal_table(node)
        return False
    if isinstance(node, exp.Query):
        return bool(_query(node, scope.ctes, scope).personal)
    if isinstance(node, exp.Exists):
        _value(node.this, scope)
        return False
    if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
        _value(node.this, scope)
        return False
    if isinstance(node, exp.Count | exp.ApproxDistinct):
        for argument in _counted(node):
            _value(argument, scope)
        return False
    if isinstance(node, exp.Min | exp.Max | exp.AnyValue):
        for clause, value in node.args.items():
            if clause != "this":
                for expression in _expressions(value):
                    _must_be_clean(expression, scope, node.sql_name())
        return _value(node.this, scope)
    if isinstance(node, exp.Columns) and scope.all_personal():
        raise _refuse("COLUMNS")
    for child in node.iter_expressions():
        _must_be_clean(child, scope, _label(node))
    return False


def _label(node: exp.Expr) -> str:
    return node.sql_name() if isinstance(node, exp.Func) else type(node).__name__.upper()


def _counted(node: exp.Expr) -> Iterator[exp.Expr]:
    for child in node.iter_expressions():
        if isinstance(child, exp.Distinct):
            yield from child.iter_expressions()
        elif not child.is_star:
            yield child


def _column(node: exp.Column, scope: _Scope) -> bool:
    name, table = node.name, node.table.lower()
    if isinstance(node.this, exp.Star):
        if scope.all_personal():
            raise _refuse("whole row")
        return False
    if table:
        for s in scope.chain():
            if table in s.sources:
                return matches_column(name, s.sources[table])
        # Not a table: a field of a struct column. Fall through and judge both names.
        if _unqualified(table, scope):
            raise _refuse(table)
    return _unqualified(name, scope)


def _unqualified(name: str, scope: _Scope) -> bool:
    for s in scope.chain():
        if s.sources.get(name.lower()):
            raise _refuse(f"whole row of {name}")
        if matches_column(name, s.aliases) or matches_column(name, s.all_personal()):
            return True
    return False


def _refuse_if_personal_table(node: exp.Expr) -> None:
    if any(table.name.lower() in PII_COLUMNS for table in node.find_all(exp.Table)):
        raise _refuse(type(node).__name__.upper())


def _expressions(value: object) -> Iterable[exp.Expr]:
    values = value if isinstance(value, list) else [value]
    return [v for v in values if isinstance(v, exp.Expr)]
