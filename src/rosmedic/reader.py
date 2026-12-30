"""Turn ROS 2, colcon, compiler, Python and kernel output into events.

Logs can be gigabytes, so the reader works line by line, folds repeated
messages into one event with a count, and keeps only INFO lines that other
parts need (process start/stop, controller state).
"""
from __future__ import annotations

import gzip
import io
import os
import re
from pathlib import Path
from typing import Iterable, Iterator

from .model import Event, Severity

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r")
# "[base_driver-1] text" as ros2 launch prints it; launch names processes name-N
PROC = re.compile(r"^\[([\w.\-+]+-\d+)\] ?(.*)$")
# "1798105018.92 [proc-1] text" / "1798105018.92 [INFO] [launch]: text" in launch.log
FILE_STAMP = re.compile(r"^(\d{9,10}\.\d+) (?=\[)")
ROS = re.compile(r"^\[(DEBUG|INFO|WARN|WARNING|ERROR|FATAL|CRITICAL)\]\s*(?:\[(\d{9,10}\.\d+)\]\s*)?\[([^\]\s]*)\]:? ?(.*)$")
SYSLOG = re.compile(r"^(?:\w{3}\s+\d+ [\d:]{8}|\d{4}-\d\d-\d\dT[\d:.+\-Z]+) \S+ (kernel|systemd|[\w.\-/@]+)(?:\[\d+\])?: (.*)$")
DMESG = re.compile(r"^\[\s*(\d+\.\d+)\] (.*)$")
COMPILER = re.compile(r"^(?P<path>[^\s:][^:\n]*):(?P<line>\d+)(?::(?P<col>\d+))?: (?P<sev>fatal error|error|warning): (?P<msg>.*)$")
UNDEFINED = re.compile(r"undefined reference to [`'‘](?P<symbol>.+?)['’]\s*$")
CMAKE = re.compile(r"^CMake (?P<sev>Error|Warning)(?: \(dev\))?(?: at (?P<path>[^\s:]+):(?P<line>\d+)(?: \((?P<cmd>[\w:]+)\))?)?:?\s*(?P<msg>.*)$")
COLCON_BLOCK = re.compile(r"^--- (stderr|output): (\S+)")
COLCON_STATE = re.compile(r"^(Starting >>>|Finished <<<|Failed   <<<|Aborted  <<<) (\S+)(?:\s+\[([^\]]*)\])?")
COLCON_SUMMARY = re.compile(r"^(?:Summary: |\s+\d+ packages? (?:failed|aborted|had stderr output|not processed)|\d+ packages? (?:failed|aborted))")
CHAINED = re.compile(r"^(?:During handling of the above exception|The above exception was the direct cause)")
TRACE_START = "Traceback (most recent call last):"
EXC_LINE = re.compile(r"^(?P<type>[A-Za-z_][\w.]*)(?:: (?P<msg>.*))?$")
KEEP_INFO = re.compile(
    r"process started with pid|process has finished|sending signal|user interrupted|signal_handler\(signum"
    r"|Loading controller|Configured and activated|All log files can be found")
SHUTDOWN = re.compile(r"user interrupted with ctrl-c|signal_handler\(signum=(?:2|15)\)|sending signal 'SIG(?:INT|TERM)'")
NOISE = re.compile(
    r"^\s*(?:Listing '|Compiling '|-- |\[\s*\d+%\]|running |creating |copying |writing |reading |adding |byte-compiling "
    r"|Copying |Installing |gmake|CMake Generate step failed|collect2: error|compilation terminated|This event loop is already running|make(?:\[\d+\])?: (?:Entering|Leaving|\*\*\* \[|\*\*\* Waiting)|---\s*$)")
PLAIN = re.compile(
    r"\b(?:error|fail(?:ed|ure)?|exception|terminate called|abort(?:ed)?|fatal|cannot|can't|could not|not found|denied"
    r"|undefined|unable|no such|segmentation|core dumped|killed|out of memory|corrupted|overflow|duplicate|what\(\)"
    r"|AddressSanitizer|usage:)", re.I)
KERNEL = re.compile(r"out of memory|oom-kill|segfault at|usb .*(?:disconnect|error|over-current)|under-voltage|throttl|I/O error|traps:", re.I)
LEVELS = {"DEBUG": Severity.DEBUG, "INFO": Severity.INFO, "WARN": Severity.WARN, "WARNING": Severity.WARN,
          "ERROR": Severity.ERROR, "FATAL": Severity.FATAL, "CRITICAL": Severity.FATAL}
VARYING = re.compile(r"0x[0-9a-fA-F]+|\d+(?:\.\d+)?(?:e[+-]?\d+)?")
MAX_CONTINUATION = 60
MAX_LINE = 20_000


def template(text: str) -> str:
    """The message with its numbers removed, so repeats can be recognised."""
    return VARYING.sub("#", text)


