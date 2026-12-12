"""resolve_podcast refuses a query that ties several podcasts (issue #16)."""

from __future__ import annotations

import types

import httpx
import pytest

from pocketcasts_mcp import client
from tests import fakes

PODCAST_LIST = "/user/podcast/list"
DAILY = ("pod-daily", "The Daily")
DAILY_SHOW = ("pod-daily-show", "The Daily Show")
TECH = ("pod-tech", "Daily Tech News")


def subscribe(api, *podcasts):
    api.route(PODCAST_LIST, fakes.podcast_list_reply(list(podcasts)))


def test_ambiguous_error_names_every_candidate(pc, api):
    subscribe(api, DAILY_SHOW, TECH)

    with pytest.raises(client.PocketCastsError) as exc_info:
        pc.resolve_podcast("daily")

    message = str(exc_info.value)
    assert "more than one" in message
    assert "pod-daily-show" in message
    assert "pod-tech" in message
    assert "uuid" in message


def test_two_podcasts_with_the_same_title_are_ambiguous(pc, api):
    subscribe(api, ("pod-1", "Same Name"), ("pod-2", "Same Name"))

    with pytest.raises(client.PocketCastsError, match="more than one"):
        pc.resolve_podcast("same name")
    assert pc.resolve_podcast("pod-2") == ("pod-2", "Same Name")


def test_exact_title_still_beats_substring_ties(pc, api):
    subscribe(api, DAILY_SHOW, DAILY, TECH)

    assert pc.resolve_podcast("the daily") == DAILY


def test_longer_query_that_matches_one_title_resolves(pc, api):
    subscribe(api, DAILY_SHOW, TECH)

    assert pc.resolve_podcast("daily tech") == TECH


def test_uuid_of_a_tied_podcast_resolves(pc, api):
    subscribe(api, DAILY_SHOW, TECH)

    assert pc.resolve_podcast("pod-tech") == TECH


def test_no_match_is_still_reported_as_no_match(pc, api):
    subscribe(api, DAILY_SHOW, TECH)

    with pytest.raises(client.PocketCastsError, match="No subscribed podcast"):
        pc.resolve_podcast("Radiolab")


def test_no_subscriptions_is_reported_as_no_match(pc, api):
    subscribe(api)

    with pytest.raises(client.PocketCastsError, match="No subscribed podcast"):
        pc.resolve_podcast("daily")


def test_ambiguous_stale_match_is_refused_when_refetch_fails(
    pc, api, monkeypatch
):
    now = [1000.0]
    monkeypatch.setattr(
        client, "time", types.SimpleNamespace(monotonic=lambda: now[0])
    )
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply([DAILY_SHOW, TECH]),
        httpx.Response(503, text="unavailable"),
    )
    pc.resolve_podcast("pod-tech")
    now[0] += client.TITLES_REFETCH_MIN_INTERVAL_SECONDS

    with pytest.raises(client.PocketCastsError, match="more than one"):
        pc.resolve_podcast("daily")
    # The fill plus the failed refetch: the tie was not just read from the
    # cache.
    assert len(api.calls_to(PODCAST_LIST)) == 2


def test_refetch_that_removes_the_tie_resolves(pc, api, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(
        client, "time", types.SimpleNamespace(monotonic=lambda: now[0])
    )
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply([DAILY_SHOW, TECH]),
        fakes.podcast_list_reply([TECH]),
    )
    pc.resolve_podcast("pod-tech")
    now[0] += client.TITLES_REFETCH_MIN_INTERVAL_SECONDS

    assert pc.resolve_podcast("daily") == TECH
