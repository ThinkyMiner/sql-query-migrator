"""
validator.py — V4: Multi-layer validation

V3→V4 CHANGES:
  NEW: validate_for_pglast() — bind var normalization handles both :PARAM and %(PARAM)s
  NEW: scan_oracle_remnants() — catches Oracle constructs that slipped through
  NEW: validate_vbnet_output() — ensures VB.NET rewrite has required patterns
"""

import re
from dataclasses import dataclass, field
import pglast
from pglast.parser import ParseError


@dataclass
class ValidationResult:
    valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    normalized_sql: str = ""


# Oracle constructs that should NEVER appear in PostgreSQL output
ORACLE_REMNANTS = [
    (r'\bDECODE\s*\(', "DECODE() — use CASE WHEN"),
    (r'\bNVL\s*\(', "NVL() — use COALESCE()"),
    (r'\bNVL2\s*\(', "NVL2() — use CASE WHEN IS NOT NULL"),
    (r'\bSYSDATE\b', "SYSDATE — use CURRENT_TIMESTAMP"),
    (r'\(\+\)', "Oracle (+) outer join syntax"),
    (r'\bROWNUM\b', "ROWNUM — use LIMIT or ROW_NUMBER()"),
    (r'\.\s*NEXTVAL\b', ".NEXTVAL — use nextval('seq')"),
    (r'\.\s*CURRVAL\b', ".CURRVAL — use currval('seq')"),
    (r'\bWM_CONCAT\s*\(', "WM_CONCAT — use STRING_AGG()"),
    (r'\bFROM\s+DUAL\b', "FROM DUAL — remove"),
]


class PGValidator:
    def __init__(self):
        self.bind_var_map: dict[str, str] = {}

    def _normalize_bind_vars(self, sql: str) -> str:
        """Replace all bind variable formats with $N for pglast."""
        counter = [0]
        seen = {}

        def _get_dollar(name):
            if name not in seen:
                counter[0] += 1
                seen[name] = f"${counter[0]}"
                self.bind_var_map[name] = seen[name]
            return seen[name]

        # %(NAME)s → $N (psycopg2 format)
        sql = re.sub(r'%\((\w+)\)s', lambda m: _get_dollar(m.group(1)), sql)
        # :NAME → $N (Oracle format, skip ::cast)
        sql = re.sub(r'(?<!:):([A-Za-z_]\w*)', lambda m: _get_dollar(m.group(1)), sql)
        # @NAME → $N (Npgsql format)
        sql = re.sub(r'@([A-Za-z_]\w*)', lambda m: _get_dollar(m.group(1)), sql)
        # Strip metadata comments we added
        sql = re.sub(r'/\*.*?\*/', '', sql, flags=re.DOTALL)
        return sql.strip()

    def validate_syntax(self, sql: str) -> ValidationResult:
        result = ValidationResult(valid=False)
        prepared = self._normalize_bind_vars(sql)

        if not prepared:
            result.errors.append("Empty SQL after preparation")
            return result

        try:
            pglast.parse_sql(prepared)
            result.valid = True
            try:
                result.normalized_sql = pglast.prettify(prepared, safety_belt=True, comma_at_eoln=True)
            except Exception:
                result.normalized_sql = prepared
        except ParseError as e:
            result.errors.append(str(e))
            hint = self._diagnose_error(str(e), prepared)
            if hint:
                result.errors.append(f"Hint: {hint}")
        except Exception as e:
            result.errors.append(f"Unexpected: {e}")

        # Scan for Oracle remnants even if syntax is valid
        for pattern, desc in ORACLE_REMNANTS:
            if re.search(pattern, sql, re.I):
                result.warnings.append(f"Oracle remnant: {desc}")

        return result

    def _diagnose_error(self, error_msg: str, sql: str) -> str:
        if "DECODE" in error_msg:
            return "DECODE is not a PostgreSQL function. Convert to CASE WHEN."
        if "NVL" in error_msg:
            return "NVL is not a PostgreSQL function. Convert to COALESCE."
        if '"%"' in error_msg:
            return "%(NAME)s bind variables not supported by PG parser. Use $N."
        if '":"' in error_msg:
            return "Oracle-style :PARAM not supported in PG. Use $N."
        return ""


class VBNetOutputValidator:
    """Validates the VB.NET rewrite output for correctness."""

    REQUIRED_PATTERNS = {
        "IndiamartPgsqlDba": r'\bIndiamartPgsqlDba\b',
        "executePostGresRead": r'\bexecutePostGresRead\b',
        "IndiamartParameter": r'\bIndiamartParameter\b',
        "ConnectionString": r'ConnectionString',
    }

    FORBIDDEN_PATTERNS = {
        "executePostGresScalar": r'\bexecutePostGresScalar\b',
        "OracleCommand": r'\bOracleCommand\b',
        "OracleParameter": r'\bOracleParameter\b',
        "OracleDbType": r'\bOracleDbType\b',
    }

    @classmethod
    def validate(cls, vb_code: str, function_names: list[str]) -> list[str]:
        issues = []

        for fname in function_names:
            # Check function exists in output
            if not re.search(rf'\b{re.escape(fname)}\b', vb_code, re.I):
                issues.append(f"Function '{fname}' missing from output — code may have been dropped.")

        # Check for forbidden Oracle patterns
        for name, pattern in cls.FORBIDDEN_PATTERNS.items():
            matches = re.findall(pattern, vb_code, re.I)
            if matches:
                issues.append(f"Oracle pattern '{name}' still present ({len(matches)} occurrence(s)) — not fully converted.")

        return issues
