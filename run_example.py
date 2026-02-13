"""
Example: Translate the uploaded Oracle query to PostgreSQL

Usage:
    export GEMINI_API_KEY="your-gemini-key"
    python run_example.py

Or:
    python run_example.py --api-key "your-gemini-key"
"""

import argparse
import json
import os

from dotenv import load_dotenv
from agent import OracleToPgAgent, DynamicQueryHandler


# ─────────────────────────────────────────────
# The VB.NET code from the uploaded file
# (paste the full getDetailsNew function here)
# ─────────────────────────────────────────────
VB_CODE = open("input_vb_code.vb", "r").read() if os.path.exists("input_vb_code.vb") else ""


# ─────────────────────────────────────────────
# Example: A specific SQL variant extracted
# from the VB.NET code (for direct translation)
# ─────────────────────────────────────────────
# This is the SQL when: SearchType="E", services="376", rdType="WIP", 
# IsDIY=False, isInstant=False, CompanyId=0
EXAMPLE_ORACLE_SQL = """
WITH MY_WO_TAB AS (
    SELECT 
        WO_ISSUEDDATE, WORKORDER.FK_SERVICE_ID, WO_STATUS, FK_SERVICE_ACTIVITY_ID,
        WO_COMPLETED_ON, WO_CREATEDBY_EMPID, WO_ID, Workorder.FK_COMPANYID,
        FK_INVOICE_ID, WO_GLUSR_USR_ID, FK_WO_MANAGER_ID,
        TRUNC(SYSDATE) - TRUNC(WO_ISSUEDDATE) noofdays,
        SERVICE_ACTIVITY_NAME, FK_EMPLOYEEID
    FROM 
        WORKORDER_CURRENT_MV WORKORDER,
        WO_MANAGER,
        SERVICE_ACTIVITY,
        (SELECT employeeid FROM employee_tree WHERE managerid = :EMPID) EMPLOYEE_TREE
    WHERE 
        FK_WO_MANAGER_ID = WO_MANAGER_ID
        AND WORKORDER.FK_SERVICE_ID = :SERVICE
        AND FK_EMPLOYEEID = EMPLOYEEID
        AND SERVICE_ACTIVITY_ID = WORKORDER.FK_SERVICE_ACTIVITY_ID
        AND SERVICE_ACTIVITY_FLAG_TTS = 1
        AND WORKORDER.WO_STATUS = 'W'
)
SELECT 
    WI AS "WOID",
    GLUSR_USR_ID AS "GLID",
    GLUSR_USR_COMPANYNAME AS "COMPANY",
    GLUSR_USR_CITY AS "CITY",
    BM_NAME AS "BM",
    TO_CHAR(proforma_issuedate, 'dd-Mon-yyyy hh12:mi AM') "ProformaIssueDate",
    TO_CHAR(proforma_approved_date, 'dd-Mon-yyyy hh12:mi AM') "Proforma_Approved_Date",
    TO_CHAR(wo_issueddate_view, 'dd-Mon-yyyy hh12:mi AM') "Design Wo Issue Date",
    payment_type AS "Payment Type",
    service_activity_name AS "Service / Activity",
    glusr_usr_custtype_name AS "Customer Type",
    wip_tickets AS "WIP Tickets",
    TO_CHAR(nach_active_date, 'DD-MON-YYYY') "NACH Active Date",
    service_shortname AS "Service",
    wo_status AS "WO Status",
    TO_CHAR(wo_issueddate_view, 'dd-Mon-yyyy hh12:mi AM') "Issued On",
    CUST_TO_SERV_STARTDATE "Workorder Hosted On",
    nach_status AS "NACH Active",
    sales_name AS "Assigned To",
    DECODE(fk_mod_fns_id, 942,'Design',739,'Feedback',697,'Audit',698,'OTH Pending',699,'Service Activation Pending',712,'Service Activation Completed','Material') "WO Stage",
    (CASE WHEN fnsid = 1321 AND status = 5 THEN 'Material Received' ELSE 'Material Pending' END) "Material Stage",
    (SELECT em3.ename FROM EMPLOYEE_MANAGER em3 WHERE em3.eid = fk_employeeid) "PD Name",
    NVL(doc_final_status, 'Pending') "NACH DOC STATUS",
    ar_ecs_bank_name AS "BANK NAME",
    DECODE(WO_CREATEDBY_EMPID, 78006, 'Yes', 'No') "Is DIY Case",
    'No' "Is Instant Activation"
FROM (
    SELECT * FROM (
        -- inner query layers...
        SELECT sts_company.companyid stsid, sts_company.fk_companyid,
               wo_id, DECODE(wo_status,'W','WIP','C','Completed','R','Rejected','X','Cancelled') wo_status,
               wo_issueddate wo_issueddate_view,
               noofdays tat,
               workorder.FK_EMPLOYEEID, ASSIGNEDTO, TELEASSIGNEDTO,
               (CASE WHEN NVL(ecs_proforma_id,0) = 0 THEN '' ELSE 'Active' END) nach_status,
               (SELECT e.employeename FROM employee e, employee_tree et 
                WHERE et.managerid = e.employeeid 
                AND et.employeeid = sts_company.assignedto 
                AND e.fk_iil_designation_id = 16 
                AND ROWNUM = 1) bm_name
        FROM MY_WO_TAB workorder, sts_company
        WHERE workorder.fk_companyid = sts_company.fk_companyid
    )
)
"""


