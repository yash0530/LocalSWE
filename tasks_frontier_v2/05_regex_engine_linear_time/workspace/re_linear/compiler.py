"""Compiler module producing a compiled Program for the regex VM."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Program:
    ast: object
    num_groups: int


def compile_ast(ast: object, num_groups: int) -> Program:
    """Compile an AST into a Program."""
    return Program(ast=ast, num_groups=num_groups)
