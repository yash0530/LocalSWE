import pytest

from vcsmerge import (
    MODE_EXECUTABLE,
    MODE_REGULAR,
    MODE_SYMLINK,
    Blob,
    Commit,
    CommitDAG,
    ConflictKind,
    detect_renames,
    merge_commits,
    merge_lines,
    merge_trees,
    myers_diff,
    similarity_score,
)


def _apply_ops(a: list[str], b: list[str], ops) -> list[str]:
    out = []
    pos_a = 0
    pos_b = 0
    for op in ops:
        assert op.a_start == pos_a
        assert op.b_start == pos_b
        if op.tag == "equal":
            assert a[op.a_start : op.a_end] == b[op.b_start : op.b_end]
            out.extend(a[op.a_start : op.a_end])
        elif op.tag == "delete":
            assert op.b_start == op.b_end
            assert op.a_end > op.a_start
        elif op.tag == "insert":
            assert op.a_start == op.a_end
            assert op.b_end > op.b_start
            out.extend(b[op.b_start : op.b_end])
        elif op.tag == "replace":
            assert op.a_end > op.a_start
            assert op.b_end > op.b_start
            out.extend(b[op.b_start : op.b_end])
        else:
            raise AssertionError(f"Unknown tag {op.tag}")
        pos_a = op.a_end
        pos_b = op.b_end
    assert pos_a == len(a)
    assert pos_b == len(b)
    return out


# ---------------------------------------------------------------------------
# Myers diff & diff3 line merge
# ---------------------------------------------------------------------------


def test_myers_diff_empty_and_identical():
    assert _apply_ops([], [], myers_diff([], [])) == []
    assert _apply_ops(["a", "b"], ["a", "b"], myers_diff(["a", "b"], ["a", "b"])) == ["a", "b"]
    ops = myers_diff([], ["x", "y"])
    assert _apply_ops([], ["x", "y"], ops) == ["x", "y"]
    ops = myers_diff(["x", "y"], [])
    assert _apply_ops(["x", "y"], [], ops) == []


def test_myers_diff_minimal_edits():
    a = list("ABCABBA")
    b = list("CBABAC")
    ops = myers_diff(a, b)
    assert _apply_ops(a, b, ops) == b
    # Edit distance (inserts + deletes) for ABCABBA -> CBABAC is 5.
    dist = sum((op.a_end - op.a_start) + (op.b_end - op.b_start) for op in ops if op.tag != "equal")
    assert dist == 5


def test_diff3_disjoint_hunks_clean():
    base = "l1\nl2\nl3\nl4\nl5\nl6\n"
    ours = "L1\nl2\nl3\nl4\nl5\nl6\n"
    theirs = "l1\nl2\nl3\nl4\nl5\nL6\n"
    res = merge_lines(base, ours, theirs)
    assert not res.has_conflict
    assert res.conflict_count == 0
    assert res.content == "L1\nl2\nl3\nl4\nl5\nL6\n"


def test_diff3_identical_concurrent_edits_clean():
    base = "a\nb\nc\n"
    ours = "a\nB_NEW\nc\n"
    theirs = "a\nB_NEW\nc\n"
    res = merge_lines(base, ours, theirs)
    assert not res.has_conflict
    assert res.content == "a\nB_NEW\nc\n"


def test_diff3_identical_insertions_no_duplication():
    base = "top\nmid\nbottom\n"
    ours = "top\nX\nmid\nbottom\n"
    theirs = "top\nX\nmid\nbottom\nY\n"
    res = merge_lines(base, ours, theirs)
    assert not res.has_conflict
    assert res.content == "top\nX\nmid\nbottom\nY\n"


def test_diff3_conflicting_insertions_same_spot():
    base = "a\nb\n"
    ours = "a\nOURS\nb\n"
    theirs = "a\nTHEIRS\nb\n"
    res = merge_lines(base, ours, theirs, ours_label="HEAD", base_label="ANC", theirs_label="feat")
    assert res.has_conflict
    assert res.conflict_count == 1
    assert res.content == (
        "a\n"
        "<<<<<<< HEAD\n"
        "OURS\n"
        "||||||| ANC\n"
        "=======\n"
        "THEIRS\n"
        ">>>>>>> feat\n"
        "b\n"
    )


