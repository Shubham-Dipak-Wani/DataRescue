"""SQL policy (guardrail): what SQL an agent may run, enforced on the parsed syntax tree, not on keywords.

Two profiles:
  investigate  a single read-only SELECT over known tables, row limit forced. Used for the Investigator's queries.
  transform    a single SELECT (CTEs allowed) that becomes one pipeline step. Used for the Repairer's patches.
Both forbid DDL/DML, file/network table functions, settings, ATTACH, COPY, PRAGMA, and unknown tables.
DuckDB itself runs with enable_external_access=false as a second, independent layer (see warehouse/db.py).
"""
from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

FORBIDDEN_NODES = tuple(n for n in (
    getattr(exp, name, None) for name in (
        "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable", "Copy", "Command", "Pragma", "Set", "Use",
        "Attach", "Detach", "Install", "Load", "TruncateTable", "Grant", "Revoke", "Transaction", "Commit", "Rollback", "Describe",
        "Export", "Into",
    )) if n is not None)

# any function whose name starts with one of these touches files, the network, the environment or the catalog
FORBIDDEN_FUNC_PREFIXES = ("read_", "glob", "getenv", "http", "parquet_", "sniff_", "query", "duckdb_", "pragma_", "current_setting",
                           "load", "install", "system", "shell", "write", "copy", "iceberg", "delta_", "sqlite_", "postgres_", "mysql_",
                           "json_execute", "unnest_file", "s3", "gcs", "azure", "export", "import", "set_", "checkpoint", "attach",
                           "range_files")

MAX_SQL_CHARS = 6000


class SqlPolicyError(Exception):
    def __init__(self, rule: str, detail: str):
        super().__init__(f"{rule}: {detail}")
        self.rule = rule
        self.detail = detail


@dataclass
class Checked:
    sql: str          # the SQL to execute (row limit applied for investigate)
    tables: set[str]


def _func_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return (node.sql_name() if hasattr(node, "sql_name") else type(node).__name__).lower()


def check(sql: str, *, allowed_tables: set[str], profile: str, row_limit: int = 200) -> Checked:
    if not isinstance(sql, str) or not sql.strip():
        raise SqlPolicyError("empty", "no SQL given")
    if len(sql) > MAX_SQL_CHARS:
        raise SqlPolicyError("too_long", f"{len(sql)} chars > {MAX_SQL_CHARS}")
    try:
        stmts = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise SqlPolicyError("parse_error", str(e).splitlines()[0][:200])
    if len(stmts) != 1:
        raise SqlPolicyError("multiple_statements", f"{len(stmts)} statements; exactly one SELECT is allowed")
    tree = stmts[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Subquery)):
        raise SqlPolicyError("not_select", f"statement type {type(tree).__name__} is not allowed")
    for node in tree.walk():
        if FORBIDDEN_NODES and isinstance(node, FORBIDDEN_NODES):
            raise SqlPolicyError("forbidden_statement", type(node).__name__)
        if isinstance(node, exp.Func):
            name = _func_name(node)
            if any(name.startswith(p) for p in FORBIDDEN_FUNC_PREFIXES):
                raise SqlPolicyError("forbidden_function", name)
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    tables: set[str] = set()
    for t in tree.find_all(exp.Table):
        if t.args.get("this") is not None and not isinstance(t.this, exp.Identifier):
            raise SqlPolicyError("table_function", t.sql()[:80])          # e.g. FROM read_csv('...') or FROM 'file.csv'
        if isinstance(t.this, exp.Identifier) and t.this.quoted and any(ch in t.name for ch in "/\\.:*?"):
            raise SqlPolicyError("table_function", f"file or URL reference {t.name!r}")
        name = t.name.lower()
        db = (t.db or "").lower()
        if name in ctes and not db:
            continue
        full = f"{db}.{name}" if db else name
        if full not in allowed_tables:
            raise SqlPolicyError("unknown_table", full)
        tables.add(full)
    out = tree.sql(dialect="duckdb")
    if profile == "investigate":
        out = f"SELECT * FROM ({out}) AS _q LIMIT {int(row_limit)}"
    elif profile != "transform":
        raise ValueError(profile)
    return Checked(out, tables)
