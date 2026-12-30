"""The data that moves through rosmedic: events in, findings and fixes out."""
from __future__ import annotations

import enum
from dataclasses import asdict, dataclass, field
from typing import Any


class Severity(enum.IntEnum):
    DEBUG = 10
    INFO = 20
    WARN = 30
    ERROR = 40
    FATAL = 50


class Confidence(enum.IntEnum):
    """How well a cause is supported.  Only a check outside the log makes it CONFIRMED."""

    POSSIBLE = 1
    LIKELY = 2
    CONFIRMED = 3


class Risk(enum.IntEnum):
    SAFE = 1  # one exact, reversible change that evidence points to
    REVIEW = 2  # plausible, but a person should read it first
    MANUAL = 3  # instructions only, rosmedic never does this by itself


@dataclass
class Event:
    """One message (or one group of identical messages) from a log."""

    index: int
    source: str
    line: int
    severity: Severity
    kind: str  # ros, launch, traceback, compiler, linker, cmake, colcon, kernel, text
    text: str
    process: str = ""
    node: str = ""
    package: str = ""
    stamp: float | None = None
    last_stamp: float | None = None
    count: int = 1
    shutdown: bool = False
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def head(self) -> str:
        return self.text.split("\n", 1)[0]


@dataclass
class Evidence:
    kind: str  # log, file, system, measurement, model
    text: str
    source: str = ""
    line: int = 0


@dataclass
class Edit:
    """Replace `old` by `new` in one file.  `old` must occur exactly once."""

    path: str
    old: str
    new: str


@dataclass
class Fix:
    title: str
    risk: Risk
    edits: list[Edit] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)  # for the user to run; never run by rosmedic
    why: str = ""
    origin: str = "rule"  # rule, claude, ollama
    needs_build: bool = True

    @property
    def automatic(self) -> bool:
        return bool(self.edits) and self.risk < Risk.MANUAL


@dataclass
class Finding:
    rule: str
    title: str
    cause: str
    confidence: Confidence
    severity: Severity = Severity.ERROR
    key: str = ""  # what tells this finding from others of the same rule
    phase: str = "run"  # build, launch, run, data
    evidence: list[Evidence] = field(default_factory=list)
    fixes: list[Fix] = field(default_factory=list)
    events: list[int] = field(default_factory=list)
    because_of: str | None = None  # id of the finding that led to this one
    count: int = 1
    stamp: float | None = None
    view: dict[str, Any] = field(default_factory=dict)  # topics/frames worth showing

    @property
    def id(self) -> str:
        return f"{self.rule}:{self.key}" if self.key else self.rule

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["id"] = self.id
        out["confidence"] = self.confidence.name.lower()
        out["severity"] = self.severity.name.lower()
        for fix in out["fixes"]:
            fix["risk"] = Risk(fix["risk"]).name.lower()
        return out
