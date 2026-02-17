"""Core orchestrator for Oracle->PostgreSQL migration in newImplementation/.

Pipeline:
1. Extract SQL work items from VB.NET/C# source.
2. Translate each query with deterministic transforms, sqlglot, validator, and optional Gemini refinement.
3. Apply semantic guard checks before any code patch.
4. Patch only exact method spans with language-specific patchers (fail closed on unsafe cases).
5. Run final validators and return a structured migration report.
"""

import json
import re
import time
import sqlglot
from dataclasses import dataclass, field

from contracts import CodePatchWorkItem, SqlWorkItem
from deterministic import run_preprocess, run_postprocess, BindVariableMapper
from schema_context import build_schema_context
from semantic_guard import compare_query_shape
from validator import PGValidator, VBNetOutputValidator
from cs_sql_patcher import CsSqlPatcher
from vb_sql_patcher import VbSqlPatcher
from cs_extractor import smart_chunk_csharp, extract_csharp_queries
from vb_extractor import (
    smart_chunk_vbnet,
    extract_queries_from_chunks,
)

_SAFETY_MODES = {"strict", "balanced", "aggressive"}
_OUTER_JOIN_LEFT_RE = re.compile(r"(\w+(?:\.\w+)?)\s*\(\+\)\s*=\s*(\w+(?:\.\w+)?)", re.I)
_OUTER_JOIN_RIGHT_RE = re.compile(r"(\w+(?:\.\w+)?)\s*=\s*(\w+(?:\.\w+)?)\s*\(\+\)", re.I)


class _GeminiSdkProvider:
    """Thin wrapper around google-genai so tests can stub this dependency cleanly."""

    def __init__(self, api_key: str, model: str):
        try:
            from google import genai
        except Exception as exc:
            raise RuntimeError(
                "google-genai is required for LLM reasoning. Install with `pip install google-genai`."
            ) from exc

        self._genai = genai
        self._client = genai.Client(api_key=api_key)
        self._model = model

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int,
        temperature: float,
    ) -> str:
        config = None
        if hasattr(self._genai, "types"):
            config = self._genai.types.GenerateContentConfig(
                system_instruction=system_prompt,
                max_output_tokens=max_output_tokens,
                temperature=temperature,
            )

        response = self._client.models.generate_content(
            model=self._model,
            contents=user_prompt,
            config=config,
        )
        # Some SDK responses expose `.text` but set it to None; recover text from candidate parts.
        response_text = getattr(response, "text", None)
        if isinstance(response_text, str) and response_text.strip():
            return response_text

        candidates = getattr(response, "candidates", None) or []
        for candidate in candidates:
            content = getattr(candidate, "content", None)
            parts = getattr(content, "parts", None) or []
            part_texts = [getattr(part, "text", "") for part in parts if getattr(part, "text", "")]
            if part_texts:
                return "\n".join(part_texts)

        if response_text is None:
            return ""
        return str(response_text)


@dataclass
class TranslationReport:
    original_sql: str
    final_sql: str
    is_valid: bool
    confidence: float
    used_llm: bool = False
    llm_fix_rounds: int = 0
    changes: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    unsure_reasons: list[str] = field(default_factory=list)
    timing_ms: dict = field(default_factory=dict)
    bind_params: list[str] = field(default_factory=list)


@dataclass
class FullMigrationReport:
    """Report for a complete file migration (extract + translate + rewrite)."""
    file_path: str
    queries_found: int = 0
    queries_translated: int = 0
    queries_unsure: int = 0
    unsafe_patches: int = 0
    rewrite_issues: list[str] = field(default_factory=list)
    translation_reports: list[TranslationReport] = field(default_factory=list)
    original_code: str = ""
    rewritten_code: str = ""
    timing_ms: dict = field(default_factory=dict)


