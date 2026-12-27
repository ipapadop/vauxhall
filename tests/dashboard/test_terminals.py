# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for the availability of terminals, which need no diavlos."""

import subprocess
import sys
from pathlib import Path

import pytest

from vauxhall.dashboard.terminal_links import LinkTable, Terminal
from vauxhall.dashboard.terminals import Terminals


class UnavailableTerminals(Terminals):
    """Terminals on a machine without tmux."""

    @staticmethod
    def unavailable_reason(**_: object) -> str | None:
        """Return the reason.

        Returns:
            The reason.
        """
        return "Terminals need tmux"


@pytest.mark.parametrize(
    ("platform", "tmux", "diavlos", "reason"),
    [
        ("darwin", None, None, "Terminals need Linux"),
        ("win32", None, None, "Terminals need Linux"),
        ("linux", None, None, "Terminals need tmux"),
        ("linux", "/bin/tmux", None, "Terminals need the diavlos package"),
        ("linux", "/bin/tmux", object(), None),
    ],
)
def test_unavailable_reason_names_the_missing_part(
    platform: str, tmux: str | None, diavlos: object | None, reason: str | None
) -> None:
    """The first missing part is the reason.

    Args:
        platform: The platform.
        tmux: The path of tmux.
        diavlos: The import specification of diavlos.
        reason: The expected reason.
    """
    found = Terminals.unavailable_reason(
        platform=platform, which=lambda _: tmux, find_spec=lambda _: diavlos
    )

    assert found == reason


def test_unavailable_terminals_refuse_requests() -> None:
    """Each request is answered, and nothing starts."""
    posted: list[tuple[str, object]] = []
    terminals = UnavailableTerminals(lambda *event: posted.append(event), LinkTable())

    terminals.start()
    terminals.launch("claude", Path("/work"))
    terminals.end("h1")
    terminals.save_link(Terminal("h1", "claude", "Claude Code", "/work", None))
    terminals.close(1)

    error = {"ok": False, "error": "Terminals need tmux"}
    assert posted == [
        ("launch-done", {**error, "handle": None}),
        ("end-done", {**error, "handle": "h1"}),
    ]


def test_importing_terminals_needs_no_linux_module() -> None:
    """The dashboard starts where diavlos and its Unix modules are missing."""
    blocked = "diavlos", "fcntl", "termios", "pty"
    code = (
        "import sys\n"
        f"sys.modules.update(dict.fromkeys({blocked!r}))\n"
        "import vauxhall.dashboard.terminals\n"
        "assert 'vauxhall.dashboard.terminal_child' not in sys.modules\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )

    assert (result.returncode, result.stderr) == (0, "")
