"""Reading logs, judging them, and reporting."""
import gzip
import json
import re
from pathlib import Path

import pytest

from rosmedic.engine import diagnose, roots
from rosmedic.model import Severity
from rosmedic.reader import Reader, os_logs
from rosmedic.report import as_json, as_sarif, html_report, text_report, Style
from rosmedic.workspace import Workspace, closest

CORPUS = Path(__file__).parent / "corpus"
CASES = sorted([*CORPUS.glob("*.json"), *(CORPUS.parent / "heldout").glob("*.json")])


@pytest.mark.parametrize("meta", CASES, ids=lambda p: p.stem)
def test_recorded_failures_without_their_workspace(meta):
    """Even on a computer without ROS or the source, the log alone must lead to the right cause."""
    info = json.loads(meta.read_text())
    found = diagnose(Reader().read_file(meta.with_suffix(".log")), Workspace(None, info["distro"]), info["command"])
    assert [f.rule for f in roots(found)][:1] == ([info["cause"]] if info["cause"] else [])


def test_repeats_are_folded_and_memory_stays_small(tmp_path):
    path = tmp_path / "big.log.gz"
    with gzip.open(path, "wt") as out:
        for i in range(200_000):
            out.write(f"[lidar-1] [WARN] [{1700000000 + i * 0.01:.6f}] [lidar]: dropped packet {i}\n")
    log = Reader().read_file(path)
    assert len(log.events) == 1 and log.events[0].count == 200_000 and log.lines == 200_000
    assert log.events[0].last_stamp - log.events[0].stamp == pytest.approx(1999.99)


def test_mixed_output_of_two_processes_is_kept_apart():
    text = """[a-1] Traceback (most recent call last):
[b-2] [ERROR] [1700000000.1] [b]: broken sensor
[a-1]   File "/x/a.py", line 3, in f
[a-1]     g()
[b-2] [ERROR] [1700000000.2] [b]: broken motor
[a-1] ValueError: bad: value"""
    log = Reader().read_text(text)
    trace = next(e for e in log.events if e.kind == "traceback")
    assert trace.data["type"] == "ValueError" and trace.data["message"] == "bad: value" and "sensor" not in trace.text and len(log.events) == 3


def test_ctrl_c_is_not_a_fault_but_a_crash_during_shutdown_is_reported():
    text = """[WARNING] [launch]: user interrupted with ctrl-c (SIGINT)
[a-1] Traceback (most recent call last):
[a-1]   File "/x/a.py", line 3, in f
[a-1] KeyboardInterrupt
[ERROR] [a-1]: process has died [pid 5, exit code -2, cmd 'a'].
"""
    assert diagnose(Reader().read_text(text), Workspace(None, "jazzy")) == []
    found = diagnose(Reader().read_text(text + "[ERROR] [b-2]: process has died [pid 6, exit code -11, cmd '/opt/x/b'].\n"), Workspace(None, "jazzy"))
    assert [f.rule for f in found] == ["crash"] and found[0].severity is Severity.WARN and "shutting down" in found[0].title


def test_nodes_that_got_a_signal_mean_shutdown():
    """Launch does not always print that it was stopped; seen with real Kinova logs."""
    stop = "".join(f"[{p}] [INFO] [1700000000.0] [rclcpp]: signal_handler(SIGINT/SIGTERM)\n" for p in ("a-1", "b-2"))
    crash = "[ERROR] [b-2]: process has died [pid 6, exit code -11, cmd '/opt/ros/jazzy/lib/x/b'].\n"
    assert roots(diagnose(Reader().read_text(stop + crash), Workspace(None, "jazzy"))) == []
    assert [f.rule for f in roots(diagnose(Reader().read_text(crash + stop), Workspace(None, "jazzy")))] == ["crash"]
    assert Reader().read_text(crash).distro == "jazzy"


def test_unknown_errors_are_shown_not_guessed():
    found = diagnose(Reader().read_text("[x-1] [ERROR] [1700000000.0] [x]: flux capacitor underrun\n"), Workspace(None, "jazzy"))
    assert [f.rule for f in found] == ["unexplained"] and "flux capacitor" in found[0].evidence[0].text and not found[0].fixes


@pytest.mark.parametrize("text", ["", "\0\0\xff binary", "[", "[INFO]", "Traceback (most recent call last):", "CMake Error at", "a:1: error: ", "[a-1] " * 50, "é" * 30000])
def test_odd_input_never_crashes(text):
    diagnose(Reader().read_text(text), Workspace(None, ""))


def test_log_folders(tmp_path):
    (tmp_path / "log/latest_build/pkg").mkdir(parents=True)
    (tmp_path / "log/latest_build/pkg/stdout_stderr.log").write_text("x\n")
    assert os_logs(tmp_path / "log") == [(tmp_path / "log/latest_build/pkg/stdout_stderr.log", "pkg")]
    for name in ("2026-01-01", "2026-01-02"):
        (tmp_path / "ros" / name).mkdir(parents=True)
        (tmp_path / "ros" / name / "launch.log").write_text("x\n")
    assert os_logs(tmp_path / "ros")[0][0].name == "launch.log"


def test_reports_escape_what_the_log_says():
    evil = "<script>alert(1)</script>"
    log = Reader().read_text(f"[x-1] [ERROR] [1700000000.0] [x]: {evil}\n[x-1] [WARN] [1700000003.0] [x]: {evil} \"q\"\n")
    found = diagnose(log, Workspace(None, "jazzy"))
    page = html_report(found, log)
    assert evil not in page and "&lt;script&gt;" in page and "<svg" in page and not re.search(r"(?:src|href)=\"http", page)
    assert json.loads(as_json(found, log))["healthy"] is False and json.loads(as_sarif(found, {}))["version"] == "2.1.0"
    assert "flux" not in text_report(found, Style(False))


def test_closest_refuses_ties():
    assert closest("monitr", ["monitor", "driver"]) == "monitor"
    assert closest("cam", ["cam1", "cam2"]) == "" and closest("abc", ["xyz"]) == ""


def test_a_program_the_launch_file_needs_is_missing():
    text = "[ERROR] [launch]: Caught exception in launch (see debug for traceback): file not found: [Errno 2] No such file or directory: 'xacro'\n"
    first = roots(diagnose(Reader().read_text(text), Workspace(None, "jazzy"), "ros2 launch robo_bringup bringup.launch.py"))[0]
    assert first.title == "The program xacro is missing"
    assert first.fixes[0].commands == ["sudo apt install ros-jazzy-xacro"]
