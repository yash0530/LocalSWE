"""Subscription lifecycle management (create, renew, upgrade, cancel)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from .calendar import period_bounds, to_zone
from .invoicing import InvoiceService
from .models import (
    Coupon,
    CurrencyCode,
    InvalidStateError,
    Invoice,
    LineDraft,
    Plan,
    ProrationResult,
    Subscription,
    SubscriptionStatus,
    TaxRule,
)
from .proration import calculate_cancellation_credit, calculate_proration


class SubscriptionService:
    """Manages customer subscriptions and emits renewal/proration invoices."""

    def __init__(self, invoices: InvoiceService) -> None:
        self._invoices = invoices
        self._subscriptions: dict[str, Subscription] = {}
        self._seq = 0

    def next_id(self) -> str:
        self._seq += 1
        return f"sub_{self._seq:06d}"

    def get(self, subscription_id: str) -> Subscription:
        return self._subscriptions[subscription_id]

    def all_subscriptions(self) -> list[Subscription]:
        return list(self._subscriptions.values())

    def create(
        self,
        *,
        customer_id: str,
        plan: Plan,
        started_at: datetime,
        timezone: str = "UTC",
        anchor_day: int | None = None,
        subscription_id: str | None = None,
    ) -> Subscription:
        local_start = to_zone(started_at, timezone)
        anchor = anchor_day if anchor_day is not None else local_start.day
        p_start, p_end = period_bounds(
            local_start, plan.interval, plan.interval_count, timezone, anchor_day=anchor
        )
        sid = subscription_id or self.next_id()
        sub = Subscription(
            subscription_id=sid,
            customer_id=customer_id,
            plan=plan,
            timezone=timezone,
            current_period_start=p_start,
            current_period_end=p_end,
            anchor_day=anchor,
        )
        self._subscriptions[sid] = sub
        return sub

    def renew(
        self,
        subscription_id: str,
        *,
        reporting_currency: CurrencyCode,
        tax_rule: TaxRule | None = None,
        coupon: Coupon | None = None,
    ) -> tuple[Subscription, Invoice]:
        sub = self._subscriptions[subscription_id]
        if sub.status != SubscriptionStatus.ACTIVE:
            raise InvalidStateError(f"cannot renew subscription {subscription_id} in {sub.status}")

        inv = self._invoices.create_invoice(
            customer_id=sub.customer_id,
            currency=sub.plan.currency,
            reporting_currency=reporting_currency,
            issued_at=sub.current_period_start,
            drafts=[
                LineDraft(
                    line_id="plan_charge",
                    description=f"{sub.plan.name} ({sub.plan.interval})",
                    unit_price_minor=sub.plan.price_minor,
                    quantity=Decimal("1"),
                    tax_rule=tax_rule,
                )
            ],
            coupon=coupon,
            tax_inclusive=sub.plan.tax_inclusive,
            subscription_id=sub.subscription_id,
        )
        new_start, new_end = period_bounds(
            sub.current_period_end,
            sub.plan.interval,
            sub.plan.interval_count,
            sub.timezone,
            anchor_day=sub.anchor_day,
        )
        sub.current_period_start = new_start
        sub.current_period_end = new_end
        return sub, inv

    def change_plan(
        self,
        subscription_id: str,
        new_plan: Plan,
        change_at: datetime,
    ) -> ProrationResult:
        sub = self._subscriptions[subscription_id]
        if sub.status != SubscriptionStatus.ACTIVE:
            raise InvalidStateError(f"subscription {subscription_id} is not active")
        if sub.plan.currency != new_plan.currency:
            raise InvalidStateError("plan change requires matching currency")

        result = calculate_proration(
            old_plan=sub.plan,
            new_plan=new_plan,
            period_start=sub.current_period_start,
            period_end=sub.current_period_end,
            change_at=change_at,
            tz_name=sub.timezone,
        )
        sub.plan = new_plan
        return result

    def cancel(self, subscription_id: str, cancel_at: datetime) -> int:
        sub = self._subscriptions[subscription_id]
        if sub.status == SubscriptionStatus.CANCELED:
            raise InvalidStateError(f"subscription {subscription_id} already canceled")
        credit = calculate_cancellation_credit(
            plan=sub.plan,
            period_start=sub.current_period_start,
            period_end=sub.current_period_end,
            cancel_at=cancel_at,
            tz_name=sub.timezone,
        )
        sub.status = SubscriptionStatus.CANCELED
        return credit
