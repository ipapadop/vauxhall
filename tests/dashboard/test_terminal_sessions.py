# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for tracking launched sessions, on a private tmux server."""

import asyncio
import json
import logging
import os
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import pytest
from diavlos import SessionStatus

from tests.dashboard.terminal_host import (
    WAIT_SECONDS,
    TerminalHost,
    wait_until,
    write_script,
)
from vauxhall.dashboard import terminal_sessions
from vauxhall.dashboard.terminal_links import Terminal
from vauxhall.dashboard.terminals import Terminals, Timing

CARD = ("Claude Code", "s1")


class Posted:
    """The events that a worker thread posts."""

    def __init__(self) -> None:
        """Start with no event."""
        self.events: list[tuple[str, Any]] = []

    def __call__(self, name: str, data: object) -> None:
        """Record an event."""
        self.events.append((name, data))

    def wait(self, name: str) -> Any:  # noqa: ANN401
        """Wait for an event, and forget it and those before it."""
        wait_until(lambda: name in [event for event, _ in self.events], name)
        index = [event for event, _ in self.events].index(name)
        data = self.events[index][1]
        del self.events[: index + 1]
        return data


@contextmanager
def _running(
    host: TerminalHost,
    posted: Posted,
    **options: Any,  # noqa: ANN401
) -> Iterator[Terminals]:
    """Run terminals on the private host."""
    terminals = Terminals(posted, registry=host.registry, **options)
    terminals.start()
    try:
        yield terminals
    finally:
        terminals.close(WAIT_SECONDS)


def _kill(host: TerminalHost, handle: str) -> None:
    """End a session's tmux session behind diavlos's back."""
    host.tmux("kill-session", "-t", f"={host.record(handle)['data']['session_name']}")


def _leftovers(handle: str) -> list[Path]:
    """List what diavlos keeps in /tmp for a session."""
    return list(Path("/tmp").glob(f"diavlos-session-*{handle}*"))  # noqa: S108


def _logged(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """List Vauxhall's log records."""
    return [record for record in caplog.records if record.name.startswith("vauxhall")]


def _once_ready(
    ready: Callable[[int], bool],
    start: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
) -> Callable[..., subprocess.Popen[str]]:
    """Make a launch whose timeout starts only when the child is waiting."""

    def launch(argv: list[str], **kwargs: Any) -> subprocess.Popen[str]:  # noqa: ANN401
        """Start the child and wait until it is ready."""
        child = start(argv, **kwargs)
        wait_until(lambda: ready(child.pid), "the child")
        return child

    return launch


def test_launch_lists_the_terminal_before_it_reports(host: TerminalHost) -> None:
    """The page knows the handle that a finished launch names."""
    host.agent("exec cat")
    posted = Posted()
    with _running(host, posted) as terminals:
        assert posted.wait("terminals-found") == []

        terminals.launch("claude", host.root)
        found = posted.wait("terminals-found")
        done = posted.wait("launch-done")

    handle = done["handle"]
    assert done == {"ok": True, "handle": handle, "error": None}
    assert found == [Terminal(handle, "Claude Code", str(host.root), None)]
    assert host.status(handle) is SessionStatus.ACTIVE


def test_a_registry_that_breaks_before_a_release_is_logged_once(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """The failure is reported for the session that waits for its release."""
    host.registry.parent.mkdir()
    host.registry.write_text("not JSON", encoding="utf-8")
    terminals = Terminals(Posted(), registry=host.registry)
    terminals._releasable = ["h1"]

    terminals._release_ended()
    terminals._release_ended()
    host.registry.unlink()

    (record,) = _logged(caplog)
    assert record.getMessage().startswith("Could not release session h1: ")


def test_a_session_that_cannot_be_checked_stays_listed(host: TerminalHost) -> None:
    """A tmux that doesn't answer hasn't ended the agent."""
    host.agent("exec cat")
    handle = host.create(host.root)
    host.fail_tmux("display-message", "exit 124")
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)):
        for _ in range(4):
            assert len(posted.wait("terminals-found")) == 1

    assert host.handles() == [handle]


