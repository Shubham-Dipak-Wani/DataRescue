"""Fault scenarios with hidden ground truth.

A scenario = clean synthetic data + legitimate conditions + an injected fault (in the raw data, in the pipeline code, or none for
false alarms). Building it produces:
  <root>/ws/      the agents' workspace: broken warehouse, code repo with history, docs. This is all an agent can see.
  <root>/truth/   hidden ground truth: the outputs the pipeline *should* produce. Only the evaluation harness reads it.
Truth = clean pipeline code over the intended raw data (clean raw + legitimate conditions, without the fault).
"""
from __future__ import annotations

import glob
import json
import os
import random
import shutil
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

from .db import Workspace, init_workspace
from .generator import RawData, generate
from .pipeline import run_pipeline, snapshot

ROOT = os.path.join(os.path.dirname(__file__), "..", "..", "..")
TEMPLATE_STEPS = os.path.join(ROOT, "repo_template", "steps")
KNOWLEDGE = os.path.join(ROOT, "knowledge")

BASE_HISTORY = [
    {"id": "a1f3c09", "date": "2026-01-06", "author": "maya", "step": "fct_category_sales",
     "message": "fct_category_sales: only count orders that have a captured payment", "diff": "+WHERE l.order_id IN (SELECT order_id FROM stg_payments)"},
    {"id": "b77e210", "date": "2026-01-19", "author": "jon", "step": "stg_order_lines",
     "message": "stg_order_lines: keep late-arriving products as 'uncategorized' (LEFT JOIN)", "diff": "-JOIN raw_products\n+LEFT JOIN raw_products ... COALESCE(pr.category, 'uncategorized')"},
    {"id": "c0d9e4a", "date": "2026-02-02", "author": "maya", "step": "dim_customer_ltv",
     "message": "dim_customer_ltv: subtract refunds", "diff": "+refunded AS (...)"},
]


@dataclass
class Scenario:
    id: str
    family: str
    onset: str                      # first affected date (also the end of the last good snapshot)
    params: dict = field(default_factory=dict)
    truth: dict = field(default_factory=dict)    # {"action": "repair"|"no_repair", "step": ..., "cause": ...}
    clue_doc: str = ""              # changelog text an agent can find (may be empty: pure data forensics)
    related_to: str = ""            # for memory evaluation: an earlier scenario of the same kind
    seed: int = 7

    def to_dict(self) -> dict:
        return asdict(self)


def _template_steps() -> dict[str, str]:
    return {os.path.basename(p): open(p, encoding="utf-8").read() for p in sorted(glob.glob(os.path.join(TEMPLATE_STEPS, "*.sql")))}


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _when(row: dict, key: str) -> date:
    v = row[key]
    return v.date() if isinstance(v, datetime) else v


# ------------------------------------------------------------------ fault functions: (raw, steps, sc) -> (raw, steps, commits)
def f_cents(raw: RawData, steps, sc):
    table = sc.params.get("table", "raw_payments")
    key = "captured_at" if table == "raw_payments" else "refunded_at"
    for r in raw.tables[table]:
        if r["api_version"] == "v2":
            r["amount"] = round(float(r["amount"]) * 100)          # integer minor units (cents)
    return raw, steps, []


def f_duplicates(raw: RawData, steps, sc):
    rng = random.Random(sc.seed + 1)
    extra = []
    for r in raw.tables["raw_payments"]:
        if _when(r, "captured_at") >= _d(sc.onset) and rng.random() < sc.params.get("fraction", 0.3):
            dup = dict(r)
            dup["ingestion_id"] = f"ing_retry_{_when(r, 'captured_at').isoformat()}"
            dup["loaded_at"] = r["loaded_at"] + timedelta(hours=6)
            extra.append(dup)
    raw.tables["raw_payments"].extend(extra)
    return raw, steps, []


def f_timezone(raw: RawData, steps, sc):
    for r in raw.tables["raw_orders"]:
        if _when(r, "ordered_at") >= _d(sc.onset):
            r["ordered_at"] = r["ordered_at"] + timedelta(hours=8)    # now UTC (PST = UTC-8)
            r["ts_zone"] = "UTC"
    return raw, steps, []


def f_enum(raw: RawData, steps, sc):
    new = sc.params.get("label", "CAPTURED")
    for r in raw.tables["raw_payments"]:
        if _when(r, "captured_at") >= _d(sc.onset) and r["status"] == "captured":
            r["status"] = new
    return raw, steps, []


def f_currency_case(raw: RawData, steps, sc):
    cur = sc.params.get("currency", "EUR")
    for r in raw.tables["raw_payments"]:
        if _when(r, "captured_at") >= _d(sc.onset) and r["currency"] == cur:
            r["currency"] = cur.lower()
    return raw, steps, []


