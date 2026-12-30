from __future__ import annotations

from enum import IntEnum


class AlertDescription(IntEnum):
    CLOSE_NOTIFY = 0
    UNEXPECTED_MESSAGE = 10
    BAD_RECORD_MAC = 20
    RECORD_OVERFLOW = 22
    HANDSHAKE_FAILURE = 40
    BAD_CERTIFICATE = 42
    ILLEGAL_PARAMETER = 47
    DECODE_ERROR = 50
    DECRYPT_ERROR = 51
    PROTOCOL_VERSION = 70
    INTERNAL_ERROR = 80
    MISSING_EXTENSION = 109
    UNSUPPORTED_EXTENSION = 110


class TLSError(Exception):
    """Base error for TLS 1.3 protocol failures."""

    default_alert: AlertDescription = AlertDescription.INTERNAL_ERROR

    def __init__(self, message: str = "", alert: AlertDescription | None = None) -> None:
        self.alert = self.default_alert if alert is None else alert
        super().__init__(message or self.alert.name)


class UnexpectedMessageError(TLSError):
    default_alert = AlertDescription.UNEXPECTED_MESSAGE


class BadRecordMacError(TLSError):
    default_alert = AlertDescription.BAD_RECORD_MAC


class RecordOverflowError(TLSError):
    default_alert = AlertDescription.RECORD_OVERFLOW


class DecodeError(TLSError):
    default_alert = AlertDescription.DECODE_ERROR


class DecryptError(TLSError):
    default_alert = AlertDescription.DECRYPT_ERROR


class IllegalParameterError(TLSError):
    default_alert = AlertDescription.ILLEGAL_PARAMETER


class ProtocolVersionError(TLSError):
    default_alert = AlertDescription.PROTOCOL_VERSION


class DowngradeDetectedError(IllegalParameterError):
    """Raised when RFC 8446 §4.1.3 downgrade sentinel is detected."""


class ReplayDetectedError(IllegalParameterError):
    """Raised when a 0-RTT ticket replay or invalid ticket age is detected."""
