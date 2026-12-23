"""Child process for test_session_lock.py: one real refresh, all fakes.

Run as `python -m tests.session_worker <port>`. PYTHON_KEYRING_BACKEND names
FileKeyring below, so the real keychain is never opened, and httpx.post can
reach the fake server on 127.0.0.1 only.
"""

import fcntl
import os
import pathlib
import sys

import httpx
import keyring.backend

from pocketcasts_mcp import auth


class FileKeyring(keyring.backend.KeyringBackend):
    """Keeps each entry in one file under $FAKE_KEYRING_DIR."""

    priority = 1

    def _path(self, key):
        return pathlib.Path(os.environ["FAKE_KEYRING_DIR"], key)

    def get_password(self, service, username):
        path = self._path(username)
        return path.read_text() if path.exists() else None

    def set_password(self, service, username, password):
        temp = self._path(f"{username}.{os.getpid()}")
        temp.write_text(password)
        temp.replace(self._path(username))


def main():
    server = f"http://127.0.0.1:{int(sys.argv[1])}"
    real_post, real_flock = httpx.post, fcntl.flock
    blocked = False

    def post(url, **kwargs):
        # The server's barrier decides the timing, not the library's timeout.
        kwargs["timeout"] = 60
        path = httpx.URL(url).path
        return real_post(server + path, trust_env=False, **kwargs)

    def flock(fd, operation):
        nonlocal blocked
        try:
            real_flock(fd, operation)
        except BlockingIOError:
            if not blocked:
                blocked = True
                post("/blocked", json={})
            raise

    httpx.post, fcntl.flock = post, flock
    sys.stdout.write(auth.TokenManager().refresh())


if __name__ == "__main__":
    main()
