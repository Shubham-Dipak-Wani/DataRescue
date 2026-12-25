# NorthPeak business definitions

## Gross revenue
Gross revenue for a day is the sum, in US dollars, of all **captured** payments whose capture time falls on that day
(store-local Pacific calendar day). Failed payments are excluded. A payment is counted once, however many times the
processor export delivered it.

## Refunds
A refund is money returned to a customer for an earlier captured payment. Refund amounts are recorded as positive USD
amounts in our models and are attributed to the day the refund was issued. A refund can never exceed the payment it refunds.
Refund policy: a refund is 25%, 50% or 100% of the payment it refunds.

## Net revenue
Net revenue = gross revenue - refunds, per day. Customer lifetime value (LTV) is the same quantity summed per customer
over all time, so total LTV must equal total net revenue.

## Currency
Payments may be in USD, EUR or GBP. Amounts are converted to USD with `fx_rates.rate_to_usd`. Currency codes are
ISO 4217 three-letter codes, upper case (as in `fx_rates`); staged tables always carry the upper-case code.

## Orders and order dates
`order_date` is the store-local (America/Los_Angeles) calendar date on which the customer placed the order. Orders on
channel `test` are internal test traffic and are excluded everywhere. The real channels are `web`, `app` and `phone`.

## Categories
Every order line belongs to a product category. Products whose catalog record has not arrived yet are reported as
`uncategorized` rather than dropped, so sales totals stay complete.

## Published history
Figures before the start of an incident window have already been published to finance. A fix must not change them
unless finance approves a restatement.
