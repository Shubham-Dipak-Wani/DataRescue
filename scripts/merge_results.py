"""Merge evaluation runs that were executed in parallel (one process per configuration) into one results directory.

    python scripts/merge_results.py evals/results/run_A evals/results/run_B:no_memory,no_self_correction ...

A directory may be followed by ':' and a comma-separated list of configurations to take from it (the others are left out,
e.g. a configuration that a harness bug spoiled and that was re-run elsewhere). --allow-code-diff merges runs made with
different code versions and records every version in the manifest; use it only for changes outside the agents.

Writes evals/results/run_<now>_merged/ with result.json, manifest.json (with the source directories listed), progress.jsonl,
and every store and transcript, prefixed by its source directory. Only complete (configuration, run) pairs are kept.
Refuses to merge runs made with different models or different code (manifest code_sha256), so the numbers stay comparable.
build_report.py reads the newest results directory, which is the merged one.
"""
import json
import os
import shutil
import sys
import time

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "evals"))


def main(args: list[str]) -> str:
    allow_code_diff = "--allow-code-diff" in args
    specs = [a for a in args if a != "--allow-code-diff"]
    if len(specs) < 2:
        sys.exit("give at least two results directories")
    dirs, pick = [], {}
    for sp in specs:
        d, _, cfgs = sp.partition(":")
        dirs.append(d)
        if cfgs:
            pick[d] = set(cfgs.split(","))
    results, manifests = [], []
    for d in dirs:
        r = json.load(open(os.path.join(d, "result.json")))
        if r.get("scripted"):
            sys.exit(f"{d} is a scripted plumbing run; it cannot be merged into results")
        results.append(r)
        mp = os.path.join(d, "manifest.json")
        manifests.append(json.load(open(mp)) if os.path.exists(mp) else {})
    models = {r.get("model") for r in results}
    codes = {m.get("code_sha256") for m in manifests if m.get("code_sha256")}
    if len(models) > 1:
        sys.exit(f"different models: {models}")
    if len(codes) > 1 and not allow_code_diff:
        sys.exit(f"different code versions (code_sha256): {sorted(c[:12] for c in codes)}; re-run on one version, "
                 "or pass --allow-code-diff if the difference is outside the agents")
    merged = {"date": time.strftime("%Y-%m-%d %H:%M:%S"), "model": results[0]["model"], "scripted": False,
              "scenarios": results[0]["scenarios"], "configs": {}, "merged_from": [os.path.basename(os.path.normpath(d)) for d in dirs]}
    for d, r in zip(dirs, results):
        if r["scenarios"] != merged["scenarios"]:
            sys.exit("the runs cover different scenario sets; merge only full runs")
        for name, cfg in r["configs"].items():
            if d in pick and name not in pick[d]:
                continue
            runs = merged["configs"].setdefault(name, {"runs": []})["runs"]
            for x in cfg["runs"]:
                if x.get("complete") and x.get("aggregate"):
                    runs.append({**x, "run": len(runs) + 1})
    from harness import mean_std
    for c in merged["configs"].values():
        c["mean_std"] = mean_std(c)
    merged["runs"] = max((len(c["runs"]) for c in merged["configs"].values()), default=0)
    out = os.path.join(ROOT, "evals", "results", time.strftime("run_%Y%m%d_%H%M%S") + "_merged")
    os.makedirs(out)
    json.dump(merged, open(os.path.join(out, "result.json"), "w"), indent=1, default=str)
    json.dump({**manifests[0], "merged_from": merged["merged_from"],
               "sources": [{"dir": os.path.basename(os.path.normpath(d)), "configs": sorted(pick.get(d, r["configs"].keys())),
                            "code_sha256": m.get("code_sha256"), "argv": m.get("argv")} for d, r, m in zip(dirs, results, manifests)]},
              open(os.path.join(out, "manifest.json"), "w"), indent=1)
    with open(os.path.join(out, "progress.jsonl"), "w", encoding="utf-8") as f:
        for d in dirs:
            p = os.path.join(d, "progress.jsonl")
            if os.path.exists(p):
                for line in open(p, encoding="utf-8"):
                    if line.strip() and (d not in pick or json.loads(line).get("config") in pick[d]):
                        f.write(line if line.endswith("\n") else line + "\n")
    for d in dirs:
        tag = os.path.basename(os.path.normpath(d))
        for name in os.listdir(d):
            src = os.path.join(d, name)
            if name.startswith("transcript_") and (d not in pick or any(name == f"transcript_{c}-r{n}.jsonl" for c in pick[d] for n in range(1, 50))):
                shutil.copy(src, os.path.join(out, f"{tag}__{name}"))
            elif name == "stores" and os.path.isdir(src):
                shutil.copytree(src, os.path.join(out, "stores", tag), dirs_exist_ok=True,
                                ignore=(lambda dd, names: [x for x in names if dd == src and x.rsplit("-r", 1)[0] not in pick[d]]) if d in pick else None)
    print(f"merged {len(dirs)} runs -> {out}")
    for name, c in merged["configs"].items():
        print(f"  {name}: {len(c['runs'])} complete run(s)")
    return out


if __name__ == "__main__":
    main(sys.argv[1:])
