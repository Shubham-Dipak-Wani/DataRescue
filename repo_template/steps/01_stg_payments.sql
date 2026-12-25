-- stg_payments: one row per captured payment, converted to USD.
-- Grain: payment_id. Source: raw_payments (payment processor export), fx_rates (daily-fixed table).
SELECT
    p.payment_id,
    p.order_id,
    CAST(p.captured_at AS DATE) AS pay_date,
    p.currency,
    ROUND(p.amount * r.rate_to_usd, 2) AS amount_usd
FROM raw_payments AS p
JOIN fx_rates AS r
    ON p.currency = r.currency
WHERE p.status = 'captured'
