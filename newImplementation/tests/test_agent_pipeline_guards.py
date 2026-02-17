import sys
from pathlib import Path


NEW_IMPL_DIR = Path(__file__).resolve().parents[1]
if str(NEW_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(NEW_IMPL_DIR))

import agent as migration_agent_module
import deterministic
import validator
from agent import MigrationAgent, TranslationReport
from vb_extractor import Chunk, ExtractedQuery


def test_translate_sql_invalid_when_llm_needed_but_no_api_key(monkeypatch):
    agent = MigrationAgent(api_key=None, confidence_threshold=0.8)

    monkeypatch.setattr(
        migration_agent_module,
        "run_preprocess",
        lambda _sql: deterministic.TransformResult(
            sql="SELECT 1",
            confidence=0.2,
            changes=[],
            warnings=[],
            unsure_reasons=[],
        ),
    )
    monkeypatch.setattr(
        migration_agent_module,
        "run_postprocess",
        lambda _sql: deterministic.TransformResult(
            sql="SELECT 1",
            changes=[],
            warnings=[],
            confidence=1.0,
            unsure_reasons=[],
        ),
    )
    monkeypatch.setattr(
        agent.validator,
        "validate_syntax",
        lambda _sql: validator.ValidationResult(valid=True, errors=[], warnings=[]),
    )

    report = agent.translate_sql("SELECT 1")

    assert any("LLM fix needed but no API key" in w for w in report.warnings)
    assert report.is_valid is False


def test_migrate_file_skips_rewrite_when_translation_is_unsure(monkeypatch):
    agent = MigrationAgent(api_key=None)
    agent.client = object()  # bypass API key requirement for test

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
    monkeypatch.setattr(
        migration_agent_module,
        "extract_queries_from_chunks",
        lambda *_args, **_kwargs: [query],
    )

    def fake_translate(self, _oracle_sql, _table_ddls="", _bind_format="npgsql"):
        return TranslationReport(
            original_sql="SELECT 1 FROM dual",
            final_sql="SELECT 1",
            is_valid=False,
            confidence=0.2,
            unsure_reasons=["Outer join semantics require manual review"],
        )

    monkeypatch.setattr(MigrationAgent, "translate_sql", fake_translate)

    rewrite_calls = {"count": 0}

    def fake_llm_call(self, _system, _prompt, max_tokens=16000):
        rewrite_calls["count"] += 1
        return chunk.content

    monkeypatch.setattr(MigrationAgent, "_llm_call", fake_llm_call)

    report = agent.migrate_file(chunk.content, "input.vb")

    assert report.queries_unsure == 1
    assert rewrite_calls["count"] == 0
    assert report.rewritten_code == chunk.content


def test_migrate_file_aggressive_mode_forces_patch_for_unsure_query(monkeypatch):
    agent = MigrationAgent(api_key=None, safety_mode="aggressive")
    agent.client = object()  # bypass API key requirement for test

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
    monkeypatch.setattr(
        migration_agent_module,
        "extract_queries_from_chunks",
        lambda *_args, **_kwargs: [query],
    )

    def fake_translate(self, _oracle_sql, _table_ddls="", _bind_format="npgsql"):
        return TranslationReport(
            original_sql="SELECT 1 FROM dual",
            final_sql="SELECT 1",
            is_valid=False,
            confidence=0.4,
            warnings=["Outer join (+) on [T2]: FROM clause needs LEFT JOIN restructuring."],
            unsure_reasons=["Outer join (+) requires manual LEFT JOIN restructuring."],
        )

    monkeypatch.setattr(MigrationAgent, "translate_sql", fake_translate)
    monkeypatch.setattr(
        migration_agent_module,
        "compare_query_shape",
        lambda *_args, **_kwargs: {"ok": False, "issues": ["Predicate loss detected: t1.id = t2.id"]},
    )

    report = agent.migrate_file(chunk.content, "input.vb")

    assert report.queries_translated == 1
    assert report.queries_unsure == 1
    assert report.unsafe_patches == 1
    assert "SELECT 1 FROM dual" not in report.rewritten_code
    assert "SELECT 1" in report.rewritten_code


def test_migrate_file_uses_line_span_for_method_patch_targeting(monkeypatch):
    agent = MigrationAgent(api_key=None)
    agent.client = object()  # bypass API key requirement for test

    chunk1 = Chunk(
        index=1,
        file_path="input.vb",
        content=(
            "Public Function Foo() As DataTable\n"
            "  Dim strQuery As String = \"SELECT 1 FROM dual\"\n"
            "End Function"
        ),
        start_line=1,
        end_line=3,
    )
    chunk2 = Chunk(
        index=2,
        file_path="input.vb",
        content=(
            "' Mention Foo in comment only\n"
            "Public Function Bar() As DataTable\n"
            "End Function"
        ),
        start_line=4,
        end_line=6,
    )

    query = ExtractedQuery(
        file_path="input.vb",
        function_name="Foo",
        line_span="1-3",
        reconstructed_sql="SELECT 1 FROM dual",
        dynamic_conditions=[],
        connection_string="",
        index=0,
    )

    monkeypatch.setattr(
        migration_agent_module,
        "smart_chunk_vbnet",
        lambda *_args, **_kwargs: [chunk1, chunk2],
    )
    monkeypatch.setattr(
        migration_agent_module,
        "extract_queries_from_chunks",
        lambda *_args, **_kwargs: [query],
    )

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

    report = agent.migrate_file(chunk1.content + "\n" + chunk2.content, "input.vb")

    assert "SELECT 1 FROM dual" not in report.rewritten_code
    assert "SELECT 1" in report.rewritten_code
    assert "' Mention Foo in comment only" in report.rewritten_code
