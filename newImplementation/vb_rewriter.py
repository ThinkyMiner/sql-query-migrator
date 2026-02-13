"""
vb_rewriter.py — V4: VB.NET Data-Access Layer Rewriter

Replaces n8n's Agent 3 ("Code Changes Ora to PG").
Same capability: Takes original VB.NET code + translated SQL, outputs
production-ready VB.NET with PostgreSQL data-access patterns.

What it does:
  1. Replaces Oracle SQL strings with PostgreSQL equivalents
  2. Replaces OracleCommand/OracleParameter with IndiamartPgsqlDba/IndiamartParameter
  3. Replaces execution calls with executePostGresRead()
  4. Handles DataTable → return type conversion
  5. Preserves ALL non-SQL code exactly

This is 100% LLM-based — VB.NET code transformation requires understanding
code semantics that no regex/AST tool can handle safely.
But we validate the output with pattern checks.
"""

import re
import json

# The complete VB.NET rewriting specification
# This is equivalent to n8n's Agent 3 system prompt but more structured

REWRITER_SYSTEM_PROMPT = """You are an expert VB.NET code transformer specializing in Oracle→PostgreSQL migration.

TASK: Replace Oracle SQL and data-access patterns with PostgreSQL equivalents in the given VB.NET code.

CRITICAL INTEGRITY RULES:
- Output the COMPLETE file content — every single line
- Only modify functions listed in converted_output
- If unsure about any part, copy the original line unchanged
- NEVER drop, summarize, or skip any code
- NEVER add comments like "same as before" or "keep existing"
- Output must be clean, production-ready code

SQL REPLACEMENT RULES:
1. For each entry in converted_output, find the function by name
2. Replace the Oracle SQL with the postgres_query
3. Preserve original indentation, line breaks, spacing
4. Keep query building pattern (StringBuilder.Append across multiple lines is fine)
5. Keep conditional branches (If/ElseIf/Else) — only change the SQL text inside them

DATA-ACCESS REFACTORING (within modified functions only):

1. QUERY VARIABLE: Build complete SQL into strQuery (StringBuilder or concatenated string)

2. PARAMETERS: Convert to IndiamartParameter array:
   ```vb
   Dim pgParam(N) As IndiamartParameter    ' N = count of params, array is 0-based
   pgParam(0) = New IndiamartParameter("PARAM_NAME", IndiamartDBTypes.IndiamartInt32)
   pgParam(0).Value = variableName
   pgParam(1) = New IndiamartParameter("PARAM2", IndiamartDBTypes.IndiamartString)
   pgParam(1).Value = otherVariable
   ```
   
   Type mapping:
   - Integer/Int32 → IndiamartDBTypes.IndiamartInt32
   - String/Varchar → IndiamartDBTypes.IndiamartString
   - Date/DateTime → IndiamartDBTypes.IndiamartDate
   - Decimal/Number → IndiamartDBTypes.IndiamartDecimal
   - Boolean → IndiamartDBTypes.IndiamartBoolean
   
   IMPORTANT: pgParam() declaration size starts at count of params (1-indexed size), 
   but array indices are 0-based.

3. EXECUTION: Replace ALL execution calls with:
   ```vb
   Dim pgCmd As New IndiamartPgsqlDba
   Dim dt As DataTable = pgCmd.executePostGresRead(strQuery.ToString(), pgParam, "MainPGRConnectionString")
   ```
   
   MANDATORY: Always use executePostGresRead — NEVER executePostGresScalar or executepostgres.
   Even for scalar queries, use executePostGresRead and extract the value from dt.Rows(0)(0).

4. RETURN TYPE CONVERSION (mandatory for every modified function):
   Detect the function's return type from its signature, then:
   
   - Returns DataTable → return dt directly
   - Returns DataSet → 
     ```vb
     Dim ds As New DataSet()
     ds.Tables.Add(dt)
     Return ds
     ```
   - Returns ArrayList/List(Of T) → iterate dt.Rows and map fields
   - Returns custom object → map dt.Rows(0) fields to object properties
   - Returns scalar (String/Integer/Boolean) →
     ```vb
     If dt IsNot Nothing AndAlso dt.Rows.Count > 0 Then
         Return Convert.ToString(dt.Rows(0)(0))  ' or Convert.ToInt32, etc.
     End If
     Return ""  ' or 0, Nothing, etc. based on type
     ```
   
   ALWAYS include null/empty checks:
   - dt IsNot Nothing
   - dt.Rows.Count > 0
   - IsDBNull check for individual fields

5. CONNECTION STRING MAPPING:
   - DBConnectionString → "MainPGRConnectionString"
   - DBRPTConnectionString → "MainPGRConnectionString"  
   - STAGEDBConnectionString → "MainPGRConnectionString"
   - STAGERPTConnectionString → "MainPGRConnectionString"

OUTPUT FORMAT:
- Return ONLY the complete file content as plain text
- No JSON, no markdown, no code fences, no explanations
- Every line of the original file must be present (modified where applicable)"""


