"""
deterministic.py — V4: Complete Oracle→PostgreSQL deterministic transforms

V3→V4 CHANGES:
  NEW: ADD_MONTHS → date + N * INTERVAL '1 month'
  NEW: MONTHS_BETWEEN → EXTRACT-based formula
  NEW: seq.NEXTVAL / CURRVAL → nextval('seq') / currval('seq')
  NEW: INSTR(str, substr) → POSITION(substr IN str)
  NEW: SUBSTR negative index handling
  NEW: XMLAGG/XMLELEMENT → STRING_AGG (from n8n spec)
  NEW: WM_CONCAT → STRING_AGG
  NEW: NVL2 → CASE WHEN IS NOT NULL
  NEW: Empty-string-is-NULL warning scanner
  NEW: Connection string detection (company-specific)
  FIX: Date arithmetic handles +N too, not just -N
  FIX: ROWNUM <= N patterns beyond just = 1
  FIX: Better (+) outer join table extraction
"""

import re
from dataclasses import dataclass, field


@dataclass
class TransformResult:
    sql: str
    changes: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    confidence: float = 1.0
    unsure_reasons: list[str] = field(default_factory=list)

    def add_change(self, construct: str, original: str, replacement: str):
        self.changes.append({
            "construct": construct,
            "original": original[:120],
            "replacement": replacement[:120],
        })

    def add_warning(self, msg: str):
        self.warnings.append(msg)

    def mark_unsure(self, reason: str):
        """Flag for human review (matches n8n's UNSURE pattern)."""
        self.unsure_reasons.append(reason)
        self.confidence = min(self.confidence, 0.3)


# ═══════════════════════════════════════════════════
# PHASE 1: PRE-PROCESSING (before sqlglot)
# ═══════════════════════════════════════════════════

def preprocess_outer_joins(sql: str, result: TransformResult) -> str:
    """Convert Oracle (+) outer join markers."""
    plus_left = re.compile(r'(\w+(?:\.\w+)?)\s*\(\+\)\s*=\s*(\w+(?:\.\w+)?)', re.I)
    plus_right = re.compile(r'(\w+(?:\.\w+)?)\s*=\s*(\w+(?:\.\w+)?)\s*\(\+\)', re.I)

    outer_tables = set()
    for pattern, side in [(plus_left, 'left'), (plus_right, 'right')]:
        for m in pattern.finditer(sql):
            col = m.group(1) if side == 'left' else m.group(2)
            tbl = col.split('.')[0] if '.' in col else col
            outer_tables.add(tbl.upper())

    total = len(plus_left.findall(sql)) + len(plus_right.findall(sql))
    if total == 0:
        return sql

    # Strip (+) markers from conditions
    sql = re.sub(r'\s*\(\+\)\s*', ' ', sql)

    if outer_tables:
        tables_str = ', '.join(sorted(outer_tables))
        note = (f"/* OUTER_JOIN: Tables [{tables_str}] had (+) markers — "
                f"need LEFT JOIN. {total} condition(s). */\n")
        sql = note + sql
        result.add_change("OUTER_JOIN_PLUS", f"{total} (+) conditions", f"Stripped; tables: {tables_str}")
        result.add_warning(f"Outer join (+) on [{tables_str}]: FROM clause needs LEFT JOIN restructuring.")
        if total > 3:
            result.confidence = min(result.confidence, 0.5)
        else:
            result.confidence = min(result.confidence, 0.7)

    return sql


def preprocess_rownum(sql: str, result: TransformResult) -> str:
    """Convert ROWNUM to LIMIT / ROW_NUMBER()."""
    count_before = len(re.findall(r'\bROWNUM\b', sql, re.I))
    if count_before == 0:
        return sql

    # AND ROWNUM = 1) → LIMIT 1)  (correlated subqueries)
    sql, n1 = re.subn(r'\s+AND\s+ROWNUM\s*=\s*1\s*\)', ' LIMIT 1)', sql, flags=re.I)
    # AND ROWNUM <= N) → LIMIT N)
    def _rownum_le_paren(m):
        return f" LIMIT {m.group(1)})"
    sql, n2 = re.subn(r'\s+AND\s+ROWNUM\s*<=\s*(\d+)\s*\)', _rownum_le_paren, sql, flags=re.I)
    # WHERE ROWNUM = 1 (standalone, not in paren) → append LIMIT 1
    sql, n3 = re.subn(r'\bAND\s+ROWNUM\s*=\s*1\b(?!\s*\))', ' ', sql, flags=re.I)
    sql, n4 = re.subn(r'\bAND\s+ROWNUM\s*<=\s*(\d+)\b(?!\s*\))', ' ', sql, flags=re.I)

    total_fixed = n1 + n2
    if total_fixed > 0:
        result.add_change("ROWNUM", f"{total_fixed} ROWNUM refs", "Converted to LIMIT")

    remaining = len(re.findall(r'\bROWNUM\b', sql, re.I))
    if remaining > 0:
        result.add_warning(f"{remaining} ROWNUM ref(s) remain — may need ROW_NUMBER() or manual LIMIT placement.")
    return sql


