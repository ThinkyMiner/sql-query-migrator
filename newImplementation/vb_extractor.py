"""
vb_extractor.py — V4: VB.NET/C# SQL Extraction

Replaces n8n's Agent 1 ("Fetch Ora Queries").
Same capability: Extracts Oracle SQL from VB.NET StringBuilder/concatenation patterns,
documents dynamic conditions (If/ElseIf/Else branches), returns structured JSON.

Two-phase approach:
  Phase 1: DETERMINISTIC chunking — split file respecting Function/Sub boundaries
  Phase 2: LLM extraction — reconstruct SQL from each chunk (no deterministic shortcut for this)
"""

import re
import json
from dataclasses import dataclass, field

# Connection strings that indicate Oracle queries to extract
ALLOWED_CONNECTION_STRINGS = {
    "DBConnectionString",
    "DBRPTConnectionString",
    "STAGEDBConnectionString",
    "STAGERPTConnectionString",
}

# Connection strings that indicate SKIP
# (Any connection string not in ALLOWED and not absent = skip)

# Execution methods that indicate SQL execution
SQL_EXECUTION_METHODS = [
    "ExecuteDataset", "ExecuteReader", "ExecuteScalar",
    "DMoperation", "DMoperationnew",
    "OracleCommand", "DbCommand",
    "executePostGresRead",  # already converted — skip
]
_ALLOWED_CONN_UPPER = {name.upper() for name in ALLOWED_CONNECTION_STRINGS}
_FUNCTION_START_RE_TEMPLATE = (
    r"^\s*(Public|Private|Protected|Friend)?\s*"
    r"(Shared\s+)?(Overrides\s+)?(Overridable\s+)?"
    r"(Function|Sub)\s+{function_name}\b"
)
_FUNCTION_END_RE = re.compile(r"^\s*End\s+(Function|Sub)\b", re.I | re.M)
_EXEC_METHOD_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(re.escape(name) for name in SQL_EXECUTION_METHODS if name.lower() != "executepostgresread")
    + r")\b",
    re.I,
)
_CONNECTION_TOKEN_RE = re.compile(r"\b([A-Za-z_]\w*ConnectionString)\b", re.I)


@dataclass
class ExtractedQuery:
    file_path: str
    function_name: str
    line_span: str
    reconstructed_sql: str
    dynamic_conditions: list[dict] = field(default_factory=list)
    connection_string: str = ""
    index: int = 0


@dataclass
class Chunk:
    index: int
    file_path: str
    content: str
    start_line: int
    end_line: int


def smart_chunk_vbnet(file_content: str, file_path: str, max_lines: int = 1500) -> list[Chunk]:
    """
    Split VB.NET file into chunks respecting Function/Sub boundaries.

    Matches n8n's Smart Chunking node exactly:
    - Never splits a Function/Sub across chunks
    - Targets ~1500 lines per chunk
    - Preserves complete functions
    """
    lines = file_content.split('\n')
    chunks = []
    current_chunk_lines = []
    current_start = 1
    function_buffer = []
    inside_function = False
    chunk_index = 1

    func_start_re = re.compile(
        r'^\s*(Public|Private|Protected|Friend)?\s*'
        r'(Shared\s+)?(Overrides\s+)?(Overridable\s+)?'
        r'(Function|Sub)\s+',
        re.I
    )
    func_end_re = re.compile(r'^\s*End\s+(Function|Sub)', re.I)

    for i, line in enumerate(lines):
        if func_start_re.match(line):
            inside_function = True
            function_buffer = []

        if inside_function:
            function_buffer.append(line)
            if func_end_re.match(line):
                inside_function = False
                # If adding this function would exceed limit, flush current chunk first
                if len(current_chunk_lines) + len(function_buffer) > max_lines and current_chunk_lines:
                    chunks.append(Chunk(
                        index=chunk_index,
                        file_path=file_path,
                        content='\n'.join(current_chunk_lines),
                        start_line=current_start,
                        end_line=current_start + len(current_chunk_lines) - 1,
                    ))
                    chunk_index += 1
                    current_start = i - len(function_buffer) + 2
                    current_chunk_lines = []
                current_chunk_lines.extend(function_buffer)
                function_buffer = []
        else:
            if len(current_chunk_lines) >= max_lines:
                chunks.append(Chunk(
                    index=chunk_index,
                    file_path=file_path,
                    content='\n'.join(current_chunk_lines),
                    start_line=current_start,
                    end_line=current_start + len(current_chunk_lines) - 1,
                ))
                chunk_index += 1
                current_start = i + 1
                current_chunk_lines = []
            current_chunk_lines.append(line)

    # Flush remaining
    if current_chunk_lines:
        chunks.append(Chunk(
            index=chunk_index,
            file_path=file_path,
            content='\n'.join(current_chunk_lines),
            start_line=current_start,
            end_line=current_start + len(current_chunk_lines) - 1,
        ))

    return chunks


# ═══════════════════════════════════════════════════
# LLM EXTRACTION PROMPT
# ═══════════════════════════════════════════════════

