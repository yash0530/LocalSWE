from pkgsolve import Registry, parse_constraint, parse_version, solve


def test_simple_three_package_diamond():
    reg = Registry()
    reg.add("a", "1.0.0", {"c": "^1.0.0"})
    reg.add("b", "1.0.0", {"c": "^1.2.0"})
    reg.add("c", "1.0.0")
    reg.add("c", "1.2.0")
    reg.add("c", "1.5.0")
    reg.add("c", "2.0.0")

    sol = solve(reg, {"a": "^1.0.0", "b": "^1.0.0"})
    assert sol == {
        "a": parse_version("1.0.0"),
        "b": parse_version("1.0.0"),
        "c": parse_version("1.5.0"),
    }


def test_basic_constraint_matching():
    rng = parse_constraint("^1.2.0")
    assert rng.contains(parse_version("1.2.0"))
    assert rng.contains(parse_version("1.9.0"))
    assert not rng.contains(parse_version("2.0.0"))
    assert not rng.contains(parse_version("1.1.9"))


def test_basic_backtrack():
    reg = Registry()
    reg.add("app", "2.0.0", {"lib": "^2.0.0"})
    reg.add("app", "1.0.0", {"lib": "^1.0.0"})
    reg.add("lib", "1.0.0")
    reg.add("lib", "2.0.0")

    sol = solve(reg, {"app": "*", "lib": "^1.0.0"})
    assert sol == {"app": parse_version("1.0.0"), "lib": parse_version("1.0.0")}