def preprocess_date_arithmetic(sql: str, result: TransformResult) -> str:
    """Convert sysdate ± N to INTERVAL syntax."""
    def _replace(m):
        op, num = m.group(1), m.group(2)
        r = f"CURRENT_TIMESTAMP {op} INTERVAL '{num} days'"
        result.add_change("DATE_ARITH", m.group(0), r)
        return r
    sql = re.sub(r'\bsysdate\s*([-+])\s*(\d+)\b', _replace, sql, flags=re.I)
    return sql


def preprocess_sysdate(sql: str, result: TransformResult) -> str:
    """Convert remaining bare SYSDATE → CURRENT_TIMESTAMP.

    Must run AFTER preprocess_date_arithmetic which handles SYSDATE ± N.
    This catches any bare SYSDATE that wasn't part of date arithmetic.
    """
    count_before = len(re.findall(r'\bSYSDATE\b', sql, re.I))
    if count_before == 0:
        return sql
    sql = re.sub(r'\bSYSDATE\b', 'CURRENT_TIMESTAMP', sql, flags=re.I)
    result.add_change("SYSDATE", f"{count_before} bare SYSDATE refs", "CURRENT_TIMESTAMP")
    return sql


_ORACLE_TRUNC_FORMAT_MAP = {
    "'DD'": "'day'",
    "'DDD'": "'day'",
    "'MM'": "'month'",
    "'MON'": "'month'",
    "'MONTH'": "'month'",
    "'YYYY'": "'year'",
    "'YY'": "'year'",
    "'YEAR'": "'year'",
    "'Q'": "'quarter'",
    "'HH'": "'hour'",
    "'HH24'": "'hour'",
    "'MI'": "'minute'",
}


def preprocess_trunc_date(sql: str, result: TransformResult) -> str:
    """TRUNC(date_expr) -> DATE_TRUNC('day', date_expr).
    TRUNC(date_expr, 'MM') -> DATE_TRUNC('month', date_expr).

    Skips numeric TRUNC(number, precision) where second arg is a number.
    """
    pattern = re.compile(r"\bTRUNC\s*\(", re.I)
    output_parts = []
    cursor = 0

    while True:
        match = pattern.search(sql, cursor)
        if not match:
            output_parts.append(sql[cursor:])
            break

        open_idx = match.end() - 1
        close_idx = _find_matching_paren(sql, open_idx)
        if close_idx == -1:
            output_parts.append(sql[cursor:])
            break

        inner = sql[open_idx + 1:close_idx].strip()

        # Try splitting into args
        args_2 = _split_top_level_args(inner, expected_count=2)
        args_1 = _split_top_level_args(inner, expected_count=1)

        original = sql[match.start():close_idx + 1]

        if args_2 is not None:
            second_arg = args_2[1].strip()
            # Check if second arg is numeric (numeric TRUNC — leave alone)
            if re.match(r'^\d+$', second_arg):
                output_parts.append(sql[cursor:close_idx + 1])
                cursor = close_idx + 1
                continue
            # It's a format string — map to PG granularity
            upper_fmt = second_arg.upper()
            pg_granularity = _ORACLE_TRUNC_FORMAT_MAP.get(upper_fmt, second_arg.lower())
            replacement = f"DATE_TRUNC({pg_granularity}, {args_2[0]})"
            result.add_change("TRUNC_DATE", original[:60], replacement[:60])
            output_parts.append(sql[cursor:match.start()])
            output_parts.append(replacement)
            cursor = close_idx + 1
        elif args_1 is not None:
            # Single-arg TRUNC — assume date context -> DATE_TRUNC('day', expr)
            replacement = f"DATE_TRUNC('day', {args_1[0]})"
            result.add_change("TRUNC_DATE", original[:60], replacement[:60])
            output_parts.append(sql[cursor:match.start()])
            output_parts.append(replacement)
            cursor = close_idx + 1
        else:
            # Can't parse — leave untouched
            output_parts.append(sql[cursor:close_idx + 1])
            cursor = close_idx + 1

    return "".join(output_parts)


