#!/usr/bin/env python3
"""
Oracle-to-PostgreSQL Migration Agent v4

MODES:
  # Translate a standalone SQL file (deterministic-first, LLM fallback)
  python main.py translate --input query.sql
  python main.py translate --input query.sql --api-key <GEMINI_API_KEY> --bind-format npgsql

  # Full VB.NET/C# file migration (extract + translate + rewrite)
  python main.py migrate --input getDetailsNew.vb --api-key <GEMINI_API_KEY>

  # Batch migration (all .vb/.cs files in a directory)
  python main.py batch --input ./src/ --api-key <GEMINI_API_KEY>

  # Validate PostgreSQL SQL syntax
  python main.py validate --input output.sql

  # Extract Oracle SQL from VB.NET/C# (extraction only, no translation)
  python main.py extract --input getDetailsNew.vb --api-key <GEMINI_API_KEY>
"""

import argparse
import json
import os
import sys
import glob

from agent import MigrationAgent, TranslationReport
from validator import PGValidator

_SAFETY_MODES = ("strict", "balanced", "aggressive")


def _default_api_key() -> str | None:
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


def _default_safety_mode() -> str:
    mode = (os.environ.get("MIGRATION_SAFETY_MODE") or "strict").strip().lower()
    if mode in _SAFETY_MODES:
        return mode
    return "strict"


def _resolve_safety_mode_arg(args) -> str:
    mode = (getattr(args, "safety_mode", None) or _default_safety_mode()).strip().lower()
    if mode in _SAFETY_MODES:
        return mode
    return "strict"


def _build_agent(api_key: str | None, model: str, safety_mode: str):
    # Backward compatibility for tests/older callsites that stub MigrationAgent
    # without the new safety_mode parameter.
    try:
        return MigrationAgent(api_key=api_key, model=model, safety_mode=safety_mode)
    except TypeError:
        return MigrationAgent(api_key=api_key, model=model)


def cmd_translate(args):
    """Translate a standalone Oracle SQL file."""
    with open(args.input) as f:
        sql = f.read()

    ddls = ""
    if args.ddl and os.path.exists(args.ddl):
        with open(args.ddl) as f:
            ddls = f.read()

    safety_mode = _resolve_safety_mode_arg(args)
    api_key = None if args.no_llm else args.api_key
    agent = _build_agent(api_key=api_key, model=args.model, safety_mode=safety_mode)

    print(f"🔄 Translating: {args.input}")
    report = agent.translate_sql(sql, ddls, args.bind_format)

    # Output
    out_path = args.output or os.path.splitext(args.input)[0] + '_pg.sql'
    with open(out_path, 'w') as f:
        f.write(report.final_sql)

    _print_translation_report(report, out_path)

    if args.report:
        _save_json_report(report, args.report)

    return 0 if report.is_valid else 1


def cmd_migrate(args):
    """Full VB.NET/C# file migration."""
    if not args.api_key:
        print("❌ Full migration requires --api-key")
        return 1

    with open(args.input) as f:
        code = f.read()

    ddls = ""
    if args.ddl and os.path.exists(args.ddl):
        with open(args.ddl) as f:
            ddls = f.read()

    safety_mode = _resolve_safety_mode_arg(args)
    agent = _build_agent(api_key=args.api_key, model=args.model, safety_mode=safety_mode)

    print(f"\n{'='*60}")
    print(f"MIGRATING: {args.input}")
    print(f"SAFETY MODE: {safety_mode}")
    print(f"{'='*60}\n")

    report = agent.migrate_file(code, args.input, ddls, args.bind_format)

    # Save rewritten source with same extension as input.
    out_path = args.output or os.path.splitext(args.input)[0] + f"_pg{os.path.splitext(args.input)[1]}"
    with open(out_path, 'w') as f:
        f.write(report.rewritten_code)
    print(f"\n📄 Rewritten file: {out_path}")

    # Save translation mappings
    mappings_path = os.path.splitext(out_path)[0] + '_mappings.json'
    mappings = []
    for i, tr in enumerate(report.translation_reports):
        mappings.append({
            "index": i,
            "original_sql": tr.original_sql[:200],
            "postgres_sql": tr.final_sql[:200],
            "is_valid": tr.is_valid,
            "confidence": tr.confidence,
            "used_llm": tr.used_llm,
            "warnings": tr.warnings[:3],
            "unsure": tr.unsure_reasons,
        })
    with open(mappings_path, 'w') as f:
        json.dump(mappings, f, indent=2)
    print(f"📄 Translation mappings: {mappings_path}")

    # Summary
    print(f"\n{'='*60}")
    print(f"MIGRATION SUMMARY: {args.input}")
    print(f"{'='*60}")
    print(f"  Queries found:      {report.queries_found}")
    print(f"  Translated:         {report.queries_translated}")
    print(f"  Unsure (flagged):   {report.queries_unsure}")
    print(f"  Unsafe patched:     {report.unsafe_patches}")
    print(f"  Rewrite issues:     {len(report.rewrite_issues)}")
    for issue in report.rewrite_issues[:5]:
        print(f"    ⚠️  {issue}")
    print(f"  Timing: {sum(report.timing_ms.values())/1000:.1f}s total")
    print(f"{'='*60}")

    if safety_mode == "strict":
        return 0 if report.queries_unsure == 0 and len(report.rewrite_issues) == 0 else 1
    return 0 if report.queries_translated > 0 else 1


