# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for tracking launched sessions, on a private tmux server."""

import asyncio
import fcntl
import json
import logging
import os
import shlex
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from diavlos import (
    Diavlos,
    LocalTransport,
    SessionFactory,
    SessionStatus,
    SessionType,
)
from diavlos.cli import RegistryFile, default_registry

from tests.dashboard.terminal_host import WAIT_SECONDS, TerminalHost, wait_until
from vauxhall.dashboard.terminal_links import LinkTable, Terminal
from vauxhall.dashboard.terminals import Terminals, Timing

CARD = ("Claude Code", "s1")


class Posted:
    """The events that a worker thread posts."""

    def __init__(self) -> None:
        """Start with no event."""
        self.events: list[tuple[str, Any]] = []

    def __call__(self, name: str, data: object) -> None:
        """Record an event.

        Args:
            name: The event name.
            data: The payload.
        """
        self.events.append((name, data))

    def wait(self, name: str) -> Any:  # noqa: ANN401
        """Wait for an event, and forget it and those before it.

        Args:
            name: The event name.

        Returns:
            Its payload.
        """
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
    """Run terminals on the private host.

    Args:
        host: The private terminal host.
        posted: Receives the events.
        **options: More arguments for ``Terminals``.

    Yields:
        The started terminals.
    """
    terminals = Terminals(posted, LinkTable(), registry=host.registry, **options)
    terminals.start()
    try:
        yield terminals
    finally:
        terminals.close(WAIT_SECONDS)


