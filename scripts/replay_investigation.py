"""Replay the recorded model replies of a live run against a rebuilt workspace, with the current verification code.

    python scripts/replay_investigation.py <run_dir>/transcript_full-r1.jsonl unit_cents_01 inc-1209-104229

No API calls: the model's original replies are fed back in order. Shows whether a change to parsing or evidence checks would
have changed the outcome of a recorded investigation (the model is the same; only the code around it differs).
"""
import sys, json, tempfile, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from datarescue.warehouse.faults import suite, build
from datarescue.warehouse.contracts import run_contracts, snapshot_window
from datarescue.agents.investigator import investigate, InvestigatorConfig
from datarescue.llm import BaseLLM
from datarescue.guardrails import Audit

path, scen, prefix = sys.argv[1], sys.argv[2], sys.argv[3]
L = [json.loads(l) for l in open(path)]
outs = [x['output'] for x in L if x['agent'] == 'investigator' and x['user'].startswith(f"Incident {prefix}")]
class Replay(BaseLLM):
    model = "replay"
    def __init__(s): super().__init__(); s.i = 0
    def _raw(s, system, user):
        t = outs[s.i] if s.i < len(outs) else '{}'; s.i += 1
        return t, 1, 1, False
sc = next(s for s in suite() if s.id == scen)
d = tempfile.mkdtemp()
ws, truth = build(sc, d, ws_dir=os.path.join(d, 'ws'), truth_dir=os.path.join(d, 'truth'))
failing = [r.to_dict() for r in run_contracts(ws) if not r.passed]
con = ws.connect_ro(); win = snapshot_window(con); con.close()
inc = {"id": prefix, "title": "replay", "failing": failing, "window_start": win}
llm = Replay()
res = investigate(ws, inc, llm, Audit(os.path.join(d, 'audit.jsonl')), cfg=InvestigatorConfig())
print("replies:", len(outs), "used:", llm.i)
print({k: res.get(k) for k in ("status", "turns", "cause_category", "step", "rejected_conclusions")})
for e in res.get("evidence", []): print("  OK ", json.dumps(e)[:200])
for e in res.get("evidence_rejected", []): print("  BAD", json.dumps(e)[:300])
