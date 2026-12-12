"""move_to_front on the episode now playing leaves it in place (#20)."""

from __future__ import annotations

import httpx
import pytest

from tests import fakes

QUEUED = ["ep-1", "ep-2", "ep-3", "ep-4"]
LIST_DOWN = httpx.Response(503, text="list down")
WRITE_PATHS = ("/up_next/play_next", "/up_next/play_last", "/up_next/remove")


@pytest.fixture
def queue(api):
    """A four-episode queue; ep-1 is playing."""
    up_next = fakes.FakeUpNext([fakes.queue_entry(u) for u in QUEUED])
    up_next.install(api)
    api.route(
        "/user/podcast/list",
        fakes.podcast_list_reply([("pod-aaaa", "Podcast A")]),
    )
    return up_next


def writes(api):
    return [c.path for c in api.calls if c.path in WRITE_PATHS]


def test_playing_episode_stays_at_position_1(pc, api, queue):
    api.route("/user/episode", fakes.user_episode_reply("ep-1"))

    result = pc.move_to_front("ep-1")

    assert queue.uuids() == QUEUED
    assert [r["uuid"] for r in result["episodes"]] == QUEUED
    assert result["moved_to_front"] == "Title ep-1"
    assert "warning" not in result
    # Nothing is written, so play_next cannot demote the playing episode.
    assert writes(api) == []


@pytest.mark.parametrize("play_next_moves", [True, False])
def test_playing_episode_is_not_demoted_either_way_play_next_works(
    pc, api, queue, play_next_moves
):
    # The live behaviour of play_next on a queued episode is unverified,
    # so the check must not depend on it.
    queue.play_next_moves = play_next_moves
    api.route("/user/episode", fakes.user_episode_reply("ep-1"))

    pc.move_to_front("ep-1")

    assert queue.uuids() == QUEUED
    assert writes(api) == []


def test_failed_pre_read_falls_through_to_the_old_path(pc, api, queue):
    api.route("/user/episode", fakes.user_episode_reply("ep-4"))
    api.route("/up_next/list", LIST_DOWN, lambda req: queue._reply())

    result = pc.move_to_front("ep-4")

    assert queue.uuids() == ["ep-1", "ep-4", "ep-2", "ep-3"]
    assert [r["uuid"] for r in result["episodes"]] == queue.uuids()
    assert writes(api) == ["/up_next/play_next"]


def test_episode_already_next_still_goes_through_play_next(pc, api, queue):
    # Only position 1 is special: an episode at position 2 is sent as
    # before, so the existing landing checks still apply.
    api.route("/user/episode", fakes.user_episode_reply("ep-2"))

    pc.move_to_front("ep-2")

    assert queue.uuids() == QUEUED
    assert writes(api) == ["/up_next/play_next"]
