"""Warehouse workspace: a DuckDB file plus a directory of pipeline step files (the "code repo").

Layout of a workspace directory:
  warehouse.duckdb      raw tables, step outputs (main schema) and last-good snapshot (schema snap)
  repo/steps/NN_<name>.sql
Connections:
  connect_ro()        read-only, external access off, memory capped: what the Investigator gets
  sandbox_copy()      a throwaway copy of the whole workspace: what the Validator mutates
  connect_rw()        read-write: only the pipeline runner and the guarded apply step use it
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass

import duckdb

from .generator import SCHEMAS, RawData

SAFE_CONFIG = {"enable_external_access": False, "memory_limit": "512MB", "threads": 2, "autoinstall_known_extensions": False,
               "autoload_known_extensions": False}
STEP_RX = re.compile(r"^(\d\d)_([a-z0-9_]+)\.sql$")


class QueryTimeout(Exception):
    pass


@dataclass
class Workspace:
    root: str

    @property
    def db_path(self) -> str:
        return os.path.join(self.root, "warehouse.duckdb")

    @property
    def steps_dir(self) -> str:
        return os.path.join(self.root, "repo", "steps")

    # ---------------------------------------------------------------- code
    def steps(self) -> list[tuple[str, str]]:
        """[(step_name, path)] in execution order."""
        out = []
        for f in sorted(os.listdir(self.steps_dir)):
            m = STEP_RX.match(f)
            if m:
                out.append((m.group(2), os.path.join(self.steps_dir, f)))
        return out

    def step_names(self) -> list[str]:
        return [n for n, _ in self.steps()]

    def step_path(self, name: str) -> str:
        for n, p in self.steps():
            if n == name:
                return p
        raise KeyError(name)

    def read_step(self, name: str) -> str:
        with open(self.step_path(name), encoding="utf-8") as f:
            return f.read()

    def write_step(self, name: str, sql: str) -> None:
        with open(self.step_path(name), "w", encoding="utf-8") as f:
            f.write(sql if sql.endswith("\n") else sql + "\n")

    # ---------------------------------------------------------------- tables
    def raw_tables(self) -> list[str]:
        return list(SCHEMAS)

    def allowed_tables(self, include_snapshot: bool = True) -> set[str]:
        t = set(self.raw_tables()) | set(self.step_names())
        if include_snapshot:
            t |= {f"snap.{n}" for n in self.step_names()}
        return t

    # ---------------------------------------------------------------- connections
    def connect_rw(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(self.db_path, config=dict(SAFE_CONFIG))

    def connect_ro(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(self.db_path, read_only=True, config=dict(SAFE_CONFIG))

    @contextmanager
    def sandbox_copy(self):
        tmp = tempfile.mkdtemp(prefix="dr-sandbox-")
        try:
            shutil.copy2(self.db_path, os.path.join(tmp, "warehouse.duckdb"))
            shutil.copytree(os.path.join(self.root, "repo"), os.path.join(tmp, "repo"))
            yield Workspace(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def clone_to(self, dest: str) -> "Workspace":
        os.makedirs(dest, exist_ok=True)
        shutil.copy2(self.db_path, os.path.join(dest, "warehouse.duckdb"))
        if os.path.exists(os.path.join(dest, "repo")):
            shutil.rmtree(os.path.join(dest, "repo"))
        shutil.copytree(os.path.join(self.root, "repo"), os.path.join(dest, "repo"))
        return Workspace(dest)


def run_query(con: duckdb.DuckDBPyConnection, sql: str, timeout_s: float = 10.0, max_rows: int = 200) -> tuple[list[str], list[tuple]]:
    """Run with a wall-clock timeout (connection.interrupt from a timer thread)."""
    timer = threading.Timer(timeout_s, con.interrupt)
    timer.start()
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = cur.fetchmany(max_rows)
        return cols, rows
    except duckdb.InterruptException as e:
        raise QueryTimeout(f"query exceeded {timeout_s}s") from e
    finally:
        timer.cancel()


def load_raw(ws: Workspace, raw: RawData) -> None:
    """Trusted loader (not reachable by agents): bulk-load each table from a temporary CSV file.
    Uses a connection with file access because it reads the CSVs it just wrote; agent connections never get this."""
    import csv
    tmp = tempfile.mkdtemp(prefix="dr-load-")
    con = duckdb.connect(ws.db_path)
    try:
        for t, cols in SCHEMAS.items():
            con.execute(f"DROP TABLE IF EXISTS {t}")
            con.execute(f"CREATE TABLE {t} ({', '.join(f'{c} {ty}' for c, ty in cols)})")
            rows = raw.tables.get(t, [])
            if not rows:
                continue
            path = os.path.join(tmp, f"{t}.csv")
            names = [c for c, _ in cols]
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f, lineterminator="\n")
                for r in rows:
                    w.writerow(["\\N" if r.get(n) is None else r.get(n) for n in names])
            con.execute(f"COPY {t} FROM '{path}' (FORMAT csv, HEADER false, DELIM ',', QUOTE '\"', ESCAPE '\"', NULLSTR '\\N', AUTO_DETECT false, PARALLEL false)")
    finally:
        con.close()
        shutil.rmtree(tmp, ignore_errors=True)


def init_workspace(root: str, raw: RawData, steps: dict[str, str]) -> Workspace:
    """Create a workspace from raw data and {filename: sql} step files."""
    os.makedirs(os.path.join(root, "repo", "steps"), exist_ok=True)
    for fn, sql in steps.items():
        with open(os.path.join(root, "repo", "steps", fn), "w", encoding="utf-8") as f:
            f.write(sql)
    ws = Workspace(root)
    if os.path.exists(ws.db_path):
        os.remove(ws.db_path)
    load_raw(ws, raw)
    return ws