def test_a_dashboard_inside_tmux_uses_the_default_server(
    host: TerminalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The enclosing tmux server is neither listed nor asked to end a session."""
    host.agent("exec cat")
    handle = host.create(host.root)
    posted = Posted()
    with monkeypatch.context() as inside:
        inside.setenv("TMUX", "/nonexistent,1,0")
        with _running(host, posted) as terminals:
            assert len(posted.wait("terminals-found")) == 1
            terminals.end(handle)
            assert posted.wait("end-done")["ok"]

    assert host.tmux("list-sessions") == ""


def test_requests_do_not_wait_for_the_registry(host: TerminalHost) -> None:
    """The window stays responsive while another process holds the lock."""
    host.agent("exec cat")
    posted = Posted()
    with _running(host, posted) as terminals:
        with host.held_lock():
            posted.wait("terminals-found")
            started = time.monotonic()
            terminals.launch("claude", host.root)
            terminals.save_link(Terminal("h", "Claude Code", "/", CARD))
            terminals.end("h")
            assert time.monotonic() - started < 0.5
            time.sleep(1)
            assert posted.events == []
        assert posted.wait("launch-done")["ok"]
        assert posted.wait("end-done")["ok"]


def test_a_failed_launch_reports_the_reason(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """The child's line on standard error is the reason, logged without traceback."""
    posted = Posted()
    with _running(host, posted) as terminals:
        terminals.launch("claude", host.root / "missing")
        done = posted.wait("launch-done")

    (record,) = _logged(caplog)
    assert (record.levelno, record.exc_info) == (logging.WARNING, None)
    assert done["error"] in record.getMessage()

    assert not done["ok"]
    assert done["handle"] is None
    assert done["error"].startswith("Can't open the directory")


def test_the_child_gets_a_clean_environment(
    host: TerminalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child gets no broker password, and no Ctrl+C from the terminal."""
    monkeypatch.setenv("VAUXHALL_MQTT_PASSWORD", "hunter2")
    options: dict[str, Any] = {}

    def launch(_: list[str], **kwargs: Any) -> subprocess.Popen[str]:  # noqa: ANN401
        """Record the options, and start a child that prints a handle."""
        options.update(kwargs)
        return subprocess.Popen(["/bin/echo", "h1"], **kwargs)

    posted = Posted()
    with _running(host, posted, launch=launch) as terminals:
        terminals.launch("claude", host.root)
        assert posted.wait("launch-done")["handle"] == "h1"

    assert "VAUXHALL_MQTT_PASSWORD" not in options["env"]
    assert options["env"]["PATH"] == os.environ["PATH"]
    assert options["start_new_session"]


def test_a_launch_that_takes_too_long_is_rolled_back(host: TerminalHost) -> None:
    """The child is interrupted, so it ends the session that it started."""
    host.tmux("new-session", "-d", "-s", "keeper", "cat")
    sending = host.root / "sending"
    host.fail_tmux("send-keys", f"touch {shlex.quote(str(sending))}; sleep 2")
    launch = _once_ready(lambda _: sending.exists())
    posted = Posted()
    timing = Timing(create=0.1)
    with _running(host, posted, launch=launch, timing=timing) as terminals:
        terminals.launch("claude", host.root)
        done = posted.wait("launch-done")

    assert done == {
        "ok": False,
        "handle": None,
        "error": "Timed out after 0.1 seconds: Interrupted while creating the session",
    }
    assert host.tmux("list-sessions", "-F", "#{session_name}") == "keeper"
    assert host.handles() == []


def test_a_launch_that_waits_too_long_for_the_registry_ends(
    host: TerminalHost,
) -> None:
    """A lock that is never released doesn't block later requests for good."""

    def waits(pid: int) -> bool:
        """Check whether a child has opened the lock file."""
        for descriptor in Path(f"/proc/{pid}/fd").iterdir():
            with suppress(FileNotFoundError):
                if descriptor.readlink().name == "sessions.json.lock":
                    return True
        return False

    posted = Posted()
    options = {"launch": _once_ready(waits), "timing": Timing(create=0.1)}
    with _running(host, posted, **options) as terminals, host.held_lock():
        terminals.launch("claude", host.root)
        error = posted.wait("launch-done")["error"]

    assert error.startswith("Timed out after 0.1 seconds: Interrupted while")
    assert not host.registry.exists()


def _start_stubborn(_: list[str], **kwargs: Any) -> subprocess.Popen[str]:  # noqa: ANN401
    """Start a child that ignores an interrupt once it sleeps."""
    return subprocess.Popen(["/bin/sh", "-c", 'trap "" INT; exec sleep 60'], **kwargs)


_stubborn = _once_ready(
    lambda pid: Path(f"/proc/{pid}/comm").read_text() == "sleep\n", _start_stubborn
)


def test_a_child_that_ignores_the_interrupt_is_killed(host: TerminalHost) -> None:
    """The reason says that a session may be left."""
    posted = Posted()
    timing = Timing(create=0.1, grace=0.2)
    with _running(host, posted, launch=_stubborn, timing=timing) as terminals:
        terminals.launch("claude", host.root)
        error = posted.wait("launch-done")["error"]

    assert error.startswith("Timed out after 0.1 seconds: ")
    assert "may still run" in error


def test_close_interrupts_a_running_launch(host: TerminalHost) -> None:
    """Shutdown leaves no half-made session, and starts no queued one."""
    sending = host.root / "sending"
    host.fail_tmux("send-keys", f"touch {shlex.quote(str(sending))}; sleep 60")
    posted = Posted()
    with _running(host, posted) as terminals:
        terminals.launch("claude", host.root)
        terminals.launch("codex", host.root)
        wait_until(sending.exists, "the agent's command")
        terminals.close(WAIT_SECONDS)

        assert not posted.wait("launch-done")["ok"]
        assert posted.wait("launch-done")["error"] == "The dashboard is closing"
        assert host.handles() == []


def test_quitting_during_a_slow_launch_leaves_no_session(host: TerminalHost) -> None:
    """Shutdown doesn't wait for the launch, which cleans up on its own."""
    created = host.root / "created"
    real = shlex.quote(host.real_tmux)
    write_script(
        host.programs / "tmux",
        f'case "$*" in *new-session*) {real} "$@"; touch {shlex.quote(str(created))}; '
        f'sleep 2; exit 0;; esac\nexec {real} "$@"',
    )
    code = """
import sys, time
from pathlib import Path
from vauxhall.dashboard.terminals import Terminals

registry, directory, created = map(Path, sys.argv[1:])
terminals = Terminals(lambda *event: None, registry=registry)
terminals.start()
terminals.launch("claude", directory)
while not created.exists():
    time.sleep(0.02)
started = time.monotonic()
terminals.close(0.2)
assert time.monotonic() - started < 1
"""
    argv = [sys.executable, "-c", code, host.registry, host.root, created]
    subprocess.run(argv, check=True, timeout=WAIT_SECONDS)
    assert host.tmux("list-sessions")

    wait_until(lambda: not host.tmux("list-sessions"), "the end of the session")
    wait_until(lambda: host.handles() == [], "the release of its record")


def test_close_returns_while_the_registry_is_locked(host: TerminalHost) -> None:
    """A worker that waits for the lock can't hold up shutdown."""
    posted = Posted()
    with _running(host, posted) as terminals, host.held_lock():
        terminals.end("h1")
        posted.wait("terminals-found")
        started = time.monotonic()
        terminals.close(0.2)
        assert time.monotonic() - started < 2


def test_close_before_start_does_nothing(host: TerminalHost) -> None:
    """A dashboard that failed to start can still shut down, once."""
    threads = threading.active_count()
    posted = Posted()
    terminals = Terminals(posted, registry=host.registry)

    terminals.close(1)
    terminals.launch("claude", host.root)

    assert threading.active_count() == threads
    assert posted.events == [
        (
            "launch-done",
            {"ok": False, "handle": None, "error": "The dashboard is closing"},
        )
    ]


def test_a_renamed_session_keeps_its_agent(host: TerminalHost) -> None:
    """A session is found by its name, so a renamed one only looks ended."""
    host.agent("exec cat")
    handle = host.create(host.root)
    name = host.record(handle)["data"]["session_name"]
    host.tmux("rename-session", "-t", f"={name}", "mine")
    with _running(host, Posted(), timing=Timing(poll=0.05)):
        wait_until(lambda: host.handles() == [], "the release")

    assert host.tmux("list-sessions", "-F", "#{session_name}") == "mine"
    assert host.tmux("list-panes", "-t", "=mine:", "-F", "#{pane_current_command}")


def test_an_attachment_delays_an_end_but_not_a_link(host: TerminalHost) -> None:
    """A terminal that is being attached has its session for a moment."""
    host.agent("exec cat")
    handle = host.create(host.root)
    terminal = Terminal(handle, "Claude Code", str(host.root), CARD)
    posted = Posted()
    with _running(host, posted) as terminals:
        with host.busy_session(handle):
            terminals.save_link(terminal)
            wait_until(
                lambda: ("terminals-found", [terminal]) in posted.events, "the link"
            )
            terminals.end(handle)
            time.sleep(0.5)
            assert "end-done" not in dict(posted.events)
        assert posted.wait("end-done")["ok"]

    assert host.handles() == []


def test_a_session_in_use_is_not_released(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """A creation that outlived its dashboard isn't ended by the next one."""
    host.agent("exec cat")
    handle = host.create(host.root)
    records = json.loads(host.registry.read_text(encoding="utf-8"))
    records["sessions"][handle]["state"] = "creating"
    host.registry.write_text(json.dumps(records), encoding="utf-8")
    posted = Posted()
    timing = Timing(poll=0.05)
    with host.busy_session(handle), _running(host, posted, timing=timing):
        for _ in range(4):
            posted.wait("terminals-found")
        assert host.handles() == [handle]
    with _running(host, posted, timing=timing):
        wait_until(lambda: host.handles() == [], "the release")

    assert _logged(caplog) == []


def _refuse_kills(host: TerminalHost, *, once: bool) -> None:
    """Make tmux refuse to end a session."""
    flag = shlex.quote(str(host.root / "refused"))
    real = shlex.quote(host.real_tmux)
    host.fail_tmux(
        "kill-session",
        f'[ ! -e {flag} ] || exec {real} "$@"; touch {flag}' if once else ":",
    )


@pytest.mark.parametrize("poll", [60, 0.05], ids=["by the user", "by the worker"])
def test_a_failed_end_is_retried(host: TerminalHost, poll: float) -> None:
    """The terminal stays listed while its agent runs, until a retry succeeds."""
    host.agent("exec cat")
    handle = host.create(host.root)
    _refuse_kills(host, once=True)
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=poll)) as terminals:
        posted.wait("terminals-found")
        terminals.end(handle)
        wait_until(lambda: "end-done" in dict(posted.events), "the outcome")
        events = list(posted.events)
        index = [name for name, _ in events].index("end-done")
        assert not events[index][1]["ok"]
        assert [found.handle for found in events[index - 1][1]] == [handle]

        if poll == 60:
            terminals.end(handle)
        wait_until(lambda: ("terminals-found", []) in posted.events, "the end")

    assert host.handles() == []
    assert host.tmux("list-sessions") == ""


def test_a_session_that_cannot_be_released_is_logged_once(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """Each poll retries, but only the first failure is worth a line."""
    host.agent("exec cat")
    handle = host.create(host.root)
    _refuse_kills(host, once=False)
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)) as terminals:
        terminals.end(handle)
        assert not posted.wait("end-done")["ok"]
        for _ in range(4):
            assert len(posted.wait("terminals-found")) == 1

    requested, retried = _logged(caplog)
    assert "refused" in requested.getMessage()
    assert handle in retried.getMessage()
    assert "refused" in retried.getMessage()
    assert (retried.levelno, retried.exc_info) == (logging.WARNING, None)


