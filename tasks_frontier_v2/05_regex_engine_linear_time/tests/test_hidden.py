"""Hidden verification suite for re_linear:
- Catastrophic backtracking / ReDoS immunity under strict <0.5s CPU budget
- 450+ differential fuzz cases against Python's `re` (re.ASCII, strict end-of-string)
- Zero-length capture traps, character classes, anchors, escapes, lazy quantifiers, finditer, syntax errors
"""

from __future__ import annotations

import random
import re
import signal
import time

import pytest

import re_linear


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _py_pattern(pat: str) -> str:
    """Translate strict '$' to '\\Z' for exact comparison with Python re."""
    out: list[str] = []
    in_class = False
    i = 0
    while i < len(pat):
        ch = pat[i]
        if ch == "\\" and i + 1 < len(pat):
            out.append(ch)
            out.append(pat[i + 1])
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            out.append(ch)
            i += 1
            continue
        if ch == "[":
            in_class = True
            out.append(ch)
            i += 1
            continue
        if ch == "$":
            out.append(r"\Z")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _assert_matches_re(pat: str, text: str, mode: str = "search") -> None:
    p_lin = re_linear.compile(pat)
    p_py = re.compile(_py_pattern(pat), re.ASCII)
    assert p_lin.groups == p_py.groups, f"group count mismatch for {pat!r}"

    fn_lin = getattr(p_lin, mode)
    fn_py = getattr(p_py, mode)
    m_lin = fn_lin(text)
    m_py = fn_py(text)

    if m_py is None:
        assert m_lin is None, (
            f"mode={mode} pat={pat!r} text={text!r}: "
            f"expected None, got span={m_lin.span()} groups={m_lin.groups()}"
        )
        return

    assert m_lin is not None, f"mode={mode} pat={pat!r} text={text!r}: expected {m_py.span()}, got None"
    assert m_lin.span() == m_py.span(), (
        f"mode={mode} pat={pat!r} text={text!r}: "
        f"span {m_lin.span()} != {m_py.span()}"
    )
    assert m_lin.groups() == m_py.groups(), (
        f"mode={mode} pat={pat!r} text={text!r}: "
        f"groups {m_lin.groups()} != {m_py.groups()}"
    )
    for g in range(p_py.groups + 1):
        assert m_lin.span(g) == m_py.span(g), (
            f"mode={mode} pat={pat!r} text={text!r} group={g}: "
            f"span {m_lin.span(g)} != {m_py.span(g)}"
        )


# ---------------------------------------------------------------------------
# 1. ReDoS / Catastrophic Backtracking Bombs (<0.5s CPU budget EACH)
# ---------------------------------------------------------------------------


REDOS_CASES = [
    ("a_plus_plus_dollar_miss", r"(a+)+$", "a" * 100_000 + "!"),
    ("a_alt_aa_plus_dollar_miss", r"(a|aa)+$", "a" * 100_000 + "!"),
    ("a_plus_star_b_miss", r"(a+)*b", "a" * 100_000),
    ("a_star_star_b_miss", r"(a*)*b", "a" * 100_000),
    ("a_opt_30_a_30", r"a?" * 30 + "a" * 30, "a" * 30),
    ("a_opt_30_a_30_miss", r"a?" * 30 + "a" * 30, "a" * 29),
    ("nested_word_alt_miss", r"^([a-zA-Z]+)*$", "a" * 50_000 + "1"),
    ("overlapping_alt_miss", r"(a|a?)+b", "a" * 50_000),
    ("lazy_redos_miss", r"(a+)+?b", "a" * 50_000),
    ("a_plus_plus_match", r"(a+)+$", "a" * 100_000),
]


@pytest.mark.parametrize("name,pat,text", REDOS_CASES)
def test_redos_linear_time(name: str, pat: str, text: str) -> None:
    p = re_linear.compile(pat)

    def _timeout_handler(signum: int, frame: object) -> None:
        raise TimeoutError(f"ReDoS bomb {name} timed out (>1.0s)")

    old_handler = signal.signal(signal.SIGALRM, _timeout_handler)
    signal.setitimer(signal.ITIMER_REAL, 1.0)
    try:
        t0 = time.process_time()
        try:
            m = p.search(text)
        except RecursionError as exc:
            pytest.fail(f"ReDoS bomb {name} hit RecursionError: {exc}")
        elapsed = time.process_time() - t0
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, old_handler)

    assert elapsed < 0.5, f"ReDoS bomb {name} took {elapsed:.3f}s (limit 0.5s)"
    if name == "a_opt_30_a_30":
        assert m is not None and m.span() == (0, 30)
    elif name == "a_plus_plus_match":
        assert m is not None and m.span() == (0, 100_000)
    else:
        assert m is None


# ---------------------------------------------------------------------------
# 2. Zero-length iteration & capture semantics traps
# ---------------------------------------------------------------------------


