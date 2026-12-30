"""Exception hierarchy for secproxy security policy and parser failures."""
from __future__ import annotations


class SecurityPolicyError(Exception):
    """Base error raised when a request violates parsing or security policy."""

    def __init__(self, message: str, status_code: int = 400, code: str = "POLICY_VIOLATION") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class BadRequestError(SecurityPolicyError):
    def __init__(self, message: str, code: str = "BAD_REQUEST") -> None:
        super().__init__(message, status_code=400, code=code)


class UnauthorizedError(SecurityPolicyError):
    def __init__(self, message: str, code: str = "UNAUTHORIZED") -> None:
        super().__init__(message, status_code=401, code=code)


class ForbiddenError(SecurityPolicyError):
    def __init__(self, message: str, code: str = "FORBIDDEN") -> None:
        super().__init__(message, status_code=403, code=code)


class PayloadTooLargeError(SecurityPolicyError):
    def __init__(self, message: str, code: str = "PAYLOAD_TOO_LARGE") -> None:
        super().__init__(message, status_code=413, code=code)


class WafBlockedError(SecurityPolicyError):
    def __init__(self, message: str, rule: str = "WAF_RULE") -> None:
        super().__init__(message, status_code=403, code=rule)