@contextmanager
def _held_lock(host: TerminalHost) -> Iterator[None]:
    """Hold the registry lock as another process would.

    Args:
        host: The private terminal host.

    Yields:
        Nothing.
    """
    host.registry.parent.mkdir(exist_ok=True)
    with host.registry.with_name("sessions.json.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _create_elsewhere(host: TerminalHost, user_data: object = None) -> str:
    """Create a session as diavlos-cli does.

    Args:
        host: The private terminal host.
        user_data: What to record with it.

    Returns:
        The handle.
    """

    async def create() -> str:
        """Create the session.

        Returns:
            The handle.
        """
        async with RegistryFile(host.registry).locked() as sessions:
            session = await Diavlos(
                LocalTransport(), SessionFactory(), sessions
            ).create_session(
                SessionType.TMUX,
                session_name=f"other-{len(sessions.list_sessions())}",
                workspace=str(host.root),
                user_data=user_data,
            )
            with session:
                return session.handle_id

    return asyncio.run(create())


def test_launch_lists_the_terminal_before_it_reports(host: TerminalHost) -> None:
    """The page knows the handle that a finished launch names.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    posted = Posted()
    with _running(host, posted) as terminals:
        assert posted.wait("terminals-found") == []

        terminals.launch("claude", host.root)
        found = posted.wait("terminals-found")
        done = posted.wait("launch-done")

    handle = done["handle"]
    assert done == {"ok": True, "handle": handle, "error": None}
    assert found == [Terminal(handle, "claude", "Claude Code", str(host.root), None)]
    assert host.status(handle) is SessionStatus.ACTIVE


def test_only_running_launched_sessions_are_listed(host: TerminalHost) -> None:
    """Sessions of diavlos-cli, other hosts, and other shapes are left out.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    launched = host.create(host.root)
    ended = host.create(host.root)
    host.tmux("kill-session", "-t", f"={host.record(ended)['data']['session_name']}")
    for user_data in (
        None,
        "text",
        {"vauxhall": None},
        {"vauxhall": {"agent": "other", "card": None}},
        {"vauxhall": {"agent": ["claude"], "card": None}},
    ):
        _create_elsewhere(host, user_data)
    data = json.loads(host.registry.read_text(encoding="utf-8"))
    remote = json.loads(json.dumps(data["sessions"][launched]).replace(launched, "far"))
    remote["data"]["host"] = "me@elsewhere"
    pending = json.loads(json.dumps(data["sessions"][launched]).replace(launched, "p"))
    pending["state"] = "creating"
    both = {**data["sessions"], "far": remote, "p": pending}
    host.registry.write_text(json.dumps({"sessions": both}), encoding="utf-8")
    posted = Posted()
    try:
        with _running(host, posted):
            found = posted.wait("terminals-found")
    finally:
        host.registry.write_text(json.dumps(data), encoding="utf-8")

    assert [terminal.handle for terminal in found] == [launched]


@pytest.mark.parametrize("card", ["s1", ["Claude Code"], ["Claude Code", 1]])
def test_a_malformed_saved_card_is_ignored(host: TerminalHost, card: object) -> None:
    """The terminal is still listed, without a card.

    Args:
        host: The private terminal host.
        card: The recorded card.
    """
    _create_elsewhere(host, {"vauxhall": {"agent": "claude", "card": card}})
    posted = Posted()
    with _running(host, posted):
        assert [terminal.card for terminal in posted.wait("terminals-found")] == [None]


def test_a_session_that_ends_disappears(host: TerminalHost) -> None:
    """The idle worker reads the registry again, and keeps the record.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    handle = host.create(host.root)
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)):
        assert len(posted.wait("terminals-found")) == 1
        host.tmux("kill-server")
        wait_until(lambda: ("terminals-found", []) in posted.events, "the end")

    assert host.handles() == [handle]


def test_a_session_that_cannot_be_checked_stays_listed(host: TerminalHost) -> None:
    """A tmux that doesn't answer hasn't ended the agent.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    host.create(host.root)
    real = shlex.quote(host.real_tmux)
    tmux = host.programs / "tmux"
    tmux.write_text(
        f'#!/bin/sh\n[ "$1" != display-message ] || exit 124\nexec {real} "$@"\n',
        encoding="utf-8",
    )
    tmux.chmod(0o755)
    posted = Posted()
    with _running(host, posted):
        assert len(posted.wait("terminals-found")) == 1


def test_a_dashboard_inside_tmux_uses_the_default_server(
    host: TerminalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The enclosing tmux server is neither listed nor asked to end a session.

    Args:
        host: The private terminal host.
        monkeypatch: Pytest monkeypatch fixture.
    """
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
    """The window stays responsive while another process holds the lock.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    posted = Posted()
    with _running(host, posted) as terminals:
        with _held_lock(host):
            posted.wait("terminals-found")
            started = time.monotonic()
            terminals.launch("claude", host.root)
            terminals.save_link(Terminal("h", "claude", "Claude Code", "/", CARD))
            terminals.end("h")
            assert time.monotonic() - started < 0.5
            time.sleep(1)
            assert posted.events == []
        assert posted.wait("launch-done")["ok"]
        assert not posted.wait("end-done")["ok"]


def test_a_failed_launch_reports_the_reason(host: TerminalHost) -> None:
    """The child's line on standard error is the reason.

    Args:
        host: The private terminal host.
    """
    posted = Posted()
    with _running(host, posted) as terminals:
        terminals.launch("claude", host.root / "missing")
        done = posted.wait("launch-done")

    assert not done["ok"]
    assert done["handle"] is None
    assert done["error"].startswith("Can't open the directory")


def test_a_launch_that_cannot_start_is_reported(host: TerminalHost) -> None:
    """The worker survives, and answers the next request.

    Args:
        host: The private terminal host.
    """

    def launch(*_: object, **__: object) -> None:
        """Fail as a full process table does.

        Raises:
            OSError: Always.
        """
        msg = "no more processes"
        raise OSError(msg)

    posted = Posted()
    with _running(host, posted, launch=launch) as terminals:
        for _ in range(2):
            terminals.launch("claude", host.root)
            assert posted.wait("launch-done") == {
                "ok": False,
                "handle": None,
                "error": "no more processes",
            }


def test_the_child_gets_a_clean_environment(
    host: TerminalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child gets no broker password, and no Ctrl+C from the terminal.

    Args:
        host: The private terminal host.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv("VAUXHALL_MQTT_PASSWORD", "hunter2")
    options: dict[str, Any] = {}

    def launch(_: list[str], **kwargs: Any) -> subprocess.Popen[str]:  # noqa: ANN401
        """Record the options, and start a child that prints a handle.

        Args:
            **kwargs: The options.

        Returns:
            The child.
        """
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
    """The child is interrupted, so it ends the session that it started.

    Args:
        host: The private terminal host.
    """
    host.tmux("new-session", "-d", "-s", "keeper", "cat")
    host.fail_tmux("send-keys", "sleep 60")
    posted = Posted()
    with _running(host, posted, timing=Timing(create=3)) as terminals:
        terminals.launch("claude", host.root)
        done = posted.wait("launch-done")

    assert done == {
        "ok": False,
        "handle": None,
        "error": "Timed out after 3 seconds: Interrupted while creating the session",
    }
    assert host.tmux("list-sessions", "-F", "#{session_name}") == "keeper"
    assert host.handles() == []


def test_a_launch_that_waits_too_long_for_the_registry_ends(
    host: TerminalHost,
) -> None:
    """A lock that is never released doesn't block later requests for good.

    Args:
        host: The private terminal host.
    """
    posted = Posted()
    timing = Timing(create=1.5)
    with _running(host, posted, timing=timing) as terminals, _held_lock(host):
        terminals.launch("claude", host.root)
        error = posted.wait("launch-done")["error"]

    assert error.startswith("Timed out after 1.5 seconds: Interrupted while")
    assert not host.registry.exists()


def _stubborn(_: list[str], **kwargs: Any) -> subprocess.Popen[str]:  # noqa: ANN401
    """Start a child that ignores an interrupt.

    Args:
        **kwargs: The options.

    Returns:
        The child.
    """
    return subprocess.Popen(["/bin/sh", "-c", 'trap "" INT; exec sleep 60'], **kwargs)


def test_a_child_that_ignores_the_interrupt_is_killed(host: TerminalHost) -> None:
    """The reason says that a session may be left.

    Args:
        host: The private terminal host.
    """
    posted = Posted()
    timing = Timing(create=1, grace=0.2)
    with _running(host, posted, launch=_stubborn, timing=timing) as terminals:
        terminals.launch("claude", host.root)
        error = posted.wait("launch-done")["error"]

    assert error.startswith("Timed out after 1 seconds: ")
    assert "may still run" in error


def test_close_interrupts_a_running_launch(host: TerminalHost) -> None:
    """Shutdown leaves no half-made session, and starts no queued one.

    Args:
        host: The private terminal host.
    """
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


def test_close_kills_a_launch_that_outlives_the_timeout(host: TerminalHost) -> None:
    """Shutdown doesn't wait longer than it was told.

    Args:
        host: The private terminal host.
    """
    children: list[subprocess.Popen[str]] = []

    def launch(argv: list[str], **kwargs: Any) -> subprocess.Popen[str]:  # noqa: ANN401
        """Start and remember a stubborn child.

        Args:
            argv: The command.
            **kwargs: The options.

        Returns:
            The child.
        """
        child = _stubborn(argv, **kwargs)
        # Until it sleeps, an interrupt would end it.
        comm = Path(f"/proc/{child.pid}/comm")
        wait_until(lambda: comm.read_text() == "sleep\n", "the trap")
        children.append(child)
        return child

    posted = Posted()
    with _running(host, posted, launch=launch) as terminals:
        terminals.launch("claude", host.root)
        wait_until(lambda: bool(children), "the child")
        started = time.monotonic()
        terminals.close(0.3)
        assert time.monotonic() - started < 2
        assert not posted.wait("launch-done")["ok"]

    assert children[0].returncode == -9


def test_close_returns_while_the_registry_is_locked(host: TerminalHost) -> None:
    """A worker that waits for the lock can't hold up shutdown.

    Args:
        host: The private terminal host.
    """
    posted = Posted()
    with _running(host, posted) as terminals, _held_lock(host):
        terminals.end("h1")
        posted.wait("terminals-found")
        started = time.monotonic()
        terminals.close(0.2)
        assert time.monotonic() - started < 2


def test_close_before_start_does_nothing(host: TerminalHost) -> None:
    """A dashboard that failed to start can still shut down, once.

    Args:
        host: The private terminal host.
    """
    threads = threading.active_count()
    posted = Posted()
    terminals = Terminals(posted, LinkTable(), registry=host.registry)

    terminals.close(1)
    terminals.launch("claude", host.root)

    assert threading.active_count() == threads
    assert posted.events == [
        (
            "launch-done",
            {"ok": False, "handle": None, "error": "The dashboard is closing"},
        )
    ]


def test_end_removes_only_a_launched_session(host: TerminalHost) -> None:
    """A session of diavlos-cli is refused, and stays.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    launched, other = host.create(host.root), _create_elsewhere(host)
    posted = Posted()
    with _running(host, posted) as terminals:
        posted.wait("terminals-found")
        for handle in (other, "unknown"):
            terminals.end(handle)
            assert posted.wait("end-done") == {
                "ok": False,
                "handle": handle,
                "error": "Vauxhall didn't launch this session",
            }

        terminals.end(launched)
        found = posted.wait("terminals-found")
        done = posted.wait("end-done")

    assert found == []
    assert done == {"ok": True, "handle": launched, "error": None}
    assert host.handles() == [other]
    assert host.tmux("list-sessions", "-F", "#{session_name}") == "other-1"


def test_a_saved_link_survives_a_restart(host: TerminalHost) -> None:
    """The link is saved as it was when saving was requested.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    handle = host.create(host.root)
    other = _create_elsewhere(host)
    posted = Posted()
    with _running(host, posted) as terminals:
        (terminal,) = posted.wait("terminals-found")
        with _held_lock(host):
            terminal.card = CARD
            terminals.save_link(terminal)
            terminal.card = None
        terminals.save_link(Terminal(other, "claude", "Claude Code", "/", CARD))
        terminals.save_link(Terminal("gone", "claude", "Claude Code", "/", CARD))

    posted = Posted()
    with _running(host, posted):
        assert [found.card for found in posted.wait("terminals-found")] == [CARD]
    assert host.record(handle)["user_data"] == {
        "vauxhall": {"agent": "claude", "card": list(CARD)}
    }
    assert host.record(other)["user_data"] is None


def test_a_malformed_registry_is_logged_once(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """Nothing is listed until the file is valid again.

    Args:
        host: The private terminal host.
        caplog: Pytest log capture fixture.
    """
    host.agent("exec cat")
    host.create(host.root)
    valid = host.registry.read_text(encoding="utf-8")
    posted = Posted()

    def count(*, listed: int) -> Callable[[], bool]:
        """Check the latest event.

        Args:
            listed: How many terminals it should list.

        Returns:
            The check.
        """
        return lambda: bool(posted.events) and len(posted.events[-1][1]) == listed

    with (
        caplog.at_level(logging.WARNING, "vauxhall"),
        _running(host, posted, timing=Timing(poll=0.05)),
    ):
        for number in (1, 2):
            wait_until(count(listed=1), "the terminal")
            host.registry.write_text("not JSON", encoding="utf-8")
            wait_until(count(listed=0), "the empty list")
            time.sleep(0.3)
            assert len(caplog.records) == number
            host.registry.write_text(valid, encoding="utf-8")


def test_a_failed_event_does_not_stop_the_worker(host: TerminalHost) -> None:
    """An event that can't be posted loses only itself.

    Args:
        host: The private terminal host.
    """
    posted = Posted()
    failures = [RuntimeError("the window is gone")]

    def post(name: str, data: object) -> None:
        """Fail once, then record.

        Args:
            name: The event name.
            data: The payload.
        """
        if failures:
            raise failures.pop()
        posted(name, data)

    terminals = Terminals(
        post, LinkTable(), registry=host.registry, timing=Timing(poll=0.05)
    )
    terminals.start()
    posted.wait("terminals-found")
    terminals.close(WAIT_SECONDS)


def test_the_registry_defaults_to_that_of_diavlos_cli() -> None:
    """Sessions are shared with diavlos-cli."""
    terminals = Terminals(Posted(), LinkTable())

    assert terminals.registry_path() == default_registry()