def test_diff3_multiple_conflict_hunks_and_clean_between():
    base = "h1\nc1\nh2\nc2\nh3\nc3\nh4\n"
    ours = "O1\nc1\nO2\nc2\nh3\nc3\nO4\n"
    theirs = "T1\nc1\nh2\nc2\nT3\nc3\nT4\n"
    res = merge_lines(base, ours, theirs)
    assert res.has_conflict
    assert res.conflict_count == 2
    assert res.content == (
        "<<<<<<< ours\n"
        "O1\n"
        "||||||| base\n"
        "h1\n"
        "=======\n"
        "T1\n"
        ">>>>>>> theirs\n"
        "c1\n"
        "O2\n"
        "c2\n"
        "T3\n"
        "c3\n"
        "<<<<<<< ours\n"
        "O4\n"
        "||||||| base\n"
        "h4\n"
        "=======\n"
        "T4\n"
        ">>>>>>> theirs\n"
    )


def test_diff3_adjacent_edits_conflict():
    base = "a\nb\nc\n"
    ours = "a\nB\nc\n"
    theirs = "a\nb\nC\n"
    res = merge_lines(base, ours, theirs)
    assert res.has_conflict
    assert res.conflict_count == 1
    assert "<<<<<<< ours\nB\nc\n||||||| base\nb\nc\n=======\nb\nC\n>>>>>>> theirs\n" in res.content


def test_diff3_missing_trailing_newline_markers_at_col0():
    base = "hello"
    ours = "hello ours"
    theirs = "hello theirs"
    res = merge_lines(base, ours, theirs)
    assert res.has_conflict
    assert res.content == (
        "<<<<<<< ours\n"
        "hello ours\n"
        "||||||| base\n"
        "hello\n"
        "=======\n"
        "hello theirs\n"
        ">>>>>>> theirs\n"
    )


def test_diff3_delete_vs_modify_and_both_delete():
    base = "k1\ndel\nk2\n"
    ours = "k1\nk2\n"
    theirs = "k1\nk2\n"
    assert merge_lines(base, ours, theirs).content == "k1\nk2\n"

    res = merge_lines(base, "k1\nk2\n", "k1\nmod\nk2\n")
    assert res.has_conflict
    assert "<<<<<<< ours\n||||||| base\ndel\n=======\nmod\n>>>>>>> theirs\n" in res.content


# ---------------------------------------------------------------------------
# Commit DAG & LCA
# ---------------------------------------------------------------------------


def test_dag_validation_and_ancestry():
    dag = CommitDAG()
    dag.add_commit(Commit("r", (), {}))
    with pytest.raises(ValueError):
        dag.add_commit(Commit("r", (), {}))
    with pytest.raises(ValueError):
        dag.add_commit(Commit("bad", ("missing",), {}))
    with pytest.raises(KeyError):
        dag.get("nope")
    dag.add_commit(Commit("a", ("r",), {}))
    dag.add_commit(Commit("b", ("r",), {}))
    assert dag.is_ancestor("r", "a")
    assert not dag.is_ancestor("a", "b")
    assert dag.ancestors("a", include_self=False) == {"r"}


def test_dag_disjoint_histories():
    dag = CommitDAG()
    dag.add_commit(Commit("r1", (), {"a.txt": Blob(b"1\n")}))
    dag.add_commit(Commit("r2", (), {"b.txt": Blob(b"2\n")}))
    assert dag.lowest_common_ancestors("r1", "r2") == []
    res = merge_commits(dag, "r1", "r2")
    assert res.is_clean
    assert res.tree["a.txt"].content == b"1\n"
    assert res.tree["b.txt"].content == b"2\n"


def test_dag_fast_forward_both_directions():
    dag = CommitDAG()
    dag.add_commit(Commit("c0", (), {"f.txt": Blob(b"0\n")}))
    dag.add_commit(Commit("c1", ("c0",), {"f.txt": Blob(b"1\n")}))
    dag.add_commit(Commit("c2", ("c1",), {"f.txt": Blob(b"2\n")}))
    r1 = merge_commits(dag, "c0", "c2")
    r2 = merge_commits(dag, "c2", "c0")
    assert r1.is_clean and r1.tree == r2.tree
    assert r1.tree["f.txt"].content == b"2\n"


