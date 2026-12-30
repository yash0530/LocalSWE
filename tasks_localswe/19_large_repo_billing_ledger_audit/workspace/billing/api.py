"""High-level facade orchestrating the billing and ledger subsystems."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from .credit_notes import CreditNoteService
from .fx import FXRateStore
from .idempotency import IdempotencyStore
from .invoicing import InvoiceService
from .ledger import Ledger
from .models import (
    AuditFinding,
    Coupon,
    CreditNote,
    CurrencyCode,
    Invoice,
    LineDraft,
    Plan,
    ProrationResult,
    Refund,
    Subscription,
    TaxRule,
    WebhookEvent,
)
from .reconciliation import ReconciliationService
from .refunds import RefundService
from .reports import ReportingService
from .subscriptions import SubscriptionService
from .webhooks import WebhookProcessor


class BillingEngine:
    """Unified entry point for SaaS billing, ledger postings, and audits."""

    def __init__(
        self,
        reporting_currency: CurrencyCode = CurrencyCode.USD,
        webhook_secret: str | None = None,
    ) -> None:
        self.reporting_currency = reporting_currency
        self.ledger = Ledger()
        self.fx = FXRateStore()
        self.idempotency = IdempotencyStore()
        self.invoices = InvoiceService(self.ledger, self.fx)
        self.credit_notes = CreditNoteService(self.ledger, self.fx, self.invoices)
        self.refunds = RefundService(self.ledger, self.invoices)
        self.subscriptions = SubscriptionService(self.invoices)
        self.webhooks = WebhookProcessor(self.idempotency, secret=webhook_secret)
        self.reconciliation = ReconciliationService(
            self.ledger, self.fx, self.invoices, self.credit_notes, self.refunds
        )
        self.reports = ReportingService(self.ledger, self.invoices, self.subscriptions)

    def create_invoice(
        self,
        *,
        customer_id: str,
        currency: CurrencyCode,
        issued_at: datetime,
        drafts: list[LineDraft],
        coupon: Coupon | None = None,
        tax_inclusive: bool = False,
        invoice_id: str | None = None,
    ) -> Invoice:
        return self.invoices.create_invoice(
            customer_id=customer_id,
            currency=currency,
            reporting_currency=self.reporting_currency,
            issued_at=issued_at,
            drafts=drafts,
            coupon=coupon,
            tax_inclusive=tax_inclusive,
            invoice_id=invoice_id,
        )

    def pay_invoice(
        self, invoice_id: str, amount_minor: int, paid_at: datetime, reference_id: str | None = None
    ) -> Invoice:
        return self.invoices.record_payment(
            invoice_id, amount_minor, paid_at, reference_id=reference_id
        )

    def issue_credit_note(
        self,
        *,
        invoice_id: str,
        issued_at: datetime,
        line_ratios: dict[str, Decimal] | None = None,
        reason: str = "",
    ) -> CreditNote:
        return self.credit_notes.issue_credit_note(
            invoice_id=invoice_id,
            issued_at=issued_at,
            line_ratios=line_ratios,
            reason=reason,
        )

    def refund_invoice(
        self,
        *,
        invoice_id: str,
        issued_at: datetime,
        line_quantities: dict[str, Decimal] | None = None,
        reason: str = "",
    ) -> Refund:
        return self.refunds.create_refund(
            invoice_id=invoice_id,
            issued_at=issued_at,
            line_quantities=line_quantities,
            reason=reason,
        )

    def create_subscription(
        self,
        *,
        customer_id: str,
        plan: Plan,
        started_at: datetime,
        timezone: str = "UTC",
    ) -> Subscription:
        return self.subscriptions.create(
            customer_id=customer_id,
            plan=plan,
            started_at=started_at,
            timezone=timezone,
        )

    def change_plan(
        self, subscription_id: str, new_plan: Plan, change_at: datetime
    ) -> ProrationResult:
        return self.subscriptions.change_plan(subscription_id, new_plan, change_at)

    def process_webhook(self, event: WebhookEvent) -> dict:
        return self.webhooks.process(event)

    def audit(self) -> list[AuditFinding]:
        return self.reconciliation.run_audit()
