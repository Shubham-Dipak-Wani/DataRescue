-- stg_orders: one row per real (non-test) order. order_date is the store's local (Pacific) calendar date.
-- Grain: order_id.
SELECT
    o.order_id,
    o.customer_id,
    CAST(o.ordered_at AS DATE) AS order_date,
    o.channel
FROM raw_orders AS o
WHERE o.channel <> 'test'
