"""Credit note issuance with multi-currency FX valuation and ledger reversal."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from .currencies import convert_minor_amount, round_minor
from .fx import FXRateStore
from .invoicing import InvoiceService
from .ledger import Ledger
from .models import (
    AccountCode,
    CreditNote,
    CreditNoteLine,
    InvalidStateError,
    InvoiceStatus,
    JournalLine,
)


class CreditNoteService:
    """Issues full or partial credit notes against open or paid invoices."""

    def __init__(
        self,
        ledger: Ledger,
        fx_store: FXRateStore,
        invoices: InvoiceService,
    ) -> None:
        self._ledger = ledger
        self._fx = fx_store
        self._invoices = invoices
        self._credit_notes: dict[str, CreditNote] = {}
        self._seq = 0

    def next_id(self) -> str:
        self._seq += 1
        return f"cn_{self._seq:06d}"

    def get(self, credit_note_id: str) -> CreditNote:
        return self._credit_notes[credit_note_id]

    def for_invoice(self, invoice_id: str) -> list[CreditNote]:
        return [cn for cn in self._credit_notes.values() if cn.invoice_id == invoice_id]

    def issue_credit_note(
        self,
        *,
        invoice_id: str,
        issued_at: datetime,
        line_ratios: dict[str, Decimal] | None = None,
        reason: str = "",
        credit_note_id: str | None = None,
    ) -> CreditNote:
        """Issue a credit note against ``invoice_id``.

        If ``line_ratios`` is omitted, credits 100% of every invoice line.
        Per ``docs/SPEC.md``, reporting-currency revenue/tax reversals MUST be
        valued using the FX rate effective at ``credit_note.issued_at``. Any
        difference versus the invoice's carrying AR rate is recorded in
        ``FX_GAIN_LOSS``.
        """
        invoice = self._invoices.get(invoice_id)
        if invoice.status == InvoiceStatus.VOID:
            raise InvalidStateError(f"cannot credit void invoice {invoice_id}")

        ratios = line_ratios or {ln.line_id: Decimal("1") for ln in invoice.lines}
        cn_lines: list[CreditNoteLine] = []
        total_net = 0
        total_tax = 0
        total_gross = 0

        for idx, inv_line in enumerate(invoice.lines):
            ratio = ratios.get(inv_line.line_id, Decimal("0"))
            if ratio <= Decimal("0"):
                continue
            if ratio > Decimal("1"):
                raise InvalidStateError(f"credit ratio {ratio} exceeds 1 for line {inv_line.line_id}")
            net_minor = round_minor(Decimal(inv_line.net_minor) * ratio)
            tax_minor = round_minor(Decimal(inv_line.tax_minor) * ratio)
            line_total = net_minor + tax_minor
            cn_lines.append(
                CreditNoteLine(
                    line_id=f"cnl_{idx + 1}",
                    invoice_line_id=inv_line.line_id,
                    net_minor=net_minor,
                    tax_minor=tax_minor,
                    total_minor=line_total,
                )
            )
            total_net += net_minor
            total_tax += tax_minor
            total_gross += line_total

        if total_gross <= 0:
            raise InvalidStateError("credit note total must be positive")
        if invoice.amount_credited_minor + total_gross > invoice.total_minor:
            raise InvalidStateError(
                f"credit note exceeds remaining creditable amount on {invoice_id}"
            )

        # Resolve FX rate for credit note valuation in the reporting currency.
        cn_fx_rate = self._fx.get_rate(
            invoice.currency, invoice.reporting_currency, invoice.issued_at
        )

        # AR carrying reversal uses the original invoice FX rate so reporting AR zeroes out.
        rep_ar_rev = convert_minor_amount(
            total_gross, invoice.currency, invoice.reporting_currency, invoice.fx_rate
        )
        rep_net = convert_minor_amount(
            total_net, invoice.currency, invoice.reporting_currency, cn_fx_rate
        )
        rep_tax = convert_minor_amount(
            total_tax, invoice.currency, invoice.reporting_currency, cn_fx_rate
        )
        # Positive variance means reporting reversal > AR carrying value (FX loss).
        rep_fx_variance = (rep_net + rep_tax) - rep_ar_rev

        cn_id = credit_note_id or self.next_id()
        cn = CreditNote(
            credit_note_id=cn_id,
            invoice_id=invoice_id,
            customer_id=invoice.customer_id,
            currency=invoice.currency,
            reporting_currency=invoice.reporting_currency,
            issued_at=issued_at,
            fx_rate=cn_fx_rate,
            lines=cn_lines,
            net_minor=total_net,
            tax_minor=total_tax,
            total_minor=total_gross,
            reporting_ar_reversal_minor=rep_ar_rev,
            reporting_net_minor=rep_net,
            reporting_tax_minor=rep_tax,
            reporting_fx_variance_minor=rep_fx_variance,
            reason=reason,
        )
        self._credit_notes[cn_id] = cn
        invoice.amount_credited_minor += total_gross
        if invoice.outstanding_minor == 0:
            invoice.status = InvoiceStatus.PAID

        journal_lines = [
            JournalLine(
                account=AccountCode.REVENUE,
                currency=invoice.currency,
                debit_minor=total_net,
                customer_id=invoice.customer_id,
                memo=f"Credit note {cn_id} revenue reversal",
            ),
            JournalLine(
                account=AccountCode.TAX_PAYABLE,
                currency=invoice.currency,
                debit_minor=total_tax,
                customer_id=invoice.customer_id,
                memo=f"Credit note {cn_id} tax reversal",
            ),
            JournalLine(
                account=AccountCode.ACCOUNTS_RECEIVABLE,
                currency=invoice.currency,
                credit_minor=total_gross,
                customer_id=invoice.customer_id,
                memo=f"Credit note {cn_id} AR reduction",
            ),
        ]
        entry = self._ledger.post(
            posted_at=issued_at,
            reference_type="credit_note",
            reference_id=cn_id,
            lines=journal_lines,
            description=f"Issue credit note {cn_id} for {invoice_id}",
        )
        cn.journal_entry_id = entry.entry_id
        return cn