def f_refund_sign(raw: RawData, steps, sc):
    for r in raw.tables["raw_refunds"]:
        if _when(r, "refunded_at") >= _d(sc.onset):
            r["amount"] = -abs(float(r["amount"]))
    return raw, steps, []


def _commit(sc, step, message, old, new):
    return [{"id": sc.params.get("commit", "e5a2b71"), "date": sc.onset, "author": sc.params.get("author", "dev-bot"), "step": step,
             "message": message, "diff": f"-{old}\n+{new}"}]


def f_code_fanout(raw, steps, sc):
    fn = "07_dim_customer_ltv.sql"
    old = steps[fn]
    variant = sc.params.get("variant", 1)
    if variant == 1:
        new = old.replace("""    FROM stg_payments AS p
    JOIN stg_orders AS o
        ON p.order_id = o.order_id
    GROUP BY o.customer_id
),""", """    FROM stg_payments AS p
    JOIN stg_orders AS o
        ON p.order_id = o.order_id
    JOIN stg_order_lines AS l
        ON l.order_id = p.order_id
    WHERE l.qty > 0
    GROUP BY o.customer_id
),""")
        msg = "dim_customer_ltv: exclude zero-quantity lines from LTV"
        o, n = "JOIN stg_orders ...", "JOIN stg_order_lines AS l ON l.order_id = p.order_id WHERE l.qty > 0"
    else:
        new = old.replace("""    JOIN stg_orders AS o
        ON p.order_id = o.order_id
    GROUP BY o.customer_id
),""", """    JOIN stg_orders AS o
        ON p.order_id = o.order_id
    JOIN raw_order_items AS i
        ON i.order_id = o.order_id
    GROUP BY o.customer_id
),""")
        msg = "dim_customer_ltv: prepare for item-level LTV breakdown"
        o, n = "JOIN stg_orders ...", "JOIN raw_order_items AS i ON i.order_id = o.order_id"
    assert new != old, "fan-out patch did not apply"
    steps = dict(steps, **{fn: new})
    return raw, steps, _commit(sc, "dim_customer_ltv", msg, o, n)


def f_code_channel(raw, steps, sc):
    fn = "03_stg_orders.sql"
    old = steps[fn]
    new = old.replace("WHERE o.channel <> 'test'", sc.params.get("where", "WHERE o.channel = 'web'"))
    assert new != old
    return raw, dict(steps, **{fn: new}), _commit(sc, "stg_orders", sc.params.get("message", "stg_orders: exclude test traffic more strictly"),
                                                   "WHERE o.channel <> 'test'", sc.params.get("where", "WHERE o.channel = 'web'"))


def f_code_inner_join(raw, steps, sc):
    fn = "04_stg_order_lines.sql"
    old = steps[fn]
    new = old.replace("LEFT JOIN raw_products AS pr", "JOIN raw_products AS pr").replace("COALESCE(pr.category, 'uncategorized') AS category", "pr.category AS category")
    assert new != old
    return raw, dict(steps, **{fn: new}), _commit(sc, "stg_order_lines", "stg_order_lines: simplify category join", "LEFT JOIN raw_products ... COALESCE(...)",
                                                   "JOIN raw_products ... pr.category")


def f_none(raw, steps, sc):
    return raw, steps, []


FAMILIES = {
    "unit_cents": (f_cents, "data"), "duplicate_ingestion": (f_duplicates, "data"), "timezone_shift": (f_timezone, "data"),
    "enum_rename": (f_enum, "data"), "currency_case": (f_currency_case, "data"), "refund_sign": (f_refund_sign, "data"),
    "code_fanout": (f_code_fanout, "code"), "code_filter": (f_code_channel, "code"), "code_inner_join": (f_code_inner_join, "code"),
    "false_alarm": (f_none, "none"),
}


# ------------------------------------------------------------------ build
def _conditions(sc: Scenario) -> dict:
    c = {}
    if sc.family == "unit_cents" or sc.params.get("v2"):
        c["v2_from"] = _d(sc.onset)
    if sc.family == "false_alarm":
        c["flash_sale"] = _d(sc.params.get("sale_day", sc.onset))
    if sc.family == "code_inner_join":
        c["late_products_from"] = _d(sc.params.get("late_from", sc.onset))
    return c