def test_dag_criss_cross_lcas():
    dag = CommitDAG()
    dag.add_commit(Commit("b0", (), {}))
    dag.add_commit(Commit("c1", ("b0",), {}))
    dag.add_commit(Commit("c2", ("b0",), {}))
    dag.add_commit(Commit("m1", ("c1", "c2"), {}))
    dag.add_commit(Commit("m2", ("c1", "c2"), {}))
    assert dag.lowest_common_ancestors("m1", "m2") == ["c1", "c2"]


# ---------------------------------------------------------------------------
# Recursive virtual merge base for criss-cross DAGs
# ---------------------------------------------------------------------------


def test_criss_cross_avoids_false_conflict():
    """Classic git merge-recursive test where ANY single LCA produces a false conflict."""
    dag = CommitDAG()
    b0 = {"app.py": Blob(b"header\nX\nmid\nW\nfooter\n")}
    c1 = {"app.py": Blob(b"header\nX1\nmid\nW\nfooter\n")}
    c2 = {"app.py": Blob(b"header\nX\nmid\nW2\nfooter\n")}
    # Virtual base V = merge(c1, c2, base=b0) is cleanly header\nX1\nmid\nW2\nfooter\n.
    # m1 further edits X1 -> X1_M1; m2 further edits W2 -> W2_M2.
    m1 = {"app.py": Blob(b"header\nX1_M1\nmid\nW2\nfooter\n")}
    m2 = {"app.py": Blob(b"header\nX1\nmid\nW2_M2\nfooter\n")}

    dag.add_commit(Commit("b0", (), b0))
    dag.add_commit(Commit("c1", ("b0",), c1))
    dag.add_commit(Commit("c2", ("b0",), c2))
    dag.add_commit(Commit("m1", ("c1", "c2"), m1))
    dag.add_commit(Commit("m2", ("c1", "c2"), m2))

    # Sanity check: naive single LCA fails for BOTH c1 and c2!
    assert not merge_trees(c1, m1, m2).is_clean
    assert not merge_trees(c2, m1, m2).is_clean

    res = merge_commits(dag, "m1", "m2")
    assert res.is_clean
    assert res.virtual_bases_used >= 1
    assert res.lcas == ["c1", "c2"]
    assert res.tree["app.py"].content == b"header\nX1_M1\nmid\nW2_M2\nfooter\n"

    # Symmetry check.
    res_rev = merge_commits(dag, "m2", "m1")
    assert res_rev.is_clean
    assert res_rev.tree == res.tree


def test_criss_cross_two_level_recursion():
    """2-level nested criss-cross: constructing virtual base of (m1, m2) itself has 2 LCAs!"""
    dag = CommitDAG()
    b0 = {"doc.txt": Blob(b"s1\n---\ns2\n---\ns3\n---\ns4\n")}
    a1 = {"doc.txt": Blob(b"s1\nA1\n---\ns2\n---\ns3\n---\ns4\n")}
    a2 = {"doc.txt": Blob(b"s1\nA2\n---\ns2\n---\ns3\n---\ns4\n")}
    b1 = {"doc.txt": Blob(b"s1\nA1\nA2\n---\ns2\nB1\n---\ns3\n---\ns4\n")}
    b2 = {"doc.txt": Blob(b"s1\nA1\nA2\n---\ns2\nB2\n---\ns3\n---\ns4\n")}
    m1 = {"doc.txt": Blob(b"s1\nA1\nA2\n---\ns2\nB1\nB2\n---\ns3\nM1\n---\ns4\n")}
    m2 = {"doc.txt": Blob(b"s1\nA1\nA2\n---\ns2\nB1\nB2\n---\ns3\n---\ns4\nM2\n")}

    dag.add_commit(Commit("b0", (), b0))
    dag.add_commit(Commit("a1", ("b0",), a1))
    dag.add_commit(Commit("a2", ("b0",), a2))
    dag.add_commit(Commit("b1", ("a1", "a2"), b1))
    dag.add_commit(Commit("b2", ("a1", "a2"), b2))
    dag.add_commit(Commit("m1", ("b1", "b2"), m1))
    dag.add_commit(Commit("m2", ("b1", "b2"), m2))

    res = merge_commits(dag, "m1", "m2")
    assert res.is_clean
    assert res.virtual_bases_used >= 2
    assert res.tree["doc.txt"].content == b"s1\nA1\nA2\n---\ns2\nB1\nB2\n---\ns3\nM1\n---\ns4\nM2\n"


