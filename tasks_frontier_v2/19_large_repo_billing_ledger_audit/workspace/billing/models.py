"""Domain models, enumerations, and exceptions for the billing engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal


class BillingError(Exception):
    """Base error for billing domain failures."""


class UnbalancedEntryError(BillingError):
    """Raised when a double-entry journal posting does not balance."""


class FXRateNotFoundError(BillingError):
    """Raised when no valid FX quote covers the requested instant."""


class IdempotencyConflictError(BillingError):
    """Raised when an idempotency key is reused with a different payload."""


class TransientGatewayError(BillingError):
    """Raised when a downstream payment/external webhook action temporarily fails."""


class InvalidStateError(BillingError):
    """Raised on illegal lifecycle transitions or over-refunds."""


class CurrencyCode(str, Enum):
    USD = "USD"
    EUR = "EUR"
    GBP = "GBP"
    JPY = "JPY"
    KRW = "KRW"
    BHD = "BHD"
    KWD = "KWD"
    CHF = "CHF"
    CAD = "CAD"


class AccountCode(str, Enum):
    CASH = "1000:cash"
    ACCOUNTS_RECEIVABLE = "1100:accounts_receivable"
    TAX_PAYABLE = "2100:tax_payable"
    REVENUE = "4000:revenue"
    DISCOUNTS = "4100:discounts"
    REFUNDS_CONTRA = "4200:refunds_contra"
    FX_GAIN_LOSS = "5100:fx_gain_loss"


class CouponType(str, Enum):
    PERCENT = "percent"
    FIXED_AMOUNT = "fixed_amount"


class InvoiceStatus(str, Enum):
    DRAFT = "draft"
    OPEN = "open"
    PAID = "paid"
    VOID = "void"


class SubscriptionStatus(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    CANCELED = "canceled"


@dataclass(frozen=True)
class Money:
    amount_minor: int
    currency: CurrencyCode

    def __post_init__(self) -> None:
        if not isinstance(self.amount_minor, int):
            raise TypeError(f"amount_minor must be int, got {type(self.amount_minor).__name__}")

    def __add__(self, other: Money) -> Money:
        if self.currency != other.currency:
            raise BillingError(f"currency mismatch: {self.currency} vs {other.currency}")
        return Money(self.amount_minor + other.amount_minor, self.currency)

    def __sub__(self, other: Money) -> Money:
        if self.currency != other.currency:
            raise BillingError(f"currency mismatch: {self.currency} vs {other.currency}")
        return Money(self.amount_minor - other.amount_minor, self.currency)

    def negate(self) -> Money:
        return Money(-self.amount_minor, self.currency)


@dataclass(frozen=True)
class FXQuote:
    base: CurrencyCode
    quote: CurrencyCode
    rate: Decimal
    effective_at: datetime


@dataclass(frozen=True)
class TaxRule:
    jurisdiction: str
    rate: Decimal
    inclusive: bool = False
    reverse_charge: bool = False
    label: str = "VAT"


@dataclass(frozen=True)
class Coupon:
    code: str
    coupon_type: CouponType
    percent: Decimal = Decimal("0")
    amount_minor: int = 0
    currency: CurrencyCode | None = None
    active: bool = True
    max_redemptions: int | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True)
class LineDraft:
    line_id: str
    description: str
    unit_price_minor: int
    quantity: Decimal = Decimal("1")
    tax_rule: TaxRule | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class InvoiceLine:
    line_id: str
    description: str
    unit_price_minor: int
    quantity: Decimal
    gross_minor: int
    discount_minor: int
    net_minor: int
    tax_minor: int
    total_minor: int
    tax_rate: Decimal = Decimal("0")
    tax_inclusive: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Invoice:
    invoice_id: str
    customer_id: str
    currency: CurrencyCode
    reporting_currency: CurrencyCode
    issued_at: datetime
    fx_rate: Decimal
    lines: list[InvoiceLine]
    subtotal_minor: int
    discount_minor: int
    tax_minor: int
    total_minor: int
    tax_inclusive: bool = False
    coupon_code: str | None = None
    status: InvoiceStatus = InvoiceStatus.OPEN
    amount_paid_minor: int = 0
    amount_credited_minor: int = 0
    amount_refunded_minor: int = 0
    subscription_id: str | None = None
    journal_entry_id: str | None = None
    reporting_total_minor: int = 0
    reporting_ar_minor: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def outstanding_minor(self) -> int:
        return max(0, self.total_minor - self.amount_paid_minor - self.amount_credited_minor)


@dataclass(frozen=True)
class CreditNoteLine:
    line_id: str
    invoice_line_id: str
    net_minor: int
    tax_minor: int
    total_minor: int


@dataclass
class CreditNote:
    credit_note_id: str
    invoice_id: str
    customer_id: str
    currency: CurrencyCode
    reporting_currency: CurrencyCode
    issued_at: datetime
    fx_rate: Decimal
    lines: list[CreditNoteLine]
    net_minor: int
    tax_minor: int
    total_minor: int
    reporting_ar_reversal_minor: int
    reporting_net_minor: int
    reporting_tax_minor: int
    reporting_fx_variance_minor: int
    reason: str = ""
    journal_entry_id: str | None = None


@dataclass(frozen=True)
class RefundLine:
    invoice_line_id: str
    quantity: Decimal
    net_minor: int
    tax_minor: int
    total_minor: int


@dataclass
class Refund:
    refund_id: str
    invoice_id: str
    customer_id: str
    currency: CurrencyCode
    issued_at: datetime
    lines: list[RefundLine]
    net_minor: int
    tax_minor: int
    total_minor: int
    reason: str = ""
    journal_entry_id: str | None = None


@dataclass(frozen=True)
class JournalLine:
    account: AccountCode
    currency: CurrencyCode
    debit_minor: int = 0
    credit_minor: int = 0
    customer_id: str | None = None
    memo: str = ""

    def __post_init__(self) -> None:
        if self.debit_minor < 0 or self.credit_minor < 0:
            raise ValueError("journal line amounts must be non-negative")
        if self.debit_minor > 0 and self.credit_minor > 0:
            raise ValueError("journal line cannot have both debit and credit")


@dataclass(frozen=True)
class JournalEntry:
    entry_id: str
    posted_at: datetime
    reference_type: str
    reference_id: str
    lines: tuple[JournalLine, ...]
    description: str = ""


@dataclass(frozen=True)
class Plan:
    plan_id: str
    name: str
    price_minor: int
    currency: CurrencyCode
    interval: Literal["month", "year"]
    interval_count: int = 1
    tax_inclusive: bool = False


@dataclass
class Subscription:
    subscription_id: str
    customer_id: str
    plan: Plan
    timezone: str
    current_period_start: datetime
    current_period_end: datetime
    status: SubscriptionStatus = SubscriptionStatus.ACTIVE
    anchor_day: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProrationResult:
    unused_credit_minor: int
    new_charge_minor: int
    net_due_minor: int
    elapsed_fraction: Decimal
    remaining_fraction: Decimal
    period_start: datetime
    period_end: datetime
    change_at: datetime


@dataclass(frozen=True)
class WebhookAction:
    action_id: str
    action_type: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class WebhookEvent:
    event_id: str
    event_type: str
    created_at: datetime
    actions: tuple[WebhookAction, ...]
    signature: str = ""


@dataclass(frozen=True)
class AuditFinding:
    code: str
    severity: Literal["warning", "error"]
    entity_id: str
    message: str
    drift_minor: int = 0
