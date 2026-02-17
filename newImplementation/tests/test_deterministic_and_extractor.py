import json
import re
import sys
from pathlib import Path


NEW_IMPL_DIR = Path(__file__).resolve().parents[1]
if str(NEW_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(NEW_IMPL_DIR))

from deterministic import BindVariableMapper, run_postprocess, run_preprocess
from vb_extractor import Chunk, extract_queries_from_chunks, parse_extraction_response


def test_bind_mapper_converts_oracle_named_binds_to_npgsql():
    mapper = BindVariableMapper()
    sql = "SELECT * FROM workorder WHERE company_id = :COMPANYID AND status = :STATUS AND owner = :COMPANYID"
    converted = mapper.to_npgsql(sql)

    assert ":COMPANYID" not in converted
    assert ":STATUS" not in converted
    assert converted.count("@COMPANYID") == 2
    assert "@STATUS" in converted
    assert mapper.get_param_list() == ["COMPANYID", "STATUS"]


def test_add_months_handles_nested_function_arguments():
    sql = "SELECT ADD_MONTHS(TRUNC(order_date, 'MM'), 1) AS next_month_start FROM dual"
    result = run_preprocess(sql)

    assert "ADD_MONTHS(" not in result.sql.upper()
    assert "INTERVAL '1 month'" in result.sql
    assert "DATE_TRUNC('month', order_date)" in result.sql


def test_months_between_handles_nested_function_arguments():
    sql = "SELECT MONTHS_BETWEEN(LAST_DAY(a.dt), TRUNC(b.dt, 'MM')) AS months_diff FROM dual"
    result = run_preprocess(sql)

    assert "MONTHS_BETWEEN(" not in result.sql.upper()
    assert "AGE(LAST_DAY(a.dt), DATE_TRUNC('month', b.dt))" in result.sql
    assert re.search(r"EXTRACT\s*\(YEAR\s+FROM\s+AGE", result.sql, re.I)


def test_postprocess_normalizes_date_trunc_oracle_granularity_tokens():
    sql = "SELECT DATE_TRUNC('MM', order_date), DATE_TRUNC('YYYY', created_on), DATE_TRUNC('DD', closed_on)"
    result = run_postprocess(sql)

    assert "DATE_TRUNC('month', order_date)" in result.sql
    assert "DATE_TRUNC('year', created_on)" in result.sql
    assert "DATE_TRUNC('day', closed_on)" in result.sql


def test_nvl_converts_to_coalesce():
    sql = "SELECT NVL(doc_final_status, 'Pending') FROM workorder"
    result = run_preprocess(sql)
    assert "NVL(" not in result.sql.upper()
    assert "COALESCE(doc_final_status, 'Pending')" in result.sql


def test_nvl_handles_nested_expressions():
    sql = "SELECT NVL(TRIM(wo_status), 'Unknown') AS status FROM workorder"
    result = run_preprocess(sql)
    assert "NVL(" not in result.sql.upper()
    assert "COALESCE(TRIM(wo_status), 'Unknown')" in result.sql


def test_nvl_multiple_occurrences():
    sql = "SELECT NVL(a, '1'), NVL(b, '2') FROM t"
    result = run_preprocess(sql)
    assert result.sql.upper().count("COALESCE(") == 2
    assert "NVL(" not in result.sql.upper()


def test_decode_simple_two_pair():
    sql = "SELECT DECODE(status, 'A', 'Active', 'I', 'Inactive') FROM t"
    result = run_preprocess(sql)
    assert "DECODE(" not in result.sql.upper()
    assert "CASE status" in result.sql
    assert "WHEN 'A' THEN 'Active'" in result.sql
    assert "WHEN 'I' THEN 'Inactive'" in result.sql
    assert "END" in result.sql


def test_decode_with_default():
    sql = "SELECT DECODE(status, 'A', 'Active', 'Unknown') FROM t"
    result = run_preprocess(sql)
    assert "DECODE(" not in result.sql.upper()
    assert "CASE status" in result.sql
    assert "WHEN 'A' THEN 'Active'" in result.sql
    assert "ELSE 'Unknown'" in result.sql
    assert "END" in result.sql


def test_decode_with_nested_expression():
    sql = "SELECT DECODE(TRIM(status), 'A', 1, 'B', 2, 0) FROM t"
    result = run_preprocess(sql)
    assert "DECODE(" not in result.sql.upper()
    assert "CASE TRIM(status)" in result.sql
    assert "WHEN 'A' THEN 1" in result.sql
    assert "WHEN 'B' THEN 2" in result.sql
    assert "ELSE 0" in result.sql


