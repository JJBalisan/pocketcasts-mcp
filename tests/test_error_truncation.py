"""Library error details are truncated in user-facing messages (#26).

PocketCastsAPIError.__str__ embeds its whole details dict, which can hold a
full HTML error page. Messages that quote it keep only a short prefix.
"""

from __future__ import annotations

import httpx
import pytest
from api_pocketcasts import exceptions as pc_exceptions

from pocketcasts_mcp import auth, client
from tests import fakes

PAGE = "<html>" + "x" * 5000 + "</html>"
LIMIT = 600  # Generous: the fixed wording plus a 200-character quote.


def api_error(status=None):
    details = {"response": PAGE}
    if status is not None:
        details["status_code"] = status
    return pc_exceptions.PocketCastsAPIError("api_error", "Broke", details)


def test_api_error_is_truncated(pc):
    def fn(token):
        raise api_error()

    with pytest.raises(client.PocketCastsError) as exc_info:
        pc._call(fn)
    message = str(exc_info.value)
    assert "Pocket Casts API error" in message
    assert len(message) < LIMIT


def test_auth_error_after_refresh_is_truncated(pc):
    def fn(token):
        raise api_error(401)

    with pytest.raises(client.PocketCastsError) as exc_info:
        pc._call(fn)
    message = str(exc_info.value)
    assert "pocketcasts-mcp-auth" in message
    assert len(message) < LIMIT


def test_refused_refresh_token_message_is_truncated(api):
    api.route(fakes.REFRESH_ENDPOINT, httpx.Response(401, text=PAGE))

    with pytest.raises(auth.NotLoggedIn) as exc_info:
        auth.TokenManager().refresh()
    message = str(exc_info.value)
    assert "pocketcasts-mcp-auth" in message
    assert len(message) < LIMIT


def test_refused_refresh_reaches_the_tool_truncated(pc, api):
    api.route(fakes.REFRESH_ENDPOINT, httpx.Response(400, text=PAGE))

    with pytest.raises(client.PocketCastsError) as exc_info:
        pc.podcast_titles()
    assert len(str(exc_info.value)) < LIMIT


def test_short_messages_are_kept_whole():
    assert auth.brief_error(ValueError("short")) == "short"
