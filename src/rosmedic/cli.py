"""The rosmedic command."""
from __future__ import annotations

import argparse
import os
import shlex
import shutil
import sys
from pathlib import Path

from . import __version__, bag as bags, checks, report, view
from .engine import diagnose, roots
from .model import Finding, Risk
from .patch import Journal, PatchError
from .reader import Reader, os_logs
from .rules import RULES
from .workspace import Workspace

OK, FOUND, USAGE = 0, 1, 2
EXAMPLES = """examples:
  rosmedic run -- colcon build                      run a command and explain what goes wrong
  rosmedic run -- ros2 launch my_robot bringup.launch.py
  rosmedic fix -- colcon build                      run, fix, run again until it works
  rosmedic fix --for 20 -- ros2 launch my_robot bringup.launch.py
  rosmedic diagnose                                 explain the newest build or launch log
  rosmedic diagnose robot.log my_recording/         explain saved logs and recordings
  rosmedic view my_recording/                       make RViz and Foxglove setups for a recording
  rosmedic undo                                     take back the last fix

exit codes: 0 nothing wrong, 1 errors found or left, 2 rosmedic could not do its work"""


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def common(p: argparse.ArgumentParser) -> None:
    p.add_argument("-w", "--workspace", metavar="DIR", help="colcon workspace (default: found from the current folder)")
    p.add_argument("--distro", help="ROS 2 version (default: $ROS_DISTRO, or the one installed)")


def output(p: argparse.ArgumentParser) -> None:
    p.add_argument("-f", "--format", choices=("text", "json", "sarif"), default="text")
    p.add_argument("--html", metavar="FILE", help="also write a report for the browser")
    p.add_argument("-v", "--verbose", action="store_true", help="show complete log excerpts")


def model(p: argparse.ArgumentParser) -> None:
    p.add_argument("--ai", choices=("off", "auto", "claude", "ollama"), default=os.environ.get("ROSMEDIC_AI", "off"),
                   help="ask a language model about errors no rule explains. claude is online, ollama is offline, auto takes Claude if you are signed in, "
                        "otherwise Ollama. off (default) sends nothing anywhere")
    p.add_argument("--model", default="", help="model name for --ai")
    p.add_argument("--show-prompt", action="store_true", help="print exactly what would be sent to the model, and do not send it")


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="rosmedic", description="Find out why a ROS 2 build or launch failed, fix it, and prove the fix.", epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"rosmedic {__version__}")
    sub = ap.add_subparsers(dest="action", required=True, metavar="command")

    d = sub.add_parser("diagnose", help="explain logs and recordings")
    d.add_argument("inputs", nargs="*", metavar="LOG|BAG", help="log files or folders, recordings, or - for standard input (default: the newest build and launch log)")
    d.add_argument("--deep", action="store_true", help="also run paramlint and scanclock when they are installed")

    r = sub.add_parser("run", help="run a command and explain what goes wrong")
    f = sub.add_parser("fix", help="run a command, fix the errors, and run it again to prove it")
    for p in (r, f):
        p.add_argument("--for", dest="seconds", type=float, default=15, metavar="SECONDS", help="how long to let a launch run (default 15; a build always runs to its end)")
        p.add_argument("--quiet", action="store_true", help="do not show the output of the command")
        p.add_argument("command", nargs=argparse.REMAINDER, metavar="-- COMMAND")
    f.add_argument("-y", "--yes", action="store_true", help="apply fixes without asking")
    f.add_argument("--max-risk", choices=("safe", "review"), default=None, help="with --yes: 'safe' (default) applies only exact fixes, 'review' also those that need judgement, including a model's")
    f.add_argument("--dry-run", action="store_true", help="show the fixes, change nothing")
    f.add_argument("--repeat", type=int, default=1, metavar="N", help="a fix must pass N runs in a row, for errors that come and go")
    f.add_argument("--build-command", default="", help="how to rebuild after a fix (default: your last colcon build command)")
    f.add_argument("--rounds", type=int, default=10, help="most fixes to try (default 10)")

    v = sub.add_parser("view", help="write RViz2 and Foxglove setups for a recording or the running robot")
    v.add_argument("bag", nargs="?", help="recording (default: the robot that is running now)")
    v.add_argument("-o", "--output", default="rosmedic_view", metavar="DIR")
    v.add_argument("--frame", help="fixed frame (default: chosen from the transforms)")
    v.add_argument("--open", action="store_true", help="start RViz2 with it")

    u = sub.add_parser("undo", help="take back a fix")
    u.add_argument("number", nargs="?", help="which one (default: the last)")
    u.add_argument("--force", action="store_true", help="even when the file was edited afterwards")
    sub.add_parser("history", help="list the fixes made in this workspace")
    c = sub.add_parser("doctor", help="check this computer's ROS 2 setup")
    sub.add_parser("rules", help="list what rosmedic recognises")
    for p in (d, r, f, u, c, v, sub.choices["history"]):
        common(p)
    for p in (d, r, f):
        output(p)
        model(p)
    return ap


