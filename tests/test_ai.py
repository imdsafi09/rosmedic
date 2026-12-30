"""The model layer, tested against a local server that records requests.  Nothing leaves the computer."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from rosmedic import ai
from rosmedic.model import Confidence, Risk
from rosmedic.patch import plan
from rosmedic.reader import Reader
from rosmedic.redact import Redactor, may_send
from rosmedic.workspace import Workspace

ANSWER = {"title": "Wrong attribute", "cause": "speed is misspelled.", "confidence": "high", "quotes": ["AttributeError: 'Drive' object has no attribute 'sped'"],
          "edits": [{"path": "src/drive/drive/node.py", "old_text": "        return self.sped", "new_text": "        return self.speed"}], "commands": [], "files_needed": []}


@pytest.fixture
def server():
    """Answers like the Claude API and like Ollama, with whatever `server.answers` holds."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.reply({"models": [{"name": "tiny:1b"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            box.requests.append((self.path, dict(self.headers), body))
            answer = box.answers.pop(0)
            if isinstance(answer, int):
                self.send_response(answer)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"type":"error","error":{"type":"authentication_error","message":"bad key"}}')
            elif self.path.startswith("/api/chat"):
                self.reply({"message": {"content": answer if isinstance(answer, str) else json.dumps(answer)}, "done_reason": "stop"})
            else:
                stop = "refusal" if answer == "refusal" else "end_turn"
                text = [] if answer == "refusal" else [{"type": "text", "text": json.dumps(answer)}]
                self.reply({"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": text, "stop_reason": stop,
                            "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})

        def reply(self, data):
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

    box = HTTPServer(("127.0.0.1", 0), Handler)
    box.requests, box.answers = [], []
    box.url = f"http://127.0.0.1:{box.server_port}"
    threading.Thread(target=box.serve_forever, daemon=True).start()
    yield box
    box.shutdown()


@pytest.fixture
def case(tmp_path):
    folder = tmp_path / "src/drive/drive"
    folder.mkdir(parents=True)
    (folder.parent / "package.xml").write_text("<package><name>drive</name></package>")
    (folder / "node.py").write_text("PASSWORD = 'hunter2222'\nclass Drive:\n    def get(self):\n        return self.sped\n")
    (folder / "other.py").write_text("x = 1\n")
    (folder / ".env").write_text("KEY=1")
    ws = Workspace(tmp_path, "jazzy")
    log = Reader().read_text(f'Traceback (most recent call last):\n  File "{tmp_path.as_posix()}/src/drive/drive/node.py", line 4, in get\n    return self.sped\nAttributeError: \'Drive\' object has no attribute \'sped\'\n')
    return ws, log.events


def claude(server):
    anthropic = pytest.importorskip("anthropic")
    return ai.Claude(client=anthropic.Anthropic(api_key="test", base_url=server.url, max_retries=0))


@pytest.mark.parametrize("which", ["claude", "ollama"])
def test_answer_becomes_an_exact_edit(server, case, which):
    ws, events = case
    provider = claude(server) if which == "claude" else ai.Ollama(url=server.url)
    server.answers = [ANSWER]
    finding, request = ai.diagnose(provider, events, ws)
    assert finding.confidence is Confidence.LIKELY  # a model alone never confirms
    (fix,) = finding.fixes
    assert fix.risk is Risk.REVIEW and fix.origin == which
    ((_, after),) = plan(fix.edits, ws).values()
    assert b"return self.speed" in after
    assert "hunter2222" not in json.dumps(server.requests[0][2]) and request.removed["password"] == 1


def test_claude_request_shape(server, case):
    ws, events = case
    server.answers = [ANSWER]
    ai.diagnose(claude(server), events, ws)
    path, headers, body = server.requests[0]
    assert path.startswith("/v1/messages") and body["model"] == "claude-opus-5-6"
    assert body["output_config"]["format"]["type"] == "json_schema" and body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in {k.lower(): v for k, v in headers.items()}["anthropic-beta"]
    assert not {"temperature", "top_p", "thinking", "tool_choice"} & set(body)


def test_invented_quotes_lower_the_confidence(server, case):
    ws, events = case
    server.answers = [{**ANSWER, "quotes": ["this line is not in the log at all"]}]
    finding, _ = ai.diagnose(ai.Ollama(url=server.url), events, ws)
    assert finding.confidence is Confidence.POSSIBLE and any("dropped" in e.text for e in finding.evidence)


@pytest.mark.parametrize("path", ["/etc/passwd", "../../outside.py", "src/drive/drive/other.py", "src/drive/drive/.env"])
def test_edits_outside_the_shown_files_are_refused(server, case, path):
    ws, events = case
    server.answers = [{**ANSWER, "edits": [{"path": path, "old_text": "x", "new_text": "y"}]}]
    finding, _ = ai.diagnose(ai.Ollama(url=server.url), events, ws)
    assert not finding.fixes and any("refused" in e.text for e in finding.evidence)


def test_large_edits_and_secret_edits_are_refused(server, case):
    ws, events = case
    for edit in ({"path": "src/drive/drive/node.py", "old_text": "class Drive:", "new_text": "x\n" * 500},
                 {"path": "src/drive/drive/node.py", "old_text": "PASSWORD = <secret>", "new_text": "PASSWORD = ''"}):
        server.answers = [{**ANSWER, "edits": [edit]}]
        assert not ai.diagnose(ai.Ollama(url=server.url), events, ws)[0].fixes


def test_model_may_ask_for_one_more_file_but_not_a_secret_one(server, case):
    ws, events = case
    server.answers = [{**ANSWER, "edits": [], "files_needed": ["src/drive/drive/other.py", "src/drive/drive/.env", "../../../etc/passwd"]}, ANSWER]
    ai.diagnose(ai.Ollama(url=server.url), events, ws)
    second = server.requests[1][2]["messages"][1]["content"]
    assert 'path="src/drive/drive/other.py"' in second and "KEY=1" not in second and len(server.requests) == 2


@pytest.mark.parametrize("answer,words", [("not json", "valid JSON"), ('{"title": 1}', "no valid 'title'"), ("[]", "wrong shape")])
def test_broken_answers_are_errors_not_crashes(server, case, answer, words):
    ws, events = case
    server.answers = [answer]
    with pytest.raises(ai.AIError, match=words):
        ai.diagnose(ai.Ollama(url=server.url), events, ws)


def test_claude_errors_are_explained(server, case):
    ws, events = case
    for answer, words in ((401, "sign-in"), (429, "rate limited"), (500, "error"), ("refusal", "refusal")):
        server.answers = [answer]
        with pytest.raises(ai.AIError, match=words):
            ai.diagnose(claude(server), events, ws)


def test_no_server(case):
    with pytest.raises(ai.AIError, match="No Ollama server"):
        ai.Ollama(url="http://127.0.0.1:9")


def test_ollama_host_as_the_server_uses_it(monkeypatch):
    monkeypatch.setattr(ai.Ollama, "_first_model", lambda self: "x")
    for given, want in (("0.0.0.0", "http://127.0.0.1:11434"), ("box:5000", "http://box:5000"), ("https://ai.example.com", "https://ai.example.com"), ("", "http://127.0.0.1:11434")):
        monkeypatch.setenv("OLLAMA_HOST", given)
        assert ai.Ollama().url == want


def test_no_credentials(case, monkeypatch, tmp_path):
    pytest.importorskip("anthropic")
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "APPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    ws, events = case
    with pytest.raises(ai.AIError, match="sign-in"):
        ai.diagnose(ai.Claude(), events, ws)


FAKE = "a1B2c3D4" * 5  # not a real key; joined here so that no secret scanner stops at this file


@pytest.mark.parametrize("secret", ["sk-" + "ant-api03-" + FAKE, "ghp" + "_" + FAKE[:36], "password: hunter2hunter2", "https://" + "bob:hunter2pw" + "@git.example.com/x",
                                    "someone@example.com", "192.168.1.20", "aa:bb:cc:dd:ee:ff", "/home/jane/ws", "Authorization: Bearer abc.def", "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"])
def test_secrets_are_removed(secret):
    text = Redactor()(f"before {secret} after")
    assert text.startswith("before ") and "<" in text
    for part in ("hunter2", FAKE[:20], "someone@", "192.168", "aa:bb", "jane", "abc.def", "\nabc"):
        assert part not in text


@pytest.mark.parametrize("text", ["127.0.0.1", "version 1.2.3", "token count: 5", "at line 12:30:45", "ros2 topic /tf"])
def test_ordinary_text_is_kept(text):
    assert Redactor()(text) == text


def test_secret_files_are_never_sent():
    assert not any(may_send(p) for p in (".env", "a/.env.local", "keys/robot.pem", "id_rsa", "config/secrets.yaml", "credentials.json"))
    assert may_send("config/params.yaml")
