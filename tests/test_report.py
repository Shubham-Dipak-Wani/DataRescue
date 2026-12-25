"""The report generator renders every section from result files, and refuses to present scripted runs as results."""
import glob, importlib.util, json, os, shutil

ROOT = os.path.join(os.path.dirname(__file__), "..")
spec = importlib.util.spec_from_file_location("build_report", os.path.join(ROOT, "scripts", "build_report.py"))
br = importlib.util.module_from_spec(spec)
spec.loader.exec_module(br)


def _setup(tmp_path):
    (tmp_path / "evals" / "results").mkdir(parents=True)
    shutil.copy(os.path.join(ROOT, "evals", "cost_assumptions.json"), tmp_path / "evals" / "cost_assumptions.json")


def test_scripted_results_are_never_reported(tmp_path, monkeypatch):
    _setup(tmp_path)
    shutil.copy(os.path.join(ROOT, "tests", "fixtures", "eval_scripted_sample.json"), tmp_path / "evals" / "results" / "eval_x_SCRIPTED.json")
    monkeypatch.setattr(br, "ROOT", str(tmp_path))
    br.main()
    md = (tmp_path / "EVAL_REPORT.md").read_text()
    assert md.count("NOT RUN YET") >= 5 and "scripted-test-model" not in md


def test_all_sections_render_from_a_live_shaped_result(tmp_path, monkeypatch):
    _setup(tmp_path)
    r = json.load(open(os.path.join(ROOT, "tests", "fixtures", "eval_scripted_sample.json")))
    r["scripted"] = False
    r["model"] = "shape-test"
    d = tmp_path / "evals" / "results" / "run_test"
    d.mkdir()
    (d / "result.json").write_text(json.dumps(r))
    shutil.copy(os.path.join(ROOT, "tests", "fixtures", "manifest_scripted_sample.json"), d / "manifest.json")
    alog = os.path.join(ROOT, "tests", "fixtures", "attacks_scripted_sample.json")
    if os.path.exists(alog):
        a = json.load(open(alog))
        a["scripted"] = False
        (tmp_path / "evals" / "adversarial_logs.json").write_text(json.dumps(a))
    monkeypatch.setattr(br, "ROOT", str(tmp_path))
    br.main()
    md = (tmp_path / "EVAL_REPORT.md").read_text()
    sec3 = md.split("## 3. Results")[1].split("## 4.")[0]
    assert "NOT RUN YET" not in sec3 and "Task success" in sec3 and "Per scenario" in sec3
    assert "NOT RUN YET" not in md.split("## 8. Cost analysis")[1].split("## 9.")[0]
    assert "Deployment per week" in md
    if os.path.exists(alog):
        assert "A4b" in md and "<ZWSP>" in md and "not_exposed" in md and "intercepted" in md
        assert "No live attack run yet" not in md
    assert "Run manifest" in md and "code sha256" in md
