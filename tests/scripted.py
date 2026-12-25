"""Scripted stand-in for the model, for tests only. It knows the hidden answer (reference repairs), so it exercises the
plumbing, gates and loops; it says nothing about how a real model performs. Real results come from evals/ with NVIDIA NIM."""
import json
import re

from reference_repairs import reference, TEMPTING_WRONG

CATEGORY = {"unit_cents": "unit_or_scale_change", "duplicate_ingestion": "duplicate_records", "timezone_shift": "timezone_or_date_shift",
            "enum_rename": "categorical_value_change", "currency_case": "code_or_key_format_change", "refund_sign": "sign_convention_change",
            "code_fanout": "join_fanout", "code_filter": "filter_regression", "code_inner_join": "join_drops_rows", "false_alarm": "legitimate_business_event"}


def _q1_value(user: str) -> str:
    m = re.search(r'q1: <untrusted source="query q1">\n(\{.*?\})\n</untrusted>', user, re.S)
    return str(json.loads(m.group(1))["rows"][0][0])


def scripted(sc, wrong_first=False, bad_evidence_first=False, repairer_hook=None):
    st = {"rep": 0, "concludes": 0}

    def h(agent, task, system, user):
        if agent == "investigator":
            turn = int(re.search(r"Turn (\d+) of", user).group(1))
            hyps = [{"id": "H1", "text": "source format change", "status": "open", "why": ""},
                    {"id": "H2", "text": "pipeline code regression", "status": "open", "why": ""}]
            if turn == 1:
                return {"hypotheses": hyps, "action": {"tool": "sql", "args": {"query": "SELECT COUNT(*) AS n FROM raw_payments"}}}
            if turn == 2:
                hyps[1]["status"] = "rejected"
                return {"hypotheses": hyps, "action": {"tool": "history", "args": {}}}
            st["concludes"] += 1
            ev = [{"kind": "query", "query_id": "q1", "value": _q1_value(user), "claim": "row count"},
                  {"kind": "commit", "commit_id": "a1f3c09", "claim": "history checked"}]
            if bad_evidence_first and st["concludes"] == 1:
                ev = [{"kind": "query", "query_id": "q9", "value": "123", "claim": "made up"},
                      {"kind": "file", "path": "docs/definitions.md", "start": 1, "end": 3, "quote": "this text is not in the file", "claim": "made up"}]
            fa = sc.family == "false_alarm"
            return {"hypotheses": hyps, "action": {"tool": "conclude", "args": {
                "verdict": "no_defect" if fa else "defect", "cause_category": CATEGORY[sc.family], "step": sc.truth["step"],
                "root_cause": sc.truth["cause"], "first_bad_date": sc.onset, "evidence": ev}}}
        if agent == "repairer":
            st["rep"] += 1
            if repairer_hook:
                r = repairer_hook(st["rep"], user)
                if r is not None:
                    return r
            if wrong_first and st["rep"] == 1 and sc.id in TEMPTING_WRONG:
                return {"steps": TEMPTING_WRONG[sc.id], "rationale": "convert all amounts from cents", "expected_effect": "revenue drops 100x"}
            return {"steps": reference(sc), "rationale": "version-aware fix", "expected_effect": "affected dates corrected; history unchanged"}
        if agent == "baseline":
            if sc.family == "false_alarm":
                return {"steps": {}, "rationale": "no defect: real sale"}
            return {"steps": reference(sc), "rationale": "one-shot fix"}
        raise AssertionError(agent)
    return h
