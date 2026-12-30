"""Smoke tests covering basic happy-path billing operations."""

from datetime import datetime, timezone
from decimal import Decimal

from billing import (
    AccountCode,
    BillingEngine,
    Coupon,
    CouponType,
    CurrencyCode,
    Plan,
    TaxRule,
    WebhookEvent,
)
from billing.models import LineDraft, WebhookAction


def _engine() -> BillingEngine:
    eng = BillingEngine(reporting_currency=CurrencyCode.USD)
    eng.fx.record(CurrencyCode.EUR, CurrencyCode.USD, "1.10", datetime(2025, 1, 1, tzinfo=timezone.utc))
    return eng


def test_simple_invoice_and_payment() -> None:
    eng = _engine()
    tax = TaxRule(jurisdiction="US-CA", rate=Decimal("0.10"))
    inv = eng.create_invoice(
        customer_id="cust_1",
        currency=CurrencyCode.USD,
        issued_at=datetime(2025, 1, 15, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Pro Seat", 10000, Decimal("2"), tax_rule=tax)],
    )
    assert inv.subtotal_minor == 20000
    assert inv.tax_minor == 2000
    assert inv.total_minor == 22000
    eng.pay_invoice(inv.invoice_id, 22000, datetime(2025, 1, 16, tzinfo=timezone.utc))
    assert inv.outstanding_minor == 0
    assert eng.ledger.account_balance(AccountCode.CASH, CurrencyCode.USD) == 22000
    assert eng.audit() == []


def test_coupon_without_tax() -> None:
    eng = _engine()
    coupon = Coupon(code="SAVE20", coupon_type=CouponType.PERCENT, percent=Decimal("20"))
    inv = eng.create_invoice(
        customer_id="cust_2",
        currency=CurrencyCode.USD,
        issued_at=datetime(2025, 2, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Starter", 10000, Decimal("1"))],
        coupon=coupon,
    )
    assert inv.discount_minor == 2000
    assert inv.total_minor == 8000
    assert eng.audit() == []


def test_same_day_credit_note_and_full_refund() -> None:
    eng = _engine()
    inv = eng.create_invoice(
        customer_id="cust_3",
        currency=CurrencyCode.EUR,
        issued_at=datetime(2025, 3, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Addon", 5000, Decimal("1"))],
    )
    cn = eng.issue_credit_note(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2025, 3, 1, 12, tzinfo=timezone.utc),
        line_ratios={"l1": Decimal("0.5")},
    )
    assert cn.total_minor == 2500
    assert cn.reporting_fx_variance_minor == 0

    inv2 = eng.create_invoice(
        customer_id="cust_4",
        currency=CurrencyCode.USD,
        issued_at=datetime(2025, 3, 2, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Service", 4000, Decimal("1"))],
    )
    eng.pay_invoice(inv2.invoice_id, 4000, datetime(2025, 3, 2, tzinfo=timezone.utc))
    ref = eng.refund_invoice(
        invoice_id=inv2.invoice_id,
        issued_at=datetime(2025, 3, 3, tzinfo=timezone.utc),
    )
    assert ref.total_minor == 4000
    assert eng.audit() == []


def test_basic_monthly_proration_utc() -> None:
    eng = _engine()
    old_plan = Plan("basic", "Basic", 3000, CurrencyCode.USD, "month")
    new_plan = Plan("pro", "Pro", 6000, CurrencyCode.USD, "month")
    sub = eng.create_subscription(
        customer_id="cust_5",
        plan=old_plan,
        started_at=datetime(2025, 4, 1, tzinfo=timezone.utc),
        timezone="UTC",
    )
    res = eng.change_plan(sub.subscription_id, new_plan, datetime(2025, 4, 16, tzinfo=timezone.utc))
    assert res.unused_credit_minor == 1500
    assert res.new_charge_minor == 3000
    assert res.net_due_minor == 1500


def test_happy_path_webhook_and_duplicate() -> None:
    eng = _engine()
    calls: list[str] = []
    eng.webhooks.register_handler("a", lambda ev, act: calls.append(act.action_id) or "ok_a")
    eng.webhooks.register_handler("b", lambda ev, act: calls.append(act.action_id) or "ok_b")
    ev = WebhookEvent(
        event_id="evt_1",
        event_type="invoice.paid",
        created_at=datetime(2025, 5, 1, tzinfo=timezone.utc),
        actions=(
            WebhookAction("act_1", "a", {"x": 1}),
            WebhookAction("act_2", "b", {"y": 2}),
        ),
    )
    first = eng.process_webhook(ev)
    second = eng.process_webhook(ev)
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert calls == ["act_1", "act_2"]