def build_rewriter_prompt(
    original_code: str,
    converted_queries: list[dict],
    file_path: str = "",
) -> str:
    """Build the LLM prompt for VB.NET rewriting."""
    converted_json = json.dumps(converted_queries, indent=2)

    return f"""Rewrite this VB.NET file, replacing Oracle SQL with PostgreSQL and refactoring the data-access layer.

FILE: {file_path}

CONVERTED QUERIES (JSON — replace Oracle SQL with postgres_query for each function):
{converted_json}

ORIGINAL FILE CONTENT (output ALL of this, only modifying the listed functions):
{original_code}

Return ONLY the complete rewritten file content. No markdown, no explanation."""


def validate_rewrite_output(
    original_code: str,
    rewritten_code: str,
    function_names: list[str],
) -> list[str]:
    """
    Validate the LLM's VB.NET rewrite output.
    Returns list of issues found.
    """
    issues = []

    if not rewritten_code or len(rewritten_code.strip()) < 50:
        issues.append("Output is empty or too short — LLM may have failed.")
        return issues

    # Check output isn't drastically shorter (LLM dropped code)
    orig_lines = original_code.count('\n')
    new_lines = rewritten_code.count('\n')
    if new_lines < orig_lines * 0.7:
        issues.append(
            f"Output has {new_lines} lines vs original {orig_lines} — "
            f"LLM may have dropped code ({100 - int(new_lines/orig_lines*100)}% shorter)."
        )

    # Check all functions exist
    for fname in function_names:
        # VB.NET function pattern
        pattern = rf'\b(Function|Sub)\s+{re.escape(fname)}\b'
        if not re.search(pattern, rewritten_code, re.I):
            issues.append(f"Function '{fname}' not found in output — may have been dropped.")

    # Check for forbidden Oracle patterns in modified functions
    oracle_patterns = {
        'OracleCommand': r'\bOracleCommand\b',
        'OracleParameter': r'\bOracleParameter\b',
        'OracleDbType': r'\bOracleDbType\b',
        'executePostGresScalar': r'\bexecutePostGresScalar\b',
    }
    for name, pattern in oracle_patterns.items():
        if re.search(pattern, rewritten_code, re.I):
            issues.append(f"Oracle pattern '{name}' still present in output.")

    # Check for required PG patterns (at least one should exist if we modified functions)
    if function_names:
        pg_patterns = ['IndiamartPgsqlDba', 'executePostGresRead', 'IndiamartParameter']
        found_pg = any(p in rewritten_code for p in pg_patterns)
        if not found_pg:
            issues.append("No PostgreSQL data-access patterns found — rewrite may not have applied.")

    # Check for markdown/JSON wrapping (LLM output artifacts)
    if rewritten_code.strip().startswith('{') or rewritten_code.strip().startswith('```'):
        issues.append("Output appears to be JSON or markdown-wrapped instead of plain VB.NET code.")

    return issues


def strip_llm_artifacts(response: str) -> str:
    """Clean LLM response — remove code fences and other artifacts."""
    text = response.strip()
    # Remove markdown code fences
    text = re.sub(r'^```(?:vb\.net|vbnet|vb)?\s*\n?', '', text)
    text = re.sub(r'\n?```\s*$', '', text)
    return text.strip()
