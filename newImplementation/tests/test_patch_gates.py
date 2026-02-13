import sys
from pathlib import Path

NEW_IMPL_DIR = Path(__file__).resolve().parents[1]
if str(NEW_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(NEW_IMPL_DIR))

import agent as migration_agent_module
from agent import MigrationAgent, TranslationReport
from vb_extractor import Chunk, ExtractedQuery


def test_unsure_sql_never_reaches_patcher(monkeypatch):
    agent = MigrationAgent(api_key=None)
    agent.client = object()

    chunk = Chunk(
        index=1,
        file_path="input.vb",
        content=(
            "Public Function GetData() As DataTable\n"
            "  Dim strQuery As String = \"SELECT 1 FROM dual\"\n"
            "End Function"
        ),
        start_line=1,
        end_line=3,
    )
    query = ExtractedQuery(
        file_path="input.vb",
        function_name="GetData",
        line_span="1-3",
        reconstructed_sql="SELECT 1 FROM dual",
        dynamic_conditions=[],
        connection_string="",
        index=0,
    )

    monkeypatch.setattr(migration_agent_module, "smart_chunk_vbnet", lambda *_args, **_kwargs: [chunk])
    monkeypatch.setattr(migration_agent_module, "extract_queries_from_chunks", lambda *_args, **_kwargs: [query])

    def fake_translate(self, _oracle_sql, _table_ddls="", _bind_format="npgsql"):
        return TranslationReport(
            original_sql="SELECT 1 FROM dual",
            final_sql="SELECT 1",
            is_valid=False,
            confidence=0.2,
            unsure_reasons=["Needs manual review"],
        )

    monkeypatch.setattr(MigrationAgent, "translate_sql", fake_translate)

    patch_calls = {"count": 0}

    class StubPatcher:
        def __init__(self, *args, **kwargs):
            pass

        def patch_methods(self, file_text, patch_items):
            patch_calls["count"] += 1
            return file_text, []

    monkeypatch.setattr(migration_agent_module, "VbSqlPatcher", StubPatcher)

    report = agent.migrate_file(chunk.content, "input.vb")

    assert report.queries_unsure == 1
    assert patch_calls["count"] == 0


def test_patch_reports_issue_when_method_span_cannot_be_located(monkeypatch):
    agent = MigrationAgent(api_key=None)
    agent.client = object()

    chunk = Chunk(
        index=1,
        file_path="input.vb",
        content=(
            "Public Function GetData() As DataTable\n"
            "  Dim strQuery As String = \"SELECT 1 FROM dual\"\n"
            "End Function"
        ),
        start_line=1,
        end_line=3,
    )
    query = ExtractedQuery(
        file_path="input.vb",
        function_name="GetData",
        line_span="100-120",
        reconstructed_sql="SELECT 1 FROM dual",
        dynamic_conditions=[],
        connection_string="",
        index=0,
    )

    monkeypatch.setattr(migration_agent_module, "smart_chunk_vbnet", lambda *_args, **_kwargs: [chunk])
    monkeypatch.setattr(migration_agent_module, "extract_queries_from_chunks", lambda *_args, **_kwargs: [query])

    def fake_translate(self, _oracle_sql, _table_ddls="", _bind_format="npgsql"):
        return TranslationReport(
            original_sql="SELECT 1 FROM dual",
            final_sql="SELECT 1",
            is_valid=True,
            confidence=0.95,
            warnings=[],
            errors=[],
            unsure_reasons=[],
        )

    monkeypatch.setattr(MigrationAgent, "translate_sql", fake_translate)

    report = agent.migrate_file(chunk.content, "input.vb")

    assert report.queries_translated == 1
    assert any("line span" in issue.lower() for issue in report.rewrite_issues)