ZERO_LENGTH_CASES = [
    (r"(a*)*", ""),
    (r"(a*)*", "a"),
    (r"(a*)*", "aa"),
    (r"(a*)*", "b"),
    (r"(a*)*b", "b"),
    (r"(a*)*b", "aaab"),
    (r"(a*)+", ""),
    (r"(a*)+", "aaa"),
    (r"((a?)*)+", ""),
    (r"((a?)*)+", "a"),
    (r"((a?)*)+", "aa"),
    (r"((a?)+)+", "aa"),
    (r"((a*)+)*", "aa"),
    (r"(a|)*", ""),
    (r"(a|)*", "a"),
    (r"(a|)*", "aa"),
    (r"(a|)*", "b"),
    (r"(a|)*$", "a"),
    (r"(a|)*$", "aa"),
    (r"(a|)+", "ab"),
    (r"(a|)+", "b"),
    (r"((a)?)+", ""),
    (r"((a)?)+", "a"),
    (r"((a)?)+", "aa"),
    (r"((a)*)*", ""),
    (r"((a)*)*", "a"),
    (r"((a)|)+", "ab"),
    (r"(a?)*", ""),
    (r"(a?)*", "a"),
    (r"(a?)*", "b"),
    (r"(a?)*$", "a"),
    (r"(a*?)*", "aaa"),
    (r"(a*?)+", "aaa"),
    (r"(a+)*", ""),
    (r"(a+)*", "aaa"),
    (r"(a|b?)+", "ab"),
    (r"(a|b?)+", "b"),
    (r"(a|b?)+", "c"),
    (r"(a|b?)*", "bba"),
    (r"(a|b?)*?", "bba"),
    (r"(a|b??)*", "bba"),
    (r"(?:(a)|(b)|)*", "ab"),
    (r"(?:(a)|(b)|)*", "c"),
    (r"(?:(a?)|(b?))+", "ab"),
    (r"(?:(a?)|(b?))+", "b"),
    (r"((a|b)?)*", "ab"),
    (r"(a?){0,4}", ""),
    (r"(a?){0,4}", "aa"),
    (r"(a?){2}", ""),
    (r"(a?){2,4}", ""),
    (r"(a?){2,4}", "a"),
    (r"(a?){2,4}", "aaaa"),
    (r"(a|b?){0,2}?", "b"),
    (r"(a|b?){1,2}?", "b"),
    (r"(a|b?){1,3}", "bba"),
    (r"(?:)*", "abc"),
    (r"()*", "abc"),
    (r"()+", "abc"),
]


@pytest.mark.parametrize("pat,text", ZERO_LENGTH_CASES)
def test_zero_length_capture_traps(pat: str, text: str) -> None:
    _assert_matches_re(pat, text, "search")


# ---------------------------------------------------------------------------
# 3. Character classes, escapes, anchors, greedy/lazy, finditer, syntax errors
# ---------------------------------------------------------------------------


def test_char_classes_and_escapes():
    cases = [
        (r"[]a]+", "]aa]b"),
        (r"[^]a]+", "bcd]a"),
        (r"[-a-c]+", "-abc-z"),
        (r"[a-c-]+", "a-b-c"),
        (r"[a^b]+", "a^b^c"),
        (r"[^^]+", "^^abc^"),
        (r"[\]\-\\^]+", r"]-\^x"),
        (r"[\d_]+", "12_34a"),
        (r"[\D\s]+", "ab \t1"),
        (r"[\w]+", "hello_123!"),
        (r"[\W]+", "a!@#b"),
        (r"[\s]+", "a \t\r\n\f\vb"),
        (r"[\S]+", "  abc  "),
        (r"a\.b\^c\$d\*e\+f\?g", "a.b^c$d*e+f?g"),
        (r".+", "abc\ndef"),
    ]
    for pat, text in cases:
        _assert_matches_re(pat, text, "search")


def test_anchors_strict_end():
    assert re_linear.search(r"abc$", "abc\n") is None
    assert re_linear.search(r"abc$", "abc") is not None
    assert re_linear.search(r"^abc", "xabc") is None
    assert re_linear.search(r"^abc", "abc") is not None
    p = re_linear.compile(r"^abc")
    assert p.search("xabc", 1) is None
    assert re_linear.compile(r"a$").search("ab", 0, 1) is not None
    assert re_linear.search(r"^$", "") is not None
    assert re_linear.search(r"^$", "\n") is None


