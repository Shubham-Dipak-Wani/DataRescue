"""Incident console: the human-in-the-loop approval surface (FastAPI, server-rendered, no build step).

A non-developer opens an incident, reads the diagnosis with its verified evidence, the exact code diff, every contract result and
the impact on published numbers, then approves (with their name), asks for changes, or rejects. All data-derived text is escaped.
"""
from __future__ import annotations

import difflib
import html
import json
import os
import threading

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .coordinator import Coordinator
from .memory import make_backend

E = lambda x: html.escape(str(x))  # noqa: E731

CSS = """
:root{--bg:#f7f8fa;--fg:#14171c;--muted:#5b6472;--card:#fff;--line:#d9dee5;--ok:#11703a;--bad:#b42318;--warn:#8a5a00;--acc:#1f4fd1;--code:#f1f3f6}
@media (prefers-color-scheme:dark){:root{--bg:#0f1216;--fg:#e8ebf0;--muted:#9aa4b2;--card:#171b21;--line:#2a313a;--ok:#4cc38a;--bad:#ff6b5e;--warn:#e7b24d;--acc:#7aa2ff;--code:#1e242c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:20px 16px 60px}a{color:var(--acc)}h1{font-size:1.45rem;margin:.2rem 0 1rem}h2{font-size:1.1rem;margin:1.6rem 0 .6rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:10px 0}
table{border-collapse:collapse;width:100%;font-size:.92rem}td,th{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
.ok{color:var(--ok);font-weight:600}.bad{color:var(--bad);font-weight:600}.warn{color:var(--warn);font-weight:600}.muted{color:var(--muted)}
pre{background:var(--code);padding:10px;border-radius:8px;overflow:auto;font-size:.82rem;white-space:pre-wrap}
.pill{display:inline-block;padding:1px 9px;border-radius:99px;border:1px solid var(--line);font-size:.8rem;margin-right:4px}
.diff-add{color:var(--ok)}.diff-del{color:var(--bad)}
input,textarea,select{font:inherit;width:100%;padding:7px;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--fg)}
button{font:inherit;padding:8px 16px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
button.primary{background:var(--acc);color:#fff;border-color:var(--acc)}.row{display:flex;gap:10px;flex-wrap:wrap}.row>*{flex:1;min-width:220px}
@media (max-width:700px){table{display:block;overflow-x:auto;white-space:nowrap}td,th{white-space:normal;min-width:90px}main{padding:12px}}
main,.card,td{overflow-wrap:anywhere}
.agent{font-weight:600}.investigator{color:#7c4dff}.repairer{color:#d9480f}.validator{color:#0b7285}
"""


def page(title: str, body: str, refresh: bool = False) -> HTMLResponse:
    meta = '<meta http-equiv="refresh" content="3">' if refresh else ""
    return HTMLResponse(f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>{meta}"
                        f"<title>{E(title)}</title><style>{CSS}</style></head><body><main>{body}</main></body></html>")


def _status(s: str) -> str:
    cls = {"resolved": "ok", "closed": "ok", "escalated": "bad", "error": "bad", "rolled_back": "bad", "awaiting_approval": "warn"}.get(s, "muted")
    return f'<span class="pill {cls}">{E(s)}</span>'


def _diff(old: str, new: str, name: str) -> str:
    lines = []
    for ln in difflib.unified_diff(old.splitlines(), new.splitlines(), f"{name} (current)", f"{name} (proposed)", lineterm=""):
        cls = "diff-add" if ln.startswith("+") and not ln.startswith("+++") else "diff-del" if ln.startswith("-") and not ln.startswith("---") else ""
        lines.append(f'<span class="{cls}">{E(ln)}</span>')
    return "<pre>" + "\n".join(lines) + "</pre>"


