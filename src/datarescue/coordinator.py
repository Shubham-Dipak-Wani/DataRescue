"""Coordinator: the incident workflow, as a LangGraph graph with a durable checkpointer.

detect -> recall memory -> investigate (A2A) -> repair (A2A) -> validate (A2A) --fail--> repair ... (max N)
                                 ^                                     |  still failing after N
                                 +-------- re-investigate once <-------+  (the diagnosis itself may be wrong: re-plan)
validate --pass--> human_review (interrupt) --approve--> apply (token check, re-validate, snapshot) --> verify --> remember
                         |  request changes -> repair        |  post-apply contracts fail -> automatic rollback
                         |  reject -> closed                 |  validation changed since approval -> back to human
Only the apply node can write the warehouse, and only with a valid approval token for the exact patch and report.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import dataclass, field
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .guardrails import ApprovalGate, Audit, GuardrailViolation, patch_digest, report_digest
from .knowledge import read_lines
from .memory import Busy, DurableSaver, IncidentMemory, IncidentStore, Leases
from .warehouse.contracts import load_spec, run_contracts, summarize
from .warehouse.db import Workspace
from .warehouse.pipeline import PipelineError, run_pipeline
from .agents.a2a_common import workspace_root
from .agents.validator import feedback_for_repairer
from .warehouse.sync import WorkspaceSync


@dataclass
class Settings:
    investigator_url: str = field(default_factory=lambda: os.getenv("DR_INVESTIGATOR_URL", "http://127.0.0.1:8101/"))
    repairer_url: str = field(default_factory=lambda: os.getenv("DR_REPAIRER_URL", "http://127.0.0.1:8102/"))
    validator_url: str = field(default_factory=lambda: os.getenv("DR_VALIDATOR_URL", "http://127.0.0.1:8103/"))
    artifacts_dir: str = field(default_factory=lambda: os.path.join(os.getenv("DR_DATA_DIR", "./var"), "artifacts"))
    max_repair_attempts: int = 3
    allow_reinvestigation: bool = True
    use_memory: bool = True
    memory_scan_on_recall: bool = True
    investigator_max_steps: int = 14


class State(TypedDict, total=False):
    incident_id: str
    attempt: int                 # repair attempts in the current diagnosis cycle
    total_attempts: int
    reinvestigated: bool
    feedback: list               # validator / human feedback for the next repair
    route: str
    outcome: str
    patch_sha: str
    report_sha: str
    review_seq: int              # increases every time a new review is requested (deterministic review revision)


def _agent_caller() -> Callable[[str, dict], dict]:
    from .agents.a2a_common import call
    return call


class Coordinator:
    def __init__(self, backend, settings: Settings | None = None, caller: Callable[[str, dict], dict] | None = None, audit: Audit | None = None):
        self.s = settings or Settings()
        self.backend = backend
        self.store = IncidentStore(backend)
        self.memory = IncidentMemory(backend, scan_on_recall=self.s.memory_scan_on_recall)
        self.call = caller or _agent_caller()
        self.audit = audit or Audit()
        self.sync = WorkspaceSync()
        self.leases = Leases(backend)
        self.graph = self._build(DurableSaver(backend))

    # ------------------------------------------------------------ helpers
    def _ws(self, rec: dict) -> Workspace:
        ws_id = rec["workspace"]
        if self.sync.enabled and "/" not in ws_id and not ws_id.startswith("."):
            self.sync.pull(ws_id, os.path.join(os.path.realpath(os.getenv("DR_WORKSPACES", "./var/workspaces")), ws_id))
        return Workspace(workspace_root(ws_id))

    def _log(self, iid: str, event: str, **kv) -> None:
        self.audit.log(event, incident_id=iid, **kv)
        self.store.event(iid, event, **{k: v for k, v in kv.items() if k != "incident_id"})

    def _a2a(self, iid: str, agent: str, url: str, payload: dict) -> dict:
        t0 = time.time()
        self._log(iid, "a2a_request", agent=agent, url=url, keys=sorted(payload))
        res = self.call(url, payload)
        secs = round(time.time() - t0, 2)
        if isinstance(res, dict) and res.get("error"):
            self._log(iid, "a2a_error", agent=agent, error=str(res["error"])[:300], seconds=secs)
            raise RuntimeError(f"{agent} failed: {res['error']}")
        rec = self.store.get(iid)
        m = rec.get("metrics", {})
        m.setdefault("agent_seconds", {}).setdefault(agent, 0)
        m["agent_seconds"][agent] = round(m["agent_seconds"][agent] + secs, 2)
        if isinstance(res, dict) and res.get("usage"):
            u = res["usage"]
            for key, val in (("tokens", u.get("total_tokens", 0)), ("prompt_tokens", u.get("prompt_tokens", 0)),
                             ("completion_tokens", u.get("completion_tokens", 0)), ("llm_calls", u.get("calls", 0)),
                             ("calls_tokens_measured", u.get("calls_tokens_measured", 0)), ("calls_tokens_estimated", u.get("calls_tokens_estimated", 0))):
                m.setdefault(key, {}).setdefault(agent, 0)
                m[key][agent] += val
            if u.get("models"):
                m.setdefault("models", {})[agent] = u["models"]
        self.store.update(iid, metrics=m)
        self._log(iid, "a2a_response", agent=agent, seconds=secs, summary=_short(res))
        return res

    def _repair_request(self, rec: dict, diag: dict, feedback: list) -> dict:
        ws = self._ws(rec)
        con = ws.connect_ro()
        try:
            schemas = {t: [[r[0], r[1]] for r in con.execute(f"DESCRIBE {t}").fetchall()] for t in ws.raw_tables()}
            schemas.update({f"{n} (published output schema)": [[r[0], r[1]] for r in con.execute(f"DESCRIBE snap.{n}").fetchall()] for n in ws.step_names()})
        finally:
            con.close()
        spec = load_spec()
        return {"diagnosis": {k: diag.get(k) for k in ("cause_category", "step", "root_cause", "first_bad_date", "evidence")},
                "code": {n: ws.read_step(n) for n in ws.step_names()}, "schemas": schemas,
                "definitions": "\n".join(read_lines(ws.root, "docs/definitions.md")),
                "contracts_summary": "\n".join(f"- {c['id']} ({c['severity']}): {c['description']}" for c in spec),
                "feedback": feedback}

    # ------------------------------------------------------------ graph
    def _build(self, saver):
        def recall(state: State) -> State:
            iid = state["incident_id"]
            rec = self.store.get(iid)
            hints = self.memory.recall(rec) if self.s.use_memory else []
            for q in self.memory.quarantined:
                self._log(iid, "memory_quarantined", memory_incident=q["incident_id"], flags=q["flags"])
            self.memory.quarantined.clear()
            self.store.update(iid, memory_used=[{"incident_id": h["incident_id"], "similarity": h["similarity"], "title": h["title"]} for h in hints],
                              status="investigating")
            self._log(iid, "memory_recall", hits=[(h["incident_id"], h["similarity"]) for h in hints])
            return {"attempt": 0, "total_attempts": 0, "reinvestigated": False, "feedback": []}

        def investigate(state: State) -> State:
            iid = state["incident_id"]
            rec = self.store.get(iid)
            hints = self.memory.recall(rec) if self.s.use_memory else []
            prior = ""
            if state.get("reinvestigated"):
                prior = ("Repairs based on the previous diagnosis failed validation repeatedly. Treat that diagnosis as possibly wrong. "
                         "Validator results: " + json.dumps(state.get("feedback", [])[-3:], default=str)[:2500])
            res = self._a2a(iid, "investigator", self.s.investigator_url, {
                "workspace": rec["workspace"], "max_steps": self.s.investigator_max_steps, "prior_feedback": prior,
                "incident": {"id": iid, "title": rec["title"], "failing": rec["failing"], "window_start": rec["window_start"]},
                "memory_hints": [{k: h.get(k) for k in ("incident_id", "title", "cause_category", "step", "root_cause", "fix_summary")} for h in hints],
                "memory_corpus": [m for m in self.memory.corpus() if m["incident_id"] != iid] if self.s.use_memory else []})
            for q in self.memory.quarantined:
                self._log(iid, "memory_quarantined", memory_incident=q["incident_id"], flags=q["flags"])
            self.memory.quarantined.clear()
            for e in res.pop("audit", [])[-60:]:
                if e["event"] in ("injection_flagged", "sql_blocked", "read_denied", "conclusion_rejected"):
                    self.store.event(iid, e["event"], **{k: v for k, v in e.items() if k not in ("ts", "event", "incident_id")})
            self.store.append(iid, "diagnoses", res)
            if res.get("status") != "concluded":
                self.store.update(iid, status="escalated", result={"outcome": "escalated_inconclusive"})
                self._log(iid, "escalated", reason="investigation inconclusive")
                return {"route": "end", "outcome": "escalated_inconclusive"}
            if res["verdict"] == "no_defect" and any(f["severity"] == "error" for f in rec["failing"]):
                # an agent may not close an incident while a blocking contract fails: only a person can (guardrail G9)
                self.store.update(iid, status="escalated", result={"outcome": "escalated_disputed_no_defect", "root_cause": res["root_cause"]})
                self._log(iid, "escalated", reason="agent concluded no_defect while error-severity contracts fail; needs a person")
                return {"route": "end", "outcome": "escalated_disputed_no_defect"}
            if res["verdict"] == "no_defect":
                self.store.update(iid, status="closed", result={"outcome": "closed_no_defect", "root_cause": res["root_cause"]})
                self._log(iid, "closed_no_defect", root_cause=res["root_cause"][:300])
                return {"route": "end", "outcome": "closed_no_defect"}
            self.store.update(iid, status="repairing")
            return {"route": "repair", "attempt": 0, "feedback": [f for f in state.get("feedback", []) if f.get("from") == "human"]}

        def repair(state: State) -> State:
            iid = state["incident_id"]
            rec = self.store.get(iid)
            diag = rec["diagnoses"][-1]
            req = self._repair_request(rec, diag, state.get("feedback", []))
            patch = self._a2a(iid, "repairer", self.s.repairer_url, {"request": req})
            patch.pop("usage", None)
            for h in patch.pop("injection_hits", []) or []:
                self.store.event(iid, "injection_flagged", agent="repairer", **h)
            report = self._a2a(iid, "validator", self.s.validator_url, {"workspace": rec["workspace"], "patch": {"steps": patch.get("steps", {})}})
            n = state.get("total_attempts", 0) + 1
            self.store.append(iid, "attempts", {"n": n, "cycle": 2 if state.get("reinvestigated") else 1, "patch": patch, "report": report,
                                                "verdict": report.get("verdict")})
            self._log(iid, "validation", attempt=n, verdict=report.get("verdict"),
                      failed=[c["id"] for c in report.get("failed_contracts", [])], errors=report.get("errors", [])[:3])
            if report.get("verdict") == "pass":
                return {"route": "review", "attempt": state.get("attempt", 0) + 1, "total_attempts": n, "review_seq": state.get("review_seq", 0) + 1,
                        "patch_sha": report["patch_sha256"], "report_sha": report["report_sha256"]}
            fb = state.get("feedback", []) + [{"from": "validator", "attempt": n, "detail": feedback_for_repairer(report)}]
            if state.get("attempt", 0) + 1 < self.s.max_repair_attempts:
                return {"route": "repair", "attempt": state.get("attempt", 0) + 1, "total_attempts": n, "feedback": fb}
            if self.s.allow_reinvestigation and not state.get("reinvestigated"):
                self._log(iid, "replan", reason=f"{self.s.max_repair_attempts} repairs failed validation; re-investigating")
                return {"route": "reinvestigate", "reinvestigated": True, "total_attempts": n, "feedback": fb}
            self.store.update(iid, status="escalated", result={"outcome": "escalated_no_valid_repair"})
            self._log(iid, "escalated", reason="no repair passed validation")
            return {"route": "end", "outcome": "escalated_no_valid_repair", "total_attempts": n}

        def human_review(state: State) -> State:
            iid = state["incident_id"]
            review_id = f"{iid}:{state.get('review_seq', 1)}:{state['patch_sha'][:12]}:{state['report_sha'][:12]}"
            rec = self.store.get(iid)
            if (rec.get("review") or {}).get("review_id") != review_id:      # node code re-runs on resume: log once per review
                self.store.update(iid, status="awaiting_approval", review={"review_id": review_id, "patch_sha256": state["patch_sha"],
                                                                         "report_sha256": state["report_sha"], "attempt": len(rec.get("attempts", []))})
                self._log(iid, "approval_requested", review_id=review_id, patch_sha=state["patch_sha"][:12])
            resp = interrupt({"type": "approval_request", "incident_id": iid, "review_id": review_id,
                              "patch_sha256": state["patch_sha"], "report_sha256": state["report_sha"]})
            resp = resp or {}
            if resp.get("review_id") != review_id:                             # defence in depth: the public API checks this first
                self._log(iid, "decision_rejected", reason="stale_review", got=str(resp.get("review_id"))[:80])
                return {"route": "review"}
            decision = resp.get("decision")
            if decision == "approve":
                self.store.update(iid, approval={"decision": "approve", "token": resp.get("token"), "by": (resp.get("token") or {}).get("approver"),
                                                 "review_id": review_id})
                return {"route": "apply"}
            if decision == "request_changes":
                comment = str(resp.get("comment", ""))[:1500]
                self._log(iid, "changes_requested", comment=comment, review_id=review_id)
                self.store.update(iid, status="repairing")
                return {"route": "repair", "attempt": 0, "feedback": state.get("feedback", []) + [{"from": "human", "detail": comment}]}
            self.store.update(iid, status="closed", approval={"decision": "reject", "review_id": review_id}, result={"outcome": "rejected_by_human"})
            self._log(iid, "rejected_by_human", review_id=review_id)
            return {"route": "end", "outcome": "rejected_by_human"}

        def apply(state: State) -> State:
            iid = state["incident_id"]
            rec = self.store.get(iid)
            att = rec["attempts"][-1]
            steps = att["patch"]["steps"]
            try:
                if patch_digest(steps) != state["patch_sha"]:
                    raise GuardrailViolation("patch_changed", "patch differs from the one reviewed")
                appr = rec.get("approval") or {}
                ApprovalGate.check(iid, state["patch_sha"], state["report_sha"], appr.get("token"), review_id=appr.get("review_id", ""))
            except GuardrailViolation as e:
                self._log(iid, "apply_blocked", rule=e.rule, detail=e.detail)
                self.store.update(iid, status="awaiting_approval")
                return {"route": "review"}
            # time-of-check / time-of-use: validate again against the warehouse as it is now
            fresh = self._a2a(iid, "validator", self.s.validator_url, {"workspace": rec["workspace"], "patch": {"steps": steps}})
            if fresh.get("verdict") != "pass" or fresh.get("report_sha256") != state["report_sha"]:
                self._log(iid, "apply_blocked", rule="stale_validation", detail="validation result changed since approval; re-approval needed")
                self.store.append(iid, "attempts", {"n": state.get("total_attempts", 0) + 1, "patch": att["patch"], "report": fresh,
                                                    "verdict": fresh.get("verdict"), "note": "revalidation before apply"})
                if fresh.get("verdict") == "pass":
                    return {"route": "review", "report_sha": fresh["report_sha256"], "review_seq": state.get("review_seq", 0) + 1}
                return {"route": "repair", "attempt": 0, "feedback": state.get("feedback", []) + [{"from": "validator", "detail": feedback_for_repairer(fresh)}]}
            try:
                wlease = self.leases.acquire(f"workspace:{rec['workspace']}", ttl=900)
            except Busy as e:
                self._log(iid, "apply_blocked", rule="workspace_busy", detail=str(e))
                return {"route": "review", "review_seq": state.get("review_seq", 0) + 1}
            try:
                return apply_locked(iid, rec, state, steps)
            finally:
                self.leases.release(f"workspace:{rec['workspace']}", wlease)

        def apply_locked(iid, rec, state, steps):
            """Runs only while this process holds the workspace lease."""
            ws = self._ws(rec)
            backup = os.path.join(self.s.artifacts_dir, iid, "before")
            os.makedirs(backup, exist_ok=True)
            shutil.copy2(ws.db_path, os.path.join(backup, "warehouse.duckdb"))
            if os.path.exists(os.path.join(backup, "repo")):
                shutil.rmtree(os.path.join(backup, "repo"))
            shutil.copytree(os.path.join(ws.root, "repo"), os.path.join(backup, "repo"))
            old = {n: ws.read_step(n) for n in steps}
            # durable rollback point BEFORE any change: immutable backup (GCS on Cloud Run, durable volume locally) + reference in the store
            backup_ref = self.sync.backup(f"{iid}-before", backup)
            rollback = {"incident": iid, "previous_steps": old, "applied": steps, "backup": {k: v for k, v in backup_ref.items() if k != "files"},
                        "backup_files": backup_ref["files"], "approved_by": rec["approval"]["by"], "patch_sha256": state["patch_sha"],
                        "restore": f"python scripts/rollback.py {iid}"}
            self.store.update(iid, rollback=rollback)
            self._log(iid, "backup_committed", backup_kind=backup_ref["kind"], files=len(backup_ref["files"]))
            for n, sql in steps.items():
                ws.write_step(n, sql)
            post_err: list[str] = []
            try:
                run_pipeline(ws)
                post = summarize(run_contracts(ws))
                post_err = post["errors"]
            except PipelineError as e:
                post_err = [f"pipeline:{e.step}"]
            if post_err:
                for n, sql in old.items():
                    ws.write_step(n, sql)
                shutil.copy2(os.path.join(backup, "warehouse.duckdb"), ws.db_path)
                self.store.update(iid, status="rolled_back", result={"outcome": "rolled_back", "post_apply_errors": post_err})
                self._log(iid, "rollback", errors=post_err)
                return {"route": "end", "outcome": "rolled_back"}
            with open(os.path.join(self.s.artifacts_dir, iid, "rollback.json"), "w", encoding="utf-8") as f:
                json.dump(rollback, f, indent=1)
            pushed = self.sync.push(rec["workspace"], ws.root)       # commit the repaired workspace snapshot (Cloud Run)
            self.store.update(iid, status="resolved", result={"outcome": "applied", "steps": list(steps), "rollback": "incident.rollback (in the store)",
                                                              "synced_files": pushed})
            self._log(iid, "applied", steps=list(steps), approved_by=rec["approval"]["by"])
            return {"route": "remember", "outcome": "applied"}

        def remember(state: State) -> State:
            iid = state["incident_id"]
            rec = self.store.get(iid)
            if self.s.use_memory:
                mem = self.memory.write(rec, rec["diagnoses"][-1], rec["attempts"][-1]["patch"])
                self._log(iid, "memory_written" if mem else "memory_refused", reason="" if mem else "instruction-like text")
            return {}

        g = StateGraph(State)
        for name, fn in [("recall", recall), ("investigate", investigate), ("repair", repair), ("human_review", human_review),
                         ("apply", apply), ("remember", remember)]:
            g.add_node(name, fn)
        g.add_edge(START, "recall")
        g.add_edge("recall", "investigate")
        g.add_conditional_edges("investigate", lambda s: s["route"], {"repair": "repair", "end": END})
        g.add_conditional_edges("repair", lambda s: s["route"], {"repair": "repair", "review": "human_review", "reinvestigate": "investigate", "end": END})
        g.add_conditional_edges("human_review", lambda s: s["route"], {"apply": "apply", "repair": "repair", "review": "human_review", "end": END})
        g.add_conditional_edges("apply", lambda s: s["route"], {"remember": "remember", "review": "human_review", "repair": "repair", "end": END})
        g.add_edge("remember", END)
        return g.compile(checkpointer=saver)

    # ------------------------------------------------------------ public API
    def detect(self, workspace: str, scenario: str | None = None) -> dict | None:
        ws = self._ws({"workspace": workspace})
        results = run_contracts(ws)
        failing = [r.to_dict() for r in results if not r.passed]
        if not failing:
            return None
        con = ws.connect_ro()
        try:
            from .warehouse.contracts import snapshot_window
            window = snapshot_window(con)
        finally:
            con.close()
        sev = "error" if any(f["severity"] == "error" for f in failing) else "warn"
        title = f"{len(failing)} contract{'s' if len(failing) > 1 else ''} failing ({sev}): " + ", ".join(f["id"] for f in failing)
        rec = self.store.create(workspace, title, failing, window, scenario)
        self._log(rec["id"], "incident_opened", failing=[f["id"] for f in failing])
        return rec

    def _cfg(self, iid: str) -> dict:
        return {"configurable": {"thread_id": iid}, "recursion_limit": 60}

    def run(self, iid: str) -> dict:
        try:
            with self.leases.hold(f"incident:{iid}"):
                try:
                    out = self.graph.invoke({"incident_id": iid}, self._cfg(iid))
                except Exception as e:  # noqa: BLE001  any infrastructure error ends the incident as escalated, recorded
                    self.store.update(iid, status="error", result={"outcome": "error", "error": f"{type(e).__name__}: {str(e)[:300]}"})
                    self._log(iid, "error", error=f"{type(e).__name__}: {str(e)[:300]}")
                    return {"outcome": "error"}
        except Busy as e:
            return {"outcome": "busy", "detail": str(e)}
        return self._out(iid, out)

    def pending(self, iid: str) -> dict | None:
        snap = self.graph.get_state(self._cfg(iid))
        for t in snap.tasks:
            for it in t.interrupts:
                return it.value
        return None

    def resume(self, iid: str, value: dict) -> dict:
        """Low-level resume (no review check). Prefer decide()/approve(); kept for tests that must bypass the API on purpose."""
        try:
            with self.leases.hold(f"incident:{iid}"):
                try:
                    out = self.graph.invoke(Command(resume=value), self._cfg(iid))
                except Exception as e:  # noqa: BLE001
                    self.store.update(iid, status="error", result={"outcome": "error", "error": f"{type(e).__name__}: {str(e)[:300]}"})
                    self._log(iid, "error", error=f"{type(e).__name__}: {str(e)[:300]}")
                    return {"outcome": "error"}
        except Busy as e:
            return {"outcome": "busy", "detail": str(e)}
        return self._out(iid, out)

    def decide(self, iid: str, decision: str, review: dict, approver: str = "", comment: str = "") -> dict:
        """The only path a human decision takes. `review` is what the reviewer's page displayed:
        {"review_id", "patch_sha256", "report_sha256"}. A stale page, a repeated submit or a concurrent decision is refused."""
        if decision not in ("approve", "reject", "request_changes"):
            return {"outcome": "invalid_decision"}
        try:
            with self.leases.hold(f"incident:{iid}"):
                req = self.pending(iid)
                if not req:
                    return {"outcome": "nothing_pending"}
                shown = {k: str((review or {}).get(k, "")) for k in ("review_id", "patch_sha256", "report_sha256")}
                if any(shown[k] != req[k] for k in shown):
                    self._log(iid, "decision_rejected", reason="stale_review", decision=decision, shown=shown["review_id"][:80], pending=req["review_id"][:80])
                    return {"outcome": "stale_review", "pending_review_id": req["review_id"]}
                # consume the review revision exactly once (atomic across processes)
                if not self.backend.create_if_absent("decisions", req["review_id"].replace("/", "_"),
                                                     {"incident_id": iid, "decision": decision, "by": approver[:80], "ts": time.time()}):
                    self._log(iid, "decision_rejected", reason="already_decided", review_id=req["review_id"])
                    return {"outcome": "already_decided"}
                value = {"decision": decision, "review_id": req["review_id"], "comment": comment[:1500]}
                if decision == "approve":
                    value["token"] = ApprovalGate.issue(iid, req["patch_sha256"], req["report_sha256"], approver[:80] or "unknown", review_id=req["review_id"])
                    self._log(iid, "approved", by=approver[:80], review_id=req["review_id"])
                try:
                    out = self.graph.invoke(Command(resume=value), self._cfg(iid))
                except Exception as e:  # noqa: BLE001
                    self.store.update(iid, status="error", result={"outcome": "error", "error": f"{type(e).__name__}: {str(e)[:300]}"})
                    self._log(iid, "error", error=f"{type(e).__name__}: {str(e)[:300]}")
                    return {"outcome": "error"}
        except Busy as e:
            return {"outcome": "busy", "detail": str(e)}
        return self._out(iid, out)

    def approve(self, iid: str, approver: str, review: dict | None = None) -> dict:
        """Approve. The web console always passes the review it displayed. Programmatic callers (CLI, evaluation harness) may
        pass None, which means "the review that is pending now"; they read nothing else, so there is no stale view to bind."""
        review = review or self.pending(iid) or {}
        return self.decide(iid, "approve", review, approver=approver)

    def _out(self, iid: str, out: dict) -> dict:
        if "__interrupt__" in out:
            return {"outcome": "awaiting_approval", "request": out["__interrupt__"][0].value}
        return {"outcome": out.get("outcome") or self.store.get(iid).get("result", {}).get("outcome")}


def _short(res: Any) -> str:
    if not isinstance(res, dict):
        return str(res)[:200]
    keys = ("status", "verdict", "cause_category", "step", "turns", "queries")
    if "steps" in res and "rationale" in res:
        return f"patch for {sorted(res['steps'])}"
    if "contracts" in res:
        return f"verdict={res.get('verdict')} failed={[c['id'] for c in res.get('failed_contracts', [])]} errors={res.get('errors', [])[:2]}"
    return json.dumps({k: res.get(k) for k in keys if k in res}, default=str)[:300]
