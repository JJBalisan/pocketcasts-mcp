"""Edge cases for writes whose follow-up queue read fails (issue #29)."""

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
    api.route("/user/episode", fakes.user_episode_reply("ep-4"))
    return up_next


def applied_with_empty_reply(write):
    def reply(request):
        write(request)
        return {"serverModified": 1, "episodes": []}

    return reply


def test_failed_remove_request_still_raises(pc, api, queue):
    api.route("/up_next/remove", httpx.Response(503, text="remove broke"))

    with pytest.raises(client.PocketCastsError, match="remove broke"):
        pc.remove(["ep-2"])
    assert queue.uuids() == QUEUED


def test_remove_reply_with_episodes_needs_no_read(pc, api, queue):
    api.route("/up_next/list", LIST_DOWN)

    result = pc.remove(["ep-2"])

    assert [r["uuid"] for r in result["episodes"]] == ["ep-1", "ep-3", "ep-4"]
    assert "warning" not in result
    assert api.calls_to("/up_next/list") == []


def test_auth_failure_on_the_read_is_kept_in_the_warning(pc, api, queue):
    api.route("/up_next/remove", applied_with_empty_reply(queue._remove))
    api.route("/up_next/list", httpx.Response(401))

    result = pc.remove(["ep-2"])

    assert "pocketcasts-mcp-auth" in result["warning"]
    assert api.tokens_issued == 2


def test_failed_play_next_on_move_still_raises(pc, api, queue):
    api.route("/up_next/play_next", httpx.Response(503, text="pn broke"))
    api.route("/up_next/list", LIST_DOWN)

    with pytest.raises(client.PocketCastsError, match="pn broke"):
        pc.move_to_front("ep-4")
    assert queue.uuids() == QUEUED


def test_readd_seen_missing_after_an_unread_attempt_still_raises(
    pc, api, queue
):
    queue.play_next_moves = False
    api.route(
        "/up_next/play_next",
        queue._play_next,
        lambda req: {"serverModified": 1, "episodes": []},
    )
    api.route(
        "/up_next/list",
        LIST_DOWN,
        lambda req: queue._reply(),
    )

    with pytest.raises(client.PocketCastsError, match="could not be added"):
        pc.move_to_front("ep-4")


@pytest.mark.parametrize("order", ["applied-first", "failed-first"])
def test_readd_with_one_applied_unread_attempt_is_unverified(
    pc, api, queue, order
):
    queue.play_next_moves = False
    applied = applied_with_empty_reply(queue._play_next)
    failed = httpx.Response(503, text="pn broke")
    second, third = (
        (applied, failed)
        if order == "applied-first"
        else (
            failed,
            applied,
        )
    )
    api.route("/up_next/play_next", queue._play_next, second, third)
    api.route("/up_next/list", LIST_DOWN)

    result = pc.move_to_front("ep-4")

    assert queue.uuids() == ["ep-1", "ep-4", "ep-2", "ep-3"]
    assert result["episodes"] is None
    assert "list down" in result["warning"]


def test_failed_remove_during_move_still_raises(pc, api, queue):
    queue.play_next_moves = False
    api.route("/up_next/remove", httpx.Response(500, text="remove broke"))
    api.route(
        "/up_next/play_next",
        queue._play_next,
        applied_with_empty_reply(queue._play_next),
    )
    api.route("/up_next/list", LIST_DOWN)

    with pytest.raises(client.PocketCastsError, match="remove broke"):
        pc.move_to_front("ep-4")


def ignored_with_empty_reply(request):
    """A play_next that returns 200 but does not queue the episode."""
    del request  # Unused.
    return {"serverModified": 1, "episodes": []}


def test_readd_seen_missing_then_unread_still_raises(pc, api, queue):
    # A read showed a 200 play_next did not put the episode back, so a
    # later unread attempt is no evidence that it is back.
    queue.play_next_moves = False
    api.route("/up_next/play_next", queue._play_next, ignored_with_empty_reply)
    api.route(
        "/up_next/list",
        lambda req: queue._reply(),
        lambda req: queue._reply(),
        LIST_DOWN,
    )

    with pytest.raises(client.PocketCastsError, match="could not be added"):
        pc.move_to_front("ep-4")
    assert queue.uuids() == ["ep-1", "ep-2", "ep-3"]


def test_unread_readd_does_not_claim_the_move_was_applied(pc, api, queue):
    queue.play_next_moves = False
    api.route("/up_next/play_next", queue._play_next, ignored_with_empty_reply)
    api.route("/up_next/list", LIST_DOWN)

    result = pc.move_to_front("ep-4")

    warning = result["warning"]
    assert "applied" not in warning
    assert "was removed" in warning
    assert "add_to_up_next" in warning


def test_unread_first_play_next_does_not_claim_a_move(pc, api, queue):
    queue.play_next_moves = False
    api.route("/up_next/play_next", ignored_with_empty_reply)
    api.route("/up_next/list", LIST_DOWN)

    result = pc.move_to_front("ep-4")

    assert queue.uuids() == QUEUED
    assert "applied" not in result["warning"]
    assert "not removed" in result["warning"]
    assert api.calls_to("/up_next/remove") == []


def test_failed_remove_with_unread_readd_says_to_check(pc, api, queue):
    queue.play_next_moves = False

    def remove_then_fail(request):
        queue._remove(request)
        return httpx.Response(500, text="remove broke")

    api.route("/up_next/remove", remove_then_fail)
    api.route(
        "/up_next/play_next",
        queue._play_next,
        applied_with_empty_reply(queue._play_next),
    )
    api.route("/up_next/list", LIST_DOWN)

    with pytest.raises(client.PocketCastsError) as exc_info:
        pc.move_to_front("ep-4")
    message = str(exc_info.value)
    assert "remove broke" in message
    assert "get_up_next" in message