def workspace(a) -> Workspace:
    if a.workspace:
        if not Path(a.workspace).is_dir():
            raise PatchError(f"there is no folder {a.workspace}")
        return Workspace(a.workspace, a.distro)
    ws = Workspace.find()
    return Workspace(ws.root, a.distro) if a.distro else ws


def summaries() -> dict[str, str]:
    return {r.id: r.summary for r in RULES}


def show(a, findings: list[Finding], log: Reader | None, command: str = "", steps=(), healthy=None) -> None:
    if a.format == "json":
        extra = {"command": command} if command else {}
        if healthy is not None:
            extra["healthy"] = healthy
        if steps:
            extra["steps"] = [{"finding": s.finding.id, "fix": s.fix.title, "origin": s.fix.origin, "outcome": s.outcome, "detail": s.detail, "diff": s.diff, "record": s.record} for s in steps]
        print(report.as_json(findings, log, **extra))
    elif a.format == "sarif":
        print(report.as_sarif(findings, summaries()))
    else:
        print(report.text_report(findings, report.Style(), a.verbose))
    if a.html:
        Path(a.html).write_text(report.html_report(findings, log, command, steps, healthy), encoding="utf-8")
        say(f"Report: {a.html}")


def ask_model(a, findings: list[Finding], log: Reader, ws: Workspace, command: str) -> None:
    """For diagnose and run: let the model explain what has no fix.  Changes nothing."""
    from . import ai
    open_ones = [f for f in roots(findings) if not f.fixes and f.events]
    if a.ai == "off" and not a.show_prompt or not open_ones:
        return
    provider = None
    for f in open_ones[:3]:
        events = [log.events[i] for i in f.events]
        if a.show_prompt:
            print(ai.build_request(events, ws, command).prompt)
            continue
        try:
            provider = provider or ai.choose(a.ai, a.model)
            say(f"Asking {provider.name} ({provider.model}) about: {f.title}")
            answer, _ = ai.diagnose(provider, events, ws, command)
        except ai.AIError as err:
            say(f"rosmedic: {err}")
            return
        f.cause, f.evidence, f.fixes = f"{answer.title}. {answer.cause}", f.evidence + answer.evidence, answer.fixes
        f.confidence = max(f.confidence, answer.confidence)


def do_diagnose(a) -> int:
    ws, log, findings = workspace(a), Reader(), []
    inputs = a.inputs
    if not inputs:
        inputs = [str(p) for p in ((ws.root / "log" / "latest_build") if ws.root else None, Path(os.environ.get("ROS_LOG_DIR") or Path.home() / ".ros/log")) if p and p.is_dir()]
        if not inputs:
            raise PatchError("no build or launch log found here; name one, or use `rosmedic run -- COMMAND`")
        say("Reading " + " and ".join(inputs))
    recordings = []
    for item in inputs:
        path = Path(item)
        if item == "-":
            log.feed(sys.stdin, "<stdin>")
        elif path.suffix in (".db3", ".mcap") or path.is_dir() and (any(path.glob("*.db3")) or any(path.glob("*.mcap")) or (path / "metadata.yaml").exists()):
            recordings.append(path)
        elif path.is_dir():
            files = os_logs(path)
            if not files:
                say(f"rosmedic: no logs in {path}")
            for file, package in files:
                log.read_file(file, package)
        elif path.is_file():
            log.read_file(path)
        else:
            raise PatchError(f"there is no file or folder {item}")
    if log.distro and not a.distro and log.distro != ws.distro:
        if ws.distro:
            say(f"This log was written by ROS 2 {log.distro.title()}, but this computer has {ws.distro.title()}. Packages are checked against {ws.distro.title()}.")
        else:
            ws.distro = log.distro
    findings += diagnose(log, ws)
    for path in recordings:
        try:
            recording = bags.load(path)
        except bags.BagError as err:
            raise PatchError(str(err)) from err
        findings += bags.check(recording)
        if a.deep:
            findings += checks.scanclock(recording)
    if a.deep:
        findings += checks.paramlint(ws)
    ask_model(a, findings, log, ws, "")
    show(a, findings, log if log.lines else None)
    return FOUND if roots(findings) else OK


