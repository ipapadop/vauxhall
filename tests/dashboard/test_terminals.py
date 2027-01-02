# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for the availability of terminals, which need no diavlos."""

import subprocess
import sys
from pathlib import Path

import pytest

from vauxhall.dashboard.terminal_links import Terminal
from vauxhall.dashboard.terminals import Terminals, child_environment, registry_path

TOOLS = {"tmux", "pgrep", "pkill"}


class UnavailableTerminals(Terminals):
    """Terminals on a machine without tmux."""

    @staticmethod
    def unavailable_reason(**_: object) -> str | None:
        """Return the reason."""
        return "Terminals need tmux"


@pytest.mark.parametrize(
    ("platform", "programs", "diavlos", "reason"),
    [
        ("darwin", set(), None, "Terminals need Linux"),
        ("win32", set(), None, "Terminals need Linux"),
        ("linux", set(), None, "Terminals need tmux or screen"),
        ("linux", TOOLS - {"tmux"} | {"screen"}, object(), None),
        ("linux", {"tmux"}, None, "Terminals need pgrep and pkill"),
        ("linux", TOOLS - {"pkill"}, None, "Terminals need pgrep and pkill"),
        ("linux", TOOLS, None, "Terminals need the diavlos package"),
        ("linux", TOOLS, object(), None),
    ],
)
def test_unavailable_reason_names_the_missing_part(
    platform: str, programs: set[str], diavlos: object | None, reason: str | None
) -> None:
    """The first missing part is the reason."""
    found = Terminals.unavailable_reason(
        platform=platform,
        which=lambda name: name if name in programs else None,
        find_spec=lambda _: diavlos,
    )

    assert found == reason


@pytest.mark.skipif(sys.platform != "linux", reason="terminals need Linux")
def test_a_broken_diavlos_is_reported() -> None:
    """Requests fail with a reason instead of waiting for a dead worker."""
    code = """
import queue, sys
from pathlib import Path
from vauxhall.dashboard.terminals import Terminals

class Broken(Terminals):
    @staticmethod
    def unavailable_reason():
        return None

sys.modules["diavlos"] = None
posted = queue.SimpleQueue()
terminals = Broken(lambda *event: posted.put(event))
for _ in range(2):
    terminals.launch("claude", Path("/"))
    name, outcome = posted.get(timeout=15)
    assert name == "launch-done" and "diavlos" in outcome["error"], outcome
terminals.close(15)
"""
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )

    assert (result.returncode, result.stdout) == (0, ""), result.stderr


def test_unavailable_terminals_refuse_requests() -> None:
    """Each request is answered, and nothing starts."""
    posted: list[tuple[str, object]] = []
    terminals = UnavailableTerminals(lambda *event: posted.append(event))

    terminals.start()
    terminals.launch("claude", Path("/work"))
    terminals.end("h1")
    terminals.save_link(Terminal("h1", "Claude Code", "/work", None))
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


def test_each_place_has_its_own_registry(tmp_path: Path) -> None:
    """A session is unknown where its tmux server can't be reached."""
    machine_id = tmp_path / "machine-id"
    machine_id.write_text("a\n", encoding="utf-8")
    here = registry_path({}, machine_id=machine_id)
    assert here == registry_path({"TMUX_TMPDIR": ""}, machine_id=machine_id)
    assert here.parent == Path.home() / ".config" / "vauxhall"

    other_directory = registry_path({"TMUX_TMPDIR": "/x"}, machine_id=machine_id)
    machine_id.write_text("b\n", encoding="utf-8")
    other_machine = registry_path({}, machine_id=machine_id)
    unnamed = registry_path({}, machine_id=tmp_path / "missing")

    assert len({here, other_directory, other_machine, unnamed}) == 4


def test_child_environment_drops_dashboard_settings() -> None:
    """The child gets no broker password, Qt setting, or enclosing tmux."""
    kept = {"PATH": "/bin", "HOME": "/home/me", "LANG": "C.UTF-8"}
    dropped = dict.fromkeys(
        (
            "VAUXHALL_MQTT_PASSWORD",
            "VAUXHALL_MQTT_HOST",
            "QTWEBENGINE_CHROMIUM_FLAGS",
            "QTWEBENGINE_DICTIONARIES_PATH",
            "QSG_RHI_BACKEND",
            "QT_QUICK_BACKEND",
            "TMUX",
            "TMUX_PANE",
        ),
        "x",
    )

    assert child_environment({**kept, **dropped, "TERM": "dumb"}) == {
        **kept,
        "TERM": "xterm-256color",
    }