def cmd_batch(args):
    """Batch migrate all VB.NET/C# files in a directory."""
    if not args.api_key:
        print("❌ Batch migration requires --api-key")
        return 1

    # Find all supported source files
    vb_pattern = os.path.join(args.input, '**', '*.vb')
    cs_pattern = os.path.join(args.input, '**', '*.cs')
    files = sorted(set(glob.glob(vb_pattern, recursive=True) + glob.glob(cs_pattern, recursive=True)))
    if not files:
        print(f"No .vb or .cs files found in {args.input}")
        return 1

    print(f"Found {len(files)} source files (.vb/.cs) to migrate\n")

    out_dir = args.output or args.input + '_pg'
    os.makedirs(out_dir, exist_ok=True)

    ddls = ""
    if args.ddl and os.path.exists(args.ddl):
        with open(args.ddl) as f:
            ddls = f.read()

    safety_mode = _resolve_safety_mode_arg(args)
    agent = _build_agent(api_key=args.api_key, model=args.model, safety_mode=safety_mode)
    total_queries = 0
    total_unsure = 0
    total_unsafe = 0
    failed_files = []

    for i, fpath in enumerate(files):
        print(f"\n[{i+1}/{len(files)}] {fpath}")
        try:
            with open(fpath) as f:
                code = f.read()

            report = agent.migrate_file(code, fpath, ddls, args.bind_format)

            # Save output preserving directory structure
            rel_path = os.path.relpath(fpath, args.input)
            out_path = os.path.join(out_dir, rel_path)
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with open(out_path, 'w') as f:
                f.write(report.rewritten_code)

            total_queries += report.queries_found
            total_unsure += report.queries_unsure
            total_unsafe += report.unsafe_patches

        except Exception as e:
            print(f"  ❌ Failed: {e}")
            failed_files.append(fpath)

    print(f"\n{'='*60}")
    print(f"BATCH SUMMARY")
    print(f"{'='*60}")
    print(f"  Files processed: {len(files)}")
    print(f"  Files failed:    {len(failed_files)}")
    print(f"  Total queries:   {total_queries}")
    print(f"  Total unsure:    {total_unsure}")
    print(f"  Unsafe patched:  {total_unsafe}")
    print(f"  Output dir:      {out_dir}")
    print(f"{'='*60}")

    return 0 if not failed_files else 1


def cmd_extract(args):
    """Extract Oracle SQL from VB.NET/C# (no translation)."""
    if not args.api_key:
        print("❌ Extraction requires --api-key")
        return 1

    with open(args.input) as f:
        code = f.read()

    language = "cs" if args.input.lower().endswith(".cs") else "vb"
    if language == "cs":
        from cs_extractor import smart_chunk_csharp, extract_csharp_queries
    else:
        from vb_extractor import smart_chunk_vbnet, extract_queries_from_chunks

    safety_mode = _resolve_safety_mode_arg(args)
    agent = _build_agent(api_key=args.api_key, model=args.model, safety_mode=safety_mode)

    def llm_call(system, prompt):
        return agent._llm_extract_call(system, prompt, max_tokens=20000)

    if language == "cs":
        chunks = smart_chunk_csharp(code, args.input)
    else:
        chunks = smart_chunk_vbnet(code, args.input)
    print(f"  {len(chunks)} chunks")

    if language == "cs":
        queries = extract_csharp_queries(chunks, llm_call)
    else:
        queries = extract_queries_from_chunks(chunks, llm_call)
    print(f"  {len(queries)} queries found\n")

    out_path = args.output or os.path.splitext(args.input)[0] + '_queries.json'
    output = [
        {
            "index": q.index,
            "function_name": q.method_name if language == "cs" else q.function_name,
            "line_span": q.line_span,
            "reconstructed_sql": q.oracle_sql if language == "cs" else q.reconstructed_sql,
            "dynamic_conditions": q.dynamic_conditions,
            "connection_string": q.connection_string,
        }
        for q in queries
    ]
    with open(out_path, 'w') as f:
        json.dump({"output": output}, f, indent=2)

    print(f"📄 Extracted queries: {out_path}")
    for q in queries:
        name = q.method_name if language == "cs" else q.function_name
        sql = q.oracle_sql if language == "cs" else q.reconstructed_sql
        print(f"  [{q.index}] {name}: {sql[:80]}...")

    return 0


