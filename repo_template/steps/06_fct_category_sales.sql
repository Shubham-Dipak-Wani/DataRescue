-- fct_category_sales: units and sales by order date and product category, for orders with a captured payment.
-- Grain: (date, category).
SELECT
    o.order_date AS date,
    l.category,
    SUM(l.qty) AS units,
    ROUND(SUM(l.line_usd), 2) AS sales_usd
FROM stg_order_lines AS l
JOIN stg_orders AS o
    ON l.order_id = o.order_id
WHERE l.order_id IN (SELECT order_id FROM stg_payments)
GROUP BY o.order_date, l.category
