import sys
from pathlib import Path

NEW_IMPL_DIR = Path(__file__).resolve().parents[1]
if str(NEW_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(NEW_IMPL_DIR))

from schema_context import build_schema_context


def test_schema_context_extracts_fk_edges_from_ddl():
    ddl = """
    CREATE TABLE a(id int primary key);
    CREATE TABLE b(id int primary key, a_id int references a(id));
    """

    ctx = build_schema_context(ddl)

    assert {"from_table": "b", "from_col": "a_id", "to_table": "a", "to_col": "id"} in ctx["fk_edges"]
    assert "a" in ctx["tables"]
    assert "b" in ctx["tables"]
    assert "a_id" in ctx["columns"]["b"]