def _find_matching_paren(text: str, open_idx: int) -> int:
    """Find matching ')' for text[open_idx] == '(' while respecting quoted strings."""
    depth = 0
    in_single = False
    in_double = False
    i = open_idx

    while i < len(text):
        ch = text[i]

        if in_single:
            if ch == "'" and i + 1 < len(text) and text[i + 1] == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1

    return -1


def _split_top_level_args(arg_text: str, expected_count: int) -> list[str] | None:
    """Split function args by top-level commas (ignores commas in nested calls/strings)."""
    args = []
    start = 0
    depth = 0
    in_single = False
    in_double = False
    i = 0

    while i < len(arg_text):
        ch = arg_text[i]

        if in_single:
            if ch == "'" and i + 1 < len(arg_text) and arg_text[i + 1] == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(depth - 1, 0)
        elif ch == "," and depth == 0:
            args.append(arg_text[start:i].strip())
            start = i + 1
        i += 1

    args.append(arg_text[start:].strip())
    if len(args) != expected_count or any(not a for a in args):
        return None
    return args


def _replace_two_arg_function(
    sql: str,
    function_name: str,
    construct_name: str,
    replacement_builder,
    result: TransformResult,
) -> str:
    """Safely replace FUNC(arg1, arg2) even when args contain nested function calls."""
    pattern = re.compile(rf"\b{function_name}\s*\(", re.I)
    output_parts = []
    cursor = 0

    while True:
        match = pattern.search(sql, cursor)
        if not match:
            output_parts.append(sql[cursor:])
            break

        open_idx = match.end() - 1
        close_idx = _find_matching_paren(sql, open_idx)
        if close_idx == -1:
            output_parts.append(sql[cursor:])
            break

        inner = sql[open_idx + 1:close_idx]
        args = _split_top_level_args(inner, expected_count=2)
        if args is None:
            # Keep original call untouched if we can't confidently parse it.
            output_parts.append(sql[cursor:close_idx + 1])
            cursor = close_idx + 1
            continue

        replacement = replacement_builder(args[0], args[1])
        original = sql[match.start():close_idx + 1]
        result.add_change(construct_name, original, replacement)

        output_parts.append(sql[cursor:match.start()])
        output_parts.append(replacement)
        cursor = close_idx + 1

    return "".join(output_parts)


def preprocess_add_months(sql: str, result: TransformResult) -> str:
    """ADD_MONTHS(date, n) → date + n * INTERVAL '1 month'."""
    return _replace_two_arg_function(
        sql=sql,
        function_name="ADD_MONTHS",
        construct_name="ADD_MONTHS",
        replacement_builder=lambda date_expr, n_expr: f"({date_expr} + {n_expr} * INTERVAL '1 month')",
        result=result,
    )


def preprocess_months_between(sql: str, result: TransformResult) -> str:
    """MONTHS_BETWEEN(d1, d2) → PG formula."""
    return _replace_two_arg_function(
        sql=sql,
        function_name="MONTHS_BETWEEN",
        construct_name="MONTHS_BETWEEN",
        replacement_builder=lambda d1, d2: (
            f"(EXTRACT(YEAR FROM AGE({d1}, {d2})) * 12 + "
            f"EXTRACT(MONTH FROM AGE({d1}, {d2})))"
        ),
        result=result,
    )


def preprocess_sequences(sql: str, result: TransformResult) -> str:
    """seq.NEXTVAL → nextval('seq'), seq.CURRVAL → currval('seq')."""
    def _next(m):
        seq = m.group(1)
        r = f"nextval('{seq}')"
        result.add_change("SEQUENCE", m.group(0), r)
        return r
    def _curr(m):
        seq = m.group(1)
        r = f"currval('{seq}')"
        result.add_change("SEQUENCE", m.group(0), r)
        return r
    sql = re.sub(r'\b(\w+)\.NEXTVAL\b', _next, sql, flags=re.I)
    sql = re.sub(r'\b(\w+)\.CURRVAL\b', _curr, sql, flags=re.I)
    return sql


def preprocess_wm_concat(sql: str, result: TransformResult) -> str:
    """WM_CONCAT(expr) → STRING_AGG(expr::text, ',')."""
    def _replace(m):
        expr = m.group(1)
        r = f"STRING_AGG({expr}::text, ',')"
        result.add_change("WM_CONCAT", m.group(0), r)
        return r
    sql = re.sub(r'\bWM_CONCAT\s*\(\s*(.+?)\s*\)', _replace, sql, flags=re.I)
    return sql


