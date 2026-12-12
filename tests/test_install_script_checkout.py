"""Tests that install-desktop-config.sh installs the checkout it runs from.

Each test copies the script into a fake checkout under tmp_path and runs the
copy, so the script's own location is that checkout (#24). HOME points at a
temporary directory holding a Claude Desktop config and, as a decoy, a server
binary at the old hard-coded ~/Developer/active/pocketcasts-mcp path. A stub
`ps` comes first on PATH so the running-app check passes.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess

import pytest

SCRIPT = (
    pathlib.Path(__file__).resolve().parent.parent
    / "scripts"
    / "install-desktop-config.sh"
)
INTERPRETER = SCRIPT.read_text().splitlines()[0].removeprefix("#!").split()[0]
CONFIG_REL = "Library/Application Support/Claude/claude_desktop_config.json"
DECOY_REL = "Developer/active/pocketcasts-mcp/.venv/bin/pocketcasts-mcp"
BIN_REL = ".venv/bin/pocketcasts-mcp"

pytestmark = pytest.mark.skipif(
    shutil.which(INTERPRETER) is None,
    reason=f"{INTERPRETER} is not installed",
)


def make_binary(path):
    """Creates an executable stub server binary at path."""
    path.parent.mkdir(parents=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)


@pytest.fixture
def home(tmp_path):
    """A fake HOME with a config and a binary at the old fixed path."""
    home = tmp_path / "home"
    config = home / CONFIG_REL
    config.parent.mkdir(parents=True)
    config.write_text("{}")
    make_binary(home / DECOY_REL)
    return home


@pytest.fixture
def checkout(tmp_path):
    """A second checkout holding a copy of the script and its own binary."""
    checkout = tmp_path / "elsewhere" / "pocketcasts-mcp"
    (checkout / "scripts").mkdir(parents=True)
    shutil.copy2(SCRIPT, checkout / "scripts" / SCRIPT.name)
    make_binary(checkout / BIN_REL)
    return checkout


def run_copy(checkout, home, tmp_path, extra_env=None):
    """Runs the checkout's copy of the script with a stub ps."""
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir(exist_ok=True)
    ps = stub_dir / "ps"
    ps.write_text("#!/bin/sh\nprintf 'login\\n'\n")
    ps.chmod(0o755)
    env = {
        "HOME": str(home),
        "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
        "TMPDIR": str(tmp_path),
        "REPO_VERSION": "v9.9.9-test",
    }
    env.update(extra_env or {})
    return subprocess.run(  # noqa: S603 - runs a copy of this repo's script.
        [str(checkout / "scripts" / SCRIPT.name)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def installed_command(home):
    config = json.loads((home / CONFIG_REL).read_text())
    return config["mcpServers"]["pocketcasts"]["command"]


def test_installs_the_binary_of_the_checkout_it_runs_from(
    home, checkout, tmp_path
):
    result = run_copy(checkout, home, tmp_path)

    assert result.returncode == 0, result.stderr
    binary = checkout / BIN_REL
    assert installed_command(home) == str(binary)
    assert result.stdout.splitlines()[0] == (
        f"Added mcpServers.pocketcasts -> {binary}"
    )


def test_refuses_when_its_checkout_has_no_binary(home, checkout, tmp_path):
    (checkout / BIN_REL).unlink()

    result = run_copy(checkout, home, tmp_path)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.splitlines()[-1] == (
        f"Server binary missing at {checkout / BIN_REL}; run 'uv sync' in"
        f" {checkout} first."
    )
    assert json.loads((home / CONFIG_REL).read_text()) == {}


def test_project_dir_overrides_the_checkout(home, checkout, tmp_path):
    other = tmp_path / "other-project"
    make_binary(other / BIN_REL)

    result = run_copy(
        checkout, home, tmp_path, extra_env={"PROJECT_DIR": str(other)}
    )

    assert result.returncode == 0, result.stderr
    assert installed_command(home) == str(other / BIN_REL)
