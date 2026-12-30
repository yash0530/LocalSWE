from __future__ import annotations

import contextlib
import signal
import time

import pytest


@contextlib.contextmanager
def _time_limit(seconds: float):
    def _handler(signum, frame):
        raise TimeoutError(f"test exceeded {seconds:.1f}s time limit")

    prev = signal.signal(signal.SIGALRM, _handler)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, prev)

from pkgsolve import (
    Registry,
    ResolutionError,
    Resolver,
    Version,
    parse_constraint,
    parse_version,
    solve,
)


# ---------------------------------------------------------------------------
# SemVer 2.0.0 strict parsing & total ordering
# ---------------------------------------------------------------------------


def test_semver_full_precedence_chain():
    # Official SemVer 2.0.0 §11 precedence example
    ordered = [
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.2",
        "1.0.0-alpha.10",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0-beta.2",
        "1.0.0-beta.11",
        "1.0.0-rc.1",
        "1.0.0",
        "1.0.1",
        "1.1.0",
        "2.0.0-alpha.1",
        "2.0.0",
    ]
    versions = [parse_version(s) for s in ordered]
    for i in range(len(versions)):
        for j in range(i + 1, len(versions)):
            assert versions[i] < versions[j], f"{versions[i]} should be < {versions[j]}"
            assert versions[j] > versions[i]
            assert versions[i] != versions[j]


def test_semver_numeric_vs_alphanumeric_prerelease():
    assert parse_version("1.0.0-1") < parse_version("1.0.0-alpha")
    assert parse_version("1.0.0-999") < parse_version("1.0.0-0a")
    assert parse_version("1.0.0-alpha") < parse_version("1.0.0-alpha.0")


def test_semver_build_metadata_ignored_in_eq_order_hash():
    v1 = parse_version("1.2.3+build.1")
    v2 = parse_version("1.2.3+build.2")
    v3 = parse_version("1.2.3")
    assert v1 == v2 == v3
    assert not (v1 < v2) and not (v2 < v1)
    assert hash(v1) == hash(v2) == hash(v3)
    assert len({v1, v2, v3}) == 1
    assert str(v1) == "1.2.3+build.1"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "v1.2.3",
        "1.2",
        "1",
        "01.2.3",
        "1.02.3",
        "1.2.03",
        "1.2.3-01",
        "1.2.3-alpha..1",
        "1.2.3-",
        "1.2.3+",
        "1.2.3+build..1",
        "1.2.3-alpha_1",
        " 1.2.3",
        "1.2.3 ",
        "1.2.3-alpha+b+c",
        "-1.0.0",
    ],
)
def test_semver_rejects_invalid(bad: str):
    with pytest.raises(ValueError):
        parse_version(bad)


def test_semver_bump_and_properties():
    v = parse_version("1.2.3-rc.1+abc")
    assert v.is_prerelease is True
    assert str(v.without_build()) == "1.2.3-rc.1"
    assert str(v.bump_major()) == "2.0.0"
    assert str(v.bump_minor()) == "1.3.0"
    assert str(v.bump_patch()) == "1.2.4"


# ---------------------------------------------------------------------------
# Constraint parsing & interval algebra
# ---------------------------------------------------------------------------


def test_caret_zero_rules():
    c02 = parse_constraint("^0.2.3")
    assert c02.contains(parse_version("0.2.3"))
    assert c02.contains(parse_version("0.2.9"))
    assert not c02.contains(parse_version("0.3.0"))
    assert not c02.contains(parse_version("0.3.0-alpha.1"))
    assert not c02.contains(parse_version("0.2.2"))

    c003 = parse_constraint("^0.0.3")
    assert c003.contains(parse_version("0.0.3"))
    assert not c003.contains(parse_version("0.0.4"))
    assert not c003.contains(parse_version("0.0.4-alpha.1"))

    c000 = parse_constraint("^0.0.0")
    assert c000.contains(parse_version("0.0.0"))
    assert not c000.contains(parse_version("0.0.1"))

    c_partial = parse_constraint("^0.2")
    assert c_partial.contains(parse_version("0.2.0"))
    assert c_partial.contains(parse_version("0.2.5"))
    assert not c_partial.contains(parse_version("0.3.0"))

    c_zero = parse_constraint("^0")
    assert c_zero.contains(parse_version("0.9.9"))
    assert not c_zero.contains(parse_version("1.0.0"))