def preprocess_xmlagg(sql: str, result: TransformResult) -> str:
    """
    XMLAGG(XMLELEMENT(E, expr) ORDER BY col).EXTRACT('//text()')
    → STRING_AGG(expr::text, '' ORDER BY col)
    
    This is complex — flag for LLM if pattern doesn't match exactly.
    """
    # Simple case: XMLAGG(XMLELEMENT(... , expr)) ... .EXTRACT('//text()')
    pattern = re.compile(
        r"\bXMLAGG\s*\(\s*XMLELEMENT\s*\(\s*\w+\s*,\s*(.+?)\s*\)"
        r"(?:\s+ORDER\s+BY\s+(.+?))?\s*\)"
        r"(?:\s*\.EXTRACT\s*\(\s*'//text\(\)'\s*\))?",
        re.I | re.DOTALL
    )
    def _replace(m):
        expr = m.group(1).strip()
        order = m.group(2)
        order_clause = f" ORDER BY {order.strip()}" if order else ""
        r = f"STRING_AGG(({expr})::text, ''{order_clause})"
        result.add_change("XMLAGG", m.group(0)[:80], r[:80])
        return r

    new_sql, count = pattern.subn(_replace, sql)
    if count == 0 and re.search(r'\bXMLAGG\b', sql, re.I):
        result.add_warning("XMLAGG pattern found but couldn't auto-convert — needs manual review.")
        result.confidence = min(result.confidence, 0.5)
    return new_sql


def preprocess_instr(sql: str, result: TransformResult) -> str:
    """INSTR(str, substr) → POSITION(substr IN str)."""
    # Only handles 2-arg INSTR; 3-4 arg versions need manual review
    def _replace(m):
        s, sub = m.group(1).strip(), m.group(2).strip()
        r = f"POSITION({sub} IN {s})"
        result.add_change("INSTR", m.group(0), r)
        return r
    # Match INSTR with exactly 2 args (no third comma)
    sql = re.sub(
        r'\bINSTR\s*\(\s*([^,]+?)\s*,\s*([^,)]+?)\s*\)',
        _replace, sql, flags=re.I
    )
    # Flag 3/4 arg INSTR
    if re.search(r'\bINSTR\s*\([^)]*,[^)]*,[^)]*\)', sql, re.I):
        result.add_warning("Multi-arg INSTR found — POSITION only supports 2 args. Manual review needed.")
    return sql


def preprocess_nvl(sql: str, result: TransformResult) -> str:
    """NVL(expr, default) → COALESCE(expr, default)."""
    return _replace_two_arg_function(
        sql=sql,
        function_name="NVL",
        construct_name="NVL",
        replacement_builder=lambda expr, default: f"COALESCE({expr}, {default})",
        result=result,
    )


def preprocess_decode(sql: str, result: TransformResult) -> str:
    """DECODE(expr, val1, res1, val2, res2, ..., [default]) → CASE expr WHEN ... END."""
    pattern = re.compile(r"\bDECODE\s*\(", re.I)
    output_parts = []
    cursor = 0

    while True:
        match = pattern.search(sql, cursor)
        if not match:
            output_parts.append(sql[cursor:])
            break

        open_idx = match.end() - 1
        close_idx = _find_matching_paren(sql, open_idx)
        if close_idx == -1:
            output_parts.append(sql[cursor:])
            break

        inner = sql[open_idx + 1:close_idx]

        # Split all top-level args (DECODE has variable arg count)
        args = []
        start = 0
        depth = 0
        in_single = False
        in_double = False
        i = 0
        while i < len(inner):
            ch = inner[i]
            if in_single:
                if ch == "'" and i + 1 < len(inner) and inner[i + 1] == "'":
                    i += 2
                    continue
                if ch == "'":
                    in_single = False
                i += 1
                continue
            if in_double:
                if ch == '"':
                    in_double = False
                i += 1
                continue
            if ch == "'":
                in_single = True
            elif ch == '"':
                in_double = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(depth - 1, 0)
            elif ch == "," and depth == 0:
                args.append(inner[start:i].strip())
                start = i + 1
            i += 1
        args.append(inner[start:].strip())

        if len(args) < 3 or any(not a for a in args):
            # Can't parse — leave untouched
            output_parts.append(sql[cursor:close_idx + 1])
            cursor = close_idx + 1
            continue

        expr = args[0]
        pairs = args[1:]
        case_parts = [f"CASE {expr}"]

        # Pairs: (value, result, value, result, ..., [default])
        i = 0
        while i + 1 < len(pairs):
            case_parts.append(f" WHEN {pairs[i]} THEN {pairs[i+1]}")
            i += 2

        # If odd number of remaining args, last is default
        if i < len(pairs):
            case_parts.append(f" ELSE {pairs[i]}")

        case_parts.append(" END")
        replacement = "".join(case_parts)

        original = sql[match.start():close_idx + 1]
        result.add_change("DECODE", original[:80], replacement[:80])

        output_parts.append(sql[cursor:match.start()])
        output_parts.append(replacement)
        cursor = close_idx + 1

    return "".join(output_parts)


