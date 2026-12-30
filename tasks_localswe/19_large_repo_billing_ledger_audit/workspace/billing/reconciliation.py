"""Subledger-to-GL and multi-currency reconciliation checks."""

from __future__ import annotations

from collections import defaultdict

from .credit_notes import CreditNoteService
from .currencies import convert_minor_amount
from .fx import FXRateStore
from .invoicing import InvoiceService
from .ledger import Ledger
from .models import AccountCode, AuditFinding, CurrencyCode
from .refunds import RefundService


class ReconciliationService:
    """Audits invariants across invoices, credit notes, refunds, and the GL."""

    def __init__(
        self,
        ledger: Ledger,
        fx_store: FXRateStore,
        invoices: InvoiceService,
        credit_notes: CreditNoteService,
        refunds: RefundService,
    ) -> None:
        self._ledger = ledger
        self._fx = fx_store
        self._invoices = invoices
        self._credit_notes = credit_notes
        self._refunds = refunds

    def run_audit(self) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        findings.extend(self._check_global_ledger_balance())
        findings.extend(self._check_invoice_line_rollups())
        findings.extend(self._check_ar_subledger())
        findings.extend(self._check_credit_note_fx())
        findings.extend(self._check_refund_caps())
        return findings

    def _check_global_ledger_balance(self) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        for cur, drift in self._ledger.check_global_balance().items():
            if drift != 0:
                findings.append(
                    AuditFinding(
                        code="GL_UNBALANCED",
                        severity="error",
                        entity_id=cur.value,
                        message=f"Global ledger unbalanced in {cur.value}: drift={drift}",
                        drift_minor=drift,
                    )
                )
        return findings

    def _check_invoice_line_rollups(self) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        for inv in self._invoices.all_invoices():
            line_tax = sum(ln.tax_minor for ln in inv.lines)
            line_disc = sum(ln.discount_minor for ln in inv.lines)
            line_total = sum(ln.total_minor for ln in inv.lines)
            if inv.tax_minor != line_tax:
                findings.append(
                    AuditFinding(
                        code="INVOICE_TAX_ROLLUP_DRIFT",
                        severity="error",
                        entity_id=inv.invoice_id,
                        message=f"header tax {inv.tax_minor} != sum(lines) {line_tax}",
                        drift_minor=inv.tax_minor - line_tax,
                    )
                )
            if inv.discount_minor != line_disc:
                findings.append(
                    AuditFinding(
                        code="INVOICE_DISCOUNT_ROLLUP_DRIFT",
                        severity="error",
                        entity_id=inv.invoice_id,
                        message=f"header discount {inv.discount_minor} != sum(lines) {line_disc}",
                        drift_minor=inv.discount_minor - line_disc,
                    )
                )
            if inv.total_minor != line_total:
                findings.append(
                    AuditFinding(
                        code="INVOICE_TOTAL_ROLLUP_DRIFT",
                        severity="error",
                        entity_id=inv.invoice_id,
                        message=f"header total {inv.total_minor} != sum(lines) {line_total}",
                        drift_minor=inv.total_minor - line_total,
                    )
                )
        return findings

    def _check_ar_subledger(self) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        expected_ar: dict[CurrencyCode, int] = defaultdict(int)
        for inv in self._invoices.all_invoices():
            expected_ar[inv.currency] += inv.outstanding_minor
        for cur, exp in expected_ar.items():
            gl_ar = self._ledger.account_balance(AccountCode.ACCOUNTS_RECEIVABLE, cur)
            if gl_ar != exp:
                findings.append(
                    AuditFinding(
                        code="AR_SUBLEDGER_MISMATCH",
                        severity="error",
                        entity_id=cur.value,
                        message=f"GL AR {gl_ar} != subledger outstanding {exp}",
                        drift_minor=gl_ar - exp,
                    )
                )
        return findings

    def _check_credit_note_fx(self) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        for inv in self._invoices.all_invoices():
            for cn in self._credit_notes.for_invoice(inv.invoice_id):
                expected_rate = self._fx.get_rate(
                    cn.currency, cn.reporting_currency, cn.issued_at
                )
                if cn.fx_rate != expected_rate:
                    findings.append(
                        AuditFinding(
                            code="CREDIT_NOTE_FX_MISMATCH",
                            severity="error",
                            entity_id=cn.credit_note_id,
                            message=(
                                f"credit note FX rate {cn.fx_rate} != "
                                f"rate at issued_at {expected_rate}"
                            ),
                        )
                    )
                exp_net = convert_minor_amount(
                    cn.net_minor, cn.currency, cn.reporting_currency, expected_rate
                )
                if cn.reporting_net_minor != exp_net:
                    findings.append(
                        AuditFinding(
                            code="CREDIT_NOTE_REPORTING_DRIFT",
                            severity="error",
                            entity_id=cn.credit_note_id,
                            message=f"reporting net {cn.reporting_net_minor} != {exp_net}",
                            drift_minor=cn.reporting_net_minor - exp_net,
                        )
                    )
        return findings

    def _check_refund_caps(self) -> list[AuditFinding]:
        findings: list[AuditFinding] = []
        for inv in self._invoices.all_invoices():
            refunded = sum(r.total_minor for r in self._refunds.for_invoice(inv.invoice_id))
            max_refundable = max(0, inv.amount_paid_minor)
            if refunded > max_refundable:
                findings.append(
                    AuditFinding(
                        code="OVER_REFUND",
                        severity="error",
                        entity_id=inv.invoice_id,
                        message=f"refunded {refunded} exceeds paid amount {max_refundable}",
                        drift_minor=refunded - max_refundable,
                    )
                )
        return findings
