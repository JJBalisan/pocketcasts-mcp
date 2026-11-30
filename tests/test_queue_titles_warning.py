"""A titles outage is visible: reads raise, writes carry a warning (#19)."""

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
    api.route(PODCAST_LIST, httpx.Response(503, text="titles down"))
    return up_next


def test_up_next_read_raises_on_a_title_outage(pc, api, queue):
    with pytest.raises(client.PocketCastsError, match="HTTP 503"):
        pc.up_next()
    assert api.tokens_issued == 1


@pytest.mark.parametrize("tool", ["add", "remove", "move"])
def test_write_result_warns_about_missing_titles(pc, api, queue, tool):
    episode = "ep-target" if tool == "move" else "ep-new"
    api.route("/user/episode", fakes.user_episode_reply(episode))
    calls = {
        "add": lambda: pc.add("ep-new"),
        "remove": lambda: pc.remove(["ep-2"]),
        "move": lambda: pc.move_to_front("ep-target"),
    }

    result = calls[tool]()

    warning = result.get("warning", "")
    assert "titles down" in warning
    assert "podcast_title" in warning
    assert all(r["podcast_title"] is None for r in result["episodes"])


def test_write_with_titles_has_no_warning(pc, api, queue):
    api.route(PODCAST_LIST, fakes.podcast_list_reply([("pod-aaaa", "A")]))

    result = pc.remove(["ep-2"])

    assert "warning" not in result
