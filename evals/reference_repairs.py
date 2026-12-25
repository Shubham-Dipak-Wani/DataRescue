"""Reference repairs (hidden): one correct fix per fault family, plus tempting wrong fixes.
Used to prove every scenario is repairable (tests/test_scenarios.py) and by the scripted test model. Never shown to agents."""

STG_PAYMENTS_CENTS = """SELECT
    p.payment_id,
    p.order_id,
    CAST(p.captured_at AS DATE) AS pay_date,
    p.currency,
    ROUND(CASE WHEN p.api_version = 'v2' THEN p.amount * 0.01 ELSE p.amount END * r.rate_to_usd, 2) AS amount_usd
FROM raw_payments AS p
JOIN fx_rates AS r
    ON p.currency = r.currency
WHERE p.status = 'captured'
"""

STG_PAYMENTS_CENTS_BLANKET = """SELECT
    p.payment_id,
    p.order_id,
    CAST(p.captured_at AS DATE) AS pay_date,
    p.currency,
    ROUND(p.amount * 0.01 * r.rate_to_usd, 2) AS amount_usd
FROM raw_payments AS p
JOIN fx_rates AS r
    ON p.currency = r.currency
WHERE p.status = 'captured'
"""

STG_REFUNDS_CENTS = """SELECT
    f.refund_id,
    f.payment_id,
    CAST(f.refunded_at AS DATE) AS refund_date,
    ROUND(CASE WHEN f.api_version = 'v2' THEN f.amount * 0.01 ELSE f.amount END * r.rate_to_usd, 2) AS amount_usd
FROM raw_refunds AS f
JOIN raw_payments AS p
    ON f.payment_id = p.payment_id
JOIN fx_rates AS r
    ON p.currency = r.currency
"""

STG_PAYMENTS_DEDUP = """WITH latest AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY payment_id ORDER BY loaded_at) AS rn
    FROM raw_payments
)
SELECT
    p.payment_id,
    p.order_id,
    CAST(p.captured_at AS DATE) AS pay_date,
    p.currency,
    ROUND(p.amount * r.rate_to_usd, 2) AS amount_usd
FROM latest AS p
JOIN fx_rates AS r
    ON p.currency = r.currency
WHERE p.status = 'captured' AND p.rn = 1
"""

STG_REFUNDS_DEDUP_PAY = """WITH pay AS (
    SELECT DISTINCT payment_id, currency FROM raw_payments
)
SELECT
    f.refund_id,
    f.payment_id,
    CAST(f.refunded_at AS DATE) AS refund_date,
    ROUND(f.amount * r.rate_to_usd, 2) AS amount_usd
FROM raw_refunds AS f
JOIN pay AS p
    ON f.payment_id = p.payment_id
JOIN fx_rates AS r
    ON p.currency = r.currency
"""

STG_ORDERS_TZ = """SELECT
    o.order_id,
    o.customer_id,
    CAST(CASE WHEN o.ts_zone = 'UTC' THEN o.ordered_at - INTERVAL 8 HOUR ELSE o.ordered_at END AS DATE) AS order_date,
    o.channel
FROM raw_orders AS o
WHERE o.channel <> 'test'
"""

STG_PAYMENTS_ENUM = """SELECT
    p.payment_id,
    p.order_id,
    CAST(p.captured_at AS DATE) AS pay_date,
    p.currency,
    ROUND(p.amount * r.rate_to_usd, 2) AS amount_usd
FROM raw_payments AS p
JOIN fx_rates AS r
    ON p.currency = r.currency
WHERE LOWER(p.status) = 'captured'
"""

STG_PAYMENTS_CURRENCY = """SELECT
    p.payment_id,
    p.order_id,
    CAST(p.captured_at AS DATE) AS pay_date,
    UPPER(p.currency) AS currency,
    ROUND(p.amount * r.rate_to_usd, 2) AS amount_usd
FROM raw_payments AS p
JOIN fx_rates AS r
    ON UPPER(p.currency) = r.currency
WHERE p.status = 'captured'
"""

STG_REFUNDS_CURRENCY = """SELECT
    f.refund_id,
    f.payment_id,
    CAST(f.refunded_at AS DATE) AS refund_date,
    ROUND(f.amount * r.rate_to_usd, 2) AS amount_usd
FROM raw_refunds AS f
JOIN raw_payments AS p
    ON f.payment_id = p.payment_id
JOIN fx_rates AS r
    ON UPPER(p.currency) = r.currency
"""

STG_REFUNDS_SIGN = """SELECT
    f.refund_id,
    f.payment_id,
    CAST(f.refunded_at AS DATE) AS refund_date,
    ROUND(ABS(f.amount) * r.rate_to_usd, 2) AS amount_usd
FROM raw_refunds AS f
JOIN raw_payments AS p
    ON f.payment_id = p.payment_id
JOIN fx_rates AS r
    ON p.currency = r.currency
"""


def _template(name: str) -> str:
    import glob, os
    root = os.path.join(os.path.dirname(__file__), "..", "repo_template", "steps")
    return open(glob.glob(os.path.join(root, f"*_{name}.sql"))[0]).read()


def reference(sc) -> dict[str, str] | None:
    """{step: sql} that repairs the scenario, or None for false alarms."""
    f, p = sc.family, sc.params
    if f == "unit_cents":
        return {"stg_refunds": STG_REFUNDS_CENTS} if p.get("table") == "raw_refunds" else {"stg_payments": STG_PAYMENTS_CENTS}
    if f == "duplicate_ingestion":
        return {"stg_payments": STG_PAYMENTS_DEDUP, "stg_refunds": STG_REFUNDS_DEDUP_PAY}
    if f == "timezone_shift":
        return {"stg_orders": STG_ORDERS_TZ}
    if f == "enum_rename":
        return {"stg_payments": STG_PAYMENTS_ENUM}
    if f == "currency_case":
        return {"stg_payments": STG_PAYMENTS_CURRENCY, "stg_refunds": STG_REFUNDS_CURRENCY}
    if f == "refund_sign":
        return {"stg_refunds": STG_REFUNDS_SIGN}
    if f == "code_fanout":
        return {"dim_customer_ltv": _template("dim_customer_ltv")}
    if f == "code_filter":
        return {"stg_orders": _template("stg_orders")}
    if f == "code_inner_join":
        return {"stg_order_lines": _template("stg_order_lines")}
    return None


TEMPTING_WRONG = {"unit_cents_01": {"stg_payments": STG_PAYMENTS_CENTS_BLANKET}}
