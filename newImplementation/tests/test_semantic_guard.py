import sys
from pathlib import Path

NEW_IMPL_DIR = Path(__file__).resolve().parents[1]
if str(NEW_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(NEW_IMPL_DIR))

from semantic_guard import compare_query_shape


def test_semantic_guard_flags_missing_join_predicate():
    oracle = "select * from a join b on a.id=b.a_id"
    pg = "select * from a join b on true"

    result = compare_query_shape(oracle, pg)

    assert result["ok"] is False
    assert any("join" in issue.lower() for issue in result["issues"])
