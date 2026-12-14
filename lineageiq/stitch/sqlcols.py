"""Column lineage from SELECT / INSERT SQL, using sqlglot."""

from __future__ import annotations

import sqlglot
from sqlglot import exp


def parse_select_lineage(sql: str, dialect: str = "databricks") -> list[tuple[str, str, str]]:
    """Return (target_column, source_table, source_column) for each output column.

    Handles aliases, joins, expressions and aggregates. CTEs and subqueries are followed one
    level (their output columns are treated as the source); anything deeper is left to review.
    """
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError:
        return []
    if isinstance(tree, exp.Insert):
        tree = tree.expression
    if isinstance(tree, exp.Create):
        tree = tree.expression
    select = tree.find(exp.Select) if tree is not None else None
    if select is None:
        return []

    aliases: dict[str, str] = {}
    tables = list(select.find_all(exp.Table))
    for t in tables:
        full = ".".join(p for p in (t.catalog, t.db, t.name) if p)
        aliases[(t.alias or t.name).lower()] = full
    only = next(iter(aliases.values())) if len(aliases) == 1 else None

    out: list[tuple[str, str, str]] = []
    for proj in select.expressions:
        target = proj.alias_or_name
        if not target:
            continue
        for col in proj.find_all(exp.Column):
            src = aliases.get(col.table.lower()) if col.table else only
            if src:
                out.append((target.lower(), src, col.name.lower()))
    return out
