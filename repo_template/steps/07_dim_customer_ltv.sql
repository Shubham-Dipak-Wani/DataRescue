-- dim_customer_ltv: lifetime value per customer. net_usd = captured payments minus refunds, in USD.
-- Grain: customer_id.
WITH paid AS (
    SELECT o.customer_id, SUM(p.amount_usd) AS paid_usd, COUNT(DISTINCT p.order_id) AS orders
    FROM stg_payments AS p
    JOIN stg_orders AS o
        ON p.order_id = o.order_id
    GROUP BY o.customer_id
),
refunded AS (
    SELECT o.customer_id, SUM(f.amount_usd) AS refunded_usd
    FROM stg_refunds AS f
    JOIN stg_payments AS p
        ON f.payment_id = p.payment_id
    JOIN stg_orders AS o
        ON p.order_id = o.order_id
    GROUP BY o.customer_id
)
SELECT
    c.customer_id,
    c.region,
    COALESCE(pd.orders, 0) AS orders,
    ROUND(COALESCE(pd.paid_usd, 0) - COALESCE(rf.refunded_usd, 0), 2) AS net_usd
FROM raw_customers AS c
LEFT JOIN paid AS pd
    ON c.customer_id = pd.customer_id
LEFT JOIN refunded AS rf
    ON c.customer_id = rf.customer_id
