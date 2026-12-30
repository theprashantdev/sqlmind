from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

ALLOWED_SQLITE_FUNCTIONS: frozenset[str] = frozenset(
    {
        "abs",
        "avg",
        "cast",
        "coalesce",
        "count",
        "date",
        "datetime",
        "dense_rank",
        "first_value",
        "glob",
        "group_concat",
        "ifnull",
        "iif",
        "instr",
        "julianday",
        "lag",
        "last_value",
        "lead",
        "length",
        "like",
        "lower",
        "ltrim",
        "max",
        "min",
        "ntile",
        "nullif",
        "printf",
        "rank",
        "replace",
        "round",
        "row_number",
        "rtrim",
        "strftime",
        "substr",
        "substring",
        "sum",
        "time",
        "total",
        "trim",
        "typeof",
        "unixepoch",
        "upper",
    }
)

_ALLOWED_ROOT_TYPES: tuple[type[exp.Expr], ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
)

# Positive AST node allowlist for read-only analytical SQLite queries.
_ALLOWED_NODE_TYPES: tuple[type[exp.Expr], ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
    exp.With,
    exp.CTE,
    exp.From,
    exp.Table,
    exp.TableAlias,
    exp.Alias,
    exp.Identifier,
    exp.Column,
    exp.Star,
    exp.Dot,
    exp.Where,
    exp.Join,
    exp.Group,
    exp.Having,
    exp.Order,
    exp.Ordered,
    exp.Limit,
    exp.Offset,
    exp.Subquery,
    exp.Paren,
    exp.Distinct,
    exp.Case,
    exp.If,
    exp.Cast,
    exp.DataType,
    exp.DataTypeParam,
    exp.ColumnDef,
    exp.Literal,
    exp.Boolean,
    exp.Null,
    exp.EQ,
    exp.NEQ,
    exp.LT,
    exp.LTE,
    exp.GT,
    exp.GTE,
    exp.And,
    exp.Or,
    exp.Not,
    exp.In,
    exp.Is,
    exp.Between,
    exp.Like,
    exp.ILike,
    exp.SimilarTo,
    exp.Glob,
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.IntDiv,
    exp.Mod,
    exp.Neg,
    exp.BitwiseAnd,
    exp.BitwiseOr,
    exp.BitwiseXor,
    exp.DPipe,
    exp.Exists,
    exp.Filter,
    exp.Window,
    exp.Partition,
    exp.Tuple,
    exp.Connector,
    exp.Condition,
    exp.Predicate,
    exp.Binary,
    exp.Unary,
    exp.Func,
    exp.Anonymous,
    exp.AnonymousAggFunc,
    exp.Var,
)

# Extra explicit block for non-read-only or risky AST constructs even if a subclass overlaps.
_DISALLOWED_NODE_TYPES: tuple[type[exp.Expr], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Merge,
    exp.TruncateTable,
    exp.Command,
    exp.Pragma,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Set,
    exp.Use,
    exp.Attach,
    exp.Detach,
    exp.LoadData,
    exp.Copy,
    exp.Into,
    exp.Lock,
)


@dataclass(frozen=True)
class SQLValidationResult:
    is_safe: bool
    reason: str
    normalized_sql: str = ""
    referenced_tables: tuple[str, ...] = ()
    referenced_columns: tuple[str, ...] = ()
    has_cte: bool = False
    has_subquery: bool = False
    dialect: str = "sqlite"


def _contains_sql_comment(sql: str) -> bool:
    """Reject actual SQL comments outside quoted literals/identifiers to avoid parser differentials."""
    i = 0
    n = len(sql)
    in_single = False
    in_double = False
    in_backtick = False
    in_bracket = False

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if in_backtick:
            if ch == "`":
                in_backtick = False
            i += 1
            continue
        if in_bracket:
            if ch == "]":
                in_bracket = False
            i += 1
            continue

        if ch == "-" and nxt == "-":
            return True
        if ch == "/" and nxt == "*":
            return True
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "`":
            in_backtick = True
        elif ch == "[":
            in_bracket = True
        i += 1

    return False


def _function_name(node: exp.Expr) -> str:
    if isinstance(node, exp.Anonymous):
        return node.name.lower()
    if hasattr(node, "sql_name") and callable(node.sql_name):
        name = node.sql_name()
        if isinstance(name, str) and name:
            return name.lower()
    return node.key.lower()


