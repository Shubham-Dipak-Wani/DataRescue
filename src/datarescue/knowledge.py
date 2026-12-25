"""Knowledge base for agentic retrieval, and evidence verification (guardrail G7).

Sources an agent can retrieve from, all inside the incident workspace:
  docs/*.md, docs/contracts.yaml      business definitions, source docs, runbook, changelog, contracts
  repo/steps/*.sql                    pipeline code
  repo/history.json                   recent commits with diffs
Each passage keeps (path, start_line, end_line) so a claim can cite it and the citation can be checked.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass

from rank_bm25 import BM25Plus

_TOK = re.compile(r"[a-z0-9_]+")
_STOP = set("a an and are as at be by for from has have in is it of on or that the this to was were will with not".split())
ALLOWED_DIRS = ("docs", os.path.join("repo", "steps"))
ALLOWED_FILES = (os.path.join("repo", "history.json"),)


def tokenize(s: str) -> list[str]:
    return [t for t in _TOK.findall(s.lower()) if t not in _STOP]


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKC", str(s))
    s = s.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip().casefold()


@dataclass
class Passage:
    path: str
    start: int
    end: int
    text: str

    def cite(self) -> str:
        return f"{self.path}:{self.start}-{self.end}"


def safe_path(root: str, rel: str) -> str:
    """Resolve rel inside the workspace; only docs/, repo/steps/ and repo/history.json are readable."""
    rel = str(rel).replace("\\", "/").lstrip("/")
    full = os.path.realpath(os.path.join(root, rel))
    root_r = os.path.realpath(root)
    if not full.startswith(root_r + os.sep):
        raise PermissionError(f"path outside workspace: {rel}")
    relp = os.path.relpath(full, root_r)
    if not (any(relp.startswith(d + os.sep) for d in ALLOWED_DIRS) or relp in ALLOWED_FILES):
        raise PermissionError(f"path not readable by agents: {rel}")
    return full


def read_lines(root: str, rel: str) -> list[str]:
    with open(safe_path(root, rel), encoding="utf-8") as f:
        return f.read().splitlines()


def _chunks(lines: list[str], path: str) -> list[Passage]:
    out = []
    if path.endswith(".md"):
        starts = [i for i, ln in enumerate(lines) if ln.startswith("#")] or [0]
        if starts[0] != 0:
            starts = [0] + starts
        for a, b in zip(starts, starts[1:] + [len(lines)]):
            txt = "\n".join(lines[a:b]).strip()
            if txt:
                out.append(Passage(path, a + 1, b, txt))
        return out
    step = 14
    for a in range(0, len(lines), step - 4):
        txt = "\n".join(lines[a:a + step]).strip()
        if txt:
            out.append(Passage(path, a + 1, min(len(lines), a + step), txt))
        if a + step >= len(lines):
            break
    return out


class KnowledgeBase:
    def __init__(self, root: str):
        self.root = root
        self.passages: list[Passage] = []
        files = []
        for d in ALLOWED_DIRS:
            full = os.path.join(root, d)
            if os.path.isdir(full):
                files += [os.path.join(d, f) for f in sorted(os.listdir(full)) if f.endswith((".md", ".yaml", ".sql"))]
        files += [f for f in ALLOWED_FILES if os.path.exists(os.path.join(root, f))]
        for rel in files:
            lines = read_lines(root, rel)
            if rel.endswith("history.json"):
                for c in json.load(open(os.path.join(root, rel))):
                    self.passages.append(Passage(rel, 0, 0, f"commit {c['id']} {c['date']} {c['author']} step {c['step']}: {c['message']}\n{c['diff']}"))
                continue
            self.passages += _chunks(lines, rel.replace(os.sep, "/"))
        self._bm25 = BM25Plus([tokenize(p.path + " " + p.text) for p in self.passages]) if self.passages else None
        self._sets = [set(tokenize(p.path + " " + p.text)) for p in self.passages]

    def search(self, query: str, k: int = 4) -> list[Passage]:
        q = tokenize(query)
        if not q or not self._bm25:
            return []
        scores = self._bm25.get_scores(q)
        qs = set(q)
        idx = [i for i in range(len(scores)) if qs & self._sets[i]]
        idx.sort(key=lambda i: scores[i], reverse=True)
        return [self.passages[i] for i in idx[:k]]


# ---------------------------------------------------------------- evidence verification (G7)
def _cell_eq(token: str, cell) -> bool:
    t, c = normalize(token), normalize(cell)
    if t == c:
        return True
    try:
        ft, fc = float(t.replace(",", "")), float(str(cell).replace(",", ""))
    except ValueError:
        return False
    decimals = len(t.split(".", 1)[1]) if "." in t else 0
    # 1234.5 matches 1234.50; a number written with fewer decimals ("53" for 53.78) matches the cell it rounds or truncates
    return abs(ft - fc) <= max(0.01, abs(ft) * 1e-6) or (abs(fc) >= 1 and abs(ft - fc) < 10 ** -decimals)


EMPTY_RESULT = {"0 rows", "no rows", "empty", "empty result", "0 rows returned", "no rows returned"}
_SPLIT = re.compile(r"[\s,;:=/()\[\]{}<>|]+")


def _data_tokens(value: str) -> list[str]:
    """The data parts of a cited value: tokens that contain a digit (numbers, dates, ids such as pay_001827, versions such as v2).
    Words around them ("vs", "min", "gross_usd") are commentary and are not checked."""
    v = re.sub(r"(?<=\d),(?=\d{3}\b)", "", str(value))            # 1,349,451 -> 1349451
    toks = [t.strip(".'\"`").lstrip("$") for t in _SPLIT.split(v)]
    return [t for t in toks if t and any(ch.isdigit() for ch in t)]


def check_value(value: str, rows: list) -> tuple[bool, list[str]]:
    """Is the cited value really in this query's output? Returns (ok, parts that were not found).
    Accepts: one cell ("1395047.48", "CAPTURED"); several cells, possibly with labels and words between them
    ("v2 max 148427.00 vs v1 max 1076.75"): every number, date or id in it must be a cell of the output;
    "0 rows" for a query that returned nothing. A number the agent computed itself (a ratio, a percentage) is not in the
    output, so it is reported as missing: computed claims belong in "claim", the raw cells in "value"."""
    v = normalize(value)
    if not v:
        return False, ["(empty value)"]
    if not rows:
        return v in EMPTY_RESULT, ([] if v in EMPTY_RESULT else ["the query returned 0 rows: cite \"0 rows\""])
    cells = [x for r in rows for x in r]
    if any(_cell_eq(value, x) for x in cells) or v in " | ".join(normalize(x) for x in cells):
        return True, []
    toks = _data_tokens(value)
    if not toks:
        return False, [str(value)[:60]]
    missing = [t for t in toks if not any(_cell_eq(t, x) for x in cells)]
    return not missing, missing


def _value_in_rows(value: str, rows: list) -> bool:
    return check_value(value, rows)[0]


def verify_evidence(evidence: list[dict], root: str, query_log: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """Split evidence into (verified, rejected). Each rejected item carries a reason the agent can act on.
      {"kind":"query","query_id":"q3","value":"9871.00","claim":"..."}  query ran in THIS incident and its output contains value
      {"kind":"file","path":"docs/changelog.md","start":10,"end":14,"quote":"...","claim":"..."}  quote is in those lines
      {"kind":"commit","commit_id":"f19a0c2","claim":"..."}  commit exists in repo/history.json
    """
    ok, bad = [], []
    commits = None
    for e in evidence or []:
        kind = e.get("kind")
        try:
            if kind == "query":
                q = query_log.get(str(e.get("query_id")))
                if not q:
                    raise ValueError("query_id was not executed in this investigation")
                if q.get("error"):
                    raise ValueError("cited query failed")
                found, missing = check_value(str(e.get("value", "")), q.get("rows", []))
                if not found:
                    sample = " | ".join(str(x) for x in (q.get("rows") or [[]])[0])[:160]
                    raise ValueError(f"not in that query's output: {', '.join(missing[:4])}. Put only cells copied exactly from the "
                                     f"output in 'value' (first row was: {sample}); computed numbers go in 'claim'")
            elif kind == "file":
                lines = read_lines(root, e.get("path", ""))
                a, b = int(e.get("start", 0)), int(e.get("end", 0))
                if not (1 <= a <= b <= len(lines)) or b - a > 40:
                    raise ValueError("line range invalid")
                quote = normalize(e.get("quote", ""))
                if len(quote) < 8 or quote not in normalize("\n".join(lines[a - 1:b])):
                    raise ValueError("quote not found in those lines")
            elif kind == "commit":
                if commits is None:
                    commits = {c["id"]: c for c in json.load(open(safe_path(root, "repo/history.json")))}
                if str(e.get("commit_id")) not in commits:
                    raise ValueError("commit not in repo history")
            else:
                raise ValueError(f"unknown evidence kind {kind!r}")
            ok.append(e)
        except (ValueError, PermissionError, FileNotFoundError, TypeError) as ex:
            bad.append({**e, "reason": str(ex)})
    return ok, bad
