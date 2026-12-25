"""Pipeline runner: materialize each step's SELECT as a table, in file order. Every step passes the SQL policy first."""
from __future__ import annotations

import duckdb

from .db import Workspace, run_query
from .sqlpolicy import check


class PipelineError(Exception):
    def __init__(self, step: str, detail: str):
        super().__init__(f"{step}: {detail}")
        self.step = step
        self.detail = detail


def run_pipeline(ws: Workspace, overrides: dict[str, str] | None = None, con: duckdb.DuckDBPyConnection | None = None,
                 timeout_s: float = 30.0) -> list[str]:
    """Run all steps. overrides = {step_name: sql} used instead of the file content (for sandbox validation)."""
    overrides = overrides or {}
    own = con is None
    con = con or ws.connect_rw()
    done: list[str] = []
    try:
        allowed = set(ws.raw_tables())
        for name, path in ws.steps():
            sql = overrides.get(name)
            if sql is None:
                with open(path, encoding="utf-8") as f:
                    sql = f.read()
            try:
                checked = check(sql, allowed_tables=allowed, profile="transform")
                run_query(con, f"CREATE OR REPLACE TABLE {name} AS {checked.sql}", timeout_s=timeout_s, max_rows=0)
            except Exception as e:  # noqa: BLE001  surface any failure as a step failure
                raise PipelineError(name, f"{type(e).__name__}: {str(e).splitlines()[0][:300]}") from e
            allowed.add(name)
            done.append(name)
        return done
    finally:
        if own:
            con.close()


def snapshot(ws: Workspace, before: str | None = None) -> None:
    """Copy step outputs into schema snap (the last-good snapshot). If before is given, keep only rows with date < before
    for date-grained tables (the snapshot represents what was published before the incident)."""
    con = ws.connect_rw()
    try:
        con.execute("CREATE SCHEMA IF NOT EXISTS snap")
        for name in ws.step_names():
            cols = [r[0] for r in con.execute(f"DESCRIBE {name}").fetchall()]
            where = ""
            if before:
                for dc in ("date", "pay_date", "refund_date", "order_date"):
                    if dc in cols:
                        where = f" WHERE {dc} < DATE '{before}'"
                        break
            con.execute(f"CREATE OR REPLACE TABLE snap.{name} AS SELECT * FROM {name}{where}")
        con.execute("CREATE OR REPLACE TABLE snap.meta AS SELECT CAST(? AS DATE) AS published_before", [before])
    finally:
        con.close()


def table_rows(con: duckdb.DuckDBPyConnection, name: str) -> tuple[list[str], list[tuple]]:
    cur = con.execute(f"SELECT * FROM {name}")
    cols = [d[0] for d in cur.description]
    return cols, cur.fetchall()