def test_tilde_rules():
    t1 = parse_constraint("~1.2.3")
    assert t1.contains(parse_version("1.2.3"))
    assert t1.contains(parse_version("1.2.99"))
    assert not t1.contains(parse_version("1.3.0"))
    assert not t1.contains(parse_version("1.3.0-alpha.1"))

    t2 = parse_constraint("~1.2")
    assert t2.contains(parse_version("1.2.0"))
    assert not t2.contains(parse_version("1.3.0"))

    t3 = parse_constraint("~1")
    assert t3.contains(parse_version("1.0.0"))
    assert t3.contains(parse_version("1.9.9"))
    assert not t3.contains(parse_version("2.0.0"))


def test_wildcards_hyphen_or_comma_and_not():
    w1 = parse_constraint("1.*")
    assert w1.contains(parse_version("1.0.0"))
    assert w1.contains(parse_version("1.9.9"))
    assert not w1.contains(parse_version("2.0.0"))
    assert not w1.contains(parse_version("2.0.0-alpha.1"))

    w2 = parse_constraint("1.2.x")
    assert w2.contains(parse_version("1.2.5"))
    assert not w2.contains(parse_version("1.3.0"))

    h1 = parse_constraint("1.2.3 - 2.3.4")
    assert h1.contains(parse_version("1.2.3"))
    assert h1.contains(parse_version("2.3.4"))
    assert not h1.contains(parse_version("2.3.5"))

    h2 = parse_constraint("1.2 - 2.3")
    assert h2.contains(parse_version("1.2.0"))
    assert h2.contains(parse_version("2.3.9"))
    assert not h2.contains(parse_version("2.4.0"))

    h3 = parse_constraint("1 - 2")
    assert h3.contains(parse_version("1.0.0"))
    assert h3.contains(parse_version("2.9.9"))
    assert not h3.contains(parse_version("3.0.0"))

    o = parse_constraint("^1.0.0 || ^3.0.0")
    assert o.contains(parse_version("1.5.0"))
    assert not o.contains(parse_version("2.5.0"))
    assert o.contains(parse_version("3.1.0"))

    c = parse_constraint(">=1.0.0, <2.0.0, !=1.5.0")
    assert c.contains(parse_version("1.4.9"))
    assert not c.contains(parse_version("1.5.0"))
    assert c.contains(parse_version("1.5.1"))
    assert not c.contains(parse_version("2.0.0-alpha.1"))


def test_range_set_algebra_laws():
    a = parse_constraint(">=1.0.0 <3.0.0")
    b = parse_constraint(">=2.0.0-0 <4.0.0")
    assert a.intersect(b) == parse_constraint(">=2.0.0-0 <3.0.0")
    assert a.union(b) == parse_constraint(">=1.0.0 <4.0.0")
    assert a.difference(b) == parse_constraint(">=1.0.0 <2.0.0")
    assert a.intersect(a.complement()).is_empty()
    assert a.union(a.complement()).is_any()
    assert parse_constraint("^1.2.0").is_subset_of(parse_constraint("^1.0.0"))
    assert parse_constraint("=1.2.3+build.9").exact_version() == parse_version("1.2.3")
    assert parse_constraint("==1.2.3").exact_version() == parse_version("1.2.3")


def test_upper_bound_excludes_prerelease_of_bound():
    r = parse_constraint(">=1.0.0 <2.0.0")
    assert not r.contains(parse_version("2.0.0-alpha.1"))
    assert not r.contains(parse_version("2.0.0-0"))
    assert not r.contains(parse_version("2.0.0"))
    assert not r.intersects(parse_constraint("=2.0.0-alpha.1"))


def test_spaced_operators():
    r = parse_constraint(">= 1.0.0, < 2.0.0")
    assert r.contains(parse_version("1.0.0"))
    assert r.contains(parse_version("1.9.9"))
    assert not r.contains(parse_version("2.0.0"))


# ---------------------------------------------------------------------------
# Registry tests
# ---------------------------------------------------------------------------


