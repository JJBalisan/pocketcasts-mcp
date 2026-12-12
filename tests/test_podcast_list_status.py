"""HTTP status handling for /user/podcast/list failures (issue #18)."""

from __future__ import annotations

import types

import httpx
import pytest
from api_pocketcasts import exceptions as pc_exceptions

from pocketcasts_mcp import client
from tests import fakes

PODCAST_LIST = "/user/podcast/list"
SUBSCRIBED = [("pod-a", "Podcast A")]


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_outage_is_a_plain_http_error_without_refresh(pc, api, status):
    api.route(PODCAST_LIST, httpx.Response(status, text="y" * 500))

    with pytest.raises(client.PocketCastsError) as exc_info:
        pc.podcast_titles()

    message = str(exc_info.value)
    assert message.startswith(f"Pocket Casts HTTP {status}: ")
    assert "y" * 200 in message
    assert "y" * 201 not in message
    assert "pocketcasts-mcp-auth" not in message
    assert api.tokens_issued == 1
    assert len(api.calls_to(PODCAST_LIST)) == 1


def test_401_twice_still_says_log_in_again(pc, api):
    api.route(PODCAST_LIST, httpx.Response(401))

    with pytest.raises(client.PocketCastsError, match="pocketcasts-mcp-auth"):
        pc.subscriptions()
    assert api.tokens_issued == 2
    assert len(api.calls_to(PODCAST_LIST)) == 2


def test_401_then_success_refreshes_for_subscriptions(pc, api):
    api.route(
        PODCAST_LIST,
        httpx.Response(401),
        fakes.podcast_list_reply(SUBSCRIBED),
    )

    assert pc.subscriptions()["returned"] == 1
    assert api.tokens_issued == 2


def test_outage_then_recovery_fills_the_cache(pc, api):
    api.route(
        PODCAST_LIST,
        httpx.Response(503, text="busy"),
        fakes.podcast_list_reply(SUBSCRIBED),
    )

    with pytest.raises(client.PocketCastsError):
        pc.podcast_titles()
    assert pc.podcast_titles() == dict(SUBSCRIBED)
    assert api.tokens_issued == 1


@pytest.mark.parametrize(
    "auth_error",
    [
        pc_exceptions.PocketCastsAuthError(
            "x", details={"status_code": 503, "response": "busy"}
        ),
        pc_exceptions.PocketCastsTokenExpiredError(
            details={"status_code": 429}
        ),
    ],
    ids=["auth-error-503", "token-expired-429"],
)
def test_library_auth_error_with_non_401_status_is_not_retried(pc, auth_error):
    tokens = []

    def fn(token):
        tokens.append(token)
        raise auth_error

    with pytest.raises(client.PocketCastsError) as exc_info:
        pc._call(fn)
    assert "pocketcasts-mcp-auth" not in str(exc_info.value)
    assert tokens == ["tok-1"]


@pytest.mark.parametrize(
    "auth_error",
    [
        pc_exceptions.PocketCastsAuthError("x", details={"status_code": 401}),
        pc_exceptions.PocketCastsAuthError("x", details={"response": "?"}),
        pc_exceptions.PocketCastsAuthError("Not authenticated."),
    ],
    ids=["status-401", "no-status", "no-details"],
)
def test_library_auth_error_without_other_status_is_retried(pc, auth_error):
    tokens = []

    def fn(token):
        tokens.append(token)
        if len(tokens) == 1:
            raise auth_error
        return "ok"

    assert pc._call(fn) == "ok"
    assert tokens == ["tok-1", "tok-2"]


def test_stale_lookup_falls_back_without_refresh_on_outage(
    pc, api, monkeypatch
):
    now = [1000.0]
    monkeypatch.setattr(
        client, "time", types.SimpleNamespace(monotonic=lambda: now[0])
    )
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply([("pod-h", "Hardcore History")]),
        httpx.Response(503, text="busy"),
    )
    pc.podcast_titles()
    now[0] += client.TITLES_REFETCH_MIN_INTERVAL_SECONDS

    assert pc.resolve_podcast("hardcore") == ("pod-h", "Hardcore History")
    assert api.tokens_issued == 1
    # The fill plus the failed refetch: the fallback was not just a cache hit.
    assert len(api.calls_to(PODCAST_LIST)) == 2
