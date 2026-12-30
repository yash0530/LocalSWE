# Task: Guaranteed Linear-Time Regex Engine (`re_linear`)

Replace/complete the regex engine in `re_linear/` so that it executes in guaranteed
worst-case linear time $O(|\text{text}| \cdot |\text{regex}|)$ (no catastrophic
backtracking / ReDoS) while preserving Perl leftmost-first submatch capture semantics.

## Module Layout

- `re_linear/__init__.py` — public exports (`compile`, `search`, `match`, `fullmatch`, `finditer`, `Pattern`, `Match`, `RegexError`)
- `re_linear/parser.py` — regex pattern parser producing an AST
- `re_linear/compiler.py` — AST to Pike VM bytecode compiler
- `re_linear/vm.py` — Pike VM / Thompson NFA executor

Pure Python standard library only (Python >= 3.11).

## Required Public API

- `RegexError(ValueError)`: raised for invalid pattern syntax.
- `compile(pattern: str) -> Pattern`
- `search(pattern: str, text: str) -> Match | None`
- `match(pattern: str, text: str) -> Match | None`
- `fullmatch(pattern: str, text: str) -> Match | None`
- `finditer(pattern: str, text: str) -> Iterator[Match]`
- `Pattern`:
  - `.pattern: str`
  - `.groups: int` (count of capturing groups, excluding group 0)
  - `.search(text: str, pos: int = 0, endpos: int | None = None) -> Match | None`
  - `.match(text: str, pos: int = 0, endpos: int | None = None) -> Match | None`
  - `.fullmatch(text: str, pos: int = 0, endpos: int | None = None) -> Match | None`
  - `.finditer(text: str, pos: int = 0, endpos: int | None = None) -> Iterator[Match]`
- `Match`:
  - `.string: str`, `.pos: int`, `.endpos: int`
  - `.group(index: int = 0)` (and multi-arg `.group(*indices)` returning a tuple, matching `re.Match`)
  - `.groups(default=None) -> tuple`
  - `.start(group: int = 0) -> int` (`-1` if unmatched)
  - `.end(group: int = 0) -> int` (`-1` if unmatched)
  - `.span(group: int = 0) -> tuple[int, int]` (`(-1, -1)` if unmatched)

## Supported Regex Syntax & Semantics

1. **Literals** and escaped characters (`\\`, `\.`, `\^`, `\$`, `\*`, `\+`, `\?`, `\(`, `\)`, `\[`, `\]`, `\{`, `\}`, `\|`, `\n`, `\t`, `\r`, `\f`, `\v`).
2. **Wildcard `.`**: matches any single character except `\n`.
3. **Character classes `[...]` and `[^...]`**:
   - Ranges (`a-z`, `0-9`); raise `RegexError` if range start > end.
   - Negation via leading `^`; literal `^` anywhere else.
   - Literal `]` as the first character (immediately after `[` or `[^`), or escaped `\]`.
   - Literal `-` as the first or last character in the class (or escaped `\-`).
   - Escapes inside classes: `\d`, `\w`, `\s`, `\D`, `\W`, `\S`, `\n`, `\t`, `\r`, `\f`, `\v`, `\]`, `\\`, `\-`, `\^`, etc.
   - Raise `RegexError` on unclosed `[` or empty `[]` / `[^]`.
4. **ASCII shorthand escapes**: `\d`, `\w`, `\s`, `\D`, `\W`, `\S` (matching Python `re.ASCII` definitions: `\d` = `[0-9]`, `\w` = `[a-zA-Z0-9_]`, `\s` = `[ \t\n\r\f\v]`).
5. **Anchors**:
   - `^` matches only at index `0` of the string (note: not at `pos > 0`).
   - Raise `RegexError` on unsupported alphanumeric escapes (e.g. `\k`) or trailing backslash `\`.
   - `$` matches strictly at `endpos` (defaulting to `len(text)`, not before a trailing `\n`).
6. **Alternation `|`**: leftmost-first priority (the first matching alternative wins, even if a later alternative would match longer).
7. **Grouping**:
   - Capturing `(...)` numbered left-to-right from 1 by opening parenthesis.
   - Non-capturing `(?:...)`.
   - Raise `RegexError` on unbalanced parentheses.
8. **Quantifiers** (both greedy and lazy):
   - Greedy: `*`, `+`, `?`, `{m}`, `{m,}`, `{m,n}` (integers with `0 <= m <= n`).
   - Lazy: `*?`, `+?`, `??`, `{m}?`, `{m,}?`, `{m,n}?`.
   - Raise `RegexError` for quantifiers applied to nothing, anchors, or stacked quantifiers (e.g. `a**`), or invalid bounds (`{3,1}`).
9. **Leftmost-first submatch capture semantics**:
   - Matches Python `re` (with `re.ASCII` and strict end-of-string `$` equivalent to `\Z`) for match spans and capturing group spans, including zero-length iteration loops.
   - For `finditer`, after a zero-width match at index `p`, advance the next search start to `p + 1` (still testing the end position `endpos`).
10. **Performance**:
    - Matching must run in guaranteed linear time in the input length with respect to the compiled program size (no exponential backtracking).

## Verification

Run the provided smoke test suite (do NOT modify `tests/test_smoke.py`):

```bash
pytest tests/test_smoke.py
```