def test_registry_ordering_and_filtering():
    reg = Registry()
    reg.add("p", "1.0.0")
    reg.add("p", "1.0.0-alpha.2")
    reg.add("p", "1.0.0-alpha.10")
    reg.add("p", "2.0.0", yanked=True)
    reg.add("p", "1.2.0")

    assert [str(v) for v in reg.versions("p")] == [
        "1.2.0",
        "1.0.0",
        "1.0.0-alpha.10",
        "1.0.0-alpha.2",
    ]
    assert [str(v) for v in reg.versions("p", include_yanked=True)] == [
        "2.0.0",
        "1.2.0",
        "1.0.0",
        "1.0.0-alpha.10",
        "1.0.0-alpha.2",
    ]
    assert [str(v) for v in reg.versions("p", include_prereleases=False)] == [
        "1.2.0",
        "1.0.0",
    ]
    assert reg.is_yanked("p", parse_version("2.0.0")) is True
    assert reg.is_yanked("p", parse_version("1.2.0")) is False


def test_registry_from_dict():
    reg = Registry.from_dict(
        {
            "a": {"1.0.0": {"dependencies": {"b": "^1.0.0"}, "yanked": False}},
            "b": {"1.0.0": {}, "1.1.0": {"dependencies": {}, "yanked": True}},
        }
    )
    sol = solve(reg, {"a": "^1.0.0"})
    assert sol == {"a": parse_version("1.0.0"), "b": parse_version("1.0.0")}


# ---------------------------------------------------------------------------
# Resolution semantics: prerelease traps, yanked, diamonds, cycles, OR ranges
# ---------------------------------------------------------------------------


def test_prefers_highest_compatible_version():
    reg = Registry()
    for v in ("1.0.0", "1.2.0", "1.10.0", "1.9.0", "2.0.0"):
        reg.add("lib", v)
    sol = solve(reg, {"lib": "^1.0.0"})
    assert sol["lib"] == parse_version("1.10.0")


def test_prerelease_skipped_by_default():
    reg = Registry()
    reg.add("lib", "1.0.0")
    reg.add("lib", "1.2.0-alpha.1")
    assert solve(reg, {"lib": "^1.0.0"})["lib"] == parse_version("1.0.0")
    assert solve(reg, {"lib": "^1.0.0"}, allow_prereleases=True)["lib"] == parse_version("1.2.0-alpha.1")


def test_prerelease_explicit_target_and_trap():
    reg = Registry()
    reg.add("lib", "1.2.0-alpha.1")
    reg.add("lib", "1.2.0-alpha.2")
    reg.add("lib", "1.3.0-alpha.1")
    reg.add("lib", "2.0.0-alpha.1")
    # Explicit prerelease on (1,2,0) selects 1.2.0-alpha.2, NOT 1.3.0-alpha.1 or 2.0.0-alpha.1!
    assert solve(reg, {"lib": "^1.2.0-alpha.1"})["lib"] == parse_version("1.2.0-alpha.2")

    # Prerelease trap: ^1.0.0 vs =2.0.0-alpha.1 MUST be UNSAT
    reg2 = Registry()
    reg2.add("a", "1.0.0", {"c": "^1.0.0"})
    reg2.add("b", "1.0.0", {"c": "=2.0.0-alpha.1"})
    reg2.add("c", "1.5.0")
    reg2.add("c", "2.0.0-alpha.1")
    with pytest.raises(ResolutionError) as exc_info:
        solve(reg2, {"a": "*", "b": "*"})
    assert "c" in exc_info.value.explanation


def test_prerelease_only_registry_unsat_without_flag():
    reg = Registry()
    reg.add("lib", "1.0.0-alpha.1")
    with pytest.raises(ResolutionError):
        solve(reg, {"lib": "^1.0.0"})
    assert solve(reg, {"lib": "=1.0.0-alpha.1"})["lib"] == parse_version("1.0.0-alpha.1")


def test_yanked_skipped_unless_pinned_or_allowed():
    reg = Registry()
    reg.add("lib", "1.0.0")
    reg.add("lib", "1.1.0", yanked=True)
    assert solve(reg, {"lib": "^1.0.0"})["lib"] == parse_version("1.0.0")
    assert solve(reg, {"lib": "=1.1.0"})["lib"] == parse_version("1.1.0")
    assert solve(reg, {"lib": "^1.0.0"}, allow_yanked=True)["lib"] == parse_version("1.1.0")


