"""Credential handling for the Pocket Casts MCP server.

Only the refresh token and the account email are persisted, in the macOS
Keychain via `keyring` (service "pocketcasts-mcp"). The password is used once,
in the interactive `pocketcasts-mcp-auth` command, and never stored. The
access token lives in memory only and is re-derived from the refresh token.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import logging
import sys
import threading
import time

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

    Raised for 5xx, 429 and other statuses, network errors and unreadable
    replies. The stored session may still be fine, so logging in again
    would not help; the next use retries the refresh.
    """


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
    A lock lets one thread refresh while the others wait for its token.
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
            RefreshUnavailableError: Pocket Casts or the network failed.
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
            RefreshUnavailableError: Pocket Casts or the network failed.
        """
        with self._lock:
            return self._refresh()

    def _refresh(self) -> str:
        # Callers hold self._lock.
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
    try:
        user = pc_auth.login_pocket_casts(email, password)
    except pc_exceptions.PocketCastsAuthError as e:
        print(f"Login failed: {e}", file=sys.stderr)
        return 1
    finally:
        del password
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
    email = stored_email()
    if not stored_refresh_token():
        print(AUTH_HINT, file=sys.stderr)
        return 1
    try:
        TokenManager().refresh()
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
        forget_session()
        print("Stored Pocket Casts session removed.")
        return 0
    return _login_interactive()


if __name__ == "__main__":
    sys.exit(main())
