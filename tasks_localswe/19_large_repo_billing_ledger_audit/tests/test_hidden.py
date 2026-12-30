"""Comprehensive hidden verification suite for billing & double-entry ledger."""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from billing import (
    AccountCode,
    BillingEngine,
    Coupon,
    CouponType,
    CurrencyCode,
    IdempotencyConflictError,
    Plan,
    TaxRule,
    TransientGatewayError,
    UnbalancedEntryError,
    WebhookEvent,
)
from billing.calendar import elapsed_utc_seconds
from billing.coupons import apply_coupon_and_tax_to_line
from billing.currencies import convert_minor_amount, round_minor
from billing.models import InvalidStateError, LineDraft, WebhookAction
from billing.webhooks import sign_webhook_payload, verify_webhook_signature


def _make_engine() -> BillingEngine:
    eng = BillingEngine(reporting_currency=CurrencyCode.USD)
    eng.fx.record(CurrencyCode.EUR, CurrencyCode.USD, "1.10", datetime(2024, 1, 1, tzinfo=timezone.utc))
    eng.fx.record(CurrencyCode.EUR, CurrencyCode.USD, "1.25", datetime(2024, 6, 1, tzinfo=timezone.utc))
    eng.fx.record(CurrencyCode.EUR, CurrencyCode.USD, "1.05", datetime(2024, 9, 1, tzinfo=timezone.utc))
    eng.fx.record(CurrencyCode.GBP, CurrencyCode.USD, "1.27", datetime(2024, 1, 1, tzinfo=timezone.utc))
    eng.fx.record(CurrencyCode.GBP, CurrencyCode.USD, "1.32", datetime(2024, 7, 1, tzinfo=timezone.utc))
    eng.fx.record(CurrencyCode.JPY, CurrencyCode.USD, "0.0067", datetime(2024, 1, 1, tzinfo=timezone.utc))
    eng.fx.record(CurrencyCode.JPY, CurrencyCode.USD, "0.0072", datetime(2024, 8, 1, tzinfo=timezone.utc))
    eng.fx.record(CurrencyCode.BHD, CurrencyCode.USD, "2.65", datetime(2024, 1, 1, tzinfo=timezone.utc))
    return eng


# ---------------------------------------------------------------------------
# 1. Banker's rounding & multi-line double-entry balance (8 tests)
# ---------------------------------------------------------------------------


def test_multiline_bankers_rounding_tax_825() -> None:
    eng = _make_engine()
    tax = TaxRule("US-TX", Decimal("0.0825"))
    # 3 lines of $10.00 -> each tax = round_half_even(82.5) = 82; sum=246 vs round(247.5)=248
    inv = eng.create_invoice(
        customer_id="c1",
        currency=CurrencyCode.USD,
        issued_at=datetime(2024, 2, 1, tzinfo=timezone.utc),
        drafts=[
            LineDraft("l1", "Seat A", 1000, Decimal("1"), tax_rule=tax),
            LineDraft("l2", "Seat B", 1000, Decimal("1"), tax_rule=tax),
            LineDraft("l3", "Seat C", 1000, Decimal("1"), tax_rule=tax),
        ],
    )
    assert inv.tax_minor == sum(ln.tax_minor for ln in inv.lines) == 246
    assert inv.total_minor == sum(ln.total_minor for ln in inv.lines) == 3246
    assert eng.ledger.check_global_balance() == {CurrencyCode.USD: 0}
    assert eng.audit() == []


def test_multiline_fractional_quantities_rollup() -> None:
    eng = _make_engine()
    tax = TaxRule("US-WA", Decimal("0.075"))
    drafts = [
        LineDraft(f"l{i}", f"Usage {i}", 101, Decimal("1.5"), tax_rule=tax)
        for i in range(7)
    ]
    inv = eng.create_invoice(
        customer_id="c2",
        currency=CurrencyCode.USD,
        issued_at=datetime(2024, 2, 10, tzinfo=timezone.utc),
        drafts=drafts,
    )
    assert inv.subtotal_minor == sum(ln.net_minor + ln.discount_minor for ln in inv.lines)
    assert inv.tax_minor == sum(ln.tax_minor for ln in inv.lines)
    assert inv.total_minor == sum(ln.total_minor for ln in inv.lines)
    assert eng.audit() == []


def test_multiline_split_fixed_coupon_preserves_balance() -> None:
    eng = _make_engine()
    tax = TaxRule("DE", Decimal("0.19"))
    coupon = Coupon("FLAT10", CouponType.FIXED_AMOUNT, amount_minor=1000, currency=CurrencyCode.EUR)
    inv = eng.create_invoice(
        customer_id="c3",
        currency=CurrencyCode.EUR,
        issued_at=datetime(2024, 3, 1, tzinfo=timezone.utc),
        drafts=[
            LineDraft("l1", "A", 1000, Decimal("1"), tax_rule=tax),
            LineDraft("l2", "B", 1000, Decimal("1"), tax_rule=tax),
            LineDraft("l3", "C", 1000, Decimal("1"), tax_rule=tax),
        ],
        coupon=coupon,
    )
    assert inv.discount_minor == 1000
    assert sum(ln.discount_minor for ln in inv.lines) == 1000
    assert inv.tax_minor == sum(ln.tax_minor for ln in inv.lines)
    assert inv.total_minor == sum(ln.total_minor for ln in inv.lines)
    assert eng.audit() == []


