"""Full and partial invoice refunds with tax, discount, and ledger reversal."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from .currencies import round_minor
from .invoicing import InvoiceService
from .ledger import Ledger
from .models import (
    AccountCode,
    InvalidStateError,
    JournalLine,
    Refund,
    RefundLine,
)


class RefundService:
    """Processes full and line-level partial refunds against paid invoices."""

    def __init__(self, ledger: Ledger, invoices: InvoiceService) -> None:
        self._ledger = ledger
        self._invoices = invoices
        self._refunds: dict[str, Refund] = {}
        self._seq = 0

    def next_id(self) -> str:
        self._seq += 1
        return f"ref_{self._seq:06d}"

    def get(self, refund_id: str) -> Refund:
        return self._refunds[refund_id]

    def for_invoice(self, invoice_id: str) -> list[Refund]:
        return [r for r in self._refunds.values() if r.invoice_id == invoice_id]

    def refundable_remaining(self, invoice_id: str) -> int:
        invoice = self._invoices.get(invoice_id)
        return max(0, invoice.total_minor - invoice.amount_refunded_minor)

    def create_refund(
        self,
        *,
        invoice_id: str,
        issued_at: datetime,
        line_quantities: dict[str, Decimal] | None = None,
        reason: str = "",
        refund_id: str | None = None,
    ) -> Refund:
        """Issue a refund for all or specified line quantities of an invoice."""
        invoice = self._invoices.get(invoice_id)
        qty_map = line_quantities or {ln.line_id: ln.quantity for ln in invoice.lines}

        refund_lines: list[RefundLine] = []
        total_net = 0
        total_tax = 0
        total_gross = 0

        for inv_line in invoice.lines:
            req_qty = qty_map.get(inv_line.line_id, Decimal("0"))
            if req_qty <= Decimal("0"):
                continue
            if req_qty > inv_line.quantity:
                raise InvalidStateError(
                    f"refund quantity {req_qty} exceeds invoiced quantity {inv_line.quantity} "
                    f"for line {inv_line.line_id}"
                )
            ratio = req_qty / inv_line.quantity

            if inv_line.tax_inclusive:
                net_minor = round_minor(Decimal(inv_line.gross_minor) * ratio)
                tax_minor = round_minor(Decimal(inv_line.tax_minor) * ratio)
            elif inv_line.discount_minor > 0:
                net_minor = round_minor(Decimal(inv_line.gross_minor) * ratio)
                tax_minor = round_minor(Decimal(inv_line.tax_minor) * ratio)
            else:
                net_minor = round_minor(Decimal(inv_line.net_minor) * ratio)
                tax_minor = round_minor(Decimal(inv_line.tax_minor) * ratio)

            line_total = net_minor + tax_minor
            refund_lines.append(
                RefundLine(
                    invoice_line_id=inv_line.line_id,
                    quantity=req_qty,
                    net_minor=net_minor,
                    tax_minor=tax_minor,
                    total_minor=line_total,
                )
            )
            total_net += net_minor
            total_tax += tax_minor
            total_gross += line_total

        if total_gross <= 0:
            raise InvalidStateError("refund amount must be positive")
        if total_gross > self.refundable_remaining(invoice_id):
            raise InvalidStateError(
                f"refund {total_gross} exceeds refundable balance "
                f"{self.refundable_remaining(invoice_id)} on {invoice_id}"
            )

        rid = refund_id or self.next_id()
        refund = Refund(
            refund_id=rid,
            invoice_id=invoice_id,
            customer_id=invoice.customer_id,
            currency=invoice.currency,
            issued_at=issued_at,
            lines=refund_lines,
            net_minor=total_net,
            tax_minor=total_tax,
            total_minor=total_gross,
            reason=reason,
        )
        self._refunds[rid] = refund
        invoice.amount_refunded_minor += total_gross

        journal_lines = [
            JournalLine(
                account=AccountCode.REFUNDS_CONTRA,
                currency=invoice.currency,
                debit_minor=total_net,
                customer_id=invoice.customer_id,
                memo=f"Refund {rid} revenue reversal",
            ),
            JournalLine(
                account=AccountCode.TAX_PAYABLE,
                currency=invoice.currency,
                debit_minor=total_tax,
                customer_id=invoice.customer_id,
                memo=f"Refund {rid} tax reversal",
            ),
            JournalLine(
                account=AccountCode.CASH,
                currency=invoice.currency,
                credit_minor=total_gross,
                customer_id=invoice.customer_id,
                memo=f"Refund {rid} cash payout",
            ),
        ]
        entry = self._ledger.post(
            posted_at=issued_at,
            reference_type="refund",
            reference_id=rid,
            lines=journal_lines,
            description=f"Issue refund {rid} for {invoice_id}",
        )
        refund.journal_entry_id = entry.entry_id
        return refund
