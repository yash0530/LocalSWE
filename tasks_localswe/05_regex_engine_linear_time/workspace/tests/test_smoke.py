"""Smoke tests for re_linear basic functionality."""

from __future__ import annotations

import re_linear


def test_literal_search_and_match():
    m = re_linear.search("world", "hello world!")
    assert m is not None
    assert m.group(0) == "world"
    assert m.span() == (6, 11)

    assert re_linear.match("world", "hello world!") is None
    m2 = re_linear.match("hello", "hello world!")
    assert m2 is not None
    assert m2.span() == (0, 5)


def test_fullmatch():
    p = re_linear.compile(r"[a-z]+")
    assert p.fullmatch("abc") is not None
    assert p.fullmatch("abc1") is None


def test_star_and_plus():
    m = re_linear.fullmatch(r"ab*c+", "abbbcc")
    assert m is not None
    assert m.group(0) == "abbbcc"
    assert re_linear.fullmatch(r"ab*c+", "a") is None


def test_capturing_groups():
    p = re_linear.compile(r"(\w+)=(\d+)")
    assert p.groups == 2
    m = p.search("foo=42 bar=99")
    assert m is not None
    assert m.group(0) == "foo=42"
    assert m.group(1) == "foo"
    assert m.group(2) == "42"
    assert m.group(1, 2) == ("foo", "42")
    assert m.groups() == ("foo", "42")
    assert m.span(1) == (0, 3)
    assert m.span(2) == (4, 6)


def test_alternation_and_finditer():
    matches = [m.group(0) for m in re_linear.finditer(r"cat|dog", "a cat and a dog and cat")]
    assert matches == ["cat", "dog", "cat"]