def test_a_malformed_registry_is_logged_once(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """Nothing is posted until the file is valid again, so no link is lost."""
    host.agent("exec cat")
    host.create(host.root)
    valid = host.registry.read_text(encoding="utf-8")
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)) as terminals:
        for number in (1, 2):
            assert len(posted.wait("terminals-found")) == 1
            host.registry.write_text("not JSON", encoding="utf-8")
            wait_until(lambda n=number: len(_logged(caplog)) == n, "the warning")
            posted.events.clear()
            time.sleep(0.3)
            assert posted.events == []
            assert len(_logged(caplog)) == number
            host.registry.write_text(valid, encoding="utf-8")
        posted.wait("terminals-found")
        host.registry.write_text("not JSON", encoding="utf-8")
        terminals.end("h1")
        assert "is not a JSON file" in posted.wait("end-done")["error"]
        host.registry.write_text(valid, encoding="utf-8")


def test_a_failed_list_does_not_withhold_the_outcome(host: TerminalHost) -> None:
    """A dialog that waits for the outcome gets it, and the worker goes on."""
    posted = Posted()

    def post(name: str, data: object) -> None:
        """Record only outcomes."""
        if name == "terminals-found":
            msg = "the window is gone"
            raise RuntimeError(msg)
        posted(name, data)

    terminals = Terminals(post, registry=host.registry)
    for _ in range(2):
        terminals.end("h1")
        assert posted.wait("end-done")["handle"] == "h1"
    terminals.close(WAIT_SECONDS)


