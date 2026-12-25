"""Harness robustness (audit P2-9): a crashing scenario becomes an error row; --resume keeps completed pairs."""
import json, os, subprocess, sys
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "evals"))


def test_crashing_scenario_is_recorded_and_others_continue(tmp_path, monkeypatch):
    import harness
    from runtime import EvalRuntime
    from datarescue.llm import ScriptedLLM
    from datarescue.warehouse.faults import by_id
    from scripted import scripted
    cur = {}
    rt = EvalRuntime(lambda role: ScriptedLLM(lambda *x: cur["h"](*x)), tmp=str(tmp_path))
    try:
        real_build = rt.build
        def build(sc, name, raw_hook=None):
            if sc.id == "enum_01":
                raise RuntimeError("simulated crash")
            return real_build(sc, name, raw_hook)
        monkeypatch.setattr(rt, "build", build)
        seen = []
        rows = harness.run_config(rt, "full", {}, [by_id("enum_01"), by_id("enum_02")], 1,
                                  before_each=lambda sc: cur.__setitem__("h", scripted(sc)), on_row=lambda *a: seen.append(a[2]["scenario"]))
        assert [r["outcome"] for r in rows] == ["error", "applied"] and seen == ["enum_01", "enum_02"]
        assert "simulated crash" in rows[0]["harness_error"]
        assert harness.aggregate(rows)["errors"] == 1
    finally:
        rt.close()


def test_resume_keeps_completed_pairs(tmp_path):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]))
    out = str(tmp_path / "run")
    cmd = [sys.executable, os.path.join(ROOT, "evals", "harness.py"), "--scripted", "--configs", "full", "--only", "enum_01", "--resume", out]
    r1 = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=ROOT)
    assert r1.returncode == 0, r1.stderr[-2000:]
    r2 = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=ROOT)
    assert "already complete, kept" in r2.stdout
    lines = open(os.path.join(out, "progress.jsonl")).read().splitlines()
    assert len(lines) == 1
    res = json.load(open(os.path.join(out, "result.json")))
    assert res["configs"]["full"]["runs"][0]["complete"] and os.path.isdir(os.path.join(out, "stores", "full-r1"))
    m = json.load(open(os.path.join(out, "manifest.json")))
    assert m["models_by_role"]["investigator"] == "scripted-test-model" and m["code_sha256"] and m["scenarios"][0]["seed"] == 7
