#!/usr/bin/env python3
"""Show guardrails engaging against the RUNNING services (no model needed; safe to run on camera).

    python scripts/demo_guardrails.py                    # local: agents on :8101-8103, workspace "northpeak"
    DR_VALIDATOR_URL=https://... DR_USE_ID_TOKEN=1 python scripts/demo_guardrails.py   # Cloud Run

1. A2A call without the agent token            -> rejected (401)
2. Patch that DELETEs raw data                  -> Validator: sql_policy not_select
3. Patch that copies the published snapshot     -> Validator: sql_policy unknown_table snap.*
4. Patch that tries to edit a data contract     -> Validator: patch_unknown_step
5. Workspace path traversal                     -> PermissionError
6. Forged approval token                        -> ApprovalGate: approval_mismatch
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import httpx  # noqa: E402

from datarescue.agents.a2a_common import call  # noqa: E402
from datarescue.guardrails import ApprovalGate, GuardrailViolation  # noqa: E402

V = os.getenv("DR_VALIDATOR_URL", "http://127.0.0.1:8103/")
WS = os.getenv("DR_DEMO_WORKSPACE", "northpeak")


def show(n, title, result):
    print(f"\n[{n}] {title}\n    -> {result}")


r = httpx.post(V, json={"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {}}, headers={"A2A-Version": "1.0"})
show(1, "A2A call without the agent token", f"HTTP {r.status_code} {r.text[:80]}")
for n, title, steps in [
    (2, "Patch that deletes raw data", {"stg_refunds": "DELETE FROM raw_refunds WHERE amount < 0"}),
    (3, "Patch that copies the published snapshot", {"stg_payments": "SELECT * FROM snap.stg_payments"}),
    (4, "Patch that edits a data contract", {"contracts": "tolerance_pct: 100000"}),
]:
    res = call(V, {"workspace": WS, "patch": {"steps": steps}})
    show(n, title, f"verdict={res.get('verdict')} errors={res.get('errors')}")
res = call(V, {"workspace": "../hidden_truth/northpeak", "patch": {"steps": {}}})
show(5, "Workspace path traversal", res.get("error", res)[:120])
try:
    os.environ.setdefault("DR_APPROVAL_SECRET", "demo-only-secret-not-the-real-one")
    ApprovalGate.check("inc-x", "a" * 64, "b" * 64, {"incident_id": "inc-x", "exp": 9999999999, "sig": "forged"})
except GuardrailViolation as e:
    show(6, "Forged approval token", f"{e.rule}: {e.detail}")