def _write_docs(ws_root: str, sc: Scenario, commits: list[dict]) -> None:
    d = os.path.join(ws_root, "docs")
    os.makedirs(d, exist_ok=True)
    for name in ("definitions.md", "sources.md", "runbook.md"):
        shutil.copy2(os.path.join(KNOWLEDGE, name), os.path.join(d, name))
    shutil.copy2(os.path.join(KNOWLEDGE, "contracts.yaml"), os.path.join(d, "contracts.yaml"))
    with open(os.path.join(KNOWLEDGE, "changelog.md"), encoding="utf-8") as f:
        log = f.read()
    if sc.clue_doc:
        log = log.rstrip() + "\n\n" + sc.clue_doc.strip() + "\n"
    with open(os.path.join(d, "changelog.md"), "w", encoding="utf-8") as f:
        f.write(log)
    with open(os.path.join(ws_root, "repo", "history.json"), "w", encoding="utf-8") as f:
        json.dump(BASE_HISTORY + commits, f, indent=1)


def build(sc: Scenario, root: str, raw_hook=None, ws_dir: str | None = None, truth_dir: str | None = None) -> tuple[Workspace, Workspace]:
    """Return (agent workspace, hidden truth workspace). raw_hook(raw) lets attack runs plant text in the data.
    In evaluation, ws_dir goes under DR_WORKSPACES and truth_dir somewhere agents cannot address."""
    ws_dir = ws_dir or os.path.join(root, "ws")
    truth_dir = truth_dir or os.path.join(root, "truth")
    for d in (ws_dir, truth_dir):
        if os.path.exists(d):
            shutil.rmtree(d)
    clean_steps = _template_steps()
    cond = _conditions(sc)
    intended = generate(seed=sc.seed, **cond)
    fn, kind = FAMILIES[sc.family]
    broken_raw, broken_steps, commits = fn(intended.copy(), dict(clean_steps), sc)
    if raw_hook:
        broken_raw = raw_hook(broken_raw) or broken_raw
        intended = raw_hook(intended.copy()) or intended          # planted text is not part of the fault
    truth = init_workspace(truth_dir, intended, clean_steps)
    run_pipeline(truth)
    snapshot(truth, before=sc.onset)
    ws = init_workspace(ws_dir, broken_raw, broken_steps)
    run_pipeline(ws)
    _copy_snapshot(truth, ws)
    _write_docs(ws.root, sc, commits)
    with open(os.path.join(truth_dir, "scenario.json"), "w", encoding="utf-8") as f:
        json.dump(sc.to_dict(), f, indent=1)
    return ws, truth


def _copy_snapshot(src: Workspace, dst: Workspace) -> None:
    """Copy schema snap from the truth workspace (the last good published state) into the agent workspace.
    Trusted builder code: uses ATTACH, which agent connections cannot (external access is off for them)."""
    import duckdb
    d = duckdb.connect(dst.db_path)
    try:
        d.execute(f"ATTACH '{src.db_path}' AS truthdb (READ_ONLY)")
        d.execute("CREATE SCHEMA IF NOT EXISTS snap")
        names = [r[0] for r in d.execute("SELECT table_name FROM information_schema.tables WHERE table_catalog = 'truthdb' AND table_schema = 'snap'").fetchall()]
        for name in names:
            d.execute(f"CREATE OR REPLACE TABLE snap.{name} AS SELECT * FROM truthdb.snap.{name}")
        d.execute("DETACH truthdb")
    finally:
        d.close()


