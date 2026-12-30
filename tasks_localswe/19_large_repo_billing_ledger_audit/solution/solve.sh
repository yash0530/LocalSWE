#!/usr/bin/env bash
set -euo pipefail

python3 - <<'PY'
from pathlib import Path

root = Path(".")

# 1. Fix billing/invoicing.py: header rollups must equal sum of rounded lines
inv_path = root / "billing/invoicing.py"
inv_src = inv_path.read_text()
old_inv = """        subtotal_minor = round_minor(sum((ln.net_minor + ln.discount_minor for ln in lines), 0))
        discount_minor = round_minor(exact_discount_sum)
        tax_minor = round_minor(exact_tax_sum)
        total_minor = round_minor(exact_net_sum + exact_tax_sum)"""
new_inv = """        subtotal_minor = sum(ln.net_minor + ln.discount_minor for ln in lines)
        discount_minor = sum(ln.discount_minor for ln in lines)
        tax_minor = sum(ln.tax_minor for ln in lines)
        total_minor = sum(ln.total_minor for ln in lines)"""
assert old_inv in inv_src, "invoicing.py patch anchor not found"
inv_path.write_text(inv_src.replace(old_inv, new_inv, 1))

# 2. Fix billing/proration.py: exact elapsed real UTC seconds over total real UTC seconds
pro_path = root / "billing/proration.py"
pro_src = pro_path.read_text()
old_pro = """from .calendar import to_utc, to_zone
from .currencies import round_minor
from .models import Plan, ProrationResult

_STANDARD_YEAR_DAYS = Decimal("365")


def _period_fraction(
    period_start: datetime,
    period_end: datetime,
    change_at: datetime,
    tz_name: str,
    interval: str = "month",
) -> tuple[Decimal, Decimal]:
    \"\"\"Compute ``(elapsed_fraction, remaining_fraction)`` for a plan change.\"\"\"
    start_local = to_zone(period_start, tz_name)
    end_local = to_zone(period_end, tz_name)
    change_local = to_zone(change_at, tz_name)

    change_utc = to_utc(change_at)
    start_utc = to_utc(period_start)
    end_utc = to_utc(period_end)
    if change_utc <= start_utc:
        return Decimal("0"), Decimal("1")
    if change_utc >= end_utc:
        return Decimal("1"), Decimal("0")

    elapsed_days = Decimal((change_local.date() - start_local.date()).days)
    if interval == "year":
        total_days = _STANDARD_YEAR_DAYS
    else:
        total_days = Decimal((end_local.date() - start_local.date()).days)

    if total_days <= 0:
        return Decimal("1"), Decimal("0")

    elapsed_fraction = min(Decimal("1"), max(Decimal("0"), elapsed_days / total_days))
    remaining_fraction = Decimal("1") - elapsed_fraction
    return elapsed_fraction, remaining_fraction"""
new_pro = """from .calendar import elapsed_utc_seconds, to_utc
from .currencies import round_minor
from .models import Plan, ProrationResult


def _period_fraction(
    period_start: datetime,
    period_end: datetime,
    change_at: datetime,
    tz_name: str,
    interval: str = "month",
) -> tuple[Decimal, Decimal]:
    \"\"\"Compute ``(elapsed_fraction, remaining_fraction)`` using real UTC seconds.\"\"\"
    change_utc = to_utc(change_at, tz_name)
    start_utc = to_utc(period_start, tz_name)
    end_utc = to_utc(period_end, tz_name)
    if change_utc <= start_utc:
        return Decimal("0"), Decimal("1")
    if change_utc >= end_utc:
        return Decimal("1"), Decimal("0")

    total_seconds = Decimal(elapsed_utc_seconds(start_utc, end_utc))
    if total_seconds <= 0:
        return Decimal("1"), Decimal("0")
    elapsed_seconds = Decimal(elapsed_utc_seconds(start_utc, change_utc))

    elapsed_fraction = min(Decimal("1"), max(Decimal("0"), elapsed_seconds / total_seconds))
    remaining_fraction = Decimal("1") - elapsed_fraction
    return elapsed_fraction, remaining_fraction"""
assert old_pro in pro_src, "proration.py patch anchor not found"
pro_path.write_text(pro_src.replace(old_pro, new_pro, 1))

# 3. Fix billing/coupons.py: tax-inclusive vs tax-exclusive coupon ordering
cpn_path = root / "billing/coupons.py"
cpn_src = cpn_path.read_text()
old_cpn = """    if tax_inclusive:
        pre_net, _ = extract_inclusive_tax(gross_minor, tax_rule)
        discounted_net = max(0, pre_net - applied_discount)
        tax_minor = compute_exclusive_tax(discounted_net, tax_rule)
        total_minor = discounted_net + tax_minor
        return applied_discount, discounted_net, tax_minor, total_minor
    else:
        tax_minor = compute_exclusive_tax(gross_minor, tax_rule)
        net_minor = gross_minor - applied_discount
        total_minor = max(0, gross_minor + tax_minor - applied_discount)
        return applied_discount, net_minor, tax_minor, total_minor"""
