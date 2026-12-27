# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for tracking launched sessions, on a private tmux server."""

import asyncio
import fcntl
import json
import logging
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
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
from vauxhall.dashboard import terminals as backend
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


def _kill(host: TerminalHost, handle: str) -> None:
    """End a session's tmux session behind diavlos's back.

    Args:
        host: The private terminal host.
        handle: The session's handle.
    """
    host.tmux("kill-session", "-t", f"={host.record(handle)['data']['session_name']}")


def _place(host: TerminalHost) -> list[str]:
    """Return the place that sessions of the private host record.

    Args:
        host: The private terminal host.

    Returns:
        The host name and the tmux directory.
    """
    return [socket.gethostname(), str(host.root)]


def _leftovers(handle: str) -> list[Path]:
    """List what diavlos keeps in /tmp for a session.

    Args:
        handle: The session's handle.

    Returns:
        The directories.
    """
    return list(Path("/tmp").glob(f"diavlos-session-*{handle}*"))  # noqa: S108


def _logged(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """List Vauxhall's log records.

    Args:
        caplog: Pytest log capture fixture.

    Returns:
        The records.
    """
    return [record for record in caplog.records if record.name.startswith("vauxhall")]


def _once_ready(
    ready: Callable[[int], bool],
    start: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
) -> Callable[..., subprocess.Popen[str]]:
    """Make a launch whose timeout starts only when the child is waiting.

    Args:
        ready: Tells from the child's process ID whether it waits.
        start: Starts the child.

    Returns:
        The launch function.
    """

    def launch(argv: list[str], **kwargs: Any) -> subprocess.Popen[str]:  # noqa: ANN401
        """Start the child and wait until it is ready.

        Args:
            argv: The command.
            **kwargs: The options.

        Returns:
            The child.
        """
        child = start(argv, **kwargs)
        wait_until(lambda: ready(child.pid), "the child")
        return child

    return launch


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
        {"vauxhall": {"agent": "other", "card": None, "place": _place(host)}},
        {"vauxhall": {"agent": ["claude"], "card": None, "place": _place(host)}},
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
    launched = {"agent": "claude", "card": card, "place": _place(host)}
    _create_elsewhere(host, {"vauxhall": launched})
    posted = Posted()
    with _running(host, posted):
        assert [terminal.card for terminal in posted.wait("terminals-found")] == [None]


def test_an_ended_session_is_released(host: TerminalHost) -> None:
    """A finished agent leaves no record or directory, and others are left alone.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    ended, starting = host.create(host.root), host.create(host.root)
    other = _create_elsewhere(host)
    data = json.loads(host.registry.read_text(encoding="utf-8"))
    data["sessions"][starting]["state"] = "creating"
    host.registry.write_text(json.dumps(data), encoding="utf-8")
    assert _leftovers(ended)
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)):
        assert [found.handle for found in posted.wait("terminals-found")] == [ended]
        for handle in (ended, starting, other):
            _kill(host, handle)
        wait_until(lambda: ("terminals-found", []) in posted.events, "the end")
        wait_until(lambda: ended not in host.handles(), "the release")
        time.sleep(0.3)

    assert host.handles() == [starting, other]
    assert not _leftovers(ended)
    assert _leftovers(other)


def test_only_a_session_that_still_looks_ended_is_released(host: TerminalHost) -> None:
    """The status is checked again under the lock.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    running, other = host.create(host.root), _create_elsewhere(host)
    _kill(host, other)

    failures = asyncio.run(backend._release(host.registry, [running, other, "gone"]))

    assert failures == {}
    assert host.handles() == [running, other]
    assert host.status(running) is SessionStatus.ACTIVE


def test_a_registry_that_breaks_before_a_release_is_logged_once(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """The failure is reported for the session that waits for its release.

    Args:
        host: The private terminal host.
        caplog: Pytest log capture fixture.
    """
    host.registry.parent.mkdir()
    host.registry.write_text("not JSON", encoding="utf-8")
    terminals = Terminals(Posted(), LinkTable(), registry=host.registry)
    terminals._releasable = ["h1"]

    terminals._release_ended()
    terminals._release_ended()
    host.registry.unlink()

    (record,) = _logged(caplog)
    assert record.getMessage().startswith("Could not release session h1: ")


def test_releasing_does_not_wait_long_for_the_registry(host: TerminalHost) -> None:
    """Terminals are still tracked while another process holds the lock.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    ended = host.create(host.root)
    _kill(host, ended)
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)):
        with _held_lock(host):
            for _ in range(3):
                assert posted.wait("terminals-found") == []
            assert host.handles() == [ended]
        wait_until(lambda: host.handles() == [], "the release")


def test_a_session_that_cannot_be_checked_stays_listed(host: TerminalHost) -> None:
    """A tmux that doesn't answer hasn't ended the agent.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    handle = host.create(host.root)
    real = shlex.quote(host.real_tmux)
    tmux = host.programs / "tmux"
    tmux.write_text(
        f'#!/bin/sh\n[ "$1" != display-message ] || exit 124\nexec {real} "$@"\n',
        encoding="utf-8",
    )
    tmux.chmod(0o755)
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)):
        for _ in range(4):
            assert len(posted.wait("terminals-found")) == 1

    assert host.handles() == [handle]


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


