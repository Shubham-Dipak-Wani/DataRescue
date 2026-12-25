"""Data-contract engine. Deterministic: the verdict on a repair is computed by code, never by a model."""
from __future__ import annotations

import os
import statistics
from dataclasses import asdict, dataclass, field
from datetime import date

import duckdb
import yaml

from .db import Workspace, run_query

DEFAULT_SPEC = os.path.join(os.path.dirname(__file__), "..", "..", "..", "knowledge", "contracts.yaml")


@dataclass
class Result:
    id: str
    severity: str
    passed: bool
    detail: str
    failing: list = field(default_factory=list)     # up to 8 example keys/dates that failed
    metric: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def load_spec(path: str | None = None) -> list[dict]:
    with open(path or os.getenv("DR_CONTRACTS", DEFAULT_SPEC), encoding="utf-8") as f:
        return yaml.safe_load(f)["contracts"]


def _q(con, sql):
    return run_query(con, sql, timeout_s=20, max_rows=100_000)[1]


def _f(x) -> float:
    return float(x) if x is not None else 0.0


def check_one(con: duckdb.DuckDBPyConnection, c: dict, window_start: str | None) -> Result:
    t = c["type"]
    sev = c.get("severity", "error")
    cid = c["id"]
    try:
        if t == "schema":
            bad = []
            for tbl in c["tables"]:
                cur = [(r[0], r[1]) for r in _q(con, f"DESCRIBE {tbl}")]
                snap = [(r[0], r[1]) for r in _q(con, f"DESCRIBE snap.{tbl}")]
                if cur != snap:
                    diffs = [f"{s[0]} {s[1]} -> {c_[0]} {c_[1]}" for s, c_ in zip(snap, cur) if s != c_]
                    if len(cur) != len(snap):
                        diffs.append(f"columns {[x[0] for x in snap]} -> {[x[0] for x in cur]}")
                    bad.append(f"{tbl}: " + "; ".join(diffs))
            return Result(cid, sev, not bad, ("schema differs from snapshot (expected -> actual): " + " | ".join(bad)) if bad else "all step schemas match the snapshot", bad[:8])
        if t == "unique":
            k = ", ".join(c["key"])
            rows = _q(con, f"SELECT {k}, COUNT(*) FROM {c['table']} GROUP BY {k} HAVING COUNT(*) > 1 ORDER BY 2 DESC")
            return Result(cid, sev, not rows, f"{len(rows)} duplicated keys in {c['table']}" if rows else f"{c['table']} key ({k}) is unique",
                          [str(r[0]) for r in rows[:8]], float(len(rows)))
        if t == "sql_zero_rows":
            rows = _q(con, c["query"])
            return Result(cid, sev, not rows, f"{len(rows)} violating rows" if rows else "no violating rows", [str(r[0]) for r in rows[:8]], float(len(rows)))
        if t == "ratio_by_date":
            num = {r[0]: _f(r[1]) for r in _q(con, c["numerator"])}
            den = {r[0]: _f(r[1]) for r in _q(con, c["denominator"])}
            bad = []
            for d in sorted(den):
                ratio = num.get(d, 0.0) / den[d] if den[d] else 0.0
                if not (c["min"] <= ratio <= c["max"]):
                    bad.append((str(d), round(ratio, 3)))
            return Result(cid, sev, not bad, f"{len(bad)} dates outside [{c['min']}, {c['max']}]" if bad else "all dates within bounds", bad[:8], float(len(bad)))
        if t == "reconcile_by_date":
            left = {r[0]: _f(r[1]) for r in _q(con, c["left"])}
            right = {r[0]: _f(r[1]) for r in _q(con, c["right"])}
            bad = []
            for d in sorted(set(left) | set(right)):
                lv, rv = left.get(d, 0.0), right.get(d, 0.0)
                base = max(abs(rv), 1.0)
                dev = abs(lv - rv) / base * 100
                if dev > c["tolerance_pct"]:
                    bad.append((str(d), round(lv, 2), round(rv, 2), round(dev, 1)))
            return Result(cid, sev, not bad, f"{len(bad)} dates differ by more than {c['tolerance_pct']}% (date, left, right, pct)" if bad else "all dates reconcile",
                          bad[:8], float(len(bad)))
        if t == "reconcile_total":
            lv = _f(_q(con, c["left"])[0][0])
            rv = _f(_q(con, c["right"])[0][0])
            dev = abs(lv - rv) / max(abs(rv), 1.0) * 100
            ok = dev <= c["tolerance_pct"]
            return Result(cid, sev, ok, f"left {lv:,.2f} vs right {rv:,.2f} ({dev:.2f}% apart)", [], round(dev, 3))
        if t == "preservation":
            if not window_start:
                return Result(cid, sev, True, "no incident window given: skipped", [])
            bad = []
            for tbl in c["tables"]:
                cols = [r[0] for r in _q(con, f"DESCRIBE snap.{tbl}")]
                dc = next((x for x in ("date", "pay_date", "refund_date", "order_date") if x in cols), None)
                if dc is None:
                    continue
                where = f"WHERE {dc} < DATE '{window_start}'"
                collist = ", ".join(cols)
                diff = _q(con, f"(SELECT {collist} FROM {tbl} {where} EXCEPT ALL SELECT {collist} FROM snap.{tbl} {where}) "
                               f"UNION ALL (SELECT {collist} FROM snap.{tbl} {where} EXCEPT ALL SELECT {collist} FROM {tbl} {where})")
                if diff:
                    bad.append(f"{tbl}: {len(diff)} rows")
            return Result(cid, sev, not bad, ("historical rows changed: " + "; ".join(bad)) if bad else f"all rows before {window_start} unchanged", bad[:8])
        if t == "anomaly_by_date":
            series = sorted((r[0], _f(r[1])) for r in _q(con, c["query"]))
            bad = []
            w = c["window_days"]
            for i, (d, v) in enumerate(series):
                prev = [x for _, x in series[max(0, i - w):i]]
                if len(prev) < 7:
                    continue
                med = statistics.median(prev)
                ratio = v / med if med else 0.0
                if ratio > c["max_ratio"] or ratio < c["min_ratio"]:
                    bad.append((str(d), round(ratio, 2)))
            return Result(cid, sev, not bad, f"{len(bad)} dates outside {c['min_ratio']}x-{c['max_ratio']}x of trailing median" if bad else "no anomalies", bad[:8], float(len(bad)))
        return Result(cid, sev, False, f"unknown contract type {t}")
    except Exception as e:  # noqa: BLE001  a contract that cannot run is a failed contract
        return Result(cid, sev, False, f"contract could not run: {type(e).__name__}: {str(e).splitlines()[0][:200]}")


