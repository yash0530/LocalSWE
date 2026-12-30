"""Invoice generation, multi-line tax/discount calculation, and ledger posting."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from .coupons import allocate_coupon_discounts, apply_coupon_and_tax_to_line, validate_coupon
from .currencies import convert_minor_amount, round_minor
from .fx import FXRateStore
from .ledger import Ledger
from .models import (
    AccountCode,
    Coupon,
    CurrencyCode,
    Invoice,
    InvoiceLine,
    InvoiceStatus,
    JournalLine,
    LineDraft,
)
from .tax import effective_rate


class InvoiceService:
    """Creates finalized invoices and posts them into the double-entry ledger."""

    def __init__(self, ledger: Ledger, fx_store: FXRateStore) -> None:
        self._ledger = ledger
        self._fx = fx_store
        self._invoices: dict[str, Invoice] = {}
        self._redemptions: dict[str, int] = {}
        self._seq = 0

    def next_invoice_id(self) -> str:
        self._seq += 1
        return f"inv_{self._seq:06d}"

    def get(self, invoice_id: str) -> Invoice:
        return self._invoices[invoice_id]

    def all_invoices(self) -> list[Invoice]:
        return list(self._invoices.values())

    def create_invoice(
        self,
        *,
        customer_id: str,
        currency: CurrencyCode,
        reporting_currency: CurrencyCode,
        issued_at: datetime,
        drafts: list[LineDraft],
        coupon: Coupon | None = None,
        tax_inclusive: bool = False,
        subscription_id: str | None = None,
        invoice_id: str | None = None,
        post_to_ledger: bool = True,
        metadata: dict | None = None,
    ) -> Invoice:
        if not drafts:
            raise ValueError("invoice must contain at least one line")

        if coupon is not None:
            validate_coupon(coupon, currency, issued_at, self._redemptions.get(coupon.code, 0))

        raw_grosses = [Decimal(d.unit_price_minor) * d.quantity for d in drafts]
        line_grosses = [round_minor(g) for g in raw_grosses]
        line_discounts = allocate_coupon_discounts(line_grosses, coupon)

        lines: list[InvoiceLine] = []
        exact_net_sum = Decimal("0")
        exact_tax_sum = Decimal("0")
        exact_discount_sum = Decimal("0")

        for draft, raw_gross, gross_minor, disc_minor in zip(
            drafts, raw_grosses, line_grosses, line_discounts
        ):
            rate = effective_rate(draft.tax_rule)
            line_inclusive = tax_inclusive or (draft.tax_rule.inclusive if draft.tax_rule else False)
            applied_disc, net_minor, tax_minor, total_minor = apply_coupon_and_tax_to_line(
                gross_minor=gross_minor,
                discount_minor=disc_minor,
                tax_rule=draft.tax_rule,
                tax_inclusive=line_inclusive,
            )
            lines.append(
                InvoiceLine(
                    line_id=draft.line_id,
                    description=draft.description,
                    unit_price_minor=draft.unit_price_minor,
                    quantity=draft.quantity,
                    gross_minor=gross_minor,
                    discount_minor=applied_disc,
                    net_minor=net_minor,
                    tax_minor=tax_minor,
                    total_minor=total_minor,
                    tax_rate=rate,
                    tax_inclusive=line_inclusive,
                    metadata=dict(draft.metadata),
                )
            )
            # Track unrounded running sums for invoice header rollup.
            if line_inclusive and rate > Decimal("0"):
                exact_after = max(Decimal("0"), raw_gross - Decimal(applied_disc))
                exact_net = exact_after / (Decimal("1") + rate)
                exact_tax = exact_after - exact_net
            else:
                exact_net = max(Decimal("0"), raw_gross - Decimal(applied_disc))
                exact_tax = exact_net * rate
            exact_net_sum += exact_net
            exact_tax_sum += exact_tax
            exact_discount_sum += Decimal(applied_disc)

        subtotal_minor = round_minor(sum((ln.net_minor + ln.discount_minor for ln in lines), 0))
        discount_minor = round_minor(exact_discount_sum)
        tax_minor = round_minor(exact_tax_sum)
        total_minor = round_minor(exact_net_sum + exact_tax_sum)

        fx_rate = self._fx.get_rate(currency, reporting_currency, issued_at)
        reporting_total = convert_minor_amount(total_minor, currency, reporting_currency, fx_rate)

        iid = invoice_id or self.next_invoice_id()
        invoice = Invoice(
            invoice_id=iid,
            customer_id=customer_id,
            currency=currency,
            reporting_currency=reporting_currency,
            issued_at=issued_at,
            fx_rate=fx_rate,
            lines=lines,
            subtotal_minor=subtotal_minor,
            discount_minor=discount_minor,
            tax_minor=tax_minor,
            total_minor=total_minor,
            tax_inclusive=tax_inclusive,
            coupon_code=coupon.code if coupon else None,
            status=InvoiceStatus.OPEN if total_minor > 0 else InvoiceStatus.PAID,
            subscription_id=subscription_id,
            reporting_total_minor=reporting_total,
            reporting_ar_minor=reporting_total,
            metadata=dict(metadata or {}),
        )
        self._invoices[iid] = invoice
        if coupon is not None:
            self._redemptions[coupon.code] = self._redemptions.get(coupon.code, 0) + 1

        if post_to_ledger and total_minor > 0:
            self._post_invoice_entry(invoice)
        return invoice

    def _post_invoice_entry(self, invoice: Invoice) -> None:
        line_net_sum = sum(ln.net_minor for ln in invoice.lines)
        line_tax_sum = sum(ln.tax_minor for ln in invoice.lines)

        journal_lines = [
            JournalLine(
                account=AccountCode.ACCOUNTS_RECEIVABLE,
                currency=invoice.currency,
                debit_minor=invoice.total_minor,
                customer_id=invoice.customer_id,
                memo=f"Invoice {invoice.invoice_id} AR",
            ),
            JournalLine(
                account=AccountCode.REVENUE,
                currency=invoice.currency,
                credit_minor=line_net_sum,
                customer_id=invoice.customer_id,
                memo=f"Invoice {invoice.invoice_id} revenue",
            ),
            JournalLine(
                account=AccountCode.TAX_PAYABLE,
                currency=invoice.currency,
                credit_minor=line_tax_sum,
                customer_id=invoice.customer_id,
                memo=f"Invoice {invoice.invoice_id} tax",
            ),
        ]
        entry = self._ledger.post(
            posted_at=invoice.issued_at,
            reference_type="invoice",
            reference_id=invoice.invoice_id,
            lines=journal_lines,
            description=f"Finalize invoice {invoice.invoice_id}",
        )
        invoice.journal_entry_id = entry.entry_id

    def record_payment(
        self,
        invoice_id: str,
        amount_minor: int,
        paid_at: datetime,
        reference_id: str | None = None,
    ) -> Invoice:
        invoice = self._invoices[invoice_id]
        if amount_minor <= 0:
            raise ValueError("payment amount must be positive")
        invoice.amount_paid_minor += amount_minor
        if invoice.outstanding_minor == 0:
            invoice.status = InvoiceStatus.PAID
        self._ledger.post(
            posted_at=paid_at,
            reference_type="payment",
            reference_id=reference_id or f"pay_{invoice_id}_{invoice.amount_paid_minor}",
            lines=[
                JournalLine(
                    account=AccountCode.CASH,
                    currency=invoice.currency,
                    debit_minor=amount_minor,
                    customer_id=invoice.customer_id,
                    memo=f"Payment for {invoice_id}",
                ),
                JournalLine(
                    account=AccountCode.ACCOUNTS_RECEIVABLE,
                    currency=invoice.currency,
                    credit_minor=amount_minor,
                    customer_id=invoice.customer_id,
                    memo=f"Settle AR for {invoice_id}",
                ),
            ],
            description=f"Record payment on {invoice_id}",
        )
        return invoice