class MigrationAgent:
    """
    Complete Oracle→PostgreSQL migration agent.
    Handles: VB.NET parsing → SQL extraction → translation → code rewriting.
    """

    def __init__(
        self,
        api_key: str = None,
        model: str = "gemini-2.5-pro",
        max_llm_rounds: int = 3,
        confidence_threshold: float = 0.8,
        safety_mode: str = "strict",
    ):
        resolved_safety_mode = (safety_mode or "strict").strip().lower()
        if resolved_safety_mode not in _SAFETY_MODES:
            raise ValueError(
                f"Unsupported safety_mode='{safety_mode}'. "
                f"Use one of: {', '.join(sorted(_SAFETY_MODES))}."
            )
        self.api_key = api_key
        self.model = model
        self.max_llm_rounds = max_llm_rounds
        self.confidence_threshold = confidence_threshold
        self.safety_mode = resolved_safety_mode
        self.validator = PGValidator()
        self.bind_mapper = BindVariableMapper()

        self.client = None
        if api_key:
            self.client = _GeminiSdkProvider(api_key=api_key, model=model)

    def _llm_call(self, system_prompt: str, user_prompt: str, max_tokens: int = 16000) -> str:
        """Make an LLM call. Returns response text."""
        if not self.client:
            raise RuntimeError("LLM call needed but no API key provided")
        return self.client.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_output_tokens=max_tokens,
            temperature=0.2,
        )

    def _llm_extract_call(self, system_prompt: str, user_prompt: str, max_tokens: int = 20000) -> str:
        """
        Extraction-specific LLM call path.
        Uses lower temperature and simple retries for better JSON stability.
        """
        if not self.client:
            raise RuntimeError("LLM call needed but no API key provided")

        last_response = ""
        for _ in range(3):
            response = self.client.generate(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                max_output_tokens=max_tokens,
                temperature=0.0,
            )
            last_response = response or ""
            if last_response.strip():
                return last_response
        return last_response

    @staticmethod
    def _infer_language(file_path: str) -> str:
        lowered = (file_path or "").lower()
        if lowered.endswith(".cs"):
            return "cs"
        return "vb"

    @staticmethod
    def _is_blocking_warning(warning: str) -> bool:
        blocking_markers = (
            "Oracle remnant:",
            "needs LEFT JOIN restructuring",
            "ROWNUM ref(s) remain",
            "couldn't auto-convert",
            "LLM fix needed but no API key",
            "manual review needed",
        )
        return any(marker in warning for marker in blocking_markers)

    @staticmethod
    def _is_join_related_issue(text: str) -> bool:
        lowered = (text or "").lower()
        join_markers = (
            "(+)",
            "outer join",
            "left join",
            "join count",
            "predicate loss detected",
            "semantic guard failed",
        )
        return any(marker in lowered for marker in join_markers)

    @staticmethod
    def _table_name_from_column(ref: str) -> str:
        if not ref:
            return ""
        return ref.split(".")[0].strip()

    def _build_outer_join_context(self, oracle_sql: str) -> str:
        pairs: list[str] = []
        seen: set[str] = set()

        for match in _OUTER_JOIN_LEFT_RE.finditer(oracle_sql or ""):
            optional_col, required_col = match.group(1), match.group(2)
            optional_table = self._table_name_from_column(optional_col)
            required_table = self._table_name_from_column(required_col)
            row = (
                f"- OPTIONAL table `{optional_table}` joined to REQUIRED table `{required_table}` "
                f"via `{optional_col} = {required_col}`"
            )
            if row not in seen:
                seen.add(row)
                pairs.append(row)

        for match in _OUTER_JOIN_RIGHT_RE.finditer(oracle_sql or ""):
            required_col, optional_col = match.group(1), match.group(2)
            optional_table = self._table_name_from_column(optional_col)
            required_table = self._table_name_from_column(required_col)
            row = (
                f"- OPTIONAL table `{optional_table}` joined to REQUIRED table `{required_table}` "
                f"via `{required_col} = {optional_col}`"
            )
            if row not in seen:
                seen.add(row)
                pairs.append(row)

        if not pairs:
            return ""

        capped = "\n".join(pairs[:20])
        return (
            "ORACLE (+) JOIN HINTS (derived from source predicates):\n"
            f"{capped}\n"
            "Rewrite each to explicit ANSI JOIN with predicates in ON clauses.\n"
        )

    def _should_force_patch(
        self,
        report: TranslationReport,
        semantic_guard_issues: list[str],
    ) -> tuple[bool, str]:
        if self.safety_mode == "strict":
            return False, "strict mode blocks unsafe patching"

        sql_text = (report.final_sql or "").strip()
        if not sql_text:
            return False, "no translated SQL available to patch"

        syntax_check = self.validator.validate_syntax(sql_text)
        if not syntax_check.valid:
            return False, "translated SQL is syntactically invalid"

        combined_risk_text = "\n".join(
            report.unsure_reasons + report.warnings + (semantic_guard_issues or [])
        )

        if self.safety_mode == "balanced":
            if self._is_join_related_issue(combined_risk_text):
                return True, "balanced mode allows join-related risk bypass"
            return False, "balanced mode only bypasses join-related guard failures"

        return True, "aggressive mode bypassed UNSURE/semantic-guard blocks"

    # ═══════════════════════════════════════════════════
    # STAGE 1: SQL TRANSLATION (deterministic + LLM)
    # ═══════════════════════════════════════════════════

    def translate_sql(self, oracle_sql: str, table_ddls: str = "", bind_format: str = "npgsql") -> TranslationReport:
        """Translate a single Oracle SQL query to PostgreSQL."""
        report = TranslationReport(original_sql=oracle_sql, final_sql="", is_valid=False, confidence=0.0)

        # Phase 1: Pre-process
        t0 = time.time()
        pre = run_preprocess(oracle_sql)
        report.changes.extend(pre.changes)
        report.warnings.extend(pre.warnings)
        report.unsure_reasons.extend(pre.unsure_reasons)
        report.confidence = pre.confidence
        report.timing_ms['preprocess'] = (time.time() - t0) * 1000

        # Phase 2: sqlglot transpile
        t0 = time.time()
        try:
            pg_sql = sqlglot.transpile(pre.sql, read='oracle', write='postgres')[0]
        except Exception as e:
            report.warnings.append(f"sqlglot failed: {e}")
            report.confidence = min(report.confidence, 0.3)
            pg_sql = pre.sql
        report.timing_ms['sqlglot'] = (time.time() - t0) * 1000

        # Phase 3: Post-process
        t0 = time.time()
        post = run_postprocess(pg_sql)
        pg_sql = post.sql
        report.changes.extend(post.changes)
        report.warnings.extend(post.warnings)
        report.timing_ms['postprocess'] = (time.time() - t0) * 1000

        # Phase 4: Validate with pglast
        t0 = time.time()
        validation = self.validator.validate_syntax(pg_sql)
        report.errors = validation.errors
        report.warnings.extend(validation.warnings)
        report.timing_ms['validate'] = (time.time() - t0) * 1000

        # Phase 5: LLM fix if needed
        needs_llm = (
            not validation.valid
            or report.confidence < self.confidence_threshold
            or len(validation.warnings) > 2
        )

        if needs_llm and self.client:
            t0 = time.time()
            schema_context = build_schema_context(table_ddls) if table_ddls else {}
            pg_sql = self._llm_fix_sql(
                oracle_sql,
                pg_sql,
                report,
                table_ddls,
                schema_context,
            )
            report.timing_ms['llm'] = (time.time() - t0) * 1000
            report.used_llm = True
            validation = self.validator.validate_syntax(pg_sql)
            report.errors = validation.errors
        elif needs_llm:
            report.warnings.append("LLM fix needed but no API key. Use --api-key.")
            report.unsure_reasons.append("LLM refinement required but no API key provided.")

        # Phase 6: Apply bind format
        self.bind_mapper = BindVariableMapper()  # Reset for each query
        if bind_format == "dollar":
            final = self.bind_mapper.to_dollar(pg_sql)
        elif bind_format == "colon":
            final = self.bind_mapper.to_named_colon(pg_sql)
        elif bind_format == "npgsql":
            final = self.bind_mapper.to_npgsql(pg_sql)
        else:
            final = pg_sql

        report.final_sql = final
        has_blocking_warning = any(self._is_blocking_warning(w) for w in report.warnings)
        has_unsure = len(report.unsure_reasons) > 0
        if self.safety_mode == "strict":
            report.is_valid = validation.valid and not has_unsure and not has_blocking_warning
        elif self.safety_mode == "balanced":
            report.is_valid = validation.valid and not has_unsure
        else:
            report.is_valid = validation.valid
        report.bind_params = self.bind_mapper.get_param_list()
        return report

    def _llm_fix_sql(
        self,
        oracle_sql: str,
        current_pg: str,
        report: TranslationReport,
        ddls: str,
        schema_context: dict | None = None,
    ) -> str:
        """LLM-in-the-loop fix with pglast feedback."""
        for round_num in range(self.max_llm_rounds):
            report.llm_fix_rounds = round_num + 1

            changes_text = "\n".join(f"  - {c['construct']}: {c['original'][:50]} → {c['replacement'][:50]}"
                                     for c in report.changes[:10])
            warnings_text = "\n".join(f"  - {w}" for w in report.warnings[:10])
            errors_text = "\n".join(f"  - {e}" for e in report.errors[:5])
            schema_text = ""
            if schema_context:
                schema_text = json.dumps(schema_context, indent=2)
            outer_join_context = self._build_outer_join_context(oracle_sql)

            prompt = f"""Fix this Oracle→PostgreSQL translation. Deterministic tools already handled most of it.
Fix ONLY what they couldn't.

ORIGINAL ORACLE:
{oracle_sql}

CURRENT PG SQL (partially translated — fix remaining issues):
{current_pg}

ALREADY APPLIED:
{changes_text}

REMAINING ISSUES:
{warnings_text}

ERRORS:
{errors_text}

{f"SCHEMA RELATIONSHIPS (parsed):{chr(10)}{schema_text}" if schema_text else ""}

{f"SCHEMA:{chr(10)}{ddls}" if ddls else ""}

{outer_join_context}

RULES:
- Preserve quoted aliases exactly ("WOID", "WO Stage", etc.)
- Oracle (+) outer joins → LEFT JOIN (table with (+) is optional side)
- ROWNUM → LIMIT or ROW_NUMBER()
- Keep bind variables as %(NAME)s
- Must be valid PostgreSQL 14
- Do NOT change business logic
- Comma joins without (+) are valid in PG — leave them
- For (+) conversions, keep all original filter predicates (do not drop join predicates)

Return ONLY the fixed SQL. No explanations."""

            try:
                fixed = self._llm_call(
                    "You are a PostgreSQL 14 expert. Fix only the specific issues. Return only SQL.",
                    prompt,
                )
                fixed = re.sub(r'^```(?:sql)?\s*\n?', '', fixed.strip())
                fixed = re.sub(r'\n?```\s*$', '', fixed).strip()

                v = self.validator.validate_syntax(fixed)
                if v.valid and len(v.warnings) == 0:
                    return fixed
                elif v.valid:
                    current_pg = fixed
                    report.errors = v.errors
                    report.warnings = [w for w in report.warnings if w not in v.warnings] + v.warnings
                else:
                    current_pg = fixed
                    report.errors = v.errors
            except Exception as e:
                report.warnings.append(f"LLM fix round {round_num+1} failed: {e}")
                break

        return current_pg

    # ═══════════════════════════════════════════════════
    # STAGE 2: FULL FILE MIGRATION
    # ═══════════════════════════════════════════════════

    def migrate_file(
        self,
        file_content: str,
        file_path: str = "input.vb",
        table_ddls: str = "",
        bind_format: str = "npgsql",
    ) -> FullMigrationReport:
        """
        Complete migration: extract SQL → translate → rewrite VB.NET.
        This replaces the entire n8n 3-agent pipeline.
        """
        report = FullMigrationReport(file_path=file_path, original_code=file_content)

        if not self.client:
            raise RuntimeError("Full file migration requires LLM. Provide --api-key.")

        language = self._infer_language(file_path)

        # ─── Step 1: Chunk the file ───
        t0 = time.time()
        if language == "cs":
            chunks = smart_chunk_csharp(file_content, file_path)
        else:
            chunks = smart_chunk_vbnet(file_content, file_path)
        report.timing_ms['chunking'] = (time.time() - t0) * 1000
        print(f"  📦 {len(chunks)} chunks from {file_path}")

        # ─── Step 2: Extract Oracle SQL from each chunk ───
        t0 = time.time()
        if language == "cs":
            queries = extract_csharp_queries(chunks, self._llm_extract_call)
        else:
            extracted_queries = extract_queries_from_chunks(chunks, self._llm_extract_call)
            queries = [
                SqlWorkItem(
                    file_path=q.file_path,
                    language=language,
                    method_name=q.function_name,
                    line_span=q.line_span,
                    oracle_sql=q.reconstructed_sql,
                    dynamic_conditions=q.dynamic_conditions,
                    connection_string=q.connection_string,
                    index=q.index,
                )
                for q in extracted_queries
            ]
        report.queries_found = len(queries)
        report.timing_ms['extraction'] = (time.time() - t0) * 1000
        print(f"  🔍 {len(queries)} Oracle queries extracted")

        if not queries:
            print("  ⚠️  No Oracle queries found — nothing to translate.")
            report.rewritten_code = file_content
            return report

        # ─── Step 3: Translate each query ───
        t0 = time.time()
        translated_method_names: list[str] = []
        patch_items: list[CodePatchWorkItem] = []
        for i, query in enumerate(queries):
            print(f"  🔄 Translating {i+1}/{len(queries)}: {query.method_name}")

            tr = self.translate_sql(query.oracle_sql, table_ddls, bind_format)
            report.translation_reports.append(tr)

            pg_query = tr.final_sql
            semantic_issues: list[str] = []
            semantic_guard = compare_query_shape(query.oracle_sql, pg_query)
            if semantic_guard["ok"] is False:
                reason = "; ".join(semantic_guard["issues"][:3]) or "semantic guard failed"
                semantic_issues = semantic_guard["issues"]
                semantic_reason = f"Semantic guard failed: {reason}"
                if semantic_reason not in tr.unsure_reasons:
                    tr.unsure_reasons.append(semantic_reason)

            for semantic_note in semantic_guard.get("issues", []):
                if semantic_note not in tr.warnings:
                    tr.warnings.append(semantic_note)

            if tr.unsure_reasons:
                report.queries_unsure += 1
                force_patch, force_reason = self._should_force_patch(tr, semantic_issues)
                if not force_patch:
                    report.rewrite_issues.append(
                        f"Skipped rewrite for {query.method_name or 'unnamed function'}: "
                        f"{'; '.join(tr.unsure_reasons)}"
                    )
                    continue
                report.unsafe_patches += 1
                report.rewrite_issues.append(
                    f"Unsafe patch applied for {query.method_name or 'unnamed function'}: "
                    f"{force_reason}. Risks: {'; '.join(tr.unsure_reasons[:3])}"
                )

            report.queries_translated += 1
            if query.method_name:
                translated_method_names.append(query.method_name)
            patch_items.append(
                CodePatchWorkItem(
                    file_path=query.file_path,
                    language=query.language,
                    method_name=query.method_name,
                    line_span=query.line_span,
                    original_sql=query.oracle_sql,
                    postgres_sql=pg_query,
                    dynamic_conditions=query.dynamic_conditions,
                )
            )

        report.timing_ms['translation'] = (time.time() - t0) * 1000
        print(
            f"  ✅ {report.queries_translated} translated, "
            f"{report.queries_unsure} unsure, {report.unsafe_patches} unsafe-patched"
        )

        if not patch_items:
            report.rewritten_code = file_content
            print("  ⚠️  All extracted queries are UNSURE — skipped rewrite to avoid corrupting code.")
            return report

        # ─── Step 4: Rewrite code with language-specific patch tool ───
        t0 = time.time()
        print(f"  ✏️  Rewriting data-access methods with {self.safety_mode} patch gates...")
        patcher = CsSqlPatcher() if language == "cs" else VbSqlPatcher(self._llm_call)
        rewritten_code, patch_results = patcher.patch_methods(file_content, patch_items)
        report.rewritten_code = rewritten_code

        for result in patch_results:
            if result.applied:
                continue
            for issue in result.issues:
                report.rewrite_issues.append(
                    f"{result.method_name or 'unknown method'}: {issue}"
                )
        report.timing_ms['rewrite'] = (time.time() - t0) * 1000

        # ─── Step 5: Final validation ───
        if language == "vb":
            vb_issues = VBNetOutputValidator.validate(
                report.rewritten_code,
                translated_method_names,
            )
            report.rewrite_issues.extend(vb_issues)

        total_time = sum(report.timing_ms.values())
        print(f"\n  📊 Done in {total_time/1000:.1f}s — "
              f"{report.queries_translated} translated, "
              f"{report.queries_unsure} unsure, "
              f"{report.unsafe_patches} unsafe-patched, "
              f"{len(report.rewrite_issues)} rewrite issues")

        return report

    # ═══════════════════════════════════════════════════
    # STANDALONE SQL TRANSLATION (no VB.NET)
    # ═══════════════════════════════════════════════════

    def translate_sql_file(self, sql_content: str, table_ddls: str = "", bind_format: str = "psycopg2") -> TranslationReport:
        """Translate a standalone Oracle SQL file (not embedded in VB.NET)."""
        return self.translate_sql(sql_content, table_ddls, bind_format)
