"""How version.py runs git: found on PATH, bounded in time (issue #25).

A hung git (an Xcode licence prompt, a stuck filesystem) used to block
server start-up, and git outside /usr/bin was never found.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from pocketcasts_mcp import version

STUB_GIT = "/opt/stub/bin/git"


@pytest.fixture
def unpinned(monkeypatch):
    monkeypatch.delenv("REPO_VERSION", raising=False)


@pytest.fixture
def runs(monkeypatch):
    """Records each subprocess.run call; replies like a tagged checkout."""
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "v1.2.3-0-gabcdef1\n", "")

    monkeypatch.setattr(version.subprocess, "run", fake_run)
    return calls


def which_returning(monkeypatch, found):
    """Makes shutil.which return found; returns the recorded lookups."""
    lookups = []

    def fake_which(cmd, mode=None, path=None):
        del mode  # Unused.
        lookups.append((cmd, path))
        return found

    monkeypatch.setattr(shutil, "which", fake_which)
    return lookups


@pytest.mark.usefixtures("unpinned")
def test_git_is_bounded_and_does_not_read_the_servers_stdin(runs):
    assert version.repo_version() == "v1.2.3-0-gabcdef1"

    ((argv, kwargs),) = runs
    assert argv[1:3] == ["-C", version.REPO]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert 0 < kwargs["timeout"] <= 10


@pytest.mark.usefixtures("unpinned")
def test_hung_git_gives_unknown(monkeypatch):
    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout") or 0)

    monkeypatch.setattr(version.subprocess, "run", hang)

    assert version.repo_version() == "unknown"


@pytest.mark.usefixtures("unpinned")
def test_git_outside_usr_bin_is_found_on_path(monkeypatch, runs):
    lookups = which_returning(monkeypatch, STUB_GIT)

    assert version.repo_version() == "v1.2.3-0-gabcdef1"

    ((argv, _),) = runs
    assert argv[0] == STUB_GIT
    ((cmd, path),) = lookups
    assert cmd == "git"
    # /usr/bin is searched first, so a Mac keeps the Xcode git.
    assert path.split(":")[0] == "/usr/bin"


@pytest.mark.usefixtures("unpinned")
def test_no_git_anywhere_gives_unknown_without_running_anything(
    monkeypatch, runs
):
    which_returning(monkeypatch, None)

    assert version.repo_version() == "unknown"
    assert runs == []
