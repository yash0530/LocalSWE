"""SQL lexer for minisql."""

from __future__ import annotations

from dataclasses import dataclass

from .ast import SQLError


@dataclass(frozen=True)
class Token:
    kind: str  # "IDENT", "NUMBER", "STRING", "OP", "PUNCT", "EOF"
    value: str
    pos: int

    @property
    def upper(self) -> str:
        return self.value.upper()


_TWO_CHAR_OPS = {"<=", ">=", "!=", "<>", "||"}
_ONE_CHAR_OPS = {"=", "<", ">", "+", "-", "*", "/", "%"}
_PUNCT = {"(", ")", ",", ".", ";"}


def tokenize(sql: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise SQLError("Unterminated block comment")
            i = end + 2
            continue
        if ch == "'":
            start = i
            i += 1
            buf: list[str] = []
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        buf.append("'")
                        i += 2
                    else:
                        i += 1
                        break
                else:
                    buf.append(sql[i])
                    i += 1
            else:
                raise SQLError(f"Unterminated string literal at position {start}")
            tokens.append(Token("STRING", "".join(buf), start))
            continue
        if ch in ('"', "`"):
            quote = ch
            start = i
            i += 1
            buf = []
            while i < n and sql[i] != quote:
                buf.append(sql[i])
                i += 1
            if i >= n:
                raise SQLError(f"Unterminated quoted identifier at position {start}")
            i += 1
            tokens.append(Token("IDENT", "".join(buf), start))
            continue
        if ch.isdigit():
            start = i
            while i < n and sql[i].isdigit():
                i += 1
            if i < n and sql[i] == ".":
                i += 1
                while i < n and sql[i].isdigit():
                    i += 1
            tokens.append(Token("NUMBER", sql[start:i], start))
            continue
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            tokens.append(Token("IDENT", sql[start:i], start))
            continue
        if i + 1 < n and sql[i : i + 2] in _TWO_CHAR_OPS:
            tokens.append(Token("OP", sql[i : i + 2], i))
            i += 2
            continue
        if ch in _ONE_CHAR_OPS:
            tokens.append(Token("OP", ch, i))
            i += 1
            continue
        if ch in _PUNCT:
            tokens.append(Token("PUNCT", ch, i))
            i += 1
            continue
        raise SQLError(f"Unexpected character {ch!r} at position {i}")
    tokens.append(Token("EOF", "", n))
    return tokens
