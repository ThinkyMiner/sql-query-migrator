import sys
from pathlib import Path

NEW_IMPL_DIR = Path(__file__).resolve().parents[1]
if str(NEW_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(NEW_IMPL_DIR))

from contracts import CodePatchResult, CodePatchWorkItem, SqlMigrationResult, SqlWorkItem


def test_sql_work_item_requires_method_identity():
    item = SqlWorkItem(
        file_path="a.cs",
        language="cs",
        method_name="GetData",
        line_span="10-30",
        oracle_sql="select 1 from dual",
        dynamic_conditions=[],
    )

    assert item.method_name == "GetData"
    assert item.language == "cs"


def test_migration_and_patch_contracts_hold_required_fields():
    sql_result = SqlMigrationResult(
        method_name="GetData",
        line_span="10-30",
        original_sql="select 1 from dual",
        postgres_sql="select 1",
        is_valid=True,
        confidence=0.97,
        warnings=[],
        unsure_reasons=[],
    )
    patch_item = CodePatchWorkItem(
        file_path="a.cs",
        language="cs",
        method_name="GetData",
        line_span="10-30",
        original_sql="select 1 from dual",
        postgres_sql="select 1",
        dynamic_conditions=[],
    )
    patch_result = CodePatchResult(
        file_path="a.cs",
        language="cs",
        method_name="GetData",
        applied=True,
        issues=[],
    )

    assert sql_result.postgres_sql == "select 1"
    assert patch_item.method_name == patch_result.method_name
    assert patch_result.applied is True
