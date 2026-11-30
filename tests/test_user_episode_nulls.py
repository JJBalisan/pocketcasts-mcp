"""Queue writes accept episodes with null duration or fileType (#21).

The queue payload needs only uuid, title, url, podcast and published, so a
/user/episode reply with other fields null must not block a write.
"""

from __future__ import annotations

import httpx
import pytest

from pocketcasts_mcp import client
from tests import fakes

QUEUED = ["ep-1", "ep-2", "ep-3"]


@pytest.fixture
def queue(api):
    up_next = fakes.FakeUpNext([fakes.queue_entry(u) for u in QUEUED])
    up_next.install(api)
    api.route("/up_next/play_last", lambda req: up_next._reply())
    api.route(
        "/user/podcast/list",
        fakes.podcast_list_reply([("pod-aaaa", "Podcast A")]),
    )
    return up_next


def new_release(uuid):
    reply = fakes.user_episode_reply(uuid)
    reply["duration"] = None
    reply["fileType"] = None
    return reply


@pytest.mark.parametrize("field", ["duration", "fileType"])
def test_add_accepts_a_null_field(pc, api, queue, field):
    reply = fakes.user_episode_reply("ep-new")
    reply[field] = None
    api.route("/user/episode", reply)

    result = pc.add("ep-new")

    assert result["added"] == "Title ep-new"
    assert queue.uuids() == ["ep-1", "ep-new", "ep-2", "ep-3"]


def test_move_to_front_accepts_null_fields(pc, api, queue):
    api.route("/user/episode", new_release("ep-3"))

    result = pc.move_to_front("ep-3")

    assert result["moved_to_front"] == "Title ep-3"
    assert queue.uuids() == ["ep-1", "ep-3", "ep-2"]


def test_payload_carries_only_the_queue_fields(pc, api, queue):
    api.route("/user/episode", new_release("ep-new"))

    pc.add("ep-new")

    (call,) = api.calls_to("/up_next/play_next")
    assert call.body["episode"] == fakes.queue_entry("ep-new")


def test_lookup_sends_the_episode_uuid(pc, api, queue):
    api.route("/user/episode", new_release("ep-new"))

    pc.add("ep-new")

    (call,) = api.calls_to("/user/episode")
    assert call.body == {"uuid": "ep-new"}


def test_unknown_episode_is_still_reported_as_not_found(pc, api, queue):
    api.route("/user/episode", httpx.Response(404, text=""))

    with pytest.raises(client.PocketCastsError, match="not found"):
        pc.add("ep-missing")
    assert queue.uuids() == QUEUED