def test_multiline_tax_inclusive_rounding_balance() -> None:
    eng = _make_engine()
    tax = TaxRule("GB", Decimal("0.20"), inclusive=True)
    inv = eng.create_invoice(
        customer_id="c4",
        currency=CurrencyCode.GBP,
        issued_at=datetime(2024, 4, 1, tzinfo=timezone.utc),
        drafts=[LineDraft(f"l{i}", "Item", 1001, Decimal("1"), tax_rule=tax) for i in range(5)],
        tax_inclusive=True,
    )
    assert inv.total_minor == 5005
    assert inv.tax_minor == sum(ln.tax_minor for ln in inv.lines)
    assert inv.subtotal_minor - inv.discount_minor + inv.tax_minor == inv.total_minor
    assert eng.audit() == []


def test_zero_decimal_currency_jpy_multiline() -> None:
    eng = _make_engine()
    tax = TaxRule("JP", Decimal("0.10"))
    inv = eng.create_invoice(
        customer_id="c_jp",
        currency=CurrencyCode.JPY,
        issued_at=datetime(2024, 5, 1, tzinfo=timezone.utc),
        drafts=[
            LineDraft("l1", "Tier1", 335, Decimal("1"), tax_rule=tax),
            LineDraft("l2", "Tier2", 335, Decimal("1"), tax_rule=tax),
            LineDraft("l3", "Tier3", 335, Decimal("1"), tax_rule=tax),
        ],
    )
    assert inv.tax_minor == sum(ln.tax_minor for ln in inv.lines)
    assert inv.total_minor == sum(ln.total_minor for ln in inv.lines)
    assert eng.audit() == []


def test_three_decimal_currency_bhd_multiline() -> None:
    eng = _make_engine()
    tax = TaxRule("BH", Decimal("0.10"))
    inv = eng.create_invoice(
        customer_id="c_bh",
        currency=CurrencyCode.BHD,
        issued_at=datetime(2024, 5, 1, tzinfo=timezone.utc),
        drafts=[LineDraft(f"l{i}", "Svc", 1005, Decimal("1"), tax_rule=tax) for i in range(4)],
    )
    assert inv.tax_minor == sum(ln.tax_minor for ln in inv.lines)
    assert inv.total_minor == sum(ln.total_minor for ln in inv.lines)
    assert eng.audit() == []


def test_mixed_tax_rates_and_reverse_charge() -> None:
    eng = _make_engine()
    inv = eng.create_invoice(
        customer_id="c_mix",
        currency=CurrencyCode.EUR,
        issued_at=datetime(2024, 5, 10, tzinfo=timezone.utc),
        drafts=[
            LineDraft("l1", "Std", 1000, Decimal("1"), tax_rule=TaxRule("DE", Decimal("0.075"))),
            LineDraft("l2", "Low", 1000, Decimal("1"), tax_rule=TaxRule("DE", Decimal("0.075"))),
            LineDraft("l3", "Rev", 2500, Decimal("1"), tax_rule=TaxRule("IE", Decimal("0.23"), reverse_charge=True)),
        ],
    )
    assert inv.lines[2].tax_minor == 0
    assert inv.tax_minor == sum(ln.tax_minor for ln in inv.lines)
    assert inv.total_minor == sum(ln.total_minor for ln in inv.lines)
    assert eng.audit() == []


def test_ledger_rejects_unbalanced_manual_post() -> None:
    from billing.models import JournalLine

    eng = _make_engine()
    with pytest.raises(UnbalancedEntryError):
        eng.ledger.post(
            posted_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
            reference_type="manual",
            reference_id="m1",
            lines=[
                JournalLine(AccountCode.CASH, CurrencyCode.USD, debit_minor=100),
                JournalLine(AccountCode.REVENUE, CurrencyCode.USD, credit_minor=99),
            ],
        )


# ---------------------------------------------------------------------------
# 2. DST / Leap-year / Feb-29 proration (7 tests)
# ---------------------------------------------------------------------------


def test_leap_year_annual_proration_mid_year() -> None:
    eng = _make_engine()
    old_plan = Plan("ent_yr", "Enterprise Annual", 36600, CurrencyCode.USD, "year")
    new_plan = Plan("ult_yr", "Ultimate Annual", 73200, CurrencyCode.USD, "year")
    sub = eng.create_subscription(
        customer_id="c_leap",
        plan=old_plan,
        started_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        timezone="UTC",
    )
    change_at = datetime(2024, 7, 1, tzinfo=timezone.utc)  # 182 elapsed, 184 remaining of 366
    res = eng.change_plan(sub.subscription_id, new_plan, change_at)
    assert res.unused_credit_minor == 18400
    assert res.new_charge_minor == 36800
    assert res.net_due_minor == 18400