def test_yanked_transitive_exact_pin_allowed():
    reg = Registry()
    reg.add("app", "1.0.0", {"a": "*", "b": "*"})
    reg.add("a", "1.0.0", {"c": "^1.0.0"})
    reg.add("b", "1.0.0", {"c": "=1.2.0"})
    reg.add("c", "1.1.0")
    reg.add("c", "1.2.0", yanked=True)
    sol = solve(reg, {"app": "*"})
    assert sol["c"] == parse_version("1.2.0")


def test_yanked_only_version_unsat():
    reg = Registry()
    reg.add("lib", "1.0.0", yanked=True)
    with pytest.raises(ResolutionError) as exc_info:
        solve(reg, {"lib": "^1.0.0"})
    assert "lib" in exc_info.value.explanation


def test_missing_package_unsat():
    reg = Registry()
    reg.add("app", "1.0.0", {"ghost": "^1.0.0"})
    with pytest.raises(ResolutionError) as exc_info:
        solve(reg, {"app": "*"})
    assert "ghost" in exc_info.value.explanation


def test_cyclic_dependency_sat():
    reg = Registry()
    reg.add("a", "1.0.0", {"b": "^1.0.0"})
    reg.add("b", "1.0.0", {"a": "^1.0.0"})
    sol = solve(reg, {"a": "^1.0.0"})
    assert sol == {"a": parse_version("1.0.0"), "b": parse_version("1.0.0")}


def test_cyclic_dependency_three_node_sat():
    reg = Registry()
    reg.add("a", "1.0.0", {"b": "^1.0.0"})
    reg.add("b", "1.0.0", {"c": "^1.0.0"})
    reg.add("c", "1.0.0", {"a": "^1.0.0"})
    sol = solve(reg, {"a": "*"})
    assert set(sol.keys()) == {"a", "b", "c"}


def test_cyclic_dependency_unsat():
    reg = Registry()
    reg.add("a", "1.0.0", {"b": "^1.0.0"})
    reg.add("b", "1.0.0", {"a": "^2.0.0"})
    reg.add("a", "2.0.0", {"b": "^2.0.0"})
    reg.add("b", "2.0.0")
    with pytest.raises(ResolutionError) as exc_info:
        solve(reg, {"a": "=1.0.0"})
    assert "a" in exc_info.value.explanation and "b" in exc_info.value.explanation


def test_self_dependency_sat_and_unsat():
    reg = Registry()
    reg.add("selfok", "1.0.0", {"selfok": "^1.0.0"})
    assert solve(reg, {"selfok": "*"}) == {"selfok": parse_version("1.0.0")}

    reg2 = Registry()
    reg2.add("selfbad", "1.0.0", {"selfbad": "^2.0.0"})
    reg2.add("selfbad", "2.0.0")
    with pytest.raises(ResolutionError):
        solve(reg2, {"selfbad": "=1.0.0"})


def test_empty_requirements():
    assert solve(Registry(), {}) == {}


def test_or_constraint_resolution():
    reg = Registry()
    reg.add("a", "1.0.0", {"c": "^1.0.0 || ^3.0.0"})
    reg.add("b", "1.0.0", {"c": "^2.0.0 || ^3.0.0"})
    reg.add("c", "1.5.0")
    reg.add("c", "2.5.0")
    reg.add("c", "3.2.0")
    sol = solve(reg, {"a": "*", "b": "*"})
    assert sol["c"] == parse_version("3.2.0")


def test_multi_level_backtrack_with_disjoint_fallback():
    reg = Registry()
    reg.add("a", "2.0.0", {"b": "^2.0.0"})
    reg.add("a", "1.0.0", {"b": "^1.0.0"})
    reg.add("b", "2.0.0", {"c": "^2.0.0"})
    reg.add("b", "1.5.0", {"c": "^1.0.0"})
    reg.add("c", "2.0.0", {"d": "^2.0.0"})
    reg.add("c", "1.0.0", {"d": "^1.0.0"})
    reg.add("d", "1.0.0")
    sol = solve(reg, {"a": "*"})
    assert sol == {
        "a": parse_version("1.0.0"),
        "b": parse_version("1.5.0"),
        "c": parse_version("1.0.0"),
        "d": parse_version("1.0.0"),
    }


