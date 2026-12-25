#!/usr/bin/env python3
"""Render README.md from docs/README.template.md, filling {L:key} with the current line ranges from map_lines.py.
Keeps the Capability-to-Code Map exact after code edits:  python scripts/render_readme.py"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from map_lines import spans  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
S = spans()


def sub(m):
    key = m.group(1)
    path, a, b = S[key]
    return f"`{path}` (L{a}-L{b})"


def subr(m):
    path, a, b = S[m.group(1)]
    return f"L{a}-L{b}"


tpl = open(os.path.join(ROOT, "docs", "README.template.md"), encoding="utf-8").read()
import subprocess
_c = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "tests"], capture_output=True, text=True, cwd=ROOT)
_m = re.search(r"(\d+) tests? collected", _c.stdout)
if not _m:
    sys.exit("could not count tests: " + _c.stdout[-500:] + _c.stderr[-500:])
tpl = tpl.replace("{TESTS}", _m.group(1))
out = re.sub(r"\{L:([A-Za-z_]+)\}", sub, tpl)
out = re.sub(r"\{R:([A-Za-z_]+)\}", subr, out)
missing = re.findall(r"\{[LR]:[^}]+\}", out)
if missing:
    sys.exit(f"unknown keys: {missing}")
open(os.path.join(ROOT, "README.md"), "w", encoding="utf-8").write(out)
print("README.md rendered")
