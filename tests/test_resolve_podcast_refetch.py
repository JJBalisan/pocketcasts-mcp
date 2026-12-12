"""resolve_podcast refetches on a miss or weak match inside the TTL (#14).

A show subscribed after the title cache was filled must be found without
waiting for TITLES_TTL_SECONDS, but the subscription list is fetched at
most once per TITLES_REFETCH_MIN_INTERVAL_SECONDS.
"""

from __future__ import annotations

import types

import httpx
import pytest

from pocketcasts_mcp import client
from tests import fakes

PODCAST_LIST = "/user/podcast/list"

DAILY = ("pod-daily", "The Daily")
HISTORY = ("pod-history", "Hardcore History")
ADDENDUM = ("pod-addendum", "Hardcore History Addendum")


@pytest.fixture
def clock(monkeypatch):
    """A controllable monotonic clock, patched into client.py only."""
    now = [1000.0]
    monkeypatch.setattr(
        client, "time", types.SimpleNamespace(monotonic=lambda: now[0])
    )
    return now


def interval():
    return client.TITLES_REFETCH_MIN_INTERVAL_SECONDS


def list_calls(api):
    return len(api.calls_to(PODCAST_LIST))


def test_interval_is_a_few_seconds_and_inside_the_ttl():
    assert 0 < interval() <= 10
    assert interval() < client.TITLES_TTL_SECONDS


def test_miss_inside_the_ttl_refetches_and_finds_the_new_show(pc, api, clock):
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply([DAILY]),
        fakes.podcast_list_reply([DAILY, HISTORY]),
    )
    pc.subscriptions()
    clock[0] += interval()

    assert pc.resolve_podcast("Hardcore History") == HISTORY
    assert list_calls(api) == 2


def test_weak_match_inside_the_ttl_does_not_resolve_to_an_older_show(
    pc, api, clock
):
    # The issue's failure: the new show's name scores >= 0.6 against an
    # older subscription, which was trusted until the cache was 60 s old.
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply([HISTORY]),
        fakes.podcast_list_reply([HISTORY, ADDENDUM]),
    )
    pc.subscriptions()
    clock[0] += interval()

    assert pc.resolve_podcast("hardcore history addendum") == ADDENDUM


def test_new_subscription_uuid_inside_the_ttl_resolves(pc, api, clock):
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply([DAILY]),
        fakes.podcast_list_reply([DAILY, HISTORY]),
    )
    pc.subscriptions()
    clock[0] += interval()

    assert pc.resolve_podcast("pod-history") == HISTORY


def test_refetches_are_at_most_one_per_interval(pc, api, clock):
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply([DAILY]),
        fakes.podcast_list_reply([DAILY]),
        fakes.podcast_list_reply([DAILY, HISTORY]),
    )
    pc.subscriptions()
    clock[0] += interval()

    with pytest.raises(client.PocketCastsError, match="No subscribed podcast"):
        pc.resolve_podcast("Hardcore History")
    assert list_calls(api) == 2

    # Inside the interval since that refetch: served from the cache.
    clock[0] += interval() - 0.5
    with pytest.raises(client.PocketCastsError, match="No subscribed podcast"):
        pc.resolve_podcast("Hardcore History")
    assert pc.resolve_podcast("the dialy") == DAILY
    assert list_calls(api) == 2

    clock[0] += 0.5
    assert pc.resolve_podcast("Hardcore History") == HISTORY
    assert list_calls(api) == 3


def test_lookup_right_after_a_fill_uses_the_cache(pc, api, clock):
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply([DAILY]),
        fakes.podcast_list_reply([DAILY, HISTORY]),
    )
    pc.subscriptions()

    assert pc.resolve_podcast("the dialy") == DAILY
    assert list_calls(api) == 1


def test_failed_refetch_counts_towards_the_limit(pc, api, clock):
    # An outage must not turn every lookup into another list request.
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply([DAILY]),
        httpx.Response(503, text="unavailable"),
    )
    pc.subscriptions()
    clock[0] += client.TITLES_TTL_SECONDS

    assert pc.resolve_podcast("the dialy") == DAILY
    assert list_calls(api) == 2
    assert pc.resolve_podcast("the dialy") == DAILY
    assert list_calls(api) == 2

    clock[0] += interval()
    assert pc.resolve_podcast("the dialy") == DAILY
    assert list_calls(api) == 3
