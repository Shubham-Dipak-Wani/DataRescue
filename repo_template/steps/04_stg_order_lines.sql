-- stg_order_lines: one row per order line with product category.
-- Products that arrive late in raw_products are kept, with category 'uncategorized'.
SELECT
    i.order_id,
    i.line_no,
    i.product_id,
    i.qty,
    ROUND(i.qty * i.unit_price_usd, 2) AS line_usd,
    COALESCE(pr.category, 'uncategorized') AS category
FROM raw_order_items AS i
LEFT JOIN raw_products AS pr
    ON i.product_id = pr.product_id