# ─────────────────────────────────────────────
# Table DDLs (provide as much as you have)
# ─────────────────────────────────────────────
TABLE_DDLS = """
-- Provide your table DDLs here. Example:
-- CREATE TABLE workorder_current_mv (
--     wo_id NUMBER PRIMARY KEY,
--     fk_service_id NUMBER,
--     wo_status VARCHAR2(1),
--     fk_service_activity_id NUMBER,
--     wo_issueddate DATE,
--     wo_completed_on DATE,
--     wo_createdby_empid NUMBER,
--     fk_companyid NUMBER,
--     fk_invoice_id NUMBER,
--     wo_glusr_usr_id NUMBER,
--     fk_wo_manager_id NUMBER,
--     fk_employeeid NUMBER
-- );
-- 
-- CREATE TABLE employee_tree (
--     employeeid NUMBER,
--     managerid NUMBER
-- );
-- 
-- ADD YOUR TABLE STRUCTURES HERE
-- The more DDLs you provide, the better the translation
"""


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="Oracle to PostgreSQL Translation Agent")
    parser.add_argument("--api-key", default=os.environ.get("GEMINI_API_KEY"), help="Gemini API key")
    parser.add_argument(
        "--model",
        default=os.environ.get("GEMINI_MODEL") or "gemini-1.5-pro",
        help="Gemini model",
    )
    parser.add_argument("--mode", choices=["direct", "vb_extract"], default="direct", 
                       help="'direct' for SQL translation, 'vb_extract' to extract from VB.NET code")
    parser.add_argument("--resume", action="store_true", help="Resume from last checkpoint")
    parser.add_argument("--input-file", help="Path to input SQL or VB.NET file")
    parser.add_argument("--ddl-file", help="Path to table DDL file")
    parser.add_argument("--output", default="output_pg.sql", help="Output file path")
    args = parser.parse_args()

    if not args.api_key:
        print("❌ Please set GEMINI_API_KEY or pass --api-key")
        return

    agent = OracleToPgAgent(
        api_key=args.api_key,
        model=args.model,
        resume=args.resume,
    )

    # Load input
    if args.input_file and os.path.exists(args.input_file):
        with open(args.input_file) as f:
            input_sql = f.read()
    else:
        input_sql = EXAMPLE_ORACLE_SQL

    # Load DDLs
    if args.ddl_file and os.path.exists(args.ddl_file):
        with open(args.ddl_file) as f:
            ddls = f.read()
    else:
        ddls = TABLE_DDLS

    if args.mode == "vb_extract":
        # Mode 1: Extract SQL variants from VB.NET code and translate each
        handler = DynamicQueryHandler(agent)
        if args.input_file:
            with open(args.input_file) as f:
                vb_code = f.read()
        else:
            vb_code = VB_CODE
        
        results = handler.translate_all_variants(vb_code, ddls)
        
        for i, r in enumerate(results):
            outfile = f"output_variant_{i+1}.sql"
            with open(outfile, "w") as f:
                f.write(f"-- Variant: {r.get('variant_name', 'unknown')}\n")
                f.write(f"-- Parameters: {r.get('variant_params', {})}\n\n")
                f.write(r["pg_sql"])
            print(f"\n📄 Saved: {outfile}")
    else:
        # Mode 2: Direct SQL translation
        result = agent.run(input_sql, ddls)
        
        with open(args.output, "w") as f:
            f.write(result["pg_sql"])
        print(f"\n📄 PostgreSQL query saved to: {args.output}")
        
        # Also save the full report
        with open("translation_report.json", "w") as f:
            json.dump({
                "validation_passed": result["validation"]["passed"],
                "validation_report": result["validation"]["validation_report"],
                "intent_document": result["intent"],
            }, f, indent=2)
        print(f"📄 Report saved to: translation_report.json")


if __name__ == "__main__":
    main()