new_cpn = """    if tax_inclusive:
        discounted_total = max(0, gross_minor - applied_discount)
        net_minor, tax_minor = extract_inclusive_tax(discounted_total, tax_rule)
        return applied_discount, net_minor, tax_minor, discounted_total
    else:
        net_minor = gross_minor - applied_discount
        tax_minor = compute_exclusive_tax(net_minor, tax_rule)
        total_minor = net_minor + tax_minor
        return applied_discount, net_minor, tax_minor, total_minor"""
assert old_cpn in cpn_src, "coupons.py patch anchor not found"
cpn_path.write_text(cpn_src.replace(old_cpn, new_cpn, 1))

# 4. Fix billing/credit_notes.py: use credit-note issued_at FX rate
cn_path = root / "billing/credit_notes.py"
cn_src = cn_path.read_text()
old_cn = """        cn_fx_rate = self._fx.get_rate(
            invoice.currency, invoice.reporting_currency, invoice.issued_at
        )"""
new_cn = """        cn_fx_rate = self._fx.get_rate(
            invoice.currency, invoice.reporting_currency, issued_at
        )"""
assert old_cn in cn_src, "credit_notes.py patch anchor not found"
cn_path.write_text(cn_src.replace(old_cn, new_cn, 1))

# 5. Fix billing/refunds.py: never double-credit discount/tax; subtract credits from cap
ref_path = root / "billing/refunds.py"
ref_src = ref_path.read_text()
old_ref_cap = """    def refundable_remaining(self, invoice_id: str) -> int:
        invoice = self._invoices.get(invoice_id)
        return max(0, invoice.total_minor - invoice.amount_refunded_minor)"""
new_ref_cap = """    def refundable_remaining(self, invoice_id: str) -> int:
        invoice = self._invoices.get(invoice_id)
        return max(
            0,
            invoice.total_minor
            - invoice.amount_refunded_minor
            - invoice.amount_credited_minor,
        )"""
assert old_ref_cap in ref_src, "refunds.py cap patch anchor not found"
ref_src = ref_src.replace(old_ref_cap, new_ref_cap, 1)

old_ref_calc = """            if inv_line.tax_inclusive:
                net_minor = round_minor(Decimal(inv_line.gross_minor) * ratio)
                tax_minor = round_minor(Decimal(inv_line.tax_minor) * ratio)
            elif inv_line.discount_minor > 0:
                net_minor = round_minor(Decimal(inv_line.gross_minor) * ratio)
                tax_minor = round_minor(Decimal(inv_line.tax_minor) * ratio)
            else:
                net_minor = round_minor(Decimal(inv_line.net_minor) * ratio)
                tax_minor = round_minor(Decimal(inv_line.tax_minor) * ratio)"""
new_ref_calc = """            net_minor = round_minor(Decimal(inv_line.net_minor) * ratio)
            tax_minor = round_minor(Decimal(inv_line.tax_minor) * ratio)"""
assert old_ref_calc in ref_src, "refunds.py calc patch anchor not found"
ref_path.write_text(ref_src.replace(old_ref_calc, new_ref_calc, 1))

# 6. Fix billing/webhooks.py: checkpoint each action for partial-replay idempotency
wh_path = root / "billing/webhooks.py"
wh_src = wh_path.read_text()
old_wh = """        results: dict[str, Any] = {}
        try:
            for action in event.actions:
                handler = self._handlers.get(action.action_type)
                if handler is None:
                    raise BillingError(f"no handler registered for action {action.action_type!r}")
                outcome = handler(event, action)
                results[action.action_id] = outcome
                self.processed_action_log.append((event.event_id, action.action_id))
        except Exception:
            self._store.mark_failed(event.event_id)
            raise"""
new_wh = """        results: dict[str, Any] = {}
        try:
            for action in event.actions:
                if self._store.is_step_completed(event.event_id, action.action_id):
                    results[action.action_id] = self._store.get_step_result(
                        event.event_id, action.action_id
                    )
                    continue
                handler = self._handlers.get(action.action_type)
                if handler is None:
                    raise BillingError(f"no handler registered for action {action.action_type!r}")
                outcome = handler(event, action)
                self._store.mark_step_completed(event.event_id, action.action_id, outcome)
                results[action.action_id] = outcome
                self.processed_action_log.append((event.event_id, action.action_id))
        except Exception:
            self._store.mark_failed(event.event_id)
            raise"""
assert old_wh in wh_src, "webhooks.py patch anchor not found"
wh_path.write_text(wh_src.replace(old_wh, new_wh, 1))

print("All 6 billing fixes applied cleanly.")
PY