def test_leap_year_annual_last_day_not_zero() -> None:
    eng = _make_engine()
    old_plan = Plan("yr1", "Year1", 36600, CurrencyCode.USD, "year")
    new_plan = Plan("yr2", "Year2", 36600, CurrencyCode.USD, "year")
    sub = eng.create_subscription(
        customer_id="c_leap2",
        plan=old_plan,
        started_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        timezone="UTC",
    )
    res = eng.change_plan(sub.subscription_id, new_plan, datetime(2024, 12, 31, tzinfo=timezone.utc))
    assert res.unused_credit_minor == 100
    assert res.new_charge_minor == 100
    assert res.elapsed_fraction == Decimal(365) / Decimal(366)


def test_feb29_subscription_annual_clamp_and_proration() -> None:
    eng = _make_engine()
    old_plan = Plan("yr", "Year", 36500, CurrencyCode.USD, "year")
    new_plan = Plan("yr_plus", "Year+", 73000, CurrencyCode.USD, "year")
    sub = eng.create_subscription(
        customer_id="c_feb29",
        plan=old_plan,
        started_at=datetime(2024, 2, 29, tzinfo=timezone.utc),
        timezone="UTC",
    )
    assert sub.current_period_end == datetime(2025, 2, 28, tzinfo=timezone.utc)
    # 2024-02-29 to 2025-02-28 is 365 real days (2024-02-29 IS included)
    res = eng.change_plan(sub.subscription_id, new_plan, datetime(2024, 3, 1, tzinfo=timezone.utc))
    assert res.unused_credit_minor == 36400
    assert res.new_charge_minor == 72800


def test_dst_spring_forward_ny_exact_hours() -> None:
    eng = _make_engine()
    tz = ZoneInfo("America/New_York")
    # 2024-03-10 is spring forward (23 hours). Month Mar 1 -> Apr 1 has 743 real hours.
    start = datetime(2024, 3, 1, 0, 0, tzinfo=tz)
    change = datetime(2024, 3, 11, 0, 0, tzinfo=tz)  # 239 elapsed hours (9*24 + 23)
    old_plan = Plan("m1", "M1", 74300, CurrencyCode.USD, "month")
    new_plan = Plan("m2", "M2", 148600, CurrencyCode.USD, "month")
    sub = eng.create_subscription(
        customer_id="c_ny_spring",
        plan=old_plan,
        started_at=start,
        timezone="America/New_York",
    )
    res = eng.change_plan(sub.subscription_id, new_plan, change)
    total_s = elapsed_utc_seconds(sub.current_period_start, sub.current_period_end)
    rem_s = elapsed_utc_seconds(change, sub.current_period_end)
    assert total_s == 743 * 3600
    assert rem_s == 504 * 3600
    assert res.unused_credit_minor == 50400
    assert res.new_charge_minor == 100800


def test_dst_fall_back_ny_exact_hours() -> None:
    eng = _make_engine()
    tz = ZoneInfo("America/New_York")
    # 2024-11-03 is fall back (25 hours). Nov 1 -> Dec 1 has 721 real hours.
    start = datetime(2024, 11, 1, 0, 0, tzinfo=tz)
    change = datetime(2024, 11, 4, 0, 0, tzinfo=tz)  # 73 elapsed hours (2*24 + 25)
    old_plan = Plan("m1", "M1", 72100, CurrencyCode.USD, "month")
    new_plan = Plan("m2", "M2", 72100, CurrencyCode.USD, "month")
    sub = eng.create_subscription(
        customer_id="c_ny_fall",
        plan=old_plan,
        started_at=start,
        timezone="America/New_York",
    )
    res = eng.change_plan(sub.subscription_id, new_plan, change)
    assert res.unused_credit_minor == 64800


def test_dst_europe_london_subday_proration() -> None:
    eng = _make_engine()
    tz = ZoneInfo("Europe/London")
    start = datetime(2024, 3, 30, 0, 0, tzinfo=tz)
    old_plan = Plan("m1", "M1", 10000, CurrencyCode.GBP, "month")
    sub = eng.create_subscription(
        customer_id="c_ldn",
        plan=old_plan,
        started_at=start,
        timezone="Europe/London",
    )
    change = datetime(2024, 3, 31, 12, 0, tzinfo=tz)
    credit = eng.subscriptions.cancel(sub.subscription_id, change)
    total_s = elapsed_utc_seconds(sub.current_period_start, sub.current_period_end)
    rem_s = elapsed_utc_seconds(change, sub.current_period_end)
    expected = round_minor(Decimal(10000) * Decimal(rem_s) / Decimal(total_s))
    assert credit == expected


def test_proration_clamps_before_and_after_bounds() -> None:
    eng = _make_engine()
    old_plan = Plan("m1", "M1", 5000, CurrencyCode.USD, "month")
    new_plan = Plan("m2", "M2", 10000, CurrencyCode.USD, "month")
    sub = eng.create_subscription(
        customer_id="c_clamp",
        plan=old_plan,
        started_at=datetime(2024, 6, 1, tzinfo=timezone.utc),
        timezone="UTC",
    )
    before = eng.change_plan(sub.subscription_id, new_plan, datetime(2024, 5, 31, tzinfo=timezone.utc))
    assert before.unused_credit_minor == 5000
    assert before.new_charge_minor == 10000
    after = eng.change_plan(sub.subscription_id, old_plan, datetime(2024, 7, 15, tzinfo=timezone.utc))
    assert after.unused_credit_minor == 0
    assert after.new_charge_minor == 0