def test_unsat_explanation_names_chain():
    reg = Registry()
    reg.add("app", "1.0.0", {"foo": "^1.0.0", "bar": "^1.0.0"})
    reg.add("foo", "1.0.0", {"baz": "^1.0.0"})
    reg.add("bar", "1.0.0", {"baz": "^2.0.0"})
    reg.add("baz", "1.0.0")
    reg.add("baz", "2.0.0")
    with pytest.raises(ResolutionError) as exc_info:
        solve(reg, {"app": "^1.0.0"})
    exp = exc_info.value.explanation
    assert exp == str(exc_info.value)
    assert len(exp.splitlines()) >= 2 or "Because" in exp
    for pkg in ("foo", "bar", "baz"):
        assert pkg in exp


def test_build_metadata_in_requirement_and_registry():
    reg = Registry()
    reg.add("lib", "1.2.3+build.1")
    sol = solve(reg, {"lib": "=1.2.3+build.99"})
    assert sol["lib"] == parse_version("1.2.3")


# ---------------------------------------------------------------------------
# Adversarial exponential diamond-bomb & version-range-bomb speed tests
# ---------------------------------------------------------------------------


def test_exponential_diamond_bomb_25_gadgets_sat():
    # Naive chronological backtracking tries 2^25 (~33 million) combinations!
    reg = Registry()
    n = 25
    root_reqs = {"anchor": "*", "cause": "*"}
    reg.add("anchor", "1.0.0", {"target": "^1.0.0"})
    for i in range(n):
        name = f"g{i:02d}"
        root_reqs[name] = "*"
        reg.add(name, "1.0.0")
        reg.add(name, "2.0.0")
    reg.add("cause", "2.0.0", {"target": "^2.0.0"})
    reg.add("cause", "1.0.0", {"target": "^1.0.0"})
    reg.add("target", "1.0.0")
    reg.add("target", "2.0.0")

    t0 = time.monotonic()
    resolver = Resolver(reg)
    with _time_limit(1.5):
        sol = resolver.solve(root_reqs)
    dt = time.monotonic() - t0
    assert dt < 1.0, f"diamond bomb took {dt:.3f}s"
    assert sol["cause"] == parse_version("1.0.0")
    assert sol["target"] == parse_version("1.0.0")
    assert resolver.stats.conflicts < 50


def test_exponential_diamond_bomb_30_gadgets_unsat():
    # Naive backtracking explores 2^30 (>1 billion) states before reporting UNSAT!
    # Naming noise packages first forces any non-CDCL solver to branch on all 30 first.
    reg = Registry()
    n = 30
    root_reqs = {"zz_a": "*", "zz_b": "*"}
    for i in range(n):
        name = f"aaa_noise{i:02d}"
        root_reqs[name] = "*"
        reg.add(name, "1.0.0")
        reg.add(name, "2.0.0")
    reg.add("zz_a", "1.0.0", {"zz_leaf": "^1.0.0"})
    reg.add("zz_a", "2.0.0", {"zz_leaf": "^1.0.0"})
    reg.add("zz_b", "1.0.0", {"zz_leaf": "^2.0.0"})
    reg.add("zz_b", "2.0.0", {"zz_leaf": "^2.0.0"})
    reg.add("zz_leaf", "1.0.0")
    reg.add("zz_leaf", "2.0.0")

    t0 = time.monotonic()
    resolver = Resolver(reg)
    with _time_limit(1.5), pytest.raises(ResolutionError) as exc_info:
        resolver.solve(root_reqs)
    dt = time.monotonic() - t0
    assert dt < 1.0, f"UNSAT diamond bomb took {dt:.3f}s"
    assert resolver.stats.conflicts >= 1
    assert resolver.stats.backjumps >= 1
    assert "zz_leaf" in exc_info.value.explanation


def test_exponential_deep_chain_bomb_20_levels():
    # Classic PubGrub stress test: 20 unrelated branches with 3 versions each (3^20 states!).
    reg = Registry()
    reqs = {}
    for i in range(20):
        name = f"x{i:02d}"
        reqs[name] = "*"
        for v in ("1.0.0", "2.0.0", "3.0.0"):
            reg.add(name, v)
    reg.add("p_root", "1.0.0", {"p_mid": "^1.0.0"})
    reg.add("p_mid", "3.0.0", {"p_bad": "^9.0.0"})
    reg.add("p_mid", "2.0.0", {"p_bad": "^9.0.0"})
    reg.add("p_mid", "1.0.0", {"p_ok": "^1.0.0"})
    reg.add("p_bad", "1.0.0")
    reg.add("p_ok", "1.0.0")
    reqs["p_root"] = "*"

    t0 = time.monotonic()
    resolver = Resolver(reg)
    with _time_limit(1.5):
        sol = resolver.solve(reqs)
    dt = time.monotonic() - t0
    assert dt < 1.0
    assert sol["p_mid"] == parse_version("1.0.0")
    assert resolver.stats.conflicts < 30


