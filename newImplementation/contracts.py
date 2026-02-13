"""Shared typed contracts between extraction, SQL migration, and code patching tools."""

from dataclasses import dataclass, field


@dataclass
class SqlWorkItem:
    """One extracted Oracle SQL unit bound to a concrete source method."""

    file_path: str
    language: str
    method_name: str
    line_span: str
    oracle_sql: str
    dynamic_conditions: list[dict] = field(default_factory=list)
    connection_string: str = ""
    index: int = 0


@dataclass
class SqlMigrationResult:
    """Migration result for one SQL work item."""

    method_name: str
    line_span: str
    original_sql: str
    postgres_sql: str
    is_valid: bool
    confidence: float
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unsure_reasons: list[str] = field(default_factory=list)


@dataclass
class CodePatchWorkItem:
    """Patch request for one method scoped SQL update."""

    file_path: str
    language: str
    method_name: str
    line_span: str
    original_sql: str
    postgres_sql: str
    dynamic_conditions: list[dict] = field(default_factory=list)


@dataclass
class CodePatchResult:
    """Patch status for one method update."""

    file_path: str
    language: str
    method_name: str
    applied: bool
    issues: list[str] = field(default_factory=list)