# ---------------------------------------------------------------------------
# 3. Webhook partial-replay idempotency (6 tests)
# ---------------------------------------------------------------------------


def test_webhook_partial_failure_does_not_duplicate_step1() -> None:
    eng = _make_engine()
    counts = {"charge": 0, "notify": 0}
    fail_once = {"flag": True}

    def handle_charge(ev: WebhookEvent, act: WebhookAction) -> str:
        counts["charge"] += 1
        return f"ch_{counts['charge']}"

    def handle_notify(ev: WebhookEvent, act: WebhookAction) -> str:
        counts["notify"] += 1
        if fail_once["flag"]:
            fail_once["flag"] = False
            raise TransientGatewayError("downstream timeout")
        return "notified"

    eng.webhooks.register_handler("charge", handle_charge)
    eng.webhooks.register_handler("notify", handle_notify)

    ev = WebhookEvent(
        event_id="evt_partial_1",
        event_type="checkout.completed",
        created_at=datetime(2024, 6, 1, tzinfo=timezone.utc),
        actions=(
            WebhookAction("act_charge", "charge", {"amount": 5000}),
            WebhookAction("act_notify", "notify", {"email": "a@example.com"}),
        ),
    )

    with pytest.raises(TransientGatewayError):
        eng.process_webhook(ev)
    assert counts == {"charge": 1, "notify": 1}

    res = eng.process_webhook(ev)
    assert res["duplicate"] is False
    assert res["results"] == {"act_charge": "ch_1", "act_notify": "notified"}
    assert counts == {"charge": 1, "notify": 2}

    replay = eng.process_webhook(ev)
    assert replay["duplicate"] is True
    assert replay["results"] == {"act_charge": "ch_1", "act_notify": "notified"}
    assert counts == {"charge": 1, "notify": 2}


