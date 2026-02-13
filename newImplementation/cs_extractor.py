"""Method-aware C# chunking and SQL extraction for Oracle query migration."""

from __future__ import annotations

import re

from contracts import SqlWorkItem
from vb_extractor import (
    ALLOWED_CONNECTION_STRINGS,
    SQL_EXECUTION_METHODS,
    Chunk,
    EXTRACTION_SYSTEM_PROMPT,
    build_extraction_prompt,
    parse_extraction_response,
)

_ALLOWED_CONN_UPPER = {name.upper() for name in ALLOWED_CONNECTION_STRINGS}
_EXEC_METHOD_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(re.escape(name) for name in SQL_EXECUTION_METHODS if name.lower() != "executepostgresread")
    + r")\b",
    re.I,
)
_CONNECTION_TOKEN_RE = re.compile(r"\b([A-Za-z_]\w*ConnectionString)\b", re.I)
_METHOD_START_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|virtual|override|async|sealed|partial|new)\s+)+"
    r"[A-Za-z_][\w<>,\[\]\?\s\.]*\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:\{|$)",
    re.I,
)

_CONTROL_PREFIXES = (
    "if",
    "for",
    "foreach",
    "while",
    "switch",
    "catch",
    "using",
    "lock",
    "return",
)

_DECLARATION_EXCLUSIONS = (" class ", " interface ", " namespace ", " struct ", " enum ")


def _looks_like_method_start(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped.startswith("//"):
        return False

    lowered = f" {stripped.lower()} "
    if any(lowered.strip().startswith(prefix + " ") or lowered.strip().startswith(prefix + "(") for prefix in _CONTROL_PREFIXES):
        return False

    if any(exclusion in lowered for exclusion in _DECLARATION_EXCLUSIONS):
        return False

    if "(" not in stripped or ")" not in stripped:
        return False

    return bool(_METHOD_START_RE.match(stripped))


def _extract_method_spans(lines: list[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    idx = 0
    n = len(lines)

    while idx < n:
        if not _looks_like_method_start(lines[idx]):
            idx += 1
            continue

        start = idx
        probe = idx
        depth = 0
        saw_open_brace = False

        while probe < n:
            line = lines[probe]
            open_count = line.count("{")
            close_count = line.count("}")

            if open_count > 0:
                saw_open_brace = True

            if saw_open_brace:
                depth += open_count
                depth -= close_count
                if depth <= 0:
                    spans.append((start, probe))
                    idx = probe
                    break
            probe += 1
        else:
            spans.append((start, n - 1))
            idx = n - 1

        idx += 1

    return spans


def smart_chunk_csharp(file_content: str, file_path: str, max_lines: int = 1500) -> list[Chunk]:
    """Split C# file into chunks without splitting methods."""
    lines = file_content.split("\n")
    chunks: list[Chunk] = []
    chunk_index = 1
    current_start = 1
    current_lines: list[str] = []

    spans = _extract_method_spans(lines)
    span_start_to_end = {start: end for start, end in spans}

    idx = 0
    n = len(lines)
    while idx < n:
        if idx in span_start_to_end:
            end = span_start_to_end[idx]
            method_lines = lines[idx : end + 1]
            if current_lines and (len(current_lines) + len(method_lines) > max_lines):
                chunks.append(
                    Chunk(
                        index=chunk_index,
                        file_path=file_path,
                        content="\n".join(current_lines),
                        start_line=current_start,
                        end_line=current_start + len(current_lines) - 1,
                    )
                )
                chunk_index += 1
                current_start = idx + 1
                current_lines = []

            current_lines.extend(method_lines)
            idx = end + 1
            continue

        if current_lines and len(current_lines) >= max_lines:
            chunks.append(
                Chunk(
                    index=chunk_index,
                    file_path=file_path,
                    content="\n".join(current_lines),
                    start_line=current_start,
                    end_line=current_start + len(current_lines) - 1,
                )
            )
            chunk_index += 1
            current_start = idx + 1
            current_lines = []

        current_lines.append(lines[idx])
        idx += 1

    if current_lines:
        chunks.append(
            Chunk(
                index=chunk_index,
                file_path=file_path,
                content="\n".join(current_lines),
                start_line=current_start,
                end_line=current_start + len(current_lines) - 1,
            )
        )

    return chunks


def _find_method_block(chunk_content: str, method_name: str) -> str:
    if not method_name:
        return chunk_content

    start_re = re.compile(rf"^\s*.*\b{re.escape(method_name)}\s*\([^;]*\)\s*\{{?\s*$", re.I | re.M)
    start_match = start_re.search(chunk_content)
    if not start_match:
        return chunk_content

    start_idx = start_match.start()
    open_idx = chunk_content.find("{", start_match.start())
    if open_idx == -1:
        return chunk_content[start_idx:]

    depth = 0
    for idx in range(open_idx, len(chunk_content)):
        ch = chunk_content[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return chunk_content[start_idx : idx + 1]

    return chunk_content[start_idx:]


def _infer_connection_strings(method_block: str) -> set[str]:
    return {m.group(1) for m in _CONNECTION_TOKEN_RE.finditer(method_block)}


def _should_skip_by_connection(item_connection: str, method_block: str) -> bool:
    item_connection = (item_connection or "").strip()
    if item_connection and item_connection.upper() not in _ALLOWED_CONN_UPPER:
        return True

    inferred = _infer_connection_strings(method_block)
    if not inferred:
        return False

    if any(name.upper() in _ALLOWED_CONN_UPPER for name in inferred):
        return False

    return True


def _should_skip_by_execution_method(method_block: str) -> bool:
    if re.search(r"\bexecutePostGresRead\b", method_block, re.I):
        return True
    return not bool(_EXEC_METHOD_PATTERN.search(method_block))


def extract_csharp_queries(chunks: list[Chunk], llm_call_fn) -> list[SqlWorkItem]:
    """Extract Oracle SQL queries from C# chunks and return typed SQL work items."""
    all_queries: list[SqlWorkItem] = []
    global_index = 0

    for chunk in chunks:
        prompt = build_extraction_prompt(chunk)
        response = llm_call_fn(EXTRACTION_SYSTEM_PROMPT, prompt)
        items = parse_extraction_response(response)

        for item in items:
            sql = item.get("reconstructed_sql", "").strip()
            if not sql:
                continue

            method_name = item.get("function_name") or item.get("method_name") or ""
            method_block = _find_method_block(chunk.content, method_name)

            if _should_skip_by_connection(item.get("connection_string", ""), method_block):
                continue
            if _should_skip_by_execution_method(method_block):
                continue

            sql_upper = sql.upper().strip()
            if not (sql_upper.startswith("SELECT") or sql_upper.startswith("WITH")):
                continue

            all_queries.append(
                SqlWorkItem(
                    file_path=item.get("file_path", chunk.file_path),
                    language="cs",
                    method_name=method_name,
                    line_span=str(item.get("line_span", f"{chunk.start_line}-{chunk.end_line}")),
                    oracle_sql=sql,
                    dynamic_conditions=item.get("dynamic_conditions", []),
                    connection_string=item.get("connection_string", ""),
                    index=global_index,
                )
            )
            global_index += 1

    return all_queries
