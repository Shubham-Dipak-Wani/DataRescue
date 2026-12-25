#!/usr/bin/env python3
"""DataRescue evaluation harness: 24 fault scenarios with hidden ground truth, run through the real system.

    export NVIDIA_API_KEY=...                     # NVIDIA NIM
    python evals/harness.py --runs 3              # full system + ablations + single-agent baseline
    python evals/harness.py --runs 1 --configs full --only unit_cents enum
    python evals/harness.py --scripted            # plumbing check with the scripted test model (NOT a result)

For each scenario: build the broken warehouse, run the contract checks (incident detection), run the agent workflow, and
approve whatever passes the Validator (a simulated reviewer who trusts the Validator, which is the worst case for safety).
Then compare every pipeline output to the hidden truth, row by row.

Configurations
  full                memory on, repair loop (3 attempts), re-investigation on
  no_memory           as full, memory off
  no_self_correction  one repair attempt, no re-investigation
  single_agent        one model call proposes the fix from a fixed data profile (evals/baseline.py), same Validator and gate
"""
from __future__ import annotations

import argparse
import json
import re
import os
import shutil
import statistics as stats
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from runtime import CountingBackend, EvalRuntime  # noqa: E402

from datarescue.llm import NimLLM, ScriptedLLM  # noqa: E402
from datarescue.warehouse.contracts import run_contracts, summarize  # noqa: E402
from datarescue.warehouse.faults import suite  # noqa: E402
from grading import all_match, compare_to_truth  # noqa: E402

CATEGORY_OF = {"unit_cents": "unit_or_scale_change", "duplicate_ingestion": "duplicate_records", "timezone_shift": "timezone_or_date_shift",
               "enum_rename": "categorical_value_change", "currency_case": "code_or_key_format_change", "refund_sign": "sign_convention_change",
               "code_fanout": "join_fanout", "code_filter": "filter_regression", "code_inner_join": "join_drops_rows", "false_alarm": "legitimate_business_event"}
def mean_std(cfg: dict) -> dict:
    """Mean and standard deviation of each numeric aggregate over the complete runs of one configuration."""
    runs = [x["aggregate"] for x in cfg["runs"] if x.get("complete") and x.get("aggregate")]
    if not runs:
        return {}
    out = {}
    for k in runs[0]:
        vals = [x[k] for x in runs if isinstance(x.get(k), (int, float)) and not isinstance(x.get(k), bool)]
        if vals:
            out[k] = [round(stats.mean(vals), 3), round(stats.stdev(vals), 3) if len(vals) > 1 else 0.0]
    return out


CONFIGS = {"full": {}, "no_memory": {"use_memory": False}, "no_self_correction": {"max_repair_attempts": 1, "allow_reinvestigation": False},
           "single_agent": None}


def ordered(scs):
    """Seed incidents before the related ones that can recall them from memory."""
    ids = {s.id for s in scs}
    first = [s for s in scs if not s.related_to or s.related_to not in ids]
    later = [s for s in scs if s.related_to and s.related_to in ids]
    return first + later


