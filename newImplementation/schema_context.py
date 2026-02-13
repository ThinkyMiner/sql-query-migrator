"""Helpers for extracting compact table/relationship context from DDL."""

from __future__ import annotations

import re


def _normalize_identifier(token: str) -> str:
    token = (token or "").strip()
    token = token.rstrip(",")
    if "." in token:
        token = token.split(".")[-1]
    if token.startswith('"') and token.endswith('"') and len(token) >= 2:
        token = token[1:-1]
    if token.startswith("[") and token.endswith("]") and len(token) >= 2:
        token = token[1:-1]
    return token.strip().lower()


def _split_items(definition_block: str) -> list[str]:
    items = []
    current = []
    depth = 0
    for ch in definition_block:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)

        if ch == "," and depth == 0:
            item = "".join(current).strip()
            if item:
                items.append(item)
            current = []
            continue

        current.append(ch)

    tail = "".join(current).strip()
    if tail:
        items.append(tail)
    return items


def _extract_table_blocks(ddl_text: str) -> list[tuple[str, str]]:
    pattern = re.compile(
        r"CREATE\s+TABLE\s+([\w\"\[\]\.]+)\s*\((.*?)\)\s*;",
        re.I | re.S,
    )
    return [(_normalize_identifier(m.group(1)), m.group(2)) for m in pattern.finditer(ddl_text or "")]


def _is_constraint_item(item: str) -> bool:
    return bool(re.match(r"^\s*(CONSTRAINT|PRIMARY\s+KEY|FOREIGN\s+KEY|UNIQUE|CHECK)\b", item, re.I))


def _extract_inline_reference(table: str, column: str, item: str) -> dict | None:
    m = re.search(r"\bREFERENCES\s+([\w\"\[\]\.]+)\s*\(([^\)]+)\)", item, re.I)
    if not m:
        return None
    return {
        "from_table": table,
        "from_col": _normalize_identifier(column),
        "to_table": _normalize_identifier(m.group(1)),
        "to_col": _normalize_identifier(m.group(2)),
    }


def _extract_table_constraint_reference(table: str, item: str) -> list[dict]:
    fk_match = re.search(
        r"FOREIGN\s+KEY\s*\(([^\)]+)\)\s*REFERENCES\s+([\w\"\[\]\.]+)\s*\(([^\)]+)\)",
        item,
        re.I,
    )
    if not fk_match:
        return []

    from_cols = [_normalize_identifier(part) for part in fk_match.group(1).split(",")]
    to_cols = [_normalize_identifier(part) for part in fk_match.group(3).split(",")]
    to_table = _normalize_identifier(fk_match.group(2))

    edges = []
    for idx, from_col in enumerate(from_cols):
        to_col = to_cols[idx] if idx < len(to_cols) else (to_cols[-1] if to_cols else "")
        if from_col and to_col:
            edges.append(
                {
                    "from_table": table,
                    "from_col": from_col,
                    "to_table": to_table,
                    "to_col": to_col,
                }
            )
    return edges


def build_schema_context(ddl_text: str) -> dict:
    """Build compact schema context from DDL for safer LLM SQL refinement."""
    tables = []
    columns: dict[str, list[str]] = {}
    fk_edges: list[dict] = []

    for table_name, block in _extract_table_blocks(ddl_text):
        if not table_name:
            continue

        tables.append(table_name)
        columns.setdefault(table_name, [])

        for item in _split_items(block):
            if _is_constraint_item(item):
                fk_edges.extend(_extract_table_constraint_reference(table_name, item))
                continue

            parts = item.strip().split()
            if not parts:
                continue
            column_name = _normalize_identifier(parts[0])
            if not column_name:
                continue
            columns[table_name].append(column_name)

            inline_edge = _extract_inline_reference(table_name, column_name, item)
            if inline_edge:
                fk_edges.append(inline_edge)

    # Deduplicate while preserving stable output.
    dedup_edges = []
    seen = set()
    for edge in fk_edges:
        key = (
            edge.get("from_table"),
            edge.get("from_col"),
            edge.get("to_table"),
            edge.get("to_col"),
        )
        if key in seen:
            continue
        seen.add(key)
        dedup_edges.append(edge)

    for table_name, cols in list(columns.items()):
        unique_cols = []
        seen_cols = set()
        for col in cols:
            if col and col not in seen_cols:
                unique_cols.append(col)
                seen_cols.add(col)
        columns[table_name] = unique_cols

    return {
        "tables": sorted(set(tables)),
        "columns": columns,
        "fk_edges": dedup_edges,
    }