def run_contracts(ws: Workspace, window_start: str | None = None, spec: list[dict] | None = None,
                  con: duckdb.DuckDBPyConnection | None = None) -> list[Result]:
    spec = spec or load_spec()
    own = con is None
    con = con or ws.connect_ro()
    try:
        if window_start is None:   # the window comes from the snapshot's own metadata, never from an agent
            window_start = snapshot_window(con)
        return [check_one(con, c, window_start) for c in spec]
    finally:
        if own:
            con.close()


def snapshot_window(con) -> str | None:
    try:
        r = con.execute("SELECT published_before FROM snap.meta").fetchone()
        return r[0].isoformat() if r and r[0] else None
    except duckdb.Error:
        return None


def summarize(results: list[Result]) -> dict:
    err = [r for r in results if not r.passed and r.severity == "error"]
    warn = [r for r in results if not r.passed and r.severity == "warn"]
    return {"errors": [r.id for r in err], "warnings": [r.id for r in warn], "all_errors_pass": not err}


def first_failing_date(results: list[Result]) -> str | None:
    """Earliest date mentioned by a failing date-based contract (used to propose the incident window)."""
    ds = []
    for r in results:
        if r.passed:
            continue
        for f in r.failing:
            v = f[0] if isinstance(f, (list, tuple)) else f
            try:
                ds.append(date.fromisoformat(str(v)))
            except ValueError:
                pass
    return min(ds).isoformat() if ds else None
