"""resolve_podcast refuses blank and very short names (issue #15)."""

from __future__ import annotations

import pytest

from pocketcasts_mcp import client
from tests import fakes

PODCAST_LIST = "/user/podcast/list"
SUBSCRIBED = [("pod-daily", "The Daily"), ("pod-history", "Hardcore History")]


@pytest.fixture(autouse=True)
def subscribed(api):
    api.route(PODCAST_LIST, fakes.podcast_list_reply(SUBSCRIBED))


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_blank_name_is_refused(pc, api, name):
    with pytest.raises(client.PocketCastsError, match="empty"):
        pc.resolve_podcast(name)
    assert api.calls_to(PODCAST_LIST) == []


@pytest.mark.parametrize("name", ["a", "y", "ha"])
def test_one_or_two_letters_do_not_match_as_a_substring(pc, name):
    with pytest.raises(client.PocketCastsError, match="No subscribed podcast"):
        pc.resolve_podcast(name)


def test_three_letters_still_match_as_a_substring(pc):
    assert pc.resolve_podcast("hard") == SUBSCRIBED[1]


def test_short_exact_title_still_resolves(pc, api):
    api.route(PODCAST_LIST, fakes.podcast_list_reply([("pod-up", "Up")]))

    assert pc.resolve_podcast("up") == ("pod-up", "Up")