def test_a_failed_launch_reports_the_reason(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """The child's line on standard error is the reason, logged without traceback.

    Args:
        host: The private terminal host.
        caplog: Pytest log capture fixture.
    """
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


def test_an_unexpected_failure_keeps_its_traceback(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """A bug is still reported to the page, and logged as an error.

    Args:
        host: The private terminal host.
        caplog: Pytest log capture fixture.
    """

    def launch(*_: object, **__: object) -> None:
        """Fail as a bug does.

        Raises:
            TypeError: Always.
        """
        raise TypeError

    posted = Posted()
    with _running(host, posted, launch=launch) as terminals:
        terminals.launch("claude", host.root)
        assert posted.wait("launch-done")["error"] == "TypeError"

    (record,) = _logged(caplog)
    assert record.levelno == logging.ERROR
    assert record.exc_info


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
    sending = host.root / "sending"
    host.fail_tmux("send-keys", f"touch {shlex.quote(str(sending))}; sleep 60")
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
    """A lock that is never released doesn't block later requests for good.

    Args:
        host: The private terminal host.
    """

    def waits(pid: int) -> bool:
        """Check whether a child has opened the lock file.

        Args:
            pid: The child's process ID.

        Returns:
            Whether it has.
        """
        for descriptor in Path(f"/proc/{pid}/fd").iterdir():
            with suppress(FileNotFoundError):
                if descriptor.readlink().name == "sessions.json.lock":
                    return True
        return False

    posted = Posted()
    options = {"launch": _once_ready(waits), "timing": Timing(create=0.1)}
    with _running(host, posted, **options) as terminals, _held_lock(host):
        terminals.launch("claude", host.root)
        error = posted.wait("launch-done")["error"]

    assert error.startswith("Timed out after 0.1 seconds: Interrupted while")
    assert not host.registry.exists()


def _start_stubborn(_: list[str], **kwargs: Any) -> subprocess.Popen[str]:  # noqa: ANN401
    """Start a child that ignores an interrupt once it sleeps.

    Args:
        **kwargs: The options.

    Returns:
        The child.
    """
    return subprocess.Popen(["/bin/sh", "-c", 'trap "" INT; exec sleep 60'], **kwargs)


_stubborn = _once_ready(
    lambda pid: Path(f"/proc/{pid}/comm").read_text() == "sleep\n", _start_stubborn
)


def test_a_child_that_ignores_the_interrupt_is_killed(host: TerminalHost) -> None:
    """The reason says that a session may be left.

    Args:
        host: The private terminal host.
    """
    posted = Posted()
    timing = Timing(create=0.1, grace=0.2)
    with _running(host, posted, launch=_stubborn, timing=timing) as terminals:
        terminals.launch("claude", host.root)
        error = posted.wait("launch-done")["error"]

    assert error.startswith("Timed out after 0.1 seconds: ")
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


def _refuse_kills(host: TerminalHost, *, once: bool) -> None:
    """Make tmux refuse to end a session.

    Args:
        host: The private terminal host.
        once: Whether only the first attempt fails.
    """
    flag = shlex.quote(str(host.root / "refused"))
    real = shlex.quote(host.real_tmux)
    host.fail_tmux(
        "kill-session",
        f'[ ! -e {flag} ] || exec {real} "$@"; touch {flag}' if once else ":",
    )


@pytest.mark.parametrize("poll", [60, 0.05], ids=["by the user", "by the worker"])
def test_a_failed_end_is_retried(host: TerminalHost, poll: float) -> None:
    """The terminal stays listed while its agent runs, until a retry succeeds.

    Args:
        host: The private terminal host.
        poll: The worker's idle interval.
    """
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
    """Each poll retries, but only the first failure is worth a line.

    Args:
        host: The private terminal host.
        caplog: Pytest log capture fixture.
    """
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


def test_end_removes_only_a_launched_session(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """A session of diavlos-cli is refused, and stays.

    Args:
        host: The private terminal host.
        caplog: Pytest log capture fixture.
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
    assert [(r.levelno, r.exc_info) for r in _logged(caplog)] == [
        (logging.WARNING, None)
    ] * 2
    assert host.handles() == [other]
    assert host.tmux("list-sessions", "-F", "#{session_name}") == "other-1"


@pytest.mark.parametrize("state", ["active", "cleanup_pending"])
def test_sessions_of_another_place_are_left_alone(
    host: TerminalHost, state: str
) -> None:
    """They look ended from here, but may still run where they were launched.

    Args:
        host: The private terminal host.
        state: The state of their records.
    """
    machine, directory = _place(host)
    places: list[object] = [
        ["elsewhere", directory],
        [machine, "/elsewhere"],
        [machine, ""],
        [machine],
        machine,
        None,
    ]
    host.agent("exec cat")
    others = [host.create(host.root) for _ in range(len(places) + 1)]
    ended = host.create(host.root)
    data = json.loads(host.registry.read_text(encoding="utf-8"))
    for handle, place in zip(others, [*places, None], strict=True):
        record = data["sessions"][handle]
        record["state"] = state
        record["user_data"]["vauxhall"]["place"] = place
    # As an earlier version recorded it.
    del data["sessions"][others[-1]]["user_data"]["vauxhall"]["place"]
    host.registry.write_text(json.dumps(data), encoding="utf-8")
    host.tmux("kill-server")
    before = [host.record(handle) for handle in others]
    posted = Posted()
    with _running(host, posted, timing=Timing(poll=0.05)) as terminals:
        assert posted.wait("terminals-found") == []
        wait_until(lambda: ended not in host.handles(), "the release")
        for handle in others:
            terminals.save_link(Terminal(handle, "claude", "Claude Code", "/", CARD))
            terminals.end(handle)
            assert posted.wait("terminals-found") == []
            assert posted.wait("end-done")["error"] == (
                "This session was launched on another machine or with another "
                "TMUX_TMPDIR"
            )
        assert asyncio.run(backend._release(host.registry, others)) == {}

    assert host.handles() == others
    assert [host.record(handle) for handle in others] == before


def test_a_dashboard_with_another_tmux_directory_keeps_a_running_agent(
    host: TerminalHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dashboard that can reach the session still lists it afterwards.

    Args:
        host: The private terminal host.
        monkeypatch: Pytest monkeypatch fixture.
    """
    host.agent("exec cat")
    handle = host.create(host.root)
    elsewhere = host.root / "elsewhere"
    elsewhere.mkdir()
    posted = Posted()
    with monkeypatch.context() as other:
        other.setenv("TMUX_TMPDIR", str(elsewhere))
        with _running(host, posted, timing=Timing(poll=0.05)):
            for _ in range(4):
                assert posted.wait("terminals-found") == []

    posted = Posted()
    with _running(host, posted):
        assert [found.handle for found in posted.wait("terminals-found")] == [handle]
    assert host.status(handle) is SessionStatus.ACTIVE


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
        "vauxhall": {"agent": "claude", "card": list(CARD), "place": _place(host)}
    }
    assert host.record(other)["user_data"] is None


def test_a_malformed_registry_is_logged_once(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """Nothing is posted until the file is valid again, so no link is lost.

    Args:
        host: The private terminal host.
        caplog: Pytest log capture fixture.
    """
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
    """A dialog that waits for the outcome gets it, and the worker goes on.

    Args:
        host: The private terminal host.
    """
    posted = Posted()

    def post(name: str, data: object) -> None:
        """Record only outcomes.

        Args:
            name: The event name.
            data: The payload.

        Raises:
            RuntimeError: For a list of terminals.
        """
        if name == "terminals-found":
            msg = "the window is gone"
            raise RuntimeError(msg)
        posted(name, data)

    terminals = Terminals(post, LinkTable(), registry=host.registry)
    for _ in range(2):
        terminals.end("h1")
        assert posted.wait("end-done")["handle"] == "h1"
    terminals.close(WAIT_SECONDS)


def test_a_link_that_cannot_be_saved_does_not_stop_the_worker(
    host: TerminalHost, caplog: pytest.LogCaptureFixture
) -> None:
    """The failure is logged, and later requests are answered.

    Args:
        host: The private terminal host.
        caplog: Pytest log capture fixture.
    """
    host.registry.parent.write_text("not a directory", encoding="utf-8")
    posted = Posted()
    try:
        with _running(host, posted) as terminals:
            terminals.save_link(Terminal("h1", "claude", "Claude Code", "/", CARD))
            terminals.end("h1")
            assert not posted.wait("end-done")["ok"]
    finally:
        host.registry.parent.unlink()

    assert all(record.exc_info is None for record in _logged(caplog))


def test_the_registry_defaults_to_that_of_diavlos_cli() -> None:
    """Sessions are shared with diavlos-cli."""
    terminals = Terminals(Posted(), LinkTable())

    assert terminals.registry_path() == default_registry()


def test_the_worker_imports_what_an_attachment_needs(host: TerminalHost) -> None:
    """The UI server's event loop must not wait for the import of diavlos.

    Args:
        host: The private terminal host, whose registry can't be read.
    """
    host.registry.parent.mkdir()
    host.registry.write_text("malformed", encoding="utf-8")
    code = """
import queue, sys
from pathlib import Path
from vauxhall.dashboard.terminal_links import LinkTable
from vauxhall.dashboard.terminals import Terminals

posted = queue.SimpleQueue()
terminals = Terminals(
    lambda *event: posted.put(event), LinkTable(), registry=Path(sys.argv[1])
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
