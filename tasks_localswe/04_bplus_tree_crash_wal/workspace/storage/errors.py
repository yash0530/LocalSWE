"""Exception hierarchy for the B+Tree + WAL storage engine."""


class StorageError(Exception):
    """Base error for all storage engine errors."""


class CrashInjectedError(StorageError):
    """Raised when a FaultInjector simulates a sudden power-loss crash."""


class CorruptionError(StorageError):
    """Raised when on-disk metadata or page structure is corrupted."""


class TxnError(StorageError):
    """Raised on invalid transaction lifecycle or usage."""


class BPlusTreeInvariantError(StorageError):
    """Raised when B+Tree structural or occupancy invariants are violated."""
