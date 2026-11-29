"""Workspace file operations cannot escape the workspace: traversal, symlinks (anywhere in the path), special files."""
import os

import pytest

from semechka_workhost.paths import PathError, Workspace, create_ws_dir, split_rel


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    secret = tmp_path / "secret.key"
    secret.write_text("TOP-SECRET")
    p = create_ws_dir(root, "inst", "w1")
    return Workspace(p), secret


@pytest.mark.parametrize("bad", ["../x", "a/../../x", "/etc/passwd", "a\x00b", "", "..", "x/" + "y" * 300])
def test_split_rel_rejects_traversal_and_junk(bad):
    with pytest.raises(PathError):
        split_rel(bad)


def test_split_rel_accepts_work_prefix():
    assert split_rel("/work/a/b.txt") == ["a", "b.txt"]
    assert split_rel("./a//b") == ["a", "b"]
    assert split_rel("/work", allow_root=True) == []


def test_write_read_tree_move_delete(ws):
    w, _ = ws
    out = w.write("src/app.py", b"print(1)\n")
    assert out["size"] == 9 and len(out["sha256"]) == 64
    assert w.read("src/app.py", 100) == (b"print(1)\n", 9, False)
    assert w.read("src/app.py", 3) == (b"pri", 9, True)
    entries, trunc = w.tree("", depth=3)
    assert {e["path"] for e in entries} == {"src", "src/app.py"} and not trunc
    w.move("src/app.py", "lib/app.py")
    with pytest.raises(PathError) as e:
        w.read("src/app.py", 10)
    assert e.value.status == 404
    w.write("lib/b.txt", b"x")
    with pytest.raises(PathError) as e:
        w.move("lib/b.txt", "lib/app.py")
    assert e.value.code == "conflict"
    assert w.delete("lib")["kind"] == "dir"
    assert w.tree("")[0] == [{"path": "src", "kind": "dir", "size": 0, "mtime": pytest.approx(os.stat(w.root / "src").st_mtime)}]


def test_symlink_final_component_is_never_followed(ws):
    w, secret = ws
    os.symlink(secret, w.root / "link")
    with pytest.raises(PathError):
        w.read("link", 100)
    with pytest.raises(PathError) as e:
        w.write("link", b"overwrite")
    assert e.value.code == "conflict"
    assert secret.read_text() == "TOP-SECRET"
    assert w.delete("link")["kind"] == "file"            # removes the link itself
    assert secret.exists()


def test_symlinked_directory_in_the_middle_is_refused(ws, tmp_path):
    w, secret = ws
    os.symlink(tmp_path, w.root / "up")
    for op in (lambda: w.read("up/secret.key", 100), lambda: w.write("up/new.txt", b"x"), lambda: w.tree("up"),
               lambda: w.delete("up/secret.key"), lambda: w.move("up/secret.key", "stolen")):
        with pytest.raises(PathError):
            op()
    assert secret.read_text() == "TOP-SECRET" and not (tmp_path / "new.txt").exists()
    names = {e["path"] for e in w.tree("", depth=5)[0]}
    assert "up" not in names                               # symlinks are not listed


def test_fifo_and_devices_are_not_read(ws):
    w, _ = ws
    os.mkfifo(w.root / "pipe")
    with pytest.raises(PathError):
        w.read("pipe", 10)                                  # O_NONBLOCK: does not hang


def test_usage_counts_blocks_and_ignores_symlink_targets(ws, tmp_path):
    w, _ = ws
    big = tmp_path / "big"
    big.write_bytes(b"x" * 1_000_000)
    os.symlink(big, w.root / "big-link")
    w.write("a.bin", b"y" * 200_000)
    assert 200_000 <= w.usage_bytes() < 400_000


def test_remove_all(ws):
    w, _ = ws
    w.write("x/y/z.txt", b"1")
    w.remove_all()
    assert not w.root.exists()