def test_a_link_that_cannot_be_saved_does_not_stop_the_worker(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """The failure is logged, and later requests are answered."""
    host.registry.parent.write_text("not a directory", encoding="utf-8")
    posted = Posted()
    try:
        with _running(host, posted) as terminals:
            terminals.save_link(Terminal("h1", "Claude Code", "/", CARD))
            terminals.end("h1")
            assert not posted.wait("end-done")["ok"]
    finally:
        host.registry.parent.unlink()

    assert all(record.exc_info is None for record in _logged(caplog))


def test_the_worker_imports_what_an_attachment_needs(host: TerminalHost) -> None:
    """The UI server's event loop must not wait for the import of diavlos."""
    host.registry.parent.mkdir()
    host.registry.write_text("malformed", encoding="utf-8")
    code = """
import queue, sys
from pathlib import Path
from vauxhall.dashboard.terminals import Terminals

posted = queue.SimpleQueue()
terminals = Terminals(
    lambda *event: posted.put(event), registry=Path(sys.argv[1])
)
child = "vauxhall.dashboard.terminal_child"
assert "diavlos" not in sys.modules and child not in sys.modules
terminals.start()
# Its outcome shows that the worker has started.
terminals.end("h1")
posted.get(timeout=15)
assert "diavlos.cli" in sys.modules and child in sys.modules
terminals.close(15)
"""
    try:
        subprocess.run([sys.executable, "-c", code, str(host.registry)], check=True)
    finally:
        host.registry.unlink()


def _change_record(host: TerminalHost, handle: str, **changes: object) -> None:
    """Change fields of a registry record."""
    data = json.loads(host.registry.read_text(encoding="utf-8"))
    data["sessions"][handle].update(changes)
    host.registry.write_text(json.dumps(data), encoding="utf-8")


def test_an_ended_session_is_released(host: TerminalHost) -> None:
    """A finished agent leaves no record or directory."""
    host.agent("exec cat")
    ended, running = host.create(host.root), host.create(host.root)
    assert _leftovers(ended)
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)):
        assert len(posted.wait("terminals-found")) == 2
        _kill(host, ended)
        wait_until(lambda: ended not in host.handles(), "the release")

    assert host.handles() == [running]
    assert host.status(running) is SessionStatus.ACTIVE
    assert not _leftovers(ended)


