"""The repair loop with real processes: a fix is kept only when it is proven, and nothing is left running."""
import shutil
import subprocess
import sys
import time

import pytest

from rosmedic import session
from rosmedic.model import Confidence, Edit, Finding, Fix, Risk, Severity
from rosmedic.patch import Journal
from rosmedic.session import attempt, compare, is_build, repair
from rosmedic.workspace import Workspace

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="needs Linux")
RUN = "python3 src/a/node.py"
BROKEN = "def go(speed):\n    print(sped)\n\n\ngo(1)\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("AMENT_PREFIX_PATH", "/nowhere")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src/a").mkdir(parents=True)
    (tmp_path / "src/a/package.xml").write_text("<package><name>a</name></package>")
    (tmp_path / "src/a/node.py").write_text(BROKEN)
    return Workspace(tmp_path, "jazzy")


class Model:
    """Stands in for a language model and always gives the same answer."""
    name, model = "fake", "fake"

    def __init__(self, ws, new):
        self.edit, self.asked = Edit(str(ws.root / "src/a/node.py"), "    print(sped)", new), 0

    def diagnose(self, provider, events, ws, command):
        self.asked += 1
        finding = Finding("ai", "wrong name", "sped", Confidence.LIKELY, Severity.ERROR, "x", "run", [])
        finding.fixes = [Fix("model fix", Risk.REVIEW, edits=[self.edit], origin="fake")]
        return finding, type("Request", (), {"removed": {}})()


def with_model(ws, new, monkeypatch, **more):
    model = Model(ws, new)
    monkeypatch.setattr(session.ai, "diagnose", model.diagnose)
    real = session.diagnose

    def no_rule_fixes(*args):  # so that only the model has an idea
        found = real(*args)
        for f in found:
            f.fixes = []
        return found
    monkeypatch.setattr(session, "diagnose", no_rule_fixes)
    return repair(ws, RUN, 10, lambda *_: True, model, build_command="true", **more)


def source(ws):
    return (ws.root / "src/a/node.py").read_text()


def test_good_fix_is_kept(ws, monkeypatch):
    result = with_model(ws, "    print(speed)", monkeypatch)
    assert [s.outcome for s in result.steps] == ["fixed"] and result.last.healthy and "print(speed)" in source(ws)
    Journal(ws).undo(1)
    assert source(ws) == BROKEN


@pytest.mark.parametrize("new", ["    print(spedd)", "    print(sped", "    raise ValueError(sped)"])
def test_useless_or_harmful_fix_is_taken_back(ws, monkeypatch, new):
    result = with_model(ws, new, monkeypatch)
    assert [s.outcome for s in result.steps] == ["undone"] and not result.last.healthy
    assert source(ws) == BROKEN and Journal(ws).records()[0]["state"] == "undone"


def test_fix_that_breaks_the_build_is_taken_back(ws, monkeypatch):
    monkeypatch.setattr(session, "is_build", lambda command: False)
    model = Model(ws, "    print(speed)")
    monkeypatch.setattr(session.ai, "diagnose", model.diagnose)
    result = repair(ws, RUN, 10, lambda f, x, d: x.origin == "fake", model, build_command="! grep -q 'print(speed)' src/a/node.py")
    assert result.steps[-1].outcome == "undone" and "no longer builds" in result.steps[-1].detail and source(ws) == BROKEN


def test_error_that_comes_and_goes_needs_every_run_to_pass(ws, monkeypatch):
    flaky = "    import os; n = os.path.exists('flag'); os.remove('flag') if n else open('flag', 'w').close(); print(sped if n else 1)"
    assert [s.outcome for s in with_model(ws, flaky, monkeypatch, repeat=3).steps] == ["undone"] and source(ws) == BROKEN


def test_declined_fix_changes_nothing(ws):
    result = repair(ws, RUN, 10, lambda *_: False, build_command="true")
    assert all(s.outcome == "declined" for s in result.steps) and source(ws) == BROKEN


def test_ctrl_c_while_checking_takes_the_fix_back(ws, monkeypatch):
    def stop(*_):
        assert "print(speed)" in source(ws)
        raise KeyboardInterrupt
    monkeypatch.setattr(session, "verify", stop)
    with pytest.raises(KeyboardInterrupt):
        with_model(ws, "    print(speed)", monkeypatch)
    assert source(ws) == BROKEN


def test_nothing_is_left_running(ws):
    start = time.monotonic()
    run = attempt(ws, "sleep 987 & exit 3", 20, False)  # like a launch that crashes and abandons its nodes
    assert run.exit == 3 and time.monotonic() - start < 10
    run = attempt(ws, "sleep 987", 1, False)
    assert run.exit is None and run.healthy  # still running when the time is up is normal
    assert not subprocess.run(["pgrep", "-f", "^sleep 987"], capture_output=True, text=True).stdout


def test_a_command_runs_in_the_folder_of_the_user_but_a_build_in_the_workspace(ws, monkeypatch, tmp_path_factory):
    here = tmp_path_factory.mktemp("elsewhere")
    monkeypatch.chdir(here)
    assert str(here) in attempt(ws, "pwd", 5, False).log_path.read_text()
    assert str(ws.root) in session.execute(ws, "pwd", 5, False, "build")[2].read_text()


def test_what_counts_as_a_build():
    assert is_build("colcon build") and is_build("CC=clang colcon --log-base x build --packages-select a") and is_build("colcon test")
    assert not is_build("ros2 launch colcon build.launch.py")


def test_compare_accepts_the_next_error_but_not_an_earlier_one(ws):
    def run(*rules):
        found = [Finding(r, r, "", Confidence.LIKELY, Severity.ERROR, "k", phase, []) for r, phase in rules]
        return session.Run("x", 1, 1, None, None, found)
    old = run(("a", "launch"))
    assert compare(old, run(("b", "run")), old.findings[0], set())[0] == "progress"
    assert compare(old, run(("b", "build")), old.findings[0], set())[0] == "undone"
    assert compare(old, run(("a", "launch")), old.findings[0], set())[0] == "undone"
    assert compare(old, run(), old.findings[0], set())[0] == "undone"  # no message, but still a bad exit code
