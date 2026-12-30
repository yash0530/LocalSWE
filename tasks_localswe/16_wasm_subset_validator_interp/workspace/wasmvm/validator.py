"""Starter WebAssembly validator (minimal checks only)."""

from __future__ import annotations

from .types import Module, ValidationError


def validate_module(module: Module) -> None:
    if len(module.funcs) != len(module.codes):
        raise ValidationError("Function and code section counts must match")
    for tidx in module.funcs:
        if tidx >= len(module.types):
            raise ValidationError(f"Invalid type index {tidx}")
    seen_exports: set[str] = set()
    for exp in module.exports:
        if exp.name in seen_exports:
            raise ValidationError(f"Duplicate export name: {exp.name}")
        seen_exports.add(exp.name)
