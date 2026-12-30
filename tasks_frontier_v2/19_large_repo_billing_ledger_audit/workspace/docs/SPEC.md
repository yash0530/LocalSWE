# Billing & Double-Entry Ledger Normative Specification

This document defines the exact financial, temporal, FX, tax, and idempotency semantics for the `billing` package.

## 1. Currency Precision and Rounding
- Every monetary amount is stored as an integer number of ISO 4217 minor units (`USD`/`EUR`/`GBP`/`CHF`/`CAD`: 2 decimals, `JPY`/`KRW`: 0 decimals, `BHD`/`KWD`: 3 decimals).
- All rounding uses **banker's rounding** (`Decimal.ROUND_HALF_EVEN`) to the nearest integer minor unit.
- Fixed-amount coupon allocation across invoice lines uses deterministic **largest-remainder apportionment** so the allocated line discounts sum exactly to the coupon total (capped at the invoice base).

## 2. Invoice Rollups and Double-Entry Ledger Balance
- Each `InvoiceLine` rounds its own `gross_minor`, `discount_minor`, `net_minor`, `tax_minor`, and `total_minor` independently using `ROUND_HALF_EVEN`, maintaining `net_minor + tax_minor == total_minor` strictly.
- Invoice header fields MUST equal the exact sum of the corresponding finalized line fields:
  - `invoice.subtotal_minor == sum(line.net_minor + line.discount_minor for line in invoice.lines)`
  - `invoice.discount_minor == sum(line.discount_minor for line in invoice.lines)`
  - `invoice.tax_minor == sum(line.tax_minor for line in invoice.lines)`
  - `invoice.total_minor == sum(line.total_minor for line in invoice.lines)`
- Consequently, `invoice.subtotal_minor - invoice.discount_minor + invoice.tax_minor == invoice.total_minor` always holds, and every posted `JournalEntry` MUST satisfy `sum(debits) == sum(credits)` per currency strictly.
  - Invoice finalization posts: Debit `ACCOUNTS_RECEIVABLE` = `invoice.total_minor`; Credit `REVENUE` = `sum(line.net_minor)`; Credit `TAX_PAYABLE` = `sum(line.tax_minor)`.

## 3. Coupon and Tax Ordering
- **Tax-exclusive pricing (`tax_inclusive = False`)**:
  1. Start from pre-tax `gross_minor = round_minor(unit_price_minor * quantity)`.
  2. Apply coupon discount to the pre-tax gross: `applied_discount = min(gross_minor, discount_minor)`, `net_minor = gross_minor - applied_discount`.
  3. Compute tax on the **post-discount** taxable base: `tax_minor = round_minor(net_minor * effective_tax_rate)`.
  4. `total_minor = net_minor + tax_minor`.
- **Tax-inclusive pricing (`tax_inclusive = True`)**:
  1. Start from tax-inclusive `gross_minor = round_minor(unit_price_minor * quantity)`.
  2. Apply coupon discount to the **tax-inclusive total**: `applied_discount = min(gross_minor, discount_minor)`, `discounted_total = gross_minor - applied_discount`.
  3. Extract tax from `discounted_total`: `net_minor = round_minor(discounted_total / (1 + effective_tax_rate))`, `tax_minor = discounted_total - net_minor`, `total_minor = discounted_total`.
- Reverse-charge tax rules have `effective_tax_rate = 0`.

## 4. Proration, Timezones, DST, and Leap Years
- Subscription periods are anchored in the customer's IANA timezone (`ZoneInfo`). Month/year advancement clamps day-of-month to the target month's last day (e.g., Jan 31 -> Feb 28 in non-leap years, Feb 29 in leap years; Feb 29 + 1 year -> Feb 28).
- Proration fractions MUST be computed using **exact elapsed real UTC seconds** divided by **exact total real UTC seconds in the billing period**:
  - `elapsed_fraction = elapsed_utc_seconds(period_start, change_at) / elapsed_utc_seconds(period_start, period_end)`
  - `remaining_fraction = 1 - elapsed_fraction`
  - Clamped to `[0, 1]` when `change_at <= period_start` or `change_at >= period_end`.
- This applies uniformly to monthly and annual plans, including 23-hour spring-forward DST days, 25-hour fall-back DST days, and 366-day leap years containing Feb 29. Never assume a fixed 365-day year or naive wall-clock date subtraction.
- `unused_credit_minor = round_minor(old_plan.price_minor * remaining_fraction)`
- `new_charge_minor = round_minor(new_plan.price_minor * remaining_fraction)`
- `net_due_minor = new_charge_minor - unused_credit_minor`

## 5. Multi-Currency Credit Notes and FX Valuation
- Invoices record `fx_rate` effective at `invoice.issued_at` (the invoice-time rate from `invoice.currency` to `invoice.reporting_currency`).
- Credit notes MUST be valued in the reporting currency using the FX rate effective at **`credit_note.issued_at`** (NOT the original invoice's `issued_at` rate):
  - `credit_note.fx_rate = fx_store.get_rate(invoice.currency, invoice.reporting_currency, credit_note.issued_at)`
  - `reporting_net_minor = convert_minor_amount(net_minor, currency, reporting_currency, credit_note.fx_rate)`
  - `reporting_tax_minor = convert_minor_amount(tax_minor, currency, reporting_currency, credit_note.fx_rate)`
- To keep reporting-currency AR consistent with the original invoice carrying value:
  - `reporting_ar_reversal_minor = convert_minor_amount(total_minor, currency, reporting_currency, invoice.fx_rate)`
  - `reporting_fx_variance_minor = (reporting_net_minor + reporting_tax_minor) - reporting_ar_reversal_minor`
- Double-entry postings for credit notes remain balanced in `invoice.currency` (Debit `REVENUE`, Debit `TAX_PAYABLE`, Credit `ACCOUNTS_RECEIVABLE`).

## 6. Refunds
- Refunds reverse the **actual net charged amounts** (after discounts and with tax properly separated for tax-inclusive lines), never double-crediting discounts or tax:
  - For each refunded line with quantity ratio `ratio = req_qty / inv_line.quantity`:
    - `net_minor = round_minor(inv_line.net_minor * ratio)`
    - `tax_minor = round_minor(inv_line.tax_minor * ratio)`
    - `line_total = net_minor + tax_minor`
- The maximum refundable remaining amount on an invoice MUST account for **both** previously refunded amounts **and** previously credited amounts:
  - `refundable_remaining = max(0, invoice.total_minor - invoice.amount_refunded_minor - invoice.amount_credited_minor)`
- Double-entry postings for refunds: Debit `REFUNDS_CONTRA` = `total_net`, Debit `TAX_PAYABLE` = `total_tax`, Credit `CASH` = `total_gross`.

## 7. Webhook Processing and Partial-Replay Idempotency
- Webhook events contain an ordered tuple of `WebhookAction` items under a shared `event_id`.
- Idempotency MUST be enforced at **both** the event level and the individual action (`action_id`) level:
  - Replaying a completed `event_id` with the same payload fingerprint returns `{"event_id": ..., "duplicate": True, "results": cached_results}` without executing any handler again.
  - Reusing an `event_id` with a conflicting payload fingerprint MUST raise `IdempotencyConflictError`.
  - If action `i` succeeds and action `j > i` raises an exception, action `i`'s completion and result MUST remain checkpointed in `IdempotencyStore` (e.g., `mark_step_completed(event_id, action.action_id, outcome)`).
  - On retry of the same `event_id`, already-completed actions MUST be skipped (reusing their cached step results and NOT re-invoking their handlers or double-applying side effects), while remaining actions execute in order. Once all actions succeed, the event is marked `completed`.
