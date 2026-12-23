"""Credential handling for the Pocket Casts MCP server.

Only the refresh token and the account email are persisted, in the macOS
Keychain via `keyring` (service "pocketcasts-mcp"). The password is used once,
in the interactive `pocketcasts-mcp-auth` command, and never stored. The
access token lives in memory only and is re-derived from the refresh token.

Each client starts its own server process on the same keychain entry, so
session_lock keeps two of them from spending one refresh token.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import getpass
import logging
import os
import pathlib
import sys
import threading
import time
from collections.abc import Iterator

import httpx
import keyring
from api_pocketcasts import exceptions as pc_exceptions
from api_pocketcasts.endpoints import auth as pc_auth

SERVICE = "pocketcasts-mcp"
KEY_REFRESH = "refresh_token"
KEY_EMAIL = "email"
AUTH_HINT = (
    "No Pocket Casts session in the keychain. Run `pocketcasts-mcp-auth` "
    "from a terminal to log in."
)

# /user/token statuses that mean the refresh token itself was refused.
_REFUSED_STATUSES = (400, 401)

# Holds the lock file, which stays empty. Never delete the file while a server
# runs: a process that made a new one would not see the old one's lock.
LOCK_DIR = pathlib.Path.home() / "Library/Application Support/pocketcasts-mcp"
# Longer than a refresh normally holds the lock: at most two requests, each
# with api-pocketcasts' 10 s limit on connecting and on each read.
LOCK_WAIT_SECONDS = 30.0
_LOCK_POLL_SECONDS = 0.1

log = logging.getLogger(__name__)
# Library errors embed the whole server reply; messages quote this much.
ERROR_TEXT_LIMIT = 200


def brief_error(error: BaseException) -> str:
    """Returns str(error), cut to ERROR_TEXT_LIMIT characters.

    api-pocketcasts errors format their whole details dict, which can hold
    a full HTML error page, into str().
    """
    text = str(error)
    if len(text) <= ERROR_TEXT_LIMIT:
        return text
    return text[:ERROR_TEXT_LIMIT] + "..."


class NotLoggedIn(RuntimeError):  # noqa: N818 - public name; rename deferred
    """No usable Pocket Casts session; the user has to log in again."""


class RefreshUnavailableError(RuntimeError):
    """The token refresh failed for a reason other than a refused token.

    Raised for 5xx, 429 and other statuses, network errors, unreadable
    replies and a session lock that another process keeps. The stored
    session may still be fine, so logging in again would not help; the next
    use retries the refresh.
    """


@contextlib.contextmanager
def session_lock() -> Iterator[None]:
    """Holds the lock on the stored session, across processes.

    The kernel frees it when the process ends, even by SIGKILL. A child
    made by a bare fork() inside the block would keep it too; one that execs
    does not, as Python's descriptors close on exec. Not reentrant: taking it
    again inside the block times out.

    Raises:
        RefreshUnavailableError: Another process kept the lock for
            LOCK_WAIT_SECONDS, or the lock file cannot be opened.
    """
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    try:
        LOCK_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(LOCK_DIR / "session.lock", os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as e:
        raise RefreshUnavailableError(
            f"Cannot open the Pocket Casts session lock ({e})."
        ) from e
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as e:
                if time.monotonic() >= deadline:
                    raise RefreshUnavailableError(
                        "Another process has been using the stored Pocket "
                        f"Casts session for {LOCK_WAIT_SECONDS:g} s. Try "
                        "again shortly; the stored login is untouched."
                    ) from e
            time.sleep(_LOCK_POLL_SECONDS)
        yield
    finally:
        os.close(fd)  # Also unlocks.


def stored_refresh_token() -> str | None:
    """Returns the refresh token saved in the keychain.

    Returns:
        The refresh token, or None when no session is stored.
    """
    return keyring.get_password(SERVICE, KEY_REFRESH)


def stored_email() -> str | None:
    """Returns the account email saved in the keychain.

    Returns:
        The email, or None when no session is stored.
    """
    return keyring.get_password(SERVICE, KEY_EMAIL)


def store_session(email: str, refresh: str) -> None:
    """Saves the account email and refresh token in the keychain.

    Args:
        email: Pocket Casts account email.
        refresh: Refresh token to keep.
    """
    keyring.set_password(SERVICE, KEY_EMAIL, email)
    keyring.set_password(SERVICE, KEY_REFRESH, refresh)


def forget_session() -> None:
    """Deletes the stored email and refresh token; missing entries are fine."""
    for key in (KEY_EMAIL, KEY_REFRESH):
        with contextlib.suppress(keyring.errors.PasswordDeleteError):
            keyring.delete_password(SERVICE, key)


class TokenManager:
    """Holds the access token in memory and refreshes it on demand.

    Thread-safe: the MCP SDK runs tool calls on worker threads, and a
    refresh token must not be spent twice, since Pocket Casts may rotate it.
    A lock lets one thread refresh while the others wait for its token, and
    session_lock does the same between processes.
    """

    def __init__(self) -> None:
        self._access: str | None = None
        # Monotonic seconds; refresh proactively past this.
        self._expires_at: float = 0.0
        self._lock = threading.Lock()

    @property
    def access_token(self) -> str:
        """The current access token, refreshed first if missing or expired.

        Raises:
            NotLoggedIn: No refresh token is stored, or Pocket Casts refused
                it.
            RefreshUnavailableError: Pocket Casts or the network failed, or
                another process kept the session lock.
        """
        with self._lock:
            if self._access is None or time.monotonic() >= self._expires_at:
                self._refresh()
            assert self._access is not None
            return self._access

    def refresh(self) -> str:
        """Exchanges the stored refresh token for a new access token.

        Keeps the access token in memory with its expiry, and stores the
        refresh token again if Pocket Casts rotated it.

        Returns:
            The new access token.

        Raises:
            NotLoggedIn: No refresh token is stored, or Pocket Casts refused
                it.
            RefreshUnavailableError: Pocket Casts or the network failed, or
                another process kept the session lock.
        """
        with self._lock:
            return self._refresh()

    def _refresh(self) -> str:
        # Callers hold self._lock.
        with session_lock():
            return self.refresh_locked()

    def refresh_locked(self, retry: bool = True) -> str:
        """As refresh(), for a caller that holds session_lock.

        Args:
            retry: Try once more if a refused token has been replaced.
        """
        # Read under the lock: another process may just have rotated it.
        stored = stored_refresh_token()
        if not stored:
            raise NotLoggedIn(AUTH_HINT)
        try:
            user = pc_auth.refresh_token(stored)
        except pc_exceptions.PocketCastsAuthError as e:
            # api-pocketcasts (0.1.12, pinned in uv.lock) drops the HTTP
            # status from the error it raises, but raises it inside its
            # `except httpx.HTTPStatusError`, so __context__ keeps the status.
            # tests/test_refresh_boundary.py fails if an upgrade changes that.
            cause = e.__context__
            if isinstance(cause, httpx.HTTPStatusError):
                status = cause.response.status_code
                if status in _REFUSED_STATUSES:
                    # A server from before session_lock may have spent this
                    # token and stored a newer one meanwhile.
                    if retry and stored_refresh_token() not in (None, stored):
                        return self.refresh_locked(retry=False)
                    raise NotLoggedIn(
                        "Pocket Casts refused the stored refresh token "
                        f"({brief_error(e)}). "
                        "Run `pocketcasts-mcp-auth` again."
                    ) from e
                reason = f"HTTP {status}"
            elif cause is not None:
                reason = f"{type(cause).__name__}: {brief_error(cause)}"
            else:
                reason = brief_error(e)
            raise RefreshUnavailableError(
                "Pocket Casts could not refresh the session right now "
                f"({reason}). Try again shortly; the stored login is "
                "untouched."
            ) from e
        self._access = user.access_token
        ttl = int(user.expires_in or 0)
        self._expires_at = (
            time.monotonic() + max(ttl - 60, 60)
            if ttl
            else time.monotonic() + 3600
        )
        # Pocket Casts may rotate the refresh token; keep the newest one.
        if user.refresh_token and user.refresh_token != stored:
            store_session(
                user.email or stored_email() or "", user.refresh_token
            )
            log.info("stored rotated refresh token")
        return self._access

    def invalidate(self, rejected: str | None = None) -> None:
        """Drops the access token so the next use refreshes it.

        Args:
            rejected: The token Pocket Casts refused. If another thread has
                already replaced it, the newer token is kept.
        """
        with self._lock:
            if rejected is not None and rejected != self._access:
                return
            self._access = None
            self._expires_at = 0.0


def _login_interactive() -> int:
    if not sys.stdin.isatty():
        print(
            "Run this from a real terminal; it prompts for your password.",
            file=sys.stderr,
        )
        return 2
    email = input("Pocket Casts email: ").strip()
    password = getpass.getpass("Pocket Casts password (not stored): ")
    # Held from the request to the save, so that a logout cannot report the
    # session removed in between; never while the user types.
    try:
        with session_lock():
            return _login(email, password)
    except RefreshUnavailableError as e:
        print(f"Not logged in: {e}", file=sys.stderr)
        return 1


def _login(email: str, password: str) -> int:
    # Callers hold session_lock.
    try:
        user = pc_auth.login_pocket_casts(email, password)
    except pc_exceptions.PocketCastsAuthError as e:
        print(f"Login failed: {e}", file=sys.stderr)
        return 1
    if not user.refresh_token:
        print(
            "Login succeeded but no refresh token was returned; "
            "cannot continue.",
            file=sys.stderr,
        )
        return 1
    store_session(user.email or email, user.refresh_token)
    print(
        f"Logged in as {user.email or email}. Refresh token saved to the "
        f"keychain (service {SERVICE!r})."
    )
    return 0


def _check() -> int:
    try:
        # All of it under one lock: a sign-in may be replacing the account.
        with session_lock():
            email = stored_email()
            if not stored_refresh_token():
                print(AUTH_HINT, file=sys.stderr)
                return 1
            TokenManager().refresh_locked()
    except (NotLoggedIn, RefreshUnavailableError) as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    print(f"OK: refreshed an access token for {email or 'unknown account'}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Runs the pocketcasts-mcp-auth command.

    Logs in interactively by default; --check verifies the stored session
    and --logout deletes it.

    Args:
        argv: Command-line arguments without the program name; None reads
            sys.argv.

    Returns:
        The process exit code.
    """
    parser = argparse.ArgumentParser(
        prog="pocketcasts-mcp-auth",
        description=(
            "Log in to Pocket Casts once and keep only the refresh token in "
            "the keychain."
        ),
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--check",
        action="store_true",
        help="verify the stored session still works",
    )
    group.add_argument(
        "--logout", action="store_true", help="delete the stored session"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    if args.check:
        return _check()
    if args.logout:
        try:
            with session_lock():
                forget_session()
        except RefreshUnavailableError as e:
            print(f"FAIL: {e}", file=sys.stderr)
            return 1
        print("Stored Pocket Casts session removed.")
        return 0
    return _login_interactive()


if __name__ == "__main__":
    sys.exit(main())
