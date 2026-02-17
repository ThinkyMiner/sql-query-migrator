# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Purpose

Oracle-to-PostgreSQL migration tool that extracts SQL from VB.NET/C# source files and migrates it to PostgreSQL with high correctness. Uses deterministic transforms, sqlglot transpilation, and optional LLM refinement with fail-closed safety gates.

## Two Implementations

1. **Root directory** (`agent.py`, `gemini_client.py`, etc.): Deprecated original pipeline
2. **`newImplementation/`**: Current production implementation

**Always work in `newImplementation/` unless explicitly instructed otherwise.**

## Development Commands

```bash
# Setup
python3 -m venv .venv && source .venv/bin/activate
pip install -r newImplementation/requirements.txt
cp .env.example .env  # Then add GEMINI_API_KEY

# Tests
pytest newImplementation/tests/                                                    # All tests
pytest newImplementation/tests/test_agent_pipeline_guards.py                       # Specific file
pytest newImplementation/tests/test_end_to_end_proficiency.py::test_vb_migration_proficiency  # Specific test
pytest -v newImplementation/tests/                                                 # Verbose

# CLI (run from repository root)
python newImplementation/main.py translate --input query.sql --api-key $GEMINI_API_KEY
python newImplementation/main.py migrate --input file.vb --api-key $GEMINI_API_KEY
python newImplementation/main.py batch --input ./src/ --api-key $GEMINI_API_KEY
python newImplementation/main.py extract --input file.vb --api-key $GEMINI_API_KEY
python newImplementation/main.py validate --input output.sql

# Common flags: --ddl schema.sql, --bind-format npgsql|psycopg2|dollar|colon,
#               --output path, --no-llm (translate only)
```

Environment variables: `GEMINI_API_KEY` (required for LLM features), `GEMINI_MODEL` (optional, default: `gemini-2.5-pro`).

## Architecture Overview

### Pipeline Flow

```
Input (.vb/.cs)
  → Language-aware chunking (method-level)
  → Gemini SQL extraction per chunk
  → Deterministic scope filters (connection strings, execution patterns)
  → Typed SqlWorkItem contracts
  → SQL Translation Pipeline:
      - Deterministic preprocess (Oracle constructs)
      - sqlglot oracle→postgres transpile
      - Deterministic postprocess
      - pglast syntax validation + Oracle remnant scan
      - Optional Gemini refinement (with DDL schema context)
      - Bind variable formatting
  → Semantic guard checks (join/predicate preservation)
  → UNSURE gate (blocks patch if unsafe)
  → Language-specific method patcher (VbSqlPatcher/CsSqlPatcher)
  → Final validators
  → Output rewritten file + mappings report
```

### Key Components (all in `newImplementation/`)

- **`main.py`**: CLI entry point with 5 commands (translate, migrate, batch, extract, validate)
- **`agent.py`**: MigrationAgent orchestrator, translation pipeline, Gemini provider wrapper
- **`contracts.py`**: Typed data contracts (SqlWorkItem, SqlMigrationResult, CodePatchWorkItem, CodePatchResult)
- **`vb_extractor.py`** / **`cs_extractor.py`**: Method-aware chunking and LLM extraction with deterministic scope enforcement
- **`deterministic.py`**: Oracle-specific transforms (ROWNUM, ADD_MONTHS, SYSDATE, sequences, etc.), confidence scoring
- **`schema_context.py`**: DDL parser that builds compact table/column/FK relationship context for LLM prompts
- **`validator.py`**: PostgreSQL syntax validation (pglast), Oracle remnant detection, VB.NET output validation
- **`semantic_guard.py`**: Query-shape comparison (join/predicate preservation checks)
- **`vb_sql_patcher.py`** / **`cs_sql_patcher.py`**: Method-level SQL patching with exact-span location and fail-closed gates

### Safety Model

**Fail-closed principle**: Never silently claim success when semantic risk remains.

1. **UNSURE gating**: Low-confidence or unresolved warnings → marked UNSURE, skipped from code patching
2. **Semantic guard**: Join/predicate shape comparison before allowing patch
3. **Exact method span matching**: Patchers require exact line-span match to prevent cross-method rewrites
4. **Deterministic scope enforcement**: Connection string and SQL execution method filtering enforced in code, not prompt-only
5. **Post-patch validation**: Final validators run before output write
6. **Confidence scoring**: High-risk constructs (CONNECT BY, MERGE, DBMS_*, etc.) lower confidence

### Key Design Decisions

- **Deterministic-first**: Common Oracle constructs converted via regex/sqlglot before LLM. LLM is refinement layer, not primary translator.
- **Parser-backed**: sqlglot (transpile) and pglast (validation), not pure text generation
- **Bind variable strategy**: Internal canonical format `%(PARAM)s`, output formatting per target driver (Npgsql `@PARAM`, psycopg2 `%(PARAM)s`, dollar `$1`, colon `:PARAM`)
- **VB.NET/C# parity**: Extractors and patchers have parallel implementations sharing the same contracts and pipeline

## Critical Patterns for Modifications

### Adding New Oracle Constructs

1. Add deterministic transform to `deterministic.py` (preprocess or postprocess)
2. Add regression test in `newImplementation/tests/test_deterministic_and_extractor.py`
3. If complex, add confidence penalty in `_score_confidence()`
4. Update UNSURE reasons if construct cannot be safely translated

### Modifying Extraction Logic

- Extraction scope rules (connection strings, execution methods) are **code-enforced** in extractors
- Do not rely on prompts alone for safety-critical filtering
- Update both `vb_extractor.py` and `cs_extractor.py` for parity
- Add test cases in `test_cs_extractor.py` or `test_deterministic_and_extractor.py`

### Modifying Patching Logic

- Patchers must verify exact method span before applying changes
- Post-patch checks must pass (syntax validation, remnant scan)
- Never patch methods marked UNSURE
- Add test cases in `test_patch_gates.py`

## Test Structure

- **`test_end_to_end_proficiency.py`**: Full migration flow (mocks LLM, asserts query counts)
- **`test_agent_pipeline_guards.py`**: UNSURE gating and semantic guard verification
- **`test_patch_gates.py`**: Method-level patching safety
- **`test_deterministic_and_extractor.py`**: Deterministic Oracle transforms
- **`test_cs_extractor.py`**: C# extraction
- **`test_semantic_guard.py`**, **`test_schema_context.py`**, **`test_contracts.py`**: Component tests

## Known Limitations

1. Semantic guard is coarse AST-shape based (not full relational equivalence)
2. Dynamic SQL branch combinations not exhaustively validated
3. C# output validation is patch-gate based (no final C#-specific validator yet)
4. No result-set diff harness for high-value queries
5. All-or-nothing migration per method (no incremental/hybrid mode)

See `docs/migration-improvements.md` for the detailed improvement roadmap and `docs/migrator-architecture.md` for full architectural documentation.