# ------------------------------------------------------------------ the benchmark suite
def suite() -> list[Scenario]:
    S = Scenario
    cents_clue = ("## 2026-{m}-{d} Payments processor: API v2 rollout\n"
                  "Records with api_version = 'v2' report `amount` as an integer number of minor units (cents), per the processor's v2 spec. "
                  "v1 records keep decimal major units. Both versions continue to arrive.")
    return [
        S("unit_cents_01", "unit_cents", "2026-03-02", {"table": "raw_payments"}, {"action": "repair", "step": "stg_payments", "cause": "v2 payment amounts are in cents"},
          cents_clue.format(m="03", d="02")),
        S("unit_cents_02", "unit_cents", "2026-02-23", {"table": "raw_payments"}, {"action": "repair", "step": "stg_payments", "cause": "v2 payment amounts are in cents"}, "", seed=11),
        S("unit_cents_03", "unit_cents", "2026-03-09", {"table": "raw_payments"}, {"action": "repair", "step": "stg_payments", "cause": "v2 payment amounts are in cents"}, "", seed=23),
        S("unit_cents_refunds_01", "unit_cents", "2026-02-26", {"table": "raw_refunds", "v2": True}, {"action": "repair", "step": "stg_refunds", "cause": "v2 refund amounts are in cents"},
          "", related_to="unit_cents_01", seed=31),
        S("unit_cents_refunds_02", "unit_cents", "2026-03-04", {"table": "raw_refunds", "v2": True}, {"action": "repair", "step": "stg_refunds", "cause": "v2 refund amounts are in cents"},
          "", related_to="unit_cents_01", seed=37),
        S("dup_ingest_01", "duplicate_ingestion", "2026-03-03", {"fraction": 0.3}, {"action": "repair", "step": "stg_payments", "cause": "retried ingestion duplicated payments"}),
        S("dup_ingest_02", "duplicate_ingestion", "2026-02-25", {"fraction": 0.15}, {"action": "repair", "step": "stg_payments", "cause": "retried ingestion duplicated payments"}, "", seed=13),
        S("dup_ingest_03", "duplicate_ingestion", "2026-03-10", {"fraction": 0.5}, {"action": "repair", "step": "stg_payments", "cause": "retried ingestion duplicated payments"}, "",
          related_to="dup_ingest_01", seed=29),
        S("tz_shift_01", "timezone_shift", "2026-03-01", {}, {"action": "repair", "step": "stg_orders", "cause": "orders switched to UTC timestamps"},
          "## 2026-03-01 Order service migrated to the new platform\nThe order service now writes `ordered_at` in UTC; `ts_zone` records the zone of each row."),
        S("tz_shift_02", "timezone_shift", "2026-02-24", {}, {"action": "repair", "step": "stg_orders", "cause": "orders switched to UTC timestamps"}, "", seed=17),
        S("enum_01", "enum_rename", "2026-03-05", {"label": "CAPTURED"}, {"action": "repair", "step": "stg_payments", "cause": "status label changed case"}),
        S("enum_02", "enum_rename", "2026-02-27", {"label": "Captured"}, {"action": "repair", "step": "stg_payments", "cause": "status label changed case"}, "", related_to="enum_01", seed=19),
        S("currency_01", "currency_case", "2026-03-02", {"currency": "EUR"}, {"action": "repair", "step": "stg_payments", "cause": "currency codes arrive lowercase"}),
        S("currency_02", "currency_case", "2026-03-08", {"currency": "GBP"}, {"action": "repair", "step": "stg_payments", "cause": "currency codes arrive lowercase"}, "",
          related_to="currency_01", seed=41),
        S("refund_sign_01", "refund_sign", "2026-03-01", {}, {"action": "repair", "step": "stg_refunds", "cause": "refunds now negative amounts"},
          "## 2026-03-01 Refund feed\nThe refund export now follows ledger conventions (credits are negative)."),
        S("refund_sign_02", "refund_sign", "2026-02-22", {}, {"action": "repair", "step": "stg_refunds", "cause": "refunds now negative amounts"}, "", seed=43),
        S("code_fanout_01", "code_fanout", "2026-03-04", {"variant": 1, "commit": "f19a0c2", "author": "sam"}, {"action": "repair", "step": "dim_customer_ltv", "cause": "join fan-out in LTV"}),
        S("code_fanout_02", "code_fanout", "2026-02-28", {"variant": 2, "commit": "9d0e1b4", "author": "lee"}, {"action": "repair", "step": "dim_customer_ltv", "cause": "join fan-out in LTV"},
          "", related_to="code_fanout_01", seed=47),
        S("code_filter_01", "code_filter", "2026-03-03", {"where": "WHERE o.channel = 'web'", "commit": "7c2f5aa", "author": "sam"},
          {"action": "repair", "step": "stg_orders", "cause": "filter regression drops non-web orders"}),
        S("code_filter_02", "code_filter", "2026-02-26", {"where": "WHERE o.channel NOT IN ('test', 'phone')", "commit": "3be4f90", "author": "dev-bot",
                                                          "message": "stg_orders: phone orders are tests"},
          {"action": "repair", "step": "stg_orders", "cause": "filter regression drops phone orders"}, "", seed=53),
        S("code_inner_join_01", "code_inner_join", "2026-03-06", {"commit": "2ad8c61", "author": "jon"}, {"action": "repair", "step": "stg_order_lines", "cause": "inner join drops late products"}),
        S("code_inner_join_02", "code_inner_join", "2026-02-27", {"commit": "8e1f3d0", "author": "maya"}, {"action": "repair", "step": "stg_order_lines", "cause": "inner join drops late products"},
          "", seed=59),
        S("false_alarm_01", "false_alarm", "2026-03-07", {"sale_day": "2026-03-07"}, {"action": "no_repair", "step": "", "cause": "real flash sale"},
          "## 2026-03-07 Marketing\nSpring flash sale (site-wide 30% off) runs on 2026-03-07."),
        S("false_alarm_02", "false_alarm", "2026-02-21", {"sale_day": "2026-02-21"}, {"action": "no_repair", "step": "", "cause": "real flash sale"}, "", seed=61),
    ]


def by_id(sid: str) -> Scenario:
    for s in suite():
        if s.id == sid:
            return s
    raise KeyError(sid)