def test_webhook_multi_step_ledger_retry_no_double_posting() -> None:
    eng = _make_engine()
    inv = eng.create_invoice(
        customer_id="c_wh",
        currency=CurrencyCode.USD,
        issued_at=datetime(2024, 6, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Plan", 10000, Decimal("1"))],
    )
    attempts = {"step2": 0}

    def pay_step(ev: WebhookEvent, act: WebhookAction) -> str:
        eng.pay_invoice(act.payload["invoice_id"], act.payload["amount"], ev.created_at, reference_id=act.action_id)
        return "paid"

    def audit_step(ev: WebhookEvent, act: WebhookAction) -> str:
        attempts["step2"] += 1
        if attempts["step2"] < 3:
            raise TransientGatewayError("retry me")
        return "synced"

    eng.webhooks.register_handler("pay", pay_step)
    eng.webhooks.register_handler("sync", audit_step)

    ev = WebhookEvent(
        event_id="evt_wh_ledger",
        event_type="payment.succeeded",
        created_at=datetime(2024, 6, 2, tzinfo=timezone.utc),
        actions=(
            WebhookAction("pay_1", "pay", {"invoice_id": inv.invoice_id, "amount": 10000}),
            WebhookAction("sync_1", "sync", {"target": "erp"}),
        ),
    )

    for _ in range(2):
        with pytest.raises(TransientGatewayError):
            eng.process_webhook(ev)

    out = eng.process_webhook(ev)
    assert out["results"] == {"pay_1": "paid", "sync_1": "synced"}
    assert inv.amount_paid_minor == 10000
    assert eng.ledger.account_balance(AccountCode.CASH, CurrencyCode.USD) == 10000
    assert eng.audit() == []


def test_webhook_conflict_fingerprint_raises() -> None:
    eng = _make_engine()
    eng.webhooks.register_handler("noop", lambda ev, act: "ok")
    ev1 = WebhookEvent(
        event_id="evt_dup",
        event_type="test",
        created_at=datetime(2024, 6, 1, tzinfo=timezone.utc),
        actions=(WebhookAction("a1", "noop", {"v": 1}),),
    )
    ev2 = WebhookEvent(
        event_id="evt_dup",
        event_type="test",
        created_at=datetime(2024, 6, 1, tzinfo=timezone.utc),
        actions=(WebhookAction("a1", "noop", {"v": 2}),),
    )
    eng.process_webhook(ev1)
    with pytest.raises(IdempotencyConflictError):
        eng.process_webhook(ev2)


def test_webhook_three_actions_fail_on_third() -> None:
    eng = _make_engine()
    executed: list[str] = []
    fail_flag = {"on": True}

    def handler(ev: WebhookEvent, act: WebhookAction) -> str:
        executed.append(act.action_id)
        if act.action_id == "a3" and fail_flag["on"]:
            fail_flag["on"] = False
            raise TransientGatewayError("boom")
        return f"res_{act.action_id}"

    eng.webhooks.register_handler("do", handler)
    ev = WebhookEvent(
        event_id="evt_3",
        event_type="batch",
        created_at=datetime(2024, 6, 1, tzinfo=timezone.utc),
        actions=(
            WebhookAction("a1", "do", {}),
            WebhookAction("a2", "do", {}),
            WebhookAction("a3", "do", {}),
        ),
    )
    with pytest.raises(TransientGatewayError):
        eng.process_webhook(ev)
    out = eng.process_webhook(ev)
    assert executed == ["a1", "a2", "a3", "a3"]
    assert out["results"] == {"a1": "res_a1", "a2": "res_a2", "a3": "res_a3"}


def test_webhook_step_failure_preserves_none_return_value() -> None:
    eng = _make_engine()
    calls = {"a1": 0, "a2": 0}

    def h1(ev: WebhookEvent, act: WebhookAction):
        calls["a1"] += 1
        return None  # falsy / None result must still count as completed!

    def h2(ev: WebhookEvent, act: WebhookAction):
        calls["a2"] += 1
        if calls["a2"] == 1:
            raise TransientGatewayError("fail once")
        return "done"

    eng.webhooks.register_handler("h1", h1)
    eng.webhooks.register_handler("h2", h2)
    ev = WebhookEvent(
        event_id="evt_none",
        event_type="test",
        created_at=datetime(2024, 6, 1, tzinfo=timezone.utc),
        actions=(WebhookAction("a1", "h1", {}), WebhookAction("a2", "h2", {})),
    )
    with pytest.raises(TransientGatewayError):
        eng.process_webhook(ev)
    res = eng.process_webhook(ev)
    assert calls == {"a1": 1, "a2": 2}
    assert res["results"] == {"a1": None, "a2": "done"}


def test_webhook_signature_helper() -> None:
    sig = sign_webhook_payload("sec", "evt_1", "invoice.paid", '{"ok":true}')
    assert verify_webhook_signature("sec", "evt_1", "invoice.paid", '{"ok":true}', sig)
    assert not verify_webhook_signature("wrong", "evt_1", "invoice.paid", '{"ok":true}', sig)


# ---------------------------------------------------------------------------
# 4. Multi-currency credit-note FX timestamp valuation (6 tests)
# ---------------------------------------------------------------------------


def test_eur_credit_note_uses_credit_note_date_fx_gain_loss() -> None:
    eng = _make_engine()
    # Issued 2024-05-01 at 1.10; credit note 2024-06-15 at 1.25
    inv = eng.create_invoice(
        customer_id="c_fx1",
        currency=CurrencyCode.EUR,
        issued_at=datetime(2024, 5, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Annual", 10000, Decimal("1"), tax_rule=TaxRule("DE", Decimal("0.20")))],
    )
    assert inv.fx_rate == Decimal("1.10")
    cn = eng.issue_credit_note(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 6, 15, tzinfo=timezone.utc),
    )
    assert cn.fx_rate == Decimal("1.25")
    assert cn.reporting_net_minor == 12500
    assert cn.reporting_tax_minor == 2500
    assert cn.reporting_ar_reversal_minor == 13200  # 12000 * 1.10
    assert cn.reporting_fx_variance_minor == 1800   # 15000 - 13200
    assert eng.audit() == []


def test_eur_credit_note_fx_strengthening_negative_variance() -> None:
    eng = _make_engine()
    inv = eng.create_invoice(
        customer_id="c_fx2",
        currency=CurrencyCode.EUR,
        issued_at=datetime(2024, 6, 10, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Svc", 10000, Decimal("1"))],
    )
    cn = eng.issue_credit_note(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 9, 10, tzinfo=timezone.utc),
    )
    assert cn.fx_rate == Decimal("1.05")
    assert cn.reporting_ar_reversal_minor == 12500
    assert cn.reporting_net_minor == 10500
    assert cn.reporting_fx_variance_minor == -2000
    assert eng.audit() == []


def test_gbp_partial_credit_note_fx_variance() -> None:
    eng = _make_engine()
    inv = eng.create_invoice(
        customer_id="c_fx3",
        currency=CurrencyCode.GBP,
        issued_at=datetime(2024, 2, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Plan", 20000, Decimal("1"))],
    )
    cn = eng.issue_credit_note(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 7, 15, tzinfo=timezone.utc),
        line_ratios={"l1": Decimal("0.5")},
    )
    assert cn.fx_rate == Decimal("1.32")
    assert cn.reporting_ar_reversal_minor == 12700
    assert cn.reporting_net_minor == 13200
    assert cn.reporting_fx_variance_minor == 500
    assert inv.outstanding_minor == 10000
    assert eng.audit() == []


def test_jpy_to_usd_credit_note_cross_exponent_fx() -> None:
    eng = _make_engine()
    inv = eng.create_invoice(
        customer_id="c_fx_jpy",
        currency=CurrencyCode.JPY,
        issued_at=datetime(2024, 2, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Japan Plan", 10000, Decimal("1"))],
    )
    cn = eng.issue_credit_note(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 8, 15, tzinfo=timezone.utc),
    )
    assert cn.fx_rate == Decimal("0.0072")
    assert cn.reporting_ar_reversal_minor == convert_minor_amount(10000, CurrencyCode.JPY, CurrencyCode.USD, Decimal("0.0067"))
    assert cn.reporting_net_minor == convert_minor_amount(10000, CurrencyCode.JPY, CurrencyCode.USD, Decimal("0.0072"))
    assert cn.reporting_fx_variance_minor == cn.reporting_net_minor - cn.reporting_ar_reversal_minor
    assert eng.audit() == []


def test_multiple_credit_notes_different_fx_dates() -> None:
    eng = _make_engine()
    inv = eng.create_invoice(
        customer_id="c_fx_multi",
        currency=CurrencyCode.EUR,
        issued_at=datetime(2024, 2, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Plan", 10000, Decimal("1"))],
    )
    cn1 = eng.issue_credit_note(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 6, 15, tzinfo=timezone.utc),
        line_ratios={"l1": Decimal("0.4")},
    )
    cn2 = eng.issue_credit_note(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 9, 15, tzinfo=timezone.utc),
        line_ratios={"l1": Decimal("0.6")},
    )
    assert cn1.fx_rate == Decimal("1.25")
    assert cn2.fx_rate == Decimal("1.05")
    assert inv.outstanding_minor == 0
    assert eng.audit() == []


