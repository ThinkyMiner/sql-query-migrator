"""
Oracle-to-PostgreSQL Translation Agent

A multi-stage pipeline that:
1. Parses and decomposes the Oracle query
2. Understands intent (natural language)
3. Detects Oracle-specific constructs
4. Translates block-by-block
5. Validates logic preservation

Usage:
    agent = OracleToPgAgent(api_key="your-gemini-key")
    result = agent.run(oracle_sql, table_ddls)
"""

import json
import re
import sqlparse
from gemini_client import GeminiClient
from checkpoint import CheckpointManager
from oracle_patterns import ORACLE_PATTERNS, STAGE_PROMPTS


class OracleToPgAgent:
    def __init__(
        self,
        api_key: str,
        model: str = "gemini-1.5-pro",
        checkpoint_dir: str = "./checkpoints",
        resume: bool = False,
    ):
        self.client = GeminiClient(api_key=api_key, model=model)
        self.model = model
        self.cp = CheckpointManager(checkpoint_dir)
        self.resume = resume

        if not resume:
            self.cp.reset()

    def _call_llm(self, system_prompt: str, user_prompt: str, expect_json: bool = False) -> str:
        """Call Gemini with retry logic."""
        text = self.client.generate(
            system_prompt,
            user_prompt,
            max_output_tokens=16000,
            temperature=0.2,
        )

        if expect_json:
            # Try to extract JSON from response
            text = self._extract_json(text)

        return text

    def _extract_json(self, text: str) -> str:
        """Extract JSON from LLM response (handles markdown code blocks)."""
        # Try to find JSON in code blocks first
        json_match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
        if json_match:
            return json_match.group(1).strip()

        # Try to find raw JSON (starts with { or [)
        for start_char, end_char in [("{", "}"), ("[", "]")]:
            start = text.find(start_char)
            if start != -1:
                # Find matching end
                depth = 0
                for i in range(start, len(text)):
                    if text[i] == start_char:
                        depth += 1
                    elif text[i] == end_char:
                        depth -= 1
                    if depth == 0:
                        return text[start : i + 1]

        return text

    # ─────────────────────────────────────────────
    # STAGE 1: Parse & Decompose
    # ─────────────────────────────────────────────
    def stage_parse(self, oracle_sql: str, table_ddls: str) -> dict:
        """Break the query into structural components."""
        stage = "1_parse"
        print(f"\n{'='*60}")
        print(f"STAGE 1: PARSE & DECOMPOSE")
        print(f"{'='*60}")

        if self.resume and self.cp.should_skip(stage):
            print("  ⏭  Skipping (already completed)")
            return self.cp.load_checkpoint(stage)["data"]

        # Step 1a: Use sqlparse for basic structural analysis
        formatted = sqlparse.format(oracle_sql, reindent=True, keyword_case="upper")
        parsed = sqlparse.parse(oracle_sql)

        basic_info = {
            "statement_count": len(parsed),
            "formatted_sql": formatted,
            "token_types": [str(t.ttype) for t in parsed[0].tokens if t.ttype] if parsed else [],
        }

        # Step 1b: Use LLM for deep structural analysis
        prompt = STAGE_PROMPTS["parse"].format(table_ddls=table_ddls, sql=oracle_sql)

        system = (
            "You are a senior Oracle DBA. Analyze SQL structure precisely. "
            "Return ONLY valid JSON — no markdown, no explanations."
        )

        result_text = self._call_llm(system, prompt, expect_json=True)

        try:
            llm_analysis = json.loads(result_text)
        except json.JSONDecodeError:
            # If JSON parsing fails, store raw text for manual inspection
            llm_analysis = {"raw_response": result_text, "parse_error": True}
            print("  ⚠  LLM returned non-JSON — stored raw response for inspection")

        result = {
            "basic_structure": basic_info,
            "deep_analysis": llm_analysis,
        }

        self.cp.save_checkpoint(stage, result, {"sql_length": len(oracle_sql)})
        return result

    # ─────────────────────────────────────────────
    # STAGE 2: Semantic Understanding
    # ─────────────────────────────────────────────
    def stage_understand(self, parse_result: dict, table_ddls: str) -> str:
        """Generate natural-language intent document."""
        stage = "2_understand"
        print(f"\n{'='*60}")
        print(f"STAGE 2: SEMANTIC UNDERSTANDING")
        print(f"{'='*60}")

        if self.resume and self.cp.should_skip(stage):
            print("  ⏭  Skipping (already completed)")
            return self.cp.load_checkpoint(stage)["data"]["intent"]

        prompt = STAGE_PROMPTS["understand"].format(
            parse_result=json.dumps(parse_result, indent=2, default=str),
            table_ddls=table_ddls,
        )

        system = (
            "You are a senior database architect. Explain query intent thoroughly. "
            "This document will be the ground truth for validating the translation."
        )

        intent = self._call_llm(system, prompt)

        self.cp.save_checkpoint(stage, {"intent": intent})
        return intent

    # ─────────────────────────────────────────────
    # STAGE 3: Oracle-Specific Detection
    # ─────────────────────────────────────────────
    def stage_detect(self, oracle_sql: str) -> dict:
        """Find all Oracle-specific constructs."""
        stage = "3_detect"
        print(f"\n{'='*60}")
        print(f"STAGE 3: ORACLE-SPECIFIC DETECTION")
        print(f"{'='*60}")

        if self.resume and self.cp.should_skip(stage):
            print("  ⏭  Skipping (already completed)")
            return self.cp.load_checkpoint(stage)["data"]

        # Step 3a: Regex-based quick scan
        quick_scan = {}
        patterns_to_check = {
            "DECODE": r"\bDECODE\s*\(",
            "NVL": r"\bNVL\s*\(",
            "NVL2": r"\bNVL2\s*\(",
            "OUTER_JOIN_PLUS": r"\(\+\)",
            "SYSDATE": r"\bSYSDATE\b",
            "TRUNC": r"\bTRUNC\s*\(",
            "ROWNUM": r"\bROWNUM\b",
            "TO_CHAR": r"\bTO_CHAR\s*\(",
            "DUAL": r"\bFROM\s+DUAL\b",
            "BIND_VARS": r":\w+",
        }

        for name, pattern in patterns_to_check.items():
            matches = re.findall(pattern, oracle_sql, re.IGNORECASE)
            if matches:
                quick_scan[name] = {
                    "count": len(matches),
                    "matches": matches[:5],  # first 5 examples
                }

        print(f"  Quick scan found: {', '.join(quick_scan.keys())}")

        # Step 3b: LLM deep detection
        patterns_str = json.dumps(ORACLE_PATTERNS, indent=2)
        prompt = STAGE_PROMPTS["detect"].format(patterns=patterns_str, sql=oracle_sql)

        system = (
            "You are an Oracle-to-PostgreSQL migration specialist. "
            "Find EVERY Oracle construct. Return ONLY valid JSON — a list of transformation objects."
        )

        result_text = self._call_llm(system, prompt, expect_json=True)

        try:
            llm_detections = json.loads(result_text)
        except json.JSONDecodeError:
            llm_detections = {"raw_response": result_text, "parse_error": True}

        result = {
            "quick_scan": quick_scan,
            "detailed_detections": llm_detections,
        }

        self.cp.save_checkpoint(stage, result)
        return result

    # ─────────────────────────────────────────────
    # STAGE 4: Translate
    # ─────────────────────────────────────────────
    def stage_translate(
        self,
        oracle_sql: str,
        table_ddls: str,
        intent: str,
        detections: dict,
    ) -> str:
        """Translate Oracle SQL to PostgreSQL."""
        stage = "4_translate"
        print(f"\n{'='*60}")
        print(f"STAGE 4: TRANSLATE")
        print(f"{'='*60}")

        if self.resume and self.cp.should_skip(stage):
            print("  ⏭  Skipping (already completed)")
            return self.cp.load_checkpoint(stage)["data"]["pg_sql"]

        # For very large queries, we could split into blocks here.
        # For now, we translate the whole thing with full context.
        prompt = STAGE_PROMPTS["translate_block"].format(
            intent=intent,
            table_ddls=table_ddls,
            transformations=json.dumps(detections, indent=2, default=str),
            block=oracle_sql,
        )

        system = (
            "You are a world-class Oracle-to-PostgreSQL migration engineer. "
            "Translate with ZERO logic changes. Preserve every alias, every join, every filter. "
            "Return ONLY the PostgreSQL SQL — no explanations, no markdown."
        )

        pg_sql = self._call_llm(system, prompt)

        # Clean up markdown if present
        pg_sql = re.sub(r"^```(?:sql)?\s*\n?", "", pg_sql)
        pg_sql = re.sub(r"\n?```\s*$", "", pg_sql)

        # Basic validation with sqlparse
        try:
            parsed = sqlparse.parse(pg_sql)
            print(f"  ✓ sqlparse parsed {len(parsed)} statement(s)")
        except Exception as e:
            print(f"  ⚠ sqlparse warning: {e}")

        self.cp.save_checkpoint(stage, {"pg_sql": pg_sql})
        return pg_sql

    # ─────────────────────────────────────────────
    # STAGE 5: Validate
    # ─────────────────────────────────────────────
    def stage_validate(
        self,
        oracle_sql: str,
        pg_sql: str,
        table_ddls: str,
        intent: str,
    ) -> dict:
        """Validate the translation preserves logic."""
        stage = "5_validate"
        print(f"\n{'='*60}")
        print(f"STAGE 5: VALIDATE")
        print(f"{'='*60}")

        if self.resume and self.cp.should_skip(stage):
            print("  ⏭  Skipping (already completed)")
            return self.cp.load_checkpoint(stage)["data"]

        prompt = STAGE_PROMPTS["validate"].format(
            intent=intent,
            oracle_sql=oracle_sql,
            pg_sql=pg_sql,
            table_ddls=table_ddls,
        )

        system = (
            "You are a senior DBA doing a migration review. "
            "Be thorough and flag ANY discrepancy, no matter how small."
        )

        validation = self._call_llm(system, prompt)

        # Check if passed
        passed = "VALIDATION PASSED" in validation.upper()

        result = {
            "passed": passed,
            "validation_report": validation,
        }

        self.cp.save_checkpoint(stage, result)
        return result

    # ─────────────────────────────────────────────
    # MAIN PIPELINE
    # ─────────────────────────────────────────────
    def run(self, oracle_sql: str, table_ddls: str = "") -> dict:
        """Run the full translation pipeline."""
        print("\n" + "🔄" * 30)
        print("  ORACLE → POSTGRESQL TRANSLATION AGENT")
        print("🔄" * 30)

        if self.resume:
            self.cp.show_progress()

        # Stage 1: Parse
        parse_result = self.stage_parse(oracle_sql, table_ddls)

        # Stage 2: Understand
        intent = self.stage_understand(parse_result, table_ddls)

        # Stage 3: Detect Oracle constructs
        detections = self.stage_detect(oracle_sql)

        # Stage 4: Translate
        pg_sql = self.stage_translate(oracle_sql, table_ddls, intent, detections)

        # Stage 5: Validate
        validation = self.stage_validate(oracle_sql, pg_sql, table_ddls, intent)

        # Final output
        self.cp.show_progress()

        if validation["passed"]:
            print("✅ TRANSLATION COMPLETE — Validation passed!")
        else:
            print("⚠️  TRANSLATION COMPLETE — Review validation report for issues")

        return {
            "pg_sql": pg_sql,
            "validation": validation,
            "intent": intent,
        }


