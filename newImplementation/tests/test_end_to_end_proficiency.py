import argparse
import sys
from pathlib import Path

NEW_IMPL_DIR = Path(__file__).resolve().parents[1]
if str(NEW_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(NEW_IMPL_DIR))

import agent as migration_agent_module
import main as main_module
from agent import FullMigrationReport, MigrationAgent, TranslationReport
from contracts import SqlWorkItem
from vb_extractor import Chunk, ExtractedQuery


def test_vb_and_cs_pipeline_fail_closed_on_unsafe_translation(monkeypatch):
    agent = MigrationAgent(api_key=None)
    agent.client = object()

    vb_code = (
        "Public Function VbUnsafe() As DataTable\n"
        "  Dim strQuery As String = \"SELECT * FROM t1 JOIN t2 ON t1.id=t2.id\"\n"
        "End Function"
    )
    cs_code = (
        "public class Repo {\n"
        "  public string CsSafe() {\n"
        "    var sql = \"SELECT 1 FROM dual\";\n"
        "    return sql;\n"
        "  }\n"
        "}"
    )

    vb_chunk = Chunk(index=1, file_path="a.vb", content=vb_code, start_line=1, end_line=3)
    cs_chunk = Chunk(index=1, file_path="b.cs", content=cs_code, start_line=1, end_line=6)

    vb_query = ExtractedQuery(
        file_path="a.vb",
        function_name="VbUnsafe",
        line_span="1-3",
        reconstructed_sql="SELECT * FROM t1 JOIN t2 ON t1.id=t2.id",
        dynamic_conditions=[],
        connection_string="",
        index=0,
    )
    cs_query = SqlWorkItem(
        file_path="b.cs",
        language="cs",
        method_name="CsSafe",
        line_span="2-5",
        oracle_sql="SELECT 1 FROM dual",
        dynamic_conditions=[],
        connection_string="",
        index=0,
    )

    monkeypatch.setattr(migration_agent_module, "smart_chunk_vbnet", lambda *_args, **_kwargs: [vb_chunk])
    monkeypatch.setattr(migration_agent_module, "smart_chunk_csharp", lambda *_args, **_kwargs: [cs_chunk])
    monkeypatch.setattr(migration_agent_module, "extract_queries_from_chunks", lambda *_args, **_kwargs: [vb_query])
    monkeypatch.setattr(migration_agent_module, "extract_csharp_queries", lambda *_args, **_kwargs: [cs_query])

    def fake_translate(self, oracle_sql, _table_ddls="", _bind_format="npgsql"):
        if "JOIN" in oracle_sql.upper():
            return TranslationReport(
                original_sql=oracle_sql,
                final_sql="SELECT * FROM t1 JOIN t2 ON TRUE",
                is_valid=False,
                confidence=0.4,
                warnings=[],
                errors=[],
                unsure_reasons=["Semantic risk"],
            )
        return TranslationReport(
            original_sql=oracle_sql,
            final_sql="SELECT 1",
            is_valid=True,
            confidence=0.95,
            warnings=[],
            errors=[],
            unsure_reasons=[],
        )

    monkeypatch.setattr(MigrationAgent, "translate_sql", fake_translate)

    vb_report = agent.migrate_file(vb_code, "a.vb")
    cs_report = agent.migrate_file(cs_code, "b.cs")

    assert vb_report.queries_unsure == 1
    assert vb_report.rewritten_code == vb_code

    assert cs_report.queries_translated == 1
    assert "SELECT 1 FROM dual" not in cs_report.rewritten_code
    assert "SELECT 1" in cs_report.rewritten_code


def test_batch_discovers_vb_and_cs_files(tmp_path, monkeypatch):
    input_dir = tmp_path / "src"
    input_dir.mkdir(parents=True)

    vb_path = input_dir / "a.vb"
    cs_path = input_dir / "b.cs"
    vb_path.write_text("Public Function A()\nEnd Function\n", encoding="utf-8")
    cs_path.write_text("public class R { public string B(){ return \"x\"; } }\n", encoding="utf-8")

    class StubAgent:
        def __init__(self, api_key=None, model=None):
            self.api_key = api_key
            self.model = model

        def migrate_file(self, code, file_path, table_ddls="", bind_format="npgsql"):
            return FullMigrationReport(
                file_path=file_path,
                queries_found=0,
                queries_translated=0,
                queries_unsure=0,
                rewrite_issues=[],
                translation_reports=[],
                original_code=code,
                rewritten_code=code,
                timing_ms={},
            )

    monkeypatch.setattr(main_module, "MigrationAgent", StubAgent)

    args = argparse.Namespace(
        input=str(input_dir),
        output=str(tmp_path / "out"),
        api_key="dummy",
        model="gemini-1.5-pro",
        ddl=None,
        bind_format="npgsql",
    )

    rc = main_module.cmd_batch(args)

    assert rc == 0
    assert (Path(args.output) / "a.vb").exists()
    assert (Path(args.output) / "b.cs").exists()
