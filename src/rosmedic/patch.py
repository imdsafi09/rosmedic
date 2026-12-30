"""Changing files safely: exact edits, a backup of every file, all or nothing, and undo."""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path

from .model import Edit
from .workspace import Workspace


class PatchError(Exception):
    pass


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plan(edits: list[Edit], ws: Workspace) -> dict[Path, tuple[bytes, bytes]]:
    """Work out the new content of every file, or raise.  Writes nothing."""
    out: dict[Path, tuple[bytes, bytes]] = {}
    if not edits:
        raise PatchError("this fix changes no file")
    for edit in edits:
        path = Path(edit.path)
        path = path if path.is_absolute() else (ws.root or Path.cwd()) / path
        if path.is_symlink():
            path = path.resolve()
        if not ws.owns(path):
            raise PatchError(f"{path} is not a source file of this workspace")
        try:
            before = out[path][0] if path in out else path.read_bytes()
        except OSError as err:
            raise PatchError(f"cannot read {path}: {err.strerror}") from err
        now = out[path][1] if path in out else before
        crlf = b"\r\n" in before
        old, new = (t.replace("\r\n", "\n") for t in (edit.old, edit.new))
        if crlf:
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        if not old:
            raise PatchError(f"empty search text for {path}")
        hits = now.count(old.encode())
        if hits != 1:
            raise PatchError(f"{ws.short(path)}: the text to replace occurs {hits} times, expected once")
        out[path] = (before, now.replace(old.encode(), new.encode()))
    return {p: v for p, v in out.items() if v[0] != v[1]}


def diff(changes: dict[Path, tuple[bytes, bytes]], ws: Workspace) -> str:
    parts = []
    for path, (before, after) in changes.items():
        name = ws.short(path)
        a, b = (t.decode("utf-8", "replace").splitlines(keepends=True) for t in (before, after))
        for line in difflib.unified_diff(a, b, f"a/{name}", f"b/{name}"):
            parts.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(parts)


def write_atomic(path: Path, data: bytes) -> None:
    info = path.stat() if path.exists() else None
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if info is not None:
            os.chmod(temp, info.st_mode & 0o7777)
            if hasattr(os, "chown"):
                try:
                    os.chown(temp, info.st_uid, info.st_gid)
                except PermissionError:
                    pass
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


class Journal:
    """Every applied fix, with the original files, in <workspace>/.rosmedic/history."""

    def __init__(self, ws: Workspace):
        if ws.root is None:
            raise PatchError("no workspace: fixes need a colcon workspace (use --workspace)")
        self.ws = ws
        self.base = ws.root / ".rosmedic" / "history"

    def apply(self, edits: list[Edit], title: str, finding: str) -> str:
        changes = plan(edits, self.ws)
        if not changes:
            raise PatchError("the files already contain this change")
        self.base.mkdir(parents=True, exist_ok=True)
        (self.base.parent / "COLCON_IGNORE").touch()
        (self.base.parent / ".gitignore").write_text("*\n")
        number = max((int(p.name) for p in self.base.iterdir() if p.name.isdigit()), default=0) + 1
        folder = self.base / f"{number:04d}"
        folder.mkdir()
        files = []
        for i, (path, (before, after)) in enumerate(changes.items()):
            (folder / f"{i}.orig").write_bytes(before)
            files.append({"path": str(path), "backup": f"{i}.orig", "before": digest(before), "after": digest(after)})
        (folder / "change.diff").write_text(diff(changes, self.ws), encoding="utf-8")
        record = {"id": folder.name, "title": title, "finding": finding, "time": time.time(), "state": "applying", "files": files}
        self._save(folder, record)  # written first, so an interrupted run can still be undone
        done = []
        try:
            for path, (before, after) in changes.items():
                if path.read_bytes() != before:
                    raise PatchError(f"{path} changed while the fix was being applied")
                write_atomic(path, after)
                done.append((path, before))
        except BaseException:
            for path, before in done:
                write_atomic(path, before)
            record["state"] = "undone"
            self._save(folder, record)
            raise
        record["state"] = "applied"
        self._save(folder, record)
        return folder.name

    def undo(self, number: str, force: bool = False) -> list[str]:
        folder = self.base / f"{int(number):04d}"
        try:
            record = json.loads((folder / "record.json").read_text(encoding="utf-8"))
        except OSError as err:
            raise PatchError(f"no fix number {number} in the history") from err
        if record["state"] == "undone":
            raise PatchError(f"fix {number} is already undone")
        todo = []
        for item in record["files"]:
            path, original = Path(item["path"]), (folder / item["backup"]).read_bytes()
            now = digest(path.read_bytes()) if path.exists() else ""
            if now not in (item["after"], item["before"]) and not force:
                raise PatchError(f"{path} was edited after this fix; use --force to overwrite those edits")
            if digest(original) != item["before"]:
                raise PatchError(f"the backup of {path} is damaged")
            todo.append((path, original))
        for path, original in todo:
            write_atomic(path, original)
        record["state"] = "undone"
        self._save(folder, record)
        return [str(p) for p, _ in todo]

    def note(self, number: str, **values) -> None:
        folder = self.base / number
        record = json.loads((folder / "record.json").read_text(encoding="utf-8"))
        record.update(values)
        self._save(folder, record)

    def records(self) -> list[dict]:
        if not self.base.is_dir():
            return []
        return [json.loads((p / "record.json").read_text(encoding="utf-8")) for p in sorted(self.base.iterdir()) if (p / "record.json").exists()]

    @staticmethod
    def _save(folder: Path, record: dict) -> None:
        write_atomic(folder / "record.json", json.dumps(record, indent=1).encode())
