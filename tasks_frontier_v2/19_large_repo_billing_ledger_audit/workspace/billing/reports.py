"""Financial summary and revenue/tax reporting."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from .currencies import round_minor
from .invoicing import InvoiceService
from .ledger import Ledger
from .models import AccountCode, CurrencyCode, SubscriptionStatus
from .subscriptions import SubscriptionService


class ReportingService:
    """Read-only analytical reports backed by the ledger and subledgers."""

    def __init__(
        self,
        ledger: Ledger,
        invoices: InvoiceService,
        subscriptions: SubscriptionService,
    ) -> None:
        self._ledger = ledger
        self._invoices = invoices
        self._subscriptions = subscriptions

    def mrr_by_currency(self) -> dict[CurrencyCode, int]:
        """Compute Monthly Recurring Revenue across active subscriptions."""
        totals: dict[CurrencyCode, int] = defaultdict(int)
        for sub in self._subscriptions.all_subscriptions():
            if sub.status != SubscriptionStatus.ACTIVE:
                continue
            price = Decimal(sub.plan.price_minor)
            if sub.plan.interval == "year":
                monthly = price / (Decimal("12") * Decimal(sub.plan.interval_count))
            else:
                monthly = price / Decimal(sub.plan.interval_count)
            totals[sub.plan.currency] += round_minor(monthly)
        return dict(totals)

    def net_revenue_by_currency(self) -> dict[CurrencyCode, int]:
        """Net credit balance of Revenue minus Refunds Contra."""
        currencies = {inv.currency for inv in self._invoices.all_invoices()}
        out: dict[CurrencyCode, int] = {}
        for cur in currencies:
            rev = -self._ledger.account_balance(AccountCode.REVENUE, cur)
            refunds = self._ledger.account_balance(AccountCode.REFUNDS_CONTRA, cur)
            out[cur] = rev - refunds
        return out

    def tax_liability_by_currency(self) -> dict[CurrencyCode, int]:
        """Net credit balance of Tax Payable per currency."""
        currencies = {inv.currency for inv in self._invoices.all_invoices()}
        return {
            cur: -self._ledger.account_balance(AccountCode.TAX_PAYABLE, cur)
            for cur in currencies
        }

    def aging_buckets(self, currency: CurrencyCode) -> dict[str, int]:
        """Summarize open AR balances by invoice status."""
        open_total = 0
        paid_total = 0
        for inv in self._invoices.all_invoices():
            if inv.currency != currency:
                continue
            open_total += inv.outstanding_minor
            paid_total += inv.amount_paid_minor
        return {"open": open_total, "paid": paid_total}