def test_a_killed_creation_is_cleaned_up(host: TerminalHost) -> None:
    """Nothing else would end its session, and it isn't listed meanwhile."""
    host.agent("exec cat")
    handle = host.create(host.root)
    _change_record(host, handle, state="creating")
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)):
        assert posted.wait("terminals-found") == []
        wait_until(lambda: host.handles() == [], "the release")

    assert host.tmux("list-sessions") == ""
    assert not _leftovers(handle)


@pytest.mark.parametrize("user_data", [None, {"agent": "other", "card": None}])
def test_a_session_of_no_known_agent_is_not_listed(
    host: TerminalHost, user_data: object
) -> None:
    """It is still released when it ends."""
    host.agent("exec cat")
    handle = host.create(host.root)
    _change_record(host, handle, user_data=user_data)
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)):
        assert posted.wait("terminals-found") == []
        assert host.handles() == [handle]
        _kill(host, handle)
        wait_until(lambda: host.handles() == [], "the release")


@pytest.mark.parametrize("card", ["s1", ["Claude Code"], ["Claude Code", 1]])
def test_a_malformed_saved_card_is_ignored(host: TerminalHost, card: object) -> None:
    """The terminal is still listed, without a card."""
    host.agent("exec cat")
    handle = host.create(host.root)
    _change_record(host, handle, user_data={"agent": "claude", "card": card})
    posted = Posted()
    with _running(host, posted):
        assert [terminal.card for terminal in posted.wait("terminals-found")] == [None]