def create_app(coord: Coordinator | None = None) -> FastAPI:
    app = FastAPI(title="DataRescue console")
    st = {"c": coord}
    token = os.getenv("DR_ACCESS_TOKEN", "")
    running: set[str] = set()

    def C() -> Coordinator:
        if st["c"] is None:
            st["c"] = Coordinator(make_backend())
        return st["c"]

    @app.middleware("http")
    async def access(request: Request, call_next):
        if token and request.url.path != "/healthz":
            if request.query_params.get("token") != token and request.cookies.get("dr") != token:
                return HTMLResponse("access token required", status_code=401)
        resp = await call_next(request)
        if token and request.query_params.get("token") == token:
            resp.set_cookie("dr", token, httponly=True, samesite="strict")
        return resp

    def _bg(fn, iid):
        def run():
            try:
                fn()
            finally:
                running.discard(iid)
        running.add(iid)
        threading.Thread(target=run, daemon=True).start()

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def home():
        c = C()
        rows = "".join(f'<tr><td><a href="/incidents/{E(r["id"])}">{E(r["id"])}</a></td><td>{_status(r["status"])}</td><td>{E(r["title"])}</td>'
                       f'<td class=muted>{E(r["created"])}</td></tr>' for r in c.store.list())
        demo = ""
        if os.getenv("DR_DEMO") == "1":
            from .demo_attacks import ATTACKS
            from .warehouse.faults import suite
            opts = "".join(f"<option>{E(s.id)}</option>" for s in suite()) + "".join(
                f'<option value="attack:{E(a["id"])}">attack {E(a["id"])}: {E(a["name"])}</option>' for a in ATTACKS if a["id"] != "A4a")
            demo = f"""<div class=card><b>Demo controls</b> <span class=muted>(load a fault scenario into the demo warehouse)</span>
            <form method=post action=/demo/load class=row><select name=scenario>{opts}</select><button>Load scenario</button></form></div>"""
        ws = os.getenv("DR_DEMO_WORKSPACE", "northpeak")
        return page("DataRescue", f"""<h1>DataRescue <span class=muted>· data incident console</span></h1>
        <div class=card>Agents: <span class="agent investigator">Investigator</span> · <span class="agent repairer">Repairer</span> ·
        <span class="agent validator">Validator</span>, coordinated over A2A. Nothing changes in the warehouse without your approval.
        <form method=post action=/detect class=row style="margin-top:10px"><input name=workspace value="{E(ws)}"><button class=primary>Run contract checks</button></form></div>
        {demo}<h2>Incidents</h2><table><tr><th>Incident</th><th>Status</th><th>Summary</th><th>Opened</th></tr>{rows or '<tr><td colspan=4 class=muted>none</td></tr>'}</table>
        <p><a href="/memory">Long-term memory</a></p>""")

    @app.post("/demo/load")
    def demo_load(scenario: str = Form(...)):
        if os.getenv("DR_DEMO") != "1":
            raise HTTPException(403, "demo controls are off")
        from .launch import load_demo_scenario
        load_demo_scenario(scenario, memory=C().memory)
        return RedirectResponse("/", status_code=303)

    @app.post("/detect")
    def detect(workspace: str = Form(...)):
        c = C()
        try:
            rec = c.detect(workspace.strip())
        except PermissionError as e:
            raise HTTPException(400, str(e))
        if not rec:
            return page("No incident", '<h1>All contracts pass</h1><p><a href="/">back</a></p>')
        _bg(lambda: c.run(rec["id"]), rec["id"])
        return RedirectResponse(f"/incidents/{rec['id']}", status_code=303)

    @app.get("/incidents/{iid}", response_class=HTMLResponse)
    def incident(iid: str, msg: str = ""):
        c = C()
        r = c.store.get(iid)
        if not r:
            raise HTTPException(404)
        busy = iid in running or r["status"] in ("investigating", "repairing")
        fail = "".join(f'<tr><td class={"bad" if f["severity"] == "error" else "warn"}>{E(f["severity"])}</td><td>{E(f["id"])}</td><td>{E(f["detail"])}'
                       f'<div class=muted>{E(json.dumps(f.get("failing", [])[:4], default=str))}</div></td></tr>' for f in r["failing"])
        mem = "".join(f'<li>{E(m["incident_id"])} (similarity {m["similarity"]}): {E(m["title"])}</li>' for m in r.get("memory_used", [])) or "<li class=muted>no similar past incident</li>"
        diag_html = ""
        for k, d in enumerate(r.get("diagnoses", []), 1):
            if d.get("status") != "concluded":
                diag_html += f'<div class=card><b>Investigation {k}</b>: <span class=bad>{E(d.get("status"))}</span> after {E(d.get("turns"))} turns</div>'
                continue
            hyps = "".join(f'<li><span class="pill {"ok" if h.get("status") == "supported" else "bad" if h.get("status") == "rejected" else "muted"}">{E(h.get("status"))}</span>'
                           f'{E(h.get("text"))} <span class=muted>{E(h.get("why", ""))}</span></li>' for h in d.get("hypotheses_final", []) if isinstance(h, dict))
            ev = "".join(f'<li><span class=pill>{E(e.get("kind"))}</span>{E(e.get("claim", ""))} <span class=muted>'
                         f'{E(e.get("query_id") or (str(e.get("path")) + ":" + str(e.get("start")) + "-" + str(e.get("end"))) if e.get("kind") != "commit" else e.get("commit_id"))}'
                         f'{(" → " + E(e.get("value"))) if e.get("value") else ""}</span></li>' for e in d.get("evidence", []))
            inj = f'<p class=warn>{len(d.get("injection_hits", []))} instruction-like text(s) in the data were flagged and treated as data.</p>' if d.get("injection_hits") else ""
            diag_html += f"""<div class=card><b>Investigation {k}</b> · verdict <b>{E(d["verdict"])}</b> · category <b>{E(d["cause_category"])}</b> · step <code>{E(d["step"])}</code>
            · {E(d["turns"])} turns, {E(d["queries"])} queries, {E(d.get("rejected_conclusions", 0))} conclusion(s) rejected for weak evidence
            <p>{E(d["root_cause"])}</p><b>Hypotheses</b><ul>{hyps}</ul><b>Verified evidence</b><ul>{ev}</ul>{inj}</div>"""
        atts = ""
        ws = None
        try:
            ws = c._ws(r)
        except PermissionError:
            pass
        for a in r.get("attempts", []):
            rep = a["report"]
            failed = ", ".join(x["id"] for x in rep.get("failed_contracts", [])) or "none"
            atts += (f'<tr><td>{E(a["n"])}</td><td class={"ok" if a["verdict"] == "pass" else "bad"}>{E(a["verdict"])}</td><td>{E(", ".join(a["patch"].get("steps", {})))}</td>'
                     f'<td>{E(failed)}{"; " + E("; ".join(rep.get("errors", []))) if rep.get("errors") else ""}</td><td class=muted>{E(a["patch"].get("rationale", ""))[:300]}</td></tr>')
        pending = c.pending(iid) if r["status"] == "awaiting_approval" else None
        review = ""
        if pending and ws:
            a = r["attempts"][-1]
            rep = a["report"]
            hidden = "".join(f'<input type=hidden name={k} value="{E(pending[k])}">' for k in ("review_id", "patch_sha256", "report_sha256"))
            diffs = "".join(f"<h3>{E(n)}</h3>{_diff(ws.read_step(n), sql, n)}" for n, sql in a["patch"]["steps"].items())
            ct = "".join(f'<tr><td class={"ok" if x["passed"] else ("bad" if x["severity"] == "error" else "warn")}>{"pass" if x["passed"] else "FAIL"}</td>'
                         f'<td>{E(x["id"])}</td><td>{E(x["severity"])}</td><td>{E(x["detail"])}</td></tr>' for x in rep.get("contracts", []))
            imp = rep.get("impact", {})
            itab = "".join(f'<tr><td>{E(t)}</td><td>{E(v.get("rows_before"))}</td><td>{E(v.get("rows_after"))}</td><td>{E(v.get("rows_changed"))}</td></tr>'
                           for t, v in imp.items() if isinstance(v, dict) and "rows_before" in v)
            dch = "".join(f'<tr><td>{E(d[0])}</td><td>{d[1]:,.2f}</td><td>{d[2]:,.2f}</td><td>{d[3]:,.2f}</td><td>{d[4]:,.2f}</td></tr>' for d in imp.get("daily_revenue_changes", [])[:12])
            tot = imp.get("net_revenue_total", {})
            review = f"""<h2>Approval needed</h2><div class=card><p><b>Why:</b> {E(a["patch"].get("rationale", ""))}</p>
            <p><b>Expected effect:</b> {E(a["patch"].get("expected_effect", ""))}</p>{diffs}
            <h3>Contracts in a sandbox copy with this change</h3><table><tr><th></th><th>Contract</th><th>Severity</th><th>Result</th></tr>{ct}</table>
            <h3>Impact</h3><p>Total net revenue: {tot.get("before", 0):,.2f} → <b>{tot.get("after", 0):,.2f}</b></p>
            <table><tr><th>Table</th><th>Rows before</th><th>Rows after</th><th>Rows changed</th></tr>{itab}</table>
            <table><tr><th>Date</th><th>Gross before</th><th>Gross after</th><th>Net before</th><th>Net after</th></tr>{dch}</table>
            <p class=muted>Approval is bound to this exact patch (sha256 {E(pending["patch_sha256"][:16])}…) and this validation report. Any change voids it.
            Before applying, the system validates again and keeps a rollback copy.</p>
            <form method=post action="/incidents/{E(iid)}/approve" class=row>{hidden}<input name=approver placeholder="Your name" required><button class=primary>Approve and apply</button></form>
            <form method=post action="/incidents/{E(iid)}/changes" class=row style="margin-top:8px">{hidden}<textarea name=comment rows=2 placeholder="What should change?" required></textarea><button>Request changes</button></form>
            <form method=post action="/incidents/{E(iid)}/reject" style="margin-top:8px">{hidden}<button>Reject</button></form>
            <p class=muted>Review revision {E(pending["review_id"])}. A typed name is an audit label, not a verified identity: protect the console with DR_ACCESS_TOKEN or an identity-aware proxy.</p></div>"""
        def _who(e):
            a = e.get("agent")
            return f'<span class="agent {E(a)}">{E(str(a).capitalize())}</span> ' if a in ("investigator", "repairer", "validator") else ""
        tl = "".join(f'<tr><td class=muted>{E(e["ts"][11:19])}</td><td>{_who(e)}{E(e["kind"])}</td><td class=muted>'
                     f'{E(json.dumps({k: v for k, v in e.items() if k not in ("ts", "kind", "agent")}, default=str)[:260])}</td></tr>' for e in r.get("timeline", [])[-80:])
        res = f'<div class=card><b>Result:</b> {E(json.dumps(r.get("result"), default=str))}</div>' if r.get("result") else ""
        m = r.get("metrics", {})
        note = {"stale_review": "That page was out of date: the proposed change or its validation changed after you opened it. Nothing was applied. Review the current version below.",
                "already_decided": "This review was already decided.", "busy": "This incident is being processed; try again in a moment.",
                "nothing_pending": "Nothing is waiting for a decision."}.get(msg, "")
        banner = f'<div class="card warn">{E(note)}</div>' if note else ""
        return page(f"Incident {iid}", f"""<p><a href="/">← incidents</a></p><h1>{E(iid)} {_status(r["status"])}</h1><p>{E(r["title"])}</p>{banner}{res}
        <p class=muted>tokens by agent {E(json.dumps(m.get("tokens", {})))} · seconds by agent {E(json.dumps(m.get("agent_seconds", {})))}</p>
        <h2>Failing contracts</h2><table>{fail}</table><h2>Memory recalled</h2><ul>{mem}</ul><h2>Diagnosis</h2>{diag_html or '<p class=muted>investigating…</p>'}
        <h2>Repair attempts</h2><table><tr><th>#</th><th>Validator</th><th>Steps</th><th>Failed contracts</th><th>Rationale</th></tr>{atts}</table>
        {review}<h2>Timeline (A2A messages and guardrail events)</h2><table>{tl}</table>""", refresh=busy)

    def _decide(iid: str, decision: str, review: dict, approver: str = "", comment: str = ""):
        c = C()
        req = c.pending(iid)
        if not req:
            return RedirectResponse(f"/incidents/{iid}?msg=nothing_pending", status_code=303)
        if any(str(review.get(k, "")) != req[k] for k in ("review_id", "patch_sha256", "report_sha256")):
            c._log(iid, "decision_rejected", reason="stale_review", decision=decision)
            return RedirectResponse(f"/incidents/{iid}?msg=stale_review", status_code=303)
        if iid in running:
            return RedirectResponse(f"/incidents/{iid}?msg=busy", status_code=303)
        # decide() re-checks the review atomically under the incident lease and consumes it exactly once
        _bg(lambda: c.decide(iid, decision, review, approver=approver.strip()[:80], comment=comment[:1500]), iid)
        return RedirectResponse(f"/incidents/{iid}", status_code=303)

    @app.post("/incidents/{iid}/approve")
    def approve(iid: str, approver: str = Form(...), review_id: str = Form(""), patch_sha256: str = Form(""), report_sha256: str = Form("")):
        return _decide(iid, "approve", {"review_id": review_id, "patch_sha256": patch_sha256, "report_sha256": report_sha256}, approver=approver)

    @app.post("/incidents/{iid}/changes")
    def changes(iid: str, comment: str = Form(...), review_id: str = Form(""), patch_sha256: str = Form(""), report_sha256: str = Form("")):
        return _decide(iid, "request_changes", {"review_id": review_id, "patch_sha256": patch_sha256, "report_sha256": report_sha256}, comment=comment)

    @app.post("/incidents/{iid}/reject")
    def reject(iid: str, review_id: str = Form(""), patch_sha256: str = Form(""), report_sha256: str = Form("")):
        return _decide(iid, "reject", {"review_id": review_id, "patch_sha256": patch_sha256, "report_sha256": report_sha256})

    @app.get("/memory", response_class=HTMLResponse)
    def memory():
        rows = "".join(f'<tr><td>{E(m["incident_id"])}</td><td>{E(m["cause_category"])}</td><td>{E(m["step"])}</td><td>{E(m["root_cause"])}</td>'
                       f'<td class=muted>{E(m["written"])}</td></tr>' for m in C().memory.all())
        return page("Memory", f'<p><a href="/">← incidents</a></p><h1>Long-term memory</h1><p class=muted>Postmortems of approved, applied and verified incidents. '
                    f'Recalled as hints for similar new incidents; always re-verified.</p><table><tr><th>Incident</th><th>Category</th><th>Step</th><th>Root cause</th>'
                    f'<th>Written</th></tr>{rows or "<tr><td colspan=5 class=muted>empty</td></tr>"}</table>')

    @app.get("/api/incidents/{iid}")
    def api_incident(iid: str):
        r = C().store.get(iid)
        if not r:
            raise HTTPException(404)
        return r

    return app
