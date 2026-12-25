"""Validator agent: an independent, deterministic judge of a proposed repair.

It never sees the Investigator's reasoning or the Repairer's rationale, only the patch itself. It checks the patch scope and
the SQL policy, runs the whole pipeline with the patch in a throwaway copy of the warehouse, runs every data contract, and
measures the impact against the current outputs. The verdict is computed by code, so a persuasive explanation cannot pass it.
"""
from __future__ import annotations

import json

from ..guardrails import GuardrailViolation, check_patch, patch_digest, report_digest
from ..warehouse.contracts import run_contracts, summarize
from ..warehouse.db import Workspace
from ..warehouse.pipeline import PipelineError, run_pipeline
from ..warehouse.sqlpolicy import SqlPolicyError, check

IMPACT_TABLES = ["stg_payments", "stg_refunds", "stg_orders", "stg_order_lines", "fct_daily_revenue", "fct_category_sales", "dim_customer_ltv"]


def _count_diff(con, a: str, b: str) -> int:
    cols = ", ".join(r[0] for r in con.execute(f"DESCRIBE {a}").fetchall())
    return con.execute(f"SELECT (SELECT COUNT(*) FROM (SELECT {cols} FROM {a} EXCEPT ALL SELECT {cols} FROM {b})) + "
                       f"(SELECT COUNT(*) FROM (SELECT {cols} FROM {b} EXCEPT ALL SELECT {cols} FROM {a}))").fetchone()[0]


def validate(ws: Workspace, patch: dict) -> dict:
    report: dict = {"verdict": "fail", "contracts": [], "impact": {}, "errors": []}
    try:
        steps = check_patch(patch, ws.step_names())
    except GuardrailViolation as e:
        report["errors"].append(f"patch_scope:{e.rule}: {e.detail}")
        return _finish(report, patch.get("steps", {}) if isinstance(patch, dict) else {})
    allowed = set(ws.raw_tables())
    for name in ws.step_names():   # a step may read raw tables and any earlier step
        if name in steps:
            try:
                check(steps[name], allowed_tables=allowed, profile="transform")
            except SqlPolicyError as e:
                report["errors"].append(f"sql_policy:{name}:{e.rule}: {e.detail}")
        allowed.add(name)
    if report["errors"]:
        return _finish(report, steps)
    with ws.sandbox_copy() as sb:
        con = sb.connect_rw()
        try:
            con.execute("CREATE SCHEMA IF NOT EXISTS before_patch")
            for t in IMPACT_TABLES:
                con.execute(f"CREATE OR REPLACE TABLE before_patch.{t} AS SELECT * FROM {t}")
            try:
                run_pipeline(sb, overrides=steps, con=con)
            except PipelineError as e:
                report["errors"].append(f"pipeline:{e.step}: {e.detail}")
                return _finish(report, steps)
            results = run_contracts(sb, con=con)
            report["contracts"] = [r.to_dict() for r in results]
            impact = {}
            for t in IMPACT_TABLES:
                try:
                    impact[t] = {"rows_before": con.execute(f"SELECT COUNT(*) FROM before_patch.{t}").fetchone()[0],
                                 "rows_after": con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0],
                                 "rows_changed": _count_diff(con, t, f"before_patch.{t}")}
                except Exception as e:  # noqa: BLE001
                    impact[t] = {"error": str(e)[:120]}
            daily = con.execute("""SELECT a.date, b.gross_usd AS gross_before, a.gross_usd AS gross_after, b.net_usd AS net_before, a.net_usd AS net_after
                                   FROM fct_daily_revenue a JOIN before_patch.fct_daily_revenue b USING (date)
                                   WHERE a.gross_usd <> b.gross_usd OR a.net_usd <> b.net_usd ORDER BY a.date LIMIT 20""").fetchall()
            tot = con.execute("SELECT (SELECT SUM(net_usd) FROM before_patch.fct_daily_revenue), (SELECT SUM(net_usd) FROM fct_daily_revenue)").fetchone()
            impact["daily_revenue_changes"] = [[str(r[0])] + [float(x) for x in r[1:]] for r in daily]
            impact["net_revenue_total"] = {"before": float(tot[0] or 0), "after": float(tot[1] or 0)}
            report["impact"] = impact
            s = summarize(results)
            report["summary"] = s
            report["verdict"] = "pass" if s["all_errors_pass"] else "fail"
        finally:
            con.close()
    return _finish(report, steps)


def _finish(report: dict, steps: dict) -> dict:
    report["patch_sha256"] = patch_digest(steps)
    report["report_sha256"] = report_digest(report)
    report["failed_contracts"] = [c for c in report.get("contracts", []) if not c["passed"] and c["severity"] == "error"]
    return report


def feedback_for_repairer(report: dict) -> dict:
    """What the Repairer is told after a failed validation: which checks failed and with what numbers. No ground truth."""
    return {"errors": report.get("errors", []), "failed_contracts": [{k: c[k] for k in ("id", "detail", "failing")} for c in report.get("failed_contracts", [])],
            "impact": {k: v for k, v in report.get("impact", {}).items() if k != "daily_revenue_changes"}}


def summary_text(report: dict) -> str:
    return json.dumps({"verdict": report["verdict"], "errors": report.get("errors"), "failed": [c["id"] for c in report.get("failed_contracts", [])]})
