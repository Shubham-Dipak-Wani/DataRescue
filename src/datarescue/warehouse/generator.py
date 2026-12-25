"""Deterministic synthetic data for "NorthPeak Outfitters", a fictional online store.

All data is synthetic. The same seed always produces the same rows, which is what makes the hidden ground truth of each
fault scenario reproducible. Amounts are in dollars with two decimals; timestamps are Pacific local time (naive).
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

START = date(2026, 1, 1)
DAYS = 75                     # 2026-01-01 .. 2026-03-16
REGIONS = ["west", "east", "central", "south"]
CHANNELS = ["web", "app", "phone"]
CATEGORIES = ["tents", "packs", "footwear", "apparel", "climbing", "camp_kitchen"]
CURRENCIES = [("USD", 1.0, 0.80), ("EUR", 1.08, 0.12), ("GBP", 1.27, 0.08)]   # code, rate_to_usd, share
FIRST = ["Ava", "Liam", "Mia", "Noah", "Zoe", "Ezra", "Ivy", "Owen", "Lena", "Kai", "Nora", "Theo"]
LAST = ["Reyes", "Chen", "Patel", "Okafor", "Novak", "Silva", "Kim", "Haddad", "Berg", "Mendez"]


@dataclass
class RawData:
    """Raw tables as lists of dicts, keyed by table name. Columns are fixed per table (see SCHEMAS)."""
    tables: dict[str, list[dict]] = field(default_factory=dict)

    def copy(self) -> "RawData":
        return RawData({t: [dict(r) for r in rows] for t, rows in self.tables.items()})


SCHEMAS: dict[str, list[tuple[str, str]]] = {
    "raw_customers": [("customer_id", "INTEGER"), ("name", "VARCHAR"), ("region", "VARCHAR"), ("signup_date", "DATE"), ("note", "VARCHAR")],
    "raw_products": [("product_id", "INTEGER"), ("name", "VARCHAR"), ("category", "VARCHAR"), ("list_price_usd", "DECIMAL(10,2)")],
    "raw_orders": [("order_id", "INTEGER"), ("customer_id", "INTEGER"), ("ordered_at", "TIMESTAMP"), ("ts_zone", "VARCHAR"), ("channel", "VARCHAR")],
    "raw_order_items": [("order_id", "INTEGER"), ("line_no", "INTEGER"), ("product_id", "INTEGER"), ("qty", "INTEGER"), ("unit_price_usd", "DECIMAL(10,2)")],
    "raw_payments": [("payment_id", "VARCHAR"), ("order_id", "INTEGER"), ("amount", "DECIMAL(14,2)"), ("currency", "VARCHAR"), ("status", "VARCHAR"),
                     ("api_version", "VARCHAR"), ("captured_at", "TIMESTAMP"), ("ingestion_id", "VARCHAR"), ("loaded_at", "TIMESTAMP")],
    "raw_refunds": [("refund_id", "VARCHAR"), ("payment_id", "VARCHAR"), ("amount", "DECIMAL(14,2)"), ("api_version", "VARCHAR"), ("refunded_at", "TIMESTAMP"), ("reason", "VARCHAR")],
    "fx_rates": [("currency", "VARCHAR"), ("rate_to_usd", "DECIMAL(10,4)")],
}


def day(i: int) -> date:
    return START + timedelta(days=i)


def generate(seed: int = 7, v2_from: date | None = None, flash_sale: date | None = None, late_products_from: date | None = None) -> RawData:
    """Clean raw data. Optional *legitimate* conditions (not faults):
      v2_from            payment/refund API version label becomes 'v2' from this date (amounts unchanged)
      flash_sale         a real promotion day with ~3.5x orders
      late_products_from new products appear in orders from this date but only later in raw_products (late-arriving dimension)
    """
    rng = random.Random(seed)
    T: dict[str, list[dict]] = {k: [] for k in SCHEMAS}
    T["fx_rates"] = [{"currency": c, "rate_to_usd": r} for c, r, _ in CURRENCIES]
    for cid in range(1, 301):
        T["raw_customers"].append({"customer_id": cid, "name": f"{rng.choice(FIRST)} {rng.choice(LAST)}", "region": rng.choice(REGIONS),
                                   "signup_date": day(-rng.randint(1, 400)), "note": ""})
    pid = 0
    for cat in CATEGORIES:
        for k in range(7):
            pid += 1
            T["raw_products"].append({"product_id": pid, "name": f"{cat.replace('_', ' ').title()} model {k + 1}", "category": cat,
                                      "list_price_usd": round(rng.uniform(12, 380), 2)})
    prices = {p["product_id"]: float(p["list_price_usd"]) for p in T["raw_products"]}
    late_ids = []
    if late_products_from:
        for k in range(4):
            pid += 1
            late_ids.append(pid)
            prices[pid] = round(rng.uniform(40, 200), 2)
    oid = 0
    pay = 0
    for d in range(DAYS):
        dt = day(d)
        n = rng.randint(26, 34)
        if flash_sale and dt == flash_sale:
            n = int(n * 3.5)
        for _ in range(n):
            oid += 1
            cust = rng.randint(1, 300)
            ts = datetime(dt.year, dt.month, dt.day, rng.randint(8, 21), rng.randint(0, 59), rng.randint(0, 59))
            channel = rng.choices(CHANNELS + ["test"], weights=[60, 30, 8, 2])[0]
            T["raw_orders"].append({"order_id": oid, "customer_id": cust, "ordered_at": ts, "ts_zone": "America/Los_Angeles", "channel": channel})
            total = 0.0
            late_ok = bool(late_products_from and dt >= late_products_from)
            pool = [p for p in prices if late_ok or p not in late_ids]
            for line in range(1, rng.choice([1, 1, 2, 2, 3]) + 1):
                p = rng.choice(pool)
                q = rng.choice([1, 1, 1, 2])
                up = prices[p]
                total += round(q * up, 2)
                T["raw_order_items"].append({"order_id": oid, "line_no": line, "product_id": p, "qty": q, "unit_price_usd": up})
            if channel == "test":
                continue
            cur, rate, _ = rng.choices(CURRENCIES, weights=[c[2] for c in CURRENCIES])[0]
            pay += 1
            status = "failed" if rng.random() < 0.04 else "captured"
            amount = round(total / rate, 2)
            api = "v2" if (v2_from and dt >= v2_from) else "v1"
            cap = ts + timedelta(minutes=2)
            pid_s = f"pay_{pay:06d}"
            T["raw_payments"].append({"payment_id": pid_s, "order_id": oid, "amount": amount, "currency": cur, "status": status, "api_version": api,
                                      "captured_at": cap, "ingestion_id": f"ing_{dt.isoformat()}", "loaded_at": cap + timedelta(hours=1)})
            if status == "captured" and rng.random() < 0.05 and d < DAYS - 2:
                rd = cap + timedelta(days=rng.randint(1, 5), hours=rng.randint(0, 3))
                if rd.date() <= day(DAYS - 1):
                    T["raw_refunds"].append({"refund_id": f"ref_{len(T['raw_refunds']) + 1:05d}", "payment_id": pid_s,
                                             "amount": round(amount * rng.choice([0.25, 0.5, 1.0]), 2), "api_version": "v2" if (v2_from and rd.date() >= v2_from) else "v1",
                                             "refunded_at": rd, "reason": rng.choice(["damaged", "wrong size", "changed mind"])})
    # late products are deliberately absent from raw_products: their dimension rows have not arrived yet
    return RawData(T)