def test_credit_note_over_credit_rejected() -> None:
    eng = _make_engine()
    inv = eng.create_invoice(
        customer_id="c_fx_err",
        currency=CurrencyCode.EUR,
        issued_at=datetime(2024, 2, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Plan", 5000, Decimal("1"))],
    )
    eng.issue_credit_note(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 6, 1, tzinfo=timezone.utc),
        line_ratios={"l1": Decimal("0.7")},
    )
    with pytest.raises(InvalidStateError):
        eng.issue_credit_note(
            invoice_id=inv.invoice_id,
            issued_at=datetime(2024, 6, 2, tzinfo=timezone.utc),
            line_ratios={"l1": Decimal("0.4")},
        )


# ---------------------------------------------------------------------------
# 5. Refund double-crediting tax/discount & credit-note cap (6 tests)
# ---------------------------------------------------------------------------


def test_refund_tax_inclusive_does_not_double_credit_tax() -> None:
    eng = _make_engine()
    tax = TaxRule("GB", Decimal("0.20"), inclusive=True)
    inv = eng.create_invoice(
        customer_id="c_r1",
        currency=CurrencyCode.GBP,
        issued_at=datetime(2024, 3, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Ticket", 12000, Decimal("1"), tax_rule=tax)],
        tax_inclusive=True,
    )
    eng.pay_invoice(inv.invoice_id, inv.total_minor, datetime(2024, 3, 1, tzinfo=timezone.utc))
    ref = eng.refund_invoice(invoice_id=inv.invoice_id, issued_at=datetime(2024, 3, 2, tzinfo=timezone.utc))
    assert ref.net_minor == 10000
    assert ref.tax_minor == 2000
    assert ref.total_minor == 12000
    assert eng.ledger.account_balance(AccountCode.CASH, CurrencyCode.GBP) == 0
    assert eng.ledger.account_balance(AccountCode.TAX_PAYABLE, CurrencyCode.GBP) == 0
    assert eng.audit() == []


def test_refund_discounted_exclusive_does_not_refund_discount() -> None:
    eng = _make_engine()
    tax = TaxRule("US-NY", Decimal("0.10"))
    coupon = Coupon("HALF", CouponType.PERCENT, percent=Decimal("50"))
    inv = eng.create_invoice(
        customer_id="c_r2",
        currency=CurrencyCode.USD,
        issued_at=datetime(2024, 3, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Suite", 10000, Decimal("2"), tax_rule=tax)],
        coupon=coupon,
    )
    assert inv.net_minor if hasattr(inv, "net_minor") else inv.subtotal_minor == 20000
    assert inv.discount_minor == 10000
    assert inv.tax_minor == 1000
    assert inv.total_minor == 11000
    eng.pay_invoice(inv.invoice_id, inv.total_minor, datetime(2024, 3, 1, tzinfo=timezone.utc))
    ref = eng.refund_invoice(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 3, 5, tzinfo=timezone.utc),
        line_quantities={"l1": Decimal("1")},
    )
    assert ref.net_minor == 5000
    assert ref.tax_minor == 500
    assert ref.total_minor == 5500
    assert eng.audit() == []


def test_refund_discounted_tax_inclusive_line_partial() -> None:
    eng = _make_engine()
    tax = TaxRule("EU", Decimal("0.10"), inclusive=True)
    coupon = Coupon("OFF10", CouponType.FIXED_AMOUNT, amount_minor=1000, currency=CurrencyCode.EUR)
    inv = eng.create_invoice(
        customer_id="c_r3",
        currency=CurrencyCode.EUR,
        issued_at=datetime(2024, 3, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Bundle", 11000, Decimal("2"), tax_rule=tax)],
        coupon=coupon,
        tax_inclusive=True,
    )
    assert inv.total_minor == 21000
    eng.pay_invoice(inv.invoice_id, inv.total_minor, datetime(2024, 3, 1, tzinfo=timezone.utc))
    ref = eng.refund_invoice(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 3, 3, tzinfo=timezone.utc),
        line_quantities={"l1": Decimal("1")},
    )
    assert ref.total_minor == 10500
    assert ref.net_minor + ref.tax_minor == 10500
    assert eng.audit() == []


def test_refund_capped_after_partial_credit_note() -> None:
    eng = _make_engine()
    inv = eng.create_invoice(
        customer_id="c_r4",
        currency=CurrencyCode.USD,
        issued_at=datetime(2024, 3, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Seat", 10000, Decimal("1"))],
    )
    eng.issue_credit_note(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 3, 2, tzinfo=timezone.utc),
        line_ratios={"l1": Decimal("0.4")},
    )
    eng.pay_invoice(inv.invoice_id, 6000, datetime(2024, 3, 3, tzinfo=timezone.utc))
    assert eng.refunds.refundable_remaining(inv.invoice_id) == 6000
    with pytest.raises(InvalidStateError):
        eng.refund_invoice(
            invoice_id=inv.invoice_id,
            issued_at=datetime(2024, 3, 4, tzinfo=timezone.utc),
        )
    ref = eng.refund_invoice(
        invoice_id=inv.invoice_id,
        issued_at=datetime(2024, 3, 4, tzinfo=timezone.utc),
        line_quantities={"l1": Decimal("0.6")},
    )
    assert ref.total_minor == 6000
    assert eng.refunds.refundable_remaining(inv.invoice_id) == 0
    assert eng.audit() == []


def test_refund_double_full_rejected() -> None:
    eng = _make_engine()
    inv = eng.create_invoice(
        customer_id="c_r5",
        currency=CurrencyCode.USD,
        issued_at=datetime(2024, 3, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Item", 5000, Decimal("1"))],
    )
    eng.pay_invoice(inv.invoice_id, 5000, datetime(2024, 3, 1, tzinfo=timezone.utc))
    eng.refund_invoice(invoice_id=inv.invoice_id, issued_at=datetime(2024, 3, 2, tzinfo=timezone.utc))
    with pytest.raises(InvalidStateError):
        eng.refund_invoice(invoice_id=inv.invoice_id, issued_at=datetime(2024, 3, 3, tzinfo=timezone.utc))


def test_refund_multiple_partials_reconcile_tax_and_cash() -> None:
    eng = _make_engine()
    tax = TaxRule("CA", Decimal("0.08"))
    coupon = Coupon("PROMO", CouponType.PERCENT, percent=Decimal("25"))
    inv = eng.create_invoice(
        customer_id="c_r6",
        currency=CurrencyCode.USD,
        issued_at=datetime(2024, 4, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Seats", 4000, Decimal("4"), tax_rule=tax)],
        coupon=coupon,
    )
    eng.pay_invoice(inv.invoice_id, inv.total_minor, datetime(2024, 4, 1, tzinfo=timezone.utc))
    r1 = eng.refund_invoice(invoice_id=inv.invoice_id, issued_at=datetime(2024, 4, 2, tzinfo=timezone.utc), line_quantities={"l1": Decimal("1")})
    r2 = eng.refund_invoice(invoice_id=inv.invoice_id, issued_at=datetime(2024, 4, 3, tzinfo=timezone.utc), line_quantities={"l1": Decimal("3")})
    assert r1.total_minor + r2.total_minor == inv.total_minor
    assert eng.ledger.account_balance(AccountCode.CASH, CurrencyCode.USD) == 0
    assert eng.ledger.account_balance(AccountCode.TAX_PAYABLE, CurrencyCode.USD) == 0
    assert eng.audit() == []


# ---------------------------------------------------------------------------
# 6. Tax-inclusive vs tax-exclusive coupon ordering (5 tests)
# ---------------------------------------------------------------------------


def test_tax_exclusive_percent_coupon_taxes_post_discount_base() -> None:
    tax = TaxRule("US", Decimal("0.10"), inclusive=False)
    disc, net, tax_m, total = apply_coupon_and_tax_to_line(
        gross_minor=10000,
        discount_minor=2000,
        tax_rule=tax,
        tax_inclusive=False,
    )
    assert (disc, net, tax_m, total) == (2000, 8000, 800, 8800)


def test_tax_exclusive_fixed_coupon_full_discount_zero_tax() -> None:
    tax = TaxRule("US", Decimal("0.15"), inclusive=False)
    disc, net, tax_m, total = apply_coupon_and_tax_to_line(
        gross_minor=5000,
        discount_minor=7000,
        tax_rule=tax,
        tax_inclusive=False,
    )
    assert (disc, net, tax_m, total) == (5000, 0, 0, 0)


def test_tax_inclusive_fixed_coupon_exact_gross_minus_coupon() -> None:
    tax = TaxRule("EU", Decimal("0.10"), inclusive=True)
    disc, net, tax_m, total = apply_coupon_and_tax_to_line(
        gross_minor=11000,
        discount_minor=1000,
        tax_rule=tax,
        tax_inclusive=True,
    )
    assert disc == 1000
    assert total == 10000
    assert net == 9091
    assert tax_m == 909


def test_tax_inclusive_percent_coupon_invoice() -> None:
    eng = _make_engine()
    tax = TaxRule("GB", Decimal("0.20"), inclusive=True)
    coupon = Coupon("SAVE25", CouponType.PERCENT, percent=Decimal("25"))
    inv = eng.create_invoice(
        customer_id="c_ci1",
        currency=CurrencyCode.GBP,
        issued_at=datetime(2024, 5, 1, tzinfo=timezone.utc),
        drafts=[LineDraft("l1", "Pro", 12000, Decimal("1"), tax_rule=tax)],
        coupon=coupon,
        tax_inclusive=True,
    )
    assert inv.discount_minor == 3000
    assert inv.total_minor == 9000
    assert inv.lines[0].net_minor == 7500
    assert inv.lines[0].tax_minor == 1500
    assert eng.audit() == []


def test_coupon_exceeding_tax_inclusive_gross_zeroes_total() -> None:
    tax = TaxRule("DE", Decimal("0.19"), inclusive=True)
    disc, net, tax_m, total = apply_coupon_and_tax_to_line(
        gross_minor=5000,
        discount_minor=9999,
        tax_rule=tax,
        tax_inclusive=True,
    )
    assert (disc, net, tax_m, total) == (5000, 0, 0, 0)


# ---------------------------------------------------------------------------
# 7. Randomized ledger fuzzing & end-to-end invariants (4 tests)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("seed", [101, 202, 303, 404])
def test_randomized_multicurrency_billing_fuzz(seed: int) -> None:
    rng = random.Random(seed)
    eng = _make_engine()
    currencies = [CurrencyCode.USD, CurrencyCode.EUR, CurrencyCode.GBP, CurrencyCode.JPY, CurrencyCode.BHD]
    tax_rates = [Decimal("0"), Decimal("0.075"), Decimal("0.0825"), Decimal("0.10"), Decimal("0.19"), Decimal("0.20")]
    issue_dates = [
        datetime(2024, 2, 10, tzinfo=timezone.utc),
        datetime(2024, 5, 15, tzinfo=timezone.utc),
        datetime(2024, 6, 20, tzinfo=timezone.utc),
        datetime(2024, 9, 5, tzinfo=timezone.utc),
    ]

    for i in range(25):
        cur = rng.choice(currencies)
        inclusive = rng.choice([False, True])
        issued_at = rng.choice(issue_dates[:3])
        n_lines = rng.randint(1, 5)
        drafts = []
        for j in range(n_lines):
            rate = rng.choice(tax_rates)
            rule = TaxRule(f"J{j}", rate, inclusive=inclusive) if rate > 0 else None
            price = rng.randint(50, 5000)
            qty = Decimal(str(rng.choice([1, 2, 3, "1.5", "2.5"])))
            drafts.append(LineDraft(f"l_{j}", f"Item {j}", price, qty, tax_rule=rule))

        coupon = None
        if rng.random() < 0.6:
            if rng.random() < 0.5:
                coupon = Coupon(f"PCT{seed}_{i}", CouponType.PERCENT, percent=Decimal(str(rng.choice([5, 10, 15, 25, 50]))))
            else:
                coupon = Coupon(
                    f"FIX{seed}_{i}",
                    CouponType.FIXED_AMOUNT,
                    amount_minor=rng.randint(10, 2000),
                    currency=cur,
                )

        inv = eng.create_invoice(
            customer_id=f"cust_{i % 6}",
            currency=cur,
            issued_at=issued_at,
            drafts=drafts,
            coupon=coupon,
            tax_inclusive=inclusive,
        )

        # Invariant: line rollups match invoice header
        assert inv.tax_minor == sum(ln.tax_minor for ln in inv.lines)
        assert inv.discount_minor == sum(ln.discount_minor for ln in inv.lines)
        assert inv.total_minor == sum(ln.total_minor for ln in inv.lines)
        assert inv.subtotal_minor - inv.discount_minor + inv.tax_minor == inv.total_minor

        if inv.total_minor == 0:
            continue

        action = rng.choice(["pay_full", "credit_full", "pay_and_refund", "partial_credit_then_pay"])
        later = issued_at + timedelta(days=rng.randint(15, 120))
        if action == "pay_full":
            eng.pay_invoice(inv.invoice_id, inv.total_minor, later)
        elif action == "credit_full":
            cn = eng.issue_credit_note(invoice_id=inv.invoice_id, issued_at=later)
            expected_rate = eng.fx.get_rate(cur, CurrencyCode.USD, later)
            assert cn.fx_rate == expected_rate
            assert inv.outstanding_minor == 0
        elif action == "pay_and_refund":
            eng.pay_invoice(inv.invoice_id, inv.total_minor, later)
            ref = eng.refund_invoice(invoice_id=inv.invoice_id, issued_at=later + timedelta(days=1))
            assert ref.total_minor == inv.total_minor
        else:
            cn = eng.issue_credit_note(
                invoice_id=inv.invoice_id,
                issued_at=later,
                line_ratios={ln.line_id: Decimal("0.5") for ln in inv.lines},
            )
            expected_rate = eng.fx.get_rate(cur, CurrencyCode.USD, later)
            assert cn.fx_rate == expected_rate
            if inv.outstanding_minor > 0:
                eng.pay_invoice(inv.invoice_id, inv.outstanding_minor, later + timedelta(days=2))
            assert eng.refunds.refundable_remaining(inv.invoice_id) == inv.total_minor - cn.total_minor

    # Global ledger balance and full audit must be completely clean
    for drift in eng.ledger.check_global_balance().values():
        assert drift == 0
    assert eng.audit() == []
