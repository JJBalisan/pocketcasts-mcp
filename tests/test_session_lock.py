"""Issue #48: separate processes must not spend the same refresh token."""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import subprocess
import sys
import threading

import httpx
import pytest

from pocketcasts_mcp import auth
from tests import fakes, test_auth_cli

TOKEN = fakes.REFRESH_ENDPOINT
REFRESH_KEY = (auth.SERVICE, auth.KEY_REFRESH)
REPO = pathlib.Path(__file__).resolve().parent.parent
terminal = test_auth_cli.terminal


class Handler(http.server.BaseHTTPRequestHandler):
    """Rotates the refresh token at each use and refuses a spent one."""

    def do_POST(self):  # noqa: N802 - name set by http.server.
        srv = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sent = body.get("refreshToken")
        if sent == "rt-0":
            srv.received.set()
        if sent == "rt-0" or self.path == "/blocked":
            # Both processes are here: each sent the first token, or one sent
            # it and the other found the lock taken.
            srv.clash.wait(60)
        status, reply = 200, {}
        if self.path == TOKEN:
            with srv.mutex:
                if sent == f"rt-{srv.issued}":
                    srv.issued += 1
                    n = srv.issued
                    reply = fakes.token_reply(f"tok-{n}", refresh=f"rt-{n}")
                else:
                    status, reply = 400, {"error": "invalid_grant"}
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.clash = threading.Barrier(2)
    srv.received = threading.Event()
    srv.mutex = threading.Lock()
    srv.issued = 0
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def spawn(server, tmp_path):
    """Starts processes that refresh once; kills any left at the end."""
    (tmp_path / auth.KEY_REFRESH).write_text("rt-0")
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "FAKE_KEYRING_DIR": str(tmp_path),
        "PYTHON_KEYRING_BACKEND": "tests.session_worker.FileKeyring",
    }
    started = []

    def start():
        process = subprocess.Popen(  # noqa: S603 - fixed test command.
            [
                sys.executable,
                "-m",
                "tests.session_worker",
                str(server.server_port),
            ],
            cwd=REPO,
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )
        started.append(process)
        return process

    yield start
    for process in started:
        process.kill()
        process.communicate()


@pytest.fixture
def hung(spawn, server, monkeypatch):
    """A process stuck in the middle of its refresh."""
    monkeypatch.setattr(auth, "LOCK_WAIT_SECONDS", 0.2, raising=False)
    process = spawn()
    assert server.received.wait(60)
    return process


def test_two_processes_both_end_signed_in(spawn, server, tmp_path):
    processes = [spawn(), spawn()]
    tokens = {p.communicate(timeout=90)[0] for p in processes}

    assert [p.returncode for p in processes] == [0, 0]
    assert tokens == {"tok-1", "tok-2"}
    assert (tmp_path / auth.KEY_REFRESH).read_text() == "rt-2"


def test_hung_holder_is_a_retryable_error(hung, pc, api, fake_keyring):
    with pytest.raises(auth.RefreshUnavailableError) as exc_info:
        auth.TokenManager().refresh()

    assert "pocketcasts-mcp-auth" not in str(exc_info.value)
    assert api.calls == []
    assert fake_keyring.writes == []


@pytest.mark.parametrize("args", [["--check"], ["--logout"], []])
def test_auth_command_waits_for_the_lock(
    hung, terminal, api, fake_keyring, capsys, args
):
    api.route(test_auth_cli.LOGIN, fakes.token_reply("t", refresh="rt-login"))

    assert auth.main(args) == 1

    out = capsys.readouterr()
    assert out.out == ""
    assert "Try again shortly" in out.err
    assert fake_keyring.entries[REFRESH_KEY] == fakes.STORED_REFRESH


def test_killed_holder_frees_the_lock(hung):
    hung.kill()  # SIGKILL, as kill -9.
    hung.wait()

    assert auth.TokenManager().refresh() == "tok-1"


def test_refused_token_is_retried_once_with_a_newer_one(api, fake_keyring):
    # A server without the lock stores its token while ours is refused.
    def refuse(request):
        fake_keyring.entries[REFRESH_KEY] += "+"
        return httpx.Response(400, json={"error": "invalid_grant"})

    api.route(TOKEN, refuse, fakes.token_reply("tok-new", refresh="rt-new"))
    assert auth.TokenManager().refresh() == "tok-new"
    sent = [c.body["refreshToken"] for c in api.calls_to(TOKEN)]
    assert sent == [fakes.STORED_REFRESH, fakes.STORED_REFRESH + "+"]
    assert fake_keyring.entries[REFRESH_KEY] == "rt-new"

    api.calls.clear()
    api.route(TOKEN, refuse)
    with pytest.raises(auth.NotLoggedIn):
        auth.TokenManager().refresh()
    assert len(api.calls) == 2  # Once more, not for ever.
