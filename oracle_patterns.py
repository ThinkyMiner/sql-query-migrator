"""
Oracle-specific patterns and their PostgreSQL equivalents.
This is the knowledge base that Stage 3 (detection) and Stage 4 (translation) use.
"""

# Regex-based patterns for detection
ORACLE_PATTERNS = {
    "DECODE": {
        "description": "Oracle DECODE function → PostgreSQL CASE WHEN",
        "example_oracle": "DECODE(status, 'A', 'Active', 'I', 'Inactive', 'Unknown')",
        "example_pg": "CASE status WHEN 'A' THEN 'Active' WHEN 'I' THEN 'Inactive' ELSE 'Unknown' END",
        "complexity": "medium",
    },
    "NVL": {
        "description": "Oracle NVL → PostgreSQL COALESCE",
        "example_oracle": "NVL(column, 0)",
        "example_pg": "COALESCE(column, 0)",
        "complexity": "simple",
    },
    "NVL2": {
        "description": "Oracle NVL2 → PostgreSQL CASE",
        "example_oracle": "NVL2(col, 'has value', 'is null')",
        "example_pg": "CASE WHEN col IS NOT NULL THEN 'has value' ELSE 'is null' END",
        "complexity": "simple",
    },
    "OUTER_JOIN_PLUS": {
        "description": "Oracle (+) outer join syntax → PostgreSQL LEFT/RIGHT JOIN",
        "example_oracle": "WHERE a.id = b.id(+)",
        "example_pg": "FROM a LEFT JOIN b ON a.id = b.id",
        "complexity": "hard",
        "notes": "The (+) is on the DEFICIENT side. a = b(+) means LEFT JOIN (b may be null)."
    },
    "SYSDATE": {
        "description": "Oracle SYSDATE → PostgreSQL CURRENT_TIMESTAMP or NOW()",
        "example_oracle": "TRUNC(SYSDATE)",
        "example_pg": "CURRENT_DATE  -- or DATE_TRUNC('day', NOW())",
        "complexity": "simple",
    },
    "TRUNC_DATE": {
        "description": "Oracle TRUNC(date) → PostgreSQL DATE_TRUNC or ::date",
        "example_oracle": "TRUNC(some_date)",
        "example_pg": "some_date::date  -- or DATE_TRUNC('day', some_date)",
        "complexity": "simple",
    },
    "ROWNUM": {
        "description": "Oracle ROWNUM → PostgreSQL LIMIT or ROW_NUMBER()",
        "example_oracle": "WHERE ROWNUM = 1",
        "example_pg": "LIMIT 1  -- or use ROW_NUMBER() OVER(...) in subquery",
        "complexity": "medium",
    },
    "TO_CHAR_DATE": {
        "description": "Oracle TO_CHAR date formats → PostgreSQL TO_CHAR with different format codes",
        "format_mapping": {
            "DD": "DD",
            "MON": "Mon",
            "Mon": "Mon",
            "YYYY": "YYYY",
            "yyyy": "YYYY",
            "HH12": "HH12",
            "hh12": "HH12",
            "MI": "MI",
            "mi": "MI",
            "AM": "AM",
            "dd-Mon-yyyy hh12:mi AM": "DD-Mon-YYYY HH12:MI AM",
            "DD-MON-YYYY": "DD-Mon-YYYY",
        },
        "complexity": "simple",
    },
    "CONNECT_BY": {
        "description": "Oracle CONNECT BY → PostgreSQL recursive CTE",
        "complexity": "hard",
    },
    "DUAL": {
        "description": "Oracle FROM DUAL → PostgreSQL omit FROM or use VALUES",
        "example_oracle": "SELECT 1 FROM DUAL",
        "example_pg": "SELECT 1",
        "complexity": "simple",
    },
    "BIND_VARIABLES": {
        "description": "Oracle :param bind variables → PostgreSQL %(param)s or $1",
        "example_oracle": ":EMPID",
        "example_pg": "%(EMPID)s  -- for psycopg2, or $1 for raw PG",
        "complexity": "simple",
    },
    "MATERIALIZED_VIEW": {
        "description": "Oracle materialized views referenced in FROM → need equivalent PG MV or table",
        "notes": "WORKORDER_CURRENT_MV, DWO_HWO_MV_NEW etc. need PG equivalents",
        "complexity": "context-dependent",
    },
}