def the_command(a) -> str:
    words = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not words:
        raise PatchError(f"which command? For example: rosmedic {a.action} -- colcon build")
    return words[0] if len(words) == 1 else shlex.join(words)


def do_run(a) -> int:
    from .session import attempt
    ws, command = workspace(a), the_command(a)
    run = attempt(ws, command, a.seconds, not a.quiet and a.format == "text")
    ask_model(a, run.findings, run.log, ws, command)
    show(a, run.findings, run.log, command, healthy=run.healthy)
    if run.exit not in (0, None) and not roots(run.findings):
        say(f"The command ended with exit code {run.exit}, but printed no error that rosmedic recognises. Its output is in {run.log_path}")
    return OK if run.healthy else FOUND


def do_fix(a) -> int:
    from . import ai
    from .session import repair
    ws, command, style = workspace(a), the_command(a), report.Style(sys.stderr.isatty() and not os.environ.get("NO_COLOR"))
    if a.show_prompt:
        return do_run(a)
    limit = Risk.REVIEW if a.max_risk == "review" else Risk.SAFE
    if not a.yes and not a.dry_run and not sys.stdin.isatty():
        raise PatchError("nobody is here to answer questions; use --yes or --dry-run")

    def approve(finding, fix, text) -> bool:
        say("\n" + report.text_finding(1, finding, style) + "\n\n" + report.colour_diff(text, style))
        if a.dry_run:
            return False
        if a.yes:
            if fix.risk > limit:
                say("Skipped: this fix needs a person's judgement (use --max-risk review to allow it).")
            return fix.risk <= limit
        try:
            return input("Apply this fix and check it? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            return False

    provider = None
    if a.ai != "off":
        try:
            provider = ai.choose(a.ai, a.model)
        except ai.AIError as err:
            say(f"rosmedic: {err} Going on with the built-in rules.")
    result = repair(ws, command, a.seconds, approve, provider, a.rounds, a.repeat, a.build_command, not a.quiet and a.verbose, say)
    say("")
    show(a, result.last.findings, result.last.log, command, result.steps, result.last.healthy)
    kept = [s for s in result.steps if s.outcome in ("fixed", "progress")]
    say(f"{'Works now' if result.last.healthy else 'Still failing'}: {command}" + (f"  ({len(kept)} fix{'es' if len(kept) != 1 else ''} kept; `rosmedic undo` takes back the last)" if kept else ""))
    return OK if result.last.healthy else FOUND


def do_view(a) -> int:
    focus: set[str] = set()
    if a.bag:
        try:
            recording = bags.load(a.bag)
        except bags.BagError as err:
            raise PatchError(str(err)) from err
        sources, frame = view.from_bag(recording)
        focus = {t for f in bags.check(recording) for t in f.view.get("topics", [])}
    else:
        try:
            sources, frame = view.from_live()
        except RuntimeError as err:
            raise PatchError(str(err)) from err
    if not sources:
        raise PatchError("there are no topics to show")
    files = view.write(Path(a.output), sources, a.frame or frame, focus)
    drawn = [s.name for s in sources if s.type in view.DISPLAYS]
    print(f"Fixed frame: {a.frame or frame}\nTopics shown: {', '.join(drawn) or 'none that can be drawn'}")
    if focus:
        print(f"Marked with ! because they have a problem: {', '.join(sorted(focus))}")
    print(f"RViz:     rviz2 -d {shlex.quote(str(files[0]))}\nFoxglove: Layouts > Import from file > {files[1]}")
    if a.open:
        if not shutil.which("rviz2"):
            raise PatchError("rviz2 is not installed or ROS 2 is not loaded")
        os.execvp("rviz2", ["rviz2", "-d", str(files[0])])
    return OK


def do_undo(a) -> int:
    journal = Journal(workspace(a))
    number = a.number
    if not number:
        applied = [r["id"] for r in journal.records() if r["state"] == "applied"]
        if not applied:
            raise PatchError("there is no fix to take back")
        number = applied[-1]
    if not str(number).isdigit():
        raise PatchError(f"{number} is not a fix number; see `rosmedic history`")
    for path in journal.undo(number, a.force):
        print(f"restored {path}")
    say("Build again so that the installed files match.")
    return OK


def do_history(a) -> int:
    import time
    records = Journal(workspace(a)).records()
    for r in records:
        print(f"{r['id']}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['time']))}  {r['state']:<8} {r['title']}" + (f"  ({r['detail']})" if r.get("detail") else ""))
    if not records:
        print("No fixes yet.")
    return OK


def do_doctor(a) -> int:
    ws, bad = workspace(a), 0

    def line(good: bool | None, text: str, hint: str = "") -> None:
        nonlocal bad
        bad += good is False
        print(f"{'ok  ' if good else 'BAD ' if good is False else 'note'} {text}" + (f"\n       {hint}" if hint and not good else ""))

    release = dict(x.split("=", 1) for x in (Path("/etc/os-release").read_text().splitlines() if Path("/etc/os-release").exists() else []) if "=" in x)
    system = release.get("PRETTY_NAME", sys.platform).strip('"')
    line(True if release.get("ID") == "ubuntu" else None, f"system: {system}", "rosmedic is made for Ubuntu")
    line(ws.has_ros, f"ROS 2: {ws.distro or 'not found'}" + (f" with {len(ws.installed)} packages" if ws.has_ros else ""), "install ROS 2: https://docs.ros.org")
    line(True if os.environ.get("AMENT_PREFIX_PATH") else None, "ROS 2 is loaded in this shell" if os.environ.get("AMENT_PREFIX_PATH") else "ROS 2 is not loaded in this shell", f"source /opt/ros/{ws.distro or '<distro>'}/setup.bash")
    if os.environ.get("CONDA_PREFIX") or os.environ.get("VIRTUAL_ENV"):
        line(False, f"a Python environment is active: {os.environ.get('CONDA_PREFIX') or os.environ.get('VIRTUAL_ENV')}", "it hides Ubuntu's Python modules from ROS 2; deactivate it before building")
    for tool, package in (("colcon", "python3-colcon-common-extensions"), ("rosdep", "python3-rosdep"), ("gdb", "gdb")):
        line(bool(shutil.which(tool)) or (None if tool == "gdb" else False), tool, f"sudo apt install {package}")
    free = shutil.disk_usage(ws.root or Path.cwd()).free / 1e9
    line(free > 2, f"free disk space: {free:.1f} GB", "builds need a few GB")
    rmw = os.environ.get("RMW_IMPLEMENTATION")
    if rmw and ws.has_ros:
        line(rmw in ws.installed, f"RMW_IMPLEMENTATION={rmw}", f"sudo apt install {ws.apt_name(rmw)}")
    domain = os.environ.get("ROS_DOMAIN_ID", "")
    if domain:
        line(domain.isdigit() and int(domain) <= 101, f"ROS_DOMAIN_ID={domain}", "use a number from 0 to 101")
    if ws.root:
        broken = [p for p in ws.packages.values() if p.error]
        line(not broken, f"workspace: {ws.root} with {len(ws.packages)} packages", "; ".join(f"{p.name}: {p.error}" for p in broken))
    else:
        line(None, "not inside a colcon workspace")
    for tool in ("paramlint", "scanclock"):
        line(True if shutil.which(tool) else None, f"{tool} (used by --deep)", f"pip install {tool}" if tool == "paramlint" else "see github.com/imdsafi09/scanclock")
    return FOUND if bad else OK


def do_rules(a) -> int:
    seen = set()
    for r in RULES:
        if r.id not in seen:
            print(f"{r.phase:<7} {r.id:<28} {r.summary}")
        seen.add(r.id)
    return OK


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    try:
        return {"diagnose": do_diagnose, "run": do_run, "fix": do_fix, "view": do_view, "undo": do_undo, "history": do_history, "doctor": do_doctor, "rules": do_rules}[a.action](a)
    except PatchError as err:
        say(f"rosmedic: {err}")
        return USAGE
    except KeyboardInterrupt:
        say("\nstopped")
        return 130
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return OK
