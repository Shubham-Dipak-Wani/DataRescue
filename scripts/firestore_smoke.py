#!/usr/bin/env python3
"""Proves an approval survives a full process restart against REAL Firestore (unit tests use a file store and a fake client).

    gcloud auth application-default login
    DR_FIRESTORE_PROJECT=<project> python scripts/firestore_smoke.py

Process 1 runs an incident to the approval interrupt and exits. Process 2 (a new Python process) finds the pending approval in
Firestore, approves it, and checks the repaired warehouse against the hidden truth. Uses the scripted test model, so no API key.
Deletes what it wrote.
"""
import json, os, subprocess, sys, tempfile, textwrap

ROOT = os.path.join(os.path.dirname(__file__), "..")
TMP = tempfile.mkdtemp(prefix="dr-fs-smoke-")
ENV = dict(os.environ, DR_WORKSPACES=os.path.join(TMP, "workspaces"), DR_APPROVAL_SECRET="smoke-" + os.urandom(12).hex(),
           DR_AGENT_TOKEN="smoke-" + os.urandom(12).hex(), PYTHONPATH=os.pathsep.join([os.path.join(ROOT, "src"), os.path.join(ROOT, "tests"), os.path.join(ROOT, "evals")]))
PRE = f"""
import json, os
from datarescue.agents.a2a_common import LocalServer
from datarescue.agents.services import investigator_app, repairer_app, validator_app
from datarescue.coordinator import Coordinator, Settings
from datarescue.llm import ScriptedLLM
from datarescue.memory import FirestoreBackend
from datarescue.warehouse.faults import by_id, build
from scripted import scripted
sc = by_id("enum_01")
llm = ScriptedLLM(scripted(sc))
srv = [LocalServer(lambda u: investigator_app(u, llm=llm)), LocalServer(lambda u: repairer_app(u, llm=llm)), LocalServer(lambda u: validator_app(u))]
backend = FirestoreBackend(os.environ["DR_FIRESTORE_PROJECT"])
coord = Coordinator(backend, Settings(srv[0].url, srv[1].url, srv[2].url, artifacts_dir={os.path.join(TMP, 'artifacts')!r}))
"""


def run(code):
    r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True, env=ENV, cwd=ROOT)
    if r.returncode:
        sys.exit(r.stderr[-3000:])
    return json.loads(r.stdout.strip().splitlines()[-1])


a = run(PRE + f"""
build(sc, {TMP!r}, ws_dir=os.path.join(os.environ["DR_WORKSPACES"], "smoke_enum"), truth_dir={os.path.join(TMP, 'truth')!r})
rec = coord.detect("smoke_enum", scenario=sc.id)
out = coord.run(rec["id"])
print(json.dumps({{"iid": rec["id"], "outcome": out["outcome"]}}))
""")
print("process 1:", a)
assert a["outcome"] == "awaiting_approval"
b = run(PRE + f"""
import sys; sys.path.insert(0, "evals")
from grading import compare_to_truth, all_match
iid = {a['iid']!r}
pending = coord.pending(iid) is not None
out = coord.approve(iid, "smoke-test")
from datarescue.warehouse.db import Workspace
ws = Workspace(os.path.join(os.environ["DR_WORKSPACES"], "smoke_enum"))
ok = all_match(compare_to_truth(ws.db_path, {os.path.join(TMP, 'truth', 'warehouse.duckdb')!r}, ws.step_names()))
for col, i in [("incidents", iid), ("checkpoints", iid), ("memory", iid)]:
    backend.delete(col, i)
print(json.dumps({{"pending_found_after_restart": pending, "outcome": out["outcome"], "matches_truth": ok}}))
""")
print("process 2:", b)
assert b == {"pending_found_after_restart": True, "outcome": "applied", "matches_truth": True}
print("OK: the approval interrupt survived a process restart in Firestore, and the applied repair matches the hidden truth.")
