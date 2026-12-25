# Source systems

## raw_payments (payment processor export, loaded hourly)
Columns: payment_id, order_id, amount, currency, status, api_version, captured_at (Pacific local), ingestion_id, loaded_at.
- `status`: `captured` or `failed`.
- `amount`: decimal amount in major units of `currency` (for example 12.50 means twelve dollars fifty) for API v1.
- `ingestion_id` / `loaded_at`: identify the load batch. The loader may retry a batch; a retried batch has a new ingestion_id.

## raw_refunds (processor refund export, daily)
Columns: refund_id, payment_id, amount, api_version, refunded_at, reason. Amount is in the payment's currency.

## raw_orders (order service)
Columns: order_id, customer_id, ordered_at, ts_zone, channel. `ts_zone` names the time zone `ordered_at` is written in.

## raw_order_items, raw_products, raw_customers
Order lines with unit prices in USD; the product catalog (may lag new products by days); customers with region and a
free-text support note.

## fx_rates
Fixed conversion rates to USD for USD, EUR, GBP.
