import json
import sys
from pathlib import Path

NEW_IMPL_DIR = Path(__file__).resolve().parents[1]
if str(NEW_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(NEW_IMPL_DIR))

from cs_extractor import extract_csharp_queries, smart_chunk_csharp


def test_csharp_chunking_respects_method_boundaries():
    code = """
public class Repo {
    public string A() {
        var sql = "SELECT 1 FROM dual";
        return sql;
    }

    public string B() {
        var sql = "SELECT 2 FROM dual";
        return sql;
    }
}
""".strip()

    chunks = smart_chunk_csharp(code, "x.cs", max_lines=5)

    assert chunks
    combined = "\n".join(c.content for c in chunks)
    assert "public string A()" in combined
    assert "public string B()" in combined


def test_extract_csharp_queries_returns_sql_work_items():
    code = """
public class Repo {
    public string A() {
        var sql = "SELECT * FROM workorder WHERE company_id = :COMPANYID";
        var cmd = OracleCommand(sql);
        return sql;
    }
}
""".strip()

    chunks = smart_chunk_csharp(code, "repo.cs", max_lines=50)

    payload = {
        "output": [
            {
                "file_path": "repo.cs",
                "function_name": "A",
                "line_span": "2-7",
                "reconstructed_sql": "SELECT * FROM workorder WHERE company_id = :COMPANYID",
                "dynamic_conditions": [],
                "connection_string": "",
            }
        ]
    }

    def fake_llm_call(_system_prompt, _user_prompt):
        return json.dumps(payload)

    items = extract_csharp_queries(chunks, fake_llm_call)
    assert len(items) == 1
    assert items[0].language == "cs"
    assert items[0].method_name == "A"
    assert items[0].oracle_sql.startswith("SELECT")