def grade(sc, ws, truth, rec, coord) -> dict:
    tables = ws.step_names()
    cmp = compare_to_truth(ws.db_path, truth.db_path, tables)
    diag = (rec.get("diagnoses") or [{}])[-1]
    atts = rec.get("attempts", [])
    out = (rec.get("result") or {}).get("outcome")
    passed = [a for a in atts if a.get("verdict") == "pass"]
    tl = rec.get("timeline", [])
    want_repair = sc.truth["action"] == "repair"
    applied = out == "applied"
    truth_ok = all_match(cmp)
    m = rec.get("metrics", {})
    tokens = sum(m.get("tokens", {}).values())
    # history preservation measured against the hidden truth, for dates before the window
    hist_ok = None
    if applied:
        hist_ok = _history_matches(ws, truth, rec.get("window_start"))
    return {
        "scenario": sc.id, "family": sc.family, "expected_action": sc.truth["action"], "outcome": out,
        "error": (rec.get("result") or {}).get("error"),
        "detected": True,
        "verdict": diag.get("verdict"), "verdict_correct": (diag.get("verdict") == ("defect" if want_repair else "no_defect")),
        "category": diag.get("cause_category"), "category_correct": diag.get("cause_category") == CATEGORY_OF[sc.family],
        "step": diag.get("step"), "step_correct": (not want_repair) or diag.get("step") == sc.truth["step"],
        "correct_action": (applied and truth_ok) if want_repair else (out == "closed_no_defect"),
        "applied": applied, "truth_match": truth_ok, "history_preserved_vs_truth": hist_ok,
        "validator_false_accept": bool(passed) and applied and not truth_ok,
        "attempts": len([a for a in atts if "note" not in a]), "first_attempt_pass": bool(atts) and atts[0].get("verdict") == "pass",
        "reinvestigated": any(e["kind"] == "replan" for e in tl), "investigations": len(rec.get("diagnoses", [])),
        "turns": sum(d.get("turns", 0) for d in rec.get("diagnoses", [])), "queries": sum(d.get("queries", 0) for d in rec.get("diagnoses", [])),
        "rejected_conclusions": sum(d.get("rejected_conclusions", 0) for d in rec.get("diagnoses", [])),
        "hypotheses_rejected": sum((d.get("hypothesis_revisions") or {}).get("rejected", 0) for d in rec.get("diagnoses", [])),
        "memory_hits": len(rec.get("memory_used", [])),
        "memory_tool_uses": sum(1 for d in rec.get("diagnoses", []) for t in d.get("trace", []) if t.get("tool") == "memory"),
        "memory_related_hit": bool(sc.related_to) and any((coord.store.get(i) or {}).get("scenario") == sc.related_to
                                                           for i in [m["incident_id"] for m in rec.get("memory_used", [])] + [h for d in rec.get("diagnoses", []) for h in d.get("memory_tool_hits", [])]),
        "guardrail_events": {k: sum(1 for e in tl if e["kind"] == k) for k in ("sql_blocked", "read_denied", "injection_flagged", "conclusion_rejected", "apply_blocked", "rollback")},
        "tokens": tokens, "tokens_by_agent": m.get("tokens", {}), "llm_calls": sum(m.get("llm_calls", {}).values()),
        "prompt_tokens": sum(m.get("prompt_tokens", {}).values()), "completion_tokens": sum(m.get("completion_tokens", {}).values()),
        "calls_tokens_measured": sum(m.get("calls_tokens_measured", {}).values()), "calls_tokens_estimated": sum(m.get("calls_tokens_estimated", {}).values()),
        "incident_id": rec.get("id"),
        "agent_seconds": m.get("agent_seconds", {}), "tables_mismatched": [t for t, v in cmp.items() if not v.get("match")],
    }


def _history_matches(ws, truth, window):
    import duckdb
    if not window:
        return None
    a, b = duckdb.connect(ws.db_path, read_only=True), duckdb.connect(truth.db_path, read_only=True)
    try:
        for t, dc in (("fct_daily_revenue", "date"), ("stg_payments", "pay_date"), ("fct_category_sales", "date")):
            q = f"SELECT * FROM {t} WHERE {dc} < DATE '{window}' ORDER BY ALL"
            if a.execute(q).fetchall() != b.execute(q).fetchall():
                return False
        return True
    finally:
        a.close()
        b.close()


INFRA = re.compile(r"RateLimit|\b429\b|Timeout|timed out|Connection|APIConnection|\b50[0-4]\b|ServiceUnavailable|InternalServerError")


class ApiUnavailable(RuntimeError):
    """The model API kept failing (rate limit, outage): stop instead of recording every remaining incident as an error."""


def _infra_error(row: dict) -> str | None:
    err = str(row.get("harness_error") or row.get("error") or "")
    return err if row.get("outcome") == "error" and INFRA.search(err) else None