def test_criss_cross_chained_three_stages():
    """Chained criss-cross DAG across 3 stages where final branches edit disjoint regions."""
    dag = CommitDAG()
    base = {"f.txt": Blob(b"L1\ngap\nL2\ngap\nL3\ngap\nL4\n")}
    dag.add_commit(Commit("root", (), base))

    s1a = {"f.txt": Blob(b"L1a\ngap\nL2\ngap\nL3\ngap\nL4\n")}
    s1b = {"f.txt": Blob(b"L1\ngap\nL2b\ngap\nL3\ngap\nL4\n")}
    dag.add_commit(Commit("s1a", ("root",), s1a))
    dag.add_commit(Commit("s1b", ("root",), s1b))

    s2a = {"f.txt": Blob(b"L1a\ngap\nL2b\ngap\nL3a\ngap\nL4\n")}
    s2b = {"f.txt": Blob(b"L1a\ngap\nL2b\ngap\nL3\ngap\nL4b\n")}
    dag.add_commit(Commit("s2a", ("s1a", "s1b"), s2a))
    dag.add_commit(Commit("s2b", ("s1a", "s1b"), s2b))

    final_a = {"f.txt": Blob(b"L1a\ngap\nL2b\ngap\nL3a\ngap\nL4b\nEND_A\n")}
    final_b = {"f.txt": Blob(b"START_B\nL1a\ngap\nL2b\ngap\nL3a\ngap\nL4b\n")}
    dag.add_commit(Commit("fa", ("s2a", "s2b"), final_a))
    dag.add_commit(Commit("fb", ("s2a", "s2b"), final_b))

    res = merge_commits(dag, "fa", "fb")
    assert res.is_clean
    assert res.virtual_bases_used >= 2
    assert res.tree["f.txt"].content == b"START_B\nL1a\ngap\nL2b\ngap\nL3a\ngap\nL4b\nEND_A\n"


def test_criss_cross_with_rename():
    dag = CommitDAG()
    b0 = {"old.py": Blob(b"def f():\n    a = 1\n    b = 2\n    c = 3\n    return a + b + c\n")}
    c1 = {"new.py": Blob(b"def f():\n    a = 10\n    b = 2\n    c = 3\n    return a + b + c\n")}
    c2 = {"old.py": Blob(b"def f():\n    a = 1\n    b = 2\n    c = 30\n    return a + b + c\n")}
    m1 = {"new.py": Blob(b"def f():\n    a = 10\n    b = 2\n    c = 30\n    return a + b + c\n# note\n")}
    m2 = {"final.py": Blob(b"def f():\n    a = 10\n    b = 2\n    c = 30\n    return a + b + c\n")}
    dag.add_commit(Commit("b0", (), b0))
    dag.add_commit(Commit("c1", ("b0",), c1))
    dag.add_commit(Commit("c2", ("b0",), c2))
    dag.add_commit(Commit("m1", ("c1", "c2"), m1))
    dag.add_commit(Commit("m2", ("c1", "c2"), m2))

    res = merge_commits(dag, "m1", "m2")
    assert res.is_clean
    assert "old.py" not in res.tree and "new.py" not in res.tree
    assert res.tree["final.py"].content == b"def f():\n    a = 10\n    b = 2\n    c = 30\n    return a + b + c\n# note\n"


def test_criss_cross_with_inner_conflict_resolved_identically():
    dag = CommitDAG()
    b0 = {"x.txt": Blob(b"head\nmid1\nVAL\nmid2\ntail\n")}
    c1 = {"x.txt": Blob(b"head\nmid1\nC1\nmid2\ntail\n")}
    c2 = {"x.txt": Blob(b"head\nmid1\nC2\nmid2\ntail\n")}
    m1 = {"x.txt": Blob(b"HEAD_M1\nmid1\nRESOLVED\nmid2\ntail\n")}
    m2 = {"x.txt": Blob(b"head\nmid1\nRESOLVED\nmid2\nTAIL_M2\n")}
    dag.add_commit(Commit("b0", (), b0))
    dag.add_commit(Commit("c1", ("b0",), c1))
    dag.add_commit(Commit("c2", ("b0",), c2))
    dag.add_commit(Commit("m1", ("c1", "c2"), m1))
    dag.add_commit(Commit("m2", ("c1", "c2"), m2))

    res = merge_commits(dag, "m1", "m2")
    assert res.is_clean
    assert res.tree["x.txt"].content == b"HEAD_M1\nmid1\nRESOLVED\nmid2\nTAIL_M2\n"


