"""The three agent services. Each runs as its own process / Cloud Run service and talks only A2A.

Permission matrix (enforced by what each handler can reach, not by prompts):
                 read warehouse   write warehouse   read docs/code   model access   sees other agents' reasoning
  Investigator   yes (read-only)  no                yes              yes            no
  Repairer       no               no                via request      yes            no (gets verified evidence only)
  Validator      sandbox copy     sandbox copy only no               no             no (gets the patch only)
  Coordinator    yes              only apply step, with approval token
"""
from __future__ import annotations

import json
import os
import threading

from ..guardrails import Audit, TokenBudget, scan_text
from ..warehouse.db import Workspace
from ..warehouse.sync import WorkspaceSync
from .a2a_common import build_agent_app, workspace_root
from .investigator import InvestigatorConfig, investigate
from .repairer import repair
from .validator import validate


SYNC = WorkspaceSync()


def _workspace(ws_id: str) -> Workspace:
    """Resolve the workspace id under DR_WORKSPACES; on Cloud Run, refresh the local copy from the bucket first."""
    if SYNC.enabled:
        base = os.path.realpath(os.getenv("DR_WORKSPACES", "./var/workspaces"))
        if isinstance(ws_id, str) and ws_id and "/" not in ws_id and not ws_id.startswith("."):
            SYNC.pull(ws_id, os.path.join(base, ws_id))
    return Workspace(workspace_root(ws_id))


def _serialized(fn):
    """One request at a time per service instance: the model client's usage counter and budget are per-request state."""
    lock = threading.Lock()

    def wrapped(p: dict) -> dict:
        with lock:
            return fn(p)
    return wrapped


def investigator_app(public_url: str, llm=None, token: str | None = None):
    state = {"llm": llm}

    @_serialized
    def handle(p: dict) -> dict:
        if state["llm"] is None:
            from ..llm import make_llm
            state["llm"] = make_llm("investigator")
        m = state["llm"]
        since = len(m.usage.calls)
        m.budget = TokenBudget(int(p.get("token_budget", os.getenv("DR_TOKEN_BUDGET", 250_000))))
        ws = _workspace(p["workspace"])
        audit = Audit()
        cfg = InvestigatorConfig(max_steps=int(p.get("max_steps", 14)))
        res = investigate(ws, p["incident"], m, audit, memory_hints=p.get("memory_hints") or [], cfg=cfg, prior_feedback=str(p.get("prior_feedback", ""))[:3000],
                          memory_corpus=p.get("memory_corpus") or [])
        res["audit"] = audit.events
        res["usage"] = m.usage.summary(since)
        return res

    return build_agent_app("investigator", "Finds the root cause of a data-pipeline incident using read-only SQL, code, docs and history.",
                           "investigate_incident", "Diagnose a data incident with verified evidence (query results, file lines, commits).",
                           handle, public_url, token)


def repairer_app(public_url: str, llm=None, token: str | None = None):
    state = {"llm": llm}

    @_serialized
    def handle(p: dict) -> dict:
        if state["llm"] is None:
            from ..llm import make_llm
            state["llm"] = make_llm("repairer")
        m = state["llm"]
        since = len(m.usage.calls)
        m.budget = TokenBudget(int(p.get("token_budget", 120_000)))
        req = p["request"]
        hits = []      # scan every text input the Repairer will read (code, definitions, feedback); flagged inputs are reported
        for name, txt in list(req.get("code", {}).items()) + [("definitions", req.get("definitions", "")), ("feedback", json.dumps(req.get("feedback", []), default=str))]:
            sc = scan_text(str(txt))
            if sc.flags:
                hits.append({"source": f"repairer_input:{name}", "flags": sc.flags})
        res = repair(req, m)
        res["usage"] = m.usage.summary(since)
        res["injection_hits"] = hits
        return res

    return build_agent_app("repairer", "Writes the smallest SQL change to pipeline steps that fixes a verified diagnosis. Cannot run code.",
                           "propose_repair", "Propose a patch (complete step SQL) for a diagnosed data defect.", handle, public_url, token)


def validator_app(public_url: str, token: str | None = None):
    def handle(p: dict) -> dict:
        ws = _workspace(p["workspace"])
        return validate(ws, p.get("patch") or {})

    return build_agent_app("validator", "Deterministically validates a proposed repair in a sandbox copy: SQL policy, all data contracts, impact.",
                           "validate_repair", "Run a patch against every data contract in a throwaway copy and report the verdict.", handle, public_url, token)