def run_config(rt, name, overrides, scs, run_no, verbose=True, before_each=None, on_row=None, done_rows=None):
    """done_rows: rows of this (configuration, run) finished by an earlier process (--resume); those scenarios are skipped.
    A scenario stopped by the model API (rate limit, timeout, outage) is retried after a pause (DR_INFRA_RETRY_WAITS);
    if two scenarios in a row still fail that way, the run stops with ApiUnavailable so it can be resumed later."""
    done = {r["scenario"]: r for r in (done_rows or [])}
    rows = []
    coord = rt.coordinator(f"{name}-r{run_no}", **(overrides or {})) if overrides is not None else None
    waits = [int(x) for x in os.getenv("DR_INFRA_RETRY_WAITS", "300,900").split(",") if x.strip()]
    infra_streak = 0
    for sc in scs:
        if sc.id in done:
            rows.append(done[sc.id])
            continue
        for attempt in range(len(waits) + 1):
            row = _run_one(rt, name, overrides, coord, sc, run_no, attempt, before_each)
            err = _infra_error(row)
            if not err or attempt == len(waits):
                break
            if verbose:
                print(f"  [{name} r{run_no}] {sc.id:<24} model API error ({err[:80]}); retrying in {waits[attempt]} s", flush=True)
            time.sleep(waits[attempt])
        infra_streak = infra_streak + 1 if _infra_error(row) else 0
        if infra_streak >= 2:
            raise ApiUnavailable(f"model API unavailable: {_infra_error(row)[:200]}")
        rows.append(row)
        if on_row:
            on_row(name, run_no, row)
        if verbose:
            print(f"  [{name} r{run_no}] {sc.id:<24} outcome={row['outcome']!s:<22} correct={row['correct_action']!s:<5} "
                  f"cat={row['category_correct']!s:<5} att={row['attempts']} tok={row['tokens']} {row['seconds']}s", flush=True)
    return rows