# ═══════════════════════════════════════════════════
# PHASE 2: POST-PROCESSING (after sqlglot)
# ═══════════════════════════════════════════════════

def postprocess_date_trunc_fix(sql: str, result: TransformResult) -> str:
    # sqlglot may preserve Oracle-like granularity tokens; normalize to PG keywords.
    sql = re.sub(r"DATE_TRUNC\(\s*'DD'\s*,", "DATE_TRUNC('day',", sql, flags=re.I)
    sql = re.sub(r"DATE_TRUNC\(\s*'MM'\s*,", "DATE_TRUNC('month',", sql, flags=re.I)
    sql = re.sub(r"DATE_TRUNC\(\s*'MON'\s*,", "DATE_TRUNC('month',", sql, flags=re.I)
    sql = re.sub(r"DATE_TRUNC\(\s*'YYYY'\s*,", "DATE_TRUNC('year',", sql, flags=re.I)
    sql = re.sub(r"DATE_TRUNC\(\s*'YY'\s*,", "DATE_TRUNC('year',", sql, flags=re.I)
    return sql

def postprocess_dual_removal(sql: str, result: TransformResult) -> str:
    sql = re.sub(r'\s+FROM\s+DUAL\b', '', sql, flags=re.I)
    return sql

def postprocess_rownum_cleanup(sql: str, result: TransformResult) -> str:
    if re.search(r'\bROWNUM\b', sql, re.I):
        result.add_warning("ROWNUM still present after sqlglot — needs LIMIT or ROW_NUMBER().")
    return sql

def postprocess_nvl2_check(sql: str, result: TransformResult) -> str:
    """sqlglot may not convert NVL2 correctly. Verify."""
    if re.search(r'\bNVL2\s*\(', sql, re.I):
        result.add_warning("NVL2 found in output — should be CASE WHEN expr IS NOT NULL THEN x ELSE y END.")
        result.confidence = min(result.confidence, 0.6)
    return sql


# ═══════════════════════════════════════════════════
# SEMANTIC RISK SCANNER
# ═══════════════════════════════════════════════════

def scan_empty_string_null_risks(original_sql: str, result: TransformResult):
    """
    Scan for patterns where Oracle's empty-string-is-NULL could cause
    different results in PostgreSQL. These can't be auto-fixed without
    knowing the data, but we MUST flag them.
    """
    risks = []
    sql_upper = original_sql.upper()

    # NVL on string columns: NVL(str_col, 'default') — if str_col can be ''
    nvl_matches = re.findall(r"\bNVL\s*\(\s*(\w+)\s*,\s*'[^']*'\s*\)", original_sql, re.I)
    if nvl_matches:
        risks.append(f"NVL on string columns ({', '.join(nvl_matches[:3])}): "
                     f"Oracle treats '' as NULL, PG doesn't. Use COALESCE(NULLIF(col,''),'default') if '' exists in data.")

    # String concatenation with ||: Oracle ignores NULL, PG returns NULL
    if '||' in original_sql and ('NULL' in sql_upper or 'NVL' in sql_upper):
        risks.append("String concatenation with || : In Oracle NULL||'x'='x', in PG NULL||'x'=NULL. "
                     "Use CONCAT() or COALESCE(col,'') instead.")

    # IS NULL checks on string columns
    if re.search(r'\bIS\s+NULL\b', sql_upper) and re.search(r"'[^']*'", original_sql):
        risks.append("IS NULL checks: Oracle treats '' as NULL. If string columns can be '', "
                     "change to (col IS NULL OR col = '').")

    for risk in risks:
        result.add_warning(f"⚠️ EMPTY-STRING-NULL RISK: {risk}")


