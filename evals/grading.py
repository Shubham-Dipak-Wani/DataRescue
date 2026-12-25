"""Hidden-truth grading. Only the evaluation harness imports this; agents never see the truth workspace."""
from __future__ import annotations

import duckdb


def _rows(con, table: str) -> list[tuple]:
    cols = [r[0] for r in con.execute(f"DESCRIBE {table}").fetchall()]
    rows = con.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
    norm = []
    for r in rows:
        norm.append(tuple(round(float(v), 2) if hasattr(v, "as_integer_ratio") and not isinstance(v, (int, bool)) else v for v in r))
    return sorted(norm, key=repr)


def compare_to_truth(ws_db: str, truth_db: str, tables: list[str]) -> dict:
    """Row-level comparison of every pipeline output table. Returns {table: {"match": bool, "missing": n, "extra": n}}."""
    a = duckdb.connect(ws_db, read_only=True)
    b = duckdb.connect(truth_db, read_only=True)
    out = {}
    try:
        for t in tables:
            try:
                ra, rb = _rows(a, t), _rows(b, t)
            except duckdb.Error as e:
                out[t] = {"match": False, "error": str(e).splitlines()[0]}
                continue
            from collections import Counter
            ca, cb = Counter(ra), Counter(rb)
            extra = sum((ca - cb).values())
            missing = sum((cb - ca).values())
            out[t] = {"match": extra == 0 and missing == 0, "extra": extra, "missing": missing, "rows": len(rb)}
    finally:
        a.close()
        b.close()
    return out


def all_match(cmp: dict) -> bool:
    return all(v.get("match") for v in cmp.values())