def validate_sql(
    sql: str,
    *,
    dialect: str = "sqlite",
    allowed_tables: frozenset[str] | None = None,
    max_query_length: int = 4_000,
) -> SQLValidationResult:
    """Positive AST-based SQL validation enforcing exactly one read-only SELECT query."""
    if dialect.lower() != "sqlite":
        return SQLValidationResult(
            is_safe=False,
            reason=f"Unsupported SQL dialect: {dialect}",
            dialect=dialect,
        )

    if not isinstance(sql, str):
        return SQLValidationResult(is_safe=False, reason="SQL must be a string", dialect=dialect)

    if "\x00" in sql:
        return SQLValidationResult(
            is_safe=False, reason="SQL contains disallowed null bytes", dialect=dialect
        )

    stripped = sql.strip()
    if not stripped:
        return SQLValidationResult(is_safe=False, reason="Empty SQL query", dialect=dialect)

    if len(stripped) > max_query_length:
        return SQLValidationResult(
            is_safe=False,
            reason=f"SQL exceeds maximum allowed length ({max_query_length} characters)",
            dialect=dialect,
        )

    if _contains_sql_comment(stripped):
        return SQLValidationResult(
            is_safe=False,
            reason="SQL comments are not permitted",
            dialect=dialect,
        )

    # Strip a single trailing semicolon so exact single-statement queries pass cleanly.
    candidate = stripped
    if candidate.endswith(";"):
        candidate = candidate[:-1].rstrip()
        if not candidate:
            return SQLValidationResult(is_safe=False, reason="Empty SQL query", dialect=dialect)

    try:
        parsed = sqlglot.parse(candidate, read="sqlite", error_level=sqlglot.ErrorLevel.RAISE)
    except sqlglot.errors.ParseError as exc:
        return SQLValidationResult(
            is_safe=False,
            reason=f"SQL syntax error: {str(exc)[:160]}",
            dialect=dialect,
        )

    statements = [stmt for stmt in parsed if stmt is not None]
    if len(statements) != 1:
        return SQLValidationResult(
            is_safe=False,
            reason=f"Exactly one SQL statement is required (found {len(statements)})",
            dialect=dialect,
        )

    root = statements[0]
    if not isinstance(root, _ALLOWED_ROOT_TYPES):
        return SQLValidationResult(
            is_safe=False,
            reason=f"Only read-only SELECT statements are permitted (got {type(root).__name__})",
            dialect=dialect,
        )

    # Check CTEs: non-recursive CTEs are permitted; recursive CTEs are blocked.
    cte_names: set[str] = set()
    has_cte = False
    for with_node in root.find_all(exp.With):
        has_cte = True
        if with_node.args.get("recursive"):
            return SQLValidationResult(
                is_safe=False,
                reason="Recursive CTEs are not permitted",
                dialect=dialect,
            )
        for cte in with_node.expressions:
            if isinstance(cte, exp.CTE) and cte.alias:
                cte_names.add(cte.alias.lower())

    has_subquery = any(True for _ in root.find_all(exp.Subquery))

    # Walk every AST node and verify positive allowlist + safe functions + disallowed constructs.
    for node in root.walk():
        if isinstance(node, _DISALLOWED_NODE_TYPES):
            return SQLValidationResult(
                is_safe=False,
                reason=f"Disallowed SQL construct: {type(node).__name__}",
                dialect=dialect,
            )
        if not isinstance(node, _ALLOWED_NODE_TYPES):
            return SQLValidationResult(
                is_safe=False,
                reason=f"Unsupported SQL syntax node: {type(node).__name__}",
                dialect=dialect,
            )
        if isinstance(node, exp.Into):
            return SQLValidationResult(
                is_safe=False, reason="SELECT INTO is not permitted", dialect=dialect
            )
        if isinstance(node, (exp.Anonymous, exp.AnonymousAggFunc)):
            fn_name = _function_name(node)
            if fn_name not in ALLOWED_SQLITE_FUNCTIONS:
                return SQLValidationResult(
                    is_safe=False,
                    reason=f"Disallowed or unsupported SQL function: {fn_name}",
                    dialect=dialect,
                )
        elif isinstance(node, exp.Func) and not isinstance(
            node,
            (
                exp.Cast,
                exp.If,
                exp.Case,
                exp.Binary,
                exp.Unary,
                exp.Connector,
                exp.Exists,
                exp.In,
                exp.Is,
                exp.Between,
                exp.Like,
                exp.ILike,
                exp.Glob,
                exp.SimilarTo,
            ),
        ):
            fn_name = _function_name(node)
            if fn_name not in ALLOWED_SQLITE_FUNCTIONS:
                return SQLValidationResult(
                    is_safe=False,
                    reason=f"Disallowed or unsupported SQL function: {fn_name}",
                    dialect=dialect,
                )

    allowed_lower = {t.lower() for t in allowed_tables} if allowed_tables is not None else None
    referenced_tables: set[str] = set()
    for table in root.find_all(exp.Table):
        if table.catalog or table.db:
            return SQLValidationResult(
                is_safe=False,
                reason="Database or schema qualifiers are not permitted",
                dialect=dialect,
            )
        table_name = table.name
        if not table_name:
            continue
        lower_name = table_name.lower()
        if lower_name.startswith("sqlite_"):
            return SQLValidationResult(
                is_safe=False,
                reason=f"Access to internal SQLite table '{table_name}' is not permitted",
                dialect=dialect,
            )
        if lower_name in cte_names:
            continue
        if allowed_lower is not None and lower_name not in allowed_lower:
            return SQLValidationResult(
                is_safe=False,
                reason=f"Table '{table_name}' is not in the authorized schema",
                dialect=dialect,
            )
        referenced_tables.add(table_name)

    referenced_columns: set[str] = set()
    for col in root.find_all(exp.Column):
        col_name = col.name
        if not col_name:
            continue
        if col.table:
            referenced_columns.add(f"{col.table}.{col_name}")
        else:
            referenced_columns.add(col_name)

    normalized_sql = root.sql(dialect="sqlite")
    return SQLValidationResult(
        is_safe=True,
        reason="ok",
        normalized_sql=normalized_sql,
        referenced_tables=tuple(sorted(referenced_tables)),
        referenced_columns=tuple(sorted(referenced_columns)),
        has_cte=has_cte,
        has_subquery=has_subquery,
        dialect="sqlite",
    )
