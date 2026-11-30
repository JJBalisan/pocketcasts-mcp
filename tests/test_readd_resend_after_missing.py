"""A re-add read back as missing is sent again (#34 review, issue #32).

Not resending an accepted play_next must not stop a retry once a read has
shown that the 200 did not put the episode back.
"""

from __future__ import annotations

import httpx

from tests import fakes

QUEUED = ["ep-1", "ep-2", "ep-3", "ep-4"]


def test_readd_shown_missing_after_an_unread_200_is_resent(pc, api):
    queue = fakes.FakeUpNext(
        [fakes.queue_entry(u) for u in QUEUED], play_next_moves=False
    )
    queue.install(api)
    api.route(
        "/user/podcast/list",
        fakes.podcast_list_reply([("pod-aaaa", "Podcast A")]),
    )
    api.route("/user/episode", fakes.user_episode_reply("ep-4"))
    api.route(
        "/up_next/play_next",
        queue._play_next,
        lambda req: {"serverModified": 1, "episodes": []},
        queue._play_next,
    )
    api.route(
        "/up_next/list",
        httpx.Response(503, text="list down"),
        lambda req: queue._reply(),
    )

    result = pc.move_to_front("ep-4")

    assert queue.uuids() == ["ep-1", "ep-4", "ep-2", "ep-3"]
    assert [r["uuid"] for r in result["episodes"]] == queue.uuids()
    assert len(api.calls_to("/up_next/play_next")) == 3
