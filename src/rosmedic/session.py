"""Run the failing command, apply a fix, rebuild, run again, and keep the fix only if it helped."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import ai
from .engine import PHASES, diagnose, roots
from .model import Finding, Fix
from .patch import Journal, PatchError, diff, plan
from .reader import Reader
from .workspace import Workspace

MAX_LOG = 200_000_000


@dataclass
class Run:
    command: str
    exit: int | None  # None: still running when the time was up, which is normal for a launch
    seconds: float
    log_path: Path
    log: Reader
    findings: list[Finding]

    @property
    def healthy(self) -> bool:
        return self.exit in (0, None) and not roots(self.findings)


@dataclass
class Step:
    finding: Finding
    fix: Fix
    diff: str
    outcome: str  # fixed, progress, undone, refused, declined, shown
    detail: str = ""
    record: str = ""


@dataclass
class Result:
    runs: list[Run] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def last(self) -> Run:
        return self.runs[-1]


def is_build(command: str) -> bool:
    return bool(re.match(r"\s*(?:\S+=\S+\s+)*colcon\s+(?:\S+\s+)*?(?:build|test)\b", command))


def shell_line(ws: Workspace, command: str) -> str:
    """The command as the user would run it, with ROS 2 and the freshly built workspace loaded."""
    parts = []
    if not os.environ.get("AMENT_PREFIX_PATH") and ws.distro:
        parts.append(f". /opt/ros/{ws.distro}/setup.bash")
    if ws.root and not is_build(command) and (ws.root / "install/local_setup.bash").exists():
        parts.append(f". {shlex.quote(str(ws.root / 'install/local_setup.bash'))}")
    return "; ".join([*parts, command])


def execute(ws: Workspace, command: str, seconds: float | None, echo: bool, label: str = "run") -> tuple[int | None, float, Path]:
    """Run a command in its own process group and save everything it prints."""
    bash = shutil.which("bash")
    if not bash:
        raise PatchError("bash is needed to run commands")
    folder = ws.root / ".rosmedic/runs" if ws.root else Path.home() / ".cache/rosmedic/runs"
    folder.mkdir(parents=True, exist_ok=True)
    if ws.root:
        (folder.parent / "COLCON_IGNORE").touch()
        (folder.parent / ".gitignore").write_text("*\n")
    for old in sorted(folder.glob("*.log"))[:-40]:  # keep the last runs only
        old.unlink(missing_ok=True)
    path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() // 1_000_000 % 1000:03d}-{label}.log"
    start = time.monotonic()
    env = dict(os.environ, RCUTILS_COLORIZED_OUTPUT="0", PYTHONUNBUFFERED="1")
    process = subprocess.Popen([bash, "-c", shell_line(ws, command)], cwd=ws.root if ws.root and label != "run" or is_build(command) else None, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)

    def pump() -> None:
        size = 0
        with open(path, "wb") as out:
            for raw in iter(process.stdout.readline, b""):
                size += len(raw)
                if size <= MAX_LOG:
                    out.write(raw)
                    out.flush()
                if echo:
                    sys.stderr.write(raw.decode("utf-8", "replace"))

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    timed_out = False
    try:
        code: int | None = process.wait(seconds)
    except subprocess.TimeoutExpired:
        timed_out, code = True, None
    finally:
        stop(process)
    reader.join(5)
    return (None if timed_out else code), time.monotonic() - start, path


def stop(process: subprocess.Popen) -> None:
    """End a whole process group the gentle way first, and leave nothing behind."""
    patience = 3 if process.poll() is not None else 12  # a launch needs time to stop its nodes; abandoned nodes do not
    for sig, wait in ((signal.SIGINT, patience), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        try:
            os.killpg(process.pid, sig)  # also when the command itself has ended: a launch that crashes abandons its nodes
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            process.poll()
            try:
                os.killpg(process.pid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.1)


def attempt(ws: Workspace, command: str, seconds: float | None, echo: bool, label: str = "run") -> Run:
    limit = None if is_build(command) else seconds
    code, took, path = execute(ws, command, limit, echo, label)
    log = Reader().read_file(path)
    fresh = Workspace(ws.root, ws.distro)  # files may have changed since the last look
    return Run(command, code, took, path, log, diagnose(log, fresh, command))


def compare(before: Run, after: Run, target: Finding, edited: set[str]) -> tuple[str, str]:
    """Did the fix help?  A fix must remove its own finding without causing an earlier one."""
    old, new = {f.id for f in roots(before.findings)}, roots(after.findings)
    if target.id in {f.id for f in new}:
        return "undone", "the same error is still there"
    fresh = [f for f in new if f.id not in old]
    for f in fresh:
        touched = {e.source for e in f.evidence if e.kind == "file"} & edited
        if PHASES.get(f.phase, 9) < PHASES.get(target.phase, 9):
            return "undone", f"it caused an earlier error: {f.title}"
        if touched and f.rule in ("launch-error", "package-xml-invalid", "yaml-syntax", "xacro-error", "cmake-command-unknown"):
            return "undone", f"it broke {', '.join(sorted(touched))}: {f.title}"
    if not new and after.exit not in (0, None):
        return "undone", f"the command still ends with exit code {after.exit}"
    if after.healthy:
        return "fixed", "the command now runs without errors"
    return ("progress", "this error is gone; the next one can be seen now") if fresh else ("fixed", "this error is gone; others remain")


def repair(ws: Workspace, command: str, seconds: float, approve: Callable[[Finding, Fix, str], bool], provider=None, rounds: int = 10,
           repeat: int = 1, build_command: str = "", echo: bool = False, say: Callable[[str], None] = lambda _: None) -> Result:
    if ws.root is None:
        raise PatchError("no colcon workspace found here; use --workspace")
    journal, result = Journal(ws), Result()
    build = build_command or ws.last_build_command() or "colcon build"
    say(f"Running: {command}")
    result.runs.append(attempt(ws, command, seconds, echo))
    tried: set[str] = set()
    asked: set[str] = set()
    for _ in range(rounds):
        now = result.last
        if now.healthy:
            break
        choice = next(((f, x) for f in roots(now.findings) for x in f.fixes if x.automatic and mark(f, x) not in tried), None)
        if choice is None and provider is not None:
            open_ones = [f for f in roots(now.findings) if f.id not in asked]
            if open_ones:
                target = open_ones[0]
                asked.add(target.id)
                say(f"Asking {provider.name} ({provider.model}) about: {target.title}")
                events = [now.log.events[i] for i in target.events]
                try:
                    answer, request = ai.diagnose(provider, events, ws, command)
                except ai.AIError as err:
                    result.notes.append(str(err))
                    say(str(err))
                    provider = None
                    continue
                if request.removed:
                    say("Removed before sending: " + ", ".join(f"{n} {k}" for k, n in request.removed.items()))
                target.evidence += answer.evidence
                target.fixes += answer.fixes
                target.cause = f"{answer.title}. {answer.cause}"
                target.confidence = max(target.confidence, answer.confidence)
                continue
        if choice is None:
            break
        target, fix = choice
        tried.add(mark(target, fix))
        try:
            text = diff(plan(fix.edits, ws), ws)
        except PatchError as err:
            result.steps.append(Step(target, fix, "", "refused", str(err)))
            continue
        if not approve(target, fix, text):
            result.steps.append(Step(target, fix, text, "declined"))
            continue
        try:
            number = journal.apply(fix.edits, fix.title, target.id)
        except PatchError as err:
            result.steps.append(Step(target, fix, text, "refused", str(err)))
            continue
        edited = {ws.short(e.path) for e in fix.edits}
        step = Step(target, fix, text, "applied", record=number)
        result.steps.append(step)
        try:
            outcome = verify(ws, command, seconds, build, fix, now, target, edited, repeat, echo, say, result)
        except BaseException:  # Ctrl-C included: never leave an unproven change behind
            journal.undo(number)
            step.outcome, step.detail = "undone", "interrupted before the fix was proven"
            raise
        step.outcome, step.detail = outcome
        journal.note(number, outcome=step.outcome, detail=step.detail)
        if step.outcome == "undone":
            journal.undo(number)
            say(f"Undone: {step.detail}")
            if fix.needs_build and not is_build(command):
                say("Restoring the build")
                execute(ws, build, None, echo, "build")
            result.runs.append(now)
        else:
            say(f"{step.outcome.capitalize()}: {step.detail}")
    return result


def verify(ws, command, seconds, build, fix, before, target, edited, repeat, echo, say, result) -> tuple[str, str]:
    if fix.needs_build and not is_build(command):
        say(f"Building: {build}")
        built = attempt(ws, build, None, echo, "build")
        if built.exit != 0:
            top = roots(built.findings)
            return "undone", "the workspace no longer builds" + (f": {top[0].title}" if top else "")
    outcome = ("undone", "not run")
    for i in range(max(1, repeat)):
        say(f"Checking: {command}" + (f" ({i + 1} of {repeat})" if repeat > 1 else ""))
        after = attempt(ws, command, seconds, echo)
        outcome = compare(before, after, target, edited)
        if outcome[0] == "undone":
            return outcome
    result.runs.append(after)
    return outcome


def mark(finding: Finding, fix: Fix) -> str:
    return finding.id + "|" + fix.title + "|" + "|".join(e.new for e in fix.edits)
