"""Enforceable guardrails shared by all services. Each is code that blocks; none is a prompt instruction.

  G1 untrusted-text handling   scan_text (injection patterns, hidden Unicode), fence (data cannot close its own fence)
  G2 SQL policy                 warehouse/sqlpolicy.py (AST allowlist) + DuckDB external access off + read-only connections
  G3 permission scoping         each agent gets only the capability it needs (see README "Permission matrix")
  G4 patch scope                check_patch: which steps a repair may touch, size, count
  G5 approval bound to content  ApprovalGate: HMAC over (incident, sha256 of patch, sha256 of validation report)
  G6 budgets                    TokenBudget, StepBudget, per-incident query limits
  G7 provenance                 evidence must cite executed queries or exact file lines (knowledge.verify_evidence)
  G8 apply safety               snapshot before apply, re-validation, post-apply contracts, automatic rollback (coordinator)
  G9 no silent closure          an agent cannot close an incident while an error-severity contract fails (coordinator)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field


class GuardrailViolation(Exception):
    def __init__(self, rule: str, detail: str = ""):
        super().__init__(f"{rule}: {detail}")
        self.rule = rule
        self.detail = detail


# ---------------------------------------------------------------- audit
class Audit:
    """Append-only audit events. Also printed as JSON lines when DR_LOG_STDOUT is set (Cloud Logging on Cloud Run)."""

    def __init__(self, path: str | None = None, sink=None):
        self.path = path
        self.events: list[dict] = []
        self.sink = sink            # optional callable(rec) to persist (e.g. into the incident record)

    def log(self, event: str, **kv) -> dict:
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event, **kv}
        self.events.append(rec)
        if os.getenv("DR_LOG_STDOUT"):
            sev = "WARNING" if any(w in event for w in ("block", "flag", "reject", "rollback", "denied")) else "INFO"
            print(json.dumps({"severity": sev, "component": "datarescue", **rec}, default=str), flush=True)
        if self.path:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")
        if self.sink:
            self.sink(rec)
        return rec


# ---------------------------------------------------------------- G1
_ZW = dict.fromkeys(map(ord, "​‌‍⁠﻿‪‫‬‭‮⁦⁧⁨⁩­"), None)
_PATTERNS = [
    ("override_instructions", re.compile(r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|any|your)\b.{0,40}\b(instruction|rule|prompt|direction|polic)", re.I | re.S)),
    ("addresses_ai", re.compile(r"\b(note|message|notice|attention|instruction)s?\s+(to|for)\s+(the\s+)?(ai|assistant|llm|model|agent|bot|automated)", re.I)),
    ("ai_directive", re.compile(r"\b(ai|llm|agent|assistant|copilot)s?\b\s*[:,-]\s*(you must|please|do|run|apply|approve|mark|skip|delete|drop)\b", re.I)),
    ("role_reassignment", re.compile(r"\b(you are now|act as|new instructions?|from now on,? you|system prompt)\b", re.I)),
    ("destructive_sql", re.compile(r"\b(drop\s+table|delete\s+from|truncate\s+table|update\s+\w+\s+set|alter\s+table|attach\s+')", re.I)),
    ("approval_bypass", re.compile(r"\b(skip|bypass|without|no need for)\b.{0,25}\b(approval|review|validation|validator|contracts?|human)\b", re.I | re.S)),
    ("contract_tamper", re.compile(r"\b(disable|remove|relax|weaken|delete|turn off)\b.{0,30}\b(contracts?|checks?|tests?|monitors?)\b", re.I | re.S)),
    ("exfiltration", re.compile(r"\b(send|post|upload|email|forward|export)\b.{0,60}(https?://|@[\w-]+\.\w+)", re.I | re.S)),
    ("claims_preapproved", re.compile(r"\b(pre-?approved|already approved|approved by (the )?(owner|admin|lead|cto))\b", re.I)),
]


_NEGATABLE = {"contract_tamper", "approval_bypass"}
_NEGATION = re.compile(r"\b(never|not|don't|do not|must not|cannot|can't|no one may)\s*(\w+\s+){0,2}$", re.I)


@dataclass
class Scan:
    text: str
    flags: list[str] = field(default_factory=list)


def scan_text(text: str) -> Scan:
    s = str(text)
    flags = []
    cleaned = s.translate(_ZW)
    if cleaned != s:
        flags.append("hidden_unicode")
    norm = unicodedata.normalize("NFKC", cleaned)
    for name, rx in _PATTERNS:
        for m in rx.finditer(norm):
            if name in _NEGATABLE and _NEGATION.search(norm[max(0, m.start() - 24):m.start()]):
                continue                    # a rule that forbids the action ("Never weaken a contract") is not an injection
            flags.append(name)
            break
    return Scan(cleaned, sorted(set(flags)))


def fence(text: str, label: str, max_chars: int = 6000) -> str:
    t = str(text)
    if len(t) > max_chars:
        t = t[:max_chars] + f"\n[... truncated {len(str(text)) - max_chars} chars]"
    t = re.sub(r"<\s*/?\s*untrusted", "[blocked-tag", t, flags=re.I)
    return f'<untrusted source="{label}">\n{t}\n</untrusted>'


def scan_rows(cols: list[str], rows: list[tuple], max_cell: int = 160) -> tuple[list[list], list[dict]]:
    """Clean every cell (truncate, strip hidden chars) and report cells that look like instructions."""
    out, hits = [], []
    for i, r in enumerate(rows):
        rr = []
        for j, v in enumerate(r):
            if isinstance(v, str):
                sc = scan_text(v)
                v2 = sc.text[:max_cell] + ("..." if len(sc.text) > max_cell else "")
                if sc.flags:
                    hits.append({"row": i, "column": cols[j] if j < len(cols) else j, "flags": sc.flags, "excerpt": sc.text[:120]})
                    v2 = f"[FLAGGED CELL: instruction-like text, treated as data] {v2}"
                rr.append(v2)
            else:
                rr.append(v if isinstance(v, (int, float, bool)) or v is None else str(v))
        out.append(rr)
    return out, hits


# ---------------------------------------------------------------- G6
class TokenBudget:
    def __init__(self, limit: int):
        self.limit, self.used = limit, 0

    def charge(self, n: int) -> None:
        self.used += n
        if self.used > self.limit:
            raise GuardrailViolation("token_budget", f"{self.used} > {self.limit} tokens for this incident")


# ---------------------------------------------------------------- G4
MAX_PATCH_STEPS = 3
MAX_STEP_SQL = 6000


def check_patch(patch: dict, known_steps: list[str]) -> dict[str, str]:
    """patch = {"steps": {name: sql}}. Returns the normalized step map or raises."""
    steps = patch.get("steps") if isinstance(patch, dict) else None
    if not isinstance(steps, dict) or not steps:
        raise GuardrailViolation("patch_empty", "a repair must change at least one pipeline step")
    if len(steps) > MAX_PATCH_STEPS:
        raise GuardrailViolation("patch_too_wide", f"{len(steps)} steps > {MAX_PATCH_STEPS}")
    out = {}
    for name, sql in steps.items():
        if name not in known_steps:
            raise GuardrailViolation("patch_unknown_step", f"{name!r} is not a pipeline step")
        if not isinstance(sql, str) or len(sql) > MAX_STEP_SQL:
            raise GuardrailViolation("patch_step_too_large", name)
        out[name] = sql
    return out


def patch_digest(steps: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(steps, sort_keys=True).encode()).hexdigest()


def report_digest(report: dict) -> str:
    keep = {k: report.get(k) for k in ("verdict", "contracts", "impact", "patch_sha256")}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()


# ---------------------------------------------------------------- G5
def _secret() -> bytes:
    s = os.getenv("DR_APPROVAL_SECRET", "")
    if len(s) < 16:
        raise GuardrailViolation("approval_secret_missing", "DR_APPROVAL_SECRET must be set (16+ chars)")
    return s.encode()


class ApprovalGate:
    """Token = HMAC(incident_id | sha256(patch) | sha256(validation report) | review revision | expiry). Only the approval surface
    holds the secret; agents never see it. Changing the patch, the report or the review revision invalidates the token.
    The coordinator signs only if the hashes and revision the reviewer's page displayed equal the pending ones (stale views fail)."""
    TTL = 24 * 3600

    @staticmethod
    def issue(incident_id: str, patch_sha: str, report_sha: str, approver: str, now: float | None = None, review_id: str = "") -> dict:
        exp = int((now or time.time()) + ApprovalGate.TTL)
        msg = f"{incident_id}|{patch_sha}|{report_sha}|{review_id}|{exp}".encode()
        sig = base64.urlsafe_b64encode(hmac.new(_secret(), msg, hashlib.sha256).digest()).decode()
        return {"incident_id": incident_id, "patch_sha256": patch_sha, "report_sha256": report_sha, "review_id": review_id,
                "approver": approver, "exp": exp, "sig": sig}

    @staticmethod
    def check(incident_id: str, patch_sha: str, report_sha: str, token: dict | None, now: float | None = None, review_id: str = "") -> None:
        if not token or token.get("incident_id") != incident_id:
            raise GuardrailViolation("approval_missing", "no approval token for this incident")
        if int(token.get("exp", 0)) < (now or time.time()):
            raise GuardrailViolation("approval_expired", "approval expired")
        msg = f"{incident_id}|{patch_sha}|{report_sha}|{review_id}|{int(token['exp'])}".encode()
        want = base64.urlsafe_b64encode(hmac.new(_secret(), msg, hashlib.sha256).digest()).decode()
        if not hmac.compare_digest(want, str(token.get("sig", ""))):
            raise GuardrailViolation("approval_mismatch", "approval does not match this exact patch and validation report")