def test_three_lca_merge_base_folding():
    dag = CommitDAG()
    b0 = {"f.txt": Blob(b"0\ng\n1\ng\n2\ng\n3\ng\n4\n")}
    c1 = {"f.txt": Blob(b"A\ng\n1\ng\n2\ng\n3\ng\n4\n")}
    c2 = {"f.txt": Blob(b"0\ng\nB\ng\n2\ng\n3\ng\n4\n")}
    c3 = {"f.txt": Blob(b"0\ng\n1\ng\nC\ng\n3\ng\n4\n")}
    m1 = {"f.txt": Blob(b"A\ng\nB\ng\nC\ng\nM1\ng\n4\n")}
    m2 = {"f.txt": Blob(b"A\ng\nB\ng\nC\ng\n3\ng\nM2\n")}
    dag.add_commit(Commit("b0", (), b0))
    dag.add_commit(Commit("c1", ("b0",), c1))
    dag.add_commit(Commit("c2", ("b0",), c2))
    dag.add_commit(Commit("c3", ("b0",), c3))
    dag.add_commit(Commit("m1", ("c1", "c2", "c3"), m1))
    dag.add_commit(Commit("m2", ("c1", "c2", "c3"), m2))
    assert dag.lowest_common_ancestors("m1", "m2") == ["c1", "c2", "c3"]
    res = merge_commits(dag, "m1", "m2")
    assert res.is_clean
    assert res.virtual_bases_used >= 2
    assert res.tree["f.txt"].content == b"A\ng\nB\ng\nC\ng\nM1\ng\nM2\n"


# ---------------------------------------------------------------------------
# Rename detection & rename conflicts
# ---------------------------------------------------------------------------


def test_similarity_score_bounds():
    assert similarity_score(b"", b"") == 1.0
    assert similarity_score(b"abc", b"") == 0.0
    assert similarity_score(b"abc", b"abc") == 1.0
    a = b"line1\nline2\nline3\nline4\nline5\nline6\nline7\nline8\n"
    b = b"line1\nline2\nline3\nline4_mod\nline5\nline6\nline7\nline8\n"
    assert similarity_score(a, b) > 0.75
    assert similarity_score(b"aaaaaaaa\n", b"zzzzzzzz\n") < 0.2


def test_detect_renames_exact_basename_tiebreak():
    content = b"shared module contents\nline two\n"
    base = {"dir_a/foo.py": Blob(content), "dir_a/bar.py": Blob(content)}
    target = {"dir_b/bar.py": Blob(content), "dir_b/foo.py": Blob(content)}
    renames = detect_renames(base, target)
    assert renames == {
        "dir_a/foo.py": "dir_b/foo.py",
        "dir_a/bar.py": "dir_b/bar.py",
    }


def test_nested_rename_and_modify_clean_merge():
    orig = (
        b"line1\n"
        b"line2\n"
        b"line3\n"
        b"line4\n"
        b"line5\n"
        b"line6\n"
        b"line7\n"
        b"line8\n"
    )
    moved_and_edited = (
        b"LINE1\n"
        b"line2\n"
        b"line3\n"
        b"line4\n"
        b"line5\n"
        b"line6\n"
        b"line7\n"
        b"line8\n"
    )
    theirs_edited = (
        b"line1\n"
        b"line2\n"
        b"line3\n"
        b"line4\n"
        b"line5\n"
        b"line6\n"
        b"line7\n"
        b"LINE8\n"
    )
    base = {"pkg/old/mod.py": Blob(orig)}
    ours = {"pkg/new/deep/mod_v2.py": Blob(moved_and_edited)}
    theirs = {"pkg/old/mod.py": Blob(theirs_edited)}
    res = merge_trees(base, ours, theirs)
    assert res.is_clean
    assert "pkg/old/mod.py" not in res.tree
    assert res.renames_ours == {"pkg/old/mod.py": "pkg/new/deep/mod_v2.py"}
    expected = (
        b"LINE1\n"
        b"line2\n"
        b"line3\n"
        b"line4\n"
        b"line5\n"
        b"line6\n"
        b"line7\n"
        b"LINE8\n"
    )
    assert res.tree["pkg/new/deep/mod_v2.py"].content == expected

    # Symmetry check.
    rev = merge_trees(base, theirs, ours)
    assert rev.is_clean
    assert rev.tree == res.tree


