"""VB.NET SQL patcher with strict fail-closed method-level gates."""

from __future__ import annotations

import re

from contracts import CodePatchResult, CodePatchWorkItem
from vb_rewriter import REWRITER_SYSTEM_PROMPT, strip_llm_artifacts


class VbSqlPatcher:
    def __init__(self, llm_call_fn=None):
        self._llm_call_fn = llm_call_fn

    @staticmethod
    def _parse_line_span(line_span: str) -> tuple[int, int] | None:
        if isinstance(line_span, str):
            m = re.search(r"(\d+)\s*-\s*(\d+)", line_span)
            if m:
                start, end = int(m.group(1)), int(m.group(2))
                return (min(start, end), max(start, end))
            m = re.search(r"\b(\d+)\b", line_span)
            if m:
                n = int(m.group(1))
                return (n, n)
        return None

    @staticmethod
    def _method_header_present(method_text: str, method_name: str) -> bool:
        if not method_name:
            return False
        header_re = re.compile(
            r"^\s*(Public|Private|Protected|Friend)?\s*(Shared\s+)?(Overrides\s+)?"
            r"(Overridable\s+)?(Function|Sub)\s+" + re.escape(method_name) + r"\b",
            re.I | re.M,
        )
        return bool(header_re.search(method_text))

    @staticmethod
    def _direct_patch(method_text: str, item: CodePatchWorkItem) -> tuple[str, bool]:
        if item.original_sql in method_text:
            return method_text.replace(item.original_sql, item.postgres_sql), True
        return method_text, False

    def _llm_patch(self, method_text: str, item: CodePatchWorkItem) -> str:
        if not self._llm_call_fn:
            return method_text

        prompt = f"""Rewrite only this VB.NET function/sub to swap Oracle SQL with PostgreSQL SQL.
Do not modify unrelated logic or surrounding code.
Return only the full rewritten function/sub block.

TARGET METHOD: {item.method_name}
LINE SPAN: {item.line_span}

ORACLE SQL TO REPLACE:
{item.original_sql}

POSTGRESQL SQL TO INSERT:
{item.postgres_sql}

ORIGINAL METHOD BLOCK:
{method_text}
"""
        try:
            try:
                response = self._llm_call_fn(REWRITER_SYSTEM_PROMPT, prompt, 12000)
            except TypeError:
                response = self._llm_call_fn(REWRITER_SYSTEM_PROMPT, prompt)
        except Exception:
            return method_text

        candidate = strip_llm_artifacts(response or "")
        if not candidate.strip():
            return method_text
        return candidate

    def patch_methods(self, file_text: str, patch_items: list[CodePatchWorkItem]) -> tuple[str, list[CodePatchResult]]:
        lines = file_text.split("\n")
        results: list[CodePatchResult] = []

        def _span_sort_key(item: CodePatchWorkItem) -> tuple[int, int]:
            span = self._parse_line_span(item.line_span)
            if not span:
                return (0, 0)
            return span

        for item in sorted(patch_items, key=_span_sort_key, reverse=True):
            issues = []
            span = self._parse_line_span(item.line_span)
            if not span:
                issues.append(f"Invalid line span: {item.line_span}")
                results.append(CodePatchResult(item.file_path, item.language, item.method_name, False, issues))
                continue

            start, end = span
            if start < 1 or end > len(lines):
                issues.append(
                    f"Method line span {item.line_span} out of bounds for file with {len(lines)} lines"
                )
                results.append(CodePatchResult(item.file_path, item.language, item.method_name, False, issues))
                continue

            method_lines = lines[start - 1 : end]
            method_text = "\n".join(method_lines)

            if not self._method_header_present(method_text, item.method_name):
                issues.append(
                    f"Could not locate exact method '{item.method_name}' in line span {item.line_span}"
                )
                results.append(CodePatchResult(item.file_path, item.language, item.method_name, False, issues))
                continue

            patched, patched_direct = self._direct_patch(method_text, item)
            if not patched_direct:
                patched = self._llm_patch(method_text, item)

            if patched == method_text:
                issues.append("No SQL patch applied (original SQL not found and LLM patch unavailable/unchanged)")
                results.append(CodePatchResult(item.file_path, item.language, item.method_name, False, issues))
                continue

            validate_issues = []
            if not patched.strip():
                validate_issues.append("Patched method block is empty")
            if not self._method_header_present(patched, item.method_name):
                validate_issues.append("Patched output lost the target method signature")
            if item.postgres_sql not in patched:
                validate_issues.append("PostgreSQL SQL not present in patched method output")

            if validate_issues:
                issues.extend(f"Post-patch validation: {msg}" for msg in validate_issues)
                results.append(CodePatchResult(item.file_path, item.language, item.method_name, False, issues))
                continue

            replacement_lines = patched.split("\n")
            lines[start - 1 : end] = replacement_lines
            results.append(CodePatchResult(item.file_path, item.language, item.method_name, True, []))

        return "\n".join(lines), results
