"""A titles outage must be visible in Up Next results (#19 review)."""

from __future__ import annotations

import httpx
import pytest

from tests import fakes

PODCAST_LIST = "/user/podcast/list"
QUEUED = ["ep-playing", "ep-2", "ep-target"]


@pytest.fixture
def queue(api):
    up_next = fakes.FakeUpNext([fakes.queue_entry(u) for u in QUEUED])
    up_next.install(api)
    api.route(PODCAST_LIST, httpx.Response(503, text="titles down"))
    return up_next


def call(pc, api, tool):
    episode = "ep-target" if tool == "move" else "ep-new"
    api.route("/user/episode", fakes.user_episode_reply(episode))
    calls = {
        "up_next": pc.up_next,
        "add": lambda: pc.add("ep-new"),
        "remove": lambda: pc.remove(["ep-2"]),
        "move": lambda: pc.move_to_front("ep-target"),
    }
    return calls[tool]()


@pytest.mark.parametrize("tool", ["up_next", "add", "remove", "move"])
def test_result_warns_when_titles_are_missing(pc, api, queue, tool):
    result = call(pc, api, tool)

    warning = result.get("warning", "")
    assert "titles down" in warning
    assert "podcast_title" in warning
    assert all(r["podcast_title"] is None for r in result["episodes"])
    assert api.tokens_issued == 1


@pytest.mark.parametrize("tool", ["up_next", "remove"])
def test_result_has_no_warning_when_titles_load(pc, api, queue, tool):
    api.route(PODCAST_LIST, fakes.podcast_list_reply([("pod-aaaa", "A")]))

    result = call(pc, api, tool)

    assert "warning" not in result
    assert all(r["podcast_title"] == "A" for r in result["episodes"])