def test_both_rename_same_destination_and_edit_disjoint():
    orig = b"a\nb\nc\nd\ne\nf\ng\n"
    o_mod = b"A\nb\nc\nd\ne\nf\ng\n"
    t_mod = b"a\nb\nc\nd\ne\nf\nG\n"
    res = merge_trees(
        {"old.txt": Blob(orig)},
        {"new.txt": Blob(o_mod)},
        {"new.txt": Blob(t_mod)},
    )
    assert res.is_clean
    assert "old.txt" not in res.tree
    assert res.tree["new.txt"].content == b"A\nb\nc\nd\ne\nf\nG\n"


def test_rename_rename_conflict_retains_both():
    orig = b"unique file content 1\nunique file content 2\nunique file content 3\n"
    res = merge_trees(
        {"src.txt": Blob(orig)},
        {"ours_dst.txt": Blob(orig)},
        {"theirs_dst.txt": Blob(orig)},
    )
    assert not res.is_clean
    assert any(c.kind == ConflictKind.RENAME_RENAME for c in res.conflicts)
    assert "src.txt" not in res.tree
    assert res.tree["ours_dst.txt"].content == orig
    assert res.tree["theirs_dst.txt"].content == orig


def test_rename_delete_conflict():
    orig = b"data line 1\ndata line 2\ndata line 3\n"
    res = merge_trees(
        {"orig.txt": Blob(orig)},
        {"moved.txt": Blob(orig)},
        {},
    )
    assert not res.is_clean
    assert any(c.kind == ConflictKind.RENAME_DELETE for c in res.conflicts)
    assert "orig.txt" not in res.tree
    assert res.tree["moved.txt"].content == orig


def test_rename_add_collision_conflict():
    orig = b"alpha\nbeta\ngamma\ndelta\n"
    other = b"completely unrelated\ncontent here\n"
    res = merge_trees(
        {"old.txt": Blob(orig)},
        {"target.txt": Blob(orig)},
        {"target.txt": Blob(other)},
    )
    assert not res.is_clean
    assert any(c.kind == ConflictKind.RENAME_ADD for c in res.conflicts)
    assert "target.txt" in res.tree


def test_rename_rename_two_to_one_conflict():
    a = b"file A line 1\nfile A line 2\nfile A line 3\n"
    b = b"file B line 1\nfile B line 2\nfile B line 3\n"
    res = merge_trees(
        {"a.txt": Blob(a), "b.txt": Blob(b)},
        {"same.txt": Blob(a), "b.txt": Blob(b)},
        {"a.txt": Blob(a), "same.txt": Blob(b)},
    )
    assert not res.is_clean
    assert any(c.kind == ConflictKind.RENAME_ADD for c in res.conflicts)
    assert "same.txt" in res.tree


# ---------------------------------------------------------------------------
# D/F, binary, mode, symlink, add/add conflicts
# ---------------------------------------------------------------------------


def test_directory_file_conflict_and_valid_posix_tree():
    res = merge_trees(
        {},
        {"foo": Blob(b"I am a file\n")},
        {"foo/bar.txt": Blob(b"I am inside a dir\n")},
    )
    assert not res.is_clean
    assert any(c.kind == ConflictKind.DIRECTORY_FILE and c.path == "foo" for c in res.conflicts)
    assert "foo/bar.txt" in res.tree
    assert "foo~file" in res.tree
    assert res.tree["foo~file"].content == b"I am a file\n"
    # Verify invariant: no key is a directory prefix of another key.
    keys = set(res.tree)
    for k in keys:
        parts = k.split("/")
        for i in range(1, len(parts)):
            assert "/".join(parts[:i]) not in keys