# ─────────────────────────────────────────────
# DYNAMIC QUERY HANDLER
# ─────────────────────────────────────────────
class DynamicQueryHandler:
    """
    Handles the VB.NET-style dynamic SQL building.
    
    The uploaded code isn't a static SQL query — it's a VB.NET function
    that BUILDS a query dynamically based on parameters like rdType,
    services, SearchType, etc.
    
    This class:
    1. Parses the VB.NET code to extract all conditional branches
    2. Generates all possible SQL variants
    3. Translates each variant
    """

    def __init__(self, agent: OracleToPgAgent):
        self.agent = agent

    def extract_variants(self, vb_code: str) -> dict:
        """Use LLM to extract all SQL variants from VB.NET code."""
        system = (
            "You are an expert at reading VB.NET code that dynamically builds SQL queries. "
            "Extract the COMPLETE SQL for each combination of runtime parameters."
        )

        prompt = f"""Analyze this VB.NET function that dynamically builds an Oracle SQL query.

The function uses StringBuilder to concatenate SQL fragments, with If/ElseIf branches 
based on parameters like: rdType, services, SearchType, isInstant, IsDIY, CompanyId, etc.

Extract:
1. The BASE SQL that's always included
2. Each CONDITIONAL BRANCH and what parameter values trigger it
3. The most common/important SQL variants (enumerate the top 3-5 realistic combinations)

For each variant, provide the COMPLETE assembled SQL query.

VB.NET CODE:
{vb_code}

Return as JSON with:
- "base_sql": the always-included SQL
- "conditions": list of conditional branches
- "variants": list of {{name, parameters, complete_sql}}
"""

        result_text = self.agent._call_llm(system, prompt, expect_json=True)
        try:
            return json.loads(result_text)
        except json.JSONDecodeError:
            return {"raw_response": result_text}

    def translate_all_variants(self, vb_code: str, table_ddls: str = "") -> list:
        """Extract and translate all SQL variants."""
        print("\n📋 Extracting SQL variants from VB.NET code...")
        variants = self.extract_variants(vb_code)

        if "variants" not in variants:
            print("  ⚠ Could not extract variants cleanly")
            return [variants]

        results = []
        for i, variant in enumerate(variants["variants"]):
            print(f"\n{'─'*40}")
            print(f"  Translating variant {i+1}: {variant.get('name', 'unnamed')}")
            print(f"  Parameters: {variant.get('parameters', {})}")
            print(f"{'─'*40}")

            # Create a fresh checkpoint dir for each variant
            self.agent.cp = CheckpointManager(f"./checkpoints/variant_{i+1}")
            self.agent.cp.reset()

            result = self.agent.run(variant["complete_sql"], table_ddls)
            result["variant_name"] = variant.get("name")
            result["variant_params"] = variant.get("parameters")
            results.append(result)

        return results
