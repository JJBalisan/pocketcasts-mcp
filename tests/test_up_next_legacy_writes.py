"""Every Up Next reply in the legacy order + episodes{} shape is read (#22).

up_next() already normalised the legacy shape; the write endpoints and
remove's follow-up read passed it straight on, so a queue read as empty.
"""

from __future__ import annotations

import pytest

from tests import fakes

QUEUED = ["ep-1", "ep-2", "ep-3", "ep-4"]


def legacy(reply):
    """Wraps a fake write so its reply uses the legacy shape."""

    def wrapped(request):
        data = reply(request)
        return {
            "serverModified": data["serverModified"],
            "order": [e["uuid"] for e in data["episodes"]],
            "episodes": {e["uuid"]: e for e in data["episodes"]},
        }

    return wrapped


@pytest.fixture
def queue(api):
    up_next = fakes.FakeUpNext([fakes.queue_entry(u) for u in QUEUED])
    up_next.install(api)
    api.route("/up_next/list", legacy(lambda req: up_next._reply()))
    api.route("/up_next/remove", legacy(up_next._remove))
    api.route("/up_next/play_next", legacy(up_next._play_next))
    api.route(
        "/user/podcast/list",
        fakes.podcast_list_reply([("pod-aaaa", "Podcast A")]),
    )
    return up_next


def uuids(result):
    return [row["uuid"] for row in result["episodes"]]


def test_add_reads_a_legacy_reply(pc, api, queue):
    api.route("/user/episode", fakes.user_episode_reply("ep-new"))

    result = pc.add("ep-new")

    assert uuids(result) == queue.uuids()
    assert result["count"] == 5
    assert result["episodes"][1]["title"] == "Title ep-new"


def test_add_last_reads_a_legacy_reply(pc, api, queue):
    api.route("/user/episode", fakes.user_episode_reply("ep-new"))

    def play_last(request):
        queue.episodes.append(fakes.queue_entry("ep-new"))
        return queue._reply()

    api.route("/up_next/play_last", legacy(play_last))

    result = pc.add("ep-new", position="last")

    assert uuids(result) == [*QUEUED, "ep-new"]


def test_remove_reads_a_legacy_reply(pc, api, queue):
    result = pc.remove(["ep-2"])

    assert uuids(result) == ["ep-1", "ep-3", "ep-4"]
    assert result["episodes"][0]["podcast_title"] == "Podcast A"


def test_remove_rereads_after_an_empty_legacy_reply(pc, api, queue):
    def emptied(request):
        queue._remove(request)
        return {"serverModified": 1, "order": [], "episodes": {}}

    api.route("/up_next/remove", emptied)

    result = pc.remove(["ep-2"])

    assert uuids(result) == ["ep-1", "ep-3", "ep-4"]
    assert len(api.calls_to("/up_next/list")) == 1


def test_move_to_front_reads_a_legacy_reply(pc, api, queue):
    api.route("/user/episode", fakes.user_episode_reply("ep-4"))

    result = pc.move_to_front("ep-4")

    assert uuids(result) == ["ep-1", "ep-4", "ep-2", "ep-3"]
    assert result["count"] == 4
