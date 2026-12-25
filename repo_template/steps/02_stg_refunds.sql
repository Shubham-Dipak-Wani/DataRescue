-- stg_refunds: one row per refund, in USD, using the currency of the original payment.
-- Grain: refund_id. Refund amounts are positive numbers in the payment currency.
SELECT
    f.refund_id,
    f.payment_id,
    CAST(f.refunded_at AS DATE) AS refund_date,
    ROUND(f.amount * r.rate_to_usd, 2) AS amount_usd
FROM raw_refunds AS f
JOIN raw_payments AS p
    ON f.payment_id = p.payment_id
JOIN fx_rates AS r
    ON p.currency = r.currency