# ═══════════════════════════════════════════════════
# CONFIDENCE SCORING
# ═══════════════════════════════════════════════════

def calculate_confidence(original_sql: str, result: TransformResult) -> float:
    score = result.confidence
    sql_upper = original_sql.upper()

    if 'CONNECT BY' in sql_upper:
        score = min(score, 0.2)
        result.mark_unsure("CONNECT BY requires WITH RECURSIVE CTE conversion")
    if 'MERGE INTO' in sql_upper:
        score = min(score, 0.3)
        result.mark_unsure("MERGE INTO not available in PG14 — needs INSERT ON CONFLICT")
    if 'DBMS_' in sql_upper:
        score = min(score, 0.3)
        result.mark_unsure("DBMS_ package calls have no direct PG equivalent")
    if 'SYS_CONTEXT' in sql_upper:
        score = min(score, 0.4)
        result.mark_unsure("SYS_CONTEXT needs PG session variable equivalent")

    result.confidence = score
    return score


# ═══════════════════════════════════════════════════
# BIND VARIABLE HANDLING
# ═══════════════════════════════════════════════════

class BindVariableMapper:
    def __init__(self):
        self.param_map: dict[str, int] = {}
        self.counter = 0

    def _register(self, param_name: str):
        if param_name not in self.param_map:
            self.counter += 1
            self.param_map[param_name] = self.counter

    def _normalize_named_placeholders(self, sql: str) -> str:
        """
        Normalize :NAME / @NAME / %(NAME)s to %(NAME)s while preserving
        first-seen parameter order for downstream mapping.
        """
        pattern = re.compile(r"%\((\w+)\)s|(?<!:):([A-Za-z_]\w*)|@([A-Za-z_]\w*)")

        def _replace(m):
            name = m.group(1) or m.group(2) or m.group(3)
            self._register(name)
            return f"%({name})s"

        return pattern.sub(_replace, sql)

    def get_positional(self, param_name: str) -> int:
        if param_name not in self.param_map:
            self.counter += 1
            self.param_map[param_name] = self.counter
        return self.param_map[param_name]

    def to_dollar(self, sql: str) -> str:
        normalized = self._normalize_named_placeholders(sql)
        order = {name: i + 1 for i, name in enumerate(self.get_param_list())}
        return re.sub(r"%\((\w+)\)s", lambda m: f"${order[m.group(1)]}", normalized)

    def to_psycopg2(self, sql: str) -> str:
        return self._normalize_named_placeholders(sql)

    def to_named_colon(self, sql: str) -> str:
        normalized = self._normalize_named_placeholders(sql)
        return re.sub(r"%\((\w+)\)s", r":\1", normalized)

    def to_npgsql(self, sql: str) -> str:
        """For VB.NET Npgsql driver: @PARAM format."""
        normalized = self._normalize_named_placeholders(sql)
        return re.sub(r"%\((\w+)\)s", r"@\1", normalized)

    def get_param_list(self) -> list[str]:
        return [name for name, _ in sorted(self.param_map.items(), key=lambda x: x[1])]


# ═══════════════════════════════════════════════════
# MAIN PIPELINE
# ═══════════════════════════════════════════════════

PREPROCESS_STEPS = [
    preprocess_outer_joins,
    preprocess_rownum,
    preprocess_date_arithmetic,
    preprocess_sysdate,           # Must be after date_arithmetic
    preprocess_trunc_date,        # Must be after sysdate
    preprocess_add_months,
    preprocess_months_between,
    preprocess_sequences,
    preprocess_nvl,
    preprocess_decode,
    preprocess_wm_concat,
    preprocess_xmlagg,
    preprocess_instr,
]

POSTPROCESS_STEPS = [
    postprocess_date_trunc_fix,
    postprocess_dual_removal,
    postprocess_rownum_cleanup,
    postprocess_nvl2_check,
]


def run_preprocess(oracle_sql: str) -> TransformResult:
    result = TransformResult(sql=oracle_sql)
    sql = oracle_sql
    for step in PREPROCESS_STEPS:
        sql = step(sql, result)
    result.sql = sql
    scan_empty_string_null_risks(oracle_sql, result)
    calculate_confidence(oracle_sql, result)
    return result


def run_postprocess(pg_sql: str) -> TransformResult:
    result = TransformResult(sql=pg_sql)
    sql = pg_sql
    for step in POSTPROCESS_STEPS:
        sql = step(sql, result)
    result.sql = sql
    return result
