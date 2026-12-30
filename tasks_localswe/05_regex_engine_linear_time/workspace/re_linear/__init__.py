"""Linear-time regex engine with Perl leftmost-first capture semantics."""

from __future__ import annotations

from typing import Iterator

from .parser import RegexError, parse
from .compiler import compile_ast
from .vm import Match, Pattern

__all__ = [
    "RegexError",
    "Pattern",
    "Match",
    "compile",
    "search",
    "match",
    "fullmatch",
    "finditer",
]


def compile(pattern: str) -> Pattern:
    """Compile a regex pattern string into a Pattern object."""
    ast, num_groups = parse(pattern)
    program = compile_ast(ast, num_groups)
    return Pattern(pattern, num_groups, program)


def search(pattern: str, text: str) -> Match | None:
    return compile(pattern).search(text)


def match(pattern: str, text: str) -> Match | None:
    return compile(pattern).match(text)


def fullmatch(pattern: str, text: str) -> Match | None:
    return compile(pattern).fullmatch(text)


def finditer(pattern: str, text: str) -> Iterator[Match]:
    return compile(pattern).finditer(text)
