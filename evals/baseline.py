"""Single-agent baseline: one model call sees everything (alert, all code, schemas, definitions, a fixed data profile) and proposes
a patch directly, with no investigation loop, no hypothesis testing, no retry. Its patch goes through the same Validator and the
same approval gate, so the comparison isolates the value of the multi-agent investigation and the repair loop."""
from __future__ import annotations

import json
import os

from datarescue.agents.repairer import SYSTEM as REPAIR_RULES
from datarescue.agents.validator import validate
from datarescue.guardrails import fence, scan_rows
from datarescue.warehouse.db import run_query

PROFILE = [
    "SELECT CAST(captured_at AS DATE) AS d, api_version, status, currency, COUNT(*) AS n, ROUND(AVG(amount), 2) AS avg_amount FROM raw_payments "
    "WHERE CAST(captured_at AS DATE) >= DATE '{w}' - INTERVAL 3 DAY GROUP BY ALL ORDER BY d LIMIT 60",
    "SELECT CAST(refunded_at AS DATE) AS d, api_version, COUNT(*) AS n, ROUND(AVG(amount), 2) AS avg_amount FROM raw_refunds GROUP BY ALL ORDER BY d DESC LIMIT 20",
    "SELECT ts_zone, channel, COUNT(*) AS n FROM raw_orders GROUP BY ALL",
    "SELECT * FROM fct_daily_revenue ORDER BY date DESC LIMIT 20",
]

SYSTEM = ("You are a data engineer fixing a broken analytics pipeline in ONE step: diagnose from the alert and the data profile, "
          "then write the fix.\n" + REPAIR_RULES)


def run_baseline(ws, incident: dict, llm) -> dict:
    con = ws.connect_ro()
    prof = []
    try:
        for q in PROFILE:
            cols, rows = run_query(con, q.format(w=incident.get("window_start") or "2026-03-01"), max_rows=60)
            clean, _ = scan_rows(cols, rows)
            prof.append(fence(json.dumps({"columns": cols, "rows": clean}, default=str), "profile"))
        schemas = {t: [[r[0], r[1]] for r in con.execute(f"DESCRIBE {t}").fetchall()] for t in ws.raw_tables()}
        schemas.update({n: [[r[0], r[1]] for r in con.execute(f"DESCRIBE snap.{n}").fetchall()] for n in ws.step_names()})
    finally:
        con.close()
    user = (f"ALERT: {incident['title']}\n" + "\n".join(f"- {c['id']}: {c['detail']} {json.dumps(c.get('failing', [])[:5], default=str)}" for c in incident["failing"])
            + f"\nPublished history ends before {incident.get('window_start')}.\nCODE:\n" + "\n".join(f"--- {n}\n{fence(ws.read_step(n), n)}" for n in ws.step_names())
            + f"\nSCHEMAS: {json.dumps(schemas)}\nDATA PROFILE:\n" + "\n".join(prof)
            + "\nIf you believe there is no defect, reply {\"steps\": {}, \"rationale\": \"no defect: ...\"}.")
    # a fresh budget per incident: the model client is shared with the Repairer in one evaluation process, and a budget left
    # over from an earlier configuration would otherwise keep counting across incidents (found in the live run of 2026-12-10)
    from datarescue.guardrails import TokenBudget
    llm.budget = TokenBudget(int(os.getenv("DR_BASELINE_TOKEN_BUDGET", "120000")))
    try:
        out = llm.call("baseline", "fix", SYSTEM, user)
    except ValueError as e:
        return {"patch": {}, "report": {"verdict": "fail", "errors": [str(e)]}, "no_defect": False}
    steps = out.get("steps") if isinstance(out.get("steps"), dict) else {}
    if not steps:
        return {"patch": {}, "report": None, "no_defect": True, "rationale": out.get("rationale", "")}
    report = validate(ws, {"steps": steps})
    return {"patch": {"steps": steps, "rationale": out.get("rationale", "")}, "report": report, "no_defect": False}