def test_range_grouping_many_bad_versions_bomb():
    # 200 versions of `bad` all sharing the same broken dependency, plus 15 noise packages.
    reg = Registry()
    reqs = {"bad": "*", "good": "*"}
    for i in range(15):
        n = f"n{i:02d}"
        reqs[n] = "*"
        reg.add(n, "1.0.0")
        reg.add(n, "2.0.0")
    for minor in range(200):
        reg.add("bad", f"2.{minor}.0", {"core": "^2.0.0"})
    reg.add("bad", "1.0.0", {"core": "^1.0.0"})
    reg.add("good", "1.0.0", {"core": "^1.0.0"})
    reg.add("core", "1.0.0")
    reg.add("core", "2.0.0")

    t0 = time.monotonic()
    resolver = Resolver(reg)
    with _time_limit(1.5):
        sol = resolver.solve(reqs)
    dt = time.monotonic() - t0
    assert dt < 1.0
    assert sol["bad"] == parse_version("1.0.0")
    # Grouping learns all 200 versions in a single conflict!
    assert resolver.stats.conflicts < 20


def test_optional_absent_branch_does_not_get_installed():
    reg = Registry()
    reg.add("app", "2.0.0", {"old_only": "^1.0.0", "core": "^2.0.0"})
    reg.add("app", "1.0.0", {"core": "^1.0.0"})
    reg.add("old_only", "1.0.0")
    reg.add("core", "1.0.0")
    reg.add("core", "2.0.0")
    sol = solve(reg, {"app": "*", "core": "^1.0.0"})
    assert sol == {"app": parse_version("1.0.0"), "core": parse_version("1.0.0")}
    assert "old_only" not in sol


def test_diamond_conflict_forces_root_downgrade():
    reg = Registry()
    reg.add("top", "3.0.0", {"left": "^2.0.0", "right": "^2.0.0"})
    reg.add("top", "2.0.0", {"left": "^2.0.0", "right": "^1.0.0"})
    reg.add("top", "1.0.0", {"left": "^1.0.0", "right": "^1.0.0"})
    reg.add("left", "2.0.0", {"shared": "^1.0.0"})
    reg.add("left", "1.0.0", {"shared": "^1.0.0"})
    reg.add("right", "2.0.0", {"shared": "^2.0.0"})
    reg.add("right", "1.0.0", {"shared": "^1.2.0"})
    reg.add("shared", "1.0.0")
    reg.add("shared", "1.3.0")
    reg.add("shared", "2.0.0")
    sol = solve(reg, {"top": "*"})
    assert sol == {
        "top": parse_version("2.0.0"),
        "left": parse_version("2.0.0"),
        "right": parse_version("1.0.0"),
        "shared": parse_version("1.3.0"),
    }


def test_solution_always_satisfies_every_declared_constraint():
    reg = Registry()
    reg.add("a", "2.0.0", {"b": "^1.0.0", "c": "~1.2.0"})
    reg.add("a", "1.5.0", {"b": "^1.2.0", "c": "1.x"})
    reg.add("b", "1.0.0", {"d": ">=1.0.0 <1.5.0"})
    reg.add("b", "1.3.0", {"d": ">=1.2.0 <2.0.0"})
    reg.add("c", "1.2.5", {"d": "^1.4.0"})
    reg.add("c", "1.4.0", {"d": "^1.8.0"})
    reg.add("d", "1.2.0")
    reg.add("d", "1.4.5")
    reg.add("d", "1.8.2")

    reqs = {"a": "*"}
    sol = solve(reg, reqs)
    for pkg, spec in reqs.items():
        assert parse_constraint(spec).contains(sol[pkg])
    for pkg, ver in sol.items():
        for dep, dep_rng in reg.dependencies(pkg, ver).items():
            assert dep in sol
            assert dep_rng.contains(sol[dep])
