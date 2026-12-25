"""The live evaluation hit an NVIDIA API rate limit (HTTP 429) with several processes running: every later incident
failed in under two seconds and was recorded as an error. The harness now retries such incidents after a pause, stops
after two in a row so the run can be resumed, and the model client waits out a 429 before giving up."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "evals"))
import harness  # noqa: E402
from datarescue import llm as llm_mod  # noqa: E402


class _Sc:
    def __init__(self, i):
        self.id, self.family, self.seed, self.truth = f"s{i}", "f", 0, {"action": "repair"}


def _row(sc, outcome, error=None):
    return {"scenario": sc.id, "outcome": outcome, "error": error, "correct_action": outcome == "applied",
            "category_correct": True, "attempts": 1, "tokens": 1, "seconds": 0.1}


def test_rate_limited_incident_is_retried_then_kept(monkeypatch):
    monkeypatch.setenv("DR_INFRA_RETRY_WAITS", "0,0")
    calls = []

    def fake(rt, name, ov, coord, sc, run_no, attempt, hook):
        calls.append((sc.id, attempt))
        return _row(sc, "error", "OpenAIRateLimitError: Error code: 429") if attempt == 0 else _row(sc, "applied")

    monkeypatch.setattr(harness, "_run_one", fake)
    rows = harness.run_config(None, "full", None, [_Sc(1), _Sc(2)], 1, verbose=False)
    assert [r["outcome"] for r in rows] == ["applied", "applied"] and calls.count(("s1", 1)) == 1


def test_two_incidents_failing_on_the_api_stop_the_run(monkeypatch):
    monkeypatch.setenv("DR_INFRA_RETRY_WAITS", "0")
    monkeypatch.setattr(harness, "_run_one", lambda *a: _row(a[4], "error", "OpenAIRateLimitError: Error code: 429"))
    with pytest.raises(harness.ApiUnavailable):
        harness.run_config(None, "full", None, [_Sc(i) for i in range(5)], 1, verbose=False)


def test_a_wrong_answer_is_not_retried(monkeypatch):
    monkeypatch.setenv("DR_INFRA_RETRY_WAITS", "0")
    n = []
    monkeypatch.setattr(harness, "_run_one", lambda *a: n.append(1) or _row(a[4], "escalated_inconclusive"))
    harness.run_config(None, "full", None, [_Sc(1)], 1, verbose=False)
    assert len(n) == 1


def test_resume_skips_finished_incidents(monkeypatch):
    ran = []
    monkeypatch.setattr(harness, "_run_one", lambda *a: ran.append(a[4].id) or _row(a[4], "applied"))
    done = [_row(_Sc(1), "applied")]
    rows = harness.run_config(None, "full", None, [_Sc(1), _Sc(2)], 1, verbose=False, done_rows=done)
    assert ran == ["s2"] and [r["scenario"] for r in rows] == ["s1", "s2"]


def test_model_client_waits_out_a_429(monkeypatch):
    monkeypatch.setenv("DR_RATE_LIMIT_WAITS", "0,0")
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)

    class RateLimitError(Exception):
        pass

    class Chat:
        n = 0

        def invoke(self, m):
            Chat.n += 1
            if Chat.n < 3:
                raise RateLimitError("Error code: 429")
            return "ok"

    obj = llm_mod.NimLLM.__new__(llm_mod.NimLLM)
    obj.chat = Chat()
    assert obj._invoke_with_backoff([]) == "ok" and Chat.n == 3
    Chat.n = -10
    with pytest.raises(RateLimitError):
        obj._invoke_with_backoff([])


def test_single_agent_budget_is_per_incident(tmp_path):
    """Live run 2026-12-10: in a process that ran the Repairer first, the single-agent baseline kept charging the Repairer's
    leftover budget, so every incident after the fifth failed with token_budget. Each incident now gets its own budget."""
    import baseline
    from datarescue.guardrails import TokenBudget
    from datarescue.llm import ScriptedLLM
    from datarescue.warehouse.faults import build, suite
    sc = next(s for s in suite() if s.id == "enum_01")
    ws, _ = build(sc, str(tmp_path / "w"))
    llm = ScriptedLLM(lambda *a: {"steps": {}, "rationale": "no defect: test"})
    llm.budget = TokenBudget(1000)
    llm.budget.charge(999)                                    # what an earlier configuration left behind
    inc = {"title": "t", "failing": [], "window_start": "2026-03-01"}
    for _ in range(3):
        assert baseline.run_baseline(ws, inc, llm)["no_defect"]
