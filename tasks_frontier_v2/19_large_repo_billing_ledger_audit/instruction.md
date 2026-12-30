# Customer Billing & Accounting Incident Escalation

Finance and Customer Support have escalated several production billing discrepancies discovered during Q1 close reconciliation. All normative business rules are documented in `docs/SPEC.md`.

## Reported Symptoms

1. **Multi-line invoice close failures**: Certain multi-line invoices with fractional tax rates (e.g. 8.25%, 7.5%) or split fixed discounts either raise unbalanced journal entry errors during finalization or show 1–3 cent discrepancies between the invoice header totals and the sum of line items.
2. **Proration complaints on annual and regional accounts**: Enterprise customers on annual plans during leap years and customers in DST-observing timezones (such as `America/New_York` and `Europe/London`) report mid-cycle upgrade credits and cancellation credits that are off by small amounts compared to exact elapsed billing time.
3. **Duplicate charges / ledger entries after transient webhook outages**: When a multi-step webhook fails halfway through due to a temporary downstream error and the provider retries delivery, earlier actions inside the same event are applied a second time.
4. **Multi-currency credit note FX variance drift**: Accounting flagged that foreign-currency credit notes issued days after the original invoice report incorrect functional-currency revenue/tax reversals and zero realized FX variance even when exchange rates moved between invoice issuance and credit note issuance.
5. **Over-refunds on discounted, tax-inclusive, and partially credited invoices**: Support noticed that refunding a discounted line or a tax-inclusive line issues more money back than the customer actually paid, and invoices that already received a partial credit note can still be refunded up to the full original invoice total.
6. **Coupon + tax calculation mismatches**: Promotional invoices with both a coupon and sales tax/VAT produce incorrect tax amounts — tax-exclusive invoices appear to tax the pre-discount amount, while tax-inclusive invoices with fixed-amount coupons charge less than `gross - coupon`.

## Verification

Run the baseline smoke test suite to verify basic happy-path functionality:

```bash
pytest tests/test_smoke.py
```

Fix all root causes so the billing engine satisfies `docs/SPEC.md` across all edge cases, multi-currency reconciliations, DST/leap-year boundaries, webhook retries, and randomized ledger invariants. Do not modify `tests/test_smoke.py`.
