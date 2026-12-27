# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Launch, list, and end agent sessions through diavlos, on a worker thread.

This module imports diavlos, and ``terminal_child``, only on the worker, which
runs only where both are available.
"""

import asyncio
import dataclasses
import importlib.util
import logging
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from vauxhall.dashboard.terminal_links import Card, LinkTable, Terminal
from vauxhall.hooks.agents import INSTALLERS

if TYPE_CHECKING:
    from diavlos import Diavlos, SessionRegistry

logger = logging.getLogger(__name__)

CLOSING = "The dashboard is closing"

# How long the release of ended sessions waits for the registry lock. It is
# tried again at the next poll, so it needn't hold up the worker.
_RELEASE_LOCK_SECONDS = 1

_Event = tuple[str, dict[str, object]]
_Job = Callable[[], _Event | None]


class TerminalError(Exception):
    """A request failed for a reason that the message explains."""


@dataclasses.dataclass(frozen=True)
class Timing:
    """The worker's intervals, in seconds.

    Attributes:
        poll: How long the worker idles before it reads the registry again.
        create: How long a session may take to start.
        grace: How long an interrupted creation may clean up. diavlos lets a
            step finish for 10 seconds before it rolls back.
    """

    poll: float = 5
    create: float = 60
    grace: float = 20


class Terminals:
    """The sessions that Vauxhall launched, in the registry of ``diavlos-cli``.

    The UI thread calls the public methods, which wait for neither the registry
    lock nor a child process; only ``close`` waits, for a limited time. One
    daemon thread runs the requests in order. It posts ``terminals-found``, a
    list of ``Terminal``, after each request and each idle interval, unless the
    registry can't be read, and then the request's ``launch-done`` or
    ``end-done``.

    When idle, it also releases what diavlos keeps for launched sessions that
    have ended, and tries again to end those that a request failed to end.

    Attributes:
        links: The link table, which the owner updates on the UI thread. The
            worker never uses it.
    """

    def __init__(
        self,
        post: Callable[[str, object], None],
        links: LinkTable,
        *,
        registry: Path | None = None,
        launch: Callable[..., Any] = subprocess.Popen,
        timing: Timing | None = None,
    ) -> None:
        """Initialize without starting the worker.

        Args:
            post: Posts an event without waiting; called from any thread.
            links: The link table.
            registry: The diavlos registry file, or ``None`` for that of
                ``diavlos-cli``.
            launch: Starts the child, with ``subprocess.Popen``'s arguments.
            timing: The worker's intervals.
        """
        self.links = links
        self._post = post
        self._registry = registry
        self._launch = launch
        self._timing = timing or Timing()
        self._jobs: queue.SimpleQueue[_Job | None] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        # Used by the worker only.
        self._unreadable = False
        self._releasable: list[str] = []
        self._unreleased: set[str] = set()
        # Guards the fields below, which the worker shares with close().
        self._lock = threading.Lock()
        self._closing = False
        self._child: Any = None
        self._interrupted = False

    @staticmethod
    def unavailable_reason(
        *,
        platform: str = sys.platform,
        which: Callable[[str], object | None] = shutil.which,
        find_spec: Callable[[str], object | None] = importlib.util.find_spec,
    ) -> str | None:
        """Return why this machine can't open terminals.

        Args:
            platform: The platform.
            which: Finds a program.
            find_spec: Finds a module without importing it.

        Returns:
            The reason, or ``None`` if terminals are available.
        """
        if platform != "linux":
            return "Terminals need Linux"
        if which("tmux") is None:
            return "Terminals need tmux"
        if find_spec("diavlos") is None:
            return "Terminals need the diavlos package"
        return None

    def registry_path(self) -> Path:
        """Return the registry file. Needs diavlos.

        Returns:
            The path, in which diavlos expands ``~``.
        """
        if self._registry is not None:
            return self._registry
        from diavlos.cli import default_registry  # noqa: PLC0415

        return default_registry()

    def start(self) -> None:
        """Start the worker, unless it runs or terminals are unavailable."""
        if (
            self._thread is not None
            or self._closing
            or self.unavailable_reason() is not None
        ):
            return
        self._thread = threading.Thread(
            target=self._work, name="terminals", daemon=True
        )
        self._thread.start()

    def launch(self, agent: str, directory: Path) -> None:
        """Start an agent in a new session, and post ``launch-done``.

        Args:
            agent: The agent's key in ``INSTALLERS``.
            directory: The agent's working directory.
        """
        self._request("launch-done", None, partial(self._create, agent, directory))

    def end(self, handle: str) -> None:
        """End a session that Vauxhall launched, and post ``end-done``.

        Args:
            handle: The session's handle.
        """

        def end() -> str:
            """End the session.

            Returns:
                Its handle.
            """
            asyncio.run(_end(self.registry_path(), handle))
            return handle

        self._request("end-done", handle, end)

    def save_link(self, terminal: Terminal) -> None:
        """Save a terminal's current card in its registry record.

        Args:
            terminal: The terminal.
        """
        handle, card = terminal.handle, terminal.card

        def save() -> None:
            """Save the card as it was at the request."""
            asyncio.run(_save_card(self.registry_path(), handle, card))

        self._jobs.put(save)

    def close(self, timeout: float) -> None:
        """Stop the worker. Sessions keep running.

        A creation in progress is interrupted, so that it ends its unfinished
        session, and killed if it outlives the timeout. Requests that already
        wait for the worker still run if there is time, except launches.

        Args:
            timeout: Seconds to wait.
        """
        with self._lock:
            self._closing = True
        if self._thread is None:
            return
        self._interrupt()
        self._jobs.put(None)
        self._thread.join(timeout)
        if self._thread.is_alive():
            logger.warning("Terminal requests were still running at shutdown")
            with self._lock:
                if self._child is not None:
                    self._child.kill()

    def _request(
        self, event: str, handle: str | None, action: Callable[[], str]
    ) -> None:
        """Queue an action whose outcome is posted, or post why it can't run.

        Args:
            event: The event that reports the outcome.
            handle: The handle to report when the action fails.
            action: The action, which returns the handle to report.
        """

        def job() -> _Event:
            """Run the action.

            Returns:
                The event.
            """
            try:
                return event, {"ok": True, "handle": action(), "error": None}
            except Exception as exc:
                _log_failure(exc)
                return event, {"ok": False, "handle": handle, "error": _line(exc)}

        # Here too, because tmux may have been installed since the first start.
        self.start()
        if self._thread is None:
            error = self.unavailable_reason() or CLOSING
            self._post(event, {"ok": False, "handle": handle, "error": error})
        else:
            self._jobs.put(job)

    def _work(self) -> None:
        """Run the queued jobs until ``close``. The worker thread's target."""
        job: _Job | None = _import_diavlos
        while job is not None:
            self._run(job)
            try:
                job = self._jobs.get(timeout=self._timing.poll)
            except queue.Empty:
                job = self._release_ended

    def _run(self, job: _Job) -> None:
        """Run one job, then post the terminals and the job's event.

        Args:
            job: The job.
        """
        event = None
        try:
            event = job()
        except Exception as exc:
            _log_failure(exc)
        terminals = self._read()
        if terminals is not None:
            self._post_safely("terminals-found", terminals)
        if event is not None:
            self._post_safely(*event)

    def _post_safely(self, name: str, data: object) -> None:
        """Post an event, so that a failure loses only that event.

        Args:
            name: The event name.
            data: The payload.
        """
        try:
            self._post(name, data)
        except Exception:
            logger.exception("Could not post %s", name)

    def _read(self) -> list[Terminal] | None:
        """List the terminals, and note the sessions to release at the next poll.

        Returns:
            The terminals, or ``None`` if the registry can't be read.
        """
        try:
            terminals, self._releasable = asyncio.run(
                _read_terminals(self.registry_path())
            )
        except Exception as exc:
            if not self._unreadable:
                logger.warning("Could not read the diavlos registry: %s", _line(exc))
            self._unreadable = True
            self._releasable = []
            return None
        self._unreadable = False
        return terminals

    def _release_ended(self) -> None:
        """Release the sessions that the last reading found ended or half-ended."""
        if not self._releasable:
            return
        try:
            failures = asyncio.run(_release(self.registry_path(), self._releasable))
        except TimeoutError:
            return
        except Exception as exc:
            failures = dict.fromkeys(self._releasable, exc)
        for handle, exc in failures.items():
            if handle not in self._unreleased:
                logger.warning("Could not release session %s: %s", handle, _line(exc))
        self._unreleased = set(failures)

    def _create(self, agent: str, directory: Path) -> str:
        """Create a session in a child process.

        Args:
            agent: The agent's key.
            directory: The agent's working directory.

        Returns:
            The session's handle.

        Raises:
            TerminalError: If no session started.
        """
        from vauxhall.dashboard.terminal_child import (  # noqa: PLC0415
            child_environment,
            create_argv,
        )

        argv = create_argv(self.registry_path(), agent, directory)
        with self._lock:
            if self._closing:
                raise TerminalError(CLOSING)
            # A session of its own, so that Ctrl+C in the dashboard's terminal
            # doesn't add a second interrupt, which would end the cleanup.
            child = self._child = self._launch(
                argv,
                env=child_environment(os.environ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                start_new_session=True,
            )
            self._interrupted = False
        try:
            return self._wait(child)
        finally:
            with self._lock:
                self._child = None

    def _wait(self, child: Any) -> str:  # noqa: ANN401
        """Wait for a creation, interrupting one that takes too long.

        Args:
            child: The child process.

        Returns:
            The session's handle.

        Raises:
            TerminalError: If no session started.
        """
        late = ""
        try:
            output, error = child.communicate(timeout=self._timing.create)
        except subprocess.TimeoutExpired:
            late = f"Timed out after {self._timing.create:g} seconds: "
            self._interrupt()
            try:
                output, error = child.communicate(timeout=self._timing.grace)
            except subprocess.TimeoutExpired:
                child.kill()
                output, error = child.communicate()
        if child.returncode == 0:
            return output.strip()
        if child.returncode == -signal.SIGKILL:
            reason = "The launch was killed, so its tmux session may still run"
        else:
            # An interrupt while the child still imports leaves a traceback.
            reason = (error.splitlines() or [f"Exit status {child.returncode}"])[-1]
        raise TerminalError(late + reason)

    def _interrupt(self) -> None:
        """Ask the running creation, if any, to clean up and exit.

        Only once, because a second interrupt would end the cleanup.
        """
        with self._lock:
            if self._child is not None and not self._interrupted:
                self._interrupted = True
                self._child.send_signal(signal.SIGINT)


def _import_diavlos() -> None:
    """Import what every later job, and every attachment, needs.

    Attachments run on the UI server's event loop, where the import would hold
    up every other terminal.
    """
    import vauxhall.dashboard.terminal_child  # noqa: F401, PLC0415


def _line(error: Exception) -> str:
    """Return an error as one line.

    Args:
        error: The error.

    Returns:
        The line.
    """
    return " ".join(str(error).split()) or type(error).__name__


def _log_failure(error: Exception) -> None:
    """Log a failed request, with a traceback only if it shows a bug.

    Args:
        error: The failure.
    """
    if isinstance(error, (TerminalError, OSError)):
        logger.warning("A terminal request failed: %s", _line(error))
    else:
        logger.error("A terminal request failed", exc_info=error)


def _diavlos(sessions: "SessionRegistry") -> "Diavlos":
    """Return an entry point for the local sessions of a registry.

    Args:
        sessions: The registry.

    Returns:
        The entry point.
    """
    from diavlos import Diavlos, SessionFactory  # noqa: PLC0415

    from vauxhall.dashboard.terminal_child import (  # noqa: PLC0415
        DefaultServerTransport,
    )

    return Diavlos(DefaultServerTransport(), SessionFactory(), sessions)


def _launched(handle: str, record: dict[str, Any] | None) -> Terminal | None:
    """Interpret a registry record.

    Args:
        handle: The record's handle.
        record: The record, or ``None`` if there is none.

    Returns:
        The terminal, or ``None`` if Vauxhall didn't launch the session from
        this place, where alone its status is known. diavlos saves
        ``user_data`` just after it activates a record, so a session that is
        still starting is left out too.
    """
    match record:
        case {
            "data": {"host": None, "workspace": str(workspace)},
            "user_data": {"vauxhall": {"agent": str(agent), **launched}},
        } if agent in INSTALLERS and _is_here(launched):
            card = None
            match launched.get("card"):
                case [str(name), str(session_id)]:
                    card = (name, session_id)
            return Terminal(handle, agent, INSTALLERS[agent].agent, workspace, card)
    return None


def _is_here(launched: dict[str, Any]) -> bool:
    """Return whether a session was launched from this machine and tmux directory.

    Args:
        launched: What Vauxhall recorded about the session.

    Returns:
        Whether it was. A record that names no place is another place's.
    """
    from vauxhall.dashboard.terminal_child import session_place  # noqa: PLC0415

    return launched.get("place") == session_place(os.environ)


def _refusal(record: dict[str, Any] | None) -> str:
    """Explain why a session can't be ended from here.

    Args:
        record: Its record, which ``_launched`` rejects.

    Returns:
        The reason.
    """
    match record:
        case {"user_data": {"vauxhall": {"agent": _, **launched}}} if not _is_here(
            launched
        ):
            return (
                "This session was launched on another machine or with another "
                "TMUX_TMPDIR"
            )
    return "Vauxhall didn't launch this session"


async def _read_terminals(registry: Path) -> tuple[list[Terminal], list[str]]:
    """Read the launched sessions, without taking the registry lock.

    Args:
        registry: The registry file.

    Returns:
        The terminals, and the handles of the sessions to release. A session
        that a request failed to end is in both: its agent may still run.
    """
    from diavlos import SessionStatus  # noqa: PLC0415
    from diavlos.cli import RegistryFile  # noqa: PLC0415

    sessions = RegistryFile(registry).read()
    diavlos = _diavlos(sessions)
    terminals, releasable = [], []
    for handle in sessions.list_sessions(include_incomplete=True):
        record = sessions.get_session(handle)
        terminal = _launched(handle, record)
        if record is None or terminal is None or record["state"] == "creating":
            continue
        if record["state"] == "cleanup_pending":
            terminals.append(terminal)
            releasable.append(handle)
            continue
        try:
            # Not get_session(), which releases an ended session without the lock.
            status = await diavlos.session_status(handle)
        except Exception as exc:
            # No answer doesn't mean that the agent has ended.
            logger.debug("Could not check session %s: %s", handle, exc)
            status = SessionStatus.ACTIVE
        if status is SessionStatus.ACTIVE:
            terminals.append(terminal)
        elif status is SessionStatus.VANISHED:
            releasable.append(handle)
    return terminals, releasable


@asynccontextmanager
async def _locked(registry: Path) -> AsyncGenerator["SessionRegistry"]:
    """Hold the registry lock, and explain the errors of diavlos.

    Args:
        registry: The registry file.

    Yields:
        The registry.

    Raises:
        TerminalError: If diavlos fails.
    """
    from diavlos import DiavlosError  # noqa: PLC0415
    from diavlos.cli import RegistryFile  # noqa: PLC0415

    try:
        async with RegistryFile(registry).locked() as sessions:
            yield sessions
    except DiavlosError as exc:
        raise TerminalError(_line(exc)) from exc


async def _terminate(sessions: "SessionRegistry", handle: str) -> None:
    """End a session in any state and remove its record.

    Args:
        sessions: The registry, whose lock is held.
        handle: The session's handle.

    Raises:
        TerminalError: If something of the session is left.
    """
    from diavlos import SessionCleanupError  # noqa: PLC0415

    try:
        await _diavlos(sessions).terminate_session(handle)
    except SessionCleanupError as exc:
        # Its own message leaves out the reasons.
        reasons = "; ".join(str(failure.error) for failure in exc.failures)
        msg = f"{exc}: {reasons}"
        raise TerminalError(msg) from exc


async def _release(registry: Path, handles: Iterable[str]) -> dict[str, Exception]:
    """Release the launched sessions that have ended or are half-ended.

    Args:
        registry: The registry file.
        handles: The candidates, which may have changed since they were read.

    Returns:
        The error for each session that couldn't be checked or released.

    Raises:
        TimeoutError: If another process keeps the registry lock.
    """
    from diavlos import SessionStatus  # noqa: PLC0415

    failures: dict[str, Exception] = {}
    async with (
        asyncio.timeout(_RELEASE_LOCK_SECONDS) as limit,
        _locked(registry) as (sessions),
    ):
        # Only the wait for the lock is limited.
        limit.reschedule(None)
        for handle in handles:
            record = sessions.get_session(handle)
            if record is None or _launched(handle, record) is None:
                continue
            try:
                if (
                    record["state"] == "cleanup_pending"
                    or await _diavlos(sessions).session_status(handle)
                    is SessionStatus.VANISHED
                ):
                    await _terminate(sessions, handle)
            except Exception as exc:
                failures[handle] = exc
    return failures


async def _end(registry: Path, handle: str) -> None:
    """End a launched session and remove its record.

    Args:
        registry: The registry file.
        handle: The session's handle.

    Raises:
        TerminalError: If Vauxhall didn't launch the session from this place, or it
            can't be ended.
    """
    async with _locked(registry) as sessions:
        record = sessions.get_session(handle)
        if _launched(handle, record) is None:
            raise TerminalError(_refusal(record))
        await _terminate(sessions, handle)


async def _save_card(registry: Path, handle: str, card: Card | None) -> None:
    """Record the card of a session launched from here that still has a record.

    Args:
        registry: The registry file.
        handle: The session's handle.
        card: The card.
    """
    async with _locked(registry) as sessions:
        record = sessions.get_session(handle)
        if record is None or _launched(handle, record) is None:
            logger.debug("Not saving the card of session %s: no such session", handle)
            return
        user_data = record["user_data"]
        launched = {**user_data["vauxhall"], "card": None if card is None else [*card]}
        sessions.set_user_data(handle, {**user_data, "vauxhall": launched})
