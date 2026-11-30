"""Best-effort podcast titles in Up Next results (issue #19)."""

from __future__ import annotations

import logging

import httpx
import pytest

from pocketcasts_mcp import client
from tests import fakes

PODCAST_LIST = "/user/podcast/list"
QUEUED = ["ep-playing", "ep-2", "ep-target"]
SUBSCRIBED = [("pod-aaaa", "Podcast A")]


@pytest.fixture
def queue(api):
    up_next = fakes.FakeUpNext([fakes.queue_entry(u) for u in QUEUED])
    up_next.install(api)
    return up_next


def titles_of(result):
    return [r["podcast_title"] for r in result["episodes"]]


def test_up_next_read_survives_a_title_outage(pc, api, queue):
    api.route(PODCAST_LIST, httpx.Response(503, text="busy"))

    result = pc.up_next()

    assert [r["uuid"] for r in result["episodes"]] == QUEUED
    assert titles_of(result) == [None, None, None]


def test_failed_title_fetch_is_retried_on_the_next_call(pc, api, queue):
    api.route(
        PODCAST_LIST,
        httpx.Response(503, text="busy"),
        fakes.podcast_list_reply(SUBSCRIBED),
    )

    assert titles_of(pc.up_next()) == [None, None, None]
    assert titles_of(pc.up_next()) == ["Podcast A"] * 3
    assert len(api.calls_to(PODCAST_LIST)) == 2


def test_title_outage_is_logged(pc, api, queue, caplog):
    api.route(PODCAST_LIST, httpx.Response(503, text="busy"))

    with caplog.at_level(logging.WARNING, logger=client.__name__):
        pc.remove(["ep-2"])

    assert "503" in caplog.text


def test_401_on_titles_after_a_write_still_refreshes(pc, api, queue):
    api.route(
        PODCAST_LIST,
        httpx.Response(401),
        fakes.podcast_list_reply(SUBSCRIBED),
    )

    result = pc.remove(["ep-2"])

    assert titles_of(result) == ["Podcast A", "Podcast A"]
    assert api.tokens_issued == 2


def test_warm_cache_titles_are_used_without_refetch(pc, api, queue):
    api.route(
        PODCAST_LIST,
        fakes.podcast_list_reply(SUBSCRIBED),
        httpx.Response(503, text="busy"),
    )
    pc.podcast_titles()

    result = pc.remove(["ep-2"])

    assert titles_of(result) == ["Podcast A", "Podcast A"]
    assert len(api.calls_to(PODCAST_LIST)) == 1


def test_failed_write_is_still_reported(pc, api, queue):
    api.route(PODCAST_LIST, httpx.Response(503, text="busy"))
    api.route("/user/episode", fakes.user_episode_reply("ep-new"))
    api.route("/up_next/play_next", httpx.Response(503, text="write broke"))

    with pytest.raises(client.PocketCastsError, match="write broke"):
        pc.add("ep-new")
    assert queue.uuids() == QUEUED


def test_failed_episode_lookup_is_still_reported(pc, api, queue):
    api.route(PODCAST_LIST, httpx.Response(503, text="busy"))
    api.route("/user/episode", httpx.Response(404, text=""))

    with pytest.raises(client.PocketCastsError):
        pc.add("ep-missing")
    assert queue.uuids() == QUEUED


def test_failed_queue_read_is_still_reported(pc, api):
    api.route(PODCAST_LIST, fakes.podcast_list_reply(SUBSCRIBED))
    api.route("/up_next/list", httpx.Response(503, text="list broke"))

    with pytest.raises(client.PocketCastsError, match="list broke"):
        pc.up_next()


def test_unexpected_error_in_title_lookup_is_not_swallowed(
    pc, api, queue, monkeypatch
):
    def broken(refresh=False):
        raise ValueError("bug")

    monkeypatch.setattr(pc, "podcast_titles", broken)

    with pytest.raises(ValueError, match="bug"):
        pc.up_next()


def test_move_via_remove_and_readd_survives_a_title_outage(pc, api):
    up_next = fakes.FakeUpNext(
        [fakes.queue_entry(u) for u in QUEUED], play_next_moves=False
    )
    up_next.install(api)
    api.route(PODCAST_LIST, httpx.Response(503, text="busy"))
    api.route("/user/episode", fakes.user_episode_reply("ep-target"))

    result = pc.move_to_front("ep-target")

    assert up_next.uuids() == ["ep-playing", "ep-target", "ep-2"]
    assert result["moved_to_front"] == "Title ep-target"
    assert titles_of(result) == [None, None, None]
