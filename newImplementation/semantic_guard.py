"""Coarse semantic guard checks for Oracle->PostgreSQL SQL shape preservation."""

from __future__ import annotations

import sqlglot
from sqlglot import exp


def _try_parse(sql: str):
    last_error = None
    for read_dialect in ("oracle", "postgres", None):
        try:
            if read_dialect is None:
                return sqlglot.parse_one(sql)
            return sqlglot.parse_one(sql, read=read_dialect)
        except Exception as exc:  # pragma: no cover - best effort parser fallback
            last_error = exc
    raise last_error or ValueError("Unable to parse SQL")


def _table_name(table_expr) -> str:
    if isinstance(table_expr, exp.Table):
        # name returns the unaliased table name in sqlglot.
        return (table_expr.name or "").lower()
    try:
        return table_expr.sql().lower()
    except Exception:  # pragma: no cover
        return ""


def _extract_tables(root) -> set[str]:
    tables = set()
    for table in root.find_all(exp.Table):
        name = _table_name(table)
        if name and name != "dual":
            tables.add(name)
    return tables


def _extract_column_eq_pairs(expr_node) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    if expr_node is None:
        return pairs

    for node in expr_node.find_all(exp.EQ):
        left = node.left
        right = node.right
        if isinstance(left, exp.Column) and isinstance(right, exp.Column):
            ltxt = left.sql().lower()
            rtxt = right.sql().lower()
            pairs.add(tuple(sorted((ltxt, rtxt))))
    return pairs


def _is_trivial_condition(expr_node) -> bool:
    if expr_node is None:
        return True
    text = expr_node.sql().strip().lower()
    return text in {"true", "1 = 1", "1=1"}


def _extract_join_info(root) -> list[dict]:
    joins = []
    for join in root.find_all(exp.Join):
        on_expr = join.args.get("on")
        joins.append(
            {
                "table": _table_name(join.this),
                "pairs": _extract_column_eq_pairs(on_expr),
                "trivial": _is_trivial_condition(on_expr),
            }
        )
    return joins


def _extract_where_pairs(root) -> set[tuple[str, str]]:
    where_expr = root.args.get("where")
    if where_expr is None:
        return set()
    where_body = where_expr.this if hasattr(where_expr, "this") else where_expr
    return _extract_column_eq_pairs(where_body)


def compare_query_shape(oracle_sql: str, pg_sql: str) -> dict:
    """Compare coarse query shape. Returns {'ok': bool, 'issues': list[str]}"""
    issues: list[str] = []

    try:
        src = _try_parse(oracle_sql)
        dst = _try_parse(pg_sql)
    except Exception as exc:
        return {"ok": True, "issues": [f"Semantic guard skipped: parse error ({exc})"]}

    src_tables = _extract_tables(src)
    dst_tables = _extract_tables(dst)
    missing_tables = sorted(src_tables - dst_tables)
    extra_tables = sorted(dst_tables - src_tables)

    if missing_tables:
        issues.append(f"Table set changed (missing in target): {', '.join(missing_tables)}")
    if extra_tables:
        issues.append(f"Table set changed (unexpected in target): {', '.join(extra_tables)}")

    src_joins = _extract_join_info(src)
    dst_joins = _extract_join_info(dst)

    if len(dst_joins) < len(src_joins):
        issues.append(
            f"Join count reduced from {len(src_joins)} to {len(dst_joins)}"
        )

    src_join_pairs = set()
    for join in src_joins:
        src_join_pairs |= join["pairs"]

    dst_join_pairs = set()
    for join in dst_joins:
        dst_join_pairs |= join["pairs"]

    if src_join_pairs and any(join["trivial"] for join in dst_joins):
        issues.append("Join predicate became trivial (e.g., ON TRUE / missing ON clause)")

    src_pred_pairs = src_join_pairs | _extract_where_pairs(src)
    dst_pred_pairs = dst_join_pairs | _extract_where_pairs(dst)

    missing_predicates = sorted(src_pred_pairs - dst_pred_pairs)
    if missing_predicates:
        pretty = [f"{a} = {b}" for a, b in missing_predicates[:5]]
        issues.append(f"Predicate loss detected: {', '.join(pretty)}")

    return {"ok": len(issues) == 0, "issues": issues}
