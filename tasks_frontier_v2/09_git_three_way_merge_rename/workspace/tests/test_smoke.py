from vcsmerge import Blob, Commit, CommitDAG, ConflictKind, merge_commits, merge_lines, merge_trees


def test_clean_non_conflicting_tree_merge():
    base = {
        "a.txt": Blob(b"alpha\n"),
        "b.txt": Blob(b"beta\n"),
    }
    ours = {
        "a.txt": Blob(b"ALPHA\n"),
        "b.txt": Blob(b"beta\n"),
    }
    theirs = {
        "a.txt": Blob(b"alpha\n"),
        "b.txt": Blob(b"BETA\n"),
    }
    res = merge_trees(base, ours, theirs)
    assert res.is_clean
    assert res.tree["a.txt"].content == b"ALPHA\n"
    assert res.tree["b.txt"].content == b"BETA\n"


def test_simple_conflict_diff3_markers():
    res = merge_lines("line\n", "ours_line\n", "theirs_line\n")
    assert res.has_conflict
    assert res.conflict_count == 1
    assert res.content == (
        "<<<<<<< ours\n"
        "ours_line\n"
        "||||||| base\n"
        "line\n"
        "=======\n"
        "theirs_line\n"
        ">>>>>>> theirs\n"
    )


def test_simple_commit_dag_merge():
    dag = CommitDAG()
    dag.add_commit(Commit("c0", (), {"f.txt": Blob(b"v0\n")}))
    dag.add_commit(Commit("c1", ("c0",), {"f.txt": Blob(b"v1\n"), "o.txt": Blob(b"o\n")}))
    dag.add_commit(Commit("c2", ("c0",), {"f.txt": Blob(b"v0\n"), "t.txt": Blob(b"t\n")}))
    res = merge_commits(dag, "c1", "c2")
    assert res.is_clean
    assert res.tree["f.txt"].content == b"v1\n"
    assert res.tree["o.txt"].content == b"o\n"
    assert res.tree["t.txt"].content == b"t\n"


def test_modify_delete_conflict():
    base = {"f.txt": Blob(b"base\n")}
    ours = {"f.txt": Blob(b"modified\n")}
    theirs = {}
    res = merge_trees(base, ours, theirs)
    assert not res.is_clean
    assert any(c.kind == ConflictKind.MODIFY_DELETE for c in res.conflicts)
