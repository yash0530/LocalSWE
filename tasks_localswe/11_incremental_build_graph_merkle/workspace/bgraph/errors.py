from __future__ import annotations


class BuildError(Exception):
    """Base error for build graph validation and execution failures."""


class CycleError(BuildError):
    """Raised when a build dependency cycle or symlink cycle is detected."""


class SecurityError(BuildError):
    """Raised when a path escapes the configured workspace root."""


class MissingInputError(BuildError):
    """Raised when a required input or referenced symlink target does not exist."""


class ActionFailedError(BuildError):
    """Raised when a target action fails or omits a declared output."""


class StoreCorruptionError(BuildError):
    """Raised when a content-addressed object fails integrity verification."""


class DepfileError(BuildError):
    """Raised when a discovered depfile cannot be parsed safely."""
