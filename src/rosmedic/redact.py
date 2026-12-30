"""Remove secrets and personal details before text leaves the machine."""
from __future__ import annotations

import re
from pathlib import Path

RULES: list[tuple[str, re.Pattern, str]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "<private-key>"),
    ("token", re.compile(r"\b(?:sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|xox[baprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|AIza[\w-]{30,}|hf_\w{20,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*)"), "<token>"),
    ("url login", re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@", re.I), r"\1<login>@"),
    ("authorization", re.compile(r"(\bauthorization['\"]?\s*[:=]\s*['\"]?)(?:bearer |basic )?[^\s'\"]+", re.I), r"\1<secret>"),
    ("password", re.compile(r"((?:\b|_)(?:pass(?:word|wd|phrase)?|secret|api[_-]?key|access[_-]?key|auth[_-]?token|token|psk)['\"]?\s*[:=]\s*)(['\"]?)[^\s'\",;<]{4,}\2", re.I), r"\1<secret>"),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", re.I), "<email>"),
    ("mac address", re.compile(r"\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", re.I), "<mac>"),
    ("ip address", re.compile(r"\b(?!127\.0\.0\.1\b|0\.0\.0\.0\b|255\.)(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b(?!\.\d)"), "<ip>"),
    ("user name", re.compile(r"(/home/|/Users/|/media/)[^/\s'\":]+"), r"\1<user>"),
]
SECRET_FILES = re.compile(r"(?:^|/)(?:\.env[^/]*|id_[a-z0-9]+|credentials[^/]*|secrets?[^/]*|[^/]*\.(?:pem|key|p12|pfx|kdbx|keystore))$", re.I)


class Redactor:
    def __init__(self, workspace: Path | None = None):
        self.workspace = str(workspace) if workspace else ""
        self.counts: dict[str, int] = {}

    def __call__(self, text: str) -> str:
        if self.workspace:
            text = text.replace(self.workspace + "/", "").replace(self.workspace, ".")
        for name, pattern, new in RULES:
            text, hits = pattern.subn(new, text)
            if hits:
                self.counts[name] = self.counts.get(name, 0) + hits
        return text


def may_send(path: str | Path) -> bool:
    return not SECRET_FILES.search(str(path).replace("\\", "/"))
