"""What every rule uses: registration, context, and building exact edits."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..model import Confidence, Edit, Event, Evidence, Finding, Fix, Risk
from ..reader import Reader
from ..workspace import Workspace, read


@dataclass
class Rule:
    id: str
    summary: str
    phase: str
    pattern: re.Pattern
    kinds: tuple[str, ...]
    run: Callable


RULES: list[Rule] = []


def rule(id: str, summary: str, phase: str, pattern: str, kinds: tuple[str, ...] = (), flags=re.S):
    """Register a rule.  The function gets (ctx, event, match) and returns a Finding or None."""
    def add(fn):
        RULES.append(Rule(id, summary, phase, re.compile(pattern, flags), kinds, fn))
        return fn
    return add


@dataclass
class Context:
    log: Reader
    ws: Workspace
    command: str = ""
    cache: dict = field(default_factory=dict)

    def finding(self, rule_id: str, event: Event, title: str, cause: str, confidence=Confidence.LIKELY, key="", **more) -> Finding:
        phase = next((r.phase for r in RULES if r.id == rule_id), "run")
        text = "\n".join(event.text.strip("\n").split("\n")[:12])
        return Finding(rule_id, title, cause, confidence, event.severity, key, more.pop("phase", phase),
                       [Evidence("log", text, event.source, event.line)], events=[event.index], count=event.count,
                       stamp=event.stamp, **more)

    def launch_files(self) -> list[Path]:
        return self.ws.files(suffixes=(".launch.py", ".launch.xml", ".launch.yaml", ".launch", "_launch.py"))


def squeeze(text: str) -> str:
    """CMake wraps its messages; put them back on one line."""
    return re.sub(r"\s+", " ", text)


def file_evidence(ws: Workspace, path: Path, line: int, note: str = "") -> Evidence:
    text = (read(path) or "").split("\n")
    shown = text[line - 1].strip() if 0 < line <= len(text) else ""
    return Evidence("file", note + (": " if note and shown else "") + shown, ws.short(path), line)


def manual(title: str, *commands: str, why: str = "") -> Fix:
    return Fix(title, Risk.MANUAL, commands=list(commands), why=why, needs_build=False)


class Draft:
    """Build up changes in memory, then turn each changed file into one exact edit."""

    def __init__(self, ws: Workspace):
        self.ws, self.before, self.now = ws, {}, {}

    def text(self, path: Path) -> str:
        if path not in self.now:
            raw = read(path)
            if raw is None:
                raise ValueError(f"cannot read {path}")
            self.before[path] = self.now[path] = raw.replace("\r\n", "\n")
        return self.now[path]

    def set(self, path: Path, new: str) -> None:
        self.text(path)
        self.now[path] = new

    def replace_word(self, path: Path, line: int, old: str, new: str) -> bool:
        """Replace one word on one line, when it is there exactly once."""
        lines = self.text(path).split("\n")
        if not 0 < line <= len(lines):
            return False
        changed, hits = re.subn(rf"(?<![\w]){re.escape(old)}(?![\w])", lambda _: new, lines[line - 1])
        if hits != 1:
            return False
        lines[line - 1] = changed
        self.set(path, "\n".join(lines))
        return True

    def edits(self) -> list[Edit]:
        out = []
        for path, after in self.now.items():
            before = self.before[path]
            if before == after:
                continue
            a, b = before.split("\n"), after.split("\n")
            top = 0
            while top < min(len(a), len(b)) and a[top] == b[top]:
                top += 1
            end = 0
            while end < min(len(a), len(b)) - top and a[-1 - end] == b[-1 - end]:
                end += 1
            while True:  # widen until the old text is not empty and occurs once
                old = "\n".join(a[top:len(a) - end])
                if old and before.count(old) == 1:
                    break
                if top == 0 and end == 0:
                    break
                top, end = max(0, top - 1), max(0, end - 1)
            out.append(Edit(str(path), old, "\n".join(b[top:len(b) - end])))
        return out

    def fix(self, title: str, risk: Risk = Risk.SAFE, why: str = "", **more) -> list[Fix]:
        edits = self.edits()
        return [Fix(title, risk, edits, why=why, **more)] if edits else []


# ---------------------------------------------------------------- package.xml and CMake edits
def add_depend(draft: Draft, package: str, dep: str, tag: str = "depend") -> None:
    """Add a dependency to package.xml unless it is there already."""
    info = draft.ws.packages[package]
    if info.error or dep in info.depends or dep == package:
        return
    path = info.folder / "package.xml"
    text = draft.text(path)
    if re.search(rf"<\w*depend>\s*{re.escape(dep)}\s*<", text):
        return
    spots = list(re.finditer(r"^([ \t]*)<(\w*depend)\b[^>]*>[^<]*</\2>[ \t]*\n", text, re.M))
    normal = [m for m in spots if m[2] in ("depend", "build_depend", "exec_depend")] or spots
    if normal:
        at, indent = normal[-1].end(), normal[-1][1]
    else:
        m = re.search(r"^([ \t]*)<(?:export|member_of_group|/package)\b", text, re.M)
        if not m:
            return
        at, indent = m.start(), m[1] or "  "
    draft.set(path, f"{text[:at]}{indent}<{tag}>{dep}</{tag}>\n{text[at:]}")


def cmake_path(ws: Workspace, package: str) -> Path | None:
    if package not in ws.packages:
        return None
    path = ws.packages[package].folder / "CMakeLists.txt"
    return path if path.is_file() else None


def blank_comments(text: str) -> str:
    """Comments replaced by spaces, so positions stay the same."""
    return re.sub(r"#[^\n]*", lambda m: " " * len(m[0]), text)


def calls(text: str, *names: str) -> list[re.Match]:
    """CMake calls without nested brackets; group 1 is the name, group 2 the arguments."""
    return list(re.finditer(rf"\b({'|'.join(names)})\s*\(((?:[^()]|\([^()]*\))*)\)", blank_comments(text)))


def has_find_package(text: str, dep: str) -> bool:
    return any(m[2].split()[:1] == [dep] for m in calls(text, "find_package")) or bool(
        re.search(r"\bament_auto_find_build_dependencies\b", blank_comments(text)))


def add_find_package(draft: Draft, package: str, dep: str) -> bool:
    path = cmake_path(draft.ws, package)
    if path is None or has_find_package(draft.text(path), dep):
        return False
    text = draft.text(path)
    top = [m for m in calls(text, "find_package") if text.rfind("\n", 0, m.start()) + 1 == m.start()]
    # the last one before the first target, so the package is known where it is used
    first = min((m.start() for m in calls(text, "add_executable", "add_library", "rosidl_generate_interfaces")), default=len(text))
    top = [m for m in top if m.start() < first] or calls(text, "project")
    if not top:
        return False
    at = text.find("\n", top[-1].end())
    at = len(text) if at < 0 else at
    draft.set(path, f"{text[:at]}\nfind_package({dep} REQUIRED){text[at:]}")
    return True


def targets_with(ws: Workspace, package: str, source: str) -> list[str]:
    """CMake targets that compile a source file (matched by file name)."""
    path = cmake_path(ws, package)
    text = (read(path) or "") if path else ""
    out = []
    for m in calls(text, "add_executable", "add_library"):
        words = m[2].split()
        if words and any(Path(w).name == source for w in words[1:]) and "$" not in words[0]:
            out.append(words[0])
    return out


def link_target(draft: Draft, package: str, target: str, dep: str) -> bool:
    """Link one target to a ROS package in the style the file already uses."""
    path = cmake_path(draft.ws, package)
    if path is None:
        return False
    text = draft.text(path)
    for m in calls(text, "ament_target_dependencies"):
        if m[2].split()[:1] == [target]:
            if dep in m[2].split():
                return False
            draft.set(path, f"{text[:m.end() - 1].rstrip()} {dep}{text[m.end() - 1:]}")
            return True
    name = f"${{{dep}_TARGETS}}"
    for m in calls(text, "target_link_libraries"):
        if m[2].split()[:1] == [target]:
            if name in m[2] or f"{dep}::" in m[2]:
                return False
            body = text[:m.end() - 1].rstrip()
            gap = re.search(r"\n[ \t]+(?=\S+$)", body)
            draft.set(path, f"{body}{gap[0] if gap else ' '}{name}{text[m.end() - 1:]}")
            return True
    for m in calls(text, "add_executable", "add_library"):
        if m[2].split()[:1] == [target]:
            draft.set(path, f"{text[:m.end()]}\ntarget_link_libraries({target} {name}){text[m.end():]}")
            return True
    return False


def install_file(draft: Draft, package: str, relative: str) -> bool:
    """Make a package install a source file or folder into its share folder."""
    info = draft.ws.packages[package]
    top = relative.split("/")[0]
    cmake, setup = info.folder / "CMakeLists.txt", info.folder / "setup.py"
    is_dir = (info.folder / top).is_dir()
    if cmake.is_file():
        text = draft.text(cmake)
        for m in calls(text, "install"):
            words = m[2].split()
            if is_dir and words[:1] == ["DIRECTORY"] and re.search(r"share/\$\{PROJECT_NAME\}/?\s*$", m[2].strip()):
                if top in [w.rstrip("/") for w in words]:
                    return False
                at = m.start(2) + re.search(r"DIRECTORY\s+", m[2]).end()
                draft.set(cmake, f"{text[:at]}{top} {text[at:]}")
                return True
        m = re.search(r"^ament_(?:auto_)?package\s*\(", blank_comments(text), re.M)
        if not m:
            return False
        kind = f"DIRECTORY {top}" if is_dir else f"FILES {relative}"
        draft.set(cmake, f"{text[:m.start()]}install({kind} DESTINATION share/${{PROJECT_NAME}})\n\n{text[m.start():]}")
        return True
    if setup.is_file():
        text = draft.text(setup)
        m = re.search(r"data_files\s*=\s*\[", text)
        if not m:
            return False
        line_end = text.find("\n", m.end())
        after = re.match(r"\n([ \t]*)", text[line_end:]) if line_end >= 0 else None
        indent = after[1] if after else "        "
        folder = str(Path(relative).parent.as_posix())
        pattern = f"{folder}/*" if folder != "." else relative
        target = f"share/{package}/{folder}" if folder != "." else f"share/{package}"
        new = f"\n{indent}('{target}', glob('{pattern}')),"
        text = text[:m.end()] + new + text[m.end():]
        if not re.search(r"^from glob import glob|^import glob", text, re.M):
            spot = re.search(r"^(?:from|import) ", text, re.M)
            text = text[:spot.start()] + "from glob import glob\n" + text[spot.start():]
        draft.set(setup, text)
        return True
    return False


def well_formed(text: str) -> bool:
    try:
        ET.fromstring(text.encode())
    except ET.ParseError:
        return False
    return True


def repair_xml(text: str, line: int) -> str | None:
    """Fix one unclosed tag near the reported line, if exactly one small change makes the file valid."""
    lines = text.split("\n")
    good = []
    for i in range(max(0, line - 6), min(len(lines), line + 1)):
        options = set()
        m = re.match(r"^(\s*)<([\w:.-]+)([^<>]*)>([^<>]*)<\2>\s*$", lines[i])
        if m:
            options.add(f"{m[1]}<{m[2]}{m[3]}>{m[4]}</{m[2]}>")
        m = re.match(r"^(\s*<[\w:.-]+(?:\s[^<>]*[^/<>])?)>\s*$", lines[i])
        if m:
            options.add(m[1] + "/>")
        m = re.match(r"^(\s*)<([\w:.-]+)([^<>]*)>([^<>]+)$", lines[i])
        if m:
            options.add(f"{m[1]}<{m[2]}{m[3]}>{m[4].rstrip()}</{m[2]}>")
        for option in options:
            attempt = "\n".join([*lines[:i], option, *lines[i + 1:]])
            if well_formed(attempt):
                good.append(attempt)
    return good[0] if len(good) == 1 else None


def python_fix(ws: Workspace, path: Path, line: int, message: str) -> list[Fix]:
    """Add the one missing character that makes a Python file readable again; Python itself confirms it."""
    closed = re.search(r"'([(\[{])' was never closed", message)
    if closed:
        mark, first = {"(": ")", "[": "]", "{": "}"}[closed[1]], line - 1
    elif "forgot a comma" in message:
        mark, first = ",", line - 2
    elif "expected ':'" in message:
        mark, first = ":", line - 1
    else:
        return []
    text = read(path) or ""
    lines, good = text.split("\n"), []
    for at in range(max(first, 0), min(line + 12, len(lines))):
        code = re.sub(r"\s+#[^'\"]*$", "", lines[at]).rstrip()
        if not code:
            continue
        attempt = "\n".join([*lines[:at], code + mark + lines[at][len(code):], *lines[at + 1:]])
        try:
            compile(attempt, path.name, "exec", dont_inherit=True)
            good.append(attempt)
        except (SyntaxError, ValueError):
            continue
    if not good or mark in ",:" and len(good) > 1:  # several places would do: a person must choose
        return []
    draft = Draft(ws)
    draft.set(path, good[0])
    return draft.fix(f"Add the missing {mark}", Risk.SAFE if closed else Risk.REVIEW)
