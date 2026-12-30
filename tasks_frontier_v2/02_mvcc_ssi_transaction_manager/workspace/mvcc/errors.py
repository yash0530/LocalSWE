from __future__ import annotations


class TransactionError(Exception):
    """Base error for MVCC transaction operations."""


class TransactionClosedError(TransactionError):
    """Raised when operating on a transaction that is no longer active."""


class SerializationError(TransactionError):
    """Raised when a transaction must abort due to a concurrency/serializability conflict."""