def test_only_a_session_that_still_looks_ended_is_released(host: TerminalHost) -> None:
    """The status is checked again under the lock."""
    host.agent("exec cat")
    running = host.create(host.root)

    failures = asyncio.run(terminal_sessions.release(host.registry, [running, "gone"]))

    assert failures == {}
    assert host.status(running) is SessionStatus.ACTIVE


def test_end_removes_the_session(host: TerminalHost) -> None:
    """Ending it again, as after the agent has just exited, succeeds too."""
    host.agent("exec cat")
    handle = host.create(host.root)
    posted = Posted()
    with _running(host, posted) as terminals:
        assert len(posted.wait("terminals-found")) == 1
        for _ in range(2):
            terminals.end(handle)
            assert posted.wait("terminals-found") == []
            assert posted.wait("end-done") == {
                "ok": True,
                "handle": handle,
                "error": None,
            }

    assert host.tmux("list-sessions") == ""


def test_a_saved_link_survives_a_restart(host: TerminalHost) -> None:
    """The link is saved as it was when saving was requested."""
    host.agent("exec cat")
    host.create(host.root)
    posted = Posted()
    with _running(host, posted) as terminals:
        (terminal,) = posted.wait("terminals-found")
        with host.held_lock():
            terminal.card = CARD
            terminals.save_link(terminal)
            terminal.card = None
        terminals.save_link(Terminal("gone", "Claude Code", "/", CARD))

    posted = Posted()
    with _running(host, posted):
        assert [found.card for found in posted.wait("terminals-found")] == [CARD]


@pytest.mark.parametrize(
    ("failure", "message", "level"),
    [
        (OSError("no more processes"), "no more processes", logging.WARNING),
        (TypeError(), "TypeError", logging.ERROR),
    ],
)
def test_a_launch_that_cannot_start_is_reported(
    host: TerminalHost,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    message: str,
    level: int,
) -> None:
    """The worker answers the next request too, and a bug keeps its traceback."""

    def launch(*_: object, **__: object) -> None:
        """Fail."""
        raise failure

    posted = Posted()
    with _running(host, posted, launch=launch) as terminals:
        for _ in range(2):
            terminals.launch("claude", host.root)
            assert posted.wait("launch-done")["error"] == message

    for record in _logged(caplog):
        assert record.levelno == level
        assert bool(record.exc_info) == (level == logging.ERROR)
