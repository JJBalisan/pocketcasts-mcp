"""Up Next writes whose follow-up /up_next/list read fails (issue #29)."""

from __future__ import annotations

import httpx
import pytest

from pocketcasts_mcp import client
from tests import fakes

QUEUED = ["ep-1", "ep-2", "ep-3", "ep-4"]
LIST_DOWN = httpx.Response(503, text="list down")


@pytest.fixture
def queue(api):
    up_next = fakes.FakeUpNext([fakes.queue_entry(u) for u in QUEUED])
    up_next.install(api)
    api.route(
        "/user/podcast/list",
        fakes.podcast_list_reply([("pod-aaaa", "Podcast A")]),
    )
    return up_next


def lookup(api, uuid):
    api.route("/user/episode", fakes.user_episode_reply(uuid))


def applied_with_empty_reply(write):
    """Applies write on the fake server but replies with no episodes."""

    def reply(request):
        write(request)
        return {"serverModified": 1, "episodes": []}

    return reply


def no_error(call):
    try:
        return call()
    except client.PocketCastsError as e:
        pytest.fail(f"write was applied but the tool reported failure: {e}")


def assert_unread(result):
    assert result["episodes"] is None
    assert result["count"] is None
    assert "list down" in result["warning"]
    assert "get_up_next" in result["warning"]


def test_remove_succeeds_when_the_queue_read_fails(pc, api, queue):
    api.route("/up_next/remove", applied_with_empty_reply(queue._remove))
    api.route("/up_next/list", LIST_DOWN)

    result = no_error(lambda: pc.remove(["ep-2"]))

    assert queue.uuids() == ["ep-1", "ep-3", "ep-4"]
    assert result["removed"] == ["ep-2"]
    assert_unread(result)


def test_move_succeeds_unverified_when_the_queue_read_fails(pc, api, queue):
    lookup(api, "ep-4")
    api.route("/up_next/play_next", applied_with_empty_reply(queue._play_next))
    api.route("/up_next/list", LIST_DOWN)

    result = no_error(lambda: pc.move_to_front("ep-4"))

    assert queue.uuids() == ["ep-1", "ep-4", "ep-2", "ep-3"]
    assert result["moved_to_front"] == "Title ep-4"
    assert_unread(result)
    # Without a read there is no evidence to justify a remove.
    assert api.calls_to("/up_next/remove") == []


def test_readd_succeeds_unverified_when_the_queue_read_fails(pc, api, queue):
    queue.play_next_moves = False
    lookup(api, "ep-4")
    api.route(
        "/up_next/play_next",
        queue._play_next,
        applied_with_empty_reply(queue._play_next),
    )
    api.route("/up_next/list", LIST_DOWN)

    result = no_error(lambda: pc.move_to_front("ep-4"))

    assert queue.uuids() == ["ep-1", "ep-4", "ep-2", "ep-3"]
    assert result["moved_to_front"] == "Title ep-4"
    assert_unread(result)