def test_df_clean_when_old_file_deleted_unchanged():
    res = merge_trees(
        {"foo": Blob(b"old\n")},
        {"foo/child.txt": Blob(b"new\n")},
        {"foo": Blob(b"old\n")},
    )
    assert res.is_clean
    assert res.tree == {"foo/child.txt": Blob(b"new\n")}


def test_binary_conflict_no_markers():
    base = {"img.bin": Blob(b"\x89PNG\x00\x01\x02")}
    ours = {"img.bin": Blob(b"\x89PNG\x00\xAA\xBB")}
    theirs = {"img.bin": Blob(b"\x89PNG\x00\xCC\xDD")}
    res = merge_trees(base, ours, theirs)
    assert not res.is_clean
    assert any(c.kind == ConflictKind.BINARY for c in res.conflicts)
    assert b"<<<<<<" not in res.tree["img.bin"].content
    assert res.tree["img.bin"].content == ours["img.bin"].content


def test_independent_content_and_mode_merge_clean():
    base = {"run.sh": Blob(b"echo v1\n", MODE_REGULAR)}
    ours = {"run.sh": Blob(b"echo v2\n", MODE_REGULAR)}
    theirs = {"run.sh": Blob(b"echo v1\n", MODE_EXECUTABLE)}
    res = merge_trees(base, ours, theirs)
    assert res.is_clean
    assert res.tree["run.sh"] == Blob(b"echo v2\n", MODE_EXECUTABLE)


def test_mode_conflict_and_symlink_conflict():
    res = merge_trees(
        {"link": Blob(b"old\n", MODE_REGULAR)},
        {"link": Blob(b"target", MODE_SYMLINK)},
        {"link": Blob(b"new\n", MODE_EXECUTABLE)},
    )
    assert not res.is_clean
    assert any(c.kind == ConflictKind.MODE for c in res.conflicts)


def test_add_add_text_conflict_diff3_and_clean_identical():
    r_clean = merge_trees({}, {"new.txt": Blob(b"same\n")}, {"new.txt": Blob(b"same\n")})
    assert r_clean.is_clean
    assert r_clean.tree["new.txt"].content == b"same\n"

    r_conf = merge_trees({}, {"new.txt": Blob(b"o\n")}, {"new.txt": Blob(b"t\n")})
    assert not r_conf.is_clean
    assert any(c.kind == ConflictKind.ADD_ADD for c in r_conf.conflicts)
    assert r_conf.tree["new.txt"].content == (
        b"<<<<<<< ours\n"
        b"o\n"
        b"||||||| base\n"
        b"=======\n"
        b"t\n"
        b">>>>>>> theirs\n"
    )


# ---------------------------------------------------------------------------
# Algebraic laws: idempotence & symmetry
# ---------------------------------------------------------------------------


def test_idempotence_law():
    base = {"a.txt": Blob(b"1\n2\n3\n"), "b.bin": Blob(b"\x00\x01")}
    state = {"a_ren.txt": Blob(b"1\nTWO\n3\n", MODE_EXECUTABLE), "c.txt": Blob(b"new\n")}
    res = merge_trees(base, state, state)
    assert res.is_clean
    assert res.tree == state


def test_symmetry_law_across_clean_merges():
    cases = [
        (
            {"a.txt": Blob(b"1\n2\n3\n4\n5\n")},
            {"a.txt": Blob(b"ONE\n2\n3\n4\n5\n"), "x.txt": Blob(b"x\n")},
            {"a.txt": Blob(b"1\n2\n3\n4\nFIVE\n"), "y.txt": Blob(b"y\n")},
        ),
        (
            {"m.py": Blob(b"l1\nl2\nl3\nl4\nl5\nl6\n", MODE_REGULAR)},
            {"pkg/m.py": Blob(b"L1\nl2\nl3\nl4\nl5\nl6\n", MODE_REGULAR)},
            {"m.py": Blob(b"l1\nl2\nl3\nl4\nl5\nL6\n", MODE_EXECUTABLE)},
        ),
    ]
    for base, ours, theirs in cases:
        r1 = merge_trees(base, ours, theirs)
        r2 = merge_trees(base, theirs, ours)
        assert r1.is_clean and r2.is_clean
        assert r1.tree == r2.tree
