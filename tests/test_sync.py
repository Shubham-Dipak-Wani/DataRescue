"""WorkspaceSync: atomic snapshots over content-addressed objects, verified pulls, durable backups (audit P1-6, P1-7)."""
import os
import pytest
from datarescue.warehouse.sync import WorkspaceSync, SyncConflict, IntegrityError
from fake_gcs import Client


def write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text)


def read(root, rel):
    return open(os.path.join(root, rel)).read()


def test_roundtrip_noop_pull_and_removed_files(tmp_path):
    c = Client()
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    write(a, "warehouse.duckdb", "v1"); write(a, "repo/steps/01_x.sql", "select 1"); write(a, "docs/old.md", "gone soon")
    sa, sb = WorkspaceSync("bkt", c), WorkspaceSync("bkt", c)
    assert sa.push("ws1", a) == 3
    assert sb.pull("ws1", b) and read(b, "repo/steps/01_x.sql") == "select 1"
    assert not sb.pull("ws1", b)
    os.remove(os.path.join(a, "docs/old.md")); write(a, "warehouse.duckdb", "v2")
    assert sa.push("ws1", a) == 1
    assert sb.pull("ws1", b) and read(b, "warehouse.duckdb") == "v2" and not os.path.exists(os.path.join(b, "docs/old.md"))


def test_failure_mid_publish_leaves_readers_on_the_complete_old_snapshot(tmp_path):
    c = Client()
    a, r = str(tmp_path / "a"), str(tmp_path / "reader")
    write(a, "warehouse.duckdb", "old-db"); write(a, "repo/steps/01_x.sql", "old-sql")
    w = WorkspaceSync("bkt", c)
    w.push("ws1", a)
    write(a, "warehouse.duckdb", "new-db"); write(a, "repo/steps/01_x.sql", "new-sql")
    c.bk.fail_on = "workspaces/ws1/manifest.json"            # contents upload, then the commit fails
    with pytest.raises(SyncConflict):
        w.push("ws1", a)
    c.bk.fail_on = None
    WorkspaceSync("bkt", c).pull("ws1", r)
    assert (read(r, "warehouse.duckdb"), read(r, "repo/steps/01_x.sql")) == ("old-db", "old-sql")    # never a mixture


def test_concurrent_writers_cannot_both_commit(tmp_path):
    c = Client()
    seed, a, b, r = (str(tmp_path / n) for n in ("seed", "a", "b", "r"))
    write(seed, "warehouse.duckdb", "v0"); write(seed, "repo/steps/01_x.sql", "s0")
    WorkspaceSync("bkt", c).push("ws1", seed)
    WorkspaceSync("bkt", c).pull("ws1", a); WorkspaceSync("bkt", c).pull("ws1", b)
    write(a, "warehouse.duckdb", "A"); write(a, "repo/steps/01_x.sql", "sA")
    write(b, "warehouse.duckdb", "B"); write(b, "repo/steps/01_x.sql", "sB")
    WorkspaceSync("bkt", c).push("ws1", a)
    with pytest.raises(SyncConflict):
        WorkspaceSync("bkt", c).push("ws1", b)
    WorkspaceSync("bkt", c).pull("ws1", r)
    assert (read(r, "warehouse.duckdb"), read(r, "repo/steps/01_x.sql")) == ("A", "sA")


def test_corrupted_content_is_detected_and_local_copy_kept(tmp_path):
    c = Client()
    a, r = str(tmp_path / "a"), str(tmp_path / "r")
    write(a, "warehouse.duckdb", "good")
    WorkspaceSync("bkt", c).push("ws1", a)
    write(r, "warehouse.duckdb", "previous local copy")
    key = next(k for k in c.bk.objs if k.startswith("cas/"))
    c.bk.objs[key] = (b"tampered", c.bk.objs[key][1])
    with pytest.raises(IntegrityError):
        WorkspaceSync("bkt", c).pull("ws1", r)
    assert read(r, "warehouse.duckdb") == "previous local copy"


def test_backups_are_immutable_and_restore_exactly(tmp_path):
    c = Client()
    src, dst = str(tmp_path / "src"), str(tmp_path / "dst")
    write(src, "warehouse.duckdb", "before"); write(src, "repo/steps/01_x.sql", "select old")
    s = WorkspaceSync("bkt", c)
    ref = s.backup("inc-1-before", src)
    with pytest.raises(Exception):
        s.backup("inc-1-before", src)                        # create-only
    import shutil; shutil.rmtree(src)                        # local files discarded
    s.restore(ref, dst)
    assert read(dst, "repo/steps/01_x.sql") == "select old" and read(dst, "warehouse.duckdb") == "before"


def test_disabled_without_bucket(tmp_path):
    s = WorkspaceSync("")
    assert not s.enabled and s.pull("x", str(tmp_path)) is False and s.push("x", str(tmp_path)) == 0
    assert s.backup("b", str(tmp_path))["kind"] == "local"
