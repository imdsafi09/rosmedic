"""Run the rules, separate causes from consequences, and keep what nobody could explain."""
from __future__ import annotations

import re

from .model import Confidence, Event, Finding, Severity
from .reader import Reader
from .rules import RULES
from .rules.base import Context
from .workspace import Workspace

GENERIC = {"crash", "python-exception", "launch-error", "controller-start-failed", "compile-error"}  # only when nothing exact matches
BENIGN = re.compile(r"context cannot be slept with because it's invalid|publisher's context is invalid|rcl_shutdown already called|the given context is not valid|"
                    r"No 3D sensor plugin\(s\) defined for octomap updates", re.I)  # MoveIt prints this as an error whenever no octomap is used
PHASES = {"build": 0, "launch": 1, "run": 2, "data": 3}


def expected_stop(event: Event) -> bool:
    """Noise from Ctrl-C: a clean shutdown prints tracebacks and 'process has died' too."""
    if not event.shutdown:
        return False
    if event.kind == "traceback":
        return True
    died = re.search(r"exit code (-?\d+)", event.text)
    if died:
        return int(died[1]) not in (-11, -6, -7, -8)
    return True


def diagnose(log: Reader, ws: Workspace, command: str = "") -> list[Finding]:
    ctx = Context(log, ws, command)
    found: dict[str, Finding] = {}
    explained: set[int] = set()
    for event in log.events:
        if event.severity < Severity.WARN or BENIGN.search(event.text):
            continue
        if expected_stop(event):
            continue
        exact = [r for r in RULES if r.id not in GENERIC]
        for group in (exact, [r for r in RULES if r.id in GENERIC]):
            hit = None
            for rule in group:
                if rule.kinds and event.kind not in rule.kinds:
                    continue
                m = rule.pattern.search(event.text)
                if m:
                    hit = rule.run(ctx, event, m)
                    if hit:
                        break
            if hit:
                if event.shutdown:
                    hit.severity = Severity.WARN
                    hit.title += " while shutting down"
                explained.update(hit.events)
                old = found.get(hit.id)
                if old:
                    old.events += [i for i in hit.events if i not in old.events]
                    old.count += hit.count
                    if len(hit.fixes) > len(old.fixes) or hit.confidence > old.confidence:
                        hit.events, hit.count, hit.stamp = old.events, old.count, old.stamp
                        found[hit.id] = hit
                else:
                    found[hit.id] = hit
                break
    findings = list(found.values())
    findings += unexplained(log, explained)
    link(findings, log)
    return sorted(findings, key=lambda f: (f.because_of is not None, f.rule == "unexplained", f.severity < Severity.ERROR, PHASES.get(f.phase, 9), min(f.events, default=0)))


def unexplained(log: Reader, explained: set[int]) -> list[Finding]:
    """Errors no rule knows.  They are shown as they are, never hidden and never guessed at."""
    out: dict[tuple, Finding] = {}
    for event in log.events:
        if event.index in explained or event.severity < Severity.ERROR or expected_stop(event) or BENIGN.search(event.text):
            continue
        if event.kind == "traceback" and event.data.get("type") in ("KeyboardInterrupt", "ExternalShutdownException", "SystemExit"):
            continue
        key = (event.process, event.package, event.node)
        old = out.get(key)
        if old:
            old.events.append(event.index)
            old.count += event.count
            continue
        from .model import Evidence
        who = event.node or event.process or event.package
        phase = "build" if event.kind in ("cmake", "compiler", "linker") or event.package else "run"
        out[key] = Finding("unexplained", f"Unknown error{' in ' + who if who else ''}", "rosmedic has no rule for this message.", Confidence.POSSIBLE, event.severity,
                           ":".join(x for x in key if x) or str(event.index), phase, [Evidence("log", "\n".join(event.text.strip().split("\n")[:12]), event.source, event.line)],
                           events=[event.index], count=event.count, stamp=event.stamp)
    return list(out.values())


def link(findings: list[Finding], log: Reader) -> None:
    """Mark findings that only happened because of another one."""
    events = log.events
    first = lambda f: min(f.events, default=0)  # noqa: E731
    place = {f.id: ({events[i].process for i in f.events if events[i].process}, {events[i].package for i in f.events if events[i].package}) for f in findings}
    strong = [f for f in findings if f.rule not in ("crash", "unexplained", "controller-start-failed")]
    for f in findings:
        if f.because_of:
            continue
        processes, packages = place[f.id]
        weak = f.rule in ("crash", "unexplained", "controller-start-failed")
        for cause in sorted(strong, key=first):
            if cause is f or cause.because_of or cause.severity < Severity.ERROR and f.severity >= Severity.ERROR:
                continue
            same = bool(processes & place[cause.id][0]) or bool(packages and packages & place[cause.id][1])
            if weak and same:
                f.because_of = cause.id
            elif f.phase == "build" and cause.phase == "build" and same and first(cause) < first(f) and (
                    cause.rule in ("package-xml-invalid", "interface-name", "interface-type") or f.rule == cause.rule == "compile-error"):
                f.because_of = cause.id
            elif f.rule in ("controller-start-failed", "action-server-missing") or f.rule == "crash" and any(p.startswith("spawner") for p in processes):
                if cause.rule in ("plugin-missing", "controller-type-missing", "control-interface-conflict", "parameter-file-invalid", "library-missing", "urdf-invalid", "xacro-error"):
                    f.because_of = cause.id
            if f.because_of:
                break
    # "failed to send trajectory to controller X" follows from "X did not start"
    named = [(f, name) for f in findings for name in re.split(r"[:|]", f.key) if f.rule in ("controller-start-failed", "action-server-missing", "plugin-missing") and len(name) > 5]
    for f in findings:
        if f.rule == "unexplained" and not f.because_of:
            hit = next((c for c, name in named if all(name.split("/")[0] in events[i].text for i in f.events)), None)
            f.because_of = (hit.because_of or hit.id) if hit else None
    for f in findings:  # xacro prints its own traceback after the real message
        if f.rule == "python-exception" and not f.because_of and all("/bin/xacro" in events[i].text for i in f.events):
            boss = next((c for c in findings if c.rule in ("file-missing", "xacro-error")), None)
            f.because_of = boss.id if boss else None
        if f.rule == "python-exception" and not f.because_of and all("colcon_core/executor" in events[i].text for i in f.events):  # colcon reports that a package failed
            boss = next((c for c in sorted(findings, key=first) if c is not f and not c.because_of and first(c) < first(f) and c.severity >= Severity.ERROR), None)
            f.because_of = boss.id if boss else None
    # a dead process explains the ones that waited for it
    dead = [f for f in findings if f.rule == "crash" and not f.because_of]
    for f in findings:
        if f.rule == "controller-start-failed" and not f.because_of:
            boss = next((d for d in dead if "ros2_control_node" in d.key), None)
            f.because_of = boss.id if boss else None
        if f.rule == "crash" and not f.because_of and "spawner" in f.key:
            other = next((o for o in findings if o.rule == "controller-start-failed"), None)
            f.because_of = (other.because_of or other.id) if other else None


def roots(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.because_of is None and f.severity >= Severity.ERROR]
