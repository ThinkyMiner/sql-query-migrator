# Agent Proficiency Upgrade Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Increase Oracle-to-PostgreSQL migration correctness and reliability beyond the n8n flow by introducing language-aware extraction/patching, stronger SQL semantic guards, and fail-closed orchestration.

**Architecture:** Keep one orchestrator agent, but split internal responsibilities into (1) SQL migration tool and (2) language patch tools (VB.NET patcher + C# patcher). Preserve current deterministic SQL pipeline, add schema relationship context packing, method-aware extraction, strict patch gates, and semantic validation checks before writing output.

**Tech Stack:** Python, google-genai (Gemini), sqlglot, pglast, pytest

---

## Current Flow Issues To Fix (Confirmed)

1. C# parity is incomplete (chunking and batch mode are VB-focused).
2. Rewrite is chunk-level, so nearby non-target code can be touched.
3. No semantic join-graph equivalence guard (syntax-valid but logic-wrong risk).
4. Extraction and rewrite safety gates can be strengthened with typed work contracts.

---

### Task 1: Introduce Typed Work Contracts (Tool Boundaries)

**Files:**
- Create: `newImplementation/contracts.py`
- Modify: `newImplementation/agent.py`
- Test: `newImplementation/tests/test_contracts.py`

**Step 1: Write the failing test**

```python
from contracts import SqlWorkItem, SqlMigrationResult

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
```

**Step 2: Run test to verify it fails**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_contracts.py -v`
Expected: FAIL because `contracts.py` does not exist.

**Step 3: Write minimal implementation**

```python
@dataclass
class SqlWorkItem: ...

@dataclass
class SqlMigrationResult: ...

@dataclass
class CodePatchWorkItem: ...

@dataclass
class CodePatchResult: ...
```

**Step 4: Run test to verify it passes**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_contracts.py -v`
Expected: PASS.

**Step 5: Commit**

```bash
git add newImplementation/contracts.py newImplementation/tests/test_contracts.py newImplementation/agent.py
git commit -m "feat: add typed contracts for extraction migration and patch flow"
```

---

### Task 2: Add Schema Relationship Context Packer

**Files:**
- Create: `newImplementation/schema_context.py`
- Modify: `newImplementation/agent.py`
- Test: `newImplementation/tests/test_schema_context.py`

**Step 1: Write the failing test**

```python
from schema_context import build_schema_context

def test_schema_context_extracts_fk_edges_from_ddl():
    ddl = """
    CREATE TABLE a(id int primary key);
    CREATE TABLE b(id int primary key, a_id int references a(id));
    """
    ctx = build_schema_context(ddl)
    assert {"from_table": "b", "from_col": "a_id", "to_table": "a", "to_col": "id"} in ctx["fk_edges"]
```

**Step 2: Run test to verify it fails**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_schema_context.py -v`
Expected: FAIL because helper is missing.

**Step 3: Write minimal implementation**

```python
def build_schema_context(ddl_text: str) -> dict:
    return {
        "tables": [...],
        "columns": {...},
        "fk_edges": [...],
    }
```

**Step 4: Run test to verify it passes**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_schema_context.py -v`
Expected: PASS.

**Step 5: Commit**

```bash
git add newImplementation/schema_context.py newImplementation/tests/test_schema_context.py newImplementation/agent.py
git commit -m "feat: add schema relationship context packer for llm refinement"
```

---

### Task 3: Add Method-Aware C# Extraction Tool (SQL-Only Scope)

**Files:**
- Create: `newImplementation/cs_extractor.py`
- Modify: `newImplementation/main.py`
- Modify: `newImplementation/agent.py`
- Test: `newImplementation/tests/test_cs_extractor.py`

**Step 1: Write the failing test**

```python
from cs_extractor import smart_chunk_csharp, extract_csharp_queries

def test_csharp_chunking_respects_method_boundaries():
    code = "public string A(){...}\npublic string B(){...}"
    chunks = smart_chunk_csharp(code, "x.cs", max_lines=3)
    assert chunks
```

**Step 2: Run test to verify it fails**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_cs_extractor.py -v`
Expected: FAIL because C# extractor is missing.

**Step 3: Write minimal implementation**

```python
def smart_chunk_csharp(...): ...

def extract_csharp_queries(...):
    # same output contract as VB extractor
    return list[SqlWorkItem]
```

**Step 4: Run test to verify it passes**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_cs_extractor.py -v`
Expected: PASS.

**Step 5: Commit**

```bash
git add newImplementation/cs_extractor.py newImplementation/tests/test_cs_extractor.py newImplementation/main.py newImplementation/agent.py
git commit -m "feat: add method-aware csharp sql extraction with shared contracts"
```

---

### Task 4: Split Rewrite Into Language Patch Tools With Strict Gates

**Files:**
- Create: `newImplementation/vb_sql_patcher.py`
- Create: `newImplementation/cs_sql_patcher.py`
- Modify: `newImplementation/agent.py`
- Test: `newImplementation/tests/test_patch_gates.py`

**Step 1: Write the failing test**

```python
def test_unsure_sql_never_reaches_patcher():
    # orchestrator receives unsure migration result
    # assert no patch attempt for that method
    ...
```

**Step 2: Run test to verify it fails**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_patch_gates.py -v`
Expected: FAIL due to missing patch tool and gate behavior.

**Step 3: Write minimal implementation**

```python
class VbSqlPatcher:
    def patch_methods(self, file_text, patch_items): ...

class CsSqlPatcher:
    def patch_methods(self, file_text, patch_items): ...
```

Gate rules in orchestrator:
- skip patch for `unsure_reasons != []`
- skip patch if method span cannot be located exactly
- skip patch if post-patch validators fail

**Step 4: Run test to verify it passes**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_patch_gates.py -v`
Expected: PASS.

**Step 5: Commit**

```bash
git add newImplementation/vb_sql_patcher.py newImplementation/cs_sql_patcher.py newImplementation/tests/test_patch_gates.py newImplementation/agent.py
git commit -m "feat: add language-specific sql patch tools with fail-closed gates"
```

---

### Task 5: Add SQL Semantic Guard Checks (Join/Filter Preservation)

**Files:**
- Create: `newImplementation/semantic_guard.py`
- Modify: `newImplementation/agent.py`
- Test: `newImplementation/tests/test_semantic_guard.py`

**Step 1: Write the failing test**

```python
from semantic_guard import compare_query_shape

def test_semantic_guard_flags_missing_join_predicate():
    oracle = "select * from a join b on a.id=b.a_id"
    pg = "select * from a join b on true"
    result = compare_query_shape(oracle, pg)
    assert result["ok"] is False
```

**Step 2: Run test to verify it fails**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_semantic_guard.py -v`
Expected: FAIL because guard module does not exist.

**Step 3: Write minimal implementation**

```python
def compare_query_shape(oracle_sql: str, pg_sql: str) -> dict:
    # use sqlglot AST to compare tables, join keys, and predicates at coarse level
    return {"ok": bool, "issues": list[str]}
```

**Step 4: Run test to verify it passes**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_semantic_guard.py -v`
Expected: PASS.

**Step 5: Commit**

```bash
git add newImplementation/semantic_guard.py newImplementation/tests/test_semantic_guard.py newImplementation/agent.py
git commit -m "feat: add semantic sql guard for join and filter preservation"
```

---

### Task 6: End-to-End Proficiency Regression Suite + Documentation

**Files:**
- Create: `newImplementation/tests/test_end_to_end_proficiency.py`
- Modify: `docs/migrator-architecture.md`
- Modify: `docs/migrator-architecture.tex`

**Step 1: Write the failing test**

```python
def test_vb_and_cs_pipeline_fail_closed_on_unsafe_translation():
    # run orchestrator on mixed .vb/.cs fixtures
    # assert unsure paths are reported and not patched
    ...
```

**Step 2: Run test to verify it fails**

Run: `.venv-newimpl/bin/python -m pytest newImplementation/tests/test_end_to_end_proficiency.py -v`
Expected: FAIL before orchestration updates are complete.

**Step 3: Write minimal implementation/docs wiring**

- finalize orchestrator route-by-language
- include schema context in Gemini refinement prompts
- update docs with final tool boundaries and safety gates

**Step 4: Run test to verify it passes**

Run:
- `.venv-newimpl/bin/python -m pytest newImplementation/tests -q`
- `.venv-newimpl/bin/python newImplementation/main.py translate --input /tmp/smoke.sql --no-llm --bind-format npgsql`

Expected:
- all new tests pass
- CLI smoke succeeds

**Step 5: Commit**

```bash
git add newImplementation/tests/test_end_to_end_proficiency.py docs/migrator-architecture.md docs/migrator-architecture.tex newImplementation/agent.py newImplementation/main.py
 git commit -m "test: add end-to-end proficiency suite and finalize flow docs"
```

---

## Verification Checklist (Must Pass Before Completion)

1. `.venv-newimpl/bin/python -m pytest newImplementation/tests -q`
2. `.venv-newimpl/bin/python newImplementation/main.py translate --input <oracle.sql> --no-llm`
3. `.venv-newimpl/bin/python newImplementation/main.py migrate --input <sample.vb> --api-key $GEMINI_API_KEY`
4. `.venv-newimpl/bin/python newImplementation/main.py batch --input <sample-dir> --api-key $GEMINI_API_KEY`
5. Confirm fail-closed behavior:
   - UNSURE SQL never patched
   - missing method span never patched
   - semantic guard failures reported and blocked

---

## Performance/Proficiency Metrics To Track

1. Extraction precision (valid SQL work items / extracted work items)
2. Translation validity rate (`is_valid == True`)
3. UNSURE rate (lower is better, but only with stable correctness)
4. Patch safety rate (patched methods with zero validator issues)
5. Semantic guard pass rate

Target direction:
- Increase validity and safety rates.
- Decrease false-positive extraction and unsafe patch attempts.

---

Plan complete and saved to `docs/plans/2026-02-13-agent-proficiency-flow-plan.md`. Two execution options:

**1. Subagent-Driven (this session)** - I dispatch fresh subagent per task, review between tasks, fast iteration

**2. Parallel Session (separate)** - Open new session with executing-plans, batch execution with checkpoints

Which approach?
