# Oracle to PostgreSQL Migrator Architecture

## Index

- [1) Purpose and Scope](#sec-1-purpose-and-scope)
- [2) What Is Used in This Migrator](#sec-2-what-is-used-in-this-migrator)
- [3) High-Level System View](#sec-3-high-level-system-view)
- [4) Component Map](#sec-4-component-map)
- [5) Exact Flow by CLI Mode](#sec-5-exact-flow-by-cli-mode)
- [5.1 translate (standalone SQL)](#sec-51-translate-standalone-sql)
- [5.2 migrate (full VB.NET or C# file)](#sec-52-migrate-full-vbnet-file)
- [5.3 batch](#sec-53-batch)
- [5.4 extract](#sec-54-extract)
- [5.5 validate](#sec-55-validate)
- [6) Translation Pipeline Internals](#sec-6-translation-pipeline-internals)
- [6.1 Deterministic Preprocess](#sec-61-deterministic-preprocess)
- [6.2 sqlglot Transpile](#sec-62-sqlglot-transpile)
- [6.3 Deterministic Postprocess](#sec-63-deterministic-postprocess)
- [6.4 Validation and LLM Refinement](#sec-64-validation-and-llm-refinement)
- [6.5 Bind Variable Strategy](#sec-65-bind-variable-strategy)
- [7) Context Preservation (Tables and Relationships)](#sec-7-context-preservation-tables-and-relationships)
- [8) How This Is Better Than the n8n Workflow](#sec-8-how-this-is-better-than-the-n8n-workflow)
- [8.1 n8n Node Parity Map](#sec-81-n8n-node-parity-map)
- [8.2 Quality Improvements over n8n](#sec-82-quality-improvements-over-n8n)
- [9) Error Handling and Safety Model](#sec-9-error-handling-and-safety-model)
- [10) Runtime Artifacts and Outputs](#sec-10-runtime-artifacts-and-outputs)
- [11) Dependencies and Environment](#sec-11-dependencies-and-environment)
- [12) Recommended Next Upgrades (for maximum correctness)](#sec-12-recommended-next-upgrades-for-maximum-correctness)

<a id="sec-1-purpose-and-scope"></a>
## 1) Purpose and Scope

This document describes the architecture of the Python migrator in `newImplementation/` and how it replaces the n8n workflow defined in `/Users/kartik/Downloads/Oracle to PG.json`.

Primary goal:
- Migrate Oracle SQL used inside VB.NET data-access code to PostgreSQL with high correctness and low risk.

Non-goals:
- Google Drive, Google Sheets, or Google Docs automation from the n8n workflow.
- Generic code modernization unrelated to SQL migration.

<a id="sec-2-what-is-used-in-this-migrator"></a>
## 2) What Is Used in This Migrator

Core runtime:
- Python (CLI + pipeline orchestration)
- Gemini API (`GEMINI_API_KEY`) via `google-genai`

SQL conversion and validation:
- `sqlglot` for Oracle-to-PostgreSQL transpilation
- `pglast` for PostgreSQL syntax parsing/validation
- Deterministic regex and parser-based transforms for Oracle constructs

Code migration pipeline:
- Method-aware deterministic chunking for VB.NET and C#
- LLM extraction of dynamic SQL into typed work contracts (`SqlWorkItem`)
- Strict method-scoped SQL patching (`VbSqlPatcher`, `CsSqlPatcher`) with fail-closed gates
- Output validators and rewrite issue reporting to prevent unsafe writes

Testing:
- `pytest` regression tests under `newImplementation/tests/`

<a id="sec-3-high-level-system-view"></a>
## 3) High-Level System View

```mermaid
flowchart TD
    A["Input: .vb/.cs files, optional DDL, GEMINI_API_KEY"] --> B["Language-aware chunking (VB/C# methods)"]
    B --> C["Gemini SQL extraction per chunk"]
    C --> D["Deterministic extraction scope filters"]
    D --> E["Typed SQL work items (SqlWorkItem)"]
    E --> F["SQL Migration Tool"]
    F --> F1["Deterministic preprocess"]
    F1 --> F2["sqlglot oracle -> postgres"]
    F2 --> F3["Deterministic postprocess"]
    F3 --> F4["pglast + remnant scan"]
    F4 --> F5{"Needs LLM refinement?"}
    F5 -- Yes --> F6["Gemini fix rounds with DDL + schema graph context"]
    F5 -- No --> F7["Bind formatting"]
    F6 --> F7
    F7 --> F8{"Semantic guard + UNSURE gates pass?"}
    F8 -- No --> G["Skip patch (fail closed)"]
    F8 -- Yes --> H["Code Patch Tool (VB/C# method patchers)"]
    H --> H1{"Exact method span + post-patch checks pass?"}
    H1 -- No --> G
    H1 -- Yes --> I["Write patched output"]
    G --> I
    I --> J["Final validators + mapping report"]
    J --> K["Outputs: rewritten file + report + warnings/errors"]
```

<a id="sec-4-component-map"></a>
## 4) Component Map

- `newImplementation/main.py`
  - CLI commands: `translate`, `migrate`, `batch`, `extract`, `validate`
  - Parser defaults now use `GEMINI_API_KEY` and `GEMINI_MODEL`

- `newImplementation/agent.py`
  - Main orchestrator (`MigrationAgent`)
  - Gemini provider wrapper (`_GeminiSdkProvider`)
  - Per-query translation and full-file migration flow
  - Semantic guard + UNSURE gating to prevent unsafe rewrites
  - Language-routed patching (VB.NET vs C#)

- `newImplementation/contracts.py`
  - Typed orchestration contracts:
    - `SqlWorkItem`
    - `SqlMigrationResult`
    - `CodePatchWorkItem`
    - `CodePatchResult`

- `newImplementation/vb_extractor.py`
  - VB Function/Sub-aware chunking (`smart_chunk_vbnet`)
  - LLM extraction prompt and parser
  - Deterministic scope enforcement:
    - Allowed connection strings
    - SQL execution method checks
    - Skip already-postgres execution calls

- `newImplementation/cs_extractor.py`
  - C# method-aware chunking (`smart_chunk_csharp`)
  - LLM extraction into `SqlWorkItem` contracts
  - Deterministic scope enforcement aligned with VB extraction rules

- `newImplementation/deterministic.py`
  - Oracle deterministic transforms (before/after sqlglot)
  - Bind variable normalization/conversion
  - Confidence scoring + UNSURE reasons

- `newImplementation/schema_context.py`
  - DDL parser that builds compact schema relationship context (tables, columns, FK edges)
  - Injected into Gemini refinement prompts

- `newImplementation/validator.py`
  - PostgreSQL syntax validation (`pglast`)
  - Oracle remnant detection
  - VB.NET output validation checks

- `newImplementation/semantic_guard.py`
  - Coarse semantic query-shape checks
  - Join/predicate preservation gate before code patching

- `newImplementation/vb_sql_patcher.py`
  - VB.NET method-level SQL patching with fail-closed checks
  - Optional method-scoped LLM fallback only when direct patch cannot apply

- `newImplementation/cs_sql_patcher.py`
  - C# method-level SQL patching with fail-closed checks

<a id="sec-5-exact-flow-by-cli-mode"></a>
## 5) Exact Flow by CLI Mode

<a id="sec-51-translate-standalone-sql"></a>
## 5.1 `translate` (standalone SQL)

Input:
- Oracle SQL file
- Optional DDL file
- Optional Gemini key/model

Flow:
1. Read SQL.
2. Run deterministic preprocess.
3. Run `sqlglot` transpile.
4. Run deterministic postprocess.
5. Run `pglast` validation + Oracle remnant scan.
6. If needed and API key exists: run Gemini fix rounds.
7. Convert binds to requested format (`npgsql` default).
8. Set `is_valid` only if:
   - syntax valid,
   - no UNSURE reasons,
   - no blocking warnings.
9. Save output SQL + optional JSON report.

Output:
- `<input>_pg.sql` by default

<a id="sec-52-migrate-full-vbnet-file"></a>
## 5.2 `migrate` (full VB.NET or C# file)

Input:
- `.vb` or `.cs` file
- Optional DDL file
- Required Gemini key

Flow:
1. Route by language and chunk without splitting methods (`smart_chunk_vbnet` or `smart_chunk_csharp`).
2. Extract Oracle queries per chunk with Gemini.
3. Enforce extraction scope in code:
   - skip disallowed connection strings,
   - skip unsupported execution patterns,
   - keep SELECT/WITH only.
4. Convert extracted data into typed `SqlWorkItem` contracts.
5. Translate each extracted query through the SQL translation pipeline.
6. Run semantic guard checks (join/predicate preservation) before allowing code patch.
7. If translation is UNSURE or semantic guard fails, skip patch for that method (safe skip).
8. For safe translations only, patch exact target methods via language-specific patcher:
   - `VbSqlPatcher` for VB.NET
   - `CsSqlPatcher` for C#
9. Fail closed if method span cannot be located exactly or post-patch checks fail.
10. Validate final VB.NET output (VB path) and emit rewritten code + mapping report.

Outputs:
- `<input>_pg.vb` or `<input>_pg.cs`
- `<input>_pg_mappings.json`

<a id="sec-53-batch"></a>
## 5.3 `batch`

Input:
- Directory of `.vb` and `.cs` files
- Required Gemini key
- Optional DDL file and bind format

Flow:
1. Discover all `.vb` and `.cs` recursively.
2. Run `migrate_file` per file.
3. Preserve directory structure in output.
4. Aggregate summary counters.

Output:
- `<input>_pg/` directory by default

<a id="sec-54-extract"></a>
## 5.4 `extract`

Input:
- `.vb` or `.cs` file
- Required Gemini key

Flow:
1. Route by language and chunk file.
2. Call Gemini extraction for each chunk.
3. Parse and emit structured extracted queries.

Output:
- `<input>_queries.json`

<a id="sec-55-validate"></a>
## 5.5 `validate`

Input:
- PostgreSQL SQL file

Flow:
1. Parse with `pglast`.
2. Print syntax status and warnings.

<a id="sec-6-translation-pipeline-internals"></a>
## 6) Translation Pipeline Internals

<a id="sec-61-deterministic-preprocess"></a>
## 6.1 Deterministic Preprocess

Applied before `sqlglot`:
- Oracle `(+)` markers handling + warning
- ROWNUM conversions
- `SYSDATE +/- N`
- `ADD_MONTHS`
- `MONTHS_BETWEEN`
- sequences (`NEXTVAL`, `CURRVAL`)
- `WM_CONCAT`
- `XMLAGG/XMLELEMENT` pattern conversion
- `INSTR` basic conversion
- empty-string-vs-NULL risk scan
- confidence scoring for high-risk constructs (`CONNECT BY`, `MERGE`, `DBMS_`, etc.)

Important hardening:
- Nested function argument-safe parsing for `ADD_MONTHS` and `MONTHS_BETWEEN` (not naive regex only).

<a id="sec-62-sqlglot-transpile"></a>
## 6.2 `sqlglot` Transpile

- Main dialect conversion pass: Oracle -> PostgreSQL.
- If it fails, pipeline keeps working with warnings and lower confidence.

<a id="sec-63-deterministic-postprocess"></a>
## 6.3 Deterministic Postprocess

After `sqlglot`:
- normalize `DATE_TRUNC` tokens (`DD`/`MM`/`YYYY` -> `day`/`month`/`year`)
- remove `FROM DUAL`
- detect leftover ROWNUM/NVL2 issues

<a id="sec-64-validation-and-llm-refinement"></a>
## 6.4 Validation and LLM Refinement

- `pglast` checks syntax.
- Oracle remnants are scanned even when syntax is valid.
- Gemini refinement is triggered when:
  - syntax invalid, or
  - confidence below threshold, or
  - warnings above threshold.
- Refinement prompts include compact schema relationship context derived from DDL (`schema_context.py`).
- If refinement is needed but no API key is present:
  - explicit warning + UNSURE reason,
  - translation not marked valid.

<a id="sec-65-bind-variable-strategy"></a>
## 6.5 Bind Variable Strategy

Internal normalization:
- `:PARAM`, `@PARAM`, `%(PARAM)s` -> canonical `%(PARAM)s`

Output formatting:
- `npgsql` -> `@PARAM`
- `dollar` -> `$1`, `$2`, ...
- `colon` -> `:PARAM`
- `psycopg2` -> `%(PARAM)s`

This prevents runtime mismatches between parser validation and emitted SQL.

<a id="sec-7-context-preservation-tables-and-relationships"></a>
## 7) Context Preservation (Tables and Relationships)

Your key concern is avoiding context loss that can break SQL logic. Current protections:

1. DDL context passthrough:
- DDL is accepted at translation/migration entry and passed into LLM correction prompts.
- A compact schema graph (tables/columns/FK edges) is parsed from DDL and injected into refinement prompts.

2. Deterministic first:
- Common Oracle constructs are converted deterministically before LLM, reducing ambiguity.

3. UNSURE safety gate:
- If confidence/context is insufficient, the system prefers UNSURE over forced conversion.

4. Rewrite gating:
- UNSURE queries are not injected into VB.NET rewrite output.

5. Chunk targeting by line span:
- Prevents patching wrong method due to name collisions.

6. Post-translation validation:
- Syntax + remnant checks catch obvious regressions.

7. Semantic guard:
- Join and predicate shape are compared between Oracle and PG before patching.

Current limitation:
- Semantic guard is coarse and AST-shape based; it is not a full relational equivalence prover.
- VB method patching can still require LLM fallback for complex dynamic SQL construction.
- `VBNetOutputValidator` is still VB-specific; C# output validation is currently patch-gate based.

<a id="sec-8-how-this-is-better-than-the-n8n-workflow"></a>
## 8) How This Is Better Than the n8n Workflow

The n8n flow had strong intent, but much correctness depended on prompt compliance and intermediate JSON glue nodes.

<a id="sec-81-n8n-node-parity-map"></a>
### 8.1 n8n Node Parity Map

- `Smart Chunking` node -> `smart_chunk_vbnet()`
- `Fetch Ora Queries` agent -> `extract_queries_from_chunks()` / `extract_csharp_queries()` + deterministic filters
- JSON cleanup/merge/index function nodes -> direct structured dataclasses/lists in Python
- `Ora to PG` agent -> deterministic+`sqlglot`+validator+Gemini+schema-context+semantic-guard pipeline
- `Code Changes (Ora to PG)` agent -> method-scoped patch tools (`VbSqlPatcher`, `CsSqlPatcher`)
- `If/Merge/Loop` control nodes -> explicit Python control flow and safety gates

<a id="sec-82-quality-improvements-over-n8n"></a>
### 8.2 Quality Improvements over n8n

1. Code-enforced scope (not prompt-only):
- extraction connection-string and execution-method filtering is enforced in Python.

2. Deterministic + parser-backed conversion:
- not pure LLM translation; uses `sqlglot` and `pglast`.

3. Safer failure behavior:
- UNSURE queries are skipped from rewrite instead of being injected as strings.

4. Stronger context-safe patching:
- method-level line-span gates + exact-span checks prevent accidental cross-method rewrites.

5. Stronger bind correctness:
- supports Oracle, psycopg2, Npgsql, and dollar format from one normalization path.

6. More robust Oracle function parsing:
- nested argument handling for key date functions.

7. Batch consistency:
- DDL and bind-format now flow through batch mode too.

8. Regression test coverage:
- critical bug fixes are guarded by tests in `newImplementation/tests/`.

9. C# migration parity:
- method-aware extraction, patching, and batch discovery now support `.cs` as first-class input.

<a id="sec-9-error-handling-and-safety-model"></a>
## 9) Error Handling and Safety Model

Principle:
- Never silently claim success when semantic risk remains.

Mechanisms:
- confidence scoring
- warning severity gates
- UNSURE reason tracking
- rewrite skipping on unsafe translations
- semantic guard (join/predicate shape preservation)
- strict method patch gates (exact span + post-patch checks)
- final validation and rewrite issue reporting

<a id="sec-10-runtime-artifacts-and-outputs"></a>
## 10) Runtime Artifacts and Outputs

Typical migration outputs:
- rewritten source file (`*_pg.vb` or `*_pg.cs`)
- SQL mapping report (`*_mappings.json`)
- console summary with translated/unsure counts and rewrite issues

Typical translation report fields:
- `is_valid`, `confidence`, `used_llm`, `llm_fix_rounds`
- deterministic `changes`
- `warnings`, `errors`, `unsure`
- `bind_params`, timings

<a id="sec-11-dependencies-and-environment"></a>
## 11) Dependencies and Environment

`newImplementation/requirements.txt`:
- `google-genai`
- `sqlglot`
- `pglast`
- `pytest`

Environment variables:
- `GEMINI_API_KEY` (required for migrate/extract and LLM refinement)
- `GEMINI_MODEL` (optional, default `gemini-1.5-pro`)

<a id="sec-12-recommended-next-upgrades-for-maximum-correctness"></a>
## 12) Recommended Next Upgrades (for maximum correctness)

1. Stronger semantic equivalence checks:
- Extend from coarse AST shape checks to alias-aware join graph and filter equivalence.

2. Variant-level validation:
- Expand and validate dynamic branch combinations, not only base SQL.

3. C# output validator:
- Add C#-specific post-patch validator parity with VB final validation.

4. Optional result-set diff harness:
- For high-value queries, run Oracle vs PG on sample fixtures and diff outputs.

These are the highest-impact next steps to push correctness beyond the current implementation.