def cmd_validate(args):
    """Validate PostgreSQL SQL syntax."""
    with open(args.input) as f:
        sql = f.read()

    validator = PGValidator()
    result = validator.validate_syntax(sql)

    if result.valid:
        print("✅ SYNTAX VALID")
    else:
        print("❌ SYNTAX INVALID")
        for e in result.errors:
            print(f"  ERROR: {e}")

    for w in result.warnings:
        print(f"  ⚠️  {w}")

    return 0 if result.valid else 1


def _print_translation_report(report: TranslationReport, out_path: str):
    print(f"\n{'='*60}")
    print(f"TRANSLATION REPORT")
    print(f"{'='*60}")
    print(f"  Output:      {out_path}")
    print(f"  Valid PG:    {'✅' if report.is_valid else '❌'}")
    print(f"  Confidence:  {report.confidence:.0%}")
    print(f"  Used LLM:    {'Yes' if report.used_llm else 'No'} ({report.llm_fix_rounds} rounds)")
    print(f"  Changes:     {len(report.changes)} deterministic")
    if report.unsure_reasons:
        print(f"  ⛔ UNSURE:")
        for r in report.unsure_reasons:
            print(f"      {r}")
    for w in report.warnings[:5]:
        print(f"  ⚠️  {w}")
    for e in report.errors[:3]:
        print(f"  ❌ {e}")
    if report.bind_params:
        print(f"  Params:      {', '.join(report.bind_params)}")
    print(f"{'='*60}")


def _save_json_report(report: TranslationReport, path: str):
    data = {
        "is_valid": report.is_valid,
        "confidence": report.confidence,
        "used_llm": report.used_llm,
        "changes": report.changes,
        "warnings": report.warnings,
        "errors": report.errors,
        "unsure": report.unsure_reasons,
        "bind_params": report.bind_params,
        "timing_ms": report.timing_ms,
    }
    with open(path, 'w') as f:
        json.dump(data, f, indent=2)
    print(f"📄 Report: {path}")


def build_parser():
    parser = argparse.ArgumentParser(description="Oracle→PostgreSQL Migration Agent v4")
    sub = parser.add_subparsers(dest="command", help="Command")

    # Common args
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--input", "-i", required=True)
    common.add_argument("--output", "-o", default=None)
    common.add_argument("--api-key", default=_default_api_key())
    common.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-2.5-pro"))
    common.add_argument("--safety-mode", choices=_SAFETY_MODES, default=_default_safety_mode())
    common.add_argument("--ddl", default=None)
    common.add_argument("--bind-format", choices=["psycopg2", "dollar", "colon", "npgsql"], default="npgsql")
    common.add_argument("--report", default=None)
    common.add_argument("--no-llm", action="store_true")

    sub.add_parser("translate", parents=[common], help="Translate standalone SQL")
    sub.add_parser("migrate", parents=[common], help="Full VB.NET/C# file migration")
    sub.add_parser("batch", parents=[common], help="Batch migrate directory")
    sub.add_parser("extract", parents=[common], help="Extract SQL from VB.NET/C#")
    sub.add_parser("validate", parents=[common], help="Validate PG SQL syntax")

    return parser


def main():
    parser = build_parser()

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 1

    cmd_map = {
        "translate": cmd_translate,
        "migrate": cmd_migrate,
        "batch": cmd_batch,
        "extract": cmd_extract,
        "validate": cmd_validate,
    }

    return cmd_map[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