def test_leftmost_first_and_lazy():
    cases = [
        (r"a|ab", "ab"),
        (r"ab|a", "ab"),
        (r"(a|ab)(c|bc)", "abc"),
        (r"a*?", "aaa"),
        (r"a+?", "aaa"),
        (r"a??", "aaa"),
        (r"a{2,4}?", "aaaa"),
        (r"a{2,}?", "aaaaa"),
        (r"<.*?>", "<a><b>"),
        (r"<.*>", "<a><b>"),
        (r"(\w+?)(\w+)", "abcd"),
        (r"(a|aa)+?", "aaaa"),
        (r"(?:ab|a)+?", "abab"),
        (r"(a)(b)?(c)", "ac"),
    ]
    for pat, text in cases:
        _assert_matches_re(pat, text, "search")
        _assert_matches_re(pat, text, "match")
        _assert_matches_re(pat, text, "fullmatch")


def test_finditer_including_zero_width():
    cases = [
        (r"a*", ""),
        (r"a*", "a"),
        (r"a*", "ba"),
        (r"a*", "bba"),
        (r"a?", "ab"),
        (r"(\d+)", "a12b345c6"),
        (r"a|ab", "abab"),
        (r"", "ab"),
    ]
    for pat, text in cases:
        lin = [(m.span(), m.groups()) for m in re_linear.finditer(pat, text)]
        py = [(m.span(), m.groups()) for m in re.compile(_py_pattern(pat), re.ASCII).finditer(text)]
        assert lin == py, f"finditer mismatch for {pat!r} on {text!r}: {lin} != {py}"


@pytest.mark.parametrize(
    "bad_pat",
    [
        "(",
        ")",
        "(?:abc",
        "[abc",
        "[]",
        "[^]",
        "[z-a]",
        "*a",
        "+a",
        "?a",
        "a**",
        "a*+",
        "^*",
        "$+",
        "a{3,1}",
        "a{",
        "a{,3}",
        "a\\k",
        "abc\\",
    ],
)
def test_invalid_patterns_raise(bad_pat: str) -> None:
    with pytest.raises(re_linear.RegexError):
        re_linear.compile(bad_pat)


# ---------------------------------------------------------------------------
# 4. Differential Fuzz Suite (450+ randomized patterns vs Python `re`)
# ---------------------------------------------------------------------------


def _gen_atom(rng: random.Random, state: dict[str, int]) -> str:
    kind = rng.choices(
        ["lit", "dot", "class", "shorthand", "group", "ncgroup"],
        weights=[40, 10, 15, 10, 15, 10],
    )[0]
    if kind == "lit":
        return rng.choice(["a", "b", "c", "0", "1", " "])
    if kind == "dot":
        return "."
    if kind == "class":
        neg = "^" if rng.random() < 0.25 else ""
        parts = rng.sample(["a", "b", "c", "0", "1", "a-b", "0-1"], k=rng.randint(1, 2))
        return "[" + neg + "".join(parts) + "]"
    if kind == "shorthand":
        return rng.choice([r"\d", r"\D", r"\w", r"\s"])
    if state["depth"] >= 3 or state["groups"] >= 4:
        return rng.choice(["a", "b", "c"])
    state["depth"] += 1
    if kind == "group":
        state["groups"] += 1
        inner = _gen_alt(rng, state)
        state["depth"] -= 1
        return f"({inner})"
    inner = _gen_alt(rng, state)
    state["depth"] -= 1
    return f"(?:{inner})"


def _gen_quant(rng: random.Random) -> str:
    q = rng.choices(
        ["", "*", "+", "?", "{0,2}", "{1,2}", "{2}", "{1,}"],
        weights=[40, 15, 12, 15, 5, 5, 4, 4],
    )[0]
    if q and rng.random() < 0.35:
        q += "?"
    return q


def _gen_seq(rng: random.Random, state: dict[str, int]) -> str:
    length = rng.randint(0, 3)
    parts: list[str] = []
    if rng.random() < 0.08:
        parts.append("^")
    for _ in range(length):
        atom = _gen_atom(rng, state)
        parts.append(atom + _gen_quant(rng))
    if rng.random() < 0.08:
        parts.append("$")
    return "".join(parts)


def _gen_alt(rng: random.Random, state: dict[str, int]) -> str:
    n = rng.choices([1, 2, 3], weights=[50, 38, 12])[0]
    return "|".join(_gen_seq(rng, state) for _ in range(n))


def test_differential_fuzz_vs_python_re() -> None:
    rng = random.Random(20261230)
    alphabet = ["a", "b", "c", "0", "1", " ", "\n"]
    checked = 0
    for _ in range(250):
        state = {"depth": 0, "groups": 0}
        pat = _gen_alt(rng, state)
        # Skip patterns Python rejects or overly long empty-only patterns
        try:
            re.compile(_py_pattern(pat), re.ASCII)
            re_linear.compile(pat)
        except Exception:
            continue
        texts = [
            "".join(rng.choices(alphabet, k=rng.randint(0, 6)))
            for _ in range(2)
        ]
        for text in texts:
            mode = rng.choice(["search", "match", "fullmatch"])
            _assert_matches_re(pat, text, mode)
            checked += 1
    assert checked >= 400, f"expected >=400 fuzz checks, ran {checked}"