def test_decode_multiple_in_same_query():
    sql = "SELECT DECODE(a, 1, 'x'), DECODE(b, 2, 'y') FROM t"
    result = run_preprocess(sql)
    assert result.sql.upper().count("CASE") == 2
    assert "DECODE(" not in result.sql.upper()


def test_sysdate_standalone_converts():
    sql = "SELECT * FROM workorder WHERE created_on < SYSDATE"
    result = run_preprocess(sql)
    assert "SYSDATE" not in result.sql.upper()
    assert "CURRENT_TIMESTAMP" in result.sql


def test_sysdate_in_trunc_converts():
    sql = "SELECT TRUNC(SYSDATE) FROM dual"
    result = run_preprocess(sql)
    assert "SYSDATE" not in result.sql.upper()
    assert "CURRENT_TIMESTAMP" in result.sql


def test_sysdate_arithmetic_still_works():
    """Existing preprocess_date_arithmetic handles SYSDATE-30; bare SYSDATE handles the rest."""
    sql = "SELECT SYSDATE - 30, SYSDATE FROM dual"
    result = run_preprocess(sql)
    assert "SYSDATE" not in result.sql.upper()
    assert "INTERVAL '30 days'" in result.sql
    assert result.sql.count("CURRENT_TIMESTAMP") == 2


def test_trunc_single_arg_date():
    sql = "SELECT * FROM workorder WHERE TRUNC(created_on) = TRUNC(CURRENT_TIMESTAMP)"
    result = run_preprocess(sql)
    assert "DATE_TRUNC('day', created_on)" in result.sql
    assert "DATE_TRUNC('day', CURRENT_TIMESTAMP)" in result.sql


def test_trunc_two_arg_with_format():
    sql = "SELECT TRUNC(order_date, 'MM') FROM workorder"
    result = run_preprocess(sql)
    assert "DATE_TRUNC('month', order_date)" in result.sql


def test_trunc_does_not_touch_numeric_trunc():
    """TRUNC(number) for numeric truncation should be left alone — PG has TRUNC for numbers too."""
    sql = "SELECT TRUNC(3.14159, 2) FROM dual"
    result = run_preprocess(sql)
    assert "TRUNC(3.14159, 2)" in result.sql


def test_extractor_skips_disallowed_connection_strings():
    chunk = Chunk(
        index=1,
        file_path="sample.vb",
        content="Public Function LoadData()\nEnd Function",
        start_line=1,
        end_line=2,
    )

    payload = {
        "output": [
            {
                "file_path": "sample.vb",
                "function_name": "LoadData",
                "line_span": "1-2",
                "reconstructed_sql": "SELECT 1 FROM dual",
                "dynamic_conditions": [],
                "connection_string": "OTHERConnectionString",
            }
        ]
    }

    def fake_llm_call(_system_prompt, _user_prompt):
        return json.dumps(payload)

    extracted = extract_queries_from_chunks([chunk], fake_llm_call)
    assert extracted == []


def test_parse_extraction_response_handles_none():
    assert parse_extraction_response(None) == []


def test_extractor_handles_none_llm_response():
    chunk = Chunk(
        index=1,
        file_path="sample.vb",
        content="Public Function LoadData()\nEnd Function",
        start_line=1,
        end_line=2,
    )

    def fake_llm_call(_system_prompt, _user_prompt):
        return None

    extracted = extract_queries_from_chunks([chunk], fake_llm_call)
    assert extracted == []


def test_full_pipeline_eliminates_oracle_remnants():
    """Representative SQL from the VB file — all Oracle constructs should be converted."""
    sql = (
        "SELECT DECODE(wo_status, 'W', 'Working', 'C', 'Completed', 'Unknown') AS status, "
        "NVL(doc_final_status, 'Pending') AS doc_status, "
        "TRUNC(SYSDATE) - TRUNC(WO_ISSUEDDATE) AS aging, "
        "NVL(hwo_status, '') AS hwo, "
        "SYSDATE AS current_dt "
        "FROM workorder "
        "WHERE created_on > SYSDATE - 30"
    )
    result = run_preprocess(sql)

    # No Oracle remnants should remain
    assert "DECODE(" not in result.sql.upper()
    assert "NVL(" not in result.sql.upper()
    assert "SYSDATE" not in result.sql.upper()

    # TRUNC( should be gone — all converted to DATE_TRUNC
    # Check no bare TRUNC( remains (but DATE_TRUNC is fine)
    assert not re.search(r'(?<!DATE_)TRUNC\(', result.sql), f"Bare TRUNC( found in: {result.sql}"

    # Correct PostgreSQL equivalents present
    assert "CASE wo_status" in result.sql
    assert "COALESCE(" in result.sql
    assert "CURRENT_TIMESTAMP" in result.sql
    assert "DATE_TRUNC('day'," in result.sql
    assert "INTERVAL '30 days'" in result.sql
