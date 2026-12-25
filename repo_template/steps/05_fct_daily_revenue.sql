-- fct_daily_revenue: revenue by payment date. net_usd = gross_usd - refunds_usd.
-- Grain: date.
WITH gross AS (
    SELECT pay_date AS date, SUM(amount_usd) AS gross_usd, COUNT(*) AS payments
    FROM stg_payments
    GROUP BY pay_date
),
refunds AS (
    SELECT refund_date AS date, SUM(amount_usd) AS refunds_usd
    FROM stg_refunds
    GROUP BY refund_date
)
SELECT
    g.date,
    ROUND(g.gross_usd, 2) AS gross_usd,
    ROUND(COALESCE(r.refunds_usd, 0), 2) AS refunds_usd,
    ROUND(g.gross_usd - COALESCE(r.refunds_usd, 0), 2) AS net_usd,
    g.payments
FROM gross AS g
LEFT JOIN refunds AS r
    ON g.date = r.date