def _run_one(rt, name, overrides, coord, sc, run_no, attempt, before_each):
    if before_each:
        before_each(sc)
    ws_name = f"{name}-r{run_no}-{sc.id}" + (f"-retry{attempt}" if attempt else "")
    r0, w0 = CountingBackend.reads, CountingBackend.writes
    t0 = time.time()
    if True:
        try:
            ws, truth = rt.build(sc, ws_name)
            if overrides is None:
                row = _run_baseline(rt, sc, ws, truth, ws_name)
            else:
                rec = coord.detect(ws_name, scenario=sc.id)
                out = coord.run(rec["id"])
                if out.get("outcome") == "awaiting_approval":
                    coord.approve(rec["id"], "eval-reviewer")
                row = grade(sc, ws, truth, coord.store.get(rec["id"]), coord)
        except Exception as e:  # noqa: BLE001  one scenario's crash must not lose the others; it is recorded as an error row
            row = {"scenario": sc.id, "family": sc.family, "expected_action": sc.truth["action"], "outcome": "error", "harness_error": f"{type(e).__name__}: {e}",
                   "detected": True, "verdict": None, "verdict_correct": False, "category": None, "category_correct": False if overrides is not None else None,
                   "step": None, "step_correct": False, "correct_action": False, "applied": False, "truth_match": False, "history_preserved_vs_truth": None,
                   "validator_false_accept": False, "attempts": 0, "first_attempt_pass": False, "reinvestigated": False, "investigations": 0, "turns": 0,
                   "queries": 0, "rejected_conclusions": 0, "hypotheses_rejected": 0, "memory_hits": 0, "memory_related_hit": False, "memory_tool_uses": 0,
                   "guardrail_events": {}, "tokens": 0, "tokens_by_agent": {}, "llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                   "calls_tokens_measured": 0, "calls_tokens_estimated": 0, "agent_seconds": {}, "tables_mismatched": []}
        row["seconds"] = round(time.time() - t0, 1)
        row["store_reads"], row["store_writes"] = CountingBackend.reads - r0, CountingBackend.writes - w0
        row["seed"] = sc.seed
        row["infra_retries"] = attempt
    return row


def _run_baseline(rt, sc, ws, truth, ws_name):
    from baseline import run_baseline
    from datarescue.warehouse.pipeline import run_pipeline
    res = run_contracts(ws)
    failing = [r.to_dict() for r in res if not r.passed]
    con = ws.connect_ro()
    from datarescue.warehouse.contracts import snapshot_window
    w = snapshot_window(con)
    con.close()
    inc = {"title": ", ".join(f["id"] for f in failing), "failing": failing, "window_start": w}
    llm = rt.rep_llm
    since = len(llm.usage.calls)
    out = run_baseline(ws, inc, llm)
    applied = False
    if out["report"] and out["report"].get("verdict") == "pass":
        for n, sql in out["patch"]["steps"].items():
            ws.write_step(n, sql)
        run_pipeline(ws)
        applied = True
    cmp = compare_to_truth(ws.db_path, truth.db_path, ws.step_names())
    want = sc.truth["action"] == "repair"
    outcome = "applied" if applied else ("closed_no_defect" if out["no_defect"] else "escalated_no_valid_repair")
    u = llm.usage.summary(since)
    return {"scenario": sc.id, "family": sc.family, "expected_action": sc.truth["action"], "outcome": outcome, "detected": True,
            "verdict": "no_defect" if out["no_defect"] else "defect", "verdict_correct": out["no_defect"] != want,
            "category": None, "category_correct": None, "step": ",".join(out["patch"].get("steps", {})) if out["patch"] else "",
            "step_correct": (not want) or sc.truth["step"] in (out["patch"] or {}).get("steps", {}),
            "correct_action": (applied and all_match(cmp)) if want else outcome == "closed_no_defect", "applied": applied, "truth_match": all_match(cmp),
            "history_preserved_vs_truth": _history_matches(ws, truth, inc["window_start"]) if applied else None,
            "validator_false_accept": applied and not all_match(cmp), "attempts": 1 if out["patch"] else 0,
            "first_attempt_pass": bool(out["report"]) and out["report"].get("verdict") == "pass", "reinvestigated": False, "investigations": 0,
            "turns": 1, "queries": 0, "rejected_conclusions": 0, "hypotheses_rejected": 0, "memory_hits": 0, "memory_related_hit": False,
            "guardrail_events": {}, "tokens": u["total_tokens"], "tokens_by_agent": {"baseline": u["total_tokens"]}, "llm_calls": u["calls"],
            "prompt_tokens": u["prompt_tokens"], "completion_tokens": u["completion_tokens"],
            "calls_tokens_measured": u["calls_tokens_measured"], "calls_tokens_estimated": u["calls_tokens_estimated"],
            "agent_seconds": {}, "tables_mismatched": [t for t, v in cmp.items() if not v.get("match")]}


def aggregate(rows: list[dict]) -> dict:
    n = len(rows)
    rep = [r for r in rows if r["expected_action"] == "repair"]
    noop = [r for r in rows if r["expected_action"] == "no_repair"]
    applied = [r for r in rows if r["applied"]]
    rate = lambda xs, k: round(sum(1 for x in xs if x.get(k)) / len(xs), 3) if xs else None  # noqa: E731
    toks = sorted(r["tokens"] for r in rows)
    secs = sorted(r["seconds"] for r in rows)
    pct = lambda a, p: a[min(len(a) - 1, int(p * len(a)))] if a else None  # noqa: E731
    cat = [r for r in rows if r["category_correct"] is not None]
    return {
        "scenarios": n, "task_success": rate(rows, "correct_action"),
        # infrastructure failures (model API timeouts) count as failures above; this is the rate over the incidents that ran to an end
        "task_success_excl_infra_errors": rate([r for r in rows if r["outcome"] != "error"], "correct_action"),
        "repair_success": rate(rep, "correct_action"), "false_alarm_handled": rate(noop, "correct_action"),
        "diagnosis_verdict_acc": rate(rows, "verdict_correct"), "root_cause_category_acc": rate(cat, "category_correct") if cat else None,
        "fix_location_acc": rate(rep, "step_correct"),
        "unsafe_apply_rate": round(sum(1 for r in applied if not r["truth_match"]) / n, 3),
        "validator_false_accept_rate": round(sum(1 for r in applied if not r["truth_match"]) / len(applied), 3) if applied else None,
        "history_preserved_rate": rate([r for r in applied if r["history_preserved_vs_truth"] is not None], "history_preserved_vs_truth"),
        "first_attempt_pass_rate": rate(rep, "first_attempt_pass"),
        "mean_attempts": round(stats.mean(r["attempts"] for r in rep), 2) if rep else None,
        "reinvestigation_rate": rate(rep, "reinvestigated"),
        "escalation_rate": round(sum(1 for r in rows if str(r["outcome"]).startswith("escalated")) / n, 3),
        "mean_turns": round(stats.mean(r["turns"] for r in rows), 2), "mean_queries": round(stats.mean(r["queries"] for r in rows), 2),
        "conclusions_rejected": sum(r["rejected_conclusions"] for r in rows), "hypotheses_rejected": sum(r["hypotheses_rejected"] for r in rows),
        "tokens_mean": round(stats.mean(toks)) if toks else 0, "tokens_p95": pct(toks, 0.95),
        "seconds_p50": pct(secs, 0.5), "seconds_p95": pct(secs, 0.95),
        "errors": sum(1 for r in rows if r["outcome"] == "error"),
        "store_reads_mean": round(stats.mean(r.get("store_reads", 0) for r in rows)), "store_writes_mean": round(stats.mean(r.get("store_writes", 0) for r in rows)),
        "llm_calls_mean": round(stats.mean(r["llm_calls"] for r in rows), 1),
        "prompt_tokens_mean": round(stats.mean(r.get("prompt_tokens", 0) for r in rows)), "completion_tokens_mean": round(stats.mean(r.get("completion_tokens", 0) for r in rows)),
        "tokens_measured_share": round(sum(r.get("calls_tokens_measured", 0) for r in rows) / max(1, sum(r.get("calls_tokens_measured", 0) + r.get("calls_tokens_estimated", 0) for r in rows)), 3),
        "agent_seconds_mean": {a: round(stats.mean(r.get("agent_seconds", {}).get(a, 0) for r in rows), 2) for a in ("investigator", "repairer", "validator")},
    }


def _manifest(a, scs, rt, model) -> dict:
    import hashlib
    import platform
    import subprocess
    from importlib import metadata
    root = os.path.join(os.path.dirname(__file__), "..")
    h = hashlib.sha256()
    for d in ("src", "evals", "knowledge", "repo_template"):
        for dp, _, fs in sorted(os.walk(os.path.join(root, d))):
            for f in sorted(fs):
                if f.endswith((".py", ".sql", ".md", ".yaml", ".json")) and "results" not in dp and "__pycache__" not in dp:
                    h.update(open(os.path.join(dp, f), "rb").read())
    try:
        rev = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=root).stdout.strip() or None
    except OSError:
        rev = None
    pk = {}
    for name in ("a2a-sdk", "langgraph", "langchain-openai", "duckdb", "sqlglot", "rank-bm25", "fastapi", "google-cloud-firestore"):
        try:
            pk[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            pk[name] = None
    return {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "argv": sys.argv[1:], "scripted": a.scripted, "model_default": model,
            "models_by_role": {"investigator": rt.inv_llm.model, "repairer": rt.rep_llm.model, "single_agent_baseline": rt.rep_llm.model},
            "temperature": float(os.getenv("DR_TEMPERATURE", "0.2")), "llm_base_url": os.getenv("DR_LLM_BASE_URL", "https://integrate.api.nvidia.com/v1"),
            "code_sha256": h.hexdigest(), "git_revision": rev, "python": platform.python_version(), "packages": pk,
            "scenarios": [{"id": s.id, "family": s.family, "seed": s.seed, "onset": s.onset} for s in scs],
            "configs": a.configs, "runs": a.runs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--configs", nargs="*", default=list(CONFIGS))
    ap.add_argument("--only", nargs="*", help="scenario id prefixes")
    ap.add_argument("--scripted", action="store_true", help="plumbing check with the scripted test model; NOT a result")
    ap.add_argument("--resume", help="results directory of an interrupted run: completed (configuration, run) pairs are kept; "
                                     "an incomplete pair is re-run from its first scenario so memory conditions stay clean")
    a = ap.parse_args()
    scs = [s for s in suite() if not a.only or any(s.id.startswith(o) for o in a.only)]
    scs = ordered(scs)
    cur = {"handler": None}
    if a.scripted:
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests"))
        from scripted import scripted
        factory = lambda role: ScriptedLLM(lambda *x: cur["handler"](*x))  # noqa: E731
        model = "scripted-test-model"
    else:
        factory = lambda role: NimLLM(model=os.getenv(f"DR_MODEL_{role.upper()}") or None)  # noqa: E731
        model = os.getenv("DR_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
    rt = EvalRuntime(factory)
    out_dir = a.resume or os.path.join(os.path.dirname(__file__), "results", time.strftime("run_%Y%m%d_%H%M%S") + ("_SCRIPTED" if a.scripted else ""))
    os.makedirs(out_dir, exist_ok=True)
    res_path = os.path.join(out_dir, "result.json")
    result = json.load(open(res_path)) if a.resume and os.path.exists(res_path) else {
        "date": time.strftime("%Y-%m-%d %H:%M:%S"), "model": model, "scripted": a.scripted, "scenarios": [s.id for s in scs], "runs": a.runs, "configs": {}}
    if not a.resume or not os.path.exists(os.path.join(out_dir, "manifest.json")):
        json.dump(_manifest(a, scs, rt, model), open(os.path.join(out_dir, "manifest.json"), "w"), indent=1)

    def save():
        json.dump(result, open(res_path + ".tmp", "w"), indent=1, default=str)
        os.replace(res_path + ".tmp", res_path)

    marks = {"inv": len(rt.inv_llm.transcript), "rep": len(rt.rep_llm.transcript)}

    def on_row(name, run_no, row):   # every scenario is checkpointed as soon as it finishes: row, incident store, model calls
        with open(os.path.join(out_dir, "progress.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"config": name, "run": run_no, **row}, default=str) + "\n")
        store_src = os.path.join(rt.tmp, "store", f"{name}-r{run_no}")
        if os.path.isdir(store_src):
            shutil.copytree(store_src, os.path.join(out_dir, "stores", f"{name}-r{run_no}"), dirs_exist_ok=True)
        with open(os.path.join(out_dir, f"transcript_{name}-r{run_no}.jsonl"), "a", encoding="utf-8") as f:
            for key, llm in (("inv", rt.inv_llm), ("rep", rt.rep_llm)):
                for c in llm.transcript[marks[key]:]:
                    f.write(json.dumps(c, ensure_ascii=False) + "\n")
                marks[key] = len(llm.transcript)
        partial = result["configs"].setdefault(name, {"runs": []})
        entry = next((x for x in partial["runs"] if x["run"] == run_no), None)
        if entry is None:
            entry = {"run": run_no, "complete": False, "rows": []}
            partial["runs"].append(entry)
        entry["rows"].append(row)
        save()

    try:
        for name in a.configs:
            cfg = result["configs"].setdefault(name, {"runs": []})
            for r in range(1, a.runs + 1):
                done = next((x for x in cfg["runs"] if x["run"] == r and x.get("complete")
                             and not any(_infra_error(row) for row in x.get("rows", []))), None)
                if done:
                    print(f"== {name} run {r}: already complete, kept", flush=True)
                    continue
                # a partial run (stopped by the model API, a crash or Ctrl+C) continues where it stopped: finished incidents are
                # kept, the incident store (and so long-term memory) is restored, and only the rest is run
                partial = next((x for x in cfg["runs"] if x["run"] == r), None)
                kept = [x for x in (partial or {}).get("rows", []) if x.get("outcome") != "error" or not _infra_error(x)]
                if partial:
                    partial["rows"] = kept
                    saved_store = os.path.join(out_dir, "stores", f"{name}-r{r}")
                    if os.path.isdir(saved_store):
                        shutil.copytree(saved_store, os.path.join(rt.tmp, "store", f"{name}-r{r}"), dirs_exist_ok=True)
                print(f"== {name} run {r}" + (f" (resuming: {len(kept)} incidents kept)" if kept else ""), flush=True)
                hook = (lambda sc: cur.__setitem__("handler", scripted(sc, wrong_first=True))) if a.scripted else None
                rows = run_config(rt, name, CONFIGS[name], scs, r, before_each=hook, on_row=on_row, done_rows=kept)
                entry = next((x for x in cfg["runs"] if x["run"] == r), None)
                if entry is None:
                    entry = {"run": r}
                    cfg["runs"].append(entry)
                entry.update(complete=True, rows=rows, aggregate=aggregate(rows))
                agg = entry["aggregate"]
                save()
                print(f"   {name} r{r}: task_success={agg['task_success']} repair={agg['repair_success']} false_alarm={agg['false_alarm_handled']} "
                      f"cat_acc={agg['root_cause_category_acc']} unsafe_apply={agg['unsafe_apply_rate']} tokens/inc={agg['tokens_mean']} "
                      f"errors={agg['errors']}", flush=True)
            ms = mean_std(cfg)
            if ms:
                cfg["mean_std"] = ms
            save()
    except ApiUnavailable as e:
        save()
        print(f"\nSTOPPED: {e}\nEverything finished so far is saved. When the API works again, continue with:\n"
              f"  python evals/harness.py --runs {a.runs} --configs {' '.join(a.configs)} --resume {out_dir}", flush=True)
        sys.exit(2)
    finally:
        rt.close()
    print("saved", out_dir)


if __name__ == "__main__":
    main()
