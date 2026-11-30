"""A re-add whose play_next was accepted is not sent again (issue #32).

When play_next is accepted but the read after it fails, sending play_next a
second time only repeats a write that may already have landed. The re-add
reads the queue again instead.
"""

from __future__ import annotations

import httpx
import pytest

from tests import fakes

QUEUED = ["ep-1", "ep-2", "ep-3", "ep-4"]
LIST_DOWN = httpx.Response(503, text="list down")


@pytest.fixture
def queue(api):
    up_next = fakes.FakeUpNext(
        [fakes.queue_entry(u) for u in QUEUED], play_next_moves=False
    )
    up_next.install(api)
    api.route(
        "/user/podcast/list",
        fakes.podcast_list_reply([("pod-aaaa", "Podcast A")]),
    )
    api.route("/user/episode", fakes.user_episode_reply("ep-4"))
    return up_next


def applied_with_empty_reply(request, queue):
    queue._play_next(request)
    return {"serverModified": 1, "episodes": []}


def test_accepted_unread_readd_is_not_resent(pc, api, queue):
    api.route(
        "/up_next/play_next",
        queue._play_next,
        lambda req: applied_with_empty_reply(req, queue),
    )
    api.route("/up_next/list", LIST_DOWN)

    result = pc.move_to_front("ep-4")

    assert queue.uuids() == ["ep-1", "ep-4", "ep-2", "ep-3"]
    assert result["episodes"] is None
    assert len(api.calls_to("/up_next/play_next")) == 2


def test_accepted_readd_is_confirmed_by_a_second_read(pc, api, queue):
    api.route(
        "/up_next/play_next",
        queue._play_next,
        lambda req: applied_with_empty_reply(req, queue),
    )
    api.route("/up_next/list", LIST_DOWN, lambda req: queue._reply())

    result = pc.move_to_front("ep-4")

    assert [r["uuid"] for r in result["episodes"]] == [
        "ep-1",
        "ep-4",
        "ep-2",
        "ep-3",
    ]
    assert "warning" not in result
    assert len(api.calls_to("/up_next/play_next")) == 2
    assert len(api.calls_to("/up_next/list")) == 2
