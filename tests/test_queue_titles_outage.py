"""Up Next writes when the podcast list fails after the write (issue #19)."""

from __future__ import annotations

import httpx
import pytest

from pocketcasts_mcp import client
from tests import fakes

PODCAST_LIST = "/user/podcast/list"
QUEUED = ["ep-playing", "ep-2", "ep-target"]


@pytest.fixture
def queue(api):
    up_next = fakes.FakeUpNext([fakes.queue_entry(u) for u in QUEUED])
    up_next.install(api)
    api.route(PODCAST_LIST, httpx.Response(503, text="unavailable"))
    return up_next


def run_write(pc, api, tool):
    episode = "ep-target" if tool == "move" else "ep-new"
    api.route("/user/episode", fakes.user_episode_reply(episode))
    calls = {
        "add": lambda: pc.add("ep-new"),
        "remove": lambda: pc.remove(["ep-2"]),
        "move": lambda: pc.move_to_front("ep-target"),
    }
    try:
        return calls[tool]()
    except client.PocketCastsError as e:
        pytest.fail(f"write was applied but the tool reported failure: {e}")


EXPECTED = {
    "add": ["ep-playing", "ep-new", "ep-2", "ep-target"],
    "remove": ["ep-playing", "ep-target"],
    "move": ["ep-playing", "ep-target", "ep-2"],
}


@pytest.mark.parametrize("tool", ["add", "remove", "move"])
def test_write_succeeds_when_titles_are_unavailable(pc, api, queue, tool):
    result = run_write(pc, api, tool)

    assert queue.uuids() == EXPECTED[tool]
    assert [r["uuid"] for r in result["episodes"]] == EXPECTED[tool]
    assert all(r["podcast_title"] is None for r in result["episodes"])