EXTRACTION_SYSTEM_PROMPT = """You are an expert at analyzing VB.NET and C# codebases to extract Oracle SQL queries.

Your task: Given a chunk of source code, find every function/method that builds an Oracle SELECT query 
and reconstruct the complete SQL as it would exist at runtime.

DETECTION RULES:
- String concatenation ("SELECT " & col)
- StringBuilder.Append / AppendLine
- String.Format(...)
- VB/C# string interpolation
- OracleCommand.CommandText = ...
- Dim sql As String = ...
- SQL executed via: ExecuteDataset, ExecuteReader, ExecuteScalar, DMoperation, DMoperationnew

EXTRACT ONLY:
- SELECT queries (including WITH...SELECT, PL/SQL with only SELECT)
- Oracle optimizer hints (/*+ ... */)
- Dynamic WHERE/ORDER BY/GROUP BY conditions

SKIP: INSERT, UPDATE, DELETE, MERGE, DDL. If SELECT is mixed with INSERT/UPDATE, skip it.

CONNECTION STRINGS:
- Extract if function uses: DBConnectionString, DBRPTConnectionString, STAGEDBConnectionString, STAGERPTConnectionString
- Extract if NO connection string specified
- SKIP if function uses any OTHER connection string

SQL RECONSTRUCTION:
- Preserve exact table/column names
- Combine StringBuilder parts in execution order
- Return the default/base query in reconstructed_sql
- Put branch-specific SQL additions in dynamic_conditions
- Do NOT invent missing SQL

DYNAMIC CONDITIONS:
For each If/ElseIf/Else/Select Case branch that modifies the SQL:
{"condition": "If IsAdmin = True", "added_sql": "AND USER_ROLE = 'ADMIN'"}
{"condition": "Else", "added_sql": null}

OUTPUT (raw JSON only, no markdown, no explanation):
{"output": [
  {
    "file_path": "<file>",
    "function_name": "<name>",
    "line_span": "start-end",
    "reconstructed_sql": "<complete Oracle SQL>",
    "dynamic_conditions": [...],
    "connection_string": "<which one or empty>"
  }
]}"""


def build_extraction_prompt(chunk: Chunk) -> str:
    return f"""Analyze this VB.NET code chunk and extract all Oracle SELECT queries.

File: {chunk.file_path}
Lines: {chunk.start_line}-{chunk.end_line}

CODE:
{chunk.content}

Return ONLY the JSON object. No markdown, no explanation."""


def parse_extraction_response(response_text: str) -> list[dict]:
    """Parse LLM response, handling markdown fences and malformed JSON."""
    text = response_text.strip()
    text = re.sub(r'^```(?:json)?\s*\n?', '', text)
    text = re.sub(r'\n?```\s*$', '', text)
    text = text.strip()

    try:
        data = json.loads(text)
        if isinstance(data, dict) and 'output' in data:
            return data['output']
        if isinstance(data, list):
            return data
        return [data]
    except json.JSONDecodeError:
        # Try to find JSON object in the text
        match = re.search(r'\{[\s\S]*\}', text)
        if match:
            try:
                data = json.loads(match.group())
                if 'output' in data:
                    return data['output']
                return [data]
            except json.JSONDecodeError:
                pass
    return []


def _find_function_block(chunk_content: str, function_name: str) -> str:
    """Return only the named function block when possible; else full chunk."""
    if not function_name:
        return chunk_content

    start_re = re.compile(
        _FUNCTION_START_RE_TEMPLATE.format(function_name=re.escape(function_name)),
        re.I | re.M,
    )
    start_match = start_re.search(chunk_content)
    if not start_match:
        return chunk_content

    end_match = _FUNCTION_END_RE.search(chunk_content, start_match.end())
    if not end_match:
        return chunk_content[start_match.start():]
    return chunk_content[start_match.start():end_match.end()]


def _infer_connection_strings(function_block: str) -> set[str]:
    return {m.group(1) for m in _CONNECTION_TOKEN_RE.finditer(function_block)}


def _should_skip_by_connection(item_connection: str, function_block: str) -> bool:
    item_connection = (item_connection or "").strip()
    if item_connection and item_connection.upper() not in _ALLOWED_CONN_UPPER:
        return True

    inferred = _infer_connection_strings(function_block)
    if not inferred:
        return False  # no explicit connection string in function: allowed by workflow rules

    if any(name.upper() in _ALLOWED_CONN_UPPER for name in inferred):
        return False

    # Function has explicit connection strings but none are allowed.
    return True


def _should_skip_by_execution_method(function_block: str) -> bool:
    # Already-migrated calls should not be re-extracted.
    if re.search(r"\bexecutePostGresRead\b", function_block, re.I):
        return True
    return not bool(_EXEC_METHOD_PATTERN.search(function_block))


def extract_queries_from_chunks(
    chunks: list[Chunk],
    llm_call_fn,  # callable(system_prompt, user_prompt) -> str
) -> list[ExtractedQuery]:
    """
    Extract Oracle SQL queries from VB.NET chunks using LLM.

    Args:
        chunks: File chunks from smart_chunk_vbnet()
        llm_call_fn: Function that calls the LLM and returns response text
    """
    all_queries = []
    global_index = 0

    for chunk in chunks:
        prompt = build_extraction_prompt(chunk)
        response = llm_call_fn(EXTRACTION_SYSTEM_PROMPT, prompt)
        items = parse_extraction_response(response)

        for item in items:
            sql = item.get('reconstructed_sql', '').strip()
            if not sql:
                continue

            function_name = item.get('function_name', '')
            function_block = _find_function_block(chunk.content, function_name)

            # Enforce extraction scope from workflow rules instead of relying only on prompt-following.
            if _should_skip_by_connection(item.get('connection_string', ''), function_block):
                continue
            if _should_skip_by_execution_method(function_block):
                continue

            # Filter: skip non-SELECT
            sql_upper = sql.upper().strip()
            if not (sql_upper.startswith('SELECT') or sql_upper.startswith('WITH')):
                continue

            query = ExtractedQuery(
                file_path=item.get('file_path', chunk.file_path),
                function_name=function_name,
                line_span=str(item.get('line_span', f"{chunk.start_line}-{chunk.end_line}")),
                reconstructed_sql=sql,
                dynamic_conditions=item.get('dynamic_conditions', []),
                connection_string=item.get('connection_string', ''),
                index=global_index,
            )
            all_queries.append(query)
            global_index += 1

    return all_queries
