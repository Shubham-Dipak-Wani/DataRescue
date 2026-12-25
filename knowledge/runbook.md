# Data incident runbook

1. Read the failing contracts and find the first affected date.
2. Compare the affected period with the period before it: row counts, value distributions, new categorical values.
3. Check recent code changes (repo history) and source changelogs for that date.
4. Form more than one hypothesis. Test each with a query. Reject hypotheses the data contradicts.
5. Fix the narrowest step that explains the evidence. Prefer fixes that handle both old and new data formats.
6. Never rewrite published history. Never delete raw data. Never weaken a contract to make it pass.
7. A spike that is consistent across independent sources (orders, lines, payments) may be a real business event: then no repair.