def open_text(path: Path) -> Iterator[str]:
    raw = gzip.open(path, "rb") if path.suffix == ".gz" else open(path, "rb")
    with io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="\n") as handle:
        while True:
            line = handle.readline(MAX_LINE)
            if not line:
                return
            yield line


class Reader:
    def __init__(self) -> None:
        self.events: list[Event] = []
        self.lines = 0
        self.sources: list[str] = []
        self.packages: dict[str, dict] = {}  # colcon state per package
        self.first_stamp: float | None = None
        self.last_stamp: float | None = None
        self._seen: dict[tuple, Event] = {}
        self._open: dict[str, Event] = {}  # event per process that can still grow
        self._trace: dict[str, Event] = {}
        self._shutdown = False
        self._signalled: set[str] = set()
        self._package = ""
        self.distro = ""  # the ROS 2 version that wrote the log

    # ------------------------------------------------------------ input
    def read_text(self, text: str, source: str = "<text>", package: str = "") -> "Reader":
        return self.feed(text.splitlines(), source, package)

    def read_file(self, path: str | Path, package: str = "") -> "Reader":
        path = Path(path)
        return self.feed(open_text(path), str(path), package)

    def feed(self, lines: Iterable[str], source: str, package: str = "") -> "Reader":
        self.sources.append(source)
        self._package, self._shutdown = package, False
        self._signalled.clear()
        self._open.clear()
        self._trace.clear()
        for number, line in enumerate(lines, 1):
            self.lines += 1
            if not self.distro and "/opt/ros/" in line:
                named = re.search(r"/opt/ros/([a-z]+)/", line)
                self.distro = named[1] if named else ""
            self._line(ANSI.sub("", line.rstrip("\n")), source, number)
        for event in list(self._trace.values()):
            self._end_trace(event)
        self._trace.clear()
        return self

    # ------------------------------------------------------------ one line
    def _line(self, line: str, source: str, number: int) -> None:
        stamp = None
        m = FILE_STAMP.match(line)
        if m:
            stamp, line = float(m[1]), line[m.end():]
        process = ""
        m = PROC.match(line)
        if m and m[1].split("-")[0] not in LEVELS:
            process, line = m[1], m[2]

        trace = self._trace.get(process)
        if trace is not None and self._grow_trace(trace, line, process):
            return
        if line.lstrip().startswith(TRACE_START):
            event = Event(len(self.events), source, number, Severity.ERROR, "traceback", line, process,
                          package=self._package, stamp=stamp, shutdown=self._shutdown,
                          data={"indent": len(line) - len(line.lstrip())})
            self._trace[process] = event
            return

        m = ROS.match(line)
        if m:
            when = float(m[2]) if m[2] else stamp
            kind = "launch" if m[3] in ("launch", "launch_ros") or re.search(r"-\d+$", m[3]) and not process and not m[2] else "ros"
            owner = m[3] if kind == "launch" and re.search(r"-\d+$", m[3]) else process
            self._emit(source, number, LEVELS[m[1]], kind, m[4], owner, node="" if kind == "launch" else m[3], stamp=when, slot=process)
            return

        m = COLCON_STATE.match(line)
        if m:
            state = m[1].split()[0].lower()
            entry = self.packages.setdefault(m[2], {})
            entry["state"] = {"starting": "started", "finished": "ok", "failed": "failed", "aborted": "aborted"}[state]
            entry["note"] = m[3] or ""
            self._open.pop(process, None)
            return
        if COLCON_SUMMARY.match(line) or CHAINED.match(line):
            self._open.pop(process, None)
            return
        m = COLCON_BLOCK.match(line)
        if m:
            self._package = m[2]
            self._open.pop(process, None)
            return
        if line.strip() == "---":
            self._package = ""
            return

        m = CMAKE.match(line)
        if m:
            sev = Severity.ERROR if m["sev"] == "Error" else Severity.WARN
            self._emit(source, number, sev, "cmake", line, process, stamp=stamp, slot=process,
                       data={"path": m["path"], "line": int(m["line"] or 0), "command": m["cmd"] or ""})
            return
        m = COMPILER.match(line)
        if m:
            sev = Severity.WARN if m["sev"] == "warning" else Severity.ERROR
            self._emit(source, number, sev, "compiler", line, process, stamp=stamp, slot=process,
                       data={"path": m["path"], "line": int(m["line"]), "col": int(m["col"] or 0), "message": m["msg"]})
            return
        m = UNDEFINED.search(line)
        if m:
            self._emit(source, number, Severity.ERROR, "linker", line.strip(), process, stamp=stamp, slot=process,
                       data={"symbol": m["symbol"]})
            return
        m = SYSLOG.match(line)
        if m:
            text = m[2]
            if KERNEL.search(text):
                self._emit(source, number, Severity.ERROR, "kernel", text, m[1], slot=process)
            elif PLAIN.search(text):
                self._emit(source, number, Severity.WARN, "text", text, m[1], slot=process)
            return
        m = DMESG.match(line)
        if m:
            if KERNEL.search(m[2]):
                self._emit(source, number, Severity.ERROR, "kernel", m[2], "kernel", slot=process)
            return

        # not a new message: it continues the one before, or stands alone
        current = self._open.get(process)
        if NOISE.match(line):
            self._open.pop(process, None)
            return
        if current is not None and self._continues(current, line):
            if current.data.setdefault("extra", 0) < MAX_CONTINUATION:
                current.data["extra"] += 1
                if current.count == 1:
                    current.text += "\n" + line
            return
        if line.strip() and PLAIN.search(line):
            self._emit(source, number, Severity.ERROR, "text", line.strip(), process, stamp=stamp, slot=process)
        elif line.strip():
            self._open.pop(process, None)

    @staticmethod
    def _continues(event: Event, line: str) -> bool:
        if event.kind == "cmake":
            return not line.strip() or line[:1].isspace() or line.startswith("Call Stack")
        if event.kind == "compiler":
            return bool(re.match(r"\s+(?:\d+ )?\||\s+[|^~]|\s+\d+ \||.*: note: |\s{4,}", line))
        if event.kind == "linker":
            return False
        if event.kind in ("ros", "launch"):
            return event.severity >= Severity.WARN and bool(line.strip())
        return bool(line.strip()) and (line[:1].isspace() or event.kind == "text")

    # ------------------------------------------------------------ tracebacks
    def _grow_trace(self, event: Event, line: str, process: str) -> bool:
        if not line.strip() or len(line) - len(line.lstrip()) > event.data["indent"]:
            event.text += "\n" + line
            return True
        if ROS.match(line) or COLCON_STATE.match(line):
            self._trace.pop(process)
            self._end_trace(event)
            return False
        m = EXC_LINE.match(line.strip())
        event.text += "\n" + line
        if m:
            event.data["type"], event.data["message"] = m["type"].rsplit(".", 1)[-1], m["msg"] or ""
        else:
            event.data["message"] = line.strip()
        self._trace.pop(process)
        self._end_trace(event)
        return True

    def _end_trace(self, event: Event) -> None:
        event.data["frames"] = [(a, int(b), c) for a, b, c in
                                re.findall(r'File "([^"]+)", line (\d+)(?:, in (\S+))?', event.text)]
        self._open[event.process] = self._store(event)

    # ------------------------------------------------------------ keeping events
    def _emit(self, source, number, severity, kind, text, process, node="", stamp=None, slot="", data=None) -> None:
        if stamp is not None and stamp > 1e8:
            self.first_stamp = stamp if self.first_stamp is None else min(self.first_stamp, stamp)
            self.last_stamp = stamp if self.last_stamp is None else max(self.last_stamp, stamp)
        if SHUTDOWN.search(text):
            self._shutdown = True
        if process and "signal_handler(SIG" in text:  # launch does not always say that it was stopped, but its nodes do
            self._signalled.add(process)
            self._shutdown = self._shutdown or len(self._signalled) > 1
        if severity < Severity.WARN and not KEEP_INFO.search(text):
            self._open.pop(slot, None)
            return
        event = Event(len(self.events), source, number, severity, kind, text, process, node, self._package, stamp,
                      stamp, shutdown=self._shutdown or process in self._signalled, data=data or {})
        self._open[slot] = self._store(event)

    def _store(self, event: Event) -> Event:
        key = (event.kind, event.process, event.node, event.shutdown, template(event.text if event.kind == "traceback" else event.head),
               event.data.get("path"), event.data.get("line"))
        old = self._seen.get(key)
        if old is not None:
            old.count += 1
            old.last_stamp = event.stamp or old.last_stamp
            old.package = old.package or event.package
            return old
        event.index = len(self.events)
        self.events.append(event)
        self._seen[key] = event
        return event


def os_logs(path: Path) -> list[tuple[Path, str]]:
    """The log files inside a colcon `log` folder, a ROS log folder, or any folder."""
    latest = path / "latest_build" if (path / "latest_build").exists() else path
    colcon = sorted(latest.glob("*/stdout_stderr.log"))
    if colcon:
        return [(p, p.parent.name) for p in colcon]
    if (path / "launch.log").exists():
        return [(path / "launch.log", "")]
    runs = [d for d in path.iterdir() if d.is_dir() and (d / "launch.log").exists()]
    if runs:
        return [(max(runs, key=os.path.getmtime) / "launch.log", "")]
    return [(p, "") for p in sorted(path.rglob("*")) if p.is_file() and re.search(r"\.(log|txt)(\.gz)?$", p.name)]
