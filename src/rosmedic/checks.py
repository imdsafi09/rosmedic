"""Run the deeper checkers when they are installed: paramlint, distrohop and scanclock."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from .model import Confidence, Evidence, Finding, Severity
from .workspace import Workspace


def _run(args: list[str], timeout: float = 300) -> dict | None:
    if not shutil.which(args[0]):
        return None
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None


def paramlint(ws: Workspace) -> list[Finding]:
    if ws.root is None:
        return []
    args = ["paramlint", str(ws.root / "src"), "--format", "json", "--hide-notes"]
    if ws.distro in ("humble", "jazzy", "kilted", "lyrical"):
        args += ["--distro", ws.distro]
    out = []
    for item in (_run(args) or {}).get("findings", []):
        if item["severity"] not in ("error", "warning"):
            continue
        path = ws.short(item["path"])
        out.append(Finding("paramlint-" + item["code"], f"{item.get('param') or Path(path).name}: {item['code'].replace('-', ' ')}", item["message"], Confidence.LIKELY,
                           Severity.ERROR if item["severity"] == "error" else Severity.WARN, f"{path}:{item['line']}", "launch", [Evidence("file", "reported by paramlint", path, item["line"])]))
    return out


def scanclock(bag) -> list[Finding]:
    types = {t.type for t in bag.topics.values() if t.count}
    if not {"sensor_msgs/msg/PointCloud2", "sensor_msgs/msg/Imu"} <= types:
        return []
    result = _run(["scanclock", "check", str(bag.path), "--json"])
    if not result or result.get("verdict") != "problem":
        return []
    return [Finding("lidar-timing", result["headline"], " ".join(result["details"]) if isinstance(result["details"], list) else str(result["details"]),
                    Confidence.LIKELY, Severity.WARN, bag.path.name, "data", [Evidence("measurement", f"scanclock: {result['verdict']}, confidence {result['confidence']}")])]
