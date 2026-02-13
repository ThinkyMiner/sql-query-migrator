"""C# SQL patcher with strict fail-closed method-level gates."""

from __future__ import annotations

import re

from contracts import CodePatchResult, CodePatchWorkItem


class CsSqlPatcher:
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
        method_re = re.compile(r"\b" + re.escape(method_name) + r"\s*\(", re.I)
        return bool(method_re.search(method_text))

    @staticmethod
    def _direct_patch(method_text: str, item: CodePatchWorkItem) -> tuple[str, bool]:
        if item.original_sql in method_text:
            return method_text.replace(item.original_sql, item.postgres_sql), True
        return method_text, False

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
                issues.append("No SQL patch applied (original SQL not found)")
                results.append(CodePatchResult(item.file_path, item.language, item.method_name, False, issues))
                continue

            if item.postgres_sql not in patched:
                issues.append("PostgreSQL SQL not present in patched method output")
                results.append(CodePatchResult(item.file_path, item.language, item.method_name, False, issues))
                continue

            lines[start - 1 : end] = patched.split("\n")
            results.append(CodePatchResult(item.file_path, item.language, item.method_name, True, []))

        return "\n".join(lines), results
