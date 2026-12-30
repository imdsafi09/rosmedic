"""Files are changed exactly, all or nothing, and can always be put back."""
import os

import pytest

from rosmedic import patch
from rosmedic.model import Edit
from rosmedic.patch import Journal, PatchError, plan
from rosmedic.workspace import Workspace


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "src/a").mkdir(parents=True)
    (tmp_path / "install/a").mkdir(parents=True)
    (tmp_path / "src/a/package.xml").write_text("<package><name>a</name></package>")
    (tmp_path / "src/a/x.py").write_bytes(b"one = 1\ntwo = 2\n")
    (tmp_path / "src/a/y.yaml").write_bytes(b"k: 1\r\nm: 2\r\n")
    (tmp_path / "install/a/x.py").write_text("one = 1\n")
    return Workspace(tmp_path, "jazzy")


def edit(ws, name, old, new):
    return Edit(str(ws.root / name), old, new)


def test_apply_and_undo_restore_every_byte(ws):
    x, y = ws.root / "src/a/x.py", ws.root / "src/a/y.yaml"
    before = x.read_bytes(), y.read_bytes()
    journal = Journal(ws)
    number = journal.apply([edit(ws, "src/a/x.py", "two = 2", "two = 3"), edit(ws, "src/a/y.yaml", "k: 1\nm: 2", "k: 1.0\nm: 2")], "t", "f")
    assert x.read_bytes() == b"one = 1\ntwo = 3\n" and y.read_bytes() == b"k: 1.0\r\nm: 2\r\n"  # Windows line ends survive
    journal.undo(number)
    assert (x.read_bytes(), y.read_bytes()) == before
    with pytest.raises(PatchError, match="already undone"):
        journal.undo(number)


@pytest.mark.parametrize("name,old,words", [
    ("src/a/x.py", "missing", "0 times"), ("src/a/x.py", " = ", "2 times"), ("src/a/x.py", "", "empty"), ("install/a/x.py", "one", "not a source file"),
    ("../outside.py", "x", "not a source file"), ("src/a/none.py", "x", "cannot read")])
def test_unsafe_edits_are_refused(ws, name, old, words):
    with pytest.raises(PatchError, match=words):
        plan([edit(ws, name, old, "new")], ws)


def test_links_out_of_the_workspace_are_refused(ws, tmp_path_factory):
    outside = tmp_path_factory.mktemp("out") / "secret.py"
    outside.write_text("a = 1\n")
    try:
        os.symlink(outside, ws.root / "src/a/link.py")
    except OSError:
        pytest.skip("no symlinks here")
    with pytest.raises(PatchError, match="not a source file"):
        plan([edit(ws, "src/a/link.py", "a = 1", "a = 2")], ws)


def test_failure_half_way_leaves_nothing_changed(ws, monkeypatch):
    real, calls = patch.write_atomic, []

    def failing(path, data):
        if path.suffix in (".py", ".yaml"):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("disk full")
        real(path, data)

    monkeypatch.setattr(patch, "write_atomic", failing)
    with pytest.raises(OSError):
        Journal(ws).apply([edit(ws, "src/a/x.py", "one = 1", "one = 9"), edit(ws, "src/a/y.yaml", "k: 1", "k: 9")], "t", "f")
    assert (ws.root / "src/a/x.py").read_bytes() == b"one = 1\ntwo = 2\n" and (ws.root / "src/a/y.yaml").read_bytes() == b"k: 1\r\nm: 2\r\n"


def test_undo_keeps_later_edits_by_the_user(ws):
    journal = Journal(ws)
    number = journal.apply([edit(ws, "src/a/x.py", "one = 1", "one = 5")], "t", "f")
    (ws.root / "src/a/x.py").write_text("my own work\n")
    with pytest.raises(PatchError, match="edited after this fix"):
        journal.undo(number)
    assert (ws.root / "src/a/x.py").read_text() == "my own work\n"
    journal.undo(number, force=True)
    assert (ws.root / "src/a/x.py").read_bytes() == b"one = 1\ntwo = 2\n"


@pytest.mark.skipif(os.name == "nt", reason="Linux file modes")
def test_file_mode_is_kept(ws):
    path = ws.root / "src/a/x.py"
    path.chmod(0o755)
    Journal(ws).apply([edit(ws, "src/a/x.py", "one = 1", "one = 5")], "t", "f")
    assert path.stat().st_mode & 0o777 == 0o755