# The prompt template for each stage
STAGE_PROMPTS = {
    "parse": """You are an expert Oracle SQL analyst. Your task is to DECOMPOSE an Oracle SQL query into its structural components.

Given the Oracle SQL query below, produce a JSON analysis with:
1. "ctes": List of CTEs with their names, purpose, tables involved, and join conditions
2. "main_query": The outer SELECT with its columns, joins, and conditions  
3. "subqueries": Nested subqueries with their location and purpose
4. "oracle_constructs": List of Oracle-specific syntax found (DECODE, NVL, (+), SYSDATE, ROWNUM, TO_CHAR, etc.)
5. "aliases": Complete alias mapping (table aliases, column aliases)
6. "join_graph": Which tables join to which, on what conditions
7. "conditional_branches": If the query has IF/ELSE branches (from dynamic SQL), list each variant

TABLE DDLs (for context):
{table_ddls}

ORACLE SQL:
{sql}

Respond ONLY with valid JSON. Be exhaustive — miss nothing.""",

    "understand": """You are an expert database engineer. Given the structural analysis of an Oracle query, write a DETAILED natural language description of what the query does.

For EACH component (CTE, subquery, join), explain:
- What data it retrieves and why
- How it connects to other parts
- What business logic it implements
- What the join conditions mean semantically

This description will be used later to VERIFY that the PostgreSQL translation preserves the exact same logic.

STRUCTURAL ANALYSIS:
{parse_result}

TABLE DDLs:
{table_ddls}

Write a thorough intent document. Be specific about every join, every filter, every calculation.""",

    "detect": """You are an Oracle-to-PostgreSQL migration specialist. Given an Oracle SQL query, identify EVERY Oracle-specific construct that needs translation.

For each construct found, provide:
1. The exact Oracle syntax found
2. Its location in the query (which CTE/subquery/clause)
3. The correct PostgreSQL equivalent
4. Any gotchas or edge cases

Pay SPECIAL attention to:
- DECODE → CASE WHEN (handle default values correctly)
- NVL → COALESCE  
- (+) outer joins → proper LEFT/RIGHT JOIN (the (+) side is the OPTIONAL side)
- SYSDATE → NOW() / CURRENT_DATE
- TRUNC(date) → date::date or DATE_TRUNC
- ROWNUM → LIMIT or window function
- TO_CHAR date formats (Oracle vs PG format strings)
- Bind variables :PARAM → %(PARAM)s
- Oracle-specific functions

Known Oracle patterns:
{patterns}

ORACLE SQL:
{sql}

Respond with a JSON list of transformations needed.""",

    "translate_block": """You are an expert at converting Oracle SQL to PostgreSQL. Translate the following Oracle SQL block to PostgreSQL.

CRITICAL RULES:
1. Preserve ALL aliases EXACTLY as they are — do not rename anything
2. Preserve ALL column names and their quoted identifiers
3. DECODE → CASE WHEN (with proper ELSE for default)
4. NVL → COALESCE
5. (+) outer joins → LEFT JOIN / RIGHT JOIN (the table with (+) is the OPTIONAL one)
6. SYSDATE → NOW() or CURRENT_DATE as appropriate
7. TRUNC(date) → date_column::date
8. ROWNUM = 1 → LIMIT 1 (or ROW_NUMBER approach)
9. TO_CHAR format strings: use PostgreSQL format codes
10. :PARAM bind variables → %(PARAM)s
11. Do NOT change any business logic — the translation must be LOGICALLY IDENTICAL
12. Preserve analytic/window functions (they work similarly in PG)

INTENT (what this block does):
{intent}

TABLE DDLs:
{table_ddls}

TRANSFORMATIONS NEEDED:
{transformations}

ORACLE SQL BLOCK:
{block}

Return ONLY the translated PostgreSQL SQL. No explanations.""",

    "validate": """You are a senior DBA reviewing an Oracle-to-PostgreSQL migration. Compare the original Oracle query's INTENT with the translated PostgreSQL query.

Check for:
1. Are all joins preserved with correct semantics? (especially outer joins)
2. Are all aliases identical?
3. Are all filter conditions preserved?
4. Are analytic/window functions correct?
5. Are date functions translated correctly?
6. Are DECODE→CASE translations handling defaults properly?
7. Are bind variables consistent?
8. Would the PG query return the EXACT same result set as the Oracle query?

ORIGINAL INTENT:
{intent}

ORIGINAL ORACLE SQL:
{oracle_sql}

TRANSLATED POSTGRESQL SQL:
{pg_sql}

TABLE DDLs:
{table_ddls}

List ANY discrepancies found. If the translation is correct, say "VALIDATION PASSED" and list what you verified.""",
}